#!/usr/bin/env python3
"""Micro-batch merge & bisect queue (`./x queue`).

Replaces giant 10-15 lane mega-waves with deterministic 1-4 lane micro-batches:
1. Validates each candidate ref and merges up to `--max-batch` (default 4) lanes with `--no-ff`
   (one merge commit per lane so `master-ci`'s first-parent bisect names the exact lane),
   resolving generated-file / log conflicts via `rebase_auto.sh`-equivalent rules.
2. Assigns any `docs/decisions/unassigned/*.md` notes and regenerates goldens/spec snapshots if needed.
3. Runs the gate (`tools/coord/gate.sh`, or `--gate-cmd` in tests).
4. If the batch gate fails and `len(batch) > 1`, automatically bisects the merged batch to isolate
   the offending lane(s) in `O(log k)` steps!
"""

from __future__ import annotations

import argparse
import os
import shlex
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import trunk`
from trunk import ORIGIN_TRUNK, TRUNK  # noqa: E402
sys.path.insert(0, COORD_DIR)
import merge_drivers  # noqa: E402
import vcs  # noqa: E402  (tools/vcs.py; the merges here run in the runner's own git worktree)
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))

AUTO_THEIRS_GLOBS = (
    "tests/charmc/goldens.txt",
    "editors/vscode/test/grammar/spec/",
)
APPEND_LOG_FILES = {"docs/decisions.md", "docs/backlog.md"}
# Decision drafts awaiting a number: trunk deleted or renumbered them, so a clash takes the trunk's side.
UNASSIGNED_PREFIX = "docs/decisions/unassigned/"
# Files whose clash is merged by tools/coord/merge_drivers.py (the git driver does it when installed; this covers a
# clone without it).
DRIVEN_FILES = {path: kind for kind, (path, _what) in merge_drivers.FILES.items()}


def _git(root: str, *args: str, check: bool = True) -> subprocess.CompletedProcess[str]:
    return vcs.git(root, *args, check=check)


def _is_generated(path: str) -> bool:
    return any(path == g or path.startswith(g) for g in AUTO_THEIRS_GLOBS)


def _resolve_merge_conflicts(root: str, base_sha: str) -> tuple[bool, list[str]]:
    conflicts = [p for p in _git(root, "diff", "--name-only", "--diff-filter=U").stdout.splitlines() if p]
    bad: list[str] = []
    for path in conflicts:
        if path == "docs/llm.md":
            has_base = _git(root, "cat-file", "-e", f"{base_sha}:docs/llm.md", check=False).returncode == 0
            if not has_base:
                _git(root, "rm", "-q", "-f", "--", path)
                continue
        if _is_generated(path):
            has_ours = _git(root, "cat-file", "-e", f"HEAD:{path}", check=False).returncode == 0
            if has_ours:
                _git(root, "checkout", "-q", "--ours", "--", path)
                _git(root, "add", "--", path)
            else:
                _git(root, "rm", "-q", "-f", "--", path)
            continue
        if path.startswith(UNASSIGNED_PREFIX):
            if _git(root, "cat-file", "-e", f"HEAD:{path}", check=False).returncode == 0:
                _git(root, "checkout", "-q", "--ours", "--", path)
                _git(root, "add", "--", path)
            else:
                _git(root, "rm", "-q", "-f", "--", path)
            continue
        if path in DRIVEN_FILES and _merge_with_driver(root, path, DRIVEN_FILES[path]):
            continue
        if path in APPEND_LOG_FILES:
            full = os.path.join(root, path)
            if os.path.isfile(full):
                with open(full, encoding="utf-8") as f:
                    lines = f.readlines()
                if not any(ln.startswith("|||||||") for ln in lines):
                    cleaned = [ln for ln in lines if not (ln.startswith("<<<<<<< ") or ln == "=======\n" or ln.startswith(">>>>>>> "))]
                    with open(full, "w", encoding="utf-8") as f:
                        f.writelines(cleaned)
                    _git(root, "add", "--", path)
                    continue
        bad.append(path)
    return len(bad) == 0, bad


def _stage(root: str, n: int, path: str) -> str | None:
    """The text of `path` at index stage N of a conflicted merge (1 base, 2 ours, 3 theirs); None when absent."""
    got = _git(root, "show", f":{n}:{path}", check=False)
    return got.stdout if got.returncode == 0 else None


def _merge_with_driver(root: str, path: str, kind: str) -> bool:
    """Settle a conflicted ratchet/baseline file with the merge driver's rules; False when a side deleted it."""
    base, ours, theirs = (_stage(root, n, path) for n in (1, 2, 3))
    if ours is None or theirs is None:
        return False
    try:
        merged = merge_drivers.merge_text(kind, base or "", ours, theirs)
    except ValueError:
        return False
    with open(os.path.join(root, path), "w", encoding="utf-8") as f:
        f.write(merged)
    _git(root, "add", "--", path)
    return True


def _is_auto_resolved(path: str) -> bool:
    """A conflict the train settles itself (`_resolve_merge_conflicts`): generated files, the append-only logs and
    the ratchet and style baseline (merge_drivers)."""
    return (_is_generated(path) or path in APPEND_LOG_FILES or path == "docs/llm.md" or path in DRIVEN_FILES
            or path.startswith(UNASSIGNED_PREFIX))


def _raw_conflicts(root: str, ours: str, theirs: str) -> list[str]:
    """Every file a merge of `theirs` into `ours` leaves conflicted (`git merge-tree`: no worktree, no index,
    nothing written but objects)."""
    done = _git(root, "merge-tree", "--write-tree", "--name-only", "--no-messages", ours, theirs, check=False)
    if done.returncode != 1:  # 0 is clean; anything else is an unusable ref, which the probe treats as no finding
        return []
    return [p for p in done.stdout.splitlines()[1:] if p]


def conflicting_files(root: str, ours: str, theirs: str) -> list[str]:
    """The files that merge leaves conflicted for a human: empty when it merges, or when only auto-resolved
    files clash."""
    return [p for p in _raw_conflicts(root, ours, theirs) if not _is_auto_resolved(p)]


def auto_resolved_files(root: str, ours: str, theirs: str) -> list[str]:
    """The clashing files of that merge the train settles itself."""
    return [p for p in _raw_conflicts(root, ours, theirs) if _is_auto_resolved(p)]


def probe_conflicts(root: str, lane_ref: str, base_ref: str, others: dict[str, str]) -> dict[str, list[str]]:
    """Test-merge `lane_ref` against `base_ref` and against each queued lane (`others`: name -> ref), each on its
    own.  Returns `{clash: files}`, the key `base_ref` or a lane name; a clash with nothing is left out."""
    # Only files the lane itself changed: merging the newer lane into an older one also conflicts where that one
    # clashes with master, which is not this lane's doing.
    base = _git(root, "merge-base", base_ref, lane_ref).stdout.strip()
    mine = set(_git(root, "diff", "--name-only", base, lane_ref).stdout.splitlines())
    found = {}
    for name, ref in {base_ref: base_ref, **others}.items():
        files = [p for p in conflicting_files(root, ref, lane_ref) if p in mine]
        if files:
            found[name] = files
    return found


def merge_lanes(root: str, base_ref: str, lanes: list[str]) -> tuple[bool, list[str], list[tuple[str, list[str]]]]:
    """Reset worktree to ``base_ref`` and `--no-ff` merge each lane that merges without code conflicts.
    Returns `(ok, merged_lanes, skipped_with_reasons)`."""
    base_sha = _git(root, "rev-parse", "--verify", f"{base_ref}^{{commit}}").stdout.strip()
    _git(root, "reset", "--hard", base_sha)
    merged: list[str] = []
    skipped: list[tuple[str, list[str]]] = []

    for lane in lanes:
        rc_sha = _git(root, "rev-parse", "--verify", f"{lane}^{{commit}}", check=False)
        if rc_sha.returncode != 0:
            skipped.append((lane, ["unknown revision"]))
            continue
        lane_sha = rc_sha.stdout.strip()
        # Reject tracked scratch/* files on the candidate lane immediately.
        scratch = [
            p for p in _git(root, "ls-tree", "-r", "--name-only", lane_sha, "--", "scratch").stdout.splitlines() if p
        ]
        if scratch:
            skipped.append((lane, [f"tracked scratch file: {scratch[0]}"]))
            continue
        if _git(root, "merge-base", "--is-ancestor", lane_sha, "HEAD", check=False).returncode == 0:
            continue
        m = _git(root, "merge", "--no-ff", "--no-commit", lane, check=False)
        if m.returncode != 0:
            ok_res, bad_files = _resolve_merge_conflicts(root, base_sha)
            if not ok_res:
                _git(root, "merge", "--abort", check=False)
                skipped.append((lane, bad_files))
                continue
        # Check if merge actually staged changes or if it was empty
        _git(root, "commit", "--no-edit", "-q", "-m", f"Merge {lane}", check=False)
        merged.append(lane)
    # A skipped lane that a later lane already contains (it merged and reconciled it) is merged after all.
    contained = [(lane, why) for lane, why in skipped if _is_merged(root, lane)]
    merged += [lane for lane, _ in contained]
    return True, merged, [entry for entry in skipped if entry not in contained]


def _is_merged(root: str, lane: str) -> bool:
    """Whether ``lane`` names a commit that HEAD already contains."""
    return _git(root, "merge-base", "--is-ancestor", lane, "HEAD", check=False).returncode == 0


def run_gate(root: str, base_ref: str, gate_cmd: str = "") -> tuple[bool, str]:
    if gate_cmd:
        p = subprocess.run(shlex.split(gate_cmd), cwd=root, capture_output=True, text=True)
        return p.returncode == 0, p.stdout + p.stderr
    sys.path.insert(0, COORD_DIR)
    import decisions  # noqa: E402
    decisions.assign_unassigned(root, commit=True)

    affected_py = os.path.join(root, "tools", "affected.py")
    mode = "smoke"
    if os.path.isfile(affected_py):
        base_sha = _git(root, "rev-parse", f"{base_ref}^{{commit}}").stdout.strip()
        head_sha = _git(root, "rev-parse", "HEAD").stdout.strip()
        gp = subprocess.run(
            [sys.executable, "-I", affected_py, "--gate", "--base", base_sha, "--head", head_sha],
            cwd=root, capture_output=True, text=True,
        )
        mode = "full" if gp.stdout.strip() == "full" else "smoke"
    gate_sh = os.path.join(COORD_DIR, "gate.sh")
    p = subprocess.run(["sh", gate_sh, mode], cwd=root, capture_output=True, text=True)
    out = p.stdout + p.stderr
    ok = p.returncode == 0 and ("=0 bootstrap=0" in out)
    return ok, out


def isolate_culprit(root: str, base_ref: str, lanes: list[str], gate_cmd: str = "") -> str | None:
    """Binary-search `lanes` (assuming `lanes` failed as a batch) to find the first failing lane."""
    if not lanes:
        return None
    if len(lanes) == 1:
        return lanes[0]
    lo = 1
    hi = len(lanes)
    while lo < hi:
        mid = (lo + hi) // 2
        merge_lanes(root, base_ref, lanes[:mid])
        ok, _ = run_gate(root, base_ref, gate_cmd=gate_cmd)
        if ok:
            lo = mid + 1
        else:
            hi = mid
    return lanes[lo - 1]


# Every ./x queue subcommand word (tests/unit/test_queue_runner.py: equal to queue_runner.SUBCOMMANDS).  A word missing
# here fell through to the lane-merging CLI below and merged the lane in the cwd (evict, 2026-11-27).
QUEUE_COMMANDS = ("add", "run", "list", "rm", "remove", "edit", "restart", "status", "status-page", "trunk-green", "stats", "promote", "evict")


def main(argv: list[str]) -> int:
    rest = [a for i, a in enumerate(argv) if not (a == "--root" or (i and argv[i - 1] == "--root"))]
    if rest and rest[0] in QUEUE_COMMANDS:  # the continuous queue: ./x queue add | run | list | rm | edit | restart | status | stats
        sys.path.insert(0, COORD_DIR)
        import queue_runner
        return queue_runner.main(rest)
    words = [a for a in rest if a in QUEUE_COMMANDS]
    if words:  # `queue lane restart` must not be a lane called restart
        print(f"queue: `{words[0]}` is a ./x queue subcommand, not a lane name (`./x queue {words[0]} ...`)", file=sys.stderr)
        return 2
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="worktree root (must be clean)")
    ap.add_argument("--target", default=ORIGIN_TRUNK, help=f"target base ref (default: {ORIGIN_TRUNK})")
    ap.add_argument("--max-batch", type=int, default=4, help="maximum lanes per micro-batch (default: 4)")
    ap.add_argument("--gate-cmd", default="", help="custom gate command (used by unit tests)")
    ap.add_argument("--dry-run", action="store_true", help="check mergeability and batch plan without gating/merging")
    ap.add_argument("--push", action="store_true", help=f"push green batch to origin HEAD:{TRUNK}")
    ap.add_argument("lanes", nargs="+", help="candidate lane branches/refs to merge")
    args = ap.parse_args(argv)

    root = args.root
    if not root:  # never the cwd's checkout: this resets it hard and merges into it
        print("queue: the lane-merging CLI needs --root DIR, a clean integration worktree (did you mean `./x queue "
              "add|rm|evict|list ...`?)", file=sys.stderr)
        return 2

    dirty = _git(root, "status", "--porcelain", "--untracked-files=no").stdout.strip()
    if dirty:
        print("queue: worktree has uncommitted tracked changes; run in a clean integration worktree", file=sys.stderr)
        return 2

    batch_candidates = args.lanes[: max(1, args.max_batch)]
    orig_head = _git(root, "rev-parse", "HEAD").stdout.strip()

    if args.dry_run:
        try:
            _, merged, skipped = merge_lanes(root, args.target, batch_candidates)
            print(f"queue (dry-run): {len(merged)} mergeable: {' '.join(merged) or '(none)'}")
            for ln, why in skipped:
                print(f"  skipped {ln}: {', '.join(why)}")
            return 0 if merged or not skipped else 1
        finally:
            _git(root, "reset", "--hard", orig_head, check=False)

    remaining = list(batch_candidates)
    culprits: list[str] = []
    while remaining:
        _, merged, skipped = merge_lanes(root, args.target, remaining)
        for ln, why in skipped:
            print(f"queue: skipped {ln} (conflict/preflight: {', '.join(why)})")
        remaining = list(merged)
        if not remaining:
            _git(root, "reset", "--hard", orig_head, check=False)
            print("queue: no lanes left in batch")
            return 1
        ok, out = run_gate(root, args.target, gate_cmd=args.gate_cmd)
        if ok:
            head_short = _git(root, "rev-parse", "--short", "HEAD").stdout.strip()
            print(f"queue: PASS ({len(remaining)} lane(s): {' '.join(remaining)}) at {head_short}")
            if culprits:
                print(f"queue: isolated culprit(s) dropped from batch: {' '.join(culprits)}")
            if args.push:
                pr = _git(root, "push", "origin", f"HEAD:{TRUNK}", check=False)
                if pr.returncode != 0:
                    print(f"queue: push failed: {pr.stderr.strip()}", file=sys.stderr)
                    return 1
                print(f"queue: PUSHED {head_short} -> {ORIGIN_TRUNK}")
            return 0
        if len(remaining) == 1:
            culprits.append(remaining[0])
            _git(root, "reset", "--hard", orig_head, check=False)
            print(f"queue: FAIL: culprit {remaining[0]}")
            for line in out.strip().splitlines()[-15:]:
                print("  " + line)
            return 1
        bad = isolate_culprit(root, args.target, remaining, gate_cmd=args.gate_cmd)
        assert bad is not None
        print(f"queue: isolated culprit {bad}; retrying remaining lanes without it")
        culprits.append(bad)
        remaining = [x for x in remaining if x != bad]

    _git(root, "reset", "--hard", orig_head, check=False)
    return 1


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
