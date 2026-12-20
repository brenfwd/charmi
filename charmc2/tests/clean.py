"""Clean room: no file under charmc2/ names a path inside the previous compiler's sources or its internals notes.

The documents that state the rule (PLAN.md, every TODO.md, inventory/), this file and ports.py (which compares the
two trees) are exempt; everything else, code, fixtures, data and explanations, must not mention either path.

Run: `python3 charmc2/tests/clean.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHARMC2 = os.path.dirname(HERE)

# Written as joined parts so that this file does not contain what it searches for.
FORBIDDEN = ("charmc" + "/src", "docs" + "/internals")
EXEMPT_NAMES = ("PLAN.md", "TODO.md", "ports.py")  # ports.py compares the two trees
# `target` is build output: the copy of `std/` the compiler embeds, not charmc2's own files.
EXEMPT_DIRS = ("inventory", "target")
SELF = os.path.abspath(__file__)


def offences(root: str, own_path: str = SELF) -> list[str]:
    """`FILE:LINE: text` for every line below `root` that names a forbidden path, in path order."""
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        rel_folder = os.path.relpath(folder, root)
        if rel_folder == ".":
            dirs[:] = [d for d in dirs if d not in EXEMPT_DIRS]
        dirs.sort()
        for name in sorted(files):
            path = os.path.join(folder, name)
            if name not in EXEMPT_NAMES and os.path.abspath(path) != own_path:
                found += file_offences(root, path)
    return found


def file_offences(root: str, path: str) -> list[str]:
    try:
        with open(path, encoding="utf-8") as f:
            lines = f.read().splitlines()
    except (UnicodeDecodeError, OSError):
        return []  # a binary file names nothing
    rel = os.path.relpath(path, root)
    return [f"{rel}:{n}: names {bad}" for n, line in enumerate(lines, 1) for bad in FORBIDDEN if bad in line]


class RealTree(unittest.TestCase):
    def test_no_file_names_the_old_sources(self) -> None:
        self.assertEqual(offences(CHARMC2), [])


class Detection(unittest.TestCase):
    """The check fails on planted offences, and spares the exempt documents."""

    def tree(self, files: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="clean-") as root:
            for rel, text in files.items():
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            return offences(root)

    def test_a_comment_naming_the_old_sources_fails(self) -> None:
        got = self.tree({"src/base/a.charmi": "// see " + FORBIDDEN[0] + "/x.charmi\n"})
        self.assertEqual(got, [f"src/base/a.charmi:1: names {FORBIDDEN[0]}"])

    def test_the_internals_notes_fail_in_any_file_type(self) -> None:
        got = self.tree({"data/x.tsv": "a\t" + FORBIDDEN[1] + "/y.md\n"})
        self.assertEqual(len(got), 1)

    def test_the_rule_documents_are_exempt(self) -> None:
        text = "never read " + FORBIDDEN[0] + " or " + FORBIDDEN[1] + "\n"
        files = {"PLAN.md": text, "src/base/TODO.md": text, "inventory/a.md": text}
        self.assertEqual(self.tree(files), [])

    def test_an_exempt_directory_name_deeper_down_is_not_exempt(self) -> None:
        got = self.tree({"src/inventory/a.charmi": "// " + FORBIDDEN[0] + "\n"})
        self.assertEqual(len(got), 1)


if __name__ == "__main__":
    unittest.main()
