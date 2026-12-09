"""Commands `charmi code` replaces (docs/design/agent-lsp-cli.md, Migration) still work and warn once.

* each deprecated command or flag prints exactly one `warning: ... is deprecated` line on stderr, naming its
  replacement, and keeps its own result (`fmt --fix` formats the file; the others answer `--help`);
* with `--json` the line is one `{"event":"deprecated",...}` on stdout and nothing on stderr.

    uv run python -m unittest tests.charmc.test_deprecated   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 120.0
# (arguments, the replacement the warning names)
CASES = [
    (["fix", "--help"], "charmi code fix"),
    (["fix", "--imports", "--help"], "charmi code fix imports"),
    (["fix", "-e", "--help"], "charmi code rewrite --rule -"),
    (["rename", "--help"], "charmi code rename SYMBOL NEW"),
    (["rename", "--map", "--help"], "charmi code apply -"),
    (["move", "--help"], "charmi code move SYMBOL MODULE"),
    (["move", "--batch", "--help"], "charmi code apply -"),
]


class Deprecated(unittest.TestCase):
    def setUp(self) -> None:
        _compiler.skip_without_charmc(self)
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def charmc(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), *args], cwd=self.tmp, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def warnings(self, r: subprocess.CompletedProcess) -> list[str]:
        return [ln for ln in r.stderr.splitlines() if "is deprecated" in ln]

    def test_each_warns_once(self) -> None:
        for args, new in CASES:
            with self.subTest(args=args):
                r = self.charmc(*args)
                lines = self.warnings(r)
                self.assertEqual(len(lines), 1, r.stderr)
                self.assertTrue(lines[0].startswith("warning: `charmi "), lines[0])
                self.assertIn(f"use `{new}", lines[0])

    def test_fmt_fix_warns_and_formats(self) -> None:
        path = os.path.join(self.tmp, "a.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write("fn   main() void {}\n")
        r = self.charmc("fmt", "--fix", path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(len(self.warnings(r)), 1, r.stderr)
        self.assertIn("use `charmi code fix`", r.stderr)
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read(), "fn main() void {}\n")
        self.assertEqual(self.warnings(self.charmc("fmt", path)), [])

    def test_json_mode_is_an_event(self) -> None:
        r = self.charmc("rename", "--json", "--help")
        self.assertEqual(self.warnings(r), [], r.stderr)
        events = [json.loads(ln) for ln in r.stdout.splitlines() if ln.startswith('{"event":"deprecated"')]
        self.assertEqual(events, [{"event": "deprecated", "old": "charmi rename",
                                   "new": "charmi code rename SYMBOL NEW"}])


if __name__ == "__main__":
    unittest.main()
