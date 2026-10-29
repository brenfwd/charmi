"""Diagnostic wording, labels and rendering (the reject corpus only checks
codes and lines).  Each test compiles a small program through the driver
(``check`` mode) and inspects the reported diagnostics."""

from __future__ import annotations

import os
import shutil
import tempfile
import unittest

from charmi0 import driver
from charmi0.diagnostics import Diagnostic, Diagnostics, SourceFile, Span, render_human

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
        self.tmp = tempfile.mkdtemp(prefix="charmi0-msg-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def check(self, src: str) -> list[Diagnostic]:
        path = os.path.join(self.tmp, "t.charmi")
        with open(path, "w", encoding="utf-8") as f:
            f.write(src)
        diags = Diagnostics()
        driver.compile_file(path, driver.Options(check_only=True), diags)
        return diags.sorted()

    def only(self, src: str, code: str) -> Diagnostic:
        ds = self.check(src)
        self.assertEqual([d.code for d in ds], [code], [d.message for d in ds])
        return ds[0]


class RendererTests(unittest.TestCase):
    def render(self, text: str, needle: str) -> list[str]:
        src = SourceFile("x.charmi", text)
        start = text.index(needle)
        d = Diagnostic("N001", "msg", Span(src, start, start + len(needle)), label="here")
        return render_human(d).split("\n")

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
        lines = self.render('let s = "é\U0001F600" let x = nope\n', "nope")
        col, width, shown = self.caret_column(lines)
        # The emoji is two columns wide, so the caret sits one column further
        # right than the code-point count.
        self.assertEqual(col, shown.index("nope") + 1)
        self.assertEqual(width, 4)


class SemaMessageTests(MessageTestCase):
    def test_t005_parameter_help_does_not_suggest_var_on_the_parameter(self):
        d = self.only("fn f(a: u32) void {\n    a = 5\n}\n", "T005")
        self.assertIn("parameter", d.label)
        self.assertIn("parameters cannot be `var`", d.help)
        self.assertIn("&mut u32", d.help)

    def test_t005_place_behind_shared_reference(self):
        d = self.only("const P = struct { x: u32 }\nfn f(p: &P) void {\n    p.x = 3\n}\n", "T005")
        self.assertEqual(d.message, "cannot assign to `p.x`")
        self.assertIn("`&P`", d.help)
        self.assertIn("`&mut P`", d.help)
        self.assertNotIn("declare", d.help)

    def test_t006_let_binding_help(self):
        d = self.only("pub fn main() i32 {\n    let x: u32 = 1\n    let r = &mut x\n    0\n}\n", "T006")
        self.assertIn("declare `x` with `var`", d.help)

    def test_p001_compound_assignment(self):
        # Reported by the range analysis (D-114) at the operator, with sema's help.
        d = self.only("fn f(a: u32, b: u32) u32 {\n    var v: u32 = b\n    v += a\n    v\n}\n", "P001")
        self.assertIn("`+=`", d.message)
        self.assertEqual((d.span.line, d.span.col), (3, 7))
        self.assertIn("`v = v +% a`", d.help)
        self.assertIn("saturating_add", d.help)
        self.assertNotIn("+%=", d.help)
        self.assertTrue(any("[0, 4294967295]" in n for n in d.notes), d.notes)

    def test_t017_explains_the_self_parameter(self):
        src = ("const P = struct {\n    x: u32,\n    fn wrong(self: u32) u32 { self }\n"
               "    fn second(a: u32, self: Self) u32 { a }\n}\n"
               "pub fn main() i32 {\n    let p = P { x: 1 }\n    let a = p.wrong()\n    let b = p.second(1)\n    0\n}\n")
        ds = self.check(src)
        self.assertEqual([d.code for d in ds], ["T017", "T017"])
        self.assertIn("has type `u32`", ds[0].message)
        self.assertIn("not the first parameter", ds[1].message)

    def test_t018_once_per_cycle(self):
        ds = self.check("const X = Y\nconst Y = X\npub fn main() i32 { 0 }\n")
        self.assertEqual([(d.code, d.span.line) for d in ds], [("T018", 2)])

    def test_return_value_on_next_line_help(self):
        d = self.only("fn f() u32 {\n    return\n        5\n}\n", "T001")
        self.assertIn("same line", d.help)
        self.assertIn("D-038", d.help)

    def test_bang_is_not_negation(self):
        d = self.only("fn f(a: bool) bool { !a }\n", "N006")
        self.assertIn("`not a`", d.help)

    def test_underscore_compound_assignment_is_t005(self):
        d = self.only("pub fn main() i32 {\n    _ += 1\n    0\n}\n", "T005")
        self.assertIn("`_`", d.message)

    def test_p_error_in_const_has_no_t015_cascade(self):
        ds = self.check("const MIN8: i8 = -128\nconst R = MIN8 / -1\npub fn main() i32 { 0 }\n")
        self.assertEqual([d.code for d in ds], ["P003"])


class ComptimeMessageTests(MessageTestCase):
    """Phase 4a (decisions D-139, D-142): comptime errors carry one label per
    comptime call site, innermost first and at most 10 (then a note), and
    one at the top-level evaluation site; errors inside an instance name
    the instance and its first call."""

    def test_c009_frame_labels_and_cut_off(self):
        fns = ["fn f11(x: u32) u32 { x + 4000000000 }"]
        k = 10
        while k >= 0:
            fns.append(f"fn f{k}(x: u32) u32 {{ f{k + 1}(x) }}")
            k -= 1
        src = "\n".join(fns) + "\nconst BIG: u32 = {\n    f0(500000000)\n}\npub fn main() i32 { 0 }\n"
        d = self.only(src, "C009")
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

    def test_the_site_call_is_not_a_hidden_frame(self):
        # f(9, 1) is the evaluation site, then 9 recursive calls and `bottom`:
        # 10 call labels plus the site's own label, nothing hidden (D-144).
        src = ("fn bottom(a: u32, b: u32) u32 { a + b }\n"
               "fn f(n: u32, a: u32) u32 {\n    if n == 0 { bottom(a, 4294967295) } else { f2(n - 1, a) }\n}\n"
               "fn f2(n: u32, a: u32) u32 {\n    if n == 0 { bottom(a, 4294967295) } else { f(n - 1, a) }\n}\n"
               "const X = f(9, 1)\npub fn main() i32 { 0 }\n")
        d = self.only(src, "C009")
        self.assertEqual(len(d.secondary), 11)
        self.assertEqual([n for n in d.notes if "more frame" in n], [])
        d = self.only(src.replace("f(9, 1)", "f(14, 1)"), "C009")
        self.assertIn("... 5 more frames", d.notes)

    def test_c008_for_a_comptime_argument_computed_by_comptime_code(self):
        d = self.only("fn twice(comptime n: u64) u64 { n *% 2 }\n"
                      "const X: u64 = {\n    var s: u64 = 0\n    for i in 0..4 { s = s +% twice(i) }\n    s\n}\n"
                      "pub fn main() i32 { 0 }\n", "C008")
        self.assertEqual(d.message, "`i` is not known when this call is checked")
        self.assertTrue(any("evaluated when the call is checked" in n for n in d.notes), d.notes)
        d = self.only("fn f(n: usize, a: [n]u8) usize { a.len }\npub fn main() i32 { 0 }\n", "C008")
        self.assertEqual(d.message, "the parameter `n` is a run-time value; it is not known at compile time")
        d = self.only("fn c() u32 {\n    let base: u32 = 4\n"
                      "    let cl = fn |base| (x: u32) u32 { x +% comptime { base } }\n    cl(1)\n}\n"
                      "pub fn main() i32 { 0 }\n", "C008")
        self.assertEqual(d.message, "the capture `base` is a run-time value; it is not known at compile time")
        self.assertEqual([(lab.span.line, lab.span.col) for lab in d.secondary], [(3, 18)])

    def test_a_template_main_is_t013(self):
        d = self.only("pub fn main(comptime n: i32) i32 { n }\n", "T013")
        self.assertTrue(any("`comptime` parameters" in n for n in d.notes), d.notes)

    def test_c008_labels_the_declaration_and_the_parameter(self):
        d = self.only("fn zeros(comptime n: usize) [n]u8 { [0] ** n }\n"
                      "fn f(k: usize) usize { zeros(k).len }\npub fn main() i32 { 0 }\n", "C008")
        self.assertEqual(d.message, "`k` is a run-time value; it is not known at compile time")
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(2, "`k` declared here"), (1, "the comptime parameter `n`")])

    def test_c001_and_c002_carry_the_frame_labels(self):
        d = self.only('extern "c" { fn puts(s: *u8) i32 }\nfn say() i32 { unsafe { puts("x".ptr) } }\n'
                      "const S: i32 = {\n    say()\n}\npub fn main() i32 { 0 }\n", "C001")
        self.assertEqual([(lab.span.line, lab.message) for lab in d.secondary],
                         [(4, "in this call, evaluated at compile time"), (3, "evaluating the constant `S`")])
        d = self.only("fn spin() u32 {\n    loop { }\n}\nconst S: u32 = {\n    spin()\n}\npub fn main() i32 { 0 }\n",
                      "C002")
        self.assertEqual(d.span.line, 2)
        self.assertEqual([lab.span.line for lab in d.secondary], [5, 4])
        self.assertIn("`@set_eval_quota(n)`", d.help)
        self.assertIn("1000000", d.help)

    def test_errors_in_an_instance_name_it(self):
        src = ("fn narrow(comptime n: u32) u8 {\n    let x: u8 = n\n    x\n}\n"
               "pub fn main() i32 {\n    let a = narrow(3)\n    let b = narrow(3)\n    0\n}\n")
        d = self.only(src, "T001")
        self.assertEqual(d.span.line, 2)
        notes = [n for n in d.notes if n.startswith("in the instance")]
        self.assertEqual(len(notes), 1)
        self.assertTrue(notes[0].startswith("in the instance `narrow(n = 3)`, first instantiated at "), notes)
        self.assertTrue(notes[0].endswith("t.charmi:6:13"), notes)


