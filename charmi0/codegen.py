"""Codegen: CIR -> LLVM IR text (llvmlite) -> native object (spec 8.3).

Two entry points (docs/internals.md "Codegen"):

* ``generate(prog, opts) -> str`` builds an LLVM module from a
  ``cir.Program`` with llvmlite's IR builder and returns its text;
* ``emit_object(ir_text, opts) -> bytes`` parses and verifies that text,
  optionally writes it to ``opts.emit_llvm_path``, runs the optimization
  pipeline for ``opts.opt_level`` and emits an object file for the target.

Lowering rules (checkpoint 1):

* every CIR local is an ``alloca`` in a dedicated entry block (which jumps to
  ``bb0``); SROA promotes them to SSA values at every optimization level;
* places are GEP chains: ``ProjField(i)`` is a struct GEP through the D-010
  field reordering, ``ProjDeref`` loads the pointer stored in the place;
  ``Copy``/``Move`` are loads, ``Assign`` is a store;
* integers are ``iN``, ``bool`` is ``i1``, ``void``/``never`` are ``{}`` in
  memory and have no value in signatures, references and raw pointers are
  opaque ``ptr``, structs are identified types ``struct.<Name>.<N>``;
* arithmetic is plain (no ``nsw``/``nuw``/``exact``); shift amounts are
  masked to the bit width (decisions D-029);
* all functions are ``nounwind``; never-returning ones are ``noreturn``;
  ``mustprogress`` is never emitted;
* only ``Function.reachable_blocks`` are emitted.

``CodegenError`` reports LLVM-level failures (invalid module, unknown target,
emission failure); the driver turns it into ``D002``.  Any other exception is
a compiler bug (``I001``).
"""

from __future__ import annotations

import llvmlite.binding as llvm
from llvmlite import ir

from . import cir
from . import types as T


class CodegenError(Exception):
    """An LLVM-level failure: invalid IR, unknown target, emission error."""


class CodegenInternalError(Exception):
    """The CIR handed to codegen breaks a codegen precondition (a compiler bug)."""


class Options:
    """``opt_level``: 0, 2 or "s" (1 and 3 are accepted too).
    ``target_triple``: None for the host.  ``emit_llvm_path``: where
    ``emit_object`` writes the verified, unoptimized module (None: nowhere)."""

    def __init__(self, opt_level: object = 0, target_triple: str | None = None,
                 emit_llvm_path: str | None = None):
        self.opt_level = opt_level
        self.target_triple = target_triple
        self.emit_llvm_path = emit_llvm_path


# ---------------------------------------------------------------------------
# LLVM initialization and target machines


_llvm_state = {"native": False, "all": False}


def init_llvm(all_targets: bool) -> None:
    if not _llvm_state["native"]:
        llvm.initialize_native_target()
        llvm.initialize_native_asmprinter()
        _llvm_state["native"] = True
    if all_targets and not _llvm_state["all"]:
        llvm.initialize_all_targets()
        llvm.initialize_all_asmprinters()
        _llvm_state["all"] = True


def host_triple() -> str:
    init_llvm(False)
    return llvm.get_default_triple()


def target_triple(opts: Options) -> str:
    if opts.target_triple:
        return opts.target_triple
    return host_triple()


def speed_level(opt_level: object) -> int:
    if opt_level == "s" or opt_level == "S":
        return 2
    if opt_level == 0 or opt_level == "0":
        return 0
    if opt_level == 1 or opt_level == "1":
        return 1
    if opt_level == 2 or opt_level == "2":
        return 2
    if opt_level == 3 or opt_level == "3":
        return 3
    raise CodegenError(f"invalid optimization level {opt_level!r}")


def is_size_opt(opt_level: object) -> bool:
    return opt_level == "s" or opt_level == "S"


