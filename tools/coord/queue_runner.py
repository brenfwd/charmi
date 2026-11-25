#!/usr/bin/env python3
"""The integration train: `./x queue add | edit | run | list | rm | restart | status` (the user's process, 2026-11-15).

A lane that is done is added with `./x queue add LANE --tests "..."`.  The runner takes EVERY pending lane at once
and merges them naively onto origin/<trunk> (`--no-ff`, one merge commit per lane, so master-ci's bisect can name a
lane) as branch `integ`, pushed to origin/integ; then, on origin/integ, stopping at the first red stage:

`add` first test-merges the tip (`git merge-tree`, no worktree) onto origin/<trunk> and next to each pending and
running lane, and WARNS with the clashing files and lanes (log `CLASH`, entry `clashes`); it never refuses.
`add` runs `./ci.sh --smoke --affected` (GATE_TESTS = --tests) in the lane worktree first (3 to 8 min: run the
`add` in the background); the lane is queued (ADDED) only when it passes.  `--no-smoke` skips it (docs-only lanes).

    merge  ->  ./x preflight  ->  regen (committed, pushed)  ->  spot checks (./x test, the lanes' --tests)
           ->  full gate (gate.sh full)  ->  push to master (fast-forward)  ->  LANDED, next train

A train takes at most MAX_TRAIN (8) lanes, oldest first; the rest wait for the next train.  A lane added with
`--quiet` rides alone (a train of one), and is never part of a train of others.

A merge conflict only in generated files (VS Code snapshots)
takes either side, and the regen stage regenerates them; any other conflict merges nothing of that lane, logs
`CONFLICT <lane> <files>` and waits for a fixer to push the resolved merge to origin/integ.  A red stage logs
`RED <stage> ... (./x why queue)`, but first the runner bisects: it probes prefixes of the train (master plus the
first k lanes, stages up to the red one, nothing published) and evicts the lane that makes the shortest red prefix red:
`EVICTED <lane> <stage> <evidence>`, the lane back in pending/ (held until its branch moves), the rest merged again and
landed.  A red it cannot pin on a lane (master itself red, a flake, a push or fetch stage) waits, with no deadline,
for a new commit on origin/integ; the train then starts again from preflight.  The runner cannot spawn agents: the coordinator spawns one fixer per RED or CONFLICT (not for an EVICTED)
(charmi-coordinator).  Lanes added meanwhile wait for the next train.  If master moved during the train, origin/<trunk>
is merged into integ and only the spot checks run again before the push.

State is in $CHARMI_QUEUE_DIR (default ~/.local/share/charmi-coord/queue): pending/, train/, landed/, removed/ hold
one JSON file per entry, `log` one line per event (`./x wait .../log -k 'LANDED|RED|CONFLICT' --since <last event's timestamp>` wakes on the
next one), `lock` makes the runner single.  The runner works in its own worktree ($CHARMI_SOURCE_ROOT/charmi-queue),
and its stage logs are in ~/.cache/charmi-tmp/queue (`./x why queue`), an evicted lane's in its evicted/LANE (named by the EVICTED line).  `add` installs and starts the user service
charmi-queue.service (Restart=on-failure, no idle exit; `./x queue restart | status`); `edit LANE --tests` changes a
queued lane's tests, re-read at each use.  A bare `run` exits after IDLE_SECONDS without work.  Standard library only.
"""

from __future__ import annotations

