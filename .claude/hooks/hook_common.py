"""Shared helpers of the Claude Code hooks in this directory (standard library only).

Hooks run as `python3 -I script.py`, which leaves the script's directory off sys.path: each hook starts with
`sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))` before `import hook_common`.
"""

from __future__ import annotations

import json
import os
import re
import subprocess
import sys
import time
from typing import IO

LEADING_CD = re.compile(r"^\s*cd\s+(\"[^\"]+\"|'[^']+'|[^\s;&|]+)\s*(?:&&|;)")
COMMAND_LIMIT = 300


def git(directory: str, *argv: str) -> tuple[int, str]:
    """(exit code, stripped stdout) of `git -C directory ARGV`; (1, "") when git cannot run or is slow."""
    try:
        done = subprocess.run(["git", "-C", directory, *argv], capture_output=True, text=True, timeout=5, check=False)
    except (OSError, subprocess.TimeoutExpired):
        return 1, ""
    return done.returncode, done.stdout.strip()


def base_directory(command: str, cwd: str) -> str:
    """Where the command's relative paths start: its leading `cd DIR &&`, else the session's directory."""
    m = LEADING_CD.match(command)
    if not m:
        return cwd
    target = os.path.expanduser(m.group(1).strip("'\""))
    return target if os.path.isabs(target) else os.path.join(cwd, target)


def log(path: str, kind: str, message: str, command: str) -> None:
    """Append `TIMESTAMP KIND first-line-of-message | 'command'` to the hook's log (never raises)."""
    try:
        os.makedirs(os.path.dirname(path), exist_ok=True)
        stamp = time.strftime("%Y-%m-%dT%H:%M:%SZ", time.gmtime())
        with open(path, "a", encoding="utf-8") as f:
            f.write(f"{stamp} {kind} {message.split(chr(10))[0]} | {command[:COMMAND_LIMIT]!r}\n")
    except OSError:
        pass


def read_payload(log_path: str, stream: IO[str] | None = None) -> dict | None:
    """The hook's JSON payload from stdin; None (after a MALFORMED log line) when it is not a JSON object.

    A hook that cannot read its payload fails open: the caller returns 0."""
    text = ""
    try:
        text = (stream or sys.stdin).read()
        payload = json.loads(text)
    except (ValueError, OSError) as err:
        log(log_path, "MALFORMED", f"unreadable hook payload: {err}", text)
        return None
    if not isinstance(payload, dict):
        log(log_path, "MALFORMED", "hook payload is not a JSON object", text)
        return None
    return payload
