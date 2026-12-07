"""The fast path of the landing queue (tools/coord/queue_runner.py): lanes that cannot change what charmc compiles
(`fast`), and lanes whose charmc change lane_class's optimistic table allows (`optimistic`).

One lane at a time, priority lanes first, then fast lanes before optimistic ones, each group oldest first, in the
runner's worktree charmi-queue-fast:

    merge onto origin/<trunk> (--no-ff)  ->  fmt and regen drift folded into the merge  ->  ./x preflight
    ->  the lane's --tests (and the corpus tests its std changes reach)  ->  optimistic: ./ci.sh --quick --affected
    ->  push to the trunk (push.lock)  ->  LANDED <lane> at <sha> (fast, N s) | (optimistic, N s) categories=a,b;
    master-ci started at once

A conflict or a red check holds the lane in needs-author (NEEDS-AUTHOR <lane> CONFLICT|FAST-RED ...).  If the trunk
moved while the checks ran, the lane is merged again onto the new trunk and only preflight runs again before the
push: master-ci, started on every push, is the net for what that misses.

master-ci's verdicts (`latest`, tools/master_ci.sh) are read on every pass and logged as `TRUNK GREEN|RED <sha>`.
A RED whose bisect names a fast lane's merge commit is reverted on the trunk (`git revert -m 1`): `REVERTED <lane>
...`, the lane to needs-author with the revert recorded; an optimistic category with too many reverts is demoted
(`DEMOTED <category>`, queue_stats.to_demote).  Its next landing reverts that revert on the lane's side of
its merge, so the lane's earlier work comes back with the fix (a plain merge would leave it reverted: its commits are
already in the trunk's history).
"""

from __future__ import annotations

import contextlib
import json
import os
import re
import threading
import time

import queue_runner as qr
import queue_stats
from lane_class import GATED, LANDS_ALONE, OPTIMISTIC

FAST_LANE = "queue-fast"  # the worktree charmi-queue-fast and the log directory ~/.cache/charmi-tmp/queue-fast
PUSH_ATTEMPTS = 3  # merges onto a trunk that moved under the checks before the lane waits for the next pass
SEEN_T2_VERDICT = "master-ci-t2.seen"  # the same for T2 (`latest-t2`)
SEEN_VERDICT = "master-ci.seen"  # under the queue directory: the last master-ci verdict line acted on
INFRA = "INFRA"  # check's answer for a red that is the machine's (queue_policy.REQUEUE): the lane is tried again later
PRECHECK_LANE = "queue-precheck"  # the worktree charmi-queue-precheck of the gated lanes' own check
BUSY = threading.Lock()  # held while a pass runs: the runner starts itself again on new code only between passes
PRECHECK_BUSY = threading.Lock()  # the same for a precheck


def git(worktree: str, *argv: str):
    return qr.git(worktree, *argv)


def is_commit(worktree: str, sha: str) -> bool:
    return git(worktree, "cat-file", "-e", f"{sha}^{{commit}}").returncode == 0


def is_ancestor(worktree: str, commit: str, of: str) -> bool:
    return git(worktree, "merge-base", "--is-ancestor", commit, of).returncode == 0


def run_pass(worktree: str, steps, main: str) -> int:
    """One pass: master-ci's newest verdict, the held lanes whose branch moved (again before each land), then every pending fast lane.
    The number of lanes landed."""
    if not qr.fetch_or_log(worktree):
        return 0
    check_master_ci(worktree, steps)
    qr.release_moved(worktree)
    lanes = landable(worktree)
    # stable: priority lanes first, then the fast ones (seconds) before the optimistic ones (a quick tier), each oldest first
    lanes.sort(key=lambda e: (not e.priority, e.lane_path == OPTIMISTIC))
    landed = 0
    for entry in lanes:
        qr.fetch_or_log(worktree)
        qr.release_moved(worktree)  # a land takes minutes: a held lane whose branch moved meanwhile need not wait for the next pass
        landed += land(worktree, steps, entry, main)
    return landed


def landable(worktree: str) -> list:
    """The pending lanes of the fast path that are neither held nor backed off."""
    return [e for e in qr.pending() if e.lane_path in LANDS_ALONE and not qr.held(worktree, e) and not qr.backed_off(e)]


def take_idle() -> bool:
    """Take both workers' locks without waiting (never released: the runner execs itself); False when one is mid-pass."""
    if not BUSY.acquire(blocking=False):
        return False
    if PRECHECK_BUSY.acquire(blocking=False):
        return True
    BUSY.release()
    return False


