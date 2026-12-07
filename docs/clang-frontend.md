# Clang frontend

[`Translate-Cpp.ps1`](../Translate-Cpp.ps1) converts C++ source into lifetime IR.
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
preprocessor directives other than the leading headers described below, and
unsupported AST shapes produce a single
`unsupported` instruction with exit code 2, as do Clang syntax errors. The
converter does not compile or run the C++ program.

With Clang and the pinned Lean toolchain on PATH, run in PowerShell:

```powershell
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/safe.cpp |
    Set-Content -Encoding ascii translated.ir
lake exe qt-safe-coder translated.ir
```

On Windows x64 with Clang 15.0.1, the frontend emitted the existing fixture IR for both C++ examples. The Lean checker returned PASS (0) for the safe one and FAIL (1) for the unsafe one. The frontend is an experimental C++-to-IR translation. The machine-checked theorem covers the resulting typed IR.

## Borrowing from `std::unique_ptr<int>`

This straight-line subset requires a leading `#include <memory>` and Clang
with C++ standard library headers available. Each owner is a local
`std::unique_ptr<int>` initialized by `std::make_unique<int>` with an integer
literal. The initial target has one owner.

| Source operation | Lifetime IR |
| --- | --- |
| `auto owner = std::make_unique<int>(42);` | `alloc owner` |
| `int* borrowed = owner.get();` | `alias borrowed owner` |
| `owner.reset();` on a nonempty owner | `free owner` |
| `int value = *borrowed;` | `read borrowed` |

Empty owners stay empty after repeated `reset()`. Raw aliases survive reset and
still refer to the destroyed object. `get()` on an empty owner yields
`UNKNOWN` because the IR has no null pointer model.

For an unconditional nested block, the translator emits `free` for each
nonempty owner at the closing brace, in reverse declaration order. It
accepts `borrowed = owner.get();` for a previously declared local `int*`,
including one initialized with `nullptr`. Reading through the pointer before
it acquires a tracked binding yields `UNKNOWN`. After a block exits, a
pointer declared outside it retains its alias to the now-destroyed object.

With optional `#include <utility>` immediately after `<memory>`, the frontend
also recognizes move construction from a tracked owner with `std::move`. The
destination takes the existing object identity and the source becomes empty.
Move assignment and custom deleters remain unsupported.

The frontend expands a non-nested `for (int i = 0; i < N; ++i)` with a braced
body and a literal bound from 1 through 4. Each iteration has its own scope
and fresh allocated identities. The loop counter is used only for control.
A loop outside this subset is unsupported. Branches, early returns, and
manual deletion in a translation unit with `<memory>` remain unsupported.
Any remaining owners are destroyed at the end of `main`, after its final
modeled read. The frontend omits those destructor events because no supported
operation observes them.

