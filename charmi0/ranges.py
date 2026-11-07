"""Range analysis on CIR and the no-panic arithmetic obligations (spec 5.2,
8.1 step 6; docs/internals.md "CIR checkers"; decisions D-113, D-114,
D-118).

API: ``check_program(prog, diags) -> None``.  For every function it runs an
intraprocedural interval analysis -- forward dataflow over
``Function.reachable_blocks`` to a fixpoint -- and then checks each integer
operation that carries an obligation (a ``cir.OpSite``):

* ``+ - *`` and unary ``-`` (also compound assignments): the exact result
  must lie in the type's bounds (P001);
* ``/ %``: the divisor's interval must exclude 0 (P002) and, for a signed
  type, the dividend's must exclude MIN or the divisor's -1 (P003);
* ``<< >>``: the amount's interval must lie in ``[0, bits)`` (P004).

Each error is reported at the operator (``OpSite.span``) with a help line
and a note giving the intervals.  A proven ``+ - *`` / ``-x`` / shift gets
``Assign.proven`` (codegen: ``nsw`` / ``nuw``, unmasked shifts; D-117).
Operations without a site are compiler-generated and safe by construction:
they are analyzed (and may be marked proven) but never reported.  A block
the analysis finds unreachable (a constant condition, contradicting facts)
carries no obligation: no value ever reaches its operations.

**Domain.**  An interval is a pair ``(lo, hi)`` of Python ints, ``lo <= hi``,
both inclusive; ``EMPTY`` (``lo > hi``) means "no value" (a variant payload
of an enum known to hold another variant: a value there, so an empty meet
on a payload place is no contradiction, D-118).  A *tracked place* is a local
plus field / constant-index / variant projections and dereferences of
references (never of a raw pointer), encoded as ``(local, key)`` with
``key`` a tuple of ints (``proj_code``).  Integer and ``bool`` places hold
their value's interval, an enum place its discriminant's.  A place without
an entry has its type's bounds (``bounds``): ``[MIN, MAX]`` of an integer
type, ``[0, 1]`` for ``bool``, ``[0, variants - 1]`` for an enum, and
``[0, isize.MAX]`` for the ``len`` of a slice (spec 5.2; decisions D-066).

**State.**  ``State.vals`` maps a local to ``{key: interval}``;
``State.preds`` maps a tracked ``bool`` place to a ``Pred``: the extra facts
that hold when the bool is true / false (absolute intervals of other places,
or None when that value is impossible).  A comparison creates one; ``not``,
``and`` / ``or`` (both the non-short-circuit ops and, through the join of
their CFG, the short-circuit ones) combine them; a ``Branch`` assumes the
facts of the edge it takes, and a constant condition makes the other edge
dead.  Assigning a place kills every fact on it and on its parts, in
``vals`` and inside ``preds``.  ``State.same`` groups the places holding
copies of one value (integer copies, discriminant reads, tuple / struct
fields built from places) into classes: a comparison narrows every member.

**Sources** (spec 5.2): literals and constants; type bounds of params,
call results and fields; comparisons in conditions (both operands, both
edges, ``and`` / ``or`` / ``not``); array lengths (constants in CIR) and
slice lengths; ``for`` counters (a ``<`` test in the header); ``min`` /
``max`` / ``clamp`` (lowered to comparisons); ``%`` by a positive constant,
``&`` with a mask, ``>>`` by a constant, widening ``as``; the payload of
``checked_*`` / ``try_from`` (the overflow flag's and the range tests'
facts, then the payload facts of the option).

**Aliasing** (decisions D-113): a ``&mut`` borrow of a place kills its facts
(the borrow checker then forbids every use of the place while the borrow
lives, so nothing is read before the place is killed or reassigned); a
shared borrow keeps them (no interior mutability in v1).  A place behind a
reference changes only through that reference: by an assignment through
it, or through a ``&mut`` reborrow of it (a call's ``&mut`` argument, a
method's receiver), which kill its facts like any place's; reassigning the
reference kills everything behind it (the prefix rule).  A local whose raw
address is taken (``RawAddr``), or any borrowed local of a function that
converts a reference into a raw pointer (``as``, ``.ptr`` of an array
behind a ``&mut``), is never tracked, and in a function that handles raw memory
at all no place behind a reference is: unsafe code may write to them at
any time.

**Iteration.**  Blocks are processed in reverse postorder from a priority
worklist (a loop's blocks come before the code after it).  A block's entry
state is the join of the states on its incoming edges, recomputed when one
changes; a loop header's (the target of a retreating edge) accumulates
instead: the first ``WIDEN_DELAY`` (2) changes that come around a back edge
are plain joins, after that each such change is widened (a bound that grew
jumps to the type bound) and the header's preds are dropped.  A state
entering the loop from outside is joined without widening: it is bounded by
the enclosing loop's header (every cycle has a back edge), and a value the
loop does not change keeps its bounds.  So every chain is finite.  As soon
as a loop is stable (none of its blocks is queued), and before its exit
states reach the code after it, ``narrow_loop`` runs up to
``NARROW_SWEEPS`` descending sweeps over its natural loop (``find_loops``),
narrowing at its headers (a bound still at the type bound takes the
incoming one): so a counter leaves ``while i < 10 { i += 1 }`` as exactly
10, also into the loops after it.  Then one last pass transfers every block
once from its final entry state and reports the errors.  States are pruned
to the successor's live locals (``liveness``) on every edge, so their size
is the number of live narrowed places, not the function's; their per-local
dicts are copy-on-write (``State.owned``).  States sharing an ``anchor``
record what they changed since (``vdirty`` / ``pdirty`` / ``sdirty``), so
joining, widening, narrowing and comparing them visits only that, and
``mentions`` / ``same_index`` let a kill or a prune visit only the preds
and copy links that may mention the local (D-118).  A loop is narrowed only
when a widening moved one of its header's bounds.  The work is the number
of blocks times about the loop nesting depth plus 2, each visit costing
what it changes; there is no path enumeration.
"""

from __future__ import annotations

import heapq

from . import cir
from . import phases
from .linearity import RoundQueue, dataflow_check_enabled
from . import types as T
from .diagnostics import Diagnostics, Span, iteration_notes, note_instance_errors


WIDEN_DELAY = 2  # plain joins at a loop header before widening (spec 5.2)
NARROW_SWEEPS = 2  # descending sweeps over a loop once it is stable
MAX_ELEMS_HULL = 64  # TakeElem: hull of at most this many tracked elements
MAX_CHAIN = 4  # preds applied in a chain by one `assume` (D-113)
MAX_PRED_FACTS = 64  # facts on each side of a Pred (D-118)
REBASE = 32  # dirty entries after which a state takes a new anchor (D-118)

EMPTY = (1, 0)

# The source spellings used in help lines.
WRAP_OF = {"+": "+%", "-": "-%", "*": "*%"}
STEM_OF = {"+": "add", "-": "sub", "*": "mul"}


# ---------------------------------------------------------------------------
# Intervals


def is_empty(iv: tuple[int, int]) -> bool:
    return iv[0] > iv[1]


def join_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """The interval hull (an empty side is ignored)."""
    if is_empty(a):
        return b
    if is_empty(b):
        return a
    lo = a[0]
    if b[0] < lo:
        lo = b[0]
    hi = a[1]
    if b[1] > hi:
        hi = b[1]
    return (lo, hi)


def meet_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """The intersection (EMPTY if disjoint)."""
    lo = a[0]
    if b[0] > lo:
        lo = b[0]
    hi = a[1]
    if b[1] < hi:
        hi = b[1]
    if lo > hi:
        return EMPTY
    return (lo, hi)


def subset_iv(a: tuple[int, int], b: tuple[int, int]) -> bool:
    if is_empty(a):
        return True
    return b[0] <= a[0] and a[1] <= b[1]


def widen_iv(old: tuple[int, int], new: tuple[int, int], bound: tuple[int, int]) -> tuple[int, int]:
    """Standard widening to the type bounds: a bound of ``new`` beyond
    ``old``'s jumps to ``bound``'s."""
    if is_empty(old):
        return new
    if is_empty(new):
        return old
    lo = old[0]
    if new[0] < old[0]:
        lo = bound[0]
    hi = old[1]
    if new[1] > old[1]:
        hi = bound[1]
    return (lo, hi)


def narrow_iv(old: tuple[int, int], new: tuple[int, int], bound: tuple[int, int]) -> tuple[int, int]:
    """Standard narrowing: a bound of ``old`` still at the type bound (it
    was widened) takes ``new``'s."""
    if is_empty(old) or is_empty(new):
        return new
    lo = old[0]
    if old[0] == bound[0]:
        lo = new[0]
    hi = old[1]
    if old[1] == bound[1]:
        hi = new[1]
    if lo > hi:
        return EMPTY
    return (lo, hi)


def add_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    return (a[0] + b[0], a[1] + b[1])


def sub_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    return (a[0] - b[1], a[1] - b[0])


def hull4(p: int, q: int, r: int, s: int) -> tuple[int, int]:
    lo = p
    hi = p
    for v in (q, r, s):
        if v < lo:
            lo = v
        if v > hi:
            hi = v
    return (lo, hi)


def mul_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    return hull4(a[0] * b[0], a[0] * b[1], a[1] * b[0], a[1] * b[1])


def neg_iv(a: tuple[int, int]) -> tuple[int, int]:
    return (-a[1], -a[0])


def trunc_div(a: int, b: int) -> int:
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        return -q
    return q


def div_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """Truncating division by a divisor interval that excludes 0.  The
    quotient is monotone in each operand on such a rectangle, so its
    extremes are at the corners."""
    return hull4(trunc_div(a[0], b[0]), trunc_div(a[0], b[1]), trunc_div(a[1], b[0]), trunc_div(a[1], b[1]))


def rem_iv(a: tuple[int, int], b: tuple[int, int]) -> tuple[int, int]:
    """Truncating remainder by a divisor interval that excludes 0: its sign
    is the dividend's and its magnitude is below the divisor's largest."""
    big = abs(b[0])
    if abs(b[1]) > big:
        big = abs(b[1])
    small = abs(b[0])
    if abs(b[1]) < small:
        small = abs(b[1])
    if a[0] >= 0 and a[1] < small:
        return a
    if a[1] <= 0 and -a[0] < small:
        return a
    lo = 0
    if a[0] < 0:
        lo = a[0]
        if -(big - 1) > lo:
            lo = -(big - 1)
    hi = 0
    if a[1] > 0:
        hi = a[1]
        if big - 1 < hi:
            hi = big - 1
    return (lo, hi)


def bit_width(v: int) -> int:
    """Number of bits of a non-negative int (0 for 0)."""
    n = 0
    while v > 0:
        v = v >> 1
        n += 1
    return n


def and_iv(a: tuple[int, int], b: tuple[int, int], bound: tuple[int, int]) -> tuple[int, int]:
    """``a & b``: a non-negative operand bounds the result (a mask)."""
    if a[0] >= 0 and b[0] >= 0:
        hi = a[1]
        if b[1] < hi:
            hi = b[1]
        return (0, hi)
    if a[0] >= 0:
        return (0, a[1])
    if b[0] >= 0:
        return (0, b[1])
    if a[1] < 0 and b[1] < 0:
        hi = a[1]
        if b[1] < hi:
            hi = b[1]
        return (bound[0], hi)
    return bound


def or_xor_iv(a: tuple[int, int], b: tuple[int, int], is_or: bool, bound: tuple[int, int]) -> tuple[int, int]:
    if a[0] < 0 or b[0] < 0:
        return bound
    top = a[1]
    if b[1] > top:
        top = b[1]
    hi = (1 << bit_width(top)) - 1
    lo = 0
    if is_or:
        lo = a[0]
        if b[0] > lo:
            lo = b[0]
    return (lo, hi)


def shl_iv(a: tuple[int, int], s: tuple[int, int], bound: tuple[int, int]) -> tuple[int, int]:
    """``a << s`` with ``s`` in ``[0, bits)``: exact when it fits the type
    (a signed shift is then a multiplication too), else the type bounds."""
    r = hull4(a[0] << s[0], a[0] << s[1], a[1] << s[0], a[1] << s[1])
    if subset_iv(r, bound):
        return r
    return bound


def shr_iv(a: tuple[int, int], s: tuple[int, int]) -> tuple[int, int]:
    """``a >> s`` with ``s`` in ``[0, bits)``: arithmetic for signed and
    logical for unsigned values, i.e. floor division by ``2^s`` -- Python's
    ``>>``; monotone in both operands."""
    return hull4(a[0] >> s[0], a[0] >> s[1], a[1] >> s[0], a[1] >> s[1])


def fmt_iv(iv: tuple[int, int]) -> str:
    if is_empty(iv):
        return "(no value)"
    return f"[{iv[0]}, {iv[1]}]"


def type_bounds(ty: T.Type) -> tuple[int, int] | None:
    """The interval of every value of ``ty`` (None if not tracked); a
    ``Range(T, lo, hi)`` holds ``[lo, hi - 1]`` (D-120)."""
    if isinstance(ty, T.IntType):
        return (ty.min, ty.max)
    if isinstance(ty, T.RangeType):
        return (ty.lo, ty.hi - 1)
    if isinstance(ty, T.BoolType):
        return (0, 1)
    if T.is_enum_like(ty):
        return (0, T.variant_count(ty) - 1)
    return None


SLICE_LEN = (0, T.ISIZE.max)  # the `len` of a slice (spec 5.2)


# ---------------------------------------------------------------------------
# Places


DEREF_CODE = 3


def field_code(i: int) -> int:
    return 4 * i


def elem_code(i: int) -> int:
    return 4 * i + 1


def variant_code(i: int) -> int:
    return 4 * i + 2


SLICE_LEN_CODE = 4  # field 1 of a slice

# Relational facts (phase 3b, decisions D-121): the key ``okey + (REL_MARK,
# tl) + tkey`` under local ``ol`` is the *difference* ``(tl, tkey) - (ol,
# okey)`` between two tracked places; its interval is an ordinary fact
# (``i < n`` is the difference ``n - i`` in ``[1, ...]``), so joins, widening,
# narrowing and preds treat it like any place.  Assigning or killing either
# place forgets it (``kill_rel_targets`` finds the owners of facts about a
# target through ``FunctionRanges.rel_owners``).
REL_MARK = -1


def rel_split(key: tuple[int, ...]) -> int:
    """The position of ``REL_MARK`` in ``key``, or -1 for a plain place
    (every other code, and a target's local, is non-negative)."""
    if REL_MARK not in key:
        return -1
    return key.index(REL_MARK)


def rel_key(okey: tuple[int, ...], target: tuple[int, tuple[int, ...]]) -> tuple[int, ...]:
    """The key, under the owner's local, of ``target - owner``."""
    return okey + (REL_MARK, target[0]) + target[1]


def rel_target(key: tuple[int, ...]) -> tuple[int, tuple[int, ...]] | None:
    """The target place of a relational key, or None."""
    i = rel_split(key)
    if i < 0:
        return None
    return (key[i + 1], key[i + 2:])


def rel_into(key: tuple[int, ...], local: int, prefix: tuple[int, ...]) -> bool:
    """``key`` is a relational fact about ``(local, prefix)`` or a part of it."""
    t = rel_target(key)
    return t is not None and t[0] == local and has_prefix(t[1], prefix)


def proj_code(p: cir.Projection) -> int:
    """A projection as an int: field i -> 4i, element i -> 4i + 1, variant i
    payload -> 4i + 2, the dereference of a reference -> 3."""
    if isinstance(p, cir.ProjIndex):
        return elem_code(p.index)
    if isinstance(p, cir.ProjVariant):
        return variant_code(p.index)
    if isinstance(p, cir.ProjField):
        return field_code(p.index)
    return DEREF_CODE


def has_prefix(key: tuple[int, ...], prefix: tuple[int, ...]) -> bool:
    return key[:len(prefix)] == prefix


def in_payload(key: tuple[int, ...]) -> bool:
    """The place is (inside) a variant's payload: EMPTY is a value there
    (for a relational fact: its owner is)."""
    for code in key:
        if code == REL_MARK:
            return False
        if code % 4 == 2:
            return True
    return False


def cap_facts(facts: dict | None) -> dict | None:
    """At most ``MAX_PRED_FACTS`` facts (the first ones; D-118)."""
    if facts is None or len(facts) <= MAX_PRED_FACTS:
        return facts
    res: dict = {}
    for place, iv in facts.items():
        if len(res) == MAX_PRED_FACTS:
            break
        res[place] = iv
    return res



