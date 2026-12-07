#!/usr/bin/env python3
"""Lower a selected, restricted Juliet C++ entry point to lifetime IR."""

import argparse
import json
from pathlib import Path
import subprocess
import sys


POINTER_TYPES = {"int *", "long *", "int64_t *", "char *", "wchar_t *"}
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
FILL_TYPES = {"memset": ("void *(void *, int, size_t)", "char *"),
              "wmemset": ("wchar_t *(wchar_t *, wchar_t, size_t)", "wchar_t *")}

SUPPORT_INTEGERS = {
    "GLOBAL_CONST_TRUE", "GLOBAL_CONST_FALSE", "GLOBAL_CONST_FIVE",
    "globalTrue", "globalFalse", "globalFive",
}
SUPPORT_PREDICATES = {"globalReturnsTrue", "globalReturnsFalse"}
RANDOM_PREDICATE = "globalReturnsTrueOrFalse"
MAX_PATHS = 64


class Unsupported(Exception):
    pass


class BranchChoiceNeeded(Exception):
    pass


class PointerReturn(Exception):
    def __init__(self, binding):
        self.binding = binding


class OwnerLifetimeFault(Exception):
    """Stop lowering a path after emitting an access to a freed owner buffer."""


def require(condition, reason):
    if not condition:
        raise Unsupported(reason)


def kind(node):
    return node.get("kind")


def inner(node):
    return node.get("inner", [])


def strip_implicit(node):
    while kind(node) in ("ImplicitCastExpr", "ParenExpr") and len(inner(node)) == 1:
        require(kind(node) == "ParenExpr" or node.get("castKind") in {
            "LValueToRValue", "IntegralCast", "IntegralToBoolean", "FunctionToPointerDecay", "NoOp",
        }, "unsupported implicit conversion")
        node = inner(node)[0]
    return node


def declaration_id(node):
    node = strip_implicit(node)
    require(kind(node) == "DeclRefExpr", "expected a resolved declaration")
    return node["referencedDecl"]["id"]


def literal(node, kinds=("IntegerLiteral",)):
    node = strip_implicit(node)
    if kind(node) == "ConstantExpr" and len(inner(node)) == 1:
        node = strip_implicit(inner(node)[0])
    require(kind(node) in kinds, "expected a supported literal")
    return int(node["value"])


def binary(node, operator):
    require(kind(node) == "BinaryOperator" and node.get("opcode") == operator
            and len(inner(node)) == 2, f"expected binary {operator}")
    return inner(node)


def is_null_pointer(node):
    while len(inner(node)) == 1 and (kind(node) == "ParenExpr"
                                    or node.get("castKind") == "BitCast"):
        node = inner(node)[0]
    if node.get("castKind") != "NullToPointer":
        return False
    while len(inner(node)) == 1 and (
        kind(node) == "ParenExpr" or node.get("castKind") == "NullToPointer"
    ):
        node = inner(node)[0]
    return kind(node) in ("GNUNullExpr", "CXXNullPtrLiteralExpr") or (
        kind(node) == "IntegerLiteral" and node.get("value") == "0"
    )


def in_source(node, source, contents):
    loc = node.get("loc", {})
    offset = loc.get("offset")
    name = node.get("name", "").encode()
    return (offset is not None and bool(name) and not loc.get("includedFrom")
            and loc.get("file", str(source)) == str(source)
            and contents[offset:offset + len(name)] == name and loc.get("tokLen") == len(name))


def integer_initializers(nodes):
    return {node["id"]: literal(inner(node)[0])
            for node in nodes if kind(node) == "VarDecl"
            and node["type"]["qualType"] in ("int", "const int")
            and len(inner(node)) == 1 and kind(inner(node)[0]) == "IntegerLiteral"}


def constant_functions(nodes):
    values = {}
    for node in nodes:
        if kind(node) != "FunctionDecl" or node["type"]["qualType"] != "int ()":
            continue
        bodies = [n for n in inner(node) if kind(n) == "CompoundStmt"]
        if len(bodies) != 1 or len(inner(bodies[0])) != 1:
            continue
        ret = inner(bodies[0])[0]
        if kind(ret) == "ReturnStmt" and len(inner(ret)) == 1 and kind(inner(ret)[0]) == "IntegerLiteral":
            values[node["id"]] = literal(inner(ret)[0])
    return values