def create_target_machine(opts: Options) -> "llvm.TargetMachine":
    triple = target_triple(opts)
    init_llvm(triple != host_triple())
    try:
        target = llvm.Target.from_triple(triple)
    except RuntimeError as exc:
        raise CodegenError(f"unknown target triple `{triple}`: {exc}")
    # Generic CPU (no host-specific features): binaries run on any machine of
    # the target architecture and output does not depend on the build host.
    tm = target.create_target_machine(
        cpu="", features="", opt=speed_level(opts.opt_level), reloc="pic", codemodel="default"
    )
    # `usize`/`isize` are 64 bits (types.POINTER_BITS); a target with other
    # pointers would silently get a wrong `usize` and C ABI (decisions D-052).
    bits = pointer_bits(str(tm.target_data))
    if bits != T.POINTER_BITS:
        raise CodegenError(f"target `{triple}` has {bits}-bit pointers; charmi0 supports only "
                           f"targets with {T.POINTER_BITS}-bit pointers (`usize` is {T.POINTER_BITS} bits)")
    return tm


def pointer_bits(data_layout: str) -> int:
    """Pointer size of address space 0 in an LLVM data layout string
    (``p:32:32`` / ``p0:64:64``; LLVM's default is 64)."""
    for part in data_layout.split("-"):
        spec = ""
        if part.startswith("p:"):
            spec = part[2:]
        elif part.startswith("p0:"):
            spec = part[3:]
        if spec != "":
            size = spec.split(":")[0]
            if size.isdigit():
                return int(size)
    return 64


# ---------------------------------------------------------------------------
# Types, alignment and struct layout (decisions D-010)


def is_novalue(ty: T.Type) -> bool:
    """Types that have no value in LLVM signatures (spec: void, never)."""
    return isinstance(ty, (T.VoidType, T.NeverType))


def int_bits(ty: T.Type) -> int:
    if isinstance(ty, T.IntType):
        return ty.bits
    if isinstance(ty, T.BoolType):
        return 1
    raise CodegenInternalError(f"not an integer type: {ty}")


def is_signed(ty: T.Type) -> bool:
    return isinstance(ty, T.IntType) and ty.signed


def type_align(ty: T.Type) -> int:
    """ABI alignment in bytes on the 64-bit targets charmi0 supports."""
    if isinstance(ty, T.IntType):
        if ty.bits <= 8:
            return 1
        if ty.bits <= 16:
            return 2
        if ty.bits <= 32:
            return 4
        if ty.bits <= 64:
            return 8
        return 16
    if isinstance(ty, T.BoolType):
        return 1
    if isinstance(ty, T.FloatType):
        return ty.bits // 8
    if isinstance(ty, (T.RefType, T.RawPtrType, T.SliceType, T.FnType)):
        return T.POINTER_BITS // 8
    if isinstance(ty, (T.VoidType, T.NeverType)):
        return 1
    if isinstance(ty, T.StructType):
        best = 1
        for f in ty.fields:
            a = type_align(f.ty)
            if a > best:
                best = a
        return best
    if isinstance(ty, T.TupleType):
        best = 1
        for e in ty.elems:
            a = type_align(e)
            if a > best:
                best = a
        return best
    if isinstance(ty, T.ArrayType):
        return type_align(ty.elem)
    raise CodegenInternalError(f"type has no runtime layout: {ty}")


def field_order(st: T.StructType) -> list[int]:
    """Declaration indices in memory order: descending alignment, stable for
    equal alignment; declaration order for ``repr_c`` structs (D-010)."""
    n = len(st.fields)
    order: list[int] = []
    if st.repr_c:
        for i in range(n):
            order.append(i)
        return order
    aligns: list[int] = []
    for f in st.fields:
        aligns.append(type_align(f.ty))
    distinct: list[int] = []
    for a in aligns:
        if a not in distinct:
            distinct.append(a)
    distinct.sort(reverse=True)
    for a in distinct:
        for i in range(n):
            if aligns[i] == a:
                order.append(i)
    return order


class StructLayout:
    """``llvm_type``: the identified struct type.  ``llvm_index[i]``: the LLVM
    element index of declaration field ``i``."""

    def __init__(self, llvm_type: ir.IdentifiedStructType, llvm_index: list[int]):
        self.llvm_type = llvm_type
        self.llvm_index = llvm_index


def struct_type_name(st: T.StructType, index: int) -> str:
    """``index`` numbers the program's structs in ``Program.structs`` order
    (source order), so the module text depends only on the program, not on
    what else the process compiled before (``uid`` is process-wide)."""
    return f"struct.{st.name}.{index}"


