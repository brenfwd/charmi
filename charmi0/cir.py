"""CIR: Charmi IR, a CFG of basic blocks per function (spec 8.2).

Produced by ``lower.py`` from HIR; consumed by ``linearity.py``,
``borrow.py``, ``ranges.py`` (and later ``callgraph.py``) and ``codegen.py``.

Model (MIR-like):

* A function has numbered **locals** (slots).  Parameters are the first
  ``len(params)`` locals.  User bindings and compiler temporaries are locals
  too (``Local.kind``).
* A **place** is a local plus projections (``ProjField(index)`` of a
  struct, tuple or slice, ``ProjIndex(index)`` -- a constant array element,
  ``ProjVariant(index)`` -- the payload of an enum variant, ``ProjDeref()``):
  ``%s.1``, ``(*%r).0``, ``%xs[2]``, ``%o.<Some>``.  The two halves of a
  slice ``{ptr, len}`` are ``ProjField(0)`` (``*T``) and ``ProjField(1)``
  (``usize``).  A ``ProjVariant(k)`` place is only used where the enum is
  known to hold variant ``k`` (after a ``Discriminant`` test, or in the
  last alternative of an exhaustive match); the payload of ``?*T``'s
  ``Some`` is the pointer itself, typed ``*T``.
* An **operand** is ``Copy(place)``, ``Move(place)`` or ``Const(value, ty)``.
  Every use of a local's value is explicitly tagged; lowering chooses ``Copy``
  iff ``types.is_copyable(place_ty)``.
* **Rvalues** compute a value: ``Use``, ``Ref`` (borrow), ``RawAddr`` (raw
  address, no loan), ``BinOp``, ``UnOp``, ``Cast``, ``BitCast``,
  ``MakeStruct``, ``MakeAggregate`` (tuples, arrays), ``RepeatArray``,
  ``MakeSlice``, and from phase 2b ``MakeEnum``, ``Discriminant``,
  ``IndexRef`` (``&xs[i]`` after a bounds test) and ``OverflowOp``
  (``(wrapped, overflowed)``), and from phase 2c ``TakeElem`` (element
  ``i`` of an array by value, in a ``for`` loop), and from phase 5b
  ``Intrinsic`` (a run-time std intrinsic).  Calls are ``Call``
  instructions.  Phase 5b: ``Ref(*s)`` of a slice place ``s`` (its
  ``ProjDeref`` names the elements) reborrows the slice.
* **Instructions** are ``Assign``, ``Call``, ``StorageLive``, ``StorageDead``,
  ``Discard``, ``Destructure``, and from phase 2c ``IterEnd``.
* **Terminators**: ``Goto``, ``Branch``, ``Return``, ``Unreachable``.
* Phase 3a (decisions D-113, D-114): an integer ``BinOp`` "add" / "sub" /
  "mul" / "div" / "rem" / "shl" / "shr" or ``UnOp`` "neg" written in the
  source carries an ``OpSite`` (the operator token, the operator as written,
  a help line): its no-panic obligation (P001-P004) is discharged by the
  range analysis (``ranges.py``), which reports the error at the site and,
  for a proven operation, sets ``Assign.proven`` (codegen then emits
  ``nsw`` / ``nuw`` and an unmasked shift).  An operation without a site is
  compiler-generated and safe by construction (a ``for`` counter's
  increment, the division of ``checked_div`` after its tests): it carries
  no obligation.
* Phase 3b (decisions D-119..D-123): an index written in the source with
  a runtime index (or into a slice) is an ``IndexRef`` with a
  ``BoundsSite`` -- a reference to the element, through which lowering
  reads, writes or borrows it (``*e``); the reference to the array is a
  ``Ref`` of the matching mutability -- and a slicing ``xs[a..b]`` a
  ``MakeSlice`` with a site and its ``end``: their obligations (P005) are
  discharged by the range analysis.  A constant index into an array stays
  a ``ProjIndex``.  ``Range(T, lo, hi)`` values (``types.RangeType``) are
  integers with narrower bounds; a ``Cast`` into a ``Range`` type may carry
  a ``BoundsSite`` (P008).
* Phase 3d (decisions D-127..D-131): ``callgraph.py`` builds the call
  graph over CIR (``Call.func`` edges; an indirect call adds an edge to
  every function whose address -- a ``Const`` of a ``Function`` -- is taken
  with the callee's ``FnType``).  ``Call.in_unsafe`` marks a call written
  inside an ``unsafe { }`` block (a cycle through it is allowed, spec 7.1).
  An ``@recursive(max_depth = N)`` function has ``Function.max_depth`` N:
  lowering starts it with ``EnterRecursion`` (a ``bool``: the thread's
  activation count of the function is below N and the stack pointer is
  above the thread's limit) and a branch to a block returning
  ``Err(error.StackExhausted)``; codegen restores the activation count at
  every ``Return`` of the function.  ``ExternFn.stack_hint`` is its
  ``@stack_hint(N)`` (-1: none, the default 64 KiB).
* Phase 2e (decisions D-090..D-092): a function's address is a ``Const``
  whose value is the ``Function`` (type ``FnType``); a call through a
  function value is a ``Call`` with ``func`` None and a ``callee`` operand.
  Closures need nothing new: a closure is a struct value (``MakeStruct`` of
  its captures, borrows included, so it holds their loans) and its call is
  an ordinary ``Function`` taking it as the first argument; the call of a
  linear closure is marked ``Function.callable_once``, and lowering passes
  its receiver as a ``Move`` of the closure's place directly in the
  ``Call``, so a second call is reported there as L009.

* Phase 4h (decisions D-202, D-203): a ``dyn I`` view (``types.DynType``)
  is made by ``MakeView(ref, table, ty)`` from a reference and one of the
  program's function tables (``VTable``, ``Program.vtables``), upcast by
  ``Upcast`` and read by ``ViewConst``; a call through it is a ``Call``
  with ``slot`` (a ``ViewSlot``) whose first argument is the view.  The
  D-006 reborrow of a view place ``w`` is ``Ref(*w, mut)`` into a
  view-typed temporary: ``*w`` has the erased type ``types.ErasedType``, so
  the loan freezes ``w`` like a reborrow of a ``&mut``.
* Phase 4i (decisions D-207): ``Function.is_pub`` marks a ``pub`` function
  or method the program declares (a run-time root of a program without
  ``main``); ``callgraph.mark_reachable`` sets ``Function.reachable`` and
  ``VTable.reachable`` -- False for what no run-time root reaches, which
  the call graph (P006, P007) and codegen leave out while linearity.py,
  borrow.py and ranges.py still check it.

Scope/linearity protocol (what lowering guarantees, what checkers rely on):

* ``StorageLive(l)`` before a user local's initializing ``Assign``; the
  local's state becomes Uninit.  (Params start Live; no StorageLive.)
* ``StorageDead(l, span)`` for every in-scope user local and param on every
  scope exit: normal block end (span = the block's closing ``}``) and early
  exits ``return``/``break``/``continue`` (span = that expression), emitted
  innermost-first.  The linearity checker reports L001 when a linear local is
  still (partly) Live at its StorageDead.  The borrow checker reports B003 if a
  loan on it is live there.
* Temporaries never get StorageLive/StorageDead.  Lowering guarantees every
  temporary of linear type is consumed (moved, discarded or destructured)
  exactly once on each path, and every temporary of affine type is moved at
  most once (a ``&mut`` temporary used only through ``*t`` is never moved).
  A linear temporary that must stay pending while a sibling expression may
  ``return``/``break``/``continue`` is held in an unnamed ``kind="user"``
  local (``name=None``) with StorageLive/StorageDead instead, so the early
  exit's StorageDead reports it (decisions D-043).
* ``Discard(operand, span)`` is emitted for expression-statement results and
  ``_`` patterns; L006 if the operand's type is linear.
* ``Destructure(place, span)`` marks that every *remaining* part of a struct
  place is consumed by a destructuring pattern (after the bound fields were
  moved out by preceding Assigns).  L006 if any linear part is still Live
  (a linear field bound to ``_``): reported at ``wild_spans[i]`` (the
  ``_`` pattern) for a part under field ``i`` of the place that the pattern
  left to a ``_``, else at ``span``.  On an enum place it carries the
  ``variant`` the place is known to hold, whose payload is copyable or
  absent (a non-copyable payload is consumed by moving it out whole:
  ``Move(e.<k>)`` consumes the enum ``e``, decisions D-070).
* Blocks carry ``merge_span`` when they are join points of a branching
  construct (``if``/``match``/``and``/``or``/loop exit): the linearity checker
  reports L003 there.  Loop header blocks have ``loop_span`` (the loop
  keyword): disagreement between the entry edge and a back edge is L004.
* ``for`` loops (phase 2c, decisions D-079, D-080) are ordinary CFGs: the
  iterable is evaluated once into a hidden local, a ``usize`` counter
  temporary is tested in the loop header (``loop_span`` = the ``for``
  keyword) and incremented in a latch block (the ``continue`` target).  A
  loop over an array *by value* moves the array into a hidden ``kind="user"``
  holder local scoped around the loop; each iteration takes one element
  with ``TakeElem`` (which leaves the holder's state alone: it still owns
  the elements not taken yet), and only the normal exit -- the header test
  failing after every element was taken -- ends the holder with
  ``IterEnd``.  Every other exit (``break``, ``return``, ``?``) reaches the
  holder's ``StorageDead`` while it is live, which is L001 for linear
  elements.  The holder carries a ``note`` explaining that.
* ``defer`` (phase 2c, decisions D-081) has no CIR form: lowering copies the
  deferred block to every exit of its scope, before the StorageDead of the
  locals declared before it (spec 8.1 step 5: explicit edges).

Unreachable code is not lowered (lowering starts a fresh unreachable block
after ``return``/``break``/``continue`` and drops it if it has no
predecessors; ``Function.reachable_blocks`` is the authoritative list).
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .diagnostics import Span
from .types import StructType, Type
from . import types as T


# ---------------------------------------------------------------------------
# Locals and places


@dataclass(eq=False)
class Local:
    id: int
    ty: Type
    kind: str  # "param" | "user" | "temp"
    name: str | None = None  # source name for params/user locals
    span: Span | None = None  # declaration (for "created here" labels)
    mutable: bool = False
    # Extra note for errors about this local (the hidden holder of a
    # by-value `for` loop explains why leaving the loop early is L001).
    note: str | None = None
    # For a hidden reference temporary: the source-like name of what it
    # points to (`xs` for the `&mut xs` a `for` loop iterates, D-080), so
    # diagnostics render `*tmp` as that name instead of `*temporary`.
    referent: str | None = None
    # The hidden local `_` of a pipeline `lhs |> rhs` (`hir.HLocal.topic`,
    # D-133): an ordinary user local named `_`; L001 explains that the
    # right-hand side must consume it.
    topic: bool = False
    # The named holder ``lower.hold_in_scope`` moves a user local into while
    # a call or literal it is an operand of is still being built (D-049):
    # an error exit there leaves before the call, and an `errdefer` naming
    # the local does not cover the holder, so L001 says so (D-290).
    held: bool = False

    def display(self) -> str:
        if self.name and self.kind != "temp":
            return f"%{self.name}.{self.id}"
        return f"%_{self.id}"


@dataclass(frozen=True)
class ProjField:
    index: int
    name: str = ""


@dataclass(frozen=True)
class ProjIndex:
    """Element ``index`` (a constant) of an array (decisions D-057).  For the
    checkers it is a path element exactly like ``ProjField``."""

    index: int


@dataclass(frozen=True)
class ProjVariant:
    """The payload of variant ``index`` of an enum (or ``?*T``) place,
    valid only where the place holds that variant (decisions D-070)."""

    index: int
    name: str = ""


@dataclass(frozen=True)
class ProjDeref:
    pass


Projection = ProjField | ProjIndex | ProjVariant | ProjDeref


@dataclass(frozen=True)
class Place:
    local: int  # Local.id
    proj: tuple[Projection, ...] = ()

    def field(self, index: int, name: str = "") -> "Place":
        return Place(self.local, self.proj + (ProjField(index, name),))

    def deref(self) -> "Place":
        return Place(self.local, self.proj + (ProjDeref(),))

    def index(self, index: int) -> "Place":
        return Place(self.local, self.proj + (ProjIndex(index),))

    def variant(self, index: int, name: str = "") -> "Place":
        return Place(self.local, self.proj + (ProjVariant(index, name),))

    @property
    def has_deref(self) -> bool:
        for p in self.proj:
            if isinstance(p, ProjDeref):
                return True
        return False

    def is_prefix_of(self, other: "Place") -> bool:
        return self.local == other.local and other.proj[: len(self.proj)] == self.proj

    def overlaps(self, other: "Place") -> bool:
        return self.is_prefix_of(other) or other.is_prefix_of(self)


# ---------------------------------------------------------------------------
# Operands and rvalues


@dataclass(frozen=True)
class Copy:
    place: Place


@dataclass(frozen=True)
class Move:
    place: Place


@dataclass(frozen=True)
class Const:
    """value: int (integers, bool as 0/1), float (f32/f64; an f32 value is
    already rounded), bytes (string literal of type ``&[N]u8``: a pointer to
    static NUL-terminated bytes), None (void, never, ``null`` of a ``?*T``),
    a ``Function`` (``ty`` a ``FnType``: the function's address, phase 2e,
    decisions D-090), a frozen ``comptime.MemObject`` (``ty`` ``&T`` or
    ``[]T``: read-only static data computed at compile time, from
    ``hir.HStatic``; phase 4a, decisions D-140), a tuple of lane values
    (``ty`` a ``VectorType``: a constant vector, phase 5.3).  ``span``: for a function's address, where it is
    taken (the function's name or the closure literal; phase 3d, P006's
    notes); it takes no part in equality."""

    value: object
    ty: Type
    span: Span | None = field(default=None, compare=False)


Operand = Copy | Move | Const


@dataclass(frozen=True)
class Use:
    operand: Operand


@dataclass(frozen=True)
class Ref:
    """``&place`` / ``&mut place``: creates a loan on ``place``.

    ``two_phase`` (decisions D-048): a method-call receiver borrow, assigned
    to a temporary that is used only as that call's receiver argument.  The
    place is evaluated (and the pointer taken) here, in left-to-right order,
    but the borrow checker treats a mutable two-phase loan as *reserved*
    until the call: before it, the place may still be read, borrowed and
    assigned (not moved); at the call the loan is activated and checked like
    a fresh ``&mut``.  Codegen and linearity treat it like any ``Ref``."""

    place: Place
    mut: bool
    two_phase: bool = False


@dataclass(frozen=True)
class RawAddr:
    """The address of ``place`` as a raw pointer of type ``ty`` (``.ptr`` of
    an array: the address of its first element).  Unlike ``Ref`` it creates
    no loan; the borrow checker treats it as a read of ``place``."""

    place: Place
    ty: Type


@dataclass(frozen=True)
class OpSite:
    """Where an arithmetic operation with a no-panic obligation (spec 5.2)
    was written: ``span`` is the operator token (the whole ``-x`` for a
    negation), ``text`` the operator as written (``"+"``, ``"+="``, ``"<<"``,
    ``"-"``), ``help`` a help line sema chose ("" -> the range analysis'
    default for the operator).  Decisions D-114."""

    span: Span
    text: str
    help: str = ""


@dataclass(frozen=True)
class BoundsSite:
    """Where an operation with a bounds obligation was written (phase 3b,
    decisions D-119, D-120): ``xs[i]`` (an ``IndexRef``: P005, ``span`` the
    index expression), ``xs[a..b]`` (a ``MakeSlice``: P005, ``span`` the
    whole slicing, ``lo_span`` / ``hi_span`` the bounds written, None when
    omitted) or a coercion to a ``Range`` type (a ``Cast``: P008, ``span``
    the coerced expression).  ``text`` is the indexed / coerced expression
    as written, for messages."""

    span: Span
    text: str = ""
    lo_span: Span | None = None
    hi_span: Span | None = None


@dataclass(frozen=True)
class BinOp:
    """op: see ``hir.BINOPS`` minus "land"/"lor" (lowered to control flow).
    ``ty`` is the type of ``lhs`` (comparisons produce bool; "ptr_add" /
    "ptr_sub" produce ``ty`` and take a usize ``rhs``; "shl" / "shr" take an
    amount ``rhs`` of any integer type, decisions D-115).  "eq"/"ne" never
    see tuples: lowering expands tuple equality elementwise.  ``site``: the
    source operator of an operation with a no-panic obligation (P001-P004),
    None for every other operation (see the module docstring)."""

    op: str
    lhs: Operand
    rhs: Operand
    ty: Type
    site: OpSite | None = None


@dataclass(frozen=True)
class UnOp:
    """op in {"not", "bitnot", "neg"}; ``site`` as for ``BinOp`` (a source
    negation: P001)."""

    op: str
    operand: Operand
    ty: Type
    site: OpSite | None = None


@dataclass(frozen=True)
class Cast:
    """``operand`` converted from ``from_ty`` to ``to_ty``.  Between an
    integer type and a ``Range`` of it, or two ``Range`` types of one
    integer type, the value is unchanged (no code); a cast that may leave a
    ``Range`` type's bounds carries a ``site`` (P008, decisions D-120): the
    range analysis must prove the operand inside them.  Without a site it
    is safe by construction (a ``for`` counter bound to a ``Range``
    loop variable after its test)."""

    operand: Operand
    from_ty: Type
    to_ty: Type
    site: "BoundsSite | None" = None


@dataclass(frozen=True)
class BitCast:
    """``@bit_cast``: the bits of ``operand`` (type ``from_ty``) read as
    ``to_ty``; both plain data of equal size (decisions D-061)."""

    operand: Operand
    from_ty: Type
    to_ty: Type


@dataclass(frozen=True)
class MakeStruct:
    """A struct value from its fields (declaration order).  A union value
    (phase 6a, decisions D-332): ``union_member`` is the member written and
    ``fields`` its one value (-1 for a struct); the other bytes are zero."""

    struct: StructType
    fields: tuple[Operand, ...]  # declaration order
    union_member: int = -1


@dataclass(frozen=True)
class MakeAggregate:
    """A tuple (``ty`` a ``TupleType``) or array (``ArrayType``) value from
    its elements, in order."""

    ty: Type
    fields: tuple[Operand, ...]


@dataclass(frozen=True)
class RepeatArray:
    """``[M * count]T`` made of ``count`` copies of ``operand`` (an ``[M]T``
    of a copyable ``T``)."""

    ty: Type
    operand: Operand
    count: int


@dataclass(frozen=True)
class MakeSlice:
    """A slice ``ty`` (``[]T``) of ``len`` elements starting ``start``
    elements after the address ``ptr`` holds (a ``&[N]T``, a ``[]T``, ``&T``
    or a raw pointer).  Its loans are those of ``ptr``.

    Slicing ``xs[a..b]`` written in the source (phase 3b, decisions D-119)
    carries a ``site`` and its ``end`` operand (``b``; ``len`` is ``b - a``,
    computed before): the range analysis must prove ``start <= end <=``
    the length of what ``ptr`` points to (``N`` for ``&[N]T``, the slice's
    ``len``), else P005.  ``Assign.proven`` then marks the start GEP
    ``inbounds``.  Without a site the bounds hold by construction (the
    tests of ``xs.slice(a, b)``, the coercion ``&[N]T -> []T``)."""

    ty: Type
    ptr: Operand
    start: Operand
    len: Operand
    end: "Operand | None" = None
    site: "BoundsSite | None" = None


@dataclass(frozen=True)
class MakeEnum:
    """Variant ``variant`` of the enum ``ty`` with ``payload`` (None for a
    unit variant).  ``ty`` is an ``EnumType`` (``?*T`` values are made by
    ``Cast`` / a null ``Const``)."""

    ty: Type
    variant: int
    payload: Operand | None


@dataclass(frozen=True)
class Discriminant:
    """The variant index of the enum (or ``?*T``) in ``place``, as a value
    of ``types.tag_type_of(place type)``.  A read of ``place``."""

    place: Place


@dataclass(frozen=True)
class IndexRef:
    """``&(*ptr)[index]``: a ``&T`` to element ``index`` of the array a
    ``&[N]T`` ``ptr`` points to, or of the slice ``ptr`` (a ``[]T``); a
    ``&mut T`` (``ty``) into the array a ``&mut [N]T`` ``ptr`` points to
    (a ``for`` loop over ``&mut xs``, which passes a fresh reborrow of its
    hidden reference each iteration, decisions D-080), also of a ``&mut
    [N]T`` read through a ``&T`` ``ty``.  No bounds check is ever emitted:
    lowering emits it without a ``site`` only where ``index < len`` was
    tested (``xs.get(i)``, ``for``), and with a ``site`` for an index
    written in the source (``xs[i]``, phase 3b, decisions D-119), whose
    ``index < len`` the range analysis must prove (else P005).  The
    analysis sets ``Assign.proven`` for every ``IndexRef`` it proves in
    range: codegen then emits an ``inbounds`` GEP.  Its loans are those of
    ``ptr``."""

    ty: Type
    ptr: Operand
    index: Operand
    site: "BoundsSite | None" = None


@dataclass(frozen=True)
class OverflowOp:
    """``op`` in {"add", "sub", "mul"} on integers of type ``ty``: the tuple
    ``(wrapped result, overflowed: bool)`` (``a.checked_add(b)``)."""

    op: str
    lhs: Operand
    rhs: Operand
    ty: Type


@dataclass(frozen=True)
class TakeElem:
    """Element ``index`` (a ``usize`` operand) of the array at ``place``, by
    value: copied if the element type is copyable, else moved out.  No
    bounds check: lowering emits it only in a ``for`` loop over the array
    by value (decisions D-080), where ``index < N`` was just tested and
    every element is taken exactly once.  ``place`` is the loop's hidden
    holder local; for the checkers this is a read of it that changes no
    state (it keeps owning the elements not taken yet) until ``IterEnd``."""

    place: Place
    index: Operand


@dataclass(frozen=True)
class EnterRecursion:
    """The prologue test of an ``@recursive(max_depth = N)`` function
    (phase 3d, spec 5.5 and 8.3, decisions D-129): a ``bool``, true when
    fewer than ``max_depth`` activations of the function are live on this
    thread and the stack pointer is above the thread's stack limit.  It
    counts this activation either way (a thread-local counter per
    function); codegen restores the count at every ``Return`` of the
    function.  Lowering emits it once, first in the entry block, and
    branches on it to a block returning ``Err(error.StackExhausted)``.  It
    reads and writes no place: for the checkers it is an unknown ``bool``."""

    max_depth: int


@dataclass(eq=False)
class VTable:
    """The static function table of ``concrete`` for the interface
    ``iface`` (phase 4h, decisions D-202), one per (concrete type,
    interface) in ``Program.vtables``: ``methods`` one function per method
    slot (the slots ``sema.Checker.view_layout`` gives the interface, in
    member-table order; ``method_names`` their members), ``consts`` one
    constant per constant slot (a scalar's value; a reference; for a slice
    or aggregate the ``&T`` to its static data), ``embeds`` the table of
    the same type for each directly embedded interface, so an upcast is one
    load per level.  Codegen emits it as the ``private unnamed_addr
    constant`` global ``name`` (made unique per program): the literal
    struct ``{ ptr x methods, consts..., ptr x embeds }``."""

    name: str
    concrete: Type
    iface: object
    methods: list["Function"] = field(default_factory=list)
    method_names: list[str] = field(default_factory=list)
    consts: list["Const"] = field(default_factory=list)
    const_names: list[str] = field(default_factory=list)
    embeds: list["VTable"] = field(default_factory=list)
    # Phase 5c (decisions D-237): the consuming entries of a type some
    # `linear dyn I(b)` converts, one per ``ViewLayout.consumers`` slot,
    # appended after the embedded-table pointers (empty: no such slots).
    consumers: list["Function"] = field(default_factory=list)
    consumer_names: list[str] = field(default_factory=list)
    # Phase 4i (decisions D-207): False when no conversion in code reachable
    # at run time makes or upcasts to this table (codegen skips it).
    reachable: bool = True


@dataclass(frozen=True)
class MakeView:
    """``dyn I(&x)`` (phase 4h, decisions D-202): the view ``ty`` (a
    ``types.DynType``) ``{ ref, &table }`` of the reference operand ``ref``.
    Its loans are those of ``ref``.  ``table`` is None only in CIR lowered
    for the checkers (a pre-check, a definition check)."""

    ref: Operand
    table: VTable | None
    ty: Type


@dataclass(frozen=True)
class MakeLinearDyn(MakeView):
    """``linear dyn I(b)`` (phase 5c, decisions D-237): the
    ``types.LinearDynType`` ``ty`` ``{ data, alloc, &table }`` made from
    the ``std.mem.Box(T)`` operand ``ref`` (moved; not a reference) and
    ``table`` (with its consuming slots).  Every checker treats it as the
    ``MakeView`` it is: it consumes the box and holds the box's loans."""


