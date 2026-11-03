"""DWARF debug information for codegen (spec 8.3; decisions D-098).

Used by ``codegen.py`` when ``codegen.Options.debug`` is set (the ``-g``
flag).  Everything is built as llvmlite metadata nodes (``ir.DIValue``,
``ir.MDValue``), uniqued by ``DebugInfo.node`` / ``DebugInfo.tuple``:

* one ``DICompileUnit`` (``!llvm.dbg.cu``) for the program, whose file is
  the entry module's (the file of ``main``, else of the first function),
  without a ``.debug_names`` table (``nameTableKind: None``, D-099); the
  module flags "Dwarf Version" 5 and "Debug Info Version" 3;
* one ``DIFile`` per source file (absolute directory + base name);
* one ``DISubprogram`` per Charmi function (``!dbg`` on the definition),
  with its display name, link name, line, ``DISubroutineType`` and
  ``spFlags`` (definition; local to the unit for internal functions;
  optimized above -O0);
* a ``DILocation`` (line, column, the subprogram) for every instruction:
  codegen sets ``IRBuilder.debug_metadata`` from each CIR instruction's and
  terminator's span before generating it (an instruction without a span
  keeps the previous location; the entry block -- allocas, parameter
  stores -- gets the function's own line).  A span in another file than
  the function's is scoped by a ``DILexicalBlockFile``;
* a (distinct) ``DILocalVariable`` (``arg:`` for parameters) and an
  ``llvm.dbg.declare`` of its alloca for every parameter and named user
  local (not compiler temporaries, not the hidden holders lowering names
  after a source local);
* types: integers, ``bool`` and floats are ``DIBasicType``; references, raw
  pointers, ``fn`` values and niche options are pointer types named as in
  Charmi (``&mut T``, ``?*T``, ``fn(i32) i32``); structs, tuples and
  slices (``{ptr, len}``) are structure types with their members at their
  real offsets (``types.struct_layout_info`` order); arrays are array types
  with a subrange; a tagged enum is a structure ``{ tag, payload }`` whose
  tag is an enumeration of the variant names and whose payload is a union
  of the variants' payloads; ``void`` / ``never`` are empty structures.  A
  struct or enum reached again through a pointer or a ``fn`` type's
  signature while its own members are being built (``Node { next: *Node
  }``, ``N { f: fn(N) void }``) is a forward declaration there.  A size or
  member offset in bits beyond 64 bits (a type over 2^61 bytes) is left
  out (D-099).

The structure mirrors LLVM's ``DIBuilder`` (``DIBuilderCreate*`` in the
LLVM-C API the self-hosted compiler will use, spec 8.6).
"""

from __future__ import annotations

import os

from llvmlite import ir

from . import cir
from . import types as T
from .diagnostics import SourceFile, Span


