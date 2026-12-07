#!/usr/bin/env python3
"""10-second fail-fast preflight check for `./x preflight`, `ci.sh`, and `tools/coord/gate.sh`.

Catches the four high-frequency invariant slips BEFORE spending 3–10 minutes on `-O2` compiler builds and 12-way CI:
  1. Tracked files under `scratch/` (`git add -f scratch/...` leaks).
  2. Formatting violations (`charmc fmt --check`) using an already-cached `charmc` binary (~6 s).
  3. Frozen Wasm seed compatibility (`$STAGE1 check charmc/src/main.charmi --stdlib std`) whenever `charmc/`
     or `std/` changed without refreshing `bootstrap/charmc.wasm.gz` and the current tree does not yet have a cached
     `wasm-head` build (~35 s instead of failing mid-gate).

  4. Unconverted `var x = ..; defer x.deinit()` pairs in changed charmc/std files (`--fix` rewrites them).

Stdlib only (`python3 -I tools/preflight.py`).
"""

from __future__ import annotations

import argparse
import glob
import os
import subprocess
import sys
import tempfile
import time

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))  # python3 -I does not add the script's directory
import lint  # noqa: E402
import preflight_incr  # noqa: E402
import session_trailer  # noqa: E402
import vcs  # noqa: E402  (tools/vcs.py: git or jj checkouts)
sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "codemods"))
import defer_let  # noqa: E402
from trunk import ORIGIN_TRUNK  # noqa: E402
from xcli.common import stale_source  # noqa: E402

CHECKS = ("scratch", "trailer", "lint", "recipes", "defer-let", "fmt", "seed")  # `--only` names, in run order
FMT_TREES = ("std", "examples", "tests/run", "tests/reject", "tests/test", "tests/fmt", "charmc", "docs/by-example")


def _git(*args: str, root: str = ROOT) -> subprocess.CompletedProcess[str]:
    return vcs.git(root, *args)


def check_scratch_tracked(root: str = ROOT) -> list[str]:
    """Return any tracked paths under `scratch/` (must be empty)."""
    r = _git("ls-files", "scratch/*", "scratch/**", root=root)
    if r.returncode != 0:
        return []
    return sorted({ln.strip() for ln in r.stdout.splitlines() if ln.strip()})


def recipes_stale(root: str = ROOT) -> bool:
    """Is the generated vendored-recipe table (charmc's recipes.charmi) out of date with tools/cdep_build.py's inputs?"""
    import cdep_build
    path = os.path.join(root, os.path.relpath(cdep_build.RECIPES_PATH, cdep_build.ROOT))
    if not os.path.isfile(path):  # a tree without charmc's backend (a test's scratch repo) has no table to be stale
        return False
    with open(path, encoding="utf-8") as f:
        return f.read() != cdep_build.recipes_charmi()


def _newest_executable(patterns: list[str]) -> str:
    candidates: list[tuple[float, str]] = []
    for pat in patterns:
        for p in glob.glob(pat):
            if os.path.isfile(p) and os.access(p, os.X_OK):
                try:
                    candidates.append((os.path.getmtime(p), p))
                except OSError:
                    pass
    if not candidates:
        return ""
    candidates.sort(reverse=True)
    return candidates[0][1]


def find_cached_compiler(root: str = ROOT) -> tuple[str, bool]:
    """Return `(charmc_path, is_current_tree)` for fast formatting checks, or `("", False)` on a cold machine."""
    env_cc = os.environ.get("CHARMC", "")
    if env_cc and os.path.isfile(env_cc) and os.access(env_cc, os.X_OK):
        return env_cc, True

    # Check if exact current tree's wasm-head binary is already built
    try:
        sys.path.insert(0, os.path.join(root, "tools"))
        import chain_hash  # noqa: E402
        wh = chain_hash.wasm_head_hash(chain_hash.HEAD_LEVEL, root)
        cache_base = os.environ.get("CHARMI_WASM_HEAD", "") or os.path.join(
            os.environ.get("XDG_CACHE_HOME", "") or os.path.expanduser("~/.cache"),
            "charmi-chain", "wasm-head",
        )
        exact_wasm = os.path.join(cache_base, wh, "charmc")
        if os.path.isfile(exact_wasm) and os.access(exact_wasm, os.X_OK):
            return exact_wasm, True
    except Exception:  # noqa: BLE001
        pass

    # build/dev/charmc is this tree's only while no charmc/src file is newer: one built on another branch or an
    # older tree formats with another formatter (comptime-meta was bounced twice for that, 2026-11-15).
    dev_cc = os.path.join(root, "build", "dev", "charmc")
    if os.path.isfile(dev_cc) and os.access(dev_cc, os.X_OK) and not stale_source(dev_cc, root):
        return dev_cc, True

    home = os.path.expanduser("~")
    # tiers, the first with a compiler wins: this tree's, the gate's latest master build, then any cached chain
    # link (the newest of those can be a stale branch's, which cannot build the fmt plugin over this std)
    for tier in (
        [os.path.join(root, "build", "bin", "charmc"), os.path.join(root, "build", "wasm-bin", "*", "charmc")],
        [os.path.join(home, ".cache", "charmi-ci", "charmc-O2", "latest", "charmc")],
        [os.path.join(home, ".cache", "charmi-chain", "wasm-head", "*", "charmc"),
         os.path.join(home, ".cache", "charmi-chain", "wasm-stage1", "*", "charmc")],
    ):
        cached = _newest_executable(tier)
        if cached:
            return cached, False
    return "", False