def normalize_int(value: int, bits: int) -> int:
    """Two's-complement wrap of ``value`` into the signed range of ``bits``
    (LLVM's integer literal syntax); i1 stays 0/1."""
    mod = 1 << bits
    v = value % mod
    if bits > 1 and v >= (mod >> 1):
        v = v - mod
    return v


# ---------------------------------------------------------------------------
# Module generation


I32 = ir.IntType(32)


class ModuleGen:
    def __init__(self, prog: cir.Program, opts: Options, triple: str, data_layout: str):
        self.prog = prog
        self.opts = opts
        self.context = ir.Context()
        self.module = ir.Module(name="charmi", context=self.context)
        self.module.triple = triple
        self.module.data_layout = data_layout
        self.layouts: dict[int, StructLayout] = {}  # StructType.uid -> layout
        # StructType.uid -> 1-based position in prog.structs (type names)
        self.struct_index: dict[int, int] = {}
        for st in prog.structs:
            if st.uid not in self.struct_index:
                self.struct_index[st.uid] = len(self.struct_index) + 1
        self.functions: dict[cir.Function, ir.Function] = {}
        self.externs: dict[cir.ExternFn, ir.Function] = {}
        self.externs_by_name: dict[str, ir.Function] = {}
        self.strings: dict[bytes, ir.GlobalVariable] = {}
        self.ptr_type = ir.PointerType()
        self.empty_type = ir.LiteralStructType([])

    # --- types ------------------------------------------------------------

    def mem_type(self, ty: T.Type) -> ir.Type:
        """LLVM type of a value of ``ty`` in memory (allocas, fields, SSA values)."""
        if isinstance(ty, T.IntType):
            return ir.IntType(ty.bits)
        if isinstance(ty, T.BoolType):
            return ir.IntType(1)
        if isinstance(ty, (T.VoidType, T.NeverType)):
            return self.empty_type
        if isinstance(ty, (T.RefType, T.RawPtrType, T.FnType)):
            return self.ptr_type
        if isinstance(ty, T.StructType):
            return self.struct_layout(ty).llvm_type
        if isinstance(ty, T.FloatType):
            if ty.bits == 32:
                return ir.FloatType()
            return ir.DoubleType()
        if isinstance(ty, T.TupleType):
            elems: list[ir.Type] = []
            for e in ty.elems:
                elems.append(self.mem_type(e))
            return ir.LiteralStructType(elems)
        if isinstance(ty, T.ArrayType):
            return ir.ArrayType(self.mem_type(ty.elem), ty.length)
        if isinstance(ty, T.SliceType):
            return ir.LiteralStructType([self.ptr_type, ir.IntType(T.POINTER_BITS)])
        raise CodegenInternalError(f"type has no runtime representation: {ty}")

    def struct_layout(self, st: T.StructType) -> StructLayout:
        layout = self.layouts.get(st.uid)
        if layout is not None:
            return layout
        index = self.struct_index.get(st.uid)
        if index is None:  # not listed in prog.structs (hand-built CIR)
            index = len(self.struct_index) + 1
            self.struct_index[st.uid] = index
        llty = self.context.get_identified_type(struct_type_name(st, index))
        order = field_order(st)
        llvm_index: list[int] = []
        for _ in st.fields:
            llvm_index.append(0)
        for pos in range(len(order)):
            llvm_index[order[pos]] = pos
        layout = StructLayout(llty, llvm_index)
        # Register before building the body so self-referential types (through
        # pointers) terminate.
        self.layouts[st.uid] = layout
        body: list[ir.Type] = []
        for decl_index in order:
            body.append(self.mem_type(st.fields[decl_index].ty))
        llty.set_body(*body)
        return layout

    def field_index(self, ty: T.Type, index: int) -> int:
        if isinstance(ty, T.StructType):
            return self.struct_layout(ty).llvm_index[index]
        if isinstance(ty, T.TupleType):
            return index
        raise CodegenInternalError(f"field projection on {ty}")

    def ret_type(self, ret: T.Type, is_main: bool) -> ir.Type:
        if is_novalue(ret):
            if is_main:
                return I32  # `pub fn main() void` exits with status 0 (D-016)
            return ir.VoidType()
        return self.mem_type(ret)

    # --- declarations -----------------------------------------------------

    def declare_extern(self, ext: cir.ExternFn) -> ir.Function:
        existing = self.externs.get(ext)
        if existing is not None:
            return existing
        params: list[ir.Type] = []
        for p in ext.params:
            if not is_novalue(p):
                params.append(self.mem_type(p))
        fnty = ir.FunctionType(self.ret_type(ext.ret, False), params, var_arg=ext.variadic)
        same = self.externs_by_name.get(ext.name)
        if same is not None:
            if same.function_type != fnty:
                raise CodegenError(f"conflicting declarations of extern function `{ext.name}`")
            self.externs[ext] = same
            return same
        llfn = ir.Function(self.module, fnty, name=ext.name)
        llfn.attributes.add("nounwind")
        if isinstance(ext.ret, T.NeverType):
            llfn.attributes.add("noreturn")
        self.add_c_abi_attrs(llfn, ext.params, ext.ret)
        self.externs[ext] = llfn
        self.externs_by_name[ext.name] = llfn
        return llfn

    def add_c_abi_attrs(self, llfn: ir.Function, params: list[T.Type], ret: T.Type) -> None:
        """C ABI extension attributes for integers narrower than 32 bits and
        bool, as clang emits them (decisions D-030)."""
        k = 0
        for p in params:
            if is_novalue(p):
                continue
            attr = ext_attr(p)
            if attr:
                llfn.args[k].add_attribute(attr)
            k += 1
        attr = ext_attr(ret)
        if attr:
            llfn.return_value.add_attribute(attr)

    def declare_function(self, fn: cir.Function) -> ir.Function:
        is_main = fn.symbol == "main"
        params: list[ir.Type] = []
        param_types: list[T.Type] = []
        for lid in fn.params:
            ty = fn.locals[lid].ty
            param_types.append(ty)
            if not is_novalue(ty):
                params.append(self.mem_type(ty))
        fnty = ir.FunctionType(self.ret_type(fn.ret, is_main), params)
        llfn = ir.Function(self.module, fnty, name=fn.symbol)
        if not (is_main or fn.is_export):
            llfn.linkage = "internal"
        else:
            self.add_c_abi_attrs(llfn, param_types, fn.ret)
        llfn.attributes.add("nounwind")
        if isinstance(fn.ret, T.NeverType):
            llfn.attributes.add("noreturn")
        if is_size_opt(self.opts.opt_level):
            llfn.attributes.add("optsize")
        k = 0
        for lid in fn.params:
            loc = fn.locals[lid]
            if is_novalue(loc.ty):
                continue
            llfn.args[k].name = "arg." + local_name(loc)
            k += 1
        self.functions[fn] = llfn
        return llfn

    def string_global(self, data: bytes) -> ir.GlobalVariable:
        gv = self.strings.get(data)
        if gv is not None:
            return gv
        raw = bytearray(data)
        raw.append(0)
        arr = ir.ArrayType(ir.IntType(8), len(raw))
        name = ".str" if not self.strings else f".str.{len(self.strings)}"
        gv = ir.GlobalVariable(self.module, arr, name=name)
        gv.linkage = "private"
        gv.unnamed_addr = True
        gv.global_constant = True
        gv.align = 1
        gv.initializer = ir.Constant(arr, raw)
        self.strings[data] = gv
        return gv

    def callee(self, func: "cir.Function | cir.ExternFn") -> ir.Function:
        if isinstance(func, cir.ExternFn):
            return self.declare_extern(func)
        llfn = self.functions.get(func)
        if llfn is None:
            raise CodegenInternalError(
                f"call to function `{func.name}` that is not part of the program"
            )
        return llfn

    # --- driver -----------------------------------------------------------

    def run(self) -> str:
        for st in self.prog.structs:
            self.struct_layout(st)
        for ext in self.prog.externs:
            self.declare_extern(ext)
        for fn in self.prog.functions:
            self.declare_function(fn)
        for fn in self.prog.functions:
            FunctionGen(self, fn, self.functions[fn]).run()
        return str(self.module)


