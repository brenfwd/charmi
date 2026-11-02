"""Type reflection (spec 3.2; phase 4c, decisions D-154).

Pure functions over ``types.Type``: the members a type value answers at
compile time -- ``T.linear``, ``T.view``, ``T.size``, ``T.align``,
``T.name``, ``T.kind_of``, ``T.fields``, ``T.variants``, ``T.decls`` and
``T.has(name)`` -- and the four soft built-in types their values have
(``TypeKind``, ``Field``, ``Variant``, ``Decl``; a user declaration of the
same name wins, as for ``Range``).  Sema (``Checker.reflect``) decides
where a member applies, reports N004 / T018, and turns a result into HIR;
the comptime interpreter asks sema (``Checker.reflect_dynamic``) for a
type only known while comptime code runs (``hir.HReflect``).

Data model (decisions D-154):

* ``TypeKind`` is a free enum with one variant per ``types.py`` class
  (``TYPE_KIND_NAMES``); ``kind_name`` maps a type to it (``?*T`` is
  ``Pointer``, ``?T`` / ``E!T`` are ``Enum``, a closure is ``Struct``,
  ``Union`` is unused until unions land).
* ``Field { name: []u8, ty: type, offset: usize }``, ``Variant { name:
  []u8, payload: type, has_payload: bool, tag: usize }`` and ``Decl {
  name: []u8, is_fn: bool, is_method: bool }`` are comptime-only structs
  (every field ``pub``); the lists are frozen comptime values -- a ``[]T``
  slice over one read-only static array -- in declaration order, built once
  per type and visibility class (``StructType.reflect_cache`` /
  ``EnumType.reflect_cache``; ``Builtins.structural`` for tuples).
* A visibility class (``view``) is "all" (the defining module), "package"
  (a module of the same package directory) or "public": ``fields`` and
  ``decls`` list only what is visible from where the reflection is written
  (decisions D-086, D-104); ``size`` counts every field.

Names never contain a ``uid``: ``T.name`` is ``str(T)``, the spelling
diagnostics print, and every list keeps declaration order, so reflection
is deterministic (spec 8.6).
"""

from __future__ import annotations

from . import ast
from . import comptime as CT
from . import resolve as R
from . import types as T

# The reflection members of a type value (spec 3.2; ``view`` closes D-118's
# "left to phase 4").  ``has`` is called: ``T.has(name)``.  Phase 5a
# (decisions D-214) adds ``child`` (the element, target or base type) and
# the integer members ``MIN``, ``MAX``, ``BITS`` and ``signed``.
MEMBERS: tuple[str, ...] = ("linear", "view", "size", "align", "name", "kind_of", "fields", "variants", "decls",
                            "has", "child", "MIN", "MAX", "BITS", "signed", "copyable", "INF", "NAN", "EPSILON",
                            "MIN_POSITIVE", "lanes", "send", "sync", "result")

# The members spec 3.2 lists: what a parameter constrained by an interface
# has besides the interface's members (spec 3.5 "Constraints"; the phase 5a
# members depend on the type being an integer, a sequence or a reference,
# which no interface can require, so there they are C006 like any other
# undeclared member).
SPEC_MEMBERS: tuple[str, ...] = ("linear", "view", "size", "align", "name", "kind_of", "fields", "variants",
                                 "decls", "has")

# The members whose answer is about an integer type (phase 5a): of every
# integer type and of a `Range(T, lo, hi)`.
INT_MEMBERS: tuple[str, ...] = ("MIN", "MAX", "BITS", "signed")

# The members whose answer is about a float type (phase 5g, decisions
# D-267): of `f32` and `f64` only (`MAX` is shared with the integers).
FLOAT_MEMBERS: tuple[str, ...] = ("INF", "NAN", "EPSILON", "MAX", "MIN_POSITIVE")
FLOAT_ONLY_MEMBERS: tuple[str, ...] = ("INF", "NAN", "EPSILON", "MIN_POSITIVE")

# The members whose answer is about a vector type (phase 5.3, spec 3.6):
# ``T.lanes`` (``T.child`` is the lane type).
VECTOR_MEMBERS: tuple[str, ...] = ("lanes",)