def through_union(fn: cir.Function, place: cir.Place) -> bool:
    """``place`` is (inside) a member of an untagged union (phase 6a,
    decisions D-332): the range analysis tracks none, since writing one
    member changes the others."""
    ty = fn.locals[place.local].ty
    for p in place.proj:
        if isinstance(p, cir.ProjDeref):
            if not isinstance(ty, (T.RefType, T.RawPtrType)):
                return False
        if isinstance(p, cir.ProjField) and isinstance(ty, T.StructType) and ty.is_union:
            return True
        ty = cir.projected_type(ty, p)
    return False

class Pred:
    """What a ``bool`` value implies: ``when_true`` / ``when_false`` map
    tracked places ``(local, key)`` to intervals that hold when the bool is
    true / false; None means that value is impossible.  Each side keeps at
    most ``MAX_PRED_FACTS`` facts (dropping a fact only loses precision).
    Immutable: states share them."""

    __slots__ = ("when_true", "when_false")

    def __init__(self, when_true: dict | None, when_false: dict | None):
        self.when_true = cap_facts(when_true)
        self.when_false = cap_facts(when_false)


def preds_equal(a: Pred, b: Pred) -> bool:
    return a.when_true == b.when_true and a.when_false == b.when_false


next_anchor = 0


def fresh_anchor() -> int:
    global next_anchor
    next_anchor += 1
    return next_anchor


class State:
    """The facts at one program point (see the module docstring).  ``same``
    maps a tracked integer place to the root of its class of copies: places
    holding the same value (each was copied from another, and none changed
    since), so a comparison of one of them narrows them all.  A root has no
    entry itself.

    The per-local dicts of ``vals`` are copy-on-write: states share them,
    and ``owned`` lists the locals whose dict only this state holds (it may
    change those in place; ``writable`` copies any other first).  So a copy
    costs one shallow dict copy, not one per local, and a join of two states
    that still share a local's dict keeps it as is (decisions D-113).

    ``anchor`` makes joins cost what changed, not what is live (D-118):
    states with the same anchor descend from one state, and every local
    whose ``vals`` entry (the dict object) differs from that state's is in
    ``vdirty``, every pred key whose entry differs in ``pdirty``, every
    place whose ``same`` entry differs in ``sdirty``.  So two states with
    one anchor hold the very same dict / Pred object / root for every local
    / key / place outside their dirty sets.  Only methods of this class change
    ``vals`` and ``preds`` of a state that may share its anchor; ``rebase``
    gives a state a new anchor of its own."""

    __slots__ = ("vals", "preds", "same", "owned", "anchor", "vdirty", "pdirty", "sdirty")

    def __init__(self) -> None:
        self.vals: dict[int, dict[tuple[int, ...], tuple[int, int]]] = {}
        self.preds: dict[tuple[int, tuple[int, ...]], Pred] = {}
        self.same: dict[tuple[int, tuple[int, ...]], tuple[int, tuple[int, ...]]] = {}
        self.owned: set[int] = set()
        self.anchor = fresh_anchor()
        self.vdirty: set[int] = set()
        self.pdirty: set[tuple[int, tuple[int, ...]]] = set()
        self.sdirty: set[tuple[int, tuple[int, ...]]] = set()

    def copy(self) -> "State":
        out = State()
        out.vals = dict(self.vals)
        out.preds = dict(self.preds)
        out.same = dict(self.same)
        out.anchor = self.anchor
        out.vdirty = set(self.vdirty)
        out.pdirty = set(self.pdirty)
        out.sdirty = set(self.sdirty)
        self.owned = set()  # every dict is shared with the copy now
        return out

    def rebase(self) -> None:
        """A new anchor of this state's own (empty dirty sets)."""
        self.anchor = fresh_anchor()
        self.vdirty = set()
        self.pdirty = set()
        self.sdirty = set()

    def writable(self, local: int) -> dict[tuple[int, ...], tuple[int, int]]:
        """``local``'s dict, which this state may change (created or
        copied first if needed)."""
        self.vdirty.add(local)
        d = self.vals.get(local)
        if d is None:
            d = {}
            self.vals[local] = d
            self.owned.add(local)
        elif local not in self.owned:
            d = dict(d)
            self.vals[local] = d
            self.owned.add(local)
        return d

    def drop(self, local: int) -> None:
        """``local`` has no facts any more."""
        if local in self.vals:
            del self.vals[local]
            self.owned.discard(local)
            self.vdirty.add(local)

    def put_pred(self, k: tuple[int, tuple[int, ...]], p: Pred) -> None:
        self.preds[k] = p
        self.pdirty.add(k)

    def drop_pred(self, k: tuple[int, tuple[int, ...]]) -> None:
        if k in self.preds:
            del self.preds[k]
            self.pdirty.add(k)


def same_state(a: State | None, b: State | None) -> bool:
    """Equal states, None (unreachable) included."""
    if a is None or b is None:
        return a is None and b is None
    return a is b or states_equal(a, b)


def pred_entries_equal(p: Pred | None, q: Pred | None) -> bool:
    if p is None or q is None:
        return p is None and q is None
    return p is q or preds_equal(p, q)


def states_equal(a: State, b: State) -> bool:
    if a.anchor == b.anchor:
        # Only the dirty entries can differ (``State``).
        for k in a.sdirty:
            if a.same.get(k) != b.same.get(k):
                return False
        for k in b.sdirty:
            if a.same.get(k) != b.same.get(k):
                return False
        for local in a.vdirty:
            if a.vals.get(local) != b.vals.get(local):
                return False
        for local in b.vdirty:
            if a.vals.get(local) != b.vals.get(local):
                return False
        for k in a.pdirty:
            if not pred_entries_equal(a.preds.get(k), b.preds.get(k)):
                return False
        for k in b.pdirty:
            if not pred_entries_equal(a.preds.get(k), b.preds.get(k)):
                return False
        return True
    if a.same != b.same:
        return False
    if a.vals != b.vals:
        return False
    if len(a.preds) != len(b.preds):
        return False
    for k, p in a.preds.items():
        q = b.preds.get(k)
        if q is None or not preds_equal(p, q):
            return False
    return True


def union(a: set, b: set) -> set:
    out = set(a)
    for x in b:
        out.add(x)
    return out


# ---------------------------------------------------------------------------
# Liveness (pruning the states)


def operand_local(op: cir.Operand) -> int:
    if isinstance(op, cir.Const):
        return -1
    return op.place.local


def rvalue_uses(rv: cir.Rvalue, out: list[int]) -> None:
    if isinstance(rv, cir.Use):
        out.append(operand_local(rv.operand))
    elif isinstance(rv, (cir.Ref, cir.RawAddr, cir.Discriminant)):
        out.append(rv.place.local)
    elif isinstance(rv, (cir.BinOp, cir.OverflowOp)):
        out.append(operand_local(rv.lhs))
        out.append(operand_local(rv.rhs))
    elif isinstance(rv, (cir.UnOp, cir.Cast, cir.BitCast, cir.RepeatArray)):
        out.append(operand_local(rv.operand))
    elif isinstance(rv, (cir.MakeStruct, cir.MakeAggregate)):
        for f in rv.fields:
            out.append(operand_local(f))
    elif isinstance(rv, cir.MakeSlice):
        out.append(operand_local(rv.ptr))
        out.append(operand_local(rv.start))
        out.append(operand_local(rv.len))
        if rv.end is not None:
            out.append(operand_local(rv.end))
    elif isinstance(rv, cir.MakeEnum):
        if rv.payload is not None:
            out.append(operand_local(rv.payload))
    elif isinstance(rv, cir.IndexRef):
        out.append(operand_local(rv.ptr))
        out.append(operand_local(rv.index))
    elif isinstance(rv, cir.TakeElem):
        out.append(rv.place.local)
        out.append(operand_local(rv.index))
    elif isinstance(rv, cir.MakeView):
        out.append(operand_local(rv.ref))  # phase 4h (D-203)
    elif isinstance(rv, cir.ViewConst):
        out.append(rv.place.local)
    elif isinstance(rv, cir.Upcast):
        out.append(operand_local(rv.operand))
    elif isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
        for a in rv.args:
            out.append(operand_local(a))


def inst_uses_defs(inst: cir.Inst, uses: list[int]) -> int:
    """Append the locals ``inst`` reads to ``uses``; return the local it
    redefines as a whole (or ends: StorageLive / StorageDead), else -1."""
    if isinstance(inst, cir.Assign):
        rvalue_uses(inst.value, uses)
        d = inst.dest
        if len(d.proj) == 0:
            return d.local
        uses.append(d.local)  # a partial update keeps the rest of the local
        return -1
    if isinstance(inst, cir.Call):
        for a in inst.args:
            uses.append(operand_local(a))
        if inst.callee is not None:
            uses.append(operand_local(inst.callee))
        if inst.dest is not None:
            if len(inst.dest.proj) == 0:
                return inst.dest.local
            uses.append(inst.dest.local)
        return -1
    if isinstance(inst, cir.StorageLive) or isinstance(inst, cir.StorageDead):
        return inst.local
    if isinstance(inst, cir.Discard):
        uses.append(operand_local(inst.operand))
        return -1
    if isinstance(inst, cir.Destructure) or isinstance(inst, cir.IterEnd):
        uses.append(inst.place.local)
        return -1
    return -1


def rvalue_places(rv: cir.Rvalue, out: list[cir.Place]) -> None:
    """The places an rvalue reads (through its operands)."""
    ops: list[cir.Operand] = []
    if isinstance(rv, cir.Use):
        ops.append(rv.operand)
    elif isinstance(rv, (cir.Ref, cir.RawAddr, cir.Discriminant, cir.TakeElem, cir.ViewConst)):
        out.append(rv.place)
    elif isinstance(rv, cir.MakeView):
        ops.append(rv.ref)
    elif isinstance(rv, cir.Upcast):
        ops.append(rv.operand)
    elif isinstance(rv, (cir.Intrinsic, cir.VectorOp)):
        for a in rv.args:
            ops.append(a)
    elif isinstance(rv, (cir.BinOp, cir.OverflowOp)):
        ops.append(rv.lhs)
        ops.append(rv.rhs)
    elif isinstance(rv, (cir.UnOp, cir.Cast, cir.BitCast, cir.RepeatArray)):
        ops.append(rv.operand)
    elif isinstance(rv, (cir.MakeStruct, cir.MakeAggregate)):
        for f in rv.fields:
            ops.append(f)
    elif isinstance(rv, cir.MakeEnum) and rv.payload is not None:
        ops.append(rv.payload)
    for op in ops:
        if not isinstance(op, cir.Const):
            out.append(op.place)


def term_uses(t: cir.Terminator | None, uses: list[int]) -> None:
    if isinstance(t, cir.Branch):
        uses.append(operand_local(t.cond))
    elif isinstance(t, cir.Return) and t.value is not None:
        uses.append(operand_local(t.value))


def block_locals(b: cir.BasicBlock) -> int:
    """Every local the block's instructions and terminator mention, as a
    bit set."""
    out = 0
    for inst in b.insts:
        uses: list[int] = []
        d = inst_uses_defs(inst, uses)
        if d >= 0:
            out |= 1 << d
        for u in uses:
            if u >= 0:
                out |= 1 << u
    tu: list[int] = []
    term_uses(b.term, tu)
    for u in tu:
        if u >= 0:
            out |= 1 << u
    return out


def bits_of(v: int) -> list[int]:
    """The members of a non-negative bit set, lowest first."""
    out: list[int] = []
    while v != 0:
        low = v & -v
        out.append(low.bit_length() - 1)
        v = v ^ low
    return out


def liveness(blocks: list[cir.BasicBlock]) -> dict[int, int]:
    """Live-in locals of every block, as bit sets (``1 << local``)."""
    gen: dict[int, int] = {}
    kill: dict[int, int] = {}
    for b in blocks:
        g = 0
        k = 0
        for inst in b.insts:
            uses: list[int] = []
            d = inst_uses_defs(inst, uses)
            for u in uses:
                if u >= 0 and not (k >> u) & 1:
                    g |= 1 << u
            if d >= 0:
                k |= 1 << d
        tu: list[int] = []
        term_uses(b.term, tu)
        for u in tu:
            if u >= 0 and not (k >> u) & 1:
                g |= 1 << u
        gen[b.id] = g
        kill[b.id] = k
    live_in: dict[int, int] = {}
    for b in blocks:
        live_in[b.id] = gen[b.id]
    # A worklist in reverse RPO (successors mostly first) that queues a
    # block's predecessors when its live-in set changes (phase 5i, D-283).
    n = len(blocks)
    index: dict[int, int] = {}
    k = 0
    while k < n:
        index[blocks[n - 1 - k].id] = k
        k += 1
    preds: dict[int, list[int]] = {}
    for b in blocks:
        preds[b.id] = []
    for b in blocks:
        for s in b.successors:
            if s.id in preds:
                preds[s.id].append(index[b.id])
    q = RoundQueue(n)
    limit = MAX_LIVENESS_ROUNDS * n
    while not q.empty():
        if q.visits >= limit:
            raise RuntimeError("range liveness analysis did not converge")
        b = blocks[n - 1 - q.pop()]
        out = 0
        for s in b.successors:
            out |= live_in.get(s.id, 0)
        new = gen[b.id] | (out & ~kill[b.id])
        if new != live_in[b.id]:
            live_in[b.id] = new
            for j in preds[b.id]:
                q.push(j)
    phases.count("ranges_live_visits", q.visits)
    phases.count("ranges_live_blocks", n)
    if dataflow_check_enabled() and liveness_sweep(blocks, gen, kill) != live_in:
        raise AssertionError("range liveness worklist and sweep disagree")
    return live_in


def liveness_sweep(blocks: list[cir.BasicBlock], gen: dict[int, int], kill: dict[int, int]) -> dict[int, int]:
    """The round-robin sweep ``liveness`` replaced, kept for
    ``CHARMI0_DATAFLOW_CHECK`` (phase 5i)."""
    live_in: dict[int, int] = {}
    for b in blocks:
        live_in[b.id] = gen[b.id]
    order = list(reversed(blocks))  # successors (mostly) first
    changed = True
    while changed:
        changed = False
        for b in order:
            out = 0
            for s in b.successors:
                out |= live_in.get(s.id, 0)
            new = gen[b.id] | (out & ~kill[b.id])
            if new != live_in[b.id]:
                live_in[b.id] = new
                changed = True
    return live_in


# Safety net of the liveness worklist (the lattice has finite height).
MAX_LIVENESS_ROUNDS = 10000


# ---------------------------------------------------------------------------
# The checker


def check_cached(fn: cir.Function, diags: Diagnostics, cache: object) -> None:
    """``FunctionRanges(fn, diags).run()`` through the build cache's
    ``check`` namespace (``checkcache.Session``; None: always checked).  An
    entry is the reports and which ``Assign``s end ``proven``."""
    from . import checkcache
    if not isinstance(cache, checkcache.Session):
        FunctionRanges(fn, diags).run()
        return
    key = cache.fingerprint("ranges", fn)
    hit = None
    if key is not None:
        hit = cache.lookup(key)
        if hit is not None and checkcache.proven_fits(fn, hit[1]) and not checkcache.verify_enabled():
            checkcache.replay(diags, hit[0])
            checkcache.set_proven(fn, hit[1])
            return
    records = checkcache.begin(diags)
    try:
        FunctionRanges(fn, diags).run()
    finally:
        checkcache.end(diags)
    proven = checkcache.proven_of(fn)
    if hit is not None and checkcache.verify_enabled():
        checkcache.verify("ranges", fn, hit, records, proven)
    if key is not None:
        cache.add(key, records, proven)


def check_program(prog: cir.Program, diags: Diagnostics, cache: object = None) -> None:
    # Range obligations hold per instance (phase 4b, decisions D-150); the
    # pre-check functions of `pub` generics (``prog.prechecks``) are not
    # range-checked (spec 6.2: the pre-check is about linearity only).
    for fn in prog.functions:
        first = len(diags.items)
        check_cached(fn, diags, cache)
        if len(fn.instance_notes) > 0:
            note_instance_errors(diags, first, fn.instance_notes)


