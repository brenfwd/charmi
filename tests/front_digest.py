"""Does the back end leave the front end's output unchanged?  (The check
behind ``charmi0 build|test --variants``: one front end, several back ends;
decisions D-098.)

tests/run_tests.py builds every run and test case at -O0 and with the
variant flag sets of ./ci.sh from ONE front end.  That is only sound if the
back end never changes what the front end produced.  ``front_digest``
pickles the program's CIR, its HIR and its call graph (pickle walks every
object reachable from them, the types and comptime values included, so any
attribute set, list grown or dict filled shows) and hashes the bytes.  The
only state the back end may add is the layout memos of ``types``
(``EnumType.layout_cache`` / ``layout_known``, ``StructType.layout_info``):
a layout is a function of the type alone, computed the first time anyone
asks (sema for some types, codegen for others), so the digest leaves them
out and ``memo_problems`` instead recomputes every memo present and wants
the same layout.

Two users:

* tests/unit/test_variants.py's ``CodegenUnchangedTests`` digests every
  run/test case of the corpus in worker processes of its own (front end,
  then each flag set's back end without linking).
* ``tests/run_tests.py --check-front-unchanged`` (./ci.sh's full tier, whose
  unit stage then skips ``CodegenUnchangedTests`` with
  ``CHARMI_FRONT_DIGESTS=corpus``) checks the same during the corpus's own
  ``--variants`` compiles: ``install`` wraps ``driver.compile_variant`` in
  the compile process (tests/corpus_hooks.py), which digests the front end before
  its first back end and after each, and writes what it saw to a JSON file
  after every back end::

      {"fronts": [{"before": D, "sets": [[built, D], ...], "memos": [...]}]}

  ``judge`` reads it back.
"""

from __future__ import annotations

import copyreg
import hashlib
import json
import os
import pickle
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from charmi0 import driver  # noqa: E402
from charmi0 import types as T  # noqa: E402

# The layout memos (module docstring): left out of the digest, checked by
# ``memo_problems``.
MEMO_FIELDS: dict[type, tuple[str, ...]] = {
    T.EnumType: ("layout_cache", "layout_known"),
    T.StructType: ("layout_info",),
}

# pickle recurses over the nesting of the CIR/HIR.
PICKLE_RECURSION_LIMIT = 20000


class FrontPickler(pickle.Pickler):
    """Pickles like ``pickle`` but leaves out the layout memos, and lists
    the types that carry them (``self.memo_types``).  The memo types are
    reduced through a ``dispatch_table`` (looked up by exact type, as
    ``MEMO_FIELDS`` is), so every other object is pickled by the C pickler
    without a call back into Python: the same bytes as a
    ``reducer_override`` that returns ``NotImplemented`` for them, two or
    three times faster."""

    def __init__(self, f: object) -> None:
        super().__init__(f, protocol=5)
        self.memo_types: list[object] = []
        table = dict(copyreg.dispatch_table)
        for cls in MEMO_FIELDS:
            table[cls] = self.reduce_memo_type
        self.dispatch_table = table

    def reduce_memo_type(self, obj: object) -> object:
        names = MEMO_FIELDS[type(obj)]
        self.memo_types.append(obj)
        state = {k: v for k, v in vars(obj).items() if k not in names}
        return (copyreg.__newobj__, (type(obj),), state)


def front_digest(front: driver.FrontEnd) -> tuple[str, list[object]]:
    """A hash of everything the back end reads: the CIR, the HIR and the
    call graph (with all they reach), without the layout memos; and the
    types carrying those."""
    out = HashWriter()
    p = FrontPickler(out)
    limit = sys.getrecursionlimit()
    sys.setrecursionlimit(max(limit, PICKLE_RECURSION_LIMIT))
    try:
        p.dump((front.res.program, front.res.hprog, front.res.callgraph))
    finally:
        sys.setrecursionlimit(limit)
    return out.hash.hexdigest(), p.memo_types