def fmt_compiler(root: str) -> tuple[str, bool]:
    """`(charmc, current)` for the fmt check: a compiler proven to be this tree's, else this tree's dev build.

    A cached compiler of another tree may predate syntax the tree uses (`let x = r else |e|`) and reject correct
    files, so it is never used: `./x dev` builds one (incremental) and the lane's fmt is judged by it.  "" when
    that build fails too."""
    cc, current = find_cached_compiler(root)
    if cc and current:
        return cc, True
    import style_lint  # noqa: E402  (style_lint imports this module)
    print("preflight: no compiler proven to be this tree's; building one (./x dev)", file=sys.stderr)
    return style_lint.build_dev(root), True


def find_stage1_compiler(root: str = ROOT) -> str:
    """The stage-1 charmc of THIS tree's seed (bootstrap/charmc.wasm.txt), or "" when it is not cached yet.

    The cache is keyed by the seed's sha256 and the host; `wasm_bootstrap.sh --print-stage1` computes the
    key, so the compiler is the one the gate's `--stop-after head` build starts from.  Never "the newest cached
    one": that is a newer seed's compiler after a refresh, and accepts what this seed rejects."""
    script = os.path.join(root, "bootstrap", "wasm_bootstrap.sh")
    if not os.path.isfile(script):
        return ""
    with tempfile.TemporaryDirectory(prefix="preflight-stage1-") as out:
        r = subprocess.run(["sh", script, "--print-stage1", "--out", out], cwd=root,
                           stdout=subprocess.PIPE, stderr=subprocess.DEVNULL, text=True)
    path = r.stdout.strip().splitlines()[-1] if r.returncode == 0 and r.stdout.strip() else ""
    return path if path and os.access(path, os.X_OK) else ""


def exact_wasm_head_cached(root: str) -> bool:
    """True when the wasm-head charmc for exactly this tree is cached: stage 1 already compiled charmc/ and std/.

    Only the wasm-head build counts here (build/dev/charmc counts as current for fmt, not for seed compatibility)."""
    try:
        sys.path.insert(0, os.path.join(root, "tools"))
        import chain_hash  # noqa: E402
        head_hash = chain_hash.wasm_head_hash(chain_hash.HEAD_LEVEL, root)
    except Exception:  # noqa: BLE001
        return False
    cache_base = os.environ.get("CHARMI_WASM_HEAD", "") or os.path.join(
        os.environ.get("XDG_CACHE_HOME", "") or os.path.expanduser("~/.cache"),
        "charmi-chain", "wasm-head",
    )
    return os.access(os.path.join(cache_base, head_hash, "charmc"), os.X_OK)


def changed_files(base: str, root: str = ROOT) -> list[str]:
    if not base:
        r_mb = _git("merge-base", "HEAD", ORIGIN_TRUNK, root=root)
        base = r_mb.stdout.strip() if r_mb.returncode == 0 else ""
    paths: set[str] = set()
    if base:
        r = _git("diff", "--name-only", "--no-renames", base, root=root)
        if r.returncode == 0:
            paths.update(p for p in r.stdout.splitlines() if p)
    else:
        r = _git("status", "--porcelain", root=root)
        if r.returncode == 0:
            for ln in r.stdout.splitlines():
                if len(ln) > 3:
                    paths.add(ln[3:].strip())
    r_untracked = _git("ls-files", "--others", "--exclude-standard", root=root)
    if r_untracked.returncode == 0:
        paths.update(p for p in r_untracked.stdout.splitlines() if p)
    return sorted(paths)


DEFER_LET_TREES = ("charmc/src/", "std/")


