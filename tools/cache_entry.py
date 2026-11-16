"""Atomic cache entries: every builder that writes under the vendored cache (``~/.cache/charmc/llvm-libc``)
builds into a staging directory next to the entry and renames it into place, so a reader sees the entry
absent or complete, never half-built or half-deleted.

    with cache_entry.exclusive(entry):          # one builder per entry (flock on <entry>.lock)
        if cache_entry.is_complete(entry): return entry
        stage = cache_entry.stage_dir(entry)    # <entry>.stage-<pid>, empty, same filesystem
        ... fill stage, COMPLETE last ...
        cache_entry.publish(stage, entry)       # os.rename; a complete entry that is already there wins
"""
from __future__ import annotations

import contextlib
import fcntl
import os
import shutil
from typing import Iterator

COMPLETE = "COMPLETE"


def is_complete(entry: str) -> bool:
    return os.path.isfile(os.path.join(entry, COMPLETE))


@contextlib.contextmanager
def exclusive(entry: str) -> Iterator[None]:
    """Holds the exclusive lock ``<entry>.lock`` (waiting for another builder of the entry)."""
    os.makedirs(os.path.dirname(entry), exist_ok=True)
    fd = os.open(entry + ".lock", os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX)
        yield
    finally:
        os.close(fd)


def stage_dir(entry: str) -> str:
    """A fresh empty staging directory beside ``entry`` (same filesystem, so ``publish`` is a rename)."""
    stage = f"{entry}.stage-{os.getpid()}"
    shutil.rmtree(stage, ignore_errors=True)
    os.makedirs(stage)
    return stage


def publish(stage: str, entry: str, replace: bool = False) -> str:
    """Renames ``stage`` to ``entry``.  A complete entry already there (another process won) is kept and
    ``stage`` is discarded, unless ``replace``; an incomplete leftover is moved aside, then removed."""
    if os.path.isdir(entry) and is_complete(entry) and not replace:
        shutil.rmtree(stage, ignore_errors=True)
        return entry
    old = f"{entry}.old-{os.getpid()}"
    if os.path.lexists(entry):
        os.rename(entry, old)
    try:
        os.rename(stage, entry)
    except OSError:
        if os.path.isdir(entry) and is_complete(entry):  # a process that skipped the lock won
            shutil.rmtree(stage, ignore_errors=True)
        else:
            raise
    shutil.rmtree(old, ignore_errors=True)
    return entry
