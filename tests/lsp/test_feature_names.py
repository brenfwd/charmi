"""Hover and completion of feature names in ``build.feature("..")`` (phase 12f, D-2043)."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from tests.lsp.lsp_client import LspClient, find
from tests.lsp.test_packages import hover_text, uri_of

MAIN = """import std.build

pub fn main() i32 {
    comptime if build.feature("tls") { return 1 }
    0
}
"""
TOML = '[package]\nname = "app"\n\n[features]\ndefault = ["fast"]\nfast = []\ntls = ["fast"]\n'


class FeatureNameTest(unittest.TestCase):
    def test_completion_and_hover(self):
        tmp = tempfile.mkdtemp(prefix="charmi-lsp-feat-")
        c = LspClient()
        try:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "charmi.toml"), "w") as f:
                f.write(TOML)
            with open(os.path.join(tmp, "src", "main.charmi"), "w") as f:
                f.write(MAIN)
            c.initialize()
            uri = uri_of(os.path.join(tmp, "src", "main.charmi"))
            c.open(uri, MAIN)
            line, ch = find(MAIN, 'feature("tls', 0, len('feature("'))
            r = c.request("textDocument/completion", c.pos(uri, line, ch))
            self.assertEqual(sorted(it["label"] for it in r["items"]), ["tls"])
            r = c.request("textDocument/completion", c.pos(uri, line, ch - 0))
            line2, ch2 = find(MAIN, 'feature("tls', 0, len('feature("'))
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line2, ch2 + 1)))
            self.assertIn('feature "tls"', h)
            self.assertIn("turns on: fast", h)
            self.assertIn("off in this build", h)
        finally:
            code = c.shutdown_and_exit()
            shutil.rmtree(tmp, ignore_errors=True)
            self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
