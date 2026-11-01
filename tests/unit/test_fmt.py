"""Phase 5.2: the formatter (charmi0/fmt; docs/style.md; decisions D-296..D-317).

* The goldens: each ``tests/fmt/<name>.in`` formats to ``<name>.charmi``,
  which is a fixed point.
* The layout rules (item 2), breaking (item 3), comments (item 4),
  verbatim regions (item 5) and imports (item 6) on small inputs.
* The lexer's trivia mode leaves the tokens unchanged (every repo file).
* The document printer: groups, conditional groups, line suffixes.
* Input normalization, the ignore directive, ``equiv``'s field coverage.
* VS Code snippets and docs/style.md examples are formatted already.
"""

from __future__ import annotations

import dataclasses
import glob
import json
import os
import re
import unittest

from charmi0 import ast, fmt, lexer, parser
from charmi0.diagnostics import Diagnostics, SourceFile
from charmi0.fmt import doc as D
from charmi0.fmt import equiv
from tests.procs import corpus_wide

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
FMT_DIR = os.path.join(ROOT, "tests", "fmt")


def format_text(text: str) -> str:
    r = fmt.format_source(text, "<test>")
    if r.status != fmt.OK:
        msgs = [d.code + " " + d.message for d in r.diags.items]
        raise AssertionError(f"not formatted ({r.status}): {msgs} {r.message}")
    return r.text


def read(path: str) -> str:
    with open(path, encoding="utf-8", newline="") as f:
        return f.read()


class GoldenTests(unittest.TestCase):
    def test_every_golden(self) -> None:
        ins = sorted(glob.glob(os.path.join(FMT_DIR, "*.in")))
        self.assertGreaterEqual(len(ins), 25)
        for p in ins:
            out = p[:-3] + ".charmi"
            with self.subTest(golden=os.path.basename(p)):
                self.assertTrue(os.path.exists(out), f"{out} is missing")
                want = read(out)
                self.assertEqual(format_text(read(p)), want)
                self.assertEqual(format_text(want), want, "the golden is not a fixed point")

    def test_every_output_has_an_input(self) -> None:
        for p in sorted(glob.glob(os.path.join(FMT_DIR, "*.charmi"))):
            self.assertTrue(os.path.exists(p[:-7] + ".in"), p)


class CanonicalProgramTests(unittest.TestCase):
    """tests/run/fmt_canonical.charmi (a run test combining macros, comptime
    generics, linear values with defer, closures, ``??`` / ``|>`` and a dyn
    view) is formatted, and a mangled copy formats back to it."""

    def test_fixed_point_and_mangled_copy(self) -> None:
        path = os.path.join(ROOT, "tests", "run", "fmt_canonical.charmi")
        text = read(path)
        self.assertEqual(format_text(text), text)
        lines = []
        for ln in text.split("\n"):
            stripped = ln.lstrip(" ")
            depth = (len(ln) - len(stripped)) // 4
            lines.append("\t" * depth + "  " * (depth % 2) + stripped)
        mangled = "\n".join(lines)
        mangled = mangled.replace("a: T, b: T", "a:T,b:T").replace(" |> ", "|>").replace("x +% id", "x+%id")
        mangled = mangled.replace("\n\nfn score", "\n\n\n\nfn score")
        self.assertNotEqual(mangled, text)
        self.assertEqual(format_text(mangled), text)


