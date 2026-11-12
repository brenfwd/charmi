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
            self.assertEqual(sorted(it["label"] for it in r["items"]), ["fast", "tls"])
            line2, ch2 = find(MAIN, 'feature("tls', 0, len('feature("'))
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line2, ch2 + 1)))
            self.assertIn('feature "tls"', h)
            self.assertIn("turns on: fast", h)
            self.assertIn("off in this build", h)
        finally:
            code = c.shutdown_and_exit()
            shutil.rmtree(tmp, ignore_errors=True)
            self.assertEqual(code, 0)


MAIN_OPT = """import std.build

pub fn main() i32 {
    let n = build.option(u32, "max_players")
    0
}
"""
TOML_OPT = '[package]\nname = "app"\n\n[options]\nmax_players = 20\nmotd = "hi"\n'


class OptionNameTest(unittest.TestCase):
    """The same for ``build.option(T, "..")`` (D-2151): the second argument names an option."""

    def test_completion_and_hover(self):
        tmp = tempfile.mkdtemp(prefix="charmi-lsp-opt-")
        c = LspClient()
        try:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "charmi.toml"), "w") as f:
                f.write(TOML_OPT)
            with open(os.path.join(tmp, "src", "main.charmi"), "w") as f:
                f.write(MAIN_OPT)
            c.initialize()
            uri = uri_of(os.path.join(tmp, "src", "main.charmi"))
            c.open(uri, MAIN_OPT)
            line, ch = find(MAIN_OPT, 'option(u32, "max', 0, len('option(u32, "'))
            r = c.request("textDocument/completion", c.pos(uri, line, ch))
            self.assertEqual(sorted(it["label"] for it in r["items"]), ["max_players", "motd"])
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch + 2)))
            self.assertIn('option "max_players": an integer', h)
            self.assertIn("default: 20", h)
            self.assertIn("in this build: 20", h)
        finally:
            code = c.shutdown_and_exit()
            shutil.rmtree(tmp, ignore_errors=True)
            self.assertEqual(code, 0)


if __name__ == "__main__":
    unittest.main()