def ext_attr(ty: T.Type) -> str:
    if isinstance(ty, T.BoolType):
        return "zeroext"
    if isinstance(ty, T.IntType) and ty.bits < 32:
        if ty.signed:
            return "signext"
        return "zeroext"
    return ""


def local_name(loc: cir.Local) -> str:
    if loc.name and loc.kind != "temp":
        return f"{loc.name}.{loc.id}"
    return f"_{loc.id}"


# ---------------------------------------------------------------------------
# Function bodies


class FunctionGen:
    def __init__(self, mgen: ModuleGen, fn: cir.Function, llfn: ir.Function):
        self.m = mgen
        self.fn = fn
        self.llfn = llfn
        self.is_main = fn.symbol == "main"
        self.allocas: list[ir.Value] = []
        self.blocks: dict[int, ir.Block] = {}
        self.builder = ir.IRBuilder()

    def run(self) -> None:
        fn = self.fn
        entry = self.llfn.append_basic_block("entry")
        reachable = fn.reachable_blocks
        for b in reachable:
            self.blocks[b.id] = self.llfn.append_basic_block(f"bb{b.id}")
        builder = self.builder
        builder.position_at_end(entry)
        for loc in fn.locals:
            self.allocas.append(builder.alloca(self.m.mem_type(loc.ty), name=local_name(loc)))
        k = 0
        for lid in fn.params:
            loc = fn.locals[lid]
            if is_novalue(loc.ty):
                continue
            builder.store(self.llfn.args[k], self.allocas[lid])
            k += 1
        builder.branch(self.blocks[fn.entry.id])
        for b in reachable:
            builder.position_at_end(self.blocks[b.id])
            for inst in b.insts:
                self.inst(inst)
            self.term(b)

    # --- places and operands ---------------------------------------------

    def place_address(self, place: cir.Place) -> ir.Value:
        """Pointer to ``place``, following projections."""
        ptr = self.allocas[place.local]
        ty = self.fn.locals[place.local].ty
        for p in place.proj:
            if isinstance(p, cir.ProjDeref):
                if not isinstance(ty, (T.RefType, T.RawPtrType)):
                    raise CodegenInternalError(f"deref of non-pointer type {ty}")
                ptr = self.builder.load(ptr, typ=self.m.ptr_type)
                ty = ty.pointee
            elif isinstance(p, cir.ProjField):
                llty = self.m.mem_type(ty)
                idx = self.m.field_index(ty, p.index)
                indices = [ir.Constant(I32, 0), ir.Constant(I32, idx)]
                # llvmlite types allocas as typed pointers (printed `T*`, which
                # LLVM reads as `ptr`) and derives a GEP's result type from
                # them; pointers loaded through ProjDeref are opaque and need
                # the explicit element type.
                if ptr.type.is_opaque:
                    ptr = self.builder.gep(ptr, indices, inbounds=False, source_etype=llty)
                else:
                    ptr = self.builder.gep(ptr, indices, inbounds=False)
                if isinstance(ty, T.StructType):
                    ty = ty.fields[p.index].ty
                else:
                    ty = ty.elems[p.index]
            else:
                raise CodegenInternalError(f"unknown projection {p!r}")
        return ptr

    def load_place(self, place: cir.Place) -> ir.Value:
        ty = self.fn.place_type(place)
        return self.builder.load(self.place_address(place), typ=self.m.mem_type(ty))

    def operand(self, op: cir.Operand) -> ir.Value:
        if isinstance(op, cir.Copy):
            return self.load_place(op.place)
        if isinstance(op, cir.Move):
            return self.load_place(op.place)
        if isinstance(op, cir.Const):
            return self.const(op)
        raise CodegenInternalError(f"unknown operand {op!r}")

    def const(self, c: cir.Const) -> ir.Value:
        ty = c.ty
        v = c.value
        if isinstance(v, bytes):
            return self.m.string_global(v)
        if isinstance(ty, T.BoolType):
            if v:
                return ir.Constant(ir.IntType(1), 1)
            return ir.Constant(ir.IntType(1), 0)
        if isinstance(ty, T.IntType):
            if not isinstance(v, int):
                raise CodegenInternalError(f"integer constant with value {v!r}")
            return ir.Constant(ir.IntType(ty.bits), normalize_int(v, ty.bits))
        if isinstance(ty, (T.VoidType, T.NeverType)):
            return ir.Constant(self.m.empty_type, None)
        if isinstance(ty, T.RawPtrType) and (v is None or v == 0):
            return ir.Constant(self.m.ptr_type, None)
        raise CodegenInternalError(f"unsupported constant {v!r}: {ty}")

    # --- rvalues ----------------------------------------------------------

    def rvalue(self, rv: cir.Rvalue) -> ir.Value:
        if isinstance(rv, cir.Use):
            return self.operand(rv.operand)
        if isinstance(rv, cir.Ref):
            return self.place_address(rv.place)
        if isinstance(rv, cir.BinOp):
            return self.binop(rv)
        if isinstance(rv, cir.UnOp):
            return self.unop(rv)
        if isinstance(rv, cir.Cast):
            return self.cast(rv)
        if isinstance(rv, cir.MakeStruct):
            return self.make_struct(rv)
        raise CodegenInternalError(f"unknown rvalue {rv!r}")

    def binop(self, rv: cir.BinOp) -> ir.Value:
        b = self.builder
        lhs = self.operand(rv.lhs)
        rhs = self.operand(rv.rhs)
        op = rv.op
        ty = rv.ty
        if op == "add" or op == "add_wrap":
            return b.add(lhs, rhs)
        if op == "sub" or op == "sub_wrap":
            return b.sub(lhs, rhs)
        if op == "mul" or op == "mul_wrap":
            return b.mul(lhs, rhs)
        if op == "div":
            if is_signed(ty):
                return b.sdiv(lhs, rhs)
            return b.udiv(lhs, rhs)
        if op == "rem":
            if is_signed(ty):
                return b.srem(lhs, rhs)
            return b.urem(lhs, rhs)
        if op == "shl" or op == "shr":
            bits = int_bits(ty)
            amount = b.and_(rhs, ir.Constant(lhs.type, bits - 1))
            if op == "shl":
                return b.shl(lhs, amount)
            if is_signed(ty):
                return b.ashr(lhs, amount)
            return b.lshr(lhs, amount)
        if op == "and":
            return b.and_(lhs, rhs)
        if op == "or":
            return b.or_(lhs, rhs)
        if op == "xor":
            return b.xor(lhs, rhs)
        if op == "eq":
            return b.icmp_unsigned("==", lhs, rhs)
        if op == "ne":
            return b.icmp_unsigned("!=", lhs, rhs)
        if op == "lt" or op == "le" or op == "gt" or op == "ge":
            pred = "<"
            if op == "le":
                pred = "<="
            elif op == "gt":
                pred = ">"
            elif op == "ge":
                pred = ">="
            if is_signed(ty):
                return b.icmp_signed(pred, lhs, rhs)
            return b.icmp_unsigned(pred, lhs, rhs)
        raise CodegenInternalError(f"unknown binary operator `{op}`")

    def unop(self, rv: cir.UnOp) -> ir.Value:
        b = self.builder
        v = self.operand(rv.operand)
        if rv.op == "not":
            return b.xor(v, ir.Constant(v.type, 1))
        if rv.op == "bitnot":
            bits = int_bits(rv.ty)
            return b.xor(v, ir.Constant(v.type, normalize_int(-1, bits)))
        if rv.op == "neg":
            return b.sub(ir.Constant(v.type, 0), v)
        raise CodegenInternalError(f"unknown unary operator `{rv.op}`")

    def cast(self, rv: cir.Cast) -> ir.Value:
        b = self.builder
        v = self.operand(rv.operand)
        src = rv.from_ty
        dst = rv.to_ty
        src_int = isinstance(src, (T.IntType, T.BoolType))
        src_ptr = isinstance(src, (T.RefType, T.RawPtrType))
        dst_ptr = isinstance(dst, (T.RefType, T.RawPtrType))
        if src_int and isinstance(dst, T.IntType):
            sb = int_bits(src)
            db = dst.bits
            target = ir.IntType(db)
            if db > sb:
                if is_signed(src):
                    return b.sext(v, target)
                return b.zext(v, target)
            if db < sb:
                return b.trunc(v, target)
            return v
        if src_ptr and dst_ptr:
            return v
        if src_ptr and isinstance(dst, T.IntType):
            return b.ptrtoint(v, ir.IntType(dst.bits))
        if src_int and dst_ptr:
            return b.inttoptr(v, self.m.ptr_type)
        if src_int and isinstance(dst, T.FloatType):
            if is_signed(src):
                return b.sitofp(v, self.m.mem_type(dst))
            return b.uitofp(v, self.m.mem_type(dst))
        if isinstance(src, T.FloatType) and isinstance(dst, T.FloatType):
            if dst.bits > src.bits:
                return b.fpext(v, self.m.mem_type(dst))
            if dst.bits < src.bits:
                return b.fptrunc(v, self.m.mem_type(dst))
            return v
        raise CodegenInternalError(f"unsupported cast {src} -> {dst}")

    def make_struct(self, rv: cir.MakeStruct) -> ir.Value:
        layout = self.m.struct_layout(rv.struct)
        if len(rv.fields) != len(rv.struct.fields):
            raise CodegenInternalError(f"make_struct {rv.struct.name}: wrong field count")
        value: ir.Value = ir.Constant(layout.llvm_type, None)
        for i in range(len(rv.fields)):
            value = self.builder.insert_value(value, self.operand(rv.fields[i]), layout.llvm_index[i])
        return value

    # --- instructions -----------------------------------------------------

    def inst(self, inst: cir.Inst) -> None:
        if isinstance(inst, cir.Assign):
            value = self.rvalue(inst.value)
            self.builder.store(value, self.place_address(inst.dest))
            return
        if isinstance(inst, cir.Call):
            self.call(inst)
            return
        if isinstance(inst, (cir.StorageLive, cir.StorageDead, cir.Discard, cir.Destructure)):
            # Scope and consumption markers for the checkers; no code.
            return
        raise CodegenInternalError(f"unknown instruction {inst!r}")

    def call(self, inst: cir.Call) -> None:
        func = inst.func
        llfn = self.m.callee(func)
        if isinstance(func, cir.ExternFn):
            param_types = func.params
            variadic = func.variadic
            ret = func.ret
        else:
            param_types = []
            for lid in func.params:
                param_types.append(func.locals[lid].ty)
            variadic = False
            ret = func.ret
        if len(inst.args) < len(param_types) or (len(inst.args) > len(param_types) and not variadic):
            raise CodegenInternalError(f"call to `{llfn.name}` with {len(inst.args)} arguments")
        args: list[ir.Value] = []
        for i in range(len(inst.args)):
            op = inst.args[i]
            if i < len(param_types):
                if is_novalue(param_types[i]):
                    continue
                args.append(self.operand(op))
            else:
                args.append(self.variadic_arg(op))
        result = self.builder.call(llfn, args)
        if inst.dest is not None and not is_novalue(ret):
            self.builder.store(result, self.place_address(inst.dest))

    def variadic_arg(self, op: cir.Operand) -> ir.Value:
        """C default argument promotions (decisions D-009)."""
        ty = self.fn.operand_type(op)
        if is_novalue(ty):
            raise CodegenInternalError("void value passed as a variadic argument")
        v = self.operand(op)
        if isinstance(ty, T.BoolType):
            return self.builder.zext(v, I32)
        if isinstance(ty, T.IntType) and ty.bits < 32:
            if ty.signed:
                return self.builder.sext(v, I32)
            return self.builder.zext(v, I32)
        if isinstance(ty, T.FloatType) and ty.bits == 32:
            return self.builder.fpext(v, ir.DoubleType())
        return v

    # --- terminators ------------------------------------------------------

    def term(self, block: cir.BasicBlock) -> None:
        t = block.term
        b = self.builder
        if isinstance(t, cir.Goto):
            b.branch(self.blocks[t.target.id])
            return
        if isinstance(t, cir.Branch):
            b.cbranch(self.operand(t.cond), self.blocks[t.then.id], self.blocks[t.else_.id])
            return
        if isinstance(t, cir.Return):
            self.ret(t)
            return
        if isinstance(t, cir.Unreachable):
            # `unreachable` is undefined behaviour if executed, so it is only
            # emitted where the CIR contract guarantees it: after a call to a
            # never-returning function in the same block.
            if not block_calls_never(block):
                raise CodegenInternalError(
                    f"bb{block.id} of `{self.fn.name}` ends in `unreachable` without a never-returning call"
                )
            b.unreachable()
            return
        if t is None:
            raise CodegenInternalError(f"bb{block.id} of `{self.fn.name}` has no terminator")
        raise CodegenInternalError(f"unknown terminator {t!r}")

    def ret(self, t: cir.Return) -> None:
        b = self.builder
        ret = self.fn.ret
        if isinstance(ret, T.NeverType):
            raise CodegenInternalError(f"`return` in never-returning function `{self.fn.name}`")
        if isinstance(ret, T.VoidType):
            if self.is_main:
                b.ret(ir.Constant(I32, 0))
            else:
                b.ret_void()
            return
        if t.value is None:
            raise CodegenInternalError(f"`return` without a value in `{self.fn.name}`")
        b.ret(self.operand(t.value))


