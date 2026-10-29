"""Pattern matrices: exhaustiveness and reachability of ``match`` arms and the
irrefutability of ``let`` patterns (decisions D-068).

Used by sema on typed, or-free HIR patterns (sema expands ``p | q`` into
alternatives first).  The algorithm is the classic usefulness check over a
pattern matrix (Maranget, "Warnings for pattern matching"): a row is a list
of patterns, one per column; each column has a type.

Constructors of a column type:

* enums and ``?*T``: one per variant, arity 1 if the variant has a payload;
* tuples and structs: one constructor whose arity is the element count;
* ``bool``: ``true`` / ``false``; 8-bit integers: their 256 values;
* every other type (wider integers, floats, references, ...) has infinitely
  many or opaque values: only a wildcard covers it.

A wildcard (``_`` or a binding) matches every constructor.  The match is
exhaustive iff the all-wildcard row is not useful after the last arm; the
search for that row yields a *witness*, a pattern text the arms miss
(``Some(Err(_))``, ``Color.Blue``, ``(_, false)``, ``3``).  An alternative is
unreachable iff it is not useful after the alternatives before it.

Uninhabited types (decisions D-073): a witness is always a value that can
exist (``inhabited``), so variants with an empty-enum payload need no arm;
reachability treats an empty enum as an opaque type, so an arm for such a
variant is allowed too.  ``seq_useful`` checks every alternative of a
``match`` in one batched pass (D-074).
"""

from __future__ import annotations

from . import hir
from . import types as T

# A column entry that matches anything (a `_` or a binding, or a sub-pattern
# introduced by specializing a wildcard).
WILD = None

# Integer types up to this many bits have a finite constructor set (their
# values); wider ones need a wildcard.
MAX_ENUMERATED_BITS = 8


def is_wild(p: hir.HPattern | None) -> bool:
    return p is None or isinstance(p, hir.HPatWild) or isinstance(p, hir.HPatBind)


def head_ctor(p: hir.HPattern) -> tuple:
    """The constructor at the root of the non-wildcard pattern ``p``."""
    if isinstance(p, hir.HPatLit):
        return ("lit", p.value)
    if isinstance(p, hir.HPatVariant):
        return ("variant", p.variant)
    if isinstance(p, hir.HPatTuple):
        return ("tuple", 0)
    if isinstance(p, hir.HPatStruct):
        return ("struct", 0)
    raise ValueError(f"not a constructor pattern: {type(p).__name__}")


def sub_patterns(p: hir.HPattern, arity: int) -> list:
    if isinstance(p, hir.HPatVariant):
        if arity == 0:
            return []
        return [p.sub]
    if isinstance(p, hir.HPatTuple):
        return list(p.elems)
    if isinstance(p, hir.HPatStruct):
        return list(p.fields)
    return []


class Ctor:
    """A constructor of a column type with the types of its sub-columns."""

    def __init__(self, key: tuple, subtypes: list[T.Type]):
        self.key = key
        self.subtypes = subtypes

    @property
    def arity(self) -> int:
        return len(self.subtypes)


def all_ctors(ty: T.Type) -> list[Ctor] | None:
    """Every constructor of ``ty``, or None if it has too many to list (only
    a wildcard covers it)."""
    if T.is_enum_like(ty):
        out: list[Ctor] = []
        k = 0
        while k < T.variant_count(ty):
            pt = T.variant_payload(ty, k)
            subs: list[T.Type] = []
            if pt is not None:
                subs.append(pt)
            out.append(Ctor(("variant", k), subs))
            k += 1
        return out
    if isinstance(ty, T.TupleType):
        return [Ctor(("tuple", 0), list(ty.elems))]
    if isinstance(ty, T.StructType):
        fts: list[T.Type] = []
        for f in ty.fields:
            fts.append(f.ty)
        return [Ctor(("struct", 0), fts)]
    if isinstance(ty, T.BoolType):
        return [Ctor(("lit", 0), []), Ctor(("lit", 1), [])]
    if isinstance(ty, T.IntType) and ty.bits <= MAX_ENUMERATED_BITS:
        vals: list[Ctor] = []
        v = ty.min
        while v <= ty.max:
            vals.append(Ctor(("lit", v), []))
            v += 1
        return vals
    if isinstance(ty, T.RangeType) and ty.hi - ty.lo <= (1 << MAX_ENUMERATED_BITS):
        # A small `Range(T, lo, hi)` is exhaustive with its values (D-120).
        rvals: list[Ctor] = []
        v = ty.lo
        while v < ty.hi:
            rvals.append(Ctor(("lit", v), []))
            v += 1
        return rvals
    return None


