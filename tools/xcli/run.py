"""./x why | st | try (and `q`, the core's: xcore.q): run commands with small output, gate verdicts, lane state, small programs."""

from __future__ import annotations

import argparse
import os
import re
import subprocess
import sys
import time

from trunk import ORIGIN_TRUNK
from xcli.common import ROOT, dispatch, git, k_pattern, newest_mtime, pick_compiler, read_lines, shorten
from xcore.q import (  # noqa: F401  (the log-report engine of `x q`, also behind `why`)
    FAILURE_START, NESTED_HEADER, PASSING_LINE, Q_FAILURE_LINES, RUNNER_EXIT, clip, failure_block, failure_starts, print_failure_blocks, print_failures,
)
from xcore.text import unique_path


WHY_BLOCKS = 2  # `./x why`: failure blocks printed per failed log
WHY_BLOCK_LINES = 20
GATE_VERDICT = re.compile(r"^(VERIFY |GATE |PUSHED |BASE |HEAD |bootstrap: |bootstrap_corpus: )")
STAGE_ROW = re.compile(r"^  \S.*\s(PASS|FAIL|SKIP|WARN)\b")
# the bootstrap report's own failure lines (`stage2: FAIL (...)`, `bootstrap: FAIL (...)`), unindented
BOOTSTRAP_FAIL = re.compile(r"^(bootstrap|bootstrap_corpus|stage\d): FAIL\b")


STAGE_HEADER = re.compile(r"^==== ci\.sh: (.+) \((\d+) s, exit (\d+)\) ====$")
STAGE_RESULT = re.compile(r"^  (\S.*?)\s+(PASS|FAIL|SKIP|WARN)\b")
STAGE_SUMMARY = re.compile(r"^ci\.sh stage ")
STAGE_OTHER_FAILURES = 8  # distinct failure lines printed after a stage's first failure block
STAGE_DUMP_LINES = 200  # `./x why --stage`: lines printed of one stage


class Stage:
    """One `==== ci.sh: NAME (N s, exit K) ====` section of a gate log; `first`/`last` are 1-based line numbers."""

    def __init__(self, name: str, first: int, last: int, code: int) -> None:
        self.name, self.first, self.last, self.code = name, first, last, code

    def lines(self, lines: list[str]) -> list[str]:
        return lines[self.first - 1 : self.last]

    def span(self) -> str:
        return f"lines {self.first}-{self.last}"


def split_stages(lines: list[str]) -> list[Stage]:
    """The stage sections of a ci.sh log: from each header to the line before the next (the last runs to the end)."""
    heads = [(i, m) for i, line in enumerate(lines) if (m := STAGE_HEADER.match(line))]
    end = next((i for i, line in enumerate(lines) if STAGE_SUMMARY.match(line)), len(lines))  # the result table
    return [Stage(m.group(1), i + 1, heads[k + 1][0] if k + 1 < len(heads) else end, int(m.group(3)))
            for k, (i, m) in enumerate(heads)]


def failed_stages(lines: list[str], stages: list[Stage]) -> list[Stage]:
    """The stages whose summary row is not PASS/SKIP; without a summary, those whose header says a non-zero exit."""
    rows = {m.group(1): m.group(2) for line in lines if (m := STAGE_RESULT.match(line))}
    return [s for s in stages if s.code != 0 or rows.get(s.name) in ("FAIL", "WARN")]


def first_failure_key(rows: list[str]) -> str | None:
    """The first failure's header line with numbers folded, or None when the section has no failure header."""
    starts = failure_starts(rows, 1, nested=True)
    return re.sub(r"\d+", "N", rows[starts[0]]) if starts else None


