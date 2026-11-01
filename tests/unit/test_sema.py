"""Unit tests for resolve + sema (AST -> typed HIR), checkpoint-1 scope.

Programs are written as Charmi source and parsed with ``parser.parse``.
Expected diagnostics are written as trailing ``// <- CODE`` markers on the
offending line (several codes may follow one arrow); ``expect`` compares the
set of (code, line) pairs reported by resolve + sema with the markers.
"""

from __future__ import annotations

import os
import textwrap
import unittest

from charmi0 import hir, parser, resolve, sema
from charmi0 import types as T
from charmi0.diagnostics import Diagnostics, SourceFile


def run_front(text: str):
    """Parse + resolve + sema.  Returns (module, scope, program, diags)."""
    src = SourceFile("test.charmi", textwrap.dedent(text))
    diags = Diagnostics()
    module = parser.parse(src, diags)
    if diags.has_errors:
        raise AssertionError("test program does not parse:\n" + diags.render("short"))
    scope = resolve.resolve(module, diags)
    prog = sema.check(module, scope, diags)
    return module, scope, prog, diags


def markers(text: str) -> set[tuple[str, int]]:
    out: set[tuple[str, int]] = set()
    lines = textwrap.dedent(text).split("\n")
    for i, line in enumerate(lines):
        pos = line.find("// <-")
        if pos < 0:
            continue
        for code in line[pos + 5:].split():
            out.add((code, i + 1))
    return out


# ---------------------------------------------------------------------------
# HIR invariant validator (hir.py docstring)


