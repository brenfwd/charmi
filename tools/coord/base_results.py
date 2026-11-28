"""Per-item results of the trunk, one file per commit, shared by master-ci and the landing queue (two writers, one
cache): `<dir>/<trunk sha>.json` is {"stages": {stage: {"failing": [items], "passed": [items], "all": bool}}}.

`failing` names the items that failed on that commit ("*": the stage failed without naming any); `all` says the
whole stage ran, so an item it does not name as failing passed; `passed` lists the items a partial run (a queue
probe) saw pass.  master-ci (tools/master_ci.sh, via master_ci_verdict.py) records every stage it finished; the
queue's base probes (queue_runner.base_verdict) read the file first and record what they ran.  A timeout or a kill
is never recorded: it says nothing about the code.
"""

from __future__ import annotations

import contextlib
import fcntl
import json
import os

WHOLE = "*"  # `failing` entry for a stage that failed without naming an item
QUEUE_DIR = "~/.local/share/charmi-coord/queue"  # queue_runner.queue_dir(): base-results is a directory of it
KEEP = 200  # files kept (newest first)


def results_dir() -> str:
    return os.path.join(os.path.expanduser(os.environ.get("CHARMI_QUEUE_DIR") or QUEUE_DIR), "base-results")


def path_of(sha: str, directory: str | None = None) -> str:
    return os.path.join(directory or results_dir(), f"{sha}.json")


def load(sha: str, directory: str | None = None) -> dict:
    """The stages recorded for `sha` ({} when none)."""
    try:
        with open(path_of(sha, directory), encoding="utf-8") as f:
            return json.load(f).get("stages", {})
    except (OSError, ValueError):
        return {}


def lookup(stages: dict, stage: str, items) -> tuple[bool, frozenset] | None:
    """What the record says of `items` of `stage`: (red, the failing ones), or None when it does not know them all.
    A stage failed as a whole fails every item."""
    entry = stages.get(stage)
    if entry is None:
        return None
    items = frozenset(items)
    failing = frozenset(entry.get("failing", ()))
    if WHOLE in failing:
        return True, items
    if items & failing:
        return True, items & failing
    if entry.get("all") or items <= frozenset(entry.get("passed", ())):
        return False, frozenset()
    return None


def merged(old: dict | None, failing, checked, whole: bool) -> dict:
    """`old` (a stage's entry or None) updated with one run: `failing` items failed, `checked` ran (whole: all)."""
    failing, checked = set(failing), set(checked)
    if whole or old is None:
        old = {"failing": [], "passed": [], "all": False}
    keep_failing = set(old["failing"]) - checked  # items this run re-checked take its result
    passed = (set(old["passed"]) | checked) - failing
    return {"failing": sorted(keep_failing | failing), "passed": [] if whole else sorted(passed),
            "all": whole or old.get("all", False)}


def record(sha: str, stage: str, failing, checked=(), whole: bool = False, directory: str | None = None) -> None:
    """Merge one run of `stage` at `sha` into its file (locked: master-ci and the queue write concurrently)."""
    directory = directory or results_dir()
    os.makedirs(directory, exist_ok=True)
    with open(os.path.join(directory, ".lock"), "w", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        stages = load(sha, directory)
        stages[stage] = merged(stages.get(stage), failing, checked, whole)
        tmp = path_of(sha, directory) + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump({"stages": stages}, f, indent=1, sort_keys=True)
        os.replace(tmp, path_of(sha, directory))
        prune(directory)


def prune(directory: str) -> None:
    files = sorted((os.path.join(directory, n) for n in os.listdir(directory) if n.endswith(".json")),
                   key=os.path.getmtime, reverse=True)
    for old in files[KEEP:]:
        with contextlib.suppress(OSError):
            os.remove(old)
