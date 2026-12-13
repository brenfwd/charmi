"""Workarounds: every limit of the installed compiler that charmc2 works around is tracked (WORKAROUNDS.md).

Checked: each marker `// TODO(workaround/<id>): ...` in charmc2/src or std names a row of the table; each row has a
marker; a `confirmed` row has a probe (charmc2/tests/workarounds/<id>.charmi) that the installed compiler still
refuses with the code on the probe's first line (`// refused: CODE`).  A probe that compiles fails the test:
"limit <id> is gone: remove its workarounds".  A bare `TODO(workaround)` or an unknown id fails.

Run: `python3 charmc2/tests/workarounds.py` (or `./x next lint`).  The compiler is `$CHARMC`, else the cached one.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
PACKAGE = os.path.dirname(HERE)
ROOT = os.path.dirname(PACKAGE)
TABLE = os.path.join(PACKAGE, "WORKAROUNDS.md")
PROBES = os.path.join(HERE, "workarounds")
MARKED_TREES = (os.path.join(PACKAGE, "src"), os.path.join(ROOT, "std"))

MARKER = re.compile(r"//\s*TODO\(workaround(?:/([a-z0-9-]*))?\)")
ROW = re.compile(r"^\|\s*([a-z0-9]+(?:-[a-z0-9]+)*)\s*\|(.*)\|\s*(confirmed|unconfirmed)\s*\|$")
REFUSED = re.compile(r"^// refused: ([A-Z][0-9]{4})$")


def table() -> dict[str, tuple[str, str]]:
    """id -> (probe column, status) for every row of WORKAROUNDS.md."""
    rows = {}
    with open(TABLE, encoding="utf-8") as f:
        for line in f:
            m = ROW.match(line.strip())
            if m:
                cells = [c.strip() for c in m.group(2).split("|")]
                rows[m.group(1)] = (cells[1], m.group(3))
    return rows


def markers() -> list[tuple[str, int, str | None]]:
    """(file, line, id or None) for every marker below the marked trees."""
    found = []
    for tree in MARKED_TREES:
        for folder, dirs, files in os.walk(tree):
            dirs.sort()
            for name in sorted(files):
                if not name.endswith(".charmi"):
                    continue
                path = os.path.join(folder, name)
                with open(path, encoding="utf-8") as f:
                    for number, line in enumerate(f, 1):
                        m = MARKER.search(line)
                        if m:
                            found.append((os.path.relpath(path, ROOT), number, m.group(1) or None))
    return found


def compiler() -> str:
    if os.environ.get("CHARMC"):
        return os.environ["CHARMC"]
    sys.path.insert(0, os.path.join(ROOT, "tools"))
    from xcli.build import find_fast_charmc

    return find_fast_charmc()


def refusal(probe: str) -> tuple[int, str]:
    """Exit status and output of the installed compiler checking `probe`, run through `./x run`."""
    env = {**os.environ, "CHARMI_STDLIB": os.path.join(ROOT, "std")}
    argv = [os.path.join(ROOT, "x"), "run", "--", compiler(), "check", probe]
    done = subprocess.run(argv, cwd=ROOT, env=env, capture_output=True, text=True, check=False)
    return done.returncode, done.stdout + done.stderr


class Workarounds(unittest.TestCase):
    def test_every_marker_names_a_row(self) -> None:
        rows = table()
        for path, line, ident in markers():
            self.assertIsNotNone(ident, f"{path}:{line}: a TODO(workaround) needs an id: TODO(workaround/<id>)")
            self.assertIn(ident, rows, f"{path}:{line}: `{ident}` is not a row of charmc2/WORKAROUNDS.md")

    def test_every_row_has_a_marker_and_a_probe(self) -> None:
        used = {ident for _, _, ident in markers()}
        for ident, (probe, status) in table().items():
            self.assertIn(ident, used, f"row `{ident}` has no marker in charmc2/src or std: remove the row")
            if status == "confirmed":
                self.assertEqual(probe, ident, f"row `{ident}` is confirmed: its probe column names the probe")
                self.assertTrue(os.path.exists(os.path.join(PROBES, ident + ".charmi")), f"no probe for `{ident}`")
            else:
                self.assertEqual(probe, "-", f"row `{ident}` is unconfirmed: its probe column is `-`")

    def test_every_probe_is_a_confirmed_row(self) -> None:
        rows = table()
        for name in sorted(os.listdir(PROBES)):
            ident = name.removesuffix(".charmi")
            self.assertTrue(name.endswith(".charmi") and rows.get(ident, ("", ""))[1] == "confirmed",
                            f"probe {name} is not a confirmed row")

    def test_probes_are_still_refused(self) -> None:
        for ident, (_, status) in table().items():
            if status != "confirmed":
                continue
            probe = os.path.join(PROBES, ident + ".charmi")
            with open(probe, encoding="utf-8") as f:
                m = REFUSED.match(f.readline().strip())
            self.assertIsNotNone(m, f"{probe}: the first line is `// refused: CODE`")
            code, output = refusal(probe)
            self.assertNotEqual(code, 0, f"limit {ident} is gone: remove its workarounds (see WORKAROUNDS.md)")
            self.assertIn(m.group(1), output, f"limit {ident}: the installed compiler no longer says {m.group(1)}")


if __name__ == "__main__":
    unittest.main()