class Lower:
    def __init__(self, functions, printers, integers, predicates, record_fields, fills, libc):
        self.functions = functions
        self.printers = printers
        self.integers = integers
        self.predicates = predicates
        self.record_fields = record_fields
        self.fills = fills
        self.libc = libc
        self.malloc_objects = set()
        self.character_values = {}
        self.ir = []
        self.active = set()
        self.next_slot = 0
        self.random_predicates = set()
        self.branch_choices = iter(())
        self.pointer_addresses = {}
        self.owner_records = {}
        self.owners = {}
        self.owner_extents = {}
        self.freed_owner_buffers = set()

    def constant(self, node, indices=None):
        expr = strip_implicit(node)
        if kind(expr) == "DeclRefExpr":
            ref = declaration_id(expr)
            if indices is not None and ref in indices:
                return indices[ref]
            require(ref in self.integers, "expected a tracked integer condition")
            return self.integers[ref]
        if kind(expr) == "CallExpr":
            require(len(inner(expr)) == 1, "expected a condition call without arguments")
            target = declaration_id(inner(expr)[0])
            require(target in self.predicates, "condition call has no constant result")
            return self.predicates[target]
        if kind(expr) == "BinaryOperator" and expr.get("opcode") in ("+", "-"):
            operator = expr["opcode"]
            left, right = binary(expr, operator)
            first, second = self.constant(left, indices), self.constant(right, indices)
            return first + second if operator == "+" else first - second
        return literal(expr)

    def call_string_helper(self, call):
        require(kind(call) == "CallExpr" and len(inner(call)) == 2,
                "expected a pointer-returning call with one string literal")
        callee, arg = inner(call)
        target = declaration_id(callee)
        require(target in self.functions and target not in self.active,
                "unresolved or recursive pointer-returning call")
        fn = self.functions[target]
        params = [n for n in inner(fn) if kind(n) == "ParmVarDecl"]
        bodies = [n for n in inner(fn) if kind(n) == "CompoundStmt"]
        require(fn["type"]["qualType"] == "char *(char *)" and len(params) == len(bodies) == 1,
                "unsupported string helper signature")
        require(arg.get("castKind") == "ArrayToPointerDecay" and len(inner(arg)) == 1
                and kind(inner(arg)[0]) == "StringLiteral", "expected a string literal argument")
        try:
            value = json.loads(inner(arg)[0]["value"])
        except ValueError as exc:
            raise Unsupported("unsupported string literal encoding") from exc
        require(value.isascii() and "\0" not in value, "expected a plain ASCII string literal")
        bindings = {}
        name = self.allocate(bindings, params[0]["id"], len(value) + 1, True)
        self.character_values[name] = dict(enumerate(value.encode("ascii") + b"\0"))
        self.active.add(target)
        try:
            self.statement(bodies[0], bindings, set())
        except PointerReturn as result:
            binding = result.binding
        else:
            raise Unsupported("missing pointer return")
        finally:
            self.active.remove(target)
        return binding

    def call(self, target, arguments=(), caller_pointers=None):
        require(target in self.functions and target not in self.active,
                "unresolved or recursive function call")
        fn = self.functions[target]
        params = [n for n in inner(fn) if kind(n) == "ParmVarDecl"]
        require(len(params) == len(arguments) <= 1, "unsupported call arguments")
        require(fn["type"]["qualType"].startswith("void ("), "expected a void function")
        body = [n for n in inner(fn) if kind(n) == "CompoundStmt"]
        require(len(body) == 1, "expected one function body")
        bindings = {}
        caller_slot = None
        caller_addresses = self.pointer_addresses
        self.pointer_addresses = {}
        if params:
            param, = params
            arg, = arguments
            param_type = param["type"]["qualType"]
            if param_type.endswith("&"):
                ptr_type = arg.get("type", {}).get("qualType")
                require(kind(arg) == "DeclRefExpr" and arg.get("valueCategory") == "lvalue"
                        and (ptr_type in POINTER_TYPES or ptr_type in self.record_fields.values())
                        and param_type == f"{ptr_type}&", "expected a direct pointer reference argument")
                caller_slot = declaration_id(arg)
                require(caller_slot in caller_pointers, "expected a tracked pointer argument")
                bindings[param["id"]] = caller_pointers[caller_slot]
            else:
                if param_type == "void *":
                    require(arg.get("castKind") == "BitCast" and len(inner(arg)) == 1,
                            "expected an erased pointer-slot address")
                    arg = inner(arg)[0]
                require(kind(arg) == "UnaryOperator" and arg.get("opcode") == "&"
                        and len(inner(arg)) == 1, "expected the address of a pointer slot")
                slot, = inner(arg)
                slot_id = declaration_id(slot)
                slot_type = slot["type"]["qualType"]
                require(slot_id in caller_pointers and param_type in ("void *", f"{slot_type}*"),
                        "expected a tracked pointer slot of the matching type")
                self.pointer_addresses[param["id"]] = (slot_type, caller_pointers[slot_id])
        self.active.add(target)
        try:
            self.statement(body[0], bindings, set())
        except PointerReturn as exc:
            raise Unsupported("unexpected pointer return from void function") from exc
        finally:
            self.active.remove(target)
            self.pointer_addresses = caller_addresses
        if caller_slot is not None:
            caller_pointers[caller_slot] = bindings[param["id"]]

    def array_position(self, expr, pointers, indices):
        base, subscript = inner(expr)
        name, extent, is_array = pointers.get(declaration_id(base), (None, 0, False))
        value = self.constant(subscript, indices)
        require(name and is_array and value is not None and 0 <= value < extent,
                "array access needs a tracked array and an in-range index")
        return name, value

    def allocation_name(self, expr, pointers, indices, *, direct=False):
        expr = strip_implicit(expr)
        operands = inner(expr)
        if kind(expr) == "MemberExpr":
            require(len(operands) == 1 and expr.get("referencedMemberDecl") in self.record_fields,
                    "expected a resolved field of a trivial record")
            return self.allocation_name(operands[0], pointers, indices, direct=expr.get("isArrow", False))
        if (kind(expr) == "UnaryOperator" and expr.get("opcode") == "*" and len(operands) == 1
                or direct and kind(expr) == "DeclRefExpr"):
            ptr = expr if direct else operands[0]
            name, _, is_array = pointers.get(declaration_id(ptr), (None, 0, False))
            require(name and not is_array, "expected a bound scalar pointer")
        elif kind(expr) == "ArraySubscriptExpr" and len(operands) == 2:
            name, _ = self.array_position(expr, pointers, indices)
        else:
            raise Unsupported("unsupported memory access")
        return name

    def access(self, expr, pointers, indices):
        self.ir.append(f"read {self.allocation_name(expr, pointers, indices)}")

    def string_pointer(self, node, pointers, pointer_type, cast):
        if kind(node) == "ImplicitCastExpr" and node.get("castKind") == cast:
            require(len(inner(node)) == 1, "unsupported string pointer conversion")
            node = inner(node)[0]
        ref = strip_implicit(node)
        require(ref.get("type", {}).get("qualType") == pointer_type, "unexpected string element type")
        name, extent, array = pointers.get(declaration_id(ref), (None, 0, False))
        require(name and array, "expected a bound character array")
        return name, extent

    def fill(self, arguments, pointers, pointer_type):
        require(len(arguments) == 3, "unexpected fill arguments")
        name, extent = self.string_pointer(arguments[0], pointers, pointer_type, "BitCast")
        value = literal(arguments[1], ("IntegerLiteral", "CharacterLiteral"))
        count = self.constant(arguments[2])
        require(0 <= count <= extent and 0 <= value <= 127, "unsupported character fill")
        if count:
            self.ir.append(f"read {name}")
            self.character_values.setdefault(name, {}).update(dict.fromkeys(range(count), value))

    def string_length(self, arg, pointers, pointer_type):
        if (kind(arg) == "ImplicitCastExpr" and arg.get("castKind") == "ArrayToPointerDecay"
                and len(inner(arg)) == 1 and kind(inner(arg)[0]) == "StringLiteral"):
            try:
                return len(json.loads(inner(arg)[0]["value"]))
            except ValueError as exc:
                raise Unsupported("unsupported string literal encoding") from exc
        name, extent = self.string_pointer(arg, pointers, pointer_type, "NoOp")
        known = self.character_values.get(name, {})
        for index in range(extent):
            require(index in known, "string prefix is not initialized")
            if known[index] == 0:
                self.ir.append(f"read {name}")
                return index
        raise Unsupported("string has no known terminator")

    def allocate(self, pointers, target, extent, array):
        require(1 <= extent <= 100, "allocation exceeds the modeled bound")
        name = f"object_{self.next_slot}"
        self.next_slot += 1
        pointers[target] = (name, extent, array)
        self.ir.append(f"alloc {name}")
        return name

    def owner_field(self, expr, owner, field, parameter=None):
        expr = strip_implicit(expr)
        require(kind(expr) == "MemberExpr" and expr.get("referencedMemberDecl") == field
                and len(inner(expr)) == 1, "expected the owning pointer member")
        base, = inner(expr)
        require(kind(base) == "CXXThisExpr"
                or declaration_id(base) in (owner, parameter), "unresolved owner identity")
        return self.owners[owner]

    def owner_method(self, method, owner, *, literal_argument=None, self_assignment=False):
        record, binding = self.owners[owner]
        fields = [n for n in inner(record) if kind(n) == "FieldDecl"]
        params = [n for n in inner(method) if kind(n) == "ParmVarDecl"]
        bodies = [n for n in inner(method) if kind(n) == "CompoundStmt"]
        require(len(fields) == len(bodies) == 1 and fields[0]["type"]["qualType"] == "char *"
                and not record.get("bases"), "expected a single character-buffer owner")
        field = fields[0]["id"]
        parameter = params[0]["id"] if len(params) == 1 else None

        def string_bytes(expr):
            expr = strip_implicit(expr)
            if kind(expr) == "DeclRefExpr" and declaration_id(expr) == parameter:
                require(literal_argument is not None, "expected a known input string")
                return literal_argument
            _, source = self.owner_field(expr, owner, field, parameter if self_assignment else None)
            require(source is not None, "expected an initialized member pointer")
            self.ir.append(f"read {source}")
            if source in self.freed_owner_buffers:
                raise OwnerLifetimeFault
            values = self.character_values.get(source, {})
            for index in range(len(values)):
                require(index in values, "expected consecutive initialized string bytes")
                if values[index] == 0:
                    return bytes(values[i] for i in range(index + 1))
            raise Unsupported("expected a terminated member string")

        def lower_stmt(stmt):
            nonlocal binding
            parts = inner(stmt)
            if kind(stmt) == "CompoundStmt":
                for child in parts:
                    lower_stmt(child)
            elif kind(stmt) == "IfStmt":
                require(len(parts) in (2, 3), "unsupported owner condition")
                cond = parts[0]
                if literal_argument is not None:
                    require(cond.get("castKind") == "PointerToBoolean" and len(inner(cond)) == 1
                            and declaration_id(inner(cond)[0]) == parameter,
                            "expected a null check of the constructor argument")
                    lower_stmt(parts[1])
                else:
                    left, right = binary(cond, "!=")
                    require(self_assignment and left.get("castKind") == "NoOp" and len(inner(left)) == 1
                            and kind(inner(left)[0]) == "CXXThisExpr"
                            and kind(right) == "UnaryOperator" and right.get("opcode") == "&"
                            and len(inner(right)) == 1 and declaration_id(inner(right)[0]) == parameter,
                            "expected an object identity comparison")
                    if len(parts) == 3:
                        lower_stmt(parts[2])
            elif kind(stmt) == "BinaryOperator":
                lhs, rhs = binary(stmt, "=")
                self.owner_field(lhs, owner, field)
                require(kind(rhs) == "CXXNewExpr" and rhs.get("isArray") and not rhs.get("isPlacement")
                        and not rhs.get("initStyle") and rhs["type"]["qualType"] == "char *"
                        and len(inner(rhs)) == 1, "expected an owning character array allocation")
                size, one = binary(inner(rhs)[0], "+")
                require(kind(size) == "CallExpr" and len(inner(size)) == 2 and literal(one) == 1
                        and self.libc.get(declaration_id(inner(size)[0])) == "strlen",
                        "expected allocation sized to a string plus its terminator")
                data = string_bytes(inner(size)[1])
                binding = self.allocate({}, field, len(data), True)
                self.owners[owner] = record, binding
                self.owner_extents[binding] = len(data)
            elif kind(stmt) == "CXXDeleteExpr":
                require(stmt.get("isArray") and len(parts) == 1 and binding,
                        "expected deletion of the owned array")
                self.owner_field(parts[0], owner, field)
                self.ir.append(f"free {binding}")
                self.freed_owner_buffers.add(binding)
            elif kind(stmt) == "CallExpr":
                require(len(parts) == 3 and self.libc.get(declaration_id(parts[0])) == "strcpy",
                        "unsupported member function call")
                self.owner_field(parts[1], owner, field)
                data = string_bytes(parts[2])
                require(binding and len(data) <= self.owner_extents[binding], "copy exceeds owned array")
                self.ir.append(f"read {binding}")
                self.character_values[binding] = dict(enumerate(data))
            elif kind(stmt) == "ReturnStmt":
                raise Unsupported("unexpected return in owner method")
            else:
                raise Unsupported(f"unsupported owner method statement: {kind(stmt)}")

        body = inner(bodies[0])
        if self_assignment:
            require(body and kind(body[-1]) == "ReturnStmt" and len(inner(body[-1])) == 1,
                    "expected assignment to return the receiver")
            result, = inner(body[-1])
            require(kind(result) == "UnaryOperator" and result.get("opcode") == "*"
                    and len(inner(result)) == 1 and kind(inner(result)[0]) == "CXXThisExpr",
                    "assignment must return the receiver")
            body = body[:-1]
        for stmt in body:
            lower_stmt(stmt)

    def construct_owner(self, decl, initializer):
        record = self.owner_records[decl["type"]["qualType"]]
        require(kind(initializer) == "CXXConstructExpr" and len(inner(initializer)) == 1,
                "expected direct owner construction")
        arg, = inner(initializer)
        require(arg.get("castKind") == "ArrayToPointerDecay" and len(inner(arg)) == 1
                and kind(inner(arg)[0]) == "StringLiteral", "expected a literal constructor argument")
        try:
            value = json.loads(inner(arg)[0]["value"])
        except ValueError as exc:
            raise Unsupported("unsupported string literal encoding") from exc
        require(value.isascii() and "\0" not in value, "expected a plain ASCII string literal")
        ctor_type = initializer.get("ctorType", {}).get("qualType")
        ctors = [fn for fn in inner(record) if kind(fn) == "CXXConstructorDecl"
                 and fn["type"]["qualType"] == ctor_type]
        require(len(ctors) == 1 and ctor_type == "void (const char *)"
                and not any(kind(n) == "CXXCtorInitializer" for n in inner(ctors[0])),
                "unsupported owning constructor")
        owner = decl["id"]
        self.owners[owner] = record, None
        self.owner_method(ctors[0], owner, literal_argument=value.encode("ascii") + b"\0")
        require(self.owners[owner][1], "owner constructor did not initialize the member")

    def guarded_malloc(self, stmt, following, pointers):
        if kind(stmt) != "BinaryOperator" or stmt.get("opcode") != "=":
            return False
        lhs, cast = binary(stmt, "=")
        if kind(cast) != "CStyleCastExpr" or cast.get("castKind") != "BitCast":
            return False
        require(len(inner(cast)) == 1, "expected one cast operand")
        call, = inner(cast)
        args = inner(call)
        if kind(call) != "CallExpr" or len(args) != 2 or self.libc.get(declaration_id(args[0])) != "malloc":
            return False
        target = declaration_id(lhs)
        ptr_type = lhs["type"]["qualType"]
        require(target in pointers and ptr_type == cast["type"]["qualType"]
                and (ptr_type in POINTER_TYPES or ptr_type in self.record_fields.values()),
                "unsupported malloc destination")
        if kind(args[1]) == "BinaryOperator" and args[1].get("opcode") == "*":
            count, size = binary(args[1], "*")
            require(kind(size) == "UnaryExprOrTypeTraitExpr" and size.get("name") == "sizeof"
                    and size.get("argType", {}).get("qualType") == ptr_type.removesuffix(" *"),
                    "expected malloc size to match the pointer element type")
        else:
            require(ptr_type == "char *", "expected malloc size with sizeof")
            count = args[1]
        require(kind(following) == "IfStmt" and len(inner(following)) == 2,
                "malloc must be followed by a terminating null check")
        condition, failure = inner(following)
        checked, null = binary(condition, "==")
        require(declaration_id(checked) == target and is_null_pointer(null)
                and kind(failure) == "CompoundStmt" and len(inner(failure)) == 1,
                "expected an immediate malloc null check")
        exit_call, = inner(failure)
        exit_args = inner(exit_call)
        require(kind(exit_call) == "CallExpr" and len(exit_args) == 2
                and self.libc.get(declaration_id(exit_args[0])) == "exit"
                and kind(exit_args[1]) == "UnaryOperator" and exit_args[1].get("opcode") == "-"
                and len(inner(exit_args[1])) == 1 and literal(inner(exit_args[1])[0]) == 1,
                "expected malloc failure to terminate with exit(-1)")
        self.malloc_objects.add(self.allocate(pointers, target, self.constant(count), True))
        return True

    def statement(self, node, pointers, counters, indices=None):
        if indices is None:
            indices = {}
        children = inner(node)
        node_kind = kind(node)
        if node_kind == "CompoundStmt":
            local_pointers = dict(pointers)
            local_counters = set(counters)
            existing_owners = set(self.owners)
            labels = {stmt["declId"]: i for i, stmt in enumerate(children)
                      if kind(stmt) == "LabelStmt"}
            visited = set()
            i = 0
            while i < len(children):
                require(i not in visited, "cyclic goto is outside the supported subset")
                visited.add(i)
                stmt = children[i]
                if kind(stmt) == "LabelStmt":
                    require(len(inner(stmt)) == 1, "expected one labeled statement")
                    stmt = inner(stmt)[0]
                if kind(stmt) == "GotoStmt":
                    target = stmt.get("targetLabelDeclId")
                    require(target in labels, "goto across scope boundaries is unsupported")
                    i = labels[target]
                elif self.guarded_malloc(stmt, children[i + 1] if i + 1 < len(children) else {},
                                         local_pointers):
                    i += 2
                else:
                    self.statement(stmt, local_pointers, local_counters, indices)
                    i += 1
            for key in pointers:
                pointers[key] = local_pointers[key]
            for owner in reversed(tuple(self.owners)):
                if owner not in existing_owners:
                    record, _ = self.owners[owner]
                    destructors = [fn for fn in inner(record) if kind(fn) == "CXXDestructorDecl"]
                    require(len(destructors) == 1, "expected an owning destructor")
                    self.owner_method(destructors[0], owner)
                    del self.owners[owner]
        elif node_kind == "DeclStmt":
            require(children, "empty declaration statement")
            for decl in children:
                require(kind(decl) == "VarDecl" and len(inner(decl)) <= 1 and not decl.get("storageClass"),
                        "unsupported local declaration")
                decl_type = decl["type"]["qualType"]
                initializer = inner(decl)[0] if inner(decl) else None
                if decl_type in POINTER_TYPES or decl_type in self.record_fields.values():
                    if initializer is None or is_null_pointer(initializer):
                        pointers[decl["id"]] = (None, 0, False)
                    else:
                        expr = strip_implicit(initializer)
                        if kind(expr) == "UnaryOperator" and expr.get("opcode") == "*" and len(inner(expr)) == 1:
                            slot_type, binding = self.pointer_addresses.get(declaration_id(inner(expr)[0]), (None, None))
                            require(slot_type == decl_type, "pointer slot has an incompatible type")
                            pointers[decl["id"]] = binding
                        else:
                            require(decl_type == "char *", "unsupported pointer initializer")
                            pointers[decl["id"]] = self.call_string_helper(initializer)
                elif decl_type in self.owner_records:
                    self.construct_owner(decl, initializer or {})
                elif decl_type.endswith("**"):
                    require(initializer is not None and kind(initializer) == "CStyleCastExpr"
                            and initializer.get("castKind") == "BitCast" and len(inner(initializer)) == 1
                            and inner(initializer)[0]["type"]["qualType"] == "void *",
                            "expected a cast from an erased pointer-slot address")
                    address = self.pointer_addresses.get(declaration_id(inner(initializer)[0]))
                    require(address and decl_type == f"{address[0]}*", "pointer slot cast changes the original type")
                    self.pointer_addresses[decl["id"]] = address
                else:
                    require(decl_type in ("size_t", "int"), "unsupported local variable type")
                    counters.add(decl["id"])
                    if initializer is not None:
                        require(decl_type == "size_t", "unsupported initialized local integer")
                        self.integers[decl["id"]] = literal(initializer)
        elif node_kind == "BinaryOperator":
            lhs, rhs = binary(node, "=")
            if kind(lhs) == "DeclRefExpr":
                target = declaration_id(lhs)
                if target in self.integers:
                    require(lhs["type"]["qualType"] in ("int", "size_t"), "assignment to immutable integer")
                    call = inner(rhs)
                    if (kind(rhs) == "CallExpr" and len(call) == 2
                            and self.libc.get(declaration_id(call[0])) == "strlen"):
                        self.integers[target] = self.string_length(call[1], pointers, "char *")
                    else:
                        self.integers[target] = self.constant(rhs, indices)
                    return
                require(target in pointers, "assignment to an untracked local")
                if is_null_pointer(rhs):
                    pointers[target] = (None, 0, False)
                else:
                    require(kind(rhs) == "CXXNewExpr" and not rhs.get("isPlacement"), "unsupported allocation")
                    ptr_type = rhs["type"]["qualType"]
                    require(ptr_type in POINTER_TYPES or ptr_type in self.record_fields.values(),
                            "unsupported allocation type")
                    array = rhs.get("isArray", False)
                    record = ptr_type in self.record_fields.values()
                    require(len(inner(rhs)) == int(array) + int(record), "unsupported allocation initializer")
                    if record:
                        ctor = inner(rhs)[-1]
                        require(kind(ctor) == "CXXConstructExpr" and not inner(ctor)
                                and ctor.get("ctorType", {}).get("qualType") == "void () noexcept",
                                "expected trivial default construction")
                    extent = literal(inner(rhs)[0]) if array else 1
                    self.allocate(pointers, target, extent, array)
            else:
                value_node = strip_implicit(rhs)
                if kind(value_node) == "ArraySubscriptExpr":
                    require(lhs["type"]["qualType"] == value_node["type"]["qualType"] == "char",
                            "unsupported array element copy")
                    source_name, source_index = self.array_position(value_node, pointers, indices)
                    source_values = self.character_values.get(source_name, {})
                    require(source_index in source_values, "character source is not initialized")
                    self.ir.append(f"read {source_name}")
                    value = source_values[source_index]
                else:
                    value = literal(rhs, ("IntegerLiteral", "CharacterLiteral"))
                self.access(lhs, pointers, indices)
                if kind(lhs) == "ArraySubscriptExpr" and lhs["type"]["qualType"] in ("char", "wchar_t"):
                    name, index = self.array_position(lhs, pointers, indices)
                    require(0 <= value <= 127, "unsupported character store")
                    self.character_values.setdefault(name, {})[index] = value
        elif node_kind == "CXXDeleteExpr":
            require(len(children) == 1, "unsupported delete expression")
            name, _, array = pointers.get(declaration_id(children[0]), (None, 0, False))
            require(name and name not in self.malloc_objects and array == node.get("isArray", False),
                    "delete form mismatches allocation")
            self.ir.append(f"free {name}")
        elif node_kind == "IfStmt":
            require(len(children) in (2, 3), "unsupported conditional")
            cond = strip_implicit(children[0])
            if kind(cond) == "BinaryOperator":
                operator = cond.get("opcode")
                require(operator in ("==", "!="), "unsupported comparison")
                left, right = binary(cond, operator)
                if is_null_pointer(right):
                    ptr = declaration_id(left)
                    require(ptr in pointers, "null test requires a tracked pointer")
                    equal = pointers[ptr][0] is None
                else:
                    equal = self.constant(left) == self.constant(right)
                selected = equal if operator == "==" else not equal
            elif (kind(cond) == "CallExpr" and len(inner(cond)) == 1
                  and declaration_id(inner(cond)[0]) in self.random_predicates):
                selected = next(self.branch_choices, None)
                if selected is None:
                    raise BranchChoiceNeeded
            else:
                selected = self.constant(cond) != 0
            if selected or len(children) == 3:
                self.statement(children[1 if selected else 2], pointers, counters, indices)
        elif node_kind == "ForStmt":
            require(len(indices) < 2 and len(children) == 5 and not children[1],
                    "expected a bounded loop with at most one surrounding loop")
            target, start = binary(children[0], "=")
            test_target, end = binary(children[2], "<")
            counter = declaration_id(target)
            increment, body = children[3:5]
            require(counter in counters and counter not in indices and declaration_id(test_target) == counter
                    and literal(start) == 0 and kind(increment) == "UnaryOperator"
                    and increment.get("opcode") == "++" and len(inner(increment)) == 1
                    and declaration_id(inner(increment)[0]) == counter,
                    "unexpected loop control")
            bound = self.constant(end)
            require(1 <= bound <= 100 and kind(body) == "CompoundStmt", "expected a bounded loop")
            for index in range(bound):
                self.statement(body, pointers, counters, {**indices, counter: index})
        elif node_kind == "WhileStmt":
            require(len(children) == 2, "unsupported while condition")
            if self.constant(children[0]):
                body = children[1]
                stmts = inner(body)
                require(kind(body) == "CompoundStmt" and stmts and kind(stmts[-1]) == "BreakStmt",
                        "while body must end with an unconditional break")
                self.statement({"kind": "CompoundStmt", "inner": stmts[:-1]}, pointers, counters, indices)
        elif node_kind == "SwitchStmt":
            require(len(children) == 2 and kind(children[1]) == "CompoundStmt", "unsupported switch")
            control = self.constant(children[0])
            stmts = inner(children[1])
            selected = None
            default = None
            for i, stmt in enumerate(stmts):
                if kind(stmt) == "CaseStmt":
                    require(len(inner(stmt)) == 2, "unsupported switch case")
                    if literal(inner(stmt)[0]) == control:
                        selected = i
                elif kind(stmt) == "DefaultStmt":
                    default = i
            start = selected if selected is not None else default
            body = []
            if start is not None:
                for stmt in stmts[start:]:
                    if kind(stmt) in ("CaseStmt", "DefaultStmt"):
                        stmt = inner(stmt)[-1]
                    if kind(stmt) == "BreakStmt":
                        break
                    body.append(stmt)
            self.statement({"kind": "CompoundStmt", "inner": body}, pointers, counters, indices)
        elif node_kind == "CXXOperatorCallExpr":
            require(len(children) == 3, "expected a binary assignment operator")
            callee, lhs, rhs = children
            owner = declaration_id(lhs)
            require(owner in self.owners and declaration_id(rhs) == owner,
                    "only self-assignment of a tracked owner is supported")
            record, _ = self.owners[owner]
            methods = [fn for fn in inner(record) if kind(fn) == "CXXMethodDecl"
                       and fn.get("name") == "operator=" and fn["id"] == declaration_id(callee)]
            require(len(methods) == 1, "expected the resolved assignment operator")
            self.owner_method(methods[0], owner, self_assignment=True)
        elif node_kind == "CallExpr":
            require(children, "unexpected empty call")
            callee = declaration_id(children[0])
            if callee in self.printers:
                require(len(children) == 2, "unexpected printer arguments")
                arg = children[1]
                if self.printers[callee] in STRING_PRINTERS:
                    expr = strip_implicit(arg)
                    if kind(expr) == "MemberExpr" and len(inner(expr)) == 1:
                        owner = declaration_id(inner(expr)[0])
                        require(owner in self.owners and self.printers[callee] == "printLine",
                                "expected a tracked owner with a narrow string")
                        record, _ = self.owners[owner]
                        fields = [n for n in inner(record) if kind(n) == "FieldDecl"]
                        require(len(fields) == 1, "expected one owning field")
                        _, name = self.owner_field(expr, owner, fields[0]["id"])
                        require(name and self.character_values.get(name), "owner has no initialized string")
                        self.ir.append(f"read {name}")
                        if name in self.freed_owner_buffers:
                            raise OwnerLifetimeFault
                    else:
                        self.string_length(arg, pointers, STRING_PRINTERS[self.printers[callee]])
                elif self.printers[callee] == "printStructLine":
                    if kind(arg) == "ImplicitCastExpr" and arg.get("castKind") == "NoOp":
                        require(len(inner(arg)) == 1, "unsupported structure printer argument")
                        arg = inner(arg)[0]
                    if kind(arg) == "UnaryOperator" and arg.get("opcode") == "&":
                        require(len(inner(arg)) == 1 and kind(inner(arg)[0]) == "ArraySubscriptExpr",
                                "expected address of a record array element")
                        self.access(inner(arg)[0], pointers, indices)
                    else:
                        name = self.allocation_name(arg, pointers, indices, direct=True)
                        self.ir.append(f"read {name}")
                else:
                    self.access(arg, pointers, indices)
            elif callee in self.fills:
                self.fill(children[1:], pointers, self.fills[callee])
            elif self.libc.get(callee) == "free":
                require(len(children) == 2 and children[1].get("castKind") == "BitCast"
                        and len(inner(children[1])) == 1, "expected a direct free argument")
                target = declaration_id(inner(children[1])[0])
                name, _, _ = pointers.get(target, (None, 0, False))
                require(name in self.malloc_objects, "free requires a tracked malloc allocation")
                self.ir.append(f"free {name}")
            else:
                self.call(callee, children[1:], pointers)
        elif node_kind == "ReturnStmt":
            require(len(children) == 1, "expected a pointer return value")
            if is_null_pointer(children[0]):
                raise PointerReturn((None, 0, False))
            ptr = declaration_id(children[0])
            require(ptr in pointers, "return value must be a tracked pointer")
            raise PointerReturn(pointers[ptr])
        else:
            require(node_kind == "NullStmt", f"unsupported statement: {node_kind}")


