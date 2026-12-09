#!/usr/bin/env python3
"""The landing queue: `./x queue add | edit | run | list | rm | stats | promote | restart | status` (hybrid model,
2026-11-25).

`add` classifies the lane from its diff (tools/coord/lane_class.py): `fast` when `git diff origin/<trunk>...TIP`
touches nothing of charmc/, bootstrap/, ci.sh, tests/charmc/, third_party/deps.toml or a std module charmc imports;
`optimistic` when what it touches there is in lane_class's optimistic table (diagnostics, lsp, fmt, tools, cli,
tests; small sema changes) and the category is not demoted; else `gated`.  It test-merges
the tip onto origin/<trunk> and next to each queued lane and WARNS with the clashing files (log `CLASH`); it never
refuses.  `add` refuses (exit 1, no entry) a lane whose merge onto origin/<trunk> has a source conflict or fails preflight or
regen drift (`--no-lint` skips) or whose own --tests fail at its tip (`--no-test` skips; passes are recorded per tip), so the
wave (WAVE) is only merge, preflight, regen and push.  `add` never waits for a smoke (the batch's preflight, spot checks and gate are the check);
`--smoke` opts in to `./ci.sh --smoke --affected` first (gated lanes only).  `--priority` puts the lane first on its path, alone.

Fast path (tools/coord/fast_lane.py, a thread of the runner, never behind a batch): the lane is merged onto
origin/<trunk> in the worktree charmi-queue-fast, fmt and regen drift is folded into the merge, `./x preflight` and the
lane's --tests run, and the merge (`--no-ff`, one first-parent commit per lane) is pushed to the trunk under a short
lock (push.lock).  master-ci is started at once.  A master-ci bootstrap/charmc-build RED whose bisect names a landed lane's merge is reverted
on the trunk: `REVERTED <lane> ...`, the lane to needs-author.  Its next landing reapplies the reverted work.
An optimistic lane takes the same path after fast lanes, with one more check before the push: `./ci.sh --quick
--affected` (no bootstrap, no -O2 build or variant matrix).  More than 2 reverts in a category's last 10 optimistic
landings demote it (`DEMOTED <category>`, queue_stats): its lanes are gated until `./x queue promote CATEGORY`.

Gated path: batches of at most MAX_BATCH lanes, oldest first, skipping lanes that clash with one already in the
batch (they wait for the next), merged naively (`--no-ff`) as branch `integ`, pushed to origin/integ, then:

    merge  ->  ./x preflight  ->  regen (committed, pushed)  ->  spot checks (./x test, the lanes' --tests)
           ->  smoke (tools/coord/smoke.sh: std-link, wasm, static on the dev charmc)
           ->  bootstrap (gate.sh bootstrap)  ->  push to master (fast-forward)  ->  LANDED, next batch

The batch gate is fast (the bootstrap fixpoint, no main test tier); master-ci runs the full tier on what lands.  A batch
that changes the seed or toolchain pins (FULL_GATE_*) keeps `gate.sh full`, and only that gate records the tree for
master-ci.  Priority lanes batch together, ahead of the others.  master-ci's RED is logged `TRUNK RED ... (fixer)`; only a
bootstrap or charmc-build failure reverts the culprit's merge (gated lanes record theirs).

A conflict outside the generated files (VS Code snapshots, which take a side and are regenerated) sends the lane to
needs-author when it conflicts with origin/<trunk>, else back to pending.

A red stage never waits for a person (queue_policy.py holds the decisions as pure functions; run_batch and
fast_lane.check act on them).  The failing items (spot targets, smoke checks, corpus tests on the dev compiler, a
preflight check's files, else the stage) are run again on the candidate (`FLAKE` when green), then on origin/<trunk>
alone, once per trunk commit:
  - red there the same way: `WAIVED <stage>: ... (TRUNK RED ...)`, the stage counts as green.  A red trunk holds up
    neither its fix nor other lanes; the fix is a lane (`add --priority`), `./x queue list` shows `trunk red since`.
  - an infrastructure failure (a timeout, a kill: queue_policy.is_infra) is run again, and when the trunk alone fails
    the same way the lanes go back to pending for REQUEUE_SECONDS (`INFRA ...`): never a lane's failure.
  - a failure the trunk does not have: one lane is held (`EVICTED <lane> <stage> (alone on ...)`); several are
    bisected (`BISECT`, `PROBE` per prefix, at most BISECT_BUDGET seconds) and the culprit evicted, the rest going
    on from the red stage; with no lane named the batch is split (`SPLIT`: each lane rides alone, where one look
    at the trunk decides).
A priority lane added before a batch's spot checks start joins it (`PRIORITY ... join the train`), never a
batch resumed after an eviction; later it rides the next batch.  If the trunk moved during the batch, origin/<trunk> is merged into integ
and only the spot checks run again before the push; a conflict there merges the batch again.  origin/integ is the
runner's alone (pushed for `./x why queue`; nobody else pushes it).  While it has nothing to land, the fast path's
worker checks gated lanes one by one alone on the trunk (PRECHECK: preflight, the lane's tests and the smoke its diff
touches; `CHECKED <lane>`, or needs-author with no bisect); batches take only checked lanes (priority lanes excepted).  After a landing fast-forwards the main
checkout onto new runner code the runner starts itself again between batches (`RUNNER code changed`).

needs-author: the lane is held (needs-author/) until its branch moves, then it is pending again (`RETRY`, checked
every minute by a thread of its own).  Every
hold logs `NEEDS-AUTHOR <lane> <CONFLICT|EVICTED|REVERTED|FAST-RED> <details>`, for the coordinator to relay.

State is in $CHARMI_QUEUE_DIR (default ~/.local/share/charmi-coord/queue): pending/, train/, needs-author/, landed/,
removed/ hold one JSON file per entry, `log` one line per event (`./x wait .../log -k 'LANDED|RED|NEEDS-AUTHOR'
--since <last event's timestamp>` wakes on the next one; `./x queue stats` summarises it), `lock` makes the runner
single.  The runner works in its own checkouts, colocated jj clones ($CHARMI_SOURCE_ROOT/charmi-queue, charmi-queue-fast); stage logs are
in ~/.cache/charmi-tmp/queue and queue-fast (`./x why queue`), an evicted lane's in evicted/LANE.  `add` installs and
starts the user service charmi-queue.service (Restart=on-failure, no idle exit; `./x queue restart | status`);
`edit LANE --tests` changes a queued lane's tests, re-read at each use.  A bare `run` exits after IDLE_SECONDS
without work.  At start the runner classifies pending entries that have no class and re-batches a train left by a
runner of before the hybrid model.  Standard library only.
"""

from __future__ import annotations

