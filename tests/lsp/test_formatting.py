"""Phase 5.2 item 10: `textDocument/formatting` and `rangeFormatting`
(decisions D-313).

The capability is advertised; applying the edits gives exactly the CLI's
output for every examples/ file; the edits are minimal (an edit far from a
one-line change does not touch it); CRLF documents, astral characters,
range formatting grown to whole items (an import run keeps every import
exactly once), syntax errors (``null``), a `didChange` then formatting,
cancellation, the analysis hook (formatting never runs an analysis) and
ignored `FormattingOptions`."""

from __future__ import annotations

import glob
import io
import os
import unittest

from charmi0 import fmt
from charmi0.lsp import features as F
from charmi0.lsp import jsonrpc as J
from charmi0.lsp import server as S
from charmi0.lsp.documents import LineIndex
from tests.lsp.lsp_client import LspClient, uri_for

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OPTIONS = {"tabSize": 2, "insertSpaces": False}

UGLY = "fn f()   u8 {\n  1\n}\n\nfn g() u8 { 2 }\n"
PRETTY = "fn f() u8 {\n    1\n}\n\nfn g() u8 { 2 }\n"


def apply_edits(text: str, edits: list[dict]) -> str:
    """Apply LSP edits (non-overlapping, any order) to ``text``, the way an
    editor does (positions in UTF-16 against the original text)."""
    idx = LineIndex(text)
    spans = []
    for e in edits:
        r = e["range"]
        lo = idx.offset_at(r["start"]["line"], r["start"]["character"])
        hi = idx.offset_at(r["end"]["line"], r["end"]["character"])
        spans.append((lo, hi, e["newText"]))
    spans.sort()
    out = []
    pos = 0
    for lo, hi, new in spans:
        assert lo >= pos, "overlapping edits"
        out.append(text[pos:lo])
        out.append(new)
        pos = hi
    out.append(text[pos:])
    return "".join(out)


def ordered_and_disjoint(edits: list[dict]) -> bool:
    prev = (-1, -1)
    for e in edits:
        s = (e["range"]["start"]["line"], e["range"]["start"]["character"])
        if s < prev:
            return False
        prev = (e["range"]["end"]["line"], e["range"]["end"]["character"])
    return True


class FeatureTests(unittest.TestCase):
    """The edit computation, in process."""

    def test_examples_match_the_cli(self) -> None:
        files = sorted(glob.glob(os.path.join(ROOT, "examples", "*.charmi")))
        self.assertGreater(len(files), 10)
        for p in files:
            with open(p, encoding="utf-8") as f:
                text = f.read()
            r = fmt.format_source(text, p)
            if r.status != fmt.OK:
                continue
            with self.subTest(file=os.path.basename(p)):
                out = F.format_document(text, p)
                self.assertIsNotNone(out.edits)
                self.assertTrue(ordered_and_disjoint(out.edits))
                self.assertEqual(apply_edits(text, out.edits), r.text)

    def test_unchanged_document_gives_no_edits(self) -> None:
        self.assertEqual(F.format_document(PRETTY, "a.charmi").edits, [])

    def test_minimal_edits(self) -> None:
        body = "".join(f"fn f{k}() u8 {{ {k} }}\n" for k in range(40))
        text = body.replace("fn f20() u8 { 20 }", "fn f20()   u8 { 20 }")
        edits = F.format_document(text, "a.charmi").edits
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["range"]["start"]["line"], 20)
        self.assertEqual(edits[0]["range"]["end"]["line"], 21)
        self.assertEqual(apply_edits(text, edits), body)

    def test_crlf_document(self) -> None:
        crlf = PRETTY.replace("\n", "\r\n")
        self.assertEqual(F.format_document(crlf, "a.charmi").edits, [])
        ugly = UGLY.replace("\n", "\r\n")
        edits = F.format_document(ugly, "a.charmi").edits
        got = apply_edits(ugly, edits)
        self.assertEqual(got.replace("\r\n", "\n"), PRETTY)

    def test_astral_characters_above_an_edit(self) -> None:
        text = "// 😀 smile 😀\nfn f()   u8 { 1 }\n"
        edits = F.format_document(text, "a.charmi").edits
        self.assertEqual(edits[0]["range"]["start"], {"line": 1, "character": 0})
        self.assertEqual(apply_edits(text, edits), "// 😀 smile 😀\nfn f() u8 { 1 }\n")

    def test_syntax_errors_give_null(self) -> None:
        out = F.format_document("fn f( {\n", "a.charmi")
        self.assertIsNone(out.edits)
        self.assertIn("syntax errors", out.message)
        self.assertIsNone(F.format_document("fn f() u8 { 1 }\rfn g() u8 { 2 }\n", "a.charmi").edits)

    def test_ignore_directive_gives_no_edits(self) -> None:
        self.assertEqual(F.format_document("fn  f() u8 { 1 }\n// fmt: ignore-file\n", "a.charmi").edits, [])

    def test_range_touches_only_its_items(self) -> None:
        text = "fn a()   u8 { 1 }\n\nfn b()   u8 { 2 }\n\nfn c()   u8 { 3 }\n"
        idx = LineIndex(text)
        lo = idx.offset_at(2, 3)
        out = F.format_range(text, "a.charmi", lo, lo)
        self.assertEqual(apply_edits(text, out.edits), "fn a()   u8 { 1 }\n\nfn b() u8 { 2 }\n\nfn c()   u8 { 3 }\n")
        for e in out.edits:
            self.assertEqual(e["range"]["start"]["line"], 2)

    def test_range_in_an_import_run_keeps_every_import_once(self) -> None:
        text = "import zeta\n// about alpha\nimport alpha\nimport mid\n\nfn f()   u8 { 1 }\n"
        idx = LineIndex(text)
        lo = idx.offset_at(0, 2)
        out = F.format_range(text, "a.charmi", lo, lo)
        got = apply_edits(text, out.edits)
        self.assertEqual(got, "// about alpha\nimport alpha\nimport mid\nimport zeta\n\nfn f()   u8 { 1 }\n")
        for name in ("alpha", "mid", "zeta"):
            self.assertEqual(got.count("import " + name + "\n"), 1)

    def test_range_outside_items(self) -> None:
        text = "fn a() u8 { 1 }\n\n\n"
        self.assertEqual(F.format_range(text, "a.charmi", len(text), len(text)).edits, [])


