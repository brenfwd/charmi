"""Linearity checker on CIR (spec 4.1-4.3; docs/internals.md "CIR checkers").

API: ``check_program(prog, diags)``.  Errors: L001-L006 and L009 (a
linear closure called after it was consumed: the first argument of a call
to a ``Function.callable_once``, decisions D-092), plus a defensive L011
for moves out through a reference, which sema normally reports first.
Rules beyond the spec: decisions D-006, D-018, D-033, D-034, D-035.

Model
-----

A local is *tracked* if its type is linear or affine (``&mut T`` or an
aggregate holding one, decisions D-006).  Every tracked local is expanded
into the **nodes** of its type tree: the local itself (path ``()``), each
struct/tuple field (``(0,)``) and array element (``ProjIndex``, also a path
element; arrays of at most ``types.MAX_TRACKED_ARRAY_LEN`` elements,
decisions D-057), fields of fields (``(0, 1)``), and so on down to
non-aggregate leaves.  Each node has a status:

* ``UNINIT`` -- no value (before the initializing assignment, after
  ``StorageDead``);
* ``LIVE``   -- holds a value;
* ``MOVED``  -- the value was consumed (moved out, destructured, discarded).

So "Partial(field paths)" of spec 4.3 is a struct node that is ``LIVE`` while
some descendant nodes are ``MOVED``.  A node is an **obligation** if it must
be consumed by itself: a ``declared_linear`` struct (it must be destructured
or moved as a whole, even when its linear fields were moved out), or a linear
leaf.  A non-declared struct or tuple carries no obligation of its own; its
linear fields do.  Affine locals have no obligation nodes at all, which is
exactly "L002 on use-after-move but no L001/L003/L004/L005" (D-006).

Besides the per-node statuses each tracked local has a ``conflict`` flag: set
after a join disagreement was reported (L003/L004); it suppresses every
follow-up error for that local until the local is reset (``StorageLive``,
``StorageDead``, or an assignment of the whole local).

Transfer rules (operands are processed left to right, then the destination):

* ``Move(p)`` of a non-copyable place: every node overlapping ``p`` must be
  ``LIVE`` (else L002), then the subtree of ``p`` becomes ``MOVED``.
* ``Copy(p)`` and ``Ref(p)``: every node overlapping ``p`` must be ``LIVE``
  (else L002); no state change.
* Places through ``ProjDeref`` access the *reference* stored at the prefix
  before the deref: that prefix must be ``LIVE``; moving a non-copyable value
  out through a reference is L011.
* Assignment to ``p``: every strict ancestor of ``p`` must be ``LIVE`` (else
  L002: assignment into a consumed value); a ``LIVE`` obligation in the
  subtree of ``p`` is L005; then the subtree becomes ``LIVE``.  Assigning a
  linear value through a reference always overwrites a live value: L005.
* Opaque nodes (arrays of more than ``types.MAX_TRACKED_ARRAY_LEN``
  non-copyable elements, nesting deeper than ``MAX_NODE_DEPTH``) have no
  child nodes.  Assigning a strict part of one changes no status: the node
  and its ancestors must be ``LIVE`` (L002), and a linear part is L005.
  Moving or destructuring a strict part of one that holds linear values is
  D003, an implementation limit (decisions D-064).
* ``Discard(op)``: a use of ``op``; L006 if the value is linear.
* ``Destructure(p)``: ``p`` itself must be ``LIVE`` (else L002); a ``LIVE``
  obligation strictly inside ``p`` is L006 (a linear field bound to ``_``);
  then the subtree becomes ``MOVED``.
* ``StorageDead(l)``: a ``LIVE`` obligation is L001 (span = the StorageDead
  span); the local becomes ``UNINIT``.
* ``Return``: after the returned operand was consumed, any tracked local with
  a ``LIVE`` obligation is L001 at the return (normally only possible for a
  temporary, since lowering emits StorageDead for user locals and params).
* ``Unreachable`` (after a call to a never-returning function, or a
  ``@compile_error`` in check-only CIR): no checks, the path never
  continues (decisions D-034, D-161).
* Enums (decisions D-070) are leaf nodes: which variant a value holds is
  not known statically.  A place ``e.<k>...`` (``ProjVariant``) is a part
  of the enum node ``e``: reading or borrowing it needs ``e`` ``LIVE``;
  moving a non-copyable payload out (lowering always moves it whole)
  consumes ``e``.  ``Destructure(e, variant=k)`` consumes an enum whose
  variant ``k`` has a copyable payload or none (anything else is a CIR
  contract violation: a linear payload would vanish).  ``Discriminant(e)``
  is a read.
* ``TakeElem(a, i)`` (a by-value ``for`` loop, decisions D-080) needs the
  holder ``a`` ``LIVE`` and changes no state: the holder keeps owning the
  elements not taken yet, and the taken element is a fresh value in the
  destination.  ``IterEnd(a)`` -- emitted only on the loop's normal exit,
  after every element was taken -- marks ``a`` ``MOVED`` without L006.

Joins: for each obligation node, if one incoming edge has it ``LIVE`` and
another does not, that is L004 at a loop header (``loop_span``), L003
otherwise (``merge_span``); the local becomes ``conflict``.  Otherwise nodes
that differ join to ``MOVED`` (``Moved`` + ``Uninit``, D-018, and maybe-moved
affine/free parts, which then may not be used).  Only reachable predecessors
take part (``Function.predecessors`` ignores unreachable blocks).

The dataflow runs to a fixpoint over a worklist (``RoundQueue``, phase 5i,
decisions D-283): blocks are visited in reverse postorder, round after
round, but only the blocks whose predecessors' out-states changed since
their last visit -- exactly the visits of a round-robin sweep that can
change anything, in the same order, so the states (and the join errors
reported on the way) are the sweep's.  Join
disagreements are reported as soon as they are seen during the iteration:
the transfer functions are monotone, so a disagreement never disappears in
later rounds except by being masked by a ``conflict`` -- possibly its own,
fed back around a loop, which is why it cannot wait for the final pass.
Instruction-level errors are reported in a final pass over the fixpoint
states.  Each (code, local, span) is reported at most once.
"""

from __future__ import annotations

import heapq
import os

from . import cir
from . import phases
from . import types as T
from .diagnostics import Diagnostics, Label, Span, iteration_notes, note_instance_errors, precheck_errors

UNINIT = 0
LIVE = 1
MOVED = 2

# Aggregates nested deeper than this are one opaque node, like arrays of more
# than ``types.MAX_TRACKED_ARRAY_LEN`` non-copyable elements: parts of an
# opaque node can be read and assigned, but not moved out (D003; decisions
# D-064).
MAX_NODE_DEPTH = 64

# Safety net for the fixpoint iteration; the lattice has finite height, so
# this is never reached on well-formed input.
MAX_ROUNDS = 10000


# ---------------------------------------------------------------------------
# CFG helpers (shared with borrow.py)


def dataflow_check_enabled() -> bool:
    """``CHARMI0_DATAFLOW_CHECK=1``: the checkers also run the old
    round-robin sweeps and assert the same results (phase 5i, D-283)."""
    return os.environ.get("CHARMI0_DATAFLOW_CHECK", "") == "1"


class RoundQueue:
    """The worklist of a dataflow fixpoint over ``n`` blocks numbered by
    their position in the visiting order (reverse postorder for a forward
    problem, its reverse for a backward one; phase 5i, decisions D-283).

    Entries are (round, position) pairs on a heap, each position queued at
    most once (``queued``, the on-heap set).  ``push(k)`` queues position
    ``k`` in the current round if the visit at ``pos`` has not reached it
    yet, else in the next round -- where a round-robin sweep would visit it
    next.  So the queue visits, in the sweep's order, exactly the blocks
    whose inputs changed since their last visit: every visit it skips
    would recompute an unchanged state.  ``visits`` counts the pops."""

    def __init__(self, n: int):
        self.heap: list[tuple[int, int]] = []
        self.queued: list[bool] = []
        k = 0
        while k < n:
            self.queued.append(True)
            self.heap.append((0, k))  # sorted, so already a heap
            k += 1
        self.round = 0
        self.pos = -1
        self.visits = 0

    def empty(self) -> bool:
        return len(self.heap) == 0

    def pop(self) -> int:
        r, k = heapq.heappop(self.heap)
        self.round = r
        self.pos = k
        self.queued[k] = False
        self.visits += 1
        return k

    def push(self, k: int) -> None:
        if self.queued[k]:
            return
        self.queued[k] = True
        if k > self.pos:
            heapq.heappush(self.heap, (self.round, k))
        else:
            heapq.heappush(self.heap, (self.round + 1, k))


def reverse_postorder(fn: cir.Function) -> list[cir.BasicBlock]:
    """Reachable blocks of ``fn`` in reverse postorder (iterative DFS)."""
    visited: set[int] = set()
    postorder: list[cir.BasicBlock] = []
    # Stack entries: (block, index of the next successor to visit).
    stack: list[tuple[cir.BasicBlock, int]] = [(fn.entry, 0)]
    visited.add(fn.entry.id)
    while stack:
        block, i = stack[-1]
        succs = block.successors
        if i < len(succs):
            stack[-1] = (block, i + 1)
            s = succs[i]
            if s.id not in visited:
                visited.add(s.id)
                stack.append((s, 0))
        else:
            stack.pop()
            postorder.append(block)
    order: list[cir.BasicBlock] = []
    i = len(postorder) - 1
    while i >= 0:
        order.append(postorder[i])
        i -= 1
    return order


