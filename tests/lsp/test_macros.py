"""The language server and macros (phase 4f, decisions D-180..D-189): the
diagnostics of expansions are those of `charmc check` with the expansion
labels as related information; hover, definition and references work on
the caller's tokens inside `Ast(K)` and block arguments, while the tokens a
macro's `quote` made have no occurrence or type; hover on a macro call
shows its signature and expansion; generated items are document symbols at
the call; renaming a name that occurs in a raw `Tokens` argument is refused;
and the index survives mutated macro files."""

from __future__ import annotations

import os
import random
import unittest

from tests.lsp.lsp_client import Doc, LspClient, Shared, charmc_check, find, offset_to_pos, uri_for

PROGRAM = """\
import std.meta

fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {
    quote { if not ($cond) { return Err($err) } }
}

fn double(comptime e: Ast(.Expr)) Tokens {
    quote { { let tmp = $e  tmp +% tmp } }
}

fn count(comptime t: Tokens) Tokens {
    std.meta.lit(t.len())
}

fn make_fns() Tokens {
    quote { pub fn generated() i32 { 7 } }
}

make_fns()

fn check(len: u32) !u32 {
    ensure({ len <= 4096 }, { error.TooLong })
    Ok(len)
}

pub fn main() i32 {
    let width = 3
    let d = double({ width *% 2 })
    let n = count({ width width })
    let g = generated()
    d +% g
}
"""

BAD = """\
fn twice(comptime e: Ast(.Expr)) Tokens { quote { $e +% $e } }
fn leaky() Tokens { quote { undefined_name } }

pub fn main() i32 {
    let a = twice({ 1 + })
    let b = leaky()
    0
}
"""


def hover_text(result) -> str:
    if result is None:
        return ""
    c = result["contents"]
    return c["value"] if isinstance(c, dict) else str(c)


class MacroFeatureTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.uri = uri_for("macros.charmi")
        cls.diags = cls.c.open(cls.uri, PROGRAM)
        cls.bad_uri = uri_for("bad_macros.charmi")
        cls.bad_diags = cls.c.open(cls.bad_uri, BAD)

    @classmethod
    def tearDownClass(cls):
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def at(self, needle: str, nth: int = 0, delta: int = 0) -> dict:
        line, ch = find(PROGRAM, needle, nth, delta)
        return self.c.pos(self.uri, line, ch)

    def test_program_is_clean(self):
        self.assertEqual(self.diags, [])

    def test_errors_in_and_of_macros_with_related_information(self):
        codes = sorted(d["code"] for d in self.bad_diags)
        self.assertEqual(codes, ["M001", "N001"])
        n001 = [d for d in self.bad_diags if d["code"] == "N001"][0]
        self.assertEqual(n001["range"]["start"]["line"], 5)  # at the call, `let b = leaky()`
        rel = n001.get("relatedInformation", [])
        self.assertTrue(any("`leaky` made this code" in r["message"] for r in rel), rel)
        self.assertTrue(any(r["location"]["range"]["start"]["line"] == 1 for r in rel), rel)

    def test_hover_on_caller_token_in_ast_argument(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("len <= 4096")))
        self.assertIn("u32", h)
        h2 = hover_text(self.c.request("textDocument/hover", self.at("width *% 2")))
        self.assertIn("width", h2)

    def test_definition_and_references_from_argument_tokens(self):
        locs = self.c.request("textDocument/definition", self.at("width *% 2"))
        if isinstance(locs, dict):
            locs = [locs]
        line, _ = find(PROGRAM, "let width")
        self.assertEqual(locs[0]["range"]["start"]["line"], line)
        refs = self.c.request("textDocument/references", {**self.at("let width", 0, 4),
                                                          "context": {"includeDeclaration": True}})
        lines = sorted(r["range"]["start"]["line"] for r in refs)
        self.assertIn(find(PROGRAM, "width *% 2")[0], lines)

    def test_no_hover_on_tokens_a_quote_made(self):
        # `tmp` in `double`'s quote is a literal token: no local, no type.
        h = hover_text(self.c.request("textDocument/hover", self.at("tmp = $e")))
        self.assertNotIn("let tmp", h)
        self.assertNotIn("i32", h)

    def test_hover_on_macro_call_shows_signature_and_expansion(self):
        h = hover_text(self.c.request("textDocument/hover", self.at("double({ width")))
        self.assertIn("fn double(comptime e: Ast(.Expr)) Tokens", h)
        self.assertIn("expands to", h)
        self.assertIn("tmp +% tmp", h)

    def test_generated_items_are_document_symbols_at_the_call(self):
        syms = self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": self.uri}})
        names = {}
        for s in syms:
            names[s["name"]] = s
        self.assertIn("generated", names)
        line, _ = find(PROGRAM, "make_fns()\n")
        rng = names["generated"].get("range") or names["generated"]["location"]["range"]
        self.assertEqual(rng["start"]["line"], line)

    def test_rename_inside_raw_tokens_argument_is_refused(self):
        err = None
        try:
            self.c.request("textDocument/rename", {**self.at("let width", 0, 4), "newName": "w2"})
        except Exception as exc:  # the server answers with an error
            err = exc
        self.assertIsNotNone(err)
        self.assertIn("raw", str(err))


ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


