"""Semantic types shared by sema, lowering, the CIR checkers, and codegen.

Equality rules (spec 3.4): structural types (refs, raw pointers, tuples,
arrays, slices, fn types) are frozen dataclasses and compare structurally;
nominal types (structs, enums, unions) compare by identity.  Primitive types
are module-level singletons; always compare types with ``==``.

Kind (spec 3): every type is ``free`` or ``linear``.  ``is_linear`` computes
it; it is never declared on structural types.  ``&mut T`` is free but *not
copyable*: it is moved like an affine value (use ``is_copyable``).

Target: charmi0 targets 64-bit hosts only; ``isize``/``usize`` are 64 bits.

Enums (phase 2b, decisions D-067): ``EnumType`` (user enums and the built-in
``Option`` / ``Result`` instances); the ``is_enum_like`` / ``variant_*`` /
``tag_type_of`` / ``is_niche`` helpers also cover ``?*T``, which is
``Option(*T)``; ``enum_layout`` is the shared tag + payload-area layout.

Layout (``layout_of`` / ``size_of`` / ``align_of``) is cached on structs and
enums once computed; it is only asked for once the types are complete.

``Range(T, lo, hi)`` (phase 3b, decisions D-120): ``RangeType``, a free
integer type with constant bounds, laid out like its ``base``;
``int_base`` / ``int_bounds`` treat it and ``IntType`` alike.

Function values and closures (phase 2e, decisions D-090, D-091): ``FnType``
is a free, pointer-sized function pointer.  A closure literal's type is an
ordinary ``StructType`` (one field per capture) whose ``closure`` is a
``ClosureInfo``; its kind follows from the fields like any struct: linear
iff a by-move capture is linear, affine iff a capture holds a ``&mut``.

Inferred error sets (phase 3c, decisions D-124): the ``E`` of a function
returning ``!T`` is an ``EnumType`` named ``fnname.Error`` whose
``error_set`` is an ``ErrorSetInfo``.  Sema creates it with no variants
when the signature is declared, records the error types the body
propagates (``ErrorSetInfo.sources``) and fills ``variants`` once the set
is *resolved* (a fixpoint over mutually recursive functions).  Until then
it has no layout (``enum_layout`` returns None and caches nothing); after,
it is an ordinary user enum (``builtin`` ""), printed with its variant
names (``parse.Error { BadDigit, TooLong }``).

Generics (phase 4b, decisions D-145..D-148): ``TYPE``'s values are
``Type`` objects.  A struct or enum made by evaluating a type expression
(a type constructor's result, ``Pair(i32, u8)``) has ``constructed`` set;
one holding a ``type`` field is ``comptime_only``; ``ParamType`` is a
``comptime T: type`` parameter as the generic linear pre-check sees it
(opaque, linear unless exempted), ``ANY_FREE`` the pre-check's untyped
value, and a type made from them is ``precheck_only`` (``contains_param``):
never laid out or compiled.  Structural types are bounded (decisions D-153):
``type_parts`` counts a type as a tree, and sema rejects one with more than
``MAX_TYPE_PARTS`` parts (C002), so no query on a type (equality, hashing,
display, layout) can take exponential time on a type that shares its parts.

Code as values (phase 4e, decisions D-170): ``MetaType`` (``Tokens``,
``Token``, ``Group``, ``Span``) and ``AstType`` (``Ast(K)``, one per
``AstKind``) are comptime-only and free; their values are ``macros.py``
objects.  ``ANY_VALUE`` (``anytype``) is the parameter type of a std
intrinsic that takes any comptime value.

Interfaces (phase 4g, decisions D-191..D-198): ``InterfaceType`` is a
nominal ``type`` value that is never the type of a value (sema rejects it
in every value position, N005); its member table is a list of
``InterfaceMember`` s.  A constrained type parameter's opaque type in a
definition check is a ``ParamType`` whose ``constraint`` is the interface
(``constraint_of``).

Views (phase 4h, decisions D-200..D-203): ``DynType(iface, mut)`` is a
``dyn I`` (``mut``: made from ``&mut x``) or ``dyn &I`` view, free, two
pointers, a reference-holding view type (``contains_ref``, ``is_view``;
affine when ``mut``); ``ErasedType(iface)`` is the type of a view's erased
pointee, which only the CIR reborrow ``&*w`` names.

Reflection (phase 4c, decisions D-154): ``charmi0/reflect.py`` answers the
reflection members of a type value (``T.size``, ``T.fields``, ...) from
these classes; the frozen ``fields`` / ``variants`` / ``decls`` lists of a
struct or enum are cached in its ``reflect_cache``.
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
        return isinstance(self, (ComptimeIntType, ComptimeFloatType, TypeType, MetaType, AstType))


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
class RangeType(Type):
    """``Range(T, lo, hi)`` (spec 3, 5.2; phase 3b, decisions D-120): a value
    of the integer type ``base`` statically known to lie in ``[lo, hi)``
    (``base.min <= lo < hi <= base.max + 1``).  Free and copyable, laid out
    exactly like ``base``.  It is not an integer type for sema: operators,
    integer methods, casts and comparisons see the ``base`` value (the
    coercion ``Range(T, a, b)`` -> ``T``, spec 3.4); a ``T`` becomes a
    ``Range`` only through a proven coercion (P008).  The range analysis
    gives Range-typed places the interval ``[lo, hi - 1]``, and codegen
    attaches ``!range`` metadata to their loads."""

    base: IntType
    lo: int
    hi: int

    def contains(self, value: int) -> bool:
        return self.lo <= value < self.hi

    def is_full(self) -> bool:
        """Every value of ``base`` (``Range(u8, 0, 256)``)."""
        return self.lo == self.base.min and self.hi == self.base.max + 1

    def __str__(self) -> str:
        return f"Range({self.base}, {self.lo}, {self.hi})"


def int_base(t: "Type") -> "IntType | None":
    """The integer type of an integer or ``Range`` type, else None."""
    if isinstance(t, IntType):
        return t
    if isinstance(t, RangeType):
        return t.base
    return None


def int_bounds(t: "Type") -> "tuple[int, int] | None":
    """The inclusive interval of every value of an integer or ``Range``
    type, else None."""
    if isinstance(t, IntType):
        return (t.min, t.max)
    if isinstance(t, RangeType):
        return (t.lo, t.hi - 1)
    return None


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
    """The type of types (comptime only; phase 4b, decisions D-145): its
    values are ``Type`` objects (``comptime.VType`` in the interpreter)."""

    _name = "type"


class AnyFreeType(_Singleton):
    """The untyped free value of the generic pre-check (phase 4b, spec 6.2,
    decisions D-148): what a member, method or operator of a ``ParamType``
    value gives -- its real type is only known per instance.  It coerces to
    and from every type without an error, is free and copyable, and has no
    layout (pre-check functions are never compiled)."""

    _name = "{unknown}"


class AnyValueType(_Singleton):
    """``anytype``: the parameter type of a std intrinsic that takes any
    comptime value (``std.meta.lit(v)``; phase 4e, decisions D-173).  Only
    an intrinsic's declaration names it; sema checks those calls itself."""

    _name = "anytype"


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
ANY_FREE = AnyFreeType()
ANY_VALUE = AnyValueType()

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
class VectorType(Type):
    """``Vector(N, T)`` (spec 3.6; phase 5.3, decisions D-319): ``lanes``
    (a power of two from 2 to 64) lanes of ``elem`` -- an integer type of 8
    to 64 bits, ``f32``, ``f64`` or ``bool`` (a *mask*) -- at most 512 bits
    in all.  Structural (``Vector(4, f32)`` is one type everywhere), free,
    copyable, never a view and a leaf for every type walk (a lane is a
    scalar).  Laid out target-independently (``layout_of``): a numeric
    vector's size and alignment are both ``lanes * elem.size``; a mask is
    bit-packed (``<N x i1>``) in ``ceil(lanes / 8)`` bytes, also its
    alignment.  Codegen lowers it to LLVM's ``<N x T>``."""

    lanes: int
    elem: Type

    def is_mask(self) -> bool:
        return isinstance(self.elem, BoolType)

    def __str__(self) -> str:
        return f"Vector({self.lanes}, {self.elem})"


def same_c_abi_type(a: "Type", b: "Type") -> bool:
    """Two extern declarations' types at one position of a C function agree
    (T026, decisions D-089, D-375): equal types, or two raw pointers of any
    pointee, mutability and nullability -- each is one C pointer with no ABI
    attribute, so a user's own opaque `EVP_CIPHER_CTX` may bind a function
    std also binds with its private one."""
    if a == b:
        return True
    return isinstance(a, RawPtrType) and isinstance(b, RawPtrType)


def is_vector(t: "Type | None") -> bool:
    return isinstance(t, VectorType)


def vector_shape_error(lanes: int, elem: "Type") -> str:
    """Why ``Vector(lanes, elem)`` is not a vector type ("" when it is one):
    the rule of spec 3.6 it breaks, for T040's message."""
    if isinstance(elem, RangeType):
        return f"a `Range` lane type is not allowed: use its base type `{elem.base}`"
    if isinstance(elem, IntType):
        if elem.bits > 64:
            return f"`{elem}` lanes are not allowed: integer lanes have 8 to 64 bits"
    elif not isinstance(elem, (FloatType, BoolType)):
        return f"`{elem}` is not a lane type: lanes are integers of 8 to 64 bits, `f32`, `f64` or `bool`"
    if lanes < 2 or lanes > 64 or (lanes & (lanes - 1)) != 0:
        return f"{lanes} lanes are not allowed: the lane count is a power of two from 2 to 64"
    bits = 1
    if isinstance(elem, IntType) or isinstance(elem, FloatType):
        bits = elem.bits
    if lanes * bits > 512:
        return f"`Vector({lanes}, {elem})` has {lanes * bits} bits: a vector holds at most 512 bits"
    return ""