class LayoutTests(unittest.TestCase):
    """Item 2: the layout basics."""

    def check(self, src: str, want: str) -> None:
        self.assertEqual(format_text(src), want)
        self.assertEqual(format_text(want), want)

    def test_indentation_is_four_spaces(self) -> None:
        self.check("fn f() void {\n\tg()\n  h()\n}\n", "fn f() void {\n    g()\n    h()\n}\n")

    def test_one_statement_per_line(self) -> None:
        self.check("fn f() void { let t = 1 let u = 2 }\n", "fn f() void {\n    let t = 1\n    let u = 2\n}\n")

    def test_blank_lines_collapse_and_trim(self) -> None:
        self.check("\n\nfn f() void {\n\n    a()\n\n\n    b()\n\n}\n\n\n\nfn g() void {}\n\n",
                   "fn f() void {\n    a()\n\n    b()\n}\n\nfn g() void {}\n")

    def test_no_blank_line_is_inserted(self) -> None:
        self.check("fn f() void {}\nfn g() void {}\n", "fn f() void {}\nfn g() void {}\n")

    def test_trailing_whitespace_and_final_newline(self) -> None:
        self.check("fn f() void {}   \n\n\n", "fn f() void {}\n")
        self.check("fn f() void {}", "fn f() void {}\n")
        self.check("", "")

    def test_braces_stay_on_their_head_line(self) -> None:
        self.check("fn f() void\n{\n    if c\n    {\n        g()\n    }\n    else\n    {\n        h()\n    }\n}\n",
                   "fn f() void {\n    if c {\n        g()\n    } else {\n        h()\n    }\n}\n")

    def test_empty_blocks(self) -> None:
        self.check("comptime { }\nfn f() void {   }\n", "comptime {}\nfn f() void {}\n")

    def test_one_line_block_keeps_its_line(self) -> None:
        self.check("fn f() void { if c != b' ' { break } }\n", "fn f() void { if c != b' ' { break } }\n")
        self.check("pub fn open() Report { Report { count: 0, total: 0 } }\n",
                   "pub fn open() Report { Report { count: 0, total: 0 } }\n")

    def test_multi_statement_one_line_block_expands(self) -> None:
        self.check("fn f() void { a() b() }\n", "fn f() void {\n    a()\n    b()\n}\n")

    def test_block_with_a_comment_expands(self) -> None:
        self.check("fn f() void { a() } // c\n", "fn f() void { a() }  // c\n")
        self.check("fn f() void {\n    a() // c\n}\n", "fn f() void {\n    a()  // c\n}\n")

    def test_bodyless_fns_get_no_braces(self) -> None:
        self.check('@intrinsic("x")\npub fn x(comptime T: type) []u8\n',
                   '@intrinsic("x")\npub fn x(comptime T: type) []u8\n')

    def test_attributes_one_per_line(self) -> None:
        self.check("@inline @recursive(max_depth=16) fn f() void {}\n",
                   "@inline\n@recursive(max_depth = 16)\nfn f() void {}\n")

    def test_type_attributes_stay_inline(self) -> None:
        self.check("const U = @repr(c) union { a: u32 }\n", "const U = @repr(c) union { a: u32 }\n")

    def test_spacing_table(self) -> None:
        self.check("fn f() void { let x = - a + * p * ~ b\n let r = 0 .. n\n let s = & mut x\n}\n",
                   "fn f() void {\n    let x = -a + *p * ~b\n    let r = 0..n\n    let s = &mut x\n}\n")
        self.check("const T = [ 4 ] u8\nconst S = [ ] mut u8\nconst O = ? u8\nconst E = E ! u8\n",
                   "const T = [4]u8\nconst S = []mut u8\nconst O = ?u8\nconst E = E!u8\n")
        self.check("fn f() void { g( x ,y ) \n h ( ) }\n", "fn f() void {\n    g(x, y)\n    h()\n}\n")

    def test_import_paths_take_no_spaces(self) -> None:
        self.check("import ./ a / b\nimport std . io\n", "import std.io\nimport ./a/b\n")

    def test_merge_guard(self) -> None:
        self.check("fn f() void { let r = x .. .Name }\n", "fn f() void { let r = x.. .Name }\n")

    def test_struct_and_enum_bodies(self) -> None:
        self.check("const E = enum {A,B}\n", "const E = enum { A, B }\n")
        self.check("const E = enum {\n    A, B }\n", "const E = enum {\n    A,\n    B,\n}\n")
        self.check("const S = struct { x: u8, fn f() void {} }\n",
                   "const S = struct {\n    x: u8,\n    fn f() void {}\n}\n")

    def test_interface_members(self) -> None:
        self.check("const I = interface { fn a(self: &Self) u8, fn b(self: &Self) u8 }\n",
                   "const I = interface {\n    fn a(self: &Self) u8\n    fn b(self: &Self) u8\n}\n")
        self.check("const I = interface { fn a(self: &Self) u8 }\n", "const I = interface { fn a(self: &Self) u8 }\n")

    def test_match_keeps_its_one_line_shape(self) -> None:
        src = "fn f() u8 { match quote { p }.parse(.Expr) { Ok(e) => e, Err(_) => lit(0) } }\n"
        self.check(src, src)

    def test_options_are_ignored(self) -> None:
        # There are no options: the same text formats the same way always.
        self.assertEqual(format_text("fn f() void {\n  g()\n}\n"), "fn f() void {\n    g()\n}\n")


