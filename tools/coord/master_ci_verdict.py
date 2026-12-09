"""master-ci's verdicts (tools/master_ci.sh), decided from the parts of a tier's run: what failed is RED, what ran out
of time is INFRA (the machine, not the code: 2026-11-28, master-ci's last three REDs were its own 4 h timeouts at
load 50-90), the rest GREEN.  Each finished stage's items go to the shared base-results cache (base_results.py),
which the landing queue reads instead of probing the trunk.

    master_ci_verdict.py judge SHA [--record] KIND:RC:LOG[:STAGE,...] ...   prints `<sha> GREEN|RED <stages>|INFRA <stages>`
    master_ci_verdict.py items SHA STAGE                                    the failing items base-results names

KIND is `build` (the HEAD build: charmc-build), `bootstrap` (`ci.sh --bootstrap`), `ci` (`ci.sh --only=STAGES`; its
table names the failing stages, its UNFINISHED banners the ones a timeout stopped) or `audit` (interp-audit).
"""

from __future__ import annotations

import argparse
import os
import re
import sys
from typing import NamedTuple

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
TOOLS_DIR = os.path.dirname(COORD_DIR)
ROOT = os.path.dirname(TOOLS_DIR)
sys.path.insert(0, COORD_DIR)
sys.path.insert(0, TOOLS_DIR)
import affected  # noqa: E402
import base_results  # noqa: E402
from queue_runner import bootstrap_failures  # noqa: E402

TIMEOUT = 124  # timeout(1)'s exit status: the run ran out of time
SIGKILLED = 137  # a memory kill (the kernel's OOM killer, or tools/coord/charmi-rss-guard)
# what a log says when a child of the part was SIGKILLed (the part's own exit status is then often just 1)
KILL_TEXT = re.compile(r"\b(Killed|SIGKILL)\b|signal 9\b|exit(?:ed)?(?: status| code)? (?:137|-9)\b|: -9 != 0\b")
OOM = "(oom)"  # suffix of a RED stage a memory kill failed twice: the machine, not a code culprit; never bisected
# Tier 1 reverts its culprit (fast_lane.REVERT_STAGES); tier 2 is logged.  T1 is what a broken trunk shows first:
# the HEAD build, the bootstrap fixpoint, the corpus.  T2 is everything else ci.sh runs.
T1_CI_STAGES = ("corpus",)
T2_CI_STAGES = tuple(s for s in affected.CI_STAGES if s not in T1_CI_STAGES)
TABLE_HEAD = "ci.sh stage"
UNFINISHED = re.compile(r"^==== ci\.sh: UNFINISHED (.+?) \(stopped", re.MULTILINE)


class Part(NamedTuple):
    kind: str  # build | bootstrap | ci | audit
    rc: int
    log: str  # the part's output
    stages: tuple[str, ...] = ()  # a ci part's --only stages


class Judgement(NamedTuple):
    red: tuple[str, ...]
    infra: tuple[str, ...]
    finished: dict  # stage -> its failing items ([] green, [WHOLE] failed naming none), for base-results

    def line(self, sha: str) -> str:
        if self.red:
            return f"{sha} RED {' '.join(self.red)}"
        if self.infra:
            return f"{sha} INFRA {' '.join(self.infra)}"
        return f"{sha} GREEN"


def oom_killed(kind: str, rc: int, log: str) -> bool:
    """A part that died by SIGKILL.  A ci part only counts when it says so by its exit status or has no table
    (a test that prints `Killed` is a failure); the others (bootstrap, build, audit) also by their log."""
    if rc == 0 or rc == TIMEOUT:
        return False
    if rc == SIGKILLED:
        return True
    if kind == "ci":
        return TABLE_HEAD not in log and bool(KILL_TEXT.search(log))
    return bool(KILL_TEXT.search(log))


def stage_labels() -> dict:
    with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
        return affected.stage_labels(f.read())


def stage_of(label: str, labels: dict) -> str:
    """The ci.sh stage of a table row's or a banner's label (as `affected.py --stage-of`)."""
    label = label.strip()
    stage = labels.get(label, label.replace(" ", "_"))
    return "charmc" if stage == "charmc_build" else stage


