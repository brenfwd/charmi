"""Borrow checker on CIR (spec 4.4, simplified NLL; docs/internals.md "CIR checkers").

API: ``check_program(prog, diags)``.  Errors: B001, B002, B003, B004, L008
(decisions D-012).  Rules beyond the spec: decisions D-007, D-034, D-036,
D-047 (references leaving the function), D-048 (two-phase receivers),
D-093 (the call-store model at any depth; closures holding borrows), D-097
(view types, B004, per-parameter EXTERNAL, type-filtered call results),
D-099 (raw-pointer owners, copies out of views, the view rule per function).

Model
-----

* **Loans.**  Every ``Assign(dest, Ref(place, mut))`` creates one loan on
  ``place`` (shared or mutable).  A loan on a place with ``ProjDeref`` is a
  reborrow of the referent of the reference local at its base.
* **May-hold analysis** (forward, union at joins): for each local, the set of
  loans its value may depend on.
  - ``Ref(p)`` holds the new loan plus every loan ``p``'s local holds (a
    reborrow ``&mut *r`` keeps ``r``'s loans alive; ``&r`` keeps the loans of
    the reference ``r`` alive).
  - ``Copy``/``Move`` of a value whose type contains a reference propagates
    the loans of the source local -- for a place behind a deref only those
    its type allows it to depend on (``value_loans``, D-099); values
    without references hold nothing (except owners of reference-holding
    memory behind raw pointers, ``carries_loans``).
  - A call's result (if its type contains a reference) holds the loans of
    its reference-carrying arguments that its type allows it to depend on
    (``call_result_loans``, D-097; a place reaching a ``&mut`` or a raw
    pointer keeps its loan, D-099).  A call also counts as a store,
    through every ``&mut`` reachable from an argument and at any depth, of
    every argument loan a reference in it could depend on (``store(&mut p,
    &x)``, ``set(&x)`` for a closure with a ``&mut p`` capture; D-093):
    into each place the argument may reach whose type could hold such a
    reference, and into SINK if a pointee type it may reach could (not its
    own pointee when the argument always points into the frame: ``&mut x``
    of a local, a reborrow or copy of such a reference, ``local_ref``); raw
    pointers count as references to memory of their pointee type there
    (D-099).
  - Assigning a whole local replaces (kills) its set; assigning a field adds;
    storing through a reference adds the loans both to the reference and to
    every local that reference may point to (whose type can contain the
    stored value).  ``StorageLive``/``StorageDead`` clear the set.
  - Each reference-carrying parameter starts holding its own pseudo-loan
    EXTERNAL (it may point outside the function, D-097); a store through a
    reference that holds one lands in the pseudo-holder SINK, memory outside
    the function, which is live everywhere.
  - Overwriting a whole local ``r`` (or ending its storage) also kills the
    loans on places *through* it (``&mut *r``) everywhere: they reborrow the
    old referent, which the new ``r`` does not reach, and they keep holding
    the loans they inherited from ``r`` (so ``y = f(&mut *y)`` is accepted
    while the original referent stays borrowed).
* **Liveness** (backward): a local is live at a point if its current value may
  be read later (any operand, borrow, or store through it) before it is
  overwritten as a whole or its storage ends.
* A loan is **live** at a point if a live local may hold it.

Access checks (only loans whose place has the same base local and overlaps
the accessed place, i.e. one projection list is a prefix of the other, so
disjoint fields never conflict; an access *through* a reference ``*r`` has
base ``r``, so it never conflicts with the loan ``r`` holds on its referent):

* read/copy, or shared borrow, while a mutable loan is live: B001
* mutable borrow or assignment: B001 against a mutable loan, B002 against a
  shared one (an assignment to ``r`` does not conflict with loans on places
  behind a deref of ``r``, e.g. a live reborrow ``&mut *r``: the write
  replaces the pointer, not the memory the reborrow points to)
* move of a linear place while any loan is live: L008; of an affine place
  (``&mut``): B002
* ``RawAddr(p)`` (``.ptr`` of an array) creates no loan: raw pointers are
  not tracked (using one is unsafe); it is checked as a read of ``p``
* ``Discriminant(p)`` is a read of ``p``; a payload place ``e.<k>`` is a
  part of ``e`` (prefix overlap); ``MakeEnum`` holds its payload's loans and
  ``IndexRef(ptr, i)`` (``xs.get(i)``) those of ``ptr`` (decisions D-070,
  D-072)
* ``TakeElem(a, i)`` (a by-value ``for`` loop, decisions D-080) reads the
  holder ``a`` (a move of a non-copyable element is checked like a move of
  ``a``); the element holds ``a``'s loans.  ``IterEnd`` is no access.
* ``StorageDead(l)`` while a loan on ``l``'s own storage is live: B003
  (not for ``Function.frozen_locals``, D-144)
* ``Return`` while SINK holds a loan on a temporary's own storage
  (temporaries have no StorageDead): B003 at the return
* ``Return`` whose value holds a loan on this frame's storage (a local, a
  parameter slot, a temporary), or -- for a result type containing a view
  type -- the first return (in source order) at which the EXTERNAL loans of
  all returns so far belong to more than one parameter: B004 at the return
  (D-097, D-099); such a loan is not reported again as B003 at its
  StorageDead.  A top-level comptime evaluation (``Function.frozen_result``,
  D-144) has no B004: its result is frozen, so it may borrow the frame
* one conflict (B001 / B002 / L008) per place and source position (D-099)

Operands are checked against loans held by locals live *before* the
instruction (so ``f(move r, copy x)`` with ``r = &mut x`` conflicts); the
destination write is checked against loans held by locals live *after* it
(so ``x = f(&mut x)`` and ``x = copy *r`` with ``r`` dead afterwards are
fine).

Two-phase receiver borrows (``Ref.two_phase``, decisions D-048): lowering
creates the receiver borrow first; while the receiver temporary is the
loan's only live holder the loan is *reserved* and conflicts only with a
move of the place.  The call that consumes the temporary activates it: it
is checked there like a fresh ``&mut`` against every other live loan, and
afterwards (held by the call result, if at all) it is an ordinary mutable
loan.  So ``v.push(v.len())`` is accepted.

Diagnostics: a ``Ref(mut)`` that conflicts with the loan it created itself
in an earlier loop iteration is reported as "borrowed again", naming the
live local that still holds that loan and the assignment that stored it
there (``acquisition_span`` replays the may-hold transfer); for the
per-iteration reborrow of a ``&mut`` ``for`` loop the hidden reference's
``Local.referent`` names the array (decisions D-083).
"""

from __future__ import annotations

from . import cir
from . import phases
from . import types as T
from .diagnostics import Diagnostics, Label, Span, iteration_notes, note_instance_errors, precheck_errors
from .linearity import RoundQueue, dataflow_check_enabled, check_terminators, fallback_span, place_name, reverse_postorder

READ = "read"
MOVE = "move"
BORROW_SHARED = "borrow"
BORROW_MUT = "borrow_mut"
WRITE = "write"

MAX_ROUNDS = 10000

# Pseudo-local for memory outside the function (decisions D-047): the
# referents of reference parameters.  It "holds" every loan stored into such
# memory and is live everywhere, because the caller may use those references
# after the function returns.
SINK = -2

# The pseudo-loans EXTERNAL (decisions D-047, D-097): one per
# reference-carrying parameter, held by it at entry: "this value may point to
# memory outside the function, reached through parameter p" (``Loan.param``).
# Their place is ``Place(SINK)``, so they never overlap an accessed place,
# and a store through a reference holding one lands in SINK.  At a `return`
# they name the parameters a returned reference is derived from (B004).


class Loan:
    def __init__(self, id: int, place: cir.Place, mut: bool, span: Span | None,
                 two_phase: bool = False, origin: int = -1, param: int = -1):
        self.id = id
        self.place = place
        self.mut = mut
        self.span = span
        # Decisions D-048: a mutable receiver borrow that stays *reserved*
        # (conflicting only with moves) while ``origin``, the temporary it
        # was assigned to, is its only holder, i.e. until the call.
        self.two_phase = two_phase
        self.origin = origin
        # For an EXTERNAL pseudo-loan: the parameter (local id) whose
        # outside memory it stands for (decisions D-097); else -1.
        self.param = param

    @property
    def external(self) -> bool:
        return self.place.local == SINK


def frame_ref_source(v: cir.Rvalue) -> int:
    """For ``collect_local_refs``: -1 if the value ``v`` is a borrow of a
    place not behind a deref (it points into the frame), the local ``r`` if
    it points wherever the reference ``r`` does (``&mut *r``, ``&(*r).f``,
    a copy / move of ``r``), -2 if it may point anywhere."""
    if isinstance(v, cir.Ref):
        p = v.place
        if not p.has_deref:
            return -1
        if not isinstance(p.proj[0], cir.ProjDeref):
            return -2
        k = 1
        while k < len(p.proj):
            if isinstance(p.proj[k], cir.ProjDeref):
                return -2  # through a reference stored in the referent
            k += 1
        return p.local
    if isinstance(v, cir.Use):
        op = v.operand
        if isinstance(op, (cir.Copy, cir.Move)) and len(op.place.proj) == 0:
            return op.place.local
    return -2


def owned_field(st: T.StructType, fty: T.Type) -> T.Type:
    """The type a field of ``st`` counts as: for a std owner (``Box(T)``,
    decisions D-233) a raw pointer field counts as its pointee stored
    inline -- the block is the owner's alone -- otherwise the field type."""
    if st.owner and isinstance(fty, T.RawPtrType):
        return fty.pointee
    return fty


def interior_mut(ty: T.Type) -> bool:
    """True if ``ty`` is a std struct whose methods store values through a
    shared reference to it (``INTERIOR_MUT``: `Channel(T)`, `Inbox(T)`,
    `Mutex(T)`, `RwLock(T)`; decisions D-400, D-410): memory behind a ``&``
    of it is writable."""
    return isinstance(ty, T.StructType) and ty.interior


def sealed_iface(iface) -> bool:
    """``sealed_view`` for an interface (decisions D-232, D-246)."""
    lay = iface.view_layout
    return lay is not None and not lay.accepts_refs


def sealed_view(ty: T.DynType) -> bool:
    """True if code holding the view ``ty`` cannot store a reference into
    the memory behind it: none of its interface's view-callable methods
    takes a reference or returns a pointer to reference-holding memory
    (``ViewLayout.accepts_refs``), so the erased value is reachable only
    through methods that cannot receive one (phase 5b, decisions D-232: an
    ``Allocator``'s ``dyn &RawAllocator``)."""
    lay = ty.iface.view_layout
    return lay is not None and not lay.accepts_refs


def view_may_store(ty: T.DynType, holder: T.Type) -> bool:
    """True if code holding the view ``ty`` could store a reference into
    memory of type ``holder`` behind it (phase 5f, decisions D-265): the
    erased value is reachable only through the interface's view-callable
    methods, so a reference reaches it only as an argument of one of them
    (``ViewLayout.ref_params``); ``holder`` must be able to hold a
    reference to a type reachable in such an argument.  A method returning
    a pointer to reference-holding memory, an argument reaching raw memory
    or an erased view, and an unknown layout answer True."""
    lay = ty.iface.view_layout
    if lay is None or lay.ref_returns:
        return True
    held: list[T.Type] = []
    ref_pointees(holder, held, set(), True, True)
    if len(held) == 0:
        return False
    for pt in lay.ref_params:
        if reaches_raw_ptr(pt):
            return True
        reach: list[T.Type] = []
        ref_pointees(pt, reach, set(), True)
        for r in reach:
            if isinstance(r, T.ErasedType):
                return True
        if types_overlap(held, reach):
            return True
    return False


def view_may_receive(ty: T.DynType, place_ty: T.Type) -> bool:
    """True if a reference into a place of type ``place_ty`` could be
    handed to the erased value behind the view ``ty`` (phase 5f fixer,
    decisions D-266): only as an argument of one of the interface's
    view-callable methods (``ViewLayout.ref_params``), so one of their
    parameter types must be able to point into it.  A method returning a
    pointer to reference-holding memory, a parameter reaching a raw
    pointer or an erased view, and an unknown layout answer True."""
    lay = ty.iface.view_layout
    if lay is None or lay.ref_returns:
        return True
    for pt in lay.ref_params:
        if reaches_raw_ptr(pt):
            return True
        reach: list[T.Type] = []
        ref_pointees(pt, reach, set(), True)
        for r in reach:
            if isinstance(r, T.ErasedType):
                return True
        if can_point_into(pt, place_ty, True, True):
            return True
    return False


def ref_pointees(ty: T.Type, out: list[T.Type], visiting: set[int], raw: bool = False,
                 store: bool = False) -> None:
    """Pointee types of every reference reachable in a value of type ``ty``
    (with ``raw``, of every raw pointer too: the call-store model treats
    memory owned through a ``*mut P`` as memory of type ``P``, D-099).

    ``visiting`` (here and in the other type walks of this module) holds
    every struct / enum this query has explored and is never emptied, as in
    ``types.is_linear``: one reached again -- through a pointer cycle or a
    second field of the same type -- adds nothing new, so a query is linear
    in the number of types even for a DAG of them (``S{k} = struct { a:
    &S{k-1}, b: &S{k-1} }``; decisions D-099)."""
    if isinstance(ty, T.RefType) or (raw and isinstance(ty, T.RawPtrType)):
        out.append(ty.pointee)
        ref_pointees(ty.pointee, out, visiting, raw, store)
    elif isinstance(ty, T.LinearDynType):
        # An owned erased box (phase 5c, D-240): a raw data pointer to a
        # value of one of the types with a table for its interface, plus
        # the box's `Allocator` view.  Like a std owner's field (D-233,
        # ``owned_field``) the box counts as the erased value stored inline:
        # its references are walked, the box itself is no pointee (else a
        # `List(linear dyn I)` could point into itself; D-281).
        if raw:
            ref_pointees(T.ErasedType(ty.iface), out, visiting, raw, store)
        if ty.alloc is not None:
            ref_pointees(ty.alloc, out, visiting, raw, store)
    elif isinstance(ty, T.DynType):
        # A view points to a value of one of the types that have a table
        # for its interface (the program is closed after sema: phase 4h,
        # decisions D-203), its erased pointee.  As a store target
        # (``store``) a sealed view reaches nothing (D-232).
        et = T.ErasedType(ty.iface)
        out.append(et)
        if store and sealed_view(ty):
            # The view itself may be overwritten to point elsewhere, but
            # the memory behind it receives no store (D-240 refines D-232).
            return
        ref_pointees(et, out, visiting, raw, store)
    elif isinstance(ty, T.ErasedType):
        # The references inside a value of each of those types (each
        # interface once: a type with a table may hold a view of it).
        if ty.iface.uid in visiting:
            return
        visiting.add(ty.iface.uid)
        for ct in ty.iface.view_types:
            ref_pointees(ct, out, visiting, raw, store)
    elif isinstance(ty, T.SliceType):
        out.append(ty.elem)
        ref_pointees(ty.elem, out, visiting, raw, store)
    elif isinstance(ty, T.StructType):
        if ty.uid in visiting:
            return
        visiting.add(ty.uid)
        for f in ty.fields:
            ref_pointees(owned_field(ty, f.ty), out, visiting, raw, store)
    elif isinstance(ty, T.TupleType):
        for e in ty.elems:
            ref_pointees(e, out, visiting, raw, store)
    elif isinstance(ty, T.ArrayType):
        ref_pointees(ty.elem, out, visiting, raw, store)
    elif isinstance(ty, T.EnumType):
        if ty.uid in visiting:
            return
        visiting.add(ty.uid)
        for v in ty.variants:
            if v.payload is not None:
                ref_pointees(v.payload, out, visiting, raw, store)


