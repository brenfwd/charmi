#!/usr/bin/env python3
"""Which ./ci.sh stages a change can affect (`./ci.sh --affected [BASE]`, decisions D-1479).

    uv run python tools/affected.py [--base REV] [--explain] [PATH...]

prints the affected stages, one line, space-separated (the names ./ci.sh gives them; `bootstrap` and
`bootstrap_full` are `./ci.sh --bootstrap`'s).  Without PATHs the paths are the change of the working tree
against BASE (default: the merge-base of HEAD and origin/master): committed, staged, unstaged and untracked.
`--explain` prints, per path, the rule it matched and its stages.

The map is RULES below, first match wins, and it is conservative: a path no rule names affects every stage
(UNKNOWN), and so does a change to the test machinery itself (ci.sh, tools/, scripts/, tests/run_tests.py, ...).
A rule narrows a path only where a grep of the test code shows which stages read it (the comments give the
evidence); a new reader of some path must widen its rule here, and tests/unit/test_affected.py checks the map's
shape.  `./ci.sh --affected` skips the stages not printed (`SKIP (not affected)` in its table); the post-push
master run (tools/master_ci.sh) runs every stage of every tier on each new origin/master, so what a narrow rule
misses is found there, after landing (D-1479's stated risk).
"""

from __future__ import annotations

import argparse
import fnmatch
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# ./ci.sh's full-tier stages, in its order, then the --bootstrap tier's two parts: `bootstrap` (the chain's HEAD
# charmc builds stage 2, which must equal it) and `bootstrap_full` (stage 3 and the stage-2 corpus: both implied by
# `bootstrap` plus a deterministic charmc and the full tier's corpus stage, so only their own inputs select them).
CI_STAGES = ("corpus", "cache_twice", "cross", "static", "std", "std_opt", "examples", "minecraft", "minecraft_load", "fmt", "llvm",
             "lsp", "vscode", "charmc", "performance")
BOOTSTRAP_STAGES = ("bootstrap", "bootstrap_full")
ALL = CI_STAGES + BOOTSTRAP_STAGES
EVERY_CI = CI_STAGES  # every full-tier stage, not the bootstrap tier
UNKNOWN = ALL

# (glob patterns, stages, why).  fnmatch globs on repo-relative paths with `/`; `**` is spelled `*` (fnmatch's `*`
# crosses `/`).  First match wins.
RULES: list[tuple[tuple[str, ...], tuple[str, ...], str]] = [
    # The test machinery: everything.
    (("ci.sh", "tools/*", "scripts/*", "bootstrap/*", "pyproject.toml", "uv.lock", "tests/run_tests.py",
      "tests/jobserver.py", "tests/procs.py", "tests/compiler.py", "tests/charmc/build.py", "tests/charmc/wasm_build.py",
      "tests/gitrepo.py"),
     ALL, "the test machinery or the toolchain"),
    # Documentation nobody reads, except these (grep of tests/, editors/vscode/test, tools/ for "docs"):
    (("docs/bootstrap.md",), ("corpus",), "tests/unit/test_bootstrap.py reads its fenced commands"),
    (("docs/spec.md",), ("corpus", "vscode", "performance"),
     "tests/unit/test_phase6d.py, editors/vscode/test (spec examples, keywords), tests/unit/test_std_perf.py"),
    (("docs/internals.md",), ("performance",), "tests/unit/test_std_perf.py's corpus"),
    (("docs/minecraft-protocol.md",), ("minecraft", "static"), "tests/minecraft/test_data.py (static runs it too)"),
    (("docs/*", "CLAUDE.md", "AGENTS.md"), (), "documentation"),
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
    (("charmc/*", "std/*"), EVERY_CI + ("bootstrap",), "the compiler or the standard library"),
    # The charmc stage's own scripts and goldens (tools/ci_charmc.sh; build.py is above).
    (("tests/charmc/bootstrap_corpus.py", "tests/known_failures.txt"), ("bootstrap_full",), "the stage-2 corpus"),
    (("tests/charmc/*",), ("charmc",), "the charmc stage's goldens and tools tests"),
    # The Minecraft server's protocol tests (tools/ci_static.sh runs them --static too).
    (("tests/minecraft/*",), ("minecraft", "minecraft_load", "static"), "examples/minecraft's tests"),
    # examples/minecraft: examples/check.py builds it, tests/minecraft and tests/lsp/test_minecraft.py drive it,
    # the static stage builds it --static, fmt checks the examples tree.
    (("examples/minecraft/*",), ("examples", "minecraft", "minecraft_load", "static", "fmt", "lsp"),
     "the Minecraft server"),
    # The other examples: examples/check.py, fmt, the unit tests that build examples/*.charmi (test_trap_audit,
    # test_phase5_1b, test_static, test_c_malloc, test_openssl, test_incremental, test_portability), the language
    # server's formatting tests, the fmt performance test's trees and tests/charmc's bindgen goldens.
    (("examples/*",), ("examples", "fmt", "corpus", "static", "lsp", "performance", "charmc"), "an example"),
    # The corpus: tests/run_tests.py, the cross corpus (tests/run), the static stage's programs, fmt's trees,
    # tests/charmc/golden.py's dumps, the language server's corpus test, the fmt performance test.
    (("tests/run/*", "tests/reject/*", "tests/test/*"),
     ("corpus", "cache_twice", "cross", "static", "fmt", "charmc", "lsp", "performance"), "the test corpus"),
    (("tests/fmt/*",), ("fmt", "corpus", "charmc", "lsp", "performance"), "the formatter's goldens"),
    # tests/unit: the corpus stage's shards; the cross and static stages run some of its classes; the
    # performance stage its @performance tests.
    (("tests/unit/test_cross.py", "tests/unit/test_wasm.py"), ("corpus", "cross", "static", "performance"),
     "the cross tests (test_wasm.py's corpus runs in the cross stage, D-1947)"),
    (("tests/unit/test_static.py", "tests/unit/test_static_pie.py", "tests/unit/test_openssl.py",
      "tests/unit/test_c_malloc.py", "tests/unit/test_phase7h.py"),
     ("corpus", "static", "performance"), "the static stage's tests"),
    (("tests/unit/test_*.py",), ("corpus", "performance"), "a unit test module"),
    (("tests/unit/*",), ("corpus", "cross", "static", "performance"), "a unit test helper"),
]


