# Phase 0 — straight-line use-after-free checker

The checker runs on hand-written lifetime IR. `QtSafeCoder.lean` defines the
operational semantics as inductive rules (`Step`, `ReachesUAF`) independently
of the executable checker (`checkStep`, `checkFrom`, `check`). The semantics
and checker share only the IR, state, and primitive updates.

## Model

| IR instruction | Operational meaning |
| --- | --- |
| `alloc p` | Create a fresh live object and bind `p` to it. |
| `child c p` | Create a fresh live child of the live object bound to `p` and bind `c` to it. |
| `set-parent c p` | Move a live object and its descendants under another live object, if the move preserves a tree. |
| `detach c` | Remove a live object from its parent while preserving its descendants. |
| `alias q p` | Copy the object identity bound to `p` into `q`, even if the object is dead. |
| `free p` | Mark the live object bound to `p` and all its descendants dead. All aliases retain their bindings. |
| `read p` | Take a normal step for a live object and a UAF fault step for a dead object. |
| `schedule-delete p` | Mark a live object for later destruction. |
| `deliver-delete p` | Destroy a live object with a pending delete, including its descendants. |
| `queue id context capture` | Register one invocation with a live context and capture, recording their object identities. |
| `queue-guarded id context capture` | Register an invocation that checks the captured object's liveness before access. |
| `invoke id` | Consume an invocation. Skip it if its context is dead. With a live context, accessing a dead unguarded capture is a UAF. |

Execution starts with no bindings and no live objects. Allocation always
succeeds and assigns a new identity, including when the destination is
rebound. Reads model a liveness observation without values. Each instruction
executes once, in order. Unsupported instructions, unbound operands, frees
of dead objects, child creation under a dead parent, and invalid parent
changes have no operational transition.

The CLI accepts one instruction per line with space or tab separators.
Blank lines are ignored. Unrecognized lines or wrong operand counts become
unsupported instructions. The checker stops at the first fault or unsupported
step.

| Verdict | Exit code | Meaning |
| --- | --- | --- |
| PASS | 0 | Every instruction completed in the checker. |
| FAIL | 1 | A read encountered a dead object. |
| UNKNOWN | 2 | An unsupported instruction, unbound operand, or dead-object free prevented checking the remaining program. |

## Soundness

```lean
theorem check_sound (accepted : check program = .pass) :
    ¬ ReachesUAF initial program
```

`ReachesUAF` describes a fault reached after a sequence of successful
operational steps. The proof inducts on that sequence, showing that every
reachable UAF forces `check` to return FAIL. Thus PASS rules out a reachable
UAF in this semantics. The audit in `Tests.lean` reports that the theorem
depends on no axioms.

The theorem concerns the typed IR and Lean checker. The trusted components for
the executable include the CLI parser, compiler, and runtime.

## Build and verification

With the pinned Lean 4 toolchain on PATH, run from the repository root:

```sh
lake build
lake env lean Tests.lean
lake exe qt-safe-coder examples/safe.ir
lake exe qt-safe-coder examples/unsafe.ir
lake exe qt-safe-coder examples/unknown.ir
```

Verified with Lean 4.19.0 and Lake 5.0.0-6caaee8 on Windows x64 using the
official Lean release archive. `lake build` compiled and linked
`.lake/build/bin/qt-safe-coder.exe`. The Lean examples and axiom audit passed.
Direct execution of the binary returned the following results.

| Input | stdout | Exit code |
| --- | --- | --- |
| `examples/safe.ir` | PASS | 0 |
| `examples/unsafe.ir` | FAIL | 1 |
| `examples/unknown.ir` | UNKNOWN | 2 |

The Lean tests also construct a semantic UAF trace for the dangling-alias
example and cover rebinding, freeing through an alias, and invalid operands.

## Worked example — from C++ to IR

In [`safe.cpp`](../examples/safe.cpp), `p` and `q` point to the same object. The program reads through `q` while the object is still live, then deletes it through `p`.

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

