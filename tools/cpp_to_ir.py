"""Lower supported Clang C/C++ AST operations to lifetime IR."""

import json
import re
import subprocess


POINTER_TYPES = {"int *", "long *", "int64_t *", "char *", "wchar_t *"}
FILL_TYPES = {"memset": ("void *(void *, int, size_t)", "char *"),
              "wmemset": ("wchar_t *(wchar_t *, wchar_t, size_t)", "wchar_t *")}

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

    def pointer_value(self, expr, pointers):
        if is_null_pointer(expr):
            return None, 0, False
        expr = strip_implicit(unwrap_temporary(expr, {"ExprWithCleanups"}))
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
        require(kind(call) == "CallExpr" and len(inner(call)) == 2,
                "expected a pointer-returning call with one argument")
        callee, arg = inner(call)
        target = declaration_id(callee)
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
        if self.track_allocation_family and family is not None:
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

    def guarded_libc_allocation(self, stmt, following, pointers):
        if kind(stmt) != "BinaryOperator" or stmt.get("opcode") != "=":
            return False
        lhs, cast = binary(stmt, "=")
        if kind(cast) != "CStyleCastExpr" or cast.get("castKind") != "BitCast":
            return False
        require(len(inner(cast)) == 1, "expected one cast operand")
        call, = inner(cast)
        args = inner(call)
        if kind(call) != "CallExpr" or len(args) < 2:
            return False
        family = self.libc.get(declaration_id(args[0]))
        if family != "malloc" and not (
            self.track_allocation_family and family in ("calloc", "realloc")
        ):
            return False
        target = declaration_id(lhs)
        ptr_type = lhs["type"]["qualType"]
        require(target in pointers and ptr_type == cast["type"]["qualType"]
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
            if kind(count) == "BinaryOperator" and count.get("opcode") == "*":
                count, size = binary(count, "*")
        if size is None:
            require(ptr_type == "char *", "expected allocation size with sizeof")
        else:
            require(kind(size) == "UnaryExprOrTypeTraitExpr" and size.get("name") == "sizeof"
                    and size.get("argType", {}).get("qualType") == ptr_type.removesuffix(" *"),
                    "expected allocation size to match the pointer element type")
        require(kind(following) == "IfStmt" and len(inner(following)) == 2,
                "malloc must be followed by a terminating null check")
        condition, failure = inner(following)
        checked, null = binary(condition, "==")
        require(declaration_id(checked) == target and is_null_pointer(null)
                and kind(failure) == "CompoundStmt" and len(inner(failure)) == 1,
                "expected an immediate malloc null check")
        self.require_allocation_failure_exit(inner(failure)[0])
        self.malloc_objects.add(self.allocate(pointers, target, self.constant(count), True, "malloc"))
        return True

    def require_allocation_failure_exit(self, exit_call):
        exit_args = inner(exit_call)
        require(kind(exit_call) == "CallExpr" and len(exit_args) == 2
                and self.libc.get(declaration_id(exit_args[0])) == "exit"
                and kind(exit_args[1]) == "UnaryOperator" and exit_args[1].get("opcode") == "-"
                and len(inner(exit_args[1])) == 1 and literal(inner(exit_args[1])[0]) == 1,
                "expected malloc failure to terminate with exit(-1)")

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
                elif self.guarded_libc_allocation(stmt, children[i + 1] if i + 1 < len(children) else {},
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
            for owner in reversed(tuple(self.companion_objects)):
                if owner not in existing_companions and not self.companion_objects[owner][1]:
                    self.destroy_companion(owner, False)
        elif node_kind == "DeclStmt":
            require(children, "empty declaration statement")
            for decl in children:
                require(kind(decl) == "VarDecl" and len(inner(decl)) <= 1 and not decl.get("storageClass"),
                        "unsupported local declaration")
                decl_type = decl["type"]["qualType"]
                initializer = inner(decl)[0] if inner(decl) else None
                if decl_type in POINTER_TYPES or decl_type in self.record_fields.values():
                    if initializer is None:
                        pointers[decl["id"]] = (None, None, False)
                    elif is_null_pointer(initializer):
                        pointers[decl["id"]] = (None, 0, False)
                    else:
                        expr = strip_implicit(unwrap_temporary(initializer, {"ExprWithCleanups"}))
                        if kind(expr) == "UnaryOperator" and expr.get("opcode") == "*" and len(inner(expr)) == 1:
                            address_id = declaration_id(inner(expr)[0])
                            if address_id in self.local_slot_addresses:
                                slot_type, slot = self.local_slot_addresses[address_id]
                                binding = pointers.get(slot)
                            else:
                                slot_type, binding = self.pointer_addresses.get(address_id, (None, None))
                            require(slot_type == decl_type, "pointer slot has an incompatible type")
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
                        require(decl_type == "size_t", "unsupported initialized local integer")
                        self.integers[decl["id"]] = literal(initializer)
        elif node_kind == "BinaryOperator":
            lhs, rhs = binary(node, "=")
            if kind(lhs) == "DeclRefExpr":
                target = declaration_id(lhs)
                target = self.global_aliases.get(target, target)
                if target in self.integers:
                    require(lhs["type"]["qualType"] in ("int", "size_t"), "assignment to immutable integer")
                    call = inner(rhs)
                    if (kind(rhs) == "CallExpr" and len(call) == 2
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
                elif kind(rhs) == "CallExpr":
                    pointers[target] = self.call_pointer_helper(rhs, pointers, lhs["type"]["qualType"])
                elif kind(rhs) == "ImplicitCastExpr" and rhs.get("castKind") == "LValueToRValue":
                    pointers[target] = self.pointer_value(rhs, pointers)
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
                    self.allocate(pointers, target, extent, array, "new-array" if array else "new")
            else:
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
                    require(0 <= value <= 127, "unsupported character store")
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
            cond = strip_implicit(children[0])
            if kind(cond) == "BinaryOperator":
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
                    expr = strip_implicit(arg)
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
            elif callee in self.fills:
                self.fill(children[1:], pointers, self.fills[callee])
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


def read_ast(clang, source, include_dir, *, c_mode=False):
    language_flags = ["-x", "c", "-std=c17"] if c_mode else [
        "--driver-mode=g++", "-x", "c++", "-std=c++17",
    ]
    result = subprocess.run(
        [clang, *language_flags, "-I", str(include_dir), "-fsyntax-only",
         "-Xclang", "-ast-dump=json", str(source)], check=True, stdout=subprocess.PIPE,
    )
    return json.loads(result.stdout)


def declarations(ast):
    for node in inner(ast):
        if kind(node) == "LinkageSpecDecl":
            yield from inner(node)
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
                  "wcsdup": {"wchar_t *(const wchar_t *)"},
                  "free": {"void (void *)"},
                  "strlen": {"size_t (const char *)", "unsigned long (const char *)"},
                  "strcpy": {"char *(char *__restrict, const char *__restrict)",
                             "char *(char *, const char *)"},
                  "exit": {"void (int) __attribute__((noreturn))"}}
    libc = {n["name"]: n["id"] for n in declarations(ast)
            if kind(n) == "FunctionDecl" and n.get("name") in libc_types
            and n["type"]["qualType"].removesuffix(" noexcept(true)") in libc_types[n["name"]]
            and n.get("loc", {}).get("includedFrom")
            and (any(kind(c) == "BuiltinAttr" for c in inner(n))
                 or (n["name"] in ("strdup", "wcsdup") and n.get("mangledName") == n["name"]
                     and n["loc"]["includedFrom"].get("file") in trusted_include_origins | {class_header}
                     and any(kind(c) == "RestrictAttr" for c in inner(n))))}
    for node in declarations(ast):
        if node.get("name") in libc and any(kind(c) == "CompoundStmt" for c in inner(node)):
            libc.pop(node["name"])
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


def lower_program(units, entry, *, track_allocation_family=False):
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
        analysis.track_allocation_family = track_allocation_family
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
        except OwnerLifetimeFault:
            paths.append(tuple(analysis.ir))
        else:
            paths.append(tuple(analysis.ir))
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