def print_stage_failures(lines: list[str], stages: list[Stage], path: str) -> None:
    """Per failed stage: its first failure block and its other distinct failure lines.  A first error that opens
    several stages is printed once, with the stages it also opened."""
    sections = [s.lines(lines) for s in stages]
    keys = [first_failure_key(rows) for rows in sections]
    owner: dict[str, int] = {}  # folded first error -> index of the first stage it opened
    also: dict[int, list[str]] = {}  # owner index -> names of the later stages with the same first error
    for i, key in enumerate(keys):
        if key is not None and owner.setdefault(key, i) != i:
            also.setdefault(owner[key], []).append(stages[i].name)
    for i, (s, rows, key) in enumerate(zip(stages, sections, keys)):
        print(f"-- {s.name} ({s.span()})")
        printed = range(0)  # the rows of the block printed below
        if key is not None and owner[key] != i:
            print(f"first failure: the same as in {stages[owner[key]].name}")
        elif key is not None:
            printed = print_block_at(rows, failure_starts(rows, 1, nested=True)[0], s.first, "first failure")
            if i in also:
                print(f"also the first error of: {', '.join(also[i])}")
        print_failures(rows, STAGE_OTHER_FAILURES, path, s.first, printed)


def print_block_at(rows: list[str], start: int, first_line: int, label: str) -> range:
    """Print the failure block starting at rows[start]; the indices of the rows it covers.  For a runner's closing
    line, the block is the output before it (RUNNER_EXIT)."""
    if RUNNER_EXIT.match(rows[start]):
        context = [i for i in range(start) if rows[i].strip() and not PASSING_LINE.match(rows[i])][-WHY_BLOCK_LINES:]
        print(f"-- {label} (line {start + first_line}: {clip(rows[start])}); the output before it:")
        print("\n".join(clip(rows[i]) for i in context))
        return range(context[0] if context else start, start + 1)
    block = failure_block(rows, start, WHY_BLOCK_LINES)
    print(f"-- {label} (line {start + first_line})")
    print("\n".join(clip(row) for row in block))
    return range(start, start + len(block))


def match_blocks(lines: list[str], pattern: re.Pattern, first_line: int = 1) -> bool:
    """Print every failure block (unittest header or compiler diagnostic) whose text matches PATTERN; whether any."""
    found = False
    for n, line in enumerate(lines):
        if (NESTED_HEADER.search(line) or FAILURE_START.search(line)) and any(
                pattern.search(row) for row in failure_block(lines, n, WHY_BLOCK_LINES)):
            print_block_at(lines, n, first_line, "match")
            found = True
    return found


def dump_stage(s: Stage, lines: list[str]) -> None:
    """The first STAGE_DUMP_LINES lines of a stage."""
    rows = s.lines(lines)
    print(f"-- {s.name} ({s.span()})")
    print("\n".join(clip(row) for row in rows[:STAGE_DUMP_LINES]))
    if len(rows) > STAGE_DUMP_LINES:
        print(f"(... {len(rows) - STAGE_DUMP_LINES} more lines: {s.first + STAGE_DUMP_LINES}-{s.last})")


def print_stage_selection(lines: list[str], stages: list[Stage], args: argparse.Namespace) -> None:
    """`--stage NAME` (a substring of the stage name): the stage's lines, or with -k its matching blocks; `-k` alone
    searches the whole log."""
    try:
        pat = k_pattern(args.k) if args.k else None
    except re.error as e:
        sys.exit(f"x why: bad -k pattern {args.k}: {e}")
    if not args.stage:
        if not match_blocks(lines, pat):
            print(f"(no failure block matches {args.k})")
        return
    picked = [s for s in stages if args.stage.lower() in s.name.lower()]
    if not picked:
        print(f"(no stage name contains {args.stage})")
    for s in picked:
        if pat is None:
            dump_stage(s, lines)
        elif not match_blocks(s.lines(lines), pat, s.first):
            print(f"-- {s.name}: no failure block matches {args.k}")


FAST_RUN_SECONDS = 1800  # a fast lane's run (preflight, spot checks) ends at its event; its logs are at most this old
HELD_EVENT = re.compile(r"^(\S+) (?:NEEDS-AUTHOR|RED|REVERTED) (\S+) ")


