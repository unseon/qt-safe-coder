"""Exercise the shared lowerer without any Juliet inputs or support contracts."""

from pathlib import Path
from tempfile import TemporaryDirectory

from cpp_to_ir import inner, kind, lower_program, prepare_translation_unit, read_ast, trivial_scalar_record_fields


with TemporaryDirectory() as directory:
    source = Path(directory) / "lifetime.cpp"
    source.write_text(
        "#include <new>\n"
        "struct Pair { int first; int second; };\n"
        "void sample() { int *p; p = new int; delete p; }\n"
        "void stack_storage() { int value; int *p = &value; delete p; }\n"
        "void static_storage() { static int values[2]; int *p = values; delete[] p; }\n"
        "void record_storage() { Pair value; value.first = 1; Pair *p = &value; delete p; }\n"
        "void placement_storage() { char buffer[1]; char *p = new (buffer) char; delete p; }\n"
    )
    ast = read_ast("clang", source, source.parent)
    entries = [node for node in inner(ast) if kind(node) == "FunctionDecl"
               and node.get("name") in {"sample", "stack_storage", "static_storage", "record_storage", "placement_storage"}]
    entries = {node["name"]: node for node in entries}
    assert set(entries) == {"sample", "stack_storage", "static_storage", "record_storage", "placement_storage"}
    fields = trivial_scalar_record_fields([
        (node, "Pair *") for node in inner(ast)
        if kind(node) == "CXXRecordDecl" and node.get("name") == "Pair"
    ])
    unit = prepare_translation_unit(
        ast, source, list(entries.values()), list(entries.values()), None,
        namespace_name=None, class_header=None, trusted_include_origins=set(),
        printer_names={}, record_fields=fields, record_pointer_aliases={},
        integers={}, predicates={}, random_predicate=None,
    )
    assert lower_program([unit], entries["sample"]["id"]) == "alloc object_0\nfree object_0"
    for name, release in (("stack_storage", "new"), ("static_storage", "new-array")):
        assert lower_program([unit], entries[name]["id"], track_storage_origin=True) == (
            f"alloc-non-heap object_0\nrelease-family object_0 {release}"
        )
    assert lower_program([unit], entries["record_storage"]["id"], track_storage_origin=True) == (
        "alloc-non-heap object_0\nread object_0\nrelease-family object_0 new"
    )
    assert lower_program([unit], entries["placement_storage"]["id"], track_storage_origin=True) == (
        "alloc-non-heap object_0\nrelease-family object_0 new"
    )