def writable_pointees(ty: T.Type, out: list[T.Type], visiting: set[int], writable: bool) -> None:
    """``ref_pointees`` (with ``raw``) restricted to memory a callee can
    write (phase 5b): a pointee is listed only when the pointer to it is a
    ``&mut``, ``[]mut``, mutable view or raw pointer (memory behind a shared
    reference cannot be written, even when the reference itself sits in
    writable memory); a shared reference, slice or view is followed to find
    such a pointer deeper, without listing what it points to.  ``writable``
    (whether the memory being walked is writable) only keys ``visiting``."""
    if isinstance(ty, T.RefType) or isinstance(ty, T.RawPtrType):
        w = isinstance(ty, T.RawPtrType) or ty.mut or interior_mut(ty.pointee)
        if w:
            out.append(ty.pointee)
        writable_pointees(ty.pointee, out, visiting, w)
    elif isinstance(ty, T.LinearDynType):
        et = T.ErasedType(ty.iface)
        out.append(et)  # its owned box, through a raw pointer (D-240)
        writable_pointees(et, out, visiting, True)
        if ty.alloc is not None:
            writable_pointees(ty.alloc, out, visiting, writable)
    elif isinstance(ty, T.DynType):
        if sealed_view(ty):
            return  # its memory cannot receive a store (D-232)
        et = T.ErasedType(ty.iface)
        w = ty.mut
        if w:
            out.append(et)
        writable_pointees(et, out, visiting, w)
    elif isinstance(ty, T.ErasedType):
        key = ty.iface.uid * 2 + (1 if writable else 0)
        if -key - 1 in visiting:
            return
        visiting.add(-key - 1)
        for ct in ty.iface.view_types:
            writable_pointees(ct, out, visiting, writable)
    elif isinstance(ty, T.SliceType):
        w = ty.mut
        if w:
            out.append(ty.elem)
        writable_pointees(ty.elem, out, visiting, w)
    elif isinstance(ty, T.StructType):
        key = ty.uid * 2 + (1 if writable else 0)
        if key in visiting:
            return
        visiting.add(key)
        for f in ty.fields:
            writable_pointees(owned_field(ty, f.ty), out, visiting, writable)
    elif isinstance(ty, T.TupleType):
        for e in ty.elems:
            writable_pointees(e, out, visiting, writable)
    elif isinstance(ty, T.ArrayType):
        writable_pointees(ty.elem, out, visiting, writable)
    elif isinstance(ty, T.EnumType):
        key = ty.uid * 2 + (1 if writable else 0)
        if key in visiting:
            return
        visiting.add(key)
        for v in ty.variants:
            if v.payload is not None:
                writable_pointees(v.payload, out, visiting, writable)


def has_component(container: T.Type, ty: T.Type, visiting: set[int]) -> bool:
    """True if a value of type ``ty`` can be stored inline in ``container``
    (``container`` itself or a field / element of it, transitively).  A
    struct / enum explored once is not explored again (``ref_pointees``): a
    False below it stays False, a True ends the whole query.  A view's
    erased pointee (``types.ErasedType``) is each of the types with a table
    for its interface (decisions D-203)."""
    if container == ty:
        return True
    if isinstance(container, T.ErasedType):
        for ct in container.iface.view_types:
            if has_component(ct, ty, visiting):
                return True
        return False
    if isinstance(ty, T.ErasedType):
        for ct in ty.iface.view_types:
            if has_component(container, ct, visiting):
                return True
        return False
    if isinstance(container, T.LinearDynType):
        # An owner like Box(T) (D-233): its box counts as the erased value
        # stored inline, so a reference into the box (`&u32` into a `Step`
        # behind a `linear dyn Job`) keeps the holder borrowed (D-279, D-281).
        return has_component(T.ErasedType(container.iface), ty, visiting)
    if isinstance(container, T.StructType):
        if container.sealed_fields:
            return False  # nothing points into its fields (D-279)
        if container.uid in visiting:
            return False
        visiting.add(container.uid)
        for f in container.fields:
            if has_component(owned_field(container, f.ty), ty, visiting):
                return True
        return False
    if isinstance(container, T.TupleType):
        for e in container.elems:
            if has_component(e, ty, visiting):
                return True
        return False
    if isinstance(container, T.ArrayType):
        return has_component(container.elem, ty, visiting)
    if isinstance(container, T.EnumType):
        if container.uid in visiting:
            return False
        visiting.add(container.uid)
        for v in container.variants:
            if v.payload is not None and has_component(v.payload, ty, visiting):
                return True
        return False
    return False


def can_point_into(holder: T.Type, place_ty: T.Type, raw: bool = False, store: bool = False) -> bool:
    """True if a value of type ``holder`` can contain a reference to (a part
    of) a place of type ``place_ty``, so it may depend on a loan on that
    place: some pointee type reachable in ``holder`` (with ``raw``, through
    raw pointers too) is ``place_ty``, a component of it (`&mut a.x`
    depends on the loan on `a`), or contains it."""
    pointees: list[T.Type] = []
    ref_pointees(holder, pointees, set(), raw, store)
    for pt in pointees:
        if has_component(place_ty, pt, set()) or encloses(pt, place_ty):
            return True
    return False


def encloses(pointee: T.Type, memory: T.Type) -> bool:
    """True if a reference to ``pointee`` may point to an object that
    contains memory of type ``memory`` (the reverse direction of the
    overlap tests: `&a` against a loan on `a.x`).  An allocator object --
    the erased pointee of a sealed view (an ``Allocator``'s ``dyn
    &RawAllocator``, D-232) -- never does: a view of one is made only from a
    reference to the whole object (``x.allocator()``), never from a
    reference into its parts, so a `[]u8` cannot become an ``Allocator``
    even though a ``PageAllocator`` holds a ``u8`` (phase 6.1b review,
    decisions D-419)."""
    if isinstance(pointee, T.ErasedType) and sealed_iface(pointee.iface):
        return False
    return has_component(pointee, memory, set())


def types_overlap(pointees: list[T.Type], memory: list[T.Type]) -> bool:
    """True if a reference to one of the ``pointees`` types could point into
    (a part of) memory of one of the ``memory`` types, or the other way
    round (as ``can_point_into``)."""
    for pt in pointees:
        for mt in memory:
            if has_component(mt, pt, set()) or encloses(pt, mt):
                return True
    return False


def reaches_mut_ref(ty: T.Type) -> bool:
    """True if a value of type ``ty`` holds a ``&mut``, inline or behind
    one of its references."""
    return _reaches(ty, False, set())


def reaches_raw_ptr(ty: T.Type) -> bool:
    """True if a value of type ``ty`` holds a raw pointer (``*T``, ``?*T``),
    inline or behind one of its references: it may own memory of any type
    that the borrow checker does not track (unsafe code may cast the
    pointer), such as a heap cell (decisions D-099)."""
    return _reaches(ty, True, set())


def reaches_open_raw(ty: T.Type) -> bool:
    """``reaches_raw_ptr``, but a raw pointer to a sealed std struct (one
    declaring ``SEALED_FIELDS``: std.fiber's ``Anchor``) does not count: no
    reference points into its memory, so it owns no memory a stored
    reference could point into (decisions D-400, refining D-240 / D-264)."""
    return _reaches(ty, True, set(), True)


def _reaches(ty: T.Type, raw: bool, visiting: set[int], open_only: bool = False) -> bool:
    """``reaches_raw_ptr`` (``raw``) or ``reaches_mut_ref``; ``open_only``:
    ``reaches_open_raw``."""
    if isinstance(ty, T.RawPtrType):
        if open_only and isinstance(ty.pointee, T.StructType) and ty.pointee.sealed_fields:
            return False
        return raw
    if isinstance(ty, T.LinearDynType):
        # It owns its erased box through a raw data pointer and holds the
        # box's `Allocator` view.  Like a std owner (D-233) the pointer
        # counts as the erased value stored inline, so it reaches what the
        # types with a table for the interface reach (decisions D-240,
        # D-279); ``has_component`` and ``ref_pointees`` agree (D-281).
        return _reaches(T.ErasedType(ty.iface), raw, visiting, open_only)
    if isinstance(ty, T.RefType):
        if ty.mut and not raw:
            return True
        return _reaches(ty.pointee, raw, visiting, open_only)
    if isinstance(ty, T.DynType):
        # A mutable view is a `&mut`; behind it is a value of one of the
        # types with a table for its interface (decisions D-203).
        if ty.mut and not raw:
            return True
        if sealed_view(ty):
            return False  # only methods that yield no reference reach it (D-232)
        return _reaches(T.ErasedType(ty.iface), raw, visiting, open_only)
    if isinstance(ty, T.ErasedType):
        if ty.iface.uid in visiting:
            return False
        visiting.add(ty.iface.uid)
        for ct in ty.iface.view_types:
            if _reaches(ct, raw, visiting, open_only):
                return True
        return False
    if isinstance(ty, T.SliceType):
        if ty.mut and not raw:
            return True  # a `[]mut T` is a `&mut` to its elements (phase 5b)
        return _reaches(ty.elem, raw, visiting, open_only)
    if isinstance(ty, T.StructType):
        if ty.uid in visiting:
            return False
        visiting.add(ty.uid)
        for f in ty.fields:
            inner = owned_field(ty, f.ty)
            if _reaches(inner, raw, visiting, open_only):
                return True
        return False
    if isinstance(ty, T.EnumType):
        if ty.uid in visiting:
            return False
        visiting.add(ty.uid)
        for v in ty.variants:
            if v.payload is not None and _reaches(v.payload, raw, visiting, open_only):
                return True
        return False
    if isinstance(ty, T.TupleType):
        for e in ty.elems:
            if _reaches(e, raw, visiting, open_only):
                return True
        return False
    if isinstance(ty, T.ArrayType):
        return _reaches(ty.elem, raw, visiting, open_only)
    return False


def packed_field_on(fn: cir.Function, place: cir.Place) -> tuple[T.StructType, int] | None:
    """The last field of a ``@repr(c, packed)`` struct whose type needs an
    alignment above 1 that ``place`` lies in (after its last deref), or
    None (phase 6a, D-331)."""
    ty = fn.locals[place.local].ty
    found: tuple[T.StructType, int] | None = None
    for p in place.proj:
        if isinstance(p, cir.ProjDeref):
            found = None
        elif isinstance(p, cir.ProjField) and isinstance(ty, T.StructType) and ty.packed:
            if T.misaligned_field(ty, p.index):
                found = (ty, p.index)
        ty = cir.projected_type(ty, p)
    return found


def union_alias(fn: cir.Function, place: cir.Place) -> cir.Place:
    """``place`` cut before its first member of an untagged union (phase 6a,
    decisions D-332): every member of a union is the same memory, so for
    the access checks ``u.a`` and ``u.b`` are both ``u``."""
    ty = fn.locals[place.local].ty
    k = 0
    while k < len(place.proj):
        p = place.proj[k]
        if isinstance(p, cir.ProjField) and isinstance(ty, T.StructType) and ty.is_union:
            return cir.Place(place.local, place.proj[:k])
        ty = cir.projected_type(ty, p)
        k += 1
    return place


def behind_deref(outer: cir.Place, inner: cir.Place) -> bool:
    """True if ``inner`` extends ``outer`` with a projection list that contains
    a deref, i.e. ``inner`` lives in memory reached through a pointer stored
    in ``outer`` rather than inside ``outer`` itself."""
    if not outer.is_prefix_of(inner) or len(inner.proj) == len(outer.proj):
        return False
    i = len(outer.proj)
    while i < len(inner.proj):
        if isinstance(inner.proj[i], cir.ProjDeref):
            return True
        i += 1
    return False


class TypeMemos:
    """The memoized type queries of the checker, shared by every function of
    one ``check_program`` (phase 5i, decisions D-288): each answer depends
    on its types only, and no type changes after sema (the program is
    closed, D-203; a ``ParamType`` is never walked into)."""

    def __init__(self) -> None:
        self.pointee: dict[T.Type, list[T.Type]] = {}
        self.owns: dict[T.Type, bool] = {}
        self.raw: dict[T.Type, bool] = {}
        self.open_raw: dict[T.Type, bool] = {}
        self.compat: dict[tuple[T.Type, T.Type], bool] = {}
        self.raw_ref: dict[T.Type, bool] = {}
        self.writable: dict[tuple[T.Type, bool], list[T.Type]] = {}
        self.raw_pointees: dict[tuple[T.Type, bool], list[T.Type]] = {}
        self.point_into: dict[tuple[T.Type, T.Type, bool, bool], bool] = {}
        self.view_store: dict[tuple[T.Type, T.Type], bool] = {}
        self.view_receive: dict[tuple[T.Type, T.Type], bool] = {}
        self.part: dict[tuple[T.Type, T.Type], bool] = {}