# What each member gives (hovers, completion, messages).
MEMBER_TYPES: dict[str, str] = {
    "linear": "bool", "view": "bool", "size": "usize", "align": "usize", "name": "[]u8",
    "kind_of": "TypeKind", "fields": "[]Field", "variants": "[]Variant", "decls": "[]Decl", "has": "fn([]u8) bool",
    "child": "type", "MIN": "comptime_int", "MAX": "comptime_int", "BITS": "comptime_int", "signed": "bool",
    "copyable": "bool", "INF": "float", "NAN": "float", "EPSILON": "float", "MIN_POSITIVE": "float",
    "lanes": "usize", "send": "bool", "sync": "bool", "result": "type",
}

# One line per member for hovers and completion (phase 5a adds the docs of
# the members; the language server shows them).
MEMBER_DOCS: dict[str, str] = {
    "linear": "the type must be consumed exactly once (spec 3, 4)",
    "view": "the type holds a reference: a view type (spec 4.4)",
    "size": "the size in bytes",
    "align": "the alignment in bytes",
    "name": "the type's name as diagnostics print it",
    "kind_of": "which kind of type it is (`TypeKind`)",
    "fields": "the fields of a struct or tuple, in declaration order",
    "variants": "the variants of an enum, in declaration order",
    "decls": "the associated functions and constants",
    "has": "whether `T.name` or `x.name` resolves",
    "child": "the element of an array or slice, the target of a reference or raw pointer, the integer type of "
             "a `Range`, the lane type of a vector",
    "MIN": "the smallest value of an integer type (`lo` of a `Range`)",
    "MAX": "the largest value of an integer type (`hi - 1` of a `Range`)",
    "BITS": "the width of an integer type in bits",
    "signed": "whether an integer type is signed",
    "copyable": "whether a by-value use copies the value: free and holding no `&mut` (phase 5d)",
    "INF": "positive infinity of a float type (phase 5g)",
    "NAN": "a quiet NaN of a float type (phase 5g)",
    "EPSILON": "the gap between 1.0 and the next float of a float type (phase 5g)",
    "MIN_POSITIVE": "the smallest positive normal value of a float type (phase 5g)",
    "lanes": "the number of lanes of a `Vector(N, T)` (phase 5.3)",
    "send": "whether values may move to another thread: no raw pointer, `dyn` view or `@not_send` part; `&T` "
            "needs `T.sync` (spec 7.4, phase 6d)",
    "sync": "whether `&T` may be shared between threads: free with no interior mutability, or a std sync type "
            "(spec 7.4, phase 6d)",
    "result": "the return type of a closure or `fn` type (phase 6d)",
}


def result_type(t: T.Type) -> T.Type | None:
    """``T.result`` (phase 6d, decisions D-352): the return type of a
    closure literal's type or of a ``fn`` type; None for any other type."""
    info = T.closure_info(t)
    if info is not None:
        return info.ret
    if isinstance(t, T.FnType):
        return t.ret
    return None


def child_type(t: T.Type) -> T.Type | None:
    """``T.child`` (phase 5a, decisions D-214): the element type of an
    array or slice, the target of a reference or raw pointer (``?*T``
    too), the integer type of a ``Range``; None for any other type."""
    if isinstance(t, T.ArrayType) or isinstance(t, T.SliceType):
        return t.elem
    if isinstance(t, T.RefType) or isinstance(t, T.RawPtrType):
        return t.pointee
    if isinstance(t, T.RangeType):
        return t.base
    if isinstance(t, T.VectorType):
        return t.elem
    return None


def float_member(member: str, t: T.Type) -> float | None:
    """``f32.INF`` / ``NAN`` / ``EPSILON`` / ``MAX`` / ``MIN_POSITIVE`` as a
    Python float (an f32 value is exactly representable); None for any
    other type or member (phase 5g, decisions D-267)."""
    if not isinstance(t, T.FloatType):
        return None
    f32 = t.bits == 32
    if member == "INF":
        return float("inf")
    if member == "NAN":
        return float("nan")
    if member == "EPSILON":
        return 2.0 ** -23 if f32 else 2.0 ** -52
    if member == "MAX":
        return (2.0 - 2.0 ** -23) * 2.0 ** 127 if f32 else 1.7976931348623157e308
    if member == "MIN_POSITIVE":
        return 2.0 ** -126 if f32 else 2.0 ** -1022
    return None


