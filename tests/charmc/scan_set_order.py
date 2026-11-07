"""Lists charmi0 code that iterates a set of non-string elements without
sorting it (phase 8c item 5, decisions D-605).

PYTHONHASHSEED only changes the hashes of str and bytes, so the hash-seed
diff (tests/charmc/hashseed.py) never sees the iteration order of a set of
ints, int tuples or objects: that order is CPython's hash order, which
charmc cannot reproduce.  Such an iteration must go through ``sorted(...)``
(or not reach output).  A *set name* is a variable, parameter or attribute
annotated ``set[...]`` / ``frozenset[...]`` / ``Set[...]`` whose element
type is not ``str`` / ``bytes``, or one assigned a ``set()`` call, a set
literal or a set comprehension without an annotation.  A *hit* is ``for x
in S``, a comprehension over ``S``, ``list(S)`` / ``tuple(S)`` /
``enumerate(S)`` / ``next(iter(S))`` / ``S.pop()``, where ``S`` is a set
name (``name`` or ``self.name``).  ``sorted(S)``, ``min`` / ``max`` /
``len`` / ``any`` / ``all`` / ``sum`` and membership tests are
order-free and never hits.

A hit that cannot reach output is listed in ``ALLOWED`` with the reason.

    uv run python tests/charmc/scan_set_order.py        # exit 1 on a new hit
"""

from __future__ import annotations

import ast
import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "charmi0")
SKIP_DIRS = ("lsp", "fmt", "bindgen")

# "file:function:name" -> why the iteration order cannot reach output.
ALLOWED: dict[str, str] = {
    "borrow.py:write_holds:new": "each element is added to a hold set; the result is a set",
    "borrow.py:loans_of:live": "a union into the result set",
    "borrow.py:reserved_loans:loans": "a filter into the result set",
    "ranges.py:union:b": "a set union",
    "ranges.py:scan_memory:ref_bases": "each element is added to the escaped set",
    "ranges.py:find_loops:seen": "collected into `order`, which is sorted",
}

STR_TYPES = ("str", "bytes")
SET_NAMES = ("set", "frozenset", "Set", "FrozenSet", "AbstractSet")
ORDER_FREE = ("sorted", "len", "min", "max", "any", "all", "sum", "frozenset", "set", "bool")


def set_elem_of(ann: ast.expr | None) -> str | None:
    """'str' / 'other' for a set annotation, None if not a set."""
    if ann is None:
        return None
    if isinstance(ann, ast.Constant) and isinstance(ann.value, str):
        try:
            ann = ast.parse(ann.value, mode="eval").body
        except SyntaxError:
            return None
    if isinstance(ann, ast.Subscript):
        base = ann.value
        name = base.attr if isinstance(base, ast.Attribute) else base.id if isinstance(base, ast.Name) else ""
        if name in SET_NAMES:
            sl = ann.slice
            if isinstance(sl, ast.Name) and sl.id in STR_TYPES:
                return "str"
            return "other"
    if isinstance(ann, ast.Name) and ann.id in SET_NAMES:
        return "other"
    if isinstance(ann, ast.BinOp):  # X | None
        return set_elem_of(ann.left) or set_elem_of(ann.right)
    return None


def is_set_value(v: ast.expr | None) -> bool:
    if isinstance(v, (ast.Set, ast.SetComp)):
        return True
    if isinstance(v, ast.Call) and isinstance(v.func, ast.Name) and v.func.id in ("set", "frozenset"):
        return True
    return False


def key_of(e: ast.expr) -> str | None:
    if isinstance(e, ast.Name):
        return e.id
    if isinstance(e, ast.Attribute) and isinstance(e.value, ast.Name) and e.value.id == "self":
        return "self." + e.attr
    return None


