"""Unit tests for charmi0.lexer (spec 2 "Tokens", docs/internals.md "Lexer")."""

from __future__ import annotations

import unittest

from charmi0.diagnostics import Diagnostics, SourceFile, TooManyErrors
from charmi0.lexer import KEYWORDS, Token, lex, relex_group
from tests.procs import performance  # noqa: E402


def lex_text(text: str) -> tuple[list[Token], Diagnostics]:
    diags = Diagnostics()
    toks = lex(SourceFile("t.charmi", text), diags)
    return toks, diags


def kinds_texts(text: str) -> list[tuple[str, str]]:
    toks, diags = lex_text(text)
    out = []
    for t in toks:
        if t.kind != "eof":
            out.append((t.kind, t.text))
    return out


def codes(diags: Diagnostics) -> list[str]:
    return [d.code for d in diags.items]


class LexerBasics(unittest.TestCase):
    def test_token_fields_and_eof(self):
        toks, diags = lex_text("fn main")
        self.assertEqual(codes(diags), [])
        self.assertEqual(len(toks), 3)
        t = toks[0]
        self.assertEqual(t.kind, "kw")
        self.assertEqual(t.text, "fn")
        self.assertIsNone(t.value)
        self.assertFalse(t.nl_before)
        self.assertIsNone(t.doc)
        self.assertEqual((t.span.start, t.span.end), (0, 2))
        self.assertEqual(toks[2].kind, "eof")
        self.assertEqual((toks[2].span.start, toks[2].span.end), (7, 7))

    def test_empty_source(self):
        toks, diags = lex_text("")
        self.assertEqual([t.kind for t in toks], ["eof"])
        self.assertEqual(codes(diags), [])

    def test_identifiers(self):
        self.assertEqual(
            kinds_texts("foo _bar Baz9 _ x_1 test inline Self self"),
            [
                ("ident", "foo"), ("ident", "_bar"), ("ident", "Baz9"), ("ident", "_"),
                ("ident", "x_1"), ("ident", "test"), ("ident", "inline"),
                ("ident", "Self"), ("ident", "self"),
            ],
        )

    def test_every_keyword(self):
        spec_keywords = (
            "fn struct enum union type const let var mut if else while for in loop break "
            "continue return match comptime pub import package extern unsafe linear and or not true "
            "false null defer try as quote interface dyn errdefer"
        ).split()
        self.assertEqual(set(spec_keywords), KEYWORDS)
        for kw in spec_keywords:
            with self.subTest(kw=kw):
                self.assertEqual(kinds_texts(kw), [("kw", kw)])
        # keyword prefixes/suffixes are identifiers
        self.assertEqual(kinds_texts("fnx iff typed"), [("ident", "fnx"), ("ident", "iff"), ("ident", "typed")])

    def test_interface_and_dyn_keywords(self):
        # Phase 4g (decisions D-191): `interface` is reserved like `quote`;
        # phase 4h (decisions D-200): so is `dyn`.
        self.assertEqual(kinds_texts("interface interfaces dyn dyns"),
                         [("kw", "interface"), ("ident", "interfaces"), ("kw", "dyn"), ("ident", "dyns")])

    def test_comments_skipped(self):
        self.assertEqual(
            kinds_texts("a // comment here\nb // another\n// whole line\nc"),
            [("ident", "a"), ("ident", "b"), ("ident", "c")],
        )

    def test_doc_comments_attach_to_next_token(self):
        toks, diags = lex_text("/// First line\n///second\nfn f\n// plain\nx")
        self.assertEqual(codes(diags), [])
        self.assertEqual(toks[0].text, "fn")
        self.assertEqual(toks[0].doc, "First line\nsecond")
        self.assertIsNone(toks[1].doc)
        self.assertIsNone(toks[2].doc)

    def test_four_slashes_is_plain_comment(self):
        toks, _ = lex_text("//// not a doc\nfn")
        self.assertIsNone(toks[0].doc)

    def test_doc_comment_with_crlf(self):
        toks, _ = lex_text("/// hi\r\nfn")
        self.assertEqual(toks[0].doc, "hi")


