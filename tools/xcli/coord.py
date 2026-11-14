"""Thin dispatch from ./x to the scripts under tools/coord, tools/doctor.py and tools/preflight.py (they do not move)."""

from __future__ import annotations

import os
import sys

from xcli.common import ROOT

SH = "sh"
PY = ["python3", "-I"]
COORD = os.path.join(ROOT, "tools", "coord")

# name -> (chdir to the repo root first, argv of the script before the user's arguments)
SCRIPTS = {
    "doctor": (False, [*PY, os.path.join(ROOT, "tools", "doctor.py")]),
    "decision": (False, [*PY, os.path.join(COORD, "decisions.py"), "--root", ROOT]),
    "rebase": (True, [SH, os.path.join(COORD, "rebase_auto.sh")]),
    "clean-wave": (False, [*PY, os.path.join(COORD, "clean_wave.py"), "--root", ROOT]),
    "gate": (True, [SH, os.path.join(COORD, "gate.sh")]),
    "land": (True, [SH, os.path.join(COORD, "gatepush.sh")]),
    "queue": (True, [*PY, os.path.join(COORD, "merge_queue.py"), "--root", ROOT]),
    "preflight": (True, [*PY, os.path.join(ROOT, "tools", "preflight.py")]),
    "regen": (True, [SH, os.path.join(COORD, "regen.sh")]),
    "seed-step": (True, [*PY, os.path.join(COORD, "seed_step.py"), "--root", ROOT]),
    "dev": (True, [SH, os.path.join(COORD, "devbuild.sh")]),
}


def run_command(argv: list[str]) -> int:
    """`./x run [--] <cmd...>`: run any command (the slice was entered by __main__)."""
    if argv and argv[0] == "--":
        argv = argv[1:]
    if not argv:
        print("usage: ./x run [--] <command...>", file=sys.stderr)
        return 2
    try:
        os.execvp(argv[0], argv)
    except FileNotFoundError:
        print(f"x: {argv[0]}: not found", file=sys.stderr)
        return 127
    except PermissionError:
        print(f"x: {argv[0]}: permission denied", file=sys.stderr)
        return 126


def main(cmd: str, argv: list[str]) -> int:
    if cmd == "run":
        return run_command(argv)
    chdir, prefix = SCRIPTS[cmd]
    if chdir:
        os.chdir(ROOT)
    os.execvp(prefix[0], [*prefix, *argv])