def int_member(member: str, t: T.Type) -> object:
    """``T.MIN`` / ``T.MAX`` / ``T.BITS`` (an ``int``, a ``comptime_int``)
    and ``T.signed`` (a ``bool``) of an integer type or a ``Range(T, lo,
    hi)`` (``lo``, ``hi - 1``, ``T``'s bits and signedness); None for any
    other type (phase 5a, decisions D-214)."""
    base: T.IntType | None = None
    lo = 0
    hi = 0
    if isinstance(t, T.IntType):
        base = t
        lo = t.min
        hi = t.max
    elif isinstance(t, T.RangeType):
        base = t.base
        lo = t.lo
        hi = t.hi - 1
    if base is None:
        return None
    if member == "MIN":
        return lo
    if member == "MAX":
        return hi
    if member == "BITS":
        return base.bits
    return base.signed

# The variants of the built-in enum ``TypeKind``, in order (decisions D-154):
# one per ``types.py`` class.  4e adds ``Code`` (``Tokens``, ``Token``,
# ``Group``, ``Span``, ``Ast(K)``; D-170), 4g ``Interface``, 4h ``Dyn``, 5c ``LinearDyn``.
TYPE_KIND_NAMES: tuple[str, ...] = ("Bool", "Int", "Float", "Void", "Never", "Type", "ComptimeInt", "ComptimeFloat",
                                    "Range", "Pointer", "Ref", "Slice", "Array", "Tuple", "Struct", "Enum", "Union",
                                    "Fn", "Code", "Interface", "Dyn", "LinearDyn", "Vector")

# ``kind.is_numeric()`` (spec 9.4) is true for these kinds.
NUMERIC_KINDS: tuple[str, ...] = ("Int", "Float", "ComptimeInt", "ComptimeFloat", "Range")

# The soft built-in type names of reflection.
BUILTIN_TYPE_NAMES: tuple[str, ...] = ("TypeKind", "Field", "Variant", "Decl", "TargetArch", "TargetOs")

# The variants of the soft built-in enums of std.target (phase 5.3, spec
# 3.6): ``targets.ARCH_VARIANTS`` / ``OS_VARIANTS``.
TARGET_ARCH_NAMES: tuple[str, ...] = ("X86_64", "Aarch64")
TARGET_OS_NAMES: tuple[str, ...] = ("Linux", "Macos", "Windows")

# A function instance unrolls at most this many `comptime for` iterations in
# all (D003 beyond; decisions D-156).
MAX_UNROLLED = 16384


def kind_name(t: T.Type) -> str:
    """The ``TypeKind`` variant of ``t`` ("" for the generic pre-check's
    opaque ``ParamType`` and untyped value: unknown)."""
    if isinstance(t, T.BoolType):
        return "Bool"
    if isinstance(t, T.IntType):
        return "Int"
    if isinstance(t, T.FloatType):
        return "Float"
    if isinstance(t, T.VoidType):
        return "Void"
    if isinstance(t, T.NeverType):
        return "Never"
    if isinstance(t, T.TypeType):
        return "Type"
    if isinstance(t, T.ComptimeIntType):
        return "ComptimeInt"
    if isinstance(t, T.ComptimeFloatType):
        return "ComptimeFloat"
    if isinstance(t, T.RangeType):
        return "Range"
    if isinstance(t, T.RawPtrType):
        return "Pointer"  # also `?*T` (spec 3 lists it with the raw pointers)
    if isinstance(t, T.RefType):
        return "Ref"
    if isinstance(t, T.SliceType):
        return "Slice"
    if isinstance(t, T.ArrayType):
        return "Array"
    if isinstance(t, T.TupleType):
        return "Tuple"
    if isinstance(t, T.StructType) and t.is_union:
        return "Union"  # an untagged union (phase 6a, D-332)
    if isinstance(t, T.StructType):
        return "Struct"  # also a closure's type (spec 3.3)
    if isinstance(t, T.EnumType):
        return "Enum"  # also `?T`, `E!T` and inferred error sets
    if isinstance(t, T.FnType):
        return "Fn"
    if T.is_meta(t):
        return "Code"  # the comptime-only code types of macros (phase 4e, D-170)
    if isinstance(t, T.InterfaceType):
        return "Interface"  # phase 4g (spec 3.5, decisions D-191)
    if isinstance(t, T.LinearDynType):
        return "LinearDyn"  # a `linear dyn I` (phase 5c, decisions D-235)
    if isinstance(t, T.DynType):
        return "Dyn"  # a `dyn I` view (phase 4h, decisions D-200)
    if isinstance(t, T.VectorType):
        return "Vector"  # `Vector(N, T)` (phase 5.3, spec 3.6); not numeric
    # `types.ErasedType` (a view's erased pointee in CIR) is no type of a value.
    return ""