def check_terminators(fn: cir.Function, order: list[cir.BasicBlock]) -> None:
    """Reachable blocks must be terminated, and ``Unreachable`` may only follow
    a call to a never-returning function (cir.py).  The checkers rely on this:
    a path ending in ``Unreachable`` has no consumption obligations, so a
    misplaced ``Unreachable`` could hide a dropped linear value."""
    for b in order:
        if b.term is None:
            raise ValueError(f"CIR contract violation: reachable block bb{b.id} of {fn.name} has no terminator")
        if isinstance(b.term, cir.Unreachable):
            ok = b.term.compile_error or b.term.hint  # a `@compile_error` in check-only CIR (D-161), D-326
            if len(b.insts) > 0:
                last = b.insts[len(b.insts) - 1]
                if isinstance(last, cir.Call) and isinstance(cir.call_ret(fn, last), T.NeverType):
                    ok = True
            if not ok:
                raise ValueError(f"CIR contract violation: bb{b.id} of {fn.name} ends in `unreachable` "
                                 "without a preceding call to a never-returning function")


def place_path(place: cir.Place) -> tuple[tuple[int, ...], bool]:
    """Field/element-index path of ``place`` up to its first deref or enum
    payload projection, and whether the place goes through a deref
    (``ProjField`` and ``ProjIndex`` are path elements alike: a type is
    either a struct/tuple or an array).  The payload ``e.<k>`` of an enum
    is a part of the enum's (leaf) node (decisions D-070)."""
    path: list[int] = []
    i = 0
    while i < len(place.proj):
        p = place.proj[i]
        if isinstance(p, cir.ProjDeref):
            return tuple(path), True
        if isinstance(p, cir.ProjVariant):
            j = i + 1
            while j < len(place.proj):
                if isinstance(place.proj[j], cir.ProjDeref):
                    return tuple(path), True
                j += 1
            return tuple(path), False
        path.append(p.index)
        i += 1
    return tuple(path), False


def in_raw_memory(fn: cir.Function, place: cir.Place) -> bool:
    """The last dereference on ``place``'s path is of a raw pointer: in an
    ``Assign`` marked ``raw`` (``p.read()`` / ``p.write(x)``, phase 4b,
    decisions D-150) the place is memory the pointer owns, which no checker
    tracks.  Unsafe code upholds that a linear value written there overwrites
    nothing and that one moved out is not read again; ``*p`` and ``*p = x``
    stay L011 / L005 (spec 7.1: the linearity rules apply in `unsafe`)."""
    ty = fn.locals[place.local].ty
    raw = False
    for p in place.proj:
        if isinstance(p, cir.ProjDeref):
            raw = isinstance(ty, T.RawPtrType)
        ty = cir.projected_type(ty, p)
    return raw


def in_payload(place: cir.Place) -> bool:
    """True if ``place`` reaches into an enum payload before any deref."""
    for p in place.proj:
        if isinstance(p, cir.ProjDeref):
            return False
        if isinstance(p, cir.ProjVariant):
            return True
    return False


def place_name(fn: cir.Function, place: cir.Place) -> str:
    """Source-like rendering of a place: ``t``, ``s.a``, ``*r``, ``(*r).f``.
    ``*tmp`` for a hidden reference with a ``referent`` renders as that
    name (``xs`` for the reference a ``for`` loop over ``&mut xs`` holds)."""
    loc = fn.locals[place.local]
    if loc.kind != "temp" and loc.name is not None:
        s = loc.name
    else:
        s = "temporary"
    simple = True  # s is a plain name or a field path (no leading `*`)
    start = 0
    if loc.referent is not None and len(place.proj) > 0 and isinstance(place.proj[0], cir.ProjDeref):
        s = loc.referent
        simple = not s.startswith("*")
        start = 1
    cap = closure_capture(fn, place)
    if cap is not None:
        # `(*self).x` (a move capture) / `*(*self).x` (a borrow capture) in a
        # closure's call is the capture `x` as the body names it (D-091).
        s = cap[0]
        start = 2
        if cap[1] and len(place.proj) > 2 and isinstance(place.proj[2], cir.ProjDeref):
            start = 3
    ty = loc.ty
    j = 0
    while j < start:
        ty = cir.projected_type(ty, place.proj[j])
        j += 1
    k = start
    while k < len(place.proj):
        p = place.proj[k]
        k += 1
        pty = ty
        ty = cir.projected_type(ty, p)
        if isinstance(p, cir.ProjDeref):
            if isinstance(pty, T.RefType) and auto_derefs(ty, place, k):
                # A field or element through references is written with
                # auto-deref: `r.x`, `r[0]`, `rr.a[1]` for `rr: &mut &mut S`
                # (decisions D-053, D-099).
                continue
            s = "*" + s
            simple = False
        else:
            if not simple:
                s = "(" + s + ")"
                simple = True
            if isinstance(p, cir.ProjIndex):
                s = s + "[" + str(p.index) + "]"
            elif p.name:
                s = s + "." + p.name
            else:
                s = s + "." + str(p.index)
    return s


def auto_derefs(ty: T.Type, place: cir.Place, k: int) -> bool:
    """For ``place_name``: True if the projections of ``place`` from ``k``
    on (``ty`` is the type there) are more derefs of references followed by
    a field or element, which the source writes without the derefs."""
    while k < len(place.proj) and isinstance(place.proj[k], cir.ProjDeref):
        if not isinstance(ty, T.RefType):
            return False
        ty = cir.projected_type(ty, place.proj[k])
        k += 1
    return k < len(place.proj) and isinstance(place.proj[k], (cir.ProjField, cir.ProjIndex))


def closure_capture(fn: cir.Function, place: cir.Place) -> tuple[str, bool] | None:
    """(capture name, captured by borrow) if ``place`` starts with
    ``(*self).<capture>`` where ``self`` is the receiver parameter of a
    closure's call function."""
    if len(fn.params) == 0 or place.local != fn.params[0] or len(place.proj) < 2:
        return None
    ty = fn.locals[place.local].ty
    if not isinstance(ty, T.RefType) or T.closure_info(ty.pointee) is None:
        return None
    p0 = place.proj[0]
    p1 = place.proj[1]
    if not isinstance(p0, cir.ProjDeref) or not isinstance(p1, cir.ProjField):
        return None
    st = ty.pointee
    assert isinstance(st, T.StructType) and st.closure is not None
    if p1.index < 0 or p1.index >= len(st.fields):
        return None
    borrow = p1.index < len(st.closure.modes) and st.closure.modes[p1.index] != "move"
    return st.fields[p1.index].name, borrow


def is_prefix(a: tuple[int, ...], b: tuple[int, ...]) -> bool:
    """True if path ``a`` is a prefix of (or equal to) path ``b``."""
    if len(a) > len(b):
        return False
    i = 0
    while i < len(a):
        if a[i] != b[i]:
            return False
        i += 1
    return True


def fallback_span(fn: cir.Function, block: cir.BasicBlock | None) -> Span | None:
    if block is not None:
        for inst in block.insts:
            if inst.span is not None:
                return inst.span
        if block.term is not None and block.term.span is not None:
            return block.term.span
    if fn.end_span is not None:
        return fn.end_span
    return fn.span


# ---------------------------------------------------------------------------
# Tracked locals and their type trees



def disposable(t: T.Type) -> bool:
    """A linear type that releases itself with ``deinit(self)`` (5b's
    ``DISPOSABLE = true``): helps name ``deinit()`` (phase 5e, D-252)."""
    if isinstance(t, (T.StructType, T.EnumType)):
        return "DISPOSABLE" in t.assoc and "deinit" in t.assoc
    return False

class Node:
    """One node of a tracked local's type tree.  The captures of a closure
    are hidden fields (D-091): a node inside a closure value is shown as the
    closure (``display`` / ``shown_ty`` of the closure node, ``in_closure``),
    so diagnostics talk about calling ``c``, not about ``c.t``."""

    def __init__(self, path: tuple[int, ...], ty: T.Type, obligation: bool, display: str,
                 shown_ty: T.Type | None = None):
        self.path = path
        self.ty = ty
        self.obligation = obligation
        self.display = display  # source-like name: "t", "t.stream", "p.0"
        self.in_closure = shown_ty is not None or T.closure_info(ty) is not None
        if shown_ty is None:
            shown_ty = ty
        self.shown_ty = shown_ty  # the type diagnostics name (the closure's for its captures)


