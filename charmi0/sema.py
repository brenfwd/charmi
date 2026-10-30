"""Type checking: ``ast.Module`` + ``resolve.ModuleScope`` -> ``hir.HProgram``.

Checkpoint-1 scope (spec 10): integers, bool, void, never, structs (free and
linear) with associated fns and methods, ``let``/``var``, ``if``/``else``
expressions, ``while``, ``loop``/``break``, ``return``, wrapping arithmetic,
comparisons and bitwise ops, ``extern "c"`` functions (variadic too),
``unsafe`` blocks/fns, integer ``const`` items.  Phase 2a adds every integer
width, ``f32``/``f64`` (D-056), typed char/byte literals (D-062), tuples
(D-059), fixed arrays with constant indexing (D-057), slices ``[]T`` (D-058),
string literals as ``&[N]u8`` (D-055), raw pointers ``*T``/``*mut T``/``?*T``
with ``null`` and ``p.add(n)`` (D-060), and ``@bit_cast`` (D-061).  Phase
2b adds enums, the built-in ``?T`` / ``E!T`` and their variants (D-067),
``match`` with exhaustiveness and reachability checks via ``patterns.py``
and refutable-``let`` rejection (D-068), by-reference matching (D-069),
the linearity rules of patterns that sema owns (L007, L011; D-070), the
``?`` / ``try`` desugaring (D-071) and the no-panic helpers ``get``,
``slice``, ``try_from``, ``truncate``, ``checked_*`` (D-072).  Phase 2c
adds ``for`` over integer ranges (D-079), arrays, slices and
``xs.enumerate()`` (D-080), and ``defer`` with its L010 / T024 rules
(D-081) and T025 (D-082).  Phase 2d checks every module of the program
(``scope.graph``) as one unit with a current module (D-085): qualified
access ``util.x`` in every name position, ``pub`` visibility of items and
fields (N007, N008, read-only fields of foreign linear structs, D-086),
modules are no values or types (N010), and L007 across modules with ``pub
destructure`` (D-087).  Phase 2e adds ``fn`` types and function values with
indirect calls (D-090), closures with explicit captures, closure-converted
into a struct value plus a call function (D-091), linear closures and L009
(D-092), borrow captures (D-093), calls of values with a ``call`` method
(D-094) and the ``map`` / ``map_err`` helpers (D-095).  Phase 2.3 adds
pipelines ``lhs |> rhs`` with the topic ``_`` (``check_pipeline``,
``topic_ref``; T033-T035, D-133; N015, borrowed literal topics and topics
in types, D-134).
Phase 4f (decisions D-180..D-190) reads raw ``{ ... }`` arguments per
parameter (``check_raw_group``; those of code no phase checks at the end,
``check_unread_groups``), expands macro calls where run-time code, module
level, a type or a brace-argument constant splices them
(``Checker.expand_call`` and its callers), keeps their names hygienic
(``scope_entry``, ``resolve.hkey``, ``lookup_hygienic``, ``self_owner``,
``topic_of``) and tracks the `unsafe` they make (``macro_origin``).
Phase 4g (decisions D-191..D-198) adds interfaces: ``create_interface``
and its member table (C005 at the interface), structural satisfaction
(``satisfies``, C005 where it is required), ``comptime W: I`` constraints
whose bodies are checked once at the definition (``definition_check_fn``,
C006 for a non-member), default methods instantiated per type
(``default_instance``), ``I.m(x)`` (``check_iface_call``) and
``T.satisfies(I)`` (``check_reflect_satisfies``).
Every other construct is reported as T015 rather than crashing.

Structure:

* ``Checker`` owns module-level state: const evaluation (struct type
  creation, integer folding), the type evaluator, function/extern
  signatures, and the final ``HProgram``.
* ``BodyChecker`` checks one function body (or one const initializer in
  "const mode") and produces typed HIR, honouring the invariants listed in
  ``hir.py``.

Recovery: an expression that failed to check gets the type ``ERR``; every
rule silently accepts ``ERR`` so one mistake produces one diagnostic.  ``ERR``
never reaches lowering because lowering only runs when sema reported nothing.

Gap-filling rules are recorded in docs/decisions.md (D-003..D-006, D-008,
D-009, D-011, D-013..D-016, D-019, D-020, D-023..D-028).
"""

from __future__ import annotations

import math
import os
import struct
import sys
from fractions import Fraction

from . import ast
from . import comptime as CT
from . import embed as EM
from . import hir
from . import macros as MC
from . import patterns as PM
from . import reflect as RF
from . import resolve as R
from . import parser as PR
from . import types as T
from .lexer import LexError, Token
from .diagnostics import (MAX_INSTANCE_NOTES, Diagnostics, Label, Span, drop_errors_since, drop_precheck_errors,
                          instance_key, note_instance_errors, precheck_errors)


# ---------------------------------------------------------------------------
# Error type


class ErrorType(T.Type):
    """Type of an expression that already produced a diagnostic."""

    def __str__(self) -> str:
        return "<error>"

    def __repr__(self) -> str:
        return "<type error>"


ERR = ErrorType()


class NullType(T.Type):
    """Type of ``null`` until it is coerced to a nullable raw pointer type
    (decisions D-060).  Never leaves sema."""

    def __str__(self) -> str:
        return "null"

    def __repr__(self) -> str:
        return "<type null>"


NULL_T = NullType()


def str_lit_type(n: int) -> T.Type:
    """``&[N]u8``: the type of a string literal of ``n`` bytes (D-055)."""
    return T.RefType(T.ArrayType(T.U8, n), False)


def is_err(t: T.Type | None) -> bool:
    return isinstance(t, ErrorType)


def is_never(t: T.Type | None) -> bool:
    return isinstance(t, T.NeverType)


def is_void(t: T.Type | None) -> bool:
    return isinstance(t, T.VoidType)


def is_comptime_int(t: T.Type | None) -> bool:
    return isinstance(t, T.ComptimeIntType)


def is_int(t: T.Type | None) -> bool:
    return isinstance(t, T.IntType)


# `[]u8` (phase 4e: `tok.text`, `to_text()`).
BYTES = T.SliceType(T.U8, False)


def is_byte_string(t: T.Type | None) -> bool:
    """``[]u8`` or ``&[N]u8`` (a string literal)."""
    if isinstance(t, T.SliceType):
        return t.elem == T.U8
    return isinstance(t, T.RefType) and isinstance(t.pointee, T.ArrayType) and t.pointee.elem == T.U8


def slice_elem_type(t: T.Type | None) -> T.Type | None:
    """The element type of a ``[]T``, ``[N]T`` or ``&[N]T`` (what drives a
    `quote` repetition, D-172), else None."""
    if isinstance(t, T.SliceType) or isinstance(t, T.ArrayType):
        return t.elem
    if isinstance(t, T.RefType) and isinstance(t.pointee, T.ArrayType):
        return t.pointee.elem
    return None


def collect_splice_roots(parts: list, out: list[ast.Name]) -> None:
    """The root names of the splices of a `quote` template (``fields`` of
    ``$fields.name``), each once, in order -- also inside groups and
    nested repetitions."""
    for p in parts:
        if isinstance(p, ast.QuoteSplice):
            r = p.expr
            while isinstance(r, ast.Field):
                r = r.base
            if isinstance(r, ast.Name):
                dup = False
                for o in out:
                    if o.ident == r.ident:
                        dup = True
                if not dup:
                    out.append(r)
        elif isinstance(p, ast.QuoteGroup) or isinstance(p, ast.QuoteRepeat):
            collect_splice_roots(p.parts, out)


def is_comptime_float(t: T.Type | None) -> bool:
    return isinstance(t, T.ComptimeFloatType)


def is_float(t: T.Type | None) -> bool:
    return isinstance(t, T.FloatType)


def is_null(t: T.Type | None) -> bool:
    return isinstance(t, NullType)


def is_raw_ptr(t: T.Type | None) -> bool:
    return isinstance(t, T.RawPtrType)


def unparen(e: ast.Expr) -> ast.Expr:
    while isinstance(e, ast.Paren):
        e = e.inner
    return e


def kw_span(span: Span, length: int) -> Span:
    """The keyword at the start of ``span`` (``if``/``while``/``loop``).  A
    macro-made node's span is the call's, with its expansion link (phase
    4f, decisions D-184): kept whole."""
    if span.expansion is not None:
        return span
    end = span.start + length
    if end > span.end:
        end = span.end
    return Span(span.file, span.start, end)


# ---------------------------------------------------------------------------
# Integer folding helpers


# Shared with the comptime interpreter, so check-time folding and evaluation
# cannot disagree (phase 4a).
wrap_int = CT.wrap_int
trunc_div = CT.trunc_div
trunc_rem = CT.trunc_rem
fold_int_op = CT.fold_int_op


def range_text(ty: T.IntType) -> str:
    return f"{ty.min}..={ty.max}"


# ---------------------------------------------------------------------------
# Float folding helpers (decisions D-056: comptime floats are f64 in charmi0)


round_f32 = CT.round_f32
f32_from_bits = CT.f32_from_bits
f32_bits = CT.f32_bits
round_float = CT.round_float
fold_float = CT.fold_float


F32_MAX_BITS = 0x7F7FFFFF
# Values at or above this magnitude round to infinity in f32: the midpoint
# between the largest f32 and 2**128 (ties go to the even infinity).
F32_OVERFLOW = (1 << 128) - (1 << 103)


def decimal_to_f32(text: str) -> float:
    """The decimal literal ``text`` rounded once, exactly, to the nearest
    f32 (ties to even); +-inf beyond the f32 range.  Rounding through f64
    first (``round_f32(float(text))``) can be off by one ulp when the f64
    value lands on an f32 midpoint (decisions D-056)."""
    q = Fraction(text)
    neg = q < 0
    if neg:
        q = -q
    if q >= F32_OVERFLOW:
        r = math.inf
    else:
        a = round_f32(float(q))  # within one f32 ulp of the answer
        if math.isinf(a):
            a = f32_from_bits(F32_MAX_BITS)
        best = f32_bits(a)
        best_d = abs(Fraction(a) - q)
        for nb in (best - 1, best + 1):
            if nb < 0 or nb > F32_MAX_BITS:
                continue
            d = abs(Fraction(f32_from_bits(nb)) - q)
            if d < best_d or (d == best_d and nb % 2 == 0):
                best = nb
                best_d = d
        r = f32_from_bits(best)
    if neg:
        return -r
    return r


def float_text(v: float) -> str:
    return repr(v)


def int_exact_in_float(v: int, ty: T.FloatType) -> bool:
    """True if the integer ``v`` is exactly representable in ``ty``."""
    try:
        f = float(v)
    except OverflowError:
        return False
    if math.isinf(f) or f != v:
        return False
    if ty.bits == 32:
        return round_f32(f) == v
    return True


def int_to_float_lossless(src: T.IntType, dst: T.FloatType) -> bool:
    """Every value of ``src`` is exactly representable in ``dst`` (24-bit
    f32 / 53-bit f64 significand; decisions D-056)."""
    mant = 53
    if dst.bits == 32:
        mant = 24
    magnitude = src.bits
    if src.signed:
        magnitude = src.bits - 1
    return magnitude <= mant


def char_text(v: int) -> str:
    if 0x20 <= v < 0x7F:
        return f"'{chr(v)}'"
    return f"U+{v:04X}"


def char_lit_help(h: hir.HIntLit, target: T.Type) -> str:
    """Help for a char/byte literal used at another integer type: they are
    typed constants with no implicit conversion (spec 2, 3.4; D-062)."""
    if h.ty == T.U8:
        return f"byte literals are `u8` (spec 2): convert it with `as {target}` (decisions D-062)"
    if target == T.U8 and 0x20 <= h.value < 0x7F:
        return (f"char literals are `u32` (spec 2): write the byte literal `b{char_text(h.value)}`, "
                f"or convert with `as u8` (decisions D-062)")
    return f"char literals are `u32` (spec 2): convert it with `as {target}` (decisions D-062)"


def eq_comparable(t: T.Type) -> bool:
    """Types `==`/`!=` accept: integers, floats, bool, raw pointers, and
    tuples of those (decisions D-025, D-056, D-059, D-060)."""
    if isinstance(t, (T.IntType, T.FloatType, T.BoolType, T.RawPtrType)):
        return True
    if isinstance(t, T.TupleType):
        for e in t.elems:
            if not eq_comparable(e):
                return False
        return True
    return False


def unsigned_of_size(size: int) -> T.Type | None:
    for t in (T.U8, T.U16, T.U32, T.U64, T.U128):
        if T.size_of(t) == size:
            return t
    return None


def lossless_widening(src: T.IntType, dst: T.IntType) -> bool:
    """decisions D-025: lossless integer conversions only."""
    if src.signed == dst.signed:
        return dst.bits >= src.bits
    if not src.signed and dst.signed:
        return dst.bits > src.bits
    return False


def is_literal(h: hir.HExpr) -> bool:
    return isinstance(h, (hir.HIntLit, hir.HBoolLit, hir.HStrLit, hir.HVoidLit, hir.HFloatLit,
                          hir.HNullLit))


def diverges(h: hir.HExpr) -> bool:
    if is_never(h.ty):
        return True
    if isinstance(h, hir.HCoerce) and h.kind == "never":
        return True
    return False


def always_diverges(h: hir.HExpr) -> bool:
    """True if evaluating ``h`` never completes: it has type `never`, or an
    operand that is always evaluated diverges (``f(return 1)``,
    ``(1, break)``, ``x +% return``; decisions D-063).  Short-circuit
    right operands and `if` branches are not always evaluated."""
    if diverges(h):
        return True
    subs: list[hir.HExpr] = []
    if isinstance(h, hir.HCall):
        subs = h.args
    elif isinstance(h, hir.HCallIndirect):
        subs = [h.callee]
        for a in h.args:
            subs.append(a)
    elif isinstance(h, hir.HTupleLit) or isinstance(h, hir.HArrayLit):
        subs = h.elems
    elif isinstance(h, hir.HStructLit):
        subs = h.fields
    elif isinstance(h, hir.HBinary):
        if h.op == "land" or h.op == "lor":
            subs = [h.lhs]
        else:
            subs = [h.lhs, h.rhs]
    elif isinstance(h, hir.HUnary):
        subs = [h.operand]
    elif isinstance(h, (hir.HCast, hir.HCoerce, hir.HBitCast)):
        subs = [h.expr]
    elif isinstance(h, hir.HIndex):
        subs = [h.base, h.index]
    elif isinstance(h, (hir.HField, hir.HDeref, hir.HArrayRepeat)):
        subs = [h.base]
    elif isinstance(h, (hir.HAddrOf, hir.HRawAddr)):
        subs = [h.place]
    elif isinstance(h, hir.HMakeSlice):
        subs = [h.ptr]
    elif isinstance(h, hir.HSubslice):
        subs = [h.base]
        if h.lo is not None:
            subs.append(h.lo)
        if h.hi is not None:
            subs.append(h.hi)
    elif isinstance(h, hir.HMakeEnum):
        if h.payload is not None:
            subs = [h.payload]
    elif isinstance(h, hir.HErrWiden):
        subs = [h.expr]
    elif isinstance(h, hir.HMatch):
        subs = [h.scrutinee]
    elif isinstance(h, hir.HIndexGet):
        subs = [h.base, h.index]
    elif isinstance(h, hir.HSliceGet):
        subs = [h.base, h.lo, h.hi]
    elif isinstance(h, hir.HIntConvert):
        subs = [h.expr]
    elif isinstance(h, hir.HCheckedArith):
        subs = [h.lhs, h.rhs]
    elif isinstance(h, hir.HIntOp):
        subs = h.args
    elif isinstance(h, hir.HIf) or isinstance(h, hir.HWhile):
        subs = [h.cond]
    elif isinstance(h, hir.HFor):
        if h.iterable is not None:
            subs = [h.iterable]
        elif h.lo is not None and h.hi is not None:
            subs = [h.lo, h.hi]
    elif isinstance(h, hir.HBlock):
        for s in h.stmts:
            if stmt_always_diverges(s):
                return True
        if h.tail is not None:
            subs = [h.tail]
    for s in subs:
        if always_diverges(s):
            return True
    return False


def stmt_always_diverges(s: hir.HStmt) -> bool:
    if isinstance(s, hir.HExprStmt):
        return always_diverges(s.expr)
    if isinstance(s, hir.HLet):
        return always_diverges(s.init)
    if isinstance(s, hir.HAssign):
        return always_diverges(s.value) or always_diverges(s.place)
    return False


def by_value_structs(ty: T.Type) -> list[T.Type]:
    """Struct and enum types stored inline in a value of ``ty`` (not behind
    a pointer).  An array's element type counts even for ``[0]T``: its
    layout (the alignment) needs ``T``'s, so ``[0]N`` inside ``N`` is a
    self-containment too (T019, decisions D-153)."""
    if isinstance(ty, T.StructType) or isinstance(ty, T.EnumType):
        return [ty]
    if isinstance(ty, T.TupleType):
        out: list[T.Type] = []
        for e in ty.elems:
            out.extend(by_value_structs(e))
        return out
    if isinstance(ty, T.ArrayType):
        return by_value_structs(ty.elem)
    return []


class Member:
    """A by-value part of a nominal type for the recursion check (T019): a
    struct field or an enum variant payload."""

    def __init__(self, name: str, ty: T.Type, span: Span | None):
        self.name = name
        self.ty = ty
        self.span = span


def nominal_members(t: T.Type) -> list[Member]:
    out: list[Member] = []
    if isinstance(t, T.StructType):
        for f in t.fields:
            out.append(Member(f.name, f.ty, f.span))
    elif isinstance(t, T.EnumType):
        for v in t.variants:
            if v.payload is not None:
                out.append(Member(v.name, v.payload, v.span))
    return out


def is_nominal(t: T.Type | None) -> bool:
    return isinstance(t, T.StructType) or isinstance(t, T.EnumType)


def is_user_nominal(t: T.Type) -> bool:
    """A struct (not a closure's type) or an enum (not the built-in ``?T`` /
    ``E!T``): the only types that can be view types (``types.is_view``)."""
    if isinstance(t, T.StructType):
        return t.closure is None
    return isinstance(t, T.EnumType) and t.builtin == ""


class TopicCtx:
    """The topic of a pipeline ``lhs |> rhs`` whose right-hand side is being
    checked (spec 2 "Pipelines"; decisions D-133): what ``_`` denotes there.
    ``local`` is the hidden local ``_`` (``hir.HLocal.topic``) the pipeline
    binds ``lhs`` to; ``literal`` a literal ``lhs`` that every ``_`` read
    copies instead (a local only if ``_`` is borrowed, D-134); neither when
    ``lhs`` failed or diverges, so that ``_`` is an error expression (no
    cascade).  ``uses`` counts the ``_``s that referred to it -- also from
    a closure body, where each is T035 -- so a right-hand side with none is
    T033.  ``op_span`` is the ``|>`` token, ``lhs_text`` the left
    operand's source (for helps).  ``hygiene`` is the ``|>`` token's
    hygiene context: a ``_`` refers to the nearest pipeline of its own
    context (phase 4f, decisions D-185)."""

    def __init__(self, op_span: Span, lhs_text: str, hygiene: int = 0):
        self.op_span = op_span
        self.lhs_text = lhs_text
        self.hygiene = hygiene
        self.lhs_span = op_span  # the left operand (set by ``check_pipeline``)
        self.local: hir.HLocal | None = None
        self.literal: hir.HExpr | None = None
        # A literal topic that is borrowed (``&_``) gets its hidden local
        # after all, bound to ``init`` (``literal_topic_place``, D-134).
        self.init: hir.HExpr | None = None
        self.defer_depth = 0  # the ``BodyChecker.defer_depth`` of the pipeline
        self.uses = 0


def copy_literal(h: hir.HExpr, span: Span) -> hir.HExpr:
    """A fresh copy of the literal ``h`` (an ``HIntLit`` / ``HFloatLit`` /
    ``HBoolLit``) at ``span``: a literal pipeline topic at one ``_`` (D-133)."""
    if isinstance(h, hir.HIntLit):
        return hir.HIntLit(h.ty, span, h.value, h.is_char)
    if isinstance(h, hir.HFloatLit):
        return hir.HFloatLit(h.ty, span, h.value)
    assert isinstance(h, hir.HBoolLit)
    return hir.HBoolLit(h.ty, span, h.value)


def is_literal_topic(h: hir.HExpr) -> bool:
    """A pipeline's left operand that needs no hidden local (D-133): an
    integer, float or bool constant, whose copies are indistinguishable
    from one evaluation of it."""
    return isinstance(h, hir.HIntLit) or isinstance(h, hir.HFloatLit) or isinstance(h, hir.HBoolLit)


class CaptureEntry:
    """A closure capture as the closure body sees it (decisions D-091): the
    name denotes the captured variable itself.  ``mode`` is the capture
    mode ("move", "ref", "mut"); ``index`` the closure struct's field.  In
    a closure whose call takes ``&self`` / ``&mut self``, ``self_local`` is
    that receiver and ``x`` is ``(*self).x`` (move) or ``*(*self).x``
    (borrow); in a linear closure (``self: Self``) ``local`` is the local
    the body's prologue destructures the capture into, and ``x`` is
    ``local`` or ``*local``."""

    def __init__(self, name: str, mode: str, index: int, ty: T.Type,
                 self_local: hir.HLocal | None, local: hir.HLocal | None):
        self.name = name
        self.mode = mode
        self.index = index
        self.ty = ty  # the field type: the value's type, or `&T` / `&mut T`
        self.self_local = self_local
        self.local = local
        self.decl_span: Span | None = None  # the capture's name in the capture list


class Uncaptured:
    """A local variable of an enclosing function (or closure) that a closure
    body names without capturing it: T027 at each use (decisions D-091)."""

    def __init__(self, name: str, decl_span: Span | None):
        self.name = name
        self.decl_span = decl_span


def ct_pattern_bindings(p: ast.Pattern, ty: T.Type, out: list[tuple[Span, T.Type]]) -> None:
    """The names a `comptime for` pattern binds, with their types (for
    tools: ``hir.HUnrolled.bindings``, decisions D-161)."""
    if isinstance(p, ast.BindPat):
        if p.name != "_":
            out.append((p.span, ty))
        return
    if isinstance(p, ast.TuplePat) and isinstance(ty, T.TupleType):
        i = 0
        while i < len(p.elems) and i < len(ty.elems):
            ct_pattern_bindings(p.elems[i], ty.elems[i], out)
            i += 1


def is_value_entry(entry: object) -> bool:
    """A local-scope entry that is a runtime value: a local binding, a
    closure capture, or an enclosing local a closure did not capture."""
    return isinstance(entry, (hir.HLocal, CaptureEntry, Uncaptured))


def closure_type_name(span: Span) -> str:
    """``{closure@main.charmi:12:13}``: closure types are anonymous (spec
    3.3); the name only appears in messages and in LLVM type names."""
    path = span.file.path
    k = len(path) - 1
    while k >= 0 and path[k] != "/" and path[k] != "\\":
        k -= 1
    base = path[k + 1:]
    return "{closure@" + base + ":" + str(span.line) + ":" + str(span.col) + "}"


def ast_children(e: ast.Expr) -> list[ast.Expr]:
    """The sub-expressions of the common value and type expressions (for
    ``BodyChecker.mentions_local``; blocks, closures and control flow have
    none here: an argument holding one is checked statically)."""
    out: list[ast.Expr] = []
    if isinstance(e, ast.Paren):
        out.append(e.inner)
    elif isinstance(e, ast.Field):
        out.append(e.base)
    elif isinstance(e, ast.Index):
        out.append(e.base)
        out.append(e.index)
    elif isinstance(e, ast.Call):
        out.append(e.callee)
        for a in e.args:
            out.append(a)
    elif isinstance(e, ast.Unary):
        out.append(e.operand)
    elif isinstance(e, ast.Binary):
        out.append(e.lhs)
        out.append(e.rhs)
    elif isinstance(e, ast.Cast):
        out.append(e.expr)
    elif isinstance(e, ast.StructLit):
        for fi in e.fields:
            out.append(fi.value)
    elif isinstance(e, ast.ArrayLit) or isinstance(e, ast.Tuple):
        for el in e.elems:
            out.append(el)
    elif isinstance(e, ast.ArrayType):
        out.append(e.length)
        out.append(e.elem)
    elif isinstance(e, ast.SliceType):
        out.append(e.elem)
    elif isinstance(e, ast.OptionalType):
        out.append(e.inner)
    elif isinstance(e, ast.DynType):
        out.append(e.iface)
    elif isinstance(e, ast.DynConvert):
        out.append(e.iface)
        out.append(e.arg)
    elif isinstance(e, ast.ErrorUnionType):
        out.append(e.ok)
        if e.error is not None:
            out.append(e.error)
    elif isinstance(e, ast.PtrType):
        out.append(e.pointee)
    elif isinstance(e, ast.FnTypeExpr):
        for pe in e.params:
            out.append(pe)
        if e.ret is not None:
            out.append(e.ret)
    return out


def runtime_local_in(h: hir.HExpr) -> hir.HLocal | None:
    """A local that ``h`` (run-time code) reads, if any: its value is not
    known at compile time."""
    stack: list[hir.HExpr] = [h]
    while len(stack) > 0:
        cur = stack.pop()
        if isinstance(cur, hir.HLocalRef):
            return cur.local
        for c in hir.expr_children(cur):
            stack.append(c)
    return None


def hir_has_error(h: hir.HExpr) -> bool:
    """``h`` holds an error placeholder (an expression of the error type):
    a part of it failed and was reported where it was written."""
    stack: list[hir.HExpr] = [h]
    while len(stack) > 0:
        cur = stack.pop()
        if is_err(cur.ty):
            return True
        for c in hir.expr_children(cur):
            stack.append(c)
    return False


def span_place(span: Span) -> str:
    """``main.charmi:12:13``: a source position in a type's name (the file's
    base name, never a uid; decisions D-146)."""
    path = span.file.path
    k = len(path) - 1
    while k >= 0 and path[k] != "/" and path[k] != "\\":
        k -= 1
    return path[k + 1:] + ":" + str(span.line) + ":" + str(span.col)


def capture_field_name(h: hir.HExpr) -> str | None:
    """The capture name if ``h`` is a closure capture's field ``(*self).x``
    (the place a move capture denotes, or that holds a borrow capture)."""
    if isinstance(h, hir.HField):
        bt = h.base.ty
        if isinstance(h.base, hir.HDeref):
            bt = h.base.base.ty
            if isinstance(bt, T.RefType):
                bt = bt.pointee
        if T.closure_info(bt) is not None:
            return h.name
    return None


# Built-in variant names (the prelude of Option and Result, decisions D-067):
# name -> (kind, variant index).  A local or item of the same name shadows them.
BUILTIN_VARIANTS: dict[str, tuple[str, int]] = {
    "Some": ("Option", T.SOME_VARIANT),
    "None": ("Option", T.NONE_VARIANT),
    "Ok": ("Result", T.OK_VARIANT),
    "Err": ("Result", T.ERR_VARIANT),
}

CHECKED_METHODS: dict[str, str] = {
    "checked_add": "add", "checked_sub": "sub", "checked_mul": "mul",
    "checked_div": "div", "checked_rem": "rem",
}

# Integer methods that become an ``HIntOp`` (phase 3a, decisions D-116):
# name -> number of arguments.
INT_OP_METHODS: dict[str, int] = {
    "saturating_add": 1, "saturating_sub": 1, "saturating_mul": 1,
    "shl_wrapping": 1, "shr_wrapping": 1,
    "min": 1, "max": 1, "clamp": 2,
}

# A `match` arm expands into at most this many or-free alternatives
# (`(A | B, C | D)` is 4); more is T015.
MAX_ALTERNATIVES = 1024

# `@recursive(max_depth = N)` (decisions D-128): the activation counter is a
# thread-local `i64`, and N bounds the stack (N x the frames), so N is kept
# to a `u32`.  `@stack_hint(N)` (D-130): at most 1 TiB.
MAX_RECURSION_DEPTH = 4294967295
STACK_EXHAUSTED = "StackExhausted"
MAX_STACK_HINT = 1 << 40


def item_attr_kinds(item: ast.Item) -> tuple[str, ...]:
    """The attributes besides ``@link`` that ``item`` may carry (checked
    with the item itself): ``@recursive`` on a function with a body,
    ``@stack_hint`` on an extern function (phase 3d, D-128, D-130)."""
    if isinstance(item, ast.FnDecl):
        if item.is_extern:
            return ("stack_hint",)
        return ("recursive", "intrinsic")
    return ()


def expand_or(p: ast.Pattern, limit: int) -> list[ast.Pattern]:
    """The or-free alternatives of ``p``, in order (``Some(1 | 2)`` ->
    ``Some(1)``, ``Some(2)``); stops growing past ``limit`` (the caller
    reports T015 when the result is longer than its limit)."""
    if isinstance(p, ast.OrPat):
        out: list[ast.Pattern] = []
        for a in p.alts:
            for x in expand_or(a, limit):
                if len(out) <= limit:
                    out.append(x)
        return out
    if isinstance(p, ast.EnumPat):
        if p.sub is None:
            return [p]
        subs = expand_or(p.sub, limit)
        if len(subs) == 1 and subs[0] is p.sub:
            return [p]
        out2: list[ast.Pattern] = []
        for sub in subs:
            out2.append(ast.EnumPat(span=p.span, path=p.path, sub=sub))
        return out2
    if isinstance(p, ast.TuplePat):
        combos: list[list[ast.Pattern]] = [[]]
        changed = False
        for el in p.elems:
            alts = expand_or(el, limit)
            if len(alts) != 1 or alts[0] is not el:
                changed = True
            nxt: list[list[ast.Pattern]] = []
            for c in combos:
                for a in alts:
                    if len(nxt) <= limit:
                        nxt.append(c + [a])
            combos = nxt
        if not changed:
            return [p]
        out3: list[ast.Pattern] = []
        for c in combos:
            out3.append(ast.TuplePat(span=p.span, elems=c))
        return out3
    if isinstance(p, ast.StructPat):
        fcombos: list[list[ast.FieldPat]] = [[]]
        fchanged = False
        for fp in p.fields:
            alts2 = expand_or(fp.pattern, limit)
            if len(alts2) != 1 or alts2[0] is not fp.pattern:
                fchanged = True
            nxt2: list[list[ast.FieldPat]] = []
            for c in fcombos:
                for a in alts2:
                    if len(nxt2) <= limit:
                        nxt2.append(c + [ast.FieldPat(span=fp.span, name=fp.name, name_span=fp.name_span,
                                                      pattern=a)])
            fcombos = nxt2
        if not fchanged:
            return [p]
        out4: list[ast.Pattern] = []
        for c in fcombos:
            out4.append(ast.StructPat(span=p.span, path=p.path, fields=c, has_rest=p.has_rest))
        return out4
    return [p]


def has_or_pattern(p: ast.Pattern) -> bool:
    if isinstance(p, ast.OrPat):
        return True
    if isinstance(p, ast.EnumPat):
        return p.sub is not None and has_or_pattern(p.sub)
    if isinstance(p, ast.TuplePat):
        for el in p.elems:
            if has_or_pattern(el):
                return True
    if isinstance(p, ast.StructPat):
        for fp in p.fields:
            if has_or_pattern(fp.pattern):
                return True
    return False


def is_type_syntax(e: ast.Expr) -> bool:
    """A type expression that cannot be a value (`*T`, `[]T`, `?T`, ...)."""
    e = unparen(e)
    return isinstance(e, (ast.PtrType, ast.ArrayType, ast.SliceType, ast.OptionalType, ast.ErrorUnionType,
                          ast.StructType, ast.EnumType, ast.UnionType, ast.InterfaceType, ast.DynType))


def line_start_help(e: ast.Field, default: str | None) -> str | None:
    """The help of a failed field access: a ``.Name`` that began a line
    continued the expression before it (decisions D-002), so a ``.Variant``
    shorthand meant as a new statement or block tail ends up here (D-067)."""
    if not e.line_start:
        return default
    return (f"`.{e.name}` at the start of a line continues the expression before it (decisions D-002); "
            f"to start with an enum variant write `Type.{e.name}` or `(.{e.name})` (decisions D-067)")


def pattern_has_error(p: hir.HPattern | None) -> bool:
    if p is None:
        return False
    if is_err(p.ty):
        return True
    if isinstance(p, hir.HPatVariant):
        return pattern_has_error(p.sub)
    if isinstance(p, hir.HPatTuple):
        for el in p.elems:
            if pattern_has_error(el):
                return True
    if isinstance(p, hir.HPatStruct):
        for f in p.fields:
            if pattern_has_error(f):
                return True
    return False


def place_root_value(h: hir.HExpr) -> hir.HExpr | None:
    """The innermost non-place value a place expression is built on (a call
    result behind a deref, ...), or None if the place is rooted at a local.
    Evaluating it is the only side effect of evaluating the place."""
    cur = h
    while True:
        if isinstance(cur, hir.HLocalRef):
            return None
        if isinstance(cur, (hir.HField, hir.HIndex, hir.HDeref)):
            if not hir.is_place(cur.base):
                return cur.base
            cur = cur.base
            continue
        return cur


def through_reference(h: hir.HExpr) -> bool:
    """True if ``h`` is a place behind a dereference of a *reference*
    (``*r``, ``r.f`` with auto-deref, ``(*r).a[i]``) or an element of a
    slice (``s[i]``, D-119): using it reads or borrows memory the reference
    points to, never an owned value (moving out of it is L011).  A
    raw-pointer dereference does not count."""
    cur = h
    while True:
        if isinstance(cur, hir.HDeref):
            return isinstance(cur.base.ty, T.RefType)
        if isinstance(cur, hir.HIndex) and isinstance(cur.base.ty, T.SliceType):
            return True
        if isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
            cur = cur.base
            continue
        return False


def runtime_index_on_path(h: hir.HExpr) -> bool:
    """True if the place ``h`` goes through an array element chosen at run
    time (``ts[i]``, ``ts[i].f``; not through a dereference): which element
    it is is only known at run time (decisions D-119)."""
    cur = h
    while True:
        if isinstance(cur, hir.HIndex):
            if isinstance(cur.base.ty, T.ArrayType) and not isinstance(cur.index, hir.HIntLit):
                return True
            cur = cur.base
            continue
        if isinstance(cur, hir.HField):
            cur = cur.base
            continue
        return False


def reported_index_on_path(h: hir.HExpr) -> bool:
    """True if the place ``h`` goes through a constant index past an
    array's end (``ts[5]`` of a ``[2]T``, ``ts[5].f``): sema reported P005
    there already (``HIndex.reported``), so the element does not exist and
    no other error about it is reported (decisions D-119)."""
    cur = h
    while True:
        if isinstance(cur, hir.HIndex):
            if cur.reported:
                return True
            cur = cur.base
            continue
        if isinstance(cur, hir.HField):
            cur = cur.base
            continue
        return False


def slice_elem_on_path(h: hir.HExpr) -> bool:
    """True if the place ``h`` is (part of) an element of a slice, reached
    without a dereference: memory a shared ``[]T`` borrows (D-119)."""
    cur = h
    while True:
        if isinstance(cur, hir.HIndex):
            if isinstance(cur.base.ty, T.SliceType):
                return True
            cur = cur.base
            continue
        if isinstance(cur, hir.HField):
            cur = cur.base
            continue
        return False


def path_str(h: hir.HExpr) -> str:
    """Source-like text of a place, for messages.  A field reached through a
    reference prints as written with auto-deref (``p.x``); through a raw
    pointer as ``(*p).x`` (``*p.x`` would mean ``*(p.x)``, spec 2).  A
    closure capture prints as its name (D-091)."""
    if isinstance(h, hir.HLocalRef):
        return h.local.name
    if isinstance(h, hir.HStatic):
        return source_text(h.span)  # a constant's static data (phase 4a)
    if isinstance(h, hir.HViewConst):
        return source_text(h.span)  # `v.DIMS`, read through a view's table (phase 4h, D-205)
    cap = capture_field_name(h)
    if cap is not None:
        return cap
    if isinstance(h, hir.HDeref) and capture_field_name(h.base) is not None:
        return path_str(h.base)  # a borrow capture `x` is `*(*self).x`
    if isinstance(h, hir.HField):
        base = h.base
        while isinstance(base, hir.HDeref) and isinstance(base.base.ty, T.RefType):
            base = base.base  # auto-deref, as written
        if isinstance(base, hir.HDeref):
            return "(" + path_str(base) + ")." + h.name
        return path_str(base) + "." + h.name
    if isinstance(h, hir.HIndex):
        base = h.base
        while isinstance(base, hir.HDeref) and isinstance(base.base.ty, T.RefType):
            base = base.base  # auto-deref, as written
        idx = "_"
        if isinstance(h.index, hir.HIntLit):
            idx = str(h.index.value)
        if isinstance(base, hir.HDeref):
            return "(" + path_str(base) + ")[" + idx + "]"
        return path_str(base) + "[" + idx + "]"
    if isinstance(h, hir.HDeref) and isinstance(h.base, hir.HStatic):
        return source_text(h.span)  # a constant's static data (phase 4a)
    if isinstance(h, hir.HDeref) and isinstance(h.base, hir.HViewConst):
        return source_text(h.span)  # `v.DIMS`: read through a view's table (phase 4h, D-205)
    if isinstance(h, hir.HDeref):
        return "*" + path_str(h.base)
    return "<value>"


META_FIELD_OPS: tuple[str, ...] = ("token.kind", "token.text", "token.span", "token.escaped", "group.delim",
                                    "group.tokens", "group.span", "span.line", "span.col", "span.file",
                                    "ast.kind_of", "ast.children", "ast.span")


def is_meta_field_op(op: str) -> bool:
    """``hir.HMeta.op`` of a read-only field-like member of a code value
    (decisions D-173)."""
    return op in META_FIELD_OPS


def runtime_part_example(name: str, ty: T.Type) -> str:
    """A constant keeping a run-time part of the comptime-only constant
    ``name`` (C008's help): ``const N: usize = Q.len()`` for `Tokens`,
    ``const S: []u8 = Q.to_text()`` for another code value, a field of a
    struct, the first element of a tuple."""
    if ty is T.TOKENS:
        return f"`const N: usize = {name}.len()` or `const S: []u8 = {name}.to_text()`"
    if T.is_meta(ty) or isinstance(ty, T.AstType):
        return f"`const S: []u8 = {name}.to_text()`"
    if isinstance(ty, T.StructType):
        for f in ty.fields:
            if not contains_comptime_only(f.ty):
                return f"`const X: {f.ty} = {name}.{f.name}`"
    if isinstance(ty, T.TupleType):
        k = 0
        while k < len(ty.elems):
            if not contains_comptime_only(ty.elems[k]):
                return f"`const X: {ty.elems[k]} = {name}.{k}`"
            k += 1
    return f"`const X = ...` computed from `{name}`"


def type_origin(t: T.Type) -> str:
    """What a type is, for a message telling apart two types spelled alike:
    the built-in type of macros, or a declared type and where."""
    if T.is_meta(t) or isinstance(t, T.AstType):
        return f"`{t}`, the built-in type of code values (spec 6.4)"
    sp: Span | None = None
    if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
        sp = t.span
    if sp is not None:
        return f"`{t}` declared at {sp.file.path}:{sp.line}:{sp.col}"
    if (isinstance(t, T.EnumType) or isinstance(t, T.StructType)) and t.name in MC.META_TYPE_NAMES:
        return f"`{t}`, the built-in type of macros (spec 6.4)"
    return f"`{t}`"


def source_text(span: Span) -> str:
    return span.file.text[span.start:span.end]


def compound_wrap_help(s: ast.Assign, op: str) -> str:
    """P001 help for `v += a` (the range analysis reports it, D-114): there
    is no `+%=`, so spell out the wrapping assignment."""
    target = source_text(s.target.span)
    value = source_text(s.value.span)
    if "\n" in target or len(target) > 40 or s.target.span.expansion is not None:
        target = "x"  # long, or made by a macro (its span is the call's, D-184)
    if s.value.span.expansion is not None and isinstance(s.value, ast.IntLit):
        value = str(s.value.value)
        if s.value.suffix is not None:
            value = value + s.value.suffix
    elif "\n" in value or len(value) > 40 or s.value.span.expansion is not None:
        value = "..."
    elif isinstance(s.value, ast.Binary):
        value = "(" + value + ")"  # `v -= a - b` is `v = v -% (a - b)`
    method = CHECKED_NAMES.get(op, "add")
    return (f"write `{target} = {target} {op}% {value}` (there are no wrapping compound assignments), "
            f"or use `checked_{method}` / `saturating_{method}` (decisions D-114)")


def place_through_deref(h: hir.HExpr) -> bool:
    cur = h
    while True:
        if isinstance(cur, hir.HDeref):
            return True
        if isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
            cur = cur.base
            continue
        return False


def place_through_raw(h: hir.HExpr) -> bool:
    """The innermost dereference on the path of ``h`` is of a raw pointer."""
    cur = h
    while isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
        cur = cur.base
    return isinstance(cur, hir.HDeref) and isinstance(cur.base.ty, T.RawPtrType)


def range_source(h: hir.HExpr) -> T.RangeType | None:
    """The ``Range`` type of a value decayed to its integer (``decay``)."""
    if isinstance(h, hir.HCoerce) and h.kind == "range" and isinstance(h.expr.ty, T.RangeType):
        return h.expr.ty
    return None


def simple_index(h: hir.HExpr) -> bool:
    """An index that reads nothing but a local (or is a constant), so
    evaluating it twice gives the same value (``xs[i] += 1``, D-119)."""
    if isinstance(h, hir.HIntLit) or isinstance(h, hir.HLocalRef):
        return True
    if isinstance(h, hir.HCoerce) and h.kind == "range":
        return simple_index(h.expr)
    return False


def simple_place(h: hir.HExpr) -> bool:
    """A place rooted at a local through fields/derefs and constant or
    local indexes (no calls)."""
    if isinstance(h, hir.HLocalRef):
        return True
    if isinstance(h, hir.HField):
        return simple_place(h.base)
    if isinstance(h, hir.HIndex):
        return simple_index(h.index) and simple_place(h.base)
    if isinstance(h, hir.HDeref):
        return simple_place(h.base)
    return False


def clone_index(h: hir.HExpr) -> hir.HExpr:
    if isinstance(h, hir.HIntLit):
        return hir.HIntLit(h.ty, h.span, h.value)
    if isinstance(h, hir.HLocalRef):
        return hir.HLocalRef(h.ty, h.span, h.local)
    if isinstance(h, hir.HCoerce):
        return hir.HCoerce(h.ty, h.span, clone_index(h.expr), h.kind, h.checked)
    raise ValueError("clone_index on a computed index")


def clone_place(h: hir.HExpr) -> hir.HExpr:
    if isinstance(h, hir.HLocalRef):
        return hir.HLocalRef(h.ty, h.span, h.local)
    if isinstance(h, hir.HField):
        return hir.HField(h.ty, h.span, clone_place(h.base), h.index, h.name)
    if isinstance(h, hir.HIndex):
        return hir.HIndex(h.ty, h.span, clone_place(h.base), clone_index(h.index), h.reported)
    if isinstance(h, hir.HDeref):
        return hir.HDeref(h.ty, h.span, clone_place(h.base))
    raise ValueError("clone_place on a non-place")


CMP_OPS = {"==": "eq", "!=": "ne", "<": "lt", "<=": "le", ">": "gt", ">=": "ge"}
ARITH_OPS = {"+": "add", "-": "sub", "*": "mul"}
# The method stem of `checked_*` / `saturating_*` for an operator (P001 helps).
CHECKED_NAMES = {"+": "add", "-": "sub", "*": "mul"}
WRAP_OPS = {"+%": "add_wrap", "-%": "sub_wrap", "*%": "mul_wrap"}
BIT_OPS = {"&": "and", "|": "or", "^": "xor"}
DIV_OPS = {"/": "div", "%": "rem"}
SHIFT_OPS = {"<<": "shl", ">>": "shr"}

COMPOUND_OPS = {"+=": "+", "-=": "-", "*=": "*", "&=": "&", "|=": "|", "^=": "^"}

UNSUPPORTED_EXPRS: list[tuple[type, str]] = [
    (ast.DotName, "anonymous tuples `.{a, b}` arrive in phase 4"),
]

# Phase 4f (spec 6.4 "Expansion is recursive with a depth limit of 128",
# decisions D-187): the deepest nesting of expansions, and the quota units
# one splice costs beyond walking its tokens (D-186).
MAX_EXPANSION_DEPTH = 128
SPLICE_UNITS = 100
# Quota units per token of a spliced result: a splice walks its tokens
# about four times (stamping, the fragment, the parse, the new spans), so a
# root expansion splices at most about 250,000 tokens at the default quota.
SPLICE_TOKEN_UNITS = 4

# The builtin functions `@name(...)` (phase 4c, decisions D-157): the known
# ones are checked by `BodyChecker.check_builtin_call`; those of later
# slices stay T015 until they land; any other `@name` is N001.
# The operations a std function declared `@intrinsic("name")` stands for
# (phase 4e, decisions D-173).
INTRINSICS: tuple[str, ...] = ("meta.lit", "meta.ast.lit", "meta.ast.binary", "meta.ast.field", "meta.ident",
                               "meta.gensym")
# The signature the compiler's operation has, per intrinsic: the types of
# its parameters, all `comptime` (`anytype`: any comptime value), and its
# result; a declaration that differs is T001 (decisions D-179).
INTRINSIC_SIGS: dict[str, tuple[tuple[str, ...], str]] = {
    "meta.lit": (("anytype",), "Tokens"),
    "meta.ast.lit": (("anytype",), "Ast(.Expr)"),
    "meta.ast.binary": (("[]u8", "Ast(.Expr)", "Ast(.Expr)"), "Ast(.Expr)"),
    "meta.ast.field": (("Ast(.Expr)", "Token"), "Ast(.Expr)"),
    # Phase 4f (spec 6.4 "Hygiene", decisions D-185).
    "meta.ident": (("[]u8",), "Token"),
    "meta.gensym": (("[]u8",), "Token"),
}


def intrinsic_type(text: str) -> T.Type:
    """A type of ``INTRINSIC_SIGS``."""
    if text == "anytype":
        return T.ANY_VALUE
    if text == "Tokens":
        return T.TOKENS
    if text == "Token":
        return T.TOKEN
    if text == "[]u8":
        return BYTES
    return T.ast_type("Expr")

KNOWN_BUILTINS: tuple[str, ...] = ("bit_cast", "This", "compile_error", "compile_error_at", "embed_file",
                                   "set_eval_quota", "comptime_alloc", "comptime_free", "comptime_slice")
LATER_BUILTINS: dict[str, str] = {}

TYPE_EXPR_NODES = (
    ast.StructType, ast.EnumType, ast.UnionType, ast.PtrType, ast.ArrayType,
    ast.SliceType, ast.OptionalType, ast.ErrorUnionType, ast.FnTypeExpr, ast.InterfaceType, ast.DynType,
)


def extern_signature_error(ext: hir.HExtern) -> bool:
    """True if a type of the extern's signature failed to check."""
    for p in ext.params:
        if is_err(p):
            return True
    return is_err(ext.ret)


def same_extern_signature(a: hir.HExtern, b: hir.HExtern) -> bool:
    """Identical parameter types, result type and variadic-ness (decisions
    D-089): then the C ABI attributes codegen gives them agree too."""
    if len(a.params) != len(b.params) or a.variadic != b.variadic or a.ret != b.ret:
        return False
    i = 0
    while i < len(a.params):
        if a.params[i] != b.params[i]:
            return False
        i += 1
    return True


def extern_signature_text(ext: hir.HExtern) -> str:
    """``fn(i32, *u8, ...) i32``"""
    parts: list[str] = []
    for p in ext.params:
        parts.append(str(p))
    if ext.variadic:
        parts.append("...")
    return "fn(" + ", ".join(parts) + ") " + str(ext.ret)


def variant_shape(name: str, payload: T.Type | None) -> str:
    """``Name(T)`` / ``Name`` (no payload), quoted, for T030 (D-124)."""
    if payload is None:
        return f"`{name}` (no payload)"
    return f"`{name}({payload})`"


def short_type_name(t: T.Type) -> str:
    """``t`` as written in source: an inferred error set by its name
    (``parse.Error``), without the variant list ``str`` shows (D-124)."""
    if isinstance(t, T.EnumType) and t.error_set is not None:
        return t.name
    return str(t)


def instance_error_set(t: T.Type) -> bool:
    """``t`` is the inferred error set of an instance of a generic
    (``parse(u8).Error``), which no type expression names (D-153)."""
    if not isinstance(t, T.EnumType) or t.error_set is None:
        return False
    owner = t.error_set.owner
    return isinstance(owner, R.FnSymbol) and owner.template is not None


def is_error_enum(t: T.Type | None) -> bool:
    """A type that ``?`` and ``Err(..)`` may widen into an inferred error
    set: a user enum or another inferred set (spec 5.1: error types are
    enums; D-124).  Not ``?T`` / ``E!T``, tuples, integers, structs."""
    return isinstance(t, T.EnumType) and t.builtin == ""


def unsupported_reason(e: ast.Node) -> str | None:
    for cls, why in UNSUPPORTED_EXPRS:
        if isinstance(e, cls):
            return why
    return None


# ---------------------------------------------------------------------------
# Comptime helpers (phase 4a, decisions D-135..D-143)

# Instantiations may nest this deep (checking an instance creates another).
MAX_INSTANCE_DEPTH = 128


class Reflected:
    """The answer of a reflection query (phase 4c, decisions D-154):
    ``status`` "ok" with the frozen ``value`` of type ``ty``; "unknown" in
    the generic pre-check (a query on an opaque type parameter other than
    ``linear`` / ``view``, D-159); "error" after an error (reported unless
    the query was quiet)."""

    def __init__(self, status: str, value: object = None, ty: T.Type | None = None):
        self.status = status
        self.value = value
        self.ty = ty


class StaticVal:
    """A value known when the code using it is checked (phase 4c, D-154):
    a path over a comptime-only constant (``f.name`` of a `comptime for`
    element) or a type's reflection member (``T.fields[0].name``), with its
    type; ``failed`` after an error (reported)."""

    def __init__(self, value: object, ty: T.Type, failed: bool = False):
        self.value = value
        self.ty = ty
        self.failed = failed


def builtin_args_label(e: ast.BuiltinCall) -> str:
    """The label of a T002 for a builtin call with the wrong arguments: a
    keyword argument is named (no builtin of 4c / 4d takes one), else the
    number of arguments given (decisions D-169)."""
    if len(e.kwargs) > 0:
        more = ""
        if len(e.kwargs) > 1:
            more = f" (and {len(e.kwargs) - 1} more)"
        return f"keyword argument `{e.kwargs[0][0]}` is not accepted{more}"
    n = len(e.args)
    return f"{n} argument{'' if n == 1 else 's'} given"


def embed_arg_text(e: ast.Expr) -> str:
    """What an ``@embed_file`` argument that is not a string literal is,
    for C004 (D-163)."""
    if isinstance(e, ast.Name):
        return f"the name `{e.ident}`"
    if isinstance(e, ast.Binary) and e.op == "+":
        return "a concatenation (`+`)"
    if isinstance(e, ast.Block) or isinstance(e, ast.Call) or isinstance(e, ast.BuiltinCall):
        return "a value computed at compile time"
    return "an expression"


def literal_bytes(h: hir.HExpr) -> bytes | None:
    """The bytes of a string literal used as a ``[]u8`` / ``&[N]u8``."""
    if isinstance(h, hir.HStrLit):
        return h.value
    if isinstance(h, hir.HMakeSlice) and isinstance(h.ptr, hir.HStrLit):
        if isinstance(h.start, int) and isinstance(h.length, int):
            return h.ptr.value[h.start:h.start + h.length]
    return None


def has_opaque(h: hir.HExpr) -> bool:
    """``h`` holds a value the generic pre-check cannot know (``HOpaque``)."""
    stack: list[hir.HExpr] = [h]
    while len(stack) > 0:
        cur = stack.pop()
        if isinstance(cur, hir.HOpaque):
            return True
        for c in hir.expr_children(cur):
            stack.append(c)
    return False


class CtResult:
    """The outcome of a top-level comptime evaluation: ``ok`` with the
    frozen ``value`` of type ``ty``; ``placeholder`` when only no-panic
    obligations of check-time folding failed (the value is 0, D-044)."""

    def __init__(self, ok: bool, ty: T.Type, value: object, placeholder: bool = False):
        self.ok = ok
        self.ty = ty
        self.value = value
        self.placeholder = placeholder


def obligations_only(diags: Diagnostics, first: int) -> bool:
    """At least one error since ``diags.items[first]`` and all of them are
    the no-panic obligations P001-P004 (D-044)."""
    found = False
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.severity == "error":
            if d.code != "P001" and d.code != "P002" and d.code != "P003" and d.code != "P004":
                return False
            found = True
        i += 1
    return found


def literal_value(h: hir.HExpr) -> tuple[bool, object]:
    """The comptime value of a literal (no interpreter needed)."""
    if isinstance(h, hir.HIntLit) or isinstance(h, hir.HFloatLit) or isinstance(h, hir.HBoolLit):
        return (True, h.value)
    if isinstance(h, hir.HVoidLit) and is_void(h.ty):
        return (True, CT.VOID)
    if isinstance(h, hir.HCoerce) and h.kind == "range" and isinstance(h.expr, hir.HIntLit):
        return (True, h.expr.value)
    if isinstance(h, hir.HTypeValue):
        return (True, CT.VType(h.value))  # a type (phase 4b, D-145)
    return (False, None)


def result_const(res: CtResult) -> R.ConstValue:
    """The ``ConstValue`` of an evaluated constant (decisions D-143)."""
    if not res.ok:
        return R.ConstValue("error", ERR)
    v = res.value
    ty = res.ty
    if isinstance(v, CT.VType):
        return R.ConstValue("type", T.TYPE, type_value=v.ty)  # phase 4b (D-145)
    if isinstance(ty, T.BoolType):
        return R.ConstValue("bool", T.BOOL, bool_value=bool(v))
    if is_int_value(v) and (isinstance(ty, T.IntType) or isinstance(ty, T.RangeType)
                            or isinstance(ty, T.ComptimeIntType)):
        assert isinstance(v, int)
        return R.ConstValue("int", ty, int_value=v)
    if isinstance(v, float) and (isinstance(ty, T.FloatType) or isinstance(ty, T.ComptimeFloatType)):
        return R.ConstValue("float", ty, float_value=v)
    return R.ConstValue("value", ty, value=v)


def is_int_value(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool)


def returns_type(d: ast.Node) -> bool:
    """``fn F(...) type``: a type constructor (spec 6.1; decisions D-146)."""
    if not isinstance(d, ast.FnDecl) or d.ret is None:
        return False
    r = unparen(d.ret)
    return isinstance(r, ast.Name) and r.ident == "type"


def returns_code(ret: ast.Expr | None) -> bool:
    """The result type expression of a macro whose calls are spliced (spec
    6.4 "a comptime function returning `Tokens` or `Ast(K)`"): ``Tokens``
    or an ``Ast(K)``, as written (a declaration named ``Tokens`` or ``Ast``
    is not checked here; sema evaluates the type afterwards).  A ``?Tokens``
    / ``E!Tokens`` / ``[N]Tokens`` result is an ordinary comptime-only
    value: C008 in run-time code (decisions D-182)."""
    if ret is None:
        return False
    r = unparen(ret)
    if isinstance(r, ast.Name):
        return r.ident == "Tokens"
    if isinstance(r, ast.Call):
        c = unparen(r.callee)
        return isinstance(c, ast.Name) and c.ident == "Ast"
    return False


# The types of code values a macro function's parameters may have, as
# written (decisions D-170): these, `Ast(K)`, and `?T` / `[]T` of them.
CODE_TYPE_NAMES: tuple[str, ...] = ("Tokens", "Token", "Group", "TokenTree", "Span", "AstChild", "CallNode",
                                    "BinaryNode", "FieldNode", "ParseError")


def is_code_param_type(e: ast.Expr) -> bool:
    """A type of code values as written: one of ``CODE_TYPE_NAMES``, an
    ``Ast(...)``, or ``?T`` / ``[]T`` of one."""
    r = unparen(e)
    if isinstance(r, ast.Name):
        return r.ident in CODE_TYPE_NAMES
    if isinstance(r, ast.Call):
        c = unparen(r.callee)
        return isinstance(c, ast.Name) and c.ident == "Ast"
    if isinstance(r, ast.OptionalType):
        return is_code_param_type(r.inner)
    if isinstance(r, ast.SliceType):
        return is_code_param_type(r.elem)
    return False


def mentions_name(e: ast.Expr | None, names: list[str]) -> bool:
    """``e`` (a type expression) names one of ``names``."""
    if e is None:
        return False
    if isinstance(e, ast.Name):
        return e.ident in names
    if isinstance(e, ast.DotName):
        return False
    if isinstance(e, ast.SliceType) or isinstance(e, ast.ArrayType):
        if isinstance(e, ast.ArrayType) and mentions_name(e.length, names):
            return True
        return mentions_name(e.elem, names)
    if isinstance(e, ast.OptionalType):
        return mentions_name(e.inner, names)
    if isinstance(e, ast.ErrorUnionType):
        return mentions_name(e.error, names) or mentions_name(e.ok, names)
    if isinstance(e, ast.PtrType):
        return mentions_name(e.pointee, names)
    if isinstance(e, ast.FnTypeExpr):
        for pe in e.params:
            if mentions_name(pe, names):
                return True
        return mentions_name(e.ret, names)
    for c in ast_children(e):
        if mentions_name(c, names):
            return True
    return False


def scope_entry(scope: R.LocalScope | None, name: str, hyg: int) -> object | None:
    """The local entry the name ``name`` written in hygiene context ``hyg``
    denotes (phase 4f, decisions D-185): every local entry -- a binding, a
    comptime parameter, a local ``const`` -- is kept by (name, context)
    (``resolve.hkey``), so a macro's code neither sees nor is seen by the
    caller's locals."""
    if scope is None:
        return None
    return scope.lookup(R.hkey(name, hyg))


def is_raw_param_type(e: ast.Expr) -> bool:
    """A parameter type, as written, that takes a raw ``{ ... }`` argument
    unparsed or parsed (spec 6.4's table; phase 4f): ``Tokens`` or
    ``Ast(K)``."""
    r = unparen(e)
    if isinstance(r, ast.Name):
        return r.ident == "Tokens"
    if isinstance(r, ast.Call):
        c = unparen(r.callee)
        return isinstance(c, ast.Name) and c.ident == "Ast"
    return False


def ast_kind_fits(k: str, pos: str) -> bool:
    """An ``Ast(K)`` result fits the splice position ``pos`` (decisions
    D-182): an expression takes an `Expr` or a `Block`, a statement also a
    `Stmt`, module level an `Item`, a type a `Type` or an `Expr`."""
    if pos == "Expr":
        return k == "Expr" or k == "Block"
    if pos == "Stmts":
        return k == "Stmt" or k == "Expr" or k == "Block"
    if pos == "Items":
        return k == "Item"
    return k == "Type" or k == "Expr"


def position_text(pos: str) -> str:
    if pos == "Expr":
        return "in an expression position"
    if pos == "Stmts":
        return "in a statement position"
    if pos == "Items":
        return "at module level"
    return "in a type position"


def position_kind(pos: str) -> str:
    if pos == "Expr":
        return "an expression"
    if pos == "Stmts":
        return "statements"
    if pos == "Items":
        return "items"
    return "a type"


def callee_root_name(e: ast.Expr) -> ast.Name | None:
    c = unparen(e)
    while isinstance(c, ast.Field):
        c = unparen(c.base)
    if isinstance(c, ast.Name):
        return c
    return None


def is_macro_decl(d: ast.FnDecl) -> bool:
    """A *macro function* (decisions D-170): every parameter is ``comptime``
    and holds code (``is_code_param_type``), and no type of the signature
    names one -- so the signature does not depend on the arguments.  It is
    no template: one signature, one body checked at its definition, and,
    being comptime-only, every call runs at compile time."""
    if d.is_extern or len(d.params) == 0:
        return False
    names: list[str] = []
    for p in d.params:
        if not p.is_comptime or not is_code_param_type(p.ty):
            return False
        names.append(p.name)
    for p in d.params:
        if mentions_name(p.ty, names):
            return False
    return not mentions_name(d.ret, names)


def code_template_decl(d: ast.FnDecl) -> bool:
    """A template checked once at its definition (decisions D-170): it has
    comptime parameters, all of them hold code (``is_code_param_type``),
    no type of the signature names one, and the result is no inferred error
    set ``!T``."""
    names: list[str] = []
    for p in d.params:
        if p.is_comptime:
            if not is_code_param_type(p.ty):
                return False
            names.append(p.name)
    if len(names) == 0:
        return False
    for p in d.params:
        if mentions_name(p.ty, names):
            return False
    if d.ret is not None:
        r = unparen(d.ret)
        if isinstance(r, ast.ErrorUnionType) and r.error is None:
            return False
    return not mentions_name(d.ret, names)


def has_type_params(d: ast.FnDecl) -> bool:
    """A ``comptime T: type`` parameter: a generic (spec 6.2)."""
    for p in d.params:
        if p.is_comptime:
            pt = unparen(p.ty)
            if isinstance(pt, ast.Name) and pt.ident == "type":
                return True
    return False


def holds_type(t: T.Type) -> bool:
    """``t`` is or holds `type` (a function returning one is memoized,
    decisions D-146)."""
    if isinstance(t, T.TypeType):
        return True
    if isinstance(t, (T.RefType, T.RawPtrType)):
        return holds_type(t.pointee)
    if isinstance(t, (T.ArrayType, T.SliceType)):
        return holds_type(t.elem)
    if isinstance(t, T.TupleType):
        for el in t.elems:
            if holds_type(el):
                return True
        return False
    if isinstance(t, (T.StructType, T.EnumType)):
        return t.comptime_only
    return False


def leading_assert_free(d: ast.FnDecl) -> set[str]:
    """The type parameters a generic body exempts from the C003 pre-check
    with ``comptime assert_free(T)`` among its leading statements -- the
    body's tail too, when every statement before it is one (spec 6.2;
    decisions D-040, D-149).  The caller checks that ``assert_free`` is the
    built-in (``Checker.assert_free_shadowed``)."""
    out: set[str] = set()
    if d.body is None:
        return out
    for st in d.body.stmts:
        if not isinstance(st, ast.ExprStmt):
            return out
        name = assert_free_arg(st.expr)
        if name == "":
            return out
        out.add(name)
    if d.body.tail is not None:
        name = assert_free_arg(d.body.tail)
        if name != "":
            out.add(name)
    return out


def assert_free_arg(e: ast.Expr) -> str:
    """``comptime assert_free(T)`` / ``comptime { assert_free(T) }``: the
    parameter name ``T``, else ""."""
    e = unparen(e)
    if not isinstance(e, ast.Block) or not e.is_comptime:
        return ""
    call: ast.Expr | None = None
    if len(e.stmts) == 0 and e.tail is not None:
        call = e.tail
    elif len(e.stmts) == 1 and e.tail is None and isinstance(e.stmts[0], ast.ExprStmt):
        call = e.stmts[0].expr
    if call is None:
        return ""
    call = unparen(call)
    if not isinstance(call, ast.Call) or len(call.args) != 1:
        return ""
    callee = unparen(call.callee)
    arg = unparen(call.args[0])
    if isinstance(callee, ast.Name) and callee.ident == "assert_free" and isinstance(arg, ast.Name):
        return arg.ident
    if (isinstance(callee, ast.Name) and callee.ident == "assert_free" and isinstance(arg, ast.Field)
            and isinstance(unparen(arg.base), ast.Name)):
        base = unparen(arg.base)
        assert isinstance(base, ast.Name)
        return base.ident + "." + arg.name  # `assert_free(S.Item)` (phase 4g, D-199)
    return ""


def is_opaque(t: T.Type | None) -> bool:
    """A type parameter's opaque type in the generic pre-check, or its
    untyped values (decisions D-148)."""
    return isinstance(t, T.ParamType) or isinstance(t, T.AnyFreeType)


def tracked_root(h: hir.HExpr) -> bool:
    """``h`` is a local or a field path of one, not through a reference:
    a place the linearity checker tracks (a ``Forget`` target, D-148)."""
    while isinstance(h, hir.HField):
        h = h.base
    return isinstance(h, hir.HLocalRef)


def has_comptime_params(d: ast.FnDecl) -> bool:
    for p in d.params:
        if p.is_comptime:
            return True
    return False


def contains_comptime_only(t: T.Type) -> bool:
    """``t`` is or holds a comptime-only type (``comptime_int``,
    ``comptime_float``, ``type``): not allowed in run-time positions (C008)."""
    if t.is_comptime_only():
        return True
    if isinstance(t, (T.RefType, T.RawPtrType)):
        return contains_comptime_only(t.pointee)
    if isinstance(t, (T.ArrayType, T.SliceType)):
        return contains_comptime_only(t.elem)
    if isinstance(t, T.TupleType):
        for el in t.elems:
            if contains_comptime_only(el):
                return True
    if isinstance(t, T.FnType):
        for p in t.params:
            if contains_comptime_only(p):
                return True
        return contains_comptime_only(t.ret)
    if isinstance(t, T.EnumType):
        # `?comptime_int`, `E!comptime_int`: the built-in generic enums (a
        # user enum's payloads are checked where it is declared, D-137).
        if t.comptime_only:
            return True  # a `type` payload (phase 4b, D-145)
        for a in t.args:
            if isinstance(a, T.Type) and contains_comptime_only(a):
                return True
    if isinstance(t, T.StructType) and t.comptime_only:
        return True  # a struct with a `type` field (spec 3.2's `Field`; D-145)
    return False


def holds_only_types(t: T.Type) -> bool:
    """Every comptime-only part of ``t`` is ``type`` (no ``comptime_int`` /
    ``comptime_float``): a struct field or enum payload of such a type makes
    its type comptime-only rather than being C008 (decisions D-145)."""
    if isinstance(t, T.TypeType):
        return True
    if isinstance(t, T.ComptimeIntType) or isinstance(t, T.ComptimeFloatType):
        return False
    if isinstance(t, (T.RefType, T.RawPtrType)):
        return holds_only_types(t.pointee) or not contains_comptime_only(t.pointee)
    if isinstance(t, (T.ArrayType, T.SliceType)):
        return holds_only_types(t.elem) or not contains_comptime_only(t.elem)
    if isinstance(t, T.TupleType):
        for el in t.elems:
            if contains_comptime_only(el) and not holds_only_types(el):
                return False
        return True
    if isinstance(t, T.EnumType):
        for a in t.args:
            if isinstance(a, T.Type) and contains_comptime_only(a) and not holds_only_types(a):
                return False
        return True
    return True


def bare_comptime_scalar(t: T.Type) -> bool:
    """``comptime_int`` / ``comptime_float`` themselves: their values reach
    run-time code as literals, which coerce like any integer or float
    constant (D-003, D-056)."""
    return isinstance(t, T.ComptimeIntType) or isinstance(t, T.ComptimeFloatType)


def comptime_param_problem(t: T.Type, visiting: set[int]) -> str:
    """What makes ``t`` unfit for a comptime parameter ("" if nothing)."""
    if isinstance(t, T.RawPtrType):
        return "a raw pointer"
    if isinstance(t, T.RefType):
        if t.mut:
            return "a `&mut` reference"
        return comptime_param_problem(t.pointee, visiting)
    if isinstance(t, (T.ArrayType, T.SliceType)):
        return comptime_param_problem(t.elem, visiting)
    if isinstance(t, T.TupleType):
        for el in t.elems:
            why = comptime_param_problem(el, visiting)
            if why != "":
                return why
        return ""
    if isinstance(t, T.StructType):
        if t.uid in visiting:
            return ""
        visiting.add(t.uid)
        for f in t.fields:
            why = comptime_param_problem(f.ty, visiting)
            if why != "":
                return why
        return ""
    if isinstance(t, T.EnumType):
        if t.uid in visiting:
            return ""
        visiting.add(t.uid)
        for v in t.variants:
            if v.payload is not None:
                why = comptime_param_problem(v.payload, visiting)
                if why != "":
                    return why
        return ""
    if isinstance(t, T.NeverType):
        return "`never`"
    return ""


class MemberSig:
    """An interface member's signature with ``Self`` bound to one type
    (phase 4g, decisions D-193): for a method ``self_kind`` ("value",
    "ref", "mut"; "" without a receiver), the other parameters' types and
    names, the result and ``unsafe``; for a constant its type ``ty``."""

    def __init__(self, kind: str, self_kind: str, params: list[T.Type], names: list[str], ret: T.Type,
                 is_unsafe: bool, ty: T.Type):
        self.kind = kind
        self.self_kind = self_kind
        self.params = params
        self.names = names
        self.ret = ret
        self.is_unsafe = is_unsafe
        self.ty = ty

    def same_as(self, other: "MemberSig") -> bool:
        """Equal signatures: receiver kind, parameter types in order,
        result and ``unsafe`` (parameter names do not matter; D-193)."""
        if self.kind != other.kind:
            return False
        if self.kind == "const":
            return self.ty == other.ty
        if self.self_kind != other.self_kind or self.is_unsafe != other.is_unsafe:
            return False
        if len(self.params) != len(other.params):
            return False
        i = 0
        while i < len(self.params):
            if self.params[i] != other.params[i]:
                return False
            i += 1
        return self.ret == other.ret


class Mismatch:
    """Why a type fails one member of an interface (C005's note, decisions
    D-193): the interface member, the note, and the type's member that
    differs (None when it is missing)."""

    def __init__(self, member: T.InterfaceMember, note: str, at: Span | None):
        self.member = member
        self.note = note
        self.at = at


class MemberBinding:
    """What a definition check resolved one use of a constrained parameter
    to (phase 4g, decisions D-199): the interface member, the parameter's
    name in the generic (its comptime binding in every instance) and, for
    a method call, how many references the receiver was dereferenced
    through.  An instance resolves the same use to the bound type's own
    member, else that member's default for it, so it calls what the
    definition check typed."""

    def __init__(self, node: ast.Node, member: T.InterfaceMember, param: str, derefs: int, narrowed: bool):
        # The use itself: kept, so the key's `id` is never reused by another node.
        self.node = node
        self.member = member
        self.param = param
        self.derefs = derefs
        # Found through a `comptime if P.satisfies(J)` branch (``member`` is
        # `J`'s), not through the parameter's own constraint, which an
        # instance looks the name up in again (it may be made per call:
        # `comptime S: Sink(T)`).
        self.narrowed = narrowed


class ViewMember:
    """How one member of an interface is reached through a ``dyn`` view
    (phase 4h, spec 3.5 "What it can call", decisions D-201, D-202):
    ``sig`` its signature with ``Self`` the interface's opaque ``Self``
    (None when it failed), ``slot`` its method or constant slot in the
    interface's tables (-1: none), ``reason`` why it has none ("" when it
    has one): "consuming" (a ``self: Self`` method), "self" (``Self``
    outside the receiver, or a constant of a ``Self``-dependent type),
    "comptime" (a constant of a comptime-only type), "error" (its
    signature failed and was reported at the interface).  ``static``: a
    constant whose slot points to static data (a slice or aggregate)."""

    def __init__(self, member: T.InterfaceMember, sig: "MemberSig | None", reason: str):
        self.member = member
        self.sig = sig
        self.slot = -1
        self.reason = reason
        self.static = False


class ViewInfo:
    """Sema's view of an interface's tables (``Checker.view_layout``):
    every member's ``ViewMember`` by name, and the ``types.ViewLayout``
    codegen lays the tables out by."""

    def __init__(self, layout: T.ViewLayout):
        self.layout = layout
        self.by_name: dict[str, ViewMember] = {}
        self.methods: list[ViewMember] = []
        self.consts: list[ViewMember] = []


def view_borrow_text(arg: ast.Expr, mut: bool) -> str:
    """What a `dyn` conversion's view borrows, for tools (D-204)."""
    a = unparen(arg)
    if isinstance(a, ast.Unary) and (a.op == "&" or a.op == "&mut"):
        text = source_text(a.operand.span)
        if "\n" in text or len(text) > 30:
            text = "the value"
        else:
            text = "`" + text + "`"
        if a.op == "&mut":
            return "borrows " + text + " mutably while the view lives"
        return "borrows " + text + " (shared) while the view lives"
    text = source_text(arg.span)
    if "\n" in text or len(text) > 30:
        text = "the reference"
    else:
        text = "`" + text + "`"
    if mut:
        return "reborrows " + text + " while the view lives"
    return "borrows what " + text + " borrows"


def view_scalar(t: T.Type) -> bool:
    """A constant of type ``t`` is stored in its table slot by value (else
    the slot points to read-only static data holding it; D-202)."""
    return (isinstance(t, (T.IntType, T.RangeType, T.BoolType, T.FloatType, T.RawPtrType, T.FnType,
                           T.RefType)))


def define_self(scope: R.LocalScope, cv: R.ConstValue, it: T.InterfaceType) -> None:
    """Bind ``Self`` for an interface's member signatures and default
    methods: also under the hygiene context of the expansion that wrote
    the interface, whose ``Self`` tokens carry it (spec 6.4; D-199)."""
    scope.define("Self", cv)
    if it.hygiene != 0:
        scope.define(R.hkey("Self", it.hygiene), cv)


def binding_key(sym: R.FnSymbol) -> int:
    """The key of the generic (or default template) whose definition check
    and instances share ``Checker.member_bindings``."""
    if sym.template is not None:
        return id(sym.template)
    return id(sym)


def closed_part(t: T.Type) -> T.Type | None:
    """The first closed type parameter ``t`` mentions (``T.is_closed_param``)."""
    stack: list[T.Type] = [t]
    seen = 0
    while len(stack) > 0 and seen < 256:
        cur = stack.pop()
        seen += 1
        if T.is_closed_param(cur):
            return cur
        if isinstance(cur, (T.RefType, T.RawPtrType)):
            stack.append(cur.pointee)
        elif isinstance(cur, (T.SliceType, T.ArrayType)):
            stack.append(cur.elem)
        elif isinstance(cur, T.TupleType):
            for e in cur.elems:
                stack.append(e)
        elif isinstance(cur, T.FnType):
            for q in cur.params:
                stack.append(q)
            stack.append(cur.ret)
        elif isinstance(cur, T.EnumType) and cur.builtin != "":
            for a in cur.args:
                if isinstance(a, T.Type):
                    stack.append(a)
    return None


def find_self_name(e: ast.Expr) -> ast.Name | None:
    """A ``Self`` written in the expression ``e`` (a default constant may
    not use it, C006; decisions D-197)."""
    stack: list[ast.Expr] = [e]
    while len(stack) > 0:
        cur = stack.pop()
        if isinstance(cur, ast.Name) and cur.ident == "Self":
            return cur
        if isinstance(cur, ast.BuiltinCall) and cur.name == "This":
            return None
        for c in ast_children(cur):
            stack.append(c)
    return None


# ---------------------------------------------------------------------------
# Module-level checker


class Checker:
    """Checks a whole program: the entry module ``scope`` and every module
    in ``scope.graph`` (phase 2d, decisions D-085).

    ``scope`` / ``module`` are the *current* module: the one whose code is
    being checked, in which names are looked up and against which
    visibility (D-086) and the defining-module rule of L007 (D-087) are
    decided.  ``eval_const`` / ``declare_fn`` / ``declare_extern`` /
    ``check_fn_body`` switch to the symbol's module (``enter`` / ``leave``)
    and back, so evaluating a constant of another module on demand looks
    its names up where it was written."""

    def __init__(self, module: ast.Module, scope: R.ModuleScope, diags: Diagnostics,
                 embeds: EM.EmbedSession | None = None):
        self.module = module
        self.scope = scope
        self.entry = scope
        graph = scope.graph
        if graph is None:
            graph = R.standalone_graph(scope)
        self.graph = graph
        self.diags = diags
        # (code, file, start, end) of errors that lookups repeated on the
        # same expression (type_path is asked more than once) report once.
        self.reported_once: set[tuple[str, str, int, int]] = set()
        # The parameters declared so far while a signature is evaluated, for
        # `i: xs.Index` (decisions D-122); None outside signatures.
        self.sig_params: dict[str, T.Type] | None = None
        # The spans of the parameters in ``sig_params`` (C008 for one in an
        # array length, D-144); None outside a signature.
        self.sig_param_spans: dict[str, Span] | None = None
        self.structs: list[T.StructType] = []
        # User enums and the built-in Option/Result instances (D-067), in
        # creation order; ``nominals`` lists user structs and enums in
        # creation order (their associated consts are evaluated in it).
        self.enums: list[T.EnumType] = []
        self.nominals: list[T.Type] = []
        # Option(T) / Result(T, E) instances by argument (identity equality).
        self.option_memo: dict[T.Type, T.EnumType] = {}
        self.result_memo: dict[tuple[T.Type, T.Type], T.EnumType] = {}
        # struct/enum uid -> associated symbols in declaration order
        self.struct_assoc_order: dict[int, list[R.Symbol]] = {}
        self.fn_order: list[R.FnSymbol] = []
        self.extern_order: list[R.ExternFnSymbol] = []
        self.link_libs: list[str] = []
        self.main: hir.HFunction | None = None
        # Top-level items (their attributes are checked once, in run()).
        self.top_items: set[ast.Item] = set()
        # Type sizes are known once every struct is complete and none is
        # recursive (T019); T021 is reported once per type (D-066).
        self.layout_ready = False
        self.has_recursive_struct = False
        self.too_large_reported: set[str] = set()
        # False once an error was left to a P005 already reported for a
        # constant index past an array's end (``hir.HProgram.lowerable``).
        self.lowerable = True
        # The constant topics of the pipelines checked (``hir.HProgram.
        # literal_topics``, decisions D-134): (the `|>` token, the literal).
        self.literal_topics: list[tuple[Span, hir.HExpr]] = []
        # While a body evaluates a type (``BodyChecker.eval_type`` /
        # ``type_path``): its pipelines and closure topic, which the
        # array lengths and `Range` bounds in the type see, so that `_`
        # there is that topic (a literal folds; D-134).
        self.type_topics: list["TopicCtx"] = []
        self.type_closure_topic: "TopicCtx | None" = None
        # Consts whose cycle was reported (T018): one error per cycle, even
        # though the type evaluator may look at the cyclic name twice.
        self.cycle_reported: set[str] = set()
        # The call functions of closure literals (decisions D-091), in the
        # order their bodies were checked; numbered for their link names.
        self.closure_fns: list[hir.HFunction] = []
        self.closure_count = 0
        # Inferred error sets `f.Error` (phase 3c, decisions D-124), in
        # creation order; resolved on demand and finally in `run`.
        self.error_sets: list[T.EnumType] = []
        # `@recursive` functions with an explicit `E!T` result: E must have
        # the variant `StackExhausted`, checked once every set is resolved
        # (`check_recursive_results`, phase 3d, D-128).
        self.recursive_results: list[tuple[R.FnSymbol, ast.Attribute]] = []
        # (set uid, span start) of T030 errors already reported; (set uid,
        # body serial) of T031 errors: one per set per body, its other uses
        # in that body report nothing more (no cascade).
        self.set_errors_reported: set[tuple[int, str, int]] = set()
        self.t031_reported: set[tuple[int, int]] = set()
        # The bodies being checked, outermost first (a body checked early
        # because another one needs its error set is nested, D-124): each
        # one's function, serial number, and -- for an early check -- the
        # set that was needed and the use that needed it (T031 notes).
        self.checking_fns: list[R.FnSymbol] = []
        self.checking_serials: list[int] = []
        self.checking_needs: list[T.EnumType | None] = []
        self.checking_needed_at: list[Span | None] = []
        self.body_serial = 0
        # The set ``try_resolve`` is resolving and the use that needs it (the
        # reason for the early checks it starts), and the chain of sets it
        # last found blocked: ``block_chain[0]`` takes errors from
        # ``block_chain[1]`` (at ``block_via[0]``), ..., the last one's
        # function is being checked.
        self.resolve_need: T.EnumType | None = None
        self.resolve_at: Span | None = None
        self.block_chain: list[T.EnumType] = []
        self.block_via: list[Span | None] = []
        # False until every signature is declared (phase 3): constants,
        # struct fields and enum payloads cannot name an inferred error set
        # (T015, D-124); True inside an extern block's signatures (T015).
        self.sigs_declared = False
        self.in_extern_sig = False
        # Module-level and associated constants being evaluated (phase 4a):
        # they cannot name an inferred error set (T015, D-124); a function
        # body checked on demand for one of them (D-143) can.
        self.const_inits = 0
        # Phase 4a (comptime; decisions D-135..D-143): the instances of
        # functions with comptime parameters by key (the template's link
        # name + the canonical argument text), and in creation order; the
        # instantiations being checked, outermost first (the depth limit,
        # C002 notes); the symbol of every declared function (the
        # interpreter asks for bodies by `hir.HFunction`: lookups only);
        # the site of every top-level evaluation run (for tests and tools).
        self.instances: dict[str, R.FnSymbol] = {}
        self.instance_order: list[R.FnSymbol] = []
        self.instantiating: list[tuple[str, Span]] = []
        self.hfn_syms: dict[hir.HFunction, R.FnSymbol] = {}
        self.evaluations: list[Span] = []
        # (callee name, instance signature) of every call of a function with
        # comptime parameters (``hir.HProgram.instance_calls``, for tools).
        self.instance_calls: list[tuple[Span, str]] = []
        # Functions whose signature cycle (T018) was reported.
        self.sig_cycles: set[str] = set()
        # Phase 4b (generics; decisions D-145..D-150).  ``type_keys``: the
        # identity numbers of nominal types in instance keys; ``memo``: the
        # memoized comptime calls of functions returning `type` by
        # (function, canonical argument text); ``memo_depth``: how many run
        # now (the types they made are checked for T019 / T021 once none
        # does, ``pending_types``); ``link_owners`` / ``type_owners``: the
        # keys that spelled each instance link name / constructed type name,
        # in creation order (the `#k` suffixes); ``lazy_fns``: members of
        # constructed types whose bodies are checked once used, in order of
        # first use; ``constructed``: every type a constructor call made;
        # ``ctor_cache``: a type-constructor call already evaluated in a
        # scope (type positions look at one expression more than once);
        # ``prechecks``: the pre-check functions of `pub` generics.
        self.type_keys = CT.TypeKeys()
        self.memo: dict[tuple, CT.MemoEntry] = {}
        self.memo_depth = 0
        self.pending_types: list[T.Type] = []
        self.sizes_checked = False
        self.link_owners: dict[str, list[str]] = {}
        self.type_owners: dict[str, list[str]] = {}
        self.lazy_fns: list[R.FnSymbol] = []
        self.constructed: list[T.Type] = []
        self.made_at: dict[int, Span] = {}
        self.made_arg_spans: dict[int, dict[str, Span]] = {}
        # (id of a template, parameter index): its comptime parameter's type
        # is being evaluated (a type that calls the template is T018).
        self.param_types_evaluating: set[tuple[int, int]] = set()
        self.ctor_cache: dict[ast.Expr, list[tuple]] = {}
        self.prechecks: list[hir.HFunction] = []
        self.prechecking = 0
        self.type_calls: list[tuple[Span, T.Type]] = []
        self.member_uses: list[tuple[Span, object]] = []
        # Phase 4c (reflection, decisions D-154): the soft built-in types
        # (``TypeKind``, ``Field``, ``Variant``, ``Decl``), made on first
        # use; the structs and enums whose fields / payloads are being
        # evaluated (``T.size`` of one is T018); the reflection uses, for
        # tools (the member's span, the type, the member, its value text).
        self.reflect_b: RF.Builtins | None = None
        # Phase 4e (spec 6.4, decisions D-170, D-171): the built-in types of
        # macros (`AstKind`, `TokenTree`, `CallNode`, ...), made on first use.
        self.meta_b: MC.MetaBuiltins | None = None
        # Uses of a built-in name of macros that an on-demand import of the
        # module also supplies (it never does, D-109): (span, name, import)
        # for a note on an error there (decisions D-179).
        self.soft_shadows: list[tuple[Span, str, str]] = []
        # > 0 while the definition check of a template whose comptime
        # parameters hold code runs (D-170): its comptime evaluations are
        # skipped (the parameters have no values); real work it causes
        # (another body, a constant) runs with the count saved at 0.
        self.defn_checks = 0
        self.defining: set[int] = set()
        self.reflect_uses: list[tuple[Span, T.Type, str, str]] = []
        # `@compile_error` messages evaluated (phase 4c, D-157) and the types
        # `@This()` named (D-158), for tools.
        self.compile_errors: list[tuple[Span, str]] = []
        self.this_uses: list[tuple[Span, T.Type]] = []
        # Phase 4d (`@embed_file`, decisions D-162..D-166): the files read in
        # this compilation (each real path at most once, ``embed.
        # EmbedSession``; the language server passes one over its own
        # cache), the files embedded by (printed, real) path -> bytes
        # (``HProgram.embedded_files``), each call checked for tools, and the
        # call sites whose C004 / D003 was reported (once each).
        if embeds is None:
            embeds = EM.EmbedSession()
        self.embeds = embeds
        self.embedded: dict[tuple[str, str], int] = {}
        self.embed_uses: list[tuple[Span, T.Type, str, str]] = []
        self.embed_reported: set[tuple[str, int, int, bool]] = set()
        # Phase 4f (macro calls, splicing and hygiene; decisions D-180..D-189):
        # every expansion and `gensym` context in creation order (the id of
        # one is its index + 1: the hygiene context of the identifiers it
        # made); the expansions whose macro call is being evaluated
        # (``std.meta.ident`` / ``gensym`` use the innermost); the quota the
        # next top-level evaluation shares (``run_comptime``); the expansions
        # of type positions by call and scope (a type is evaluated more than
        # once); for tools, each expansion (call, signature, text) and the
        # spans of the raw `{ ... }` arguments read as `Tokens`.
        self.expansions: list[MC.Expansion] = []
        self.expanding: list[MC.Expansion] = []
        self.quota_state: MC.QuotaState | None = None
        self.type_expansions: dict[ast.Expr, list[tuple[object, ast.Node | None]]] = {}
        self.expansion_uses: list[tuple[Span, Span, str, str]] = []
        self.raw_token_args: list[Span] = []
        # A module-level macro call of the module being expanded failed, so
        # a later call of a name nothing defines is no N001 (a cascade).
        self.macro_item_failed = False
        # Phase 4g (interfaces; spec 3.5, 6.2; decisions D-191..D-198): every
        # interface made, in creation order (``iface_defaults_next``: those
        # whose default methods were checked); member signatures by
        # (declaration, `Self` type); satisfaction by (interface, type,
        # module) and how often the memo answered (tests); the default-method
        # instances by (default, type) and their templates by default; the
        # opaque `W.Item` types; the member stubs a definition check calls;
        # for tools, each use of an interface member: (name span, interface,
        # member name).
        self.interfaces: list[T.InterfaceType] = []
        self.iface_defaults_next = 0
        self.sig_memo: dict[tuple, MemberSig | None] = {}
        self.satisfy_memo: dict[tuple, list[Mismatch]] = {}
        self.satisfy_hits = 0
        self.default_instances: dict[str, R.FnSymbol] = {}
        self.default_templates: dict[tuple[int, int], R.FnSymbol] = {}
        self.item_params: dict[tuple[int, str], T.ParamType] = {}
        self.member_stubs: dict[tuple, hir.HFunction] = {}
        self.iface_uses: list[tuple[Span, T.InterfaceType, str]] = []
        # Decisions D-199: the `W.Item` types a leading `comptime
        # assert_free(W.Item)` frees, by (parameter uid, name); the member
        # each constrained use of a definition check resolved to, by (the
        # generic or default template, the use's AST node), which every
        # instance then uses (``MemberBinding``); the generic or default
        # whose definition check is recording them (innermost last).
        self.free_items: set[tuple[int, str]] = set()
        self.sig_unknown: set[tuple] = set()
        self.defaults_checked: set[tuple[int, int]] = set()
        self.member_bindings: dict[tuple[int, int], MemberBinding] = {}
        self.binding_owner: list[int] = []
        # Phase 4h (`dyn I` views; decisions D-200..D-203): the slots of
        # each interface's tables by interface uid; the tables by (interface
        # uid, type key) and in creation order; for tools, each conversion
        # and call through a view (``hir.HProgram.view_uses``).
        self.view_infos: dict[int, ViewInfo] = {}
        self.vtables: dict[tuple[int, str], hir.HVTable] = {}
        self.vtable_list: list[hir.HVTable] = []
        self.vtable_failed: set[tuple[int, str]] = set()
        self.view_uses: list[tuple[Span, T.Type, T.Type | None, str]] = []

    def error(self, code: str, message: str, span: Span | None, label: str = "",
              help: str | None = None, secondary: list[Label] | None = None,
              notes: list[str] | None = None) -> None:
        self.diags.error(code, message, span, label=label, secondary=secondary,
                         notes=notes, help=help)

    def report_once(self, code: str, message: str, span: Span, label: str = "",
                    help: str | None = None, secondary: list[Label] | None = None) -> None:
        key = (code, span.file.path, span.start, span.end, self.prechecking > 0)
        if key in self.reported_once:
            return
        self.reported_once.add(key)
        self.error(code, message, span, label=label, help=help, secondary=secondary)

    # -- the current module (decisions D-085) --------------------------------

    def enter(self, ms: R.ModuleScope | None) -> R.ModuleScope:
        """Make ``ms`` the current module; returns the previous one for
        ``leave``.  ``None`` keeps the current module."""
        prev = self.scope
        if ms is not None:
            self.scope = ms
            self.module = ms.module
        return prev

    def leave(self, prev: R.ModuleScope) -> None:
        self.scope = prev
        self.module = prev.module

    # -- driver ------------------------------------------------------------

    def run(self) -> hir.HProgram:
        # Comptime code nests: 128 instantiations, 1,000 comptime calls
        # (phase 4a, D-141, D-142).  In-process callers get the driver's
        # recursion budget (D-045).
        old_limit = sys.getrecursionlimit()
        if old_limit < CT.PYTHON_RECURSION:
            sys.setrecursionlimit(CT.PYTHON_RECURSION)
        try:
            return self.run_phases()
        finally:  # also when 50 errors abort the compile (TooManyErrors)
            if old_limit < CT.PYTHON_RECURSION:
                sys.setrecursionlimit(old_limit)

    def run_phases(self) -> hir.HProgram:
        modules = self.graph.modules
        # 0. module-level macro calls, per module in source order, before
        # anything else is checked: the items they generate join the module
        # (phase 4f, spec 6.4, decisions D-183); a module's imports first, so
        # a macro another module's macro call generates can be called here
        macro_state: dict[int, int] = {}
        for ms in modules:
            self.expand_module_macros(ms, macro_state)
        self.bind_pending_imports()
        # 1. items that are not supported yet, attributes
        for ms in modules:
            prev = self.enter(ms)
            self.check_attrs(ms.module.attrs)  # trailing module-level `@link(...)`
            for item in ms.module.items:
                self.top_items.add(item)
                self.check_item_kind(item)
                self.check_attrs(item.attrs, item_attr_kinds(item))
            self.leave(prev)
        # 2. constants: creates struct types, folds integer constants
        for ms in modules:
            for sym in ms.order:
                if isinstance(sym, R.ConstSymbol):
                    self.eval_const(sym, sym.name_span)
        i = 0
        while i < len(self.nominals):
            nt = self.nominals[i]
            assert isinstance(nt, (T.StructType, T.EnumType))
            for asym in self.struct_assoc_order[nt.uid]:
                if isinstance(asym, R.ConstSymbol):
                    self.eval_const(asym, asym.name_span)
            i += 1
        # Module-level `comptime { ... }` items: once each, in module order
        # then source order (phase 4a, decisions D-137).
        for ms in modules:
            for item in ms.module.items:
                if isinstance(item, ast.ComptimeItem):
                    prev = self.enter(ms)
                    self.eval_comptime_item(item)
                    self.leave(prev)
        self.check_recursive_structs()
        self.check_struct_sizes()
        # 3. signatures, module by module in source order (associated fns
        # after their struct)
        for ms in modules:
            self.collect_module_fns(ms)
        for fsym in self.fn_order:
            self.declare_fn(fsym)
        for esym in self.extern_order:
            self.declare_extern(esym)
        self.sigs_declared = True
        # Only the entry module's `main` is the program's entry point.
        main_sym = self.entry.lookup("main")
        if main_sym is not None and self.graph.entry_main:
            self.check_main(main_sym)
        elif main_sym is None and self.graph.entry_main and "main" in self.entry.item_imports:
            # `import util.main` in the entry module: the program's `main`
            # must be declared there (D-109), not imported.
            imp = self.entry.item_imports["main"]
            self.error("T013", "the program's `main` must be declared in the entry module, not imported",
                       imp.decl.span, label="imports a `main`",
                       help="declare `pub fn main() i32 { ... }` in the entry module and call the imported "
                            "function from it (decisions D-016, D-109)")
        self.check_extern_names()
        # 4. the generic linear pre-check of the `pub` generics (phase 4b,
        # spec 6.2, decisions D-148), first, so that the errors of their
        # instances never hide a library author's C003 (the 50-error limit);
        # what real work it causes reports normally (D-153)
        self.run_prechecks()
        # 5. bodies (a body whose inferred error set another body needs is
        # checked when it is needed; D-124), the members of constructed
        # types that were used, then the error sets left unresolved: those
        # of mutually recursive functions
        for fsym in self.fn_order:
            self.check_fn_body(fsym, None, None)
        self.check_lazy_fns()
        self.check_interface_defaults()  # interfaces type constructors made since (phase 4g)
        self.check_lazy_fns()
        self.resolve_all_error_sets()
        self.check_recursive_results()
        # 6. the brace arguments of code no phase checked (phase 4f, D-190)
        self.check_unread_groups()
        functions = []
        comptime_fns: list[hir.HFunction] = []
        for fsym in self.fn_order:
            # Comptime-only functions are never lowered; a function with
            # comptime parameters only through its instances (D-137, D-142).
            if fsym.hfn is not None and not fsym.comptime_only and not fsym.is_template:
                functions.append(fsym.hfn)
            elif fsym.hfn is not None and fsym.comptime_only and fsym.hfn.body is not None:
                comptime_fns.append(fsym.hfn)  # for tools (phase 4e)
        for isym in self.instance_order:
            if (isym.hfn is not None and not isym.comptime_only and not self.precheck_only_fn(isym)
                    and not isym.body_deferred):
                functions.append(isym.hfn)
            elif (isym.hfn is not None and isym.comptime_only and isym.hfn.body is not None
                  and not self.precheck_only_fn(isym)):
                comptime_fns.append(isym.hfn)  # an instance of a comptime-only template, for tools (D-179)
        for lsym in self.lazy_fns:
            # Members of constructed types, in order of first use (D-146).
            if lsym.hfn is not None and not lsym.comptime_only and not lsym.is_template:
                functions.append(lsym.hfn)
        for cfn in self.closure_fns:
            if not cfn.precheck:
                functions.append(cfn)
        externs = []
        for esym in self.extern_order:
            if esym.hext is not None:
                externs.append(esym.hext)
        # A pre-check-only type (D-148) and a comptime-only one (a `type`
        # field, D-145) are never laid out or compiled.
        structs: list[T.StructType] = []
        for st in self.structs:
            if not T.contains_param(st) and not contains_comptime_only(st):
                structs.append(st)
        enums: list[T.EnumType] = []
        for et in self.enums:
            if not T.contains_param(et) and not contains_comptime_only(et):
                enums.append(et)
        self.note_soft_shadows()
        return hir.HProgram(functions=functions, externs=externs, structs=structs, comptime_fns=comptime_fns,
                            main=self.main, link_libs=list(self.link_libs), enums=enums,
                            lowerable=self.lowerable, literal_topics=list(self.literal_topics),
                            instance_calls=list(self.instance_calls), prechecks=list(self.prechecks),
                            constructed=list(self.constructed), type_calls=list(self.type_calls),
                            member_uses=list(self.member_uses), reflect_uses=list(self.reflect_uses),
                            this_uses=list(self.this_uses), compile_errors=list(self.compile_errors),
                            embedded_files=self.embedded_list(), embed_uses=list(self.embed_uses),
                            expansions=list(self.expansion_uses), raw_token_args=list(self.raw_token_args),
                            vtables=list(self.vtable_list), view_uses=list(self.view_uses))

    def precheck_only_fn(self, sym: R.FnSymbol) -> bool:
        """An instance made by the generic pre-check (a type argument is a
        ``ParamType``): never compiled (decisions D-148)."""
        for _name, cv in sym.comptime_binds:
            if cv.kind == "type" and cv.type_value is not None and T.contains_param(cv.type_value):
                return True
            if cv.kind == "opaque":
                return True
        return isinstance(sym.owner, (T.StructType, T.EnumType)) and sym.owner.precheck_only

    # -- the generic linear pre-check (phase 4b, spec 6.2, decisions D-148) --

    def run_prechecks(self) -> None:
        """Every `pub` / `pub(package)` generic -- a fn with a ``comptime T:
        type`` parameter -- is checked once at its definition, even when
        nothing instantiates it, with each type parameter an opaque linear
        ``types.ParamType`` (spec 6.2): a fn's body directly, a type
        constructor's by making its type with them and checking its `pub`
        associated fns.  Their L-codes become C003; anything else they
        report is dropped (and their CIR is not checked then)."""
        order = list(self.fn_order)
        for fsym in order:
            d = fsym.decl
            if not isinstance(d, ast.FnDecl) or d.body is None or d.is_extern:
                continue
            self.probe_constraints(fsym)
            if (fsym.constrained or fsym.late_constraint) and not returns_type(d):
                # A constrained generic, `pub` or not, is checked in full at
                # its definition, which includes the linear pre-check (phase
                # 4g, spec 6.2, decisions D-196).
                self.ensure_definition_checked(fsym)
                if fsym.constrained or not (fsym.is_pub or fsym.pub_package) or not has_type_params(d):
                    continue
            if fsym.constrained and returns_type(d):
                # A constrained type constructor, `pub` or not: its type made
                # with the constrained parameters, each member checked at
                # the definition (D-199).
                self.precheck_constructor(fsym, True)
                continue
            if not (fsym.is_pub or fsym.pub_package) or not has_type_params(d):
                continue
            if fsym.body_errors and not fsym.is_template:
                continue
            if returns_type(d):
                self.precheck_constructor(fsym, False)
            else:
                self.precheck_fn(fsym)
        # The default methods of the interfaces made so far (phase 4g).
        self.check_interface_defaults()

    def assert_free_shadowed(self, sym: R.FnSymbol) -> bool:
        """A declaration named ``assert_free`` is visible in ``sym``'s body,
        so its calls are not the built-in's (decisions D-149)."""
        if sym.env is not None and sym.env.lookup("assert_free") is not None:
            return True
        d = sym.decl
        if isinstance(d, ast.FnDecl):
            for p in d.params:
                if p.name == "assert_free":
                    return True
        prev = self.enter(sym.module)
        found = self.lookup_name("assert_free", None) is not None
        self.leave(prev)
        return found

    def exempt_params(self, sym: R.FnSymbol) -> set[str]:
        """The type parameters a leading ``comptime assert_free(T)`` of
        ``sym``'s body exempts from the pre-check (spec 6.2, D-149)."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if self.assert_free_shadowed(sym):
            return set()
        return leading_assert_free(d)

    def precheck_binds(self, sym: R.FnSymbol,
                       exempt: set[str]) -> tuple[list[tuple[str, R.ConstValue]], list[str]]:
        """The comptime parameters of ``sym`` as the pre-check binds them:
        a type parameter a fresh ``ParamType`` (linear unless ``exempt``
        names it: a leading ``comptime assert_free(T)``), a value parameter
        an opaque value of its type; and the names of the linear ones."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        binds: list[tuple[str, R.ConstValue]] = []
        linear: list[str] = []
        scope = R.LocalScope(sym.env)
        for p in d.params:
            if not p.is_comptime:
                continue
            prev = self.enter(sym.module)
            first = len(self.diags.items)
            self.begin_precheck()
            pty, cons = self.comptime_param_type(p.ty, sym.owner, scope)
            self.end_precheck()
            self.leave(prev)
            # What the opaque parameters make fail is the instances' to
            # report; real work it caused (a type constructor's memoized
            # evaluation, `Mk(u8)`) reports as anywhere else (D-161).
            drop_precheck_errors(self.diags, first)
            if isinstance(pty, T.TypeType):
                # A constrained parameter has its interface's members
                # (phase 4g, decisions D-195).
                pt = T.ParamType(p.name, p.name not in exempt, cons)
                if pt.linear:
                    linear.append(p.name)
                cv = R.ConstValue("type", T.TYPE, type_value=pt)
            else:
                cv = R.ConstValue("opaque", pty)
            cv.is_param = True
            binds.append((R.hkey(p.name, p.hygiene), cv))
            if p.name != "_":
                scope.define(R.hkey(p.name, p.hygiene), cv)
        return binds, linear

    def precheck_fn(self, sym: R.FnSymbol) -> None:
        """The pre-check function of the generic fn ``sym`` (D-148)."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        binds, linear = self.precheck_binds(sym, self.exempt_params(sym))
        if len(linear) == 0:
            return  # every type parameter is `assert_free`: nothing to pre-check
        inst = R.FnSymbol(sym.name, sym.name_span, d, sym.owner, sym.qual_name)
        inst.module = sym.module
        inst.is_pub = sym.is_pub
        inst.pub_package = sym.pub_package
        inst.template = sym
        inst.env = sym.env
        inst.comptime_binds = binds
        inst.precheck = True
        inst.link_symbol = R.link_name(sym) + "(precheck)"
        self.precheck_body(inst, linear)

    def precheck_body(self, inst: R.FnSymbol, linear: list[str], full: bool = False) -> None:
        """Check the signature and body of the pre-check function ``inst``
        and report its linearity errors as C003 (``precheck_errors``); a
        body it could fully type is lowered and checked on CIR later.  What
        real work it causes reports normally (``begin_real``).  ``full``: a
        full definition check (phase 4g, D-199), whose other errors are real
        too."""
        first = len(self.diags.items)
        n_closures = len(self.closure_fns)
        self.diags.limit_suspended += 1
        self.begin_precheck()
        dropped = True
        try:
            self.declare_fn(inst)
            hfn = inst.hfn
            if hfn is not None:
                hfn.precheck = True
                hfn.precheck_params = list(linear)
                self.check_fn_body(inst, None, None)
        finally:
            self.end_precheck()
            unavailable = inst.hfn is not None and inst.hfn.unavailable_linear
            if unavailable:
                # `comptime if T.linear { @compile_error(..) }` was taken: the
                # function is unavailable for a linear `T`, so nothing the
                # pre-check found matters (spec 6.2, decisions D-159).
                drop_precheck_errors(self.diags, first)
            dropped = precheck_errors(self.diags, first, inst.qual_name, inst.name_span, linear, full)
            self.diags.resume_limit()
        hfn = inst.hfn
        if hfn is not None and hfn.unavailable_linear:
            return
        k = n_closures
        while k < len(self.closure_fns):
            cfn = self.closure_fns[k]
            if cfn.precheck:
                # A closure made by the pre-check (not one of a real
                # instance it made): never compiled.
                cfn.precheck_params = list(linear)
                if not dropped:
                    self.prechecks.append(cfn)
            k += 1
        if not dropped and hfn is not None and hfn.body is not None:
            self.prechecks.append(hfn)

    def begin_precheck(self) -> None:
        """What is reported from now on belongs to the generic pre-check
        (``Diagnostic.precheck``, decisions D-148)."""
        self.prechecking += 1
        self.diags.precheck_depth += 1

    def end_precheck(self) -> None:
        self.prechecking -= 1
        self.diags.precheck_depth -= 1

    def begin_real(self) -> int:
        """Real work the generic pre-check causes -- a real instance (even
        of the generic being pre-checked), a constant, a real type
        constructor's evaluation -- reports as it would anywhere else: its
        errors are never dropped or made C003s (decisions D-148).  Returns
        what ``end_real`` restores."""
        saved = self.prechecking
        self.prechecking = 0
        self.diags.precheck_depth = 0
        return saved

    def end_real(self, saved: int) -> None:
        self.prechecking = saved
        self.diags.precheck_depth = saved

    def is_precheck_sym(self, sym: R.FnSymbol) -> bool:
        """``sym`` is checked only for the generic pre-check: a pre-check
        function, an instance with a ``ParamType`` argument, a member of a
        pre-check-only type (decisions D-148)."""
        return sym.precheck or self.precheck_only_fn(sym)

    def precheck_constructor(self, sym: R.FnSymbol, constrained: bool) -> None:
        """A `pub` type constructor (D-148): its type made with opaque type
        parameters (``List(T)``), then each of its `pub` associated fns
        pre-checked like a generic fn.  A leading ``comptime assert_free(T)``
        of the constructor exempts ``T`` for the whole type, one of a method
        for that method (spec 6.2, D-149): the method is then pre-checked in
        a type made with that parameter free.  ``constrained``: a type
        constructor with a constrained parameter, `pub` or not, whose every
        member is checked at the definition like a constrained generic (in
        full when every parameter is constrained; decisions D-199).  For an
        interface constructor its default methods are checked (D-199)."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        base = self.exempt_params(sym)
        made_types: dict[str, tuple[T.Type, list[str]] | None] = {}
        errors_before = self.diags.error_count()
        made = self.precheck_type(sym, base, made_types, constrained)
        if made is None:
            return
        names: list[str] = []
        for p in d.params:
            if p.is_comptime:
                names.append(p.name)
        full = constrained and self.all_params_constrained(sym)
        if isinstance(made[0], T.InterfaceType):
            for m in self.own_defaults(made[0]):
                md = m.default_decl
                assert isinstance(md, ast.FnDecl)
                exempt = set(base)
                if not self.assert_free_shadowed(sym):
                    for name in leading_assert_free(md):
                        if name in names:
                            exempt.add(name)
                it0 = made[0]
                env_linear = made[1]
                if exempt != base:
                    # `comptime assert_free(T)` at the start of the default:
                    # checked in an interface made with `T` free (D-199).
                    other = self.precheck_type(sym, exempt, made_types, constrained)
                    if other is None or not isinstance(other[0], T.InterfaceType):
                        continue
                    it0 = other[0]
                    env_linear = other[1]
                    om = it0.member(m.name)
                    if om is None or om.default_decl is not md:
                        continue
                    m = om
                self.check_default_method(it0, m, env_linear, False)
            return
        for asym in self.struct_assoc_order.get(made[0].uid, []):
            if not isinstance(asym, R.FnSymbol) or not (asym.is_pub or asym.pub_package or constrained):
                continue
            ad = asym.decl
            if not isinstance(ad, ast.FnDecl) or ad.body is None or has_comptime_params(ad):
                continue
            exempt = set(base)
            if not self.assert_free_shadowed(asym):
                for name in leading_assert_free(ad):
                    if name in names:
                        exempt.add(name)
            target = asym
            linear = made[1]
            if exempt != base:
                other = self.precheck_type(sym, exempt, made_types, constrained)
                if other is None:
                    continue  # every type parameter is `assert_free` for this method
                linear = other[1]
                found: R.FnSymbol | None = None
                for osym in self.struct_assoc_order.get(other[0].uid, []):
                    if isinstance(osym, R.FnSymbol) and osym.name == asym.name:
                        found = osym
                if found is None:
                    continue
                target = found
            if target.sig_state != R.SIG_UNDECLARED or target.body_state != R.BODY_UNCHECKED:
                continue
            target.precheck = True
            if constrained:
                self.binding_owner.append(id(sym))
                self.precheck_body(target, linear, full)
                self.binding_owner.pop()
            else:
                self.precheck_body(target, linear)
        if constrained and self.diags.error_count() > errors_before:
            sym.defn_failed = True  # its calls make no instances (no cascade; D-196)

    def all_params_constrained(self, sym: R.FnSymbol) -> bool:
        """Every comptime parameter of the template ``sym`` is a type
        constrained by an interface known at its declaration, and it is no
        member of a type a pre-check made: nothing in its definition check
        is duck-typed (decisions D-199)."""
        if sym.late_constraint or self.scope_holds_param(sym.env):
            return False
        for cp in sym.comptime_params:
            if cp.kind != "type" or cp.constraint is None:
                return False
        return True

    def precheck_type(self, sym: R.FnSymbol, exempt: set[str],
                      made_types: dict[str, "tuple[T.Type, list[str]] | None"],
                      constrained: bool = False) -> "tuple[T.Type, list[str]] | None":
        """The type the constructor ``sym`` makes for the pre-check with
        its type parameters ``ParamType``s, linear unless ``exempt``
        (``List(T)``, never compiled), and the linear ones' names; None if
        there is none to pre-check or it cannot be made (decisions D-148).
        One per exemption set (``made_types``).  ``constrained``: made even
        when no parameter is linear (C006 still applies; D-199); an
        interface constructor makes an interface."""
        names = sorted(exempt)
        key = ",".join(names)
        if key in made_types:
            return made_types[key]
        made_types[key] = None
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        binds, linear = self.precheck_binds(sym, exempt)
        if len(linear) == 0 and not constrained:
            return None
        first = len(self.diags.items)
        self.diags.limit_suspended += 1
        self.begin_precheck()
        made: T.Type | None = None
        try:
            canon: list[str] = []
            shown: list[str] = []
            for name, cv in binds:
                if cv.kind == "type" and cv.type_value is not None:
                    canon.append("type:" + CT.type_key(cv.type_value, self.type_keys))
                    shown.append(name + " = " + str(cv.type_value))
                    if isinstance(cv.type_value, T.ParamType):
                        self.note_free_items(cv.type_value, R.hkey_name(name), exempt)
                else:
                    canon.append("opaque:" + name)
                    shown.append(name + " = ?")
            display = sym.qual_name + "(" + ", ".join(shown) + ")"
            ok = True
            for _name, cv in binds:
                if cv.kind == "opaque":
                    ok = False  # its type would need the values (D-148)
            if ok and self.ensure_declared(sym, sym.name_span):
                inst = self.instantiate(sym, binds, ",".join(canon), display, sym.name_span, ",".join(canon), {})
                if inst is not None and inst.hfn is not None and not inst.hfn.unavailable_linear:
                    # (A constructor whose own body takes `comptime if T.linear
                    # { @compile_error(..) }` makes no type for a linear `T`:
                    # nothing to pre-check, D-159, D-161.)
                    call = hir.HCall(inst.hfn.ret, sym.name_span, inst.hfn, [])
                    errors_before = self.diags.error_count()
                    res = self.finish_comptime(call, len(self.diags.items), errors_before, sym.name_span,
                                               f"making the type of `{sym.qual_name}` for the linear pre-check")
                    if res.ok and isinstance(res.value, CT.VType):
                        made = res.value.ty
        finally:
            self.end_precheck()
            precheck_errors(self.diags, first, sym.qual_name, sym.name_span, linear)
            self.diags.resume_limit()
        if not isinstance(made, (T.StructType, T.EnumType, T.InterfaceType)):
            return None
        out = (made, linear)
        made_types[key] = out
        return out

    def check_lazy_fns(self) -> None:
        """The bodies of the members of constructed types that were used
        (decisions D-146), in order of first use; checking one may use more."""
        i = 0
        while i < len(self.lazy_fns):
            self.check_fn_body(self.lazy_fns[i], None, None)
            i += 1

    def use_fn(self, sym: R.FnSymbol, span: Span | None = None) -> None:
        """``sym`` is called or used as a value: a member of a constructed
        type (``lazy``) gets its body checked and emitted (decisions D-146);
        not one of a pre-check-only type (D-148), nor a template (only its
        instances are)."""
        if not sym.lazy or sym.lazy_queued or sym.is_template:
            return
        if isinstance(sym.owner, (T.StructType, T.EnumType)) and sym.owner.precheck_only:
            return
        if self.prechecking > 0:
            return  # a use by the generic pre-check is no real use (D-161)
        sym.lazy_queued = True
        sym.first_use = span  # named by the member note (phase 4c: a C011 names the call, D-157)
        sym.first_use_notes = self.instance_chain_notes()  # used inside an instance: its notes too (D-161)
        self.lazy_fns.append(sym)

    def collect_module_fns(self, ms: R.ModuleScope) -> None:
        """The fns and externs of module ``ms``, in source order."""
        for item in ms.module.items:
            if isinstance(item, ast.FnDecl):
                sym = ms.lookup(self.item_key(item.name, item.hygiene))
                if isinstance(sym, R.FnSymbol) and sym.decl is item:
                    self.collect_fn(sym)
                elif isinstance(sym, R.ExternFnSymbol) and sym.decl is item:
                    self.collect_extern(sym)
            elif isinstance(item, ast.ConstDecl):
                sym = ms.lookup(self.item_key(item.name, item.hygiene))
                if isinstance(sym, R.ConstSymbol) and sym.decl is item and sym.struct is not None:
                    self.collect_struct_fns(sym.struct)
                elif isinstance(sym, R.ConstSymbol) and sym.decl is item and sym.enum is not None:
                    self.collect_struct_fns(sym.enum)
            elif isinstance(item, ast.ExternBlock):
                for fn in item.fns:
                    sym = ms.lookup(fn.name)
                    if isinstance(sym, R.ExternFnSymbol) and sym.decl is fn:
                        self.collect_extern(sym)

    def item_key(self, name: str, hyg: int) -> str:
        """The key a module item is kept under: its name, or for one a
        macro generated under a `gensym` name ``resolve.hkey`` (D-185)."""
        g = self.expansion(hyg)
        if g is not None and g.kind == "gensym":
            return R.hkey(name, hyg)
        return name

    def collect_fn(self, sym: R.FnSymbol) -> None:
        self.fn_order.append(sym)

    def collect_extern(self, sym: R.ExternFnSymbol) -> None:
        self.extern_order.append(sym)

    def collect_struct_fns(self, st: T.Type) -> None:
        """The associated fns of a struct or enum (and of the types nested in
        its body), in declaration order."""
        assert isinstance(st, (T.StructType, T.EnumType))
        for asym in self.struct_assoc_order[st.uid]:
            if isinstance(asym, R.FnSymbol):
                self.collect_fn(asym)
            elif isinstance(asym, R.ConstSymbol) and asym.struct is not None:
                self.collect_struct_fns(asym.struct)
            elif isinstance(asym, R.ConstSymbol) and asym.enum is not None:
                self.collect_struct_fns(asym.enum)

    # -- built-in Option / Result (decisions D-067) -------------------------

    def option_of(self, payload: T.Type) -> T.Type:
        """``?payload``: the nullable pointer ``?*T`` for a raw pointer
        payload (D-060), else the memoized ``Option(payload)`` enum."""
        if is_err(payload):
            return ERR
        if isinstance(payload, T.RawPtrType) and not payload.nullable:
            return T.RawPtrType(payload.pointee, payload.mut, True)
        et = self.option_memo.get(payload)
        if et is None:
            et = T.make_option(payload)
            self.option_memo[payload] = et
            self.enums.append(et)
        return et

    def result_of(self, ok: T.Type, err: T.Type) -> T.Type:
        """``err!ok``: the memoized ``Result(ok, err)`` enum."""
        if is_err(ok) or is_err(err):
            return ERR
        key = (ok, err)
        et = self.result_memo.get(key)
        if et is None:
            et = T.make_result(ok, err)
            self.result_memo[key] = et
            self.enums.append(et)
        return et

    def check_item_kind(self, item: ast.Item) -> None:
        if isinstance(item, ast.ImportDecl):
            pass  # resolved by `resolve` (decisions D-084)
        elif isinstance(item, ast.TestDecl):
            self.error("T015", "`test` blocks are not supported yet (phase 5)", item.span)
        elif isinstance(item, ast.ComptimeItem):
            pass  # evaluated after the constants (`eval_comptime_item`, phase 4a)
        elif isinstance(item, ast.MacroItem):
            pass  # expanded first (`expand_macro_items`, phase 4f)
        elif isinstance(item, ast.FnDecl):
            if not item.is_extern and item.body is None:
                # Parser recovery produced a body-less fn; it reported already.
                pass
        elif isinstance(item, ast.ExternBlock):
            if item.abi != "c":
                self.error("T015", f"extern ABI \"{item.abi}\" is not supported; only \"c\"",
                           item.span)

    def check_attrs(self, attrs: list[ast.Attribute], allowed: tuple[str, ...] = ()) -> None:
        """``@link`` anywhere; the attributes in ``allowed`` belong to the
        item and are checked with it (``@recursive`` on a function with a
        body by ``recursive_attr``, ``@stack_hint`` on an extern function by
        ``stack_hint_attr``; phase 3d, decisions D-128, D-130)."""
        for a in attrs:
            if a.name == "link":
                ok = len(a.args) == 1 and isinstance(a.args[0], ast.StrLit) and len(a.kwargs) == 0
                if ok:
                    lit = a.args[0]
                    assert isinstance(lit, ast.StrLit)
                    self.link_libs.append(lit.value.decode("utf-8", errors="replace"))
                else:
                    self.error("T001", "`@link` expects one string argument: `@link(\"z\")`", a.span)
            elif a.name in allowed:
                pass
            elif a.name == "recursive":
                self.error("T015", "`@recursive` applies only to functions with a body", a.span,
                           label="not a function",
                           help="write `@recursive(max_depth = N)` before a `fn` declaration (decisions D-128)")
            elif a.name == "stack_hint":
                self.error("T015", "`@stack_hint` applies only to extern functions", a.span,
                           label="not an extern function",
                           help="write `@stack_hint(N)` before an `fn` inside an `extern \"c\" { ... }` block "
                                "(decisions D-130)")
            else:
                self.error("T015", f"attribute `@{a.name}` is not supported yet", a.span,
                           help="supported: `@link(\"lib\")`, `@recursive(max_depth = N)` on functions, "
                                "`@stack_hint(N)` on extern functions")

    def attr_int(self, e: ast.Expr, owner: T.Type | None) -> tuple[str, int]:
        """An integer constant argument of an attribute (any integer type
        or untyped): ("int", value); ("error", 0) when evaluating it
        reported an error; ("other", 0) when it is no integer constant (the
        caller reports that)."""
        if isinstance(unparen(e), ast.StrLit):
            return ("other", 0)  # never a constant here (strings are static data)
        before = self.diags.error_count()
        res = self.comptime_eval(e, None, owner, None, e.span, "evaluating this attribute argument")
        # A fold that failed (`3 / 0`: P002) leaves a placeholder: the error
        # was reported, nothing more is (no cascade).
        if not res.ok or self.diags.error_count() > before:
            return ("error", 0)
        if is_int_value(res.value) and (is_comptime_int(res.ty) or isinstance(res.ty, T.IntType)):
            assert isinstance(res.value, int)
            return ("int", res.value)
        return ("other", 0)

    def recursive_attr(self, d: ast.FnDecl, owner: T.Type | None) -> tuple[ast.Attribute, int] | None:
        """The ``@recursive(max_depth = N)`` attribute of ``d`` and N (0 after
        reporting an error in it), or None (spec 5.5; decisions D-128)."""
        found: ast.Attribute | None = None
        depth = 0
        for a in d.attrs:
            if a.name != "recursive":
                continue
            if found is not None:
                self.error("T032", "`@recursive` is given twice", a.span, label="second `@recursive`",
                           secondary=[Label(found.span, "first given here")])
                continue
            found = a
            ok = len(a.args) == 0 and len(a.kwargs) == 1 and a.kwargs[0][0] == "max_depth"
            if not ok:
                self.error("T001", "`@recursive` expects one argument `max_depth = N`: `@recursive(max_depth = 64)`",
                           a.span, label="expected `max_depth = N`",
                           help="N is the most activations of the function that may be live at once on a thread "
                                "(decisions D-128)")
                continue
            e = a.kwargs[0][1]
            kind, n = self.attr_int(e, owner)
            if kind == "error":
                # Reported (a P00x while folding, which lets the CIR checkers
                # run): a stand-in depth keeps the function a breaker, so the
                # call graph reports no P006 for its recursion (D-128).
                depth = 1
                continue
            if kind != "int":
                self.error("T001", "`max_depth` must be an integer constant", e.span,
                           label="expected an integer constant")
                continue
            if n < 1 or n > MAX_RECURSION_DEPTH:
                self.error("T032", f"`max_depth` must be between 1 and {MAX_RECURSION_DEPTH}, found {n}", e.span,
                           label="out of range")
                continue
            depth = n
        if found is None:
            return None
        return (found, depth)

    def stack_hint_attr(self, d: ast.FnDecl) -> int:
        """The ``@stack_hint(N)`` of an extern function: N bytes (0 is a
        valid hint), or -1 when absent or invalid (reported) -- the stack
        bound then assumes ``callgraph.DEFAULT_EXTERN_STACK`` (spec 5.5;
        decisions D-130)."""
        found: ast.Attribute | None = None
        hint = -1
        for a in d.attrs:
            if a.name != "stack_hint":
                continue
            if found is not None:
                self.error("T001", "`@stack_hint` is given twice", a.span, label="second `@stack_hint`",
                           secondary=[Label(found.span, "first given here")])
                continue
            found = a
            if len(a.args) != 1 or len(a.kwargs) != 0:
                self.error("T001", "`@stack_hint` expects one integer constant, the stack size in bytes: "
                           "`@stack_hint(4096)`", a.span, label="expected one integer constant")
                continue
            kind, n = self.attr_int(a.args[0], None)
            if kind == "error":
                continue  # reported
            if kind != "int":
                self.error("T001", "`@stack_hint` expects one integer constant, the stack size in bytes: "
                           "`@stack_hint(4096)`", a.args[0].span, label="expected an integer constant")
                continue
            if n < 0 or n > MAX_STACK_HINT:
                self.error("T001", f"`@stack_hint` must be between 0 and {MAX_STACK_HINT} bytes, found {n}",
                           a.args[0].span, label="out of range")
                continue
            hint = n
        return hint

    # -- constants ---------------------------------------------------------

    def eval_const(self, sym: R.ConstSymbol, use_span: Span) -> R.ConstValue:
        if sym.state == R.CONST_DONE and sym.value is not None:
            return sym.value
        if self.defn_checks > 0:
            saved = self.defn_checks
            self.defn_checks = 0  # a real constant, evaluated for real (D-170)
            v = self.eval_const(sym, use_span)
            self.defn_checks = saved
            return v
        if sym.state == R.CONST_EVALUATING:
            if sym.value is not None:
                # A struct type under construction: refer to it (e.g. `next: *Node`).
                return sym.value
            if sym.qual_name not in self.cycle_reported:
                self.cycle_reported.add(sym.qual_name)
                self.error("T018", f"the value of `{sym.qual_name}` depends on itself", use_span,
                           label="cyclic reference", secondary=[Label(sym.name_span, "defined here")])
            return R.ConstValue("error", ERR)
        if self.prechecking > 0 and not self.precheck_only_const(sym):
            # A real constant the generic pre-check needs (decisions D-148).
            saved = self.begin_real()
            v0 = self.eval_const(sym, use_span)
            self.end_real(saved)
            return v0
        sym.state = R.CONST_EVALUATING
        prev = self.enter(sym.module)  # its names are looked up where it was written
        self.const_inits += 1
        saved_spans = self.sig_param_spans
        self.sig_param_spans = None  # not inside a signature being declared
        first = len(self.diags.items)
        v = self.compute_const(sym)
        owner = sym.owner
        if isinstance(owner, (T.StructType, T.EnumType)) and owner.constructed and not owner.precheck_only:
            # An error in a member of a constructed type names the type
            # (decisions D-150), once for all the types that report it.
            note_instance_errors(self.diags, first, [self.member_note(sym.qual_name, owner)])
        self.sig_param_spans = saved_spans
        self.const_inits -= 1
        self.leave(prev)
        sym.value = v
        sym.state = R.CONST_DONE
        return v

    def precheck_only_const(self, sym: R.ConstSymbol) -> bool:
        """An associated constant of a pre-check-only type (decisions D-148)."""
        owner = sym.owner
        if isinstance(owner, (T.StructType, T.EnumType)) and owner.precheck_only:
            return True
        return self.scope_holds_param(sym.env)

    def compute_const(self, sym: R.ConstSymbol) -> R.ConstValue:
        decl = sym.decl
        assert isinstance(decl, ast.ConstDecl)
        if sym.owner is not None:
            self.check_attrs(decl.attrs)
        if decl.value is None:
            return R.ConstValue("error", ERR)  # parser recovery only: an item always has a value
        init = unparen(decl.value)
        owner = sym.owner
        env = sym.env  # the constructor's bindings, for a constructed type's const (D-146)
        call = self.const_macro_call(init, owner, env)
        while call is not None:
            # `const Handshake = packet { ... }`: a macro called with a brace
            # argument is expanded as the constant's initializer (phase 4f,
            # decisions D-182); its code is the initializer, expanded again
            # when it is such a call in its turn (recursive, M003 at depth
            # 129, D-187).
            msym = self.code_callee(call, owner, env)
            assert msym is not None
            node = self.expand_call(call, msym, "Expr", owner, env)
            if not isinstance(node, ast.Expr):
                return R.ConstValue("error", ERR)
            decl = ast.ConstDecl(span=decl.span, is_pub=decl.is_pub, attrs=decl.attrs, doc=decl.doc, name=decl.name,
                                 name_span=decl.name_span, ty=decl.ty, value=node, pub_package=decl.pub_package)
            init = unparen(node)
            call = self.const_macro_call(init, owner, env)
        if isinstance(init, ast.StructType):
            if not self.type_annotation_ok(decl, owner, env):
                return R.ConstValue("error", ERR)
            st = self.create_struct(init, sym.qual_name, self.scope, env, self.exports(sym), self.package_exports(sym),
                                    sym.name_span, None, self.scope_holds_param(env), sym)
            return R.ConstValue("type", T.TYPE, type_value=st)
        if isinstance(init, ast.InterfaceType):
            if not self.type_annotation_ok(decl, owner, env):
                return R.ConstValue("error", ERR)
            it = self.create_interface(init, sym.qual_name, self.scope, env, self.exports(sym),
                                       self.package_exports(sym), sym.name_span, sym)
            return R.ConstValue("type", T.TYPE, type_value=it)
        if isinstance(init, ast.EnumType):
            if not self.type_annotation_ok(decl, owner, env):
                return R.ConstValue("error", ERR)
            et = self.create_enum(init, sym.qual_name, self.scope, env, self.exports(sym), self.package_exports(sym),
                                  sym.name_span, None, self.scope_holds_param(env), sym)
            return R.ConstValue("type", T.TYPE, type_value=et)
        if self.is_type_like(init, owner, env):
            t = self.eval_type_inner(init, owner, env)  # also an interface: `const W = io.Writer` (phase 4g)
            if is_err(t):
                # Also a name whose evaluation failed (a T018 cycle): not
                # known to be a type, so no T015 for an annotation (D-109).
                return R.ConstValue("error", ERR)
            if not self.type_annotation_ok(decl, owner, env):
                return R.ConstValue("error", ERR)
            constructed = isinstance(t, (T.StructType, T.EnumType)) and t.constructed
            # `pub const Alias = Hidden` names it for other modules; a
            # constructed type is exported by its constructor only (D-146 (c)).
            if (self.exports(sym) and isinstance(t, (T.StructType, T.EnumType)) and t.module is self.scope
                    and not constructed):
                self.mark_exported(t)
            elif (self.package_exports(sym) and isinstance(t, (T.StructType, T.EnumType)) and t.module is self.scope
                  and not constructed):
                self.mark_package_exported(t)
            return R.ConstValue("type", T.TYPE, type_value=t)
        bc = BodyChecker(self, None, None, owner)
        if env is not None:
            bc.scope = R.LocalScope(env)
        bc.ct_floor = bc.scope
        return bc.const_value(decl, sym.qual_name)

    def const_macro_call(self, init: ast.Expr, owner: T.Type | None, env: R.LocalScope | None) -> ast.Call | None:
        """A constant's initializer that is a macro call written with a
        brace argument -- ``m { ... }``, ``m(x) { ... }``, ``m({ ... })`` --
        whose code becomes the initializer (decisions D-182); a macro called
        with parenthesized comptime values only stays a value of comptime
        code (a `Tokens` / `Ast(K)` constant, phase 4e)."""
        if isinstance(init, ast.StructLit) and init.raw is not None:
            return self.struct_macro_call(init, owner, env)
        if isinstance(init, ast.Call) and self.has_brace_arg(init) and self.code_callee(init, owner, env) is not None:
            return init
        return None

    def type_annotation_ok(self, decl: ast.ConstDecl, owner: T.Type | None, env: R.LocalScope | None) -> bool:
        """A type constant may be annotated `type` (``const X: type = u8``,
        phase 4b, decisions D-145); any other annotation is T001."""
        if decl.ty is None:
            return True
        at = self.eval_type(decl.ty, owner, env)
        if is_err(at):
            return False
        if isinstance(at, T.TypeType):
            return True
        self.error("T001", f"type mismatch: the constant `{decl.name}` is annotated `{at}` but its value is a type",
                   decl.value.span, label="a type, not a value", secondary=[Label(decl.ty.span, f"expected `{at}`")],
                   help="annotate a type constant with `type` (`const X: type = u8`), or leave it out "
                        "(decisions D-145)")
        return False

    def exports(self, sym: R.ConstSymbol) -> bool:
        """True if other modules can name the const ``sym``: it is ``pub``,
        and so is every type whose body encloses it (D-089)."""
        if not sym.is_pub:
            return False
        owner = sym.owner
        if isinstance(owner, (T.StructType, T.EnumType)):
            return owner.exported
        return True

    def mark_exported(self, t: T.Type) -> None:
        """``t`` can be named outside its module, and so can the types
        its ``pub`` associated consts name (D-089)."""
        if not isinstance(t, (T.StructType, T.EnumType)) or t.exported:
            return
        t.exported = True
        self.mark_package_exported(t)
        for asym in self.struct_assoc_order.get(t.uid, []):
            if isinstance(asym, R.ConstSymbol) and asym.is_pub and asym.value is not None:
                inner = asym.value.type_value
                if asym.value.kind == "type" and isinstance(inner, (T.StructType, T.EnumType)):
                    if inner.module is t.module:
                        self.mark_exported(inner)

    def package_exports(self, sym: R.ConstSymbol) -> bool:
        """True if the modules of its package can name the const ``sym``:
        it is ``pub`` or ``pub(package)``, and every type whose body
        encloses it is package-exported (D-104)."""
        if not sym.is_pub and not sym.pub_package:
            return False
        owner = sym.owner
        if isinstance(owner, (T.StructType, T.EnumType)):
            return owner.package_exported
        return True

    def mark_package_exported(self, t: T.Type) -> None:
        """``t`` can be named in its package, and so can the types its
        ``pub`` / ``pub(package)`` associated consts name (D-104)."""
        if not isinstance(t, (T.StructType, T.EnumType)) or t.package_exported:
            return
        t.package_exported = True
        for asym in self.struct_assoc_order.get(t.uid, []):
            if isinstance(asym, R.ConstSymbol) and (asym.is_pub or asym.pub_package) and asym.value is not None:
                inner = asym.value.type_value
                if asym.value.kind == "type" and isinstance(inner, (T.StructType, T.EnumType)):
                    if inner.module is t.module:
                        self.mark_package_exported(inner)

    def create_struct(self, node: ast.StructType, name: str, module: R.ModuleScope, env: R.LocalScope | None,
                      exported: bool, package_exported: bool, span: Span | None,
                      entry: "CT.MemoEntry | None" = None, precheck_only: bool = False,
                      sym: R.ConstSymbol | None = None) -> T.StructType:
        """A nominal struct type (spec 3): bound by ``const X = struct {...}``
        (``sym``), or made by evaluating a ``struct`` expression in comptime
        code (phase 4b, decisions D-146): named ``name`` (a type
        constructor's call, ``Pair(i32, u8)``), defined in ``module``, its
        field types and associated items evaluated in the comptime
        environment ``env`` (``T`` bound), exported as given.  A constructed
        type is the result under construction of its memoized call
        (``entry.partial``) before its fields are evaluated, so ``next:
        ?*Node(T)`` refers to it; its associated fns are lazy."""
        st = T.StructType(name=name, declared_linear=node.is_linear, hygiene=node.hygiene,
                          span=span, module=module, pub_destructure=node.pub_destructure,
                          exported=exported, package_destructure=node.package_destructure,
                          package_exported=package_exported)
        # Made by evaluating a type expression, or nested in such a type:
        # lazy members, exported by the constructor (D-146).
        st.constructed = sym is None or (isinstance(sym.owner, (T.StructType, T.EnumType)) and sym.owner.constructed)
        st.precheck_only = precheck_only
        if sym is not None:
            sym.struct = st
            sym.value = R.ConstValue("type", T.TYPE, type_value=st)
            st.link_base = sym.link_qual  # a gensym name (phase 4f, D-185)
        if entry is not None and entry.partial is None:
            entry.partial = st
        self.structs.append(st)
        if sym is not None:
            self.nominals.append(st)
        self.struct_assoc_order[st.uid] = []
        self.check_attrs(node.attrs)
        # Associated items first, so field types may name `Self.Inner`.
        first_span: dict[str, Span] = {}
        self.collect_assoc(st, st.assoc, node.decls, "struct", first_span, env)
        field_spans: dict[str, Span] = {}
        # While its fields are evaluated, `S.size` / `S.fields` of the type
        # is T018 (phase 4c, decisions D-154).
        self.defining.add(st.uid)
        for f in node.fields:
            fty = self.eval_type(f.ty, st, env)
            if f.name in field_spans:
                R.report_duplicate(f.name, f.name_span, field_spans[f.name], self.diags)
                continue
            field_spans[f.name] = f.name_span
            # A field holding a reference makes the struct a view type
            # (spec 4.4; decisions D-097): allowed, the borrow checker tracks
            # its loans and B004 restricts returning it.
            if is_never(fty):
                self.error("T020", f"field `{f.name}` cannot have type `never`", f.ty.span)
                fty = ERR
            if not is_err(fty) and contains_comptime_only(fty) and not holds_only_types(fty):
                self.error("C008", f"field `{f.name}` cannot have the comptime-only type `{fty}`", f.ty.span,
                           label="a comptime-only type",
                           help="struct values may exist at run time; give the field a run-time type such as `i64` "
                                "(decisions D-137)")
                fty = ERR
            if not is_err(fty) and contains_comptime_only(fty):
                st.comptime_only = True  # a `type` field: comptime-only struct (spec 3.2, D-145)
            st.fields.append(T.StructField(f.name, fty, f.name_span, f.is_pub, f.pub_package))
        self.defining.discard(st.uid)
        return st

    def collect_assoc(self, owner: T.Type, assoc: dict[str, object], decls: list[ast.Item], what: str,
                      first_span: dict[str, Span], env: R.LocalScope | None = None) -> None:
        """The associated fns and consts of a struct or enum body.  Those of
        a constructed type see the constructor's bindings (``env``) and its
        fns are lazy: declared on first lookup, checked and emitted once
        used (phase 4b, decisions D-146)."""
        assert isinstance(owner, (T.StructType, T.EnumType))
        for d in decls:
            if isinstance(d, ast.FnDecl):
                name = d.name
                name_span = d.name_span
                asym: R.Symbol = R.FnSymbol(name, name_span, d, owner, owner.name + "." + name)
                if owner.link_base is not None:
                    asym.link_qual = owner.link_base + "." + name  # a gensym type's member (D-185)
                if d.is_extern:
                    self.error("T015", f"extern fns inside {what} bodies are not supported", d.span)
                    continue
                assert isinstance(asym, R.FnSymbol)
                asym.env = env
                asym.lazy = owner.constructed
            elif isinstance(d, ast.ConstDecl):
                name = d.name
                name_span = d.name_span
                asym = R.ConstSymbol(name, name_span, d, owner, owner.name + "." + name)
                if owner.link_base is not None:
                    asym.link_qual = owner.link_base + "." + name
                assert isinstance(asym, R.ConstSymbol)
                asym.env = env
            else:
                self.error("T015", f"only `fn` and `const` declarations are supported inside a {what} body",
                           d.span)
                continue
            if not R.check_item_name(name, name_span, self.diags):
                continue
            if name in first_span:
                R.report_duplicate(name, name_span, first_span[name], self.diags)
                continue
            first_span[name] = name_span
            asym.module = self.scope  # the owner's module (visibility, D-086)
            assoc[name] = asym
            self.struct_assoc_order[owner.uid].append(asym)

    def create_enum(self, node: ast.EnumType, name: str, module: R.ModuleScope, env: R.LocalScope | None,
                    exported: bool, package_exported: bool, span: Span | None,
                    entry: "CT.MemoEntry | None" = None, precheck_only: bool = False,
                    sym: R.ConstSymbol | None = None) -> T.EnumType:
        """``const E = [linear] enum [(Tag)] { A, B(T), fn ... }`` (spec 3,
        decisions D-067), or an ``enum`` expression evaluated in comptime
        code (``create_struct``, decisions D-146).  Variant names and
        associated item names share one namespace (N002)."""
        et = T.EnumType(name=name, declared_linear=node.is_linear, span=span, hygiene=node.hygiene,
                        module=module, pub_destructure=node.pub_destructure, exported=exported,
                        package_destructure=node.package_destructure, package_exported=package_exported)
        # Made by evaluating a type expression, or nested in such a type:
        # lazy members, exported by the constructor (D-146).
        et.constructed = sym is None or (isinstance(sym.owner, (T.StructType, T.EnumType)) and sym.owner.constructed)
        et.precheck_only = precheck_only
        if sym is not None:
            sym.enum = et
            et.link_base = sym.link_qual  # a gensym name (phase 4f, D-185)
            sym.value = R.ConstValue("type", T.TYPE, type_value=et)
        if entry is not None and entry.partial is None:
            entry.partial = et
        self.enums.append(et)
        if sym is not None:
            self.nominals.append(et)
        self.struct_assoc_order[et.uid] = []
        self.check_attrs(node.attrs)
        first_span: dict[str, Span] = {}
        for v in node.variants:
            if v.name in first_span:
                R.report_duplicate(v.name, v.name_span, first_span[v.name], self.diags)
                continue
            if not R.check_item_name(v.name, v.name_span, self.diags):
                continue
            first_span[v.name] = v.name_span
            et.variants.append(T.EnumVariant(v.name, None, v.name_span))
        self.collect_assoc(et, et.assoc, node.decls, "enum", first_span, env)
        n = len(et.variants)
        tag = T.default_tag_type(n)
        if node.tag_ty is not None:
            tt = self.eval_type(node.tag_ty, et, env)
            if isinstance(tt, T.IntType):
                if n > 0 and not tt.contains(n - 1):
                    self.error("T004", f"tag type `{tt}` cannot hold the {n} variants of `{et}`", node.tag_ty.span,
                               label=f"needs the values 0..={n - 1}",
                               help="variant tags are 0, 1, 2, ... in declaration order (decisions D-067)")
                else:
                    tag = tt
            elif not is_err(tt):
                self.error("T001", f"the tag type of an enum must be an integer type, found `{tt}`",
                           node.tag_ty.span, label="expected an integer type")
        et.tag_type = tag
        self.defining.add(et.uid)  # its payloads are being evaluated (D-154)
        k = 0
        for v in node.variants:
            if k >= len(et.variants) or et.variants[k].span is not v.name_span:
                continue  # a duplicate, skipped above
            if v.payload is not None:
                # A payload holding a reference makes the enum a view type
                # (spec 4.4; decisions D-097), like a struct field.
                pty = self.eval_type(v.payload, et, env)
                if not is_err(pty) and contains_comptime_only(pty) and not holds_only_types(pty):
                    self.error("C008", f"variant `{v.name}` cannot have the comptime-only payload type `{pty}`",
                               v.payload.span, label="a comptime-only type",
                               help="enum values may exist at run time; give the payload a run-time type "
                                    "(decisions D-137)")
                    pty = ERR
                if not is_err(pty) and contains_comptime_only(pty):
                    et.comptime_only = True  # a `type` payload (D-145)
                et.variants[k].payload = pty
            k += 1
        self.defining.discard(et.uid)
        return et

    def check_recursive_structs(self) -> None:
        """T019 for structs and enums (also built-in Option/Result instances
        such as `?Node` inside `Node`) that contain themselves by value."""
        reported: set[int] = set()
        all_nominals: list[T.Type] = []
        for st in self.structs:
            all_nominals.append(st)
        for et in self.enums:
            all_nominals.append(et)
        for nt in all_nominals:
            assert isinstance(nt, (T.StructType, T.EnumType))
            if nt.uid in reported:
                continue
            path: list[tuple[T.Type, Member]] = []
            visited: set[int] = set()
            if not self.find_cycle(nt, nt, visited, path):
                continue
            notes = []
            for owner, f in path:
                notes.append(f"`{owner}.{f.name}` stores `{f.ty}` by value")
                assert isinstance(owner, (T.StructType, T.EnumType))
                reported.add(owner.uid)
            first_owner, first_field = path[0]
            self.has_recursive_struct = True
            what = "struct"
            span = nt.span
            if isinstance(nt, T.EnumType):
                what = "enum"
            if first_field.span is not None:
                span = first_field.span
            if span is None:
                # A built-in enum: report at the user type in the cycle.
                for owner, f in path:
                    if span is None and f.span is not None:
                        span = f.span
            self.error("T019", f"recursive {what} `{nt}` has infinite size", span,
                       label="recursive without indirection", notes=notes,
                       help="store the recursive part behind a raw pointer (`*T`)")

    def check_struct_sizes(self) -> None:
        """T021 for a struct or enum larger than ``types.MAX_OBJECT_SIZE``
        (D-066).  Layouts exist only once no type is recursive (T019)."""
        self.layout_ready = not self.has_recursive_struct
        self.sizes_checked = True  # later constructed types: check_pending_types (D-146)
        if not self.layout_ready:
            return
        for st in self.structs:
            if not st.precheck_only:
                self.check_type_size(st, st.span)
        for et in self.enums:
            if et.span is not None and not T.contains_param(et):
                self.check_type_size(et, et.span)

    def check_type_size(self, ty: T.Type, span: Span | None) -> bool:
        """False (after T021) if a value of ``ty`` would be larger than
        ``types.MAX_OBJECT_SIZE`` bytes (D-066).  Reported once per type."""
        if not self.layout_ready or is_err(ty):
            return True
        if not isinstance(ty, (T.ArrayType, T.TupleType, T.StructType, T.EnumType)):
            return True
        size = T.size_of(ty)
        if size <= T.MAX_OBJECT_SIZE:
            return True
        key = str(ty)
        if key in self.too_large_reported:
            return False
        self.too_large_reported.add(key)
        self.error("T021", f"type `{ty}` is too large: {size} bytes", span,
                   label=f"larger than `isize.MAX` ({T.MAX_OBJECT_SIZE}) bytes",
                   help="no value may be larger than `isize.MAX` bytes (decisions D-066)")
        return False

    def find_cycle(self, cur: T.Type, target: T.Type, visited: set[int],
                   path: list[tuple[T.Type, Member]]) -> bool:
        for f in nominal_members(cur):
            for inner in by_value_structs(f.ty):
                assert isinstance(inner, (T.StructType, T.EnumType))
                path.append((cur, f))
                if inner is target:
                    return True
                if inner.uid not in visited:
                    visited.add(inner.uid)
                    if self.find_cycle(inner, target, visited, path):
                        return True
                path.pop()
        return False

    # -- modules and visibility (decisions D-085, D-086) ---------------------

    def visible(self, sym: R.Symbol) -> bool:
        """A ``pub`` symbol is visible everywhere, a ``pub(package)`` one in
        the modules of its package directory, any other one only in its own
        module (the current module; D-086, D-104)."""
        return R.visible_from(sym, self.scope)

    def lookup_name(self, name: str, span: Span | None, hyg: int = 0) -> R.Symbol | None:
        """The module-level symbol the unqualified ``name`` denotes in the
        current module: its declarations and module imports, then its
        single-item imports, then its on-demand imports (Java rules,
        D-105); None if there is none.  A name two on-demand imports supply
        is N012 at ``span`` (once; a probe passes None) and an
        ``ErrorSymbol``, so its uses are silently erroneous.
        ``hyg`` (phase 4f, decisions D-185): a name a macro's ``quote`` made
        in that hygiene context is looked up where the macro is defined,
        then among the items macros generated in this module; what it finds
        must be visible from this module (N007), as for code written here."""
        if name == "_":
            return None  # `_` is never a name (decisions D-133; N015, D-134)
        if hyg != 0:
            return self.lookup_hygienic(name, span, hyg)
        cands = R.lookup_unqualified(self.scope, name)
        if len(cands) == 0:
            return None
        if len(cands) == 1:
            return cands[0]
        if span is not None:
            self.report_ambiguous(name, cands, span)
        return R.ErrorSymbol(name, cands[0].name_span, cands[0].decl)

    def lookup_hygienic(self, name: str, span: Span | None, hyg: int) -> R.Symbol | None:
        made = self.scope.lookup(R.hkey(name, hyg))
        if made is not None:
            return made  # an item generated under this `gensym` name (D-185)
        exp = self.expansion(hyg)
        ms = None
        if exp is not None:
            ms = exp.def_module
        if not isinstance(ms, R.ModuleScope) or ms is self.scope:
            return self.lookup_name(name, span)
        caller = self.scope
        self.scope = ms
        self.module = ms.module
        try:
            sym = self.lookup_name(name, span)
        finally:
            self.scope = caller
            self.module = caller.module
        if sym is None:
            own = caller.lookup(name)
            if own is not None and own.generated:
                return own
            return None
        if (span is not None and not isinstance(sym, R.ImportSymbol) and not isinstance(sym, R.ErrorSymbol)
                and not R.visible_from(sym, caller)):
            where = "its module"
            if sym.pub_package:
                where = "its package"
            self.report_once("N007", f"`{name}` is private to {where} `{ms.module_path}`", span,
                             label="named by the macro's code",
                             help=f"the code a macro generates has the rights of code written where it is "
                                  f"called: make `{name}` `pub` in `{ms.module_path}` (spec 6.4; decisions D-185)")
        return sym

    def report_ambiguous(self, name: str, cands: list[R.Symbol], span: Span) -> None:
        """N012: ``name`` is supplied by two on-demand imports (D-105)."""
        parts: list[str] = []
        secondary: list[Label] = []
        for c in cands:
            parts.append(f"{R.star_source(self.scope, c)} ({R.symbol_origin(c)})")
            if isinstance(c, R.ImportSymbol) and c.target is not None:
                secondary.append(Label(c.decl.span, f"supplies module `{c.target.module_path}`"))
            else:
                secondary.append(Label(c.name_span, f"`{name}` defined here"))
        first = cands[0]
        source = R.symbol_origin(first)
        hint = f"`{name}`"
        if isinstance(first, R.ImportSymbol) and first.target is not None:
            hint = f"`{first.target.module_path}`"
        elif first.module is not None:
            hint = f"`{first.module.module_path}.{name}`"
        self.report_once("N012", f"`{name}` is ambiguous: it is supplied by " + " and by ".join(parts), span,
                         label="ambiguous name", secondary=secondary,
                         help=f"import the one you mean by name, e.g. `import {hint[1:len(hint) - 1]}` for the "
                              f"{source} (a single-item import shadows on-demand ones; decisions D-105)")

    def import_of(self, e: ast.Expr, scope: R.LocalScope | None) -> R.ImportSymbol | None:
        """The import a module path names, or None if ``e`` is not one: a
        name bound by an ``import`` of the current module (and not shadowed
        by a local), or ``m.sub`` for a ``pub import`` of module ``m``.  A
        path through an import that could not be resolved yields that import
        (its ``target`` is None): everything under it is silently ``ERR``."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            if scope_entry(scope, e.ident, e.hygiene) is not None:
                return None
            sym = self.lookup_name(e.ident, e.span, e.hygiene)
            if isinstance(sym, R.ImportSymbol):
                return sym
            if isinstance(sym, R.ErrorSymbol):
                # An ambiguous name (N012 reported) or a failed single-item
                # import used as a path: like an unresolved import, so
                # everything under it is silently ERR (D-105, D-109).
                return R.ImportSymbol(sym.name, sym.name_span, sym.decl)
            return None
        if isinstance(e, ast.Field):
            base = self.import_of(e.base, scope)
            if base is not None:
                if base.target is None:
                    return base
                sym = base.target.lookup(e.name)
                if isinstance(sym, R.ImportSymbol):
                    self.check_visible(sym, base, e.name_span)
                    return sym
            return self.full_path_import(e, scope)
        return None

    def full_path_import(self, e: ast.Field, scope: R.LocalScope | None) -> R.ImportSymbol | None:
        """``a.b`` after ``import a.b`` (also ``import a.b as m``): the full
        module path names the module when ``a`` is not bound here (Java's
        fully qualified names; phase 4e, decisions D-178), so
        ``std.meta.assert(..)`` works next to ``meta.assert(..)``."""
        segs: list[str] = []
        cur: ast.Expr = e
        while isinstance(cur, ast.Field):
            segs.append(cur.name)
            cur = unparen(cur.base)
        if not isinstance(cur, ast.Name):
            return None
        if scope is not None and scope_entry(scope, cur.ident, cur.hygiene) is not None:
            return None
        if self.lookup_name(cur.ident, None, cur.hygiene) is not None:
            return None
        segs.append(cur.ident)
        segs.reverse()
        return R.import_by_path(self.scope, segs)

    def module_member(self, isym: R.ImportSymbol, name: str, name_span: Span) -> R.Symbol | None:
        """The item ``name`` of the module ``isym`` names: N001 if it has
        none, N007 if it is private (each reported once per span; the private
        item is still returned, so nothing cascades).  None after N001 or for
        an import that could not be resolved."""
        target = isym.target
        if target is None:
            return None
        sym = target.lookup(name)
        if sym is None:
            self.report_once("N001", f"cannot find `{name}` in module `{target.module_path}`", name_span,
                             label="not found in this module")
            return None
        self.check_visible(sym, isym, name_span)
        return sym

    def check_visible(self, sym: R.Symbol, isym: R.ImportSymbol, span: Span) -> None:
        """N007 for a private (or package-private) item of another module
        (D-086, D-104)."""
        if self.visible(sym):
            return
        target = isym.target
        mpath = R.import_text(isym.decl) if isinstance(isym.decl, ast.ImportDecl) else isym.name
        if target is not None:
            mpath = target.module_path
        path = "its module"
        if sym.module is not None:
            path = f"`{sym.module.path}`"
        if sym.pub_package and sym.module is not None:
            self.report_once("N007", f"`{sym.name}` is visible only in package `{R.package_label(sym.module)}`",
                             span, label="package-private item",
                             help=f"declare it `pub` in {path} to use it from other packages (decisions D-104)",
                             secondary=[Label(sym.name_span, f"`{sym.name}` defined here")])
            return
        self.report_once("N007", f"`{sym.name}` is private to module `{mpath}`", span,
                         label="private item",
                         help=f"declare it `pub` (or `pub(package)`) in {path} to use it from other modules "
                              "(decisions D-086, D-104)",
                         secondary=[Label(sym.name_span, f"`{sym.name}` defined here")])

    def check_assoc_visible(self, owner: T.Type, asym: R.Symbol, span: Span) -> None:
        """N007 for a private associated fn or const of a type defined in
        another module (D-086)."""
        if self.visible(asym):
            return
        path = "its module"
        if asym.module is not None:
            path = f"`{asym.module.path}`"
        if asym.pub_package and asym.module is not None:
            self.report_once("N007", f"`{owner}.{asym.name}` is visible only in package "
                             f"`{R.package_label(asym.module)}`", span, label="package-private item",
                             help=f"declare it `pub` in {path} to use it from other packages (decisions D-104)",
                             secondary=[Label(asym.name_span, f"`{asym.name}` defined here")])
            return
        self.report_once("N007", f"`{owner}.{asym.name}` is private to the module that defines `{owner}`", span,
                         label="private item",
                         help=f"declare it `pub` in {path} to use it from other modules (decisions D-086)",
                         secondary=[Label(asym.name_span, f"`{asym.name}` defined here")])

    def variants_visible(self, et: T.Type) -> bool:
        """The current module may use the variants of the enum ``et``: it
        is not a private enum of another module (or a package-private one
        of another package; D-086, D-089, D-104)."""
        if not isinstance(et, T.EnumType) or et.builtin != "" or et.exported or not self.foreign(et):
            return True
        if et.package_exported and isinstance(et.module, R.ModuleScope) and R.same_package(et.module, self.scope):
            return True
        return False

    def check_variant_visible(self, et: T.Type, name: str, span: Span) -> None:
        """N007 for a ``.Variant`` shorthand of an enum that the current
        module cannot name (a private enum of another module): its variants
        are visible only where the enum is (D-086, D-089)."""
        if self.variants_visible(et):
            return
        assert isinstance(et, T.EnumType)
        path = "its module"
        if isinstance(et.module, R.ModuleScope):
            path = f"`{et.module.path}`"
        secondary: list[Label] = []
        if et.span is not None:
            secondary.append(Label(et.span, f"`{et}` defined here"))
        if et.package_exported and isinstance(et.module, R.ModuleScope):
            self.report_once("N007", f"variant `.{name}` of `{et}` cannot be used here: the enum is visible only "
                             f"in package `{R.package_label(et.module)}`", span,
                             label="variant of a package-private enum",
                             help=f"declare `{et}` `pub` in {path} to use its variants from other packages "
                                  "(decisions D-104)",
                             secondary=secondary)
            return
        self.report_once("N007", f"variant `.{name}` of `{et}` cannot be used here: the enum is private to its "
                         "module", span, label="variant of a private enum",
                         help=f"declare `{et}` `pub` in {path} to use its variants from other modules "
                              "(decisions D-089)",
                         secondary=secondary)

    def foreign(self, t: T.Type) -> bool:
        """True if the struct or enum ``t`` is defined in another module than
        the current one (built-in enums belong to every module)."""
        if isinstance(t, (T.StructType, T.EnumType)):
            return t.module is not None and t.module is not self.scope
        return False

    def field_visible(self, st: T.StructType, idx: int) -> bool:
        """Struct fields are private to the defining module unless `pub`
        (D-086), or `pub(package)` and seen from its package (D-104)."""
        f = st.fields[idx]
        if f.is_pub or not self.foreign(st):
            return True
        return f.pub_package and isinstance(st.module, R.ModuleScope) and R.same_package(st.module, self.scope)

    def report_private_field(self, st: T.StructType, idx: int, span: Span) -> None:
        f = st.fields[idx]
        path = "its module"
        if isinstance(st.module, R.ModuleScope):
            path = f"`{st.module.path}`"
        secondary = []
        if f.span is not None:
            secondary.append(Label(f.span, f"`{f.name}` declared here"))
        if f.pub_package and isinstance(st.module, R.ModuleScope):
            self.error("N008", f"field `{f.name}` of `{st}` is visible only in package "
                       f"`{R.package_label(st.module)}`", span, label="package-private field",
                       help=f"declare it `pub {f.name}: ...` in {path} to use it from other packages "
                            "(decisions D-104)",
                       secondary=secondary)
            return
        self.error("N008", f"field `{f.name}` of `{st}` is private", span, label="private field",
                   help=f"only code in {path} can use it; declare it `pub {f.name}: ...` there to read it from "
                        "other modules (decisions D-086)",
                   secondary=secondary)

    def symbol_type(self, sym: R.Symbol, span: Span, text: str) -> T.Type:
        """The type a module-level symbol names (``util.Point``), or ERR
        after N005 / N014."""
        if isinstance(sym, R.ConstSymbol):
            v = self.eval_const(sym, span)
            if v.kind == "type" and v.type_value is not None:
                return v.type_value
            if v.kind == "error":
                return ERR
            self.error("N005", f"expected a type, found constant `{text}`", span, label="not a type")
            return ERR
        if isinstance(sym, R.ImportSymbol):
            self.error("N014", f"expected a type, found module `{text}`", span, label="a module",
                       help=f"name an item of the module: `{text}.Name` (decisions D-086)")
            return ERR
        if isinstance(sym, R.ErrorSymbol):
            return ERR
        self.error("N005", f"expected a type, found function `{text}`", span, label="not a type")
        return ERR

    # -- type evaluator ----------------------------------------------------

    def type_path(self, e: ast.Expr, owner: T.Type | None,
                  scope: R.LocalScope | None) -> T.Type | None:
        """The type denoted by a Name/Field path, or None if it is not a type.
        Reports nothing except errors inside const definitions it evaluates."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            name = e.ident
            if scope is not None:
                entry = scope_entry(scope, name, e.hygiene)
                if is_value_entry(entry):
                    return None
                if isinstance(entry, R.ConstValue):
                    if entry.kind == "type":
                        return entry.type_value
                    if entry.kind == "error":
                        return ERR
                    return None
            if name == "Self":
                so = self.self_owner(owner, e.hygiene)
                if so is not None:
                    return so
            sym = self.lookup_name(name, e.span, e.hygiene)
            if isinstance(sym, R.ConstSymbol):
                v = self.eval_const(sym, e.span)
                if v.kind == "type":
                    return v.type_value
                if v.kind == "error":
                    return ERR
                return None
            if sym is not None:
                return None  # also an import: a module is not a type
            if name in T.PRIMITIVES:
                return T.PRIMITIVES[name]
            return self.soft_builtin_type(name, e.span)  # `TypeKind`, `Field`, ... (D-154)
        if isinstance(e, ast.BuiltinCall) and e.name == "This" and len(e.args) == 0 and len(e.kwargs) == 0:
            if owner is not None:
                self.this_uses.append((e.span, owner))  # for tools
            return owner  # `@This()` (phase 4c, decisions D-158)
        if isinstance(e, ast.Call):
            # `List(u8).init()`, `Pair(i32, u8) { .. }`: a type constructor
            # call (phase 4b, decisions D-146), evaluated once per scope;
            # also `Range(T, lo, hi)`.
            if (self.is_range_ctor(e, owner, scope) or self.is_ast_ctor(e, owner, scope)
                    or self.ctor_symbol(e, owner, scope) is not None):
                return self.eval_ctor_call(e, owner, scope)
            return None
        if isinstance(e, ast.Field):
            isym = self.import_of(e.base, scope)
            if isym is not None:
                msym = self.module_member(isym, e.name, e.name_span)
                if msym is None:
                    return ERR
                if isinstance(msym, R.ConstSymbol):
                    v = self.eval_const(msym, e.name_span)
                    if v.kind == "type":
                        return v.type_value
                    if v.kind == "error":
                        return ERR
                return None
            if e.name == "Error":
                fsym = self.path_fn_symbol(e.base, owner, scope)
                if fsym is not None:
                    if self.has_inferred_set(fsym):
                        if not self.error_set_nameable(fsym, e, scope):
                            return ERR
                        return self.get_error_set(fsym)  # `f.Error` (D-124)
                    return None
            base = self.type_path(e.base, owner, scope)
            if base is None:
                # `f.ty`, `v.payload`, `T.fields[0].ty`: a type held by data
                # known when the code is checked (phase 4c, D-154).  Only one
                # step from a name or an element is tried here (a longer path
                # is folded where it is used, `check_field`), so a long
                # field chain of a local costs no quadratic probing.
                sb = unparen(e.base)
                if isinstance(sb, ast.Name) or isinstance(sb, ast.Index) or (
                        isinstance(sb, ast.Field) and sb.name in RF.MEMBERS):
                    sv = self.static_path(e, owner, scope, True, False)
                    if sv is not None and isinstance(sv.ty, T.TypeType) and isinstance(sv.value, CT.VType):
                        return sv.value.ty
                return None
            if is_err(base):
                return ERR
            if e.name == "Index" and isinstance(base, T.ArrayType) and base.length > 0:
                return T.RangeType(T.USIZE, 0, base.length)  # decisions D-122
            cons = T.constraint_of(base)
            if cons is not None:
                # `W.Item` for a constrained `W` (phase 4g, decisions D-195).
                m = cons.member(e.name)
                if m is not None and m.kind == "const":
                    assert isinstance(base, T.ParamType)
                    sig = self.member_sig(m, base, True)
                    if sig is not None and isinstance(sig.ty, T.TypeType):
                        return self.item_param(base, e.name)
                return None
            if is_nominal(base):
                assert isinstance(base, (T.StructType, T.EnumType))
                asym = base.assoc.get(e.name)
                if isinstance(asym, R.ConstSymbol):
                    v = self.eval_const(asym, e.name_span)
                    if v.kind == "type":
                        if not self.constraint_requires(base, e.name, scope):
                            self.check_assoc_visible(base, asym, e.name_span)
                        return v.type_value
                    if v.kind == "error":
                        return ERR
            dt = self.default_type_member(base, e.name, scope, e.base)
            if dt is not None:
                return dt
            return None
        return None

    def name_exists(self, name: str, owner: T.Type | None, scope: R.LocalScope | None) -> bool:
        if self.user_name_exists(name, owner, scope):
            return True
        return name in T.PRIMITIVES or name in RF.BUILTIN_TYPE_NAMES or name in MC.META_TYPE_NAMES

    def user_name_exists(self, name: str, owner: T.Type | None, scope: R.LocalScope | None) -> bool:
        """A local, ``Self`` or a module-level name (a declaration or an
        import) called ``name``: it hides a soft built-in name."""
        if scope is not None and scope.lookup(name) is not None:
            return True
        if name == "Self" and owner is not None:
            return True
        return self.lookup_name(name, None) is not None

    def is_type_like(self, e: ast.Expr, owner: T.Type | None,
                     scope: R.LocalScope | None) -> bool:
        e = unparen(e)
        if isinstance(e, (ast.Name, ast.Field)):
            return self.type_path(e, owner, scope) is not None
        if isinstance(e, ast.Unary) and (e.op == "&" or e.op == "&mut" or e.op == "*"):
            return self.is_type_like(e.operand, owner, scope)
        if isinstance(e, ast.Tuple):
            if len(e.elems) == 0:
                return False
            for el in e.elems:
                if not self.is_type_like(el, owner, scope):
                    return False
            return True
        if isinstance(e, TYPE_EXPR_NODES):
            return True
        if isinstance(e, ast.Call) and (self.is_range_ctor(e, owner, scope) or self.is_ast_ctor(e, owner, scope)):
            return True
        if isinstance(e, ast.Call) and self.ctor_symbol(e, owner, scope) is not None:
            return True  # a type constructor call (phase 4b, D-146)
        if isinstance(e, ast.BuiltinCall) and e.name == "This":
            return True  # `@This()` (phase 4c, D-158)
        return False

    def ctor_symbol(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> R.FnSymbol | None:
        """The function ``e`` calls when it is declared to return `type` -- a
        type constructor (spec 6.1, decisions D-146) -- else None: ``F(..)``,
        ``util.F(..)``, ``Outer.F(..)``."""
        callee = unparen(e.callee)
        sym: object = None
        if isinstance(callee, ast.Name):
            if scope is not None and scope_entry(scope, callee.ident, callee.hygiene) is not None:
                return None
            sym = self.lookup_name(callee.ident, callee.span, callee.hygiene)
        elif isinstance(callee, ast.Field):
            isym = self.import_of(callee.base, scope)
            if isym is not None:
                sym = self.module_member(isym, callee.name, callee.name_span)
            else:
                base = self.type_path(callee.base, owner, scope)
                if base is not None and is_nominal(base):
                    assert isinstance(base, (T.StructType, T.EnumType))
                    sym = base.assoc.get(callee.name)
        if isinstance(sym, R.FnSymbol) and returns_type(sym.decl):
            return sym
        return None

    def eval_ctor_call(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> T.Type:
        """A call in a type position (``List(u8)``, ``Pair(i32, Ticket)``):
        evaluated at compile time to a `type` (spec 6.1, decisions D-146),
        once per scope (type positions look at an expression more than
        once); the constructor memoizes its calls."""
        found = self.ctor_cache.get(e)
        if found is not None:
            for entry in found:
                if entry[0] is scope and entry[1] is owner:
                    return entry[2]
        else:
            found = []
            self.ctor_cache[e] = found
        t: T.Type = ERR
        if self.is_range_ctor(e, owner, scope):
            t = self.eval_range_type(e, owner, scope)
        elif self.is_ast_ctor(e, owner, scope):
            t = self.eval_ast_type(e, owner, scope)  # `Ast(.Expr)` (phase 4e, D-170)
        else:
            res = self.comptime_eval(e, T.TYPE, owner, scope, e.span, "evaluating this type constructor call",
                                     see_topics=scope is not None)
            if res.ok and isinstance(res.value, CT.VType):
                t = res.value.ty
                callee = unparen(e.callee)
                name_span = callee.span
                if isinstance(callee, ast.Field):
                    name_span = callee.name_span
                self.type_calls.append((name_span, t))  # for tools (the language server's hover)
        found.append((scope, owner, t))
        return t

    def index_base_value(self, e: ast.Expr, scope: R.LocalScope | None) -> T.Type | None:
        """The type of the local or parameter ``xs`` in a type ``xs.Index``
        (D-122), or None if ``e`` names no value: a local of ``scope``, or a
        parameter declared before the type in a signature (``sig_params``);
        also a field path of one (``b.data.Index``, through references; ERR
        after N003 / N008 for a missing or private field)."""
        e = unparen(e)
        if isinstance(e, ast.Field):
            bt = self.index_base_value(e.base, scope)
            if bt is None or is_err(bt):
                return bt
            while isinstance(bt, T.RefType):
                bt = bt.pointee
            if isinstance(bt, T.StructType):
                idx = bt.field_index(e.name)
                if idx is not None:
                    if not self.field_visible(bt, idx):
                        self.report_private_field(bt, idx, e.name_span)
                        return ERR
                    return bt.fields[idx].ty
            elif isinstance(bt, T.TupleType) and e.name.isdigit():
                k = int(e.name)
                if k < len(bt.elems):
                    return bt.elems[k]
            elif (isinstance(bt, T.ArrayType) or isinstance(bt, T.SliceType)) and e.name == "len":
                return T.USIZE
            self.error("N003", f"no field `{e.name}` on type `{bt}`", e.name_span, label="unknown field")
            return ERR
        if not isinstance(e, ast.Name):
            return None
        if scope is not None:
            entry = scope_entry(scope, e.ident, e.hygiene)
            if isinstance(entry, hir.HLocal):
                return entry.ty
            if entry is not None:
                return None
        if self.sig_params is not None:
            t = self.sig_params.get(e.ident)
            if t is not None:
                return t
        return None

    def eval_type(self, e: ast.Expr, owner: T.Type | None,
                  scope: R.LocalScope | None) -> T.Type:
        """Evaluate a type expression; reports N001/N005/T015 and returns ERR on
        failure.  An interface is no type of values: N005 here and in every
        part (``&Writer``, ``[]Writer``; phase 4g, decisions D-192)."""
        t = self.eval_type_inner(e, owner, scope)
        if isinstance(t, T.InterfaceType):
            self.report_interface_as_type(t, e.span)
            return ERR
        return t

    def eval_type_inner(self, e: ast.Expr, owner: T.Type | None,
                        scope: R.LocalScope | None) -> T.Type:
        """``eval_type`` without the check of the whole result: an
        interface is returned (a constraint, an embedding, ``satisfies``)."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            return self.lookup_type_name(e.ident, e.span, owner, scope, e.hygiene)
        if isinstance(e, ast.Field):
            isym = self.import_of(e.base, scope)
            if isym is not None:
                msym = self.module_member(isym, e.name, e.name_span)
                if msym is None:
                    return ERR
                return self.symbol_type(msym, e.span, source_text(e.span))
            if e.name == "Index":
                vt = self.index_base_value(e.base, scope)
                if vt is not None:
                    if is_err(vt):
                        return ERR
                    return self.index_type(vt, e.span, source_text(e.base.span))
            if e.name == "Error":
                fsym = self.path_fn_symbol(e.base, owner, scope)
                if fsym is not None:
                    return self.eval_error_set_type(fsym, e, scope)
            base = self.type_path(e.base, owner, scope)
            if base is not None and not is_err(base) and e.name == "Index" and not is_nominal(base):
                return self.index_type(base, e.span, source_text(e.base.span))
            if base is None and self.value_rooted(e.base, scope):
                # `C.t`, `c.t`, `FIELDS[1].ty`: a `type` reached through a
                # comptime value (decisions D-145, D-153).
                return self.eval_type_value(e, owner, scope)
            if base is None:
                # `T.fields[0].ty`: through a reflection list (D-154).
                sv = self.static_path(e, owner, scope, False, False)
                if sv is not None and sv.failed:
                    return ERR
                if sv is not None and isinstance(sv.ty, T.TypeType) and isinstance(sv.value, CT.VType):
                    return sv.value.ty
            if base is None:
                root = unparen(e.base)
                while isinstance(root, ast.Field):
                    root = unparen(root.base)
                if isinstance(root, ast.Name) and not self.name_exists(root.ident, owner, scope):
                    self.error("N001", f"cannot find `{root.ident}` in this scope", root.span,
                               label="not found")
                    return ERR
                self.error("N005", "expected a type, found a value", e.span, label="not a type")
                return ERR
            if is_err(base):
                return ERR
            if e.name in RF.MEMBERS and not self.hides_reflection(base, e.name):
                self.error("N005", f"expected a type, found the reflection member `{source_text(e.span)}`", e.span,
                           label="not a type", help=f"`{e.name}` is a value of type `{RF.MEMBER_TYPES[e.name]}` "
                                                    "(spec 3.2, decisions D-154)")
                return ERR
            if isinstance(base, T.ParamType) and T.constraint_of(base) is not None:
                pt = self.param_assoc_type(base, e.name, e.name_span)  # `W.Item` (phase 4g, D-195)
                if pt is None:
                    return ERR
                return pt
            dt = self.default_type_member(base, e.name, scope, e.base)
            if dt is not None:
                return dt  # an interface's default `const Item: type = u8` (phase 4g, D-197)
            if not is_nominal(base):
                self.error("T015", f"associated items of `{base}` are not supported yet", e.span)
                return ERR
            assert isinstance(base, (T.StructType, T.EnumType))
            asym = base.assoc.get(e.name)
            if asym is None:
                if isinstance(base, T.EnumType) and base.variant_index(e.name) is not None:
                    self.error("N005", f"expected a type, found the variant `{base}.{e.name}`", e.span,
                               label="not a type", help=f"the type is `{base}`")
                    return ERR
                self.error("N004", f"no associated item named `{e.name}` in `{base}`", e.name_span,
                           label="not found")
                return ERR
            if isinstance(asym, R.ConstSymbol):
                v = self.eval_const(asym, e.name_span)
                if v.kind == "type" and v.type_value is not None:
                    if not self.constraint_requires(base, e.name, scope):
                        self.check_assoc_visible(base, asym, e.name_span)
                    return v.type_value
                if v.kind == "error":
                    return ERR
            self.error("N005", f"expected a type, found `{base}.{e.name}`", e.span, label="not a type")
            return ERR
        if isinstance(e, ast.Unary):
            if e.op == "&" or e.op == "&mut" or e.op == "*":
                inner = self.eval_type(e.operand, owner, scope)
                if is_err(inner):
                    return ERR
                if e.op == "*":
                    return self.bounded_type(T.RawPtrType(inner, False), e.span)
                return self.bounded_type(T.RefType(inner, e.op == "&mut"), e.span)
            self.error("N005", "expected a type, found an expression", e.span, label="not a type")
            return ERR
        if isinstance(e, ast.PtrType):
            inner = self.eval_type(e.pointee, owner, scope)
            if is_err(inner):
                return ERR
            return self.bounded_type(T.RawPtrType(inner, e.mut), e.span)
        if isinstance(e, ast.StructType):
            self.error("T015", "anonymous struct types are not supported; bind the struct to a `const`",
                       e.span, help="`const Point = struct { x: i32, y: i32 }` (decisions D-023)")
            return ERR
        if isinstance(e, ast.EnumType):
            self.error("T015", "anonymous enum types are not supported; bind the enum to a `const`",
                       e.span, help="`const Color = enum { Red, Green }` (decisions D-067)")
            return ERR
        if isinstance(e, ast.UnionType):
            self.union_unsupported(e.span)
            return ERR
        if isinstance(e, ast.InterfaceType):
            self.error("T015", "anonymous interfaces are not supported; bind the interface to a `const`",
                       e.span, help="`const Writer = interface { ... }` (spec 3.5, decisions D-191)")
            return ERR
        if isinstance(e, ast.ArrayType):
            n = self.eval_array_length(e.length, owner, scope)
            elem = self.eval_type(e.elem, owner, scope)
            if n < 0 or is_err(elem):
                return ERR
            return self.bounded_type(T.ArrayType(elem, n), e.span)
        if isinstance(e, ast.SliceType):
            elem = self.eval_type(e.elem, owner, scope)
            if is_err(elem):
                return ERR
            if e.mut:
                self.error("T015", "mutable slices `[]mut T` are not supported yet", e.span,
                           label="not supported yet",
                           help="`[]mut T` arrives with the full borrow checker in phase 2f (decisions D-058); "
                                "pass `&mut [N]T` instead")
                return ERR
            return self.bounded_type(T.SliceType(elem, False), e.span)
        if isinstance(e, ast.OptionalType):
            inner = self.eval_type(e.inner, owner, scope)
            if is_err(inner):
                return ERR
            if is_never(inner):
                self.error("T015", "`?never` is not supported", e.span, label="no value of type `never` exists")
                return ERR
            if T.type_parts(inner, T.MAX_TYPE_PARTS) >= T.MAX_TYPE_PARTS:
                self.type_too_large_text("?" + str(inner), e.span)  # D-153
                return ERR
            return self.option_of(inner)
        if isinstance(e, ast.ErrorUnionType):
            if e.error is None:
                self.eval_type(e.ok, owner, scope)
                self.error("T015", "an inferred error set `!T` is only allowed as the return type of a declared "
                           "function", e.span, label="no function body to infer the error set from",
                           help="name the error type: `MyError!T` (an error enum), or `f.Error!T` for the "
                                "error set inferred for a function `f` declared with `!T` (decisions D-124)")
                return ERR
            ok = self.eval_type(e.ok, owner, scope)
            err = self.eval_type(e.error, owner, scope)
            if is_err(ok) or is_err(err):
                return ERR
            if is_never(ok) or is_never(err):
                self.error("T015", "`never` cannot be the success or error type of an error union", e.span,
                           label="no value of type `never` exists")
                return ERR
            if T.type_parts(T.TupleType((ok, err)), T.MAX_TYPE_PARTS) > T.MAX_TYPE_PARTS:
                self.type_too_large_text(str(err) + "!" + str(ok), e.span)  # D-153
                return ERR
            return self.result_of(ok, err)
        if isinstance(e, ast.FnTypeExpr):
            return self.bounded_type(self.eval_fn_type(e, owner, scope), e.span)
        if isinstance(e, ast.DynType):
            it = self.dyn_iface(e.iface, e.linear, e.span, owner, scope)
            if it is None:
                return ERR
            return T.DynType(it, not e.shared)  # phase 4h (decisions D-200)
        if isinstance(e, ast.DynConvert):
            self.error("N005", "expected a type, found a `dyn` conversion", e.span, label="a value, not a type",
                       help="the type of a view is written without an argument: `dyn I` (made from `&mut x`) or "
                            "`dyn &I` (made from `&x`) (decisions D-200)")
            return ERR
        if isinstance(e, ast.Tuple):
            elems: list[T.Type] = []
            bad = False
            for el in e.elems:
                et = self.eval_type(el, owner, scope)
                if is_err(et):
                    bad = True
                elems.append(et)
            if bad:
                return ERR
            return self.bounded_type(T.TupleType(tuple(elems)), e.span)
        if isinstance(e, ast.If) and e.is_comptime:
            # `comptime if c { u8 } else { u64 }`: the taken branch's type
            # (D-155, D-161), evaluated like any comptime type expression.
            return self.eval_type_value(e, owner, scope)
        if isinstance(e, ast.BuiltinCall):
            if e.name == "This":
                return self.this_type(e, owner)  # phase 4c (D-158)
            if e.name == "compile_error":
                # Evaluated here, so it fails the compilation (C011; its type
                # `never` is no type: D-157, D-161).
                return self.eval_type_value(e, owner, scope)
            if e.name in LATER_BUILTINS:
                self.error("T015", f"`@{e.name}` is not supported yet: {LATER_BUILTINS[e.name]}", e.span,
                           label="not supported yet")
                return ERR
            if e.name not in KNOWN_BUILTINS:
                self.error("N001", f"cannot find the builtin `@{e.name}`", e.span, label="unknown builtin",
                           help="the builtins are " + ", ".join("`@" + n + "`" for n in KNOWN_BUILTINS)
                                + " (decisions D-157)")
                return ERR
            self.error("N005", f"expected a type, found `@{e.name}(...)`", e.span, label="not a type")
            return ERR
        if isinstance(e, ast.Call):
            if self.is_range_ctor(e, owner, scope):
                return self.eval_range_type(e, owner, scope)
            if self.is_ast_ctor(e, owner, scope):
                return self.eval_ctor_call(e, owner, scope)  # `Ast(K)` (phase 4e, D-170)
            csym = self.code_callee(e, owner, scope)
            if csym is not None:
                return self.expand_type(e, csym, owner, scope)  # a macro in a type position (phase 4f, D-182)
            return self.eval_ctor_call(e, owner, scope)  # a type constructor (phase 4b, D-146)
        if isinstance(e, ast.Index) and self.value_rooted(e, scope):
            return self.eval_type_value(e, owner, scope)  # `TS[0]` (D-145, D-153)
        self.error("N005", "expected a type, found an expression", e.span, label="not a type")
        return ERR

    def value_rooted(self, e: ast.Expr, scope: R.LocalScope | None) -> bool:
        """``e`` is a path of fields and elements whose root names a comptime
        value that is not a type -- a constant or a comptime parameter -- so
        in a type position it is evaluated and must be a `type` (``C.t``,
        ``TS[0]``, ``FIELDS[1].ty``, ``c.t`` for ``comptime c: Cfg``;
        decisions D-145, D-153)."""
        root = unparen(e)
        while isinstance(root, ast.Field) or isinstance(root, ast.Index):
            root = unparen(root.base)
        if not isinstance(root, ast.Name):
            return False
        if scope is not None:
            entry = scope_entry(scope, root.ident, root.hygiene)
            if entry is not None:
                return (isinstance(entry, R.ConstValue) and entry.kind != "type" and entry.kind != "error"
                        and entry.kind != "runtime" and entry.kind != "opaque")
        sym = self.lookup_name(root.ident, None, root.hygiene)
        if not isinstance(sym, R.ConstSymbol) or sym.struct is not None or sym.enum is not None:
            return False
        v = self.eval_const(sym, root.span)
        return v.kind != "type" and v.kind != "error" and v.kind != "runtime"

    def eval_type_value(self, e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None) -> T.Type:
        """A comptime expression in a type position that is not type syntax
        (``C.t``, ``TS[0]``): evaluated once per (expression, scope, owner)
        to a `type` (spec 6.1 "an expression in a position requiring a type
        must be comptime"; decisions D-145, D-153)."""
        found = self.ctor_cache.get(e)
        if found is not None:
            for entry in found:
                if entry[0] is scope and entry[1] is owner:
                    return entry[2]
        else:
            found = []
            self.ctor_cache[e] = found
        t: T.Type = ERR
        res = self.comptime_eval(e, T.TYPE, owner, scope, e.span, "evaluating this type",
                                 see_topics=scope is not None)
        if res.ok and isinstance(res.value, CT.VType):
            t = res.value.ty
        found.append((scope, owner, t))
        return t

    def union_unsupported(self, span: Span) -> None:
        """Untagged unions (spec 3) are not implemented by charmi0 yet, so a
        `union` expression is no type value either (decisions D-153)."""
        self.error("T015", "untagged `union` types are not implemented in charmi0 yet", span,
                   label="not supported yet",
                   help="use an `enum` with payloads (a tagged union) instead (decisions D-153)")

    def bounded_type(self, t: T.Type, span: Span) -> T.Type:
        """``t`` unless it has more than ``MAX_TYPE_PARTS`` parts (counted
        as a tree): then C002 and the error type, so that no query on a type
        takes exponential time (decisions D-153)."""
        if is_err(t) or T.type_parts(t, T.MAX_TYPE_PARTS) <= T.MAX_TYPE_PARTS:
            return t
        self.type_too_large(t, span)
        return ERR

    def type_too_large(self, t: T.Type, span: Span) -> None:
        self.type_too_large_text(str(t), span)

    def type_too_large_text(self, shown: str, span: Span) -> None:
        text = CT.clip_text(shown, CT.MAX_ARG_TEXT)
        self.error("C002", f"the type `{text}` has more than {T.MAX_TYPE_PARTS} parts", span,
                   label="too large a type",
                   help=f"a type may have at most {T.MAX_TYPE_PARTS} parts counted as a tree (a type that "
                        "contains a part twice counts it twice), so that compile time stays bounded; a type "
                        "argument that doubles at every level of a recursion reaches it quickly (decisions D-153)")

    def eval_error_set_type(self, fsym: R.FnSymbol, e: ast.Field, scope: R.LocalScope | None) -> T.Type:
        """The type ``f.Error`` (spec 5.1): the inferred error set of the
        function ``f``, which must return ``!T``.  It names a set that
        only exists once function bodies are checked, so it may be written
        in signatures and bodies, not in struct fields, enum payloads or
        type constants (T015; D-124)."""
        if not self.has_inferred_set(fsym):
            self.error("N004", f"`{fsym.qual_name}` has no inferred error set: it does not return `!T`",
                       e.name_span, label="no `Error` here",
                       help=f"`{fsym.qual_name}.Error` names the error set the compiler infers for a function "
                            "declared `fn f(...) !T` (decisions D-124)")
            return ERR
        d = fsym.decl
        if fsym.template is None and isinstance(d, ast.FnDecl) and has_comptime_params(d):
            # A generic: each instance infers its own set, and there is no
            # syntax for an instance's (decisions D-153).
            self.report_once("T015", f"`{fsym.qual_name}` is generic, so `{fsym.qual_name}.Error` names no error set: "
                             "each instance infers its own", e.span, label="no single error set",
                             help=f"declare the function using it with `!T` to infer a set that widens the "
                                  f"instance's, or convert the error with `map_err` (decisions D-124, D-153)")
            return ERR
        if not self.error_set_nameable(fsym, e, scope):
            return ERR
        return self.get_error_set(fsym)

    def error_set_nameable(self, fsym: R.FnSymbol, e: ast.Field, scope: R.LocalScope | None) -> bool:
        """``f.Error`` may be named here (D-124): in a function signature or
        body.  Otherwise T015 (once per expression: ``type_path`` and
        ``eval_type`` may both look at it) and False: in an extern
        declaration (no C layout), and in struct fields, enum payloads and
        constants outside function bodies, which are evaluated before any
        signature exists (no body could be checked to resolve the set)."""
        if self.in_extern_sig:
            self.report_once("T015", f"the inferred error set `{fsym.qual_name}.Error` cannot appear in an extern "
                             "declaration", e.span, label="no C layout",
                             help="C code cannot know the variants or the tag of an inferred error set (they are "
                                  "not part of the language); extern signatures may use integers, floats, `bool` "
                                  "and raw pointers (decisions D-028, D-124)")
            return False
        if self.sig_params is None and (scope is None or self.const_inits > 0):
            self.report_once("T015", f"the inferred error set `{fsym.qual_name}.Error` can only be named in "
                             "function signatures and bodies", e.span, label="not allowed here",
                             help="struct fields, enum payloads and constants (of a module or a type) are "
                                  "evaluated before any function body is checked, so they cannot use a set "
                                  "inferred from one: name an error enum (decisions D-124)")
            return False
        return True

    def is_range_ctor(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> bool:
        """``Range(...)`` naming the built-in type constructor (no user
        declaration named ``Range`` in scope)."""
        callee = unparen(e.callee)
        return (isinstance(callee, ast.Name) and callee.ident == "Range"
                and not self.name_exists("Range", owner, scope))

    def eval_range_type(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> T.Type:
        """``Range(T, lo, hi)`` (spec 3; phase 3b, decisions D-120): ``T`` an
        integer type, ``lo`` and ``hi`` integer constants (comptime arrives
        in phase 4) with ``T.MIN <= lo < hi <= T.MAX + 1``."""
        if len(e.args) != 3:
            self.error("T002", f"`Range` takes 3 arguments (a type and two bounds) but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected `Range(T, lo, hi)`")
            return ERR
        base = self.eval_type(e.args[0], owner, scope)
        lo = self.range_bound(e.args[1], owner, scope)
        hi = self.range_bound(e.args[2], owner, scope)
        if is_err(base) or lo is None or hi is None:
            return ERR
        if not isinstance(base, T.IntType):
            self.error("T001", f"`Range` takes an integer type, found `{base}`", e.args[0].span,
                       label="expected an integer type", help="write `Range(u8, 0, 10)` (decisions D-120)")
            return ERR
        if lo >= hi or lo < base.min or hi > base.max + 1:
            self.error("T004", f"`Range({base}, {lo}, {hi})` has no values in `{base}`" if lo >= hi
                       else f"the bounds of `Range({base}, {lo}, {hi})` exceed `{base}`", e.span,
                       label=f"needs {base.min} <= lo < hi <= {base.max + 1}",
                       help="`Range(T, lo, hi)` holds the values of `T` from `lo` up to, but not including, "
                            "`hi` (decisions D-120)")
            return ERR
        return T.RangeType(base, lo, hi)

    def range_bound(self, e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None) -> int | None:
        """A bound of ``Range(T, lo, hi)``: an integer known at compile time
        (any integer type or untyped; computed by comptime code since phase
        4a, decisions D-143 amending D-120).  None after reporting an error."""
        res = self.comptime_eval(e, None, owner, scope, e.span, "evaluating this `Range` bound",
                                 see_topics=scope is not None)
        if not res.ok:
            return None
        if is_int_value(res.value) and (is_comptime_int(res.ty) or isinstance(res.ty, T.IntType)):
            assert isinstance(res.value, int)
            return res.value
        self.error("T001", f"the bounds of `Range` must be integers known at compile time, found `{res.ty}`", e.span,
                   label="expected an integer",
                   help="write integer constants or comptime integer expressions (decisions D-120, D-143)")
        return None

    def index_type(self, base: T.Type, span: Span, what: str) -> T.Type:
        """``xs.Index`` (spec 5.3; decisions D-122) for a value or type
        ``what`` of type ``base``: ``Range(usize, 0, N)`` for an array
        ``[N]T`` (also through references); a slice's is a dependent type
        (it depends on the slice's run-time length), deferred."""
        t = base
        while isinstance(t, T.RefType):
            t = t.pointee
        if isinstance(t, T.ArrayType):
            if t.length == 0:
                self.error("T015", f"`{what}.Index` of `{t}` has no values", span,
                           label="an empty array has no index")
                return ERR
            return T.RangeType(T.USIZE, 0, t.length)
        if isinstance(t, T.SliceType):
            self.error("T015", f"`{what}.Index` of the slice type `{t}` is not supported", span,
                       label="a slice's length is only known at run time",
                       help="`xs.Index` of a slice would be a type depending on a run-time value; test the index "
                            "instead (`if i < xs.len { xs[i] }`), or use `xs.get(i)` (decisions D-122)")
            return ERR
        self.error("N004", f"no associated item named `Index` in `{t}`", span, label="not found",
                   help="`xs.Index` is the index type of an array `xs` (decisions D-122)")
        return ERR

    def eval_fn_type(self, e: ast.FnTypeExpr, owner: T.Type | None,
                     scope: R.LocalScope | None) -> T.Type:
        """``fn(A, B) R`` (spec 3, decisions D-090); ``R`` defaults to void.
        ``extern "c" fn`` (spec 7.2) and variadic fn types are phase 6."""
        params: list[T.Type] = []
        bad = False
        for p in e.params:
            pt = self.eval_type(p, owner, scope)
            if is_err(pt):
                bad = True
            params.append(pt)
        ret: T.Type = T.VOID
        if e.ret is not None:
            ret = self.eval_type(e.ret, owner, scope)
            if is_err(ret):
                bad = True
        if bad:
            return ERR
        if e.is_extern_c:
            self.error("T015", "`extern \"c\" fn` types arrive with C function pointers in phase 6", e.span,
                       label="not supported yet",
                       help="a Charmi `fn(...)` type holds a Charmi function (decisions D-090)")
            return ERR
        if e.variadic:
            self.error("T015", "variadic function types are not supported", e.span,
                       label="not supported", help="only `extern \"c\"` declarations may be variadic (decisions D-028)")
            return ERR
        return T.FnType(tuple(params), ret, False)

    def eval_array_length(self, e: ast.Expr, owner: T.Type | None,
                          scope: R.LocalScope | None) -> int:
        """The length of ``[e]T``: a ``usize`` known at compile time (spec 3,
        6.1: evaluated by comptime code, decisions D-143).  Returns -1 after
        reporting an error (a run-time value is C008)."""
        res = self.comptime_eval(e, None, owner, scope, e.span, "evaluating this array length", hint=T.USIZE,
                                 see_topics=scope is not None)
        if not res.ok:
            return -1
        if is_int_value(res.value) and (is_comptime_int(res.ty) or res.ty == T.USIZE):
            assert isinstance(res.value, int)
            if not T.USIZE.contains(res.value):
                self.error("T004", f"array length {res.value} does not fit in `usize`", e.span,
                           label=f"out of range for `usize` ({range_text(T.USIZE)})")
                return -1
            return res.value
        self.error("T001", f"array length must be a `usize` known at compile time, found `{res.ty}`",
                   e.span, label="expected a `usize`")
        return -1

    def lookup_type_name(self, name: str, span: Span, owner: T.Type | None,
                         scope: R.LocalScope | None, hyg: int = 0) -> T.Type:
        if scope is not None:
            entry = scope_entry(scope, name, hyg)
            if is_value_entry(entry):
                self.error("N005", f"expected a type, found local variable `{name}`", span,
                           label="not a type")
                return ERR
            if isinstance(entry, R.ConstValue):
                if entry.kind == "type" and entry.type_value is not None:
                    return entry.type_value
                if entry.kind == "error":
                    return ERR
                self.error("N005", f"expected a type, found constant `{name}`", span, label="not a type")
                return ERR
        if name == "Self":
            so = self.self_owner(owner, hyg)
            if so is not None:
                return so
        sym = self.lookup_name(name, span, hyg)
        if isinstance(sym, R.ErrorSymbol):
            return ERR
        if isinstance(sym, R.ConstSymbol):
            v = self.eval_const(sym, span)
            if v.kind == "type" and v.type_value is not None:
                return v.type_value
            if v.kind == "error":
                return ERR
            self.error("N005", f"expected a type, found constant `{name}`", span, label="not a type")
            return ERR
        if isinstance(sym, R.FnSymbol) or isinstance(sym, R.ExternFnSymbol):
            self.error("N005", f"expected a type, found function `{name}`", span, label="not a type")
            return ERR
        if isinstance(sym, R.ImportSymbol):
            return self.symbol_type(sym, span, name)
        if name in T.PRIMITIVES:
            # `comptime_int` / `comptime_float` / `type`: positions that run
            # at run time check for them (C008, decisions D-137, D-145).
            return T.PRIMITIVES[name]
        if name == "Self":
            self.error("N001", "`Self` is only available inside a struct or enum body", span,
                       label="not inside a struct or enum")
            return ERR
        soft = self.soft_builtin_type(name, span)  # `TypeKind`, `Field`, `Variant`, `Decl` (D-154)
        if soft is not None:
            return soft
        self.error("N001", f"cannot find type `{name}` in this scope", span, label="not found")
        return ERR

    # -- interfaces (phase 4g, spec 3.5, decisions D-191..D-198) -------------

    def report_interface_as_type(self, it: T.InterfaceType, span: Span) -> None:
        """N005: an interface in a position that needs the type of a value
        (``let x: Writer``, a field, a run-time parameter, ``&Writer``,
        ``[]Writer``, ``?Writer``; decisions D-192)."""
        self.report_once("N005", f"`{it}` is an interface, not a type", span,
                         label="an interface is no value type",
                         help=f"take a type that satisfies it: `comptime W: {it}` and a `W` (or `&mut W`) "
                              f"parameter, or a view of one through its function table: `dyn {it}` (made from "
                              f"`&mut x`) or `dyn &{it}` (made from `&x`) (spec 3.5, decisions D-192, D-200)")

    def eval_constraint_type(self, e: ast.Expr, owner: T.Type | None,
                             scope: R.LocalScope | None) -> T.Type:
        """The annotation of a comptime parameter or the argument of
        ``satisfies``: like ``eval_type``, except that an interface is
        accepted (``comptime W: Writer``, decisions D-195).  An interface
        still being built (named from one of its own member signatures,
        which may name its view, decisions D-205) has no members yet: T018,
        as for any value that depends on itself (D-199)."""
        t = self.eval_type_inner(e, owner, scope)
        if isinstance(t, T.InterfaceType) and self.unbuilt_interface(t, e.span):
            return ERR
        return t

    def unbuilt_interface(self, it: T.InterfaceType, span: Span) -> bool:
        """T018 (once per place) when ``it``'s member table is still being
        built, so nothing can be asked of its members: a constraint or a
        satisfaction question in one of its own member signatures
        (decisions D-199, D-205).  Naming its view, ``dyn &I``, is fine."""
        if it.built:
            return False
        self.report_once("T018", f"the interface `{it}` is used while it is being defined", span,
                         label="its member table is still being built",
                         help=f"a member signature of `{it}` may name its view (`dyn &{it}`), but cannot constrain a "
                              "type by it or ask what satisfies it (decisions D-199, D-205)",
                         secondary=self.defined_here(it))
        return True

    def defined_here(self, it: T.InterfaceType) -> list[Label]:
        if it.span is None:
            return []
        return [Label(it.span, "defined here")]

    def comptime_param_type(self, e: ast.Expr, owner: T.Type | None,
                            scope: R.LocalScope | None) -> tuple[T.Type, T.InterfaceType | None]:
        """A comptime parameter's declared type and constraint: ``comptime
        W: Writer`` is a type parameter (``type``) constrained by ``Writer``
        (spec 3.5 "Constraints", decisions D-195)."""
        t = self.eval_constraint_type(e, owner, scope)
        if isinstance(t, T.InterfaceType):
            return T.TYPE, t
        return t, None

    def declared_constraint(self, e: ast.Expr, owner: T.Type | None, env: R.LocalScope | None,
                            earlier: list[str], key: tuple[int, int]) -> T.InterfaceType | None:
        """The interface a comptime parameter's annotation names when it is
        known at the declaration (``Writer``, ``io.Writer``, ``Sink(u8)``):
        a path or a type-constructor call that names no earlier comptime
        parameter (a constraint that does, ``Sink(T)``, is known per call
        only).  Reports nothing but the errors of constants it evaluates."""
        u = unparen(e)
        if isinstance(u, ast.Name) and u.ident == "type":
            return None
        if mentions_name(u, earlier):
            return None
        if not isinstance(u, (ast.Name, ast.Field, ast.Call)):
            return None
        # A type that needs this very parameter's type is T018 there, as
        # when a call evaluates it (``check_template_call``, D-143, D-153).
        self.param_types_evaluating.add(key)
        t = self.type_path(u, owner, env)
        self.param_types_evaluating.discard(key)
        if isinstance(t, T.InterfaceType) and t.built:
            return t  # one still being built is T018 where the annotation is evaluated (D-205)
        return None

    def create_interface(self, node: ast.InterfaceType, name: str, module: R.ModuleScope, env: R.LocalScope | None,
                         exported: bool, package_exported: bool, span: Span | None,
                         sym: R.ConstSymbol | None = None, entry: "CT.MemoEntry | None" = None) -> T.InterfaceType:
        """``const I = interface { ... }`` (``sym``), or an ``interface``
        expression evaluated in comptime code (a type constructor's result,
        named like its call): a new nominal interface (decisions D-191,
        D-192).  Its embedded interfaces are evaluated now (a cycle is the
        constant evaluator's T018), then its member table is built and its
        own members are checked (C005, N002)."""
        it = T.InterfaceType(name=name, span=span, module=module, node=node, env=env, exported=exported,
                             package_exported=package_exported, hygiene=node.hygiene)
        it.constructed = sym is None
        it.precheck_only = self.scope_holds_param(env)  # made by a generic's pre-check (D-199)
        it.self_param = T.ParamType("Self", True, it)
        if sym is not None:
            # Named while its members are built, as a struct is (`next:
            # ?&L`): a member signature may name the interface's own view,
            # `dyn &Node`, or a type that does (decisions D-205).
            sym.value = R.ConstValue("type", T.TYPE, type_value=it)
        if entry is not None and entry.partial is None:
            entry.partial = it
        self.interfaces.append(it)
        errors_before = self.diags.error_count()
        self.check_attrs(node.attrs)
        embed_spans: list[Span] = []
        for em in node.embeds:
            ue = unparen(em)
            if (isinstance(ue, ast.Call) and not self.is_type_like(ue, None, env)
                    and self.path_fn_symbol(ue.callee, None, env) is None):
                # `Ok(u8)`: a variant-shaped entry is no embedded interface
                # (decisions D-191, D-199).
                self.error("N005", f"`{source_text(em.span)}` is not an interface", em.span,
                           label="not an interface",
                           help="an interface lists methods (`fn`), associated constants (`const`) and embedded "
                                "interfaces; variants belong in an `enum` (spec 3.5)")
                it.has_error = True
                continue
            et = self.eval_type_inner(em, None, env)
            if is_err(et):
                continue
            if not isinstance(et, T.InterfaceType):
                self.report_not_interface(et, em.span, "embedded", self.return_type_hint(node, em))
                continue
            if not et.built:
                # An interface still being built (a constant's, named while
                # its members are built, or a memoized constructor's): an
                # embedding cycle (`const A = interface { A }`, `I(T)`
                # embedding `J(T)` embedding `I(T)`), T018 (decisions D-199,
                # D-205).
                self.error("T018", f"the interface `{et}` embeds itself", em.span,
                           label="an embedding cycle",
                           help="an interface cannot embed itself, directly or through other interfaces (spec 3.5)")
                it.has_error = True
                continue
            it.embeds.append(et)
            embed_spans.append(em.span)
        self.build_members(it, embed_spans)
        if self.diags.error_count() > errors_before:
            it.has_error = True
        return it

    def return_type_hint(self, node: ast.InterfaceType, em: ast.Expr) -> str | None:
        """The help for an embedded type written on the line after a method
        signature without a return type: it is that method's return type,
        which must start on the signature's line (decisions D-191, D-199)."""
        for d in node.decls:
            if not isinstance(d, ast.FnDecl) or d.body is not None or d.ret is not None:
                continue
            if d.span.file is not em.span.file or d.span.end > em.span.start:
                continue
            between = d.span.file.text[d.span.end:em.span.start]
            if between.strip() == "" and between.count("\n") == 1:
                return (f"a method's return type starts on its signature's line: write `{source_text(d.span)} "
                        f"{source_text(em.span)}` on one line; on its own line `{source_text(em.span)}` is an "
                        "embedded interface (decisions D-191)")
        return None

    def report_not_interface(self, t: T.Type, span: Span, what: str, hint: str | None = None) -> None:
        """N005: a type where an interface is needed (an embedding, the
        argument of ``satisfies``; decisions D-192)."""
        if hint is not None:
            help = hint
        elif what == "embedded":
            help = "an interface embeds other interfaces: `interface { Reader, Writer }` (spec 3.5)"
        else:
            help = "`T.satisfies(I)` asks whether `T` has the members of the interface `I` (spec 3.2, 3.5)"
        self.error("N005", f"`{t}` is not an interface", span, label="not an interface", help=help)

    def build_members(self, it: T.InterfaceType, embed_spans: list[Span]) -> None:
        """The member table of ``it`` (decisions D-192): the embedded
        tables in listing order (depth-first, as their own tables are), a
        name reached twice through a diamond kept once at its first
        position, then the own members in declaration order.  C005 at the
        interface for a name reached twice with different signatures, a
        method and a constant with one name, or two different defaults."""
        node = it.node
        assert isinstance(node, ast.InterfaceType)
        table: list[T.InterfaceMember] = []
        index: dict[str, int] = {}
        k = 0
        while k < len(it.embeds):
            for m in it.embeds[k].members:
                self.add_member(it, table, index, m, embed_spans[k], True)
            k += 1
        own: dict[str, Span] = {}
        own_members: list[T.InterfaceMember] = []
        for d in node.decls:
            if isinstance(d, ast.FnDecl):
                kind = "fn"
            elif isinstance(d, ast.ConstDecl):
                kind = "const"
            else:
                continue
            if not R.check_item_name(d.name, d.name_span, self.diags):
                continue
            if d.name in own:
                R.report_duplicate(d.name, d.name_span, own[d.name], self.diags)
                continue
            own[d.name] = d.name_span
            m = T.InterfaceMember(d.name, kind, d, it)
            if isinstance(d, ast.FnDecl) and d.body is not None:
                m.default_decl = d
                m.default_iface = it
            if isinstance(d, ast.ConstDecl) and d.value is not None:
                m.default_decl = d
                m.default_iface = it
            m.text = self.member_text(d)
            own_members.append(m)
        # Every name is known before any own signature is evaluated, so a
        # signature may name a member declared after it (`Self.Item`).
        lookup: dict[str, T.InterfaceMember] = {}
        for m in table:
            lookup[m.name] = m
        for m in own_members:
            lookup[m.name] = m
        it.by_name = lookup
        for m in own_members:
            if not self.check_own_member(it, m):
                m.has_error = True
            self.add_member(it, table, index, m, m.decl.name_span, False)
        it.members = table
        by_name: dict[str, T.InterfaceMember] = {}
        for m in table:
            by_name[m.name] = m
        it.by_name = by_name
        it.built = True

    def member_text(self, d: ast.Item) -> str:
        """A member's signature as written, on one line (``fn flush(self:
        &mut Self) IoError!void``, ``const MAX: usize``)."""
        if isinstance(d, ast.FnDecl):
            end = d.span.end
            if d.body is not None:
                end = d.body.span.start
            text = source_text(Span(d.span.file, d.span.start, end))
        elif isinstance(d, ast.ConstDecl):
            end = d.span.end
            if d.value is not None:
                end = d.name_span.end
                if d.ty is not None:
                    end = d.ty.span.end
            text = source_text(Span(d.span.file, d.span.start, end))
        else:
            return ""
        parts: list[str] = []
        for ln in text.split("\n"):
            s = ln.strip()
            if s != "":
                parts.append(s)
        return " ".join(parts)

    def check_own_member(self, it: T.InterfaceType, m: T.InterfaceMember) -> bool:
        """C005 at the interface for a method without a ``self: Self`` /
        ``&Self`` / ``&mut Self`` receiver or with a ``comptime`` parameter
        and for a constant without a type (spec 3.5 "Members", decisions
        D-192); the signature is evaluated with ``Self`` the interface's
        opaque ``self_param`` (its errors reported here, once).  A default
        constant's value is evaluated now, once."""
        d = m.decl
        if isinstance(d, ast.FnDecl):
            ret = unparen(d.ret) if d.ret is not None else None
            if isinstance(ret, ast.ErrorUnionType) and ret.error is None:
                # A member's signature is the same for every satisfying type
                # (spec 3.5 "Satisfaction"), so no error set is inferred per
                # type -- not for a default method either (decisions D-199).
                self.error("C005", f"the interface method `{it}.{m.name}` cannot return an inferred error set `!T`",
                           ret.span, label="an inferred error set",
                           help="an interface method's signature is the same for every satisfying type: name the "
                                "error type, e.g. `IoError!usize` (spec 3.5, decisions D-199)")
                return False
            for p in d.params:
                if p.is_comptime:
                    self.error("C005", f"the interface method `{it}.{m.name}` cannot take the `comptime` parameter "
                               f"`{p.name}`", p.name_span, label="a comptime parameter",
                               help="an interface method is called through constraints and function tables, so "
                                    "its parameters are run-time values (spec 3.5 \"Members\")")
                    return False
            sig = self.member_sig(m, it.self_param, False)
            if sig is None:
                return self.sig_known_per_type(m, it.self_param)
            if sig.self_kind == "":
                self.error("C005", f"the interface method `{it}.{m.name}` has no receiver", d.name_span,
                           label="needs `self: Self`, `self: &Self` or `self: &mut Self` first",
                           help="an interface method names its receiver first, with `Self` standing for the "
                                "satisfying type: `fn len(self: &Self) usize` (spec 3.5 \"Members\")")
                return False
            return True
        assert isinstance(d, ast.ConstDecl)
        if d.ty is None:
            self.error("C005", f"the associated constant `{it}.{m.name}` of an interface needs a type", d.name_span,
                       label="no type", help=f"declare its type: `const {m.name}: usize` (spec 3.5 \"Members\")")
            return False
        sig = self.member_sig(m, it.self_param, False)
        if sig is None:
            return False
        if d.value is not None:
            m.default_value = self.default_const_value(it, m, sig.ty)
            if m.default_value is None:
                return False
        return True

    def default_const_value(self, it: T.InterfaceType, m: T.InterfaceMember, ty: T.Type) -> R.ConstValue | None:
        """A default constant's value, evaluated once at the interface; it
        may not mention ``Self`` (C006: it is the same for every satisfying
        type; decisions D-197)."""
        d = m.decl
        assert isinstance(d, ast.ConstDecl) and d.value is not None
        found = find_self_name(d.value)
        if found is not None:
            self.error("C006", f"the default value of `{it}.{m.name}` cannot use `Self`", found.span,
                       label=f"not a member of `{it}`",
                       help="a default constant is evaluated once, at the interface, so it is the same for every "
                            "type; declare the constant without a default and give each type its own value "
                            "(spec 3.5, decisions D-197)")
            return None
        if T.contains_param(ty):
            self.error("C006", f"the default value of `{it}.{m.name}` cannot depend on `Self`", d.value.span,
                       label=f"its type `{ty}` depends on `Self`",
                       help="declare the constant without a default (decisions D-197)")
            return None
        prev = self.enter(it.module)
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        bc = BodyChecker(self, None, None, None)
        if it.env is not None:
            assert isinstance(it.env, R.LocalScope)
            bc.scope = R.LocalScope(it.env)
        bc.ct_floor = bc.scope
        saved = bc.enter_ct_region()
        h = bc.expr_to(d.value, ty)
        bc.leave_ct_region(saved)
        res = self.finish_comptime(h, first, errors_before, d.value.span,
                                   f"evaluating the default value of `{it}.{m.name}`")
        self.leave(prev)
        if not res.ok:
            return None
        return result_const(res)

    def add_member(self, it: T.InterfaceType, table: list[T.InterfaceMember], index: dict[str, int],
                   m: T.InterfaceMember, at: Span, via_embed: bool) -> None:
        j = index.get(m.name)
        if j is None:
            index[m.name] = len(table)
            table.append(m)
            return
        old = table[j]
        if old is m or (old.decl is m.decl and old.default_decl is m.default_decl):
            return  # one member reached twice (a diamond)
        if old.has_error or m.has_error:
            return  # reported where it is declared
        secondary = [Label(old.decl.name_span, f"`{m.name}` first declared here")]
        if via_embed:
            secondary.append(Label(m.decl.name_span, f"`{m.name}` declared again here"))
        what = "embeds" if via_embed else "declares"
        if old.kind != m.kind:
            self.error("C005", f"interface `{it}` {what} `{m.name}` both as a method and as a constant", at,
                       label="conflicting member", secondary=secondary,
                       help="a name is one member: rename one of them (spec 3.5 \"Members\")")
            it.has_error = True
            return
        if not self.same_member_sig(old, m, it.self_param):
            self.error("C005", f"interface `{it}` {what} `{m.name}` twice with different signatures: "
                       f"`{old.text}` and `{m.text}`", at, label="conflicting member", secondary=secondary,
                       help="a name declared twice, also through embedding, must have one signature "
                            "(spec 3.5 \"Members\")")
            it.has_error = True
            return
        if old.default_decl is not None and m.default_decl is not None and old.default_decl is not m.default_decl:
            self.error("C005", f"interface `{it}` has two default bodies for `{m.name}`", at,
                       label="a second default", secondary=secondary,
                       help="keep one default (a type's own member always wins over it; spec 3.5)")
            it.has_error = True
            return
        if old.default_decl is None and m.default_decl is not None:
            merged = T.InterfaceMember(old.name, old.kind, old.decl, old.iface)
            merged.default_decl = m.default_decl
            merged.default_iface = m.default_iface
            merged.default_value = m.default_value
            merged.text = old.text
            table[j] = merged

    def member_sig(self, m: T.InterfaceMember, self_ty: T.Type, quiet: bool) -> "MemberSig | None":
        """The signature of the member ``m`` with ``Self`` bound to
        ``self_ty`` (spec 3.5 "Satisfaction": equal after replacing `Self`
        by `T`; decisions D-193), evaluated in its interface's module and
        environment and memoized per (declaration, type).  ``quiet``: the
        errors of an evaluation for a satisfying type are not reported (the
        member's own evaluation reported them); None when it fails."""
        # One declaration may belong to several interfaces made by one
        # constructor (`Sink(u8)`, `Sink(u16)`), each with its environment.
        key = (id(m.decl), m.iface.uid, self_ty)
        if key in self.sig_memo:
            return self.sig_memo[key]
        self.sig_memo[key] = None  # a signature naming itself fails once
        d = m.decl
        iface = m.iface
        assert isinstance(iface.module, R.ModuleScope)
        prev = self.enter(iface.module)
        env = iface.env
        assert env is None or isinstance(env, R.LocalScope)
        scope = R.LocalScope(env)
        cv = R.ConstValue("type", T.TYPE, type_value=self_ty)
        cv.is_param = True
        if not isinstance(self_ty, T.ParamType):
            # `Self.Item` of a type without its own `Item` is the
            # interface's default (decisions D-195, D-199).
            cv.constraint = iface
        define_self(scope, cv, iface)
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        opaque_self = isinstance(self_ty, T.ParamType)
        if opaque_self:
            # With an opaque `Self` a part may need a value known per type
            # only (`[Self.N]u8`): an artefact, not an error (D-199).
            self.begin_precheck()
        saved_sig = self.sig_params
        saved_spans = self.sig_param_spans
        self.sig_params = {}
        self.sig_param_spans = {}
        sig: MemberSig | None = None
        if isinstance(d, ast.ConstDecl):
            ct = ERR
            if d.ty is not None:
                ct = self.eval_type(d.ty, None, scope)
            sig = MemberSig("const", "", [], [], T.VOID, False, ct)
            if is_err(ct):
                sig = None
        elif isinstance(d, ast.FnDecl):
            params: list[T.Type] = []
            names: list[str] = []
            bad = False
            self_kind = ""
            i = 0
            while i < len(d.params):
                p = d.params[i]
                if p.is_comptime:
                    bad = True
                    i += 1
                    continue
                pt = self.eval_type(p.ty, None, scope)
                if is_err(pt):
                    bad = True
                elif not is_err(pt) and contains_comptime_only(pt):
                    if not quiet:
                        self.error("C008", f"the parameter `{p.name}` of `{iface}.{m.name}` has the comptime-only "
                                   f"type `{pt}`", p.ty.span, label="a comptime-only type",
                                   help="interface methods take run-time values (spec 3.5)")
                    bad = True
                if i == 0 and p.name == "self":
                    if pt == self_ty:
                        self_kind = "value"
                    elif isinstance(pt, T.RefType) and pt.pointee == self_ty:
                        self_kind = "mut" if pt.mut else "ref"
                    if self_kind != "":
                        i += 1
                        continue
                params.append(pt)
                names.append(p.name)
                if p.name not in self.sig_params and p.name != "_":
                    self.sig_params[p.name] = pt
                    self.sig_param_spans[p.name] = p.name_span
                i += 1
            ret: T.Type = T.VOID
            if d.ret is not None:
                ret = self.eval_type(d.ret, None, scope)
                if is_err(ret):
                    bad = True
            if not bad:
                sig = MemberSig("fn", self_kind, params, names, ret, d.is_unsafe, T.VOID)
        self.sig_params = saved_sig
        self.sig_param_spans = saved_spans
        if opaque_self:
            self.end_precheck()
            artefact = False
            k = first
            while k < len(self.diags.items):
                if self.diags.items[k].artefact:
                    artefact = True
                k += 1
            if artefact:
                # Known per satisfying type only: no signature here, and
                # nothing reported (decisions D-199).
                drop_errors_since(self.diags, first)
                self.sig_unknown.add(key)
                sig = None
            else:
                k = first
                while k < len(self.diags.items):
                    self.diags.items[k].precheck = False  # real errors of the signature
                    k += 1
        self.leave(prev)
        if self.diags.error_count() > errors_before:
            sig = None
            if quiet:
                drop_errors_since(self.diags, first)
        self.sig_memo[key] = sig
        return sig

    def sig_known_per_type(self, m: T.InterfaceMember, self_ty: T.Type) -> bool:
        """``member_sig(m, self_ty)`` with an opaque ``Self`` needs a value
        each satisfying type gives (``[Self.N]u8``; decisions D-199)."""
        return (id(m.decl), m.iface.uid, self_ty) in self.sig_unknown

    def same_member_sig(self, a: T.InterfaceMember, b: T.InterfaceMember, self_ty: T.Type) -> bool:
        sa = self.member_sig(a, self_ty, True)
        sb = self.member_sig(b, self_ty, True)
        if sa is None or sb is None:
            return True  # reported where it is declared
        return sa.same_as(sb)

    def item_param(self, p: T.ParamType, name: str) -> T.ParamType:
        """``W.Item`` for a constrained ``W`` whose interface declares
        ``const Item: type``: an opaque type of its own with no members
        (decisions D-195), one per (parameter, name)."""
        key = (p.uid, name)
        found = self.item_params.get(key)
        if found is not None:
            return found
        # Linear (unknown) unless the body begins with `comptime
        # assert_free(W.Item)` (decisions D-199).
        t = T.ParamType(p.name + "." + name, key not in self.free_items, None)
        t.item_of = (p, name)
        self.item_params[key] = t
        return t

    def param_assoc_type(self, base: T.ParamType, name: str, span: Span) -> T.Type | None:
        """``W.Item`` in a type position for a constrained ``W``: the opaque
        item type when ``W``'s interface declares ``const Item: type``; C006
        for any other name (None: not reported, the caller does)."""
        it = T.constraint_of(base)
        if it is None:
            return None
        m = it.member(name)
        if m is not None and m.kind == "const":
            sig = self.member_sig(m, base, True)
            if sig is not None and isinstance(sig.ty, T.TypeType):
                return self.item_param(base, name)
        self.report_c006(f"`{name}` is not a type member of `{it}`", span, it,
                         f"`{base}` is constrained by `{it}`, so it has only `{it}`'s members; declare "
                         f"`const {name}: type` in `{it}` to use `{base}.{name}` as a type (spec 3.5, 6.2)")
        return ERR

    def constraint_requires(self, t: T.Type, name: str, scope: R.LocalScope | None) -> bool:
        """An interface ``t`` must satisfy where ``scope`` is declares the
        member ``name`` (so its visibility was checked by satisfaction)."""
        for it in self.constraints_for(t, scope):
            if it.member(name) is not None:
                return True
        return False

    def default_type_member(self, t: T.Type, name: str, scope: R.LocalScope | None,
                            base_e: ast.Expr | None = None) -> T.Type | None:
        """``W.Item`` in an instance where ``W``'s argument has no own
        ``Item``: the default ``const Item: type = ..`` of its interface --
        the interface of the parameter ``W`` names when it is one (two
        parameters bound to one type keep their own interfaces, D-199)."""
        if isinstance(t, (T.StructType, T.EnumType)) and name in t.assoc:
            return None
        cons = self.constraints_for(t, scope)
        if base_e is not None:
            u = unparen(base_e)
            if isinstance(u, ast.Name):
                entry = scope_entry(scope, u.ident, u.hygiene)
                if isinstance(entry, R.ConstValue) and entry.kind == "type" and entry.constraint is not None:
                    cons = [entry.constraint]
        for it in cons:
            m = it.member(name)
            if m is not None and m.kind == "const" and isinstance(m.default_value, R.ConstValue):
                if m.default_value.kind == "type" and m.default_value.type_value is not None:
                    return m.default_value.type_value
        return None

    def report_c006(self, message: str, span: Span, it: T.InterfaceType | None, help: str | None,
                    label: str | None = None) -> None:
        """C006 (spec 3.5, 6.2; decisions D-196): a constrained generic body
        uses something its interface does not declare.  Reported for real
        while the definition check runs (it is no pre-check artefact), once
        per span."""
        if label is None:
            label = f"not a member of `{it}`"
        saved = self.begin_real()
        self.report_once("C006", message, span, label=label, help=help)
        self.end_real(saved)

    def constraints_for(self, t: T.Type, scope: R.LocalScope | None) -> list[T.InterfaceType]:
        """The interfaces the type ``t`` is required to satisfy where
        ``scope`` is: ``t`` is the argument of a constrained comptime
        parameter of the instance (or default-method instance) whose scope
        encloses it (decisions D-196).  Their members -- defaults included --
        are ``t``'s there."""
        out: list[T.InterfaceType] = []
        sc = scope
        while sc is not None:
            for _name, entry in sc.names.items():
                if (isinstance(entry, R.ConstValue) and entry.kind == "type" and entry.constraint is not None
                        and entry.type_value == t):
                    if entry.constraint not in out:
                        out.append(entry.constraint)
            sc = sc.parent
        return out

    def satisfies(self, t: T.Type, it: T.InterfaceType, ms: R.ModuleScope | None = None) -> list["Mismatch"]:
        """Why ``t`` does not satisfy ``it`` seen from module ``ms`` (default:
        the current one): one ``Mismatch`` per member in member-table order,
        empty when it does (spec 3.5 "Satisfaction", decisions D-193).
        Memoized per (interface, type, module)."""
        if ms is None:
            ms = self.scope
        # Its callers report T018 for an interface still being built (no
        # member table yet: nothing may be memoized; D-205).
        assert it.built, "satisfaction asked of an interface being built"
        key = (it.uid, t, id(ms))
        found = self.satisfy_memo.get(key)
        if found is not None:
            self.satisfy_hits += 1
            return found
        out: list[Mismatch] = []
        self.satisfy_memo[key] = out  # a cycle through the same question is satisfied
        prev = self.enter(ms)
        cons = T.constraint_of(t)
        if it.has_error:
            pass  # reported at the interface (no cascade)
        elif cons is not None:
            self.opaque_satisfies(t, cons, it, out)
        elif T.is_closed_param(t):
            # `W.Item` has no members: it satisfies only an interface whose
            # members all have defaults (decisions D-199).
            for m in it.members:
                if not m.has_error and not m.has_default():
                    what = "method" if m.kind == "fn" else "constant"
                    out.append(Mismatch(m, f"`{t}` has no members, so no {what} `{m.text}`", None))
        elif isinstance(t, T.ParamType) or isinstance(t, T.AnyFreeType) or is_err(t):
            pass  # an unconstrained type parameter of the pre-check: each instance checks (D-195)
        else:
            for m in it.members:
                if m.has_error:
                    continue
                mm = self.member_mismatch(t, it, m)
                if mm is not None:
                    out.append(mm)
        self.leave(prev)
        return out

    def opaque_proves(self, p: T.ParamType, have: T.InterfaceType, want: T.InterfaceType) -> bool:
        """Every member of ``want`` (defaults included) is a member of
        ``have`` with an equal signature, so every type satisfying ``have``
        satisfies ``want``: ``p.satisfies(want)`` is comptime-true in the
        definition check (decisions D-198)."""
        if have is want:
            return True
        for m in want.members:
            if m.has_error:
                continue
            hm = have.member(m.name)
            if hm is None or hm.kind != m.kind:
                return False
            if not m.has_default() and hm.has_default():
                return False  # a type may rely on `have`'s default and lack it (decisions D-199)
            sa = self.member_sig(m, p, True)
            sb = self.member_sig(hm, p, True)
            if sa is None or sb is None or not sa.same_as(sb):
                return False
        return True

    def interface_visible(self, it: T.InterfaceType) -> bool:
        """The current module can name ``it`` (decisions D-086, D-104)."""
        if it.module is None or it.module is self.scope or it.exported:
            return True
        return (it.package_exported and isinstance(it.module, R.ModuleScope)
                and R.same_package(it.module, self.scope))

    def opaque_satisfies(self, p: T.ParamType, have: T.InterfaceType, want: T.InterfaceType,
                         out: list["Mismatch"]) -> None:
        """An opaque ``p: have`` satisfies ``want`` when every member of
        ``want`` without a default is a member of ``have`` with an equal
        signature (``Self`` for ``Self``); a defaulted member ``have`` lacks
        is accepted here and checked again in each instance (decisions
        D-195)."""
        if have is want:
            return
        for m in want.members:
            if m.has_error:
                continue
            hm = have.member(m.name)
            if hm is None:
                if m.has_default():
                    continue
                what = "method" if m.kind == "fn" else "constant"
                out.append(Mismatch(m, f"`{have}` has no {what} `{m.text}`", None))
                continue
            if hm.kind != m.kind:
                out.append(Mismatch(m, f"`{m.name}` is a {'method' if hm.kind == 'fn' else 'constant'} of "
                                       f"`{have}`, `{want}` requires `{m.text}`", hm.decl.name_span))
                continue
            sa = self.member_sig(m, p, True)
            sb = self.member_sig(hm, p, True)
            if sa is not None and sb is not None and not sa.same_as(sb):
                out.append(Mismatch(m, f"`{have}` declares `{hm.text}`, `{want}` requires `{m.text}`",
                                    hm.decl.name_span))

    def member_mismatch(self, t: T.Type, it: T.InterfaceType, m: T.InterfaceMember) -> "Mismatch | None":
        """Whether ``t`` has the member ``m`` of ``it`` (decisions D-193):
        an associated fn or const of that name, visible from the current
        module, with an equal signature after replacing ``Self`` by ``t``;
        a member with a default may be absent, but when ``t`` declares it,
        it must match (its own member wins)."""
        asym: R.Symbol | None = None
        if isinstance(t, (T.StructType, T.EnumType)):
            got = t.assoc.get(m.name)
            if isinstance(got, R.Symbol):
                asym = got
        if asym is None:
            if m.has_default():
                return None
            what = "method" if m.kind == "fn" else "constant"
            return Mismatch(m, f"missing {what} `{m.text}`", None)
        if not self.visible(asym):
            where = "its module"
            if asym.pub_package:
                where = "its package"
            return Mismatch(m, f"`{t}.{m.name}` is private to {where}, so it cannot satisfy `{m.text}` here",
                            asym.name_span)
        want = self.member_sig(m, t, True)
        if want is None:
            return Mismatch(m, f"`{m.text}` cannot be evaluated for `{t}`", asym.name_span)
        if m.kind == "const":
            if not isinstance(asym, R.ConstSymbol):
                return Mismatch(m, f"`{t}.{m.name}` is a function, `{it}` requires `{m.text}`", asym.name_span)
            cv = self.eval_const(asym, asym.name_span)
            if cv.kind == "error":
                return None  # reported where it is declared
            have = cv.ty
            if cv.kind == "type":
                have = T.TYPE
            if have == want.ty:
                return None
            if self.const_coerces(cv, want.ty):
                return None
            if is_comptime_int(have) and cv.kind == "int" and isinstance(want.ty, T.FloatType):
                return Mismatch(m, f"`{t}.{m.name}` is the integer constant {cv.int_value}, which is no float (write "
                                   f"`{cv.int_value}.0`); `{it}` requires `{m.text}`", asym.name_span)
            if is_comptime_int(have) and cv.kind == "int":
                return Mismatch(m, f"`{t}.{m.name}` is the integer constant {cv.int_value}, which `{want.ty}` cannot "
                                   f"hold; `{it}` requires `{m.text}`", asym.name_span)
            if is_comptime_float(have) and cv.kind == "float" and isinstance(want.ty, T.FloatType):
                return Mismatch(m, f"`{t}.{m.name}` is the float constant {float_text(cv.float_value)}, which is out of "
                                   f"range for `{want.ty}`; `{it}` requires `{m.text}`", asym.name_span)
            return Mismatch(m, f"`{t}.{m.name}` has type `{have}`, `{it}` requires `{m.text}`", asym.name_span)
        if not isinstance(asym, R.FnSymbol):
            return Mismatch(m, f"`{t}.{m.name}` is a constant, `{it}` requires the method `{m.text}`", asym.name_span)
        if not self.ensure_declared(asym, asym.name_span):
            return None
        if asym.is_template or asym.hfn is None:
            return Mismatch(m, f"`{t}.{m.name}` takes comptime parameters, `{it}` requires `{m.text}`",
                            asym.name_span)
        hfn = asym.hfn
        have_kind = asym.self_kind
        if have_kind is None:
            have_kind = ""
        params: list[T.Type] = []
        k = 0
        if have_kind != "":
            k = 1
        while k < len(hfn.params):
            params.append(hfn.params[k].ty)
            k += 1
        for pt in params:
            if is_err(pt):
                return None
        if is_err(hfn.ret):
            return None
        have_text = self.fn_sig_text(asym)
        if have_kind != want.self_kind:
            return Mismatch(m, f"`{m.name}` takes `{self.receiver_text(have_kind, t)}`, `{it}` requires "
                               f"`{self.receiver_text(want.self_kind, None)}`", asym.name_span)
        if len(params) != len(want.params):
            return Mismatch(m, f"`{have_text}` takes {len(params)} parameter{'' if len(params) == 1 else 's'} "
                               f"after the receiver, `{it}` requires `{m.text}`", asym.name_span)
        i = 0
        while i < len(params):
            if params[i] != want.params[i]:
                return Mismatch(m, f"parameter {i + 1} of `{t}.{m.name}` has type `{params[i]}`, `{it}` requires "
                                   f"`{want.params[i]}` (`{m.text}`)", asym.name_span)
            i += 1
        if hfn.ret != want.ret:
            return Mismatch(m, f"`{t}.{m.name}` returns `{hfn.ret}`, `{it}` requires `{want.ret}` (`{m.text}`)",
                            asym.name_span)
        d = asym.decl
        unsafe = isinstance(d, ast.FnDecl) and d.is_unsafe
        if unsafe != want.is_unsafe:
            what = "is `unsafe`" if unsafe else "is not `unsafe`"
            return Mismatch(m, f"`{t}.{m.name}` {what}, `{it}` requires `{m.text}`", asym.name_span)
        return None

    def const_coerces(self, cv: R.ConstValue, want: T.Type) -> bool:
        """An unannotated ``comptime_int`` / ``comptime_float`` constant
        whose value coerces to the member's type (spec 3.4; decisions
        D-193)."""
        if cv.kind == "int" and is_comptime_int(cv.ty):
            base = T.int_base(want)
            if base is not None:
                if isinstance(want, T.RangeType):
                    return want.contains(cv.int_value)
                return base.contains(cv.int_value)
            return False  # an integer constant is no float (spec 3.4; decisions D-199)
        if cv.kind == "float" and is_comptime_float(cv.ty) and isinstance(want, T.FloatType):
            fv = cv.float_value
            if not isinstance(fv, float):
                return True
            v = round_float(fv, want)
            return not (math.isinf(v) and not math.isinf(fv))  # 1e300 is out of range for `f32` (D-199)
        return False

    def receiver_text(self, kind: str, t: T.Type | None) -> str:
        shown = "Self" if t is None else str(t)
        if kind == "value":
            return "self: " + shown
        if kind == "ref":
            return "self: &" + shown
        if kind == "mut":
            return "self: &mut " + shown
        return "no `self` receiver"

    def fn_sig_text(self, sym: R.FnSymbol) -> str:
        d = sym.decl
        if not isinstance(d, ast.FnDecl):
            return sym.name
        end = d.span.end
        if d.body is not None:
            end = d.body.span.start
        parts: list[str] = []
        for ln in source_text(Span(d.span.file, d.span.start, end)).split("\n"):
            s = ln.strip()
            if s != "":
                parts.append(s)
        text = " ".join(parts)
        if text.startswith("pub(package) "):
            text = text[len("pub(package) "):]
        elif text.startswith("pub "):
            text = text[4:]
        return text

    def require_satisfies(self, t: T.Type, it: T.InterfaceType, span: Span, what: str) -> bool:
        """C005 at ``span`` (the comptime argument, the ``I.m(x)`` receiver)
        when ``t`` does not satisfy ``it``: one note per member, secondary
        labels at the interface member ("required here") and at the type's
        member or declaration (decisions D-193).  An interface whose
        definition reported an error satisfies nothing, silently (no
        cascade)."""
        if it.has_error or self.unbuilt_interface(it, span):
            return False
        mism = self.satisfies(t, it)
        if len(mism) == 0:
            return True
        notes: list[str] = []
        secondary: list[Label] = []
        for mm in mism:
            notes.append(mm.note)
            secondary.append(Label(mm.member.decl.name_span, "required here"))
            if mm.at is not None:
                secondary.append(Label(mm.at, "declared here"))
        tspan = None
        if isinstance(t, (T.StructType, T.EnumType)) and t.span is not None:
            tspan = t.span
        if tspan is not None:
            found = False
            for mm in mism:
                if mm.at is not None:
                    found = True
            if not found:
                secondary.append(Label(tspan, f"`{t}` declared here"))
        n = len(mism)
        real = T.constraint_of(t) is not None  # a definition check's own error (D-195), never a pre-check artefact
        saved = 0
        if real:
            saved = self.begin_real()
        self.error("C005", f"`{t}` does not satisfy the interface `{it}` ({n} member{'' if n == 1 else 's'} "
                   f"missing or different)", span, label=f"{what} must satisfy `{it}`", secondary=secondary,
                   notes=notes, help=f"give `{t}` the members `{it}` requires, with `Self` replaced by `{t}` "
                                     "(spec 3.5 \"Satisfaction\")")
        if real:
            self.end_real(saved)
        return False

    def check_interface_defaults(self) -> None:
        """The default methods of every interface made so far, each checked
        once at its interface like a constrained generic with ``comptime
        Self: I`` (spec 3.5 "Default methods", decisions D-196), even when
        no type uses it -- except those of an interface made by a generic's
        pre-check (``precheck_only``: each real one is checked, D-199)."""
        while self.iface_defaults_next < len(self.interfaces):
            it = self.interfaces[self.iface_defaults_next]
            self.iface_defaults_next += 1
            if it.precheck_only:
                continue
            for m in self.own_defaults(it):
                self.ensure_default_checked(m)

    def ensure_default_checked(self, m: T.InterfaceMember) -> None:
        """The definition check of the default ``m`` at its interface, once,
        before its first instance (decisions D-196, D-199)."""
        d = m.default_decl
        di = m.default_iface
        if not isinstance(d, ast.FnDecl) or di is None or di.precheck_only:
            return
        key = (id(d), di.uid)
        if key in self.defaults_checked:
            return
        self.defaults_checked.add(key)
        dm = di.member(m.name)
        if dm is None or dm.has_error or dm.default_decl is not d:
            return
        if self.prechecking > 0:
            saved = self.begin_real()
            self.check_default_method(di, dm, [], True)
            self.end_real(saved)
            return
        self.check_default_method(di, dm, [], True)

    def own_defaults(self, it: T.InterfaceType) -> list[T.InterfaceMember]:
        """The default methods ``it`` declares itself, in declaration order."""
        out: list[T.InterfaceMember] = []
        node = it.node
        assert isinstance(node, ast.InterfaceType)
        for d in node.decls:
            if isinstance(d, ast.FnDecl) and d.body is not None:
                m = it.member(d.name)
                if m is None or m.has_error or m.default_decl is not d:
                    continue
                out.append(m)
        return out

    def default_template(self, m: T.InterfaceMember) -> R.FnSymbol:
        """The function ``I.m`` that a default method's instances
        instantiate (one per default declaration): named after its
        interface, in the interface's module."""
        d = m.default_decl
        assert isinstance(d, ast.FnDecl)
        di = m.default_iface
        assert di is not None
        found = self.default_templates.get((id(d), di.uid))
        if found is not None:
            return found
        tmpl = R.FnSymbol(m.name, d.name_span, d, None, di.name + "." + m.name)
        assert isinstance(di.module, R.ModuleScope)
        tmpl.module = di.module
        tmpl.is_pub = di.exported
        tmpl.pub_package = di.package_exported
        self.default_templates[(id(d), di.uid)] = tmpl
        return tmpl

    def check_default_method(self, it: T.InterfaceType, m: T.InterfaceMember, env_linear: list[str],
                             full: bool) -> None:
        """The definition check of the default method ``m`` of ``it``
        (decisions D-196, D-197): ``Self`` an opaque parameter constrained by
        ``it``, linear unless the body begins with ``comptime
        assert_free(Self)``.  ``env_linear``: the linear type parameters of
        a `pub` interface constructor's pre-check that its environment binds
        (named in a C003); ``full``: nothing in it is duck-typed, so every
        error it finds is real (D-199)."""
        d = m.default_decl
        assert isinstance(d, ast.FnDecl)
        tmpl = self.default_template(m)
        exempt: set[str] = set()
        if not self.assert_free_shadowed(tmpl):
            exempt = leading_assert_free(d)
        sp = T.ParamType("Self", "Self" not in exempt, it)
        self.note_free_items(sp, "Self", exempt)
        env = R.LocalScope(it.env if isinstance(it.env, R.LocalScope) else None)
        cv = R.ConstValue("type", T.TYPE, type_value=sp)
        cv.is_param = True
        define_self(env, cv, it)
        inst = R.FnSymbol(m.name, d.name_span, d, None, tmpl.qual_name)
        inst.module = tmpl.module
        inst.template = tmpl
        inst.env = env
        inst.comptime_binds = [("Self", cv)]
        inst.precheck = True
        inst.link_symbol = R.link_name(tmpl) + "(precheck)"
        linear: list[str] = []
        for name in env_linear:
            if name not in exempt:
                linear.append(name)  # named first: the C003 help suggests `assert_free` of the first
        if sp.linear:
            linear.append("Self")
        self.run_definition_check(inst, linear, None, full)

    def note_free_items(self, p: T.ParamType, name: str, exempt: set[str]) -> None:
        """A leading ``comptime assert_free(W.Item)`` frees the opaque
        ``W.Item`` of the definition check's parameter ``p`` named ``name``
        (decisions D-199)."""
        for e in exempt:
            if e.startswith(name + "."):
                self.free_items.add((p.uid, e[len(name) + 1:]))

    def default_instance(self, m: T.InterfaceMember, t: T.Type, span: Span) -> R.FnSymbol | None:
        """The default method ``m`` instantiated for ``t``: one function per
        (default, type), memoized and shared by every path that calls it,
        named after its interface (``Writer.write_all(File)``; decisions
        D-197); its body is checked like a generic instance's, with ``Self``
        bound to ``t`` and constrained by the default's interface."""
        d = m.default_decl
        di = m.default_iface
        assert isinstance(d, ast.FnDecl) and di is not None
        key = "default:" + str(id(d)) + ":" + str(di.uid) + ":" + CT.type_key(t, self.type_keys)
        found = self.default_instances.get(key)
        if found is not None:
            if found.hfn is None and not self.ensure_declared(found, span):
                return None
            if found.body_deferred and self.prechecking == 0:
                self.check_deferred_instance(found, span)
            return found
        if len(self.instantiating) >= MAX_INSTANCE_DEPTH:
            self.depth_error(di.name + "." + m.name + "(Self = " + str(t) + ")", span)
            return None
        tmpl = self.default_template(m)
        self.ensure_default_checked(m)
        if tmpl.defn_failed:
            return None  # its definition check reported the error (no cascade, D-196)
        display = tmpl.qual_name + "(Self = " + str(t) + ")"
        short = tmpl.qual_name + "(" + str(t) + ")"
        inst = R.FnSymbol(m.name, d.name_span, d, None, display)
        inst.module = tmpl.module
        inst.is_pub = tmpl.is_pub
        inst.pub_package = tmpl.pub_package
        inst.template = tmpl
        env = R.LocalScope(di.env if isinstance(di.env, R.LocalScope) else None)
        cv = R.ConstValue("type", T.TYPE, type_value=t)
        cv.is_param = True
        cv.constraint = di
        define_self(env, cv, di)
        inst.env = env
        inst.comptime_binds = [("Self", cv)]
        inst.first_call = span
        inst.instance_text = display
        inst.short_text = short
        canon = CT.canonical_text(CT.VType(t), T.TYPE, self.type_keys)
        inst.link_suffix = CT.link_suffix(canon)
        base = R.link_name(tmpl) + "(" + CT.link_suffix(CT.link_arg_text(CT.VType(t), T.TYPE)) + ")"
        inst.link_symbol = base + self.spelling_suffix(self.link_owners, base, key)
        inst.precheck = self.precheck_only_fn(inst)
        self.default_instances[key] = inst
        self.instance_order.append(inst)
        first = len(self.diags.items)
        self.instantiating.append((display, span))
        self.declare_fn(inst)
        sig = self.member_sig(m, t, True)
        if sig is not None:
            inst.self_kind = sig.self_kind
        if inst.hfn is not None and self.prechecking > 0 and not inst.precheck:
            inst.body_deferred = True
        elif inst.hfn is not None:
            inst.hfn.instance_notes = self.instance_chain_notes()
            self.check_fn_body(inst, None, None)
        self.instantiating.pop()
        if not inst.precheck:
            self.note_instance(inst, first)
        return inst

    def member_stub(self, m: T.InterfaceMember, self_ty: T.Type, sig: "MemberSig") -> hir.HFunction:
        """The interface member ``m`` as a callee in a definition check
        (``Self`` an opaque constrained parameter): a body-less function of
        its signature, which only the CIR checkers ever see (definition
        checks are never compiled; decisions D-196)."""
        key = (id(m.decl), m.iface.uid, self_ty)
        found = self.member_stubs.get(key)
        if found is not None:
            return found
        d = m.decl
        assert isinstance(d, ast.FnDecl)
        hfn = hir.HFunction(name=m.iface.name + "." + m.name, symbol="<member " + m.iface.name + "." + m.name + ">",
                            params=[], ret=sig.ret, body=None, span=d.span, is_unsafe=d.is_unsafe,
                            name_span=d.name_span, precheck=True)
        if sig.self_kind != "":
            rt: T.Type = self_ty
            if sig.self_kind == "ref":
                rt = T.RefType(self_ty, False)
            elif sig.self_kind == "mut":
                rt = T.RefType(self_ty, True)
            hfn.params.append(hir.HLocal(name="self", ty=rt, mutable=False, span=d.name_span, is_param=True, id=0))
        i = 0
        while i < len(sig.params):
            hfn.params.append(hir.HLocal(name=sig.names[i], ty=sig.params[i], mutable=False, span=d.name_span,
                                         is_param=True, id=len(hfn.params)))
            i += 1
        hfn.locals = list(hfn.params)
        self.member_stubs[key] = hfn
        return hfn

    # -- `dyn I` views (phase 4h, spec 3.5 "`dyn I`", decisions D-200..D-203) --

    def dyn_iface(self, iface_e: ast.Expr, linear: bool, span: Span, owner: T.Type | None,
                  scope: R.LocalScope | None) -> T.InterfaceType | None:
        """The interface of ``dyn I`` / ``dyn I(e)``: N005 for anything else
        (4g's not-an-interface code), T015 for ``linear dyn`` (Phase 5);
        None after an error (an interface whose definition failed, reported
        there, makes no view: no cascade).  An interface still being built
        is fine: its member signatures may name its own view (D-205)."""
        t = self.eval_type_inner(iface_e, owner, scope)
        if is_err(t):
            return None
        if not isinstance(t, T.InterfaceType):
            hint = ("`dyn I` is a view through the interface `I`'s function table: name an interface, e.g. "
                    "`dyn Writer`; a generic one in parentheses, `dyn (Iter(u8))` (spec 3.5, decisions D-200)")
            self.report_not_interface(t, iface_e.span, "dyn", hint)
            return None
        if linear:
            self.error("T015", "`linear dyn` is not supported yet", span, label="arrives with Phase 5",
                       help="`linear dyn I(b)` owns a `Box(T)` and is consumed by one of `I`'s `self: Self` methods "
                            "(spec 3.5); it arrives with `Box(T)` in Phase 5 -- use `dyn I(&mut x)`, a view, meanwhile "
                            "(decisions D-200)")
            return None
        if t.has_error:
            return None
        return t

    def view_layout(self, it: T.InterfaceType) -> ViewInfo:
        """The slots of ``it``'s function tables (decisions D-202), once per
        interface: one method slot per member callable through a view (a
        ``&Self`` or ``&mut Self`` receiver, no ``Self`` elsewhere), in
        member-table order; one constant slot per constant readable through
        one (no comptime-only or ``Self``-dependent type); one pointer per
        directly embedded interface.  ``self: Self`` methods get no slot
        (Phase 5's ``linear dyn`` adds them)."""
        found = self.view_infos.get(it.uid)
        if found is not None:
            return found
        lay = T.ViewLayout()
        info = ViewInfo(lay)
        self.view_infos[it.uid] = info
        sp = it.self_param
        for m in it.members:
            sig: MemberSig | None = None
            if sp is not None:
                sig = self.member_sig(m, sp, True)
            reason = ""
            if sig is None:
                reason = "error"
                if sp is not None and self.sig_known_per_type(m, sp):
                    reason = "self"  # `[Self.N]u8`: known per type only (D-199)
            elif m.kind == "fn":
                if sig.self_kind == "value":
                    reason = "consuming"
                elif sig.self_kind == "":
                    reason = "error"  # no receiver: C005 at the interface
                else:
                    for pt in sig.params:
                        if T.contains_param(pt):
                            reason = "self"
                    if T.contains_param(sig.ret):
                        reason = "self"
            else:
                if contains_comptime_only(sig.ty):
                    reason = "comptime"
                elif T.contains_param(sig.ty):
                    reason = "self"
            vm = ViewMember(m, sig, reason)
            info.by_name[m.name] = vm
            if reason != "" or sig is None:
                continue
            if m.kind == "fn":
                vm.slot = len(info.methods)
                info.methods.append(vm)
                lay.methods.append(m.name)
            else:
                vm.slot = len(info.consts)
                vm.static = not view_scalar(sig.ty)
                info.consts.append(vm)
                slot_ty = sig.ty
                if vm.static:
                    slot_ty = T.RefType(sig.ty, False)
                lay.consts.append((m.name, slot_ty))
        lay.embeds = len(it.embeds)
        if not it.built:
            # Asked while the table is still being built (a signature or
            # default naming the interface's own view): not kept.
            del self.view_infos[it.uid]
            return info
        it.view_layout = lay
        return info

    def embed_path(self, src: T.InterfaceType, dst: T.InterfaceType) -> list[int] | None:
        """The indices into each table's embedded tables that lead from a
        table of ``src`` to the one of ``dst`` (spec 3.5 "Upcasts"): empty
        when they are one interface, the first path in listing order
        (depth-first) when ``src`` embeds ``dst`` at any depth, else None.
        An interface reached again through a diamond, already known not to
        lead to ``dst``, is not searched again (linear in the embeddings;
        decisions D-205)."""
        failed: set[int] = set()
        return self.embed_path_from(src, dst, failed)

    def embed_path_from(self, src: T.InterfaceType, dst: T.InterfaceType, failed: set[int]) -> list[int] | None:
        if src is dst:
            return []
        if src.uid in failed:
            return None
        i = 0
        while i < len(src.embeds):
            sub = self.embed_path_from(src.embeds[i], dst, failed)
            if sub is not None:
                out = [i]
                for k in sub:
                    out.append(k)
                return out
            i += 1
        failed.add(src.uid)
        return None

    def vtable_for(self, t: T.Type, it: T.InterfaceType, span: Span) -> hir.HVTable | None:
        """The function table of ``t`` for ``it`` (decisions D-202), made
        once per (interface, type) after monomorphization -- with the tables
        of ``t`` for every interface ``it`` embeds -- and listed in
        ``HProgram.vtables``.  A slot holds ``t``'s own method, which wins,
        else the default instantiated for ``t`` (4g's instance, shared with
        the static calls); a constant slot ``t``'s constant (coerced to the
        member's type) or the default.  None in a pre-check or definition
        check (never compiled) or after an error (reported)."""
        if self.prechecking > 0 or T.contains_param(t) or not it.built or it.has_error:
            return None
        key = (it.uid, CT.type_key(t, self.type_keys))
        found = self.vtables.get(key)
        if found is not None:
            return found
        if key in self.vtable_failed:
            return None
        info = self.view_layout(it)
        name = "vtable." + CT.type_link_text(t) + "." + CT.link_spelling(str(it))
        tbl = hir.HVTable(t, it, name)
        self.vtables[key] = tbl
        ok = True
        for vm in info.methods:
            hfn = self.table_method(t, vm.member, span)
            if hfn is None:
                ok = False
                continue
            tbl.methods.append(hfn)
            tbl.method_names.append(vm.member.name)
        for vm in info.consts:
            h = self.table_const(t, vm, span)
            if h is None:
                ok = False
                continue
            tbl.consts.append(h)
            tbl.const_names.append(vm.member.name)
        for emb in it.embeds:
            sub = self.vtable_for(t, emb, span)
            if sub is None:
                ok = False
                continue
            tbl.embeds.append(sub)
        if not ok:
            # Its error was reported (a default's definition check, D-196);
            # a view made while it was filled keeps the incomplete table,
            # which lowering leaves out (the program is not compiled).
            assert self.diags.error_count() > 0, "a function table failed silently"
            del self.vtables[key]
            self.vtable_failed.add(key)
            return None
        tbl.complete = True
        self.vtable_list.append(tbl)
        it.view_types.append(t)  # what a `dyn I` may point to (D-203)
        return tbl

    def table_method(self, t: T.Type, m: T.InterfaceMember, span: Span) -> hir.HFunction | None:
        """The function a table of ``t`` holds for the method ``m``: ``t``'s
        own method (satisfaction checked that it is there and visible), else
        the default instantiated for ``t``."""
        if isinstance(t, (T.StructType, T.EnumType)):
            own = t.assoc.get(m.name)
            if isinstance(own, R.FnSymbol):
                if not self.ensure_declared(own, span) or own.is_template:
                    return None
                self.use_fn(own, span)  # a member of a constructed type is checked once used (D-146)
                return own.hfn
        if not m.has_default():
            return None
        inst = self.default_instance(m, t, span)
        if inst is None:
            return None
        return inst.hfn

    def table_const(self, t: T.Type, vm: ViewMember, span: Span) -> hir.HExpr | None:
        """The value a table of ``t`` holds for the constant ``vm``: ``t``'s
        own constant coerced to the member's type, else the default; a
        slice or aggregate as ``HDeref(HStatic)`` (the slot points to it)."""
        m = vm.member
        assert vm.sig is not None
        ty = vm.sig.ty
        cv: R.ConstValue | None = None
        if isinstance(t, (T.StructType, T.EnumType)):
            own = t.assoc.get(m.name)
            if isinstance(own, R.ConstSymbol):
                cv = self.eval_const(own, span)
        if cv is None and isinstance(m.default_value, R.ConstValue):
            cv = m.default_value
        if cv is None or cv.kind == "error":
            return None
        if cv.kind == "int":
            if isinstance(ty, T.RangeType):
                return hir.HCoerce(ty, span, hir.HIntLit(ty.base, span, cv.int_value), "range")
            if isinstance(ty, T.IntType):
                return hir.HIntLit(ty, span, cv.int_value)
            return None
        if cv.kind == "float":
            if isinstance(ty, T.FloatType):
                return hir.HFloatLit(ty, span, round_float(cv.float_value, ty))
            return None
        if cv.kind == "bool":
            return hir.HBoolLit(T.BOOL, span, cv.bool_value)
        if cv.kind != "value":
            return None
        if CT.fn_in_static(cv.value):
            self.report_once("T015", f"the constant `{m.iface}.{m.name}` of `{t}` points to data that holds a function "
                             "value, which a function table cannot hold yet", span, label="function values in static data",
                             help="read the constant on the type instead of through the view (decisions D-140, D-202)")
            return None
        if vm.static:
            obj = CT.static_object(ty, cv.value)
            return hir.HDeref(ty, span, hir.HStatic(T.RefType(ty, False), span, obj))
        return CT.to_hir(cv.value, ty, span, True)

    def probe_constraints(self, sym: R.FnSymbol) -> None:
        """Find the comptime parameters of the template ``sym`` constrained
        by an interface known at its declaration (``comptime W: Writer``,
        ``comptime S: Sink(u8)``; decisions D-195), once: then ``sym`` is
        ``constrained`` and its body gets a definition check.  A constraint
        naming an earlier comptime parameter (``Sink(T)``) is known per call
        only; ``late_constraint`` asks the definition check to find out
        (D-199)."""
        if sym.constraints_probed or not sym.is_template or sym.template is not None:
            return
        sym.constraints_probed = True
        d = sym.decl
        if not isinstance(d, ast.FnDecl) or d.is_extern:
            return
        earlier: list[str] = []
        k = 0
        pi = -1
        for p in d.params:
            pi += 1
            if not p.is_comptime:
                continue
            cp: R.ComptimeParam | None = None
            if k < len(sym.comptime_params):
                cp = sym.comptime_params[k]
            k += 1
            if cp is not None and cp.kind == "value":
                u = unparen(p.ty)
                if isinstance(u, (ast.Call, ast.Field, ast.Name)) and mentions_name(u, earlier):
                    sym.late_constraint = True
                prev = self.enter(sym.module)
                cons = self.declared_constraint(p.ty, sym.owner, sym.env, earlier, (id(sym), pi))
                self.leave(prev)
                if cons is not None:
                    cp.kind = "type"
                    cp.ty = T.TYPE
                    cp.constraint = cons
                    sym.constrained = True
            earlier.append(p.name)

    def ensure_definition_checked(self, sym: R.FnSymbol) -> None:
        """The definition check of a constrained generic (spec 6.2), once,
        before any instance: also on demand, when a constant needs an
        instance before step 4 (decisions D-196)."""
        self.probe_constraints(sym)
        if not (sym.constrained or sym.late_constraint) or sym.defn_state != 0 or sym.template is not None:
            return
        sym.defn_state = 1
        self.definition_check_fn(sym)
        sym.defn_state = 2

    def definition_check_fn(self, sym: R.FnSymbol) -> None:
        """Check the body of the constrained generic ``sym`` once at its
        definition (spec 3.5 "Constraints", 6.2; decisions D-196, D-199):
        each constrained ``T`` is an opaque ``ParamType`` whose only members
        are its interface's (C006 for anything else), linear unless the body
        begins with ``comptime assert_free(T)`` (C003); unconstrained type
        parameters are opaque as in the pre-check.  When every comptime
        parameter is a constrained type (nothing is duck-typed), the check
        is full: every error it finds is real."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if d.body is None or d.is_extern or returns_type(d):
            return
        if self.prechecking > 0:
            saved = self.begin_real()
            self.definition_check_fn(sym)
            self.end_real(saved)
            return
        exempt = self.exempt_params(sym)
        binds, linear = self.precheck_binds(sym, exempt)
        any_constrained = False
        full = True
        for name, cv in binds:
            if cv.kind == "type" and T.constraint_of(cv.type_value) is not None:
                any_constrained = True
                assert isinstance(cv.type_value, T.ParamType)
                self.note_free_items(cv.type_value, R.hkey_name(name), exempt)
            else:
                full = False
        if not any_constrained:
            return  # `comptime S: Sink(T)` evaluated to no interface: an ordinary generic
        sym.constrained = True
        inst = R.FnSymbol(sym.name, sym.name_span, d, sym.owner, sym.qual_name)
        inst.module = sym.module
        inst.is_pub = sym.is_pub
        inst.pub_package = sym.pub_package
        inst.template = sym
        inst.env = sym.env
        inst.comptime_binds = binds
        inst.precheck = True
        inst.link_symbol = R.link_name(sym) + "(precheck)"
        if self.scope_holds_param(sym.env):
            full = False  # a member of a type made by a pre-check: duck-typed parts
        self.run_definition_check(inst, linear, sym, full)

    def run_definition_check(self, inst: R.FnSymbol, linear: list[str], generic: R.FnSymbol | None,
                             full: bool) -> None:
        """``precheck_body`` for a definition check (decisions D-196,
        D-199): its C006 (and C005 at an inner constrained call) are real
        errors, and in a ``full`` check every other error too; then the
        generic gets no instances, so nothing cascades.  Its linearity errors
        are C003, checked again on its CIR (unless it could not be typed)."""
        errors_before = self.diags.error_count()
        first = len(self.diags.items)
        names = list(linear)
        if len(names) == 0:
            for name, cv in inst.comptime_binds:
                if cv.kind == "type":
                    names.append(R.hkey_name(name))
        n_prechecks = len(self.prechecks)
        self.binding_owner.append(binding_key(inst))
        self.precheck_body(inst, names, full)
        self.binding_owner.pop()
        own = False
        k = first
        while k < len(self.diags.items):
            dk = self.diags.items[k]
            if dk.severity == "error" and dk.code != "C003":
                own = True
            k += 1
        if own:
            # After another error the body was not typed in full, so its
            # pre-check's C003s may be consequences: dropped (no cascade).
            k = first
            while k < len(self.diags.items):
                if self.diags.items[k].code == "C003":
                    del self.diags.items[k]
                    continue
                k += 1
        if self.diags.error_count() > errors_before:
            if generic is not None:
                generic.defn_failed = True
            else:
                tmpl = inst.template
                if tmpl is not None:
                    tmpl.defn_failed = True
            del self.prechecks[n_prechecks:]  # its HIR may hold errors: not checked on CIR
            return
        hfn = inst.hfn
        if hfn is not None and hfn.defn_partial:
            # A `comptime for` over what the check cannot know was left to
            # the instances (D-196): its CIR is not checked here.
            del self.prechecks[n_prechecks:]

    # -- type reflection (phase 4c, spec 3.2, decisions D-154) ---------------

    def builtins(self) -> RF.Builtins:
        """The soft built-in reflection types of this program, made on first
        use; ``TypeKind`` joins the program's enums (its values reach
        run-time code)."""
        if self.reflect_b is None:
            self.reflect_b = RF.Builtins()
            self.enums.append(self.reflect_b.type_kind)
        return self.reflect_b

    def soft_builtin_type(self, name: str, span: Span | None = None) -> T.Type | None:
        """``TypeKind`` / ``Field`` / ``Variant`` / ``Decl`` (phase 4c) and
        the types of macros, ``Tokens``, ``Token``, ``TokenTree``, ``AstKind``,
        ... (phase 4e, D-170): callers have found no declaration of ``name``
        (a user declaration wins, like ``Range``).  ``span``: the use, noted
        when an on-demand import also supplies a macro type's name."""
        if name in RF.BUILTIN_TYPE_NAMES:
            return self.builtins().by_name(name)
        if name in MC.META_TYPE_NAMES:
            if span is not None:
                self.soft_shadow_use(name, span)
            return self.meta().by_name(name)  # None for `Ast`, a type constructor
        return None

    def soft_shadow_use(self, name: str, span: Span) -> None:
        """Record a use of the built-in ``name`` in a module one of whose
        on-demand imports has an item ``name`` (which it does not supply,
        D-109): an error at the use gets a note (decisions D-179)."""
        ms = self.scope
        if not isinstance(ms, R.ModuleScope):
            return
        for star in ms.star_imports:
            if star.kind == "module" and star.target is not None:
                s = star.target.lookup(name)
                if s is not None and R.visible_from(s, ms):
                    self.soft_shadows.append((span, name, star.text()))
                    return

    def note_soft_shadows(self) -> None:
        for sp, name, imp in self.soft_shadows:
            path = imp
            if path.endswith(".*"):
                path = path[0:len(path) - 2]
            note = (f"`{name}` here is the built-in type of macros (spec 6.4): `import {imp}` has an item "
                    f"`{name}` too, but an on-demand import never supplies a built-in name (decisions D-109, "
                    f"D-170); import it by name, `import {path}.{name}`, to use it")
            for d in self.diags.items:
                if (d.severity == "error" and d.span is not None and d.span.file is sp.file
                        and d.span.start == sp.start and note not in d.notes):
                    d.notes.append(note)

    def meta(self) -> MC.MetaBuiltins:
        """The built-in types of macros of this program (phase 4e, D-171),
        made on first use; the free enums (`AstKind`, `TokenKind`,
        `Delimiter`, `NodeKind`) join the program's enums like `TypeKind`."""
        if self.meta_b is None:
            self.meta_b = MC.MetaBuiltins()
            for et in self.meta_b.free_enums():
                self.enums.append(et)
        return self.meta_b

    def is_ast_ctor(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> bool:
        """``Ast(...)`` naming the built-in type constructor ``Ast(K)`` (spec
        6.4): no declaration named ``Ast`` in scope (D-170)."""
        callee = unparen(e.callee)
        return (isinstance(callee, ast.Name) and callee.ident == "Ast"
                and not self.user_name_exists("Ast", owner, scope))

    def eval_ast_type(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> T.Type:
        """``Ast(K)`` (spec 6.4; decisions D-170): ``K`` a comptime-known
        ``AstKind`` (T001 otherwise), one memoized ``types.AstType`` per
        kind."""
        if len(e.args) != 1:
            self.error("T002", f"`Ast` takes 1 argument (an `AstKind`) but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected `Ast(K)`",
                       help="write `Ast(.Expr)`; the kinds are " + ", ".join("`." + k + "`" for k in T.AST_KIND_NAMES)
                            + " (decisions D-170)")
            return ERR
        res = self.comptime_eval(e.args[0], self.meta().ast_kind, owner, scope, e.args[0].span,
                                 "evaluating this `AstKind`", see_topics=scope is not None)
        if not res.ok or not isinstance(res.value, CT.VEnum):
            return ERR
        k = res.value.variant
        if k < 0 or k >= len(T.AST_KIND_NAMES):
            return ERR
        return T.ast_type(T.AST_KIND_NAMES[k])

    def callee_fn(self, callee_e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None) -> R.FnSymbol | None:
        """The function a call's callee names directly -- ``f``, ``util.f``,
        ``Outer.f`` -- else None (a probe: reports nothing)."""
        callee = unparen(callee_e)
        sym: object = None
        if isinstance(callee, ast.Name):
            if scope_entry(scope, callee.ident, callee.hygiene) is not None:
                return None
            sym = self.lookup_name(callee.ident, None, callee.hygiene)
        elif isinstance(callee, ast.Field):
            isym = self.import_of(callee.base, scope)
            if isym is not None:
                if isym.target is not None:
                    sym = isym.target.lookup(callee.name)
            else:
                base = self.type_path(callee.base, owner, scope)
                if base is not None and is_nominal(base):
                    assert isinstance(base, (T.StructType, T.EnumType))
                    sym = base.assoc.get(callee.name)
        if not isinstance(sym, R.FnSymbol) or sym.decl is None or not isinstance(sym.decl, ast.FnDecl):
            return None
        return sym

    def code_callee(self, e: ast.Call, owner: T.Type | None, scope: R.LocalScope | None) -> R.FnSymbol | None:
        """The function ``e`` calls when it returns ``Tokens`` or an
        ``Ast(K)`` -- a macro, whose result is code (spec 6.4) -- else None:
        ``f(..)``, ``util.f(..)``, ``Outer.f(..)``."""
        sym = self.callee_fn(e.callee, owner, scope)
        if sym is None:
            return None
        if sym.intrinsic != "":
            want = INTRINSIC_SIGS.get(sym.intrinsic)
            if want is not None and (want[1] == "Tokens" or want[1].startswith("Ast(")):
                return sym
            return None
        assert isinstance(sym.decl, ast.FnDecl)
        if returns_code(sym.decl.ret):
            return sym
        return None

    def takes_raw_code(self, callee_e: ast.Expr, index: int, owner: T.Type | None,
                       scope: R.LocalScope | None) -> bool:
        """The function ``callee_e`` names takes its argument ``index`` as a
        ``comptime Tokens`` / ``comptime Ast(K)`` parameter (a raw group
        there is code, not a block; decisions D-181)."""
        sym = self.callee_fn(callee_e, owner, scope)
        if sym is None:
            return False
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if index < 0 or index >= len(d.params):
            return False
        prm = d.params[index]
        return prm.is_comptime and is_raw_param_type(prm.ty)

    def struct_macro_call(self, e: ast.StructLit, owner: T.Type | None,
                          scope: R.LocalScope | None) -> ast.Call | None:
        """``m { ... }`` / ``f(x) { ... }`` lexed as a raw group and parsed as
        a struct literal (``StructLit.raw``): the macro call it is when its
        type expression names a function whose remaining parameter is
        ``comptime Tokens`` / ``comptime Ast(K)`` (decisions D-181), else
        None (an ordinary struct literal)."""
        raw = e.raw
        if raw is None:
            return None
        ty = unparen(e.ty)
        if isinstance(ty, ast.Call):
            if not self.takes_raw_code(ty.callee, len(ty.args), owner, scope):
                return None
            args: list[ast.Expr] = []
            for a in ty.args:
                args.append(a)
            args.append(raw)
            return ast.Call(span=e.span, callee=ty.callee, args=args, trailing_group=True, expansion=e.expansion)
        if not isinstance(ty, ast.Name) and not isinstance(ty, ast.Field):
            return None
        if not self.takes_raw_code(ty, 0, owner, scope):
            return None
        return ast.Call(span=e.span, callee=ty, args=[raw], trailing_group=True, paren_less=True,
                        expansion=e.expansion)

    def has_brace_arg(self, e: ast.Call) -> bool:
        if e.trailing_group:
            return True
        for a in e.args:
            if isinstance(a, ast.RawGroup):
                return True
        return False

    # -- macro expansion (phase 4f, spec 6.4 "Getting code out: splicing";
    #    decisions D-182..D-187) ----------------------------------------------

    def expansion(self, hyg: int) -> MC.Expansion | None:
        """The expansion (or gensym context) whose id is ``hyg``."""
        if hyg <= 0 or hyg > len(self.expansions):
            return None
        return self.expansions[hyg - 1]

    def new_expansion(self, kind: str, macro: str, def_span: Span | None, def_module: object, call: Span,
                      parent: MC.Expansion | None, caller_ctx: str, name: str = "") -> MC.Expansion:
        exp = MC.Expansion(len(self.expansions) + 1, kind, macro, def_span, def_module, call, parent, caller_ctx,
                           name)
        self.expansions.append(exp)
        return exp

    def self_owner(self, owner: T.Type | None, hyg: int) -> T.Type | None:
        """The type a `Self` written in hygiene context ``hyg`` names (spec
        6.4 "Hygiene"; decisions D-185): for the user's code, and inside a
        type the same expansion wrote, the enclosing type ``owner``; for a
        macro declared in a struct or enum body, that type (its definition's
        context); else ``owner``."""
        if hyg == 0:
            return owner
        if isinstance(owner, (T.StructType, T.EnumType)) and owner.hygiene == hyg:
            return owner
        exp = self.expansion(hyg)
        if exp is not None and isinstance(exp.def_owner, (T.StructType, T.EnumType)):
            return exp.def_owner
        return owner

    def macro_signature(self, sym: R.FnSymbol) -> str:
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        end = d.span.end
        if d.body is not None:
            end = d.body.span.start
        text = source_text(Span(d.span.file, d.span.start, end)).strip()
        lines = text.split("\n")
        out: list[str] = []
        for ln in lines:
            out.append(ln.strip())
        return " ".join(out)

    def expand_call(self, call: ast.Call, sym: R.FnSymbol, pos: str, owner: T.Type | None,
                    scope: R.LocalScope | None) -> ast.Node | None:
        """Expand the macro call ``call`` in the splice position ``pos``
        ("Expr", "Stmts", "Items", "Type"; spec 6.4, decisions D-182): the
        call is one top-level evaluation (its arguments a comptime region of
        ``scope``; nested expansions share their root's quota, D-186), its
        `Tokens` / `Ast(K)` result is stamped with the expansion's fresh
        hygiene context (D-185), parsed for ``pos`` and given real spans
        (D-184).  None after an error (reported): M001 for a result that
        does not fit or parse, M003 beyond 128 nested expansions (D-187),
        C002 for the quota; nothing at all once the root expansion stopped."""
        parent = self.expansion(call.expansion)
        call_span = MC.strip_link(call.span)
        if parent is not None and parent.root.stopped:
            return None
        depth = 1
        if parent is not None:
            depth = parent.depth + 1
        if depth > MAX_EXPANSION_DEPTH:
            assert parent is not None
            self.report_depth(parent, sym)
            return None
        root_name = callee_root_name(call.callee)
        caller_hyg = 0
        if root_name is not None:
            caller_hyg = root_name.hygiene
        exp = self.new_expansion("macro", sym.qual_name, sym.name_span, sym.module, call_span, parent,
                                 MC.ctx_text(caller_hyg))
        exp.def_owner = sym.owner  # its `Self` (D-185)
        if parent is None:
            exp.quota = MC.QuotaState(CT.DEFAULT_QUOTA)
        quota = exp.root.quota
        assert quota is not None
        bc = BodyChecker(self, None, None, owner)
        bc.scope = R.LocalScope(scope)
        bc.ct_floor = bc.scope
        bc.ct_topic_base = len(bc.topics)
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = bc.operand_value(call, None)
        label = f"expanding this call of the macro `{sym.qual_name}`"
        self.expanding.append(exp)
        self.quota_state = quota
        try:
            res = self.finish_comptime(h, first, errors_before, call_span, label)
        finally:
            self.quota_state = None
            self.expanding.pop()
        if not res.ok:
            if quota.branches > quota.quota:
                exp.root.stopped = True  # C002: the shared quota is gone
            return None
        v = res.value
        toks: MC.MTokens | None = None
        if isinstance(v, MC.MAst):
            if not ast_kind_fits(v.kind, pos):
                self.error("M001", f"the macro `{sym.qual_name}` returns an `Ast(.{v.kind})`, which cannot be "
                           f"spliced {position_text(pos)}", call_span, label=f"{position_kind(pos)} is expected here",
                           secondary=[Label(sym.name_span, f"`{sym.qual_name}` returns `{res.ty}`")],
                           help="an expression takes an `Ast(.Expr)` or `Ast(.Block)`, a statement also an "
                                "`Ast(.Stmt)`, a type an `Ast(.Type)`, module level an `Ast(.Item)`; or return "
                                "`Tokens` (decisions D-182)")
                return None
            toks = v.to_tokens()
        elif isinstance(v, MC.MTokens):
            toks = v
        if toks is None:
            # `Tokens` / `Ast` named a declaration of the program: no code.
            self.error("M001", f"the result of `{sym.qual_name}` is a `{res.ty}` value, not code", call_span,
                       label="expanded here", secondary=[Label(sym.name_span, f"`{sym.qual_name}` returns `{res.ty}`")],
                       help="a macro returns the built-in `Tokens` or an `Ast(K)` (spec 6.4, decisions D-182)")
            return None
        quota.branches += MC.tokens_size(toks) * SPLICE_TOKEN_UNITS + SPLICE_UNITS
        if quota.branches > quota.quota:
            exp.root.stopped = True
            self.error("C002", f"macro expansion exceeded its eval quota of {quota.quota} backward branches and "
                       "calls", exp.root.call, label="expanding this call ran out of quota",
                       notes=[f"all nested expansions of a macro call share one quota; this one has expanded "
                              f"{depth} level{'' if depth == 1 else 's'} deep"],
                       help="raise it with `@set_eval_quota(n)` in the macro, or make the macro generate less "
                            "code (spec 6.4, decisions D-186)")
            return None
        stamped = MC.stamp(toks, MC.ctx_text(exp.id))
        parsed = MC.parse_code(stamped, pos, call_span)
        if isinstance(parsed, MC.ParseFailure):
            self.error("M001", f"the code the macro `{sym.qual_name}` returned does not parse as "
                       f"{position_kind(pos)}: {parsed.message}", call_span, label=f"expanded {position_text(pos)}",
                       secondary=[Label(MC.strip_link(parsed.span), "here")],
                       help="the result of a macro is parsed for the position of its call: an expression, "
                            "statements, items or a type (spec 6.4, decisions D-182)")
            return None
        node, frag = parsed
        MC.Remapper(frag, exp, self.expansions).node(node)
        if call.callee.span.expansion is None:
            # For tools: a call whose callee the user wrote (D-189).
            self.expansion_uses.append((call_span, call.callee.span, self.macro_signature(sym),
                                        MC.text_prefix(stamped, 400)))
        return node

    def ident_ctx(self) -> str:
        """``std.meta.ident``'s context (the interpreter's host interface):
        that of the call being expanded -- deliberate capture (D-185)."""
        if len(self.expanding) == 0:
            return ""
        return self.expanding[len(self.expanding) - 1].caller_ctx

    def gensym_ctx(self, name: str, span: Span) -> str:
        """``std.meta.gensym``'s context: a fresh one, numbered in expansion
        order, whose free names resolve where the expanding macro is defined
        (D-185)."""
        parent: MC.Expansion | None = None
        mod: object = self.scope
        macro = "gensym"
        call = span
        if len(self.expanding) > 0:
            parent = self.expanding[len(self.expanding) - 1]
            mod = parent.def_module
            macro = parent.macro
            call = parent.call
        g = self.new_expansion("gensym", macro, span, mod, call, parent, "", name)
        if parent is not None:
            g.def_owner = parent.def_owner
        return MC.ctx_text(g.id)

    def macro_origin(self, exp: object) -> hir.MacroOrigin | None:
        """The audit attribution of code an expansion made (D-188)."""
        if not isinstance(exp, MC.Expansion):
            return None
        sp = exp.def_span
        if sp is None:
            sp = exp.call
        return hir.MacroOrigin(exp.macro, sp, exp.call)

    def report_depth(self, parent: MC.Expansion, sym: R.FnSymbol) -> None:
        """M003 (decisions D-187): the 129th nested expansion, once, at the
        outermost caller-written call, naming the chain."""
        root = parent.root
        root.stopped = True
        names: list[str] = []
        e: MC.Expansion | None = parent
        while e is not None:
            names.append(e.macro)
            e = e.parent
        names.reverse()
        names.append(sym.qual_name)
        shown: list[str] = []
        if len(names) <= 8:
            for n in names:
                shown.append("`" + n + "`")
        else:
            k = 0
            while k < 4:
                shown.append("`" + names[k] + "`")
                k += 1
            shown.append(f"... ({len(names) - 8} more)")
            k = len(names) - 4
            while k < len(names):
                shown.append("`" + names[k] + "`")
                k += 1
        self.error("M003", f"macro expansion exceeds the depth limit of {MAX_EXPANSION_DEPTH} nested expansions",
                   root.call, label="expanding this call nests too deep",
                   notes=["the expansions: " + " -> ".join(shown)],
                   help="a macro whose expansion calls a macro (itself, or one that calls it back) must stop "
                        "recursing; nothing more is expanded here (spec 6.4, decisions D-187)")

    def expand_type(self, e: ast.Call, sym: R.FnSymbol, owner: T.Type | None,
                    scope: R.LocalScope | None) -> T.Type:
        """A macro call in a type position (decisions D-182): expanded once
        per call and scope, its `Type` evaluated."""
        cached = self.type_expansions.get(e)
        node: ast.Node | None = None
        found = False
        if cached is not None:
            for sc, n in cached:
                if sc is scope:
                    node = n
                    found = True
        if not found:
            node = self.expand_call(e, sym, "Type", owner, scope)
            if cached is None:
                cached = []
                self.type_expansions[e] = cached
            cached.append((scope, node))
        if node is None or not isinstance(node, ast.Expr):
            return ERR
        return self.eval_type(node, owner, scope)

    def expand_module_macros(self, ms: R.ModuleScope, state: dict[int, int]) -> None:
        """Expand the module-level macro calls of the modules ``ms``
        imports (``state``: 1 while in progress, 2 when done, by module
        index; an import cycle takes the modules in the order reached),
        then those of ``ms`` (decisions D-183)."""
        if ms.index in state:
            return
        state[ms.index] = 1
        deps: list[R.ModuleScope] = []
        for isym in ms.imports:
            if isym.target is not None:
                deps.append(isym.target)
        for name in ms.item_imports:
            fm = ms.item_imports[name].from_module
            if fm is not None:
                deps.append(fm)
        for star in ms.star_imports:
            if star.target is not None:
                deps.append(star.target)
            for mname in star.modules:
                t = star.modules[mname].target
                if t is not None:
                    deps.append(t)
        for dep in deps:
            self.expand_module_macros(dep, state)
        self.expand_macro_items(ms)
        state[ms.index] = 2

    def expand_macro_items(self, ms: R.ModuleScope) -> None:
        """The module-level macro calls of ``ms``, in source order
        (decisions D-183): each expands to zero or more items, inserted after
        it and defined in the module (N002 on a clash), so a later call sees
        them and an earlier one does not; a generated macro call is expanded
        in its turn."""
        prev = self.enter(ms)
        items = ms.module.items
        i = 0
        self.macro_item_failed = False
        while i < len(items):
            item = items[i]
            if isinstance(item, ast.MacroItem):
                gen = self.expand_item(item, ms)
                item.expanded = gen
                k = 0
                while k < len(gen):
                    items.insert(i + 1 + k, gen[k])
                    self.define_generated(ms, gen[k])
                    k += 1
            i += 1
        self.leave(prev)

    def bind_pending_imports(self) -> None:
        """Single-item imports of items module-level macro calls generate
        (decisions D-183): bound once every module's macro items are
        expanded -- N001 / N007 as for any item import."""
        for ms in self.graph.modules:
            for name in ms.item_imports:
                isym = ms.item_imports[name]
                if not isym.pending:
                    continue
                isym.pending = False
                target = isym.from_module
                if target is None:
                    continue
                decl = isym.decl
                assert isinstance(decl, ast.ImportDecl)
                span = decl.span
                if len(decl.seg_spans) > 0:
                    span = decl.seg_spans[len(decl.seg_spans) - 1]
                found = target.lookup(isym.item)
                if found is None:
                    self.error("N001", f"cannot find `{isym.item}` in module `{target.module_path}` (and there is "
                               f"no module `{R.import_text(decl)}`)", span, label="not found in this module",
                               help="its module-level macro calls do not generate it either (decisions D-183)")
                    continue
                if not R.visible_from(found, ms):
                    R.report_private(found, target, span, self.diags)
                isym.target = found

    def expand_item(self, item: ast.MacroItem, ms: R.ModuleScope) -> list[ast.Item]:
        e = item.expr
        call: ast.Call | None = None
        if isinstance(e, ast.StructLit):
            call = self.struct_macro_call(e, None, None)
        elif isinstance(e, ast.Call):
            call = e
        sym: R.FnSymbol | None = None
        if call is not None:
            sym = self.code_callee(call, None, None)
        if call is not None and sym is None and self.unknown_callee(call):
            return []  # N001 (reported)
        if call is None or sym is None:
            self.error("S008", "only macro calls may appear as expressions at module level", e.span,
                       label="not a call of a macro",
                       help="a module-level call must call a macro: a comptime function returning `Tokens` or "
                            "`Ast(.Item)`, whose code becomes items here (spec 6.4, decisions D-183)")
            return []
        node = self.expand_call(call, sym, "Items", None, None)
        if not isinstance(node, ast.Module):
            self.macro_item_failed = True  # later unknown callees: no cascade
            return []
        for a in node.attrs:
            ms.module.attrs.append(a)
        out: list[ast.Item] = []
        for it in node.items:
            if isinstance(it, ast.ImportDecl):
                self.error("T015", "a macro cannot generate an `import`", it.span, label="generated here",
                           help="imports are resolved before macros run: write the `import` in the module that "
                                "calls the macro (decisions D-183)")
                continue
            out.append(it)
        return out

    # -- brace arguments of code sema never checks (phase 4f, decisions D-190)

    def check_unread_groups(self) -> None:
        """Raw ``{ ... }`` arguments sema never read -- in an untaken
        ``comptime if`` branch, a generic body never instantiated, a
        function never checked -- still have their syntax checked, as
        before macros: the callee is looked up by name only (a name or a
        module / type path; no locals, no types made from a call); a
        function whose parameter there is ``comptime Tokens`` takes the
        tokens as they are, ``comptime Ast(.K)`` checks their parse as
        ``K`` (M001); a callee whose meaning depends on a comptime
        parameter (``T.m({ .. })``) is left alone; anything else reports
        the errors of the ordinary block (or struct-literal) reading."""
        for ms in self.graph.modules:
            prev = self.enter(ms)
            stack: list[tuple[object, tuple[str, ...]]] = []
            k = len(ms.module.items) - 1
            while k >= 0:
                it = ms.module.items[k]
                if not isinstance(it, ast.MacroItem):  # its call is read, or S008 / N001
                    stack.append((it, ()))
                k -= 1
            while len(stack) > 0:
                node, ct = stack.pop()
                if not isinstance(node, ast.Node):
                    continue
                if isinstance(node, ast.FnDecl):
                    names: list[str] = []
                    for nm in ct:
                        names.append(nm)
                    for p in node.params:
                        if p.is_comptime:
                            names.append(p.name)
                    ct = tuple(names)
                if isinstance(node, ast.RawGroup):
                    continue  # reached through its call (below)
                if isinstance(node, ast.Call):
                    j = 0
                    while j < len(node.args):
                        a = node.args[j]
                        if isinstance(a, ast.RawGroup) and not a.read:
                            self.sweep_group(a, node.callee, j, ct, stack)
                        j += 1
                if isinstance(node, ast.StructLit) and node.raw is not None and not node.raw.read:
                    self.sweep_struct_lit(node, ct)
                kids = MC.ast_kids(node)
                i = len(kids) - 1
                while i >= 0:
                    stack.append((kids[i], ct))
                    i -= 1
            self.leave(prev)

    def sweep_callee(self, callee_e: ast.Expr, ct: tuple[str, ...]) -> tuple[str, R.FnSymbol | None]:
        """How ``check_unread_groups`` sees a callee: ("fn", its symbol),
        ("dependent", None) when it depends on a comptime parameter or a
        type made by a call, else ("other", None)."""
        callee = unparen(callee_e)
        root = callee
        while isinstance(root, ast.Field):
            root = unparen(root.base)
        if not isinstance(root, ast.Name):
            if isinstance(callee, ast.Field):
                return ("dependent", None)  # `List(T).m(..)`, `x.y().m(..)`
            return ("other", None)
        if root.ident in ct:
            return ("dependent", None)
        sym: object = None
        if isinstance(callee, ast.Name):
            sym = self.lookup_name(callee.ident, None, callee.hygiene)
        elif isinstance(callee, ast.Field):
            isym = self.import_of(callee.base, None)
            if isym is not None:
                if isym.target is not None:
                    sym = isym.target.lookup(callee.name)
            else:
                base = self.type_path(callee.base, None, None)
                if base is not None and is_nominal(base):
                    assert isinstance(base, (T.StructType, T.EnumType))
                    sym = base.assoc.get(callee.name)
                elif base is None:
                    return ("dependent", None)  # a method call: its receiver's type decides
        if isinstance(sym, R.FnSymbol) and isinstance(sym.decl, ast.FnDecl):
            return ("fn", sym)
        return ("other", None)

    def sweep_param(self, sym: R.FnSymbol, index: int) -> tuple[str, str]:
        """("tokens", ""), ("ast", K) or ("block", "") for parameter
        ``index`` of ``sym`` as written; ("dependent", "") for an
        ``Ast(K)`` whose ``K`` is no literal variant."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if index < 0 or index >= len(d.params):
            return ("block", "")
        prm = d.params[index]
        if not prm.is_comptime or not is_raw_param_type(prm.ty):
            return ("block", "")
        r = unparen(prm.ty)
        if isinstance(r, ast.Name):
            return ("tokens", "")
        assert isinstance(r, ast.Call)
        if len(r.args) == 1:
            k = unparen(r.args[0])
            if isinstance(k, ast.DotName) and k.ident is not None and k.elems is None and k.ident in T.AST_KIND_NAMES:
                return ("ast", k.ident)
        return ("dependent", "")

    def sweep_group(self, g: ast.RawGroup, callee: ast.Expr, index: int, ct: tuple[str, ...],
                    stack: list) -> None:
        g.read = True
        how, sym = self.sweep_callee(callee, ct)
        if how == "dependent":
            return
        reading = ("block", "")
        if how == "fn":
            assert sym is not None
            reading = self.sweep_param(sym, index)
        if reading[0] == "tokens" or reading[0] == "dependent":
            return
        if reading[0] == "ast":
            assert sym is not None
            self.sweep_ast_arg(g, reading[1], sym, index)
            return
        if len(g.struct_errors) > 0:
            PR.report_saved(self.diags, g.struct_errors)
            return
        if len(g.errors) > 0:
            PR.report_saved(self.diags, g.errors)
        if g.block is not None:
            stack.append((g.block, ct))  # its own brace arguments

    def sweep_struct_lit(self, e: ast.StructLit, ct: tuple[str, ...]) -> None:
        raw = e.raw
        assert raw is not None
        raw.read = True
        ty = unparen(e.ty)
        callee: ast.Expr = ty
        index = 0
        if isinstance(ty, ast.Call):
            callee = ty.callee
            index = len(ty.args)
        how, sym = self.sweep_callee(callee, ct)
        if how == "dependent":
            return
        if how == "fn":
            assert sym is not None
            reading = self.sweep_param(sym, index)
            if reading[0] == "tokens" or reading[0] == "dependent":
                return
            if reading[0] == "ast":
                self.sweep_ast_arg(raw, reading[1], sym, index)
                return
        if len(raw.errors) > 0:
            PR.report_saved(self.diags, raw.errors)  # its deferred lexical errors (D-180)

    def sweep_ast_arg(self, g: ast.RawGroup, kind: str, sym: R.FnSymbol, index: int) -> None:
        """M001 for an unread ``Ast(.K)`` argument that does not parse as
        ``K``, as ``BodyChecker.check_raw_group`` reports it."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        what = f"parsed as `{kind}` for parameter `{d.params[index].name}` of `{sym.qual_name}`"
        le = MC.first_lex_error(g.tokens)
        if le is not None:
            assert isinstance(le, LexError)
            self.error("M001", f"invalid `{kind}` argument: {le.message}", le.span, label="not valid code here",
                       secondary=[Label(g.span, what)],
                       help=f"a `comptime Ast(.{kind})` parameter takes its `{{ ... }}` argument as Charmi code "
                            "(spec 6.4, decisions D-181)")
            return
        end: Span | None = None
        if g.close_tok is not None:
            end = g.close_tok.span
        res = MC.parse_tokens(MC.raw_trees(g.tokens, "", g.span), kind, g.span, end)
        if isinstance(res, MC.ParseFailure):
            self.error("M001", f"invalid `{kind}` argument: {res.message}", res.span, label="here",
                       secondary=[Label(g.span, what)],
                       help=f"a `comptime Ast(.{kind})` parameter takes its `{{ ... }}` argument parsed as one "
                            f"`{kind}` (spec 6.4, decisions D-181)")

    def unknown_callee(self, call: ast.Call) -> bool:
        """A module-level call whose callee names nothing: N001 at the name
        (reported here) rather than S008."""
        callee = unparen(call.callee)
        if isinstance(callee, ast.Name):
            if self.lookup_name(callee.ident, None, callee.hygiene) is not None:
                return False
            if self.macro_item_failed:
                return True  # an earlier macro call of this module failed: it may have made it
            self.error("N001", f"cannot find the macro `{callee.ident}` in this scope", callee.span,
                       label="not found")
            return True
        if isinstance(callee, ast.Field):
            isym = self.import_of(callee.base, None)
            if isym is not None and isym.target is not None and isym.target.lookup(callee.name) is None:
                self.error("N001", f"cannot find the macro `{callee.name}` in module `{isym.target.module_path}`",
                           callee.name_span, label="not found")
                return True
        return False

    def define_generated(self, ms: R.ModuleScope, item: ast.Item) -> None:
        """Define a generated item like ``resolve.define_module_names`` does
        (N002 with labels at both definitions on a clash)."""
        syms: list[R.Symbol] = []
        if isinstance(item, ast.FnDecl):
            if item.is_extern:
                abi = item.abi if item.abi is not None else "c"
                syms.append(R.ExternFnSymbol(item.name, item.name_span, item, abi))
            else:
                syms.append(R.FnSymbol(item.name, item.name_span, item, None, ms.qualify(item.name)))
        elif isinstance(item, ast.ConstDecl):
            syms.append(R.ConstSymbol(item.name, item.name_span, item, None, ms.qualify(item.name)))
        elif isinstance(item, ast.ExternBlock):
            for fn in item.fns:
                esym = R.ExternFnSymbol(fn.name, fn.name_span, fn, item.abi)
                if item.is_pub:
                    esym.is_pub = True
                if item.pub_package and not esym.is_pub:
                    esym.pub_package = True
                syms.append(esym)
        hyg = 0
        if isinstance(item, ast.FnDecl) or isinstance(item, ast.ConstDecl):
            hyg = item.hygiene
        g = self.expansion(hyg)
        for sym in syms:
            sym.generated = True
            if g is not None and g.kind == "gensym":
                sym.gensym = hyg
                if isinstance(sym, R.FnSymbol) or isinstance(sym, R.ConstSymbol):
                    sym.link_qual = R.hkey(sym.qual_name, hyg)  # never another link name (D-185)
            ms.define(sym, self.diags)

    def report_splice_later(self, sym: R.FnSymbol, span: Span) -> None:
        """T015 (phase 4f, decisions D-182): code a macro returns is spliced
        only for a direct call -- ``m(..)``, ``module.m(..)``,
        ``Type.m(..)`` -- not one through method-call syntax."""
        self.error("T015", f"the code `{sym.qual_name}` returns is spliced only by a direct call of the macro",
                   span, label="code used as a run-time value",
                   help="call the macro as `m(..)`, `module.m(..)` or `Type.m(..)`, or call it from comptime "
                        "code and inspect the code there: `.to_text()`, `.len()`, `.parse(K)` (decisions D-182)")

    def reflect_view(self, t: T.Type, ms: R.ModuleScope | None) -> str:
        """The visibility class ("all", "package", "public") of the module
        ``ms`` for the fields and associated items of ``t`` (D-086, D-104)."""
        if not isinstance(t, (T.StructType, T.EnumType)) or t.module is None or t.module is ms:
            return "all"
        if isinstance(t.module, R.ModuleScope) and R.same_package(t.module, ms):
            return "package"
        return "public"

    def hides_reflection(self, t: T.Type, name: str) -> bool:
        """An associated item or a variant named ``name`` wins over the
        reflection member of that name (such a type hides it, D-154)."""
        if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
            if name in t.assoc:
                return True
            if isinstance(t, T.EnumType) and t.variant_index(name) is not None:
                return True
        cons = T.constraint_of(t)
        if cons is not None and cons.member(name) is not None:
            return True  # a member of a constrained parameter's interface (phase 4g)
        return False

    def member_type(self, member: str) -> T.Type:
        """The type of a reflection member's value."""
        b = self.builtins()
        if member == "linear" or member == "view" or member == "has":
            return T.BOOL
        if member == "size" or member == "align":
            return T.USIZE
        if member == "name":
            return T.SliceType(T.U8, False)
        if member == "kind_of":
            return b.type_kind
        if member == "fields":
            return T.SliceType(b.field, False)
        if member == "variants":
            return T.SliceType(b.variant, False)
        return T.SliceType(b.decl, False)

    def reflect(self, member: str, t: T.Type, arg: bytes | None, span: Span, name_span: Span, quiet: bool,
                precheck: bool, ms: R.ModuleScope | None = None) -> Reflected:
        """The reflection member ``member`` of the type ``t`` (spec 3.2,
        decisions D-154), seen from the module ``ms`` (default: the current
        one); ``arg`` is the name of ``has(name)``.  Reports N004 for a
        member that does not apply and T018 for a layout or member list of a
        type still being defined, unless ``quiet``.  In the generic
        pre-check (``precheck``) a query on an opaque type parameter other
        than ``linear`` / ``view`` is "unknown" (D-159)."""
        if ms is None:
            ms = self.scope
        b = self.builtins()
        if is_err(t):
            return Reflected("error")
        if isinstance(t, T.InterfaceType) and member != "name" and member != "kind_of":
            # An interface is no value type (phase 4g, decisions D-192).
            if not quiet:
                self.report_once("N004", f"the reflection member `{member}` does not apply to the interface `{t}`",
                                 name_span, label="not a member of an interface",
                                 help=f"an interface is no type of values: `{t}.name` and `{t}.kind_of` apply, and "
                                      f"`T.satisfies({t})` asks whether a type `T` has its members (spec 3.2, 3.5)")
            return Reflected("error")
        if member != "linear" and member != "view" and T.contains_param(t):
            if precheck:
                return Reflected("unknown")
            return Reflected("error")
        if member == "linear" or member == "view":
            # The kind is computed, never guessed (spec 3): for a type still
            # being defined only a `true` is final (fields only add to it),
            # anything else is T018 like its size (decisions D-161).
            answer = T.is_linear(t)
            if member == "view":
                answer = T.is_view(t)
            if not answer and not (member == "view" and not is_user_nominal(t)):
                part = RF.defining_part(t, self.defining, member)
                if part is not None:
                    if not quiet:
                        self.report_defining(t, part, member, span)
                    return Reflected("error")
            return self.reflected(Reflected("ok", answer, T.BOOL), t, member, name_span, quiet)
        if member == "name":
            return self.reflected(Reflected("ok", RF.name_value(str(t)), T.SliceType(T.U8, False)), t, member,
                                  name_span, quiet)
        if member == "kind_of":
            if RF.kind_name(t) == "":
                return Reflected("error")
            return self.reflected(Reflected("ok", RF.kind_value(b, t), b.type_kind), t, member, name_span, quiet)
        why = RF.applies(member, t)
        if why != "":
            if not quiet:
                self.report_once("N004", f"the reflection member `{member}` does not apply to `{t}`", name_span,
                                 label="not a member of this type", help=why + " (decisions D-154)")
            return Reflected("error")
        if member != "decls" and not self.ensure_error_sets(t, span, False):
            return Reflected("error")
        if member == "size" or member == "align" or member == "fields":
            problem = RF.layout_problem(t, self.defining)
            if problem == "defining":
                if not quiet:
                    part = RF.defining_part(t, self.defining, member)
                    if part is None:
                        part = t
                    self.report_defining(t, part, member, span)
                return Reflected("error")
            if problem == "recursive" or problem == "unresolved":
                return Reflected("error")  # T019 / T031 is reported for the type
            if problem != "" and member != "fields":
                if not quiet:
                    self.report_once("N004", f"the reflection member `{member}` does not apply to `{t}`", name_span,
                                     label="not a member of this type",
                                     help=f"`{t}` holds a part that exists only at compile time, so it has no size or "
                                          "alignment (decisions D-154)")
                return Reflected("error")
        if (member == "variants" or member == "has") and isinstance(t, (T.StructType, T.EnumType)) \
                and t.uid in self.defining:
            if not quiet:
                self.report_defining(t, t, member, span)
            return Reflected("error")
        if member == "size" or member == "align" or member == "fields":
            lay = T.layout_of(t)
            if lay.size > T.MAX_OBJECT_SIZE:
                # Its size (and its offsets) would not fit `usize` / `isize`:
                # T021 at the reflection, never a wrapped constant (D-161).
                if not quiet:
                    self.report_too_large(t, lay.size, span)
                return Reflected("error")
        if member == "size" or member == "align":
            lay = T.layout_of(t)
            n = lay.size
            if member == "align":
                n = lay.align
            if n < 0:
                return Reflected("error")
            return self.reflected(Reflected("ok", n, T.USIZE), t, member, name_span, quiet)
        view = self.reflect_view(t, ms)
        if member == "has":
            name = ""
            if arg is not None:
                name = arg.decode("utf-8", "replace")
            found = name in RF.member_names(b, t, view)
            return self.reflected(Reflected("ok", found, T.BOOL), t, member, name_span, quiet)
        methods: set[str] | None = None
        if member == "decls":
            methods = self.method_names(t)
        value = RF.cached_list(b, member, t, view, methods)
        return self.reflected(Reflected("ok", value, self.member_type(member)), t, member, name_span, quiet)

    def reflected(self, out: Reflected, t: T.Type, member: str, span: Span, quiet: bool) -> Reflected:
        """Record a reflection use for tools (hover: ``Point.size`` is
        ``usize = 8``)."""
        if not quiet and out.status == "ok" and out.ty is not None:
            text = ""
            v = out.value
            if isinstance(v, bool):
                text = "true" if v else "false"
            elif is_int_value(v):
                text = str(v)
            elif isinstance(v, CT.VEnum):
                text = "TypeKind." + RF.TYPE_KIND_NAMES[v.variant]
            elif isinstance(v, CT.VSlice) and member == "name":
                data = CT.slice_bytes(v)
                if data is not None:
                    text = "\"" + data.decode("utf-8", "replace") + "\""
            elif isinstance(v, CT.VSlice):
                plural = "y" if v.length == 1 else "ies"
                text = f"comptime-only, {v.length} entr{plural}"
            self.reflect_uses.append((span, t, member, text))
        return out

    def report_defining(self, t: T.Type, part: T.Type, member: str, span: Span) -> None:
        """T018: ``member`` of ``t`` depends on ``part``, a struct or enum
        whose fields or payloads are still being evaluated (D-154, D-161)."""
        self.report_once("T018", f"`{source_text(span)}` depends on itself: `{part}` is still being defined",
                         span, label="used while its type is being defined",
                         help=f"the size, alignment, fields, variants and kind (`linear`, `view`) of `{part}` are "
                              "known once its definition is complete; a field cannot depend on them (decisions "
                              "D-154, D-161)")

    def report_too_large(self, t: T.Type, size: int, span: Span) -> None:
        """T021 for a type larger than ``types.MAX_OBJECT_SIZE`` bytes, once
        per type (D-066; also at a reflection of it, D-161)."""
        key = str(t)
        if key in self.too_large_reported:
            return
        self.too_large_reported.add(key)
        self.error("T021", f"type `{t}` is too large: {size} bytes", span,
                   label=f"larger than `isize.MAX` ({T.MAX_OBJECT_SIZE}) bytes",
                   help="no value may be larger than `isize.MAX` bytes, so its size and field offsets are no "
                        "`usize` constants (decisions D-066, D-161)")

    def method_names(self, t: T.Type) -> set[str]:
        """The associated fns of ``t`` callable with method syntax (spec
        3.1): the first parameter is ``self`` of type ``Self``, ``&Self`` or
        ``&mut Self`` -- the receiver kind of a declared signature, else that
        parameter's type expression (``Self``, ``@This()``, the type's name or
        a reference to one), found without declaring the fn (``T.decls``
        may be asked while its signature cannot be made yet; D-161)."""
        out: set[str] = set()
        if not isinstance(t, (T.StructType, T.EnumType)):
            return out
        for name, sym in t.assoc.items():
            if not isinstance(sym, R.FnSymbol):
                continue
            if sym.sig_state == R.SIG_DECLARED or sym.is_template:
                if sym.self_kind is not None:
                    out.add(name)
                continue
            d = sym.decl
            if not isinstance(d, ast.FnDecl) or len(d.params) == 0 or d.params[0].name != "self":
                continue
            if d.params[0].is_comptime:
                continue
            pt = unparen(d.params[0].ty)
            if isinstance(pt, ast.Unary) and (pt.op == "&" or pt.op == "&mut"):
                pt = unparen(pt.operand)
            prev = self.enter(sym.module)
            found = self.type_path(pt, t, sym.env)
            self.leave(prev)
            if found is t:
                out.add(name)
        return out

    def reflect_dynamic(self, member: str, t: T.Type, arg: object, ms: object, span: Span) -> object:
        """A reflection member of a type known only while comptime code runs
        (``hir.HReflect``, asked by the interpreter): its value, or None
        after a C009 (reported)."""
        name: bytes | None = None
        if member == "has":
            if isinstance(arg, CT.VSlice):
                name = CT.slice_bytes(arg)
            if name is None:
                name = b""
        module: R.ModuleScope | None = None
        if isinstance(ms, R.ModuleScope):
            module = ms
        if member == "satisfies":
            # `t.satisfies(I)` over a type comptime code computes (phase 4g,
            # decisions D-198): the memoized answer, no quota beyond the call.
            if isinstance(arg, CT.VType) and isinstance(arg.ty, T.InterfaceType):
                if self.unbuilt_interface(arg.ty, span):
                    return None
                return len(self.satisfies(t, arg.ty, module)) == 0
            self.diags.error("C009", f"`{t}.satisfies(..)` needs an interface", span,
                             label="not an interface", help="`T.satisfies(I)` takes an interface (spec 3.2, 3.5)")
            return None
        out = self.reflect(member, t, name, span, span, True, False, module)
        if out.status == "ok":
            return out.value
        why = RF.applies(member, t)
        help = ("a type's layout, fields, variants and kind are known once its definition is complete (decisions "
                "D-154, D-161)")
        if why != "":
            help = why + " (decisions D-154)"
        self.diags.error("C009", f"`{t}.{member}` cannot be computed at compile time", span,
                         label="the reflection member does not apply", help=help)
        return None

    def this_type(self, e: ast.BuiltinCall, owner: T.Type | None) -> T.Type:
        """``@This()`` (spec 6.3, decisions D-158): the innermost enclosing
        `struct` / `enum` type expression, chosen syntactically like
        ``Self``; N001 outside every one, T002 with arguments."""
        if len(e.args) != 0 or len(e.kwargs) != 0:
            self.report_once("T002", "`@This()` takes no arguments", e.span, label=builtin_args_label(e))
            return ERR
        if owner is None:
            self.report_once("N001", "`@This()` is only available inside a struct or enum body", e.span,
                             label="not inside a struct or enum",
                             help="`@This()` names the innermost enclosing `struct` / `enum` type expression, like "
                                  "`Self` (decisions D-158)")
            return ERR
        self.this_uses.append((e.span, owner))
        return owner

    # -- `@embed_file` (phase 4d, spec 6.1, 7.6, decisions D-162..D-165) -----

    def module_of_file(self, f: object) -> R.ModuleScope:
        """The module whose source is the file ``f`` of a span: where an
        ``@embed_file`` literal is written decides its directory and root
        (a generic's call is resolved where it is written, never where it
        is instantiated; D-163).  The current module if none matches."""
        if self.scope.module.span.file is f:
            return self.scope
        for ms in self.graph.modules:
            if ms.module.span.file is f:
                return ms
        return self.scope

    def embed_report(self, code: str, message: str, span: Span, notes: list[str], help: str | None) -> None:
        """C004 / D003 at the path literal, once per call site (a call
        checked again for another instance or `comptime for` iteration
        reports nothing more; D-165)."""
        key = (span.file.path, span.start, span.end, self.prechecking > 0)
        if key in self.embed_reported:
            return
        self.embed_reported.add(key)
        label = "cannot embed this file"
        if code == "D003":
            label = "file too large to embed"
        self.error(code, message, span, label=label, notes=notes, help=help)

    def embed(self, lit: ast.StrLit) -> tuple[bytes, str, str] | None:
        """Read the file the literal path of an ``@embed_file`` call names
        (D-163..D-165, D-169): (its bytes, the printed path, the real
        path), or None after reporting C004 / D003 at the literal.  A
        literal a macro's ``quote`` made resolves relative to the macro's
        file -- the lexical rule through the token's own span (phase 4f,
        decisions D-184) -- one the caller wrote in an argument to the
        caller's."""
        file = lit.span.file
        if lit.span.expansion is not None:
            file = lit.span.expansion.origin.file
        ms = self.module_of_file(file)
        if ms.path in self.embeds.unsaved:
            self.embed_report("C004", f"`@embed_file` cannot be used in `{EM.show(ms.path)}`: it is not saved to a "
                              "file, so it has no directory to resolve paths against", lit.span,
                              ["`@embed_file` paths are relative to the calling file's directory and confined to "
                               "its source root (spec 6.1; decisions D-163, D-169)"],
                              "save the document to a file")
            return None
        module_real = os.path.realpath(ms.real_path)
        if ms.root is not None:
            root_dir = ms.root.dir
            root_real = ms.root.real
        else:
            # Outside every root: the module's own (real) directory, printed
            # as its directory when that is the same directory (D-163, D-169).
            root_real = os.path.dirname(module_real)
            root_dir = os.path.dirname(ms.path)
            if root_dir == "":
                root_dir = "."
            if os.path.realpath(root_dir) != root_real:
                if os.path.isabs(ms.path):
                    root_dir = root_real
                else:
                    root_dir = os.path.relpath(root_real)
        if root_dir == "":
            root_dir = "."
        res = EM.resolve_path(lit.value, ms.path, module_real, root_dir, root_real)
        if res.problem != "":
            # A symbolic link leading out may be changed to lead inside: the
            # language server watches it (a `..` out of the root stays out).
            self.embeds.note_attempt(res.real)
            self.embed_report("C004", res.problem, lit.span, [res.note], None)
            return None
        rd = self.embeds.read(res)
        if not rd.ok:
            notes = []
            if rd.note != "":
                notes.append(rd.note)
            if res.module_shown == os.path.normpath(ms.path):
                whose = f"the directory of `{EM.show(ms.path)}`"
            else:
                whose = (f"the directory of `{EM.show(res.module_shown)}`, the real path of "
                         f"`{EM.show(ms.path)}`")
            notes.append(f"`{EM.show(res.text)}` is relative to `{EM.show(res.from_dir)}`, {whose}; it names "
                         f"`{EM.show(res.printed)}`, inside the source root `{EM.show(res.root_dir)}`")
            self.embed_report(rd.code, EM.failure_message(res, rd), lit.span, notes, None)
            return None
        self.embedded[(res.printed, res.real)] = len(rd.data)
        return (rd.data, res.printed, res.real)

    def embedded_list(self) -> list[tuple[str, str, int]]:
        """``HProgram.embedded_files``: sorted (printed, real, bytes)."""
        out: list[tuple[str, str, int]] = []
        for key in self.embedded:
            out.append((key[0], key[1], self.embedded[key]))
        out.sort()
        return out

    def static_path(self, e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None, quiet: bool,
                    precheck: bool) -> StaticVal | None:
        """The value of ``e`` when it is a path over data known when the code
        is checked (phase 4c, decisions D-154): rooted at a constant whose
        type holds a comptime-only type (a `comptime for` element ``f``,
        ``const FS = Point.fields``) or at a reflection member of a type
        (``T.fields``), then fields (``.name``, ``.0``, ``.len``), constant
        indices and further reflection members (``f.ty.size``).  None when
        ``e`` is no such path (nothing reported); ``failed`` after an error
        (reported unless ``quiet``)."""
        if not self.static_rooted(e, scope):
            return None  # cheap rejection: `a.b.c` of a local is never such a path
        return self.static_walk(e, owner, scope, quiet, precheck)

    def static_rooted(self, e: ast.Expr, scope: R.LocalScope | None) -> bool:
        """``e`` may be a path ``static_path`` folds: its root is a constant
        holding a comptime-only value, or it takes a reflection member on the
        way (``T.fields[0].name``, ``Pair(u8, u8).fields``)."""
        cur = unparen(e)
        member = False
        while isinstance(cur, ast.Field) or isinstance(cur, ast.Index):
            if isinstance(cur, ast.Field) and cur.name in RF.MEMBERS:
                member = True
            cur = unparen(cur.base)
        if member:
            return True
        if not isinstance(cur, ast.Name):
            return False
        if scope is not None:
            entry = scope_entry(scope, cur.ident, cur.hygiene)
            if entry is not None:
                return (isinstance(entry, R.ConstValue) and entry.kind == "value" and entry.ty is not None
                        and contains_comptime_only(entry.ty))
        sym = self.lookup_name(cur.ident, None, cur.hygiene)
        return isinstance(sym, R.ConstSymbol) and sym.struct is None and sym.enum is None

    def static_walk(self, e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None, quiet: bool,
                    precheck: bool) -> StaticVal | None:
        e = unparen(e)
        if isinstance(e, ast.Name):
            return self.static_root(e, scope)
        if isinstance(e, ast.Field):
            if e.name in RF.MEMBERS and e.name != "has":
                tp = self.type_path(e.base, owner, scope)
                if tp is None and not quiet:
                    tp = self.compound_type_root(e.base, owner, scope)  # `(?u8).variants` (D-161)
                if tp is not None:
                    if is_err(tp) or self.hides_reflection(tp, e.name):
                        return None
                    return self.static_reflect(e.name, tp, e, quiet, precheck)
            base = self.static_walk(e.base, owner, scope, quiet, precheck)
            if base is None or base.failed:
                return base
            return self.static_field(base, e, quiet, precheck)
        if isinstance(e, ast.Index):
            base = self.static_walk(e.base, owner, scope, quiet, precheck)
            if base is None or base.failed:
                return base
            return self.static_index(base, e, owner, scope, quiet)
        return None

    def compound_type_root(self, e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None) -> T.Type | None:
        """The root of a reflection path that is a compound type expression
        (``(?u8).variants``, ``((u8, u16)).fields``; decisions D-154,
        D-161), made now; None for any other expression, and for a type that
        names a local (comptime code builds it when it runs)."""
        sb = unparen(e)
        if isinstance(sb, (ast.Name, ast.Field, ast.Call, ast.Index, ast.BuiltinCall)):
            return None
        if not self.is_type_like(sb, owner, scope):
            return None
        if scope is not None:
            stack: list[ast.Expr] = [sb]
            while len(stack) > 0:
                cur = stack.pop()
                if isinstance(cur, ast.Name) and is_value_entry(scope_entry(scope, cur.ident, cur.hygiene)):
                    return None
                for c in ast_children(cur):
                    stack.append(c)
        return self.eval_type(sb, owner, scope)

    def static_root(self, e: ast.Name, scope: R.LocalScope | None) -> StaticVal | None:
        cv: R.ConstValue | None = None
        if scope is not None:
            entry = scope_entry(scope, e.ident, e.hygiene)
            if entry is not None:
                if isinstance(entry, R.ConstValue):
                    cv = entry
                else:
                    return None
        if cv is None:
            sym = self.lookup_name(e.ident, None, e.hygiene)
            if not isinstance(sym, R.ConstSymbol) or sym.struct is not None or sym.enum is not None:
                return None
            cv = self.eval_const(sym, e.span)
        if cv.kind != "value" or cv.ty is None or not contains_comptime_only(cv.ty):
            return None
        return StaticVal(cv.value, cv.ty)

    def static_reflect(self, member: str, t: T.Type, e: ast.Field, quiet: bool, precheck: bool) -> StaticVal | None:
        out = self.reflect(member, t, None, e.span, e.name_span, quiet, precheck)
        if out.status == "ok" and out.ty is not None:
            return StaticVal(out.value, out.ty)
        if out.status == "error" and not quiet:
            return StaticVal(None, ERR, True)
        return None

    def static_field(self, base: StaticVal, e: ast.Field, quiet: bool, precheck: bool) -> StaticVal | None:
        v = base.value
        ty = base.ty
        name = e.name
        if isinstance(ty, T.TypeType) and isinstance(v, CT.VType):
            if name in RF.MEMBERS and name != "has" and not self.hides_reflection(v.ty, name):
                return self.static_reflect(name, v.ty, e, quiet, precheck)
            return None
        if isinstance(ty, T.StructType) and isinstance(v, CT.VAgg):
            idx = ty.field_index(name)
            if idx is None:
                if quiet:
                    return None
                self.error("N003", f"no field `{name}` on type `{ty}`", e.name_span, label="unknown field")
                return StaticVal(None, ERR, True)
            if not self.field_visible(ty, idx):
                if quiet:
                    return None
                self.report_private_field(ty, idx, e.name_span)
                return StaticVal(None, ERR, True)
            return StaticVal(v.elems[idx], ty.fields[idx].ty)
        if isinstance(ty, T.TupleType) and isinstance(v, CT.VAgg):
            if name.isdigit() and int(name) < len(ty.elems):
                i = int(name)
                return StaticVal(v.elems[i], ty.elems[i])
            return None
        if isinstance(ty, T.SliceType) and isinstance(v, CT.VSlice) and name == "len":
            return StaticVal(v.length, T.USIZE)
        if isinstance(ty, T.ArrayType) and name == "len":
            return StaticVal(ty.length, T.USIZE)
        return None

    def static_index(self, base: StaticVal, e: ast.Index, owner: T.Type | None, scope: R.LocalScope | None,
                     quiet: bool) -> StaticVal | None:
        i = self.const_int_of(e.index, scope, owner)
        if i is None:
            return None
        v = base.value
        ty = base.ty
        n = -1
        if isinstance(ty, T.SliceType) and isinstance(v, CT.VSlice):
            n = v.length
        elif isinstance(ty, T.ArrayType) and isinstance(v, CT.VAgg):
            n = len(v.elems)
        if n < 0:
            return None
        if i < 0 or i >= n:
            if quiet:
                return None
            self.error("P005", f"index {i} is out of range for `{source_text(e.base.span)}` of length {n}",
                       e.index.span, label="out of range")
            return StaticVal(None, ERR, True)
        if isinstance(ty, T.ArrayType) and isinstance(v, CT.VAgg):
            return StaticVal(v.elems[i], ty.elem)
        assert isinstance(ty, T.SliceType) and isinstance(v, CT.VSlice)
        obj = v.obj
        if obj.data is not None:
            return StaticVal(obj.data[v.start + i], ty.elem)
        arr = CT.peek_quiet(obj, v.path)
        if isinstance(arr, CT.VAgg) and v.start + i < len(arr.elems):
            return StaticVal(arr.elems[v.start + i], ty.elem)
        return None

    def const_int_of(self, e: ast.Expr, scope: R.LocalScope | None, owner: T.Type | None = None) -> int | None:
        """An index known without evaluation: an integer literal, a name
        bound to an integer constant, an integer a static path folds to
        (``Point.fields.len``), and `-`, `+`, `-`, `*`, `/`, `%` of those,
        computed exactly (decisions D-161: ``FS[FS.len - 1]``, and ``FS[-1]``
        is out of range)."""
        e = unparen(e)
        if isinstance(e, ast.IntLit):
            return e.value
        if isinstance(e, ast.Unary) and e.op == "-":
            v = self.const_int_of(e.operand, scope, owner)
            if v is None:
                return None
            return -v
        if isinstance(e, ast.Binary) and e.op in ("+", "-", "*", "/", "%"):
            a = self.const_int_of(e.lhs, scope, owner)
            if a is None:
                return None
            b = self.const_int_of(e.rhs, scope, owner)
            if b is None:
                return None
            if e.op == "+":
                return a + b
            if e.op == "-":
                return a - b
            if e.op == "*":
                return a * b
            if b == 0:
                return None  # reported where it is checked (P002)
            q = abs(a) // abs(b)
            if (a < 0) != (b < 0):
                q = -q  # truncating division, like the run-time operators
            if e.op == "/":
                return q
            return a - b * q
        if isinstance(e, ast.Field) or isinstance(e, ast.Index):
            if not self.static_rooted(e, scope):
                return None
            sv = self.static_walk(e, owner, scope, True, False)
            if sv is not None and not sv.failed and is_int_value(sv.value):
                assert isinstance(sv.value, int)
                return sv.value
            return None
        if isinstance(e, ast.Name):
            entry = None
            if scope is not None:
                entry = scope_entry(scope, e.ident, e.hygiene)
            if entry is None:
                sym = self.lookup_name(e.ident, None, e.hygiene)
                if isinstance(sym, R.ConstSymbol):
                    entry = self.eval_const(sym, e.span)
            if isinstance(entry, R.ConstValue) and entry.kind == "int":
                return entry.int_value
        return None

    # -- signatures --------------------------------------------------------

    def declare_fn(self, sym: R.FnSymbol) -> None:
        """Declare the signature of ``sym`` once: in step 3, or earlier when
        a constant or comptime code needs it (decisions D-143)."""
        if sym.sig_state != R.SIG_UNDECLARED:
            return
        sym.sig_state = R.SIG_DECLARING
        real = self.prechecking > 0 and not self.is_precheck_sym(sym)
        saved = 0
        if real:
            saved = self.begin_real()  # a real function the pre-check needs (D-148)
        prev = self.enter(sym.module)
        self.declare_fn_in_module(sym)
        self.leave(prev)
        if real:
            self.end_real(saved)
        sym.sig_state = R.SIG_DECLARED
        hfn = sym.hfn
        if sym.comptime_only and hfn is not None:
            bad = is_err(hfn.ret)
            for p in hfn.params:
                if is_err(p.ty):
                    bad = True
            if bad:
                # An error in its signature (a run-time parameter of a
                # comptime-only type, C008): the interpreter cannot run it,
                # so its comptime calls stop silently (D-143, D-179).
                sym.body_errors = True

    def ensure_declared(self, sym: R.FnSymbol, span: Span | None) -> bool:
        """The signature of ``sym`` exists (declared on demand, decisions
        D-143); False after T018 when evaluating it needs itself (``fn f(x:
        [N]u8)`` with ``const N = f(...)``)."""
        if sym.sig_state == R.SIG_DECLARED:
            return True
        if sym.sig_state == R.SIG_DECLARING:
            if span is not None and sym.qual_name not in self.sig_cycles:
                self.sig_cycles.add(sym.qual_name)
                self.error("T018", f"the signature of `{sym.qual_name}` depends on itself", span,
                           label="cyclic reference", secondary=[Label(sym.name_span, "defined here")],
                           help="a type in a signature is evaluated before the function can be called "
                                "(decisions D-143)")
            return False
        self.declare_fn(sym)
        return True

    def declare_fn_in_module(self, sym: R.FnSymbol) -> None:
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        owner = sym.owner
        if owner is not None and sym.template is None:
            self.check_attrs(d.attrs, ("recursive",))
        if self.intrinsic_attr(sym, d):
            self.declare_intrinsic(sym)
            return
        if sym.template is None and has_comptime_params(d):
            if is_macro_decl(d):
                sym.macro_params = True  # no instances: one body, checked at its definition (D-170)
            else:
                self.declare_template(sym)
                return
        symbol = R.link_name(sym)  # `main` is renamed by check_main
        if isinstance(owner, (T.StructType, T.EnumType)) and owner.constructed:
            # Members of constructed types whose names spell alike in link
            # names (`Named("a b")` and `Named("a.b")`, a `struct` expression
            # evaluated twice) get `#k` (decisions D-147).
            member_key = "member:" + str(self.type_keys.serial(owner.uid)) + "." + sym.name
            symbol = symbol + self.spelling_suffix(self.link_owners, symbol, member_key)
        # A member of a constructed type sees the constructor's bindings
        # (phase 4b, decisions D-146).
        scope: R.LocalScope | None = sym.env
        if sym.template is not None:
            # An instance (decisions D-142): its comptime parameters are
            # constants of the signature and the body.
            # A run-time parameter sees the comptime parameters before it,
            # the result type all of them, like the comptime parameters'
            # own types (decisions D-153).
            scope = R.LocalScope(sym.env)
            symbol = sym.link_symbol  # `charmi.max(i32)` (D-147)
            if symbol == "":
                symbol = R.link_name(sym.template) + "(" + sym.link_suffix + ")"
        hfn = hir.HFunction(name=sym.qual_name, symbol=symbol, params=[], ret=T.VOID, body=None,
                            span=d.span, is_unsafe=d.is_unsafe, is_pub=d.is_pub, is_export=False,
                            owner=owner, name_span=d.name_span, instance_text=sym.instance_text,
                            instance_short=sym.short_text, precheck=sym.precheck)
        if d.is_unsafe:
            hfn.macro_origin = self.macro_origin(d.macro_origin)  # `charmi audit` (phase 4f, D-188)
        seen: dict[str, Span] = {}
        saved_sig = self.sig_params
        saved_sig_spans = self.sig_param_spans
        self.sig_params = {}  # `i: xs.Index` names an earlier parameter (D-122)
        self.sig_param_spans = {}
        bound = 0
        for p in d.params:
            if p.is_comptime and not sym.macro_params:
                if p.name in seen:
                    R.report_duplicate(p.name, p.name_span, seen[p.name], self.diags)
                elif p.name != "_":
                    seen[p.name] = p.name_span
                if sym.template is not None and scope is not None and bound < len(sym.comptime_binds):
                    bname, cv = sym.comptime_binds[bound]
                    if bname != "_":
                        scope.define(bname, cv)  # an instance's comptime parameter
                bound += 1
                continue
            ty = self.eval_type(p.ty, owner, scope)
            if p.is_comptime and not is_err(ty) and not contains_comptime_only(ty):
                # A declaration named `Tokens` / `Ast` hid the built-in: not a
                # macro function after all (rare; D-170).
                self.error("T015", f"the comptime parameter `{p.name}` of the macro function `{sym.qual_name}` "
                           f"must hold code (`Tokens`, `Token`, `Ast(K)`, ...), not `{ty}`", p.ty.span,
                           label="not code",
                           help="rename the declaration that hides the built-in type (decisions D-170)")
                ty = ERR
            if not p.is_comptime and not is_err(ty) and contains_comptime_only(ty):
                self.error("C008", f"the parameter `{p.name}` has the comptime-only type `{ty}`, so it must be "
                           "`comptime`", p.ty.span, label="a run-time parameter of a comptime-only type",
                           help=f"write `comptime {p.name}: {ty}`: a value of `{ty}` exists only at compile time "
                                "(decisions D-137)")
                ty = ERR
            if p.name not in self.sig_params and p.name != "_":
                self.sig_params[p.name] = ty
                self.sig_param_spans[p.name] = p.name_span
            if p.name == "_":
                pass  # an unnamed parameter: `_` binds no name (D-133)
            elif p.name in seen:
                R.report_duplicate(p.name, p.name_span, seen[p.name], self.diags)
            else:
                R.check_definable_name(p.name, p.name_span, self.diags)
                seen[p.name] = p.name_span
            self.check_type_size(ty, p.ty.span)
            local = hir.HLocal(name=p.name, ty=ty, mutable=False, span=p.name_span, is_param=True,
                               id=len(hfn.params), hygiene=p.hygiene)
            hfn.params.append(local)
            hfn.locals.append(local)
        if d.is_variadic:
            self.error("T015", "variadic parameters are only supported on extern fns", d.span)
        if d.ret is not None:
            ret_e = unparen(d.ret)
            if isinstance(ret_e, ast.ErrorUnionType) and ret_e.error is None:
                hfn.ret = self.inferred_result_type(sym, ret_e, owner, scope)
            else:
                hfn.ret = self.eval_type(d.ret, owner, scope)
            self.check_type_size(hfn.ret, d.ret.span)
            if not is_err(hfn.ret) and contains_comptime_only(hfn.ret):
                # Every call is evaluated at compile time; never lowered
                # (D-137) -- also for a result that only holds a
                # comptime-only type, `(comptime_int, u32)` (D-144).
                sym.comptime_only = True
                # A result holding `type` (a type constructor): its calls
                # are memoized per argument tuple (phase 4b, D-146).
                sym.memoized = holds_type(hfn.ret)
        if sym.macro_params:
            # A macro function takes only code, which exists only at compile
            # time: it is comptime-only whatever it returns (D-170).
            sym.comptime_only = True
        self.sig_params = saved_sig
        self.sig_param_spans = saved_sig_spans
        rec = self.recursive_attr(d, owner)
        if rec is not None:
            self.declare_recursive(sym, hfn, rec[0], rec[1])
        if owner is not None and len(d.params) > 0 and d.params[0].name == "self":
            t0 = hfn.params[0].ty
            if t0 == owner:
                sym.self_kind = "value"
            elif isinstance(t0, T.RefType) and t0.pointee == owner:
                sym.self_kind = "mut" if t0.mut else "ref"
        self.hfn_syms[hfn] = sym
        sym.hfn = hfn

    def intrinsic_attr(self, sym: R.FnSymbol, d: ast.FnDecl) -> bool:
        """``@intrinsic("name")`` before a function (phase 4e, decisions
        D-173): only the standard library may declare one (T015 elsewhere),
        it names a compiler operation (``INTRINSICS``; T001 otherwise) and the
        declaration has no body.  True when ``sym`` is a valid intrinsic."""
        found = False
        for a in d.attrs:
            if a.name != "intrinsic":
                continue
            found = True
            if not self.in_stdlib(sym.module):
                self.error("T015", "`@intrinsic` is reserved for the standard library", a.span,
                           label="not in the standard library",
                           help="an intrinsic binds a body-less declaration in `std` to an operation of the "
                                "compiler, such as `std.meta.lit` (decisions D-173)")
                return False
            if len(a.args) != 1 or not isinstance(a.args[0], ast.StrLit) or len(a.kwargs) != 0:
                self.error("T001", "`@intrinsic` expects one string argument: `@intrinsic(\"meta.lit\")`", a.span)
                return False
            lit = a.args[0]
            assert isinstance(lit, ast.StrLit)
            name = lit.value.decode("utf-8", errors="replace")
            if name not in INTRINSICS:
                self.error("T001", f"unknown intrinsic `{name}`", lit.span, label="not an operation of the compiler",
                           help="the intrinsics are " + ", ".join("`" + n + "`" for n in INTRINSICS)
                                + " (decisions D-173)")
                return False
            if d.body is not None or sym.owner is not None:
                self.error("T015", "an intrinsic is a body-less module-level function", d.name_span,
                           label="remove the body",
                           help="the compiler implements it; write only its signature (decisions D-173)")
                return False
            sym.intrinsic = name
        return found and sym.intrinsic != ""

    def in_stdlib(self, ms: object) -> bool:
        """The module ``ms`` is a file of the standard library (its source
        root is `std`'s, or -- found through another root that contains the
        standard library directory -- its real path is under it)."""
        if not isinstance(ms, R.ModuleScope):
            return False
        if ms.root is not None and ms.root.kind == "std":
            return True
        stdlib = self.graph.search.stdlib if self.graph.search is not None else None
        if stdlib is None or stdlib == "":
            return False
        top = os.path.realpath(stdlib)
        real = os.path.realpath(ms.real_path)
        return real.startswith(top + os.sep)

    def declare_intrinsic(self, sym: R.FnSymbol) -> None:
        """The signature of an intrinsic (decisions D-173): its parameter
        and result types are evaluated, except a parameter written
        ``anytype``, which takes any comptime value (``std.meta.lit``);
        ``BodyChecker.check_intrinsic_call`` checks the calls."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        ret: T.Type = T.VOID
        if d.ret is not None:
            ret = self.eval_type(d.ret, None, None)
        hfn = hir.HFunction(name=sym.qual_name, symbol=R.link_name(sym), params=[], ret=ret, body=None,
                            span=d.span, is_pub=d.is_pub, name_span=d.name_span)
        for p in d.params:
            pt = unparen(p.ty)
            ty: T.Type = T.ANY_VALUE
            if not (isinstance(pt, ast.Name) and pt.ident == "anytype"):
                ty = self.eval_type(p.ty, None, None)
            local = hir.HLocal(name=p.name, ty=ty, mutable=False, span=p.name_span, is_param=True,
                               id=len(hfn.params))
            hfn.params.append(local)
        if not is_err(ret) and contains_comptime_only(ret):
            sym.comptime_only = True
        self.hfn_syms[hfn] = sym
        sym.hfn = hfn
        self.check_intrinsic_sig(sym, hfn, d)

    def check_intrinsic_sig(self, sym: R.FnSymbol, hfn: hir.HFunction, d: ast.FnDecl) -> None:
        """The declaration of an intrinsic must have the signature of the
        compiler's operation (``INTRINSIC_SIGS``): T001 at it otherwise, and
        its calls are then erroneous without more errors (``body_errors``;
        decisions D-179) -- a standard library given with ``--stdlib`` may
        declare anything."""
        want = INTRINSIC_SIGS.get(sym.intrinsic)
        if want is None:
            return
        ok = len(d.params) == len(want[0]) and hfn.ret == intrinsic_type(want[1])
        i = 0
        while ok and i < len(d.params):
            pty = hfn.params[i].ty
            if not d.params[i].is_comptime or pty != intrinsic_type(want[0][i]):
                ok = False
            i += 1
        if ok:
            return
        names = ("v", "a", "b", "c")
        if sym.intrinsic == "meta.ast.binary":
            names = ("op", "l", "r", "c")
        elif sym.intrinsic == "meta.ast.field":
            names = ("base", "name", "c", "d")
        parts: list[str] = []
        k = 0
        while k < len(want[0]):
            parts.append(f"comptime {names[k]}: {want[0][k]}")
            k += 1
        self.error("T001", f"the intrinsic `{sym.intrinsic}` has the signature `fn({', '.join(parts)}) {want[1]}`",
                   d.name_span, label="declared with another signature",
                   help="an intrinsic's declaration must match the operation of the compiler it binds "
                        "(decisions D-173, D-179)")
        sym.body_errors = True

    def definition_check(self, sym: R.FnSymbol) -> None:
        """Check the body of a template whose comptime parameters all hold
        code (``Tokens``, ``Ast(K)``, ...) once at its definition (decisions
        D-170, an exception to D-142's "uninstantiated bodies are not
        checked"): each such parameter is a comptime constant of its type
        whose value is unknown, so the comptime code using it is checked but
        not evaluated, and M004 / N001 in a template nobody calls are
        reported.  The HIR is dropped.  When it reports errors, calls of the
        template report nothing more (``body_errors``); otherwise every
        instance is checked as usual."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if d.body is None:
            return
        errors_before = self.diags.error_count()
        n_closures = len(self.closure_fns)
        prev = self.enter(sym.module)
        self.defn_checks += 1
        scope = R.LocalScope(sym.env)
        hfn = hir.HFunction(name=sym.qual_name, symbol="", params=[], ret=T.VOID, body=None, span=d.span,
                            is_unsafe=d.is_unsafe, owner=sym.owner, name_span=d.name_span)
        ok = True
        for p in d.params:
            pty = self.eval_type(p.ty, sym.owner, scope)
            if is_err(pty):
                ok = False
                continue
            if p.is_comptime:
                cv = R.ConstValue("value", pty)
                cv.is_param = True
                if p.name != "_":
                    scope.define(R.hkey(p.name, p.hygiene), cv)
            else:
                local = hir.HLocal(name=p.name, ty=pty, mutable=False, span=p.name_span, is_param=True,
                                   id=len(hfn.params))
                hfn.params.append(local)
                hfn.locals.append(local)
        if ok and d.ret is not None:
            hfn.ret = self.eval_type(d.ret, sym.owner, scope)
            if is_err(hfn.ret):
                ok = False
        if ok:
            bc = BodyChecker(self, None, hfn, sym.owner)
            bc.scope = R.LocalScope(scope)
            bc.ct_all = contains_comptime_only(hfn.ret)
            bc.check_fn_body(d.body)
        self.defn_checks -= 1
        self.leave(prev)
        # The closures of the dropped HIR are not the program's (each
        # instance makes its own).
        del self.closure_fns[n_closures:]
        if self.diags.error_count() > errors_before:
            sym.body_errors = True  # its calls report nothing more (no duplicates per instance)

    def declare_template(self, sym: R.FnSymbol) -> None:
        """A function with ``comptime`` parameters (spec 6.1 rule 1;
        decisions D-142): only its instances get signatures and bodies, so
        here only the receiver kind of a method is found (``self`` is never
        a comptime parameter).  Since phase 4b a comptime parameter may be a
        type (``comptime T: type``, decisions D-145)."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        sym.is_template = True
        if d.is_extern:
            return
        # The comptime-parameter record (phase 4b): a type parameter is
        # `comptime T: type`; a value parameter's type may name earlier
        # type parameters, so it is evaluated per call (`check_template_call`).
        for p in d.params:
            if not p.is_comptime:
                continue
            pt = unparen(p.ty)
            if isinstance(pt, ast.Name) and pt.ident == "type":
                sym.comptime_params.append(R.ComptimeParam(p.name, "type", T.TYPE, p.name_span))
            else:
                # Maybe constrained by an interface: found by
                # ``probe_constraints`` once signatures are declared (4g).
                sym.comptime_params.append(R.ComptimeParam(p.name, "value", None, p.name_span))
        owner = sym.owner
        if owner is not None and len(d.params) > 0 and d.params[0].name == "self" and not d.params[0].is_comptime:
            t0 = self.eval_type(d.params[0].ty, owner, sym.env)
            if t0 == owner:
                sym.self_kind = "value"
            elif isinstance(t0, T.RefType) and t0.pointee == owner:
                sym.self_kind = "mut" if t0.mut else "ref"

    def declare_recursive(self, sym: R.FnSymbol, hfn: hir.HFunction, attr: ast.Attribute, depth: int) -> None:
        """``@recursive(max_depth = N)`` on ``sym`` (spec 5.5; decisions
        D-128): its prologue returns ``Err(error.StackExhausted)`` before the
        body runs, so the result must be an error union that can hold that
        error -- an inferred ``!T`` set gets the variant here, an explicit
        error type must have it (``check_recursive_results``, once sets are
        resolved) -- and no parameter may be linear (it would be dropped)."""
        hfn.recursive_span = attr.span
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        bad = False
        i = 0
        while i < len(hfn.params):
            p = hfn.params[i]
            if not is_err(p.ty) and T.is_linear(p.ty):
                bad = True
                self.error("T032", f"a `@recursive` function cannot take the linear parameter `{p.name}`",
                           p.span, label=f"linear `{p.ty}`", secondary=[Label(attr.span, "`@recursive` here")],
                           notes=["when the stack check fails, the function returns `error.StackExhausted` "
                                  "before its body runs, so the value would never be consumed"],
                           help="pass it by reference (`&mut`), or keep the linear value in a caller that is "
                                "not `@recursive` (decisions D-128)")
            i += 1
        ret = hfn.ret
        if is_err(ret):
            return
        if self.has_inferred_set(sym):
            es = self.get_error_set(sym)
            assert es.error_set is not None
            es.error_set.add_source("name", None, STACK_EXHAUSTED, attr.span)
        elif not (isinstance(ret, T.EnumType) and ret.builtin == "Result"):
            bad = True
            where = d.ret.span if d.ret is not None else d.name_span
            self.error("T032", f"a `@recursive` function must return an error union, not `{ret}`", where,
                       label="not an error union", secondary=[Label(attr.span, "`@recursive` here")],
                       notes=["when the stack check fails, the function returns `error.StackExhausted`"],
                       help="return `!T` (the error set then holds `StackExhausted`), or `E!T` where the enum "
                            "`E` has a variant `StackExhausted` (decisions D-128)")
        else:
            self.recursive_results.append((sym, attr))
        if not bad and depth > 0:
            hfn.max_depth = depth

    def check_recursive_results(self) -> None:
        """Once every inferred error set is resolved: the error type of each
        ``@recursive`` function with an explicit ``E!T`` result has a
        payload-less variant ``StackExhausted`` (decisions D-128)."""
        for sym, attr in self.recursive_results:
            hfn = sym.hfn
            if hfn is None or not isinstance(hfn.ret, T.EnumType) or len(hfn.ret.args) != 2:
                continue
            err = hfn.ret.args[1]
            if is_err(err):
                continue
            d = sym.decl
            assert isinstance(d, ast.FnDecl)
            where = d.ret.span if d.ret is not None else d.name_span
            if isinstance(err, T.EnumType):
                info = err.error_set
                if info is not None and info.has_error:
                    continue  # its variants may be missing (no cascade, D-124)
                k = err.variant_index(STACK_EXHAUSTED)
                if k is not None and err.variants[k].payload is None:
                    continue
                if k is not None:
                    msg = (f"the error type `{short_type_name(err)}` of a `@recursive` function has a variant "
                           f"`{STACK_EXHAUSTED}` with a payload")
                    label = "`StackExhausted` must have no payload"
                else:
                    msg = (f"the error type `{short_type_name(err)}` of a `@recursive` function has no variant "
                           f"`{STACK_EXHAUSTED}`")
                    label = f"no `{STACK_EXHAUSTED}` here"
            else:
                msg = f"the error type `{err}` of a `@recursive` function is not an enum"
                label = "cannot hold `error.StackExhausted`"
            hfn.max_depth = 0
            self.error("T032", msg, where, label=label, secondary=[Label(attr.span, "`@recursive` here")],
                       notes=["when the stack check fails, the function returns `error.StackExhausted`"],
                       help=f"add a variant `{STACK_EXHAUSTED}` to the error enum, or return `!T` so that the "
                            "inferred error set holds it (decisions D-128)")

    def check_main(self, sym: R.Symbol) -> None:
        if not isinstance(sym, R.FnSymbol):
            self.error("T013", "`main` must be a function: `pub fn main() i32` or `pub fn main() void`",
                       sym.name_span)
            return
        hfn = sym.hfn
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if sym.is_template:
            # It has no instance to link as the entry point (decisions D-016, D-144).
            self.error("T013", "invalid `main` signature", d.name_span, label="invalid signature",
                       notes=["`main` cannot take `comptime` parameters: the program calls it once, at run time"],
                       help="use `pub fn main() i32` or `pub fn main() void` (decisions D-016)")
            return
        if hfn is None:
            return
        hfn.symbol = "main"
        hfn.is_export = True
        self.main = hfn
        ret_ok = hfn.ret == T.I32 or is_void(hfn.ret) or is_err(hfn.ret)
        if not d.is_pub or d.is_unsafe or len(d.params) != 0 or not ret_ok:
            problems = []
            if not d.is_pub:
                problems.append("`main` must be `pub`")
            if d.is_unsafe:
                problems.append("`main` cannot be `unsafe`")
            if len(d.params) != 0:
                problems.append("`main` takes no parameters in checkpoint 1")
            if not ret_ok:
                problems.append(f"`main` must return `i32` or `void`, not `{hfn.ret}`")
            self.error("T013", "invalid `main` signature", d.name_span, label="invalid signature",
                       notes=problems, help="use `pub fn main() i32` or `pub fn main() void` (decisions D-016)")

    def declare_extern(self, sym: R.ExternFnSymbol) -> None:
        if sym.hext is not None:
            return  # declared on demand by a constant (decisions D-143)
        prev = self.enter(sym.module)
        self.declare_extern_in_module(sym)
        self.leave(prev)

    def declare_extern_in_module(self, sym: R.ExternFnSymbol) -> None:
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if d not in self.top_items:
            self.check_attrs(d.attrs, ("stack_hint",))  # fns inside an `extern "c" { ... }` block
        hint = self.stack_hint_attr(d)
        params: list[T.Type] = []
        self.in_extern_sig = True  # no `f.Error` here (T015, D-124)
        for p in d.params:
            if p.is_comptime:
                self.error("T015", "`comptime` parameters are not allowed on extern fns", p.span)
            ty = self.eval_type(p.ty, None, None)
            self.check_ffi_type(ty, p.ty.span, False)
            params.append(ty)
        ret: T.Type = T.VOID
        if d.ret is not None:
            ret = self.eval_type(d.ret, None, None)
            self.check_ffi_type(ret, d.ret.span, True)
        self.in_extern_sig = False
        sym.hext = hir.HExtern(name=d.name, params=params, ret=ret, variadic=d.is_variadic,
                               span=d.span, abi="c", stack_hint=hint)

    def check_extern_names(self) -> None:
        """The C names of the program's externs (decisions D-089): externs
        of different modules naming the same C function must declare the
        same signature (T026; codegen declares it once), and none may be
        `main` while the program defines its entry point `main` (N002, as
        within one module).  Two externs of one module with the same name
        are N002 in resolve."""
        first: dict[str, R.ExternFnSymbol] = {}
        for esym in self.extern_order:
            ext = esym.hext
            if ext is None:
                continue
            if esym.name == "main" and self.main is not None:
                main_label: list[Label] = []
                entry_main = self.entry.lookup("main")
                if entry_main is not None:
                    main_label.append(Label(entry_main.name_span, "the program's `main` is defined here"))
                self.error("N002", "`main` is defined more than once: this extern fn names the C symbol `main`, "
                           "which is the program's entry point", esym.name_span,
                           label="declares the C function `main`", secondary=main_label,
                           help="an extern cannot name the program's own `main`; call a Charmi function "
                                "instead (decisions D-089)")
                continue
            prev = first.get(esym.name)
            if prev is None:
                first[esym.name] = esym
                continue
            pext = prev.hext
            assert pext is not None
            if extern_signature_error(pext) or extern_signature_error(ext):
                continue
            if same_extern_signature(pext, ext):
                continue
            where = "another module"
            if prev.module is not None:
                where = f"`{prev.module.path}`"
            self.error("T026", f"conflicting declarations of extern fn `{esym.name}`: "
                       f"`{extern_signature_text(ext)}` here, `{extern_signature_text(pext)}` in {where}",
                       esym.name_span, label="declared differently here",
                       secondary=[Label(prev.name_span, f"`{esym.name}` first declared here")],
                       help="the program links one C function per name, so every declaration of it must "
                            "have the same parameter and result types; declare it once in a `pub extern "
                            "\"c\" { ... }` block and import that module (decisions D-089)")

    def check_ffi_type(self, ty: T.Type, span: Span, is_ret: bool) -> None:
        if is_err(ty) or is_int(ty) or isinstance(ty, (T.BoolType, T.RawPtrType, T.FloatType)):
            return
        if is_ret and (is_void(ty) or is_never(ty)):
            return
        if isinstance(ty, T.StructType):
            self.error("T015", f"struct `{ty}` cannot cross the C ABI yet (needs `@repr(c)`, phase 6)", span)
            return
        help = "extern signatures may use integers, floats, `bool` and raw pointers (decisions D-028)"
        if isinstance(ty, T.FnType):
            help = "a Charmi `fn` value cannot be passed to C; `extern \"c\" fn` types arrive in phase 6 (decisions D-090)"
        elif isinstance(ty, T.SliceType) or (isinstance(ty, T.RefType) and isinstance(ty.pointee, T.ArrayType)):
            help = "pass the data pointer (`s.ptr`, a `*T`) and the length separately (decisions D-055)"
        elif isinstance(ty, T.RangeType):
            help = f"C code cannot promise the bounds of `{ty}`: use `{ty.base}` (decisions D-120)"
        self.error("T001", f"type `{ty}` is not FFI-safe", span, label="not FFI-safe", help=help)

    # -- bodies --------------------------------------------------------------

    def check_fn_body(self, sym: R.FnSymbol, need: T.EnumType | None, need_at: Span | None) -> None:
        """Check the body of ``sym`` once.  Called in source order, and
        earlier when another body needs the inferred error set ``need`` of
        ``sym`` at ``need_at`` (``try_resolve``, D-124); ``sym.body_state``
        says which bodies are being checked (a cycle through them is a
        fixpoint), ``checking_fns`` in which order (T031 notes)."""
        if sym.body_state != R.BODY_UNCHECKED:
            return
        if self.defn_checks > 0:
            saved_defn = self.defn_checks
            self.defn_checks = 0  # a real body, checked for real (D-170)
            self.check_fn_body(sym, need, need_at)
            self.defn_checks = saved_defn
            return
        if self.prechecking > 0 and not self.is_precheck_sym(sym):
            # A real body the generic pre-check needs (a real instance, an
            # inferred error set): its errors are real (decisions D-148).
            saved = self.begin_real()
            self.check_fn_body(sym, need, need_at)
            self.end_real(saved)
            return
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if sym.is_template:
            # Uninstantiated bodies are not checked; each instance's is
            # (decisions D-142) -- except that a template whose comptime
            # parameters all hold code is checked once at its definition too
            # (D-170).
            sym.body_state = R.BODY_CHECKED
            if sym.template is None and code_template_decl(d):
                self.definition_check(sym)
            return
        if sym.hfn is None:
            self.declare_fn(sym)  # needed early, by comptime code (D-143)
        hfn = sym.hfn
        if hfn is None:
            return  # its signature is being declared (a T018 cycle is reported where it is used)
        if d.body is None:  # parser recovery: a body-less fn (reported)
            sym.body_state = R.BODY_CHECKED
            if sym.error_set is not None and sym.error_set.error_set is not None:
                sym.error_set.error_set.has_error = True
            return
        sym.body_state = R.BODY_CHECKING
        sym.body_deferred = False  # needed now (a comptime call, an inferred error set): compiled too (D-161)
        self.body_serial += 1
        self.checking_fns.append(sym)
        self.checking_serials.append(self.body_serial)
        self.checking_needs.append(need)
        self.checking_needed_at.append(need_at)
        errors_before = self.diags.error_count()
        prev = self.enter(sym.module)
        saved_inits = self.const_inits
        self.const_inits = 0  # a body may name inferred error sets
        bc = BodyChecker(self, sym, hfn, sym.owner)
        if sym.env is not None:
            bc.scope = R.LocalScope(sym.env)  # a constructed type's bindings (D-146)
        bc.precheck = sym.precheck
        for _bname, bcv in sym.comptime_binds:
            if sym.precheck and bcv.kind == "type" and T.constraint_of(bcv.type_value) is not None:
                bc.defn_check = True  # a constrained generic's definition check (phase 4g, D-196)
        if sym.precheck and len(self.binding_owner) > 0:
            bc.record_key = self.binding_owner[-1]  # D-199
        elif not self.is_precheck_sym(sym):
            bc.lookup_key = binding_key(sym)
        # The body of a comptime-only function is comptime code: its
        # parameters and locals have values when it is evaluated (D-137).
        bc.ct_all = sym.comptime_only
        bc.late_ct = sym.comptime_only and sym.template is None and not sym.precheck
        first_item = len(self.diags.items)
        member_notes: list[str] = []
        if (sym.lazy and sym.template is None and not sym.precheck
                and isinstance(sym.owner, (T.StructType, T.EnumType))):
            # An error in a member of a constructed type names the type
            # and where it was made (decisions D-150); the closures of its
            # body copy the notes for the CIR checkers.
            member_notes = [self.member_note(sym.qual_name, sym.owner, sym.first_use)]
            for note in sym.first_use_notes:
                member_notes.append(note)
            hfn.instance_notes = list(member_notes)
        hfn.body = bc.check_fn_body(d.body)
        hfn.unavailable_linear = bc.unavailable_linear  # the pre-check's `@compile_error` (D-159)
        hfn.defn_partial = bc.defn_partial  # a `comptime if` left to the instances (D-196)
        if len(member_notes) > 0:
            note_instance_errors(self.diags, first_item, member_notes)
        self.const_inits = saved_inits
        self.leave(prev)
        self.checking_fns.pop()
        self.checking_serials.pop()
        self.checking_needs.pop()
        self.checking_needed_at.pop()
        sym.body_state = R.BODY_CHECKED
        if (sym.comptime_only and hfn.body is not None and self.diags.error_count() == errors_before
                and not hfn.unavailable_linear):
            # Never lowered, so its linearity and borrows are checked here (D-144).
            self.check_comptime_code(hfn, False)
        if self.diags.error_count() > errors_before:
            sym.body_errors = True  # a comptime call of it stops silently (D-143)
        es = sym.error_set
        if isinstance(es, T.EnumType) and es.error_set is not None and self.diags.error_count() > errors_before:
            es.error_set.has_error = True

    # -- comptime evaluation (phase 4a, decisions D-135..D-143) --------------

    def comptime_eval(self, e: ast.Expr, expected: T.Type | None, owner: T.Type | None,
                      scope: R.LocalScope | None, site: Span, label: str, hint: T.Type | None = None,
                      see_topics: bool = False) -> "CtResult":
        """The one entry point of a comptime-required position (spec 6.1
        "must be comptime", decisions D-143): ``e`` is checked by a full
        ``BodyChecker`` in a comptime context (``scope``'s locals are
        run-time values, C008; its constants are fine), coerced to
        ``expected`` (else checked with ``hint``, an integer constant staying
        ``comptime_int``), then evaluated; ``site`` / ``label`` label every
        error of the evaluation.  ``see_topics``: a type written in a body
        sees that body's pipelines (D-134)."""
        bc = BodyChecker(self, None, None, owner)
        bc.scope = R.LocalScope(scope)
        if see_topics:
            bc.see_type_topics()
        bc.ct_floor = bc.scope
        bc.ct_topic_base = len(bc.topics)
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        if expected is not None:
            h = bc.expr_to(e, expected)
        else:
            h = bc.operand_value(e, hint)
        return self.finish_comptime(h, first, errors_before, site, label)

    def finish_comptime(self, h: hir.HExpr, first: int, errors_before: int, site: Span,
                        label: str) -> "CtResult":
        """Evaluate the checked comptime expression ``h`` (one top-level
        evaluation, spec 6.1) unless checking it reported errors: then the
        result fails, except that an integer whose only errors are no-panic
        obligations of check-time folding (P002-P004, D-044, D-114) gets the
        placeholder 0.  A literal needs no interpreter.  The value is frozen
        (decisions D-140) so it may leave the evaluation."""
        if self.defn_checks > 0:
            # A template's definition check: its code parameters have no
            # values, so nothing is evaluated (D-170).
            return CtResult(False, ERR, None)
        self.evaluations.append(site)
        if is_err(h.ty):
            self.comptime_failed(first)
            return CtResult(False, ERR, None)
        if hir_has_error(h):
            # A part failed where it was written, already reported (a
            # constant that failed, `Field { ty: A }`): no value, silently
            # (decisions D-143, D-153).
            return CtResult(False, ERR, None)
        if self.diags.error_count() > errors_before:
            if obligations_only(self.diags, first) and (is_int(h.ty) or is_comptime_int(h.ty)
                                                        or isinstance(h.ty, T.RangeType)):
                return CtResult(True, h.ty, 0, True)
            self.comptime_failed(first)
            return CtResult(False, ERR, None)
        found, lit = literal_value(h)
        if found:
            return CtResult(True, h.ty, lit)
        hit = self.memo_hit(h)
        if hit is not None:
            return CtResult(True, h.ty, CT.copy_value(hit))
        if T.is_linear(h.ty):
            self.error("C001", f"a compile-time value cannot have the linear type `{h.ty}`", site,
                       label=label,
                       help="comptime code may not create linear values; naming a linear type is fine (spec 6.1, "
                            "decisions D-136)")
            return CtResult(False, ERR, None)
        if not self.check_comptime_code(self.comptime_unit(h, site), True):
            return CtResult(False, ERR, None)  # linearity or borrow errors (D-144)
        unknown = self.prechecking > 0 and has_opaque(h)
        if unknown:
            # What the pre-check (or a definition check) does not know
            # cannot be evaluated: an artefact, never a real error (D-199).
            self.diags.artefact_depth += 1
        v = self.run_comptime(h, site, label)
        if unknown:
            self.diags.artefact_depth -= 1
        if v is None:
            self.comptime_failed(first)
            return CtResult(False, ERR, None)
        fr = CT.Freezer(self.diags, site, label)
        frozen = fr.run(v, h.ty)
        if fr.failed:
            return CtResult(False, ERR, None)
        return CtResult(True, h.ty, frozen)

    def memo_hit(self, h: hir.HExpr) -> object:
        """The memoized value of a call of a function returning `type`
        whose arguments are all literals (``List(u8)`` in a type position):
        looked up without running the interpreter (a memo hit costs no
        quota and nothing else, decisions D-146); None if not memoized yet."""
        if not isinstance(h, hir.HCall) or not isinstance(h.func, hir.HFunction):
            return None
        sym = self.hfn_syms.get(h.func)
        if sym is None or not sym.memoized:
            return None
        parts: list[str] = []
        i = 0
        while i < len(h.args) and i < len(h.func.params):
            found, lit = literal_value(h.args[i])
            if not found:
                return None
            parts.append(CT.canonical_text(lit, h.func.params[i].ty, self.type_keys))
            i += 1
        entry = self.memo.get((h.func, ",".join(parts)))
        if entry is None or entry.state != CT.MEMO_DONE:
            return None
        return entry.value

    def comptime_unit(self, h: hir.HExpr, site: Span) -> hir.HFunction:
        """A top-level evaluation as a function without parameters that
        returns its value, for the linearity and borrow checkers (D-144):
        its body is ``h`` itself when ``h`` is a block (whose locals stay
        alive until the result is frozen, D-140)."""
        body = h
        if not isinstance(body, hir.HBlock):
            body = hir.HBlock(h.ty, h.span, [], h, h.span, False)
        return hir.HFunction(name="<comptime>", symbol="<comptime>", params=[], ret=h.ty, body=body, span=site)

    def check_comptime_code(self, hfn: hir.HFunction, frozen_result: bool) -> bool:
        """The linearity and borrow rules hold in comptime code too (spec 4,
        7.1; decisions D-144): ``hfn`` -- a comptime-only function's body, or
        a top-level evaluation (``frozen_result``, ``comptime_unit``) -- is
        lowered for the CIR checkers only and checked now, before it is
        evaluated.  False after an error (reported)."""
        from . import borrow as BW
        from . import linearity as LN
        from . import lower as LW
        errors_before = self.diags.error_count()
        fn = LW.lower_for_checks(hfn, frozen_result)
        LN.check_function(fn, self.diags)
        BW.check_function(fn, self.diags)
        return self.diags.error_count() == errors_before

    def run_comptime(self, h: hir.HExpr, site: Span, label: str) -> object:
        """One top-level evaluation of ``h`` by the interpreter: its value,
        or None after an error (reported)."""
        ev = CT.Evaluator(self, self.diags, site, label)
        qs = self.quota_state
        self.quota_state = None
        if qs is None:
            return ev.run(h)
        # A macro call being expanded: the quota its root expansion shares
        # (phase 4f, decisions D-186).
        ev.quota = qs.quota
        ev.branches = qs.branches
        try:
            return ev.run(h)
        finally:
            qs.quota = ev.quota
            qs.branches = ev.branches

    def comptime_failed(self, first: int) -> None:
        """An evaluation failed: when only no-panic obligations were
        reported (lowering would still run, D-044), the HIR that holds the
        failed value cannot be lowered."""
        if obligations_only(self.diags, first):
            self.lowerable = False

    def comptime_body(self, fn: object, span: Span) -> hir.HBlock | None:
        """The body of ``fn`` for a comptime call (the interpreter's host
        interface): checked on demand (decisions D-143); None -- the call
        stops silently -- when its body had errors, or after T018 for a
        function whose body is being checked (a comptime block calling the
        function that encloses it)."""
        assert isinstance(fn, hir.HFunction)
        sym = self.hfn_syms.get(fn)
        if sym is None:
            return fn.body  # a closure's call function: checked with its literal
        if sym.body_errors:
            return None
        if sym.body_state == R.BODY_CHECKING:
            key = ("T018", sym.qual_name, span.start)
            if key not in self.set_errors_reported:
                self.set_errors_reported.add(key)
                self.error("T018", f"`{sym.qual_name}` is called at compile time while its body is being checked",
                           span, label="cyclic comptime call",
                           secondary=[Label(sym.name_span, f"`{sym.qual_name}` defined here")],
                           help="comptime code can only call a function whose body is complete; move the comptime "
                                "code out of it (decisions D-143)")
            return None
        if sym.body_state == R.BODY_UNCHECKED:
            self.check_fn_body(sym, None, None)
        if sym.body_errors:
            return None
        return fn.body

    def comptime_set_variant(self, ty: T.Type, name: str, span: Span | None) -> int:
        """The index of the variant ``name`` of the inferred error set
        ``ty`` (resolved on demand), or -1 after an error."""
        if isinstance(ty, T.EnumType):
            if T.is_unresolved_error_set(ty) and not self.ensure_error_set(ty, span, False):
                return -1  # T031 reported
            k = ty.variant_index(name)
            if k is not None:
                return k
        self.error("C008", f"the variant `{name}` of `{ty}` is not known at compile time", span,
                   label="not known yet", help="its error set is still being inferred (decisions D-124)")
        return -1

    def eval_comptime_item(self, item: ast.ComptimeItem) -> None:
        """A module-level ``comptime { ... }`` (spec 6.1): one top-level
        evaluation, of type ``void`` (T001 otherwise; D-137)."""
        bc = BodyChecker(self, None, None, None)
        bc.ct_floor = bc.scope
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = bc.check_block(item.body, None)
        if not is_err(h.ty) and not is_void(h.ty) and not is_never(h.ty):
            self.error("T001", f"a module-level `comptime` block must have type `void`, found `{h.ty}`",
                       item.body.span, label="has a value",
                       help="its value would be lost; use a `const` to keep a computed value (decisions D-137)")
            return
        self.finish_comptime(h, first, errors_before, item.span, "evaluated at compile time here")

    def const_value_hir(self, cv: R.ConstValue, span: Span) -> hir.HExpr:
        """The HIR of a use of a constant of kind "value" (decisions D-140):
        an aggregate is a place in its read-only static data (one global per
        constant, ``ConstValue.static_obj``), anything else -- or an
        aggregate holding a function value -- rebuilt as literals."""
        ty = cv.ty
        assert ty is not None
        if cv.value is None and self.defn_checks > 0:
            # A code parameter of a template's definition check: a comptime
            # value of type `ty` that is not known, so the code using it is
            # checked but not evaluated (`[]Tokens`, `?Ast(.Expr)`; D-170,
            # D-179).
            return hir.HOpaque(ty, span)
        if CT.is_aggregate(ty) and not CT.has_fn_value(cv.value):
            if cv.static_obj is None:
                cv.static_obj = CT.static_object(ty, cv.value)
            return hir.HDeref(ty, span, hir.HStatic(T.RefType(ty, False), span, cv.static_obj))
        return self.value_hir(cv.value, ty, span)

    def value_hir(self, v: object, ty: T.Type, span: Span) -> hir.HExpr:
        """Run-time HIR for a frozen comptime value (``comptime.to_hir``);
        T015 when a reference or slice in it points to data holding a
        function value, which static data cannot hold yet (D-140)."""
        if CT.fn_in_static(v):
            self.report_once("T015", f"a compile-time `{ty}` pointing to data that holds a function value cannot be "
                             "used at run time yet", span, label="function values in static data",
                             help="static data computed at compile time cannot hold function values yet; build "
                                  "the table at run time, or keep it in comptime code (decisions D-140)")
            return hir.HVoidLit(ERR, span)
        return CT.to_hir(v, ty, span, False)

    def check_comptime_param_type(self, ty: T.Type, span: Span) -> bool:
        """The types a comptime parameter may have in phase 4a (decisions
        D-142): integers, ``bool``, floats, ``void``, aggregates, shared
        references and slices of those, and ``fn`` types; T001 for a
        ``&mut`` or raw pointer inside."""
        why = comptime_param_problem(ty, set())
        if why == "":
            return True
        self.report_once("T001", f"a comptime parameter cannot have the type `{ty}`: it holds {why}", span,
                         label="not a comptime parameter type",
                         help="comptime arguments are frozen values: integers, bools, floats, aggregates, shared "
                              "references and slices of them, and functions (decisions D-142)")
        return False

    def instantiate(self, sym: R.FnSymbol, binds: list[tuple[str, R.ConstValue]], canon: str, display: str,
                    call_span: Span, link_text: str = "", arg_spans: dict[str, Span] | None = None,
                    short: str = "", body: bool = True) -> R.FnSymbol | None:
        """The instance of the template ``sym`` for comptime arguments with
        the canonical text ``canon`` (spec 6.1 rule 1, decisions D-142,
        D-147): memoized by (template, values) -- types by ``types.py``
        equality -- ; a new one gets its signature and body checked now, each
        comptime parameter a constant, and its link name from ``link_text``
        (``charmi.max(i32)``; ``#k`` when another instance spells alike).
        C002 when the chain of instantiations would exceed
        ``MAX_INSTANCE_DEPTH``.  Without ``body`` (a call in the generic
        pre-check with a ``ParamType`` argument, decisions D-148) only the
        signature is declared: the callee's body is not the caller's
        pre-check."""
        key = R.link_name(sym) + "(" + canon + ")"
        found = self.instances.get(key)
        if found is not None:
            if found.hfn is None and not self.ensure_declared(found, call_span):
                return None  # T018: its signature needs this call (D-143, D-144)
            if found.body_deferred and self.prechecking == 0 and body:
                self.check_deferred_instance(found, call_span)
            return found
        if len(self.instantiating) >= MAX_INSTANCE_DEPTH:
            self.depth_error(display, call_span)
            return None
        inst = R.FnSymbol(sym.name, sym.name_span, sym.decl, sym.owner, display)
        inst.module = sym.module
        inst.is_pub = sym.is_pub
        inst.pub_package = sym.pub_package
        inst.template = sym
        inst.env = sym.env
        inst.comptime_binds = binds
        inst.first_call = call_span
        inst.instance_text = display
        inst.short_text = short
        inst.link_suffix = CT.link_suffix(canon)
        if arg_spans is not None:
            inst.arg_spans = arg_spans
        base = R.link_name(sym) + "(" + CT.link_suffix(link_text) + ")"
        inst.link_symbol = base + self.spelling_suffix(self.link_owners, base, key)
        inst.precheck = self.precheck_only_fn(inst)
        self.instances[key] = inst
        self.instance_order.append(inst)
        first = len(self.diags.items)
        self.instantiating.append((display, call_span))
        self.declare_fn(inst)
        if inst.hfn is not None and not body:
            inst.body_state = R.BODY_CHECKED  # signature only (D-148)
        elif inst.hfn is not None and self.prechecking > 0 and not inst.precheck:
            # A real instance only the generic pre-check calls: its body
            # waits for a real use (D-161).
            inst.body_deferred = True
        elif inst.hfn is not None:
            inst.hfn.instance_notes = self.instance_chain_notes()
            self.check_fn_body(inst, None, None)
        self.instantiating.pop()
        if not inst.precheck:
            self.note_instance(inst, first)  # a pre-check's errors become C003 or are dropped (D-148)
        return inst

    def check_deferred_instance(self, inst: R.FnSymbol, call_span: Span) -> None:
        """The first real use of an instance the generic pre-check made
        (``body_deferred``, D-161): its body is checked now, with the notes
        of this call."""
        inst.body_deferred = False
        if inst.body_state != R.BODY_UNCHECKED or inst.hfn is None:
            return
        inst.first_call = call_span
        first = len(self.diags.items)
        self.instantiating.append((inst.instance_text, call_span))
        inst.hfn.instance_notes = self.instance_chain_notes()
        self.check_fn_body(inst, None, None)
        self.instantiating.pop()
        self.note_instance(inst, first)

    def dyn_callable(self, sym: R.FnSymbol) -> bool:
        """A type constructor whose parameters are all comptime and whose
        parameters' types name no parameter: comptime code may call it with
        arguments it computes, choosing the instance when it runs
        (``hir.HDynCall``, decisions D-153)."""
        d = sym.decl
        if not isinstance(d, ast.FnDecl) or not returns_type(d) or len(d.params) == 0:
            return False
        names: set[str] = set()
        for p in d.params:
            names.add(p.name)
        for p in d.params:
            if not p.is_comptime:
                return False
            stack: list[ast.Expr] = [p.ty]
            while len(stack) > 0:
                cur = stack.pop()
                if isinstance(cur, ast.Name) and cur.ident in names:
                    return False
                for c in ast_children(cur):
                    stack.append(c)
        return True

    def dyn_instance(self, func_sym: object, vals: list, ptys: list, span: Span) -> hir.HFunction | None:
        """The interpreter's request (``hir.HDynCall``, decisions D-153):
        the instance of the type constructor ``func_sym`` for the comptime
        argument values ``vals`` (of the parameter types ``ptys``), made and
        checked now if new, exactly as a call checked with those arguments
        would make it; None after an error (reported)."""
        sym = func_sym
        assert isinstance(sym, R.FnSymbol)
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        binds: list[tuple[str, R.ConstValue]] = []
        canon: list[str] = []
        shown: list[str] = []
        values: list[str] = []
        links: list[str] = []
        arg_spans: dict[str, Span] = {}
        k = 0
        for p in d.params:
            pty = ptys[k]
            fr = CT.Freezer(self.diags, span, f"the comptime argument `{p.name}`")
            frozen = fr.run(vals[k], pty)
            k += 1
            if fr.failed:
                return None
            cv = result_const(CtResult(True, pty, frozen))
            if (cv.kind == "type" and cv.type_value is not None
                    and T.type_parts(cv.type_value, T.MAX_TYPE_PARTS) > T.MAX_TYPE_PARTS):
                self.type_too_large(cv.type_value, span)
                return None
            cv.is_param = True
            prev = self.enter(sym.module)
            _pty, cons = self.comptime_param_type(p.ty, sym.owner, R.LocalScope(sym.env))
            self.leave(prev)
            if cons is not None and cv.kind == "type" and cv.type_value is not None:
                # A constrained parameter of a call comptime code makes with
                # a type it computes: C005 at the call (phase 4g, D-199).
                if not self.require_satisfies(cv.type_value, cons, span, f"the argument of `{p.name}`"):
                    return None
                cv.constraint = cons
            binds.append((p.name, cv))
            arg_spans[p.name] = span
            canon.append(CT.canonical_text(frozen, pty, self.type_keys))
            arg_text = CT.clip_text(CT.display_text(frozen, pty), CT.MAX_ARG_TEXT)
            shown.append(p.name + " = " + arg_text)
            values.append(arg_text)
            links.append(CT.link_arg_text(frozen, pty))
        display = sym.qual_name + "(" + ", ".join(shown) + ")"
        short = sym.qual_name + "(" + ", ".join(values) + ")"
        inst = self.instantiate(sym, binds, ",".join(canon), display, span, ",".join(links), arg_spans, short)
        if inst is None or inst.hfn is None:
            return None
        return inst.hfn

    def spelling_suffix(self, owners: dict[str, list[str]], text: str, key: str) -> str:
        """"" for the first key spelling ``text``, else ``#k``: the k-th
        other key that spells it, in creation order (decisions D-147)."""
        keys = owners.get(text)
        if keys is None:
            keys = []
            owners[text] = keys
        k = 0
        while k < len(keys):
            if keys[k] == key:
                break
            k += 1
        if k == len(keys):
            keys.append(key)
        if k == 0:
            return ""
        return "#" + str(k)

    def depth_error(self, display: str, call_span: Span) -> None:
        """C002: the chain of instantiations and type-constructor calls
        (decisions D-142, D-147) would exceed ``MAX_INSTANCE_DEPTH``."""
        notes: list[str] = []
        k = 0
        n = len(self.instantiating)
        while k < n:
            if k == 3 and n > 6:
                notes.append(f"... {n - 6} more instantiations")
                k = n - 3
                continue
            text, at = self.instantiating[k]
            notes.append(f"`{text}` instantiated at {at.file.path}:{at.line}:{at.col}")
            k += 1
        self.error("C002", f"instantiating `{display}` exceeds the limit of {MAX_INSTANCE_DEPTH} nested "
                   "instantiations", call_span, label="one instantiation too many", notes=notes,
                   help="checking an instance (or evaluating a type constructor) created another one, and so on; "
                        "make the recursion end at a comptime argument the chain reaches (decisions D-142, D-147)")

    def member_note(self, qual_name: str, owner: T.Type, used_at: Span | None = None) -> str:
        """"in `List(u8).push`, a member of `List(u8)`, made at ..." (D-150),
        "..., first used at ..." for a fn that was used (phase 4c, D-157)."""
        where = ""
        if isinstance(owner, (T.StructType, T.EnumType)):
            at = self.made_at.get(owner.uid)
            if at is not None:
                where = f", made at {at.file.path}:{at.line}:{at.col}"
        if used_at is not None:
            where = where + f", first used at {used_at.file.path}:{used_at.line}:{used_at.col}"
        return f"in `{qual_name}`, a member of `{owner}`{where}"

    def instance_note(self, text: str, at: Span | None) -> str:
        where = ""
        if at is not None:
            where = f", first instantiated at {at.file.path}:{at.line}:{at.col}"
        return f"in the instance `{text}`{where}"

    def instance_chain_notes(self) -> list[str]:
        """The notes of an error found later (by the CIR checkers) in the
        instance being checked now: it and the instances whose checking made
        it, innermost first, at most ``MAX_INSTANCE_NOTES`` (D-150)."""
        out: list[str] = []
        i = len(self.instantiating) - 1
        while i >= 0 and len(out) <= MAX_INSTANCE_NOTES:
            # One more than shown: ``note_instance_errors`` then writes
            # "... in more instances" (D-150).
            text, at = self.instantiating[i]
            out.append(self.instance_note(text, at))
            i -= 1
        return out

    def note_instance(self, inst: R.FnSymbol, first: int) -> None:
        """Errors reported while ``inst``'s signature or body was checked get
        a note naming the instance and its first call site (D-142); nested
        instantiations add their notes as they finish, so the chain reads
        innermost first (at most ``MAX_INSTANCE_NOTES``), and an error equal
        to one of another instance is reported once with a count (D-150)."""
        note_instance_errors(self.diags, first, [self.instance_note(inst.instance_text, inst.first_call)])

    # -- memoized comptime calls and constructed types (phase 4b, D-146) -----

    def memoized(self, func: object) -> bool:
        """The interpreter's question: comptime calls of ``func`` are
        memoized (its result type holds `type`, decisions D-146)."""
        sym = self.hfn_syms.get(func)
        return sym is not None and sym.memoized

    def memo_entry(self, func: object, args: list, span: Span) -> "CT.MemoEntry | None":
        """The memo entry of a comptime call of ``func`` with ``args`` (made
        if new); None after C002 (too deep a chain of type constructors)."""
        assert isinstance(func, hir.HFunction)
        sym = self.hfn_syms[func]
        parts: list[str] = []
        i = 0
        while i < len(func.params) and i < len(args):
            a = args[i]
            if isinstance(a, CT.VType) and T.type_parts(a.ty, T.MAX_TYPE_PARTS) > T.MAX_TYPE_PARTS:
                self.type_too_large(a.ty, span)  # D-153
                return None
            parts.append(CT.canonical_text(a, func.params[i].ty, self.type_keys))
            i += 1
        key = ",".join(parts)
        mk = (func, key)
        entry = self.memo.get(mk)
        if entry is not None:
            return entry
        display = self.memo_display(sym, func, args)
        if len(self.instantiating) >= MAX_INSTANCE_DEPTH:
            self.depth_error(display, span)
            return None
        name_key = func.symbol + "(" + key + ")"
        display = display + self.spelling_suffix(self.type_owners, display, name_key)
        entry = CT.MemoEntry(display, span)
        entry.precheck_only = self.precheck_only_fn(sym)
        text = sym.instance_text
        if text == "":
            text = display
        entry.note = self.instance_note(text, span)  # for the errors of its evaluation (D-150)
        entry.has_result = sym.result_expr
        entry.made = sym.types_made
        entry.arg_spans = sym.arg_spans  # where its type arguments are written (C010, D-149)
        self.memo[mk] = entry
        return entry

    def memo_display(self, sym: R.FnSymbol, func: hir.HFunction, args: list) -> str:
        """How the types a memoized call makes are named: the call, with its
        arguments as values (``Pair(i32, u8)``, ``Vec(u8, 4)``; decisions
        D-146 (a))."""
        parts: list[str] = []
        name = sym.qual_name
        d = sym.decl
        if sym.template is not None and isinstance(d, ast.FnDecl):
            name = sym.template.qual_name
            k = 0
            r = 0
            for p in d.params:
                if p.is_comptime:
                    if k < len(sym.comptime_binds):
                        parts.append(CT.clip_text(self.const_display(sym.comptime_binds[k][1]), CT.MAX_ARG_TEXT))
                    k += 1
                else:
                    if r < len(args) and r < len(func.params):
                        parts.append(CT.clip_text(CT.display_text(args[r], func.params[r].ty), CT.MAX_ARG_TEXT))
                    r += 1
        else:
            i = 0
            while i < len(args) and i < len(func.params):
                parts.append(CT.clip_text(CT.display_text(args[i], func.params[i].ty), CT.MAX_ARG_TEXT))
                i += 1
        return name + "(" + ", ".join(parts) + ")"

    def const_display(self, cv: R.ConstValue) -> str:
        if cv.kind == "type" and cv.type_value is not None:
            return str(cv.type_value)
        if cv.kind == "int":
            return str(cv.int_value)
        if cv.kind == "bool":
            return "true" if cv.bool_value else "false"
        if cv.kind == "float":
            return repr(cv.float_value)
        if cv.kind == "value" and cv.ty is not None:
            return CT.display_text(cv.value, cv.ty)
        return "?"

    def memo_start(self, entry: "CT.MemoEntry") -> None:
        entry.started = True
        assert entry.span is not None
        self.instantiating.append((entry.display, entry.span))
        self.memo_depth += 1
        entry.saved_precheck = -1
        if self.prechecking > 0 and not entry.precheck_only:
            # A real type constructor's evaluation (decisions D-148).
            entry.saved_precheck = self.begin_real()
        entry.first_diag = len(self.diags.items)

    def memo_finish(self, entry: "CT.MemoEntry", v: object, ret: T.Type) -> bool:
        """The memoized call ended with ``v`` (None: it failed, reported).
        The value is frozen so every later call shares it; False if that
        failed."""
        ok = v is not None
        if ok:
            assert entry.span is not None
            fr = CT.Freezer(self.diags, entry.span, f"the result of `{entry.display}`")
            frozen = fr.run(v, ret)
            if fr.failed:
                ok = False
            else:
                entry.value = frozen
        entry.state = CT.MEMO_DONE if ok else CT.MEMO_FAILED
        if entry.started:
            if not entry.precheck_only and entry.note != "":
                # The errors of the constructor's evaluation (its `struct`'s
                # fields, ...) are an instance's (decisions D-150).
                note_instance_errors(self.diags, entry.first_diag, [entry.note])
            if entry.saved_precheck >= 0:
                self.end_real(entry.saved_precheck)
                entry.saved_precheck = -1
            self.instantiating.pop()
            self.memo_depth -= 1
            if self.memo_depth == 0:
                self.check_pending_types()
        return ok

    def frozen_const(self, v: object, ty: T.Type, site: Span) -> R.ConstValue:
        """A comptime local's value as a constant of a constructed type's
        body (decisions D-146)."""
        if isinstance(v, CT.VType):
            return R.ConstValue("type", T.TYPE, type_value=v.ty)
        if isinstance(v, bool):
            return R.ConstValue("bool", T.BOOL, bool_value=v)
        if is_int_value(v):
            assert isinstance(v, int)
            return R.ConstValue("int", ty, int_value=v)
        if isinstance(v, float):
            return R.ConstValue("float", ty, float_value=v)
        fr = CT.Freezer(self.diags, site, "a local of the type constructor, used by the type it makes")
        frozen = fr.run(v, ty)
        if fr.failed:
            return R.ConstValue("error", ERR)
        return R.ConstValue("value", ty, value=frozen)

    def make_nominal(self, e: hir.HTypeExpr, binds: list, entry: "CT.MemoEntry | None") -> T.Type | None:
        """Evaluate a ``struct`` / ``enum`` expression (decisions D-145,
        D-146): a new nominal type each time.  Its body sees the static scope
        where it is written plus the values of the comptime locals there
        (``binds``; a local without one is "runtime", C008 where used).  In a
        memoized call (a type constructor) the first type made is named like
        the call (``Pair(i32, u8)``) and is the call's result under
        construction; others get ``.struct#k`` / ``.enum#k``."""
        static = e.scope
        assert static is None or isinstance(static, R.LocalScope)
        env = R.LocalScope(static)
        for local in e.locals:
            cv = R.ConstValue("runtime", local.ty)
            cv.decl_span = local.span
            env.define(R.hkey(local.name, local.hygiene), cv)  # its scope key (D-185)
        for local, v in binds:
            env.define(R.hkey(local.name, local.hygiene), self.frozen_const(v, local.ty, e.span))
        node = e.node
        kind = "struct"
        if isinstance(node, ast.EnumType):
            kind = "enum"
        elif isinstance(node, ast.InterfaceType):
            kind = "interface"
        part_of = entry
        if entry is not None:
            # The k-th type a call made (counting those its instance's
            # check made first) is `F(u8).struct#k`, except the one its
            # result expression makes -- the first one when the body has
            # none --, which is named after the call and is its type under
            # construction (D-146 (a), (d)).
            entry.made += 1
            if entry.partial is None and (e.result or not entry.has_result):
                name = entry.display
            else:
                name = entry.display + "." + kind + "#" + str(entry.made)
                part_of = None
        else:
            name = "{" + kind + "@" + span_place(e.span) + "}"
            if len(self.checking_fns) > 0:
                csym = self.checking_fns[-1]
                if csym.memoized and csym.template is not None and csym.short_text != "":
                    # A constant of a type constructor's body (D-146 (a)).
                    csym.types_made += 1
                    name = csym.short_text + "." + kind + "#" + str(csym.types_made)
        precheck_only = False
        for _local, v in binds:
            if isinstance(v, CT.VType) and T.contains_param(v.ty):
                precheck_only = True
        if self.scope_holds_param(env):
            precheck_only = True
        module = e.module
        assert isinstance(module, R.ModuleScope)
        prev = self.enter(module)
        if isinstance(node, ast.InterfaceType):
            it = self.create_interface(node, name, module, env, e.exported, e.package_exported, e.span, None,
                                       part_of)
            self.leave(prev)
            return it
        if isinstance(node, ast.StructType):
            t: T.Type = self.create_struct(node, name, module, env, e.exported, e.package_exported, e.span,
                                           part_of, precheck_only)
        else:
            assert isinstance(node, ast.EnumType)
            t = self.create_enum(node, name, module, env, e.exported, e.package_exported, e.span,
                                 part_of, precheck_only)
        self.leave(prev)
        self.constructed.append(t)
        if entry is not None and entry.span is not None:
            assert isinstance(t, (T.StructType, T.EnumType))
            self.made_at[t.uid] = entry.span
            self.made_arg_spans[t.uid] = entry.arg_spans
        if self.sizes_checked and not precheck_only:
            self.pending_types.append(t)
            if self.memo_depth == 0:
                self.check_pending_types()
        return t

    def scope_holds_param(self, scope: R.LocalScope | None) -> bool:
        """A type parameter of the generic pre-check is bound in ``scope``
        (its types are pre-check only, D-148)."""
        sc = scope
        while sc is not None:
            for _name, entry in sc.names.items():
                if isinstance(entry, R.ConstValue):
                    if entry.kind == "opaque":
                        return True
                    if entry.kind == "type" and entry.type_value is not None and T.contains_param(entry.type_value):
                        return True
            sc = sc.parent
        return False

    def check_pending_types(self) -> None:
        """T019 and T021 for the types constructed after step 2, once no
        type constructor runs (a type under construction has no layout yet;
        decisions D-146 (d))."""
        pending = self.pending_types
        self.pending_types = []
        for t in pending:
            assert isinstance(t, (T.StructType, T.EnumType))
            path: list[tuple[T.Type, Member]] = []
            visited: set[int] = set()
            if self.find_cycle(t, t, visited, path):
                notes = []
                for owner, f in path:
                    notes.append(f"`{owner}.{f.name}` stores `{f.ty}` by value")
                first_field = path[0][1]
                span = first_field.span if first_field.span is not None else t.span
                self.has_recursive_struct = True
                self.layout_ready = False
                what = "enum" if isinstance(t, T.EnumType) else "struct"
                self.error("T019", f"recursive {what} `{t}` has infinite size", span,
                           label="recursive without indirection", notes=notes,
                           help="store the recursive part behind a pointer (`?*T`, decisions D-146)")
                continue
            if self.layout_ready:
                self.check_type_size(t, t.span)

    # -- inferred error sets (phase 3c, decisions D-124) ---------------------

    def has_inferred_set(self, sym: R.FnSymbol) -> bool:
        """``sym`` is declared with a return type ``!T``."""
        d = sym.decl
        if not isinstance(d, ast.FnDecl) or d.ret is None:
            return False
        ret = unparen(d.ret)
        return isinstance(ret, ast.ErrorUnionType) and ret.error is None

    def get_error_set(self, sym: R.FnSymbol) -> T.EnumType:
        """The inferred error set ``f.Error`` of ``sym`` (which returns
        ``!T``), made on first use: by its signature, or by a signature or
        body naming ``f.Error`` before it.  Nameable wherever the function
        is; any module may match it by value (like ``E!T``)."""
        es = sym.error_set
        if isinstance(es, T.EnumType):
            return es
        d = sym.decl
        span = sym.name_span
        if isinstance(d, ast.FnDecl) and d.ret is not None:
            span = d.ret.span
        exported = sym.is_pub
        package_exported = sym.is_pub or sym.pub_package
        owner = sym.owner
        if isinstance(owner, (T.StructType, T.EnumType)):
            exported = exported and owner.exported
            package_exported = package_exported and owner.package_exported
        name = sym.qual_name
        if sym.short_text != "":
            name = sym.short_text  # an instance's set is `max(i32).Error` (phase 4b, D-147)
        et = T.EnumType(name=name + ".Error", span=span, module=sym.module, pub_destructure=True,
                        exported=exported, package_exported=package_exported, tag_type=T.U8)
        et.error_set = T.ErrorSetInfo(sym, name)
        sym.error_set = et
        self.error_sets.append(et)
        self.enums.append(et)
        return et

    def inferred_result_type(self, sym: R.FnSymbol, e: ast.ErrorUnionType, owner: T.Type | None,
                             scope: R.LocalScope | None = None) -> T.Type:
        """The return type ``!T`` of ``sym``: ``Result(T, f.Error)``
        (``scope``: an instance's comptime parameters, phase 4b)."""
        ok = self.eval_type(e.ok, owner, scope)
        if is_err(ok):
            return ERR
        if is_never(ok):
            self.error("T015", "`never` cannot be the success type of an error union", e.span,
                       label="no value of type `never` exists")
            return ERR
        return self.result_of(ok, self.get_error_set(sym))

    def path_fn_symbol(self, e: ast.Expr, owner: T.Type | None, scope: R.LocalScope | None) -> R.FnSymbol | None:
        """The function a path names (``parse``, ``util.parse``,
        ``Parser.next``, ``Self.next``), or None: the base of an
        ``f.Error`` type (D-124).  A local value of that name shadows it."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            if scope is not None and scope_entry(scope, e.ident, e.hygiene) is not None:
                return None
            if self.sig_params is not None and e.ident in self.sig_params:
                return None
            sym = self.lookup_name(e.ident, None, e.hygiene)
            if isinstance(sym, R.FnSymbol):
                return sym
            return None
        if isinstance(e, ast.Field):
            isym = self.import_of(e.base, scope)
            if isym is not None:
                msym = self.module_member(isym, e.name, e.name_span)
                if isinstance(msym, R.FnSymbol):
                    return msym
                return None
            base = self.type_path(e.base, owner, scope)
            if base is not None and is_nominal(base):
                assert isinstance(base, (T.StructType, T.EnumType))
                asym = base.assoc.get(e.name)
                if isinstance(asym, R.FnSymbol):
                    self.check_assoc_visible(base, asym, e.name_span)
                    return asym
        return None

    def ensure_error_sets(self, ty: T.Type, span: Span | None, allow_pending: bool) -> bool:
        """Resolve every inferred error set ``ty`` mentions before a body
        uses a value or type of it (D-124): its owner's body is checked
        first if it was not yet.  A set that cannot be resolved because its
        function's body (or that of a set it takes errors from) is being
        checked is allowed only where nothing about it is needed yet
        (``allow_pending``: the call operand of a ``?``, a call returned from
        a ``!T`` function, a result type); anywhere else it is T031 (once
        per set and body, D-126) and the result is False."""
        if is_err(ty):
            return True
        sets: list[T.EnumType] = []
        T.collect_error_sets(ty, sets, set())
        ok = True
        for s in sets:
            if not self.ensure_error_set(s, span, allow_pending):
                ok = False
        return ok

    def ensure_error_set(self, s: T.EnumType, span: Span | None, allow_pending: bool) -> bool:
        """``ensure_error_sets`` for the one set ``s``."""
        info = s.error_set
        assert info is not None
        if info.resolved:
            return True
        saved_at = self.resolve_at
        saved_need = self.resolve_need
        self.resolve_at = span
        self.resolve_need = s
        blocker = self.try_resolve(s)
        self.resolve_at = saved_at
        self.resolve_need = saved_need
        if info.resolved or allow_pending:
            return True
        if span is not None and blocker is not None:
            self.report_t031(s, span, blocker)
        return False

    def report_t031(self, s: T.EnumType, span: Span, blocker: R.FnSymbol) -> None:
        """T031 at ``span``: a use needs the variants of ``s``, which cannot
        be resolved while the body of ``blocker`` is being checked (the
        chain ``block_chain`` / ``block_via`` from ``try_resolve`` leads
        to its set).  Once per set per body: its other uses there report
        nothing more (no cascade, D-124)."""
        serial = -1
        if len(self.checking_serials) > 0:
            serial = self.checking_serials[len(self.checking_serials) - 1]
        if serial >= 0:
            key = (s.uid, serial)
            if key in self.t031_reported:
                return
            self.t031_reported.add(key)
        else:
            key3 = (s.uid, span.file.path, span.start)
            if key3 in self.set_errors_reported:
                return
            self.set_errors_reported.add(key3)
        notes: list[str] = []
        secondary: list[Label] = []
        chain = self.block_chain
        via = self.block_via
        # `s` takes errors from the set of `blocker` through `chain`.
        if len(chain) > 1:
            links = f"`{chain[0].name}` takes errors from `{chain[1].name}`"
            i = 1
            while i + 1 < len(chain):
                links += f", which takes errors from `{chain[i + 1].name}`"
                i += 1
            notes.append(links)
            j = 0
            while j < len(via):
                at = via[j]
                if at is not None and j + 1 < len(chain):
                    secondary.append(Label(at, f"`{chain[j].name}` takes errors from `{chain[j + 1].name}` here"))
                j += 1
        bset = blocker.qual_name + ".Error"
        here: R.FnSymbol | None = None
        if len(self.checking_fns) > 0:
            here = self.checking_fns[len(self.checking_fns) - 1]
        fn_name = s.error_set.fn_name if s.error_set is not None else blocker.qual_name
        if here is blocker and len(chain) <= 1:
            notes.append(f"`{s.name}` is the set of `{blocker.qual_name}`, the function this is in: a function "
                         "cannot name or inspect its own inferred error set in its signature or body, whose "
                         "errors are what the set is inferred from")
            help = (f"only add to `{s.name}` here (`Err(error.Name)`, `?`, `Err(e)`); to name or match its "
                    f"errors inside `{blocker.qual_name}`, give it an error enum instead of `!T` (decisions D-124)")
        else:
            if here is blocker:
                notes.append(f"`{bset}` is the set of `{blocker.qual_name}`, the function this is in: it is known "
                             "only once this body is checked")
            else:
                notes.append(f"`{bset}` is the set of `{blocker.qual_name}`, whose body is being checked: it is "
                             "known only once that check ends")
                k = len(self.checking_fns) - 1
                path: list[str] = []
                while k > 0 and self.checking_fns[k] is not blocker:
                    need = self.checking_needs[k]
                    at = self.checking_needed_at[k]
                    outer = self.checking_fns[k - 1]
                    inner = self.checking_fns[k]
                    need_name = f"`{inner.qual_name}.Error`"
                    if need is not None and need is not inner.error_set:
                        need_name = f"`{need.name}` (which takes errors from `{inner.qual_name}.Error`)"
                    elif need is not None:
                        need_name = f"`{need.name}`"
                    path.append(f"the body of `{inner.qual_name}`, checked first because the body of "
                                f"`{outer.qual_name}` needs {need_name}")
                    if at is not None:
                        secondary.append(Label(at, f"the body of `{outer.qual_name}` needs {need_name} here, so "
                                               f"the body of `{inner.qual_name}` is checked first"))
                    k -= 1
                if len(path) > 0:
                    notes.append("this use is in " + "; that is in ".join(path))
            help = (f"`{s.name}` can be inspected only once the body of `{blocker.qual_name}` is checked: here, "
                    f"only propagate its errors (`{fn_name}(..)?`, or return the call itself), or give `{fn_name}` "
                    "an error enum instead of `!T` (decisions D-124)")
        self.error("T031", f"the inferred error set `{s.name}` is not known yet here", span,
                   label=f"needs the variants of `{s.name}`", notes=notes, secondary=secondary, help=help)

    def try_resolve(self, s: T.EnumType) -> R.FnSymbol | None:
        """Resolve ``s`` and every unresolved set it takes errors from, if
        none of their bodies is being checked: the bodies not checked yet
        are checked now, then each set gets the flattened union of its
        sources -- the least fixpoint, which for mutually recursive
        functions is the union over the whole cycle (D-124).  Returns the
        function whose body being checked prevents it, else None; then
        ``block_chain`` / ``block_via`` hold the sets from ``s`` to that
        function's set and where each takes errors from the next."""
        group: list[T.EnumType] = []
        seen: set[int] = set()
        stack: list[T.EnumType] = [s]
        # set uid -> (the set taking errors from it, where), for block_chain
        parent: dict[int, tuple[T.EnumType, Span | None]] = {}
        while len(stack) > 0:
            cur = stack.pop()
            info = cur.error_set
            assert info is not None
            if cur.uid in seen or info.resolved:
                continue
            seen.add(cur.uid)
            group.append(cur)
            owner = info.owner
            if isinstance(owner, R.FnSymbol):
                if owner.body_state == R.BODY_UNCHECKED:
                    self.check_fn_body(owner, self.resolve_need, self.resolve_at)
                if owner.body_state == R.BODY_CHECKING:
                    chain: list[T.EnumType] = [cur]
                    vias: list[Span | None] = []
                    while chain[0].uid in parent:
                        up = parent[chain[0].uid]
                        chain.insert(0, up[0])
                        vias.insert(0, up[1])
                    self.block_chain = chain
                    self.block_via = vias
                    return owner
            if info.resolved:
                continue  # resolved while its owner was checked
            for src in info.sources:
                if src.kind == "set" and isinstance(src.ty, T.EnumType):
                    if src.ty.uid not in seen and src.ty.uid not in parent:
                        parent[src.ty.uid] = (cur, src.span)
                    stack.append(src.ty)
        results: list[list[T.EnumVariant]] = []
        linear: list[bool] = []
        for g in group:
            if g.error_set is not None and g.error_set.resolved:
                results.append(g.variants)
                linear.append(g.declared_linear)
                continue
            out: list[T.EnumVariant] = []
            lin = [False]
            self.flatten_error_set(g, g, None, out, {g.uid}, lin)
            results.append(out)
            linear.append(lin[0])
        i = 0
        while i < len(group):
            g = group[i]
            info = g.error_set
            assert info is not None
            if not info.resolved:
                g.variants = results[i]
                g.declared_linear = linear[i]
                g.tag_type = T.default_tag_type(len(g.variants))
                info.resolved = True
                for src in info.sources:
                    if isinstance(src.ty, T.EnumType) and src.ty.error_set is not None:
                        if src.ty.error_set.has_error:
                            info.has_error = True
            i += 1
        return None

    def flatten_error_set(self, root: T.EnumType, cur: T.EnumType, via: Span | None,
                          out: list[T.EnumVariant], visited: set[int], linear: list[bool]) -> None:
        """Append the variants of ``cur``'s sources to ``out`` (``root``'s
        variants): each source enum's variants in declaration order, a
        resolved set's variants, an unresolved set's sources recursively (a
        cycle is visited once), an ``error.Name``; ``via`` is the source of
        ``root`` through which ``cur`` contributes (for T030)."""
        info = cur.error_set
        assert info is not None
        for src in info.sources:
            at = via
            if at is None:
                at = src.span
            if src.kind == "name":
                self.add_set_variant(root, out, src.name, None, at, "`error." + src.name + "`", None)
            elif src.kind == "enum" and isinstance(src.ty, T.EnumType):
                if src.ty.declared_linear:
                    linear[0] = True
                for v in src.ty.variants:
                    self.add_set_variant(root, out, v.name, v.payload, at, f"`{src.ty.name}`", v.span)
            elif src.kind == "set" and isinstance(src.ty, T.EnumType):
                sub = src.ty
                sinfo = sub.error_set
                assert sinfo is not None
                if sinfo.resolved:
                    if sub.declared_linear:
                        linear[0] = True
                    for v in sub.variants:
                        self.add_set_variant(root, out, v.name, v.payload, at, f"`{sub.name}`", v.span)
                elif sub.uid not in visited:
                    visited.add(sub.uid)
                    self.flatten_error_set(root, sub, at, out, visited, linear)

    def add_set_variant(self, root: T.EnumType, out: list[T.EnumVariant], name: str, payload: T.Type | None,
                        at: Span | None, origin: str, vspan: Span | None) -> None:
        """Add variant ``name`` to the flattened set: a variant of that name
        already there is the same member when the payload types are equal
        (both none included); otherwise T030 (D-124)."""
        for v in out:
            if v.name != name:
                continue
            same = (v.payload is None and payload is None) or (
                v.payload is not None and payload is not None and v.payload == payload)
            if same:
                return
            if at is not None:
                key = (root.uid, at.file.path, at.start)
                if key not in self.set_errors_reported:
                    self.set_errors_reported.add(key)
                    self.error("T030", f"conflicting variants `{name}` in the inferred error set `{root.name}`",
                               at, label=f"brings {variant_shape(name, payload)} from {origin}",
                               notes=[f"the set already has {variant_shape(name, v.payload)}"],
                               help="an inferred error set has one variant per name; rename one of the variants, "
                                    "or convert the error before propagating it (decisions D-124)")
            return
        out.append(T.EnumVariant(name, payload, vspan))

    def resolve_all_error_sets(self) -> None:
        """After every body: resolve the sets left (those of mutually
        recursive functions), then check the sizes of the signatures that
        mention them (T021 needs their layout)."""
        for s in self.error_sets:
            if s.error_set is not None and not s.error_set.resolved:
                owner = s.error_set.owner
                if isinstance(owner, R.FnSymbol) and owner.body_deferred:
                    continue  # an instance only the pre-check used: never compiled (D-161)
                self.try_resolve(s)
        for s in self.error_sets:
            info = s.error_set
            assert info is not None
            if not info.resolved:  # cannot happen: every body is checked
                s.variants = []
                info.resolved = True
        for fsym in self.fn_order:
            if fsym.error_set is not None and fsym.hfn is not None:
                d = fsym.decl
                if isinstance(d, ast.FnDecl) and d.ret is not None:
                    self.check_type_size(fsym.hfn.ret, d.ret.span)


# ---------------------------------------------------------------------------
# Function-body checker


class LoopCtx:
    def __init__(self, node: hir.HExpr, is_loop: bool, expected: T.Type | None, block_base: int):
        self.node = node  # hir.HLoop | hir.HWhile | hir.HFor
        self.is_loop = is_loop
        self.expected = expected
        # len(BodyChecker.block_defers) outside the loop body: a `break` /
        # `continue` leaves the blocks block_defers[block_base:] (D-082).
        self.block_base = block_base
        self.break_ty: T.Type | None = None
        self.has_break = False
        # A `break` value had an error before the loop's type was known.
        self.break_err = False


class BodyChecker:
    """Checks one function body, or one comptime expression (a constant's
    initializer, an array length, ...: ``hfn`` None, ``ct_floor`` set)."""

    def __init__(self, c: Checker, sym: R.FnSymbol | None, hfn: hir.HFunction | None,
                 owner: T.Type | None):
        self.c = c
        self.diags = c.diags
        self.sym = sym
        self.hfn = hfn
        self.owner = owner
        self.scope = R.LocalScope(None)
        # Comptime contexts (phase 4a, decisions D-137, D-139): ``ct_all``:
        # the whole body is comptime code (a comptime-only function), so
        # its parameters and locals have values when it is evaluated;
        # ``ct_floor``: the root scope of the comptime region being checked
        # (a `comptime` block, a comptime argument, a constant's
        # initializer, ...) -- a local declared above it is a run-time value
        # there (C008), and a `return`, a `?`, or a `break` / `continue` to
        # one of the loops outside it (``ct_loop_base``) would leave it
        # (T024); the topics of the pipelines below ``ct_topic_base`` are
        # run-time values too.  ``ct_param``: the comptime parameter whose
        # argument is being checked (a C008 label).
        self.ct_all = False
        self.ct_floor: R.LocalScope | None = None
        self.ct_loop_base = 0
        self.ct_topic_base = 0
        self.ct_param: Label | None = None
        # The comptime argument being checked is in comptime code itself
        # (a const initializer, a comptime-only function): its values are
        # known only when that code runs, after the call is checked (D-144).
        self.ct_param_in_ct = False
        # A `comptime if` condition / `comptime for` iterable being checked
        # inside comptime code ("" otherwise): a local of that code has a
        # value only when it runs, after the branch or iterations were
        # chosen (D-155, D-156, D-161); ``ct_select_outer`` is the floor of
        # the comptime region around it (None: the whole body is comptime).
        self.ct_select = ""
        self.ct_select_outer: R.LocalScope | None = None
        self.unsafe_depth = 0
        if hfn is not None and hfn.is_unsafe:
            self.unsafe_depth = 1
        self.loops: list[LoopCtx] = []
        # `defer` bodies being checked (decisions D-081): their nesting depth
        # and the number of enclosing loops when the innermost one started
        # (a `break`/`continue` must target a loop inside the defer, T024).
        self.defer_depth = 0
        self.defer_loop_base = 0
        # Checking a `while` condition (decisions D-112): the number of
        # enclosing loops when it started (-1: not in one).  A `break` /
        # `continue` with exactly that many loops around it is T029.
        self.while_cond_base = -1
        # The right-hand side of the `??` being checked (decisions D-111):
        # a `??` that is it has an untyped left operand only by
        # right-associativity (`a ?? None ?? d`), which the T018 help names.
        self.coalesce_rhs: ast.Expr | None = None
        # The `defer` keywords of the bodies being checked (L010 labels).
        self.defer_kws: list[Span] = []
        # Per open block, innermost last: the `defer` keyword of the latest
        # `defer` statement it has declared so far (None: none yet), i.e.
        # whether a jump out of it would run a deferred block (T025 inside
        # a `defer` body, decisions D-082).
        self.block_defers: list[Span | None] = []
        # Bindings of the pattern being checked (decisions D-068).
        self.pat_reuse: dict[str, hir.HLocal] | None = None
        self.pat_bound: dict[str, hir.HLocal] = {}
        # In a `&mut` binding mode (D-069): the innermost linear struct of
        # another module whose fields the pattern is inside, if any.  Its
        # fields are read-only here (D-086), so a binding below it, which
        # would be a `&mut` borrow of (part of) such a field, is T006 (D-089).
        self.pat_readonly: T.Type | None = None
        # Checking a closure body (decisions D-091): the closure's struct
        # type, and the locals a linear closure's prologue binds its
        # captures to (read-only like every capture).
        self.closure_struct: T.StructType | None = None
        self.capture_locals: set[hir.HLocal] = set()
        # The pipelines whose right-hand side is being checked, innermost
        # last (decisions D-133): `_` is the topic of the last one.  In a
        # closure body, ``closure_topic`` is the topic of the pipeline whose
        # right-hand side the closure is written in (None: none), so a `_`
        # there is T035 rather than T034.
        self.topics: list[TopicCtx] = []
        self.closure_topic: TopicCtx | None = None
        # The ``defer_depth`` at which each pipeline's hidden local was made:
        # a `defer` body mentions the linear `_` of a pipeline around it
        # (L010), not that of one written in it (decisions D-134).
        self.topic_depth: dict[hir.HLocal, int] = {}
        # The call whose result may mention an inferred error set that is
        # still being inferred (decisions D-124): the operand of a `?`, or a
        # call whose value is this `!T` function's result.
        self.pending_call: ast.Expr | None = None
        # Checking the pre-check function of a `pub` generic (phase 4b,
        # spec 6.2, decisions D-148): values of a `types.ParamType` are
        # opaque (``HOpaque``), calls of generics on them too.
        self.precheck = False
        # Immutable locals bound to a `struct` / `enum` expression, which a
        # type constructor may return (``mark_result``, D-146).
        self.type_expr_locals: dict[hir.HLocal, hir.HTypeExpr] = {}
        # Phase 4c (decisions D-155..D-159): ``ct_stopped`` -- a
        # `@compile_error` was evaluated, so the rest of this body is not
        # checked; ``ct_unknown`` -- the number of `comptime if` branches
        # being checked whose condition the generic pre-check cannot know
        # (both branches are checked, for linearity only);
        # ``unavailable_linear`` -- the pre-check evaluated a
        # `@compile_error` on a known path: the function is not available
        # for a linear `T`; ``unrolled`` -- the `comptime for` iterations
        # this function instance has unrolled (D003 beyond
        # ``reflect.MAX_UNROLLED``).
        self.ct_stopped = False
        self.ct_unknown = 0
        self.unavailable_linear = False
        # Phase 4g (decisions D-196): checking the definition of a
        # constrained generic or of a default method (a comptime type bound
        # to a constrained ``ParamType``); ``defn_partial``: a `comptime
        # if` / `comptime for` there depended on a constrained parameter and
        # was left to the instances.
        self.defn_check = False
        self.defn_partial = False
        # The constrained parameters a `comptime if P.satisfies(J)` branch
        # being checked gives `J`'s members too (decisions D-199).
        self.narrowed: list[tuple[T.ParamType, T.InterfaceType]] = []
        # ``record_key``: this body is a definition check recording the
        # member each constrained use resolves to; ``lookup_key``: this
        # body is an instance that resolves those uses the same way
        # (``Checker.member_bindings``, decisions D-199).
        self.record_key: int | None = None
        self.lookup_key: int | None = None
        self.count_receiver = False
        # Phase 4e (decisions D-179): checking the body of a comptime-only
        # function that is no template instance -- a macro function, or one
        # over run-time parameters -- whose parameters have values only when
        # the interpreter runs it: there `@compile_error` is reported when
        # it is evaluated, and a `comptime if` / `comptime for` naming a
        # parameter is checked as the plain form.
        self.late_ct = False
        # The element locals of the `$( ... )*` repetitions checked so far
        # (for M004's help, decisions D-179).
        self.repeat_elems: set[hir.HLocal] = set()
        # Phase 4f (D-181): (function, parameter) a raw group argument is
        # being converted for (M001's label).
        self.raw_param: tuple[str, str] | None = None
        self.unrolled = 0
        self.next_id = 0
        if hfn is not None:
            self.next_id = len(hfn.locals)

    # -- helpers -------------------------------------------------------------

    def error(self, code: str, message: str, span: Span | None, label: str = "",
              help: str | None = None, secondary: list[Label] | None = None,
              notes: list[str] | None = None) -> None:
        self.diags.error(code, message, span, label=label, secondary=secondary,
                         notes=notes, help=help)

    def err_expr(self, span: Span) -> hir.HExpr:
        return hir.HVoidLit(ERR, span)

    def new_local(self, name: str, ty: T.Type, mutable: bool, span: Span) -> hir.HLocal:
        self.c.check_type_size(ty, span)
        local = hir.HLocal(name=name, ty=ty, mutable=mutable, span=span, is_param=False,
                           id=self.next_id)
        self.next_id += 1
        if self.hfn is not None:
            self.hfn.locals.append(local)
        return local

    def eval_type(self, e: ast.Expr) -> T.Type:
        saved = self.lend_type_topics()
        t = self.c.eval_type(e, self.owner, self.scope)
        self.c.type_topics = saved[0]
        self.c.type_closure_topic = saved[1]
        if not self.c.ensure_error_sets(t, e.span, False):
            return ERR
        return t

    def type_path(self, e: ast.Expr) -> T.Type | None:
        saved = self.lend_type_topics()
        t = self.c.type_path(e, self.owner, self.scope)
        self.c.type_topics = saved[0]
        self.c.type_closure_topic = saved[1]
        if t is not None and not self.c.ensure_error_sets(t, e.span, False):
            return ERR
        return t

    def lend_type_topics(self) -> tuple[list["TopicCtx"], "TopicCtx | None"]:
        """Let the type about to be evaluated see this body's pipelines (an
        array length or `Range` bound in it is checked by a constant
        ``BodyChecker``, ``see_type_topics``): `_` there is the topic of the
        pipeline whose right-hand side holds the type (D-134).  Returns the
        previous ones, which the caller restores."""
        saved = (self.c.type_topics, self.c.type_closure_topic)
        self.c.type_topics = self.topics
        self.c.type_closure_topic = self.closure_topic
        return saved

    def see_type_topics(self) -> None:
        """A constant checker of an array length or `Range` bound written in
        a body: `_` refers to the topics of the type's place (D-134)."""
        for t in self.c.type_topics:
            self.topics.append(t)
        self.closure_topic = self.c.type_closure_topic

    def own_error_set(self) -> T.EnumType | None:
        """The inferred error set of the function being checked (it returns
        ``!T``), which its ``?``, ``Err(..)`` and ``error.Name`` add to
        (D-124); None for any other function or closure."""
        if self.hfn is None or self.sym is None or self.closure_struct is not None:
            return None
        es = self.sym.error_set
        ret = self.hfn.ret
        if isinstance(es, T.EnumType) and T.is_result(ret) and isinstance(ret, T.EnumType) and ret.args[1] is es:
            return es
        return None

    def set_unknown(self, ty: T.Type | None, span: Span) -> bool:
        """``ty`` is an inferred error set whose variants cannot be known
        here (its function's body, or one it takes errors from, is being
        checked): T031 -- once per set and body, so a later use reports
        nothing -- and True; the caller reports nothing more about it (no
        N004 for a variant it may well have; D-124).  A set not resolved
        yet whose bodies can be checked now is resolved: False."""
        if not T.is_unresolved_error_set(ty):
            return False
        assert isinstance(ty, T.EnumType)
        return not self.c.ensure_error_set(ty, span, False)

    def widens_into(self, src: T.Type, target: T.Type) -> bool:
        """``src`` converts into the inferred set ``target`` by widening:
        ``target`` is this function's own set and ``src`` another error enum
        or inferred set (spec 5.1; D-124)."""
        own = self.own_error_set()
        return own is not None and target is own and src is not own and is_error_enum(src)

    def widens_result_into(self, src: T.Type, target: T.Type) -> bool:
        """``E!T`` converts into this ``!T`` function's ``f.Error!T`` (a
        tail or ``return`` of a call returning another error type)."""
        if not T.is_result(src) or not T.is_result(target):
            return False
        assert isinstance(src, T.EnumType) and isinstance(target, T.EnumType)
        return src.args[0] == target.args[0] and self.widens_into(src.args[1], target.args[1])

    def widen_error(self, h: hir.HExpr, target: T.Type) -> hir.HExpr:
        """The widening ``h`` -> ``target`` (``widens_into`` /
        ``widens_result_into``), recording the source in the set."""
        src = h.ty
        err_t = src
        if T.is_result(src):
            assert isinstance(src, T.EnumType)
            err_t = src.args[1]
        own = self.own_error_set()
        assert own is not None and own.error_set is not None and isinstance(err_t, T.EnumType)
        kind = "enum"
        if T.is_error_set(err_t):
            kind = "set"
        elif not self.c.variants_visible(err_t):
            # Widening rebuilds each variant as the set's, which this module
            # (and every caller) may match: it would use them (D-089).
            where = "its module"
            how = "private to its module"
            if err_t.package_exported:
                how = "visible only in its package"
                if isinstance(err_t.module, R.ModuleScope):
                    how = f"visible only in package `{R.package_label(err_t.module)}`"
            if isinstance(err_t.module, R.ModuleScope):
                where = f"`{err_t.module.path}`"
            secondary: list[Label] = []
            if err_t.span is not None:
                secondary.append(Label(err_t.span, f"`{err_t}` defined here"))
            self.error("N007", f"cannot widen `{err_t}` into the inferred error set `{own.name}`: the enum is "
                       f"{how}", h.span, label="uses the variants of a private enum", secondary=secondary,
                       help=f"widening rebuilds each variant of `{err_t}` as a variant of `{own.name}`, which "
                            f"this module and its callers could match; declare `{err_t}` `pub` in {where}, or "
                            "convert the error first (`map_err`, or a `match`) (decisions D-089, D-124)")
        elif T.is_linear(err_t) and not self.owns(err_t):
            # Widening takes the enum apart into the set's variants, which
            # any module may match: a by-value destructuring (D-070).
            self.error("L007", f"cannot widen linear enum `{err_t}` into the inferred error set `{own.name}` outside "
                       f"{self.owner_where(err_t)}", h.span, label="taken apart here",
                       help=self.defining_module_help(err_t, f"widen `{err_t}` into an inferred error set")
                       + "; widening rebuilds each variant as a variant of the set (decisions D-124)")
        own.error_set.add_source(kind, err_t, "", h.span)
        return hir.HErrWiden(target, h.span, h)

    def owns(self, st: T.Type) -> bool:
        """True if code here may take the linear struct or enum ``st`` apart
        (destructure it, move a linear field out, match it by value): the
        current module defines it, or it is ``pub destructure`` (spec 4.1
        rule 4, 7.3; decisions D-087, superseding D-011)."""
        if isinstance(st, (T.StructType, T.EnumType)) and st.pub_destructure:
            return True
        if (isinstance(st, (T.StructType, T.EnumType)) and st.package_destructure
                and isinstance(st.module, R.ModuleScope) and R.same_package(st.module, self.c.scope)):
            return True  # `pub(package) destructure` (D-104)
        return not self.c.foreign(st)

    def owner_where(self, st: T.Type) -> str:
        """Where ``st`` may be taken apart, for L007 messages: "its defining
        module", or "its package" for a ``pub(package) destructure`` type."""
        if isinstance(st, (T.StructType, T.EnumType)) and st.package_destructure:
            return "its package"
        return "its defining module"

    def defining_module_help(self, st: T.Type, what: str) -> str:
        """``what``: the operation, e.g. "destructure `Ticket`"."""
        path = "its defining module"
        if isinstance(st, (T.StructType, T.EnumType)) and isinstance(st.module, R.ModuleScope):
            path = f"`{st.module.path}`"
        if (isinstance(st, (T.StructType, T.EnumType)) and st.package_destructure
                and isinstance(st.module, R.ModuleScope)):
            return (f"only code in package `{R.package_label(st.module)}` may {what} (it is `pub(package) "
                    "destructure`); call one of its consuming methods, or declare the type `pub destructure` "
                    "to allow it in every module (decisions D-087, D-104)")
        return (f"only code in {path} may {what}; call one of its consuming methods, or declare the type "
                "`pub destructure` (or `pub(package) destructure`) there to allow it in every module (or "
                "package) (decisions D-087, D-104)")

    # -- entry points --------------------------------------------------------

    def check_fn_body(self, body: ast.Block) -> hir.HBlock:
        assert self.hfn is not None
        if self.sym is not None:
            # An instance's comptime parameters are constants (D-142).
            for bname, cv in self.sym.comptime_binds:
                if bname != "_":
                    self.scope.define(bname, cv)
        for p in self.hfn.params:
            self.c.ensure_error_sets(p.ty, p.span, False)  # `e: parse.Error` (D-124)
            if p.name != "_":  # `_` binds no name (D-133)
                self.scope.define(R.hkey(p.name, p.hygiene), p)
        # The sets the declared result type names (`fn m() parse.Error!u32`)
        # are resolved before the body builds their values; a `!T`
        # function's own set is the one it infers (only its `T` is looked
        # at).  One that cannot be resolved yet (its function's body is
        # being checked) is no error here: only the uses that need its
        # variants are T031 (`Err(.Y)`, a pattern; ``set_unknown``).
        ret = self.hfn.ret
        d = self.sym.decl if self.sym is not None else None
        if isinstance(d, ast.FnDecl) and d.ret is not None:
            rt = ret
            if self.own_error_set() is not None:
                assert isinstance(ret, T.EnumType)
                rt = ret.args[0]
            self.c.ensure_error_sets(rt, d.ret.span, True)
        h = self.check_block(body, ret)
        self.mark_result(h)
        return h

    def mark_result(self, h: hir.HExpr | None) -> None:
        """In a type constructor's body, ``h`` is its result: a `struct` /
        `enum` expression (or an immutable local bound to one) is its result
        expression, whose type is named after the call (D-146 (a), (d))."""
        sym = self.sym
        if sym is None or not sym.memoized or h is None:
            return
        cur = h
        while isinstance(cur, hir.HBlock) and len(cur.stmts) == 0 and cur.tail is not None:
            cur = cur.tail
        if isinstance(cur, hir.HLocalRef):
            found = self.type_expr_locals.get(cur.local)
            if found is not None:
                cur = found
        if isinstance(cur, hir.HTypeExpr):
            cur.result = True
            sym.result_expr = True

    def const_value(self, decl: ast.ConstDecl, name: str) -> R.ConstValue:
        """The value of a const initializer (module-level, associated or
        local): one top-level comptime evaluation (spec 6.1; decisions
        D-143).  An unannotated integer stays ``comptime_int`` (D-003), a
        float is f64 (D-056); a typed operation whose check-time fold failed
        on a no-panic obligation (`MIN8 / -1`, P003) gets the placeholder 0,
        so its uses stay well typed (D-044)."""
        saved = self.enter_ct_region()
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        if decl.ty is not None:
            ty = self.eval_type(decl.ty)
            if is_err(ty):
                self.leave_ct_region(saved)
                return R.ConstValue("error", ERR)
            h = self.expr_to(decl.value, ty)
        else:
            h = self.operand_value(decl.value, None)
        self.leave_ct_region(saved)
        res = self.c.finish_comptime(h, first, errors_before, decl.value.span,
                                     f"evaluating the constant `{name}`")
        return result_const(res)

    # -- comptime regions (phase 4a, decisions D-137, D-139) -----------------

    def in_comptime(self) -> bool:
        """The code being checked runs at compile time."""
        return self.ct_all or self.ct_floor is not None

    def enter_ct_region(self) -> tuple:
        """Start checking a comptime region (a `comptime` block, a comptime
        argument, a constant's initializer, ...): the locals declared so far
        are run-time values in it.  Returns what ``leave_ct_region``
        restores."""
        n_locals = 0
        if self.hfn is not None:
            n_locals = len(self.hfn.locals)
        saved = (self.ct_all, self.ct_floor, self.ct_loop_base, self.ct_topic_base, self.scope, n_locals,
                 self.ct_param, self.ct_param_in_ct, self.ct_select, self.ct_select_outer)
        self.ct_select = ""
        floor = R.LocalScope(self.scope)
        self.scope = floor
        self.ct_all = False
        self.ct_floor = floor
        self.ct_loop_base = len(self.loops)
        self.ct_topic_base = len(self.topics)
        return saved

    def select_region(self, saved: tuple, what: str) -> None:
        """The region just entered (``saved``: what ``enter_ct_region``
        returned) is ``what``, a `comptime if` condition or `comptime for`
        iterable; inside comptime code, a local of that code is named as
        such when it is used there (C008, D-161)."""
        if saved[0] or saved[1] is not None:
            self.ct_select = what
            self.ct_select_outer = None
            if not saved[0]:
                self.ct_select_outer = saved[1]

    def comptime_local(self, name: str) -> bool:
        """The local ``name`` used in a `comptime if` condition / `comptime
        for` iterable (``ct_select``) is one of the comptime code around it
        (declared inside its region, or anywhere in a comptime-only body)."""
        if self.ct_select == "" or self.ct_floor is None:
            return False
        sc: R.LocalScope | None = self.ct_floor.parent
        while sc is not None:
            if name in sc.names:
                return True
            if sc is self.ct_select_outer:
                return False
            sc = sc.parent
        return self.ct_select_outer is None

    def leave_ct_region(self, saved: tuple) -> None:
        """The region's HIR is evaluated and replaced, so the locals it
        declared are not the function's."""
        self.ct_all = saved[0]
        self.ct_floor = saved[1]
        self.ct_loop_base = saved[2]
        self.ct_topic_base = saved[3]
        self.scope = saved[4]
        self.ct_param = saved[6]
        self.ct_param_in_ct = saved[7]
        self.ct_select = saved[8]
        self.ct_select_outer = saved[9]
        if self.hfn is not None:
            del self.hfn.locals[saved[5]:]

    def runtime_local(self, name: str) -> bool:
        """The local ``name`` (found in ``self.scope``) is declared outside
        the comptime region being checked, so it has no value at compile
        time."""
        if self.ct_floor is None:
            return False
        sc: R.LocalScope | None = self.scope
        while sc is not None:
            if name in sc.names:
                return False
            if sc is self.ct_floor:
                return True
            sc = sc.parent
        return True

    def report_runtime_value(self, what: str, decl: Span | None, span: Span, name: str = "") -> None:
        """C008: a run-time value read in a comptime region (D-139).
        ``name``: the local, when it may be one of comptime code around a
        `comptime if` condition or `comptime for` iterable (D-161)."""
        sec: list[Label] = []
        if decl is not None:
            sec.append(Label(decl, f"{what} declared here"))
        if name != "" and self.comptime_local(name):
            self.error("C008", f"{what} is not known when this {self.ct_select} is checked", span,
                       label="known only while the compile-time code around it runs", secondary=sec,
                       notes=[f"a {self.ct_select} is evaluated when the code is checked, to choose what is "
                              "checked, before the comptime code that contains it runs; so it cannot be a value that "
                              "code computes"],
                       help="use a plain `if` / `for` here: inside comptime code it runs at compile time as well "
                            "(decisions D-155, D-156, D-161)")
            return
        if self.ct_param is not None:
            sec.append(self.ct_param)
        if self.ct_param is not None and self.ct_param_in_ct:
            # A local of comptime code: it has a value only when that code
            # runs, but a comptime argument selects the instance when the
            # call is checked (D-142, D-144).
            self.error("C008", f"{what} is not known when this call is checked", span,
                       label="known only while the compile-time code around it runs", secondary=sec,
                       notes=["a comptime argument is evaluated when the call is checked, before the comptime code "
                              "that contains the call runs, so it cannot be a value that code computes"],
                       help="pass a constant, a literal or a comptime parameter, or make the parameter a run-time "
                            "one (decisions D-142, D-144)")
            return
        self.error("C008", f"{what} is a run-time value; it is not known at compile time", span,
                   label="not known at compile time", secondary=sec,
                   help="compile-time code can use constants, comptime parameters and its own locals; pass the "
                        "value as an argument at run time instead (decisions D-139)")

    def comptime_exit_error(self, what: str, span: Span) -> None:
        """T024: ``what`` would leave the comptime region being checked."""
        self.error("T024", f"{what} cannot leave a `comptime` block", span,
                   label="jumps out of the compile-time evaluation",
                   help="a `comptime` block (and a constant's initializer) is evaluated on its own at compile time, "
                        "so control flow must stay inside it (decisions D-137)")

    def runtime_type(self, ty: T.Type, span: Span, what: str, always: bool = False) -> T.Type:
        """``ty`` in a run-time position: C008 for a comptime-only type
        (``comptime_int`` / ``comptime_float``) outside comptime code --
        ``always`` also inside it (a closure's call function is always
        lowered)."""
        if is_err(ty) or (self.in_comptime() and not always) or not contains_comptime_only(ty):
            return ty
        where = " in run-time code"
        if always:
            where = " (a closure's call function is compiled for run time)"
        self.error("C008", f"{what} cannot have the comptime-only type `{ty}`{where}", span,
                   label="a comptime-only type",
                   help="a value of this type exists only at compile time; give it a run-time type such as `i64`, "
                        "or compute it in a `comptime` block (decisions D-137)")
        return ERR

    def only_obligations_since(self, first: int) -> bool:
        """True if at least one error was reported since ``diags.items[first]``
        and all of them are no-panic obligations P001-P004 (D-044)."""
        return obligations_only(self.diags, first)

    # -- coercion ------------------------------------------------------------

    def closed_mismatch(self, h: hir.HExpr, target: T.Type) -> bool:
        """C006 for a value that does not coerce to ``target`` when either
        type is (or holds) a closed type parameter of a definition check (a
        constrained ``W``, an opaque ``W.Item``) and neither a duck-typed
        one: such a value has only its interface's members, so using it as
        another type -- a `bool` condition, a `u32` -- is no member of it
        (decisions D-199).  Reported for real; True if reported."""
        src = h.ty
        if self.c.prechecking == 0:
            return False
        if not (T.contains_closed_param(src) or T.contains_closed_param(target)):
            return False
        if T.contains_open_param(src) or T.contains_open_param(target):
            return False
        p: T.Type | None = None
        if T.contains_closed_param(src):
            p = closed_part(src)
        else:
            p = closed_part(target)
        it = T.constraint_of(p)
        what = "an integer constant"
        if is_comptime_float(src):
            what = "a float constant"
        elif is_null(src):
            what = "`null`"
        elif not is_comptime_int(src):
            what = f"a value of type `{src}`"
        msg = f"mismatched types: expected `{target}`, found {what}"
        if it is None:
            self.report_c006(msg, h.span, None, self.item_help(p) if p is not None else None,
                             f"expected `{target}`; `{p}` has no members")
            return True
        self.report_c006(msg, h.span, it,
                         f"`{p}` is a type parameter constrained by `{it}`: it is the same as no other type and "
                         f"its values have exactly `{it}`'s members, so a use that needs another type is no "
                         f"member of `{it}`; use `comptime {p}: type` for duck typing (spec 3.5, 6.2, decisions "
                         "D-199)", f"expected `{target}`, which is not a member of `{it}`")
        return True

    def coerce(self, h: hir.HExpr, target: T.Type | None) -> hir.HExpr:
        """Coerce the value ``h`` to ``target`` (spec 3.4); T001 on mismatch."""
        if target is None:
            return h
        src = h.ty
        if src == target or is_err(src) or is_err(target):
            return h
        if is_never(src):
            return hir.HCoerce(target, h.span, h, "never")
        if isinstance(src, T.AnyFreeType) or isinstance(target, T.AnyFreeType):
            # The generic pre-check's untyped value (decisions D-148).
            return hir.HOpaque(target, h.span, [], [h], None)
        if self.widens_into(src, target) or self.widens_result_into(src, target):
            # Into this `!T` function's inferred error set (spec 5.1, D-124).
            return self.widen_error(h, target)
        if (isinstance(target, T.EnumType) and target.builtin == "Option"
                and self.coerces_to(h, target.args[0])):
            # spec 3.4: `T` to `?T` is `Some(x)` (decisions D-067).
            inner = self.coerce(h, target.args[0])
            return hir.HMakeEnum(target, h.span, T.SOME_VARIANT, inner)
        if isinstance(target, T.RangeType) or isinstance(src, T.RangeType):
            r = self.coerce_range(h, target)
            if r is not None:
                return r
        if is_comptime_int(src):
            if isinstance(target, T.IntType) and isinstance(h, hir.HIntLit):
                if not target.contains(h.value):
                    self.error("T004", f"integer {h.value} does not fit in `{target}`", h.span,
                               label=f"out of range for `{target}` ({range_text(target)})")
                return hir.HIntLit(target, h.span, h.value)
            if isinstance(target, T.IntType):
                # A `comptime_int` known only when comptime code runs (a call
                # of a comptime-only function, a comptime local): checked
                # against `target` then (C009, decisions D-137).
                return hir.HCoerce(target, h.span, h, "comptime_int")
            help = None
            if isinstance(target, T.FloatType) and isinstance(h, hir.HIntLit):
                help = f"write a float literal: `{h.value}.0` (decisions D-056)"
            if self.closed_mismatch(h, target):
                return h
            self.error("T001", f"mismatched types: expected `{target}`, found integer constant", h.span,
                       label=f"expected `{target}`", help=help)
            return h
        if is_comptime_float(src):
            if isinstance(target, T.FloatType) and isinstance(h, hir.HFloatLit):
                return self.float_lit_to(h, target, h.span)
            if isinstance(target, T.FloatType):
                return hir.HCoerce(target, h.span, h, "comptime_float")  # rounded when evaluated (D-137)
            if self.closed_mismatch(h, target):
                return h
            self.error("T001", f"mismatched types: expected `{target}`, found float constant", h.span,
                       label=f"expected `{target}`")
            return h
        if is_null(src):
            if isinstance(target, T.RawPtrType) and target.nullable:
                return hir.HNullLit(target, h.span)
            help = "`null` is the value of nullable raw pointer types `?*T` (decisions D-060)"
            if isinstance(target, T.RawPtrType):
                help = (f"`{target}` is never null; use `?{target}` for a pointer that may be null "
                        "(decisions D-060)")
            if self.closed_mismatch(h, target):
                return h
            self.error("T001", f"mismatched types: expected `{target}`, found `null`", h.span,
                       label=f"expected `{target}`", help=help)
            return h
        if (isinstance(src, T.RefType) and isinstance(target, T.RefType) and src.mut
                and not target.mut and src.pointee == target.pointee):
            if hir.is_place(h):
                # Shared reborrow keeps the `&mut` usable (decisions D-027).
                return hir.HAddrOf(target, h.span, hir.HDeref(src.pointee, h.span, h), False)
            return hir.HCoerce(target, h.span, h, "mut_to_shared")
        if (isinstance(target, T.SliceType) and isinstance(src, T.RefType)
                and isinstance(src.pointee, T.ArrayType) and src.pointee.elem == target.elem
                and not target.mut):
            # `&[N]T -> []T` (spec 3.4, decisions D-058); a `&mut [N]T` place
            # is reborrowed shared so it stays usable (like D-027).
            arr = src.pointee
            ref = h
            if src.mut:
                shared = T.RefType(arr, False)
                if hir.is_place(h):
                    ref = hir.HAddrOf(shared, h.span, hir.HDeref(arr, h.span, h), False)
                else:
                    ref = hir.HCoerce(shared, h.span, h, "mut_to_shared")
            return hir.HMakeSlice(target, h.span, ref, 0, arr.length)
        if isinstance(src, T.RawPtrType) and isinstance(target, T.RawPtrType) and self.ptr_weakens(src, target):
            return hir.HCoerce(target, h.span, h, "ptr")
        if (isinstance(src, T.DynType) and isinstance(target, T.DynType) and src.iface is target.iface and src.mut
                and not target.mut):
            # `dyn I` -> `dyn &I`: a shared reborrow of the view, like `&mut T`
            # -> `&T` (phase 4h, decisions D-200).
            return hir.HCoerce(target, h.span, h, "view_shared")
        if isinstance(target, T.FnType) and isinstance(src, T.StructType) and src.closure is not None:
            return self.closure_to_fn(h, src, src.closure, target)
        help = None
        if isinstance(h, hir.HIntLit) and h.is_char and isinstance(target, T.IntType):
            help = char_lit_help(h, target)
        elif isinstance(target, T.RawPtrType) and isinstance(src, T.RefType) and isinstance(src.pointee, T.ArrayType):
            if src.pointee.elem == target.pointee:
                help = "a string or array reference is not a raw pointer: pass `s.ptr` (decisions D-055)"
        elif isinstance(target, T.RawPtrType) and isinstance(src, T.RawPtrType) and src.nullable:
            help = ("a `?*T` may be null: get the pointer with `match p { Some(q) => ..., None => ... }` "
                    "(decisions D-060, D-067)")
        elif isinstance(target, T.RawPtrType) and isinstance(src, T.RefType):
            help = f"convert explicitly: `x as {target}` (decisions D-060)"
        elif isinstance(target, T.DynType):
            help = self.view_mismatch_help(h, src, target)
        elif T.is_error_set(target) or (T.is_result(target) and isinstance(target, T.EnumType)
                                        and T.is_error_set(target.args[1])):
            help = ("errors widen into an inferred error set only inside the `!T` function it is inferred for "
                    "(with `?`, `Err(e)` or by returning the result); elsewhere it is a fixed enum "
                    "(decisions D-124)")
        elif (T.is_result(target) and T.is_result(src) and isinstance(target, T.EnumType)
              and isinstance(src, T.EnumType) and src.args[0] == target.args[0] and is_error_enum(src.args[1])):
            help = ("an explicit error type takes only its own errors: declare the function with `!T` to infer an "
                    "error set, or convert with `map_err` (decisions D-124)")
        if self.closed_mismatch(h, target):
            return h
        notes: list[str] = []
        if str(target) == str(src):
            # Two types spelled alike: a declaration named like a built-in
            # (`Tokens`, `Span`) and the built-in (decisions D-170, D-179).
            notes.append(f"expected {type_origin(target)}, found {type_origin(src)}")
        self.error("T001", f"mismatched types: expected `{target}`, found `{src}`", h.span,
                   label=f"expected `{target}`", help=help, notes=notes)
        return h

    def view_mismatch_help(self, h: hir.HExpr, src: T.Type, target: T.DynType) -> str | None:
        """The help of a T001 where a view is expected (phase 4h, decisions
        D-201): a `dyn` is never made implicitly; a `dyn &I` cannot stand for
        a `dyn I`; an upcast is explicit."""
        text = source_text(h.span)
        if "\n" in text or len(text) > 30:
            text = "x"
        it = target.iface
        if isinstance(src, T.RefType) and not isinstance(src.pointee, T.DynType):
            return (f"a view is never made implicitly: write `dyn {it}({text})` (spec 3.5 \"No implicit "
                    "conversions\")")
        if isinstance(src, T.DynType):
            if src.iface is it and not src.mut and target.mut:
                return (f"a view made from `&x` calls only `&Self` methods: declare the parameter `dyn &{it}` if it "
                        f"calls no `&mut Self` method, or make the view from `&mut x` (decisions D-200)")
            if self.c.embed_path(src.iface, it) is not None:
                if src.mut or not target.mut:
                    return f"upcast it explicitly: `dyn {it}({text})` (spec 3.5 \"Upcasts\")"
        return None

    def coerce_range(self, h: hir.HExpr, target: T.Type) -> hir.HExpr | None:
        """The coercions of ``Range`` types (spec 3.4; phase 3b, decisions
        D-120), or None if ``h`` does not coerce to ``target`` this way:
        ``Range(T, a, b)`` to ``T`` and to a wider ``Range(T, c, d)`` (no
        check); a ``T`` (or a narrower-or-other ``Range`` of ``T``) to
        ``Range(T, lo, hi)`` with a proof on CIR (P008, ``checked``); an
        integer constant to a ``Range`` that contains it (else T004)."""
        src = h.ty
        if isinstance(src, T.RangeType):
            if isinstance(target, T.IntType) and target == src.base:
                return self.decay(h)
            if isinstance(target, T.RangeType) and target.base == src.base:
                wider = target.lo <= src.lo and src.hi <= target.hi
                return hir.HCoerce(target, h.span, h, "range", not wider)
            return None
        if not isinstance(target, T.RangeType):
            return None
        base = target.base
        if isinstance(h, hir.HIntLit) and (is_comptime_int(src) or src == base):
            if not target.contains(h.value):
                self.error("T004", f"integer {h.value} does not fit in `{target}`", h.span,
                           label=f"out of range for `{target}` ([{target.lo}, {target.hi}))")
            return hir.HCoerce(target, h.span, hir.HIntLit(base, h.span, h.value, h.is_char), "range")
        if src == base:
            return hir.HCoerce(target, h.span, h, "range", True)
        if is_comptime_int(src) and self.in_comptime():
            # A `comptime_int` known when comptime code runs (a call of a
            # comptime-only function, a comptime local): checked against the
            # base type, then the range, when evaluated (C009, D-137, D-144).
            inner = hir.HCoerce(base, h.span, h, "comptime_int")
            return hir.HCoerce(target, h.span, inner, "range", True)
        return None

    def coerces_to(self, h: hir.HExpr, target: T.Type) -> bool:
        """True if ``coerce(h, target)`` succeeds by the implicit coercions
        of spec 3.4 (used to decide whether a value coerces to the payload of
        an expected `?T`).  `T` to `?T` composes: a value that coerces to
        `?T` also coerces to `??T` (decisions D-076)."""
        src = h.ty
        if src == target or is_never(src):
            return True
        if self.widens_into(src, target) or self.widens_result_into(src, target):
            return True
        if (isinstance(target, T.EnumType) and target.builtin == "Option"
                and self.coerces_to(h, target.args[0])):
            return True
        if isinstance(src, T.RangeType):
            if isinstance(target, T.IntType):
                return target == src.base
            return isinstance(target, T.RangeType) and target.base == src.base
        if isinstance(target, T.RangeType):
            if isinstance(h, hir.HIntLit) and (is_comptime_int(src) or src == target.base):
                return True
            if is_comptime_int(src) and self.in_comptime():
                return True  # checked when evaluated (D-144)
            return src == target.base
        if is_comptime_int(src):
            return isinstance(target, T.IntType)
        if is_comptime_float(src):
            return isinstance(target, T.FloatType)
        if is_null(src):
            return isinstance(target, T.RawPtrType) and target.nullable
        if (isinstance(src, T.RefType) and isinstance(target, T.RefType) and src.mut
                and not target.mut and src.pointee == target.pointee):
            return True
        if (isinstance(target, T.SliceType) and isinstance(src, T.RefType)
                and isinstance(src.pointee, T.ArrayType) and src.pointee.elem == target.elem
                and not target.mut):
            return True
        if isinstance(src, T.RawPtrType) and isinstance(target, T.RawPtrType):
            return self.ptr_weakens(src, target)
        if isinstance(target, T.FnType) and isinstance(src, T.StructType) and src.closure is not None:
            info = src.closure
            if info.has_error:
                return True  # no cascading mismatch (reported where it failed)
            return info.self_kind == "none" and T.FnType(info.params, info.ret, False) == target
        return False

    def closure_to_fn(self, h: hir.HExpr, st: T.StructType, info: T.ClosureInfo,
                      target: T.FnType) -> hir.HExpr:
        """Spec 3.3: a closure without captures coerces to a `fn` type with
        its signature: the value is its call function (decisions D-091).
        A capturing closure does not (its captures would have nowhere to
        live); one capturing a linear value by move is linear, and a `fn`
        value is free (callable any number of times, or never): L009, a
        linear value captured by a closure used as a non-linear one (D-092)."""
        if info.has_error:
            return h  # its failed capture or signature type was reported
        sig = T.FnType(info.params, info.ret, False)
        if info.self_kind == "none":
            if sig != target:
                self.error("T001", f"mismatched types: expected `{target}`, found closure `{st}` of type `{sig}`",
                           h.span, label=f"expected `{target}`")
                return h
            assert isinstance(info.call, hir.HFunction)
            ref = hir.HFnRef(target, h.span, info.call)
            if isinstance(h, hir.HStructLit) and len(h.fields) == 0:
                return ref
            # The closure expression is still evaluated (a place is read,
            # `*{ f() r }` computes its base), then the value is the call
            # function (D-091, D-096).
            return hir.HBlock(target, h.span, [hir.HExprStmt(h.span, h)], ref, h.span, False)
        i = 0
        while i < len(st.fields):
            f = st.fields[i]
            if i < len(info.modes) and info.modes[i] == "move" and T.is_linear(f.ty):
                sec: list[Label] = []
                if f.span is not None:
                    sec.append(Label(f.span, f"captures the linear value `{R.hkey_name(f.name)}` by move"))
                self.error("L009", f"linear value `{R.hkey_name(f.name)}` captured by a closure that is used as a "
                           f"non-linear `{target}` value", h.span,
                           label="a linear closure cannot become a `fn` value", secondary=sec,
                           help="a `fn` value may be called any number of times (or never), but the linear "
                                f"capture must be consumed exactly once; call the closure directly instead "
                                "(decisions D-092)")
                return h
            i += 1
        self.error("T001", f"mismatched types: expected `{target}`, found closure `{st}` with captures", h.span,
                   label=f"expected `{target}`",
                   help="only closures without captures coerce to `fn` types (spec 3.3); a capturing closure "
                        "can only be called where its (anonymous) type is known until generics arrive in "
                        "phase 4 (decisions D-094)")
        return h

    def ptr_weakens(self, src: T.RawPtrType, target: T.RawPtrType) -> bool:
        """``*mut T -> *T``, ``*T -> ?*T`` and combinations (decisions D-060)."""
        if src.pointee != target.pointee:
            return False
        if target.mut and not src.mut:
            return False
        if src.nullable and not target.nullable:
            return False
        return True

    def float_lit_to(self, h: hir.HFloatLit, target: T.FloatType, span: Span) -> hir.HExpr:
        """A float constant converted to ``target`` (rounded to f32 precision;
        T004 if it is finite but too large for ``target``)."""
        v = round_float(h.value, target)
        if math.isinf(v) and not math.isinf(h.value):
            self.error("T004", f"float constant {float_text(h.value)} is out of range for `{target}`", span,
                       label=f"too large for `{target}`")
        return hir.HFloatLit(target, span, v)

    def materialize(self, h: hir.HExpr, expected: T.Type | None) -> hir.HExpr:
        """Give a ``comptime_int`` constant a runtime type: ``expected`` if it is
        an integer type, else ``i32`` (decisions D-003).  In comptime code a
        ``comptime_int`` that is not a literal (a comptime-only call, a
        comptime local) stays one (decisions D-137)."""
        if (self.in_comptime() and (is_comptime_int(h.ty) or is_comptime_float(h.ty))
                and not isinstance(h, hir.HIntLit) and not isinstance(h, hir.HFloatLit)
                and expected is None):
            return h
        if is_comptime_int(h.ty):
            if isinstance(expected, T.IntType) or isinstance(expected, T.RangeType):
                return self.coerce(h, expected)
            return self.coerce(h, T.I32)
        if is_comptime_float(h.ty):
            if isinstance(expected, T.FloatType):
                return self.coerce(h, expected)
            return self.coerce(h, T.F64)
        if is_null(h.ty):
            if isinstance(expected, T.RawPtrType) and expected.nullable:
                return self.coerce(h, expected)
            self.error("T018", "cannot infer the type of `null`", h.span, label="type unknown",
                       help="give it a nullable pointer type: `let p: ?*u8 = null` (decisions D-060)")
            return self.err_expr(h.span)
        return h

    def use_value(self, h: hir.HExpr) -> hir.HExpr:
        """``h`` is used by value: moving a non-copyable value out of a place
        must be allowed (L007, L011)."""
        if hir.is_place(h) and not is_err(h.ty) and not T.is_copyable(h.ty):
            self.check_move_out(h)
        return h

    def use_value_as(self, h: hir.HExpr, target: T.Type | None) -> hir.HExpr:
        """``use_value`` for a value about to be coerced to ``target``: a
        `&mut` place coerced to `&T` / `[]T` is a shared reborrow, not a move
        (decisions D-096), at every coercion site -- a block's tail value and
        a `match` arm as well as `return` (D-099)."""
        if target is not None and self.shared_reborrow(h, target):
            return h
        return self.use_value(h)

    def check_move_out(self, h: hir.HExpr, matched: bool = False) -> bool:
        """Moving out through a dereference is L011 (D-013); otherwise every
        linear struct along the field path must belong to the current fn
        (L007, D-011 / D-026).  ``matched``: the move is a by-value `match`
        (or `?`) on the place ``h`` (D-069).  An element of a slice is
        behind a borrow (L011), one of an array chosen at run time cannot be
        moved out alone (T015, D-119)."""
        if slice_elem_on_path(h):
            what = "linear value" if T.is_linear(h.ty) else "value"
            self.error("L011", f"cannot move {what} `{path_str(h)}` (type `{h.ty}`) out of a slice", h.span,
                       label="moved out of a borrowed place",
                       help="a slice `[]T` borrows its elements: borrow the element (`&s[i]`) instead "
                            "(decisions D-013, D-119)")
            return False
        if reported_index_on_path(h):
            # No such element: the P005 at its index is the only error, and
            # the HIR is not lowered (D-119).
            self.c.lowerable = False
            return False
        if runtime_index_on_path(h):
            self.error("T015", f"cannot move `{path_str(h)}` (type `{h.ty}`) out of an array element chosen at "
                       "run time", h.span, label="element moved out here",
                       help="only elements with a constant index can be moved out one by one; borrow it "
                            "(`&xs[i]`), or take every element with `for x in xs` (decisions D-119)")
            return False
        cur = h
        while isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
            cur = cur.base
        if isinstance(cur, hir.HDeref):
            what = "linear value" if T.is_linear(h.ty) else "`&mut` reference"
            if not T.is_linear(h.ty) and not isinstance(h.ty, T.RefType):
                what = "value"
            behind = "a reference"
            help = "a linear value can only be moved out of a local it owns (decisions D-013)"
            if isinstance(cur.base.ty, T.RawPtrType):
                behind = "a raw pointer"
                help = ("a linear value can only be moved out of a local it owns (decisions D-013); to move a value "
                        "out of memory the pointer owns, use `p.read()` (decisions D-150)")
            part = h
            while isinstance(part, hir.HField) or isinstance(part, hir.HIndex):
                if capture_field_name(part) is not None:
                    help = (f"the closure's call borrows the closure, so it keeps `{part.name}` for its next "
                            "call; pass a reborrow (`&mut *x`) or a copy instead, or capture a linear value "
                            "so that the closure is linear and called once (decisions D-091, D-092)")
                    break
                part = part.base
            if matched:
                help = ("matching by value moves the parts out; match on the reference instead "
                        "(`match r` / `match &x`) to bind references to them (decisions D-069)")
            self.error("L011", f"cannot move {what} `{path_str(h)}` (type `{h.ty}`) out from behind {behind}",
                       h.span, label="moved out of a borrowed place", help=help)
            return False
        cur = h
        while isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
            base_ty = cur.base.ty
            if (isinstance(cur, hir.HField) and isinstance(base_ty, T.StructType) and T.is_linear(base_ty)
                    and not self.owns(base_ty)):
                self.error("L007", f"cannot move field `{cur.name}` out of linear type `{base_ty}` outside "
                           f"{self.owner_where(base_ty)}", h.span, label="field moved out here",
                           help=self.defining_module_help(base_ty, f"move fields out of `{base_ty}`"))
                return False
            if (isinstance(cur, hir.HIndex) and isinstance(base_ty, T.ArrayType)
                    and base_ty.length > T.MAX_TRACKED_ARRAY_LEN):
                self.error("T015", f"moving one element out of `{base_ty}` is not supported", h.span,
                           label="element moved out here",
                           help=f"the linearity checker tracks the elements of arrays of up to "
                                f"{T.MAX_TRACKED_ARRAY_LEN} non-copyable values one by one (decisions D-057)")
                return False
            cur = cur.base
        return True

    # -- typed sub-expression helpers ---------------------------------------

    def operand_value(self, e: ast.Expr, hint: T.Type | None) -> hir.HExpr:
        """Check ``e`` as a by-value operand; constants stay ``comptime_int``.
        A ``Range(T, lo, hi)`` value is used as its ``T`` (``decay``)."""
        h = self.check_expr(e, hint)
        return self.decay(self.use_value(h))

    def decay(self, h: hir.HExpr) -> hir.HExpr:
        """A ``Range(T, lo, hi)`` value used as an integer: the coercion to
        ``T`` (spec 3.4; phase 3b, decisions D-120).  Operators, integer
        methods, casts, indexes and comparisons see the integer; the range
        analysis still knows its interval."""
        ty = h.ty
        if not isinstance(ty, T.RangeType):
            return h
        if isinstance(h, hir.HCoerce) and h.kind == "range" and h.expr.ty == ty.base:
            return h.expr  # `T -> Range -> T`
        return hir.HCoerce(ty.base, h.span, h, "range")

    def expr_to(self, e: ast.Expr, ty: T.Type) -> hir.HExpr:
        h = self.check_expr(e, ty)
        if not self.shared_reborrow(h, ty):
            h = self.use_value(h)
        return self.coerce(h, ty)

    def arg_to(self, e: ast.Expr, ty: T.Type) -> hir.HExpr:
        """A call argument for a parameter of type ``ty``: like ``expr_to``,
        except that a place holding a `&mut T` passed for a `&mut T`
        parameter is reborrowed (``&mut *r``, decisions D-006; lowering
        makes the reborrow), not moved, so it stays usable -- also ``*pp``,
        ``t.0`` or a closure's move capture.  The reborrow writes through
        the `&mut`, so the place must be reached uniquely (T006 through a
        shared reference, D-014)."""
        h = self.check_expr(e, ty)
        src = h.ty
        if (hir.is_place(h) and isinstance(src, T.RefType) and src.mut and isinstance(ty, T.RefType)
                and ty.mut):
            reason = self.unique_reason(h)
            if reason is not None:
                self.error("T006", f"cannot reborrow `{path_str(h)}` for this `&mut` argument", h.span,
                           label=reason, help=self.mutability_help(hir.HDeref(src.pointee, h.span, h)))
            return self.coerce(h, ty)
        if (hir.is_place(h) and isinstance(src, T.DynType) and src.mut and isinstance(ty, T.DynType) and ty.mut
                and src.iface is ty.iface):
            # A mutable view passed for a `dyn I` parameter is reborrowed like
            # a `&mut` (D-006), so it stays usable (phase 4h, decisions D-201).
            return self.view_operand(h, True, "this argument")
        if not self.shared_reborrow(h, ty):
            h = self.use_value(h)
        return self.coerce(h, ty)

    def shared_reborrow(self, h: hir.HExpr, ty: T.Type) -> bool:
        """True if ``coerce(h, ty)`` makes a shared reborrow of the `&mut`
        place ``h`` (`&mut T` to `&T`, `&mut [N]T` to `[]T`; decisions D-027,
        D-058): the `&mut` is not moved, so it stays usable."""
        src = h.ty
        if (hir.is_place(h) and isinstance(src, T.DynType) and src.mut and isinstance(ty, T.DynType)
                and not ty.mut and src.iface is ty.iface):
            return True  # `dyn I` -> `dyn &I` (phase 4h, decisions D-200)
        if not hir.is_place(h) or not isinstance(src, T.RefType) or not src.mut:
            return False
        if isinstance(ty, T.RefType):
            return not ty.mut and src.pointee == ty.pointee
        if isinstance(ty, T.SliceType) and isinstance(src.pointee, T.ArrayType):
            return not ty.mut and src.pointee.elem == ty.elem
        return False

    def expr_infer(self, e: ast.Expr) -> hir.HExpr:
        h = self.check_expr(e, None)
        h = self.use_value(h)
        return self.materialize(h, None)

    # -- expressions ---------------------------------------------------------

    def check_expr(self, e: ast.Expr, expected: T.Type | None) -> hir.HExpr:
        if self.ct_stopped:
            return self.err_expr(e.span)  # after a `@compile_error` nothing more is checked (D-157)
        if isinstance(e, ast.IntLit):
            return self.check_int_lit(e, False)
        if isinstance(e, ast.FloatLit):
            return self.check_float_lit(e, False)
        if isinstance(e, ast.BoolLit):
            return hir.HBoolLit(T.BOOL, e.span, e.value)
        if isinstance(e, ast.StrLit):
            return hir.HStrLit(str_lit_type(len(e.value)), e.span, e.value)
        if isinstance(e, ast.CharLit):
            return hir.HIntLit(T.U8 if e.is_byte else T.U32, e.span, e.value, True)
        if isinstance(e, ast.NullLit):
            return hir.HNullLit(NULL_T, e.span)
        if isinstance(e, ast.Tuple):
            return self.check_tuple(e, expected)
        if isinstance(e, ast.ArrayLit):
            return self.check_array_lit(e, expected)
        if isinstance(e, ast.Index):
            return self.check_index(e)
        if isinstance(e, ast.SliceExpr):
            return self.check_slice(e)
        if isinstance(e, ast.BuiltinCall):
            return self.check_builtin_call(e)
        if isinstance(e, ast.Name) and self.is_builtin_variant(e.ident):
            return self.check_builtin_ctor(e.ident, None, e.span, e.span, expected)
        if isinstance(e, ast.DotName) and e.ident is not None and e.elems is None:
            return self.check_dot_variant(e.ident, None, e.span, e.span, expected)
        if isinstance(e, ast.Name):
            return self.check_name(e)
        if isinstance(e, ast.Paren):
            return self.check_expr(e.inner, expected)
        if isinstance(e, ast.Field) and self.is_error_name(e):
            return self.check_error_name(e, expected)
        if isinstance(e, ast.Field):
            return self.check_field(e)
        if isinstance(e, ast.Call):
            return self.check_call(e, expected)
        if isinstance(e, ast.Match):
            return self.check_match(e, expected)
        if isinstance(e, ast.Try):
            q_span = Span(e.span.file, e.span.end - 1, e.span.end)
            if e.span.expansion is not None:
                q_span = e.span  # a macro-made `?`: the call (D-184)
            return self.check_try(e.operand, q_span, e.span)
        if isinstance(e, ast.Unary):
            return self.check_unary(e, expected)
        if isinstance(e, ast.Binary):
            return self.check_binary(e, expected)
        if isinstance(e, ast.Cast):
            return self.check_cast(e)
        if isinstance(e, ast.StructLit):
            return self.check_struct_lit(e)
        if isinstance(e, ast.RawGroup):
            return self.check_raw_group(e, expected)  # phase 4f (D-181)
        if isinstance(e, ast.Block):
            if (len(e.stmts) == 0 and e.tail is None and not e.is_unsafe and not e.is_comptime):
                return hir.HVoidLit(T.VOID, e.span)
            if e.is_comptime and not self.in_comptime():
                return self.check_comptime_block(e, expected, None)
            return self.check_block(e, expected)
        if isinstance(e, ast.If):
            return self.check_if(e, expected)
        if isinstance(e, ast.While):
            return self.check_while(e)
        if isinstance(e, ast.For):
            return self.check_for(e)
        if isinstance(e, ast.Loop):
            return self.check_loop(e, expected)
        if isinstance(e, ast.Break):
            return self.check_break(e)
        if isinstance(e, ast.Continue):
            return self.check_continue(e)
        if isinstance(e, ast.Return):
            return self.check_return(e)
        if isinstance(e, ast.Closure):
            return self.check_closure(e)
        if isinstance(e, ast.ErrorUnionType) and e.error is None:
            # C-style `!x`: `!T` parses as an error-union type (spec 3).
            inner = source_text(e.ok.span)
            if "\n" in inner or len(inner) > 40:
                inner = "x"
            self.error("N006", f"expected a value, found the error-union type `!{inner}`", e.span,
                       label="`!T` is a type, not negation",
                       help=f"Charmi has no `!` operator: to negate a `bool`, write `not {inner}` "
                            "(the boolean operators are `and`, `or`, `not`)")
            return self.err_expr(e.span)
        if isinstance(e, TYPE_EXPR_NODES):
            return self.check_type_expr(e)
        if isinstance(e, ast.Quote):
            return self.check_quote(e)  # phase 4e (D-172)
        if isinstance(e, ast.DynConvert):
            return self.check_dyn_convert(e)  # phase 4h (D-201)
        why = unsupported_reason(e)
        if why is None:
            why = f"`{type(e).__name__}` expressions are not supported yet"
        # Children of unsupported constructs are not checked: no cascades.
        self.error("T015", "feature not supported yet: " + why, e.span, label="not supported yet")
        return self.err_expr(e.span)

    # -- raw brace arguments and splicing (phase 4f, spec 6.4, D-180..D-188) --

    def raw_ctx(self) -> str:
        """The hygiene context of the tokens of a raw group written here:
        the caller's ("" for code the user wrote), or -- in the body of a
        comptime-only function, a macro's -- its definition context, which a
        splice replaces (decisions D-185)."""
        if self.in_comptime() and self.sym is not None and self.sym.comptime_only:
            return self.hygiene_ctx()
        return ""

    def check_raw_group(self, e: ast.RawGroup, expected: T.Type | None) -> hir.HExpr:
        """A raw ``{ ... }`` argument (spec 6.4's table; decisions D-181): a
        ``comptime Tokens`` parameter takes the token tree between the
        braces, a ``comptime Ast(K)`` one its parse as ``K`` (M001 at the
        offending token, with a label at the whole group), anything else the
        ordinary block -- reporting the errors its parse found then."""
        e.read = True
        if expected is T.TOKENS or isinstance(expected, T.AstType):
            toks = e.trees
            if not isinstance(toks, MC.MTokens):
                toks = MC.raw_trees(e.tokens, self.raw_ctx(), e.span)
                if expected is T.TOKENS:
                    self.c.raw_token_args.append(e.span)
            if expected is T.TOKENS:
                return hir.HMetaValue(T.TOKENS, e.span, toks)
            assert isinstance(expected, T.AstType)
            what = f"parsed as `{expected.kind}`"
            if self.raw_param is not None:
                what = what + f" for parameter `{self.raw_param[1]}` of `{self.raw_param[0]}`"
            if e.trees is None:
                le = MC.first_lex_error(e.tokens)
                if le is not None:
                    assert isinstance(le, LexError)
                    self.error("M001", f"invalid `{expected.kind}` argument: {le.message}", le.span,
                               label="not valid code here", secondary=[Label(e.span, what)],
                               help=f"a `comptime {expected}` parameter takes its `{{ ... }}` argument as Charmi code "
                                    "(spec 6.4, decisions D-181)")
                    return self.err_expr(e.span)
            end: Span | None = None
            if e.close_tok is not None:
                end = e.close_tok.span  # an early end: at the group's `}` (D-181)
            res = MC.parse_tokens(toks, expected.kind, e.span, end)
            if isinstance(res, MC.ParseFailure):
                self.error("M001", f"invalid `{expected.kind}` argument: {res.message}", res.span,
                           label="here", secondary=[Label(e.span, what)],
                           help=f"a `comptime {expected}` parameter takes its `{{ ... }}` argument parsed as one "
                                f"`{expected.kind}` (spec 6.4, decisions D-181)")
                return self.err_expr(e.span)
            return hir.HMetaValue(expected, e.span, res)
        return self.raw_block(e, expected)

    def raw_block(self, e: ast.RawGroup, expected: T.Type | None) -> hir.HExpr:
        """The block reading of a raw group, exactly as if no macro feature
        existed (spec 6.4): the errors its parse found -- a struct-literal
        shape's own, or the block's -- are reported now (D-181)."""
        e.read = True
        if len(e.struct_errors) > 0:
            PR.report_saved(self.diags, e.struct_errors)
            return self.err_expr(e.span)
        if len(e.errors) > 0:
            PR.report_saved(self.diags, e.errors)
        if e.block is None:
            return self.err_expr(e.span)
        return self.check_expr(e.block, expected)

    def raw_struct_errors(self, e: ast.Call) -> bool:
        """A trailing or paren-less group with the struct-literal shape that
        is no struct-literal body, of a call that does not take it as code:
        the struct literal's errors, as before macros (decisions D-181)."""
        if not e.trailing_group or len(e.args) == 0:
            return False
        last = e.args[len(e.args) - 1]
        if not isinstance(last, ast.RawGroup) or len(last.struct_errors) == 0:
            return False
        if self.c.takes_raw_code(e.callee, len(e.args) - 1, self.owner, self.scope):
            return False
        last.read = True
        PR.report_saved(self.diags, last.struct_errors)
        return True

    def macro_call(self, e: ast.Expr) -> ast.Call | None:
        """``e`` is a macro call whose code run-time code splices here: a
        call (also trailing / paren-less) of a function returning `Tokens` /
        `Ast(K)`, or a struct literal ``m { ... }`` naming a macro that
        takes the group (decisions D-181, D-182); None in comptime code,
        where a macro call is an ordinary value."""
        if self.in_comptime():
            return None
        if isinstance(e, ast.StructLit) and e.raw is not None:
            return self.c.struct_macro_call(e, self.owner, self.scope)
        if isinstance(e, ast.Call) and self.c.code_callee(e, self.owner, self.scope) is not None:
            return e
        return None

    def expand_here(self, call: ast.Call, pos: str) -> ast.Node | None:
        sym = self.c.code_callee(call, self.owner, self.scope)
        if sym is None:
            return None
        return self.c.expand_call(call, sym, pos, self.owner, self.scope)

    def block_stmt(self, s: ast.Stmt, stmts: list[hir.HStmt]) -> bool:
        """Check one statement of a block, appending its HIR; a macro call
        in statement position is expanded into block contents spliced in
        place, without a new scope (decisions D-182).  True if it diverges."""
        if isinstance(s, ast.ExprStmt):
            call = self.macro_call(s.expr)
            if call is not None:
                node = self.expand_here(call, "Stmts")
                if not isinstance(node, ast.Block):
                    return False
                div = False
                for s2 in node.stmts:
                    if self.ct_stopped:
                        break
                    if self.block_stmt(s2, stmts):
                        div = True
                if node.tail is not None and not self.ct_stopped:
                    if self.block_stmt(ast.ExprStmt(span=node.tail.span, expr=node.tail), stmts):
                        div = True
                return div
        div = False
        for hs in self.check_stmt(s):
            stmts.append(hs)
            if self.stmt_diverges(hs):
                div = True
        return div

    def compile_error_at(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@compile_error_at(span, msg)`` (spec 6.4 "Errors from macros";
        decisions D-188): comptime code reports C011 with ``msg`` at a
        token's or node's ``Span`` -- in the caller's code for its argument
        tokens -- with a label at this call, when it is evaluated.  The
        evaluation stops there (its type is ``never``), so nothing
        cascades."""
        if len(e.args) != 2 or len(e.kwargs) != 0:
            self.error("T002", "`@compile_error_at` takes two arguments: a `Span` and the message", e.span,
                       label=builtin_args_label(e))
            return self.err_expr(e.span)
        if not self.in_comptime():
            self.error("C008", "`@compile_error_at` is only available in compile-time code", e.span,
                       label="run-time code",
                       help="call it from a macro or other comptime code, with the span of a token or node of "
                            "the code it rejects (spec 6.4, decisions D-188)")
            return self.err_expr(e.span)
        sp = self.expr_to(e.args[0], T.SPAN)
        msg = self.expr_to(e.args[1], BYTES)
        if is_err(sp.ty) or is_err(msg.ty):
            return self.err_expr(e.span)
        return hir.HComptimeBuiltin(T.NEVER, e.span, "compile_error_at", [sp, msg], None)

    # -- code as comptime values (phase 4e, spec 6.4, decisions D-170..D-178) --

    def hygiene_ctx(self) -> str:
        """The hygiene context ``quote`` stamps its tokens with (spec 6.4
        "Hygiene"; ignored until 4f): the defining function's qualified
        name, "" outside one (a constant)."""
        if self.sym is not None:
            return self.sym.qual_name
        if self.hfn is not None:
            return self.hfn.name
        return ""

    def check_quote(self, e: ast.Quote) -> hir.HExpr:
        """``quote { ... }`` (spec 6.4; decisions D-172): a ``Tokens`` value
        made from the template when comptime code runs.  Only comptime code
        may contain one (C008 elsewhere); each splice is a comptime
        expression of the enclosing scope."""
        if not self.in_comptime():
            self.error("C008", "`quote` is used in run-time code", e.span,
                       label="a `quote` makes code, which exists only at compile time",
                       help="build code in comptime code -- a comptime-only function returning `Tokens`, a "
                            "`comptime { }` block or a constant -- and inspect it there; splicing it into the "
                            "program arrives in phase 4f (decisions D-172)")
            return self.err_expr(e.span)
        bad = [False]
        parts = self.quote_parts(e.parts, self.hygiene_ctx(), bad)
        if bad[0]:
            return self.err_expr(e.span)
        return hir.HQuote(T.TOKENS, e.span, parts)

    def quote_parts(self, parts: list, ctx: str, bad: list[bool]) -> list:
        out: list = []
        for p in parts:
            if isinstance(p, ast.QuoteTok):
                tok = p.tok
                assert isinstance(tok, Token)
                out.append(hir.HQuoteTok(MC.MTok(tok, ctx)))
            elif isinstance(p, ast.QuoteGroup):
                out.append(hir.HQuoteGroup(p.delim, self.quote_parts(p.parts, ctx, bad), p.open_tok, p.close_tok))
            elif isinstance(p, ast.QuoteSplice):
                sp = self.quote_splice(p)
                if sp is None:
                    bad[0] = True
                else:
                    out.append(sp)
            elif isinstance(p, ast.QuoteRepeat):
                rp = self.quote_repeat(p, ctx, bad)
                if rp is not None:
                    out.append(rp)
        return out

    def splice_kind(self, t: T.Type) -> str:
        """How a value of ``t`` is spliced ("" if it is not code)."""
        if t is T.TOKENS:
            return "tokens"
        if t is T.TOKEN:
            return "token"
        if t is T.GROUP:
            return "group"
        if isinstance(t, T.AstType):
            return "ast"
        if self.c.meta_b is not None and t is self.c.meta_b.token_tree:
            return "tree"
        return ""

    def quote_splice(self, p: ast.QuoteSplice) -> hir.HQuoteSplice | None:
        """``$path``: a ``Tokens`` / ``Token`` / ``Group`` / ``TokenTree`` /
        ``Ast(K)`` value; anything else is M004 at the splice."""
        h = self.check_expr(p.expr, None)
        if is_err(h.ty):
            return None
        ty0 = h.ty
        if isinstance(ty0, T.RefType) and self.splice_kind(ty0.pointee) != "":
            h = self.auto_deref(h)
        kind = self.splice_kind(h.ty)
        if kind != "":
            return hir.HQuoteSplice(self.use_value(h), kind, p.span, p.nl_before)
        self.report_bad_splice(ty0, p)
        return None

    def repeat_root(self, p: ast.QuoteSplice) -> str:
        """The root of the splice path ``p`` when it denotes the current
        element of an enclosing repetition's slice, else ""."""
        root: ast.Expr = p.expr
        while isinstance(root, ast.Field):
            root = root.base
        if isinstance(root, ast.Name):
            entry = scope_entry(self.scope, root.ident, root.hygiene)
            if isinstance(entry, hir.HLocal) and entry in self.repeat_elems:
                return root.ident
        return ""

    def report_bad_splice(self, t: T.Type, p: ast.QuoteSplice) -> None:
        what = "`$" + source_text(p.expr.span) + "`"
        if is_int(t) or is_comptime_int(t) or is_float(t) or is_comptime_float(t) or isinstance(t, T.BoolType) \
                or isinstance(t, T.RangeType) or is_byte_string(t):
            help = (f"make a literal token from it with `std.meta.lit({source_text(p.expr.span)})` and splice that "
                    "(decisions D-172)")
            root = self.repeat_root(p)
            if root != "":
                # Inside `$( ... )*` the root is each element of the slice
                # (decisions D-172, D-179): `lit` belongs to each element.
                help = (f"in this repetition `{root}` is each element of the slice, so each `{t}` needs its own "
                        f"literal: build a `[]Tokens` of `std.meta.lit(..)` values from `{root}` first and repeat "
                        "over that (decisions D-172)")
            self.error("M004", f"cannot splice {what} of type `{t}`: it is a value, not code", p.span,
                       label="not `Tokens`, a token or an `Ast`", help=help)
            return
        if isinstance(t, T.TypeType):
            self.error("M004", f"cannot splice the type {what}: types are not spliceable in v1", p.span,
                       label="a `type` value",
                       help="splice the tokens that name the type instead (`quote { u8 }`, or a `Tokens` the "
                            "macro received) (decisions D-172)")
            return
        if slice_elem_type(t) is not None:
            self.error("M004", f"cannot splice the slice {what} of type `{t}` outside `$( ... )*`", p.span,
                       label="a slice is spliced element by element",
                       help=f"repeat over its elements: `$( ${source_text(p.expr.span)} )*` (decisions D-172)")
            return
        self.error("M004", f"cannot splice {what} of type `{t}`: it is not code", p.span,
                   label="not `Tokens`, a token or an `Ast`",
                   help="only `Tokens`, `Token`, `Group`, `TokenTree` and `Ast(K)` values can be spliced "
                        "(decisions D-172)")

    def quote_repeat(self, p: ast.QuoteRepeat, ctx: str, bad: list[bool]) -> hir.HQuoteRepeat | None:
        """``$( ... )*`` (decisions D-172, Rust `macro_rules` semantics):
        every splice root that is a comptime slice (``[]T``, ``[N]T``,
        ``&[N]T``) drives the repetition and denotes its current element
        inside it; other roots repeat unchanged; a nested repetition
        iterates one slice level further.  A body that names no slice is
        M004."""
        roots: list[ast.Name] = []
        collect_splice_roots(p.parts, roots)
        inner = R.LocalScope(self.scope)
        drivers: list[hir.HExpr] = []
        elems: list[hir.HLocal] = []
        failed = False
        for root in roots:
            if self.quiet_slice_elem(root.ident, root.hygiene) is None:
                continue
            hd = self.check_name(root)
            if is_err(hd.ty):
                failed = True
                continue
            hd = self.auto_deref(hd)
            et = slice_elem_type(hd.ty)
            if et is None:
                continue
            if isinstance(hd.ty, T.ArrayType):
                hd = self.use_value(hd)
            local = self.new_local(root.ident, et, False, root.span)
            local.hygiene = root.hygiene
            inner.define(R.hkey(root.ident, root.hygiene), local)
            drivers.append(hd)
            elems.append(local)
            self.repeat_elems.add(local)
        if failed:
            bad[0] = True
            return None
        if len(drivers) == 0:
            self.error("M004", "this repetition names no comptime slice to repeat over", p.open_span,
                       label="`$( ... )*` without a slice",
                       help="a repetition emits its body once per element of the slices its splices name: "
                            "`$( $xs, )*` with `xs: []Tokens`; `Tokens` values never drive one (decisions D-172)")
            bad[0] = True
            return None
        saved = self.scope
        self.scope = inner
        parts = self.quote_parts(p.parts, ctx, bad)
        self.scope = saved
        return hir.HQuoteRepeat(parts, drivers, elems, p.open_span, p.close_span)

    def quiet_slice_elem(self, name: str, hyg: int = 0) -> T.Type | None:
        """The element type of the comptime slice ``name`` denotes (a
        local, a comptime parameter, a constant), None if it is no slice --
        without reporting anything (the splice reports its own errors)."""
        entry = scope_entry(self.scope, name, hyg)
        ty: T.Type | None = None
        if isinstance(entry, hir.HLocal):
            ty = entry.ty
        elif isinstance(entry, R.ConstValue):
            ty = entry.ty
        elif entry is None:
            sym = self.c.lookup_name(name, None, hyg)
            if isinstance(sym, R.ConstSymbol):
                cv = self.c.eval_const(sym, None)
                ty = cv.ty
        if ty is None or is_err(ty):
            return None
        while isinstance(ty, T.RefType) and not isinstance(ty.pointee, T.ArrayType):
            ty = ty.pointee
        return slice_elem_type(ty)

    def meta_api_help(self, t: T.Type) -> str:
        if t is T.TOKENS:
            return "`Tokens` has the methods " + ", ".join("`" + m[0] + "`" for m in MC.TOKENS_METHODS)
        if t is T.TOKEN:
            return "a `Token` has the fields " + ", ".join("`" + m[0] + "`" for m in MC.TOKEN_FIELDS) + \
                " and the method `to_text()`"
        if t is T.GROUP:
            return "a `Group` has the fields " + ", ".join("`" + m[0] + "`" for m in MC.GROUP_FIELDS) + \
                " and the method `to_text()`"
        if t is T.SPAN:
            return "a `Span` has the fields " + ", ".join("`" + m[0] + "`" for m in MC.SPAN_FIELDS)
        return ("an `Ast(K)` has the fields " + ", ".join("`" + m[0] + "`" for m in MC.AST_FIELDS)
                + " and the methods " + ", ".join("`" + m[0] + "`" for m in MC.AST_METHODS))

    def check_meta_field(self, e: ast.Field, cur: hir.HExpr, st: T.Type) -> hir.HExpr:
        """The field-like members of code values (decisions D-173, D-176):
        ``tok.kind`` / ``text`` / ``span`` / ``escaped``, ``g.delim`` /
        ``tokens`` / ``span``, ``node.kind_of`` / ``children`` / ``span``,
        ``sp.line`` / ``col`` / ``file``.  Read-only values."""
        mb = self.c.meta()
        name = e.name
        ty: T.Type | None = None
        op = ""
        if st is T.TOKEN:
            op = "token." + name
            if name == "kind":
                ty = mb.token_kind
            elif name == "text":
                ty = BYTES
            elif name == "span":
                ty = T.SPAN
            elif name == "escaped":
                ty = T.BOOL
        elif st is T.GROUP:
            op = "group." + name
            if name == "delim":
                ty = mb.delimiter
            elif name == "tokens":
                ty = T.TOKENS
            elif name == "span":
                ty = T.SPAN
        elif st is T.SPAN:
            op = "span." + name
            if name == "line" or name == "col":
                ty = T.U32
            elif name == "file":
                ty = BYTES
        elif isinstance(st, T.AstType):
            op = "ast." + name
            if name == "kind_of":
                ty = mb.node_kind
            elif name == "children":
                ty = T.SliceType(mb.ast_child, False)
            elif name == "span":
                ty = T.SPAN
        if ty is None:
            help = self.meta_api_help(st)
            if self.meta_method_type(st, name) is not None:
                help = f"`{name}` is a method: call it with `.{name}()` (decisions D-173)"
            self.error("N003", f"no field `{name}` on type `{st}`", e.name_span, label="unknown field", help=help)
            return self.err_expr(e.span)
        return hir.HMeta(ty, e.span, op, [self.use_value(cur)])

    def code_readonly_reason(self, h: hir.HExpr) -> str:
        """Why the code value ``h`` (no place) cannot be borrowed mutably
        (decisions D-173, D-179)."""
        if isinstance(h, hir.HMetaValue) or isinstance(h, hir.HOpaque):
            return "a constant or comptime parameter: its value is fixed"
        if isinstance(h, hir.HMeta) and is_meta_field_op(h.op):
            return "a read-only field of a code value"
        return "a temporary value: what is pushed would be lost with it"

    def meta_method_type(self, st: T.Type, name: str) -> str | None:
        if st is T.TOKENS:
            for m in MC.TOKENS_METHODS:
                if m[0] == name:
                    return m[1]
            return None
        if st is T.TOKEN or st is T.GROUP:
            if name == "to_text":
                return "fn to_text(self: &Self) []u8"
            return None
        if isinstance(st, T.AstType):
            for m in MC.AST_METHODS:
                if m[0] == name:
                    return m[1]
        return None

    def check_meta_method(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr, cur: hir.HExpr,
                          st: T.Type) -> hir.HExpr:
        """The built-in methods of code values (spec 6.4; decisions D-173,
        D-176), like ``xs.get`` / ``xs.slice`` (D-072): ``hir.HMeta``
        evaluated by the interpreter."""
        mb = self.c.meta()
        name = callee.name
        sig = self.meta_method_type(st, name)
        if sig is None:
            help = self.meta_api_help(st)
            if (st is T.TOKEN or st is T.GROUP or st is T.SPAN or isinstance(st, T.AstType)) and \
                    name in ("kind", "text", "span", "escaped", "delim", "tokens", "kind_of", "children", "line",
                             "col", "file"):
                help = f"`{name}` is a field: write `.{name}` without parentheses (decisions D-173)"
            self.error("N004", f"no method named `{name}` on type `{st}`", callee.name_span,
                       label="method not found", help=help)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        want = 0
        if name in ("get", "concat", "push", "parse"):
            want = 1
        elif name == "slice":
            want = 2
        if len(e.args) != want:
            what = "no arguments" if want == 0 else ("1 argument" if want == 1 else f"{want} arguments")
            self.error("T002", f"`{name}` takes {what} but {len(e.args)} {'was' if len(e.args) == 1 else 'were'} "
                       "given", e.span, label=f"expected {what}", help=f"`{sig}` (decisions D-173)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if st is T.TOKENS:
            if name == "push":
                rt = recv.ty
                if not (isinstance(rt, T.RefType) and rt.mut and rt.pointee == st) and not hir.is_place(cur):
                    # `push` changes the `Tokens` it is called on: on a
                    # constant, a read-only field or a temporary the token
                    # would go to a copy and be lost (decisions D-173, D-179).
                    self.error("T006", f"cannot borrow `{source_text(callee.base.span)}` as mutable for method "
                               "`push`", callee.base.span, label=self.code_readonly_reason(cur),
                               help="push to a `var` holding the tokens -- `var t = ...  t.push(x)` -- or through "
                                    "a `&mut Tokens` (decisions D-173)")
                    self.infer_unused_args(e.args)
                    return self.err_expr(e.span)
                receiver = self.adjust_receiver(recv, cur, st, "mut", callee.base.span, name)
                arg = self.expr_to(e.args[0], mb.token_tree)
                if is_err(arg.ty):
                    return self.err_expr(e.span)
                return hir.HMeta(T.VOID, e.span, "tokens.push", [receiver, arg])
            r = self.use_value(cur)
            if name == "parse":
                kind = self.parse_kind_arg(e.args[0], callee)
                if kind == "":
                    return self.err_expr(e.span)
                ty = self.c.result_of(T.ast_type(kind), mb.parse_error)
                return hir.HMeta(ty, e.span, "tokens.parse", [r], kind)
            args: list[hir.HExpr] = [r]
            ty2: T.Type = T.VOID
            if name == "len":
                ty2 = T.USIZE
            elif name == "get":
                args.append(self.expr_to(e.args[0], T.USIZE))
                ty2 = self.c.option_of(mb.token_tree)
            elif name == "slice":
                args.append(self.expr_to(e.args[0], T.USIZE))
                args.append(self.expr_to(e.args[1], T.USIZE))
                ty2 = self.c.option_of(T.TOKENS)
            elif name == "concat":
                args.append(self.expr_to(e.args[0], T.TOKENS))
                ty2 = T.TOKENS
            elif name == "span":
                ty2 = T.SPAN
            elif name == "to_text":
                ty2 = BYTES
            for a in args:
                if is_err(a.ty):
                    return self.err_expr(e.span)
            return hir.HMeta(ty2, e.span, "tokens." + name, args)
        r2 = self.use_value(cur)
        if st is T.TOKEN:
            return hir.HMeta(BYTES, e.span, "token.to_text", [r2])
        if st is T.GROUP:
            return hir.HMeta(BYTES, e.span, "group.to_text", [r2])
        ty3: T.Type = BYTES
        if name == "as_ident" or name == "as_lit":
            ty3 = self.c.option_of(T.TOKEN)
        elif name == "as_call":
            ty3 = self.c.option_of(mb.call_node)
        elif name == "as_binary":
            ty3 = self.c.option_of(mb.binary_node)
        elif name == "as_field":
            ty3 = self.c.option_of(mb.field_node)
        elif name == "to_tokens":
            ty3 = T.TOKENS
        return hir.HMeta(ty3, e.span, "ast." + name, [r2])

    def parse_kind_arg(self, a: ast.Expr, callee: ast.Field) -> str:
        """The ``AstKind`` argument of ``toks.parse(K)``: a comptime argument
        known when the call is checked, since the result type ``Ast(K)``
        depends on it (C008 for a run-time value or a local of the comptime
        code around it; decisions D-175).  "" after an error."""
        mb = self.c.meta()
        outer_ct = self.in_comptime()
        saved = self.enter_ct_region()
        self.ct_param = Label(callee.name_span, "the comptime parameter `K` of `parse`")
        self.ct_param_in_ct = outer_ct
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = self.expr_to(a, mb.ast_kind)
        self.leave_ct_region(saved)
        res = self.c.finish_comptime(h, first, errors_before, a.span, "evaluating the `AstKind` of `parse`")
        if not res.ok or not isinstance(res.value, CT.VEnum):
            return ""
        k = res.value.variant
        if k < 0 or k >= len(T.AST_KIND_NAMES):
            return ""
        return T.AST_KIND_NAMES[k]

    def check_intrinsic_call(self, e: ast.Call, sym: R.FnSymbol, pre: list[hir.HExpr]) -> hir.HExpr:
        """A call of a std intrinsic (decisions D-173): ``hir.HMeta`` whose
        ``op`` is the intrinsic's name, evaluated by the interpreter.  Its
        arguments are checked against the declared parameter types; an
        ``anytype`` parameter (``std.meta.lit(v)``) takes an integer, a
        float, a `bool` or a `[]u8` / `&[N]u8` (M004 for another type).  In
        run-time code the call is T015 like any macro until 4f."""
        hfn = sym.hfn
        if hfn is None or sym.body_errors:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)  # a declaration with another signature (T001 there, D-179)
        given = len(pre) + len(e.args)
        want = len(hfn.params)
        if given != want:
            plural = "" if want == 1 else "s"
            self.error("T002", f"`{sym.qual_name}` takes {want} argument{plural} but {given} "
                       f"{'was' if given == 1 else 'were'} given", e.span, label=f"expected {want} argument{plural}")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if not self.in_comptime():
            if T.is_code_type(hfn.ret):
                self.c.report_splice_later(sym, e.span)
            else:
                self.error("C008", f"`{sym.qual_name}` makes a `{hfn.ret}`, which exists only at compile time",
                           e.span, label="used in run-time code",
                           help="call it from a macro or other comptime code (spec 6.4, decisions D-185)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        args: list[hir.HExpr] = list(pre)
        ok = True
        i = len(pre)
        for a in e.args:
            pt = hfn.params[i].ty
            if isinstance(pt, T.AnyValueType):
                h = self.operand_value(a, None)
                if is_err(h.ty):
                    ok = False
                else:
                    t = h.ty
                    if not (is_int(t) or is_comptime_int(t) or is_float(t) or is_comptime_float(t)
                            or isinstance(t, T.BoolType) or isinstance(t, T.RangeType) or is_byte_string(t)):
                        self.error("M004", f"`{sym.qual_name}` cannot make a literal from a value of type `{t}`",
                                   e.span, label="not an integer, float, `bool` or string",
                                   help="`std.meta.lit(v)` makes one literal token from an integer, a float, a "
                                        "`bool` or a `[]u8` (decisions D-173)")
                        ok = False
                    h = self.use_value(h)
            else:
                h = self.expr_to(a, pt)
                if is_err(h.ty):
                    ok = False
            args.append(h)
            i += 1
        if not ok:
            return self.err_expr(e.span)
        return hir.HMeta(hfn.ret, e.span, sym.intrinsic, args, "", self.hygiene_ctx())

    def check_type_expr(self, e: ast.Expr) -> hir.HExpr:
        """A type expression used as a value (phase 4b, decisions D-145): in
        comptime code a `type` value -- a ``struct`` / ``enum`` expression an
        ``HTypeExpr`` that makes a new type each time it is evaluated (D-146)
        -- and C008 in run-time code."""
        if isinstance(e, ast.UnionType):
            self.c.union_unsupported(e.span)
            return self.err_expr(e.span)
        if not self.in_comptime():
            what = "`" + source_text(e.span) + "`"
            if "\n" in what or len(what) > 42:
                what = "expression"
            return self.runtime_type_expr(e, what)
        if isinstance(e, ast.StructType) or isinstance(e, ast.EnumType) or isinstance(e, ast.InterfaceType):
            return self.type_expr_value(e)
        dyn = self.dynamic_type(e)
        if dyn is not None:
            return dyn
        t = self.eval_type(e)
        if is_err(t):
            return self.err_expr(e.span)
        return hir.HTypeValue(T.TYPE, e.span, t)

    def names_ct_local(self, e: ast.Expr) -> bool:
        """The type expression ``e`` (in comptime code) names a local of
        that code -- a `type` value (``var t: type``) or an array length --,
        so its type is only known when the code runs (decisions D-153)."""
        e = unparen(e)
        if isinstance(e, ast.Name):
            return isinstance(scope_entry(self.scope, e.ident, e.hygiene), hir.HLocal)
        if isinstance(e, ast.ArrayType):
            # The length is an expression: `[n]u8`, `[t.size]u8` (D-161).
            return self.mentions_local(e.length) or self.names_ct_local(e.elem)
        if isinstance(e, ast.SliceType):
            return self.names_ct_local(e.elem)
        if isinstance(e, ast.OptionalType):
            return self.names_ct_local(e.inner)
        if isinstance(e, ast.ErrorUnionType):
            return (self.names_ct_local(e.ok) or (e.error is not None and self.names_ct_local(e.error)))
        if isinstance(e, ast.PtrType):
            return self.names_ct_local(e.pointee)
        if isinstance(e, ast.FnTypeExpr):
            for pe in e.params:
                if self.names_ct_local(pe):
                    return True
            return e.ret is not None and self.names_ct_local(e.ret)
        return False

    def type_operand(self, e: ast.Expr) -> hir.HExpr:
        """A part of a type expression built when comptime code runs: a
        `type` value (decisions D-153)."""
        inner = unparen(e)
        if not self.names_ct_local(inner):
            t = self.eval_type(inner)
            if is_err(t):
                return self.err_expr(e.span)
            return hir.HTypeValue(T.TYPE, e.span, t)
        if isinstance(inner, ast.Name):
            h = self.check_name(inner)
            if is_err(h.ty):
                return h
            if not isinstance(h.ty, T.TypeType):
                self.error("T001", f"expected a type, found `{inner.ident}` of type `{h.ty}`", e.span,
                           label="expected a type")
                return self.err_expr(e.span)
            return h
        dyn = self.dynamic_type(inner)
        if dyn is None:
            self.error("N005", "expected a type, found an expression", e.span, label="not a type")
            return self.err_expr(e.span)
        return dyn

    def dynamic_type(self, e: ast.Expr) -> hir.HExpr | None:
        """A type expression in comptime code that names a comptime local
        (``[2]t``, ``?t``, ``[n]u8`` with ``var t: type`` / ``var n``): built
        when the code runs (``hir.HTypeOp``, decisions D-153); None when it
        names none (``eval_type`` makes it now).  ``&t``, ``*t`` and ``(t,
        t)`` stay values (a borrow, a dereference, a tuple of types)."""
        e = unparen(e)
        if not self.names_ct_local(e):
            return None
        parts: list[hir.HExpr] = []
        if isinstance(e, ast.ArrayType):
            n = self.expr_to(e.length, T.USIZE)
            elem = self.type_operand(e.elem)
            if is_err(n.ty) or is_err(elem.ty):
                return self.err_expr(e.span)
            return hir.HTypeOp(T.TYPE, e.span, "array", [elem], n)
        if isinstance(e, ast.SliceType) or isinstance(e, ast.OptionalType) or isinstance(e, ast.PtrType):
            if isinstance(e, ast.SliceType) and e.mut:
                return None  # T015 from `eval_type`
            sub = e.inner if isinstance(e, ast.OptionalType) else (e.elem if isinstance(e, ast.SliceType)
                                                                    else e.pointee)
            h = self.type_operand(sub)
            if is_err(h.ty):
                return self.err_expr(e.span)
            op = "option" if isinstance(e, ast.OptionalType) else ("slice" if isinstance(e, ast.SliceType) else "ptr")
            mut = isinstance(e, ast.PtrType) and e.mut
            return hir.HTypeOp(T.TYPE, e.span, op, [h], None, mut)
        if isinstance(e, ast.ErrorUnionType):
            if e.error is None:
                return None  # `!T` outside a signature: T015 from `eval_type`
            ok = self.type_operand(e.ok)
            err = self.type_operand(e.error)
            if is_err(ok.ty) or is_err(err.ty):
                return self.err_expr(e.span)
            return hir.HTypeOp(T.TYPE, e.span, "result", [ok, err])
        if isinstance(e, ast.FnTypeExpr):
            if e.is_extern_c or e.variadic:
                return None
            for pe in e.params:
                h = self.type_operand(pe)
                if is_err(h.ty):
                    return self.err_expr(e.span)
                parts.append(h)
            if e.ret is None:
                parts.append(hir.HTypeValue(T.TYPE, e.span, T.VOID))
            else:
                h = self.type_operand(e.ret)
                if is_err(h.ty):
                    return self.err_expr(e.span)
                parts.append(h)
            return hir.HTypeOp(T.TYPE, e.span, "fn", parts)
        return None

    def runtime_type_expr(self, e: ast.Expr, what: str) -> hir.HExpr:
        self.error("C008", f"the type {what} is used as a run-time value", e.span,
                   label="a type exists only at compile time",
                   help="types are values of the comptime-only type `type`: pass them to `comptime` parameters, or "
                        "use them in `comptime` code (decisions D-145)")
        return self.err_expr(e.span)

    def type_expr_value(self, e: ast.Expr) -> hir.HExpr:
        """``struct { .. }`` / ``enum { .. }`` in comptime code (decisions
        D-146): evaluated later, each time a new type whose body sees this
        scope and the comptime locals visible here."""
        locals: list[hir.HLocal] = []
        seen: set[str] = set()
        sc: R.LocalScope | None = self.scope
        while sc is not None:
            for name, entry in sc.names.items():
                if name in seen:
                    continue
                seen.add(name)
                if isinstance(entry, hir.HLocal):
                    locals.append(entry)
            sc = sc.parent
        exported = False
        package_exported = False
        fsym = self.sym
        if fsym is not None and fsym.template is not None:
            fsym = fsym.template
        if fsym is not None:
            # Exported iff the constructor is `pub` (D-146 (c)).
            exported = fsym.is_pub
            package_exported = fsym.is_pub or fsym.pub_package
        return hir.HTypeExpr(T.TYPE, e.span, e, self.scope, self.c.scope, self.owner, locals, exported,
                             package_exported)

    def check_int_lit(self, e: ast.IntLit, negate: bool) -> hir.HExpr:
        value = e.value
        if negate:
            value = -value
        if e.suffix is None:
            return hir.HIntLit(T.COMPTIME_INT, e.span, value)
        if e.suffix in T.INT_TYPES:
            ty = T.INT_TYPES[e.suffix]
            if not ty.contains(value):
                self.error("T004", f"integer {value} does not fit in `{ty}`", e.span,
                           label=f"out of range for `{ty}` ({range_text(ty)})")
            return hir.HIntLit(ty, e.span, value)
        if e.suffix == "f32" or e.suffix == "f64":
            fty = T.F32 if e.suffix == "f32" else T.F64
            return self.float_lit_to(hir.HFloatLit(T.COMPTIME_FLOAT, e.span, float(value)), fty, e.span)
        self.error("T001", f"unknown integer literal suffix `{e.suffix}`", e.span)
        return self.err_expr(e.span)

    def check_float_lit(self, e: ast.FloatLit, negate: bool) -> hir.HExpr:
        value = e.value
        if negate:
            value = -value
        if math.isinf(value) or math.isnan(value):
            self.error("T004", "float literal is out of range for `f64`", e.span,
                       label="too large for `f64`")
            return self.err_expr(e.span)
        lit = hir.HFloatLit(T.COMPTIME_FLOAT, e.span, value)
        if e.suffix == "f32":
            if e.text != "":
                # Rounded once from the decimal text (decisions D-056).
                v32 = decimal_to_f32(e.text)
                if negate:
                    v32 = -v32
                if math.isinf(v32):
                    self.error("T004", f"float constant {float_text(value)} is out of range for `f32`", e.span,
                               label="too large for `f32`")
                return hir.HFloatLit(T.F32, e.span, v32)
            return self.float_lit_to(lit, T.F32, e.span)
        if e.suffix == "f64":
            return hir.HFloatLit(T.F64, e.span, value)
        return lit

    def const_to_expr(self, v: R.ConstValue, span: Span, name: str) -> hir.HExpr:
        if v.kind == "value" and v.ty is not None:
            if not self.in_comptime() and contains_comptime_only(v.ty):
                self.error("C008", f"the constant `{name}` has the comptime-only type `{v.ty}`, so it cannot be "
                           "used at run time", span, label="a value that exists only at compile time",
                           help="read it in comptime code and keep a run-time part of it in another constant: "
                                f"{runtime_part_example(name, v.ty)} (decisions D-137, D-144)")
                return self.err_expr(span)
            return self.c.const_value_hir(v, span)  # phase 4a, decisions D-140
        if v.kind == "int" and isinstance(v.ty, T.RangeType):
            # A constant of a `Range` type: its integer, known in range (D-120).
            return hir.HCoerce(v.ty, span, hir.HIntLit(v.ty.base, span, v.int_value), "range")
        if v.kind == "int" and v.ty is not None:
            return hir.HIntLit(v.ty, span, v.int_value)
        if v.kind == "float" and v.ty is not None:
            return hir.HFloatLit(v.ty, span, v.float_value)
        if v.kind == "bool":
            return hir.HBoolLit(T.BOOL, span, v.bool_value)
        if v.kind == "type" and v.type_value is not None:
            return self.type_value(v.type_value, span, f"`{name}`")
        if v.kind == "runtime":
            # A local of a type constructor's body without a compile-time
            # value, used by the type it made (decisions D-146).
            self.report_runtime_value(f"`{name}`", v.decl_span, span)
            return self.err_expr(span)
        if v.kind == "opaque" and v.ty is not None:
            return hir.HOpaque(T.ANY_FREE, span)  # a comptime value parameter in the pre-check (D-148)
        return self.err_expr(span)

    def type_value(self, t: T.Type, span: Span, what: str) -> hir.HExpr:
        """A type used as a value (phase 4b, spec 3, 6.1, decisions D-145):
        a value of type `type` in comptime code, C008 in run-time code (a type
        exists only at compile time)."""
        if is_err(t):
            return self.err_expr(span)
        if self.in_comptime():
            return hir.HTypeValue(T.TYPE, span, t)
        self.error("C008", f"the type {what} is used as a run-time value", span,
                   label="a type exists only at compile time",
                   help="types are values of the comptime-only type `type`: pass them to `comptime` parameters, or "
                        "use them in `comptime` code (decisions D-145)")
        return self.err_expr(span)

    def check_name(self, e: ast.Name) -> hir.HExpr:
        name = e.ident
        if name == "_":
            return self.topic_ref(e.span, e.hygiene)
        entry = scope_entry(self.scope, name, e.hygiene)
        key = R.hkey(name, e.hygiene)
        if isinstance(entry, hir.HLocal):
            if self.runtime_local(key):
                self.report_runtime_value(f"`{name}`", entry.span, e.span, name)
                return self.err_expr(e.span)
            return hir.HLocalRef(entry.ty, e.span, entry)
        if isinstance(entry, CaptureEntry):
            if self.runtime_local(key):
                # A capture is a run-time value of the closure (D-139):
                # named as written, not as the closure's hidden receiver.
                self.report_runtime_value(f"the capture `{name}`", entry.decl_span, e.span)
                return self.err_expr(e.span)
            return self.capture_expr(entry, e.span)
        if isinstance(entry, Uncaptured):
            self.report_uncaptured(entry, e.span)
            return self.err_expr(e.span)
        if isinstance(entry, R.ConstValue):
            return self.const_to_expr(entry, e.span, name)
        if name == "Self" and self.c.self_owner(self.owner, e.hygiene) is not None:
            so = self.c.self_owner(self.owner, e.hygiene)
            assert so is not None
            return self.type_value(so, e.span, "`Self`")
        sym = self.c.lookup_name(name, e.span, e.hygiene)
        if sym is not None:
            return self.symbol_value(sym, e.span, name)
        if name in T.PRIMITIVES:
            return self.type_value(T.PRIMITIVES[name], e.span, f"`{name}`")
        soft = self.c.soft_builtin_type(name, e.span)
        if soft is not None:
            return self.type_value(soft, e.span, f"`{name}`")  # `TypeKind`, `Field`, ... (D-154)
        sig = self.c.sig_param_spans
        if self.hfn is None and sig is not None and name in sig:
            # A type in a signature naming an earlier (run-time) parameter:
            # `fn f(n: usize, a: [n]u8)` (D-139, D-144).
            self.report_runtime_value(f"the parameter `{name}`", sig[name], e.span)
            return self.err_expr(e.span)
        self.error("N001", f"cannot find value `{name}` in this scope", e.span, label="not found")
        return self.err_expr(e.span)

    def symbol_value(self, sym: R.Symbol, span: Span, text: str) -> hir.HExpr:
        """A module-level symbol used as a value (``MAX``, ``util.MAX``)."""
        if isinstance(sym, R.ConstSymbol):
            v = self.c.eval_const(sym, span)
            return self.const_to_expr(v, span, text)
        if isinstance(sym, R.FnSymbol):
            return self.fn_value(sym, span, text)
        if isinstance(sym, R.ExternFnSymbol):
            self.error("T015", f"extern function `{text}` cannot be used as a value", span,
                       label="not a Charmi function",
                       help=f"call it inside `unsafe`, or wrap it in a Charmi function; C function pointers "
                            "(`extern \"c\" fn` types) arrive in phase 6 (decisions D-090)")
            return self.err_expr(span)
        if isinstance(sym, R.ImportSymbol):
            self.error("N014", f"expected a value, found module `{text}`", span, label="a module",
                       help=f"name an item of the module: `{text}.name` (decisions D-086)")
            return self.err_expr(span)
        return self.err_expr(span)

    def auto_deref(self, h: hir.HExpr) -> hir.HExpr:
        while isinstance(h.ty, T.RefType):
            h = hir.HDeref(h.ty.pointee, h.span, h)
        return h

    def check_field(self, e: ast.Field, paren_callee: bool = False) -> hir.HExpr:
        """``base.name`` as a value.  ``paren_callee``: it is the callee
        ``(s.f)(x)``, which reads the field (only the hint differs)."""
        if e.name == "Error" and self.c.path_fn_symbol(e.base, self.owner, self.scope) is not None:
            # `f.Error`, the inferred error set of `f`, as a value: a type
            # (a comptime type argument, decisions D-124, D-145, D-153).
            et = self.type_path(e)
            if et is not None:
                return self.type_value(et, e.span, "`" + source_text(e.span) + "`")
        tp = self.type_path(e.base)
        if tp is not None:
            return self.check_assoc_value(tp, e)
        base_e = unparen(e.base)
        if (not isinstance(base_e, ast.Name) and not isinstance(base_e, ast.Field)
                and not isinstance(base_e, ast.Call) and self.c.is_type_like(base_e, self.owner, self.scope)):
            # `([4]u8).size`, `(?u32).name`, `(&T).align`: a compound type's
            # reflection members (phase 4c, D-154).
            if self.in_comptime() and self.names_ct_local(base_e):
                return self.reflect_value_member(self.check_type_expr(base_e), e)
            bt = self.eval_type(base_e)
            if is_err(bt):
                return self.err_expr(e.span)
            return self.check_assoc_value(bt, e)
        sv = self.c.static_path(e, self.owner, self.scope, False, self.precheck)
        if sv is not None:
            # `f.name` of a `comptime for` element, `T.fields[0].offset`,
            # `T.fields.len`: data known when this code is checked (D-154).
            if sv.failed:
                return self.err_expr(e.span)
            return self.static_hir(sv.value, sv.ty, e.span, "`" + source_text(e.span) + "`")
        isym = self.c.import_of(e.base, self.scope)
        if isym is not None:
            msym = self.c.module_member(isym, e.name, e.name_span)
            if msym is None:
                return self.err_expr(e.span)
            return self.symbol_value(msym, e.span, source_text(e.span))
        base = self.check_expr(e.base, None)
        if is_err(base.ty):
            return self.err_expr(e.span)
        if is_never(base.ty):
            return base  # `(return 1).0` diverges at its base (spec 3, D-063)
        if isinstance(base.ty, T.TypeType):
            return self.reflect_value_member(base, e)  # a type comptime code computes (D-154)
        if not hir.is_place(base) and T.is_linear(base.ty):
            self.error("L006", f"linear temporary of type `{base.ty}` is discarded after reading `{e.name}`",
                       base.span, label="this value is never consumed",
                       help="bind it with `let` first (decisions D-026)")
            return self.err_expr(e.span)
        cur = self.auto_deref(base)
        st = cur.ty
        if isinstance(st, T.DynType):
            return self.check_view_const(e, cur, st)  # a constant through a view (phase 4h, D-201)
        if self.constrained_misuse(st, f"the field `{e.name}`", e.name_span):
            return self.err_expr(e.span)  # fields are no interface members (phase 4g, D-196)
        if is_opaque(st):
            return self.opaque_op(e.span, [cur], [], None)  # a member in the generic pre-check (D-148)
        if T.is_meta(st):
            return self.check_meta_field(e, cur, st)  # phase 4e (D-173, D-176)
        if T.closure_info(st) is not None:
            self.error("N003", f"no field `{e.name}` on closure type `{st}`", e.name_span,
                       label="unknown field",
                       help="a closure's captures are private to its body; call it with `c(...)` (decisions D-091)")
            return self.err_expr(e.span)
        if isinstance(st, T.StructType):
            idx = st.field_index(e.name)
            if idx is None:
                hint = None
                if e.name in st.assoc:
                    hint = f"`{e.name}` is an associated function; call it with `(...)`"
                    if paren_callee:
                        base_text = source_text(e.base.span)
                        if "\n" in base_text or len(base_text) > 30:
                            base_text = "x"
                        hint = (f"`{e.name}` is a method, not a field: call it as `{base_text}.{e.name}(...)`, "
                                f"without parentheses around `{base_text}.{e.name}` (decisions D-096)")
                self.error("N003", f"no field `{e.name}` on type `{st}`", e.name_span,
                           label="unknown field", help=line_start_help(e, hint))
                return self.err_expr(e.span)
            if not self.c.field_visible(st, idx):
                self.c.report_private_field(st, idx, e.name_span)
                return self.err_expr(e.span)
            fty = st.fields[idx].ty
            return hir.HField(fty, e.span, cur, idx, e.name)
        if isinstance(st, T.TupleType):
            return self.tuple_field(cur, st, e)
        if isinstance(st, T.ArrayType):
            return self.array_field(cur, st, e)
        if isinstance(st, T.SliceType):
            return self.slice_field(cur, st, e)
        if is_err(st):
            return self.err_expr(e.span)
        hint = None
        if isinstance(st, T.RawPtrType):
            hint = "dereference the raw pointer explicitly inside `unsafe`: `(*p).field`"
        at = e.span
        if e.line_start:
            at = e.name_span  # the `.Name` line, not the expression before it
        self.error("T014", f"type `{base.ty}` has no fields", at, label=f"no field `{e.name}`",
                   help=line_start_help(e, hint))
        return self.err_expr(e.span)

    def tuple_field(self, cur: hir.HExpr, tt: T.TupleType, e: ast.Field) -> hir.HExpr:
        """``t.0``, ``t.1``, ... (decisions D-059)."""
        idx = -1
        if len(e.name) > 0 and e.name.isdigit() and (len(e.name) == 1 or e.name[0] != "0"):
            idx = int(e.name)
        if idx < 0 or idx >= len(tt.elems):
            last = len(tt.elems) - 1
            self.error("N003", f"no field `{e.name}` on tuple type `{tt}`", e.name_span, label="unknown field",
                       help=line_start_help(e, f"the fields of a {len(tt.elems)}-tuple are `.0` to `.{last}`"))
            return self.err_expr(e.span)
        return hir.HField(tt.elems[idx], e.span, cur, idx, e.name)

    def array_field(self, cur: hir.HExpr, at: T.ArrayType, e: ast.Field) -> hir.HExpr:
        """``xs.len`` (a compile-time constant) and ``xs.ptr`` (a raw pointer;
        making it is safe, using it is unsafe; decisions D-057, D-060)."""
        if e.name == "len":
            lit = hir.HIntLit(T.USIZE, e.span, at.length)
            root: hir.HExpr | None = cur
            if hir.is_place(cur):
                root = place_root_value(cur)
            if root is None or is_literal(root):
                # `ts.len` still names `ts` (L010 in a `defer`, D-082).
                self.report_dropped_mentions(cur)
                return lit
            # Keep the side effects of the array expression (`f().len`).
            return hir.HBlock(T.USIZE, e.span, [hir.HExprStmt(root.span, root)], lit, e.span, False)
        if e.name == "ptr":
            if not hir.is_place(cur):
                self.error("T007", "`.ptr` needs an array stored in a variable", e.span,
                           label="this array is a temporary", help="bind it with `let` first")
                return self.err_expr(e.span)
            mut = self.place_mutability(cur) is None
            return hir.HRawAddr(T.RawPtrType(at.elem, mut), e.span, cur)
        self.error("N003", f"no field `{e.name}` on array type `{at}`", e.name_span, label="unknown field",
                   help=line_start_help(e, "arrays have `.len` and `.ptr`; index elements with `xs[i]`"))
        return self.err_expr(e.span)

    def slice_field(self, cur: hir.HExpr, st: T.SliceType, e: ast.Field) -> hir.HExpr:
        """``s.len`` and ``s.ptr`` (a raw pointer, safe to make) of a slice (decisions D-058)."""
        if e.name == "len":
            return hir.HField(T.USIZE, e.span, cur, 1, "len")
        if e.name == "ptr":
            return hir.HField(T.RawPtrType(st.elem, False), e.span, cur, 0, "ptr")
        self.error("N003", f"no field `{e.name}` on slice type `{st}`", e.name_span, label="unknown field",
                   help=line_start_help(e, "slices have `.len` and `.ptr`"))
        return self.err_expr(e.span)

    def check_assoc_value(self, tp: T.Type, e: ast.Field) -> hir.HExpr:
        """``T.name`` for a type ``T``: a variant, then an associated item,
        then a reflection member (spec 3.2; an associated item or variant of
        that name hides the member, decisions D-154)."""
        if is_err(tp):
            return self.err_expr(e.span)
        b = self.find_binding(e)
        if b is not None:
            bound = self.bound_assoc_value(e, tp, b)  # what the definition check bound (D-199)
            if bound is not None:
                return bound
        if isinstance(tp, T.EnumType):
            k = tp.variant_index(e.name)
            if k is not None:
                return self.make_variant(tp, k, None, e.span, e.name_span)
        cons = T.constraint_of(tp)
        if cons is not None and not (e.name in RF.MEMBERS and self.param_member(tp, e.name) is None):
            return self.constrained_assoc_value(e, tp, cons)  # `W.BUFFERED` (phase 4g, D-196)
        if T.is_closed_param(tp) and cons is None and e.name not in RF.MEMBERS:
            self.constrained_misuse(tp, f"`{e.name}`", e.name_span)  # `S.Item.X` (D-199)
            return self.err_expr(e.span)
        if isinstance(tp, T.InterfaceType) and e.name not in RF.MEMBERS:
            im = tp.member(e.name)
            if im is not None and im.kind == "fn":
                self.error("N004", f"the method `{tp}.{e.name}` cannot be used as a value", e.name_span,
                           label="call it", help=f"call it with its receiver first: `{tp}.{e.name}(x, ...)` "
                                                 "(spec 3.5, decisions D-197)")
                return self.err_expr(e.span)
            self.error("N004", f"`{tp}.{e.name}` is not a value: v1 has no `I.CONST` form", e.name_span,
                       label="read it through a type",
                       help=f"read a constant through a type that satisfies `{tp}`: `T.{e.name}` (decisions D-197)")
            return self.err_expr(e.span)
        if e.name in RF.MEMBERS and not self.c.hides_reflection(tp, e.name):
            return self.reflect_member(tp, e)
        if isinstance(tp, T.EnumType):
            if tp.error_set is not None:
                if not tp.error_set.has_error:
                    self.error("N004", f"no variant named `{e.name}` in `{tp}`", e.name_span, label="unknown variant")
                return self.err_expr(e.span)
        members = ", ".join("`" + m + "`" for m in RF.MEMBERS)
        if not is_nominal(tp):
            cm1 = self.constrained_member(tp, e.name)
            if cm1 is not None and cm1.kind == "const" and isinstance(cm1.default_value, R.ConstValue):
                return self.const_to_expr(cm1.default_value, e.span, str(tp) + "." + e.name)
            self.error("T015", f"associated items of `{tp}` are not supported yet", e.span,
                       help=f"types have the reflection members {members} (spec 3.2, decisions D-154)")
            return self.err_expr(e.span)
        assert isinstance(tp, (T.StructType, T.EnumType))
        asym = tp.assoc.get(e.name)
        if asym is None:
            cm = self.constrained_member(tp, e.name)
            if cm is not None and cm.kind == "const" and cm.default_value is not None:
                # The interface's default (phase 4g, decisions D-197).
                assert isinstance(cm.default_value, R.ConstValue)
                self.c.iface_uses.append((e.name_span, cm.iface, cm.name))
                return self.const_to_expr(cm.default_value, e.span, str(tp) + "." + e.name)
            self.error("N004", f"no associated item named `{e.name}` in `{tp}`", e.name_span,
                       label="not found", help=f"besides its associated items, a type has the reflection members "
                                               f"{members} (spec 3.2, decisions D-154)")
            return self.err_expr(e.span)
        self.check_assoc_visibility(tp, asym, e.name, e.name_span)
        if isinstance(asym, R.ConstSymbol):
            v = self.c.eval_const(asym, e.name_span)
            if tp.constructed:
                self.c.member_uses.append((e.name_span, asym))  # for tools (D-153)
            return self.const_to_expr(v, e.span, tp.name + "." + e.name)
        if isinstance(asym, R.FnSymbol):
            return self.fn_value(asym, e.span, tp.name + "." + e.name)
        self.error("T015", f"`{tp}.{e.name}` cannot be used as a value", e.span, label="not a value")
        return self.err_expr(e.span)

    # -- calls ---------------------------------------------------------------

    def check_call(self, e: ast.Call, expected: T.Type | None = None) -> hir.HExpr:
        if self.raw_struct_errors(e):
            return self.err_expr(e.span)
        if not self.in_comptime():
            msym = self.c.code_callee(e, self.owner, self.scope)
            if msym is not None:
                # A macro call in an expression position of run-time code:
                # its code is spliced here (phase 4f, decisions D-182).
                node = self.c.expand_call(e, msym, "Expr", self.owner, self.scope)
                if not isinstance(node, ast.Expr):
                    return self.err_expr(e.span)
                return self.check_expr(node, expected)
        callee = unparen(e.callee)
        if isinstance(callee, ast.DotName) and callee.ident is not None and callee.elems is None:
            return self.check_dot_variant(callee.ident, e.args, e.span, callee.span, expected)
        if isinstance(callee, ast.Field) and self.is_error_name(callee):
            self.error("T003", f"`error.{callee.name}` has no payload and cannot be called", callee.span,
                       label="a payload-less error name",
                       help="`error.Name` is a member of an inferred error set without a payload; to carry a "
                            "value, return a variant of an error enum: `Err(MyError.Name(x))` (decisions D-124)")
            self.infer_args(e.args)
            return self.err_expr(e.span)
        if (expected is not None and self.hfn is not None and expected is self.hfn.ret
                and self.own_error_set() is not None):
            # Its value is this `!T` function's result: a `!T` callee whose
            # set is still being inferred is fine (D-124).
            self.pending_call = e
        if isinstance(callee, ast.Name) and callee.ident == "_":
            # `x |> _(1)`: the topic is called (D-133).
            return self.call_value(e, self.check_name(callee))
        if isinstance(callee, ast.Name):
            entry = scope_entry(self.scope, callee.ident, callee.hygiene)
            sym = self.c.lookup_name(callee.ident, callee.span, callee.hygiene)
            if entry is None and sym is None and callee.ident in BUILTIN_VARIANTS:
                return self.check_builtin_ctor(callee.ident, e.args, e.span, callee.span, expected)
            if entry is None and sym is None and callee.ident == "Range" and self.c.is_range_ctor(e, self.owner,
                                                                                                    self.scope):
                # `Range(T, lo, hi)` as a value: a type (decisions D-145).
                if not self.in_comptime():
                    return self.runtime_type_expr(e, "`" + source_text(e.span) + "`")
                rt = self.c.eval_range_type(e, self.owner, self.scope)
                if is_err(rt):
                    return self.err_expr(e.span)
                return hir.HTypeValue(T.TYPE, e.span, rt)
            if entry is None and sym is None and callee.ident == "Ast" and self.c.is_ast_ctor(e, self.owner,
                                                                                                  self.scope):
                # `Ast(.Expr)` as a value: a type (phase 4e, D-170).
                if not self.in_comptime():
                    return self.runtime_type_expr(e, "`" + source_text(e.span) + "`")
                at = self.c.eval_ast_type(e, self.owner, self.scope)
                if is_err(at):
                    return self.err_expr(e.span)
                return hir.HTypeValue(T.TYPE, e.span, at)
            if entry is None and sym is None and callee.ident == "assert_free":
                return self.check_assert_free(e, callee)
            if entry is None and isinstance(sym, R.FnSymbol):
                return self.finish_fn_call(e, sym, [])
            if entry is None and isinstance(sym, R.ExternFnSymbol):
                return self.finish_extern_call(e, sym)
            h = self.check_name(callee)
            return self.call_value(e, h)
        if isinstance(callee, ast.Field):
            tp = self.type_path(callee.base)
            if tp is not None:
                return self.check_assoc_call(e, callee, tp)
            cb = unparen(callee.base)
            if (not isinstance(cb, ast.Name) and not isinstance(cb, ast.Field) and not isinstance(cb, ast.Call)
                    and self.c.is_type_like(cb, self.owner, self.scope)
                    and not (self.in_comptime() and self.names_ct_local(cb))):
                # `([4]u8).has("len")`: a compound type (phase 4c, D-154).
                ct = self.eval_type(cb)
                if is_err(ct):
                    self.infer_unused_args(e.args)
                    return self.err_expr(e.span)
                return self.check_assoc_call(e, callee, ct)
            isym = self.c.import_of(callee.base, self.scope)
            if isym is not None:
                return self.check_module_call(e, callee, isym)
            if isinstance(e.callee, ast.Paren):
                # `(s.f)(x)`: the parentheses make `s.f` a field read, so a
                # `fn`-typed field is called even where `S` has a method `f`
                # (decisions D-090).
                return self.call_value(e, self.check_field(callee, True))
            return self.check_method_call(e, callee)
        h = self.check_expr(callee, None)
        return self.call_value(e, h)

    def check_module_call(self, e: ast.Call, callee: ast.Field, isym: R.ImportSymbol) -> hir.HExpr:
        """``util.f(...)``: a function of another module (decisions D-086)."""
        msym = self.c.module_member(isym, callee.name, callee.name_span)
        if msym is None:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if isinstance(msym, R.FnSymbol):
            return self.finish_fn_call(e, msym, [])
        if isinstance(msym, R.ExternFnSymbol):
            return self.finish_extern_call(e, msym)
        h = self.symbol_value(msym, callee.span, source_text(callee.span))
        return self.not_callable(e, h)

    def not_callable(self, e: ast.Call, h: hir.HExpr) -> hir.HExpr:
        if not is_err(h.ty):
            self.error("T003", f"value of type `{h.ty}` is not callable", e.callee.span,
                       label="not a function")
        self.infer_unused_args(e.args)
        return self.err_expr(e.span)

    # -- function values and closures (phase 2e, decisions D-090..D-095) --

    def fn_value(self, sym: R.FnSymbol, span: Span, text: str) -> hir.HExpr:
        """A Charmi function named without a call is a `fn` value
        (decisions D-090).  `unsafe fn`s (a `fn` type is safe to call) and
        the entry point `main` are not."""
        if not self.c.ensure_declared(sym, span):
            return self.err_expr(span)
        if sym.is_template or sym.comptime_only:
            why = "it has `comptime` parameters"
            if sym.macro_params:
                # Every parameter holds code (decisions D-170, D-179).
                why = "it is a macro function (its parameters hold code), which runs only at compile time"
            elif sym.comptime_only:
                why = f"it returns the comptime-only type `{sym.hfn.ret if sym.hfn is not None else '?'}`"
            self.error("T015", f"`{text}` cannot be used as a function value: {why}", span,
                       label="not a function value",
                       help="call it directly; a `fn` value is called at run time, but this function exists only "
                            "at compile time or through its instances (decisions D-090, D-142)")
            return self.err_expr(span)
        hfn = sym.hfn
        if hfn is None:
            return self.err_expr(span)
        d = sym.decl
        if isinstance(d, ast.FnDecl) and d.is_unsafe:
            self.error("T015", f"the `unsafe fn` `{text}` cannot be used as a function value", span,
                       label="an `unsafe fn`",
                       help="calling a `fn` value is safe, so it cannot hold an `unsafe fn` (there are no "
                            "`unsafe fn` types yet); pass a safe function that calls it inside `unsafe` "
                            "(decisions D-090)")
            return self.err_expr(span)
        if hfn is self.c.main:
            self.error("T015", "the entry point `main` cannot be used as a function value", span,
                       label="the program's entry point",
                       help="move the code into a function that `main` calls, and pass that one (decisions D-090)")
            return self.err_expr(span)
        params: list[T.Type] = []
        for p in hfn.params:
            if is_err(p.ty):
                return self.err_expr(span)
            params.append(p.ty)
        if is_err(hfn.ret):
            return self.err_expr(span)
        if not self.ensure_signature_sets(sym, span, False):
            return self.err_expr(span)
        self.c.use_fn(sym, span)  # a member of a constructed type is checked once used (D-146)
        return hir.HFnRef(T.FnType(tuple(params), hfn.ret, False), span, hfn)

    def call_method_of(self, t: T.Type) -> R.FnSymbol | None:
        """The `call` method (with a `self` parameter) of a struct or enum
        that is not a closure: such a value can be called like a function
        (``s(x)`` is ``s.call(x)``, decisions D-094)."""
        if not is_nominal(t) or T.closure_info(t) is not None:
            return None
        assert isinstance(t, (T.StructType, T.EnumType))
        asym = t.assoc.get("call")
        if isinstance(asym, R.FnSymbol) and self.c.ensure_declared(asym, None):
            if asym.self_kind is not None and asym.hfn is not None:
                return asym
        return None

    def is_callable_type(self, t: T.Type) -> bool:
        while isinstance(t, T.RefType):
            t = t.pointee
        if isinstance(t, T.FnType) or T.closure_info(t) is not None:
            return True
        return self.call_method_of(t) is not None

    def callee_name(self, e: ast.Call) -> str:
        text = source_text(e.callee.span)
        if "\n" in text or len(text) > 40:
            return "this function"
        return text

    def call_value(self, e: ast.Call, h: hir.HExpr) -> hir.HExpr:
        """``f(args)`` where ``f`` is a value: a `fn` value (an indirect
        call, D-090), a closure (D-091), or a value with a `call` method
        (D-094); anything else is T003."""
        if is_err(h.ty):
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if is_never(h.ty):
            self.infer_unused_args(e.args)  # checked, but never evaluated (D-063)
            return h
        cur = self.auto_deref(h)
        st = cur.ty
        if isinstance(st, T.FnType):
            # Also through references: `r(x)` with `r: &fn(A) R` reads `*r`.
            args = self.check_args(e, self.callee_name(e), list(st.params), False, [])
            return hir.HCallIndirect(st.ret, e.span, cur, args)
        if isinstance(st, T.StructType) and st.closure is not None:
            return self.call_closure(e, h, cur, st, e.callee.span)
        if self.constrained_misuse(st, "calling a value", e.callee.span):
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)  # phase 4g (D-199)
        asym = self.call_method_of(st)
        if asym is not None:
            self.c.check_assoc_visible(st, asym, e.callee.span)
            assert asym.self_kind is not None
            receiver = self.adjust_receiver(h, cur, st, asym.self_kind, e.callee.span, "call")
            return self.finish_fn_call(e, asym, [receiver])
        return self.not_callable(e, h)

    def call_closure(self, e: ast.Call, recv: hir.HExpr, cur: hir.HExpr, st: T.StructType,
                     recv_span: Span) -> hir.HExpr:
        """``c(args)`` / ``c.call(args)`` on a closure: a call of its call
        function with the closure as the receiver, borrowed or moved as the
        call's ``self_kind`` says (decisions D-091, D-092)."""
        info = st.closure
        assert info is not None
        hfn = info.call
        assert isinstance(hfn, hir.HFunction)
        if info.self_kind == "none":
            args = self.check_args(e, self.callee_name(e), list(info.params), False, [])
            call = hir.HCall(info.ret, e.span, hfn, args)
            if isinstance(cur, hir.HStructLit) and len(cur.fields) == 0:
                return call  # `(fn || () i32 { 7 })()`: nothing to evaluate
            # A closure without captures has nothing to pass, but its
            # expression is still evaluated first (D-091), as a `fn` value
            # callee is: a place is read (its base may compute, `*{ f() r }`,
            # and the read is checked like any use of the place; D-096).
            return hir.HBlock(call.ty, e.span, [hir.HExprStmt(cur.span, cur)], call, e.span, False)
        params: list[T.Type] = [hfn.params[0].ty]
        for p in info.params:
            params.append(p)
        receiver = self.adjust_receiver(recv, cur, st, info.self_kind, recv_span, "call")
        args = self.check_args(e, self.callee_name(e), params, False, [receiver])
        return hir.HCall(info.ret, e.span, hfn, args)

    def capture_expr(self, entry: CaptureEntry, span: Span) -> hir.HExpr:
        """The place a capture name denotes in a closure body (D-091)."""
        if entry.local is not None:
            base: hir.HExpr = hir.HLocalRef(entry.local.ty, span, entry.local)
        else:
            sl = entry.self_local
            assert sl is not None and isinstance(sl.ty, T.RefType)
            recv = hir.HDeref(sl.ty.pointee, span, hir.HLocalRef(sl.ty, span, sl))
            base = hir.HField(entry.ty, span, recv, entry.index, entry.name)
        if entry.mode == "move":
            return base
        rt = entry.ty
        assert isinstance(rt, T.RefType)
        return hir.HDeref(rt.pointee, span, base)

    def report_uncaptured(self, entry: Uncaptured, span: Span) -> None:
        sec: list[Label] = []
        if entry.decl_span is not None:
            sec.append(Label(entry.decl_span, f"`{entry.name}` declared here, outside the closure"))
        name = entry.name
        self.error("T027", f"`{name}` is not captured by this closure", span, label="not captured",
                   secondary=sec,
                   help=f"list it in the captures: `fn |{name}|` (moved or copied), `fn |&{name}|` or "
                        f"`fn |&mut {name}|` (borrowed); a closure body sees only its captures, its "
                        "parameters, local constants and module items (decisions D-091)")

    def closure_scope(self) -> R.LocalScope:
        """The root scope of a closure body (D-091): the enclosing
        function's local constants and type aliases, and every enclosing
        local as ``Uncaptured`` (so a use without a capture is T027)."""
        chain: list[R.LocalScope] = []
        sc: R.LocalScope | None = self.scope
        while sc is not None:
            chain.append(sc)
            sc = sc.parent
        root = R.LocalScope(None)
        i = len(chain) - 1
        while i >= 0:
            names = chain[i].names
            for name in names:
                entry = names[name]
                if isinstance(entry, R.ConstValue) or isinstance(entry, Uncaptured):
                    root.define(name, entry)
                elif isinstance(entry, hir.HLocal):
                    root.define(name, Uncaptured(name, entry.span))
                elif isinstance(entry, CaptureEntry):
                    root.define(name, Uncaptured(name, entry.decl_span))
            i -= 1
        return root

    def check_capture(self, cap: ast.Capture, name_span: Span) -> hir.HExpr:
        """The value a capture stores in the closure: the variable itself
        (moved or copied), ``&x`` or ``&mut x`` (spec 3.3), checked like
        those expressions where the closure is written."""
        if cap.name == "_":
            self.report_topic_capture(name_span)
            return self.err_expr(cap.span)
        entry = scope_entry(self.scope, cap.name, cap.hygiene)
        if not is_value_entry(entry):
            if entry is None and self.c.lookup_name(cap.name, None, cap.hygiene) is None:
                self.error("N001", f"cannot find value `{cap.name}` in this scope", name_span, label="not found")
            else:
                self.error("T027", f"`{cap.name}` is not a local variable, so it cannot be captured", name_span,
                           label="not a local variable",
                           help="a closure body can use constants, functions and other items directly; only "
                                "local variables are captured (decisions D-091)")
            return self.err_expr(cap.span)
        name_e = ast.Name(span=name_span, ident=cap.name, hygiene=cap.hygiene)
        if cap.mode == "move":
            h = self.check_name(name_e)
            if is_err(h.ty):
                return h
            if is_never(h.ty):
                self.error("T027", f"`{cap.name}` has type `never` and cannot be captured", name_span,
                           label="no value of type `never` exists")
                return self.err_expr(cap.span)
            return self.use_value(h)
        mut = cap.mode == "mut"
        op = "&"
        if mut:
            op = "&mut"
        return self.check_borrow(ast.Unary(span=cap.span, op=op, operand=name_e), mut, None)

    def check_closure(self, e: ast.Closure) -> hir.HExpr:
        """``fn |captures| (params) Ret { body }`` (spec 3.3; decisions
        D-091..D-093): the value is a struct of the captures, the body
        becomes the struct's call function, checked here with a scope that
        holds only the captures, the parameters and the enclosing local
        constants.  The call takes ``self: Self`` if the closure is linear
        (callable once), ``&mut Self`` if a capture holds a ``&mut``, else
        ``&Self``; a closure without captures has no receiver at all."""
        names: dict[str, Span] = {}
        fields: list[T.StructField] = []
        values: list[hir.HExpr] = []
        modes: list[str] = []
        failed: list[str] = []
        cap_keys: list[str] = []
        for cap in e.captures:
            name_span = Span(cap.span.file, cap.span.end - len(cap.name), cap.span.end)
            if cap.span.expansion is not None:
                name_span = cap.span  # macro-made: the call (D-184)
            ckey = R.hkey(cap.name, cap.hygiene)  # hygienic (D-185)
            if ckey in names:
                R.report_duplicate(cap.name, name_span, names[ckey], self.diags)
                continue
            names[ckey] = name_span
            h = self.check_capture(cap, name_span)
            if not is_err(h.ty) and contains_comptime_only(h.ty):
                self.runtime_type(h.ty, name_span, f"the capture `{cap.name}`", True)
                failed.append(ckey)
                continue
            if is_err(h.ty):
                failed.append(ckey)
                continue
            fields.append(T.StructField(ckey, h.ty, name_span, False))  # `tmp#N` for a macro's (D-185)
            values.append(h)
            modes.append(cap.mode)
            cap_keys.append(ckey)
        ptypes: list[T.Type] = []
        pnames: dict[str, Span] = {}
        for p in e.params:
            if p.is_comptime:
                self.error("T015", "a closure cannot take `comptime` parameters", p.span,
                           label="not supported",
                           help="a closure is a value called at run time; declare a function with the `comptime` "
                                "parameter instead (decisions D-142)")
            pt = self.runtime_type(self.eval_type(p.ty), p.ty.span, f"the closure parameter `{p.name}`", True)
            self.c.check_type_size(pt, p.ty.span)
            pkey = R.hkey(p.name, p.hygiene)
            first = pnames.get(pkey)
            if first is None:
                first = names.get(pkey)
            if p.name == "_":
                pass  # an unnamed parameter: `_` binds no name (D-133)
            elif first is not None:
                R.report_duplicate(p.name, p.name_span, first, self.diags)
            else:
                R.check_definable_name(p.name, p.name_span, self.diags)
                pnames[pkey] = p.name_span
            ptypes.append(pt)
        ret: T.Type = T.VOID
        if e.ret is not None:
            ret = self.runtime_type(self.eval_type(e.ret), e.ret.span, "a closure's result", True)
            self.c.check_type_size(ret, e.ret.span)
        st = T.StructType(name=closure_type_name(e.span), fields=fields, span=e.span, module=self.c.scope)
        if not self.c.check_type_size(st, e.span):
            return self.err_expr(e.span)
        kind = "ref"
        if len(fields) == 0 and len(failed) == 0:
            kind = "none"
        elif T.is_linear(st):
            kind = "value"
        elif T.contains_mut_ref(st):
            kind = "mut"
        self.c.closure_count += 1
        base_sym = "charmi.comptime"  # a closure in a constant (phase 4a)
        if self.hfn is not None:
            base_sym = self.hfn.symbol
        if base_sym == "main":
            base_sym = "charmi.main"
        symbol = base_sym + ".{closure#" + str(self.c.closure_count) + "}"
        cfn = hir.HFunction(name=st.name, symbol=symbol, params=[], ret=ret, body=None, span=e.span,
                            closure_of=st)
        self_local: hir.HLocal | None = None
        if kind != "none":
            sty: T.Type = st
            if kind != "value":
                sty = T.RefType(st, kind == "mut")
            self_local = hir.HLocal(name="self", ty=sty, mutable=False, span=e.span, is_param=True, id=0)
            cfn.params.append(self_local)
            cfn.locals.append(self_local)
        plocals: list[hir.HLocal] = []
        i = 0
        while i < len(e.params):
            p = e.params[i]
            pl = hir.HLocal(name=p.name, ty=ptypes[i], mutable=False, span=p.name_span, is_param=True,
                            id=len(cfn.params))
            cfn.params.append(pl)
            cfn.locals.append(pl)
            plocals.append(pl)
            i += 1
        st.closure = T.ClosureInfo(params=tuple(ptypes), ret=ret, self_kind=kind, modes=modes, call=cfn)
        if len(failed) > 0 or is_err(ret):
            st.closure.has_error = True
        for pt in ptypes:
            if is_err(pt):
                st.closure.has_error = True
        self.c.structs.append(st)
        self.c.closure_fns.append(cfn)
        # A closure made by the generic pre-check (not by a real instance it
        # made) is never compiled (decisions D-148).
        cfn.precheck = self.c.prechecking > 0
        if self.hfn is not None:
            # Its errors the CIR checkers find get the enclosing instance's
            # notes (decisions D-150).
            cfn.instance_notes = list(self.hfn.instance_notes)
        # The body, in a checker of its own: no enclosing loops, defers or
        # locals; `unsafe` context is lexical.
        bc = BodyChecker(self.c, None, cfn, self.owner)
        bc.precheck = self.precheck
        bc.record_key = self.record_key  # the enclosing definition check's or instance's bindings (D-199)
        bc.lookup_key = self.lookup_key
        bc.narrowed = list(self.narrowed)
        if self.unsafe_depth > 0:
            bc.unsafe_depth = 1
            cfn.unsafe_context = True  # its calls are written in `unsafe` code (D-127)
        bc.closure_struct = st
        bc.closure_topic = self.enclosing_topic()
        root = self.closure_scope()
        bc.scope = root
        binds: list[hir.HPattern] = []
        k = 0
        while k < len(fields):
            f = fields[k]
            local: hir.HLocal | None = None
            via_self: hir.HLocal | None = self_local
            if kind == "value":
                assert f.span is not None
                local = bc.new_local(R.hkey_name(f.name), f.ty, False, f.span)
                bc.capture_locals.add(local)
                binds.append(hir.HPatBind(f.span, f.ty, local))
                via_self = None
            ce = CaptureEntry(R.hkey_name(f.name), modes[k], k, f.ty, via_self, local)
            ce.decl_span = f.span
            root.define(cap_keys[k], ce)
            k += 1
        for name in failed:
            root.define(name, R.ConstValue("error", ERR))
        k = 0
        for pl in plocals:
            if pl.name != "_":  # `_` binds no name (D-133)
                root.define(R.hkey(pl.name, e.params[k].hygiene), pl)
            k += 1
        body = bc.check_block(e.body, ret)
        if kind == "value" and self_local is not None:
            # A linear closure owns its captures: the call first takes the
            # closure apart into one local per capture, so each linear
            # capture must be consumed by the body like a parameter (L001
            # at the closing `}` otherwise).
            pat = hir.HPatStruct(e.span, st, st, binds)
            prologue = hir.HLet(e.span, pat, hir.HLocalRef(st, e.span, self_local))
            body = hir.HBlock(body.ty, e.body.span, [prologue], body, e.body.end_span, False)
        cfn.body = body
        return hir.HStructLit(st, e.span, st, values)

    # -- `map` / `map_err` (decisions D-095) --------------------------------

    def callable_sig(self, h: hir.HExpr) -> tuple[list[T.Type], T.Type] | None:
        """Parameter and result types of a callable value: a `fn` value, a
        closure, or a value with a `call` method; None for anything else."""
        t = h.ty
        while isinstance(t, T.RefType):
            t = t.pointee
        if isinstance(t, T.FnType):
            out: list[T.Type] = []
            for p in t.params:
                out.append(p)
            return out, t.ret
        info = T.closure_info(t)
        if info is not None:
            out2: list[T.Type] = []
            for p in info.params:
                out2.append(p)
            return out2, info.ret
        asym = self.call_method_of(t)
        if asym is not None:
            hfn = asym.hfn
            assert isinstance(hfn, hir.HFunction)
            out3: list[T.Type] = []
            i = 1
            while i < len(hfn.params):
                out3.append(hfn.params[i].ty)
                i += 1
            return out3, hfn.ret
        return None

    def call_hir(self, f: hir.HExpr, args: list[hir.HExpr], span: Span, fspan: Span) -> hir.HExpr:
        """A call of the callable value ``f`` (``callable_sig`` is not None)
        with already checked arguments, which coerce to its parameters."""
        if isinstance(f, hir.HFnRef):
            ft = f.ty
            assert isinstance(ft, T.FnType)
            return hir.HCall(ft.ret, span, f.func, self.coerce_args(args, list(ft.params)))
        cur = self.auto_deref(f)
        st = cur.ty
        if isinstance(st, T.FnType):
            return hir.HCallIndirect(st.ret, span, cur, self.coerce_args(args, list(st.params)))
        info = T.closure_info(st)
        if info is not None:
            cfn = info.call
            assert isinstance(cfn, hir.HFunction)
            plain = self.coerce_args(args, list(info.params))
            if info.self_kind == "none":
                return hir.HCall(info.ret, span, cfn, plain)
            receiver = self.adjust_receiver(f, cur, st, info.self_kind, fspan, "call")
            return hir.HCall(info.ret, span, cfn, [receiver] + plain)
        asym = self.call_method_of(st)
        assert asym is not None and asym.self_kind is not None and isinstance(asym.hfn, hir.HFunction)
        self.c.check_assoc_visible(st, asym, fspan)
        hfn = asym.hfn
        ptys: list[T.Type] = []
        i = 1
        while i < len(hfn.params):
            ptys.append(hfn.params[i].ty)
            i += 1
        receiver = self.adjust_receiver(f, cur, st, asym.self_kind, fspan, "call")
        return hir.HCall(hfn.ret, span, hfn, [receiver] + self.coerce_args(args, ptys))

    def coerce_args(self, args: list[hir.HExpr], params: list[T.Type]) -> list[hir.HExpr]:
        out: list[hir.HExpr] = []
        i = 0
        while i < len(args):
            out.append(self.coerce(args[i], params[i]))
            i += 1
        return out

    def check_map(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr, cur: hir.HExpr,
                  st: T.EnumType) -> hir.HExpr:
        """``o.map(f)`` on `?T` (`?U`), ``r.map(f)`` (`E!U`) and
        ``r.map_err(f)`` (`F!T`) on `E!T`, for any callable ``f`` taking the
        payload (decisions D-095).  No generics are needed: sema knows every
        type, so the call is desugared into
        ``{ let $r = r; let $f = f; match $r { Ok(v) => Ok($f(v)), Err(x) => Err(x) } }``.
        ``f`` runs at most once and maybe never, so it must not be linear (L009)."""
        name = callee.name
        if len(e.args) != 1:
            self.error("T002", f"`{name}` takes 1 argument but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected 1 argument")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        v = cur
        if hir.is_place(v) and not T.is_copyable(st):
            if not self.check_move_out(v, True):
                self.infer_unused_args(e.args)
                return self.err_expr(e.span)
        elif not hir.is_place(v):
            v = self.use_value(v)
        fh = self.check_expr(e.args[0], None)
        if is_err(fh.ty):
            return self.err_expr(e.span)
        if is_never(fh.ty):
            # The receiver is evaluated first (D-095), then `f` diverges: a
            # place rooted at a local is left alone (still owned there); a
            # computed receiver is held in a temporary that the exit leaves
            # unconsumed if it is linear (L001, as for a call argument).
            if hir.is_place(v):
                return self.diverging_after([v], fh, e.span)
            held = self.new_local("$map_value", st, False, cur.span)
            return hir.HBlock(T.NEVER, e.span, [hir.HLet(cur.span, hir.HPatBind(cur.span, st, held), v)],
                              fh, e.span, False)
        fh = self.materialize(fh, None)
        sig = self.callable_sig(fh)
        if sig is None:
            self.error("T001", f"`{name}` needs a function or closure, found `{fh.ty}`", fh.span,
                       label="not callable")
            return self.err_expr(e.span)
        ptys = sig[0]
        out_t = sig[1]
        for pt in ptys:
            if is_err(pt):
                return self.err_expr(e.span)  # reported where the callable was written
        if is_err(out_t):
            return self.err_expr(e.span)
        if self.map_receiver_error(fh, name):
            return self.err_expr(e.span)
        hit_k = T.SOME_VARIANT
        if T.is_result(st):
            hit_k = T.OK_VARIANT
            if name == "map_err":
                hit_k = T.ERR_VARIANT
        in_t = T.variant_payload(st, hit_k)
        assert in_t is not None
        if len(ptys) != 1:
            self.error("T002", f"the function passed to `{name}` must take 1 argument, but it takes {len(ptys)}",
                       fh.span, label=f"called with the `{T.variant_name(st, hit_k)}` payload")
            return self.err_expr(e.span)
        probe = hir.HLocalRef(in_t, fh.span, hir.HLocal("$probe", in_t, False, fh.span))
        if not self.coerces_to(probe, ptys[0]):
            self.error("T001", f"the function passed to `{name}` takes `{ptys[0]}`, but the "
                       f"`{T.variant_name(st, hit_k)}` payload of `{st}` is `{in_t}`", fh.span,
                       label=f"expected a function taking `{in_t}`")
            return self.err_expr(e.span)
        if T.is_linear(fh.ty):
            when = "if the value is `" + T.variant_name(st, hit_k) + "`"
            self.error("L009", f"linear closure passed to `{name}`, which calls it only {when}", fh.span,
                       label="a linear closure must be called exactly once",
                       help=f"`{name}` may not call it (no implicit drops), so it needs a non-linear closure "
                            "or `fn`; `match` on the value and call the closure in every arm instead "
                            "(decisions D-092, D-095)")
            return self.err_expr(e.span)
        if is_never(out_t):
            self.error("T015", f"the function passed to `{name}` returns `never`", fh.span,
                       label="returns `never`", help="`match` on the value instead")
            return self.err_expr(e.span)
        if T.is_option(st):
            new_ty = self.c.option_of(out_t)
        elif name == "map":
            new_ty = self.c.result_of(out_t, st.args[1])
        else:
            new_ty = self.c.result_of(st.args[0], out_t)
        span = e.span
        stmts: list[hir.HStmt] = []
        recv_local = self.new_local("$map_value", st, False, cur.span)
        stmts.append(hir.HLet(cur.span, hir.HPatBind(cur.span, st, recv_local), v))
        target = fh
        if not isinstance(fh, hir.HFnRef):
            # `var`: a closure whose call takes `&mut self` is borrowed mutably.
            f_local = self.new_local("$map_fn", fh.ty, True, fh.span)
            stmts.append(hir.HLet(fh.span, hir.HPatBind(fh.span, fh.ty, f_local), self.use_value(fh)))
            target = hir.HLocalRef(fh.ty, fh.span, f_local)
        hit_local = self.new_local("$map_in", in_t, False, span)
        called = self.call_hir(target, [hir.HLocalRef(in_t, span, hit_local)], span, fh.span)
        arms: list[hir.HMatchArm] = []
        hit_pat = hir.HPatVariant(span, st, hit_k, hir.HPatBind(span, in_t, hit_local))
        arms.append(hir.HMatchArm([hit_pat], self.variant_value(new_ty, hit_k, called, span), span))
        other_k = 1 - hit_k
        other_t = T.variant_payload(st, other_k)
        if other_t is not None:
            other_local = self.new_local("$map_other", other_t, False, span)
            other_pat = hir.HPatVariant(span, st, other_k, hir.HPatBind(span, other_t, other_local))
            other_val = self.variant_value(new_ty, other_k, hir.HLocalRef(other_t, span, other_local), span)
        else:
            other_pat = hir.HPatVariant(span, st, other_k, None)
            other_val = self.variant_value(new_ty, other_k, None, span)
        arms.append(hir.HMatchArm([other_pat], other_val, span))
        m = hir.HMatch(new_ty, span, hir.HLocalRef(st, span, recv_local), arms, callee.name_span, "")
        return hir.HBlock(new_ty, span, stmts, m, span, False)

    def map_receiver_error(self, fh: hir.HExpr, name: str) -> bool:
        """The receiver adjustment the desugared call of ``fh`` needs
        (``call_hir``), checked up front so a failure is reported in terms
        of what was written (the desugaring's locals are internal): through
        a reference, a call taking ``self`` by value cannot move a
        non-copyable callable out (L011), and one taking ``&mut self`` needs
        no shared reference on the way (T006).  True if reported."""
        t = fh.ty
        depth = 0
        shared = False
        while isinstance(t, T.RefType):
            if not t.mut:
                shared = True
            t = t.pointee
            depth += 1
        if depth == 0:
            return False  # by value: `$map_fn` owns it and is a `var`
        kind: str | None = None
        info = T.closure_info(t)
        if info is not None:
            kind = info.self_kind
        else:
            asym = self.call_method_of(t)
            if asym is not None:
                kind = asym.self_kind
        text = source_text(fh.span)
        if "\n" in text or len(text) > 40:
            text = "this reference"
        else:
            text = f"`{text}`"
        what = "closure"
        if info is None:
            what = "value"
        if kind == "value" and not T.is_copyable(t):
            linear = "linear " if T.is_linear(t) else ""
            help = (f"a {linear}{what} whose call takes it by value can only be called through a value it "
                    "owns (decisions D-013)")
            if T.is_linear(t):
                help = (f"a linear {what} is consumed by its call, so `{name}` would need it by value, which "
                        f"is L009 (it may not call it); `match` on the value and call it in every arm "
                        "instead (decisions D-092, D-095)")
            self.error("L011", f"`{name}` cannot call the {linear}{what} behind {text}: its call takes "
                       f"`{t}` by value, which cannot be moved out from behind a reference", fh.span,
                       label="a reference to a callable that is consumed by its call", help=help)
            return True
        if kind == "mut" and shared:
            self.error("T006", f"`{name}` cannot call the {what} behind {text}: its call takes `&mut self`, "
                       f"but {text} only gives shared access", fh.span, label="behind a `&` reference",
                       help=f"pass a `&mut` reference to it, or the {what} itself (decisions D-014, D-095)")
            return True
        return False

    def check_args(self, e: ast.Call, name: str, params: list[T.Type], variadic: bool,
                   pre: list[hir.HExpr], pnames: list[str] | None = None) -> list[hir.HExpr]:
        n_fixed = len(params)
        total = len(pre) + len(e.args)
        count_receiver = self.count_receiver
        self.count_receiver = False  # not for the calls inside the arguments
        if (not variadic and total != n_fixed) or (variadic and total < n_fixed):
            # Counts exclude a method-call receiver (`pre`), but not the one
            # an explicit `I.m(x, ..)` passes (``count_receiver``, D-199).
            want = n_fixed - len(pre)
            given = total - len(pre)
            if count_receiver:
                want = n_fixed
                given = total
            at_least = "at least " if variadic else ""
            plural = "" if want == 1 else "s"
            self.error("T002", f"`{name}` takes {at_least}{want} argument{plural} but {given} "
                       f"{'was' if given == 1 else 'were'} given", e.span,
                       label=f"expected {at_least}{want} argument{plural}")
        args = list(pre)
        i = len(pre)
        for a in e.args:
            if i < n_fixed:
                if isinstance(a, ast.RawGroup) and pnames is not None and i < len(pnames):
                    self.raw_param = (name, pnames[i])
                h = self.arg_to(a, params[i])
                self.raw_param = None
            else:
                h = self.expr_infer(a)
                if variadic:
                    h = self.decay(h)  # a `Range` value is passed as its integer (D-120)
                    self.check_variadic_arg(h)
            args.append(h)
            i += 1
        return args

    def check_variadic_arg(self, h: hir.HExpr) -> None:
        t = h.ty
        if is_err(t) or is_int(t) or isinstance(t, (T.RawPtrType, T.FloatType)):
            return
        help = "variadic arguments may be integers, floats or raw pointers (decisions D-028)"
        if isinstance(t, T.RefType) and isinstance(t.pointee, T.ArrayType):
            help = "pass a C string as `s.ptr` (decisions D-055)"
        elif isinstance(t, T.BoolType):
            help = "convert it: `b as i32` (decisions D-028, D-062)"
        self.error("T001", f"type `{t}` cannot be passed as a variadic argument", h.span,
                   label="not allowed in `...`", help=help)

    def require_unsafe(self, what: str, span: Span) -> None:
        if self.unsafe_depth == 0:
            self.error("U001", f"{what} requires an `unsafe` block or function", span,
                       label="requires `unsafe`", help="wrap it in `unsafe { ... }` (decisions D-008)")

    def ensure_signature_sets(self, sym: R.FnSymbol, span: Span, allow_pending: bool) -> bool:
        """The inferred error sets in ``sym``'s signature are resolved
        before a call or a `fn` value uses it (D-124)."""
        hfn = sym.hfn
        if hfn is None or sym.sets_ready:
            return True
        ok = True
        all_resolved = True
        tys: list[T.Type] = [hfn.ret]
        for p in hfn.params:
            tys.append(p.ty)
        for t in tys:
            if not self.c.ensure_error_sets(t, span, allow_pending):
                ok = False
            sets: list[T.EnumType] = []
            T.collect_error_sets(t, sets, set())
            for s in sets:
                if T.is_unresolved_error_set(s):
                    all_resolved = False
        if all_resolved:
            sym.sets_ready = True
        return ok

    def finish_fn_call(self, e: ast.Call, sym: R.FnSymbol, pre: list[hir.HExpr]) -> hir.HExpr:
        if not self.c.ensure_declared(sym, e.span):
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if sym.intrinsic != "":
            return self.check_intrinsic_call(e, sym, pre)  # `std.meta.lit` (phase 4e, D-173)
        if sym.is_template:
            return self.check_template_call(e, sym, pre)
        hfn = sym.hfn
        if hfn is None:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.c.use_fn(sym, e.span)  # a member of a constructed type is checked once used (D-146)
        if sym.comptime_only and not self.in_comptime():
            return self.comptime_only_call(e, sym, hfn, pre)
        if not self.ensure_signature_sets(sym, e.span, self.pending_call is e):
            # T031: the arguments are checked for their own errors, against
            # no type (`helper(error.A)` reports nothing more; D-124).
            for a in e.args:
                self.expr_to(a, ERR)
            return self.err_expr(e.span)
        params = [p.ty for p in hfn.params]
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        if d.is_unsafe:
            self.require_unsafe(f"call to unsafe function `{sym.qual_name}`", e.span)
        args = self.check_args(e, sym.qual_name, params, False, pre, [p.name for p in hfn.params])
        return hir.HCall(hfn.ret, e.span, hfn, args)

    def comptime_only_call(self, e: ast.Call, sym: R.FnSymbol, hfn: hir.HFunction,
                           pre: list[hir.HExpr]) -> hir.HExpr:
        """A call of a comptime-only function in run-time code (decisions
        D-137): its arguments are a comptime region (they must be known at
        compile time, C008), the call is one top-level evaluation, and its
        value replaces it.  (Inside comptime code the call is part of the
        enclosing evaluation.)"""
        saved = self.enter_ct_region()
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        for h in pre:
            # A method's receiver was checked as run-time code: one that
            # reads a run-time local is C008 like such an argument (D-137).
            local = runtime_local_in(h)
            if local is not None:
                self.report_runtime_value(f"`{local.name}`", local.span, h.span)
        params = [p.ty for p in hfn.params]
        args = self.check_args(e, sym.qual_name, params, False, pre, [p.name for p in hfn.params])
        self.leave_ct_region(saved)
        if T.is_code_type(hfn.ret):
            # A macro reached through method-call syntax: only `m(..)`,
            # `module.m(..)` and `Type.m(..)` calls are spliced (D-182).
            self.c.report_splice_later(sym, e.span)
            return self.err_expr(e.span)
        call = hir.HCall(hfn.ret, e.span, hfn, args)
        res = self.c.finish_comptime(call, first, errors_before, e.span,
                                     f"evaluating this call of the comptime-only `{sym.qual_name}`")
        if not res.ok:
            return self.err_expr(e.span)
        return self.runtime_value_hir(res, e.span, f"the result of `{sym.qual_name}`")

    def check_template_call(self, e: ast.Call, sym: R.FnSymbol, pre: list[hir.HExpr]) -> hir.HExpr:
        """A call of a function with ``comptime`` parameters (spec 6.1 rule
        1; decisions D-142, D-147): every comptime argument is one top-level
        evaluation (C008 if it is not known at compile time, with a label at
        the parameter), coerced to the parameter's type (evaluated where the
        function is declared, earlier comptime parameters bound; a `type`
        argument must be a type, T001); the values -- types compared by
        ``types.py`` equality -- select or make the instance, whose run-time
        parameters take the other arguments.  In the generic pre-check a call
        whose comptime arguments depend on a type parameter is opaque unless
        it makes a type (decisions D-148)."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        call_first = len(self.diags.items)
        call_errors = self.diags.error_count()
        total = len(pre) + len(e.args)
        if total != len(d.params):
            want = len(d.params) - len(pre)
            given = total - len(pre)
            plural = "" if want == 1 else "s"
            self.error("T002", f"`{sym.qual_name}` takes {want} argument{plural} but {given} "
                       f"{'was' if given == 1 else 'were'} given", e.span, label=f"expected {want} argument{plural}")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if sym.body_errors:
            # Its declaration (T015) or its definition check (D-170) was
            # reported: nothing more, not even its arguments, whose comptime
            # parts (a `quote`) mean nothing without the callee.
            if not code_template_decl(d):
                self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        # A constrained generic is checked at its definition before any
        # instance; after an error there its calls make none (phase 4g,
        # decisions D-196).
        self.c.ensure_definition_checked(sym)
        if sym.defn_failed:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        scope = R.LocalScope(sym.env)
        binds: list[tuple[str, R.ConstValue]] = []
        canon: list[str] = []
        shown: list[str] = []
        values: list[str] = []
        links: list[str] = []
        sig_parts: list[str] = []
        runtime: list[ast.Expr] = []
        arg_spans: dict[str, Span] = {}
        opaque = False
        opaque_value = False
        ok = True
        if self.in_comptime() and len(pre) == 0 and self.c.dyn_callable(sym):
            dyn = self.dyn_template_call(e, sym)
            if dyn is not None:
                return dyn
        i = 0
        while i < len(d.params):
            p = d.params[i]
            if i < len(pre):
                i += 1
                continue
            a = e.args[i - len(pre)]
            if not p.is_comptime:
                runtime.append(a)
                i += 1
                continue
            key = (id(sym), i)
            if key in self.c.param_types_evaluating:
                # The type of this comptime parameter calls the function
                # itself (`fn L(comptime T: L(u8))`): it can never be known
                # (T018, decisions D-143, D-153).
                if sym.qual_name not in self.c.sig_cycles:
                    self.c.sig_cycles.add(sym.qual_name)
                    self.error("T018", f"the signature of `{sym.qual_name}` depends on itself", p.ty.span,
                               label=f"the type of `{p.name}` needs `{sym.qual_name}` itself",
                               secondary=[Label(sym.name_span, "defined here")],
                               help="a comptime parameter's type is evaluated before the function can be called "
                                    "(decisions D-143)")
                self.expr_infer(a)
                ok = False
                i += 1
                continue
            self.c.param_types_evaluating.add(key)
            prev = self.c.enter(sym.module)
            pty, cons = self.c.comptime_param_type(p.ty, sym.owner, scope)  # `comptime W: Writer` (4g)
            self.c.leave(prev)
            self.c.param_types_evaluating.discard(key)
            if is_err(pty) or not self.c.check_comptime_param_type(pty, p.ty.span):
                self.infer_unused_args([a])  # a type argument is no misplaced value (no C008 cascade)
                ok = False
                i += 1
                continue
            outer_ct = self.in_comptime()
            saved = self.enter_ct_region()
            self.ct_param = Label(p.name_span, f"the comptime parameter `{p.name}`")
            self.ct_param_in_ct = outer_ct
            first = len(self.diags.items)
            errors_before = self.diags.error_count()
            if isinstance(pty, T.TypeType):
                h = self.type_arg(a, p.name)
            else:
                h = self.arg_to(a, pty)
            self.leave_ct_region(saved)
            if isinstance(h, hir.HOpaque):
                opaque = True  # an opaque comptime value of the pre-check (D-148)
                opaque_value = True
                # Bound as an opaque value, so the instance is a pre-check one
                # (never compiled), signature only (decisions D-199).
                ocv = R.ConstValue("opaque", pty)
                ocv.is_param = True
                binds.append((R.hkey(p.name, p.hygiene), ocv))
                if p.name != "_":
                    scope.define(R.hkey(p.name, p.hygiene), ocv)
                canon.append("opaque:" + p.name)
                shown.append(p.name + " = ?")
                values.append("?")
                links.append("opaque")
                sig_parts.append(f"comptime {p.name}: {pty} = ?")
                i += 1
                continue
            res = self.c.finish_comptime(h, first, errors_before, a.span,
                                         f"evaluating the comptime argument `{p.name}`")
            if not res.ok or res.placeholder:
                ok = False
                i += 1
                continue
            cv = result_const(res)
            if (cv.kind == "type" and cv.type_value is not None
                    and T.type_parts(cv.type_value, T.MAX_TYPE_PARTS) > T.MAX_TYPE_PARTS):
                self.c.type_too_large(cv.type_value, a.span)  # D-153
                ok = False
                i += 1
                continue
            cv.is_param = True  # shadowable like a parameter (D-144)
            if cons is not None and cv.kind == "type" and cv.type_value is not None:
                # The argument must satisfy the constraint: C005 at it, and
                # no instance (phase 4g, spec 3.5, decisions D-195); in the
                # instance the type has the interface's members (D-196).
                if (not self.narrow_proves(cv.type_value, cons)
                        and not self.c.require_satisfies(cv.type_value, cons, a.span, f"the argument of `{p.name}`")):
                    ok = False
                    i += 1
                    continue
                if not isinstance(cv.type_value, T.ParamType):
                    cv.constraint = cons
            binds.append((R.hkey(p.name, p.hygiene), cv))
            if p.name != "_":
                scope.define(R.hkey(p.name, p.hygiene), cv)
            if cv.kind == "type" and cv.type_value is not None and T.contains_param(cv.type_value):
                opaque = True
            arg_spans[p.name] = a.span
            canon.append(CT.canonical_text(res.value, res.ty, self.c.type_keys))
            arg_text = CT.clip_text(CT.display_text(res.value, res.ty), CT.MAX_ARG_TEXT)  # D-153
            shown.append(p.name + " = " + arg_text)
            values.append(arg_text)
            links.append(CT.link_arg_text(res.value, res.ty))
            sig_parts.append(f"comptime {p.name}: {pty} = {CT.display_text(res.value, res.ty)}")
            i += 1
        if not ok:
            for a in runtime:
                self.expr_infer(a)
            return self.err_expr(e.span)
        if opaque_value and (not self.precheck or returns_type(d)):
            # A type needs the value of a comptime value parameter, which
            # the pre-check does not know: it cannot type this (the C008 is
            # dropped, and the body's CIR is not pre-checked; D-148).
            self.diags.artefact_depth += 1  # never real (D-199)
            self.error("C008", f"`{sym.qual_name}` needs a comptime value the generic pre-check does not know", e.span,
                       label="not known in the pre-check")
            self.diags.artefact_depth -= 1
            for a in runtime:
                self.expr_infer(a)
            return self.err_expr(e.span)
        display = sym.qual_name + "(" + ", ".join(shown) + ")"
        short = sym.qual_name + "(" + ", ".join(values) + ")"
        if opaque and self.precheck and not returns_type(d):
            # The generic pre-check: a generic called with a type parameter
            # gets a signature-only instance, so its result has its declared
            # type (`id(T, x)` is a `T`); a signature the pre-check cannot
            # make (or a comptime-only or inferred-error-set callee) makes
            # the call opaque: its by-value arguments are moved, its result
            # untyped (decisions D-148).
            sig_first = len(self.diags.items)
            inst0 = self.c.instantiate(sym, binds, ",".join(canon), display, e.span, ",".join(links), arg_spans,
                                       short, False)
            usable = (inst0 is not None and inst0.hfn is not None and not inst0.comptime_only
                      and not self.c.has_inferred_set(inst0) and not inst0.body_errors)
            if usable and inst0 is not None and inst0.hfn is not None:
                for pt in inst0.hfn.params:
                    if is_err(pt.ty):
                        usable = False
                if is_err(inst0.hfn.ret):
                    usable = False
            k0 = sig_first
            while k0 < len(self.diags.items):
                if self.diags.items[k0].precheck:
                    usable = False
                    del self.diags.items[k0]  # the signature is not the caller's pre-check
                    continue
                k0 += 1
            if not usable:
                moves: list[hir.HExpr] = list(pre)
                for a in runtime:
                    moves.append(self.opaque_operand(a))
                return hir.HOpaque(T.ANY_FREE, e.span, [], moves, None)
        inst = self.c.instantiate(sym, binds, ",".join(canon), display, e.span, ",".join(links), arg_spans, short)
        if inst is None or inst.hfn is None:
            for a in runtime:
                self.expr_infer(a)
            return self.err_expr(e.span)
        hfn = inst.hfn
        self.record_instance_call(e, d, sig_parts, hfn, sym)
        if not self.ensure_signature_sets(inst, e.span, self.pending_call is e):
            for a in runtime:
                self.expr_to(a, ERR)
            return self.err_expr(e.span)
        if d.is_unsafe:
            self.require_unsafe(f"call to unsafe function `{sym.qual_name}`", e.span)
        args = list(pre)
        k = len(pre)
        for a in runtime:
            if k < len(hfn.params):
                args.append(self.arg_to(a, hfn.params[k].ty))
            else:
                args.append(self.expr_infer(a))
            k += 1
        call = hir.HCall(hfn.ret, e.span, hfn, args)
        if inst.comptime_only and not self.in_comptime() and T.is_code_type(hfn.ret):
            self.c.report_splice_later(sym, e.span)  # spliced in 4f (D-170)
            return self.err_expr(e.span)
        if inst.comptime_only and not self.in_comptime():
            res2 = self.c.finish_comptime(call, call_first, call_errors, e.span,
                                          f"evaluating this call of the comptime-only `{display}`")
            if not res2.ok:
                return self.err_expr(e.span)
            return self.runtime_value_hir(res2, e.span, f"the result of `{display}`")
        return call

    def dyn_template_call(self, e: ast.Call, sym: R.FnSymbol) -> hir.HExpr | None:
        """In comptime code, a type constructor called with an argument that
        code computes (``Wrap(t)``, ``var t: type``): ``hir.HDynCall``, whose
        instance is chosen when the code runs (decisions D-153); None when
        no argument names a local of that code (the instance is chosen now).
        Each argument is checked as part of that code; the parameters' types
        do not depend on each other (``Checker.dyn_callable``)."""
        d = sym.decl
        assert isinstance(d, ast.FnDecl)
        mentions = False
        for a in e.args:
            if self.mentions_local(a):
                mentions = True
        if not mentions:
            return None
        args: list[hir.HExpr] = []
        ptys: list[T.Type] = []
        bad = False
        k = 0
        for p in d.params:
            a = e.args[k]
            k += 1
            prev = self.c.enter(sym.module)
            # A constrained parameter is a type (`comptime T: Id`); the
            # interpreter's request checks satisfaction (phase 4g, D-199).
            pty, _cons = self.c.comptime_param_type(p.ty, sym.owner, R.LocalScope(sym.env))
            self.c.leave(prev)
            if is_err(pty) or not self.c.check_comptime_param_type(pty, p.ty.span):
                self.infer_unused_args([a])
                bad = True
                continue
            if isinstance(pty, T.TypeType):
                h = self.type_arg(a, p.name)
            else:
                h = self.arg_to(a, pty)
            if is_err(h.ty):
                bad = True
            args.append(h)
            ptys.append(pty)
        if bad:
            return self.err_expr(e.span)
        return hir.HDynCall(T.TYPE, e.span, sym, args, ptys)

    def mentions_local(self, e: ast.Expr) -> bool:
        """``e`` names a local (or parameter) visible here: in comptime code,
        a value that code computes (decisions D-153)."""
        stack: list[object] = [e]
        while len(stack) > 0:
            cur = stack.pop()
            if isinstance(cur, ast.Name):
                if isinstance(scope_entry(self.scope, cur.ident, cur.hygiene), hir.HLocal):
                    return True
                continue
            if isinstance(cur, ast.Expr):
                for c in ast_children(cur):
                    stack.append(c)
        return False

    def check_assert_free(self, e: ast.Call, callee: ast.Name) -> hir.HExpr:
        """``comptime assert_free(T)`` (spec 6.2; decisions D-040, D-149): a
        built-in comptime function on a type (a declaration named
        ``assert_free`` shadows it).  A free type passes; a linear one is
        C010 at the instantiating call's type argument (when ``T`` is a type
        parameter of this instance) with a label here.  Leading calls exempt
        their parameter from the C003 pre-check (``leading_assert_free``)."""
        if len(e.args) != 1:
            self.error("T002", f"`assert_free` takes 1 argument (a type) but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected `assert_free(T)`")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if not self.in_comptime():
            self.error("C008", "`assert_free` is evaluated at compile time", e.span, label="in run-time code",
                       help="write `comptime assert_free(T)` (decisions D-149)")
            return self.err_expr(e.span)
        a = e.args[0]
        h = self.type_arg(a, "")
        if is_err(h.ty) or is_never(h.ty):
            return h
        if isinstance(h, hir.HOpaque):
            return hir.HVoidLit(T.VOID, e.span)
        if isinstance(h, hir.HTypeValue) and T.contains_param(h.value):
            # The pre-check's opaque `T`: a leading call exempts it, any
            # other one exempts nothing and never fails (D-149).
            return hir.HVoidLit(T.VOID, e.span)
        # Checked when it is evaluated (an untaken branch checks nothing):
        # C010 at the instantiating call's type argument (D-149).
        at = a.span
        arg = unparen(a)
        if isinstance(arg, ast.Name):
            site = self.type_arg_site(arg.ident)
            if site is not None:
                at = site
        return hir.HComptimeBuiltin(T.VOID, e.span, "assert_free", [h], None, at)

    def type_arg_site(self, name: str) -> Span | None:
        """Where the type parameter ``name`` -- if that is what ``name``
        means here -- got its argument: the instance's first call, or for a
        member of a constructed type the constructor's call (D-149)."""
        entry = self.scope.lookup(name)
        if not isinstance(entry, R.ConstValue) or not entry.is_param or entry.kind != "type":
            return None
        sym = self.sym
        if sym is None:
            return None
        if name in sym.arg_spans:
            return sym.arg_spans[name]
        owner = sym.owner
        if sym.lazy and isinstance(owner, (T.StructType, T.EnumType)):
            spans = self.c.made_arg_spans.get(owner.uid)
            if spans is not None and name in spans:
                return spans[name]
        return None

    def type_arg(self, a: ast.Expr, pname: str) -> hir.HExpr:
        """The argument of ``comptime {pname}: type`` (``pname`` "" for
        ``assert_free``): a type (phase 4b, decisions D-145); anything else
        is T001 "expected a type"."""
        h = self.check_expr(a, T.TYPE)
        if is_err(h.ty) or isinstance(h.ty, T.TypeType) or isinstance(h, hir.HOpaque):
            return h
        if is_never(h.ty):
            return h
        if pname == "":
            self.error("T001", f"expected a type: `assert_free` takes a type, found a value of type `{h.ty}`",
                       a.span, label="expected a type", help="write `comptime assert_free(T)` (decisions D-149)")
            return self.err_expr(a.span)
        self.error("T001", f"expected a type for the comptime parameter `{pname}`, found a value of type `{h.ty}`",
                   a.span, label="expected a type",
                   help=f"`{pname}` is `comptime {pname}: type`: pass a type such as `i32` (comptime arguments are "
                        "always explicit, decisions D-145, D-151)")
        return self.err_expr(a.span)

    def opaque_op(self, span: Span, operands: list[hir.HExpr], moves: list[hir.HExpr],
                  forget: hir.HExpr | None) -> hir.HExpr:
        """An operation the generic pre-check cannot type (decisions D-148):
        an untyped free value; the place operands are borrowed for it
        (``reads``), a non-place operand is consumed."""
        reads: list[hir.HExpr] = []
        out_moves: list[hir.HExpr] = []
        for h in operands:
            if hir.is_place(h):
                reads.append(h)
            else:
                out_moves.append(h)
        for m in moves:
            out_moves.append(m)
        return hir.HOpaque(T.ANY_FREE, span, reads, out_moves, forget)

    def opaque_operand(self, a: ast.Expr) -> hir.HExpr:
        """An argument of an opaque pre-check operation: checked with no
        expected type and used by value (decisions D-148).  A type (`x.
        truncate(u32)` on an opaque `x`) is checked as one and moves
        nothing (D-199)."""
        if self.type_path(a) is not None or is_type_syntax(a) or self.c.is_type_like(a, self.owner, self.scope):
            first = len(self.diags.items)
            self.type_arg(a, "")
            drop_precheck_errors(self.diags, first)
            return hir.HVoidLit(T.VOID, a.span)
        h = self.check_expr(a, None)
        h = self.use_value(h)
        return self.materialize(h, None)

    def record_instance_call(self, e: ast.Call, d: ast.FnDecl, comptime_parts: list[str], hfn: hir.HFunction,
                             sym: R.FnSymbol) -> None:
        """The instance signature of this call, for hovers (D-142)."""
        callee = unparen(e.callee)
        name_span = callee.span
        if isinstance(callee, ast.Field):
            name_span = callee.name_span
        parts: list[str] = []
        k = 0
        r = 0
        for p in d.params:
            if p.is_comptime:
                if k < len(comptime_parts):
                    parts.append(comptime_parts[k])
                k += 1
            else:
                if r < len(hfn.params):
                    parts.append(f"{p.name}: {hfn.params[r].ty}")
                r += 1
        sig = "fn " + sym.qual_name + "(" + ", ".join(parts) + ")"
        if not is_void(hfn.ret):
            sig = sig + " " + str(hfn.ret)
        self.c.instance_calls.append((name_span, sig))

    def finish_extern_call(self, e: ast.Call, sym: R.ExternFnSymbol) -> hir.HExpr:
        if sym.hext is None:
            self.c.declare_extern(sym)  # on demand (a constant calling it, D-143)
        hext = sym.hext
        if hext is None:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.require_unsafe(f"call to extern function `{sym.name}`", e.span)
        args = self.check_args(e, sym.name, list(hext.params), hext.variadic, [])
        return hir.HCall(hext.ret, e.span, hext, args)

    def check_assoc_call(self, e: ast.Call, callee: ast.Field, tp: T.Type) -> hir.HExpr:
        if is_err(tp):
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if isinstance(tp, T.InterfaceType):
            return self.check_iface_call(e, callee, tp)  # `Writer.write_all(&mut f, ..)` (phase 4g, D-197)
        if callee.name == "satisfies" and not self.c.hides_reflection(tp, "satisfies"):
            return self.check_reflect_satisfies(e, callee, tp, None)  # spec 3.2 (phase 4g, D-198)
        b = self.find_binding(e)
        if b is not None:
            bound = self.bound_assoc_call(e, callee, tp, b)  # what the definition check bound (D-199)
            if bound is not None:
                return bound
        cons = T.constraint_of(tp)
        if cons is not None and not (callee.name in RF.MEMBERS and self.param_member(tp, callee.name) is None):
            return self.constrained_assoc_call(e, callee, tp, cons)  # `W.m(x)` (phase 4g, D-196)
        if T.is_closed_param(tp) and cons is None and callee.name not in RF.MEMBERS:
            self.constrained_misuse(tp, f"`{callee.name}`", callee.name_span)  # `S.Item.m(x)` (D-199)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if isinstance(tp, T.IntType) and callee.name == "try_from":
            return self.check_try_from(e, tp)
        if isinstance(tp, T.EnumType):
            k = tp.variant_index(callee.name)
            if k is not None:
                return self.make_variant(tp, k, e.args, e.span, callee.name_span)
        if callee.name in RF.MEMBERS and not self.c.hides_reflection(tp, callee.name):
            if callee.name == "has":
                return self.check_reflect_has(e, callee, tp, None)  # phase 4c (D-154)
            self.error("T003", f"`{source_text(callee.span)}` is a reflection member of type "
                       f"`{RF.MEMBER_TYPES[callee.name]}`, not a function", callee.span, label="not a function",
                       help=f"remove the parentheses: `{source_text(callee.span)}` (spec 3.2, decisions D-154)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
            if tp.error_set is not None:
                if not tp.error_set.has_error:
                    self.error("N004", f"no variant named `{callee.name}` in `{tp}`", callee.name_span,
                               label="unknown variant")
                self.infer_unused_args(e.args)
                return self.err_expr(e.span)
        if not is_nominal(tp):
            cm0 = self.constrained_member(tp, callee.name)
            if cm0 is not None and cm0.kind == "fn" and cm0.has_default():
                inst0 = self.c.default_instance(cm0, tp, e.span)  # `T.show(x)` on `i32` (phase 4g, D-197)
                if inst0 is None:
                    self.infer_unused_args(e.args)
                    return self.err_expr(e.span)
                return self.finish_fn_call(e, inst0, [])
            help = None
            if isinstance(tp, T.IntType):
                help = f"integer types have `{tp}.try_from(x)`; values have `x.truncate({tp})` and `checked_*` methods"
            self.error("T015", f"associated functions of `{tp}` are not supported yet", callee.span,
                       label="not supported yet", help=help)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        assert isinstance(tp, (T.StructType, T.EnumType))
        asym = tp.assoc.get(callee.name)
        if asym is None:
            cm = self.constrained_member(tp, callee.name)
            if cm is not None and cm.kind == "fn" and cm.has_default():
                inst = self.c.default_instance(cm, tp, e.span)  # `W.write_all(w, ..)` (phase 4g, D-197)
                if inst is None:
                    self.infer_unused_args(e.args)
                    return self.err_expr(e.span)
                self.c.iface_uses.append((callee.name_span, cm.iface, cm.name))
                return self.finish_fn_call(e, inst, [])
            self.error("N004", f"no associated function named `{callee.name}` in `{tp}`",
                       callee.name_span, label="not found")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.check_assoc_visibility(tp, asym, callee.name, callee.name_span)
        if not isinstance(asym, R.FnSymbol):
            self.error("T003", f"`{tp}.{callee.name}` is a constant, not a function", callee.span,
                       label="not a function")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        return self.finish_fn_call(e, asym, [])

    def check_method_call(self, e: ast.Call, callee: ast.Field) -> hir.HExpr:
        recv = self.check_expr(callee.base, None)
        if is_err(recv.ty):
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if is_never(recv.ty):
            self.infer_unused_args(e.args)  # checked, but never evaluated
            return recv  # the receiver diverges (D-063)
        b = self.find_binding(e)
        if b is not None:
            # An instance calls the member its definition check bound this
            # call to, before any built-in method (phase 4g, D-199).
            bound = self.bound_method_call(e, callee, recv, b)
            if bound is not None:
                return bound
        cur = self.auto_deref(recv)
        if isinstance(cur.ty, T.RangeType):
            cur = self.decay(cur)  # integer methods on a `Range` value (D-120)
        st = cur.ty
        if callee.name == "is_numeric" and self.c.reflect_b is not None and st is self.c.reflect_b.type_kind:
            return self.check_is_numeric(e, callee, cur, st)  # spec 9.4 (D-154)
        if isinstance(st, T.TypeType):
            # `t.has(name)` for a type comptime code computes (D-154).
            if callee.name == "has":
                t0: T.Type | None = None
                if isinstance(cur, hir.HTypeValue):
                    t0 = cur.value
                return self.check_reflect_has(e, callee, t0, cur)
            if callee.name == "satisfies":
                t1: T.Type | None = None
                if isinstance(cur, hir.HTypeValue):
                    t1 = cur.value
                return self.check_reflect_satisfies(e, callee, t1, cur)  # phase 4g (D-198)
            self.error("N004", f"no method named `{callee.name}` on a type value", callee.name_span,
                       label="method not found",
                       help="a type value has the reflection members " + ", ".join("`" + m + "`" for m in RF.MEMBERS)
                            + "; `has(name)` and `satisfies(I)` are the ones that are called (decisions D-154)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if isinstance(st, T.DynType):
            return self.check_view_call(e, callee, cur, st)  # a call through a view (phase 4h, D-201)
        cons = T.constraint_of(st)
        if cons is not None:
            # A value of a constrained type parameter in a definition check:
            # exactly its interface's members (phase 4g, decisions D-196).
            return self.constrained_method_call(e, callee, recv, cur, st, cons)
        if T.is_closed_param(st):
            self.constrained_misuse(st, f"`{callee.name}`", callee.name_span)  # `W.Item` has no members (D-199)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if is_opaque(st):
            # A method of a type parameter's value in the generic pre-check
            # (decisions D-148): its arguments are moved, its result is
            # untyped, and the receiver -- maybe consumed, maybe borrowed --
            # is no longer tracked.
            moves: list[hir.HExpr] = []
            for a in e.args:
                moves.append(self.opaque_operand(a))
            forget: hir.HExpr | None = None
            if tracked_root(cur):
                forget = cur
            return self.opaque_op(e.span, [cur], moves, forget)
        if isinstance(st, T.RawPtrType):
            return self.check_ptr_method(e, callee, cur, st)
        if T.is_meta(st):
            return self.check_meta_method(e, callee, recv, cur, st)  # phase 4e (D-173, D-176)
        if (is_int(st) or is_comptime_int(st)) and (callee.name in CHECKED_METHODS or callee.name == "truncate"):
            return self.check_int_method(e, callee, cur)
        if (is_int(st) or is_comptime_int(st)) and callee.name in INT_OP_METHODS:
            return self.check_int_op(e, callee, cur)
        if (isinstance(st, T.EnumType) and st.builtin != ""
                and callee.name in ("is_some", "is_none", "is_ok", "is_err")):
            return self.check_variant_query(e, callee, cur, st)
        if isinstance(st, T.EnumType) and st.builtin != "" and (
                callee.name == "map" or (callee.name == "map_err" and st.builtin == "Result")):
            return self.check_map(e, callee, recv, cur, st)
        info = T.closure_info(st)
        if info is not None and callee.name == "call":
            return self.call_closure(e, recv, cur, st, callee.base.span)
        if (isinstance(st, T.ArrayType) or isinstance(st, T.SliceType)) and (callee.name == "get"
                                                                           or callee.name == "slice"):
            return self.check_get(e, recv, cur, st, callee.name)
        if isinstance(st, T.TupleType) and callee.name.isdigit():
            k = int(callee.name)
            if (0 <= k < len(st.elems) and (len(callee.name) == 1 or callee.name[0] != "0")
                    and self.is_callable_type(st.elems[k])):
                # `t.0(x)`: a tuple element holding a function (D-090).
                return self.call_value(e, hir.HField(st.elems[k], callee.span, cur, k, callee.name))
        if not is_nominal(st):
            cm = self.constrained_member(st, callee.name)
            if cm is not None and cm.kind == "fn" and cm.has_default():
                # `x.show()` on an `i32` that satisfies `Show` in this
                # instance: the default (phase 4g, decisions D-197).
                return self.default_method_call(e, callee, recv, cur, st, cm)
            if (is_int(st) or is_comptime_int(st) or isinstance(st, T.BoolType) or is_float(st)
                    or is_comptime_float(st)):
                self.error("T015", f"methods on primitive type `{recv.ty}` are not supported yet",
                           callee.name_span, label="not supported yet")
            else:
                help = None
                if (callee.name == "len" and isinstance(st, (T.ArrayType, T.SliceType))
                        and len(e.args) == 0):
                    help = "`len` is a field: write `.len` without parentheses"
                if callee.name == "enumerate" and isinstance(st, (T.ArrayType, T.SliceType)):
                    help = ("`enumerate()` is only available as the iterable of a `for` loop: "
                            "`for (i, x) in xs.enumerate() { ... }` (decisions D-080)")
                self.error("N004", f"no method named `{callee.name}` on type `{recv.ty}`",
                           callee.name_span, label="method not found", help=help)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        assert isinstance(st, (T.StructType, T.EnumType))
        asym = st.assoc.get(callee.name)
        if asym is None:
            cm = self.constrained_member(st, callee.name)
            if cm is not None and cm.kind == "fn" and cm.has_default():
                # In an instance of a constrained generic (or of a default
                # method), the type has its interface's defaults (phase 4g,
                # decisions D-197).
                return self.default_method_call(e, callee, recv, cur, st, cm)
        if not isinstance(asym, R.FnSymbol):
            fidx = None
            if isinstance(st, T.StructType) and info is None:
                fidx = st.field_index(callee.name)
            if (fidx is not None and isinstance(st, T.StructType)
                    and self.is_callable_type(st.fields[fidx].ty)):
                # `s.f(x)` with a field `f: fn(A) R` (or a callable value):
                # no method of that name, so the field is called (D-090).
                if not self.c.field_visible(st, fidx):
                    self.c.report_private_field(st, fidx, callee.name_span)
                    self.infer_unused_args(e.args)
                    return self.err_expr(e.span)
                fh = hir.HField(st.fields[fidx].ty, callee.span, cur, fidx, callee.name)
                return self.call_value(e, fh)
            if info is not None:
                self.error("N004", f"no method named `{callee.name}` on closure type `{st}`", callee.name_span,
                           label="method not found",
                           help="a closure has one method, `call`; call it as `c(...)` or `c.call(...)` "
                                "(decisions D-091)")
            elif isinstance(st, T.StructType) and st.field_index(callee.name) is not None:
                self.error("T003", f"field `{callee.name}` of `{st}` is not callable", callee.name_span,
                           label="not a method")
            elif asym is not None:
                self.error("T003", f"`{st}.{callee.name}` is a constant, not a method", callee.name_span,
                           label="not a method")
            else:
                help = None
                if T.is_option(st):
                    help = ("`?T` values have `is_some()`, `is_none()` and `map(f)`; use `match` or `?` to get "
                            "the value")
                elif T.is_result(st):
                    help = ("`E!T` values have `is_ok()`, `is_err()`, `map(f)` and `map_err(f)`; use `match` or "
                            "`?` to get the value")
                else:
                    help = self.default_method_help(st, callee.name, callee.base.span, recv.ty)
                self.error("N004", f"no method named `{callee.name}` on type `{st}`", callee.name_span,
                           label="method not found", help=help)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.check_assoc_visibility(st, asym, callee.name, callee.name_span)
        if not self.c.ensure_declared(asym, e.span):
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if asym.self_kind is None:
            self.error("T017", self.not_a_method_message(asym), callee.name_span, label="not a method",
                       help=f"call it as `{st}.{callee.name}(...)`; methods take `self: Self`, "
                            "`self: &Self` or `self: &mut Self` first")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        receiver = self.adjust_receiver(recv, cur, st, asym.self_kind, callee.base.span, callee.name)
        return self.finish_fn_call(e, asym, [receiver])

    def check_ptr_method(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr,
                         pt: T.RawPtrType) -> hir.HExpr:
        """``p.add(n)`` / ``p.sub(n)``: pointer arithmetic by ``n`` elements,
        unsafe only (spec 7.1, decisions D-060); ``p.read()`` / ``p.write(x)``
        (spec 6.3; decisions D-150)."""
        name = callee.name
        if pt.nullable and (name == "is_some" or name == "is_none"):
            return self.check_variant_query(e, callee, recv, pt)
        if name == "read" or name == "write":
            return self.check_ptr_read_write(e, callee, recv, pt)
        if name != "add" and name != "sub":
            self.error("N004", f"no method named `{name}` on raw pointer type `{pt}`", callee.name_span,
                       label="method not found",
                       help="raw pointers have `add(n)`, `sub(n)`, `read()` and `write(x)` (inside `unsafe`); "
                            "read or write the pointee with `*p`")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.require_unsafe(f"pointer arithmetic `{name}`", e.span)
        if pt.nullable:
            self.error("T007", f"cannot offset a value of the nullable pointer type `{pt}`", callee.name_span,
                       label="may be null",
                       help="get the non-null pointer first: `match p { Some(q) => ..., None => ... }` "
                            "(decisions D-060, D-067)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if len(e.args) != 1:
            self.error("T002", f"`{name}` takes 1 argument but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected 1 argument")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        n = self.expr_to(e.args[0], T.USIZE)
        if is_err(n.ty):
            return self.err_expr(e.span)
        op = "ptr_add"
        if name == "sub":
            op = "ptr_sub"
        return hir.HBinary(pt, e.span, op, recv, n, callee.name_span)

    def check_ptr_read_write(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr,
                             pt: T.RawPtrType) -> hir.HExpr:
        """``p.read()`` moves the pointee out of the memory the raw pointer
        owns, ``p.write(x)`` moves ``x`` into it without reading or consuming
        what it held (spec 6.3's ``self.items.add(self.len).write(x)``;
        phase 4b, decisions D-150), unsafe only.  No checker tracks that
        memory, so they are no L011 / L005: the unsafe code upholds that a
        value read is not read again and that a write overwrites no value.
        ``*p`` and ``*p = x`` keep the linearity rules (spec 7.1)."""
        name = callee.name
        self.require_unsafe(f"`{name}` through a raw pointer", e.span)
        want = 0 if name == "read" else 1
        if pt.nullable:
            self.error("T007", f"cannot `{name}` through a value of the nullable pointer type `{pt}`",
                       callee.name_span, label="may be null",
                       help="get the non-null pointer first: `match p { Some(q) => ..., None => ... }` "
                            "(decisions D-060, D-067)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if len(e.args) != want:
            what = "no arguments" if want == 0 else "1 argument"
            self.error("T002", f"`{name}` takes {what} but {len(e.args)} {'was' if len(e.args) == 1 else 'were'} "
                       "given", e.span, label=f"expected {what}")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if name == "read":
            return hir.HDeref(pt.pointee, e.span, recv, True)
        if not pt.mut:
            self.error("T005", f"cannot write through `{pt}`: the pointer is not `*mut`", callee.name_span,
                       label="not a `*mut` pointer", help="write through a `*mut T` (decisions D-060, D-150)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        value = self.expr_to(e.args[0], pt.pointee)
        if is_err(value.ty):
            return self.err_expr(e.span)
        place = hir.HDeref(pt.pointee, callee.span, recv)
        assign = hir.HAssign(e.span, place, value, False, True)
        return hir.HBlock(T.VOID, e.span, [assign], None, e.span, False)

    def not_a_method_message(self, asym: R.FnSymbol) -> str:
        """T017 headline: why ``asym`` cannot be called with method syntax
        (spec 3.1: the first parameter must be `self: Self`/`&Self`/`&mut Self`)."""
        name = asym.qual_name
        d = asym.decl
        if not isinstance(d, ast.FnDecl):
            return f"`{name}` cannot be called with method syntax"
        i = 0
        while i < len(d.params):
            if d.params[i].name == "self":
                if i > 0:
                    return f"`self` is not the first parameter of `{name}`, so it cannot be called with method syntax"
                ty_text = "?"
                if asym.hfn is not None and len(asym.hfn.params) > 0:
                    ty_text = str(asym.hfn.params[0].ty)
                return (f"the `self` parameter of `{name}` has type `{ty_text}`, so it cannot be called "
                        "with method syntax")
            i += 1
        return f"`{name}` has no `self` parameter and cannot be called with method syntax"

    def adjust_receiver(self, recv: hir.HExpr, cur: hir.HExpr, st: T.Type, kind: str,
                        span: Span, method: str) -> hir.HExpr:
        """Receiver adjustment for ``recv.method(...)`` (spec 3.1, hir
        docstring); ``span`` is the receiver expression."""
        if kind == "ref":
            rt = recv.ty
            if isinstance(rt, T.RefType) and not rt.mut and rt.pointee == st:
                return recv
            if not hir.is_place(cur) and T.is_linear(st):
                self.report_linear_temp_borrow(cur)
            return hir.HAddrOf(T.RefType(st, False), span, cur, False)
        if kind == "mut":
            rt = recv.ty
            if isinstance(rt, T.RefType) and rt.mut and rt.pointee == st:
                if hir.is_place(recv):
                    reason = self.unique_reason(recv)
                    if reason is not None:
                        self.error("T006", f"cannot borrow `{path_str(cur)}` as mutable for method "
                                   f"`{method}`", span, label=reason,
                                   help=self.mutability_help(cur))
                return recv  # lowering reborrows `&mut` places (decisions D-006)
            if hir.is_place(cur):
                reason = self.place_mutability(cur)
                if reason is not None:
                    self.error("T006", f"cannot borrow `{path_str(cur)}` as mutable for method "
                               f"`{method}`", span, label=reason,
                               help=self.mutability_help(cur))
            elif T.is_linear(st):
                self.report_linear_temp_borrow(cur)
            return hir.HAddrOf(T.RefType(st, True), span, cur, True)
        # by value: `self: Self`
        if hir.is_place(cur) and not T.is_copyable(st):
            if isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
                what = "field"
                if isinstance(cur, hir.HIndex):
                    what = "element"
                help = (f"move the {what} into a local first, or call `{st}.{method}(...)` explicitly "
                        "(decisions D-013)")
                if T.closure_info(st) is not None:
                    # A closure type has no name to spell the call with (D-094).
                    help = (f"move the {what} into a local first (`let c = {path_str(cur)}`), then call the "
                            "local (decisions D-013, D-092)")
                self.error("L011", f"consuming method `{method}` cannot be called on {what} "
                           f"`{path_str(cur)}`", span, label=f"receiver is {'an' if what == 'element' else 'a'} {what}",
                           help=help)
                return cur
            return self.use_value(cur)
        return cur

    def report_linear_temp_borrow(self, h: hir.HExpr) -> None:
        self.error("L006", f"linear temporary of type `{h.ty}` is discarded after this borrow", h.span,
                   label="this value is never consumed",
                   help="bind it with `let` first so it can be consumed later (decisions D-026)")

    def place_mutability(self, h: hir.HExpr) -> str | None:
        """None if the place may be assigned / mutably borrowed, else the reason."""
        if isinstance(h, hir.HLocalRef):
            if h.local in self.capture_locals:
                return f"`{h.local.name}` is captured by value, and captures are read-only"
            if h.local.mutable:
                return None
            if h.local.is_param:
                return f"`{h.local.name}` is a parameter (parameters are immutable)"
            if h.local.topic:
                return "`_` is the value of a pipeline, which is immutable"
            return f"`{h.local.name}` is not declared with `var`"
        cap = capture_field_name(h)
        if cap is not None:
            return f"`{cap}` is captured by value, and captures are read-only"
        if isinstance(h, hir.HField) and isinstance(h.base.ty, T.SliceType):
            return f"`{path_str(h)}` is part of a slice, whose fields are read-only"
        if isinstance(h, hir.HIndex) and isinstance(h.base.ty, T.SliceType):
            return f"`{path_str(h)}` is an element of a slice `{h.base.ty}`, a shared borrow (decisions D-119)"
        if isinstance(h, hir.HField) and self.foreign_linear_struct(h.base.ty):
            return f"`{path_str(h)}` is a field of the linear type `{h.base.ty}`, read-only outside its module"
        if isinstance(h, hir.HField) or isinstance(h, hir.HIndex):
            if hir.is_place(h.base):
                return self.place_mutability(h.base)
            return None
        if isinstance(h, hir.HDeref):
            bt = h.base.ty
            if isinstance(h.base, hir.HStatic) or isinstance(h.base, hir.HViewConst):
                # Also `v.DIMS` read through a view's table (D-205).
                return f"`{path_str(h)}` is a constant (read-only static data)"
            if isinstance(bt, T.RefType):
                if bt.mut:
                    # Writing through a `&mut` needs unique access to the
                    # place holding it: not reached through a `&` (D-014).
                    if hir.is_place(h.base):
                        return self.unique_reason(h.base)
                    return None
                return f"`{path_str(h)}` is behind a `&` reference"
            if isinstance(bt, T.RawPtrType):
                if bt.mut:
                    return None
                return f"`{path_str(h)}` is behind a `*` (const) pointer"
            return None
        return None

    def foreign_linear_struct(self, t: T.Type) -> bool:
        """A linear struct of another module: its (`pub`) fields can be read
        and borrowed there, never assigned or mutably borrowed (D-086)."""
        return isinstance(t, T.StructType) and T.is_linear(t) and self.c.foreign(t)

    def shared_deref_of(self, h: hir.HExpr) -> hir.HDeref | None:
        """The dereference of a `&T` or `*T` that the place ``h`` is reached
        through, if any (a `&mut` or `*mut` dereference passes the question on
        to the place holding the reference only for `&mut`: a `*mut` is a
        copyable value, a `&mut` grants unique access only while its holder
        is not shared; decisions D-014)."""
        cur = h
        while True:
            if isinstance(cur, hir.HField) or isinstance(cur, hir.HIndex):
                if not hir.is_place(cur.base):
                    return None
                cur = cur.base
            elif isinstance(cur, hir.HDeref):
                bt = cur.base.ty
                if isinstance(bt, T.RefType) and bt.mut:
                    if not hir.is_place(cur.base):
                        return None
                    cur = cur.base
                elif isinstance(bt, T.RefType) or (isinstance(bt, T.RawPtrType) and not bt.mut):
                    return cur
                else:
                    return None
            else:
                return None

    def unique_reason(self, h: hir.HExpr) -> str | None:
        """None if the place ``h`` (which holds a `&mut`) is not reached
        through a shared reference or a const pointer, so the `&mut` in it
        may be written through or reborrowed mutably; else the reason."""
        if slice_elem_on_path(h):
            return f"`{path_str(h)}` is a `&mut` inside a slice, a shared borrow (decisions D-119)"
        d = self.shared_deref_of(h)
        if d is None:
            return None
        if isinstance(d.base.ty, T.RawPtrType):
            return f"`{path_str(h)}` is a `&mut` behind a `*` (const) pointer"
        return f"`{path_str(h)}` is a `&mut` behind a `&` reference"

    def mutability_help(self, h: hir.HExpr) -> str:
        """The fix for a place ``place_mutability`` rejected (T005/T006),
        matching the reason it gave."""
        if isinstance(h, hir.HDeref) and isinstance(h.base.ty, T.RefType) and h.base.ty.mut:
            d = self.shared_deref_of(h.base)
            if d is not None:
                return (f"`{path_str(h.base)}` can only be read through `{path_str(d.base)}`: writing "
                        f"through a `&mut` stored behind a shared reference would alias it; pass "
                        "`&mut` access instead (decisions D-014)")
        cap_name = capture_field_name(h)
        if isinstance(h, hir.HLocalRef) and h.local in self.capture_locals:
            cap_name = h.local.name
        if cap_name is not None:
            return (f"a closure cannot change a value it captured by move; capture the variable by mutable "
                    f"borrow (`fn |&mut {cap_name}| ...`) to change it (decisions D-091)")
        if isinstance(h, hir.HLocalRef):
            name = h.local.name
            if h.local.is_param:
                return (f"parameters cannot be `var`: bind a mutable copy (`var {name} = {name}`), "
                        f"or take the parameter as `&mut {h.local.ty}` to change the caller's value "
                        "(decisions D-014)")
            if h.local.topic:
                return ("the value of a pipeline is bound like a `let`: bind it with `var v = ...` to change it, "
                        "or pipe a mutable borrow (`&mut v |> ...`) to change `v` through `_` (decisions D-133)")
            return f"declare `{name}` with `var` (decisions D-014)"
        if isinstance(h, hir.HField) and isinstance(h.base.ty, T.SliceType):
            return "a slice's `ptr` and `len` cannot be changed; make a new slice instead (decisions D-058)"
        if isinstance(h, hir.HField) and self.foreign_linear_struct(h.base.ty):
            return (f"only the module that defines `{h.base.ty}` can change its fields; call one of its "
                    "`&mut self` methods instead (decisions D-086)")
        if isinstance(h, hir.HField) or isinstance(h, hir.HIndex):
            if hir.is_place(h.base):
                return self.mutability_help(h.base)
        if isinstance(h, hir.HDeref):
            bt = h.base.ty
            if isinstance(h.base, hir.HStatic) or isinstance(h.base, hir.HViewConst):
                text = path_str(h)
                if isinstance(h.ty, T.SliceType):
                    return (f"`{text}` is a constant slice of read-only static data: copy its elements into a `var` "
                            "array to change them (decisions D-014, D-140, D-205)")
                return (f"a constant cannot be changed: copy it into a variable first (`var c = {text}`) "
                        "(decisions D-014, D-140, D-205)")
            what = "the reference"
            if hir.is_place(h.base):
                what = f"`{path_str(h.base)}`"
            if isinstance(bt, T.RefType):
                return (f"{what} has type `{bt}`; writing through it needs a `&mut {bt.pointee}` "
                        "(decisions D-014)")
            if isinstance(bt, T.RawPtrType):
                return (f"{what} has type `{bt}`; writing through it needs a `*mut {bt.pointee}` "
                        "(decisions D-014)")
        return "only `var` bindings and places behind `&mut` can be changed (decisions D-014)"

    # -- enum values and built-in methods (phase 2b, decisions D-067, D-072) --

    def is_variant_name_pat(self, p: ast.Pattern) -> bool:
        """A bare `None` (or `Some`/`Ok`/`Err`) pattern naming the built-in
        variant (D-040)."""
        return isinstance(p, ast.BindPat) and self.is_builtin_variant(p.name)

    def is_builtin_variant(self, name: str) -> bool:
        """``Some``/``None``/``Ok``/``Err`` not shadowed by a local or item."""
        if name not in BUILTIN_VARIANTS:
            return False
        return self.scope.lookup(name) is None and self.c.lookup_name(name, None) is None

    def variant_display(self, et: T.Type, k: int) -> str:
        vname = T.variant_name(et, k)
        if isinstance(et, T.EnumType) and et.builtin == "":
            return f"{et.name}.{vname}"  # `parse.Error.TooLong`, not the set's variant list
        return vname

    def infer_unused_args(self, args: list[ast.Expr]) -> None:
        """Check the arguments of a call that is an error (or whose receiver
        diverges) for their own errors.  An argument that names a type
        (`x.truncate(i32)` on an erroneous `x`) is not a misplaced value: no
        N006 cascade (an error never cascades, decisions D-062)."""
        for a in args:
            if self.type_path(a) is not None or is_type_syntax(a):
                continue
            if self.c.is_type_like(a, self.owner, self.scope):
                continue  # a type argument `(u32, u32)`, `&u32` (phase 4g, D-199)
            self.expr_infer(a)

    def infer_args(self, args: list[ast.Expr] | None) -> None:
        if args is None:
            return
        for a in args:
            self.expr_infer(a)

    def args_span(self, args: list[ast.Expr], span: Span) -> Span:
        if len(args) == 0:
            return span
        return args[0].span.to(args[len(args) - 1].span)

    def make_variant(self, et: T.Type, k: int, args: list[ast.Expr] | None, span: Span,
                     name_span: Span) -> hir.HExpr:
        """Variant ``k`` of the enum-like ``et`` with the payload written as
        ``args`` (None: no parentheses).  ``V(a, b)`` builds the tuple payload
        ``V((a, b))`` (D-040)."""
        payload = T.variant_payload(et, k)
        what = self.variant_display(et, k)
        if args is None:
            if payload is not None:
                self.error("T002", f"`{what}` takes a payload of type `{payload}`", name_span,
                           label="payload missing", help=f"write `{what}(...)`")
                return self.err_expr(span)
            return self.variant_value(et, k, None, span)
        if payload is None:
            self.error("T003", f"`{what}` has no payload and cannot be called", name_span,
                       label="unit variant", help=f"write `{what}` without parentheses")
            self.infer_args(args)
            return self.err_expr(span)
        if len(args) == 0:
            self.error("T002", f"`{what}` takes a payload of type `{payload}`", span, label="payload missing")
            return self.err_expr(span)
        if len(args) == 1:
            h = self.expr_to(args[0], payload)
        else:
            if not isinstance(payload, T.TupleType) or len(payload.elems) != len(args):
                self.error("T002", f"`{what}` takes one payload of type `{payload}`, but {len(args)} values "
                           "were given", span, label="wrong payload")
                self.infer_args(args)
                return self.err_expr(span)
            elems: list[hir.HExpr] = []
            bad = False
            i = 0
            for a in args:
                el = self.expr_to(a, payload.elems[i])
                if is_err(el.ty):
                    bad = True
                elems.append(el)
                i += 1
            if bad:
                return self.err_expr(span)
            h = hir.HTupleLit(payload, self.args_span(args, span), elems)
        if is_err(h.ty):
            return self.err_expr(span)
        return self.variant_value(et, k, h, span)

    def variant_value(self, et: T.Type, k: int, payload: hir.HExpr | None, span: Span) -> hir.HExpr:
        """The HIR value of a variant; ``?*T`` values are pointers (D-067)."""
        if isinstance(et, T.RawPtrType):
            if payload is None:
                return hir.HNullLit(et, span)
            return hir.HCoerce(et, span, payload, "ptr")
        return hir.HMakeEnum(et, span, k, payload)

    def ctor_target(self, kind: str, expected: T.Type | None) -> T.Type | None:
        """The type a built-in variant builds from the expected type: the
        expected `?T` / `E!T` itself, or the payload of an expected `?(E!T)`
        (spec 3.4's `T` to `?T` then wraps it)."""
        if expected is None or is_err(expected):
            return None
        if kind == "Option" and T.is_option(expected):
            return expected
        if kind == "Result" and T.is_result(expected):
            return expected
        if isinstance(expected, T.EnumType) and expected.builtin == "Option":
            inner = expected.args[0]
            if kind == "Option" and T.is_option(inner):
                return inner
            if kind == "Result" and T.is_result(inner):
                return inner
        return None

    def check_builtin_ctor(self, name: str, args: list[ast.Expr] | None, span: Span, name_span: Span,
                           expected: T.Type | None) -> hir.HExpr:
        """``Some(x)``, ``None``, ``Ok(v)``, ``Err(e)`` typed from the expected
        type (contextual typing, decisions D-067); ``Some(x)`` alone infers
        ``?T`` from ``x``."""
        kind = BUILTIN_VARIANTS[name][0]
        k = BUILTIN_VARIANTS[name][1]
        if is_err(expected):
            self.infer_args(args)
            return self.err_expr(span)
        target = self.ctor_target(kind, expected)
        if target is not None:
            return self.make_variant(target, k, args, span, name_span)
        if name == "Some" and args is not None and len(args) > 0:
            if len(args) == 1:
                h = self.expr_infer(args[0])
            else:
                elems: list[hir.HExpr] = []
                tys: list[T.Type] = []
                for a in args:
                    el = self.expr_infer(a)
                    elems.append(el)
                    tys.append(el.ty)
                for el in elems:
                    if is_err(el.ty):
                        return self.err_expr(span)
                h = hir.HTupleLit(T.TupleType(tuple(tys)), self.args_span(args, span), elems)
            if is_err(h.ty):
                return self.err_expr(span)
            if is_never(h.ty):
                return h  # `Some(return 1)` diverges (D-063)
            opt = self.c.option_of(h.ty)
            if is_err(opt):
                return self.err_expr(span)
            return self.variant_value(opt, k, h, span)
        self.infer_args(args)
        shown = name
        if args is not None or name != "None":
            shown = name + "(...)"
        if expected is not None and not is_void(expected) and not is_never(expected):
            family = "?T"
            if kind == "Result":
                family = "E!T"
            self.error("T001", f"mismatched types: expected `{expected}`, found `{shown}` (a value of `{family}`)",
                       span, label=f"expected `{expected}`")
            return self.err_expr(span)
        help = "give it a type, e.g. `let x: ?i32 = None` (decisions D-067)"
        if kind == "Result":
            help = "give it a type, e.g. `let r: MyError!u32 = Ok(1)` (decisions D-067)"
        self.error("T018", f"cannot infer the type of `{shown}`", span, label="type unknown", help=help)
        return self.err_expr(span)

    def is_error_name(self, e: ast.Field) -> bool:
        """``error.Name`` (spec 5.5, 6.4; D-124): ``error`` names no local
        or item here (like the prelude's ``Some`` / ``Ok``, a declaration
        named ``error`` shadows it)."""
        base = unparen(e.base)
        if not isinstance(base, ast.Name) or base.ident != "error":
            return False
        return self.scope.lookup("error") is None and self.c.lookup_name("error", None) is None

    def check_error_name(self, e: ast.Field, expected: T.Type | None) -> hir.HExpr:
        """``error.Name`` (decisions D-124): a payload-less member of an
        inferred error set, Zig-style.  Where this ``!T`` function's own set
        is expected (``return Err(error.TooLong)``) it adds ``Name`` to the
        set; where another, resolved set is expected it is that set's
        variant ``Name``; anywhere else it has no type."""
        name = e.name
        if is_err(expected):
            return self.err_expr(e.span)
        if isinstance(expected, T.EnumType) and expected.error_set is not None:
            info = expected.error_set
            if expected is self.own_error_set():
                info.add_source("name", None, name, e.span)
                return hir.HErrorName(expected, e.span, name)
            if self.set_unknown(expected, e.span):
                return self.err_expr(e.span)
            k = expected.variant_index(name)
            if k is None:
                if not info.has_error:
                    self.error("N004", f"no variant named `{name}` in `{expected}`", e.name_span,
                               label="unknown variant",
                               help=f"`error.Name` adds a variant only to the error set of the `!T` function it is "
                                    f"written in; `{expected.name}` is inferred from `{info.fn_name}` "
                                    "(decisions D-124)")
                return self.err_expr(e.span)
            payload = expected.variants[k].payload
            if payload is not None:
                self.error("T002", f"`{expected.name}.{name}` takes a payload of type `{payload}`", e.span,
                           label="payload missing", help=f"write `{expected.name}.{name}(...)`")
                return self.err_expr(e.span)
            return hir.HMakeEnum(expected, e.span, k, None)
        if expected is not None and is_error_enum(expected):
            assert isinstance(expected, T.EnumType)
            self.error("T001", f"mismatched types: expected `{expected}`, found the error name `error.{name}`",
                       e.span, label=f"expected `{expected}`",
                       help=f"`error.Name` is a member of an inferred error set (a function returning `!T`); "
                            f"for `{expected}` write `{expected.name}.{name}` or `.{name}` (decisions D-124)")
            return self.err_expr(e.span)
        if T.is_result(expected) and isinstance(expected, T.EnumType) and T.is_error_set(expected.args[1]):
            self.error("T001", f"mismatched types: expected `{expected}`, found the error name `error.{name}`",
                       e.span, label=f"expected `{expected}`", help=f"an error is returned as `Err(error.{name})`")
            return self.err_expr(e.span)
        self.error("T018", f"cannot infer the error set of `error.{name}`", e.span, label="error set unknown",
                   help="`error.Name` is a member of the error set inferred for a function returning `!T`: write "
                        f"`return Err(error.{name})` in such a function (decisions D-124)")
        return self.err_expr(e.span)

    def check_error_name_pat(self, p: ast.EnumPat, path: ast.Field, ty: T.Type, mode: str) -> hir.HPattern:
        """The pattern ``error.Name``: variant ``Name`` of the inferred error
        set being matched (D-124)."""
        if is_err(ty):
            if p.sub is not None:
                self.bind_error_names(p.sub)
            return hir.HPatWild(p.span, ERR)
        if not T.is_error_set(ty):
            self.error("T001", f"mismatched types: expected `{ty}`, found the error-set pattern `error.{path.name}`",
                       p.span, label=f"expected `{ty}`",
                       help=f"`error.Name` patterns match the variants of an inferred error set; write `.{path.name}` "
                            "for a variant of an enum (decisions D-124)")
            if p.sub is not None:
                self.bind_error_names(p.sub)
            return hir.HPatWild(p.span, ERR)
        return self.check_variant_pat(p.span, None, "dot", path.name, p.sub, ty, mode, path.name_span)

    def check_dot_variant(self, name: str, args: list[ast.Expr] | None, span: Span, name_span: Span,
                          expected: T.Type | None) -> hir.HExpr:
        """``.Red`` / ``.Circle(r)``: a variant of the expected enum type
        (or of the payload of an expected ``?E``).  Where this ``!T``
        function's own error set is expected, ``.Name`` is ``error.Name``
        (D-124)."""
        own = self.own_error_set()
        if own is not None and expected is own and own.error_set is not None:
            if args is None:
                own.error_set.add_source("name", None, name, span)
                return hir.HErrorName(own, span, name)
            self.infer_args(args)
            self.error("T018", f"`.{name}(...)` cannot name a variant of `{own.name}`: its variants are still being "
                       "inferred", span, label="variant unknown",
                       help=f"build the variant of its error enum, `Err(MyError.{name}(..))`; a payload-less "
                            f"`.{name}` or `error.{name}` adds a new name (decisions D-124)")
            return self.err_expr(span)
        if self.set_unknown(expected, span) or (
                isinstance(expected, T.EnumType) and expected.builtin == "Option"
                and self.set_unknown(expected.args[0], span)):
            self.infer_args(args)  # T031 (once per set and body): nothing more (D-124)
            return self.err_expr(span)
        target: T.Type | None = None
        if expected is not None and T.is_enum_like(expected) and T.variant_index_of(expected, name) is not None:
            target = expected
        elif isinstance(expected, T.EnumType) and expected.builtin == "Option":
            inner = expected.args[0]
            if T.is_enum_like(inner) and T.variant_index_of(inner, name) is not None:
                target = inner
        if target is None:
            self.infer_args(args)
            if is_err(expected):
                return self.err_expr(span)
            if isinstance(expected, T.EnumType) and expected.error_set is not None and expected.error_set.has_error:
                return self.err_expr(span)  # the set may miss it: its function had errors (no cascade)
            if expected is not None and T.is_enum_like(expected):
                self.error("N004", f"no variant named `{name}` in `{expected}`", name_span, label="unknown variant")
                return self.err_expr(span)
            self.error("T018", f"cannot infer the enum type of `.{name}`", span, label="type unknown",
                       help=f"write `Type.{name}`, or use it where an enum value is expected (decisions D-067)")
            return self.err_expr(span)
        k = T.variant_index_of(target, name)
        assert k is not None
        self.c.check_variant_visible(target, name, name_span)
        return self.make_variant(target, k, args, span, name_span)

    def check_try_from(self, e: ast.Call, tp: T.IntType) -> hir.HExpr:
        """``U.try_from(x)``: ``?U``, None if the value does not fit (spec
        5.2; decisions D-072)."""
        if len(e.args) != 1:
            self.error("T002", f"`{tp}.try_from` takes 1 argument but {len(e.args)} were given", e.span,
                       label="expected 1 argument")
            self.infer_args(e.args)
            return self.err_expr(e.span)
        h = self.operand_value(e.args[0], None)
        if is_err(h.ty):
            return self.err_expr(e.span)
        if is_never(h.ty):
            return h
        opt = self.c.option_of(tp)
        if isinstance(h, hir.HIntLit) and (is_comptime_int(h.ty) or is_int(h.ty)):
            if tp.contains(h.value):
                return hir.HMakeEnum(opt, e.span, T.SOME_VARIANT, hir.HIntLit(tp, e.span, h.value))
            return hir.HMakeEnum(opt, e.span, T.NONE_VARIANT, None)
        if not is_int(h.ty):
            self.error("T001", f"`{tp}.try_from` converts an integer, found `{h.ty}`", h.span,
                       label="expected an integer")
            return self.err_expr(e.span)
        return hir.HIntConvert(opt, e.span, "try_from", h)

    def check_int_method(self, e: ast.Call, callee: ast.Field, cur: hir.HExpr) -> hir.HExpr:
        """``x.truncate(U)`` and ``a.checked_add(b)`` (+ sub, mul, div, rem):
        the explicit no-panic integer operations (spec 5.2; D-072)."""
        name = callee.name
        if len(e.args) != 1:
            self.error("T002", f"`{name}` takes 1 argument but {len(e.args)} were given", e.span,
                       label="expected 1 argument")
            if name != "truncate":
                self.infer_args(e.args)
            return self.err_expr(e.span)
        if name == "truncate":
            target = self.eval_type(e.args[0])
            if is_err(target):
                return self.err_expr(e.span)
            if not isinstance(target, T.IntType):
                self.error("T001", f"`truncate` takes an integer type, found `{target}`", e.args[0].span,
                           label="expected an integer type", help="write `x.truncate(u8)`")
                return self.err_expr(e.span)
            recv = self.use_value(cur)
            if isinstance(recv, hir.HIntLit):
                return hir.HIntLit(target, e.span, wrap_int(recv.value, target))
            if recv.ty == target:
                return recv
            return hir.HIntConvert(target, e.span, "truncate", recv)
        op = CHECKED_METHODS[name]
        lhs = self.use_value(cur)
        if is_comptime_int(lhs.ty):
            rhs = self.operand_value(e.args[0], None)
            if is_err(rhs.ty):
                return self.err_expr(e.span)
            if is_int(rhs.ty):
                lhs = self.coerce(lhs, rhs.ty)
            else:
                lhs = self.materialize(lhs, None)
                rhs = self.coerce(self.materialize(rhs, lhs.ty), lhs.ty)
        else:
            rhs = self.expr_to(e.args[0], lhs.ty)
        if is_err(lhs.ty) or is_err(rhs.ty):
            return self.err_expr(e.span)
        ty = lhs.ty
        if not isinstance(ty, T.IntType):
            self.error("T007", f"`{name}` needs integer operands, found `{ty}`", callee.name_span,
                       label="not an integer")
            return self.err_expr(e.span)
        opt = self.c.option_of(ty)
        if isinstance(lhs, hir.HIntLit) and isinstance(rhs, hir.HIntLit):
            a = lhs.value
            b = rhs.value
            ok = True
            v = 0
            if op == "add":
                v = a + b
            elif op == "sub":
                v = a - b
            elif op == "mul":
                v = a * b
            elif b == 0:
                ok = False
            elif op == "div":
                v = trunc_div(a, b)
            else:
                v = trunc_rem(a, b)
            if ok and ty.contains(v) and not (op == "rem" and ty.signed and a == ty.min and b == -1):
                return hir.HMakeEnum(opt, e.span, T.SOME_VARIANT, hir.HIntLit(ty, e.span, v))
            return hir.HMakeEnum(opt, e.span, T.NONE_VARIANT, None)
        return hir.HCheckedArith(opt, e.span, op, lhs, rhs)

    def check_int_op(self, e: ast.Call, callee: ast.Field, cur: hir.HExpr) -> hir.HExpr:
        """``a.saturating_add(b)`` (sub, mul), ``a.shl_wrapping(n)`` /
        ``a.shr_wrapping(n)``, ``a.min(b)`` / ``a.max(b)``, ``x.clamp(lo,
        hi)``: always-allowed integer operations (spec 5.2; decisions D-116).
        The operands have one integer type (a ``comptime_int`` takes the
        other's, two constants default to ``i32``), except a shift amount,
        which may have any integer type (D-115).  Constants fold."""
        name = callee.name
        want = INT_OP_METHODS[name]
        if len(e.args) != want:
            plural = "argument" if want == 1 else "arguments"
            self.error("T002", f"`{name}` takes {want} {plural} but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label=f"expected {want} {plural}")
            self.infer_args(e.args)
            return self.err_expr(e.span)
        lhs = self.use_value(cur)
        if name == "shl_wrapping" or name == "shr_wrapping":
            return self.check_wrapping_shift(e, callee, lhs)
        args: list[hir.HExpr] = [lhs]
        for a in e.args:
            hint = lhs.ty if is_int(lhs.ty) else None
            h = self.operand_value(a, hint)
            if is_err(h.ty):
                return self.err_expr(e.span)
            args.append(h)
        ty: T.Type | None = None
        for h in args:
            if is_int(h.ty):
                ty = h.ty
                break
        if ty is None:
            ty = T.I32
        for h in args:
            if is_never(h.ty):
                return self.int_op_never(args, e.span)
        out: list[hir.HExpr] = []
        for h in args:
            if is_comptime_int(h.ty):
                h = self.coerce(h, ty)
            elif h.ty != ty:
                self.error("T007", f"mismatched operand types for `{name}`: `{ty}` and `{h.ty}`", h.span,
                           label="operand types differ",
                           help="there are no implicit integer conversions; widen with `as` (decisions D-020)")
                return self.err_expr(e.span)
            if is_err(h.ty):
                return self.err_expr(e.span)
            out.append(h)
        assert isinstance(ty, T.IntType)
        consts: list[int] = []
        for h in out:
            if isinstance(h, hir.HIntLit):
                consts.append(h.value)
        if len(consts) == len(out):
            return hir.HIntLit(ty, e.span, fold_int_op(name, consts, ty))
        return hir.HIntOp(ty, e.span, name, out)

    def int_op_never(self, args: list[hir.HExpr], span: Span) -> hir.HExpr:
        """An integer method with a diverging operand: evaluate the operands
        up to the first diverging one; the call is `never` (D-063)."""
        stmts: list[hir.HStmt] = []
        for h in args:
            if is_never(h.ty):
                return hir.HBlock(T.NEVER, span, stmts, h, span)
            if not isinstance(h, hir.HIntLit):
                stmts.append(hir.HExprStmt(h.span, self.materialize(h, None)))
        return self.err_expr(span)

    def check_wrapping_shift(self, e: ast.Call, callee: ast.Field, lhs: hir.HExpr) -> hir.HExpr:
        """``a.shl_wrapping(n)`` / ``a.shr_wrapping(n)``: the shift by ``n &
        (bits - 1)``, so it is always allowed (spec 5.2; D-116)."""
        name = callee.name
        amount = self.operand_value(e.args[0], None)
        if is_err(lhs.ty) or is_err(amount.ty):
            return self.err_expr(e.span)
        if is_comptime_int(lhs.ty):
            # The amount's type says nothing about the shifted value's
            # (D-115): a constant receiver is an `i32`, like `1 << n` (D-003).
            lhs = self.materialize(lhs, None)
        if is_never(lhs.ty):
            return lhs
        lt = lhs.ty
        if not isinstance(lt, T.IntType):
            self.error("T007", f"`{name}` needs an integer, found `{lt}`", callee.name_span,
                       label="not an integer")
            return self.err_expr(e.span)
        if is_never(amount.ty):
            return hir.HBlock(T.NEVER, e.span, [hir.HExprStmt(lhs.span, lhs)], amount, e.span)
        if not (is_int(amount.ty) or is_comptime_int(amount.ty)):
            self.error("T007", f"shift amount must be an integer, found `{amount.ty}`", amount.span,
                       label="not an integer")
            return self.err_expr(e.span)
        if isinstance(amount, hir.HIntLit):
            k = amount.value & (lt.bits - 1)
            if isinstance(lhs, hir.HIntLit):
                if name == "shl_wrapping":
                    return hir.HIntLit(lt, e.span, wrap_int(lhs.value << k, lt))
                return hir.HIntLit(lt, e.span, lhs.value >> k)
            amount = hir.HIntLit(lt, amount.span, k)
        return hir.HIntOp(lt, e.span, name, [lhs, amount])

    def check_variant_query(self, e: ast.Call, callee: ast.Field, cur: hir.HExpr, st: T.Type) -> hir.HExpr:
        """``o.is_some()`` / ``is_none()`` on ``?T``, ``r.is_ok()`` / ``is_err()``
        on ``E!T``: a by-reference ``match`` (nothing is consumed)."""
        name = callee.name
        k = -1
        if name == "is_some" or name == "is_none":
            if T.is_option(st):
                k = T.SOME_VARIANT
                if name == "is_none":
                    k = T.NONE_VARIANT
        elif T.is_result(st):
            k = T.OK_VARIANT
            if name == "is_err":
                k = T.ERR_VARIANT
        if k < 0:
            help = "`?T` values have `is_some()` and `is_none()`"
            if T.is_result(st):
                help = "`E!T` values have `is_ok()` and `is_err()`"
            self.error("N004", f"no method named `{name}` on type `{st}`", callee.name_span,
                       label="method not found", help=help)
            self.infer_args(e.args)
            return self.err_expr(e.span)
        if len(e.args) != 0:
            self.error("T002", f"`{name}` takes no arguments", e.span, label="expected no arguments")
            self.infer_args(e.args)
            return self.err_expr(e.span)
        place = cur
        if not hir.is_place(cur):
            if T.is_linear(st):
                self.report_linear_temp_borrow(cur)
                return self.err_expr(e.span)
            place = hir.HDeref(st, cur.span, hir.HAddrOf(T.RefType(st, False), cur.span, cur, False))
        sub: hir.HPattern | None = None
        pt = T.variant_payload(st, k)
        if pt is not None:
            sub = hir.HPatWild(callee.name_span, pt)
        arms = [
            hir.HMatchArm([hir.HPatVariant(callee.name_span, st, k, sub)], hir.HBoolLit(T.BOOL, e.span, True), e.span),
            hir.HMatchArm([hir.HPatWild(callee.name_span, st)], hir.HBoolLit(T.BOOL, e.span, False), e.span),
        ]
        return hir.HMatch(T.BOOL, e.span, place, arms, callee.name_span, "ref")

    def check_get(self, e: ast.Call, recv: hir.HExpr, cur: hir.HExpr, st: T.Type, name: str) -> hir.HExpr:
        """``xs.get(i)``: ``?&T``, None when ``i >= xs.len``; ``xs.slice(a,
        b)``: ``?[]T``, None unless ``a <= b <= xs.len`` (spec 5.3)."""
        want = 1
        if name == "slice":
            want = 2
        if len(e.args) != want:
            plural = "s"
            if want == 1:
                plural = ""
            self.error("T002", f"`{name}` takes {want} argument{plural} but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span,
                       label=f"expected {want} argument{plural}")
            self.infer_args(e.args)
            return self.err_expr(e.span)
        idxs: list[hir.HExpr] = []
        for a in e.args:
            idxs.append(self.index_operand(a))
        for ix in idxs:
            if is_err(ix.ty):
                return self.err_expr(e.span)
        idx = idxs[0]
        if isinstance(st, T.SliceType):
            base = self.use_value(cur)
            elem = st.elem
        else:
            assert isinstance(st, T.ArrayType)
            elem = st.elem
            if isinstance(recv.ty, T.RefType) and not recv.ty.mut and recv.ty.pointee == st:
                base = recv
            else:
                if not hir.is_place(cur) and T.is_linear(st):
                    self.report_linear_temp_borrow(cur)
                    return self.err_expr(e.span)
                base = hir.HAddrOf(T.RefType(st, False), cur.span, cur, False)
        if name == "slice":
            sty = self.c.option_of(T.SliceType(elem, False))
            if always_diverges(idxs[0]):
                return self.diverging_after([base], idxs[0], e.span)
            if always_diverges(idxs[1]):
                return self.diverging_after([base, idxs[0]], idxs[1], e.span)
            return hir.HSliceGet(sty, e.span, base, idxs[0], idxs[1])
        ty = self.c.option_of(T.RefType(elem, False))
        if is_err(ty):
            return self.err_expr(e.span)
        if always_diverges(idx):
            return self.diverging_after([base], idx, e.span)
        return hir.HIndexGet(ty, e.span, base, idx)

    # -- operators -----------------------------------------------------------

    def check_unary(self, e: ast.Unary, expected: T.Type | None) -> hir.HExpr:
        op = e.op
        if (op == "&" or op == "&mut" or op == "*") and self.c.is_type_like(e.operand, self.owner, self.scope):
            # `&T`, `*T` as a value: a type (phase 4b, decisions D-145).
            if not self.in_comptime():
                return self.runtime_type_expr(e, "`" + source_text(e.span) + "`")
            t = self.eval_type(e)
            if is_err(t):
                return self.err_expr(e.span)
            return hir.HTypeValue(T.TYPE, e.span, t)
        if op == "-":
            inner = unparen(e.operand)
            if isinstance(inner, ast.IntLit):
                lit = self.check_int_lit(inner, True)
                if isinstance(lit, hir.HIntLit):
                    return hir.HIntLit(lit.ty, e.span, lit.value)
                if isinstance(lit, hir.HFloatLit):
                    return hir.HFloatLit(lit.ty, e.span, lit.value)
                return lit
            if isinstance(inner, ast.FloatLit):
                flit = self.check_float_lit(inner, True)
                if isinstance(flit, hir.HFloatLit):
                    return hir.HFloatLit(flit.ty, e.span, flit.value)
                return flit
            h = self.operand_value(e.operand, expected)
            if is_err(h.ty):
                return self.err_expr(e.span)
            if is_never(h.ty):
                return h  # the operand diverges, so does `-x` (spec 3, D-063)
            if self.constrained_misuse(h.ty, "the operator `-`", kw_span(e.span, 1)):
                return self.err_expr(e.span)
            if is_opaque(h.ty):
                return self.opaque_op(e.span, [h], [], None)  # the generic pre-check (D-148)
            if is_float(h.ty) or is_comptime_float(h.ty):
                # IEEE negation never traps (decisions D-056).
                if isinstance(h, hir.HFloatLit):
                    return hir.HFloatLit(h.ty, e.span, -h.value)
                return hir.HUnary(h.ty, e.span, "fneg", h)
            if not (is_int(h.ty) or is_comptime_int(h.ty)):
                self.error("T007", f"cannot negate a value of type `{h.ty}`", e.span, label="not an integer")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                v = -h.value
                ty = h.ty
                if isinstance(ty, T.IntType) and not ty.contains(v):
                    self.error("T004", f"constant expression overflows `{ty}`: {v}", e.span,
                               label=f"out of range for `{ty}` ({range_text(ty)})")
                    return self.err_expr(e.span)  # no cascading T001
                return hir.HIntLit(h.ty, e.span, v)
            # The range analysis on CIR proves it or reports P001 (D-114).
            return hir.HUnary(h.ty, e.span, "neg", h)
        if op == "not":
            h = self.expr_to(e.operand, T.BOOL)
            if is_err(h.ty):
                return self.err_expr(e.span)
            if isinstance(h, hir.HBoolLit):
                return hir.HBoolLit(T.BOOL, e.span, not h.value)
            return hir.HUnary(T.BOOL, e.span, "not", h)
        if op == "~":
            h = self.operand_value(e.operand, expected)
            if is_err(h.ty):
                return self.err_expr(e.span)
            if is_never(h.ty):
                return h  # the operand diverges (spec 3, D-063)
            if self.constrained_misuse(h.ty, "the operator `~`", kw_span(e.span, 1)):
                return self.err_expr(e.span)
            if is_opaque(h.ty):
                return self.opaque_op(e.span, [h], [], None)  # the generic pre-check (D-148)
            h = self.materialize(h, expected)
            ty = h.ty
            if not isinstance(ty, T.IntType):
                self.error("T007", f"operator `~` cannot be applied to `{ty}`", e.span,
                           label="not an integer")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                return hir.HIntLit(ty, e.span, wrap_int(~h.value, ty))
            return hir.HUnary(ty, e.span, "bitnot", h)
        if op == "&" or op == "&mut":
            return self.check_borrow(e, op == "&mut", expected)
        if op == "*":
            return self.check_deref(e)
        if op == "try":
            return self.check_try(e.operand, kw_span(e.span, 3), e.span)
        self.error("T015", f"unary operator `{op}` is not supported", e.span)
        return self.err_expr(e.span)

    def check_borrow(self, e: ast.Unary, mut: bool, expected: T.Type | None) -> hir.HExpr:
        hint = None
        if isinstance(expected, T.RefType):
            hint = expected.pointee
        inner = unparen(e.operand)
        lit_topic: TopicCtx | None = None
        if isinstance(inner, ast.Name) and inner.ident == "_":
            lit_topic = self.topic_of(inner.hygiene)
            if lit_topic is not None and lit_topic.literal is None:
                lit_topic = None
        if lit_topic is not None:
            # `5 |> f(&_)`: the borrow is of the pipeline's one (immutable)
            # value, its hidden local (decisions D-134).
            h = self.literal_topic_place(lit_topic, inner.span, hint)
        else:
            h = self.check_expr(e.operand, hint)
        if is_err(h.ty):
            return self.err_expr(e.span)
        h = self.materialize(h, hint)
        if hir.is_place(h):
            if mut:
                reason = self.place_mutability(h)
                if reason is not None:
                    self.error("T006", f"cannot borrow `{path_str(h)}` as mutable", e.span, label=reason,
                               help=self.mutability_help(h))
        elif mut and (isinstance(h, hir.HMetaValue) or (isinstance(h, hir.HMeta) and is_meta_field_op(h.op))):
            # `&mut g.tokens`, `&mut Q` of a constant `Tokens`: a write
            # through it would change a copy (decisions D-173, D-179).
            self.error("T006", f"cannot borrow `{source_text(e.operand.span)}` as mutable", e.span,
                       label=self.code_readonly_reason(h),
                       help="copy it into a `var` first: `var t = " + source_text(e.operand.span) + "` "
                            "(decisions D-173)")
            return self.err_expr(e.span)
        elif T.is_linear(h.ty):
            self.report_linear_temp_borrow(h)
        return hir.HAddrOf(T.RefType(h.ty, mut), e.span, h, mut)

    def check_deref(self, e: ast.Unary) -> hir.HExpr:
        h = self.check_expr(e.operand, None)
        t = h.ty
        if is_err(t):
            return self.err_expr(e.span)
        if isinstance(t, (T.RefType, T.RawPtrType)) and not self.c.check_type_size(t.pointee, e.span):
            return self.err_expr(e.span)  # no such value can exist (D-066)
        if isinstance(t, T.RefType):
            return hir.HDeref(t.pointee, e.span, h)
        if isinstance(t, T.RawPtrType):
            self.require_unsafe("dereference of a raw pointer", e.span)
            if t.nullable:
                self.error("T007", f"cannot dereference a value of the nullable pointer type `{t}`", e.span,
                           label="may be null",
                           help="get the non-null pointer first: `match p { Some(q) => ..., None => ... }` "
                                "(decisions D-060, D-067)")
                return self.err_expr(e.span)
            return hir.HDeref(t.pointee, e.span, h)
        if self.constrained_misuse(t, "dereferencing", kw_span(e.span, 1)):
            return self.err_expr(e.span)  # phase 4g (D-199)
        self.error("T007", f"type `{t}` cannot be dereferenced", e.span, label="not a reference or pointer")
        return self.err_expr(e.span)

    def check_binary(self, e: ast.Binary, expected: T.Type | None) -> hir.HExpr:
        op = e.op
        op_span = e.op_span if e.op_span is not None else e.span
        if op == "and" or op == "or":
            lhs = self.expr_to(e.lhs, T.BOOL)
            rhs = self.expr_to(e.rhs, T.BOOL)
            if is_err(lhs.ty) or is_err(rhs.ty):
                return self.err_expr(e.span)
            if isinstance(lhs, hir.HBoolLit) and isinstance(rhs, hir.HBoolLit):
                if op == "and":
                    return hir.HBoolLit(T.BOOL, e.span, lhs.value and rhs.value)
                return hir.HBoolLit(T.BOOL, e.span, lhs.value or rhs.value)
            return hir.HBinary(T.BOOL, e.span, "land" if op == "and" else "lor", lhs, rhs, op_span)
        if op == "..":
            self.error("T015", "feature not supported yet: a range `a..b` is only allowed as the iterable of "
                       "a `for` loop (`for i in a..b`) or in slicing (`xs[a..b]`)", op_span,
                       label="not supported here", help="range values arrive with range types in phase 3 "
                       "(decisions D-079)")
            return self.err_expr(e.span)
        if op == "**":
            return self.check_repeat(e, expected)
        if op == "??":
            return self.check_coalesce(e, op_span, expected)
        if op == "|>":
            return self.check_pipeline(e, op_span, expected)
        if op in CMP_OPS:
            lhs, rhs = self.cmp_operands(e.lhs, e.rhs, op, op_span)
            return self.binary_op(op, lhs, rhs, e.span, op_span, None)
        if op in SHIFT_OPS:
            lhs = self.operand_value(e.lhs, expected)
            rhs = self.operand_value(e.rhs, None)
            return self.binary_op(op, lhs, rhs, e.span, op_span, expected)
        if op in ARITH_OPS or op in WRAP_OPS or op in BIT_OPS or op in DIV_OPS:
            lhs = self.operand_value(e.lhs, expected)
            rhint = lhs.ty if (is_int(lhs.ty) or is_float(lhs.ty)) else expected
            rhs = self.operand_value(e.rhs, rhint)
            return self.binary_op(op, lhs, rhs, e.span, op_span, expected)
        self.error("T015", f"binary operator `{op}` is not supported", op_span)
        return self.err_expr(e.span)

    def cmp_operands(self, le: ast.Expr, re: ast.Expr, op: str, op_span: Span) -> tuple[hir.HExpr, hir.HExpr]:
        """The operands of a comparison, typed against each other.  Like
        ``1 == x`` for scalars, a tuple literal takes its element types from
        the other side, elementwise when both sides are tuple literals
        (``(1, 2) == t``, ``(1, 3) != (0u8, 3i64)``; decisions D-059).
        Evaluation order stays left to right; only the checking order
        differs."""
        lu = unparen(le)
        ru = unparen(re)
        if (isinstance(lu, ast.Tuple) and isinstance(ru, ast.Tuple) and len(lu.elems) == len(ru.elems)
                and len(lu.elems) > 0):
            ls: list[hir.HExpr] = []
            rs: list[hir.HExpr] = []
            bad = False
            i = 0
            while i < len(lu.elems):
                l, r = self.cmp_operands(lu.elems[i], ru.elems[i], op, op_span)
                if is_err(l.ty) or is_err(r.ty):
                    bad = True
                else:
                    l, r, ty = self.unify_operands(op, l, r, op_span, None)
                    if is_err(ty):
                        bad = True
                    else:
                        l = self.materialize(l, None)
                        r = self.materialize(r, None)
                ls.append(l)
                rs.append(r)
                i += 1
            if bad:
                return self.err_expr(lu.span), self.err_expr(ru.span)
            lts: list[T.Type] = []
            rts: list[T.Type] = []
            for h in ls:
                lts.append(h.ty)
            for h in rs:
                rts.append(h.ty)
            return (hir.HTupleLit(T.TupleType(tuple(lts)), lu.span, ls),
                    hir.HTupleLit(T.TupleType(tuple(rts)), ru.span, rs))
        if ((isinstance(lu, ast.Tuple) and not isinstance(ru, ast.Tuple))
                or (self.is_untyped_variant(lu) and not self.is_untyped_variant(ru))):
            rhs = self.operand_value(re, None)
            lhint: T.Type | None = None
            if isinstance(rhs.ty, T.TupleType) or T.is_enum_like(rhs.ty):
                # `(1, 2) == t` checks the literal against `t`'s type, `None
                # == p` the variant (decisions D-078)
                lhint = rhs.ty
            lhs = self.operand_value(le, lhint)
            return lhs, rhs
        lhs = self.operand_value(le, None)
        rhint: T.Type | None = None
        if is_int(lhs.ty) or is_float(lhs.ty) or isinstance(lhs.ty, T.TupleType) or T.is_enum_like(lhs.ty):
            # `t == (1, 2)` checks the literal against `t`'s type; `p ==
            # None` builds `p`'s `None` (`null` for `?*T`, D-078)
            rhint = lhs.ty
        rhs = self.operand_value(re, rhint)
        return lhs, rhs

    def is_untyped_variant(self, e: ast.Expr) -> bool:
        """``None``, ``Some(x)``, ``Ok(x)``, ``Err(x)``, ``.V``, ``.V(x)``:
        a variant that takes its enum from the expected type."""
        e = unparen(e)
        if isinstance(e, ast.Call):
            e = unparen(e.callee)
        if isinstance(e, ast.DotName):
            return True
        return isinstance(e, ast.Name) and self.is_builtin_variant(e.ident)

    def unify_operands(self, op: str, l: hir.HExpr, r: hir.HExpr, op_span: Span,
                       expected: T.Type | None) -> tuple[hir.HExpr, hir.HExpr, T.Type]:
        """Bring both operands to one type (D-020); ``comptime_int`` coerces to
        the other side.  Returns ERR as the type after reporting T007."""
        lt = l.ty
        rt = r.ty
        if is_never(lt) and is_never(rt):
            return l, r, T.NEVER
        if is_never(lt):
            r = self.materialize(r, expected)
            return hir.HCoerce(r.ty, l.span, l, "never"), r, r.ty
        if is_never(rt):
            l = self.materialize(l, expected)
            return l, hir.HCoerce(l.ty, r.span, r, "never"), l.ty
        if is_comptime_int(lt) and is_comptime_int(rt):
            return l, r, T.COMPTIME_INT
        if is_comptime_float(lt) and is_comptime_float(rt):
            return l, r, T.COMPTIME_FLOAT
        if self.closed_misuse_any([l, r], f"the operator `{op}`", op_span):
            return l, r, ERR  # phase 4g (D-199)
        if is_comptime_int(lt):
            if is_int(rt):
                return self.coerce(l, rt), r, rt
            self.error("T007", f"invalid operand types for `{op}`: integer constant and `{rt}`", op_span,
                       label="operand types differ", help=self.int_const_help(l, rt))
            return l, r, ERR
        if is_comptime_int(rt):
            if is_int(lt):
                return l, self.coerce(r, lt), lt
            self.error("T007", f"invalid operand types for `{op}`: `{lt}` and integer constant", op_span,
                       label="operand types differ", help=self.int_const_help(r, lt))
            return l, r, ERR
        if is_comptime_float(lt):
            if is_float(rt):
                return self.coerce(l, rt), r, rt
            self.error("T007", f"invalid operand types for `{op}`: float constant and `{rt}`", op_span,
                       label="operand types differ")
            return l, r, ERR
        if is_comptime_float(rt):
            if is_float(lt):
                return l, self.coerce(r, lt), lt
            self.error("T007", f"invalid operand types for `{op}`: `{lt}` and float constant", op_span,
                       label="operand types differ")
            return l, r, ERR
        if is_null(lt) or is_null(rt):
            return self.unify_null(op, l, r, op_span)
        if isinstance(lt, T.RawPtrType) and isinstance(rt, T.RawPtrType) and lt != rt and lt.pointee == rt.pointee:
            # Compare `*mut T` with `*T` / `?*T` at the weaker type (D-060).
            common = T.RawPtrType(lt.pointee, lt.mut and rt.mut, lt.nullable or rt.nullable)
            return self.coerce(l, common), self.coerce(r, common), common
        if lt == rt:
            return l, r, lt
        help = None
        if isinstance(l, hir.HIntLit) and l.is_char and is_int(rt):
            help = char_lit_help(l, rt)
        elif isinstance(r, hir.HIntLit) and r.is_char and is_int(lt):
            help = char_lit_help(r, lt)
        elif is_int(lt) and is_int(rt):
            help = "there are no implicit integer conversions; widen with `as` (decisions D-020)"
        self.error("T007", f"mismatched operand types for `{op}`: `{lt}` and `{rt}`", op_span,
                   label="operand types differ", help=help)
        return l, r, ERR

    def int_const_help(self, lit: hir.HExpr, other: T.Type) -> str | None:
        if is_float(other) and isinstance(lit, hir.HIntLit):
            return f"write a float literal: `{lit.value}.0` (decisions D-056)"
        return None

    def unify_null(self, op: str, l: hir.HExpr, r: hir.HExpr,
                   op_span: Span) -> tuple[hir.HExpr, hir.HExpr, T.Type]:
        """`p == null` / `null == p` with ``p: ?*T`` (decisions D-060)."""
        other = r.ty
        if is_null(r.ty):
            other = l.ty
        if is_null(other):
            self.error("T018", "cannot infer the type of `null`", op_span, label="type unknown",
                       help="compare `null` with a value of a nullable pointer type `?*T` (decisions D-060)")
            return l, r, ERR
        if not isinstance(other, T.RawPtrType):
            self.error("T007", f"invalid operand types for `{op}`: `null` and `{other}`", op_span,
                       label="operand types differ",
                       help="`null` is the value of nullable raw pointer types `?*T` (decisions D-060)")
            return l, r, ERR
        if not other.nullable:
            self.error("T007", f"invalid operand types for `{op}`: `{other}` is never null", op_span,
                       label="cannot be null",
                       help=f"a pointer that may be null has type `?{other}` (decisions D-060)")
            return l, r, ERR
        return self.coerce(l, other), self.coerce(r, other), other

    def float_op(self, op: str, l: hir.HExpr, r: hir.HExpr, ty: T.Type, span: Span,
                 op_span: Span) -> hir.HExpr:
        """``+ - * /`` on floats: IEEE 754, never a trap, always allowed
        (decisions D-056)."""
        name = ""
        if op == "+":
            name = "fadd"
        elif op == "-":
            name = "fsub"
        elif op == "*":
            name = "fmul"
        elif op == "/":
            name = "fdiv"
        if name == "":
            self.error("T007", f"operator `{op}` cannot be applied to `{ty}`", op_span,
                       label="not a float operator",
                       help="floats support `+ - * /` and comparisons (IEEE 754, decisions D-056)")
            return self.err_expr(span)
        if isinstance(l, hir.HFloatLit) and isinstance(r, hir.HFloatLit):
            v = round_float(fold_float(op, l.value, r.value), ty)
            return hir.HFloatLit(ty, span, v)
        return hir.HBinary(ty, span, name, l, r, op_span)

    def binary_op(self, op: str, l: hir.HExpr, r: hir.HExpr, span: Span, op_span: Span,
                  expected: T.Type | None, compound: ast.Assign | None = None) -> hir.HExpr:
        """``compound`` is the `place op= value` statement this operation
        was desugared from (for its P001 message), else None."""
        if is_err(l.ty) or is_err(r.ty):
            return self.err_expr(span)
        if self.constrained_misuse(l.ty, f"the operator `{op}`", op_span) or self.constrained_misuse(
                r.ty, f"the operator `{op}`", op_span):
            return self.err_expr(span)  # operators are no interface members (phase 4g, D-196)
        if is_opaque(l.ty) or is_opaque(r.ty):
            return self.opaque_op(span, [l, r], [], None)  # the generic pre-check (D-148)
        if op in SHIFT_OPS:
            return self.shift_op(op, l, r, span, op_span, expected)
        if op in WRAP_OPS and is_comptime_int(l.ty) and is_comptime_int(r.ty):
            target = expected if isinstance(expected, T.IntType) else T.I32
            l = self.coerce(l, target)
            r = self.coerce(r, target)
        l, r, ty = self.unify_operands(op, l, r, op_span, expected)
        if is_err(ty):
            return self.err_expr(span)
        if is_never(ty):
            # Both operands diverge (the left one first): any operand type
            # will do (spec 3, D-063).
            ty = T.I32 if not isinstance(expected, T.IntType) else expected
            if op in CMP_OPS:
                ty = T.I32
        if op in CMP_OPS:
            return self.compare_op(op, l, r, ty, span, op_span)
        if is_float(ty) or is_comptime_float(ty):
            return self.float_op(op, l, r, ty, span, op_span)
        if isinstance(ty, T.BoolType) and op in BIT_OPS:
            # `& | ^` on bool: non-short-circuit logic (decisions D-062).
            if isinstance(l, hir.HBoolLit) and isinstance(r, hir.HBoolLit):
                if op == "&":
                    return hir.HBoolLit(T.BOOL, span, l.value and r.value)
                if op == "|":
                    return hir.HBoolLit(T.BOOL, span, l.value or r.value)
                return hir.HBoolLit(T.BOOL, span, l.value != r.value)
            return hir.HBinary(T.BOOL, span, BIT_OPS[op], l, r, op_span)
        if not (is_int(ty) or is_comptime_int(ty)):
            self.error("T007", f"operator `{op}` cannot be applied to `{ty}`", op_span,
                       label="expected integer operands")
            return self.err_expr(span)
        both = isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
        if op in ARITH_OPS:
            name = ARITH_OPS[op]
            if both:
                assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
                if op == "+":
                    v = l.value + r.value
                elif op == "-":
                    v = l.value - r.value
                else:
                    v = l.value * r.value
                return self.fold_result(v, ty, span)
            # Not folded: the range analysis on CIR proves it free of
            # overflow or reports P001 at the operator (D-113, D-114).
            if compound is not None:
                return hir.HBinary(ty, span, name, l, r, op_span, compound.op, compound_wrap_help(compound, op))
            return hir.HBinary(ty, span, name, l, r, op_span)
        if op in WRAP_OPS:
            name = WRAP_OPS[op]
            if both and isinstance(ty, T.IntType):
                assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
                if op == "+%":
                    v = l.value + r.value
                elif op == "-%":
                    v = l.value - r.value
                else:
                    v = l.value * r.value
                return hir.HIntLit(ty, span, wrap_int(v, ty))
            return hir.HBinary(ty, span, name, l, r, op_span)
        if op in BIT_OPS:
            name = BIT_OPS[op]
            if both:
                assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
                if op == "&":
                    v = l.value & r.value
                elif op == "|":
                    v = l.value | r.value
                else:
                    v = l.value ^ r.value
                return hir.HIntLit(ty, span, v)
            return hir.HBinary(ty, span, name, l, r, op_span)
        if op in DIV_OPS:
            return self.div_op(op, l, r, ty, span, op_span)
        self.error("T015", f"binary operator `{op}` is not supported", op_span)
        return self.err_expr(span)

    def fold_result(self, v: int, ty: T.Type, span: Span) -> hir.HExpr:
        if isinstance(ty, T.IntType) and not ty.contains(v):
            self.error("T004", f"constant expression overflows `{ty}`: {v}", span,
                       label=f"out of range for `{ty}` ({range_text(ty)})")
            return self.err_expr(span)  # no cascading T001
        return hir.HIntLit(ty, span, v)

    def compare_op(self, op: str, l: hir.HExpr, r: hir.HExpr, ty: T.Type, span: Span,
                   op_span: Span) -> hir.HExpr:
        name = CMP_OPS[op]
        ok = is_int(ty) or is_comptime_int(ty) or is_float(ty) or is_comptime_float(ty)
        if (op == "==" or op == "!=") and isinstance(ty, T.TypeType):
            # Types compare like `types.py` does: identity for nominal types,
            # structure for structural ones (phase 4b, decisions D-145).
            if isinstance(l, hir.HTypeValue) and isinstance(r, hir.HTypeValue):
                same = l.value == r.value
                return hir.HBoolLit(T.BOOL, span, same if op == "==" else not same)
            return hir.HBinary(T.BOOL, span, name, l, r, op_span)
        if op == "==" or op == "!=":
            if isinstance(ty, (T.BoolType, T.RawPtrType)):
                ok = True
            if isinstance(ty, T.TupleType) and eq_comparable(ty):
                ok = True
        if not ok:
            help = ("integers and floats support all comparisons; `bool`, raw pointers and tuples of "
                    "comparable types support `==` and `!=` (decisions D-025, D-059)")
            if isinstance(ty, T.DynType):
                help = ("views have no `==`: they erase the type behind them; compare the values through a method "
                        "of the interface (decisions D-200)")
            if isinstance(ty, T.EnumType):
                help = "enums have no `==`: use `match`"
                if T.is_option(ty):
                    help = "enums have no `==`: use `match`, `is_some()` or `is_none()`"
                elif T.is_result(ty):
                    help = "enums have no `==`: use `match`, `is_ok()` or `is_err()`"
                help = help + " (decisions D-067)"
            self.error("T007", f"operator `{op}` cannot be applied to `{ty}`", op_span,
                       label="not comparable", help=help)
            return self.err_expr(span)
        both_num = isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
        if isinstance(l, hir.HFloatLit) and isinstance(r, hir.HFloatLit):
            both_num = True
        if both_num:
            assert isinstance(l, (hir.HIntLit, hir.HFloatLit)) and isinstance(r, (hir.HIntLit, hir.HFloatLit))
            a = l.value
            b = r.value
            if op == "==":
                res = a == b
            elif op == "!=":
                res = a != b
            elif op == "<":
                res = a < b
            elif op == "<=":
                res = a <= b
            elif op == ">":
                res = a > b
            else:
                res = a >= b
            return hir.HBoolLit(T.BOOL, span, res)
        if isinstance(l, hir.HBoolLit) and isinstance(r, hir.HBoolLit):
            if op == "==":
                return hir.HBoolLit(T.BOOL, span, l.value == r.value)
            return hir.HBoolLit(T.BOOL, span, l.value != r.value)
        return hir.HBinary(T.BOOL, span, name, l, r, op_span)

    def div_op(self, op: str, l: hir.HExpr, r: hir.HExpr, ty: T.Type, span: Span,
               op_span: Span) -> hir.HExpr:
        """``/`` and ``%`` on integers.  Two constants are folded here; a
        constant zero divisor is P002 whatever the dividend (it can never be
        proven), and the divisor becomes the placeholder 1 so the range
        analysis does not report it again.  Every other division is the
        range analysis' obligation (P002, P003; decisions D-113, D-114)."""
        name = DIV_OPS[op]
        if not isinstance(r, hir.HIntLit):
            return hir.HBinary(ty, span, name, l, r, op_span)
        if r.value == 0:
            self.error("P002", f"`{op}` by zero", op_span, label="divisor is zero",
                       help="test the divisor first, or use `checked_div` / `checked_rem` (decisions D-114)")
            if is_comptime_int(ty) or isinstance(l, hir.HIntLit):
                # Nothing to fold; a placeholder constant keeps the HIR free of
                # comptime-typed operations (lowering still runs after P-codes,
                # decisions D-044) and avoids follow-up type errors.
                return hir.HIntLit(ty, span, 0)
            return hir.HBinary(ty, span, name, l, hir.HIntLit(ty, r.span, 1), op_span)
        if not isinstance(l, hir.HIntLit):
            return hir.HBinary(ty, span, name, l, r, op_span)
        signed = is_comptime_int(ty) or (isinstance(ty, T.IntType) and ty.signed)
        if signed and r.value == -1 and isinstance(ty, T.IntType) and l.value == ty.min:
            self.error("P003", f"`{op}` of `{ty}` MIN by -1 overflows", op_span, label="MIN / -1 overflows",
                       help="use `checked_div` / `checked_rem` (decisions D-114)")
            return hir.HIntLit(ty, span, 0)
        if op == "/":
            v = trunc_div(l.value, r.value)
        else:
            v = trunc_rem(l.value, r.value)
        return self.fold_result(v, ty, span)

    def shift_op(self, op: str, l: hir.HExpr, r: hir.HExpr, span: Span, op_span: Span,
                 expected: T.Type | None) -> hir.HExpr:
        """``<<`` / ``>>``.  The result has the left operand's type; the
        amount may have any integer type (spec 5.2: it must lie in
        ``[0, bits)``; decisions D-115).  Two constants are folded here, and
        a constant amount outside ``[0, bits)`` is P004 whatever the shifted
        value (it can never be proven; the amount becomes the placeholder
        0).  Every other shift is the range analysis' obligation (P004;
        decisions D-113, D-114)."""
        name = SHIFT_OPS[op]
        if (is_comptime_int(l.ty) and is_comptime_int(r.ty)
                and (not isinstance(l, hir.HIntLit) or not isinstance(r, hir.HIntLit))):
            # Comptime integers known only when comptime code runs (D-137).
            return hir.HBinary(T.COMPTIME_INT, span, name, l, r, op_span)
        if is_comptime_int(l.ty) and is_comptime_int(r.ty):
            assert isinstance(l, hir.HIntLit) and isinstance(r, hir.HIntLit)
            amount = r.value
            if amount < 0 or amount > 4096:
                self.error("P004", f"shift amount {amount} is out of range", op_span,
                           label="invalid shift amount")
                # Placeholder constant instead of an error expression: the HIR
                # stays valid for lowering after P-codes (decisions D-044).
                return hir.HIntLit(T.COMPTIME_INT, span, 0)
            if op == "<<":
                return hir.HIntLit(T.COMPTIME_INT, span, l.value << amount)
            return hir.HIntLit(T.COMPTIME_INT, span, l.value >> amount)
        if is_comptime_int(l.ty):
            l = self.materialize(l, expected)
        lt = l.ty
        if is_never(lt):
            lt = T.I32
            l = hir.HCoerce(lt, l.span, l, "never")
        if not isinstance(lt, T.IntType):
            self.error("T007", f"operator `{op}` cannot be applied to `{lt}`", op_span,
                       label="expected an integer")
            return self.err_expr(span)
        bits = lt.bits
        if is_never(r.ty):
            r = hir.HCoerce(lt, r.span, r, "never")
            return hir.HBinary(lt, span, name, l, r, op_span)
        if not (is_int(r.ty) or is_comptime_int(r.ty)):
            self.error("T007", f"shift amount must be an integer, found `{r.ty}`", op_span,
                       label="not an integer", help="shift amounts have any integer type (decisions D-115)")
            return self.err_expr(span)
        if isinstance(r, hir.HIntLit):
            amount = r.value
            if amount < 0 or amount >= bits:
                msg = f"shift amount {amount} is not less than the bit width of `{lt}` ({bits})"
                if amount < 0:
                    msg = f"shift amount {amount} is negative"
                self.error("P004", msg, op_span, label="shift amount out of range",
                           help=f"`{lt}` shifts by 0 to {bits - 1}; `{'shl' if op == '<<' else 'shr'}_wrapping` "
                                "masks the amount (decisions D-114)")
                if isinstance(l, hir.HIntLit):
                    return hir.HIntLit(lt, span, 0)
                return hir.HBinary(lt, span, name, l, hir.HIntLit(lt, r.span, 0), op_span)
            if is_comptime_int(r.ty):
                r = hir.HIntLit(lt, r.span, amount)
            if isinstance(l, hir.HIntLit):
                if op == "<<":
                    return hir.HIntLit(lt, span, wrap_int(l.value << amount, lt))
                return hir.HIntLit(lt, span, l.value >> amount)
        return hir.HBinary(lt, span, name, l, r, op_span)

    def check_cast(self, e: ast.Cast) -> hir.HExpr:
        target = self.eval_type(e.ty)
        h = self.operand_value(e.expr, None)
        if is_err(target) or is_err(h.ty):
            return self.err_expr(e.span)
        as_span = e.span
        if e.span.expansion is None and e.expr.span.file is e.ty.span.file and e.expr.span.end <= e.ty.span.start:
            as_span = Span(e.span.file, e.expr.span.end, e.ty.span.start)
        if self.constrained_misuse(h.ty, "`as`", as_span) or self.constrained_misuse(target, "`as`", as_span):
            return self.err_expr(e.span)  # a cast is no interface member (phase 4g, D-196)
        if isinstance(target, T.RangeType):
            self.error("T012", f"`as` cannot convert to the range type `{target}`", e.span, label="invalid cast",
                       help=f"a `{target.base}` becomes a `{target}` by a coercion the range analysis proves: "
                            f"`let r: {target} = x` after testing `x` (decisions D-120)")
            return self.err_expr(e.span)
        src = h.ty
        if is_never(src):
            return hir.HCoerce(target, h.span, h, "never")
        if is_comptime_int(src) or (isinstance(h, hir.HIntLit) and h.is_char):
            if isinstance(target, T.IntType) and isinstance(h, hir.HIntLit):
                if not target.contains(h.value):
                    what = f"integer {h.value}"
                    if h.is_char:
                        kind = "byte" if src == T.U8 else "character"
                        what = f"{kind} literal {char_text(h.value)} ({h.value})"
                    self.error("T004", f"{what} does not fit in `{target}`", e.span,
                               label=f"out of range for `{target}` ({range_text(target)})")
                return hir.HIntLit(target, e.span, h.value)
            if isinstance(target, T.FloatType) and isinstance(h, hir.HIntLit):
                if not int_exact_in_float(h.value, target):
                    self.error("T004", f"integer {h.value} cannot be represented exactly in `{target}`", e.span,
                               label=f"not exact in `{target}`")
                return hir.HFloatLit(target, e.span, round_float(float(h.value), target))
            if is_comptime_int(src):
                self.error("T012", f"cannot cast an integer constant to `{target}`", e.span, label="invalid cast")
                return self.err_expr(e.span)
        if is_comptime_float(src):
            if isinstance(target, T.FloatType) and isinstance(h, hir.HFloatLit):
                return self.float_lit_to(h, target, e.span)
            self.error("T012", f"cannot cast a float constant to `{target}`", e.span, label="invalid cast",
                       help="float-to-integer conversions arrive as checked functions in phase 3 (decisions D-056)")
            return self.err_expr(e.span)
        if is_null(src):
            h = self.materialize(h, target)
            if is_err(h.ty):
                return h
            return self.check_cast_value(h, target, e)
        return self.check_cast_value(h, target, e)

    def check_cast_value(self, h: hir.HExpr, target: T.Type, e: ast.Cast) -> hir.HExpr:
        """``h as target`` for a typed ``h``: lossless conversions only
        (spec 5.2; decisions D-025, D-056, D-060, D-062)."""
        src = h.ty
        if (isinstance(src, T.IntType) and is_comptime_int(target)) or (isinstance(src, T.FloatType)
                                                                       and is_comptime_float(target)):
            # Into the comptime numbers: lossless, and only in comptime code
            # (C008 elsewhere, decisions D-137).
            if not self.in_comptime():
                self.runtime_type(target, e.ty.span, "an `as` conversion")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                return hir.HIntLit(target, e.span, h.value)
            if isinstance(h, hir.HFloatLit):
                return hir.HFloatLit(target, e.span, h.value)
            return hir.HCast(target, e.span, h)
        if isinstance(src, T.IntType) and isinstance(target, T.IntType):
            rt = range_source(h)
            if (not lossless_widening(src, target) and rt is not None and target.contains(rt.lo)
                    and target.contains(rt.hi - 1)):
                # Every value of the `Range` fits: lossless (decisions D-120).
                return hir.HCast(target, e.span, h)
            if not lossless_widening(src, target):
                shown: T.Type = src
                if rt is not None:
                    shown = rt  # the `Range` the value came from (D-120)
                self.error("T012", f"`{shown} as {target}` may lose information", e.span,
                           label="not a lossless widening",
                           help=f"`as` only widens; narrow with `{target}.try_from(x)` (a `?{target}`) or "
                                f"`x.truncate({target})` (wraps) (spec 5.2, decisions D-072)")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                return hir.HIntLit(target, e.span, h.value)
            return hir.HCast(target, e.span, h)
        if isinstance(src, T.BoolType) and isinstance(target, T.IntType):
            if isinstance(h, hir.HBoolLit):
                return hir.HIntLit(target, e.span, 1 if h.value else 0)
            return hir.HCast(target, e.span, h)
        if isinstance(src, T.IntType) and isinstance(target, T.FloatType):
            if not int_to_float_lossless(src, target):
                self.error("T012", f"`{src} as {target}` may lose information", e.span,
                           label="not exact for every value",
                           help=f"`{target}` represents every integer of up to "
                                f"{24 if target.bits == 32 else 53} bits exactly (decisions D-056)")
                return self.err_expr(e.span)
            if isinstance(h, hir.HIntLit):
                return hir.HFloatLit(target, e.span, float(h.value))
            return hir.HCast(target, e.span, h)
        if isinstance(src, T.FloatType) and isinstance(target, T.FloatType):
            if target.bits < src.bits:
                self.error("T012", f"`{src} as {target}` may lose precision", e.span,
                           label="not a lossless widening",
                           help="only `f32 as f64` widens (decisions D-056)")
                return self.err_expr(e.span)
            if isinstance(h, hir.HFloatLit):
                return hir.HFloatLit(target, e.span, h.value)
            return hir.HCast(target, e.span, h)
        if isinstance(src, T.FloatType) and isinstance(target, T.IntType):
            self.error("T012", f"`{src} as {target}` may lose information", e.span, label="invalid cast",
                       help="float-to-integer conversions arrive as checked functions in phase 3 (decisions D-056)")
            return self.err_expr(e.span)
        if isinstance(src, T.RefType) and isinstance(target, T.RawPtrType):
            if src.pointee == target.pointee and (src.mut or not target.mut):
                return hir.HCast(target, e.span, h)
            self.error("T012", f"cannot cast `{src}` to `{target}`", e.span, label="invalid cast",
                       help="a reference converts to a raw pointer to the same type: `&T as *T`, "
                            "`&mut T as *mut T` (decisions D-060)")
            return self.err_expr(e.span)
        if isinstance(src, T.RawPtrType) and isinstance(target, T.RawPtrType):
            if self.ptr_weakens(src, target):
                return hir.HCast(target, e.span, h)
            help = "reinterpret pointers with `@bit_cast` inside `unsafe` (decisions D-060, D-061)"
            self.error("T012", f"cannot cast `{src}` to `{target}`", e.span, label="invalid cast", help=help)
            return self.err_expr(e.span)
        if isinstance(src, T.EnumType) and isinstance(target, T.IntType) and src.error_set is not None:
            self.error("T012", f"cannot cast the inferred error set `{src.name}` to `{target}`", e.span,
                       label="invalid cast",
                       help="the variants of an inferred error set have no defined tag values: `match` on them "
                            "instead (decisions D-124)")
            return self.err_expr(e.span)
        if isinstance(src, T.EnumType) and isinstance(target, T.IntType):
            # A payload-free enum converts to its tag value (decisions D-067).
            for v in src.variants:
                if v.payload is not None:
                    self.error("T012", f"cannot cast `{src}` to `{target}`: variant `{v.name}` has a payload",
                               e.span, label="invalid cast",
                               help="only enums whose variants have no payloads convert to their tag value")
                    return self.err_expr(e.span)
            n = len(src.variants)
            if n > 0 and not target.contains(n - 1):
                self.error("T012", f"`{src} as {target}` may lose information: its tags go up to {n - 1}",
                           e.span, label="not a lossless conversion")
                return self.err_expr(e.span)
            return hir.HCast(target, e.span, h)
        self.error("T012", f"cannot cast `{src}` to `{target}`", e.span, label="invalid cast",
                   help="`as` performs lossless numeric conversions and reference-to-pointer casts only "
                        "(decisions D-025, D-056, D-060)")
        return self.err_expr(e.span)

    # -- tuples, arrays, slices, bit casts (phase 2a) -------------------------

    def check_tuple(self, e: ast.Tuple, expected: T.Type | None) -> hir.HExpr:
        """``(a, b, ...)`` (decisions D-059).  With an expected tuple type of
        the same arity each element is checked against its element type (so
        literals and coercions apply per element)."""
        if self.in_comptime() and len(e.elems) > 0 and self.c.is_type_like(e, self.owner, self.scope):
            # `(A, B)` in comptime code: a tuple type (decisions D-145).
            t = self.eval_type(e)
            if is_err(t):
                return self.err_expr(e.span)
            return hir.HTypeValue(T.TYPE, e.span, t)
        exp: T.TupleType | None = None
        if isinstance(expected, T.TupleType) and len(expected.elems) == len(e.elems):
            exp = expected
        elems: list[hir.HExpr] = []
        bad = False
        i = 0
        for el in e.elems:
            if exp is not None:
                h = self.expr_to(el, exp.elems[i])
            else:
                h = self.expr_infer(el)
            if is_err(h.ty):
                bad = True
            elems.append(h)
            i += 1
        if bad:
            return self.err_expr(e.span)
        tys: list[T.Type] = []
        for h in elems:
            tys.append(h.ty)
        if exp is not None:
            return hir.HTupleLit(exp, e.span, elems)
        tt = T.TupleType(tuple(tys))
        if not self.c.check_type_size(tt, e.span):
            return self.err_expr(e.span)
        return hir.HTupleLit(tt, e.span, elems)

    def check_array_lit(self, e: ast.ArrayLit, expected: T.Type | None) -> hir.HExpr:
        """``[a, b, ...]`` (decisions D-057): the element type comes from the
        expected type, else from the first element with a concrete type."""
        n = len(e.elems)
        if isinstance(expected, T.ArrayType):
            elems: list[hir.HExpr] = []
            bad = False
            for el in e.elems:
                h = self.expr_to(el, expected.elem)
                if is_err(h.ty):
                    bad = True
                elems.append(h)
            if bad:
                return self.err_expr(e.span)
            if expected.length != n:
                self.error("T001", f"mismatched types: expected `{expected}`, found an array literal with "
                           f"{n} element{'' if n == 1 else 's'}", e.span, label=f"expected `{expected}`")
                return self.err_expr(e.span)
            return hir.HArrayLit(expected, e.span, elems)
        if n == 0:
            self.error("T018", "cannot infer the element type of the empty array `[]`", e.span,
                       label="type unknown", help="annotate it: `let xs: [0]i32 = []`")
            return self.err_expr(e.span)
        raw: list[hir.HExpr] = []
        bad = False
        for el in e.elems:
            h = self.operand_value(el, None)
            if is_err(h.ty):
                bad = True
            raw.append(h)
        if bad:
            return self.err_expr(e.span)
        elem_ty: T.Type | None = None
        for h in raw:
            constant = is_comptime_int(h.ty) or is_comptime_float(h.ty) or is_null(h.ty)
            if elem_ty is None and not is_never(h.ty) and not constant:
                elem_ty = h.ty
        if elem_ty is None:
            for h in raw:
                if elem_ty is None and not is_never(h.ty):
                    m = self.materialize(h, None)
                    if is_err(m.ty):
                        return self.err_expr(e.span)
                    elem_ty = m.ty
        if elem_ty is None:
            elem_ty = T.NEVER
        out: list[hir.HExpr] = []
        for h in raw:
            c = self.coerce(h, elem_ty)
            if is_err(c.ty) or (c.ty != elem_ty and not is_never(c.ty)):
                bad = True
            out.append(c)
        if bad:
            return self.err_expr(e.span)
        return hir.HArrayLit(T.ArrayType(elem_ty, n), e.span, out)

    def const_usize(self, e: ast.Expr, what: str) -> int:
        """A ``usize`` operand known at compile time (an array repetition
        count: one top-level evaluation, decisions D-143); -1 after an error
        (a run-time value is C008)."""
        saved = self.enter_ct_region()
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = self.operand_value(e, T.USIZE)
        self.leave_ct_region(saved)
        res = self.c.finish_comptime(h, first, errors_before, e.span, f"evaluating this {what}")
        if not res.ok:
            return -1
        if is_int_value(res.value) and (is_comptime_int(res.ty) or res.ty == T.USIZE):
            assert isinstance(res.value, int)
            if not T.USIZE.contains(res.value):
                self.error("T004", f"{what} {res.value} does not fit in `usize`", e.span,
                           label=f"out of range for `usize` ({range_text(T.USIZE)})")
                return -1
            return res.value
        self.error("T001", f"{what} must be a `usize` known at compile time, found `{res.ty}`", e.span,
                   label="expected a `usize`")
        return -1

    def check_repeat(self, e: ast.Binary, expected: T.Type | None) -> hir.HExpr:
        """``[x] ** N`` (spec 9.5): ``N`` copies of an array of copyable
        elements (decisions D-057)."""
        op_span = e.op_span if e.op_span is not None else e.span
        lhs = unparen(e.lhs)
        if isinstance(lhs, ast.ArrayLit) and isinstance(expected, T.ArrayType):
            base = self.check_array_lit(lhs, T.ArrayType(expected.elem, len(lhs.elems)))
        else:
            base = self.expr_infer(e.lhs)
        count = self.const_usize(e.rhs, "array repetition count")
        if is_err(base.ty) or count < 0:
            return self.err_expr(e.span)
        bt = base.ty
        if not isinstance(bt, T.ArrayType):
            self.error("T007", f"`**` repeats an array, found `{bt}`", op_span, label="not an array",
                       help="write `[x] ** N` (decisions D-057)")
            return self.err_expr(e.span)
        if not T.is_copyable(bt.elem):
            self.error("T001", f"array repetition copies its element, but `{bt.elem}` cannot be copied",
                       op_span, label="element is not copyable",
                       help="repeat only free, copyable values; write each linear element out (decisions D-057)")
            return self.err_expr(e.span)
        total = bt.length * count
        if not T.USIZE.contains(total):
            self.error("T004", f"array length {total} does not fit in `usize`", e.span,
                       label="array too long")
            return self.err_expr(e.span)
        rt = T.ArrayType(bt.elem, total)
        if not self.c.check_type_size(rt, e.span):
            return self.err_expr(e.span)
        return hir.HArrayRepeat(rt, e.span, base, count)

    def index_operand(self, e: ast.Expr) -> hir.HExpr:
        """An index or slice bound: a ``usize`` (a constant stays an
        ``HIntLit``)."""
        h = self.operand_value(e, T.USIZE)
        if is_err(h.ty):
            return h
        if is_comptime_int(h.ty):
            return self.coerce(h, T.USIZE)
        if is_never(h.ty):
            return hir.HCoerce(T.USIZE, h.span, h, "never")
        if h.ty != T.USIZE:
            if self.closed_mismatch(h, T.USIZE):
                return self.err_expr(h.span)  # phase 4g (D-199)
            self.error("T001", f"mismatched types: an index must be `usize`, found `{h.ty}`", h.span,
                       label="expected `usize`", help="convert it with `as usize` (decisions D-020)")
            return self.err_expr(h.span)
        return h

    def check_index(self, e: ast.Index) -> hir.HExpr:
        """``xs[i]`` on an array with a constant ``i < N`` (decisions D-057);
        anything else is P005 until range analysis (phase 3).  A macro call
        as the index is expanded first, so one that makes a range `a..b`
        slices like ``xs[a..b]`` (phase 4f, decisions D-182)."""
        if isinstance(unparen(e.index), ast.Call) and not self.in_comptime():
            idx = self.spliced_expr(e.index)
            if idx is None:
                self.expr_infer(e.base)
                return self.err_expr(e.span)
            if isinstance(idx, ast.Binary) and idx.op == "..":
                return self.check_expr(ast.SliceExpr(span=e.span, base=e.base, lo=idx.lhs, hi=idx.rhs), None)
            if idx is not unparen(e.index):
                e = ast.Index(span=e.span, base=e.base, index=idx)
        sv = self.c.static_path(e, self.owner, self.scope, False, self.precheck)
        if sv is not None:
            # `T.fields[1]`, `FS[0]`: an element of data known when this code
            # is checked (phase 4c, D-154).
            if sv.failed:
                return self.err_expr(e.span)
            return self.static_hir(sv.value, sv.ty, e.span, "`" + source_text(e.span) + "`")
        base = self.check_expr(e.base, None)
        if is_err(base.ty):
            self.expr_infer(e.index)
            return self.err_expr(e.span)
        if is_never(base.ty):
            self.expr_infer(e.index)  # checked, but never evaluated
            return base  # diverges at its base (D-063)
        cur = self.auto_deref(base)
        bt = cur.ty
        if self.constrained_misuse(bt, "indexing", e.index.span):
            self.expr_infer(e.index)
            return self.err_expr(e.span)  # phase 4g (D-196)
        if isinstance(bt, T.ArrayType) or isinstance(bt, T.SliceType):
            if not (isinstance(bt, T.ArrayType) and not hir.is_place(cur) and T.is_linear(bt)):
                idx0 = self.index_operand(e.index)
                if is_err(idx0.ty):
                    return self.err_expr(e.span)
                if always_diverges(idx0):
                    return self.diverging_after([cur], idx0, e.span)
                return self.finish_index(e, base, cur, bt, idx0)
        return self.finish_index(e, base, cur, bt, None)

    def diverging_after(self, before: list[hir.HExpr], last: hir.HExpr, span: Span) -> hir.HExpr:
        """An expression that evaluates the operands ``before`` (only their
        side effects: a place rooted at a local has none) and then ``last``,
        which always diverges: ``xs[return 1]``, ``f()[1..(return 2)]``
        (spec 3, decisions D-063).  Its type is `never`."""
        stmts: list[hir.HStmt] = []
        for h in before:
            root: hir.HExpr | None = h
            if hir.is_place(h):
                root = place_root_value(h)
            if root is not None and not is_literal(root):
                stmts.append(hir.HExprStmt(root.span, root))
        if isinstance(last, hir.HCoerce) and last.kind == "never":
            last = last.expr  # `return 9`, not the `usize` index it was coerced to
        if len(stmts) == 0 and is_never(last.ty):
            return last
        return hir.HBlock(T.NEVER, span, stmts, last, span, False)

    def finish_index(self, e: ast.Index, base: hir.HExpr, cur: hir.HExpr, bt: T.Type,
                     idx0: hir.HExpr | None) -> hir.HExpr:
        """``check_index`` for ``base`` (auto-dereferenced: ``cur``, of type
        ``bt``); ``idx0`` is the index operand if it was checked already."""
        if isinstance(bt, T.ArrayType):
            if not hir.is_place(cur) and T.is_linear(bt):
                self.error("L006", f"linear temporary of type `{bt}` is discarded after reading one element",
                           cur.span, label="this value is never consumed",
                           help="bind it with `let` first (decisions D-026)")
                self.expr_infer(e.index)
                return self.err_expr(e.span)
            idx = idx0 if idx0 is not None else self.index_operand(e.index)
            if is_err(idx.ty):
                return self.err_expr(e.span)
            if isinstance(idx, hir.HIntLit) and idx.value >= bt.length:
                # Never provable: reported here, whatever the range analysis
                # would find (like a constant zero divisor, D-114, D-119).
                self.error("P005", f"index {idx.value} is out of bounds for `{bt}`", idx.span,
                           label=f"the array has {bt.length} element{'' if bt.length == 1 else 's'}")
                return hir.HIndex(bt.elem, e.span, cur, idx, True)
            # A constant index below N is a static element; a runtime one is
            # proven by the range analysis on CIR (P005, decisions D-119).
            return hir.HIndex(bt.elem, e.span, cur, idx)
        if isinstance(bt, T.SliceType):
            idx = idx0 if idx0 is not None else self.index_operand(e.index)
            if is_err(idx.ty):
                return self.err_expr(e.span)
            return hir.HIndex(bt.elem, e.span, cur, idx)  # proven on CIR (P005, D-119)
        self.expr_infer(e.index)
        help = None
        if isinstance(bt, T.RawPtrType):
            help = "raw pointers cannot be indexed: use `*p.add(i)` inside `unsafe` (decisions D-060)"
        self.error("T007", f"type `{base.ty}` cannot be indexed", e.span, label="not an array or slice",
                   help=help)
        return self.err_expr(e.span)

    def check_slice(self, e: ast.SliceExpr) -> hir.HExpr:
        """``xs[a..b]`` gives a ``[]T`` borrowing ``xs`` (decisions D-058):
        constant bounds of an array are checked here (P005 if ``a <= b <= N``
        fails), any other bounds -- and every slicing of a slice -- carry the
        obligation ``a <= b <= xs.len`` that the range analysis discharges on
        CIR (P005, phase 3b, decisions D-119)."""
        base = self.check_expr(e.base, None)
        lo: hir.HExpr | None = None
        hi: hir.HExpr | None = None
        if e.lo is not None:
            lo = self.index_operand(e.lo)
        if e.hi is not None:
            hi = self.index_operand(e.hi)
        if is_err(base.ty) or (lo is not None and is_err(lo.ty)) or (hi is not None and is_err(hi.ty)):
            return self.err_expr(e.span)
        if is_never(base.ty):
            return base  # diverges at its base (D-063)
        cur = self.auto_deref(base)
        bt = cur.ty
        if isinstance(bt, T.ArrayType) or isinstance(bt, T.SliceType):
            # A diverging bound: evaluate what comes before it, then diverge.
            if lo is not None and always_diverges(lo):
                return self.diverging_after([cur], lo, e.span)
            if hi is not None and always_diverges(hi):
                before = [cur]
                if lo is not None:
                    before.append(lo)
                return self.diverging_after(before, hi, e.span)
        sty: T.Type = bt
        if isinstance(bt, T.ArrayType) or isinstance(bt, T.SliceType):
            sty = T.SliceType(bt.elem, False)
        if isinstance(bt, T.SliceType):
            whole = (lo is None or (isinstance(lo, hir.HIntLit) and lo.value == 0)) and hi is None
            if whole:
                return cur  # `s[..]` / `s[0..]` is `s`
            return hir.HSubslice(sty, e.span, cur, lo, hi)  # proven on CIR (P005, D-119)
        if not isinstance(bt, T.ArrayType):
            self.error("T007", f"type `{base.ty}` cannot be sliced", e.span, label="not an array or slice")
            return self.err_expr(e.span)
        if not hir.is_place(cur) and T.is_linear(bt):
            self.report_linear_temp_borrow(cur)
            return self.err_expr(e.span)
        ref = hir.HAddrOf(T.RefType(bt, False), e.span, cur, False)
        if (lo is not None and not isinstance(lo, hir.HIntLit)) or (hi is not None and not isinstance(hi, hir.HIntLit)):
            return hir.HSubslice(sty, e.span, ref, lo, hi)  # proven on CIR (P005, D-119)
        a = 0
        b = bt.length
        if lo is not None and isinstance(lo, hir.HIntLit):
            a = lo.value
        if hi is not None and isinstance(hi, hir.HIntLit):
            b = hi.value
        if a > b or b > bt.length:
            # Never provable: reported here; the empty slice at the start
            # stands in for it (no obligation on CIR, D-119).
            self.error("P005", f"slice bounds {a}..{b} are out of range for `{bt}`", e.span,
                       label=f"needs {a} <= {b} <= {bt.length}")
            return hir.HMakeSlice(sty, e.span, ref, 0, 0)
        return hir.HMakeSlice(sty, e.span, ref, a, b - a)

    def check_bit_cast(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@bit_cast(T, x)``: unsafe reinterpretation of plain data of the
        same size (spec 7.1, decisions D-061)."""
        if len(e.args) != 2 or len(e.kwargs) != 0:
            self.error("T002", "`@bit_cast` takes a type and a value: `@bit_cast(u32, x)`", e.span,
                       label="expected 2 arguments")
            for a in e.args:
                if not self.c.is_type_like(a, self.owner, self.scope):
                    self.expr_infer(a)
            return self.err_expr(e.span)
        self.require_unsafe("`@bit_cast`", e.span)
        target = self.eval_type(e.args[0])
        h = self.operand_value(e.args[1], None)
        if is_err(target) or is_err(h.ty):
            return self.err_expr(e.span)
        if is_never(h.ty):
            return hir.HCoerce(target, e.span, h, "never")
        if is_comptime_int(h.ty) or is_comptime_float(h.ty):
            size = T.size_of(target)
            ct: T.Type | None = None
            if is_comptime_int(h.ty):
                ct = unsigned_of_size(size)
            elif size == 4:
                ct = T.F32
            elif size == 8:
                ct = T.F64
            if ct is None:
                self.error("T018", f"cannot infer the type of the constant cast to `{target}`", h.span,
                           label="type unknown", help="give the constant a suffix, e.g. `0x3f800000u32`")
                return self.err_expr(e.span)
            h = self.coerce(h, ct)
            if is_err(h.ty):
                return self.err_expr(e.span)
        h = self.materialize(h, None)
        if is_err(h.ty):
            return self.err_expr(e.span)
        src = h.ty
        if not T.is_plain_data(src) or not T.is_plain_data(target):
            bad = src
            if T.is_plain_data(src):
                bad = target
            self.error("T012", f"`@bit_cast` cannot convert `{src}` to `{target}`", e.span,
                       label=f"`{bad}` is not plain data",
                       help="`@bit_cast` works on integers, floats, raw pointers and arrays of them "
                            "(decisions D-061)")
            return self.err_expr(e.span)
        a = T.size_of(src)
        b = T.size_of(target)
        if a != b:
            self.error("T012", f"`@bit_cast` from `{src}` ({a} bytes) to `{target}` ({b} bytes): the sizes differ",
                       e.span, label="sizes differ")
            return self.err_expr(e.span)
        if src == target:
            return h
        return hir.HBitCast(target, e.span, h)

    # -- builtins, `@This()`, `@compile_error` (phase 4c, D-157, D-158) -------

    def check_builtin_call(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@name(...)`` (decisions D-157): the known builtins
        (``KNOWN_BUILTINS``), T015 for those of later slices, N001 for any
        other name (its arguments are not checked: no cascade)."""
        name = e.name
        if name == "bit_cast":
            return self.check_bit_cast(e)
        if name in CT.COMPTIME_BUILTINS:
            return self.check_comptime_builtin(e)
        if name == "This":
            return self.check_this(e)
        if name == "compile_error":
            return self.check_compile_error(e)
        if name == "compile_error_at":
            return self.compile_error_at(e)  # phase 4f (D-188)
        if name == "embed_file":
            return self.check_embed_file(e)
        if name in LATER_BUILTINS:
            self.error("T015", "feature not supported yet: " + LATER_BUILTINS[name], e.span, label="not supported yet")
            return self.err_expr(e.span)
        self.error("N001", f"cannot find the builtin `@{name}`", e.span, label="unknown builtin",
                   help="the builtins are " + ", ".join("`@" + n + "`" for n in KNOWN_BUILTINS) + " (decisions D-157)")
        return self.err_expr(e.span)

    def check_this(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@This()`` used as a value: a type (comptime code only, C008
        elsewhere, like ``Self``; decisions D-145, D-158)."""
        t = self.c.this_type(e, self.owner)
        if is_err(t):
            return self.err_expr(e.span)
        return self.type_value(t, e.span, "`@This()`")

    def check_compile_error(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@compile_error(msg)`` (spec 6.1, 6.3, 9.4; decisions D-157):
        evaluated whenever sema checks it -- C011 at the call with ``msg``
        verbatim, and the rest of this body is not checked.  ``msg`` is a
        comptime-known `[]u8` (T001 for another type, C008 for a run-time
        value).  In the generic pre-check it is never reported: on a path
        the pre-check knows is taken (``comptime if T.linear``) it marks the
        function unavailable for a linear `T` (D-159).  Its type is
        ``never``."""
        if len(e.args) != 1 or len(e.kwargs) != 0:
            self.error("T002", "`@compile_error` takes one argument: the message", e.span,
                       label=builtin_args_label(e))
            return self.err_expr(e.span)
        if self.precheck:
            if self.ct_unknown == 0:
                self.unavailable_linear = True
                self.ct_stopped = True
            return hir.HComptimeBuiltin(T.NEVER, e.span, "compile_error", [], None)
        if self.late_ct and self.ct_floor is None:
            # In a comptime-only function that is no instance, sema cannot
            # know which path a call takes: the interpreter reports C011
            # when it evaluates this, with the message it computes then
            # (decisions D-179).
            msg_h = self.expr_to(e.args[0], BYTES)
            if is_err(msg_h.ty):
                return self.err_expr(e.span)
            return hir.HComptimeBuiltin(T.NEVER, e.span, "compile_error", [msg_h], None)
        data = self.comptime_bytes(e.args[0], "evaluating this message")
        if data is None:
            return self.err_expr(e.span)
        msg = data.decode("utf-8", "replace")
        self.c.compile_errors.append((e.span, msg))
        self.error("C011", msg, e.span, label="`@compile_error` evaluated here")
        self.ct_stopped = True
        return hir.HComptimeBuiltin(T.NEVER, e.span, "compile_error", [], None)

    def check_embed_file(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@embed_file("path")`` (spec 6.1, decisions D-162..D-165): the
        bytes of the file, read by the compiler when sema checks the call,
        as an ``HStrLit`` of type ``&[N]u8`` -- a constant usable at run
        time and in comptime code, like a string literal.  One string
        literal argument (plain or raw; T002 for another number of
        arguments or a keyword argument, C004 for an argument that is not
        a literal); C004 / D003 for a path that cannot be embedded."""
        if len(e.args) != 1 or len(e.kwargs) != 0:
            self.error("T002", "`@embed_file` takes one argument: the path, as a string literal", e.span,
                       label=builtin_args_label(e),
                       help="write `@embed_file(\"data/table.txt\")`, relative to this file's directory (spec 6.1)")
            return self.err_expr(e.span)
        arg = e.args[0]
        lit = unparen(arg)
        if not isinstance(lit, ast.StrLit):
            self.c.embed_report("C004", "the `@embed_file` path must be a string literal, found "
                                + embed_arg_text(lit), arg.span,
                                ["the compiler reads the file while it checks the call, before any comptime code "
                                 "runs, so the path is written in the call (spec 6.1, decisions D-163)"],
                                "write the path itself: `@embed_file(\"data/table.txt\")`")
            return self.err_expr(e.span)
        got = self.c.embed(lit)
        if got is None:
            return self.err_expr(e.span)
        data, printed, real = got
        ty = str_lit_type(len(data))
        self.c.embed_uses.append((e.span, ty, printed, real))
        return hir.HStrLit(ty, e.span, data, printed)

    def comptime_bytes(self, a: ast.Expr, label: str) -> bytes | None:
        """A string known at compile time (``@compile_error(msg)``,
        ``T.has(name)``): a literal, a string constant, ``T.name`` or a
        value comptime code computes -- one top-level evaluation (C008 for
        a run-time value, T001 for a value that is not a `[]u8`).  None
        after an error (reported)."""
        saved = self.enter_ct_region()
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = self.expr_to(a, T.SliceType(T.U8, False))
        self.leave_ct_region(saved)
        if is_err(h.ty):
            return None
        lit = literal_bytes(h)
        if lit is not None and self.diags.error_count() == errors_before:
            return lit
        if self.precheck and has_opaque(h):
            return None
        res = self.c.finish_comptime(h, first, errors_before, a.span, label)
        if not res.ok or not isinstance(res.value, CT.VSlice):
            return None
        return CT.slice_bytes(res.value)

    # -- reflection (phase 4c, spec 3.2, decisions D-154) ---------------------

    def static_hir(self, v: object, ty: T.Type, span: Span, what: str) -> hir.HExpr:
        """A value known when this code is checked (a reflection member, a
        path over a comptime-only constant) as HIR: literals; in run-time
        code a value of a comptime-only type is C008 (a type: "used as a
        run-time value")."""
        if isinstance(ty, T.TypeType):
            assert isinstance(v, CT.VType)
            return self.type_value(v.ty, span, what)
        if not self.in_comptime() and contains_comptime_only(ty) and not bare_comptime_scalar(ty):
            self.error("C008", f"{what} has the comptime-only type `{ty}`, so it cannot be used at run time", span,
                       label="a value that exists only at compile time",
                       help="use it in comptime code: `comptime for f in T.fields { ... }` binds each element as a "
                            "constant, whose `f.name` and `f.offset` may be used at run time (decisions D-154)")
            return self.err_expr(span)
        return self.c.value_hir(v, ty, span)

    def reflect_hir(self, member: str, t: T.Type, arg: bytes | None, span: Span, name_span: Span) -> hir.HExpr:
        out = self.c.reflect(member, t, arg, span, name_span, False, self.precheck)
        if out.status == "unknown":
            if (T.contains_closed_param(t) and not T.contains_open_param(t)
                    and member in ("size", "align", "linear", "view", "has", "name", "kind_of")):
                # Of a constrained parameter: a value of the member's type,
                # known per instance (decisions D-199).
                return hir.HOpaque(self.c.member_type(member), span)
            return hir.HOpaque(T.ANY_FREE, span)  # the generic pre-check (D-159)
        if out.status != "ok" or out.ty is None:
            return self.err_expr(span)
        return self.static_hir(out.value, out.ty, span, "`" + source_text(span) + "`")

    def reflect_member(self, t: T.Type, e: ast.Field) -> hir.HExpr:
        """``T.member`` of a type known now (``e.name`` in
        ``reflect.MEMBERS``, not hidden by an associated item or variant)."""
        if e.name == "has":
            self.error("N004", f"`{source_text(e.span)}` is the reflection function `has`: call it with a name",
                       e.name_span, label="not called",
                       help=f"write `{source_text(e.span)}(\"name\")` (spec 3.2, decisions D-154)")
            return self.err_expr(e.span)
        return self.reflect_hir(e.name, t, None, e.span, e.name_span)

    def reflect_value_member(self, th: hir.HExpr, e: ast.Field) -> hir.HExpr:
        """``t.member`` of a `type` value comptime code computes (``var t:
        type``, ``f.ty`` of a comptime local): ``hir.HReflect``, evaluated
        when the code runs (D-154)."""
        if isinstance(th, hir.HTypeValue):
            return self.check_assoc_value(th.value, e)
        if e.name not in RF.MEMBERS or e.name == "has":
            what = "the reflection function `has` must be called" if e.name == "has" else \
                f"no reflection member named `{e.name}`"
            self.error("N004", f"{what} on a type computed at compile time", e.name_span, label="not found",
                       help="a type known only while comptime code runs has the reflection members "
                            + ", ".join("`" + m + "`" for m in RF.MEMBERS) + " (decisions D-154)")
            return self.err_expr(e.span)
        if not self.in_comptime():
            return self.runtime_type_expr(e.base, "`" + source_text(e.base.span) + "`")
        return hir.HReflect(self.c.member_type(e.name), e.span, e.name, th, None, self.c.scope)

    def check_reflect_has(self, e: ast.Call, callee: ast.Field, t: T.Type | None,
                          operand: hir.HExpr | None) -> hir.HExpr:
        """``T.has(name)`` (spec 3.2): true exactly when ``T.name`` or
        ``x.name`` resolves where it is written (D-154).  ``name`` is a
        comptime-known `[]u8`; in comptime code it may be a value that code
        computes (``hir.HReflect``)."""
        if len(e.args) != 1:
            self.error("T002", f"`has` takes one argument (a name) but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected `T.has(name)`")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if self.in_comptime():
            arg = self.expr_to(e.args[0], T.SliceType(T.U8, False))
            if is_err(arg.ty):
                return self.err_expr(e.span)
            lit = literal_bytes(arg)
            if t is not None and lit is not None:
                return self.reflect_hir("has", t, lit, e.span, callee.name_span)
            if t is not None and self.precheck and T.contains_param(t):
                return hir.HOpaque(T.ANY_FREE, e.span)
            op = operand
            if op is None:
                assert t is not None
                op = hir.HTypeValue(T.TYPE, callee.base.span, t)
            return hir.HReflect(T.BOOL, e.span, "has", op, arg, self.c.scope)
        if t is None:
            return self.err_expr(e.span)
        name = self.comptime_bytes(e.args[0], "evaluating this name")
        if name is None:
            return self.err_expr(e.span)
        return self.reflect_hir("has", t, name, e.span, callee.name_span)

    # -- interfaces in bodies (phase 4g, spec 3.5, 6.2; decisions D-195..D-198) --

    def constrained_member(self, t: T.Type, name: str) -> T.InterfaceMember | None:
        """The member ``name`` of an interface ``t`` must satisfy here (the
        argument of a constrained parameter of this instance, or a default
        method's ``Self``; decisions D-196), else None.  Only for uses the
        definition check bound no member to (``find_binding``)."""
        for it in self.c.constraints_for(t, self.scope):
            m = it.member(name)
            if m is not None:
                return m
        return None

    def check_assoc_visibility(self, st: T.Type, asym: R.Symbol, name: str, span: Span) -> None:
        """N007 for a private member of another module, unless a constraint
        of this instance requires it: satisfaction already checked that it
        is visible where the constraint was required (decisions D-193)."""
        if self.c.visible(asym):
            return
        if self.constrained_member(st, name) is not None:
            return
        self.c.check_assoc_visible(st, asym, span)

    def report_c006(self, message: str, span: Span, it: T.InterfaceType | None, help: str | None = None,
                    label: str | None = None) -> None:
        if help is None and it is not None:
            help = (f"a type parameter constrained by `{it}` has exactly `{it}`'s members (and the reflection "
                    f"members of spec 3.2); declare what the body needs in `{it}`, or use `comptime T: type` for "
                    "duck typing (spec 3.5, 6.2)")
        self.c.report_c006(message, span, it, help, label)

    def constrained_misuse(self, t: T.Type, what: str, span: Span) -> bool:
        """C006 when ``t`` is a closed type parameter's type (a constrained
        ``W`` or an opaque ``W.Item``): ``what`` (an operator, a field, a
        literal, a pattern, a cast, a call, a dereference, an iteration) is
        not a member of its interface (decisions D-196, D-199).  True if
        reported."""
        if not T.is_closed_param(t):
            return False
        it = T.constraint_of(t)
        if it is None:
            self.report_c006(f"{what} is not a member of `{t}`", span, None, self.item_help(t),
                             f"`{t}` has no members")
            return True
        self.report_c006(f"{what} is not a member of `{it}`", span, it)
        return True

    def item_help(self, t: T.Type) -> str:
        return (f"`{t}` is an opaque type of the interface, known only per instance: it has no members, so its "
                "values can only be moved, borrowed, passed and returned (spec 3.5, decisions D-195, D-199)")

    def closed_misuse_any(self, hs: list[hir.HExpr], what: str, span: Span) -> bool:
        """``constrained_misuse`` for the first operand whose type is a closed
        type parameter."""
        for h in hs:
            if self.constrained_misuse(h.ty, what, span):
                return True
        return False

    def param_interfaces(self, t: T.Type) -> list[T.InterfaceType]:
        """The interfaces whose members the constrained parameter ``t`` has
        here: its constraint, then those a ``comptime if t.satisfies(J)``
        branch being checked adds (decisions D-199)."""
        out: list[T.InterfaceType] = []
        it = T.constraint_of(t)
        if it is not None:
            out.append(it)
        for pair in self.narrowed:
            if pair[0] is t and pair[1] not in out:
                out.append(pair[1])
        return out

    def param_member(self, t: T.Type, name: str) -> T.InterfaceMember | None:
        for it in self.param_interfaces(t):
            m = it.member(name)
            if m is not None:
                return m
        return None

    def narrowings(self, cond: ast.Expr) -> list[tuple[T.ParamType, T.InterfaceType]]:
        """``P.satisfies(J)`` (or an `and` chain of them) on a constrained
        ``P``: the then-branch of a `comptime if` on it gives ``P`` the
        members of ``J`` too (decisions D-199).  Reports nothing."""
        out: list[tuple[T.ParamType, T.InterfaceType]] = []
        u = unparen(cond)
        if isinstance(u, ast.Binary) and u.op == "and":
            out = self.narrowings(u.lhs)
            for pair in self.narrowings(u.rhs):
                out.append(pair)
            return out
        if not isinstance(u, ast.Call) or len(u.args) != 1:
            return out
        callee = unparen(u.callee)
        if not isinstance(callee, ast.Field) or callee.name != "satisfies":
            return out
        base = unparen(callee.base)
        if not isinstance(base, ast.Name):
            return out
        entry = scope_entry(self.scope, base.ident, base.hygiene)
        if not isinstance(entry, R.ConstValue) or entry.kind != "type":
            return out
        p = entry.type_value
        if not isinstance(p, T.ParamType) or T.constraint_of(p) is None:
            return out
        first = len(self.diags.items)
        j = self.c.eval_constraint_type(u.args[0], self.owner, self.scope)
        drop_errors_since(self.diags, first)
        if isinstance(j, T.InterfaceType) and not j.has_error:
            out.append((p, j))
        return out

    def narrow_proves(self, t: T.Type, want: T.InterfaceType) -> bool:
        """A ``comptime if t.satisfies(J)`` branch being checked proves that
        ``t`` satisfies ``want`` (D-199)."""
        if not isinstance(t, T.ParamType):
            return False
        for pair in self.narrowed:
            if pair[0] is t and (pair[1] is want or self.c.opaque_proves(t, pair[1], want)):
                return True
        return False

    def param_key(self, st: T.ParamType) -> str | None:
        """The key under which the definition check binds the comptime
        parameter whose opaque type is ``st``."""
        sc: R.LocalScope | None = self.scope
        while sc is not None:
            for name, entry in sc.names.items():
                if isinstance(entry, R.ConstValue) and entry.kind == "type" and entry.type_value is st:
                    return name
            sc = sc.parent
        return None

    def record_binding(self, node: ast.Node, m: T.InterfaceMember, st: T.ParamType, derefs: int) -> None:
        """Remember the member a definition check resolved the use ``node``
        to, for every instance (decisions D-199)."""
        if self.record_key is None:
            return
        key = self.param_key(st)
        if key is None:
            return
        own = T.constraint_of(st)
        narrowed = own is None or own.member(m.name) is not m
        self.c.member_bindings[(self.record_key, id(node))] = MemberBinding(node, m, key, derefs, narrowed)

    def find_binding(self, node: ast.Node) -> MemberBinding | None:
        """The member the definition check of this instance's generic (or
        default method, or type constructor) bound ``node`` to."""
        if self.lookup_key is None:
            return None
        b = self.c.member_bindings.get((self.lookup_key, id(node)))
        if b is None:
            b = self.c.member_bindings.get((0, id(node)))
        if b is None or b.node is not node:
            return None
        return b

    def bound_type(self, b: MemberBinding) -> T.Type | None:
        """The type this instance binds the parameter of ``b`` to."""
        entry = self.scope.lookup(b.param)
        if not isinstance(entry, R.ConstValue) or entry.kind != "type" or entry.type_value is None:
            return None
        t = entry.type_value
        if T.contains_param(t):
            return None  # an instance of the pre-check: no binding applies
        return t

    def bound_member(self, b: MemberBinding) -> T.InterfaceMember | None:
        """The member ``b`` names in this instance: of the parameter's
        constraint here (made per call for ``comptime S: Sink(T)``), or the
        narrowing interface's."""
        if b.narrowed:
            return b.member
        entry = self.scope.lookup(b.param)
        if not isinstance(entry, R.ConstValue) or entry.constraint is None:
            return None
        return entry.constraint.member(b.member.name)

    def own_member(self, t: T.Type, name: str) -> R.Symbol | None:
        if isinstance(t, (T.StructType, T.EnumType)):
            got = t.assoc.get(name)
            if isinstance(got, R.Symbol):
                return got
        return None

    def bound_method_call(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr,
                          b: MemberBinding) -> hir.HExpr | None:
        """``x.m(...)`` in an instance, where the definition check called the
        member ``b.member`` of a constrained parameter: the bound type's own
        method, else the member's default for it, with the receiver
        dereferenced as often as there (``Self`` may be a reference type);
        None if the binding does not apply (decisions D-199)."""
        t = self.bound_type(b)
        if t is None:
            return None
        cur = recv
        k = 0
        while k < b.derefs and isinstance(cur.ty, T.RefType):
            cur = hir.HDeref(cur.ty.pointee, cur.span, cur)
            k += 1
        if cur.ty != t:
            return None
        m = self.bound_member(b)
        if m is None:
            return None
        own = self.own_member(t, m.name)
        if isinstance(own, R.FnSymbol):
            if not self.c.ensure_declared(own, e.span):
                self.infer_unused_args(e.args)
                return self.err_expr(e.span)
            if own.self_kind is None:
                return None
            receiver = self.adjust_receiver(recv, cur, t, own.self_kind, callee.base.span, callee.name)
            return self.finish_fn_call(e, own, [receiver])
        if own is not None or not m.has_default():
            return None
        return self.default_method_call(e, callee, recv, cur, t, m)

    def bound_assoc_call(self, e: ast.Call, callee: ast.Field, t: T.Type, b: MemberBinding) -> hir.HExpr | None:
        """``T.m(x, ...)`` in an instance (decisions D-199): as
        ``bound_method_call``, with the receiver passed explicitly."""
        if self.bound_type(b) != t:
            return None
        m = self.bound_member(b)
        if m is None:
            return None
        own = self.own_member(t, m.name)
        if isinstance(own, R.FnSymbol):
            if not self.c.ensure_declared(own, e.span):
                self.infer_unused_args(e.args)
                return self.err_expr(e.span)
            return self.finish_fn_call(e, own, [])
        if own is not None or not m.has_default():
            return None
        inst = self.c.default_instance(m, t, e.span)
        if inst is None:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.c.iface_uses.append((callee.name_span, m.iface, m.name))
        return self.finish_fn_call(e, inst, [])

    def bound_assoc_value(self, e: ast.Field, t: T.Type, b: MemberBinding) -> hir.HExpr | None:
        """``T.CONST`` / ``T.Item`` in an instance (decisions D-199): the
        bound type's own constant with the member's type (an unannotated
        ``comptime_int`` coerced to it, as the definition check typed it),
        else the member's default."""
        if self.bound_type(b) != t:
            return None
        m = self.bound_member(b)
        if m is None or m.kind != "const":
            return None
        own = self.own_member(t, m.name)
        if isinstance(own, R.ConstSymbol):
            v = self.c.eval_const(own, e.name_span)
            if v.kind == "error":
                return self.err_expr(e.span)
            text = str(t) + "." + e.name
            if v.kind == "type":
                if v.type_value is None:
                    return self.err_expr(e.span)
                return self.type_value(v.type_value, e.span, "`" + text + "`")
            sig = self.c.member_sig(m, t, True)
            h = self.const_to_expr(v, e.span, text)
            if sig is None or is_err(h.ty):
                return h
            return self.coerce(h, sig.ty)
        if own is not None or not isinstance(m.default_value, R.ConstValue):
            return None
        self.c.iface_uses.append((e.name_span, m.iface, m.name))
        dv = m.default_value
        if dv.kind == "type" and dv.type_value is not None:
            return self.type_value(dv.type_value, e.span, "`" + str(t) + "." + e.name + "`")
        return self.const_to_expr(dv, e.span, str(t) + "." + e.name)

    def receiver_derefs(self, recv: hir.HExpr, st: T.Type) -> int:
        n = 0
        t = recv.ty
        while isinstance(t, T.RefType) and t != st:
            t = t.pointee
            n += 1
        return n

    def constrained_method_call(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr, cur: hir.HExpr,
                                st: T.ParamType, it: T.InterfaceType) -> hir.HExpr:
        """``x.m(...)`` on a value of a constrained type parameter in a
        definition check: ``m`` must be a method of the interface (C006
        otherwise); the call is typed by its signature with ``Self`` the
        parameter, the receiver adjusted by its receiver kind (decisions
        D-196); each instance calls what it is bound to here (D-199)."""
        m = self.param_member(st, callee.name)
        if m is None or m.kind != "fn":
            if m is not None:
                what = f"`{callee.name}` is a constant of `{it}`, not a method, so `{st}.{callee.name}(...)`"
                self.report_c006(what + " is not a method call it can make", callee.name_span, it,
                                 label=f"a constant of `{it}`")
            else:
                self.report_c006(f"`{callee.name}` is not a member of `{it}`", callee.name_span, it)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        sig = self.c.member_sig(m, st, True)
        if sig is None or sig.self_kind == "":
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.c.iface_uses.append((callee.name_span, m.iface, m.name))
        self.record_binding(e, m, st, self.receiver_derefs(recv, st))
        receiver = self.adjust_receiver(recv, cur, st, sig.self_kind, callee.base.span, callee.name)
        return self.member_stub_call(e, m, st, sig, [receiver])

    def member_stub_call(self, e: ast.Call, m: T.InterfaceMember, st: T.Type, sig: MemberSig,
                         pre: list[hir.HExpr]) -> hir.HExpr:
        stub = self.c.member_stub(m, st, sig)
        if sig.is_unsafe:
            self.require_unsafe(f"call to unsafe method `{m.iface.name}.{m.name}`", e.span)
        params: list[T.Type] = []
        names: list[str] = []
        for p in stub.params:
            params.append(p.ty)
            names.append(p.name)
        args = self.check_args(e, f"{m.iface.name}.{m.name}", params, False, pre, names)
        return hir.HCall(stub.ret, e.span, stub, args)

    def constrained_assoc_call(self, e: ast.Call, callee: ast.Field, tp: T.ParamType,
                               it: T.InterfaceType) -> hir.HExpr:
        """``T.m(x, ...)`` for a constrained ``T`` in a definition check:
        the member called with its receiver passed explicitly."""
        m = self.param_member(tp, callee.name)
        if m is None:
            self.report_c006(f"`{callee.name}` is not a member of `{it}`", callee.name_span, it)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if m.kind != "fn":
            self.error("T003", f"`{tp}.{callee.name}` is a constant, not a function", callee.span,
                       label="not a function")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        sig = self.c.member_sig(m, tp, True)
        if sig is None:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.c.iface_uses.append((callee.name_span, m.iface, m.name))
        self.record_binding(e, m, tp, 0)
        return self.member_stub_call(e, m, tp, sig, [])

    def constrained_assoc_value(self, e: ast.Field, tp: T.ParamType, it: T.InterfaceType) -> hir.HExpr:
        """``T.CONST`` for a constrained ``T`` in a definition check: a value
        of the constant's type that is known only per instance (decisions
        D-196); ``T.Item`` for ``const Item: type`` an opaque type."""
        m = self.param_member(tp, e.name)
        if m is None:
            self.report_c006(f"`{e.name}` is not a member of `{it}`", e.name_span, it)
            return self.err_expr(e.span)
        if m.kind != "const":
            self.report_c006(f"the method `{m.iface}.{e.name}` cannot be used as a value", e.name_span, it,
                             f"call it: `x.{e.name}(...)` or `{tp}.{e.name}(x, ...)` (spec 3.5)",
                             "a method, used as a value")
            return self.err_expr(e.span)
        sig = self.c.member_sig(m, tp, True)
        if sig is None:
            return self.err_expr(e.span)
        self.c.iface_uses.append((e.name_span, m.iface, m.name))
        self.record_binding(e, m, tp, 0)
        if isinstance(sig.ty, T.TypeType):
            return self.type_value(self.c.item_param(tp, e.name), e.span, "`" + source_text(e.span) + "`")
        return hir.HOpaque(sig.ty, e.span)

    def default_method_call(self, e: ast.Call, callee: ast.Field, recv: hir.HExpr, cur: hir.HExpr, st: T.Type,
                            m: T.InterfaceMember) -> hir.HExpr:
        """``x.m(...)`` where ``x``'s type is a constrained parameter's
        argument without an own ``m``: the default instantiated for it
        (spec 3.5, decisions D-197)."""
        inst = self.c.default_instance(m, st, e.span)
        if inst is None or inst.hfn is None or inst.self_kind is None or inst.self_kind == "":
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        self.c.iface_uses.append((callee.name_span, m.iface, m.name))
        receiver = self.adjust_receiver(recv, cur, st, inst.self_kind, callee.base.span, callee.name)
        return self.finish_fn_call(e, inst, [receiver])

    def default_method_help(self, st: T.Type, name: str, base: Span, recv_ty: T.Type | None = None) -> str | None:
        """N004's help for ``f.write_all(..)`` on a concrete type without
        an own ``write_all`` when it satisfies a visible interface with that
        default (spec 3.5 "a plain call on a concrete type only sees that
        type's own methods"; decisions D-197)."""
        for it in self.c.interfaces:
            if it.has_error or not it.built or not self.c.interface_visible(it):
                continue
            m = it.member(name)
            if m is None or m.kind != "fn" or not m.has_default():
                continue
            if len(self.c.satisfies(st, it)) != 0:
                continue
            sig = self.c.member_sig(m, st, True)
            text = source_text(base)
            if "\n" in text or len(text) > 30:
                text = "x"
            recv = text
            # The receiver as the signature takes it: borrowed unless it is
            # already a reference of that kind (`t: &mut File`; D-199).
            if sig is not None and sig.self_kind == "mut":
                if not (isinstance(recv_ty, T.RefType) and recv_ty.mut):
                    recv = "&mut " + text
            elif sig is not None and sig.self_kind == "ref":
                if not isinstance(recv_ty, T.RefType):
                    recv = "&" + text
            rest = ", ..."
            if sig is not None and len(sig.params) == 0:
                rest = ""
            return (f"`{name}` is a default method of `{it}`; call `{it}.{name}({recv}{rest})` (a plain call on a "
                    f"concrete type sees only its own methods; spec 3.5, decisions D-197)")
        return None

    def check_iface_call(self, e: ast.Call, callee: ast.Field, it: T.InterfaceType) -> hir.HExpr:
        """``I.m(x, args)`` (spec 3.5): the member ``m`` of ``I`` called
        explicitly.  ``x`` is passed as the signature's receiver type, with
        no auto-borrow (``Writer.write_all(&mut f, "hi")``); its type must
        satisfy ``I`` (C005 at ``x``); ``x``'s own ``m`` wins over the default
        (decisions D-197).  N004 for a name ``I`` has no method of."""
        m = it.member(callee.name)
        if m is None or m.kind != "fn":
            help = None
            if m is not None:
                help = f"`{callee.name}` is an associated constant of `{it}`; read it through a type: `T.{callee.name}`"
            self.error("N004", f"no method named `{callee.name}` in the interface `{it}`", callee.name_span,
                       label="not a method of the interface", help=help)
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if len(e.args) == 0:
            self.error("T002", f"`{it}.{callee.name}` takes the receiver first, but no argument was given", e.span,
                       label=f"expected `{it}.{callee.name}(x, ...)`")
            return self.err_expr(e.span)
        dsig = self.c.member_sig(m, it.self_param, True)
        if dsig is None or dsig.self_kind == "":
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        a0 = e.args[0]
        h0 = self.check_expr(a0, None)
        if is_err(h0.ty):
            self.infer_unused_args(e.args[1:])
            return self.err_expr(e.span)
        rt = h0.ty
        t: T.Type | None = None
        want = "Self"
        if dsig.self_kind == "mut":
            want = "&mut Self"
            if isinstance(rt, T.RefType) and rt.mut:
                t = rt.pointee
        elif dsig.self_kind == "ref":
            want = "&Self"
            if isinstance(rt, T.RefType):
                t = rt.pointee
        else:
            t = rt
            if isinstance(rt, T.RangeType):
                t = rt.base
        if t is None:
            self.error("T001", f"`{it}.{callee.name}` takes its receiver as `{want}`, found `{rt}`", a0.span,
                       label=f"expected `{want}`",
                       help=f"pass the receiver explicitly, e.g. `{it}.{callee.name}(&mut x, ...)`: an explicit "
                            "interface call never borrows it for you (decisions D-197)")
            self.infer_unused_args(e.args[1:])
            return self.err_expr(e.span)
        if not self.c.require_satisfies(t, it, a0.span, "the receiver's type"):
            self.infer_unused_args(e.args[1:])
            return self.err_expr(e.span)
        self.c.iface_uses.append((callee.name_span, it, m.name))
        rest = ast.Call(span=e.span, callee=e.callee, args=e.args[1:])
        cons = T.constraint_of(t)
        if cons is None and (is_opaque(t) or T.contains_param(t)):
            # An unconstrained type parameter of the pre-check: each
            # instance makes this call (decisions D-148).
            moves: list[hir.HExpr] = [self.use_value(h0)]
            for a in e.args[1:]:
                moves.append(self.opaque_operand(a))
            return self.opaque_op(e.span, [], moves, None)
        if cons is not None:
            sig = self.c.member_sig(m, t, True)
            if sig is None:
                self.infer_unused_args(e.args[1:])
                return self.err_expr(e.span)
            stub = self.c.member_stub(m, t, sig)
            recv = self.receiver_arg(h0, stub.params[0].ty)
            self.count_receiver = True
            args = self.check_args(rest, f"{it}.{m.name}", [p.ty for p in stub.params], False, [recv],
                                   [p.name for p in stub.params])
            self.count_receiver = False
            return hir.HCall(stub.ret, e.span, stub, args)
        target: R.FnSymbol | None = None
        if isinstance(t, (T.StructType, T.EnumType)):
            own = t.assoc.get(m.name)
            if isinstance(own, R.FnSymbol):
                target = own
        if target is None:
            target = self.c.default_instance(m, t, e.span)
        if target is None or not self.c.ensure_declared(target, e.span) or target.hfn is None:
            self.infer_unused_args(e.args[1:])
            return self.err_expr(e.span)
        recv = self.receiver_arg(h0, target.hfn.params[0].ty)
        self.count_receiver = True  # `I.m(x, a)` counts `x` (D-199)
        out = self.finish_fn_call(rest, target, [recv])
        self.count_receiver = False
        return out

    def receiver_arg(self, h: hir.HExpr, ty: T.Type) -> hir.HExpr:
        """An already checked argument passed for a parameter of type
        ``ty``, as ``arg_to`` passes one (a `&mut` place is reborrowed)."""
        src = h.ty
        if (hir.is_place(h) and isinstance(src, T.RefType) and src.mut and isinstance(ty, T.RefType)
                and ty.mut):
            reason = self.unique_reason(h)
            if reason is not None:
                self.error("T006", f"cannot reborrow `{path_str(h)}` for this `&mut` argument", h.span,
                           label=reason, help=self.mutability_help(hir.HDeref(src.pointee, h.span, h)))
            return self.coerce(h, ty)
        if not self.shared_reborrow(h, ty):
            h = self.use_value(h)
        return self.coerce(h, ty)

    # -- `dyn I` views (phase 4h, spec 3.5 "`dyn I`", decisions D-200..D-203) --

    def dyn_iface(self, iface_e: ast.Expr, linear: bool, span: Span) -> T.InterfaceType | None:
        saved = self.lend_type_topics()
        it = self.c.dyn_iface(iface_e, linear, span, self.owner, self.scope)
        self.c.type_topics = saved[0]
        self.c.type_closure_topic = saved[1]
        return it

    def check_dyn_convert(self, e: ast.DynConvert) -> hir.HExpr:
        """``dyn I(e)`` (spec 3.5): a view of the reference ``e`` (``&x``,
        ``&mut x``, a reference parameter -- reborrowed, D-006) whose
        pointee satisfies ``I`` (C005 at the conversion), or the upcast of
        the view ``e`` to ``I`` or an interface it embeds.  Never at compile
        time (C008, decisions D-201)."""
        it = self.dyn_iface(e.iface, e.linear, e.span)
        if it is None:
            self.infer_unused_args([e.arg])
            return self.err_expr(e.span)
        if self.in_comptime():
            self.infer_unused_args([e.arg])
            self.error("C008", f"a `dyn {it}` view cannot be made at compile time", e.span,
                       label="not evaluable at compile time",
                       help="views and calls through them are run-time only in v1; call the concrete value's methods "
                            "in compile-time code (decisions D-201)")
            return self.err_expr(e.span)
        h = self.check_expr(e.arg, None)
        if is_err(h.ty):
            return self.err_expr(e.span)
        if is_never(h.ty):
            # The argument diverges (D-063): the conversion is still a view,
            # as a call with a diverging argument has its result type; a
            # mutable one, which may call every method (D-205).
            return hir.HCoerce(T.DynType(it, True), e.span, h, "never")
        src = h.ty
        if isinstance(src, T.DynType):
            return self.check_upcast(e, it, h, src)
        if isinstance(src, T.RefType) and not isinstance(src.pointee, T.DynType):
            return self.make_view(e, it, h, src)
        if (isinstance(src, T.RefType) and isinstance(src.pointee, T.DynType) and it.built and not it.has_error
                and len(self.c.satisfies(src.pointee, it)) == 0):
            # A view type has no members, so it satisfies only an interface
            # whose members all have defaults; a reference to one is then an
            # ordinary conversion, a view of the view -- also in a generic
            # instance with `T` a view type, whose definition check passed
            # (spec 3.5, 6.2; decisions D-205).
            return self.make_view(e, it, h, src)
        self.report_dyn_arg(e, it, h)
        return self.err_expr(e.span)

    def make_view(self, e: ast.DynConvert, it: T.InterfaceType, h: hir.HExpr, src: T.RefType) -> hir.HExpr:
        pointee = src.pointee
        if not (is_opaque(pointee) and T.constraint_of(pointee) is None and not T.is_closed_param(pointee)):
            # Only an unconstrained type parameter itself is checked at each
            # instance; a constrained one by the opaque rule, and a type
            # built from parameters (`Wrap(T)`, `(T, u8)`) by its members,
            # at the definition, as a method call on it is (6.2; a
            # pre-check keeps only its L codes, D-148; D-205).
            if not self.c.require_satisfies(pointee, it, e.span, f"the type behind the reference (`{pointee}`)"):
                return self.err_expr(e.span)
        table: hir.HVTable | None = None
        if not T.contains_param(pointee) and not is_opaque(pointee):
            table = self.c.vtable_for(pointee, it, e.span)
        ref = h
        if hir.is_place(h) and src.mut:
            reason = self.unique_reason(h)
            if reason is not None:
                self.error("T006", f"cannot reborrow `{path_str(h)}` for this view", h.span, label=reason,
                           help=self.mutability_help(hir.HDeref(src.pointee, h.span, h)))
            # Left as the place: lowering reborrows it, so it stays usable (D-006).
        else:
            ref = self.use_value(h)
        dt = T.DynType(it, src.mut)
        self.c.view_uses.append((e.span, dt, pointee, view_borrow_text(e.arg, src.mut)))
        return hir.HMakeView(dt, e.span, ref, table)

    def view_operand(self, h: hir.HExpr, mut: bool, what: str, written: Span | None = None) -> hir.HExpr:
        """A view place or value used as a receiver or upcast: a mutable
        view place is reborrowed by lowering (mutably for ``mut``, which
        needs it reached uniquely: T006 through a shared reference, D-014,
        D-096), a shared one copied, a value used as it is."""
        dt = h.ty
        if hir.is_place(h) and isinstance(dt, T.DynType) and dt.mut:
            if mut:
                d = self.shared_deref_of(h)
                if d is not None or slice_elem_on_path(h):
                    behind = "a `&` reference"
                    if d is not None and isinstance(d.base.ty, T.RawPtrType):
                        behind = "a `*` (const) pointer"
                    if d is None:
                        behind = "a slice, a shared borrow"
                    shown = "the view `" + path_str(h) + "`"
                    at = h.span
                    if written is not None:
                        at = written
                        if "<" in shown:
                            text = source_text(written)
                            shown = "the view"
                            if "\n" not in text and len(text) <= 30:
                                shown = "the view `" + text + "` points to"
                    self.error("T006", f"cannot borrow {shown} as mutable for {what}", at,
                               label=f"a mutable view behind {behind}",
                               help="a view's `&mut Self` methods need unique access to it: reach it through a "
                                    "`&mut` or own it (decisions D-014, D-201)")
            return h
        return self.use_value(h)

    def check_upcast(self, e: ast.DynConvert, it: T.InterfaceType, h: hir.HExpr, src: T.DynType) -> hir.HExpr:
        """``dyn J(v)`` for a view ``v`` (spec 3.5 "Upcasts"): ``J`` is
        ``v``'s interface or one it embeds at any depth (C005 otherwise);
        the receiver kind stays ``v``'s."""
        path = self.c.embed_path(src.iface, it)
        if path is None:
            self.error("C005", f"`{src}` cannot be converted to `dyn {it}`: `{src.iface}` does not embed `{it}`",
                       e.span, label=f"`{src.iface}` does not embed `{it}`",
                       notes=[f"`{src.iface}` does not embed `{it}`"],
                       help="an upcast goes to the view's own interface or to one it embeds (spec 3.5 \"Upcasts\"); "
                            f"make a new view of the value the view was made from instead: `dyn {it}(&value)` "
                            "(decisions D-201, D-205)")
            return self.err_expr(e.span)
        cur = src.iface
        for k in path:
            self.c.view_layout(cur)  # each table on the way is laid out (D-202)
            cur = cur.embeds[k]
        self.c.view_layout(cur)
        view = self.view_operand(h, src.mut, "this upcast")
        dt = T.DynType(it, src.mut)
        shown = source_text(e.arg.span)
        if "\n" in shown or len(shown) > 30:
            shown = "the view"
        else:
            shown = "`" + shown + "`"
        self.c.view_uses.append((e.span, dt, None, f"upcast of {shown} (`{src}`): the same reference, through the "
                                                    f"table of `{it}`"))
        return hir.HUpcast(dt, e.span, view, path)

    def report_dyn_arg(self, e: ast.DynConvert, it: T.InterfaceType, h: hir.HExpr) -> None:
        """T001 for a `dyn` conversion of something that is no reference
        or view (decisions D-201)."""
        src = h.ty
        text = source_text(e.arg.span)
        shown = "\n" not in text and len(text) <= 30
        if not shown:
            text = "x"
        iface_text = source_text(e.iface.span)
        if "\n" in iface_text or len(iface_text) > 30:
            iface_text = str(it)
        if isinstance(src, T.RefType) and isinstance(src.pointee, T.DynType):
            view = src.pointee
            inner = ""
            if text.startswith("&mut "):
                inner = text[5:]
            elif text.startswith("&"):
                inner = text[1:]
            elif shown:
                inner = "*" + text  # a reference to a view (a parameter, a generic's `&T`)
            if self.c.embed_path(view.iface, it) is None:
                # No upcast leads there: suggest the value, not the view
                # (decisions D-205).
                help = (f"`{view.iface}` does not embed `{it}`, so the view cannot be upcast to it; make a view of the "
                        f"value the view was made from: `dyn {iface_text}(&value)` (decisions D-201, D-205)")
            elif inner == "":
                help = (f"pass the view itself, an upcast: `dyn {iface_text}(v)`, or `v` where a view is expected "
                        "(decisions D-201)")
            else:
                help = (f"pass the view itself: `dyn {iface_text}({inner})` (an upcast) or `{inner}` where a view is "
                        "expected (decisions D-201)")
            self.error("T001", f"`dyn {iface_text}(..)` takes a reference to a value, found a reference to the view "
                       f"type `{view}`", e.arg.span, label="a reference to a view", help=help)
            return
        help = (f"borrow the value: `dyn {iface_text}(&{text})` or `dyn {iface_text}(&mut {text})` -- a view borrows "
                "what it is made from (spec 3.5, decisions D-201)")
        if isinstance(src, T.RawPtrType):
            help = ("a view erases a reference, not a raw pointer: get a reference first (inside `unsafe`, `&*p`), "
                    "then `dyn I(r)` (decisions D-201)")
        elif T.is_option(src):
            help = ("an optional reference may be `None`: match it first and convert the reference in the `Some` arm "
                    "(decisions D-201)")
        self.error("T001", f"`dyn {iface_text}(..)` takes a reference (`&T` or `&mut T`), found `{src}`", e.arg.span,
                   label="expected `&T` or `&mut T`", help=help)

    def report_c007(self, name: str, at: Span, dt: T.DynType, vm: ViewMember, kind: str) -> None:
        """C007 (spec 3.5 "Errors"): ``vm`` cannot be used through the view
        ``dt``, at the member's name, with a label at the member's receiver
        declaration (decisions D-201)."""
        m = vm.member
        it = dt.iface
        d = m.decl
        sec: list[Label] = []
        if isinstance(d, ast.FnDecl) and len(d.params) > 0 and d.params[0].name == "self":
            sec.append(Label(d.params[0].span, "the receiver is declared here"))
        elif isinstance(d, ast.FnDecl) or isinstance(d, ast.ConstDecl):
            sec.append(Label(d.name_span, "declared here"))
        if kind == "mut":
            self.error("C007", f"`{name}` takes `self: &mut Self`, so it cannot be called through `{dt}`, a view "
                       "made from `&x`", at, label="needs a view made from `&mut x`", secondary=sec,
                       help=f"make the view from `&mut x`: `dyn {it}(&mut x)` (a `dyn {it}`), or call it on the concrete "
                            "value (spec 3.5 \"What it can call\")")
            return
        if vm.reason == "consuming":
            self.error("C007", f"`{name}` takes `self: Self`, so it cannot be called through `{dt}`", at,
                       label="a consuming method", secondary=sec,
                       help="a view only borrows the value: call it on the concrete value (spec 3.5 \"What it can "
                            "call\"; Phase 5's `linear dyn I` owns it)")
            return
        if m.kind == "const":
            what = "a comptime-only type" if vm.reason == "comptime" else "a type that depends on `Self`"
            if vm.sig is not None:
                what = f"the comptime-only type `{vm.sig.ty}`" if vm.reason == "comptime" else what
            self.error("C007", f"the constant `{it}.{name}` has {what}, so it cannot be read through `{dt}`", at,
                       label="not in the function table", secondary=sec,
                       help=f"read it on the concrete type, `T.{name}`, where the type is known (decisions D-201)")
            return
        self.error("C007", f"`{name}` mentions `Self` outside its receiver, so it cannot be called through `{dt}`", at,
                   label="the type behind a view is unknown", secondary=sec,
                   help="call it on the concrete value, or through a constrained type parameter "
                        f"`comptime T: {it}` (decisions D-201)")

    def check_view_call(self, e: ast.Call, callee: ast.Field, cur: hir.HExpr, dt: T.DynType) -> hir.HExpr:
        """``v.m(args)`` through a view (spec 3.5 "What it can call"): ``m``
        is a member of the view's interface (its own, embedded ones and
        defaults) that has a method slot; ``&mut Self`` methods need a view
        made from ``&mut x`` (C007), which is reborrowed for the call."""
        it = dt.iface
        info = self.c.view_layout(it)
        vm = info.by_name.get(callee.name)
        if vm is None:
            self.error("N004", f"no method named `{callee.name}` in the interface `{it}`", callee.name_span,
                       label="not a member of the view's interface",
                       help=f"a `{dt}` has the methods and constants of `{it}` only (spec 3.5)")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        m = vm.member
        if m.kind != "fn":
            self.error("T003", f"`{it}.{callee.name}` is a constant, not a method", callee.name_span,
                       label="not a method", help=f"read it without parentheses: `v.{callee.name}`")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if vm.reason == "error" or vm.sig is None:
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)  # reported at the interface
        if vm.reason != "":
            self.report_c007(callee.name, callee.name_span, dt, vm, "")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        sig = vm.sig
        mut = sig.self_kind == "mut"
        if mut and not dt.mut:
            self.report_c007(callee.name, callee.name_span, dt, vm, "mut")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        if self.in_comptime():
            self.infer_unused_args(e.args)
            self.error("C008", f"a call through `{dt}` cannot be evaluated at compile time", e.span,
                       label="not evaluable at compile time",
                       help="views and calls through them are run-time only in v1; call the concrete value's methods "
                            "in compile-time code (decisions D-201)")
            return self.err_expr(e.span)
        receiver = self.view_operand(cur, mut, f"method `{callee.name}`", callee.base.span)
        if sig.is_unsafe:
            self.require_unsafe(f"call to unsafe method `{it}.{m.name}`", e.span)
        params: list[T.Type] = [dt]
        names: list[str] = ["self"]
        for pt in sig.params:
            params.append(pt)
        for pn in sig.names:
            names.append(pn)
        args = self.check_args(e, f"{it}.{m.name}", params, False, [receiver], names)
        self.c.iface_uses.append((callee.name_span, m.iface, m.name))
        self.c.view_uses.append((callee.name_span, dt, None, m.text))
        rest = args[1:]
        return hir.HCallView(sig.ret, e.span, receiver, vm.slot, rest, it, m.name, mut, list(sig.params),
                             sig.is_unsafe)

    def check_view_const(self, e: ast.Field, cur: hir.HExpr, dt: T.DynType) -> hir.HExpr:
        """``v.NAME``: an associated constant read through the view's table
        (spec 3.5: "Associated constants are stored in the table")."""
        it = dt.iface
        info = self.c.view_layout(it)
        vm = info.by_name.get(e.name)
        if vm is None:
            self.error("N003", f"no constant `{e.name}` in the interface `{it}`", e.name_span, label="unknown member",
                       help=line_start_help(e, f"a `{dt}` has the methods and constants of `{it}` only (spec 3.5)"))
            return self.err_expr(e.span)
        m = vm.member
        if m.kind != "const":
            self.error("T003", f"the method `{it}.{e.name}` cannot be used as a value", e.name_span,
                       label="a method, used as a value", help=f"call it: `v.{e.name}(...)`")
            return self.err_expr(e.span)
        if vm.reason == "error" or vm.sig is None:
            return self.err_expr(e.span)
        if vm.reason != "":
            self.report_c007(e.name, e.name_span, dt, vm, "")
            return self.err_expr(e.span)
        if self.in_comptime():
            self.error("C008", f"a constant read through `{dt}` cannot be evaluated at compile time", e.span,
                       label="not evaluable at compile time",
                       help=f"read it on the concrete type, `T.{e.name}` (decisions D-201)")
            return self.err_expr(e.span)
        self.c.iface_uses.append((e.name_span, m.iface, m.name))
        self.c.view_uses.append((e.name_span, dt, None, m.text))
        ty = vm.sig.ty
        if vm.static:
            ptr = hir.HViewConst(T.RefType(ty, False), e.span, cur, vm.slot, e.name)
            return hir.HDeref(ty, e.span, ptr)
        return hir.HViewConst(ty, e.span, cur, vm.slot, e.name)

    def check_reflect_satisfies(self, e: ast.Call, callee: ast.Field, t: T.Type | None,
                                operand: hir.HExpr | None) -> hir.HExpr:
        """``T.satisfies(I) bool`` (spec 3.2, 3.5; decisions D-198):
        comptime-known for every type, from the memoized ``satisfies``; ``I``
        must be an interface (N005).  On a constrained type parameter in a
        definition check it is true when the opaque rule proves it, else
        known per instance (an opaque value); in comptime code over a type
        that code computes it is evaluated when the code runs."""
        if len(e.args) != 1:
            self.error("T002", f"`satisfies` takes one argument (an interface) but {len(e.args)} "
                       f"{'was' if len(e.args) == 1 else 'were'} given", e.span, label="expected `T.satisfies(I)`")
            self.infer_unused_args(e.args)
            return self.err_expr(e.span)
        a = e.args[0]
        it_t = self.c.eval_constraint_type(a, self.owner, self.scope)
        if is_err(it_t):
            return self.err_expr(e.span)
        if not isinstance(it_t, T.InterfaceType):
            self.c.report_not_interface(it_t, a.span, "satisfies")
            return self.err_expr(e.span)
        if t is None:
            if operand is None:
                return self.err_expr(e.span)
            arg = hir.HTypeValue(T.TYPE, a.span, it_t)
            return hir.HReflect(T.BOOL, e.span, "satisfies", operand, arg, self.c.scope)
        if is_err(t):
            return self.err_expr(e.span)
        cons = T.constraint_of(t)
        if cons is None and is_opaque(t):
            return hir.HOpaque(T.BOOL, e.span)  # the pre-check: each instance knows (D-148)
        if T.contains_param(t) and cons is None:
            return hir.HOpaque(T.BOOL, e.span)
        mism = self.c.satisfies(t, it_t)
        if cons is not None and len(mism) == 0 and self.c.opaque_proves(t, cons, it_t):
            return hir.HBoolLit(T.BOOL, e.span, True)
        if cons is not None:
            return hir.HOpaque(T.BOOL, e.span)  # decided per instance (D-198)
        answer = len(mism) == 0
        self.c.reflect_uses.append((callee.name_span, t, "satisfies", "true" if answer else "false"))
        return hir.HBoolLit(T.BOOL, e.span, answer)

    def check_is_numeric(self, e: ast.Call, callee: ast.Field, cur: hir.HExpr, st: T.Type) -> hir.HExpr:
        """``kind.is_numeric()`` on a ``TypeKind`` (spec 9.4; decisions
        D-154): true for ``Int``, ``Float``, ``ComptimeInt``,
        ``ComptimeFloat`` and ``Range``; folded for a known kind, else a
        by-reference ``match``, so it also works on a run-time value."""
        if len(e.args) != 0:
            self.error("T002", "`is_numeric` takes no arguments", e.span, label="expected no arguments")
            self.infer_args(e.args)
            return self.err_expr(e.span)
        if isinstance(cur, hir.HMakeEnum) and cur.payload is None:
            return hir.HBoolLit(T.BOOL, e.span, RF.is_numeric_kind(cur.variant))
        place = cur
        if not hir.is_place(cur):
            place = hir.HDeref(st, cur.span, hir.HAddrOf(T.RefType(st, False), cur.span, cur, False))
        pats: list[hir.HPattern] = []
        k = 0
        while k < len(RF.TYPE_KIND_NAMES):
            if RF.is_numeric_kind(k):
                pats.append(hir.HPatVariant(callee.name_span, st, k, None))
            k += 1
        arms = [
            hir.HMatchArm(pats, hir.HBoolLit(T.BOOL, e.span, True), e.span),
            hir.HMatchArm([hir.HPatWild(callee.name_span, st)], hir.HBoolLit(T.BOOL, e.span, False), e.span),
        ]
        return hir.HMatch(T.BOOL, e.span, place, arms, callee.name_span, "ref")

    # -- `comptime if` (phase 4c, spec 6.1, decisions D-155) -------------------

    def check_comptime_if(self, e: ast.If, expected: T.Type | None, alt_opt: T.Type | None) -> hir.HExpr:
        """``comptime if c { .. } else { .. }``: ``c`` is one top-level
        evaluation of a `bool` known at compile time; only the branch taken
        is checked, and it is the result (its own ``HBlock``, no ``HIf``),
        so its value and type are the branch's; an untaken branch is not
        even name-resolved.  A false condition without `else` is an empty
        `void` block.  In the generic pre-check a condition it cannot know
        checks both branches, for linearity (D-159)."""
        cond = self.comptime_cond(e.cond)
        if cond == "error":
            return self.err_expr(e.span)
        if cond == "unknown":
            # A condition the pre-check (or a constrained generic's
            # definition check: `W.BUFFERED`, `T.satisfies(J)`) cannot know
            # checks both branches; in the branch where `P.satisfies(J)`
            # holds, `P` has `J`'s members too (phase 4g, decisions D-199).
            return self.check_unknown_if(e, expected, alt_opt, self.narrowings(e.cond))
        branch: ast.Expr | None = e.then
        if cond == "false":
            branch = e.else_
        if branch is None:
            return hir.HBlock(T.VOID, e.span, [], None, e.then.end_span, False)
        if isinstance(branch, ast.If):
            return self.check_if(branch, expected, alt_opt)  # `else if` of a comptime chain (D-040)
        assert isinstance(branch, ast.Block)
        return self.check_block(branch, expected, alt_opt)

    def comptime_cond(self, cond: ast.Expr) -> str:
        """The value of a `comptime if` condition: "true", "false",
        "unknown" (the pre-check cannot know it) or "error"."""
        saved = self.enter_ct_region()
        self.select_region(saved, "`comptime if` condition")
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = self.expr_to(cond, T.BOOL)
        self.leave_ct_region(saved)
        if self.precheck and self.diags.error_count() == errors_before and has_opaque(h):
            return "unknown"
        res = self.c.finish_comptime(h, first, errors_before, cond.span, "evaluating this `comptime if` condition")
        if not res.ok:
            return "error"
        if res.value is True:
            return "true"
        return "false"

    def check_unknown_if(self, e: ast.If, expected: T.Type | None, alt_opt: T.Type | None,
                         narrow: list[tuple[T.ParamType, T.InterfaceType]] | None = None) -> hir.HExpr:
        """The generic pre-check of a `comptime if` whose condition depends
        on what it cannot know (``T.size``, ``T.kind_of``): both branches
        are checked, an ``HIf`` on an opaque condition, so the linearity
        checker sees both paths (D-159).  ``narrow``: the constrained
        parameters the condition proves satisfy more interfaces in the
        then-branch (``W.satisfies(J)``; decisions D-199)."""
        self.ct_unknown += 1
        els: hir.HExpr | None = None
        n_before = len(self.narrowed)
        if narrow is not None:
            for pair in narrow:
                self.narrowed.append(pair)
        if e.else_ is None:
            then = self.check_block(e.then, T.VOID)
        else:
            then = self.check_block(e.then, expected, alt_opt)
        del self.narrowed[n_before:]
        if e.else_ is not None:
            els = self.check_else(e.else_, expected, alt_opt)
        self.ct_unknown -= 1
        ty: T.Type = T.VOID
        if els is not None:
            if is_never(then.ty) and is_never(els.ty):
                ty = T.NEVER
            elif alt_opt is not None and (then.ty == alt_opt or els.ty == alt_opt):
                then = self.alt_some_block(then, alt_opt)  # a `?T` tail of a `??` alternative (D-111)
                els = self.alt_some(els, alt_opt)
                ty = alt_opt
            elif expected is not None:
                ty = expected
            elif is_never(then.ty):
                ty = els.ty
            elif is_never(els.ty) or then.ty == els.ty:
                ty = then.ty
            else:
                ty = T.ANY_FREE
        if isinstance(els, hir.HExpr) and not isinstance(els, hir.HBlock) and not isinstance(els, hir.HIf):
            els = hir.HBlock(els.ty, els.span, [], els, els.span, False)
        assert els is None or isinstance(els, hir.HBlock) or isinstance(els, hir.HIf)
        return hir.HIf(ty, e.span, hir.HOpaque(T.BOOL, e.cond.span), then, els, kw_span(e.span, 8))

    # -- `comptime for` / `inline for` (phase 4c, spec 6.1, decisions D-156) --

    def comptime_for_kw(self, e: ast.For) -> Span:
        """The ``comptime for`` / ``inline for`` keywords."""
        text = source_text(e.span)
        i = text.find("for")
        if i < 0 or e.span.expansion is not None:
            return kw_span(e.span, 3)
        return Span(e.span.file, e.span.start, e.span.start + i + 3)

    def check_comptime_for(self, e: ast.For) -> hir.HExpr:
        """Unroll ``comptime for p in xs { body }`` (one construct with
        ``inline for``): the iterable is one top-level evaluation -- an
        array or slice (``T.fields``, a `const` array, an array literal),
        a range with comptime-known bounds, or ``.enumerate()`` of one --
        and the body is checked once per element, in a fresh scope with
        ``p`` bound to that element as constants, into an ``HUnrolled``.
        An error in the body is reported once per (code, span), with a note
        naming the first iteration it was found in.  More than
        ``reflect.MAX_UNROLLED`` iterations in one function instance is
        D003.  In the pre-check, an iterable it cannot know is skipped
        (D-159)."""
        kw = self.comptime_for_kw(e)
        node = hir.HUnrolled(T.VOID, e.span, [], kw, [])
        status, elems, ety, is_enum = self.comptime_iterable(e)
        if status == "skip":
            if self.defn_check:
                self.defn_partial = True  # unrolled per instance (phase 4g, D-196)
            return hir.HBlock(T.VOID, e.span, [], None, e.body.end_span, False)
        if status != "ok":
            return self.err_expr(e.span)
        if not self.ct_pattern_ok(e.pattern, ety, is_enum):
            return self.err_expr(e.span)
        if is_enum:
            assert isinstance(e.pattern, ast.TuplePat) and isinstance(ety, T.TupleType)
            ct_pattern_bindings(e.pattern.elems[0], T.USIZE, node.bindings)
            ct_pattern_bindings(e.pattern.elems[1], ety.elems[1], node.bindings)
        else:
            ct_pattern_bindings(e.pattern, ety, node.bindings)
        seen: dict[tuple, object] = {}
        saved_scope = self.scope
        k = 0
        while k < len(elems):
            if self.unrolled >= RF.MAX_UNROLLED:
                if self.unrolled == RF.MAX_UNROLLED:
                    # Reported once, by the loop that goes over (D-156).
                    self.error("D003", f"`comptime for` unrolls more than {RF.MAX_UNROLLED} iterations in this "
                               "function", kw, label="implementation limit",
                               help="unrolling is bounded per function instance; loop at run time, or split the "
                                    "work across functions (decisions D-156)")
                    self.unrolled += 1
                return self.err_expr(e.span)
            self.unrolled += 1
            v = elems[k]
            self.scope = R.LocalScope(saved_scope)
            if is_enum:
                assert isinstance(e.pattern, ast.TuplePat) and isinstance(ety, T.TupleType)
                self.bind_ct_pattern(e.pattern.elems[0], k, T.USIZE)
                self.bind_ct_pattern(e.pattern.elems[1], v, ety.elems[1])
                label = (source_text(e.pattern.span) + " = (" + str(k) + ", "
                         + self.ct_value_text(v, ety.elems[1]) + ")")
            else:
                self.bind_ct_pattern(e.pattern, v, ety)
                label = source_text(e.pattern.span) + " = " + self.ct_value_text(v, ety)
            first = len(self.diags.items)
            ctx = LoopCtx(node, False, None, len(self.block_defers))
            self.loops.append(ctx)
            body = self.check_block(e.body, T.VOID)
            self.loops.pop()
            self.scope = saved_scope
            self.note_iteration(first, seen, label)
            node.blocks.append(body)
            node.labels.append(label)
            if self.ct_stopped:
                break
            k += 1
        return node

    def comptime_iterable(self, e: ast.For) -> tuple[str, list, T.Type, bool]:
        """Evaluate the iterable of a `comptime for`: ("ok", the element
        values, their type, enumerate?), ("skip", ...) in the pre-check for
        an iterable it cannot know, or ("error", ...) after an error."""
        it = unparen(e.iter)
        is_enum = False
        src: ast.Expr = it
        if isinstance(it, ast.Call) and isinstance(unparen(it.callee), ast.Field):
            callee = unparen(it.callee)
            assert isinstance(callee, ast.Field)
            if callee.name == "enumerate":
                is_enum = True
                src = callee.base
                if len(it.args) != 0:
                    self.error("T002", "`enumerate()` takes no arguments", it.span,
                               label=f"{len(it.args)} argument{'' if len(it.args) == 1 else 's'} given")
                    return ("error", [], ERR, is_enum)
        rng = unparen(src)
        saved = self.enter_ct_region()
        self.select_region(saved, "`comptime for` iterable")
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h: hir.HExpr
        is_range = isinstance(rng, ast.Binary) and rng.op == ".."
        if isinstance(rng, ast.Binary) and rng.op == "..":
            op_span = rng.op_span if rng.op_span is not None else rng.span
            lo = self.operand_value(rng.lhs, None)
            hint: T.Type | None = None
            if is_int(lo.ty):
                hint = lo.ty
            hi = self.operand_value(rng.rhs, hint)
            ty: T.Type = ERR
            if not is_err(lo.ty) and not is_err(hi.ty):
                lo, hi, ty = self.unify_operands("..", lo, hi, op_span, None)
            if is_comptime_int(ty):
                lo = self.coerce(lo, T.I32)
                hi = self.coerce(hi, T.I32)
                ty = T.I32
                if is_err(lo.ty) or is_err(hi.ty):
                    ty = ERR
            if not is_err(ty) and not isinstance(ty, T.IntType):
                self.error("T007", f"the bounds of a `comptime for` range must be integers, found `{ty}`", op_span,
                           label="not an integer range")
                ty = ERR
            if is_err(ty):
                h = self.err_expr(rng.span)
            else:
                h = hir.HTupleLit(T.TupleType((ty, ty)), rng.span, [lo, hi])
        else:
            h = self.check_expr(src, None)
            if not is_err(h.ty) and not is_never(h.ty):
                h = self.materialize(h, None)
        self.leave_ct_region(saved)
        if is_err(h.ty):
            return ("error", [], ERR, is_enum)
        if self.precheck and self.diags.error_count() == errors_before and has_opaque(h):
            return ("skip", [], ERR, is_enum)
        ity = h.ty
        if not is_range and not (isinstance(ity, T.ArrayType) or isinstance(ity, T.SliceType)
                                 or (isinstance(ity, T.RefType) and isinstance(ity.pointee, T.ArrayType))):
            self.error("T001", f"cannot unroll a `comptime for` over a value of type `{ity}`", h.span,
                       label="not an array, slice or range",
                       help="a `comptime for` iterates over an array or slice known at compile time (`T.fields`, a "
                            "`const` array), a range `a..b` with comptime-known bounds, or `.enumerate()` of one "
                            "(decisions D-156)")
            return ("error", [], ERR, is_enum)
        res = self.c.finish_comptime(h, first, errors_before, src.span, "evaluating this `comptime for` iterable")
        if not res.ok:
            return ("error", [], ERR, is_enum)
        v = res.value
        elems: list = []
        elem: T.Type = ERR
        if is_range:
            assert isinstance(v, CT.VAgg) and isinstance(ity, T.TupleType)
            elem = ity.elems[0]
            lo_v = v.elems[0]
            hi_v = v.elems[1]
            assert isinstance(lo_v, int) and isinstance(hi_v, int)
            cap = RF.MAX_UNROLLED - self.unrolled + 1
            i = lo_v
            while i < hi_v and len(elems) < cap:
                elems.append(i)
                i += 1
        elif isinstance(ity, T.ArrayType):
            elem = ity.elem
            assert isinstance(v, CT.VAgg)
            for x in v.elems:
                elems.append(x)
        elif isinstance(ity, T.RefType):
            assert isinstance(ity.pointee, T.ArrayType) and isinstance(v, CT.VRef)
            elem = ity.pointee.elem
            if v.obj.data is not None and len(v.path) == 0:
                for byte in v.obj.data:
                    elems.append(byte)
            else:
                arr = CT.peek_quiet(v.obj, v.path)
                assert isinstance(arr, CT.VAgg)
                for x in arr.elems:
                    elems.append(x)
        else:
            assert isinstance(ity, T.SliceType) and isinstance(v, CT.VSlice)
            elem = ity.elem
            if v.obj.data is not None:
                for byte in v.obj.data[v.start:v.start + v.length]:
                    elems.append(byte)
            else:
                arr2 = CT.peek_quiet(v.obj, v.path)
                assert isinstance(arr2, CT.VAgg)
                j = v.start
                while j < v.start + v.length:
                    elems.append(arr2.elems[j])
                    j += 1
        if is_enum:
            return ("ok", elems, T.TupleType((T.USIZE, elem)), True)
        return ("ok", elems, elem, False)

    def ct_pattern_ok(self, p: ast.Pattern, ty: T.Type, is_enum: bool) -> bool:
        """A `comptime for` pattern binds names, `_` and tuples of them (each
        element becomes constants, D-156); T016 otherwise."""
        if is_enum:
            if isinstance(p, ast.TuplePat) and len(p.elems) == 2:
                assert isinstance(ty, T.TupleType)
                return self.ct_pattern_ok(p.elems[0], T.USIZE, False) and self.ct_pattern_ok(p.elems[1], ty.elems[1],
                                                                                              False)
            self.error("T016", "the pattern of a `for` loop over `enumerate()` must be a pair `(i, x)`", p.span,
                       label="expected `(index, element)`",
                       help="write `comptime for (i, x) in xs.enumerate()`; `i` is the `usize` index (decisions D-156)")
            return False
        if isinstance(p, ast.WildPat) or isinstance(p, ast.BindPat):
            return True
        if isinstance(p, ast.TuplePat) and isinstance(ty, T.TupleType) and len(p.elems) == len(ty.elems):
            i = 0
            while i < len(p.elems):
                if not self.ct_pattern_ok(p.elems[i], ty.elems[i], False):
                    return False
                i += 1
            return True
        self.error("T016", "the pattern of a `comptime for` binds names, `_` and tuples of them", p.span,
                   label="not supported here",
                   help="bind the element to a name and read its parts in the body: `comptime for f in T.fields { "
                        "f.name }` (decisions D-156)")
        return False

    def bind_ct_pattern(self, p: ast.Pattern, v: object, ty: T.Type) -> None:
        """Bind a `comptime for` element as constants of this iteration (a
        pattern in the body shadows them, like a comptime parameter)."""
        if isinstance(p, ast.BindPat):
            if p.name == "_":
                return
            cv = result_const(CtResult(True, ty, v))
            cv.is_param = True
            self.scope.define(R.hkey(p.name, p.hygiene), cv)
            return
        if isinstance(p, ast.TuplePat) and isinstance(ty, T.TupleType) and isinstance(v, CT.VAgg):
            i = 0
            while i < len(p.elems):
                self.bind_ct_pattern(p.elems[i], v.elems[i], ty.elems[i])
                i += 1

    def ct_value_text(self, v: object, ty: T.Type) -> str:
        """An element as an iteration's label shows it: a reflection
        record by its name (``f = x``), anything else by its display text."""
        b = self.c.builtins()
        if (ty is b.field or ty is b.variant or ty is b.decl) and isinstance(v, CT.VAgg):
            nm = v.elems[0]
            if isinstance(nm, CT.VSlice):
                data = CT.slice_bytes(nm)
                if data is not None:
                    return data.decode("utf-8", "replace")
        if isinstance(ty, T.TupleType) and isinstance(v, CT.VAgg) and len(v.elems) == len(ty.elems):
            parts: list[str] = []
            i = 0
            while i < len(v.elems):
                parts.append(self.ct_value_text(v.elems[i], ty.elems[i]))
                i += 1
            return "(" + ", ".join(parts) + ")"
        return CT.clip_text(CT.display_text(v, ty), 40)

    def note_iteration(self, first: int, seen: dict[tuple, object], label: str) -> None:
        """The errors reported since ``diags.items[first]`` were found while
        checking one iteration of a `comptime for`: the first of each (code,
        span) gets the note naming its iteration, later ones are dropped
        (D-156)."""
        items = self.diags.items
        i = first
        while i < len(items):
            d = items[i]
            if d.severity != "error":
                i += 1
                continue
            key: tuple = (d.code, "", -1, -1)
            if d.span is not None:
                key = (d.code, d.span.file.path, d.span.start, d.span.end)
            if key in seen:
                found = self.diags.instance_seen.get(instance_key(d))
                if found is not None and found[0] is d:
                    del self.diags.instance_seen[instance_key(d)]
                del items[i]
                continue
            seen[key] = d
            d.notes.append(f"in the `comptime for` iteration `{label}`")
            i += 1

    # -- comptime-only builtins (phase 4a, decisions D-138, D-141) ------------

    def check_comptime_builtin(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@set_eval_quota(n)``, ``@comptime_alloc(T, n)``,
        ``@comptime_free(p)``, ``@comptime_slice(p, n)``.  The allocator
        builtins exist only in comptime code (C008 elsewhere, so they never
        reach lowering); ``@set_eval_quota`` in run-time code checks that
        ``n`` is known at compile time and stays in the HIR with ``n`` as a
        literal: lowering drops it, and it raises the quota when comptime
        code calls the function (decisions D-141, D-144)."""
        name = e.name
        want = 2
        if name == "set_eval_quota" or name == "comptime_free":
            want = 1
        if len(e.args) != want or len(e.kwargs) != 0:
            forms = {"set_eval_quota": "@set_eval_quota(n)", "comptime_alloc": "@comptime_alloc(T, n)",
                     "comptime_free": "@comptime_free(p)", "comptime_slice": "@comptime_slice(p, n)"}
            self.error("T002", f"`@{name}` takes {want} argument{'' if want == 1 else 's'}: `{forms[name]}`",
                       e.span, label=f"expected {want} argument{'' if want == 1 else 's'}")
            for a in e.args:
                if not self.c.is_type_like(a, self.owner, self.scope):
                    self.expr_infer(a)
            return self.err_expr(e.span)
        if name == "set_eval_quota":
            return self.check_set_eval_quota(e)
        if not self.in_comptime():
            self.error("C008", f"`@{name}` is only available in compile-time code", e.span,
                       label="run-time code",
                       help="the comptime allocator's memory is gone at run time; use it in a `comptime` block, a "
                            "constant's initializer or a comptime-only function (decisions D-138)")
            for a in e.args:
                if not self.c.is_type_like(a, self.owner, self.scope):
                    self.expr_infer(a)
            return self.err_expr(e.span)
        if name == "comptime_alloc":
            elem = self.eval_type(e.args[0])
            n = self.expr_to(e.args[1], T.USIZE)
            if is_err(elem) or is_err(n.ty):
                return self.err_expr(e.span)
            return hir.HComptimeBuiltin(T.RawPtrType(elem, True, False), e.span, name, [n], elem)
        p = self.operand_value(e.args[0], None)
        if is_err(p.ty):
            if name == "comptime_slice":
                self.expr_infer(e.args[1])
            return self.err_expr(e.span)
        pt = p.ty
        if not isinstance(pt, T.RawPtrType) or pt.nullable:
            self.error("T001", f"`@{name}` takes a raw pointer from `@comptime_alloc`, found `{pt}`", p.span,
                       label="expected `*mut T`")
            if name == "comptime_slice":
                self.expr_infer(e.args[1])
            return self.err_expr(e.span)
        if name == "comptime_free":
            return hir.HComptimeBuiltin(T.VOID, e.span, name, [p], None)
        n = self.expr_to(e.args[1], T.USIZE)
        if is_err(n.ty):
            return self.err_expr(e.span)
        return hir.HComptimeBuiltin(T.SliceType(pt.pointee, False), e.span, name, [p, n], None)

    def check_set_eval_quota(self, e: ast.BuiltinCall) -> hir.HExpr:
        """``@set_eval_quota(n)`` (spec 6.1; decisions D-141): ``n`` an
        integer known at compile time in ``[0, u64.MAX]``."""
        arg = e.args[0]
        if self.in_comptime():
            n = self.operand_value(arg, None)
            if is_err(n.ty):
                return self.err_expr(e.span)
            if not (is_int(n.ty) or is_comptime_int(n.ty)):
                self.error("T001", f"`@set_eval_quota` takes an integer, found `{n.ty}`", n.span,
                           label="expected an integer")
                return self.err_expr(e.span)
            if isinstance(n, hir.HIntLit) and (n.value < 0 or n.value > T.U64.max):
                self.error("T004", f"the eval quota {n.value} is outside [0, {T.U64.max}]", n.span,
                           label="out of range")
                return self.err_expr(e.span)
            return hir.HComptimeBuiltin(T.VOID, e.span, "set_eval_quota", [n], None)
        saved = self.enter_ct_region()
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        n = self.operand_value(arg, None)
        self.leave_ct_region(saved)
        if is_err(n.ty):
            return self.err_expr(e.span)
        if not (is_int(n.ty) or is_comptime_int(n.ty)):
            self.error("T001", f"`@set_eval_quota` takes an integer, found `{n.ty}`", n.span,
                       label="expected an integer")
            return self.err_expr(e.span)
        res = self.c.finish_comptime(n, first, errors_before, arg.span, "evaluating this eval quota")
        if not res.ok:
            return self.err_expr(e.span)
        if not is_int_value(res.value):
            return self.err_expr(e.span)
        assert isinstance(res.value, int)
        if res.value < 0 or res.value > T.U64.max:
            self.error("T004", f"the eval quota {res.value} is outside [0, {T.U64.max}]", arg.span,
                       label="out of range")
            return self.err_expr(e.span)
        # Kept in the HIR: a no-op at run time (lowering drops it), but it
        # raises the quota when comptime code calls this function (D-144).
        return hir.HComptimeBuiltin(T.VOID, e.span, "set_eval_quota", [hir.HIntLit(T.U64, arg.span, res.value)],
                                    None)

    # -- struct literals -----------------------------------------------------

    def check_struct_lit(self, e: ast.StructLit) -> hir.HExpr:
        if e.raw is not None:
            call = self.c.struct_macro_call(e, self.owner, self.scope)
            if call is not None:
                return self.check_call(call, None)  # `packet { ... }`: a macro's call (phase 4f, D-181)
            e.raw.read = True
            if len(e.raw.errors) > 0:
                PR.report_saved(self.diags, e.raw.errors)  # its deferred lexical errors (D-180)
        st = self.eval_type(e.ty)
        if is_err(st):
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)
        if self.constrained_misuse(st, f"a struct literal `{source_text(e.ty.span)} {{ .. }}`", e.ty.span):
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)  # phase 4g (D-196)
        if not isinstance(st, T.StructType):
            self.error("T009", f"`{st}` is not a struct type", e.ty.span, label="not a struct")
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)
        private: list[str] = []
        n_module_private = 0  # blocking fields private to the module (not `pub(package)`)
        for i in range(len(st.fields)):
            if not self.c.field_visible(st, i):
                private.append("`" + st.fields[i].name + "`")
                if not st.fields[i].pub_package:
                    n_module_private += 1
        if len(st.fields) == 0 and self.c.foreign(st):
            # A struct without fields counts as having a private one, so a
            # capability token `linear struct {}` cannot be minted by other
            # modules (D-089).
            self.error("N008", f"cannot construct `{st}` outside its module: it has no fields, so only its own "
                       "module can build it", e.ty.span, label="has no pub fields",
                       help=f"call a constructor function of `{st}` (decisions D-089)")
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)
        if len(private) > 0:
            # Construction needs every field (D-086): a struct with private
            # fields is built by its own module's functions only.
            plural = "s" if len(private) > 1 else ""
            verb = "are" if len(private) > 1 else "is"
            # Outside its module if a module-private field blocks it (even
            # inside the package), else outside its package (D-104, D-109).
            where = "its module"
            what = "private"
            if n_module_private == 0:
                where = "its package"
                what = "not visible here"
            elif n_module_private < len(private):
                what = "not visible here"
            self.error("N008", f"cannot construct `{st}` outside {where}: field{plural} "
                       f"{', '.join(private)} {verb} {what}", e.ty.span, label="has private fields",
                       help=f"call a constructor function of `{st}`, or declare every field `pub` "
                            "(decisions D-086, D-104)")
            for fi in e.fields:
                self.expr_infer(fi.value)
            return self.err_expr(e.span)
        n = len(st.fields)
        values: list[hir.HExpr | None] = []
        for _ in range(n):
            values.append(None)
        order: list[int] = []
        bad = False
        for fi in e.fields:
            idx = st.field_index(fi.name)
            if idx is None:
                self.error("T008", f"struct `{st}` has no field named `{fi.name}`", fi.name_span,
                           label="unknown field")
                self.expr_infer(fi.value)
                bad = True
                continue
            if values[idx] is not None:
                self.error("T008", f"field `{fi.name}` is specified more than once", fi.name_span,
                           label="duplicate field")
                self.expr_infer(fi.value)
                bad = True
                continue
            values[idx] = self.expr_to(fi.value, st.fields[idx].ty)
            order.append(idx)
        missing = []
        for i in range(n):
            if values[i] is None:
                missing.append("`" + st.fields[i].name + "`")
        if len(missing) > 0:
            plural = "s" if len(missing) > 1 else ""
            self.error("T008", f"missing field{plural} {', '.join(missing)} in literal of `{st}`", e.span,
                       label=f"missing {', '.join(missing)}")
            bad = True
        if bad:
            return self.err_expr(e.span)
        fields: list[hir.HExpr] = []
        for v in values:
            assert v is not None
            fields.append(v)
        in_order = True
        for k in range(1, len(order)):
            if order[k] < order[k - 1]:
                in_order = False
        if in_order:
            return hir.HStructLit(st, e.span, st, fields)
        # Source order differs from declaration order: hoist (decisions D-027).
        stmts: list[hir.HStmt] = []
        for idx in order:
            h = fields[idx]
            if is_literal(h):
                continue
            local = self.new_local(st.fields[idx].name, h.ty, False, h.span)
            stmts.append(hir.HLet(h.span, hir.HPatBind(h.span, h.ty, local), h))
            fields[idx] = hir.HLocalRef(h.ty, h.span, local)
        lit = hir.HStructLit(st, e.span, st, fields)
        return hir.HBlock(st, e.span, stmts, lit, e.span, False)

    # -- blocks and control flow ---------------------------------------------

    def is_blocklike(self, e: ast.Expr) -> bool:
        e = unparen(e)
        return isinstance(e, (ast.Block, ast.If, ast.Loop, ast.While, ast.For, ast.Match))

    def check_block(self, b: ast.Block, expected: T.Type | None, alt_opt: T.Type | None = None) -> hir.HBlock:
        """``alt_opt``: the block is (a tail of) the right-hand side of a
        ``??`` on that ``?T`` and ``expected`` is its payload ``T``: a tail
        value of exactly type ``?T`` is kept, making the block a ``?T``
        (``check_alt``, decisions D-111)."""
        if b.is_comptime and not self.in_comptime():
            ch = self.check_comptime_block(b, expected, alt_opt)
            if isinstance(ch, hir.HBlock):
                return ch
            return hir.HBlock(ch.ty, b.span, [], ch, b.end_span, False)
        saved_scope = self.scope
        self.scope = R.LocalScope(saved_scope)
        if b.is_unsafe:
            self.unsafe_depth += 1
        self.block_defers.append(None)
        stmts: list[hir.HStmt] = []
        div = False
        for s in b.stmts:
            if self.ct_stopped:
                break  # a `@compile_error` was evaluated: the rest is not checked (D-157)
            if self.block_stmt(s, stmts):
                div = True
        # A macro call as the tail: its code is block contents spliced here,
        # whose own tail is the block's (phase 4f, decisions D-182).
        tail_node = b.tail
        tail_failed = False
        while tail_node is not None and not self.ct_stopped:
            tcall = self.macro_call(tail_node)
            if tcall is None:
                break
            tnode = self.expand_here(tcall, "Stmts")
            if not isinstance(tnode, ast.Block):
                tail_node = None
                tail_failed = True
                break
            for s2 in tnode.stmts:
                if self.ct_stopped:
                    break
                if self.block_stmt(s2, stmts):
                    div = True
            tail_node = tnode.tail
        tail: hir.HExpr | None = None
        ty: T.Type = T.VOID
        if self.ct_stopped:
            ty = T.NEVER  # reported (C011), or unavailable in the pre-check (D-159): never lowered
        elif tail_failed:
            tail = self.err_expr(b.end_span)
            ty = ERR
            if expected is not None:
                ty = expected
        elif tail_node is not None:
            if is_void(expected):
                # decisions D-024: a void-expected block discards its tail value.
                if self.is_blocklike(tail_node):
                    h = self.check_expr(tail_node, T.VOID)
                else:
                    h = self.check_expr(tail_node, None)
                h = self.use_value(h)
                h = self.materialize(h, None)
                if is_void(h.ty) or is_never(h.ty):
                    tail = h
                    ty = h.ty
                elif is_err(h.ty):
                    tail = h
                    ty = T.VOID
                else:
                    stmts.append(hir.HExprStmt(tail_node.span, h))
                    ty = T.VOID
            else:
                if alt_opt is not None and expected is not None:
                    h = self.check_alt(tail_node, expected, alt_opt)
                else:
                    h = self.check_expr(tail_node, expected)
                h = self.use_value_as(h, expected)
                if is_never(h.ty):
                    ty = T.NEVER
                elif alt_opt is not None and h.ty == alt_opt:
                    ty = alt_opt
                elif expected is not None:
                    h = self.coerce(h, expected)
                    ty = expected
                else:
                    h = self.materialize(h, None)
                    ty = h.ty
                tail = h
        else:
            if div or self.ct_stopped:
                ty = T.NEVER
            elif expected is not None and not is_void(expected) and not is_err(expected):
                self.error("T001", f"mismatched types: expected `{expected}`, found `void`", b.end_span,
                           label=f"block ends without a value of type `{expected}`")
                ty = expected
        if self.ct_stopped:
            ty = T.NEVER
        if b.is_unsafe:
            self.unsafe_depth -= 1
        self.block_defers.pop()
        self.scope = saved_scope
        hb = hir.HBlock(ty, b.span, stmts, tail, b.end_span, b.is_unsafe)
        if b.is_unsafe:
            # For `charmi audit` (phase 4f, decisions D-188): the macro whose
            # `quote` made the `unsafe` keyword, if one did.
            hb.macro_origin = self.c.macro_origin(b.macro_origin)
            if self.hfn is not None:
                self.hfn.unsafe_blocks.append(hb)
        return hb

    def check_comptime_block(self, b: ast.Block, expected: T.Type | None, alt_opt: T.Type | None) -> hir.HExpr:
        """``comptime { ... }`` / ``comptime expr`` in run-time code (spec
        6.1, decisions D-040, D-137): checked as a comptime region, then
        evaluated once (per function instance) and replaced by its value as
        run-time HIR (``comptime.to_hir``), in a block so it is no place.
        A ``comptime_int`` / ``comptime_float`` value is the bare literal,
        which coerces like any constant (`let x = comptime { a }` is an
        `i32`, D-003); a value of another comptime-only type is C008
        (D-144).  Inside comptime code it is an ordinary block, part of the
        enclosing evaluation."""
        saved = self.enter_ct_region()
        first = len(self.diags.items)
        errors_before = self.diags.error_count()
        h = self.check_block(b, expected, alt_opt)
        self.leave_ct_region(saved)
        res = self.c.finish_comptime(h, first, errors_before, b.span, "evaluating this `comptime` block")
        if not res.ok:
            return hir.HBlock(ERR, b.span, [], None, b.end_span, False)
        value_hir = self.runtime_value_hir(res, b.span, "the value of this `comptime` block")
        if bare_comptime_scalar(value_hir.ty):
            return value_hir
        return hir.HBlock(value_hir.ty, b.span, [], value_hir, b.end_span, False)

    def runtime_value_hir(self, res: "CtResult", span: Span, what: str) -> hir.HExpr:
        """The frozen value of a top-level evaluation made in run-time code
        (a `comptime` block, a run-time call of a comptime-only function) as
        run-time HIR; C008 when its type holds a comptime-only type other
        than a bare ``comptime_int`` / ``comptime_float`` (those become
        literals), e.g. `(comptime_int, u32)` (decisions D-144)."""
        if not bare_comptime_scalar(res.ty) and contains_comptime_only(res.ty):
            self.error("C008", f"{what} has the comptime-only type `{res.ty}`, so it cannot be used at run time",
                       span, label="a value that exists only at compile time",
                       help="use it in comptime code (a `const` initializer, a `comptime` block) and pass a "
                            "run-time value out of it, such as one of its integers (decisions D-137, D-144)")
            return self.err_expr(span)
        return self.c.value_hir(res.value, res.ty, span)

    def stmt_diverges(self, s: hir.HStmt) -> bool:
        return stmt_always_diverges(s)

    def check_if(self, e: ast.If, expected: T.Type | None, alt_opt: T.Type | None = None) -> hir.HExpr:
        """``alt_opt``: as for ``check_block`` -- if a branch is a ``?T``, the
        `if` is one and its ``T`` branches are wrapped in ``Some``."""
        if e.is_comptime and not self.plain_select(e.cond):
            return self.check_comptime_if(e, expected, alt_opt)  # phase 4c (D-155)
        cond = self.expr_to(e.cond, T.BOOL)
        if_span = kw_span(e.span, 2)
        if e.else_ is None:
            if is_void(expected):
                then = self.check_block(e.then, T.VOID)
            else:
                then = self.check_block(e.then, None)
                if not (is_void(then.ty) or is_never(then.ty) or is_err(then.ty)):
                    self.error("T010", f"`if` without `else` must have type `void`, but its block has type "
                               f"`{then.ty}`", e.span, label="missing `else` branch",
                               help="add an `else` branch, or use the `if` as a statement")
            return hir.HIf(T.VOID, e.span, cond, then, None, if_span)
        if expected is not None:
            then = self.check_block(e.then, expected, alt_opt)
            els = self.check_else(e.else_, expected, alt_opt)
            ty = expected
            if is_never(then.ty) and is_never(els.ty):
                ty = T.NEVER
            elif alt_opt is not None and (then.ty == alt_opt or els.ty == alt_opt):
                then = self.alt_some_block(then, alt_opt)
                els = self.alt_some(els, alt_opt)
                if not isinstance(els, hir.HBlock) and not isinstance(els, hir.HIf):
                    els = hir.HBlock(els.ty, els.span, [], els, els.span, False)  # `else if` wrapped
                ty = alt_opt
            return hir.HIf(ty, e.span, cond, then, els, if_span)
        then = self.check_block(e.then, None)
        if is_never(then.ty):
            els = self.check_else(e.else_, None)
            return hir.HIf(els.ty, e.span, cond, then, els, if_span)
        if is_void(then.ty) or is_err(then.ty):
            els = self.check_else(e.else_, None)
            if not (is_void(els.ty) or is_never(els.ty) or is_err(els.ty) or is_err(then.ty)):
                self.error("T001", f"`if` and `else` have incompatible types: `void` and `{els.ty}`",
                           self.else_value_span(e.else_), label="expected `void`")
            return hir.HIf(then.ty, e.span, cond, then, els, if_span)
        els = self.check_else(e.else_, then.ty)
        return hir.HIf(then.ty, e.span, cond, then, els, if_span)

    def else_value_span(self, node: ast.Expr) -> Span:
        if isinstance(node, ast.Block) and node.tail is not None:
            return node.tail.span
        return node.span

    def check_else(self, node: ast.Expr, expected: T.Type | None, alt_opt: T.Type | None = None) -> hir.HExpr:
        if isinstance(node, ast.Block):
            return self.check_block(node, expected, alt_opt)
        if isinstance(node, ast.If):
            h = self.check_if(node, expected, alt_opt)
            if isinstance(h, hir.HIf):
                return h
            return hir.HBlock(h.ty, node.span, [], h, node.span, False)
        h = self.check_expr(node, expected)
        return hir.HBlock(h.ty, node.span, [], h, node.span, False)

    def check_while(self, e: ast.While) -> hir.HExpr:
        # The condition is checked outside the loop it controls: a `break` /
        # `continue` in it (not inside a loop of its own) is T029 (D-112).
        saved_base = self.while_cond_base
        self.while_cond_base = len(self.loops)
        cond = self.expr_to(e.cond, T.BOOL)
        self.while_cond_base = saved_base
        node = hir.HWhile(T.VOID, e.span, cond, None, kw_span(e.span, 5))  # type: ignore[arg-type]
        ctx = LoopCtx(node, False, None, len(self.block_defers))
        self.loops.append(ctx)
        body = self.check_block(e.body, T.VOID)
        self.loops.pop()
        node.body = body
        return node

    # -- `for` loops (decisions D-079, D-080) ---------------------------------

    def plain_select(self, e: ast.Expr) -> bool:
        """A `comptime if` condition / `comptime for` iterable ``e`` in the
        body of a comptime-only function that is no template instance (a
        macro function, ``late_ct``) that names one of its parameters: they
        have values only when the interpreter runs the body, so the
        `comptime if` / `for` is checked as the plain form -- both branches,
        one loop body -- and the interpreter chooses (decisions D-179)."""
        if not self.late_ct or self.ct_floor is not None or self.hfn is None:
            return False
        stack: list[object] = [e]
        while len(stack) > 0:
            cur = stack.pop()
            if isinstance(cur, ast.Name):
                entry = scope_entry(self.scope, cur.ident, cur.hygiene)
                if isinstance(entry, hir.HLocal) and entry.is_param and entry in self.hfn.params:
                    return True
                continue
            if isinstance(cur, ast.Expr):
                for c in ast_children(cur):
                    stack.append(c)
        return False

    def spliced_expr(self, e: ast.Expr) -> ast.Expr | None:
        """``e`` with a macro call of run-time code replaced by its expansion
        (again while the expansion is one), for the positions that look at
        the syntax of their code -- a `for` iterable and an index, where a
        range `a..b` is allowed (phase 4f, decisions D-182: expanded code is
        checked like hand-written code); None after an error (reported)."""
        cur = unparen(e)
        while isinstance(cur, ast.Call) and not self.in_comptime():
            msym = self.c.code_callee(cur, self.owner, self.scope)
            if msym is None:
                break
            node = self.c.expand_call(cur, msym, "Expr", self.owner, self.scope)
            if not isinstance(node, ast.Expr):
                return None
            cur = unparen(node)
        return cur

    def check_for(self, e: ast.For) -> hir.HExpr:
        if e.is_comptime and not self.plain_select(e.iter):
            return self.check_comptime_for(e)  # phase 4c (D-156)
        kw = kw_span(e.span, 3)
        it0 = self.spliced_expr(e.iter)
        if it0 is None:
            return self.err_expr(e.span)
        it = it0
        if isinstance(it, ast.Binary) and it.op == "..":
            return self.check_for_range(e, it, kw)
        return self.check_for_each(e, it, kw)

    def check_for_range(self, e: ast.For, it: ast.Binary, kw: Span) -> hir.HExpr:
        """``for i in lo..hi``: both bounds have one integer type, which is
        the loop variable's type; two untyped constants default to `i32`
        (D-003).  The bounds are evaluated once, left to right (D-079)."""
        op_span = it.op_span if it.op_span is not None else it.span
        lo = self.operand_value(it.lhs, None)
        hint: T.Type | None = None
        if is_int(lo.ty):
            hint = lo.ty
        hi = self.operand_value(it.rhs, hint)
        if always_diverges(lo) or always_diverges(hi):
            return self.diverging_for(e, [lo, hi])
        ty: T.Type = ERR
        if not is_err(lo.ty) and not is_err(hi.ty):
            lo, hi, ty = self.unify_operands("..", lo, hi, op_span, None)
        if is_comptime_int(ty):
            lo = self.coerce(lo, T.I32)
            hi = self.coerce(hi, T.I32)
            ty = T.I32
            if is_err(lo.ty) or is_err(hi.ty):
                ty = ERR
        if not is_err(ty) and not isinstance(ty, T.IntType):
            self.error("T007", f"the bounds of a `for` range must be integers, found `{ty}`", op_span,
                       label="not an integer range",
                       help="`for i in a..b` counts over integers; iterate over an array or slice with "
                            "`for x in xs` (decisions D-079, D-080)")
            ty = ERR
        var_ty: T.Type = ty
        if (isinstance(ty, T.IntType) and isinstance(lo, hir.HIntLit) and isinstance(hi, hir.HIntLit)
                and lo.value < hi.value):
            # Constant bounds: the loop variable is a `Range(T, lo, hi)`
            # (spec 9.6, decisions D-122).
            var_ty = T.RangeType(ty, lo.value, hi.value)
        return self.finish_for(e, kw, "range", None, lo, hi, ty, "value", False, var_ty)

    def check_for_each(self, e: ast.For, it: ast.Expr, kw: Span) -> hir.HExpr:
        """``for x in xs`` / ``for (i, x) in xs.enumerate()`` over an array
        (by value), a slice or ``&[N]T`` (copies of copyable elements, else
        references), or ``&mut [N]T`` (``&mut`` references), D-080."""
        is_enumerate = False
        src = it
        if isinstance(it, ast.Unary) and (it.op == "&" or it.op == "&mut"):
            inner = unparen(it.operand)
            if isinstance(inner, ast.Call) and isinstance(unparen(inner.callee), ast.Field):
                callee0 = unparen(inner.callee)
                assert isinstance(callee0, ast.Field)
                if callee0.name == "enumerate":
                    return self.ref_enumerate_error(e, it.op, callee0, inner)
        if isinstance(it, ast.Call) and isinstance(unparen(it.callee), ast.Field):
            callee = unparen(it.callee)
            assert isinstance(callee, ast.Field)
            if callee.name == "enumerate":
                is_enumerate = True
                src = callee.base
                if len(it.args) != 0:
                    self.error("T002", "`enumerate()` takes no arguments", it.span,
                               label=f"{len(it.args)} argument{'' if len(it.args) == 1 else 's'} given")
                    self.infer_unused_args(it.args)
        h = self.check_expr(src, None)
        if not is_err(h.ty) and not is_never(h.ty):
            h = self.materialize(h, None)
        ty = h.ty
        if is_err(ty):
            return self.failed_for(e)
        if always_diverges(h):
            return self.diverging_for(e, [h])
        kind = ""
        elem: T.Type = ERR
        mode = "value"
        if isinstance(ty, T.ArrayType):
            kind = "array"
            elem = ty.elem
            # By value: a non-copyable array is moved into the loop.
            h = self.use_value(h)
        elif isinstance(ty, T.RefType) and isinstance(ty.pointee, T.ArrayType):
            elem = ty.pointee.elem
            if ty.mut:
                kind = "mut"
                mode = "mut"
                if hir.is_place(h):
                    # A `&mut` place is reborrowed for the loop (D-006), so
                    # it stays usable afterwards; that needs unique access
                    # to the place holding it (D-014).
                    reason = self.unique_reason(h)
                    if reason is not None:
                        self.error("T006", f"cannot iterate mutably through `{path_str(h)}`", h.span,
                                   label=reason, help=self.mutability_help(hir.HDeref(ty.pointee, h.span, h)))
                    h = hir.HAddrOf(ty, h.span, hir.HDeref(ty.pointee, h.span, h), True)
            else:
                kind = "view"
                if not T.is_copyable(elem):
                    mode = "ref"
        elif isinstance(ty, T.SliceType):
            kind = "view"
            elem = ty.elem
            if not T.is_copyable(elem):
                mode = "ref"
        elif ty is T.TOKENS:
            # The token trees, one `TokenTree` per iteration (phase 4e,
            # D-173); each iteration counts against the eval quota.
            kind = "tokens"
            elem = self.c.meta().token_tree
            h = self.use_value(h)
        else:
            what = "`enumerate()` on" if is_enumerate else "over"
            if self.constrained_misuse(closed_part(ty) if T.contains_closed_param(ty) else ty,
                                       f"iterating over a value of type `{ty}`", h.span):
                return self.failed_for(e)  # phase 4g (D-199)
            self.error("T001", f"cannot iterate {what} a value of type `{ty}`", h.span,
                       label="not an array, slice or range",
                       help="a `for` loop iterates over an integer range `a..b`, an array `[N]T` (by value), "
                            "a slice `[]T`, or `&xs` / `&mut xs` of an array (decisions D-079, D-080)")
            return self.failed_for(e)
        return self.finish_for(e, kw, kind, h, None, None, elem, mode, is_enumerate)

    def ref_enumerate_error(self, e: ast.For, op: str, callee: ast.Field, call: ast.Call) -> hir.HExpr:
        """``for (i, x) in &xs.enumerate()``: postfix binds tighter than `&`,
        so this borrows the result of ``xs.enumerate()``, which is not a
        value (D-080).  Explain the precedence instead of the generic N004
        help about `for` iterables."""
        base = self.check_expr(callee.base, None)
        self.infer_unused_args(call.args)
        if not is_err(base.ty):
            amp = "&mut " if op == "&mut" else "&"
            xs = "xs"
            if isinstance(base, hir.HLocalRef):
                xs = base.local.name
            self.error("N004", f"no method named `enumerate` on type `{base.ty}`", callee.name_span,
                       label="method not found",
                       help=f"`{amp}{xs}.enumerate()` means `{amp}({xs}.enumerate())`, since method calls bind "
                            f"tighter than `{op}`; write `({amp}{xs}).enumerate()` to enumerate through a "
                            f"reference, or `{xs}.enumerate()` (decisions D-080)")
        return self.failed_for(e)

    def failed_for(self, e: ast.For) -> hir.HExpr:
        """The iterable is erroneous: still check the body (with error-typed
        bindings, so nothing cascades)."""
        saved_scope = self.scope
        self.scope = R.LocalScope(saved_scope)
        self.bind_error_names(e.pattern)
        node = hir.HWhile(T.VOID, e.span, hir.HBoolLit(T.BOOL, e.span, False), None,  # type: ignore[arg-type]
                          kw_span(e.span, 3))
        self.loops.append(LoopCtx(node, False, None, len(self.block_defers)))
        self.check_block(e.body, T.VOID)
        self.loops.pop()
        self.scope = saved_scope
        return self.err_expr(e.span)

    def diverging_for(self, e: ast.For, exprs: list[hir.HExpr]) -> hir.HExpr:
        """The iterable (or a bound) always diverges: the loop is never
        entered, so the `for` evaluates its head and diverges (D-063).  The
        body is still checked, with `never`-typed bindings (no element
        exists); it is never lowered."""
        stmts: list[hir.HStmt] = []
        for x in exprs:
            if not is_err(x.ty) and not is_never(x.ty):
                x = self.materialize(x, None)
            stmts.append(hir.HExprStmt(x.span, x))
            if always_diverges(x):
                break
        saved_scope = self.scope
        self.scope = R.LocalScope(saved_scope)
        # No element exists: the bindings have the pattern's shape of
        # `never`s, like `let (a, b) = return 1` (D-063).
        p = e.pattern
        if has_or_pattern(p):
            self.bind_error_names(p)
        else:
            pty = self.never_pattern_type(p)
            saved = self.begin_pattern(None)
            self.check_pat(p, pty, "value")
            self.end_pattern(saved)
        node = hir.HWhile(T.VOID, e.span, hir.HBoolLit(T.BOOL, e.span, False), None,  # type: ignore[arg-type]
                          kw_span(e.span, 3))
        self.loops.append(LoopCtx(node, False, None, len(self.block_defers)))
        self.check_block(e.body, T.VOID)
        self.loops.pop()
        self.scope = saved_scope
        return hir.HBlock(T.NEVER, e.span, stmts, None, e.span, False)

    def finish_for(self, e: ast.For, kw: Span, kind: str, iterable: hir.HExpr | None, lo: hir.HExpr | None,
                   hi: hir.HExpr | None, elem: T.Type, mode: str, is_enumerate: bool,
                   var_ty: T.Type | None = None) -> hir.HExpr:
        """Bind the loop pattern (per iteration, like a `let`) and check the
        body in a new scope with the loop as `break`/`continue` target.
        ``var_ty``: the loop variable's type of a range loop, if it is not
        ``elem`` (a ``Range``, D-122)."""
        node = hir.HFor(T.VOID, e.span, kind, iterable, lo, hi, elem, None, None, mode,  # type: ignore[arg-type]
                        None, kw, var_ty)
        pat_ty = elem
        if var_ty is not None:
            pat_ty = var_ty
        saved_scope = self.scope
        self.scope = R.LocalScope(saved_scope)
        p = e.pattern
        pat: hir.HPattern = hir.HPatWild(p.span, ERR)
        index_pat: hir.HPattern | None = None
        if has_or_pattern(p):
            self.error("T015", "`|` patterns in `for` are not supported yet", p.span,
                       label="not supported yet", help="match on the element in the loop body (decisions D-068)")
            self.bind_error_names(p)
        elif is_enumerate:
            if isinstance(p, ast.TuplePat) and len(p.elems) == 2:
                saved = self.begin_pattern(None)
                index_pat = self.check_pat(p.elems[0], T.USIZE, "value")
                pat = self.check_pat(p.elems[1], elem, mode)
                self.end_pattern(saved)
                self.check_irrefutable(p.elems[0], index_pat, T.USIZE, "`for`")
                self.check_irrefutable(p.elems[1], pat, elem, "`for`")
            else:
                self.error("T016", "the pattern of a `for` loop over `enumerate()` must be a pair `(i, x)`",
                           p.span, label="expected `(index, element)`",
                           help="write `for (i, x) in xs.enumerate()`; `i` is the `usize` index (decisions D-080)")
                self.bind_error_names(p)
        else:
            saved = self.begin_pattern(None)
            pat = self.check_pat(p, pat_ty, mode)
            self.end_pattern(saved)
            self.check_irrefutable(p, pat, pat_ty, "`for`")
        node.pattern = pat
        node.index_pat = index_pat
        self.loops.append(LoopCtx(node, False, None, len(self.block_defers)))
        body = self.check_block(e.body, T.VOID)
        self.loops.pop()
        self.scope = saved_scope
        node.body = body
        return node

    # -- `defer` (decisions D-081) ---------------------------------------------

    def check_defer(self, s: ast.Defer) -> hir.HStmt:
        """``defer { ... }``: a void block checked where it is written; it
        may not jump out of itself (T024) nor mention a linear value
        (L010, spec 4.6)."""
        saved_base = self.defer_loop_base
        kw = kw_span(s.span, 5)
        self.defer_depth += 1
        self.defer_loop_base = len(self.loops)
        self.defer_kws.append(kw)
        body = self.check_block(s.body, T.VOID)
        self.defer_kws.pop()
        self.defer_depth -= 1
        self.defer_loop_base = saved_base
        self.report_linear_mentions(body, kw, set(), self.defer_depth + 1)
        # The enclosing block now has a pending defer: a jump out of it
        # inside a `defer` body is T025 (decisions D-082).
        if len(self.block_defers) > 0:
            self.block_defers[len(self.block_defers) - 1] = kw
        return hir.HDefer(s.span, body)

    def report_linear_mentions(self, h: hir.HExpr, defer_kw: Span, seen: set[tuple[int, int]],
                               depth: int) -> None:
        """L010 at every outermost expression of a linear type in a `defer`
        body: names of linear locals and parameters (also as the base of a
        field read or a borrow: `t.id`, `&t`) and any other linear value
        (`Ticket.new(1)`).  A place reached through a reference (`r.id`,
        `&r.inner`, the scrutinee `*o` of a by-reference `match`) is not a
        mention: only the free reference is (decisions D-082).  Each span is
        reported once (`t.id |= 1` reads and writes the same `t.id`).
        Nested `defer` statements report their own.  ``depth`` is the
        ``defer_depth`` of the body: the ``_`` of a pipeline written in it
        (its hidden local made at ``depth`` or deeper) is not reported, its
        left operand is; the ``_`` of a pipeline around the `defer` (a
        `defer` in a right-hand side) is a mention like any local
        (decisions D-133, D-134)."""
        if is_err(h.ty):
            return
        if T.is_linear(h.ty):
            if isinstance(h, hir.HLocalRef) and h.local.topic and self.topic_depth.get(h.local, 0) >= depth:
                return  # a pipeline in the body: its linear left operand was reported (D-133)
            if through_reference(h):
                self.report_mentions_in_place(h, defer_kw, seen, depth)
                return
            key = (h.span.start, h.span.end) if h.span is not None else (-1, -1)
            if key in seen:
                return
            seen.add(key)
            self.report_linear_mention(h, defer_kw)
            return
        if isinstance(h, hir.HBlock):
            for st in h.stmts:
                if isinstance(st, hir.HDefer):
                    continue
                for c in hir.stmt_children(st):
                    self.report_linear_mentions(c, defer_kw, seen, depth)
            if h.tail is not None:
                self.report_linear_mentions(h.tail, defer_kw, seen, depth)
            return
        for c in hir.expr_children(h):
            self.report_linear_mentions(c, defer_kw, seen, depth)

    def report_mentions_in_place(self, h: hir.HExpr, defer_kw: Span, seen: set[tuple[int, int]],
                                 depth: int) -> None:
        """The parts of a place behind a reference that are evaluated as
        values: the reference expression itself and any index."""
        cur = h
        while True:
            if isinstance(cur, hir.HDeref):
                self.report_linear_mentions(cur.base, defer_kw, seen, depth)
                return
            if isinstance(cur, hir.HIndex):
                self.report_linear_mentions(cur.index, defer_kw, seen, depth)
                cur = cur.base
                continue
            if isinstance(cur, hir.HField):
                cur = cur.base
                continue
            self.report_linear_mentions(cur, defer_kw, seen, depth)
            return

    def report_linear_mention(self, h: hir.HExpr, defer_kw: Span) -> None:
        what = f"a linear value of type `{h.ty}`"
        if isinstance(h, hir.HLocalRef):
            what = f"the linear value `{h.local.name}`"
        elif hir.is_place(h) and place_root_value(h) is None:
            what = f"the linear value `{path_str(h)}`"  # `h.inner`, `(*p).t`
        self.error("L010", f"`defer` block mentions {what}", h.span,
                   label="linear value used in a deferred block",
                   secondary=[Label(defer_kw, "in this `defer`")],
                   help="a `defer` block may only mention free values (spec 4.6); consume linear values "
                        "explicitly on every path instead (decisions D-081)")

    def report_dropped_mentions(self, h: hir.HExpr) -> None:
        """L010 for an expression a constant fold drops from the HIR inside a
        `defer` body (`ts.len` of a linear array names `ts`, D-082): the
        walk over the finished body would not see it."""
        if self.defer_depth > 0 and len(self.defer_kws) > 0:
            self.report_linear_mentions(h, self.defer_kws[len(self.defer_kws) - 1], set(), self.defer_depth)

    def check_loop(self, e: ast.Loop, expected: T.Type | None) -> hir.HExpr:
        node = hir.HLoop(T.NEVER, e.span, None, kw_span(e.span, 4))  # type: ignore[arg-type]
        exp = expected
        if exp is not None and (is_void(exp) or is_err(exp) or is_never(exp)):
            exp = None
        ctx = LoopCtx(node, True, exp, len(self.block_defers))
        self.loops.append(ctx)
        body = self.check_block(e.body, T.VOID)
        self.loops.pop()
        node.body = body
        if not ctx.has_break:
            node.ty = T.NEVER
        elif ctx.expected is not None:
            node.ty = ctx.expected
        elif ctx.break_ty is not None:
            node.ty = ctx.break_ty
        elif ctx.break_err:
            node.ty = ERR
        else:
            node.ty = T.NEVER
        return node

    def defer_exit_error(self, what: str, span: Span) -> None:
        """T024: ``what`` would leave the `defer` block being checked
        (decisions D-081)."""
        self.error("T024", f"{what} cannot leave a `defer` block", span,
                   label="jumps out of the deferred block",
                   help="a deferred block runs while its scope is being left, so it must run to its end; "
                        "move the early exit out of the `defer` (decisions D-081)")

    def leaves_comptime(self) -> bool:
        """True if a `break`/`continue` here would target a loop outside the
        comptime region being checked (T024, D-137)."""
        return self.ct_floor is not None and len(self.loops) > 0 and len(self.loops) == self.ct_loop_base

    def leaves_defer(self) -> bool:
        """True if a `break`/`continue` here would target a loop outside the
        `defer` block being checked."""
        return self.defer_depth > 0 and len(self.loops) > 0 and len(self.loops) == self.defer_loop_base

    def check_nested_defer_jump(self, what: str, ctx: LoopCtx, span: Span) -> None:
        """T025 (decisions D-082): inside a `defer` body, a `break` /
        `continue` may not leave a block that has a pending `defer`.  Such
        a nested deferred block runs only at the normal end of its block, so
        each copy of the outer deferred block contains one copy of it and
        the lowered code stays proportional to the source."""
        if self.defer_depth == 0:
            return
        pending: Span | None = None
        i = len(self.block_defers) - 1
        while i >= ctx.block_base:
            if self.block_defers[i] is not None:
                pending = self.block_defers[i]
                break
            i -= 1
        if pending is None:
            return
        self.error("T025", f"{what} cannot run a nested `defer` inside a `defer` block", span,
                   label="this jump would run the nested deferred block",
                   secondary=[Label(pending, "this `defer` is pending here")],
                   help="inside a deferred block, a nested `defer` may only run at the normal end of its "
                        "block, since every jump would copy it again (decisions D-082); run that code "
                        "explicitly before the jump, or move the loop into a function and call it from "
                        "the `defer`")

    def in_while_cond(self, what: str, span: Span) -> bool:
        """T029 (decisions D-112): a `break` / `continue` in a `while`
        condition, outside any loop of its own."""
        if self.while_cond_base < 0 or len(self.loops) != self.while_cond_base:
            return False
        effect = "it cannot leave this `while`"
        if len(self.loops) > 0:
            effect = "it would leave the enclosing loop, not this `while`"
        self.error("T029", f"{what} in the condition of a `while` loop", span,
                   label="in the `while` condition",
                   help=f"the condition is evaluated outside the loop body, so {effect}; test inside a "
                        "`loop` instead: `let c = cond ?? break`, then `if not c { break }` (decisions D-112)")
        return True

    def check_break(self, e: ast.Break) -> hir.HExpr:
        if self.in_while_cond("`break`", kw_span(e.span, 5)):
            if e.value is not None:
                self.expr_infer(e.value)
            return self.err_expr(e.span)
        if self.leaves_defer():
            self.defer_exit_error("`break`", e.span)
            if e.value is not None:
                self.expr_infer(e.value)
            return self.err_expr(e.span)
        if self.leaves_comptime():
            self.comptime_exit_error("`break`", kw_span(e.span, 5))
            if e.value is not None:
                self.expr_infer(e.value)
            return self.err_expr(e.span)
        if len(self.loops) == 0:
            self.error("T011", "`break` outside of a loop", e.span, label="not inside a loop")
            if e.value is not None:
                self.expr_infer(e.value)
            return self.err_expr(e.span)
        ctx = self.loops[len(self.loops) - 1]
        self.check_nested_defer_jump("`break`", ctx, kw_span(e.span, 5))
        value: hir.HExpr | None = None
        if e.value is not None:
            if not ctx.is_loop:
                self.error("T001", "`break` with a value is only allowed inside `loop`", e.span,
                           label="`while` and `for` loops have type `void`", help="use `loop` (decisions D-024)")
                self.expr_infer(e.value)
            else:
                target = ctx.expected
                if target is None:
                    target = ctx.break_ty
                if target is not None:
                    value = self.expr_to(e.value, target)
                else:
                    value = self.expr_infer(e.value)
                    if not is_never(value.ty) and not is_err(value.ty):
                        ctx.break_ty = value.ty
                    elif is_err(value.ty):
                        ctx.break_err = True  # the loop's type is unknown (no cascade)
        elif ctx.is_loop:
            target = ctx.expected
            if target is None:
                target = ctx.break_ty
            if target is None:
                ctx.break_ty = T.VOID
            elif not is_void(target) and not is_err(target):
                self.error("T001", f"`break` without a value in a `loop` of type `{target}`", e.span,
                           label=f"expected a value of type `{target}`")
        if value is None or not always_diverges(value):
            # `break return 1` never reaches the loop's exit (D-063).
            ctx.has_break = True
        return hir.HBreak(T.NEVER, e.span, value, ctx.node)  # type: ignore[arg-type]

    def check_continue(self, e: ast.Continue) -> hir.HExpr:
        if self.in_while_cond("`continue`", e.span):
            return self.err_expr(e.span)
        if self.leaves_defer():
            self.defer_exit_error("`continue`", e.span)
            return self.err_expr(e.span)
        if self.leaves_comptime():
            self.comptime_exit_error("`continue`", e.span)
            return self.err_expr(e.span)
        if len(self.loops) == 0:
            self.error("T011", "`continue` outside of a loop", e.span, label="not inside a loop")
            return self.err_expr(e.span)
        ctx = self.loops[len(self.loops) - 1]
        self.check_nested_defer_jump("`continue`", ctx, e.span)
        return hir.HContinue(T.NEVER, e.span, ctx.node)  # type: ignore[arg-type]

    def check_return(self, e: ast.Return) -> hir.HExpr:
        if self.ct_floor is not None or self.hfn is None:
            self.comptime_exit_error("`return`", kw_span(e.span, 6))
            if e.value is not None:
                self.expr_infer(e.value)
            return self.err_expr(e.span)
        ret = self.hfn.ret
        if self.defer_depth > 0:
            self.defer_exit_error("`return`", kw_span(e.span, 6))
            if e.value is not None:
                self.expr_to(e.value, ret)
            return self.err_expr(e.span)
        if e.value is None:
            if not is_void(ret) and not is_err(ret):
                help = None
                if e.value_on_next_line:
                    help = ("the value of `return` must start on the same line as `return`; the next "
                            "line is a separate statement (decisions D-038)")
                self.error("T001", f"`return` without a value in a function returning `{ret}`", e.span,
                           label=f"expected a value of type `{ret}`", help=help)
            return hir.HReturn(T.NEVER, e.span, None)
        v = self.expr_to(e.value, ret)
        self.mark_result(v)
        return hir.HReturn(T.NEVER, e.span, v)

    # -- statements ----------------------------------------------------------

    def check_stmt(self, s: ast.Stmt) -> list[hir.HStmt]:
        if isinstance(s, ast.Let):
            return [self.check_let(s)]
        if isinstance(s, ast.Var):
            return [self.check_var(s)]
        if isinstance(s, ast.Assign):
            return self.check_assign(s)
        if isinstance(s, ast.ExprStmt):
            if self.is_blocklike(s.expr):
                h = self.check_expr(s.expr, T.VOID)
            else:
                h = self.check_expr(s.expr, None)
            h = self.use_value(h)
            h = self.materialize(h, None)
            return [hir.HExprStmt(s.span, h)]
        if isinstance(s, ast.ConstStmt):
            if s.decl.value is None:
                return []  # parser recovery only
            init = unparen(s.decl.value)
            if (isinstance(init, ast.StructType) or isinstance(init, ast.EnumType)
                    or isinstance(init, ast.InterfaceType)) and self.in_comptime():
                # In comptime code (a type constructor's body) a local
                # `const X = struct { .. }` is an immutable comptime local
                # like `let X = struct { .. }`: a new type each evaluation
                # (decisions D-145, D-146, D-153).
                if not R.check_item_name(s.decl.name, s.decl.name_span, self.diags):
                    return []
                let = ast.Let(span=s.span, pattern=ast.BindPat(span=s.decl.name_span, name=s.decl.name,
                                                               hygiene=s.decl.hygiene),
                              ty=s.decl.ty, value=s.decl.value)
                return [self.check_let(let)]
            self.check_local_const(s.decl)
            return []
        if isinstance(s, ast.Defer):
            return [self.check_defer(s)]
        self.error("T015", f"`{type(s).__name__}` statements are not supported yet", s.span)
        return []

    def check_local_const(self, decl: ast.ConstDecl) -> None:
        if not R.check_item_name(decl.name, decl.name_span, self.diags):
            return
        key = R.hkey(decl.name, decl.hygiene)  # hygienic like a binding (D-185)
        assert decl.value is not None
        init = unparen(decl.value)
        if isinstance(init, ast.StructType) or isinstance(init, ast.EnumType) or isinstance(init, ast.InterfaceType):
            what = "struct"
            if isinstance(init, ast.EnumType):
                what = "enum"
            elif isinstance(init, ast.InterfaceType):
                what = "interface"
            self.error("T015", f"{what} types in run-time code must be declared at module level (or in a struct "
                       "body)", init.span, label="in run-time code",
                       help=f"declare it with a module-level `const`, or make it in comptime code: a type "
                            f"constructor's body (`fn F(comptime T: type) type {{ const X = {what} {{ .. }} .. }}`) "
                            "or a `comptime` block (decisions D-145, D-153)")
            self.scope.define(key, R.ConstValue("error", ERR))
            return
        if self.c.is_type_like(init, self.owner, self.scope):
            t = self.c.eval_type_inner(init, self.owner, self.scope)  # an interface too (phase 4g)
            if is_err(t):
                self.scope.define(key, R.ConstValue("error", ERR))
            else:
                self.scope.define(key, R.ConstValue("type", T.TYPE, type_value=t))
            return
        self.scope.define(key, self.const_value(decl, decl.name))

    def let_init(self, value: ast.Expr, ann: T.Type | None, hint: T.Type | None) -> hir.HExpr:
        if ann is not None:
            return self.expr_to(value, ann)
        init = self.check_expr(value, hint)
        init = self.use_value_as(init, hint)
        if hint is not None:
            return self.coerce(init, hint)
        init = self.materialize(init, None)
        if is_never(init.ty):
            # decisions D-027: a diverging initializer binds a void local.
            init = hir.HCoerce(T.VOID, init.span, init, "never")
        return init

    def check_let(self, s: ast.Let) -> hir.HStmt:
        if has_or_pattern(s.pattern):
            self.error("T015", "`|` patterns in `let` are not supported yet", s.pattern.span,
                       label="not supported yet", help="use `match` (decisions D-068)")
            self.expr_infer(s.value)
            self.bind_error_names(s.pattern)
            return hir.HLet(s.span, hir.HPatWild(s.pattern.span, ERR), self.err_expr(s.value.span))
        ann: T.Type | None = None
        if s.ty is not None:
            ann = self.runtime_type(self.eval_type(s.ty), s.ty.span, "a `let` binding")
        hint: T.Type | None = None
        if isinstance(s.pattern, ast.StructPat) and ann is None:
            pt = self.eval_type(s.pattern.path)
            if isinstance(pt, T.StructType):
                hint = pt
            else:
                if not is_err(pt):
                    self.error("T009", f"`{pt}` is not a struct type", s.pattern.path.span,
                               label="not a struct")
                init = self.expr_infer(s.value)
                self.bind_error_names(s.pattern)
                return hir.HLet(s.span, hir.HPatWild(s.pattern.span, ERR), init)
        if ann is None and hint is None and (isinstance(s.pattern, (ast.TuplePat, ast.EnumPat))
                                             or self.is_variant_name_pat(s.pattern)):
            init = self.check_expr(s.value, None)
            init = self.use_value(init)
            if is_never(init.ty):
                # `let (a, b) = return 1`: `never` coerces to a tuple of the
                # pattern's shape whose bindings are `never` (spec 3, D-063);
                # `let E.V(x) = return 1` to the enum (D-077).
                pty = self.never_pattern_type(s.pattern)
                pat = self.check_pattern(s.pattern, pty)
                self.check_irrefutable(s.pattern, pat, pty)
                return hir.HLet(s.span, pat, hir.HCoerce(pty, init.span, init, "never"))
            init = self.materialize(init, None)
        else:
            init = self.let_init(s.value, ann, hint)
        ty = init.ty
        if ann is not None:
            ty = ann
        else:
            ty = self.runtime_type(ty, s.value.span, "a `let` binding")
        pat = self.check_pattern(s.pattern, ty)
        self.check_irrefutable(s.pattern, pat, ty)
        if isinstance(pat, hir.HPatBind) and isinstance(init, hir.HTypeExpr):
            self.type_expr_locals[pat.local] = init  # a constructor may return it (D-146)
        return hir.HLet(s.span, pat, init)

    def sets_checkable(self, ty: T.Type, span: Span) -> bool:
        """The inferred error sets in ``ty`` are known, so patterns over it
        can be checked (D-124): False after T031 for one still being
        inferred, and -- silently -- for one whose function had errors (it
        may miss variants, so exhaustiveness would cascade; the program is
        rejected anyway)."""
        sets: list[T.EnumType] = []
        T.collect_error_sets(ty, sets, set())
        ok = True
        for s in sets:
            if not self.c.ensure_error_set(s, span, False):
                ok = False
            elif s.error_set is not None and s.error_set.has_error:
                ok = False
        return ok

    def check_irrefutable(self, p: ast.Pattern, pat: hir.HPattern, ty: T.Type, what: str = "`let`") -> None:
        """T016 if the `let` (or `for`) pattern ``pat`` misses a value of
        ``ty`` (D-068)."""
        if (not is_err(ty) and not pattern_has_error(pat) and not isinstance(pat, hir.HPatBind)
                and self.sets_checkable(ty, p.span)):
            missing = PM.missing_pattern([pat], ty)
            if missing is not None:
                self.error("T016", f"refutable pattern in {what}: `{missing}` is not covered", p.span,
                           label=f"{what} patterns must match every value",
                           help="use `match` to handle the other cases (decisions D-068)")

    def never_pattern_type(self, p: ast.Pattern) -> T.Type:
        """The type a diverging initializer takes for the pattern ``p``: a
        tuple of the pattern's shape, a struct pattern's struct, a variant
        pattern's enum (``E.V(..)``; for ``Some``/``None``/``Ok``/``Err`` an
        option / result whose payload has the shape of the sub-pattern and
        whose unknown other side is `void`, so that ``let Some(a) = return
        1`` is still refutable, D-077), else `never`."""
        if isinstance(p, ast.TuplePat):
            elems: list[T.Type] = []
            for sub in p.elems:
                elems.append(self.never_pattern_type(sub))
            return T.TupleType(tuple(elems))
        if isinstance(p, ast.StructPat):
            st = self.type_path(p.path)  # reports nothing; check_pattern does
            if isinstance(st, T.StructType):
                return st
            return ERR
        if self.is_variant_name_pat(p):
            assert isinstance(p, ast.BindPat)
            return self.never_pattern_type(ast.EnumPat(span=p.span, path=ast.Name(span=p.span, ident=p.name),
                                                       sub=None))
        if isinstance(p, ast.EnumPat):
            path = unparen(p.path)
            if isinstance(path, ast.Field):
                et = self.type_path(path.base)  # reports nothing; check_pattern does
                if isinstance(et, T.EnumType):
                    return et
                return ERR
            if isinstance(path, ast.Name) and self.is_builtin_variant(path.ident):
                inner: T.Type = T.VOID
                if p.sub is not None:
                    inner = self.never_pattern_type(p.sub)
                kind = BUILTIN_VARIANTS[path.ident][0]
                k = BUILTIN_VARIANTS[path.ident][1]
                if kind == "Option":
                    return self.c.option_of(inner)
                if k == T.OK_VARIANT:
                    return self.c.result_of(inner, T.VOID)
                return self.c.result_of(T.VOID, inner)
        return T.NEVER

    def check_var(self, s: ast.Var) -> hir.HStmt:
        ann: T.Type | None = None
        if s.ty is not None:
            ann = self.runtime_type(self.eval_type(s.ty), s.ty.span, "a `var` binding")
        init = self.let_init(s.value, ann, None)
        if ann is None:
            # A `var` changes: without an annotation it holds the integer of
            # a `Range` initializer, not the `Range` (decisions D-120).
            init = self.decay(init)
        ty = init.ty
        if ann is not None:
            ty = ann
        else:
            ty = self.runtime_type(ty, s.value.span, "a `var` binding")
        R.check_definable_name(s.name, s.name_span, self.diags)
        local = self.new_local(s.name, ty, True, s.name_span)
        if s.name != "_":  # `var _ = e` binds no name (D-133)
            local.hygiene = s.hygiene
            self.scope.define(R.hkey(s.name, s.hygiene), local)
        return hir.HLet(s.span, hir.HPatBind(s.name_span, ty, local), init)

    # -- patterns (decisions D-015, D-059, D-068, D-069, D-070) ---------------

    def check_pattern(self, p: ast.Pattern, ty: T.Type) -> hir.HPattern:
        """A by-value (``let``) pattern of type ``ty``."""
        saved = self.begin_pattern(None)
        h = self.check_pat(p, ty, "value")
        self.end_pattern(saved)
        return h

    def begin_pattern(self, reuse: dict[str, hir.HLocal] | None) -> tuple:
        """Start checking one or-free pattern; ``reuse`` maps the names the
        first alternative of the same arm bound to its locals (a later
        alternative must bind exactly those, with the same types)."""
        saved = (self.pat_reuse, self.pat_bound)
        self.pat_reuse = reuse
        self.pat_bound = {}
        return saved

    def end_pattern(self, saved: tuple) -> dict[str, hir.HLocal]:
        bound = self.pat_bound
        self.pat_reuse = saved[0]
        self.pat_bound = saved[1]
        return bound

    def pattern_local(self, name: str, ty: T.Type, span: Span, hyg: int = 0) -> hir.HLocal:
        R.check_definable_name(name, span, self.diags)
        key = R.hkey(name, hyg)
        if key in self.pat_bound:
            self.error("T016", f"`{name}` is bound more than once in the same pattern", span,
                       label="bound again here")
            return self.new_local(name, ERR, False, span)
        local: hir.HLocal | None = None
        if self.pat_reuse is not None:
            prev = self.pat_reuse.get(key)
            if prev is None:
                self.error("T016", f"`{name}` is not bound in the first alternative of this `|` pattern", span,
                           label="not in every alternative",
                           help="every alternative of a `|` pattern must bind the same names (decisions D-068)")
            else:
                if not is_err(prev.ty) and not is_err(ty) and prev.ty != ty:
                    self.error("T016", f"`{name}` has type `{ty}` here but `{prev.ty}` in the first alternative",
                               span, label=f"`{ty}` here")
                local = prev
        if local is None:
            local = self.new_local(name, ty, False, span)
            local.hygiene = hyg
            self.scope.define(key, local)
        self.pat_bound[key] = local
        return local

    def binding_type(self, ty: T.Type, mode: str) -> T.Type:
        """The type of a binding of a part of type ``ty``: the part itself by
        value, a reference to it in a by-reference match (D-069)."""
        if is_err(ty):
            return ERR
        if mode == "ref":
            return T.RefType(ty, False)
        if mode == "mut":
            return T.RefType(ty, True)
        return ty

    def check_pat(self, p: ast.Pattern, ty: T.Type, mode: str) -> hir.HPattern:
        """Pattern ``p`` against values of ``ty``; ``mode`` is "value" (by
        value: ``let``, ``match x``) or "ref" / "mut" (``match &x``,
        ``match r``: bindings are references, D-069)."""
        if isinstance(p, ast.WildPat):
            return hir.HPatWild(p.span, ty)
        if isinstance(p, ast.BindPat):
            return self.check_bind_pat(p, ty, mode)
        if self.constrained_misuse(ty, "this pattern", p.span):
            # Only a binding or `_` matches a constrained parameter's value:
            # its shape is no member of the interface (phase 4g, D-196).
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if isinstance(p, ast.StructPat):
            return self.check_struct_pattern(p, ty, mode)
        if isinstance(p, ast.TuplePat):
            return self.check_tuple_pattern(p, ty, mode)
        if isinstance(p, ast.LitPat):
            return self.check_lit_pat(p, ty)
        if isinstance(p, ast.EnumPat):
            return self.check_enum_pat(p, ty, mode)
        what = "this pattern"
        if isinstance(p, ast.OrPat):
            what = "`|` patterns here"
        self.error("T015", f"feature not supported yet: {what}", p.span)
        self.bind_error_names(p)
        return hir.HPatWild(p.span, ERR)

    def check_bind_pat(self, p: ast.BindPat, ty: T.Type, mode: str) -> hir.HPattern:
        """A bare name: a constant or a built-in variant in scope is that
        constant / variant pattern (``MAX``, ``None``; D-040), anything else
        binds a new name.  A name that two on-demand imports supply, one of
        them a constant, is N012 (with either import alone it would be a
        constant pattern; D-109), and a failed single-item import is an
        erroneous pattern: neither silently binds."""
        name = p.name
        entry = scope_entry(self.scope, name, p.hygiene)
        const_v: R.ConstValue | None = None
        if isinstance(entry, R.ConstValue) and not entry.is_param:
            # (A comptime parameter's name binds a new local, as for any
            # parameter, D-144.)
            const_v = entry
        elif entry is None:
            if self.pattern_name_is_error(name, p.span):
                return hir.HPatWild(p.span, ERR)
            sym = self.c.lookup_name(name, None, p.hygiene)
            if isinstance(sym, R.ConstSymbol):
                const_v = self.c.eval_const(sym, p.span)
            elif sym is None and name in BUILTIN_VARIANTS:
                return self.check_variant_pat(p.span, None, "builtin", name, None, ty, mode, p.span)
        if const_v is not None:
            return self.const_pattern(const_v, name, p.span, ty)
        if (T.is_enum_like(ty) and isinstance(ty, T.EnumType) and ty.builtin == ""
                and ty.variant_index(name) is not None):
            self.error("T016", f"`{name}` would bind a new name, but `{ty}` has a variant `{name}`", p.span,
                       label="binds a new name",
                       help=f"write `.{name}` or `{ty}.{name}` to match the variant, or choose another name "
                            "for the binding (decisions D-068)")
            # An erroneous pattern: no exhaustiveness / reachability errors
            # follow from it (its catch-all would make later arms T023).
            local = self.pattern_local(name, ERR, p.span, p.hygiene)
            return hir.HPatBind(p.span, ERR, local)
        if mode == "mut" and self.pat_readonly is not None:
            owner = self.pat_readonly
            self.error("T006", f"cannot bind `{name}` as `&mut`: it is part of a field of the linear type "
                       f"`{owner}`, read-only outside its module", p.span,
                       label="would borrow the field mutably",
                       help=f"match through a shared reference (`match &x`) to read it; only the module that "
                            f"defines `{owner}` can change its fields, so call one of its `&mut self` methods "
                            "instead (decisions D-086)")
        local = self.pattern_local(name, self.binding_type(ty, mode), p.span, p.hygiene)
        return hir.HPatBind(p.span, ty, local)

    def pattern_name_is_error(self, name: str, span: Span | None) -> bool:
        """True if the bare pattern ``name`` (not a local) cannot bind: a
        failed single-item import (its error was reported), or a name two
        on-demand imports supply when one of them is a constant -- N012 at
        ``span`` (a probe passes None; D-109).  Ambiguous names that are
        all non-constants still bind, as with either import alone."""
        cands = R.lookup_unqualified(self.c.scope, name)
        if len(cands) == 1:
            return isinstance(cands[0], R.ErrorSymbol)
        if len(cands) < 2:
            return False
        has_const = False
        for c in cands:
            if isinstance(c, R.ConstSymbol):
                has_const = True
        if has_const and span is not None:
            self.c.report_ambiguous(name, cands, span)
        return has_const

    def const_pattern(self, v: R.ConstValue, name: str, span: Span, ty: T.Type) -> hir.HPattern:
        if v.kind == "error":
            return hir.HPatWild(span, ERR)
        if v.kind == "int" and v.ty is not None:
            lit_ty = v.ty
            if isinstance(lit_ty, T.RangeType):
                lit_ty = lit_ty.base  # a `Range` constant matches as its integer (D-120)
            return self.int_pattern(v.int_value, lit_ty, None, span, ty)
        if v.kind == "bool":
            return self.bool_pattern(v.bool_value, span, ty)
        if v.kind == "type":
            self.error("T016", f"`{name}` is a type, not a pattern", span, label="not a pattern")
        else:
            self.error("T016", f"the constant `{name}` cannot be a pattern", span, label="not a pattern",
                       help="only integer and bool constants can be patterns (decisions D-068)")
        return hir.HPatWild(span, ERR)

    def int_pattern(self, value: int, lit_ty: T.Type, char_lit: hir.HIntLit | None, span: Span,
                    ty: T.Type) -> hir.HPattern:
        if is_err(ty):
            return hir.HPatWild(span, ERR)
        if isinstance(ty, T.RangeType):
            # A `Range(T, lo, hi)` matches the literals of `T` in its bounds
            # (decisions D-120).
            if not is_comptime_int(lit_ty) and lit_ty != ty.base:
                self.error("T001", f"mismatched types: expected `{ty}`, found `{lit_ty}`", span,
                           label=f"expected `{ty}`")
                return hir.HPatWild(span, ERR)
            if not ty.contains(value):
                self.error("T004", f"integer {value} does not fit in `{ty}`", span,
                           label=f"out of range for `{ty}` ([{ty.lo}, {ty.hi}))")
                return hir.HPatWild(span, ERR)
            return hir.HPatLit(span, ty, value)
        if not isinstance(ty, T.IntType):
            self.error("T001", f"mismatched types: expected `{ty}`, found an integer pattern", span,
                       label=f"expected `{ty}`")
            return hir.HPatWild(span, ERR)
        if not is_comptime_int(lit_ty) and lit_ty != ty:
            help = None
            if char_lit is not None:
                help = char_lit_help(char_lit, ty)
            self.error("T001", f"mismatched types: expected `{ty}`, found `{lit_ty}`", span,
                       label=f"expected `{ty}`", help=help)
            return hir.HPatWild(span, ERR)
        if not ty.contains(value):
            self.error("T004", f"integer {value} does not fit in `{ty}`", span,
                       label=f"out of range for `{ty}` ({range_text(ty)})")
            return hir.HPatWild(span, ERR)
        return hir.HPatLit(span, ty, value)

    def bool_pattern(self, value: bool, span: Span, ty: T.Type) -> hir.HPattern:
        if is_err(ty):
            return hir.HPatWild(span, ERR)
        if not isinstance(ty, T.BoolType):
            self.error("T001", f"mismatched types: expected `{ty}`, found a `bool` pattern", span,
                       label=f"expected `{ty}`")
            return hir.HPatWild(span, ERR)
        v = 0
        if value:
            v = 1
        return hir.HPatLit(span, ty, v)

    def check_lit_pat(self, p: ast.LitPat, ty: T.Type) -> hir.HPattern:
        v = p.value
        if isinstance(v, ast.IntLit):
            lit_ty: T.Type = T.COMPTIME_INT
            if v.suffix is not None:
                if v.suffix not in T.INT_TYPES:
                    self.error("T016", f"`{v.suffix}` literals cannot be patterns", p.span,
                               label="not an integer pattern")
                    return hir.HPatWild(p.span, ERR)
                lit_ty = T.INT_TYPES[v.suffix]
            return self.int_pattern(v.value, lit_ty, None, p.span, ty)
        if isinstance(v, ast.CharLit):
            cty = T.U32
            if v.is_byte:
                cty = T.U8
            return self.int_pattern(v.value, cty, hir.HIntLit(cty, v.span, v.value, True), p.span, ty)
        if isinstance(v, ast.BoolLit):
            return self.bool_pattern(v.value, p.span, ty)
        if isinstance(v, ast.NullLit):
            if isinstance(ty, T.RawPtrType) and ty.nullable:
                return hir.HPatVariant(p.span, ty, T.NONE_VARIANT, None)
            if not is_err(ty):
                self.error("T001", f"mismatched types: expected `{ty}`, found `null`", p.span,
                           label=f"expected `{ty}`")
            return hir.HPatWild(p.span, ERR)
        if isinstance(v, ast.FloatLit):
            self.error("T016", "float literals cannot be patterns", p.span, label="not a pattern",
                       help="compare floats with `==` / `<` in an `if` (decisions D-068)")
            return hir.HPatWild(p.span, ERR)
        self.error("T015", "string literal patterns are not supported yet", p.span, label="not supported yet")
        return hir.HPatWild(p.span, ERR)

    def check_enum_pat(self, p: ast.EnumPat, ty: T.Type, mode: str) -> hir.HPattern:
        """``Some(x)``, ``Color.Red``, ``.Red``, ``Shape.Circle(r)``."""
        path = unparen(p.path)
        if isinstance(path, ast.DotName) and path.ident is not None:
            return self.check_variant_pat(p.span, None, "dot", path.ident, p.sub, ty, mode, path.span)
        if isinstance(path, ast.Name):
            if self.is_builtin_variant(path.ident):
                return self.check_variant_pat(p.span, None, "builtin", path.ident, p.sub, ty, mode, path.span)
            self.error("T016", f"`{path.ident}` is not an enum variant", path.span, label="not a variant",
                       help="write `Type.Variant(...)` or `.Variant(...)` (decisions D-068)")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if isinstance(path, ast.Field) and self.is_error_name(path):
            return self.check_error_name_pat(p, path, ty, mode)
        if isinstance(path, ast.Field):
            et = self.type_path(path.base)
            if et is None:
                isym = self.c.import_of(path.base, self.scope)
                if isym is not None:
                    return self.check_module_const_pat(p, path, isym, ty)
            if et is None or is_err(et):
                if et is None:
                    self.eval_type(path.base)  # reports N001 / N005
                self.bind_error_names(p)
                return hir.HPatWild(p.span, ERR)
            if not isinstance(et, T.EnumType):
                self.error("T016", f"`{et}` is not an enum type", path.base.span, label="not an enum")
                self.bind_error_names(p)
                return hir.HPatWild(p.span, ERR)
            return self.check_variant_pat(p.span, et, "path", path.name, p.sub, ty, mode, path.name_span)
        self.error("T016", "expected an enum variant", p.path.span, label="not a variant")
        self.bind_error_names(p)
        return hir.HPatWild(p.span, ERR)

    def check_module_const_pat(self, p: ast.EnumPat, path: ast.Field, isym: R.ImportSymbol,
                               ty: T.Type) -> hir.HPattern:
        """``util.MAX`` as a pattern: a constant of another module, like a
        bare constant name (D-040, D-068)."""
        msym = self.c.module_member(isym, path.name, path.name_span)
        text = source_text(path.span)
        if msym is None:
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if not isinstance(msym, R.ConstSymbol) or p.sub is not None:
            self.error("T016", f"`{text}` is not an enum variant or a constant", path.span, label="not a pattern",
                       help="write `Type.Variant(...)`, `.Variant(...)` or an integer / bool constant "
                            "(decisions D-068)")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        v = self.c.eval_const(msym, path.name_span)
        return self.const_pattern(v, text, p.span, ty)

    def check_variant_pat(self, span: Span, et: T.EnumType | None, how: str, name: str,
                          sub: ast.Pattern | None, ty: T.Type, mode: str, name_span: Span) -> hir.HPattern:
        """The pattern of variant ``name`` (``how``: "builtin" Some/None/Ok/Err,
        "dot" ``.Name`` of ``ty``, "path" ``et.Name``) against ``ty``."""
        if is_err(ty) or self.set_unknown(ty, span):
            if sub is not None:
                self.bind_error_names(sub)
            return hir.HPatWild(span, ERR)
        k: int | None = None
        if how == "builtin":
            kind = BUILTIN_VARIANTS[name][0]
            fits = (kind == "Option" and T.is_option(ty)) or (kind == "Result" and T.is_result(ty))
            if not fits:
                family = "?T"
                if kind == "Result":
                    family = "E!T"
                self.error("T001", f"mismatched types: expected `{ty}`, found the `{name}` pattern of `{family}`",
                           span, label=f"expected `{ty}`")
                if sub is not None:
                    self.bind_error_names(sub)
                return hir.HPatWild(span, ERR)
            k = BUILTIN_VARIANTS[name][1]
        elif how == "dot":
            if not T.is_enum_like(ty):
                self.error("T001", f"mismatched types: expected `{ty}`, found the variant pattern `.{name}`", span,
                           label=f"expected `{ty}`")
                if sub is not None:
                    self.bind_error_names(sub)
                return hir.HPatWild(span, ERR)
            k = T.variant_index_of(ty, name)
            if k is not None:
                self.c.check_variant_visible(ty, name, name_span)
        else:
            assert et is not None
            if et != ty:
                self.error("T001", f"mismatched types: expected `{ty}`, found a pattern of `{et}`", span,
                           label=f"expected `{ty}`")
                if sub is not None:
                    self.bind_error_names(sub)
                return hir.HPatWild(span, ERR)
            k = et.variant_index(name)
        if k is None:
            if not (isinstance(ty, T.EnumType) and ty.error_set is not None and ty.error_set.has_error):
                help = None
                if T.is_error_set(ty):
                    help = ("the variants of an inferred error set are the errors its function can return "
                            "(decisions D-124)")
                self.error("N004", f"no variant named `{name}` in `{ty}`", name_span, label="unknown variant",
                           help=help)
            if sub is not None:
                self.bind_error_names(sub)
            return hir.HPatWild(span, ERR)
        payload = T.variant_payload(ty, k)
        what = self.variant_display(ty, k)
        if payload is None and sub is not None:
            self.error("T016", f"variant `{what}` has no payload", sub.span, label="no payload to match",
                       help=f"write `{what}` without parentheses")
            self.bind_error_names(sub)
            return hir.HPatWild(span, ERR)
        if (mode == "value" and isinstance(ty, T.EnumType) and ty.builtin == "" and T.is_linear(ty)
                and not self.owns(ty)):
            self.error("L007", f"cannot destructure linear enum `{ty}` outside {self.owner_where(ty)}", span,
                       label="destructured here",
                       help=self.defining_module_help(ty, f"match `{ty}` by value")
                       + "; match on a reference (`match &x`) to inspect it (D-070)")
        sub_h: hir.HPattern | None = None
        if payload is not None:
            if sub is None:
                self.error("T016", f"variant `{what}` has a payload", span, label="payload pattern missing",
                           help=f"write `{what}(_)` to ignore it")
                sub_h = hir.HPatWild(span, ERR)
            else:
                sub_h = self.check_pat(sub, payload, mode)
        return hir.HPatVariant(span, ty, k, sub_h)

    def check_tuple_pattern(self, p: ast.TuplePat, ty: T.Type, mode: str = "value") -> hir.HPattern:
        """``let (a, b) = t`` (decisions D-059): the arity must match (T016)."""
        if is_err(ty):
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if not isinstance(ty, T.TupleType):
            self.error("T001", f"mismatched types: expected `{ty}`, found a tuple pattern", p.span,
                       label=f"expected `{ty}`")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        n = len(p.elems)
        m = len(ty.elems)
        if n != m:
            self.error("T016", f"tuple pattern has {n} element{'' if n == 1 else 's'}, but the value of type "
                       f"`{ty}` has {m}", p.span, label=f"expected {m} element{'' if m == 1 else 's'}")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        subs: list[hir.HPattern] = []
        i = 0
        for sp in p.elems:
            subs.append(self.check_pat(sp, ty.elems[i], mode))
            i += 1
        return hir.HPatTuple(p.span, ty, subs)

    def check_struct_pattern(self, p: ast.StructPat, ty: T.Type, mode: str = "value") -> hir.HPattern:
        st = self.eval_type(p.path)
        if is_err(st):
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if not isinstance(st, T.StructType):
            self.error("T009", f"`{st}` is not a struct type", p.path.span, label="not a struct")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if not is_err(ty) and ty != st:
            self.error("T001", f"mismatched types: expected `{ty}`, found struct pattern `{st}`", p.span,
                       label=f"expected `{ty}`")
            self.bind_error_names(p)
            return hir.HPatWild(p.span, ERR)
        if mode == "value" and T.is_linear(st) and not self.owns(st):
            self.error("L007", f"cannot destructure linear type `{st}` outside {self.owner_where(st)}",
                       p.span, label="destructured here",
                       help=self.defining_module_help(st, f"destructure `{st}`"))
        n = len(st.fields)
        fields: list[hir.HPattern | None] = []
        for _ in range(n):
            fields.append(None)
        saved_readonly = self.pat_readonly
        if mode == "mut" and self.foreign_linear_struct(st):
            self.pat_readonly = st  # its fields are read-only here (D-086)
        for fp in p.fields:
            idx = st.field_index(fp.name)
            if idx is None:
                self.error("N003", f"no field `{fp.name}` on type `{st}`", fp.name_span, label="unknown field")
                self.bind_error_names(fp.pattern)
                continue
            if not self.c.field_visible(st, idx):
                self.c.report_private_field(st, idx, fp.name_span)
            if fields[idx] is not None:
                self.error("T016", f"field `{fp.name}` appears more than once in the pattern", fp.name_span,
                           label="duplicate field")
                self.bind_error_names(fp.pattern)
                continue
            fields[idx] = self.check_pat(fp.pattern, st.fields[idx].ty, mode)
        self.pat_readonly = saved_readonly
        out: list[hir.HPattern] = []
        for i in range(n):
            fpat = fields[i]
            if fpat is None:
                fpat = hir.HPatWild(p.span, st.fields[i].ty)  # omitted field = `_` (D-015)
            out.append(fpat)
        return hir.HPatStruct(p.span, st, st, out)

    def bind_error_names(self, p: ast.Pattern) -> None:
        """Bind the names of a rejected pattern with type ERR so that later uses
        do not cascade into N001."""
        if isinstance(p, ast.BindPat):
            key = R.hkey(p.name, p.hygiene)
            if (self.scope.lookup(key) is None and self.c.lookup_name(p.name, None, p.hygiene) is None
                    and p.name in BUILTIN_VARIANTS):
                return
            if self.scope.lookup(key) is None and isinstance(self.c.lookup_name(p.name, None, p.hygiene),
                                                             R.ConstSymbol):
                return
            if self.scope.lookup(key) is None and self.pattern_name_is_error(p.name, None):
                return
            self.scope.define(key, self.new_local(p.name, ERR, False, p.span))
        elif isinstance(p, ast.StructPat):
            for fp in p.fields:
                self.bind_error_names(fp.pattern)
        elif isinstance(p, ast.TuplePat):
            for sub in p.elems:
                self.bind_error_names(sub)
        elif isinstance(p, ast.EnumPat):
            if p.sub is not None:
                self.bind_error_names(p.sub)
        elif isinstance(p, ast.OrPat):
            if len(p.alts) > 0:
                self.bind_error_names(p.alts[0])

    # -- match and `?` (decisions D-068..D-071) -------------------------------

    def check_match(self, e: ast.Match, expected: T.Type | None, alt_opt: T.Type | None = None) -> hir.HExpr:
        """``alt_opt``: as for ``check_block`` -- if an arm is a ``?T``, the
        `match` is one and its ``T`` arms are wrapped in ``Some``."""
        match_span = kw_span(e.span, 5)
        scrut = self.check_expr(e.scrutinee, None)
        if not is_err(scrut.ty) and not is_never(scrut.ty):
            scrut = self.materialize(scrut, None)
        if is_err(scrut.ty) or is_never(scrut.ty):
            for arm in e.arms:
                saved_scope = self.scope
                self.scope = R.LocalScope(saved_scope)
                self.bind_error_names(arm.pattern)
                # Against the expected type: `Ok(v)` arms report no T018.
                self.check_arm_body(arm.body, expected)
                self.scope = saved_scope
            if is_never(scrut.ty):
                return scrut  # the scrutinee diverges, so does the match (D-063)
            return self.err_expr(e.span)
        mode = "value"
        matched = scrut
        mty = scrut.ty
        if isinstance(mty, T.RefType):
            # Matching through a reference binds references (D-069).
            mut = True
            cur = scrut
            while isinstance(cur.ty, T.RefType):
                if not cur.ty.mut:
                    mut = False
                cur = hir.HDeref(cur.ty.pointee, cur.span, cur)
            if mut and hir.is_place(scrut):
                reason = self.unique_reason(scrut)
                if reason is not None:
                    self.error("T006", f"cannot match mutably through `{path_str(scrut)}`", scrut.span,
                               label=reason, help=self.mutability_help(cur))
            matched = cur
            mty = cur.ty
            mode = "ref"
            if mut:
                mode = "mut"
        arms: list[hir.HMatchArm] = []
        alts_all: list[hir.HPattern] = []
        arm_pats: list[list[hir.HPattern]] = []
        pat_spans: list[Span] = []
        found: T.Type | None = None  # the type of the first typed, non-never arm (no expected type)
        arm_err = False  # an arm before `found` had an error: the type may be unknown
        # Arms whose value is an untyped constant (`None => 0`) take the type
        # of the first typed arm after them too (decisions D-068).
        pending: list[int] = []
        for arm in e.arms:
            saved_scope = self.scope
            self.scope = R.LocalScope(saved_scope)
            alts = expand_or(arm.pattern, MAX_ALTERNATIVES)
            hpats: list[hir.HPattern] = []
            if len(alts) > MAX_ALTERNATIVES:
                self.error("T015", f"this pattern has more than {MAX_ALTERNATIVES} alternatives", arm.pattern.span,
                           label="too many `|` alternatives")
                self.bind_error_names(arm.pattern)
                hpats.append(hir.HPatWild(arm.pattern.span, ERR))
            else:
                reuse: dict[str, hir.HLocal] | None = None
                for alt in alts:
                    saved = self.begin_pattern(reuse)
                    hp = self.check_pat(alt, mty, mode)
                    bound = self.end_pattern(saved)
                    if reuse is None:
                        reuse = bound
                    else:
                        for name in reuse:
                            if name not in bound:
                                self.error("T016", f"`{name}` is not bound in this alternative", alt.span,
                                           label=f"`{name}` missing",
                                           help="every alternative of a `|` pattern must bind the same names "
                                                "(decisions D-068)")
                    hpats.append(hp)
            if expected is None and found is None:
                body = self.check_expr(arm.body, None)
                body = self.use_value(body)
                if is_comptime_int(body.ty) or is_comptime_float(body.ty) or is_null(body.ty):
                    pending.append(len(arms))
                elif not is_never(body.ty) and not is_err(body.ty):
                    found = body.ty
                elif is_err(body.ty):
                    arm_err = True
            else:
                target = expected
                if target is None and found is not None and not is_void(found):
                    target = found  # (a `void` first arm: the others must be `void` too)
                body = self.check_arm_body(arm.body, target, alt_opt)
                if (expected is None and found is not None and is_void(found)
                        and not (is_void(body.ty) or is_never(body.ty) or is_err(body.ty))):
                    self.error("T001", f"`match` arms have incompatible types: `void` and `{body.ty}`", body.span,
                               label="expected `void`")
            self.scope = saved_scope
            arms.append(hir.HMatchArm(hpats, body, arm.span))
            arm_pats.append(hpats)
            pat_spans.append(arm.pattern.span)
            for hp in hpats:
                alts_all.append(hp)
        if len(pending) > 0:
            if found is None:
                found = self.materialize(arms[pending[0]].body, None).ty
            if not is_err(found):
                for idx in pending:
                    arms[idx].body = self.coerce(arms[idx].body, found)
        ty: T.Type = T.NEVER
        all_never = True
        for a in arms:
            if not is_never(a.body.ty):
                all_never = False
        if expected is not None and not all_never:
            ty = expected
            if alt_opt is not None and self.any_arm_is(arms, alt_opt):
                for a in arms:
                    a.body = self.alt_some(a.body, alt_opt)
                ty = alt_opt
        elif found is not None:
            ty = found
        elif arm_err:
            ty = ERR  # no cascade from an arm whose type is unknown
        self.check_exhaustive(arm_pats, pat_spans, mty, match_span)
        if mode == "value" and hir.is_place(scrut) and not T.is_copyable(mty):
            moves = False
            for p in alts_all:
                if not isinstance(p, hir.HPatWild):
                    moves = True
            if moves:
                self.check_move_out(scrut, True)
        ref_mode = ""
        if mode != "value":
            ref_mode = mode
        return hir.HMatch(ty, e.span, matched, arms, match_span, ref_mode)

    def check_exhaustive(self, arm_pats: list[list[hir.HPattern]], pat_spans: list[Span], ty: T.Type,
                         match_span: Span) -> None:
        """T023 for unreachable alternatives, T022 if the alternatives miss a
        value (with a witness pattern; decisions D-068, D-073).  ``arm_pats``
        holds each arm's or-free alternatives, ``pat_spans`` each arm's
        pattern.  An arm none of whose alternatives is reachable is one T023
        at its pattern; otherwise each unreachable alternative is one T023,
        once per source position (the expansions of `|` inside a tuple share
        the tuple's span, D-074)."""
        if is_err(ty) or not self.sets_checkable(ty, match_span):
            return
        alts: list[hir.HPattern] = []
        for ps in arm_pats:
            for p in ps:
                if pattern_has_error(p):
                    return
                alts.append(p)
        dead: list[bool] = []
        for _ in alts:
            dead.append(False)
        for i in PM.unreachable_alternatives(alts, ty):
            dead[i] = True
        base = 0
        ai = 0
        while ai < len(arm_pats):
            ps = arm_pats[ai]
            n_dead = 0
            k = 0
            while k < len(ps):
                if dead[base + k]:
                    n_dead += 1
                k += 1
            spans: list[Span] = []
            if n_dead > 0 and n_dead == len(ps):
                spans.append(pat_spans[ai])
            else:
                k = 0
                while k < len(ps):
                    if dead[base + k] and ps[k].span not in spans:
                        spans.append(ps[k].span)
                    k += 1
            for sp in spans:
                self.error("T023", "unreachable `match` arm: the arms before it match every value it matches",
                           sp, label="unreachable pattern",
                           help="remove it, or move it before the arm that covers it (decisions D-068)")
            base += len(ps)
            ai += 1
        missing = PM.missing_pattern(alts, ty)
        if missing is not None:
            self.error("T022", f"`match` is not exhaustive: pattern `{missing}` is not covered", match_span,
                       label=f"pattern `{missing}` not covered",
                       help=f"add an arm for `{missing}`, or a `_` arm (decisions D-068)")

    def check_arm_body(self, body: ast.Expr, target: T.Type | None, alt_opt: T.Type | None = None) -> hir.HExpr:
        """A match arm's value: like an `if` branch (D-024: an arm of a
        `void` match discards its value).  ``alt_opt``: as for
        ``check_block``, an arm of exactly that ``?T`` is kept."""
        if target is not None and is_void(target):
            if self.is_blocklike(body):
                h = self.check_expr(body, T.VOID)
            else:
                h = self.check_expr(body, None)
            h = self.use_value(h)
            h = self.materialize(h, None)
            if is_void(h.ty) or is_never(h.ty) or is_err(h.ty):
                return h
            return hir.HBlock(T.VOID, h.span, [hir.HExprStmt(h.span, h)], None, h.span, False)
        if alt_opt is not None and target is not None:
            h = self.check_alt(body, target, alt_opt)
        else:
            h = self.check_expr(body, target)
        h = self.use_value_as(h, target)
        if is_never(h.ty):
            return h
        if alt_opt is not None and h.ty == alt_opt:
            return h
        if target is not None:
            return self.coerce(h, target)
        return self.materialize(h, None)

    def check_try(self, operand: ast.Expr, q_span: Span, span: Span) -> hir.HExpr:
        """``e?`` / ``try e`` (spec 5.1): ``match e { Ok(v) => v, Err(x) =>
        return Err(x) }`` (``Some`` / ``None`` for `?T`), checked like that
        `return` at the ``?`` (spec 4.7; decisions D-071)."""
        if self.ct_floor is not None or self.hfn is None:
            # It would return from the function around a comptime region
            # (or from no function at all, in a constant): T024 (D-137).
            what = "the `?` operator"
            if source_text(q_span) == "try":
                what = "`try`"
            self.comptime_exit_error(what, q_span)
            self.expr_infer(operand)
            return self.err_expr(span)
        if self.defer_depth > 0:
            what = "the `?` operator"
            if source_text(q_span) == "try":
                what = "`try`"
            self.defer_exit_error(what, q_span)
            self.expr_infer(operand)
            return self.err_expr(span)
        inner = unparen(operand)
        if isinstance(inner, ast.Call):
            # `g()?` needs nothing of g's error set yet (D-124).
            self.pending_call = inner
        v = self.check_expr(operand, None)
        if is_err(v.ty):
            return self.err_expr(span)
        if is_never(v.ty):
            return v
        v = self.materialize(v, None)
        if is_err(v.ty):
            return self.err_expr(span)
        vt = v.ty
        ret = self.hfn.ret
        if self.constrained_misuse(vt, "`?`", q_span):
            return self.err_expr(span)  # phase 4g (D-196)
        if self.precheck and is_opaque(vt):
            return self.opaque_try(v, q_span, span)
        widen = False
        if T.is_result(vt):
            assert isinstance(vt, T.EnumType)
            ok_t = vt.args[0]
            err_t = vt.args[1]
            own = self.own_error_set()
            if own is not None and err_t is not own:
                if not is_error_enum(err_t):
                    self.error("T001", f"`?` cannot propagate the error `{err_t}` of `{vt}` into the inferred "
                               f"error set of `{self.hfn.name}`", q_span, label="not an error enum",
                               help="an inferred error set is a union of error enums (spec 5.1): wrap the error in "
                                    "a variant of an enum, or name the error type in the return type "
                                    "(decisions D-124)")
                    return self.err_expr(span)
                widen = True
            elif not is_err(ret) and not (T.is_result(ret) and isinstance(ret, T.EnumType) and ret.args[1] == err_t):
                short = short_type_name(err_t)
                if instance_error_set(err_t):
                    # An instance's set (`parse(u8).Error`) cannot be
                    # written as a type (decisions D-153).
                    help = (f"declare `{self.hfn.name}` with `!U` to infer a set that widens `{short}`, or convert "
                            "the error with `map_err` (an instance's inferred error set cannot be named; "
                            "decisions D-124, D-153)")
                elif T.is_result(ret) and isinstance(ret, T.EnumType):
                    help = (f"an explicit error type takes only its own errors: return `{short}!U`, declare "
                            f"`{self.hfn.name}` with `!U` to infer a set that widens `{short}`, or convert the "
                            "error with `map_err` (decisions D-124)")
                else:
                    help = (f"the function must return `{short}!U`, or `!U` to infer its error set "
                            "(decisions D-071, D-124)")
                self.error("T001", f"`?` propagates the error `{err_t}` of `{vt}`, but `{self.hfn.name}` returns "
                           f"`{ret}`", q_span, label="error cannot be returned here", help=help)
                return self.err_expr(span)
            some_k = T.OK_VARIANT
            fail_k = T.ERR_VARIANT
            fail_t: T.Type | None = err_t
        elif T.is_option(vt):
            if not is_err(ret) and not T.is_option(ret):
                self.error("T001", f"`?` on `{vt}` returns `None`, but `{self.hfn.name}` returns `{ret}`", q_span,
                           label="`None` cannot be returned here",
                           help="`?` on a `?T` value needs a function that returns `?U` (decisions D-071)")
                return self.err_expr(span)
            some_k = T.SOME_VARIANT
            fail_k = T.NONE_VARIANT
            fail_t = None
            ok_pt = T.variant_payload(vt, T.SOME_VARIANT)
            assert ok_pt is not None
            ok_t = ok_pt
        else:
            self.error("T007", f"the `?` operator needs a `E!T` or `?T` value, found `{vt}`", q_span,
                       label=f"`{vt}` is not an error union or optional")
            return self.err_expr(span)
        if hir.is_place(v) and not T.is_copyable(vt):
            self.check_move_out(v, True)
        ok_local = self.new_local("$ok", ok_t, False, q_span)
        ok_pat = hir.HPatVariant(q_span, vt, some_k, hir.HPatBind(q_span, ok_t, ok_local))
        arms = [hir.HMatchArm([ok_pat], hir.HLocalRef(ok_t, q_span, ok_local), q_span)]
        if fail_t is not None:
            err_local = self.new_local("$err", fail_t, False, q_span)
            fail_pat = hir.HPatVariant(q_span, vt, fail_k, hir.HPatBind(q_span, fail_t, err_local))
            err_val: hir.HExpr = hir.HLocalRef(fail_t, q_span, err_local)
            if widen:
                own_set = self.own_error_set()
                assert own_set is not None
                err_val = self.widen_error(err_val, own_set)
            ret_val: hir.HExpr = hir.HMakeEnum(ret, q_span, T.ERR_VARIANT, err_val)
        else:
            fail_pat = hir.HPatVariant(q_span, vt, fail_k, None)
            if isinstance(ret, T.RawPtrType):
                ret_val = hir.HNullLit(ret, q_span)
            else:
                ret_val = hir.HMakeEnum(ret, q_span, T.NONE_VARIANT, None)
        arms.append(hir.HMatchArm([fail_pat], hir.HReturn(T.NEVER, q_span, ret_val), q_span))
        return hir.HMatch(ok_t, span, v, arms, q_span, "")

    def opaque_try(self, v: hir.HExpr, q_span: Span, span: Span) -> hir.HExpr:
        """``x?`` on a value of a type parameter in the generic pre-check
        (decisions D-148): like the real operator, it consumes ``x`` (matched
        by value) and may return from the function, checked like that
        ``return`` (spec 4.7): ``{ let $try = x; if ? { return ? } else {
        $try } }``, with ``?`` opaque values and an untyped result."""
        assert self.hfn is not None
        if hir.is_place(v) and not T.is_copyable(v.ty):
            self.check_move_out(v, True)
        local = self.new_local("$try", T.ANY_FREE, False, q_span)
        taken = hir.HOpaque(T.ANY_FREE, q_span, [], [v], None)
        let = hir.HLet(q_span, hir.HPatBind(q_span, T.ANY_FREE, local), taken)
        ret_val = hir.HOpaque(self.hfn.ret, q_span, [], [], None)
        then = hir.HBlock(T.NEVER, q_span, [], hir.HReturn(T.NEVER, q_span, ret_val), q_span)
        els = hir.HBlock(T.ANY_FREE, q_span, [], hir.HLocalRef(T.ANY_FREE, q_span, local), q_span)
        cond = hir.HOpaque(T.BOOL, q_span, [], [], None)
        branch = hir.HIf(T.ANY_FREE, span, cond, then, els, q_span)
        return hir.HBlock(T.ANY_FREE, span, [let], branch, q_span)

    def opaque_coalesce(self, e: ast.Binary, v: hir.HExpr, op_span: Span) -> hir.HExpr:
        """``x ?? alt`` on a value of a type parameter in the generic
        pre-check (decisions D-148): like the real operator, it consumes
        ``x`` and evaluates ``alt`` only on one path, so a linear value
        ``alt`` consumes there only is L003 at the ``??``: ``{ let $some =
        x; if ? { $some } else { alt } }`` with an untyped result."""
        if hir.is_place(v) and not T.is_copyable(v.ty):
            self.check_move_out(v, True)
        local = self.new_local("$some", T.ANY_FREE, False, op_span)
        taken = hir.HOpaque(T.ANY_FREE, op_span, [], [v], None)
        let = hir.HLet(op_span, hir.HPatBind(op_span, T.ANY_FREE, local), taken)
        alt = self.check_expr(e.rhs, None)
        if is_err(alt.ty):
            return self.err_expr(e.span)
        alt = self.use_value(alt)
        alt = self.materialize(alt, None)
        if is_err(alt.ty):
            return self.err_expr(e.span)
        alt_ty: T.Type = T.NEVER
        if not is_never(alt.ty):
            alt = hir.HOpaque(T.ANY_FREE, e.rhs.span, [], [alt], None)
            alt_ty = T.ANY_FREE
        then = hir.HBlock(T.ANY_FREE, op_span, [], hir.HLocalRef(T.ANY_FREE, op_span, local), op_span)
        els = hir.HBlock(alt_ty, e.rhs.span, [], alt, e.rhs.span)
        cond = hir.HOpaque(T.BOOL, op_span, [], [], None)
        branch = hir.HIf(T.ANY_FREE, e.span, cond, then, els, op_span)
        return hir.HBlock(T.ANY_FREE, e.span, [let], branch, op_span)

    def check_coalesce(self, e: ast.Binary, op_span: Span, expected: T.Type | None) -> hir.HExpr:
        """``opt ?? alt`` (spec 5.1; decisions D-111): ``match opt { Some(v)
        => v, None => alt }`` with ``match_span`` = the ``??`` token, so the
        right-hand side runs only when ``opt`` is ``None`` and a value it
        consumes on that path only is L003 at the ``??``.  Both operands are
        typed without the ``??``'s own expected type, so annotating a
        binding never changes what ``??`` computes.  With ``opt: ?T`` the
        right-hand side is checked like a ``T`` (``check_alt``), except that
        a tail of exactly type ``?T`` -- a value, or a block / `if` / `match`
        tail -- makes it a ``?T``, and so do the option constructors when
        ``T`` is not an option: a ``?T`` alternative makes the result ``?T``
        (``a ?? b ?? c`` chains; the ``Some`` arm rebuilds ``Some(v)``), a
        diverging one (``?? return e``, ``?? break``) makes it ``T``,
        anything else is coerced to ``T``.  ``opt`` is matched by value: a
        non-copyable payload is moved out, consuming it.  T028 for an
        ``E!T`` or any other non-option left operand."""
        if self.untyped_coalesce_lhs(e):
            self.check_unreached_alt(e.rhs)
            return self.err_expr(e.span)
        v = self.check_expr(e.lhs, None)
        if is_never(v.ty):
            # The left operand diverges, so does the `??` (D-063); the
            # right-hand side is never evaluated, only checked.
            self.check_unreached_alt(e.rhs)
            return v
        if not is_err(v.ty):
            v = self.materialize(v, None)
        if is_err(v.ty):
            self.check_unreached_alt(e.rhs)
            return self.err_expr(e.span)
        vt = v.ty
        if self.constrained_misuse(vt, "`??`", op_span):
            self.check_unreached_alt(e.rhs)
            return self.err_expr(e.span)  # phase 4g (D-196)
        if self.precheck and is_opaque(vt):
            return self.opaque_coalesce(e, v, op_span)
        if not T.is_option(vt):
            self.report_coalesce_operand(v, op_span)
            self.check_unreached_alt(e.rhs)
            return self.err_expr(e.span)
        payload = T.variant_payload(vt, T.SOME_VARIANT)
        assert payload is not None
        saved_rhs = self.coalesce_rhs
        self.coalesce_rhs = e.rhs
        if is_void(payload) or is_never(payload):
            alt = self.check_expr(e.rhs, payload)
        else:
            alt = self.check_alt(e.rhs, payload, vt)
        self.coalesce_rhs = saved_rhs
        if is_err(alt.ty):
            return self.err_expr(e.span)
        alt = self.use_value_as(alt, payload)
        ty = payload
        if is_never(alt.ty):
            pass
        elif alt.ty == vt:
            ty = vt  # a `?T` alternative: the result is `?T` (chains)
        elif self.coerces_to(alt, payload):
            alt = self.coerce(alt, payload)
        else:
            self.report_coalesce_alt(e, alt, vt, payload)
            return self.err_expr(e.span)
        if hir.is_place(v) and not T.is_copyable(vt):
            self.check_move_out(v, True)
        some_local = self.new_local("$some", payload, False, op_span)
        some_pat = hir.HPatVariant(op_span, vt, T.SOME_VARIANT, hir.HPatBind(op_span, payload, some_local))
        some_val: hir.HExpr = hir.HLocalRef(payload, op_span, some_local)
        if ty == vt:
            some_val = self.variant_value(vt, T.SOME_VARIANT, some_val, op_span)
        none_pat = hir.HPatVariant(op_span, vt, T.NONE_VARIANT, None)
        arms = [hir.HMatchArm([some_pat], some_val, op_span), hir.HMatchArm([none_pat], alt, e.rhs.span)]
        result = hir.HMatch(ty, e.span, v, arms, op_span, "")
        if self.defaulted_literal_mismatch(e, result, expected):
            return self.err_expr(e.span)
        return result

    def check_alt(self, e: ast.Expr, payload: T.Type, opt: T.Type) -> hir.HExpr:
        """The right-hand side of a ``??`` on ``opt`` = ``?payload``, or a
        tail of it (decisions D-111): through parentheses, blocks (``unsafe``
        too), `if`/`else` branches and `match` arms, each tail is checked
        against ``payload``, and a tail of exactly type ``opt`` is kept as
        it is (the block / `if` / `match` is then an ``opt``, its other
        tails wrapped in ``Some``).  When ``payload`` is not an option, an
        option constructor (``is_option_ctor``) is checked as an
        ``opt``.  The result is not coerced: it is an ``opt``, ``never``,
        an error, or a value the caller coerces to ``payload``."""
        inner = unparen(e)
        if isinstance(inner, ast.Block) and not inner.is_comptime and (
                len(inner.stmts) > 0 or inner.tail is not None or inner.is_unsafe):
            return self.check_block(inner, payload, opt)
        if isinstance(inner, ast.If) and inner.is_comptime:
            # Only the taken branch exists (D-155): it is the alternative's
            # tail, so it may be a `T` or a `?T` (D-111, D-161).
            return self.check_comptime_if(inner, payload, opt)
        if isinstance(inner, ast.If) and inner.else_ is not None:
            return self.check_if(inner, payload, opt)
        if isinstance(inner, ast.Match):
            return self.check_match(inner, payload, opt)
        if not T.is_option(payload) and self.is_option_ctor(inner, payload, opt):
            h = self.check_expr(inner, opt)
            if is_null(h.ty):
                return self.coerce(h, opt)  # `null` is the `None` of a `?*T` (D-067)
            return h
        return self.check_expr(e, payload)

    def is_option_ctor(self, e: ast.Expr, payload: T.Type, opt: T.Type) -> bool:
        """An option constructor in a ``??`` alternative on ``opt`` (whose
        ``payload`` is not an option): ``None`` / ``Some(..)`` naming the
        built-in variant, ``.None`` / ``.Some(..)`` unless ``payload`` is an
        enum with a variant of that name, and ``null`` for a ``?*T``
        (D-067)."""
        if isinstance(e, ast.NullLit):
            return isinstance(opt, T.RawPtrType)
        if isinstance(e, ast.Call):
            e = unparen(e.callee)
        if isinstance(e, ast.DotName):
            if e.elems is not None or (e.ident != "Some" and e.ident != "None"):
                return False
            return not (T.is_enum_like(payload) and T.variant_index_of(payload, e.ident) is not None)
        if not isinstance(e, ast.Name) or (e.ident != "Some" and e.ident != "None"):
            return False
        return self.is_builtin_variant(e.ident)

    def alt_some(self, h: hir.HExpr, opt: T.Type) -> hir.HExpr:
        """A ``T`` tail of a ``??`` alternative that is a ``?T`` (``opt``):
        ``Some(h)`` (spec 3.4); ``?T``, ``never`` and failed tails stay."""
        if h.ty == opt or is_never(h.ty) or is_err(h.ty):
            return h
        if isinstance(h, hir.HBlock):
            return self.alt_some_block(h, opt)
        if not self.coerces_to(h, opt):
            return h  # a tail whose mismatch with `T` was reported
        return self.coerce(h, opt)

    def alt_some_block(self, b: hir.HBlock, opt: T.Type) -> hir.HBlock:
        """``alt_some`` of a block: its tail is wrapped (``{ s; Some(t) }``)."""
        if b.ty == opt or is_never(b.ty) or is_err(b.ty):
            return b
        if b.tail is not None:
            if self.coerces_to(b.tail, opt):  # (else its mismatch was reported)
                b.tail = self.coerce(b.tail, opt)
            b.ty = opt
            return b
        return hir.HBlock(opt, b.span, [], self.coerce(b, opt), b.end_span, False)

    def any_arm_is(self, arms: list[hir.HMatchArm], ty: T.Type) -> bool:
        for a in arms:
            if a.body.ty == ty:
                return True
        return False

    def untyped_coalesce_lhs(self, e: ast.Binary) -> bool:
        """T018 for a left operand of ``??`` that takes its type from an
        expected type it never has (``None``, ``null``, ``.V``, ``.V(x)``;
        decisions D-111).  As the unparenthesized right-hand side of
        another ``??`` it is there only by right-associativity, so the
        help shows the grouping: ``a ?? None ?? d`` is ``a ?? (None ??
        d)``."""
        lhs = unparen(e.lhs)
        args: list[ast.Expr] | None = None
        head = lhs
        if isinstance(lhs, ast.Call):
            head = unparen(lhs.callee)
            args = lhs.args
        shown = ""
        msg = ""
        example = ""
        if isinstance(head, ast.DotName) and head.ident is not None and head.elems is None:
            shown = "." + head.ident
            if args is not None:
                shown = shown + "(...)"
            msg = f"cannot infer the enum type of `{shown}`"
            example = f"write `Type.{head.ident}`"
        elif isinstance(lhs, ast.NullLit):
            shown = "null"
            msg = "cannot infer the type of `null`"
            example = "give it a type first, e.g. `let p: ?*u8 = null`"
        elif isinstance(lhs, ast.Name) and lhs.ident == "None" and self.is_builtin_variant("None"):
            shown = "None"
            msg = "cannot infer the type of `None`"
            example = "give it a type first, e.g. `let o: ?i32 = None`"
        else:
            return False
        self.infer_args(args)
        if self.coalesce_rhs is e:
            help = (f"`??` is right-associative (spec 2), so `a ?? {shown} ?? d` is `a ?? ({shown} ?? d)`; "
                    f"to default the result of `a ?? {shown}`, write `(a ?? {shown}) ?? d` (decisions D-111)")
        else:
            help = (f"the left operand of `??` is typed on its own, without an expected type; {example} "
                    "(decisions D-067, D-111)")
        self.error("T018", msg, lhs.span, label="type unknown", help=help)
        return True

    def report_coalesce_alt(self, e: ast.Binary, alt: hir.HExpr, vt: T.Type, payload: T.Type) -> None:
        """T001: the right-hand side of a ``??`` on ``vt`` is neither a
        ``payload``, a ``vt`` nor ``never`` (decisions D-111).  The ``??``
        then has no type, so its uses report nothing more."""
        rhs = e.rhs
        if isinstance(rhs, ast.Binary) and (rhs.op in CMP_OPS or rhs.op == "and" or rhs.op == "or"):
            op = rhs.op
            self.error("T001", f"mismatched types: expected `{payload}`, found `{alt.ty}`", alt.span,
                       label=f"expected `{payload}`",
                       help=f"`??` binds looser than `{op}` (spec 2, level 12), so `a ?? b {op} c` is "
                            f"`a ?? (b {op} c)`; to use the result of `??`, write `(a ?? b) {op} c` "
                            "(decisions D-111)")
            return
        if T.is_option(alt.ty):
            self.error("T001", f"mismatched types: expected `{payload}`, found `{alt.ty}`", alt.span,
                       label=f"expected `{payload}`",
                       help=f"the right-hand side of `??` on a `{vt}` is a `{payload}`, a `{vt}` (the result "
                            "is then an option too), or leaves with `return`, `break` or `continue` (spec 5.1; "
                            "decisions D-111)")
            return
        self.coerce(alt, payload)  # the usual T001, with its help

    def defaulted_literal_mismatch(self, e: ast.Binary, result: hir.HExpr, expected: T.Type | None) -> bool:
        """T001 with a help when ``Some(1) ?? d`` does not fit the expected
        type only because the left operand is typed on its own, so its
        literal defaulted to ``i32`` / ``f64`` (decisions D-003, D-111)."""
        if expected is None or is_err(expected) or is_void(expected) or is_never(expected):
            return False
        lhs = unparen(e.lhs)
        if not isinstance(lhs, ast.Call) or len(lhs.args) != 1:
            return False
        callee = unparen(lhs.callee)
        if not isinstance(callee, ast.Name) or callee.ident != "Some" or not self.is_builtin_variant("Some"):
            return False
        lit = unparen(lhs.args[0])
        if isinstance(lit, ast.Unary) and lit.op == "-":
            lit = unparen(lit.operand)
        if not ((isinstance(lit, ast.IntLit) or isinstance(lit, ast.FloatLit)) and lit.suffix is None):
            return False
        if self.coerces_to(result, expected):
            return False
        lit_ty = T.I32
        if isinstance(lit, ast.FloatLit):
            lit_ty = T.F64
        fix = "give the option its type first (`let o: ?u8 = Some(1)`) or suffix the literal (`Some(1u8)`)"
        if isinstance(expected, T.IntType) or isinstance(expected, T.FloatType):
            fix = (f"give the option its type first (`let o: ?{expected} = ...`) or suffix the literal "
                   f"(`{source_text(lhs.args[0].span)}{expected}`)")
        self.error("T001", f"mismatched types: expected `{expected}`, found `{result.ty}`", e.span,
                   label=f"expected `{expected}`",
                   secondary=[Label(lhs.args[0].span, f"this literal is an `{lit_ty}`")],
                   help="the left operand of `??` is typed on its own, without an expected type, so its "
                        f"untyped literal defaults to `{lit_ty}` (decisions D-003, D-111); {fix}")
        return True

    def check_unreached_alt(self, alt: ast.Expr) -> None:
        """The right-hand side of a `??` whose left operand failed or
        diverges: checked for its own errors only.  Its type is unknown, so
        an untyped `None` / `Some(x)` / `.V` is not a T018 cascade (only the
        arguments are checked)."""
        if self.is_untyped_variant(alt):
            inner = unparen(alt)
            if isinstance(inner, ast.Call):
                self.infer_args(inner.args)
            return
        self.use_value(self.check_expr(alt, None))

    def report_coalesce_operand(self, v: hir.HExpr, op_span: Span) -> None:
        """T028: the left operand of `??` is not a `?T` (decisions D-111)."""
        vt = v.ty
        sec = [Label(v.span, f"this is `{vt}`")]
        if T.is_result(vt):
            self.error("T028", f"`??` needs an option `?T` on its left, found the error union `{vt}`", op_span,
                       label="`??` would discard the error", secondary=sec,
                       help="errors may carry linear payloads (spec 4.7), so `??` never drops one: propagate it "
                            "with `?` or handle it with `match` (`Ok(v) => v, Err(e) => ...`) (decisions D-111)")
            return
        help = "`opt ?? alt` unwraps a `?T`: the payload of `Some`, else `alt` (spec 5.1; decisions D-111)"
        if isinstance(vt, T.RefType) and T.is_option(vt.pointee):
            help = ("`??` takes the option by value: dereference a copyable one (`*r ?? alt`), or match "
                    "through the reference (`match r { Some(x) => ..., None => ... }`) (decisions D-069, D-111)")
        self.error("T028", f"`??` needs an option `?T` on its left, found `{vt}`", op_span,
                   label=f"`{vt}` is not an option", secondary=sec, help=help)

    # -- pipelines (spec 2 "Pipelines"; decisions D-133) --------------------

    def check_pipeline(self, e: ast.Binary, op_span: Span, expected: T.Type | None) -> hir.HExpr:
        """``lhs |> rhs``: ``lhs`` is evaluated once, into the hidden local
        ``_`` (``hir.HLocal.topic``), then ``rhs`` with each ``_`` referring
        to it; the value is ``rhs``'s.  The HIR is the block ``{ let _ =
        lhs; rhs }`` whose ``end_span`` is the ``|>`` token, so linearity,
        borrows, ranges and ``?`` see an ordinary local that goes out of
        scope there (L001 / B003 at the ``|>``).  ``lhs`` is bound like a
        call argument: a copyable value is copied, a linear one moved (L007,
        L011 as for any move), and a place holding a ``&mut`` reborrowed
        (D-006), so ``r |> f(_)`` is ``f(r)``.  A literal ``lhs`` (integer,
        float, bool constant) needs no local where ``_`` is read: each such
        ``_`` is a copy of it, so ``200 |> f(_)`` passes ``200`` to a ``u8``
        parameter and pipelines work in constants; a borrow ``&_`` / ``&mut
        _`` makes the hidden local after all (``literal_topic_place``), so
        the topic stays one immutable value (D-134).  ``rhs`` is checked
        like a block's tail with the pipeline's expected type, and the
        pipeline is a value, never a place.  ``rhs`` must use ``_`` (T033);
        ``_`` refers to the nearest pipeline whose right-hand side contains
        it (``a |> (_ |> g(_))``: the first ``_`` is ``a``)."""
        topic = TopicCtx(op_span, source_text(e.lhs.span), e.hygiene)
        topic.lhs_span = e.lhs.span
        topic.defer_depth = self.defer_depth
        v = self.check_expr(e.lhs, None)
        stmts: list[hir.HStmt] = []
        failed = is_err(v.ty) or is_never(v.ty)
        if failed:
            pass  # `_` is an error expression: the rhs is only checked
        elif is_literal_topic(v):
            topic.literal = v
            self.c.literal_topics.append((op_span, v))
        else:
            v = self.pipe_operand(v)
            if is_err(v.ty):
                failed = True
            else:
                local = self.new_local("_", v.ty, False, e.lhs.span)
                local.topic = True
                topic.local = local
                self.topic_depth[local] = self.defer_depth
                stmts.append(hir.HLet(e.lhs.span, hir.HPatBind(e.lhs.span, v.ty, local), v))
        errors_before = self.diags.error_count()
        self.topics.append(topic)
        h = self.check_expr(e.rhs, expected)
        self.topics.pop()
        if topic.uses == 0 and self.diags.error_count() == errors_before:
            self.report_unused_topic(e, op_span)
            return self.err_expr(e.span)
        if failed:
            if is_never(v.ty):
                return v  # the left operand diverges, so does the pipeline (D-063)
            return self.err_expr(e.span)
        if topic.literal is not None:
            if topic.local is None and not hir.is_place(h):
                return h  # every `_` was the literal itself: the pipeline is `rhs`
            if topic.local is not None and topic.init is not None:
                # A borrow of `_` made the hidden local (D-134).
                stmts.append(hir.HLet(e.lhs.span, hir.HPatBind(e.lhs.span, topic.local.ty, topic.local),
                                      topic.init))
            # `0 |> xs[_]` is a place: as a block, the pipeline is its value.
        # The block's tail, exactly as `check_block` checks one.
        h = self.use_value_as(h, expected)
        ty = h.ty
        if is_err(h.ty):
            return self.err_expr(e.span)
        if is_never(h.ty):
            ty = T.NEVER
        elif expected is not None:
            h = self.coerce(h, expected)
            ty = expected
        else:
            h = self.materialize(h, None)
            ty = h.ty
        return hir.HBlock(ty, e.span, stmts, h, op_span, False)

    def pipe_operand(self, v: hir.HExpr) -> hir.HExpr:
        """The value a pipeline binds its topic to (decisions D-133): like a
        call argument, a place holding a ``&mut`` is reborrowed (``&mut
        *r``, D-006; it needs unique access, T006 as for an argument, D-014),
        anything else is used by value (copied, or moved out: L007 / L011);
        a ``comptime_int`` becomes an ``i32`` (D-003)."""
        vt = v.ty
        if hir.is_place(v) and isinstance(vt, T.RefType) and vt.mut:
            reason = self.unique_reason(v)
            if reason is not None:
                self.error("T006", f"cannot reborrow `{path_str(v)}` for this pipeline", v.span,
                           label=reason, help=self.mutability_help(hir.HDeref(vt.pointee, v.span, v)))
            return hir.HAddrOf(vt, v.span, hir.HDeref(vt.pointee, v.span, v), True)
        v = self.use_value(v)
        return self.materialize(v, None)

    def topic_of(self, hyg: int) -> "TopicCtx | None":
        """The nearest enclosing pipeline whose ``|>`` has the hygiene
        context ``hyg`` (phase 4f, decisions D-185): a macro's own ``|>``
        is invisible to the caller's ``_`` and the other way round."""
        k = self.topic_index(hyg)
        if k < 0:
            return None
        return self.topics[k]

    def topic_index(self, hyg: int) -> int:
        k = len(self.topics) - 1
        while k >= 0:
            if self.topics[k].hygiene == hyg:
                return k
            k -= 1
        return -1

    def topic_ref(self, span: Span, hyg: int = 0) -> hir.HExpr:
        """``_`` in an expression (spec 2 "Pipelines"; decisions D-133): the
        topic of the nearest enclosing pipeline of its hygiene context (a
        macro's ``|>`` and the caller's are apart, D-185) -- its hidden
        local, or a copy of its literal.  ``_`` never names a binding.  In a
        closure body inside a right-hand side it is T035 (captures are
        explicit, spec 3.3); anywhere else T034."""
        k = self.topic_index(hyg)
        if k >= 0:
            t = self.topics[k]
            t.uses += 1
            if t.literal is not None:
                return copy_literal(t.literal, span)  # also when a borrow made the local (D-134)
            if t.local is not None:
                if self.ct_floor is not None and k < self.ct_topic_base:
                    # The pipeline is outside the comptime region (a type or
                    # constant in its right-hand side): `_` is known only when
                    # it runs (D-134, D-139).
                    self.error("C008", "`_` is a run-time value here; it is not known at compile time", span,
                               label="not known at compile time",
                               secondary=[Label(t.op_span, "the pipeline whose value `_` is")],
                               help="a type or constant can use `_` only when the left operand is a literal "
                                    "or constant (decisions D-134, D-139)")
                    return self.err_expr(span)
                return hir.HLocalRef(t.local.ty, span, t.local)
            return self.err_expr(span)
        if self.closure_topic is not None and self.closure_topic.hygiene == hyg:
            t = self.closure_topic
            t.uses += 1
            self.error("T035", "`_` cannot be used inside a closure in the right-hand side of a pipeline", span,
                       label="the pipeline's value is not captured by this closure",
                       secondary=[Label(t.op_span, "the pipeline whose value `_` would be")],
                       help=self.topic_capture_help(t))
            return self.err_expr(span)
        self.error("T034", "`_` is not a value outside the right-hand side of a pipeline", span,
                   label="`_` is not a variable",
                   help="`_` is the value of a pipeline in its right-hand side, as in `x |> f(_)` (spec 2 "
                        "\"Pipelines\"); elsewhere it only discards a value (`_ = expr`) or matches anything "
                        "in a pattern (decisions D-133)")
        return self.err_expr(span)

    def literal_topic_place(self, t: TopicCtx, span: Span, hint: T.Type | None) -> hir.HExpr:
        """The literal topic ``t`` at a ``_`` that is borrowed (``&_``,
        ``&mut _``; decisions D-134): the pipeline's hidden local, made on
        the first borrow and bound to the literal (typed by ``hint``, the
        pointee the borrow is expected to have, else as ``let`` types it,
        D-003), so the topic stays one immutable value: ``&mut _`` is T006
        and ``&_`` lives until the ``|>`` (B003 if it escapes), as for any
        other left operand.  Reading ``_`` still copies the literal."""
        t.uses += 1
        if t.local is None:
            assert t.literal is not None
            init = self.materialize(copy_literal(t.literal, span), hint)
            if is_err(init.ty):
                return self.err_expr(span)
            if is_literal_topic(init):
                init = copy_literal(init, t.lhs_span)
            local = self.new_local("_", init.ty, False, t.lhs_span)
            local.topic = True
            self.topic_depth[local] = t.defer_depth
            t.local = local
            t.init = init
        return hir.HLocalRef(t.local.ty, span, t.local)

    def enclosing_topic(self) -> TopicCtx | None:
        """The topic a `_` here would refer to, seen from a closure written
        here: the innermost pipeline's, else the one around this closure."""
        if len(self.topics) > 0:
            return self.topics[len(self.topics) - 1]
        return self.closure_topic

    def topic_capture_help(self, t: TopicCtx) -> str:
        """T035's help: bind the piped value with `let` and capture it."""
        lhs = t.lhs_text
        if "\n" in lhs or len(lhs) > 40:
            lhs = "..."
        return (f"a closure sees only its explicit captures (spec 3.3): bind the value first, `let v = {lhs}`, "
                "and capture it, `fn |v| ...` (decisions D-133)")

    def report_topic_capture(self, span: Span) -> None:
        """``fn |_| ...``: `_` is never a variable; inside a right-hand side
        the topic cannot be captured either (T035), elsewhere T034."""
        t = self.enclosing_topic()
        if t is None:
            self.error("T034", "`_` is not a variable, so it cannot be captured", span,
                       label="not a variable",
                       help="`_` is the value of a pipeline in its right-hand side (spec 2 \"Pipelines\"); "
                            "a closure captures local variables by name (decisions D-091, D-133)")
            return
        t.uses += 1
        self.error("T035", "the value `_` of a pipeline cannot be captured by a closure", span,
                   label="`_` is not a variable",
                   secondary=[Label(t.op_span, "the pipeline whose value `_` is")],
                   help=self.topic_capture_help(t))

    def report_unused_topic(self, e: ast.Binary, op_span: Span) -> None:
        """T033: the right-hand side of ``e`` has no ``_``, so the piped value
        would be dropped (or silently ignored)."""
        rhs = unparen(e.rhs)
        help = ("write `_` where the value goes, e.g. `x |> f(_)` or `x |> f(a, _)`: `|>` never passes the "
                "value as an argument by itself (no currying, spec 1; decisions D-133)")
        text = source_text(rhs.span)
        short = "\n" not in text and len(text) <= 40
        if (isinstance(rhs, ast.Name) or isinstance(rhs, ast.Field)) and short:
            help = (f"to call `{text}` with the value, write `|> {text}(_)` (no currying, spec 1; "
                    "decisions D-133)")
        elif isinstance(rhs, ast.Call) and short:
            callee = source_text(rhs.callee.span)
            args = "_"
            if len(rhs.args) > 0:
                args = "_, ..."
            help = (f"write `_` where the value goes, e.g. `|> {callee}({args})`: `|>` never passes the value "
                    "as an argument by itself (no currying, spec 1; decisions D-133)")
        self.error("T033", "the right-hand side of this `|>` does not use `_`", op_span,
                   label="the piped value would be dropped",
                   secondary=[Label(e.rhs.span, "no `_` in here")], help=help)

    def check_assign(self, s: ast.Assign) -> list[hir.HStmt]:
        tgt = s.target
        if isinstance(tgt, ast.Name) and tgt.ident == "_":
            # `_ = expr` is an explicit discard (D-040, spec 9.6): the value is
            # dropped like an expression statement's (L006 if linear).
            if s.op != "=":
                if len(self.topics) > 0:
                    # In a pipeline's right-hand side `_` is its value, which
                    # is immutable; `_ = e` stays the discard (D-133).
                    self.topics[len(self.topics) - 1].uses += 1
                    self.error("T005", f"cannot assign to `_`: `_ {s.op} ...` would change the value of a pipeline",
                               tgt.span, label="`_` is the value of a pipeline, which is immutable",
                               help="bind the value with `var v = ...` to change it, or pipe a mutable borrow "
                                    "(`&mut v |> ...`) and assign through it (`*_ += 1`) (decisions D-133)")
                else:
                    self.error("T005", f"`_` is not a place: `_ {s.op} ...` cannot assign to it", tgt.span,
                               label="`_` only discards a value", help="write `_ = expr` to discard a value")
                self.expr_infer(s.value)
                return []
            h = self.check_expr(s.value, None)
            h = self.use_value(h)
            h = self.materialize(h, None)
            return [hir.HExprStmt(s.span, h)]
        target = self.check_expr(s.target, None)
        if is_err(target.ty):
            self.expr_infer(s.value)
            return []
        if not hir.is_place(target):
            self.error("T005", "invalid left-hand side of assignment", s.target.span,
                       label="cannot assign to this expression")
            self.expr_infer(s.value)
            return []
        reason = self.place_mutability(target)
        if reason is not None:
            self.error("T005", f"cannot assign to `{path_str(target)}`", s.target.span, label=reason,
                       help=self.mutability_help(target))
        if s.op == "=":
            value = self.expr_to(s.value, target.ty)
            if T.is_linear(target.ty) and place_through_deref(target):
                help = "linear values behind references cannot be replaced by assignment (decisions D-026)"
                if place_through_raw(target):
                    help = ("linear values behind pointers cannot be replaced by assignment (decisions D-026); to "
                            "move a value into memory the pointer owns that holds none, use `p.write(x)` "
                            "(decisions D-150)")
                self.error("L005", f"assignment through a reference would overwrite the linear value in "
                           f"`{path_str(target)}`", s.span, label="old value would be destroyed implicitly",
                           help=help)
            elif T.is_linear(target.ty) and reported_index_on_path(target):
                self.c.lowerable = False  # no such element: only the P005 (D-119)
            elif T.is_linear(target.ty) and runtime_index_on_path(target):
                self.error("L005", f"assignment to an element chosen at run time would overwrite the linear value "
                           f"in `{path_str(target)}`", s.span, label="old value would be destroyed implicitly",
                           help="which element is replaced is only known at run time, so its old value cannot be "
                                "consumed first; use a constant index (decisions D-119)")
            return [hir.HAssign(s.span, target, value)]
        if s.op not in COMPOUND_OPS:
            self.error("T015", f"assignment operator `{s.op}` is not supported", s.span)
            self.expr_infer(s.value)
            return []
        op = COMPOUND_OPS[s.op]
        if not simple_place(target):
            self.error("T015", f"`{s.op}` on a computed place is not supported yet", s.target.span,
                       help="assign the result explicitly: `p = p op v` (decisions D-025)")
            self.expr_infer(s.value)
            return []
        lhs = self.decay(self.use_value(clone_place(target)))
        hint = lhs.ty if (is_int(lhs.ty) or is_float(lhs.ty)) else None
        rhs = self.operand_value(s.value, hint)
        op_span = s.op_span if s.op_span is not None else s.span
        expect = target.ty
        if isinstance(expect, T.RangeType):
            expect = expect.base
        value = self.binary_op(op, lhs, rhs, s.span, op_span, expect, s)
        value = self.coerce(value, target.ty)
        return [hir.HAssign(s.span, target, value, compound=True)]


# ---------------------------------------------------------------------------
# Entry point


def check(module: ast.Module, scope: R.ModuleScope, diags: Diagnostics,
          embeds: EM.EmbedSession | None = None) -> hir.HProgram:
    """Check the program whose entry module is ``module`` (``scope`` from
    ``resolve.resolve``): every module of ``scope.graph``, or ``module``
    alone if the scope has no graph.  ``embeds``: the files ``@embed_file``
    reads (phase 4d, D-165; default: a fresh ``embed.EmbedSession``, so
    each file is read once per compilation)."""
    c = Checker(module, scope, diags, embeds)
    return c.run()
