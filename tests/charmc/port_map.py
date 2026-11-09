"""Writes tests/charmc/port_map.txt: which Phase 8 slice ports each top-level
function, class and method of charmi0 (phase 8b item 5, decisions D-486).

    uv run python tests/charmc/port_map.py           # add new defs, drop gone ones, keep the rest
    uv run python tests/charmc/port_map.py --seed    # assign every row again from the defaults

One row per definition: ``QUALNAME SLICE PYLINES IDSITE [# note]`` --
``module.func``, ``module.Class`` or ``module.Class.method``; the slice;
its length in lines; IDSITE ``-`` until 8c classifies the ``id()`` uses.
Every module of charmi0/ is listed except lsp/, fmt/, bindgen/ (never
ported), and ``parser.main`` / ``lexer.main`` (debugging entry points).  A
name defined twice is one row, the later definition's (noted).

The file is authoritative once written: a rerun keeps every existing
row's slice (edit it by hand to move a def) and assigns only new rows.
New rows get their module's default slice (``DEFAULTS``); sema.py,
comptime.py, codegen.py, lower.py and linearity.py are assigned by hand,
seeded from the names and ``a`` .. ``b`` ranges the 8h-8w checklists put in
backticks (a def no checklist names takes the slice of the def before it;
one two checklists name is printed as a conflict and takes the first),
callgraph.py by line (1-697 8u, the rest 8w), plus ``OVERRIDES``.
"""

from __future__ import annotations

import ast
import os
import re
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
SRC = os.path.join(ROOT, "charmi0")
OUT = os.path.join(HERE, "port_map.txt")
CHECKLISTS = os.path.join(ROOT, "docs", "checklists")

SKIP_DIRS = ("lsp", "fmt", "bindgen")
SKIP_MODULES = ("__init__", "astcache")
SKIP_NAMES = ("parser.main", "lexer.main")

SLICES = ("8b", "8c", "8d", "8e", "8f", "8g", "8h", "8i", "8j", "8k", "8l", "8m", "8n", "8o", "8p", "8q", "8r",
          "8s", "8t", "8u", "8v", "8w", "8x", "8y", "8z", "8za", "8cp", "tool")

# Whole-module defaults (the plan's slice table).
DEFAULTS = {
    "diagnostics": "8d", "lexer": "8d", "inputs": "8d",
    "ast": "8e", "parser": "8e",
    "types": "8f", "project": "8f", "targets": "8f", "csyms": "8f",
    "resolve": "8g", "hir": "8g",
    "sema": "8h", "mathfold": "8h", "patterns": "8k",
    "cir": "8m", "lower": "8m",
    "linearity": "8n", "borrow": "8n",
    "comptime": "8o", "simdfold": "8o", "macros": "8r", "reflect": "8r",
    "embed": "8t",
    "ranges": "8u", "callgraph": "8u",
    "codegen": "8v", "cabi": "8v", "debuginfo": "8w",
    "driver": "8x", "__main__": "8x", "testrun": "8x", "staticlink": "8x", "buildcache": "8x",
    "checkcache": "8x", "deps": "8x", "audit": "8x", "phases": "8x",
    # The tooling lane (charmi0's tools ported to charmc after 8za).
    "fmt": "tool", "fmt.doc": "tool", "fmt.trivia": "tool", "fmt.printer": "tool", "fmt.equiv": "tool",
    "fmt.cli": "tool",
    "bindgen": "tool", "bindgen.clang_env": "tool", "bindgen.emit": "tool", "bindgen.types": "tool", "bindgen.walk": "tool",
}
# Tool packages of charmi0 ported by the tooling lane: their modules are `PKG.MOD` (`__init__` is `PKG`).
TOOL_DIRS = ("fmt", "bindgen")
# The modules assigned by hand (seeded from the checklists).
BY_HAND = ("sema", "comptime", "codegen", "lower", "linearity")
# The command line 8b ports (charmc/src/cli.charmi; the rest of __main__ is 8x's).
OVERRIDES = {
    "__main__.CliArgs": "8b", "__main__.take_value": "8b", "__main__.parse_timeout": "8b",
    "__main__.parse_variants": "8b", "__main__.parse_args": "8b", "__main__.dump_flag": "8b",
    "__main__.check_dump_args": "8b", "__main__.check_variants_args": "8b", "__main__.check_search_dirs": "8b",
    "__main__.exit_status": "8b", "__main__.main": "8b", "__main__.main_inner": "8b",
    "comptime.f64_bits": "8m", "comptime.static_image": "8q", "comptime.write_image": "8q",
    "linearity.place_name": "8m", "linearity.auto_derefs": "8m", "linearity.closure_capture": "8m",
}
CALLGRAPH_SPLIT = 698  # callgraph.py 1-697 is 8u, the rest 8w (stack bounds)