class BreakingTests(unittest.TestCase):
    """Item 3: long constructs."""

    def check(self, src: str, want: str) -> None:
        self.assertEqual(format_text(src), want)
        self.assertEqual(format_text(want), want)

    def test_call_arguments_break_one_per_line(self) -> None:
        args = ", ".join("argument_number_%d" % i for i in range(6))
        out = format_text("fn f() void { g(%s) }\n" % args)
        self.assertIn("    g(\n        argument_number_0,\n", out)
        self.assertIn("        argument_number_5,\n    )\n", out)

    def test_parameters_break_and_keep_the_return_type(self) -> None:
        params = ", ".join("p%d: u32" % i for i in range(14))
        out = format_text("fn f(%s) u32 { 0 }\n" % params)
        self.assertTrue(out.startswith("fn f(\n    p0: u32,\n"))
        self.assertIn("    p13: u32,\n) u32 { 0 }\n", out)

    def test_one_tuple_keeps_its_comma(self) -> None:
        self.check("const T = (u8,)\n", "const T = (u8,)\n")
        self.check("const E = enum { A(u8,), B(u8) }\n", "const E = enum { A(u8,), B(u8) }\n")

    def test_no_comma_is_added_after_a_single_payload(self) -> None:
        long = "a_very_long_type_name_" * 5
        out = format_text("const E = enum { A(%s) }\n" % long)
        self.assertNotIn(long + ",", out)

    def test_trailing_comma_dropped_on_one_line(self) -> None:
        self.check("fn f() void { g(a, b,) }\n", "fn f() void { g(a, b) }\n")

    def test_never_a_comma_after_variadic_or_rest(self) -> None:
        params = ", ".join("parameter_%d: u32" % i for i in range(6))
        out = format_text('extern "c" {\n    fn f(%s, ...) i32\n}\n' % params)
        self.assertIn("        ...\n    ) i32\n", out)
        fields = ", ".join("field_number_%d" % i for i in range(8))
        out = format_text("fn f() void { match p { P { %s, .. } => 0 } }\n" % fields)
        self.assertIn("..\n", out)
        self.assertNotIn("..,", out)

    def test_binary_breaks_after_the_operator(self) -> None:
        terms = " + ".join("term_number_%d" % i for i in range(8))
        out = format_text("fn f() u32 { let x = %s\n x }\n" % terms)
        self.assertIn("    let x = term_number_0 +\n        term_number_1 +\n", out)

    def test_pipeline_and_coalesce_break_before(self) -> None:
        stages = " |> ".join(["value"] + ["stage_number_%d(_)" % i for i in range(6)])
        out = format_text("fn f() u32 { let x = %s\n x }\n" % stages)
        self.assertIn("    let x = value\n        |> stage_number_0(_)\n        |> stage_number_1(_)\n", out)
        alts = " ?? ".join("option_number_%d" % i for i in range(8))
        out = format_text("fn f() u32 { let x = %s\n x }\n" % alts)
        self.assertIn("    let x = option_number_0\n        ?? option_number_1\n", out)

    def test_pipeline_that_fits_stays(self) -> None:
        src = 'fn f() void { let a = "42" |> score(_) |> show("42".ptr, _) }\n'
        self.check(src, src)

    def test_method_chain_breaks_before_calls(self) -> None:
        src = ("fn f() void { let x = receiver.first_method_call(argument).second_method_call(argument)"
               ".third_method_call(more_arguments) }\n")
        out = format_text(src)
        self.assertIn("    let x = receiver\n        .first_method_call(argument)\n        .second_method_call(argument)\n",
                      out)

    def test_field_runs_stay_attached(self) -> None:
        self.check("fn f() void { let z = t.0.0.0 }\n", "fn f() void { let z = t.0.0.0 }\n")

    def test_last_argument_hug(self) -> None:
        src = "fn f() void { run(1, fn |x| (v: u32) u32 {\n    v + x\n}) }\n"
        self.assertEqual(format_text(src), "fn f() void {\n    run(1, fn |x| (v: u32) u32 {\n        v + x\n    })\n}\n")

    def test_return_operand_stays_on_its_line(self) -> None:
        args = ", ".join("argument_number_%d" % i for i in range(6))
        out = format_text("fn f() u32 { return g(%s) }\n" % args)
        self.assertIn("    return g(\n", out)

    def test_long_head_keeps_its_brace(self) -> None:
        cond = " and ".join("condition_number_%d" % i for i in range(7))
        out = format_text("fn f() void { if %s { go() } }\n" % cond)
        self.assertIn("        condition_number_6 {\n", out)

    def test_raw_string_ends_its_line(self) -> None:
        out = format_text("fn f() void { g(\\\\abc\n, 2) }\n")
        self.assertIn("        \\\\abc\n        ,\n", out)

    def test_parentheses_are_kept(self) -> None:
        self.check("fn f() void { let x = ((a)) }\n", "fn f() void { let x = ((a)) }\n")

    def test_over_width_only_for_atoms(self) -> None:
        long = "x" * 120
        out = format_text('fn f() void { g("%s") }\n' % long)
        for ln in out.split("\n"):
            if len(ln) > 100:
                self.assertIn(long, ln)

    def test_deep_tuple_type_and_index_chain(self) -> None:
        ty = "(" * 60 + "u8," + "),".join([""] * 60) + ")"
        ty = "u8"
        k = 0
        while k < 60:
            ty = "(" + ty + ",)"
            k += 1
        out = format_text("const T = %s\n" % ty)
        self.assertEqual(format_text(out), out)
        chain = "t" + ".0" * 60
        out = format_text("fn f() void { let x = %s }\n" % chain)
        self.assertIn(chain, out)


