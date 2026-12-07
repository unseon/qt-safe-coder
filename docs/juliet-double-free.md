# Juliet double-free benchmark (CWE-415)

The [NIST SARD Juliet C/C++ 1.3 manifest](https://samate.nist.gov/SARD/test-suites/112)
contains 962 CWE-415 cases. The sweep processes the `good` and `bad`
entries separately and expects `PASS` and `FAIL`, respectively.

## Observed coverage

| Input form | Manifest cases | Correct pairs | UNKNOWN pairs | Unsupported pairs |
| --- | ---: | ---: | ---: | ---: |
| Single-file C | 156 | 156 | 0 | 0 |
| Single-file C++ | 404 | 390 | 14 | 0 |
| Multi-file | 402 | 382 | 0 | 20 |
| **Total** | **962** | **928** | **14** | **20** |

The checker detected **928 of 962 bad entries (96.5%)**. All 1,856
conclusive entry verdicts matched the expected labels.

| Inconclusive result | Case pairs | Why the checker stops |
| --- | ---: | --- |
| `UNKNOWN` | 14 | The code reads a pointer from an inactive C++ union member. Members share storage, but reading that inactive pointer member is undefined. The model cannot carry a reliable allocation identity from that read to the release. |
| Unsupported | 20 | The code deletes a derived object through a base pointer whose destructor is nonvirtual. That deletion is undefined for these cases, so the converter cannot model the destructor and release sequence needed to check for a second release. |

[All 1,924 entry verdicts](benchmarks/juliet-cwe415-coverage.tsv)

## Checker

`--double-free` checks one IR path or a set of paths separated by
`---`. It reports `FAIL (1)` when a release targets a bound allocation
whose lifetime already ended. It reports `UNKNOWN (2)` when it cannot
resolve the release or cannot step over an earlier unsupported action.
Each path starts from the same initial state. Any failing path yields
`FAIL`. Every path must pass for the aggregate to return `PASS (0)`.

Lean proves that a passing path cannot reach a release of a dead
allocation under the defined IR semantics. The source converter tracks
allocation identity as pointers pass through locals, function arguments,
return values, and supported companion translation units. The source
result depends on the converter preserving the lifetime operations.

For the container variants, the converter tracks raw-pointer values in
standard vectors, lists, and maps. It models appending through
`vector::insert` at `end()`, `list::push_back`, and assignment to a map
key. It resolves vector and map subscripts and `list::back()`. Copying
a container into a function parameter copies its element bindings, so
the raw pointers still refer to the original allocations.

For companion classes, variant 81 resolves the virtual call from a scoped
base reference to its concrete override. Variants 83 and 84 track a
single pointer member through the constructor body and through destruction
at scope exit or explicit deletion. The two standalone owner-copy cases
compare compiler-generated memberwise copying with user-defined deep copies.
The C union variant models same-type pointer members that share storage.

The inconclusive patterns above occur in the C++ union variant and
multi-file variant 82, respectively.

## Reproduction

With Clang, Python 3, and the pinned Lean toolchain on the path, extract
the original Juliet archive with its `C` directory intact.

```sh
lake build
lake env lean Tests.lean
python3 tests/juliet_coverage.py /path/to/Juliet/C juliet-cwe415.tsv --cwe 415
python3 tests/juliet_coverage.py /path/to/Juliet/C juliet-cwe416.tsv --cwe 416
```
