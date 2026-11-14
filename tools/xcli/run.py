"""./x q | why | st | try: run commands with small output, gate verdicts, lane state, small programs."""

from __future__ import annotations

import argparse
import glob
import os
import re
import signal
import subprocess
import sys
import time

from xcli.common import ROOT, TEXT_WIDTH, dispatch, git, read_lines, shorten



FAILURE = re.compile(
    r"\bFAIL(ED|URE)?\b|\bERROR\b|\berror(\[|:)|\bpanic|Traceback|\bKilled\b|\bRED\b|Segmentation|"
    r"\bout of memory\b|AssertionError|\bmismatch\b|would reformat|rc=[1-9]"
)
Q_SMALL = 40
Q_FAILURE_LINES = 25
Q_TAIL = 12
Q_BLOCK = 25
WHY_BLOCKS = 2  # `./x why`: failure blocks printed per failed log
WHY_BLOCK_LINES = 20
# Where the first failure of a test or build log starts: a unittest `ERROR:`/`FAIL:` header, a charmc diagnostic,
# or a Python traceback.
FAILURE_START = re.compile(r"^(?:ERROR|FAIL): |^\s*error(?:\[\w+\])?: |^Traceback ")
UNITTEST_HEADER = re.compile(r"^(?:ERROR|FAIL): ")
BLOCK_END = re.compile(r"^={20,}$")


def print_failures(lines: list[str], limit: int, where: str) -> None:
    """The distinct failure lines (numbers folded together), each with its line number."""
    seen: set[str] = set()
    for n, line in enumerate(lines, 1):
        key = re.sub(r"\d+", "N", line)
        if not FAILURE.search(line) or key in seen:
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


def failure_starts(lines: list[str], count: int) -> list[int]:
    """Indices of the first COUNT distinct failure headers (numbers folded together): `ERROR:`/`FAIL:` lines, else
    `error[...]` lines and tracebacks (a real test failure beats a traceback a passing test printed)."""
    for header in (UNITTEST_HEADER, FAILURE_START):
        starts: list[int] = []
        seen: set[str] = set()
        for i, line in enumerate(lines):
            key = line if header is UNITTEST_HEADER else re.sub(r"\d+", "N", line)  # test names are unique
            if header.search(line) and key not in seen:
                seen.add(key)
                starts.append(i)
                if len(starts) == count:
                    break
        if starts:
            return starts
    return []


def print_failure_blocks(lines: list[str], count: int, limit: int = Q_BLOCK, label: str = "failure") -> None:
    """The block (header through the assertion message) of each of the first COUNT distinct failures."""
    for n in failure_starts(lines, count):
        print(f"-- {label} (line {n + 1})")
        print("\n".join(clip(row) for row in failure_block(lines, n, limit)))


def print_first_failure(lines: list[str]) -> None:
    """The block of the first failure: the traceback after the first `ERROR:`/`FAIL:`, or the first `error[...]`."""
    print_failure_blocks(lines, 1, label="first failure")


def print_log_report(lines: list[str], code: int, log: str) -> None:
    """What `./x q` prints about a finished log: all of it when short, else failures, first failure and the tail."""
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
    """Logs go to the repository root's build/q, whatever the working directory (`/build/` is ignored there)."""
    return os.environ.get("CHARMI_Q_DIR") or os.path.join(ROOT, "build", "q")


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
        pat = re.compile(args.k, re.IGNORECASE)
    except re.error as e:
        sys.exit(f"ctx: bad -k pattern {args.k}: {e}")
    for n, line in enumerate(lines):
        if pat.search(line):
            print(f"-- first match (line {n + 1})")
            print("\n".join(clip(row) for row in failure_block(lines, n)))
            return 0
    print(f"no line matches {args.k}")
    return 1


