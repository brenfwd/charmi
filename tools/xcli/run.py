"""./x st | try | fmt-try (and `q`, the core's: xcore.q): run commands with small output, branch state, small programs."""

from __future__ import annotations

import argparse
import os
import subprocess
import sys
import time

from trunk import ORIGIN_TRUNK
from xcli.common import ROOT, dispatch, git, newest_mtime, pick_compiler, read_lines, shorten
from xcore.text import unique_path


def cmd_st(args: argparse.Namespace) -> int:
    """One screen of branch state: what `git status`, `git log`, `date` and STATE.md would say."""
    top = git("rev-parse", "--show-toplevel") or ROOT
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
    state = os.path.join(top, "scratch", "STATE.md")
    on_trunk = f"origin/{git('rev-parse', '--abbrev-ref', 'HEAD', cwd=top)}" == ORIGIN_TRUNK
    if os.path.isfile(state) and not on_trunk:  # the main checkout's file is a stale hand-off, never a branch's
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


ADDERS = {"st": add_st, "try": add_try, "fmt-try": add_fmt_try}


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
