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
import ctypes
import fcntl
import os
import shutil
from typing import Iterator

COMPLETE = "COMPLETE"
# Marks a directory of entries as the toolchain store (static LLVM, LLVM-libc, libc++, aws-lc, the deps.toml
# trees): rebuilding one costs minutes to hours, so `./x cache gc` never enters a directory that holds this file.
TOOLCHAIN_MARKER = ".toolchain"
TOOLCHAIN_NOTE = ("Toolchain store of tools/cache_entry.py: static LLVM, LLVM-libc, libc++, aws-lc and the vendored\n"
                  "trees.  Rebuilding an entry takes up to two hours.  Do not delete entries by hand: `./x cache gc`\n"
                  "trims the build caches and never this directory; `./x cache gc --toolchain` removes only the\n"
                  "entries no checkout's recipe names.\n")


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


_AT_FDCWD = -100
_RENAME_EXCHANGE = 2


def _exchange(a: str, b: str) -> bool:
    """Atomically swaps the directories ``a`` and ``b`` (Linux renameat2 RENAME_EXCHANGE); False when the
    platform cannot, and nothing changed."""
    try:
        fn = ctypes.CDLL(None, use_errno=True).renameat2
    except (OSError, AttributeError):
        return False
    return fn(_AT_FDCWD, a.encode(), _AT_FDCWD, b.encode(), _RENAME_EXCHANGE) == 0


def mark_toolchain_store(store: str) -> None:
    """Writes ``TOOLCHAIN_MARKER`` into ``store`` (once)."""
    marker = os.path.join(store, TOOLCHAIN_MARKER)
    if not os.path.exists(marker):
        with open(marker, "w", encoding="utf-8") as f:
            f.write(TOOLCHAIN_NOTE)


def publish(stage: str, entry: str, replace: bool = False) -> str:
    """Renames ``stage`` to ``entry``.  A complete entry already there (another process won) is kept and
    ``stage`` is discarded, unless ``replace``; one that is there is replaced by ``swap_in``.  The directory of
    entries is marked as the toolchain store (``mark_toolchain_store``)."""
    mark_toolchain_store(os.path.dirname(entry))
    if os.path.isdir(entry) and is_complete(entry) and not replace:
        shutil.rmtree(stage, ignore_errors=True)
        return entry
    try:
        swap_in(stage, entry)
    except OSError:
        if os.path.isdir(entry) and is_complete(entry):  # a process that skipped the lock won
            shutil.rmtree(stage, ignore_errors=True)
        else:
            raise
    return entry


def swap_in(stage: str, dest: str) -> None:
    """Makes the directory ``stage`` the directory ``dest`` and removes what ``dest`` held.  A ``dest`` that is
    there is swapped out atomically (renameat2), so a reader never finds the name absent or half-written; without
    renameat2 it is moved aside, then the stage renamed in.  Raises OSError when another process made ``dest``
    between the two renames."""
    if os.path.isdir(dest) and not os.path.islink(dest) and _exchange(stage, dest):
        # A reader sees the old tree or the new one, never neither: the old one is now ``stage``.
        shutil.rmtree(stage, ignore_errors=True)
        return
    old = f"{dest}.old-{os.getpid()}"
    if os.path.lexists(dest):
        os.rename(dest, old)
    try:
        os.rename(stage, dest)
    finally:
        shutil.rmtree(old, ignore_errors=True)