class LexerNumbers(unittest.TestCase):
    def one(self, text: str) -> Token:
        toks, diags = lex_text(text)
        self.assertEqual(codes(diags), [], text)
        self.assertEqual(len(toks), 2, text)
        return toks[0]

    def test_integers_all_bases(self):
        cases = [
            ("123", 123), ("0", 0), ("0x7f", 0x7F), ("0xFF", 255), ("0b1010", 10),
            ("0o17", 15), ("1_000_000", 1000000), ("0x_ff_ff", 0xFFFF), ("007", 7),
        ]
        for text, value in cases:
            with self.subTest(text=text):
                t = self.one(text)
                self.assertEqual(t.kind, "int")
                self.assertEqual(t.value, value)
                self.assertIsNone(t.suffix)

    def test_integer_suffixes(self):
        for suffix in ["u8", "u16", "u32", "u64", "u128", "usize", "i8", "i16", "i32", "i64", "i128", "isize"]:
            with self.subTest(suffix=suffix):
                t = self.one("42" + suffix)
                self.assertEqual((t.kind, t.value, t.suffix), ("int", 42, suffix))
        t = self.one("0xffu8")
        self.assertEqual((t.value, t.suffix), (255, "u8"))
        t = self.one("1_000i64")
        self.assertEqual((t.value, t.suffix), (1000, "i64"))

    def test_malformed_numbers_s004(self):
        for text in ["0x", "0b", "0b102", "0o9", "12abc", "5u7", "1.5u8", "1ef"]:
            with self.subTest(text=text):
                toks, diags = lex_text(text)
                self.assertEqual(codes(diags), ["S004"])
                self.assertIn(toks[0].kind, ("int", "float"))
                # the whole malformed literal is one token
                self.assertEqual(toks[0].text, text)
                self.assertEqual(toks[1].kind, "eof")

    def test_floats(self):
        cases = [
            ("1.5", 1.5, None), ("2e10", 2e10, None), ("2E3", 2000.0, None), ("1.5e-3", 1.5e-3, None),
            ("3.0e+2", 300.0, None), ("1.5f32", 1.5, "f32"), ("2e3f64", 2000.0, "f64"),
            ("1_000.25", 1000.25, None), ("7f32", 7.0, "f32"),
        ]
        for text, value, suffix in cases:
            with self.subTest(text=text):
                t = self.one(text)
                self.assertEqual(t.kind, "float")
                self.assertEqual(t.value, value)
                self.assertEqual(t.suffix, suffix)

    def test_range_is_not_a_float(self):
        self.assertEqual(kinds_texts("0..n"), [("int", "0"), ("punct", ".."), ("ident", "n")])
        self.assertEqual(kinds_texts("0..5"), [("int", "0"), ("punct", ".."), ("int", "5")])
        self.assertEqual(kinds_texts("1...2"), [("int", "1"), ("punct", "..."), ("int", "2")])

    def test_method_on_int_and_tuple_fields(self):
        self.assertEqual(kinds_texts("1.foo"), [("int", "1"), ("punct", "."), ("ident", "foo")])
        # `t.0.1` is two field accesses, not `t . 0.1`
        self.assertEqual(
            kinds_texts("t.0.1"),
            [("ident", "t"), ("punct", "."), ("int", "0"), ("punct", "."), ("int", "1")],
        )
        # hex digits swallow `e`/`f`: no float/exponent in hex
        t = self.one("0x1e5")
        self.assertEqual((t.kind, t.value), ("int", 0x1E5))


