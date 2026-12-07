---
name: qt-safe-coder
description: Generate, revise, or review C++ and Qt code for ownership and use-after-free risks using Qt Safe Coder. Use for pointer and reference lifetimes, borrowed views, QObject ownership, delayed callbacks, or explicit Phase 0 IR checks.
---

# Qt Safe Coder

## Generate lifetime-safe code

- Identify the owner of each relevant object and where its lifetime ends. Account for every borrow that can survive that point, including aliases, references, views, iterators, and callback captures.
- Prefer values, scope-bound ownership, and RAII. Use `std::unique_ptr` for exclusive heap ownership when needed. Use shared ownership when the design requires it. Preserve existing ownership and API contracts.
- Never access an object through any borrow after destruction or invalidation. Clearing one pointer leaves its aliases unchanged. Check container mutations that can invalidate stored borrows.
- For Qt, respect parent-owned QObject lifetimes and avoid introducing a second owning mechanism. Use context-bound signal connections when a callback depends on the context lifetime. For separately owned QObjects, check a `QPointer` at the point of deferred use where thread-affinity assumptions allow it. Include queued delivery, `deleteLater()`, and thread affinity in review when they affect lifetime.

## Check what Phase 0 can model

1. Locate the Qt Safe Coder checkout by finding `PHASE0.md` and `lakefile.toml`. Read `PHASE0.md` for instruction syntax and use the paired C++/IR examples in `examples/` as the reference.
2. For a supported straight-line fragment, transcribe allocation, aliasing, free, and read into an IR file without changing their order. Preserve distinct object identities and all aliases relevant to the checked reads. State which source fragment the file represents. If the result depends on control flow, calls, unresolved lifetimes, or a Qt operation outside the model, report that scope as unverified. Keep such operations out of any PASS claim, and represent them as unsupported if included in the IR.
3. From the checkout root, run `lake exe qt-safe-coder <path-to-ir>` with the pinned toolchain. Read stdout and the exit code together. On FAIL (1), diagnose the modeled dead read, fix the generated source if the task calls for a fix, update the IR, and rerun. On UNKNOWN (2), explain what prevented checking. Usage, build, or tooling errors leave the check unrun.
4. Report the actual verdict and the IR scope. PASS (0) establishes absence of reachable UAF in the hand-transcribed IR. C++ and Qt lifetime review has its own evidence. Phase 0 provides neither verified C++ translation nor coverage of Qt runtime semantics.