def read_ast(clang, source, support, *, c_mode=False):
    language_flags = ["-x", "c", "-std=c17"] if c_mode else [
        "--driver-mode=g++", "-x", "c++", "-std=c++17",
    ]
    result = subprocess.run(
        [clang, *language_flags, "-I", str(support), "-fsyntax-only",
         "-Xclang", "-ast-dump=json", str(source)], check=True, stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout)


def declarations(ast):
    for node in inner(ast):
        if kind(node) == "LinkageSpecDecl":
            yield from inner(node)
        else:
            yield node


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
    fields = {}
    for node, ptr_type in candidates:
        data = node.get("definitionData", {})
        members = [member for member in inner(node) if kind(member) == "FieldDecl"]
        trivial = kind(node) == "RecordDecl" or (
            kind(node) == "CXXRecordDecl" and data.get("isTrivial")
            and data.get("defaultCtor", {}).get("trivial")
            and data.get("dtor", {}).get("trivial") and not node.get("bases")
        )
        if (trivial and node.get("completeDefinition")
                and len(members) == 2 and all(m["type"]["qualType"] == "int" for m in members)):
            fields.update({member["id"]: ptr_type for member in members})
    return fields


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


def prefix_ast_ids(node, prefix):
    for key, value in node.items():
        if isinstance(value, dict):
            prefix_ast_ids(value, prefix)
        elif isinstance(value, list):
            for element in value:
                if isinstance(element, dict):
                    prefix_ast_ids(element, prefix)
        elif key in ("id", "previousDecl", "referencedMemberDecl", "declId", "targetLabelDeclId"):
            node[key] = f"{prefix}:{value}"


