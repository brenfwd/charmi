#!/usr/bin/env python3
"""The infra autopilot: install, seed and phase B with no coordinator session (`./x autopilot`).

Run every 10 minutes by the user timer `charmi-autopilot.timer` (tools/coord/systemd/).  One pass, in order:

1. install: origin/<trunk> moved since the last install and the change touches charmc/, std/ or pkg/ -> fast-forward
   the main checkout (clean, on the trunk), publish the -O2 charmc, `./x bootstrap`, smoke it; a failed smoke
   restores the previous build/bin/charmc.
2. seed: master-ci is GREEN on a commit newer than the seed's base and a `*-phaseb` branch waits (or the trigger
   file exists) -> `./x seed-step` on that commit in a scratch worktree, bootstrap + smoke, push the `seed-<sha>`
   branch and queue it.
3. phaseb: after a new seed (or a moved branch tip), each unmerged `origin/*-phaseb*` branch: trial no-ff merge on the
   trunk in a scratch worktree, bootstrap + `./ci.sh --smoke`; green -> queued; conflict or red -> skipped and logged.

The one installer after a landing (the queue runner only kicks this service): one pass at a time (autopilot.lock; a
second kick finds BUSY) and one -O2 build at a time around the charmi-o2 checkout (publish_o2.sh's flock), which
reuses the wave head's prebuild.

Single writer: the autopilot NEVER pushes the trunk.  A seed or phase-B lane is a branch (new branch pushes only,
never a force) plus `./x queue add --priority`; the queue runner is the only trunk writer (its push lock, its gate,
its master-ci revert).  The decisions are pure functions (tests/unit/test_autopilot.py); the I/O goes through `Env`.
"""

from __future__ import annotations

import argparse
import datetime
import fcntl
import json
import os
import shutil
import signal
import subprocess
import sys
import traceback
from typing import Callable

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
sys.path.insert(0, HERE)  # python -I adds no script dir: siblings (canary, ...) need it, in a snapshot too
from trunk import ORIGIN_TRUNK, TRUNK  # noqa: E402
import vcs  # noqa: E402
import canary  # noqa: E402
import known_good  # noqa: E402

VCS_PY = os.path.join(os.path.dirname(HERE), "vcs.py")  # git or jj; the main checkout's mutations go through it

HOME = os.path.expanduser("~")
COORD_HOME = os.path.join(HOME, ".local", "share", "charmi-coord")
MAIN_CHECKOUT = os.path.join(HOME, "source", "charmi")
MASTER_CI_LATEST = os.path.join(HOME, ".cache", "charmi-tmp", "master-ci", "latest")
INSTALL_PATHS = ("charmc/", "std/", "pkg/")
SEED_PATHS = ("charmc/", "std/")
SEED_MANIFEST = "bootstrap/charmc.wasm.txt"
PHASEB_GLOB = "origin/*-phaseb*"
PHASEB_SEPARATOR = "-phaseb"
SEED_BRANCH_PREFIX = "seed-"
# Seconds, per step: nothing waits forever.
T_GIT, T_BUILD, T_SMOKE, T_SEED, T_BOOTSTRAP, T_CANARY = 120, 3600, 900, 7200, 3600, 3000
# The install gate (time to first compiler) checks the main entries plus a small window of test files; master-ci's
# canary keeps the full rotating window.
GATE_TEST_FILES, GATE_TEST_BUDGET = 6, 300
SMOKE_PROGRAM = """pub fn main(env: Env) !void {
    defer env.finish()
    env.println("smoke ok")
    Ok()
}
"""
# Heavy children run in their own scope under charmi.slice, outside this service's small MemoryMax (CLAUDE.md "Memory safety").
HEAVY_SCOPE = ["systemd-run", "--user", "--scope", "-q", "--slice=charmi.slice", "-p", "MemoryMax=8G", "-p", "MemorySwapMax=2G",
               "-p", "OOMPolicy=continue", "-p", "CPUWeight=100", "-p", "IOWeight=100", "--"]
MIN_FREE_GB = 8  # a seed cut starts only with this much memory available
SKIP_FILE = "autopilot-skip.txt"  # under COORD_HOME: one branch per line, `# reason`
QUEUE_DIRS = ("pending", "needs-author", "gated", "gating")  # under COORD_HOME/queue: a lane here is the runner's