class LexerStrings(unittest.TestCase):
    def one(self, text: str) -> Token:
        toks, diags = lex_text(text)
        self.assertEqual(codes(diags), [], text)
        self.assertEqual(len(toks), 2, text)
        return toks[0]

    def test_plain_and_escapes(self):
        t = self.one('"hello"')
        self.assertEqual((t.kind, t.value, t.is_raw), ("str", b"hello", False))
        t = self.one(r'"a\nb\tc\\d\"e\0f\x7f"')
        self.assertEqual(t.value, b"a\nb\tc\\d\"e\x00f\x7f")
        t = self.one(r'"\u{1F600}"')
        self.assertEqual(t.value, "\U0001F600".encode("utf-8"))
        self.assertEqual(len(t.value), 4)
        t = self.one(r'"\u{41}\u{e9}"')
        self.assertEqual(t.value, "Aé".encode("utf-8"))
        # D-037 extra escapes
        t = self.one(r'"\r\'\{\}"')
        self.assertEqual(t.value, b"\r'{}")

    def test_non_ascii_source_is_utf8(self):
        t = self.one('"héllo ☃"')
        self.assertEqual(t.value, "héllo ☃".encode("utf-8"))

    def test_unterminated_s002(self):
        toks, diags = lex_text('"abc\nx')
        self.assertEqual(codes(diags), ["S002"])
        self.assertEqual(toks[0].kind, "str")
        self.assertEqual(toks[0].value, b"abc")
        self.assertEqual(diags.items[0].span.line, 1)
        # lexing continues on the next line
        self.assertEqual((toks[1].kind, toks[1].text, toks[1].span.line), ("ident", "x", 2))
        toks, diags = lex_text('"abc')
        self.assertEqual(codes(diags), ["S002"])

    def test_bad_escapes_s003(self):
        for text in [r'"\q"', r'"\x8f"', r'"\x1"', r'"\u{D800}"', r'"\u{110000}"', r'"\u41"', r'"\u{}"',
                     r'"\u{1234567}"']:
            with self.subTest(text=text):
                toks, diags = lex_text(text)
                self.assertEqual(codes(diags), ["S003"])
                self.assertEqual(toks[0].kind, "str")
                self.assertEqual(toks[1].kind, "eof")

    def test_multiline_raw_string(self):
        src = "const s =\n    \\\\line one \\n \"q\"\n    \\\\  line two // not a comment\nx"
        toks, diags = lex_text(src)
        self.assertEqual(codes(diags), [])
        s = toks[3]
        self.assertEqual(s.kind, "str")
        self.assertTrue(s.is_raw)
        self.assertEqual(s.value, b'line one \\n "q"\n  line two // not a comment')
        self.assertTrue(s.nl_before)
        self.assertEqual(s.span.line, 2)
        self.assertEqual((toks[4].text, toks[4].span.line, toks[4].nl_before), ("x", 4, True))

    def test_raw_string_single_line_and_crlf(self):
        toks, diags = lex_text("\\\\abc\r\n\\\\def\r\nx")
        self.assertEqual(codes(diags), [])
        self.assertEqual(toks[0].value, b"abc\ndef")
        self.assertEqual(toks[1].text, "x")

    def test_char_literals(self):
        t = self.one("'a'")
        self.assertEqual((t.kind, t.value, t.is_byte), ("char", 97, False))
        t = self.one(r"'\n'")
        self.assertEqual(t.value, 10)
        t = self.one(r"'\u{1F600}'")
        self.assertEqual(t.value, 0x1F600)
        t = self.one("'é'")
        self.assertEqual(t.value, 0xE9)
        t = self.one(r"'\''")
        self.assertEqual(t.value, 39)

    def test_byte_literals(self):
        t = self.one("b'a'")
        self.assertEqual((t.kind, t.value, t.is_byte, t.text), ("char", 97, True, "b'a'"))
        t = self.one(r"b'\xff'")
        self.assertEqual(t.value, 255)
        t = self.one(r"b'\0'")
        self.assertEqual(t.value, 0)
        # `b` alone is an identifier
        self.assertEqual(kinds_texts("b + c"), [("ident", "b"), ("punct", "+"), ("ident", "c")])

    def test_char_errors(self):
        cases = [("'ab'", "S002"), ("''", "S002"), ("'a", "S002"), ("b'é'", "S003"), (r"b'\u{41}'", "S003")]
        for text, code in cases:
            with self.subTest(text=text):
                toks, diags = lex_text(text)
                self.assertEqual(codes(diags), [code])
                self.assertEqual(toks[0].kind, "char")


