# CWE-590 free of non-heap memory

The checker tracks the origin of objects through pointer aliases and offsets.
A release of explicitly non-heap storage yields `FAIL` in `--non-heap-free`
mode. Unresolved origins and findings on overapproximated paths yield
`UNKNOWN`. The shared C/C++ lowerer models primitive automatic and static
objects, fixed-size arrays, trivial two-integer records, and supported forms of the Clang stack-allocation
builtin. The Juliet adapter supplies the Linux system `alloca.h` declaration
when compiling strict-C fixtures in this mode.

For scalar placement new in a tracked non-heap buffer, the lowerer follows
the selected allocator only when its AST body returns the supplied storage
pointer. The resulting pointer retains the buffer's storage origin. This
rule models storage provenance for release checking. Placement size,
alignment, and object construction preconditions are outside its scope.

The Lean theorem `checkNonHeapReleasePaths_sound` establishes that a passing
set of modeled paths cannot reach a release of a tracked non-heap object.
The theorem concerns the IR release model. The source lowerer still needs
a separate correctness argument. In particular, this analysis tracks
storage origin across lexical scopes and does not certify that a preceding
dereference was valid. It does not certify the absence of other defects.

## Run the checker on IR

```sh
lake exe qt-safe-coder --non-heap-free program.ir
```

`alloc-non-heap` records the origin of a tracked object. `release-family`
applies the requested deallocation API to a pointer. The checker reports
`PASS` (exit 0), `FAIL` (exit 1), or `UNKNOWN` (exit 2). A confirmed
non-heap release reports CWE-590 and its IR line.

## Juliet 1.3 variants 01 and 02 results

The official manifest contains 2,680 CWE-590 cases. This run selected its
134 single-file cases, 67 each in variants `01` and `02`, and analyzed
both entries with Clang 19.1.7 and Lean 4.19.0 on Debian 13.

| Entry | PASS | FAIL | UNKNOWN |
| --- | ---: | ---: | ---: |
| Good | 134 | 0 | 0 |
| Bad | 0 | 134 | 0 |

Both entries matched for all 67 pairs in each variant, including the 14
placement-new pairs. The other 2,546 manifest cases were outside
these runs. [Variant 01 results](benchmarks/juliet-cwe590-variant01.tsv) ·
[Variant 02 results](benchmarks/juliet-cwe590-variant02.tsv)

```sh
lake build
lake env lean Tests.lean
python3 tests/juliet_coverage.py /path/to/juliet/C /tmp/cwe590-01.tsv \
  --cwe 590 --single-file-variant 1 --clang clang-19
```

Use `--single-file-variant 2` for the second run. Omit the selector to measure the full manifest.
