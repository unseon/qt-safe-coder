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

## Documentation

- [Phase 0](docs/phase-0.md) covers the IR, soundness proof, C++ translation assumptions, and research roadmap.
- [UAF comparison](docs/uaf-comparison.md) records the Clang Static Analyzer baseline and how to reproduce it.
- [Juliet test case inventory](docs/juliet-test-inventory.md) lists all 118 CWE categories and counts for the 64,123 C/C++ cases in Juliet 1.3.
- [Memory safety verification plan](docs/juliet-test-inventory.md#memory-safety-verification-plan) prioritizes the next Juliet benchmarks, starting with double free.
- [Clang frontend](docs/clang-frontend.md) covers supported C++ constructs, explicit paths, and function summaries.
- The GitHub Wiki contains the Rust and MISRA C++ safety coverage comparison in [English](https://github.com/unseon/qt-safe-coder/wiki/Safety-Coverage-%E2%80%94-Comparison-with-Rust-and-MISRA-C%2B%2B) and [Korean](https://github.com/unseon/qt-safe-coder/wiki/Safety-Coverage-%E2%80%94-Rust-%EB%B0%8F-MISRA-C%2B%2B-%EB%B9%84%EA%B5%90).

## License and affiliation

Apache License 2.0. See [LICENSE](LICENSE).

This is an independent research project, not an official Qt product or an endorsement by The Qt Company.
