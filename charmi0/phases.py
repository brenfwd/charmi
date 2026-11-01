"""Per-process stage timings and dataflow counters (phase 5i, decisions
D-282; docs/internals.md "Driver").

Off unless ``CHARMI0_PHASE_TIMES=<file>`` is set when ``charmi0``'s
command line starts (``init``, the only place the variable is read).  Then
every stage's ``time.process_time()`` is accumulated *exclusively* (a stage
nested in another -- the parse of an imported module inside ``resolve`` --
pauses its parent), the checkers add their counters, and ``flush`` appends
one JSON line to the file when the command ends::

    {"argv": [...], "stages": {"imports": s, "parse_user": s, ...},
     "counters": {"std_parses": n, "linearity_visits": n, ...}}

Stage names: ``imports`` (the CPU time before the command line is parsed:
the interpreter and the module imports), ``parse_user``, ``parse_std``,
``stage_<stage>`` for the driver's other stages (``driver.run_stage``),
``cg_irbuild`` / ``cg_emit`` for codegen.  Counters: ``std_parses``, and
per checker (``linearity``, ``borrow``, ``borrow_live``, ``ranges_live``)
``<checker>_visits`` (block transfers of the fixpoint, not counting the
reporting pass) and ``<checker>_blocks`` (the reachable blocks of every
function checked).  ``ENABLED`` is False otherwise and every function
returns at once.
"""

from __future__ import annotations

import json
import os
import time

ENABLED = False
PATH = ""
ARGV: list[str] = []
TIMES: dict[str, float] = {}
COUNTERS: dict[str, int] = {}
# Open stages, innermost last: [name, process time it (re)started].
STACK: list[list] = []


def init(argv: list[str]) -> None:
    """Read ``CHARMI0_PHASE_TIMES`` (once per command); record ``imports``."""
    global ENABLED, PATH, ARGV
    path = os.environ.get("CHARMI0_PHASE_TIMES", "")
    if path == "":
        ENABLED = False
        return
    ENABLED = True
    PATH = path
    ARGV = list(argv)
    TIMES.clear()
    COUNTERS.clear()
    STACK.clear()
    TIMES["imports"] = time.process_time()


def begin(name: str) -> None:
    if not ENABLED:
        return
    now = time.process_time()
    if len(STACK) > 0:
        top = STACK[len(STACK) - 1]
        TIMES[top[0]] = TIMES.get(top[0], 0.0) + (now - top[1])
    STACK.append([name, now])


def end() -> None:
    if not ENABLED or len(STACK) == 0:
        return
    now = time.process_time()
    top = STACK.pop()
    TIMES[top[0]] = TIMES.get(top[0], 0.0) + (now - top[1])
    if len(STACK) > 0:
        STACK[len(STACK) - 1][1] = now


def count(name: str, n: int) -> None:
    if not ENABLED:
        return
    COUNTERS[name] = COUNTERS.get(name, 0) + n


def flush() -> None:
    """Append this command's line (and stop recording)."""
    global ENABLED
    if not ENABLED:
        return
    while len(STACK) > 0:
        end()
    ENABLED = False
    line = json.dumps({"argv": ARGV, "stages": TIMES, "counters": COUNTERS}, sort_keys=True)
    try:
        with open(PATH, "a") as f:
            f.write(line + "\n")
    except OSError:
        pass
