"""Typed, desugared HIR: the output of sema, the input of lowering (spec 8.1 step 4).

One ``HFunction`` exists per monomorphized function instance.  HIR is fully
explicit; lowering never has to consult the AST or re-derive types:

* every expression has ``ty`` (a ``types.Type``, never comptime-only except in
  comptime contexts that lowering does not see) and ``span``;
* names are resolved to ``HLocal`` objects or function symbols;
* method calls are plain ``HCall`` with the receiver adjustment explicit
  (``HAddrOf`` for auto-borrow, ``HDeref`` for auto-deref, the bare place
  for by-value ``self``);
* field access through references is ``HField(HDeref(r), ...)``;
* integer literals have a concrete integer type; constant expressions have
  been folded to literals;
* implicit coercions are explicit ``HCoerce`` nodes;
* arithmetic ops carry their checked/wrapping flavour in ``op``.

Value categories: ``HLocalRef``, ``HField`` (of a place), ``HDeref`` are
*places*; everything else is a value.  Lowering decides copy vs move from the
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


@dataclass(eq=False)
class HBoolLit(HExpr):
    value: bool


@dataclass(eq=False)
class HStrLit(HExpr):
    """Checkpoint 1: type ``*u8``; value is NUL-terminated by codegen."""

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
BINOPS = {
    "add", "sub", "mul", "add_wrap", "sub_wrap", "mul_wrap", "div", "rem",
    "shl", "shr", "and", "or", "xor", "eq", "ne", "lt", "le", "gt", "ge",
    "land", "lor",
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
    """op in {"not" (bool), "bitnot" (~), "neg" (proven safe)}."""

    op: str
    operand: HExpr


@dataclass(eq=False)
class HCast(HExpr):
    """Numeric conversion via ``as`` (lossless widening only)."""

    expr: HExpr


@dataclass(eq=False)
class HCoerce(HExpr):
    """Implicit coercion of ``expr`` to ``ty``.  kind in
    {"never" (never -> any), "mut_to_shared" (&mut T -> &T),
     "array_to_slice", "to_optional", "range_to_int"}."""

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
    if isinstance(e, HField):
        return is_place(e.base)
    return False