def unconverted_defer_let(changed: list[str], root: str = ROOT, fix: bool = False) -> list[str]:
    """Changed charmc/std files that still hold a `var x = ..; defer x.deinit()` pair (tests/unit/test_codemod_defer_let.py
    fails on them in the gate); with `fix`, rewrites them in place and returns []."""
    left = []
    for rel in changed:
        path = os.path.join(root, rel)
        if not (rel.endswith(".charmi") and rel.startswith(DEFER_LET_TREES) and os.path.isfile(path)):
            continue
        with open(path) as f:
            new, n = defer_let.convert(f.read())
        if not n:
            continue
        if fix:
            with open(path, "w") as f:
                f.write(new)
            print(f"preflight: defer_let fixed {rel} ({n})")
        else:
            left.append(rel)
    return left


def without_skipped_lines(text: str) -> str:
    """fmt --check's output without its `skipped FILE` lines (one per `// fmt: ignore-file` test, ~150): they buried
    the real failure at the top of the queue's RED summary and `./x why` (2026-11-15)."""
    return "".join(line for line in text.splitlines(keepends=True) if not line.startswith("skipped "))


class Lap:
    """Per-check timing: `preflight: NAME N s` on stderr after each check that ran (the queue logs them as PREFLIGHT)."""

    def __init__(self, quiet: bool):
        self.quiet, self.last = quiet, time.monotonic()

    def done(self, name: str) -> None:
        now = time.monotonic()
        if not self.quiet:
            print(f"preflight: {name} {round(now - self.last)} s", file=sys.stderr)
        self.last = now


def run_fmt_check(cc: str, paths: list[str], root: str) -> bool:
    """`charmc fmt --check PATHS`: True when it found a file to fix (its report is printed)."""
    r = subprocess.run([cc, "fmt", "--check", *paths], cwd=root, capture_output=True, text=True)
    sys.stdout.write(r.stdout)
    sys.stderr.write(without_skipped_lines(r.stderr))
    return r.returncode != 0


def fmt_check(root: str, changed: list[str], skipped: list[str]) -> bool:
    """The fmt step; True when a file needs formatting.  Incremental when nothing the formatter depends on changed
    (preflight_incr): the trunk's compiler over the changed files not yet known good; else this tree's compiler over
    every tree."""
    incr = preflight_incr.fmt_incremental(changed, FMT_TREES, root)
    if incr:
        cc, sha, files = incr
        good = preflight_incr.PassedFiles("fmt", sha, root)
        todo = good.unchecked(files)
        if todo and run_fmt_check(cc, todo, root):
            return True
        good.record(todo)
        return False
    cc, _ = fmt_compiler(root)
    if not cc:
        skipped.append("fmt (no compiler of this tree and `./x dev` failed)")
        return False
    trees = [t for t in FMT_TREES if os.path.exists(os.path.join(root, t))]
    return bool(trees) and run_fmt_check(cc, trees, root)