def block_calls_never(block: cir.BasicBlock) -> bool:
    for inst in block.insts:
        if isinstance(inst, cir.Call) and isinstance(inst.func.ret, T.NeverType):
            return True
    return False


# ---------------------------------------------------------------------------
# Public API


def generate(prog: cir.Program, opts: Options) -> str:
    """LLVM IR text for ``prog`` (unoptimized; allocas for every local)."""
    tm = create_target_machine(opts)
    gen = ModuleGen(prog, opts, tm.triple, str(tm.target_data))
    return gen.run()


def parse_and_verify(ir_text: str) -> "llvm.ModuleRef":
    init_llvm(False)
    try:
        mod = llvm.parse_assembly(ir_text)
    except RuntimeError as exc:
        raise CodegenError(f"LLVM rejected the generated IR: {exc}")
    try:
        mod.verify()
    except RuntimeError as exc:
        raise CodegenError(f"LLVM IR verification failed: {exc}")
    return mod


def optimize(mod: "llvm.ModuleRef", tm: "llvm.TargetMachine", opt_level: object) -> None:
    """-O0: SROA only (it performs mem2reg promotion of the locals' allocas);
    -O1/-O2/-O3: LLVM's default per-module pipeline at that speed level;
    -Os: the -O2 pipeline on ``optsize`` functions with a smaller inlining
    threshold and no loop unrolling/vectorization (decisions D-029)."""
    level = speed_level(opt_level)
    pto = llvm.create_pipeline_tuning_options(speed_level=level)
    if is_size_opt(opt_level):
        pto.inlining_threshold = 75
        pto.loop_unrolling = False
        pto.loop_vectorization = False
        pto.slp_vectorization = False
    pb = llvm.create_pass_builder(tm, pto)
    if level == 0:
        mpm = llvm.create_new_module_pass_manager()
        mpm.add_sroa_pass()
    else:
        mpm = pb.getModulePassManager()
    mpm.run(mod, pb)


def emit_object(ir_text: str, opts: Options) -> bytes:
    """Verify ``ir_text``, write it to ``opts.emit_llvm_path`` if set,
    optimize, and return an object file for the target triple."""
    tm = create_target_machine(opts)
    mod = parse_and_verify(ir_text)
    mod.triple = tm.triple
    mod.data_layout = str(tm.target_data)
    if opts.emit_llvm_path:
        try:
            with open(opts.emit_llvm_path, "w", encoding="utf-8") as f:
                f.write(str(mod))
        except OSError as exc:
            raise CodegenError(f"cannot write `{opts.emit_llvm_path}`: {exc}")
    optimize(mod, tm, opts.opt_level)
    try:
        mod.verify()
    except RuntimeError as exc:
        raise CodegenError(f"LLVM IR verification failed after optimization: {exc}")
    try:
        return tm.emit_object(mod)
    except RuntimeError as exc:
        raise CodegenError(f"LLVM object emission failed: {exc}")
