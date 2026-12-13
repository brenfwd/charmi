"""The duplicate-code check of the new compiler (tools/clones.py) and its lexer (tools/charmi_tokens.py)."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import charmi_tokens as ct  # noqa: E402
import clones  # noqa: E402

# A function of about 70 counted tokens; `{n}` makes each copy's name differ.
BODY = """
fn walk{n}(items: []Item, out: &mut List(u32)) Stop!u32 {{
    var total: u32 = 0
    for item in items {{
        if item.weight > limit(item) {{
            out.push(item.id)?
            total = total + item.weight
        }} else {{
            total = total - discount(item.weight, item.id)
        }}
    }}
    while total > 100 {{ total = shrink(total) }}
    return total
}}
"""


def findings(files: dict[str, str], min_tokens: int = 40) -> list[clones.Finding]:
    with tempfile.TemporaryDirectory(prefix="clones-") as root:
        for rel, text in files.items():
            path = os.path.join(root, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        return clones.find(root, min_tokens)


def renamed(text: str) -> str:
    """`text` with its local names and constants changed, its calls and shape kept."""
    for old, new in (("items", "rows"), ("total", "sum"), ("item", "row"), ("100", "7"), ("u32", "u64")):
        text = text.replace(old, new)
    return text


class Lexer(unittest.TestCase):
    def kinds(self, text: str) -> list[tuple[str, str]]:
        return [(t.kind, t.text) for t in ct.tokenize(text)]

    def test_comments_and_spacing_are_dropped(self) -> None:
        self.assertEqual(self.kinds("let a = 1 // one\n/// doc\n"),
                         [(ct.KEYWORD, "let"), (ct.IDENT, "a"), (ct.PUNCT, "="), (ct.NUMBER, "1")])

    def test_literals_are_one_token(self) -> None:
        text = 'f("a {g("b")} c", x"de ad", b\'z\', \'\\n\', 0x7f_u8, 1.5e-3)'
        kinds = [k for k, _ in self.kinds(text)]
        self.assertEqual(kinds.count(ct.STRING), 2)
        self.assertEqual(kinds.count(ct.CHAR), 2)
        self.assertEqual(kinds.count(ct.NUMBER), 2)

    def test_a_raw_string_spans_its_lines(self) -> None:
        tokens = ct.tokenize("let s =\n    \\\\one\n    \\\\two\nlet t = 2\n")
        self.assertEqual([t.kind for t in tokens][3], ct.STRING)
        self.assertEqual(tokens[-1].line, 4)

    def test_tuple_indexes_are_not_numbers(self) -> None:
        self.assertEqual(self.kinds("t.1.0")[1:], [(ct.PUNCT, "."), (ct.INDEX, "1"), (ct.PUNCT, "."), (ct.INDEX, "0")])

    def test_ranges_keep_their_numbers(self) -> None:
        self.assertEqual([k for k, _ in self.kinds("0..10")], [ct.NUMBER, ct.PUNCT, ct.NUMBER])


class Detection(unittest.TestCase):
    def test_an_exact_copy_across_files(self) -> None:
        got = findings({"a/x.charmi": BODY.format(n=""), "b/y.charmi": "\n\n" + BODY.format(n="")})
        self.assertEqual([(str(f.a), str(f.b), f.kind) for f in got], [("a/x.charmi:2-14", "b/y.charmi:4-16", "exact")])

    def test_a_copy_with_other_names_is_renamed(self) -> None:
        got = findings({"x.charmi": BODY.format(n="1") + renamed(BODY.format(n="2"))})
        self.assertEqual([f.kind for f in got], ["renamed"])

    def test_different_calls_do_not_match(self) -> None:
        other = BODY.format(n="2").replace("limit(", "bound(").replace("discount(", "rebate(").replace("shrink(", "halve(")
        self.assertEqual(findings({"x.charmi": BODY.format(n="1") + other}), [])

    def test_short_runs_do_not_count(self) -> None:
        got = findings({"x.charmi": BODY.format(n="1") + BODY.format(n="2")}, min_tokens=200)
        self.assertEqual([f.kind for f in got], ["near"])

    def test_the_output_line(self) -> None:
        got = findings({"x.charmi": BODY.format(n="1") + BODY.format(n="2")})
        self.assertRegex(clones.report(got), r"x\.charmi ~ x\.charmi\n  x\.charmi:2-14 ~ x\.charmi:16-28 \(\w+, \d+\)")


class Rows(unittest.TestCase):
    """Repetitive structure does not count toward a clone."""

    def test_a_dispatch_match_and_a_table(self) -> None:
        arms = "".join(f"        .V{i} => {i},\n" for i in range(40))
        rows = "".join(f'    Row {{ name: "n{i}", size: {i}, ok: true }},\n' for i in range(40))
        text = f"fn f(v: V) u32 {{\n    match v {{\n{arms}    }}\n}}\nconst ROWS = [\n{rows}]\n"
        self.assertEqual(findings({"a.charmi": text, "b.charmi": text.replace("fn f", "fn g")}), [])

    def test_an_import_block(self) -> None:
        imports = "".join(f"import base.m{i}.{{ A{i}, B{i} }}\n" for i in range(40))
        self.assertEqual(findings({"a.charmi": imports, "b.charmi": imports}), [])

    def test_a_repeated_line(self) -> None:
        deinit = "fn d(self: S) void {\n" + "".join(f"    f{i}.deinit()\n" for i in range(40)) + "}\n"
        self.assertEqual(findings({"a.charmi": deinit, "b.charmi": deinit.replace("fn d", "fn e")}), [])

    def test_forwarders(self) -> None:
        methods = "".join(
            f"    pub fn write_{i}(self: &P, out: &mut List(u8), x: T{i}) Stop!void {{\n        self.write(out, .V{i}(x))\n    }}\n"
            f"    pub fn get_{i}(self: &P) u32 {{ self.field_{i} }}\n"
            for i in range(12)
        )
        text = f"const P = struct {{\n{methods}}}\n"
        self.assertEqual(findings({"a.charmi": text, "b.charmi": text.replace("const P", "const Q")}), [])

    def test_is_row(self) -> None:
        def row(line: str) -> bool:
            tokens = ct.tokenize(line)
            return clones.is_row([t.text for t in tokens], [t.kind for t in tokens])

        self.assertTrue(row('.Add => "add",'))
        self.assertTrue(row("(.AtomicLoad, \"atomic.load\", 2, true),"))
        self.assertTrue(row("name: compute(x),"))
        self.assertTrue(row("},"))
        self.assertFalse(row(".Add => {"))
        self.assertFalse(row("let x = f(y)"))
        self.assertFalse(row("total = total + 1"))
        self.assertFalse(row("out.push(item)?"))


class Near(unittest.TestCase):
    def test_functions_with_a_changed_line_are_near(self) -> None:
        lines = "".join(f"    let v{i} = step{i}(a, b)?\n" for i in range(12))
        first = f"fn f(a: u32, b: u32) Stop!void {{\n{lines}}}\n"
        second = first.replace("fn f", "fn g").replace("step3(a, b)", "other(b)").replace("step9(a, b)", "x.y(a)")
        got = findings({"a.charmi": first, "b.charmi": second}, min_tokens=1000)
        self.assertEqual([f.kind for f in got], ["near"])


if __name__ == "__main__":
    unittest.main()
