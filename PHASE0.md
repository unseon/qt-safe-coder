# Phase 0 — straight-line use-after-free checker

The checker runs on hand-written lifetime IR. `QtSafeCoder.lean` defines the
operational semantics as inductive rules (`Step`, `ReachesUAF`) independently
of the executable checker (`checkStep`, `checkFrom`, `check`). The semantics
and checker share only the IR, state, and primitive updates.

## Model

| IR instruction | Operational meaning |
| --- | --- |
| `alloc p` | Create a fresh live object and bind `p` to it. |
| `alias q p` | Copy the object identity bound to `p` into `q`, even if the object is dead. |
| `free p` | Mark the live object bound to `p` dead. All aliases retain their bindings. |
| `read p` | Take a normal step for a live object and a UAF fault step for a dead object. |

Execution starts with no bindings and no live objects. Allocation always
succeeds and assigns a new identity, including when the destination is
rebound. Reads model a liveness observation without values. Each instruction
executes once, in order. Unsupported instructions, unbound operands, and
frees of dead objects have no operational transition.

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

## Paired C++ examples

[`safe.cpp`](examples/safe.cpp) and [`unsafe.cpp`](examples/unsafe.cpp) are
paired with the corresponding hand-written IR fixtures in the same directory.
Both bind `q` to the object allocated through `p`. In the safe example the
read through `q` precedes deletion through `p`. In the unsafe example it
follows deletion. The IR records those lifetime operations and omits C++ values
and return behavior.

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
translation modes documented in [README.md](README.md). Qt lifetimes,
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

The tests compare generated IR with the reference fixtures for the safe and
unsafe sources, then check the verdict and exit code for all three sources.
The unsupported fixture contains a loop, which the frontend rejects. Clang
only parses the inputs. The unsafe fixture is never executed.