def table_rows(log: str) -> list[tuple[str, str]]:
    """(label, PASS|FAIL|...) of each row of ci.sh's table in `log`."""
    if TABLE_HEAD not in log:
        return []
    rows = []
    for line in log.split(TABLE_HEAD, 1)[1].splitlines()[1:]:
        m = re.match(r"^  (.+?) +(PASS|FAIL|SKIP)\b", line)
        if m:
            rows.append((m.group(1), m.group(2)))
    return rows


def judge_ci(part: Part, labels: dict) -> tuple[list[str], list[str], dict]:
    """(red, infra, finished) of one `ci.sh --only=STAGES` run."""
    rows = table_rows(part.log)
    failing = sorted({stage_of(label, labels) for label, result in rows if result == "FAIL"})
    stopped = sorted({stage_of(label, labels) for label in UNFINISHED.findall(part.log)} - set(failing))
    finished = {}
    for label, result in rows:
        stage = stage_of(label, labels)
        if stage not in stopped:
            finished[stage] = (bootstrap_failures(part.log) or [base_results.WHOLE]) if result == "FAIL" else []
    if part.rc == 0:
        return [], [], finished
    if part.rc == TIMEOUT:
        return failing, stopped or list(part.stages) or ["ci.sh"], finished
    if not rows:
        if oom_killed("ci", part.rc, part.log):
            return [s + OOM for s in part.stages or ("ci.sh",)], [], {}
        return [f"ci.sh(exit-{part.rc},no-table)"], [], {}
    if part.rc == SIGKILLED:
        return [s + OOM for s in failing or part.stages or ("ci.sh",)], stopped, finished
    return failing or [f"ci.sh(exit-{part.rc})"], stopped, finished


def judge(parts: list[Part]) -> Judgement:
    """The tier's verdict: RED names what failed; INFRA (only when nothing failed) what ran out of time."""
    labels = stage_labels()
    red: list[str] = []
    infra: list[str] = []
    finished: dict = {}
    for part in parts:
        if part.kind == "ci":
            r, i, f = judge_ci(part, labels)
            red += r
            infra += i
            for stage, items in f.items():  # a stage run as several shards: one failing shard fails it
                finished[stage] = finished.get(stage, []) + items
            continue
        stage = {"build": "charmc-build", "bootstrap": "bootstrap", "audit": "interp-audit"}[part.kind]
        if part.rc == TIMEOUT:
            infra.append(stage)
        elif part.rc != 0:
            red.append(stage + OOM if oom_killed(part.kind, part.rc, part.log) else stage)
            finished[stage] = (bootstrap_failures(part.log) if part.kind == "bootstrap" else []) or [base_results.WHOLE]
        else:
            finished[stage] = []
    for stage in infra:  # a shard of the stage ran out of time: its other shards' result is not the stage's
        if not any(stage == r for r in red):
            finished.pop(stage, None)
    return Judgement(tuple(dict.fromkeys(red)), tuple(dict.fromkeys(infra)), finished)


def record(sha: str, judgement: Judgement, directory: str | None = None) -> None:
    for stage, failing in judgement.finished.items():
        base_results.record(sha, stage, failing, whole=True, directory=directory)


