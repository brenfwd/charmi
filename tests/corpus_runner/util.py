"""Small file and command-line helpers."""

from __future__ import annotations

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