class LexerPunctuation(unittest.TestCase):
    def test_all_punctuation(self):
        ops = (
            "+ - * / % +% -% *% ** .. ... => -> :: ? ! = += -= *= &= |= ^= == != < <= > >= "
            "<< >> & | ^ ~ ( ) { } [ ] , : ; . $"
        ).split()
        for op in ops:
            with self.subTest(op=op):
                self.assertEqual(kinds_texts(op), [("punct", op)])
        # longest match
        self.assertEqual(
            kinds_texts("a+%b-%c*%d**e"),
            [("ident", "a"), ("punct", "+%"), ("ident", "b"), ("punct", "-%"), ("ident", "c"),
             ("punct", "*%"), ("ident", "d"), ("punct", "**"), ("ident", "e")],
        )
        self.assertEqual(kinds_texts("<<="), [("punct", "<<"), ("punct", "=")])
        # `||` and `&&` are never single tokens (closures `fn || ...`, `&&x`)
        self.assertEqual(kinds_texts("||"), [("punct", "|"), ("punct", "|")])
        self.assertEqual(kinds_texts("&&"), [("punct", "&"), ("punct", "&")])

    def test_amp_mut(self):
        self.assertEqual(kinds_texts("&mut x"), [("punct", "&"), ("kw", "mut"), ("ident", "x")])
        self.assertEqual(kinds_texts("&mut"), [("punct", "&"), ("kw", "mut")])

    def test_builtins(self):
        toks, diags = lex_text("@This() @compile_error @link")
        self.assertEqual(codes(diags), [])
        self.assertEqual((toks[0].kind, toks[0].text, toks[0].value), ("builtin", "@This", "This"))
        self.assertEqual((toks[3].kind, toks[3].value), ("builtin", "compile_error"))
        self.assertEqual((toks[4].kind, toks[4].value), ("builtin", "link"))

    def test_bare_at_is_s006(self):
        toks, diags = lex_text("@ x")
        self.assertEqual(codes(diags), ["S006"])
        self.assertEqual(toks[0].text, "x")

    def test_escaped_braces(self):
        toks, diags = lex_text("\\{ \\} {")
        self.assertEqual(codes(diags), [])
        self.assertEqual((toks[0].kind, toks[0].text, toks[0].escaped), ("punct", "\\{", True))
        self.assertEqual((toks[1].text, toks[1].escaped), ("\\}", True))
        self.assertEqual((toks[2].text, toks[2].escaped), ("{", False))


class LexerPositions(unittest.TestCase):
    def test_spans_line_col(self):
        src = "fn main() {\n    let x = 0x10\n\treturn \"s\" 'c'\n}"
        toks, diags = lex_text(src)
        self.assertEqual(codes(diags), [])
        got = [(t.text, t.span.line, t.span.col, t.span.end - t.span.start) for t in toks]
        self.assertEqual(
            got,
            [
                ("fn", 1, 1, 2), ("main", 1, 4, 4), ("(", 1, 8, 1), (")", 1, 9, 1), ("{", 1, 11, 1),
                ("let", 2, 5, 3), ("x", 2, 9, 1), ("=", 2, 11, 1), ("0x10", 2, 13, 4),
                ("return", 3, 2, 6), ('"s"', 3, 9, 3), ("'c'", 3, 13, 3),
                ("}", 4, 1, 1), ("", 4, 2, 0),
            ],
        )

    def test_columns_count_code_points(self):
        toks, _ = lex_text('"éé" x')
        self.assertEqual(toks[1].span.col, 6)

    def test_nl_before(self):
        src = "a b\nc // comment\n\n  d /// doc\ne \\\\raw\nf"
        toks, diags = lex_text(src)
        self.assertEqual(codes(diags), [])
        got = [(t.text, t.nl_before) for t in toks]
        self.assertEqual(
            got,
            [("a", False), ("b", False), ("c", True), ("d", True), ("e", True), ("\\\\raw", False),
             ("f", True), ("", False)],
        )
        self.assertEqual(toks[4].doc, "doc")

    def test_nl_before_eof_and_crlf(self):
        toks, _ = lex_text("a\r\nb\n")
        self.assertEqual([(t.kind, t.nl_before) for t in toks], [("ident", False), ("ident", True), ("eof", True)])
        self.assertEqual((toks[1].span.line, toks[1].span.col), (2, 1))


