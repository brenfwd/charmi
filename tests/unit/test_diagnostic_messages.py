"""Diagnostic wording, labels and rendering (the reject corpus only checks
codes and lines).  Each test compiles a small program through the driver
(``check`` mode) and inspects the reported diagnostics."""

from __future__ import annotations

import os
import shutil
import tempfile
import time
import unittest

from tests.unit.gaps import gap
from tests import compiler
from tests.procs import performance
from tests.unit.charmi_diag import Diag as Diagnostic
from tests.unit.charmi_diag import check_file

TICKET = """
const Ticket = linear struct {
    id: u32,
    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self
        id
    }
}
fn sink(t: Ticket) u32 { t.redeem() }
"""


class MessageTestCase(unittest.TestCase):
    def setUp(self) -> None:
        compiler.skip_without_charmi(self)  # not REQUIRES_CHARMI: its performance test skips in the unit stage
        self.tmp = tempfile.mkdtemp(prefix="charmi-msg-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, src: str) -> list[Diagnostic]:
        path = os.path.join(self.tmp, "t.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        return check_file(path)

    def only(self, src: str, code: str) -> Diagnostic:
        ds = self.check(src)
        self.assertEqual([d.code for d in ds], [code], [d.message for d in ds])
        return ds[0]


class RendererTests(unittest.TestCase):
    def render(self, text: str, needle: str) -> list[str]:
        """The human rendering of the diagnostic charmi reports for the first `needle` (an unknown name)."""
        import shutil
        import tempfile
        tmp = tempfile.mkdtemp(prefix="charmi-msg-")
        try:
            path = os.path.join(tmp, "x.charmi")
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
            ds = check_file(path)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        return ds[0].lines


    def caret_column(self, lines: list[str]) -> tuple[int, int, str]:
        # error[...], -->, empty gutter line, `N | <text>`, `  | ^^^ label`
        source = lines[3]
        carets = lines[4]
        bar = source.index("| ") + 2
        first = carets.index("^")
        return first - bar, carets.count("^"), source[bar:]

    def test_tabs_are_expanded_in_source_and_caret_lines(self):
        lines = self.render("fn f() {\n\t\tlet a = undefined_name\n}\n", "undefined_name")
        col, width, shown = self.caret_column(lines)
        self.assertNotIn("\t", shown)
        self.assertEqual(shown[col:col + width], "undefined_name")

    def test_wide_characters_take_two_columns(self):
        lines = self.render('fn f() void { let s = "é\U0001F600" let x = nope }\n', "nope")
        col, width, shown = self.caret_column(lines)
        # The emoji is two columns wide, so the caret sits one column further
        # right than the code-point count.
        self.assertEqual(col, shown.index("nope") + 1)
        self.assertEqual(width, 4)


class SemaMessageTests(MessageTestCase):
    def test_t0601_parameter_help_does_not_suggest_var_on_the_parameter(self):
        d = self.only("fn f(a: u32) void {\n    a = 5\n}\n", "T0601")
        self.assertIn("parameter", d.label)
        self.assertIn("parameters cannot be `var`", d.help)
        self.assertIn("&mut u32", d.help)

    def test_t0601_place_behind_shared_reference(self):
        d = self.only("const P = struct { x: u32 }\nfn f(p: &P) void {\n    p.x = 3\n}\n", "T0601")
        self.assertEqual(d.message, "cannot assign to `p.x`")
        self.assertIn("`&P`", d.help)
        self.assertIn("`&mut P`", d.help)
        self.assertNotIn("declare", d.help)

    def test_t0602_let_binding_help(self):
        d = self.only("pub fn main() i32 {\n    let x: u32 = 1\n    let r = &mut x\n    0\n}\n", "T0602")
        self.assertIn("declare `x` with `var`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_p0101_compound_assignment(self):
        # Reported by the range analysis at the operator, with sema's help.
        d = self.only("@no_trap\nfn f(a: u32, b: u32) u32 {\n    var v: u32 = b\n    v += a\n    v\n}\n", "P0101")
        self.assertIn("`+=`", d.message)
        self.assertEqual((d.span.line, d.span.col), (4, 7))
        self.assertIn("`v +%= a`", d.help)  # the wrapping compound assignment
        self.assertIn("saturating_add", d.help)
        self.assertTrue(any("[0, 4294967295]" in n for n in d.notes), d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0103_explains_the_self_parameter(self):
        src = ("const P = struct {\n    x: u32,\n    fn wrong(self: u32) u32 { self }\n"
               "    fn second(a: u32, self: Self) u32 { a }\n}\n"
               "pub fn main() i32 {\n    let p = P { x: 1 }\n    let a = p.wrong()\n    let b = p.second(1)\n    0\n}\n")
        ds = self.check(src)
        self.assertEqual([d.code for d in ds], ["T0103", "T0103"])
        self.assertIn("has type `u32`", ds[0].message)
        self.assertIn("not the first parameter", ds[1].message)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0002_once_per_cycle(self):
        ds = self.check("const X = Y\nconst Y = X\npub fn main() i32 { 0 }\n")
        self.assertEqual([(d.code, d.span.line) for d in ds], [("T0002", 2)])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_return_value_on_next_line_help(self):
        d = self.only("fn f() u32 {\n    return\n        5\n}\n", "T0001")
        self.assertIn("same line", d.help)
        self.assertNotRegex(d.help, r"\bD-[0-9]+\b")  # decision numbers are not shown to users

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_bang_is_not_negation(self):
        d = self.only("fn f(a: bool) bool { !a }\n", "N0006")
        self.assertIn("`not a`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_underscore_compound_assignment_is_t0601(self):
        d = self.only("pub fn main() i32 {\n    _ += 1\n    0\n}\n", "T0601")
        self.assertIn("`_`", d.message)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_p_error_in_const_has_no_i0002_cascade(self):
        ds = self.check("const MIN8: i8 = -128\nconst R = MIN8 / -1\npub fn main() i32 { 0 }\n")
        self.assertEqual([d.code for d in ds], ["P0103"])


class ComptimeMessageTests(MessageTestCase):
    """Comptime errors carry one label per
    comptime call site, innermost first and at most 10 (then a note), and
    one at the top-level evaluation site; errors inside an instance name
    the instance and its first call."""

    def test_c0004_frame_labels_and_cut_off(self):
        fns = ["fn f11(x: u32) u32 { x + 4000000000 }"]
        k = 10
        while k >= 0:
            fns.append(f"fn f{k}(x: u32) u32 {{ f{k + 1}(x) }}")
            k -= 1
        src = "\n".join(fns) + "\nconst BIG: u32 = {\n    f0(500000000)\n}\npub fn main() i32 { 0 }\n"
        d = self.only(src, "C0004")
        self.assertEqual(d.message, "`x + 4000000000` overflows `u32`: 500000000 + 4000000000")
        self.assertEqual(d.span.line, 1)
        labels = [(lab.span.line, lab.message) for lab in d.secondary]
        self.assertEqual(len(labels), 11)
        # f11 is called on line 2 (in f10), f10 on line 3, ...: innermost first.
        want = []
        line = 2
        while line < 12:
            want.append((line, "in this call, evaluated at compile time"))
            line += 1
        want.append((13, "evaluating the constant `BIG`"))
        self.assertEqual(labels, want)
        self.assertIn("... 2 more frames", d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_the_site_call_is_not_a_hidden_frame(self):
        # f(9, 1) is the evaluation site, then 9 recursive calls and `bottom`:
        # 10 call labels plus the site's own label, nothing hidden; the
        # recursion's repeated frames are drawn once per call site.
        src = ("fn bottom(a: u32, b: u32) u32 { a + b }\n"
               "fn f(n: u32, a: u32) u32 {\n    if n == 0 { bottom(a, 4294967295) } else { f2(n - 1, a) }\n}\n"
               "fn f2(n: u32, a: u32) u32 {\n    if n == 0 { bottom(a, 4294967295) } else { f(n - 1, a) }\n}\n"
               "const X = f(9, 1)\npub fn main() i32 { 0 }\n")
        d = self.only(src, "C0004")
        self.assertEqual([lab.span.line for lab in d.secondary], [3, 6, 6, 8])
        self.assertEqual([n for n in d.notes if "more frame" in n], [])
        d = self.only(src.replace("f(9, 1)", "f(14, 1)"), "C0004")
        self.assertIn("... 5 more frames", d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_c0003_for_a_comptime_argument_computed_by_comptime_code(self):
        # The signature names `T`, so the call is checked eagerly.
        d = self.only("fn pick(comptime T: type, x: T) T { x }\n"
                      "const X: u64 = {\n    var s: u64 = 0\n    var t: type = u64\n"
                      "    for i in 0..4 { s = s +% pick(t, i) }\n    s\n}\n"
                      "pub fn main() i32 { 0 }\n", "C0003")
        self.assertEqual(d.message, "`t` is not known when this call is checked")
        self.assertIn("names no comptime parameter", d.help)
        self.assertTrue(any("evaluated when the call is checked" in n for n in d.notes), d.notes)
        d = self.only("fn f(n: usize, a: [n]u8) usize { a.len }\npub fn main() i32 { 0 }\n", "C0003")
        self.assertEqual(d.message, "the parameter `n` is a run-time value; it is not known at compile time")
        d = self.only("fn c() u32 {\n    let base: u32 = 4\n"
                      "    let cl = fn |base| (x: u32) u32 { x +% comptime { base } }\n    cl(1)\n}\n"
                      "pub fn main() i32 { 0 }\n", "C0003")
        self.assertEqual(d.message, "the capture `base` is a run-time value; it is not known at compile time")
        self.assertEqual([(lab.span.line, lab.span.col) for lab in d.secondary], [(3, 18)])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_a_template_main_is_t0501(self):
        d = self.only("pub fn main(comptime n: i32) i32 { n }\n", "T0501")
        self.assertTrue(any("`comptime` parameters" in n for n in d.notes), d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_c0003_labels_the_declaration_and_the_parameter(self):
        d = self.only("fn zeros(comptime n: usize) [n]u8 { [0] ** n }\n"
                      "fn f(k: usize) usize { zeros(k).len }\npub fn main() i32 { 0 }\n", "C0003")
        self.assertEqual(d.message, "`k` is a run-time value; it is not known at compile time")
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(1, "the comptime parameter `n`"), (2, "`k` declared here")])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_c0001_and_c0002_carry_the_frame_labels(self):
        d = self.only('extern "c" { fn puts(s: *u8) i32 }\nfn say() i32 { unsafe { puts("x".ptr) } }\n'
                      "const S: i32 = {\n    say()\n}\npub fn main() i32 { 0 }\n", "C0001")
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(3, "evaluating the constant `S`"), (4, "in this call, evaluated at compile time")])
        d = self.only("fn spin() u32 {\n    spin()\n}\nconst S: u32 = {\n    spin()\n}\npub fn main() i32 { 0 }\n",
                      "C0002")
        self.assertEqual(d.span.line, 2)
        self.assertEqual([lab.span.line for lab in d.secondary], [2, 4])
        self.assertIn("bounded by the call depth", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_errors_in_an_instance_name_it(self):
        src = ("fn narrow(comptime n: u32) u8 {\n    let x: u8 = n\n    x\n}\n"
               "pub fn main() i32 {\n    let a = narrow(3)\n    let b = narrow(3)\n    0\n}\n")
        d = self.only(src, "T0001")
        self.assertEqual(d.span.line, 2)
        notes = [n for n in d.notes if n.startswith("in the instance")]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("in the instance `narrow(n = 3)`, first instantiated at "), notes)
        self.assertTrue(notes[0].endswith("t.charmi:6:13"), notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_long_struct_argument_is_abbreviated_in_the_instance_note(self):
        # A comptime struct argument too long to read is
        # `Table { .. }`, not the start of its bytes.
        src = ("const Table = struct { blob: []u8, n: u32 }\n"
               "const T = Table { blob: \"0123456789abcdefghijklmnopqrstuvwxyz0123456789\", n: 3 }\n"
               "fn row(comptime t: Table, comptime i: u32) u8 {\n    let x: u8 = i\n    x\n}\n"
               "pub fn main() i32 {\n    let a = row(T, 1)\n    0\n}\n")
        d = self.only(src, "T0001")
        notes = [n for n in d.notes if n.startswith("in the instance")]
        self.assertTrue(notes[0].startswith("in the instance `row(t = Table { .. }, i = 1)`"), notes)


class UserSpanTests(MessageTestCase):
    """Errors in library code that the user's code caused are reported at the user's code."""

    def test_shared_of_a_reference_keeps_its_argument_borrowed(self):
        # backlog ST2 was B0102 inside std/sync.charmi for `Shared(&T).init` (a view from two parameters);
        # since a rule change the handle borrows both arguments: writing `x` while it lives is
        # B0002 at the user's code, not in std.
        src = ("import std.sync.Shared\nimport std.heap\n\n"
               "pub fn main() void {\n    var x: i32 = 5\n"
               "    match Shared(&i32).init(heap.page(), &x) {\n        Ok(s) => {\n            x = 6\n"
               "            s.deinit()\n        },\n        Err(_) => {},\n    }\n}\n")
        ds = self.check(src)
        self.assertEqual([d.code for d in ds], ["B0002"], [d.message for d in ds])
        self.assertTrue(ds[0].span.path.endswith("t.charmi"), ds[0].span)
        self.assertEqual(ds[0].span.line, 8)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_recursion_a_dyn_conversion_closes_is_reported_once_at_it(self):
        # backlog T6: a ZlibWriter nested in a ZlibWriter through `dyn io.Writer` (checked, never run).
        src = ("import std.compress.deflate\nimport std.compress.zlib\nimport std.fs.File\nimport std.io\n\n"
               "pub fn main(env: Env) !void {\n    errdefer env.finish()\n    let a = env.allocator()\n"
               "    var f = File.create(env.fs(), \"nested.zz\")?\n    errdefer f.close()\n"
               "    var outer = zlib.ZlibWriter.init(dyn io.Writer(&mut f), deflate.Deflater.init(a, 1)?)\n"
               "    errdefer outer.deinit()\n"
               "    var inner = zlib.ZlibWriter.init(dyn io.Writer(&mut outer), deflate.Deflater.init(a, 9)?)\n"
               "    inner.close()?\n    outer.close()?\n    f.close()?\n    env.finish()\n    Ok({})\n}\n")
        ds = [d for d in self.check(src) if d.severity == "error"]
        self.assertEqual([d.code for d in ds], ["P0201"], [d.message for d in ds])
        d = ds[0]
        self.assertTrue(d.span.path.endswith("t.charmi"), d.span)
        self.assertEqual(d.span.line, 13)
        self.assertTrue(d.label.startswith("here `std.compress.zlib.ZlibWriter` becomes a `dyn std.io.Writer`"), d.label)
        self.assertTrue(d.notes[0].startswith("the method: `std.io.Writer."), d.notes)
        self.assertTrue(any(n.startswith("also through this view: ") for n in d.notes), d.notes)


class SyntaxMessageTests(MessageTestCase):
    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_struct_literal_in_if_head(self):
        src = ("const P = struct { x: u32 }\npub fn main() i32 {\n"
               "    if 1 == P { x: 1 }.x { return 1 }\n    0\n}\n")
        d = self.only(src, "S0001")
        self.assertIn("not allowed in `if` heads", d.message)
        self.assertIn("(P { ... })", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_c_style_operators(self):
        ds = self.check("fn f(a: bool, b: bool) bool { a && b }\nfn g(a: bool, b: bool) bool { a || b }\n")
        self.assertEqual([d.code for d in ds], ["S0001", "S0001"])
        self.assertIn("use `and`", ds[0].message)
        self.assertEqual(ds[0].span.end - ds[0].span.start, 2)
        self.assertIn("use `or`", ds[1].message)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_one_s0201_per_chain(self):
        ds = self.check("fn f(a: i32) bool {\n    a < a < a < a\n}\n")
        self.assertEqual([(d.code, d.span.col) for d in ds], [("S0201", 11)])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_invalid_leading_digit(self):
        ds = self.check("pub fn main() i32 {\n    let a: u32 = 0o8\n    0\n}\n")
        self.assertEqual([d.code for d in ds], ["S0005"])
        self.assertEqual(ds[0].message, "invalid digit `8` in octal literal")


class CheckerMessageTests(MessageTestCase):
    def test_l0101_shows_where_the_value_was_consumed(self):
        src = TICKET + ("fn f() u32 {\n    let t = Ticket.new(1)\n    let a = sink(t)\n"
                        "    a +% t.redeem()\n}\n")
        d = self.only(src, "L0101")
        labels = [(lab.span.line, lab.message) for lab in d.secondary]
        base = TICKET.count("\n")
        self.assertIn((base + 2, "`t` created here"), labels)
        self.assertIn((base + 3, "`t` consumed here"), labels)

    def test_l0002_shows_the_consuming_branch(self):
        src = TICKET + ("fn f(c: bool) u32 {\n    let t = Ticket.new(1)\n    if c {\n"
                        "        let _ = sink(t)\n    }\n    0\n}\n")
        ds = self.check(src)
        codes = [d.code for d in ds]
        self.assertIn("L0002", codes)
        d = ds[codes.index("L0002")]
        base = TICKET.count("\n")
        self.assertIn((base + 4, "`t` consumed here"), [(lab.span.line, lab.message) for lab in d.secondary])

    def test_b0101_escape_through_parameter_note(self):
        d = self.only("fn f(out: &mut &i32) void {\n    let x: i32 = 5\n    *out = &x\n}\n", "B0101")
        self.assertIn("outlives this function", d.notes[0])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_b0102_reference_to_temporary(self):
        # Decisions: a returned reference to a temporary is B0102 (was B0101).
        d = self.only("fn five() i32 { 5 }\nfn f() &i32 {\n    &five()\n}\n", "B0102")
        self.assertIn("not derived from a parameter", d.message)
        self.assertIn("a temporary", d.label)
        # At the returned expression, not the closing brace.
        self.assertEqual(d.span.line, 3)
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(3, "borrows a temporary, dropped at the end of the function")])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_b0101_temporary_stored_outside(self):
        d = self.only("fn five() i32 { 5 }\nfn f(out: &mut &i32) void {\n    *out = &five()\n}\n", "B0101")
        self.assertIn("temporary", d.message)
        self.assertEqual(d.span.line, 4)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_b0102_reference_to_local(self):
        d = self.only("fn f() &i32 {\n    let x = 5\n    &x\n}\n", "B0102")
        self.assertIn("`x`", d.label)
        self.assertIn("local of this function", d.notes[0])
        self.assertEqual(d.span.line, 3)
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(3, "borrows `x`, dropped at the end of the function")])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_places_through_references_use_auto_deref(self):
        # `r.x`, not `(*r).x`; a raw pointer keeps `(*p).x`.
        src = ("const S = struct { x: i32, y: i32 }\n"
               "fn f(r: &mut S) i32 {\n    let r2 = &mut *r\n    r.x = 5\n    r2.y = 1\n    r.y\n}\n")
        d = self.only(src, "B0001")
        self.assertIn("`r.x`", d.message)
        src2 = ("fn g(r: &mut [2]i32) i32 {\n    let a = &mut r[0]\n    let v = r[0]\n    *a = 1\n    v\n}\n")
        d2 = self.only(src2, "B0001")
        self.assertIn("`r[0]`", d2.message)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_places_auto_deref_through_several_references(self):
        # Decisions: `rr.a[1]` for `rr: &mut &mut S`, as written.
        src = ("const S = struct { x: i32, a: [2]i32 }\n"
               "fn two(rr: &mut &mut S) i32 {\n"
               "    let p = &mut rr.a[1]\n"
               "    let q = rr.a[1]\n"
               "    *p = 1\n"
               "    q\n"
               "}\n")
        d = self.only(src, "B0001")
        self.assertIn("`rr.a[1]`", d.message)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_one_conflict_per_place_and_position(self):
        # Decisions: `match o.t` by value reads the tag and moves the
        # payload; it is one error, not B0001 and B0002.
        src = ("const OptCur = struct { t: ?&mut i32 }\n"
               "fn opt_get(c: &mut OptCur) ?&mut i32 {\n"
               "    match &mut c.t {\n"
               "        Some(r) => Some(&mut **r),\n"
               "        None => None,\n"
               "    }\n"
               "}\n"
               "fn c() i32 {\n"
               "    var x = 1\n"
               "    var o = OptCur { t: Some(&mut x) }\n"
               "    let r = opt_get(&mut o)\n"
               "    match o.t { Some(p) => { *p = 3 }, None => {} }\n"
               "    match r { Some(p) => { *p = 4 }, None => {} }\n"
               "    0\n"
               "}\n")
        d = self.only(src, "B0001")
        self.assertEqual(d.span.line, 12)


class GenericMessageTests(MessageTestCase):
    """The instance notes, their chain
    and count, L0006's label and help, T0304's span and label."""

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_instance_note_names_types(self):
        src = ("fn max(comptime T: type, a: T, b: T) T { if a > b { a } else { b } }\n"
               "const P = struct { x: u8 }\n"
               "fn f(p: P, q: P) P { max(P, p, q) }\n")
        d = self.only(src, "T0006")
        self.assertEqual(d.span.line, 1)  # in the generic's body
        self.assertEqual(len(d.notes), 1)
        self.assertTrue(d.notes[0].startswith("in the instance `max(T = P)`, first instantiated at "), d.notes)
        self.assertTrue(d.notes[0].endswith(":3:22"), d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_library_internal_instance_adds_no_note_at_user_code(self):
        # ergo-staticmap: `static_map` instantiates `StaticMap.init` inside the
        # library; its duplicate-key C0005 at the user's code names only the
        # user's call, not the library's own instance.
        src = ("import std.collections.static_map\n"
               "const M = static_map(&[(\"a\", 1), (\"a\", 2)])\n"
               "pub fn main() void { _ = M.len() }\n")
        d = self.only(src, "C0005")
        self.assertEqual((d.span.line, d.span.col), (2, 34))  # at the second entry
        notes = [n for n in d.notes if n.startswith("in the instance")]
        self.assertEqual(len(notes), 1, d.notes)
        self.assertTrue(notes[0].startswith("in the instance `std.collections.static_map(K = []u8, V = i32, "), notes)
        self.assertTrue(notes[0].endswith("t.charmi:2:11"), notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_nested_instances_chain_innermost_first(self):
        src = ("fn inner(comptime T: type, a: T) bool { a > a }\n"
               "fn outer(comptime T: type, a: T) bool { inner(T, a) }\n"
               "const P = struct { x: u8 }\n"
               "fn f(p: P) bool { outer(P, p) }\n")
        d = self.only(src, "T0006")
        self.assertEqual(len(d.notes), 2, d.notes)
        self.assertTrue(d.notes[0].startswith("in the instance `inner(T = P)`, first instantiated at "))
        self.assertTrue(d.notes[0].endswith(":2:41"), d.notes)
        self.assertTrue(d.notes[1].startswith("in the instance `outer(T = P)`, first instantiated at "))

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_the_chain_shows_at_most_eight(self):
        src = "fn g0(comptime T: type, a: T) bool { a > a }\n"
        for i in range(1, 12):
            src += f"fn g{i}(comptime T: type, a: T) bool {{ g{i - 1}(T, a) }}\n"
        src += "const P = struct { x: u8 }\nfn f(p: P) bool { g11(P, p) }\n"
        d = self.only(src, "T0006")
        instance_notes = [n for n in d.notes if n.startswith("in the instance `")]
        self.assertEqual(len(instance_notes), 8)
        self.assertTrue(instance_notes[0].startswith("in the instance `g0(T = P)`"))
        self.assertIn("... in more instances", d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_same_error_of_two_instances_is_counted(self):
        src = ("fn f(comptime T: type, x: T) u8 { let a: u8 = 300 a }\n"
               "fn g() u8 { f(i32, 1) +% f(u16, 2) +% f(bool, true) }\n")
        d = self.only(src, "T0401")
        self.assertTrue(d.notes[0].startswith("in the instance `f(T = i32)`"), d.notes)
        self.assertIn("also reported for 2 more instances", d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_l0006_label_and_help(self):
        d = self.only("pub fn keep(comptime T: type, a: T, b: T) T { a }\n", "L0006")
        self.assertIn("`keep` fails the linear pre-check (L0001)", d.message)
        self.assertIn("`b`", d.message)
        labels = [lab.message for lab in d.secondary]
        self.assertIn("pre-checked with `T` linear", labels)
        name = [lab for lab in d.secondary if lab.message == "pre-checked with `T` linear"][0]
        self.assertEqual((name.span.line, name.span.col), (1, 8))
        self.assertIn("comptime assert_free(T)", d.help or "")

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0304_at_the_type_argument(self):
        src = (TICKET +
               "fn dup(comptime T: type, x: T) (T, T) {\n"
               "    comptime assert_free(T)\n"
               "    (x, x)\n"
               "}\n"
               "fn f() void { let p = dup(Ticket, Ticket.new(1)) }\n")
        d = self.only(src, "T0304")
        self.assertIn("`Ticket` is linear", d.message)
        self.assertEqual(d.span.line, src.count("\n"))  # the call's line
        self.assertEqual(src.split("\n")[d.span.line - 1][d.span.col - 1:d.span.col + 5], "Ticket")
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(src.count("\n") - 3, "required free by this `assert_free`")])
        self.assertTrue(d.notes[0].startswith("in the instance `dup(T = Ticket)`"), d.notes)


class GenericMessageFixTests(MessageTestCase):
    """Review fixes: notes of
    constructor evaluations, closures and members, the chain's trailer for
    CIR errors, bounded names, help texts that name writable types, C003s
    first, type names after the call."""

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_constructor_body_errors_are_counted_with_a_note(self):
        src = ("const Cfg = struct { t: type, n: usize }\n"
               "fn G(comptime c: Cfg) type { return struct { x: c.n } }\n"
               "fn f() void {\n"
               "    let g = G(Cfg { t: u8, n: 1 })\n"
               "    let h = G(Cfg { t: u16, n: 1 })\n"
               "}\n")
        ds = [d for d in self.check(src) if d.code == "T0001"]
        self.assertEqual(len(ds), 1, [d.message for d in ds])
        d = ds[0]
        self.assertEqual(d.span.line, 2)
        self.assertTrue(d.notes[0].startswith("in the instance `G(c = Cfg { t: u8, n: 1 })`"), d.notes)
        self.assertIn("also reported for 1 more instance", d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_constructed_type_const_gets_a_member_note(self):
        src = ("fn W(comptime n: u8) type {\n"
               "    return struct {\n"
               "        const BIG: u8 = n * 100\n"
               "        v: u8,\n"
               "    }\n"
               "}\n"
               "fn f() u8 { W(3).BIG }\n")
        d = self.only(src, "T0401")
        self.assertTrue(d.notes[0].startswith("in `W(3).BIG`, a member of `W(3)`, made at "), d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_closure_errors_of_an_instance_get_its_note(self):
        src = (TICKET +
               "fn mk(comptime T: type, x: T) u32 {\n"
               "    let c = fn |x| () u32 { 1 }\n"
               "    c()\n"
               "}\n"
               "fn f() u32 { mk(Ticket, Ticket.new(1)) }\n")
        d = self.only(src, "L0001")
        self.assertTrue(any(n.startswith("in the instance `mk(T = Ticket)`") for n in d.notes), d.notes)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_cir_error_chain_has_the_trailer(self):
        src = TICKET + "fn f0(comptime T: type, x: T) void { }\n"
        for i in range(1, 12):
            src += f"fn f{i}(comptime T: type, x: T) void {{ f{i - 1}(T, x) }}\n"
        src += "fn f() void { f11(Ticket, Ticket.new(1)) }\n"
        d = self.only(src, "L0001")
        instance_notes = [n for n in d.notes if n.startswith("in the instance `")]
        self.assertEqual(len(instance_notes), 8)
        self.assertEqual(d.notes[-1], "... in more instances")

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_c0002_depth_message_is_bounded(self):
        src = "fn F(comptime T: type) type { return F(?T) }\nfn f() void { let x: F(u8) = 1 }\n"
        ds = [d for d in self.check(src) if d.code == "C0002"]
        self.assertEqual(len(ds), 1)
        self.assertLess(len(ds[0].message), 160, ds[0].message)
        self.assertIn("...", ds[0].message)

    @performance
    def test_doubling_type_argument_is_c0002_quickly(self):
        t0 = time.process_time()
        d = self.only("fn deep(comptime T: type) u8 { deep((T, T)) }\nfn f() u8 { deep(u8) }\n", "C0002")
        self.assertIn("has more than 4096 parts", d.message)
        self.assertLess(len(d.message), 160)
        self.assertLess(time.process_time() - t0, 10.0)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_error_set_help_names_no_instance_set(self):
        src = ("const E = enum { Bad }\n"
               "fn parse(comptime T: type, x: T) !T { if x > 3 { return Err(E.Bad) } Ok(x) }\n"
               "const F = enum { Other }\n"
               "fn wrap(x: u8) F!u8 {\n"
               "    let v = parse(u8, x)?\n"
               "    Ok(v)\n"
               "}\n")
        d = self.only(src, "T0001")
        self.assertIn("parse(u8).Error", d.message)
        self.assertNotIn("return `parse(u8).Error!U`", d.help or "")
        self.assertIn("cannot be named", d.help or "")

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_second_type_of_a_call_is_numbered(self):
        src = ("fn E(comptime T: type) type {\n"
               "    const ts = [struct { v: T }, struct { w: T }]\n"
               "    return ts[1]\n"
               "}\n"
               "fn F(comptime T: type) type {\n"
               "    let first = struct { v: T }\n"
               "    let second = struct { w: T }\n"
               "    return second\n"
               "}\n"
               "fn f() void {\n"
               "    let a: u32 = E(u8) { w: 5 }\n"
               "    let b: u32 = F(u8) { w: 5 }\n"
               "}\n")
        ds = self.check(src)
        msgs = [d.message for d in ds if d.code == "T0001"]
        self.assertEqual(len(msgs), 2, msgs)
        self.assertIn("found `E(u8).struct#2`", msgs[0])
        self.assertIn("found `F(u8)`", msgs[1])  # its result expression: named after the call

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0001_nominal_names_for_anon_derived_consts_and_tail_ctors(self):
        src = (
            "fn Service(comptime S: type) type { return struct { pub const Spec = S } }\n"
            "fn Client(comptime Svc: type) type {\n"
            "    const H = struct { tag: u8 }\n"
            "    struct { tag: u8, h: H }\n"
            "}\n"
            "pub const Kv = Service(struct { pub a: u32 })\n"
            "pub const Clock = Service(struct { pub b: u64 })\n"
            "fn read(kv: &mut Client(Kv)) void {}\n"
            "fn f(clock: &mut Client(Clock)) void {\n"
            "    read(clock)\n"
            "}\n"
        )
        d = self.only(src, "T0001")
        self.assertIn("expected `&mut Client(Kv)`, found `&mut Client(Clock)`", d.message)
        self.assertNotIn("{struct@", d.message)
        self.assertNotIn(".struct#", d.message)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_l0006_comes_before_instance_errors(self):
        src = TICKET
        for i in range(60):
            src += f"pub fn leak{i}(comptime T: type, x: T) void {{ }}\n"
        src += "fn f() void {\n"
        for i in range(60):
            src += f"    leak{i}(Ticket, Ticket.new(1))\n"
        src += "}\n"
        ds = self.check(src)
        codes = [d.code for d in ds if d.severity == "error"]
        self.assertGreaterEqual(codes.count("L0006"), 40, codes[:5])


class HelpTextTests(MessageTestCase):
    """The `help` of diagnostics that once had none (ergo-diag-2)."""

    def diag(self, src: str, code: str) -> Diagnostic:
        ds = [d for d in self.check(src) if d.code == code]
        self.assertTrue(ds, code)
        return ds[0]

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0201_tuple_arity_help(self):
        d = self.diag("fn f() i32 {\n    let (a, b) = (1, 2, 3)\n    0\n}\n", "T0201")
        self.assertIn("add a `_` for each element", d.help)
        d = self.diag("fn f() i32 {\n    let (a, b, c) = (1, 2)\n    0\n}\n", "T0201")
        self.assertIn("remove 1 element from the pattern", d.help)

    def test_t0402_bit_cast_size_help(self):
        d = self.diag("fn f(x: u32) u64 { unsafe { @bit_cast(u64, x) } }\n", "T0402")
        self.assertIn("needs equal sizes", d.help)

    def test_t0402_float_to_integer_cast_help_names_try_from(self):
        for src in ("fn f(x: f64) i64 { x as i64 }\n", "fn f() i64 { 2.5 as i64 }\n"):
            help = self.diag(src, "T0402").help
            self.assertIn("`T.try_from(x)`", help)
            self.assertIn("exactly representable", help)
            self.assertNotIn("round_from", help)  # `round_from` makes floats, not integers

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0402_lossy_enum_cast_help(self):
        src = "const S = enum(u8) { A = 0, B = 200 }\nfn f() i8 { S.B as i8 }\n"
        self.assertIn("wider integer type", self.diag(src, "T0402").help)

    def test_t0601_invalid_assignment_target_help(self):
        d = self.diag("fn f() void {\n    1 = 2\n}\n", "T0601")
        self.assertIn("a variable, a field or an index", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_p0001_constant_index_help(self):
        d = self.diag("fn f() i32 {\n    let xs = [1, 2, 3]\n    xs[3]\n}\n", "P0001")
        self.assertIn("valid indexes are 0..=2", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0006_str_index_help(self):
        src = "import std.str.Str\nfn f() void {\n    let s = Str.lit(\"abc\")\n    let _ = s[0]\n}\n"
        self.assertIn("s.as_bytes()[i]", self.diag(src, "T0006").help)

    def test_return_and_block_value_help(self):
        d = self.diag("fn f() i32 {\n    return\n}\n", "T0001")
        self.assertIn("write `return <value of type i32>`", d.help)
        d = self.diag("fn f(c: bool) i32 {\n    let x: i32 = if c { 1 } else { }\n    x\n}\n", "T0001")
        self.assertIn("end the block with an expression of type `i32`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_s0002_unclosed_delimiter_help(self):
        d = self.diag("fn f() void {\n    let x = 1\n", "S0002")
        self.assertIn("closing delimiter", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_s0007_hex_byte_string_help(self):
        # a bad digit and an odd group each name the fix
        d = self.diag("const A: []u8 = x\"de ag\"\n", "S0007")
        self.assertIn("invalid hex digit `g`", d.message)
        self.assertIn("hex digits are `0-9 a-f A-F`, two per byte", d.help)
        d = self.diag("const A: []u8 = x\"0a f\"\n", "S0007")
        self.assertIn("add the missing one, or pad with a zero: `0f`", d.help)
        d = self.diag("fn f() void {\n    let a = x\"de ad\n    let b = \"hello\"\n}\n", "S0003")
        self.assertIn("after its first line a hex byte string holds only hex digits", d.help)
        d = self.diag("const A: []u8 = x\"0a aff\"\n", "S0007")
        self.assertIn("whitespace may separate bytes but not split one", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_s0007_uppercase_hex_prefix(self):
        # ergo-sweep: `X"..."` names the lowercase prefix instead of N0001 for `X` (and a did-you-mean)
        d = self.diag("fn f() void {\n    let b = X\"de ad\"\n}\n", "S0007")
        self.assertEqual(d.message, "a hex byte string starts with a lowercase `x`")
        self.assertEqual(d.help, "write `x\"...\"`")

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_s0007_in_a_raw_group_keeps_its_help(self):
        # ergo-sweep: an S0007 kept on a token of a raw brace group is reported with its help when the group is code
        d = self.diag("fn takes(x: []u8) usize { x.len }\nfn f() void {\n    let a = takes({ x\"zz\" })\n}\n", "S0007")
        self.assertIn("hex digits are `0-9 a-f A-F`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0101_comptime_help_written_and_extra(self):
        # a call that wrote every comptime parameter gets no all-or-none rule, and a call
        # with too many arguments says which have no parameter
        pre = "import std.mem\nfn f(c: []u8) bool {\n    "
        d = self.diag(pre + "mem.eql(u8, c)\n}\n", "T0101")
        self.assertEqual(d.help, "arguments are matched to parameters in order, comptime parameters first: "
                                 "`T` = argument 1, `a` = argument 2; no argument for `b`")
        d = self.diag(pre + "mem.eql(u8, c, c, c)\n}\n", "T0101")
        self.assertTrue(d.help.endswith("`b` = argument 3; argument 4 has no parameter: remove it"), d.help)
        d = self.diag(pre + "mem.eql(c, c, c, c, c)\n}\n", "T0101")
        self.assertTrue(d.help.endswith("`b` = argument 2; arguments 3 to 5 have no parameter: remove them"), d.help)
        two = "fn two(comptime A: type, comptime B: type, a: A, b: B) bool { true }\nfn g() bool {\n    "
        d = self.diag(two + "two(u8, u8, 1, 2, 3)\n}\n", "T0101")
        self.assertTrue(d.help.endswith("argument 5 has no parameter: remove it"), d.help)

    def test_t0101_argument_count_help(self):
        d = self.diag("fn f(xs: []u8) void {\n    let _ = xs.get(0, 1)\n}\n", "T0101")
        self.assertIn("remove the last argument", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0001_option_pattern_wording(self):
        d = self.diag("fn f(n: u32) bool {\n    n is Some(_)\n}\n", "T0001")
        self.assertIn("only matches an optional", d.message)
        self.assertIn("drop the pattern", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_n0004_does_not_show_instance_counter(self):
        src = (
            "const Shape = interface { fn area(self: &Self) u32 }\n"
            "fn Wrap(comptime T: type) type { return struct { inner: T } }\n"
            "fn f(comptime T: Shape, x: &Wrap(T)) u32 { dyn Shape(x).area() }\n"
            "fn g(comptime T: Shape, x: &Wrap(T)) u32 { x.area() }\n"
        )
        d = self.diag(src, "N0004")
        self.assertNotIn("#", d.message)

    def test_borrow_conflict_help(self):
        src = "fn f() void {\n    var x: u32 = 1\n    let r = &mut x\n    let q = &mut x\n    *r = 2\n    *q = 3\n}\n"
        self.assertIn("end the earlier borrow", self.diag(src, "B0001").help)
        self.assertIn("`r`, which holds the borrow, is last used on line 5", self.diag(src, "B0001").help)

    def test_n0001_did_you_mean_local_and_item(self):
        src = "const LIMIT: u32 = 3\nfn f(count: u32) u32 {\n    let total = count + 1\n    totl + LIMT\n}\n"
        ds = [d for d in self.check(src) if d.code == "N0001"]
        self.assertEqual(["did you mean `total`?", "did you mean `LIMIT`?"], [d.help for d in ds])

    def test_n0001_no_suggestion_for_a_distant_name(self):
        d = self.diag("fn f(count: u32) u32 {\n    zzzzzz\n}\n", "N0001")
        self.assertEqual("", d.help)

    def test_t0101_label_on_the_extra_arguments(self):
        d = self.diag("fn f(xs: []u8) void {\n    let _ = xs.get(0, 1, 2)\n}\n", "T0101")
        self.assertEqual((2, 23), (d.span.line, d.span.col))
        d = self.diag("fn g(a: u32) u32 { a }\nfn f() u32 {\n    g(1, 2)\n}\n", "T0101")
        self.assertEqual((3, 10), (d.span.line, d.span.col))
        self.assertIn("remove the last argument", d.help)

    def test_t0101_builtin_method_help(self):
        d = self.diag("fn f(p: *u8) void {\n    unsafe { let _ = p.add() }\n}\n", "T0101")
        self.assertIn("pass the missing argument", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_n0004_local_shadowing_an_import_alias(self):
        src = "import std.io\nconst Cfg = struct { a: u32 }\nfn f(io: Cfg) void {\n    io.println(\"x\")\n}\n"
        d = self.diag(src, "N0004")
        self.assertIn("a local here, so it hides the imported module `io`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_l0101_part_assignment_help(self):
        src = (
            TICKET
            + "fn dup(p: [257]Ticket) ([257]Ticket, [257]Ticket) {\n    var big = p\n    let a = big\n"
            + "    big[0] = Ticket.new(9)\n    (a, big)\n}\n"
        )
        d = self.diag(src, "L0101")
        self.assertIn("was consumed on line 13", d.help)
        self.assertIn("assign a whole new value", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_user_messages_hide_the_instance_counter(self):
        src = (
            "const Shape = interface { fn area(self: &Self) u32 }\n"
            "fn Wrap(comptime T: type) type { return struct { inner: T } }\n"
            "fn h(comptime T: Shape, x: Wrap(T)) u32 { x.zzz }\n"
        )
        self.assertNotIn("#", self.diag(src, "N0003").message)

    def test_l0101_use_after_consume_help(self):
        d = self.diag(TICKET + "fn twice() u32 {\n    let t = Ticket.new(7)\n    let a = t.redeem()\n    a +% t.redeem()\n}\n", "L0101")
        self.assertIn("was consumed on line 13", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_l0205_retire_fn_help(self):
        same_mod = (
            "const Handle = linear struct { fd: i32 }\n"
            "fn retire_handle(h: Handle) void { let Handle { fd: _ } = h }\n"
            "fn f() void {\n"
            "    defer let h = Handle { fd: 1 }\n"
            "}\n"
        )
        d_same = self.diag(same_mod, "L0205")
        self.assertIn("defer retire_handle(h)", d_same.help)

        # Cross-module linear type with a public retire fn: help qualifies with the module alias.
        pkg_dir = os.path.join(self.tmp, "pkg")
        os.makedirs(os.path.join(pkg_dir, "src"), exist_ok=True)
        with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "demo"\n')
        with open(os.path.join(pkg_dir, "src", "res.charmi"), "w", encoding="utf-8") as f:
            f.write(
                "pub const Token = linear struct { id: u32 }\n"
                "pub fn make_token() Token { Token { id: 1 } }\n"
                "pub fn retire_token(t: Token) void { let Token { id: _ } = t }\n"
            )
        main_p = os.path.join(pkg_dir, "src", "main.charmi")
        with open(main_p, "w", encoding="utf-8") as f:
            f.write(
                "import res\n"
                "pub fn main() void {\n"
                "    defer let tok = res.make_token()\n"
                "}\n"
            )
        ds = check_file(main_p)
        self.assertEqual([d.code for d in ds], ["L0205"], [d.message for d in ds])
        self.assertIn("defer res.retire_token(tok)", ds[0].help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_k0205_names_both_sources_across_cli_app_structs(self):
        pkg_dir = os.path.join(self.tmp, "cli_k0205")
        os.makedirs(os.path.join(pkg_dir, "src"), exist_ok=True)
        with open(os.path.join(pkg_dir, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "tuff"\n')
        main_p = os.path.join(pkg_dir, "src", "main.charmi")
        with open(main_p, "w", encoding="utf-8") as f:
            f.write(
                "import std.cli\n"
                "@cli.app(\"App A\", name = \"tuff\")\n"
                "const AppA = struct { @cli.arg(\"Port\", default = \"8080\") pub port: u16 }\n"
                "@cli.app(\"App B\", name = \"tuff\")\n"
                "const AppB = struct { @cli.arg(\"Host\", default = \"localhost\") pub host: []u8 }\n"
                "pub fn main(env: Env) void {\n"
                "    defer env.finish()\n"
                "    let a = cli.parse(AppA, &env)\n"
                "    defer a.deinit()\n"
                "    let b = cli.parse(AppB, &env)\n"
                "    defer b.deinit()\n"
                "}\n"
            )
        ds = check_file(main_p)
        k_diags = [d for d in ds if d.code == "K0205"]
        self.assertTrue(k_diags, [d.message for d in ds])
        msg = k_diags[0].message
        self.assertIn("AppA", msg)
        self.assertIn("AppB", msg)
        self.assertIn("first from", msg)
        self.assertIn("second from", msg)


if __name__ == "__main__":
    unittest.main()


class InterfaceMessageTests(MessageTestCase):
    """T0301 / T0302 wording, notes and labels
    ."""

    WRITER = """
const IoError = enum { Short }
const Writer = interface {
    const MAX: usize
    fn write(self: &mut Self, buf: []u8) IoError!usize
    fn flush(self: &mut Self) IoError!void
    fn write_all(self: &mut Self, buf: []u8) IoError!void { Ok({}) }
}
fn greet(comptime W: Writer, w: &mut W) void {}
"""

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_several_mismatches_are_one_error_with_a_note_each(self):
        d = self.only(self.WRITER + """
const File = struct {
    pub const MAX: u32 = 1
    pub fn write(self: File, buf: []u8) IoError!usize { Ok(0) }
    pub fn write_all(self: &mut File, buf: []u8) void {}
}
pub fn main() i32 {
    var f = File {}
    greet(File, &mut f)
    0
}
""", "T0301")
        self.assertIn("`File` does not satisfy the interface `Writer` (4 members missing or different)", d.message)
        self.assertEqual(d.label, "the argument of `W` must satisfy `Writer`")
        # One note per member, in member-table order.
        self.assertEqual(d.notes, [
            "`File.MAX` has type `u32`, `Writer` requires `const MAX: usize`",
            "`write` takes `self: File`, `Writer` requires `self: &mut Self`",
            "missing method `fn flush(self: &mut Self) IoError!void`",
            "`File.write_all` returns `void`, `Writer` requires `IoError!void` "
            "(`fn write_all(self: &mut Self, buf: []u8) IoError!void`)",
        ])
        labels = [lab.message for lab in d.secondary]
        self.assertEqual(labels.count("required here"), 4)
        self.assertEqual(labels.count("declared here"), 3)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_conflict_at_the_interface_labels_the_earlier_member(self):
        d = self.only("""
const A = interface { fn f(self: &Self) u32 }
const B = interface {
    A
    fn f(self: &Self) u64
}
pub fn main() i32 { 0 }
""", "T0301")
        self.assertIn("interface `B` declares `f` twice with different signatures", d.message)
        self.assertEqual(d.span.line, 5)
        self.assertEqual([lab.message for lab in d.secondary], ["`f` first declared here"])
        self.assertEqual(d.secondary[0].span.line, 2)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0302_names_the_interface(self):
        d = self.only("""
const Writer = interface { fn write(self: &mut Self, b: u8) u32 }
fn f(comptime W: Writer, w: &mut W) void { w.flush() }
pub fn main() i32 { 0 }
""", "T0302")
        self.assertEqual(d.message, "`flush` is not a member of `Writer`")
        self.assertEqual(d.label, "not a member of `Writer`")
        self.assertEqual(d.span.line, 3)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_default_method_help_on_a_concrete_type(self):
        d = self.only("""
const Writer = interface {
    fn write(self: &mut Self, b: u8) u32
    fn twice(self: &mut Self, b: u8) u32 { self.write(b) +% self.write(b) }
}
const File = struct { pub fn write(self: &mut File, b: u8) u32 { 1 } }
pub fn main() i32 {
    var f = File {}
    let n = f.twice(1)
    0
}
""", "N0004")
        self.assertIn("`twice` is a default method of `Writer`; call `Writer.twice(&mut f, ...)`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_default_method_help_for_a_reference_receiver(self):
        # The receiver is already a `&mut File`: no second borrow, and no
        # `...` for a default without arguments.
        d = self.only("""
const Wr = interface {
    fn write(self: &mut Self, b: u8) u32
    fn twice(self: &mut Self) u32 { self.write(1) +% self.write(1) }
}
const File = struct { pub fn write(self: &mut File, b: u8) u32 { 1 } }
fn go(t: &mut File) u32 { t.twice() }
pub fn main() i32 { 0 }
""", "N0004")
        self.assertIn("call `Wr.twice(t)`", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_t0302_wording_for_uses_that_are_no_member(self):
        # A member used as a value is labelled as such; a value of a
        # constrained type used as another type, and an opaque `S.Item`
        #
        d = self.only("""
const Show = interface { fn id(self: &Self) u32 }
fn f(comptime S: Show) u32 { let g = S.id
 0 }
pub fn main() i32 { 0 }
""", "T0302")
        self.assertEqual(d.message, "the method `Show.id` cannot be used as a value")
        self.assertEqual(d.label, "a method, used as a value")
        d = self.only("""
const Any = interface {}
fn f(comptime W: Any, x: W) bool {
    comptime assert_free(W)
    not x
}
pub fn main() i32 { 0 }
""", "T0302")
        self.assertEqual(d.message, "mismatched types: expected `bool`, found a value of type `W`")
        self.assertEqual(d.label, "expected `bool`, which is not a member of `Any`")
        d = self.only("""
const Src = interface { const Item: type, fn next(self: &mut Self) Self.Item }
fn f(comptime S: Src, s: &mut S) u32 {
    comptime assert_free(S.Item)
    s.next().double()
}
pub fn main() i32 { 0 }
""", "T0302")
        self.assertEqual(d.message, "`double` is not a member of `S.Item`")
        self.assertEqual(d.label, "`S.Item` has no members")

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_constant_notes(self):
        d = self.only("""
const Db = interface { const D: f64 }
const Int = struct { pub const D = 16 }
fn d(comptime T: Db) f64 { T.D }
pub fn main() i32 {
    let x = d(Int)
    0
}
""", "T0301")
        self.assertEqual(d.notes, ["`Int.D` is the integer constant 16, which is no float (write `16.0`); `Db` "
                                   "requires `const D: f64`"])

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_return_type_on_the_next_line(self):
        d = self.only("""
const B = interface {
    fn c(self: &Self)
        u32
}
pub fn main() i32 { 0 }
""", "N0005")
        self.assertIn("write `fn c(self: &Self) u32` on one line", d.help)

    @gap("compiler/src/sema/TODO.md", "diagnostic texts, codes and notes of tests/unit/test_diagnostic_messages.py")
    def test_interface_as_a_value_type(self):
        d = self.only("""
const Writer = interface { fn write(self: &mut Self, b: u8) u32 }
fn f(w: &Writer) void {}
pub fn main() i32 { 0 }
""", "N0005")
        self.assertEqual(d.message, "`Writer` is an interface, not a type")
        self.assertIn("comptime W: Writer", d.help)
        self.assertIn("dyn Writer", d.help)
