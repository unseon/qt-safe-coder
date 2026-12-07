# Qt Safe Coder

**AI generates. Lean verifies. C++ executes.**

An independent open-source research project exploring formally verified static analysis and AI-assisted code generation for C++ and Qt, powered by Lean 4.

The Phase 0 prototype checks for use-after-free in a restricted subset of C++17. Clang supplies the AST, the experimental frontend translates it to lifetime IR, and Lean checks the IR. A source-level guarantee depends on the translation preserving the modeled lifetime operations.

## Quick start

With the Lean version in `lean-toolchain`, run from the repository root:

```sh
lake build
lake env lean Tests.lean
lake exe qt-safe-coder examples/safe.ir
```

To check the corresponding [C++ source](examples/safe.cpp) on Linux, put Clang (`clang`) and PowerShell (`pwsh`) on PATH:

```sh
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/safe.cpp > translated.ir
lake exe qt-safe-coder translated.ir
bash tests/cpp-verdicts.sh
```

The checker reports `PASS` (0), `FAIL` (1), or `UNKNOWN` (2). See the Phase 0 guide for what these verdicts guarantee.

### Explain a verdict

Use `--explain` on a straight-line IR file to see where the check failed and,
for use-after-free, where the object's lifetime ended.

```sh
lake exe qt-safe-coder --explain examples/unsafe.ir
```

This prints `FAIL` to stdout, reports the access at IR line 4 and the free at
IR line 3 on stderr, and exits with code 1. To report Qt C++ file and line
numbers, generate the IR with `-SourceLocations`. See the
[frontend example](docs/clang-frontend.md#explain-a-verdict).

## Juliet use-after-free benchmark (CWE-416)

The CWE-416 cases in Juliet 1.3 C/C++ test for use-after-free (UAF), which
occurs when code accesses memory after it has been freed. Each case
pairs a safe control (`good`) with a version containing the defect
(`bad`). Qt Safe Coder returned `PASS` for every safe control and
`FAIL` for every defective version across all **459 case pairs**.

| Tool | UAF detections | False positives | Precision | Recall |
| --- | ---: | ---: | ---: | ---: |
| Qt Safe Coder | 459 / 459 | 0 | 100% | 100% |
| Clang Static Analyzer 19.1.7 | 210 / 459 | 0 | 100% | 45.8% |

Both runs start at the selected Juliet entry. Qt Safe Coder uses the
shared C/C++ lowerer with a Juliet adapter that models the suite's support
functions. Clang uses its default checkers without cross-translation-unit
analysis. See the [benchmark report](docs/juliet-uaf.md)
for the public dataset, file-level diagnostics, and reproduction commands.

## CWE verification roadmap

| Order | Weakness | Status or next verification work |
| ---: | --- | --- |
| 1 | CWE-416 Use-after-free | Benchmarked. All 459 Juliet case pairs matched their expected verdicts. |
| 2 | [CWE-415 Double free](docs/juliet-double-free.md) | Benchmarked. Detected 928 of 962 bad entries (96.5%). The other 34 were inconclusive. |
| 3 | CWE-762 Mismatched allocation and deallocation | In progress. A local smoke test matched all 3 sampled Juliet pairs. The full 3,564-case sweep is pending. |
| 4 | CWE-761 Free of a pointer outside the start of a buffer | Planned. Track the pointer's offset from the allocation base. |
| 5 | CWE-590 Free of memory not on the heap | Planned. Track whether a pointer refers to heap, stack, or static storage. |
| 6 | CWE-476 Null pointer dereference | Planned. Carry null-check results along each path. |

### Additional CWE targets

| Area | CWE targets | Verification work |
| --- | --- | --- |
| Bounds | CWE-125 out-of-bounds read and CWE-787 out-of-bounds write | Track allocation size, pointer offset, and access width. Start with Juliet CWE-126, CWE-127, and CWE-124, then cover stack and heap buffer overflows (CWE-121 and CWE-122). |
| Initialization | CWE-457 uninitialized variable and CWE-908 uninitialized resource | Track whether each read is preceded by initialization on every reachable path. Start with CWE-457. |
| Allocation size arithmetic | CWE-190 integer overflow, CWE-131 incorrect buffer size, and CWE-680 integer overflow to buffer overflow | Check size calculations, narrowing conversions, and overflow before allocation and indexing. |
| Type confusion | CWE-704 incorrect type conversion and CWE-843 access through an incompatible type | Check casts, alignment, active union members, and the types that may legally access an object. |
| Data races | CWE-362 race condition and CWE-820 missing synchronization | Model shared-memory reads and writes and the ordering provided by mutexes and thread joins. Start with standard C++ and POSIX threads. |

See the [detailed verification plan](docs/juliet-test-inventory.md#memory-safety-verification-plan)
for Juliet case counts and benchmark scope.

### Safe Rust–level memory safety goal

The comparison target is memory safety and data-race freedom for a
documented subset of C++ and Qt. Reaching that goal requires these
guarantees to hold together across a program.

| Verification area | Required guarantee |
| --- | --- |
| Ownership, moves, and borrowing | Track ownership transfers and the validity of borrowed references, iterators, views, and callback captures. Enforce rules for mutable access and invalidate borrows when an owner is destroyed or storage is replaced. |
| Object and reference validity | Check lifetime, alignment, effective object type, and initialization before access. Model pointer provenance and which allocation or subobject a pointer may refer to. |
| Scope exit and cleanup | Check destruction and ownership transfer through early returns, exceptions, partial construction, and container changes. Include Qt parent ownership and deferred destruction. |
| Thread transfer and shared access | Check which objects may move between threads and which may be shared. Model mutexes, atomics, thread lifetimes, and Qt thread affinity after the standard C++ and POSIX baseline. |
| Libraries, raw pointers, and FFI | Require explicit contracts for operations whose safety relies on caller obligations, including raw-pointer APIs, foreign calls, and unmodeled libraries. Propagate unresolved obligations as `UNKNOWN`. |
| Source-to-IR and whole-program coverage | Define the supported source subset and validate that lowering preserves the safety-relevant behavior across translation units, calls, and callbacks. Prove the IR checks for that model and document the assumptions behind each result. |

[The Rust Reference on undefined behavior](https://doc.rust-lang.org/reference/behavior-considered-undefined.html) ·
[The Rustonomicon on thread-safety traits](https://doc.rust-lang.org/nomicon/send-and-sync.html)

## Documentation

- [Phase 0](docs/phase-0.md) covers the IR, soundness proof, C++ translation assumptions, and research roadmap.
- [UAF comparison](docs/uaf-comparison.md) records the Clang Static Analyzer baseline and how to reproduce it.
- [Juliet test case inventory](docs/juliet-test-inventory.md) lists all 118 CWE categories and counts for the 64,123 C/C++ cases in Juliet 1.3.
- [Clang frontend](docs/clang-frontend.md) covers supported C++ constructs, explicit paths, and function summaries.
- The GitHub Wiki contains the Rust and MISRA C++ safety coverage comparison in [English](https://github.com/unseon/qt-safe-coder/wiki/Safety-Coverage-%E2%80%94-Comparison-with-Rust-and-MISRA-C%2B%2B) and [Korean](https://github.com/unseon/qt-safe-coder/wiki/Safety-Coverage-%E2%80%94-Rust-%EB%B0%8F-MISRA-C%2B%2B-%EB%B9%84%EA%B5%90).

## License and affiliation

Apache License 2.0. See [LICENSE](LICENSE).

This is an independent research project, not an official Qt product or an endorsement by The Qt Company.