def collect(tree: ast.AST) -> tuple[set[str], set[str]]:
    """(non-string set names, string set names) of a module."""
    other: set[str] = set()
    strs: set[str] = set()
    for node in ast.walk(tree):
        target, ann, value = None, None, None
        if isinstance(node, ast.AnnAssign):
            target, ann, value = node.target, node.annotation, node.value
        elif isinstance(node, ast.Assign) and len(node.targets) == 1:
            target, value = node.targets[0], node.value
        elif isinstance(node, ast.arg):
            if set_elem_of(node.annotation) == "other":
                other.add(node.arg)
            elif set_elem_of(node.annotation) == "str":
                strs.add(node.arg)
            continue
        if target is None:
            continue
        k = key_of(target)
        if isinstance(target, ast.Attribute) and k is None:
            continue
        if k is None:
            continue
        kind = set_elem_of(ann)
        if kind == "str":
            strs.add(k)
        elif kind == "other":
            other.add(k)
        elif ann is None and is_set_value(value):
            other.add(k)
    # A name also used for a str set somewhere stays a candidate only if
    # never annotated str.
    return other - strs, strs


def scan_file(path: str) -> list[tuple[int, str, str]]:
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    mod_other, _ = collect(tree)
    attrs = {k for k in mod_other if k.startswith("self.")}
    hits: list[tuple[int, str, str]] = []
    for fn in ast.walk(tree):
        if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)):
            local, local_str = collect(fn)  # type: ignore[arg-type]
            names = ({k for k in local if not k.startswith("self.")} | attrs) - local_str
            hits += scan_scope(fn, names)
    return sorted(set(hits))


def scan_scope(tree: ast.AST, names: set[str]) -> list[tuple[int, str, str]]:
    hits: list[tuple[int, str, str]] = []
    parents: dict[int, ast.AST] = {}
    for node in ast.walk(tree):
        for ch in ast.iter_child_nodes(node):
            parents[id(ch)] = node

    def func_of(n: ast.AST) -> str:
        p = parents.get(id(n))
        while p is not None and not isinstance(p, (ast.FunctionDef, ast.AsyncFunctionDef)):
            p = parents.get(id(p))
        return p.name if p is not None else "<module>"

    def hit(n: ast.AST, k: str, what: str) -> None:
        hits.append((n.lineno, f"{func_of(n)}:{k}", what))

    for node in ast.walk(tree):
        if isinstance(node, (ast.For, ast.AsyncFor)):
            k = key_of(node.iter)
            if k in names:
                hit(node, k, f"for over {k}")
        elif isinstance(node, ast.comprehension):
            k = key_of(node.iter)
            if k in names:
                p = parents.get(id(node))
                # A set/frozenset built from a set, or an order-free reducer, is fine.
                if isinstance(p, ast.SetComp):
                    continue
                gp = parents.get(id(p)) if p is not None else None
                if isinstance(p, ast.GeneratorExp) and isinstance(gp, ast.Call) and isinstance(gp.func, ast.Name) \
                        and gp.func.id in ORDER_FREE:
                    continue
                hit(p if p is not None else node.iter, k, f"comprehension over {k}")
        elif isinstance(node, ast.Call):
            f = node.func
            if isinstance(f, ast.Name) and f.id in ("list", "tuple", "enumerate", "iter", "reversed", "zip") \
                    and node.args:
                for a in node.args:
                    k = key_of(a)
                    if k in names:
                        hit(node, k, f"{f.id}({k})")
            if isinstance(f, ast.Attribute) and f.attr == "pop" and not node.args:
                k = key_of(f.value)
                if k in names:
                    hit(node, k, f"{k}.pop()")
            if isinstance(f, ast.Attribute) and f.attr in ("extend", "join") and node.args:
                k = key_of(node.args[0])
                if k in names:
                    hit(node, k, f".{f.attr}({k})")
    return hits


def scan() -> list[str]:
    out: list[str] = []
    for dirpath, dirs, files in os.walk(SRC):
        dirs[:] = sorted(d for d in dirs if d not in SKIP_DIRS and d != "__pycache__")
        for name in sorted(files):
            if not name.endswith(".py"):
                continue
            path = os.path.join(dirpath, name)
            rel = os.path.relpath(path, SRC)
            for line, key, what in scan_file(path):
                full = f"{rel}:{key}"
                if full in ALLOWED:
                    continue
                out.append(f"charmi0/{rel}:{line}: {what} ({full})")
    return out


def main() -> int:
    hits = scan()
    for h in hits:
        print(h)
    if hits:
        print(f"scan_set_order: {len(hits)} unsorted iteration(s) over non-string sets (sort them, or add to ALLOWED "
              "with the reason they cannot reach output)")
        return 1
    print("scan_set_order: 0 hits")
    return 0


if __name__ == "__main__":
    sys.exit(main())