@dataclass(frozen=True)
class LinearDynView(MakeView):
    """The view ``ty`` ``{ data, vtable }`` of the value the ``linear dyn``
    behind the reference operand ``ref`` owns (phase 5c): both words read
    through ``ref``; ``table`` is None.  Its loans are those of ``ref``."""


@dataclass(frozen=True)
class ViewConst:
    """Constant slot ``index`` of the table of the view at ``place`` (a
    read of ``place``): an associated constant read through a view, of
    type ``ty`` (``&T`` for a slice or aggregate constant)."""

    place: Place
    index: int
    ty: Type
    name: str = ""


@dataclass(frozen=True)
class Upcast:
    """The view ``ty`` of the reference ``operand`` (a view) holds, through
    the table reached by following ``path`` (indices into each table's
    ``embeds``; spec 3.5 "Upcasts").  Its loans are those of ``operand``."""

    operand: Operand
    path: tuple[int, ...]
    ty: Type


@dataclass(frozen=True)
class Intrinsic:
    """A run-time std intrinsic (phase 5b, ``hir.HIntrinsicCall``):
    ``name`` the operation, ``args`` its operands (moved or copied like call
    arguments: "mem.leak" consumes its one operand and emits no code),
    ``type_arg`` the explicit type (``T`` of ``mem.copy`` / ``mem.leak`` /
    ``mem.uninit``), ``ty`` the result.  No loans: every result is a raw
    pointer, ``void`` or an undefined value made in ``unsafe`` code."""

    name: str
    ty: Type
    args: tuple[Operand, ...]
    type_arg: "Type | None" = None


