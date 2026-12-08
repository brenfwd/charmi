#!/usr/bin/env python3
"""Which ./ci.sh stages a change can affect (`./ci.sh --affected [BASE]`).

    uv run python tools/affected.py [--base REV] [--head REV] [--explain] [PATH...]

prints the affected stages, one line, space-separated (the names ./ci.sh gives them; `bootstrap` and
`bootstrap_full` are `./ci.sh --bootstrap`'s).  Without PATHs the paths are the change of the working tree
against BASE (default: the merge-base of HEAD and origin/<trunk>), or `BASE..HEAD` when `--head` is given.
`--explain` prints, per path, the rule it matched and its stages.
`--gate` prints `full` (with the paths that need it on stderr) or `smoke`.
`--ci-paths` prints the paths (one per line) that some CI stage can read, i.e. not pure documentation.
`--corpus-tests` prints the corpus tests (`run/x.charmi`, `reject/pkg/`, ...) whose import closure reaches a changed
std module, nearest first, capped (`--cap N`): the train's spot checks run them besides the lanes' own tests.
`--cache-mode` prints `full` when build-cache / driver files changed, else `smoke` (`--cache-smoke`).
"""

from __future__ import annotations

import argparse
import fnmatch
import glob
import hashlib
import os
import re
import subprocess
import sys

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I does not add the script's directory
from trunk import ORIGIN_TRUNK  # noqa: E402

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

CI_STAGES = (
    "corpus", "cache_twice", "cross", "static", "std", "std_opt", "pkg", "examples",
    "game_server", "game_server_load", "fmt", "llvm", "lsp", "vscode", "charmc", "performance",
)
BOOTSTRAP_STAGES = ("bootstrap", "bootstrap_full")
ALL = CI_STAGES + BOOTSTRAP_STAGES
EVERY_CI = CI_STAGES
UNKNOWN = ALL

# The bootstrap runs (`./ci.sh --bootstrap --affected`, the train's gate) only for a change to these or to charmc/:
# the compiler changed.  A std/ change does not run it (every other stage builds std's tests, and the gate builds
# HEAD's charmc from the wasm seed anyway); tools/master_ci.sh runs the bootstrap on every master.
BOOTSTRAP_INPUTS = (
    "ci.sh", "bootstrap/*", "third_party/*", "tests/charmc/wasm_build.py", "tools/wasm_seed.py",
    "tools/llvm_libc_wasm_build.py", "tools/wasi_shim/*", "tools/vendored.py", "tools/cache_entry.py", "tools/cbuild.py", "tools/cdep_build.py",
    "tools/deps.py", "tools/dep_patches.py", "tools/cheaders.py", "tools/embed_vendored.py", "tools/staticlink.py",
    "tools/targets.py", "tools/toolchain_index.py", "tools/llvm_*.py", "tools/*_build.py", "tools/bootstrap_diff.py",
    "tools/_common.py",
)