class HirValidator:
    def __init__(self) -> None:
        self.problems: list[str] = []
        self.fn: hir.HFunction | None = None
        self.local_ids: set[int] = set()

    def bad(self, msg: str) -> None:
        self.problems.append(f"{self.fn.name if self.fn else '?'}: {msg}")

    def check_type(self, ty, what: str) -> None:
        if ty is None:
            self.bad(f"{what} has ty None")
            return
        if isinstance(ty, sema.ErrorType):
            self.bad(f"{what} has the error type")
        if isinstance(ty, (T.ComptimeIntType, T.ComptimeFloatType, T.TypeType)):
            self.bad(f"{what} has comptime-only type {ty}")

    def program(self, prog: hir.HProgram) -> list[str]:
        for f in prog.functions:
            self.function(f)
        for e in prog.externs:
            for p in e.params:
                self.check_type(p, f"extern {e.name} param")
            self.check_type(e.ret, f"extern {e.name} ret")
        return self.problems

    def function(self, f: hir.HFunction) -> None:
        self.fn = f
        ids = [loc.id for loc in f.locals]
        if len(set(ids)) != len(ids):
            self.bad(f"duplicate local ids {ids}")
        if -1 in ids:
            self.bad("local without id")
        self.local_ids = set(ids)
        for i, p in enumerate(f.params):
            if p not in f.locals:
                self.bad(f"param {p.name} not in locals")
            if not p.is_param:
                self.bad(f"param {p.name} not marked is_param")
        for loc in f.locals:
            self.check_type(loc.ty, f"local {loc.name}")
        self.check_type(f.ret, "return type")
        if f.body is not None:
            self.expr(f.body)

    def local(self, loc: hir.HLocal) -> None:
        assert self.fn is not None
        if not any(loc is l2 for l2 in self.fn.locals):
            self.bad(f"local {loc.name}#{loc.id} not in HFunction.locals")

    def expr(self, h) -> None:
        if not isinstance(h, hir.HExpr):
            self.bad(f"not an HExpr: {h!r}")
            return
        name = type(h).__name__
        self.check_type(h.ty, name)
        if h.span is None:
            self.bad(f"{name} has span None")
        if isinstance(h, hir.HIntLit):
            if isinstance(h.ty, T.IntType) and not h.ty.contains(h.value):
                self.bad(f"literal {h.value} out of range for {h.ty}")
            elif not isinstance(h.ty, T.IntType):
                self.bad(f"HIntLit of type {h.ty}")
        elif isinstance(h, hir.HFloatLit):
            if not isinstance(h.ty, T.FloatType):
                self.bad(f"HFloatLit of type {h.ty}")
        elif isinstance(h, hir.HNullLit):
            if not isinstance(h.ty, T.RawPtrType) or not h.ty.nullable:
                self.bad(f"null of type {h.ty}")
        elif isinstance(h, hir.HStrLit):
            want = T.RefType(T.ArrayType(T.U8, len(h.value)), False)
            if h.ty != want:
                self.bad(f"string literal of type {h.ty}")
        elif isinstance(h, hir.HLocalRef):
            self.local(h.local)
        elif isinstance(h, hir.HField):
            self.expr(h.base)
            st = h.base.ty
            if isinstance(st, T.StructType):
                if st.fields[h.index].ty != h.ty or st.fields[h.index].name != h.name:
                    self.bad("HField index/type mismatch")
            elif isinstance(st, T.TupleType):
                if st.elems[h.index] != h.ty or h.name != str(h.index):
                    self.bad("HField tuple index/type mismatch")
            elif isinstance(st, T.SliceType):
                want = T.RawPtrType(st.elem, st.mut) if h.index == 0 else T.USIZE  # `[]mut T`: `*mut T` (5b)
                if h.ty != want or h.name != ("ptr" if h.index == 0 else "len"):
                    self.bad("HField slice half mismatch")
            else:
                self.bad(f"HField base is not a struct, tuple or slice: {st}")
        elif isinstance(h, hir.HIndex):
            # Phase 3b (D-119): an array or slice element with a `usize`
            # index; a constant index into an array is in range unless sema
            # reported P005 (`reported`).
            self.expr(h.base)
            self.expr(h.index)
            bt = h.base.ty
            if not isinstance(bt, (T.ArrayType, T.SliceType)) or bt.elem != h.ty:
                self.bad(f"HIndex of {h.base.ty} typed {h.ty}")
            elif h.index.ty != T.USIZE:
                self.bad(f"HIndex index of type {h.index.ty}")
            elif (isinstance(bt, T.ArrayType) and isinstance(h.index, hir.HIntLit)
                    and not h.reported and not (0 <= h.index.value < bt.length)):
                self.bad("HIndex constant index out of range")
        elif isinstance(h, hir.HTupleLit):
            for el in h.elems:
                self.expr(el)
            if not isinstance(h.ty, T.TupleType) or len(h.ty.elems) != len(h.elems):
                self.bad(f"tuple literal of type {h.ty}")
            else:
                for i, el in enumerate(h.elems):
                    if el.ty != h.ty.elems[i] and not isinstance(el.ty, T.NeverType):
                        self.bad(f"tuple element {i} type {el.ty} vs {h.ty.elems[i]}")
        elif isinstance(h, hir.HArrayLit):
            for el in h.elems:
                self.expr(el)
            if not isinstance(h.ty, T.ArrayType) or h.ty.length != len(h.elems):
                self.bad(f"array literal of type {h.ty}")
            else:
                for el in h.elems:
                    if el.ty != h.ty.elem and not isinstance(el.ty, T.NeverType):
                        self.bad(f"array element type {el.ty} vs {h.ty.elem}")
        elif isinstance(h, hir.HArrayRepeat):
            self.expr(h.base)
            bt = h.base.ty
            if (not isinstance(bt, T.ArrayType) or not isinstance(h.ty, T.ArrayType)
                    or h.ty.length != bt.length * h.count or h.ty.elem != bt.elem
                    or not T.is_copyable(bt.elem)):
                self.bad(f"array repetition {bt} ** {h.count} typed {h.ty}")
        elif isinstance(h, hir.HSubslice):
            self.expr(h.base)
            bt = h.base.ty
            ok = isinstance(h.ty, T.SliceType) and (
                (isinstance(bt, T.RefType) and isinstance(bt.pointee, T.ArrayType) and bt.pointee.elem == h.ty.elem)
                or (isinstance(bt, T.SliceType) and bt.elem == h.ty.elem))
            for b in (h.lo, h.hi):
                if b is not None:
                    self.expr(b)
                    if b.ty != T.USIZE:
                        ok = False
            if not ok:
                self.bad(f"sub-slice {h.ty} of {bt}")
        elif isinstance(h, hir.HMakeSlice):
            self.expr(h.ptr)
            pt = h.ptr.ty
            if (not isinstance(h.ty, T.SliceType) or not isinstance(pt, T.RefType)
                    or not isinstance(pt.pointee, T.ArrayType) or pt.pointee.elem != h.ty.elem
                    or h.start < 0 or h.length < 0 or h.start + h.length > pt.pointee.length):
                self.bad(f"slice {h.ty} of {pt} [{h.start}, +{h.length})")
        elif isinstance(h, hir.HRawAddr):
            self.expr(h.place)
            if (not hir.is_place(h.place) or not isinstance(h.place.ty, T.ArrayType)
                    or not isinstance(h.ty, T.RawPtrType) or h.ty.pointee != h.place.ty.elem):
                self.bad(f"raw address {h.ty} of {h.place.ty}")
        elif isinstance(h, hir.HBitCast):
            self.expr(h.expr)
            if (not T.is_plain_data(h.ty) or not T.is_plain_data(h.expr.ty)
                    or T.size_of(h.ty) != T.size_of(h.expr.ty)):
                self.bad(f"bit cast {h.expr.ty} -> {h.ty}")
        elif isinstance(h, hir.HDeref):
            self.expr(h.base)
            if not isinstance(h.base.ty, (T.RefType, T.RawPtrType)):
                self.bad(f"HDeref of non-pointer {h.base.ty}")
        elif isinstance(h, hir.HAddrOf):
            self.expr(h.place)
            if not isinstance(h.ty, T.RefType) or h.ty.pointee != h.place.ty or h.ty.mut != h.mut:
                self.bad(f"HAddrOf type {h.ty} vs place {h.place.ty}")
        elif isinstance(h, hir.HCall):
            for a in h.args:
                self.expr(a)
            params = h.func.params
            ptys = [p.ty for p in params] if isinstance(h.func, hir.HFunction) else list(params)
            for i, a in enumerate(h.args):
                if i < len(ptys) and a.ty != ptys[i] and not isinstance(a.ty, T.NeverType):
                    self.bad(f"call arg {i} type {a.ty} != param {ptys[i]}")
        elif isinstance(h, hir.HFnRef):
            # Phase 2e (D-090): the type is the function's signature.
            if not isinstance(h.func, hir.HFunction) or not isinstance(h.ty, T.FnType):
                self.bad(f"HFnRef of {h.func!r} typed {h.ty}")
            elif tuple(p.ty for p in h.func.params) != h.ty.params or h.func.ret != h.ty.ret:
                self.bad(f"HFnRef type {h.ty} vs function {h.func.name}")
        elif isinstance(h, hir.HCallIndirect):
            self.expr(h.callee)
            for a in h.args:
                self.expr(a)
            ft = h.callee.ty
            if not isinstance(ft, T.FnType):
                self.bad(f"indirect call through {ft}")
            else:
                if len(h.args) != len(ft.params) or h.ty != ft.ret:
                    self.bad(f"indirect call arity/result {len(h.args)} {h.ty} vs {ft}")
                for i, a in enumerate(h.args):
                    if i < len(ft.params) and a.ty != ft.params[i] and not isinstance(a.ty, T.NeverType):
                        self.bad(f"indirect call arg {i} type {a.ty} != param {ft.params[i]}")
        elif isinstance(h, hir.HBinary):
            if h.op not in hir.BINOPS:
                self.bad(f"unknown binop {h.op}")
            self.expr(h.lhs)
            self.expr(h.rhs)
            if h.op == "ptr_add" or h.op == "ptr_sub":
                if not isinstance(h.lhs.ty, T.RawPtrType) or h.rhs.ty != T.USIZE or h.ty != h.lhs.ty:
                    self.bad(f"pointer arithmetic on {h.lhs.ty} by {h.rhs.ty}")
            elif h.op == "shl" or h.op == "shr":
                if not isinstance(h.rhs.ty, (T.IntType, T.NeverType)) or h.ty != h.lhs.ty:
                    self.bad(f"shift of {h.lhs.ty} by {h.rhs.ty}")
            elif h.lhs.ty != h.rhs.ty:
                self.bad(f"binop operand types differ: {h.lhs.ty} vs {h.rhs.ty}")
        elif isinstance(h, hir.HUnary):
            self.expr(h.operand)
        elif isinstance(h, hir.HCast):
            self.expr(h.expr)
        elif isinstance(h, hir.HCoerce):
            self.expr(h.expr)
            if h.kind not in ("never", "mut_to_shared", "ptr", "to_optional", "range"):
                self.bad(f"unknown coercion {h.kind}")
            if h.kind == "range" and (T.int_base(h.ty) is None or T.int_base(h.ty) != T.int_base(h.expr.ty)
                                      or h.ty == h.expr.ty):
                self.bad(f"range coercion {h.expr.ty} -> {h.ty}")
        elif isinstance(h, hir.HStructLit):
            if len(h.fields) != len(h.struct.fields):
                self.bad("struct literal field count")
            for i, fe in enumerate(h.fields):
                self.expr(fe)
                if fe.ty != h.struct.fields[i].ty and not isinstance(fe.ty, T.NeverType):
                    self.bad(f"struct literal field {i} type {fe.ty}")
        elif isinstance(h, hir.HBlock):
            if h.end_span is None:
                self.bad("HBlock without end_span")
            for s in h.stmts:
                self.stmt(s)
            if h.tail is not None:
                self.expr(h.tail)
        elif isinstance(h, hir.HIf):
            self.expr(h.cond)
            self.expr(h.then)
            if h.else_ is not None:
                self.expr(h.else_)
            if h.if_span is None:
                self.bad("HIf without if_span")
        elif isinstance(h, hir.HLoop):
            self.expr(h.body)
        elif isinstance(h, hir.HWhile):
            self.expr(h.cond)
            self.expr(h.body)
        elif isinstance(h, hir.HFor):
            self.for_loop(h)
        elif isinstance(h, hir.HUnrolled):
            # Phase 4c (D-156): one void block per iteration, labelled.
            if not isinstance(h.ty, T.VoidType) or h.kw_span is None or len(h.labels) != len(h.blocks):
                self.bad("HUnrolled type / kw_span / labels")
            for blk in h.blocks:
                if not isinstance(blk, hir.HBlock):
                    self.bad("HUnrolled block is not an HBlock")
                self.expr(blk)
        elif isinstance(h, hir.HBreak):
            if h.value is not None:
                self.expr(h.value)
        elif isinstance(h, hir.HReturn):
            if h.value is not None:
                self.expr(h.value)
        elif isinstance(h, hir.HMakeEnum):
            # Phase 2b (decisions D-067): a variant of an EnumType with the
            # payload its variant declares.
            if not isinstance(h.ty, T.EnumType) or not (0 <= h.variant < len(h.ty.variants)):
                self.bad(f"HMakeEnum variant {h.variant} of {h.ty}")
                return
            pt = h.ty.variants[h.variant].payload
            if (pt is None) != (h.payload is None):
                self.bad(f"HMakeEnum payload presence for {h.ty}.{h.ty.variants[h.variant].name}")
            if h.payload is not None:
                self.expr(h.payload)
                if h.payload.ty != pt and not isinstance(h.payload.ty, T.NeverType):
                    self.bad(f"HMakeEnum payload type {h.payload.ty} vs {pt}")
        elif isinstance(h, hir.HMatch):
            self.expr(h.scrutinee)
            if h.ref_mode not in ("", "ref", "mut"):
                self.bad(f"HMatch ref_mode {h.ref_mode!r}")
            if h.ref_mode != "" and not hir.is_place(h.scrutinee):
                self.bad("by-reference HMatch on a non-place")
            if h.match_span is None:
                self.bad("HMatch without match_span")
            for arm in h.arms:
                if len(arm.pats) == 0:
                    self.bad("HMatchArm without patterns")
                for p in arm.pats:
                    if p.ty != h.scrutinee.ty:
                        self.bad(f"arm pattern of type {p.ty} for a scrutinee of type {h.scrutinee.ty}")
                    self.pattern(p)
                self.expr(arm.body)
                bt = arm.body.ty
                if bt != h.ty and not isinstance(bt, T.NeverType) and not isinstance(h.ty, T.VoidType):
                    self.bad(f"arm body type {bt} vs match type {h.ty}")
        elif isinstance(h, hir.HIndexGet) or isinstance(h, hir.HSliceGet):
            self.expr(h.base)
            if isinstance(h, hir.HIndexGet):
                self.expr(h.index)
                want_payload = T.RefType
            else:
                self.expr(h.lo)
                self.expr(h.hi)
                want_payload = T.SliceType
            if not T.is_option(h.ty) or not isinstance(T.variant_payload(h.ty, T.SOME_VARIANT), want_payload):
                self.bad(f"{type(h).__name__} of type {h.ty}")
        elif isinstance(h, hir.HIntConvert):
            self.expr(h.expr)
            if h.kind not in ("try_from", "truncate") or not isinstance(h.expr.ty, T.IntType):
                self.bad(f"HIntConvert {h.kind} of {h.expr.ty}")
        elif isinstance(h, hir.HCheckedArith):
            self.expr(h.lhs)
            self.expr(h.rhs)
            if h.lhs.ty != h.rhs.ty or not isinstance(h.lhs.ty, T.IntType):
                self.bad(f"HCheckedArith operands {h.lhs.ty} / {h.rhs.ty}")
            elif T.variant_payload(h.ty, T.SOME_VARIANT) != h.lhs.ty:
                self.bad(f"HCheckedArith type {h.ty} for {h.lhs.ty}")
        elif isinstance(h, hir.HIntOp):
            # Phase 3a (D-116): every operand has the result's integer type,
            # except a wrapping shift's amount (any integer type).
            for a in h.args:
                self.expr(a)
            want = {"saturating_add": 2, "saturating_sub": 2, "saturating_mul": 2, "shl_wrapping": 2,
                    "shr_wrapping": 2, "min": 2, "max": 2, "clamp": 3}
            if h.op not in want or len(h.args) != want[h.op] or not isinstance(h.ty, T.IntType):
                self.bad(f"HIntOp {h.op} with {len(h.args)} operands of type {h.ty}")
            else:
                i = 0
                while i < len(h.args):
                    at = h.args[i].ty
                    if h.op.endswith("_wrapping") and i == 1:
                        if not isinstance(at, T.IntType):
                            self.bad(f"HIntOp {h.op} amount of type {at}")
                    elif at != h.ty:
                        self.bad(f"HIntOp {h.op} operand {i} of type {at}, not {h.ty}")
                    i += 1
        elif isinstance(h, hir.HErrWiden):
            # Phase 3c (D-124): a user error enum or set into an inferred
            # set holding each of its variants (same name, same payload), or
            # `E!T` into `S!T`.
            self.expr(h.expr)
            src, dst = h.expr.ty, h.ty
            if T.is_result(dst):
                if not T.is_result(src) or src.args[0] != dst.args[0]:
                    self.bad(f"HErrWiden of {src} into {dst}")
                    return
                src, dst = src.args[1], dst.args[1]
            if not T.is_error_set(dst) or not isinstance(src, T.EnumType) or src.builtin != "" or src is dst:
                self.bad(f"HErrWiden of {src} into {dst}")
                return
            for v in src.variants:
                k = dst.variant_index(v.name)
                if k is None or dst.variants[k].payload != v.payload:
                    self.bad(f"HErrWiden: {dst} lacks {v.name}({v.payload})")
        elif isinstance(h, hir.HErrorName):
            k = h.ty.variant_index(h.name) if T.is_error_set(h.ty) else None
            if k is None or h.ty.variants[k].payload is not None:
                self.bad(f"HErrorName {h.name} of {h.ty}")

    def for_loop(self, h: hir.HFor) -> None:
        """Phase 2c (decisions D-079, D-080): the iterable's type decides the
        kind, the element type and the binding mode."""
        if not isinstance(h.ty, T.VoidType) or h.kw_span is None or not isinstance(h.body, hir.HBlock):
            self.bad("HFor type / kw_span / body")
        if h.kind == "range":
            if h.iterable is not None or h.lo is None or h.hi is None:
                self.bad("range HFor operands")
                return
            self.expr(h.lo)
            self.expr(h.hi)
            if not isinstance(h.elem, T.IntType) or h.lo.ty != h.elem or h.hi.ty != h.elem or h.mode != "value":
                self.bad(f"range HFor over {h.lo.ty}..{h.hi.ty} typed {h.elem}")
        else:
            if h.iterable is None or h.lo is not None or h.hi is not None:
                self.bad("HFor iterable")
                return
            self.expr(h.iterable)
            it = h.iterable.ty
            if h.kind == "array":
                ok = isinstance(it, T.ArrayType) and it.elem == h.elem and h.mode == "value"
            elif h.kind == "view":
                arr = isinstance(it, T.RefType) and not it.mut and isinstance(it.pointee, T.ArrayType)
                ok = (arr and it.pointee.elem == h.elem) or (isinstance(it, T.SliceType) and it.elem == h.elem)
                want = "value" if T.is_copyable(h.elem) else "ref"
                ok = ok and h.mode == want
            elif h.kind == "mut":
                ok = (isinstance(it, T.RefType) and it.mut and isinstance(it.pointee, T.ArrayType)
                      and it.pointee.elem == h.elem and h.mode == "mut")
            else:
                ok = False
            if not ok:
                self.bad(f"HFor {h.kind} over {it} with element {h.elem} mode {h.mode}")
        want_ty = h.elem
        if h.var_ty is not None:
            want_ty = h.var_ty
            if h.kind != "range" or T.int_base(h.var_ty) != h.elem:
                self.bad(f"HFor loop variable type {h.var_ty} for counter {h.elem}")
        if h.pattern.ty != want_ty:
            self.bad(f"HFor pattern of type {h.pattern.ty} for element {want_ty}")
        self.pattern(h.pattern)
        if h.index_pat is not None:
            if h.index_pat.ty != T.USIZE:
                self.bad(f"enumerate index pattern of type {h.index_pat.ty}")
            self.pattern(h.index_pat)
        self.expr(h.body)

    def stmt(self, s) -> None:
        if s.span is None:
            self.bad(f"{type(s).__name__} has span None")
        if isinstance(s, hir.HLet):
            self.pattern(s.pattern)
            self.expr(s.init)
        elif isinstance(s, hir.HAssign):
            self.expr(s.place)
            self.expr(s.value)
            if not hir.is_place(s.place):
                self.bad("assignment to a non-place")
        elif isinstance(s, hir.HExprStmt):
            self.expr(s.expr)
        elif isinstance(s, hir.HDefer):
            self.expr(s.body)
            if not isinstance(s.body.ty, (T.VoidType, T.NeverType)):
                self.bad(f"defer body of type {s.body.ty}")
        elif isinstance(s, hir.HErrDefer):
            self.expr(s.call)
            for n in s.named:
                if not hir.is_place(n) or not T.is_linear(n.ty):
                    self.bad("errdefer names a non-place or a free value")
        else:
            self.bad(f"unknown stmt {s!r}")

    def pattern(self, p) -> None:
        self.check_type(p.ty, type(p).__name__)
        if isinstance(p, hir.HPatBind):
            self.local(p.local)
        elif isinstance(p, hir.HPatStruct):
            for sub in p.fields:
                self.pattern(sub)
        elif isinstance(p, hir.HPatTuple):
            if not isinstance(p.ty, T.TupleType) or len(p.ty.elems) != len(p.elems):
                self.bad(f"tuple pattern of type {p.ty}")
            for sub in p.elems:
                self.pattern(sub)
        elif isinstance(p, hir.HPatLit):
            if isinstance(p.ty, T.IntType):
                if not p.ty.contains(p.value):
                    self.bad(f"literal pattern {p.value} out of range for {p.ty}")
            elif not isinstance(p.ty, T.BoolType):
                self.bad(f"literal pattern of type {p.ty}")
        elif isinstance(p, hir.HPatVariant):
            if not T.is_enum_like(p.ty) or not (0 <= p.variant < T.variant_count(p.ty)):
                self.bad(f"variant pattern {p.variant} of {p.ty}")
                return
            pt = T.variant_payload(p.ty, p.variant)
            if (pt is None) != (p.sub is None):
                self.bad(f"variant pattern payload presence for {p.ty}")
            if p.sub is not None:
                if p.sub.ty != pt:
                    self.bad(f"payload pattern of type {p.sub.ty} for {pt}")
                self.pattern(p.sub)


