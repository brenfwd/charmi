"""Typed, desugared HIR: the output of sema, the input of lowering (spec 8.1 step 4).

One ``HFunction`` exists per monomorphized function instance.  HIR is fully
explicit; lowering never has to consult the AST or re-derive types:

* every expression has ``ty`` (a ``types.Type``, never comptime-only except in
  comptime contexts that lowering does not see) and ``span``;
* names are resolved to ``HLocal`` objects or function symbols;
* tuple fields are ``HField`` with the element index (``name`` "0", "1",
  ...); slice halves are ``HField`` index 0 (``ptr``, ``*T``) and 1 (``len``,
  ``usize``) of a slice value; array elements are ``HIndex`` (constant index
  in phase 2a, decisions D-057);
* method calls are plain ``HCall`` with the receiver adjustment explicit
  (``HAddrOf`` for auto-borrow, ``HDeref`` for auto-deref, the bare place
  for by-value ``self``);
* field access through references is ``HField(HDeref(r), ...)``;
* integer literals have a concrete integer type; constant expressions have
  been folded to literals;
* implicit coercions are explicit ``HCoerce`` nodes;
* arithmetic ops carry their checked/wrapping flavour in ``op``.

Value categories: ``HLocalRef``, ``HField`` / ``HIndex`` (of a place),
``HDeref`` are *places*; everything else is a value.  Lowering decides copy vs move from the
type: ``types.is_copyable(ty)`` -> copy, else move.

``HExprStmt`` marks a value that is discarded (lowering emits ``Discard`` so
the linearity checker can report L006).  ``HLet`` with ``HPatWild`` likewise.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .diagnostics import Span
from .types import StructType, Type


# ---------------------------------------------------------------------------
# Symbols


@dataclass(eq=False)
class HLocal:
    """A local binding (parameter, let/var, pattern binding).  Unique per binding."""

    name: str
    ty: Type
    mutable: bool  # `var` (assignable, `&mut`-borrowable); params and `let` are not
    span: Span  # where the binding was introduced (for "created here" labels)
    is_param: bool = False
    id: int = -1  # assigned by sema, unique within the function

    def __repr__(self) -> str:
        return f"<local {self.name}#{self.id}: {self.ty}>"


@dataclass(eq=False)
class HExtern:
    """An ``extern "c"`` function declaration."""

    name: str  # link name
    params: list[Type]
    ret: Type
    variadic: bool
    span: Span
    abi: str = "c"


@dataclass(eq=False)
class HFunction:
    """A monomorphized function instance with a typed body."""

    name: str  # display name, e.g. "Ticket.redeem"
    symbol: str  # link name, e.g. "main" or "charmi.Ticket.redeem"
    params: list[HLocal]
    ret: Type
    body: "HBlock | None"  # filled in after signatures are known
    span: Span  # whole declaration
    is_unsafe: bool = False
    is_pub: bool = False
    is_export: bool = False  # @export / main: external linkage
    owner: StructType | None = None  # struct whose body declares this fn
    locals: list[HLocal] = field(default_factory=list)  # every local incl. params

    def __repr__(self) -> str:
        return f"<fn {self.name}>"


@dataclass
class HProgram:
    functions: list[HFunction]
    externs: list[HExtern]
    structs: list[StructType]
    main: HFunction | None
    link_libs: list[str] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Expressions


@dataclass(eq=False)
class HExpr:
    ty: Type
    span: Span


@dataclass(eq=False)
class HIntLit(HExpr):
    value: int  # already range-checked against ty
    # Written as a char/byte literal ('a' : u32, b'a' : u8).  It has no
    # implicit conversion (spec 3.4), but `as` converts it to any integer
    # type containing its value (decisions D-062); sema only.
    is_char: bool = False


@dataclass(eq=False)
class HFloatLit(HExpr):
    """A float constant (``ty`` f32/f64; an f32 value is already rounded to
    f32 precision).  ``comptime_float`` only inside sema (decisions D-056)."""

    value: float


@dataclass(eq=False)
class HNullLit(HExpr):
    """``null``: the null value of a nullable raw pointer type ``?*T``
    (decisions D-060)."""


@dataclass(eq=False)
class HBoolLit(HExpr):
    value: bool


@dataclass(eq=False)
class HStrLit(HExpr):
    """Type ``&[N]u8`` with ``N = len(value)`` (spec 2, decisions D-055): a
    shared reference to static bytes.  Codegen stores them NUL-terminated
    (the NUL is not part of ``N``), so ``s.ptr`` can be passed to C."""

    value: bytes


@dataclass(eq=False)
class HVoidLit(HExpr):
    """The unit value ``{}`` of type void."""


@dataclass(eq=False)
class HLocalRef(HExpr):
    local: HLocal


@dataclass(eq=False)
class HFnRef(HExpr):
    """A function used as a value (phase 2: function pointers)."""

    func: "HFunction | HExtern"


@dataclass(eq=False)
class HField(HExpr):
    base: HExpr  # struct-typed place or value
    index: int
    name: str


@dataclass(eq=False)
class HIndex(HExpr):
    """``base[index]``: element of an array place or value (``base.ty`` is an
    ``ArrayType``).  Phase 2a: ``index`` is always an ``HIntLit`` of type
    usize proven ``< base.ty.length`` (decisions D-057); a non-constant index
    is P005, which stops the pipeline, so lowering never sees one."""

    base: HExpr
    index: HExpr


@dataclass(eq=False)
class HDeref(HExpr):
    """``*r`` for references (safe) or raw pointers (unsafe only)."""

    base: HExpr


@dataclass(eq=False)
class HAddrOf(HExpr):
    """``&place`` / ``&mut place``.  If ``place`` is not a place expression,
    lowering materializes it into a temporary first."""

    place: HExpr
    mut: bool


@dataclass(eq=False)
class HRawAddr(HExpr):
    """``place.ptr`` for an array place: the address of its first element as
    a raw pointer (``ty`` is ``*T`` or ``*mut T``).  Creates no loan (raw
    pointers are not tracked by the borrow checker; using one is unsafe)."""

    place: HExpr


@dataclass(eq=False)
class HMakeSlice(HExpr):
    """A slice ``[]T`` of ``length`` elements starting at element ``start`` of
    the array that ``ptr`` (a ``&[N]T`` value) points to.  Both the coercion
    ``&[N]T -> []T`` (``start`` 0, ``length`` N) and ``xs[a..b]`` with
    constant bounds (``ptr`` = ``HAddrOf(xs)``) produce it (decisions D-058)."""

    ptr: HExpr
    start: int
    length: int


@dataclass(eq=False)
class HTupleLit(HExpr):
    """``(a, b, ...)``: ``ty`` is a ``TupleType``; ``elems[i]`` has type
    ``ty.elems[i]`` (or ``never``)."""

    elems: list[HExpr]


@dataclass(eq=False)
class HArrayLit(HExpr):
    """``[a, b, ...]``: ``ty`` is an ``ArrayType`` of ``len(elems)``."""

    elems: list[HExpr]


@dataclass(eq=False)
class HArrayRepeat(HExpr):
    """``base ** count``: ``base`` is an array ``[M]T`` of a copyable ``T``;
    ``ty`` is ``[M * count]T`` (spec 9.5 ``[0] ** 4096``)."""

    base: HExpr
    count: int


@dataclass(eq=False)
class HBitCast(HExpr):
    """``@bit_cast(T, x)`` (unsafe only): reinterpret the bits of ``expr`` as
    ``ty``.  Both types are plain data of equal size (decisions D-061)."""

    expr: HExpr


@dataclass(eq=False)
class HCall(HExpr):
    func: "HFunction | HExtern"
    args: list[HExpr]  # receiver first for desugared method calls


# Binary op names.  Arithmetic ops are split by how they were justified:
#   "add" "sub" "mul"           -- proven not to overflow (nsw/nuw allowed)
#   "add_wrap" "sub_wrap" "mul_wrap" -- `+%` `-%` `*%`
#   "div" "rem"                  -- divisor proven nonzero (and not MIN/-1)
#   "shl" "shr"                  -- amount proven < bit width
#   "and" "or" "xor"             -- bitwise
#   "eq" "ne" "lt" "le" "gt" "ge" -- comparisons (signedness from operand type)
#   "land" "lor"                 -- short-circuit `and`/`or` on bool
#   "fadd" "fsub" "fmul" "fdiv"  -- IEEE float arithmetic (never traps, D-056)
#   "ptr_add" "ptr_sub"          -- `p.add(n)` / `p.sub(n)` on a raw pointer
#                                   (unsafe): lhs ``*T``, rhs usize, result ``*T``
# "and" "or" "xor" also apply to bool (non-short-circuit, D-062); "eq"/"ne"
# also to raw pointers and tuples (elementwise, D-059); comparisons to floats.
BINOPS = {
    "add", "sub", "mul", "add_wrap", "sub_wrap", "mul_wrap", "div", "rem",
    "shl", "shr", "and", "or", "xor", "eq", "ne", "lt", "le", "gt", "ge",
    "land", "lor", "fadd", "fsub", "fmul", "fdiv", "ptr_add", "ptr_sub",
}


@dataclass(eq=False)
class HBinary(HExpr):
    op: str
    lhs: HExpr
    rhs: HExpr
    # The operator token (``ast.Binary.op_span``).  Lowering uses it as the
    # ``merge_span`` of the join block of ``land``/``lor`` (L003 is reported at
    # the `and`/`or` operator); None falls back to ``span``.
    op_span: Span | None = None


@dataclass(eq=False)
class HUnary(HExpr):
    """op in {"not" (bool), "bitnot" (~), "neg" (proven safe), "fneg" (float)}."""

    op: str
    operand: HExpr


@dataclass(eq=False)
class HCast(HExpr):
    """Conversion via ``as`` (lossless only, decisions D-025/D-056/D-060):
    integer widening, ``bool`` -> integer, integer -> float when exact,
    ``f32 -> f64``, ``&T`` -> ``*T`` and raw pointer weakening."""

    expr: HExpr


@dataclass(eq=False)
class HCoerce(HExpr):
    """Implicit coercion of ``expr`` to ``ty``.  kind in
    {"never" (never -> any), "mut_to_shared" (&mut T -> &T),
     "ptr" (raw pointer weakening: ``*mut T -> *T``, ``*T -> ?*T``, D-060),
     "to_optional", "range_to_int" (later phases)}.
    ``&[N]T -> []T`` is an ``HMakeSlice``, not an HCoerce."""

    expr: HExpr
    kind: str


@dataclass(eq=False)
class HStructLit(HExpr):
    """All fields present, in declaration order: ``fields[i]`` initializes field i."""

    struct: StructType
    fields: list[HExpr]


@dataclass(eq=False)
class HBlock(HExpr):
    stmts: list["HStmt"]
    tail: HExpr | None  # None -> value is {} (void), or never if a stmt diverges
    end_span: Span  # closing `}`: scope-end point for StorageDead / L001
    is_unsafe: bool = False


@dataclass(eq=False)
class HIf(HExpr):
    """``if_span`` is the span of the ``if`` keyword (L003 is reported there)."""

    cond: HExpr
    then: HBlock
    else_: "HBlock | HIf | None"
    if_span: Span


@dataclass(eq=False)
class HLoop(HExpr):
    """``loop { ... }``; ty is the break-value type, void, or never if no break."""

    body: HBlock
    kw_span: Span  # the `loop` keyword (L004 reported here)


@dataclass(eq=False)
class HWhile(HExpr):
    cond: HExpr
    body: HBlock
    kw_span: Span  # the `while` keyword (L004 reported here)


@dataclass(eq=False)
class HBreak(HExpr):
    """ty is never.  ``target`` is the HLoop/HWhile being exited."""

    value: HExpr | None
    target: "HLoop | HWhile"


@dataclass(eq=False)
class HContinue(HExpr):
    target: "HLoop | HWhile"


@dataclass(eq=False)
class HReturn(HExpr):
    value: HExpr | None


# ---------------------------------------------------------------------------
# Statements


@dataclass(eq=False)
class HStmt:
    span: Span


@dataclass(eq=False)
class HLet(HStmt):
    pattern: "HPattern"
    init: HExpr


@dataclass(eq=False)
class HAssign(HStmt):
    """``place = value``.  Compound assignments are desugared by sema into
    ``place = place <op> value`` with the op checked like a binary op.

    ``compound`` is True for such a desugared ``place op= v``: ``value`` is
    then an ``HBinary`` whose ``lhs`` reads ``place`` (a simple place, no
    calls).  Lowering evaluates ``v`` (the ``rhs``) first and then reads and
    writes ``place`` with nothing in between, so the read and the write name
    the same place even if ``v`` re-points a reference the place goes through
    (decisions D-050)."""

    place: HExpr
    value: HExpr
    compound: bool = False


@dataclass(eq=False)
class HExprStmt(HStmt):
    expr: HExpr  # its value is discarded


# ---------------------------------------------------------------------------
# Patterns (irrefutable in checkpoint 1: let bindings and struct destructuring)


@dataclass(eq=False)
class HPattern:
    span: Span
    ty: Type


@dataclass(eq=False)
class HPatBind(HPattern):
    local: HLocal


@dataclass(eq=False)
class HPatWild(HPattern):
    """``_``: discards the matched value (L006 if linear)."""


@dataclass(eq=False)
class HPatTuple(HPattern):
    """Destructures a tuple: ``elems[i]`` is the pattern for element i (same
    arity as ``ty``).  Consumes the value (decisions D-059)."""

    elems: list[HPattern]


@dataclass(eq=False)
class HPatStruct(HPattern):
    """Destructures every field: ``fields[i]`` is the pattern for field i
    (omitted fields in the source become HPatWild).  Consumes the value."""

    struct: StructType
    fields: list[HPattern]


def is_place(e: HExpr) -> bool:
    if isinstance(e, HLocalRef):
        return True
    if isinstance(e, HDeref):
        return True
    if isinstance(e, HField) or isinstance(e, HIndex):
        return is_place(e.base)
    return False