def lane_bits(t: "VectorType") -> int:
    """The width of one lane in bits (1 for a mask)."""
    e = t.elem
    if isinstance(e, IntType) or isinstance(e, FloatType):
        return e.bits
    return 1


@dataclass(frozen=True, eq=True)
class SliceType(Type):
    """``[]T``: fat pointer (ptr, len) to borrowed data; always free.

    In memory ``{ ptr, i64 }`` (spec 8.3); CIR addresses the two halves as
    ``ProjField(0)`` (``.ptr``, type ``*T``) and ``ProjField(1)`` (``.len``,
    ``usize``).  ``[]mut T`` (``mut=True``, phase 5b) is a mutable borrow:
    affine like ``&mut T``, its ``.ptr`` is ``*mut T``; same layout."""

    elem: Type
    mut: bool = False

    def __str__(self) -> str:
        return f"[]mut {self.elem}" if self.mut else f"[]{self.elem}"


@dataclass(frozen=True, eq=True)
class FnType(Type):
    """``fn(A, B) R`` (spec 3, decisions D-090): a pointer to a Charmi
    function, free and copyable, compared structurally.  Values are made
    from free and associated functions (``HFnRef``) and from closures
    without captures (spec 3.3).

    ``c_abi`` (phase 6a, spec 7.2, decisions D-333): ``extern "c" fn(A, B)
    R``, a C function pointer -- free, pointer-sized, FFI-safe, distinct
    from every Charmi ``fn`` type (the field takes part in the structural
    equality); calling one is ``unsafe``.  Values: an extern function named
    without a call and an item-level ``extern "c" fn f(..) R { .. }``.
    ``variadic`` only with ``c_abi`` (``extern "c" fn(*u8, ...) i32``)."""

    params: tuple[Type, ...]
    ret: Type
    variadic: bool = False
    c_abi: bool = False

    def __str__(self) -> str:
        ps = ", ".join(str(p) for p in self.params)
        if self.variadic:
            ps = ps + ", ..." if ps else "..."
        if self.c_abi:
            return f"extern \"c\" fn({ps}) {self.ret}"
        return f"fn({ps}) {self.ret}"


def is_c_fn(t: "Type | None") -> bool:
    """``extern "c" fn(..)``: a C function pointer (phase 6a, D-333)."""
    return isinstance(t, FnType) and t.c_abi


def is_c_fn_option(t: "Type | None") -> bool:
    """``?extern "c" fn(..)``: null is ``None`` (phase 6a, D-333)."""
    return isinstance(t, EnumType) and t.niche and is_c_fn(variant_payload(t, SOME_VARIANT))


# ---------------------------------------------------------------------------
# Nominal types (identity equality)

_uid_counter = [0]


def _next_uid() -> int:
    _uid_counter[0] += 1
    return _uid_counter[0]


@dataclass(eq=False)
class ParamType(Type):
    """A ``comptime T: type`` parameter as the generic linear pre-check sees
    it (phase 4b, spec 6.2, decisions D-148): an opaque type named after the
    parameter, compared by identity, with no members and no layout.
    ``linear`` is True ("pre-checked with ``T`` linear") unless the body
    begins with ``comptime assert_free(T)``.  ``constraint`` is the
    ``InterfaceType`` of a constrained parameter ``comptime W: I`` (phase
    4g, decisions D-195): its values then have exactly ``I``'s members, and
    the definition check of the generic reports C006 for anything else;
    None for ``comptime T: type`` (duck typing).  ``item_of`` is set for the
    opaque type ``W.Item`` of a ``const Item: type`` member of ``W``'s
    interface: (the parameter, the member name)."""

    name: str
    linear: bool = True
    constraint: object = None
    uid: int = field(default_factory=_next_uid)
    item_of: object = None

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<param {self.name}#{self.uid}>"

    __hash__ = object.__hash__


# ---------------------------------------------------------------------------
# Interfaces (phase 4g, spec 3.5, decisions D-191..D-198)


class InterfaceMember:
    """One entry of an interface's member table (phase 4g, decisions D-192):
    ``name``, ``kind`` "fn" (a method) or "const" (an associated constant),
    ``decl`` the declaration whose signature it has (an ``ast.FnDecl`` /
    ``ast.ConstDecl``) and ``iface`` the interface that declares it (its
    signature is evaluated in that interface's module and environment);
    ``default_decl`` / ``default_iface`` the declaration with the default
    (a body or a value) and its interface, None for a required member.  A
    member reached twice through a diamond is one object.  ``has_error``:
    its signature failed to evaluate at its interface (reported there), so
    satisfaction never reports it again; ``default_value`` the value of a
    default constant (a ``resolve.ConstValue``), evaluated once at the
    interface; ``text`` the signature as messages print it
    (``fn flush(self: &mut Self) IoError!void``, ``const MAX: usize``)."""

    def __init__(self, name: str, kind: str, decl: object, iface: "InterfaceType"):
        self.name = name
        self.kind = kind
        self.decl = decl
        self.iface = iface
        self.default_decl: object = None
        self.default_iface: "InterfaceType | None" = None
        self.has_error = False
        self.default_value: object = None
        self.default_checked = False
        self.text = ""

    def has_default(self) -> bool:
        return self.default_decl is not None

    def __repr__(self) -> str:
        return f"<member {self.iface.name}.{self.name}>"


@dataclass(eq=False)
class InterfaceType(Type):
    """An interface (spec 3.5; phase 4g, decisions D-191, D-192): a
    ``type`` value of ``kind_of == .Interface``, nominal like a struct (one
    per evaluation of an ``interface`` expression; a memoized type
    constructor gives one per argument tuple).  It is never the type of a
    value: sema accepts it only as a ``comptime T: I`` constraint, in an
    embedding list, as the argument of ``satisfies``, in ``I.method(x)``
    and (4h) in ``dyn I``; a value position is N005.

    ``module`` / ``env`` are where its member signatures are evaluated
    (the defining ``resolve.ModuleScope`` and, inside a type constructor,
    its comptime bindings); ``node`` the ``ast.InterfaceType``; ``exported``
    / ``package_exported`` as for ``StructType``.  ``embeds`` are the
    embedded interfaces in listing order; ``members`` the member table in
    canonical order -- the embedded interfaces' tables first, in listing
    order and depth-first (a name reached through a diamond keeps its first
    position), then the own members in declaration order -- and ``by_name``
    its index.  ``self_param`` is ``Self`` as the definition sees it: an
    opaque ``ParamType`` constrained by this interface (default methods
    are checked with it, decisions D-196).  ``built``: the table is
    complete; ``has_error``: building it reported an error (C005, N005,
    T018), so satisfying it reports nothing more.  ``precheck_only``: its
    environment binds a value of the generic pre-check (a ``ParamType``,
    an opaque value), so it exists only for that pre-check and its default
    methods are not checked on their own (decisions D-199)."""

    name: str
    span: "Span | None" = None
    module: object = None
    node: object = None
    env: object = None
    exported: bool = False
    package_exported: bool = False
    embeds: list = field(default_factory=list)
    members: list = field(default_factory=list)
    by_name: dict = field(default_factory=dict)
    self_param: "ParamType | None" = None
    built: bool = False
    has_error: bool = False
    constructed: bool = False
    hygiene: int = 0
    precheck_only: bool = False
    uid: int = field(default_factory=_next_uid)
    # Phase 4h (decisions D-202, D-203): the slots of this interface's
    # function tables, set by sema the first time a view of it is used, and
    # the concrete types that have a table for it, in creation order (what
    # a `dyn I` may point to: the borrow checker's view of its pointee).
    view_layout: "ViewLayout | None" = None
    view_types: list = field(default_factory=list)

    def member(self, name: str) -> "InterfaceMember | None":
        return self.by_name.get(name)

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<interface {self.name}#{self.uid}>"

    __hash__ = object.__hash__


def is_interface(t: "Type | None") -> bool:
    return isinstance(t, InterfaceType)


class ViewLayout:
    """The slots of every function table of one interface (phase 4h,
    decisions D-202), as sema's ``Checker.view_layout`` chose them: one
    pointer per method callable through a view (``methods``, the member
    names in member-table order), then one field per constant readable
    through one (``consts``: the member name and the slot's type -- the
    constant's type, or ``&T`` to static data for a slice or aggregate),
    then one pointer per directly embedded interface (``embeds`` of them)
    to that interface's table for the same type.  Codegen lays a table out
    as the literal struct of these fields."""

    def __init__(self) -> None:
        self.methods: list[str] = []
        self.consts: list[tuple[str, "Type"]] = []
        self.embeds = 0
        # True if a method callable through a view takes a parameter that
        # holds a reference, or returns a pointer to memory that can hold
        # one (``exposes_ref_memory``): only then can code holding a view
        # store a reference into the memory behind it (decisions D-232).
        self.accepts_refs = False
        # Phase 5f (decisions D-265): the parameter types that make
        # ``accepts_refs`` true, in slot order (repeats kept), and whether a
        # return type does: a store through the view must pass a reference
        # in one of these parameters, so the memory behind the view
        # receives a loan only if it can hold a reference of one of their
        # pointee types (``ref_returns`` makes every store possible).
        self.ref_params: list["Type"] = []
        self.ref_returns = False
        # Phase 5c (decisions D-235): the members a ``linear dyn I`` calls
        # by value (``self: Self``, no other ``Self``), in member-table
        # order.  Their slots follow the embedded-table pointers, and only
        # the tables of types some ``linear dyn I(b)`` converts have them.
        self.consumers: list[str] = []

    def consumer_field(self, k: int) -> int:
        """The field index of consuming slot ``k`` (phase 5c)."""
        return len(self.methods) + len(self.consts) + self.embeds + k

    def const_field(self, k: int) -> int:
        """The field index of constant slot ``k``."""
        return len(self.methods) + k

    def embed_field(self, j: int) -> int:
        """The field index of the pointer to the table of embedded interface ``j``."""
        return len(self.methods) + len(self.consts) + j


