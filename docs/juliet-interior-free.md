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

For line input through `fgets` or `fgetws`, the lowerer explores a
concrete successful read, an abstract successful read bounded by the
buffer size, and an unsuccessful read. The successful paths preserve
the same pointer. The abstract path verifies the guarded newline
removal without requiring the exact line length. On failure, the
destination is conservatively treated as indeterminate until the
caller restores its terminator. File input uses a literal path and a
read-only mode. The analyzer does not open the file or read from stdin.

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
| Input-independent environment and stream analysis | 329 | 528 | 237 | 38 | 0 | 10 |

The latest full sweep detected **528 of 576 bad entries (91.7%)** and
classified **329 complete pairs** correctly. Compared with the previous
full sweep, all bad verdicts were preserved and 235 good entries moved
from UNKNOWN to PASS. The remaining 48 bad entries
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
[Full sweep with TCP](benchmarks/juliet-cwe761-full-sockets.tsv) ·
[Latest full sweep with input-independent analysis](benchmarks/juliet-cwe761-full-input-independent.tsv)

## Input-independent environment scan retest

All 48 narrow environment pairs were retested after adding the
input-independent scan. Compared with the full sweep that introduced TCP, **47 good
entries moved from UNKNOWN to PASS** and all **48 bad detections were
preserved**. The remaining good entry reaches the independent CWE-404
finding after the scan. This retest covers the 48 environment pairs.
The table above records the full sweeps at their respective revisions.

[Input-independent environment retest](benchmarks/juliet-cwe761-environment-offset-retest.tsv)

## Input-independent console and file retest

All 192 console and file pairs were retested. **128 good entries moved
from UNKNOWN to PASS** and all **192 bad detections were preserved**.
Of the 64 remaining good entries, 60 stop at the repeated stream
operation boundary and four reach the separate CWE-404 finding.

[Console and file offset retest](benchmarks/juliet-cwe761-stream-offset-retest.tsv)

The same 192 pairs were retested after adding repeated stream
operations. The 60 good entries previously stopped at that boundary
moved to PASS, for **188 good passes** overall. All 192 bad entries
still returned FAIL. The four good entries with an independent
CWE-404 finding remained UNKNOWN for CWE-761.

Repeated opens or reads broaden the explored stream outcomes. The
`overapproximate` IR instruction marks the point where a specific
execution witness has no longer been established. A potential defect
after this point yields `UNKNOWN` with reason `U008`. A defect found
before it retains its verdict.

[Repeated stream retest](benchmarks/juliet-cwe761-repeated-stream-retest.tsv)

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

The targeted retests cover bounded environment appends and single
and repeated line reads. Input-independent TCP receive remains outside
these retests.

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