def cmd_q(args: argparse.Namespace) -> int:
    if args.last:
        return cmd_q_last(args)
    command = list(args.command)
    if command and command[0] == "--":
        command = command[1:]
    if not command:
        sys.exit("usage: ./x q [-t SECONDS] <x-subcommand...> | ./x q -- <command...> | ./x q --last [-k PATTERN]")
    label = re.sub(r"[^A-Za-z0-9_.-]+", "-", " ".join(command[:3]))[:40].strip("-")
    from xcli.__main__ import COMMANDS  # the build and coordination subcommands run as they are; the rest via `x run`

    x_commands = {c.name for c in COMMANDS if c.module in ("build", "coord") and c.name != "run"}
    argv = [os.path.join(ROOT, "x"), *command] if command[0] in x_commands else [os.path.join(ROOT, "x"), "run",
                                                                                 "--", *command]
    log_dir = q_log_dir()
    os.makedirs(log_dir, exist_ok=True)
    log = os.path.join(log_dir, f"{time.strftime('%H%M%S', time.gmtime())}-{label}.log")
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
    if code == 137:
        note = " (killed for memory: see ~/.local/state/charmi-rss-guard.log)"
    print(f"exit={code}{note} lines={len(lines)} log={log}")
    print_log_report(lines, code, log)
    return code


GATE_VERDICT = re.compile(r"^(VERIFY |GATE |PUSHED |BASE |HEAD |bootstrap: |bootstrap_corpus: )")
STAGE_ROW = re.compile(r"^  \S.*\s(PASS|FAIL|SKIP|WARN)\b")


def cmd_why(args: argparse.Namespace) -> int:
    """Why a gate failed: the verdict lines, the stages that did not pass, and the distinct failure lines."""
    lane = args.lane or re.sub(r"^charmi-", "", os.path.basename(os.getcwd()))
    log_dir = lane if os.path.isdir(lane) else os.path.join(
        os.environ.get("CHARMI_GATE_LOG_DIR") or os.path.expanduser("~/.cache/charmi-tmp"), lane)
    if not os.path.isdir(log_dir):
        sys.exit(f"ctx: no gate logs in {log_dir} (pass a lane name or a log directory)")
    names = sorted((n for n in os.listdir(log_dir) if n.endswith((".out", ".log"))),
                   key=lambda n: os.path.getmtime(os.path.join(log_dir, n)))
    print(f"== {log_dir} ({len(names)} logs, oldest first; only logs with a failure are shown)")
    last_verdict = ""
    for name in names:
        path = os.path.join(log_dir, name)
        lines = read_lines(path)
        verdict = [line for line in lines if GATE_VERDICT.match(line)]
        bad_rows = [line for line in lines if STAGE_ROW.match(line) and " PASS" not in line and " SKIP" not in line]
        gate_lines = [v for v in verdict if v.startswith(("VERIFY ", "GATE ", "PUSHED "))]
        if gate_lines:
            last_verdict = f"{name}: {gate_lines[-1]}"
        if not (bad_rows or any("=1" in v or "REFUSED" in v or "FAILED" in v for v in gate_lines)):
            continue
        print(f"-- {name} ({len(lines)} lines)")
        for line in gate_lines[-3:] + bad_rows:
            print(shorten(line))
        print_failures(lines, Q_FAILURE_LINES, path)
        print_failure_blocks(lines, WHY_BLOCKS, WHY_BLOCK_LINES)
    print(f"latest verdict: {last_verdict or 'none'}")
    return 0

def newest_mtime(folder: str) -> float:
    return max((os.path.getmtime(os.path.join(d, n)) for d, _, names in os.walk(folder) for n in names), default=0.0)