class FunctionRanges:
    def __init__(self, fn: cir.Function, diags: Diagnostics):
        self.fn = fn
        self.diags = diags
        self.bounds_cache: dict[tuple[int, tuple[int, ...]], tuple[int, int] | None] = {}
        self.escaped: set[int] = set()
        # Places behind references are tracked unless the function handles
        # raw memory (``scan_memory``).
        self.track_derefs = True
        # A temporary holding a `&mut` borrow -> the places it borrows.
        self.ref_origin: dict[int, list[cir.Place]] = {}
        self.reported: set[tuple[str, Span]] = set()
        # A temporary assigned `&mut *s` of a slice `s` -> `s` (a `[]mut`
        # base of `s[a..b]` reborrowed once: same length; phase 5b review).
        self.reborrowed: dict[int, cir.Place] = {}
        for b in fn.blocks:
            for inst in b.insts:
                if not isinstance(inst, cir.Assign) or len(inst.dest.proj) != 0:
                    continue
                if fn.locals[inst.dest.local].kind != "temp":
                    continue
                rv = inst.value
                if isinstance(rv, cir.Ref) and len(rv.place.proj) > 0 and isinstance(rv.place.proj[-1], cir.ProjDeref):
                    src = cir.Place(rv.place.local, rv.place.proj[:-1])
                    if isinstance(fn.place_type(src), T.SliceType):
                        if inst.dest.local in self.reborrowed:
                            self.reborrowed[inst.dest.local] = cir.Place(-1)
                        else:
                            self.reborrowed[inst.dest.local] = src
        self.cur_block: cir.BasicBlock | None = None  # the block of the check pass (D-161)
        self.unrolled_seen: set[tuple] = set()  # errors of unrolled iterations, once each (D-161)
        self.checking = False
        self.flows = 0  # blocks transferred before the check pass (the work)
        # The check results of each block's latest transfer (phase 5i,
        # decisions D-288): ``("proven", inst, value)`` and the arguments of
        # ``report`` / ``report_at``, applied in reverse postorder after the
        # fixpoint (``apply_checks``), and the entry state that transfer
        # started from (``checked_from``).  ``buf`` is the list of the
        # transfer in progress (None outside one: applied at once).
        self.pending: dict[int, list[tuple]] = {}
        self.checked_from: dict[int, State] = {}
        self.buf: list[tuple] | None = None
        # local -> the pred keys whose pred (in some state) has that local as
        # its key's or one of its facts' local: so killing or pruning a local
        # visits the preds that may mention it, not every live pred (D-118).
        self.mentions: dict[int, set[tuple[int, tuple[int, ...]]]] = {}
        # local -> the places whose ``same`` link (in some state) has that
        # local on either side (D-118).
        self.same_index: dict[int, set[tuple[int, tuple[int, ...]]]] = {}
        # target local -> the locals owning a relational fact about it (in
        # some state; D-121), and every local that owned one.
        self.rel_owners: dict[int, set[int]] = {}
        self.rel_holders: set[int] = set()

    def mention(self, local: int, k: tuple[int, tuple[int, ...]]) -> None:
        s = self.mentions.get(local)
        if s is None:
            s = set()
            self.mentions[local] = s
        s.add(k)

    def index_pred(self, k: tuple[int, tuple[int, ...]], p: Pred) -> None:
        """Record the locals a new pred stored under ``k`` mentions (both
        places of a relational fact)."""
        self.mention(k[0], k)
        if p.when_true is not None:
            for place in p.when_true:
                self.mention(place[0], k)
                t = rel_target(place[1])
                if t is not None:
                    self.mention(t[0], k)
        if p.when_false is not None:
            for place in p.when_false:
                self.mention(place[0], k)
                t = rel_target(place[1])
                if t is not None:
                    self.mention(t[0], k)

    def note_rel(self, owner: int, key: tuple[int, ...]) -> None:
        t = rel_target(key)
        if t is None:
            return
        self.rel_holders.add(owner)
        s = self.rel_owners.get(t[0])
        if s is None:
            s = set()
            self.rel_owners[t[0]] = s
        s.add(owner)

    def other_member(self, st: State, p: tuple[int, tuple[int, ...]], local: int, prefix: tuple[int, ...],
                     live: int, use_live: bool) -> tuple[int, tuple[int, ...]] | None:
        """A member of ``p``'s class of copies that stays: not ``(local,
        prefix)`` or a part of it, and (``use_live``) live."""
        for q in self.class_of(st, p):
            if q == p:
                continue
            if q[0] == local and has_prefix(q[1], prefix):
                continue
            if use_live and not (live >> q[0]) & 1:
                continue
            return q
        return None

    def rehome_rels(self, st: State, local: int, prefix: tuple[int, ...], live: int, use_live: bool) -> None:
        """``(local, prefix)`` and its parts are about to lose their facts
        (reassigned, or dead): the relational facts about them move to a
        copy of the same value that stays (a member of the class in
        ``State.same``), so ``let n = xs.len; if i < n { xs[i] }`` keeps
        ``i < xs.len`` once ``n`` is dead (D-121)."""
        if len(st.same) == 0 or (local not in self.rel_holders and local not in self.rel_owners):
            return
        moves: list = []
        d = st.vals.get(local)
        if d is not None:
            for key, iv in d.items():
                i = rel_split(key)
                if i < 0 or not has_prefix(key, prefix):
                    continue
                t = rel_target(key)
                if t is None or (t[0] == local and has_prefix(t[1], prefix)):
                    continue
                m = self.other_member(st, (local, key[:i]), local, prefix, live, use_live)
                if m is not None and m != t:
                    moves.append((m[0], rel_key(m[1], t), iv))
        owners = self.rel_owners.get(local)
        if owners is not None:
            for o in owners:
                if o == local:
                    continue
                ov = st.vals.get(o)
                if ov is None:
                    continue
                for key, iv in ov.items():
                    t = rel_target(key)
                    if t is None or t[0] != local or not has_prefix(t[1], prefix):
                        continue
                    okey = key[:rel_split(key)]
                    m = self.other_member(st, t, local, prefix, live, use_live)
                    if m is not None and m != (o, okey):
                        moves.append((o, rel_key(okey, m), iv))
        for mv in moves:
            cur = self.lookup(st, mv[0], mv[1])
            if cur is not None:
                self.set_val(st, mv[0], mv[1], meet_iv(cur, mv[2]))

    def kill_rel_targets(self, st: State, local: int, key: tuple[int, ...]) -> None:
        """Forget the relational facts about ``(local, key)`` and its parts
        that other places own (D-121)."""
        owners = self.rel_owners.get(local)
        if owners is None:
            return
        for o in owners:
            d = st.vals.get(o)
            if d is None:
                continue
            gone: list[tuple[int, ...]] = []
            for k in d:
                if rel_into(k, local, key):
                    gone.append(k)
            if len(gone) == 0:
                continue
            if len(gone) == len(d):
                st.drop(o)
                continue
            w = st.writable(o)
            for k in gone:
                del w[k]

    def preds_mentioning(self, st: State, local: int) -> list[tuple[int, tuple[int, ...]]]:
        """The keys of ``st``'s preds that may mention ``local`` (``mentions``),
        visiting the smaller of the two sets."""
        out: list[tuple[int, tuple[int, ...]]] = []
        ks = self.mentions.get(local)
        if ks is None or len(st.preds) == 0:
            return out
        if len(ks) <= len(st.preds):
            for k in ks:
                if k in st.preds:
                    out.append(k)
        else:
            for k in st.preds:
                if k in ks:
                    out.append(k)
        return out

    def store_pred(self, st: State, k: tuple[int, tuple[int, ...]], p: Pred) -> None:
        self.index_pred(k, p)
        st.put_pred(k, p)

    def link_same(self, st: State, k: tuple[int, tuple[int, ...]], root: tuple[int, tuple[int, ...]]) -> None:
        """``k`` joins the class of ``root`` (``State.same``)."""
        st.same[k] = root
        st.sdirty.add(k)
        for local in (k[0], root[0]):
            s = self.same_index.get(local)
            if s is None:
                s = set()
                self.same_index[local] = s
            s.add(k)

    def links_mentioning(self, st: State, local: int) -> list[tuple[int, tuple[int, ...]]]:
        """The places of ``st.same`` whose link may mention ``local``
        (``same_index``), visiting the smaller of the two sets."""
        out: list[tuple[int, tuple[int, ...]]] = []
        ks = self.same_index.get(local)
        if ks is None or len(st.same) == 0:
            return out
        if len(ks) <= len(st.same):
            for k in ks:
                if k in st.same:
                    out.append(k)
        else:
            for k in st.same:
                if k in ks:
                    out.append(k)
        return out

    def cut_same(self, st: State, affected: list[int], local: int, key: tuple[int, ...], live: int) -> None:
        """Remove from ``State.same`` the places that are gone (``same_gone``:
        ``(local, key)`` and its parts, or with ``local`` -1 the locals not in
        ``live``), all of them on the ``affected`` locals.  The other copies
        of a value stay linked: a class whose root is gone takes its first
        remaining member as the new root.  Only the links that may mention an
        affected local are visited (``same_index``)."""
        cands: list[tuple[int, tuple[int, ...]]] = []
        seen: set[tuple[int, tuple[int, ...]]] = set()
        for a in affected:
            for k in self.links_mentioning(st, a):
                if k not in seen:
                    seen.add(k)
                    cands.append(k)
        if len(cands) == 0:
            return
        cands.sort()
        reroot: dict = {}
        for k in cands:
            v = st.same[k]
            if same_gone(k, local, key, live):
                del st.same[k]
                st.sdirty.add(k)
                continue
            if same_gone(v, local, key, live):
                r = reroot.get(v)
                if r is None:
                    reroot[v] = k  # k is the class's root now
                    del st.same[k]
                    st.sdirty.add(k)
                else:
                    self.link_same(st, k, r)

    # -- setup ---------------------------------------------------------------

    def scan_memory(self, blocks: list[cir.BasicBlock]) -> None:
        """Find what unsafe code may write behind the analysis' back (D-113):
        a local whose raw address is taken (``RawAddr``) and, in a function
        converting a reference into a raw pointer (``as``, or ``.ptr`` of an
        array behind a ``&mut``), every borrowed local are never tracked; in a function that takes a raw address, converts a
        reference or bit pattern into a raw pointer, or reads or writes
        through a raw pointer, no place behind a reference is tracked.  Also
        records which places each `&mut` temporary borrows (a call that
        receives it may change them)."""
        ref_bases: set[int] = set()
        ref_to_raw = False
        for b in blocks:
            for inst in b.insts:
                if isinstance(inst, cir.Assign):
                    if self.raw_deref(inst.dest):
                        self.track_derefs = False
                    rv = inst.value
                    if isinstance(rv, cir.RawAddr):
                        self.escaped.add(rv.place.local)
                        self.track_derefs = False
                        if self.through_mut_ref(rv.place):
                            # `r.ptr` of a `&mut [N]T`: a raw pointer into
                            # whatever local `r` borrows, like `r as *mut T`.
                            # (Through a shared reference -- a string
                            # literal's `.ptr` -- writing is never allowed:
                            # no interior mutability.)
                            ref_to_raw = True
                    elif isinstance(rv, cir.Ref):
                        ref_bases.add(rv.place.local)
                        if rv.mut and len(inst.dest.proj) == 0:
                            origins = self.ref_origin.get(inst.dest.local)
                            if origins is None:
                                origins = []
                                self.ref_origin[inst.dest.local] = origins
                            origins.append(rv.place)
                    elif isinstance(rv, cir.Cast):
                        if isinstance(rv.from_ty, T.RefType) and isinstance(rv.to_ty, T.RawPtrType):
                            ref_to_raw = True
                            self.track_derefs = False
                    elif isinstance(rv, cir.BitCast):
                        self.track_derefs = False
                    uses: list[cir.Place] = []
                    rvalue_places(rv, uses)
                    for pl in uses:
                        if self.raw_deref(pl):
                            self.track_derefs = False
                elif isinstance(inst, cir.Call):
                    for a in inst.args:
                        if not isinstance(a, cir.Const) and self.raw_deref(a.place):
                            self.track_derefs = False
        if ref_to_raw:
            for lid in ref_bases:
                self.escaped.add(lid)

    def through_mut_ref(self, place: cir.Place) -> bool:
        """``place`` goes through a dereference of a ``&mut`` reference."""
        if not place.has_deref:
            return False
        ty = self.fn.locals[place.local].ty
        for p in place.proj:
            if isinstance(p, cir.ProjDeref) and isinstance(ty, T.RefType) and ty.mut:
                return True
            ty = cir.projected_type(ty, p)
        return False

    def raw_deref(self, place: cir.Place) -> bool:
        """``place`` goes through a raw pointer (``*p`` with ``p: *T``)."""
        if not place.has_deref:
            return False
        ty = self.fn.locals[place.local].ty
        for p in place.proj:
            if isinstance(p, cir.ProjDeref) and isinstance(ty, T.RawPtrType):
                return True
            ty = cir.projected_type(ty, p)
        return False

    def key_of(self, place: cir.Place) -> tuple[int, ...] | None:
        """The key of a tracked place: None behind a raw pointer, and behind
        any reference when ``track_derefs`` is off."""
        proj = place.proj
        if len(proj) == 0:
            return ()
        if through_union(self.fn, place):
            return None  # every union member is the same memory (phase 6a, D-332)
        out: list[int] = []
        deref = False
        for p in proj:
            if isinstance(p, cir.ProjField):
                out.append(4 * p.index)
            elif isinstance(p, cir.ProjDeref):
                deref = True
                break
            else:
                out.append(proj_code(p))
        if not deref:
            return tuple(out)
        if not self.track_derefs:
            return None
        out = []
        ty = self.fn.locals[place.local].ty
        for p in place.proj:
            if isinstance(p, cir.ProjDeref) and not isinstance(ty, T.RefType):
                return None
            out.append(proj_code(p))
            ty = cir.projected_type(ty, p)
        return tuple(out)

    def run(self) -> None:
        fn = self.fn
        blocks = fn.reachable_blocks
        if len(blocks) == 0:
            return
        self.scan_memory(blocks)
        rpo = reverse_postorder(fn.entry)
        self.rpo = rpo
        self.index: dict[int, int] = {}
        i = 0
        while i < len(rpo):
            self.index[rpo[i].id] = i
            i += 1
        index = self.index
        # Distinct predecessors; a loop header is the target of a retreating
        # edge (every cycle has one).
        self.preds: dict[int, list[cir.BasicBlock]] = {}
        for b in rpo:
            self.preds[b.id] = []
        self.headers: set[int] = set()
        latches: dict[int, list[cir.BasicBlock]] = {}
        for b in rpo:
            for s in b.successors:
                ps = self.preds[s.id]
                if len(ps) == 0 or ps[len(ps) - 1].id != b.id:
                    ps.append(b)
                if index[s.id] <= index[b.id]:
                    self.headers.add(s.id)
                    if s.id not in latches:
                        latches[s.id] = []
                    latches[s.id].append(b)
        self.find_loops(latches)
        self.live_in = liveness(rpo)
        # The locals that may have facts on leaving a block but are dead at
        # the entry of a successor (``prune``).
        self.dying: dict[tuple[int, int], list[int]] = {}
        for b in rpo:
            seen = self.live_in[b.id] | block_locals(b)
            for s in b.successors:
                gone = seen & ~self.live_in.get(s.id, 0)
                if gone != 0:
                    self.dying[(b.id, s.id)] = bits_of(gone)
        self.in_states: dict[int, State | None] = {}
        self.updates: dict[int, int] = {}
        for b in rpo:
            self.in_states[b.id] = None
            self.updates[b.id] = 0
        self.edge_out: dict[tuple[int, int], State] = {}
        self.visited: set[int] = set()
        self.heap: list[int] = []
        self.queued: set[int] = set()
        self.push(fn.entry.id)
        # Ascending phase: a worklist in reverse postorder (a loop's blocks
        # come before the code after it, so it settles first).  A loop none
        # of whose blocks can change any more (each is before the next block
        # to process) is narrowed right away, before its exit states reach
        # the code after it (``narrow_loop``).
        dirty: list[int] = []
        # The headers whose state a widening jumped (or a narrowing sweep
        # of an inner loop joined into): only their loops are narrowed; any
        # other loop's states are its least fixpoint already (D-118).
        self.need_narrow: set[int] = set()
        self.jumped = False
        # Every transfer of the fixpoint checks the obligations, into the
        # block's ``pending`` list: a block's last transfer starts from its
        # final entry state, so its list is what a separate check pass from
        # that state would do (D-288).
        self.checking = True
        while True:
            nxt = len(rpo)
            if len(self.heap) > 0:
                nxt = self.heap[0]
            ready: list[int] = []
            for h in dirty:
                if self.loop_last[h] < nxt:
                    ready.append(h)
            if len(ready) > 0:
                h = self.innermost(ready)
                dirty.remove(h)
                if h in self.need_narrow:
                    self.need_narrow.discard(h)
                    self.narrow_loop(h)
                continue
            if len(self.heap) == 0:
                break
            b = rpo[heapq.heappop(self.heap)]
            self.queued.discard(b.id)
            if self.visit(b):
                for h in self.containing[b.id]:
                    if h not in dirty:
                        dirty.append(h)
        # Check: every block once, from its final entry state -- the
        # results its last transfer recorded (that transfer started from
        # that very state; else it is transferred again here).
        rechecks = 0
        for b in rpo:
            st = self.in_states[b.id]
            if st is not None:
                self.cur_block = b  # its `iterations` name `comptime for` iterations (D-161)
                if self.checked_from.get(b.id) is not st:
                    buf: list[tuple] = []
                    self.buf = buf
                    self.transfer(b, st.copy())
                    self.buf = None
                    self.pending[b.id] = buf
                    rechecks += 1
                self.apply_checks(self.pending[b.id])
        self.cur_block = None
        self.checking = False
        phases.count("ranges_rechecks", rechecks)

    def apply_checks(self, items: list[tuple]) -> None:
        """Apply what a block's transfer recorded (``pending``), in order."""
        for it in items:
            if it[0] == "proven":
                it[1].proven = it[2]
            elif it[0] == "report":
                self.report(it[1], it[2], it[3], it[4], it[5], it[6])
            else:
                self.report_at(it[1], it[2], it[3], it[4], it[5], it[6])

    def set_proven(self, inst: cir.Assign, ok: bool) -> None:
        """``inst.proven = ok``, recorded while a transfer is in progress."""
        if self.buf is not None:
            self.buf.append(("proven", inst, ok))
        else:
            inst.proven = ok

    def find_loops(self, latches: dict[int, list[cir.BasicBlock]]) -> None:
        """The natural loop of every header: the blocks that reach one of
        its latches without passing through it (``members``, in reverse
        postorder), the largest position among them (``loop_last``), and
        for every block the loops containing it (``containing``)."""
        self.members: dict[int, list[cir.BasicBlock]] = {}
        self.member_set: dict[int, set[int]] = {}
        self.loop_last: dict[int, int] = {}
        self.containing: dict[int, list[int]] = {}
        for b in self.rpo:
            self.containing[b.id] = []
        for h in sorted(self.headers):  # an int set: hash order is not insertion order (D-605)
            seen: set[int] = {h}
            stack: list[cir.BasicBlock] = []
            for lb in latches[h]:
                stack.append(lb)
            while len(stack) > 0:
                x = stack.pop()
                if x.id in seen:
                    continue
                seen.add(x.id)
                for q in self.preds[x.id]:
                    if q.id not in seen:
                        stack.append(q)
            order: list[int] = []
            for bid in seen:
                order.append(self.index[bid])
            order.sort()
            ms: list[cir.BasicBlock] = []
            for k in order:
                ms.append(self.rpo[k])
                self.containing[self.rpo[k].id].append(h)
            self.members[h] = ms
            self.member_set[h] = seen
            self.loop_last[h] = order[len(order) - 1]

    def innermost(self, hs: list[int]) -> int:
        """The loop to narrow first: the one ending first (an inner loop ends
        before, or with, the loops around it; then the later header)."""
        best = hs[0]
        for h in hs:
            if self.loop_last[h] < self.loop_last[best] or (
                    self.loop_last[h] == self.loop_last[best] and self.index[h] > self.index[best]):
                best = h
        return best

    def push(self, bid: int) -> None:
        if bid not in self.queued:
            self.queued.add(bid)
            heapq.heappush(self.heap, self.index[bid])

    def incoming(self, b: cir.BasicBlock) -> State | None:
        """The join of the states on the edges into ``b`` (the empty state
        for the entry block), None if no edge is feasible."""
        out: State | None = None
        if b.id == self.fn.entry.id:
            out = State()
        for p in self.preds[b.id]:
            st = self.edge_out.get((p.id, b.id))
            if st is None:
                continue
            if out is None:
                out = st
            else:
                out = self.join(out, st)
        return out

    def visit(self, b: cir.BasicBlock) -> bool:
        """Process ``b`` in the ascending phase: its entry state is the
        header's accumulated one, or (any other block) the join of its
        current incoming edges; transfer it if that changed.  True if it
        was transferred."""
        if b.id in self.headers:
            st = self.in_states[b.id]
            if b.id == self.fn.entry.id and st is None:
                st = State()
                self.in_states[b.id] = st
        else:
            st = self.incoming(b)
            old = self.in_states[b.id]
            if b.id in self.visited and same_state(old, st):
                return False
            self.in_states[b.id] = st
        self.visited.add(b.id)
        self.flow(b, st, -1)
        return True

    def flow(self, b: cir.BasicBlock, st: State | None, loop: int) -> None:
        """Transfer ``b`` from entry state ``st`` (None: unreachable) and
        publish the states on its outgoing edges.  An edge into a header is
        joined into its accumulated state (widened around a back edge after
        ``WIDEN_DELAY`` changes), except into a header of ``loop`` while it
        is narrowed (``narrow_loop`` recomputes those); a changed edge queues
        its target unless the target is a non-header member of ``loop``
        (the narrowing sweep visits it next)."""
        outs: list[tuple[cir.BasicBlock, State]] = []
        self.flows += 1
        if st is not None:
            work = st.copy()
            if len(work.vdirty) + len(work.pdirty) > REBASE:
                # Joins near this state's anchor would cost as much as far
                # ones: start a new anchor (its edges still join near).
                work.rebase()
            buf: list[tuple] = []
            self.buf = buf
            outs = self.merge_edges(self.transfer(b, work))
            self.buf = None
            self.pending[b.id] = buf
            self.checked_from[b.id] = st
        inside: set[int] = set()
        if loop >= 0:
            inside = self.member_set[loop]
        live: set[int] = set()
        for succ, out in outs:
            live.add(succ.id)
            self.prune(out, b.id, succ.id)
            key = (b.id, succ.id)
            prev = self.edge_out.get(key)
            self.edge_out[key] = out
            if succ.id in inside:
                continue
            if succ.id in self.headers:
                old = self.in_states[succ.id]
                back = self.index[succ.id] <= self.index[b.id]
                if old is None:
                    new = out
                else:
                    new = self.join(old, out)
                    # Only what comes around a back edge is widened: a value
                    # entering the loop from outside (an outer loop's) is
                    # bounded by the outer header's own widening, and a
                    # value the loop does not change keeps its bounds.
                    if back and self.updates[succ.id] >= WIDEN_DELAY:
                        self.jumped = False
                        new = self.widen(old, new)
                        if self.jumped:
                            self.need_narrow.add(succ.id)
                    elif loop >= 0:
                        # A narrowing sweep of an inner loop reached this
                        # header: what it accumulated before may be wider.
                        self.need_narrow.add(succ.id)
                if old is None or not states_equal(old, new):
                    self.in_states[succ.id] = new
                    if back:
                        self.updates[succ.id] += 1
                    self.push(succ.id)
            elif prev is None or not states_equal(prev, out):
                self.push(succ.id)
        for s in b.successors:
            key = (b.id, s.id)
            if s.id not in live and key in self.edge_out:
                del self.edge_out[key]
                if s.id not in inside and s.id not in self.headers:
                    self.push(s.id)

    def narrow_loop(self, h: int) -> None:
        """Descending sweeps over the loop of header ``h`` (and the loops in
        it), at most ``NARROW_SWEEPS``: every member's entry state is
        recomputed from its incoming edges in reverse postorder, narrowed
        at each header (a bound still at the type bound takes the incoming
        one).  Each new state is sound: a narrowing contains the meet of two
        sound states.  Changed exit edges queue their targets."""
        sweep = 0
        while sweep < NARROW_SWEEPS:
            changed = False
            for b in self.members[h]:
                new = self.incoming(b)
                old = self.in_states[b.id]
                if b.id in self.headers and new is not None and old is not None:
                    new = self.narrow(old, new)
                if same_state(old, new):
                    continue
                changed = True
                self.in_states[b.id] = new
                self.flow(b, new, h)
            if not changed:
                return
            sweep += 1

    def merge_edges(self, outs: list[tuple[cir.BasicBlock, State]]) -> list[tuple[cir.BasicBlock, State]]:
        """Join the states of two edges to the same block (``br c, bb, bb``)."""
        if len(outs) == 2 and outs[0][0].id == outs[1][0].id:
            return [(outs[0][0], self.join(outs[0][1], outs[1][1]))]
        return outs

    # -- lattice operations ----------------------------------------------------

    def bounds(self, local: int, key: tuple[int, ...]) -> tuple[int, int] | None:
        ck = (local, key)
        if ck in self.bounds_cache:
            return self.bounds_cache[ck]
        split = rel_split(key)
        if split >= 0:
            # A relational fact: the difference of two places' values.
            ob = self.bounds(local, key[:split])
            tb = self.bounds(key[split + 1], key[split + 2:])
            rb: tuple[int, int] | None = None
            if ob is not None and tb is not None:
                rb = (tb[0] - ob[1], tb[1] - ob[0])
            self.bounds_cache[ck] = rb
            return rb
        ty = self.fn.locals[local].ty
        result: tuple[int, int] | None = None
        ok = True
        parent: T.Type | None = None
        last = -1
        for code in key:
            parent = ty
            last = code
            kind = code % 4
            idx = code // 4
            if code == DEREF_CODE:
                if isinstance(ty, T.RefType):
                    ty = ty.pointee
                else:
                    ok = False
                    break
            elif kind == 0:
                if isinstance(ty, T.StructType) and idx < len(ty.fields):
                    ty = ty.fields[idx].ty
                elif isinstance(ty, T.TupleType) and idx < len(ty.elems):
                    ty = ty.elems[idx]
                elif isinstance(ty, T.SliceType) and idx == 1:
                    ty = T.USIZE
                else:
                    ok = False
                    break
            elif kind == 1:
                if isinstance(ty, T.ArrayType):
                    ty = ty.elem
                else:
                    ok = False
                    break
            else:
                pt: T.Type | None = None
                if T.is_enum_like(ty) and idx < T.variant_count(ty):
                    pt = T.variant_payload(ty, idx)
                if pt is None:
                    ok = False
                    break
                ty = pt
        if ok:
            if isinstance(parent, T.SliceType) and last == SLICE_LEN_CODE:
                result = SLICE_LEN
            else:
                result = type_bounds(ty)
        self.bounds_cache[ck] = result
        return result

    def place_bounds(self, place: cir.Place) -> tuple[int, int] | None:
        """Bounds of any place (also behind a dereference)."""
        if len(place.proj) > 0:
            last = place.proj[len(place.proj) - 1]
            if isinstance(last, cir.ProjField) and last.index == 1:
                parent = cir.Place(place.local, place.proj[:len(place.proj) - 1])
                if isinstance(self.fn.place_type(parent), T.SliceType):
                    return SLICE_LEN
        return type_bounds(self.fn.place_type(place))

    def lookup(self, st: State, local: int, key: tuple[int, ...]) -> tuple[int, int] | None:
        d = st.vals.get(local)
        if d is not None:
            iv = d.get(key)
            if iv is not None:
                return iv
        return self.bounds(local, key)

    def set_val(self, st: State, local: int, key: tuple[int, ...], iv: tuple[int, int]) -> None:
        if local in self.escaped:
            return
        if REL_MARK in key:
            t = rel_target(key)
            if t is None or t[0] in self.escaped or (t[0] == local and t[1] == key[:rel_split(key)]):
                return  # untracked, or a place compared with itself
            self.note_rel(local, key)
        b = self.bounds(local, key)
        if b is None:
            return
        if not is_empty(iv):
            iv = meet_iv(iv, b)
        d = st.vals.get(local)
        if iv == b:
            if d is not None and key in d:
                if len(d) == 1:
                    st.drop(local)
                else:
                    del st.writable(local)[key]
            return
        if d is not None and d.get(key) == iv:
            return  # no change: keep sharing the dict
        st.writable(local)[key] = iv

    def join(self, a: State, b: State) -> State:
        """The join of two states (neither changes; the result owns nothing:
        it is copied before any transfer)."""
        if a.anchor == b.anchor:
            return self.join_near(a, b)
        out = State()
        names: list[tuple[int, tuple[int, ...]]] = []
        shared = False
        for local, da in a.vals.items():
            db = b.vals.get(local)
            if db is not None and (da is db or da == db):
                # Equal facts: the joined dict is the same, shared by all
                # three states (none of them may change it in place now:
                # ``a`` and ``b`` give up ownership below).
                out.vals[local] = da
                shared = True
                continue
            nd = self.join_local(a, da, b, db, local, names)
            if len(nd) > 0:
                out.vals[local] = nd
        if shared:
            a.owned = set()
            b.owned = set()
        for local, db in b.vals.items():
            if local in a.vals:
                continue  # seen in the first loop
            for key, iv in db.items():
                if iv[0] == iv[1]:
                    self.decided_in(b, a, local, key, names)
        self.join_same(a, b, out)
        for k in a.preds:
            names.append(k)
        for k in b.preds:
            if k not in a.preds:
                names.append(k)
        self.join_preds(a, b, out, names)
        return out

    def join_near(self, a: State, b: State) -> State:
        """``join`` of two states with one anchor: only their dirty locals
        and preds (and the preds mentioning a dirty local) can differ, so
        the rest is copied as is.  The result keeps the anchor."""
        out = State()
        out.anchor = a.anchor
        out.vals = dict(a.vals)
        out.preds = dict(a.preds)
        a.owned = set()  # ``out`` shares their dicts now
        b.owned = set()
        dirty = union(a.vdirty, b.vdirty)
        names: list[tuple[int, tuple[int, ...]]] = []
        for local in dirty:
            da = a.vals.get(local)
            db = b.vals.get(local)
            if da is db:
                continue
            if da is not None and db is not None and da == db:
                out.vals[local] = da
                continue
            nd: dict[tuple[int, ...], tuple[int, int]] = {}
            if da is not None:
                nd = self.join_local(a, da, b, db, local, names)
            elif db is not None:
                for key, iv in db.items():
                    if iv[0] == iv[1]:
                        self.decided_in(b, a, local, key, names)
            if len(nd) > 0:
                out.vals[local] = nd
            elif local in out.vals:
                del out.vals[local]
        out.vdirty = dirty
        self.join_same(a, b, out)
        pdirty = union(a.pdirty, b.pdirty)
        seen: set[tuple[int, tuple[int, ...]]] = set()
        for k in names:
            seen.add(k)
        for k in pdirty:
            if k not in seen:
                seen.add(k)
                names.append(k)
        # A pred both share may still join to more precise facts when its
        # bool's value or the value of a place it mentions differs.
        for local in dirty:
            for st in (a, b):
                for k in self.preds_mentioning(st, local):
                    if k not in seen:
                        seen.add(k)
                        names.append(k)
        for k in names:
            if k in out.preds:
                del out.preds[k]
        self.join_preds(a, b, out, names)
        out.pdirty = seen
        return out

    def join_local(self, a: State, da: dict, b: State, db: dict | None, local: int, names: list) -> dict:
        """The joined facts of one local (``da`` from ``a``, ``db`` from
        ``b``); records the two-valued places one side decides."""
        nd: dict[tuple[int, ...], tuple[int, int]] = {}
        for key, iv in da.items():
            jv = None
            if db is not None:
                jv = db.get(key)
            if iv[0] == iv[1] and jv != iv:
                self.decided_in(a, b, local, key, names)
            if jv is None:
                continue
            h = join_iv(iv, jv)
            if h != self.bounds(local, key):
                nd[key] = h
        if db is not None:
            for key, iv in db.items():
                if iv[0] == iv[1] and key not in da:
                    self.decided_in(b, a, local, key, names)
        return nd

    def join_same(self, a: State, b: State, out: State) -> None:
        """The links both states have (``out`` is near them when it has
        their anchor: then only their dirty places can differ).  A link only
        one side has is a difference ``[0, 0]`` there: joined with the other
        side's relational fact between the two places, it stays a
        relational fact (``var i = xs.len; while i > 0 { i -= 1; ... }``,
        D-121)."""
        dropped: list = []
        if out.anchor == a.anchor and a.anchor == b.anchor:
            out.same = dict(a.same)
            dirty = union(a.sdirty, b.sdirty)
            for k in dirty:
                v = a.same.get(k)
                w = b.same.get(k)
                if v is not None and w != v:
                    del out.same[k]
                    dropped.append((k, v, b))
                if w is not None and w != v:
                    dropped.append((k, w, a))
            out.sdirty = dirty
        else:
            for k, v in a.same.items():
                w = b.same.get(k)
                if w == v:
                    out.same[k] = v
                else:
                    dropped.append((k, v, b))
            for k, w in b.same.items():
                if a.same.get(k) != w:
                    dropped.append((k, w, a))
        for k, v, other in dropped:
            r = self.rel_between(other, k, v)
            if r is None or is_empty(r):
                continue
            h = join_iv((0, 0), r)
            rk = rel_key(k[1], v)
            if out.vals.get(k[0]) is not None and out.vals[k[0]].get(rk) is not None:
                h = join_iv(h, out.vals[k[0]][rk])
            self.set_val(out, k[0], rk, h)

    def join_preds(self, a: State, b: State, out: State, names: list) -> None:
        for k in names:
            jt = self.join_part(a, self.part_of(a, k, True), b, self.part_of(b, k, True), out)
            jf = self.join_part(a, self.part_of(a, k, False), b, self.part_of(b, k, False), out)
            if jt is not None and jf is not None and len(jt) == 0 and len(jf) == 0:
                continue
            p = Pred(jt, jf)
            self.index_pred(k, p)
            out.preds[k] = p

    def decided_in(self, a: State, b: State, local: int, key: tuple[int, ...], names: list) -> None:
        """``a`` decides the place (a singleton interval that ``b`` does not
        have): if it is two-valued (a ``bool``, the discriminant of a
        two-variant enum: bounds ``[0, 1]``) and has no pred yet, add it to
        ``names``: after the join its value tells which side the path came
        from (``is_some()``, the `Some` / `None` of `get` or `checked_add`, a
        `bool` set in branches)."""
        k = (local, key)
        if k in a.preds or k in b.preds or self.bounds(local, key) != (0, 1):
            return
        if k not in names:
            names.append(k)

    def part_of(self, st: State, k: tuple[int, tuple[int, ...]], value: bool) -> dict | None:
        """The facts that hold when the bool place ``k`` has ``value``:
        None if it cannot have it, ``{}`` if nothing more is known."""
        iv = self.lookup(st, k[0], k[1])
        if iv is not None:
            if value and iv[1] < 1:
                return None
            if not value and iv[0] > 0:
                return None
        p = st.preds.get(k)
        if p is None:
            return {}
        if value:
            return p.when_true
        return p.when_false

    def join_part(self, a: State, ca: dict | None, b: State, cb: dict | None, out: State) -> dict | None:
        """Join the facts of one value of a bool coming from states ``a`` and
        ``b`` (a side where the value is impossible does not count)."""
        if ca is None and cb is None:
            return None
        if ca is None:
            return self.restrict(b, cb, out)
        if cb is None:
            return self.restrict(a, ca, out)
        res: dict = {}
        for place in ca:
            self.join_fact(place, a, ca, b, cb, out, res)
        for place in cb:
            if place not in ca:
                self.join_fact(place, a, ca, b, cb, out, res)
        return res

    def join_fact(self, place: tuple[int, tuple[int, ...]], a: State, ca: dict, b: State, cb: dict,
                  out: State, res: dict) -> None:
        cur_a = self.lookup(a, place[0], place[1])
        cur_b = self.lookup(b, place[0], place[1])
        cur = self.lookup(out, place[0], place[1])
        if cur_a is None or cur_b is None or cur is None:
            return
        va = cur_a
        if place in ca:
            va = meet_iv(cur_a, ca[place])
        vb = cur_b
        if place in cb:
            vb = meet_iv(cur_b, cb[place])
        h = join_iv(va, vb)
        if h != cur:
            res[place] = h

    def restrict(self, s: State, cs: dict, out: State) -> dict:
        """The facts of ``s`` (assuming ``cs``) that are narrower than the
        joined state ``out``: the bool's value is only possible coming from
        ``s``.  The facts ``cs`` come first (``MAX_PRED_FACTS``)."""
        res: dict = {}
        for place, iv in cs.items():
            cur_s = self.lookup(s, place[0], place[1])
            if cur_s is None:
                continue
            v = meet_iv(cur_s, iv)
            if v != self.lookup(out, place[0], place[1]):
                res[place] = v
        if s.anchor == out.anchor:
            # ``out`` joined ``s`` near (``join_near``): only the locals
            # dirty in it can differ.
            for local in out.vdirty:
                d = s.vals.get(local)
                if d is not None:
                    self.restrict_local(local, d, cs, out, res)
            return res
        for local, d in s.vals.items():
            self.restrict_local(local, d, cs, out, res)
        return res

    def restrict_local(self, local: int, d: dict, cs: dict, out: State, res: dict) -> None:
        for key, iv in d.items():
            place = (local, key)
            if place in res:
                continue
            v = iv
            if place in cs:
                v = meet_iv(iv, cs[place])
            if v != self.lookup(out, local, key):
                res[place] = v

    def widen(self, old: State, new: State) -> State:
        """Widen the header state ``old`` by ``new`` (the join of ``old`` and
        an edge around the loop).  A header's preds are dropped once it
        widens."""
        out = State()
        old.owned = set()  # ``out`` may share their dicts
        new.owned = set()
        if old.anchor == new.anchor:
            # Only the dirty locals can differ (``State``); the result keeps
            # the anchor, so it still joins near with the loop's states.
            out.anchor = new.anchor
            out.vals = dict(new.vals)
            dirty = union(old.vdirty, new.vdirty)
            for local in dirty:
                if local in out.vals:
                    del out.vals[local]
                self.widen_local(old.vals.get(local), new.vals.get(local), local, out)
            out.vdirty = dirty
            out.pdirty = self.all_pred_keys(new)
        else:
            for local, dn in new.vals.items():
                self.widen_local(old.vals.get(local), dn, local, out)
        self.join_same(new, old, out)
        return out

    def widen_local(self, do: dict | None, dn: dict | None, local: int, out: State) -> None:
        """Widen one local's facts into ``out``; sets ``jumped`` if a bound
        of ``dn`` jumped to the type bound."""
        if dn is None:
            return  # no facts: the type bounds
        if do is None:
            self.jumped = True  # dn's facts are lost
            return
        if do is dn or do == dn:
            out.vals[local] = dn  # unchanged: widening keeps it
            return
        nd: dict[tuple[int, ...], tuple[int, int]] = {}
        for key, iv in dn.items():
            ov = do.get(key)
            if ov is None:
                self.jumped = True
                continue
            b = self.bounds(local, key)
            if b is None:
                continue
            w = widen_iv(ov, iv, b)
            if w != iv:
                self.jumped = True
            if w != b:
                nd[key] = w
        if len(nd) > 0:
            out.vals[local] = nd

    def all_pred_keys(self, st: State) -> set[tuple[int, tuple[int, ...]]]:
        """The ``pdirty`` of a state derived from ``st`` (same anchor) that
        has no preds: every key ``st`` has or changed."""
        out = set(st.pdirty)
        for k in st.preds:
            out.add(k)
        return out

    def narrow(self, old: State, new: State) -> State:
        """Narrow the header state ``old`` by ``new`` (its incoming edges
        recomputed); no preds."""
        out = State()
        old.owned = set()  # ``out`` may share their dicts
        new.owned = set()
        if old.anchor == new.anchor:
            out.anchor = new.anchor
            out.vals = dict(new.vals)
            dirty = union(old.vdirty, new.vdirty)
            for local in dirty:
                if local in out.vals:
                    del out.vals[local]
                self.narrow_local(old.vals.get(local), new.vals.get(local), local, out)
            out.vdirty = dirty
            out.pdirty = self.all_pred_keys(new)
        else:
            for local, do in old.vals.items():
                self.narrow_local(do, new.vals.get(local), local, out)
            for local, dn in new.vals.items():
                if local not in old.vals:
                    self.narrow_local(None, dn, local, out)
        out.same = dict(new.same)
        if out.anchor == new.anchor:
            out.sdirty = set(new.sdirty)
        return out

    def narrow_local(self, do: dict | None, dn: dict | None, local: int, out: State) -> None:
        if do is None and dn is None:
            return
        if do is not None and dn is not None and (do is dn or do == dn):
            out.vals[local] = dn  # narrowing an interval by itself keeps it
            return
        if do is None:
            do = {}
        if dn is None:
            dn = {}
        keys: list[tuple[int, ...]] = list(do.keys())
        for k in dn:
            if k not in do:
                keys.append(k)
        nd: dict[tuple[int, ...], tuple[int, int]] = {}
        for key in keys:
            b = self.bounds(local, key)
            if b is None:
                continue
            ov = do.get(key, b)
            nv = dn.get(key, b)
            v = narrow_iv(ov, nv, b)
            if v != b:
                nd[key] = v
        if len(nd) > 0:
            out.vals[local] = nd

    def prune(self, st: State, src: int, succ: int) -> None:
        """Keep only the facts of locals live at the entry of ``succ`` (in
        place), for the state leaving block ``src``.  Only the locals of
        ``dying`` can have facts there that must go: a state entering
        ``src`` was pruned to ``src``'s live locals, and ``src`` itself only
        adds facts on the locals it mentions; so the work is the number of
        locals that die on the edge (and the preds that may mention them,
        ``mentions``), not the number of locals with facts."""
        dying = self.dying.get((src, succ))
        if dying is None:
            return
        live = self.live_in.get(succ, 0)
        for local in dying:
            if local in self.rel_holders or local in self.rel_owners:
                self.rehome_rels(st, local, (), live, True)
        for local in dying:
            st.drop(local)
        for local in dying:
            if local in self.rel_owners:
                self.kill_rel_targets(st, local, ())
        if len(st.preds) > 0:
            for local in dying:
                for k in self.preds_mentioning(st, local):
                    p = st.preds.get(k)
                    if p is None:
                        continue  # dropped for an earlier dying local
                    if not (live >> k[0]) & 1:
                        st.drop_pred(k)
                        continue
                    wt = prune_facts(p.when_true, live)
                    wf = prune_facts(p.when_false, live)
                    if wt is p.when_true and wf is p.when_false:
                        continue
                    if wt is not None and wf is not None and len(wt) == 0 and len(wf) == 0:
                        st.drop_pred(k)
                    else:
                        st.put_pred(k, Pred(wt, wf))  # fewer facts: indexed already
        if len(st.same) > 0:
            self.cut_same(st, dying, -1, (), live)

    # -- killing facts ---------------------------------------------------------

    def kill(self, st: State, place: cir.Place) -> None:
        """``place`` gets a new value: forget every fact on it and its parts
        (places behind a dereference are never tracked: nothing to do)."""
        key = self.key_of(place)
        if key is None:
            return
        local = place.local
        related = local in self.rel_holders or local in self.rel_owners
        if related:
            self.rehome_rels(st, local, key, 0, False)
        d = st.vals.get(local)
        if d is not None:
            if len(key) == 0:
                st.drop(local)
            else:
                gone: list[tuple[int, ...]] = []
                for k in d:
                    if has_prefix(k, key):
                        gone.append(k)
                if len(gone) == len(d):
                    st.drop(local)
                elif len(gone) > 0:
                    w = st.writable(local)
                    for k in gone:
                        del w[k]
        if related:
            self.kill_rel_targets(st, local, key)
        if len(st.same) > 0:
            self.cut_same(st, [local], local, key, 0)
        for k in self.preds_mentioning(st, local):
            p = st.preds[k]
            if k[0] == local and has_prefix(k[1], key):
                st.drop_pred(k)
                continue
            wt = kill_facts(p.when_true, local, key)
            wf = kill_facts(p.when_false, local, key)
            if wt is p.when_true and wf is p.when_false:
                continue
            if wt is not None and wf is not None and len(wt) == 0 and len(wf) == 0:
                st.drop_pred(k)
            else:
                st.put_pred(k, Pred(wt, wf))  # fewer facts: indexed already

    # -- operands ------------------------------------------------------------------

    def operand_iv(self, st: State, op: cir.Operand) -> tuple[int, int] | None:
        if isinstance(op, cir.Const):
            v = op.value
            if isinstance(v, bool):
                return (int(v), int(v))
            if isinstance(v, int) and (T.int_base(op.ty) is not None or isinstance(op.ty, T.BoolType)):
                return (v, v)
            return None
        key = self.key_of(op.place)
        if key is None:
            return self.place_bounds(op.place)
        return self.lookup(st, op.place.local, key)

    def tracked(self, op: cir.Operand) -> tuple[int, tuple[int, ...]] | None:
        """The tracked place an operand reads, or None."""
        if isinstance(op, cir.Const):
            return None
        if op.place.local in self.escaped:
            return None
        key = self.key_of(op.place)
        if key is None:
            return None
        return (op.place.local, key)

    def bool_part(self, st: State, op: cir.Operand, value: bool) -> dict | None:
        """The facts that hold when the bool operand ``op`` has ``value``."""
        if isinstance(op, cir.Const):
            v = op.value
            if isinstance(v, bool):
                v = int(v)
            if (v == 1) == value:
                return {}
            return None
        k = self.tracked(op)
        if k is None:
            return {}
        return self.part_of(st, k, value)

    # -- transfer ------------------------------------------------------------------

    def transfer(self, b: cir.BasicBlock, st: State) -> list[tuple[cir.BasicBlock, State]]:
        """Apply the block's instructions to ``st`` (mutated) and return the
        state on each feasible outgoing edge."""
        for inst in b.insts:
            if isinstance(inst, cir.Assign):
                self.assign(st, inst)
            elif isinstance(inst, cir.Call):
                # A `&mut` argument may change what it borrows: for a
                # two-phase receiver borrow the place could be read (and
                # narrowed) after the borrow was taken (D-048).
                for a in inst.args:
                    if not isinstance(a, cir.Const) and len(a.place.proj) == 0:
                        origins = self.ref_origin.get(a.place.local)
                        if origins is not None:
                            for o in origins:
                                self.kill(st, o)
                if inst.dest is not None:
                    self.kill(st, inst.dest)
            elif isinstance(inst, cir.StorageLive) or isinstance(inst, cir.StorageDead):
                self.kill(st, cir.Place(inst.local))
        t = b.term
        if isinstance(t, cir.Goto):
            return [(t.target, st)]
        if isinstance(t, cir.Branch):
            return self.branch(st, t)
        return []

    def branch(self, st: State, t: cir.Branch) -> list[tuple[cir.BasicBlock, State]]:
        out: list[tuple[cir.BasicBlock, State]] = []
        iv = self.operand_iv(st, t.cond)
        can_true = iv is None or iv[1] >= 1
        can_false = iv is None or iv[0] <= 0
        tp = self.bool_part(st, t.cond, True)
        fp = self.bool_part(st, t.cond, False)
        k = self.tracked(t.cond)
        if can_true and tp is not None:
            s1 = st.copy()
            if self.assume(s1, tp):
                if k is not None:
                    self.set_val(s1, k[0], k[1], (1, 1))
                out.append((t.then, s1))
        if can_false and fp is not None:
            s2 = st
            if self.assume(s2, fp):
                if k is not None:
                    self.set_val(s2, k[0], k[1], (0, 0))
                out.append((t.else_, s2))
        return out

    def assume(self, st: State, facts: dict, depth: int = 0) -> bool:
        """Narrow ``st`` by ``facts``; False if they contradict it.  A
        two-valued place that becomes decided brings its own pred's facts
        (``eq d, 0`` decides the option whose discriminant ``d`` is, which
        decides the facts of its `Some` path), up to ``MAX_CHAIN`` links.

        An empty meet on a place inside a variant payload is no
        contradiction: EMPTY there is a value ("the enum holds another
        variant"; the pred of the `None` side of a join records it for the
        `Some` payload), so the place just becomes EMPTY (D-118)."""
        chained: list[tuple[int, tuple[int, ...]]] = []
        for place, iv in facts.items():
            cur = self.lookup(st, place[0], place[1])
            if cur is None:
                continue
            m = meet_iv(cur, iv)
            if is_empty(m) and not is_empty(cur) and not in_payload(place[1]):
                return False
            self.set_val(st, place[0], place[1], m)
            if m != cur and m[0] == m[1] and place in st.preds:
                chained.append(place)
        if depth >= MAX_CHAIN:
            return True
        for place in chained:
            p = st.preds.get(place)
            if p is None:
                continue
            iv2 = self.lookup(st, place[0], place[1])
            part = p.when_false
            if iv2 is not None and iv2[0] == 1:
                part = p.when_true
            if part is None:
                return False
            if not self.assume(st, part, depth + 1):
                return False
        return True

    def assign(self, st: State, inst: cir.Assign) -> None:
        rv = inst.value
        dest = inst.dest
        if isinstance(rv, cir.Ref) and rv.mut:
            self.kill(st, rv.place)  # the borrow may change it before it is read again
        elif isinstance(rv, cir.IndexRef) and isinstance(rv.ty, T.RefType) and rv.ty.mut:
            if not isinstance(rv.ptr, cir.Const):
                self.kill(st, rv.ptr.place.deref())  # some element may change
        facts: list[tuple[tuple[int, ...], tuple[int, int]]] = []
        preds: list[tuple[tuple[int, ...], Pred]] = []
        dkey = self.key_of(dest)
        self.eval_rvalue(st, inst, dkey, facts, preds)
        self.kill(st, dest)
        if dkey is None or dest.local in self.escaped:
            return
        for suffix, iv in facts:
            self.set_val(st, dest.local, dkey + suffix, iv)
        for suffix, p in preds:
            self.store_pred(st, (dest.local, dkey + suffix), p)
        dty = self.fn.place_type(dest)
        if isinstance(rv, cir.Use) and T.int_base(dty) is not None:
            self.link(st, rv.operand, dest.local, dkey)
        elif isinstance(rv, cir.Use) and isinstance(dty, T.SliceType):
            # A copy of a slice: its `len` is the same value (D-121).
            k = self.tracked(rv.operand)
            if k is not None and k[0] != dest.local:
                lk = (k[0], k[1] + (SLICE_LEN_CODE,))
                self.link_same(st, (dest.local, dkey + (SLICE_LEN_CODE,)), st.same.get(lk, lk))
        elif (isinstance(rv, cir.Ref) and isinstance(dty, T.SliceType) and len(rv.place.proj) > 0
              and isinstance(rv.place.proj[len(rv.place.proj) - 1], cir.ProjDeref)):
            # A reborrow `&*s` of a slice `s` (phase 5b): the same `len`.
            base = cir.Place(rv.place.local, rv.place.proj[:len(rv.place.proj) - 1])
            if isinstance(self.fn.place_type(base), T.SliceType):
                k = self.tracked(cir.Copy(base))
                if k is not None and k[0] != dest.local:
                    lk = (k[0], k[1] + (SLICE_LEN_CODE,))
                    self.link_same(st, (dest.local, dkey + (SLICE_LEN_CODE,)), st.same.get(lk, lk))
        elif isinstance(rv, cir.Cast) and same_value_cast(rv):
            self.link(st, rv.operand, dest.local, dkey)  # `T` <-> `Range(T, ..)` (D-120)
        elif (isinstance(rv, cir.MakeStruct) and rv.union_member < 0) or (isinstance(rv, cir.MakeAggregate) and
                                                                         isinstance(rv.ty, T.TupleType)):
            # Each integer field equals the place it was copied from: so
            # `(x, y) == (a, b)` (lowered to fields of two new tuples)
            # narrows x, y, a and b.
            i = 0
            while i < len(rv.fields):
                f = rv.fields[i]
                if T.int_base(self.fn.operand_type(f)) is not None:
                    self.link(st, f, dest.local, dkey + (field_code(i),))
                i += 1
        elif isinstance(rv, cir.Discriminant) and rv.place.local != dest.local:
            ekey = self.key_of(rv.place)
            if ekey is not None and rv.place.local not in self.escaped:
                self.link_same(st, (dest.local, dkey), (rv.place.local, ekey))

    def link(self, st: State, src: cir.Operand, local: int, key: tuple[int, ...] | None) -> None:
        """The integer place ``(local, key)`` was just set to a copy of the
        operand ``src``: it joins ``src``'s class in ``State.same``."""
        if key is None or local in self.escaped:
            return
        k = self.tracked(src)
        if k is None or k[0] == local:
            return
        self.link_same(st, (local, key), st.same.get(k, k))

    def copy_facts(self, st: State, src: cir.Operand, prefix: tuple[int, ...], dest: cir.Place,
                   dkey: tuple[int, ...] | None, facts: list, preds: list) -> None:
        """A whole value (an aggregate, an enum, an integer) copied or moved
        from the place ``src`` into ``dest + prefix``: its tracked facts and
        preds come along (facts about parts of ``src`` inside a pred are
        renamed to ``dest``'s parts; others on ``dest`` are dropped)."""
        k = self.tracked(src)
        if k is None:
            return
        d = st.vals.get(k[0])
        n = len(k[1])
        if d is not None:
            for key, iv in d.items():
                if has_prefix(key, k[1]):
                    if dkey is not None and rel_into(key, dest.local, dkey):
                        continue  # about the place being overwritten (D-121)
                    facts.append((prefix + key[n:], iv))
        if dkey is None or len(st.preds) == 0:
            return
        for pk in self.preds_mentioning(st, k[0]):
            p = st.preds[pk]
            if pk[0] == k[0] and has_prefix(pk[1], k[1]):
                wt = rename_facts(p.when_true, k[0], k[1], dest.local, dkey + prefix, dkey)
                wf = rename_facts(p.when_false, k[0], k[1], dest.local, dkey + prefix, dkey)
                preds.append((prefix + pk[1][n:], Pred(wt, wf)))

    def eval_rvalue(self, st: State, inst: cir.Assign, dkey: tuple[int, ...] | None,
                    facts: list, preds: list) -> None:
        """The facts (relative to ``inst.dest``) of the value ``inst``
        computes; checks the obligation of an arithmetic op."""
        rv = inst.value
        dest = inst.dest
        if (isinstance(rv, cir.Ref) and len(rv.place.proj) > 0
                and isinstance(rv.place.proj[len(rv.place.proj) - 1], cir.ProjDeref)):
            base = cir.Place(rv.place.local, rv.place.proj[:len(rv.place.proj) - 1])
            if isinstance(self.fn.place_type(base), T.SliceType):
                # A reborrow `&*s` of a slice (phase 5b): `s`'s facts (its `len`).
                self.copy_facts(st, cir.Copy(base), (), dest, dkey, facts, preds)
                return
        if isinstance(rv, cir.Use):
            op = rv.operand
            iv = self.operand_iv(st, op)
            if iv is not None and type_bounds(self.fn.operand_type(op)) is not None and \
                    not T.is_enum_like(self.fn.operand_type(op)):
                facts.append(((), iv))
            if not isinstance(op, cir.Const):
                self.copy_facts(st, op, (), dest, dkey, facts, preds)
            return
        if isinstance(rv, cir.BinOp):
            self.eval_binop(st, inst, rv, dest, dkey, facts, preds)
            return
        if isinstance(rv, cir.UnOp):
            self.eval_unop(st, inst, rv, facts, preds)
            return
        if isinstance(rv, cir.Cast):
            self.eval_cast(st, inst, rv, facts)
            return
        if isinstance(rv, cir.Discriminant):
            key = self.key_of(rv.place)
            iv2: tuple[int, int] | None = None
            if key is not None:
                iv2 = self.lookup(st, rv.place.local, key)
            else:
                iv2 = self.place_bounds(rv.place)
            if iv2 is not None:
                facts.append(((), iv2))
            return
        if isinstance(rv, cir.MakeStruct) and rv.union_member >= 0:
            return  # a union's members are not tracked (D-332)
        if isinstance(rv, cir.MakeStruct) or isinstance(rv, cir.MakeAggregate):
            is_array = isinstance(rv, cir.MakeAggregate) and isinstance(rv.ty, T.ArrayType)
            i = 0
            while i < len(rv.fields):
                code = field_code(i)
                if is_array:
                    code = elem_code(i)
                self.value_facts(st, rv.fields[i], (code,), dest, dkey, facts, preds)
                i += 1
            return
        if isinstance(rv, cir.MakeEnum):
            facts.append(((), (rv.variant, rv.variant)))
            n = T.variant_count(rv.ty)
            k = 0
            while k < n:
                pt = T.variant_payload(rv.ty, k)
                if k == rv.variant:
                    if rv.payload is not None:
                        self.value_facts(st, rv.payload, (variant_code(k),), dest, dkey, facts, preds)
                elif pt is not None and type_bounds(pt) is not None and not T.is_enum_like(pt):
                    facts.append(((variant_code(k),), EMPTY))  # no such payload here
                k += 1
            return
        if isinstance(rv, cir.MakeSlice):
            self.check_slice(st, inst, rv)
            iv = self.operand_iv(st, rv.len)
            if iv is not None:
                facts.append(((SLICE_LEN_CODE,), meet_iv(iv, SLICE_LEN)))
            return
        if isinstance(rv, cir.IndexRef):
            self.check_index(st, inst, rv)
            return
        if isinstance(rv, cir.VectorOp):
            self.check_vector_op(st, inst, rv)
            return  # vectors have no intervals; a lane read has its type's bounds (phase 5.3)
        if isinstance(rv, cir.OverflowOp):
            self.eval_overflow(st, rv, dest, dkey, facts, preds)
            return
        if isinstance(rv, cir.TakeElem):
            if self.checking:
                aty = self.fn.place_type(rv.place)
                iv = self.operand_iv(st, rv.index)
                self.set_proven(inst, isinstance(aty, T.ArrayType) and iv is not None
                                and (is_empty(iv) or (iv[0] >= 0 and iv[1] < aty.length)))
            self.eval_take_elem(st, rv, facts)
            return
        # Ref, RawAddr, RepeatArray, BitCast, MakeView, Upcast: no integer
        # facts; ViewConst: a value of its type only (a table's constant).

    def value_facts(self, st: State, op: cir.Operand, prefix: tuple[int, ...], dest: cir.Place,
                    dkey: tuple[int, ...] | None, facts: list, preds: list) -> None:
        """Facts of the part ``prefix`` of ``dest`` initialized by ``op``."""
        ty = self.fn.operand_type(op)
        if type_bounds(ty) is not None and not T.is_enum_like(ty):
            iv = self.operand_iv(st, op)
            if iv is not None:
                facts.append((prefix, iv))
        if not isinstance(op, cir.Const):
            self.copy_facts(st, op, prefix, dest, dkey, facts, preds)

    def eval_cast(self, st: State, inst: cir.Assign, rv: cir.Cast, facts: list) -> None:
        """A conversion between integer types (``Range`` types included,
        D-120): the value when it fits the target.  A cast into a ``Range``
        with a site must be proven inside its bounds (P008)."""
        iv = self.operand_iv(st, rv.operand)
        to = type_bounds(rv.to_ty)
        if to is None or T.int_base(rv.to_ty) is None:
            return
        if not (T.int_base(rv.from_ty) is not None or isinstance(rv.from_ty, T.BoolType)):
            return
        ok = iv is not None and subset_iv(iv, to)
        if self.checking and rv.site is not None and not ok:
            self.report_p008(rv, iv, to)
        if iv is None:
            return
        if ok:
            facts.append(((), iv))  # a widening, or a conversion that loses nothing
        elif isinstance(rv.to_ty, T.RangeType):
            facts.append(((), self.after_obligation(iv, to, False)))

    def class_of(self, st: State, k: tuple[int, tuple[int, ...]]) -> list[tuple[int, tuple[int, ...]]]:
        """The places of ``k``'s class of copies (``State.same``), ``k`` first."""
        out: list[tuple[int, tuple[int, ...]]] = [k]
        if len(st.same) == 0:
            return out
        root = st.same.get(k, k)
        if root != k:
            out.append(root)
        for p in self.links_mentioning(st, root[0]):
            if p != k and st.same.get(p) == root and p not in out:
                out.append(p)
        return out

    def rel_between(self, st: State, a: tuple[int, tuple[int, ...]],
                    b: tuple[int, tuple[int, ...]]) -> tuple[int, int] | None:
        """The interval of ``b - a`` from the relational facts on either side,
        or None."""
        d = None
        if a[0] not in self.escaped:
            dv = st.vals.get(a[0])
            if dv is not None:
                d = dv.get(rel_key(a[1], b))
        e = None
        if b[0] not in self.escaped:
            ev = st.vals.get(b[0])
            if ev is not None:
                e = ev.get(rel_key(b[1], a))
        if d is None and e is None:
            return None
        if d is None:
            assert e is not None
            return neg_iv(e)
        if e is None:
            return d
        return meet_iv(d, neg_iv(e))

    def difference(self, st: State, a: cir.Operand, b: cir.Operand) -> tuple[int, int] | None:
        """The interval of ``b - a`` from a relational fact between copies of
        the two operands, or None."""
        ka = self.tracked(a)
        kb = self.tracked(b)
        if ka is None or kb is None:
            return None
        out: tuple[int, int] | None = None
        for x in self.class_of(st, ka):
            for y in self.class_of(st, kb):
                r = self.rel_between(st, x, y)
                if r is not None and not is_empty(r):
                    if out is None:
                        out = r
                    else:
                        out = meet_iv(out, r)
        return out

    def rel_facts_of(self, st: State, a: tuple[int, tuple[int, ...]]) -> list:
        """Every relational fact about ``a``, as ``(t, iv)``: ``t - a`` lies
        in ``iv``."""
        out: list = []
        dv = st.vals.get(a[0])
        n = len(a[1])
        if dv is not None:
            for key, iv in dv.items():
                if len(key) > n and key[n] == REL_MARK and key[:n] == a[1]:
                    t = rel_target(key)
                    if t is not None:
                        out.append((t, iv))
        owners = self.rel_owners.get(a[0])
        if owners is not None:
            for o in owners:
                ov = st.vals.get(o)
                if ov is None:
                    continue
                for key, iv in ov.items():
                    t = rel_target(key)
                    if t is not None and t == a:
                        out.append(((o, key[:rel_split(key)]), neg_iv(iv)))
        return out

    def proves_le(self, st: State, a: cir.Operand, b: cir.Operand, delta: int) -> bool:
        """``a + delta <= b`` holds: by the intervals, a relational fact
        between copies of ``a`` and ``b``, or one relational fact through a
        third place bounded by its interval (D-121)."""
        av = self.operand_iv(st, a)
        bv = self.operand_iv(st, b)
        if av is None or bv is None:
            return False
        if is_empty(av) or is_empty(bv):
            return True  # no value reaches here
        if av[1] + delta <= bv[0]:
            return True
        if same_operand(a, b):
            return delta <= 0
        ka = self.tracked(a)
        kb = self.tracked(b)
        ma: list = []
        mb: list = []
        if ka is not None:
            ma = self.class_of(st, ka)
        if kb is not None:
            mb = self.class_of(st, kb)
        for x in ma:
            for y in mb:
                r = self.rel_between(st, x, y)
                if r is not None and r[0] >= delta:
                    return True
        for x in ma:
            for t, iv in self.rel_facts_of(st, x):
                tv = self.lookup(st, t[0], t[1])
                if tv is not None and not is_empty(iv) and not is_empty(tv) and tv[1] - iv[0] + delta <= bv[0]:
                    return True
        for y in mb:
            for t, iv in self.rel_facts_of(st, y):
                tv = self.lookup(st, t[0], t[1])
                if tv is not None and not is_empty(iv) and not is_empty(tv) and av[1] + delta <= tv[0] - iv[1]:
                    return True
        return False

    def length_of(self, ptr: cir.Operand) -> cir.Operand | None:
        """The length of what an ``IndexRef`` / ``MakeSlice`` pointer points
        to: ``N`` for a ``&[N]T``, the ``len`` of a slice place."""
        pty = self.fn.operand_type(ptr)
        if isinstance(pty, T.RefType) and isinstance(pty.pointee, T.ArrayType):
            return cir.Const(pty.pointee.length, T.USIZE)
        if isinstance(pty, T.SliceType) and not isinstance(ptr, cir.Const):
            place = ptr.place
            if len(place.proj) == 0:
                src = self.reborrowed.get(place.local)
                if src is not None and src.local >= 0:
                    place = src
            return cir.Copy(place.field(1, "len"))
        return None

    def check_index(self, st: State, inst: cir.Assign, rv: cir.IndexRef) -> None:
        """``IndexRef``: the index is proven below the length (``0 <= i`` from
        its interval, ``i < len`` from the intervals or a relational fact);
        else P005 for one written in the source (D-119).  Proven -> an
        ``inbounds`` GEP (D-123)."""
        if not self.checking:
            return
        length = self.length_of(rv.ptr)
        ok = False
        iv = self.operand_iv(st, rv.index)
        if length is not None and iv is not None:
            ok = (is_empty(iv) or iv[0] >= 0) and self.proves_le(st, rv.index, length, 1)
        self.set_proven(inst, ok)
        if not ok and rv.site is not None:
            self.report_p005_index(st, rv, length, iv)

    def check_vector_op(self, st: State, inst: cir.Assign, rv: cir.VectorOp) -> None:
        """A vector lane index written in the source (``v[i]``, ``v[i] = x``)
        proven in ``[0, N)`` (P005), a scalar vector shift amount in ``[0,
        T.BITS)`` (P004); spec 3.6, decisions D-320.  No other vector
        operation has an obligation, and none gives an interval."""
        if not self.checking or rv.site is None:
            return
        vt = self.fn.operand_type(rv.args[0])
        if not isinstance(vt, T.VectorType):
            return
        iv = self.operand_iv(st, rv.args[1])
        if rv.op == "shl" or rv.op == "shr":
            bits = T.lane_bits(vt)
            ok = iv is not None and (is_empty(iv) or (iv[0] >= 0 and iv[1] < bits))
            self.set_proven(inst, ok)
            site = rv.site
            if ok or not isinstance(site, cir.OpSite):
                return
            name = "shl" if rv.op == "shl" else "shr"
            b = iv if iv is not None else (0, 0)
            help = (f"`{vt}` lanes shift by 0 to {bits - 1}: test the amount first, or use `{name}_wrapping`, "
                    "which masks each amount (spec 3.6)")
            note = f"range analysis: the shift amount lies in {fmt_iv(b) if iv is not None else '(unknown)'}"
            self.report("P004", site, f"vector shift amount is not proven less than the lane width of `{vt}` "
                        f"({bits})", "may shift out of range", help, [note])
            return
        ok2 = iv is not None and (is_empty(iv) or (iv[0] >= 0 and iv[1] < vt.lanes))
        self.set_proven(inst, ok2)
        bsite = rv.site
        if ok2 or not isinstance(bsite, cir.BoundsSite):
            return
        note2 = (f"range analysis: the lane index lies in {fmt_iv(iv) if iv is not None else '(unknown)'}, and "
                 f"`{vt}` has {vt.lanes} lanes")
        self.report_at("P005", bsite.span, f"lane index of `{vt}` is not proven in range", "may be out of range",
                       f"test the index first (`if i < {vt.lanes} {{ v[i] }}`), give it the type `V.Index`, or use "
                       "`v.get(i)`, which returns a `?T` (spec 3.6)", [note2])

    def check_slice(self, st: State, inst: cir.Assign, rv: cir.MakeSlice) -> None:
        """``MakeSlice``: with a site (``xs[a..b]``), ``0 <= a <= b <= len``
        must be proven (P005, D-119); proven, or a start proven at most the
        length, marks the start GEP ``inbounds`` (D-123)."""
        if not self.checking:
            return
        length = self.length_of(rv.ptr)
        if length is None:
            self.set_proven(inst, False)
            return
        sv = self.operand_iv(st, rv.start)
        nonneg = sv is not None and (is_empty(sv) or sv[0] >= 0)
        if rv.site is None or rv.end is None:
            self.set_proven(inst, nonneg and self.proves_le(st, rv.start, length, 0))
            return
        first = nonneg and self.proves_le(st, rv.start, rv.end, 0)
        second = self.proves_le(st, rv.end, length, 0)
        self.set_proven(inst, first and second)
        if not (first and second):
            self.report_p005_slice(st, rv, length, first, second)

    def eval_take_elem(self, st: State, rv: cir.TakeElem, facts: list) -> None:
        aty = self.fn.place_type(rv.place)
        key = self.key_of(rv.place)
        if not isinstance(aty, T.ArrayType) or key is None:
            return
        if type_bounds(aty.elem) is None or T.is_enum_like(aty.elem):
            return
        if aty.length == 0 or aty.length > MAX_ELEMS_HULL:
            return
        d = st.vals.get(rv.place.local)
        if d is None:
            return
        acc = EMPTY
        i = 0
        while i < aty.length:
            iv = d.get(key + (elem_code(i),))
            if iv is None:
                return
            acc = join_iv(acc, iv)
            i += 1
        facts.append(((), acc))

    def eval_overflow(self, st: State, rv: cir.OverflowOp, dest: cir.Place, dkey: tuple[int, ...] | None,
                      facts: list, preds: list) -> None:
        """``(wrapped, overflowed)``: when the flag is false the value is the
        exact result (the payload of ``checked_*`` / ``saturating_*``)."""
        a = self.operand_iv(st, rv.lhs)
        b = self.operand_iv(st, rv.rhs)
        tb = type_bounds(rv.ty)
        if a is None or b is None or tb is None or is_empty(a) or is_empty(b):
            return
        if rv.op == "add":
            exact = add_iv(a, b)
        elif rv.op == "sub":
            exact = sub_iv(a, b)
        else:
            exact = mul_iv(a, b)
        inside = meet_iv(exact, tb)
        if subset_iv(exact, tb):
            facts.append(((field_code(0),), exact))
            facts.append(((field_code(1),), (0, 0)))
            return
        if is_empty(inside):
            facts.append(((field_code(1),), (1, 1)))
            return
        if dkey is None:
            return
        when_false = {(dest.local, dkey + (field_code(0),)): inside}
        preds.append(((field_code(1),), Pred({}, when_false)))

    def eval_unop(self, st: State, inst: cir.Assign, rv: cir.UnOp, facts: list, preds: list) -> None:
        a = self.operand_iv(st, rv.operand)
        if rv.op == "not":
            if a is not None and not is_empty(a):
                facts.append(((), (1 - a[1], 1 - a[0])))
            wt = self.bool_part(st, rv.operand, False)
            wf = self.bool_part(st, rv.operand, True)
            if not (wt is not None and wf is not None and len(wt) == 0 and len(wf) == 0):
                preds.append(((), Pred(wt, wf)))
            return
        tb = type_bounds(rv.ty)
        if a is None or tb is None or not isinstance(rv.ty, T.IntType):
            return
        if is_empty(a):
            facts.append(((), EMPTY))
            return
        if rv.op == "bitnot":
            if rv.ty.signed:
                facts.append(((), (-a[1] - 1, -a[0] - 1)))
            else:
                facts.append(((), (rv.ty.max - a[1], rv.ty.max - a[0])))
            return
        if rv.op != "neg":
            return
        exact = neg_iv(a)
        ok = subset_iv(exact, tb)
        if self.checking:
            self.set_proven(inst, ok)
            if not ok and rv.site is not None:
                self.report("P001", rv.site, "negation is not proven free of overflow", "may overflow",
                            "write `0 -% x` (wrapping), or test the operand first (decisions D-114)",
                            [f"range analysis: the operand lies in {fmt_iv(a)}, so `-x` lies in {fmt_iv(exact)}, "
                             f"but `{rv.ty}` holds {fmt_iv(tb)}"])
        facts.append(((), self.after_obligation(exact, tb, ok)))

    def after_obligation(self, exact: tuple[int, int], tb: tuple[int, int], ok: bool) -> tuple[int, int]:
        """The result interval of an arithmetic op: exact when proven; else
        (an error was reported, or a compiler-generated op is safe by
        construction) the part of it inside the type, or the type bounds."""
        if ok:
            return exact
        inside = meet_iv(exact, tb)
        if is_empty(inside):
            return tb
        return inside

    def eval_binop(self, st: State, inst: cir.Assign, rv: cir.BinOp, dest: cir.Place,
                   dkey: tuple[int, ...] | None, facts: list, preds: list) -> None:
        op = rv.op
        ty = rv.ty
        if isinstance(ty, T.RangeType):
            ty = ty.base  # an element-wise tuple comparison of `Range` values
        if op in CMP_OPS:
            if isinstance(ty, T.IntType):
                self.eval_compare(st, rv, facts, preds)
            return
        if isinstance(ty, T.BoolType):
            self.eval_bool_op(st, rv, facts, preds)
            return
        if not isinstance(ty, T.IntType):
            return
        tb = (ty.min, ty.max)
        a = self.operand_iv(st, rv.lhs)
        b = self.operand_iv(st, rv.rhs)
        if a is None or b is None:
            return
        if is_empty(a) or is_empty(b):
            facts.append(((), EMPTY))  # no value reaches here
            return
        if op == "add" or op == "sub" or op == "mul" or op == "add_wrap" or op == "sub_wrap" or op == "mul_wrap":
            if op == "add" or op == "add_wrap":
                exact = add_iv(a, b)
            elif op == "sub" or op == "sub_wrap":
                exact = sub_iv(a, b)
                d = self.difference(st, rv.rhs, rv.lhs)
                if d is not None:
                    exact = meet_iv(exact, d)  # `if a < b { b - a }` (D-121)
            else:
                exact = mul_iv(a, b)
            ok = subset_iv(exact, tb)
            if op == "add_wrap" or op == "sub_wrap" or op == "mul_wrap":
                if ok:
                    facts.append(((), exact))
                    self.shift_rel_facts(st, rv, dest, dkey, facts)
                return
            if self.checking:
                self.set_proven(inst, ok)
                if not ok and rv.site is not None:
                    self.report_p001(rv, a, b, exact, tb)
            facts.append(((), self.after_obligation(exact, tb, ok)))
            if ok or rv.site is None:
                self.shift_rel_facts(st, rv, dest, dkey, facts)
            return
        if op == "div" or op == "rem":
            self.eval_division(inst, rv, a, b, tb, facts)
            return
        if op == "shl" or op == "shr":
            bits = ty.bits
            ok = b[0] >= 0 and b[1] < bits
            if self.checking:
                self.set_proven(inst, ok)
                if not ok and rv.site is not None:
                    self.report_p004(rv, b, bits)
            if not ok:
                return  # type bounds
            if op == "shl":
                facts.append(((), shl_iv(a, b, tb)))
            else:
                facts.append(((), shr_iv(a, b)))
            return
        if op == "and":
            facts.append(((), and_iv(a, b, tb)))
            return
        if op == "or" or op == "xor":
            facts.append(((), or_xor_iv(a, b, op == "or", tb)))
            return

    def shift_rel_facts(self, st: State, rv: cir.BinOp, dest: cir.Place, dkey: tuple[int, ...] | None,
                        facts: list) -> None:
        """``dest = src + c`` / ``src - c`` (``c`` a constant, no overflow):
        every relational fact of ``src`` -- and its copies, at distance 0 --
        holds for ``dest`` shifted by ``c`` (D-121), so ``i -= 1`` keeps
        ``i < xs.len`` as ``i + 1 < xs.len``, i.e. ``xs.len - i`` in ``[2, ...]``."""
        if dkey is None or dest.local in self.escaped:
            return
        op = rv.op
        src: cir.Operand | None = None
        c = 0
        if (op == "add" or op == "add_wrap") and isinstance(rv.rhs, cir.Const) and isinstance(rv.rhs.value, int):
            src = rv.lhs
            c = rv.rhs.value
        elif (op == "add" or op == "add_wrap") and isinstance(rv.lhs, cir.Const) and isinstance(rv.lhs.value, int):
            src = rv.rhs
            c = rv.lhs.value
        elif (op == "sub" or op == "sub_wrap") and isinstance(rv.rhs, cir.Const) and isinstance(rv.rhs.value, int):
            src = rv.lhs
            c = -rv.rhs.value
        if src is None:
            return
        k = self.tracked(src)
        if k is None:
            return
        rels: list = []
        for t, iv in self.rel_facts_of(st, k):
            rels.append((t, iv))
        for m in self.class_of(st, k):
            if m != k:
                rels.append((m, (0, 0)))
        # `t - dest = (t - src) - c`
        for t, iv in rels:
            if is_empty(iv) or (t[0] == dest.local and has_prefix(t[1], dkey)):
                continue
            if t[0] in self.escaped:
                continue
            facts.append(((REL_MARK, t[0]) + t[1], (iv[0] - c, iv[1] - c)))

    def eval_division(self, inst: cir.Assign, rv: cir.BinOp, a: tuple[int, int], b: tuple[int, int],
                      tb: tuple[int, int], facts: list) -> None:
        ty = rv.ty
        assert isinstance(ty, T.IntType)
        nonzero = not (b[0] <= 0 <= b[1])
        if not nonzero:
            if self.checking and rv.site is not None:
                self.report_p002(rv, b)
            return  # type bounds
        if ty.signed and a[0] <= ty.min and b[0] <= -1 <= b[1]:
            if self.checking and rv.site is not None:
                self.report_p003(rv, a, b)
            return
        if rv.op == "div":
            facts.append(((), div_iv(a, b)))
        else:
            facts.append(((), rem_iv(a, b)))

    def eval_compare(self, st: State, rv: cir.BinOp, facts: list, preds: list) -> None:
        a = self.operand_iv(st, rv.lhs)
        b = self.operand_iv(st, rv.rhs)
        if a is None or b is None:
            return
        if is_empty(a) or is_empty(b):
            facts.append(((), EMPTY))
            return
        op = rv.op
        # Normalize `gt` / `ge` to `lt` / `le` with swapped operands.
        lhs = rv.lhs
        rhs = rv.rhs
        if op == "gt" or op == "ge":
            lhs = rv.rhs
            rhs = rv.lhs
            t = a
            a = b
            b = t
            if op == "gt":
                op = "lt"
            else:
                op = "le"
        at = a
        bt = b
        af = a
        bf = b
        if op == "lt":
            at = meet_iv(a, (a[0], b[1] - 1))
            bt = meet_iv(b, (a[0] + 1, b[1]))
            af = meet_iv(a, (b[0], a[1]))
            bf = meet_iv(b, (b[0], a[1]))
        elif op == "le":
            at = meet_iv(a, (a[0], b[1]))
            bt = meet_iv(b, (a[0], b[1]))
            af = meet_iv(a, (b[0] + 1, a[1]))
            bf = meet_iv(b, (b[0], a[1] - 1))
        elif op == "eq" or op == "ne":
            at = meet_iv(a, b)
            bt = at
            af = exclude(a, b)
            bf = exclude(b, a)
        can_true = not is_empty(at) and not is_empty(bt)
        can_false = not is_empty(af) and not is_empty(bf)
        if op == "ne":
            t2 = can_true
            can_true = can_false
            can_false = t2
        lo = 0
        hi = 1
        if not can_false:
            lo = 1
        if not can_true:
            hi = 0
        if lo > hi:
            facts.append(((), EMPTY))
            return
        facts.append(((), (lo, hi)))
        ka = self.tracked(lhs)
        kb = self.tracked(rhs)
        if ka is None and kb is None:
            return
        yes: dict | None = {}
        no: dict | None = {}
        if not can_true:
            yes = None
        if not can_false:
            no = None
        pos = yes
        neg = no
        if op == "ne":
            pos = no
            neg = yes
        if pos is not None:
            self.add_facts(st, pos, ka, a, at)
            self.add_facts(st, pos, kb, b, bt)
        if neg is not None:
            self.add_facts(st, neg, ka, a, af)
            self.add_facts(st, neg, kb, b, bf)
        if ka is not None and kb is not None and ka != kb:
            # The relational fact `rhs - lhs` (D-121): `i < n` leaves `n - i`
            # in [1, ...] on the true edge and in [..., 0] on the false one.
            rk = (ka[0], rel_key(ka[1], kb))
            rcur = self.lookup(st, rk[0], rk[1])
            if rcur is not None and not is_empty(rcur):
                if op == "lt" or op == "le":
                    d = 1
                    if op == "le":
                        d = 0
                    if yes is not None:
                        add_fact(yes, rk, rcur, meet_iv(rcur, (d, rcur[1])))
                    if no is not None:
                        add_fact(no, rk, rcur, meet_iv(rcur, (rcur[0], d - 1)))
                elif op == "eq" or op == "ne":
                    if pos is not None:
                        add_fact(pos, rk, rcur, meet_iv(rcur, (0, 0)))
        if yes is not None and no is not None and len(yes) == 0 and len(no) == 0:
            return
        preds.append(((), Pred(yes, no)))

    def add_facts(self, st: State, facts: dict, k: tuple[int, tuple[int, ...]] | None, cur: tuple[int, int],
                  narrowed: tuple[int, int]) -> None:
        """A comparison narrowed the operand place ``k`` to ``narrowed``;
        every place of its class in ``State.same`` (the copies of one value:
        the root, and the places linked to it) gets the same fact."""
        if k is None:
            return
        add_fact(facts, k, cur, narrowed)
        if len(st.same) == 0:
            return
        root = st.same.get(k, k)
        members: list[tuple[int, tuple[int, ...]]] = []
        if root != k:
            members.append(root)
        for p in self.links_mentioning(st, root[0]):
            if p != k and st.same[p] == root:
                members.append(p)
        for m in members:
            mcur = self.lookup(st, m[0], m[1])
            if mcur is not None:
                add_fact(facts, m, mcur, meet_iv(mcur, narrowed))

    def eval_bool_op(self, st: State, rv: cir.BinOp, facts: list, preds: list) -> None:
        a = self.operand_iv(st, rv.lhs)
        b = self.operand_iv(st, rv.rhs)
        op = rv.op
        if a is None or b is None or is_empty(a) or is_empty(b):
            return
        if op == "and":
            lo = 0
            if a[0] == 1 and b[0] == 1:
                lo = 1
            hi = 0
            if a[1] == 1 and b[1] == 1:
                hi = 1
            facts.append(((), (lo, hi)))
            wt = meet_facts(self.bool_part(st, rv.lhs, True), self.bool_part(st, rv.rhs, True))
            wf = self.hull_facts(st, self.bool_part(st, rv.lhs, False), self.bool_part(st, rv.rhs, False))
        elif op == "or":
            lo = 0
            if a[0] == 1 or b[0] == 1:
                lo = 1
            hi = 0
            if a[1] == 1 or b[1] == 1:
                hi = 1
            facts.append(((), (lo, hi)))
            wt = self.hull_facts(st, self.bool_part(st, rv.lhs, True), self.bool_part(st, rv.rhs, True))
            wf = meet_facts(self.bool_part(st, rv.lhs, False), self.bool_part(st, rv.rhs, False))
        else:
            return
        if wt is not None and wf is not None and len(wt) == 0 and len(wf) == 0:
            return
        preds.append(((), Pred(wt, wf)))

    def hull_facts(self, st: State, ca: dict | None, cb: dict | None) -> dict | None:
        """Facts that hold if ``ca`` or ``cb`` holds (in state ``st``)."""
        if ca is None:
            return cb
        if cb is None:
            return ca
        res: dict = {}
        for place, iv in ca.items():
            jv = cb.get(place)
            if jv is None:
                continue
            cur = self.lookup(st, place[0], place[1])
            if cur is None:
                continue
            h = join_iv(meet_iv(cur, iv), meet_iv(cur, jv))
            if h != cur:
                res[place] = h
        return res

    # -- diagnostics -----------------------------------------------------------

    def report(self, code: str, site: cir.OpSite, message: str, label: str, help: str,
               notes: list[str]) -> None:
        if self.buf is not None:
            self.buf.append(("report", code, site, message, label, help, notes))
            return
        key = (code, site.span)
        if key in self.reported:
            return  # one source operation lowered several times (a `defer` body)
        self.reported.add(key)
        if site.help != "" and code == "P001":
            help = site.help
        self.diags.error(code, message, site.span, label=label, help=help,
                         notes=notes + self.unrolled_notes(code, site.span, message))

    def report_at(self, code: str, span: Span, message: str, label: str, help: str, notes: list[str]) -> None:
        if self.buf is not None:
            self.buf.append(("report_at", code, span, message, label, help, notes))
            return
        key = (code, span)
        if key in self.reported:
            return
        self.reported.add(key)
        self.diags.error(code, message, span, label=label, help=help,
                         notes=notes + self.unrolled_notes(code, span, message))

    def unrolled_notes(self, code: str, span: Span | None, message: str) -> list[str]:
        """The `comptime for` iterations of the block being checked, as
        notes (decisions D-161; one report per (code, span) already)."""
        if self.cur_block is None:
            return []
        more = iteration_notes(self.unrolled_seen, self.cur_block.iterations, code, span, message)
        if more is None:
            return []
        return more

    def length_text(self, st: State, length: cir.Operand | None) -> str:
        if length is None:
            return "of unknown length"
        if isinstance(length, cir.Const):
            return f"has {length.value} element{'' if length.value == 1 else 's'}"
        lv = self.operand_iv(st, length)
        if lv is None:
            return "has a length known only at run time"
        return f"has a length in {fmt_iv(lv)}"

    def report_p005_index(self, st: State, rv: cir.IndexRef, length: cir.Operand | None,
                          iv: tuple[int, int] | None) -> None:
        site = rv.site
        assert site is not None
        what = site.text
        if what == "":
            what = "the array"
        note = f"range analysis: the index lies in {fmt_iv(iv) if iv is not None else '(unknown)'}, and `{what}` " \
               f"{self.length_text(st, length)}"
        help = ("test the index first (`if i < xs.len { xs[i] }`), loop with `for i in 0..xs.len`, or use "
                "`xs.get(i)`, which returns a `?&T` (decisions D-119)")
        self.report_at("P005", site.span, f"index into `{what}` is not proven in range", "may be out of bounds",
                       help, [note])

    def report_p005_slice(self, st: State, rv: cir.MakeSlice, length: cir.Operand | None, first: bool,
                          second: bool) -> None:
        site = rv.site
        assert site is not None
        what = site.text
        if what == "":
            what = "the slice"
        sv = self.operand_iv(st, rv.start)
        ev = None
        if rv.end is not None:
            ev = self.operand_iv(st, rv.end)
        parts: list[str] = []
        if not first:
            parts.append("the start is not proven at most the end")
        if not second:
            parts.append(f"the end is not proven at most the length of `{what}`")
        note = (f"range analysis: the start lies in {fmt_iv(sv) if sv is not None else '(unknown)'}, the end in "
                f"{fmt_iv(ev) if ev is not None else '(unknown)'}, and `{what}` {self.length_text(st, length)}")
        help = ("test the bounds first (`if a <= b and b <= xs.len { xs[a..b] }`), or use `xs.slice(a, b)`, "
                "which returns a `?[]T` (decisions D-119)")
        self.report_at("P005", site.span, f"slice bounds of `{what}` are not proven in range: "
                       + " and ".join(parts), "needs start <= end <= length", help, [note])

    def report_p008(self, rv: cir.Cast, iv: tuple[int, int] | None, to: tuple[int, int]) -> None:
        site = rv.site
        assert site is not None
        what = site.text
        if what == "":
            what = "the value"
        note = (f"range analysis: the value lies in {fmt_iv(iv) if iv is not None else '(unknown)'}, but "
                f"`{rv.to_ty}` holds {fmt_iv(to)}")
        x = what
        if " " in x or x == "the value":
            x = "x"
        base = T.int_base(rv.to_ty)
        test = f"{x} >= {to[0]} and {x} <= {to[1]}"
        if base is not None and to[0] == base.min:
            test = f"{x} <= {to[1]}"
        elif base is not None and to[1] == base.max:
            test = f"{x} >= {to[0]}"
        help = f"test the value first (`if {test} {{ ... }}`), or keep the integer type (decisions D-120)"
        self.report_at("P008", site.span, f"`{what}` is not proven to lie in `{rv.to_ty}`", "may be out of range",
                       help, [note])

    def report_p001(self, rv: cir.BinOp, a: tuple[int, int], b: tuple[int, int],
                    exact: tuple[int, int], tb: tuple[int, int]) -> None:
        site = rv.site
        assert site is not None
        base = OP_TEXT.get(rv.op, site.text)
        help = (f"use the wrapping operator `{WRAP_OF[base]}`, `checked_{STEM_OF[base]}` or "
                f"`saturating_{STEM_OF[base]}` (decisions D-114)")
        note = (f"range analysis: the operands lie in {fmt_iv(a)} and {fmt_iv(b)}, so the result lies in "
                f"{fmt_iv(exact)}, but `{rv.ty}` holds {fmt_iv(tb)}")
        self.report("P001", site, f"`{site.text}` is not proven free of overflow", "may overflow", help, [note])

    def report_p002(self, rv: cir.BinOp, b: tuple[int, int]) -> None:
        site = rv.site
        assert site is not None
        what = OP_TEXT.get(rv.op, site.text)
        help = ("test the divisor first (`if d > 0 { x / d }`), or use `checked_div` / `checked_rem` "
                "(decisions D-114)")
        notes = [f"range analysis: the divisor lies in {fmt_iv(b)}"]
        assert isinstance(rv.ty, T.IntType)
        if rv.ty.signed and b[0] < 0 < b[1]:
            notes.append("an interval cannot exclude 0 from its middle: for a signed divisor `d != 0` proves "
                         "nothing, test `d > 0` or `d < 0`")
        if b[0] == 0 and b[1] == 0:
            self.report("P002", site, f"`{what}` by zero", "divisor is zero", help, notes)
            return
        self.report("P002", site, f"divisor of `{what}` is not proven nonzero", "may divide by zero", help, notes)

    def report_p003(self, rv: cir.BinOp, a: tuple[int, int], b: tuple[int, int]) -> None:
        site = rv.site
        assert site is not None
        what = OP_TEXT.get(rv.op, site.text)
        help = ("exclude MIN from the dividend or -1 from the divisor (`if d > 0 { x / d }`), or use "
                "`checked_div` / `checked_rem` (decisions D-114)")
        note = f"range analysis: the dividend lies in {fmt_iv(a)} and the divisor in {fmt_iv(b)}"
        self.report("P003", site, f"`{what}` is not proven free of `{rv.ty}` MIN / -1 overflow", "may overflow",
                    help, [note])

    def report_p004(self, rv: cir.BinOp, b: tuple[int, int], bits: int) -> None:
        site = rv.site
        assert site is not None
        name = "shl"
        if rv.op == "shr":
            name = "shr"
        help = (f"`{rv.ty}` shifts by 0 to {bits - 1}: test the amount first, or use `{name}_wrapping`, "
                "which masks it (decisions D-114)")
        note = f"range analysis: the shift amount lies in {fmt_iv(b)}"
        if b[0] == b[1]:
            msg = f"shift amount {b[0]} is not less than the bit width of `{rv.ty}` ({bits})"
            if b[0] < 0:
                msg = f"shift amount {b[0]} is negative"
            self.report("P004", site, msg, "shift amount out of range", help, [note])
            return
        if b[1] < 0:
            self.report("P004", site, "shift amount is negative", "shift amount out of range", help, [note])
            return
        msg = f"shift amount is not proven less than the bit width of `{rv.ty}` ({bits})"
        if b[0] < 0 and b[1] < bits:
            msg = "shift amount is not proven non-negative"
        elif b[0] < 0:
            msg = f"shift amount is not proven to lie in [0, {bits}) for `{rv.ty}`"
        self.report("P004", site, msg, "may shift out of range", help, [note])


