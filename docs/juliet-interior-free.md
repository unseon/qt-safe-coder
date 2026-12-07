# Juliet interior-pointer release benchmark (CWE-761)

Qt Safe Coder's `--interior-free` mode checks whether a release refers
to the start of a known live allocation. The proof is over the IR.
The source result also depends on the Clang AST lowerer preserving
pointer arithmetic, aliases, and the paths that reach each release.

## IR model

`alloc-family` gives a pointer a fresh allocation identity and offset
zero. `offset <dst> <src> <delta>` keeps that identity and adds a signed
offset in elements. A plain alias preserves both the identity and the
offset. In this mode, a modeled release with a nonzero offset returns
`FAIL (1)`. An unknown allocation or an operation outside the model
leaves the affected path inconclusive. A known mismatch in allocation
and release APIs is reported under its own CWE.

## Source coverage

The shared lowerer tracks a bounded subset of pointer arithmetic,
including increments during string traversal. Constant character
arrays and literal copies permit exact loop interpretation for many
Juliet cases. The benchmark runs the manifest's good and bad entries
separately.

For narrow environment lookups, the lowerer considers a missing
variable, a concrete ASCII `A` witness, and a non-null string of
unknown content. A bounded `strncat` can establish that the destination
is terminated within its extent on the unknown-content path. For an
indexed scan starting at zero and bounded by that string's `strlen`,
the lowerer checks the exact loop effects. The body may read the same
string at the current index, print a literal, and break. The loop may
only increment the local index. It cannot change the pointer used
by a later release. The lowerer discards the final index value and
leaves unsupported consumers of the abstract string inconclusive.
Repeated lookups of the same key preserve the input choice and
invalidate previously borrowed pointers.

For line input through `fgets` or `fgetws`, the model considers end of
input, a concrete value containing ASCII `A`, and an inconclusive path
for the remaining values. File input is modeled with a literal path and
a read-only mode. The analyzer does not open the file or read from stdin.

For supported Linux IPv4 TCP paths, the model checks the socket setup,
address fields, and receive-buffer bounds before selecting a concrete
successful receive. The modeled peer sends a single ASCII `A` character
in the buffer's element representation. Other socket outcomes stay
inconclusive. The analyzer does not open a socket or send network data.

A finding on a concrete path witnesses a reachable interior release
under the applicable library contract. A good entry with unmodeled
inputs remains `UNKNOWN`. No wide environment string is assumed to be
available through the narrow `getenv` API.

## Results

Each full sweep covered all **576 Juliet case pairs** (1,152 entries).
No sweep produced a conclusive verdict contrary to the Juliet label.

| Sweep | Good PASS | Bad FAIL | Good UNKNOWN | Bad UNKNOWN | Unsupported pairs | Compiler-error pairs |
| --- | ---: | ---: | ---: | ---: | ---: | ---: |
| Initial offset model | 88 | 88 | 434 | 434 | 48 | 6 |
| Revised source lowering | 94 | 134 | 472 | 432 | 0 | 10 |
| Console and file input | 94 | 336 | 472 | 230 | 0 | 10 |
| Console, file, and TCP input | 94 | 528 | 472 | 38 | 0 | 10 |

The final sweep detected **528 of 576 bad entries (91.7%)** and
classified **94 complete pairs** correctly. The remaining 48 bad entries
all use wide environment strings with Linux's narrow `getenv`
declaration. Clang rejected 10 pairs in the configured dialect, and the
lowerer left the other 38 pairs inconclusive. The analyzer did not
rewrite those sources or substitute a wide environment API.

Among the 96 fixed-string pairs, all 96 bad entries failed. The two inconclusive good entries
reach deletion through a base pointer with a nonvirtual destructor
(CWE-404). The 10 compiler-error pairs use a wide string with the Linux
`getenv` signature. Four surfaced after the revised runner began
analyzing their companion translation units.

A follow-up recognized the system `cstdlib` declaration of `getenv`
and reran the 10 affected narrow C++ environment pairs. The revised sweep
had returned `UNKNOWN` on all 20 entries. The follow-up detected all
10 bad entries and kept all 10 good entries `UNKNOWN` because arbitrary
environment values are outside the explored witnesses. These targeted
results are recorded alongside the full sweep.

[Initial sweep](benchmarks/juliet-cwe761-full-baseline.tsv) ·
[Revised sweep](benchmarks/juliet-cwe761-full-revised.tsv) ·
[C++ environment retest](benchmarks/juliet-cwe761-cxx-environment-retest.tsv) ·
[Console and file sweep](benchmarks/juliet-cwe761-full-streams.tsv) ·
[Final sweep including TCP](benchmarks/juliet-cwe761-full-sockets.tsv)

## Input-independent environment scan retest

All 48 narrow environment pairs were retested after adding the
input-independent scan. Compared with the final Linux sweep, **47 good
entries moved from UNKNOWN to PASS** and all **48 bad detections were
preserved**. The remaining good entry reaches the independent CWE-404
finding after the scan. This retest covers the 48 environment pairs.
The table above records the full sweeps at their respective revisions.

[Input-independent environment retest](benchmarks/juliet-cwe761-environment-offset-retest.tsv)

## Remaining verification work

In the final Linux sweep, all 48 undetected bad entries use a wide
environment string. The original sources select `_wgetenv` on Windows.
Measure those cases separately on Windows with the original sources
and an explicit contract for the wide runtime API.

In the full sweep before the input-independent retest, of the 472
inconclusive good entries, 348 stopped at an external-input
boundary and 60 stop because the socket read model supports a single
receive per path. Another 15 stop at the narrow environment model's
single-lookup limit. The remaining 49 are the 38 wide environment cases
that Clang accepted and 11 entries with a separate CWE-404 finding.

The input-independent scan currently covers the bounded environment
append. Applying the same offset-preservation argument to line input
and TCP receive requires contracts for their possible buffer states
on successful and unsuccessful calls.

## Reproduction

Use an extracted [Juliet C/C++ 1.3 archive](https://samate.nist.gov/SARD/test-suites/112).
The measurements used Clang 19.1.7 and Lean 4.19.0.

```sh
lake build
python3 tests/juliet_coverage.py "$suite/C" juliet-cwe761.tsv \
    --cwe 761 --clang clang-19
```

Use `--pointer-offsets` with `tools/juliet_to_ir.py` and pass the
generated IR to `lake exe qt-safe-coder --interior-free` to inspect an
individual entry. Include the companions when the manifest lists more
than one translation unit.
