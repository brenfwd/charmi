"""x sub: checked literal replacement.  Every OLD must be found (exactly once unless -a); nothing is written
unless every pair of every file matched; CRLF and a missing final newline are kept."""

from __future__ import annotations

import os
import sys
import tempfile

import xcore
from xcore import clean_room, text as xtext

OPEN, SEP, CLOSE = "<<<<<<<", "=======", ">>>>>>>"
USAGE = ("usage: {prog} sub [-a] FILE [--] OLD NEW [OLD NEW ...]   (after --, -a and -f are text)\n"
         "       {prog} sub [-a] -f FILE [OLD NEW ...] [-f FILE2 ...]   (a file without pairs reads blocks from stdin)\n"
         "       blocks on stdin:  <<<<<<< / old lines / ======= / new lines / >>>>>>>")


class EditError(Exception):
    """A checked edit did not apply (anchor missing or ambiguous, bad range, ...)."""


SubError = EditError


class Target:
    """One file and the (old, new) pairs to apply to it."""

    def __init__(self, path: str):
        self.path = path
        self.pairs: list[tuple[str, str]] = []


def parse_args(argv: list[str]) -> tuple[bool, list[Target]]:
    every = False
    targets: list[Target] = []
    explicit = False  # -f given: every file is named by -f
    words: list[str] = []
    literal = False  # after `--`, -a and -f are text
    i = 0
    while i < len(argv):
        arg = argv[i]
        if arg == "--" and not literal:
            literal = True
        elif arg == "-a" and not literal and not words and not (targets and not explicit):
            every = True
        elif arg == "-f" and not literal:
            if words:
                raise SubError(f"odd number of OLD/NEW arguments (no NEW for {words[0]!r})")
            explicit = True
            i += 1
            if i >= len(argv):
                raise SubError("-f needs a file")
            targets.append(Target(argv[i]))
        elif not explicit and not targets:
            targets.append(Target(arg))
        elif targets:
            words.append(arg)
            if len(words) == 2:
                targets[-1].pairs.append((words[0], words[1]))
                words = []
        else:
            raise SubError("no FILE")
        i += 1
    if words:
        raise SubError(f"odd number of OLD/NEW arguments (no NEW for {words[0]!r})")
    if not targets:
        raise SubError("no FILE")
    return every, targets


def parse_blocks(text: str) -> list[tuple[str, str]]:
    """The `<<<<<<<` old `=======` new `>>>>>>>` blocks of a heredoc."""
    pairs: list[tuple[str, str]] = []
    old: list[str] = []
    new: list[str] = []
    state = None  # None, "old" or "new"
    for n, line in enumerate(text.replace("\r\n", "\n").removesuffix("\n").split("\n"), 1):
        if state is None:
            if line.strip() == OPEN:
                state, old, new = "old", [], []
            elif line.strip():
                raise SubError(f"stdin line {n}: expected {OPEN}, got {line!r}")
        elif state == "old":
            if line.strip() == SEP:
                state = "new"
            else:
                old.append(line)
        elif line.strip() == CLOSE:
            pairs.append(("\n".join(old), "\n".join(new)))
            state = None
        else:
            new.append(line)
    if state is not None:
        raise SubError(f"stdin ends inside a block (missing {SEP if state == 'old' else CLOSE})")
    if not pairs:
        raise SubError("no blocks on stdin")
    return pairs


def closest_line(text: str, old: str) -> str:
    import difflib
    first = next((ln for ln in old.splitlines() if ln.strip()), old)
    lines = text.splitlines()
    best = difflib.get_close_matches(first, lines, n=1, cutoff=0.4)
    if not best:
        return "no similar line"
    return f"closest line {lines.index(best[0]) + 1}: {best[0].strip()[:120]}"


def locate(text: str, old: str, where: str, expect: int | None = 1, hint: str = "add context to make it unique, or use -a",
           ) -> list[int]:
    """The offsets of OLD in TEXT; `expect` is the exact count required (None: any, at least one).  The one place that
    words the zero-match and ambiguous-match errors, for `x sub` and edit scripts."""
    if not old:
        raise EditError(f"{where}: OLD is empty")
    offsets = all_offsets(text, old)
    if not offsets:
        raise EditError(f"{where}: OLD not found ({closest_line(text, old)})")
    if expect is None or len(offsets) == expect:
        return offsets
    if expect == 1:
        lines = [text.count("\n", 0, i) + 1 for i in offsets]
        raise EditError(f"{where}: OLD occurs {len(offsets)} times (lines {', '.join(map(str, lines[:8]))}); {hint}")
    raise EditError(f"{where}: OLD occurs {len(offsets)} times, expected {expect}")


