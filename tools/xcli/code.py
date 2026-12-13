"""./x hover | def | sig | check FILE: argv forwards to `charmi code` (charmc/src/code), the one engine behind semantic
answers (docs/design/agent-lsp-cli.md).  `hover` is `code hover`, `def` is `code find`, `sig` is `code doc`, `check
FILE...` is `code diag`.  Standard library only (run with `python3 -I`)."""

from __future__ import annotations

import os
import re
import subprocess
import sys

from xcli.charmi_lang import CHARMI_DECL
from xcli.common import ROOT, Entry, entries_of, git, pick_compiler, read_lines, resolve
from xcore import clean_room, text as xtext
from xcore.nav import definition_hits, definition_pattern

REQUEST_SECONDS = 300  # an analysis of a file that imports the compiler is 10-60 s; a hung one is stopped
NOT_CHECKED = 3  # exit code of `./x check FILE...` when the engine gave no answer: neither "errors" (1) nor "clean" (0)
HANDLERS = ("hover", "def", "sig", "check")  # the subcommands this module serves (checked by test_xcli_registry)
NO_ANSWER = 5  # `charmi code`'s exit code for "no semantic answer"
VERBS = {"hover": "hover", "def": "find", "sig": "doc", "check": "diag"}


def top_level() -> str:
    return git("rev-parse", "--show-toplevel") or ROOT


def run_code(args: list[str], top: str | None = None) -> int:
    """`charmi code ARGS` with the repository's compiler; its output goes straight through."""
    top = top or top_level()
    compiler, stale = pick_compiler(top)
    if not compiler:
        print("no compiler built (./x dev)")
        return NOT_CHECKED
    if stale:
        print("note: compiler older than charmc/src (./x dev)", file=sys.stderr)
    try:
        # The checkout's own `std/`, not the compiler's embedded copy (an installed compiler's may be older).
        env = {**os.environ, "CHARMI_STDLIB": os.path.join(top, "std")}
        done = subprocess.run([compiler, "code", *args], cwd=top, timeout=REQUEST_SECONDS, check=False,
                              stdout=subprocess.PIPE, text=True, env=env)
    except subprocess.TimeoutExpired:
        print(f"charmi code {' '.join(args)}: no answer in {REQUEST_SECONDS} s", file=sys.stderr)
        return NOT_CHECKED
    sys.stdout.write(done.stdout)  # through sys.stdout (not inherited), so a caller can capture it
    return done.returncode


def check_files(files: list[str]) -> int:
    """`./x check FILE.charmi...`: `charmi code diag`.  Exit 0 clean, 1 diagnostics, 3 not checked."""
    top = top_level()
    code = run_code(["diag", *[os.path.relpath(os.path.abspath(resolve(f)), top) for f in files]], top)
    return NOT_CHECKED if code == NO_ANSWER else code


def main(cmd: str, argv: list[str]) -> int:
    """`./x hover|def|sig|check ARGS`."""
    if cmd == "check":
        return check_files(argv)
    if clean_room.active(xtext.ROOT):
        clean_room_guard(cmd, argv)
        if cmd == "sig":  # a name search by the language server covers the whole tree
            return describe_definitions(argv[0], argv[1:]) if argv else 2
    code = run_code([VERBS[cmd], *argv])
    return NOT_CHECKED if code == NO_ANSWER else code


def clean_room_guard(cmd: str, argv: list[str]) -> None:
    """In a clean room `hover` and `def` refuse a target FILE inside a forbidden path (`sig` names no file)."""
    if cmd != "sig" and argv:
        clean_room.guard_file(argv[0].partition(":")[0], xtext.ROOT)


# --- what `find` and `sym --sigs` print for a definition (the core calls these through the Charmi language) ---

