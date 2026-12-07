"""Lower supported Clang C/C++ AST operations to lifetime IR."""

import json
from pathlib import Path
import re
import subprocess
import sys


POINTER_TYPES = {"int *", "long *", "int64_t *", "char *", "wchar_t *"}
FILL_TYPES = {"memset": ("void *(void *, int, size_t)", "char *"),
              "wmemset": ("wchar_t *(wchar_t *, wchar_t, size_t)", "wchar_t *")}

MAX_PATHS = 64


class Unsupported(Exception):
    pass


class BranchChoiceNeeded(Exception):
    pass


class ExternalInputRemainder(Exception):
    """Stop a path whose external input is outside the concrete witnesses."""


class LoopBreak(Exception):
    """Stop the innermost interpreted loop."""


class PointerReturn(Exception):
    def __init__(self, binding):
        self.binding = binding


class PathTerminated(Exception):
    """Ends a path at a modeled process exit."""


class NullDereference(Exception):
    """Ends a path at a dereference of a proven null value."""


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


def container_type(node):
    canonical = node.get("type", {}).get("desugaredQualType", "")
    match = re.fullmatch(r"std::(?:(vector|list)<([\w:]+ \*)>|(map)<int, ([\w:]+ \*)>)", canonical)
    if match:
        return (match[1], match[2]) if match[1] else (match[3], match[4])
    return None


