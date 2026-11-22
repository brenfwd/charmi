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

from xcli.common import ROOT, TEXT_WIDTH, dispatch, git, k_pattern, newest_mtime, pick_compiler, read_lines, shorten


FAILURE = re.compile(
    r"\bFAIL(ED|URE)?\b|\bERROR\b|\berror(\[|:)|\bpanic|Traceback|\bKilled\b|\bRED\b|Segmentation|"
    r"\bout of memory\b|AssertionError|\bmismatch\b|would reformat|rc=[1-9]|"
    r"^x test: (?:no |not a |-k needs |\S+ is ambiguous)"  # `x test` refusing a target (TestModuleError) runs nothing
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
        pat = k_pattern(args.k)
    except re.error as e:
        sys.exit(f"x q: bad -k pattern {args.k}: {e}")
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
    if code == 137:
        note = " (killed for memory: see ~/.local/state/charmi-rss-guard.log)"
    print(f"exit={code}{note} lines={len(lines)} log={log}")
    print_log_report(lines, code, log)
    return code


GATE_VERDICT = re.compile(r"^(VERIFY |GATE |PUSHED |BASE |HEAD |bootstrap: |bootstrap_corpus: )")
STAGE_ROW = re.compile(r"^  \S.*\s(PASS|FAIL|SKIP|WARN)\b")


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


def cmd_why(args: argparse.Namespace) -> int:
    """Why a gate failed: the verdict lines, the stages that did not pass, and the distinct failure lines."""
    lane = args.lane or re.sub(r"^charmi-", "", os.path.basename(os.getcwd()))
    log_dir = lane if os.path.isdir(lane) else os.path.join(
        os.environ.get("CHARMI_GATE_LOG_DIR") or os.path.expanduser("~/.cache/charmi-tmp"), lane)
    if not os.path.isdir(log_dir):
        sys.exit(f"x why: no gate logs in {log_dir} (pass a lane name or a log directory)")
    # The train runner keeps the logs of a red stage in red-SHA/ and those of each eviction probe in probe-N/: oldest
    # first, the original failure comes before the evidence of each eviction.
    found = [n for n in os.listdir(log_dir) if n.endswith((".out", ".log"))]
    for sub in (d for d in os.listdir(log_dir) if d.startswith(("red-", "probe-")) and os.path.isdir(os.path.join(log_dir, d))):
        found += [os.path.join(sub, n) for n in os.listdir(os.path.join(log_dir, sub)) if n.endswith((".out", ".log"))]
    names = sorted(found, key=lambda n: os.path.getmtime(os.path.join(log_dir, n)))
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


TRY_MODES = ("run", "check", "test", "build")


def unique_path(folder: str, stem: str, suffix: str) -> str:
    """`folder/stem.suffix`, or `stem-2`, `stem-3`, ... when that name is taken: two calls in the same second (an
    agent and its reviewer in one worktree) must not write each other's probe or log (2026-11-15)."""
    for n in range(1, 1000):
        path = os.path.join(folder, (stem if n == 1 else f"{stem}-{n}") + suffix)
        try:
            os.close(os.open(path, os.O_CREAT | os.O_EXCL | os.O_WRONLY, 0o644))
            return path
        except FileExistsError:
            continue
    raise SystemExit(f"x: no free name for {stem}{suffix} in {folder}")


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


def add_q(sub) -> None:
    q = sub.add_parser("q")
    q.add_argument("-t", type=int, default=None, metavar="SECONDS", help="stop a hung command")
    q.add_argument("--last", action="store_true", help="show the newest log (or its first line matching -k)")
    q.add_argument("-k", metavar="PATTERN", help="with --last: the block starting at the first matching line")
    q.add_argument("command", nargs=argparse.REMAINDER)
    q.set_defaults(run=cmd_q)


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
    tr.add_argument("flags", nargs=argparse.REMAINDER, help="after --: extra compiler flags")
    tr.set_defaults(run=cmd_try)


def validate(p: argparse.ArgumentParser, args: argparse.Namespace) -> None:
    if args.cmd == "try":
        args.flags = [f for f in args.flags if f != "--"]
        if args.mode not in TRY_MODES:  # `try FILE`: the first positional is the file
            if args.file is not None:
                p.error("try: mode is run, check, test or build")
            args.mode, args.file = "run", args.mode


ADDERS = {"q": add_q, "why": add_why, "st": add_st, "try": add_try, "fmt-try": add_fmt_try}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS, validate)