class ServerHookTests(unittest.TestCase):
    """Formatting bypasses the analysis (in process: ``Server.analysis_runs``)."""

    def test_formatting_runs_no_analysis(self) -> None:
        out = io.BytesIO()
        srv = S.Server(J.MessageReader(io.BytesIO(b"")), J.MessageWriter(out))
        srv.initialized = True
        uri = uri_for("hook.charmi")
        srv.on_did_open({"textDocument": {"uri": uri, "languageId": "charmi", "version": 1, "text": UGLY}})
        runs = srv.analysis_runs
        self.assertEqual(runs, 1)
        srv.on_did_change({"textDocument": {"uri": uri, "version": 2},
                           "contentChanges": [{"text": UGLY + "fn h()   u8 { 3 }\n"}]})
        edits = srv.on_formatting({"textDocument": {"uri": uri}, "options": OPTIONS})
        self.assertEqual(srv.analysis_runs, runs)
        self.assertEqual(apply_edits(UGLY + "fn h()   u8 { 3 }\n", edits), PRETTY + "fn h() u8 { 3 }\n")


class ProtocolTests(unittest.TestCase):
    """Over the wire."""

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.init = cls.c.initialize()

    @classmethod
    def tearDownClass(cls) -> None:
        code = cls.c.shutdown_and_exit()
        assert code == 0, code

    def test_capability_advertised(self) -> None:
        caps = self.init["capabilities"]
        self.assertTrue(caps["documentFormattingProvider"])
        self.assertTrue(caps["documentRangeFormattingProvider"])
        self.assertNotIn("documentOnTypeFormattingProvider", caps)

    def test_formatting_uses_the_changed_text(self) -> None:
        uri = uri_for("fmt_change.charmi")
        self.c.open(uri, PRETTY)
        self.c.change(uri, 2, [{"text": UGLY}])
        edits = self.c.request("textDocument/formatting", {"textDocument": {"uri": uri}, "options": OPTIONS})
        self.assertEqual(apply_edits(UGLY, edits), PRETTY)

    def test_options_are_ignored(self) -> None:
        uri = uri_for("fmt_options.charmi")
        self.c.open(uri, UGLY)
        a = self.c.request("textDocument/formatting", {"textDocument": {"uri": uri}, "options": OPTIONS})
        b = self.c.request("textDocument/formatting",
                           {"textDocument": {"uri": uri}, "options": {"tabSize": 8, "insertSpaces": True}})
        self.assertEqual(a, b)

    def test_syntax_error_gives_null_and_a_log_line(self) -> None:
        uri = uri_for("fmt_bad.charmi")
        self.c.open(uri, "fn f( {\n")
        r = self.c.request("textDocument/formatting", {"textDocument": {"uri": uri}, "options": OPTIONS})
        self.assertIsNone(r)
        n = self.c.wait_notification("window/logMessage", lambda p: "syntax errors" in p.get("message", ""))
        self.assertIn("fmt_bad.charmi", n["params"]["message"] if "params" in n else n["message"])

    def test_range_formatting(self) -> None:
        uri = uri_for("fmt_range.charmi")
        text = "fn a()   u8 { 1 }\nfn b()   u8 { 2 }\n"
        self.c.open(uri, text)
        r = self.c.request("textDocument/rangeFormatting",
                           {"textDocument": {"uri": uri}, "options": OPTIONS,
                            "range": {"start": {"line": 1, "character": 0}, "end": {"line": 1, "character": 3}}})
        self.assertEqual(apply_edits(text, r), "fn a()   u8 { 1 }\nfn b() u8 { 2 }\n")

    def test_cancellation(self) -> None:
        uri = uri_for("fmt_cancel.charmi")
        self.c.open(uri, UGLY)
        # A cancelled request still gets one response: the edits, or
        # RequestCancelled if the cancel arrived first; never a hang.
        msg_id = self.c.request_async("textDocument/formatting", {"textDocument": {"uri": uri}, "options": OPTIONS})
        self.c.notify("$/cancelRequest", {"id": msg_id})
        resp = self.c.wait_response(msg_id)
        if "error" in resp:
            self.assertEqual(resp["error"]["code"], J.REQUEST_CANCELLED)
        else:
            self.assertEqual(apply_edits(UGLY, resp["result"]), PRETTY)


if __name__ == "__main__":
    unittest.main()
