# Juliet C/C++ 1.3 UAF pilot

This pilot uses six unmodified C++ translation units from
[NIST SARD Juliet C/C++ 1.3](https://samate.nist.gov/SARD/test-suites/112),
covering CWE-416. It selects the `new_delete_int` and
`new_delete_array_int` groups and flow variants 01, 02, and 03. Each file
contributes the independently analyzed `good` and `bad` entry points. This
sample measures those six fixture pairs.

| Fixture group | Expected bad entries | Clang Static Analyzer 19.1.7 | GCC 14.2.0 `-fanalyzer` | Qt Safe Coder Juliet frontend |
| --- | ---: | ---: | ---: | ---: |
| Scalar `new/delete`, 01–03 | 3 | 3 detected | 3 detected | 3 `FAIL (1)` |
| Array `new[]/delete[]`, 01–03 | 3 | 0 detected | 3 detected | 3 `FAIL (1)` |

Clang and GCC issued no UAF warnings in the six `good` controls. They may
report other classes of defects, including leaks. The Juliet frontend
returned `PASS (0)` on all six controls. The regular Qt Safe Coder
PowerShell frontend returned `UNKNOWN (2)` on all six original files.

The Juliet frontend selects a namespaced entry from the Clang AST and
follows direct calls to same-namespace, no-argument functions. Its explicitly
supported forms include local `int*` allocation and deletion, literal
conditions, fixed array-initialization loops of up to 100 iterations, and
tracked scalar or array accesses. An array allocation gets one lifetime
identity. Indexed reads and writes check that identity's liveness, and the
frontend also requires the modeled index to be in range. Calls to the
trusted Juliet `printIntLine(int)` declaration evaluate the integer
argument with no additional modeled lifetime effects.

This pilot assumes the original NIST support headers and runtime contracts,
normal allocation completion, and the restricted AST shapes described
above. Unresolved calls, unsupported control flow, mismatched allocation
and deletion forms, and accesses outside the supported subset yield
`UNKNOWN`. A PASS does not certify other properties, including leaks or
general bounds safety.

## Reproduction

Use Python 3, Clang, and the pinned Lean toolchain. Extract the original
NIST archive with its `C` directory intact. The archive used here had
SHA-256
`ada9d7e1c323d283446df3f55bdee0d00bda1fed786785fe98764d58688f38eb`.

```sh
lake build
lake env lean Tests.lean
bash tests/juliet-verdicts.sh /path/to/Juliet/C
```

To inspect one selected entry point:

```sh
juliet=/path/to/Juliet/C
source="$juliet/testcases/CWE416_Use_After_Free/CWE416_Use_After_Free__new_delete_array_int_01.cpp"
python3 tools/juliet_to_ir.py "$source" --support "$juliet/testcasesupport" --entry bad > juliet.ir
lake exe qt-safe-coder juliet.ir
```

Clang and GCC compare the same original sources with `-std=c++17`,
`-I "$juliet/testcasesupport"`, and `-DINCLUDEMAIN`. Add `-DOMITGOOD` for
the bad variant and `-DOMITBAD` for the good variant. Run Clang with
`--analyze` and GCC with `-O0 -fanalyzer -c`. Count UAF diagnostics
separately from other warnings.
