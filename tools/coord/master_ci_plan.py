"""master-ci's scheduling (tools/master_ci.sh): which tier a run of a new trunk is, how the fast tier's stages are
sharded, whether the host has the memory for one more shard, and the one-screen summary `./x st` and
`./x queue list` print.

The fast tier runs on every landed wave: the stages its changes affect (tools/affected.py against the newest GREEN
ancestor) plus the corpus, each shard a capped scope started only while MemAvailable >= 8 GiB, under 25 minutes.
The full tier (the HEAD build, the bootstrap fixpoint and the corpus as T1; every other ci.sh stage as T2) runs on a
cadence: when no full run finished in MASTER_CI_FULL_EVERY seconds (2 h), or when the queue is idle and the newest
trunk has had no full run.

    master_ci_plan.py tier DIR SHA          prints `fast` or `full`
    master_ci_plan.py shards STAGE...       one `ci.sh --only` stage list per line (the corpus first, as `corpus@K/N` shards)
    master_ci_plan.py mem-ok [GIB]          exit 0 when MemAvailable >= GIB (default 8)
    master_ci_plan.py summary DIR           the tiers' newest verdicts, one line each
"""

from __future__ import annotations

import argparse
import contextlib
import glob
import os
import sys
import time

FULL_EVERY = int(os.environ.get("MASTER_CI_FULL_EVERY", "7200"))  # seconds between two full runs on a busy trunk
FULL_STAMP = "full.stamp"  # under the master-ci dir: the sha of the newest full run; its mtime is when it finished
MEM_GIB = 8  # one shard's scope is MemoryMax=8G: never start one with less available
# Stages the fast tier never runs (the full tier does): the performance budgets need an idle machine; the bootstrap
# stages are not `ci.sh --only` stages; the rest took 45-75 min each in T2 (df1cf650, 2026-12-07), past the 25 min.
FAST_EXCLUDED = ("performance", "bootstrap", "bootstrap_full", "charmc_build",
                 "cross", "examples", "lsp", "charmc", "game_server_load")
CORPUS_SHARDS = 4  # the corpus runs as this many `ci.sh --only=corpus --shard=K/N` shards, one 8G scope each (25 min target)
SHARD_STAGES = 3  # stages per non-corpus shard: one 8G scope each


def queue_idle(queue: str) -> bool:
    """No lane pending, batched or gating: the trunk will not move soon."""
    return not any(glob.glob(os.path.join(queue, d, "*.json")) for d in ("pending", "train", "gating"))


def read_first(path: str) -> str:
    with contextlib.suppress(OSError), open(path, encoding="utf-8") as f:
        return f.readline().strip()
    return ""


def tier(directory: str, sha: str, queue: str, now: float | None = None) -> str:
    """`full` when the cadence is due (no full run for FULL_EVERY seconds) or the queue is idle and SHA has had no
    full run; else `fast`."""
    stamp = os.path.join(directory, FULL_STAMP)
    try:
        age = (time.time() if now is None else now) - os.path.getmtime(stamp)
    except OSError:
        return "full"
    if age >= FULL_EVERY:
        return "full"
    return "full" if queue_idle(queue) and read_first(stamp) != sha else "fast"


def shards(stages: list[str]) -> list[list[str]]:
    """The fast tier's shards: the corpus as CORPUS_SHARDS shards (`corpus@K/N`) first, then the other affected
    stages SHARD_STAGES at a time."""
    rest = [s for s in dict.fromkeys(stages) if s not in FAST_EXCLUDED and s != "corpus"]
    corpus = [[f"corpus@{k}/{CORPUS_SHARDS}"] for k in range(1, CORPUS_SHARDS + 1)]
    return corpus + [rest[i:i + SHARD_STAGES] for i in range(0, len(rest), SHARD_STAGES)]


def mem_available_gib(meminfo: str = "/proc/meminfo") -> float:
    with open(meminfo, encoding="utf-8") as f:
        for line in f:
            if line.startswith("MemAvailable:"):
                return int(line.split()[1]) / (1024 * 1024)
    return 0.0


def summary(directory: str) -> list[str]:
    """`T1 (fast|full) <latest>`, `T2 <latest-t2>` and the newest full run's age: what `./x st` and the queue list show."""
    rows = []
    latest = read_first(os.path.join(directory, "latest"))
    if latest:
        kind = ""
        out = os.path.join(directory, latest.split()[0] + ".out")
        with contextlib.suppress(OSError), open(out, encoding="utf-8") as f:
            kind = next((line.split()[1] for line in f if line.startswith("tier: ")), "")
        rows.append(f"T1{' (' + kind + ')' if kind else ''} {latest}")
    t2 = read_first(os.path.join(directory, "latest-t2"))
    if t2:
        rows.append(f"T2 {t2}")
    stamp = os.path.join(directory, FULL_STAMP)
    if os.path.exists(stamp):
        rows.append(f"last full run {read_first(stamp)[:9]}, {int((time.time() - os.path.getmtime(stamp)) // 60)} min ago")
    return rows


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    t = sub.add_parser("tier")
    t.add_argument("dir")
    t.add_argument("sha")
    s = sub.add_parser("shards")
    s.add_argument("stages", nargs="*")
    m = sub.add_parser("mem-ok")
    m.add_argument("gib", nargs="?", type=float, default=MEM_GIB)
    su = sub.add_parser("summary")
    su.add_argument("dir")
    a = ap.parse_args(argv)
    if a.cmd == "tier":
        queue = os.environ.get("CHARMI_QUEUE_DIR") or os.path.expanduser("~/.local/share/charmi-coord/queue")
        print(tier(a.dir, a.sha, queue))
    elif a.cmd == "shards":
        for shard in shards(" ".join(a.stages).split()):
            print(",".join(shard))
    elif a.cmd == "mem-ok":
        return 0 if mem_available_gib() >= a.gib else 1
    else:
        print("\n".join(summary(a.dir)))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