@dataclass(frozen=True)
class VectorOp:
    """A vector operation (spec 3.6; phase 5.3, ``hir.HVectorOp``): ``op``
    names it (the lane-wise operators and methods, "splat", "from_array",
    "to_array", "extract" / "insert" -- lane ``args[1]`` --, "shuffle" with
    the lane indices in ``extra``, the reductions, "widen" / "truncate" /
    "bit_cast" / "convert", "load_unchecked" / "store_unchecked" on a slice,
    and the tests lowering's control flow branches on: "overflows_add" /
    "overflows_sub" / "overflows_mul" and "div_ok" (a ``bool``),
    "convert_ok" (``bool``: every lane of ``args[0]`` converts to the lane
    type of ``extra``)), ``ty`` its result, ``args`` its operands (copied:
    vectors are free).  ``site`` is the obligation of a lane index
    ("extract" / "insert": P005 against ``N``) or of a scalar shift amount
    ("shl" / "shr": P004), discharged by the range analysis; None for every
    other op.  No loans: a slice operand is read or written for the
    operation only."""

    op: str
    ty: Type
    args: tuple[Operand, ...]
    extra: object = None
    site: "BoundsSite | OpSite | None" = None


@dataclass(frozen=True)
class ViewSlot:
    """What a call through a view calls (``Call.slot``, phase 4h): method
    slot ``slot`` of the table of the view ``Call.args[0]``, the member
    ``name`` of ``iface``; ``params`` the member's parameter types after
    the receiver (``Call.args[1:]``), ``ret`` its result, ``mut`` its
    receiver kind (``&mut Self``)."""

    iface: object
    name: str
    slot: int
    params: tuple[Type, ...]
    ret: Type
    mut: bool
    # Phase 5c (decisions D-237): consuming slot ``slot`` of a `linear dyn`
    # (``Call.args[0]``, moved), called with the box's data pointer and
    # allocator before ``args[1:]``.
    consumes: bool = False


