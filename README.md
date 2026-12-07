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

The examples include C++ counterparts paired with hand-written reference IR. See [Phase 0 details](PHASE0.md) for the model, assumptions, and full verification commands.

### Experimental Clang frontend

[`Translate-Cpp.ps1`](Translate-Cpp.ps1) converts C++ source into lifetime IR.
Clang parses and type-checks the source with `-fsyntax-only -Xclang -ast-dump=json`.
The converter walks the resulting abstract syntax tree (AST), starting at the
body of `main`. Lean takes the emitted IR and checks object liveness.

| C++ construct | What the converter looks for in the AST | IR emitted |
| --- | --- | --- |
| `int* p = new int(42);` | Pointer declaration with a scalar `CXXNewExpr` initializer | `alloc p` |
| `int* q = p;` | Pointer initializer with a `DeclRefExpr` referring to `p` | `alias q p` |
| `int value = *q;` or `return *q;` | A unary dereference whose operand refers to `q` | `read q` |
| `delete p;` | A scalar `CXXDeleteExpr` whose operand refers to `p` | `free p` |
| Supported `if` guarding a delete | An `IfStmt` with the supported argument-count condition and scalar delete | Two paths, or `may-free p` in effects mode |
| `maybeFree(p);` | A direct `CallExpr` referring to an external `void(int*)` declaration | `call maybeFree p` in effects mode |

For example, Clang's `DeclRefExpr` for `p` in `int* q = p;` points back to the
declaration of `p`. The converter uses that declaration ID to resolve the
reference. The IR records the alias operation, and Lean uses it to update the
pointer-to-object mapping when checking the program. For an external call, the
converter records the target and argument; Lean consults the supplied lifetime
summary when it reaches the call.

The prototype supports the AST shapes shown here and a final return. Arrays,
preprocessor directives, and unsupported AST shapes produce a single
`unsupported` instruction with exit code 2, as do Clang syntax errors. The
converter does not compile or run the C++ program.

With Clang and the pinned Lean toolchain on PATH, run in PowerShell:

```powershell
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/safe.cpp |
    Set-Content -Encoding ascii translated.ir
lake exe qt-safe-coder translated.ir
```

On Windows x64 with Clang 15.0.1, the frontend emitted the existing fixture IR for both C++ examples. The Lean checker returned PASS (0) for the safe one and FAIL (1) for the unsafe one. The frontend is an experimental C++-to-IR translation. The machine-checked theorem covers the resulting typed IR.

#### One branch, two paths

[`conditional-free.cpp`](examples/conditional-free.cpp) uses a single `if (argc > 1) delete p;` before reading through the alias `q`. The supported branch form is one comparison of the first argument of `main` with an integer literal using `>`, followed by a scalar delete and no `else`.

The frontend emits both paths as straight-line IR, separated by a line containing `---`. One path skips the delete and passes. The other executes the delete and fails at the same source read. Lean checks each path from its own initial state and returns FAIL for the whole file. PASS requires a nonempty list whose paths all pass. The theorem `checkPaths_sound` rules out UAF for every supplied path when the combined verdict is PASS. Path coverage of the original C++ is outside that theorem.

```powershell
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/conditional-free.cpp |
    Set-Content -Encoding ascii translated.paths.ir
lake exe qt-safe-coder --paths translated.paths.ir
```

Verified on Windows x64 with Clang 15.0.1 and Lean 4.19.0. The frontend output matched [the two-path fixture](examples/conditional-free.paths.ir). The individual paths returned PASS (0) and FAIL (1), and the combined result was FAIL (1).

#### Checking a use-after-free across function calls

In [the caller](examples/summary-caller.cpp), `p` and `q` point to the same
object. The call to `maybeFree(p)` comes before the read through `q`.

```cpp
void maybeFree(int* p);

int main()
{
    int* p = new int(42);
    int* q = p;
    maybeFree(p);
    return *q;
}
```

The function is defined in [a separate file](examples/summary-callee.cpp):

```cpp
void maybeFree(int* p)
{
    delete p;
}
```

Clang identifies the call and its argument. The frontend emits
[`summary-caller.effects.ir`](examples/summary-caller.effects.ir):

```text
alloc p
alias q p
call maybeFree p
read q
```

The hand-written [function summary](examples/summary-callee.effects) tells the
checker that the call may free the object passed as its argument:

```text
may-free maybeFree
```

Lean looks up that summary at `call maybeFree p`. Because `q` points to the same
object, the checker can no longer establish that the object is live at `read q`.

| Summary input | Result |
| --- | --- |
| `may-free maybeFree` | FAIL (1) |
| No summary for `maybeFree` | UNKNOWN (2) |

The same mode can represent the local conditional free as
[`may-free p` followed by one `read q`](examples/conditional-free.effects.ir),
so the IR can keep a single copy of code shared by both branches.

```powershell
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/summary-caller.cpp -Effects |
    Set-Content -Encoding ascii translated.effects.ir
lake exe qt-safe-coder --effects translated.effects.ir examples/summary-callee.effects
```

The effects mode accepts direct calls to external `void(int*)` functions.
Summaries use `preserve <name>` or `may-free <name>` and assume the function
affects no other caller object or binding. Duplicate or malformed summary
entries yield UNKNOWN. A FAIL in this mode means the checker lacks a definite
liveness guarantee. Summaries are supplied manually, and the machine-checked
soundness theorems cover the straight-line and explicit-path checkers.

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
