"""The language server and phase 11m's inferred escape summaries (decisions
D-1720), end to end over JSON-RPC: hover on a function (its declaration or a
call) names, for each parameter that can hold a reference, whether a call
borrows it for the call only or the function may keep or return it; a
function whose parameters hold no reference and a generic get no such line.
A parameter stored behind another inside a handle names that parameter
(D-2853).  Boundary annotations (D-1721): a parameter declared `@noescape` / `@escapes`
says so in the hover, hover on the attribute explains it, and completion after
`@` before a parameter offers both."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for

PROGRAM = """\
const Lexer = struct {
    pub last: []u8,
    pub pos: usize,

    pub fn skip(self: &mut Self, chars: []u8) void {
        if chars.len > 0 { self.pos = self.pos +% 1 }
    }

    pub fn remember(self: &mut Self, chars: []u8) void {
        self.last = chars
    }
}

fn first(a: []u8, b: []u8) []u8 {
    if b.len > a.len { return a }
    a
}

fn count(n: u32) u32 { n +% 1 }

fn size(comptime T: type, xs: []T) usize { xs.len }

pub fn main() void {
    var lx = Lexer { last: "", pos: 0 }
    lx.skip(" ;")
    lx.remember("ab")
    let f = first("x", "yz")
    let n = count(2)
    let m = size(u8, f)
    lx.pos = lx.pos +% (n as usize) +% m
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    contents = result["contents"]
    if isinstance(contents, dict):
        return contents.get("value", "")
    return str(contents)


class EscapeHoverTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("escape_hover.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_read_only_parameter_is_borrowed_for_the_call(self):
        text = self.hover("fn skip", 3)
        self.assertIn("inferred (D-1720):", text)
        self.assertIn("`chars` is borrowed for the call only", text)

    def test_stored_parameter_may_be_kept(self):
        text = self.hover("lx.remember", 3)
        self.assertIn("`chars` may be kept beyond the call", text)
        self.assertIn("`self` is borrowed for the call only", text)

    def test_returned_parameter(self):
        text = self.hover("fn first", 3)
        self.assertIn("`a` may be returned", text)
        self.assertIn("`b` is borrowed for the call only", text)

    def test_no_reference_parameters_no_line(self):
        self.assertNotIn("inferred (D-1720)", self.hover("fn count", 3))

    def test_generic_no_line(self):
        self.assertNotIn("inferred (D-1720)", self.hover("fn size", 3))

    def test_hover_on_parameter_read_only(self):
        text = self.hover("chars: []u8) void {\n        if chars", 1)
        self.assertIn("inferred (D-1720): `chars` is borrowed for the call only", text)

    def test_hover_on_parameter_kept_and_use(self):
        text = self.hover("chars: []u8) void {\n        self.last", 1)
        self.assertIn("inferred (D-1720): `chars` may be kept beyond the call", text)
        use_text = self.hover("self.last = chars", 13)
        self.assertIn("inferred (D-1720): `chars` may be kept beyond the call", use_text)

    def test_hover_on_parameter_returned(self):
        text = self.hover("a: []u8, b: []u8", 0)
        self.assertIn("inferred (D-1720): `a` may be returned", text)


PROMISE_PROGRAM = """\
const Sink = interface {
    fn put(self: &mut Self, @noescape bytes: []u8) void
}

const Counter = @satisfies(Sink) struct {
    pub n: usize,

    pub fn put(self: &mut Self, bytes: []u8) void { self.n = self.n +% bytes.len }
}

const Lexer = struct {
    pub last: []u8,
    pub pos: usize,

    pub fn note(self: &mut Self, @noescape chars: []u8) void {
        self.pos = self.pos +% chars.len
    }

    pub fn reserve(self: &mut Self, @escapes chars: []u8) void {
        self.pos = self.pos +% chars.len
    }
}

pub fn main() void {
    var c = Counter { n: 0 }
    let s = dyn Sink(&mut c)
    s.put("ab")
    var lx = Lexer { last: "", pos: 0 }
    lx.note(" ;")
    lx.reserve(";")
}
"""


class EscapePromiseTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("escape_promise.charmi")
        cls.diags = cls.c.open(cls.uri, PROMISE_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def hover(self, needle: str, delta: int = 0) -> str:
        line, ch = find(PROMISE_PROGRAM, needle, 0, delta)
        return hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))

    def test_no_diagnostics(self):
        self.assertEqual(self.diags, [])

    def test_promised_parameter(self):
        text = self.hover("fn note", 3)
        self.assertIn("`chars` is borrowed for the call only (promised: `@noescape`)", text)

    def test_reserved_parameter(self):
        text = self.hover("fn reserve", 3)
        self.assertIn("`chars` may be returned and kept (declared: `@escapes`)", text)

    def test_hover_on_the_attribute(self):
        self.assertIn("does not keep the argument", self.hover("@noescape chars", 2))

    def test_complete_before_a_parameter(self):
        text = PROMISE_PROGRAM.replace("@escapes chars", "@esc chars")
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, "@esc", 0, 4)
            items = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))["items"]
            labels = [i["label"] for i in items]
        finally:
            self.c.change(self.uri, 3, [{"text": PROMISE_PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)
        self.assertIn("escapes", labels)
        self.assertIn("noescape", labels)

    def test_hover_on_promised_parameter(self):
        text = self.hover("chars: []u8) void {\n        self.pos = self.pos +% chars", 1)
        self.assertIn("inferred (D-1720): `chars` is borrowed for the call only (promised: `@noescape`)", text)

    def test_complete_inside_fn_type(self):
        text = PROMISE_PROGRAM + "\nconst Emit = fn(&mut Lexer, @esc []u8) void\n"
        self.c.change(self.uri, 2, [{"text": text}])
        self.c.diagnostics_for(self.uri, 2)
        try:
            line, ch = find(text, "@esc []u8", 0, 4)
            items = self.c.request("textDocument/completion", self.c.pos(self.uri, line, ch))["items"]
            labels = [i["label"] for i in items]
        finally:
            self.c.change(self.uri, 3, [{"text": PROMISE_PROGRAM}])
            self.c.diagnostics_for(self.uri, 3)
        self.assertIn("escapes", labels)
        self.assertIn("noescape", labels)


BEHIND_PROGRAM = """\
import std.collections.Deque
import std.fiber.JoinHandle
import std.fiber.Scheduler

fn put32(q: &mut Deque(JoinHandle(u32)), h: JoinHandle(u32)) void {
    match q.try_push_back(h) { Ok(_) => {}, Err((_, h2)) => { let _ = h2.join() } }
}

fn spawn_into(s: &Scheduler, q: &mut Deque(JoinHandle(u32)), x: &mut u32) void {
    match s.spawn(65536, fn |x| () u32 { *x }) {
        Ok(h) => put32(q, h),
        Err((_, f)) => { let _ = f },
    }
}

pub fn main() void {}
"""


class EscapeBehindTest(unittest.TestCase):
    """A parameter stored behind another inside a handle (D-2853): the hover
    names the parameter whose memory receives it."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("escape_behind.charmi")
        cls.diags = cls.c.open(cls.uri, BEHIND_PROGRAM)

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def test_stored_behind_names_the_target(self):
        line, ch = find(BEHIND_PROGRAM, "fn spawn_into", 0, 3)
        text = hover_text(self.c.request("textDocument/hover", self.c.pos(self.uri, line, ch)))
        # `x` reaches the fiber through a raw anchor, so it also counts as returned (untracked, D-1720).
        self.assertIn("`x` may be returned and kept (stored behind `q`)", text)
        self.assertIn("`q` may be returned and kept;", text)


if __name__ == "__main__":
    unittest.main()
