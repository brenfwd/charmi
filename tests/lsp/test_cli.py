"""The language server and std.cli (phase 11u, D-1807): hover on a field shows its `///` doc text and, for a field
with `@cli.arg(..)`, its command-line spelling (`-p`, `--port`, the env name; `<root>` for a positional); a field without
`@cli.arg` shows no spelling; a list shows `<ops>...` or "repeatable", a `count` field "counted".  Completion inside `@cli.arg(` offers `arg`'s fields (11q-2's annotation completion)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_features import hover_text

PROGRAM = """\
import std.cli
import std.cli.Argv
import std.heap

const Config = struct {
    /// Port to listen on.
    @cli.arg(short = 'p', default = "80", env = "PORT") pub port: u16,
    @cli.arg("Directory", positional) pub web_root: []u8,
    @cli.arg(long = "dry-run") pub dry: bool,
    @cli.arg("Output", positional) pub out_file: []u8,
    pub plain_field: bool,
    @cli.arg("Operations", positional) pub ops: [][]u8,
    @cli.arg("Tag") pub tag: [][]u8,
    @cli.arg("More output", count, short = 'v') pub verbose: u8,
}

pub fn main() i32 {
    let argv = Argv { words: &["x", "r"], env: &[] }
    if cli.try_parse(Config, &argv, heap.page()) is Ok(parsed) {
        parsed.deinit()
        0
    } else {
        1
    }
}
"""


class CliTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("cli.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls):
        assert cls.c.shutdown_and_exit() == 0

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_clean(self):
        self.assertEqual(self.diags, [])

    def test_option_spelling_and_doc(self):
        h = self.hover("port: u16")
        self.assertIn("Port to listen on.", h)
        self.assertIn("command line (`std.cli`): `-p`, `--port`, env `PORT`", h)

    def test_positional_and_long(self):
        self.assertIn("command line (`std.cli`): `<web-root>`", self.hover("web_root: []u8"))
        self.assertIn("command line (`std.cli`): `--dry-run`", self.hover("dry: bool"))

    def test_bare_flag(self):
        # a bare name among the arguments is a `bool` field set to true (D-3074)
        self.assertIn("command line (`std.cli`): `<out-file>`", self.hover("out_file: []u8"))

    def test_lists_and_counts(self):
        self.assertIn("command line (`std.cli`): `<ops>...`", self.hover("ops: [][]u8"))
        self.assertIn("`--tag`, repeatable (each value collected)", self.hover("tag: [][]u8"))
        self.assertIn("`-v`, `--verbose`, counted (`-vv` is 2)", self.hover("verbose: u8"))

    def test_no_annotation(self):
        self.assertNotIn("command line", self.hover("plain_field: bool"))

    def test_completion_of_arg_fields(self):
        line, ch = find(PROGRAM, "@cli.arg(long", 0, 9)
        r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
        items = r["items"] if isinstance(r, dict) else r
        labels = [i["label"] for i in items]
        for f in ("short", "env", "default", "positional", "flatten", "subcommand", "count"):
            self.assertIn(f, labels)


if __name__ == "__main__":
    unittest.main()
