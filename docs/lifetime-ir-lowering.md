# Translating container and Qt event lifetimes to IR

The first experiment covers five fixture pairs for vector erasure, vector
reallocation, deferred destruction, and queued captures. Clang 19.1.7 parsed
all ten sources against Qt 6.8.2. The frontend now generates lifetime IR
for the restricted forms in these fixtures. The checked-in reference IR
records the expected effects and is compared against the generated IR.

## Resolve calls and preserve the information needed to check them

Use canonical types, resolved declarations, and AST source ranges. For
example, a member call named `erase` needs the instantiated vector element
type and the concrete destination iterator. A call named `invokeMethod`
needs the resolved Qt overload and connection mode. The filtered JSON dump
used by the prototype shows local declarations and referenced declaration IDs,
but a general resolver also needs the declarations those IDs refer to. A
production frontend can obtain this through Clang LibTooling. A prototype can
restrict accepted AST forms and trusted headers as the current frontend does.

| Source pattern | Evidence in the fixture AST | Effect to emit once proved |
| --- | --- | --- |
| `vector<QObject*>::erase(v.begin())` | Canonical vector type in `VarDecl`, `CXXMemberCallExpr` for both `erase` and `begin`, tracked vector identity | Update the slot sequence and invalidate applicable iterator and slot references. Preserve the object identities and Qt parent relationships of the pointees. |
| `vector<unique_ptr<int>>::erase(v.begin())` | Owning element type, resolved `operator[]` and `get` for the borrowed element, both iterator calls refer to the same vector | End the erased element's pointee lifetime with `free`. Shift remaining ownership records and preserve their pointee identities. |
| `v.reserve(v.capacity())` and `v.reserve(v.capacity() + 1)` | `reserve`, `capacity`, and `front` member calls. The expanding argument is an addition with literal 1. | For unchanged capacity preserve the buffer and borrows. For proven growth, end the old buffer lifetime and allocate a fresh one. Value element borrows refer into the old buffer. Heap pointees owned through moved unique pointers retain their identities. |
| `object->deleteLater()` then `sendPostedEvents(nullptr, QEvent::DeferredDelete)` | Resolved Qt member call, static call, and exact event enumerator | Emit `schedule-delete` at the first call. Emit `deliver-delete` at a supported delivery point for known pending objects. |
| Queued `QMetaObject::invokeMethod` with a lambda | Resolved overload, `LambdaExpr` with capture initialization and body, exact `Qt::QueuedConnection`; delivery has `QEvent::MetaCall` and a context argument | Emit `queue` or `queue-guarded` with the context and capture identities. Emit `invoke` when that queued call is delivered. |

## Implemented subset and remaining limits

1. Track one local vector as an ordered sequence of slots or as a value
   buffer with one initialized element.
   A slot can store a value, a raw object pointer, or a unique owner. Keep the
   object identity distinct from the slot identity. For a raw QObject pointer
   vector, accept a singleton initializer and `erase(begin())`. For an owning
   vector, accept visible pushes of `make_unique<int>`, `erase(begin())`, and
   constant-index `get()`. General iterator use remains unsupported.
2. Accept `reserve(v.capacity())` and `reserve(v.capacity() + 1)` on the
   same singleton value vector. The emitted trace describes normal completion.
   Unsupported expressions, including an unrelated literal reserve argument,
   yield UNKNOWN. Propagating exceptions cannot reach a subsequent access in
   this subset. A general capacity analysis is future work.
3. Use an explicit single-threaded Qt event subset with a local
   `QCoreApplication` in `main(int, char**)`. Recognize one outstanding
   deletion or queued invocation of the tested forms and explicit delivery by
   `sendPostedEvents` with its matching event type. Bind a by-value capture
   to its object independently of its context. Accept the guard only when it
   tests the same captured `QPointer` used by the sole access. Unsupported
   callback bodies, delivery points, and overlapping events yield UNKNOWN.

The prototype checks resolved AST shapes against the restricted declarations
and trusted headers. General declaration resolution, iterator tracking, and
arbitrary event order are future work. The fixture comparisons check that the
generated IR retains the expected ownership and ordering effects.

## Reproduce the reference cases

The [fixture directory](../examples/lifetime-comparison/) contains the
C++ and reference IR. From the repository root, with the pinned Lean
toolchain, Clang, PowerShell, GCC, and Qt 6 development headers:

```bash
set -euo pipefail
QT_INCLUDE=${QT_INCLUDE:-$(pkg-config --variable=includedir Qt6Core)}
test -f "$QT_INCLUDE/QtCore/QObject"
scratch=$(mktemp -d)
printf 'Logs and generated IR: %s\n' "$scratch"
lake build

for source in examples/lifetime-comparison/*.cpp; do
    name=${source##*/}
    name=${name%.cpp}
    printf '\n=== %s ===\n' "$name"
    clang --driver-mode=g++ --analyze -std=c++17 \
        -I "$QT_INCLUDE" -I "$QT_INCLUDE/QtCore" \
        -Xanalyzer -analyzer-output=text -o /dev/null "$source" \
        > "$scratch/$name.clang.log" 2>&1
    g++ -std=c++17 -O0 -fanalyzer -I "$QT_INCLUDE" -I "$QT_INCLUDE/QtCore" \
        -c "$source" -o "$scratch/$name.o" > "$scratch/$name.gcc.log" 2>&1
    cat "$scratch/$name.clang.log" "$scratch/$name.gcc.log"

    pwsh -NoProfile -File ./Translate-Cpp.ps1 "$source" -QtInclude "$QT_INCLUDE" \
        > "$scratch/$name.ir"
    diff -u "${source%.cpp}.ir" "$scratch/$name.ir"
    code=0
    verdict=$(lake exe qt-safe-coder "$scratch/$name.ir") || code=$?
    case "$name:$verdict:$code" in
        *-safe:PASS:0|*-unsafe:FAIL:1) ;;
        *) exit 1 ;;
    esac
    printf 'Source: %s (%s).\n' "$verdict" "$code"
done
```

Only the [guarded runtime observer](../tests/lifetime-observations.cpp)
is used to confirm runtime lifetime events. The fixtures that describe dead
accesses are analyzed without executing them. See
[UAF comparison](uaf-comparison.md#container-and-event-probes) for the
recorded analyzer results.
