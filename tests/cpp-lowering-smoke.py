"""Exercise the shared lowerer without any Juliet inputs or support contracts."""

from pathlib import Path
from tempfile import TemporaryDirectory

from cpp_to_ir import inner, kind, lower_program, prepare_translation_unit, read_ast


with TemporaryDirectory() as directory:
    source = Path(directory) / "lifetime.cpp"
    source.write_text("void sample() { int *p; p = new int; delete p; }\n")
    ast = read_ast("clang", source, source.parent)
    entries = [node for node in inner(ast) if kind(node) == "FunctionDecl"
               and node.get("name") == "sample"]
    assert len(entries) == 1
    entry, = entries
    unit = prepare_translation_unit(
        ast, source, entries, entries, None,
        namespace_name=None, class_header=None, trusted_include_origins=set(),
        printer_names={}, record_fields={}, record_pointer_aliases={},
        integers={}, predicates={}, random_predicate=None,
    )
    assert lower_program([unit], entry["id"]) == "alloc object_0\nfree object_0"
