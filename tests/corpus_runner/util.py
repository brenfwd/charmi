"""Small file and command-line helpers."""

from __future__ import annotations

import os
import shlex



def read_source(path: str) -> str:
    with open(path, "r", encoding="utf-8", newline="") as f:
        return f.read()


def read_file(path: str) -> str | None:
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return None


def command_line(argv: list[str]) -> str:
    return " ".join(shlex.quote(a) for a in argv)


SHARED_MEMORY = "/dev/shm"


def memory_folder() -> str | None:
    """A folder kept in memory, where a forced write costs nothing; None (the default TMPDIR) without one."""
    return SHARED_MEMORY if os.access(SHARED_MEMORY, os.W_OK) else None