def column_ctors(rows: list[list]) -> list[tuple]:
    """Distinct constructors at the head of ``rows``, in order."""
    out: list[tuple] = []
    for row in rows:
        h = row[0]
        if is_wild(h):
            continue
        c = head_ctor(h)
        if c not in out:
            out.append(c)
    return out


def is_complete(present: list[tuple], ctors: list[Ctor] | None) -> bool:
    if ctors is None:
        return False
    for c in ctors:
        if c.key not in present:
            return False
    return True


def specialize(rows: list[list], key: tuple, arity: int) -> list[list]:
    out: list[list] = []
    for row in rows:
        h = row[0]
        rest = row[1:]
        if is_wild(h):
            out.append(wild_row(arity) + rest)
        elif head_ctor(h) == key:
            out.append(sub_patterns(h, arity) + rest)
    return out


def wild_row(n: int) -> list:
    out: list = []
    i = 0
    while i < n:
        out.append(WILD)
        i += 1
    return out


def default_rows(rows: list[list]) -> list[list]:
    out: list[list] = []
    for row in rows:
        if is_wild(row[0]):
            out.append(row[1:])
    return out


def all_wild(row: list) -> bool:
    for p in row:
        if not is_wild(p):
            return False
    return True


# ---------------------------------------------------------------------------
# Inhabitedness (decisions D-073)


def inhabited(ty: T.Type) -> bool:
    """False if no value of ``ty`` can exist: ``never``, an enum without
    variants, an enum whose every variant has an uninhabited payload, a
    tuple or struct with an uninhabited field, a non-empty array of an
    uninhabited element.  References and raw pointers are inhabited (a
    pointer is a value of its own), as is every other type."""
    return _inhabited(ty, {})


def _inhabited(ty: T.Type, memo: dict[int, bool]) -> bool:
    """``memo``: uid -> answer for the nominal types of this query (a type
    still being explored counts as inhabited: a by-value cycle is already
    T019, and assuming a value exists only asks for more arms).  Each
    nominal type is explored once, so a struct whose fields share a type
    at every level stays linear."""
    if isinstance(ty, T.NeverType):
        return False
    if isinstance(ty, T.EnumType):
        known = memo.get(ty.uid)
        if known is not None:
            return known
        memo[ty.uid] = True
        result = False
        for v in ty.variants:
            if v.payload is None or _inhabited(v.payload, memo):
                result = True
                break
        memo[ty.uid] = result
        return result
    if isinstance(ty, T.StructType):
        known2 = memo.get(ty.uid)
        if known2 is not None:
            return known2
        memo[ty.uid] = True
        result2 = True
        for f in ty.fields:
            if not _inhabited(f.ty, memo):
                result2 = False
                break
        memo[ty.uid] = result2
        return result2
    if isinstance(ty, T.TupleType):
        for e in ty.elems:
            if not _inhabited(e, memo):
                return False
        return True
    if isinstance(ty, T.ArrayType):
        return ty.length == 0 or _inhabited(ty.elem, memo)
    return True


def ctor_inhabited(c: Ctor) -> bool:
    for st in c.subtypes:
        if not inhabited(st):
            return False
    return True


# ---------------------------------------------------------------------------
# Usefulness (reachability, T023)
#
# Reachability counts the values of uninhabited types as if they existed
# (D-073): an arm that can only match such values (`Err(e) => match e {}` on
# `Never!T`) is allowed, but not required by exhaustiveness.  So here an
# empty enum is an opaque type (only a wildcard covers it), not a type whose
# empty constructor list is trivially complete.


def useful_ctors(ty: T.Type) -> list[Ctor] | None:
    ctors = all_ctors(ty)
    if ctors is not None and len(ctors) == 0:
        return None
    return ctors


class Item:
    """One row of a sequential usefulness problem: ``row`` (one entry per
    column) acts as a row for every later item; if ``query`` is set, the
    caller wants to know whether it is useful after the items before it."""

    def __init__(self, row: list, query: bool):
        self.row = row
        self.query = query