class CommentTests(unittest.TestCase):
    """Item 4: comments in every position."""

    def keeps(self, src: str) -> str:
        out = format_text(src)
        self.assertEqual(format_text(out), out)
        sink = lexer.TriviaSink()
        lexer.lex(SourceFile("<t>", src), Diagnostics(), sink)
        want = [c.text.rstrip() for c in sink.comments]
        sink2 = lexer.TriviaSink()
        lexer.lex(SourceFile("<t>", out), Diagnostics(), sink2)
        self.assertEqual([c.text for c in sink2.comments], want)
        return out

    def test_comment_text_is_kept_byte_for_byte(self) -> None:
        out = self.keeps("fn f() void {\n    //\tx  y   \n    g()\n}\n")
        self.assertIn("    //\tx  y\n", out)

    def test_trailing_comment_column_kept(self) -> None:
        out = self.keeps("fn f() void {\n    g()                  // aligned\n}\n")
        self.assertIn("    g()                  // aligned\n", out)
        out = self.keeps("fn f() void {\n    g() // close\n}\n")
        self.assertIn("    g()  // close\n", out)

    def test_comment_after_an_argument_follows_its_comma(self) -> None:
        out = self.keeps("fn f() void {\n    g(a // first\n    , b)\n}\n")
        self.assertIn("        a,  // first\n", out)

    def test_comment_breaks_its_list(self) -> None:
        out = self.keeps("fn f() void {\n    g(a, // first\n    b)\n}\n")
        self.assertIn("    g(\n", out)

    def test_dangling_comment_before_the_closer(self) -> None:
        out = self.keeps("fn f() void {\n    g(a\n    // last\n    )\n}\n")
        self.assertIn("        a,\n        // last\n    )\n", out)

    def test_comment_between_else_pub_attrs(self) -> None:
        self.keeps("fn f() void {\n    if c {\n    } // x\n    else {\n    }\n}\n")
        self.keeps("@inline\n// between\npub\n// after pub\nfn g() void {}\n")

    def test_doc_comments_stay_above(self) -> None:
        out = self.keeps("/// one\n\n/// two\nfn f() void {}\nconst S = struct {\n    /// a field\n    x: u8,\n}\n")
        self.assertIn("/// one\n\n/// two\nfn f() void {}\n", out)
        self.assertIn("    /// a field\n    x: u8,\n", out)

    def test_expect_output_blocks_are_not_split(self) -> None:
        out = self.keeps("// expect-output:\n// a\n// b\n\nfn main() i32 { 0 }\n")
        self.assertTrue(out.startswith("// expect-output:\n// a\n// b\n\n"))

    def test_comment_at_end_of_file(self) -> None:
        self.assertEqual(self.keeps("fn f() void {}\n// end"), "fn f() void {}\n// end\n")
        self.assertEqual(self.keeps("// only\n"), "// only\n")

    def test_comment_in_an_empty_struct(self) -> None:
        out = self.keeps("fn f() void { let e = E {\n// inside\n} }\n")
        self.assertIn("    let e = E {\n        // inside\n    }\n", out)

    def test_comment_after_arrow(self) -> None:
        out = self.keeps("fn f() u8 { match x { A => // arrow\n 1, B => 2 } }\n")
        self.assertRegex(out, "A => +// arrow\n            1,\n")

    def test_comment_before_a_line_leading_operator_stays_on_its_line(self) -> None:
        # Decisions D-317: `y // c` / `+ z` is `y +  // c` / `z`, and a
        # comment before a `|>` / `??` that starts a line stays on the
        # stage before it (where a `// <- CODE` marker must stay).
        out = self.keeps("fn f() u32 {\n    let x = y // c\n        + z // d\n        + w\n    x\n}\n")
        self.assertIn("    let x = y +  // c\n        z +  // d\n        w\n", out)
        out = self.keeps("fn f() u32 {\n    x\n        |> g(_)\n        |> h(1, 2)      // <- T033\n"
                         "        |> g(_)\n}\n")
        self.assertIn("        |> h(1, 2)      // <- T033\n        |> g(_)\n", out)
        out = self.keeps("fn f() u32 {\n    a // c\n        ?? b\n}\n")
        self.assertIn("    a  // c\n        ?? b\n", out)

    def test_comment_before_a_line_leading_dot_or_bar(self) -> None:
        # D-317 for a method chain and an or-pattern: the comment stays on
        # its operand's line, never between `.` and its name, nor alone
        # with a `|`.
        out = self.keeps("fn f() u32 {\n    let r = q // c3\n        .inc() // c4\n        .inc()\n    r.v\n}\n")
        self.assertIn("    let r = q  // c3\n        .inc()  // c4\n        .inc()\n", out)
        out = self.keeps("fn f() u32 {\n    let r = q // c1\n        .inc()\n    let s = r // c2\n        .v\n    s\n}\n")
        self.assertIn("    let r = q  // c1\n        .inc()\n    let s = r  // c2\n        .v\n", out)
        out = self.keeps("fn f(x: u32) u32 {\n    match x {\n        1 // c10\n        | 2 => 10,\n        _ => 0,\n    }\n}\n")
        self.assertIn("        1 |  // c10\n            2 => 10,\n", out)

    def test_safety_comment_stays_above_unsafe(self) -> None:
        out = self.keeps("fn f() void {\n    // SAFETY: fine.\n    unsafe { g() }\n}\n")
        self.assertIn("    // SAFETY: fine.\n    unsafe { g() }\n", out)