def kind_index(name: str) -> int:
    i = 0
    while i < len(TYPE_KIND_NAMES):
        if TYPE_KIND_NAMES[i] == name:
            return i
        i += 1
    return -1


def is_numeric_kind(k: int) -> bool:
    return 0 <= k < len(TYPE_KIND_NAMES) and TYPE_KIND_NAMES[k] in NUMERIC_KINDS


class Builtins:
    """The soft built-in types of one program (decisions D-154): ``TypeKind``
    (free; it reaches run-time code as an ordinary enum value) and the
    comptime-only ``Field``, ``Variant``, ``Decl``.  ``structural`` caches
    the lists of tuples (structural types have no slot of their own), by
    (member, view, type)."""

    def __init__(self) -> None:
        tk = T.EnumType(name="TypeKind", tag_type=T.U8, exported=True, package_exported=True)
        for vname in TYPE_KIND_NAMES:
            tk.variants.append(T.EnumVariant(vname, None, None))
        self.type_kind = tk
        name_ty = T.SliceType(T.U8, False)
        self.field = builtin_struct("Field", [("name", name_ty), ("ty", T.TYPE), ("offset", T.USIZE)])
        self.variant = builtin_struct("Variant", [("name", name_ty), ("payload", T.TYPE), ("has_payload", T.BOOL),
                                                  ("tag", T.USIZE)])
        self.decl = builtin_struct("Decl", [("name", name_ty), ("is_fn", T.BOOL), ("is_method", T.BOOL)])
        self.structural: dict[tuple, object] = {}
        # std.target's `TargetArch` / `TargetOs` (phase 5.3): free enums
        # with no `==` (D-078), tested with `match`.
        self.target_arch = builtin_enum("TargetArch", TARGET_ARCH_NAMES)
        self.target_os = builtin_enum("TargetOs", TARGET_OS_NAMES)

    def by_name(self, name: str) -> T.Type | None:
        if name == "TypeKind":
            return self.type_kind
        if name == "Field":
            return self.field
        if name == "Variant":
            return self.variant
        if name == "Decl":
            return self.decl
        if name == "TargetArch":
            return self.target_arch
        if name == "TargetOs":
            return self.target_os
        return None


def builtin_enum(name: str, variants: tuple[str, ...]) -> T.EnumType:
    et = T.EnumType(name=name, tag_type=T.U8, exported=True, package_exported=True)
    for vname in variants:
        et.variants.append(T.EnumVariant(vname, None, None))
    et.kind_complete = True
    return et


def builtin_struct(name: str, fields: list[tuple[str, T.Type]]) -> T.StructType:
    """A built-in reflection struct: every field ``pub``, comptime-only (it
    holds a ``type`` field, or -- ``Decl`` -- is one of the reflection lists,
    which stay at compile time alike; decisions D-154)."""
    st = T.StructType(name=name, exported=True, package_exported=True)
    for fname, fty in fields:
        st.fields.append(T.StructField(fname, fty, None, True, False))
    st.comptime_only = True
    return st


# -- values ---------------------------------------------------------------------


def name_value(text: str) -> CT.VSlice:
    """A ``[]u8`` value over the UTF-8 bytes of ``text`` (static data)."""
    data = text.encode("utf-8")
    return CT.VSlice(CT.string_object(data), (), 0, len(data))


def list_value(elem: T.Type, rows: list[list[object]]) -> CT.VSlice:
    """A frozen ``[]elem`` over one read-only static ``[N]elem`` array."""
    aty = T.ArrayType(elem, len(rows))
    elems: list = []
    for row in rows:
        elems.append(CT.VAgg(elem, row))
    obj = CT.static_object(aty, CT.VAgg(aty, elems))
    return CT.VSlice(obj, (), 0, len(rows))


