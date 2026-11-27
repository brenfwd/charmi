"""The language server's code actions, end to end
over JSON-RPC: an L0001 offers "Add `defer x.<release>()`" right after the binding (the
release method chosen from the type, `deinit` first); a linear struct without a release
method offers "Generate `deinit`" (its linear fields released in reverse declaration
order, `?T` when present, free fields skipped), also as the L0001 fix of a value of that
type; every action is checked by re-analysing the edited document and is not offered
when the result would not compile.  Each "after" text is opened again and must have no
error the "before" text did not have."""

from __future__ import annotations

import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, pos_to_offset, uri_for

PROGRAM = """\
import std.collections.List
import std.sync.Mutex

const Conn = linear struct {
    fd: i32,
    pub fn close(self: Self) void { let Conn { fd: _ } = self }
}

const Buf = linear struct {
    n: u32,
    pub fn deinit(self: Self) void { let Buf { n: _ } = self }
}

const Session = linear struct {
    id: u32,
    conn: Conn,
    buf: ?Buf,
    name: &u8,
}

const Bag = linear struct {
    items: List(Buf),
}

const Guarded = linear struct {
    lock: Mutex(Buf),
}

const Pinned = linear struct {
    n: u32,
    pub const DISPOSABLE: bool = false
    pub fn deinit(self: Self) void { let Pinned { n: _ } = self }
}

const Stuck = linear struct {
    lock: Mutex(Pinned),
}

fn open(fd: i32) Conn { Conn { fd: fd } }

fn use_conn(fd: i32) u32 {
    let c = open(fd)
    let n = 1u32
    n
}

fn early(stop: bool) u32 {
    let b = Buf { n: 1 }
    if stop { return 0 }
    b.deinit()
    1
}

fn session(fd: i32, name: &u8) void {
    let s = Session { id: 1, conn: open(fd), buf: None, name: name }
}

fn take(b: Buf, n: u32) u32 {
    n +% 1
}

pub fn main() void {}
"""


def apply_edits(text: str, edits: list) -> str:
    spans = sorted(((pos_to_offset(text, e["range"]["start"]), pos_to_offset(text, e["range"]["end"]),
                     e["newText"]) for e in edits), key=lambda x: x[0])
    out, at = [], 0
    for s, e, new in spans:
        out.append(text[at:s])
        out.append(new)
        at = max(at, e)
    out.append(text[at:])
    return "".join(out)


class CodeActionTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("code_actions.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.n = 0

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.shutdown_and_exit()

    def actions_at(self, needle: str, delta: int = 0) -> list:
        off = PROGRAM.index(needle) + delta
        pos = offset_to_pos(PROGRAM, off)
        return self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": self.uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })

    def titles(self, actions: list) -> list:
        return [a["title"] for a in actions]

    def after(self, action: dict) -> tuple[str, list]:
        """The text after `action` and the codes of its errors, opened as a new document."""
        edits = action["edit"]["changes"][self.uri]
        text = apply_edits(PROGRAM, edits)
        CodeActionTest.n += 1
        diags = self.c.open(uri_for(f"code_actions_after_{self.n}.charmi"), text)
        return text, [d.get("code") for d in diags if d.get("severity") == 1]

    def l0001_lines(self) -> list:
        return sorted(d["range"]["start"]["line"] for d in self.diags if d.get("code") == "L0001")

    def test_before_has_four_l0001(self):
        self.assertEqual(len(self.l0001_lines()), 4)

    def test_release_before_a_one_line_return(self):
        acts = self.actions_at("return 0", 2)
        titles = self.titles(acts)
        self.assertIn("Release `b` before this `return`", titles)
        act = acts[titles.index("Release `b` before this `return`")]
        text, errors = self.after(act)
        self.assertIn("    if stop {\n        b.deinit()\n        return 0\n    }\n", text)
        self.assertEqual(errors.count("L0001"), 3)

    def test_add_defer_for_a_parameter(self):
        acts = self.actions_at("fn take(b", 8)
        self.assertEqual(self.titles(acts), ["Add `defer b.deinit()`"])
        text, errors = self.after(acts[0])
        self.assertIn("fn take(b: Buf, n: u32) u32 {\n    defer b.deinit()\n    n +% 1", text)
        self.assertEqual(errors.count("L0001"), 3)

    def test_add_defer_with_the_types_release_method(self):
        acts = self.actions_at("    n\n}\n\nfn early", 6)
        self.assertEqual(self.titles(acts), ["Add `defer c.close()`"])
        a = acts[0]
        self.assertEqual(a["kind"], "quickfix")
        self.assertTrue(a.get("isPreferred"))
        self.assertEqual(a["diagnostics"][0]["code"], "L0001")
        text, errors = self.after(a)
        self.assertIn("    let c = open(fd)\n    defer c.close()\n    let n = 1u32\n", text)
        self.assertEqual(errors.count("L0001"), 3)  # the other two remain

    def test_the_fix_is_offered_on_the_binding_too(self):
        self.assertEqual(self.titles(self.actions_at("let c = open")), ["Add `defer c.close()`"])

    def test_add_defer_on_an_early_return(self):
        acts = self.actions_at("return 0")
        self.assertEqual(self.titles(acts), ["Add `defer b.deinit()`", "Release `b` before this `return`"])
        text, errors = self.after(acts[0])
        self.assertIn("    let b = Buf { n: 1 }\n    defer b.deinit()\n", text)
        self.assertEqual(errors.count("L0001"), 3)

    def test_l0001_on_a_type_without_release_generates_deinit(self):
        acts = self.actions_at("let s = Session")
        self.assertEqual(self.titles(acts),
                         ["Generate `deinit` for `Session` and add `defer s.deinit()`"])
        text, errors = self.after(acts[0])
        self.assertIn(
            "    name: &u8,\n\n"
            "    pub fn deinit(self: Self) void {\n"
            "        let Session { id: _, conn, buf, name: _ } = self\n"
            "        if buf is Some(v) { v.deinit() }\n"
            "        conn.close()\n"
            "    }\n}\n", text)
        self.assertIn("    let s = Session { id: 1, conn: open(fd), buf: None, name: name }\n"
                      "    defer s.deinit()\n", text)
        self.assertEqual(errors.count("L0001"), 3)

    def test_generate_deinit_on_the_declaration(self):
        acts = self.actions_at("const Session", 6)
        self.assertEqual(self.titles(acts), ["Generate `deinit` for `Session`"])
        self.assertEqual(acts[0]["kind"], "refactor.rewrite")
        self.assertNotIn("diagnostics", acts[0])
        _, errors = self.after(acts[0])
        self.assertEqual(errors.count("L0001"), 4)

    def test_no_generator_where_a_release_exists(self):
        self.assertEqual(self.actions_at("const Buf", 6), [])

    def test_a_list_of_non_disposable_values_is_drained(self):
        acts = self.actions_at("const Bag", 6)
        self.assertEqual(self.titles(acts), ["Generate `deinit` for `Bag`"])
        text, _ = self.after(acts[0])
        self.assertIn("        items.drain_each(Buf.deinit).free_empty()\n", text)

    def test_an_action_that_would_not_compile_is_not_offered(self):
        # `Mutex(Pinned).deinit()` needs a releasable `Pinned`, and `DISPOSABLE = false` says it is not: the check
        # rejects the generated body.  `Mutex(Buf)` releases its `Buf` by `deinit`, so `Guarded` gets one.
        self.assertEqual(self.actions_at("const Stuck", 6), [])
        self.assertEqual(self.titles(self.actions_at("const Guarded", 6)), ["Generate `deinit` for `Guarded`"])

    def titles_at(self, src: str, needle: str) -> list:
        CodeActionTest.n += 1
        uri = uri_for(f"code_actions_titles_{self.n}.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index(needle))
        return [a["title"] for a in self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})]

    def check_doc_fix(self, src: str, needle: str, expected_title: str, expect_clean: bool = True, delta: int = 0) -> tuple[str, list]:
        CodeActionTest.n += 1
        uri = uri_for(f"code_actions_extra_{self.n}.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index(needle) + delta)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })
        titles = [a["title"] for a in acts]
        self.assertIn(expected_title, titles, f"got {titles} at {needle!r}")
        act = acts[titles.index(expected_title)]
        text = apply_edits(src, act["edit"]["changes"][uri])
        diags = self.c.open(uri_for(f"code_actions_extra_after_{self.n}.charmi"), text)
        errs = [d.get("code") for d in diags if d.get("severity") == 1]
        if expect_clean:
            self.assertEqual(errs, [], f"errors after {expected_title}: {diags}\n{text}")
        return text, errs

    def test_fallible_release_defer_and_non_fallible_rejection(self):
        src = (
            "const E = enum { Bad }\n"
            "const File = linear struct {\n"
            "    fd: i32,\n"
            "    pub fn close(self: Self) E!void {\n"
            "        let File { fd: _ } = self\n"
            "        Ok()\n"
            "    }\n"
            "}\n"
            "fn ok_fn() E!void {\n"
            "    let f = File { fd: 1 }\n"
            "    return Ok()\n"
            "}\n"
            "fn no_err() void {\n"
            "    let g = File { fd: 2 }\n"
            "    return\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        # `defer f.close()` would drop `close()`'s error (L0206): the success path closes with `?` instead.
        self.assertNotIn("Add `defer f.close()`", self.titles_at(src, "return Ok()"))
        text_ret, _ = self.check_doc_fix(src, "return Ok()", "Release `f` before this `return`", expect_clean=False)
        self.assertIn("    f.close()?\n    return Ok()\n", text_ret)
        # Non-fallible function `no_err` must NOT be offered `Release g before this return` (`g.close()?` fails to check).
        uri = uri_for("code_actions_fallible_reject.charmi")
        self.c.open(uri, src)
        pos = offset_to_pos(src, src.index("    return\n}") + 4)
        acts = self.c.request("textDocument/codeAction", {
            "textDocument": {"uri": uri},
            "range": {"start": pos, "end": pos},
            "context": {"diagnostics": []},
        })
        self.assertNotIn("Release `g` before this `return`", [a["title"] for a in acts])

    def test_option_linear_local_release(self):
        src = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn maybe(flag: bool) ?Buf { if flag { Some(Buf { n: 1 }) } else { None } }\n"
            "fn f(flag: bool) void {\n"
            "    let o = maybe(flag)\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        text, _ = self.check_doc_fix(src, "let o = maybe", "Release `o` before end of scope")
        self.assertIn("    if o is Some(v) { v.deinit() }\n", text)

    def test_tuple_pattern_bindings(self):
        src = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn pair() (Buf, Buf) { (Buf { n: 1 }, Buf { n: 2 }) }\n"
            "fn f() void {\n"
            "    let (a, b) = pair()\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        text, errs = self.check_doc_fix(src, "let (a, b)", "Add `defer a.deinit()`", expect_clean=False)
        self.assertEqual(errs, ["L0001"])
        text2, _ = self.check_doc_fix(text, "b) = pair()", "Add `defer b.deinit()`")
        self.assertIn("defer a.deinit()", text2)
        self.assertIn("defer b.deinit()", text2)

    def test_errdefer_when_consumed_on_success(self):
        src = (
            "const E = enum { Fail }\n"
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn check(ok: bool) E!void { if ok { Ok() } else { Err(E.Fail) } }\n"
            "fn build(ok: bool) E!Buf {\n"
            "    let b = Buf { n: 1 }\n"
            "    check(ok)?\n"
            "    Ok(b)\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        text, _ = self.check_doc_fix(src, "let b = Buf", "Add `errdefer b.deinit()`")
        self.assertIn("    let b = Buf { n: 1 }\n    errdefer b.deinit()\n    check(ok)?\n", text)

    def test_duplicate_and_borrowed_release(self):
        src_dup = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn dup() void {\n"
            "    let b = Buf { n: 1 }\n"
            "    b.deinit()\n"
            "    b.deinit()\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        after1, _ = self.check_doc_fix(src_dup, "    b.deinit()\n}", "Remove duplicate release", delta=4)
        self.assertEqual(after1.count("b.deinit()"), 1)

        src_borr = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn borrowed(b: &Buf) void {\n"
            "    b.deinit()\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        after2, _ = self.check_doc_fix(src_borr, "fn borrowed(b: &Buf) void {\n    b.deinit()", "Remove release of borrowed value", delta=len("fn borrowed(b: &Buf) void {\n    "))
        self.assertEqual(after2.count("b.deinit()"), 0)

    def test_borrow_and_clone_quick_fixes(self):
        src_t0001 = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn read_b(b: &Buf) u32 { b.n }\n"
            "fn f() u32 {\n"
            "    let b = Buf { n: 1 }\n"
            "    let n = read_b(b)\n"
            "    b.deinit()\n"
            "    n\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        t1, _ = self.check_doc_fix(src_t0001, "read_b(b)", "Borrow instead of move (`&b`)", delta=7)
        self.assertIn("read_b(&b)", t1)

        src_clone = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "    pub fn clone(self: &Self) Buf { Buf { n: self.n } }\n"
            "}\n"
            "fn take(b: Buf) void { b.deinit() }\n"
            "fn read_b(b: &Buf) u32 { b.n }\n"
            "fn twice() void {\n"
            "    let b = Buf { n: 1 }\n"
            "    take(b)\n"
            "    take(b)\n"
            "}\n"
            "fn while_borrowed() u32 {\n"
            "    var b = Buf { n: 2 }\n"
            "    let r = &b\n"
            "    take(b)\n"
            "    let n = read_b(r)\n"
            "    b.deinit()\n"
            "    n\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        t2, _ = self.check_doc_fix(src_clone, "    take(b)\n    take(b)", "Clone value (`b.clone()`)", expect_clean=False, delta=21)
        self.assertIn("take(b.clone())", t2)
        t3, _ = self.check_doc_fix(src_clone, "    let r = &b\n    take(b)", "Clone value (`b.clone()`)", expect_clean=False, delta=24)
        self.assertIn("take(b.clone())", t3)

    def test_shared_slice_write_quick_fix(self):
        # T0601 / T0602 at an element of a shared slice: the fix makes the declaration a `[]mut T`.
        src = (
            "fn f() i32 {\n"
            "    var b = [1, 2, 3]\n"
            "    let s: []i32 = b[0..]\n"
            "    s[1] = 7\n"
            "    b[1]\n"
            "}\n"
            "fn g(p: []u8) void {\n"
            "    if p.len > 0 { p[0] = 1 }\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        t1, _ = self.check_doc_fix(src, "s[1] = 7", "Make `s` a `[]mut` slice", expect_clean=False)
        self.assertIn("let s: []mut i32 = (&mut b)[0..]", t1)
        t2, _ = self.check_doc_fix(src, "p[0] = 1", "Make `p` a `[]mut` slice", expect_clean=False)
        self.assertIn("fn g(p: []mut u8)", t2)

    def test_formatter_on_changed_range_preserves_unrelated_lines(self):
        import os, subprocess, sys
        sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tests"))
        import compiler
        src = (
            "const Buf = linear struct {\n"
            "    n: u32,\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n"
            "fn messy(  )   void { }\n"
            "fn leak() void {\n"
            "    let b = Buf { n: 1 }\n"
            "}\n"
            "pub fn main() void {}\n"
        )
        text, _ = self.check_doc_fix(src, "let b = Buf", "Add `defer b.deinit()`")
        # Untouched messy line stays verbatim, while edited function is formatted.
        self.assertIn("fn messy(  )   void { }\n", text)
        self.assertIn("fn leak() void {\n    let b = Buf { n: 1 }\n    defer b.deinit()\n}\n", text)
        # Clean input remains `fmt --check` clean after the code action.
        clean_src = (
            "const Buf = linear struct {\n"
            "    n: u32,\n\n"
            "    pub fn deinit(self: Self) void { let Buf { n: _ } = self }\n"
            "}\n\n"
            "fn leak() void {\n"
            "    let b = Buf { n: 1 }\n"
            "}\n\n"
            "pub fn main() void {}\n"
        )
        clean_after, _ = self.check_doc_fix(clean_src, "let b = Buf", "Add `defer b.deinit()`")
        fmt_chk = subprocess.run([compiler.charmc_binary(), "fmt", "--check", "-"], input=clean_after, capture_output=True, text=True)
        self.assertEqual(fmt_chk.returncode, 0, fmt_chk.stdout + fmt_chk.stderr)


if __name__ == "__main__":
    unittest.main()
