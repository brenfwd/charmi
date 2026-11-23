"""Locations in std files: an `at fn NAME` expectation resolves to a line."""

from __future__ import annotations

import os

from .constants import CLOSERS, STD_CONST_RE, STD_DIR, STD_FN_RE, STD_PREFIX
from .util import read_source


def indent_of(line: str) -> int:
    return len(line) - len(line.lstrip(" "))


def is_code_line(line: str) -> bool:
    s = line.strip()
    return s != "" and not s.startswith("//") and not s.startswith("\\\\")


def starts_with_closer(line: str) -> bool:
    return line.lstrip()[:1] in CLOSERS and line.strip() != ""


def block_opener(lines: list[str], i: int) -> int:
    """``i``, or for a line that starts with a closer (`}`, `) T {`, `} else {`) the line that opened its
    block: the nearest code line above at the same indentation (std is formatted, so indentation is
    reliable)."""
    if not starts_with_closer(lines[i]):
        return i
    k = i - 1
    while k >= 0:
        if is_code_line(lines[k]) and indent_of(lines[k]) <= indent_of(lines[i]) and not starts_with_closer(lines[k]):
            return k
        k -= 1
    return i


def enclosing_fns(lines: list[str], i: int) -> str:
    """The dotted chain of the functions (and the named types around them) enclosing 0-based line ``i``
    (``""`` outside every function); a function's header and closing lines belong to it."""
    names: list[str] = []
    j = block_opener(lines, i)
    m = STD_FN_RE.match(lines[j])
    if m is not None:
        names.append(m.group(1))
    t = indent_of(lines[j])
    k = j - 1
    while k >= 0 and t > 0:
        if is_code_line(lines[k]) and indent_of(lines[k]) < t:
            k = block_opener(lines, k)
            m = STD_FN_RE.match(lines[k])
            if m is None and len(names) > 0:  # a const inside the function is not part of its name
                m = STD_CONST_RE.match(lines[k])
            if m is not None:
                names.append(m.group(1))
            t = indent_of(lines[k])
        k -= 1
    return ".".join(reversed(names))


class StdFile:
    """A std file's lines, the function chain enclosing each, and the chains of its functions."""

    def __init__(self, text: str) -> None:
        self.lines = text.split("\n")
        self.chains = [enclosing_fns(self.lines, i) for i in range(len(self.lines))]
        self.fns = sorted({self.chains[i] for i in range(len(self.lines)) if STD_FN_RE.match(self.lines[i])})

    def resolve(self, name: str) -> list[str]:
        """The function chains that ``name`` (a chain or a dotted suffix of one) names."""
        return [c for c in self.fns if c == name or c.endswith("." + name)]


_STD_FILES: dict[str, StdFile | None] = {}


def std_file(f: str) -> StdFile | None:
    """The StdFile of ``<std>/F`` (None if the standard library has no such file)."""
    if f not in _STD_FILES:
        try:
            _STD_FILES[f] = StdFile(read_source(os.path.join(STD_DIR, f[len(STD_PREFIX):])))
        except OSError:
            _STD_FILES[f] = None
    return _STD_FILES[f]


def normalize_location(f: str, line: int) -> int | str:
    """A reported diagnostic's location as an expectation spells it: for a line inside a function of a
    std file, the function chain; otherwise the line."""
    if not f.startswith(STD_PREFIX):
        return line
    sf = std_file(f)
    if sf is None or line < 1 or line > len(sf.lines) or sf.chains[line - 1] == "":
        return line
    return sf.chains[line - 1]


def resolve_std_location(f: str, code: str, loc: int | str, what: str) -> tuple[int | str, str]:
    """An expectation's location in std file ``f`` made canonical: ``fn NAME`` becomes the full chain,
    and the problem (TEST BUG) if there is one, else ``""``: no such file, a line out of range, a pinned
    line inside a function (it must be anchored), or a NAME that names no function or several."""
    sf = std_file(f)
    where = f"{what} {code} at {format_location(loc)} in {f}"
    if sf is None:
        return loc, f"{where}: no such file in the standard library"
    if isinstance(loc, int):
        if loc < 1 or loc > len(sf.lines):
            return loc, f"{where}: line out of range"
        chain = sf.chains[loc - 1]
        if chain != "":
            return loc, (f"{where}: the line is in a std function; anchor it so std edits do not move it "
                         f"(D-1482): `{code} at fn {chain} in {f}`")
        return loc, ""
    found = sf.resolve(loc)
    if len(found) == 1:
        return found[0], ""
    if len(found) == 0:
        return loc, f"{where}: no function `{loc}` in that file"
    return loc, f"{where}: `{loc}` names several functions; write one of " + ", ".join(found)


def format_location(loc: int | str) -> str:
    """``line 3`` or ``fn Box.new``."""
    if isinstance(loc, int):
        return f"line {loc}"
    return f"fn {loc}"