@dataclass(frozen=True, eq=True)
class DynType(Type):
    """A ``dyn I`` view (spec 3.5 "`dyn I`", 4.4; phase 4h, decisions
    D-200..D-202): an erased reference to a value of some type satisfying
    the interface ``iface`` plus a pointer to that type's static function
    table for ``iface``.  ``mut`` is the receiver kind it was made from and
    is part of the type: ``dyn I`` (``mut``, made from ``&mut x``) calls
    ``&Self`` and ``&mut Self`` methods and is affine like ``&mut T``
    (D-006); ``dyn &I`` (made from ``&x``) calls only ``&Self`` methods and
    is free and copyable like ``&T``.  Compared by interface identity and
    ``mut``.  A view holds a reference, so it is a view type for the borrow
    rules (``is_view``): it borrows what it was made from while it lives
    and may be returned only under the single-parameter view rule (B004).
    Laid out as two pointers ``{ data, vtable }``; never plain data."""

    iface: "InterfaceType"
    mut: bool

    def __str__(self) -> str:
        name = str(self.iface)
        if "(" in name or " " in name:
            name = "(" + name + ")"  # `dyn (Iter(u8))`, as it is written
        if self.mut:
            return "dyn " + name
        return "dyn &" + name


@dataclass(frozen=True, eq=True)
class LinearDynType(Type):
    """A ``linear dyn I`` (spec 3.5 "`linear dyn I`"; phase 5c, decisions
    D-235..D-238): an owned, erased ``std.mem.Box(T)`` of some type ``T``
    satisfying ``iface`` that holds no reference, plus a pointer to ``T``'s
    function table for ``iface`` (with its consuming slots).  Always
    linear, never copyable; compared by interface identity only.  It holds
    the box's ``Allocator`` (``alloc``, std.mem's struct, not compared), so
    every type walk treats it like that struct: it carries the loans of the
    allocator the box came from, as ``Box(T)`` does.  Laid out as the
    literal struct ``{ data: ptr, alloc: Allocator, vtable: ptr }``."""

    iface: "InterfaceType"
    alloc: "Type | None" = field(default=None, compare=False, hash=False)

    def __str__(self) -> str:
        name = str(self.iface)
        if "(" in name or " " in name:
            name = "(" + name + ")"
        return "linear dyn " + name


def is_linear_dyn(t: "Type | None") -> bool:
    return isinstance(t, LinearDynType)


@dataclass(frozen=True, eq=True)
class ErasedType(Type):
    """The erased pointee of a view of the interface ``iface`` (phase 4h,
    decisions D-202, D-203): the type of the CIR place ``*w`` for a view
    ``w``, which only a ``cir.Ref`` (the D-006 reborrow of a view) ever
    names.  It stands for any of the types that have a table for ``iface``
    (``InterfaceType.view_types``): the borrow checker asks its questions
    of each of them.  It has no layout and no value."""

    iface: "InterfaceType"

    def __str__(self) -> str:
        return "{erased " + str(self.iface) + "}"


def is_dyn(t: "Type | None") -> bool:
    return isinstance(t, DynType)


def contains_dyn(t: "Type") -> bool:
    """A value of ``t`` holds a view (``t`` itself, a field, element or
    payload; not behind a reference)."""
    return _contains_dyn(t, set())