# Mutants on which charmc's sema fails with I001 (`charmc check` of the
# mutant does too; D-1473): `{ quote }` spliced by a macro into another
# macro's raw `{ ... }` argument.  charmi0 accepted them.
CHARMC_SEMA_I001 = {("tests/reject/m003_recursive_macros.charmi", 4)}


def macro_corpus() -> list[str]:
    out = []
    for base in ("tests/run", "tests/reject"):
        top = os.path.join(ROOT, base)
        for dirpath, _dirs, files in os.walk(top):
            for f in sorted(files):
                if f.endswith(".charmi") and ("macro" in f or "macro" in dirpath or f.startswith("m00")):
                    out.append(os.path.join(dirpath, f))
    return sorted(out)


def file_uri(path: str) -> str:
    import urllib.parse
    return "file://" + urllib.parse.quote(path)


class MacroIndexTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = Shared.start()
        cls.legend = Shared.legend

    @classmethod
    def tearDownClass(cls):
        cls.c.close()

    def test_semantic_tokens_on_argument_tokens_not_on_quote_tokens(self):
        d = Doc(self.c, "macros_sem.charmi", PROGRAM)
        starts = [tuple(offset_to_pos(PROGRAM, s).values()) for (s, _e, _t) in d.tokens(self.legend)]
        self.assertIn(find(PROGRAM, "width *% 2"), starts)   # a caller token in an `Ast(.Expr)` argument
        self.assertIn(find(PROGRAM, "len <= 4096"), starts)
        self.assertNotIn(find(PROGRAM, "tmp = $e"), starts)   # a literal token of `double`'s quote
        w = PROGRAM.index("width *% 2")
        defs = d.definition(w)
        self.assertEqual([PROGRAM[x[1]:x[2]] for x in defs], ["width"])

    def test_same_diagnostics_as_check_on_macro_files(self):
        for i, path in enumerate(macro_corpus()):
            with self.subTest(path=os.path.relpath(path, ROOT)):
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                real = os.path.realpath(path)
                want = sorted((code, line) for (p, line, _col, sev, code, _m) in charmc_check(path)
                              if os.path.realpath(os.path.join(ROOT, p)) == real and sev in ("error", "warning"))
                diags = self.c.open(file_uri(path), text)
                self.c.notify("textDocument/didClose", {"textDocument": {"uri": file_uri(path)}})
                got = sorted((d.get("code"), d["range"]["start"]["line"] + 1) for d in diags)
                self.assertEqual(got, want)

    def test_index_survives_mutated_macro_files(self):
        # (charmi0's `idx.errors` has no protocol equivalent: the server
        # must answer documentSymbol and semantic tokens for every mutant,
        # with no I001 and no error log.)
        rng = random.Random(4242)
        files = macro_corpus()
        self.assertTrue(files)
        pieces = ["{", "}", "(", ")", "quote", "$", "#", "@", "\\\\", "\\{", "\\}", ",", "macro", "{ x }", "\n"]
        for path in files:
            with open(path, encoding="utf-8") as f:
                text = f.read()
            uri = file_uri(path)
            version = 0
            for k in range(6):
                pos = rng.randrange(0, max(1, len(text)))
                mutated = text[:pos] + rng.choice(pieces) + text[pos:]
                with self.subTest(path=os.path.relpath(path, ROOT), k=k):
                    version += 1
                    if version == 1:
                        diags = self.c.open(uri, mutated)
                    else:
                        self.c.change(uri, version, [{"text": mutated}])
                        diags = self.c.diagnostics_for(uri, version)
                    rel = os.path.relpath(path, ROOT)
                    if (rel, k) in CHARMC_SEMA_I001:
                        # A charmc sema bug that `charmc check` shows too (D-1473): expected until fixed.
                        self.assertIn("I001", [d.get("code") for d in diags])
                    else:
                        self.assertNotIn("I001", [d.get("code") for d in diags])
                    self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
                    self.c.request("textDocument/semanticTokens/full", {"textDocument": {"uri": uri}})
            self.c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
        errors = [n["params"]["message"] for n in self.c.notifications
                  if n.get("method") == "window/logMessage" and n["params"].get("type") == 1
                  and not any(p in n["params"]["message"] for (p, _k) in CHARMC_SEMA_I001)]
        self.assertEqual(errors, [])


if __name__ == "__main__":
    unittest.main()