# ---------------------------------------------------------------- decisions (pure)

def touches(paths: list[str], prefixes: tuple[str, ...]) -> bool:
    return any(p.startswith(prefixes) for p in paths)


def should_install(trunk_sha: str, installed_sha: str, changed: list[str]) -> str:
    """"" when nothing to do, else the reason to install.  `changed`: paths between the installed sha and the trunk."""
    if trunk_sha == installed_sha:
        return ""
    if not installed_sha:
        return "first install"
    return "trunk moved under charmc/std/pkg" if touches(changed, INSTALL_PATHS) else ""


def should_seed(green_sha: str, seed_base: str, trunk_sha: str, *, descends: bool, phaseb_waiting: bool, trigger: bool,
                attempted: list[str], seed_queued: bool) -> str:
    """"" when no seed is cut now, else why.  `descends`: green_sha is a strict descendant of the seed's base.  The seed
    is cut from green_sha itself, an ancestor of the trunk: charmc/ or std/ moving after it does not hold the cut back
    (with master-ci slower than the waves they always moved, and no seed was ever cut: 2026-12-07); its branch is
    queued like any lane and merged onto the trunk."""
    if not green_sha or green_sha == seed_base or not descends:
        return ""
    if seed_queued or green_sha in attempted:
        return ""
    if not (phaseb_waiting or trigger):
        return ""
    return "manual trigger" if trigger else "phase-B branch waiting"


def superseded(name: str, branches: dict[str, str], unmerged: Callable[[str], bool]) -> bool:
    """`x-phaseb` is superseded when a later sibling `x-phaseb-N` is already merged."""
    prefix = f"{name}-"
    return any(other.startswith(prefix) and other[len(prefix):].isdigit() and not unmerged(other) for other in branches)


def phaseb_candidates(branches: dict[str, str], unmerged: Callable[[str], bool], queued: set[str],
                      attempted: dict[str, str], seed_commit: str, skip: frozenset[str] = frozenset()) -> list[str]:
    """Branch names to try, sorted.  `branches`: name -> tip.  Skipped: the skip list, merged ones (all patches in
    the trunk), ones whose later `-phaseb-N` sibling is merged, lanes the queue holds, and a (tip, seed commit)
    pair already tried (a red one is retried only when the branch or the seed moves)."""
    out = []
    for name in sorted(branches):
        if name in skip or name in queued or not unmerged(name) or superseded(name, branches, unmerged):
            continue
        if attempted.get(name) == f"{branches[name]}@{seed_commit}":
            continue
        out.append(name)
    return out


def parse_master_ci(text: str) -> tuple[str, str]:
    """(sha, verdict) of master-ci's `latest` line (`<sha> GREEN|RED ...`); ("", "") when malformed."""
    parts = text.split()
    return (parts[0], parts[1]) if len(parts) >= 2 else ("", "")


# ---------------------------------------------------------------- environment

class Result:
    def __init__(self, code: int, out: str):
        self.code, self.out = code, out

    @property
    def ok(self) -> bool:
        return self.code == 0


