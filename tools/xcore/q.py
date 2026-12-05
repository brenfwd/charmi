"""x q: run a command with its output in a log file and print only the exit status, the failure lines and the tail;
`q --last` re-reads the newest log.  A project tunes it (Api.configure_q): the failure patterns of its tools, how a
command line is run (Charmi: its own subcommands directly, anything else inside the memory-capped scope), notes
on exit codes.  `[q] dir` of config.toml is the log directory (default build/q) and `[q] env` names an environment
variable that overrides it."""

from __future__ import annotations

import argparse
import glob
import os
import re
import signal
import subprocess
import sys
import time
from collections.abc import Callable

import xcore
from xcore import text as T
from xcore.cli import dispatch
from xcore.text import TEXT_WIDTH, k_pattern, read_lines, setting, shorten, unique_path

FAILURE_WORDS = [
    r"\bFAIL(ED|URE)?\b", r"\bERROR\b", r"\berror(\[|:)", r"\bpanic", "Traceback", r"\bKilled\b", "Segmentation",
    r"\bout of memory\b", "AssertionError", r"rc=[1-9]",
]
FAILURE = re.compile("|".join(FAILURE_WORDS))


class Settings:
    """What a project changes about `q`: `runner(command) -> argv`, `notes` {exit code: text appended to the status line}."""

    def __init__(self):
        self.runner: Callable[[list[str]], list[str]] = list
        self.notes: dict[int, str] = {}


SETTINGS = Settings()


def configure(runner: Callable | None = None, notes: dict[int, str] | None = None,
              failure_patterns: tuple[str, ...] = ()) -> None:
    """Install a project's `q` settings (xcore.registry.Api.configure_q); `failure_patterns` are regexes that make a
    log line a failure line besides the core's."""
    global FAILURE
    if runner:
        SETTINGS.runner = runner
    SETTINGS.notes.update(notes or {})
    FAILURE = re.compile("|".join([*FAILURE_WORDS, *failure_patterns]))


Q_SMALL = 40
Q_FAILURE_LINES = 25
Q_TAIL = 12
Q_MATCHES = 30  # matching lines `q --last -k` lists before the first match's block
Q_BLOCK = 25
# Where the first failure of a test or build log starts: a unittest `ERROR:`/`FAIL:` header, a charmc diagnostic,
# or a Python traceback.
FAILURE_START = re.compile(r"^(?:ERROR|FAIL): |^\s*error(?:\[\w+\])?: |^Traceback ")
UNITTEST_HEADER = re.compile(r"^(?:ERROR|FAIL): ")
NESTED_HEADER = re.compile(r"^\s*(?:ERROR|FAIL): \w+ \(")  # a test run nested in another (a ci.sh stage)
BLOCK_END = re.compile(r"^={20,}$|^==== ci\.sh: ")  # a unittest separator or the next ci.sh stage
# A runner's closing line (bun/npm: `error: script "test:crosscheck" exited with code 1`) says only that a script
# failed: the failure is the output before it.  Passing lines (`✓ ...`) are left out of that context.
RUNNER_EXIT = re.compile(r'^error: script "[^"]*" exited with code \d+')
PASSING_LINE = re.compile(r"^\s*(?:✓|\$ )")


def print_failures(lines: list[str], limit: int, where: str, first_line: int = 1, skip: range = range(0)) -> None:
    """The distinct failure lines (numbers folded together), each with its line number (FIRST_LINE for lines[0]);
    the indices in SKIP (a block already printed) are left out."""
    seen: set[str] = set()
    for n, line in enumerate(lines, first_line):
        key = re.sub(r"\d+", "N", line)
        if not FAILURE.search(line) or key in seen or n - first_line in skip:
            continue
        seen.add(key)
        if len(seen) > limit:
            print(f"(more failure lines: grep -nE 'FAIL|error' {where})")
            return
        print(f"{n}\t{shorten(line)}")


def clip(line: str) -> str:
    """A line cut to the text width, keeping its indentation."""
    line = line.rstrip()
    return line if len(line) <= TEXT_WIDTH else line[: TEXT_WIDTH - 3] + "..."


def failure_block(lines: list[str], start: int, limit: int = Q_BLOCK) -> list[str]:
    """`lines[start:]` up to `limit` lines, ending early at a unittest `=====` separator (the next failure)."""
    block = [lines[start]]
    for line in lines[start + 1 : start + limit]:
        if BLOCK_END.match(line):
            break
        block.append(line)
    return block


def failure_starts(lines: list[str], count: int, nested: bool = False) -> list[int]:
    """Indices of the first COUNT distinct failure headers (numbers folded together): `ERROR:`/`FAIL:` lines, else
    `error[...]` lines and tracebacks (a real test failure beats a traceback a passing test printed)."""
    unittest_header = NESTED_HEADER if nested else UNITTEST_HEADER
    for header in (unittest_header, FAILURE_START):
        starts: list[int] = []
        seen: set[str] = set()
        for i, line in enumerate(lines):
            key = line if header is unittest_header else re.sub(r"\d+", "N", line)  # test names are unique
            if header.search(line) and key not in seen:
                seen.add(key)
                starts.append(i)
                if len(starts) == count:
                    break
        if starts:
            return starts
    return []