def translation_unit(clang, source, support, namespace_name, prefix):
    contents = source.read_bytes()
    c_mode = source.suffix == ".c"
    ast = read_ast(clang, source, support, c_mode=c_mode)
    local_declarations = [n for n in inner(ast) if in_source(n, source, contents)]
    if c_mode:
        source_nodes = local_declarations
    else:
        namespaces = [n for n in local_declarations if kind(n) == "NamespaceDecl"
                      and n.get("name") == namespace_name]
        require(len(namespaces) == 1, "expected the Juliet namespace in the requested source file")
        source_nodes = inner(namespaces[0])
    integers, predicates, random_predicate = support_state(clang, support, ast, source, contents)
    if prefix is not None:
        prefix_ast_ids(ast, prefix)
        integers = {f"{prefix}:{key}": value for key, value in integers.items()}
        predicates = {f"{prefix}:{key}": value for key, value in predicates.items()}
        if random_predicate is not None:
            random_predicate = f"{prefix}:{random_predicate}"
    functions = {n["id"]: n for n in source_nodes if kind(n) == "FunctionDecl"}
    printers = [n for n in declarations(ast) if kind(n) == "FunctionDecl"
                and n.get("name") in PRINTER_TYPES
                and n["type"]["qualType"] == PRINTER_TYPES[n["name"]]
                and n.get("loc", {}).get("includedFrom", {}).get("file")
                == str(support / "std_testcase.h")]
    require(len(printers) == len(PRINTER_TYPES) and not any(
        n.get("name") in PRINTER_TYPES and any(kind(c) == "CompoundStmt" for c in inner(n))
        for group in inner(ast) for n in [group, *inner(group)]
    ), "expected trusted Juliet printer declarations")
    integers.update(integer_initializers([*local_declarations, *source_nodes]))
    predicates.update(constant_functions([*local_declarations, *functions.values()]))
    fills = {n["id"]: FILL_TYPES[n["name"]][1] for n in declarations(ast)
             if kind(n) == "FunctionDecl" and n.get("name") in FILL_TYPES
             and n["type"]["qualType"].removesuffix(" noexcept(true)") in {
                 FILL_TYPES[n["name"]][0],
                 FILL_TYPES[n["name"]][0].replace("size_t", "unsigned long"),
             }
             and n.get("loc", {}).get("includedFrom", {}).get("file") in
             {str(source), str(support / "std_testcase.h")}
             and not any(kind(child) == "CompoundStmt" for child in inner(n))}
    libc_types = {"malloc": {"void *(size_t)", "void *(unsigned long)"},
                  "free": {"void (void *)"},
                  "strlen": {"size_t (const char *)", "unsigned long (const char *)"},
                  "strcpy": {"char *(char *__restrict, const char *__restrict)",
                             "char *(char *, const char *)"},
                  "exit": {"void (int) __attribute__((noreturn))"}}
    libc = {n["name"]: n["id"] for n in declarations(ast)
            if kind(n) == "FunctionDecl" and n.get("name") in libc_types
            and n["type"]["qualType"].removesuffix(" noexcept(true)") in libc_types[n["name"]]
            and n.get("loc", {}).get("includedFrom")
            and any(kind(c) == "BuiltinAttr" for c in inner(n))}
    for node in declarations(ast):
        if node.get("name") in libc and any(kind(c) == "CompoundStmt" for c in inner(node)):
            libc.pop(node["name"])
    printer_names = {n["id"]: n["name"] for n in printers}
    record_fields = trivial_record_fields(ast, source_nodes, source, support, contents)
    owner_records = {n["name"]: n for n in source_nodes
                     if kind(n) == "CXXRecordDecl" and n.get("completeDefinition")
                     and not n.get("definitionData", {}).get("isPolymorphic")}
    return functions, printer_names, integers, predicates, record_fields, fills, {
        ident: name for name, ident in libc.items()
    }, owner_records, random_predicate