CMP_OPS = {"eq", "ne", "lt", "le", "gt", "ge"}


def same_value_cast(rv: cir.Cast) -> bool:
    """A cast that keeps the value: between an integer type and a ``Range``
    of it, or two ``Range`` types of one integer type (D-120)."""
    fb = T.int_base(rv.from_ty)
    tb = T.int_base(rv.to_ty)
    if fb is None or tb is None or fb != tb:
        return False
    return isinstance(rv.from_ty, T.RangeType) or isinstance(rv.to_ty, T.RangeType)


def same_operand(a: cir.Operand, b: cir.Operand) -> bool:
    if isinstance(a, cir.Const) or isinstance(b, cir.Const):
        return False
    return a.place == b.place
OP_TEXT = {"add": "+", "sub": "-", "mul": "*", "div": "/", "rem": "%", "shl": "<<", "shr": ">>"}


def exclude(x: tuple[int, int], y: tuple[int, int]) -> tuple[int, int]:
    """``x`` without the single value of ``y`` (only at an end of ``x``)."""
    if is_empty(x) or y[0] != y[1]:
        return x
    c = y[0]
    if x[0] == c and x[1] == c:
        return EMPTY
    if x[0] == c:
        return (c + 1, x[1])
    if x[1] == c:
        return (x[0], c - 1)
    return x