def iter_exprs(h):
    """All HExpr nodes under h (pre-order)."""
    out = []
    stack = [h]
    while stack:
        x = stack.pop()
        if isinstance(x, hir.HStmt):
            if isinstance(x, hir.HLet):
                stack.append(x.init)
            elif isinstance(x, hir.HAssign):
                stack.append(x.value)
                stack.append(x.place)
            elif isinstance(x, hir.HExprStmt):
                stack.append(x.expr)
            elif isinstance(x, hir.HDefer):
                stack.append(x.body)
            continue
        if x is None:
            continue
        out.append(x)
        if isinstance(x, hir.HBlock):
            stack.extend(reversed(x.stmts))
            stack.append(x.tail)
        elif isinstance(x, hir.HIf):
            stack.extend([x.cond, x.then, x.else_])
        elif isinstance(x, hir.HLoop):
            stack.append(x.body)
        elif isinstance(x, hir.HWhile):
            stack.extend([x.cond, x.body])
        elif isinstance(x, hir.HFor):
            stack.extend([x.iterable, x.lo, x.hi, x.body])
        elif isinstance(x, hir.HUnrolled):
            stack.extend(reversed(x.blocks))
        elif isinstance(x, (hir.HBreak, hir.HReturn)):
            stack.append(x.value)
        elif isinstance(x, hir.HCall):
            stack.extend(x.args)
        elif isinstance(x, hir.HCallIndirect):
            stack.append(x.callee)
            stack.extend(x.args)
        elif isinstance(x, hir.HBinary):
            stack.extend([x.lhs, x.rhs])
        elif isinstance(x, hir.HUnary):
            stack.append(x.operand)
        elif isinstance(x, (hir.HCast, hir.HCoerce, hir.HErrWiden)):
            stack.append(x.expr)
        elif isinstance(x, hir.HField):
            stack.append(x.base)
        elif isinstance(x, hir.HDeref):
            stack.append(x.base)
        elif isinstance(x, hir.HAddrOf):
            stack.append(x.place)
        elif isinstance(x, hir.HStructLit):
            stack.extend(x.fields)
        elif isinstance(x, (hir.HTupleLit, hir.HArrayLit)):
            stack.extend(x.elems)
        elif isinstance(x, hir.HIndex):
            stack.extend([x.base, x.index])
        elif isinstance(x, hir.HArrayRepeat):
            stack.append(x.base)
        elif isinstance(x, hir.HMakeSlice):
            stack.append(x.ptr)
        elif isinstance(x, hir.HSubslice):
            stack.extend([x.base, x.lo, x.hi])
        elif isinstance(x, hir.HRawAddr):
            stack.append(x.place)
        elif isinstance(x, hir.HBitCast):
            stack.append(x.expr)
        elif isinstance(x, hir.HMakeEnum):
            stack.append(x.payload)
        elif isinstance(x, hir.HMatch):
            stack.append(x.scrutinee)
            for arm in x.arms:
                stack.append(arm.body)
        elif isinstance(x, hir.HIndexGet):
            stack.extend([x.base, x.index])
        elif isinstance(x, hir.HSliceGet):
            stack.extend([x.base, x.lo, x.hi])
        elif isinstance(x, hir.HIntConvert):
            stack.append(x.expr)
        elif isinstance(x, hir.HCheckedArith):
            stack.extend([x.lhs, x.rhs])
        elif isinstance(x, hir.HIntOp):
            stack.extend(x.args)
    return out


class SemaTestCase(unittest.TestCase):
    def ok(self, text: str) -> hir.HProgram:
        """The program must check without diagnostics and satisfy the HIR invariants."""
        _, _, prog, diags = run_front(text)
        self.assertEqual(diags.items, [], "unexpected diagnostics:\n" + diags.render("short"))
        problems = HirValidator().program(prog)
        self.assertEqual(problems, [], "HIR invariant violations")
        return prog

    def expect(self, text: str) -> hir.HProgram:
        """Reported (code, line) set must equal the `// <- CODE` markers."""
        _, _, prog, diags = run_front(text)
        got = set(diags.codes())
        want = markers(text)
        self.assertTrue(len(want) > 0, "expect() needs markers")
        self.assertEqual(got, want, "diagnostics:\n" + diags.render("short"))
        return prog

    def fn(self, prog: hir.HProgram, name: str) -> hir.HFunction:
        for f in prog.functions:
            if f.name == name:
                return f
        raise AssertionError(f"no function {name}")

    def find(self, f: hir.HFunction, cls) -> list:
        assert f.body is not None
        return [x for x in iter_exprs(f.body) if isinstance(x, cls)]

    def let_init(self, f: hir.HFunction, name: str) -> hir.HExpr:
        assert f.body is not None
        for s in f.body.stmts:
            if isinstance(s, hir.HLet) and isinstance(s.pattern, hir.HPatBind) and s.pattern.local.name == name:
                return s.init
        raise AssertionError(f"no let {name}")


PRELUDE = """
const Ticket = linear struct {
    id: u32,

    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
    pub fn peek(self: &Ticket) u32 { self.id }
}
"""


# ---------------------------------------------------------------------------
# Resolve


class ResolveTests(SemaTestCase):
    def test_module_scope_symbols(self):
        module, scope, _, diags = run_front("""
            const N = 3
            const P = struct { x: i32 }
            fn f() void {}
            extern "c" { fn puts(s: *u8) i32 }
            """)
        self.assertEqual(diags.items, [])
        self.assertIsInstance(scope.lookup("N"), resolve.ConstSymbol)
        self.assertIsInstance(scope.lookup("P"), resolve.ConstSymbol)
        self.assertIsInstance(scope.lookup("f"), resolve.FnSymbol)
        self.assertIsInstance(scope.lookup("puts"), resolve.ExternFnSymbol)
        self.assertEqual([s.name for s in scope.order], ["N", "P", "f", "puts"])

    def test_duplicates_are_n002(self):
        self.expect("""
            fn f() void {}
            fn f() void {}              // <- N002
            const f = 1                 // <- N002
            extern "c" {
                fn puts(s: *u8) i32
                fn puts(s: *u8) i32     // <- N002
            }
            const S = struct {
                a: i32,
                a: i32,                 // <- N002
                fn g() void {}
                fn g() void {}          // <- N002
            }
            fn h(x: i32, x: i32) void {}   // <- N002
            const u8 = 5                // <- N002
            """)

    def test_duplicate_has_secondary_label(self):
        _, _, _, diags = run_front("fn f() void {}\nfn f() void {}\n")
        self.assertEqual(len(diags.items), 1)
        d = diags.items[0]
        self.assertEqual(d.code, "N002")
        self.assertEqual(d.span.line, 2)
        self.assertEqual(d.secondary[0].span.line, 1)

    def test_shadowing_and_scopes(self):
        prog = self.ok("""
            fn f() i32 {
                let x = 1
                let x = x +% 1
                var y = x
                {
                    let y = 10
                    y
                }
                y
            }
            """)
        f = self.fn(prog, "f")
        xs = [loc for loc in f.locals if loc.name == "x"]
        self.assertEqual(len(xs), 2)
        self.assertIsNot(xs[0], xs[1])
        # second `x` is initialised from the first
        init = self.let_init(f, "x")
        refs = self.find(f, hir.HLocalRef)
        self.assertTrue(any(r.local is xs[0] for r in refs))
        # the tail `y` is the outer (var) y
        assert f.body is not None and isinstance(f.body.tail, hir.HLocalRef)
        self.assertTrue(f.body.tail.local.mutable)
        del init

    def test_unknown_names_n001_with_name_span(self):
        _, _, _, diags = run_front("fn f() i32 {\n    let a = 1\n    a +% bogus\n}\n")
        self.assertEqual(len(diags.items), 1)
        d = diags.items[0]
        self.assertEqual(d.code, "N001")
        self.assertEqual((d.span.line, d.span.col), (3, 10))
        self.assertEqual(d.span.end - d.span.start, len("bogus"))

    def test_block_scope_ends(self):
        self.expect("""
            fn f() i32 {
                {
                    let inner = 1
                }
                inner             // <- N001
            }
            """)

    def test_unknown_type_and_self_outside_struct(self):
        self.expect("""
            fn f(x: Nope) void {}       // <- N001
            fn g(x: Self) void {}       // <- N001
            """)


# ---------------------------------------------------------------------------
# Types and declarations


class TypeEvalTests(SemaTestCase):
    def test_primitive_and_pointer_types(self):
        prog = self.ok("""
            const P = struct { x: i32 }
            fn f(a: i8, b: i16, c: i32, d: i64, e: i128, g: u8, h: u16, i: u32, j: u64, k: u128,
                 l: isize, m: usize, n: bool, o: void, p: &P, q: &mut P, r: *u8, s: *mut u8) void {}
            fn nv() never { loop {} }
            """)
        f = self.fn(prog, "f")
        tys = [p.ty for p in f.params]
        self.assertEqual(tys[:12], [T.I8, T.I16, T.I32, T.I64, T.I128, T.U8, T.U16, T.U32, T.U64,
                                    T.U128, T.ISIZE, T.USIZE])
        self.assertEqual(tys[12], T.BOOL)
        self.assertEqual(tys[13], T.VOID)
        p_struct = prog.structs[0]
        self.assertEqual(tys[14], T.RefType(p_struct, False))
        self.assertEqual(tys[15], T.RefType(p_struct, True))
        self.assertEqual(tys[16], T.RawPtrType(T.U8, False))
        self.assertEqual(tys[17], T.RawPtrType(T.U8, True))
        self.assertEqual(self.fn(prog, "nv").ret, T.NEVER)

    def test_type_alias_const(self):
        prog = self.ok("""
            const Byte = u8
            const P = struct { x: i32 }
            const Q = P
            fn f(a: Byte, b: Q) Byte { a }
            """)
        f = self.fn(prog, "f")
        self.assertEqual(f.params[0].ty, T.U8)
        self.assertIs(f.params[1].ty, prog.structs[0])

    def test_value_as_type_is_n005(self):
        self.expect("""
            const N = 5
            fn g() void {}
            fn f(a: N) void {}          // <- N005
            fn h(a: g) void {}          // <- N005
            fn k() void {
                let x = 1
                let y: x = 2            // <- N005
            }
            """)

    def test_type_as_value_is_c008(self):
        # A type is a value of the comptime-only type `type` (phase 4b,
        # decisions D-145): in run-time code it is C008.
        self.expect("""
            const P = struct { x: i32 }
            fn f() void {
                let a = P               // <- C008
                let b = i32             // <- C008
            }
            """)

    def test_unsupported_types_t015(self):
        self.expect("""
            fn a(x: f64, y: []u8, z: [4]u8, w: (i32, i32), v: ?*u8) void {}
            fn b(x: []mut u8) void {}
            fn d(x: ?i32) void {}
            fn g(x: extern "c" fn(i32) i32) void {}     // <- T015
            fn h(x: struct { a: i32 }) void {}   // <- T015
            """)


