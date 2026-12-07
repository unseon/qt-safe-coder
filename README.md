# Qt Safe Coder

**AI generates. Lean verifies. C++ executes.**

An independent open-source research project exploring formally verified static analysis and AI-assisted code generation for C++ and Qt, powered by Lean 4.

## Vision

Combine AI-assisted development with mathematically grounded safety checks, while preserving the existing C++ compiler, SDK, and application runtime.

## Core architecture

Lean is the core safety engine. The goal is to implement executable analysis functions in Lean and prove their soundness against an explicitly defined program semantics. The same functions are then compiled and executed as the analysis engine.

```mermaid
flowchart TD
    A[AI or human-generated C++ code] --> B[Clang AST and CFG]
    B --> C[Safety IR]
    C --> D[Lean-based Safety Engine]
    C ~~~ P[Lean semantics and soundness proofs]
    P -.-> D
    D --> E[PASS / FAIL / UNKNOWN]
    E -->|Correction or further analysis| A
    E -->|PASS within supported scope| F[Existing C++ build toolchain]
    F --> G[Native application]
```

Proofs are checked during analyzer development. The compiled analysis functions run when analyzing application code; Lean is not required in the resulting application runtime.

A PASS result is intended to guarantee the specified safety property under the supported semantics and assumptions. FAIL indicates a failed safety check, not necessarily a confirmed defect. UNKNOWN indicates insufficient information or unsupported behavior. The correctness of source-to-IR translation, external API models, and the execution toolchain must also be addressed.

## Research roadmap

1. **C++ core:** Start with a restricted subset of C++ and use-after-free detection. Define operational semantics, implement an executable checker, and prove its soundness.
2. **STL:** Extend the model to smart pointers, containers, and iterator lifetimes.
3. **Qt:** Model QObject ownership, deferred destruction, signal-slot connections, callbacks, and thread affinity.
4. **Extended safety:** Investigate spatial memory safety, resource management, concurrency, and numerical safety.
5. **AI-assisted development:** Integrate deterministic analysis feedback into code generation, correction, and review workflows.

## Initial proof of concept

The first milestone is to analyze examples such as:

```cpp
int main()
{
    int* p = new int(42);
    int* q = p;
    delete p;
    return *q; // Use-after-free
}
```

The research will establish a minimal Safety IR, a Lean-based checker, a soundness theorem, and a Clang-based translation path, supported by positive and negative tests.

## Status

Experimental research. The architecture and roadmap describe intended work, not implemented or proven capabilities. No production safety guarantees are claimed.

## References

- [Lean 4](https://lean-lang.org/)
- [Clang](https://clang.llvm.org/)
- [Qt](https://www.qt.io/)
- [Safe-C project](https://github.com/safe-c-project/safe-c) — a candidate for investigation and reuse.

## License and affiliation

Apache License 2.0. See [LICENSE](LICENSE).

This is an independent research project, not an official Qt product or an endorsement by The Qt Company.
