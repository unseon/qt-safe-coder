# C++ and Qt code

When generating, editing, or reviewing C++ or Qt code in this repository, apply the Qt Safe Coder guidance by default. Read [the skill](.agents/skills/qt-safe-coder/SKILL.md) when the work creates or changes ownership, borrows, object lifetimes, signal connections, or deferred callbacks.

- Prefer RAII and make ownership clear. Check that every affected pointer, reference, view, or callback capture stays valid through its last use.
- Preserve Qt parent ownership and account for queued callbacks and deferred deletion when they affect lifetime.
- Apply the Phase 0 checker to lifetime-sensitive fragments when the straight-line IR can represent the relevant operations. Report the result for the checked IR and identify any lifetime behavior outside the model. Treat the existing unsafe fixtures as intentional negative examples.