def match_eol(text: str, snippet: str) -> str:
    """SNIPPET with the line ends of TEXT (CRLF when TEXT has any)."""
    return snippet.replace("\r\n", "\n").replace("\n", "\r\n") if "\r\n" in text else snippet


def replace_literal(text: str, old: str, new: str, where: str, expect: int | None = 1,
                    hint: str = "add context to make it unique, or use -a") -> tuple[str, int, int]:
    """TEXT with OLD replaced by NEW (CRLF kept); returns (text, line of the first replacement, count)."""
    old, new = (match_eol(text, s) for s in (old, new))
    offsets = locate(text, old, where, expect, hint)
    return text.replace(old, new), text.count("\n", 0, offsets[0]) + 1, len(offsets)


def apply_pairs(target: Target, text: str, every: bool) -> tuple[str, list[str]]:
    report = []
    for n, (old, new) in enumerate(target.pairs, 1):
        text, line, count = replace_literal(text, old, new, f"{target.path}: pair {n}", None if every else 1)
        shape = f"{old.count(chr(10)) + 1} lines -> {new.count(chr(10)) + 1} lines"
        report.append(f"{target.path}:{line} replaced ({shape})" if count == 1
                      else f"{target.path}:{line} replaced {count} occurrences ({shape} each)")
    return text, report


def all_offsets(text: str, sub: str) -> list[int]:
    out, i = [], text.find(sub)
    while i >= 0:
        out.append(i)
        i = text.find(sub, i + len(sub))
    return out


def prepare_write(path: str, text: str) -> str:
    """Write TEXT next to PATH under a temporary name (mode of PATH, else 0644); returns that name."""
    fd, tmp = tempfile.mkstemp(dir=os.path.dirname(os.path.abspath(path)), prefix=".xsub-")
    try:
        with os.fdopen(fd, "w", encoding="utf-8", newline="") as f:
            f.write(text)
        os.chmod(tmp, os.stat(path).st_mode & 0o7777 if os.path.exists(path) else 0o644)
    except BaseException:
        os.unlink(tmp)
        raise
    return tmp


def write_atomic(path: str, text: str) -> None:
    os.replace(prepare_write(path, text), path)


def commit(files: dict[str, str]) -> None:
    """Write every file or none of them: all temporary files are made first, then renamed over their targets."""
    tmps: list[tuple[str, str]] = []
    try:
        for path, text in files.items():
            os.makedirs(os.path.dirname(path), exist_ok=True)
            tmps.append((prepare_write(path, text), path))
        for tmp, path in tmps:
            os.replace(tmp, path)
    except BaseException:
        for tmp, _ in tmps:
            if os.path.exists(tmp):
                os.unlink(tmp)
        raise


def run(argv: list[str], stdin) -> list[str]:
    every, targets = parse_args(argv)
    bare = [t for t in targets if not t.pairs]
    if len(bare) > 1:
        raise SubError("more than one file without OLD NEW pairs (stdin blocks go to one file)")
    if bare:
        if stdin.isatty():
            raise SubError(f"{bare[0].path}: no OLD NEW pairs, and stdin is a terminal (blocks are read from stdin)")
        bare[0].pairs = parse_blocks(stdin.read())
    merged: dict[str, Target] = {}  # one entry per real file: the same file named twice gets both lists of pairs
    for t in targets:
        clean_room.guard_file(t.path, xtext.ROOT)
        merged.setdefault(os.path.realpath(t.path), Target(t.path)).pairs += t.pairs
    results = []
    for real, t in merged.items():
        try:
            with open(real, encoding="utf-8", newline="") as f:
                text = f.read()
        except OSError as e:
            raise SubError(f"{t.path}: {e.strerror}")
        except UnicodeDecodeError:
            raise SubError(f"{t.path}: not UTF-8 text")
        results.append((real, *apply_pairs(t, text, every)))
    report = []
    for real, text, lines in results:
        try:
            write_atomic(real, text)
        except OSError as e:
            raise SubError(f"{real}: write failed: {e.strerror} (files written before it keep their edits)")
        report += lines
    return report


def main(cmd: str, argv: list[str]) -> int:
    if not argv or argv[0] in ("-h", "--help"):
        print(USAGE.format(prog=xcore.PROG))
        return 0 if argv else 1
    try:
        report = run(argv, sys.stdin)
    except SubError as e:
        print(f"x sub: {e}\nnothing written", file=sys.stderr)
        return 1
    if report:
        print("\n".join(report))
    return 0


HANDLERS = ("sub",)  # the commands this module serves