def seq_useful(items: list[Item], tys: list[T.Type]) -> list[bool]:
    """For each item ``j``: True if ``items[j].query`` and some value its row
    matches is matched by no row of ``items[:j]``.

    This is the usefulness check of Maranget's "Warnings for pattern
    matching", run for all items at once: at each column the items are
    grouped by their head constructor, so one specialization of the matrix
    serves every item with that head (checking the alternatives one by one
    against all earlier rows is quadratic in their number, D-074).  A row
    that is all wildcards makes everything after it useless."""
    n = len(items)
    res: list[bool] = []
    for _ in items:
        res.append(False)
    if n == 0:
        return res
    if len(tys) == 0:
        res[0] = items[0].query  # an earlier zero-column row covers everything
        return res
    # Items after the first all-wildcard row are useless.
    cut = n
    j = 0
    while j < n:
        if all_wild(items[j].row):
            cut = j + 1
            break
        j += 1
    any_query = False
    j = 0
    while j < cut:
        if items[j].query:
            any_query = True
        j += 1
    if not any_query:
        return res
    ty = tys[0]
    rest_tys = tys[1:]
    ctors = useful_ctors(ty)
    # complete[j]: the heads of items[:j] cover every constructor (only
    # matters for wildcard items).
    complete: list[bool] = []
    present: list[tuple] = []
    j = 0
    while j < cut:
        complete.append(is_complete(present, ctors))
        h = items[j].row[0]
        if not is_wild(h):
            c = head_ctor(h)
            if c not in present:
                present.append(c)
        j += 1
    # Which constructors need a specialized sub-problem: the heads of
    # concrete query items, and every constructor if a wildcard query item
    # sits after a complete prefix.
    keys: list[tuple] = []
    wild_complete_query = False
    wild_open_query = False
    j = 0
    while j < cut:
        it = items[j]
        if it.query:
            h = it.row[0]
            if is_wild(h):
                if complete[j]:
                    wild_complete_query = True
                else:
                    wild_open_query = True
            else:
                c = head_ctor(h)
                if c not in keys:
                    keys.append(c)
        j += 1
    if wild_complete_query and ctors is not None:
        for ct in ctors:
            if ct.key not in keys:
                keys.append(ct.key)
    for key in keys:
        subtypes = ctor_subtypes(ty, key)
        arity = len(subtypes)
        sub_items: list[Item] = []
        origin: list[int] = []
        j = 0
        while j < cut:
            it = items[j]
            h = it.row[0]
            if is_wild(h):
                sub_items.append(Item(wild_row(arity) + it.row[1:], it.query and complete[j]))
                origin.append(j)
            elif head_ctor(h) == key:
                sub_items.append(Item(sub_patterns(h, arity) + it.row[1:], it.query))
                origin.append(j)
            j += 1
        sub = seq_useful(sub_items, subtypes + rest_tys)
        k = 0
        while k < len(sub_items):
            if sub[k]:
                res[origin[k]] = True
            k += 1
    if wild_open_query:
        # A wildcard after an incomplete prefix: useful iff its tail is
        # useful against the earlier rows that start with a wildcard.
        sub_items2: list[Item] = []
        origin2: list[int] = []
        j = 0
        while j < cut:
            it = items[j]
            if is_wild(it.row[0]):
                sub_items2.append(Item(it.row[1:], it.query and not complete[j]))
                origin2.append(j)
            j += 1
        sub2 = seq_useful(sub_items2, rest_tys)
        k = 0
        while k < len(sub_items2):
            if sub2[k]:
                res[origin2[k]] = True
            k += 1
    return res


def useful(rows: list[list], v: list, tys: list[T.Type]) -> bool:
    """True if some value matched by the row ``v`` is matched by no row of
    ``rows`` (all rows and ``v`` have one entry per type in ``tys``)."""
    items: list[Item] = []
    for r in rows:
        items.append(Item(r, False))
    items.append(Item(v, True))
    return seq_useful(items, tys)[len(rows)]


def ctor_subtypes(ty: T.Type, key: tuple) -> list[T.Type]:
    if key[0] == "variant":
        pt = T.variant_payload(ty, key[1])
        if pt is None:
            return []
        return [pt]
    if key[0] == "tuple" and isinstance(ty, T.TupleType):
        return list(ty.elems)
    if key[0] == "struct" and isinstance(ty, T.StructType):
        out: list[T.Type] = []
        for f in ty.fields:
            out.append(f.ty)
        return out
    return []


