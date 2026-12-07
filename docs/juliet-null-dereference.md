# CWE-476 null pointer dereference

`--null-deref` checks whether an IR path dereferences a pointer known to
contain null. `alloc-null` binds a null value and `read` checks the
dereference. The C/C++ lowerer tracks known null and non-null pointers
through assignments and supported calls and conditions. It also models
both success and failure for supported `malloc` calls. An unresolved
dereference is reported as `UNKNOWN`. A confirmed null read is reported as
`FAIL` with its IR line.

Lean checks `checkNullDereferencePaths_sound`, which states that a passing
set of modeled paths cannot reach a null dereference. The theorem applies
to the modeled IR, and a C/C++ source guarantee requires correctness of
the source-to-IR translation.

## Reproduce on Juliet 1.3

The manifest lists 348 CWE-476 case pairs. The measurements used Debian 13,
Clang 19.1.7, and Lean 4.19.0.

```sh
lake build
lake env lean Tests.lean
python3 tests/juliet_coverage.py /path/to/juliet/C /tmp/cwe476.tsv \
  --cwe 476 --clang clang-19
```

## Results

| Juliet entry | PASS | FAIL | UNKNOWN | UNSUPPORTED |
| --- | ---: | ---: | ---: | ---: |
| Good | 315 | 18 | 15 | 0 |
| Bad | 0 | 340 | 8 | 0 |

Both entries matched the manifest expectation in 315 of 348 pairs,
up from 296 in the initial run. Bad entries with a finding rose from
325 to 340 of 348 (97.7%). The expanded lowerer handles scalar loop
counters with tracked storage and preserves string-pointer origins
through implicit conversions. The runner now includes all variant 82
companion groups.

The remaining 23 unknown entries comprise 14 reads of uninitialized
pointer slots, seven paths that reach invalid deletion through a
nonvirtual base destructor, and two entries using an unsupported C++
union. [Per-entry results](benchmarks/juliet-cwe476-full.tsv)

Every good entry with a `FAIL` comes from the
`null_check_after_deref` group. For example, the variant `01` good entry
removes a redundant check after a dereference while still dereferencing the
preceding unchecked `malloc` result. The allocation-failure path reaches a
null dereference in both entries. The benchmark preserves all 18 mismatches
against Juliet's expectations, so the runner exits with status 1.

## Review of the 23 unresolved entries

The original sources were inspected and all 23 entries were rerun. Each
retained its `UNKNOWN` verdict. The updated TSV distinguishes an
uninitialized local pointer read and a CWE-404 finding that blocks a
CWE-476 verdict.

| Juliet variant | Entries | Evidence in the original source |
| --- | ---: | --- |
| `32` | 14 | Both entries in each of seven source files read the uninitialized outer pointer through `*dataPtr1` before overwriting the copied value. The analyzer stops at the indeterminate read. |
| `82` | 7 | The seven good entries delete a derived object through a base pointer with a nonvirtual destructor. The corresponding seven bad entries report CWE-476 before that deletion. |
| `class_34` | 2 | Both entries write `unionFirst` and read the inactive `unionSecond` of a C++ union. The lowerer does not model that union. |

Diagnostic controls were run on temporary copies and are excluded from
the scores. Initializing the outer pointer to `NULL` before taking its
address in variant `32` produced seven good `PASS` and seven bad `FAIL`
results. Adding a virtual base destructor to variant `82` exposed a
separate lowerer limitation in base-object construction. Reading the
active union member in `class_34` still produced `UNKNOWN` for both
entries because C++ unions are unsupported.