class _FnChecker:
    def __init__(self, fn: cir.Function, diags: Diagnostics, memos: TypeMemos | None = None):
        self.fn = fn
        if memos is None:
            memos = TypeMemos()
        self.memos = memos
        self.diags = diags
        self.check = False  # also run the old sweeps and compare (CHARMI0_DATAFLOW_CHECK, phase 5i)
        self.ud_memo: dict[int, list[tuple[list[int], list[int]]]] = {}  # block id -> uses / defs (phase 5i)
        self.gk_memo: dict[int, tuple[set[int], set[int]]] = {}  # block id -> liveness gen / kill (phase 5i)
        self.loans: list[Loan] = []
        self.loan_at: dict[tuple[int, int], int] = {}  # (block id, inst index) -> loan id
        # Reference locals that always point into this frame, never outside
        # it (``collect_local_refs``, decisions D-093): local -> a local it
        # was derived from.
        self.local_ref: dict[int, int] = {}
        # local id -> loans on places *through* that local (reborrows of its referent)
        self.deref_loans: dict[int, list[int]] = {}
        self.reported: set[tuple[str, int, Span | None]] = set()
        # Phase 6d (D-353): the locals a refused scoped-thread closure
        # borrows; later errors about their loans are not reported.
        self.thread_refused: set[int] = set()
        # Phase 6.1a fixer (D-410): the loans a scoped thread's closure holds
        # (``collect_thread_loans``); while one is live, its owner may not
        # receive a loan a scoped thread could not hold.
        self.thread_loans: set[int] = set()
        # loan -> (source position, span, block, message, owner) of its first refused inflow
        self.inflow_found: dict[int, tuple[int, Span | None, cir.BasicBlock | None, str, int]] = {}
        self.cur_block: cir.BasicBlock | None = None  # the block of the check pass (D-161)
        self.unrolled_seen: set[tuple] = set()  # errors of unrolled iterations, once each (D-161)
        # parameter local id -> its EXTERNAL pseudo-loan (decisions D-097)
        self.ext_loan: dict[int, int] = {}
        # Loans on this frame's own storage that a `return` value may hold:
        # reported as B004 there, so not again as B003 when the local dies
        # (decisions D-097).
        self.returned_bad: set[int] = set()
        # Loans on a fiber closure's captures already reported as stored
        # outside the fiber (``check_fiber_store``, D-400).
        self.fiber_stored: set[int] = set()
        # The check pass's position, for diagnostics: the loan the current
        # instruction creates (-1: none), the may-hold state and the live
        # locals before it; and the fixpoint results to replay.
        self.cur_loan = -1
        self.cur_h: dict[int, set[int]] = {}
        self.cur_live: set[int] = set()
        self.order: list[cir.BasicBlock] = []
        self.preds: dict[int, list[cir.BasicBlock]] = {}
        self.outs: dict[int, dict[int, set[int]]] = {}
        # The single-parameter rule for returned views, over all `return`s
        # (``collect_returned``, decisions D-099): the block of the `return`
        # where the borrowed parameters first become two or more (-1:
        # none), those parameters, and for each one the span of the first
        # `return` borrowing from it.
        self.view_report_block = -1
        self.view_params: list[int] = []
        self.view_param_at: dict[int, Span | None] = {}
        # Memoized type queries of the result filter (``value_loans``),
        # shared by the functions of the program (``TypeMemos``).
        self.pointee_memo = memos.pointee
        self.owns_memo = memos.owns
        self.raw_memo = memos.raw
        self.open_raw_memo = memos.open_raw
        self.compat_memo = memos.compat
        self.raw_ref_memo = memos.raw_ref

    # -- loans ----------------------------------------------------------------

    def collect_local_refs(self, order: list[cir.BasicBlock]) -> None:
        """Fill ``local_ref``: reference locals (temporaries or user locals,
        not parameters) that always point into this frame (decisions D-093).
        Every definition of such a local is ``&p`` / ``&mut p`` of a place
        not behind a deref (a method or closure receiver borrow of a local,
        an argument ``&mut x``, ``let r = &mut add``), a borrow ``&(*r).f`` /
        ``&mut *r`` through exactly one deref of another such local (the
        D-006 reborrow of ``r``), or a copy / move of one; and the local is
        never mutably borrowed itself (a store through ``&mut r`` could make
        it point anywhere).  It maps to one local it was derived from."""
        deps: dict[int, list[int]] = {}
        bad: set[int] = set()
        for b in order:
            for inst in b.insts:
                if isinstance(inst, cir.Call):
                    if inst.dest is not None and len(inst.dest.proj) == 0:
                        bad.add(inst.dest.local)
                    continue
                if not isinstance(inst, cir.Assign):
                    continue
                v = inst.value
                if isinstance(v, cir.Ref) and v.mut and not v.place.has_deref:
                    bad.add(v.place.local)  # `&mut r`: r may be overwritten through it
                dest = inst.dest
                if len(dest.proj) > 0:
                    if not isinstance(dest.proj[0], cir.ProjDeref):
                        bad.add(dest.local)  # a part of it is assigned: not a plain reference
                    continue  # a store through the reference does not change it
                loc = dest.local
                src = frame_ref_source(v)
                if src == -2:
                    bad.add(loc)
                    continue
                lst = deps.get(loc)
                if lst is None:
                    lst = []
                    deps[loc] = lst
                if src >= 0:
                    lst.append(src)
                elif isinstance(v, cir.Ref):
                    lst.append(-1 - v.place.local)  # points straight into `v.place.local`
        ok: set[int] = set()
        for loc in deps:
            if loc not in bad and self.fn.locals[loc].kind != "param":
                ok.add(loc)
        changed = True
        while changed:
            changed = False
            for loc in sorted(ok):
                for d in deps[loc]:
                    if d >= 0 and d not in ok:
                        ok.discard(loc)
                        changed = True
                        break
        for loc in sorted(ok):
            first = deps[loc][0]
            if first < 0:
                first = -1 - first
            self.local_ref[loc] = first

    def is_ext(self, lid: int) -> bool:
        """True for an EXTERNAL pseudo-loan (its place is SINK: never ask
        for its place's type)."""
        return self.loans[lid].external

    def collect_loans(self, order: list[cir.BasicBlock]) -> None:
        self.collect_local_refs(order)
        for pid in self.fn.params:
            if T.contains_ref(self.fn.locals[pid].ty):
                lid = len(self.loans)
                self.loans.append(Loan(lid, cir.Place(SINK), True, None, param=pid))
                self.ext_loan[pid] = lid
        for b in order:
            i = 0
            for inst in b.insts:
                if isinstance(inst, cir.Assign) and isinstance(inst.value, (cir.Ref, cir.RawAddr)):
                    self.check_packed_ref(inst.value.place, inst.span)  # phase 6a (D-331)
                if isinstance(inst, cir.Assign) and isinstance(inst.value, cir.Ref):
                    two_phase = inst.value.two_phase and inst.value.mut and len(inst.dest.proj) == 0
                    origin = -1
                    if two_phase:
                        origin = inst.dest.local
                    loan = Loan(len(self.loans), inst.value.place, inst.value.mut, inst.span,
                                two_phase, origin)
                    self.loans.append(loan)
                    self.loan_at[(b.id, i)] = loan.id
                    if loan.place.has_deref:
                        lst = self.deref_loans.get(loan.place.local)
                        if lst is None:
                            lst = []
                            self.deref_loans[loan.place.local] = lst
                        lst.append(loan.id)
                i += 1

    # -- may-hold (forward) ---------------------------------------------------

    # The may-hold state is sparse: local id -> the (non-empty) set of loans it
    # may hold; a local that holds no loan has no entry.  Most locals never
    # hold a loan, so the work per block is proportional to the locals that
    # do, not to all locals (keeps large functions linear).  Empty sets are
    # never stored, so two states are equal iff they hold the same loans.

    def empty_holds(self) -> dict[int, set[int]]:
        return {}

    def entry_holds(self) -> dict[int, set[int]]:
        """At function entry every reference-carrying parameter may point
        outside the function (D-047)."""
        h = self.empty_holds()
        for pid in self.fn.params:
            lid = self.ext_loan.get(pid)
            if lid is not None:
                self.add_hold(h, pid, lid)
        return h

    def held(self, h: dict[int, set[int]], local: int) -> set[int]:
        """A copy of the loans ``local`` may hold."""
        s = h.get(local)
        if s is None:
            return set()
        return set(s)

    def add_hold(self, h: dict[int, set[int]], local: int, loan: int) -> None:
        s = h.get(local)
        if s is None:
            s = set()
            h[local] = s
        s.add(loan)

    def set_holds(self, h: dict[int, set[int]], local: int, loans: set[int]) -> None:
        if len(loans) == 0:
            if local in h:
                del h[local]
            return
        h[local] = set(loans)

    def operand_loans(self, h: dict[int, set[int]], op: cir.Operand) -> set[int]:
        """The loans the value of ``op`` may hold: those of its local; for a
        value read from memory behind a reference (``copy (*hr).r``), only
        those the value's type allows it to hold (``value_loans``): it is a
        reference stored in that memory, so it may hold the loans stored
        there, but not the loan on the memory it was read from (decisions
        D-099)."""
        if isinstance(op, cir.Const):
            return set()
        ty = self.fn.place_type(op.place)
        if not self.carries_loans(ty):
            return set()
        held = self.held(h, op.place.local)
        if op.place.has_deref and len(held) > 0 and not self.reaches_raw(ty):
            # (A value reaching a raw pointer may own memory of any type,
            # and with it any loan stored there: it keeps them all.)
            return self.value_loans(h, held, self.pointees(ty))
        return held

    # -- the result filter (decisions D-097, D-099) ---------------------------

    def pointees(self, ty: T.Type) -> list[T.Type]:
        """The distinct pointee types of the references reachable in a
        value of type ``ty`` (``ref_pointees``), memoized.  A sealed view
        (an ``Allocator``'s ``dyn &RawAllocator``) stops at its erased
        pointee: the references inside the allocator object are reached
        through the loans its place holds instead (``value_loans``,
        decisions D-246)."""
        found = self.pointee_memo.get(ty)
        if found is not None:
            return found
        walked: list[T.Type] = []
        ref_pointees(ty, walked, set(), False, True)
        out: list[T.Type] = []
        for pt in walked:
            if pt not in out:
                out.append(pt)
        self.pointee_memo[ty] = out
        return out

    def compatible(self, pointee: T.Type, memory: T.Type) -> bool:
        """True if a reference to ``pointee`` could point into (a part of)
        memory of type ``memory``, or ``pointee`` contains that memory
        (``types_overlap``), memoized."""
        key = (pointee, memory)
        found = self.compat_memo.get(key)
        if found is not None:
            return found
        r = has_component(memory, pointee, set()) or encloses(pointee, memory)
        self.compat_memo[key] = r
        return r

    def reaches_raw(self, ty: T.Type) -> bool:
        """``reaches_raw_ptr``, memoized."""
        found = self.raw_memo.get(ty)
        if found is not None:
            return found
        r = reaches_raw_ptr(ty)
        self.raw_memo[ty] = r
        return r

    def reaches_open(self, ty: T.Type) -> bool:
        """``reaches_open_raw``, memoized."""
        found = self.open_raw_memo.get(ty)
        if found is not None:
            return found
        r = reaches_open_raw(ty)
        self.open_raw_memo[ty] = r
        return r

    def may_own(self, ty: T.Type) -> bool:
        """True if a place of type ``ty`` may own memory that a reference
        derived from it points to without the checker knowing its type: it
        reaches a ``&mut`` (the reference may be a reborrow through it,
        ``&mut *c.t``, which must keep the holder ``c`` frozen) or a raw
        pointer (memory owned through it, such as a heap cell, D-099)."""
        found = self.owns_memo.get(ty)
        if found is not None:
            return found
        r = reaches_mut_ref(ty) or self.reaches_raw(ty)
        self.owns_memo[ty] = r
        return r

    def value_loans(self, h: dict[int, set[int]], loans: set[int], res: list[T.Type],
                    seen: set[int] | None = None) -> set[int]:
        """The loans among ``loans`` a value whose references point to the
        types ``res`` may depend on (decisions D-097, D-099): the EXTERNAL
        ones, those on a place a reference in the value could point into
        (``compatible``), and those on a place that may own what the value
        points to (``may_own``).

        A sealed view in the value points to an allocator object; the
        references inside that object are not in ``res`` (``pointees``).
        They point only into memory the object borrowed when it was built,
        so a kept loan on a place that may hold such an object (its type
        has the view's erased pointee as a part) also keeps the loans that
        place's local holds which a value of the place's type may depend on,
        transitively (``seen``: loans already expanded; decisions D-246): a list built
        with `fb.allocator()` keeps `fb`'s buffer borrowed, but a `List(u8)`
        popped from a `List(List(u8))` does not borrow the outer list."""
        out: set[int] = set()
        for lid in sorted(loans):
            if self.is_ext(lid):
                out.add(lid)
                continue
            pty = self.fn.place_type(self.loans[lid].place)
            if self.may_own(pty):
                out.add(lid)
                continue
            for pt in res:
                if self.compatible(pt, pty):
                    out.add(lid)
                    break
        if seen is None:
            seen = set()
        for lid in sorted(out):
            if self.is_ext(lid) or lid in seen:
                continue
            place = self.loans[lid].place
            pty = self.fn.place_type(place)
            if not self.holds_allocator_object(res, pty):
                continue
            seen.add(lid)
            # The object's own references: the loans its local holds that
            # a value of the loaned place's type may depend on.
            for inner in self.value_loans(h, self.held(h, place.local), self.pointees(pty), seen):
                out.add(inner)
        return out

    def holds_allocator_object(self, res: list[T.Type], pty: T.Type) -> bool:
        """True if one of ``res`` is the erased pointee of a sealed view
        and memory of type ``pty`` may hold such a pointee (D-246)."""
        for pt in res:
            if isinstance(pt, T.ErasedType) and sealed_iface(pt.iface) and self.compatible(pt, pty):
                return True
        return False

    def rvalue_loans(self, h: dict[int, set[int]], rv: cir.Rvalue, new_loan: int) -> set[int]:
        if isinstance(rv, cir.Use):
            return self.operand_loans(h, rv.operand)
        if isinstance(rv, cir.Ref):
            out = self.held(h, rv.place.local)
            if new_loan >= 0:
                out.add(new_loan)
            return out
        if isinstance(rv, cir.Cast):
            if T.contains_ref(rv.to_ty):
                return self.operand_loans(h, rv.operand)
            return set()
        if isinstance(rv, cir.MakeStruct) or isinstance(rv, cir.MakeAggregate):
            out = set()
            for f in rv.fields:
                for l in self.operand_loans(h, f):
                    out.add(l)
            return out
        if isinstance(rv, cir.RepeatArray):
            return self.operand_loans(h, rv.operand)
        if isinstance(rv, cir.MakeSlice):
            # The slice points where `ptr` points (decisions D-058).
            return self.ptr_loans(h, rv.ptr)
        if isinstance(rv, cir.MakeEnum):
            if rv.payload is None:
                return set()
            return self.operand_loans(h, rv.payload)
        if isinstance(rv, cir.IndexRef):
            # `&xs[i]` points into what `ptr` points to (decisions D-072).
            return self.ptr_loans(h, rv.ptr)
        if isinstance(rv, cir.TakeElem):
            # An element of the holder holds what the holder holds (D-080).
            ety = self.fn.place_type(rv.place)
            if isinstance(ety, T.ArrayType) and T.contains_ref(ety.elem):
                return self.held(h, rv.place.local)
            return set()
        if isinstance(rv, cir.MakeView):
            # A view holds what its reference holds (phase 4h, D-203).
            return self.ptr_loans(h, rv.ref)
        if isinstance(rv, cir.Upcast):
            return self.ptr_loans(h, rv.operand)
        if isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
            return set()  # a raw pointer, `void` or an `unsafe` undefined value (phase 5b)
        if isinstance(rv, (cir.BinOp, cir.UnOp, cir.RawAddr, cir.BitCast, cir.Discriminant, cir.OverflowOp,
                           cir.EnterRecursion, cir.ViewConst)):
            return set()
        raise TypeError(f"unknown rvalue {rv!r}")

    def ptr_loans(self, h: dict[int, set[int]], op: cir.Operand) -> set[int]:
        """Loans of the pointer operand of a ``MakeSlice`` (any reference or
        slice; a raw pointer or a constant string holds none)."""
        if isinstance(op, cir.Const):
            return set()
        return self.held(h, op.place.local)

    def write_holds(self, h: dict[int, set[int]], dest: cir.Place, new: set[int]) -> None:
        if dest.has_deref:
            if len(new) == 0:
                return
            # The memory written is the place of one of the loans the base
            # reference holds -- one whose type can contain the stored value
            # (`*pp = &a` with `pp = &mut p` writes `p`, not what `p` points
            # to), or memory outside the function (EXTERNAL: SINK, D-047).
            written = self.fn.place_type(dest)
            targets: list[int] = []
            for lid in sorted(self.held(h, dest.local)):
                loan = self.loans[lid]
                if self.is_ext(lid) or self.has_part(self.fn.place_type(loan.place), written):
                    targets.append(loan.place.local)
            for t in targets:
                for l in new:
                    self.add_hold(h, t, l)
            for l in new:
                self.add_hold(h, dest.local, l)
            return
        if len(dest.proj) == 0:
            self.set_holds(h, dest.local, new)
            return
        for l in new:
            self.add_hold(h, dest.local, l)

    def kill_deref_loans(self, h: dict[int, set[int]], local: int) -> None:
        """``local`` was overwritten as a whole (or its storage ended): loans
        on places through its old value (``&mut *local``) no longer conflict
        with accesses through the new value.  The loans those reborrows
        inherited (on the original referent) stay held."""
        lst = self.deref_loans.get(local)
        if lst is None:
            return
        emptied: list[int] = []
        for holder in h:
            s = h[holder]
            for lid in lst:
                s.discard(lid)
            if len(s) == 0:
                emptied.append(holder)
        for holder in emptied:
            del h[holder]

    def transfer_holds(self, h: dict[int, set[int]], block_id: int, idx: int, inst: cir.Inst) -> None:
        if isinstance(inst, cir.Assign):
            new_loan = self.loan_at.get((block_id, idx), -1)
            new = self.rvalue_loans(h, inst.value, new_loan)
            self.write_holds(h, inst.dest, new)
            if len(inst.dest.proj) == 0:
                self.kill_deref_loans(h, inst.dest.local)
        elif isinstance(inst, cir.Call):
            arg_loans: set[int] = set()
            for a in inst.args:
                for l in self.operand_loans(h, a):
                    arg_loans.add(l)
            new: set[int] = set()
            if inst.dest is not None:
                rty = self.fn.place_type(inst.dest)
                if self.carries_loans(rty):
                    new = self.call_result_loans(h, inst, rty)
            self.call_stores(h, inst, arg_loans)
            if inst.dest is not None:
                self.write_holds(h, inst.dest, new)
                if len(inst.dest.proj) == 0:
                    self.kill_deref_loans(h, inst.dest.local)
        elif isinstance(inst, (cir.StorageLive, cir.StorageDead)):
            self.set_holds(h, inst.local, set())
            self.kill_deref_loans(h, inst.local)
        elif isinstance(inst, (cir.Discard, cir.Destructure, cir.IterEnd, cir.Forget, cir.ErrDeferBegin,
                               cir.ErrDeferEnd)):
            pass
        else:
            raise TypeError(f"unknown instruction {inst!r}")

    def call_result_loans(self, h: dict[int, set[int]], inst: cir.Call, rty: T.Type) -> set[int]:
        """The loans a call's result of type ``rty`` (which holds references)
        may hold (decisions D-097).  A callee can only return references
        derived from its arguments (B004 rejects any other), so the result
        may point into memory an argument reaches -- but only where the
        types allow it: an argument contributes only if a reference in the
        result could point into memory of a pointee type reachable from it
        (``&u32`` cannot yield a ``&V``) or it reaches a raw pointer (it may
        own memory of any type through it, decisions D-099), and of its
        loans only those ``value_loans`` keeps: the EXTERNAL ones, those on
        a place a reference in the result could point into, and those on a
        place that reaches a ``&mut`` (the result may be a reborrow through
        it, ``&mut *c.t``, which must keep the holder ``c`` frozen) or a raw
        pointer (``cell.get()`` for ``Cell { p: *mut i32 }`` points into
        the cell's heap memory, so ``cell`` stays borrowed).  So
        ``it.next()`` returning ``?&i32`` for ``it: Iter { s: []i32, i:
        usize }`` borrows what ``it.s`` views, not ``it``."""
        res = self.pointees(rty)
        # A result reaching a raw pointer may own memory of any type, and
        # with it any argument loan: no filter (D-099).
        unfiltered = self.reaches_raw(rty)
        out: set[int] = set()
        for a in inst.args:
            if isinstance(a, cir.Const):
                continue
            aty = self.fn.operand_type(a)
            if not self.carries_loans(aty):
                continue
            if unfiltered or (inst.slot is not None and a is inst.args[0]):
                # Through a view the callee is not known: its result may
                # hold every loan of the view, conservatively (D-203).
                for lid in self.operand_loans(h, a):
                    out.add(lid)
                continue
            if not self.reaches_raw(aty):
                reach = self.pointees(aty)
                related = False
                for pt in res:
                    for mt in reach:
                        if self.compatible(pt, mt):
                            related = True
                            break
                    if related:
                        break
                if not related:
                    continue
            for lid in self.value_loans(h, self.operand_loans(h, a), res):
                out.add(lid)
        return out

    def call_stores(self, h: dict[int, set[int]], inst: cir.Call, arg_loans: set[int]) -> None:
        """The callee may store references derived from its arguments into
        any memory it can write through a ``&mut`` reachable from an
        argument, at any depth: ``*out`` for ``out: &mut &T``, but also
        ``**out`` for ``out: &mut &mut &T``, ``*t.0`` for ``t: &mut (&mut &T,
        u8)``, a closure's ``&mut p`` capture (``fn |&mut p| (v: &T) void { p
        = v }``) and a `&mut` inside a by-value argument (decisions D-047,
        refined by D-093).

        For each such argument: every argument loan a reference reachable in
        it could depend on is *stored*; each loan the argument holds (the
        memory it reaches: its referent and, inherited, whatever references
        inside reach) whose place could hold a reference to a stored loan's
        place receives it, and outside memory (EXTERNAL) receives it if a
        pointee type reachable in the argument could hold such a reference.
        An argument that always points into this frame (``local_ref``: one
        ``&mut x`` of a local, a reborrow ``&mut *r`` or a copy of such a
        reference) does not count its own pointee type for outside memory --
        only the pointees reachable through ``x``'s references do.

        Raw pointers count like ``&mut`` references to memory of their
        pointee type, even behind a shared reference (unsafe code may write
        through them): ``slot.put(&x)`` for ``Slot { p: *mut &i32 }`` may
        store ``&x`` into the slot's memory, so ``slot`` -- the owner of
        that memory -- then holds the loan on ``x`` (decisions D-099).  A
        byte buffer ``*mut u8`` cannot hold a reference.

        A value whose loans its types cannot place -- one reaching a raw
        pointer, which carries every loan of the call that made it (a fiber
        or scoped-thread handle, D-099, D-394) -- may be stored whole: where
        memory of a holder type can contain a value of its type (``List(
        JoinHandle(R))``'s elements), every loan it holds is stored there,
        whatever the loaned places' types (phase 6i review #1, D-400)."""
        opaque = self.opaque_args(h, inst)
        for a in inst.args:
            if isinstance(a, cir.Const):
                continue
            aty = self.fn.operand_type(a)
            if not T.contains_mut_ref(aty) and not self.reaches_raw(aty) and len(self.writable_of(aty, False)) == 0:
                continue  # (a `&` of an `INTERIOR_MUT` struct is writable, D-400)
            # Only memory reached through a `&mut`, a `[]mut`, a mutable
            # view or a raw pointer can be written (phase 5b): memory behind
            # a shared reference alone cannot (no interior mutability), so
            # an `Allocator` view argument does not make its allocator's
            # inline fields a store target.
            reachable = self.writable_of(aty, False)
            writable = False
            for ht in reachable:
                if T.contains_ref(ht):
                    writable = True
            if not writable:
                continue  # no reachable memory can hold a reference
            # The types of memory outside the function the argument may reach.
            holders: list[T.Type] = reachable
            if isinstance(aty, T.RefType) and len(a.place.proj) == 0 and a.place.local in self.local_ref:
                holders = self.writable_of(aty.pointee, aty.mut)
            stored: list[int] = []
            for lid in sorted(arg_loans):
                lty = self.fn.place_type(self.loans[lid].place)
                # A place that owns memory through a raw pointer (a Box, a
                # `linear dyn`) may be pointed into by a reference of any
                # type (D-099, D-240).
                if self.is_ext(lid) or self.point_into(aty, lty, True, False) or self.reaches_raw(lty):
                    stored.append(lid)
                elif self.opaque_fits(opaque, lid, reachable):
                    stored.append(lid)
            if len(stored) == 0:
                continue
            own_path = self.held(h, a.place.local)
            others: set[int] = set()
            for b2 in inst.args:
                if b2 is a or isinstance(b2, cir.Const):
                    continue
                for l2 in self.operand_loans(h, b2):
                    others.add(l2)
            if isinstance(aty, T.DynType):
                # Behind a `dyn I` view only I's methods reach the erased
                # memory, so only a holder type that can keep a reference
                # passed to one of them can receive a store -- for outside
                # memory too (phase 5f fixer, D-266): a `&mut File` beside
                # a `dyn io.Writer` cannot land in a `Wrap { f: &mut File }`
                # behind it, since Writer's methods take only `[]u8`.
                kept: list[T.Type] = []
                for ht in holders:
                    if self.view_stores(aty, ht):
                        kept.append(ht)
                holders = kept
                # ...and only a loan on memory that a reference passed to
                # one of them can point into is stored: a `[]u8` cannot
                # point into a `u32` (memory owned through a raw pointer
                # may hold anything, D-240).
                passed: list[int] = []
                for sl in stored:
                    if self.is_ext(sl):
                        passed.append(sl)
                        continue
                    lty = self.fn.place_type(self.loans[sl].place)
                    if self.reaches_raw(lty) or self.view_receives(aty, lty):
                        passed.append(sl)
                own = self.held(h, a.place.local)
                for sl in stored:
                    if sl in own and sl not in passed:
                        passed.append(sl)  # the view's own referent
                stored = passed
            for tl in sorted(self.held(h, a.place.local)):
                if self.is_ext(tl):
                    for sl in stored:
                        if self.is_ext(sl):
                            if isinstance(aty, T.DynType) and len(holders) == 0:
                                continue
                            self.add_hold(h, SINK, sl)
                        elif self.any_can_point(holders, self.loans[sl].place):
                            self.add_hold(h, SINK, sl)
                        elif self.opaque_fits(opaque, sl, holders) and self.opaque_fits_ext(opaque, sl, tl):
                            self.add_hold(h, SINK, sl)
                    continue
                target = self.loans[tl].place
                tty = self.fn.place_type(target)
                if isinstance(aty, T.DynType) and not self.view_stores(aty, tty):
                    # Behind a `dyn I` view the callee reaches the memory
                    # only through I's methods, and none of them takes a
                    # reference this memory could hold (D-265).
                    continue
                # A place borrowed only shared cannot be written itself (no
                # interior mutability): only memory it owns through a raw
                # pointer or reaches through a `&mut` can receive a store
                # (phase 5b; e.g. the Gpa an Arena's `Allocator` views).
                # A shared loan of an `INTERIOR_MUT` struct is written as a
                # `&mut` one, when the argument reaches that struct through
                # a `&` of it (a sender's channel; D-400), or reaches memory
                # inside it (a `Mutex`'s value through its guard's `get_mut`,
                # D-410).
                shared_only = not self.loans[tl].mut and not (interior_mut(tty) and self.reaches_inside(tty, reachable))
                # Written through a shared loan, an `INTERIOR_MUT` struct
                # receives what the other arguments bring, not the loans of
                # the path this argument took to it (`&mut g` of a guard,
                # `&tx` of a sender): std's methods on it store only `T`
                # values passed in, and no `T` can hold a reference to its
                # own guard or sender (D-410).
                via_part = not self.loans[tl].mut and not shared_only
                inner: list[T.Type] = []
                if shared_only:
                    inner = self.writable_of(tty, False)
                for sl in stored:
                    if sl == tl:
                        continue
                    if via_part and sl in own_path and sl not in others:
                        continue
                    if self.is_ext(sl):
                        if shared_only:
                            if self.any_contains_ref(inner) and self.ext_reachable(inner, sl):
                                self.add_hold(h, target.local, sl)
                        elif (T.contains_ref(tty) or self.holds_raw_ref_memory(tty)) and self.ext_reachable([tty], sl):
                            self.add_hold(h, target.local, sl)
                    elif shared_only:
                        if self.any_can_point(inner, self.loans[sl].place):
                            self.add_hold(h, target.local, sl)
                        elif self.opaque_fits(opaque, sl, inner):
                            self.add_hold(h, target.local, sl)
                    elif self.opaque_fits(opaque, sl, [tty]):
                        # The whole carrier may be stored in the target's
                        # memory (a handle pushed into a local list, D-400).
                        self.add_hold(h, target.local, sl)
                    elif self.any_can_point([tty], self.loans[sl].place):
                        # As for a shared target: a pointer reaches a place
                        # inside a local only if its pointee type is part
                        # of the local's type (D-245, D-265) -- a
                        # `Stdout`'s `&StdioToken` cannot point into an
                        # `i32` local.
                        self.add_hold(h, target.local, sl)
                    elif (T.contains_ref(tty) and self.reaches_open(self.fn.place_type(self.loans[sl].place))
                          and self.carriers_may_point(h, inst, sl, tty)):
                        # A reference of any type may point into memory the
                        # loaned place owns through a raw pointer (D-240) --
                        # unless every argument carrying the loan reaches
                        # only memory of types `tty` cannot point to (a
                        # `[]u8` borrowed from a `linear dyn` cannot become
                        # a `Stdout`'s `&StdioToken`; D-264).
                        self.add_hold(h, target.local, sl)
            for sl in stored:
                self.add_hold(h, a.place.local, sl)

    def opaque_args(self, h: dict[int, set[int]], inst: cir.Call) -> list[tuple[T.Type, set[int]]]:
        """The arguments of ``inst`` whose loans their types cannot place:
        values reaching a raw pointer to memory that can hold a reference
        (``carries_loans`` through it, D-099), with the loans each holds."""
        out: list[tuple[T.Type, set[int]]] = []
        for b in inst.args:
            if isinstance(b, cir.Const):
                continue
            bty = self.fn.operand_type(b)
            if isinstance(bty, (T.RefType, T.SliceType, T.DynType)):
                continue  # a reference is stored as a reference: typed
            if not self.reaches_raw(bty) or not self.holds_raw_ref_memory(bty):
                continue
            bl = self.operand_loans(h, b)
            if len(bl) > 0:
                out.append((bty, bl))
        return out

    def opaque_fits(self, opaque: list[tuple[T.Type, set[int]]], lid: int, holders: list[T.Type]) -> bool:
        """True if loan ``lid`` is held by one of the ``opaque`` arguments
        whose type memory of one of ``holders`` can contain (D-400)."""
        for entry in opaque:
            if lid not in entry[1]:
                continue
            for ht in holders:
                if self.has_part(ht, entry[0]):
                    return True
        return False

    def opaque_fits_ext(self, opaque: list[tuple[T.Type, set[int]]], lid: int, ext: int) -> bool:
        """True if loan ``lid`` is held by one of the ``opaque`` arguments
        whose type the outside memory of the EXTERNAL loan ``ext`` can
        contain (a part of a type its parameter points to, D-400): a handle
        cannot land in the `Env` a scheduler borrows."""
        pid = self.loans[ext].param
        if pid < 0:
            return True
        mem_tys = self.raw_pointees_of(self.fn.locals[pid].ty, False)
        for entry in opaque:
            if lid not in entry[1]:
                continue
            for m in mem_tys:
                if self.has_part(m, entry[0]):
                    return True
        return False

    def carriers_may_point(self, h: dict[int, set[int]], inst: cir.Call, sl: int, tty: T.Type) -> bool:
        """True if a reference derived from an argument of ``inst`` that
        carries loan ``sl`` could be stored into memory of type ``tty``
        (phase 5f, D-264): some carrier reaches raw-owned memory (any type
        may live there), or ``tty`` can point into a type reachable through
        a carrier (as ``can_point_into``)."""
        for a in inst.args:
            if isinstance(a, cir.Const):
                continue
            if sl not in self.operand_loans(h, a):
                continue
            aty = self.fn.operand_type(a)
            if self.reaches_open(aty):
                return True
            for pt in self.raw_pointees_of(aty, False):
                if self.point_into(tty, pt, True, True):
                    return True
        return False

    def ext_reachable(self, holders: list[T.Type], sl: int) -> bool:
        """True if memory of one of the ``holders`` types could hold a
        reference into the outside memory of the EXTERNAL loan ``sl``
        (phase 5d, decisions D-245): a pointee type reachable in a holder
        (as a store target: a sealed view stops at its erased pointee) must
        be, or be part of, a type of that memory -- the pointees of the
        loan's parameter type.  Memory owned through a raw pointer (a Box,
        a `linear dyn`) may be pointed into by any reference (D-240)."""
        pid = self.loans[sl].param
        if pid < 0:
            return True
        mem_tys = self.raw_pointees_of(self.fn.locals[pid].ty, False)
        for m in mem_tys:
            if self.reaches_raw(m) or isinstance(m, T.ErasedType):
                return True
        for ht in holders:
            for pt in self.raw_pointees_of(ht, True):
                for m in mem_tys:
                    if self.has_part(m, pt):
                        return True
        return False

    def reaches_inside(self, holder: T.Type, reachable: list[T.Type]) -> bool:
        """True if a writable memory type an argument reaches is ``holder``
        or a part of it (D-400, D-410)."""
        for rt in reachable:
            if rt == holder or self.has_part(holder, rt):
                return True
        return False

    def has_part(self, container: T.Type, ty: T.Type) -> bool:
        """``has_component(container, ty, set())``, memoized (``compat``
        holds both directions; this is one)."""
        key = (container, ty)
        found = self.memos.part.get(key)
        if found is not None:
            return found
        r = has_component(container, ty, set())
        self.memos.part[key] = r
        return r

    def any_contains_ref(self, tys: list[T.Type]) -> bool:
        """True if memory of one of ``tys`` can hold a reference."""
        for t in tys:
            if T.contains_ref(t):
                return True
        return False

    def holds_raw_ref_memory(self, ty: T.Type) -> bool:
        """True if a place of type ``ty`` owns, through a raw pointer,
        memory whose type can hold a reference (``Slot { p: *mut &i32 }``),
        memoized."""
        found = self.raw_ref_memo.get(ty)
        if found is not None:
            return found
        r = False
        if self.reaches_raw(ty):
            for pt in self.raw_pointees_of(ty, False):
                if T.contains_ref(pt):
                    r = True
                    break
        self.raw_ref_memo[ty] = r
        return r

    def writable_of(self, ty: T.Type, writable: bool) -> list[T.Type]:
        """``writable_pointees(ty, out, set(), writable)``, memoized (the list
        is shared: callers only read it)."""
        key = (ty, writable)
        found = self.memos.writable.get(key)
        if found is not None:
            return found
        out: list[T.Type] = []
        writable_pointees(ty, out, set(), writable)
        self.memos.writable[key] = out
        return out

    def raw_pointees_of(self, ty: T.Type, store: bool) -> list[T.Type]:
        """``ref_pointees(ty, out, set(), True, store)``, memoized (read only)."""
        key = (ty, store)
        found = self.memos.raw_pointees.get(key)
        if found is not None:
            return found
        out: list[T.Type] = []
        ref_pointees(ty, out, set(), True, store)
        self.memos.raw_pointees[key] = out
        return out

    def point_into(self, holder: T.Type, place_ty: T.Type, raw: bool, store: bool) -> bool:
        """``can_point_into``, memoized."""
        key = (holder, place_ty, raw, store)
        found = self.memos.point_into.get(key)
        if found is not None:
            return found
        r = can_point_into(holder, place_ty, raw, store)
        self.memos.point_into[key] = r
        return r

    def view_stores(self, ty: T.DynType, holder: T.Type) -> bool:
        """``view_may_store``, memoized."""
        key = (ty, holder)
        found = self.memos.view_store.get(key)
        if found is not None:
            return found
        r = view_may_store(ty, holder)
        self.memos.view_store[key] = r
        return r

    def view_receives(self, ty: T.DynType, place_ty: T.Type) -> bool:
        """``view_may_receive``, memoized."""
        key = (ty, place_ty)
        found = self.memos.view_receive.get(key)
        if found is not None:
            return found
        r = view_may_receive(ty, place_ty)
        self.memos.view_receive[key] = r
        return r

    def carries_loans(self, ty: T.Type) -> bool:
        """True if a value of type ``ty`` may hold loans: it holds a
        reference, or owns memory through a raw pointer where a call may
        have stored one (``holds_raw_ref_memory``, decisions D-099).  Making
        a raw pointer (``&x as *T``) still creates no loan (D-060)."""
        return T.contains_ref(ty) or self.holds_raw_ref_memory(ty)

    def any_can_point(self, holders: list[T.Type], place: cir.Place) -> bool:
        """True if memory of one of the ``holders`` types could contain a
        reference to (a part of) ``place`` (through raw pointers too)."""
        pty = self.fn.place_type(place)
        if not place.has_deref and place.local >= 0:
            # A place inside a local (phase 5d, decisions D-245): a pointer
            # reaches it only if the pointee type is part of the local's
            # type -- a `&PageAllocator` cannot point into a `u8` local.
            root = self.fn.locals[place.local].ty
            for ht in holders:
                for pt in self.raw_pointees_of(ht, True):
                    if self.has_part(root, pt):
                        if self.point_into(ht, pty, True, True):
                            return True
            return False
        for ht in holders:
            if self.point_into(ht, pty, True, True):
                return True
        return False

    # -- liveness (backward) --------------------------------------------------

    def operand_use(self, op: cir.Operand, uses: list[int]) -> None:
        if isinstance(op, (cir.Copy, cir.Move)):
            uses.append(op.place.local)

    def rvalue_uses(self, rv: cir.Rvalue, uses: list[int]) -> None:
        if isinstance(rv, cir.Use):
            self.operand_use(rv.operand, uses)
        elif isinstance(rv, cir.Ref):
            uses.append(rv.place.local)
        elif isinstance(rv, cir.BinOp):
            self.operand_use(rv.lhs, uses)
            self.operand_use(rv.rhs, uses)
        elif isinstance(rv, cir.UnOp):
            self.operand_use(rv.operand, uses)
        elif isinstance(rv, cir.Cast):
            self.operand_use(rv.operand, uses)
        elif isinstance(rv, cir.MakeStruct) or isinstance(rv, cir.MakeAggregate):
            for f in rv.fields:
                self.operand_use(f, uses)
        elif isinstance(rv, cir.RepeatArray):
            self.operand_use(rv.operand, uses)
        elif isinstance(rv, cir.MakeSlice):
            self.operand_use(rv.ptr, uses)
            self.operand_use(rv.start, uses)
            self.operand_use(rv.len, uses)
            if rv.end is not None:
                self.operand_use(rv.end, uses)
        elif isinstance(rv, cir.RawAddr):
            uses.append(rv.place.local)
        elif isinstance(rv, cir.BitCast):
            self.operand_use(rv.operand, uses)
        elif isinstance(rv, cir.MakeEnum):
            if rv.payload is not None:
                self.operand_use(rv.payload, uses)
        elif isinstance(rv, cir.Discriminant):
            uses.append(rv.place.local)
        elif isinstance(rv, cir.IndexRef):
            self.operand_use(rv.ptr, uses)
            self.operand_use(rv.index, uses)
        elif isinstance(rv, cir.OverflowOp):
            self.operand_use(rv.lhs, uses)
            self.operand_use(rv.rhs, uses)
        elif isinstance(rv, cir.TakeElem):
            uses.append(rv.place.local)
            self.operand_use(rv.index, uses)
        elif isinstance(rv, cir.EnterRecursion):
            pass  # reads no place (D-129)
        elif isinstance(rv, cir.MakeView):
            self.operand_use(rv.ref, uses)
        elif isinstance(rv, cir.ViewConst):
            uses.append(rv.place.local)
        elif isinstance(rv, cir.Upcast):
            self.operand_use(rv.operand, uses)
        elif isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
            for a in rv.args:
                self.operand_use(a, uses)
        else:
            raise TypeError(f"unknown rvalue {rv!r}")

    def dest_uses_defs(self, dest: cir.Place, uses: list[int], defs: list[int]) -> None:
        if dest.has_deref:
            uses.append(dest.local)  # storing through the reference reads it
        elif len(dest.proj) == 0:
            defs.append(dest.local)
        # A field store is neither a use nor a kill (conservative).

    def inst_uses_defs(self, inst: cir.Inst) -> tuple[list[int], list[int]]:
        uses: list[int] = []
        defs: list[int] = []
        if isinstance(inst, cir.Assign):
            self.rvalue_uses(inst.value, uses)
            self.dest_uses_defs(inst.dest, uses, defs)
        elif isinstance(inst, cir.Call):
            for a in inst.args:
                self.operand_use(a, uses)
            if inst.callee is not None:
                self.operand_use(inst.callee, uses)  # a `fn` value (D-090)
            if inst.dest is not None:
                self.dest_uses_defs(inst.dest, uses, defs)
        elif isinstance(inst, (cir.StorageLive, cir.StorageDead)):
            defs.append(inst.local)
        elif isinstance(inst, cir.Discard):
            self.operand_use(inst.operand, uses)
        elif isinstance(inst, cir.Destructure):
            uses.append(inst.place.local)
        elif (isinstance(inst, cir.IterEnd) or isinstance(inst, cir.Forget) or isinstance(inst, cir.ErrDeferBegin)
              or isinstance(inst, cir.ErrDeferEnd)):
            pass  # no access: the elements were all taken (D-080); a pre-check's forget (D-148)
        else:
            raise TypeError(f"unknown instruction {inst!r}")
        return uses, defs

    def term_uses(self, t: cir.Terminator) -> list[int]:
        uses: list[int] = []
        if isinstance(t, cir.Branch):
            self.operand_use(t.cond, uses)
        elif isinstance(t, cir.Return):
            if t.value is not None:
                self.operand_use(t.value, uses)
        return uses

    def step_back(self, live: set[int], uses: list[int], defs: list[int]) -> set[int]:
        out = set(live)
        for d in defs:
            out.discard(d)
        out.update(uses)
        return out

    def block_ud(self, b: cir.BasicBlock) -> list[tuple[list[int], list[int]]]:
        """``inst_uses_defs`` of each instruction of ``b``, memoized (phase
        5i): the liveness fixpoint and the check pass both need them."""
        found = self.ud_memo.get(b.id)
        if found is not None:
            return found
        out: list[tuple[list[int], list[int]]] = []
        for inst in b.insts:
            out.append(self.inst_uses_defs(inst))
        self.ud_memo[b.id] = out
        return out

    def block_gen_kill(self, b: cir.BasicBlock) -> tuple[set[int], set[int]]:
        """The block's liveness transfer as one step ``(live - kill) | gen``
        (phase 5i): the instructions' steps, from the terminator back to the
        first instruction, composed -- ``kill`` grows by each one's defs,
        ``gen`` loses them and gains its uses -- memoized."""
        found = self.gk_memo.get(b.id)
        if found is not None:
            return found
        gen: set[int] = set()
        for u in self.term_uses(b.term):
            gen.add(u)
        kill: set[int] = set()
        ud = self.block_ud(b)
        i = len(ud) - 1
        while i >= 0:
            uses, defs = ud[i]
            for d in defs:
                kill.add(d)
                gen.discard(d)
            for u in uses:
                gen.add(u)
            i -= 1
        self.gk_memo[b.id] = (gen, kill)
        return (gen, kill)

    def block_live_in(self, b: cir.BasicBlock, live_out: set[int]) -> set[int]:
        gen, kill = self.block_gen_kill(b)
        live = live_out - kill
        live |= gen
        return live

    def inst_liveness(self, b: cir.BasicBlock, live_out: set[int]) -> tuple[list[set[int]], list[set[int]], set[int]]:
        """Per instruction: (live before, live after); plus live before the terminator."""
        n = len(b.insts)
        before: list[set[int]] = []
        after: list[set[int]] = []
        i = 0
        while i < n:
            before.append(set())
            after.append(set())
            i += 1
        term_before = self.step_back(live_out, self.term_uses(b.term), [])
        live = term_before
        ud = self.block_ud(b)
        i = n - 1
        while i >= 0:
            after[i] = live
            uses, defs = ud[i]
            live = self.step_back(live, uses, defs)
            before[i] = live
            i -= 1
        return before, after, term_before

    # -- reporting ----------------------------------------------------------------

    def check_packed_ref(self, place: cir.Place, span: Span | None) -> None:
        """T051 (phase 6a, decisions D-331): no reference or raw address of
        a field of a ``@repr(c, packed)`` struct whose type needs an
        alignment above 1 -- it may sit at any address, and every `&T`
        (and `*T`) is aligned.  Taking the address happens for `&`, `&mut`,
        `as *T`, a method's auto-borrowed receiver, a run-time index and a
        subslice of an array field; copying the field out is fine."""
        hit = packed_field_on(self.fn, place)
        if hit is None:
            return
        st, k = hit
        if span is None:
            span = fallback_span(self.fn, None)
        key = ("T051", place.local, span)
        if key in self.reported:
            return
        self.reported.add(key)
        f = st.fields[k]
        self.diags.error("T051", f"the field `{f.name}` of the packed struct `{st}` may be misaligned, so it "
                         "cannot be borrowed", span, label="borrows a packed field",
                         help=f"copy it out first (`let v = s.{f.name}`) and borrow the copy, then write it back; "
                              f"`@repr(c, packed)` places `{f.ty}` at any address (decisions D-331)")

    def check_thread_loans(self, h: dict[int, set[int]], inst: cir.Call, span: Span | None) -> None:
        """A scoped thread's closure (``Scope.spawn``, phase 6d, decisions
        D-353) may hold loans only of owners other threads may use too: a
        shared loan needs a `Sync` owner, a mutable one a `Send` owner
        (spec 7.4).  The loans are what the closure value may hold, so a
        borrow of a container also brings the loans the container holds (an
        `Arena`'s allocator).  Memory reached through a parameter (an
        EXTERNAL loan) is checked by the parameter's type with the std
        overrides of view types not trusted, since its own loans are not
        visible here.  C011 at the call, once."""
        for a in inst.args:
            if isinstance(a, cir.Const):
                continue
            aty = self.fn.operand_type(a)
            if T.closure_info(aty) is None:
                continue
            for lid in sorted(self.operand_loans(h, a)):
                loan = self.loans[lid]
                why = ""
                what = ""
                if loan.external:
                    if loan.param < 0:
                        continue
                    ploc = self.fn.locals[loan.param]
                    pty = ploc.ty
                    why = T.send_sync_problem(pty, "send", None, True)
                    pname = ploc.name if ploc.name is not None else "a parameter"
                    what = f"the parameter `{pname}`"
                else:
                    pty = self.fn.place_type(loan.place)
                    query = "sync"
                    if loan.mut:
                        query = "send"
                    why = T.send_sync_problem(pty, query)
                    what = "`" + place_name(self.fn, loan.place) + "`"
                if why == "":
                    continue
                kind = "a mutable borrow" if loan.mut else "a borrow"
                if loan.external:
                    kind = "a loan of memory reached through"
                    what = what[len("the "):]
                for lid2 in self.operand_loans(h, a):
                    other = self.loans[lid2]
                    if not other.external:
                        self.thread_refused.add(other.place.local)
                sep = " " if loan.external else " of "
                self.error("C011", -3, span, f"a scoped thread cannot hold {kind}{sep}{what}: it holds {why}",
                           "the thread's closure borrows it", loan, "borrowed here", notes=[],
                           help="a scoped thread may share `Sync` data (`&x`) and take `Send` data (`&mut x`); "
                                "an allocator view borrows its owner, so a closure using an `Arena` or a `Gpa` "
                                "of this thread is refused -- allocate in the thread from `heap.page()` or an "
                                "`env.allocator()` (spec 7.4, decisions D-353)")
                return

    def collect_thread_loans(self, order: list[cir.BasicBlock], preds: dict[int, list[cir.BasicBlock]],
                             outs: dict[int, dict[int, set[int]]]) -> None:
        """The loans on this frame's places that a scoped thread's closure
        holds at its ``Scope.spawn`` (phase 6.1a fixer, D-410): a replay of
        the may-hold states, only in a function that starts scoped threads."""
        spawns = False
        for b in order:
            for inst in b.insts:
                if (isinstance(inst, cir.Call) and isinstance(inst.func, cir.Function)
                        and inst.func.thread_spawn == "scoped"):
                    spawns = True
        if not spawns:
            return
        for b in order:
            h = self.holds_in(b, preds, outs)
            for i, inst in enumerate(b.insts):
                if (isinstance(inst, cir.Call) and isinstance(inst.func, cir.Function)
                        and inst.func.thread_spawn == "scoped"):
                    for a in inst.args:
                        if isinstance(a, cir.Const):
                            continue
                        if T.closure_info(self.fn.operand_type(a)) is None:
                            continue
                        for lid in self.operand_loans(h, a):
                            if not self.loans[lid].external:
                                self.thread_loans.add(lid)
                self.transfer_holds(h, b.id, i, inst)

    def thread_shared(self, h: dict[int, set[int]], live: set[int]) -> list[int]:
        """The locals a running scoped thread borrows before a call: a live
        value -- its handle -- holds the closure's loan of them (D-410)."""
        out: list[int] = []
        for lid in sorted(self.loans_of(h, live, -1)):
            if lid not in self.thread_loans:
                continue
            owner = self.loans[lid].place.local
            if owner not in out:
                out.append(owner)
        return out

    def check_thread_inflow(self, h: dict[int, set[int]], shared: list[int], block_id: int, idx: int,
                            inst: cir.Inst, blk: cir.BasicBlock) -> None:
        """A call may store a value into memory a running scoped thread
        borrows -- a `Channel` through its `Sender`, a `Mutex`'s value
        through its guard (interior mutability, D-400): the other thread
        may then take it, so its loans must be ones a scoped thread could
        hold (``check_thread_loans``): a shared loan of a `Sync` owner, a
        mutable one of a `Send` owner, memory reached through a parameter
        whose type is `Send` (phase 6.1a review #1, D-410).  What the call
        stores is replayed on a copy of the state with the owners emptied
        (in a loop an owner already holds what an earlier iteration
        stored).  Called before the instruction's transfer (a call, or an
        assignment through a guard's `get_mut()`).  C011 there, once per
        loan."""
        if len(shared) == 0:
            return
        span = inst.span
        probe: dict[int, set[int]] = {}
        for k in h:
            probe[k] = set(h[k])
        for owner in shared:
            self.set_holds(probe, owner, set())
        self.transfer_holds(probe, block_id, idx, inst)
        for owner in shared:
            for lid in sorted(self.held(probe, owner)):
                loan = self.loans[lid]
                why = ""
                if loan.external:
                    if loan.param < 0:
                        continue
                    ploc = self.fn.locals[loan.param]
                    why = T.send_sync_problem(ploc.ty, "send", None, True)
                    pname = ploc.name if ploc.name is not None else "a parameter"
                    what = f"memory reached through `{pname}`"
                else:
                    if loan.place.local == owner:
                        continue
                    query = "sync"
                    if loan.mut:
                        query = "send"
                    why = T.send_sync_problem(self.fn.place_type(loan.place), query)
                    what = "a borrow of `" + place_name(self.fn, loan.place) + "`"
                    if loan.mut:
                        what = "a mutable borrow of `" + place_name(self.fn, loan.place) + "`"
                if why == "":
                    continue
                oname = self.fn.locals[owner].name
                otext = "`" + oname + "`" if oname is not None else "a value"
                msg = (f"a value stored into {otext}, which a running scoped thread borrows, cannot hold "
                       f"{what}: it holds {why}")
                # The conservative call model also lets later calls on the
                # sender (`tx.seal()`) "store" the loan the sender now
                # holds: keep the first in source order (``report_inflows``).
                pos = 1 << 62
                if span is not None:
                    pos = span.start
                prev = self.inflow_found.get(lid)
                if prev is None or pos < prev[0]:
                    self.inflow_found[lid] = (pos, span, blk, msg, owner)

    def report_inflows(self) -> None:
        """Reports ``check_thread_inflow``'s findings, one per loan at its
        first instruction in source order (D-410)."""
        for lid in sorted(self.inflow_found):
            pos, span, blk, msg, owner = self.inflow_found[lid]
            self.cur_block = blk
            self.error("C011", -3, span, msg, "the value may reach the other thread here", self.loans[lid],
                       "borrowed here", notes=[],
                       help="the other thread may take the value (a `Channel`'s message, a `Mutex`'s "
                            "contents) and use what it borrows at the same time as this thread; make it "
                            "from `heap.page()` or an `env.allocator()`, not an `Arena`, a `FixedBuffer` "
                            "or a `Gpa` of this thread (spec 7.4, decisions D-353, D-410)")
            self.thread_refused.add(owner)
            self.thread_refused.add(self.loans[lid].place.local)
        self.cur_block = None

    def check_spawn_loans(self, h: dict[int, set[int]], inst: cir.Call, span: Span | None) -> None:
        """A plain thread's closure (``thread.spawn``, phase 6d, decisions
        D-353, D-360) may hold no loan at all: the thread may outlive
        anything it borrows.  The loans are what the closure value may hold,
        so a container made from ``heap.page()`` (which borrows nothing,
        D-355) may move in, while one made from ``env.allocator()`` or an
        ``Arena`` may not; a value reached through a parameter (an EXTERNAL
        loan) is refused, since what it borrows is not visible here.  C011
        at the call, once."""
        for a in inst.args:
            if isinstance(a, cir.Const):
                continue
            aty = self.fn.operand_type(a)
            if T.closure_info(aty) is None:
                continue
            held = sorted(self.operand_loans(h, a))
            if len(held) == 0:
                continue
            loan = self.loans[held[0]]
            for lid in held:
                if not self.loans[lid].external:
                    loan = self.loans[lid]  # name a local owner first
                    break
            if loan.external:
                what = "memory reached through a parameter"
                if loan.param >= 0:
                    ploc = self.fn.locals[loan.param]
                    if ploc.name is not None:
                        what = "memory reached through the parameter `" + str(ploc.name) + "`"
            else:
                what = "`" + place_name(self.fn, loan.place) + "`"
            for lid in held:
                other = self.loans[lid]
                if not other.external:
                    self.thread_refused.add(other.place.local)
            self.error("C011", -3, span, "`thread.spawn` cannot take a closure holding a loan: it borrows " + what,
                       "the thread's closure borrows it", loan, "borrowed here", notes=[],
                       help="the thread may outlive what it borrows; move values that borrow nothing into it "
                            "(a container made from `heap.page()`, decisions D-355), allocate in the thread, or "
                            "start it in a `thread.Scope`, whose threads may borrow `Sync` data (spec 7.4, "
                            "decisions D-353, D-360)")
            return

    def error(self, code: str, local: int, span: Span | None, message: str, label: str,
              loan: Loan | None, loan_label: str, notes: list[str] | None = None,
              help: str | None = None) -> None:
        if span is None:
            span = fallback_span(self.fn, None)
        if loan is not None and code != "C011" and loan.place.local in self.thread_refused:
            return  # a consequence of a refused scoped-thread loan (C011 there; D-353): no cascade
        key = (code, local, span)
        if key in self.reported:
            return
        self.reported.add(key)
        notes = self.unrolled_notes(code, span, message, notes)
        if notes is None:
            return  # reported for an earlier `comptime for` iteration (D-161)
        secondary: list[Label] = []
        if loan is not None and loan.span is not None:
            secondary.append(Label(loan.span, loan_label))
        self.diags.error(code, message, span, label=label, secondary=secondary, notes=notes, help=help)

    def unrolled_notes(self, code: str, span: Span | None, message: str,
                       notes: list[str] | None) -> list[str] | None:
        """``notes`` plus the `comptime for` iterations of the block being
        checked; None for an error already reported for an earlier
        iteration (decisions D-161)."""
        if self.cur_block is None:
            return notes
        more = iteration_notes(self.unrolled_seen, self.cur_block.iterations, code, span, message)
        if more is None:
            return None
        if len(more) == 0:
            return notes
        return list(notes or []) + more

    def loans_of(self, h: dict[int, set[int]], live: set[int], skip: int) -> set[int]:
        """Loans held by the live locals other than ``skip``, plus the loans
        stored outside the function (SINK, always live).  Walks the smaller
        of the live set and the locals that hold loans."""
        out: set[int] = set()
        sink = h.get(SINK)
        if sink is not None:
            for lid in sink:
                out.add(lid)
        if len(h) <= len(live):
            for l in h:
                if l == skip or l not in live:
                    continue
                for lid in h[l]:
                    out.add(lid)
            return out
        for l in live:
            if l == skip:
                continue
            s = h.get(l)
            if s is None:
                continue
            for lid in s:
                out.add(lid)
        return out

    def reserved_loans(self, h: dict[int, set[int]], live: set[int], skip: int,
                       loans: set[int]) -> set[int]:
        """The two-phase loans among ``loans`` that are still reserved: no live
        holder other than their origin temporary (decisions D-048)."""
        out: set[int] = set()
        for lid in loans:
            loan = self.loans[lid]
            if not loan.two_phase:
                continue
            reserved = True
            for holder in h:
                if holder == skip or holder == loan.origin:
                    continue
                if holder != SINK and holder not in live:
                    continue
                if lid in h[holder]:
                    reserved = False
                    break
            if reserved:
                out.add(lid)
        return out

    def check_access(self, place: cir.Place, kind: str, live_loans: set[int], span: Span | None,
                     reserved: set[int] | None = None) -> None:
        if len(live_loans) == 0:
            return
        if kind == MOVE:
            ty = self.fn.place_type(place)
            if T.is_copyable(ty):
                kind = READ
        for lid in sorted(live_loans):
            loan = self.loans[lid]
            if loan.place.local != place.local:
                continue
            if not loan.place.overlaps(place) and not union_alias(self.fn, loan.place).overlaps(
                    union_alias(self.fn, place)):
                continue
            if reserved is not None and lid in reserved and kind != MOVE:
                # A reserved receiver borrow only pins the place's storage:
                # reads, borrows and assignments before the call are fine;
                # the call activates it (``check_activation``).
                continue
            if kind == WRITE and behind_deref(place, loan.place):
                # Overwriting `r` does not touch the memory a reborrow `&*r`
                # points to (moving `r` still conflicts).
                continue
            code = ""
            if kind == READ or kind == BORROW_SHARED:
                if loan.mut:
                    code = "B001"
            elif kind == BORROW_MUT or kind == WRITE:
                code = "B001" if loan.mut else "B002"
            elif kind == MOVE:
                code = "L008" if T.is_linear(self.fn.place_type(place)) else "B002"
            if code == "":
                continue
            self.report_conflict(code, kind, place, loan, span)
            return

    def report_conflict(self, code: str, kind: str, place: cir.Place, loan: Loan, span: Span | None) -> None:
        # One conflict per place and source position: `match o.t` reads the
        # tag and moves the payload of one operand, which would otherwise
        # be both B001 and B002 there (decisions D-099).
        if span is None:
            span = fallback_span(self.fn, None)
        ckey = ("conflict", place.local, span)
        if ckey in self.reported:
            return
        self.reported.add(ckey)
        if kind == BORROW_MUT and loan.id == self.cur_loan:
            self.report_reborrow_again(code, place, loan, span)
            return
        name = "`" + place_name(self.fn, place) + "`"
        lname = "`" + place_name(self.fn, loan.place) + "`"
        if loan.mut:
            loan_label = "mutable borrow of " + lname + " created here"
            state = "mutably borrowed"
        else:
            loan_label = "borrow of " + lname + " created here"
            state = "borrowed"
        if code == "L008":
            msg = "linear value " + name + " is consumed while borrowed"
            label = "consumed here while the borrow is still in use"
            help = "end every use of the borrow before consuming the value"
        elif kind == READ:
            msg = "cannot use " + name + " while it is " + state
            label = "use of borrowed value"
            help = None
        elif kind == BORROW_SHARED:
            msg = "cannot borrow " + name + " while it is " + state
            label = "borrow of a mutably borrowed value"
            help = None
        elif kind == BORROW_MUT:
            msg = "cannot mutably borrow " + name + " while it is " + state
            label = "mutable borrow while the earlier borrow is still in use"
            help = None
        elif kind == WRITE:
            msg = "cannot assign to " + name + " while it is " + state
            label = "assignment to borrowed value"
            help = None
        else:
            msg = "cannot move " + name + " while it is " + state
            label = "move out of borrowed value"
            help = None
        self.error(code, place.local, span, msg, label, loan, loan_label,
                   notes=["the borrow is used later"], help=help)

    def report_reborrow_again(self, code: str, place: cir.Place, loan: Loan, span: Span | None) -> None:
        """A loop comes back to the borrow that made ``loan`` while the
        borrow from an earlier iteration is still in use: name the local
        that keeps it and where it was stored there (for a `for` loop over
        `&mut xs`, D-080: the element reference of an earlier iteration)."""
        if span is None:
            span = fallback_span(self.fn, None)
        key = (code, place.local, span)
        if key in self.reported:
            return
        self.reported.add(key)
        name = "`" + place_name(self.fn, place) + "`"
        in_for = self.fn.locals[place.local].referent is not None and place.has_deref
        msg = "cannot mutably borrow " + name + " again while the borrow from an earlier iteration is still in use"
        label = "borrowed again here, in a later iteration"
        if in_for:
            msg = ("cannot borrow " + name + " for the next element while an element reference from an "
                   "earlier iteration is still in use")
            label = "the `for` loop borrows " + name + " mutably here, for each element"
        secondary: list[Label] = []
        notes: list[str] = []
        holder = self.loan_holder(loan.id)
        if holder >= 0:
            hname = "`" + str(self.fn.locals[holder].name) + "`"
            at = self.acquisition_span(holder, loan.id)
            what = "the element reference" if in_for else "the borrow"
            if at is not None:
                secondary.append(Label(at, what + " of an earlier iteration is kept in " + hname + " here"))
            notes.append(hname + " is used later, so " + what + " it holds is still in use when the loop "
                         "borrows " + name + " again")
        else:
            notes.append("the borrow from an earlier iteration is used later")
        help = None
        if in_for:
            help = ("each iteration of a `for` loop over `&mut` reborrows the array for its element, so element "
                    "references of different iterations cannot be in use at the same time (decisions D-080); "
                    "keep an index or a copy of the value instead of the reference")
        all_notes = self.unrolled_notes(code, span, msg, notes)
        if all_notes is None:
            return
        self.diags.error(code, msg, span, label=label, secondary=secondary, notes=all_notes, help=help)

    def loan_holder(self, lid: int) -> int:
        """A named local, live at the current instruction, that may hold
        loan ``lid`` (-1 if only temporaries do)."""
        for l in sorted(self.cur_live):
            if l < 0:
                continue
            s = self.cur_h.get(l)
            if s is None or lid not in s:
                continue
            loc = self.fn.locals[l]
            if loc.kind != "temp" and loc.name is not None:
                return l
        return -1

    def acquisition_span(self, holder: int, lid: int) -> Span | None:
        """The span of the first instruction (in reverse postorder) that
        stores a value holding loan ``lid`` into ``holder``: replays the
        may-hold transfer from the fixpoint's block entry states."""
        for b in self.order:
            h = self.holds_in(b, self.preds, self.outs)
            for i, inst in enumerate(b.insts):
                if isinstance(inst, cir.Assign) and inst.dest.local == holder and inst.span is not None:
                    new = self.rvalue_loans(h, inst.value, self.loan_at.get((b.id, i), -1))
                    if lid in new:
                        return inst.span
                self.transfer_holds(h, b.id, i, inst)
        return None

    def check_operand(self, op: cir.Operand, live_loans: set[int], span: Span | None,
                      reserved: set[int] | None = None) -> None:
        if isinstance(op, cir.Copy):
            self.check_access(op.place, READ, live_loans, span, reserved)
        elif isinstance(op, cir.Move):
            self.check_access(op.place, MOVE, live_loans, span, reserved)

    def check_rvalue(self, rv: cir.Rvalue, live_loans: set[int], span: Span | None,
                     reserved: set[int] | None = None) -> None:
        if isinstance(rv, cir.Use):
            self.check_operand(rv.operand, live_loans, span, reserved)
        elif isinstance(rv, cir.Ref):
            self.check_access(rv.place, BORROW_MUT if rv.mut else BORROW_SHARED, live_loans, span, reserved)
        elif isinstance(rv, cir.BinOp):
            self.check_operand(rv.lhs, live_loans, span, reserved)
            self.check_operand(rv.rhs, live_loans, span, reserved)
        elif isinstance(rv, cir.UnOp):
            self.check_operand(rv.operand, live_loans, span, reserved)
        elif isinstance(rv, cir.Cast):
            self.check_operand(rv.operand, live_loans, span, reserved)
        elif isinstance(rv, cir.MakeStruct) or isinstance(rv, cir.MakeAggregate):
            for f in rv.fields:
                self.check_operand(f, live_loans, span, reserved)
        elif isinstance(rv, cir.RepeatArray):
            self.check_operand(rv.operand, live_loans, span, reserved)
        elif isinstance(rv, cir.MakeSlice):
            self.check_operand(rv.ptr, live_loans, span, reserved)
            self.check_operand(rv.start, live_loans, span, reserved)
            self.check_operand(rv.len, live_loans, span, reserved)
            if rv.end is not None:
                self.check_operand(rv.end, live_loans, span, reserved)
        elif isinstance(rv, cir.RawAddr):
            self.check_access(rv.place, READ, live_loans, span, reserved)
        elif isinstance(rv, cir.BitCast):
            self.check_operand(rv.operand, live_loans, span, reserved)
        elif isinstance(rv, cir.MakeEnum):
            if rv.payload is not None:
                self.check_operand(rv.payload, live_loans, span, reserved)
        elif isinstance(rv, cir.Discriminant):
            self.check_access(rv.place, READ, live_loans, span, reserved)
        elif isinstance(rv, cir.IndexRef):
            self.check_operand(rv.ptr, live_loans, span, reserved)
            self.check_operand(rv.index, live_loans, span, reserved)
        elif isinstance(rv, cir.OverflowOp):
            self.check_operand(rv.lhs, live_loans, span, reserved)
            self.check_operand(rv.rhs, live_loans, span, reserved)
        elif isinstance(rv, cir.TakeElem):
            kind = READ
            ety = self.fn.place_type(rv.place)
            if isinstance(ety, T.ArrayType) and not T.is_copyable(ety.elem):
                kind = MOVE
            self.check_access(rv.place, kind, live_loans, span, reserved)
            self.check_operand(rv.index, live_loans, span, reserved)
        elif isinstance(rv, cir.EnterRecursion):
            pass  # reads no place (D-129)
        elif isinstance(rv, cir.MakeView):
            self.check_operand(rv.ref, live_loans, span, reserved)
        elif isinstance(rv, cir.ViewConst):
            self.check_access(rv.place, READ, live_loans, span, reserved)
        elif isinstance(rv, cir.Upcast):
            self.check_operand(rv.operand, live_loans, span, reserved)
        elif isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
            for a in rv.args:
                self.check_operand(a, live_loans, span, reserved)
        else:
            raise TypeError(f"unknown rvalue {rv!r}")

    def check_activation(self, h: dict[int, set[int]], inst: cir.Call, before: set[int]) -> None:
        """A call consuming the temporary of a reserved receiver borrow
        activates it (decisions D-048): from here on it is an ordinary
        ``&mut``, so no other loan on the place may be live at the call."""
        for a in inst.args:
            if not isinstance(a, cir.Move) or len(a.place.proj) != 0:
                continue
            t = a.place.local
            held = h.get(t)
            if held is None:
                continue
            for lid in sorted(held):
                loan = self.loans[lid]
                if not loan.two_phase or loan.origin != t:
                    continue
                others = self.loans_of(h, before, t)
                others.discard(lid)
                reserved = self.reserved_loans(h, before, t, others)
                span = loan.span
                if span is None:
                    span = inst.span
                self.check_access(loan.place, BORROW_MUT, others, span, reserved)

    def check_inst(self, h: dict[int, set[int]], inst: cir.Inst, before: set[int], after: set[int]) -> None:
        span = inst.span
        if isinstance(inst, cir.Assign) or isinstance(inst, cir.Call):
            loans_in = self.loans_of(h, before, -1)
            reserved_in = self.reserved_loans(h, before, -1, loans_in)
            if isinstance(inst, cir.Assign):
                self.check_rvalue(inst.value, loans_in, span, reserved_in)
            else:
                for a in inst.args:
                    self.check_operand(a, loans_in, span, reserved_in)
                if inst.callee is not None:
                    self.check_operand(inst.callee, loans_in, span, reserved_in)
                self.check_activation(h, inst, before)
                if isinstance(inst.func, cir.Function) and inst.func.thread_spawn == "scoped":
                    self.check_thread_loans(h, inst, span)
                elif isinstance(inst.func, cir.Function) and inst.func.thread_spawn == "thread":
                    self.check_spawn_loans(h, inst, span)
            dest = inst.dest
            if dest is not None:
                skip = -1
                if len(dest.proj) == 0:
                    skip = dest.local
                loans_out = self.loans_of(h, after, skip)
                self.check_access(dest, WRITE, loans_out, span, self.reserved_loans(h, after, skip, loans_out))
        elif isinstance(inst, cir.Discard):
            loans_in = self.loans_of(h, before, -1)
            self.check_operand(inst.operand, loans_in, span, self.reserved_loans(h, before, -1, loans_in))
        elif isinstance(inst, cir.Destructure):
            self.check_access(inst.place, MOVE, self.loans_of(h, before, -1), span)
        elif isinstance(inst, cir.StorageDead):
            if inst.local in self.fn.frozen_locals:
                return  # alive until the evaluation's result is frozen (D-144)
            live_loans = self.loans_of(h, before, inst.local)
            for lid in sorted(live_loans):
                loan = self.loans[lid]
                if loan.place.local != inst.local or loan.place.has_deref:
                    continue
                if lid in self.returned_bad:
                    continue  # B004 at the `return` (decisions D-097)
                loc = self.fn.locals[inst.local]
                name = "`" + (loc.name if loc.name is not None else "temporary") + "`"
                lname = "`" + place_name(self.fn, loan.place) + "`"
                notes = ["the borrow is used later"]
                sink = h.get(SINK)
                if sink is not None and lid in sink:
                    notes = ["a reference to it was stored in memory that outlives this function "
                             "(through a reference parameter; decisions D-047)"]
                self.error("B003", inst.local, span, name + " does not live long enough",
                           name + " goes out of scope here while still borrowed", loan,
                           "borrow of " + lname + " created here", notes=notes)
                break
        # StorageLive: no access.

    def check_term(self, h: dict[int, set[int]], b: cir.BasicBlock, term_before: set[int]) -> None:
        t = b.term
        loans_in = self.loans_of(h, term_before, -1)
        reserved_in = self.reserved_loans(h, term_before, -1, loans_in)
        span = t.span
        if span is None:
            span = fallback_span(self.fn, b)
        if isinstance(t, cir.Branch):
            self.check_operand(t.cond, loans_in, span, reserved_in)
        elif isinstance(t, cir.Return):
            if t.value is not None:
                self.check_operand(t.value, loans_in, span, reserved_in)
                self.check_returned_borrows(h, t, b.id, span)
            self.check_escaping_temps(h, span)

    def frame_loans(self, loans: set[int]) -> list[int]:
        """The loans among ``loans`` on this frame's own storage: a local,
        parameter slot or temporary, not a place behind a reference (a
        reborrow ``&(*r).f`` holds the loans it inherits from ``r`` too, so
        those decide where it points) and not an EXTERNAL pseudo-loan."""
        out: list[int] = []
        for lid in sorted(loans):
            loan = self.loans[lid]
            if loan.external or loan.place.has_deref:
                continue
            out.append(lid)
        return out

    def collect_returned(self, order: list[cir.BasicBlock]) -> None:
        """Fill ``returned_bad``: the frame loans some `return` value may
        hold (replaying each returning block from the fixpoint).  For a
        result type containing a view, also find where the single-parameter
        rule is broken over the whole function (decisions D-099): the
        `return`s (without B004 for frame loans) in source order, the
        parameters each one's value may borrow from, and the first `return`
        at which they add up to two or more (``view_report_block``)."""
        if self.fn.frozen_result:
            return  # a frozen result may borrow this frame (D-144)
        view = T.contains_view(self.fn.ret)
        recv = self.fiber_receiver()
        returns: list[tuple[int, int, Span | None, list[int]]] = []  # (position, block id, span, params)
        for b in order:
            t = b.term
            if not isinstance(t, cir.Return) or t.value is None:
                continue
            if not self.carries_loans(self.fn.operand_type(t.value)):
                continue
            h = self.holds_in(b, self.preds, self.outs)
            for i, inst in enumerate(b.insts):
                if recv >= 0 and isinstance(inst, cir.StorageDead) and inst.local == recv:
                    # The receiver's end would turn loans on the captures
                    # into the receiver's pseudo-loan, which also stands for
                    # what the captures point to (D-400): keep them visible.
                    continue
                self.transfer_holds(h, b.id, i, inst)
            held = self.operand_loans(h, t.value)
            bad = self.frame_loans(held)
            for lid in bad:
                self.returned_bad.add(lid)
            if len(bad) == 0:
                self.check_fiber_result(held, t.span if t.span is not None else fallback_span(self.fn, b))
            if view and len(bad) == 0:
                span = t.span
                if span is None:
                    span = fallback_span(self.fn, b)
                pos = -1
                if span is not None:
                    pos = span.start
                returns.append((pos, b.id, span, self.external_params(held)))
        returns.sort(key=return_order)
        acc: list[int] = []
        for r in returns:
            for pid in r[3]:
                # A linear by-value parameter (a `Box(T)` moved in) hands
                # its loans over with the value: they are not borrows *from*
                # a parameter, and the caller-side model carries them either
                # way (decisions D-231).
                pty = self.fn.locals[pid].ty
                if T.is_linear(pty):
                    continue
                # So does a closure passed by value (phase 6i, D-394): a
                # spawn returns the closure, or a handle of its loans, beside
                # a loan of its receiver.
                if isinstance(pty, T.StructType) and pty.closure is not None:
                    continue
                if pid not in acc:
                    acc.append(pid)
                    self.view_param_at[pid] = r[2]
            if len(acc) >= 2:
                self.view_report_block = r[1]
                self.view_params = acc
                return

    def check_fiber_result(self, held: set[int], span: Span | None) -> None:
        """A fiber's closure (phase 6i, D-394) runs on the fiber's stack,
        which is reused once the fiber ends: its result may not borrow the
        closure's own captures through the receiver (a handle of a child
        fiber that borrows one, a view of a captured container), B004 at
        the `return`.  A closure taking its receiver by value (a linear
        one) owns its captures as locals, reported as frame loans already."""
        recv = self.fiber_receiver()
        if recv < 0 or span is None:
            return
        own = -1
        for lid in sorted(held):
            if self.capture_storage_loan(lid):
                own = lid
                break
        if own < 0:
            return  # only what the captures point to: it outlives the fiber (6i review #3)
        key = ("B004", recv, span)
        if key in self.reported:
            return
        self.reported.add(key)
        self.diags.error("B004", "a fiber's result may not borrow its closure's captures", span,
                         label="the returned `" + str(self.fn.ret) + "` may borrow the closure's capture `"
                               + place_name(self.fn, self.loans[own].place) + "`",
                         notes=["the closure and its captures live on the fiber's stack, which is reused once the "
                                "fiber ends (spec 7.4; decisions D-394)"],
                         help="return an owned value, or join what borrows the captures inside the fiber")

    def fiber_receiver(self) -> int:
        """The hidden receiver (``&Self``) of a fiber entry's call function
        (phase 6i, D-394), or -1."""
        fiber = False
        for entry in self.fn.thread_entries:
            if len(entry) > 2 and entry[2] == "fiber":
                fiber = True
        if not fiber or len(self.fn.params) == 0:
            return -1
        recv = self.fn.params[0]
        if not isinstance(self.fn.locals[recv].ty, T.RefType):
            return -1
        return recv

    def capture_storage_loan(self, lid: int) -> bool:
        """True if loan ``lid`` is on the closure's own storage in a fiber
        entry (D-400): a place ``(*self).f...`` reached through the receiver
        and no other reference -- a by-value capture, which lives on the
        fiber's stack -- not memory a captured reference points to."""
        recv = self.fiber_receiver()
        loan = self.loans[lid]
        if recv < 0 or loan.external or loan.place.local != recv:
            return False
        proj = loan.place.proj
        if len(proj) == 0 or not isinstance(proj[0], cir.ProjDeref):
            return False
        for p in proj[1:]:
            if isinstance(p, cir.ProjDeref):
                return False
        return True

    def check_fiber_store(self, h: dict[int, set[int]], span: Span | None) -> None:
        """B003 (phase 6i review #1, D-400): a fiber may not store a borrow
        of its closure's own captures in memory outside its call (a child's
        handle pushed into a captured `&mut` list): the captures live on the
        fiber's stack, reused once the fiber ends."""
        sink = h.get(SINK)
        if sink is None or span is None:
            return
        for lid in sorted(sink):
            if lid in self.fiber_stored or not self.capture_storage_loan(lid):
                continue
            self.fiber_stored.add(lid)
            loan = self.loans[lid]
            what = "`" + place_name(self.fn, loan.place) + "`"
            self.error("B003", loan.place.local, span, "a fiber may not store a borrow of its closure's captures "
                       "outside it", "a borrow of " + what + " is stored in memory that outlives the fiber here",
                       loan, "borrow of " + what + " created here",
                       notes=["the closure and its captures live on the fiber's stack, which is reused once the "
                              "fiber ends (spec 7.4; decisions D-400)"],
                       help="capture a reference to data outside the fiber instead, or join what borrows the "
                            "capture inside the fiber")
            return

    def external_params(self, held: set[int]) -> list[int]:
        """The parameters whose EXTERNAL pseudo-loans are among ``held``."""
        params: list[int] = []
        for lid in sorted(held):
            loan = self.loans[lid]
            if loan.external and loan.param not in params:
                params.append(loan.param)
        return params

    def param_text(self, pid: int) -> str:
        """A parameter as diagnostics name it: a closure's hidden receiver
        is its captures (decisions D-096, D-099)."""
        ty = self.fn.locals[pid].ty
        if isinstance(ty, T.RefType):
            ty = ty.pointee
        if isinstance(ty, T.StructType) and ty.closure is not None:
            names: list[str] = []
            for f in ty.fields:
                if T.contains_ref(f.ty):
                    names.append("`" + f.name + "`")
            if len(names) == 1:
                return "the closure's capture " + names[0]
            if len(names) > 1:
                return "the closure's captures " + ", ".join(names[:-1]) + " and " + names[-1]
            return "the closure's captures"
        return "`" + str(self.fn.locals[pid].name) + "`"

    def params_text(self, params: list[int]) -> str:
        names: list[str] = []
        for pid in params:
            names.append(self.param_text(pid))
        if len(names) == 1:
            return names[0]
        return ", ".join(names[:-1]) + " and " + names[-1]

    def check_returned_borrows(self, h: dict[int, set[int]], t: cir.Return, block_id: int,
                               span: Span | None) -> None:
        """B004 (spec 4.4, decisions D-097): every borrow a returned value
        holds must be derived from a parameter -- the value may only hold
        EXTERNAL pseudo-loans (and reborrows of them), never a loan on a
        local, a parameter's own slot or a temporary; and a returned view
        type must borrow from one single reference parameter."""
        assert t.value is not None
        if self.fn.frozen_result or not self.carries_loans(self.fn.operand_type(t.value)):
            return  # a frozen result may borrow this frame (D-144)
        held = self.operand_loans(h, t.value)
        bad = self.frame_loans(held)
        if len(bad) > 0:
            loan = self.loans[bad[0]]
            loc = self.fn.locals[loan.place.local]
            what = "`" + place_name(self.fn, loan.place) + "`"
            if loc.kind == "temp":
                what = "a temporary"
                note = "the temporary lives in this function's frame, which ends when it returns"
            elif loc.kind == "param":
                note = ("`" + str(loc.name) + "` is a parameter: its value is a copy in this function's frame, "
                        "which ends when it returns")
            else:
                note = "`" + str(loc.name) + "` is a local of this function: it dies when the function returns"
            self.error("B004", loan.place.local, span,
                       "returned reference is not derived from a parameter",
                       "the returned value may borrow " + what, loan,
                       "borrow of " + what + " created here", notes=[note],
                       help="return the value itself, or a reference derived from a reference parameter")
            return
        if block_id != self.view_report_block:
            return
        # The single-parameter rule over every `return` of the function
        # (``collect_returned``, decisions D-099): this is the first one at
        # which the returned views borrow from two or more parameters.
        own = self.external_params(held)
        others: list[int] = []
        for pid in self.view_params:
            if pid not in own:
                others.append(pid)
        secondary: list[Label] = []
        for pid in others:
            at = self.view_param_at.get(pid)
            if at is not None:
                secondary.append(Label(at, "this returned `" + str(self.fn.ret) + "` may borrow from "
                                       + self.param_text(pid)))
        if span is None:
            span = fallback_span(self.fn, None)
        key = ("B004", self.view_params[0], span)
        if key in self.reported:
            return
        self.reported.add(key)
        self.diags.error("B004", "returned view borrows from more than one parameter", span,
                         label="the returned `" + str(self.fn.ret) + "` may borrow from " + self.params_text(own),
                         secondary=secondary,
                         notes=["without lifetime parameters, a view type may be returned only when all of its "
                                "borrows, at every `return`, originate from the same single reference parameter "
                                "(spec 4.4; decisions D-099)"],
                         help="build the view from one parameter only, or return its parts separately")

    def check_escaping_temps(self, h: dict[int, set[int]], span: Span | None) -> None:
        """Temporaries live in the function's frame but get no StorageDead, so
        a reference to one stored outside the function (SINK) is reported at
        the `return` (decisions D-047).  User locals and params were reported
        at their StorageDead already; a temporary the returned value holds
        is B004 (``check_returned_borrows``)."""
        sink = h.get(SINK)
        if sink is None:
            return
        for lid in sorted(sink):
            loan = self.loans[lid]
            if loan.external or loan.place.has_deref or lid in self.returned_bad:
                continue
            loc = self.fn.locals[loan.place.local]
            if loc.kind != "temp":
                continue
            self.error("B003", loan.place.local, span, "temporary value does not live long enough",
                       "the function returns here while a reference to the temporary is still in use",
                       loan, "temporary borrowed here",
                       notes=["the temporary lives in this function's frame, which ends when it returns"],
                       help="return the value itself, or store it in memory the caller owns")
            return

    # -- driver ---------------------------------------------------------------------

    def run(self) -> None:
        fn = self.fn
        order = reverse_postorder(fn)
        check_terminators(fn, order)
        self.collect_loans(order)
        preds = fn.predecessors()
        live_in = self.liveness(order, preds)
        # A block's entry state keeps only the holders live there (and SINK):
        # what a dead local holds is never read again before it is redefined
        # (liveness counts every read, and a store through a reference reads
        # it), so the states stay as small as the live references, not as
        # big as every borrow the function ever made (phase 3b: every runtime
        # index borrows its array, D-119).
        self.live_in = live_in

        # Forward may-hold fixpoint (a worklist, phase 5i, D-283).
        outs = self.may_hold(order, preds)
        if self.check:
            want_live = self.liveness_sweep(order)
            want_outs = self.may_hold_sweep(order, preds)
            if want_live != live_in or want_outs != outs:
                raise AssertionError(f"borrow worklists and sweeps disagree for {fn.name}")

        # Check pass.
        self.order = order
        self.preds = preds
        self.outs = outs
        self.collect_returned(order)
        fiber_recv = self.fiber_receiver()
        self.collect_thread_loans(order, preds, outs)
        if len(self.thread_loans) > 0:
            # Stores into memory a running scoped thread borrows (D-410),
            # reported first so that their consequences on the owner are not.
            for b in order:
                h = self.holds_in(b, preds, outs)
                before, after, term_before = self.inst_liveness(b, self.block_live_out(b, live_in))
                for i, inst in enumerate(b.insts):
                    if isinstance(inst, (cir.Call, cir.Assign)):
                        self.check_thread_inflow(h, self.thread_shared(h, before[i]), b.id, i, inst, b)
                    self.transfer_holds(h, b.id, i, inst)
            self.report_inflows()
        for b in order:
            self.cur_block = b  # its `iterations` name `comptime for` iterations (D-161)
            h = self.holds_in(b, preds, outs)
            before, after, term_before = self.inst_liveness(b, self.block_live_out(b, live_in))
            for i, inst in enumerate(b.insts):
                self.cur_loan = self.loan_at.get((b.id, i), -1)
                self.cur_h = h
                self.cur_live = before[i]
                self.check_inst(h, inst, before[i], after[i])
                self.transfer_holds(h, b.id, i, inst)
                if fiber_recv >= 0:
                    self.check_fiber_store(h, inst.span)
            self.cur_loan = -1
            self.check_term(h, b, term_before)

    def may_hold(self, order: list[cir.BasicBlock],
                 preds: dict[int, list[cir.BasicBlock]]) -> dict[int, dict[int, set[int]]]:
        """The forward may-hold fixpoint: each block's out-state, over a
        worklist in reverse postorder (``linearity.RoundQueue``)."""
        index: dict[int, int] = {}
        k = 0
        for b in order:
            index[b.id] = k
            k += 1
        outs: dict[int, dict[int, set[int]]] = {}
        q = RoundQueue(len(order))
        limit = MAX_ROUNDS * len(order)
        while not q.empty():
            if q.visits >= limit:
                raise RuntimeError(f"borrow may-hold analysis did not converge for {self.fn.name}")
            b = order[q.pop()]
            h = self.holds_in(b, preds, outs)
            for i, inst in enumerate(b.insts):
                self.transfer_holds(h, b.id, i, inst)
            old = outs.get(b.id)
            if old is None or old != h:
                outs[b.id] = h
                for s in b.successors:
                    q.push(index[s.id])
        phases.count("borrow_visits", q.visits)
        phases.count("borrow_blocks", len(order))
        return outs

    def may_hold_sweep(self, order: list[cir.BasicBlock],
                       preds: dict[int, list[cir.BasicBlock]]) -> dict[int, dict[int, set[int]]]:
        """The round-robin sweep ``may_hold`` replaced, kept for
        ``CHARMI0_DATAFLOW_CHECK`` (phase 5i)."""
        outs: dict[int, dict[int, set[int]]] = {}
        rounds = 0
        changed = True
        while changed:
            changed = False
            rounds += 1
            if rounds > MAX_ROUNDS:
                raise RuntimeError(f"borrow may-hold analysis did not converge for {self.fn.name}")
            for b in order:
                h = self.holds_in(b, preds, outs)
                for i, inst in enumerate(b.insts):
                    self.transfer_holds(h, b.id, i, inst)
                old = outs.get(b.id)
                if old is None or old != h:
                    outs[b.id] = h
                    changed = True
        return outs

    def liveness(self, order: list[cir.BasicBlock], preds: dict[int, list[cir.BasicBlock]]) -> dict[int, set[int]]:
        """Backward liveness fixpoint: the locals live at each block's
        entry, over a worklist in reverse RPO that queues a block's
        predecessors when its live-in set changes (phase 5i, D-283)."""
        fn = self.fn
        live_in: dict[int, set[int]] = {}
        for b in order:
            live_in[b.id] = set()
        n = len(order)
        index: dict[int, int] = {}  # position in reverse RPO
        k = 0
        while k < n:
            index[order[n - 1 - k].id] = k
            k += 1
        q = RoundQueue(n)
        limit = MAX_ROUNDS * n
        while not q.empty():
            if q.visits >= limit:
                raise RuntimeError(f"borrow liveness analysis did not converge for {fn.name}")
            b = order[n - 1 - q.pop()]
            lo = self.block_live_out(b, live_in)
            li = self.block_live_in(b, lo)
            if li != live_in[b.id]:
                live_in[b.id] = li
                for p in preds[b.id]:
                    j = index.get(p.id)
                    if j is not None:
                        q.push(j)
        phases.count("borrow_live_visits", q.visits)
        phases.count("borrow_live_blocks", n)
        return live_in

    def liveness_sweep(self, order: list[cir.BasicBlock]) -> dict[int, set[int]]:
        """The round-robin sweep ``liveness`` replaced, kept for
        ``CHARMI0_DATAFLOW_CHECK`` (phase 5i)."""
        fn = self.fn
        live_in: dict[int, set[int]] = {}
        for b in order:
            live_in[b.id] = set()
        rounds = 0
        changed = True
        while changed:
            changed = False
            rounds += 1
            if rounds > MAX_ROUNDS:
                raise RuntimeError(f"borrow liveness analysis did not converge for {fn.name}")
            i = len(order) - 1
            while i >= 0:
                b = order[i]
                lo = self.block_live_out(b, live_in)
                li = self.block_live_in(b, lo)
                if li != live_in[b.id]:
                    live_in[b.id] = li
                    changed = True
                i -= 1
        return live_in

    def holds_in(self, b: cir.BasicBlock, preds: dict[int, list[cir.BasicBlock]],
                 outs: dict[int, dict[int, set[int]]]) -> dict[int, set[int]]:
        states: list[dict[int, set[int]]] = []
        for p in preds[b.id]:
            st = outs.get(p.id)
            if st is not None:
                states.append(st)
        if b.id == self.fn.entry.id:
            states.append(self.entry_holds())
        if len(states) == 0:
            return self.empty_holds()
        return self.join_holds(states, self.live_in.get(b.id))

    def join_holds(self, states: list[dict[int, set[int]]], live: set[int] | None = None) -> dict[int, set[int]]:
        """Union of the predecessors' states, as a fresh copy (the transfer
        functions mutate the state in place), keeping only the holders in
        ``live`` (and SINK) when it is given."""
        out = self.empty_holds()
        for st in states:
            for local in st:
                if live is not None and local != SINK and local not in live:
                    continue
                for l in st[local]:
                    self.add_hold(out, local, l)
        return out

    def block_live_out(self, b: cir.BasicBlock, live_in: dict[int, set[int]]) -> set[int]:
        out: set[int] = set()
        for s in b.successors:
            li = live_in.get(s.id)
            if li is not None:
                out |= li
        return out