# D-1480: a change touching these needs the full gate (`gate.sh full`); any other may land on a smoke gate
# (`gate.sh smoke`), the full tier then running on master after the push.  The test machinery and the seed links,
# and charmc's target, link and backend files (tools/irhash.py's TARGET_SENSITIVE: what the x86-64 IR of the smoke
# gate's corpus cannot show).  Globs as in tools/irhash.py: `**` crosses `/`, `*` does not.
FULL_ONLY = ("ci.sh", "tools/**", "scripts/**", "bootstrap/**", "pyproject.toml", "uv.lock", "tests/run_tests.py",
             "tests/run_lsp.py", "tests/jobserver.py", "tests/procs.py", "tests/compiler.py", "tests/charmc/build.py",
             "tests/charmc/wasm_build.py")


def needs_full(paths: list[str]) -> list[str]:
    """The paths that need the full gate (FULL_ONLY, irhash.TARGET_SENSITIVE)."""
    sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
    import irhash
    globs = FULL_ONLY + tuple(irhash.TARGET_SENSITIVE)
    return [p for p in paths if irhash.matches(p, globs)]


# Stages ci.sh starts beside CI_STAGES: the charmc stage's build, the charmc-only tier's unit tests, GATE_TESTS.
EXTRA_STAGES = ("charmc_build", "charmc_unit", "lane_tests")
STAGE_LINE = re.compile(r'^\s*(?:start|maybe_start) ([a-z_]+) "([^"]+)"', re.MULTILINE)


def stage_labels(ci_text: str) -> dict[str, str]:
    """ci.sh's stage labels (its table's rows) and their stage names, from its `start` / `maybe_start` lines: what
    tools/master_ci.sh maps a failing row back to (`--stage-of`), so the map cannot drift from ci.sh."""
    return {label: name for name, label in STAGE_LINE.findall(ci_text)}


def match(path: str) -> tuple[tuple[str, ...], str]:
    """The stages ``path`` (repo-relative, `/`-separated) can affect, and why."""
    for globs, stages, why in RULES:
        for g in globs:
            if fnmatch.fnmatchcase(path, g):
                return stages, why
    return UNKNOWN, "no rule names it: every stage"


def affected(paths: list[str]) -> list[str]:
    """The union of the paths' stages, in ALL's order."""
    got: set[str] = set()
    for p in paths:
        got.update(match(p)[0])
    return [s for s in ALL if s in got]


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout


def changed_paths(base: str) -> list[str]:
    """Every path the working tree changes against ``base``: committed, staged, unstaged, untracked."""
    out = set(git("diff", "--name-only", "--no-renames", base).split("\n"))
    out.update(git("ls-files", "--others", "--exclude-standard").split("\n"))
    return sorted(p for p in out if p != "")


def default_base() -> str:
    return git("merge-base", "HEAD", "origin/master").strip()


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--base", default="", help="the revision to diff against (default: merge-base with origin/master)")
    ap.add_argument("--explain", action="store_true", help="print each path's rule and stages")
    ap.add_argument("--gate", action="store_true",
                    help="print `full` (with the paths that need it on stderr) or `smoke`: the gate the change needs")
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
            paths = changed_paths(base)
        except subprocess.CalledProcessError as e:
            print(f"affected.py: git failed ({e.stderr.strip()}): every stage", file=sys.stderr)
            print("full" if a.gate else " ".join(ALL))
            return 0
    if a.gate:
        full = needs_full(paths)
        for p in full:
            print(f"  {p}: needs the full gate", file=sys.stderr)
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