class VerbatimTests(unittest.TestCase):
    """Item 5: raw groups, quotes and literals."""

    def test_raw_group_kept(self) -> None:
        src = "fn f() void {\n    let t = html()   {\n      <p>   kept   </p>\n    }\n}\n"
        out = format_text(src)
        self.assertIn("html() {\n      <p>   kept   </p>\n    }", out)

    def test_quote_body_kept(self) -> None:
        src = "fn f() Tokens { quote {   $x + $$ + $( $y , )*  } }\n"
        self.assertIn("quote {   $x + $$ + $( $y , )*  }", format_text(src))

    def test_literals_kept(self) -> None:
        src = "fn f() void { let a = 3_000_000\n let b = 0xFF\n let c = b' '\n let d = 1.5e10f64\n}\n"
        out = format_text(src)
        for lit in ("3_000_000", "0xFF", "b' '", "1.5e10f64"):
            self.assertIn(lit, out)

    def test_raw_string_reindented_only_before_backslashes(self) -> None:
        src = "fn f() void {\n    let raw =\n            \\\\line one  \n                \\\\line two\n    g(raw)\n}\n"
        out = format_text(src)
        self.assertIn("    let raw =\n        \\\\line one  \n        \\\\line two\n", out)

    def test_struct_literal_keeps_its_trailing_comma_state(self) -> None:
        # D-318: the literal may be a `comptime Tokens` macro's argument
        # (`ntoks { a: 1, }`, `with(0) { k: 1, }`): no comma is added when
        # it breaks, none dropped when it fits.
        self.assertEqual(format_text("fn f() void { let n = m { a: 1, b: 2, } }\n"),
                         "fn f() void { let n = m { a: 1, b: 2, } }\n")
        self.assertEqual(format_text("fn f() void { let n = w(0) { k: 1, } }\n"),
                         "fn f() void { let n = w(0) { k: 1, } }\n")
        long = "a_long_field_name"
        src = "fn f() void {\n    let n = m { %s1: 1111111111, %s2: 2222222222, %s3: 3333333333 }\n}\n" % (long, long, long)
        out = format_text(src)
        self.assertIn("        %s3: 3333333333\n    }\n" % long, out)
        self.assertEqual(format_text(out), out)

    def test_struct_literal_after_call_is_formatted(self) -> None:
        self.assertEqual(format_text("fn f() void { let s = Wrap(u8) {v:10} }\n"),
                         "fn f() void { let s = Wrap(u8) { v: 10 } }\n")