def lane_event(lane: str) -> tuple[float, str] | None:
    """(UTC seconds, line) of the lane's latest NEEDS-AUTHOR/RED event in the queue log, or None."""
    import calendar  # lazy: `./x st` loads this module and must not pull in datetime

    queue = os.environ.get("CHARMI_QUEUE_DIR") or os.path.expanduser("~/.local/share/charmi-coord/queue")
    log = os.path.join(queue, "log")
    import calendar  # lazy: `./x st` must not import it (tests/unit/test_xcli_startup.py)
    found = None
    for line in read_lines(log) if os.path.isfile(log) else []:
        m = HELD_EVENT.match(line)
        if m and m.group(2) == lane:
            found = (calendar.timegm(time.strptime(m.group(1), "%Y-%m-%dT%H:%M:%SZ")), line)
    return found


def latest_master_ci(log_dir: str) -> str:
    """The commit of master-ci's newest verdict (`latest`: `<sha> GREEN|RED ...`), "" when there is none."""
    path = os.path.join(log_dir, "latest")
    words = read_lines(path)[0].split() if os.path.isfile(path) and read_lines(path) else []
    return words[0] if words else ""


def cmd_why(args: argparse.Namespace) -> int:
    """Why a gate failed: the verdict lines, the stages that did not pass, and the distinct failure lines."""
    lane = args.lane or re.sub(r"^charmi-", "", os.path.basename(os.getcwd()))
    base = os.environ.get("CHARMI_GATE_LOG_DIR") or os.path.expanduser("~/.cache/charmi-tmp")
    own = lane if os.path.isdir(lane) else os.path.join(base, lane)
    # The fast lane's logs (preflight, spot checks, quick tier of the lane checked last) are one shared directory
    # `queue-fast`: `why queue` shows them with the batch's, a lane without gate logs of its own gets them.
    fast = os.path.join(base, "queue-fast")
    # The shared logs belong to whichever lane ran last: a lane gets only those written during its own run, which
    # ended at its latest event (shown first); with no such logs the event line is the answer.
    event = None if lane == "queue" else lane_event(lane)
    if event:
        print(f"event: {shorten(event[1])}")
    log_dirs = [d for d in (own, fast) if os.path.isdir(d) and (d == own or lane == "queue" or event)]
    if not log_dirs and event:
        return 0
    if not log_dirs:
        sys.exit(f"x why: no gate logs in {own} (pass a lane name or a log directory)")
    # The train runner keeps the logs of a red stage in red-SHA/ and those of each eviction probe in probe-N/: oldest
    # first, the original failure comes before the evidence of each eviction.
    found: list[tuple[str, str]] = []  # (shown name, path)
    for log_dir in log_dirs:
        shown = "queue-fast/" if log_dir == fast else ""
        subs = [""] + [d for d in os.listdir(log_dir)
                       if d.startswith(("red-", "probe-")) and os.path.isdir(os.path.join(log_dir, d))]
        for sub in subs:
            folder = os.path.join(log_dir, sub)
            found += [(shown + os.path.join(sub, n), os.path.join(folder, n))
                      for n in os.listdir(folder) if n.endswith((".out", ".log"))]
    if event and own != fast:
        ends = event[0]
        found = [f for f in found if not f[0].startswith("queue-fast/")
                 or ends - FAST_RUN_SECONDS <= os.path.getmtime(f[1]) <= ends + 60]
    # master-ci keeps every run's logs as <sha>.*: only the run its `latest` verdict names (an older run's stale stage
    # table read as the current RED, 2026-12-07).
    latest = latest_master_ci(own) if lane == "master-ci" else ""
    if latest:
        print(f"latest: {latest[:9]} {read_lines(os.path.join(own, 'latest'))[0].partition(' ')[2]}")
        found = [f for f in found if os.path.basename(f[1]).startswith(latest)]
    found.sort(key=lambda f: os.path.getmtime(f[1]))
    log_dir = " + ".join(log_dirs)
    print(f"== {log_dir} ({len(found)} logs, oldest first; only logs with a failure are shown)")
    last_verdict = ""
    for name, path in found:
        lines = read_lines(path)
        verdict = [line for line in lines if GATE_VERDICT.match(line)]
        bad_rows = [line for line in lines if STAGE_ROW.match(line) and " PASS" not in line and " SKIP" not in line]
        bad_rows += [line for line in lines if BOOTSTRAP_FAIL.match(line)]
        gate_lines = [v for v in verdict if v.startswith(("VERIFY ", "GATE ", "PUSHED "))]
        if gate_lines:
            last_verdict = f"{name}: {gate_lines[-1]}"
        if not (bad_rows or any("=1" in v or "REFUSED" in v or "FAILED" in v for v in gate_lines)):
            continue
        print(f"-- {name} ({len(lines)} lines)")
        for line in gate_lines[-3:] + bad_rows:
            print(shorten(line))
        stages = split_stages(lines)
        if args.stage or args.k:
            print_stage_selection(lines, stages, args)
        elif stages and failed_stages(lines, stages):
            print_stage_failures(lines, failed_stages(lines, stages), path)
        else:
            print_failures(lines, Q_FAILURE_LINES, path)
            print_failure_blocks(lines, WHY_BLOCKS, WHY_BLOCK_LINES)
    print(f"latest verdict: {last_verdict or 'none'}")
    return 0