def parse_part(spec: str) -> Part:
    kind, rc, log, *rest = spec.split(":", 3)
    try:
        with open(log, encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        text = ""
    return Part(kind, int(rc), text, tuple(s for s in (rest[0] if rest else "").split(",") if s))


TIMES_KEEP = 5  # the last passing runs a budget is sized from
BUDGET_FACTOR = 2  # a part may take this many times its median
BUDGET_CAP_FACTOR = 3  # but never more than this many times the default


def append_time(path: str, part: str, seconds: int) -> None:
    """Record a passing part's duration (`PART SECONDS` lines) for later budgets."""
    with open(path, "a") as f:
        f.write(f"{part} {seconds}\n")


def budget(path: str, part: str, default: int) -> int:
    """The part's timeout: BUDGET_FACTOR x the median of its last TIMES_KEEP passing runs, within [default, cap]
    (a short history never shrinks the budget below the default); the default with no history."""
    try:
        lines = open(path).read().splitlines()
    except OSError:
        return default
    times = [int(w[1]) for w in (ln.split() for ln in lines) if len(w) == 2 and w[0] == part and w[1].isdigit()]
    times = sorted(times[-TIMES_KEEP:])
    if not times:
        return default
    median = times[len(times) // 2]
    return max(default, min(BUDGET_FACTOR * median, BUDGET_CAP_FACTOR * default))


SCOPE_GIB = 8  # a shard's MemoryMax
BOOTSTRAP_PEAK_GIB = 5  # stage2's measured peak is 4.0-4.7 GB
PARALLEL_NEED_GIB = 2 * SCOPE_GIB + BOOTSTRAP_PEAK_GIB  # the bootstrap beside two shards


def run_serially(load: float, jobs: int, avail_gib: float = float("inf")) -> bool:
    """Bootstrap and the corpus run one after the other when the host is already busier than `jobs` workers, or
    lacks the memory for the bootstrap's peak beside the shards (stage2 was OOM-killed that way on c55ad5928)."""
    return load > jobs or avail_gib < PARALLEL_NEED_GIB


def is_oom_only(red: str) -> bool:
    """Every failed stage of a RED line's stage list is an `(oom)` one: no code culprit to bisect for."""
    stages = red.split()
    return bool(stages) and all(s.endswith(OOM) for s in stages)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    j = sub.add_parser("judge")
    j.add_argument("sha")
    j.add_argument("--record", action="store_true", help="write the finished stages to base-results")
    j.add_argument("parts", nargs="+", metavar="KIND:RC:LOG[:STAGES]")
    it = sub.add_parser("items")
    it.add_argument("sha")
    it.add_argument("stage")
    oq = sub.add_parser("oom-only", help="exit 0 when every stage of a RED line's STAGES is an (oom) one")
    oq.add_argument("stages")
    sub.add_parser("tiers", help="print `t1 STAGES` and `t2 STAGES`: the ci.sh stages of each tier")
    bd = sub.add_parser("budget", help="print the timeout in seconds for PART from the recorded times")
    bd.add_argument("times_file")
    bd.add_argument("part")
    bd.add_argument("default", type=int)
    tm = sub.add_parser("time", help="record a passing PART's SECONDS")
    tm.add_argument("times_file")
    tm.add_argument("part")
    tm.add_argument("seconds", type=int)
    sr = sub.add_parser("serial", help="exit 0 when LOAD is above JOBS (run the T1 parts one after the other)")
    sr.add_argument("load", type=float)
    sr.add_argument("jobs", type=int)
    sr.add_argument("avail_gib", type=float, nargs="?", default=float("inf"))
    oo = sub.add_parser("oom", help="exit 0 when KIND:RC:LOG died by SIGKILL (retry it once, alone)")
    oo.add_argument("part", metavar="KIND:RC:LOG")
    a = ap.parse_args(argv)
    if a.cmd == "budget":
        print(budget(a.times_file, a.part, a.default))
        return 0
    if a.cmd == "time":
        append_time(a.times_file, a.part, a.seconds)
        return 0
    if a.cmd == "serial":
        return 0 if run_serially(a.load, a.jobs, a.avail_gib) else 1
    if a.cmd == "oom-only":
        return 0 if is_oom_only(a.stages) else 1
    if a.cmd == "oom":
        part = parse_part(a.part)
        return 0 if oom_killed(part.kind, part.rc, part.log) else 1
    if a.cmd == "tiers":
        print("t1 " + ",".join(T1_CI_STAGES))
        print("t2 " + ",".join(T2_CI_STAGES))
        return 0
    if a.cmd == "items":
        entry = base_results.load(a.sha).get(a.stage, {})
        print("\n".join(i for i in entry.get("failing", []) if i != base_results.WHOLE))
        return 0
    judgement = judge([parse_part(p) for p in a.parts])
    if a.record:
        record(a.sha, judgement)
    print(judgement.line(a.sha))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
