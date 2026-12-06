"""Which landing path a lane takes (`./x queue add`), decided from its diff against the trunk alone (never from what
its author says): `fast` when it cannot change what charmc compiles or how it is built, `optimistic` when the charmc
part of it is confined to the reviewed table OPTIMISTIC_PATHS below (or is a small change outside charmc's core),
else `gated`.  A fast or optimistic lane lands alone after its cheap checks (tools/coord/fast_lane.py); master-ci
reverts it when it breaks the trunk.

Gated paths: charmc/, bootstrap/, tests/charmc/, ci.sh, third_party/deps.toml, and the std modules charmc imports
(directly or through other std modules; a std file that is not a module counts when a module of charmc's sits in
its directory).  That std set is computed from charmc's own imports at the trunk, never hand-listed, and cached in
the queue directory under the tree ids of charmc/src and std at that commit.  Standard library only.
"""

from __future__ import annotations

import fnmatch
import json
import os
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import affected`
import affected  # noqa: E402
import queue_stats  # noqa: E402
import vcs  # noqa: E402  (tools/vcs.py)

FAST = "fast"
OPTIMISTIC = "optimistic"
GATED = "gated"
LANDS_ALONE = (FAST, OPTIMISTIC)  # the paths fast_lane.py lands, one lane at a time; GATED goes in batches
GATED_DIRS = ("charmc/", "bootstrap/", "tests/charmc/")
GATED_FILES = ("ci.sh", "third_party/deps.toml")
CHARMC_SOURCES = "charmc/src"
CACHE_FILE = "charmc-std.json"
QUEUE_LOG = "log"  # under the queue directory (cache_dir): the runner's events, DEMOTED lines among them

# The optimistic table (reviewed: a change here changes what lands without the full gate).  A gating path (see
# gated_paths) that matches a category's patterns is optimistic in that category; the first match wins, so the
# message-only files of sema are named before CORE_PATHS.  Patterns are fnmatch's: `*` crosses `/`.
OPTIMISTIC_PATHS = (
    # what charmc says, not what it accepts or emits: rendering, codes, `charmc explain`, help notes
    ("diagnostics", ("charmc/src/diagnostics.charmi", "charmc/src/diagnostics/*", "charmc/src/codes.charmi",
                     "charmc/src/explain.charmi", "charmc/src/sema/*_diag.charmi",
                     "charmc/src/sema/*report*.charmi", "charmc/src/sema/state_say.charmi",
                     "charmc/src/sema/coerce_help.charmi", "charmc/src/sema/templates_notes.charmi",
                     "charmc/src/frontend/resolve/import_help.charmi")),
    ("lsp", ("charmc/src/lsp/*",)),
    ("fmt", ("charmc/src/fmt.charmi", "charmc/src/fmt/*")),
    ("tools", ("charmc/src/tools/*",)),  # audit, docgen, the test runner, package commands, bindgen, fix
    ("cli", ("charmc/src/cli.charmi", "charmc/src/cli/*", "charmc/src/usage.charmi")),
    # charmc's tests and their data, not the harness that builds charmc (tests/charmc/wasm_build.py, golden.py, ...)
    ("tests", ("charmc/tests/*", "charmc/testdata/*", "tests/charmc/test_*.py", "tests/charmc/goldens/*")),
)
# Never optimistic, at any size: lowering, codegen, the build, the parser, the type system's core, the soundness checkers.
CORE_PATHS = (
    "charmc/src/backend/*", "charmc/src/middle/*", "charmc/src/build/*", "charmc/src/support/*", "charmc/src/main*",
    "charmc/src/frontend/lexer*", "charmc/src/frontend/parser*", "charmc/src/frontend/ast*",
    "charmc/src/checkers/borrow*", "charmc/src/checkers/linearity*",
    "charmc/src/sema/type*", "charmc/src/sema/coerce*", "charmc/src/sema/generics*", "charmc/src/sema/template*",
    "charmc/src/sema/layout*", "charmc/src/sema/nominal*", "charmc/src/sema/distinct*", "charmc/src/sema/*iface*",
    "charmc/src/sema/interface*", "charmc/src/sema/ct/*", "charmc/src/sema/ct_*", "charmc/src/sema/comptime*",
    "charmc/src/sema/hir*", "charmc/src/sema/state*", "charmc/src/sema/*_state.charmi", "charmc/src/sema/core.charmi",
    "charmc/src/sema/variants*", "charmc/src/sema/aggregates*", "charmc/src/sema/reflect*",
    "charmc/src/sema/intrinsics*", "charmc/src/sema/builtins*", "charmc/src/sema/*fold*", "charmc/src/sema/macro*",
)
# The rest of sema, the other checkers and name resolution: optimistic while the change is small.
SMALL = "small"
SMALL_PATHS = ("charmc/src/sema/*", "charmc/src/checkers/*", "charmc/src/frontend/resolve/*")
SMALL_FILES = 3  # at most this many SMALL files changed ...
SMALL_LINES = 60  # ... with at most this many lines added and removed in them together


def git(root: str, *argv: str, stdin: str | None = None) -> str:
    """Read-only plumbing through tools/vcs.py (a jj workspace reads the shared .git)."""
    return vcs.git(root, *argv, input=stdin).stdout


def files_at(root: str, rev: str, paths: list[str]) -> dict[str, str]:
    """`path -> text` of `paths` at `rev`, read with one `git cat-file --batch`."""
    if not paths:
        return {}
    done = subprocess.run(["git", f"--git-dir={vcs.git_dir(root)}", "cat-file", "--batch"], cwd=root, capture_output=True, check=False,
                          input="".join(f"{rev}:{p}\n" for p in paths).encode())
    out, texts, at = done.stdout, {}, 0
    for path in paths:
        end = out.index(b"\n", at)
        header = out[at:end].split()
        at = end + 1
        if len(header) < 3 or header[1] == b"missing":
            continue
        size = int(header[2])
        texts[path] = out[at:at + size].decode("utf-8", "replace")
        at += size + 1
    return texts


def charmc_std_modules(root: str, rev: str) -> set[str]:
    """The std module files (`std/a/b.charmi`) charmc/src imports at `rev`, through other std modules too."""
    std_files = [p for p in git(root, "ls-tree", "-r", "--name-only", rev, "--", "std").split() if p.endswith(".charmi")]
    modules = {"std." + p[len("std/"):-len(".charmi")].replace("/", "."): p for p in std_files}
    charmc = [p for p in git(root, "ls-tree", "-r", "--name-only", rev, "--", CHARMC_SOURCES).split()
              if p.endswith(".charmi")]
    texts = files_at(root, rev, charmc + std_files)
    frontier = set()
    for path in charmc:
        frontier |= affected.imported_std_modules(texts.get(path, ""), modules)
    seen: set[str] = set()
    while frontier:
        name = frontier.pop()
        if name not in seen:
            seen.add(name)
            frontier |= affected.imported_std_modules(texts.get(modules[name], ""), modules) - seen
    return {modules[name] for name in seen}


def cached_charmc_std(root: str, rev: str, cache_dir: str) -> set[str]:
    """charmc_std_modules at `rev`, cached in cache_dir/CACHE_FILE under the tree ids of charmc/src and std."""
    key = git(root, "rev-parse", f"{rev}:{CHARMC_SOURCES}", f"{rev}:std").split()
    key_text = " ".join(key)
    path = os.path.join(cache_dir, CACHE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("key") == key_text:
            return set(cached["modules"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    found = charmc_std_modules(root, rev)
    os.makedirs(cache_dir, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"key": key_text, "modules": sorted(found)}, f, indent=1)
    os.replace(path + ".tmp", path)
    return found


def gated_paths(paths: list[str], charmc_std: set[str]) -> list[str]:
    """The paths among `paths` that put a lane on the gated path."""
    std_dirs = {os.path.dirname(p) for p in charmc_std}
    return [p for p in paths
            if p.startswith(GATED_DIRS) or p in GATED_FILES or p in charmc_std
            or (p.startswith("std/") and not p.endswith(".charmi") and os.path.dirname(p) in std_dirs)]


def matches(path: str, patterns: tuple[str, ...]) -> bool:
    return any(fnmatch.fnmatchcase(path, pattern) for pattern in patterns)


def optimistic_category(path: str) -> str:
    """The OPTIMISTIC_PATHS category of a gating path, SMALL for the rest of sema outside CORE_PATHS, else ""."""
    for category, patterns in OPTIMISTIC_PATHS:
        if matches(path, patterns):
            return category
    return SMALL if matches(path, SMALL_PATHS) and not matches(path, CORE_PATHS) else ""


def decide(gating: list[str], lines: dict[str, int], demoted: set[str]) -> tuple[str, list[str]]:
    """(path, why) from the gating paths of a diff and its changed lines per path: FAST and [] with none;
    OPTIMISTIC and its categories when each is optimistic, the SMALL ones are within the limits and no category is
    demoted; else GATED and the paths or reasons that make it gated."""
    if not gating:
        return FAST, []
    core = [p for p in gating if not optimistic_category(p)]
    if core:
        return GATED, core
    categories = sorted({optimistic_category(p) for p in gating})
    small = [p for p in gating if optimistic_category(p) == SMALL]
    small_lines = sum(lines.get(p, 0) for p in small)
    if len(small) > SMALL_FILES or small_lines > SMALL_LINES:
        return GATED, small + [f"({len(small)} files, {small_lines} lines: over the small-change limit "
                               f"{SMALL_FILES} files, {SMALL_LINES} lines)"]
    down = [c for c in categories if c in demoted]
    if down:
        return GATED, [f"(category {c} demoted: ./x queue stats)" for c in down]
    return OPTIMISTIC, categories


def changed_lines(root: str, trunk: str, tip: str) -> dict[str, int]:
    """`path -> lines added + removed` of `trunk...tip` (a binary file counts 0)."""
    lines = {}
    for row in git(root, "diff", "--numstat", "--no-renames", f"{trunk}...{tip}").splitlines():
        added, removed, path = (row.split("\t", 2) + ["", ""])[:3]
        lines[path] = int(added) + int(removed) if added.isdigit() and removed.isdigit() else 0
    return lines


def demoted_categories(cache_dir: str) -> set[str]:
    """The optimistic categories the queue log has demoted (queue_stats.demoted)."""
    try:
        with open(os.path.join(cache_dir, QUEUE_LOG), encoding="utf-8") as f:
            return queue_stats.demoted(f.read().splitlines())
    except FileNotFoundError:
        return set()


def classify(root: str, trunk: str, tip: str, cache_dir: str) -> tuple[str, list[str]]:
    """(FAST, OPTIMISTIC or GATED, why: the optimistic categories, or what makes it gated) for the lane at `tip`
    against `trunk` (`trunk...tip`)."""
    lines = changed_lines(root, trunk, tip)
    gating = gated_paths(list(lines), cached_charmc_std(root, trunk, cache_dir))
    return decide(gating, lines, demoted_categories(cache_dir) if gating else set())