Rvalue = (Use | Ref | RawAddr | BinOp | UnOp | Cast | BitCast | MakeStruct | MakeAggregate
          | RepeatArray | MakeSlice | MakeEnum | Discriminant | IndexRef | OverflowOp | TakeElem
          | EnterRecursion | MakeView | ViewConst | Upcast | Intrinsic | VectorOp)


# ---------------------------------------------------------------------------
# Instructions and terminators


@dataclass(eq=False)
class Assign:
    """``dest = value``.  ``proven`` is set by the range analysis
    (``ranges.py``, decisions D-113, D-117) when ``value`` is an integer
    "add" / "sub" / "mul" / "neg" proven free of overflow (codegen emits
    ``nsw`` for signed, ``nuw`` for unsigned types) or a "shl" / "shr" whose
    amount is proven in ``[0, bits)`` (codegen emits no mask); from phase 3b
    (D-123) also for an ``IndexRef`` / ``TakeElem`` whose index is proven
    below the length and a ``MakeSlice`` whose start is proven at most the
    length (codegen emits an ``inbounds`` GEP).  False keeps the plain
    operation."""

    dest: Place
    value: Rvalue
    span: Span | None = None
    proven: bool = False
    # Phase 4b (decisions D-150): ``p.read()`` / ``p.write(x)`` on a raw
    # pointer -- the place behind the pointer in ``value`` (a move out) or
    # in ``dest`` (a write) is memory the pointer owns, which no checker
    # tracks: no L011 for the move out, no L005 for the write; the unsafe
    # code upholds that it is not read again / held no value.
    raw: bool = False