class Def:
    def __init__(self, qual: str, module: str, name: str, line: int, lines: int):
        self.qual = qual
        self.module = module
        self.name = name  # the def's own name (`Class.method` for a method)
        self.line = line
        self.lines = lines
        self.note = ""


def module_files() -> list[tuple[str, str]]:
    """(module name, path) of every ported module, sorted."""
    out: list[tuple[str, str]] = []
    for fn in sorted(os.listdir(SRC)):
        if fn.endswith(".py") and fn[:-3] not in SKIP_MODULES:
            out.append((fn[:-3], os.path.join(SRC, fn)))
    for d in TOOL_DIRS:
        for fn in sorted(os.listdir(os.path.join(SRC, d))):
            if fn.endswith(".py"):
                name = d if fn == "__init__.py" else d + "." + fn[:-3]
                out.append((name, os.path.join(SRC, d, fn)))
    return out


def defs_of(module: str, path: str) -> list[Def]:
    """Top-level functions and classes and the classes' methods, in file
    order; a redefinition replaces the earlier row (noted)."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    found: dict[str, Def] = {}
    order: list[str] = []

    def add(qual: str, name: str, node: ast.AST) -> None:
        if qual in SKIP_NAMES:
            return
        line = node.lineno  # type: ignore[attr-defined]
        end = node.end_lineno or line  # type: ignore[attr-defined]
        n = end - line + 1
        if isinstance(node, ast.ClassDef):
            # A class's own lines: its body without the methods (their rows).
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    n -= (sub.end_lineno or sub.lineno) - sub.lineno + 1
        d = Def(qual, module, name, line, n)
        if qual in found:
            d.note = f"redefined (the def at line {found[qual].line} is shadowed)"
            order.remove(qual)
        found[qual] = d
        order.append(qual)

    for node in tree.body:
        if isinstance(node, (ast.FunctionDef, ast.AsyncFunctionDef)):
            add(module + "." + node.name, node.name, node)
        elif isinstance(node, ast.ClassDef):
            add(module + "." + node.name, node.name, node)
            for sub in node.body:
                if isinstance(sub, (ast.FunctionDef, ast.AsyncFunctionDef)):
                    add(module + "." + node.name + "." + sub.name, node.name + "." + sub.name, sub)
    out = [found[q] for q in order]
    out.sort(key=lambda d: d.line)
    return out


def all_defs() -> list[Def]:
    out: list[Def] = []
    for module, path in module_files():
        out.extend(defs_of(module, path))
    return out


# -- seeding from the checklists -------------------------------------------------------

WORD = re.compile(r"[A-Za-z_][A-Za-z0-9_]*")
RANGE = re.compile(r"`?([A-Za-z_][A-Za-z0-9_]*)`?\s*(?:\.\.|–)\s*`?([A-Za-z_][A-Za-z0-9_]*)`?")
# The slices whose checklists may claim a by-hand module's defs.
ALLOWED = {
    "sema": ("8h", "8i", "8j", "8k", "8l", "8q", "8r", "8s", "8t", "8u"),
    "comptime": ("8h", "8m", "8o", "8p", "8q", "8v"),
    "codegen": ("8v", "8w"),
    "lower": ("8m",),
    "linearity": ("8m", "8n"),
}


def distinctive(name: str) -> bool:
    """A def name that means that def when a checklist writes it (not an
    English word such as `range`)."""
    return "_" in name.strip("_") or len(name) >= 9


def checklist_text(key: str) -> str:
    for fn in sorted(os.listdir(CHECKLISTS)):
        if fn.startswith("phase" + key + "-"):
            with open(os.path.join(CHECKLISTS, fn), encoding="utf-8") as f:
                text = f.read()
            # Sentences saying what the slice does not port name other slices' defs.
            return re.sub(r"Not here:[^.]*\.", "", text)
    return ""


def mentions() -> dict[str, tuple[set[str], list[tuple[str, str]]]]:
    """Per slice 8h..8w: the names in backticks and the ``a`` .. ``b`` ranges."""
    out: dict[str, tuple[set[str], list[tuple[str, str]]]] = {}
    for key in SLICES[SLICES.index("8h"):SLICES.index("8w") + 1]:
        text = checklist_text(key)
        names = set(WORD.findall(text))
        ranges = RANGE.findall(text)
        out[key] = (names, ranges)
    return out


def seed(defs: list[Def], report: list[str]) -> dict[str, str]:
    """A slice for every def (module defaults, the checklists' mentions for
    the by-hand modules, callgraph's line split, OVERRIDES)."""
    got: dict[str, str] = {}
    ment = mentions()
    by_module: dict[str, list[Def]] = {}
    for d in defs:
        by_module.setdefault(d.module, []).append(d)
    for module, ds in by_module.items():
        default = DEFAULTS.get(module, "8x")
        if module == "callgraph":
            for d in ds:
                got[d.qual] = "8u" if d.line < CALLGRAPH_SPLIT else "8w"
            continue
        if module not in BY_HAND:
            for d in ds:
                got[d.qual] = default
            continue
        # Range mentions: every def between the two ends, in file order.
        ranged: dict[str, list[str]] = {}
        index: dict[str, int] = {}
        for k, d in enumerate(ds):
            index.setdefault(d.name.split(".")[-1], k)
            index.setdefault(d.name, k)
        allowed = ALLOWED.get(module, ())
        for key, (_, ranges) in ment.items():
            if key not in allowed:
                continue
            for a, b in ranges:
                ia = index.get(a.split(".")[-1])
                ib = index.get(b.split(".")[-1])
                if ia is None or ib is None or ib < ia or ib - ia > 60:
                    continue
                for k in range(ia, ib + 1):
                    ranged.setdefault(ds[k].qual, []).append(key)
        named: list[str] = []  # the slice of each def a checklist names, "" if none does
        for d in ds:
            short = d.name.split(".")[-1]
            cands: list[str] = []
            for key, (names, _) in ment.items():
                if key in allowed and short in names and distinctive(short) and not short.startswith("__"):
                    cands.append(key)
            for key in ranged.get(d.qual, []):
                if key not in cands:
                    cands.append(key)
            cands.sort(key=SLICES.index)
            if len(cands) > 1:
                report.append(f"conflict: {d.qual} named by {', '.join(cands)}; took {cands[0]}")
            named.append(cands[0] if len(cands) > 0 else "")
        # A def no checklist names takes the slice of the nearest named def
        # (by line; the earlier one on a tie), else the module's default.
        for k, d in enumerate(ds):
            if named[k] != "":
                got[d.qual] = named[k]
                continue
            best = default
            dist = -1
            j = k - 1
            while j >= 0:
                if named[j] != "":
                    best = named[j]
                    dist = d.line - ds[j].line
                    break
                j -= 1
            j = k + 1
            while j < len(ds):
                if named[j] != "":
                    if dist < 0 or ds[j].line - d.line < dist:
                        best = named[j]
                    break
                j += 1
            got[d.qual] = best
    for q, s in OVERRIDES.items():
        if q in got:
            got[q] = s
    return got


# -- the file --------------------------------------------------------------------------


def read_map(path: str = OUT) -> dict[str, list[str]]:
    """QUALNAME -> [SLICE, PYLINES, IDSITE, note]."""
    out: dict[str, list[str]] = {}
    try:
        with open(path, encoding="utf-8") as f:
            for line in f:
                s = line.rstrip("\n")
                if s.strip() == "" or s.startswith("#"):
                    continue
                body, _, note = s.partition("#")
                parts = body.split()
                if len(parts) >= 4:
                    out[parts[0]] = [parts[1], parts[2], parts[3], note.strip()]
    except OSError:
        pass
    return out


HEADER = """\
# Which Phase 8 slice ports each top-level function, class and method of
# charmi0 (phase 8b, decisions D-486): QUALNAME SLICE PYLINES IDSITE [# note].
# Written by tests/charmc/port_map.py; authoritative: move a def by editing
# its slice here (a rerun keeps it).  tests/charmc/check_port.py checks it
# against charmi0/ and charmc/ (one `// port: QUALNAME` per row of a done
# slice, no `not_ported("...")` naming one).  IDSITE: `-` until 8c.
"""


def write_map(defs: list[Def], slices: dict[str, str], ids: dict[str, str], path: str = OUT) -> None:
    lines = [HEADER]
    for d in defs:
        note = f"  # {d.note}" if d.note != "" else ""
        lines.append(f"{d.qual} {slices[d.qual]} {d.lines} {ids.get(d.qual, '-')}{note}\n")
    with open(path, "w", encoding="utf-8") as f:
        f.write("".join(lines))


def main(argv: list[str]) -> int:
    reseed = "--seed" in argv
    defs = all_defs()
    report: list[str] = []
    seeded = seed(defs, report)
    have = read_map()
    slices: dict[str, str] = {}
    ids: dict[str, str] = {}
    added = 0
    for d in defs:
        old = have.get(d.qual)
        if old is not None and not reseed:
            slices[d.qual] = old[0]
            ids[d.qual] = old[2]
        else:
            slices[d.qual] = seeded[d.qual]
            added += 1
    gone = [q for q in have if q not in slices]
    write_map(defs, slices, ids)
    for line in report:
        if reseed or len(have) == 0:
            print(line)
    totals: dict[str, int] = {}
    for d in defs:
        totals[slices[d.qual]] = totals.get(slices[d.qual], 0) + d.lines
    print(f"port_map: {len(defs)} rows ({added} assigned now, {len(gone)} removed)")
    print("port_map: lines per slice: " + ", ".join(f"{s} {totals[s]}" for s in SLICES if s in totals))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