class LexerErrors(unittest.TestCase):
    def test_invalid_character_s006_and_recovery(self):
        toks, diags = lex_text("let a = 1 # 2\nlet b = café")
        self.assertEqual(codes(diags), ["S006", "S006"])
        self.assertEqual((diags.items[0].span.line, diags.items[0].span.col), (1, 11))
        self.assertEqual((diags.items[1].span.line, diags.items[1].span.col), (2, 12))
        texts = [t.text for t in toks]
        self.assertEqual(texts, ["let", "a", "=", "1", "2", "let", "b", "=", "caf", ""])

    def test_run_of_invalid_characters_is_one_error(self):
        toks, diags = lex_text("x ### y")
        self.assertEqual(codes(diags), ["S006"])
        self.assertEqual(diags.items[0].span.end - diags.items[0].span.start, 3)
        self.assertEqual([t.text for t in toks], ["x", "y", ""])

    def test_stray_backslash(self):
        toks, diags = lex_text("a \\ b")
        self.assertEqual(codes(diags), ["S006"])
        self.assertEqual([t.text for t in toks], ["a", "b", ""])

    def test_too_many_errors_aborts(self):
        with self.assertRaises(TooManyErrors):
            lex_text("#\n" * 60)

    def test_bom_is_skipped(self):
        toks, diags = lex_text("﻿fn")
        self.assertEqual(codes(diags), [])
        self.assertEqual(toks[0].text, "fn")


# ---------------------------------------------------------------------------
# Raw brace groups (spec 6.4 rules 1-6; phase 4f, decisions D-180)


def group_shape(toks: list[Token]) -> list:
    """The token texts, a group as a nested list (``{`` ``}`` left out)."""
    out: list = []
    for t in toks:
        if t.kind == "eof":
            continue
        if t.kind == "group":
            out.append(group_shape(t.value))
        else:
            out.append(t.text)
    return out