def cmd_st(args: argparse.Namespace) -> int:
    """One screen of lane state: what `git status`, `git log`, `date`, the gate logs and STATE.md would say."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    lane = re.sub(r"^charmi-", "", os.path.basename(top))
    print(f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}  {top}")
    counts = git("rev-list", "--left-right", "--count", "origin/master...HEAD", cwd=top).split()
    ahead_behind = f"{counts[1]} ahead, {counts[0]} behind origin/master (as last fetched)" if len(counts) == 2 else ""
    print(f"branch {git('rev-parse', '--abbrev-ref', 'HEAD', cwd=top)} @ {git('rev-parse', '--short', 'HEAD', cwd=top)}"
          f": {ahead_behind}")
    upstream = git("rev-list", "--count", "@{u}..HEAD", cwd=top)
    print(f"unpushed commits: {upstream if upstream else 'no upstream branch (git push -u origin HEAD)'}")
    for row in git("log", "--oneline", "-n", str(args.n), "origin/master..HEAD", cwd=top).splitlines():
        print(f"  {shorten(row)}")
    dirty = [r for r in git("status", "--porcelain", cwd=top).splitlines() if r]
    print(f"uncommitted: {len(dirty)} files" + ("" if dirty else " (clean)"))
    for row in dirty[:10]:
        print(f"  {row}")
    if len(dirty) > 10:
        print(f"  ({len(dirty) - 10} more)")
    dev = os.path.join(top, "build", "dev", "charmc")
    if os.path.isfile(dev):
        stale = newest_mtime(os.path.join(top, "charmc", "src")) > os.path.getmtime(dev)
        print("build/dev/charmc: " + ("older than charmc/src (./x dev to rebuild)" if stale else "up to date"))
    else:
        print("build/dev/charmc: not built (./x test uses the cached HEAD compiler)")
    log_dir = os.path.join(os.environ.get("CHARMI_GATE_LOG_DIR") or os.path.expanduser("~/.cache/charmi-tmp"), lane)
    verdict = ""
    if os.path.isdir(log_dir):
        outs = sorted((n for n in os.listdir(log_dir) if n.endswith(".out") or n == "gatepush.log"),
                      key=lambda n: os.path.getmtime(os.path.join(log_dir, n)))
        for name in outs:
            rows = [r for r in read_lines(os.path.join(log_dir, name)) if r.startswith(("VERIFY ", "GATE ", "PUSHED "))]
            if rows:
                verdict = f"{name}: {rows[-1]}"
    failed = "=1" in verdict or "REFUSED" in verdict
    print(f"last gate: {verdict or 'none'}" + (f"  (./x why {lane})" if failed else ""))
    latest = os.path.expanduser("~/.cache/charmi-tmp/master-ci/latest")
    if os.path.isfile(latest):
        print(f"master-ci: {shorten(read_lines(latest)[0])}")
    state = os.path.join(top, "scratch", "STATE.md")
    if os.path.isfile(state):
        print(f"scratch/STATE.md: {len(read_lines(state))} lines (read it before anything else)")
    return 0


TRY_OUTPUT = 60


def pick_compiler(top: str) -> tuple[str, bool]:
    """The compiler for a probe and whether it is older than charmc/src: $CHARMC, else an up-to-date
    build/dev/charmc, else the cached HEAD compiler (tests/compiler.py), else the newest cached one."""
    named = os.environ.get("CHARMC")
    if named and os.path.isfile(named):
        return named, False
    sources = newest_mtime(os.path.join(top, "charmc", "src"))
    dev = os.path.join(top, "build", "dev", "charmc")
    if os.path.isfile(dev) and os.path.getmtime(dev) >= sources:
        return dev, False
    head = subprocess.run([sys.executable, "-I", os.path.join(top, "tests", "compiler.py")], capture_output=True,
                          text=True, check=False).stdout.strip()
    if head and os.path.isfile(head):
        return head, False
    cached = glob.glob(os.path.expanduser("~/.cache/charmi-chain/wasm-head/*/charmc"))
    cached += [p for p in (dev, os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc")) if os.path.isfile(p)]
    if not cached:
        return "", False
    newest = max(cached, key=os.path.getmtime)
    return newest, os.path.getmtime(newest) < sources


TRY_MODES = ("run", "check", "test", "build")


def cmd_try(args: argparse.Namespace) -> int:
    """Compile and run (or check, or test) a small Charmi program from a file or stdin, capped and time-limited."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    out_dir = os.path.join(top, "build", "try")
    os.makedirs(out_dir, exist_ok=True)
    if args.file in (None, "-"):
        source = os.path.join(out_dir, f"t{time.strftime('%H%M%S', time.gmtime())}.charmi")
        with open(source, "w", encoding="utf-8") as f:
            f.write(sys.stdin.read())
    else:
        source = os.path.abspath(args.file)
    compiler, stale = pick_compiler(top)
    if not compiler:
        sys.exit("ctx: no compiler built: run ./x dev (or ./x test once, which builds HEAD's)")
    argv = [os.path.join(top, "x"), "run", "--", "timeout", str(args.t), compiler, args.mode, source,
            "--stdlib", os.path.join(top, "std"), *args.flags]
    done = subprocess.run(argv, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                          check=False, cwd=out_dir)
    lines = (done.stdout + done.stderr).rstrip("\n").split("\n")
    note = {124: " (stopped: ran longer than the limit)", 137: " (killed for memory)"}.get(done.returncode, "")
    shown = os.path.relpath(compiler, top) if compiler.startswith(top) else compiler.replace(os.path.expanduser("~"), "~")
    print(f"exit={done.returncode}{note} {args.mode} {os.path.relpath(source, top)} with {shown}"
          + (" (older than charmc/src: ./x dev for this tree's compiler)" if stale else ""))
    for line in lines[:TRY_OUTPUT]:
        print(line[:400])
    if len(lines) > TRY_OUTPUT:
        log = source + ".out"
        with open(log, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"({len(lines) - TRY_OUTPUT} more lines in {os.path.relpath(log, top)})")
    return done.returncode