RULES: list[tuple[tuple[str, ...], tuple[str, ...], str]] = [
    # Developer tooling that no CI stage runs: only its own unit tests can see a change to it.
    (("tools/coord/queue_runner.py", "tools/coord/merge_queue.py", "tools/lint.py"), ("corpus",),
     "developer tooling (the merge queue, ./x lint): its unit tests"),
    # The ./x packages (Charmi's commands, the pinned xcli core, the .xcli plugin; x itself stays a machinery file
    # below): only their unit tests read them, and they run in `corpus`.
    (("tools/xcli/*", "tools/xcore/*", ".xcli/*"), ("corpus",),
     "tests/unit/test_xcli_*.py (the unit tests run in the corpus stage)"),
    # What builds charmc, and so the bootstrap: the seed, the LLVM pin and vendored libraries (third_party/),
    # the bootstrap scripts, the wasm route and the tools that build the static libraries.
    (BOOTSTRAP_INPUTS, ALL, "the seed, the LLVM pin or what builds charmc: everything, the bootstrap too"),
    # The rest of the test machinery: every stage but the bootstrap (it reads none of it).
    (("x", "Makefile", "tools/*", "pyproject.toml", "uv.lock", "tests/run_tests.py", "tests/corpus_runner/*",
      "tests/jobserver.py", "tests/procs.py", "tests/compiler.py", "tests/gitrepo.py"),
     CI_STAGES, "the test machinery (no bootstrap: it does not build charmc)"),
    # Documentation nobody reads, except these (grep of tests/, editors/vscode/test, tools/ for "docs"):
    (("docs/bootstrap.md",), ("corpus",), "tests/unit/test_bootstrap.py reads its fenced commands"),
    (("docs/spec/*",), ("corpus", "vscode", "performance"),
     "tests/unit/test_std_thread_sync.py, editors/vscode/test (spec examples, keywords), tests/unit/test_std_perf.py"),
    (("docs/internals/*",), ("performance",), "tests/unit/test_std_perf.py's corpus"),
    (("docs/minecraft-protocol.md",), ("game_server", "static"), "tests/minecraft/test_data.py (static runs it too)"),
    (("docs/*", "CLAUDE.md", "AGENTS.md", "README.md", ".agents/*", ".claude/*", ".gitignore"), (),
     "documentation"),
    # The editor extension: only its own tests read it (no test outside editors/ names it).
    (("editors/*",), ("vscode",), "the VS Code extension"),
    # The language server's tests (tests/run_lsp.py imports tests/run_tests.py, not the reverse).
    (("tests/lsp/*", "tests/run_lsp.py"), ("lsp",), "the language server's tests"),
    # The language server's own code: only `charmc lsp` runs it (no test outside tests/lsp starts it); charmc's
    # test blocks, fmt --check (the charmc tree) and the bootstrap build every file of charmc/src.
    (("charmc/src/lsp/*",), ("lsp", "vscode", "charmc", "fmt", "bootstrap"), "the language server in charmc"),
    # charmc's own test data and goldens: charmc's test blocks and tools goldens (tools/ci_charmc.sh), fmt's tree.
    (("charmc/tests/*", "charmc/testdata/*", "charmc/CONVENTIONS.md"), ("charmc", "fmt"), "charmc's test data"),
    # The compiler and the standard library: every stage (cross and static then narrow themselves by the
    # IR-hash oracle, tools/irhash.py).
    (("charmc/*",), EVERY_CI + ("bootstrap",), "the compiler"),
    (("std/*",), EVERY_CI, "the standard library (not the bootstrap: charmc/ and the seed decide it)"),
    (("pkg/*",), ("pkg", "corpus", "examples", "fmt", "lsp"), "a first-party package: its tests, its users"),
    # The charmc stage's own scripts and goldens (tools/ci_charmc.sh; build.py is above).
    (("tests/charmc/bootstrap_corpus.py", "tests/known_failures.txt"), ("bootstrap_full",), "the stage-2 corpus"),
    (("tests/charmc/*",), ("charmc",), "the charmc stage's goldens and tools tests"),
    # The Minecraft server's protocol tests (tools/ci_static.sh runs them --static too).
    (("tests/minecraft/*",), ("game_server", "game_server_load", "static"), "examples/minecraft's tests"),
    # examples/minecraft: examples/check.py builds it, tests/minecraft and tests/lsp/test_minecraft.py drive it,
    # the static stage builds it --static, fmt checks the examples tree.
    (("examples/minecraft/*",), ("examples", "game_server", "game_server_load", "static", "fmt", "lsp"),
     "the Minecraft server"),
    # The other examples.
    (("examples/*",), ("examples", "fmt", "corpus", "static", "lsp", "performance", "charmc"), "an example"),
    # The corpus.
    (("tests/run/*", "tests/reject/*", "tests/test/*"),
     ("corpus", "cache_twice", "cross", "static", "fmt", "charmc", "lsp", "performance"), "the test corpus"),
    (("tests/fmt/*",), ("fmt", "corpus", "charmc", "lsp", "performance"), "the formatter's goldens"),
    # tests/unit.
    (("tests/unit/test_cross.py", "tests/unit/test_wasm.py"), ("corpus", "cross", "static", "performance"),
     "the cross tests (test_wasm.py's corpus runs in the cross stage)"),
    (("tests/unit/test_static.py", "tests/unit/test_static_pie.py", "tests/unit/test_c_malloc.py", "tests/unit/test_platform_malloc.py"),
     ("corpus", "static", "performance"), "the static stage's tests"),
    (("tests/unit/test_*.py",), ("corpus", "performance"), "a unit test module"),
    (("tests/unit/*",), ("corpus", "cross", "static", "performance"), "a unit test helper"),
]

