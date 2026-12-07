# C++ and Qt code

When generating, editing, or reviewing C++ or Qt code in this repository, apply the Qt Safe Coder guidance by default. Read [the skill](.agents/skills/qt-safe-coder/SKILL.md) when the work creates or changes ownership, borrows, object lifetimes, signal connections, or deferred callbacks.

- Prefer RAII and make ownership clear. Check that every affected pointer, reference, view, or callback capture stays valid through its last use.
- Preserve Qt parent ownership and account for queued callbacks and deferred deletion when they affect lifetime.
- Apply the Phase 0 checker to lifetime-sensitive fragments when the straight-line IR can represent the relevant operations. Report the result for the checked IR and identify any lifetime behavior outside the model. Treat the existing unsafe fixtures as intentional negative examples.

# Source lowering and benchmarks

- Put reusable C/C++ AST-to-IR rules in `tools/cpp_to_ir.py`. This includes allocation, release, aliasing, control flow, library operations, and object lifetime.
- Keep `tools/juliet_to_ir.py` limited to Juliet file and entry selection, support-header contracts, and its CLI. Pass the contracts to the shared lowerer explicitly. Keep suite names and benchmark labels out of the shared lowerer and never use expected verdicts to lower an entry.
- When publishing a tool comparison, state which adapter or API contracts each configuration uses and which translation units it can inspect.
