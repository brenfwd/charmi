"""./x py: a Python script with checked edit, search and language-server helpers, run as one transaction (D-3180).

Files are written only when the script ends without an exception; then one line per file `path +A -B`.  An exception
prints one line (script line and message), exits 1 and writes nothing.  The helpers are in xcli.pyprelude."""

from __future__ import annotations

import difflib
import os
import sys
import time

from xcli import edit, pyprelude
from xcli.common import ROOT

PRINT_LINES = 60
DIFF_LINES = 120
EXAMPLE = '''  ./x py -c <<'EOF'
  sub("charmc/src/sema/calls.charmi", "check_args(ck, call)", "check_args(ck, call, site)")
  insert_after_decl("charmc/src/sema/calls.charmi", "check_args", NEW_HELPER_TEXT)
  rename("charmc/src/sema/types.charmi", 2114, "is_integer", "is_int")
  EOF'''


class Output:
    """`print` for scripts: the first PRINT_LINES lines to stdout, the rest to a build/q log."""

    def __init__(self):
        self.count = 0
        self.log = None
        self.log_path = ""

    def print(self, *args, sep: str = " ", end: str = "\n", **_) -> None:
        for line in (sep.join(str(a) for a in args) + end).removesuffix("\n").split("\n"):
            self.count += 1
            if self.count <= PRINT_LINES:
                print(line)
                continue
            if self.log is None:
                folder = os.path.join(ROOT, "build", "q")
                os.makedirs(folder, exist_ok=True)
                self.log_path = os.path.join(folder, time.strftime("%Y%m%dT%H%M%S") + f"-py-{os.getpid()}.log")
                self.log = open(self.log_path, "w", encoding="utf-8")
            self.log.write(line + "\n")

    def finish(self) -> None:
        if self.log:
            self.log.close()
            print(f"({self.count - PRINT_LINES} more lines in {os.path.relpath(self.log_path, ROOT)})")


def error_line(name: str, source: str, e: BaseException) -> str:
    """`x py: NAME line N: <that line>: message`, the line being the innermost script frame of the traceback."""
    row = e.lineno if isinstance(e, SyntaxError) else None
    tb = e.__traceback__
    while tb is not None:
        if tb.tb_frame.f_code.co_filename == name:
            row = tb.tb_lineno
        tb = tb.tb_next
    text = source.splitlines()[row - 1].strip()[:100] if row and row <= len(source.splitlines()) else ""
    message = " ".join(str(e).split()) or type(e).__name__
    if not isinstance(e, edit.EditError):
        message = f"{type(e).__name__}: {message}"
    where = f"{name} line {row}" if row else name
    return f"x py: {where}: {text}: {message} -- nothing written" if text else f"x py: {where}: {message} -- nothing written"


def line_counts(old: str | None, new: str) -> tuple[int, int]:
    """(lines added, lines removed), after trimming the common head and tail so big files stay cheap."""
    a, b = (old or "").splitlines(), new.splitlines()
    head = 0
    while head < min(len(a), len(b)) and a[head] == b[head]:
        head += 1
    tail = 0
    while tail < min(len(a), len(b)) - head and a[-1 - tail] == b[-1 - tail]:
        tail += 1
    a, b = a[head:len(a) - tail], b[head:len(b) - tail]
    added = removed = 0
    for tag, i1, i2, j1, j2 in difflib.SequenceMatcher(None, a, b, autojunk=False).get_opcodes():
        removed += i2 - i1 if tag != "equal" else 0
        added += j2 - j1 if tag != "equal" else 0
    return added, removed


def summary_lines(changes: dict[str, str]) -> list[str]:
    rows = []
    for path, text in sorted(changes.items()):
        added, removed = line_counts(pyprelude.SESSION.original.get(path), text)
        rows.append(f"{pyprelude.display(path)} +{added} -{removed}")
    return rows


def diff_lines(changes: dict[str, str]) -> list[str]:
    out = []
    for path, text in sorted(changes.items()):
        old = pyprelude.SESSION.original.get(path) or ""
        rel = pyprelude.display(path)
        out += difflib.unified_diff(old.splitlines(), text.splitlines(), f"a/{rel}", f"b/{rel}", n=2, lineterm="")
    return out


def execute(source: str, name: str, args: list[str], out: Output) -> BaseException | None:
    """Run the script against the fresh session; the exception that ended it, if any."""
    pyprelude.SESSION.print = out.print
    glob = pyprelude.namespace() | {"__name__": "__main__", "ARGS": args, "print": out.print}
    try:
        exec(compile(source, name, "exec"), glob)
    except (Exception, SystemExit) as e:
        return e
    return None


def run_script(source: str, name: str, args: list[str], dry: bool, check: bool) -> int:
    os.chdir(ROOT)
    session = pyprelude.begin()
    out = Output()
    failure = None
    try:
        failure = execute(source, name, args, out)
        changes = pyprelude.changed()
        if failure is None and not dry:
            edit.commit(changes)
    except Exception as e:  # the commit itself failed (an unwritable path, text that is not UTF-8)
        failure = e
    finally:
        session.close()
        out.finish()
    if failure is not None:
        print(error_line(name, source, failure))
        return 1
    if dry:
        print("\n".join(diff_lines(changes)[:DIFF_LINES]) or "(no changes)")
        print("\n".join(summary_lines(changes)))
        print("(dry run: nothing written)")
        return 0
    print("\n".join(summary_lines(changes)))
    if check and changes:
        from xcli import lsp

        targets = [os.path.relpath(p, pyprelude.ROOT) for p in changes if p.endswith(".charmi") and os.path.exists(p)]
        return lsp.check_files(targets) if targets else 0
    return 0


def main(cmd: str, argv: list[str]) -> int:
    dry = check = False
    while argv and argv[0] in ("--dry", "-c", "--check"):
        dry |= argv[0] == "--dry"
        check |= argv[0] in ("-c", "--check")
        argv = argv[1:]
    if argv and argv[0] in ("-h", "--help"):
        sys.stdout.write(pyprelude.help_text(EXAMPLE))
        return 0
    if argv and argv[0].endswith(".py") and not os.path.isfile(argv[0]):
        print(f"x py: no such script: {argv[0]}", file=sys.stderr)
        return 2
    if argv and argv[0].endswith(".py"):
        with open(argv[0], encoding="utf-8") as f:
            source, name = f.read(), argv[0]
        return run_script(source, name, argv[1:], dry, check)
    if argv:
        return run_script(argv[0], "<code>", argv[1:], dry, check)
    if sys.stdin.isatty():
        print("x py: no script (usage: ./x py [--dry] [-c] 'CODE' | FILE.py [ARGS] | <<'EOF'; ./x py --help)", file=sys.stderr)
        return 2
    return run_script(sys.stdin.read(), "<stdin>", [], dry, check)


HANDLERS = ("py",)  # the subcommands this module serves (checked by test_xcli_registry)