class ImportTests(unittest.TestCase):
    """Item 6(a): sorted imports."""

    def test_sorted_by_segments_glob_last_relative_after(self) -> None:
        src = "import greet.*\nimport ./a\nimport greet.french as fr\nimport ../c\nimport greet.english\n"
        self.assertEqual(format_text(src),
                         "import greet.english\nimport greet.french as fr\nimport greet.*\nimport ../c\nimport ./a\n")

    def test_pub_is_not_part_of_the_key(self) -> None:
        self.assertEqual(format_text("pub import b\nimport a\n"), "import a\npub import b\n")

    def test_runs_are_separate(self) -> None:
        self.assertEqual(format_text("import d\nimport c\n\nimport b\nimport a\n"),
                         "import c\nimport d\n\nimport a\nimport b\n")

    def test_same_bound_name_keeps_source_order(self) -> None:
        self.assertEqual(format_text("import b.x\nimport a.x\n"), "import b.x\nimport a.x\n")

    def test_comments_and_attributes_move_with_their_import(self) -> None:
        src = "// header\n\n/// doc b\nimport b\n@attr\nimport a // trailing a\n"
        self.assertEqual(format_text(src), "// header\n\n@attr\nimport a  // trailing a\n/// doc b\nimport b\n")

    def test_package_stays_first(self) -> None:
        self.assertEqual(format_text("package x\nimport b\nimport a\n"), "package x\nimport a\nimport b\n")


class TriviaLexerTests(unittest.TestCase):
    """Item 1(a): trivia mode keeps the tokens."""

    def rows(self, toks: list) -> list:
        out: list = []
        stack: list[list] = [list(toks)]
        while len(stack) > 0:
            top = stack[len(stack) - 1]
            if len(top) == 0:
                stack.pop()
                continue
            t = top.pop(0)
            out.append((t.kind, t.text, t.span.start, t.span.end, t.nl_before, t.doc))
            if t.kind == "group":
                stack.append(list(lexer.tok_list(t)))
        return out

    def test_comments_and_newlines(self) -> None:
        sink = lexer.TriviaSink()
        src = SourceFile("<t>", "a // one\n\n\n/// two\n//// three\nb")
        lexer.lex(src, Diagnostics(), sink)
        self.assertEqual([(c.kind, c.text, c.own_line, c.blank_lines_before) for c in sink.comments],
                         [("line", "// one", False, 0), ("doc", "/// two", True, 2), ("line", "//// three", True, 0)])
        self.assertEqual(sink.newlines[src.text.index("b")], 1)

    @corpus_wide
    def test_tokens_unchanged_over_the_repo(self) -> None:
        # The formatted trees only (D-316): never scratch tests/review/ or
        # tests/out/, and never a directory named *.charmi.
        files: list[str] = []
        for top in ("std", "examples", "tests/run", "tests/reject", "tests/test", "tests/fmt"):
            for p in glob.glob(os.path.join(ROOT, top, "**", "*.charmi"), recursive=True):
                if os.path.isfile(p):
                    files.append(p)
        self.assertGreater(len(files), 500)
        for p in sorted(files):
            text = read(p)
            src = SourceFile(p, text)
            plain = self.rows(lexer.lex(src, Diagnostics()))
            sink = lexer.TriviaSink()
            with_sink = self.rows(lexer.lex(src, Diagnostics(), sink))
            if plain != with_sink:
                self.fail(f"{p}: trivia mode changed the tokens")