def precheck_one(worktree: str, steps) -> int:
    """The per-lane check of the oldest gated lane that has none at its tip (one a pass).  1 when a lane was checked;
    0 when none needs it, or a batch's heavy stage dropped the check (steps.preempt: it runs again later)."""
    for entry in qr.pending():
        tip = qr.rev(worktree, entry.ref)
        if (entry.lane_path == GATED and not entry.priority and tip and entry.checked_at != tip
                and not qr.backed_off(entry) and not is_ancestor(worktree, tip, qr.ORIGIN_TRUNK)):
            try:
                precheck(worktree, steps, entry, tip)
            except qr.Preempted:
                qr.log(f"NOTE precheck of {entry.lane} dropped: a batch is in its heavy stage; it is checked again later")
                return 0
            return 1
    return 0


def precheck(worktree: str, steps, entry, tip: str) -> None:
    """A gated lane alone on the trunk: merge, drift, preflight, its tests, the smoke its diff touches.  Red -> needs-author now (one lane and
    the trunk: no bisect); green -> `checked_at`, and batches take checked lanes first.  Nothing is pushed."""
    started = time.time()
    held = prepare(worktree, steps, entry, tip, GATED) or check(steps, worktree, entry, full=True, smoke=precheck_smoke(worktree))
    if not os.path.exists(entry.path):  # a batch took it meanwhile: the batch decides
        return
    if held:
        hold(worktree, entry, held, tip)
        return
    with contextlib.suppress(FileNotFoundError):
        qr.update_entry(entry.path, checked_at=tip)
        qr.log(f"CHECKED {entry.lane} tip={tip[:8]} (gated, {int(time.time() - started)} s): green alone on {qr.ORIGIN_TRUNK}")


SMOKE_PATHS = ("std/", "charmc/")  # a diff touching these can break `charmc test std` (the std-link smoke check)


def precheck_smoke(worktree: str) -> list[str]:
    """The smoke checks the merged lane's diff against the trunk calls for: std-link when std/ or charmc/ changed."""
    changed = git(worktree, "diff", "--name-only", qr.ORIGIN_TRUNK, "HEAD").stdout.split()
    return ["std-link"] if any(p.startswith(SMOKE_PATHS) for p in changed) else []


def hold(worktree: str, entry, held: tuple[str, str], tip: str) -> None:
    """Act on prepare's or check's answer: an infrastructure failure backs the lane off (it stays pending), anything
    else holds it for its author, at the `tip` that was checked (the branch may have moved meanwhile)."""
    kind, details = held
    if kind != INFRA:
        qr.hold_for_author(entry, kind, details, worktree, tip=tip)
        return
    with contextlib.suppress(FileNotFoundError):
        qr.update_entry(entry.path, not_before=time.time() + qr.policy.REQUEUE_SECONDS)
    qr.log(f"INFRA {entry.lane} {details}: not the lane's failure; pending, tried again in {qr.policy.REQUEUE_SECONDS} s")


def loop(worktree: str, steps, main: str, pause) -> None:
    """The runner's fast-path thread: a pass, then `pause` (woken by a new pending entry), for ever."""
    while True:
        worked = 0
        try:
            with BUSY:
                worked = run_pass(worktree, steps, main)
        except Exception as err:  # the thread must outlive one bad pass; the next pass tries again
            qr.log(f"NOTE fast-lane pass failed: {err!r}")
        if not worked:
            pause(60.0)


RELEASE_SECONDS = 60.0  # between the release thread's looks at the held lanes' branches


def release_pass(worktree: str) -> int:
    """Fetch, then send the held lanes whose branch moved back to pending; the number released."""
    if not qr.needing_author() or not qr.fetch_or_log(worktree):
        return 0
    before = len(qr.needing_author())
    qr.release_moved(worktree)
    return before - len(qr.needing_author())


def release_loop(worktree: str, pause) -> None:
    """The release thread: a held lane is pending again within a minute of its push, not after the fast path's
    current land (2026-12-06: fridgie-borrow-regress stayed held behind a 35-minute optimistic quick tier)."""
    while True:
        try:
            release_pass(worktree)
            if qr.WAVE:  # a wave's batch holds the main loop for minutes: TTFC is timed here, within a minute of an install
                qr.ttfc_pass(worktree)
        except Exception as err:  # the thread must outlive one bad pass
            qr.log(f"NOTE release pass failed: {err!r}")
        pause(RELEASE_SECONDS)