class Tracked:
    """A local of linear or affine type, with its node tree (preorder; root first)."""

    def __init__(self, index: int, local: cir.Local, linear: bool):
        self.index = index
        self.local = local
        self.linear = linear
        self.named = local.kind != "temp" and local.name is not None
        root = local.name if self.named else "_"
        self.nodes: list[Node] = []
        build_nodes(local.ty, (), root, self.nodes, 0)
        # The path queries below, memoized per path (phase 5i, D-288): the
        # lists they return are shared, and callers only read them.
        self.at_memo: dict[tuple[int, ...], int] = {}
        self.sub_memo: dict[tuple[int, ...], list[int]] = {}
        self.anc_memo: dict[tuple[int, ...], list[int]] = {}
        self.over_memo: dict[tuple[int, ...], list[int]] = {}

    def node_at(self, path: tuple[int, ...]) -> int:
        found = self.at_memo.get(path)
        if found is not None:
            return found
        r = -1
        for k, n in enumerate(self.nodes):
            if n.path == path:
                r = k
                break
        self.at_memo[path] = r
        return r

    def effective_path(self, path: tuple[int, ...]) -> tuple[int, ...]:
        """Longest prefix of ``path`` that is a node (projections past a leaf
        act on the leaf)."""
        p = path
        while len(p) > 0 and self.node_at(p) < 0:
            p = p[: len(p) - 1]
        return p

    def subtree(self, path: tuple[int, ...]) -> list[int]:
        found = self.sub_memo.get(path)
        if found is not None:
            return found
        out: list[int] = []
        for k, n in enumerate(self.nodes):
            if is_prefix(path, n.path):
                out.append(k)
        self.sub_memo[path] = out
        return out

    def strict_ancestors(self, path: tuple[int, ...]) -> list[int]:
        found = self.anc_memo.get(path)
        if found is not None:
            return found
        out: list[int] = []
        for k, n in enumerate(self.nodes):
            if len(n.path) < len(path) and is_prefix(n.path, path):
                out.append(k)
        self.anc_memo[path] = out
        return out

    def overlapping(self, path: tuple[int, ...]) -> list[int]:
        found = self.over_memo.get(path)
        if found is not None:
            return found
        out: list[int] = []
        for k, n in enumerate(self.nodes):
            if is_prefix(path, n.path) or is_prefix(n.path, path):
                out.append(k)
        self.over_memo[path] = out
        return out


def build_nodes(ty: T.Type, path: tuple[int, ...], display: str, out: list[Node], depth: int,
                shown_ty: T.Type | None = None) -> None:
    """Preorder type tree of ``ty``.  ``shown_ty`` is set below a closure
    value: its captures are shown as the closure (``display`` stays the
    closure's name)."""
    if isinstance(ty, T.StructType) and depth < MAX_NODE_DEPTH:
        out.append(Node(path, ty, ty.declared_linear, display, shown_ty))
        inner = shown_ty
        if inner is None and ty.closure is not None:
            inner = ty
        i = 0
        for f in ty.fields:
            sub = display + "." + f.name
            if inner is not None:
                sub = display
            build_nodes(f.ty, path + (i,), sub, out, depth + 1, inner)
            i += 1
        return
    if isinstance(ty, T.TupleType) and depth < MAX_NODE_DEPTH:
        out.append(Node(path, ty, False, display, shown_ty))
        i = 0
        for e in ty.elems:
            sub = display + "." + str(i)
            if shown_ty is not None:
                sub = display
            build_nodes(e, path + (i,), sub, out, depth + 1, shown_ty)
            i += 1
        return
    if (isinstance(ty, T.ArrayType) and depth < MAX_NODE_DEPTH and ty.length <= T.MAX_TRACKED_ARRAY_LEN
            and not T.is_copyable(ty.elem)):
        # One node per element (decisions D-057); like a tuple, the array
        # itself is no obligation, its linear elements are.
        out.append(Node(path, ty, False, display, shown_ty))
        i = 0
        while i < ty.length:
            sub = display + "[" + str(i) + "]"
            if shown_ty is not None:
                sub = display
            build_nodes(ty.elem, path + (i,), sub, out, depth + 1, shown_ty)
            i += 1
        return
    out.append(Node(path, ty, T.is_linear(ty), display, shown_ty))


# ---------------------------------------------------------------------------
# Dataflow state


class FnState:
    """Per tracked local: node statuses and the conflict flag.

    ``moved_at`` parallels ``status``: for a ``MOVED`` node, the span of a
    use that consumed it on some path reaching this point (for the "consumed
    here" labels of L002/L003, spec 8.5), else None.  It only labels
    diagnostics: it is not part of the lattice (``equals`` ignores it), so it
    cannot affect the fixpoint."""

    def __init__(self, status: list[list[int]], conflict: list[bool],
                 moved_at: list[list[Span | None]]):
        self.status = status
        self.conflict = conflict
        self.moved_at = moved_at
        # Copy-on-write rows (phase 5i, decisions D-288): ``owned[ti]`` is
        # True when this state's ``status[ti]`` / ``moved_at[ti]`` lists are
        # its own; a row shared with another state is copied by ``own``
        # before its first write.
        self.owned: list[bool] = []
        for _s in status:
            self.owned.append(True)
        # Phase 5.1 (decisions D-290): the id of the disarmed `errdefer`
        # copy whose instructions are being skipped (-1: none).
        self.skipping = -1

    def copy(self) -> "FnState":
        """A state equal to this one that shares its rows until either one
        writes a row (``own``)."""
        out = FnState(list(self.status), list(self.conflict), list(self.moved_at))
        out.skipping = self.skipping
        k = 0
        n = len(self.owned)
        while k < n:
            self.owned[k] = False
            out.owned[k] = False
            k += 1
        return out

    def own(self, ti: int) -> None:
        """Make row ``ti`` this state's own before writing it."""
        if not self.owned[ti]:
            self.status[ti] = list(self.status[ti])
            self.moved_at[ti] = list(self.moved_at[ti])
            self.owned[ti] = True

    def equals(self, other: "FnState") -> bool:
        return (self.status == other.status and self.conflict == other.conflict
                and self.skipping == other.skipping)


# ---------------------------------------------------------------------------
# The checker


def span_text(span: Span | None) -> str:
    """The source text of ``span`` ("" without one)."""
    if span is None:
        return ""
    return span.file.text[span.start:span.end]


def is_simple_path(text: str) -> bool:
    """``t`` or ``s.inner.t``: a place written as a name and field names,
    on one line and short (for helps that quote it)."""
    if text == "" or len(text) > 40 or text[0].isdigit():
        return False
    after_dot = True
    for ch in text:
        if ch == ".":
            if after_dot:
                return False
            after_dot = True
        elif ch.isalnum() or ch == "_":
            after_dot = False
        else:
            return False
    return not after_dot