class DebugInfo:
    def __init__(self, module: ir.Module, prog: cir.Program, optimized: bool):
        self.module = module
        self.optimized = optimized
        # Uniqued metadata nodes (``node`` / ``tuple``): llvmlite's own
        # uniquing in ``add_debug_info`` / ``add_metadata`` hashes and
        # compares nodes by their operands recursively, which is exponential
        # for a type DAG whose members share types (2^24 paths through a
        # 24-level struct with two fields of one type); these key a node by
        # its operands with child nodes compared by identity.
        self.nodes: dict[tuple, ir.DIValue] = {}
        self.tuples: dict[tuple, ir.MDValue] = {}
        self.files: dict[int, ir.DIValue] = {}  # id(SourceFile) -> DIFile
        self.types: dict[T.Type, ir.DIValue] = {}
        self.in_progress: set[int] = set()  # uids of structs/enums being built
        self.declare_fn: ir.Function | None = None
        self.empty_expr = self.node("DIExpression", {})
        # The DW_* tokens (bare words in the metadata text; ``node`` keys
        # them by their text).
        self.tok_lang = ir.DIToken("DW_LANG_C99")
        self.tok_full = ir.DIToken("FullDebug")
        self.tok_signed = ir.DIToken("DW_ATE_signed")
        self.tok_unsigned = ir.DIToken("DW_ATE_unsigned")
        self.tok_boolean = ir.DIToken("DW_ATE_boolean")
        self.tok_float = ir.DIToken("DW_ATE_float")
        self.tok_pointer = ir.DIToken("DW_TAG_pointer_type")
        self.tok_member = ir.DIToken("DW_TAG_member")
        self.tok_struct = ir.DIToken("DW_TAG_structure_type")
        self.tok_union = ir.DIToken("DW_TAG_union_type")
        self.tok_array = ir.DIToken("DW_TAG_array_type")
        self.tok_enumeration = ir.DIToken("DW_TAG_enumeration_type")
        self.tok_fwd = ir.DIToken("DIFlagFwdDecl")
        self.tok_prototyped = ir.DIToken("DIFlagPrototyped")
        self.cu_file = self.file_node(entry_file(prog))
        self.cu = self.node("DICompileUnit", {
            "language": self.tok_lang,
            "file": self.cu_file,
            "producer": "charmi0",
            "isOptimized": optimized,
            "runtimeVersion": 0,
            "emissionKind": self.tok_full,
            # No `.debug_names` accelerator table (as clang on Linux): LLVM
            # leaves the base types it makes for DW_OP_convert in optimized
            # location lists out of it, which `llvm-dwarfdump --verify`
            # reports (decisions D-099); debuggers index the DIEs themselves.
            "nameTableKind": ir.DIToken("None"),
        }, distinct=True)
        module.add_named_metadata("llvm.dbg.cu", self.cu)
        i32 = ir.IntType(32)
        module.add_named_metadata("llvm.module.flags", [ir.Constant(i32, 7), "Dwarf Version", ir.Constant(i32, 5)])
        module.add_named_metadata("llvm.module.flags",
                                  [ir.Constant(i32, 2), "Debug Info Version", ir.Constant(i32, 3)])

    # --- metadata nodes ---------------------------------------------------------

    def node(self, kind: str, ops: dict[str, object], distinct: bool = False) -> ir.DIValue:
        """The (uniqued, unless ``distinct``) node ``!kind(ops)``."""
        names = sorted(ops.keys())
        key_parts: list[object] = [kind, distinct]
        operands: list[tuple[str, object]] = []
        for name in names:
            v = ops[name]
            operands.append((name, v))
            key_parts.append(name)
            key_parts.append(operand_key(v))
        key = tuple(key_parts)
        if not distinct:
            found = self.nodes.get(key)
            if found is not None:
                return found
        n = ir.DIValue(self.module, distinct, kind, tuple(operands), name=str(len(self.module.metadata)))
        if not distinct:
            self.nodes[key] = n
        return n

    def tuple(self, items: list[object]) -> ir.MDValue:
        """The (uniqued) metadata tuple ``!{items}`` (None is ``null``)."""
        key_parts: list[object] = []
        values: list[ir.Value] = []
        for v in items:
            key_parts.append(operand_key(v))
            if v is None:
                values.append(ir.MetaDataType()(None))
            else:
                assert isinstance(v, ir.Value)
                values.append(v)
        key = tuple(key_parts)
        found = self.tuples.get(key)
        if found is not None:
            return found
        md = ir.MDValue(self.module, values, name=str(len(self.module.metadata)))
        self.tuples[key] = md
        return md

    # --- files and locations -------------------------------------------------

    def file_node(self, src: SourceFile | None) -> ir.DIValue:
        if src is None:
            key = 0
            path = "<unknown>"
        else:
            key = id(src)
            path = src.path
        node = self.files.get(key)
        if node is not None:
            return node
        full = os.path.abspath(path) if src is not None else path
        directory = os.path.dirname(full)
        if src is not None and src.value_path != src.path and not src.value_path.startswith("<std>"):
            # A dependency's file is named by its place in its package
            # (`util/math.charmi`), like `-fdebug-prefix-map`: the package
            # cache's path stays out of the debug information (phase 7a,
            # decisions D-424).
            directory = "<dep>/" + os.path.dirname(src.value_path)
        node = self.node("DIFile", {
            "filename": os.path.basename(full),
            "directory": directory,
        })
        self.files[key] = node
        return node

    def location(self, sub: "Subprogram", span: Span | None) -> ir.DIValue:
        """The ``DILocation`` of ``span`` in ``sub`` (its own line for None)."""
        if span is None:
            return sub.entry_loc
        scope = sub.node
        if sub.file is not None and span.file is not sub.file:
            scope = self.node("DILexicalBlockFile", {
                "scope": sub.node,
                "file": self.file_node(span.file),
                "discriminator": 0,
            })
        line, col = span.file.line_col(span.start)
        return self.node("DILocation", {"line": line, "column": col, "scope": scope})

    # --- functions -------------------------------------------------------------

    def subprogram(self, fn: cir.Function, llfn: ir.Function, internal: bool) -> "Subprogram":
        src: SourceFile | None = None
        line = 0
        col = 0
        if fn.span is not None:
            src = fn.span.file
            line, col = src.line_col(fn.span.start)
        file = self.file_node(src) if src is not None else self.cu_file
        sig: list[object] = []
        if isinstance(fn.ret, (T.VoidType, T.NeverType)):
            sig.append(None)
        else:
            sig.append(self.type_node(fn.ret))
        for lid in fn.params:
            sig.append(self.type_node(fn.locals[lid].ty))
        flags = "DISPFlagDefinition"
        if internal:
            flags = flags + " | DISPFlagLocalToUnit"
        if self.optimized:
            flags = flags + " | DISPFlagOptimized"
        name = fn.name
        if fn.debug_name != "":
            name = fn.debug_name  # an instance: `max(i32)` (phase 4b, D-147)
        node = self.node("DISubprogram", {
            "name": name,
            "linkageName": llfn.name,  # `charmi:main` for `main` (D-132)
            "scope": file,
            "file": file,
            "line": line,
            "type": self.node("DISubroutineType", {"types": self.tuple(sig)}),
            "scopeLine": line,
            "flags": self.tok_prototyped,
            "spFlags": ir.DIToken(flags),
            "unit": self.cu,
        }, distinct=True)
        llfn.set_metadata("dbg", node)
        entry_loc = self.node("DILocation", {"line": line, "column": col, "scope": node})
        return Subprogram(node, src, file, entry_loc)

    def startup_subprogram(self, llfn: ir.Function, entry: cir.Function, internal: bool) -> "Subprogram":
        """An artificial ``DISubprogram`` for a function of the program's
        start-up (``codegen.StartupGen``, decisions D-132), at the line of
        the Charmi `main`; every instruction of it gets its entry location."""
        src: SourceFile | None = None
        line = 0
        col = 0
        if entry.span is not None:
            src = entry.span.file
            line, col = src.line_col(entry.span.start)
        file = self.file_node(src) if src is not None else self.cu_file
        flags = "DISPFlagDefinition"
        if internal:
            flags = flags + " | DISPFlagLocalToUnit"
        if self.optimized:
            flags = flags + " | DISPFlagOptimized"
        node = self.node("DISubprogram", {
            "name": llfn.name,
            "linkageName": llfn.name,
            "scope": file,
            "file": file,
            "line": line,
            "type": self.node("DISubroutineType", {"types": self.tuple([None])}),
            "scopeLine": line,
            "flags": ir.DIToken("DIFlagPrototyped | DIFlagArtificial"),
            "spFlags": ir.DIToken(flags),
            "unit": self.cu,
        }, distinct=True)
        llfn.set_metadata("dbg", node)
        entry_loc = self.node("DILocation", {"line": line, "column": col, "scope": node})
        return Subprogram(node, src, file, entry_loc)

    def declare_fn_value(self) -> ir.Function:
        if self.declare_fn is None:
            md = ir.MetaDataType()
            fnty = ir.FunctionType(ir.VoidType(), [md, md, md])
            self.declare_fn = ir.Function(self.module, fnty, name="llvm.dbg.declare")
        return self.declare_fn

    def declare_locals(self, builder: ir.IRBuilder, fn: cir.Function, sub: "Subprogram",
                       allocas: list[ir.Value]) -> None:
        """``llvm.dbg.declare`` for every parameter and named user local
        (at the builder's position: the entry block, after the allocas)."""
        arg = 0
        seen: set[tuple[str, int]] = set()
        for lid in fn.params:
            arg += 1
            self.declare_local(builder, fn.locals[lid], sub, allocas[lid], arg)
        for loc in fn.locals:
            if loc.kind != "user" or loc.name is None or loc.note is not None:
                continue
            if loc.name.startswith("$"):
                continue  # a desugaring local (hir.is_internal_local)
            key = (loc.name, -1 if loc.span is None else loc.span.start)
            if key in seen:
                continue  # a holder named after the local it holds (D-049)
            seen.add(key)
            self.declare_local(builder, loc, sub, allocas[loc.id], 0)

    def declare_local(self, builder: ir.IRBuilder, loc: cir.Local, sub: "Subprogram",
                      alloca: ir.Value, arg: int) -> None:
        if isinstance(loc.ty, T.NeverType) or loc.name is None:
            return
        line = 0
        file = sub.file_node
        if loc.span is not None:
            line = loc.span.file.line_col(loc.span.start)[0]
            file = self.file_node(loc.span.file)
        ops: dict[str, object] = {
            "name": loc.name,
            "scope": sub.node,
            "file": file,
            "line": line,
            "type": self.type_node(loc.ty),
        }
        if arg > 0:
            ops["arg"] = arg
        # Distinct: shadowing `let`s on one line (`let x = 1 let x = x +% 1`)
        # have equal operands but are different variables (D-098, D-099).
        var = self.node("DILocalVariable", ops, distinct=True)
        saved = builder.debug_metadata
        builder.debug_metadata = self.location(sub, loc.span)
        builder.call(self.declare_fn_value(), [alloca, var, self.empty_expr])
        builder.debug_metadata = saved

    # --- types -------------------------------------------------------------------

    def type_node(self, ty: T.Type) -> ir.DIValue:
        node = self.types.get(ty)
        if node is not None:
            return node
        node = self.make_type(ty)
        self.types[ty] = node
        return node

    def basic(self, name: str, bits: int, encoding: ir.DIToken) -> ir.DIValue:
        return self.node("DIBasicType", {"name": name, "size": bits, "encoding": encoding})

    def pointer(self, name: str, base: ir.DIValue | None) -> ir.DIValue:
        return self.node("DIDerivedType", {
            "tag": self.tok_pointer,
            "name": name,
            "baseType": base,
            "size": T.POINTER_BITS,
        })

    def member(self, name: str, ty: T.Type, offset_bytes: int) -> ir.DIValue:
        ops: dict[str, object] = {
            "tag": self.tok_member,
            "name": name,
            "baseType": self.type_node(ty),
            "offset": offset_bytes * 8,
        }
        set_size(ops, T.size_of(ty))
        return self.node("DIDerivedType", ops)

    def composite(self, tag: ir.DIToken, name: str, ty: T.Type, members: list[ir.DIValue]) -> ir.DIValue:
        ops: dict[str, object] = {
            "tag": tag,
            "name": name,
            "align": T.align_of(ty) * 8,
            "elements": self.tuple(members),
        }
        set_size(ops, T.size_of(ty))
        return self.node("DICompositeType", ops)

    def record(self, name: str, ty: T.Type, names: list[str], types: list[T.Type], order: list[int]) -> ir.DIValue:
        """A structure type whose fields ``order`` (memory order) are laid
        out one after another at their alignment (``types._record_layout``).
        A member whose offset in bits does not fit DWARF's 64 bits (in a
        type of more than 2^61 bytes, D-066 allows up to isize.MAX) is left
        out (decisions D-099)."""
        members: list[ir.DIValue] = []
        offset = 0
        for i in order:
            lay = T.layout_of(types[i])
            offset = round_up(offset, lay.align)
            if offset * 8 <= MAX_BITS:
                members.append(self.member(names[i], types[i], offset))
            offset += lay.size
        return self.composite(self.tok_struct, name, ty, members)

    def forward(self, name: str) -> ir.DIValue:
        return self.node("DICompositeType", {
            "tag": self.tok_struct,
            "name": name,
            "flags": self.tok_fwd,
        })

    def make_type(self, ty: T.Type) -> ir.DIValue:
        if isinstance(ty, T.RangeType):
            ty = ty.base  # described as its integer type (D-120)
        if isinstance(ty, T.IntType):
            return self.basic(ty.name, ty.bits, self.tok_signed if ty.signed else self.tok_unsigned)
        if isinstance(ty, T.BoolType):
            return self.basic("bool", 8, self.tok_boolean)
        if isinstance(ty, T.FloatType):
            return self.basic(ty.name, ty.bits, self.tok_float)
        if isinstance(ty, (T.VoidType, T.NeverType)):
            return self.composite(self.tok_struct, str(ty), T.VOID, [])
        if isinstance(ty, (T.RefType, T.RawPtrType)):
            return self.pointer(str(ty), self.pointee_node(ty.pointee))
        if isinstance(ty, T.FnType):
            sig: list[object] = []
            if isinstance(ty.ret, (T.VoidType, T.NeverType)):
                sig.append(None)
            else:
                # A function value is a pointer: its signature may name a
                # struct or enum whose members are being built (`N = struct
                # { f: fn(N) void }`), a forward declaration there.
                sig.append(self.pointee_node(ty.ret))
            for p in ty.params:
                sig.append(self.pointee_node(p))
            sub = self.node("DISubroutineType", {"types": self.tuple(sig)})
            return self.pointer(str(ty), sub)
        if isinstance(ty, T.SliceType):
            names = ["ptr", "len"]
            types: list[T.Type] = [T.RawPtrType(ty.elem, ty.mut), T.USIZE]
            return self.record(str(ty), ty, names, types, [0, 1])
        if isinstance(ty, T.DynType):
            # A view (phase 4h, decisions D-202): the erased reference and
            # its function table, both `*void` pointers.
            vnames = ["data", "vtable"]
            vtypes: list[T.Type] = [T.RawPtrType(T.VOID, ty.mut), T.RawPtrType(T.VOID, False)]
            return self.record(str(ty), ty, vnames, vtypes, [0, 1])
        if isinstance(ty, T.LinearDynType) and ty.alloc is not None:
            # The erased box's words and the table (phase 5c, D-237).
            lnames = ["data", "alloc", "vtable"]
            ltypes: list[T.Type] = [T.RawPtrType(T.VOID, True), ty.alloc, T.RawPtrType(T.VOID, False)]
            return self.record(str(ty), ty, lnames, ltypes, [0, 1, 2])
        if isinstance(ty, T.VectorType):
            # `Vector(N, T)` (phase 5.3): an array type flagged as a vector,
            # as clang describes `__attribute__((vector_size))` types.  A
            # mask's lanes are bit-packed in memory, which a DWARF vector of
            # `bool` cannot describe (LLVM asserts that the lanes fill the
            # size), so a mask is an unsigned integer of its bytes, lane 0 in
            # bit 0 (decisions D-329).
            if isinstance(ty.elem, T.BoolType):
                return self.basic(str(ty), T.size_of(ty) * 8, self.tok_unsigned)
            vrange = self.node("DISubrange", {"count": ty.lanes})
            vec: dict[str, object] = {
                "tag": self.tok_array,
                "baseType": self.type_node(ty.elem),
                "align": T.align_of(ty) * 8,
                "flags": ir.DIToken("DIFlagVector"),
                "elements": self.tuple([vrange]),
            }
            set_size(vec, T.size_of(ty))
            return self.node("DICompositeType", vec)
        if isinstance(ty, T.ArrayType):
            sub_range = self.node("DISubrange", {"count": ty.length})
            arr: dict[str, object] = {
                "tag": self.tok_array,
                "baseType": self.type_node(ty.elem),
                "align": T.align_of(ty) * 8,
                "elements": self.tuple([sub_range]),
            }
            set_size(arr, T.size_of(ty))
            return self.node("DICompositeType", arr)
        if isinstance(ty, T.TupleType):
            names2: list[str] = []
            types2: list[T.Type] = []
            order: list[int] = []
            k = 0
            for e in ty.elems:
                names2.append(str(k))
                types2.append(e)
                order.append(k)
                k += 1
            return self.record(str(ty), ty, names2, types2, order)
        if isinstance(ty, T.StructType) and (ty.is_union or ty.packed):
            # Phase 6a (D-331, D-332): members at their C offsets, a union's
            # all at 0.
            self.in_progress.add(ty.uid)
            members: list[ir.DIValue] = []
            k = 0
            while k < len(ty.fields):
                off = T.field_offset(ty, k)
                if off >= 0 and off * 8 <= MAX_BITS:
                    members.append(self.member(ty.fields[k].name, ty.fields[k].ty, off))
                k += 1
            tag = self.tok_union if ty.is_union else self.tok_struct
            node = self.composite(tag, ty.name, ty, members)
            self.in_progress.discard(ty.uid)
            return node
        if isinstance(ty, T.StructType):
            self.in_progress.add(ty.uid)
            names3: list[str] = []
            types3: list[T.Type] = []
            for f in ty.fields:
                names3.append(f.name)
                types3.append(f.ty)
            node = self.record(ty.name, ty, names3, types3, T.struct_field_order(ty))
            self.in_progress.discard(ty.uid)
            return node
        if isinstance(ty, T.EnumType):
            if ty.niche:
                payload = T.variant_payload(ty, T.SOME_VARIANT)
                if isinstance(payload, T.FnType):
                    return self.type_node(payload)  # `?extern "c" fn`: the pointer (phase 6a, D-333)
                assert isinstance(payload, T.RefType)
                return self.pointer(str(ty), self.pointee_node(payload.pointee))
            self.in_progress.add(ty.uid)
            node = self.enum_node(ty)
            self.in_progress.discard(ty.uid)
            return node
        raise TypeError(f"no debug type for {ty}")

    def pointee_node(self, ty: T.Type) -> ir.DIValue:
        """The type a pointer points to: a forward declaration for a struct
        or enum whose members are being built (a recursive type)."""
        if isinstance(ty, (T.StructType, T.EnumType)) and ty.uid in self.in_progress:
            return self.forward(ty.name)
        return self.type_node(ty)

    def enum_node(self, ty: T.EnumType) -> ir.DIValue:
        """``{ tag: <enumeration of the variants>, payload: <union> }``."""
        lay = T.enum_layout(ty)
        assert lay is not None
        tag_ty = lay.tag
        enumerators: list[ir.DIValue] = []
        k = 0
        for v in ty.variants:
            enumerators.append(self.node("DIEnumerator", {
                "name": v.name,
                "value": k,
                "isUnsigned": not tag_ty.signed,
            }))
            k += 1
        tag_node = self.node("DICompositeType", {
            "tag": self.tok_enumeration,
            "name": ty.name + ".tag",
            "baseType": self.type_node(tag_ty),
            "size": tag_ty.bits,
            "elements": self.tuple(enumerators),
        })
        members: list[ir.DIValue] = []
        members.append(self.node("DIDerivedType", {
            "tag": self.tok_member,
            "name": "tag",
            "baseType": tag_node,
            "size": tag_ty.bits,
            "offset": 0,
        }))
        if lay.units > 0:
            cases: list[ir.DIValue] = []
            for v in ty.variants:
                if v.payload is None or T.size_of(v.payload) == 0:
                    continue
                cases.append(self.member(v.name, v.payload, 0))
            area = lay.units * lay.unit_bits // 8  # payload area in bytes
            uops: dict[str, object] = {
                "tag": self.tok_union,
                "name": ty.name + ".payload",
                "align": lay.unit_bits,
                "elements": self.tuple(cases),
            }
            set_size(uops, area)
            mops: dict[str, object] = {
                "tag": self.tok_member,
                "name": "payload",
                "baseType": self.node("DICompositeType", uops),
                "offset": lay.payload_offset * 8,
            }
            set_size(mops, area)
            members.append(self.node("DIDerivedType", mops))
        return self.composite(self.tok_struct, ty.name, ty, members)