@dataclass(eq=False)
class Call:
    """Call a Charmi function (``Function``) or an extern (``ExternFn``).
    ``dest`` is None for void/never results.  If the callee returns never,
    the block's terminator is ``Unreachable``.

    An *indirect* call (phase 2e, decisions D-090) has ``func`` None and
    ``callee``, an operand of a ``FnType`` (a function value), set; its
    parameter and result types are the ``FnType``'s (``call_param_types``,
    ``call_ret``).  The callee is read (copied) at the call, after the
    arguments were evaluated.

    ``in_unsafe`` (phase 3d, decisions D-127): the call is written inside an
    ``unsafe { }`` block, so a recursion cycle through it is no P006 (spec
    7.1); calls in an ``unsafe fn`` need no flag (the function itself
    allows it).

    A *view call* (phase 4h, decisions D-202) has ``func`` and ``callee``
    None and ``slot`` set: it calls method slot ``slot.slot`` of the table
    of the view ``args[0]`` (its ``view``) with the view's erased reference
    as the receiver and ``args[1:]`` after it.  For the checkers the view is
    an ordinary argument (a reborrowed mutable view is a two-phase
    receiver, D-048)."""

    dest: Place | None
    func: "Function | ExternFn | None"
    args: list[Operand]
    span: Span | None = None
    callee: Operand | None = None
    in_unsafe: bool = False
    slot: "ViewSlot | None" = None

    @property
    def view(self) -> "Operand | None":
        """The view of a view call, else None."""
        if self.slot is None or len(self.args) == 0:
            return None
        return self.args[0]


@dataclass(eq=False)
class StorageLive:
    local: int
    span: Span | None = None


@dataclass(eq=False)
class StorageDead:
    local: int
    span: Span | None = None
    # Phase 5.1: at an error exit (``hir.HReturn.error_exit``), where the
    # L001 help suggests an `errdefer` (decisions D-290).
    error_exit: bool = False


@dataclass(eq=False)
class Discard:
    operand: Operand
    span: Span | None = None
    # Phase 5.1: the result of an `errdefer` call; a linear one was
    # reported by sema (L006), so the linearity checker consumes it
    # silently instead of reporting it again in every copy (D-290).
    errdefer: bool = False


@dataclass(eq=False)
class Destructure:
    """``variant`` >= 0 for an enum place: the variant it holds.
    ``wild_spans`` maps a field index of ``place`` to the ``_`` sub-pattern
    that leaves it (where L006 for a linear part under it is reported).
    ``drain_item``: a drain ``for``'s ``(element, rest)`` (``_`` is the loop
    variable, decisions D-246)."""

    place: Place
    span: Span | None = None
    variant: int = -1
    wild_spans: dict[int, Span] = field(default_factory=dict)
    drain_item: bool = False


@dataclass(eq=False)
class IterEnd:
    """The by-value ``for`` loop over the array in ``place`` (its hidden
    holder local) has taken every element with ``TakeElem``: the holder no
    longer holds a value.  Emitted only on the loop's normal exit (the
    header test failed), never on ``break``/``return``/``?`` (decisions
    D-080).  Linearity marks the holder consumed; no code."""

    place: Place
    span: Span | None = None


@dataclass(eq=False)
class Forget:
    """Only in pre-check functions (phase 4b, spec 6.2, decisions D-148):
    after a method call on a value of a type parameter ``T`` the receiver's
    kind is unknown (it may have been consumed or borrowed), so the
    linearity checker stops tracking the local of ``place`` (its state
    becomes the error-suppressing conflict) until it is reset.  No access
    for the borrow checker; never compiled."""

    place: Place
    span: Span | None = None


@dataclass(eq=False)
class ErrDeferBegin:
    """Phase 5.1 (decisions D-290): the start of one copy of an `errdefer`
    call, lowered at one error exit.  It is the last instruction of its
    block, whose terminator is a ``Goto`` to ``region``; the copy's blocks
    are ``region`` and the blocks created after it up to (not including)
    ``after``, the block the copy's ``ErrDeferEnd`` block jumps to.
    ``places`` are the linear places the call moves (``HErrDefer.named``).
    ``id`` numbers the copies of a function.  The linearity checker
    (which runs first) decides each copy from the states of ``places``:
    all live, it runs; all consumed, it is *disarmed* -- deleted: its
    begin block jumps to ``after`` and its blocks are emptied
    (``Unreachable``); a mix is L012.  It then removes every marker, so
    the later checkers and codegen never see one (they accept them as
    no-ops all the same).  ``span``: the `errdefer` keyword;
    ``exit_span``: the error exit."""

    id: int
    places: list[Place]
    span: Span | None = None
    exit_span: Span | None = None
    region: "BasicBlock | None" = None
    after: "BasicBlock | None" = None


@dataclass(eq=False)
class ErrDeferEnd:
    """The end of the copy ``id`` of an `errdefer` call (``ErrDeferBegin``)."""

    id: int
    span: Span | None = None


Inst = (Assign | Call | StorageLive | StorageDead | Discard | Destructure | IterEnd | Forget
        | ErrDeferBegin | ErrDeferEnd)


@dataclass(eq=False)
class Goto:
    target: "BasicBlock"
    span: Span | None = None


@dataclass(eq=False)
class Branch:
    cond: Operand
    then: "BasicBlock"
    else_: "BasicBlock"
    span: Span | None = None


@dataclass(eq=False)
class Return:
    value: Operand | None  # None for void functions
    span: Span | None = None


@dataclass(eq=False)
class Unreachable:
    """Only after a call to a never-returning function -- or, with
    ``compile_error``, at a ``@compile_error`` in CIR lowered for the
    checkers only (a generic pre-check function, its closures, comptime code;
    phase 4c, decisions D-159, D-161): that path ends there, with no
    obligations, as after ``abort()``.  Never in compiled code."""

    span: Span | None = None
    compile_error: bool = False
    # Phase 5.3 (spec 3.6, decisions D-326): `std.hint.unreachable()`, which
    # `unsafe` code promises is never reached; codegen emits a plain
    # `unreachable` tagged `!charmi.hint` (the trap audit allows it).
    hint: bool = False


Terminator = Goto | Branch | Return | Unreachable


@dataclass(eq=False)
class BasicBlock:
    id: int
    insts: list[Inst] = field(default_factory=list)
    term: Terminator | None = None
    merge_span: Span | None = None  # join point of a branching construct (L003)
    loop_span: Span | None = None  # loop header (L004)
    # Phase 4c (decisions D-156, D-161): the block belongs to iterations of
    # unrolled `comptime for`s, innermost first ("f = y", then the
    # enclosing loop's "i = 1"): an error a CIR checker reports in it is
    # reported once per (code, span, message) in its function, with one
    # note per label, "in the `comptime for` iteration `f = y`"
    # (``diagnostics.iteration_notes``).  Empty outside unrolled bodies.
    iterations: list[str] = field(default_factory=list)

    @property
    def successors(self) -> list["BasicBlock"]:
        t = self.term
        if isinstance(t, Goto):
            return [t.target]
        if isinstance(t, Branch):
            return [t.then, t.else_]
        return []

    def __repr__(self) -> str:
        return f"<bb{self.id}>"


# ---------------------------------------------------------------------------
# Functions and program


@dataclass(eq=False)
class ExternFn:
    """``stack_hint``: the stack the C function may use, from its
    ``@stack_hint(N)`` (-1: not declared, the stack bound assumes
    ``callgraph.DEFAULT_EXTERN_STACK``; 0 is a declared hint of no stack;
    spec 5.5, decisions D-130)."""

    name: str
    params: list[Type]
    ret: Type
    variadic: bool = False
    abi: str = "c"
    stack_hint: int = -1
    span: Span | None = None