class _FnChecker:
    def __init__(self, fn: cir.Function, diags: Diagnostics):
        self.fn = fn
        self.diags = diags
        self.report = False
        self.raw_assign = False  # in an `Assign` marked `raw` (D-150)
        self.cur_block: cir.BasicBlock | None = None  # the block being transferred
        self.reported: set[tuple[str, int, Span | None]] = set()
        self.unrolled_seen: set[tuple] = set()  # errors of unrolled iterations, once each (D-161)
        self.tracked: list[Tracked] = []
        self.index_of: dict[int, int] = {}
        # Phase 5.1 (decisions D-290): the decision for each `errdefer`
        # copy (``ErrDeferBegin.id``) in the reporting pass.
        self.errdefer_runs: dict[int, bool] = {}
        # The error exit each block of an `errdefer` copy is lowered at
        # (block id -> exit span): an error inside a copy labels its exit,
        # since the copy's code is written before the exit (D-290).
        self.copy_exit: dict[int, Span] = {}
        for b in fn.blocks:
            for inst in b.insts:
                if (isinstance(inst, cir.ErrDeferBegin) and inst.region is not None and inst.after is not None
                        and inst.exit_span is not None):
                    k = inst.region.id
                    while k < inst.after.id:
                        self.copy_exit[k] = inst.exit_span
                        k += 1
        # The left operands of this fn's pipelines (the spans of their
        # hidden locals `_`, D-133): a value moved there was moved into a
        # pipeline, which L002 explains (D-134).
        self.topic_spans: set[tuple[int, int]] = set()
        for loc in fn.locals:
            if loc.topic and loc.span is not None:
                self.topic_spans.add((loc.span.start, loc.span.end))
            linear = T.is_linear(loc.ty)
            if linear or T.is_affine(loc.ty):
                tr = Tracked(len(self.tracked), loc, linear)
                self.index_of[loc.id] = tr.index
                self.tracked.append(tr)

    # -- state construction -------------------------------------------------

    def initial_state(self) -> FnState:
        status: list[list[int]] = []
        conflict: list[bool] = []
        moved_at: list[list[Span | None]] = []
        for tr in self.tracked:
            v = LIVE if tr.local.kind == "param" else UNINIT
            row: list[int] = []
            mrow: list[Span | None] = []
            for _n in tr.nodes:
                row.append(v)
                mrow.append(None)
            status.append(row)
            moved_at.append(mrow)
            conflict.append(False)
        return FnState(status, conflict, moved_at)

    def set_conflict(self, st: FnState, ti: int) -> None:
        st.own(ti)
        st.conflict[ti] = True
        row = st.status[ti]
        k = 0
        while k < len(row):
            row[k] = MOVED  # normalized; ignored while in conflict
            k += 1

    def reset(self, st: FnState, ti: int, value: int) -> None:
        if not st.conflict[ti] and not st.owned[ti]:
            row = st.status[ti]
            mrow = st.moved_at[ti]
            k = 0
            while k < len(row) and row[k] == value and mrow[k] is None:
                k += 1
            if k == len(row):
                return  # already so: the row stays shared
        st.own(ti)
        st.conflict[ti] = False
        row = st.status[ti]
        mrow = st.moved_at[ti]
        k = 0
        while k < len(row):
            row[k] = value
            mrow[k] = None
            k += 1

    def set_nodes(self, st: FnState, ti: int, nodes: list[int], value: int) -> None:
        row = st.status[ti]
        mrow = st.moved_at[ti]
        if not st.owned[ti]:
            same = True
            for k in nodes:
                if row[k] != value or mrow[k] is not None:
                    same = False
                    break
            if same:
                return  # already so: the row stays shared
            st.own(ti)
            row = st.status[ti]
            mrow = st.moved_at[ti]
        for k in nodes:
            row[k] = value
            mrow[k] = None

    def mark_moved(self, st: FnState, ti: int, nodes: list[int], span: Span | None) -> None:
        """``nodes`` were consumed by the use at ``span``."""
        row = st.status[ti]
        mrow = st.moved_at[ti]
        if not st.owned[ti]:
            same = True
            for k in nodes:
                if row[k] != MOVED or mrow[k] is not span:
                    same = False
                    break
            if same:
                return  # already so: the row stays shared
            st.own(ti)
            row = st.status[ti]
            mrow = st.moved_at[ti]
        for k in nodes:
            row[k] = MOVED
            mrow[k] = span

    def consumed_label(self, tr: Tracked, st: FnState, k: int) -> Label | None:
        """"consumed here" label at the use that consumed node ``k``."""
        span = st.moved_at[tr.index][k]
        if span is None:
            return None
        if tr.named:
            return Label(span, "`" + tr.nodes[k].display + "` consumed here")
        return Label(span, "consumed here")

    def live_obligations(self, st: FnState, ti: int, nodes: list[int]) -> list[int]:
        """Shallowest LIVE obligation nodes among ``nodes`` (preorder indices)."""
        tr = self.tracked[ti]
        row = st.status[ti]
        out: list[int] = []
        for k in nodes:
            n = tr.nodes[k]
            if not n.obligation or row[k] != LIVE:
                continue
            covered = False
            for j in out:
                if is_prefix(tr.nodes[j].path, n.path):
                    covered = True
            if not covered:
                out.append(k)
        return out

    # -- reporting ------------------------------------------------------------

    def describe(self, tr: Tracked, k: int) -> str:
        """``linear value `t.a``` / ``value `r``` / ``linear temporary of type `T```."""
        n = tr.nodes[k]
        linear = T.is_linear(n.shown_ty)
        if tr.named:
            return ("linear value" if linear else "value") + " `" + n.display + "`"
        return ("linear temporary" if linear else "temporary") + " of type `" + str(n.shown_ty) + "`"

    def any_closure(self, tr: Tracked, nodes: list[int]) -> bool:
        for k in nodes:
            if tr.nodes[k].in_closure:
                return True
        return False

    def name_of(self, tr: Tracked, k: int) -> str:
        if tr.named:
            return "`" + tr.nodes[k].display + "`"
        return "the temporary"

    def error(self, code: str, tr: Tracked | None, span: Span | None, message: str,
              label: str = "", help: str | None = None, notes: list[str] | None = None,
              always: bool = False, extra: Label | None = None) -> None:
        """Report unless this is a non-reporting fixpoint round.  Join errors
        pass ``always=True`` (see ``run``)."""
        if not self.report and not always:
            return
        if span is None:
            span = fallback_span(self.fn, None)
        local_id = -1
        if tr is not None:
            local_id = tr.local.id
        key = (code, local_id, span)
        if key in self.reported:
            return
        self.reported.add(key)
        if self.cur_block is not None:
            more = iteration_notes(self.unrolled_seen, self.cur_block.iterations, code, span, message)
            if more is None:
                return  # reported for an earlier `comptime for` iteration (D-161)
            if len(more) > 0:
                notes = list(notes or []) + more
        secondary: list[Label] = []
        if tr is not None and tr.local.span is not None:
            if tr.named:
                secondary.append(Label(tr.local.span, "`" + str(tr.local.name) + "` created here"))
            else:
                secondary.append(Label(tr.local.span, "temporary created here"))
        if extra is not None:
            secondary.append(extra)
        if self.cur_block is not None:
            exit_span = self.copy_exit.get(self.cur_block.id)
            if exit_span is not None and exit_span != span:
                secondary.append(Label(exit_span, "the `errdefer` runs at this error exit"))
        self.diags.error(code, message, span, label=label, secondary=secondary, notes=notes, help=help)

    # -- operand / place uses -------------------------------------------------

    def check_available(self, st: FnState, ti: int, path: tuple[int, ...], span: Span | None,
                        verb: str, closure_call: bool = False) -> bool:
        """Every node overlapping ``path`` must be LIVE; else L002.  Returns
        True if the place is usable (or the local is in conflict).  With
        ``closure_call`` the place is a linear closure being called (the
        receiver of a ``callable_once`` call): calling it after it was
        consumed is L009, "linear closure called twice" (decisions D-092)."""
        if st.conflict[ti]:
            return True
        tr = self.tracked[ti]
        eff = tr.effective_path(path)
        row = st.status[ti]
        bad = -1
        for k in tr.overlapping(eff):
            if row[k] != LIVE:
                bad = k
                break
        if bad < 0:
            return True
        k_eff = tr.node_at(eff)
        bad_node = tr.nodes[bad]
        if row[bad] == UNINIT:
            msg = self.describe(tr, k_eff) + " is " + verb + " before it is initialized"
            label = "used here before initialization"
        elif len(bad_node.path) > len(eff):
            msg = self.describe(tr, k_eff) + " is " + verb + " after being partly consumed"
            label = "`" + bad_node.display + "` was consumed earlier" if tr.named else "part of it was consumed earlier"
        else:
            if tr.linear or T.is_linear(tr.nodes[k_eff].ty):
                msg = self.describe(tr, k_eff) + " is " + verb + " after being consumed"
            else:
                msg = self.describe(tr, k_eff) + " is " + verb + " after being moved"
            label = "used here after the move"
        extra = None
        if row[bad] == MOVED:
            extra = self.consumed_label(tr, st, bad)
            if closure_call and len(bad_node.path) <= len(eff):
                self.error("L009", tr, span,
                           "linear closure " + self.name_of(tr, k_eff) + " is called after it was consumed",
                           label="called again here", extra=extra,
                           help="a closure that captures a linear value by move is linear: its call consumes "
                                "it, so it can be called only once (spec 3.3; decisions D-092)")
                return False
        help = None
        moved = st.moved_at[ti][bad] if row[bad] == MOVED else None
        if moved is not None and (moved.start, moved.end) in self.topic_spans:
            # `let a = t |> _.peek()` then `t.redeem()` (D-134).
            what = span_text(moved)
            help = (f"`{what}` was moved into the `_` of a pipeline (the left operand of `|>` is taken by "
                    f"value); to keep using `{what}`, pipe a borrow, `&{what} |> ...`, when the right-hand "
                    "side only reads it (decisions D-133, D-134)")
        if help is None and row[bad] == MOVED and disposable(tr.nodes[k_eff].ty):
            help = (self.name_of(tr, k_eff) + " was consumed (e.g. released by `deinit()`): use it before "
                    "that point, or `clone()` it first")
        # In an unrolled `comptime for` (no back edge) a value consumed by an
        # earlier iteration is L002, not L004; ``error`` names the iteration
        # (D-156, D-161).
        self.error("L002", tr, span, msg, label=label, extra=extra, help=help)
        return False

    def use_operand(self, st: FnState, op: cir.Operand, span: Span | None,
                    closure_call: bool = False) -> bool:
        """Process a by-value use.  Returns True if a tracked, available value
        was used directly (not through a reference).  ``closure_call``: see
        ``check_available``."""
        if isinstance(op, cir.Const):
            return False
        place = op.place
        ty = self.fn.place_type(place)
        copyable = T.is_copyable(ty)
        if isinstance(op, cir.Copy) and not copyable:
            raise ValueError(f"CIR contract violation in {self.fn.name}: copy of non-copyable place "
                             f"{cir.fmt_place(self.fn, place)}: {ty}")
        path, through_deref = place_path(place)
        ti = self.index_of.get(place.local, -1)
        if through_deref:
            if ti >= 0:
                self.check_available(st, ti, path, span, "used")
            if isinstance(op, cir.Move) and not copyable and not (self.raw_assign and in_raw_memory(self.fn, place)):
                self.error("L011", None, span,
                           "cannot move `" + place_name(self.fn, place) + "` out from behind a reference",
                           label="value is behind a reference",
                           help="only whole locals and temporaries can be moved; borrow the value instead")
            return False
        if ti < 0:
            return False
        ok = self.check_available(st, ti, path, span, "used", closure_call)
        if isinstance(op, cir.Move) and not copyable and not st.conflict[ti]:
            tr = self.tracked[ti]
            eff = tr.effective_path(path)
            if eff != path:
                self.check_untracked_move(tr, eff, place, span, "moved")
            self.mark_moved(st, ti, tr.subtree(eff), span)
        return ok and not st.conflict[ti]

    def check_untracked_move(self, tr: Tracked, eff: tuple[int, ...], place: cir.Place,
                             span: Span | None, verb: str) -> None:
        """``place`` is a strict part of the opaque node at ``eff`` (an array
        of more than ``types.MAX_TRACKED_ARRAY_LEN`` non-copyable elements, or
        nesting deeper than ``MAX_NODE_DEPTH``; decisions D-057, D-064).
        Moving it out cannot be tracked: the rest of the node would silently
        count as consumed, so a node holding linear values is D003 (sema
        reports T015 first for array elements)."""
        k = tr.node_at(eff)
        if not T.is_linear(tr.nodes[k].ty):
            return  # affine only: treating the whole node as moved is conservative
        self.error("D003", tr, span,
                   "`" + place_name(self.fn, place) + "` cannot be " + verb + " on its own: the linearity checker "
                   "tracks " + self.name_of(tr, k) + " only as a whole",
                   label="part moved out here",
                   help="the parts of arrays of more than " + str(T.MAX_TRACKED_ARRAY_LEN)
                        + " non-copyable elements and of values nested more than " + str(MAX_NODE_DEPTH)
                        + " levels deep are not tracked one by one (decisions D-057, D-064); move the "
                        "whole value instead")

    def use_borrow(self, st: FnState, place: cir.Place, span: Span | None, verb: str = "borrowed") -> None:
        path, _through_deref = place_path(place)
        ti = self.index_of.get(place.local, -1)
        if ti >= 0:
            self.check_available(st, ti, path, span, verb)

    def use_rvalue(self, st: FnState, rv: cir.Rvalue, span: Span | None) -> None:
        if isinstance(rv, cir.Use):
            self.use_operand(st, rv.operand, span)
        elif isinstance(rv, cir.Ref):
            self.use_borrow(st, rv.place, span)
        elif isinstance(rv, cir.BinOp):
            self.use_operand(st, rv.lhs, span)
            self.use_operand(st, rv.rhs, span)
        elif isinstance(rv, cir.UnOp):
            self.use_operand(st, rv.operand, span)
        elif isinstance(rv, cir.Cast):
            self.use_operand(st, rv.operand, span)
        elif isinstance(rv, cir.MakeStruct) or isinstance(rv, cir.MakeAggregate):
            for f in rv.fields:
                self.use_operand(st, f, span)
        elif isinstance(rv, cir.RepeatArray):
            self.use_operand(st, rv.operand, span)
        elif isinstance(rv, cir.MakeSlice):
            self.use_operand(st, rv.ptr, span)
            self.use_operand(st, rv.start, span)
            self.use_operand(st, rv.len, span)
            if rv.end is not None:
                self.use_operand(st, rv.end, span)
        elif isinstance(rv, cir.RawAddr):
            self.use_borrow(st, rv.place, span)
        elif isinstance(rv, cir.BitCast):
            self.use_operand(st, rv.operand, span)
        elif isinstance(rv, cir.MakeEnum):
            if rv.payload is not None:
                self.use_operand(st, rv.payload, span)
        elif isinstance(rv, cir.Discriminant):
            self.use_borrow(st, rv.place, span, "matched")
        elif isinstance(rv, cir.IndexRef):
            self.use_operand(st, rv.ptr, span)
            self.use_operand(st, rv.index, span)
        elif isinstance(rv, cir.OverflowOp):
            self.use_operand(st, rv.lhs, span)
            self.use_operand(st, rv.rhs, span)
        elif isinstance(rv, cir.TakeElem):
            # The holder still owns the elements not taken yet (D-080).
            self.use_borrow(st, rv.place, span, "used")
            self.use_operand(st, rv.index, span)
        elif isinstance(rv, cir.EnterRecursion):
            pass  # reads no place (D-129)
        elif isinstance(rv, cir.MakeView):
            self.use_operand(st, rv.ref, span)  # the view takes the reference (phase 4h)
        elif isinstance(rv, cir.ViewConst):
            self.use_borrow(st, rv.place, span, "used")  # reads the view's table
        elif isinstance(rv, cir.Upcast):
            self.use_operand(st, rv.operand, span)
        elif isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
            for a in rv.args:
                self.use_operand(st, a, span)  # `mem.leak` consumes its operand (phase 5b)
        else:
            raise TypeError(f"unknown rvalue {rv!r}")

    def assign_place(self, st: FnState, dest: cir.Place, span: Span | None) -> None:
        if in_payload(dest):
            raise ValueError(f"CIR contract violation in {self.fn.name}: assignment into the enum payload "
                             f"{cir.fmt_place(self.fn, dest)}")
        path, through_deref = place_path(dest)
        ti = self.index_of.get(dest.local, -1)
        if through_deref:
            if ti >= 0:
                self.check_available(st, ti, path, span, "used")
            ty = self.fn.place_type(dest)
            if T.is_linear(ty) and not (self.raw_assign and in_raw_memory(self.fn, dest)):
                self.error("L005", None, span,
                           "assignment through a reference overwrites an unconsumed linear value of type `"
                           + str(ty) + "`",
                           label="the old value would be dropped here",
                           help="use a function that swaps or returns the old value instead")
            return
        if ti < 0:
            return
        tr = self.tracked[ti]
        if len(path) == 0 and st.conflict[ti]:
            self.reset(st, ti, LIVE)
            return
        if st.conflict[ti]:
            return
        eff = tr.effective_path(path)
        row = st.status[ti]
        if eff != path:
            self.assign_untracked_part(st, tr, eff, dest, span)
            return
        for k in tr.strict_ancestors(eff):
            if row[k] != LIVE:
                anc = tr.nodes[k]
                if row[k] == UNINIT:
                    msg = "assignment to a part of " + self.describe(tr, k) + " before it is initialized"
                else:
                    msg = "assignment to a part of " + self.describe(tr, k) + " after it was consumed"
                self.error("L002", tr, span, msg, label="`" + anc.display + "` holds no value here"
                           if tr.named else "the value holds nothing here")
                break
        sub = tr.subtree(eff)
        live = self.live_obligations(st, ti, sub)
        if len(live) > 0:
            k = live[0]
            self.error("L005", tr, span,
                       "assignment overwrites " + self.describe(tr, k) + ", which has not been consumed",
                       label="old value would be dropped here",
                       help="consume " + self.name_of(tr, k) + " before assigning a new value")
        self.set_nodes(st, ti, sub, LIVE)

    def assign_untracked_part(self, st: FnState, tr: Tracked, eff: tuple[int, ...], dest: cir.Place,
                              span: Span | None) -> None:
        """Assignment to a strict part of the opaque node at ``eff`` (see
        ``check_untracked_move``).  The node is one status for all its parts,
        so the assignment changes no status: the node and its ancestors must
        hold a value (L002 otherwise: re-initializing one part of a consumed
        value must not revive the rest), and the assigned part, which then
        holds a value, is overwritten (L005 if it is linear; decisions D-064)."""
        row = st.status[tr.index]
        k_eff = tr.node_at(eff)
        chain = list(tr.strict_ancestors(eff))  # (memoized: not changed in place)
        chain.append(k_eff)
        for k in chain:
            if row[k] != LIVE:
                anc = tr.nodes[k]
                if row[k] == UNINIT:
                    msg = "assignment to a part of " + self.describe(tr, k) + " before it is initialized"
                else:
                    msg = "assignment to a part of " + self.describe(tr, k) + " after it was consumed"
                extra = None
                if row[k] == MOVED:
                    extra = self.consumed_label(tr, st, k)
                self.error("L002", tr, span, msg, label="`" + anc.display + "` holds no value here"
                           if tr.named else "the value holds nothing here", extra=extra)
                return
        ty = self.fn.place_type(dest)
        if T.is_linear(ty):
            self.error("L005", tr, span,
                       "assignment overwrites `" + place_name(self.fn, dest) + "`, a linear part of "
                       + self.describe(tr, k_eff) + " that has not been consumed",
                       label="old value would be dropped here",
                       help="consume `" + place_name(self.fn, dest) + "` before assigning a new value")

    # -- instructions -----------------------------------------------------------

    def transfer_inst(self, st: FnState, inst: cir.Inst) -> None:
        span = inst.span
        if isinstance(inst, cir.Assign):
            self.raw_assign = inst.raw  # `p.read()` / `p.write(x)` (D-150)
            self.use_rvalue(st, inst.value, span)
            self.assign_place(st, inst.dest, span)
            self.raw_assign = False
        elif isinstance(inst, cir.Call):
            once = isinstance(inst.func, cir.Function) and inst.func.callable_once
            i = 0
            for a in inst.args:
                self.use_operand(st, a, span, once and i == 0)
                i += 1
            if inst.callee is not None:
                self.use_operand(st, inst.callee, span)  # a `fn` value: a copy (D-090)
            if inst.dest is not None:
                self.assign_place(st, inst.dest, span)
        elif isinstance(inst, cir.StorageLive):
            ti = self.index_of.get(inst.local, -1)
            if ti >= 0:
                tr = self.tracked[ti]
                if not st.conflict[ti]:
                    live = self.live_obligations(st, ti, tr.subtree(()))
                    if len(live) > 0:
                        k = live[0]
                        self.error("L001", tr, span,
                                   self.describe(tr, k) + " is not consumed before its storage is reused",
                                   label="storage reused here")
                self.reset(st, ti, UNINIT)
        elif isinstance(inst, cir.StorageDead):
            ti = self.index_of.get(inst.local, -1)
            if ti >= 0:
                tr = self.tracked[ti]
                if not st.conflict[ti]:
                    live = self.live_obligations(st, ti, tr.subtree(()))
                    if len(live) > 0:
                        self.report_unconsumed(tr, live, span, "goes out of scope here", inst.error_exit)
                self.reset(st, ti, UNINIT)
        elif isinstance(inst, cir.Discard):
            op = inst.operand
            if isinstance(op, cir.Const):
                return
            ty = self.fn.place_type(op.place)
            path, through_deref = place_path(op.place)
            ti = self.index_of.get(op.place.local, -1)
            usable = self.use_operand(st, op, span)
            if usable and T.is_linear(ty) and not through_deref and not inst.errdefer:
                tr = self.tracked[ti]
                k = tr.node_at(tr.effective_path(path))
                help = "linear values must be consumed: pass, return, or destructure " + self.name_of(tr, k)
                if disposable(ty):
                    help = ("linear values must be consumed: release " + self.name_of(tr, k) + " with `deinit()` "
                            "(e.g. `let s = ...` then `s.deinit()`), or pass, return or destructure it")
                if tr.nodes[k].in_closure:
                    help = "a linear closure must be consumed by calling it (decisions D-092)"
                self.error("L006", tr, span, self.describe(tr, k) + " is discarded",
                           label="value discarded here", help=help)
        elif isinstance(inst, cir.Destructure):
            self.check_destructure_contract(inst)
            self.destructure(st, inst.place, span, inst.wild_spans, inst.drain_item)
        elif isinstance(inst, cir.IterEnd):
            # Every element was taken by the loop (D-080).
            if len(inst.place.proj) != 0:
                raise ValueError(f"CIR contract violation in {self.fn.name}: iter_end of a part "
                                 f"{cir.fmt_place(self.fn, inst.place)}")
            ti = self.index_of.get(inst.place.local, -1)
            if ti >= 0 and not st.conflict[ti]:
                tr = self.tracked[ti]
                self.mark_moved(st, ti, tr.subtree(()), span)
        elif isinstance(inst, cir.Forget):
            # A pre-check function (D-148): the receiver of a method call on
            # a type parameter's value may have been consumed or borrowed.
            ti = self.index_of.get(inst.place.local, -1)
            if ti >= 0:
                self.set_conflict(st, ti)
        elif isinstance(inst, cir.ErrDeferBegin):
            self.errdefer_begin(st, inst)
        elif isinstance(inst, cir.ErrDeferEnd):
            pass  # the end of a copy that runs
        else:
            raise TypeError(f"unknown instruction {inst!r}")

    # -- `errdefer` copies (phase 5.1, decisions D-290) ----------------------------

    def errdefer_begin(self, st: FnState, inst: cir.ErrDeferBegin) -> None:
        """Decide one copy of an `errdefer` call from the states of the
        places it names: all live (or none named), it runs and consumes
        them; all consumed (``MOVED`` / ``UNINIT``: moved normally, or into
        a hand-back error), it is disarmed and skipped; a mix -- some named
        places live and some not, or one partly moved -- is L012, and the
        copy is skipped with the named locals in conflict (no follow-up
        errors).  A named local already in conflict (L003 / L004 reported)
        skips the copy silently."""
        any_live = False
        any_dead = False
        conflict = False
        mixed: list[tuple[int, int]] = []  # (tracked index, node) of a part consumed in a mix
        live_names: list[str] = []
        dead_names: list[str] = []
        partial: list[str] = []  # named places consumed in part
        for p in inst.places:
            ti = self.index_of.get(p.local, -1)
            if ti < 0:
                continue
            if st.conflict[ti]:
                conflict = True
                continue
            tr = self.tracked[ti]
            path, through = place_path(p)
            if through:
                continue
            eff = tr.effective_path(path)
            row = st.status[ti]
            anc_live = True
            for k in tr.strict_ancestors(eff):
                if row[k] != LIVE:
                    anc_live = False
            n_live = 0
            n_dead = 0
            dead_node = -1
            for k in tr.subtree(eff):
                if not tr.nodes[k].obligation:
                    continue
                if row[k] == LIVE and anc_live:
                    n_live += 1
                else:
                    n_dead += 1
                    if dead_node < 0:
                        dead_node = k
            name = "`" + tr.nodes[tr.node_at(eff)].display + "`"
            if n_live > 0 and n_dead == 0:
                any_live = True
                live_names.append(name)
            elif n_live == 0:
                any_dead = True
                dead_names.append(name)
                if dead_node >= 0:
                    mixed.append((ti, dead_node))
            else:
                any_live = True
                any_dead = True
                partial.append(name)
                mixed.append((ti, dead_node))
        runs = not conflict and not any_dead
        if any_live and any_dead and not conflict:
            self.report_errdefer_mix(st, inst, live_names, dead_names, partial, mixed)
        if (any_live and any_dead) or conflict:
            for p in inst.places:
                ti = self.index_of.get(p.local, -1)
                if ti >= 0:
                    self.set_conflict(st, ti)
        if self.report:
            self.errdefer_runs[inst.id] = runs
        if not runs:
            st.skipping = inst.id

    def report_errdefer_mix(self, st: FnState, inst: cir.ErrDeferBegin, live_names: list[str],
                            dead_names: list[str], partial: list[str], mixed: list[tuple[int, int]]) -> None:
        """L012 at the error exit: the copy can neither run (a named value
        is consumed already) nor be skipped (another is still live)."""
        if len(dead_names) > 0:
            msg = "`errdefer` names " + ", ".join(dead_names) + ", consumed before this error exit"
            rest = live_names + partial
            if len(rest) == 1:
                msg = msg + ", and " + rest[0] + ", which is not"
            elif len(rest) > 1:
                msg = msg + ", and " + ", ".join(rest) + ", which are not"
        elif len(partial) == 1 and len(live_names) == 0:
            msg = "`errdefer` names " + partial[0] + ", which is consumed only in part before this error exit"
        else:
            msg = ("`errdefer` names " + ", ".join(partial) + ", consumed only in part before this error exit, "
                   "and " + ", ".join(live_names) + ", which is not")
        tr: Tracked | None = None
        extra: Label | None = None
        if len(mixed) > 0:
            tr = self.tracked[mixed[0][0]]
            extra = self.consumed_label(tr, st, mixed[0][1])
        labels: list[Label] = []
        if inst.span is not None:
            labels.append(Label(inst.span, "in this `errdefer`"))
        if extra is not None:
            labels.append(extra)
        if not self.report:
            return
        span = inst.exit_span
        which = -1  # one error per (errdefer, exit)
        if inst.span is not None:
            which = -2 - inst.span.start
        key = ("L012", which, span)
        if key in self.reported:
            return
        self.reported.add(key)
        self.diags.error("L012", msg, span, label="error exit here", secondary=labels,
                         help="an `errdefer` runs or is skipped as a whole: consume the remaining values "
                              "explicitly before this exit, or give each value its own `errdefer` "
                              "(decisions D-290)")

    def finish_errdefers(self) -> None:
        """Delete the disarmed copies and drop every marker (decisions
        D-290), so the later checkers and codegen see plain code.  A copy
        never reached (dead code) is deleted too."""
        finish_errdefers(self.fn, self.errdefer_runs)

    def check_destructure_contract(self, inst: cir.Destructure) -> None:
        """An enum is destructured only as a variant whose payload is
        copyable or absent; a non-copyable payload must be moved out first
        (decisions D-070).  Otherwise a linear payload could vanish."""
        ty = self.fn.place_type(inst.place)
        if in_payload(inst.place):
            raise ValueError(f"CIR contract violation in {self.fn.name}: destructure inside the enum payload "
                             f"{cir.fmt_place(self.fn, inst.place)}")
        if not T.is_enum_like(ty):
            return
        k = inst.variant
        if k < 0 or k >= T.variant_count(ty):
            raise ValueError(f"CIR contract violation in {self.fn.name}: destructure of the enum "
                             f"{cir.fmt_place(self.fn, inst.place)} without a valid variant")
        pt = T.variant_payload(ty, k)
        if pt is not None and not T.is_copyable(pt):
            raise ValueError(f"CIR contract violation in {self.fn.name}: destructure of "
                             f"{cir.fmt_place(self.fn, inst.place)} as `{T.variant_name(ty, k)}`, whose payload "
                             f"`{pt}` is not copyable")

    def destructure(self, st: FnState, place: cir.Place, span: Span | None,
                    wild_spans: dict[int, Span], drain_item: bool = False) -> None:
        path, through_deref = place_path(place)
        ti = self.index_of.get(place.local, -1)
        ty = self.fn.place_type(place)
        if through_deref:
            if ti >= 0:
                self.check_available(st, ti, path, span, "used")
            if not T.is_copyable(ty):
                self.error("L011", None, span,
                           "cannot destructure `" + place_name(self.fn, place) + "` behind a reference",
                           label="value is behind a reference")
            return
        if ti < 0 or st.conflict[ti]:
            return
        tr = self.tracked[ti]
        eff = tr.effective_path(path)
        row = st.status[ti]
        k_eff = tr.node_at(eff)
        ok = True
        for k in tr.strict_ancestors(eff):
            if row[k] != LIVE:
                ok = False
        if row[k_eff] != LIVE:
            ok = False
        if not ok:
            # The struct (or an enclosing one) was already consumed: L002.
            self.check_available(st, ti, eff, span, "destructured")
        elif eff != path:
            self.check_untracked_move(tr, eff, place, span, "destructured")
        else:
            sub = tr.subtree(eff)
            inner: list[int] = []
            for k in sub:
                if k != k_eff:
                    inner.append(k)
            live = self.live_obligations(st, ti, inner)
            # One L006 per `_` that leaves linear parts (at the `_`), and one
            # at the destructuring for any other parts.
            groups: list[int] = []  # field index under `eff`, -1 = no `_` span
            group_live: list[list[int]] = []
            for k in live:
                g = -1
                p = tr.nodes[k].path
                if len(p) > len(eff) and p[len(eff)] in wild_spans:
                    g = p[len(eff)]
                gi = 0
                while gi < len(groups) and groups[gi] != g:
                    gi += 1
                if gi == len(groups):
                    groups.append(g)
                    group_live.append([])
                group_live[gi].append(k)
            gi = 0
            while gi < len(groups):
                at = span
                if groups[gi] >= 0:
                    at = wild_spans[groups[gi]]
                self.report_discarded_fields(tr, group_live[gi], at, drain_item and groups[gi] == 0)
                gi += 1
        self.mark_moved(st, ti, tr.subtree(eff), span)

    def report_discarded_fields(self, tr: Tracked, live: list[int], span: Span | None,
                                loop_var: bool = False) -> None:
        if loop_var:
            # `for _ in d` over linear elements: the `_` is the loop
            # variable, the tuple is the hidden `Item(x, rest)` (D-246).
            ety = tr.nodes[0].shown_ty
            if isinstance(ety, T.TupleType) and len(ety.elems) > 0:
                ety = ety.elems[0]
            self.error("L006", None, span, "the drained element of type `" + str(ety) + "` is linear and is discarded by `_`",
                       label="discarded here", help="bind it to a name and consume it in the loop body")
            return
        names: list[str] = []
        for k in live:
            nm = "of type `" + str(tr.nodes[k].shown_ty) + "`"
            if tr.named:
                nm = "`" + tr.nodes[k].display + "`"
            if nm not in names:
                names.append(nm)
        plural = "s" if len(names) > 1 else ""
        self.error("L006", tr, span,
                   "linear field" + plural + " " + ", ".join(names) + " discarded by `_` in a destructuring pattern",
                   label="discarded here",
                   help="bind the linear field" + plural + " to a name and consume "
                        + ("them" if len(names) > 1 else "it"))

    def report_unconsumed(self, tr: Tracked, live: list[int], span: Span | None, where: str,
                          error_exit: bool = False) -> None:
        notes: list[str] = []
        help: str | None = ("consume " + self.name_of(tr, 0)
                            + " (pass it by value, return it, or destructure it) before this point")
        if disposable(tr.nodes[0].ty) and tr.named:
            # A `String`, a `List`, a `Box` (phase 5e, decisions D-252).
            help = ("release " + self.name_of(tr, 0) + " with `" + tr.nodes[0].display + ".deinit()` (or "
                    "consume it otherwise: pass it by value, return it, or destructure it) before this point")
        if error_exit and tr.named and not tr.nodes[0].in_closure and not tr.local.topic:
            # An error exit (`?`, `return Err(..)`, phase 5.1, D-290).
            cleanup = "`errdefer <a call consuming " + tr.nodes[0].display + ">`"
            if disposable(tr.nodes[0].ty):
                cleanup = "`errdefer " + tr.nodes[0].display + ".deinit()`"
            help = (help + "; to release it only when the function returns an error, write " + cleanup
                    + " after it is created (decisions D-290)")
            if tr.local.held:
                # `take(a, step()?)`: `a` was moved into the pending call's
                # operand before the `?` left; an errdefer naming `a` sees it
                # consumed (disarmed), so this holder is what leaks.
                nm = tr.nodes[0].display
                help = ("`" + nm + "` was already moved into an operand of a call or literal that is still being "
                        "built when this exit leaves, so an `errdefer` naming `" + nm + "` does not release it; "
                        "evaluate the operand that can fail first (`let v = <operand>?`), then pass `" + nm
                        + "` (decisions D-290)")
        if tr.nodes[0].in_closure:
            help = ("call " + self.name_of(tr, 0) + " before this point: a linear closure is consumed by "
                    "its call (decisions D-092)")
        elif tr.local.topic and span is not None and span.file.text[span.start:span.end] == "|>":
            # The hidden local of a pipeline (D-133) ends at its `|>`.
            help = ("the right-hand side of this `|>` must consume `_`: pass it by value (`f(_)`), return it, "
                    "or destructure it (decisions D-133)")
            lhs = span_text(tr.local.span)
            if is_simple_path(lhs):
                # `t |> _.peek()`: `t` was moved into `_` (D-134).
                help = ("the right-hand side of this `|>` must consume `_`: pass it by value (`f(_)`), return it, "
                        f"or destructure it; `{lhs}` was moved into `_`, so to only borrow it pipe a borrow, "
                        f"`&{lhs} |> ...` (decisions D-133, D-134)")
        names: list[str] = []
        for k in live:
            nm = "`" + tr.nodes[k].display + "`"
            if nm not in names:
                names.append(nm)
        root_live = len(names) == 1 and tr.nodes[live[0]].display == tr.nodes[0].display
        if tr.local.note is not None:
            # The hidden holder of a by-value `for` loop (D-080): which
            # elements are left is only known at run time.
            msg = self.describe(tr, 0) + " is not fully consumed on this path"
            notes.append(tr.local.note)
            help = None
        elif root_live:
            # Also a closure whose (hidden) captures are left (D-091).
            msg = self.describe(tr, 0) + " is not consumed on this path"
        else:
            msg = self.describe(tr, 0) + " is not fully consumed on this path"
            notes.append("still holding: " + ", ".join(names))
            if self.any_closure(tr, live):
                help = ("consume " + self.name_of(tr, 0) + " before this point; the linear closures in it are "
                        "consumed by calling them (decisions D-092)")
        label = self.name_of(tr, 0) + " " + where
        self.error("L001", tr, span, msg, label=label, notes=notes, help=help)

    # -- terminators ------------------------------------------------------------

    def transfer_term(self, st: FnState, block: cir.BasicBlock) -> None:
        t = block.term
        if isinstance(t, cir.Goto):
            return
        if isinstance(t, cir.Branch):
            self.use_operand(st, t.cond, t.span)
            return
        if isinstance(t, cir.Return):
            span = t.span
            if span is None:
                span = fallback_span(self.fn, block)
            if t.value is not None:
                self.use_operand(st, t.value, span)
            for tr in self.tracked:
                ti = tr.index
                if st.conflict[ti]:
                    continue
                live = self.live_obligations(st, ti, tr.subtree(()))
                if len(live) > 0:
                    self.report_unconsumed(tr, live, span, "is still live when the function returns")
            return
        if isinstance(t, cir.Unreachable):
            return
        raise TypeError(f"unknown terminator {t!r}")

    def transfer_block(self, block: cir.BasicBlock, st: FnState) -> FnState:
        """Transfer ``block`` on ``st`` in place (the caller owns it: a
        fresh state from ``block_in``, phase 5i) and return it."""
        self.cur_block = block  # its `iterations` name `comptime for` iterations (D-156, D-161)
        for inst in block.insts:
            if st.skipping >= 0:
                # A disarmed `errdefer` copy (D-290): skipped to its end.
                if isinstance(inst, cir.ErrDeferEnd) and inst.id == st.skipping:
                    st.skipping = -1
                continue
            self.transfer_inst(st, inst)
        if st.skipping < 0:
            self.transfer_term(st, block)
        return st

    # -- joins --------------------------------------------------------------------

    def join(self, block: cir.BasicBlock, incoming: list[FnState], back: list[bool]) -> FnState:
        """Join the states on the incoming edges of ``block``.  ``back[i]`` is
        True if edge i is a loop back edge (for the L004 message)."""
        if len(incoming) == 1:
            return incoming[0].copy()
        out = incoming[0].copy()
        for s0 in incoming:
            if s0.skipping != out.skipping:
                out.skipping = -1  # transiently, while a copy's decision settles
        for tr in self.tracked:
            ti = tr.index
            any_conflict = False
            for s in incoming:
                if s.conflict[ti]:
                    any_conflict = True
            if any_conflict:
                self.set_conflict(out, ti)
                continue
            row0 = incoming[0].status[ti]
            mrow0 = incoming[0].moved_at[ti]
            shared = True
            for s in incoming:
                if s.status[ti] is not row0 or s.moved_at[ti] is not mrow0:
                    shared = False
            if shared:
                continue  # every edge brings this very row: `out` keeps it (shared)
            disagree = -1
            merged: list[int] = []
            merged_at: list[Span | None] = []
            k = 0
            while k < len(tr.nodes):
                first = incoming[0].status[ti][k]
                same = True
                any_live = False
                any_dead = False
                moved_at: Span | None = None
                for s in incoming:
                    v = s.status[ti][k]
                    if v != first:
                        same = False
                    if v == LIVE:
                        any_live = True
                    else:
                        any_dead = True
                        if moved_at is None:
                            moved_at = s.moved_at[ti][k]
                if same:
                    merged.append(first)
                else:
                    if tr.nodes[k].obligation and any_live and any_dead and disagree < 0:
                        disagree = k
                    merged.append(MOVED)
                if merged[k] == MOVED:
                    merged_at.append(moved_at)
                else:
                    merged_at.append(None)
                k += 1
            if disagree >= 0:
                self.report_join(block, tr, disagree, incoming, back)
                self.set_conflict(out, ti)
            else:
                out.status[ti] = merged
                out.moved_at[ti] = merged_at
                out.owned[ti] = True
                out.conflict[ti] = False
        return out

    def report_join(self, block: cir.BasicBlock, tr: Tracked, k: int,
                    incoming: list[FnState], back: list[bool]) -> None:
        desc = self.describe(tr, k)
        name = self.name_of(tr, k)
        if block.loop_span is not None:
            entry_live = False
            back_dead = False
            i = 0
            while i < len(incoming):
                v = incoming[i].status[tr.index][k]
                if back[i] and v != LIVE:
                    back_dead = True
                if not back[i] and v == LIVE:
                    entry_live = True
                i += 1
            if entry_live and back_dead and tr.nodes[k].in_closure:
                msg = "loop consumes " + desc + ", which is defined outside the loop, on every iteration"
            elif entry_live and back_dead:
                msg = ("loop consumes " + desc + ", which is defined outside the loop, "
                       "without re-initializing it before the next iteration")
            else:
                msg = desc + " is not in the same state at the start of every loop iteration"
            help = "re-initialize " + name + " before the loop repeats, or consume it after the loop"
            if tr.nodes[k].in_closure:
                help = ("a linear closure can be called only once (decisions D-092): call " + name
                        + " after the loop, or make it inside the loop body")
            self.error("L004", tr, block.loop_span, msg,
                       label="next iteration starts here", help=help, always=True)
            return
        span = block.merge_span
        if span is None:
            span = fallback_span(self.fn, block)
        extra = None
        for st in incoming:
            if st.status[tr.index][k] != LIVE and extra is None:
                extra = self.consumed_label(tr, st, k)
        help = "consume " + name + " on every path, or on none of them"
        if tr.nodes[k].in_closure:
            help = "call " + name + " on every path, or on none of them (decisions D-092)"
        self.error("L003", tr, span, desc + " is consumed on some paths but not on others",
                   label="paths join here", help=help, always=True, extra=extra)

    # -- driver ---------------------------------------------------------------------

    def run(self, check: bool = False) -> None:
        fn = self.fn
        order = reverse_postorder(fn)
        check_terminators(fn, order)
        rpo_index: dict[int, int] = {}
        i = 0
        for b in order:
            rpo_index[b.id] = i
            i += 1
        preds = fn.predecessors()
        init = self.initial_state()
        self.report = False
        outs = self.fixpoint(order, rpo_index, preds, init)
        if check:
            self.check_against_sweep(outs)

        self.report = True
        for b in order:
            self.cur_block = b  # a join error (L003) is the join block's (D-161)
            st_in = self.block_in(b, init, preds, outs, rpo_index)
            self.transfer_block(b, st_in)
        self.finish_errdefers()

    def fixpoint(self, order: list[cir.BasicBlock], rpo_index: dict[int, int],
                 preds: dict[int, list[cir.BasicBlock]], init: FnState) -> dict[int, FnState]:
        """The out-state of every block (worklist, ``RoundQueue``)."""
        outs: dict[int, FnState] = {}
        q = RoundQueue(len(order))
        limit = MAX_ROUNDS * len(order)
        while not q.empty():
            if q.visits >= limit:
                raise RuntimeError(f"linearity dataflow did not converge for {self.fn.name}")
            b = order[q.pop()]
            st_out = self.transfer_block(b, self.block_in(b, init, preds, outs, rpo_index))
            old = outs.get(b.id)
            if old is None or not old.equals(st_out):
                outs[b.id] = st_out
                for s in b.successors:
                    q.push(rpo_index[s.id])
        phases.count("linearity_visits", q.visits)
        phases.count("linearity_blocks", len(order))
        return outs

    def sweep(self, order: list[cir.BasicBlock], rpo_index: dict[int, int],
              preds: dict[int, list[cir.BasicBlock]], init: FnState) -> dict[int, FnState]:
        """The round-robin fixpoint ``fixpoint`` replaced (phase 5i), kept
        for ``CHARMI0_DATAFLOW_CHECK``."""
        outs: dict[int, FnState] = {}
        rounds = 0
        changed = True
        while changed:
            changed = False
            rounds += 1
            if rounds > MAX_ROUNDS:
                raise RuntimeError(f"linearity dataflow did not converge for {self.fn.name}")
            for b in order:
                st_out = self.transfer_block(b, self.block_in(b, init, preds, outs, rpo_index))
                old = outs.get(b.id)
                if old is None or not old.equals(st_out):
                    outs[b.id] = st_out
                    changed = True
        return outs

    def check_against_sweep(self, outs: dict[int, FnState]) -> None:
        """``CHARMI0_DATAFLOW_CHECK``: the sweep, on a checker of its own
        reporting to scratch diagnostics, reaches the same states (moved-at
        spans included)."""
        scratch = Diagnostics()
        scratch.limit_suspended = 1
        other = _FnChecker(self.fn, scratch)
        order = reverse_postorder(self.fn)
        rpo_index: dict[int, int] = {}
        i = 0
        for b in order:
            rpo_index[b.id] = i
            i += 1
        want = other.sweep(order, rpo_index, self.fn.predecessors(), other.initial_state())
        same = len(want) == len(outs)
        for bid in want:
            got = outs.get(bid)
            w = want[bid]
            if got is None or got.status != w.status or got.conflict != w.conflict or got.moved_at != w.moved_at:
                same = False
        if not same:
            raise AssertionError(f"linearity worklist and sweep disagree for {self.fn.name}")

    def block_in(self, b: cir.BasicBlock, init: FnState, preds: dict[int, list[cir.BasicBlock]],
                 outs: dict[int, FnState], rpo_index: dict[int, int]) -> FnState:
        incoming: list[FnState] = []
        back: list[bool] = []
        if b.id == self.fn.entry.id:
            incoming.append(init)
            back.append(False)
        for p in preds[b.id]:
            st = outs.get(p.id)
            if st is None:
                continue
            incoming.append(st)
            back.append(rpo_index[p.id] >= rpo_index[b.id])
        if len(incoming) == 0:
            # Only possible transiently (a block whose predecessors were not
            # visited yet cannot occur in RPO order, but be defensive).
            return init.copy()
        return self.join(b, incoming, back)


