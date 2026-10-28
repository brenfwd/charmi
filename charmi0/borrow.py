"""Borrow checker on CIR (spec 4.4, simplified NLL; docs/internals.md "CIR checkers").

API: ``check_program(prog, diags)``.  Errors: B001, B002, B003, L008
(decisions D-012).  Rules beyond the spec: decisions D-007, D-034, D-036,
D-047 (references leaving the function), D-048 (two-phase receivers),
D-093 (the call-store model at any depth; closures holding borrows).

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
    the loans of the source local; values without references hold nothing.
  - A call's result (if its type contains a reference) holds the union of the
    loans of its reference-carrying arguments.  A call also counts as a store,
    through every ``&mut`` reachable from an argument and at any depth, of
    every argument loan a reference in it could depend on (``store(&mut p,
    &x)``, ``set(&x)`` for a closure with a ``&mut p`` capture; D-093):
    into each place the argument may reach whose type could hold such a
    reference, and into SINK if a pointee type it may reach could (not its
    own pointee when the argument always points into the frame: ``&mut x``
    of a local, a reborrow or copy of such a reference, ``local_ref``).
  - Assigning a whole local replaces (kills) its set; assigning a field adds;
    storing through a reference adds the loans both to the reference and to
    every local that reference may point to (whose type can contain the
    stored value).  ``StorageLive``/``StorageDead`` clear the set.
  - Reference-carrying parameters start holding the pseudo-loan EXTERNAL
    (they may point outside the function); a store through a reference that
    holds it lands in the pseudo-holder SINK, memory outside the function,
    which is live everywhere.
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
* ``Return`` while the returned value or SINK holds a loan on a temporary's
  own storage (temporaries have no StorageDead): B003 at the return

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
from . import types as T
from .diagnostics import Diagnostics, Label, Span
from .linearity import check_terminators, fallback_span, place_name, reverse_postorder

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

# Loan id of the pseudo-loan EXTERNAL, held by every reference-carrying
# parameter: "this value may point to memory outside the function".  Its
# place is ``Place(SINK)``, so it never overlaps an accessed place, and a
# store through a reference holding it lands in SINK.
EXTERNAL = 0


class Loan:
    def __init__(self, id: int, place: cir.Place, mut: bool, span: Span | None,
                 two_phase: bool = False, origin: int = -1):
        self.id = id
        self.place = place
        self.mut = mut
        self.span = span
        # Decisions D-048: a mutable receiver borrow that stays *reserved*
        # (conflicting only with moves) while ``origin``, the temporary it
        # was assigned to, is its only holder, i.e. until the call.
        self.two_phase = two_phase
        self.origin = origin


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


def ref_pointees(ty: T.Type, out: list[T.Type], visiting: set[int]) -> None:
    """Pointee types of every reference reachable in a value of type ``ty``."""
    if isinstance(ty, T.RefType):
        out.append(ty.pointee)
        ref_pointees(ty.pointee, out, visiting)
    elif isinstance(ty, T.SliceType):
        out.append(ty.elem)
        ref_pointees(ty.elem, out, visiting)
    elif isinstance(ty, T.StructType):
        if ty.uid in visiting:
            return
        visiting.add(ty.uid)
        for f in ty.fields:
            ref_pointees(f.ty, out, visiting)
        visiting.discard(ty.uid)
    elif isinstance(ty, T.TupleType):
        for e in ty.elems:
            ref_pointees(e, out, visiting)
    elif isinstance(ty, T.ArrayType):
        ref_pointees(ty.elem, out, visiting)
    elif isinstance(ty, T.EnumType):
        if ty.uid in visiting:
            return
        visiting.add(ty.uid)
        for v in ty.variants:
            if v.payload is not None:
                ref_pointees(v.payload, out, visiting)
        visiting.discard(ty.uid)


def has_component(container: T.Type, ty: T.Type, visiting: set[int]) -> bool:
    """True if a value of type ``ty`` can be stored inline in ``container``
    (``container`` itself or a field / element of it, transitively)."""
    if container == ty:
        return True
    if isinstance(container, T.StructType):
        if container.uid in visiting:
            return False
        visiting.add(container.uid)
        found = False
        for f in container.fields:
            if has_component(f.ty, ty, visiting):
                found = True
                break
        visiting.discard(container.uid)
        return found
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
        found2 = False
        for v in container.variants:
            if v.payload is not None and has_component(v.payload, ty, visiting):
                found2 = True
                break
        visiting.discard(container.uid)
        return found2
    return False


def can_point_into(holder: T.Type, place_ty: T.Type) -> bool:
    """True if a value of type ``holder`` can contain a reference to (a part
    of) a place of type ``place_ty``, so it may depend on a loan on that
    place: some pointee type reachable in ``holder`` is ``place_ty``, a
    component of it (`&mut a.x` depends on the loan on `a`), or contains it."""
    pointees: list[T.Type] = []
    ref_pointees(holder, pointees, set())
    for pt in pointees:
        if has_component(place_ty, pt, set()) or has_component(pt, place_ty, set()):
            return True
    return False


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


class _FnChecker:
    def __init__(self, fn: cir.Function, diags: Diagnostics):
        self.fn = fn
        self.diags = diags
        self.loans: list[Loan] = []
        self.loan_at: dict[tuple[int, int], int] = {}  # (block id, inst index) -> loan id
        # Reference locals that always point into this frame, never outside
        # it (``collect_local_refs``, decisions D-093): local -> a local it
        # was derived from.
        self.local_ref: dict[int, int] = {}
        # local id -> loans on places *through* that local (reborrows of its referent)
        self.deref_loans: dict[int, list[int]] = {}
        self.reported: set[tuple[str, int, Span | None]] = set()
        # The check pass's position, for diagnostics: the loan the current
        # instruction creates (-1: none), the may-hold state and the live
        # locals before it; and the fixpoint results to replay.
        self.cur_loan = -1
        self.cur_h: dict[int, set[int]] = {}
        self.cur_live: set[int] = set()
        self.order: list[cir.BasicBlock] = []
        self.preds: dict[int, list[cir.BasicBlock]] = {}
        self.outs: dict[int, dict[int, set[int]]] = {}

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

    def collect_loans(self, order: list[cir.BasicBlock]) -> None:
        self.collect_local_refs(order)
        self.loans.append(Loan(EXTERNAL, cir.Place(SINK), True, None))
        for b in order:
            i = 0
            for inst in b.insts:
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
            if T.contains_ref(self.fn.locals[pid].ty):
                self.add_hold(h, pid, EXTERNAL)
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
        if isinstance(op, cir.Const):
            return set()
        ty = self.fn.place_type(op.place)
        if not T.contains_ref(ty):
            return set()
        return self.held(h, op.place.local)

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
        if isinstance(rv, (cir.BinOp, cir.UnOp, cir.RawAddr, cir.BitCast, cir.Discriminant, cir.OverflowOp)):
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
                if lid == EXTERNAL or has_component(self.fn.place_type(loan.place), written, set()):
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
            self.call_stores(h, inst, arg_loans)
            if inst.dest is not None:
                new: set[int] = set()
                if T.contains_ref(self.fn.place_type(inst.dest)):
                    new = set(arg_loans)
                self.write_holds(h, inst.dest, new)
                if len(inst.dest.proj) == 0:
                    self.kill_deref_loans(h, inst.dest.local)
        elif isinstance(inst, (cir.StorageLive, cir.StorageDead)):
            self.set_holds(h, inst.local, set())
            self.kill_deref_loans(h, inst.local)
        elif isinstance(inst, (cir.Discard, cir.Destructure, cir.IterEnd)):
            pass
        else:
            raise TypeError(f"unknown instruction {inst!r}")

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
        only the pointees reachable through ``x``'s references do."""
        for a in inst.args:
            if isinstance(a, cir.Const):
                continue
            aty = self.fn.operand_type(a)
            if not T.contains_mut_ref(aty):
                continue
            reachable: list[T.Type] = []
            ref_pointees(aty, reachable, set())
            writable = False
            for ht in reachable:
                if T.contains_ref(ht):
                    writable = True
            if not writable:
                continue  # no reachable memory can hold a reference
            # The types of memory outside the function the argument may reach.
            holders: list[T.Type] = []
            if isinstance(aty, T.RefType) and len(a.place.proj) == 0 and a.place.local in self.local_ref:
                ref_pointees(aty.pointee, holders, set())
            else:
                holders = reachable
            stored: list[int] = []
            for lid in sorted(arg_loans):
                if lid == EXTERNAL or can_point_into(aty, self.fn.place_type(self.loans[lid].place)):
                    stored.append(lid)
            if len(stored) == 0:
                continue
            for tl in sorted(self.held(h, a.place.local)):
                if tl == EXTERNAL:
                    for sl in stored:
                        if sl == EXTERNAL or self.any_can_point(holders, self.loans[sl].place):
                            self.add_hold(h, SINK, sl)
                    continue
                target = self.loans[tl].place
                tty = self.fn.place_type(target)
                for sl in stored:
                    if sl == tl:
                        continue
                    if sl == EXTERNAL:
                        if T.contains_ref(tty):
                            self.add_hold(h, target.local, sl)
                    elif can_point_into(tty, self.fn.place_type(self.loans[sl].place)):
                        self.add_hold(h, target.local, sl)
            for sl in stored:
                self.add_hold(h, a.place.local, sl)

    def any_can_point(self, holders: list[T.Type], place: cir.Place) -> bool:
        """True if memory of one of the ``holders`` types could contain a
        reference to (a part of) ``place``."""
        pty = self.fn.place_type(place)
        for ht in holders:
            if can_point_into(ht, pty):
                return True
        return False

    def join_holds(self, states: list[dict[int, set[int]]]) -> dict[int, set[int]]:
        """Union of the predecessors' states, as a fresh copy (the transfer
        functions mutate the state in place)."""
        out = self.empty_holds()
        for st in states:
            for local in st:
                for l in st[local]:
                    self.add_hold(out, local, l)
        return out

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
        elif isinstance(inst, cir.IterEnd):
            pass  # no access: the elements were all taken (D-080)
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
        for u in uses:
            out.add(u)
        return out

    def block_live_in(self, b: cir.BasicBlock, live_out: set[int]) -> set[int]:
        live = self.step_back(live_out, self.term_uses(b.term), [])
        i = len(b.insts) - 1
        while i >= 0:
            uses, defs = self.inst_uses_defs(b.insts[i])
            live = self.step_back(live, uses, defs)
            i -= 1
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
        i = n - 1
        while i >= 0:
            after[i] = live
            uses, defs = self.inst_uses_defs(b.insts[i])
            live = self.step_back(live, uses, defs)
            before[i] = live
            i -= 1
        return before, after, term_before

    # -- reporting ----------------------------------------------------------------

    def error(self, code: str, local: int, span: Span | None, message: str, label: str,
              loan: Loan | None, loan_label: str, notes: list[str] | None = None,
              help: str | None = None) -> None:
        if span is None:
            span = fallback_span(self.fn, None)
        key = (code, local, span)
        if key in self.reported:
            return
        self.reported.add(key)
        secondary: list[Label] = []
        if loan is not None and loan.span is not None:
            secondary.append(Label(loan.span, loan_label))
        self.diags.error(code, message, span, label=label, secondary=secondary, notes=notes, help=help)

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
            if loan.place.local != place.local or not loan.place.overlaps(place):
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
        self.diags.error(code, msg, span, label=label, secondary=secondary, notes=notes, help=help)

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
            live_loans = self.loans_of(h, before, inst.local)
            for lid in sorted(live_loans):
                loan = self.loans[lid]
                if loan.place.local != inst.local or loan.place.has_deref:
                    continue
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
            self.check_escaping_temps(h, t, span)

    def check_escaping_temps(self, h: dict[int, set[int]], t: cir.Return, span: Span | None) -> None:
        """Temporaries live in the function's frame but get no StorageDead, so
        a reference to one that leaves the function -- in the returned value
        or stored outside (SINK) -- is reported here (decisions D-047).
        User locals and params were reported at their StorageDead already."""
        escaping: set[int] = set()
        if t.value is not None:
            for lid in self.operand_loans(h, t.value):
                escaping.add(lid)
        sink = h.get(SINK)
        if sink is not None:
            for lid in sink:
                escaping.add(lid)
        for lid in sorted(escaping):
            loan = self.loans[lid]
            if lid == EXTERNAL or loan.place.local < 0 or loan.place.has_deref:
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

        # Forward may-hold fixpoint.
        outs: dict[int, dict[int, set[int]]] = {}
        rounds = 0
        changed = True
        while changed:
            changed = False
            rounds += 1
            if rounds > MAX_ROUNDS:
                raise RuntimeError(f"borrow may-hold analysis did not converge for {fn.name}")
            for b in order:
                h = self.holds_in(b, preds, outs)
                for i, inst in enumerate(b.insts):
                    self.transfer_holds(h, b.id, i, inst)
                old = outs.get(b.id)
                if old is None or old != h:
                    outs[b.id] = h
                    changed = True

        # Backward liveness fixpoint.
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

        # Check pass.
        self.order = order
        self.preds = preds
        self.outs = outs
        for b in order:
            h = self.holds_in(b, preds, outs)
            before, after, term_before = self.inst_liveness(b, self.block_live_out(b, live_in))
            for i, inst in enumerate(b.insts):
                self.cur_loan = self.loan_at.get((b.id, i), -1)
                self.cur_h = h
                self.cur_live = before[i]
                self.check_inst(h, inst, before[i], after[i])
                self.transfer_holds(h, b.id, i, inst)
            self.cur_loan = -1
            self.check_term(h, b, term_before)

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
        return self.join_holds(states)

    def block_live_out(self, b: cir.BasicBlock, live_in: dict[int, set[int]]) -> set[int]:
        out: set[int] = set()
        for s in b.successors:
            li = live_in.get(s.id)
            if li is not None:
                for l in li:
                    out.add(l)
        return out


def check_function(fn: cir.Function, diags: Diagnostics) -> None:
    _FnChecker(fn, diags).run()


def check_program(prog: cir.Program, diags: Diagnostics) -> None:
    for fn in prog.functions:
        check_function(fn, diags)
