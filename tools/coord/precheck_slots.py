"""Slots for `./x queue add`'s prechecks: each runs in its own worktree so several add at once.

An add registers a file in `<queue dir>/prechecks/` (lane, priority, state, pid) and waits until it is first in line
(`--priority` adds before the rest, then oldest first), a slot is free (at most MAX_SLOTS) and MemAvailable is at least
SLOT_GIB above RESERVE_GIB (each precheck runs under an 8 G `charmi.slice` scope).  An add that would be the only one
running starts regardless, so a busy machine slows prechecks but never deadlocks them.  A dead pid's file is ignored.
The slot index names the worktree (`<root>/<index>`), kept between adds so build caches are reused.
`./x queue list` shows `describe()`.  Admission is under one flock; the files are not queue entries, so the TLA+ model
of the entry files (specs/tla/queue) is unchanged.
"""
from __future__ import annotations

import contextlib
import fcntl
import json
import os
import time
from collections.abc import Callable, Iterator

MAX_SLOTS = 4
SLOT_GIB = 8  # one precheck's charmi.slice scope
RESERVE_GIB = 8  # left for everything else on the machine
POLL_SECONDS = 15
WAITING, RUNNING = "waiting", "running"


class Slot:
    def __init__(self, lane: str, path: str, index: int = -1):
        self.lane, self.path, self.index = lane, path, index

    def update(self, **fields) -> None:
        """Rewrite this add's record (atomically: `describe` reads it from other processes)."""
        with open(self.path, encoding="utf-8") as f:
            data = json.load(f)
        data.update(fields)
        tmp = self.path + ".tmp"
        with open(tmp, "w", encoding="utf-8") as f:
            json.dump(data, f)
        os.replace(tmp, self.path)

    def stage(self, name: str) -> None:
        self.update(stage=name, stage_since=time.time())


def records(directory: str) -> list[dict]:
    """The live adds' records, oldest first (a record whose process is gone is dropped)."""
    found = []
    for name in sorted(os.listdir(directory)) if os.path.isdir(directory) else []:
        if not name.endswith(".json"):
            continue
        path = os.path.join(directory, name)
        try:
            with open(path, encoding="utf-8") as f:
                data = json.load(f)
            os.kill(data["pid"], 0)
        except PermissionError:  # alive, another user's
            pass
        except ProcessLookupError:
            with contextlib.suppress(OSError):
                os.remove(path)
            continue
        except (ValueError, KeyError):
            continue
        found.append(data)
    return sorted(found, key=lambda d: d["since"])


def _first_in_line(mine: dict, others: list[dict]) -> bool:
    waiting = [d for d in others if d["state"] == WAITING]
    return min(waiting, key=lambda d: (not d["priority"], d["since"]))["pid"] == mine["pid"]


def _try_admit(directory: str, slot: Slot, mem_gib: float) -> bool:
    with open(os.path.join(directory, ".admit.lock"), "a+", encoding="utf-8") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        live = records(directory)
        mine = next(d for d in live if d["pid"] == os.getpid() and d["lane"] == slot.lane)
        running = [d for d in live if d["state"] == RUNNING]
        taken = {d["index"] for d in running}
        free = [i for i in range(MAX_SLOTS) if i not in taken]
        if not free or not _first_in_line(mine, live):
            return False
        if running and mem_gib < RESERVE_GIB + SLOT_GIB:
            return False
        slot.index = free[0]
        slot.update(state=RUNNING, index=slot.index, stage="starting", stage_since=time.time())
        return True


@contextlib.contextmanager
def acquire(directory: str, lane: str, priority: bool, mem_gib: Callable[[], float],
            sleep: Callable[[float], None] = time.sleep, note: Callable[[str], None] = lambda _: None) -> Iterator[Slot]:
    """Wait for a slot (`note` is told why, once per change), yield it, free it afterwards."""
    os.makedirs(directory, exist_ok=True)
    safe = lane.replace("/", "_")
    slot = Slot(lane, os.path.join(directory, f"{os.getpid()}-{safe}.json"))
    with open(slot.path, "w", encoding="utf-8") as f:
        json.dump({"lane": lane, "pid": os.getpid(), "priority": priority, "since": time.time(), "state": WAITING,
                   "index": -1, "stage": "waiting", "stage_since": time.time()}, f)
    try:
        said = ""
        while not _try_admit(directory, slot, mem_gib()):
            ahead = [d["lane"] for d in records(directory) if d["lane"] != lane]
            why = f"waiting for a precheck slot ({describe(directory)})"
            if why != said and ahead:
                note(why)
                said = why
            sleep(POLL_SECONDS)
        yield slot
    finally:
        with contextlib.suppress(OSError):
            os.remove(slot.path)


def describe(directory: str, now: float | None = None) -> str:
    """`wasm-libc (tests, 34m), trunk-green-4 (waiting)`: "" when no add is checking."""
    now = time.time() if now is None else now
    parts = []
    for d in records(directory):
        what = d["stage"] if d["state"] == RUNNING else WAITING
        mins = int((now - d["stage_since"]) // 60)
        parts.append(f"{d['lane']} ({what}{f', {mins}m' if mins else ''}{', priority' if d['priority'] else ''})")
    return ", ".join(parts)