# Unified gate requirement (replaces unversioned gate_needed.sh).
FULL_ONLY = (
    "ci.sh", "x", "Makefile", "tools/**", "bootstrap/**", "pyproject.toml", "uv.lock",
    "tests/run_tests.py", "tests/corpus_runner/**", "tests/run_lsp.py", "tests/jobserver.py", "tests/procs.py", "tests/compiler.py",
    "tests/charmc/wasm_build.py",
)

# Pre-merge gates run `--cache-smoke` (~32 representative cases + debug + remote leg) unless one of these
# build-cache / driver / harness paths changed; `tools/master_ci.sh` always runs full `--cache-twice`.
CACHE_FULL_ONLY = (
    "ci.sh", "x", "tools/**", "bootstrap/**", "tests/run_tests.py",
    "tests/corpus_runner/**",
    "tests/charmc/test_buildcache.py", "tests/charmc/test_remote_cache.py",
    "charmc/src/build/buildcache.charmi", "charmc/src/build/buildstore.charmi", "charmc/src/build/remotecache.charmi",
    "charmc/src/build/driver.charmi", "charmc/src/build/driver/**", "charmc/src/cli.charmi", "charmc/src/cli/**",
    "charmc/src/main.charmi",
)


def _irhash():
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import irhash
    return irhash


# Developer tooling under tools/ that no CI stage runs and that has its own unit tests: the smoke gate (which
# runs those tests) is enough.  The gate itself (ci.sh, gate.sh, affected.py, the build and CI scripts) stays full.
DEV_TOOLING = ("tools/xcli/**", "tools/xcore/**", ".xcli/**", "tools/coord/queue_runner.py", "tools/coord/merge_queue.py",
               "tools/lint.py")


def needs_full(paths: list[str]) -> list[str]:
    """The paths that need the full gate (FULL_ONLY, irhash.TARGET_SENSITIVE), DEV_TOOLING excepted."""
    irhash = _irhash()
    globs = FULL_ONLY + tuple(irhash.TARGET_SENSITIVE)
    return [p for p in paths if irhash.matches(p, globs) and not irhash.matches(p, DEV_TOOLING)]


def needs_cache_full(paths: list[str]) -> list[str]:
    """The paths that require full `--cache-twice` during pre-merge `--affected` gates."""
    irhash = _irhash()
    return [p for p in paths if irhash.matches(p, CACHE_FULL_ONLY)]


EXTRA_STAGES = ("charmc_build", "charmc_unit", "lane_tests")
STAGE_LINE = re.compile(r'^\s*(?:start|maybe_start) ([a-z_]+) "([^"]+)"', re.MULTILINE)


def stage_labels(ci_text: str) -> dict[str, str]:
    return {label: name for name, label in STAGE_LINE.findall(ci_text)}


def match(path: str) -> tuple[tuple[str, ...], str]:
    for globs, stages, why in RULES:
        for g in globs:
            if fnmatch.fnmatchcase(path, g):
                return stages, why
    return UNKNOWN, "no rule names it: every stage"


def affected(paths: list[str]) -> list[str]:
    got: set[str] = set()
    for p in paths:
        got.update(match(p)[0])
    return [s for s in ALL if s in got]