MAX_SIGS = 25
IDENT = re.compile(r"[A-Za-z_]\w*")
KEYWORDS = frozenset((
    "pub", "fn", "let", "var", "const", "if", "else", "match", "for", "while", "return", "import", "struct",
    "enum", "union", "interface", "test", "defer", "errdefer", "comptime", "and", "or", "not", "is", "in", "as",
    "true", "false", "unsafe", "mut", "break", "continue", "macro", "extern", "Self", "self",
))
STRING_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
LOCAL_BINDING = re.compile(r"\b(?:let|var) +(?:mut +)?([A-Za-z_]\w*)|\b([A-Za-z_]\w*) *:(?!:)")
NOT_CALLEE_DIRS = ("tests/", "examples/")  # their fixtures define throwaway functions and types


def referenced_names(lines: list[str], own: str) -> list[str]:
    """The identifiers of a body (comments dropped; keywords, `own`, and names the body binds as parameters or
    locals skipped) in order of first appearance."""
    code = [STRING_LITERAL.sub('""', text).split("//")[0] for text in lines]
    bound = {m[m.lastindex] for text in code for m in LOCAL_BINDING.finditer(text)}
    seen: dict[str, None] = {}
    for text in code:
        for m in IDENT.finditer(text):
            if m.group(0) not in KEYWORDS and m.group(0) != own and m.group(0) not in bound:
                seen.setdefault(m.group(0))
    return list(seen)


def callee_definitions(top: str, names: list[str], near: str) -> dict[str, tuple[str, int, str]]:
    """{name: (path, line, declaration text)} of the function or type each of `names` is declared as, one tracked
    `.charmi` definition each (the one in the file `near` when there is one)."""
    pattern = rf"(fn|macro|const) +({'|'.join(map(re.escape, names))})"
    found: dict[str, tuple[str, int, str]] = {}
    for path, line, text in definition_hits(top, pattern, []):
        m = CHARMI_DECL.match(text)
        name = m and (m.group("name") or m.group("tname"))
        fixture = path.startswith(NOT_CALLEE_DIRS) and not near.startswith(NOT_CALLEE_DIRS)
        if name in names and path.endswith(".charmi") and not fixture and (name not in found or path == near):
            found[name] = (path, line, text)
    return found


MAX_DEFINITIONS = 5
EVERY_SOURCE = "every tracked *.charmi and *.py file"


def describe(top: str, path: str, line: int, name: str) -> str:
    """`path:start-end` of the declaration of `name` starting on `line`, else `path:line`."""
    rel = os.path.relpath(path, top)
    if not os.path.isfile(path):
        return f"{rel}:{line}"
    entry = next((e for e in entries_of(path, read_lines(path), consts=True) if e.start == line and e.name == name), None)
    return f"{rel}:{entry.start}-{entry.end}" if entry else f"{rel}:{line}"


def describe_definitions(name: str, paths: list[str]) -> int:
    """`find`'s definition part: `charmi code doc NAME` for a Charmi definition (an ambiguous NAME lists its
    candidates), else (Python, Markdown, no compiler) each declaration's text."""
    top = xtext.ROOT
    hits = definition_hits(top, definition_pattern(name), paths)
    if not hits:
        print(f"no definition of `{name}` under {' '.join(paths) or EVERY_SOURCE}")
        return 1
    if (any(path.endswith(".charmi") for path, _, _ in hits) and not clean_room.active(top)
            and pick_compiler(top)[0]):
        return run_code(["doc", name], top)
    for path, line, text in hits[:MAX_DEFINITIONS]:
        print(describe(top, os.path.join(top, path), line, name))
        why = "" if path.endswith(".charmi") else ": not a Charmi file"
        print(f"  {text.strip().rstrip('{').rstrip()}   (declaration text only{why})")
    return 0


def print_signatures(top: str, path: str, lines: list[str], entry: Entry) -> None:
    """After a printed body: one line per distinct function or type it references, with its declaration."""
    near = os.path.relpath(path, top)
    names = referenced_names(lines[entry.start - 1:entry.end], entry.name)
    found = callee_definitions(top, names, near) if names else {}
    shown = [n for n in names if n in found][:MAX_SIGS]
    print(f"-- signatures of what the body references: {len(shown)}"
          + (f" of {len(found)}" if len(found) > len(shown) else ""))
    for name in shown:
        where, line, text = found[name]
        print(f"  {text.strip().rstrip('{').rstrip()}\t{where}:{line}")
