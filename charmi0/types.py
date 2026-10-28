"""Semantic types shared by sema, lowering, the CIR checkers, and codegen.

Equality rules (spec 3.4): structural types (refs, raw pointers, tuples,
arrays, slices, fn types) are frozen dataclasses and compare structurally;
nominal types (structs, enums, unions) compare by identity.  Primitive types
are module-level singletons; always compare types with ``==``.

Kind (spec 3): every type is ``free`` or ``linear``.  ``is_linear`` computes
it; it is never declared on structural types.  ``&mut T`` is free but *not
copyable*: it is moved like an affine value (use ``is_copyable``).

Target: charmi0 targets 64-bit hosts only; ``isize``/``usize`` are 64 bits.
"""

from __future__ import annotations

from dataclasses import dataclass, field
from typing import TYPE_CHECKING

if TYPE_CHECKING:
    from .diagnostics import Span

POINTER_BITS = 64


class Type:
    """Base class.  Subclasses implement ``__str__`` as Charmi source syntax."""

    def is_integer(self) -> bool:
        return isinstance(self, IntType)

    def is_comptime_only(self) -> bool:
        return isinstance(self, (ComptimeIntType, ComptimeFloatType, TypeType))


# ---------------------------------------------------------------------------
# Primitives


@dataclass(frozen=True, eq=True)
class IntType(Type):
    name: str  # "i32", "usize", ...
    bits: int
    signed: bool

    @property
    def min(self) -> int:
        return -(1 << (self.bits - 1)) if self.signed else 0

    @property
    def max(self) -> int:
        return (1 << (self.bits - 1)) - 1 if self.signed else (1 << self.bits) - 1

    def contains(self, value: int) -> bool:
        return self.min <= value <= self.max

    def __str__(self) -> str:
        return self.name


@dataclass(frozen=True, eq=True)
class FloatType(Type):
    name: str
    bits: int

    def __str__(self) -> str:
        return self.name


class _Singleton(Type):
    _name = "?"

    def __str__(self) -> str:
        return self._name

    def __repr__(self) -> str:
        return f"<type {self._name}>"


class BoolType(_Singleton):
    _name = "bool"


class VoidType(_Singleton):
    """Zero-sized unit type; its only value is written ``{}``."""

    _name = "void"


class NeverType(_Singleton):
    """Type of ``return``/``break``/``continue``/diverging calls; coerces to any type."""

    _name = "never"


class ComptimeIntType(_Singleton):
    _name = "comptime_int"


class ComptimeFloatType(_Singleton):
    _name = "comptime_float"


class TypeType(_Singleton):
    """The type of types (comptime only)."""

    _name = "type"


I8 = IntType("i8", 8, True)
I16 = IntType("i16", 16, True)
I32 = IntType("i32", 32, True)
I64 = IntType("i64", 64, True)
I128 = IntType("i128", 128, True)
U8 = IntType("u8", 8, False)
U16 = IntType("u16", 16, False)
U32 = IntType("u32", 32, False)
U64 = IntType("u64", 64, False)
U128 = IntType("u128", 128, False)
ISIZE = IntType("isize", POINTER_BITS, True)
USIZE = IntType("usize", POINTER_BITS, False)
F32 = FloatType("f32", 32)
F64 = FloatType("f64", 64)
BOOL = BoolType()
VOID = VoidType()
NEVER = NeverType()
COMPTIME_INT = ComptimeIntType()
COMPTIME_FLOAT = ComptimeFloatType()
TYPE = TypeType()

INT_TYPES: dict[str, IntType] = {
    t.name: t for t in (I8, I16, I32, I64, I128, U8, U16, U32, U64, U128, ISIZE, USIZE)
}

PRIMITIVES: dict[str, Type] = {
    **INT_TYPES,
    "f32": F32,
    "f64": F64,
    "bool": BOOL,
    "void": VOID,
    "never": NEVER,
    "comptime_int": COMPTIME_INT,
    "comptime_float": COMPTIME_FLOAT,
    "type": TYPE,
}