def _contains_dyn(t: "Type", visiting: set[int]) -> bool:
    if isinstance(t, DynType):
        return True
    if isinstance(t, LinearDynType):
        return True  # its allocator's `dyn &RawAllocator` (phase 5c)
    if isinstance(t, StructType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        return any(_contains_dyn(f.ty, visiting) for f in t.fields)
    if isinstance(t, EnumType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        return any(v.payload is not None and _contains_dyn(v.payload, visiting) for v in t.variants)
    if isinstance(t, TupleType):
        return any(_contains_dyn(e, visiting) for e in t.elems)
    if isinstance(t, ArrayType):
        return _contains_dyn(t.elem, visiting)
    return False


def constraint_of(t: "Type | None") -> "InterfaceType | None":
    """The interface a constrained type parameter of a definition check
    satisfies (``comptime W: Writer``), else None (decisions D-195)."""
    if isinstance(t, ParamType) and isinstance(t.constraint, InterfaceType):
        return t.constraint
    return None


def is_closed_param(t: "Type | None") -> bool:
    """A type parameter of a definition check whose members are known
    exactly (phase 4g, decisions D-196, D-199): a constrained ``comptime W:
    I`` (``I``'s members) or the opaque ``W.Item`` of a ``const Item: type``
    member (no members).  Its values are never duck-typed."""
    return isinstance(t, ParamType) and (isinstance(t.constraint, InterfaceType) or t.item_of is not None)


def contains_closed_param(t: "Type") -> bool:
    """``t`` mentions a closed type parameter (``W``, ``&W``, ``[]W.Item``,
    ``?W``; ``is_closed_param``)."""
    stack: list[Type] = [t]
    seen = 0
    while len(stack) > 0 and seen < 256:
        cur = stack.pop()
        seen += 1
        if is_closed_param(cur):
            return True
        if isinstance(cur, (RefType, RawPtrType)):
            stack.append(cur.pointee)
        elif isinstance(cur, (SliceType, ArrayType)):
            stack.append(cur.elem)
        elif isinstance(cur, TupleType):
            for e in cur.elems:
                stack.append(e)
        elif isinstance(cur, FnType):
            for p in cur.params:
                stack.append(p)
            stack.append(cur.ret)
        elif isinstance(cur, EnumType) and cur.builtin != "":
            for a in cur.args:
                if isinstance(a, Type):
                    stack.append(a)
    return False


def contains_open_param(t: "Type") -> bool:
    """``t`` mentions an unconstrained type parameter of the pre-check
    (``comptime T: type``, duck-typed) or its untyped value."""
    stack: list[Type] = [t]
    seen = 0
    while len(stack) > 0 and seen < 256:
        cur = stack.pop()
        seen += 1
        if isinstance(cur, AnyFreeType):
            return True
        if isinstance(cur, ParamType):
            if not is_closed_param(cur):
                return True
            continue
        if isinstance(cur, (RefType, RawPtrType)):
            stack.append(cur.pointee)
        elif isinstance(cur, (SliceType, ArrayType)):
            stack.append(cur.elem)
        elif isinstance(cur, TupleType):
            for e in cur.elems:
                stack.append(e)
        elif isinstance(cur, FnType):
            for p in cur.params:
                stack.append(p)
            stack.append(cur.ret)
        elif isinstance(cur, (StructType, EnumType)):
            if cur.precheck_only:
                return True
            if isinstance(cur, EnumType) and cur.builtin != "":
                for a in cur.args:
                    if isinstance(a, Type):
                        stack.append(a)
    return False


# ---------------------------------------------------------------------------
# Code as comptime values (phase 4e, spec 6.4, decisions D-170)


class MetaType(Type):
    """One of the built-in comptime-only free types of macros (phase 4e,
    spec 6.4, decisions D-170): ``Tokens`` (a token tree), ``Token``,
    ``Group`` and ``Span``.  Compared by identity: there is one instance of
    each (``TOKENS``, ``TOKEN``, ``GROUP``, ``SPAN``).  Values are the
    Python objects of ``macros.py`` (``MTokens``, ``MTok``, ``MGroup`` and a
    ``diagnostics.Span``); they never reach run-time code (C008)."""

    def __init__(self, name: str):
        self.name = name

    def __str__(self) -> str:
        return self.name

    def __repr__(self) -> str:
        return f"<type {self.name}>"


TOKENS = MetaType("Tokens")
TOKEN = MetaType("Token")
GROUP = MetaType("Group")
SPAN = MetaType("Span")

# The variants of the comptime enum ``AstKind`` (spec 6.4), in order.
AST_KIND_NAMES: tuple[str, ...] = ("Expr", "Stmt", "Block", "Item", "Type", "Pattern")


class AstType(Type):
    """``Ast(K)`` (phase 4e, spec 6.4, decisions D-170): a parsed piece of
    code of the ``AstKind`` ``kind`` (one of ``AST_KIND_NAMES``).  One
    memoized instance per kind (``ast_type``), compared by identity like the
    built-in ``Option`` / ``Result`` instances (D-067): ``Ast(.Expr)`` and
    ``Ast(.Type)`` are distinct types with no coercion between them.
    Comptime-only and free; a value is a ``macros.MAst``."""

    def __init__(self, kind: str):
        self.kind = kind

    def __str__(self) -> str:
        return "Ast(." + self.kind + ")"

    def __repr__(self) -> str:
        return f"<type Ast(.{self.kind})>"


AST_TYPES: dict[str, AstType] = {}


def ast_type(kind: str) -> AstType:
    """The one ``Ast(K)`` of the ``AstKind`` variant ``kind``."""
    t = AST_TYPES.get(kind)
    if t is None:
        t = AstType(kind)
        AST_TYPES[kind] = t
    return t


for _k in AST_KIND_NAMES:
    ast_type(_k)


def is_meta(t: "Type | None") -> bool:
    """``Tokens``, ``Token``, ``Group``, ``Span`` or an ``Ast(K)``."""
    return isinstance(t, MetaType) or isinstance(t, AstType)


def is_code_type(t: "Type | None") -> bool:
    """``Tokens`` or an ``Ast(K)``: what a macro returns (spec 6.4 "a
    comptime function whose parameters or return type are `Tokens` or
    `Ast(K)`")."""
    return t is TOKENS or isinstance(t, AstType)


# Phase 4b (decisions D-153): the most parts a structural type may have,
# counted as a tree (``type_parts``).  Sharing a part (`(T, T)` with `T`
# itself a pair) doubles the tree at each level, and every recursive query
# walks the tree, so sema reports C002 for a bigger type where it is made.
MAX_TYPE_PARTS = 4096


def type_parts(t: Type, limit: int) -> int:
    """The number of parts of ``t`` as a tree: one for each structural type
    (a reference, pointer, slice, array, tuple, fn type, ``?T``, ``E!T``) and
    for each leaf (a primitive, ``Range``, a struct, enum or type parameter,
    which are not expanded); the walk stops at ``limit + 1``."""
    count = 0
    stack: list[Type] = [t]
    while len(stack) > 0:
        cur = stack.pop()
        count += 1
        if count > limit:
            return count
        if isinstance(cur, TupleType):
            for el in cur.elems:
                stack.append(el)
        elif isinstance(cur, ArrayType) or isinstance(cur, SliceType):
            stack.append(cur.elem)
        elif isinstance(cur, RefType) or isinstance(cur, RawPtrType):
            stack.append(cur.pointee)
        elif isinstance(cur, FnType):
            for pt in cur.params:
                stack.append(pt)
            stack.append(cur.ret)
        elif isinstance(cur, EnumType) and (cur.builtin == "Option" or cur.builtin == "Result"):
            for a in cur.args:
                stack.append(a)
    return count


def contains_param(t: Type) -> bool:
    """``t`` mentions a ``ParamType`` (or the pre-check's untyped value):
    a type that only exists in the generic pre-check (decisions D-148)."""
    return _contains_param(t, set())


def _contains_param(t: Type, visiting: set[int]) -> bool:
    if isinstance(t, (ParamType, AnyFreeType)):
        return True
    if isinstance(t, (RefType, RawPtrType)):
        return _contains_param(t.pointee, visiting)
    if isinstance(t, (SliceType, ArrayType)):
        return _contains_param(t.elem, visiting)
    if isinstance(t, TupleType):
        return any(_contains_param(e, visiting) for e in t.elems)
    if isinstance(t, FnType):
        return any(_contains_param(p, visiting) for p in t.params) or _contains_param(t.ret, visiting)
    if isinstance(t, DynType):
        return t.iface.precheck_only  # a view of an interface a pre-check made (phase 4h)
    if isinstance(t, LinearDynType):
        return t.iface.precheck_only
    if isinstance(t, StructType):
        if t.precheck_only:
            return True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        return any(_contains_param(f.ty, visiting) for f in t.fields)
    if isinstance(t, EnumType):
        if t.precheck_only:
            return True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for a in t.args:
            if isinstance(a, Type) and _contains_param(a, visiting):
                return True
        return any(v.payload is not None and _contains_param(v.payload, visiting) for v in t.variants)
    return False


@dataclass(eq=False)
class StructField:
    """``is_pub``: readable everywhere; ``pub_package``: readable in the
    modules of the struct's package directory (``pub(package)``, D-104)."""

    name: str
    ty: Type
    span: "Span | None" = None
    is_pub: bool = False
    pub_package: bool = False


@dataclass(eq=False)
class ClosureInfo:
    """What makes a struct the type of a closure literal (spec 3.3,
    decisions D-091): the signature of its call and how the call takes the
    closure.  ``self_kind``:

    * ``"none"``: no captures; the call function has no receiver parameter,
      so it is itself a ``fn(params) ret`` (the closure coerces to that
      ``FnType``);
    * ``"ref"``: ``self: &Self`` (captures hold no ``&mut``);
    * ``"mut"``: ``self: &mut Self`` (a capture holds a ``&mut``);
    * ``"value"``: ``self: Self``: the closure is linear (it captures a
      linear value by move), so calling it consumes it (callable once).

    ``call`` is the ``hir.HFunction`` of the call (receiver first unless
    ``"none"``); ``modes[i]`` is the capture mode of field ``i`` ("move",
    "ref", "mut", as in ``ast.Capture``).  ``has_error``: a capture or a
    signature type failed to check (and was reported); sema adds no
    cascading errors for uses of such a closure."""

    params: tuple[Type, ...]
    ret: Type
    self_kind: str
    modes: list[str] = field(default_factory=list)
    call: object = None
    has_error: bool = False


@dataclass(eq=False)
class StructType(Type):
    """A nominal struct type.  Created by sema for each ``struct`` expression.

    ``fields`` is filled in after creation so that methods and fields can
    refer to the type itself.  ``assoc`` maps associated-item names (methods,
    associated functions, constants) to sema symbols (see sema.py).
    ``module`` is the defining module's ``resolve.ModuleScope`` (field
    visibility, L007 across modules; decisions D-086, D-087);
    ``pub_destructure``: code in other modules may destructure it too;
    ``package_destructure``: so may the modules of its package directory
    (``pub(package) destructure``, D-104);
    ``exported``: other modules can name it (it is bound by a ``pub`` const
    of its module whose enclosing types are exported too; D-089);
    ``package_exported``: the modules of its package can (a ``pub`` or
    ``pub(package)`` const names it, D-104).
    ``closure`` is set for the anonymous struct type of a closure literal
    (one field per capture, in capture order; spec 3.3, decisions D-091).
    """

    name: str
    declared_linear: bool = False
    fields: list[StructField] = field(default_factory=list)
    assoc: dict[str, object] = field(default_factory=dict)
    span: "Span | None" = None
    module: object = None
    # Phase 6a (spec 7.2, decisions D-330, D-331): ``@repr(c)`` -- fields in
    # declaration order at their C offsets; ``packed`` (``@repr(c,
    # packed)``): alignment 1, no padding.  ``is_union``: an untagged
    # ``union`` (spec 3, D-332) -- every member at offset 0, size the
    # largest member rounded up to the largest alignment (always C layout,
    # so ``repr_c`` is set too); writing a member is safe, reading one
    # ``unsafe``.
    repr_c: bool = False
    packed: bool = False
    is_union: bool = False
    pub_destructure: bool = False
    exported: bool = False
    closure: "ClosureInfo | None" = None
    package_destructure: bool = False
    package_exported: bool = False
    uid: int = field(default_factory=_next_uid)
    # Cached by ``struct_layout_info`` once the fields are complete.
    layout_info: "StructLayoutInfo | None" = None
    # Phase 4b (decisions D-146): made by evaluating a ``struct`` expression
    # in comptime code (a type constructor's result, named like its call:
    # ``Pair(i32, u8)``), whose associated items are declared lazily;
    # ``precheck_only``: made with a ``ParamType`` argument by the generic
    # pre-check, so it is never laid out or compiled.
    constructed: bool = False
    precheck_only: bool = False
    # A field (payload) holds a `type` value: the type is comptime-only
    # (phase 4b, spec 3.2's `Field`, decisions D-145).
    comptime_only: bool = False
    # Phase 4c (spec 3.2, decisions D-154): the reflection lists of this
    # type (``T.fields`` / ``T.decls`` as frozen comptime values), built
    # once per visibility class ("fields:all", "decls:public", ...) by
    # ``reflect.py`` and kept here next to ``layout_info``.
    reflect_cache: dict = field(default_factory=dict)
    # Phase 4f (decisions D-185): the qualified name its members' link
    # names start with when the type is bound to a `std.meta.gensym` name
    # (``hkey(qual, N)``), None for the type's own ``name``.
    link_base: "str | None" = None
    # Phase 4f (decisions D-185): the hygiene context of the expansion
    # that wrote the type (``ast.StructType.hygiene``), 0 for the user's.
    hygiene: int = 0
    # Phase 5b (decisions D-233): a std owner (``Box(T)``) -- each raw
    # pointer field owns exactly one block of its pointee type that no
    # other live value reaches, so the borrow checker treats the pointee as
    # if it were stored inline.
    owner: bool = False
    # Phase 5h (decisions D-279): a std struct declaring `SEALED_FIELDS` --
    # no reference can point into its fields (only std code could make one
    # and it does not), so for ``borrow.has_component`` the struct has no
    # components but itself (std.mem's `Allocator.depth`).
    sealed_fields: bool = False
    # Phase 6i review (decisions D-400): a std struct declaring
    # `INTERIOR_MUT` (`sync.Channel(T)`, `fiber.Inbox(T)`; `sync.Mutex(T)` and
    # `sync.RwLock(T)` through their guards, D-410) -- its methods
    # store values through a shared reference to it (raw pointers made
    # from `&Self` under its lock), so for the borrow checker memory behind
    # a `&` of it is writable like memory behind a `&mut`.
    interior: bool = False
    # Phase 5i (decisions D-284): ``kind_complete`` is set by sema once the
    # fields are final (the type left ``defining``; never on a
    # ``precheck_only`` type); then ``is_linear`` / ``contains_ref`` /
    # ``contains_mut_ref`` cache their answers in ``kind_cache`` ("linear",
    # "ref", "mut_ref").
    kind_complete: bool = False
    kind_cache: dict = field(default_factory=dict)
    # Phase 6d (spec 7.4, decisions D-350): ``@not_send`` on the type
    # expression (neither `Send` nor `Sync`), and the std-only overrides
    # ``@send(cond)`` / ``@sync(cond)``: "" (none), "true", "false", or
    # "pending" while sema has not evaluated the condition yet.
    not_send: bool = False
    send_attr: str = ""
    sync_attr: str = ""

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


def closure_info(t: "Type | None") -> "ClosureInfo | None":
    """The ``ClosureInfo`` of a closure literal's struct type, else None."""
    if isinstance(t, StructType):
        return t.closure
    return None


@dataclass(eq=False)
class EnumVariant:
    name: str
    payload: Type | None
    span: "Span | None" = None


class ErrorSource:
    """One contribution to an inferred error set (phase 3c, decisions
    D-124), recorded in the order the owner's body makes them.  ``kind``:

    * ``"enum"``: every variant of the user enum ``ty`` (a ``?`` on a
      ``ty!U`` value, or a ``ty`` value widened into the set: ``Err(e)``);
    * ``"set"``: every variant of the inferred set ``ty`` (the same, for a
      ``g.Error``: the set is flattened, never nested);
    * ``"name"``: the payload-less variant ``name`` (``error.Name``).

    ``span``: where (the ``?``, the widened value, the ``error.Name``)."""

    def __init__(self, kind: str, ty: "Type | None", name: str, span: "Span | None"):
        self.kind = kind
        self.ty = ty
        self.name = name
        self.span = span


class ErrorSetInfo:
    """What makes an ``EnumType`` the inferred error set ``fn_name.Error``
    of a function returning ``!T`` (spec 5.1; phase 3c, decisions D-124).
    ``owner`` is the function's ``resolve.FnSymbol``; ``sources`` the
    contributions of its body; ``resolved`` is set once ``variants`` holds
    the flattened union (sema's fixpoint).  ``has_error``: the owner's body
    reported errors, so the set may miss variants -- sema reports no
    unknown-variant or non-exhaustive errors against it (no cascades)."""

    def __init__(self, owner: object, fn_name: str):
        self.owner = owner
        self.fn_name = fn_name
        self.sources: list[ErrorSource] = []
        self.resolved = False
        self.has_error = False

    def add_source(self, kind: str, ty: "Type | None", name: str, span: "Span | None") -> None:
        """Record a contribution once (the first one of each type / name
        keeps its span)."""
        for s in self.sources:
            if s.kind == kind and s.ty is ty and s.name == name:
                return
        self.sources.append(ErrorSource(kind, ty, name, span))


# Inferred error sets print at most this many variant names.
MAX_SHOWN_ERROR_NAMES = 8


@dataclass(eq=False)
class EnumType(Type):
    """A nominal tagged union (phase 2b, decisions D-067).

    ``variants[k]`` is variant ``k``; its runtime tag value is ``k``
    (``tag_type``: the explicit ``enum(u8)`` type, else the smallest unsigned
    type holding every index).  A variant payload ``V(A, B)`` is the tuple
    ``(A, B)`` (D-040).

    The built-in ``Option(T)`` (``?T``) and ``Result(T, E)`` (``E!T``) are
    instances with ``builtin`` = ``"Option"`` / ``"Result"`` and ``args`` =
    ``(T,)`` / ``(T, E)``: ``Option`` is ``enum { Some(T), None }``,
    ``Result`` is ``enum { Ok(T), Err(E) }``.  Sema creates one instance per
    argument tuple (identity equality still works).  ``niche`` is True for
    ``Option`` of a reference: it is laid out as one pointer, null = None
    (spec 8.3).  ``?*T`` is not an ``EnumType``: it stays the nullable raw
    pointer ``RawPtrType(nullable=True)``, which has the same niche layout
    and which every enum operation treats as ``Option(*T)`` (see
    ``is_enum_like``)."""

    name: str
    declared_linear: bool = False
    variants: list[EnumVariant] = field(default_factory=list)
    tag_type: IntType | None = None
    assoc: dict[str, object] = field(default_factory=dict)
    span: "Span | None" = None
    module: object = None  # the defining resolve.ModuleScope (None: built-in)
    pub_destructure: bool = False  # matchable by value outside its module (D-087)
    # Other modules can name it, and so use its variants (as for StructType; D-089).
    exported: bool = False
    builtin: str = ""
    # `pub(package) destructure` / named by a `pub(package)` const (D-104).
    package_destructure: bool = False
    package_exported: bool = False
    args: tuple = ()
    niche: bool = False
    uid: int = field(default_factory=_next_uid)
    # Cached by ``enum_layout`` once the variants are complete.
    layout_cache: "EnumLayout | None" = None
    layout_known: bool = False
    # An inferred error set `f.Error` (phase 3c, decisions D-124).
    error_set: "ErrorSetInfo | None" = None
    # Phase 4b (decisions D-146): as for StructType.
    constructed: bool = False
    precheck_only: bool = False
    # A field (payload) holds a `type` value: the type is comptime-only
    # (phase 4b, spec 3.2's `Field`, decisions D-145).
    comptime_only: bool = False
    # Phase 4c (decisions D-154): ``T.variants`` / ``T.decls`` built once
    # (``reflect.py``), as for ``StructType.reflect_cache``.
    reflect_cache: dict = field(default_factory=dict)
    # Phase 4f (decisions D-185): the qualified name its members' link
    # names start with when the type is bound to a `std.meta.gensym` name
    # (``hkey(qual, N)``), None for the type's own ``name``.
    link_base: "str | None" = None
    # Phase 4f (decisions D-185): the hygiene context of the expansion
    # that wrote the type (``ast.StructType.hygiene``), 0 for the user's.
    hygiene: int = 0
    # Phase 5i (decisions D-284): as for StructType; also set on the
    # built-in Option / Result instances, whose variants are final at once.
    kind_complete: bool = False
    kind_cache: dict = field(default_factory=dict)
    # Phase 6d (decisions D-350): as for StructType.
    not_send: bool = False
    send_attr: str = ""
    sync_attr: str = ""

    def variant_index(self, name: str) -> int | None:
        for i, v in enumerate(self.variants):
            if v.name == name:
                return i
        return None

    def __str__(self) -> str:
        # The built-in instances print from their arguments, so that an
        # inferred error set inside one shows its variants once resolved.
        if self.builtin == "Option" and len(self.args) == 1:
            return option_name(self.args[0])
        if self.builtin == "Result" and len(self.args) == 2:
            return result_name(self.args[0], self.args[1])
        if self.error_set is not None and self.error_set.resolved:
            return error_set_text(self)
        return self.name

    def __repr__(self) -> str:
        return f"<enum {self.name}#{self.uid}>"

    __hash__ = object.__hash__


# Variant indices of the built-in enums (decisions D-067).
SOME_VARIANT = 0
NONE_VARIANT = 1
OK_VARIANT = 0
ERR_VARIANT = 1


def error_set_text(et: "EnumType") -> str:
    """A resolved inferred error set as shown in diagnostics and hovers:
    ``parse.Error { BadDigit, TooLong }`` (at most
    ``MAX_SHOWN_ERROR_NAMES`` names, then ``...``), ``parse.Error {}``
    when it is empty (decisions D-124)."""
    if len(et.variants) == 0:
        return et.name + " {}"
    names: list[str] = []
    for v in et.variants:
        if len(names) == MAX_SHOWN_ERROR_NAMES:
            names.append("...")
            break
        names.append(v.name)
    return et.name + " { " + ", ".join(names) + " }"


def is_error_set(t: "Type | None") -> bool:
    """An inferred error set ``f.Error`` (resolved or not)."""
    return isinstance(t, EnumType) and t.error_set is not None


def is_unresolved_error_set(t: "Type | None") -> bool:
    return isinstance(t, EnumType) and t.error_set is not None and not t.error_set.resolved


def collect_error_sets(t: "Type", out: list, seen: set[int]) -> None:
    """Append to ``out`` every inferred error set a value of ``t`` may hold
    or mention (through ``?T`` / ``E!T`` arguments, tuples, arrays,
    references, slices, raw pointers, fn types and closure captures); each
    set once.  A set's own variants are not searched: they come from user
    enums, which cannot name a set, and from flattened sets (D-124)."""
    if isinstance(t, EnumType):
        if t.uid in seen:
            return
        seen.add(t.uid)
        if t.error_set is not None:
            out.append(t)
            return
        for a in t.args:
            if isinstance(a, Type):
                collect_error_sets(a, out, seen)
        return
    if isinstance(t, (RefType, RawPtrType)):
        collect_error_sets(t.pointee, out, seen)
        return
    if isinstance(t, (SliceType, ArrayType)):
        collect_error_sets(t.elem, out, seen)
        return
    if isinstance(t, TupleType):
        for e in t.elems:
            collect_error_sets(e, out, seen)
        return
    if isinstance(t, FnType):
        for p in t.params:
            collect_error_sets(p, out, seen)
        collect_error_sets(t.ret, out, seen)
        return
    if isinstance(t, StructType) and t.closure is not None:
        if t.uid in seen:
            return
        seen.add(t.uid)
        for f in t.fields:
            collect_error_sets(f.ty, out, seen)
        for p in t.closure.params:
            collect_error_sets(p, out, seen)
        collect_error_sets(t.closure.ret, out, seen)


def option_name(payload: Type) -> str:
    """``?T`` as written; a payload that is itself an error union is
    parenthesized (``?(E!T)``)."""
    if isinstance(payload, EnumType) and payload.builtin == "Result":
        return "?(" + str(payload) + ")"
    return "?" + str(payload)


def result_name(ok: Type, err: Type) -> str:
    e = str(err)
    if isinstance(err, EnumType) and (err.builtin == "Result" or err.builtin == "Option"):
        e = "(" + e + ")"
    o = str(ok)
    if isinstance(ok, EnumType) and ok.builtin == "Result":
        o = "(" + o + ")"
    return e + "!" + o


def make_option(payload: Type) -> EnumType:
    """A new ``Option(payload)`` instance (sema memoizes them per program)."""
    et = EnumType(name=option_name(payload), builtin="Option", args=(payload,), tag_type=U8)
    et.variants = [EnumVariant("Some", payload), EnumVariant("None", None)]
    # ``?extern "c" fn`` uses the null pointer as `None` like ``?*T``
    # (phase 6a, D-333).
    et.niche = isinstance(payload, RefType) or is_c_fn(payload)
    et.kind_complete = True  # its variants are final (D-284)
    return et


def make_result(ok: Type, err: Type) -> EnumType:
    """A new ``Result(ok, err)`` instance (``err!ok``)."""
    et = EnumType(name=result_name(ok, err), builtin="Result", args=(ok, err), tag_type=U8)
    et.variants = [EnumVariant("Ok", ok), EnumVariant("Err", err)]
    et.kind_complete = True  # its variants are final (D-284)
    return et


def is_option(t: Type | None) -> bool:
    """``?T``: a built-in Option, or the nullable raw pointer ``?*T``."""
    if isinstance(t, EnumType):
        return t.builtin == "Option"
    return isinstance(t, RawPtrType) and t.nullable


def is_result(t: Type | None) -> bool:
    return isinstance(t, EnumType) and t.builtin == "Result"


def is_enum_like(t: Type | None) -> bool:
    """Types with variants: enums and ``?*T`` (= ``Option(*T)``)."""
    return isinstance(t, EnumType) or (isinstance(t, RawPtrType) and t.nullable)


def variant_count(t: Type) -> int:
    if isinstance(t, EnumType):
        return len(t.variants)
    if isinstance(t, RawPtrType) and t.nullable:
        return 2
    return 0


def variant_name(t: Type, k: int) -> str:
    if isinstance(t, EnumType):
        return t.variants[k].name
    if k == SOME_VARIANT:
        return "Some"
    return "None"


def variant_payload(t: Type, k: int) -> Type | None:
    """The payload type of variant ``k`` of ``t`` (None for a unit variant).
    The payload of ``?*T``'s ``Some`` is the non-null ``*T``."""
    if isinstance(t, EnumType):
        return t.variants[k].payload
    if isinstance(t, RawPtrType) and t.nullable and k == SOME_VARIANT:
        return RawPtrType(t.pointee, t.mut, False)
    return None


def variant_index_of(t: Type, name: str) -> int | None:
    if isinstance(t, EnumType):
        return t.variant_index(name)
    if isinstance(t, RawPtrType) and t.nullable:
        if name == "Some":
            return SOME_VARIANT
        if name == "None":
            return NONE_VARIANT
    return None


def tag_type_of(t: Type) -> IntType:
    """The integer type of ``t``'s discriminant (``cir.Discriminant``)."""
    if isinstance(t, EnumType) and t.tag_type is not None:
        return t.tag_type
    return U8


def is_niche(t: Type) -> bool:
    """Laid out as one pointer, null = the second variant (``None``)."""
    if isinstance(t, EnumType):
        return t.niche
    return isinstance(t, RawPtrType) and t.nullable


def default_tag_type(n_variants: int) -> IntType:
    if n_variants <= 256:
        return U8
    if n_variants <= 65536:
        return U16
    return U32


# ---------------------------------------------------------------------------
# Kind computation


def is_linear(t: Type) -> bool:
    """True if values of ``t`` must be consumed exactly once (spec 3, 4.5).

    ``visiting`` (here and in the other kind queries) holds every nominal
    type already explored by this query and is never emptied: one reached
    again -- through a pointer cycle, or a second time in a struct whose
    fields share a type -- adds nothing, because a True anywhere ends the
    whole query.  So each query is linear in the number of types.

    The answer for a struct or enum is cached (``kind_cache``, phase 5i,
    decisions D-284) when the query saw only final things: ``taint`` is set
    by anything that may still change -- a nominal not ``kind_complete``
    (being defined, an error set, a type made by comptime code, a
    ``precheck_only`` type), a ``ParamType`` (``linear`` is per pre-check)
    or an ``ErasedType`` (its view types grow).  A nominal reached inside
    a query uses its cached answer, which is exact (only a top-level answer
    is ever stored: an inner False may be partial, cut off by ``visiting``)."""
    if not isinstance(t, (StructType, EnumType, TupleType, ArrayType)):
        # A leaf, answered here without a walk (phase 5i).
        if isinstance(t, LinearDynType):
            return True
        if isinstance(t, ParamType):
            return t.linear
        return False
    nominal = isinstance(t, (StructType, EnumType)) and t.kind_complete
    if nominal:
        hit = t.kind_cache.get("linear")
        if hit is not None:
            return hit
    taint = [False]
    r = _is_linear(t, set(), taint)
    if nominal and not taint[0]:
        t.kind_cache["linear"] = r
    return r


def _is_linear(t: Type, visiting: set[int], taint: list[bool]) -> bool:
    if isinstance(t, LinearDynType):
        return True  # phase 5c: it owns a box
    if isinstance(t, StructType):
        if t.declared_linear:
            return True
        if t.kind_complete:
            hit = t.kind_cache.get("linear")
            if hit is not None:
                return hit
        else:
            taint[0] = True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for f in t.fields:
            if _is_linear(f.ty, visiting, taint):
                return True
        return False
    if isinstance(t, EnumType):
        if t.declared_linear:
            return True
        if t.kind_complete:
            hit = t.kind_cache.get("linear")
            if hit is not None:
                return hit
        else:
            taint[0] = True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for v in t.variants:
            if v.payload is not None and _is_linear(v.payload, visiting, taint):
                return True
        return False
    if isinstance(t, TupleType):
        for e in t.elems:
            if _is_linear(e, visiting, taint):
                return True
        return False
    if isinstance(t, ArrayType):
        return t.length > 0 and _is_linear(t.elem, visiting, taint)
    if isinstance(t, ParamType):
        taint[0] = True
        return t.linear  # the pre-check's opaque `T` (decisions D-148)
    # Primitives, references, raw pointers, slices, fn types: free.
    return False


def is_copyable(t: Type) -> bool:
    """True if a by-value use copies (bitwise) rather than moves.

    Free types are copyable except ``&mut T`` (and aggregates containing one),
    which are moved like affine values: no obligation to consume, but no reuse
    after a move.
    """
    if isinstance(t, IntType) or isinstance(t, BoolType) or isinstance(t, RangeType) or isinstance(t, FloatType):
        return True  # the common case, without the two walks (phase 5e, D-253)
    if isinstance(t, RefType):
        return not t.mut
    return not is_linear(t) and not contains_mut_ref(t)


def is_affine(t: Type) -> bool:
    """Free but not copyable (``&mut T`` or an aggregate holding one)."""
    return not is_linear(t) and contains_mut_ref(t)


def contains_mut_ref(t: Type) -> bool:
    """True if a value of ``t`` holds a ``&mut`` (a ``[]mut`` slice, a view
    made from ``&mut``); cached as for ``is_linear`` (D-284)."""
    if not isinstance(t, (StructType, EnumType, TupleType, ArrayType)):
        # A leaf, answered here without a walk (phase 5i).
        if isinstance(t, (RefType, DynType, SliceType)):
            return t.mut
        return False
    nominal = isinstance(t, (StructType, EnumType)) and t.kind_complete
    if nominal:
        hit = t.kind_cache.get("mut_ref")
        if hit is not None:
            return hit
    taint = [False]
    r = _contains_mut_ref(t, set(), taint)
    if nominal and not taint[0]:
        t.kind_cache["mut_ref"] = r
    return r


def _contains_mut_ref(t: Type, visiting: set[int], taint: list[bool]) -> bool:
    if isinstance(t, RefType):
        return t.mut
    if isinstance(t, DynType):
        return t.mut  # a view made from `&mut x` is affine (phase 4h, D-200)
    if isinstance(t, SliceType):
        return t.mut  # `[]mut T` is affine like `&mut T` (phase 5b)
    if isinstance(t, StructType):
        if t.kind_complete:
            hit = t.kind_cache.get("mut_ref")
            if hit is not None:
                return hit
        else:
            taint[0] = True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for f in t.fields:
            if _contains_mut_ref(f.ty, visiting, taint):
                return True
        return False
    if isinstance(t, EnumType):
        if t.kind_complete:
            hit = t.kind_cache.get("mut_ref")
            if hit is not None:
                return hit
        else:
            taint[0] = True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for v in t.variants:
            if v.payload is not None and _contains_mut_ref(v.payload, visiting, taint):
                return True
        return False
    if isinstance(t, TupleType):
        for e in t.elems:
            if _contains_mut_ref(e, visiting, taint):
                return True
        return False
    if isinstance(t, ArrayType):
        return _contains_mut_ref(t.elem, visiting, taint)
    if isinstance(t, ParamType):
        taint[0] = True
    return False


# ---------------------------------------------------------------------------
# Send and Sync (phase 6d, spec 7.4, decisions D-350)


def is_send(t: Type) -> bool:
    """``T.send`` (spec 7.4): values of ``t`` may move to another thread.
    A type is `Send` unless it holds a raw pointer (``?*T`` included), a
    ``dyn`` view, an opaque type parameter or a ``@not_send`` type; ``&T``
    and ``[]T`` are `Send` iff ``T`` is `Sync`, ``&mut T`` and ``[]mut T``
    iff ``T`` is `Send`.  A std ``@send(cond)`` decides for its type.  The
    walk has a visited set: a nominal type reached again (or still being
    defined) counts as `Send`; answers are cached like ``is_linear``."""
    return send_sync_problem(t, "send") == ""


def is_sync(t: Type) -> bool:
    """``T.sync`` (spec 7.4): ``&T`` may be shared between threads.  A
    type is `Sync` when it is free and holds no interior mutability -- no
    raw pointer, no ``dyn`` view, no ``@not_send`` part, every reference's
    target `Sync` -- or when a std ``@sync(cond)`` says so (the std sync
    types, ``Env``, ``Allocator``).  A linear type is `Sync` only by such
    an attribute."""
    return send_sync_problem(t, "sync") == ""


def send_sync_problem(t: Type, query: str, taint_out: "list[bool] | None" = None, strict: bool = False) -> str:
    """Why ``t`` is not `Send` (``query`` "send") or not `Sync` ("sync"):
    "" when it is, else a short phrase naming the first part that is not
    (for C011's messages).  Cached per nominal type and query when the
    walk saw only final types (``kind_cache``, D-284).  ``taint_out[0]``
    is set when the answer rested on a type still being defined or on a
    pending ``@send`` / ``@sync``, and ``taint_out[1]`` (if present) when
    on a pending one (D-359)."""
    if strict:
        return _send_sync(t, query, set(), [False], 0, True)
    nominal = isinstance(t, (StructType, EnumType)) and t.kind_complete
    if nominal:
        assert isinstance(t, (StructType, EnumType))
        hit = t.kind_cache.get(query)
        if hit is not None:
            return hit
    taint = [False, False]
    r = _send_sync(t, query, set(), taint, 0)
    if nominal and not taint[0]:
        assert isinstance(t, (StructType, EnumType))
        t.kind_cache[query] = r
    if taint_out is not None and taint[0]:
        taint_out[0] = True
    if taint_out is not None and len(taint_out) > 1 and taint[1]:
        taint_out[1] = True
    return r


# Deeper type nesting than this is answered conservatively ("not Send").
MAX_SEND_DEPTH = 512


def _send_sync(t: Type, query: str, visiting: set[int], taint: list[bool], depth: int, strict: bool = False) -> str:
    """``strict`` (the borrow checker, for memory reached through a
    parameter, D-353): an ``@send`` / ``@sync`` override of a view type is
    not trusted -- the loans it holds are not visible there -- so its parts
    are walked instead."""
    if depth > MAX_SEND_DEPTH:
        return f"`{t}` is nested too deeply to be checked"
    if isinstance(t, RawPtrType):
        return f"the raw pointer `{t}`"
    if isinstance(t, (DynType, LinearDynType, ErasedType)):
        return f"the view `{t}`"
    if isinstance(t, ParamType):
        taint[0] = True
        return f"the opaque type parameter `{t}`"
    if isinstance(t, RefType):
        inner = "sync"
        if t.mut and query == "send":
            inner = "send"
        why = _send_sync(t.pointee, inner, visiting, taint, depth + 1, strict)
        if why != "":
            return f"`{t}`, whose target is not {_query_word(inner)} ({why})"
        return ""
    if isinstance(t, SliceType):
        inner = "sync"
        if t.mut and query == "send":
            inner = "send"
        why = _send_sync(t.elem, inner, visiting, taint, depth + 1, strict)
        if why != "":
            return f"`{t}`, whose elements are not {_query_word(inner)} ({why})"
        return ""
    if isinstance(t, ArrayType):
        return _send_sync(t.elem, query, visiting, taint, depth + 1, strict)
    if isinstance(t, TupleType):
        for e in t.elems:
            why = _send_sync(e, query, visiting, taint, depth + 1, strict)
            if why != "":
                return why
        return ""
    if isinstance(t, (StructType, EnumType)):
        if t.not_send:
            return f"`{t}`, which is `@not_send`"
        attr = t.send_attr
        if query == "sync":
            attr = t.sync_attr
        if attr == "true" and strict and contains_ref(t):
            attr = ""
        if attr == "true":
            return ""
        if attr == "false":
            return f"`{t}`, which is not {_query_word(query)}"
        if attr == "pending":
            taint[0] = True
            if len(taint) > 1:
                taint[1] = True  # rests on a pending condition (D-359)
            return ""  # in progress counts as `Send` (sema resolves it)
        if t.kind_complete and not strict:
            hit = t.kind_cache.get(query)
            if hit is not None:
                return hit
        elif not t.kind_complete:
            taint[0] = True
        key = t.uid * 2
        if query == "sync":
            key += 1
        if key in visiting:
            return ""  # a type in progress counts as `Send` / `Sync`
        visiting.add(key)
        if query == "sync" and is_linear(t):
            return f"`{t}`, which is linear (only free types and the std sync types are `Sync`)"
        if isinstance(t, StructType):
            for f in t.fields:
                why = _send_sync(f.ty, query, visiting, taint, depth + 1, strict)
                if why != "":
                    return why
            return ""
        for v in t.variants:
            if v.payload is not None:
                why = _send_sync(v.payload, query, visiting, taint, depth + 1, strict)
                if why != "":
                    return why
        return ""
    # Primitives, ranges, vectors, `fn` types, comptime-only types: plain
    # values with no shared state.
    return ""


def _query_word(query: str) -> str:
    if query == "send":
        return "`Send`"
    return "`Sync`"


def contains_ref(t: Type) -> bool:
    """True if a value of ``t`` holds a reference (``&T``/``&mut T``/slice);
    cached as for ``is_linear`` (D-284)."""
    if not isinstance(t, (StructType, EnumType, TupleType, ArrayType, ErasedType)):
        # A leaf, answered here without a walk (phase 5i).
        return isinstance(t, (RefType, SliceType, DynType, LinearDynType))
    nominal = isinstance(t, (StructType, EnumType)) and t.kind_complete
    if nominal:
        hit = t.kind_cache.get("ref")
        if hit is not None:
            return hit
    taint = [False]
    r = _contains_ref(t, set(), taint)
    if nominal and not taint[0]:
        t.kind_cache["ref"] = r
    return r


def exposes_ref_memory(t: Type) -> bool:
    """True if a value of ``t`` holds a pointer (reference, slice, raw
    pointer or view) to memory that can hold a reference: a callee given
    such a value could store a reference there.  A ``dyn`` view counts
    always (conservatively).  ``*mut u8`` does not (phase 5b, decisions
    D-232)."""
    return _exposes_ref_memory(t, set())


def _exposes_ref_memory(t: Type, visiting: set[int]) -> bool:
    if isinstance(t, DynType):
        return True
    if isinstance(t, LinearDynType):
        return True  # its allocator's view (phase 5c)
    if isinstance(t, (RefType, RawPtrType)):
        return contains_ref(t.pointee) or _exposes_ref_memory(t.pointee, visiting)
    if isinstance(t, SliceType):
        return contains_ref(t.elem) or _exposes_ref_memory(t.elem, visiting)
    if isinstance(t, StructType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for f in t.fields:
            if _exposes_ref_memory(f.ty, visiting):
                return True
        return False
    if isinstance(t, EnumType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for v in t.variants:
            if v.payload is not None and _exposes_ref_memory(v.payload, visiting):
                return True
        return False
    if isinstance(t, TupleType):
        for e in t.elems:
            if _exposes_ref_memory(e, visiting):
                return True
        return False
    if isinstance(t, ArrayType):
        return _exposes_ref_memory(t.elem, visiting)
    return False


def is_view(t: Type) -> bool:
    """A *view type* (spec 4.4, decisions D-097): a user-declared struct or
    enum (not a closure, not the built-in ``?T`` / ``E!T``) with a field or
    payload that holds a reference.  Returning one requires all of its
    borrows to come from one single reference parameter (B004).  A ``dyn
    I`` view is one too (spec 3.5 "Borrowing"; phase 4h, decisions D-200)."""
    if isinstance(t, DynType):
        return True
    if isinstance(t, LinearDynType):
        return True  # it holds its box's allocator, as `Box(T)` does (phase 5c)
    if isinstance(t, StructType):
        return t.closure is None and contains_ref(t)
    if isinstance(t, EnumType):
        return t.builtin == "" and contains_ref(t)
    return False


def contains_view(t: Type) -> bool:
    """True if a value of ``t`` holds a view type anywhere: ``t`` itself, a
    field, element or payload, or the pointee of a reference in it."""
    return _contains_view(t, set())


def _contains_view(t: Type, visiting: set[int]) -> bool:
    if isinstance(t, DynType):
        return True
    if isinstance(t, LinearDynType):
        return True
    if isinstance(t, RefType):
        return _contains_view(t.pointee, visiting)
    if isinstance(t, SliceType):
        return _contains_view(t.elem, visiting)
    if isinstance(t, StructType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        if is_view(t):
            return True
        return any(_contains_view(f.ty, visiting) for f in t.fields)
    if isinstance(t, EnumType):
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        if is_view(t):
            return True
        return any(v.payload is not None and _contains_view(v.payload, visiting) for v in t.variants)
    if isinstance(t, TupleType):
        return any(_contains_view(e, visiting) for e in t.elems)
    if isinstance(t, ArrayType):
        return _contains_view(t.elem, visiting)
    return False


def _contains_ref(t: Type, visiting: set[int], taint: list[bool]) -> bool:
    if isinstance(t, (RefType, SliceType, DynType)):
        return True
    if isinstance(t, LinearDynType):
        return True  # its allocator's view (phase 5c)
    if isinstance(t, ErasedType):
        # A view's erased pointee: one of the types with a table for its
        # interface (phase 4h, D-203).  That list grows: never cached.
        taint[0] = True
        if t.iface.uid in visiting:
            return False
        visiting.add(t.iface.uid)
        for vt in t.iface.view_types:
            if _contains_ref(vt, visiting, taint):
                return True
        return False
    if isinstance(t, StructType):
        if t.kind_complete:
            hit = t.kind_cache.get("ref")
            if hit is not None:
                return hit
        else:
            taint[0] = True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for f in t.fields:
            if _contains_ref(f.ty, visiting, taint):
                return True
        return False
    if isinstance(t, EnumType):
        if t.kind_complete:
            hit = t.kind_cache.get("ref")
            if hit is not None:
                return hit
        else:
            taint[0] = True
        if t.uid in visiting:
            return False
        visiting.add(t.uid)
        for v in t.variants:
            if v.payload is not None and _contains_ref(v.payload, visiting, taint):
                return True
        return False
    if isinstance(t, TupleType):
        for e in t.elems:
            if _contains_ref(e, visiting, taint):
                return True
        return False
    if isinstance(t, ArrayType):
        return _contains_ref(t.elem, visiting, taint)
    if isinstance(t, ParamType):
        taint[0] = True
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
# LLVM also counts a type's size in bits in 64 bits, so the bound is
# 2^61 - 1 bytes: `?[1 << 61]u8` aborted LLVM (phase 5b review, D-234).
MAX_OBJECT_SIZE = (1 << 61) - 1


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


def _int_align(bits: int) -> int:
    if bits <= 8:
        return 1
    if bits <= 16:
        return 2
    if bits <= 32:
        return 4
    if bits <= 64:
        return 8
    return 16


class SizeAlign:
    """A size and an alignment in bytes; both -1 if the type has no runtime
    layout (yet)."""

    def __init__(self, size: int, align: int):
        self.size = size
        self.align = align


NO_LAYOUT = SizeAlign(-1, -1)


def align_of(t: Type) -> int:
    """ABI alignment in bytes, or -1 if ``t`` has no runtime layout yet."""
    return layout_of(t).align


def size_of(t: Type) -> int:
    """Size in bytes (a multiple of the alignment), or -1 if ``t`` has no
    runtime layout yet.  Matches the LLVM layout codegen emits: structs in
    ``struct_field_order``, tuples in declaration order, each field at its
    alignment."""
    return layout_of(t).size


def layout_of(t: Type) -> SizeAlign:
    """Size and alignment of ``t`` in one pass over the type.  Structs and
    enums cache their layout (``StructType.layout_info``,
    ``EnumType.layout_cache``), so the work is linear in the number of
    distinct types even for deeply nested ``????T`` or struct chains (each
    level would otherwise compute its payload's layout once for the size and
    once for the alignment).  Layouts are only asked for once every struct
    and enum is complete (sema's ``layout_ready``, then codegen)."""
    if isinstance(t, IntType):
        a = _int_align(t.bits)
        return SizeAlign(_round_up((t.bits + 7) // 8, a), a)
    if isinstance(t, RangeType):
        return layout_of(t.base)
    if isinstance(t, BoolType):
        return SizeAlign(1, 1)
    if isinstance(t, FloatType):
        return SizeAlign(t.bits // 8, t.bits // 8)
    if isinstance(t, (RefType, RawPtrType, FnType)):
        return SizeAlign(POINTER_BITS // 8, POINTER_BITS // 8)
    if isinstance(t, SliceType) or isinstance(t, DynType):
        # A slice `{ ptr, len }`; a view `{ data, vtable }` (phase 4h, D-200).
        return SizeAlign(2 * (POINTER_BITS // 8), POINTER_BITS // 8)
    if isinstance(t, (VoidType, NeverType)):
        return SizeAlign(0, 1)
    if isinstance(t, VectorType):
        # Spec 3.6 (decisions D-319): the same on every target; a mask is
        # bit-packed.  Matches LLVM's `<N x T>` / `<N x i1>` ABI size and
        # alignment on both supported triples (test_simd.LayoutTests).
        if t.is_mask():
            n = (t.lanes + 7) // 8
            return SizeAlign(n, n)
        n = t.lanes * (lane_bits(t) // 8)
        return SizeAlign(n, n)
    if isinstance(t, LinearDynType):
        # `{ data, alloc, vtable }` (phase 5c, decisions D-237).
        if t.alloc is None:
            return NO_LAYOUT
        ptr = SizeAlign(POINTER_BITS // 8, POINTER_BITS // 8)
        return _record_layout([ptr, layout_of(t.alloc), ptr])
    if isinstance(t, StructType):
        info = struct_layout_info(t)
        return SizeAlign(info.size, info.align)
    if isinstance(t, TupleType):
        parts: list[SizeAlign] = []
        for e in t.elems:
            parts.append(layout_of(e))
        return _record_layout(parts)
    if isinstance(t, ArrayType):
        el = layout_of(t.elem)
        if el.size < 0 or el.align < 0:
            return NO_LAYOUT
        return SizeAlign(t.length * el.size, el.align)
    if isinstance(t, EnumType):
        lay = enum_layout(t)
        if lay is None:
            return NO_LAYOUT
        return SizeAlign(lay.size, lay.align)
    return NO_LAYOUT


def _record_layout(parts: list[SizeAlign]) -> SizeAlign:
    """Fields laid out in the given order, each at its alignment."""
    offset = 0
    best = 1
    for p in parts:
        if p.size < 0 or p.align < 0:
            return NO_LAYOUT
        offset = _round_up(offset, p.align) + p.size
        if p.align > best:
            best = p.align
    return SizeAlign(_round_up(offset, best), best)


class EnumLayout:
    """Memory layout of a tagged enum (spec 8.3, decisions D-067): the tag
    (``tag_type``) at offset 0, then the payload area -- ``units`` integers
    of ``unit_bits`` bits each (``unit_bits // 8`` = the largest payload
    alignment) at ``payload_offset`` -- so the LLVM type is the literal
    struct ``{ iTAG, [units x iUNIT] }`` (just ``{ iTAG }`` without
    payload bytes).  A niche enum (``is_niche``) is one pointer instead."""

    def __init__(self, tag: IntType, unit_bits: int, units: int, payload_offset: int,
                 size: int, align: int):
        self.tag = tag
        self.unit_bits = unit_bits
        self.units = units
        self.payload_offset = payload_offset
        self.size = size
        self.align = align


def enum_layout(t: EnumType) -> EnumLayout | None:
    """The layout of ``t``, or None if a payload has no layout yet (cached
    on ``t``, see ``layout_of``; None is never cached: an inferred error
    set has no layout until it is resolved, D-124, and neither has an
    ``E!T`` holding one)."""
    if t.layout_known:
        return t.layout_cache
    if t.error_set is not None and not t.error_set.resolved:
        return None
    lay = _compute_enum_layout(t)
    if lay is None:
        return None
    t.layout_cache = lay
    t.layout_known = True
    return lay


def _compute_enum_layout(t: EnumType) -> EnumLayout | None:
    tag = tag_type_of(t)
    tag_lay = layout_of(tag)
    if t.niche:
        n = POINTER_BITS // 8
        return EnumLayout(tag, 0, 0, 0, n, n)
    payload_align = 1
    payload_size = 0
    for v in t.variants:
        if v.payload is None:
            continue
        pl = layout_of(v.payload)
        if pl.align < 0 or pl.size < 0:
            return None
        if pl.align > payload_align:
            payload_align = pl.align
        if pl.size > payload_size:
            payload_size = pl.size
    if payload_size == 0:
        return EnumLayout(tag, 0, 0, 0, tag_lay.size, tag_lay.align)
    units = (payload_size + payload_align - 1) // payload_align
    offset = _round_up(tag_lay.size, payload_align)
    align = tag_lay.align
    if payload_align > align:
        align = payload_align
    size = _round_up(offset + units * payload_align, align)
    return EnumLayout(tag, payload_align * 8, units, offset, size, align)


class StructLayoutInfo:
    """``order``: declaration indices in memory order; ``size``/``align``
    in bytes (-1 without a layout).  Cached on ``StructType.layout_info``."""

    def __init__(self, order: list[int], size: int, align: int):
        self.order = order
        self.size = size
        self.align = align
        # ``offsets[i]``: the byte offset of declaration field ``i`` (empty
        # without a layout).
        self.offsets: list[int] = []


def struct_layout_info(st: StructType) -> StructLayoutInfo:
    if st.layout_info is not None:
        return st.layout_info
    fields: list[SizeAlign] = []
    for f in st.fields:
        fields.append(layout_of(f.ty))
    n = len(st.fields)
    order: list[int] = []
    if st.is_union:
        # Every member at offset 0 (phase 6a, D-332).
        size = 0
        best = 1
        for fl in fields:
            if fl.size < 0 or fl.align < 0:
                info0 = StructLayoutInfo(list(range(n)), -1, -1)
                return info0
            if fl.size > size:
                size = fl.size
            if fl.align > best:
                best = fl.align
        offs: list[int] = []
        for i in range(n):
            order.append(i)
            offs.append(0)
        info = StructLayoutInfo(order, _round_up(size, best), best)
        info.offsets = offs
        st.layout_info = info
        return info
    if st.packed:
        # `@repr(c, packed)`: declaration order, no padding, alignment 1.
        offset = 0
        offs = []
        for i in range(n):
            fl = fields[i]
            if fl.size < 0 or fl.align < 0:
                return StructLayoutInfo(list(range(n)), -1, -1)
            order.append(i)
            offs.append(offset)
            offset += fl.size
        info = StructLayoutInfo(order, offset, 1)
        info.offsets = offs
        st.layout_info = info
        return info
    if st.repr_c:
        for i in range(n):
            order.append(i)
    else:
        distinct: list[int] = []
        for fl in fields:
            if fl.align not in distinct:
                distinct.append(fl.align)
        distinct.sort(reverse=True)
        for a in distinct:
            for i in range(n):
                if fields[i].align == a:
                    order.append(i)
    parts: list[SizeAlign] = []
    for i in order:
        parts.append(fields[i])
    whole = _record_layout(parts)
    info = StructLayoutInfo(order, whole.size, whole.align)
    if whole.size >= 0:
        offs = []
        for i in range(n):
            offs.append(0)
        offset = 0
        for i in order:
            offset = _round_up(offset, fields[i].align)
            offs[i] = offset
            offset += fields[i].size
        info.offsets = offs
    st.layout_info = info
    return info


def field_offset(st: StructType, index: int) -> int:
    """The byte offset of declaration field ``index`` (-1 without a
    layout); 0 for every member of a union."""
    info = struct_layout_info(st)
    if index < 0 or index >= len(info.offsets):
        return -1
    return info.offsets[index]


def misaligned_field(st: StructType, index: int) -> bool:
    """A field of a ``@repr(c, packed)`` struct whose type needs an
    alignment above 1 (phase 6a, D-331): the struct itself is only
    1-aligned, so the field may sit at any address and no reference to it
    may exist (codegen accesses it with ``align 1``)."""
    if not st.packed:
        return False
    return align_of(st.fields[index].ty) > 1


def struct_field_order(st: StructType) -> list[int]:
    """Declaration indices in memory order: descending alignment, stable for
    equal alignment; declaration order for ``repr_c`` structs (D-010)."""
    order: list[int] = []
    for i in struct_layout_info(st).order:
        order.append(i)
    return order


def _round_up(n: int, align: int) -> int:
    if align <= 1:
        return n
    return (n + align - 1) // align * align


def is_plain_data(t: Type) -> bool:
    """Types ``@bit_cast`` accepts (decisions D-061): integers, floats, raw
    pointers, and arrays of them -- every bit pattern of the right size is
    meaningful and there is no padding.  Also C function pointers
    ``extern "c" fn(..)`` and ``?extern "c" fn(..)`` (phase 6a review,
    D-339): pointer-sized like ``*T``; a non-null result is the unsafe
    caller's promise, as for a raw pointer it dereferences."""
    if isinstance(t, (IntType, FloatType, RawPtrType)):
        return True
    if is_c_fn(t) or is_c_fn_option(t):
        return True
    if isinstance(t, ArrayType):
        return is_plain_data(t.elem)
    return False