def print_failure_blocks(lines: list[str], count: int, limit: int = Q_BLOCK, label: str = "failure",
                         first_line: int = 1, nested: bool = False) -> None:
    """The block (header through the assertion message) of each of the first COUNT distinct failures."""
    for n in failure_starts(lines, count, nested):
        print(f"-- {label} (line {n + first_line})")
        print("\n".join(clip(row) for row in failure_block(lines, n, limit)))


def print_first_failure(lines: list[str]) -> None:
    """The block of the first failure: the traceback after the first `ERROR:`/`FAIL:`, or the first `error[...]`."""
    print_failure_blocks(lines, 1, label="first failure")


def print_log_report(lines: list[str], code: int, log: str) -> None:
    """What `x q` prints about a finished log: all of it when short, else failures, first failure and the tail."""
    if len(lines) <= Q_SMALL:
        print("\n".join(lines))
        return
    tail_from = len(lines) - Q_TAIL
    if code != 0:
        print_failures(lines[:tail_from], Q_FAILURE_LINES, log)
        print_first_failure(lines)
    print(f"-- last {Q_TAIL} lines")
    print("\n".join(shorten(line) for line in lines[tail_from:]))


def q_log_dir() -> str:
    """Logs go to the project root's `[q] dir` (build/q), whatever the working directory."""
    env = setting("q", "env", "")
    return (env and os.environ.get(env)) or os.path.join(T.ROOT, setting("q", "dir", "build/q"))


def cmd_q_last(args: argparse.Namespace) -> int:
    """The newest log (or the block of its first line matching -k) without running anything again."""
    logs = glob.glob(os.path.join(q_log_dir(), "*.log"))
    if not logs:
        print(f"no logs in {q_log_dir()}")
        return 1
    log = max(logs, key=os.path.getmtime)
    lines = read_lines(log)
    if lines and not lines[-1]:
        lines.pop()
    print(f"log={log} lines={len(lines)}")
    if not args.k:
        print_log_report(lines, 1, log)
        return 0
    try:
        pat = k_pattern(args.k)
    except re.error as e:
        sys.exit(f"x q: bad -k pattern {args.k}: {e}")
    hits = [n for n, line in enumerate(lines) if pat.search(line)]
    if not hits:
        print(f"no line matches {args.k}")
        return 1
    if len(hits) > 1:
        print(f"-- {len(hits)} matching lines")
        for n in hits[:Q_MATCHES]:
            print(f"{n + 1}: {shorten(lines[n])}")
        if len(hits) > Q_MATCHES:
            print(f"({len(hits) - Q_MATCHES} more)")
    print(f"-- first match (line {hits[0] + 1})")
    print("\n".join(clip(row) for row in failure_block(lines, hits[0])))
    return 0


def cmd_q(args: argparse.Namespace) -> int:
    if args.last:
        return cmd_q_last(args)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        sys.exit(f"usage: {xcore.PROG} q [-t SECONDS] <x-subcommand...> | {xcore.PROG} q -- <command...> | {xcore.PROG} q --last [-k PATTERN]")
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", " ".join(command[:3]))[:40].strip("-")
    argv = SETTINGS.runner(command)
    log_dir = q_log_dir()
    os.makedirs(log_dir, exist_ok=True)
    log = unique_path(log_dir, f"{time.strftime('%H%M%S', time.gmtime())}-{label}", ".log")
    note = ""
    with open(log, "wb") as out:
        # Its own process group, so that a hung command's children are stopped with it.
        proc = subprocess.Popen(argv, stdout=out, stderr=subprocess.STDOUT, stdin=subprocess.DEVNULL,
                                start_new_session=True)
        try:
            code = proc.wait(timeout=args.t)
        except subprocess.TimeoutExpired:
            os.killpg(proc.pid, signal.SIGKILL)
            proc.wait()
            code, note = 124, f" (stopped after {args.t}s: hung -- investigate, do not just raise the limit)"
    lines = read_lines(log)
    if lines and not lines[-1]:
        lines.pop()
    note = SETTINGS.notes.get(code, note)
    print(f"exit={code}{note} lines={len(lines)} log={log}")
    print_log_report(lines, code, log)
    return code


def add_q(sub) -> None:
    q = sub.add_parser("q")
    q.add_argument("-t", type=int, default=None, metavar="SECONDS", help="stop a hung command")
    q.add_argument("--last", action="store_true", help="show the newest log (or its first line matching -k)")
    q.add_argument("-k", metavar="PATTERN", help="with --last: the block starting at the first matching line")
    q.add_argument("command", nargs=argparse.REMAINDER)
    q.set_defaults(run=cmd_q)


ADDERS = {"q": add_q}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