def return_order(r: tuple[int, int, Span | None, list[int]]) -> tuple[int, int]:
    """Sort key of ``collect_returned``'s returns: source position, then block id."""
    return (r[0], r[1])


def check_function(fn: cir.Function, diags: Diagnostics, check: bool = False,
                   memos: TypeMemos | None = None) -> None:
    c = _FnChecker(fn, diags, memos)
    c.check = check  # CHARMI0_DATAFLOW_CHECK (phase 5i)
    c.run()


def in_std_file(span: Span | None) -> bool:
    """True if ``span`` is in a file of the standard library."""
    return span is not None and span.file.value_path.startswith("<std>")


def reference_keeper(ty: T.Type, seen: set[int]) -> str:
    """The first user (non-std) struct reachable from a value of type ``ty``
    (through references, slices, views and fields) with a field that holds a
    reference, as "`Keep` keeps a reference in its field `last` (`[]u8`)";
    "" if there is none.  ``seen`` holds the struct / enum / interface uids
    already explored, so a self-referential type is walked once."""
    if isinstance(ty, (T.RefType, T.RawPtrType)):
        return reference_keeper(ty.pointee, seen)
    if isinstance(ty, T.SliceType):
        return reference_keeper(ty.elem, seen)
    if isinstance(ty, T.ArrayType):
        return reference_keeper(ty.elem, seen)
    if isinstance(ty, T.TupleType):
        for e in ty.elems:
            found = reference_keeper(e, seen)
            if found != "":
                return found
        return ""
    if isinstance(ty, (T.DynType, T.LinearDynType)):
        return reference_keeper(T.ErasedType(ty.iface), seen)
    if isinstance(ty, T.ErasedType):
        if -ty.iface.uid - 1 in seen:
            return ""
        seen.add(-ty.iface.uid - 1)
        for ct in ty.iface.view_types:
            found = reference_keeper(ct, seen)
            if found != "":
                return found
        return ""
    if isinstance(ty, T.StructType):
        if ty.uid in seen:
            return ""
        seen.add(ty.uid)
        if not in_std_file(ty.span) and not ty.closure:
            for f in ty.fields:
                if T.contains_ref(f.ty):
                    return f"`{ty}` keeps a reference in its field `{f.name}` (`{f.ty}`)"
        for f in ty.fields:
            found = reference_keeper(f.ty, seen)
            if found != "":
                return found
        return ""
    if isinstance(ty, T.EnumType):
        if ty.uid in seen:
            return ""
        seen.add(ty.uid)
        for v in ty.variants:
            if v.payload is not None:
                found = reference_keeper(v.payload, seen)
                if found != "":
                    return found
    return ""