class SyntaxMessageTests(MessageTestCase):
    def test_struct_literal_in_if_head(self):
        src = ("const P = struct { x: u32 }\npub fn main() i32 {\n"
               "    if 1 == P { x: 1 }.x { return 1 }\n    0\n}\n")
        d = self.only(src, "S001")
        self.assertIn("not allowed in `if` heads", d.message)
        self.assertIn("(P { ... })", d.help)

    def test_c_style_operators(self):
        ds = self.check("fn f(a: bool, b: bool) bool { a && b }\nfn g(a: bool, b: bool) bool { a || b }\n")
        self.assertEqual([d.code for d in ds], ["S001", "S001"])
        self.assertIn("use `and`", ds[0].message)
        self.assertEqual(ds[0].span.end - ds[0].span.start, 2)
        self.assertIn("use `or`", ds[1].message)

    def test_one_s007_per_chain(self):
        ds = self.check("fn f(a: i32) bool {\n    a < a < a < a\n}\n")
        self.assertEqual([(d.code, d.span.col) for d in ds], [("S007", 11)])

    def test_invalid_leading_digit(self):
        ds = self.check("pub fn main() i32 {\n    let a: u32 = 0o8\n    0\n}\n")
        self.assertEqual([d.code for d in ds], ["S004"])
        self.assertEqual(ds[0].message, "invalid digit `8` in octal literal")