class RawGroupTests(unittest.TestCase):
    def shape(self, text: str) -> list:
        toks, diags = lex_text(text)
        self.assertEqual(codes(diags), [], diags.render("short"))
        return group_shape(toks)

    def test_candidate_positions(self):
        # after a call's `(` and `,`, after its `)` on the same line
        self.assertEqual(self.shape("f({ a }, { b })"), ["f", "(", ["a"], ",", ["b"], ")"])
        self.assertEqual(self.shape("html() { x }"), ["html", "(", ")", ["x"]])
        self.assertEqual(self.shape("List(u8) { len: 0 }"), ["List", "(", "u8", ")", ["len", ":", "0"]])
        self.assertEqual(self.shape("@b({ a })"), ["@b", "(", ["a"], ")"])
        # never after a name or a path: struct literals and the paren-less
        # `packet { .. }` are ordinary code (decisions D-190)
        self.assertEqual(self.shape("packet { a: B }"), ["packet", "{", "a", ":", "B", "}"])
        self.assertEqual(self.shape("m.n { a }"), ["m", ".", "n", "{", "a", "}"])

    def test_dot_brace_arguments(self):
        # `.{ ... }` as a whole call argument is raw too (phase 5e, D-248),
        # so a `comptime Tokens` parameter can take it; elsewhere it is not
        self.assertEqual(self.shape('fmt("{}", .{a, b})'), ["fmt", "(", '"{}"', ",", ".", ["a", ",", "b"], ")"])
        self.assertEqual(self.shape("f(.{})"), ["f", "(", ".", [], ")"])
        self.assertEqual(self.shape("let t = .{a, b}"), ["let", "t", "=", ".", "{", "a", ",", "b", "}"])
        self.assertEqual(self.shape("(a, .{ b })"), ["(", "a", ",", ".", "{", "b", "}", ")"])
        self.assertEqual(self.shape("f(x.{ b })"), ["f", "(", "x", ".", "{", "b", "}", ")"])

    def test_never_a_group(self):
        # heads, fn and closure bodies, a `(` that is no call, a `{` on the next line
        self.assertEqual(self.shape("if f() { a }"), ["if", "f", "(", ")", "{", "a", "}"])
        self.assertEqual(self.shape("while x { a }"), ["while", "x", "{", "a", "}"])
        self.assertEqual(self.shape("match x { _ => 1 }"), ["match", "x", "{", "_", "=>", "1", "}"])
        self.assertEqual(self.shape("for i in xs { a }"), ["for", "i", "in", "xs", "{", "a", "}"])
        self.assertEqual(self.shape("fn f() T { a }"), ["fn", "f", "(", ")", "T", "{", "a", "}"])
        self.assertEqual(self.shape("fn f(x: u8) { a }"), ["fn", "f", "(", "x", ":", "u8", ")", "{", "a", "}"])
        self.assertEqual(self.shape("fn |x| (a: u8) u8 { a }"),
                         ["fn", "|", "x", "|", "(", "a", ":", "u8", ")", "u8", "{", "a", "}"])
        self.assertEqual(self.shape("(a, { b })"), ["(", "a", ",", "{", "b", "}", ")"])
        self.assertEqual(self.shape("f()\n{ a }"), ["f", "(", ")", "{", "a", "}"])
        self.assertEqual(self.shape("const E = enum(u8) { A }"),
                         ["const", "E", "=", "enum", "(", "u8", ")", "{", "A", "}"])

    def test_group_token_fields(self):
        toks, _ = lex_text("/// d\nf({ a })")
        g = toks[2]
        self.assertEqual(g.kind, "group")
        self.assertEqual(g.text, "{ a }")
        self.assertEqual((g.span.start, g.span.end), (8, 13))
        self.assertIsNotNone(g.open_tok)
        self.assertIsNotNone(g.close_tok)
        self.assertEqual([t.text for t in g.value], ["a"])
        toks2, _ = lex_text("/// doc\nf() {\n x }")
        self.assertEqual(toks2[3].kind, "group")
        self.assertEqual(toks[0].doc, "d")
        self.assertFalse(toks2[3].nl_before)

    def test_nested_braces_need_no_escaping(self):
        self.assertEqual(self.shape("f({ { { } } x })"), ["f", "(", ["{", "{", "}", "}", "x"], ")"])

    def test_escaped_braces_do_not_count(self):
        toks, diags = lex_text("f({ \\} a \\{ })")
        self.assertEqual(codes(diags), [])
        inner = toks[2].value
        self.assertEqual([t.text for t in inner], ["\\}", "a", "\\{"])
        self.assertTrue(inner[0].escaped and inner[2].escaped)

    def test_backslash_backslash(self):
        # mid-line: one escaped backslash token (rule 4) ...
        toks, diags = lex_text("f({ a \\\\ b })")
        self.assertEqual(codes(diags), [])
        inner = toks[2].value
        self.assertEqual([t.text for t in inner], ["a", "\\\\", "b"])
        self.assertTrue(inner[1].escaped and inner[1].invalid)
        self.assertEqual([le.code for le in inner[1].deferred], ["S006"])
        # ... at the start of its line still a raw string (D-037)
        toks, diags = lex_text("f() {\n  s:\n    \\\\raw }\n  }")
        self.assertEqual(codes(diags), [])
        inner = toks[3].value
        self.assertEqual(inner[2].kind, "str")
        self.assertTrue(inner[2].is_raw)

    def test_a_mid_line_backslash_backslash_group_is_lexed_again_as_code(self):
        # read as code, a group with a mid-line `\\` is ordinary Charmi again,
        # where it starts a raw string (decisions D-190); its group token
        # keeps rule 4's tokens for a `Tokens` reading
        src = SourceFile("t.charmi", "f({ \\\\abc\n})")
        toks = lex(src, Diagnostics())
        g = toks[2]
        self.assertEqual(g.kind, "group")
        self.assertTrue(g.relex)
        self.assertEqual([t.text for t in g.value], ["\\\\", "abc"])
        again = relex_group(src, g)
        assert again is not None
        self.assertEqual([(t.kind, t.is_raw) for t in again], [("str", True)])
        # a raw string that would swallow the group's `}`: rule 4's tokens stay
        src2 = SourceFile("t.charmi", "f({ \\\\a}b\n})")
        toks2 = lex(src2, Diagnostics())
        self.assertIsNone(relex_group(src2, toks2[2]))

    def test_braces_in_strings_chars_and_comments_are_not_counted(self):
        toks, diags = lex_text("f({ \"{\" '}' // }\n x })")
        self.assertEqual(codes(diags), [])
        self.assertEqual([t.kind for t in toks[2].value], ["str", "char", "ident"])

    def test_rule_6_characters_are_punct(self):
        toks, diags = lex_text("html() { <div>@#</div> é ` \\x }")
        self.assertEqual(codes(diags), [])
        inner = toks[3].value
        invalid = [t.text for t in inner if t.invalid]
        self.assertEqual(invalid, ["@", "#", "é", "`", "\\"])
        for t in inner:
            if t.invalid:
                self.assertEqual(t.kind, "punct")
                self.assertEqual([le.code for le in t.deferred], ["S006"])

    def test_deferred_s003_s004_and_immediate_s002(self):
        toks, diags = lex_text('f({ "\\q" 5px })')
        self.assertEqual(codes(diags), [])
        inner = toks[2].value
        self.assertEqual([le.code for le in inner[0].deferred], ["S003"])
        self.assertEqual([le.code for le in inner[1].deferred], ["S004"])
        toks, diags = lex_text('f({ "abc\n })')
        self.assertEqual(codes(diags), ["S002"])

    def test_unterminated_group_is_one_m002(self):
        toks, diags = lex_text("fn main() {\n  f({ { x )\n}\n")
        self.assertEqual(codes(diags), ["M002"])
        d = diags.items[0]
        self.assertEqual((d.span.line, d.span.col), (2, 5))
        self.assertEqual(len(d.secondary), 1)
        self.assertEqual(toks[7].kind, "group")
        self.assertIsNone(toks[7].close_tok)

    def test_deep_nesting_is_iterative(self):
        n = 10000
        text = "f({" + "{" * n + "x" + "}" * n + "})"
        toks, diags = lex_text(text)
        self.assertEqual(codes(diags), [])
        g = toks[2]
        self.assertEqual(g.kind, "group")
        self.assertEqual(sum(1 for t in g.value if t.text == "{"), n)  # plain braces inside, counted

    @performance
    def test_megabyte_group_lexes_in_linear_time(self):
        import time
        body = "a + (b, c) [1] { x } " * 50000  # about 1 MB
        text = "f({ " + body + " })"
        self.assertGreater(len(text), 1000000)
        t0 = time.process_time()  # CPU time: robust on a loaded host
        toks, diags = lex_text(text)
        dt = time.process_time() - t0
        self.assertEqual(codes(diags), [])
        self.assertEqual(toks[2].kind, "group")
        self.assertLess(dt, 20.0)


if __name__ == "__main__":
    unittest.main()
