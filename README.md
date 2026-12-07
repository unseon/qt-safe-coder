# Qt Safe Coder

**AI generates. Lean verifies. C++ executes.**

An independent open-source research project exploring formally verified static analysis and AI-assisted code generation for C++ and Qt, powered by Lean 4.

## Phase 0 — verified use-after-free checker

The Lean 4 checker analyzes straight-line lifetime IR with allocation, pointer aliasing, free, and read. Lean checks a soundness theorem with no axiom dependencies. When the checker returns PASS, no use-after-free is reachable in the defined IR semantics.

### Worked example — from C++ to IR

In [`safe.cpp`](examples/safe.cpp), `p` and `q` point to the same object. The program reads through `q` while the object is still live, then deletes it through `p`.

```cpp
int main()
{
    int* p = new int(42);
    int* q = p;
    int value = *q;
    delete p;
    return value;
}
```

The hand-written [`safe.ir`](examples/safe.ir) preserves the order of the four lifetime operations.

```text
alloc p
alias q p
read q
free p
```

| C++ statement | IR | What the checker tracks |
| --- | --- | --- |
| `int* p = new int(42);` | `alloc p` | Bind `p` to a fresh live object. |
| `int* q = p;` | `alias q p` | Bind `q` to the same object as `p`. |
| `int value = *q;` | `read q` | Check that the object reached through `q` is live. |
| `delete p;` | `free p` | Mark the shared object dead. |

The IR tracks object identity and liveness. The integer value `42`, the local `value`, and the return statement are outside this model. Running `lake exe qt-safe-coder examples/safe.ir` prints `PASS` and exits with code `0`. Moving the read after the delete creates the [unsafe example](examples/unsafe.cpp), whose [IR](examples/unsafe.ir) returns `FAIL`.

### What Lean checks and proves

The checker processes the IR in order. Its state maps pointer names to object IDs (`s.env`) and object IDs to liveness flags (`s.live`). Aliasing copies the object ID, so freeing through `p` changes the liveness that a later read through `q` observes.

This is the read case of [`checkStep`](QtSafeCoder.lean):

```lean
  | .read ptr =>
    match s.env ptr with
    | some obj => if s.live obj then .ok s else .error .fail
    | none => .error .unknown
```

A live object allows execution to continue. A dead object gives FAIL. A pointer with no binding gives UNKNOWN.

The operational semantics defines faults independently of the checker. Its UAF rule says that reading a bound pointer whose object is dead takes a fault step. `ReachesUAF` means that such a fault can occur after zero or more successful steps. Lean checks this theorem:

```lean
theorem check_sound (accepted : check program = .pass) : ¬ ReachesUAF initial program := by
  intro fault
  have rejected := checkFrom_rejects_uaf fault
  change check program = .fail at rejected
  rw [accepted] at rejected
  cases rejected
```

The proof follows any semantic execution that reaches a UAF and shows that the checker must return FAIL. Since PASS and FAIL are distinct, PASS rules out every such execution for the given IR. The theorem applies to all programs in the defined IR semantics. The axiom audit in [`Tests.lean`](Tests.lean) reports no dependencies. A guarantee about C++ source also requires a sound translation to IR.

### Build and test results

| Example | Lifetime operation | Result |
| --- | --- | --- |
| [Safe](examples/safe.ir) | Read through an alias before freeing the object | PASS (0) |
| [Unsafe](examples/unsafe.ir) | Read through an alias after freeing the object | FAIL (1) |
| [Unsupported](examples/unknown.ir) | Encounter an unsupported operation | UNKNOWN (2) |

Verified on Windows x64 with Lean 4.19.0. The native executable produced all three expected results, and the Lean tests and axiom audit passed.

```sh
lake build
lake env lean Tests.lean
lake exe qt-safe-coder examples/safe.ir
```

The examples include C++ counterparts paired with hand-written IR. The theorem applies to the typed IR. Clang-to-IR translation and C++ and Qt integration remain future work. See [Phase 0 details](PHASE0.md) for the model, assumptions, and full verification commands.

## Vision

Combine AI-assisted development with mathematically grounded safety checks, while preserving the existing C++ compiler, SDK, and application runtime.

## Target architecture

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

1. **C++ core:** Build on the verified lifetime IR and investigate translation from a restricted subset of C++.
2. **STL:** Extend the model to smart pointers, containers, and iterator lifetimes.
3. **Qt:** Model QObject ownership, deferred destruction, signal-slot connections, callbacks, and thread affinity.
4. **Extended safety:** Investigate spatial memory safety, resource management, concurrency, and numerical safety.
5. **AI-assisted development:** Integrate deterministic analysis feedback into code generation, correction, and review workflows.

## References

- [Lean 4](https://lean-lang.org/)
- [Clang](https://clang.llvm.org/)
- [Qt](https://www.qt.io/)
- [Safe-C project](https://github.com/safe-c-project/safe-c) — a candidate for investigation and reuse.

## License and affiliation

Apache License 2.0. See [LICENSE](LICENSE).

This is an independent research project, not an official Qt product or an endorsement by The Qt Company.