# Corpus tests by import closure (w23 proposal 8): the std modules a change touches select the corpus tests that
# import them, directly or through other std modules.  charmc/ is not selectable: no corpus test imports it.
CORPUS_DIRS = ("run", "reject", "test")
CORPUS_MANIFEST = "charmi.toml"  # a directory holding one is one package test
DEFAULT_CAP = 40
IMPORT_LINE = re.compile(r"^\s*(?:pub\s+)?import\s+([A-Za-z_][\w.]*)", re.MULTILINE)


def std_module_files(root: str) -> dict[str, str]:
    """`std.a.b` -> `std/a/b.charmi` for every std module file, and `NAME.a` (`NAME` for NAME.charmi) -> `pkg/NAME/src/a.charmi` for every
    first-party package module (`web@toolchain` imports; the corpus units that use a package)."""
    modules = {}
    for dirpath, _, filenames in os.walk(os.path.join(root, "std")):
        for fn in filenames:
            if fn.endswith(".charmi"):
                rel = os.path.relpath(os.path.join(dirpath, fn), root).replace(os.sep, "/")
                modules["std." + rel[len("std/"):-len(".charmi")].replace("/", ".")] = rel
    for src in glob.glob(os.path.join(root, "pkg", "*", "src")):
        package = os.path.basename(os.path.dirname(src))
        for dirpath, _, filenames in os.walk(src):
            for fn in filenames:
                if fn.endswith(".charmi"):
                    rel = os.path.relpath(os.path.join(dirpath, fn), src).replace(os.sep, "/")
                    stem = rel[:-len(".charmi")].replace("/", ".")
                    modules[package if stem == package else f"{package}.{stem}"] = f"pkg/{package}/src/{rel}"
    return modules


def imported_std_modules(text: str, modules: dict[str, str]) -> set[str]:
    """The std modules a source imports: each import path cut back to its longest prefix that is a module
    (`std.fiber.Inbox` is the item Inbox of `std.fiber`)."""
    found = set()
    for path in IMPORT_LINE.findall(text):
        parts = path.split(".")
        for n in range(len(parts), 0, -1):
            if ".".join(parts[:n]) in modules:
                found.add(".".join(parts[:n]))
                break
    return found


def read_text(path: str) -> str:
    with open(path, encoding="utf-8", errors="replace") as f:
        return f.read()


def corpus_units(root: str) -> dict[str, list[str]]:
    """Every corpus test (a `.charmi` file or a package directory) -> the files that make it up."""
    units: dict[str, list[str]] = {}
    tests_dir = os.path.join(root, "tests")
    for kind in CORPUS_DIRS:
        base = os.path.join(tests_dir, kind)
        for dirpath, dirnames, filenames in os.walk(base):
            rel = os.path.relpath(dirpath, tests_dir).replace(os.sep, "/")
            if dirpath != base and CORPUS_MANIFEST in filenames:
                units[rel + "/"] = [os.path.join(d, f) for d, _, fs in os.walk(dirpath) for f in fs if f.endswith(".charmi")]
                dirnames[:] = []
                continue
            for fn in filenames:
                if fn.endswith(".charmi"):
                    units[f"{rel}/{fn}"] = [os.path.join(dirpath, fn)]
    return units


def import_distances(changed: set[str], modules: dict[str, str], root: str) -> dict[str, int]:
    """Every std module whose imports reach a changed one -> the length of the shortest import chain."""
    importers: dict[str, set[str]] = {}
    for name, file in modules.items():
        for dep in imported_std_modules(read_text(os.path.join(root, file)), modules):
            importers.setdefault(dep, set()).add(name)
    distance = {m: 0 for m in changed}
    frontier = sorted(changed)
    while frontier:
        following = []
        for m in frontier:
            for user in sorted(importers.get(m, ())):
                if user not in distance:
                    distance[user] = distance[m] + 1
                    following.append(user)
        frontier = following
    return distance


