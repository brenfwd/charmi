"""`T.fields` read from another package lists
only `pub` fields.  When that hides every field of a user's struct and the
instance doing it then reports an error, each error gets a note saying why the
list was empty.  An empty list alone is legal (std.collections and std.json
probe it), so a program without errors stays silent."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def check(src: str) -> str:
    with tempfile.TemporaryDirectory() as d:
        path = os.path.join(d, "main.charmi")
        with open(path, "w") as f:
            f.write(src)
        proc = subprocess.run(compiler.command() + ["check", path], cwd=ROOT, stdout=subprocess.PIPE,
                              stderr=subprocess.STDOUT, text=True, timeout=300)
        return proc.stdout


JSON = """
import std.env.Env
import std.io
import std.json

const Secret = struct {
    a: u32,
    b: u32,
}

const Point = struct {
    pub x: u32,
    y: u32,
}

pub fn main(env: Env) !void {
    var stdout = env.stdout()
    let out = dyn io.Writer(&mut stdout)
    var w = json.Writer.init(out, json.Pretty.compact())
    let r = json.encode(%s, &%s, &mut w)
    env.finish()
    r
}
"""

PIPE = """
import std.heap
import std.pipe
import std.wire.*

const P = Protocol { endian: .Big, varint: VarKind.LEB, bools: .Strict, prefix: .Varint, max_len: 64 }
const F = Framing { prefix: .U16, max_bytes: None, min: 1, max: 1024 }

const Io = pipe.Stack(struct {
    framing: pipe.Framed(P, F),
})

pub fn main() void {
    var link = Io.init(heap.page())
    link.deinit()
}
"""

LOCAL = """
const S = struct {
    a: u32,
}

pub fn main() void {
    let n = comptime S.fields.len
}
"""


NOTE = "was empty: the one field of"


class HiddenFieldsTests(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "std.pipe layers of an `Io` stack (C0005)")
    def test_private_pipe_stack_error_gets_the_note(self) -> None:
        out = check(PIPE)
        self.assertIn("error[C0005]", out)
        self.assertIn("has no layers std.pipe can see: declare them as `pub` fields", out)
        self.assertIn(".fields` at ", out)
        self.assertIn(NOTE, out)
        self.assertIn("is private to its module, and reflection from another package lists only `pub` fields "
                      "(declare them `pub` if this code may read them)", out)

    def test_no_error_no_note(self) -> None:
        out = check(JSON % ("Point", "Point { x: 1, y: 2 }"))
        self.assertNotIn("error", out)
        self.assertNotIn("was empty", out)
        self.assertNotIn("warning", out)

    def test_pub_field_no_note(self) -> None:
        out = check(JSON % ("Point", "Point { x: 1, y: 2 }"))
        self.assertNotIn("was empty", out)

    def test_inside_the_module_is_silent(self) -> None:
        self.assertNotIn("was empty", check(LOCAL))


if __name__ == "__main__":
    unittest.main()