@dataclass(eq=False)
class Function:
    name: str  # display name
    symbol: str  # link name
    params: list[int]  # local ids of parameters, in order
    ret: Type
    locals: list[Local] = field(default_factory=list)
    blocks: list[BasicBlock] = field(default_factory=list)  # blocks[0] is entry
    span: Span | None = None
    end_span: Span | None = None  # closing `}` of the body
    is_unsafe: bool = False
    is_export: bool = False  # external linkage (main, @export)
    # Phase 6a (spec 7.2, decisions D-333, D-335): C code calls the function
    # -- an `@export("sym")` function (``c_symbol`` "sym") or an item-level
    # `extern "c" fn` (``c_symbol`` ""; its address is an `extern "c" fn`
    # value).  Codegen keeps the function itself with the Charmi convention
    # and emits a C-ABI entry for it (``codegen.CEntryGen``): `@sym`, or the
    # internal `@"charmi:c:<symbol>"`.
    c_abi: bool = False
    c_symbol: str = ""
    # Phase 4i (decisions D-207): a `pub` function or method the program
    # declares -- no instance of a generic, no member of a constructed type,
    # no closure; a run-time root when the program has no `main`
    # (``callgraph.run_time_roots``).  ``reachable``: set by
    # ``callgraph.mark_reachable`` -- False for a function no run-time root
    # reaches, which P006 / P007 leave out and codegen does not emit (the
    # other CIR checkers still check it); True until the call graph ran.
    is_pub: bool = False
    reachable: bool = True
    # Phase 5.3 (decisions D-325): ``hir.HFunction.target_features`` (codegen
    # gives the function a `"target-features"` attribute with the build's
    # features plus these) and ``foreign_target`` (checked, never emitted).
    target_features: list[str] = field(default_factory=list)
    foreign_target: bool = False
    # The call function of a linear closure (phase 2e, decisions D-092): its
    # first parameter is the closure by value, so each call consumes the
    # closure; the linearity checker reports a call of a consumed closure
    # as L009 ("linear closure called twice") instead of L002.
    callable_once: bool = False
    # `@recursive(max_depth = N)` (phase 3d, spec 5.5, decisions D-128): N,
    # else 0.  Its body starts with `EnterRecursion`; `recursive_span` is
    # the attribute (the span of the prologue's instructions).
    max_depth: int = 0
    recursive_span: Span | None = None
    name_span: Span | None = None  # the declared name (P007 at an entry point)
    # Comptime code lowered for the linearity and borrow checkers only
    # (phase 4a, decisions D-144; never codegen'd): a top-level evaluation
    # has ``frozen_result`` -- its result is frozen into static data, so it
    # may hold borrows of this frame (no B004), and the locals of its
    # outermost block (``frozen_locals``) stay alive until then (no B003 at
    # their ``StorageDead``).
    frozen_result: bool = False
    frozen_locals: set[int] = field(default_factory=set)
    # Phase 4b (decisions D-148, D-150): a pre-check function's type
    # parameters pre-checked as linear (non-empty: C003 instead of its
    # L-codes); an instance's notes ("in the instance `max(T = i32)`, ...",
    # innermost first) for the errors the CIR checkers find in it.
    precheck_params: list[str] = field(default_factory=list)
    instance_notes: list[str] = field(default_factory=list)
    # An instance's name in debug information (``max(i32)``; "" for any
    # other function, which uses ``name``; decisions D-147).
    debug_name: str = ""
    # Phase 5a (decisions D-211): a test's name as written (``adds``; "" for
    # every other function): a run-time root wherever tests are checked
    # (``callgraph.run_time_roots``).
    test_name: str = ""
    # Phase 6d (decisions D-353): as ``hir.HFunction``'s fields.
    thread_spawn: str = ""
    thread_start: bool = False
    thread_entries: list = field(default_factory=list)

    @property
    def entry(self) -> BasicBlock:
        return self.blocks[0]

    def local(self, place_or_id: "Place | int") -> Local:
        i = place_or_id.local if isinstance(place_or_id, Place) else place_or_id
        return self.locals[i]

    def place_type(self, place: Place) -> Type:
        """Type of a place, following projections."""
        ty = self.locals[place.local].ty
        for p in place.proj:
            ty = projected_type(ty, p)
        return ty

    def operand_type(self, op: Operand) -> Type:
        if isinstance(op, Const):
            return op.ty
        return self.place_type(op.place)

    @property
    def reachable_blocks(self) -> list[BasicBlock]:
        seen: set[int] = set()
        order: list[BasicBlock] = []
        stack = [self.entry]
        while stack:
            b = stack.pop()
            if b.id in seen:
                continue
            seen.add(b.id)
            order.append(b)
            stack.extend(reversed(b.successors))
        return order

    def predecessors(self) -> dict[int, list[BasicBlock]]:
        preds: dict[int, list[BasicBlock]] = {b.id: [] for b in self.blocks}
        for b in self.reachable_blocks:
            for s in b.successors:
                preds[s.id].append(b)
        return preds


def call_ret(fn: Function, call: Call) -> Type:
    """The result type of ``call`` (an instruction of ``fn``): the callee's
    return type, or for an indirect call the ``FnType``'s."""
    if call.func is not None:
        return call.func.ret
    if call.slot is not None:
        return call.slot.ret
    if call.callee is None:
        raise TypeError("call without a callee")
    ft = fn.operand_type(call.callee)
    if not isinstance(ft, T.FnType):
        raise TypeError(f"indirect call through a value of type {ft}")
    return ft.ret


def call_param_types(fn: Function, call: Call) -> list[Type]:
    """The parameter types of the callee of ``call`` (fixed parameters only
    for a variadic extern)."""
    out: list[Type] = []
    f = call.func
    if isinstance(f, Function):
        for lid in f.params:
            out.append(f.locals[lid].ty)
        return out
    if isinstance(f, ExternFn):
        for t in f.params:
            out.append(t)
        return out
    if call.slot is not None:
        out.append(fn.operand_type(call.args[0]))  # the view (phase 4h)
        for t in call.slot.params:
            out.append(t)
        return out
    if call.callee is None:
        raise TypeError("call without a callee")
    ft = fn.operand_type(call.callee)
    if not isinstance(ft, T.FnType):
        raise TypeError(f"indirect call through a value of type {ft}")
    for t in ft.params:
        out.append(t)
    return out


def projected_type(ty: Type, p: Projection) -> Type:
    """The type of projection ``p`` applied to a place of type ``ty``.  The
    pointee of a view (``*w``) is ``types.ErasedType`` (phase 4h, D-202)."""
    if isinstance(p, ProjDeref):
        if isinstance(ty, (T.RefType, T.RawPtrType)):
            return ty.pointee
        if isinstance(ty, T.DynType):
            return T.ErasedType(ty.iface)
        if isinstance(ty, T.SliceType):
            # The elements a slice points to: ``Ref(*s)`` reborrows the
            # slice ``s`` (a ``[]mut T`` argument or subslice, phase 5b).
            return ty.elem
        raise TypeError(f"deref of non-pointer type {ty}")
    if isinstance(p, ProjIndex):
        if isinstance(ty, T.ArrayType):
            return ty.elem
        raise TypeError(f"index projection on {ty}")
    if isinstance(p, ProjVariant):
        if T.is_enum_like(ty) and 0 <= p.index < T.variant_count(ty):
            pt = T.variant_payload(ty, p.index)
            if pt is not None:
                return pt
        raise TypeError(f"variant projection {p.index} on {ty}")
    if isinstance(ty, StructType):
        return ty.fields[p.index].ty
    if isinstance(ty, T.TupleType):
        return ty.elems[p.index]
    if isinstance(ty, T.SliceType):
        if p.index == 0:
            return T.RawPtrType(ty.elem, ty.mut)
        return T.USIZE
    raise TypeError(f"field projection on {ty}")


