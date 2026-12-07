#!/usr/bin/env python3
"""Select Juliet test entries and supply Juliet support contracts for lowering."""

import argparse
from pathlib import Path
import subprocess
import sys

from cpp_to_ir import (
    Unsupported, constant_functions, declarations, in_source, inner,
    integer_initializers, kind, lower_program, prepare_translation_unit,
    read_ast, require, strip_implicit, trivial_scalar_record_fields,
)


PRINTER_TYPES = {
    "printLine": "void (const char *)",
    "printWLine": "void (const wchar_t *)",
    "printIntLine": "void (int)",
    "printLongLine": "void (long)",
    "printLongLongLine": "void (int64_t)",
    "printHexCharLine": "void (char)",
    "printWcharLine": "void (wchar_t)",
    "printStructLine": "void (const twoIntsStruct *)",
}
STRING_PRINTERS = {"printLine": "char *", "printWLine": "wchar_t *"}
SUPPORT_INTEGERS = {
    "GLOBAL_CONST_TRUE", "GLOBAL_CONST_FALSE", "GLOBAL_CONST_FIVE",
    "globalTrue", "globalFalse", "globalFive",
}
SUPPORT_PREDICATES = {"globalReturnsTrue", "globalReturnsFalse"}
RANDOM_PREDICATE = "globalReturnsTrueOrFalse"
def trivial_record_fields(ast, source_nodes, source, support, contents):
    candidates = []
    for node in declarations(ast):
        if (node.get("name") == "_twoIntsStruct"
                and node.get("loc", {}).get("includedFrom", {}).get("file")
                == str(source)):
            candidates.append((node, "twoIntsStruct *"))
    candidates += [(n, "TwoIntsClass *") for n in source_nodes if n.get("name") == "TwoIntsClass"]
    candidates += [(n, "TwoIntsClass *") for n in declarations(ast) if n.get("name") == "TwoIntsClass"
                   and (in_source(n, source, contents)
                        or n.get("loc", {}).get("file") == str(support / "std_testcase.h"))]
    return trivial_scalar_record_fields(candidates)


def is_random_predicate(node):
    if node["type"]["qualType"] != "int ()":
        return False
    body = [child for child in inner(node) if kind(child) == "CompoundStmt"]
    if len(body) != 1:
        return False
    expr = body[0]
    for expected in ("ReturnStmt", "ParenExpr", "BinaryOperator"):
        if len(inner(expr)) != 1 or kind(inner(expr)[0]) != expected:
            return False
        expr = inner(expr)[0]
    if expr.get("opcode") != "%" or len(inner(expr)) != 2:
        return False
    call, divisor = inner(expr)
    if (kind(call) != "CallExpr" or len(inner(call)) != 1
            or kind(divisor) != "IntegerLiteral" or divisor.get("value") != "2"):
        return False
    callee = strip_implicit(inner(call)[0])
    ref = callee.get("referencedDecl", {})
    return kind(callee) == "DeclRefExpr" and ref.get("kind") == "FunctionDecl" and ref.get("name") == "rand"


def support_state(clang, support, ast, source, contents):
    declarations_by_name = {n.get("name"): n for n in declarations(ast)
                            if n.get("name") in SUPPORT_INTEGERS | SUPPORT_PREDICATES | {RANDOM_PREDICATE}
                            and n.get("loc", {}).get("includedFrom", {}).get("file")
                            in {str(source), str(support / "std_testcase.h")}
                            and not in_source(n, source, contents)}
    definition_file = support / "io.c"
    if not declarations_by_name or not definition_file.is_file():
        return {}, {}, None
    support_contents = definition_file.read_bytes()
    nodes = [n for n in declarations(read_ast(clang, definition_file, support,
                                              c_mode=source.suffix == ".c"))
             if n.get("name") in declarations_by_name and in_source(n, definition_file, support_contents)]
    initial = integer_initializers(nodes)
    predicates = constant_functions(nodes)
    random_decl = declarations_by_name.get(RANDOM_PREDICATE, {})
    random_predicate = next((random_decl["id"] for node in nodes
                             if node.get("name") == RANDOM_PREDICATE
                             and random_decl["type"]["qualType"] == node["type"]["qualType"]
                             and is_random_predicate(node)), None)
    values_by_name = {node["name"]: initial[node["id"]] for node in nodes if node["id"] in initial
                      and node["type"]["qualType"] == declarations_by_name[node["name"]]["type"]["qualType"]}
    predicates_by_name = {node["name"]: predicates[node["id"]] for node in nodes
                          if node["id"] in predicates
                          and node["type"]["qualType"] == declarations_by_name[node["name"]]["type"]["qualType"]}
    return (
        {decl["id"]: values_by_name[name] for name, decl in declarations_by_name.items()
         if name in SUPPORT_INTEGERS and name in values_by_name},
        {decl["id"]: predicates_by_name[name] for name, decl in declarations_by_name.items()
         if name in SUPPORT_PREDICATES and name in predicates_by_name},
        random_predicate,
    )