def kind_value(b: Builtins, t: T.Type) -> CT.VEnum:
    return CT.VEnum(b.type_kind, kind_index(kind_name(t)), None)


def field_visible(f: T.StructField, view: str) -> bool:
    """A struct field seen from a module of visibility class ``view``."""
    if view == "all" or f.is_pub:
        return True
    return view == "package" and f.pub_package


def symbol_visible(sym: object, view: str) -> bool:
    """An associated item (a ``resolve.Symbol``) seen from a module of
    visibility class ``view``."""
    assert isinstance(sym, R.Symbol)
    if view == "all" or sym.is_pub:
        return True
    return view == "package" and sym.pub_package


def has_layout(t: T.Type) -> bool:
    """``t`` has a run-time layout once complete (no comptime-only or
    pre-check-only part reached by value)."""
    return layout_problem(t, set()) == ""


def layout_problem(t: T.Type, defining: set[int]) -> str:
    """Why ``t`` has no layout now: "" (it has one), "defining" (a struct or
    enum reached by value is still being defined), "recursive" (it contains
    itself by value: T019), "comptime" (a comptime-only part), "opaque" (a
    type parameter of the generic pre-check), "unresolved" (an inferred
    error set not resolved yet)."""
    on_path: set[int] = set()
    done: set[int] = set()
    return _layout_problem(t, defining, on_path, done)


def _layout_problem(t: T.Type, defining: set[int], on_path: set[int], done: set[int]) -> str:
    if isinstance(t, (T.ParamType, T.AnyFreeType)):
        return "opaque"
    if t.is_comptime_only():
        return "comptime"
    if isinstance(t, (T.RefType, T.RawPtrType, T.SliceType, T.FnType)):
        return ""  # a pointer: its pointee's layout is not needed
    if isinstance(t, T.ArrayType):
        return _layout_problem(t.elem, defining, on_path, done)
    if isinstance(t, T.TupleType):
        for el in t.elems:
            why = _layout_problem(el, defining, on_path, done)
            if why != "":
                return why
        return ""
    if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
        if t.uid in done:
            return ""
        if t.uid in on_path:
            return "recursive"
        if t.uid in defining:
            return "defining"
        if t.precheck_only:
            return "opaque"
        if t.comptime_only:
            return "comptime"
        on_path.add(t.uid)
        why = ""
        if isinstance(t, T.StructType):
            for f in t.fields:
                why = _layout_problem(f.ty, defining, on_path, done)
                if why != "":
                    break
        else:
            if t.error_set is not None and not t.error_set.resolved:
                why = "unresolved"
            else:
                for v in t.variants:
                    if v.payload is None:
                        continue
                    why = _layout_problem(v.payload, defining, on_path, done)
                    if why != "":
                        break
        on_path.discard(t.uid)
        if why == "":
            done.add(t.uid)
        return why
    return ""


def defining_part(t: T.Type, defining: set[int], member: str) -> T.Type | None:
    """The struct or enum still being defined (its uid in ``defining``) whose
    missing fields or payloads could change the answer of ``member`` for
    ``t``, or None (decisions D-154, D-161).  For ``size`` / ``align`` /
    ``fields`` (the layout) and ``view`` every part reached by value counts;
    for ``linear`` an empty array ``[0]T`` does not (it is free whatever
    ``T`` is).  A reference, raw pointer, slice or fn type never counts."""
    return _defining_part(t, defining, member, set())


def _defining_part(t: T.Type, defining: set[int], member: str, seen: set[int]) -> T.Type | None:
    if isinstance(t, T.ArrayType):
        if member == "linear" and t.length == 0:
            return None
        return _defining_part(t.elem, defining, member, seen)
    if isinstance(t, T.TupleType):
        for el in t.elems:
            found = _defining_part(el, defining, member, seen)
            if found is not None:
                return found
        return None
    if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
        if t.uid in defining:
            return t
        if t.uid in seen:
            return None
        seen.add(t.uid)
        if isinstance(t, T.StructType):
            for f in t.fields:
                found = _defining_part(f.ty, defining, member, seen)
                if found is not None:
                    return found
            return None
        for v in t.variants:
            if v.payload is not None:
                found = _defining_part(v.payload, defining, member, seen)
                if found is not None:
                    return found
        return None
    return None