@dataclass
class Program:
    functions: list[Function]
    externs: list[ExternFn]
    structs: list[StructType]
    link_libs: list[str] = field(default_factory=list)
    enums: list[T.EnumType] = field(default_factory=list)
    # The pre-check functions of the `pub` generics (phase 4b, spec 6.2,
    # decisions D-148): checked by linearity.py and borrow.py only (their
    # L-codes become C003), never by ranges.py, the call graph or codegen.
    prechecks: list[Function] = field(default_factory=list)
    # The function tables of the `dyn I` views (phase 4h, decisions D-202),
    # one per (concrete type, interface), in creation order.
    vtables: list[VTable] = field(default_factory=list)
    # The functions whose addresses `pub` constants hold
    # (``hir.HProgram.pub_const_fns``): run-time roots of a library
    # without `main` (``callgraph.run_time_roots``; phase 4i review, D-207).
    pub_const_fns: list[Function] = field(default_factory=list)
    # Phase 5a (decisions D-215): the test runner ``charmi:test_main(index:
    # u32) i32`` of a `charmi0 test` executable (the program's entry point,
    # called by the start-up with the index the C `main` parsed) and the
    # number of tests it runs; None / 0 otherwise.
    test_main: Function | None = None
    test_count: int = 0


# ---------------------------------------------------------------------------
# Builder helper used by lowering and by hand-written unit tests


class FunctionBuilder:
    def __init__(self, name: str, symbol: str, ret: Type, span: Span | None = None):
        self.fn = Function(name=name, symbol=symbol, params=[], ret=ret, span=span)
        self.current = self.new_block()

    def new_local(self, ty: Type, kind: str, name: str | None = None,
                  span: Span | None = None, mutable: bool = False) -> Local:
        loc = Local(id=len(self.fn.locals), ty=ty, kind=kind, name=name, span=span, mutable=mutable)
        self.fn.locals.append(loc)
        if kind == "param":
            self.fn.params.append(loc.id)
        return loc

    def new_block(self) -> BasicBlock:
        b = BasicBlock(id=len(self.fn.blocks))
        self.fn.blocks.append(b)
        return b

    def switch_to(self, b: BasicBlock) -> None:
        self.current = b

    def emit(self, inst: Inst) -> None:
        assert self.current.term is None, "emitting into a terminated block"
        self.current.insts.append(inst)

    def terminate(self, term: Terminator) -> None:
        assert self.current.term is None, "block already terminated"
        self.current.term = term

    @property
    def terminated(self) -> bool:
        return self.current.term is not None


# ---------------------------------------------------------------------------
# Printer (``charmi0 check --dump-cir``)


def fmt_place(fn: Function, p: Place) -> str:
    s = fn.locals[p.local].display()
    for pr in p.proj:
        if isinstance(pr, ProjDeref):
            s = f"(*{s})"
        elif isinstance(pr, ProjIndex):
            s = f"{s}[{pr.index}]"
        elif isinstance(pr, ProjVariant):
            s = f"{s}.<{pr.name or pr.index}>"
        else:
            s = f"{s}.{pr.name or pr.index}"
    return s


def fmt_operand(fn: Function, op: Operand) -> str:
    if isinstance(op, Copy):
        return f"copy {fmt_place(fn, op.place)}"
    if isinstance(op, Move):
        return f"move {fmt_place(fn, op.place)}"
    return fmt_const(op)


def fmt_const(op: Const) -> str:
    v = op.value
    if isinstance(v, Function):
        return f"const @{v.symbol}: {op.ty}"
    if isinstance(v, bytes):
        return f"const {v!r}: {op.ty}"
    if v is None:
        if isinstance(op.ty, T.RawPtrType):
            return f"const null: {op.ty}"
        return "const {}"
    if isinstance(v, (bool, int, float)):
        return f"const {v}: {op.ty}"
    if isinstance(v, tuple):
        return "const <" + ", ".join(str(x) for x in v) + f">: {op.ty}"  # a vector (phase 5.3)
    return f"const static: {op.ty}"  # a `comptime.MemObject` (phase 4a, D-140)


def fmt_rvalue(fn: Function, rv: Rvalue) -> str:
    if isinstance(rv, Use):
        return fmt_operand(fn, rv.operand)
    if isinstance(rv, Ref):
        two = " (two-phase)" if rv.two_phase else ""
        return f"borrow{'_mut' if rv.mut else ''} {fmt_place(fn, rv.place)}{two}"
    if isinstance(rv, BinOp):
        return f"{rv.op} {fmt_operand(fn, rv.lhs)}, {fmt_operand(fn, rv.rhs)}"
    if isinstance(rv, UnOp):
        return f"{rv.op} {fmt_operand(fn, rv.operand)}"
    if isinstance(rv, Cast):
        chk = ""
        if rv.site is not None:
            chk = " (checked)"
        return f"cast {fmt_operand(fn, rv.operand)} : {rv.from_ty} -> {rv.to_ty}{chk}"
    if isinstance(rv, MakeStruct):
        return f"make_struct {rv.struct.name} (" + ", ".join(fmt_operand(fn, o) for o in rv.fields) + ")"
    if isinstance(rv, RawAddr):
        return f"raw_addr {fmt_place(fn, rv.place)} : {rv.ty}"
    if isinstance(rv, BitCast):
        return f"bit_cast {fmt_operand(fn, rv.operand)} : {rv.from_ty} -> {rv.to_ty}"
    if isinstance(rv, MakeAggregate):
        kind = "make_tuple" if isinstance(rv.ty, T.TupleType) else "make_array"
        return f"{kind} {rv.ty} (" + ", ".join(fmt_operand(fn, o) for o in rv.fields) + ")"
    if isinstance(rv, RepeatArray):
        return f"repeat_array {fmt_operand(fn, rv.operand)} ** {rv.count} : {rv.ty}"
    if isinstance(rv, MakeSlice):
        end = ""
        if rv.end is not None:
            end = f" (end {fmt_operand(fn, rv.end)}, checked)"
        return (f"make_slice {fmt_operand(fn, rv.ptr)} + {fmt_operand(fn, rv.start)}, "
                f"len {fmt_operand(fn, rv.len)}{end} : {rv.ty}")
    if isinstance(rv, MakeEnum):
        vname = T.variant_name(rv.ty, rv.variant)
        if rv.payload is None:
            return f"make_enum {rv.ty}.{vname}"
        return f"make_enum {rv.ty}.{vname}({fmt_operand(fn, rv.payload)})"
    if isinstance(rv, Discriminant):
        return f"discriminant {fmt_place(fn, rv.place)}"
    if isinstance(rv, IndexRef):
        chk = ""
        if rv.site is not None:
            chk = " (checked)"
        return f"index_ref {fmt_operand(fn, rv.ptr)}[{fmt_operand(fn, rv.index)}]{chk} : {rv.ty}"
    if isinstance(rv, OverflowOp):
        return f"{rv.op}_overflow {fmt_operand(fn, rv.lhs)}, {fmt_operand(fn, rv.rhs)} : {rv.ty}"
    if isinstance(rv, TakeElem):
        return f"take_elem {fmt_place(fn, rv.place)}[{fmt_operand(fn, rv.index)}]"
    if isinstance(rv, EnterRecursion):
        return f"enter_recursion (max_depth {rv.max_depth})"
    if isinstance(rv, MakeLinearDyn):
        ltable = "<no table>"
        if rv.table is not None:
            ltable = "@" + rv.table.name
        return f"make_linear_dyn {fmt_operand(fn, rv.ref)}, {ltable} : {rv.ty}"
    if isinstance(rv, LinearDynView):
        return f"linear_dyn_view {fmt_operand(fn, rv.ref)} : {rv.ty}"
    if isinstance(rv, MakeView):
        table = "<no table>"
        if rv.table is not None:
            table = "@" + rv.table.name
        return f"make_view {fmt_operand(fn, rv.ref)}, {table} : {rv.ty}"
    if isinstance(rv, ViewConst):
        return f"view_const {fmt_place(fn, rv.place)}.<{rv.name} #{rv.index}> : {rv.ty}"
    if isinstance(rv, Intrinsic):
        ops = ", ".join(fmt_operand(fn, a) for a in rv.args)
        targ = ""
        if rv.type_arg is not None:
            targ = f"<{rv.type_arg}>"
        return f"intrinsic {rv.name}{targ}({ops}) : {rv.ty}"
    if isinstance(rv, VectorOp):
        vops = ", ".join(fmt_operand(fn, a) for a in rv.args)
        ext = ""
        if isinstance(rv.extra, tuple):
            ext = " [" + ", ".join(str(k) for k in rv.extra) + "]"
        elif isinstance(rv.extra, Type):
            ext = f" <{rv.extra}>"
        chk = ""
        if rv.site is not None:
            chk = " (checked)"
        return f"vector {rv.op}({vops}){ext}{chk} : {rv.ty}"
    if isinstance(rv, Upcast):
        path = ", ".join(str(k) for k in rv.path)
        return f"upcast {fmt_operand(fn, rv.operand)} via [{path}] : {rv.ty}"
    raise TypeError(rv)