def finish_errdefers(fn: cir.Function, runs: dict[int, bool]) -> None:
    """``_FnChecker.finish_errdefers`` given which `errdefer` markers run
    (``runs``, by ``ErrDeferBegin.id``): also how a ``check`` cache hit
    makes the same change (phase 7c, D-446)."""
    for b in fn.blocks:
        has = False
        for inst in b.insts:
            if isinstance(inst, cir.ErrDeferBegin) or isinstance(inst, cir.ErrDeferEnd):
                has = True
        if not has:
            continue
        kept: list[cir.Inst] = []
        for inst in b.insts:
            if isinstance(inst, cir.ErrDeferBegin):
                runs_here = runs.get(inst.id, False)
                if not runs_here and inst.region is not None and inst.after is not None:
                    b.term = cir.Goto(inst.after, inst.span)
                    k = inst.region.id
                    while k < inst.after.id:
                        dead = fn.blocks[k]
                        dead.insts = []
                        dead.term = cir.Unreachable(None)
                        k += 1
                continue
            if isinstance(inst, cir.ErrDeferEnd):
                continue
            kept.append(inst)
        b.insts = kept


def check_function(fn: cir.Function, diags: Diagnostics, check: bool = False) -> list[int]:
    """Check ``fn``; the ids of the `errdefer` markers that run (what
    ``finish_errdefers`` needs to make the checker's change again)."""
    c = _FnChecker(fn, diags)
    c.run(check)
    out: list[int] = []
    for k, v in c.errdefer_runs.items():
        if v:
            out.append(k)
    out.sort()
    return out