class CheckerMessageTests(MessageTestCase):
    def test_l002_shows_where_the_value_was_consumed(self):
        src = TICKET + ("fn f() u32 {\n    let t = Ticket.new(1)\n    let a = sink(t)\n"
                        "    a +% t.redeem()\n}\n")
        d = self.only(src, "L002")
        labels = [(lab.span.line, lab.message) for lab in d.secondary]
        base = TICKET.count("\n")
        self.assertIn((base + 2, "`t` created here"), labels)
        self.assertIn((base + 3, "`t` consumed here"), labels)

    def test_l003_shows_the_consuming_branch(self):
        src = TICKET + ("fn f(c: bool) u32 {\n    let t = Ticket.new(1)\n    if c {\n"
                        "        let _ = sink(t)\n    }\n    0\n}\n")
        ds = self.check(src)
        codes = [d.code for d in ds]
        self.assertIn("L003", codes)
        d = ds[codes.index("L003")]
        base = TICKET.count("\n")
        self.assertIn((base + 4, "`t` consumed here"), [(lab.span.line, lab.message) for lab in d.secondary])

    def test_b003_escape_through_parameter_note(self):
        d = self.only("fn f(out: &mut &i32) void {\n    let x: i32 = 5\n    *out = &x\n}\n", "B003")
        self.assertIn("outlives this function", d.notes[0])

    def test_b004_reference_to_temporary(self):
        # Decisions D-097: a returned reference to a temporary is B004 (was B003).
        d = self.only("fn five() i32 { 5 }\nfn f() &i32 {\n    &five()\n}\n", "B004")
        self.assertIn("not derived from a parameter", d.message)
        self.assertIn("a temporary", d.label)
        self.assertEqual(d.span.line, 4)
        self.assertEqual(d.secondary[0].span.line, 3)

    def test_b003_temporary_stored_outside(self):
        d = self.only("fn five() i32 { 5 }\nfn f(out: &mut &i32) void {\n    *out = &five()\n}\n", "B003")
        self.assertIn("temporary", d.message)
        self.assertEqual(d.span.line, 4)

    def test_b004_reference_to_local(self):
        d = self.only("fn f() &i32 {\n    let x = 5\n    &x\n}\n", "B004")
        self.assertIn("`x`", d.label)
        self.assertIn("local of this function", d.notes[0])
        self.assertEqual(d.span.line, 4)
        self.assertEqual(d.secondary[0].span.line, 3)

    def test_places_through_references_use_auto_deref(self):
        # Decisions D-097 / D-053: `r.x`, not `(*r).x`; a raw pointer keeps `(*p).x`.
        src = ("const S = struct { x: i32, y: i32 }\n"
               "fn f(r: &mut S) i32 {\n    let r2 = &mut *r\n    r.x = 5\n    r2.y = 1\n    r.y\n}\n")
        d = self.only(src, "B001")
        self.assertIn("`r.x`", d.message)
        src2 = ("fn g(r: &mut [2]i32) i32 {\n    let a = &mut r[0]\n    let v = r[0]\n    *a = 1\n    v\n}\n")
        d2 = self.only(src2, "B001")
        self.assertIn("`r[0]`", d2.message)

    def test_b004_view_from_two_parameters(self):
        src = ("const V = struct { a: &i32, b: &i32 }\n"
               "fn f(x: &i32, y: &i32) V {\n    V { a: x, b: y }\n}\n")
        d = self.only(src, "B004")
        self.assertIn("more than one parameter", d.message)
        self.assertIn("`x` and `y`", d.label)
        self.assertEqual(d.span.line, 4)

    def test_b004_view_rule_spans_every_return(self):
        # Decisions D-099: the single-parameter rule holds over all `return`s.
        src = ("const V = struct { r: &i32 }\n"
               "fn early(a: &i32, b: &i32, c: bool) V {\n"
               "    if c { return V { r: a } }\n"
               "    V { r: b }\n"
               "}\n")
        d = self.only(src, "B004")
        self.assertIn("more than one parameter", d.message)
        self.assertEqual(d.span.line, 5)
        self.assertIn("`b`", d.label)
        self.assertNotIn("`a`", d.label)
        self.assertEqual([lab.span.line for lab in d.secondary], [3])
        self.assertIn("`a`", d.secondary[0].message)
        self.assertIn("every `return`", d.notes[0])

    def test_b004_closure_receiver_is_named_by_its_captures(self):
        # Decisions D-099: never the hidden `self` of a closure's call.
        src = ("const Pair = struct { a: &i32, b: &i32 }\n"
               "pub fn main() i32 {\n"
               "    let x = 1\n"
               "    let y = 2\n"
               "    let mk = fn |&x| (p: &i32) Pair { Pair { a: &x, b: p } }\n"
               "    let pr = mk(&y)\n"
               "    *pr.a +% *pr.b\n"
               "}\n")
        d = self.only(src, "B004")
        self.assertIn("the closure's capture `x` and `p`", d.label)
        self.assertNotIn("self", d.label)

    def test_places_auto_deref_through_several_references(self):
        # Decisions D-099: `rr.a[1]` for `rr: &mut &mut S`, as written.
        src = ("const S = struct { x: i32, a: [2]i32 }\n"
               "fn two(rr: &mut &mut S) i32 {\n"
               "    let p = &mut rr.a[1]\n"
               "    let q = rr.a[1]\n"
               "    *p = 1\n"
               "    q\n"
               "}\n")
        d = self.only(src, "B001")
        self.assertIn("`rr.a[1]`", d.message)

    def test_one_conflict_per_place_and_position(self):
        # Decisions D-099: `match o.t` by value reads the tag and moves the
        # payload; it is one error, not B001 and B002.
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
        d = self.only(src, "B001")
        self.assertEqual(d.span.line, 12)


if __name__ == "__main__":
    unittest.main()