| C++ example | Expected verdict |
| --- | --- |
| [Read before reset](../examples/unique-ptr-safe.cpp) | PASS (0) |
| [Read after reset](../examples/unique-ptr-unsafe.cpp) | FAIL (1) |
| [Custom deleter](../examples/unique-ptr-custom-deleter.cpp) | UNKNOWN (2) |
| [Read inside the owner's block](../examples/unique-ptr-scope-safe.cpp) | PASS (0) |
| [Read after the owner's block exits](../examples/unique-ptr-scope-unsafe.cpp) | FAIL (1) |

The proof still applies to the generated lifetime IR. The source-level claim
also assumes that the frontend recognizes the supported standard library
operations and preserves their lifetime effects.

## QObject parenting

With Clang and Qt 6 development headers installed, the frontend accepts a
single leading `#include <QObject>` followed by `main`.
It models the public Qt API's lifetime effects.

| Supported source operation | Lifetime IR |
| --- | --- |
| `new QObject()` or `new QObject(nullptr)` in a local pointer declaration | `alloc` |
| `new QObject(parent)` in a local pointer declaration | `child` |
| Initializing one local QObject pointer from another | `alias` |
| `object->setParent(parent)` | `set-parent` |
| `object->setParent(nullptr)` | `detach` |
| `delete object` | `free` |
| `object->parent();` with its result discarded | `read` of the receiver |

With `int main(int argc, char**)`, one construction can choose between
two tracked parent pointers with `new QObject(argc > k ? a : b)`, where
`k` is an integer literal. This emits two full paths separated by `---`.
Use `lake exe qt-safe-coder --paths translated.ir` to check them together.
An unsupported condition produces `UNKNOWN`. See the
[branching fixture](../examples/qobject-choice-unsafe.cpp).

The translation assumes ordinary single-threaded Qt Core, successful
allocation, and no reentrant lifetime effects. The prototype uses the
resolved member calls in Clang's AST and the trusted Qt headers supplied in
`-QtInclude`. It does not translate the implementation of Qt's child list.
Other calls such as `deleteLater()`, other forms of control flow, and
stack-allocated QObjects are outside the automatic frontend subset.

```sh
export QT_INCLUDE="$(pkg-config --variable=includedir Qt6Core)"
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/qobject-detach.cpp -QtInclude "$QT_INCLUDE" > translated.ir
lake exe qt-safe-coder translated.ir
bash tests/cpp-verdicts.sh
```

The regression cases verify `PASS` after detaching, `FAIL` after destroying
the replacement parent, and `UNKNOWN` for deferred deletion. The [separate
runtime example](../examples/qobject-reparent.cpp) observes the corresponding
synchronous lifetime events with `QPointer`.

### Explain a verdict

For the Qt subset, pass `-SourceLocations` to annotate IR reads and frees
with the C++ source file and line. `--explain` reports the first failed
instruction on stderr and, for a read after destruction, the earlier free
that ended the object's lifetime.

```sh
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/qobject-reparent-unsafe.cpp \
    -QtInclude "$QT_INCLUDE" -SourceLocations > translated.ir
lake exe qt-safe-coder --explain translated.ir
```

In this example the two locations are the read on line 14 and the free of
the owning ancestor on line 13. The verdict remains `FAIL` on stdout with
exit status 1. For unannotated IR, the checker displays IR file and line
numbers. `--explain` applies to a single straight-line IR file.

## One branch, two paths

[`conditional-free.cpp`](../examples/conditional-free.cpp) uses a single `if (argc > 1) delete p;` before reading through the alias `q`. The supported branch form is one comparison of the first argument of `main` with an integer literal using `>`, followed by a scalar delete and no `else`.

The frontend emits both paths as straight-line IR, separated by a line containing `---`. One path skips the delete and passes. The other executes the delete and fails at the same source read. Lean checks each path from its own initial state and returns FAIL for the whole file. PASS requires a nonempty list whose paths all pass. The theorem `checkPaths_sound` rules out UAF for every supplied path when the combined verdict is PASS. Path coverage of the original C++ is outside that theorem.

```powershell
pwsh -NoProfile -File ./Translate-Cpp.ps1 examples/conditional-free.cpp |
    Set-Content -Encoding ascii translated.paths.ir
lake exe qt-safe-coder --paths translated.paths.ir
```

Verified on Windows x64 with Clang 15.0.1 and Lean 4.19.0. The frontend output matched [the two-path fixture](../examples/conditional-free.paths.ir). The individual paths returned PASS (0) and FAIL (1), and the combined result was FAIL (1).

## Checking a use-after-free across function calls

In [the caller](../examples/summary-caller.cpp), `p` and `q` point to the same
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

The function is defined in [a separate file](../examples/summary-callee.cpp):

```cpp
void maybeFree(int* p)
{
    delete p;
}
```

Clang identifies the call and its argument. The frontend emits
[`summary-caller.effects.ir`](../examples/summary-caller.effects.ir):

```text
alloc p
alias q p
call maybeFree p
read q
```

The hand-written [function summary](../examples/summary-callee.effects) tells the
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
[`may-free p` followed by one `read q`](../examples/conditional-free.effects.ir),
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

See [Phase 0](phase-0.md) for the source guarantee, translation assumptions, and Linux regression tests.