def note_stored_reference(fn: cir.Function, diags: Diagnostics, first: int) -> None:
    """A borrow error found in a std function instance (B001 / B003 / B004)
    may be caused by a user type the instance is made for: a `Writer` whose
    `write` keeps its `buf` in a field is called by std with a stack buffer
    (phase 5h, decisions D-279).  The error gets a note naming that type and
    field, from the types of the function's parameters."""
    if not in_std_file(fn.span) or len(fn.instance_notes) == 0:
        return
    note = ""
    looked = False
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        i += 1
        if d.severity != "error" or d.code not in ("B001", "B003", "B004"):
            continue
        if not looked:
            looked = True
            seen: set[int] = set()
            for pid in fn.params:
                found = reference_keeper(fn.locals[pid].ty, seen)
                if found != "":
                    note = (found + ": a reference this call lends to it can outlive the call, so std's use "
                            "of the type is rejected here (decisions D-047, D-279)")
                    break
        if note != "":
            d.notes.append(note)


def check_cached(fn: cir.Function, diags: Diagnostics, check: bool, memos: TypeMemos, cache: object) -> None:
    """``check_function`` through the build cache's ``check`` namespace
    (``checkcache.Session``; None: always checked).  The borrow checker
    changes nothing in the CIR: an entry is its reports."""
    from . import checkcache
    if not isinstance(cache, checkcache.Session):
        check_function(fn, diags, check, memos)
        return
    key = cache.fingerprint("borrow", fn)
    hit = None
    if key is not None:
        hit = cache.lookup(key)
        if hit is not None and hit[1] is None and not checkcache.verify_enabled():
            checkcache.replay(diags, hit[0])
            return
    records = checkcache.begin(diags)
    try:
        check_function(fn, diags, check, memos)
    finally:
        checkcache.end(diags)
    if hit is not None and checkcache.verify_enabled():
        checkcache.verify("borrow", fn, hit, records, None)
    if key is not None:
        cache.add(key, records, None)


def check_program(prog: cir.Program, diags: Diagnostics, cache: object = None) -> None:
    # The pre-check functions of `pub` generics first (spec 6.2, decisions
    # D-148): each L-code is one C003 at the definition, anything else is
    # dropped; the errors of their instances cannot hide them.
    check = dataflow_check_enabled()
    memos = TypeMemos()  # shared by every function (phase 5i, D-288)
    for fn in prog.prechecks:
        first = len(diags.items)
        diags.limit_suspended += 1
        diags.precheck_depth += 1
        try:
            check_cached(fn, diags, check, memos, cache)
        finally:
            diags.precheck_depth -= 1
            precheck_errors(diags, first, fn.name, fn.name_span, fn.precheck_params)
            diags.resume_limit()
    for fn in prog.functions:
        first = len(diags.items)
        check_cached(fn, diags, check, memos, cache)
        note_stored_reference(fn, diags, first)
        if len(fn.instance_notes) > 0:
            note_instance_errors(diags, first, fn.instance_notes)  # phase 4b (D-150)
