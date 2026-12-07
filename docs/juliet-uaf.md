# Juliet C/C++ 1.3 use-after-free benchmark

## Full CWE-416 manifest comparison

The [Juliet test case inventory](juliet-test-inventory.md) lists counts
for all 118 CWE categories in the C/C++ 1.3 archive.

The full run compares 459 deliberately flawed entries and 459 controls
with Clang Static Analyzer 19.1.7. The Clang column counts entries whose
analysis emitted at least one UAF warning.

Qt Safe Coder's Juliet adapter selects the entry and supplies contracts for
the suite's support functions. The reusable C/C++ lowering rules live in
`tools/cpp_to_ir.py`. The default Clang comparison gives Clang the original
source and support declarations. The tools therefore have different
information about support functions and, for paired inputs, the called
function definitions. These measurements apply to the stated Juliet
configurations. A general C/C++ comparison needs an evaluation on
independent inputs with matched assumptions.

| Input | Cases | Clang warnings on `bad` | Clang warnings in `good` runs | Qt Safe Coder `bad → FAIL` | Qt Safe Coder `good → PASS` |
| --- | ---: | ---: | ---: | ---: | ---: |
| Single-file C++ | 272 | 173 | 0 | 272 | 272 |
| Single-file C | 126 | 36 | 18 | 126 | 126 |
| Multi-file | 61 | 1 | 0 | 61 | 61 |
| **Total** | **459** | **210 (45.8%)** | **18** | **459** | **459** |

The Clang runner uses C17 for C sources and C++17 for C++ sources, with
default checks and the same `OMITBAD` / `OMITGOOD` build variants as the
single-file C++ baseline. For source/sink pairs, Clang analyzes each
translation unit independently, with no cross-translation-unit analysis
enabled, and the runner combines the warnings by entry. Qt Safe Coder
resolves the paired source/sink definitions. For the split
`operator_equals_01` case, each tool selects the source containing the
requested entry. The only Clang hit among the multi-file cases was
`operator_equals_01`, where the UAF is visible within that source.

All 18 Clang warnings counted in `good` runs point to the separate
`helperBad` definition in the `return_freed_ptr` family. That helper
remains in the source under `OMITBAD`. These are translation-unit
diagnostics on the intentionally unsafe helper, outside the good entry's
call graph. Qt Safe Coder starts at the selected entry.

In a separate entry-point run, Clang analyzed only the selected `good`
or `bad` function using `-Xclang -analyze-function -Xclang <function>`.
Analyzer progress confirmed that all 918 selected functions ran.
All 210 default-run detections on `bad` remained, and none of the 18
warnings from the other functions remained in the `good` runs.

| Tool | True positives | False positives | False negatives | Precision | Recall |
| --- | ---: | ---: | ---: | ---: | ---: |
| Clang, selected entry, without cross-TU analysis | 210 | 0 | 249 | 100% | 45.8% |
| Qt Safe Coder, selected entry | 459 | 0 | 0 | 100% | 100% |

Clang warnings matched the manifest's exact flaw line in 209 of the 210
detected cases. In `operator_equals_01`, Clang reported the preceding
`strlen` read of the same freed buffer. The manifest marks the following
`strcpy` line.

- [All Qt Safe Coder verdicts](benchmarks/juliet-cwe416-full-coverage.tsv)
- [Clang default diagnostics by case and entry](benchmarks/juliet-cwe416-full-clang.tsv)
- [Clang diagnostics with the entry explicitly selected](benchmarks/juliet-cwe416-entry-clang.tsv)

### Clang with support and companion definitions visible

Clang 19.1.7 also analyzed each selected entry in a temporary wrapper
translation unit. The wrapper includes the original test source and,
depending on the run, Juliet's `io.c` and the original companion sources.
Clang's header-analysis option lets it analyze the selected entry in the
included source. The wrapper gives the empty numbered placeholders in
`io.c` distinct names to prevent collisions with file-local helpers.
The original source files and analyzer checkers are the same across runs.

| Clang entry-point configuration | All UAF detections | Multi-file UAF detections | `good` UAF warnings |
| --- | ---: | ---: | ---: |
| Original entry's translation unit | 210 / 459 | 1 / 61 | 0 |
| Juliet support definitions visible | 210 / 459 | 1 / 61 | 0 |
| Support and companion definitions visible | 243 / 459 (52.9%) | 34 / 61 | 0 |

All 33 additional detections came from multi-file cases. Joining the
sources in a wrapper is a controlled visibility experiment and has its
own translation-unit semantics. The comparison does not measure Clang's
cross-translation-unit analyzer mode.