def add_fact(facts: dict, k: tuple[int, tuple[int, ...]] | None, cur: tuple[int, int],
             narrowed: tuple[int, int]) -> None:
    if k is None or narrowed == cur:
        return
    old = facts.get(k)
    if old is not None:
        narrowed = meet_iv(old, narrowed)
    facts[k] = narrowed


def meet_facts(ca: dict | None, cb: dict | None) -> dict | None:
    """Facts that hold if both ``ca`` and ``cb`` hold."""
    if ca is None or cb is None:
        return None
    res = dict(ca)
    for place, iv in cb.items():
        old = res.get(place)
        if old is None:
            res[place] = iv
        else:
            res[place] = meet_iv(old, iv)
    return res


def fact_live(place: tuple[int, tuple[int, ...]], live: int) -> bool:
    """The place of a fact (both places of a relational one) is live."""
    if not (live >> place[0]) & 1:
        return False
    if REL_MARK not in place[1]:
        return True
    t = rel_target(place[1])
    return t is None or (live >> t[0]) & 1 == 1


def prune_facts(facts: dict | None, live: int) -> dict | None:
    """``facts`` without those on dead locals (the same dict if none)."""
    if facts is None:
        return None
    hit = False
    for place in facts:
        if not fact_live(place, live):
            hit = True
            break
    if not hit:
        return facts
    res: dict = {}
    for place, iv in facts.items():
        if fact_live(place, live):
            res[place] = iv
    return res


