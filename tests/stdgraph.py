"""Which std modules a Charmi program reaches through its `import std.*` lines (transitively, over std's files)."""

from __future__ import annotations

import functools
import os
import re

REPO = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
STD = os.path.join(REPO, "std")
STD_IMPORT = re.compile(r"^\s*(?:pub\s+)?import\s+std\.([\w.]+)", re.M)


def std_file(dotted: str) -> str | None:
    """The file of the longest prefix of `dotted` (after `std.`) that is a std module, else None."""
    parts = dotted.split(".")
    for n in range(len(parts), 0, -1):
        f = os.path.join(STD, *parts[:n]) + ".charmi"
        if os.path.isfile(f):
            return f
    return None


@functools.cache
def _imports(path: str) -> tuple[str, ...]:
    with open(path, encoding="utf-8") as f:
        text = f.read()
    found = (std_file(m.group(1)) for m in STD_IMPORT.finditer(text))
    return tuple(sorted({f for f in found if f is not None}))


def reaches(path: str, module: str) -> bool:
    """True when the program `path` imports std module `module` (e.g. "awslc"), directly or through std."""
    want = std_file(module)
    seen: set[str] = set()
    todo = list(_imports(os.path.abspath(path)))
    while todo:
        f = todo.pop()
        if f == want:
            return True
        if f in seen:
            continue
        seen.add(f)
        todo.extend(_imports(f))
    return False