def translation_unit(clang, source, support, namespace_name, prefix, *, storage_origin=False):
    contents = source.read_bytes()
    c_mode = source.suffix == ".c"
    # The suite defines ALLOCA as alloca without declaring it in strict C mode.
    headers = ("alloca.h",) if c_mode and storage_origin else ()
    ast = read_ast(clang, source, support, c_mode=c_mode, implicit_headers=headers)
    local_declarations = [n for n in inner(ast) if in_source(n, source, contents)]
    if c_mode:
        source_nodes = local_declarations
    else:
        namespaces = [n for n in local_declarations if kind(n) == "NamespaceDecl"
                      and n.get("name") == namespace_name]
        require(len(namespaces) == 1, "expected the Juliet namespace in the requested source file")
        source_nodes = inner(namespaces[0])
    integers, predicates, random_predicate = support_state(clang, support, ast, source, contents)
    printers = [n for n in declarations(ast) if kind(n) == "FunctionDecl"
                and n.get("name") in PRINTER_TYPES
                and n["type"]["qualType"] == PRINTER_TYPES[n["name"]]
                and n.get("loc", {}).get("includedFrom", {}).get("file")
                == str(support / "std_testcase.h")]
    require(len(printers) == len(PRINTER_TYPES) and not any(
        n.get("name") in PRINTER_TYPES and any(kind(c) == "CompoundStmt" for c in inner(n))
        for group in inner(ast) for n in [group, *inner(group)]
    ), "expected trusted Juliet printer declarations")
    printer_names = {n["id"]: STRING_PRINTERS.get(
        n["name"], "record" if n["name"] == "printStructLine" else "scalar"
    ) for n in printers}
    return prepare_translation_unit(
        ast, source, source_nodes, local_declarations, prefix,
        namespace_name=namespace_name, class_header=str(source.parent / f"{namespace_name}.h"),
        trusted_include_origins={str(source), str(support / "std_testcase.h")},
        printer_names=printer_names,
        record_fields=trivial_record_fields(ast, source_nodes, source, support, contents),
        record_pointer_aliases={"_twoIntsStruct *": "twoIntsStruct *"},
        integers=integers, predicates=predicates, random_predicate=random_predicate,
    )


def lower(args):
    source = args.source.resolve()
    support = args.support.resolve()
    sources = [source, *(path.resolve() for path in args.companion)]
    c_mode = source.suffix == ".c"
    paired = len(sources) > 1
    namespace_name = source.stem
    if args.companion:
        require(all(file.suffix == source.suffix for file in sources)
                and len(set(sources)) == len(sources), "expected distinct Juliet translation units")
        if (len(sources) == 2 and source.stem.endswith("_bad")
                and sources[1].stem == f"{source.stem[:-4]}_good1"):
            namespace_name = source.stem[:-4]
            sources = [sources[1] if args.entry == "good" else source]
            paired = False
        else:
            namespace_name = source.stem[:-1]
            normal_group = 2 <= len(sources) <= 5 and all(
                file.stem == f"{namespace_name}{suffix}"
                for file, suffix in zip(sources, "abcde")
            )
            class_members = [file.stem for file in sources[1:]]
            class_prefix = [f"{namespace_name}_{suffix}" for suffix in ("bad", "goodB2G")]
            class_group = class_members in (class_prefix, [*class_prefix, f"{namespace_name}_goodG2B"])
            require(normal_group or class_group, "expected a matching group of Juliet translation units")
    units = [translation_unit(args.clang, file, support, namespace_name, str(i) if paired else None,
                              storage_origin=args.storage_origin)
             for i, file in enumerate(sources)]
    entry_name = f"{namespace_name}_{args.entry}" if c_mode else args.entry
    entry = [fn["id"] for fn in units[0][0].values() if fn.get("name") == entry_name]
    require(len(entry) == 1, "the requested entry point is missing or ambiguous")
    return lower_program(units, entry[0], track_allocation_family=args.allocation_family,
                         track_pointer_offsets=args.pointer_offsets, track_storage_origin=args.storage_origin,
                         track_null=args.null_deref)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--companion", type=Path, action="append", default=[])
    parser.add_argument("--support", required=True, type=Path)
    parser.add_argument("--entry", required=True, choices=("good", "bad"))
    parser.add_argument("--clang", default="clang")
    parser.add_argument("--allocation-family", action="store_true",
                        help="preserve allocation and release families in IR")
    parser.add_argument("--pointer-offsets", action="store_true", help="preserve pointer offsets in IR")
    parser.add_argument("--storage-origin", action="store_true", help="preserve non-heap storage origins in IR")
    parser.add_argument("--null-deref", action="store_true", help="preserve proven null values at dereferences")
    args = parser.parse_args()
    try:
        print(lower(args))
    except (Unsupported, subprocess.CalledProcessError) as exc:
        print(f"Juliet frontend: {exc}", file=sys.stderr)
        print("unsupported")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