def fact_on(place: tuple[int, tuple[int, ...]], local: int, key: tuple[int, ...]) -> bool:
    """The fact on ``place`` is about ``(local, key)`` or a part of it (either
    side of a relational fact)."""
    if place[0] == local and has_prefix(place[1], key):
        return True
    return REL_MARK in place[1] and rel_into(place[1], local, key)


def kill_facts(facts: dict | None, local: int, key: tuple[int, ...]) -> dict | None:
    """``facts`` without those on ``(local, key)`` and its parts (the same
    dict when nothing is removed)."""
    if facts is None:
        return None
    hit = False
    for place in facts:
        if fact_on(place, local, key):
            hit = True
            break
    if not hit:
        return facts
    res: dict = {}
    for place, iv in facts.items():
        if fact_on(place, local, key):
            continue
        res[place] = iv
    return res


def same_gone(place: tuple[int, tuple[int, ...]], local: int, key: tuple[int, ...], live: int) -> bool:
    if local >= 0:
        return place[0] == local and has_prefix(place[1], key)
    return not (live >> place[0]) & 1


def rename_facts(facts: dict | None, src: int, skey: tuple[int, ...], dst: int, dprefix: tuple[int, ...],
                 dkey: tuple[int, ...]) -> dict | None:
    """Facts of a pred copied from ``src``'s parts to ``dst``'s: facts on
    ``src`` parts move to the matching ``dst`` parts, facts on other parts of
    ``dst`` (overwritten by the copy) are dropped."""
    if facts is None:
        return None
    res: dict = {}
    n = len(skey)
    for place, iv in facts.items():
        if rel_into(place[1], dst, dkey):
            continue  # about the overwritten part of ``dst``
        if place[0] == src and has_prefix(place[1], skey):
            res[(dst, dprefix + place[1][n:])] = iv
        elif place[0] == dst and has_prefix(place[1], dkey):
            continue
        else:
            res[place] = iv
    return res


def reverse_postorder(entry: cir.BasicBlock) -> list[cir.BasicBlock]:
    """Blocks reachable from ``entry`` in reverse postorder (iterative DFS).
    Successors are explored last first, so for ``br c, body, exit`` (every
    ``while`` / ``for`` header) the exit subtree finishes first and the loop
    body comes before the code after the loop in the order: the worklist
    then settles a loop before it propagates past it."""
    post: list[cir.BasicBlock] = []
    seen: set[int] = {entry.id}
    stack: list[tuple[cir.BasicBlock, int]] = [(entry, 0)]
    while len(stack) > 0:
        b, i = stack[len(stack) - 1]
        succs = b.successors
        if i < len(succs):
            stack[len(stack) - 1] = (b, i + 1)
            s = succs[len(succs) - 1 - i]
            if s.id not in seen:
                seen.add(s.id)
                stack.append((s, 0))
        else:
            stack.pop()
            post.append(b)
    post.reverse()
    return post