class StructTests(SemaTestCase):
    def test_struct_type_filled(self):
        prog = self.ok("""
            const Point = struct {
                x: i32,
                y: i32,
                pub fn origin() Point { Point { x: 0, y: 0 } }
                pub fn sum(self: &Self) i32 { self.x +% self.y }
                const LIMIT = 10
            }
            const Token = linear struct { id: u32 }
            """)
        point = prog.structs[0]
        token = prog.structs[1]
        self.assertEqual(point.name, "Point")
        self.assertFalse(point.declared_linear)
        self.assertTrue(token.declared_linear)
        self.assertEqual([(f.name, f.ty) for f in point.fields], [("x", T.I32), ("y", T.I32)])
        self.assertEqual(sorted(point.assoc.keys()), ["LIMIT", "origin", "sum"])
        self.assertIsInstance(point.assoc["origin"], resolve.FnSymbol)
        self.assertIsInstance(point.assoc["LIMIT"], resolve.ConstSymbol)
        self.assertEqual(point.assoc["sum"].self_kind, "ref")
        self.assertIsNone(point.assoc["origin"].self_kind)

    def test_self_in_struct_bodies(self):
        prog = self.ok("""
            const Node = struct {
                value: i32,
                next: *Self,
                fn make(v: i32, n: *Self) Self { Self { value: v, next: n } }
                fn get(self: Self) i32 { self.value }
            }
            """)
        node = prog.structs[0]
        self.assertEqual(node.fields[1].ty, T.RawPtrType(node, False))
        mk = self.fn(prog, "Node.make")
        self.assertIs(mk.ret, node)

    def test_nested_struct_and_assoc_const(self):
        prog = self.ok("""
            const Outer = struct {
                inner: Outer.Inner,
                const Inner = struct {
                    v: u8,
                    fn get(self: &Self) u8 { self.v }
                }
                const SIZE = 4
                fn size() i32 { Self.SIZE }
            }
            fn f() u8 {
                let o = Outer { inner: Outer.Inner { v: Outer.SIZE } }
                o.inner.get()
            }
            """)
        names = [s.name for s in prog.structs]
        self.assertEqual(names, ["Outer", "Outer.Inner"])
        self.assertEqual([f.name for f in prog.functions], ["Outer.Inner.get", "Outer.size", "f"])

    def test_recursive_struct_t019(self):
        self.expect("""
            const A = struct {
                a: A,                // <- T019
            }
            const B = struct {
                c: C,                // <- T019
            }
            const C = struct {
                b: B,
            }
            const List = struct {
                next: *List,
            }
            """)

    def test_reference_fields_are_view_types(self):
        # Decisions D-097 (supersedes D-019): reference fields make a view type.
        prog = self.ok("""
            const V = struct {
                r: &i32,
                m: &mut i32,
                p: *i32,
            }
            const W = struct { s: []u8, n: usize }
            const E = enum { Borrowed(&i32), Owned(i32) }
            const F = struct { n: i32 }
            """)
        by_name = {}
        for st in prog.structs:
            by_name[st.name] = st
        for et in prog.enums:
            by_name[et.name] = et
        self.assertTrue(T.is_view(by_name["V"]))
        self.assertTrue(T.is_affine(by_name["V"]))
        self.assertTrue(T.is_view(by_name["W"]))
        self.assertTrue(T.is_copyable(by_name["W"]))
        self.assertTrue(T.is_view(by_name["E"]))
        self.assertFalse(T.is_view(by_name["F"]))
        self.assertTrue(T.contains_view(T.make_option(by_name["W"])))
        self.assertFalse(T.contains_view(T.make_option(T.RefType(T.I32, False))))

    def test_kind_computation(self):
        prog = self.ok("""
            const Free = struct { a: i32 }
            const Lin = linear struct { a: i32 }
            const HasLin = struct { l: Lin, x: i32 }
            const Deep = struct { h: HasLin }
            const PtrToLin = struct { p: *Lin }
            """)
        free, lin, has_lin, deep, ptr = prog.structs
        self.assertFalse(T.is_linear(free))
        self.assertTrue(T.is_linear(lin))
        self.assertFalse(has_lin.declared_linear)
        self.assertTrue(T.is_linear(has_lin))
        self.assertTrue(T.is_linear(deep))
        self.assertFalse(T.is_linear(ptr))
        self.assertTrue(T.is_copyable(free))
        self.assertFalse(T.is_copyable(deep))


class ConstTests(SemaTestCase):
    def test_integer_consts_are_folded(self):
        prog = self.ok("""
            const N = 2 * 3 + 1
            const M: u8 = 200
            const NEG = -5
            const B = N > 6
            const S = struct {
                const K = N * 2
            }
            fn f() u8 {
                let a: u64 = N
                let b = N
                let c = M
                let d = S.K
                if B { M } else { 0 }
            }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HIntLit)
        self.assertEqual((a.ty, a.value), (T.U64, 7))
        b = self.let_init(f, "b")
        self.assertEqual((b.ty, b.value), (T.I32, 7))  # D-003 default
        c = self.let_init(f, "c")
        self.assertEqual((c.ty, c.value), (T.U8, 200))
        d = self.let_init(f, "d")
        self.assertEqual((d.ty, d.value), (T.I32, 14))
        _, scope, _, _ = run_front("const N = 2 * 3 + 1\nconst W = 2147483647 +% 1\nconst X: u8 = 1\n")
        n = scope.lookup("N")
        self.assertEqual(n.value.kind, "int")
        self.assertEqual(n.value.int_value, 7)
        self.assertEqual(n.value.ty, T.COMPTIME_INT)  # D-003: consts keep comptime_int
        # a wrapping op with only comptime operands takes i32 and wraps (D-025)
        w = scope.lookup("W").value
        self.assertEqual((w.ty, w.int_value), (T.I32, -2147483648))
        self.assertEqual(scope.lookup("X").value.ty, T.U8)

    def test_comptime_int_const_stays_comptime(self):
        _, scope, _, _ = run_front("const BIG = 1 << 40\nconst Z = 0x7f\n")
        self.assertEqual(scope.lookup("BIG").value.ty, T.COMPTIME_INT)
        self.assertEqual(scope.lookup("BIG").value.int_value, 1 << 40)
        self.assertEqual(scope.lookup("Z").value.ty, T.COMPTIME_INT)

    def test_const_errors(self):
        self.expect("""
            const A: u8 = 300                 // <- T004
            const C1 = C2 +% 1
            const C2 = C1 +% 1                // <- T018
            fn f() i32 { 1 }
            const D = f()
            const BIG = 1 << 40
            fn g() i32 { BIG }                // <- T004
            """)

    def test_const_calls_evaluate(self):
        # Phase 4a (decisions D-143): `const D = f()` evaluates the call.
        _, scope, _, diags = run_front("fn f() i32 { 1 +% 2 }\nconst D = f()\n")
        self.assertEqual(diags.items, [])
        self.assertEqual((scope.lookup("D").value.kind, scope.lookup("D").value.int_value), ("int", 3))

    def test_comptime_programs_keep_comptime_types_out_of_the_hir(self):
        # Comptime-only functions and template bodies are never in
        # `HProgram.functions`, comptime blocks are replaced by their value,
        # so the validator finds no comptime-only types (D-137, D-142).
        import os
        here = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
        paths = [os.path.join(here, "run", n + ".charmi") for n in
                 ("comptime_consts", "comptime_blocks", "comptime_params", "comptime_alloc",
                  "comptime_differential", "comptime_quota_raised")]
        paths.append(os.path.join(os.path.dirname(here), "examples", "17_comptime.charmi"))
        for path in paths:
            with open(path, encoding="utf-8") as fh:
                self.ok(fh.read())

    def test_local_const(self):
        prog = self.ok("""
            fn f() u16 {
                const K: u16 = 7
                const T2 = u16
                let x: T2 = K
                x
            }
            """)
        f = self.fn(prog, "f")
        x = self.let_init(f, "x")
        self.assertEqual((x.ty, x.value), (T.U16, 7))


class ExternAndSymbolTests(SemaTestCase):
    def test_externs(self):
        prog = self.ok("""
            extern "c" {
                fn puts(s: *u8) i32
                fn printf(fmt: *u8, ...) i32
                fn exit(code: i32) never
                fn free(p: *mut u8)
            }
            """)
        names = [(e.name, e.variadic) for e in prog.externs]
        self.assertEqual(names, [("puts", False), ("printf", True), ("exit", False), ("free", False)])
        self.assertEqual(prog.externs[0].params, [T.RawPtrType(T.U8, False)])
        self.assertEqual(prog.externs[0].ret, T.I32)
        self.assertEqual(prog.externs[3].ret, T.VOID)

    def test_extern_signature_errors(self):
        self.expect("""
            const P = struct { x: i32 }
            extern "c" {
                fn a(p: P) void          // <- T015
                fn b(r: &i32) void       // <- T001
            }
            """)

    def test_symbols_and_owner(self):
        prog = self.ok(PRELUDE + """
            fn helper() i32 { 1 }
            pub fn main() i32 { helper() }
            """)
        main = self.fn(prog, "main")
        self.assertEqual(main.symbol, "main")
        self.assertTrue(main.is_export)
        self.assertIs(prog.main, main)
        helper = self.fn(prog, "helper")
        self.assertEqual(helper.symbol, "charmi.helper")
        self.assertFalse(helper.is_export)
        self.assertIsNone(helper.owner)
        redeem = self.fn(prog, "Ticket.redeem")
        self.assertEqual(redeem.symbol, "charmi.Ticket.redeem")
        self.assertIs(redeem.owner, prog.structs[0])

    def test_main_signatures(self):
        self.ok("pub fn main() void {}\n")
        self.ok("pub fn main() i32 { 0 }\n")
        self.expect("fn main() i32 { 0 }        // <- T013\n")
        self.expect("pub fn main(x: i32) i32 { x }        // <- T013\n")
        self.expect("pub fn main() u8 { 0 }        // <- T013\n")
        self.expect("pub unsafe fn main() i32 { 0 }        // <- T013\n")
        _, _, prog, diags = run_front("fn helper() void {}\n")
        self.assertEqual(diags.items, [])
        self.assertIsNone(prog.main)

    def test_link_attribute(self):
        _, _, prog, diags = run_front('@link("z")\nextern "c" { fn zlibVersion() *u8 }\n')
        self.assertEqual(diags.items, [])
        self.assertEqual(prog.link_libs, ["z"])


# ---------------------------------------------------------------------------
# Expressions and statements


class LiteralTests(SemaTestCase):
    def test_literals(self):
        prog = self.ok("""
            fn f() void {
                let a: u8 = 255
                let b = 5
                let c = true
                let d = "hi"
                let e = {}
                let g: i64 = -9223372036854775808
                let h = 'a'
                let k = b'a'
                let m = 3000000000u32
            }
            """)
        f = self.fn(prog, "f")
        self.assertEqual(self.let_init(f, "a").ty, T.U8)
        self.assertEqual(self.let_init(f, "b").ty, T.I32)
        self.assertEqual(self.let_init(f, "c").ty, T.BOOL)
        d = self.let_init(f, "d")
        self.assertIsInstance(d, hir.HStrLit)
        self.assertEqual(d.ty, T.RefType(T.ArrayType(T.U8, 2), False))
        self.assertEqual(d.value, b"hi")
        e = self.let_init(f, "e")
        self.assertIsInstance(e, hir.HVoidLit)
        self.assertEqual(e.ty, T.VOID)
        g = self.let_init(f, "g")
        self.assertEqual((g.ty, g.value), (T.I64, -(1 << 63)))
        self.assertEqual(self.let_init(f, "h").ty, T.U32)
        self.assertEqual(self.let_init(f, "k").ty, T.U8)
        self.assertEqual(self.let_init(f, "m").ty, T.U32)

    def test_literal_range_t004(self):
        self.expect("""
            fn take(x: u8) void {}
            fn f() void {
                let a: u8 = 256            // <- T004
                let b = 3000000000         // <- T004
                let c: u32 = -1            // <- T004
                take(1000)                 // <- T004
                let d = 300u8              // <- T004
                let e: i8 = -129           // <- T004
            }
            """)


class LetVarAssignTests(SemaTestCase):
    def test_let_forms(self):
        prog = self.ok("""
            const P = struct { x: i32, y: i32, z: i32 }
            fn f(p: P) i32 {
                let a: i64 = 1
                let _ = 5
                let P { x, y: yy, z: _ } = p
                let P { x: x2 } = p
                x +% yy +% x2
            }
            """)
        f = self.fn(prog, "f")
        assert f.body is not None
        pats = [s.pattern for s in f.body.stmts if isinstance(s, hir.HLet)]
        self.assertIsInstance(pats[1], hir.HPatWild)
        sp = pats[2]
        self.assertIsInstance(sp, hir.HPatStruct)
        self.assertIsInstance(sp.fields[0], hir.HPatBind)
        self.assertEqual(sp.fields[1].local.name, "yy")
        self.assertIsInstance(sp.fields[2], hir.HPatWild)
        omitted = pats[3]
        self.assertIsInstance(omitted.fields[1], hir.HPatWild)  # D-015
        self.assertIsInstance(omitted.fields[2], hir.HPatWild)

    def test_var_and_assignment(self):
        prog = self.ok("""
            const P = struct { x: i32 }
            fn f(r: &mut P) i32 {
                var a = 1
                a = 2
                var p = P { x: 1 }
                p.x = 5
                r.x = 7
                (*r).x = 8
                a &= 3
                a |= 4
                a ^= 1
                a
            }
            """)
        f = self.fn(prog, "f")
        assert f.body is not None
        assigns = [s for s in f.body.stmts if isinstance(s, hir.HAssign)]
        self.assertEqual(len(assigns), 7)
        self.assertTrue(f.locals[1].mutable)
        # r.x = 7 is HField(HDeref(r))
        rx = assigns[2].place
        self.assertIsInstance(rx, hir.HField)
        self.assertIsInstance(rx.base, hir.HDeref)
        # compound assignment desugaring (D-004, D-114): a = a & 3
        comp = assigns[4]
        self.assertIsInstance(comp.value, hir.HBinary)
        self.assertEqual(comp.value.op, "and")
        self.assertIsInstance(comp.value.lhs, hir.HLocalRef)
        self.assertIs(comp.value.lhs.local, comp.place.local)
        self.assertIsNot(comp.value.lhs, comp.place)

    def test_assignment_errors(self):
        self.expect("""
            const P = struct { x: i32 }
            fn f(a: i32, r: &P) void {
                let b = 1
                b = 2                  // <- T005
                a = 3                  // <- T005
                r.x = 4                // <- T005
                let p = P { x: 1 }
                p.x = 2                // <- T005
                var c = 1
                c += 1                 // proven or P001 by the range analysis (D-114)
                c -= 1
                c *= 2
                5 = c                  // <- T005
                c = true               // <- T001
            }
            """)


class IfTests(SemaTestCase):
    def test_if_expression_types(self):
        prog = self.ok("""
            fn f(c: bool) i32 {
                let a = if c { 1 } else { 2 }
                let b: u8 = if c { 1 } else if c { 2 } else { 3 }
                let d = if c { 1 } else { return 0 }
                let e: i32 = if c { return 1 } else { return 2 }
                if c { a } else { d }
            }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HIf)
        self.assertEqual(a.ty, T.I32)
        self.assertEqual(a.if_span.end - a.if_span.start, 2)
        b = self.let_init(f, "b")
        self.assertEqual(b.ty, T.U8)
        self.assertEqual(b.then.tail.ty, T.U8)
        d = self.let_init(f, "d")
        self.assertEqual(d.ty, T.I32)
        self.assertEqual(d.else_.ty, T.NEVER)  # D-027: branch keeps never
        e = self.let_init(f, "e")
        self.assertIsInstance(e, hir.HCoerce)
        self.assertEqual(e.kind, "never")
        self.assertEqual(e.ty, T.I32)
        self.assertEqual(e.expr.ty, T.NEVER)

    def test_if_errors(self):
        self.expect("""
            fn f(c: bool) i32 {
                let a = if c { 5 }             // <- T010
                let b = if c { 1 } else { true }   // <- T001
                if 1 { }                       // <- T001
                0
            }
            """)

    def test_statement_if_discards(self):
        # D-024: void-expected blocks discard non-void tails
        prog = self.ok("""
            fn g() i32 { 1 }
            fn f(c: bool) void {
                if c { g() }
                if c { g() } else { 5 }
                g()
            }
            """)
        f = self.fn(prog, "f")
        assert f.body is not None
        self.assertIsNone(f.body.tail)
        last = f.body.stmts[len(f.body.stmts) - 1]
        self.assertIsInstance(last, hir.HExprStmt)
        self.assertEqual(last.expr.ty, T.I32)