# ---------------------------------------------------------------------------
# Structural compound types


@dataclass(frozen=True, eq=True)
class RefType(Type):
    """``&T`` (shared, copyable) or ``&mut T`` (exclusive, moved like an affine value)."""

    pointee: Type
    mut: bool

    def __str__(self) -> str:
        return f"&mut {self.pointee}" if self.mut else f"&{self.pointee}"


@dataclass(frozen=True, eq=True)
class RawPtrType(Type):
    """``*T`` / ``*mut T``.  Free.  Dereference and arithmetic only in unsafe.

    ``nullable`` is ``?*T`` / ``?*mut T`` (decisions D-060): same
    representation (null = None, spec 8.3 niche), but a ``*T`` is never null
    (unsafe code upholds that), so a ``?*T`` must be compared with ``null``
    and converted before it can be dereferenced or offset."""

    pointee: Type
    mut: bool
    nullable: bool = False

    def __str__(self) -> str:
        base = f"*mut {self.pointee}" if self.mut else f"*{self.pointee}"
        if self.nullable:
            return "?" + base
        return base


@dataclass(frozen=True, eq=True)
class TupleType(Type):
    elems: tuple[Type, ...]

    def __str__(self) -> str:
        if len(self.elems) == 1:
            return "(" + str(self.elems[0]) + ",)"  # `(T)` would be a parenthesized `T` (D-059)
        return "(" + ", ".join(str(e) for e in self.elems) + ")"


@dataclass(frozen=True, eq=True)
class ArrayType(Type):
    elem: Type
    length: int

    def __str__(self) -> str:
        return f"[{self.length}]{self.elem}"


@dataclass(frozen=True, eq=True)
class SliceType(Type):
    """``[]T``: fat pointer (ptr, len) to borrowed data; always free.

    In memory ``{ ptr, i64 }`` (spec 8.3); CIR addresses the two halves as
    ``ProjField(0)`` (``.ptr``, type ``*T``) and ``ProjField(1)`` (``.len``,
    ``usize``).  ``[]mut T`` (``mut=True``) is not accepted by sema yet
    (phase 2f, decisions D-058)."""

    elem: Type
    mut: bool = False

    def __str__(self) -> str:
        return f"[]mut {self.elem}" if self.mut else f"[]{self.elem}"


@dataclass(frozen=True, eq=True)
class FnType(Type):
    params: tuple[Type, ...]
    ret: Type
    variadic: bool = False

    def __str__(self) -> str:
        ps = ", ".join(str(p) for p in self.params)
        if self.variadic:
            ps = ps + ", ..." if ps else "..."
        return f"fn({ps}) {self.ret}"


# ---------------------------------------------------------------------------
# Nominal types (identity equality)

_uid_counter = [0]


def _next_uid() -> int:
    _uid_counter[0] += 1
    return _uid_counter[0]


@dataclass(eq=False)
class StructField:
    name: str
    ty: Type
    span: "Span | None" = None
    is_pub: bool = False


@dataclass(eq=False)
class StructType(Type):
    """A nominal struct type.  Created by sema for each ``struct`` expression.

    ``fields`` is filled in after creation so that methods and fields can
    refer to the type itself.  ``assoc`` maps associated-item names (methods,
    associated functions, constants) to sema symbols (see sema.py).
    ``module`` identifies the defining module (for L007 across modules).
    """

    name: str
    declared_linear: bool = False
    fields: list[StructField] = field(default_factory=list)
    assoc: dict[str, object] = field(default_factory=dict)
    span: "Span | None" = None
    module: object = None
    repr_c: bool = False
    pub_destructure: bool = False
    uid: int = field(default_factory=_next_uid)

    def field_index(self, name: str) -> int | None:
        for i, f in enumerate(self.fields):
            if f.name == name:
                return i
        return None

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<struct {self.name}#{self.uid}>"

    __hash__ = object.__hash__


@dataclass(eq=False)
class EnumVariant:
    name: str
    payload: Type | None
    span: "Span | None" = None