def run_preflight(
    root: str = ROOT,
    base: str = "",
    skip_fmt: bool = False,
    skip_seed: bool = False,
    quiet: bool = False,
    fix: bool = False,
    only: set[str] | None = None,
) -> int:
    """`only`: run just these CHECKS (the eviction probes ask one question); None runs all."""
    t0 = time.monotonic()
    lap = Lap(quiet)

    def wanted(check: str) -> bool:
        return only is None or check in only

    # 1. Fail immediately if scratch/* is tracked in git index.
    tracked_scratch = check_scratch_tracked(root) if wanted("scratch") else []
    if wanted("scratch"):
        lap.done("scratch")
    if tracked_scratch:
        print(
            "preflight: FAIL: tracked files under scratch/ (remove with `git rm --cached "
            + " ".join(tracked_scratch[:5]) + "`):",
            file=sys.stderr,
        )
        for p in tracked_scratch:
            print(f"  {p}", file=sys.stderr)
        return 1

    # 1a. A new commit with a `Claude-Session:` trailer is a warning (the trailers are rewritten out of history later).
    trailers = session_trailer.offending_commits(root, base or ORIGIN_TRUNK) if wanted("trailer") else []
    if wanted("trailer"):
        lap.done("trailer")
    if trailers:
        print(f"preflight: WARNING: {session_trailer.refusal(trailers)}", file=sys.stderr)

    # 1b. The fast lint tests (./x lint): one FAIL line per failing check.
    if wanted("lint"):
        if lint.run_lint(root, quiet=True) != 0:
            print("preflight: FAIL: lint (run `./x lint`)", file=sys.stderr)
            return 1
        lap.done("lint")

    # 1b'. The generated vendored-recipe table matches deps.toml and the recipe files (a stale one fails master-ci).
    if wanted("recipes"):
        stale = recipes_stale(root)
        lap.done("recipes")
        if stale:
            print("preflight: FAIL: charmc/src/backend/staticlink/recipes.charmi is stale "
                  "(run `uv run python tools/cdep_build.py recipes`, or `./x regen`)", file=sys.stderr)
            return 1

    changed = changed_files(base, root)
    cc = ""

    # 1c. `var x = ..; defer x.deinit()` pairs the defer_let codemod would convert (a gate unit test fails on them).
    unconverted = unconverted_defer_let(changed, root, fix=fix) if wanted("defer-let") else []
    if wanted("defer-let"):
        lap.done("defer-let")
    if unconverted:
        print("preflight: FAIL: unconverted `var x = ..; defer x.deinit()` in " + ", ".join(unconverted)
              + f"\n  fix: python3 tools/codemods/defer_let.py {' '.join(unconverted)}   (or `./x preflight --fix`)",
              file=sys.stderr)
        return 1

    skipped: list[str] = []

    # 2. Fast formatting check using cached compiler (~6s across repo).
    run_fmt = wanted("fmt") and not skip_fmt
    if run_fmt:
        failed = fmt_check(root, changed, skipped)
        lap.done("fmt")
        if failed:
            print("preflight: FAIL: formatting check failed (fix with `./x fmt`)", file=sys.stderr)
            return 1

    # 3. Frozen Wasm seed compatibility check when charmc/ or std/ changed without refreshing the seed.
    charmc_or_std_changed = any(p.startswith(("charmc/", "std/")) for p in changed)
    seed_refreshed = "bootstrap/charmc.wasm.txt" in changed
    run_seed = wanted("seed") and not skip_seed and charmc_or_std_changed and not seed_refreshed
    if run_seed:
        # Skip if exact wasm-head binary for this tree already exists in cache (already compiled by stage1!).
        exact_wasm_cached = exact_wasm_head_cached(root)
        stage1 = find_stage1_compiler(root)
        if not stage1 and not exact_wasm_cached:
            skipped.append("seed compatibility check (this seed's wasm stage 1 compiler is not cached: `./x q -- sh bootstrap/wasm_bootstrap.sh --stop-after 1`)")
        if stage1 and not exact_wasm_cached:
            if not quiet:
                print(f"preflight: checking wasm-seed compatibility with {stage1} ...")
            # From the root, not charmc/: the seed would build charmc/charmi.toml's [fmt] plugins with a std lookup
            # that fails there; this check is about the seed's language, not the style rules.
            good = preflight_incr.PassedFiles("seed", stage1, root)
            todo = good.unchecked(preflight_incr.seed_entries(changed, root))
            failing = [e for e in todo if subprocess.run(
                [stage1, "check", e, "--stdlib", os.path.join(root, "std")], cwd=root).returncode != 0]
            if not failing:
                good.record([e for e in todo if e != preflight_incr.SEED_MAIN])
            if failing:
                print(
                    "preflight: FAIL: charmc/ or std/ uses a construct newer than the frozen Wasm seed "
                    "(bootstrap/charmc.wasm.txt); refresh the seed with `./x seed-step` or keep Phase A "
                    "in the seed's language",
                    file=sys.stderr,
                )
                return 1
        lap.done("seed")

    for what in skipped:
        print(f"preflight: SKIP {what}", file=sys.stderr)
    if not quiet:
        note = f", {len(skipped)} check(s) skipped" if skipped else ""
        print(f"preflight: ok ({time.monotonic() - t0:.1f} s{note})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    ap.add_argument("--root", default=ROOT, help="repository root")
    ap.add_argument("--base", default="", help="base git revision to diff against")
    ap.add_argument("--skip-fmt", action="store_true", help="skip fast fmt --check")
    ap.add_argument("--skip-seed", "--skip-stage1", dest="skip_seed", action="store_true",
                    help="skip wasm-stage1 seed compatibility check")
    ap.add_argument("--fix", action="store_true", help="apply autofixes (defer_let codemod) to changed files")
    ap.add_argument("--only", action="append", choices=CHECKS, metavar="CHECK",
                    help="run only this check (repeatable): " + ", ".join(CHECKS))
    ap.add_argument("-q", "--quiet", action="store_true", help="print only errors")
    a = ap.parse_args(argv)
    return run_preflight(a.root, base=a.base, skip_fmt=a.skip_fmt, skip_seed=a.skip_seed, quiet=a.quiet,
                         fix=a.fix, only=set(a.only) if a.only else None)


if __name__ == "__main__":
    sys.exit(main())
