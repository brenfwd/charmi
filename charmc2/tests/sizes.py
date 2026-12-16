"""No hand-written source file of the new compiler is longer than LIMIT lines.

A long file is a directory that was not designed: split it along its parts, each module with a doc comment
that lists what it exports.  Files over WARN_LIMIT lines get a non-blocking warning suggesting to split into
modules or helpers.  Generated files (their first line says so) are exempt.  `PENDING` names files a
lane is splitting right now; it is empty otherwise, and an entry that no longer offends fails the test.
Run by `./x next lint`.
"""
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
SRC = os.path.join(os.path.dirname(HERE), "src")
WARN_LIMIT = 1000
LIMIT = 1500
GENERATED_MARK = "generated from"
PENDING = ()
AGENT_HINT = (
    "agents: search broadly for existing helpers first before adding new ones, "
    "to avoid code duplication."
)


def line_count_and_first(path: str) -> tuple[int, str]:
    with open(path, encoding="utf-8") as f:
        lines = f.read().split("\n")
    return len(lines), lines[0] if lines else ""


def over_limit(root: str, limit: int = LIMIT) -> list[tuple[str, int]]:
    """`(path, lines)` under `root` (relative, `/`-separated) of hand-written `.charmi` files over `limit`."""
    found = []
    for directory, _, names in os.walk(root):
        for name in sorted(names):
            if not name.endswith(".charmi"):
                continue
            path = os.path.join(directory, name)
            count, first = line_count_and_first(path)
            if count > limit and GENERATED_MARK not in first.lower():
                found.append((os.path.relpath(path, root).replace(os.sep, "/"), count))
    return sorted(found)


def too_long(root: str, limit: int = LIMIT) -> list[str]:
    """Paths under `root` (relative, `/`-separated) of hand-written `.charmi` files over `limit` lines."""
    return [p for p, _ in over_limit(root, limit)]


class RealTree(unittest.TestCase):
    def test_no_file_is_too_long(self) -> None:
        warned = [(p, n) for p, n in over_limit(SRC, WARN_LIMIT) if n <= LIMIT]
        if warned:
            lines = [f"  {p} ({n} lines)" for p, n in warned]
            print(
                f"warning: {len(warned)} file(s) over {WARN_LIMIT} lines "
                f"(consider breaking out into modules or helpers):\n"
                + "\n".join(lines)
                + f"\n  hint: {AGENT_HINT}",
                file=sys.stderr,
            )
        offending = [(p, n) for p, n in over_limit(SRC, LIMIT) if p not in PENDING]
        self.assertEqual(
            [p for p, _ in offending],
            [],
            f"files over {LIMIT} lines must be split into modules or helpers; {AGENT_HINT}",
        )

    def test_every_pending_file_is_still_too_long(self) -> None:
        self.assertEqual([p for p in PENDING if p not in too_long(SRC)], [])


if __name__ == "__main__":
    unittest.main()