@dataclass(eq=False)
class EnumType(Type):
    """A nominal tagged union (phase 2).  ``Option(T)`` and ``Result(T, E)`` are instances."""

    name: str
    declared_linear: bool = False
    variants: list[EnumVariant] = field(default_factory=list)
    tag_type: IntType | None = None
    assoc: dict[str, object] = field(default_factory=dict)
    span: "Span | None" = None
    module: object = None
    uid: int = field(default_factory=_next_uid)

    def variant_index(self, name: str) -> int | None:
        for i, v in enumerate(self.variants):
            if v.name == name:
                return i
        return None

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<enum {self.name}#{self.uid}>"

    __hash__ = object.__hash__


# ---------------------------------------------------------------------------
# Kind computation


def is_linear(t: Type) -> bool:
    """True if values of ``t`` must be consumed exactly once (spec 3, 4.5)."""
    return _is_linear(t, set())


def _is_linear(t: Type, visiting: set[int]) -> bool:
    if isinstance(t, StructType):
        if t.declared_linear:
            return True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        try:
            return any(_is_linear(f.ty, visiting) for f in t.fields)
        finally:
            visiting.discard(t.uid)
    if isinstance(t, EnumType):
        if t.declared_linear:
            return True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        try:
            return any(v.payload is not None and _is_linear(v.payload, visiting) for v in t.variants)
        finally:
            visiting.discard(t.uid)
    if isinstance(t, TupleType):
        return any(_is_linear(e, visiting) for e in t.elems)
    if isinstance(t, ArrayType):
        return t.length > 0 and _is_linear(t.elem, visiting)
    # Primitives, references, raw pointers, slices, fn types: free.
    return False


def is_copyable(t: Type) -> bool:
    """True if a by-value use copies (bitwise) rather than moves.

    Free types are copyable except ``&mut T`` (and aggregates containing one),
    which are moved like affine values: no obligation to consume, but no reuse
    after a move.
    """
    return not is_linear(t) and not contains_mut_ref(t)


def is_affine(t: Type) -> bool:
    """Free but not copyable (``&mut T`` or an aggregate holding one)."""
    return not is_linear(t) and contains_mut_ref(t)


def contains_mut_ref(t: Type) -> bool:
    return _contains_mut_ref(t, set())