def check_cached(fn: cir.Function, diags: Diagnostics, check: bool, cache: object) -> None:
    """``check_function`` through the build cache's ``check`` namespace
    (``checkcache.Session``; None: always checked)."""
    from . import checkcache
    if not isinstance(cache, checkcache.Session):
        check_function(fn, diags, check)
        return
    key = cache.fingerprint("linearity", fn)
    hit = None
    if key is not None:
        hit = cache.lookup(key)
        if hit is not None and checkcache.int_list(hit[1]) and not checkcache.verify_enabled():
            runs: dict[int, bool] = {}
            for k in hit[1]:
                runs[k] = True
            checkcache.replay(diags, hit[0])
            finish_errdefers(fn, runs)
            return
    records = checkcache.begin(diags)
    try:
        ran = check_function(fn, diags, check)
    finally:
        checkcache.end(diags)
    if hit is not None and checkcache.verify_enabled():
        checkcache.verify("linearity", fn, hit, records, ran)
    if key is not None:
        cache.add(key, records, ran)


def check_program(prog: cir.Program, diags: Diagnostics, cache: object = None) -> None:
    # The pre-check functions of `pub` generics first (spec 6.2, decisions
    # D-148): each L-code is one C003 at the definition, anything else is
    # dropped; the errors of their instances cannot hide them.
    check = dataflow_check_enabled()
    for fn in prog.prechecks:
        first = len(diags.items)
        diags.limit_suspended += 1
        diags.precheck_depth += 1
        try:
            check_cached(fn, diags, check, cache)
        finally:
            diags.precheck_depth -= 1
            precheck_errors(diags, first, fn.name, fn.name_span, fn.precheck_params)
            diags.resume_limit()
    for fn in prog.functions:
        first = len(diags.items)
        check_cached(fn, diags, check, cache)
        if len(fn.instance_notes) > 0:
            note_instance_errors(diags, first, fn.instance_notes)  # phase 4b (D-150)
