"""Phase 5.2 item 10: `textDocument/formatting` and `rangeFormatting`
(decisions D-313).

The capability is advertised; applying the edits gives exactly the CLI's
(`charmc fmt -`) output for every examples/ file; the edits are minimal (an
edit far from a one-line change does not touch it); CRLF documents, astral
characters, range formatting grown to whole items (an import run keeps every
import exactly once), syntax errors (``null``), a `didChange` then
formatting, cancellation, formatting runs no analysis, and ignored
`FormattingOptions`.  Everything goes through the server (decisions D-1455)."""

from __future__ import annotations

import glob
import os
import subprocess
import unittest

from tests.lsp.lsp_client import LspClient, offset_to_pos, pos_to_offset, server_argv, uri_for

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
OPTIONS = {"tabSize": 2, "insertSpaces": False}
REQUEST_CANCELLED = -32800

UGLY = "fn f()   u8 {\n  1\n}\n\nfn g() u8 { 2 }\n"
PRETTY = "fn f() u8 {\n    1\n}\n\nfn g() u8 { 2 }\n"


def line_offset(text: str, line: int, ch: int) -> int:
    """The offset of LSP position (line, UTF-16 ch) in ``text`` (lines end
    at `\r\n`, `\r` or `\n`; past the end of a line: its end)."""
    starts = [0]
    i = 0
    while i < len(text):
        c = text[i]
        if c == "\r" and i + 1 < len(text) and text[i + 1] == "\n":
            i += 2
            starts.append(i)
            continue
        if c in "\r\n":
            starts.append(i + 1)
        i += 1
    if line >= len(starts):
        return len(text)
    off = starts[line]
    end = starts[line + 1] if line + 1 < len(starts) else len(text)
    units = 0
    while off < end and text[off] not in "\r\n" and units < ch:
        units += 2 if ord(text[off]) > 0xFFFF else 1
        off += 1
    return off


def apply_edits(text: str, edits: list[dict]) -> str:
    """Apply LSP edits (non-overlapping, any order) to ``text``, the way an
    editor does (positions in UTF-16 against the original text)."""
    spans = []
    for e in edits:
        r = e["range"]
        lo = line_offset(text, r["start"]["line"], r["start"]["character"])
        hi = line_offset(text, r["end"]["line"], r["end"]["character"])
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


def cli_format(text: str) -> str | None:
    """`charmc fmt -` of ``text`` (None: it does not format)."""
    p = subprocess.run([server_argv()[0], "fmt", "-"], input=text.encode("utf-8"), capture_output=True, timeout=120)
    if p.returncode != 0:
        return None
    return p.stdout.decode("utf-8")


class Outcome:
    def __init__(self, edits, message: str = ""):
        self.edits = edits
        self.message = message