class LoopTests(SemaTestCase):
    def test_loops(self):
        prog = self.ok("""
            fn f(n: i32) i32 {
                var i = 0
                while i < n {
                    if i == 3 { break }
                    i = i +% 1
                    continue
                }
                let v = loop {
                    if i > 10 { break i }
                    i = i +% 1
                }
                let w: u8 = loop { break 7 }
                let x = loop { break }
                v
            }
            fn forever() never { loop {} }
            """)
        f = self.fn(prog, "f")
        v = self.let_init(f, "v")
        self.assertIsInstance(v, hir.HLoop)
        self.assertEqual(v.ty, T.I32)
        self.assertEqual(v.kw_span.end - v.kw_span.start, 4)
        brk = [b for b in self.find(f, hir.HBreak) if b.value is not None]
        self.assertIs(brk[0].target, v)
        w = self.let_init(f, "w")
        self.assertEqual(w.ty, T.U8)
        self.assertEqual(self.let_init(f, "x").ty, T.VOID)
        whiles = self.find(f, hir.HWhile)
        self.assertEqual(len(whiles), 1)
        self.assertEqual(whiles[0].kw_span.end - whiles[0].kw_span.start, 5)
        cont = self.find(f, hir.HContinue)
        self.assertIs(cont[0].target, whiles[0])
        for b in self.find(f, hir.HBreak):
            self.assertEqual(b.ty, T.NEVER)
        self.assertEqual(self.fn(prog, "forever").body.tail.ty, T.NEVER)

    def test_loop_errors(self):
        self.expect("""
            fn f(c: bool) i32 {
                break                       // <- T011
                continue                    // <- T011
                while c { break 5 }         // <- T001
                let a = loop {
                    if c { break 1 }
                    break true              // <- T001
                }
                return true                 // <- T001
            }
            fn g() i32 {
                return                      // <- T001
            }
            fn h() i32 {
            }                               // <- T001
            """)


class BlockUnsafeTests(SemaTestCase):
    def test_unsafe_blocks_and_fns(self):
        prog = self.ok("""
            extern "c" { fn puts(s: *u8) i32 }
            unsafe fn raw(p: *u8) u8 { *p }
            fn f(p: *u8) u8 {
                let a = unsafe { puts("x".ptr) }
                let b = { let t = 1
                          t +% 1 }
                unsafe { raw(p) }
            }
            unsafe fn g() void { puts("y".ptr) }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HBlock)
        self.assertTrue(a.is_unsafe)
        self.assertEqual(a.ty, T.I32)
        self.assertTrue(self.fn(prog, "raw").is_unsafe)

    def test_unsafe_required(self):
        self.expect("""
            extern "c" { fn puts(s: *u8) i32 }
            unsafe fn raw() void {}
            fn f(p: *u8) u8 {
                puts(p)                    // <- U001
                raw()                      // <- U001
                let n = "x".ptr            // safe: making a pointer (D-060)
                *p                         // <- U001
            }
            """)


class CallTests(SemaTestCase):
    def test_calls(self):
        prog = self.ok("""
            extern "c" { fn printf(fmt: *u8, ...) i32 }
            fn add(a: u64, b: u64) u64 { a +% b }
            fn f() u64 {
                unsafe { printf("%d %d %s %f\\n".ptr, 1, 2u8, "s".ptr, 1.5) }
                add(1, 2)
            }
            """)
        f = self.fn(prog, "f")
        calls = self.find(f, hir.HCall)
        pf = [c for c in calls if isinstance(c.func, hir.HExtern)][0]
        self.assertEqual([a.ty for a in pf.args],
                         [T.RawPtrType(T.U8, False), T.I32, T.U8, T.RawPtrType(T.U8, False), T.F64])
        ad = [c for c in calls if isinstance(c.func, hir.HFunction)][0]
        self.assertEqual([a.ty for a in ad.args], [T.U64, T.U64])
        self.assertIs(ad.func, self.fn(prog, "add"))

    def test_call_errors(self):
        self.expect("""
            extern "c" { fn printf(fmt: *u8, ...) i32 }
            const P = struct { x: i32 }
            fn add(a: u64, b: u64) u64 { a +% b }
            fn f(x: u32, p: P) void {
                add(1)                         // <- T002
                add(1, 2, 3)                   // <- T002
                add(x, 1)                      // <- T001
                unsafe { printf() }            // <- T002
                unsafe { printf("%d".ptr, p) }     // <- T001
                unsafe { printf("%d".ptr, true) }  // <- T001
                unsafe { printf("%d") }        // <- T001
                x(1)                           // <- T003
                nothere(1)                     // <- N001
                let e = printf                 // <- T015
            }
            """)

    def test_assoc_calls(self):
        prog = self.ok(PRELUDE + """
            fn f() u32 {
                let t = Ticket.new(7)
                Ticket.redeem(t)
            }
            """)
        f = self.fn(prog, "f")
        calls = self.find(f, hir.HCall)
        self.assertEqual([c.func.name for c in calls], ["Ticket.redeem", "Ticket.new"])

    def test_assoc_call_errors(self):
        self.expect(PRELUDE + """
            fn f() void {
                Ticket.nope()                 // <- N004
                let x = i32.max()             // <- T015
            }
            """)


class MethodTests(SemaTestCase):
    SRC = """
        const C = struct {
            n: i32,
            fn new() C { C { n: 0 } }
            fn get(self: &Self) i32 { self.n }
            fn bump(self: &mut Self) void { self.n = self.n +% 1 }
            fn take(self: Self) i32 { self.n }
        }
        """

    def test_receiver_adjustment(self):
        prog = self.ok(self.SRC + """
            fn f(r: &C, m: &mut C) i32 {
                var c = C.new()
                c.bump()
                let a = c.get()
                let b = c.take()
                let x = r.get()
                m.bump()
                let y = m.get()
                let z = C.new().get()
                a +% b +% x +% y +% z
            }
            """)
        f = self.fn(prog, "f")
        calls = {}
        for call in self.find(f, hir.HCall):
            calls.setdefault(call.func.name, []).append(call)
        bump_c = [c for c in calls["C.bump"] if isinstance(c.args[0], hir.HAddrOf)][0]
        self.assertTrue(bump_c.args[0].mut)
        self.assertIsInstance(bump_c.args[0].place, hir.HLocalRef)
        bump_m = [c for c in calls["C.bump"] if isinstance(c.args[0], hir.HLocalRef)][0]
        self.assertEqual(bump_m.args[0].local.name, "m")  # &mut passed as is (D-006)
        gets = calls["C.get"]
        kinds = []
        for g in gets:
            a0 = g.args[0]
            if isinstance(a0, hir.HLocalRef):
                kinds.append("ref:" + a0.local.name)
            elif isinstance(a0.place, hir.HDeref):
                kinds.append("reborrow:" + a0.place.base.local.name)
            elif isinstance(a0.place, hir.HLocalRef):
                kinds.append("borrow:" + a0.place.local.name)
            else:
                kinds.append("temp")
        self.assertEqual(sorted(kinds), ["borrow:c", "reborrow:m", "ref:r", "temp"])
        take = calls["C.take"][0]
        self.assertIsInstance(take.args[0], hir.HLocalRef)  # by value

    def test_receiver_errors(self):
        self.expect(self.SRC + """
            fn f(r: &C) void {
                let c = C.new()
                c.bump()                   // <- T006
                r.bump()                   // <- T006
                c.new()                    // <- T017
                c.nope()                   // <- N004
                c.n()                      // <- T003
                let x = 5
                x.foo()                    // <- T015
            }
            """)


class FieldTests(SemaTestCase):
    def test_field_access_auto_deref(self):
        prog = self.ok("""
            const In = struct { v: u8 }
            const P = struct { x: i32, i: In }
            fn f(p: P, r: &P, m: &mut P) u8 {
                let a = p.x
                let b = r.x
                let c = m.i.v
                p.i.v
            }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HField)
        self.assertIsInstance(a.base, hir.HLocalRef)
        b = self.let_init(f, "b")
        self.assertIsInstance(b.base, hir.HDeref)
        self.assertEqual(b.base.base.local.name, "r")
        c = self.let_init(f, "c")
        self.assertEqual((c.name, c.index, c.ty), ("v", 0, T.U8))
        self.assertIsInstance(c.base.base, hir.HDeref)

    def test_field_errors(self):
        self.expect("""
            const P = struct { x: i32 }
            fn f(p: P, n: i32, q: *P) void {
                let a = p.y                 // <- N003
                let b = n.x                 // <- T014
                let c = q.x                 // <- T014
            }
            """)


