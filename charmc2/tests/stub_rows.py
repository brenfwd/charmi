"""Deliberate-stub rows and `ctx.unimplemented("what")` calls match both ways.

`patterns.py` (`unimplemented-stub`) fails a call whose message has no row in the `TODO.md` of its directory or an
ancestor.  This is the other direction: every row of a `## Deliberate stubs` section (`- "message": ...`) names a
message that some call in its directory (or below) makes, outside test code.  A row whose stub was implemented is
deleted with it.

Run: `python3 charmc2/tests/stub_rows.py` (or `./x next lint`); `--list` prints every finding, sema/ included.
"""

from __future__ import annotations

import os
import re
import sys
import unittest

import patterns
import srckit
from srckit import Files

# True once sema/ has no finding (its list is under "Waiting for the sema owner" in src/lint/TODO.md): the real-tree
# test then covers sema/ too.  `--list` always scans everything.
SEMA_CLEAN = False

SECTION = re.compile(r"^##\s.*Deliberate stubs")
ROW = re.compile(r'^- "([^"]*)"')


def todo_files(root: str = srckit.SRC) -> Files:
    """Every `TODO.md` under `root`, keyed by its `/`-separated path."""
    found: Files = {}
    for folder, _, names in os.walk(root):
        if "TODO.md" in names:
            path = os.path.join(folder, "TODO.md")
            with open(path, encoding="utf-8") as f:
                found[os.path.relpath(path, root).replace(os.sep, "/")] = f.read()
    return found


def rows(text: str) -> list[tuple[int, str]]:
    """`(line, message)` of each row of the Deliberate stubs section of a `TODO.md`."""
    found = []
    inside = False
    for number, line in enumerate(text.split("\n"), 1):
        if SECTION.match(line):
            inside = True
        elif line.startswith("## "):
            inside = False
        elif inside and ROW.match(line):
            found.append((number, ROW.match(line).group(1)))
    return found


def call_messages(files: Files) -> dict[str, list[str]]:
    """Per source path, the squashed messages of its `unimplemented("..")` calls outside test code."""
    found: dict[str, list[str]] = {}
    for rel, text in files.items():
        if not rel.endswith(".charmi") or srckit.is_test_file(rel):
            continue
        lines = text.split("\n")
        inside = False
        messages = []
        for index, line in enumerate(lines):
            if patterns.TEST_START.match(line):
                inside = True
            elif inside and line == "}":
                inside = False
            elif not inside and patterns.UNIMPLEMENTED.search(line.split("//", 1)[0]):
                message = patterns.stub_message(lines, index)
                if message is not None:
                    messages.append(patterns.squash(message))
        found[rel] = messages
    return found


def findings(files: Files) -> list[str]:
    """`TODO.md:LINE: row "message" has no call site` for each row that no call below its directory makes."""
    calls = call_messages(files)
    found = []
    for rel, text in files.items():
        if not rel.endswith("TODO.md"):
            continue
        folder = os.path.dirname(rel)
        below = [m for path, ms in calls.items() if folder == "" or path.startswith(folder + "/") for m in ms]
        for number, message in rows(text):
            if patterns.squash(message) not in below:
                found.append(f'{rel}:{number}: stub row "{message}" has no `unimplemented` call in {folder or "."}')
    return found


def main() -> int:
    found = findings({**srckit.load(), **todo_files()})
    for line in found:
        print(line)
    print(f"stub rows: {len(found)} finding(s)" if found else "stub rows: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    def test_every_row_has_a_call_site(self) -> None:
        files = srckit.in_scope({**srckit.load(), **todo_files()}, SEMA_CLEAN)
        self.assertEqual(findings(files), [])


class Detection(unittest.TestCase):
    CALL = 'fn f(ctx: &Ctx) Stop!void {\n    return Err(ctx.unimplemented("a vector in a C signature"))\n}\n'
    TODO = '## Deliberate stubs (`unimplemented(..)`)\n\n- "A vector in a  C signature": not handled yet (f).\n'

    def test_a_row_with_a_call_below_it_passes(self) -> None:
        files = {"abi/f.charmi": self.CALL, "abi/TODO.md": self.TODO}
        self.assertEqual(findings(files), [])

    def test_a_row_with_no_call_is_found(self) -> None:
        got = findings({"abi/f.charmi": "fn f() void {}\n", "abi/TODO.md": self.TODO})
        self.assertEqual(len(got), 1)
        self.assertTrue(got[0].startswith("abi/TODO.md:3: "))

    def test_a_call_in_another_directory_does_not_count(self) -> None:
        self.assertEqual(len(findings({"lir/f.charmi": self.CALL, "abi/TODO.md": self.TODO})), 1)

    def test_a_call_in_a_test_does_not_count(self) -> None:
        self.assertEqual(len(findings({"abi/f_test.charmi": self.CALL, "abi/TODO.md": self.TODO})), 1)

    def test_rows_outside_the_section_are_not_stubs(self) -> None:
        self.assertEqual(findings({"abi/TODO.md": '## Other\n\n- "x": y.\n'}), [])

    def test_a_row_is_found_in_the_ancestor_directory_of_the_call(self) -> None:
        files = {"abi/x/f.charmi": self.CALL, "abi/TODO.md": self.TODO}
        self.assertEqual(findings(files), [])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        sys.exit(main())
    unittest.main()