def corpus_tests_affected(paths: list[str], root: str = ROOT, cap: int = DEFAULT_CAP) -> list[str]:
    """The corpus tests whose import closure reaches a changed std module: ordered by import distance (a direct
    importer first), then by a hash of the name (a spread, not the alphabet's head), cut to ``cap``.  Deterministic."""
    modules = std_module_files(root)
    by_file = {file: name for name, file in modules.items()}
    changed = {by_file[p] for p in paths if p in by_file}
    if not changed:
        return []
    distance = import_distances(changed, modules, root)
    ranked = []
    for name, files in corpus_units(root).items():
        used = set().union(*(imported_std_modules(read_text(f), modules) for f in files))
        reach = [distance[m] for m in used if m in distance]
        if reach:
            ranked.append((min(reach), hashlib.sha1(name.encode()).hexdigest(), name))
    if len(ranked) > cap:  # the uncapped count, for the queue's log line
        print(f"closure: {len(ranked)} corpus test(s), capped to {cap}", file=sys.stderr)
    return [name for _, _, name in sorted(ranked)[:cap]]


def git(*args: str) -> str:
    import vcs  # tools/vcs.py: git or jj checkouts
    return vcs.git(ROOT, *args, check=True).stdout


def changed_paths(base: str, head: str = "") -> list[str]:
    """Every path changed against ``base``: either `base..head` when ``head`` is given, or working tree + untracked."""
    if head:
        out = set(git("diff", "--name-only", "--no-renames", base, head).split("\n"))
        return sorted(p for p in out if p != "")
    out = set(git("diff", "--name-only", "--no-renames", base).split("\n"))
    out.update(git("ls-files", "--others", "--exclude-standard").split("\n"))
    return sorted(p for p in out if p != "")


def default_base() -> str:
    return git("merge-base", "HEAD", ORIGIN_TRUNK).strip()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="", help=f"the revision to diff against (default: merge-base with {ORIGIN_TRUNK})")
    ap.add_argument("--head", default="", help="optional head revision to diff `base..head` instead of working tree")
    ap.add_argument("--explain", action="store_true", help="print each path's rule and stages")
    ap.add_argument("--gate", action="store_true",
                    help="print `full` (with the paths that need it on stderr) or `smoke`: the gate the change needs")
    ap.add_argument("--ci-paths", action="store_true",
                    help="print the changed paths that affect at least one stage (none: the change is documentation only)")
    ap.add_argument("--cache-mode", action="store_true",
                    help="print `full` when cache/driver files changed, else `smoke`")
    ap.add_argument("--corpus-tests", action="store_true",
                    help="print the corpus tests whose import closure reaches a changed std module (one per line)")
    ap.add_argument("--cap", type=int, default=DEFAULT_CAP, help="most tests --corpus-tests prints (default %(default)s)")
    ap.add_argument("--stage-of", metavar="LABEL", help="print the stage name of a ci.sh table label")
    ap.add_argument("paths", nargs="*")
    a = ap.parse_args(argv)
    if a.stage_of is not None:
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            labels = stage_labels(f.read())
        print(labels.get(a.stage_of.strip(), a.stage_of.strip().replace(" ", "_")))
        return 0
    if a.paths:
        paths = a.paths
    else:
        try:
            base = a.base or default_base()
            paths = changed_paths(base, a.head)
        except subprocess.CalledProcessError as e:
            print(f"affected.py: git failed ({e.stderr.strip()}): every stage", file=sys.stderr)
            if a.ci_paths:
                return 1
            print("full" if (a.gate or a.cache_mode) else " ".join(ALL))
            return 0
    if a.corpus_tests:
        print("\n".join(corpus_tests_affected(paths, cap=a.cap)))
        return 0
    if a.ci_paths:
        for p in paths:
            if match(p)[0]:
                print(p)
        return 0
    if a.gate:
        full = needs_full(paths)
        for p in full:
            print(f"  {p}: needs the full gate", file=sys.stderr)
        print("full" if full else "smoke")
        return 0
    if a.cache_mode:
        full = needs_cache_full(paths)
        print("full" if full else "smoke")
        return 0
    if a.explain:
        for p in paths:
            stages, why = match(p)
            print(f"  {p}: {' '.join(stages) or '(none)'} -- {why}", file=sys.stderr)
    print(" ".join(affected(paths)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