def available_gb() -> float:
    """MemAvailable of /proc/meminfo in GiB (`free -g`'s "available")."""
    with open("/proc/meminfo", encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / (1 << 20)
    return 0.0


def run_cmd(cmd: list[str], cwd: str, timeout: int, stdin: str = "") -> Result:
    """Runs `cmd` in its own process group; the group is killed at the timeout (exit 124)."""
    p = subprocess.Popen(cmd, cwd=cwd, stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                         start_new_session=True)
    try:
        out, _ = p.communicate(stdin, timeout=timeout)
        return Result(p.returncode, out)
    except subprocess.TimeoutExpired:
        vcs.stop_group(p)
        out, _ = p.communicate()
        return Result(124, (out or "") + f"\n[timeout after {timeout}s]")


class Env:
    """Everything the passes touch: commands, files, the clock, the log.  Tests replace `run` and the paths."""

    def __init__(self, coord_home: str = COORD_HOME, main: str = MAIN_CHECKOUT, master_ci: str = MASTER_CI_LATEST,
                 run: Callable[..., Result] = run_cmd, now: Callable[[], datetime.datetime] | None = None,
                 free_gb: Callable[[], float] = available_gb, known_good_dir: str = known_good.BASE,
                 bin_dir: str = known_good.BIN_DIR):
        self.coord_home, self.main, self.master_ci_file, self.run = coord_home, main, master_ci, run
        self.now = now or (lambda: datetime.datetime.now(datetime.timezone.utc))
        self.scratch_root = os.path.dirname(main)
        self.state_file = os.path.join(coord_home, "autopilot-state.json")
        self.log_file = os.path.join(coord_home, "autopilot.log")
        self.waves_file = os.path.join(coord_home, "waves.txt")
        self.trigger_file = os.path.join(coord_home, "autopilot-seed-now")
        self.dry = False
        self.free_gb = free_gb
        self.known_good_dir = known_good_dir
        self.bin_dir = bin_dir

    def heavy(self, cmd: list[str], cwd: str, timeout: int, stdin: str = "") -> Result:
        """`cmd` in its own memory-capped scope: a build must not run inside the service's 1G cgroup."""
        return self.run([*HEAVY_SCOPE, *cmd], cwd, timeout, stdin)

    def git(self, *args: str, cwd: str = "", timeout: int = T_GIT) -> Result:
        return self.run(["git", *args], cwd or self.main, timeout)

    def vcs(self, *args: str, cwd: str = "", timeout: int = T_GIT) -> Result:
        """tools/vcs.py OP: the main checkout's branch, status and fast-forward in a git or a jj checkout.  The
        scratch worktrees stay git worktrees (plumbing through `git`)."""
        return self.run([sys.executable, VCS_PY, "-C", cwd or self.main, *args], cwd or self.main, timeout)

    def x(self, *args: str, cwd: str = "", timeout: int = T_BUILD, stdin: str = "") -> Result:
        return self.run(["./x", *args], cwd or self.main, timeout, stdin)

    def stamp(self) -> str:
        return self.now().strftime("%Y-%m-%dT%H:%M:%SZ")

    def log(self, event: str, msg: str, waves: bool = False) -> None:
        line = f"{self.stamp()} {event} {msg}"
        print(line, flush=True)
        os.makedirs(self.coord_home, exist_ok=True)
        for path in (self.log_file, self.waves_file) if waves else (self.log_file,):
            with open(path, "a", encoding="utf-8") as f:
                f.write(line + "\n")

    def load_state(self) -> dict:
        try:
            with open(self.state_file, encoding="utf-8") as f:
                return json.load(f)
        except (OSError, ValueError):
            return {}

    def save_state(self, state: dict) -> None:
        tmp = self.state_file + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(state, f, indent=1, sort_keys=True)
        os.replace(tmp, self.state_file)

    def rev(self, ref: str, cwd: str = "") -> str:
        r = self.git("rev-parse", "--verify", "-q", ref, cwd=cwd)
        return r.out.strip() if r.ok else ""

    def changed_paths(self, a: str, b: str) -> list[str]:
        return self.git("diff", "--name-only", a, b).out.split()

    def is_ancestor(self, a: str, b: str) -> bool:
        return self.git("merge-base", "--is-ancestor", a, b).ok

    def queue_lanes(self) -> set[str]:
        """Lane names the queue runner holds (never touched here)."""
        names: set[str] = set()
        for d in QUEUE_DIRS:
            path = os.path.join(self.coord_home, "queue", d)
            if not os.path.isdir(path):
                continue
            for f in os.listdir(path):
                try:
                    with open(os.path.join(path, f), encoding="utf-8") as fh:
                        names.add(json.load(fh)["lane"])
                except (OSError, ValueError, KeyError, TypeError):
                    names.add(f.split("-", 1)[-1].removesuffix(".json"))
        return names

    def smoke(self, cwd: str) -> Result:
        """`charmc --version`, then run SMOKE_PROGRAM through ./x try run."""
        v = self.run([os.path.join(cwd, "build", "bin", "charmc"), "--version"], cwd, T_SMOKE)
        if not v.ok:
            return v
        r = self.x("try", "run", cwd=cwd, timeout=T_SMOKE, stdin=SMOKE_PROGRAM)
        return r if not r.ok or "smoke ok" in r.out else Result(1, "smoke program printed no `smoke ok`\n" + r.out)


# ---------------------------------------------------------------- passes

def tail(r: Result, n: int = 3) -> str:
    return " | ".join(r.out.strip().splitlines()[-n:])[:300]


def main_on_trunk(env: Env, trunk_sha: str) -> bool:
    """True when the main checkout is on the trunk, moving it there itself when it has no local changes (an agent's
    jj operation left it on a lane branch for 4 h, 2026-12-07); real local changes skip the install and file a bug."""
    branch = env.vcs("branch").out.strip()
    on_trunk = branch == TRUNK
    dirty = env.vcs("blocking-changes" if on_trunk else "status").out.strip()
    if on_trunk and not dirty:
        return True
    if dirty:
        what = "dirty" if on_trunk else f"on {branch} with local changes"
        env.log("SKIPPED", f"install {trunk_sha[:9]}: main checkout {what}", waves=True)
        file_checkout_bug(env, what)
        return False
    if env.dry:
        env.log("DRY", f"would move main checkout from {branch} to {TRUNK}")
        return True
    if not env.vcs("checkout-trunk", TRUNK).ok:
        env.log("SKIPPED", f"install {trunk_sha[:9]}: cannot move main checkout from {branch} to {TRUNK}", waves=True)
        file_checkout_bug(env, f"on {branch}, not movable to {TRUNK}")
        return False
    env.log("MOVED", f"main checkout from {branch or 'a detached HEAD'} to {TRUNK}", waves=True)
    return True


def file_checkout_bug(env: Env, what: str) -> None:
    """Tell the coordinator (bugs.jsonl, deduped by append_bug) that installs are blocked by the main checkout."""
    import queue_runner as qr
    qr.append_bug({"id": f"autopilot-main-checkout-{env.stamp()[:10]}", "area": "autopilot: main checkout blocks install",
                   "severity": "blocks-landing", "lane": "autopilot",
                   "detail": f"{env.main} is {what}; the autopilot skips every install until it is clean and on {TRUNK}"})


def copy_atomic(src: str, dest: str) -> None:
    """Copy `src` (symlinks followed) over `dest` via a temp file in dest's directory and os.replace: safe while a process
    runs the old `dest` (an in-place write fails with ETXTBSY), and a symlink at `dest` is replaced, not written through."""
    tmp = f"{dest}.tmp{os.getpid()}"
    try:
        shutil.copy2(src, tmp)
        os.replace(tmp, dest)
    finally:
        if os.path.lexists(tmp):
            os.unlink(tmp)


def install_pass(env: Env, state: dict) -> None:
    git = env.git
    if not git("fetch", "-q", "origin").ok:
        return env.log("SKIPPED", "install: git fetch failed")
    trunk_sha = env.rev(ORIGIN_TRUNK)
    installed = state.get("installed", "")
    reason = should_install(trunk_sha, installed, env.changed_paths(installed, trunk_sha) if installed else [])
    if not reason:
        if trunk_sha != installed:
            state["installed"] = trunk_sha  # a move that touches no compiler input: nothing to install
        return
    if not main_on_trunk(env, trunk_sha):
        return
    if env.dry:
        return env.log("DRY", f"would install {trunk_sha[:9]} ({reason})")
    if not env.vcs("fast-forward", ORIGIN_TRUNK).ok:
        return env.log("SKIPPED", f"install {trunk_sha[:9]}: fast-forward to {ORIGIN_TRUNK} failed", waves=True)
    charmc = os.path.join(env.main, "build", "bin", "charmc")
    backup = charmc + ".autopilot-prev"
    had = os.path.exists(charmc)
    if had:
        copy_atomic(charmc, backup)
    for step, cmd, t in (("publish_o2", ["sh", os.path.join(env.coord_home, "publish_o2.sh")], T_BUILD),
                         ("bootstrap", ["./x", "bootstrap"], T_BOOTSTRAP)):
        r = env.heavy(cmd, env.main, t)
        if not r.ok:
            return restore(env, charmc, backup, had, f"install {trunk_sha[:9]}: {step} failed ({tail(r)})")
    s = env.smoke(env.main)
    if not s.ok:
        return restore(env, charmc, backup, had, f"install {trunk_sha[:9]}: smoke failed ({tail(s)})")
    if installed and had and canary.touches_canary_paths(env.changed_paths(installed, trunk_sha)) and canary_held(env, trunk_sha, installed, charmc, backup):
        return None
    state["installed"] = trunk_sha
    env.log("INSTALLED", f"{trunk_sha[:9]} ({reason}), smoke ok", waves=True)
    publish_known_good(env, trunk_sha, charmc)


def publish_known_good(env: Env, trunk_sha: str, charmc: str) -> None:
    """The install passed smoke and the canary: keep its charmc, charmi, std and pkg at the stable known-good path (known_good.py)."""
    try:
        ident = known_good.publish(env.main, charmc, trunk_sha, env.known_good_dir)
        known_good.link_bin(env.bin_dir, env.known_good_dir)
    except (OSError, ValueError) as e:
        return env.log("KNOWN-GOOD FAILED", f"{trunk_sha[:9]}: {e}")
    env.log("KNOWN-GOOD", f"{trunk_sha[:9]} {ident}")


def canary_jobs(per_job_gib: int = 8, most: int = 2) -> int:
    """How many 8 G canary jobs the free memory carries (MemAvailable), 1 at least: 2 run the test pass beside the main check."""
    try:
        with open("/proc/meminfo", encoding="utf-8") as f:
            kib = next(int(line.split()[1]) for line in f if line.startswith("MemAvailable:"))
    except (OSError, StopIteration, ValueError):
        return 1
    return max(1, min(most, kib // (per_job_gib * 1024 * 1024)))


def canary_held(env: Env, trunk_sha: str, installed: str, charmc: str, backup: str) -> bool:
    """The install gate: the downstream canary (tools/coord/canary.py) of the new compiler against the previous one's
    baseline.  New errors on Tuff or fridgie hold the install: the previous compiler is put back, the bug names the merges
    since the last install.  Only for installs whose merges touch checkers, sema or std; an infrastructure failure of the
    canary itself (not exit 1) does not hold."""
    r = env.run(["python3", "-I", os.path.join(HERE, "canary.py"), "--compiler", charmc, "--stdlib", os.path.join(env.main, "std"),
                 "--baseline-compiler", backup, "--test-files", str(GATE_TEST_FILES), "--test-budget", str(GATE_TEST_BUDGET),
                 "--jobs", str(canary_jobs())], env.main, T_CANARY)
    for line in r.out.splitlines():
        if line.startswith("CANARY "):
            env.log("CANARY", f"{trunk_sha[:9]} {line[len('CANARY '):]}")
    if r.code != 1:
        return False
    counts = canary.new_error_counts(r.out)
    shown = ", ".join(f"{n} new errors ({app})" for app, n in counts) or "new errors"
    log = os.path.join(env.coord_home, "autopilot-canary.log")
    with open(log, "w", encoding="utf-8") as f:
        f.write(r.out)
    canary.file_bug(trunk_sha, installed, log, repo=env.main, held=True)
    copy_atomic(backup, charmc)
    env.log("INSTALL HELD", f"{trunk_sha[:9]} canary: {shown}; previous compiler kept ({log})", waves=True)
    return True


def restore(env: Env, charmc: str, backup: str, had: bool, why: str) -> None:
    if had and os.path.exists(backup):
        copy_atomic(backup, charmc)
    env.log("SKIPPED", why + "; previous compiler kept", waves=True)


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read()
    except OSError:
        return ""


def parse_skip(text: str) -> frozenset[str]:
    lines = (line.split("#", 1)[0].strip() for line in text.splitlines())
    return frozenset(line for line in lines if line)


def seed_base(env: Env) -> str:
    txt = env.git("show", f"{ORIGIN_TRUNK}:{SEED_MANIFEST}").out
    for line in txt.splitlines():
        if line.startswith("commit "):
            return line.split()[1]
    return ""


def phaseb_branches(env: Env) -> dict[str, str]:
    r = env.git("for-each-ref", "--format=%(refname:short) %(objectname)", f"refs/remotes/{PHASEB_GLOB}")
    out = {}
    for line in r.out.splitlines():
        ref, sha = line.split()
        out[ref.removeprefix("origin/")] = sha
    return out


def unmerged(env: Env, name: str) -> bool:
    return any(line.startswith("+") for line in env.git("cherry", ORIGIN_TRUNK, f"origin/{name}").out.splitlines())


def scratch_worktree(env: Env, name: str, ref: str) -> str:
    """A clean detached worktree of `ref` beside the main checkout (recreated each time)."""
    path = os.path.join(env.scratch_root, f"charmi-autopilot-{name}")
    if os.path.isdir(path):
        env.git("worktree", "remove", "--force", path)
        shutil.rmtree(path, ignore_errors=True)
    env.git("worktree", "prune")
    env.git("worktree", "add", "-q", "--detach", path, ref)
    return path


def drop_worktree(env: Env, path: str) -> None:
    env.git("worktree", "remove", "--force", path)


def seed_pass(env: Env, state: dict) -> None:
    sha, verdict = parse_master_ci(read_text(env.master_ci_file))
    if verdict != "GREEN":
        return
    base = seed_base(env)
    trunk_sha = env.rev(ORIGIN_TRUNK)
    descends = bool(base) and sha != base and env.is_ancestor(base, sha)
    trigger = os.path.exists(env.trigger_file)
    waiting = any(unmerged(env, n) for n in phaseb_branches(env))
    queued_branch = state.get("seed_branch", "")
    seed_queued = bool(queued_branch) and bool(env.rev(f"origin/{queued_branch}")) and unmerged(env, queued_branch)
    why = should_seed(sha, base, trunk_sha, descends=descends, phaseb_waiting=waiting, trigger=trigger,
                      attempted=state.setdefault("seed_attempted", []), seed_queued=seed_queued)
    if not why:
        return
    if env.dry:
        return env.log("DRY", f"would cut a seed on {sha[:9]} ({why})")
    free = env.free_gb()
    if free < MIN_FREE_GB:
        return env.log("SEED WAIT", f"{sha[:9]}: {free:.1f} GiB available, need {MIN_FREE_GB}")
    state["seed_attempted"].append(sha)  # saved before the build: a killed run must not retry this sha every pass
    env.save_state(state)
    if trigger:
        os.remove(env.trigger_file)
    branch = SEED_BRANCH_PREFIX + sha[:9]
    wt = scratch_worktree(env, "seed", sha)
    try:
        env.git("checkout", "-q", "-b", branch, cwd=wt)
        steps = (("seed-step", ["seed-step"], T_SEED), ("bootstrap", ["bootstrap"], T_BOOTSTRAP))
        for step, args, t in steps:
            r = env.heavy(["./x", *args], wt, t)
            if not r.ok:
                return seed_failed(env, sha, f"{step} failed, exit {r.code} ({tail(r)})")
        changed = env.git("diff", "--name-only", sha, "HEAD", cwd=wt).out.split()
        if not changed or touches(changed, SEED_PATHS) or set(changed) - {SEED_MANIFEST, "third_party/deps.toml"}:
            return env.log("SKIPPED", f"seed {sha[:9]}: seed commit changed {changed or 'nothing'}", waves=True)
        s = env.smoke(wt)
        if not s.ok:
            return env.log("SKIPPED", f"seed {sha[:9]}: smoke failed ({tail(s)})", waves=True)
        enqueue(env, state, wt, branch, "seed", tests="", why=f"seed on green {sha[:9]}")
        state["seed_branch"] = branch
    finally:
        drop_worktree(env, wt)


def seed_failed(env: Env, sha: str, reason: str) -> None:
    """Log it, file a bug (deduped by append_bug); the sha stays in `seed_attempted`: no retry until a newer green."""
    env.log("SEED FAILED", f"{sha[:9]} {reason}", waves=True)
    import queue_runner as qr
    qr.append_bug({"id": f"autopilot-seed-failed-{sha[:9]}", "area": "autopilot: seed cut failed", "severity": "blocks-landing",
                   "lane": "autopilot", "detail": f"seed cut on {sha} failed: {reason}; not retried on this sha"})


def enqueue(env: Env, state: dict, wt: str, branch: str, kind: str, tests: str, why: str) -> bool:
    """Pushes `branch` when it is local only (never forced) and queues it with --priority: the runner writes the trunk."""
    if env.rev(f"origin/{branch}") == "":
        if not env.git("push", "-u", "origin", branch, cwd=wt, timeout=T_BUILD).ok:
            env.log("SKIPPED", f"{kind} {branch}: push failed", waves=True)
            return False
    args = ["queue", "add", branch, "--priority"] + (["--tests", tests] if tests else [])
    r = env.x(*args, cwd=wt, timeout=T_GIT * 2)
    if not r.ok:
        env.log("SKIPPED", f"{kind} {branch}: queue add failed ({tail(r)})", waves=True)
        return False
    state.setdefault("queued", {})[branch] = env.rev(f"origin/{branch}")
    env.log("QUEUED", f"{branch} priority ({why})", waves=True)
    return True


def phaseb_pass(env: Env, state: dict) -> None:
    base = seed_base(env)
    attempted = state.setdefault("phaseb_attempted", {})
    branches = phaseb_branches(env)
    todo = phaseb_candidates(branches, lambda n: unmerged(env, n), env.queue_lanes() | set(state.get("queued", {})), attempted, base,
                              parse_skip(read_text(os.path.join(env.coord_home, SKIP_FILE))))
    for name in todo:
        key = f"{branches[name]}@{base}"
        if env.dry:
            env.log("DRY", f"would try {name}")
            continue
        attempted[name] = key
        try_phaseb(env, state, name)


def try_phaseb(env: Env, state: dict, name: str) -> None:
    wt = scratch_worktree(env, "phaseb", ORIGIN_TRUNK)
    try:
        m = env.git("merge", "--no-ff", "--no-edit", f"origin/{name}", cwd=wt)
        if not m.ok:
            env.git("merge", "--abort", cwd=wt)
            return env.log("SKIPPED", f"phaseb {name}: conflict with {TRUNK} ({tail(m)})", waves=True)
        b = env.x("bootstrap", cwd=wt, timeout=T_BOOTSTRAP)
        if not b.ok:
            return env.log("SKIPPED", f"phaseb {name}: bootstrap red ({tail(b)})", waves=True)
        c = env.x("run", "--", "./ci.sh", "--smoke", cwd=wt, timeout=T_BUILD)
        if not c.ok:
            return env.log("SKIPPED", f"phaseb {name}: ci --smoke red ({tail(c)})", waves=True)
        enqueue(env, state, wt, name, "phaseb", tests="", why="trial merge, bootstrap and smoke green")
    finally:
        drop_worktree(env, wt)


def landed_pass(env: Env, state: dict) -> None:
    """Logs LANDED for each queued branch that has reached the trunk."""
    for branch, tip in sorted(state.get("queued", {}).items()):
        if tip and env.is_ancestor(tip, ORIGIN_TRUNK):
            env.log("LANDED", f"{branch} (queued by autopilot)", waves=True)
            del state["queued"][branch]


PASSES: dict[str, Callable[[Env, dict], None]] = {
    "install": install_pass, "seed": seed_pass, "phaseb": phaseb_pass,
}


def run_passes(env: Env, names: list[str]) -> int:
    """One locked pass; an exception in one step is logged and the next step still runs."""
    os.makedirs(env.coord_home, exist_ok=True)
    with open(os.path.join(env.coord_home, "autopilot.lock"), "w") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            env.log("BUSY", "another autopilot run holds the lock")
            return 0
        state = env.load_state()
        if env.git("fetch", "-q", "origin").ok:
            landed_pass(env, state)
        for name in names:
            try:
                PASSES[name](env, state)
            except Exception as e:  # noqa: BLE001  one step's bug never stops the others
                env.log("ERROR", f"{name}: {type(e).__name__}: {e}\n{traceback.format_exc().rstrip()}")
            if not env.dry:
                env.save_state(state)
    return 0


# ---------------------------------------------------------------- CLI

UNITS = ("charmi-autopilot.service", "charmi-autopilot.timer")


def status(env: Env) -> int:
    st = env.load_state()
    print(f"installed: {st.get('installed', '-')[:9]}  seed_branch: {st.get('seed_branch', '-')}  "
          f"queued: {sorted(st.get('queued', {}))}  trigger: {os.path.exists(env.trigger_file)}")
    r = subprocess.run(["systemctl", "--user", "is-active", "charmi-autopilot.timer"], capture_output=True, text=True)
    print("timer:", r.stdout.strip() or r.stderr.strip())
    if os.path.exists(env.log_file):
        with open(env.log_file, encoding="utf-8") as f:
            print("".join(f.readlines()[-8:]), end="")
    return 0


def install_wrapper(bin_dir: str, name: str, target: str) -> None:
    """`bin_dir/name`: a two-line wrapper that execs `target` (a tool of the main checkout), never a copy of it:
    ~/.local/bin/charmi-master-ci was a Dec 6 copy that outlived the code it ran."""
    path = os.path.join(bin_dir, name)
    os.makedirs(bin_dir, exist_ok=True)
    if os.path.islink(path):
        os.unlink(path)
    with open(path, "w", encoding="utf-8") as f:
        f.write(f'#!/bin/sh\nexec sh "{target}" "$@"\n')
    os.chmod(path, 0o755)


def install_wrappers() -> None:
    install_wrapper(os.path.join(HOME, ".local", "bin"), "charmi-master-ci", os.path.join(MAIN_CHECKOUT, "tools", "master_ci.sh"))


def systemctl_units(enable: bool) -> int:
    unit_dir = os.path.join(HOME, ".config", "systemd", "user")
    if enable:
        install_wrappers()
        os.makedirs(unit_dir, exist_ok=True)
        for u in UNITS:
            shutil.copy2(os.path.join(HERE, "systemd", u), os.path.join(unit_dir, u))
        subprocess.run(["systemctl", "--user", "daemon-reload"], check=False)
        return subprocess.run(["systemctl", "--user", "enable", "--now", "charmi-autopilot.timer"]).returncode
    return subprocess.run(["systemctl", "--user", "disable", "--now", "charmi-autopilot.timer"]).returncode


SNAPSHOT_ENV = "CHARMI_AUTOPILOT_SNAPSHOT"


def reexec_from_trunk(argv: list[str], env: Env) -> None:
    """Run the passes from a snapshot of origin/<trunk>'s tools/, not from the main checkout's own (possibly stale)
    copy: a fix to the autopilot must not wait for an install the stale copy blocks (2026-12-07).  Any failure keeps
    the running code."""
    if os.environ.get(SNAPSHOT_ENV) or not env.git("fetch", "-q", "origin").ok:
        return
    import tempfile
    snap = tempfile.mkdtemp(prefix="autopilot-snap-")
    pack = subprocess.run(f"git archive {ORIGIN_TRUNK} tools | tar -x -C {snap}", shell=True, cwd=env.main)
    script = os.path.join(snap, "tools", "coord", "autopilot.py")
    if pack.returncode != 0 or not os.path.exists(script):
        return env.log("WARN", "autopilot: no trunk snapshot; running the checkout's own code")
    os.environ[SNAPSHOT_ENV] = snap
    os.execv(sys.executable, [sys.executable, "-I", script, *argv])


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("cmd", choices=["status", "run", "install", "seed", "phaseb", "enable", "disable", "seed-now"])
    ap.add_argument("--dry-run", action="store_true", help="decide and log, change nothing")
    args = ap.parse_args(argv)
    env = Env()
    env.dry = args.dry_run
    if args.cmd not in ("status", "enable", "disable", "seed-now"):
        vcs.clear_stale_locks(env.main)  # before the first git/jj command: a stale lock must not take the unit down
    if args.cmd not in ("status", "enable", "disable", "seed-now"):
        reexec_from_trunk(argv, env)
    if args.cmd == "status":
        return status(env)
    if args.cmd in ("enable", "disable"):
        return systemctl_units(args.cmd == "enable")
    if args.cmd == "seed-now":
        open(env.trigger_file, "a").close()
        env.log("TRIGGER", "seed requested by hand")
        return 0
    return run_passes(env, ["install", "seed", "phaseb"] if args.cmd == "run" else [args.cmd])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
