# Juliet C/C++ 1.3 UAF pilot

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
entry returned UNKNOWN. The 126 single-file C cases and 61 multi-file
cases remain outside the converter's input scope.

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
```

To inspect one selected entry point:

```sh
juliet=/path/to/Juliet/C
source="$juliet/testcases/CWE416_Use_After_Free/CWE416_Use_After_Free__new_delete_array_int_01.cpp"
python3 tools/juliet_to_ir.py "$source" --support "$juliet/testcasesupport" --entry bad > juliet.ir
lake exe qt-safe-coder --paths juliet.ir
```

Clang and GCC compare the same original sources with `-std=c++17`,
`-I "$juliet/testcasesupport"`, and `-DINCLUDEMAIN`. Add `-DOMITGOOD` for
the bad variant and `-DOMITBAD` for the good variant. Run Clang with
`--analyze` and GCC with `-O0 -fanalyzer -c`. Count UAF diagnostics
separately from other warnings.