def witness(rows: list[list], tys: list[T.Type]) -> list[str] | None:
    """Pattern texts (one per column) of values no row matches, or None if
    the rows are exhaustive.  Only inhabited values count (D-073): a column
    of an uninhabited type has no witness, and a constructor whose payload
    is uninhabited need not be covered."""
    if len(tys) == 0:
        if len(rows) == 0:
            return []
        return None
    for row in rows:
        if all_wild(row):
            return None
    ty = tys[0]
    if not inhabited(ty):
        return None
    present = column_ctors(rows)
    ctors = all_ctors(ty)
    if covers_inhabited(present, ctors):
        assert ctors is not None
        for c in ctors:
            if not ctor_inhabited(c):
                continue
            w = witness(specialize(rows, c.key, c.arity), c.subtypes + tys[1:])
            if w is not None:
                return [ctor_text(ty, c.key, w[:c.arity])] + w[c.arity:]
        return None
    w = witness(default_rows(rows), tys[1:])
    if w is None:
        return None
    head = "_"
    if len(present) > 0:
        head = missing_text(ty, present, ctors)
    return [head] + w


def covers_inhabited(present: list[tuple], ctors: list[Ctor] | None) -> bool:
    """Every constructor of the column that can hold a value is present."""
    if ctors is None:
        return False
    for c in ctors:
        if c.key not in present and ctor_inhabited(c):
            return False
    return True


def missing_text(ty: T.Type, present: list[tuple], ctors: list[Ctor] | None) -> str:
    """A constructor of ``ty`` that is not in ``present``, with wildcard
    sub-patterns; for a wide integer column a value not listed."""
    if ctors is not None:
        for c in ctors:
            if c.key not in present and ctor_inhabited(c):
                subs: list[str] = []
                i = 0
                while i < c.arity:
                    subs.append("_")
                    i += 1
                return ctor_text(ty, c.key, subs)
        return "_"
    if isinstance(ty, T.IntType):
        used: set[int] = set()
        for key in present:
            if key[0] == "lit":
                used.add(key[1])
        v = 0
        while v <= ty.max:
            if v not in used:
                return str(v)
            v += 1
        v = -1
        while v >= ty.min:
            if v not in used:
                return str(v)
            v -= 1
    return "_"


def ctor_text(ty: T.Type, key: tuple, subs: list[str]) -> str:
    if key[0] == "variant":
        vname = T.variant_name(ty, key[1])
        builtin = isinstance(ty, T.RawPtrType) or (isinstance(ty, T.EnumType) and ty.builtin != "")
        head = vname
        if not builtin and isinstance(ty, T.EnumType):
            head = ty.name + "." + vname  # `parse.Error.TooLong` for an inferred error set (D-124)
        if len(subs) == 0:
            return head
        inner = subs[0]
        pt = T.variant_payload(ty, key[1])
        if isinstance(pt, T.TupleType) and len(pt.elems) > 1 and inner.startswith("(") and inner.endswith(")"):
            return head + inner  # `V(a, b)` for the tuple payload `V((a, b))` (D-040)
        return head + "(" + inner + ")"
    if key[0] == "tuple":
        if len(subs) == 1:
            return "(" + subs[0] + ",)"
        return "(" + ", ".join(subs) + ")"
    if key[0] == "struct" and isinstance(ty, T.StructType):
        all_wild = True
        for s in subs:
            if s != "_":
                all_wild = False
        if all_wild:
            return ty.name + " { .. }"
        parts: list[str] = []
        i = 0
        while i < len(ty.fields):
            parts.append(ty.fields[i].name + ": " + subs[i])
            i += 1
        return ty.name + " { " + ", ".join(parts) + " }"
    if key[0] == "lit":
        if isinstance(ty, T.BoolType):
            if key[1] != 0:
                return "true"
            return "false"
        return str(key[1])
    return "_"


# ---------------------------------------------------------------------------
# Entry points


def missing_pattern(alternatives: list[hir.HPattern], ty: T.Type) -> str | None:
    """A pattern text for values of ``ty`` that none of ``alternatives``
    matches, or None if they are exhaustive."""
    rows: list[list] = []
    for p in alternatives:
        rows.append([p])
    w = witness(rows, [ty])
    if w is None:
        return None
    return w[0]


def unreachable_alternatives(alternatives: list[hir.HPattern], ty: T.Type) -> list[int]:
    """Indices of the alternatives that match no value the alternatives
    before them leave unmatched."""
    items: list[Item] = []
    for p in alternatives:
        items.append(Item([p], True))
    res = seq_useful(items, [ty])
    out: list[int] = []
    i = 0
    while i < len(alternatives):
        if not res[i]:
            out.append(i)
        i += 1
    return out
