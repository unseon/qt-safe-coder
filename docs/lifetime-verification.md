# Lifetime verification cases

This page records what the current tests cover. The unsafe source fixtures
run through static analysis. Runtime observations use guarded access or
destruction markers to observe lifetime without dereferencing dead objects.

| Case | Verification | Expected results |
| --- | --- | --- |
| Runtime parent choice | Clang frontend emits both paths from one conditional parent expression. | With one parent destroyed, the paths return FAIL and PASS, and the combined verdict is FAIL. With the read before either parent is destroyed, both paths pass. |
| Unique pointer move construction | Clang frontend emits an alias for the new owner and leaves the old owner empty. | Resetting the old owner preserves the borrow. Resetting the new owner ends it. |
| Erasing a raw pointer from a vector | Qt runtime observation and automatic translation of the restricted fixture. | Erase preserves the QObject. Destruction of its Qt parent still ends its lifetime. |
| Erasing an owning vector element | C++ runtime observation and automatic translation of the restricted fixture. | The removed pointee dies. The remaining pointee and its borrow survive. |
| Vector reallocation | C++ runtime observation compares capacity and live addresses. Generated IR represents the old buffer as a destroyed owner of its value elements. | A value borrow is valid when the buffer stays and invalidated by reallocation. Pointee identity survives movement of unique pointer elements. |
| Deferred deletion | Qt runtime observation and automatic translation of the explicit delivery point. | Scheduling leaves the object alive until the modeled delivery. A later read faults. Delivery without a pending deletion is UNKNOWN. |
| Queued callback captures | Qt runtime observation and automatic translation of the restricted queued call. | A live context still receives the callback when a separate capture dies. An unguarded read fails, while a guard skips it. A dead context suppresses invocation. |
| Bounded allocation loop | Clang expands a restricted constant-bound loop and emits each iteration's scope-exit destruction. | Reads inside the iterations pass. A retained borrow used after the loop fails. A bound above the accepted limit is UNKNOWN. |

## Scope of the evidence

The vector and event fixtures now generate IR from restricted source forms.
General capacity and iterator analysis, general event ordering, callback
bodies beyond one modeled access, and concurrent execution remain open.
See [the lowering guide](lifetime-ir-lowering.md) for exact supported forms. The callback branch in
`check_sound` covers the modeled fault in supplied IR.

The branch tests also compare generated IR against reference paths.
Removing the free, changing the selected parent, or omitting the failing
path produces PASS in a deliberately altered IR. These controls show what
the source-to-IR regression must catch.

## Run the checks

With the pinned Lean toolchain, Clang, PowerShell, and Qt 6 development
headers on Linux, run from the repository root:

```sh
lake build
lake env lean Tests.lean
export QT_INCLUDE="$(pkg-config --variable=includedir Qt6Core)"
bash tests/cpp-verdicts.sh
c++ -std=c++17 tests/lifetime-observations.cpp $(pkg-config --cflags --libs Qt6Core) -o /tmp/qt-lifetime-observations
/tmp/qt-lifetime-observations
```