def precheck_loop(worktree: str, steps, pause) -> None:
    """The prechecks' thread: one gated lane's check at a time (a fast lane does not hold it up); `pause` when idle."""
    while True:
        worked = 0
        try:
            with PRECHECK_BUSY:
                if qr.PRECHECK and not qr.HEAVY.is_set() and qr.fetch_or_log(worktree):
                    worked = precheck_one(worktree, steps)
        except Exception as err:
            qr.log(f"NOTE precheck pass failed: {err!r}")
        if not worked:
            pause(60.0)


def land(worktree: str, steps, entry, main: str) -> bool:
    """Take one fast lane to the trunk; True when it landed."""
    started = time.time()
    tip = qr.rev(worktree, entry.ref)
    if not tip:
        qr.log(f"NOTE {entry.lane}: origin/{entry.lane} not found; it stays pending")
        return False
    if is_ancestor(worktree, tip, qr.ORIGIN_TRUNK):
        merge = entry.landing_merge
        if merge and is_ancestor(worktree, merge, qr.ORIGIN_TRUNK):  # pushed by a runner stopped before recording it
            entry.move("landed", commit=merge[:9], merge=merge, path=entry.lane_path)
            qr.log(f"LANDED {entry.lane} at {merge[:9]} (pushed before a restart)")
            return False
        entry.move("landed", commit="already on master")
        qr.log(f"LANDED {entry.lane} (already on master)")
        return False
    lane_path, why = qr.classified(worktree, entry.lane, tip)
    if lane_path != entry.lane_path:  # the branch moved on since `add`, or its optimistic category was demoted
        qr.update_entry(entry.path, path=lane_path)
        qr.log(f"RECLASSIFIED {entry.lane} {lane_path} (tip {tip[:8]})" + (f": {' '.join(why)[:300]}" if lane_path == GATED else ""))
        return False
    for attempt in range(PUSH_ATTEMPTS):
        held = (prepare(worktree, steps, entry, tip, lane_path)
                or check(steps, worktree, entry, full=attempt == 0, optimistic=lane_path == OPTIMISTIC))
        if held:
            hold(worktree, entry, held, tip)
            return False
        with contextlib.suppress(FileNotFoundError):  # the merge, recorded before the push (qr.record_landing)
            qr.update_entry(entry.path, landing_merge=qr.rev(worktree, "HEAD"))
        with qr.push_lock():
            pushed = git(worktree, "push", "-q", "origin", f"HEAD:{qr.TRUNK}")
        if pushed.returncode == 0:
            break
        qr.fetch_or_log(worktree)
        if is_ancestor(worktree, qr.ORIGIN_TRUNK, "HEAD"):  # not a move: auth, a hook, a protection rule
            qr.log(f"RED fast push of {entry.lane} refused: {qr.last_lines(pushed.stderr, 2)}; it stays pending")
            return False
        qr.log(f"NOTE {entry.lane}: {qr.ORIGIN_TRUNK} moved during its checks; merged again")
    else:
        qr.log(f"NOTE {entry.lane}: {qr.ORIGIN_TRUNK} moved {PUSH_ATTEMPTS} times; it waits for the next pass")
        return False
    merge = qr.rev(worktree, "HEAD")
    entry.move("landed", commit=qr.short(worktree), merge=merge, path=lane_path)
    categories = f" categories={','.join(why)}" if lane_path == OPTIMISTIC else ""
    qr.log(f"LANDED {entry.lane} at {merge[:9]} ({lane_path}, {int(time.time() - started)} s){categories}")
    steps.kick_master_ci()
    qr.after_landing(main)
    return True


def prepare(worktree: str, steps, entry, tip: str, lane_path: str) -> tuple[str, str] | None:
    """HEAD := the lane merged onto origin/<trunk> (--no-ff), its fmt and regen drift folded into the merge commit;
    (kind, details) of a hold when that fails."""
    git(worktree, "reset", "-q", "--hard")
    git(worktree, "clean", "-q", "-fd")
    side = tip
    if needs_reapply(worktree, entry, tip):
        side = reapplied(worktree, entry, tip)
        if not side:
            return "CONFLICT", f"reapplying its reverted work (git revert {entry.revert[:9]}) on {qr.ORIGIN_TRUNK}"
    _, _, skipped = qr.merge_queue.merge_lanes(worktree, qr.ORIGIN_TRUNK, [side])
    if skipped:
        return "CONFLICT", f"with {qr.ORIGIN_TRUNK}: {', '.join(skipped[0][1])[:300]}{qr.resolve_task(entry.lane)}"
    merge = qr.rev(worktree, "HEAD")
    changed = git(worktree, "diff", "--name-only", qr.ORIGIN_TRUNK, "HEAD").stdout.split()
    ok, out = steps.fix_drift(changed)
    if not ok:
        return "FAST-RED", f"fmt/regen: {qr.failure_lines(out)}"
    if qr.rev(worktree, "HEAD") != merge:
        git(worktree, "reset", "-q", "--soft", merge)
    git(worktree, "commit", "-q", "--amend", "-m", f"Merge origin/{entry.lane} ({lane_path} lane)")
    return None


