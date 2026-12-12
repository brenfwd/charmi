"""Thin dispatch from ./x to the scripts under tools/coord, tools/doctor.py and tools/preflight.py (they do not move)."""

from __future__ import annotations

import os
import sys

from xcli.common import ROOT, exec_or_report

SH = "sh"
PY = ["python3", "-I"]
COORD = os.path.join(ROOT, "tools", "coord")

class Script:
    """A coordination script: its argv before the user's arguments, and whether it runs from the repo root."""

    def __init__(self, argv: list[str], chdir_root: bool = False):
        self.argv = argv
        self.chdir_root = chdir_root


SCRIPTS = {
    "doctor": Script([*PY, os.path.join(ROOT, "tools", "doctor.py")]),
    "deps": Script([*PY, os.path.join(ROOT, "tools", "deps.py")]),
    "preflight": Script([*PY, os.path.join(ROOT, "tools", "preflight.py")], chdir_root=True),
    "ratchet": Script([*PY, os.path.join(ROOT, "tools", "ratchet.py")], chdir_root=True),
    "style-lint": Script([*PY, os.path.join(ROOT, "tools", "style_lint.py")], chdir_root=True),
    "lint": Script([*PY, os.path.join(ROOT, "tools", "lint.py")], chdir_root=True),
    "regen": Script([SH, os.path.join(COORD, "regen.sh")], chdir_root=True),
    "seed-step": Script([*PY, os.path.join(COORD, "seed_step.py"), "--root", ROOT], chdir_root=True),
    "golden": Script([*PY, os.path.join(ROOT, "tests", "charmc", "ir_golden.py")], chdir_root=True),
    "dev": Script([SH, os.path.join(COORD, "devbuild.sh")], chdir_root=True),
}


def run_command(argv: list[str]) -> int:
    """`./x run [--] <cmd...>`: run any command (the slice was entered by __main__)."""
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("usage: ./x run [--] <command...>", file=sys.stderr)
        return 2
    return exec_or_report(argv)


def main(cmd: str, argv: list[str]) -> int:
    if cmd == "run":
        return run_command(argv)
    script = SCRIPTS[cmd]
    if script.chdir_root:
        os.chdir(ROOT)
    return exec_or_report([*script.argv, *argv])
