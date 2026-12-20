"""`./x test --affected [REV]`: run only the compiler test modules a change can reach.

A test module is selected when its import closure holds a changed file: a module of compiler/src or std/ (imports
are `import a.b.c[.Name][ as X]`, resolved to the longest dotted prefix that names a file), or a file one of those
modules embeds with `@embed_file` / `@embed_dir` (compiler/target/embedded-std stands for std/).  A change that
every build sees (compiler/charmi.toml) selects every test module.  Files outside compiler/src and std/ select none.

The change set is the diff from the fork point of REV (default `rewrite@origin`) and the working copy to the working
copy, so it holds the lane's own commits and its uncommitted edits, not what landed on REV since the lane began.
Each selected module is printed with the chain of imports that reaches a changed file."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
from collections import deque
from dataclasses import dataclass, field

DEFAULT_BASE = "rewrite@origin"
# `charmi test FILE...` links one executable per file, each compiling that module's whole import closure (measured
# 2026-12-19: 3 cli/lsp modules took 408 s, about 2 min each), while the whole package is one executable whose build
# takes about 15 min (its uncached run of every test passed 30 min).  Up to this many modules run file by file;
# more build the whole package once and run only the selected modules' tests (`--filter "MODULE: "`).
PER_FILE_MAX = 6
PACKAGE_DIR = "compiler"
SOURCE_DIR = "compiler/src"
STD_DIR = "std"
EMBEDDED_STD = "compiler/target/embedded-std"  # the build step's copy of std/ (compiler/charmi.toml)
WHOLE_BUILD_INPUTS = ("compiler/charmi.toml",)  # a change here reaches every module

IMPORT = re.compile(r"^\s*(?:pub\s+)?import\s+([A-Za-z_][\w.]*)", re.MULTILINE)
EMBED = re.compile(r'^(?!\s*//).*@embed_(?:file|dir)\("([^"\\]+)"', re.MULTILINE)
TEST_BLOCK = re.compile(r'^\s*test\s+"', re.MULTILINE)


@dataclass
class Graph:
    """The modules of compiler/src and std/ (repository-relative paths), what each reads, and which hold tests."""
    deps: dict[str, set[str]] = field(default_factory=dict)  # module -> modules and files it imports or embeds
    tests: set[str] = field(default_factory=set)  # modules of compiler/src with a `test` block

    def rdeps(self) -> dict[str, set[str]]:
        back: dict[str, set[str]] = {}
        for module, used in self.deps.items():
            for dep in used:
                back.setdefault(dep, set()).add(module)
        return back


@dataclass
class Selection:
    """The test modules to run; `why` maps each to its import chain (test module first, changed file last)."""
    tests: list[str]
    why: dict[str, list[str]]
    everything: str = ""  # the changed file that selects every test module, if one did


def module_files(root: str, top: str) -> dict[str, str]:
    """dotted module name -> repository-relative path, for every .charmi file below ROOT/top (fixtures included:
    nothing imports them, they are only reached by embeds)."""
    found = {}
    prefix = "std." if top == STD_DIR else ""
    base = os.path.join(root, top)
    for folder, dirs, names in os.walk(base):
        dirs.sort()
        for name in names:
            if name.endswith(".charmi"):
                rel = os.path.relpath(os.path.join(folder, name), base)
                found[prefix + rel[: -len(".charmi")].replace(os.sep, ".")] = os.path.join(top, rel)
    return found


def resolve(dotted: str, modules: dict[str, str]) -> str:
    """The file the longest module prefix of an import path names ("" for none)."""
    parts = dotted.split(".")
    for end in range(len(parts), 0, -1):
        hit = modules.get(".".join(parts[:end]))
        if hit:
            return hit
    return ""


def embed_target(module: str, literal: str) -> str:
    """The repository-relative path an embed of `literal` in `module` reads, with the std copy mapped to std/."""
    path = os.path.normpath(os.path.join(os.path.dirname(module), literal))
    if path == EMBEDDED_STD or path.startswith(EMBEDDED_STD + os.sep):
        return STD_DIR + path[len(EMBEDDED_STD):]
    return path


def build_graph(root: str) -> Graph:
    modules = {**module_files(root, STD_DIR), **module_files(root, SOURCE_DIR)}
    graph = Graph()
    for path in modules.values():
        with open(os.path.join(root, path), encoding="utf-8", errors="replace") as f:
            text = f.read()
        used = {resolve(m.group(1), modules) for m in IMPORT.finditer(text)} - {"", path}
        used |= {embed_target(path, m.group(1)) for m in EMBED.finditer(text)}
        graph.deps[path] = used
        if path.startswith(SOURCE_DIR + "/") and TEST_BLOCK.search(text):
            graph.tests.add(path)
    return graph


def reaches(changed: str, node: str) -> bool:
    """Does a change of file `changed` touch `node` (the file itself, or a directory embed holding it)?"""
    return changed == node or changed.startswith(node.rstrip("/") + "/")


def select(graph: Graph, changed: list[str]) -> Selection:
    """The test modules whose closure holds a changed file, each with its shortest chain to one."""
    for path in changed:
        if path in WHOLE_BUILD_INPUTS:
            return Selection(sorted(graph.tests), {t: [t, path] for t in graph.tests}, everything=path)
    nodes = set(graph.deps) | {d for used in graph.deps.values() for d in used}
    back = graph.rdeps()
    toward: dict[str, str] = {}  # node -> the next node on its way to a changed file ("" at a changed one)
    queue: deque[str] = deque()
    for node in sorted(nodes):
        if any(reaches(c, node) for c in changed):
            toward[node] = ""
            queue.append(node)
    hit = {n: next(c for c in changed if reaches(c, n)) for n in toward}
    while queue:
        node = queue.popleft()
        for user in sorted(back.get(node, ())):
            if user not in toward:
                toward[user] = node
                queue.append(user)
    why = {}
    for test in sorted(t for t in graph.tests if t in toward):
        chain = [test]
        while toward[chain[-1]]:
            chain.append(toward[chain[-1]])
        if hit[chain[-1]] != chain[-1]:
            chain.append(hit[chain[-1]])
        why[test] = chain
    return Selection(sorted(why), why)


def changed_files(root: str, base: str) -> list[str]:
    """Files changed from the fork point of `base` and the working copy to the working copy (jj, else git)."""
    if os.path.isdir(os.path.join(root, ".jj")) and shutil.which("jj"):
        argv = ["jj", "diff", "--name-only", "--from", f"fork_point(({base}) | @)", "--to", "@"]
    else:
        git_base = base.replace("@origin", "") if "@" in base else base
        merge_base = subprocess.run(["git", "merge-base", "HEAD", f"origin/{git_base}"], cwd=root,
                                    capture_output=True, text=True, check=True).stdout.strip()
        argv = ["git", "diff", "--name-only", merge_base]
    done = subprocess.run(argv, cwd=root, capture_output=True, text=True, check=False)
    if done.returncode:
        raise SystemExit(f"x test --affected: {' '.join(argv)} failed:\n{done.stderr.strip()}")
    return sorted({line.strip() for line in done.stdout.splitlines() if line.strip()})


def module_filter(test: str) -> str:
    """The `charmi test --filter` text that matches exactly the tests of module file `test`: the start of their lines
    in the test table, `MODULE<tab>NAME` (compiler/src/driver/test/run.charmi `selected`)."""
    return os.path.relpath(test, SOURCE_DIR)[: -len(".charmi")].replace(os.sep, ".") + "\t"


def report(selection: Selection, changed: list[str], total: int) -> list[str]:
    """The lines that say what was selected and why."""
    lines = [f"x test --affected: {len(changed)} changed file(s), "
             f"{len(selection.tests)} of {total} test module(s) selected"]
    if selection.everything:
        lines.append(f"  every test module: {selection.everything} is read by every build")
        return lines
    for test in selection.tests:
        chain = selection.why[test]
        lines.append(f"  {test}" + ("" if len(chain) == 1 else "  <- " + " <- ".join(chain[1:])))
    return lines