class DocPrinterTests(unittest.TestCase):
    """Item 1(d): the document IR."""

    def test_group_fits_or_breaks(self) -> None:
        d = D.group([D.text("("), D.indent([D.softline(), D.text("a"), D.text(","), D.line(), D.text("b")]),
                     D.softline(), D.text(")")])
        self.assertEqual(D.render(d, 100)[0], "(a, b)")
        d2 = D.group([D.text("("), D.indent([D.softline(), D.text("a"), D.text(","), D.line(), D.text("b")]),
                      D.softline(), D.text(")")])
        self.assertEqual(D.render(d2, 3)[0], "(\n    a,\n    b\n)")

    def test_line_suffix_does_not_count(self) -> None:
        d = D.concat([D.group([D.text("abc"), D.line(), D.text("def")]), D.suffix("// a long comment", -1, -1)])
        # A suffix breaks its group (a newline must follow it) but is not measured.
        self.assertEqual(D.render(d, 8)[0], "abc def  // a long comment")

    def test_if_break(self) -> None:
        d = D.group([D.text("a"), D.if_break([D.text(",")], [D.text(";")])])
        self.assertEqual(D.render(d, 100)[0], "a;")

    def test_deep_documents_do_not_recurse(self) -> None:
        d = D.text("x")
        k = 0
        while k < 20000:
            d = D.group([D.indent([d])])
            k += 1
        self.assertEqual(D.render(d, 100)[0], "x")


class NormalizationTests(unittest.TestCase):
    """Item 1(b) and the escape directive (item 7)."""

    def test_crlf_and_bom(self) -> None:
        r = fmt.format_source("﻿fn f() void {\r\n    g()\r\n}\r\n", "<t>")
        self.assertEqual(r.status, fmt.OK)
        self.assertEqual(r.text, "fn f() void {\n    g()\n}\n")
        self.assertTrue(r.changed)

    def test_crlf_raw_string_keeps_its_value(self) -> None:
        r = fmt.format_source("const S =\r\n    \\\\abc\r\n    \\\\def\r\n", "<t>")
        self.assertEqual(r.text, "const S =\n    \\\\abc\n    \\\\def\n")

    def test_lone_carriage_return(self) -> None:
        r = fmt.format_source("fn f() void {}\rfn g() void {}\n", "<t>")
        self.assertEqual(r.status, fmt.LONE_CR)
        self.assertFalse(r.changed)

    def test_ignore_directive_positions(self) -> None:
        d = fmt.IGNORE_DIRECTIVE
        self.assertTrue(fmt.has_ignore_directive(d + "\nfn  f() void {}\n"))
        self.assertTrue(fmt.has_ignore_directive("fn  f() void {}\n" + d + "\n\n"))
        self.assertTrue(fmt.has_ignore_directive("// header\n\n" + d + "\nfn f() void {}\n"))
        # Right after an expect-output block (no blank line): part of it.
        self.assertFalse(fmt.has_ignore_directive("// expect-output:\n" + d + "\nfn f() void {}\nfn g() void {}\n"))
        self.assertFalse(fmt.has_ignore_directive("fn f() void {\n    " + d + "\n}\nfn g() void {}\n"))
        r = fmt.format_source(d + "\nfn  f() void {}\n", "<t>")
        self.assertEqual(r.status, fmt.SKIPPED)
        self.assertTrue(r.skipped)

    def test_syntax_errors_are_not_formatted(self) -> None:
        r = fmt.format_source("fn f( {\n", "<t>")
        self.assertEqual(r.status, fmt.SYNTAX)
        self.assertGreater(r.diags.error_count(), 0)