def _contains_mut_ref(t: Type, visiting: set[int]) -> bool:
    if isinstance(t, RefType):
        return t.mut
    if isinstance(t, StructType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        try:
            return any(_contains_mut_ref(f.ty, visiting) for f in t.fields)
        finally:
            visiting.discard(t.uid)
    if isinstance(t, EnumType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        try:
            return any(v.payload is not None and _contains_mut_ref(v.payload, visiting) for v in t.variants)
        finally:
            visiting.discard(t.uid)
    if isinstance(t, TupleType):
        return any(_contains_mut_ref(e, visiting) for e in t.elems)
    if isinstance(t, ArrayType):
        return _contains_mut_ref(t.elem, visiting)
    return False


def contains_ref(t: Type) -> bool:
    """True if ``t`` holds a reference (``&T``/``&mut T``/slice) -- a view type."""
    return _contains_ref(t, set())


def _contains_ref(t: Type, visiting: set[int]) -> bool:
    if isinstance(t, (RefType, SliceType)):
        return True
    if isinstance(t, StructType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        try:
            return any(_contains_ref(f.ty, visiting) for f in t.fields)
        finally:
            visiting.discard(t.uid)
    if isinstance(t, EnumType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        try:
            return any(v.payload is not None and _contains_ref(v.payload, visiting) for v in t.variants)
        finally:
            visiting.discard(t.uid)
    if isinstance(t, TupleType):
        return any(_contains_ref(e, visiting) for e in t.elems)
    if isinstance(t, ArrayType):
        return _contains_ref(t.elem, visiting)
    return False


def is_float(t: Type) -> bool:
    return isinstance(t, FloatType)


# Arrays with linear (or affine) elements longer than this are tracked by the
# linearity checker as one opaque node instead of one node per element; sema
# rejects moving single elements out of them (decisions D-057).
MAX_TRACKED_ARRAY_LEN = 256

# No value may be larger than `isize.MAX` bytes (like Rust and C's PTRDIFF_MAX):
# offsets inside it must fit in a signed pointer-sized integer, and LLVM's
# allocas and GEPs need that.  Sema rejects bigger types with T021 (D-066).
MAX_OBJECT_SIZE = (1 << 63) - 1


def is_zero_sized(t: Type) -> bool:
    if isinstance(t, (VoidType, NeverType)):
        return True
    if isinstance(t, StructType):
        return all(is_zero_sized(f.ty) for f in t.fields)
    if isinstance(t, TupleType):
        return all(is_zero_sized(e) for e in t.elems)
    if isinstance(t, ArrayType):
        return t.length == 0 or is_zero_sized(t.elem)
    return False


# ---------------------------------------------------------------------------
# Layout (decisions D-010; 64-bit targets only)


def align_of(t: Type) -> int:
    """ABI alignment in bytes, or -1 if ``t`` has no runtime layout yet."""
    if isinstance(t, IntType):
        if t.bits <= 8:
            return 1
        if t.bits <= 16:
            return 2
        if t.bits <= 32:
            return 4
        if t.bits <= 64:
            return 8
        return 16
    if isinstance(t, BoolType):
        return 1
    if isinstance(t, FloatType):
        return t.bits // 8
    if isinstance(t, (RefType, RawPtrType, SliceType, FnType)):
        return POINTER_BITS // 8
    if isinstance(t, (VoidType, NeverType)):
        return 1
    if isinstance(t, StructType):
        best = 1
        for f in t.fields:
            a = align_of(f.ty)
            if a < 0:
                return -1
            if a > best:
                best = a
        return best
    if isinstance(t, TupleType):
        best = 1
        for e in t.elems:
            a = align_of(e)
            if a < 0:
                return -1
            if a > best:
                best = a
        return best
    if isinstance(t, ArrayType):
        return align_of(t.elem)
    return -1


def struct_field_order(st: StructType) -> list[int]:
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
        aligns.append(align_of(f.ty))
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


def _round_up(n: int, align: int) -> int:
    if align <= 1:
        return n
    return (n + align - 1) // align * align


def size_of(t: Type) -> int:
    """Size in bytes (a multiple of the alignment), or -1 if ``t`` has no
    runtime layout yet.  Matches the LLVM layout codegen emits: structs in
    ``struct_field_order``, tuples in declaration order, each field at its
    alignment."""
    if isinstance(t, IntType):
        return _round_up((t.bits + 7) // 8, align_of(t))
    if isinstance(t, BoolType):
        return 1
    if isinstance(t, FloatType):
        return t.bits // 8
    if isinstance(t, (RefType, RawPtrType, FnType)):
        return POINTER_BITS // 8
    if isinstance(t, SliceType):
        return 2 * (POINTER_BITS // 8)
    if isinstance(t, (VoidType, NeverType)):
        return 0
    if isinstance(t, (StructType, TupleType)):
        elems: list[Type] = []
        if isinstance(t, StructType):
            for i in struct_field_order(t):
                elems.append(t.fields[i].ty)
        else:
            for e in t.elems:
                elems.append(e)
        offset = 0
        for e in elems:
            a = align_of(e)
            sz = size_of(e)
            if a < 0 or sz < 0:
                return -1
            offset = _round_up(offset, a) + sz
        return _round_up(offset, align_of(t))
    if isinstance(t, ArrayType):
        sz = size_of(t.elem)
        if sz < 0:
            return -1
        return t.length * sz
    return -1


def is_plain_data(t: Type) -> bool:
    """Types ``@bit_cast`` accepts (decisions D-061): integers, floats, raw
    pointers, and arrays of them -- every bit pattern of the right size is
    meaningful and there is no padding."""
    if isinstance(t, (IntType, FloatType, RawPtrType)):
        return True
    if isinstance(t, ArrayType):
        return is_plain_data(t.elem)
    return False
