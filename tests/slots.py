"""A machine-wide job budget shared by every worktree: flock-based slots.

Every parallel compile/test job (tests/jobserver.py ``acquire``/``release``, the test shards) holds one slot, so
all ./ci.sh runs, ``run_tests.py`` runs and ``./x test`` runs of all worktrees together stay at about
``N`` jobs (default: the CPU count; 0 turns the budget off).  Slots are ``slotK`` files in
~/.cache/charmi-tmp/slots (next to tools/coord/charmc-slot's); a slot is taken with ``flock``, so a killed job
frees it.  The one variable is ``CHARMC_JOB_SLOTS=N`` (not CHARMI_*: tools/ratchet.py counts those).

Fair: waiters queue on one ``flock`` (``queue.lane``, FIFO in practice) and the head polls the slots, so a busy
machine starves nobody.  A process whose parent holds a slot for it (``CHARMC_JOB_SLOTS=0``, ``child_env``) takes
none.
"""

from __future__ import annotations

import contextlib
import fcntl
import os
import threading
import time
from collections.abc import Iterator

ENV = "CHARMC_JOB_SLOTS"
POLL_SECONDS = 0.05
QUEUE = "queue.lane"  # the flock waiters line up on
SLOT_DIR = os.path.expanduser("~/.cache/charmi-tmp/slots")  # tests patch it

_held: list[int] = []
_lock = threading.Lock()


def total() -> int:
    """The budget from ``CHARMC_JOB_SLOTS=N``: N defaults to the CPU count, 0 = no budget."""
    count = os.environ.get(ENV, "").strip()
    return int(count) if count.isdigit() else os.cpu_count() or 1


def enabled() -> bool:
    return total() > 0


def _open(name: str) -> int:
    os.makedirs(SLOT_DIR, exist_ok=True)
    return os.open(os.path.join(SLOT_DIR, name), os.O_RDWR | os.O_CREAT, 0o666)


def _try_take(numbers: list[int]) -> int | None:
    for k in numbers:
        fd = _open(f"slot{k}")
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
            return fd
        except BlockingIOError:
            os.close(fd)
    return None


def acquire() -> None:
    """Take a slot (wait, first come first served); no-op when the budget is off or held."""
    if not enabled():
        return
    numbers = list(range(total()))
    queue = _open(QUEUE)
    try:
        fcntl.flock(queue, fcntl.LOCK_EX)  # the head of the line polls; the rest wait here
        while True:
            fd = _try_take(numbers)
            if fd is not None:
                break
            time.sleep(POLL_SECONDS)
    finally:
        os.close(queue)
    with _lock:
        _held.append(fd)


def release() -> None:
    """Give a slot back (any: they are interchangeable)."""
    with _lock:
        fd = _held.pop() if _held else None
    if fd is not None:
        os.close(fd)


@contextlib.contextmanager
def hold() -> Iterator[None]:
    """One slot for the ``with`` body."""
    acquire()
    try:
        yield
    finally:
        release()


def child_env(env: dict[str, str]) -> dict[str, str]:
    """``env`` for a child process that runs under this process's slot: it takes none of its own."""
    return {**env, ENV: "0"}
