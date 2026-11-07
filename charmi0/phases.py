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
``cg_irbuild`` / ``cg_emit`` for codegen, ``stage_lower`` /
``stage_linearity`` / ``stage_borrow`` also for sema's checks of comptime
code (``check_comptime_code``, D-144), ``comptime`` for each top-level
evaluation, ``macros`` for each macro expansion, ``lex`` for
``--emit-tokens``.  Counters: ``std_parses``, and
per checker (``linearity``, ``borrow``, ``borrow_live``, ``ranges_live``)
``<checker>_visits`` (block transfers of the fixpoint, not counting the
reporting pass) and ``<checker>_blocks`` (the reachable blocks of every
function checked).  ``ENABLED`` is False otherwise and the timing functions return at once.

Reached stages (phase 8b, decisions D-484; docs/internals.md "charmc and the
differential harness") are tracked always, at a list append per ``begin``:
``REACHED`` lists each stage name begun (normalized: ``stage_sema`` is
``sema``; ``cli`` is begun by ``init``), first begin first, and
``current()`` the innermost open one, which ``Diagnostics`` records in each
``Diagnostic.stage``.  ``CHARMI0_PHASES_REACHED=<file>`` makes ``flush``
append one JSON line ``{"argv": [...], "reached": [...], "codes": [[code,
stage], ...]}`` -- the codes of the diagnostics rendered (``note_codes``),
in rendering order -- which tests/charmc/harness.py reads to decide whether
a case is eligible for a comparison with charmc.
"""

from __future__ import annotations

import json
import os
import time

ENABLED = False
PATH = ""
# Phase 8b (D-484): the reached stages and the rendered codes, kept always;
# written only when REACHED_PATH is set.
REACHED_PATH = ""
REACHED: list[str] = []
REACHED_SET: set[str] = set()
CODES: list[list[str]] = []
# Open stage names (normalized), innermost last; kept always.
NAMES: list[str] = []
BASE = 0  # 1 while `init`'s `cli` is the outermost open name
# Timers that are no stage of the pipeline (the check cache's store).
NOT_STAGES = ("check_store",)
ARGV: list[str] = []
TIMES: dict[str, float] = {}
COUNTERS: dict[str, int] = {}
# Open stages, innermost last: [name, process time it (re)started].
STACK: list[list] = []


def stage_name(name: str) -> str:
    """The reached-stage name of a timer name: ``stage_sema`` -> ``sema``."""
    if name.startswith("stage_"):
        return name[len("stage_"):]
    return name


def current() -> str:
    """The innermost open stage (``cli`` outside every other one, "" before
    ``init``)."""
    if len(NAMES) == 0:
        return ""
    return NAMES[len(NAMES) - 1]


def note_codes(items: list) -> None:
    """Record the codes of diagnostics being rendered, with their stages."""
    if REACHED_PATH == "":
        return
    for d in items:
        CODES.append([d.code, d.stage])


def init(argv: list[str]) -> None:
    """Read ``CHARMI0_PHASE_TIMES`` and ``CHARMI0_PHASES_REACHED`` (once per
    command); record ``imports``; begin ``cli``."""
    global ENABLED, PATH, ARGV, REACHED_PATH, BASE
    REACHED_PATH = os.environ.get("CHARMI0_PHASES_REACHED", "")
    REACHED.clear()
    REACHED_SET.clear()
    CODES.clear()
    NAMES.clear()
    ARGV = list(argv)
    path = os.environ.get("CHARMI0_PHASE_TIMES", "")
    reach("cli")
    NAMES.append("cli")
    BASE = 1
    if path == "":
        ENABLED = False
        return
    ENABLED = True
    PATH = path
    TIMES.clear()
    COUNTERS.clear()
    STACK.clear()
    TIMES["imports"] = time.process_time()


def reach(name: str) -> None:
    if name not in REACHED_SET:
        REACHED_SET.add(name)
        REACHED.append(name)


def begin(name: str) -> None:
    if name not in NOT_STAGES:
        n = stage_name(name)
        if n not in REACHED_SET:
            REACHED_SET.add(n)
            REACHED.append(n)
        NAMES.append(n)
    else:
        NAMES.append(current())
    if not ENABLED:
        return
    now = time.process_time()
    if len(STACK) > 0:
        top = STACK[len(STACK) - 1]
        TIMES[top[0]] = TIMES.get(top[0], 0.0) + (now - top[1])
    STACK.append([name, now])


def end() -> None:
    if len(NAMES) > BASE:
        NAMES.pop()  # `cli` stays open until `flush`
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
    """Append this command's lines (and stop recording)."""
    global ENABLED, REACHED_PATH
    if REACHED_PATH != "":
        rline = json.dumps({"argv": ARGV, "reached": REACHED, "codes": CODES})
        try:
            with open(REACHED_PATH, "a") as f:
                f.write(rline + "\n")
        except OSError:
            pass
        REACHED_PATH = ""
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