def field_rows(b: Builtins, t: T.Type, view: str) -> list[list[object]]:
    """The rows of ``T.fields`` of a struct or tuple (declaration order;
    tuple fields named ``0``, ``1``, ...): name, type, byte offset (0 for
    every field of a type without a run-time layout).  A closure's captures
    are private to its body (decisions D-091): none are listed."""
    names: list[str] = []
    tys: list[T.Type] = []
    shown: list[bool] = []
    if isinstance(t, T.StructType):
        for f in t.fields:
            names.append(f.name)
            tys.append(f.ty)
            shown.append(t.closure is None and field_visible(f, view))
    elif isinstance(t, T.TupleType):
        i = 0
        while i < len(t.elems):
            names.append(str(i))
            tys.append(t.elems[i])
            shown.append(True)
            i += 1
    offsets: list[int] = []
    if has_layout(t):
        offsets = CT.field_offsets(t)
    else:
        for _ in names:
            offsets.append(0)
    rows: list[list[object]] = []
    i = 0
    while i < len(names):
        if shown[i]:
            rows.append([name_value(names[i]), CT.VType(tys[i]), offsets[i]])
        i += 1
    return rows


def variant_rows(t: T.EnumType) -> list[list[object]]:
    """The rows of ``T.variants``: name, payload type (``void`` if none),
    whether there is a payload, the tag value (the variant's index, D-067)."""
    rows: list[list[object]] = []
    k = 0
    while k < len(t.variants):
        v = t.variants[k]
        payload: T.Type = T.VOID
        if v.payload is not None:
            payload = v.payload
        rows.append([name_value(v.name), CT.VType(payload), v.payload is not None, k])
        k += 1
    return rows


def decl_rows(assoc: dict[str, object], view: str, methods: set[str]) -> list[list[object]]:
    """The rows of ``T.decls``: the associated fns and constants visible
    from ``view``, in declaration order; ``methods`` names the fns callable
    with method syntax (spec 3.1: the first parameter is ``self`` of type
    ``Self``, ``&Self`` or ``&mut Self``; sema decides, ``Checker.method_names``)."""
    rows: list[list[object]] = []
    for name, sym in assoc.items():
        if not symbol_visible(sym, view):
            continue
        is_fn = isinstance(sym, R.FnSymbol)
        rows.append([name_value(name), is_fn, is_fn and name in methods])
    return rows


# The built-in members ``T.name`` / ``x.name`` resolves without a declaration
# (decisions D-161; sema's ``check_assoc_call`` / ``check_method_call`` and
# their tables ``CHECKED_METHODS`` / ``INT_OP_METHODS``, kept equal by
# tests/unit/test_reflect.py): ``T.has(name)`` is true for them too.
INT_TYPE_MEMBERS: tuple[str, ...] = ("try_from",)
INT_VALUE_MEMBERS: tuple[str, ...] = ("checked_add", "checked_sub", "checked_mul", "checked_div", "checked_rem",
                                      "truncate", "saturating_add", "saturating_sub", "saturating_mul",
                                      "shl_wrapping", "shr_wrapping", "min", "max", "clamp")
OPTION_MEMBERS: tuple[str, ...] = ("is_some", "is_none", "map")
RESULT_MEMBERS: tuple[str, ...] = ("is_ok", "is_err", "map", "map_err")
POINTER_MEMBERS: tuple[str, ...] = ("add", "sub", "read", "write")
SEQUENCE_MEMBERS: tuple[str, ...] = ("len", "ptr", "get", "slice")
# Phase 5.3 (spec 3.6, decisions D-319): the built-in members of every vector
# type (``V.splat``, ...) and of its values (``v.to_array()``, ...); the
# lane-type-specific methods are listed by ``vector_value_members``.
VECTOR_TYPE_MEMBERS: tuple[str, ...] = ("splat", "from_array", "load", "load_unchecked", "try_from", "Index")
VECTOR_VALUE_MEMBERS: tuple[str, ...] = ("to_array", "get", "shuffle", "swizzle", "store", "store_unchecked",
                                         "bit_cast")