The hand-written [`safe.ir`](../examples/safe.ir) preserves the order of the four lifetime operations.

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

The IR tracks object identity and liveness. The integer value `42`, the local `value`, and the return statement are outside this model. Running `lake exe qt-safe-coder examples/safe.ir` prints `PASS` and exits with code `0`. Moving the read after the delete creates the [unsafe example](../examples/unsafe.cpp), whose [IR](../examples/unsafe.ir) returns `FAIL`.

## C++ source guarantee

For the straight-line subset of single-threaded C++17 described below, a
`PASS` rules out use-after-free at every modeled dereference, provided that
the frontend preserves object identity, aliasing, deletion, and operation order.
This conditional claim combines the Lean theorem with a translation assumption.
The Clang AST and its translation to IR are trusted. The regression cases check
that assumption for specific sources.

The subset consists of local `int*` declarations initialized by scalar
`new int` with an integer literal or by another tracked local pointer, scalar
`delete`, reads through tracked pointers into local `int` variables, and a
final return of an integer literal, a tracked local value, or a tracked
dereference. The model assumes successful allocation and abstracts away integer
values and return values. Branches and external-call summaries have separate
translation modes documented in [the Clang frontend guide](clang-frontend.md). Qt lifetimes,
concurrency, and general C++ semantics are outside this guarantee.

The frontend emits a single `unsupported` instruction and exits with 2 for
unsupported syntax. The checker turns that instruction into `UNKNOWN` (2).
Run the Linux end-to-end checks from the repository root with Clang (`clang`),
PowerShell (`pwsh`), and the pinned Lean toolchain on PATH:

```sh
lake build
lake env lean Tests.lean
bash tests/cpp-verdicts.sh
```

The tests compare generated IR with reference fixtures and check verdicts and
exit codes for both the raw pointer and [unique pointer](clang-frontend.md#borrowing-from-stdunique_ptrint)
cases. Clang only parses the inputs. The unsafe fixtures are never executed.

## QObject parent ownership

The IR models ownership trees on one thread. A child acquires its initial
parent at construction, and ownership follows object identity even if a
pointer variable is rebound. The `set-parent` and `detach` instructions model
successful calls to `QObject::setParent(p)` and `QObject::setParent(nullptr)`.
They update the parent chain for the entire subtree and preserve the
identity and liveness of every object. Attempts to form a cycle or use dead
objects for parenting yield `UNKNOWN`.

A `free` models completed synchronous destruction. A subsequent read
through an alias to a destroyed descendant is a UAF. Access during
destruction, callbacks during parenting, cross-thread parenting, signals,
and deferred deletion are outside this model.

The [Qt runtime example](../examples/qobject-parent.cpp) uses `QPointer` to
observe descendant liveness on either side of parent destruction. The two
IR fixtures represent a raw borrow under the same ownership tree. Only the
IR attempts the read after destruction. The guarded runtime example is
paired manually with those fixtures.

From the repository root, with Qt 6 development headers installed:

```sh
c++ -std=c++17 examples/qobject-parent.cpp $(pkg-config --cflags --libs Qt6Core) -o /tmp/qt-parent-demo
/tmp/qt-parent-demo
lake exe qt-safe-coder examples/qobject-parent-safe.ir
lake exe qt-safe-coder examples/qobject-parent-unsafe.ir
```

The [reparenting runtime example](../examples/qobject-reparent.cpp)
observes both a child and its descendant through guarded pointers. The
[detach IR](../examples/qobject-detach.ir) passes after the old parent is
destroyed. The [reparenting IR](../examples/qobject-reparent-unsafe.ir) passes its
first read after old-parent destruction and fails its second read after
new-parent destruction. These IRs describe the Qt API's lifetime effects
directly.

The [Clang frontend guide](clang-frontend.md#qobject-parenting) shows how to
generate the detach and reparent IR from restricted Qt C++ source.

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