def check(steps, worktree: str, entry, full: bool, optimistic: bool = False, smoke: list[str] | None = None) -> tuple[str, str] | None:
    """preflight, and (`full`) the lane's tests, (`optimistic`) the affected quick tier and the `smoke` checks; (kind, details) of a hold
    when one is red by the lane's doing.  A red stage is settled by queue_policy like a batch of one: green when run
    again (FLAKE) or red on the trunk alone the same way (WAIVED) counts as green, so a red trunk holds no lane and
    never its own fix; an infrastructure failure the trunk shows too is (INFRA, details), never the lane's."""
    stages = [("preflight", steps.preflight)]
    if full:
        stages.append(("spot checks", lambda: steps.spot(qr.spot_tests(worktree, [entry]) + qr.tooling_unit_runs(worktree, [entry]))))
        if optimistic:
            stages.append(("quick tier", steps.quick))
        if smoke:
            stages.append(("smoke", lambda: steps.smoke(smoke, heavy=False)))
    for stage, run in stages:
        ok, out = run()
        if ok:
            continue

        def on_trunk(lanes, stage=stage, run=run):  # the whole stage on the trunk alone (a lane alone is never bisected)
            qr.log(f"PROBE {stage} on {qr.TRUNK} + nothing")
            git(worktree, "reset", "-q", "--hard", qr.ORIGIN_TRUNK)
            with steps.probe_logs():
                green, text = run()
            return not green, text

        action, red, _, _ = qr.settle_red(worktree, steps, [entry], stage, out, run, whole=on_trunk)
        if action == qr.Action.FLAKE:
            qr.log(f"FLAKE {entry.lane} {stage}: green when run again; continuing")
        elif action == qr.Action.WAIVE:
            qr.note_trunk_red(worktree, stage, red)
        elif action == qr.Action.REQUEUE:
            return INFRA, f"{stage}: {qr.failure_lines(out, 2)}"
        else:
            new = " ".join(sorted(red.new_items))[:200]
            return "FAST-RED", f"{stage}: {qr.failure_lines(out)} (green on {qr.ORIGIN_TRUNK} alone; the lane fails {new})"
    return None


def needs_reapply(worktree: str, entry, tip: str) -> bool:
    """Whether the lane's last fast landing was reverted on the trunk and nothing has reverted that revert yet."""
    if not entry.revert or not is_ancestor(worktree, entry.revert, qr.ORIGIN_TRUNK):
        return False
    marker = f"This reverts commit {entry.revert}"
    return not any(git(worktree, "log", "--format=%H", "--fixed-strings", f"--grep={marker}", f"{entry.revert}..{ref}").stdout.strip()
                   for ref in (tip, qr.ORIGIN_TRUNK))


def reapplied(worktree: str, entry, tip: str) -> str:
    """The lane's side with its reverted work back: the tip, the trunk merged in, the revert reverted; "" on a
    conflict."""
    git(worktree, "checkout", "-q", "--detach", tip)
    if git(worktree, "merge", "-q", "--no-edit", qr.ORIGIN_TRUNK).returncode != 0:
        git(worktree, "merge", "--abort")
        return ""
    if git(worktree, "revert", "--no-edit", entry.revert).returncode != 0:
        git(worktree, "revert", "--abort")
        return ""
    return qr.rev(worktree, "HEAD")


def check_master_ci(worktree: str, steps) -> None:
    """Log master-ci's newest verdict of each tier once (`TRUNK GREEN|RED|INFRA <sha> ...`, `TRUNK T2 ...`); a T1 RED
    that names a fast lane's merge as its culprit reverts that merge.  T2 is only logged."""
    for name, seen_file, act in (("latest", SEEN_VERDICT, act_on_verdict), ("latest-t2", SEEN_T2_VERDICT, log_t2_verdict)):
        try:
            with open(os.path.join(steps.master_ci_dir, name), encoding="utf-8") as f:
                line = f.read().strip()
        except OSError:
            continue
        seen = os.path.join(qr.queue_dir(), seen_file)
        with contextlib.suppress(OSError), open(seen, encoding="utf-8") as f:
            if f.read().strip() == line:
                continue
        words = line.split()
        if len(words) >= 2 and act(worktree, steps, words):
            with open(seen, "w", encoding="utf-8") as f:
                f.write(line + "\n")


