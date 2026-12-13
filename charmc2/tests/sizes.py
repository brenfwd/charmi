"""No hand-written source file of the new compiler is longer than LIMIT lines.

A long file is a directory that was not designed: split it along its parts, each module with a doc comment
that lists what it exports.  Generated files (their first line says so) are exempt.  `PENDING` names files a
lane is splitting right now; it is empty otherwise, and an entry that no longer offends fails the test.
Run by `./x next lint`.
"""
import os
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
LIMIT = 1500
GENERATED_MARK = "generated from"
PENDING = ("types/layout.charmi", "types/pool.charmi")


def line_count_and_first(path: str) -> tuple[int, str]:
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    return len(lines), lines[0] if lines else ""


def too_long(root: str, limit: int = LIMIT) -> list[str]:
    """Paths under `root` (relative, `/`-separated) of hand-written `.charmi` files over `limit` lines."""
    found = []
    for directory, _, names in os.walk(root):
        for name in sorted(names):
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(directory, name)
            count, first = line_count_and_first(path)
            if count > limit and GENERATED_MARK not in first.lower():
                found.append(os.path.relpath(path, root).replace(os.sep, "/"))
    return sorted(found)


class RealTree(unittest.TestCase):
    def test_no_file_is_too_long(self) -> None:
        self.assertEqual([p for p in too_long(SRC) if p not in PENDING], [])

    def test_every_pending_file_is_still_too_long(self) -> None:
        self.assertEqual([p for p in PENDING if p not in too_long(SRC)], [])


if __name__ == "__main__":
    unittest.main()