- [Support definitions visible TSV](benchmarks/juliet-cwe416-clang-visible-support.tsv)
- [Support and companion definitions visible TSV](benchmarks/juliet-cwe416-clang-visible-companions.tsv)

### Prior Juliet evaluations

- [NIST SATE V, Appendix F, Table 66](https://doi.org/10.6028/NIST.SP.500-326)
  reports per-CWE recall on Juliet 1.2 C/C++, including CWE-416, with
  anonymized tool identifiers.
- [NIST SATE IV](https://doi.org/10.6028/NIST.SP.500-297) analyzes tool
  results on Juliet 1.0 alongside CVE-based test inputs.
- [Wagner and Sametinger, SECRYPT 2014](https://doi.org/10.5220/0005032902440252)
  compare security scanners using Juliet, including Cppcheck on C/C++.

## Clang comparison on all single-file C++ cases

Qt Safe Coder reported UAF in **272 of 272** `bad` entries. Clang Static
Analyzer 19.1.7 reported UAF in **173 of 272**. Both tools reported zero
UAFs on the 272 `good` entries. Of the 99 `bad` entries without a Clang
UAF warning, 95 used array allocation and deletion.

| Allocation and release | `bad` entries | Clang UAF warnings by entry | Qt Safe Coder `FAIL` |
| --- | ---: | ---: | ---: |
| `new` and `delete` | 133 | 133 | 133 |
| `new[]` and `delete[]` | 133 | 38 | 133 |
| `malloc` and `free` | 6 | 2 | 6 |
| **Total** | **272** | **173 (63.6%)** | **272 (100%)** |

The comparison uses the single-file C++ subset of NIST SARD Juliet C/C++
1.3 CWE-416. The manifest contains 459 cases in total, including 126
single-file C and 61 multi-file cases outside this run. For each included
case the expected results are `good → PASS` and `bad → FAIL`. The coverage
sweep records both entries and retains the excluded cases in its counts.

The run used Debian GNU/Linux 13 on x86-64, Debian Clang 19.1.7 (3+b1),
Lean 4.19.0, and Qt Safe Coder commit
[`3e8f2cf`](https://github.com/unseon/qt-safe-coder/commit/3e8f2cf01989f099381b3d673fd31034d0fefa0e).
Clang ran with its default analyzer checks and the `good` and `bad` builds
selected using `-DOMITBAD` and `-DOMITGOOD`, respectively. A Clang entry
counts as a detection when `cplusplus.NewDelete` or `unix.Malloc` reports
`Use of memory after it is freed`. Each entry counts at most once. The
diagnostic table retains other warnings, including leaks and null pointer
dereferences, for inspection.

Qt Safe Coder used its Juliet-specific C++ to IR converter followed by the
Lean lifetime checker. The measurement covers end-to-end behavior on
these Juliet fixtures. Lean's soundness theorem applies to the modeled
IR and the paths supplied to the checker. The published comparison
compares default Clang against this Juliet-specific analysis.

- [Historical coverage TSV](benchmarks/juliet-cwe416-coverage.tsv)
- [Historical Clang diagnostics TSV](benchmarks/juliet-cwe416-clang.tsv)

### Analysis time

One sequential timing run on the same Debian 13 Cloud instance analyzed
544 C++ entries per tool with three workers and a two-CPU cgroup quota.
Elapsed time includes subprocess startup and TSV output. Qt Safe Coder's
time also includes Clang AST generation, IR conversion and Lean checking.
The coverage driver records the 374 excluded entries without analyzing
them. The Lean binary was already built.

| Tool | Elapsed wall-clock time |
| --- | ---: |
| Clang Static Analyzer 19.1.7 | 14.53 s |
| Qt Safe Coder | 90.60 s |

Qt Safe Coder took 6.24 times as long in this run. To reproduce these
historical timings, use the single-file C++ coverage driver from
[`e22ebeb`](https://github.com/unseon/qt-safe-coder/commit/e22ebeb).
Prefix each Python command in that revision's Reproduction section
with Bash's `time -p` and run them separately with `--jobs 3`.

## Initial six-case pilot

This pilot uses six unmodified C++ translation units from
[NIST SARD Juliet C/C++ 1.3](https://samate.nist.gov/SARD/test-suites/112),
covering CWE-416. It selects the `new_delete_int` and
`new_delete_array_int` groups and flow variants 01, 02, and 03. Each file
contributes two analysis starting functions (entry points), `good` and `bad`. This
sample measures those six fixture pairs.

| Fixture group | Expected bad entries | Clang Static Analyzer 19.1.7 | GCC 14.2.0 `-fanalyzer` | Qt Safe Coder Juliet frontend |
| --- | ---: | ---: | ---: | ---: |
| Scalar `new/delete`, 01–03 | 3 | 3 detected | 3 detected | 3 `FAIL (1)` |
| Array `new[]/delete[]`, 01–03 | 3 | 0 detected | 3 detected | 3 `FAIL (1)` |

Clang and GCC issued no UAF warnings in the six `good` controls. They may
report other classes of defects, including leaks. The Juliet frontend
returned `PASS (0)` on all six controls. The regular Qt Safe Coder
PowerShell frontend returned `UNKNOWN (2)` on all six original files.

The Juliet C++ to IR converter selects a namespaced entry from the Clang AST
and follows direct calls to same-namespace functions with no arguments or
one mutable pointer reference (`T *&`). A call through a pointer reference
updates the caller's tracked pointer binding. The caller and callee share
the same allocation identity, so a delete in the callee also affects reads
in the caller. The converter
supports allocation and deletion through local pointers to
`int`, `char`, `wchar_t`, `long`, and `int64_t`, literal and immutable integer
conditions, fixed array-initialization loops of up to 100 iterations, and
tracked scalar or array accesses. It also models member accesses on the
Juliet two-integer struct and class, including arrays of those records.
For character arrays, it models bounded `memset` and `wmemset` fills
and tracks initialization through a known terminator for `printLine`
and `printWLine`. An array allocation gets one lifetime
identity. Indexed reads and writes check that identity's liveness, and the
frontend also requires the modeled index to be in range. Calls to the
trusted Juliet numeric and character printers evaluate their scalar
argument with no additional modeled lifetime effects.

This pilot assumes the original NIST support headers and runtime contracts,
normal allocation completion, and the restricted AST shapes described
above. Unresolved calls, unsupported control flow, mismatched allocation
and deletion forms, and accesses outside the supported subset yield
`UNKNOWN`. A PASS does not certify other properties, including leaks or
general bounds safety.

## Coverage expansion

The archive manifest lists 459 CWE-416 cases, or 918 good and bad entry
points. The coverage sweep ran the converter over both entry points in
272 single-file C++ cases. The 126 single-file C cases and 61 multi-file
cases remained outside the input scope and were counted separately.

| Result | Initial converter | Type expansion | Control-flow expansion | Record and string expansion |
| --- | ---: | ---: | ---: | ---: |
| Correct good/bad pairs | 6 | 40 | 136 | 238 |
| PASS | 6 | 40 | 136 | 238 |
| FAIL | 6 | 40 | 136 | 238 |
| UNKNOWN on attempted C++ inputs | 532 | 464 | 272 | 68 |
| Outside the input scope | 374 | 374 | 374 | 374 |

The type expansion covers scalar `char`, `wchar_t`, `long`, and
`int64_t`, arrays of `long` and `int64_t`, and immutable integer conditions.
Across the coverage runs, all conclusive outcomes matched their Juliet entry labels. Clang and GCC
counts above still refer to the original six-case comparison.

### Shared control flow

The converter tracks integer initializers in the selected translation unit.
For the known Juliet globals and constant-returning helpers, it reads their
definitions from the original `testcasesupport/io.c`. It also supports
constant switches, while loops that end with an unconditional break,
bounded for loops with up to two levels, and acyclic gotos within a block.
The control-flow expansion initially handled only constant conditions.
The control-flow expansion adds 96 correct pairs with no regression among
the earlier 40 pairs. The published Clang and GCC results cover only the
original six-case pilot.

### Record and string coverage

The expansion adds 102 correct pairs and preserves all 136 earlier pairs.
The converter counts a pair as correct when `good` returns `PASS (0)`
and `bad` returns `FAIL (1)`. All 476 conclusive verdicts matched the
Juliet labels. Of the 68 remaining `UNKNOWN` entries, 40 hit unsupported
call arguments and 28 hit calls used as conditions without a constant result.

### Pointer reference arguments

Tracking `T *&` across same-file calls adds 14 correct pairs for a total
of 252 out of 459 manifest cases, or 252 out of 272 attempted C++ cases.
The run produced 252 PASS and 252 FAIL verdicts, all consistent with
the Juliet labels and with no regression on the prior 238 pairs. The
remaining 40 UNKNOWN entries are 28 runtime-dependent conditions and
12 unsupported `malloc` allocations. The 374 out-of-scope entries are
unchanged.

### Guarded malloc and free

The converter models `malloc(count * sizeof(T))` with a matching pointer
type, a literal count from 1 to 100 and an immediate null check that calls
`exit(-1)` on failure. It tracks `free` against the same allocation
identity and checks that the allocation and deallocation APIs match.

This adds six correct pairs, for 258 of 459 manifest cases and 258 of
272 attempted C++ cases. All 516 conclusive verdicts match the Juliet
labels. At this stage, the 28 remaining UNKNOWN entries encountered
runtime-dependent conditions.

### Runtime branch coverage

For the Juliet helper `globalReturnsTrueOrFalse()`, the converter checks
the support definition and explores both return values at each use as a
direct `if` condition. It tracks lifetime state separately on each path
and emits the completed paths for the Lean checker's `--paths` mode.
The model treats each result as independently 0 or 1. It does not model
the random number generator's internal state. An unsupported path or
more than 64 paths yields UNKNOWN during conversion.

This adds 14 correct pairs. All 272 single-file C++ cases now produce
the expected pair, for 272 PASS and 272 FAIL verdicts. No attempted
entry returned UNKNOWN. At this stage, 126 single-file C cases and 61
multi-file cases were outside the converter's input scope.

### Single-file C coverage

The converter parses `.c` inputs as C17, selects the file-prefixed
`good` and `bad` functions, and follows supported calls within the
translation unit. The same lifetime model applies to guarded
`malloc` and `free`, including C's null pointer casts and access to
fields of the Juliet two-integer struct.

All 108 single-file C `malloc_free` cases yield the expected good/bad
pair. For `return_freed_ptr`, the converter follows a direct call with
a bounded ASCII string literal, tracks the initialized characters and
terminator, and passes the returned allocation identity back to the
caller. The caller's read is checked against the same identity even when
the callee already freed it. All 18 `return_freed_ptr` pairs matched the
expected results, bringing single-file C coverage to 126 of 126.

### Paired translation units

The coverage runner passes the paired files in Juliet variants 62, 63 and
64 to the converter. Each source is parsed independently. The converter
links a declaration to a unique non-static definition with the same
linkage name and matching function type. It models a mutable pointer
reference, reading through the address of a pointer slot, and restoring
that address from `void *` to its original type.

All 60 cases in these three variants matched both expected verdicts.

### Owning member self-assignment

The manifest groups the two `operator_equals_01` translation units by
case, with the good and bad functions defined in separate files. The
converter selects the file that defines the requested function. It follows
construction, direct self-assignment, and scope-exit destruction for a
supported class owning one character array. Both operands of the
assignment refer to the same object. The good variant's identity check
skips the assignment body. The bad variant frees the member array and
then reads it through `strlen` before rebinding the member. The converter
emits that access and Lean checks the resulting path.

Across the full CWE-416 manifest, all 459 cases matched both expected
verdicts, with 459 PASS and 459 FAIL results. The Clang comparison and
timing above cover the original 272 single-file C++ cases.

## Reproduction

Use Python 3, Clang, and the pinned Lean toolchain. Extract the original
NIST archive with its `C` directory intact. The archive used here had
SHA-256
`ada9d7e1c323d283446df3f55bdee0d00bda1fed786785fe98764d58688f38eb`.

```sh
lake build
lake env lean Tests.lean
bash tests/juliet-verdicts.sh /path/to/Juliet/C
python3 tests/juliet_coverage.py /path/to/Juliet/C juliet-coverage.tsv
python3 tests/juliet_clang_comparison.py /path/to/Juliet/C juliet-coverage.tsv juliet-clang.tsv --all-cases
python3 tests/juliet_clang_comparison.py /path/to/Juliet/C juliet-coverage.tsv juliet-clang-entry.tsv --all-cases --entry-only
python3 tests/juliet_clang_comparison.py /path/to/Juliet/C juliet-coverage.tsv juliet-clang-support.tsv --all-cases --entry-only --include-support
python3 tests/juliet_clang_comparison.py /path/to/Juliet/C juliet-coverage.tsv juliet-clang-companions.tsv --all-cases --entry-only --include-support --join-companions
```

To inspect one selected entry point:

```sh
juliet=/path/to/Juliet/C
source="$juliet/testcases/CWE416_Use_After_Free/CWE416_Use_After_Free__new_delete_array_int_01.cpp"
python3 tools/juliet_to_ir.py "$source" --support "$juliet/testcasesupport" --entry bad > juliet.ir
lake exe qt-safe-coder --paths juliet.ir
```

For a paired variant, pass the `a` source as the positional argument and
the matching `b` source with `--companion` before running the checker.

Clang and GCC compare the same original sources with `-std=c++17`,
`-I "$juliet/testcasesupport"`, and `-DINCLUDEMAIN`. Add `-DOMITGOOD` for
the bad variant and `-DOMITBAD` for the good variant. Run Clang with
`--analyze` and GCC with `-O0 -fanalyzer -c`. Count UAF diagnostics
separately from other warnings.
