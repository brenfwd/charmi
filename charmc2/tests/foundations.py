"""Foundations: `unsafe` appears only in the directories that build the safe abstractions everything else uses.

A `.charmi` file under charmc2/src outside the directories of `ALLOWED` may not contain an `unsafe` block or an
`unsafe fn`.  A directory is added to `ALLOWED` by the design owner, when a part of the compiler that must talk to
memory or to C directly (the LLVM C interface, the linker interface, the interpreter's memory, object writers) asks.
Comments and string literals are ignored: a diagnostic's text may name the keyword.

Run: `python3 charmc2/tests/foundations.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")

# Directories (below charmc2/src, '/'-separated) whose files may use `unsafe`; a subdirectory is included.
ALLOWED = ("base", "jobs")
# Files outside them that still use `unsafe` while they move onto `base.store`.  A test fails when an entry no
# longer offends, so that it is deleted.
PENDING: tuple[str, ...] = tuple(
    "sema/query/" + name + ".charmi"
    for name in ("asker", "cycle", "db", "engine", "gen", "past", "saved", "slots", "state", "stress", "toy")
)

UNSAFE = re.compile(r"\bunsafe\s*(?:\{|fn\b)")
# A string literal (with its escapes), a character literal, or a line comment: removed before the search.
NOT_CODE = re.compile(r'"(?:[^"\\\n]|\\.)*"|\'(?:[^\'\\\n]|\\.)\'|//[^\n]*')


def allowed(rel_dir: str) -> bool:
    return any(rel_dir == d or rel_dir.startswith(d + "/") for d in ALLOWED)


def code_of(line: str) -> str:
    """The line without comments and string or character literals."""
    return NOT_CODE.sub(lambda m: "" if m.group(0).startswith("//") else '""', line)


def offences(root: str, pending: tuple[str, ...] = ()) -> list[str]:
    """`FILE:LINE: text` for every `unsafe` block or function outside the allowed directories, in path order."""
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        rel_dir = os.path.relpath(folder, root).replace(os.sep, "/")
        if rel_dir != "." and allowed(rel_dir):
            dirs.clear()
            continue
        for name in sorted(files):
            if name.endswith(".charmi"):
                found += file_offences(root, os.path.join(folder, name), pending)
    return found


def file_offences(root: str, path: str, pending: tuple[str, ...] = ()) -> list[str]:
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    if rel in pending:
        return []
    with open(path, encoding="utf-8") as f:
        lines = f.read().splitlines()
    return [f"{rel}:{n}: {line.strip()}" for n, line in enumerate(lines, 1) if UNSAFE.search(code_of(line))]


class RealTree(unittest.TestCase):
    def test_unsafe_only_in_the_foundations(self) -> None:
        self.assertEqual(offences(SRC, PENDING), [])

    def test_every_pending_file_still_offends(self) -> None:
        for rel in PENDING:
            path = os.path.join(SRC, rel)
            self.assertTrue(os.path.exists(path) and file_offences(SRC, path), f"{rel}: delete it from PENDING")


class Detection(unittest.TestCase):
    """The check fails on planted offences and passes what is allowed."""

    def check(self, files: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="foundations-") as root:
            for rel, text in files.items():
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            return offences(root)

    def test_a_block_and_a_function_outside_fail(self) -> None:
        got = self.check({"diag/a.charmi": "fn f() void {\n    unsafe { g() }\n}\npub unsafe fn h() void {}\n"})
        self.assertEqual([g.split(":")[1] for g in got], ["2", "4"])

    def test_the_allowed_directories_pass(self) -> None:
        files = {"base/a.charmi": "unsafe { x }\n", "jobs/a.charmi": "unsafe fn f() void {}\n"}
        self.assertEqual(self.check(files), [])

    def test_a_sibling_of_an_allowed_directory_fails(self) -> None:
        self.assertEqual(len(self.check({"driver/jobs/a.charmi": "unsafe { x }\n"})), 1)
        self.assertEqual(len(self.check({"based/a.charmi": "unsafe { x }\n"})), 1)

    def test_comments_strings_and_names_pass(self) -> None:
        text = (
            '// unsafe { a }\n'
            'let s = "unsafe { b }"\n'
            'let t = "a \\" unsafe fn"\n'
            '/// `unsafe fn` cannot be a value\n'
            'const UnsafeAndFfi = 1\n'
            'let unsafe_count = 2\n'
        )
        self.assertEqual(self.check({"diag/a.charmi": text}), [])


if __name__ == "__main__":
    unittest.main()