class HashWriter:
    """A file the pickle is written to: hashed as it comes (the pickler
    writes it frame by frame), never held whole -- the same digest as
    hashing the pickle's bytes, without their memory (a std-heavy program
    pickles to 100 MB or more, in every compile of the corpus)."""

    def __init__(self) -> None:
        self.hash = hashlib.blake2b(digest_size=16)

    def write(self, data: bytes) -> int:
        self.hash.update(data)
        return len(data)


def memo_problems(types: list[object]) -> list[str]:
    """The layout memos that differ from a fresh computation."""
    out: list[str] = []
    for t in types:
        if isinstance(t, T.EnumType) and t.layout_known:
            fresh = T._compute_enum_layout(t)
            if fresh is None or pickle.dumps(vars(fresh)) != pickle.dumps(vars(t.layout_cache)):
                out.append(f"enum {t.name}: cached layout differs from a fresh one")
        elif isinstance(t, T.StructType) and t.layout_info is not None:
            cached = t.layout_info
            t.layout_info = None
            try:
                fresh = T.struct_layout_info(t)
            finally:
                t.layout_info = cached
            if (fresh.order, fresh.size, fresh.align) != (cached.order, cached.size, cached.align):
                out.append(f"struct {t.name}: cached layout differs from a fresh one")
    return out


def install(path: str) -> None:
    """In a compile process: digest every front end ``driver.compile_variant``
    is given (one whose CIR checkers passed) before its first back end and
    after each, writing the record (module docstring) to ``path`` after
    every back end.  The memos are checked after the last back end, as
    ``CodegenUnchangedTests`` does (the file always holds the latest)."""
    original = driver.compile_variant
    fronts: list[tuple[driver.FrontEnd, dict]] = []

    def compile_variant(front: driver.FrontEnd, v: driver.Variant) -> tuple[driver.Result, object]:
        if not front.ok:
            return original(front, v)
        rec = None
        for f, r in fronts:
            if f is front:
                rec = r
        if rec is None:
            rec = {"before": front_digest(front)[0], "sets": [], "memos": []}
            fronts.append((front, rec))
        res, diags = original(front, v)
        digest, types = front_digest(front)
        rec["sets"].append([bool(res.ok), digest])
        rec["memos"] = memo_problems(types)
        tmp = path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"fronts": [r for _f, r in fronts]}, f)
        os.replace(tmp, path)
        return res, diags

    driver.compile_variant = compile_variant  # type: ignore[assignment]


def judge(path: str, flag_sets: list[str]) -> tuple[bool, str]:
    """What ``install`` recorded at ``path`` for a compile with these
    ``--variants`` sets: (checked, problems) -- checked is False when no
    front end got to the back end (no record: nothing to compare, as
    ``CodegenUnchangedTests`` skips such a case); problems is "" when every
    set built and left the digest and the memos as they were."""
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except FileNotFoundError:
        return False, ""
    except (OSError, ValueError) as e:
        return True, f"cannot read the front-end digests: {e}"
    msgs: list[str] = []
    fronts = data.get("fronts", [])
    if len(fronts) == 0:
        return False, ""
    for rec in fronts:
        sets = rec["sets"]
        if len(sets) != len(flag_sets):
            msgs.append(f"{len(sets)} back ends ran, for {len(flag_sets)} flag sets")
        for flags, (built, digest) in zip(flag_sets, sets):
            label = flags if flags != "" else "-O0"
            if not built:
                msgs.append(f"`{label}`: the back end failed")
            if digest != rec["before"]:
                msgs.append(f"the back end at `{label}` changed the CIR/HIR (front-end digest)")
        for m in rec["memos"]:
            msgs.append(m)
    return True, "\n".join(msgs)


if __name__ == "__main__":
    sys.exit("tests/front_digest.py is a library (tests/corpus_hooks.py)")