def add_q(sub) -> None:
    q = sub.add_parser("q", help="run a command with its output in a log; print only the result and failures")
    q.add_argument("-t", type=int, default=None, metavar="SECONDS", help="stop a hung command")
    q.add_argument("--last", action="store_true", help="show the newest log (or its first line matching -k)")
    q.add_argument("-k", metavar="PATTERN", help="with --last: the block starting at the first matching line")
    q.add_argument("command", nargs=argparse.REMAINDER)
    q.set_defaults(run=cmd_q)


def add_why(sub) -> None:
    w = sub.add_parser("why", help="why a gate failed: verdict, failed stages and distinct failure lines")
    w.add_argument("lane", nargs="?", help="a lane name (~/.cache/charmi-tmp/LANE) or a log directory")
    w.set_defaults(run=cmd_why)


def add_st(sub) -> None:
    st = sub.add_parser("st", help="one screen of lane state: branch, commits, dirty files, compiler, last gate")
    st.add_argument("-n", type=int, default=8, help="commits to list")
    st.set_defaults(run=cmd_st)


def add_try(sub) -> None:
    tr = sub.add_parser("try", help="compile and run a small Charmi program from a file or stdin")
    tr.add_argument("mode", nargs="?", default="run", help="run (default), check, test or build; omit it for `try FILE`")
    tr.add_argument("file", nargs="?", help="a .charmi file; omitted or `-`: the program is read from stdin")
    tr.add_argument("-t", type=int, default=60, metavar="SECONDS")
    tr.add_argument("flags", nargs=argparse.REMAINDER, help="after --: extra compiler flags")
    tr.set_defaults(run=cmd_try)


def validate(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.cmd == "try":
        args.flags = [f for f in args.flags if f != "--"]
        if args.mode not in TRY_MODES:  # `try FILE`: the first positional is the file
            if args.file is not None:
                p.error("try: mode is run, check, test or build")
            args.mode, args.file = "run", args.mode


ADDERS = {"q": add_q, "why": add_why, "st": add_st, "try": add_try}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS, validate)
