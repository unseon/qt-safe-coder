# Juliet mismatched deallocation (CWE-762)

The checker tracks the allocation family with the object identity, so
an alias keeps the original family even when the source pointer is
rebound. The initial model supports `malloc` / `free`, `new` /
`delete`, and `new[]` / `delete[]`.

The shared C/C++ lowerer emits `alloc-family <object> <family>` and
`release-family <object> <required-family>` with the optional
`--allocation-family` flag. The supported family names are `malloc`,
`new`, and `new-array`. Lean reports `FAIL (1)` on an incompatible
release of a known live object and `UNKNOWN (2)` when it cannot establish
the allocation family or follow the required lifetime operations.
A modeled path must complete to return `PASS (0)`.

## UNKNOWN diagnostics

The checker prints `UNKNOWN` on stdout and exits with code 2. For an
overall `UNKNOWN`, stderr lists the first blocking reason and its IR
line for each inconclusive path. The coverage runner records the reason
in the TSV's `detail` field, including source-lowering failures.

| Code | Reason |
| --- | --- |
| U001 | Release operand has no tracked allocation. |
| U003 | The allocation family is unknown. |
| U004 | The IR instruction is outside the allocation-family model. |
| U005 | A read or alias has no valid lifetime transition. |
| U007 | The IR path contains no instructions. |
| U100 | The source lowerer stopped. The diagnostic includes its specific reason. |

A repeated release of a known allocation is reported as a CWE-415 finding.
`FAIL CWE-404` reports deletion of a derived object through a base
pointer with a nonvirtual destructor. This follows
[Cppcheck's CWE-404 mapping](https://github.com/danmar/cppcheck/blob/e246286a559b83b1a6d0ac63aff1d0d3b251bcca/lib/checkclass.cpp#L2242-L2255)
for improper resource release and corresponds to
[CERT C++ OOP52-CPP](https://www.mathworks.com/help/bugfinder/ref/certcoop52cpp.html).
The CWE-762 verdict remains inconclusive when either finding stops a path before a CWE-762
verdict. The saved
baseline and follow-up TSVs below predate the new diagnostic format.

## Initial results on Juliet C/C++ 1.3

| Original case suffix | Bad entry's API pair | Good | Bad |
| --- | --- | --- | --- |
| `delete_int_malloc_01` | `malloc` / `delete` | PASS (0) | FAIL (1) |
| `delete_array_char_malloc_01` | `malloc` / `delete[]` | PASS (0) | FAIL (1) |
| `new_free_int_01` | `new` / `free` | PASS (0) | FAIL (1) |

The smoke tests used Clang 19.1.7 and Lean 4.19.0. The initial model
was checked on the three original cases above. A follow-up revision
tested the 28 single-file `_01` cases for `calloc` and
`realloc` on a known null pointer.

| 28 sampled cases | Good entries passing | Bad entries detected | Unknown entries |
| --- | ---: | ---: | ---: |
| Initial model | 0 / 28 | 0 / 28 | 56 |
| With guarded `calloc` and null-pointer `realloc` | 28 / 28 | 28 / 28 | 0 |

Both new allocation forms use the `malloc` family in the IR. On the
modeled success path they must be paired with `free`. The lowerer
requires an immediate terminating null check and a supported positive
allocation size. Reallocation of a live buffer remains outside this model.

A second revision added the `strdup` and `wcsdup` allocation and failure
paths for supported literal-initialized character arrays. The four
`_01` cases that pair each API with scalar or array delete initially
returned `UNKNOWN` for both entries. After the change, all four good
entries returned `PASS (0)` and all four bad entries returned `FAIL (1)`.

The combined revision matched all **74 single-file `_01` case pairs** in
the manifest. All 74 good entries passed and all 74 bad entries failed.

## Full manifest baseline

The full sweep of the combined revision evaluated all **3,564 case
pairs** with Clang 19.1.7 and Lean 4.19.0. It detected **3,398 of 3,564
bad entries (95.3%)** and passed the corresponding 3,398 good entries.
There were no conclusive verdicts contrary to the Juliet labels.

| Baseline outcome | Case pairs |
| --- | ---: |
| Good PASS and bad FAIL | 3,398 |
| UNKNOWN | 92 |
| UNSUPPORTED | 74 |

The 92 unknown pairs included 74 cases that read an inactive C++
union member and 18 cases whose source operations were outside the
lowerer's supported subset. The 74 unsupported pairs used the
variant 82 companion class layout.

[Full baseline entry verdicts](benchmarks/juliet-cwe762-full-baseline.tsv)

## Follow-up on class-based cases

| Retested cases | Good PASS | Good UNKNOWN | Bad FAIL | Bad UNKNOWN |
| --- | ---: | ---: | ---: | ---: |
| 12 constructor/destructor pairs | 8 | 4 | 8 | 4 |
| 74 virtual-dispatch pairs (variant 82) | 0 | 74 | 74 | 0 |

The same 86 pairs had zero bad detections in the full baseline.
The follow-up detected 82 bad entries in that subset. These are paired
retests of the previously inconclusive cases, with no new score claimed
for the rest of the manifest.
[Follow-up entry verdicts](benchmarks/juliet-cwe762-follow-up.tsv)

For the constructor/destructor cases, the lowerer preserves the
allocation family of an owning character buffer through the destructor.
This measurement uses Clang's accepted dialect. Clang warns about the
test cases that pass string literals to a `char *` constructor. The
lowerer handles that argument as read-only and checks the supported
constructor body.

For variant 82, the lowerer resolves the virtual call before recording
an unsupported operation at deletion through a base pointer with a
nonvirtual destructor. The mismatch in each bad entry precedes that
deletion. The good entries reach the unsupported operation and remain
`UNKNOWN` for this CWE-specific check. The deletion is itself undefined
behavior. Clang 19 reports `-Wdelete-abstract-non-virtual-dtor` on the
variant 82 receiver, and promoting that warning to an error rejects the
translation unit. C++ union cases that read an inactive pointer member
remain outside the model.

Use a source file from the [NIST Juliet 1.3 archive](https://samate.nist.gov/SARD/test-suites/112).
Run each entry separately from the repository root.

```sh
python3 tools/juliet_to_ir.py "$source" --support "$suite/C/testcasesupport" \
    --entry "$entry" --allocation-family --clang clang-19 > "$ir" &&
lake exe qt-safe-coder --mismatched-free "$ir"
```

To evaluate every manifest entry and save per-entry verdicts, build the
checker and pass the extracted `C` directory to the coverage runner.

```sh
lake build
python3 tests/juliet_coverage.py "$suite/C" juliet-cwe762-results.tsv \
    --cwe 762 --clang clang-19
```