def log_t2_verdict(worktree: str, steps, words: list[str]) -> bool:
    """T2's verdict (`<sha> GREEN|RED|INFRA <stages>`) is logged; a RED files one bug queue entry per failing stage
    (`t2-red-<stage>`, once: the dispatcher's fixer owns the stage until it is green).  No revert, no trunk-red change."""
    qr.log(f"TRUNK T2 {words[1]} {words[0][:9]} {' '.join(words[2:])}".rstrip())
    if words[1] == "RED":
        for stage in words[2:]:
            dispatch_t2_fixer(words[0], stage)
    return True


def dispatch_t2_fixer(sha: str, stage: str) -> str:
    """One bug queue entry for a T2 stage master-ci found red; its id, "" when the stage has one already."""
    bug = f"t2-red-{re.sub(r'[^A-Za-z0-9_.-]+', '-', stage)}"
    if not qr.append_bug({"id": bug, "area": "trunk: master-ci T2 RED", "severity": "red-trunk", "stages": stage,
                          "summary": f"master-ci T2 stage {stage} RED at {sha[:9]}. Fix forward on {qr.ORIGIN_TRUNK} "
                                     "and `./x queue add --priority` the fix (logs: ./x why master-ci).",
                          "repro": f"./ci.sh --only={stage}; ./x why master-ci"}):
        return ""
    qr.log(f"FIXER dispatched for T2 {stage} red at {sha[:9]} (bug queue {bug})")
    return bug


def act_on_verdict(worktree: str, steps, words: list[str]) -> bool:
    """Log one T1 verdict (`<sha> GREEN|RED <stages> [culprit <sha>]|INFRA <stages>`).  INFRA (a tier out of time
    twice) says nothing about the code: logged, nothing cleared or reverted.  A RED is a fixer's to fix, except a T1
    failure (REVERT_STAGES) naming a landed lane's merge: that merge is reverted.  False when the revert could not be
    pushed (the next pass tries again)."""
    sha, verdict = words[0], words[1]
    if verdict == "INFRA":
        qr.log(f"TRUNK INFRA {sha[:9]} {' '.join(words[2:])} (master-ci ran out of time: the machine, not the code)")
        return True
    if verdict != "RED":
        qr.log(f"TRUNK GREEN {sha[:9]}")
        qr.clear_trunk_red()
        return True
    culprit = words[words.index("culprit") + 1] if "culprit" in words[:-1] else ""
    stages = " ".join(words[2:words.index("culprit")] if culprit else words[2:])
    who = culprit_detail(steps, culprit)
    qr.log(f"TRUNK RED {sha[:9]} {stages} " + (f"culprit {culprit[:9]} {who or 'unknown'} (fixer)" if culprit else "no culprit (fixer)"))
    dispatch_trunk_fixer(worktree, sha, stages, culprit, who)
    if not culprit or not set(stages.split()) & set(REVERT_STAGES):
        return True
    return revert_culprit(worktree, steps, culprit, f"master-ci RED {stages} at {sha[:9]}")


def dispatch_trunk_fixer(worktree: str, sha: str, stages: str, culprit: str, who: str) -> str:
    """A master-ci RED is fixed forward: one bug queue entry per red trunk commit names the stages and the lane
    whose merge master-ci's bisect blamed, and the bug dispatcher starts its fixer.  Landings go on meanwhile.
    The entry's id, "" when it was there already."""
    if not is_commit(worktree, sha):
        qr.log(f"FIXER not dispatched: {sha[:9]} is not a commit of {worktree}")
        return ""
    entry = landed_by_merge(worktree, culprit) if culprit else None
    lane = entry.lane if entry else ""
    # one entry per (stage, lane): a culprit lane red in one stage on several masters is one bug
    stage = stages.split()[0] if stages.split() else "unknown"
    bug = f"mci-red-{re.sub(r'[^A-Za-z0-9_.-]+', '-', stage)}-{lane}" if lane else f"trunk-red-{sha[:9]}"
    blame = f"culprit merge {culprit[:9]} ({lane or who or 'not a lane'})" if culprit else "no culprit named"
    if not qr.append_bug({"id": bug, "area": "trunk: master-ci RED", "severity": "red-trunk", "lane": lane, "stages": stages,
                          "summary": f"master-ci RED at {sha[:9]}: {stages}; {blame}. Fix forward on {qr.ORIGIN_TRUNK} "
                                     "and `./x queue add --priority` the fix (logs: ./x why master-ci).",
                          "repro": f"./x why master-ci; git show {culprit or sha}"}):
        return ""
    qr.log(f"FIXER dispatched for the red trunk {sha[:9]} (bug queue {bug}; {blame})")
    return bug