VECTOR_INT_MEMBERS: tuple[str, ...] = ("checked_add", "checked_sub", "checked_mul", "checked_div", "checked_rem",
                                       "saturating_add", "saturating_sub", "saturating_mul", "shl_wrapping",
                                       "shr_wrapping", "min", "max", "clamp", "count_ones", "leading_zeros",
                                       "trailing_zeros", "byte_swap", "reverse_bits", "reduce_add_wrapping",
                                       "reduce_mul_wrapping", "reduce_min", "reduce_max", "reduce_and", "reduce_or",
                                       "reduce_xor", "truncate")
VECTOR_FLOAT_MEMBERS: tuple[str, ...] = ("sqrt", "floor", "ceil", "trunc", "round", "round_even", "abs", "copysign",
                                         "minimum", "maximum", "fma", "reduce_add", "reduce_mul", "reduce_minimum",
                                         "reduce_maximum")
VECTOR_MASK_MEMBERS: tuple[str, ...] = ("select", "all", "any", "count", "to_bits", "reduce_and", "reduce_or",
                                        "reduce_xor")


def vector_value_members(t: T.VectorType) -> tuple[str, ...]:
    """The value methods of the vector type ``t`` (spec 3.6)."""
    if isinstance(t.elem, T.IntType):
        return VECTOR_VALUE_MEMBERS + VECTOR_INT_MEMBERS
    if isinstance(t.elem, T.FloatType):
        return VECTOR_VALUE_MEMBERS + VECTOR_FLOAT_MEMBERS
    return VECTOR_VALUE_MEMBERS + VECTOR_MASK_MEMBERS


def builtin_member_names(b: Builtins, t: T.Type) -> list[str]:
    """The built-in members of ``t`` (``INT_VALUE_MEMBERS``, ...): a
    closure's ``call``, ``is_numeric`` of ``TypeKind``, ``Index`` of a
    non-empty array type."""
    out: list[str] = []
    if isinstance(t, T.IntType):
        out.extend(INT_TYPE_MEMBERS)
    if isinstance(t, (T.IntType, T.ComptimeIntType, T.RangeType)):
        out.extend(INT_VALUE_MEMBERS)
    if isinstance(t, T.EnumType) and t.builtin == "Option":
        out.extend(OPTION_MEMBERS)
    if isinstance(t, T.EnumType) and t.builtin == "Result":
        out.extend(RESULT_MEMBERS)
    if t is b.type_kind:
        out.append("is_numeric")
    if isinstance(t, T.RawPtrType):
        out.extend(POINTER_MEMBERS)
        if t.nullable:
            out.append("is_some")
            out.append("is_none")
    if isinstance(t, T.ArrayType) or isinstance(t, T.SliceType):
        out.extend(SEQUENCE_MEMBERS)
    if isinstance(t, T.ArrayType) and t.length > 0:
        out.append("Index")  # `xs.Index` / `[N]T.Index` (decisions D-122)
    if isinstance(t, T.StructType) and t.closure is not None:
        out.append("call")
    if isinstance(t, T.VectorType):
        out.extend(VECTOR_TYPE_MEMBERS)
        out.extend(vector_value_members(t))
    return out


def member_names(b: Builtins, t: T.Type, view: str) -> list[str]:
    """What ``T.has(name)`` is true for: the names ``T.name`` or ``x.name``
    resolves for ``t`` (visible fields, variants, visible associated items
    and the built-in members of ``builtin_member_names``); never a
    reflection member."""
    out: list[str] = []
    if isinstance(t, T.StructType):
        if t.closure is None:
            for f in t.fields:
                if field_visible(f, view):
                    out.append(f.name)
        for name, sym in t.assoc.items():
            if symbol_visible(sym, view):
                out.append(name)
    elif isinstance(t, T.EnumType):
        for v in t.variants:
            out.append(v.name)
        for name, sym in t.assoc.items():
            if symbol_visible(sym, view):
                out.append(name)
    elif isinstance(t, T.TupleType):
        i = 0
        while i < len(t.elems):
            out.append(str(i))
            i += 1
    out.extend(builtin_member_names(b, t))
    return out