def _read_first(path: str) -> str:
    try:
        with open(path, encoding="utf-8") as f:
            return f.readline().strip()
    except OSError:
        return ""


def master_ci_summary(directory: str) -> list[str]:
    """`T1 (fast|full) <latest>`, `T2 <latest-t2>` and the newest full run age (without importing coord)."""
    rows = []
    latest = _read_first(os.path.join(directory, "latest"))
    if latest:
        kind = ""
        try:
            with open(os.path.join(directory, latest.split()[0] + ".out"), encoding="utf-8") as f:
                kind = next((line.split()[1] for line in f if line.startswith("tier: ")), "")
        except OSError:
            pass
        rows.append(f"T1{' (' + kind + ')' if kind else ''} {latest}")
    t2 = _read_first(os.path.join(directory, "latest-t2"))
    if t2:
        rows.append(f"T2 {t2}")
    stamp = os.path.join(directory, "full.stamp")
    if os.path.exists(stamp):
        rows.append(f"last full run {_read_first(stamp)[:9]}, {int((time.time() - os.path.getmtime(stamp)) // 60)} min ago")
    return rows


def cmd_st(args: argparse.Namespace) -> int:
    """One screen of lane state: what `git status`, `git log`, `date`, the gate logs and STATE.md would say."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    lane = re.sub(r"^charmi-", "", os.path.basename(top))
    print(f"{time.strftime('%Y-%m-%d %H:%M UTC', time.gmtime())}  {top}")
    counts = git("rev-list", "--left-right", "--count", f"{ORIGIN_TRUNK}...HEAD", cwd=top).split()
    ahead_behind = f"{counts[1]} ahead, {counts[0]} behind {ORIGIN_TRUNK} (as last fetched)" if len(counts) == 2 else ""
    print(f"branch {git('rev-parse', '--abbrev-ref', 'HEAD', cwd=top)} @ {git('rev-parse', '--short', 'HEAD', cwd=top)}"
          f": {ahead_behind}")
    upstream = git("rev-list", "--count", "@{u}..HEAD", cwd=top)
    print(f"unpushed commits: {upstream if upstream else 'no upstream branch (git push -u origin HEAD)'}")
    for row in git("log", "--oneline", "-n", str(args.n), f"{ORIGIN_TRUNK}..HEAD", cwd=top).splitlines():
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
    for row in master_ci_summary(os.path.expanduser("~/.cache/charmi-tmp/master-ci")):
        print(f"master-ci {shorten(row)}")
    state = os.path.join(top, "scratch", "STATE.md")
    on_trunk = f"origin/{git('rev-parse', '--abbrev-ref', 'HEAD', cwd=top)}" == ORIGIN_TRUNK
    if os.path.isfile(state) and not on_trunk:  # the main checkout's file is a stale hand-off, never a lane's
        print(f"scratch/STATE.md: {len(read_lines(state))} lines (read it before anything else)")
    return 0


TRY_OUTPUT = 60


NO_TESTS = "no tests found"  # the summary line of a `test` run over a program without test blocks
TRY_MODES = ("run", "check", "test", "build")


def try_tail(args: argparse.Namespace) -> list[str]:
    """What follows the source file on the compiler's command line: after `--`, the program's arguments for `run`
    (the compiler's own `-- ARGS`), compiler flags for the other modes."""
    import shlex  # lazy: `./x st` must not import it (test_xcli_startup)

    after = shlex.split(args.after)
    return ["--", *after] if args.mode == "run" and after else after


def cmd_try(args: argparse.Namespace) -> int:
    """Compile and run (or check, or test) a small Charmi program from a file or stdin, capped and time-limited."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    out_dir = os.path.join(top, "build", "try")
    os.makedirs(out_dir, exist_ok=True)
    if args.file in (None, "-"):
        source = unique_path(out_dir, f"t{time.strftime('%H%M%S', time.gmtime())}", ".charmi")
        with open(source, "w", encoding="utf-8") as f:
            f.write(sys.stdin.read())
    else:
        source = os.path.abspath(args.file)
    compiler, stale = pick_compiler(top)
    if not compiler:
        sys.exit("x try: no compiler built: run ./x dev (or ./x test once, which builds HEAD's)")
    argv = [os.path.join(top, "x"), "run", "--", "timeout", str(args.t), compiler, args.mode, source,
            "--stdlib", os.path.join(top, "std"), *try_tail(args)]
    done = subprocess.run(argv, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                          check=False, cwd=out_dir)
    lines = (done.stdout + done.stderr).rstrip("\n").split("\n")
    note = {124: " (stopped: ran longer than the limit)", 137: " (killed for memory)"}.get(done.returncode, "")
    code = done.returncode
    if args.mode == "test" and code == 0 and NO_TESTS in done.stdout + done.stderr:
        code = 1  # a program given to `try test` that has no tests proves nothing (an empty stdin, a typo'd file)
        note = " (error: the program has no tests)"
    shown = os.path.relpath(compiler, top) if compiler.startswith(top) else compiler.replace(os.path.expanduser("~"), "~")
    print(f"exit={code}{note} {args.mode} {os.path.relpath(source, top)} with {shown}"
          + (" (older than charmc/src: ./x dev for this tree's compiler)" if stale else ""))
    for line in lines[:TRY_OUTPUT]:
        print(line[:400])
    if len(lines) > TRY_OUTPUT:
        log = source + ".out"
        with open(log, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"({len(lines) - TRY_OUTPUT} more lines in {os.path.relpath(log, top)})")
    return code


def cmd_fmt_try(args: argparse.Namespace) -> int:
    """Run an ad-hoc fmt plugin (stdin, or --rules FILE) over PATHS: `charmc fmt --rule F --check` (writes with
    --rewrite).  The rule source is kept under build/fmt-try/ so it can be moved into tools/fmt/ when it is right."""
    top = git("rev-parse", "--show-toplevel") or ROOT
    out_dir = os.path.join(top, "build", "fmt-try")
    os.makedirs(out_dir, exist_ok=True)
    if args.rules:
        rules = os.path.abspath(args.rules)
    else:
        if sys.stdin.isatty():
            sys.exit("x fmt-try: write the rules on stdin (`./x fmt-try PATHS <<'EOF' ... EOF`) or pass --rules FILE")
        rules = unique_path(out_dir, f"r{time.strftime('%H%M%S', time.gmtime())}", ".charmi")
        with open(rules, "w", encoding="utf-8") as f:
            f.write(sys.stdin.read())
    compiler, stale = pick_compiler(top)
    if not compiler:
        sys.exit("x fmt-try: no compiler built: run ./x dev (or ./x test once, which builds HEAD's)")
    argv = [os.path.join(top, "x"), "run", "--", "timeout", str(args.t), compiler, "fmt", "--rule", rules,
            *([] if args.rewrite else ["--check"]), *args.paths]
    done = subprocess.run(argv, capture_output=True, text=True, errors="replace", stdin=subprocess.DEVNULL,
                          check=False)
    lines = (done.stderr + done.stdout).rstrip("\n").split("\n")
    mode = "rewrite" if args.rewrite else "check"
    print(f"exit={done.returncode} fmt-try {mode} {os.path.relpath(rules, top)}"
          + (" (older than charmc/src: ./x dev for this tree's compiler)" if stale else ""))
    for line in lines[:TRY_OUTPUT]:
        print(line[:400])
    if len(lines) > TRY_OUTPUT:
        log = os.path.join(out_dir, os.path.basename(rules) + ".out")
        with open(log, "w", encoding="utf-8") as f:
            f.write("\n".join(lines) + "\n")
        print(f"({len(lines) - TRY_OUTPUT} more lines in {os.path.relpath(log, top)})")
    return done.returncode


def add_fmt_try(sub) -> None:
    ft = sub.add_parser("fmt-try")
    ft.add_argument("--rewrite", action="store_true", help="apply the rewrites (default: show them as a diff)")
    ft.add_argument("--rules", metavar="FILE", help="the plugin (default: read from stdin)")
    ft.add_argument("-t", type=int, default=60, metavar="SECONDS")
    ft.add_argument("paths", nargs="+", help="files or directories to run the rules over")
    ft.set_defaults(run=cmd_fmt_try)


def add_why(sub) -> None:
    w = sub.add_parser("why")
    w.add_argument("lane", nargs="?", help="a lane name (~/.cache/charmi-tmp/LANE) or a log directory")
    w.add_argument("--stage", help="everything in the stage whose name contains this text")
    w.add_argument("-k", metavar="PATTERN", help="only the failure blocks whose text matches (case-insensitive)")
    w.set_defaults(run=cmd_why)


def add_st(sub) -> None:
    st = sub.add_parser("st")
    st.add_argument("-n", type=int, default=8, help="commits to list")
    st.set_defaults(run=cmd_st)


def add_try(sub) -> None:
    tr = sub.add_parser("try")
    tr.add_argument("mode", nargs="?", default="run", help="run (default), check, test or build; omit it for `try FILE`")
    tr.add_argument("file", nargs="?", help="a .charmi file; omitted or `-`: the program is read from stdin")
    tr.add_argument("-t", type=int, default=60, metavar="SECONDS")
    tr.add_argument("--after", default="", help=argparse.SUPPRESS)  # set by main: the words after `--`, joined
    tr.set_defaults(run=cmd_try)


def validate(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.cmd == "try":
        if args.mode not in TRY_MODES:  # `try FILE`: the first positional is the file
            if args.file is not None:
                p.error("try: mode is run, check, test or build")
            args.mode, args.file = "run", args.mode


ADDERS = {"why": add_why, "st": add_st, "try": add_try, "fmt-try": add_fmt_try}


def split_after_dashes(argv: list[str]) -> list[str]:
    """`try run FILE -- a b`: the words after the first `--` become `--after='a b'` (kept apart from the
    positionals, which argparse would mix with them): program arguments for `run`, compiler flags otherwise."""
    if "--" not in argv:
        return argv
    import shlex  # lazy, as in try_tail

    at = argv.index("--")
    return [f"--after={shlex.join(argv[at + 1:])}", *argv[:at]]


def main(cmd: str, argv: list[str]) -> int:
    if cmd == "try":
        argv = split_after_dashes(argv)
    return dispatch(cmd, argv, ADDERS, validate)