import argparse
import contextlib
import fcntl
import glob
import json
import os
import re
import shlex
import shutil
import signal
import subprocess
import sys
import time

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
sys.path.insert(0, COORD_DIR)
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import trunk`
from trunk import ORIGIN_TRUNK, TRUNK  # noqa: E402
import merge_drivers
import merge_queue
import seed_step
import session_trailer

IDLE_SECONDS = 1800
MAX_TRAIN = 8  # lanes in one train; the oldest first, the rest wait for the next train
FETCH_DELAYS = (2, 10, 30)  # seconds slept before each retry of a failed git fetch/push (network, remote hiccups)
QUEUE_LANE = "queue"  # the runner's worktree (charmi-queue) and gate log directory (./x why queue)
INTEG = "integ"  # the train's branch on origin
PUSH_POLL = 30  # seconds between looks at origin/integ while a red train waits for its fixer
# cgroup v2 weights (1..10000): the runner's service and the scopes its stages make get the maximum, lane scopes
# (tools/xcli/scope.py, lib.sh) 100 and master-ci 100, so the one gate everyone waits on is not starved by lane work.
GATE_CPU_WEIGHT = "10000"
GATE_IO_WEIGHT = "10000"
CANDIDATE_SEED_DIR = "candidate-seed"  # under the queue directory: the last candidate seed and its candidate.json
SEED_UPLOAD_FLAG = "seed-upload"  # file in the queue directory: its presence turns candidate-seed upload on
GATED_KEEP = 40  # gated-tree records kept for master-ci
EVICTED_DIR = "evicted"  # under the gate log directory: one subdirectory per evicted lane, kept across trains
GREEN_VERDICT = re.compile(r"^VERIFY [a-z-]+=0 bootstrap=0", re.MULTILINE)


# A red train bisects its lanes and evicts the culprit; False: every red waits for a fixer.
EVICT = True


LIVE_QUEUE_DIR = "~/.local/share/charmi-coord/queue"


def queue_dir() -> str:
    """$CHARMI_QUEUE_DIR, else the live queue.  Under unittest the live one is refused: a test that forgot to
    point CHARMI_QUEUE_DIR at a temporary directory once wrote a fake failure into the live log (2026-11-22)."""
    path = os.environ.get("CHARMI_QUEUE_DIR")
    if not path and "unittest" in sys.modules:
        raise RuntimeError("a test must set CHARMI_QUEUE_DIR to a temporary directory; never the live queue")
    return path or os.path.expanduser(LIVE_QUEUE_DIR)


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


def rev(cwd: str, ref: str) -> str:
    return git(cwd, "rev-parse", "--verify", "-q", f"{ref}^{{commit}}").stdout.strip()


def with_retries(cwd: str, what: str, *argv: str, delays: tuple = ()) -> subprocess.CompletedProcess:
    """`git ARGV`, run again after each of `delays` seconds while it fails; the last result.  Each failure is logged."""
    done = git(cwd, *argv)
    for delay in delays:
        if done.returncode == 0:
            break
        log(f"NOTE {what} failed ({last_lines(done.stderr, 2)}); retrying in {delay} s")
        time.sleep(delay)
        done = git(cwd, *argv)
    if done.returncode != 0:
        log(f"NOTE {what} failed: {last_lines(done.stderr, 2)}")
    return done


def fetch_or_log(cwd: str, *refs: str, delays: tuple = FETCH_DELAYS) -> bool:
    """`git fetch origin REFS`, retried with backoff; False (logged) when it still fails, so that no caller works
    from a stale origin/<trunk> as if it were current (a failed fetch once looked like a deleted branch)."""
    return with_retries(cwd, "git fetch", "fetch", "-q", "origin", *refs, delays=delays).returncode == 0


def write_entry(path: str, data: dict) -> None:
    """Write an entry's JSON atomically (tmp file + rename): a reader never sees half of it."""
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump(data, f, indent=1)
    os.replace(path + ".tmp", path)


@contextlib.contextmanager
def entry_lock():
    """Serialises the read-modify-write of entry files (add, edit, move) between the CLI and the runner."""
    os.makedirs(queue_dir(), exist_ok=True)
    with open(os.path.join(queue_dir(), "entries.lock"), "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def update_entry(path: str, **changes) -> None:
    """Merge `changes` into the entry file under the lock; FileNotFoundError when it has moved or gone."""
    with entry_lock():
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        data.update(changes)
        write_entry(path, data)


class Entry:
    """One queued lane: a branch (looked up on origin), the tests its author names for the spot checks, its file."""

    def __init__(self, path: str):
        self.path = path
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
        self.lane: str = data["lane"]
        self.cached_tests: str = data.get("tests", "")
        self.quiet: bool = bool(data.get("quiet", False))  # `add --quiet`: rides alone
        self.evicted_at: str = data.get("evicted_at", "")  # the lane tip a red train evicted it at ("" if never)
        self.ref = f"origin/{self.lane}"

    @property
    def tests(self) -> str:
        """The lane's --tests, re-read from its file at every use so `./x queue edit` takes effect in a running
        train; the value read at load time when the file is gone."""
        try:
            with open(self.path, encoding="utf-8") as f:
                self.cached_tests = json.load(f).get("tests", "")
        except (FileNotFoundError, json.JSONDecodeError):
            pass
        return self.cached_tests

    def move(self, kind: str, **extra) -> None:
        target = os.path.join(state(kind), os.path.basename(self.path))
        with entry_lock():
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
            except (FileNotFoundError, json.JSONDecodeError):  # gone or unreadable while in the train; record it all the same
                data = {"lane": self.lane, "tests": self.cached_tests}
            data.update(extra, **({"finished": now()} if kind not in ("train", "pending") else {}))
            write_entry(target, data)
            if target != self.path:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.path)
        self.path = target


def entries(kind: str) -> list[Entry]:
    """The kind's entries in order; an unreadable file is logged and skipped, never fatal to the runner."""
    found = []
    for name in sorted(n for n in os.listdir(state(kind)) if n.endswith(".json")):
        try:
            found.append(Entry(os.path.join(state(kind), name)))
        except (OSError, ValueError, KeyError, TypeError) as err:
            log(f"NOTE {kind}/{name} is unreadable, skipped: {err!r}")
    return found


def pending() -> list[Entry]:
    return entries("pending")


def in_train() -> list[Entry]:
    return entries("train")


# Words of a command line, not test targets: `--tests "uv run python -m unittest tests.unit.x"` became
# `./x test ... run -m ...`, a usage error that turned a train red (4d9e1d700, 2026-11-16).
COMMAND_WORDS = {"uv", "run", "python", "python3", "-m", "unittest", "./x", "x", "test", "q", "charmc"}


def bad_test_words(tests: str) -> list[str]:
    """The words of a --tests value that are not `./x test` targets: an option other than `-k NAME`, or a word of
    a command line.  A target that matches no test is not checked here (the merged tree does not exist yet):
    matched_tests drops it, with a NOTE, when the train runs."""
    bad, words = [], iter(tests.split())
    for word in words:
        if word == "-k":
            if next(words, None) is None:
                bad.append("-k (with no name)")
        elif word.startswith("-") or word in COMMAND_WORDS:
            bad.append(word)
    return bad


def missing_test_files(tests: str, exists) -> list[str]:
    """The file targets (words with a `/`) of a --tests value for which `exists(path)` is false."""
    words, missing = iter(tests.split()), []
    for word in words:
        if word == "-k":
            next(words, None)
        elif "/" in word and not exists(word):
            missing.append(word)
    return missing


def report_clashes(lane: str, tip: str) -> dict[str, list[str]]:
    """Warn, and record in the queue log, where the lane's tip would not merge: onto origin/<trunk> and next to the
    pending and running lanes (each on its own).  Never refuses: the train takes the lane all the same, and the
    author, who knows the code, can resolve it first (merge origin/<trunk>, or the other lane's branch)."""
    others = {e.lane: e.ref for e in pending() + in_train() if e.lane != lane and rev(ROOT, e.ref)}
    try:
        clashes = merge_queue.probe_conflicts(ROOT, tip, ORIGIN_TRUNK, others)
    except (OSError, subprocess.SubprocessError) as err:  # the probe is advice; it never stops an add
        print(f"queue: conflict probe skipped: {err!r}", file=sys.stderr)
        return {}
    for clash, files in clashes.items():
        what = ORIGIN_TRUNK if clash == ORIGIN_TRUNK else f"queued lane {clash}"
        print(f"queue: WARNING {lane} conflicts with {what}: {', '.join(files)}", file=sys.stderr)
        log(f"CLASH {lane} with {clash}: {' '.join(files)}")
    if clashes:
        print(f"queue: {lane} is queued anyway; resolve it now (git merge {ORIGIN_TRUNK}), push and `./x queue add` "
              "again, or the train's fixer does.", file=sys.stderr)
    return clashes


def smoke_plan(tests: str, machost_usable: bool) -> tuple[bool, str]:
    """(run the lane's tests on machost first, GATE_TESTS for the local ./ci.sh --smoke): the offload takes only
    test commands, so the lane's own tests go there when machost is usable and the rest of the smoke (fmt, goldens,
    the Linux-only stages) stays local, inside the machine-wide job slots (tests/slots.py)."""
    if machost_usable and tests.strip():
        return True, ""
    return False, tests


def machost_usable() -> bool:
    from xcli import remote
    return remote.decide(remote.read_health())[0]


def run_remote_tests(tests: str, out) -> bool:
    """`./x remote q test TESTS` (a local fallback inside it is fine); False when the tests fail."""
    cmd = [os.path.join(ROOT, "x"), "remote", "q", "test", *shlex.split(tests)]
    return subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, check=False).returncode == 0


def run_smoke(lane: str, tip: str, tests: str) -> bool:
    """`./ci.sh --smoke --affected` in this worktree, on the lane's own time (3 to 8 min: start it in the
    background), in the memory-capped slice with GATE_TESTS set to the lane's tests.  Red: the lane is not queued."""
    if rev(".", "HEAD") != tip:
        print(f"queue: --smoke runs this worktree's HEAD, which is not origin/{lane} ({tip[:8]}): push or check "
              "out the lane first", file=sys.stderr)
        return False
    log_path = os.path.join(queue_dir(), f"smoke-{lane.replace('/', '_')}.log")
    remote_tests, local_tests = smoke_plan(tests, machost_usable())
    cmd = ["./x", "run", "--", "env", f"GATE_TESTS={local_tests}", "./ci.sh", "--smoke", "--affected"]
    print(f"queue: smoke for {lane} (log {log_path}){', lane tests on machost' if remote_tests else ''}", flush=True)
    os.makedirs(queue_dir(), exist_ok=True)
    with open(log_path, "w", encoding="utf-8") as out:
        if remote_tests and not run_remote_tests(tests, out):
            log(f"SMOKE {lane} tip={tip[:8]} remote tests red")
            print(f"queue: lane tests RED on machost, {lane} not queued.  Last lines:\n"
                  f"{last_lines(open(log_path, encoding='utf-8').read())}", file=sys.stderr)
            return False
        code = subprocess.run(cmd, stdout=out, stderr=subprocess.STDOUT, check=False).returncode
    log(f"SMOKE {lane} tip={tip[:8]} exit={code}")
    if code:
        with open(log_path, encoding="utf-8") as f:
            print(f"queue: smoke RED (exit {code}), {lane} not queued.  Last lines:\n{last_lines(f.read())}",
                  file=sys.stderr)
    return code == 0


def cmd_add(args: argparse.Namespace) -> int:
    if args.lane in SUBCOMMANDS:
        print(f"queue: `{args.lane}` is a ./x queue subcommand, not a lane name", file=sys.stderr)
        return 2
    merge_drivers.install()  # every lane that queues gets the drivers its next merge needs
    lane = args.lane.removeprefix("origin/")
    bad = bad_test_words(args.tests or "")
    if bad:
        print(f"queue: --tests names what `./x test` takes (modules like tests.unit.test_x or std.name, files, "
              f"`-k NAME`), not a command; not targets: {' '.join(bad)}", file=sys.stderr)
        return 2
    top = ROOT
    fetched = git(top, "fetch", "-q", "origin", lane)  # one try: a branch that does not exist fails it too
    tip = rev(top, f"origin/{lane}")
    if not tip:
        print(f"queue: origin/{lane} does not exist: push the branch first (git push -u origin {lane})"
              + (f" [{last_lines(fetched.stderr, 2)}]" if fetched.returncode else ""), file=sys.stderr)
        return 2
    if git(top, "merge-base", "--is-ancestor", tip, ORIGIN_TRUNK).returncode == 0:
        print(f"queue: {lane} ({tip[:8]}) is already on {ORIGIN_TRUNK}; nothing to do")
        return 0
    if any(e.lane == lane for e in in_train()):
        print(f"queue: {lane} is in the running train (its tip when the train started); this tip goes in the next one")
    gone = missing_test_files(args.tests or "", lambda path: git(top, "cat-file", "-e", f"{tip}:{path}").returncode == 0)
    if gone:
        print(f"queue: --tests names files that do not exist on {lane} ({tip[:8]}): {' '.join(gone)}", file=sys.stderr)
        return 2
    trailers = session_trailer.offending_commits(top, ORIGIN_TRUNK, tip)
    if trailers:
        print(f"queue: {lane}: {session_trailer.refusal(trailers)}", file=sys.stderr)
        return 2
    clashes = report_clashes(lane, tip)
    if args.smoke and not run_smoke(lane, tip, args.tests):
        return 1
    name = f"{int(time.time() * 1000):015d}-{lane.replace('/', '_')}.json"
    with entry_lock():  # the duplicate check and the write are one step: two `add`s of a lane make one entry
        if any(e.lane == lane for e in pending()):
            print(f"queue: {lane} is already pending; the next train takes its tip")
            return 0
        write_entry(os.path.join(state("pending"), name),
                    {"lane": lane, "tests": args.tests, "added": now(), "tip_when_added": tip,
                     "clashes": clashes, "smoke": bool(args.smoke), "quiet": bool(args.quiet)})
    log(f"ADDED {lane} tip={tip[:8]}" + (f' TESTS="{args.tests}"' if args.tests else ""))
    if not args.no_start:
        ensure_service()
    return 0


def cmd_edit(args: argparse.Namespace) -> int:
    """Replace the tests of a pending or training lane; the runner re-reads them at its next use."""
    lane = args.lane.removeprefix("origin/")
    bad = bad_test_words(args.tests)
    if bad:
        print(f"queue: --tests names what `./x test` takes, not a command; not targets: {' '.join(bad)}", file=sys.stderr)
        return 2
    for _ in range(3):  # an entry moved to the train between the listing and the update is found again
        for e in pending() + in_train():
            if e.lane == lane:
                try:
                    update_entry(e.path, tests=args.tests)
                except FileNotFoundError:
                    break
                log(f"EDITED {lane} TESTS=\"{args.tests}\"")
                return 0
        else:
            break
    print(f"queue: {args.lane} is neither pending nor in the train", file=sys.stderr)
    return 1


def cmd_rm(args: argparse.Namespace) -> int:
    lane = args.lane.removeprefix("origin/")
    for e in pending():
        if e.lane == lane:
            e.move("removed", reason="removed by hand")
            log(f"REMOVED {e.lane}")
            return 0
    if any(e.lane == lane for e in in_train()):
        print(f"queue: {lane} is in the running train; it lands with it (a fixer can revert it on origin/{INTEG})",
              file=sys.stderr)
        return 1
    print(f"queue: {args.lane} is not pending", file=sys.stderr)
    return 1


def cmd_list(args: argparse.Namespace) -> int:
    train, waiting = in_train(), pending()
    print(f"runner: {'running' if runner_alive() else 'not running (./x queue add or restart starts the service)'}; "
          f"train {len(train)}: {' '.join(e.lane for e in train) or '-'}; "
          f"pending {len(waiting)}: {' '.join(e.lane for e in waiting) or '-'}")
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


SERVICE = "charmi-queue.service"


def unit_text(main: str) -> str:
    """The user unit that keeps the runner alive: charmi.slice, restarted on failure, never idle-exiting."""
    runner = os.path.join(main, "tools", "coord", "queue_runner.py")
    return f"""[Unit]
Description=Charmi integration train runner (./x queue)

[Service]
Type=simple
WorkingDirectory={main}
ExecStart=/usr/bin/env python3 -I {runner} run --forever
Slice=charmi.slice
MemoryMax=8G
MemorySwapMax=2G
OOMPolicy=continue
CPUWeight={GATE_CPU_WEIGHT}
IOWeight={GATE_IO_WEIGHT}
Restart=on-failure
RestartSec=30

[Install]
WantedBy=default.target
"""


def main_checkout() -> str:
    common = git(ROOT, "rev-parse", "--path-format=absolute", "--git-common-dir").stdout.strip()
    return os.path.dirname(common) if common.endswith("/.git") else ROOT


def unit_path() -> str:
    return os.path.join(os.environ.get("XDG_CONFIG_HOME") or os.path.expanduser("~/.config"), "systemd", "user", SERVICE)


def systemctl(*argv: str) -> subprocess.CompletedProcess:
    return subprocess.run(["systemctl", "--user", *argv], capture_output=True, text=True, check=False)


def install_unit() -> bool:
    """Write the unit when it is missing or stale; returns whether it changed."""
    text, path = unit_text(main_checkout()), unit_path()
    with contextlib.suppress(FileNotFoundError), open(path, encoding="utf-8") as f:
        if f.read() == text:
            return False
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    systemctl("daemon-reload")
    return True


def ensure_service() -> None:
    install_unit()
    done = systemctl("start", SERVICE)
    if done.returncode != 0:
        print(f"queue: could not start {SERVICE}: {done.stderr.strip()}", file=sys.stderr)
        return
    print(f"queue: {SERVICE} running (systemctl --user status {SERVICE}; events: {os.path.join(queue_dir(), 'log')})")


def cmd_restart(args: argparse.Namespace) -> int:
    install_unit()
    return systemctl("restart", SERVICE).returncode


def cmd_status(args: argparse.Namespace) -> int:
    done = systemctl("status", "--no-pager", "-n", "5", SERVICE)
    print(done.stdout.strip() or done.stderr.strip())
    return 0


class Steps:
    """The train's stages and its wait for a fixer.  The real ones run the repository's tools in the runner's
    worktree, each stage's output in log_dir (`./x why queue`); tests replace them."""

    def __init__(self, worktree: str):
        self.worktree = worktree
        self.probes = 0
        self.log_dir = os.path.expanduser(f"~/.cache/charmi-tmp/{QUEUE_LANE}")
        # Every lane waits on this one gate: its scopes get ten times a lane build's share of the CPUs (lib.sh).
        os.environ.setdefault("CHARMI_CPU_WEIGHT", GATE_CPU_WEIGHT)
        os.environ.setdefault("CHARMI_IO_WEIGHT", GATE_IO_WEIGHT)

    def sh(self, stage: str, *argv: str, env: dict | None = None, timeout: int = 7200,
           write_log: bool = True) -> tuple[bool, str]:
        """Run one stage; its output goes to log_dir/train-STAGE.out (unless the caller writes it), with a
        `GATE FAILED` line when it is red."""
        try:
            # stderr into stdout, in order: appended after it, git's warnings ended the output and became the
            # evidence of an EVICTED line instead of the verdict (r-codes, 2026-11-23).
            done = subprocess.run(list(argv), cwd=self.worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                  text=True, timeout=timeout, env={**os.environ, **(env or {})}, check=False)
            ok, out = done.returncode == 0, done.stdout
        except subprocess.TimeoutExpired:
            ok, out = False, f"{' '.join(argv[:3])}: no result in {timeout} s"
        if write_log:
            self.write_stage_log(stage, ok, out)
        return ok, out

    def write_stage_log(self, stage: str, ok: bool, out: str) -> None:
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, f"train-{stage.replace(' ', '-')}.out"), "w", encoding="utf-8") as f:
            f.write(out + ("" if ok else f"\nGATE FAILED {stage}\n"))

    def begin(self) -> None:
        """A new train: the previous train's stage and gate logs go, so that `./x why queue` shows only this one's."""
        self.probes = 0
        for path in glob.glob(os.path.join(self.log_dir, "*.out")) + glob.glob(os.path.join(self.log_dir, "*.log")):
            with contextlib.suppress(OSError):
                os.remove(path)
        for path in self.bisect_logs():
            shutil.rmtree(path, ignore_errors=True)

    def bisect_logs(self) -> list[str]:
        return glob.glob(os.path.join(self.log_dir, "red-*")) + glob.glob(os.path.join(self.log_dir, "probe-*"))

    def keep_red_logs(self, sha: str) -> None:
        """The logs of the red stage move to log_dir/red-SHA before the eviction bisect probes (`./x why queue`
        lists them first)."""
        keep = os.path.join(self.log_dir, f"red-{sha}")
        os.makedirs(keep, exist_ok=True)
        for path in glob.glob(os.path.join(self.log_dir, "*.out")) + glob.glob(os.path.join(self.log_dir, "*.log")):
            shutil.move(path, os.path.join(keep, os.path.basename(path)))

    def archive_eviction(self, lane: str) -> str:
        """After an eviction: the red stage's and the probes' logs move to log_dir/evicted/LANE (the lane's previous
        ones go), which begin() leaves alone: the next train starts at once and used to delete the only evidence
        (r-codes, 2026-11-23).  The directory, for `./x why`."""
        keep = os.path.join(self.log_dir, EVICTED_DIR, lane)
        shutil.rmtree(keep, ignore_errors=True)
        os.makedirs(keep)
        for path in self.bisect_logs():
            shutil.move(path, os.path.join(keep, os.path.basename(path)))
        return keep

    @contextlib.contextmanager
    def probe_logs(self):
        """The logs of one probe of the eviction bisect go to log_dir/probe-N, numbered through the train."""
        self.probes += 1
        main = self.log_dir
        self.log_dir = os.path.join(main, f"probe-{self.probes}")
        try:
            yield
        finally:
            self.log_dir = main

    def preflight(self) -> tuple[bool, str]:
        """Seconds: fmt --check, tracked scratch files, the seed check, the lint tests."""
        return self.sh("preflight", os.path.join(self.worktree, "x"), "preflight", timeout=900)

    def regen(self) -> tuple[bool, str]:
        """VS Code snapshots and decision numbers of the merged tree, committed (seconds; no charmc)."""
        ok, out = self.sh("regen", "sh", os.path.join(self.worktree, "tools", "coord", "regen.sh"),
                          "--train", env={"L": self.log_dir})
        steps = re.findall(r"^regen: (.+ \d+ s)$", out, re.MULTILINE)
        if steps:
            log("REGEN " + ", ".join(steps))
        return ok, out

    def spot(self, runs: list[list[str]]) -> tuple[bool, str]:
        """The tests the lanes named (`./x queue add --tests`), one `./x test` per run of spot_tests; red when any is
        red (the others still run, so one look shows every failure)."""
        if not runs:
            return True, "no tests named"
        results = [self.sh("spot checks", os.path.join(self.worktree, "x"), "test", *run, timeout=3600, write_log=False)
                   for run in runs]
        out = "\n".join(f"$ ./x test {' '.join(run)}\n{text}" for run, (_, text) in zip(runs, results))
        ok = all(passed for passed, _ in results)
        self.write_stage_log("spot checks", ok, out)  # every run's output, once
        return ok, out

    def gate(self) -> tuple[bool, str]:
        """The full gate, the same one a lane's `./x gate full` runs."""
        ok, out = self.sh("full gate", "sh", os.path.join(self.worktree, "tools", "coord", "gate.sh"), "full",
                          env={"LANE": QUEUE_LANE, "CHARMI_GATE_LOG_DIR": self.log_dir}, timeout=14400)
        return ok and bool(GREEN_VERDICT.search(out)), out

    def wait_for_push(self, tip: str) -> str:
        """Wait, with no deadline, until origin/integ is not `tip` (a fixer pushed); its new tip.  (A remote branch
        has nothing to watch, so this daemon looks every PUSH_POLL seconds; agents use `./x wait` on the log.)"""
        while True:
            time.sleep(PUSH_POLL)
            fetch_or_log(self.worktree, INTEG, delays=())
            new = rev(self.worktree, f"origin/{INTEG}")
            if new and new != tip:
                return new

    def publish(self) -> None:
        """After a landing: build the -O2 compiler of the new master for the agents, in the background, so the next
        train starts at once (in the foreground the -O2 build held 24 pending lanes for 10+ min after a landing,
        2026-11-16).  A publish still running is left alone: the next landing's publishes the newer master.  Its
        output goes to log_dir/train-publish.out; a failure is not fatal and nothing waits on it."""
        self.background("publish", "tools/coord", "publish_o2.sh", ["sh"], "train-publish.out")

    def candidate_seed(self) -> None:
        """After a landing: build the new master's seed in the background (candidate_seed_args), named by its source
        tree hash; the next train pins it once it is uploaded.  Uploading is off unless the queue directory has a
        `seed-upload` file (a GitHub release is outward-facing).  Logs to log_dir/train-seed.out; a failure is not fatal."""
        self.background("candidate", "tools", "coord/seed_step.py", [sys.executable, "-I"], "train-seed.out",
                        args=candidate_seed_args(rev(self.worktree, "HEAD")))

    def background(self, name: str, source_dir: str, script: str, interpreter: list[str], out_name: str,
                   args: list[str] = ()) -> None:
        """Runs `script` of a copy of the worktree's `source_dir` (the next train resets the worktree under it, and sh
        reads a script as it runs) in the background; not again while an earlier run of it is alive."""
        if not os.path.isfile(os.path.join(self.worktree, source_dir, script)):
            return
        script_name = os.path.basename(script)
        pid_file = os.path.join(queue_dir(), f"{name}.pid")
        with contextlib.suppress(FileNotFoundError, ValueError, ProcessLookupError, PermissionError):
            with open(pid_file, encoding="utf-8") as f:
                pid = int(f.read().strip())
            os.kill(pid, 0)
            if not is_process_of(pid, script_name):  # the pid was reused by another process
                raise ProcessLookupError(pid)
            log(f"NOTE {script_name} still running from an earlier landing; not started again")
            return
        tools = os.path.join(queue_dir(), f"{name}-tools")
        shutil.rmtree(tools, ignore_errors=True)
        shutil.copytree(os.path.join(self.worktree, source_dir), tools)
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, out_name), "w", encoding="utf-8") as out:
            proc = subprocess.Popen([*interpreter, os.path.join(tools, script), *args], cwd=self.worktree,
                                    stdin=subprocess.DEVNULL, stdout=out, stderr=subprocess.STDOUT,
                                    start_new_session=True)
        with open(pid_file, "w", encoding="utf-8") as f:
            f.write(f"{proc.pid}\n")


def is_publish_process(pid: int) -> bool:
    return is_process_of(pid, "publish_o2.sh")


def is_process_of(pid: int, script: str) -> bool:
    """Whether `pid` runs `script` (its command line says so); true where /proc cannot tell."""
    try:
        with open(f"/proc/{pid}/cmdline", "rb") as f:
            return script.encode() in f.read()
    except FileNotFoundError:
        return not os.path.isdir("/proc/self")  # no such process, or no /proc at all
    except OSError:
        return True


def ensure_worktree(main: str) -> str:
    """The runner's own worktree (charmi-queue); the train is pushed from it as origin/integ."""
    merge_drivers.install(main)
    source_root = os.environ.get("CHARMI_SOURCE_ROOT") or os.path.dirname(main)
    path = os.path.join(source_root, f"charmi-{QUEUE_LANE}")
    if not os.path.isdir(path):
        git(main, "worktree", "prune")
        made = git(main, "worktree", "add", "-f", "-B", QUEUE_LANE, path, ORIGIN_TRUNK)
        if made.returncode != 0:
            raise RuntimeError(f"cannot create {path}: {made.stderr.strip()}")
    return path


def last_lines(text: str, n: int = 6) -> str:
    return " | ".join(line.strip() for line in text.strip().splitlines()[-n:])[:600]


# The lines of a red stage's output that say what failed: the gate's verdict, ci.sh's failed stage rows, test failures.
FAILURE_LINE = re.compile(r"^(VERIFY |GATE |FAIL|ERROR|.*\b(FAIL|FAILED|Error|error)\b)")
GIT_WARNING = re.compile(r"^(warning|hint): ")


def failure_lines(text: str, n: int = 6) -> str:
    """The evidence of a RED or EVICTED line: the output's failure lines (the last n), else its last lines; never
    git's warnings (`warning: exhaustive rename detection was skipped`), which say nothing about the failure."""
    lines = [line for line in text.strip().splitlines() if not GIT_WARNING.match(line.strip())]
    failing = [line for line in lines if FAILURE_LINE.match(line.strip())]
    return last_lines("\n".join(failing or lines), n)


def short(worktree: str) -> str:
    return git(worktree, "rev-parse", "--short", "HEAD").stdout.strip()


UNMATCHED_PROBE = """
import sys
sys.path.insert(0, "tools")
from xcli import build
print("\\n".join(build.unmatched_targets(build.split_test_targets(sys.argv[1:]))))
"""


def matched_tests(worktree: str, entry: Entry) -> list[str]:
    """The lane's --tests words without the targets that match no test in the merged tree (`./x test` fails on
    those, and a typo in one lane must not turn the whole train red); each dropped target is logged."""
    words = entry.tests.split()
    gone = missing_test_files(entry.tests, lambda path: os.path.exists(os.path.join(worktree, path)))
    if gone:  # a file the merge removed or renamed: K0301 "cannot read input file" evicted its lane (2026-11-25)
        log(f"WARN {entry.lane}: --tests file(s) not in the merged tree, not run: {', '.join(gone)}")
        words = [w for w in words if w not in gone]
    if not words:
        return []
    done = subprocess.run([sys.executable, "-I", "-c", UNMATCHED_PROBE, *words], cwd=worktree, capture_output=True,
                          text=True, check=False, timeout=120)
    if done.returncode != 0:  # not silent: a broken probe would otherwise let every typo turn the train red
        log(f"NOTE {entry.lane}: the unmatched-targets probe failed, all --tests run: {last_lines(done.stderr)}")
        return words
    unmatched = set(done.stdout.split("\n")) - {""}
    if not unmatched:
        return words
    log(f"NOTE {entry.lane}: --tests target(s) matching no test, not run: {', '.join(sorted(unmatched))}")
    kept, args = [], iter(words)
    for word in args:
        if word == "-k":
            value = next(args, "")
            if f"-k {value}" not in unmatched and value not in unmatched:
                kept += ["-k", value]
        elif word not in unmatched and f"-k {word}" not in unmatched:  # a bare corpus name is reported as -k NAME
            kept.append(word)
    return kept


def import_closure_runs(worktree: str) -> list[list[str]]:
    """One `./x test -k ...` run of the corpus tests whose import closure reaches a std module the train changed
    (tools/affected.py --corpus-tests, capped, deterministic); none when the tool is absent or fails."""
    script = os.path.join(worktree, "tools", "affected.py")
    if not os.path.isfile(script):
        return []
    done = subprocess.run([sys.executable, "-I", script, "--corpus-tests", "--base", ORIGIN_TRUNK], cwd=worktree,
                          capture_output=True, text=True, check=False, timeout=120)
    if done.returncode != 0:
        log(f"NOTE import-closure selection failed, skipped: {last_lines(done.stderr)}")
        return []
    names = done.stdout.split()
    if names:
        log(f"IMPORT CLOSURE {len(names)} corpus test(s) added to the spot checks")
    return [[word for name in names for word in ("-k", name)]] if names else []


def spot_tests(worktree: str, train: list[Entry]) -> list[list[str]]:
    """The `./x test` runs for the train's --tests: one run of every lane's plain targets together (their union, in
    order), one run per lane that names `-k` filters, of that lane's own targets and filters, and one run of the
    corpus tests reached by the import closure of the changed std modules (import_closure_runs).  One run for all
    would apply every lane's filters to every lane's modules: a corpus `-k select` of one lane selected none of
    another's unittest modules, "no test matched" (cde23fc03, 2026-11-16)."""
    plain: list[str] = []
    filtered: list[list[str]] = []
    for e in train:
        words = matched_tests(worktree, e)
        if "-k" in words:
            if words not in filtered:
                filtered.append(words)
        else:
            plain += [w for w in words if w not in plain]
    return ([plain] if plain else []) + filtered + import_closure_runs(worktree)


def push_integ(worktree: str, force: bool = False) -> bool:
    return git(worktree, "push", "-q", *(["-f"] if force else []), "origin", f"HEAD:refs/heads/{INTEG}").returncode == 0


def candidate_dir() -> str:
    path = os.path.join(queue_dir(), CANDIDATE_SEED_DIR)
    os.makedirs(path, exist_ok=True)
    return path


def seed_upload_enabled() -> bool:
    """Uploading a candidate seed as a GitHub release asset is outward-facing: off unless the file `seed-upload`
    exists in the queue directory (`touch` it to turn it on, remove it to turn it off; no restart)."""
    return os.path.exists(os.path.join(queue_dir(), SEED_UPLOAD_FLAG))


def candidate_seed_args(sha: str) -> list[str]:
    return ["--candidate", sha, "--state-dir", candidate_dir(), *(["--upload"] if seed_upload_enabled() else [])]


def pin_candidate_seed(worktree: str) -> None:
    """Auto-pin: the uploaded candidate seed of the last landing becomes a commit on the train's integ (deps.toml
    and the seed manifest), so the train's gate checks it and lanes may use what it brought.  A failure leaves
    the train as it was."""
    before = rev(worktree, "HEAD")
    try:
        key = seed_step.pin_candidate(worktree, candidate_dir())
    except (Exception, SystemExit) as e:  # deps.die exits; a half-written pin must not reach integ
        git(worktree, "reset", "-q", "--hard", before)
        log(f"NOTE candidate seed not pinned: {e}")
        return
    if key:
        log(f"PINNED candidate seed {key}")


def merge_train(worktree: str, train: list[Entry], keep_fixes_of: str = "") -> list[str]:
    """Reset to origin/<trunk>, merge every lane of the train and publish the result as origin/integ; the lanes
    that conflict outside the generated files, logged as CONFLICT.  `keep_fixes_of` (the integ of before an
    eviction): a lane that conflicts again gets the resolution a fixer pushed there (2026-11-25: a rebuild lost two)."""
    _, _, skipped = merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in train])
    if keep_fixes_of:
        for ref, why in list(skipped):
            if replay_fixer_merge(worktree, ref, keep_fixes_of):
                skipped.remove((ref, why))
                log(f"KEPT the fixer's resolution of {ref.removeprefix('origin/')} across the eviction")
    pin_candidate_seed(worktree)
    # The runner owns integ; a new train starts it again from master.  A push that keeps failing stops the runner
    # (systemd restarts it and the train resumes) instead of gating a tree that origin/integ does not have.
    if with_retries(worktree, f"push of {INTEG}", "push", "-q", "-f", "origin", f"HEAD:refs/heads/{INTEG}",
                    delays=FETCH_DELAYS).returncode != 0:
        raise RuntimeError(f"cannot push the train to origin/{INTEG}")
    for ref, why in skipped:
        lane = ref.removeprefix("origin/")
        log(f"CONFLICT {lane} {', '.join(why)[:300]} (a fixer merges origin/{lane} into origin/{INTEG} and pushes)")
    log(f"MERGED origin/{INTEG} at {short(worktree)}")
    return [ref for ref, _ in skipped]


def start_train(worktree: str, train: list[Entry], steps) -> None:
    """Merge every lane of the train onto origin/<trunk> and publish the result as origin/integ.  A lane that
    conflicts outside the generated files is not merged: CONFLICT is logged and the train waits for its fixer."""
    for e in train:
        e.move("train")
    log(f"TRAIN {len(train)} lane(s): {' '.join(e.lane for e in train)}")
    steps.begin()
    if merge_train(worktree, train):
        await_fix(worktree, steps)


def waiting_path() -> str:
    return os.path.join(queue_dir(), "waiting")


def await_fix(worktree: str, steps) -> None:
    """Wait for a new commit on origin/integ and check it out: the train starts again from preflight.  The tip
    waited on is kept in `waiting`, so that a runner started again goes on waiting instead of gating it."""
    tip = rev(worktree, "HEAD")
    with open(waiting_path(), "w", encoding="utf-8") as f:
        f.write(tip + "\n")
    new = steps.wait_for_push(tip)
    os.remove(waiting_path())
    fetch_or_log(worktree)
    git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
    log(f"PUSHED origin/{INTEG} {tip[:9]} -> {new[:9]}: the train starts again from preflight")


def gated_dir() -> str:
    return os.path.join(queue_dir(), "gated")


def record_gated(worktree: str, gate_output: str) -> None:
    """Record that HEAD's tree passed the full gate, for master-ci (tools/master_ci.sh record_if_gated): a master
    with this tree is GREEN by this gate and is not run again.  The file `gated/<tree>` holds the gated commit, then
    the gate's summary (its logs go with the next train).  Only the newest GATED_KEEP records are kept."""
    tree = git(worktree, "rev-parse", "HEAD^{tree}").stdout.strip()
    if not tree:
        return
    os.makedirs(gated_dir(), exist_ok=True)
    summary = [line for line in gate_output.splitlines()
               if re.match(r"(BASE|HEAD|PATCHES|VERIFY|bootstrap|ci\.sh stage|  \S.* (PASS|FAIL|SKIP))", line)]
    path = os.path.join(gated_dir(), tree)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        f.write(f"{rev(worktree, 'HEAD')} gate {now()} (./x why {QUEUE_LANE})\n" + "".join(f"{line}\n" for line in summary[-40:]))
    os.replace(path + ".tmp", path)
    records = sorted(glob.glob(os.path.join(gated_dir(), "*")), key=os.path.getmtime, reverse=True)
    for old in records[GATED_KEEP:]:
        with contextlib.suppress(OSError):
            os.remove(old)


def run_stages(worktree: str, steps, train: list[Entry], upto: str = "", publish: bool = True) -> tuple[str, str]:
    """preflight, regen, spot checks, full gate on HEAD (= origin/integ); ("", "") when all are green, else the
    first red stage and its output.  The spot checks read the lanes' --tests now (`./x queue edit` mid-train counts).
    A probe of the eviction bisect stops after stage `upto` and publishes nothing."""
    stages = (("preflight", steps.preflight), ("regen", steps.regen), ("spot checks", lambda: steps.spot(spot_tests(worktree, train))),
              ("full gate", steps.gate))
    for name, run in stages:
        ok, out = run()
        if not ok:
            return name, out
        if not publish:
            if name == upto:
                break
            continue
        # A green stage that committed is published, so that landing sees integ at the head it gated: regen commits
        # the generated files, and the full gate merges a moved origin/<trunk> into HEAD (gate.sh, rebase_auto.sh).
        # Unpublished, that merge made land() take integ for moved by a fixer and start the train again, forever
        # (2026-11-18, 5 green gates of bugs-b after a master push).  A failed push means a fixer did push.
        if rev(worktree, "HEAD") != rev(worktree, f"origin/{INTEG}") and not push_integ(worktree):
            return "push", f"pushing the {name} commit to origin/{INTEG} failed: someone pushed meanwhile"
        if name == "full gate":
            record_gated(worktree, out)
        log(f"PASS {name} at {short(worktree)}")
    return "", ""


def land(worktree: str, steps, train: list[Entry]) -> tuple[str, str]:
    """Fast-forward master to the green train; ("", "") when it landed.  If master moved, origin/<trunk> is merged
    into integ (generated-file conflicts resolved and regenerated) and only the spot checks run again."""
    while True:
        if not fetch_or_log(worktree):
            return "fetch", "git fetch origin failed: cannot tell whether master or integ moved"
        if rev(worktree, f"origin/{INTEG}") != rev(worktree, "HEAD"):
            return "moved", f"origin/{INTEG} moved during the train"
        pushed = git(worktree, "push", "-q", "origin", f"HEAD:{TRUNK}")
        if pushed.returncode == 0:
            return "", ""
        if not fetch_or_log(worktree):
            return "fetch", "git fetch origin failed after the push to master was refused"
        if git(worktree, "merge-base", "--is-ancestor", ORIGIN_TRUNK, "HEAD").returncode == 0:
            # master is behind HEAD, so the push was a fast-forward and was refused for another reason: auth, a hook,
            # a protection rule.  Merging master in would change nothing: a loop.
            return "push", f"pushing to master was refused: {pushed.stderr.strip()[-500:]}"
        log(f"MASTER moved: merging {ORIGIN_TRUNK} into {INTEG}")
        base = rev(worktree, "HEAD")
        if git(worktree, "merge", "-q", "--no-ff", "--no-edit", ORIGIN_TRUNK).returncode != 0:
            resolved, bad = merge_queue._resolve_merge_conflicts(worktree, base)
            if not resolved:
                git(worktree, "merge", "--abort")
                return "conflict", f"CONFLICT master {', '.join(bad)[:300]} (a fixer merges {ORIGIN_TRUNK} into " \
                                   f"origin/{INTEG} and pushes)"
            git(worktree, "commit", "-q", "--no-edit")
            ok, out = steps.regen()  # the generated files took one side
            if not ok:
                return "regen", out
        if not push_integ(worktree):
            continue  # someone pushed to integ meanwhile: the next look sees it
        ok, out = steps.spot(spot_tests(worktree, train))
        if not ok:
            return "spot checks", out
        log(f"PASS spot checks at {short(worktree)} (on the new master)")


# Stages whose red says nothing about one lane: bisecting them would blame the wrong one.
UNPINNABLE_STAGES = ("push", "fetch", "moved", "conflict")


def probe_red(worktree: str, steps, lanes: list[Entry], stage: str) -> tuple[bool, str]:
    """Is `stage` (or one before it) red on origin/<trunk> plus `lanes` merged, with nothing published?"""
    git(worktree, "reset", "-q", "--hard", ORIGIN_TRUNK)
    merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in lanes])
    with steps.probe_logs():
        red, out = run_stages(worktree, steps, lanes, upto=stage, publish=False)
    return bool(red), out


def first_red_prefix(worktree: str, steps, train: list[Entry], stage: str, probe) -> tuple[int, str] | None:
    """The size of the shortest prefix of `train` that is red (binary search) and its output; None when even the
    whole train is not red.  `probe(lanes)` is the test; red is assumed of nothing."""
    green, red = 0, len(train)
    evidence = None
    while red - green > 1:
        mid = (green + red) // 2
        is_red, out = probe(train[:mid])
        if is_red:
            red, evidence = mid, out
        else:
            green = mid
    if evidence is None:  # the whole train was never probed (one lane, or every middle prefix green)
        is_red, evidence = probe(train[:red])
        if not is_red:
            return None
    return red, evidence


def find_culprit(worktree: str, steps, train: list[Entry], stage: str) -> tuple[Entry, Entry | None, str] | None:
    """The lane that turns the train red: the last lane of the shortest red prefix (in merge order).  Its partner:
    when it is green alone, the earlier lane it is red with (a failure of the pair only).  The evidence is the
    output of the red probe.  None when the failure is not a lane's: master itself red, or no red when probed
    again (a flake)."""
    def probe(lanes):
        return probe_red(worktree, steps, lanes, stage)

    if probe([])[0]:
        return None
    found = first_red_prefix(worktree, steps, train, stage, probe)
    if found is None:
        return None
    size, evidence = found
    culprit = train[size - 1]
    if size == 1 or probe([culprit])[0]:
        return culprit, None, evidence
    # Red only with earlier lanes: the shortest earlier prefix that, with the culprit, is red ends in the partner.
    early = train[:size - 1]
    with_culprit = first_red_prefix(worktree, steps, early, stage, lambda lanes: probe(lanes + [culprit]))
    partner = early[with_culprit[0] - 1] if with_culprit else None
    return culprit, partner, evidence


def lane_merge(worktree: str, integ: str, lane_tip: str) -> str | None:
    """The commit on `integ`'s first-parent line that merged exactly `lane_tip` (the runner's or a fixer's)."""
    merges = git(worktree, "rev-list", "--first-parent", "--merges", f"{ORIGIN_TRUNK}..{integ}").stdout.split()
    return next((m for m in merges if rev(worktree, f"{m}^2") == lane_tip), None)


def replay_fixer_merge(worktree: str, ref: str, old_integ: str) -> bool:
    """Merge `ref` again, taking the files that conflict from the merge of it on `old_integ` (a fixer's resolution).
    A revert of that merge would be simpler but poisons master: the lane's own later fix would no longer merge."""
    merge = lane_merge(worktree, old_integ, rev(worktree, ref))
    if not merge:
        return False
    git(worktree, "merge", "--no-ff", "--no-commit", ref)  # conflicts expected: the files are taken below
    conflicted = git(worktree, "diff", "--name-only", "--diff-filter=U").stdout.split()
    for path in conflicted:
        in_old = git(worktree, "cat-file", "-e", f"{merge}:{path}").returncode == 0
        done = git(worktree, "checkout", merge, "--", path) if in_old else git(worktree, "rm", "-q", "-f", "--", path)
        if done.returncode != 0:
            git(worktree, "merge", "--abort")
            return False
    if git(worktree, "commit", "--no-edit", "-q", "-m", f"Merge {ref} (resolution kept)").returncode != 0:
        git(worktree, "merge", "--abort")
        return False
    return True


def evict_culprit(worktree: str, steps, train: list[Entry], stage: str) -> bool:
    """A red train: bisect its lanes, move the culprit back to pending (held until its branch moves) and merge the
    rest again; False when the failure cannot be pinned on a lane (the fixer path)."""
    if stage in UNPINNABLE_STAGES:
        return False
    steps.keep_red_logs(short(worktree))
    old_integ = rev(worktree, f"origin/{INTEG}")
    found = find_culprit(worktree, steps, train, stage)
    if found is None:
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
        return False
    culprit, partner, evidence = found
    pair = f"(red only together with {partner.lane}) " if partner else ""
    logs = steps.archive_eviction(culprit.lane)
    log(f"EVICTED {culprit.lane} {stage} {pair}{failure_lines(evidence)} (logs: ./x why {logs}; back to pending, held "
        f"until origin/{culprit.lane} moves; its author or a fixer fixes it)")
    culprit.move("pending", evicted_at=rev(worktree, culprit.ref), evicted_stage=stage)
    train.remove(culprit)
    merge_train(worktree, train, keep_fixes_of=old_integ)
    return True


def held(worktree: str, entry: Entry) -> bool:
    """An evicted lane whose branch has not moved since: it would turn the next train red again."""
    return bool(entry.evicted_at) and entry.evicted_at == rev(worktree, entry.ref)


def unmerged(worktree: str, train: list[Entry]) -> list[str]:
    """The train's lanes whose branch is not in origin/integ: a fix that resolved some conflicts but not all, or that
    rebuilt integ without a lane.  Landing then would record those lanes as landed without their work."""
    return [e.lane for e in train if git(worktree, "merge-base", "--is-ancestor", e.ref, "HEAD").returncode != 0]


def run_train(worktree: str, train: list[Entry], steps) -> None:
    """Take the train on origin/integ through its stages, waiting for a fixer after each red one, until it lands.
    Every pass first checks that integ holds every lane of the train: no stage runs, and nothing lands, without one."""
    started = time.time()
    while True:
        missing = unmerged(worktree, train)
        if missing:
            log(f"CONFLICT {' '.join(missing)}: not merged into origin/{INTEG} (a fixer merges "
                f"{' '.join('origin/' + lane for lane in missing)} into origin/{INTEG} and pushes)")
            await_fix(worktree, steps)
            continue
        stage, out = run_stages(worktree, steps, train)
        if not stage:
            stage, out = land(worktree, steps, train)
            if not stage:
                break
        if stage == "moved":
            git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
            log(f"PUSHED origin/{INTEG} -> {short(worktree)}: the train starts again from preflight")
            continue
        if stage == "conflict":
            log(out)
        elif EVICT and evict_culprit(worktree, steps, train, stage):
            if not train:
                return
            continue
        else:
            log(f"RED {stage} at {short(worktree)} (./x why {QUEUE_LANE}): {failure_lines(out)}; "
                f"a fixer pushes the fix to origin/{INTEG}")
        await_fix(worktree, steps)
    head = short(worktree)
    for e in train:
        e.move("landed", commit=head)
    log(f"LANDED {' '.join(e.lane for e in train)} at {head} ({int(time.time() - started)} s)")


def after_landing(main: str) -> None:
    """Fast-forward the main checkout: the hooks and skills every session loads come from it."""
    if git(main, "rev-parse", "--abbrev-ref", "HEAD").stdout.strip() != TRUNK:
        return
    if git(main, "status", "--porcelain", "--untracked-files=no").stdout.strip():
        log("NOTE the main checkout has uncommitted changes; not fast-forwarded")
        return
    if fetch_or_log(main):
        git(main, "merge", "-q", "--ff-only", ORIGIN_TRUNK)


def pick_train(waiting: list[Entry]) -> list[Entry]:
    """The lanes of the next train from the pending ones (oldest first): a quiet lane alone when it is the oldest,
    else the oldest MAX_TRAIN lanes that are not quiet."""
    if waiting and waiting[0].quiet:
        return waiting[:1]
    return [e for e in waiting if not e.quiet][:MAX_TRAIN]


def next_train(worktree: str, steps) -> list[Entry]:
    """The train to run: the one a stopped runner left (resumed on origin/integ), else every pending lane that is
    not on master yet, merged into a new one."""
    train = in_train()
    integ = rev(worktree, f"origin/{INTEG}")
    if train and integ and git(worktree, "merge-base", "--is-ancestor", integ, ORIGIN_TRUNK).returncode != 0:
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
        log(f"RESUMED train {' '.join(e.lane for e in train)} at {short(worktree)}")
        with contextlib.suppress(FileNotFoundError), open(waiting_path(), encoding="utf-8") as f:
            if f.read().strip() == integ:
                await_fix(worktree, steps)
        return train
    train += pick_train([e for e in pending() if not held(worktree, e)])
    for e in list(train):
        if git(worktree, "merge-base", "--is-ancestor", e.ref, ORIGIN_TRUNK).returncode == 0:
            train.remove(e)  # landed some other way since it was queued
            e.move("landed", commit="already on master")
            log(f"LANDED {e.lane} (already on master)")
    if train:
        start_train(worktree, train, steps)
    return train


def cmd_run(args: argparse.Namespace, steps: Steps | None = None, wait=None) -> int:
    os.makedirs(queue_dir(), exist_ok=True)
    with open(os.path.join(queue_dir(), "lock"), "a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("queue: a runner is already running")
            return 0
        return run_trains(args, steps, wait)


def run_trains(args: argparse.Namespace, steps: Steps | None, wait) -> int:
    """The runner's loop (the caller holds the lock): one train after the other until idle."""
    # Gates inherit ignored signals: under `nohup` SIGHUP stayed ignored and std.os.signal's tests (which keep an
    # ignored signal ignored, as specified) failed in every gate (2026-11-15).
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_DFL)
    main = main_checkout()
    worktree = ensure_worktree(main)
    steps = steps or Steps(worktree)
    log(f"RUNNER started pid={os.getpid()} worktree={worktree}")
    idle_since = time.time()
    while True:
        if not fetch_or_log(worktree):  # no train from a stale origin/<trunk>
            if args.once:
                break
            (wait or wait_for_work)(60.0)
            continue
        train = next_train(worktree, steps)
        if train:
            run_train(worktree, train, steps)
            after_landing(main)
            steps.publish()
            steps.candidate_seed()
            idle_since = time.time()
            if args.once:
                break
            continue
        if args.once or (not args.forever and time.time() - idle_since >= args.idle):
            break
        (wait or wait_for_work)(min(60.0, args.idle) if args.idle else 60.0)
    log("RUNNER idle, exiting")
    return 0


def wait_for_work(seconds: float) -> None:
    """Sleep until a pending entry appears (inotify through ./x wait's watcher), or `seconds`."""
    try:
        tools_dir = os.path.join(ROOT, "tools")
        if tools_dir not in sys.path:
            sys.path.insert(0, tools_dir)
        from xcli.wait import Watcher
        with Watcher([state("pending")], []) as watcher:
            watcher.wait(seconds)
    except ImportError:
        time.sleep(min(seconds, 5.0))


SUBCOMMANDS = ("add", "run", "list", "rm", "edit", "restart", "status")


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(prog="./x queue", description="The integration train (see the module's text).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="a pushed lane branch is ready; ensures charmi-queue.service runs")
    a.add_argument("lane")
    a.add_argument("--tests", default="", help='the lane\'s spot checks for ./x test, e.g. "tests.unit.test_x -k name"')
    a.add_argument("--no-start", action="store_true", help="do not start a runner")
    a.add_argument("--smoke", dest="smoke", action="store_true", default=True, help=argparse.SUPPRESS)  # the default
    a.add_argument("--no-smoke", dest="smoke", action="store_false",
                   help="skip the affected smoke (./ci.sh --smoke --affected, 3 to 8 min: run `add` in the "
                        "background; red: not queued), which `add` runs by default; a no-op for docs-only lanes")
    a.add_argument("--quiet", action="store_true",
                   help=f"the lane rides alone in its own train; otherwise a train takes the {MAX_TRAIN} oldest "
                        "pending lanes and the rest wait for the next one")
    a.set_defaults(run=cmd_add)
    r = sub.add_parser("run", help="run trains of all pending lanes (the service runs this with --forever)")
    r.add_argument("--once", action="store_true", help="one train, then exit")
    r.add_argument("--idle", type=int, default=IDLE_SECONDS, help="exit after this many seconds without work")
    r.add_argument("--forever", action="store_true", help="never exit idle (the service)")
    r.set_defaults(run=cmd_run)
    ed = sub.add_parser("edit", help="replace the --tests of a pending or running lane (the runner re-reads them)")
    ed.add_argument("lane")
    ed.add_argument("--tests", required=True)
    ed.set_defaults(run=cmd_edit)
    sub.add_parser("restart", help="install the unit if needed and restart charmi-queue.service").set_defaults(run=cmd_restart)
    sub.add_parser("status", help="systemctl --user status of charmi-queue.service").set_defaults(run=cmd_status)
    ls = sub.add_parser("list", help="the runner's state, the train, the pending lanes and the last events")
    ls.add_argument("-n", type=int, default=12)
    ls.set_defaults(run=cmd_list)
    rm = sub.add_parser("rm", help="take a pending lane out of the queue")
    rm.add_argument("lane")
    rm.set_defaults(run=cmd_rm)
    args = ap.parse_args(argv)
    return args.run(args)


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
