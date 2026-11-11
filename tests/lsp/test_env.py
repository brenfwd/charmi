"""The language server and phase 5f's `Env` (decisions D-255, D-262), end
to end over JSON-RPC: `pub fn main(env: Env) !void` and the test forms
`test "x" (env: Env)` / `test "y" (alloc: Allocator)` report no error; hover
on `Env` shows std.env's linear `Env` with its doc comment; definition jumps
into std/env.charmi; completion after `env.` offers the accessors and after
`caps.` the fields; the test parameter is indexed (hover, definition)."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
import std.mem.Allocator
import std.mem.Box
import std.testing

fn run(env: &Env) !void {
    let out = env.stdout()
    out.print("hi\\n")?
    let caps = env.caps()
    let n = caps.args.len()
    if n == 0 { return Err(error.NoArgs) }
    Ok({})
}

pub fn main(env: Env) !void {
    let r = run(&env)
    env.finish()
    r
}

test "reads" (env: Env) {
    let n = env.args().len()
    env.finish()
    testing.expect(n > 0)?
}

test "boxes" (alloc: Allocator) {
    let b = Box(u32).new(alloc, 3)?
    let v = *b.get()
    b.deinit()
    testing.expect(v == 3)?
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class EnvFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("env_features.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0, text: str = PROGRAM) -> str:
        line, ch = find(text, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_hover_env(self):
        h = self.hover("Env) !void")
        self.assertIn("Env", h)
        self.assertIn("linear", h)
        self.assertIn("capabilities of the running process", h)

    def test_definition_of_env(self):
        line, ch = find(PROGRAM, "Env) !void")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch + 1))
        self.assertEqual(len(r), 1, r)
        self.assertTrue(r[0]["uri"].endswith("/std/env.charmi"), r)

    def test_hover_accessor(self):
        h = self.hover("stdout()", 1)
        self.assertIn("fn stdout(self: &std.env.Env) std.io.Stdout", h)

    def test_test_parameter_is_indexed(self):
        h = self.hover("env.args().len()")
        self.assertIn("env", h)
        self.assertIn("Env", h)
        line, ch = find(PROGRAM, "alloc, 3")
        r = self.c.request("textDocument/definition", self.c.pos(self.uri, line, ch + 1))
        self.assertEqual(len(r), 1, r)
        dline, _ = find(PROGRAM, "alloc: Allocator) {")
        self.assertEqual(r[0]["range"]["start"]["line"], dline)

    def complete(self, old: str, new: str, at: str, version: int) -> list[str]:
        text = PROGRAM.replace(old, new)
        self.c.change(self.uri, version, [{"text": text}])
        self.c.diagnostics_for(self.uri, version)
        try:
            line, ch = find(text, at, 0, len(at))
            r = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))
            return [i["label"] for i in r["items"]]
        finally:
            self.c.change(self.uri, version + 1, [{"text": PROGRAM}])
            self.c.diagnostics_for(self.uri, version + 1)

    def test_completion_after_env(self):
        labels = self.complete("    let out = env.stdout()\n", "    let out = env.stdout()\n    env.\n",
                               "    env.", 10)
        for m in ("stdin", "stdout", "stderr", "fs", "clock", "spawner", "args", "vars", "allocator",
                  "alloc_stats", "caps", "finish"):
            self.assertIn(m, labels)
        self.assertNotIn("stdout_tok", labels)

    def test_completion_after_caps(self):
        labels = self.complete("    let n = caps.args.len()\n", "    let n = caps.args.len()\n    caps.\n",
                               "    caps.", 20)
        for m in ("stdin", "stdout", "stderr", "fs", "clock", "spawner", "args", "vars", "alloc"):
            self.assertIn(m, labels)


class StdModuleHoverTest(unittest.TestCase):
    """Hovers inside std/env.charmi itself (phase 5f)."""

    def test_hover_in_std_env(self):
        import os
        root = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
        path = os.path.join(root, "std", "env.charmi")
        with open(path, encoding="utf-8") as f:
            text = f.read()
        c = LspClient()
        try:
            c.initialize()
            uri = "file://" + path
            self.assertEqual(c.open(uri, text), [])
            line, ch = find(text, "io.stdout_of(&self.stdout_tok)", 0, 3)
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            # std/env.charmi is module std.env, its imports std.* (D-1961)
            self.assertIn("fn stdout_of(t: &std.io.StdioToken) std.io.Stdout", h)
            line, ch = find(text, "pub fn stdout(self", 0, 8)
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            self.assertIn("fn stdout(self: &Env) std.io.Stdout", h)
            line, ch = find(text, "pub fn finish", 0, 7)
            h = hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))
            # inside its own module a type prints by its short name; other modules' stay qualified
            self.assertIn("pub fn finish(self: Env) void", h)
            self.assertNotIn("std.env.Env", h)
        finally:
            c.shutdown_and_exit()


if __name__ == "__main__":
    unittest.main()