class Subprogram:
    """A function's ``DISubprogram`` and what its locations need: its
    ``SourceFile`` (spans in other files get a ``DILexicalBlockFile``), the
    ``DIFile`` and the location of the function itself."""

    def __init__(self, node: ir.DIValue, file: SourceFile | None, file_node: ir.DIValue, entry_loc: ir.DIValue):
        self.node = node
        self.file = file
        self.file_node = file_node
        self.entry_loc = entry_loc


def operand_key(v: object) -> object:
    """A hashable key for a metadata operand: a node by identity (its
    module-unique name), a token by its text, anything else as is."""
    if isinstance(v, (ir.DIValue, ir.MDValue)):
        return ("!", v.name)
    if isinstance(v, ir.DIToken):
        return ("tok", v.value)
    if isinstance(v, bool):
        return ("bool", v)
    return v


def entry_file(prog: cir.Program) -> SourceFile | None:
    """The entry module's source file: that of `main`, else of the first
    function with a span."""
    for fn in prog.functions:
        if fn.symbol == "main" and fn.span is not None:
            return fn.span.file
    for fn in prog.functions:
        if fn.span is not None:
            return fn.span.file
    return None


# DWARF sizes and offsets are in bits, as unsigned 64-bit numbers.
MAX_BITS = (1 << 64) - 1


def set_size(ops: dict[str, object], size_bytes: int) -> None:
    """Set the ``size`` (in bits) of a type or member node, unless it does
    not fit in 64 bits (a type of more than 2^61 bytes): it is then left
    out, which DWARF readers treat as unknown (decisions D-099)."""
    if size_bytes * 8 <= MAX_BITS:
        ops["size"] = size_bytes * 8


def round_up(n: int, align: int) -> int:
    if align <= 1:
        return n
    return (n + align - 1) // align * align
