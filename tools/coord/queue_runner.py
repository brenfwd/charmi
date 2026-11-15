#!/usr/bin/env python3
"""The continuous merge queue: `./x queue add | run | list | rm` (replaces waves and integ<N> branches).

A lane that is done is added to the queue; it does not wait for a wave.  One runner takes the oldest entry and
every other pending lane that needs the same gate (smoke or full, by its changed paths: up to 8 smoke lanes or 4
full ones, so a tooling or seed lane does not drag feature lanes into the full gate), merges each onto origin/master (`--no-ff`, one merge commit per lane, so master-ci's bisect can
name a lane), and lands the batch through the ordinary gate:

    merge  ->  ./x preflight (fmt, scratch, seed check, lint: seconds)  ->  regen  ->  gate + push  ->  next batch

A lane that conflicts, or that breaks the cheap checks or the gate, is BOUNCED with the reason and the others go
on: the cheap checks are bisected in seconds, the gate by re-gating halves.  A lane built on a bounced lane is
bounced with it.  Measured on 2026-11-14 with 11- and 15-lane waves: 76 and 84 minutes from merge start to landed
with 2 and 3 full gates, every lane waiting for the slowest; 7 of 12 full gates failed.

State is in $CHARMI_QUEUE_DIR (default ~/.local/share/charmi-coord/queue): pending/, landed/, bounced/ hold one
JSON file per entry, `log` one line per event (`./x wait --new .../log -k 'LANDED|BOUNCED'` wakes on the next
one), `lock` makes the runner single.  The runner works in its own worktree ($CHARMI_SOURCE_ROOT/charmi-queue,
branch `queue`), so no lane's worktree is touched.  `add` starts a runner when none is running; it exits after
IDLE_SECONDS without work.  Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import json
import os
import subprocess
import re
import signal
import sys
import time

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
sys.path.insert(0, COORD_DIR)
import merge_queue

MAX_BATCH = 30  # every pending lane goes into the next batch (user, 2026-11-15): one merge, one gate, one fixer
# A seed refresh is cut on one commit: it is gated alone, on the master it lands on, and after the other pending
# lanes (so that the next seed carries them), unless it has waited SEED_MAX_WAIT seconds.
SEED_PATHS = ("bootstrap/charmc.wasm.gz", "bootstrap/charmc.wasm.txt", "bootstrap/chain.txt")
SEED_MAX_WAIT = 7200
IDLE_SECONDS = 1800
QUEUE_LANE = "queue"
FIX_ROUNDS = 2  # a red batch is offered for repair this many times before it is bisected
FIX_WAIT = int(os.environ.get("CHARMI_QUEUE_FIX_WAIT", "1500"))  # seconds to wait for each fix; 0: bisect at once
FIX_POLL = 30
FIX_SETTLE = 120  # after a fix push, wait until origin/queue has not moved for this long: a fix may come in parts
GATE_CPU_WEIGHT = "10000"  # cgroup v2 maximum; lane scopes have 1000


def queue_dir() -> str:
    return os.environ.get("CHARMI_QUEUE_DIR") or os.path.expanduser("~/.local/share/charmi-coord/queue")


def state(kind: str) -> str:
    path = os.path.join(queue_dir(), kind)
    os.makedirs(path, exist_ok=True)
    return path


def now() -> str:
    return time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())


def log(line: str) -> None:
    os.makedirs(queue_dir(), exist_ok=True)
    with open(os.path.join(queue_dir(), "log"), "a", encoding="utf-8") as f:
        f.write(f"{now()} {line}\n")
    print(f"queue: {line}", flush=True)


def git(cwd: str, *argv: str, check: bool = False) -> subprocess.CompletedProcess:
    return subprocess.run(["git", *argv], cwd=cwd, capture_output=True, text=True, check=check)


class Entry:
    """One queued lane: a branch (looked up on origin), the tests its author names for the gate, and its file."""

    def __init__(self, path: str):
        self.path = path
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.lane: str = data["lane"]
        self.tests: str = data.get("tests", "")
        self.ref = f"origin/{self.lane}"

    def move(self, kind: str, **extra) -> None:
        try:
            with open(self.path, encoding="utf-8") as f:
                data = json.load(f)
        except FileNotFoundError:  # its file went away while it was being gated; record it all the same
            data = {"lane": self.lane, "tests": self.tests}
        data.update(extra, finished=now())
        target = os.path.join(state(kind), os.path.basename(self.path))
        with open(target, "w", encoding="utf-8") as f:
            json.dump(data, f, indent=1)
        with contextlib.suppress(FileNotFoundError):
            os.remove(self.path)
        self.path = target


def pending() -> list[Entry]:
    names = sorted(n for n in os.listdir(state("pending")) if n.endswith(".json"))
    return [Entry(os.path.join(state("pending"), n)) for n in names]


def gate_tier(top: str, entry: Entry) -> str:
    """"seed" for a seed refresh; else "smoke" or "full", the gate the lane's own changes need
    (tools/affected.py --gate; unknown is full)."""
    base = git(top, "merge-base", "origin/master", entry.ref).stdout.strip()
    if base and git(top, "diff", "--name-only", base, entry.ref, "--", *SEED_PATHS).stdout.strip():
        return "seed"
    affected = os.path.join(top, "tools", "affected.py")
    if not base or not os.path.isfile(affected):
        return "full"
    done = subprocess.run([sys.executable, "-I", affected, "--gate", "--base", base, "--head", entry.ref], cwd=top,
                          capture_output=True, text=True, check=False)
    return "smoke" if done.stdout.strip() == "smoke" else "full"


def waited(entry: Entry) -> float:
    return time.time() - os.path.getmtime(entry.path)


def select_batch(entries: list[Entry], tier_of, waited_of=waited, contains=None) -> tuple[str, list[Entry]]:
    """Every pending lane, oldest first (up to MAX_BATCH), and the gate they need together: "full" when any lane
    needs it.  A seed refresh is gated after the other lanes (unless it has waited SEED_MAX_WAIT seconds), alone or
    with the lanes its branch is built on: a lane that changes charmc's -O2 code generation passes the wasm-route
    check only together with a seed cut on it, so it waits for that seed and lands with it.
    `contains(a, b)`: lane b's branch contains lane a's tip."""
    contains = contains or (lambda a, b: False)
    tiers = [tier_of(e) for e in entries]
    seeds = [e for e, t in zip(entries, tiers) if t == "seed"]
    others = [(e, t) for e, t in zip(entries, tiers) if t != "seed" and not any(contains(e, s) for s in seeds)]
    if seeds and (not others or waited_of(seeds[0]) >= SEED_MAX_WAIT):
        return "seed", [e for e in entries if e is not seeds[0] and contains(e, seeds[0])] + [seeds[0]]
    batch = others[:MAX_BATCH]
    if not batch:
        return "", []
    return ("full" if any(t == "full" for _, t in batch) else "smoke"), [e for e, _ in batch]


def cmd_add(args: argparse.Namespace) -> int:
    lane = args.lane.removeprefix("origin/")
    top = ROOT
    git(top, "fetch", "-q", "origin", lane)
    tip = git(top, "rev-parse", "--verify", f"origin/{lane}^{{commit}}").stdout.strip()
    if not tip:
        print(f"queue: origin/{lane} does not exist: push the branch first (git push -u origin {lane})", file=sys.stderr)
        return 2
    if any(e.lane == lane for e in pending()):
        print(f"queue: {lane} is already pending; the runner takes its tip when its turn comes")
        return 0
    if git(top, "merge-base", "--is-ancestor", tip, "origin/master").returncode == 0:
        print(f"queue: {lane} ({tip[:8]}) is already on origin/master; nothing to do")
        return 0
    name = f"{int(time.time() * 1000):015d}-{lane.replace('/', '_')}.json"
    with open(os.path.join(state("pending"), name), "w", encoding="utf-8") as f:
        json.dump({"lane": lane, "tests": args.tests, "added": now(), "tip_when_added": tip}, f, indent=1)
    log(f"ADDED {lane} tip={tip[:8]}" + (f' GATE_TESTS="{args.tests}"' if args.tests else ""))
    if not args.no_start and not runner_alive():
        start_runner()
    return 0


def gating_path() -> str:
    return os.path.join(queue_dir(), "gating")


def set_gating(entries: list[Entry]) -> None:
    """The lanes of the batch being gated: `rm` cannot take them out (they land or are bounced with it)."""
    with open(gating_path(), "w", encoding="utf-8") as f:
        f.write("".join(e.lane + "\n" for e in entries))


def gating() -> list[str]:
    try:
        with open(gating_path(), encoding="utf-8") as f:
            return f.read().split()
    except FileNotFoundError:
        return []


def cmd_rm(args: argparse.Namespace) -> int:
    lane = args.lane.removeprefix("origin/")
    if lane in gating() and runner_alive():
        print(f"queue: {lane} is in the batch being gated; it lands or is bounced with it.  Queue the follow-up "
              "branch with `./x queue add` (it lands in the next batch).", file=sys.stderr)
        return 1
    for e in pending():
        if e.lane == lane:
            e.move("bounced", reason="removed by hand")
            log(f"REMOVED {e.lane}")
            return 0
    print(f"queue: {args.lane} is not pending", file=sys.stderr)
    return 1


def cmd_list(args: argparse.Namespace) -> int:
    entries = pending()
    print(f"runner: {'running' if runner_alive() else 'not running (./x queue run, in the background)'}; "
          f"pending {len(entries)}: {' '.join(e.lane for e in entries) or '-'}")
    path = os.path.join(queue_dir(), "log")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            for line in f.read().splitlines()[-args.n:]:
                print(f"  {line[:220]}")
    return 0


def runner_alive() -> bool:
    """Whether a runner holds the lock."""
    os.makedirs(queue_dir(), exist_ok=True)
    with open(os.path.join(queue_dir(), "lock"), "a+", encoding="utf-8") as f:
        try:
            fcntl.flock(f, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return True
        fcntl.flock(f, fcntl.LOCK_UN)
    return False


def start_runner() -> None:
    out = open(os.path.join(queue_dir(), "runner.log"), "a", encoding="utf-8")  # noqa: SIM115 (the child keeps it)
    subprocess.Popen([sys.executable, "-I", os.path.abspath(__file__), "run"], stdout=out, stderr=subprocess.STDOUT,
                     stdin=subprocess.DEVNULL, start_new_session=True, cwd=ROOT)
    print(f"queue: runner started (its output: {out.name}; events: {os.path.join(queue_dir(), 'log')})")


class Steps:
    """What the runner does to a merged batch.  The real ones run the repository's tools in the queue worktree;
    tests replace them."""

    def __init__(self, worktree: str):
        self.worktree = worktree
        self.log_dir = os.path.expanduser(f"~/.cache/charmi-tmp/{QUEUE_LANE}")
        # Every lane waits on this one gate: its scopes get ten times a lane build's share of the CPUs (lib.sh).
        os.environ.setdefault("CHARMI_CPU_WEIGHT", GATE_CPU_WEIGHT)

    def sh(self, *argv: str, env: dict | None = None, timeout: int = 7200) -> tuple[bool, str]:
        try:
            done = subprocess.run(list(argv), cwd=self.worktree, capture_output=True, text=True, timeout=timeout,
                                  env={**os.environ, **(env or {})}, check=False)
        except subprocess.TimeoutExpired:
            return False, f"{' '.join(argv[:3])}: no result in {timeout} s"
        return done.returncode == 0, (done.stdout + done.stderr)

    def cheap(self) -> tuple[bool, str]:
        """Seconds: fmt --check, tracked scratch files, the seed check, and the lint tests when ./x has them."""
        return self.sh(os.path.join(self.worktree, "x"), "preflight", timeout=900)

    def regen(self) -> tuple[bool, str]:
        """Goldens, VS Code snapshots and decision numbers of the merged tree, committed."""
        ok, out = self.sh("sh", os.path.join(self.worktree, "tools", "coord", "regen.sh"), env={"L": self.log_dir})
        steps = re.findall(r"^regen: (.+ \d+ s)$", out, re.MULTILINE)
        if steps:
            log("REGEN " + ", ".join(steps))
        return ok, out

    def gate_and_push(self, tests: str) -> tuple[bool, str]:
        """The ordinary gate (smoke or full by the changed paths) and, when it is green, the push to master.  The
        batch is pushed as origin/queue first, so that what is being gated can be looked at from any worktree."""
        self.sh("git", "push", "-q", "-f", "origin", f"HEAD:refs/heads/{QUEUE_LANE}", timeout=300)
        return self.sh("sh", os.path.join(self.worktree, "tools", "coord", "gatepush.sh"), "auto",
                       env={"LANE": QUEUE_LANE, "GATE_TESTS": tests, "CHARMI_GATE_LOG_DIR": self.log_dir}, timeout=14400)

    def wait_for_fix(self, red: str) -> bool:
        """Publish the red batch as origin/queue and wait for someone to push a fix on top of it.  (A remote
        branch has nothing to watch, so this daemon looks every FIX_POLL seconds; agents use `./x wait` on the
        queue's log instead.)"""
        self.sh("git", "push", "-q", "-f", "origin", f"{red}:refs/heads/{QUEUE_LANE}", timeout=300)
        take_nofix()  # a request left from an earlier red batch is not about this one
        deadline = time.monotonic() + FIX_WAIT
        while time.monotonic() < deadline:
            time.sleep(FIX_POLL)
            if take_nofix():
                return False
            git(self.worktree, "fetch", "-q", "origin", QUEUE_LANE)
            tip = git(self.worktree, "rev-parse", f"origin/{QUEUE_LANE}").stdout.strip()
            if tip != red and git(self.worktree, "merge-base", "--is-ancestor", red, tip).returncode == 0:
                return self.settled(tip)
        return False

    def settled(self, tip: str) -> bool:
        """Wait until origin/queue stays at one commit for FIX_SETTLE seconds (a fixer pushing in parts)."""
        still_since = time.monotonic()
        while time.monotonic() - still_since < FIX_SETTLE:
            time.sleep(FIX_POLL)
            git(self.worktree, "fetch", "-q", "origin", QUEUE_LANE)
            now_tip = git(self.worktree, "rev-parse", f"origin/{QUEUE_LANE}").stdout.strip()
            if now_tip != tip:
                tip, still_since = now_tip, time.monotonic()
        return True

    def publish(self) -> None:
        """After a landing: the -O2 compiler of the new master for the agents (not fatal when it fails)."""
        script = os.path.join(self.worktree, "tools", "coord", "publish_o2.sh")
        if os.path.isfile(script):
            ok, out = self.sh("sh", script, timeout=1800)
            if not ok:
                log(f"NOTE publish_o2.sh failed: {last_lines(out, 2)}")

    def gate_only(self, tests: str) -> tuple[bool, str]:
        """The gate without the push: what the bisection of a failed batch runs on each half."""
        before = os.environ.get("GATE_TESTS")
        os.environ["GATE_TESTS"] = tests
        try:
            return merge_queue.run_gate(self.worktree, "origin/master")
        finally:
            if before is None:
                os.environ.pop("GATE_TESTS", None)
            else:
                os.environ["GATE_TESTS"] = before


def ensure_worktree(main: str) -> str:
    """The runner's own worktree, on branch `queue`."""
    source_root = os.environ.get("CHARMI_SOURCE_ROOT") or os.path.dirname(main)
    path = os.path.join(source_root, f"charmi-{QUEUE_LANE}")
    if not os.path.isdir(path):
        git(main, "worktree", "prune")
        made = git(main, "worktree", "add", "-f", "-B", QUEUE_LANE, path, "origin/master")
        if made.returncode != 0:
            raise RuntimeError(f"cannot create {path}: {made.stderr.strip()}")
    return path


def last_lines(text: str, n: int = 6) -> str:
    return " | ".join(line.strip() for line in text.strip().splitlines()[-n:])[:600]


def depends_on(worktree: str, entry: Entry, bounced: list[Entry]) -> Entry | None:
    """The bounced lane this entry is built on (its tip is an ancestor of the entry's), if any."""
    for b in bounced:
        if git(worktree, "merge-base", "--is-ancestor", b.ref, entry.ref).returncode == 0:
            return b
    return None


UNMATCHED_PROBE = """
import sys
sys.path.insert(0, "tools")
from xcli import build
if hasattr(build, "unmatched_targets"):
    print("\\n".join(build.unmatched_targets(build.split_test_targets(sys.argv[1:]))))
"""


def matched_tests(worktree: str, entry: Entry) -> list[str]:
    """The lane's GATE_TESTS words without the targets that match no test in the merged tree (`./x test` fails on
    those, and a typo in one lane must not turn the whole batch red); each dropped target is logged."""
    words = entry.tests.split()
    if not words:
        return []
    done = subprocess.run([sys.executable, "-I", "-c", UNMATCHED_PROBE, *words], cwd=worktree, capture_output=True,
                          text=True, check=False, timeout=120)
    unmatched = set(done.stdout.split("\n")) - {""} if done.returncode == 0 else set()
    if not unmatched:
        return words
    log(f"NOTE {entry.lane}: GATE_TESTS target(s) matching no test, not run: {', '.join(sorted(unmatched))}")
    kept, args = [], iter(words)
    for word in args:
        if word == "-k":
            value = next(args, "")
            if f"-k {value}" not in unmatched and value not in unmatched:
                kept += ["-k", value]
        elif word not in unmatched and f"-k {word}" not in unmatched:  # a bare corpus name is reported as -k NAME
            kept.append(word)
    return kept


def merges_cleanly(worktree: str, base: str, ref: str) -> bool:
    return git(worktree, "merge-tree", "--write-tree", "--no-messages", base, ref).returncode == 0


def first_bad(worktree: str, entries: list[Entry], check, out: str) -> tuple[Entry, str]:
    """The first entry whose prefix of the batch fails `check` (the whole batch is known to fail, with `out`), and
    the output of the smallest failing prefix: what the bounced lane's author needs to read."""
    lo, hi = 1, len(entries)
    failed = {hi: out}
    while lo < hi:
        mid = (lo + hi) // 2
        merge_queue.merge_lanes(worktree, "origin/master", [e.ref for e in entries[:mid]])
        ok, mid_out = check()
        if ok:
            lo = mid + 1
        else:
            hi = mid
            failed[mid] = mid_out
    return entries[lo - 1], failed[lo]


def fix_forward(worktree: str, entries: list[Entry], steps: Steps, tests: str, out: str) -> tuple[bool, str]:
    """A batch of several lanes whose gate is red is repaired where it stands instead of being taken apart: most
    such failures are a few lines between two lanes (a duplicate error code, a stale expectation).  The merged
    batch stays on origin/queue; whoever fixes it pushes commits on top, and the gate runs again.  False when
    nobody did in time or FIX_ROUNDS fixes were not enough: the caller then bisects and bounces."""
    lanes = " ".join(e.lane for e in entries)
    for round_no in range(1, FIX_ROUNDS + 1):
        red = git(worktree, "rev-parse", "HEAD").stdout.strip()
        log(f"RED {lanes} at {red[:9]} (./x why {QUEUE_LANE}): {last_lines(out)}; fix {round_no} of {FIX_ROUNDS}: "
            f"push commits on top of origin/{QUEUE_LANE} within {FIX_WAIT // 60} min")
        if not steps.wait_for_fix(red):
            log(f"NOFIX {lanes}: nothing was pushed on top of {red[:9]}; taking the batch apart")
            return False, out
        git(worktree, "fetch", "-q", "origin")
        git(worktree, "reset", "-q", "--hard", f"origin/{QUEUE_LANE}")
        log(f"FIXED {lanes}: gating {git(worktree, 'rev-parse', '--short', 'HEAD').stdout.strip()}")
        ok, out = steps.cheap()
        if ok:  # a fix that reverts a lane or changes a dumped file leaves the goldens stale (2026-11-15)
            ok, out = steps.regen()
        if ok:
            ok, out = steps.gate_and_push(tests)
        if ok:
            return True, out
    return False, out


def run_batch(worktree: str, entries: list[Entry], steps: Steps) -> tuple[list[Entry], list[Entry]]:
    """Land what can land of `entries`; returns (landed, bounced)."""
    bounced: list[Entry] = []

    def bounce(entry: Entry, reason: str) -> None:
        entry.move("bounced", reason=reason)
        bounced.append(entry)
        log(f"BOUNCED {entry.lane}: {reason}")

    remaining = list(entries)
    while remaining:
        git(worktree, "fetch", "-q", "origin")
        for e in list(remaining):
            base = depends_on(worktree, e, bounced)
            if base:
                remaining.remove(e)
                bounce(e, f"built on {base.lane}, which was bounced")
        _, merged, skipped = merge_queue.merge_lanes(worktree, "origin/master", [e.ref for e in remaining])
        for ref, why in skipped:
            e = next(x for x in remaining if x.ref == ref)
            remaining.remove(e)
            files = ", ".join(why)[:300]
            if merges_cleanly(worktree, "origin/master", ref):  # it conflicts only with a lane of this batch
                log(f"DEFERRED {e.lane}: conflicts with an earlier lane of the batch ({files}); it goes in the next one")
            else:
                bounce(e, "merge conflict with master: " + files)
        for e in list(remaining):
            if e.ref in merged:
                continue
            if git(worktree, "merge-base", "--is-ancestor", e.ref, "origin/master").returncode == 0:
                remaining.remove(e)  # landed some other way since it was queued
                e.move("landed", commit="already on master")
                log(f"LANDED {e.lane} (already on master)")
            # else: an earlier lane of the batch contains it; it lands with the batch
        if not merged:
            break  # nothing new to land
        log("BATCH " + " ".join(e.lane for e in remaining))
        set_gating(remaining)
        started = time.time()
        tests = " ".join(dict.fromkeys(t for e in remaining for t in matched_tests(worktree, e)))
        ok, out = steps.cheap()
        stage, check = "preflight", steps.cheap
        if ok:
            ok, out = steps.regen()
            stage = "regen"
        if ok:
            ok, out = steps.gate_and_push(tests)
            stage, check = "gate", (lambda t=tests: steps.gate_only(t))
            if not ok and len(remaining) > 1 and FIX_WAIT > 0:
                ok, out = fix_forward(worktree, remaining, steps, tests, out)
        if ok:
            head = git(worktree, "rev-parse", "--short", "HEAD").stdout.strip()
            for e in remaining:
                e.move("landed", commit=head)
            log(f"LANDED {' '.join(e.lane for e in remaining)} at {head} ({int(time.time() - started)} s)")
            return remaining, bounced
        if len(remaining) == 1:
            culprit = remaining[0]
        else:
            culprit, out = first_bad(worktree, remaining, steps.regen if stage == "regen" else check, out)
        remaining.remove(culprit)
        bounce(culprit, f"{stage} failed (./x why {QUEUE_LANE}): {last_lines(out)}")
    git(worktree, "reset", "--hard", "origin/master")
    return [], bounced


def after_landing(main: str) -> None:
    """Fast-forward the main checkout: the hooks and skills every session loads come from it."""
    if git(main, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != "master":
        return
    if git(main, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        log("NOTE the main checkout has uncommitted changes; not fast-forwarded")
        return
    git(main, "fetch", "-q", "origin")
    git(main, "merge", "-q", "--ff-only", "origin/master")


def cmd_run(args: argparse.Namespace, steps: Steps | None = None, wait=None, tier_of=None) -> int:
    os.makedirs(queue_dir(), exist_ok=True)
    lock = open(os.path.join(queue_dir(), "lock"), "a+", encoding="utf-8")  # noqa: SIM115 (held for the run)
    try:
        fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        print("queue: a runner is already running")
        return 0
    # Gates inherit ignored signals: under `nohup` SIGHUP stayed ignored and std.os.signal's tests (which keep an
    # ignored signal ignored, as specified) failed in every gate (2026-11-15).
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_DFL)
    main = git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    main = os.path.dirname(main) if main.endswith("/.git") else ROOT
    worktree = ensure_worktree(main)
    steps = steps or Steps(worktree)
    log(f"RUNNER started pid={os.getpid()} worktree={worktree}")
    idle_since = time.time()
    while True:
        git(worktree, "fetch", "-q", "origin")
        tier, entries = select_batch(pending(), tier_of or (lambda e: gate_tier(worktree, e)),
                                     contains=lambda a, b: git(worktree, "merge-base", "--is-ancestor", a.ref,
                                                               b.ref).returncode == 0)
        if entries:
            log(f"NEXT {tier} gate: {' '.join(e.lane for e in entries)}")
            landed, _ = run_batch(worktree, entries, steps)
            set_gating([])
            if landed:
                after_landing(main)
                steps.publish()
            idle_since = time.time()
            if args.once:
                break
            continue
        if args.once or time.time() - idle_since >= args.idle:
            break
        (wait or wait_for_work)(min(60.0, args.idle))
    log("RUNNER idle, exiting")
    lock.close()
    return 0


def wait_for_work(seconds: float) -> None:
    """Sleep until a pending entry appears (inotify through ./x wait's watcher), or `seconds`."""
    try:
        sys.path.insert(0, os.path.join(ROOT, "tools"))
        from xcli.wait import Watcher
        Watcher([state("pending")], []).wait(seconds)
    except ImportError:
        time.sleep(min(seconds, 5.0))


def nofix_path() -> str:
    return os.path.join(queue_dir(), "nofix")


def take_nofix() -> bool:
    """`./x queue nofix` was run since the batch went red (the request is used up)."""
    try:
        os.remove(nofix_path())
        return True
    except FileNotFoundError:
        return False


def cmd_nofix(args: argparse.Namespace) -> int:
    os.makedirs(queue_dir(), exist_ok=True)
    with open(nofix_path(), "w", encoding="utf-8") as f:
        f.write(now() + "\n")
    log("NOFIX requested: the red batch is taken apart now")
    print("queue: the runner stops waiting for a fix within a minute and bisects the red batch")
    return 0


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="./x queue", description="The continuous merge queue (see the module's text).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="queue a pushed lane branch; starts the runner when none is running")
    a.add_argument("lane")
    a.add_argument("--tests", default="", help='the lane\'s GATE_TESTS, e.g. "tests.unit.test_x -k name"')
    a.add_argument("--no-start", action="store_true", help="do not start a runner")
    a.set_defaults(run=cmd_add)
    r = sub.add_parser("run", help="land pending lanes batch by batch until idle (start it in the background)")
    r.add_argument("--once", action="store_true", help="one batch, then exit")
    r.add_argument("--idle", type=int, default=IDLE_SECONDS, help="exit after this many seconds without work")
    r.set_defaults(run=cmd_run)
    ls = sub.add_parser("list", help="the runner's state, the pending lanes and the last events")
    ls.add_argument("-n", type=int, default=12)
    ls.set_defaults(run=cmd_list)
    rm = sub.add_parser("rm", help="take a pending lane out of the queue")
    rm.add_argument("lane")
    rm.set_defaults(run=cmd_rm)
    nf = sub.add_parser("nofix", help="nobody will fix the red batch: bisect it now instead of waiting")
    nf.set_defaults(run=cmd_nofix)
    args = ap.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
