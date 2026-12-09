"""Manifest lints in the language server (decision manifest-lints): `[lints] max_file_lines` (X0103) and
`[audit] deny_unsafe` (F0002) are diagnostics of the open file, with their help.

    uv run python -m unittest tests.lsp.test_manifest_lints
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)
from lsp_client import LspClient  # noqa: E402

LONG = "pub fn main() void {}\n" + "// filler\n" * 8
UNSAFE = "pub fn main() void {\n    let x: u8 = 1\n    let p = &x as *u8\n    unsafe { let _ = *p }\n}\n"


class ManifestLintTests(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.mkdtemp(prefix="charmi-lsp-lints-")
        self.xdg = os.path.join(self.dir, "xdg")
        self.client = LspClient(env={"XDG_CACHE_HOME": self.xdg})
        self.client.initialize()

    def tearDown(self) -> None:
        self.client.close()
        shutil.rmtree(self.dir, ignore_errors=True)

    def diagnostics(self, toml: str, text: str) -> list:
        os.makedirs(os.path.join(self.dir, "src"), exist_ok=True)
        with open(os.path.join(self.dir, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "p"\nversion = "0.1.0"\n' + toml)
        path = os.path.join(self.dir, "src", "main.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return self.client.open("file://" + path, text)

    def test_file_over_the_limit_is_an_error_on_its_first_line(self) -> None:
        ds = [d for d in self.diagnostics("\n[lints]\nmax_file_lines = 5\n", LONG) if d.get("code") == "X0103"]
        self.assertEqual(len(ds), 1, ds)
        self.assertEqual(ds[0]["severity"], 1)
        self.assertEqual(ds[0]["range"]["start"], {"line": 0, "character": 0})
        self.assertIn("9 lines long", ds[0]["message"])
        self.assertIn("split it into modules", ds[0]["message"])

    def test_no_limit_no_diagnostic(self) -> None:
        self.assertEqual([d for d in self.diagnostics("", LONG) if d.get("code") == "X0103"], [])

    def test_unsafe_is_an_error_at_its_keyword(self) -> None:
        ds = [d for d in self.diagnostics("\n[audit]\ndeny_unsafe = true\n", UNSAFE) if d.get("code") == "F0002"]
        self.assertEqual(len(ds), 1, ds)
        self.assertEqual(ds[0]["range"]["start"], {"line": 3, "character": 4})
        self.assertIn("allow_unsafe", ds[0]["message"])


if __name__ == "__main__":
    unittest.main()