def cached_list(b: Builtins, member: str, t: T.Type, view: str, methods: set[str] | None = None) -> CT.VSlice:
    """``T.fields`` / ``T.variants`` / ``T.decls`` of ``t`` seen from
    ``view``, built once (decisions D-154): one frozen value per type and
    visibility class.  ``methods``: for ``decls``, the associated fns that
    are methods (``decl_rows``)."""
    key = member + ":" + view
    cache: dict | None = None
    if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
        cache = t.reflect_cache
        found = cache.get(key)
        if found is not None:
            assert isinstance(found, CT.VSlice)
            return found
    else:
        found2 = b.structural.get((member, view, t))
        if found2 is not None:
            assert isinstance(found2, CT.VSlice)
            return found2
    value: CT.VSlice
    if member == "fields":
        value = list_value(b.field, field_rows(b, t, view))
    elif member == "variants":
        assert isinstance(t, T.EnumType)
        value = list_value(b.variant, variant_rows(t))
    else:
        assoc: dict[str, object] = {}
        if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
            assoc = t.assoc
        if methods is None:
            methods = set()
        value = list_value(b.decl, decl_rows(assoc, view, methods))
    if cache is not None:
        cache[key] = value
    else:
        b.structural[(member, view, t)] = value
    return value


def applies(member: str, t: T.Type) -> str:
    """"" if the member applies to ``t``, else the help naming what does
    (N004, decisions D-154)."""
    if member == "child":
        if child_type(t) is not None:
            return ""
        return (f"`child` is the element of an array or slice, the target of a reference or raw pointer, the "
                f"integer type of a `Range` or the lane type of a vector; `{t}` is {article_kind(t)}")
    if member == "result":
        if result_type(t) is not None:
            return ""
        return f"`result` is the return type of a closure or `fn` type; `{t}` is {article_kind(t)}"
    if member == "lanes":
        if isinstance(t, T.VectorType):
            return ""
        return f"`lanes` applies to vector types `Vector(N, T)`; `{t}` is {article_kind(t)}"
    if member in FLOAT_ONLY_MEMBERS:
        if isinstance(t, T.FloatType):
            return ""
        return f"`{member}` applies to `f32` and `f64`; `{t}` is {article_kind(t)}"
    if member in INT_MEMBERS:
        if isinstance(t, T.IntType) or isinstance(t, T.RangeType):
            return ""
        if isinstance(t, T.FloatType) and member == "MAX":
            return ""
        if isinstance(t, T.FloatType):
            return f"`{member}` applies to integer types; a float type has `INF`, `NAN`, `EPSILON`, `MAX` and `MIN_POSITIVE`"
        return f"`{member}` applies to integer types and `Range` types; `{t}` is {article_kind(t)}"
    if member == "fields":
        if isinstance(t, T.StructType) or isinstance(t, T.TupleType):
            return ""
        if isinstance(t, T.EnumType):
            return f"`{t}` is an enum: its variants are `{t}.variants`"
        return f"only structs and tuples have fields; `{t}` is {article_kind(t)}"
    if member == "variants":
        if isinstance(t, T.EnumType):
            return ""
        if isinstance(t, T.StructType) or isinstance(t, T.TupleType):
            return f"`{t}` is not an enum: its fields are `{t}.fields`"
        return f"only enums (also `?T` and `E!T`) have variants; `{t}` is {article_kind(t)}"
    if member == "decls":
        if isinstance(t, T.StructType) or isinstance(t, T.EnumType):
            return ""
        return f"only structs and enums declare associated items; `{t}` is {article_kind(t)}"
    if member == "size" or member == "align":
        if t.is_comptime_only() or (isinstance(t, (T.StructType, T.EnumType)) and t.comptime_only):
            return (f"`{t}` exists only at compile time, so it has no size or alignment; `{t}.name`, "
                    f"`{t}.kind_of` and `{t}.linear` apply")
        return ""
    return ""


def article_kind(t: T.Type) -> str:
    k = kind_name(t)
    if k == "":
        return "a type parameter"
    words = {"Bool": "a `bool`", "Int": "an integer type", "Float": "a float type", "Void": "`void`",
             "Never": "`never`", "Type": "`type`", "ComptimeInt": "`comptime_int`",
             "ComptimeFloat": "`comptime_float`", "Range": "a `Range` type", "Pointer": "a raw pointer type",
             "Ref": "a reference type", "Slice": "a slice type", "Array": "an array type (it has `.len`)",
             "Fn": "a function type", "Vector": "a vector type"}
    found = words.get(k)
    if found is None:
        return "a type"
    return found