def fmt_inst(fn: Function, inst: Inst) -> str:
    if isinstance(inst, Assign):
        ty = fn.place_type(inst.dest)
        proven = ""
        if inst.proven:
            proven = "  (proven)"
        return f"{fmt_place(fn, inst.dest)} = {fmt_rvalue(fn, inst.value)}    : {ty}{proven}"
    if isinstance(inst, Call):
        if isinstance(inst.func, Function):
            callee = "@" + inst.func.symbol
        elif isinstance(inst.func, ExternFn):
            callee = "@" + inst.func.name
        elif inst.callee is not None:
            callee = "indirect " + fmt_operand(fn, inst.callee)
        elif inst.slot is not None and inst.slot.consumes:
            callee = f"consume <{inst.slot.iface}.{inst.slot.name} #{inst.slot.slot}>"  # phase 5c
        elif inst.slot is not None:
            callee = f"view <{inst.slot.iface}.{inst.slot.name} #{inst.slot.slot}>"
        else:
            callee = "<no callee>"
        args = ", ".join(fmt_operand(fn, a) for a in inst.args)
        lhs = f"{fmt_place(fn, inst.dest)} = " if inst.dest is not None else ""
        unsafe = "  (unsafe block)" if inst.in_unsafe else ""
        return f"{lhs}call {callee}({args}){unsafe}"
    if isinstance(inst, StorageLive):
        return f"storage_live {fn.locals[inst.local].display()}"
    if isinstance(inst, StorageDead):
        return f"storage_dead {fn.locals[inst.local].display()}"
    if isinstance(inst, Discard):
        return f"discard {fmt_operand(fn, inst.operand)}"
    if isinstance(inst, Destructure):
        if inst.variant >= 0:
            vname = T.variant_name(fn.place_type(inst.place), inst.variant)
            return f"destructure {fmt_place(fn, inst.place)} (as {vname})"
        return f"destructure {fmt_place(fn, inst.place)}"
    if isinstance(inst, IterEnd):
        return f"iter_end {fmt_place(fn, inst.place)}"
    if isinstance(inst, Forget):
        return f"forget {fmt_place(fn, inst.place)}"
    if isinstance(inst, ErrDeferBegin):
        names = ", ".join(fmt_place(fn, p) for p in inst.places)
        return f"errdefer_begin #{inst.id} ({names})"
    if isinstance(inst, ErrDeferEnd):
        return f"errdefer_end #{inst.id}"
    raise TypeError(inst)


def fmt_term(fn: Function, t: Terminator | None) -> str:
    if t is None:
        return "<no terminator>"
    if isinstance(t, Goto):
        return f"goto bb{t.target.id}"
    if isinstance(t, Branch):
        return f"br {fmt_operand(fn, t.cond)}, bb{t.then.id}, bb{t.else_.id}"
    if isinstance(t, Return):
        return "return" if t.value is None else f"return {fmt_operand(fn, t.value)}"
    return "unreachable"


def format_function(fn: Function) -> str:
    params = ", ".join(f"{fn.locals[i].display()}: {fn.locals[i].ty}" for i in fn.params)
    rec = ""
    if fn.max_depth > 0:
        rec = f"@recursive(max_depth = {fn.max_depth}) "
    lines = [f"{rec}fn @{fn.symbol}({params}) -> {fn.ret} {{"]
    for loc in fn.locals:
        if loc.kind != "param":
            mut = "mut " if loc.mutable else ""
            lines.append(f"    local {mut}{loc.display()}: {loc.ty}    // {loc.kind}")
    for b in fn.reachable_blocks:
        tags = []
        if b.loop_span is not None:
            tags.append("loop_header")
        if b.merge_span is not None:
            tags.append("merge")
        lines.append(f"bb{b.id}:" + (f"    // {' '.join(tags)}" if tags else ""))
        for inst in b.insts:
            lines.append("    " + fmt_inst(fn, inst))
        lines.append("    " + fmt_term(fn, b.term))
    lines.append("}")
    return "\n".join(lines)


def format_vtable(t: VTable) -> str:
    """``vtable @vtable.File.Writer = File as Writer { ... }`` (phase 4h)."""
    lines = [f"vtable @{t.name} = {t.concrete} as {t.iface} {{"]
    i = 0
    while i < len(t.methods):
        lines.append(f"    fn #{i} {t.method_names[i]} = @{t.methods[i].symbol}")
        i += 1
    i = 0
    while i < len(t.consts):
        lines.append(f"    const #{i} {t.const_names[i]} = {fmt_const(t.consts[i])}")
        i += 1
    i = 0
    while i < len(t.embeds):
        lines.append(f"    embed #{i} {t.embeds[i].iface} = @{t.embeds[i].name}")
        i += 1
    i = 0
    while i < len(t.consumers):
        # A consuming slot of a `linear dyn` (phase 5c, D-237).
        lines.append(f"    consume #{i} {t.consumer_names[i]} = @{t.consumers[i].symbol}")
        i += 1
    lines.append("}")
    return "\n".join(lines)


def format_program(prog: Program) -> str:
    parts = []
    for e in prog.externs:
        ps = ", ".join(str(p) for p in e.params)
        if e.variadic:
            ps = ps + ", ..." if ps else "..."
        hint = ""
        if e.stack_hint >= 0:
            hint = f"@stack_hint({e.stack_hint}) "
        parts.append(f"{hint}extern \"{e.abi}\" fn @{e.name}({ps}) -> {e.ret}")
    for vt in prog.vtables:
        if not vt.reachable:
            # No conversion in reachable code makes it: codegen leaves it
            # out, like an unreachable function (phase 4i, D-207).
            parts.append("; not reachable at run time\n" + format_vtable(vt))
        else:
            parts.append(format_vtable(vt))
    for f in prog.functions:
        if not f.reachable:
            # Lowered and checked, but no run-time root reaches it: neither
            # P006 / P007 nor codegen see it (phase 4i, decisions D-207).
            parts.append("; not reachable at run time\n" + format_function(f))
        else:
            parts.append(format_function(f))
    return "\n\n".join(parts) + "\n"
