#!/usr/bin/env python3
"""Lower a selected, restricted Juliet C++ entry point to lifetime IR."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


class Unsupported(Exception):
    pass


def require(condition, reason):
    if not condition:
        raise Unsupported(reason)


def kind(node):
    return node.get("kind")


def inner(node):
    return node.get("inner", [])


def strip_implicit(node):
    while kind(node) == "ImplicitCastExpr" and len(inner(node)) == 1:
        require(node.get("castKind") in {
            "LValueToRValue", "IntegralCast", "IntegralToBoolean", "FunctionToPointerDecay",
        }, "unsupported implicit conversion")
        node = inner(node)[0]
    return node


def declaration_id(node):
    node = strip_implicit(node)
    require(kind(node) == "DeclRefExpr", "expected a resolved declaration")
    return node["referencedDecl"]["id"]


def literal(node):
    node = strip_implicit(node)
    require(kind(node) == "IntegerLiteral", "expected an integer literal")
    return int(node["value"])


def binary(node, operator):
    require(kind(node) == "BinaryOperator" and node.get("opcode") == operator
            and len(inner(node)) == 2, f"expected binary {operator}")
    return inner(node)


class Lower:
    def __init__(self, functions, printer):
        self.functions = functions
        self.printer = printer
        self.ir = []
        self.active = set()
        self.next_slot = 0

    def call(self, target):
        require(target in self.functions and target not in self.active,
                "unresolved or recursive function call")
        fn = self.functions[target]
        require(fn["type"]["qualType"] == "void ()", "expected a void function with no arguments")
        body = [n for n in inner(fn) if kind(n) == "CompoundStmt"]
        require(len(body) == 1, "expected one function body")
        self.active.add(target)
        self.statement(body[0], {}, set())
        self.active.remove(target)

    def access(self, expr, pointers, indices):
        expr = strip_implicit(expr)
        operands = inner(expr)
        if kind(expr) == "UnaryOperator" and expr.get("opcode") == "*" and len(operands) == 1:
            name, extent, is_array = pointers.get(declaration_id(operands[0]), (None, 0, False))
            require(name and not is_array, "expected a bound scalar pointer")
        elif kind(expr) == "ArraySubscriptExpr" and len(operands) == 2:
            name, extent, is_array = pointers.get(declaration_id(operands[0]), (None, 0, False))
            index = strip_implicit(operands[1])
            value = indices.get(declaration_id(index)) if kind(index) == "DeclRefExpr" else literal(index)
            require(name and is_array and value is not None and 0 <= value < extent,
                    "array access needs a tracked array and an in-range index")
        else:
            raise Unsupported("unsupported memory access")
        self.ir.append(f"read {name}")

    def statement(self, node, pointers, counters, indices=None):
        if indices is None:
            indices = {}
        children = inner(node)
        node_kind = kind(node)
        if node_kind == "CompoundStmt":
            local_pointers = dict(pointers)
            local_counters = set(counters)
            for stmt in children:
                self.statement(stmt, local_pointers, local_counters, indices)
            for key in pointers:
                pointers[key] = local_pointers[key]
        elif node_kind == "DeclStmt":
            require(len(children) == 1, "expected one local declaration")
            decl = children[0]
            require(kind(decl) == "VarDecl" and not inner(decl) and not decl.get("storageClass"),
                    "unsupported local declaration")
            decl_type = decl["type"]["qualType"]
            if decl_type == "int *":
                pointers[decl["id"]] = (None, 0, False)
            else:
                require(decl_type == "size_t", "unsupported local variable type")
                counters.add(decl["id"])
        elif node_kind == "BinaryOperator":
            lhs, rhs = binary(node, "=")
            if kind(lhs) == "DeclRefExpr":
                target = declaration_id(lhs)
                require(target in pointers, "assignment to an untracked local")
                if kind(rhs) == "ImplicitCastExpr" and rhs.get("castKind") == "NullToPointer":
                    require(len(inner(rhs)) == 1 and kind(inner(rhs)[0]) in
                            ("GNUNullExpr", "CXXNullPtrLiteralExpr", "IntegerLiteral"),
                            "unsupported null pointer initializer")
                    if kind(inner(rhs)[0]) == "IntegerLiteral":
                        require(literal(inner(rhs)[0]) == 0, "expected zero initializer")
                    pointers[target] = (None, 0, False)
                else:
                    require(kind(rhs) == "CXXNewExpr" and rhs["type"]["qualType"] == "int *"
                            and not rhs.get("isPlacement"), "unsupported allocation")
                    array = rhs.get("isArray", False)
                    require(len(inner(rhs)) == int(array), "unsupported allocation initializer")
                    extent = literal(inner(rhs)[0]) if array else 1
                    require(1 <= extent <= 100, "allocation exceeds the modeled bound")
                    name = f"object_{self.next_slot}"
                    self.next_slot += 1
                    pointers[target] = (name, extent, array)
                    self.ir.append(f"alloc {name}")
            else:
                literal(rhs)
                self.access(lhs, pointers, indices)
        elif node_kind == "CXXDeleteExpr":
            require(len(children) == 1, "unsupported delete expression")
            name, _, array = pointers.get(declaration_id(children[0]), (None, 0, False))
            require(name and array == node.get("isArray", False), "delete form mismatches allocation")
            self.ir.append(f"free {name}")
        elif node_kind == "IfStmt":
            require(len(children) in (2, 3), "unsupported conditional")
            cond = strip_implicit(children[0])
            if kind(cond) == "BinaryOperator":
                operator = cond.get("opcode")
                require(operator in ("==", "!="), "unsupported comparison")
                left, right = binary(cond, operator)
                equal = literal(left) == literal(right)
                selected = equal if operator == "==" else not equal
            else:
                selected = literal(cond) != 0
            if selected or len(children) == 3:
                self.statement(children[1 if selected else 2], pointers, counters, indices)
        elif node_kind == "ForStmt":
            require(not indices and len(children) == 5 and not children[1],
                    "expected a single bounded initialization loop")
            target, start = binary(children[0], "=")
            test_target, end = binary(children[2], "<")
            counter = declaration_id(target)
            increment, body = children[3:5]
            require(counter in counters and declaration_id(test_target) == counter
                    and literal(start) == 0 and kind(increment) == "UnaryOperator"
                    and increment.get("opcode") == "++" and len(inner(increment)) == 1
                    and declaration_id(inner(increment)[0]) == counter,
                    "unexpected loop control")
            bound = literal(end)
            require(1 <= bound <= 100 and kind(body) == "CompoundStmt" and len(inner(body)) == 1,
                    "expected a bounded loop with one store")
            lhs, rhs = binary(inner(body)[0], "=")
            require(kind(lhs) == "ArraySubscriptExpr" and len(inner(lhs)) == 2
                    and declaration_id(inner(lhs)[1]) == counter, "expected an indexed store")
            literal(rhs)
            for index in range(bound):
                self.access(lhs, pointers, {counter: index})
        elif node_kind == "CallExpr":
            require(children, "unexpected empty call")
            callee = declaration_id(children[0])
            if callee == self.printer:
                require(len(children) == 2, "unexpected printIntLine arguments")
                self.access(children[1], pointers, indices)
            else:
                require(len(children) == 1, "unsupported call arguments")
                self.call(callee)
        else:
            require(node_kind == "NullStmt", f"unsupported statement: {node_kind}")


def lower(args):
    source = args.source.resolve()
    support = args.support.resolve()
    result = subprocess.run(
        [args.clang, "--driver-mode=g++", "-std=c++17", "-I", str(support), "-fsyntax-only",
         "-Xclang", "-ast-dump=json", str(source)], check=True, stdout=subprocess.PIPE,
    )
    ast = json.loads(result.stdout)
    namespaces = [n for n in inner(ast) if kind(n) == "NamespaceDecl"
                  and n.get("name") == source.stem
                  and n.get("loc", {}).get("file") == str(source)]
    require(len(namespaces) == 1, "expected the Juliet namespace in the requested source file")
    functions = {n["id"]: n for n in inner(namespaces[0]) if kind(n) == "FunctionDecl"}
    entry = [fn["id"] for fn in functions.values() if fn.get("name") == args.entry]
    require(len(entry) == 1, "the requested entry point is missing or ambiguous")
    printers = [n for group in inner(ast) if kind(group) == "LinkageSpecDecl"
                for n in inner(group) if kind(n) == "FunctionDecl"
                and n.get("name") == "printIntLine" and n["type"]["qualType"] == "void (int)"
                and n.get("loc", {}).get("includedFrom", {}).get("file")
                == str(support / "std_testcase.h")]
    require(len(printers) == 1 and not any(
        n.get("name") == "printIntLine" and any(kind(c) == "CompoundStmt" for c in inner(n))
        for group in inner(ast) for n in [group, *inner(group)]
    ), "expected the trusted Juliet printIntLine declaration")
    analysis = Lower(functions, printers[0]["id"])
    analysis.call(entry[0])
    return analysis.ir


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--support", required=True, type=Path)
    parser.add_argument("--entry", required=True, choices=("good", "bad"))
    parser.add_argument("--clang", default="clang")
    args = parser.parse_args()
    try:
        for instruction in lower(args):
            print(instruction)
    except (Unsupported, subprocess.CalledProcessError) as exc:
        print(f"Juliet frontend: {exc}", file=sys.stderr)
        print("unsupported")
        return 2
    return 0


if __name__ == "__main__":
    sys.exit(main())