def culprit_detail(steps, culprit: str) -> str:
    """`<lane-or-author> first <test>` from master-ci's `culprit` file when it names `culprit`, else ""."""
    with contextlib.suppress(OSError), open(os.path.join(steps.master_ci_dir, "culprit"), encoding="utf-8") as f:
        sha, _, rest = f.read().strip().partition(" ")
        if sha == culprit and rest:
            who, _, tail = rest.partition(" ")
            stage, _, test = tail.partition(" ")
            return f"{who} first {test or stage}"
    return ""


REVERT_STAGES = ("bootstrap", "charmc-build", "corpus")  # master-ci T1 (master_ci_verdict.py): a failure reverts the culprit's merge


def landed_by_merge(worktree: str, merge: str):
    """The landed lane (fast, or a batch's: the runner records its merge) whose merge commit is `merge` (a full or abbreviated sha), else None."""
    full = qr.rev(worktree, merge)
    for entry in qr.entries("landed"):
        with contextlib.suppress(OSError, ValueError), open(entry.path, encoding="utf-8") as f:
            if full and json.load(f).get("merge") == full:
                return entry
    return None


def revert_culprit(worktree: str, steps, culprit: str, why: str) -> bool:
    """Revert the landed lane whose merge master-ci named, on the trunk; the lane to needs-author.  A culprit that is
    not a lane's (a direct push, a merge not recorded) is the trunk's to fix: logged, nothing reverted.  False only when
    the revert could not be pushed."""
    entry = landed_by_merge(worktree, culprit)
    if entry is None:
        qr.log(f"NOTE master-ci culprit {culprit[:9]} is not a landed lane's merge: a fixer fixes {qr.ORIGIN_TRUNK}")
        return True
    if not is_ancestor(worktree, culprit, qr.ORIGIN_TRUNK):
        return True
    for _ in range(PUSH_ATTEMPTS):
        git(worktree, "reset", "-q", "--hard", qr.ORIGIN_TRUNK)
        if git(worktree, "revert", "-m", "1", "--no-edit", culprit).returncode != 0:
            git(worktree, "revert", "--abort")
            qr.log(f"NOTE {entry.lane}'s merge {culprit[:9]} does not revert cleanly: a fixer fixes {qr.ORIGIN_TRUNK}")
            return True
        git(worktree, "commit", "-q", "--amend", "-m",
            f"Revert {entry.lane_path or 'fast'} lane {entry.lane}: {why}\n\nThis reverts commit {qr.rev(worktree, culprit)}.")
        with qr.push_lock():
            pushed = git(worktree, "push", "-q", "origin", f"HEAD:{qr.TRUNK}")
        if pushed.returncode == 0:
            break
        qr.fetch_or_log(worktree)
    else:
        qr.log(f"NOTE the revert of {entry.lane} was not pushed ({qr.ORIGIN_TRUNK} kept moving); the next pass retries")
        return False
    revert = qr.rev(worktree, "HEAD")
    qr.log(f"REVERTED {entry.lane} {culprit[:9]} {why} (revert {revert[:9]})")
    qr.hold_for_author(entry, "REVERTED", f"{why} (revert {revert[:9]})", worktree, revert=revert)
    demote()
    steps.kick_master_ci()
    return True


def demote() -> None:
    """Log `DEMOTED <category>` for each optimistic category whose revert rate went over the limit (queue_stats):
    lane_class gates its lanes from the next classification on."""
    with open(os.path.join(qr.queue_dir(), "log"), encoding="utf-8") as f:
        lines = f.read().splitlines()
    for category, reverted in queue_stats.to_demote(lines):
        qr.log(f"DEMOTED {category} ({reverted} of its last {queue_stats.WINDOW} optimistic landings reverted): "
               f"its lanes are gated until ./x queue promote {category}")