import argparse
import calendar
import contextlib
import datetime
import fcntl
import hashlib
import glob
import itertools
import json
import os
import re
import shlex
import shutil
import signal
import statistics
import subprocess
import sys
import threading
import time
import tomllib
from typing import NamedTuple

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
sys.path.insert(0, COORD_DIR)
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import trunk`
from trunk import ORIGIN_TRUNK, TRUNK  # noqa: E402
import canary
import lane_class
import master_ci_plan
import merge_drivers
import merge_queue
import precheck_run
import precheck_slots
import preflight_incr
import base_results
import queue_policy as policy
import seed_step
import vcs  # tools/vcs.py: git or jj checkouts
import session_trailer
from lane_class import GATED, LANDS_ALONE
from queue_policy import Action
from preflight import FMT_TREES

IDLE_SECONDS = 1800


def formattable(paths: list[str]) -> list[str]:
    """The Charmi files of ``paths`` that preflight's fmt check covers (preflight.FMT_TREES): not the VS Code
    grammar snippets, which are fragments and do not parse (ergo-lang-1's spec snapshots)."""
    return [p for p in paths if p.endswith(".charmi") and any(p.startswith(t + "/") for t in FMT_TREES)]
# A batch changing the seed or toolchain pins keeps the full gate; every other batch gets the fast gate (bootstrap
# runs in it anyway and catches changes to bootstrap/, ci.sh, gate.sh and the other dependencies).
FULL_GATE_PATHS = ("tools/wasm_seed.py",)  # the seed-cut logic
FULL_GATE_DEPS = ("seed", "llvm", "llvm-libc", "llvm-libc-macos", "llvm-libc-wasm", "libcxx", "llvm-static")  # third_party/deps.toml tables
DEPS_TOML = "third_party/deps.toml"
# At most this many targets per `./x test` of the spot checks: one call of 31 modules ran past its 3600 s at load 55
# (2026-11-28), a timeout that says nothing about the tests.  A `-k` filter counts as one target.
SPOT_CHUNK = 8
# Import-closure corpus tests in the spot checks (distance-first: the closest importers of the changed modules).  The
# lanes' own tests come first and are never capped; the full gate and master-ci cover the rest of the closure
# (2026-12-05: 200 tests added to 11 other targets ran past the stage's timeout at load 25-30).
SPOT_CORPUS_CAP = 40
SPOT_CHUNK_TIMEOUT = 1800  # seconds per `./x test` chunk of the spot checks; a chunk's timeout is INFRA, finished chunks stay done
SPOT_PROGRESS = "spot-progress.json"  # under log_dir: {"tree": HEAD tree, "done": [chunk keys]}; a retry on the same tree resumes
HEAVY_FILE = "heavy"  # under the queue directory: the runner's pid while a gated batch is in spot checks or smoke; master-ci yields
HEAVY = threading.Event()  # set while a gated batch runs spot checks or smoke: the prechecks pause
ATTRIBUTE_MAX = 12  # failing tests a dev re-run attributes a bootstrap red with; more only slow each probe
AUTOFMT_MAX = 20  # files an fmt-only red may have reformatted on integ; more is a lane's mess
FORMATTER_PATHS = ("charmc/src/fmt/", "charmc/src/frontend/")  # a change here reformats files nobody wrote
# A lane touching one of these changes what the checks accept: a red file it did not touch may be its doing.
# (The style-lint allow/baseline tsv files are per-file data: another lane lowering its rows cannot redden mine.)
RULE_PATHS = (*FORMATTER_PATHS, "tools/style_lint.py", "tools/ratchet.py", "tools/lint.py",
              "tools/preflight.py", "tools/codemods/defer_let.py", "bootstrap/")
TRAIN_CHARMC = "train-charmc"  # under the log directory: the compiler the red preflight built, for fmt probes
MAX_BATCH = 4  # lanes in one gated batch; the oldest first, the rest wait for the next batch
NEEDS_AUTHOR = "needs-author"  # state directory: lanes held until their branch moves
PUSH_LOCK = "push.lock"  # under the queue directory: held for each push to the trunk (fast lanes, batch landings)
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
# Waves (2026-12-07, user: "throughput and time-to-first-compiler at all costs; eventual correctness over always
# correct"): every pending lane, whatever its path, rides the next wave, one merge of the trunk and all of them;
# the wave is the merge, preflight, regen and the push.  The lane's own tests, lint, fmt and regen drift ran at
# `queue add` (merged_precheck, run_lane_tests), so the wave runs none of them.  No precheck, smoke,
# bootstrap or full gate: master-ci's full tier after the landing is the net (a RED dispatches a fixer).  A lane
# that conflicts with the trunk is not sent to its author: one resolver per wave gets the bug queue entry
# (dispatch_resolver) and the lane rides the wave after its resolution is pushed.
WAVE = True
RESOLVE_SECONDS = 1800  # a conflicted lane's resolver is dispatched again after this long without a push
LIVE_COORD_DIR = "~/.local/share/charmi-coord"
BUGS_JSONL = ""  # tests may set a path; else bugs_path()
AUTOPILOT_SERVICE = "charmi-autopilot.service"  # installs the trunk's compiler (tools/coord/autopilot.py)
AUTOPILOT_STATE = "~/.local/share/charmi-coord/autopilot-state.json"  # {"installed": <sha>, ...}
TTFC_WINDOW = 10  # `./x queue list` shows the median TTFC of this many newest landings
# The fast path's worker checks each gated lane alone (merge, preflight, its tests) while it has nothing to land: a
# lane that is red alone is held then, with no bisect, instead of costing a batch its stage (2026-11-26..28: 38
# evictions and 127 probes for 80 gated lanes).  A batch never waits for it: unchecked lanes ride as before.
PRECHECK = not WAVE
# A lane that does not merge leaves the batch (set_aside_conflict); False: the batch waits for a fixer's merge.
CONFLICTS_TO_AUTHOR = True


LIVE_QUEUE_DIR = "~/.local/share/charmi-coord/queue"


def queue_dir() -> str:
    """$CHARMI_QUEUE_DIR, else the live queue.  Under unittest the live one is refused: a test that forgot to
    point CHARMI_QUEUE_DIR at a temporary directory once wrote a fake failure into the live log (2026-11-22)."""
    path = os.environ.get("CHARMI_QUEUE_DIR")
    if not path and "unittest" in sys.modules:
        raise RuntimeError("a test must set CHARMI_QUEUE_DIR to a temporary directory; never the live queue")
    return path or os.path.expanduser(LIVE_QUEUE_DIR)


def bugs_path() -> str:
    """The bug queue (its dispatcher starts a fixer per entry): BUGS_JSONL, else in a test the queue dir (a temporary one), else the live file.  Under unittest the live file is refused: tests
    once appended 34 fake trunk-red entries to it (2026-12-07)."""
    if BUGS_JSONL:
        return os.path.expanduser(BUGS_JSONL)
    coord = ""
    if "unittest" in sys.modules or os.environ.get("CHARMI_QUEUE_DIR"):
        coord = queue_dir()  # a test's temporary dir; a subprocess of a test has the env but not unittest (2026-12-07)
    return os.path.join(os.path.expanduser(coord or LIVE_COORD_DIR), "bugs.jsonl")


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
    """Git plumbing through tools/vcs.py: plain git in a git checkout and in the runner's own checkouts (colocated
    jj clones); against the shared .git in a jj workspace."""
    return vcs.git(cwd, *argv, check=check)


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


def entry_lock():
    """Serialises the read-modify-write of entry files (add, edit, move) between the CLI and the runner."""
    return file_lock("entries.lock")


def update_entry(entry_file: str, **changes) -> None:
    """Merge `changes` into the entry file under the lock; FileNotFoundError when it has moved or gone."""
    with entry_lock():
        with open(entry_file, encoding="utf-8") as f:
            data = json.load(f)
        data.update(changes)
        write_entry(entry_file, data)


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
        self.lane_path: str = data.get("path", "")  # FAST, OPTIMISTIC or GATED; "" for an entry of before the hybrid model
        self.priority: bool = bool(data.get("priority", False))  # `add --priority`: first on its path, alone
        self.held_at: str = data.get("held_at", "")  # needs-author: the lane tip it is held at
        self.not_before: float = float(data.get("not_before", 0))  # a requeued lane (infrastructure) is not tried before this time
        self.checked_at: str = data.get("checked_at", "")  # the lane tip that passed the per-lane check (fast_lane.precheck)
        self.revert: str = data.get("revert", "")  # the trunk commit that reverted the lane's last fast landing
        self.merged_tip: str = data.get("merged_tip", "")  # train: the lane tip the batch merged and tests
        self.landing_merge: str = data.get("landing_merge", "")  # the lane's merge commit, written before the trunk push
        self.resolve_tip: str = data.get("resolve_tip", "")  # the lane tip a wave's resolver was dispatched for
        self.resolve_since: float = float(data.get("resolve_since", 0))  # ... and when
        self.added: str = data.get("added", "")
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

    def move(self, kind: str, expect: dict | None = None, **extra) -> bool:
        """Move the entry's file to state `kind`; False (nothing written) when the file is no longer where this
        Entry read it: another actor (the fast-lane or precheck thread, the batch, `./x queue rm`) moved it since,
        and writing the target too would leave the lane in two states (specs/tla/queue/EntryFiles.tla).  `expect`:
        fields the file must still hold, else False too: it left and came back (an ABA, QueueLife_release-listed.cfg)."""
        target = os.path.join(state(kind), os.path.basename(self.path))
        old = os.path.basename(os.path.dirname(self.path))
        if not policy.legal(old, kind):  # never fatal: the runner outlives a bug in its own bookkeeping
            log(f"NOTE {self.lane}: {old} -> {kind} is not a move of the lane state machine (queue_policy.TRANSITIONS)")
        with entry_lock():
            try:
                with open(self.path, encoding="utf-8") as f:
                    data = json.load(f)
            except FileNotFoundError:
                log(f"NOTE {self.lane}: not moved to {kind}: its entry left {old} meanwhile")
                return False
            except json.JSONDecodeError:  # unreadable: record it all the same
                data = {"lane": self.lane, "tests": self.cached_tests}
            if expect and any(data.get(key) != value for key, value in expect.items()):
                log(f"NOTE {self.lane}: not moved to {kind}: its entry changed meanwhile")
                return False
            data.update(extra, **({"finished": now()} if kind not in ("train", "pending") else {}))
            write_entry(target, data)
            if target != self.path:
                with contextlib.suppress(FileNotFoundError):
                    os.remove(self.path)
        self.path = target
        return True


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


def needing_author() -> list[Entry]:
    return entries(NEEDS_AUTHOR)


class Preempted(Exception):
    """A stage was killed because `Steps.preempt` said so (a precheck yielding to a fast lane): not a verdict."""


class EvictionRequested(Exception):
    """`./x queue evict` asked for a lane of the running train: the stage in flight was killed."""


def evict_dir() -> str:
    return state("evict")


def evict_requests() -> dict[str, str]:
    """The manual eviction requests (`./x queue evict`): lane (`/` as `%`) -> reason."""
    found = {}
    for name in sorted(n for n in os.listdir(evict_dir()) if not n.startswith(".")):
        with contextlib.suppress(OSError), open(os.path.join(evict_dir(), name), encoding="utf-8") as f:
            found[name] = f.read().strip()
    return found


def cmd_evict(args: argparse.Namespace) -> int:
    """A coordinator takes a lane out of the batch in flight: the runner abandons the stage it runs and merges the
    rest again (EVICTED <lane> (manual: ...)); a pending lane goes to needs-author at once."""
    lane = args.lane.removeprefix("origin/")
    reason = args.reason or "no reason given"
    if any(e.lane == lane for e in in_train()):
        name = lane.replace("/", "%")
        tmp = os.path.join(evict_dir(), f".{name}.tmp")
        with open(tmp, "w", encoding="utf-8") as f:
            f.write(reason + "\n")
        os.replace(tmp, os.path.join(evict_dir(), name))
        print(f"queue: eviction of {lane} requested; the runner abandons its stage and merges the rest again")
        return 0
    for e in pending():
        if e.lane == lane:
            log(f"EVICTED {lane} (manual: {reason})")
            hold_for_author(e, "EVICTED", f"(manual: {reason})")
            return 0
    print(f"queue: {lane} is not in the train or pending", file=sys.stderr)
    return 1


def apply_evictions(worktree: str, train: list[Entry]) -> bool:
    """Carry out the requested evictions of lanes in `train` (a request for another lane is dropped); True when a
    lane left, the rest merged onto a fresh origin/<trunk> again."""
    old_integ = rev(worktree, f"origin/{INTEG}")
    evicted = False
    for name, reason in evict_requests().items():
        os.remove(os.path.join(evict_dir(), name))
        entry = next((e for e in train if e.lane == name.replace("%", "/")), None)
        if entry is None:
            log(f"NOTE eviction of {name} dropped: not in the train")
            continue
        log(f"EVICTED {entry.lane} (manual: {reason})")
        hold_for_author(entry, "EVICTED", f"(manual: {reason})", worktree)
        train.remove(entry)
        evicted = True
    if evicted and train:
        merge_train(worktree, train, keep_fixes_of=old_integ)
    return evicted


def hold_for_author(entry: Entry, kind: str, details: str, worktree: str = "", *, tip: str = "", **extra) -> None:
    """Move the lane to needs-author, held at `tip` (the tip that was checked; default: its branch's tip now) until
    the branch moves, and log it in the stable form `NEEDS-AUTHOR <lane> <kind> <details>` that the coordinator
    relays to the lane's agent.  A branch that moved during a long check is thus released at once."""
    in_batch = os.path.basename(os.path.dirname(entry.path)) == "train"
    tip = tip or (entry.merged_tip if in_batch else "") or rev(worktree or ROOT, entry.ref)
    if not entry.move(NEEDS_AUTHOR, reason=kind, held_at=tip, **extra):
        return
    log(f"NEEDS-AUTHOR {entry.lane} {kind} {details} (held at {tip[:9]}: fix, rebase on {ORIGIN_TRUNK} and push; "
        "the lane is pending again once its branch moves)")


def release_moved(worktree: str) -> None:
    """Lanes in needs-author whose branch moved since they were held go back to pending (`RETRY`), classified again."""
    for e in needing_author():
        tip = rev(worktree, e.ref)
        # Two callers (the release thread, the fast pass) list at once: the other may have released the lane and the
        # batch held it again at the new tip, so the move checks the hold it listed is still the file's.
        if tip and tip != e.held_at and e.move("pending", expect={"held_at": e.held_at},
                                               path=classify_entry(worktree, e.lane, tip)):
            log(f"RETRY {e.lane} tip={tip[:8]} (origin/{e.lane} moved)")


@contextlib.contextmanager
def file_lock(name: str):
    """An exclusive flock on a file of the queue directory (one per open: threads exclude each other too)."""
    os.makedirs(queue_dir(), exist_ok=True)
    with open(os.path.join(queue_dir(), name), "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        yield


def push_lock():
    """The short lock around a push to the trunk: a fast lane's and a batch's never race."""
    return file_lock(PUSH_LOCK)


def canary_note(worktree: str, lane: str, tip: str) -> None:
    """Say, for a lane that can change what charmc accepts of the downstream apps (checkers, sema, std), that master-ci's
    canary checks them after it lands, and how to run it first.  Not a check here: it needs an -O2 build of the merged tree
    (minutes and GBs per lane); master-ci builds that tree anyway (tools/coord/canary.py)."""
    try:
        paths = list(lane_class.changed_lines(worktree, ORIGIN_TRUNK, tip))
    except (OSError, ValueError, subprocess.SubprocessError):
        return
    if canary.touches_canary_paths(paths):
        print(f"queue: {lane} touches checkers/sema/std: master-ci runs the downstream canary (Tuff, fridgie) once it lands; "
              f"run it first with your -O2 charmc: ./x canary --compiler build/wasm-bin/charmc --stdlib std", file=sys.stderr)


def classified(worktree: str, lane: str, tip: str) -> tuple[str, list[str]]:

    """lane_class.classify of the lane: (FAST, OPTIMISTIC or GATED, why); GATED, logged, when it fails."""
    try:
        return lane_class.classify(worktree, ORIGIN_TRUNK, tip, queue_dir())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
        log(f"NOTE {lane}: classification failed, gated: {err!r}")
        return GATED, [f"(classification failed: {err!r})"]


def classify_entry(worktree: str, lane: str, tip: str) -> str:
    """The lane's path (FAST, OPTIMISTIC or GATED)."""
    return classified(worktree, lane, tip)[0]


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
    """The file targets (words with a `/`) of a --tests value that name no file.  A corpus shorthand (`run/x`,
    `reject/x`) names `tests/run/x.charmi`, as `./x test` resolves it (`corpus_filter`); `-k` values are no files."""
    words, missing = iter(tests.split()), []
    for word in words:
        if word == "-k":
            next(words, None)
        elif "/" in word and not any(exists(path) for path in (word, f"{word}.charmi", f"tests/{word}",
                                                                 f"tests/{word}.charmi")):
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
        print(f"queue: {lane}: refused: {session_trailer.refusal(trailers)}", file=sys.stderr)
        return 2
    if "unittest" not in sys.modules:  # tests call the checks directly
        if not (args.no_lint and args.no_test):
            with precheck_slots.acquire(precheck_dir(), lane, bool(args.priority), master_ci_plan.mem_available_gib,
                                        note=lambda why: print(f"queue: {lane}: {why}", flush=True)) as slot:
                tree = precheck_tree(slot.index)
                checks = ((args.no_lint, "--no-lint", "preflight", lambda: merged_precheck(top, tip, tree)),
                          (args.no_test, "--no-test", "tests", lambda: run_lane_tests(top, tip, args.tests or "", tree)))
                for skip, flag, stage, check in checks:
                    if skip:
                        continue
                    slot.stage(stage)
                    red = check()
                    if red.startswith(PRECHECK_TIMED_OUT):
                        print(f"queue: {lane} ({tip[:8]}): {red}", file=sys.stderr)
                        return RETRY_EXIT
                    if red:
                        print(f"queue: {lane} ({tip[:8]}) merged onto {ORIGIN_TRUNK} {red}\n"
                              f"queue: not queued; fix, push and add again ({flag} skips this check)", file=sys.stderr)
                        return 1
    clashes = report_clashes(lane, tip)
    lane_path = classify_entry(top, lane, tip)
    canary_note(top, lane, tip)
    # Opt-in only: the smoke needs the gate slots a running batch holds, and the batch repeats its checks.
    smoke = args.smoke and lane_path == GATED
    if smoke and not run_smoke(lane, tip, args.tests):
        return 1
    name = f"{int(time.time() * 1000):015d}-{lane.replace('/', '_')}.json"
    with entry_lock():  # the duplicate check and the write are one step: two `add`s of a lane make one entry
        if any(e.lane == lane for e in pending()):
            print(f"queue: {lane} is already pending; the next train takes its tip")
            return 0
        held = [e for e in needing_author() if e.lane == lane]
        write_entry(os.path.join(state("pending"), name),
                    {"lane": lane, "tests": args.tests, "added": now(), "tip_when_added": tip,
                     "clashes": clashes, "smoke": bool(smoke), "quiet": bool(args.quiet), "path": lane_path,
                     "priority": bool(args.priority), "revert": held[0].revert if held else "",
                     "fixes": args.fixes_master_ci or ""})
        for e in held:  # the author's new add supersedes the hold; a reverted lane keeps its revert to reapply
            with contextlib.suppress(FileNotFoundError):
                os.remove(e.path)
    log(f"ADDED {lane} tip={tip[:8]} path={lane_path}" + (" priority" if args.priority else "")
        + (f' TESTS="{args.tests}"' if args.tests else ""))
    print(f"queue: {lane} queued on the {lane_path} path")
    if not args.no_start:
        ensure_service()
    return 0


PRECHECK_TREE = "~/.cache/charmi-tmp/queue-add-lint-{}"  # the worktree of precheck slot N, kept between adds (build caches)
PRECHECK_TIMEOUT = 300  # seconds per precheck command (preflight and regen take seconds; a timeout is red)
SEED_PRECHECK_TIMEOUT = 900  # preflight also stage-1-checks the whole compiler (charmc/src/main.charmi): ~1 min idle, minutes loaded
MAX_PRECHECK_TIMEOUT = 2400  # the cap of the load scaling
PRECHECK_TIMED_OUT = "precheck timed out"  # starts the text of a timeout: not the lane's failure
RETRY_EXIT = 75  # EX_TEMPFAIL: `add` gave no verdict
COLD_PRECHECK_TIMEOUT = 1200  # the first run in a slot that never went green: caches may be cold
WARM_MARK = os.path.join("build", ".precheck-warm")  # in a slot worktree once a precheck went green there
TEST_TIMEOUT = 2700  # seconds for the lane's own `./x test` at `add` (the full test_wasm took 59 min under load, 2026-12-08)
GENERATED_OUTPUTS = ("editors/vscode/test/grammar/spec", "charmc/src/backend/staticlink/recipes.charmi")


def precheck_dir() -> str:
    return os.path.join(queue_dir(), "prechecks")


def precheck_tree(index: int) -> str:
    return os.path.expanduser(PRECHECK_TREE.format(index))


def seed_from_sibling(tree: str) -> str:
    """Copy (reflink when the filesystem can) the build cache of the warmest other precheck worktree, the old
    shared `queue-add-lint` included, into the new `tree`, so a cold slot is no slower than a kept one.
    The donor, "" when there is none."""
    stem = os.path.expanduser(PRECHECK_TREE.format("")).rstrip("-")
    donors = [d for d in glob.glob(stem) + glob.glob(stem + "-*") if d != tree and os.path.isdir(os.path.join(d, "build"))]
    if not donors:
        return ""
    donor = max(donors, key=lambda d: os.path.getmtime(os.path.join(d, "build")))
    copied = subprocess.run(["cp", "-a", "--reflink=auto", os.path.join(donor, "build"), os.path.join(tree, "build")],
                            check=False, capture_output=True)
    return donor if copied.returncode == 0 else ""


def load_factor() -> float:
    """1.0 on an idle host, more as the 1-minute load average passes the CPU count."""
    try:
        return max(1.0, os.getloadavg()[0] / (os.cpu_count() or 1))
    except OSError:
        return 1.0


def precheck_timeout(tree: str, seed_step: bool = False) -> int:
    """`PRECHECK_TIMEOUT` in a warm slot; a longer one (said once) while this slot has never been green.  With the
    seed whole-compiler step (`seed_step`) at least `SEED_PRECHECK_TIMEOUT`, scaled by the host load, capped."""
    if os.path.exists(os.path.join(tree, WARM_MARK)):
        base = PRECHECK_TIMEOUT
    else:
        print(f"queue: first precheck in a new slot ({tree}): caches are cold, allowing {COLD_PRECHECK_TIMEOUT // 60} min",
              flush=True)
        base = COLD_PRECHECK_TIMEOUT
    if not seed_step:
        return base
    return min(MAX_PRECHECK_TIMEOUT, int(max(base, SEED_PRECHECK_TIMEOUT) * load_factor()))


def seed_step_changed(top: str, tree: str) -> bool:
    """Whether the lane (merged in `tree`) changes what the seed's whole-compiler check covers."""
    changed = git(tree, "diff", "--name-only", rev(top, ORIGIN_TRUNK), "HEAD").stdout.split()
    return bool(preflight_incr.seed_entries(changed, tree))


def mark_warm(tree: str) -> None:
    mark = os.path.join(tree, WARM_MARK)
    os.makedirs(os.path.dirname(mark), exist_ok=True)
    with open(mark, "w", encoding="utf-8") as f:
        f.write(now() + "\n")


def timed_out(timeout: float) -> str:
    return f"timed out after {timeout} s"


def precheck_timeout_why(step: str, stall: int) -> str:
    return (f"{PRECHECK_TIMED_OUT}: `{step}` made no progress (no output, no CPU) for {stall} s (the host is loaded); "
            f"this is not a failure of the lane, add again")


def run_precheck_step(tree: str, argv: list[str], stall: int, name: str) -> tuple[bool, str]:
    """(green, output) of a precheck step: started when memory covers its measured peak, killed only on a stall;
    a stall is `timed_out(stall)` as the output."""
    ran = precheck_run.run_admitted(argv, tree, stall, os.path.join(precheck_dir(), f"{name}-peak-kb"),
                                    master_ci_plan.mem_available_gib, note=lambda why: print(f"queue: {why}", flush=True))
    return ran.ok, timed_out(stall) if ran.stalled else ran.output


def run_in(tree: str, argv: list[str], timeout: int) -> tuple[bool, str]:
    """(green, output) of a command in `tree`; a timeout is red."""
    try:
        done = subprocess.run(argv, cwd=tree, capture_output=True, text=True, timeout=timeout, check=False)
    except subprocess.TimeoutExpired:
        return False, timed_out(timeout)
    return done.returncode == 0, done.stdout + done.stderr


def merged_tree(top: str, tip: str, tree: str) -> str:
    """Make `tree` (a worktree kept for it) the trunk with `tip` merged in; "" when clean, else why not."""
    if not os.path.isdir(tree):
        os.makedirs(os.path.dirname(tree), exist_ok=True)
        with file_lock("add-worktree.lock"):  # git's own locks do not cover two `worktree add`s at once
            if git(top, "worktree", "add", "-q", "--detach", tree, ORIGIN_TRUNK).returncode != 0:
                return "cannot be checked: the precheck worktree cannot be created"
        seed_from_sibling(tree)
    git(tree, "reset", "-q", "--hard")
    git(tree, "clean", "-qfd")
    if git(tree, "checkout", "-q", "--detach", rev(top, ORIGIN_TRUNK)).returncode != 0:
        return "cannot be checked: the trunk does not check out in the precheck worktree"
    merged = git(tree, "-c", "user.name=queue", "-c", "user.email=queue@localhost", "merge", "-q", "--no-edit", tip)
    if merged.returncode != 0:
        files = git(tree, "diff", "--name-only", "--diff-filter=U").stdout.split()
        git(tree, "merge", "--abort")
        return (f"has a source conflict in {' '.join(files[:8]) or 'the merge'}: merge {ORIGIN_TRUNK} into the lane, "
                f"resolve, push")
    return ""


def merged_precheck(top: str, tip: str, tree: str) -> str:
    """Why `tip` merged onto the trunk would be evicted by the wave: "" when green, else the refusal.  A source
    conflict, `./x preflight` (lint, ratchet, fmt --check of the changed files, scratch files, seed) or regen drift
    (VS Code snapshots, the recipe table).  Seconds (2026-12-07: two of eight lanes were evicted by a ratchet the wave
    found, 20-40 min each; the author sees it here)."""
    why = merged_tree(top, tip, tree)
    if why:
        return why
    timeout = precheck_timeout(tree, seed_step_changed(top, tree))
    ok, out = run_precheck_step(tree, [os.path.join(tree, "x"), "preflight"], timeout, "preflight")
    if out == timed_out(timeout):
        return precheck_timeout_why("./x preflight", timeout)
    if not ok:
        return (f"fails `./x preflight` (`./x ratchet --update`, `./x fmt`, split a long file):\n"
                f"{last_lines(out, 12)}")
    ok, out = run_precheck_step(tree, ["sh", os.path.join(tree, "tools", "coord", "regen.sh"), "--no-commit"], timeout,
                                "regen")
    if out == timed_out(timeout):
        return precheck_timeout_why("regen.sh", timeout)
    drift = [line[3:] for line in git(tree, "status", "--porcelain", "--", *GENERATED_OUTPUTS).stdout.splitlines()]
    if not ok or drift:
        return ("has regen drift (`./x regen`, commit the generated files, push):\n"
                + (last_lines(out, 12) if not ok else "\n".join(drift[:12])))
    mark_warm(tree)
    return ""


def run_lane_tests(top: str, tip: str, tests: str, tree: str) -> str:
    """The lane's own tests (`--tests`) on `tip` merged onto the trunk, before it queues: "" when they pass (a
    pass is recorded for the tip and the tests, so a second `add` of it does not run them again), else the failing
    output; a timeout is red.  The wave does not run them."""
    words = tests.split()
    if not words:
        return ""
    mark = os.path.join(state("tested"), f"{tip}-{hashlib.sha1(tests.encode()).hexdigest()[:12]}")
    if os.path.exists(mark):
        return ""
    why = merged_tree(top, tip, tree)
    if why:
        return why
    ok, out = run_in(tree, [os.path.join(tree, "x"), "test", *words], TEST_TIMEOUT)
    if out == timed_out(TEST_TIMEOUT):
        return (f"exceeded the {TEST_TIMEOUT // 60} min cap for its own tests (`./x test {tests}`): name fewer or narrower "
                f"--tests (one file, `-k NAME`) and leave the rest to master-ci")
    if not ok:
        return f"fails its own tests (`./x test {tests}`):\n{last_lines(out, 20)}"
    with open(mark, "w", encoding="utf-8") as f:
        f.write(now() + "\n")
    return ""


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
    for e in pending() + needing_author():
        if e.lane == lane:
            if not e.move("removed", reason="removed by hand"):  # the runner took it meanwhile
                break
            log(f"REMOVED {e.lane}")
            return 0
    if any(e.lane == lane for e in in_train()):
        print(f"queue: {lane} is in the running train; it lands with it (a fixer can revert it on origin/{INTEG})",
              file=sys.stderr)
        return 1
    print(f"queue: {args.lane} is not pending", file=sys.stderr)
    return 1


def cmd_list(args: argparse.Namespace) -> int:
    train, waiting, held = in_train(), pending(), needing_author()
    print(f"runner: {'running' if runner_alive() else 'not running (./x queue add or restart starts the service)'}; "
          f"batch {len(train)}: {' '.join(e.lane for e in train) or '-'}; "
          f"pending {len(waiting)}: {' '.join(listed(e) for e in waiting) or '-'}")
    for e in held:
        with contextlib.suppress(OSError, ValueError):
            with open(e.path, encoding="utf-8") as f:
                reason = json.load(f).get("reason", "")
            print(f"needs-author: {e.lane} {reason} (held at {e.held_at[:9]}; pending again once origin/{e.lane} moves)")
    checking = precheck_slots.describe(precheck_dir())
    if checking:
        print(f"prechecks: {checking}")
    red = trunk_red()
    if red:
        print(f"trunk red since {red['since']}, last at {red['trunk'][:9]} (waived, not blocking; the fix is a --priority lane): "
              + "; ".join(f"{stage}: {' '.join(items)[:120]}" for stage, items in red["stages"].items()))
    for row in master_ci_plan.summary(os.path.expanduser(MASTER_CI_DIR)):
        print(f"master-ci {row[:200]}")
    path = os.path.join(queue_dir(), "log")
    if os.path.isfile(path):
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
        median = ttfc_median(lines)
        if median:
            print(f"TTFC median {median[0] // 60} min {median[0] % 60} s (last {median[1]} installs; queue add -> installed charmc)")
        for line in lines[-args.n:]:
            print(f"  {line[:220]}")
    return 0


def listed(entry: Entry) -> str:
    """A pending lane as `./x queue list` shows it: `lane(fast)`, `lane(gated,priority)`, `lane(?)` unclassified."""
    marks = "".join(f",{word}" for word, on in (("priority", entry.priority), ("checked", entry.checked_at), ("alone", entry.quiet),
                                                 ("backed-off", backed_off(entry))) if on)
    return f"{entry.lane}({entry.lane_path or '?'}{marks})"


def cmd_trunk_green(args: argparse.Namespace) -> int:
    """Clear the trunk-red record by hand (a stale one waives real failures)."""
    known = trunk_red()
    clear_trunk_red()
    log(f"TRUNK GREEN by hand: dropped the trunk-red record ({' '.join(known.get('stages', {})) or 'none'})")
    print("trunk-red record cleared" if known else "no trunk-red record")
    return 0


def cmd_stats(args: argparse.Namespace) -> int:
    import queue_stats
    return queue_stats.report(os.path.join(queue_dir(), "log"), days=args.days)


def cmd_promote(args: argparse.Namespace) -> int:
    """Undo a DEMOTED line: the category's lanes are optimistic again, with a fresh revert window."""
    categories = [c for c, _ in lane_class.OPTIMISTIC_PATHS] + [lane_class.SMALL]
    if args.category not in categories:
        print(f"queue: no optimistic category {args.category!r}; one of {' '.join(categories)}", file=sys.stderr)
        return 2
    if args.category not in lane_class.demoted_categories(queue_dir()):
        print(f"queue: {args.category} is not demoted")
        return 0
    log(f"PROMOTED {args.category} (by hand)")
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
MASTER_CI_SERVICE = "charmi-master-ci.service"
MASTER_CI_DIR = "~/.cache/charmi-tmp/master-ci"  # master-ci's verdicts: `latest`, `culprit` (tools/master_ci.sh)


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
    try:
        return vcs.main_checkout(ROOT)
    except vcs.VcsError:
        return ROOT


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


def update_checkout(main: str) -> None:
    """Bring the checkout the unit runs the runner from up to origin/<trunk> (fast-forward only), so that a restart
    runs the code just landed: 2026-11-28 a restart after a runner fix ran the code of before it, because a push
    from a worktree leaves this checkout behind.  A checkout off the trunk or with local commits is left alone."""
    if not fetch_or_log(main, TRUNK):
        return
    branch = vcs.branch(main)
    if branch not in ("", TRUNK) and vcs.checkout_trunk(TRUNK, main):  # a lane branch left by an agent, no local changes
        print(f"queue: MOVED {main} from {branch} to {TRUNK}", file=sys.stderr)
        return
    if branch != TRUNK and (branch or vcs.status(main, untracked=False)):  # a clean detached HEAD is taken onto the trunk
        print(f"queue: {main} is on {branch or 'a detached HEAD'}, not {TRUNK}: the runner runs its code", file=sys.stderr)
        return
    if not vcs.fast_forward(ORIGIN_TRUNK, main, TRUNK):
        print(f"queue: {main} cannot fast-forward to {ORIGIN_TRUNK}: the runner runs its code", file=sys.stderr)


def cmd_restart(args: argparse.Namespace) -> int:
    update_checkout(main_checkout())
    install_unit()
    return systemctl("restart", SERVICE).returncode


def cmd_status(args: argparse.Namespace) -> int:
    done = systemctl("status", "--no-pager", "-n", "5", SERVICE)
    print(done.stdout.strip() or done.stderr.strip())
    return 0


def cmd_status_page(args: argparse.Namespace) -> int:
    import queue_status_server
    return queue_status_server.serve(args.port)


EVICT_POLL_SECONDS = 3.0  # how often a running stage looks for a manual eviction request


def running_commands(pid: int, limit: int = 3) -> str:
    """The newest commands of the session `pid` leads (a stage started its own), so a timeout names the test that was
    still running: a hang shows one stuck command, load a different one each time."""
    ps = subprocess.run(["ps", "--sid", str(pid), "-o", "args="], capture_output=True, text=True, check=False)
    lines = [line.strip()[:200] for line in ps.stdout.splitlines() if line.strip()]
    return " | ".join(lines[-limit:])


def kill_group(proc: subprocess.Popen) -> None:
    """Kill a stage's process group (it started its own session) and reap it."""
    vcs.stop_group(proc)


def spot_progress(path: str, tree: str, base: str = "", lanes: list[str] | None = None) -> list[str]:
    """The chunk keys already green on `tree`, or on a batch of the same trunk `base` whose lane tips include all of
    `lanes`: the batch less an evicted lane (2026-12-06: each eviction ran every chunk again, 15-25 min).  A green
    chunk of the larger batch is taken as green for the smaller; master-ci runs the full tier on what lands.
    Empty for another tree and base, no tree or no record."""
    if not tree:
        return []
    try:
        with open(path, encoding="utf-8") as f:
            data = json.load(f)
    except (OSError, ValueError):
        return []
    if data.get("tree") == tree:
        return list(data.get("done", []))
    if base and lanes and data.get("base") == base and set(lanes) <= set(data.get("lanes", [])):
        return list(data.get("done", []))
    return []


def merged_lane_tips(worktree: str) -> list[str]:
    """The tips the first-parent merges of HEAD since origin/<trunk> brought in (the batch's lanes)."""
    out = git(worktree, "log", "--first-parent", "--merges", "--format=%P", f"{ORIGIN_TRUNK}..HEAD").stdout
    return sorted(parents.split()[1] for parents in out.splitlines() if len(parents.split()) > 1)


def write_json(path: str, data: dict) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        json.dump(data, f)


@contextlib.contextmanager
def heavy_stage():
    """A gated batch's CPU-heavy stage: the prechecks pause (HEAVY) and master-ci yields (HEAVY_FILE holds our pid)."""
    marker = os.path.join(queue_dir(), HEAVY_FILE)
    HEAVY.set()
    with contextlib.suppress(OSError):
        with open(marker, "w", encoding="utf-8") as f:
            f.write(str(os.getpid()))
    try:
        yield
    finally:
        HEAVY.clear()
        with contextlib.suppress(OSError):
            os.remove(marker)


# Variables naming one tree's artifacts that a stage must not inherit from the runner's environment: CHARMC (the
# compiler under test) and a cache directory the runner was started with.
TREE_PRIVATE_ENV = ("CHARMC", "CHARMI_LLVM_LIBC_CACHE")


class Steps:
    """The train's stages and its wait for a fixer.  The real ones run the repository's tools in the runner's
    worktree, each stage's output in log_dir (`./x why queue`); tests replace them."""

    def __init__(self, worktree: str, logs: str = QUEUE_LANE):
        self.worktree = worktree
        self.probes = 0
        self.heavy = True  # spot checks mark the heavy stage; a fast lane's and a precheck's do not (see heavy_scope)
        self.preempt = lambda: False  # polled while a stage runs: true kills it (Preempted); the precheck's yield to a fast lane
        self.train_charmc = ""  # the compiler the red preflight built (saved by keep_red_logs), for fmt probes
        self.log_dir = os.path.expanduser(f"~/.cache/charmi-tmp/{logs}")
        self.master_ci_dir = os.path.expanduser(MASTER_CI_DIR)
        # Every lane waits on this one gate: its scopes get ten times a lane build's share of the CPUs (lib.sh).
        os.environ.setdefault("CHARMI_CPU_WEIGHT", GATE_CPU_WEIGHT)
        os.environ.setdefault("CHARMI_IO_WEIGHT", GATE_IO_WEIGHT)

    def sh(self, stage: str, *argv: str, env: dict | None = None, timeout: int = 7200,
           write_log: bool = True) -> tuple[bool, str]:
        """Run one stage; its output goes to log_dir/train-STAGE.out (unless the caller writes it), with a
        `GATE FAILED` line when it is red."""
        # stderr into stdout, in order: appended after it, git's warnings ended the output and became the
        # evidence of an EVICTED line instead of the verdict (r-codes, 2026-11-23).
        proc = subprocess.Popen(list(argv), cwd=self.worktree, stdout=subprocess.PIPE, stderr=subprocess.STDOUT,
                                text=True, env={**self.isolated_env(), **(env or {})}, start_new_session=True)
        deadline = time.monotonic() + timeout
        while True:
            try:
                out, _ = proc.communicate(timeout=EVICT_POLL_SECONDS)
                ok = proc.returncode == 0
                break
            except subprocess.TimeoutExpired:
                if evict_requests():  # only this stage's own process group dies
                    kill_group(proc)
                    raise EvictionRequested() from None
                if self.preempt():
                    kill_group(proc)
                    raise Preempted() from None
                if time.monotonic() >= deadline:
                    running = running_commands(proc.pid)
                    kill_group(proc)
                    ok, out = False, f"{' '.join(argv[:3])}: no result in {timeout} s; still running: {running}"
                    break
        if write_log:
            self.write_stage_log(stage, ok, out)
        return ok, out

    def write_stage_log(self, stage: str, ok: bool, out: str) -> None:
        os.makedirs(self.log_dir, exist_ok=True)
        with open(os.path.join(self.log_dir, f"train-{stage.replace(' ', '-')}.out"), "w", encoding="utf-8") as f:
            f.write(out + ("" if ok else f"\nGATE FAILED {stage}\n"))

    def isolated_env(self) -> dict:
        """The environment of a stage: no inherited CHARMC (a compiler of another tree).  Vendored libraries need
        nothing more: charmc links only the entry of its own tree's recipe (recipes.charmi)."""
        return {k: v for k, v in os.environ.items() if k not in TREE_PRIVATE_ENV}

    def begin(self) -> None:
        """A new train: the previous train's stage and gate logs go, so that `./x why queue` shows only this one's."""
        self.probes = 0
        self.train_charmc = ""
        with contextlib.suppress(OSError):
            os.remove(os.path.join(self.log_dir, TRAIN_CHARMC))
        for path in glob.glob(os.path.join(self.log_dir, "*.out")) + glob.glob(os.path.join(self.log_dir, "*.log")):
            with contextlib.suppress(OSError):
                os.remove(path)
        for path in self.bisect_logs():
            shutil.rmtree(path, ignore_errors=True)

    def bisect_logs(self) -> list[str]:
        return glob.glob(os.path.join(self.log_dir, "red-*")) + glob.glob(os.path.join(self.log_dir, "probe-*"))

    def keep_red_logs(self, sha: str) -> None:
        """The logs of the red stage move to log_dir/red-SHA before the eviction bisect probes (`./x why queue`
        lists them first).  The dev compiler the red preflight built is kept too: fmt probes judge by it."""
        built = os.path.join(self.worktree, "build", "dev", "charmc")
        if os.path.isfile(built):
            self.train_charmc = shutil.copy2(built, os.path.join(self.log_dir, TRAIN_CHARMC))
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

    def preflight(self, only: str | None = None, train_charmc: bool = False) -> tuple[bool, str]:
        """Seconds: fmt --check, tracked scratch files, the seed check, the lint tests.  `only`: one check (a probe's
        question); `train_charmc`: fmt by the compiler the red run built, not one built for this tree."""
        argv = ["--only", only] if only else []
        env = {"CHARMC": self.train_charmc} if train_charmc and self.train_charmc else None
        ok, out = self.sh("preflight", os.path.join(self.worktree, "x"), "preflight", *argv, timeout=900, env=env)
        laps = re.findall(r"^preflight: ([\w-]+ \d+ s)$", out, re.MULTILINE)
        if laps:
            log("PREFLIGHT " + ", ".join(laps))
        return ok, out

    def style_update(self) -> tuple[bool, str]:
        """Delete or lower the style-lint baseline rows (`./x style-lint --update`); the caller checks and commits."""
        return self.sh("style", os.path.join(self.worktree, "x"), "style-lint", "--update")

    def ratchet_update(self) -> tuple[bool, str]:
        """Lower tools/ratchet.json to the current counts (`./x ratchet --update`); the caller checks and commits."""
        return self.sh("ratchet", os.path.join(self.worktree, "x"), "ratchet", "--update")

    def fmt(self, files: list[str]) -> tuple[bool, str]:
        """Format `files` with this tree's dev compiler (the red preflight just built it) and commit them."""
        ok, out = self.sh("fmt", os.path.join(self.worktree, "x"), "fmt", *files)
        if ok and git(self.worktree, "status", "--porcelain", "--", *files).stdout.strip():
            git(self.worktree, "add", "--", *files)
            ok = git(self.worktree, "commit", "-q", "-m", f"integ: charmi fmt ({' '.join(files)})").returncode == 0
        else:
            ok = False  # nothing changed: the formatter does not agree with the check
        return ok, out

    def regen(self) -> tuple[bool, str]:
        """VS Code snapshots and decision numbers of the merged tree, committed (seconds; no charmc)."""
        ok, out = self.sh("regen", "sh", os.path.join(self.worktree, "tools", "coord", "regen.sh"),
                          "--train", env={"L": self.log_dir})
        steps = re.findall(r"^regen: (.+ \d+ s)$", out, re.MULTILINE)
        if steps:
            log("REGEN " + ", ".join(steps))
        return ok, out

    def heavy_scope(self):
        """heavy_stage for a gated batch's Steps; nothing for a precheck's or fast lane's own, which would otherwise
        set HEAVY and preempt themselves (precheck_steps.preempt is HEAVY.is_set)."""
        return heavy_stage() if self.heavy else contextlib.nullcontext()

    def spot(self, runs: list[list[str]]) -> tuple[bool, str]:
        """The tests the lanes named (`./x queue add --tests`), one `./x test` per run of spot_tests; red when any is
        red (the others still run, so one look shows every failure)."""
        if not runs:
            return True, "no tests named"
        tree = git(self.worktree, "rev-parse", "HEAD^{tree}").stdout.strip()
        progress = os.path.join(self.log_dir, SPOT_PROGRESS)
        base = rev(self.worktree, ORIGIN_TRUNK)
        lanes = merged_lane_tips(self.worktree)
        done = spot_progress(progress, tree, base, lanes)
        def one(run: list[str]) -> tuple[bool, str]:
            if " ".join(run) in done:
                return True, "(green earlier on this tree: skipped)"
            return self.sh("spot checks", os.path.join(self.worktree, "x"), "test", *run,
                           timeout=SPOT_CHUNK_TIMEOUT, write_log=False)

        with self.heavy_scope():
            results = [one(run) for run in runs]  # a timeout is red (INFRA), never green
        for run, (ok, _) in zip(runs, results):
            key = " ".join(run)
            if ok and tree and key not in done:
                done.append(key)
        if tree:
            write_json(progress, {"tree": tree, "base": base, "lanes": lanes, "done": done})
        out = "\n".join(f"$ ./x test {' '.join(run)}\n{text}" for run, (_, text) in zip(runs, results))
        ok = all(passed for passed, _ in results)
        self.write_stage_log("spot checks", ok, out)  # every run's output, once
        return ok, out

    def dev_rerun(self, names: list[str]) -> tuple[bool, str]:
        """The corpus tests `names` on this tree's dev charmc (the stage-1 compiler; ~2 min instead of a 20-minute
        bootstrap).  The dev charmc is rebuilt when `HEAD:charmc` differs from the stamp of the last build (a mtime
        check misses a deleted source file); std is read from the tree, not embedded, so it needs no stamp.  Names the
        tree lacks are dropped: green when none is left.  `--local`: the bootstrap red is Linux's."""
        words = drop_unmatched(self.worktree, [w for name in names for w in ("-k", name)], "dev re-run")
        if not words:
            ok, out = True, "no failing test is in this tree"
            self.write_stage_log("dev re-run", ok, out)
            return ok, out
        ok, out = self.ensure_dev_charmc()
        if not ok:
            self.write_stage_log("dev re-run", ok, out)
            return ok, out
        return self.sh("dev re-run", os.path.join(self.worktree, "x"), "test", "--local", *words,
                       env=self.dev_env(), timeout=1800)

    def dev_env(self) -> dict[str, str]:
        return {"CHARMC": os.path.join(self.worktree, "build", "dev", "charmc")}

    def ensure_dev_charmc(self) -> tuple[bool, str]:
        """build/dev/charmc for this tree, rebuilt when `HEAD:charmc` differs from the stamp of the last build."""
        dev = os.path.join(self.worktree, "build", "dev")
        stamp = os.path.join(dev, DEV_STAMP)
        tree = git(self.worktree, "rev-parse", "HEAD:charmc").stdout.strip()
        if read_text(stamp) == tree:
            return True, ""
        ok, out = self.sh("dev build", "sh", os.path.join(self.worktree, "tools", "coord", "devbuild.sh"),
                          timeout=3600, write_log=False)
        if not ok:
            return False, f"dev build failed\n{out}"
        os.makedirs(dev, exist_ok=True)
        with open(stamp, "w", encoding="utf-8") as f:
            f.write(tree)
        return True, ""

    def smoke(self, checks: list[str] | None = None, heavy: bool = True) -> tuple[bool, str]:
        """tools/coord/smoke.sh (std-link, wasm, static: what only master-ci caught) with this tree's dev charmc; `checks`
        names the ones to run (a probe re-runs the failing ones).  Logs one `SMOKE` line with each check's seconds.
        `heavy` marks the stage (heavy_stage); a precheck's own smoke does not, or it would pause itself."""
        ok, out = self.ensure_dev_charmc()
        if not ok:
            self.write_stage_log("smoke", ok, out)
            return ok, out
        with self.heavy_scope() if heavy else contextlib.nullcontext():  # a precheck's probes too (2026-12-07)
            ok, out = self.sh("smoke", os.path.join(self.worktree, "x"), "run", "--", "sh",
                              os.path.join(self.worktree, "tools", "coord", "smoke.sh"), *(checks or []),
                              env=self.dev_env(), timeout=600)
        laps = SMOKE_LAP.findall(out)
        if laps:
            log("SMOKE " + ", ".join(f"{name} {secs} s" for name, secs in laps))
        return ok, out

    def spot_rerun(self, runs: list[list[str]]) -> tuple[bool, str]:
        """The failing targets of a red spot stage (spot_failures) on this tree's dev charmc: one `./x test --local`
        per run, in the format of `spot` (so a red one is parsed again).  Targets the tree lacks are dropped (a lane
        added the test): green when none is left.  No preflight or regen: the targets need neither."""
        kept = [words for words in (drop_unmatched(self.worktree, run, "spot re-run") for run in runs) if words]
        if not kept:
            ok, out = True, "no failing test is in this tree"
            self.write_stage_log("spot re-run", ok, out)
            return ok, out
        ok, out = self.ensure_dev_charmc()
        if ok:
            results = [self.sh("spot re-run", os.path.join(self.worktree, "x"), "test", "--local", *words,
                               env=self.dev_env(), timeout=1800, write_log=False) for words in kept]
            out = "\n".join(f"$ ./x test {' '.join(words)}\n{text}" for words, (_, text) in zip(kept, results))
            ok = all(passed for passed, _ in results)
        self.write_stage_log("spot re-run", ok, out)
        return ok, out

    def quick(self) -> tuple[bool, str]:
        """An optimistic lane's last check: ci.sh's quick tier on the stages its change affects (`--affected`
        against origin/<trunk>), in its own memory-capped scope; no bootstrap, no -O2 build, no variant matrix.
        master-ci runs the rest once it has landed."""
        tmp = os.path.expanduser("~/.cache/charmi-tmp/ci")  # on disk, as gate.sh's: /tmp is a quota'd tmpfs
        os.makedirs(tmp, exist_ok=True)
        return self.sh("quick tier", os.path.join(self.worktree, "x"), "run", "--", "./ci.sh", "--quick", "--affected",
                       "--no-preflight", env={"CHARMI_CI_JOBS": os.environ.get("CHARMI_CI_JOBS", "8"), "TMPDIR": tmp},
                       timeout=3600)

    def gate(self, mode: str = "full", stage: str = "full gate") -> tuple[bool, str]:
        """A gate.sh run: the full gate (what a lane's `./x gate full` runs) or, for `bootstrap`, the batch gate."""
        ok, out = self.sh(stage, "sh", os.path.join(self.worktree, "tools", "coord", "gate.sh"), mode,
                          env={"LANE": QUEUE_LANE, "CHARMI_GATE_LOG_DIR": self.log_dir}, timeout=14400)
        return ok and bool(GREEN_VERDICT.search(out)), out

    def bootstrap_gate(self) -> tuple[bool, str]:
        """The batch gate: the seed -> HEAD -> stage2 == stage3 fixpoint, no main test tier (master-ci runs that
        after landing)."""
        return self.gate("bootstrap", "bootstrap")

    def wait_for_push(self, tip: str, other_fix=lambda: False) -> str:
        """Wait, with no deadline, until origin/integ is not `tip` (a fixer pushed; its new tip is returned) or
        `other_fix()` is true ("" is returned).  (A remote branch has nothing to watch, so this daemon looks every
        PUSH_POLL seconds; agents use `./x wait` on the log.)"""
        while True:
            time.sleep(PUSH_POLL)
            fetch_or_log(self.worktree, INTEG, delays=())
            new = rev(self.worktree, f"origin/{INTEG}")
            if new and new != tip:
                return new
            if other_fix():
                return ""

    def fix_drift(self, paths: list[str]) -> tuple[bool, str]:
        """A fast lane's fmt and regen drift, committed (preflight would fail on it, and nothing in it is the
        author's to decide): `./x fmt` of the lane's changed Charmi files that preflight formats, then regen.
        The formatter is the tree's own HEAD compiler, built here (wasm_build.py, cached by tree hash; compiler.py
        only names the binary, and falls back to a stale build/dev/charmc without it, which predates the lane's
        syntax and rejects correct files: ergo-lang-1, ergo-ops)."""
        charmi = [p for p in formattable(paths) if os.path.isfile(os.path.join(self.worktree, p))]
        if charmi:
            slot = os.path.join(COORD_DIR, "charmc-slot")
            build = [sys.executable, os.path.join("tests", "charmc", "wasm_build.py")]
            ok, out = self.sh("fmt-compiler-build", *([slot] if os.access(slot, os.X_OK) else []), *build, timeout=3600)
            if not ok:
                return ok, out
            ok, out = self.sh("fmt-compiler", sys.executable, "-I", os.path.join("tests", "compiler.py"), timeout=60)
            if not ok:
                return ok, out
            ok, out = self.sh("fmt", os.path.join(self.worktree, "x"), "fmt", *charmi, timeout=900,
                              env={"CHARMC": out.strip().splitlines()[-1]})
            if not ok:
                return ok, out
            if git(self.worktree, "status", "--porcelain", "--untracked-files=no").stdout.strip():
                git(self.worktree, "commit", "-q", "-am", "queue: fmt drift")
        return self.regen()

    def kick_master_ci(self) -> None:
        """Start master-ci now on the new trunk (its timer only catches what this misses); never waits."""
        done = systemctl("start", "--no-block", MASTER_CI_SERVICE)
        if done.returncode != 0:
            log(f"NOTE could not start {MASTER_CI_SERVICE}: {last_lines(done.stderr, 2)}")


def ensure_worktree(main: str, name: str = QUEUE_LANE) -> str:
    """A worktree of the runner's (charmi-queue: the batches, pushed as origin/integ; charmi-queue-fast)."""
    merge_drivers.install(main)
    source_root = os.environ.get("CHARMI_SOURCE_ROOT") or os.path.dirname(main)
    path = os.path.join(source_root, f"charmi-{name}")
    if not os.path.isdir(path):
        # its own colocated jj repo, not a workspace of the main one: the runner's git plumbing (reset, commit, push,
        # merge-tree) keeps working there, and no agent's operation shares its op log
        if not vcs.runner_clone(path, ORIGIN_TRUNK, main):
            raise RuntimeError(f"cannot create the runner's checkout {path}")
        merge_drivers.install(path)
    return path


def last_lines(text: str, n: int = 6) -> str:
    return " | ".join(line.strip() for line in text.strip().splitlines()[-n:])[:600]


# The lines of a red stage's output that say what failed: the gate's verdict, ci.sh's failed stage rows, test failures.
FAILURE_LINE = re.compile(r"^(VERIFY |GATE |FAIL|ERROR|.*\b(FAIL|FAILED|Error|error)\b|.*: no result in \d+ s$)")  # the last: sh's timeout
# A passing test's line, whatever its name says (`test std.wire: "a negative size is an error" ... ok`): never evidence.
PASSING_LINE = re.compile(r"(\.\.\. ?(ok|skipped\b.*|expected failure)|\bPASS(ED)?|\bok)$|^(ok|PASS(ED)?)\b")
GIT_WARNING = re.compile(r"^(warning|hint): ")


UNITTEST_FAIL = re.compile(r"^(FAIL|ERROR): \S+")  # unittest's `FAIL: test_x (module.Class.test_x)`
UNITTEST_ASSERT = re.compile(r"^\w*(Error|Exception)\b")  # the traceback's last line: `AssertionError: -9 != 0`
KILLED = re.compile(r"\b(Killed|SIGKILL)\b|exit(?:ed)?(?: status| code)? (?:137|-9)\b|: -9 != 0\b")


def first_unittest_failure(lines: list[str]) -> list[str]:
    """The first failing test's name line and its assertion line (the next traceback end after it); [] if none."""
    stripped = [line.strip() for line in lines]
    for i, line in enumerate(stripped):
        if UNITTEST_FAIL.match(line):
            return [line, *[x for x in stripped[i + 1:] if UNITTEST_ASSERT.match(x)][:1]]
    return []


def failure_lines(text: str, n: int = 6) -> str:
    """The evidence of a RED, EVICTED or FAST-RED line: the first failing test (name and assertion), then the
    output's failure lines (the last n), else its last lines; never git's warnings (`warning: exhaustive rename
    detection was skipped`), which say nothing about the failure.  A SIGKILLed child says so (memory: retry)."""
    lines = [line for line in text.strip().splitlines() if not GIT_WARNING.match(line.strip())]
    failing = [line for line in lines if FAILURE_LINE.match(line.strip()) and not PASSING_LINE.search(line.strip())]
    tail = (failing or lines)[-n:]
    head = [line for line in first_unittest_failure(lines) if line not in [t.strip() for t in tail]]
    note = ["killed (memory), retry"] if KILLED.search(text) else []
    return last_lines("\n".join([*note, *head, *tail]), n + len(head) + len(note))


class PreflightFailure(NamedTuple):
    check: str  # scratch | trailer | lint | style-lint | ratchet | defer-let | fmt | seed | "" (not a preflight red)
    files: list[str]  # repo paths the output names; [] = cannot attribute
    commits: list[str]  # trailer only
    autofmt: bool  # fmt, and every file from a `Diff in` line (not a syntax error: that is broken code)
    autoratchet: bool = False  # ratchet, and it asks to lower the counts (`./x ratchet --update` may fix it)
    autostyle: bool = False  # style-lint baseline rows to delete or lower and no new finding (`./x style-lint --update`)


PREFLIGHT_FAIL = re.compile(r"^preflight: FAIL: (.*)$", re.MULTILINE)
PREFLIGHT_FILE_LINES = {  # check -> the output lines that name its files (group 1 of each pattern)
    "scratch": [r"^  (scratch/\S+)$"],
    "style-lint": [r"^(\S+?):\d+: style-lint\[", r"^style-lint: tools/style-lint-baseline\.tsv: `[^\t`]+\t(\S+)\t"],
    "ratchet": [r"^ratchet: decision citations: (\S+) rose", r"^ratchet: (?:files|functions) over .*: new ([\w./-]+\.\w+)"],
    "seed": [r"^\s*--> (\S+?):\d+:\d+"],
    "fmt": [r"^Diff in (\S+):$", r"^error: (\S+) not formatted"],
}
RATCHET_LOWER = "lower the counts"  # ratchet's FAIL line when tools/ratchet.json can be lowered
RATCHET_BASELINE = "tools/ratchet.json"
STYLE_BASELINE = "tools/style-lint-baseline.tsv"
STYLE_STALE = re.compile(r"^style-lint: \S+: `.*` (?:no longer offends: delete the row|shrank to \d+: lower the row)",
                         re.MULTILINE)
FMT_SYNTAX = re.compile(r"^error: (\S+) not formatted", re.MULTILINE)
FAIL_CHECKS = (("tracked files under scratch/", "scratch"), ("Claude-Session trailer", "trailer"),
               ("unconverted", "defer-let"), ("formatting check failed", "fmt"), ("uses a construct newer", "seed"))


def preflight_failure(out: str) -> PreflightFailure:
    """Which preflight check is red and the repo files its output names (the FAIL line decides the check)."""
    fails = PREFLIGHT_FAIL.findall(out)
    if not fails:
        return PreflightFailure("", [], [], False)
    fail = fails[-1]
    check = next((name for text, name in FAIL_CHECKS if text in fail), "")
    if not check and fail.startswith("lint"):  # style-lint and ratchet name files; the lint tests do not
        check = next((c for c in ("style-lint", "ratchet") if re.search(rf"^{c}: FAIL", out, re.MULTILINE)), "lint")
    commits = re.findall(r"\b[0-9a-f]{7,40}\b", fail.split(":")[0]) if check == "trailer" else []
    files = [f for pattern in PREFLIGHT_FILE_LINES.get(check, []) for f in re.findall(pattern, out, re.MULTILINE)]
    if check == "defer-let":
        files = [f.strip() for f in fail.split(" in ", 1)[-1].split("\n")[0].split(",") if f.strip()]
    autofmt = check == "fmt" and bool(files) and not FMT_SYNTAX.search(out)
    autoratchet = check == "ratchet" and RATCHET_LOWER in out
    autostyle = check in ("lint", "style-lint") and bool(STYLE_STALE.search(out)) and "new finding(s)" not in out
    return PreflightFailure(check, list(dict.fromkeys(files)), commits, autofmt, autoratchet, autostyle)


BOOTSTRAP_FAIL = re.compile(r"^\s*FAIL\s+((?:run|reject|test)/\S+)$", re.MULTILINE)


def bootstrap_failures(out: str) -> list[str]:
    """The corpus tests a red bootstrap names (`FAIL     run/x.charmi`, `FAIL     run/pkg/`), in order, deduped, at
    most ATTRIBUTE_MAX; [] when it failed otherwise (build, stage2 != stage3)."""
    return list(dict.fromkeys(BOOTSTRAP_FAIL.findall(out)))[:ATTRIBUTE_MAX]


SPOT_RUN = re.compile(r"^\$ \./x test (.*)$", re.MULTILINE)  # Steps.spot's header of each run
MODULE_TEST_FAIL = re.compile(r"^test (\S+): \".*\" \.\.\. FAILED$", re.MULTILINE)  # std/pkg/charmc test blocks
UNITTEST_FAIL_ID = re.compile(r"^(?:FAIL|ERROR): (\w+) \((tests\.[\w.]+?)\.\w+\.\w+\)", re.MULTILINE)
RUN_FAILED = re.compile(r"^x test: .*FAILED", re.MULTILINE)


def module_target(worktree: str, module: str) -> str | None:
    """The `./x test` argument that runs the test blocks of `module` (as `test MODULE: ...` names it): std.X and pkg.P.X
    as they are, a charmc module (`frontend.parser`) as its file; None when that file is not in the tree."""
    if module.startswith(("std.", "pkg.")):
        return module
    path = f"charmc/src/{module.replace('.', '/')}.charmi"
    return path if os.path.exists(os.path.join(worktree, path)) else None


def red_run_units(worktree: str, text: str) -> list[list[str]] | None:
    """The arguments that re-run what one `./x test` run's output `text` failed, one unit per failing thing: a corpus
    test (`-k NAME`), a test module, a unittest module with `-k test_name` for each failing test (the Class is not
    needed: `-k` matches the name).  None when it names nothing (then the caller keeps the run whole)."""
    modules = [module_target(worktree, m) for m in dict.fromkeys(MODULE_TEST_FAIL.findall(text))]
    if None in modules:
        return None
    unit_tests: dict[str, list[str]] = {}
    for name, module in UNITTEST_FAIL_ID.findall(text):
        unit_tests.setdefault(module, []).append(name)
    units = [[m] for m in modules]
    units += [[m, *[w for n in dict.fromkeys(names) for w in ("-k", n)]] for m, names in unit_tests.items()]
    units += [["-k", name] for name in dict.fromkeys(BOOTSTRAP_FAIL.findall(text))]
    return units or None


def unit_size(unit: list[str]) -> int:
    return sum(w != "-k" for w in unit)


class SpotRuns(list):
    """spot_failures' runs; `capped` when failing targets beyond ATTRIBUTE_MAX were left out (a green re-run then
    proves nothing about them)."""
    capped = False


def spot_failures(out: str, worktree: str = "") -> SpotRuns:
    """`./x test` argument lists that re-run what a red spot stage failed, one per red run: its failing corpus tests,
    test modules (std.X | pkg.P.X | charmc/src/<path>.charmi) and unittest modules with -k NAME; a red run that names
    nothing (a build error, a kill) is kept whole.  Green runs are dropped.  Only the first ATTRIBUTE_MAX failing
    targets of a run are kept (the re-run of 200 tests cost 26 min, 2026-11-27); [] when no run is red (the caller
    bisects as before)."""
    heads = list(SPOT_RUN.finditer(out))
    runs = SpotRuns()
    for head, nxt in zip(heads, heads[1:] + [None]):
        text = out[head.end():nxt.start() if nxt else len(out)]
        units = red_run_units(worktree, text)
        if units is None and not RUN_FAILED.search(text):
            continue  # green
        kept, size = [], 0
        for unit in units or []:
            if kept and size + unit_size(unit) > ATTRIBUTE_MAX:
                runs.capped = True
                break
            kept.append(unit)
            size += unit_size(unit)
        run = [w for unit in kept for w in unit] or shlex.split(head.group(1))
        if run not in runs:
            runs.append(run)
    return runs


SMOKE_LAP = re.compile(r"^SMOKE (\S+) (?:PASS|FAIL) (\d+) s", re.MULTILINE)
SMOKE_FAIL = re.compile(r"^FAIL     smoke/(\S+)$", re.MULTILINE)  # tools/coord/smoke.sh


def smoke_failures(out: str) -> list[str]:
    """The smoke checks a red smoke stage names, in order."""
    return list(dict.fromkeys(SMOKE_FAIL.findall(out)))


def spot_target_names(runs: list[list[str]]) -> list[str]:
    """The targets of `runs` for a log line: the arguments without the `-k`s."""
    return [w for run in runs for w in run if w != "-k"]


def short(worktree: str) -> str:
    return git(worktree, "rev-parse", "--short", "HEAD").stdout.strip()


DEV_STAMP = "charmc.tree"  # build/dev/: the `HEAD:charmc` tree id of the dev charmc built there


def read_text(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.read().strip()
    except OSError:
        return ""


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
    return drop_unmatched(worktree, words, entry.lane)


def drop_unmatched(worktree: str, words: list[str], who: str) -> list[str]:
    """`words` (`./x test` arguments) without the targets that match no test in the tree; each dropped target is
    logged as a NOTE for `who`."""
    if not words:
        return []
    done = subprocess.run([sys.executable, "-I", "-c", UNMATCHED_PROBE, *words], cwd=worktree, capture_output=True,
                          text=True, check=False, timeout=120)
    if done.returncode != 0:  # not silent: a broken probe would otherwise let every typo turn the train red
        log(f"NOTE {who}: the unmatched-targets probe failed, all --tests run: {last_lines(done.stderr)}")
        return words
    unmatched = set(done.stdout.split("\n")) - {""}
    if not unmatched:
        return words
    log(f"NOTE {who}: --tests target(s) matching no test, not run: {', '.join(sorted(unmatched))}")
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
    done = subprocess.run([sys.executable, "-I", script, "--corpus-tests", "--cap", str(SPOT_CORPUS_CAP), "--base", ORIGIN_TRUNK],
                          cwd=worktree,
                          capture_output=True, text=True, check=False, timeout=120)
    if done.returncode != 0:
        log(f"NOTE import-closure selection failed, skipped: {last_lines(done.stderr)}")
        return []
    names = done.stdout.split()
    if names:
        total = re.search(r"closure: (\d+) corpus test", done.stderr)  # the uncapped count, when the tool says it
        of = f" of {total.group(1)}" if total else ""
        log(f"IMPORT CLOSURE {len(names)}{of} corpus test(s) added to the spot checks")
    return [[word for name in names for word in ("-k", name)]] if names else []


TOOLING_PREFIXES = ("tools/", "tests/unit/", ".xcli/")


def tooling_unit_modules(worktree: str, files: set[str]) -> list[str]:
    """The tests/unit modules to run for a lane that changed `files`: a changed test module itself, and every module
    that names a changed tools/ file (its import path `tools.coord.x` / `x`, or its path) in its source.  The whole
    suite is not run: test_cross alone takes 26 min.  Sorted; [] when the lane touches no tooling."""
    touched = sorted(f for f in files if f.startswith(TOOLING_PREFIXES))
    if not touched:
        return []
    names = {os.path.splitext(os.path.basename(f))[0] for f in touched if not f.startswith("tests/unit/")}
    paths = [f for f in touched if not f.startswith("tests/unit/")]
    unit_dir = os.path.join(worktree, "tests", "unit")
    modules = []
    for entry in sorted(os.listdir(unit_dir)) if os.path.isdir(unit_dir) else []:
        if not (entry.startswith("test_") and entry.endswith(".py")):
            continue
        rel = f"tests/unit/{entry}"
        text = read_text(os.path.join(unit_dir, entry))
        imports = re.compile(r"^\s*(?:from|import)\b[^\n]*\b(?:%s)\b" % "|".join(map(re.escape, names)), re.MULTILINE) if names else None
        if rel in touched or (imports and imports.search(text)) or any(p in text for p in paths):
            modules.append("tests.unit." + entry[:-3])
    return modules


def tooling_unit_runs(worktree: str, train: list[Entry]) -> list[list[str]]:
    """One `./x test` run of the tests/unit modules (tooling_unit_modules) the train's lanes can break, minus the ones
    their --tests already name: a fast tooling lane broke unrelated unit tests that only master-ci saw (2026-11-27)."""
    changed = set().union(*lane_files(worktree, train).values()) if train else set()
    named = {w for e in train for w in e.tests.split()}
    modules = [m for m in tooling_unit_modules(worktree, changed) if m not in named]
    if modules:
        log(f"TOOLING UNIT {len(modules)} unit module(s) added to the spot checks: {' '.join(modules)}")
    return [modules] if modules else []


# Unit modules too slow for the spot checks (measured: test_cross cross-compiles the corpus, ~26 min; master-ci's
# full tier runs it on what lands).  A lane naming one gets it only when the train touches CROSS_PATHS or the lane
# narrows it with `-k` (then it is a filtered run, kept as named).
SLOW_UNIT_MODULES = ("tests.unit.test_cross",)
CROSS_PATHS = ("tests/unit/test_cross.py", "tests/unit/test_wasm.py", "tools/cross", "tools/affected.py",
               "charmc/src/codegen/", "charmc/src/target", "charmc/src/link", "charmc/src/driver", "std/sys/", "std/os/",
               "std/platform", "third_party/", "bootstrap/", "tests/charmc/wasm_build.py", "tests/run_tests.py")


def touches_cross(worktree: str) -> bool:
    """Does the train change cross/darwin/target code (CROSS_PATHS)?  True when the diff cannot be read."""
    done = git(worktree, "diff", "--name-only", f"{ORIGIN_TRUNK}...HEAD")
    if done.returncode != 0:
        return True
    return any(path.startswith(CROSS_PATHS) or "darwin" in path or "macos" in path for path in done.stdout.split())


def drop_slow_modules(worktree: str, words: list[str]) -> list[str]:
    """`words` without the whole-module slow unit modules (SLOW_UNIT_MODULES), unless the train touches cross code
    or the words carry `-k` filters (an explicit narrowing); each drop is logged."""
    slow = [w for w in words if w in SLOW_UNIT_MODULES]
    if not slow or "-k" in words or touches_cross(worktree):
        return words
    log(f"NOTE slow unit module(s) not run in the spot checks (no cross/target path changed; master-ci runs them): {', '.join(slow)}")
    return [w for w in words if w not in slow]


def spot_tests(worktree: str, train: list[Entry]) -> list[list[str]]:
    """The `./x test` runs for the train's --tests: one run of every lane's plain targets together (their union, in
    order), one run per lane that names `-k` filters, of that lane's own targets and filters, and one run of the
    corpus tests reached by the import closure of the changed std modules (import_closure_runs).  One run for all
    would apply every lane's filters to every lane's modules: a corpus `-k select` of one lane selected none of
    another's unittest modules, "no test matched" (cde23fc03, 2026-11-16)."""
    plain: list[str] = []
    filtered: list[list[str]] = []
    for e in train:
        words = drop_slow_modules(worktree, matched_tests(worktree, e))
        if "-k" in words:
            if words not in filtered:
                filtered.append(words)
        else:
            plain += [w for w in words if w not in plain]
    return [chunk for run in ([plain] if plain else []) + filtered + import_closure_runs(worktree)
            for chunk in chunk_run(run)]


def chunk_run(words: list[str], size: int = SPOT_CHUNK) -> list[list[str]]:
    """`words` as runs of at most `size` targets: a run of plain targets or one of `-k` filters only is split; a run
    mixing modules and filters is kept whole (its filters apply to its modules)."""
    filters = words[0::2] == ["-k"] * (len(words) // 2) and len(words) % 2 == 0
    if not filters and "-k" in words:
        return [words]
    step = 2 * size if filters else size
    return [words[i:i + step] for i in range(0, len(words), step)]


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


def record_merged_tips(worktree: str, train: list[Entry]) -> None:
    """Each lane's tip as the batch merges it: a hold is at that tip, so a branch that moves while the batch runs
    is released (held at the tip of hold time, a push during the run would never count as a move)."""
    for e in train:
        e.merged_tip = rev(worktree, e.ref)
        with contextlib.suppress(FileNotFoundError):
            update_entry(e.path, merged_tip=e.merged_tip)


def remerge_at_tested_tips(worktree: str, train: list[Entry], keep_fixes_of: str = "") -> bool:
    """merge_train after a lane left; True when every remaining lane is merged at the tip the passed stages tested.
    False when a branch moved during the run: its new tip skipped those stages, so the batch starts again
    (QueueLife_moved-tip.cfg: a tip pushed during the run landed having run only the bootstrap)."""
    tested = {e.lane: e.merged_tip for e in train}
    merge_train(worktree, train, keep_fixes_of=keep_fixes_of)
    moved = [e.lane for e in train if tested.get(e.lane) and tested[e.lane] != e.merged_tip]
    if moved:
        log(f"MOVED {' '.join(moved)} during the batch: every stage runs again")
    return not moved


def merge_train(worktree: str, train: list[Entry], keep_fixes_of: str = "") -> list[str]:
    """Reset to origin/<trunk>, merge every lane of the train and publish the result as origin/integ; the lanes
    that conflict outside the generated files, logged as CONFLICT.  `keep_fixes_of` (the integ of before an
    eviction): a lane that conflicts again gets the resolution a fixer pushed there (2026-11-25: a rebuild lost two)."""
    record_merged_tips(worktree, train)
    _, _, skipped = merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in train])
    if keep_fixes_of:
        for ref, why in list(skipped):
            if replay_fixer_merge(worktree, ref, keep_fixes_of):
                skipped.remove((ref, why))
                log(f"KEPT the fixer's resolution of {ref.removeprefix('origin/')} across the eviction")
    if CONFLICTS_TO_AUTHOR:
        for ref, why in skipped:
            set_aside_conflict(worktree, train, ref, why)
        skipped = []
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


def resolve_task(lane: str) -> str:
    """A lane that conflicts with the trunk gets its conflicted merge as a jj change in the main repo (conflicts are
    first-class there): its fixer runs `jj new CHANGE`, resolves the files, `jj squash`es, points the lane at it and
    pushes, instead of merging again by hand.  The text appended to the hold; "" in a git main checkout."""
    main = main_checkout()
    change = vcs.resolve_task(f"{TRUNK}@origin", f"{lane}@origin", f"resolve: merge origin/{lane} into {TRUNK}",
                              main, fetch=(lane, TRUNK))
    if not change:
        return ""
    return (f"; resolve task: jj change {change} in {main} (`jj new {change}`, resolve, `jj squash`, "
            f"`jj bookmark set {lane} -r {change}`, `jj git push -b {lane}`)")


def set_aside_conflict(worktree: str, train: list[Entry], ref: str, why: list[str]) -> None:
    """A lane of the batch that did not merge leaves it: to needs-author when it conflicts with the trunk itself
    (its author resolves that), else back to pending for the next batch (it clashed with a lane of this one)."""
    entry = next(e for e in train if e.ref == ref)
    train.remove(entry)
    files = ", ".join(why)[:300]
    files_vs_trunk = merge_queue.conflicting_files(worktree, ORIGIN_TRUNK, ref)
    if files_vs_trunk and WAVE:
        entry.move("pending")
        dispatch_resolver(worktree, [(entry, files_vs_trunk)])
    elif files_vs_trunk:
        hold_for_author(entry, "CONFLICT", f"with {ORIGIN_TRUNK}: {files}{resolve_task(entry.lane)}", worktree)
    else:
        entry.move("pending")
        log(f"DEFERRED {entry.lane}: conflicts with a lane of this batch ({files}); it goes in the next one")


def start_train(worktree: str, train: list[Entry], steps) -> None:
    """Merge every lane of the train onto origin/<trunk> and publish the result as origin/integ.  A lane that
    conflicts outside the generated files is not merged: CONFLICT is logged and the train waits for its fixer."""
    train[:] = [e for e in train if e.move("train")]  # a lane another thread moved meanwhile is not taken
    if not train:
        return
    log(f"TRAIN {len(train)} lane(s): {' '.join(e.lane for e in train)}")
    steps.begin()
    if merge_train(worktree, train):
        await_fix(worktree, steps, train)


def waiting_path() -> str:
    return os.path.join(queue_dir(), "waiting")


def await_fix(worktree: str, steps, train: list[Entry] | None = None) -> None:
    """Wait for a fix and take it: a new commit on origin/integ is checked out; with the train given, a moved
    origin/<trunk> (a fix landed there directly) merges the train again on it, and a pending priority lane (the
    trunk fix) joins it.  Each starts the train again from preflight.  (2026-11-28: the train waited on integ alone
    while the fix sat in pending and then landed on master.)  The tip waited on is kept in `waiting`, so that a
    runner started again goes on waiting instead of gating it."""
    tip = rev(worktree, "HEAD")
    trunk = rev(worktree, ORIGIN_TRUNK)
    with open(waiting_path(), "w", encoding="utf-8") as f:
        f.write(tip + "\n")
    reason = ""

    def other_fix() -> bool:
        nonlocal reason
        if train is None:
            return False
        if EVICT and pending_priority(worktree):
            reason = "priority"
        elif fetch_or_log(worktree, TRUNK, delays=()) and rev(worktree, ORIGIN_TRUNK) != trunk:
            reason = "trunk"
        return bool(reason)

    new = steps.wait_for_push(tip, other_fix)
    os.remove(waiting_path())
    fetch_or_log(worktree)
    if reason == "priority" and join_priority(worktree, train):
        return
    if reason == "trunk":
        log(f"TRUNK MOVED {ORIGIN_TRUNK} {trunk[:9]} -> {rev(worktree, ORIGIN_TRUNK)[:9]}: the train is merged "
            "again on it and starts again from preflight")
        merge_train(worktree, train, keep_fixes_of=rev(worktree, f"origin/{INTEG}"))
        return
    git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
    log(f"PUSHED origin/{INTEG} {tip[:9]} -> {short(worktree)}: the train starts again from preflight")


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


def pins_changed(worktree: str) -> list[str]:
    """The FULL_GATE_DEPS tables of third_party/deps.toml that HEAD changes against origin/<trunk>."""
    def tables(ref: str) -> dict:
        text = git(worktree, "show", f"{ref}:{DEPS_TOML}").stdout
        try:
            return tomllib.loads(text)
        except tomllib.TOMLDecodeError:
            return {"": text}  # unreadable: any difference counts
    old, new = tables(ORIGIN_TRUNK), tables("HEAD")
    if "" in old or "" in new:
        return [DEPS_TOML] if old != new else []
    return [t for t in FULL_GATE_DEPS if old.get(t) != new.get(t)]


def needs_full_gate(worktree: str) -> bool:
    """Whether the batch on HEAD changes the seed or the toolchain pins (FULL_GATE_DEPS tables of deps.toml,
    FULL_GATE_PATHS): those keep the full gate."""
    names = git(worktree, "diff", "--name-only", f"{ORIGIN_TRUNK}...HEAD").stdout.split()
    if any(n in FULL_GATE_PATHS for n in names):
        return True
    return DEPS_TOML in names and bool(pins_changed(worktree))


def run_stages(worktree: str, steps, train: list[Entry], upto: str = "", publish: bool = True,
               resume_at: str = "") -> tuple[str, str]:
    """preflight, regen, spot checks, smoke (tools/coord/smoke.sh: ~100 s on the dev charmc), then the bootstrap fixpoint (the fast batch gate) on HEAD (= origin/integ), or
    the full gate when the batch touches FULL_GATE_PATHS (seed, toolchain); ("", "") when all are green, else the
    first red stage and its output.  master-ci runs the full tier on what lands.  The spot checks read the lanes' --tests now (`./x queue edit` mid-train counts).
    A probe of the eviction bisect stops after stage `upto` and publishes nothing.  `resume_at` (after an
    eviction): the stages before it passed with the evicted lane in and are skipped, but regen, which commits the
    generated files of the merged tree, always runs."""
    if resume_at == LAND:
        return "", ""
    full = not WAVE and needs_full_gate(worktree)
    stages = (("preflight", steps.preflight), ("regen", steps.regen))
    if WAVE:
        log("GATE wave (preflight, regen; the lanes' tests ran at `queue add`, master-ci runs the full tier after the landing)")
    else:
        stages += (("spot checks", lambda: steps.spot(spot_tests(worktree, train))),)
        log(f"GATE {'full' if full else 'fast'} ({'seed/toolchain change' if full else 'preflight, regen, spot checks, smoke, bootstrap'})")
        stages += (("smoke", steps.smoke), ("full gate", steps.gate) if full else ("bootstrap", steps.bootstrap_gate))
    names = [name for name, _ in stages]
    resume_at = names[-1] if resume_at == GATE_STAGE else resume_at
    first = names.index(resume_at) if resume_at in names else 0
    for index, (name, run) in enumerate(stages):
        if index < first and name != "regen":
            continue
        # A priority lane (a trunk fix, a landing the user wants now) joins the batch only before its spot checks,
        # on a run from the start; later it rides the next batch.  Joining later threw away green stages: 2026-12-06,
        # five joins after the spot checks or after an eviction's resume cost ~2.5 h of repeated stages.
        if (publish and EVICT and first == 0 and 0 < index <= PRIORITY_JOIN_LAST
                and not train[0].quiet and join_priority(worktree, train)):
            raise PriorityJoined()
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
        if rev(worktree, "HEAD") != rev(worktree, f"origin/{INTEG}") and not push_integ(worktree, force=EVICT):
            return "push", f"pushing the {name} commit to origin/{INTEG} failed: someone pushed meanwhile"
        if name == "full gate":  # only a full gate: master-ci skips the run of a by-gate tree, a fast-gated one needs its run
            record_gated(worktree, out)
        log(f"PASS {name} at {short(worktree)}")
        clear_trunk_red(name)
        if WAVE and name == "regen" and "unittest" not in sys.modules:  # a test's wave builds nothing
            prebuild_o2(worktree, steps.log_dir)
    return "", ""


def prebuild_o2(worktree: str, log_dir: str, script: str = "") -> None:
    """Start the -O2 build of the wave's head (publish_o2.sh SHA) beside its spot checks and never wait:
    the head lands as it is, and the autopilot's install then finds the binary published instead of building it
    (2026-12-07: ~5 min of every lane's TTFC).  A wave that does not land wasted one build."""
    script = script or os.path.join(main_checkout(), "tools", "coord", "publish_o2.sh")
    if not os.path.isfile(script):
        return
    sha = rev(worktree, "HEAD")
    os.makedirs(log_dir, exist_ok=True)
    with open(os.path.join(log_dir, "prebuild-o2.log"), "w", encoding="utf-8") as out:
        subprocess.Popen(["sh", script, sha], cwd=os.path.dirname(script), stdout=out, stderr=subprocess.STDOUT,
                         start_new_session=True)
    log(f"PREBUILD O2 {sha[:9]} (the autopilot's install reuses it)")


def record_landing(worktree: str, train: list[Entry]) -> None:
    """Each lane's merge commit, written before the trunk push: a runner stopped between the push and the `landed`
    move still records the lanes with their merges, which master-ci's revert needs (QueueLife_crash-record.cfg)."""
    for e in train:
        with contextlib.suppress(FileNotFoundError):
            update_entry(e.path, landing_merge=merge_of(worktree, e))


def settle_landed(worktree: str, train: list[Entry]) -> list[Entry]:
    """The train's lanes less those whose recorded merge is on the trunk (the runner stopped after their push),
    which are recorded landed with that merge instead of being batched again."""
    rest = []
    for e in train:
        if e.landing_merge and git(worktree, "merge-base", "--is-ancestor", e.landing_merge, ORIGIN_TRUNK).returncode == 0:
            e.move("landed", commit=e.landing_merge[:9], merge=e.landing_merge)
            log(f"LANDED {e.lane} at {e.landing_merge[:9]} (pushed before a restart)")
        else:
            rest.append(e)
    return rest


def unresolved_conflicts(worktree: str) -> list[str]:
    """The conflicted changes (jj) or unmerged paths (git) in HEAD's history: what must never be pushed."""
    if merge_queue._is_jj(worktree):
        out = subprocess.run(["jj", "log", "--no-graph", "-r", "conflicts() & ::@",
                              "-T", 'change_id.short() ++ "\\n"'], cwd=worktree, capture_output=True, text=True)
        if out.returncode != 0:
            return [f"(jj log failed: {out.stderr.strip()[-200:]})"]  # unknown is not clean
        return out.stdout.split()
    return sorted(set(git(worktree, "diff", "--name-only", "--diff-filter=U").stdout.split()))


def land(worktree: str, steps, train: list[Entry]) -> tuple[str, str]:
    """Fast-forward master to the green train; ("", "") when it landed.  If master moved, origin/<trunk> is merged
    into integ (generated-file conflicts resolved and regenerated) and only the spot checks run again."""
    while True:
        if not fetch_or_log(worktree):
            return "fetch", "git fetch origin failed: cannot tell whether master or integ moved"
        if not EVICT and rev(worktree, f"origin/{INTEG}") != rev(worktree, "HEAD"):
            return "moved", f"origin/{INTEG} moved during the train"
        bad = unresolved_conflicts(worktree)
        if bad:  # never push a conflicted tree (QueueLife NoConflictedPush): the batch is merged again
            return "conflict", f"CONFLICT unresolved in the candidate: {' '.join(bad)[:300]}"
        record_landing(worktree, train)
        with push_lock():
            pushed = git(worktree, "push", "-q", "origin", f"HEAD:{TRUNK}")
        if pushed.returncode == 0:
            steps.kick_master_ci()
            return "", ""
        if not fetch_or_log(worktree):
            return "fetch", "git fetch origin failed after the push to master was refused"
        if git(worktree, "merge-base", "--is-ancestor", ORIGIN_TRUNK, "HEAD").returncode == 0:
            # master is behind HEAD, so the push was a fast-forward and was refused for another reason: auth, a hook,
            # a protection rule.  Merging master in would change nothing: a loop.
            return "push", f"pushing to master was refused: {pushed.stderr.strip()[-500:]}"
        log(f"MASTER moved: merging {ORIGIN_TRUNK} into {INTEG}")
        base = rev(worktree, "HEAD")
        old_trunk = git(worktree, "merge-base", base, ORIGIN_TRUNK).stdout.strip()
        if merge_queue._is_jj(worktree):  # a merge change, its generated files settled; a conflict is abandoned
            commit, change, bad, clashed = merge_queue.jj_merge(worktree, base, rev(worktree, ORIGIN_TRUNK), f"Merge {ORIGIN_TRUNK}")
            if bad:
                merge_queue.jj_abandon(worktree, change)
                return "conflict", f"CONFLICT master {', '.join(bad)[:300]} (a fixer merges {ORIGIN_TRUNK} into " \
                                   f"origin/{INTEG} and pushes)"
            merge_queue.jj_checkout(worktree, commit)
            ok, out = steps.regen() if clashed else (True, "")  # the generated files took one side
            if not ok:
                return "regen", out
        elif git(worktree, "merge", "-q", "--no-ff", "--no-edit", ORIGIN_TRUNK).returncode != 0:
            resolved, bad = merge_queue._resolve_merge_conflicts(worktree, base)
            if not resolved:
                git(worktree, "merge", "--abort")
                return "conflict", f"CONFLICT master {', '.join(bad)[:300]} (a fixer merges {ORIGIN_TRUNK} into " \
                                   f"origin/{INTEG} and pushes)"
            git(worktree, "commit", "-q", "--no-edit")
            ok, out = steps.regen()  # the generated files took one side
            if not ok:
                return "regen", out
        if not push_integ(worktree, force=EVICT) and not EVICT:
            continue  # someone pushed to integ meanwhile: the next look sees it
        if WAVE:  # the lanes' tests passed at `queue add`; the wave only merges, regenerates and pushes
            continue
        if trunk_move_is_fast(worktree, old_trunk):
            log(f"PASS spot checks at {short(worktree)} (the new master changes nothing charmc compiles)")
            continue
        ok, out = steps.spot(spot_tests(worktree, train))
        if not ok:
            return "spot checks", out
        log(f"PASS spot checks at {short(worktree)} (on the new master)")


def trunk_move_is_fast(worktree: str, old_trunk: str) -> bool:
    """Whether origin/<trunk> moved from `old_trunk` only in what charmc does not compile (lane_class FAST: tools,
    docs, an infra push): the green stages still hold and the spot checks need no new run.  An hour of spot checks
    after each infra push kept a green batch from landing (2026-11-28)."""
    if not old_trunk:
        return False
    try:
        path, why = lane_class.classify(worktree, old_trunk, ORIGIN_TRUNK, queue_dir())
    except (OSError, ValueError, KeyError, subprocess.SubprocessError) as err:
        log(f"NOTE classifying the master move failed: {err!r}")
        return False
    if path != lane_class.FAST:
        log(f"NOTE the new master is {path} ({" ".join(why)[:200]}): the spot checks run again")
    return path == lane_class.FAST


# Stages whose red says nothing about one lane: bisecting them would blame the wrong one.
UNPINNABLE_STAGES = ("push", "fetch", "moved", "conflict")


def probe_red(worktree: str, steps, lanes: list[Entry], stage: str) -> tuple[bool, str]:
    """Is `stage` (or one before it) red on origin/<trunk> plus `lanes` merged, with nothing published?"""
    log(f"PROBE {stage} on {TRUNK} + {' '.join(e.lane for e in lanes) or 'nothing'}")
    git(worktree, "reset", "-q", "--hard", ORIGIN_TRUNK)
    merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in lanes])
    with steps.probe_logs():
        red, out = run_stages(worktree, steps, lanes, upto=stage, publish=False)
    return bool(red), out


def probe_preflight(worktree: str, steps, lanes: list[Entry], check: str, train_charmc: bool = False) -> tuple[bool, str]:
    """Is the one preflight `check` red on origin/<trunk> plus `lanes` merged?  Seconds, not a full preflight."""
    log(f"PROBE preflight[{check}] on {TRUNK} + {' '.join(e.lane for e in lanes) or 'nothing'}")
    git(worktree, "reset", "-q", "--hard", ORIGIN_TRUNK)
    merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in lanes])
    with steps.probe_logs():
        ok, out = steps.preflight(only=check, train_charmc=train_charmc)
    return not ok, out


def probe_dev(worktree: str, steps, lanes: list[Entry], names: list[str]) -> tuple[bool, str]:
    """Is the dev re-run of the failing tests `names` red on origin/<trunk> plus `lanes` merged?  No preflight,
    regen or spot checks: the corpus run needs none of them."""
    log(f"PROBE dev re-run on {TRUNK} + {' '.join(e.lane for e in lanes) or 'nothing'}")
    git(worktree, "reset", "-q", "--hard", ORIGIN_TRUNK)
    merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in lanes])
    with steps.probe_logs():
        ok, out = steps.dev_rerun(names)
    return not ok, out


RERUN_INCONCLUSIVE = ("no result in", "dev build failed")  # sh's timeout line; ensure_dev_charmc's failure


def rerun_inconclusive(out: str) -> bool:
    """A re-run that timed out or could not build its compiler says nothing about the tests: on master +
    nothing it read as "master red" (2026-11-27: test_cross hit its 1800 s on a loaded machine)."""
    return any(marker in out for marker in RERUN_INCONCLUSIVE)


class StageFlake(Exception):
    """The failing targets of a red stage pass on the train when run again: a flake, the stage counts as green."""


class TrunkRed(Exception):
    """The failing targets are red on origin/<trunk> alone: no lane of the train broke them."""


def probe_spot(worktree: str, steps, lanes: list[Entry], runs: list[list[str]]) -> tuple[bool, str]:
    """Is the re-run of the failing spot targets `runs` red on origin/<trunk> plus `lanes` merged?"""
    log(f"PROBE spot re-run on {TRUNK} + {' '.join(e.lane for e in lanes) or 'nothing'}")
    git(worktree, "reset", "-q", "--hard", ORIGIN_TRUNK)
    merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in lanes])
    with steps.probe_logs():
        ok, out = steps.spot_rerun(runs)
    return not ok and not rerun_inconclusive(out), out


def probe_smoke(worktree: str, steps, lanes: list[Entry], checks: list[str]) -> tuple[bool, str]:
    """Are the smoke `checks` red on origin/<trunk> plus `lanes` merged?  Seconds: no preflight, regen or spot checks."""
    log(f"PROBE smoke on {TRUNK} + {' '.join(e.lane for e in lanes) or 'nothing'}")
    git(worktree, "reset", "-q", "--hard", ORIGIN_TRUNK)
    merge_queue.merge_lanes(worktree, ORIGIN_TRUNK, [e.ref for e in lanes])
    with steps.probe_logs():
        ok, out = steps.smoke(checks)
    return not ok, out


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


def find_culprit(worktree: str, steps, train: list[Entry], stage: str,
                 probe_lanes=None, on_trunk_red=None) -> tuple[Entry, Entry | None, str] | None:
    """The lane that turns the train red: the last lane of the shortest red prefix (in merge order).  Its partner:
    when it is green alone, the earlier lane it is red with (a failure of the pair only).  The evidence is the
    output of the red probe.  None when the failure is not a lane's: master itself red, or no red when probed
    again (a flake).  `probe_lanes(lanes)` -> (red, output) replaces the stage probe (the dev re-run);
    `on_trunk_red(output)` is called when master alone is red (it may raise)."""
    def probe(lanes):
        return (probe_lanes or (lambda lanes: probe_red(worktree, steps, lanes, stage)))(lanes)

    trunk_red, trunk_out = probe([])
    if trunk_red:
        if on_trunk_red:
            on_trunk_red(trunk_out)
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


def attribute_by_rerun(worktree: str, steps, train: list[Entry], stage: str, what: str, rerun, probe, unpinned: str,
                       fallback: str, red: bool = False, rerun_decides: bool = False, trunk_decides: bool = False):
    """A red stage whose failing tests are named: re-run just those (`rerun()` -> (ok, out)) on the train, then in
    find_culprit's bisect with `probe(lanes)`.  The culprit (with its partner and evidence), or None (green on the
    train, master red, a flake): the caller bisects with `fallback` probes.  `red`: the caller has just seen the
    re-run red on the train.  `rerun_decides` (the spot checks): a re-run green on the train raises StageFlake, one red
    on master alone raises TrunkRed, instead of bisecting with `fallback` probes.  `trunk_decides`: TrunkRed even when
    the re-run is capped: the fallback bisect then blames whichever lane lists the master-red test (2026-11-28: 90 min
    of spot probes pinned test_overview, red on master, on masterci-fix-dd36).  HEAD is left on origin/integ."""
    log(f"ATTRIBUTE {stage} red: re-running {what} on the train")
    found = None
    if not red and rerun()[0]:
        if rerun_decides:
            raise StageFlake(what)
        log(f"ATTRIBUTE {unpinned} does not pin it (green on the train): bisecting with {fallback} probes")
    else:
        def trunk_red(evidence):
            if rerun_decides or trunk_decides:
                raise TrunkRed(failure_lines(evidence))
        found = find_culprit(worktree, steps, train, stage, probe, on_trunk_red=trunk_red)
        if found is None:
            log(f"ATTRIBUTE {unpinned} does not pin it (master red or no repro): bisecting with {fallback} probes")
    if found is None:
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
    return found


def attribute_with_dev(worktree: str, steps, train: list[Entry], stage: str, out: str):
    """A red bootstrap that names failing corpus tests: attribute_by_rerun with the dev compiler's re-run."""
    names = bootstrap_failures(out) if stage == "bootstrap" else []
    if not names:
        return None
    return attribute_by_rerun(worktree, steps, train, stage, f"{len(names)} failing test(s) with the dev compiler",
                              lambda: steps.dev_rerun(names), lambda lanes: probe_dev(worktree, steps, lanes, names),
                              "dev compiler", "bootstrap")


def attribute_spot(worktree: str, steps, train: list[Entry], runs: list[list[str]], red: bool = False):
    """A red spot stage: attribute_by_rerun of the failing targets `runs` (spot_failures)."""
    targets = spot_target_names(runs)
    return attribute_by_rerun(worktree, steps, train, "spot checks", f"{len(targets)} target(s): {' '.join(targets)}",
                              lambda: steps.spot_rerun(runs), lambda lanes: probe_spot(worktree, steps, lanes, runs),
                              "spot re-run", "spot", red,
                              rerun_decides=not red and not getattr(runs, "capped", False), trunk_decides=not red)


def lane_files(worktree: str, train: list[Entry]) -> dict[str, set[str]]:
    """The repo files each lane changes against the trunk (its own changes: three dots)."""
    return {e.lane: set(git(worktree, "diff", "--name-only", "--no-renames", f"{ORIGIN_TRUNK}...{e.ref}").stdout.split())
            for e in train}


def touches(paths: set[str], prefixes: tuple[str, ...]) -> bool:
    return any(p.startswith(prefixes) for p in paths)


def attribute_by_file(worktree: str, train: list[Entry], out: str, touched: dict[str, set[str]]):
    """A red preflight that names its files (a style-lint finding, an fmt diff, ...): the train lane that changes
    them is the culprit, with no probe.  (culprit, None, out), or None (names no file, no lane or several touch it,
    another lane changes the rules): the caller bisects."""
    f = preflight_failure(out)
    if not f.check:
        return None
    if f.check == "trailer":
        what = " ".join(f.commits)
        owners = [e for e in train if any(git(worktree, "merge-base", "--is-ancestor", c, e.ref).returncode == 0
                                          for c in f.commits)]
    else:
        what = ", ".join(f.files)
        owners = [e for e in train if touched[e.lane] & set(f.files)]
    if not what:
        log(f"ATTRIBUTE preflight[{f.check}] red names no file: bisecting")
        return None
    if len(owners) != 1:
        who = f"touched by {', '.join(e.lane for e in owners)}" if owners else "touched by no lane"
        log(f"ATTRIBUTE preflight[{f.check}] ambiguous: {what} {who}: bisecting")
        return None
    culprit = owners[0]
    for e in train:
        if e is not culprit and touches(touched[e.lane], RULE_PATHS):
            log(f"ATTRIBUTE preflight[{f.check}] lane {e.lane} changes the rules: bisecting")
            return None
    log(f"ATTRIBUTE preflight[{f.check}] red: {what} is touched only by {culprit.lane}")
    return culprit, None, out


def autofmt(worktree: str, steps, train: list[Entry], out: str, tried: set[str]) -> dict[str, list[str]]:
    """A preflight red that is only formatting of lane files: format them on integ (like regen) and go on; the
    lane branches are never written.  {lane: files} formatted ({} when not applicable or it failed: the caller
    attributes the red).  Once per tree (`tried`), at most AUTOFMT_MAX files, none of it a formatter change's doing."""
    f = preflight_failure(out)
    head = rev(worktree, "HEAD")
    if not f.autofmt or len(f.files) > AUTOFMT_MAX or head in tried:
        return {}
    tried.add(head)
    touched = lane_files(worktree, train)
    train_touched = set().union(*touched.values())
    if touches(train_touched, FORMATTER_PATHS) or not set(f.files) <= train_touched:
        return {}
    ok, fmt_out = steps.fmt(f.files)
    if not ok:
        log(f"AUTOFMT failed: {failure_lines(fmt_out)}")
        git(worktree, "reset", "-q", "--hard", head)
        return {}
    by_lane = {e.lane: [p for p in f.files if p in touched[e.lane]] for e in train}
    by_lane = {lane: files for lane, files in by_lane.items() if files}
    log(f"AUTOFMT preflight: reformatted {len(f.files)} file(s) on origin/{INTEG} at {short(worktree)}: "
        + ", ".join(f"{p} ({lane})" for lane, files in by_lane.items() for p in files))
    if not push_integ(worktree):
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
        log(f"PUSHED origin/{INTEG} -> {short(worktree)}: the train starts again from preflight")
    return by_lane


def only_decreases(old, new) -> bool:
    """`new` is `old` with numbers lowered and list entries or keys dropped: nothing rose, nothing was added."""
    if isinstance(old, dict):
        return isinstance(new, dict) and set(new) <= set(old) and all(only_decreases(old[k], v) for k, v in new.items())
    if isinstance(old, list):
        return isinstance(new, list) and set(new) <= set(old)
    return isinstance(new, (int, float)) and not isinstance(new, bool) and new <= old


def ratchet_lowered(worktree: str) -> bool:
    """The worktree's tools/ratchet.json differs from HEAD's and only decreases."""
    old = git(worktree, "show", f"HEAD:{RATCHET_BASELINE}").stdout
    try:
        with open(os.path.join(worktree, RATCHET_BASELINE), encoding="utf-8") as f:
            new = json.load(f)
        return new != json.loads(old) and only_decreases(json.loads(old), new)
    except (OSError, ValueError):
        return False


def style_rows(text: str) -> tuple[list[str], dict[tuple[str, ...], list[int]]]:
    """The style-lint baseline's non-row lines (header) and its rows: (rule, path, item) -> measures, largest first."""
    header, rows = [], {}
    for line in text.splitlines():
        if not line.strip() or line.startswith("#"):
            header.append(line)
            continue
        cols = line.split("\t")
        measure = int(cols[3]) if len(cols) > 3 and cols[3].isdigit() else 0
        rows.setdefault(tuple(cols[:3]), []).append(measure)
    return header, {k: sorted(v, reverse=True) for k, v in rows.items()}


def style_lowered(worktree: str) -> bool:
    """The worktree's style-lint baseline differs from HEAD's, keeps its header, and only deletes rows or lowers measures."""
    old = git(worktree, "show", f"HEAD:{STYLE_BASELINE}").stdout
    try:
        with open(os.path.join(worktree, STYLE_BASELINE), encoding="utf-8") as f:
            new = f.read()
    except OSError:
        return False
    (old_head, old_rows), (new_head, new_rows) = style_rows(old), style_rows(new)
    if new == old or new_head != old_head:
        return False
    return all(key in old_rows and len(vals) <= len(old_rows[key]) and all(v <= o for v, o in zip(vals, old_rows[key]))
               for key, vals in new_rows.items())


def autostyle(worktree: str, steps, train: list[Entry], out: str, tried: set[str]) -> bool:
    """A preflight red that is only style-lint baseline rows that no longer offend or shrank: `./x style-lint
    --update` on integ, like autoratchet.  Refused (False) when the update fails or its diff adds a row, raises a
    measure or changes the header.  Once per tree (`tried`)."""
    head = rev(worktree, "HEAD")
    if not preflight_failure(out).autostyle or head in tried:
        return False
    tried.add(head)
    ok, update_out = steps.style_update()
    if not ok or not style_lowered(worktree):
        why = failure_lines(update_out) if not ok else f"{STYLE_BASELINE} is unchanged or would grow"
        log(f"AUTOSTYLE refused: {why}")
        git(worktree, "reset", "-q", "--hard", head)
        return False
    lanes = " ".join(e.lane for e in train)
    git(worktree, "add", "--", STYLE_BASELINE)
    if git(worktree, "commit", "-q", "-m", f"integ: style-lint baseline lowered ({lanes})").returncode != 0:
        git(worktree, "reset", "-q", "--hard", head)
        return False
    log(f"AUTOSTYLE preflight: baseline lowered on origin/{INTEG} at {short(worktree)} ({lanes})")
    if not push_integ(worktree):
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
        log(f"PUSHED origin/{INTEG} -> {short(worktree)}: the train starts again from preflight")
    return True


def autoratchet(worktree: str, steps, train: list[Entry], out: str, tried: set[str]) -> bool:
    """A preflight red that is only ratchet counts that fell: record them on integ (`./x ratchet --update`) and go
    on, like autofmt.  Refused (False, the caller attributes the red) when the update fails, changes nothing, or
    would raise or add any count.  Once per tree (`tried`)."""
    head = rev(worktree, "HEAD")
    if not preflight_failure(out).autoratchet or head in tried:
        return False
    tried.add(head)
    ok, update_out = steps.ratchet_update()
    if not ok or not ratchet_lowered(worktree):
        why = failure_lines(update_out) if not ok else f"{RATCHET_BASELINE} is unchanged or would rise"
        log(f"AUTORATCHET refused: {why}")
        git(worktree, "reset", "-q", "--hard", head)
        return False
    lanes = " ".join(e.lane for e in train)
    git(worktree, "add", "--", RATCHET_BASELINE)
    if git(worktree, "commit", "-q", "-m", f"integ: ratchet counts lowered ({lanes})").returncode != 0:
        git(worktree, "reset", "-q", "--hard", head)
        return False
    log(f"AUTORATCHET preflight: counts lowered on origin/{INTEG} at {short(worktree)} ({lanes})")
    if not push_integ(worktree):
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
        log(f"PUSHED origin/{INTEG} -> {short(worktree)}: the train starts again from preflight")
    return True


def evict_lane(worktree: str, steps, train: list[Entry], stage: str, how: str, found, old_integ: str) -> bool:
    """Move the culprit `found` (find_culprit's answer) back to pending, held until its branch moves, and merge the
    rest of the train again; False when a remaining lane's branch moved (remerge_at_tested_tips)."""
    culprit, partner, evidence = found
    pair = f"(red only together with {partner.lane}) " if partner else ""
    logs = steps.archive_eviction(culprit.lane)
    log(f"EVICTED {culprit.lane} {stage} {how}{pair}{failure_lines(evidence)} (logs: ./x why {logs})")
    hold_for_author(culprit, "EVICTED", f"{stage} {pair}(logs: ./x why {logs})", worktree, evicted_stage=stage)
    train.remove(culprit)
    return remerge_at_tested_tips(worktree, train, keep_fixes_of=old_integ)


def evict_spot_culprits(worktree: str, steps, train: list[Entry], runs: list[list[str]], evicted: Entry,
                        old_integ: str) -> bool:
    """After a spot culprit: several lanes can each fail a target of the same red stage (2026-11-27: two lanes, two
    tests).  Re-run the targets on the new integ (~1 min, not a full spot stage): green -> the train resumes at the
    spot checks; red -> attribute the targets that still fail and evict again, at most one round per lane.  False
    when an eviction found a remaining lane's branch moved (the batch starts again)."""
    for _ in range(len(train)):
        ok, out = steps.spot_rerun(runs)
        if ok:
            log(f"ATTRIBUTE green after evicting {evicted.lane}: resuming at the spot checks")
            return True
        runs = spot_failures(out, worktree) or runs
        log(f"ATTRIBUTE still red after evicting {evicted.lane}: {' '.join(spot_target_names(runs))}")
        found = attribute_spot(worktree, steps, train, runs, red=True)
        if found is None:
            return True
        evicted = found[0]
        if not evict_lane(worktree, steps, train, "spot checks", f"(re-run: {' '.join(spot_target_names(runs))}) ",
                          found, old_integ):
            return False
    return True


class PriorityJoined(Exception):
    """A red trunk held the train and pending priority lanes (the trunk fix) were merged into it: start again."""


def pending_priority(worktree: str) -> list[Entry]:
    """The pending gated priority lanes that are not held: the likely fix of a red trunk."""
    return [e for e in pending() if e.priority and e.lane_path not in LANDS_ALONE and not held(worktree, e)]


def join_priority(worktree: str, train: list[Entry]) -> bool:
    """The train is red because the trunk is: merge the pending gated priority lanes (the trunk fix, 2026-11-28:
    masterci-fix-e5d2 sat in pending behind the train it would have turned green) into the train and publish it.
    False when no such lane is pending: the train waits for a fixer as before."""
    joining = pending_priority(worktree)
    if not joining:
        return False
    joining = [e for e in joining if e.move("train")]
    if not joining:
        return False
    # A lane queued since the train's last fetch is an unknown revision in this worktree until fetched
    # (2026-12-07: ts-emit-rows was deferred as "unknown revision" on every try).
    fetch_or_log(worktree, *(f"+refs/heads/{e.lane}:refs/remotes/{e.ref}" for e in joining))
    train.extend(joining)
    log(f"PRIORITY {' '.join(e.lane for e in joining)} join the train: the trunk is red and they may fix it")
    merge_train(worktree, train, keep_fixes_of=rev(worktree, f"origin/{INTEG}"))
    # A lane that did not merge left the train again (set_aside_conflict).  When none joined, the batch goes on:
    # True restarted its stages, and the deferred lane joined and left again on every run, forever (2026-12-07,
    # trunk-green-1: a 45 s preflight cycle for 1.5 h, never landing).
    if not any(e in train for e in joining):
        log(f"INFRA PRIORITY {' '.join(e.lane for e in joining)} did not merge into the train: it goes on without them")
        return False
    return True


PRIORITY_JOIN_LAST = 2  # run_stages' index of the last stage a priority lane may join before: the spot checks
LAND = "land"  # run_stages' resume point after the last stage: nothing left but the push
BISECT_BUDGET = 2700  # seconds of probes one red stage may cost the batch before it is split instead
LAND_RETRY_SECONDS = 60  # between tries of a landing the network or the remote refused
TRUNK_RED_FILE = "trunk-red.json"  # under the queue directory: the stages waived because the trunk is red, for list and the status page


class BisectBudget(Exception):
    """The probes of one red stage have cost BISECT_BUDGET: the batch is split instead."""


class RedKit(NamedTuple):
    """How one red stage is examined: what failed, and how to ask again."""
    items: frozenset  # the failing targets, checks or files; {stage} when the output names none
    rerun: object  # () -> (ok, out): the items again on HEAD; None when only the stage itself can tell
    probe: object  # (lanes) -> (red, out): the items on origin/<trunk> plus `lanes`
    items_of: object  # (a probe's output) -> the items it names as failing
    how: str  # for the EVICTED line
    what: str = ""  # the items as the ATTRIBUTE and FLAKE lines name them


def stage_kit(worktree: str, steps, train: list[Entry], stage: str, whole=None) -> RedKit:
    """The kit of a red stage that names nothing: the stage itself is the probe (`whole(lanes)`, else the batch's
    stages up to it)."""
    return RedKit(frozenset([stage]), None, whole or (lambda lanes: probe_red(worktree, steps, lanes, stage)),
                  lambda text: frozenset([stage]), "")


def red_kit(worktree: str, steps, train: list[Entry], stage: str, out: str, whole=None) -> RedKit:
    """The cheapest exact way to ask about the red `stage` again: its failing spot targets, smoke checks, corpus
    tests (on the dev compiler) or preflight check; else the stage itself."""
    runs = spot_failures(out, worktree) if stage == "spot checks" else []
    if runs:
        names = spot_target_names(runs)
        return RedKit(frozenset(names), lambda: steps.spot_rerun(runs), lambda lanes: probe_spot(worktree, steps, lanes, runs),
                      lambda text: frozenset(spot_target_names(spot_failures(text, worktree))), f"(re-run: {' '.join(names)}) ",
                      f"{len(names)} target(s): {' '.join(names)}")
    checks = smoke_failures(out) if stage == "smoke" else []
    if checks:
        return RedKit(frozenset(checks), None, lambda lanes: probe_smoke(worktree, steps, lanes, checks),
                      lambda text: frozenset(smoke_failures(text)), f"(smoke: {' '.join(checks)}) ")
    names = bootstrap_failures(out) if stage == "bootstrap" else []
    if names:
        return RedKit(frozenset(names), lambda: steps.dev_rerun(names), lambda lanes: probe_dev(worktree, steps, lanes, names),
                      lambda text: frozenset(bootstrap_failures(text)), f"(dev re-run: {' '.join(names)}) ",
                      f"{len(names)} failing test(s) with the dev compiler")
    failure = preflight_failure(out) if stage == "preflight" else None
    if failure and failure.check:
        only = "lint" if failure.check in ("style-lint", "ratchet") else failure.check
        touched = set().union(*lane_files(worktree, train).values())
        reuse = failure.check == "fmt" and not touches(touched, FORMATTER_PATHS)  # the batch's compiler judges fmt
        def named(text: str) -> frozenset:
            found = preflight_failure(text)
            return frozenset(found.files or found.commits) or frozenset([failure.check])
        return RedKit(named(out), None, lambda lanes: probe_preflight(worktree, steps, lanes, only, reuse), named,
                      f"(preflight[{only}]) ")
    return stage_kit(worktree, steps, train, stage, whole)


def base_verdict(worktree: str, stage: str, kit: RedKit) -> tuple[bool, str, frozenset | None]:
    """The kit's items on origin/<trunk> alone: (red, output, the failing items when known without parsing the
    output).  Read from the base-results cache shared with master-ci (base_results.py) when it knows them all, else
    probed and recorded there; an infrastructure failure is not recorded."""
    trunk = rev(worktree, ORIGIN_TRUNK)
    known = base_results.lookup(base_results.load(trunk), stage, kit.items)
    if known is not None:
        red, failing = known
        log(f"BASE {stage} on {trunk[:9]}: {'red' if red else 'green'} in base-results (no probe)")
        return red, f"base-results {trunk[:9]}: {' '.join(sorted(failing)) or 'green'}", failing
    red, text = kit.probe([])
    if not policy.is_infra(text) and not policy.names_missing_target(text):
        failing = (kit.items_of(text) or kit.items) if red else frozenset()
        base_results.record(trunk, stage, sorted(failing), checked=sorted(kit.items | failing))
    return red, text, None


def bisect(worktree: str, steps, train: list[Entry], stage: str, out: str, kit: RedKit, base_items: frozenset):
    """find_culprit's answer for a failure the trunk alone does not have (the caller has probed it): by the file a
    preflight check names when one lane touched it, else by probing prefixes of the batch, red meaning "fails
    something the trunk does not".  (answer, how it was found for the EVICTED line); the answer is None when no lane
    is named or the probes cost more than BISECT_BUDGET."""
    log(f"BISECT {stage} red at {short(worktree)} ({failure_lines(out)}): probing {len(train)} lane(s) "
        f"(./x why {QUEUE_LANE})")
    if kit.how.startswith("(preflight"):
        found = attribute_by_file(worktree, train, out, lane_files(worktree, train))
        if found:
            failure = preflight_failure(out)
            return found, f"(file: {' '.join(failure.files or failure.commits)}) "
    deadline = time.monotonic() + BISECT_BUDGET

    def probe(lanes):
        if not lanes:
            return False, ""  # the trunk alone was asked first (queue_policy invariant 2)
        if time.monotonic() > deadline:
            raise BisectBudget()
        red, text = kit.probe(lanes)
        return red and (not base_items or bool(kit.items_of(text) - base_items)), text

    try:
        return find_culprit(worktree, steps, train, stage, probe), kit.how
    except BisectBudget:
        log(f"BISECT of {stage} stopped after {BISECT_BUDGET} s of probes")
        return None, ""


def settle_red(worktree: str, steps, train: list[Entry], stage: str, out: str, rerun_stage, whole=None):
    """Take a red stage of the candidate on HEAD to queue_policy's verdict: (action, the Red it rests on, the
    bisect's answer or None, the kit, with `how` saying how the culprit was found).  HEAD is back on the candidate afterwards.  `rerun_stage()` -> (ok, out)
    runs the whole stage again (an infrastructure failure); `whole(lanes)` -> (red, out) probes a stage that names
    nothing (the fast path's stages; default: the batch's)."""
    head = rev(worktree, "HEAD")
    kit = red_kit(worktree, steps, train, stage, out, whole)
    found = None

    def do(action: str, red: policy.Red) -> policy.Red:
        nonlocal kit, found
        if action == Action.RETRY:
            log(f"INFRA {stage} at {short(worktree)}: {failure_lines(out, 2)}; not a lane's failure, running it again")
            ok, text = rerun_stage()
            if ok:
                return red._replace(infra=False, rerun_red=False, tries=red.tries + 1)
            kit = red_kit(worktree, steps, train, stage, text, whole)
            return red._replace(items=kit.items, infra=policy.is_infra(text), tries=red.tries + 1, can_rerun=kit.rerun is not None)
        if action == Action.RERUN:
            log(f"ATTRIBUTE {stage} red: re-running {kit.what[:300]} on the train")
            ok, text = kit.rerun()
            if ok and stage == "bootstrap":  # the dev compiler does not show it: only the stage itself can tell
                kit = stage_kit(worktree, steps, train, stage, whole)
                return red._replace(items=kit.items, can_rerun=False)
            return red._replace(rerun_red=not ok)
        if action == Action.PROBE_BASE:
            base_red, text, failing = base_verdict(worktree, stage, kit)
            git(worktree, "reset", "-q", "--hard", head)
            # a base that is red without naming anything (it does not build) fails everything the candidate fails
            if failing is None:
                failing = (kit.items_of(text) or kit.items) if base_red else frozenset()
            unmatched = policy.names_missing_target(text)
            if not policy.is_infra(text):
                drop_green_items(stage, kit.items - failing)
            return red._replace(base_red=base_red, base_infra=policy.is_infra(text), base_items=failing,
                                base_unmatched=unmatched)
        found, how = bisect(worktree, steps, train, stage, out, kit, red.base_items)
        kit = kit._replace(how=how)
        git(worktree, "reset", "-q", "--hard", head)
        return red._replace(culprit=found is not None)

    first = policy.Red(len(train), kit.items, infra=policy.is_infra(out), can_rerun=kit.rerun is not None)
    action, red = policy.settle(first, do)
    git(worktree, "reset", "-q", "--hard", head)
    return action, red, found, kit


def note_trunk_red(worktree: str, stage: str, red: policy.Red) -> None:
    """Log a waived stage and record it for `./x queue list` and the status page: the trunk needs a fix lane
    (`./x queue add <fix> --priority`), which this queue lands like any other."""
    trunk = rev(worktree, ORIGIN_TRUNK)
    items = " ".join(sorted(red.base_items))[:300]
    log(f"WAIVED {stage}: {items} red on {ORIGIN_TRUNK} {trunk[:9]} without the candidate (TRUNK RED: its fix is a "
        "lane, ./x queue add <branch> --priority)")
    path = os.path.join(queue_dir(), TRUNK_RED_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            known = json.load(f)
    except (OSError, ValueError):
        known = {}
    known = {"trunk": trunk, "since": known.get("since") or now(), "stages": {**known.get("stages", {}), stage: sorted(red.base_items)}}
    write_entry(path, known)


def trunk_red() -> dict:
    """The stages waived because the trunk is red, {} when none: {"trunk" (the last commit seen red), "since",
    "stages": {stage: items}}.  A stage leaves when a batch passes it unwaived, all of them on master-ci's GREEN."""
    try:
        with open(os.path.join(queue_dir(), TRUNK_RED_FILE), encoding="utf-8") as f:
            return json.load(f)
    except (OSError, ValueError):
        return {}


def clear_trunk_red(stage: str = "") -> None:
    """`stage` (default: every stage) is green on the trunk again."""
    known = trunk_red()
    stages = {name: items for name, items in known.get("stages", {}).items() if stage and name != stage}
    if stages:
        write_entry(os.path.join(queue_dir(), TRUNK_RED_FILE), {**known, "stages": stages})
    elif known:
        with contextlib.suppress(OSError):
            os.remove(os.path.join(queue_dir(), TRUNK_RED_FILE))


def drop_green_items(stage: str, green: frozenset) -> None:
    """A base probe ran `green` without a failure: they leave `stage`'s trunk-red record, and the stage leaves it
    with its last item.  Only what the probe ran: a candidate that fails a target of its own, green on the base,
    says nothing of the trunk's other red targets (specs/tla/queue/RedStage.tla, RecordKept: dropping the whole
    stage on any green probe lost a red the probe never ran)."""
    items = trunk_red().get("stages", {}).get(stage)
    if items is None:
        return
    left = [item for item in items if item not in green]
    if len(left) == len(items):
        return
    log(f"TRUNK GREEN {stage}: {' '.join(sorted(set(items) - set(left)))[:300]} pass on {ORIGIN_TRUNK} now"
        + ("" if left else "; record dropped"))
    if left:
        known = trunk_red()
        write_entry(os.path.join(queue_dir(), TRUNK_RED_FILE), {**known, "stages": {**known["stages"], stage: left}})
    else:
        clear_trunk_red(stage)


def stage_after(stage: str) -> str:
    """Where a batch goes on when `stage` counts as green."""
    order = ("preflight", "regen", "spot checks", "smoke", GATE_STAGE)
    return order[order.index(stage) + 1] if stage in order[:-1] else LAND


GATE_STAGE = "gate"  # run_stages' resume point for the batch's last stage, bootstrap or the full gate


def back_to_pending(train: list[Entry], **changes) -> None:
    for e in train:
        e.move("pending", **changes)
    del train[:]


def refresh_stale_red(worktree: str, steps, train: list[Entry], stage: str, out: str, seen: set[str]) -> str:
    """A red stage of a batch built on an older trunk: master may have fixed it since (2026-12-05: the batch's spot
    checks failed on a web test that web-wire-pair had fixed on master hours before; probe, bisect and split would
    have run the lanes alone again).  Once per trunk tip the batch is merged onto it and only the failing targets
    run again; the stage to continue at when they are green ("preflight", the start, when a lane's branch moved),
    else "" (the red stands)."""
    if stage in ("preflight", "fetch", "push", "conflict") or not fetch_or_log(worktree):
        return ""
    tip = rev(worktree, ORIGIN_TRUNK)
    if tip in seen or git(worktree, "merge-base", "--is-ancestor", ORIGIN_TRUNK, "HEAD").returncode == 0:
        return ""
    seen.add(tip)
    log(f"STALE {stage} red on a batch built before {tip[:9]}: merging the batch again and re-running the failing targets")
    if not remerge_at_tested_tips(worktree, train):
        return "preflight"  # a moved tip: every stage again
    kit = red_kit(worktree, steps, train, stage, out)
    if not train or kit.rerun is None:
        return ""
    ok, _ = kit.rerun()
    return stage_after(stage) if ok else ""


def run_batch(worktree: str, train: list[Entry], steps, pause=time.sleep) -> None:
    """Take the batch on HEAD through its stages until every lane of it has landed or left it.  Nothing here waits
    for a person: a red stage is settled by queue_policy (flake, waived for a red trunk, culprit evicted, batch
    split, lane held), a conflict with a moved trunk merges the batch again, a refused push is tried again."""
    started = time.time()
    resume_at = ""
    formatted: dict[str, list[str]] = {}  # lane -> files autofmt reformatted on the candidate
    tried: dict[str, set[str]] = {"fmt": set(), "ratchet": set(), "style": set(), "stale": set()}  # trees each auto-fix has run on; trunk tips a stale red was tried on
    while train:
        if apply_evictions(worktree, train):  # a manual `./x queue evict`: the rest on a fresh origin/<trunk>
            resume_at = ""
            continue
        if unmerged(worktree, train):  # the candidate lost a lane (a foreign push to integ): build it again
            merge_train(worktree, train)
            resume_at = ""
            continue
        def rerun_stage() -> tuple[bool, str]:
            red_stage, text = run_stages(worktree, steps, train, upto=stage, publish=False, resume_at=stage)
            return not red_stage, text

        try:
            stage, out = run_stages(worktree, steps, train, resume_at=resume_at)
            landing = not stage  # every stage is green: what is red from here on is the landing's
            if landing:
                stage, out = land(worktree, steps, train)
                if not stage:
                    break
            if stage in ("fetch", "push"):
                log(f"NOTE landing: {last_lines(out, 2)}; trying again in {LAND_RETRY_SECONDS} s")
                pause(LAND_RETRY_SECONDS)
                resume_at = LAND
                continue
            if stage == "conflict":  # the trunk moved and no longer merges with the batch: the lanes that conflict leave
                log(f"{out}: the batch is merged again on {ORIGIN_TRUNK}")
                merge_train(worktree, train)
                resume_at = ""
                continue
            if stage == "preflight":
                done = autofmt(worktree, steps, train, out, tried["fmt"])
                for lane, files in done.items():
                    formatted[lane] = formatted.get(lane, []) + files
                if done or autoratchet(worktree, steps, train, out, tried["ratchet"]) or autostyle(worktree, steps, train, out, tried["style"]):
                    resume_at = ""
                    continue
            steps.keep_red_logs(short(worktree))
            if not landing:
                resume_at = refresh_stale_red(worktree, steps, train, stage, out, tried["stale"])
                if resume_at:
                    continue
            old_integ = rev(worktree, "HEAD")
            action, red, found, kit = settle_red(worktree, steps, train, stage, out, rerun_stage)
        except PriorityJoined:  # the batch holds a priority lane now: every stage again
            resume_at = ""
            continue
        except EvictionRequested:
            log("ABANDONED the stage in flight: a lane is evicted by hand")
            resume_at = ""
            continue
        if action == Action.FLAKE:
            resume_at = LAND if landing else stage_after(stage)
            log(f"FLAKE {kit.what or stage}: green on the train when run again; continuing at the "
                f"{'landing' if resume_at == LAND else 'smoke stage' if resume_at == 'smoke' else resume_at}")
        elif action == Action.WAIVE:
            note_trunk_red(worktree, stage, red)
            resume_at = LAND if landing else stage_after(stage)
        elif action == Action.REQUEUE:
            log(f"INFRA {stage} fails on {ORIGIN_TRUNK} alone for infrastructure too ({failure_lines(out, 2)}): "
                f"{' '.join(e.lane for e in train)} pending again, tried in {policy.REQUEUE_SECONDS} s")
            back_to_pending(train, not_before=time.time() + policy.REQUEUE_SECONDS)
        elif action == Action.EVICT:
            tested = evict_lane(worktree, steps, train, stage, kit.how, found, old_integ)
            if tested and stage == "spot checks" and kit.rerun is not None and train:
                tested = evict_spot_culprits(worktree, steps, train, spot_failures(out, worktree), found[0], old_integ)
            resume_at = stage if tested else ""
        elif action == Action.SPLIT:
            log(f"SPLIT {' '.join(e.lane for e in train)}: {stage} red ({failure_lines(out)}), green on "
                f"{ORIGIN_TRUNK} alone and no lane named; each rides alone")
            back_to_pending(train, quiet=True)
        else:  # Action.HOLD: one lane, a failure the trunk alone does not have
            lane = train.pop()
            logs = steps.archive_eviction(lane.lane)
            new = " ".join(sorted(red.new_items))[:300]
            log(f"EVICTED {lane.lane} {stage} {kit.how}(alone on {ORIGIN_TRUNK}; fails {new}) {failure_lines(out)} (logs: ./x why {logs})")
            hold_for_author(lane, "EVICTED", f"{stage} (logs: ./x why {logs})", worktree, evicted_stage=stage)
    if not train:
        return
    head = short(worktree)
    for e in train:
        extra = {"autofmt": formatted[e.lane]} if e.lane in formatted else {}  # shown by `./x queue list`
        e.move("landed", commit=head, merge=merge_of(worktree, e), **extra)
    log(f"LANDED {' '.join(e.lane for e in train)} at {head} ({int(time.time() - started)} s)")


def held(worktree: str, entry: Entry) -> bool:
    """An evicted lane whose branch has not moved since: it would turn the next train red again."""
    return bool(entry.evicted_at) and entry.evicted_at == rev(worktree, entry.ref)


def merge_of(worktree: str, entry: Entry) -> str:
    """The merge commit on HEAD that brought in the lane's tip ("" if none): master-ci can name it as a culprit."""
    tip = rev(worktree, entry.ref)
    for merge in git(worktree, "rev-list", "--first-parent", "--merges", f"{ORIGIN_TRUNK}..HEAD").stdout.split():
        if rev(worktree, f"{merge}^2") == tip:
            return merge
    return ""


def unmerged(worktree: str, train: list[Entry]) -> list[str]:
    """The train's lanes whose branch is not in origin/integ: a fix that resolved some conflicts but not all, or that
    rebuilt integ without a lane.  Landing then would record those lanes as landed without their work."""
    return [e.lane for e in train if git(worktree, "merge-base", "--is-ancestor", e.ref, "HEAD").returncode != 0]


def run_train(worktree: str, train: list[Entry], steps) -> None:
    """The batch through its stages (run_batch).  With EVICT off (the integration train of before the hybrid model,
    kept for its tests): every red waits for a fixer's push to origin/integ."""
    if EVICT:
        return run_batch(worktree, train, steps)
    started = time.time()
    resume_at = ""  # after an eviction: the red stage, which the rest re-run (run_stages)
    formatted: dict[str, list[str]] = {}  # lane -> files autofmt reformatted on integ
    fmt_tried: set[str] = set()  # trees autofmt has run on: once each
    ratchet_tried: set[str] = set()  # ... and autoratchet
    style_tried: set[str] = set()  # ... and autostyle
    while True:
        if apply_evictions(worktree, train):  # a manual `./x queue evict`: the rest on a fresh origin/<trunk>
            if not train:
                return
            resume_at = ""
            continue
        missing = unmerged(worktree, train)
        if missing:
            log(f"CONFLICT {' '.join(missing)}: not merged into origin/{INTEG} (a fixer merges "
                f"{' '.join('origin/' + lane for lane in missing)} into origin/{INTEG} and pushes)")
            await_fix(worktree, steps, train)
            continue
        try:
            stage, out = run_stages(worktree, steps, train, resume_at=resume_at)
            resume_at = ""
            if not stage:
                stage, out = land(worktree, steps, train)
                if not stage:
                    break
            done = autofmt(worktree, steps, train, out, fmt_tried) if stage == "preflight" and EVICT else {}
            if done:
                for lane, files in done.items():
                    formatted[lane] = formatted.get(lane, []) + files
                continue
            if stage == "preflight" and EVICT and autoratchet(worktree, steps, train, out, ratchet_tried):
                continue
            if stage == "preflight" and EVICT and autostyle(worktree, steps, train, out, style_tried):
                continue
            evicted = False
        except StageFlake as flake:  # the failing targets pass again: the spot stage counts as green
            git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
            log(f"FLAKE {flake}: green on the train when run again; continuing at the smoke stage")
            resume_at = "smoke"
            continue
        except PriorityJoined:  # the train holds the trunk fix now: every stage again, from preflight
            resume_at = ""
            continue
        except EvictionRequested:  # the stage (or a bisect probe) was killed: the loop's top evicts, merges, restarts
            log("ABANDONED the stage in flight: a lane is evicted by hand")
            resume_at = ""
            continue
        if stage == "moved":
            git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
            log(f"PUSHED origin/{INTEG} -> {short(worktree)}: the train starts again from preflight")
            continue
        if stage == "conflict":
            log(out)
        elif evicted:
            if not train:
                return
            resume_at = stage
            continue
        else:
            log(f"RED {stage} at {short(worktree)} (./x why {QUEUE_LANE}): {failure_lines(out)}; "
                f"a fixer pushes the fix to origin/{INTEG}")
            # Not pinned on a lane (a red trunk, master-ci RED): a pending priority lane is likely the fix.
            if EVICT and join_priority(worktree, train):
                resume_at = ""
                continue
        if evict_requests():  # do not wait for a fixer: the loop's top evicts first
            continue
        await_fix(worktree, steps, train)
    head = short(worktree)
    for e in train:
        extra = {"autofmt": formatted[e.lane]} if e.lane in formatted else {}  # shown by `./x queue list`
        e.move("landed", commit=head, merge=merge_of(worktree, e), **extra)
    log(f"LANDED {' '.join(e.lane for e in train)} at {head} ({int(time.time() - started)} s)")


def after_landing(main: str) -> None:
    """Fast-forward the main checkout: the hooks and skills every session loads come from it."""
    if vcs.branch(main) != TRUNK:
        return
    if vcs.blocking_changes(main):
        log("NOTE the main checkout has uncommitted changes; not fast-forwarded")
        return
    if fetch_or_log(main):
        vcs.fast_forward(ORIGIN_TRUNK, main)


def fill_batch(candidates: list[Entry], clash) -> list[Entry]:
    """The oldest MAX_BATCH of the candidates, skipping each lane for which `clash(lane, chosen)` is true of a lane
    already chosen (it waits for the next batch)."""
    batch: list[Entry] = []
    for e in candidates:
        if len(batch) == MAX_BATCH:
            break
        partner = next((b for b in batch if clash(e, b)), None)
        if partner:
            log(f"CLASH-DEFERRED {e.lane} (conflicts with {partner.lane} of this batch; it goes in the next one)")
        else:
            batch.append(e)
    return batch


def pick_batch(waiting: list[Entry], clash) -> list[Entry]:
    """The next gated batch from the pending lanes (oldest first; fast and optimistic lanes are the fast path's).
    Priority lanes go first and batch among themselves (a quiet one alone, else up to MAX_BATCH that are not quiet,
    clash-aware); non-priority lanes never join a priority batch.  With no priority lane: a quiet lane alone when
    it is the oldest, else the oldest MAX_BATCH lanes that are not quiet."""
    if WAVE:  # every lane: priority ones first; a quiet lane still rides alone
        lanes = sorted(waiting, key=lambda e: not e.priority)
        return lanes[:1] if lanes and lanes[0].quiet else [e for e in lanes if not e.quiet]
    gated = [e for e in waiting if e.lane_path not in LANDS_ALONE]
    prio = [e for e in gated if e.priority]
    pool = prio or gated
    if not pool or pool[0].quiet:
        return pool[:1]
    return fill_batch([e for e in pool if not e.quiet], clash)


def clashes_with(worktree: str):
    """`clash(lane, other)`: whether the two lanes' tips conflict outside the generated files (git merge-tree)."""
    def clash(lane: Entry, other: Entry) -> bool:
        try:
            return bool(merge_queue.probe_conflicts(worktree, lane.ref, ORIGIN_TRUNK, {other.lane: other.ref}).get(other.lane))
        except (OSError, subprocess.SubprocessError):
            return False
    return clash


def backed_off(e: Entry) -> bool:
    """A lane requeued after an infrastructure failure, before its time."""
    return e.not_before > time.time()


def premerge_check(worktree: str, e: Entry) -> bool:
    """Test-merge a pending lane with origin/<trunk> before it is picked (git merge-tree, no worktree).  A lane
    that conflicts goes to needs-author now (False) so the batch fills with lanes that merge; clashes the train
    settles itself (generated files, logs, decision drafts) are logged AUTO-RESOLVED."""
    tip = rev(worktree, e.ref)
    try:
        files = merge_queue.conflicting_files(worktree, ORIGIN_TRUNK, e.ref)
        auto = merge_queue.auto_resolved_files(worktree, ORIGIN_TRUNK, e.ref)
    except (OSError, subprocess.SubprocessError):
        return True
    if files:
        hold_for_author(e, "CONFLICT", f"with {ORIGIN_TRUNK}: {', '.join(files)[:300]}{resolve_task(e.lane)}",
                        worktree, tip=tip)
        return False
    if auto:
        log(f"AUTO-RESOLVED {e.lane} {', '.join(auto)[:300]}")
    return True


def wave_premerge(worktree: str, e: Entry) -> list[str]:
    """The files the lane conflicts in with origin/<trunk> outside the generated ones ([] when it merges)."""
    try:
        files = merge_queue.conflicting_files(worktree, ORIGIN_TRUNK, e.ref)
        auto = merge_queue.auto_resolved_files(worktree, ORIGIN_TRUNK, e.ref)
    except (OSError, subprocess.SubprocessError):
        return []
    if auto and not files:
        log(f"AUTO-RESOLVED {e.lane} {', '.join(auto)[:300]}")
    return files


def resolver_due(e: Entry, tip: str, at: float) -> bool:
    """A conflicted lane needs a resolver: none was sent for this tip, or the last one pushed nothing in RESOLVE_SECONDS."""
    return e.resolve_tip != tip or at - e.resolve_since >= RESOLVE_SECONDS


def bug_key(item: dict) -> tuple[str, tuple[str, ...], str]:
    """What a bug is about: its kind (area), the lane(s) and the stages (a red trunk), not the id (a timestamp or sha)."""
    return item.get("area", ""), tuple(sorted(item.get("lanes") or [item.get("lane", "")])), item.get("stages", "")


def is_filing_of(entry_id: str, base: str) -> bool:
    """`entry_id` is `base` or one of its refilings (`base-r2`...)."""
    return re.fullmatch(rf"{re.escape(base)}(-r\d+)?", entry_id) is not None


def refiled_id(base: str, filed: set[str]) -> str:
    """The id a bug whose earlier entries are all closed is filed under: `base`, else `base-r2`, `-r3`... (the
    dispatcher closes an entry by its id, so a recurrence cannot reuse a closed one)."""
    return next(i for i in itertools.chain([base], (f"{base}-r{n}" for n in itertools.count(2))) if i not in filed)


def append_bug(item: dict) -> bool:
    """Append one entry to the bug queue (its dispatcher starts the fixer); False when an OPEN entry (its id not yet
    in bugs-dispatched.txt beside the queue) has the same id or the same bug_key: one fixer per bug.  A bug whose
    entries are all closed and goes red again is filed anew, as `<id>-r2`..."""
    path = bugs_path()
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with file_lock("bugs"):
        dispatched = set()
        with contextlib.suppress(FileNotFoundError), open(os.path.join(os.path.dirname(path), "bugs-dispatched.txt"),
                                                          encoding="utf-8") as f:
            dispatched = set(f.read().split())
        filed: set[str] = set()
        with contextlib.suppress(FileNotFoundError), open(path, encoding="utf-8") as f:
            for old in (json.loads(line) for line in f if line.strip().startswith("{")):
                filed.add(old.get("id", ""))
                if old.get("id") not in dispatched and (is_filing_of(old.get("id", ""), item["id"])
                                                        or bug_key(old) == bug_key(item)):
                    return False
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({**item, "id": refiled_id(item["id"], filed)}) + "\n")
    return True


def dispatch_resolver(worktree: str, conflicted: list[tuple[Entry, list[str]]], at: float | None = None) -> str:
    """ONE resolver for the wave's lanes that conflict with the trunk: each gets its conflicted merge as a jj change
    (resolve_task) and one bug queue entry names them all.  The lanes stay pending (never needs-author): a pushed
    resolution moves the lane and it rides the next wave; one not pushed in RESOLVE_SECONDS is dispatched again.
    The entry's id, "" when nothing was due."""
    at = time.time() if at is None else at
    due = [(e, files) for e, files in conflicted if resolver_due(e, rev(worktree, e.ref), at)]
    if not due:
        return ""
    tasks = []
    for e, files in due:
        tip = rev(worktree, e.ref)
        update_entry(e.path, resolve_tip=tip, resolve_since=at)
        tasks.append(f"{e.lane} at {tip[:9]}: {', '.join(files)[:300]}{resolve_task(e.lane)}")
    lanes = [e.lane for e, _ in due]
    bug = f"wave-conflict-{time.strftime('%Y%m%dT%H%M%SZ', time.gmtime(at))}"
    append_bug({"id": bug, "area": "queue: wave merge conflict", "severity": "blocks-landing", "lanes": lanes,
                "summary": f"Resolve in ONE pass the conflicts of {' '.join(lanes)} with {ORIGIN_TRUNK} and push each "
                           "lane's resolution to its branch (the queue lands it in the next wave).",
                "repro": "; ".join(tasks)})
    log(f"RESOLVE {' '.join(lanes)}: one resolver dispatched (bug queue {bug}); the wave goes on without them")
    return bug


def next_train(worktree: str, steps) -> list[Entry]:
    """The batch to run: the one a stopped runner left (resumed on origin/integ), else a new one of the pending
    gated lanes that are not on master yet (pick_batch).  It can come back empty when every lane conflicted."""
    train = settle_landed(worktree, in_train())
    integ = rev(worktree, f"origin/{INTEG}")
    if train and integ and git(worktree, "merge-base", "--is-ancestor", integ, ORIGIN_TRUNK).returncode != 0:
        git(worktree, "reset", "-q", "--hard", f"origin/{INTEG}")
        log(f"RESUMED train {' '.join(e.lane for e in train)} at {short(worktree)}")
        if EVICT:  # nothing waits for a fixer: a `waiting` mark of an older runner is dropped, the batch runs again
            with contextlib.suppress(FileNotFoundError):
                os.remove(waiting_path())
            return train
        with contextlib.suppress(FileNotFoundError), open(waiting_path(), encoding="utf-8") as f:
            if f.read().strip() == integ:
                await_fix(worktree, steps, train)
        return train
    waiting = []
    conflicted: list[tuple[Entry, list[str]]] = []
    for e in pending():
        if e.lane_path in LANDS_ALONE and not WAVE:  # the fast path's (fast_lane.land records its landing with the merge)
            continue
        if git(worktree, "merge-base", "--is-ancestor", e.ref, ORIGIN_TRUNK).returncode == 0:
            e.move("landed", commit="already on master")  # landed some other way since it was queued
            log(f"LANDED {e.lane} (already on master)")
        elif backed_off(e):
            continue
        elif WAVE and not held(worktree, e):
            files = wave_premerge(worktree, e)
            if files:
                conflicted.append((e, files))
            else:
                waiting.append(e)
        elif not held(worktree, e) and (not CONFLICTS_TO_AUTHOR or premerge_check(worktree, e)):
            waiting.append(e)
    dispatch_resolver(worktree, conflicted)
    if PRECHECK:  # a gated lane joins a batch only with its solo check green at this tip (fast_lane.precheck); priority lanes are exempt
        waiting = [e for e in waiting if e.priority or e.checked_at == rev(worktree, e.ref)]
    train += pick_batch(waiting, clashes_with(worktree))
    if train:
        start_train(worktree, train, steps)
    return train


def migrate(worktree: str) -> None:
    """Queue state of before the hybrid model: pending entries get their class, a train's lanes go back to pending
    to be batched again (REBATCHED), and a lane an eviction held in pending moves to needs-author."""
    old_train = [e for e in in_train() if not e.lane_path]
    for e in old_train:
        e.move("pending")
    if old_train:
        with contextlib.suppress(FileNotFoundError):
            os.remove(waiting_path())
        log(f"REBATCHED {' '.join(e.lane for e in old_train)} (a train of before the hybrid model)")
    for e in pending():
        if not e.lane_path:
            with contextlib.suppress(FileNotFoundError):
                update_entry(e.path, path=classify_entry(worktree, e.lane, rev(worktree, e.ref)))
        if held(worktree, e):
            e.move(NEEDS_AUTHOR, reason="EVICTED", held_at=e.evicted_at)
            log(f"NEEDS-AUTHOR {e.lane} EVICTED (held at {e.evicted_at[:9]} by the train of before the hybrid model)")


def cmd_run(args: argparse.Namespace, steps: Steps | None = None, wait=None, fast_steps=None) -> int:
    os.makedirs(queue_dir(), exist_ok=True)
    with open(os.path.join(queue_dir(), "lock"), "a+", encoding="utf-8") as lock:
        try:
            fcntl.flock(lock, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            print("queue: a runner is already running")
            return 0
        return run_trains(args, steps, wait, fast_steps)


def run_trains(args: argparse.Namespace, steps: Steps | None, wait, fast_steps=None) -> int:
    """The runner's loop (the caller holds the lock): one gated batch after the other until idle.  The fast path
    runs beside it: a thread under --forever (a batch never holds a fast lane up), else a pass before each batch.
    The prechecks of gated lanes run in a thread of their own, one at a time and never held up by a fast lane (a gated
    lane joins a batch only after its precheck), so at most one fast lane and one precheck run beside the batch."""
    import fast_lane
    # Gates inherit ignored signals: under `nohup` SIGHUP stayed ignored and std.os.signal's tests (which keep an
    # ignored signal ignored, as specified) failed in every gate (2026-11-15).
    for sig in (signal.SIGHUP, signal.SIGINT, signal.SIGTERM):
        signal.signal(sig, signal.SIG_DFL)
    main = main_checkout()
    worktree = ensure_worktree(main)
    fast_worktree = ensure_worktree(main, fast_lane.FAST_LANE)
    precheck_worktree = ensure_worktree(main, fast_lane.PRECHECK_LANE)
    steps = steps or Steps(worktree)
    fast_steps = fast_steps or Steps(fast_worktree, fast_lane.FAST_LANE)
    precheck_steps = Steps(precheck_worktree, fast_lane.PRECHECK_LANE)
    fast_steps.heavy = precheck_steps.heavy = False
    precheck_steps.preempt = HEAVY.is_set  # a fast lane never preempts a precheck: it has a worktree and a thread of its own
    pause = wait or wait_for_work
    code = vcs.short("HEAD", main, 9)  # the commit its code is (update_checkout)
    stamp = code_stamp(main)
    log(f"RUNNER started pid={os.getpid()} worktree={worktree} code={code}")
    if fetch_or_log(worktree):
        migrate(worktree)
    if args.forever and not WAVE:
        threading.Thread(target=fast_lane.loop, args=(fast_worktree, fast_steps, main, pause), daemon=True,
                         name="fast-lanes").start()
        threading.Thread(target=fast_lane.precheck_loop, args=(precheck_worktree, precheck_steps, pause), daemon=True,
                         name="prechecks").start()
    if args.forever:
        threading.Thread(target=fast_lane.release_loop, args=(main, time.sleep), daemon=True,
                         name="releases").start()
    idle_since = time.time()
    while True:
        if not fetch_or_log(worktree):  # no train from a stale origin/<trunk>
            if args.once:
                break
            pause(60.0)
            continue
        if WAVE:  # what the fast path's thread did besides landing: master-ci's verdicts, and the TTFC of installs
            fast_lane.check_master_ci(worktree, steps)
            ttfc_pass(worktree)
        elif not args.forever and (fast_lane.run_pass(fast_worktree, fast_steps, main)
                                 or PRECHECK and fast_lane.precheck_one(fast_worktree, fast_steps)):
            idle_since = time.time()
        if args.forever and code_stamp(main) != stamp and fast_lane.take_idle():
            # after_landing fast-forwarded the checkout onto new runner code: run it, between batches, without
            # anyone restarting the service (2026-11-28: fixes sat unused behind a runner of the old code)
            log(f"RUNNER code changed ({stamp[:9]} -> {code_stamp(main)[:9]}): starting again on it")
            os.execvp(sys.orig_argv[0], sys.orig_argv)
        train = next_train(worktree, steps)
        if train:
            run_train(worktree, train, steps)
            after_landing(main)
            kick_autopilot()  # the one installer: -O2 build (the wave head's prebuild), install, smoke
            idle_since = time.time()
            if args.once:
                break
            continue
        if args.once or (not args.forever and time.time() - idle_since >= args.idle):
            break
        pause(min(60.0, args.idle) if args.idle else 60.0)
    log("RUNNER idle, exiting")
    return 0


def kick_autopilot() -> None:
    """Start the autopilot's install pass now (publish_o2, bootstrap, smoke), the only install after a landing: its
    timer only catches what this misses.  Never waits."""
    done = systemctl("start", "--no-block", AUTOPILOT_SERVICE)
    if done.returncode != 0:
        log(f"NOTE could not start {AUTOPILOT_SERVICE}: {last_lines(done.stderr, 2)}")


AUTOPILOT_LOG = "~/.local/share/charmi-coord/autopilot.log"  # `<stamp> INSTALLED <sha9> ...` per install


def installed_at(sha: str) -> float | None:
    """When the autopilot logged the install of `sha` (its newest INSTALLED line for it); None when not found."""
    lines: list[str] = []
    with contextlib.suppress(OSError), open(os.path.expanduser(AUTOPILOT_LOG), encoding="utf-8") as f:
        lines = f.read().splitlines()
    for line in reversed(lines):
        words = line.split()
        if len(words) >= 3 and words[1] == "INSTALLED" and sha.startswith(words[2]):
            return iso_seconds(words[0])
    return None


def installed_sha() -> str:
    """The trunk commit whose compiler the autopilot installed last ("" when unknown)."""
    with contextlib.suppress(OSError, ValueError), open(os.path.expanduser(AUTOPILOT_STATE), encoding="utf-8") as f:
        return str(json.load(f).get("installed", ""))
    return ""


def iso_seconds(stamp: str) -> float | None:
    with contextlib.suppress(ValueError):
        return datetime.datetime.strptime(stamp, "%Y-%m-%dT%H:%M:%SZ").replace(tzinfo=datetime.timezone.utc).timestamp()
    return None


def landed_commit(data: dict) -> str:
    """The commit of a landed entry that the installed compiler must contain: its own merge, else (a wave merges all
    lanes at once, so `merge` is empty) the lane's merge in the wave, else the commit that was pushed."""
    return data.get("merge") or data.get("landing_merge") or data.get("commit", "")


WAVES_SINCE = "2026-12-07T04:18:00Z"  # the wave policy went live (321f8a9d6)
WAVES_SINCE_SECONDS = calendar.timegm(time.strptime(WAVES_SINCE, "%Y-%m-%dT%H:%M:%SZ"))
TTFC_RECENT = 2 * 86400  # landed entries older than this (file mtime) are not looked at again


def ttfc_pass(worktree: str, at: float | None = None) -> list[tuple[str, int]]:
    """Log `TTFC <lane> <seconds>` once for each landed lane whose merge the installed compiler contains: the time
    from its `queue add` to now (the pass runs within a minute of the install).  The (lane, seconds) logged."""
    installed = installed_sha()
    if not installed:
        return []
    at = time.time() if at is None else at
    done_at = installed_at(installed) or at  # the install's own time; the pass may run long after it
    done = []
    for e in entries("landed"):
        with contextlib.suppress(OSError, ValueError):
            if at - os.path.getmtime(e.path) > TTFC_RECENT:
                continue
            with open(e.path, encoding="utf-8") as f:
                data = json.load(f)
            added = iso_seconds(data.get("added", ""))
            merge = landed_commit(data)
            if "ttfc" in data or added is None or not merge or added < WAVES_SINCE_SECONDS:
                continue  # no backfill: a lane queued before the waves has no wave-era TTFC
            if git(worktree, "merge-base", "--is-ancestor", merge, installed).returncode != 0:
                continue
            seconds = int(done_at - added)
            update_entry(e.path, ttfc=seconds)
            log(f"TTFC {e.lane} {seconds}")
            done.append((e.lane, seconds))
    return done


TTFC_LINE = re.compile(r"\bTTFC (\S+) (\d+)$")


def ttfc_median(lines: list[str], window: int = TTFC_WINDOW) -> tuple[int, int] | None:
    """(median seconds, count) of the newest `window` TTFC lines of the queue log whose lane was added after the wave
    policy went live (WAVES_SINCE; the line's time less its seconds); None when there are none.  The first TTFC pass
    backfilled lanes queued days before the waves (2026-12-07: a 575 min median)."""
    since = WAVES_SINCE_SECONDS
    values = []
    for line in lines:
        m = TTFC_LINE.search(line)
        with contextlib.suppress(ValueError):
            if m and calendar.timegm(time.strptime(line[:20], "%Y-%m-%dT%H:%M:%SZ")) - int(m.group(2)) >= since:
                values.append(int(m.group(2)))
    values = values[-window:]
    if not values:
        return None
    return int(statistics.median(values)), len(values)


def code_stamp(main: str) -> str:
    """The tree of the runner's code in the main checkout: when it changes, the runner starts itself again."""
    return git(main, "rev-parse", vcs.resolve("HEAD:tools/coord", main)).stdout.strip()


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


def build_parser() -> argparse.ArgumentParser:
    ap = argparse.ArgumentParser(prog="./x queue", description="The integration train (see the module's text).")
    sub = ap.add_subparsers(dest="cmd", required=True)
    a = sub.add_parser("add", help="a pushed lane branch is ready; ensures charmi-queue.service runs")
    a.add_argument("lane")
    a.add_argument("--tests", default="", help='the lane\'s spot checks for ./x test, e.g. "tests.unit.test_x -k name"')
    a.add_argument("--no-start", action="store_true", help="do not start a runner")
    a.add_argument("--no-lint", action="store_true",
                   help="skip the checks of the lane merged onto the trunk (conflict, preflight, regen drift) that `add` runs first")
    a.add_argument("--no-test", action="store_true",
                   help="skip running the lane's --tests at its tip (a recorded pass for the tip is not rerun)")
    a.add_argument("--smoke", dest="smoke", action="store_true",
                   help="opt in: run the affected smoke (./ci.sh --smoke --affected) before queueing a gated lane "
                        "(slow when a batch holds the gate slots; red: not queued).  Off by default: the batch "
                        "runs preflight, spot checks and the gate anyway")
    a.add_argument("--no-smoke", dest="smoke", action="store_false", help=argparse.SUPPRESS)  # the default
    a.add_argument("--quiet", action="store_true",
                   help=f"a gated lane rides alone in its own batch; otherwise a batch takes the {MAX_BATCH} oldest "
                        "pending gated lanes that do not clash and the rest wait for the next one")
    a.add_argument("--priority", action="store_true",
                   help="first on its path (fast, optimistic or gated), alone: replaces landing by hand")
    a.add_argument("--fixes-master-ci", metavar="SHA", default="",
                   help="the lane fixes this red master-ci commit: its bisect stops while the lane is queued")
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
    sp = sub.add_parser("status-page", help="serve the read-only HTML/JSON queue status page on 127.0.0.1")
    sp.add_argument("--port", type=int, default=8890)
    sp.set_defaults(run=cmd_status_page)
    ls = sub.add_parser("list", help="the runner's state, the train, the pending lanes and the last events")
    ls.add_argument("-n", type=int, default=12)
    ls.set_defaults(run=cmd_list)
    st = sub.add_parser("stats", help="queue-to-land per path, trunk red hours, reverts and evictions per day")
    st.add_argument("--days", type=int, default=14, help="the last DAYS UTC days (default 14)")
    st.set_defaults(run=cmd_stats)
    sub.add_parser("trunk-green", help="clear the trunk-red record (what list shows as waived); logged").set_defaults(run=cmd_trunk_green)
    pr = sub.add_parser("promote", help="make a DEMOTED optimistic category optimistic again (a fresh revert window)")
    pr.add_argument("category")
    pr.set_defaults(run=cmd_promote)
    ev = sub.add_parser("evict", help="take a lane out of the running batch (needs-author); the runner abandons "
                                      "its stage and merges the rest again")
    ev.add_argument("lane")
    ev.add_argument("--reason", default="")
    ev.set_defaults(run=cmd_evict)
    rm = sub.add_parser("rm", aliases=["remove"], help="take a pending or needs-author lane out of the queue")
    rm.add_argument("lane")
    rm.set_defaults(run=cmd_rm)
    return ap


def subcommand_names(ap: argparse.ArgumentParser) -> tuple[str, ...]:
    """Every subcommand word the parser accepts, aliases included (merge_queue.QUEUE_COMMANDS must route them all)."""
    sub = next(a for a in ap._actions if isinstance(a, argparse._SubParsersAction))
    return tuple(sub.choices)


SUBCOMMANDS = subcommand_names(build_parser())


def main(argv: list[str]) -> int:
    args = build_parser().parse_args(argv)
    vcs.clear_stale_locks(main_checkout())  # before the first git/jj command: a stale lock must not crash the service
    return args.run(args)


if __name__ == "__main__":
    sys.modules.setdefault("queue_runner", sys.modules["__main__"])  # fast_lane imports this module, not a copy
    sys.exit(main(sys.argv[1:]))