def unwrap_temporary(node, kinds):
    while kind(node) in kinds and len(inner(node)) == 1:
        node = inner(node)[0]
    return node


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
        self.record_pointer_aliases = {}
        self.integers = integers
        self.predicates = predicates
        self.record_fields = record_fields
        self.fills = fills
        self.libc = libc
        self.malloc_objects = set()
        self.track_allocation_family = False
        self.track_pointer_offsets = False
        self.track_storage_origin = False
        self.track_null = False
        self.scalar_storage = set()
        self.static_storage = set()
        self.non_heap_objects = set()
        self.pointer_positions = {}
        self.environment_lookup = None
        self.expired_environment_storage = set()
        self.environment_storage = None
        self.abstract_environment = None
        self.abstract_strings = {}
        self.abstract_lengths = {}
        self.failed_line_inputs = {}
        self.line_input_seen = False
        self.file_open_seen = False
        self.open_files = set()
        self.socket_states = {}
        self.socket_addresses = {}
        self.socket_input_seen = False
        self.character_values = {}
        self.literal_arrays = {}
        self.ir = []
        self.active = set()
        self.next_slot = 0
        self.random_predicates = set()
        self.branch_choices = iter(())
        self.pointer_addresses = {}
        self.local_slot_addresses = {}
        self.local_references = {}
        self.function_pointers = {}
        self.global_pointers = {}
        self.global_aliases = {}
        self.pointer_arrays = {}
        self.pointer_record_fields = {}
        self.pointer_records = {}
        self.containers = {}
        self.companion_classes = {}
        self.companion_methods = {}
        self.companion_objects = {}
        self.owner_records = {}
        self.owners = {}
        self.owner_extents = {}
        self.freed_owner_buffers = set()

    def constant(self, node, indices=None):
        expr = strip_implicit(node)
        if kind(expr) == "DeclRefExpr":
            ref = declaration_id(expr)
            ref = self.global_aliases.get(ref, ref)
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

    def pointer_value(self, expr, pointers, indices=None):
        binding = self.resolve_pointer(expr, pointers, indices)
        name = binding[0]
        base, _ = self.pointer_positions.get(name, (name, 0))
        if base in self.expired_environment_storage:
            raise ExternalInputRemainder
        return binding

    def resolve_pointer(self, expr, pointers, indices):
        if is_null_pointer(expr):
            return None, 0, False
        expr = unwrap_temporary(expr, {"ExprWithCleanups"})
        if self.track_storage_origin:
            expr = unwrap_temporary(expr, {"ParenExpr"})
            while expr.get("castKind") in ("ArrayToPointerDecay", "NoOp") and len(inner(expr)) == 1:
                expr, = inner(expr)
        expr = strip_implicit(expr)
        if (self.track_storage_origin and kind(expr) == "UnaryOperator"
                and expr.get("opcode") == "&" and len(inner(expr)) == 1):
            source = declaration_id(inner(expr)[0])
            name, extent, array = pointers.get(source, (None, 0, False))
            require(name and not array and source in self.scalar_storage,
                    "expected the address of a modeled scalar object")
            return name, extent, False
        if self.track_null and kind(expr) == "StringLiteral":
            raw = expr["value"].removeprefix("L")
            try:
                value = json.loads(raw)
            except ValueError as exc:
                raise Unsupported("unsupported string literal encoding") from exc
            require(value.isascii(), "expected an ASCII string literal")
            bindings = {}
            name = self.allocate(bindings, "literal", len(value) + 1, True, "non-heap")
            self.character_values[name] = dict(enumerate(value.encode("ascii") + b"\0"))
            return bindings["literal"]
        if self.track_pointer_offsets and kind(expr) == "BinaryOperator" and expr.get("opcode") in ("+", "-"):
            operator = expr["opcode"]
            left, right = binary(expr, operator)
            if operator == "+" and not left["type"]["qualType"].endswith(" *"):
                left, right = right, left
            value = self.scalar_value(right, pointers, indices or {})
            return self.shift_pointer(self.pointer_value(left, pointers, indices), value if operator == "+" else -value)
        if kind(expr) in ("CXXOperatorCallExpr", "CXXMemberCallExpr"):
            values, key = self.container_element(expr)
            require(key in values, "expected an existing container element")
            return values[key]
        if kind(expr) == "ArraySubscriptExpr":
            values, index = self.pointer_array_slot(expr)
            require(index in values, "pointer array element is uninitialized")
            return values[index]
        if kind(expr) == "MemberExpr":
            owner = self.pointer_record_owner(expr)
            binding = self.pointer_records[owner]
            require(binding is not None, "pointer field is uninitialized")
            return binding
        ref = declaration_id(expr)
        ref = self.local_references.get(ref, ref)
        ref = self.global_aliases.get(ref, ref)
        binding = pointers.get(ref, self.global_pointers.get(ref))
        require(binding is not None and binding[1] is not None, "expected an initialized pointer")
        return binding

    def companion_body(self, record, method_kind, signature, binding=None, argument=None):
        method_entry = self.companion_methods.get((record, method_kind, signature))
        require(method_entry is not None, "missing companion class method definition")
        method, fields = method_entry
        body = [n for n in inner(method) if kind(n) == "CompoundStmt"]
        params = [n for n in inner(method) if kind(n) == "ParmVarDecl"]
        require(len(body) == 1 and len(params) == int(argument is not None)
                and not any(kind(n) == "CXXCtorInitializer" for n in inner(method)),
                "unsupported companion method body")
        local = {}
        if params:
            local[params[0]["id"]] = argument
        field_slot = f"field:{method['id']}"
        if fields:
            require(len(fields) == 1 and fields[0]["type"]["qualType"] in
                    POINTER_TYPES | set(self.record_fields.values()), "expected one owned pointer field")
            local[field_slot] = binding if binding is not None else (None, None, False)

        def lower_member(node):
            if kind(node) == "MemberExpr" and fields and node.get("referencedMemberDecl") == fields[0]["id"]:
                require(len(inner(node)) == 1 and kind(inner(node)[0]) == "CXXThisExpr",
                        "expected receiver member access")
                return {"kind": "DeclRefExpr", "type": node["type"],
                        "referencedDecl": {"id": field_slot, "kind": "VarDecl"}}
            if inner(node):
                return {**node, "inner": [lower_member(child) for child in inner(node)]}
            return node

        self.statement(lower_member(body[0]), local, set())
        return local.get(field_slot)

    def construct_companion(self, decl, initializer, pointers):
        declared = decl["type"]["qualType"]
        owner = decl["id"]
        constructor = initializer
        heap = declared.endswith(" *")
        heap_base = (self.track_allocation_family and heap
                     and kind(initializer) == "ImplicitCastExpr"
                     and initializer.get("castKind") == "DerivedToBase"
                     and len(inner(initializer)) == 1)
        if heap:
            if heap_base:
                initializer, = inner(initializer)
            require(kind(initializer) == "CXXNewExpr" and not initializer.get("isArray")
                    and not initializer.get("isPlacement") and len(inner(initializer)) == 1,
                    "expected single companion object allocation")
            constructor = inner(initializer)[0]
        base_ref = declared.startswith("const ") and declared.endswith(" &")
        if base_ref:
            constructor = unwrap_temporary(
                initializer, {"ExprWithCleanups", "ImplicitCastExpr", "MaterializeTemporaryExpr",
                              "CXXBindTemporaryExpr", "CXXTemporaryObjectExpr"}
            )
        require(kind(constructor) in ("CXXConstructExpr", "CXXTemporaryObjectExpr"),
                "expected companion object construction")
        record = constructor["type"]["qualType"].removeprefix("const ").split("::")[-1]
        info = self.companion_classes.get(record)
        require(info is not None, "unresolved companion class")
        base, fields, trivial_dtor, _ = info
        args = inner(constructor)
        signature = constructor.get("ctorType", {}).get("qualType")
        if base_ref or heap_base:
            base_info = self.companion_classes.get(base)
            expected_type = f"{base} *" if heap_base else f"const {base} &"
            require(declared == expected_type and not fields and trivial_dtor
                    and base_info is not None and base_info[:3] == (None, (), True)
                    and signature == "void () noexcept" and not args,
                    "unsupported base reference construction")
            self.companion_objects[owner] = (record, heap, None, True)
        else:
            require(declared == record + (" *" if heap else "") and base is None
                    and len(fields) == len(args) == 1,
                    "expected a concrete companion class with one owning field")
            argument = self.pointer_value(args[0], pointers)
            binding = self.companion_body(record, "CXXConstructorDecl", signature, argument=argument)
            self.companion_objects[owner] = (record, heap, binding, False)

    def destroy_companion(self, owner, heap):
        record, is_heap, binding, trivial = self.companion_objects[owner]
        require(heap == is_heap, "companion destruction does not match its storage duration")
        if trivial and heap:
            # The tracked heap receiver reached here through a base pointer
            # whose destructor is trivial and nonvirtual.
            self.ir.append("unsupported nonvirtual-base-delete")
        elif not trivial:
            self.companion_body(record, "CXXDestructorDecl", "void ()", binding=binding)
        del self.companion_objects[owner]

    def dispatch_companion(self, node, pointers):
        member = inner(node)[0].get("name")
        require(member, "expected a resolved virtual method")
        receiver, args = self.container_member(node, member, 1)
        owner = declaration_id(receiver)
        require(owner in self.companion_objects, "expected a tracked virtual receiver")
        record, heap, binding, trivial = self.companion_objects[owner]
        require(trivial and (not heap or self.track_allocation_family), "expected a tracked base receiver")
        argument = self.pointer_value(args[0], pointers)
        signature = f"void ({strip_implicit(args[0])['type']['qualType']})"
        if not heap:
            signature += " const"
        base = self.companion_classes[record][0]
        require(base and (member, signature) in self.companion_classes[base][3],
                "expected a virtual method declared on the base class")
        self.companion_body(record, f"CXXMethodDecl:{member}", signature, binding=binding, argument=argument)

    def container(self, expr):
        expr = strip_implicit(expr)
        ref = declaration_id(expr)
        model = self.containers.get(ref)
        require(model is not None and container_type(expr) == model[:2], "expected a tracked standard container")
        return model

    def container_member(self, expr, member, arity):
        parts = inner(expr)
        require(kind(expr) == "CXXMemberCallExpr" and len(parts) == arity + 1
                and kind(parts[0]) == "MemberExpr" and parts[0].get("name") == member
                and len(inner(parts[0])) == 1, f"expected a standard container {member} call")
        return inner(parts[0])[0], parts[1:]

    def container_element(self, expr):
        if kind(expr) == "CXXMemberCallExpr":
            receiver, _ = self.container_member(expr, "back", 0)
            family, _, values = self.container(receiver)
            require(family == "list" and values, "back() requires a nonempty tracked list")
            return values, len(values) - 1
        require(kind(expr) == "CXXOperatorCallExpr" and len(inner(expr)) == 3,
                "expected a container subscript")
        callee, receiver, subscript = inner(expr)
        callee = strip_implicit(callee)
        require(callee.get("referencedDecl", {}).get("name") == "operator[]",
                "expected the container subscript operator")
        family, _, values = self.container(receiver)
        key = self.constant(unwrap_temporary(subscript, {"MaterializeTemporaryExpr"}))
        require(family == "map" or (family == "vector" and key in values),
                "expected an in-range vector index or a map key")
        return values, key

    def append_container(self, expr, pointers):
        member = inner(expr)[0].get("name") if inner(expr) else None
        if member == "push_back":
            receiver, args = self.container_member(expr, member, 1)
            family, _, values = self.container(receiver)
            require(family == "list", "expected list::push_back")
        else:
            receiver, args = self.container_member(expr, "insert", 3)
            family, _, values = self.container(receiver)
            require(family == "vector" and self.constant(args[1]) == 1,
                    "expected one vector insertion")
            position = unwrap_temporary(args[0], {"ImplicitCastExpr", "CXXConstructExpr",
                                                  "MaterializeTemporaryExpr"})
            end_receiver, _ = self.container_member(position, "end", 0)
            require(declaration_id(end_receiver) == declaration_id(receiver),
                    "vector insert must use this vector's end iterator")
        values[len(values)] = self.pointer_value(args[-1], pointers)

    def pointer_record_owner(self, expr):
        require(kind(expr) == "MemberExpr" and len(inner(expr)) == 1 and not expr.get("isArrow"),
                "expected a direct field of a local pointer record")
        base, = inner(expr)
        type_id = base["type"].get("typeAliasDeclId")
        owner = declaration_id(base)
        require(owner in self.pointer_records
                and expr.get("referencedMemberDecl") in self.pointer_record_fields.get(type_id, ((), None))[0],
                "expected a tracked record's pointer field")
        return owner

    def pointer_array_slot(self, expr):
        require(len(inner(expr)) == 2, "expected a pointer array subscript")
        base, subscript = inner(expr)
        if base.get("castKind") == "ArrayToPointerDecay" and len(inner(base)) == 1:
            base = inner(base)[0]
        record = self.pointer_arrays.get(declaration_id(base))
        require(record is not None, "expected a tracked array of pointers")
        _, extent, values = record
        index = self.constant(subscript)
        require(0 <= index < extent, "pointer array index out of bounds")
        return values, index

    def call_pointer_helper(self, call, pointers, return_type):
        parts = inner(call)
        if self.track_pointer_offsets and kind(call) == "CallExpr" and len(parts) == 3:
            callee = self.libc.get(declaration_id(parts[0]))
            if callee in ("strchr", "wcschr"):
                arg = parts[1]
                if arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
                    arg, = inner(arg)
                binding = self.pointer_value(arg, pointers)
                name, extent, _ = binding
                base, start = self.character_position(name, extent, 0)
                needle = self.scalar_value(parts[2], pointers, {})
                known = self.character_values.get(base, {})
                self.ir.append(f"read {base}")
                for pos in range(start, extent):
                    require(pos in known, "string search value is not known")
                    if known[pos] == needle:
                        return self.shift_pointer(binding, pos - start)
                    if known[pos] == 0:
                        return None, 0, False
                raise Unsupported("string search has no terminator")
        require(kind(call) == "CallExpr" and len(parts) == 2,
                "expected a pointer-returning call with one argument")
        callee, arg = inner(call)
        target = declaration_id(callee)
        if self.track_pointer_offsets and self.libc.get(target) == "getenv":
            return self.environment_pointer(arg, return_type)
        if self.track_allocation_family and self.libc.get(target) in ("strdup", "wcsdup"):
            return self.duplicate_literal_array(arg, return_type)
        require(target in self.functions and target not in self.active,
                "unresolved or recursive pointer-returning call")
        fn = self.functions[target]
        params = [n for n in inner(fn) if kind(n) == "ParmVarDecl"]
        bodies = [n for n in inner(fn) if kind(n) == "CompoundStmt"]
        require(fn["type"]["qualType"] == f"{return_type}({return_type})"
                and len(params) == len(bodies) == 1, "unsupported pointer helper signature")
        bindings = {}
        if (return_type == "char *" and arg.get("castKind") == "ArrayToPointerDecay"
                and len(inner(arg)) == 1 and kind(inner(arg)[0]) == "StringLiteral"):
            try:
                value = json.loads(inner(arg)[0]["value"])
            except ValueError as exc:
                raise Unsupported("unsupported string literal encoding") from exc
            require(value.isascii() and "\0" not in value, "expected a plain ASCII string literal")
            name = self.allocate(bindings, params[0]["id"], len(value) + 1, True)
            self.character_values[name] = dict(enumerate(value.encode("ascii") + b"\0"))
        else:
            bindings[params[0]["id"]] = self.pointer_value(arg, pointers)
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
            elif param_type in POINTER_TYPES or param_type in self.record_fields.values():
                bindings[param["id"]] = self.pointer_value(arg, caller_pointers)
            elif expected := container_type(param):
                copy = unwrap_temporary(arg, {"CXXBindTemporaryExpr"})
                require(kind(copy) == "CXXConstructExpr" and len(inner(copy)) == 1,
                        "expected a standard container argument copy")
                family, element, values = self.container(inner(copy)[0])
                require((family, element) == expected, "container argument has a different type")
                self.containers[param["id"]] = (family, element, dict(values))
            elif (param_type.endswith("**") and arg.get("castKind") == "ArrayToPointerDecay"
                  and len(inner(arg)) == 1):
                record = self.pointer_arrays.get(declaration_id(inner(arg)[0]))
                require(record and param_type == f"{record[0]}*", "expected a matching array of pointers")
                self.pointer_arrays[param["id"]] = record
            elif param["type"].get("typeAliasDeclId") in self.pointer_record_fields:
                if kind(arg) == "CXXConstructExpr":
                    require(len(inner(arg)) == 1, "expected trivial record copy construction")
                    arg = inner(arg)[0]
                arg = strip_implicit(arg)
                source = declaration_id(arg)
                expected = self.pointer_record_fields[param["type"]["typeAliasDeclId"]]
                actual = self.pointer_record_fields.get(arg["type"].get("typeAliasDeclId"))
                require(source in self.pointer_records and self.pointer_records[source] is not None
                        and actual is not None and actual[1] == expected[1], "expected a compatible pointer record")
                self.pointer_records[param["id"]] = self.pointer_records[source]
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

    def environment_pointer(self, arg, pointer_type):
        require(pointer_type == "char *", "expected a narrow environment lookup")
        if arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
            arg, = inner(arg)
        require(arg.get("castKind") == "ArrayToPointerDecay" and len(inner(arg)) == 1
                and kind(inner(arg)[0]) == "StringLiteral", "expected a literal environment key")
        try:
            key = json.loads(inner(arg)[0]["value"])
        except ValueError as exc:
            raise Unsupported("unsupported environment key encoding") from exc
        require(key and key.isascii() and "=" not in key and "\0" not in key, "unsupported environment key")
        if self.environment_lookup is None:
            present = self.input_choice()
            witness = self.input_choice() if present else False
            self.environment_lookup = key, present, witness
        else:
            old_key, present, witness = self.environment_lookup
            if old_key != key:
                raise ExternalInputRemainder
        if not present:
            return None, 0, False
        if self.environment_storage is not None:
            self.expired_environment_storage.add(self.environment_storage)
        slot = {}
        name = self.allocate(slot, key, 2, True)
        self.environment_storage = name
        if witness:
            self.character_values[name] = {0: ord("A"), 1: 0}
        else:
            # The borrowed string's extent is opaque. Only a bounded
            # strncat contract may consume it on this path.
            self.abstract_environment = name
        return slot[key]

    def append_known_string(self, arguments, pointers, indices):
        require(len(arguments) == 3, "expected a bounded string append")
        destination, source, limit = arguments
        dst, extent, _ = self.pointer_value(destination, pointers, indices)
        src, _, _ = self.pointer_value(source, pointers, indices)
        count = self.scalar_value(limit, pointers, indices)
        require(count >= 0, "unsupported string append limit")
        dst_id, start = self.character_position(dst, extent, 0)
        src_id, src_start = self.pointer_positions.get(src, (src, 0))
        require(src and src_id != dst_id and dst_id != self.environment_storage,
                "string append needs a writable destination and disjoint source")
        dst_values = self.character_values.get(dst_id, {})
        src_values = self.character_values.get(src_id, {})
        while start in dst_values and dst_values[start] != 0:
            start += 1
        require(start in dst_values and start < extent, "destination string is not terminated")
        if src_id == self.abstract_environment:
            if src_start != 0 or start + count >= extent:
                raise ExternalInputRemainder
            self.abstract_strings[dst_id] = start + count
            self.character_values.pop(dst_id, None)
            self.ir.extend((f"read {dst_id}", f"read {src_id}"))
            return
        copied = []
        for index in range(count):
            require(index + src_start in src_values, "source string value is not known")
            value = src_values[index + src_start]
            if value == 0:
                break
            copied.append(value)
        require(start + len(copied) < extent, "string append exceeds its allocation")
        dst_values.update(enumerate([*copied, 0], start))
        self.ir.extend((f"read {dst_id}", f"read {src_id}"))

    def input_choice(self):
        choice = next(self.branch_choices, None)
        if choice is None:
            raise BranchChoiceNeeded
        return choice

    def open_input_file(self, args):
        require(len(args) == 2, "expected a file path and mode")
        literals = []
        for arg in args:
            if arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
                arg, = inner(arg)
            require(arg.get("castKind") == "ArrayToPointerDecay" and len(inner(arg)) == 1
                    and kind(inner(arg)[0]) == "StringLiteral", "expected a literal file path and mode")
            try:
                literals.append(json.loads(inner(arg)[0]["value"]))
            except ValueError as exc:
                raise Unsupported("unsupported file path or mode encoding") from exc
        path, mode = literals
        require(path and "\0" not in path and mode in ("r", "rb"), "unsupported input file mode or path")
        if self.file_open_seen:
            self.ir.append("overapproximate")
        self.file_open_seen = True
        if not self.input_choice():
            return None, 0, False
        handle = f"stream_{self.next_slot}"
        self.next_slot += 1
        self.open_files.add(handle)
        return handle, 0, False

    def read_input_line(self, args, pointers, indices):
        require(len(args) == 3, "expected a line buffer, count, and stream")
        destination, length, stream = args
        stream_id = declaration_id(stream)
        if self.libc.get(stream_id) != "stdin":
            handle, _, _ = self.pointer_value(stream, pointers, indices)
            require(handle in self.open_files, "line input uses an untracked stream")
        name, extent, array = self.pointer_value(destination, pointers, indices)
        count = self.scalar_value(length, pointers, indices)
        base, start = self.character_position(name, extent, 0)
        require(array and base != self.environment_storage and 2 <= count <= extent - start,
                "line input needs a writable buffer and an in-range count")
        repeated = self.line_input_seen
        if repeated:
            self.ir.append("overapproximate")
        self.line_input_seen = True
        known = self.character_values.setdefault(base, {})
        if not self.input_choice():
            # EOF may leave the buffer intact. On a read error the
            # destination can be indeterminate until the caller repairs it.
            self.failed_line_inputs[base] = start
            self.character_values[base] = {index: value for index, value in known.items() if index < start}
            self.ir.append(f"read {base}")
            return False
        if not repeated and self.input_choice():
            # A single-line stream containing ASCII A and EOF is a feasible witness.
            known.update({start: ord("A"), start + 1: 0})
        else:
            require(all(index in known and known[index] != 0 for index in range(start)),
                    "line input needs a known initialized prefix")
            self.abstract_strings[base] = start + count - 1
            self.character_values.pop(base, None)
        self.ir.append(f"read {base}")
        return True

    def abstract_string_length(self, expr, pointers):
        node = strip_implicit(expr)
        if kind(node) != "CallExpr" or len(inner(node)) != 2:
            return None
        callee, arg = inner(node)
        routine = self.libc.get(declaration_id(callee))
        if routine not in ("strlen", "wcslen"):
            return None
        name, _ = self.string_pointer(arg, pointers, "char *" if routine == "strlen" else "wchar_t *", "NoOp")
        base, offset = self.pointer_positions.get(name, (name, 0))
        return base if offset == 0 and base in self.abstract_strings else None

    def set_offset_integer(self, target, expr, pointers, indices):
        abstract = self.abstract_string_length(expr, pointers) if self.abstract_strings else None
        if abstract is None:
            value = self.scalar_value(expr, pointers, indices)
            self.abstract_lengths.pop(target, None)
            self.integers[target] = value
        else:
            self.integers.pop(target, None)
            self.abstract_lengths[target] = abstract
            self.ir.append(f"read {abstract}")

    def summarize_trim_newline(self, children, pointers):
        if len(children) != 2 or not self.abstract_lengths:
            return False
        test, body = children
        test = strip_implicit(test)
        if test.get("opcode") != "&&":
            return False
        positive, condition = map(strip_implicit, inner(test))
        if positive.get("opcode") != ">":
            return False
        length, zero = map(strip_implicit, inner(positive))
        if kind(length) != "DeclRefExpr":
            return False
        ident = declaration_id(length)
        base = self.abstract_lengths.get(ident)
        if base is None:
            return False

        def last_character(expr):
            expr = strip_implicit(expr)
            require(kind(expr) == "ArraySubscriptExpr" and len(inner(expr)) == 2,
                    "expected a bounded final-character access")
            array, index = inner(expr)
            count, one = binary(strip_implicit(index), "-")
            require(declaration_id(count) == ident and literal(one) == 1,
                    "expected the character before the terminator")
            name, _, _ = self.pointer_value(array, pointers)
            require(name == base and name in self.abstract_strings,
                    "expected the same abstract line buffer")

        try:
            require(literal(zero) == 0, "expected a positive length check")
            element, newline = binary(condition, "==")
            last_character(element)
            require(literal(newline, ("IntegerLiteral", "CharacterLiteral")) == 10,
                    "expected a newline comparison")
            statements = inner(body) if kind(body) == "CompoundStmt" else [body]
            require(len(statements) == 1, "unexpected effect in newline trimming")
            lhs, rhs = binary(statements[0], "=")
            last_character(lhs)
            require(literal(rhs, ("IntegerLiteral", "CharacterLiteral")) == 0,
                    "expected to replace the newline with a terminator")
        except Unsupported as exc:
            raise ExternalInputRemainder from exc
        # Both paths preserve the buffer's maximum length and pointer.
        self.ir.append(f"read {base}")
        self.abstract_lengths = {key: value for key, value in self.abstract_lengths.items() if value != base}
        return True

    def restore_failed_line(self, lhs, rhs, pointers, indices):
        if not self.failed_line_inputs or kind(lhs) != "ArraySubscriptExpr" or len(inner(lhs)) != 2:
            return False
        array, subscript = inner(lhs)
        name, extent, _ = self.pointer_value(array, pointers, indices)
        base, offset = self.pointer_positions.get(name, (name, 0))
        if base not in self.failed_line_inputs:
            return False
        position = offset + self.scalar_value(subscript, pointers, indices)
        if position != self.failed_line_inputs[base] or not 0 <= position < extent:
            raise ExternalInputRemainder
        if literal(rhs, ("IntegerLiteral", "CharacterLiteral")) != 0:
            raise ExternalInputRemainder
        self.character_values.setdefault(base, {})[position] = 0
        del self.failed_line_inputs[base]
        self.ir.append(f"read {base}")
        return True

    def offset_condition(self, node, pointers, indices):
        if node.get("castKind") == "PointerToBoolean" and len(inner(node)) == 1:
            return self.pointer_value(inner(node)[0], pointers, indices)[0] is not None
        node = strip_implicit(node)
        operator = node.get("opcode") if kind(node) == "BinaryOperator" else None
        if operator is None:
            if kind(node) == "DeclRefExpr" and node["type"]["qualType"].endswith(" *"):
                return self.pointer_value(node, pointers, indices)[0] is not None
            if kind(node) == "CallExpr" and len(inner(node)) == 1:
                if declaration_id(inner(node)[0]) in self.random_predicates:
                    return self.input_choice()
            return self.scalar_value(node, pointers, indices) != 0
        left, right = binary(node, operator)
        if self.track_null and operator in ("&", "|"):
            a, b = (self.offset_condition(arg, pointers, indices) for arg in (left, right))
            # Only boolean-valued operands can be interpreted as truth values here.
            require(all(kind(strip_implicit(arg)) == "BinaryOperator"
                        and strip_implicit(arg).get("opcode") in ("==", "!=")
                        for arg in (left, right)), "unsupported non-boolean bitwise condition")
            return a & b if operator == "&" else a | b
        if operator == "&&":
            return self.offset_condition(left, pointers, indices) and self.offset_condition(right, pointers, indices)
        if operator == "||":
            return self.offset_condition(left, pointers, indices) or self.offset_condition(right, pointers, indices)
        if operator in ("==", "!=") and is_null_pointer(right):
            call = strip_implicit(left)
            if kind(call) == "CallExpr" and inner(call):
                callee = self.libc.get(declaration_id(inner(call)[0]))
                require(callee in ("fgets", "fgetws"), "unsupported pointer-returning condition")
                present = self.read_input_line(inner(call)[1:], pointers, indices)
            else:
                present = self.pointer_value(left, pointers, indices)[0] is not None
            return present if operator == "!=" else not present
        require(operator in ("==", "!=", "<", ">", "<=", ">="), "unsupported comparison")
        a, b = (self.scalar_value(arg, pointers, indices) for arg in (left, right))
        return {"==": a == b, "!=": a != b, "<": a < b, ">": a > b, "<=": a <= b, ">=": a >= b}[operator]

    def socket_address_field(self, expr):
        fields = []
        while kind(expr) == "MemberExpr" and len(inner(expr)) == 1:
            fields.append(expr["name"])
            expr, = inner(expr)
        ident = declaration_id(expr)
        require(ident in self.socket_addresses, "expected a tracked IPv4 socket address")
        field = ".".join(reversed(fields))
        require(field in ("sin_family", "sin_addr.s_addr", "sin_port"), "unsupported IPv4 address field")
        return self.socket_addresses[ident], field

    def socket_address_argument(self, expr):
        while expr.get("castKind") in ("BitCast", "NoOp") and len(inner(expr)) == 1:
            expr, = inner(expr)
        require(kind(expr) == "UnaryOperator" and expr.get("opcode") == "&" and len(inner(expr)) == 1,
                "expected the address of an IPv4 socket record")
        return self.socket_addresses.get(declaration_id(inner(expr)[0]))

    def socket_scalar_call(self, callee, args, pointers, indices):
        require(sys.platform == "linux" and sys.byteorder == "little",
                "socket witnesses require the modeled Linux ABI")

        def value(arg):
            return self.scalar_value(arg, pointers, indices)

        if callee == "inet_addr":
            require(len(args) == 1, "expected one IPv4 literal")
            arg = args[0]
            if arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
                arg, = inner(arg)
            require(arg.get("castKind") == "ArrayToPointerDecay" and len(inner(arg)) == 1
                    and kind(inner(arg)[0]) == "StringLiteral", "expected an IPv4 literal")
            require(inner(arg)[0]["value"] == '"127.0.0.1"', "only loopback connect is modeled")
            return int.from_bytes(b"\x7f\x00\x00\x01", "little")
        if callee == "htons":
            require(len(args) == 1, "expected a port")
            port = value(args[0])
            require(0 < port <= 65535, "expected a nonzero TCP port")
            return int.from_bytes(port.to_bytes(2, "big"), "little")
        if callee == "socket":
            require(len(args) == 3 and tuple(map(value, args)) == (2, 1, 6), "expected an IPv4 TCP stream")
            if not self.input_choice():
                raise ExternalInputRemainder
            descriptor = 1000 + self.next_slot
            self.next_slot += 1
            self.socket_states[descriptor] = "created"
            return descriptor
        require(args, "expected a socket descriptor")
        descriptor = value(args[0])
        state = self.socket_states.get(descriptor)
        require(state is not None, "socket call uses an untracked descriptor")
        if callee in ("connect", "bind"):
            require(len(args) == 3 and state == "created" and value(args[2]) == 16,
                    "expected an unconfigured Linux IPv4 socket")
            address = self.socket_address_argument(args[1])
            expected_address = 16777343 if callee == "connect" else 0
            require(address is not None and address.get("sin_family") == 2
                    and address.get("sin_addr.s_addr") == expected_address and address.get("sin_port", 0),
                    "expected a configured loopback endpoint or wildcard listener")
            self.socket_states[descriptor] = "connected" if callee == "connect" else "bound"
            return 0
        if callee == "listen":
            require(len(args) == 2 and state == "bound" and value(args[1]) > 0,
                    "expected a bound socket and positive backlog")
            self.socket_states[descriptor] = "listening"
            return 0
        if callee == "accept":
            require(len(args) == 3 and state == "listening" and all(is_null_pointer(arg) for arg in args[1:]),
                    "expected accept without an address output")
            peer = 1000 + self.next_slot
            self.next_slot += 1
            self.socket_states[peer] = "connected"
            return peer
        require(callee == "recv" and len(args) == 4 and state == "connected" and value(args[3]) == 0,
                "expected an ordinary TCP receive")
        buffer = args[1]
        while (kind(buffer) == "ParenExpr" or buffer.get("castKind") in ("BitCast", "NoOp")) and len(inner(buffer)) == 1:
            buffer, = inner(buffer)
        pointer_type = buffer["type"]["qualType"]
        widths = {"char *": 1, "wchar_t *": 4}
        require(pointer_type in widths and not self.socket_input_seen, "unsupported receive buffer or repeated receive")
        self.socket_input_seen = True
        name, extent, array = self.pointer_value(buffer, pointers, indices)
        base, start = self.character_position(name, extent, 0)
        width = widths[pointer_type]
        require(array and base != self.environment_storage and width <= value(args[2]) <= (extent - start) * width,
                "receive exceeds the tracked buffer")
        # Only a concrete success witness is modeled. The alternate socket
        # branch already leaves the remaining executions inconclusive.
        self.character_values.setdefault(base, {})[start] = ord("A")
        self.ir.append(f"read {base}")
        return width

    def shift_pointer(self, binding, delta):
        name, extent, is_array = binding
        require(name and is_array, "pointer arithmetic requires a tracked array")
        base, start = self.pointer_positions.get(name, (name, 0))
        if base == self.abstract_environment or base in self.expired_environment_storage:
            raise ExternalInputRemainder
        position = start + delta
        require(0 <= position <= extent, "pointer arithmetic leaves its allocation")
        alias = f"object_{self.next_slot}"
        self.next_slot += 1
        self.pointer_positions[alias] = (base, position)
        self.ir.append(f"offset {alias} {name} {delta}")
        return alias, extent, is_array

    def character_position(self, name, extent, subscript):
        base, position = self.pointer_positions.get(name, (name, 0))
        if base in self.abstract_strings or base in self.failed_line_inputs or base in self.expired_environment_storage or (
            base is not None and base == self.abstract_environment
        ):
            raise ExternalInputRemainder
        position += subscript
        require(name and 0 <= position < extent, "character access is outside its allocation")
        return base, position

    def scalar_value(self, node, pointers, indices):
        node = strip_implicit(node)
        operands = inner(node)
        if kind(node) == "CStyleCastExpr" and len(operands) == 1:
            target = node["type"]["qualType"]
            limits = {"int": (-2**31, 2**31), "in_addr_t": (0, 2**32)}
            require(target in limits, "unsupported scalar cast")
            value = self.scalar_value(operands[0], pointers, indices)
            low, high = limits[target]
            require(low <= value < high, "integer cast exceeds its modeled range")
            return value
        if kind(node) == "UnaryOperator" and node.get("opcode") == "-" and len(operands) == 1:
            return -self.scalar_value(operands[0], pointers, indices)
        if kind(node) == "UnaryExprOrTypeTraitExpr" and node.get("name") == "sizeof":
            t = node.get("argType", {}).get("qualType")
            if t is None and len(operands) == 1:
                t = operands[0].get("type", {}).get("qualType")
            sizes = {"char": 1, "wchar_t": 4, "struct sockaddr_in": 16}
            require(t in sizes, "sizeof operand outside the modeled Linux data layout")
            return sizes[t]
        if kind(node) == "BinaryOperator" and node.get("opcode") in ("+", "-", "*", "/"):
            left, right = (self.scalar_value(arg, pointers, indices) for arg in operands)
            match node["opcode"]:
                case "+": return left + right
                case "-": return left - right
                case "*": return left * right
                case "/":
                    require(left >= 0 and right > 0, "unsupported division operands")
                    return left // right
        if self.track_null and kind(node) == "MemberExpr" and node.get("isArrow") and len(operands) == 1:
            self.require_nonnull(self.pointer_value(operands[0], pointers, indices))
        if kind(node) == "ArraySubscriptExpr":
            name, index = self.array_position(node, pointers, indices)
        elif kind(node) == "UnaryOperator" and node.get("opcode") == "*":
            ptr, = operands
            binding = self.pointer_value(ptr, pointers, indices)
            self.require_nonnull(binding)
            name, extent, _ = binding
            name, index = self.character_position(name, extent, 0)
        elif kind(node) == "CallExpr" and operands:
            callee = self.libc.get(declaration_id(operands[0]))
            if callee in ("strlen", "wcslen") and len(operands) == 2:
                return self.string_length(operands[1], pointers, "char *" if callee == "strlen" else "wchar_t *")
            if callee in ("socket", "bind", "connect", "listen", "accept", "recv", "htons", "inet_addr"):
                return self.socket_scalar_call(callee, operands[1:], pointers, indices)
            return self.constant(node, indices)
        elif kind(node) == "CharacterLiteral":
            return literal(node, ("CharacterLiteral",))
        else:
            return self.constant(node, indices)
        known = self.character_values.get(name, {})
        require(index in known, "character value is not known")
        self.ir.append(f"read {name}")
        return known[index]

    def step_loop(self, node, pointers, counters, indices):
        parts = inner(node)
        if kind(node) == "BinaryOperator":
            target, value = binary(node, "=")
            counter = declaration_id(target)
            require(counter in counters, "expected a tracked loop counter")
            self.set_offset_integer(counter, value, pointers, indices)
            return
        require(kind(node) == "UnaryOperator" and len(parts) == 1
                and node.get("opcode") in ("++", "--"), "unsupported loop increment")
        target = declaration_id(parts[0])
        delta = 1 if node["opcode"] == "++" else -1
        if target in pointers and target not in counters:
            pointers[target] = self.shift_pointer(pointers[target], delta)
        else:
            require(target in counters and target in self.integers, "expected an initialized loop counter")
            self.integers[target] += delta

    def summarize_readonly_scan(self, condition, increment, body, pointers, counters, indices):
        """Check the effects of an indexed scan over a bounded terminated string."""
        if condition.get("opcode") != "<" or len(inner(condition)) != 2:
            return False
        index, limit = map(strip_implicit, inner(condition))
        if kind(index) != "DeclRefExpr" or kind(limit) != "CallExpr" or len(inner(limit)) != 2:
            return False
        callee, arg = inner(limit)
        routine = self.libc.get(declaration_id(callee))
        if routine not in ("strlen", "wcslen"):
            return False
        name, extent = self.string_pointer(arg, pointers, "char *" if routine == "strlen" else "wchar_t *", "NoOp")
        base, offset = self.pointer_positions.get(name, (name, 0))
        if base not in self.abstract_strings:
            return False
        try:
            counter = declaration_id(index)
            require(offset == 0 and self.abstract_strings[base] < extent
                    and counter in counters and counter not in indices and self.integers.get(counter) == 0,
                    "scan requires a zero-based local counter and in-bounds string")
            require(kind(increment) == "UnaryOperator" and increment.get("opcode") == "++"
                    and len(inner(increment)) == 1 and declaration_id(inner(increment)[0]) == counter,
                    "scan may only increment its local counter")
            stmts = inner(body) if kind(body) == "CompoundStmt" else [body]
            require(len(stmts) == 1 and kind(stmts[0]) == "IfStmt" and len(inner(stmts[0])) == 2,
                    "expected an optional early exit from the scan")
            test, on_match = inner(stmts[0])
            element, value = binary(strip_implicit(test), "==")
            element = strip_implicit(element)
            require(kind(element) == "ArraySubscriptExpr" and len(inner(element)) == 2,
                    "expected a character read")
            array, subscript = inner(element)
            require(declaration_id(array) == declaration_id(arg) and declaration_id(subscript) == counter,
                    "scan must read the bounded string at its current counter")
            literal(value, ("CharacterLiteral", "IntegerLiteral"))
            actions = inner(on_match) if kind(on_match) == "CompoundStmt" else [on_match]
            require(actions and kind(actions[-1]) == "BreakStmt", "scan must stop on the match")
            for action in actions[:-1]:
                require(kind(action) == "CallExpr" and len(inner(action)) == 2,
                        "unsupported effect inside scan")
                printer, message = inner(action)
                require(self.printers.get(declaration_id(printer)) == "char *",
                        "scan may only call the modeled literal printer")
                if message.get("castKind") == "NoOp" and len(inner(message)) == 1:
                    message, = inner(message)
                require(message.get("castKind") == "ArrayToPointerDecay" and len(inner(message)) == 1
                        and kind(inner(message)[0]) == "StringLiteral", "expected a literal message")
        except Unsupported as exc:
            raise ExternalInputRemainder from exc
        # An iteration can only read this allocation, print a literal,
        # and change the local index. Its final value depends on the input.
        self.ir.append(f"read {base}")
        self.integers.pop(counter)
        return True

    def bounded_loop(self, children, pointers, counters, indices):
        require(len(children) == 5 and not children[1], "unsupported for-loop shape")
        init, _, condition, increment, body = children
        if init:
            self.step_loop(init, pointers, counters, indices)
        if self.abstract_strings and self.summarize_readonly_scan(condition, increment, body, pointers, counters, indices):
            return
        operator = condition.get("opcode")
        require(operator in ("<", "!=", "=="), "unsupported for-loop condition")
        left, right = binary(condition, operator)
        for _ in range(101):
            a, b = (self.scalar_value(operand, pointers, indices) for operand in (left, right))
            if not {"<": a < b, "!=": a != b, "==": a == b}[operator]:
                return
            try:
                self.statement(body, pointers, counters, indices)
            except LoopBreak:
                return
            self.step_loop(increment, pointers, counters, indices)
        raise Unsupported("loop exceeded the modeled iteration bound")

    def require_nonnull(self, binding):
        name, extent, _ = binding
        if self.track_null and name is None and extent == 0:
            label = f"object_{self.next_slot}"
            self.ir.extend((f"alloc-null {label}", f"read {label}"))
            raise NullDereference

    def array_position(self, expr, pointers, indices):
        base, subscript = inner(expr)
        if self.track_storage_origin and base.get("castKind") == "ArrayToPointerDecay":
            require(len(inner(base)) == 1, "unsupported array base")
            base, = inner(base)
        binding = self.pointer_value(base, pointers, indices) if self.track_null else (
            pointers.get(declaration_id(base), (None, 0, False)))
        self.require_nonnull(binding)
        name, extent, is_array = binding
        if self.track_pointer_offsets:
            require(is_array, "expected a tracked array")
            return self.character_position(name, extent, self.scalar_value(subscript, pointers, indices))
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
            receiver = operands[0]
            if self.track_storage_origin and not expr.get("isArrow") and kind(receiver) == "DeclRefExpr":
                name, _, array = pointers.get(declaration_id(receiver), (None, 0, False))
                require(name and not array and receiver["type"]["qualType"] + " *"
                        == self.record_fields[expr["referencedMemberDecl"]], "expected a modeled local record")
                return name
            return self.allocation_name(receiver, pointers, indices, direct=expr.get("isArrow", False))
        if (kind(expr) == "UnaryOperator" and expr.get("opcode") == "*" and len(operands) == 1
                or direct and kind(expr) == "DeclRefExpr"):
            ptr = expr if direct else operands[0]
            binding = self.pointer_value(ptr, pointers, indices) if self.track_null else (
                pointers.get(declaration_id(ptr), (None, 0, False)))
            self.require_nonnull(binding)
            name, extent, is_array = binding
            if self.track_pointer_offsets and is_array:
                name, _ = self.character_position(name, extent, 0)
                return name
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
        if self.track_storage_origin and node.get("castKind") == "ArrayToPointerDecay":
            require(node["type"]["qualType"] == pointer_type and len(inner(node)) == 1,
                    "unexpected array element type")
            node, = inner(node)
        else:
            require(strip_implicit(node).get("type", {}).get("qualType") == pointer_type,
                    "unexpected string element type")
        ref = strip_implicit(node)
        binding = self.pointer_value(ref, pointers) if self.track_null else (
            pointers.get(declaration_id(ref), (None, 0, False)))
        self.require_nonnull(binding)
        name, extent, array = binding
        require(name and array, "expected a bound character array")
        return name, extent

    def fill(self, arguments, pointers, pointer_type):
        require(len(arguments) == 3, "unexpected fill arguments")
        name, extent = self.string_pointer(arguments[0], pointers, pointer_type, "BitCast")
        value = literal(arguments[1], ("IntegerLiteral", "CharacterLiteral"))
        count = self.constant(arguments[2])
        name, start = self.pointer_positions.get(name, (name, 0))
        if name in self.abstract_strings or name in self.failed_line_inputs or name in self.expired_environment_storage:
            raise ExternalInputRemainder
        require(name != self.environment_storage and 0 <= count <= extent - start and 0 <= value <= 127,
                "unsupported character fill")
        if count:
            self.ir.append(f"read {name}")
            self.character_values.setdefault(name, {}).update(dict.fromkeys(range(start, start + count), value))

    def string_length(self, arg, pointers, pointer_type):
        if self.track_pointer_offsets and arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
            arg, = inner(arg)
        if (kind(arg) == "ImplicitCastExpr" and arg.get("castKind") == "ArrayToPointerDecay"
                and len(inner(arg)) == 1 and kind(inner(arg)[0]) == "StringLiteral"):
            try:
                return len(json.loads(inner(arg)[0]["value"]))
            except ValueError as exc:
                raise Unsupported("unsupported string literal encoding") from exc
        name, extent = self.string_pointer(arg, pointers, pointer_type, "NoOp")
        name, start = self.pointer_positions.get(name, (name, 0))
        if (name in self.abstract_strings or name in self.failed_line_inputs
                or name in self.expired_environment_storage or name == self.abstract_environment):
            raise ExternalInputRemainder
        known = self.character_values.get(name, {})
        for index in range(start, extent):
            require(index in known, "string prefix is not initialized")
            if known[index] == 0:
                self.ir.append(f"read {name}")
                return index - start
        raise Unsupported("string has no known terminator")

    def duplicate_literal_array(self, arg, pointer_type):
        if kind(arg) == "ImplicitCastExpr" and arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
            arg, = inner(arg)
        require(kind(arg) == "ImplicitCastExpr" and arg.get("castKind") == "ArrayToPointerDecay"
                and len(inner(arg)) == 1, "expected a character array argument")
        element, extent = self.literal_arrays.get(declaration_id(inner(arg)[0]), (None, None))
        require(element is not None and pointer_type == f"{element} *",
                "expected a tracked literal-initialized array of the matching character type")
        success = next(self.branch_choices, None)
        if success is None:
            raise BranchChoiceNeeded
        if not success:
            return None, 0, False
        binding = {}
        self.allocate(binding, pointer_type, extent, True, "malloc")
        return binding[pointer_type]

    def allocate(self, pointers, target, extent, array, family=None):
        require(1 <= extent <= 100, "allocation exceeds the modeled bound")
        name = f"object_{self.next_slot}"
        self.next_slot += 1
        pointers[target] = (name, extent, array)
        if family == "non-heap":
            self.non_heap_objects.add(name)
            self.ir.append(f"alloc-non-heap {name}")
        elif self.track_allocation_family and family is not None:
            self.ir.append(f"alloc-family {name} {family}")
        else:
            self.ir.append(f"alloc {name}")
        return name

    def owner_field(self, expr, owner, field, parameter=None, other_owner=None):
        expr = strip_implicit(expr)
        require(kind(expr) == "MemberExpr" and expr.get("referencedMemberDecl") == field
                and len(inner(expr)) == 1, "expected the owning pointer member")
        base, = inner(expr)
        if kind(base) != "CXXThisExpr" and parameter is not None and declaration_id(base) == parameter:
            require(other_owner in self.owners, "unresolved source owner")
            return self.owners[other_owner]
        require(kind(base) == "CXXThisExpr"
                or declaration_id(base) == owner, "unresolved owner identity")
        return self.owners[owner]

    def owner_method(self, method, owner, *, literal_argument=None, other_owner=None, assignment=False):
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
            _, source = self.owner_field(expr, owner, field, parameter, other_owner)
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

        pending_null_check = False
        member_known_null = False

        def lower_stmt(stmt):
            nonlocal binding, pending_null_check, member_known_null
            parts = inner(stmt)
            if pending_null_check:
                require(kind(stmt) == "IfStmt" and len(parts) == 2,
                        "expected an immediate terminating check of the owned allocation")
                checked, null = binary(parts[0], "==")
                self.owner_field(checked, owner, field)
                require(is_null_pointer(null) and kind(parts[1]) == "CompoundStmt"
                        and len(inner(parts[1])) == 1,
                        "expected a null check of the owned allocation")
                self.require_allocation_failure_exit(inner(parts[1])[0])
                pending_null_check = False
                return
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
                    left, right = strip_implicit(left), strip_implicit(right)
                    if kind(right) == "CXXThisExpr":
                        left, right = right, left
                    require(assignment and other_owner is not None and kind(left) == "CXXThisExpr"
                            and kind(right) == "UnaryOperator" and right.get("opcode") == "&"
                            and len(inner(right)) == 1 and declaration_id(inner(right)[0]) == parameter,
                            "expected an object identity comparison")
                    if owner != other_owner:
                        lower_stmt(parts[1])
                    elif len(parts) == 3:
                        lower_stmt(parts[2])
            elif kind(stmt) == "BinaryOperator":
                lhs, rhs = binary(stmt, "=")
                self.owner_field(lhs, owner, field)
                if self.track_allocation_family and is_null_pointer(rhs):
                    binding = None
                    self.owners[owner] = record, binding
                    member_known_null = True
                    return
                if (self.track_allocation_family and kind(rhs) == "CStyleCastExpr"
                        and rhs.get("castKind") == "BitCast" and rhs["type"]["qualType"] == "char *"
                        and len(inner(rhs)) == 1 and kind(inner(rhs)[0]) == "CallExpr"):
                    call = inner(inner(rhs)[0])
                    require(call, "expected an owned allocation call")
                    allocator = self.libc.get(declaration_id(call[0]))
                    require(allocator in ("malloc", "calloc", "realloc")
                            and len(call) == (2 if allocator == "malloc" else 3),
                            "unsupported owned allocation call")
                    if allocator == "realloc":
                        original = call[1]
                        require(member_known_null and original.get("castKind") == "BitCast"
                                and len(inner(original)) == 1, "expected realloc of a known null member")
                        self.owner_field(inner(original)[0], owner, field)
                    if allocator == "calloc":
                        element_size = call[2]
                        require(kind(element_size) == "UnaryExprOrTypeTraitExpr"
                                and element_size.get("name") == "sizeof"
                                and element_size.get("argType", {}).get("qualType") == "char",
                                "expected calloc of character storage")
                    size_expr = call[2] if allocator == "realloc" else call[1]
                    family = "malloc"
                    pending_null_check = True
                else:
                    require(kind(rhs) == "CXXNewExpr" and rhs.get("isArray") and not rhs.get("isPlacement")
                            and not rhs.get("initStyle") and rhs["type"]["qualType"] == "char *"
                            and len(inner(rhs)) == 1, "expected an owning character array allocation")
                    size_expr = inner(rhs)[0]
                    family = "new-array"
                size, one = binary(size_expr, "+")
                require(kind(size) == "CallExpr" and len(inner(size)) == 2 and literal(one) == 1
                        and self.libc.get(declaration_id(inner(size)[0])) == "strlen",
                        "expected allocation sized to a string plus its terminator")
                data = string_bytes(inner(size)[1])
                binding = self.allocate({}, field, len(data), True, family)
                self.owners[owner] = record, binding
                self.owner_extents[binding] = len(data)
                member_known_null = False
            elif kind(stmt) == "CXXDeleteExpr":
                require(len(parts) == 1 and binding and
                        (self.track_allocation_family or stmt.get("isArray")),
                        "expected deletion of the owned array")
                self.owner_field(parts[0], owner, field)
                if self.track_allocation_family:
                    family = "new-array" if stmt.get("isArray") else "new"
                    self.ir.append(f"release-family {binding} {family}")
                else:
                    self.ir.append(f"free {binding}")
                self.freed_owner_buffers.add(binding)
            elif kind(stmt) == "CallExpr":
                callee = declaration_id(parts[0])
                if self.track_allocation_family and self.libc.get(callee) == "free":
                    require(len(parts) == 2 and binding and parts[1].get("castKind") == "BitCast"
                            and len(inner(parts[1])) == 1, "expected a direct free of the owned buffer")
                    self.owner_field(inner(parts[1])[0], owner, field)
                    self.ir.append(f"release-family {binding} malloc")
                    self.freed_owner_buffers.add(binding)
                    return
                if len(parts) == 2 and self.printers.get(declaration_id(parts[0])) == "char *":
                    string_bytes(parts[1])
                    return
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
        if assignment:
            require(body and kind(body[-1]) == "ReturnStmt" and len(inner(body[-1])) == 1,
                    "expected assignment to return the receiver")
            result, = inner(body[-1])
            require(kind(result) == "UnaryOperator" and result.get("opcode") == "*"
                    and len(inner(result)) == 1 and kind(inner(result)[0]) == "CXXThisExpr",
                    "assignment must return the receiver")
            body = body[:-1]
        for stmt in body:
            lower_stmt(stmt)
        require(not pending_null_check, "missing terminating null check of the owned allocation")

    def construct_owner(self, decl, initializer):
        record = self.owner_records[decl["type"]["qualType"]]
        require(kind(initializer) == "CXXConstructExpr" and len(inner(initializer)) == 1,
                "expected direct owner construction")
        arg, = inner(initializer)
        ctor_type = initializer.get("ctorType", {}).get("qualType")
        ctors = [fn for fn in inner(record) if kind(fn) == "CXXConstructorDecl"
                 and fn["type"]["qualType"] == ctor_type]
        require(len(ctors) == 1, "expected the resolved owning constructor")
        owner = decl["id"]
        if ctor_type.removesuffix(" noexcept") in (
            f"void ({record['name']} &)", f"void (const {record['name']} &)",
        ):
            source = declaration_id(arg)
            self.check_owner_copy(record, source)
            if ctors[0].get("isImplicit"):
                self.owners[owner] = self.owners[source]
            else:
                require(not any(kind(n) == "CXXCtorInitializer" for n in inner(ctors[0])),
                        "unsupported member initializer")
                self.owners[owner] = record, None
                self.owner_method(ctors[0], owner, other_owner=source)
            require(self.owners[owner][1], "copy did not initialize the owner")
            return
        mutable_argument = self.track_allocation_family and ctor_type == "void (char *)"
        if mutable_argument and arg.get("castKind") == "NoOp" and len(inner(arg)) == 1:
            arg, = inner(arg)
        require(arg.get("castKind") == "ArrayToPointerDecay" and len(inner(arg)) == 1
                and kind(inner(arg)[0]) == "StringLiteral", "expected a literal constructor argument")
        try:
            value = json.loads(inner(arg)[0]["value"])
        except ValueError as exc:
            raise Unsupported("unsupported string literal encoding") from exc
        require(value.isascii() and "\0" not in value, "expected a plain ASCII string literal")
        require((ctor_type == "void (const char *)" or mutable_argument)
                and not any(kind(n) == "CXXCtorInitializer" for n in inner(ctors[0])),
                "unsupported owning constructor")
        self.owners[owner] = record, None
        self.owner_method(ctors[0], owner, literal_argument=value.encode("ascii") + b"\0")
        require(self.owners[owner][1], "owner constructor did not initialize the member")

    def check_owner_copy(self, record, source):
        fields = [n for n in inner(record) if kind(n) == "FieldDecl"]
        require(source in self.owners and self.owners[source][0]["id"] == record["id"]
                and self.owners[source][1] and not record.get("bases")
                and len(fields) == 1 and fields[0]["type"]["qualType"] == "char *",
                "expected copy from a matching single-buffer owner")

    def lower_stack_allocation(self, expr, pointers, target):
        if kind(expr) != "CStyleCastExpr" or expr.get("castKind") != "BitCast" or len(inner(expr)) != 1:
            return False
        call, = inner(expr)
        args = inner(call)
        if kind(call) != "CallExpr" or len(args) != 2:
            return False
        callee = args[0]
        if callee.get("castKind") != "BuiltinFnToFnPtr" or len(inner(callee)) != 1:
            return False
        if self.libc.get(declaration_id(inner(callee)[0])) != "__builtin_alloca":
            return False
        element = expr["type"]["qualType"].removesuffix(" *")
        count, size = 1, args[1]
        if kind(size) == "BinaryOperator" and size.get("opcode") == "*":
            count_expr, size = binary(size, "*")
            count = self.constant(count_expr)
        if element == "char" and kind(size) != "UnaryExprOrTypeTraitExpr":
            require(count == 1, "expected a direct byte count")
            count = self.constant(size)
        else:
            require(kind(size) == "UnaryExprOrTypeTraitExpr" and size.get("name") == "sizeof"
                    and size.get("argType", {}).get("qualType") == element,
                    "expected stack allocation size to match pointer element type")
        self.allocate(pointers, target, count, True, "non-heap")
        return True

    def guarded_libc_allocation(self, stmt, following, pointers):
        if kind(stmt) == "BinaryOperator" and stmt.get("opcode") == "=":
            lhs, cast = binary(stmt, "=")
            target = declaration_id(lhs) if kind(lhs) == "DeclRefExpr" else None
        elif self.track_storage_origin and kind(stmt) == "DeclStmt" and len(inner(stmt)) == 1:
            lhs, = inner(stmt)
            if kind(lhs) != "VarDecl" or lhs.get("storageClass") or len(inner(lhs)) != 1:
                return False
            cast, = inner(lhs)
            target = lhs["id"]
        else:
            return False
        if kind(cast) != "CStyleCastExpr" or cast.get("castKind") != "BitCast":
            return False
        require(len(inner(cast)) == 1, "expected one cast operand")
        call, = inner(cast)
        args = inner(call)
        if kind(call) != "CallExpr" or len(args) < 2:
            return False
        if self.track_storage_origin and args[0].get("castKind") == "BuiltinFnToFnPtr":
            return False
        family = self.libc.get(declaration_id(args[0]))
        if family != "malloc" and not (
            self.track_allocation_family and family in ("calloc", "realloc")
        ):
            return False
        ptr_type = lhs["type"]["qualType"]
        require((target in pointers or kind(lhs) == "VarDecl") and ptr_type == cast["type"]["qualType"]
                and (ptr_type in POINTER_TYPES or ptr_type in self.record_fields.values()),
                "unsupported allocation destination")
        size = None
        if family == "calloc":
            require(len(args) == 3, "expected a calloc count and element size")
            count, size = args[1:]
        else:
            if family == "realloc":
                require(len(args) == 3, "expected a realloc pointer and size")
                original = args[1]
                if (kind(original) == "ImplicitCastExpr" and original.get("castKind") == "BitCast"
                        and original["type"]["qualType"] == "void *" and len(inner(original)) == 1):
                    original, = inner(original)
                require(self.pointer_value(original, pointers)[0] is None,
                        "only realloc of a known null pointer is supported")
            else:
                require(len(args) == 2, "expected a malloc size")
            count = args[-1]
            if self.track_storage_origin and kind(count) == "UnaryExprOrTypeTraitExpr":
                size = count
                count = None
            elif kind(count) == "BinaryOperator" and count.get("opcode") == "*":
                count, size = binary(count, "*")
        if size is None:
            require(ptr_type == "char *", "expected allocation size with sizeof")
        else:
            require(kind(size) == "UnaryExprOrTypeTraitExpr" and size.get("name") == "sizeof"
                    and size.get("argType", {}).get("qualType") == ptr_type.removesuffix(" *"),
                    "expected allocation size to match the pointer element type")
        if self.track_null and family == "malloc":
            extent = self.constant(count) if count is not None else 1
            require(1 <= extent <= 100, "allocation exceeds the modeled bound")
            if self.input_choice():
                self.malloc_objects.add(self.allocate(pointers, target, extent, True, "malloc"))
            else:
                pointers[target] = (None, 0, False)
            return 1
        require(kind(following) == "IfStmt" and len(inner(following)) == 2,
                "malloc must be followed by a terminating null check")
        condition, failure = inner(following)
        checked, null = binary(condition, "==")
        require(declaration_id(checked) == target and is_null_pointer(null)
                and kind(failure) == "CompoundStmt", "expected an immediate malloc null check")
        failure_steps = inner(failure)
        if self.track_storage_origin and len(failure_steps) == 2:
            diagnostic = inner(failure_steps[0])
            require(kind(failure_steps[0]) == "CallExpr" and len(diagnostic) == 2
                    and self.printers.get(declaration_id(diagnostic[0])) == "char *"
                    and kind(unwrap_temporary(diagnostic[1], {"ImplicitCastExpr"})) == "StringLiteral",
                    "unsupported allocation failure diagnostic")
            failure_steps = failure_steps[1:]
        require(len(failure_steps) == 1, "expected a terminating allocation failure block")
        self.require_allocation_failure_exit(failure_steps[0])
        self.malloc_objects.add(self.allocate(pointers, target, self.constant(count) if count is not None else 1, True, "malloc"))
        return 2

    def require_allocation_failure_exit(self, exit_call):
        exit_args = inner(exit_call)
        if (self.track_storage_origin and kind(exit_call) == "CallExpr" and len(exit_args) == 2
                and self.libc.get(declaration_id(exit_args[0])) == "exit"
                and kind(strip_implicit(exit_args[1])) == "IntegerLiteral"):
            return
        require(kind(exit_call) == "CallExpr" and len(exit_args) == 2
                and self.libc.get(declaration_id(exit_args[0])) == "exit"
                and kind(exit_args[1]) == "UnaryOperator" and exit_args[1].get("opcode") == "-"
                and len(inner(exit_args[1])) == 1 and literal(inner(exit_args[1])[0]) == 1,
                "expected malloc failure to terminate with exit(-1)")

    def lower_new(self, expr, pointers, target):
        require(kind(expr) == "CXXNewExpr", "unsupported allocation")
        placement = bool(expr.get("isPlacement"))
        if self.track_null and not placement:
            signature = expr.get("operatorNewDecl", {}).get("type", {}).get("qualType", "")
            require(signature and "noexcept" not in signature, "nullable operator new is unmodeled")
        if placement:
            require(self.track_storage_origin and
                    self.libc.get(expr.get("operatorNewDecl", {}).get("id")) == "identity-placement-new",
                    "unsupported placement allocator")
        ptr_type = expr["type"]["qualType"]
        require(ptr_type in POINTER_TYPES or ptr_type in self.record_fields.values(),
                "unsupported allocation type")
        array = expr.get("isArray", False)
        record = ptr_type in self.record_fields.values()
        operands = inner(expr)
        require(len(operands) == int(array) + int(record) + int(placement),
                "unsupported allocation initializer")
        if record:
            ctor = operands[int(array)]
            require(kind(ctor) == "CXXConstructExpr" and not inner(ctor)
                    and ctor.get("ctorType", {}).get("qualType") == "void () noexcept",
                    "expected trivial default construction")
        if placement:
            storage = operands[-1]
            require(not array and storage.get("castKind") == "BitCast" and len(inner(storage)) == 1,
                    "expected scalar placement in a tracked buffer")
            name, _, is_array = self.pointer_value(inner(storage)[0], pointers)
            require(is_array and name in self.non_heap_objects, "placement storage origin is unmodeled")
            pointers[target] = name, 1, False
            return
        extent = literal(operands[0]) if array else 1
        self.allocate(pointers, target, extent, array, "new-array" if array else "new")

    def statement(self, node, pointers, counters, indices=None):
        if kind(node) == "ExprWithCleanups" and len(inner(node)) == 1:
            node = inner(node)[0]
        if indices is None:
            indices = {}
        children = inner(node)
        node_kind = kind(node)
        if node_kind == "CompoundStmt":
            local_pointers = dict(pointers)
            local_counters = set(counters)
            existing_owners = set(self.owners)
            existing_companions = set(self.companion_objects)
            labels = {stmt["declId"]: i for i, stmt in enumerate(children)
                      if kind(stmt) == "LabelStmt"}
            visited = set()
            i = 0
            breaks_loop = False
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
                elif consumed := self.guarded_libc_allocation(
                        stmt, children[i + 1] if i + 1 < len(children) else {}, local_pointers):
                    i += consumed
                else:
                    try:
                        self.statement(stmt, local_pointers, local_counters, indices)
                    except LoopBreak:
                        breaks_loop = True
                        break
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
            for owner in reversed(tuple(self.companion_objects)):
                if owner not in existing_companions and not self.companion_objects[owner][1]:
                    self.destroy_companion(owner, False)
            if breaks_loop:
                raise LoopBreak
        elif node_kind == "DeclStmt":
            require(children, "empty declaration statement")
            for decl in children:
                require(kind(decl) == "VarDecl" and len(inner(decl)) <= 1, "unsupported local declaration")
                decl_type = decl["type"]["qualType"]
                primitive = r"int|long|int64_t|char|wchar_t"
                element, bracket, extent = decl_type.partition("[")
                record = element + " *" in self.record_fields.values()
                if decl.get("storageClass"):
                    require(self.track_storage_origin and decl.get("storageClass") == "static"
                            and (record or re.fullmatch(rf"(?:{primitive})(?:\[\d+\])?", decl_type))
                            and decl["id"] not in self.static_storage, "unsupported static local declaration")
                    self.static_storage.add(decl["id"])
                initializer = inner(decl)[0] if inner(decl) else None
                if self.track_storage_origin and record and (not bracket or re.fullmatch(r"\d+\]", extent)):
                    require(initializer is None or (
                        kind(initializer) == "CXXConstructExpr" and not inner(initializer)
                        and initializer.get("ctorType", {}).get("qualType") == "void () noexcept"),
                        "expected trivial record initialization")
                    if not bracket:
                        self.scalar_storage.add(decl["id"])
                    self.allocate(pointers, decl["id"], int(extent[:-1]) if bracket else 1,
                                  bool(bracket), "non-heap")
                elif self.track_storage_origin and (storage := re.fullmatch(
                        rf"(?:{primitive})\[(\d+)\]", decl_type)) and initializer is None:
                    self.allocate(pointers, decl["id"], int(storage[1]), True, "non-heap")
                elif self.track_storage_origin and re.fullmatch(primitive, decl_type):
                    self.scalar_storage.add(decl["id"])
                    self.allocate(pointers, decl["id"], 1, False, "non-heap")
                    counters.add(decl["id"])
                    if initializer is not None:
                        self.set_offset_integer(decl["id"], initializer, pointers, indices)
                elif self.track_pointer_offsets and decl_type == "struct sockaddr_in":
                    require(initializer is None or (
                        kind(initializer) == "CXXConstructExpr" and not inner(initializer)
                        and initializer.get("ctorType", {}).get("qualType") == "void () noexcept"),
                        "unsupported IPv4 address initializer")
                    self.socket_addresses[decl["id"]] = {}
                elif self.track_pointer_offsets and decl_type == "FILE *":
                    require(initializer is None, "unsupported file handle initializer")
                    pointers[decl["id"]] = (None, None, False)
                elif decl_type in POINTER_TYPES or decl_type in self.record_fields.values():
                    if initializer is None:
                        pointers[decl["id"]] = (None, None, False)
                    elif is_null_pointer(initializer):
                        pointers[decl["id"]] = (None, 0, False)
                    else:
                        expr = unwrap_temporary(initializer, {"ExprWithCleanups"})
                        if self.track_storage_origin and self.lower_stack_allocation(expr, pointers, decl["id"]):
                            continue
                        if self.track_storage_origin and kind(expr) == "CXXNewExpr":
                            self.lower_new(expr, pointers, decl["id"])
                            continue
                        if self.track_storage_origin and expr.get("castKind") in ("ArrayToPointerDecay", "NoOp"):
                            pointers[decl["id"]] = self.pointer_value(expr, pointers)
                            continue
                        expr = strip_implicit(expr)
                        if kind(expr) == "UnaryOperator" and expr.get("opcode") == "*" and len(inner(expr)) == 1:
                            address_id = declaration_id(inner(expr)[0])
                            if address_id in self.local_slot_addresses:
                                slot_type, slot = self.local_slot_addresses[address_id]
                                binding = pointers.get(slot)
                            else:
                                slot_type, binding = self.pointer_addresses.get(address_id, (None, None))
                            require(slot_type == decl_type, "pointer slot has an incompatible type")
                            if self.track_null and address_id in self.local_slot_addresses and binding == (None, None, False):
                                raise Unsupported("uninitialized local pointer read through a pointer slot")
                            require(binding is not None and binding[1] is not None,
                                    "expected an initialized pointer slot")
                            pointers[decl["id"]] = binding
                        elif kind(expr) == "CallExpr":
                            pointers[decl["id"]] = self.call_pointer_helper(expr, pointers, decl_type)
                        else:
                            pointers[decl["id"]] = self.pointer_value(initializer, pointers)
                elif decl_type.startswith("void (*)("):
                    require(initializer is not None, "expected a fixed function pointer initializer")
                    target = declaration_id(initializer)
                    require(target in self.functions, "expected a known function pointer target")
                    self.function_pointers[decl["id"]] = target
                elif model := container_type(decl):
                    element_type = self.record_pointer_aliases.get(model[1], model[1])
                    require(kind(initializer or {}) == "CXXConstructExpr" and not inner(initializer)
                            and (element_type in POINTER_TYPES or element_type in self.record_fields.values()),
                            "expected an empty standard container of modeled pointers")
                    self.containers[decl["id"]] = (*model, {})
                elif (self.track_allocation_family
                      and (chars := re.fullmatch(r"(char|wchar_t)\[(\d+)\]", decl_type))):
                    require(kind(initializer or {}) == "StringLiteral",
                            "expected a literal-initialized character array")
                    element, capacity = chars.groups()
                    raw = initializer["value"]
                    if element == "wchar_t":
                        require(raw.startswith('L"'), "expected a wide string literal")
                        raw = raw[1:]
                    try:
                        value = json.loads(raw)
                    except ValueError as exc:
                        raise Unsupported("unsupported string literal encoding") from exc
                    require(value.isascii() and "\0" not in value and len(value) < int(capacity),
                            "expected a terminated ASCII string")
                    self.literal_arrays[decl["id"]] = element, len(value) + 1
                elif match := re.fullmatch(r"(.+ \*)\[(\d+)\]", decl_type):
                    ptr_type, count = match.groups()
                    require(initializer is None and 1 <= int(count) <= 100
                            and (ptr_type in POINTER_TYPES or ptr_type in self.record_fields.values()),
                            "unsupported array of pointers")
                    self.pointer_arrays[decl["id"]] = (ptr_type, int(count), {})
                elif decl_type.endswith("*&"):
                    require(initializer is not None, "expected a direct pointer reference initializer")
                    slot = declaration_id(initializer)
                    require(slot in pointers and initializer["type"]["qualType"] + "&" == decl_type,
                            "expected a local pointer of the reference type")
                    self.local_references[decl["id"]] = slot
                elif decl_type.removeprefix("const ").removesuffix(" &").removesuffix(" *") in self.companion_classes:
                    self.construct_companion(decl, initializer or {}, pointers)
                elif decl_type in self.owner_records:
                    self.construct_owner(decl, initializer or {})
                elif decl["type"].get("typeAliasDeclId") in self.pointer_record_fields:
                    require(initializer is None or kind(initializer) == "CXXConstructExpr"
                            and not inner(initializer), "expected a default-initialized pointer record")
                    self.pointer_records[decl["id"]] = None
                elif decl_type.endswith("**"):
                    if (initializer is not None and kind(initializer) == "UnaryOperator"
                            and initializer.get("opcode") == "&" and len(inner(initializer)) == 1):
                        expr, = inner(initializer)
                        slot = declaration_id(expr)
                        slot_type = expr["type"]["qualType"]
                        require(slot in pointers and decl_type == f"{slot_type}*",
                                "expected the address of an in-scope pointer slot")
                        self.local_slot_addresses[decl["id"]] = (slot_type, slot)
                        continue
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
                        require(decl_type == "size_t" or self.track_pointer_offsets,
                                "unsupported initialized local integer")
                        if self.track_pointer_offsets:
                            self.set_offset_integer(decl["id"], initializer, pointers, indices)
                        else:
                            self.integers[decl["id"]] = literal(initializer)
        elif node_kind == "BinaryOperator":
            lhs, rhs = binary(node, "=")
            if kind(lhs) == "DeclRefExpr":
                target = declaration_id(lhs)
                target = self.global_aliases.get(target, target)
                if target in self.integers or (self.track_pointer_offsets and
                                               (target in counters or target in self.abstract_lengths)):
                    require(lhs["type"]["qualType"] in ("int", "size_t") or target in self.scalar_storage,
                            "assignment to immutable integer")
                    call = inner(rhs)
                    if self.track_pointer_offsets:
                        self.set_offset_integer(target, rhs, pointers, indices)
                    elif (kind(rhs) == "CallExpr" and len(call) == 2
                            and self.libc.get(declaration_id(call[0])) == "strlen"):
                        self.integers[target] = self.string_length(call[1], pointers, "char *")
                    else:
                        self.integers[target] = self.constant(rhs, indices)
                    return
                if target in self.global_pointers:
                    self.global_pointers[target] = self.pointer_value(rhs, pointers)
                    return
                require(target in pointers, "assignment to an untracked local")
                if is_null_pointer(rhs):
                    pointers[target] = (None, 0, False)
                elif self.track_pointer_offsets and kind(rhs) == "BinaryOperator" and rhs.get("opcode") in ("+", "-"):
                    pointers[target] = self.pointer_value(rhs, pointers, indices)
                elif (self.track_pointer_offsets and kind(rhs) == "CallExpr" and inner(rhs)
                      and self.libc.get(declaration_id(inner(rhs)[0])) == "fopen"):
                    require(lhs["type"]["qualType"] == "FILE *", "expected a file handle destination")
                    pointers[target] = self.open_input_file(inner(rhs)[1:])
                elif kind(rhs) == "CallExpr":
                    pointers[target] = self.call_pointer_helper(rhs, pointers, lhs["type"]["qualType"])
                elif self.track_storage_origin and (
                        kind(rhs) == "UnaryOperator" and rhs.get("opcode") == "&"
                        or rhs.get("castKind") in ("ArrayToPointerDecay", "NoOp")):
                    pointers[target] = self.pointer_value(rhs, pointers, indices)
                elif self.track_storage_origin and self.lower_stack_allocation(rhs, pointers, target):
                    return
                elif kind(rhs) == "ImplicitCastExpr" and rhs.get("castKind") == "LValueToRValue":
                    pointers[target] = self.pointer_value(rhs, pointers)
                else:
                    self.lower_new(rhs, pointers, target)
            else:
                if self.track_pointer_offsets and self.restore_failed_line(lhs, rhs, pointers, indices):
                    return
                if (self.track_pointer_offsets and kind(lhs) == "MemberExpr"
                        and not lhs["type"]["qualType"].endswith(" *")
                        and not (self.track_storage_origin
                                 and lhs.get("referencedMemberDecl") in self.record_fields)):
                    fields, field = self.socket_address_field(lhs)
                    fields[field] = self.scalar_value(rhs, pointers, indices)
                    return
                if kind(lhs) == "CXXOperatorCallExpr":
                    require(len(inner(lhs)) == 3, "expected a container subscript assignment")
                    _, receiver, _ = inner(lhs)
                    family, _, _ = self.container(receiver)
                    require(family == "map", "only map subscript assignment is supported")
                    values, key = self.container_element(lhs)
                    values[key] = self.pointer_value(rhs, pointers)
                    return
                if kind(lhs) == "MemberExpr" and lhs["type"]["qualType"].endswith(" *"):
                    owner = self.pointer_record_owner(lhs)
                    self.pointer_records[owner] = self.pointer_value(rhs, pointers)
                    return
                if kind(lhs) == "ArraySubscriptExpr" and lhs["type"]["qualType"].endswith(" *"):
                    values, index = self.pointer_array_slot(lhs)
                    values[index] = self.pointer_value(rhs, pointers)
                    return
                if (kind(lhs) == "UnaryOperator" and lhs.get("opcode") == "*" and len(inner(lhs)) == 1
                        and lhs["type"]["qualType"].endswith(" *")):
                    address = self.local_slot_addresses.get(declaration_id(inner(lhs)[0]))
                    require(address and address[0] == lhs["type"]["qualType"] and address[1] in pointers,
                            "expected a writable local pointer slot")
                    pointers[address[1]] = self.pointer_value(rhs, pointers)
                    return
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
                    require(name != self.environment_storage and 0 <= value <= 127, "unsupported character store")
                    self.character_values.setdefault(name, {})[index] = value
        elif node_kind == "CXXDeleteExpr":
            require(len(children) == 1, "unsupported delete expression")
            if is_null_pointer(children[0]):
                return
            delete_ref = strip_implicit(children[0])
            if kind(delete_ref) == "DeclRefExpr" and declaration_id(delete_ref) in self.companion_objects:
                require(not node.get("isArray"), "expected scalar companion object deletion")
                self.destroy_companion(declaration_id(delete_ref), True)
                return
            name, _, array = self.pointer_value(children[0], pointers)
            if name is None:
                return
            array_delete = node.get("isArray", False)
            if self.track_allocation_family:
                family = "new-array" if array_delete else "new"
                self.ir.append(f"release-family {name} {family}")
            else:
                require(name and name not in self.malloc_objects and array == array_delete,
                        "delete form mismatches allocation")
                self.ir.append(f"free {name}")
        elif node_kind == "IfStmt":
            require(len(children) in (2, 3), "unsupported conditional")
            cond = children[0] if self.track_pointer_offsets else strip_implicit(children[0])
            if self.track_pointer_offsets:
                if self.summarize_trim_newline(children, pointers):
                    return
                selected = self.offset_condition(cond, pointers, indices)
            elif kind(cond) == "BinaryOperator":
                operator = cond.get("opcode")
                require(operator in ("==", "!="), "unsupported comparison")
                left, right = binary(cond, operator)
                if is_null_pointer(right):
                    ptr = declaration_id(left)
                    require(ptr in pointers and pointers[ptr][1] is not None,
                            "null test requires an initialized pointer")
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
        elif self.track_pointer_offsets and node_kind == "BreakStmt":
            raise LoopBreak
        elif self.track_pointer_offsets and node_kind == "UnaryOperator":
            self.step_loop(node, pointers, counters, indices)
        elif node_kind == "ForStmt":
            if self.track_pointer_offsets:
                self.bounded_loop(children, pointers, counters, indices)
                return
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
        elif self.track_pointer_offsets and node_kind == "DoStmt":
            require(len(children) == 2 and literal(children[1]) == 0, "expected a single-iteration do block")
            try:
                self.statement(children[0], pointers, counters, indices)
            except LoopBreak:
                pass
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
            try:
                self.statement({"kind": "CompoundStmt", "inner": body}, pointers, counters, indices)
            except LoopBreak:
                pass
        elif node_kind == "CXXMemberCallExpr":
            member = children[0] if children else {}
            base = inner(member)
            expression = base[0] if len(base) == 1 else {}
            if self.track_allocation_family and member.get("isArrow"):
                expression = strip_implicit(expression)
            receiver = declaration_id(expression) if kind(expression) == "DeclRefExpr" else None
            if receiver in self.companion_objects:
                self.dispatch_companion(node, pointers)
            elif receiver in self.owners:
                require(len(children) == 1, "expected an owner method without arguments")
                record, _ = self.owners[receiver]
                methods = [fn for fn in inner(record) if kind(fn) == "CXXMethodDecl"
                           and fn["id"] == member.get("referencedMemberDecl")]
                require(len(methods) == 1, "expected a resolved owner method")
                self.owner_method(methods[0], receiver)
            else:
                self.append_container(node, pointers)
        elif node_kind == "CXXOperatorCallExpr":
            require(len(children) == 3, "expected a binary assignment operator")
            callee, lhs, rhs = children
            owner = declaration_id(lhs)
            other_owner = declaration_id(rhs)
            require(owner in self.owners, "expected assignment to a tracked owner")
            record, _ = self.owners[owner]
            self.check_owner_copy(record, other_owner)
            methods = [fn for fn in inner(record) if kind(fn) == "CXXMethodDecl"
                       and fn.get("name") == "operator=" and fn["id"] == declaration_id(callee)]
            require(len(methods) == 1, "expected the resolved assignment operator")
            if methods[0].get("isImplicit"):
                self.owners[owner] = self.owners[other_owner]
            else:
                self.owner_method(methods[0], owner, other_owner=other_owner, assignment=True)
        elif node_kind == "CallExpr":
            require(children, "unexpected empty call")
            callee = declaration_id(children[0])
            callee = self.function_pointers.get(callee, callee)
            if callee in self.printers:
                require(len(children) == 2, "unexpected printer arguments")
                arg = children[1]
                if self.printers[callee] in ("char *", "wchar_t *"):
                    if self.track_pointer_offsets:
                        literal_arg = inner(arg)[0] if arg.get("castKind") == "NoOp" and len(inner(arg)) == 1 else arg
                        if (literal_arg.get("castKind") == "ArrayToPointerDecay"
                                and len(inner(literal_arg)) == 1
                                and kind(inner(literal_arg)[0]) == "StringLiteral"):
                            return
                    expr = strip_implicit(arg)
                    if self.track_null and (is_null_pointer(arg) or (
                            kind(expr) == "DeclRefExpr" and self.pointer_value(expr, pointers)[0] is None)):
                        # The supplied string-printer contract guards null before reading.
                        return
                    if kind(expr) == "MemberExpr" and len(inner(expr)) == 1:
                        owner = declaration_id(inner(expr)[0])
                        require(owner in self.owners and self.printers[callee] == "char *",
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
                        self.string_length(arg, pointers, self.printers[callee])
                elif self.printers[callee] == "record":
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
            elif self.track_null and self.libc.get(callee) == "exit":
                require(len(children) == 2, "unsupported exit call")
                self.scalar_value(children[1], pointers, indices)
                raise PathTerminated
            elif self.track_pointer_offsets and self.libc.get(callee) == "close":
                require(len(children) == 2, "expected one descriptor to close")
                descriptor = self.scalar_value(children[1], pointers, indices)
                require(descriptor in self.socket_states, "close uses an untracked socket")
                del self.socket_states[descriptor]
            elif (self.track_pointer_offsets and callee in self.fills and len(children) == 4
                  and children[1].get("castKind") == "BitCast" and len(inner(children[1])) == 1
                  and inner(children[1])[0].get("type", {}).get("qualType") == "struct sockaddr_in *"):
                address = self.socket_address_argument(children[1])
                require(address is not None and self.scalar_value(children[2], pointers, indices) == 0
                        and self.scalar_value(children[3], pointers, indices) == 16,
                        "expected a complete zero-fill of the IPv4 address")
                address.update(dict.fromkeys(("sin_family", "sin_addr.s_addr", "sin_port"), 0))
            elif callee in self.fills:
                self.fill(children[1:], pointers, self.fills[callee])
            elif self.track_pointer_offsets and self.libc.get(callee) == "fclose":
                require(len(children) == 2, "expected one file handle")
                handle, _, _ = self.pointer_value(children[1], pointers, indices)
                require(handle in self.open_files, "close of an untracked stream")
                self.open_files.remove(handle)
            elif self.track_pointer_offsets and self.libc.get(callee) == "strncat":
                self.append_known_string(children[1:], pointers, indices)
            elif self.track_pointer_offsets and self.libc.get(callee) in ("strcpy", "wcscpy"):
                require(len(children) == 3, "expected a string copy")
                name, extent, _ = self.pointer_value(children[1], pointers)
                source = children[2]
                if source.get("castKind") == "NoOp" and len(inner(source)) == 1:
                    source, = inner(source)
                require(source.get("castKind") == "ArrayToPointerDecay" and len(inner(source)) == 1
                        and kind(inner(source)[0]) == "StringLiteral", "expected a literal string source")
                raw = inner(source)[0]["value"]
                if self.libc[callee] == "wcscpy":
                    require(raw.startswith('L"'), "expected a wide string literal")
                    raw = raw[1:]
                try:
                    value = json.loads(raw)
                except ValueError as exc:
                    raise Unsupported("unsupported string literal encoding") from exc
                require(value.isascii() and "\0" not in value, "expected an ASCII string literal")
                base, start = self.character_position(name, extent, 0)
                require(base != self.environment_storage and start + len(value) < extent,
                        "string copy needs a writable destination with enough space")
                self.character_values.setdefault(base, {}).update(enumerate(value.encode() + b"\0", start))
                self.ir.append(f"read {base}")
            elif self.libc.get(callee) == "free":
                require(len(children) == 2 and children[1].get("castKind") == "BitCast"
                        and len(inner(children[1])) == 1, "expected a direct free argument")
                name, _, _ = self.pointer_value(inner(children[1])[0], pointers)
                if name is None:
                    return
                if self.track_allocation_family:
                    self.ir.append(f"release-family {name} malloc")
                else:
                    require(name in self.malloc_objects, "free requires a tracked malloc allocation")
                    self.ir.append(f"free {name}")
            else:
                self.call(callee, children[1:], pointers)
        elif node_kind == "ReturnStmt":
            require(len(children) == 1, "expected a pointer return value")
            if is_null_pointer(children[0]):
                raise PointerReturn((None, 0, False))
            raise PointerReturn(self.pointer_value(children[0], pointers))
        else:
            require(node_kind == "NullStmt", f"unsupported statement: {node_kind}")


def read_ast(clang, source, include_dir, *, c_mode=False, implicit_headers=()):
    language_flags = ["-x", "c", "-std=c17"] if c_mode else [
        "--driver-mode=g++", "-x", "c++", "-std=c++17",
    ]
    result = subprocess.run(
        [clang, *language_flags, *[arg for header in implicit_headers for arg in ("-include", header)],
         "-I", str(include_dir), "-fsyntax-only",
         "-Xclang", "-ast-dump=json", str(source)], check=True, stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout)


def declarations(ast):
    for node in inner(ast):
        if kind(node) == "LinkageSpecDecl":
            yield from declarations(node)
        else:
            yield node


def prefix_ast_ids(node, prefix):
    for key, value in node.items():
        if isinstance(value, dict):
            prefix_ast_ids(value, prefix)
        elif isinstance(value, list):
            for element in value:
                if isinstance(element, dict):
                    prefix_ast_ids(element, prefix)
        elif key in ("id", "previousDecl", "referencedMemberDecl", "declId", "targetLabelDeclId",
                     "typeAliasDeclId", "parentDeclContextId"):
            node[key] = f"{prefix}:{value}"


def companion_classes(ast, source_nodes, namespace_name, header):
    records = {n["id"]: n for group in inner(ast) if kind(group) == "NamespaceDecl"
               and group.get("name") == namespace_name and group.get("loc", {}).get("file") == header
               for n in inner(group) if kind(n) == "CXXRecordDecl" and n.get("completeDefinition")}
    classes, methods = {}, {}
    for record in records.values():
        bases = record.get("bases", [])
        if len(bases) > 1 or any(base.get("access") != "public" or base.get("isVirtual") for base in bases):
            continue
        base = bases[0]["type"]["qualType"] if bases else None
        fields = tuple(n["type"]["qualType"] for n in inner(record) if kind(n) == "FieldDecl")
        info = record.get("definitionData", {})
        trivial = (info.get("dtor", {}).get("trivial", False)
                   and not info.get("hasUserDeclaredConstructor")
                   and not any(kind(n) == "CXXConstructorDecl" and not n.get("isImplicit")
                               for n in inner(record)))
        virtual_methods = frozenset((n["name"], n["type"]["qualType"]) for n in inner(record)
                                    if kind(n) == "CXXMethodDecl" and n.get("virtual"))
        classes[record["name"]] = (base, fields, trivial, virtual_methods)
    for node in source_nodes:
        record = records.get(node.get("parentDeclContextId"))
        operation = kind(node)
        if (record and record["name"] in classes
                and operation in ("CXXConstructorDecl", "CXXDestructorDecl", "CXXMethodDecl")
                and any(kind(n) == "CompoundStmt" for n in inner(node))):
            if operation == "CXXMethodDecl":
                operation += f":{node['name']}"
            signature = node["type"]["qualType"].removesuffix(" noexcept")
            fields = [n for n in inner(record) if kind(n) == "FieldDecl"]
            methods[(record["name"], operation, signature)] = (node, fields)
    return classes, methods


def prepare_translation_unit(ast, source, source_nodes, local_declarations, prefix,
                             *, namespace_name, class_header, trusted_include_origins,
                             printer_names, record_fields, record_pointer_aliases,
                             integers, predicates, random_predicate):
    """Collect lowering metadata from an adapter-selected translation unit."""
    c_mode = source.suffix == ".c"
    if prefix is not None:
        prefix_ast_ids(ast, prefix)
        printer_names = {f"{prefix}:{key}": value for key, value in printer_names.items()}
        record_fields = {f"{prefix}:{key}": value for key, value in record_fields.items()}
        integers = {f"{prefix}:{key}": value for key, value in integers.items()}
        predicates = {f"{prefix}:{key}": value for key, value in predicates.items()}
        if random_predicate is not None:
            random_predicate = f"{prefix}:{random_predicate}"
    functions = {n["id"]: n for n in source_nodes if kind(n) == "FunctionDecl"}
    integers.update(integer_initializers([*local_declarations, *source_nodes]))
    predicates.update(constant_functions([*local_declarations, *functions.values()]))
    for item in declarations(ast):
        if kind(item) != "EnumDecl" or not item.get("loc", {}).get("includedFrom"):
            continue
        value = -1
        for member in inner(item):
            if kind(member) != "EnumConstantDecl":
                continue
            if inner(member):
                atom = inner(member)[0]
                while kind(atom) == "ImplicitCastExpr" and len(inner(atom)) == 1:
                    atom, = inner(atom)
                raw = atom.get("value")
                value = int(raw) if isinstance(raw, str) and re.fullmatch(r"-?\d+", raw) else None
            elif value is not None:
                value += 1
            if member.get("name") in ("SOCK_STREAM", "IPPROTO_TCP") and value is not None:
                integers[member["id"]] = value
    fills = {n["id"]: FILL_TYPES[n["name"]][1] for n in declarations(ast)
             if kind(n) == "FunctionDecl" and n.get("name") in FILL_TYPES
             and n["type"]["qualType"].removesuffix(" noexcept(true)") in {
                 FILL_TYPES[n["name"]][0],
                 FILL_TYPES[n["name"]][0].replace("size_t", "unsigned long"),
             }
             and n.get("loc", {}).get("includedFrom", {}).get("file") in
             trusted_include_origins
             and not any(kind(child) == "CompoundStmt" for child in inner(n))}
    libc_types = {"malloc": {"void *(size_t)", "void *(unsigned long)"},
                  "calloc": {"void *(size_t, size_t)", "void *(unsigned long, unsigned long)"},
                  "realloc": {"void *(void *, size_t)", "void *(void *, unsigned long)"},
                  "strdup": {"char *(const char *)"},
                  "getenv": {"char *(const char *)"},
                  "socket": {"int (int, int, int)"},
                  "bind": {"int (int, const struct sockaddr *, socklen_t)"},
                  "connect": {"int (int, const struct sockaddr *, socklen_t)"},
                  "listen": {"int (int, int)"},
                  "accept": {"int (int, struct sockaddr *, socklen_t *)"},
                  "recv": {"ssize_t (int, void *, size_t, int)"},
                  "close": {"int (int)"},
                  "inet_addr": {"in_addr_t (const char *)"},
                  "htons": {"uint16_t (uint16_t)", "unsigned short (unsigned short)"},
                  "strchr": {"char *(const char *, int)", "char *(char *, int)"},
                  "wcschr": {"int *(const int *, int)", "wchar_t *(const wchar_t *, wchar_t)"},
                  "fopen": {"FILE *(const char *, const char *)"},
                  "fclose": {"int (FILE *)"},
                  "fgets": {"char *(char *, int, FILE *)"},
                  "fgetws": {"wchar_t *(wchar_t *, int, __FILE *)",
                             "wchar_t *(wchar_t *, int, FILE *)",
                             "int *(int *, int, __FILE *)"},
                  "strncat": {"char *(char *__restrict, const char *__restrict, size_t)",
                              "char *(char *restrict, const char *restrict, unsigned long)",
                              "char *(char *, const char *, unsigned long)"},
                  "wcsdup": {"wchar_t *(const wchar_t *)"},
                  "free": {"void (void *)"},
                  "strlen": {"size_t (const char *)", "unsigned long (const char *)"},
                  "wcslen": {"size_t (const wchar_t *)", "unsigned long (const wchar_t *)", "unsigned long (const int *)"},
                  "wcscpy": {"wchar_t *(wchar_t *__restrict, const wchar_t *__restrict)",
                             "wchar_t *(wchar_t *, const wchar_t *)",
                             "wchar_t *(wchar_t *restrict, const wchar_t *restrict)"},
                  "strcpy": {"char *(char *__restrict, const char *__restrict)",
                             "char *(char *, const char *)"},
                  "exit": {"void (int) __attribute__((noreturn))"}}
    def trusted_libc_declaration(node):
        attributes = {kind(child) for child in inner(node)}
        if "BuiltinAttr" in attributes:
            return True
        name = node["name"]
        if node.get("mangledName") != name:
            return False
        origin = node["loc"]["includedFrom"].get("file")
        trusted_origin = origin in trusted_include_origins | {class_header}
        if name == "getenv":
            # libstdc++ can supply this declaration via its system cstdlib.
            if origin and Path(origin).name == "cstdlib":
                trusted_origin |= Path(origin).resolve().is_relative_to("/usr/include/c++")
            return trusted_origin and "NonNullAttr" in attributes
        if origin and name in ("fopen", "fclose", "fgets", "fgetws"):
            header = Path(origin)
            trusted_origin |= header.name in ("cstdio", "cwchar") and header.resolve().is_relative_to("/usr/include/c++")
        return trusted_origin and (name in ("wcslen", "wcscpy", "fopen", "fclose", "fgets", "fgetws", "socket", "bind",
                                           "connect", "listen", "accept", "recv", "close", "inet_addr", "htons", "strchr", "wcschr")
                                   or (name in ("strdup", "wcsdup") and "RestrictAttr" in attributes))

    libc = {n["name"]: n["id"] for n in declarations(ast)
            if kind(n) == "FunctionDecl" and n.get("name") in libc_types
            and (n["type"]["qualType"].removesuffix(" noexcept(true)") in libc_types[n["name"]]
                 or (n["name"] in ("fopen", "fgets", "fgetws", "accept") and
                     re.sub(r" ?(?:__)?restrict(?=[,)])", "", n["type"]["qualType"].removesuffix(" noexcept(true)"))
                     in libc_types[n["name"]]))
            and n.get("loc", {}).get("includedFrom")
            and trusted_libc_declaration(n)}
    for node in declarations(ast):
        if node.get("name") in libc and any(kind(c) == "CompoundStmt" for c in inner(node)):
            libc.pop(node["name"])
    stack_builtin = next((n["id"] for n in declarations(ast)
                          if kind(n) == "FunctionDecl" and n.get("name") == "__builtin_alloca"
                          and n.get("isImplicit") and any(kind(child) == "BuiltinAttr" for child in inner(n))),
                         None)
    if stack_builtin is not None:
        libc["__builtin_alloca"] = stack_builtin
    for allocator in declarations(ast):
        if (kind(allocator) != "FunctionDecl" or allocator.get("name") != "operator new"
                or allocator.get("type", {}).get("qualType") != "void *(std::size_t, void *) noexcept"):
            continue
        parameters = [node for node in inner(allocator) if kind(node) == "ParmVarDecl"]
        body = [node for node in inner(allocator) if kind(node) == "CompoundStmt"]
        if len(parameters) == 2 and len(body) == 1 and len(inner(body[0])) == 1:
            ret, = inner(body[0])
            if kind(ret) == "ReturnStmt" and len(inner(ret)) == 1:
                value = unwrap_temporary(inner(ret)[0], {"ImplicitCastExpr", "ParenExpr"})
                if kind(value) == "DeclRefExpr" and declaration_id(value) == parameters[1]["id"]:
                    libc["identity-placement-new"] = allocator["id"]
    stdin = next((n["id"] for n in declarations(ast)
                  if kind(n) == "VarDecl" and n.get("name") == n.get("mangledName") == "stdin"
                  and n["type"]["qualType"] == "FILE *" and n.get("storageClass") == "extern"
                  and n.get("loc", {}).get("includedFrom", {}).get("file") in
                  trusted_include_origins | {class_header}), None)
    if stdin is not None:
        libc["stdin"] = stdin
    owner_records = {n["name"]: n for n in source_nodes
                     if kind(n) == "CXXRecordDecl" and n.get("completeDefinition")
                     and n.get("name")
                     and not n.get("definitionData", {}).get("isPolymorphic")}
    record_fields_by_tag = {}
    c_union_fields = {}
    supported_pointer_types = POINTER_TYPES | set(record_fields.values())
    record_nodes = [*source_nodes]
    if c_mode:
        record_nodes.extend(node for node in inner(ast) if kind(node) == "RecordDecl"
                            and not node.get("name") and not node.get("loc", {}).get("includedFrom")
                            and node.get("loc", {}).get("file", str(source)) == str(source))
    for node in record_nodes:
        members = [member for member in inner(node) if kind(member) == "FieldDecl"]
        data = node.get("definitionData", {})
        if (kind(node) == "RecordDecl" and node.get("tagUsed") == "union"
                and node.get("completeDefinition") and len(members) == 2
                and members[0]["type"]["qualType"] == members[1]["type"]["qualType"]
                and members[0]["type"]["qualType"] in supported_pointer_types
                and not any(member.get("isBitfield") for member in members)):
            c_union_fields[node["id"]] = (
                frozenset(member["id"] for member in members), members[0]["type"]["qualType"],
            )
        if (kind(node) in ("RecordDecl", "CXXRecordDecl") and node.get("tagUsed") == "struct"
                and node.get("completeDefinition") and node.get("name") and not node.get("bases")
                and (kind(node) == "RecordDecl" or data.get("isTrivial"))
                and len(members) == 1
                and members[0]["type"]["qualType"] in supported_pointer_types):
            record_fields_by_tag[f"struct {node['name']}"] = (
                frozenset({members[0]["id"]}), members[0]["type"]["qualType"],
            )
    pointer_record_fields = {node["id"]: record_fields_by_tag[node["type"]["qualType"]]
                             for node in source_nodes if kind(node) == "TypedefDecl"
                             and node["type"]["qualType"] in record_fields_by_tag}
    for node in source_nodes:
        if kind(node) != "TypedefDecl" or not node["type"]["qualType"].startswith("union "):
            continue
        elaborated = inner(node)
        if len(elaborated) == 1:
            tag = elaborated[0].get("ownedTagDecl", {}).get("id")
            if tag in c_union_fields:
                pointer_record_fields[node["id"]] = c_union_fields[tag]
    globals_by_id = {n["id"]: n for n in source_nodes if kind(n) == "VarDecl"
                     and n["type"]["qualType"] in (POINTER_TYPES | set(record_fields.values()) | {"int"})}
    classes, methods = companion_classes(ast, source_nodes, namespace_name, class_header)
    return functions, printer_names, integers, predicates, record_fields, fills, {
        ident: name for name, ident in libc.items()
    }, owner_records, globals_by_id, pointer_record_fields, classes, methods, record_pointer_aliases, random_predicate


def lower_program(units, entry, *, track_allocation_family=False, track_pointer_offsets=False,
                  track_storage_origin=False, track_null=False):
    """Lower the selected entry and serialize its modeled paths."""
    (functions, printer_names, integers, predicates, record_fields, fills, libc,
     owner_records, globals_by_id, pointer_record_fields, companion_records, companion_methods, record_pointer_aliases) = (
        {key: value for mapping in mappings for key, value in mapping.items()}
        for mappings in zip(*(unit[:-1] for unit in units))
    )
    if len(units) > 1:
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
    global_pointers = {
        ident: (None, 0, False) for ident, node in globals_by_id.items()
        if node.get("storageClass") != "extern" and node["type"]["qualType"] != "int"
        and (not inner(node) or len(inner(node)) == 1 and is_null_pointer(inner(node)[0]))
    }
    global_aliases = {}
    for ident, node in globals_by_id.items():
        if node.get("storageClass") != "extern":
            continue
        matches = [key for key, definition in globals_by_id.items()
                   if (key in integers or key in global_pointers)
                   and definition.get("storageClass") not in ("extern", "static")
                   and definition.get("mangledName") == node.get("mangledName")
                   and definition["type"]["qualType"] == node["type"]["qualType"]]
        if len(matches) == 1:
            global_aliases[ident] = matches[0]
    pending = [()]
    paths = []
    while pending:
        choices = pending.pop()
        analysis = Lower(functions, printer_names, dict(integers), predicates, record_fields, fills, libc)
        analysis.track_null = track_null
        analysis.track_storage_origin = track_storage_origin or track_null
        analysis.track_pointer_offsets = track_pointer_offsets or analysis.track_storage_origin
        analysis.track_allocation_family = track_allocation_family or analysis.track_pointer_offsets
        analysis.owner_records = owner_records
        analysis.record_pointer_aliases = record_pointer_aliases
        analysis.global_pointers = dict(global_pointers)
        analysis.global_aliases = global_aliases
        analysis.pointer_record_fields = pointer_record_fields
        analysis.companion_classes = companion_records
        analysis.companion_methods = companion_methods
        analysis.random_predicates = {unit[-1] for unit in units if unit[-1] is not None}
        analysis.branch_choices = iter(choices)
        try:
            analysis.call(entry)
        except BranchChoiceNeeded:
            require(len(paths) + len(pending) + 2 <= MAX_PATHS, "runtime branch path limit exceeded")
            pending.extend((choices + (False,), choices + (True,)))
        except ExternalInputRemainder:
            paths.append((*analysis.ir, "unsupported external-input"))
        except (OwnerLifetimeFault, NullDereference):
            paths.append(tuple(analysis.ir))
        except PathTerminated:
            paths.append(tuple(analysis.ir) or ("noop",))
        else:
            paths.append(tuple(analysis.ir) or (("noop",) if track_null else ()))
    # A path with no lifetime operations cannot reach a UAF.
    distinct = dict.fromkeys(path for path in paths if path)
    require(distinct, "no modeled lifetime operations")
    return "\n---\n".join("\n".join(path) for path in distinct)


def trivial_scalar_record_fields(candidates):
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