class FeatureTests(unittest.TestCase):
    """The edit computation, through one server."""

    n = 0

    @classmethod
    def setUpClass(cls) -> None:
        cls.c = LspClient()
        cls.c.initialize()

    @classmethod
    def tearDownClass(cls) -> None:
        cls.c.close()

    def doc(self, text: str) -> str:
        type(self).n += 1
        uri = uri_for(f"fmt_feature_{self.n}.charmi")
        self.c.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": "charmi", "version": 1, "text": text}})
        return uri

    def outcome(self, uri: str, r) -> Outcome:
        msg = ""
        if r is None:
            n = self.c.wait_notification("window/logMessage", lambda p: uri in p.get("message", ""), timeout=10)
            msg = n.get("message", "")
        self.c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
        return Outcome(r, msg)

    def format_document(self, text: str) -> Outcome:
        uri = self.doc(text)
        r = self.c.request("textDocument/formatting", {"textDocument": {"uri": uri}, "options": OPTIONS})
        return self.outcome(uri, r)

    def format_range(self, text: str, lo: int, hi: int) -> Outcome:
        uri = self.doc(text)
        r = self.c.request("textDocument/rangeFormatting", {
            "textDocument": {"uri": uri}, "options": OPTIONS,
            "range": {"start": offset_to_pos(text, lo), "end": offset_to_pos(text, hi)}})
        return self.outcome(uri, r)

    def test_examples_match_the_cli(self) -> None:
        files = sorted(glob.glob(os.path.join(ROOT, "examples", "*.charmi")))
        self.assertGreater(len(files), 10)
        for p in files:
            with open(p, encoding="utf-8") as f:
                text = f.read()
            want = cli_format(text)
            if want is None:
                continue
            with self.subTest(file=os.path.basename(p)):
                out = self.format_document(text)
                self.assertIsNotNone(out.edits)
                self.assertTrue(ordered_and_disjoint(out.edits))
                self.assertEqual(apply_edits(text, out.edits), want)

    def test_unchanged_document_gives_no_edits(self) -> None:
        self.assertEqual(self.format_document(PRETTY).edits, [])

    def test_minimal_edits(self) -> None:
        body = "".join(f"fn f{k}() u8 {{ {k} }}\n" for k in range(40))
        text = body.replace("fn f20() u8 { 20 }", "fn f20()   u8 { 20 }")
        edits = self.format_document(text).edits
        self.assertEqual(len(edits), 1)
        self.assertEqual(edits[0]["range"]["start"]["line"], 20)
        self.assertEqual(edits[0]["range"]["end"]["line"], 21)
        self.assertEqual(apply_edits(text, edits), body)

    def test_crlf_document(self) -> None:
        crlf = PRETTY.replace("\n", "\r\n")
        self.assertEqual(self.format_document(crlf).edits, [])
        ugly = UGLY.replace("\n", "\r\n")
        edits = self.format_document(ugly).edits
        got = apply_edits(ugly, edits)
        self.assertEqual(got.replace("\r\n", "\n"), PRETTY)

    def test_astral_characters_above_an_edit(self) -> None:
        text = "// \U0001F600 smile \U0001F600\nfn f()   u8 { 1 }\n"
        edits = self.format_document(text).edits
        self.assertEqual(edits[0]["range"]["start"], {"line": 1, "character": 0})
        self.assertEqual(apply_edits(text, edits), "// \U0001F600 smile \U0001F600\nfn f() u8 { 1 }\n")

    def test_syntax_errors_give_null(self) -> None:
        out = self.format_document("fn f( {\n")
        self.assertIsNone(out.edits)
        self.assertIn("syntax errors", out.message)
        self.assertIsNone(self.format_document("fn f() u8 { 1 }\rfn g() u8 { 2 }\n").edits)

    def test_ignore_directive_gives_no_edits(self) -> None:
        self.assertEqual(self.format_document("fn  f() u8 { 1 }\n// fmt: ignore-file\n").edits, [])

    def test_range_touches_only_its_items(self) -> None:
        text = "fn a()   u8 { 1 }\n\nfn b()   u8 { 2 }\n\nfn c()   u8 { 3 }\n"
        lo = pos_to_offset(text, {"line": 2, "character": 3})
        out = self.format_range(text, lo, lo)
        self.assertEqual(apply_edits(text, out.edits), "fn a()   u8 { 1 }\n\nfn b() u8 { 2 }\n\nfn c()   u8 { 3 }\n")
        for e in out.edits:
            self.assertEqual(e["range"]["start"]["line"], 2)

    def test_range_in_an_import_run_keeps_every_import_once(self) -> None:
        text = "import zeta\n// about alpha\nimport alpha\nimport mid\n\nfn f()   u8 { 1 }\n"
        lo = pos_to_offset(text, {"line": 0, "character": 2})
        out = self.format_range(text, lo, lo)
        got = apply_edits(text, out.edits)
        self.assertEqual(got, "// about alpha\nimport alpha\nimport mid\nimport zeta\n\nfn f()   u8 { 1 }\n")
        for name in ("alpha", "mid", "zeta"):
            self.assertEqual(got.count("import " + name + "\n"), 1)

    def test_range_outside_items(self) -> None:
        text = "fn a() u8 { 1 }\n\n\n"
        self.assertEqual(self.format_range(text, len(text), len(text)).edits, [])


class ServerHookTests(unittest.TestCase):
    """Formatting bypasses the analysis: with a long debounce, formatting a
    changed document publishes no diagnostics for it."""

    def test_formatting_runs_no_analysis(self) -> None:
        c = LspClient()
        try:
            c.initialize(options={"diagnosticsDelayMs": 60000})
            uri = uri_for("hook.charmi")
            self.assertEqual(c.open(uri, UGLY), [])
            c.change(uri, 2, [{"text": UGLY + "fn h()   u8 { 3 }\n"}])
            edits = c.request("textDocument/formatting", {"textDocument": {"uri": uri}, "options": OPTIONS})
            self.assertEqual(apply_edits(UGLY + "fn h()   u8 { 3 }\n", edits), PRETTY + "fn h() u8 { 3 }\n")
            c.sync()
            published = [n for n in c.notifications if n.get("method") == "textDocument/publishDiagnostics"]
            self.assertEqual(published, [])  # the 60 s debounce has not fired and formatting analyzed nothing
        finally:
            c.close()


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
            self.assertEqual(resp["error"]["code"], REQUEST_CANCELLED)
        else:
            self.assertEqual(apply_edits(UGLY, resp["result"]), PRETTY)


if __name__ == "__main__":
    unittest.main()