class StructLitTests(SemaTestCase):
    def test_struct_literal(self):
        prog = self.ok("""
            const P = struct { x: i32, y: u8 }
            fn g() i32 { 1 }
            fn f() P {
                let x = 5
                let a = P { x, y: 2 }
                let b = P { y: 3, x: g() }
                b
            }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HStructLit)
        self.assertIsInstance(a.fields[0], hir.HLocalRef)  # shorthand
        self.assertEqual(a.fields[1].ty, T.U8)
        # out-of-order fields are hoisted into temporaries in source order (D-027)
        b = self.let_init(f, "b")
        self.assertIsInstance(b, hir.HBlock)
        self.assertIsInstance(b.tail, hir.HStructLit)
        self.assertEqual(len(b.stmts), 1)
        self.assertIsInstance(b.stmts[0].init, hir.HCall)
        self.assertIsInstance(b.tail.fields[0], hir.HLocalRef)
        self.assertIsInstance(b.tail.fields[1], hir.HIntLit)

    def test_struct_literal_errors(self):
        self.expect("""
            const P = struct { x: i32, y: u8 }
            fn f() void {
                let a = P { x: 1 }               // <- T008
                let b = P { x: 1, y: 2, z: 3 }   // <- T008
                let c = P { x: 1, x: 2, y: 3 }   // <- T008
                let d = P { x: true, y: 1 }      // <- T001
                let e = i32 { x: 1 }             // <- T009
            }
            """)


class BorrowDerefTests(SemaTestCase):
    def test_borrow_and_deref(self):
        prog = self.ok("""
            fn f(p: *mut i32) i32 {
                var x = 1
                let r = &x
                let a = *r
                let m = &mut x
                *m = 3
                unsafe { *p = 4 }
                let t = &5
                a
            }
            """)
        f = self.fn(prog, "f")
        r = self.let_init(f, "r")
        self.assertIsInstance(r, hir.HAddrOf)
        self.assertEqual(r.ty, T.RefType(T.I32, False))
        m = self.let_init(f, "m")
        self.assertTrue(m.mut)
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HDeref)
        t = self.let_init(f, "t")
        self.assertEqual(t.place.ty, T.I32)

    def test_borrow_errors(self):
        self.expect("""
            fn f(a: i32, r: &i32) void {
                let x = 1
                let m = &mut x                 // <- T006
                let n = &mut a                 // <- T006
                *r = 5                         // <- T005
                let q = *x                     // <- T007
            }
            """)

    def test_mut_to_shared(self):
        prog = self.ok("""
            fn take(r: &i32) i32 { *r }
            fn f(m: &mut i32) i32 {
                var x = 1
                let a: &i32 = &mut x
                let b = take(m)
                let c = take(m)
                b +% c +% *a
            }
            """)
        f = self.fn(prog, "f")
        a = self.let_init(f, "a")
        self.assertIsInstance(a, hir.HCoerce)
        self.assertEqual(a.kind, "mut_to_shared")
        self.assertEqual(a.ty, T.RefType(T.I32, False))
        b = self.let_init(f, "b")
        arg = b.args[0]
        self.assertIsInstance(arg, hir.HAddrOf)  # place: shared reborrow
        self.assertFalse(arg.mut)
        self.assertIsInstance(arg.place, hir.HDeref)


class OperatorTests(SemaTestCase):
    def test_operators(self):
        prog = self.ok("""
            fn f(a: u8, b: u8, s: i32, c: bool, d: bool) bool {
                let w = a +% b
                let x = a -% 1
                let y = 2 *% s
                let bits = (a & b) | (a ^ 0x0f)
                let inv = ~a
                let lt = s < 0
                let ge = a >= b
                let eq = c == d
                let logic = (c and d) or not c
                let sh = a << 3
                let shr = s >> 31
                let q = a / 3
                let r = s % 7
                let sd = s / -2
                logic
            }
            """)
        f = self.fn(prog, "f")
        def op(name):
            return self.let_init(f, name).op
        self.assertEqual(op("w"), "add_wrap")
        self.assertEqual(op("x"), "sub_wrap")
        self.assertEqual(op("y"), "mul_wrap")
        self.assertEqual(self.let_init(f, "y").ty, T.I32)
        self.assertEqual(op("bits"), "or")
        self.assertEqual(op("inv"), "bitnot")
        self.assertEqual(op("lt"), "lt")
        self.assertEqual(self.let_init(f, "lt").ty, T.BOOL)
        self.assertEqual(op("eq"), "eq")
        self.assertEqual(op("logic"), "lor")
        self.assertEqual(op("sh"), "shl")
        self.assertEqual(self.let_init(f, "sh").rhs.ty, T.U8)
        self.assertEqual(op("shr"), "shr")
        self.assertEqual(op("q"), "div")
        self.assertEqual(op("r"), "rem")
        self.assertEqual(op("sd"), "div")
        self.assertIsNotNone(self.let_init(f, "logic").op_span)

    def test_operand_type_rules_t007(self):
        self.expect("""
            fn f(a: u8, b: u32, c: bool) void {
                let x = a +% b               // <- T007
                let y = a == b               // <- T007
                let z = c +% c               // <- T007
                let w = c < c                // <- T007
                let v = c & c
                let v2 = c ^ 1               // <- T007
                let u = a << b               // the amount may have any integer type (D-115)
                let u2 = a << c              // <- T007
                let t = -c                   // <- T007
                let s = ~c                   // <- T007
                let q = a and c              // <- T001
            }
            """)

    def test_constant_folding(self):
        prog = self.ok("""
            fn f() i32 {
                let a: u8 = 200 + 55
                let b = 7 / 2
                let c = -7 / 2
                let d = -7 % 2
                let e: u8 = 250u8 +% 10
                let g: i8 = 127i8 +% 1
                let h = ~0u8
                let k = 1 << 4
                let m = 3 < 4
                let n = true and false
                let o = -(2 * 3)
                b
            }
            """)
        f = self.fn(prog, "f")
        vals = {}
        for name in ["a", "b", "c", "d", "e", "g", "h", "k", "o"]:
            init = self.let_init(f, name)
            self.assertIsInstance(init, hir.HIntLit, name)
            vals[name] = init.value
        self.assertEqual(vals, {"a": 255, "b": 3, "c": -3, "d": -1, "e": 4, "g": -128, "h": 255,
                                "k": 16, "o": -6})
        self.assertIsInstance(self.let_init(f, "m"), hir.HBoolLit)
        self.assertTrue(self.let_init(f, "m").value)
        self.assertFalse(self.let_init(f, "n").value)

    def test_no_panic_restrictions(self):
        # D-114: sema reports P002-P004 only where they can never be proven
        # (two constants, a constant zero divisor or out-of-range shift
        # amount) and folding overflow T004; every other obligation is the
        # range analysis' (tests/unit/test_ranges.py).
        self.expect("""
            fn f(a: u32, s: i32, n: u32) void {
                let x = a + 1
                let y = a - a
                let z = a * 2
                let w = -s
                let q = a / n
                let r = a % 0                // <- P002
                let t = s / -1
                let u = s % -1
                let v = a << n
                let k = a << 32              // <- P004
                let j = a >> 40              // <- P004
                let o: u8 = 200u8 + 100u8    // <- T004
                let p: u8 = 255 + 1          // <- T004
                let m = 2147483647 + 1       // <- T004
                let l = -2147483648i32 / -1  // <- P003
                let h = -2147483648i32 % -1  // <- P003
            }
            """)

    def test_unfolded_obligations_are_left_to_the_range_analysis(self):
        # The operations stay in the HIR with their op spans (D-114).
        prog = self.ok("""
            fn f(a: u32, s: i32, n: u32) void {
                let x = a + 1
                let w = -s
                let q = a / n
                let v = a << n
            }
            """)
        f = self.fn(prog, "f")
        self.assertEqual(self.let_init(f, "x").op, "add")
        self.assertEqual(self.let_init(f, "w").op, "neg")
        self.assertEqual(self.let_init(f, "q").op, "div")
        self.assertEqual(self.let_init(f, "v").op, "shl")
        self.assertIsNotNone(self.let_init(f, "x").op_span)

    def test_obligation_errors_leave_valid_hir(self):
        # D-044: lowering and the CIR checkers still run after P001-P004, so
        # the HIR must stay complete and well typed, with no follow-up errors.
        text = """
            const C = 7 / 0                  // <- P002
            const D = 1 << 5000              // <- P004
            fn f(a: u32, s: i32, n: u32) u32 {
                let x = 5 / 0                // <- P002
                let y: u8 = 1 << -1          // <- P004
                var z = a + n
                z += 1
                let w = -s
                let q = a / 0                // <- P002
                let v = a << 40              // <- P004
                let t = -2147483648i32 / -1  // <- P003
                z +% C +% D
            }
            """
        prog = self.expect(text)
        self.assertEqual(HirValidator().program(prog), [], "HIR invariant violations")


class CastTests(SemaTestCase):
    def test_casts(self):
        prog = self.ok("""
            fn f(a: u8, b: i16, c: u32, d: usize) i64 {
                let w = a as u32
                let x = b as i64
                let y = c as i64
                let z = d as u64
                let id = c as u32
                let k = 5 as u8
                let m = 7u8 as u64
                x
            }
            """)
        f = self.fn(prog, "f")
        w = self.let_init(f, "w")
        self.assertIsInstance(w, hir.HCast)
        self.assertEqual((w.ty, w.expr.ty), (T.U32, T.U8))
        self.assertIsInstance(self.let_init(f, "z"), hir.HCast)
        self.assertIsInstance(self.let_init(f, "id"), hir.HCast)
        k = self.let_init(f, "k")
        self.assertIsInstance(k, hir.HIntLit)
        self.assertEqual(k.ty, T.U8)
        m = self.let_init(f, "m")
        self.assertEqual((m.ty, m.value), (T.U64, 7))

    def test_cast_errors(self):
        self.expect("""
            const P = struct { x: i32 }
            fn f(a: i32, b: u32, c: bool, p: P) void {
                let w = a as u8              // <- T012
                let x = a as u32             // <- T012
                let y = b as i32             // <- T012
                let z = c as i32
                let z2 = 1.5 as i32          // <- T012
                let z3 = a as f32            // <- T012
                let v = p as i32             // <- T012
                let u = 300 as u8            // <- T004
                let t = 1 as bool            // <- T012
            }
            """)


class LinearPlaceTests(SemaTestCase):
    def test_l007_whole_module_is_the_defining_module(self):
        # Decisions D-087 (superseding D-011): any fn of the defining module
        # may take its linear types apart, not only their associated fns.
        # L007 across modules: tests/unit/test_modules.py.
        self.ok(PRELUDE + """
            const Pair = linear struct {
                t: Ticket,
                n: u32,
                fn split(self: Self) Ticket {
                    let Pair { t, n: _ } = self
                    t
                }
                fn first(self: Self) Ticket { self.t }
            }
            fn outside(t: Ticket, p: Pair) u32 {
                let Ticket { id } = t
                let n = p.n
                let t2 = p.t
                id +% n
            }
            """)

    def test_l011(self):
        self.expect(PRELUDE + """
            const Box = struct {
                t: Ticket,
                fn get(self: &Self) u32 { self.t.peek() }
            }
            fn f(r: &Ticket, b: Box, m: &mut Ticket) u32 {
                let t = *r                         // <- L011
                let x = b.t.redeem()               // <- L011
                let y = r.redeem()                 // <- L011
                let z = r.peek()
                let w = r.id
                x
            }
            fn g(m: &mut &mut i32) void {
                let inner = *m                     // <- L011
            }
            """)

    def test_d026_linear_through_refs_and_temporaries(self):
        self.expect(PRELUDE + """
            const Holder = struct {
                t: Ticket,
                fn replace(self: &mut Self, t: Ticket) void {
                    self.t = t                     // <- L005
                }
            }
            fn f() u32 {
                let r = &Ticket.new(1)             // <- L006
                let a = Ticket.new(2).peek()       // <- L006
                let b = Ticket.new(3).id           // <- L006
                Ticket.new(4).redeem()
            }
            """)


class UnsupportedTests(SemaTestCase):
    def test_later_phase_constructs_t015(self):
        self.expect("""
            import std.net                               // <- N009
            const E = enum { A, B }
            fn f(x: i32) void {
                let a = match x { _ => 1 }
                inline for i in 0..3 { }
                let c = fn || () void { }
                defer { }
                let d = comptime { 1 }
                let k = @This()                          // <- N001
                let p = E.A
                let q: ?i32 = null                       // <- T001
                let r = x?                               // <- T007
                let u = try x                            // <- T007
                let v = 0..3                             // <- T015
                let w: !i32 = 0                          // <- T015
                comptime if true { }
                @compile_error("no")                     // <- C011
            }
            fn g(comptime T: type, x: i32) void { }
            """)

    def test_comptime_constructs_of_later_slices(self):
        # Phase 4a's constructs -- `comptime { }`, comptime value parameters,
        # the comptime allocator builtins -- check (decisions D-137, D-142);
        # since phase 4c so do `comptime if` / `comptime for` (D-155,
        # D-156), since 4d `@embed_file` (here of a missing file: C004,
        # D-163), since 4f `@compile_error_at` -- comptime code only, so
        # C008 in run-time code (D-188).
        self.expect("""
            fn zeros(comptime n: usize) [n]u8 { [0] ** n }
            fn f() void {
                let a = comptime { 1 +% 2 }
                let z = zeros(3)
                comptime for i in 0..3 { }
                let e = @embed_file("no_such_embedded_file.txt")   // <- C004
                @compile_error_at(e, "m")                // <- C008
            }
            """)

    def test_no_exceptions_on_odd_programs(self):
        # Robustness: none of these may raise a Python exception.
        programs = [
            "fn f() void { let x = y.z.w() }\n",
            "fn f() void { let x = Nope { a: 1 } }\n",
            "const A = B\nconst B = A\nfn f(x: A) void {}\n",
            "fn f() void { let Unknown { a } = 5 }\n",
            "fn f() void { while true { let x = break } }\n",
            "fn f() i32 { if true { return } else { 1 } }\n",
            "fn f() void { let x = &&5 }\n",
            "fn f() void { (1 +% 2) = 3 }\n",
            "const S = struct { fn f(self: &&Self) void {} }\nfn g(s: S) void { s.f() }\n",
            "fn f() void { let a = -(-(-5)) let b = ~~1 }\n",
            "fn f(a: u8) void { a += 1 a <<= 1 }\n",
            "fn f() void { let x: never = loop {} }\n",
            "test \"t\" { }\n",
            "comptime { }\n",
        ]
        for text in programs:
            src = SourceFile("odd.charmi", text)
            diags = Diagnostics()
            module = parser.parse(src, diags)
            if diags.has_errors:
                continue  # did not parse; nothing for sema to check
            scope = resolve.resolve(module, diags)
            prog = sema.check(module, scope, diags)
            self.assertIsInstance(prog, hir.HProgram, text)

    def test_spec_code_blocks_never_crash(self):
        """Every code block of docs/spec.md that parses goes through sema without
        a Python exception (later-phase constructs are T015, not crashes)."""
        here = os.path.dirname(os.path.abspath(__file__))
        spec_path = os.path.join(here, "..", "..", "docs", "spec.md")
        with open(spec_path, encoding="utf-8") as fh:
            lines = fh.read().split("\n")
        blocks = []
        i = 0
        while i < len(lines):
            if lines[i].strip() == "```":
                j = i + 1
                body = []
                while j < len(lines) and not lines[j].startswith("```"):
                    body.append(lines[j])
                    j += 1
                blocks.append((i + 1, "\n".join(body) + "\n"))
                i = j + 1
            else:
                i += 1
        checked = 0
        for line, text in blocks:
            diags = Diagnostics()
            module = parser.parse(SourceFile(f"spec.md@{line}", text), diags)
            if diags.has_errors:
                continue
            scope = resolve.resolve(module, diags)
            sema.check(module, scope, diags)
            checked += 1
        self.assertGreaterEqual(checked, 5)

    def test_unknown_type_path_root_is_n001(self):
        self.expect("""
            fn f(s: net.TcpStream) void {}    // <- N001
            """)


class InvariantTests(SemaTestCase):
    def test_hir_invariants_on_full_program(self):
        prog = self.ok(PRELUDE + """
            extern "c" {
                fn puts(s: *u8) i32
                fn printf(fmt: *u8, ...) i32
            }
            const Counter = struct {
                n: u64,
                fn new() Self { Self { n: 0 } }
                fn bump(self: &mut Self) void { self.n = self.n +% 1 }
                fn get(self: &Self) u64 { self.n }
            }
            fn fib(n: u32) u64 {
                var a: u64 = 0
                var b: u64 = 1
                var i: u32 = 0
                while i < n {
                    let t = a +% b
                    a = b
                    b = t
                    i = i +% 1
                }
                a
            }
            fn pick(flag: bool) u32 {
                let t = Ticket.new(1)
                if flag { t.redeem() } else { Ticket.redeem(t) }
            }
            pub fn main() i32 {
                var c = Counter.new()
                c.bump()
                let r = &mut c
                r.bump()
                let v = loop {
                    if c.get() > 5 { break c.get() }
                    c.bump()
                }
                unsafe {
                    puts("Hello, Charmi!".ptr)
                    printf("%llu %u\\n".ptr, fib(10), pick(true))
                }
                if v == 6 { 0 } else { 1 }
            }
            """)
        for f in prog.functions:
            ids = [loc.id for loc in f.locals]
            self.assertEqual(ids, list(range(len(ids))), f.name)
            for x in iter_exprs(f.body):
                self.assertIsNotNone(x.ty)
                self.assertIsNotNone(x.span)



# ---------------------------------------------------------------------------
# Untaken `comptime if` branches: name resolution only (phase 4i, D-208)


class UntakenBranchTests(SemaTestCase):
    def test_resolved_positions(self):
        # Every position that names something: values, calls, annotations,
        # casts, struct-literal types and values, array lengths, generic
        # arguments, patterns' paths, closure captures and parameter types,
        # `dyn` interfaces, `quote` splices, builtins, `Self`, `@This()`.
        self.expect("""
            const Point = struct { x: i32 }
            const Get = interface { fn get(self: &Self) u32 }
            fn mk(comptime T: type) type { struct { v: T } }
            fn f(n: i32) i32 {
                comptime if false {
                    let a = nope1                                   // <- N001
                    let b = nope2(n)                                // <- N001
                    let c: Nope3 = 1                                // <- N001
                    let d = n as Nope4                              // <- N001
                    let e = Nope5 { x: 1 }                          // <- N001
                    let g = Point { x: nope6 }                      // <- N001
                    let h: [nope7]u8 = [0]                          // <- N001
                    let i: mk(Nope8) = 0                            // <- N001
                    match n { 1 => nope9, _ => 0 }                  // <- N001
                    let cl = fn |nope10| (x: Nope11) i32 { x }      // <- N001 N001
                    let v: dyn &Nope12 = 0                          // <- N001
                    let q = quote { $nope13 }                       // <- N001
                    let r = @nope14()                               // <- N001
                    let s = Self                                    // <- N001
                    let t = @This()                                 // <- N001
                    let u: ?Nope15 = None                           // <- N001
                    let w: (u8, Nope16) = (1, 2)                    // <- N001
                    let z: fn(Nope17) u8 = 0                        // <- N001
                    0
                } else { n }
            }
            """)

    def test_unresolved_positions(self):
        # What depends on types is not resolved: members after a value or a
        # type, method names, struct-literal field names, `.Variant`
        # shorthands; nor are raw arguments, `quote` tokens, type errors,
        # `@compile_error`, unsupported features or `@embed_file`.
        self.ok("""
            const Point = struct { x: i32 }
            const Color = enum { Red, Blue }
            fn mac(comptime t: Tokens) Tokens { t }
            fn f(n: i32, p: Point) i32 {
                comptime if false {
                    let a = p.no_field +% Point.no_assoc +% n.no_method()
                    let b = Point { no_field: 1 }
                    let c: Color = .NoVariant
                    let d = mac({ totally unknown tokens })
                    let d2 = mac { field: unknown_value }
                    let e = quote { unknown_token_name }
                    let g: u8 = "a string"
                    let h = @embed_file("no/such/file.txt")
                    match c { .NoSuch => 1, Color.Other => 2, _ => 3 }
                    @compile_error("not evaluated")
                } else { n }
            }
            pub fn main() i32 { f(1, Point { x: 2 }) }
            """)

    def test_branch_scopes(self):
        # A name bound in the branch resolves inside it; one bound only in
        # the other branch or after its block does not.
        self.expect("""
            fn f(comptime c: bool, n: i32) i32 {
                comptime if c {
                    let only_then = 1
                    only_then
                } else {
                    let x = 1
                    var y = x
                    const K = y
                    for i in 0..3 { y = y +% i +% K }
                    match y { v => v +% x }
                    let cl = fn |x| (k: i32) i32 { k +% x }
                    { let inner = 2 }
                    let z = inner                                   // <- N001
                    only_then                                       // <- N001
                }
            }
            pub fn main() i32 { f(true, 1) }
            """)

    def test_wrong_kinds(self):
        self.expect("""
            import std.meta
            fn g() i32 { 1 }
            fn f(comptime c: bool, n: i32) i32 {
                comptime if c { n } else {
                    let a: n = 1                                    // <- N005
                    let b: g = 1                                    // <- N005
                    let m = meta                                    // <- N014
                    let t: meta = 1                                 // <- N014
                    0
                }
            }
            pub fn main() i32 { f(true, 1) }
            """)

    def test_builtin_names_and_shadowing(self):
        self.ok("""
            const Point = struct {
                x: i32,
                pub fn get(self: &Point) i32 {
                    comptime if false {
                        let a: Self = Self { x: 1 }
                        let b = @This()
                        let r: Range(u8, 0, 4) = 1
                        let o: ?u8 = None
                        let e = Err(error.Bad)
                        let f: Field = u8.fields[0]
                        let k: Tokens = quote { x }
                        self.x
                    } else { self.x }
                }
            }
            pub fn main() i32 { (Point { x: 1 }).get() }
            """)

    def test_once_with_no_instance_or_iteration_notes(self):
        _, _, _, diags = run_front("""
            fn width(comptime T: type) usize {
                comptime if T.size != 0 { T.size } else { gone }
            }
            fn each(comptime T: type) usize {
                var n: usize = 0
                comptime for f in T.fields {
                    comptime if false { n = typo } else { n = n +% 1 }
                }
                n
            }
            const P = struct { a: u8, b: u8, c: u8 }
            pub fn main() i32 {
                (width(u8) +% width(u16) +% width(u32) +% each(P)).truncate(i32)
            }
            """)
        errs = [d for d in diags.items if d.severity == "error"]
        self.assertEqual([(d.code, d.span.line) for d in errs], [("N001", 3), ("N001", 8)], diags.render("short"))
        for d in errs:
            for n in d.notes:
                self.assertNotIn("in the instance", n)
                self.assertNotIn("in the `comptime for` iteration", n)

    def test_nothing_is_declared_instantiated_or_read(self):
        # Resolving a name never instantiates it, evaluates it or reads a
        # file: no instance, no build input.
        _, _, prog, diags = run_front("""
            fn gen(comptime T: type) T { 0 }
            fn f() i32 {
                comptime if false {
                    let a = gen(u64)
                    let b = @embed_file("nothing.txt")
                    a
                } else { 1 }
            }
            pub fn main() i32 { f() }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        self.assertEqual([x.name for x in prog.functions if x.instance_text != ""], [])
        self.assertEqual(prog.embedded_files, [])

    def test_linearity_stays_untouched(self):
        # `comptime if false { t.redeem() }` still leaves `t` live (L001 is
        # the CIR checker's; sema reports nothing for the branch).
        _, _, prog, diags = run_front(PRELUDE + """
            fn f() u32 {
                let t = Ticket.new(1)
                comptime if false { t.redeem() } else { 0 }
            }
            pub fn main() i32 { f().truncate(i32) }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))

    def test_uses_are_recorded_for_tools(self):
        _, _, prog, diags = run_front("""
            const LIMIT: u32 = 3
            fn f(n: u32) u32 {
                comptime if false {
                    let k = n +% LIMIT
                    k
                } else { n }
            }
            pub fn main() i32 { f(1).truncate(i32) }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        got = []
        for span, target, def_span in prog.untaken_uses:
            got.append((span.line, type(target).__name__, def_span.line if def_span is not None else 0))
        self.assertEqual(got, [(5, "HLocal", 3), (5, "ConstSymbol", 2), (5, "UntakenLocal", 5),
                               (6, "UntakenLocal", 5)])

    def test_type_position_branches(self):
        # 4c's type-position `comptime if` (D-161): the untaken branch's
        # value is a type, so an unknown name there is "cannot find type".
        _, _, _, diags = run_front("""
            const S = struct {
                v: comptime if true { u8 } else { NopeField },
            }
            fn f(comptime T: type) comptime if T.linear { NopeRet } else { u32 } {
                let x: comptime if false { NopeLocal } else comptime if true { u8 } else { NopeToo } = 1
                x as u32
            }
            pub fn main() i32 {
                let s = S { v: 1 }
                (f(u8) +% s.v as u32).truncate(i32)
            }
            """)
        got = sorted((d.code, d.span.line, d.message) for d in diags.items)
        self.assertEqual(got, [("N001", 3, "cannot find type `NopeField` in this scope"),
                               ("N001", 5, "cannot find type `NopeRet` in this scope"),
                               ("N001", 6, "cannot find type `NopeLocal` in this scope"),
                               ("N001", 6, "cannot find type `NopeToo` in this scope")], diags.render("short"))

    def test_macro_statements_may_declare_names(self):
        # A statement that may be a macro call is not expanded in an untaken
        # branch: a name it may declare is no N001 for the rest of its block
        # (also in nested blocks), but before it, after a plain call and once
        # its block has ended it is (phase 4i review, D-208).
        self.expect("""
            import std.meta
            fn declare(comptime name: Tokens, comptime v: Ast(.Expr)) Tokens { quote { let $name: i32 = $v } }
            fn make_made() Tokens {
                let t = std.meta.ident("made")
                quote { let $t: i32 = 5 }
            }
            fn plain(x: i32) i32 { x }
            const Gen = struct {
                pub fn mac() Tokens { quote { let g: i32 = 1 } }
                pub fn run(comptime T: type) i32 {
                    comptime if false { Self.mac()  g } else { 0 }
                    comptime if false { T.mac()  t_made } else { 0 }
                    comptime if false { Gen.mac()  g2 } else { 0 }
                }
            }
            fn f(n: i32) i32 {
                comptime if false {
                    let a = before                                  // <- N001
                    declare({ ten }, { 10 })
                    let b = ten +% maybe
                    { let c = ten +% inside }
                    let t: MaybeType = 1
                }
                comptime if false { make_made()  made }
                comptime if false {
                    { make_made() }
                    let d = made                                    // <- N001
                    plain(1)
                    let e = after_plain                             // <- N001
                }
                comptime if false { ten }                           // <- N001
                n
            }
            pub fn main() i32 { f(1) +% Gen.run(Gen) }
            """)

    def test_failed_macro_expansion_hides_its_names(self):
        # The pre-check cannot expand a macro that reads `T.fields`; the
        # names its code would declare are missing, so the branches it then
        # resolves report no N001 for them (``LocalScope.macro_failed``).
        self.ok("""
            import std.meta
            fn declare_first(comptime T: type) Tokens {
                let t = std.meta.ident(T.fields[0].name)
                quote { let $t: usize = 5 }
            }
            pub fn first(comptime T: type) usize {
                declare_first(T)
                comptime if T.size == 1 { a } else { 0 }
            }
            const One = struct { a: u8 }
            pub fn main() i32 { first(One).truncate(i32) }
            """)

    def test_struct_shaped_macro_calls_through_types(self):
        # `Gen.mac { .. }`, `Self.mac { .. }`, `T.mac { .. }`: members of
        # types, so the group may be a macro's and stays tokens; a nested
        # type's struct literal `Outer.Inner { .. }` is still code.
        self.expect("""
            const Gen = struct {
                pub const Inner = struct { x: i32 }
                pub fn mac(comptime t: Tokens) usize { 1 }
                pub fn run(comptime T: type) usize {
                    comptime if false {
                        let a = Self.mac { a: nope1 }
                        let b = Gen.mac { a: nope2 }
                        let c = T.mac { a: nope3 }
                        let d = Gen.Inner { x: nope4 }              // <- N001
                        0
                    } else { 0 }
                }
            }
            pub fn main() i32 { Gen.run(Gen).truncate(i32) }
            """)

    def test_pipeline_topic_members(self):
        self.ok("""
            const Rect = struct { w: u32, h: u32 }
            pub fn area(comptime T: type, r: Rect, s: []u8) u32 {
                comptime if T.size != 0 { (r |> _.w *% _.h) +% (s |> _.len).truncate(u32) } else { 0 }
            }
            pub fn main() i32 {
                let r = Rect { w: 3, h: 4 }
                comptime if false { let b = r |> _.w *% _.h }
                area(u8, r, "ab").truncate(i32)
            }
            """)

    def test_codes_match_a_taken_branch(self):
        _, _, _, diags = run_front("""
            const SIZE = 4
            fn F(comptime b: bool) type {
                comptime if b { u8 } else {
                    const N = struct { next: ?*N }
                    N
                }
            }
            fn f(a: bool, o: ?u32) u32 {
                comptime if false {
                    let neg = !a
                    match o { Thing(x) => x, None => 0 }
                    let y: SIZE = 3
                    0
                } else { 0 }
            }
            pub fn main() i32 {
                let t: F(true) = 1
                f(true, None).truncate(i32)
            }
            """)
        got = sorted((d.code, d.span.line, d.message) for d in diags.items)
        self.assertEqual(got, [("N005", 5, "expected a type, found local variable `N`"),
                               ("N005", 13, "expected a type, found constant `SIZE`"),
                               ("N006", 11, "expected a value, found the error-union type `!a`"),
                               ("T016", 12, "`Thing` is not an enum variant")], diags.render("short"))

    def test_one_diagnostic_per_place(self):
        # A branch one instance takes and another does not: one diagnostic
        # per place, whatever the codes; distinct names a macro's template
        # holds share the call's span but are distinct places.
        _, _, _, diags = run_front("""
            fn variant(comptime b: bool, o: ?u32) u32 {
                comptime if b { match o { Thing(x) => x, None => 0 } } else { 0 }
            }
            fn names(comptime e: Ast(.Expr)) Tokens {
                quote { comptime if false { nope_a +% nope_b +% $e } else { $e } }
            }
            fn names_taken(comptime e: Ast(.Expr)) Tokens {
                quote { comptime if true { nope_a +% nope_b +% $e } else { $e } }
            }
            pub fn main() i32 {
                let ok = 1
                let a = names({ ok })
                let b = names_taken({ ok })
                (variant(false, None) +% variant(true, None)).truncate(i32) +% a +% b
            }
            """)
        got = sorted((d.code, d.span.line, d.message) for d in diags.items)
        self.assertEqual(got, [("N001", 13, "cannot find value `nope_a` in this scope"),
                               ("N001", 13, "cannot find value `nope_b` in this scope"),
                               ("N001", 14, "cannot find value `nope_a` in this scope"),
                               ("N001", 14, "cannot find value `nope_b` in this scope"),
                               ("T016", 3, "`Thing` is not an enum variant")], diags.render("short"))

    def test_uses_another_instance_checks(self):
        # `HProgram.untaken_checked`: the uses in a branch that another
        # instance takes (and type-checks), for tools.
        _, _, prog, diags = run_front("""
            fn helper(x: u32) u32 { x }
            fn pick(comptime n: u32) u32 {
                comptime if n == 0 { helper(1) } else { n }
            }
            fn other(comptime n: u32) u32 {
                comptime if n == 0 { helper(2) } else { n }
            }
            pub fn main() i32 { (pick(1) +% pick(0) +% other(1)).truncate(i32) }
            """)
        self.assertFalse(diags.has_errors, diags.render("short"))
        def text(sp):
            return (sp.line, sp.file.text[sp.start:sp.end])
        # `helper` in `pick(1)` and `n` in `pick(0)` are checked by the other
        # instance; `helper` in `other` is checked by none.
        self.assertEqual(sorted(text(sp) for sp, _t, _d in prog.untaken_uses),
                         [(4, "helper"), (4, "n"), (7, "helper")])
        self.assertEqual(sorted(text(sp) for sp in prog.untaken_checked), [(4, "helper"), (4, "n")])

    def test_empty_comptime_for_and_unknown_iterables(self):
        self.expect("""
            const E = struct {}
            pub fn walk(comptime T: type) usize {
                var n: usize = 0
                comptime for f in T.fields { n = n +% f.offset +% missing }     // <- N001
                n
            }
            pub fn main() i32 { walk(E).truncate(i32) }
            """)



class TestBlockTests(SemaTestCase):
    """Phase 5a (spec 7.5; decisions D-211): a checked `test` is a
    parameterless `!void` function named `test "name"`, linked as
    `charmi:test:<module>:<k>`, never `pub`; no tail (or a `void` one) is
    `Ok({})`; tests are checked only in a test-root module."""

    def check_tests(self, text: str):
        src = SourceFile("tb.charmi", textwrap.dedent(text))
        diags = Diagnostics()
        module = parser.parse(src, diags)
        scope = resolve.resolve(module, diags)
        prog = sema.check(module, scope, diags, None, sema.TestMode([scope], False))
        return prog, diags

    def test_function_shape(self):
        prog, diags = self.check_tests("""\
            test "first" {}
            test "with \\"quotes\\"" {
                let x: u32 = 1
                if x > 1 { return Err(error.Big) }
            }
            """)
        self.assertEqual(diags.items, [], diags.render("short"))
        tests = [f for f in prog.functions if f.test_name != ""]
        self.assertEqual([(f.name, f.symbol, f.is_pub, f.params) for f in tests],
                         [('test "first"', "charmi:test:tb:0", False, []),
                          ('test "with \\"quotes\\""', "charmi:test:tb:1", False, [])])
        self.assertEqual(str(tests[1].ret), 'test "with \\"quotes\\"".Error { Big }!void')
        # The implied `Ok({})` is the body's tail.
        body = tests[0].body
        self.assertIsInstance(body.tail, hir.HMakeEnum)
        self.assertEqual(body.tail.variant, T.OK_VARIANT)
        self.assertEqual(HirValidator().program(prog), [])

    def test_not_checked_without_test_mode(self):
        _, _, prog, diags = run_front('test "t" { let x: u32 = missing }\n')
        self.assertEqual(diags.items, [])
        self.assertEqual([f for f in prog.functions if f.test_name != ""], [])
        _, diags = self.check_tests('test "t" { let x: u32 = missing }\n')
        self.assertEqual([d.code for d in diags.items], ["N001"])


if __name__ == "__main__":
    unittest.main()


class AnonTupleTypeOfTests(SemaTestCase):
    """Phase 5e (decisions D-248, D-249): `.{...}` and `@type_of`."""

    def test_anon_tuple_is_a_tuple_literal(self):
        prog = self.ok("""
            fn f() u32 {
                let t = .{1u8, 2u32}
                let one = .{3u16}
                let v = .{}
                let _ = v
                let p: (u8, u32) = .{4, 5}
                t.1 + p.1 + (one.0 as u32)
            }
        """)
        f = self.fn(prog, "f")
        self.assertIsInstance(self.let_init(f, "t").ty, T.TupleType)
        self.assertEqual(self.let_init(f, "v").ty, T.VOID)

    def test_anon_tuple_mismatch(self):
        self.expect("""
            fn f() void {
                let x: u32 = .{1, 2}    // <- T001
                let _ = x
            }
        """)

    def test_type_of_in_type_positions(self):
        prog = self.ok("""
            fn size(comptime T: type) usize { T.size }
            fn f() usize {
                let a: u16 = 1
                let b: @type_of(a) = 2
                let _ = b
                size(@type_of(.{a, a}))
            }
        """)
        f = self.fn(prog, "f")
        self.assertEqual(str(self.let_init(f, "b").ty), "u16")

    def test_type_of_at_run_time_is_c008(self):
        self.expect("""
            fn f() void {
                let a: u16 = 1
                let _ = a
                let t = @type_of(a)    // <- C008
            }
        """)
