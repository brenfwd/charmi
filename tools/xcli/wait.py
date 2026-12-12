"""./x wait: the core `x wait` (tools/xcore/wait.py): a file has a line, a process has exited; inotify and pidfds, no
polling.

Run it in the background (the Bash tool's run_in_background) or under the Monitor tool: a foreground wait holds the
turn, and a Claude Code hook refuses it.
"""

from __future__ import annotations

from xcli.common import dispatch
from xcore import wait as core
from xcore.wait import FileCondition, PidCondition, Watcher, wait_for  # noqa: F401  (the tests use them from here)


def add_wait(sub) -> None:
    core.add_wait(sub, ())


ADDERS = {"wait": add_wait}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