class EquivTests(unittest.TestCase):
    """Item 8(a): ``equiv.equivalent`` compares every field but the ignored ones."""

    def test_every_ast_field_is_compared_or_ignored_by_type(self) -> None:
        span_like = ("Span", "Span | None", "list[Span]")
        for name in dir(ast):
            cls = getattr(ast, name)
            if not (isinstance(cls, type) and dataclasses.is_dataclass(cls)):
                continue
            for f in dataclasses.fields(cls):
                ignored_by_name = f.name in equiv.IGNORED_FIELDS["*"] or \
                    f.name in equiv.IGNORED_FIELDS.get(cls.__name__, ())
                if f.type in span_like:
                    self.assertTrue(equiv.ignored(cls.__name__, f), f"{cls.__name__}.{f.name}")
                elif not ignored_by_name:
                    self.assertFalse(equiv.ignored(cls.__name__, f), f"{cls.__name__}.{f.name}")

    def test_a_changed_node_is_found(self) -> None:
        def parse(text: str) -> object:
            d = Diagnostics()
            return parser.parse(SourceFile("<t>", text), d)
        ok, _ = equiv.equivalent(parse("fn f() u8 { 1 }"), parse("fn f() u8 {\n    1\n}"))
        self.assertTrue(ok)
        ok, where = equiv.equivalent(parse("fn f() u8 { 1 }"), parse("fn f() u8 { 2 }"))
        self.assertFalse(ok)
        self.assertIn("value", where)
        ok, _ = equiv.equivalent(parse("import a\nimport b\n"), parse("import b\nimport a\n"))
        self.assertTrue(ok)

    def test_a_struct_literal_token_change_is_found(self) -> None:
        # D-318: a `StructLit.raw` may be a macro's tokens, so a trailing
        # comma added or dropped is a difference; its layout is not.
        def parse(text: str) -> object:
            d = Diagnostics()
            return parser.parse(SourceFile("<t>", text), d)
        ok, where = equiv.equivalent(parse("fn f() u8 { m { a: 1, } }"), parse("fn f() u8 { m { a: 1 } }"))
        self.assertFalse(ok)
        self.assertIn("raw", where)
        ok, _ = equiv.equivalent(parse("fn f() u8 { m { a: 1, b: 2 } }"), parse("fn f() u8 { m {\n a: 1,\n b: 2\n} }"))
        self.assertTrue(ok)


class SnippetTests(unittest.TestCase):
    """Item 11: the VS Code snippets are formatted already."""

    def expand(self, body: list[str]) -> str:
        """Tabs to 4 spaces, each placeholder to its default (its first
        choice), a placeholder alone on its line to the statement
        ``body()`` (the line a user types into)."""
        text = "\n".join(body)
        lines = []
        for ln in text.split("\n"):
            k = 0
            while k < len(ln) and ln[k] == "\t":
                k += 1
            rest = ln[k:]
            if re.fullmatch(r"\$\d+|\$\{\d+\}", rest):
                rest = "body()"
            lines.append("    " * k + rest)
        text = "\n".join(lines)
        text = re.sub(r"\$\{\d+\|([^,|}]*)[^}]*\|\}", r"\1", text)
        prev = ""
        while prev != text:
            prev = text
            text = re.sub(r"\$\{\d+:([^${}]*)\}", r"\1", text)
        text = re.sub(r"\$\{\d+\}", "", text)
        text = re.sub(r"\$\d+", "", text)
        return text + "\n"

    def test_snippets_are_fixed_points(self) -> None:
        path = os.path.join(ROOT, "editors", "vscode", "snippets", "charmi.json")
        with open(path, encoding="utf-8") as f:
            snippets = json.load(f)
        checked = 0
        for name in sorted(snippets):
            body = snippets[name]["body"]
            if isinstance(body, str):
                body = [body]
            text = self.expand(body)
            r = fmt.format_source(text, name)
            if r.status != fmt.OK:
                continue  # a fragment that is no module (a statement, an expression)
            with self.subTest(snippet=name):
                self.assertEqual(r.text, text)
            checked += 1
        self.assertGreater(checked, 3)


class StyleGuideTests(unittest.TestCase):
    """Item 13: docs/style.md's examples."""

    def blocks(self) -> list[tuple[str, str]]:
        with open(os.path.join(ROOT, "docs", "style.md"), encoding="utf-8") as f:
            text = f.read()
        out: list[tuple[str, str]] = []
        for m in re.finditer(r"```charmi( before)?\n(.*?)```", text, re.S):
            kind = "after"
            if m.group(1) is not None:
                kind = "before"
            out.append((kind, m.group(2)))
        return out

    def test_after_blocks_are_fixed_points_and_befores_format_to_them(self) -> None:
        blocks = self.blocks()
        self.assertGreater(len(blocks), 8)
        k = 0
        while k < len(blocks):
            kind, text = blocks[k]
            with self.subTest(block=k, first_line=text.split("\n")[0]):
                if kind == "before":
                    self.assertLess(k + 1, len(blocks))
                    self.assertEqual(blocks[k + 1][0], "after")
                    self.assertEqual(format_text(text), blocks[k + 1][1])
                else:
                    self.assertEqual(format_text(text), text)
            k += 1


if __name__ == "__main__":
    unittest.main()