def lower(args):
    source = args.source.resolve()
    support = args.support.resolve()
    sources = [source, *(path.resolve() for path in args.companion)]
    c_mode = source.suffix == ".c"
    paired = len(sources) == 2
    namespace_name = source.stem
    if args.companion:
        require(paired and sources[1].parent == source.parent and sources[1].suffix == source.suffix,
                "expected a matching pair of Juliet translation units")
        if source.stem.endswith("_bad") and sources[1].stem == f"{source.stem[:-4]}_good1":
            namespace_name = source.stem[:-4]
            sources = [sources[1] if args.entry == "good" else source]
            paired = False
        else:
            require(source.stem.endswith("a") and sources[1].stem == f"{source.stem[:-1]}b",
                    "expected an a/b pair of Juliet translation units")
            namespace_name = source.stem[:-1]
    units = [translation_unit(args.clang, file, support, namespace_name, str(i) if paired else None)
             for i, file in enumerate(sources)]
    entry_name = f"{namespace_name}_{args.entry}" if c_mode else args.entry
    entry = [fn["id"] for fn in units[0][0].values() if fn.get("name") == entry_name]
    require(len(entry) == 1, "the requested entry point is missing or ambiguous")
    functions, printer_names, integers, predicates, record_fields, fills, libc, owner_records = (
        {key: value for mapping in mappings for key, value in mapping.items()}
        for mappings in zip(*(unit[:-1] for unit in units))
    )
    if paired:
        external_definitions = {}
        for fn in functions.values():
            if fn.get("storageClass") != "static" and any(kind(n) == "CompoundStmt" for n in inner(fn)):
                external_definitions.setdefault(fn["mangledName"], []).append(fn)
        for ident, fn in functions.items():
            if fn.get("storageClass") == "static" or any(kind(n) == "CompoundStmt" for n in inner(fn)):
                continue
            matches = external_definitions.get(fn["mangledName"], [])
            if len(matches) == 1 and matches[0]["type"]["qualType"] == fn["type"]["qualType"]:
                functions[ident] = matches[0]
    pending = [()]
    paths = []
    while pending:
        choices = pending.pop()
        analysis = Lower(functions, printer_names, dict(integers), predicates, record_fields, fills, libc)
        analysis.owner_records = owner_records
        analysis.random_predicates = {unit[-1] for unit in units if unit[-1] is not None}
        analysis.branch_choices = iter(choices)
        try:
            analysis.call(entry[0])
        except BranchChoiceNeeded:
            require(len(paths) + len(pending) + 2 <= MAX_PATHS, "runtime branch path limit exceeded")
            pending.extend((choices + (False,), choices + (True,)))
        except OwnerLifetimeFault:
            paths.append(tuple(analysis.ir))
        else:
            paths.append(tuple(analysis.ir))
    # A path with no lifetime operations cannot reach a UAF.
    distinct = dict.fromkeys(path for path in paths if path)
    require(distinct, "no modeled lifetime operations")
    return "\n---\n".join("\n".join(path) for path in distinct)


def main():
    parser = argparse.ArgumentParser(description=__doc__)
    parser.add_argument("source", type=Path)
    parser.add_argument("--companion", type=Path, action="append", default=[])
    parser.add_argument("--support", required=True, type=Path)
    parser.add_argument("--entry", required=True, choices=("good", "bad"))
    parser.add_argument("--clang", default="clang")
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
