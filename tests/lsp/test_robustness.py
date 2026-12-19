"""Robustness and scaling regressions of the language server: malformed or
hostile input on the wire, very long lines and large files, deep nesting,
rename conflicts, and lifecycle edge cases.  Every test drives the server
(``charmi lsp``) through real ``Content-Length``-framed JSON-RPC, the
building blocks through the server too."""

from __future__ import annotations

import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.parse

from tests.lsp.lsp_client import ROOT, Doc, LspClient, ResponseError, find, frame, pos_to_offset, uri_for

# The reader's limits (compiler/src/lsp/jsonrpc.charmi).
MAX_HEADER_LINES = 64
MAX_HEADER_LINE = 8192
FAULT_ENV = "CHARMI_TEST_HOOKS"

INVALID_REQUEST = -32600
INVALID_PARAMS = -32602
PARSE_ERROR = -32700
REQUEST_FAILED = -32803


def raw_frame(body: bytes, headers: bytes | None = None) -> bytes:
    if headers is None:
        headers = b"Content-Length: " + str(len(body)).encode() + b"\r\n"
    return headers + b"\r\n" + body


def apply_edits(text: str, edits: list) -> str:
    spans = []
    for e in edits:
        r = e["range"]
        spans.append((pos_to_offset(text, r["start"]), pos_to_offset(text, r["end"]), e["newText"]))
    for s, t, new in sorted(spans, reverse=True):
        text = text[:s] + new + text[t:]
    return text


class ServerCase(unittest.TestCase):
    """A fresh server per test."""

    options: dict | None = None

    def setUp(self):
        self.c = LspClient()
        self.c.initialize(self.options)

    def tearDown(self):
        self.c.close()

    def assert_alive(self):
        with self.assertRaises(ResponseError) as cm:
            self.c.request("charmi/ping", {})
        self.assertEqual(cm.exception.code, -32601)

    def error_logs(self) -> list[str]:
        return [n["params"]["message"] for n in self.c.notifications
                if n.get("method") == "window/logMessage" and n["params"].get("type") == 1]


# ---------------------------------------------------------------------------
# Framing and message decoding


class FramingResyncTest(ServerCase):
    def test_malformed_header_line_drops_only_that_frame(self):
        """A header line without `:` after Content-Length: the frame (with
        its body) is consumed, every later request is answered."""
        body = json.dumps({"jsonrpc": "2.0", "id": 500, "method": "charmi/x"}).encode()
        bad = (b"Content-Length: " + str(len(body)).encode() + b"\r\nX-Bad-Header-Without-Colon\r\n")
        self.c.write_raw(raw_frame(body, bad))
        for i in range(5):
            with self.assertRaises(ResponseError) as cm:
                self.c.request("charmi/after", {})
            self.assertEqual(cm.exception.code, -32601, i)
        self.assertNotIn(500, self.c.responses)
        self.assertTrue(any("malformed header line" in m for m in self.error_logs()))

    def test_too_many_header_lines_drops_only_that_frame(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 501, "method": "charmi/x"}).encode()
        headers = b"Content-Length: " + str(len(body)).encode() + b"\r\n"
        headers += b"".join(b"X-Extra-%d: 1\r\n" % i for i in range(MAX_HEADER_LINES + 1))
        self.c.write_raw(raw_frame(body, headers))
        self.assert_alive()
        self.assert_alive()

    def test_too_short_content_length_resyncs_at_the_next_header(self):
        """The rest of a body whose Content-Length was too small runs into the
        next frame's header line: it is dropped and the next frame read."""
        body = json.dumps({"jsonrpc": "2.0", "id": 502, "method": "charmi/x"}).encode()
        self.c.write_raw(b"Content-Length: 10\r\n\r\n" + body + frame({"jsonrpc": "2.0", "id": 503,
                                                                         "method": "charmi/y"}))
        r = self.c.wait_response(503)
        self.assertEqual(r["error"]["code"], -32601)
        self.assert_alive()

    def test_overlong_header_line(self):
        self.c.write_raw(b"X-Junk: " + b"a" * (3 * MAX_HEADER_LINE) + b"\r\n\r\n")
        self.assert_alive()

    def test_null_body_is_an_invalid_request_not_eof(self):
        self.c.write_raw(raw_frame(b"null"))
        r = self.c.wait_response(None)
        self.assertEqual(r["error"]["code"], INVALID_REQUEST)
        self.assert_alive()
        self.assertIsNone(self.c.proc.poll())
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_deeply_nested_json(self):
        """Nesting beyond the JSON decoder's limit is a Parse Error; nesting
        within it is a nested batch (Invalid Request); the server survives."""
        self.c.write_raw(raw_frame(b"[" * 100000 + b"]" * 100000))
        self.assertEqual(self.c.wait_response(None)["error"]["code"], PARSE_ERROR)
        self.c.write_raw(raw_frame(b"[" * 5000 + b"]" * 5000))
        self.assertEqual(self.c.wait_response(None)["error"]["code"], INVALID_REQUEST)
        deep = b'{"a":' * 50000 + b"1" + b"}" * 50000
        self.c.write_raw(raw_frame(b'{"jsonrpc":"2.0","method":"textDocument/didOpen","params":'
                                   + deep + b"}"))
        self.assertEqual(self.c.wait_response(None)["error"]["code"], PARSE_ERROR)
        self.assert_alive()
        self.assertEqual(self.c.shutdown_and_exit(), 0)


class FramingUnitTest(ServerCase):
    """The reader's recovery (was a unit test of the Python MessageReader):
    bad blocks are consumed with their body and the next frame is read."""

    def req(self, i: int) -> bytes:
        return frame({"jsonrpc": "2.0", "id": i, "method": "charmi/ok"})

    def answered(self, i: int) -> None:
        self.assertEqual(self.c.wait_response(i)["error"]["code"], -32601, i)

    def test_bad_blocks_are_consumed_with_their_body(self):
        body = json.dumps({"jsonrpc": "2.0", "id": 600, "method": "charmi/skipped"}).encode()
        data = (b"Content-Length: " + str(len(body)).encode() + b"\r\nno colon\r\n\r\n" + body
                + self.req(601)
                + b"Content-Length: x\r\n\r\n" + self.req(602)
                + b"Content-Length: 3\r\n\r\n{x}" + self.req(603))
        self.c.write_raw(data)
        for i in (601, 602, 603):
            self.answered(i)
        self.assertEqual(self.c.wait_response(None)["error"]["code"], PARSE_ERROR)  # the `{x}`
        self.assertNotIn(600, self.c.responses)
        self.assertGreaterEqual(len(self.error_logs()), 2, self.error_logs())  # the two framing errors

    def test_garbage_before_content_length_resyncs(self):
        self.c.write_raw(b'tail of a body"}' + self.req(610) + b"garbage" + self.req(611))
        self.answered(610)
        self.answered(611)
        self.assert_alive()

    def test_null_and_recursion(self):
        self.c.write_raw(raw_frame(b"null") + raw_frame(b"[" * 50000 + b"]" * 50000) + self.req(620))
        self.assertEqual(self.c.wait_response(None)["error"]["code"], INVALID_REQUEST)
        self.assertEqual(self.c.wait_response(None)["error"]["code"], PARSE_ERROR)
        self.answered(620)


# ---------------------------------------------------------------------------
# Parameters and lifecycle


class HugeDelayTest(ServerCase):
    options = {"diagnosticsDelayMs": 1e13}

    def test_huge_diagnostics_delay_is_clamped(self):
        uri = uri_for("delay.charmi")
        self.c.open(uri, "pub fn main() i32 { 0 }\n")
        self.c.change(uri, 2, [{"text": "pub fn main() i32 { 1 }\n"}])
        # (used to abort: queue.get(timeout=1e10) overflows time_t.)  A request analyzes the stale
        # document at once, and its answer shows the server is alive.
        self.assertTrue(self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}))
        self.assertEqual(self.c.shutdown_and_exit(), 0)


class InfiniteDelayTest(ServerCase):
    options = {"diagnosticsDelayMs": float("inf")}  # sent as `Infinity`

    def test_non_finite_delay_is_ignored(self):
        uri = uri_for("inf.charmi")
        self.c.open(uri, "pub fn main() i32 { 0 }\n")
        self.c.change(uri, 2, [{"text": "pub fn main() i32 { nope }\n"}])
        diags = self.c.diagnostics_for(uri, 2)  # default 200 ms debounce; only a hang reaches the timeout
        self.assertEqual([d["code"] for d in diags], ["N0001"])
        self.assertEqual(self.c.shutdown_and_exit(), 0)


class ParamsTest(ServerCase):
    def test_malformed_positions_are_invalid_params(self):
        uri = uri_for("params.charmi")
        text = "pub fn main() i32 {\n    let x = 1\n    x\n}\n"
        self.c.open(uri, text)
        for pos in ({"line": None, "character": 1}, [2, 4], {"line": "2", "character": "4"},
                    {"line": -1, "character": 0}, {"line": 2.5, "character": 4}, {}):
            for method in ("textDocument/hover", "textDocument/definition", "textDocument/completion"):
                with self.assertRaises(ResponseError, msg=(method, pos)) as cm:
                    self.c.request(method, {"textDocument": {"uri": uri}, "position": pos})
                self.assertEqual(cm.exception.code, INVALID_PARAMS, (method, pos))
        # Huge but well-formed positions are clamped.
        self.c.request("textDocument/hover", {"textDocument": {"uri": uri},
                                              "position": {"line": 10 ** 30, "character": 10 ** 30}})
        with self.assertRaises(ResponseError) as cm:
            self.c.request("textDocument/rename", {**self.c.pos(uri, 2, 4), "newName": 5})
        self.assertEqual(cm.exception.code, INVALID_PARAMS)
        with self.assertRaises(ResponseError) as cm:
            self.c.request("textDocument/hover", {"textDocument": "not an object", "position": {}})
        self.assertEqual(cm.exception.code, INVALID_PARAMS)
        self.c.sync()
        self.assertEqual(self.error_logs(), [])  # no tracebacks for bad input

    def test_malformed_changes_are_ignored(self):
        uri = uri_for("changes.charmi")
        text = "pub fn main() i32 {\n    let x = 1\n    x\n}\n"
        self.c.open(uri, text)
        for ch in ({"range": {"start": None, "end": None}, "text": "zz"},
                   {"range": {"start": {"line": 0, "character": 0}}, "text": "// head\n"},
                   {"range": [0, 1], "text": "x"}, {"text": None}, "not-an-object"):
            self.c.change(uri, 2, [ch])
        self.c.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": 3},
                                                 "contentChanges": "not-an-array"})
        syms = self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}})
        self.assertEqual([s["name"] for s in syms], ["main"])
        hover = self.c.request("textDocument/hover", self.c.pos(uri, 2, 4))
        self.assertIn("x: i32", hover["contents"]["value"])  # text unchanged
        self.c.sync()
        self.assertEqual(self.error_logs(), [])

    def test_malformed_initialize_params(self):
        self.c.close()
        self.c = LspClient()
        r = self.c.request("initialize", {"processId": None, "capabilities": [1],
                                          "initializationOptions": "x", "clientInfo": 3, "rootUri": 4})
        self.assertIn("capabilities", r)
        self.assertEqual(self.c.shutdown_and_exit(), 0)


class ShutdownTest(ServerCase):
    options = {"diagnosticsDelayMs": 300}

    def test_no_analysis_or_notifications_after_shutdown(self):
        uri = uri_for("shut.charmi")
        self.c.open(uri, "pub fn main() i32 { 0 }\n")
        self.c.change(uri, 2, [{"text": "pub fn main() i32 { 1 + }\n"}])
        self.assertIsNone(self.c.request("shutdown"))
        before = len(self.c.notifications)
        self.c.notify("exit")
        self.assertEqual(self.c.wait_exit(), 0)
        # Whatever the server sent before it exited is in the pipe: read it to EOF (no quiet window).
        with self.assertRaises(EOFError):
            while True:
                self.c._pump(30)
        self.assertEqual(self.c.notifications[before:], [])


SAVE_DOC = "pub fn f{i}(a: i32) i32 {{\n    let b = a +% {i}\n    b\n}}\n"


class SaveTest(ServerCase):
    def publishes(self) -> list[str]:
        self.c.sync()
        out = [n["params"]["uri"] for n in self.c.notifications
               if n.get("method") == "textDocument/publishDiagnostics"]
        self.c.notifications.clear()
        return out

    def reanalyzed(self, importer: str) -> None:
        """Waits for the importer's publish, then checks that this was the only one (the server
        answers in order, so the sync has read everything sent before it)."""
        self.c.diagnostics_for(importer)
        self.assertEqual(self.publishes(), [])

    def test_save_reanalyzes_only_documents_that_read_files(self):
        plain = [uri_for(f"save{i}.charmi") for i in range(3)]
        for i, u in enumerate(plain):
            self.c.open(u, "".join(SAVE_DOC.format(i=i * 100 + k) for k in range(50)))
        importer = uri_for("importer.charmi")
        self.c.open(importer, "import save0\npub fn main() i32 { 0 }\n")
        self.c.sync()
        self.c.notifications.clear()
        # What VS Code sends for a save of save0 with a **/*.charmi watcher.
        self.c.notify("textDocument/didSave", {"textDocument": {"uri": plain[0]}})
        self.c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": plain[0], "type": 2}]})
        self.reanalyzed(importer)
        # A file that is not open changed on disk: only the importer again.
        self.c.notify("workspace/didChangeWatchedFiles",
                      {"changes": [{"uri": uri_for("closed.charmi"), "type": 2}]})
        self.reanalyzed(importer)
        # Saving the importer itself (unchanged) re-analyzes nothing: it is followed by a change that
        # does re-analyze the importer, and the importer is published once, for that change only.
        self.c.notify("textDocument/didSave", {"textDocument": {"uri": importer}})
        self.c.notify("textDocument/didSave", {"textDocument": {"uri": plain[0]}})
        self.c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": plain[0], "type": 2}]})
        self.reanalyzed(importer)
        self.assertEqual(self.c.shutdown_and_exit(), 0)


# ---------------------------------------------------------------------------
# Long lines, large files, deep nesting


ONE_LINE = "const K: i32 = 1 " + "".join(
    f"fn g{i}(a: i32) i32 {{ let b = a + K b * K }} " for i in range(3000)) + "\n"


class LongLineTest(unittest.TestCase):
    def test_hover_along_one_long_line(self):
        # Positions on one 800 KB line (a string literal with an astral
        # character in the middle).  The work bound (no whole-line scan per
        # position) is the `test` block of compiler/src/lsp/documents.charmi.
        text = 'const S = "' + "x" * 400000 + "😀" + "y" * 400000 + '" const K: i32 = 1\n'
        c = LspClient()
        try:
            c.initialize()
            d = Doc(c, "longline.charmi", text)
            for ch in range(0, 800010, 20000):
                c.request("textDocument/hover", c.pos(d.uri, 0, ch))
            k = text.index("K: i32")
            h = d.hover(k)
            self.assertIsNotNone(h)
            self.assertIn("K: i32", h[0])
            self.assertEqual(h[1], (k, k + 1))
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()

    def test_one_line_program_over_json_rpc(self):
        """134 KB on one line (Charmi is newline-insensitive): symbols,
        semantic tokens, highlights and rename used to take 10-50 s each."""
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("oneline.charmi")
            c.open(uri, ONE_LINE)
            k = {"textDocument": {"uri": uri}, "position": {"line": 0, "character": 6}}
            for method, params in (("textDocument/documentSymbol", {"textDocument": {"uri": uri}}),
                                   ("textDocument/semanticTokens/full", {"textDocument": {"uri": uri}}),
                                   ("textDocument/documentHighlight", k),
                                   ("textDocument/references", {**k, "context": {"includeDeclaration": True}}),
                                   ("textDocument/rename", {**k, "newName": "KK"})):
                t0 = c.server_cpu_time()
                r = c.request(method, params, timeout=60)
                self.assertLess(c.server_cpu_time() - t0, 3.0, method)
                self.assertTrue(r, method)
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


class RenameScalingTest(unittest.TestCase):
    def test_rename_is_linear_in_the_number_of_occurrences(self):
        text = "const K: i32 = 1\n" + "".join(
            f"fn h{i}(a: i32) i32 {{\n    let b = a + K\n    b * K\n}}\n" for i in range(6000))
        c = LspClient()
        try:
            c.initialize()
            d = Doc(c, "big.charmi", text)
            d.hover(text.index("K"))  # the index is built
            t0 = c.server_cpu_time()  # CPU time: robust on a loaded host
            edits = d.rename(text.index("K"), "KK")["changes"]
            self.assertLess(c.server_cpu_time() - t0, 2.0)  # was 6.4 s (quadratic)
            self.assertEqual(len(edits[d.uri]), 12001)
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


class DeepNestingTest(unittest.TestCase):
    def test_index_handles_operator_chains_the_compiler_accepts(self):
        # charmi's parser nests each fold one level and stops at 256 (I0102)
        # 200 terms are accepted; 2,000 are I0102, never I0001.
        n = 200
        text = ("const P = struct { a: i32, b: i32 }\n"
                "fn main() i32 {\n"
                "    let p = P { a: 1, b: 2 }\n"
                "    let ok = " + " and ".join(["true"] * n) + "\n"
                "    let after = p.a\n"
                "    if ok { after } else { p.b }\n"
                "}\n")
        c = LspClient()
        try:
            c.initialize()
            d = Doc(c, "chain.charmi", text)
            self.assertEqual([x["code"] for x in d.diagnostics], ["T0501"])  # main is not pub
            decl = text.index("after =")
            self.assertEqual(d.definition(text.index("after }")), [(d.uri, decl, decl + 5)])
            self.assertIn("let after: i32", d.hover(text.index("after }"))[0])
            fld = d.definition(text.index("p.a") + 2)
            self.assertEqual([text[x[1]:x[2]] for x in fld], ["a"])
            self.assertEqual(fld[0][1], text.index("a: i32"))
            # the local is visible there (completion offers it)
            probe = text.replace("if ok { after }", "if ok { aft }")
            p = Doc(c, "chain2.charmi", probe)
            self.assertIn("after", [i["label"] for i in p.completion(probe.index("aft }") + 3)])
            deep = text.replace(" and ".join(["true"] * n), " and ".join(["true"] * 2000))
            self.assertEqual([x["code"] for x in Doc(c, "chain3.charmi", deep).diagnostics], ["I0102"])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()

    def test_i0102_keeps_only_the_innermost_frames(self):
        """A RecursionError ~100000 frames deep is I0102 with a short note and
        a short log entry, quickly (formatting the whole traceback took
        ~12 s and 16 MB)."""
        c = LspClient(env={FAULT_ENV: "lsp-fault=resolve:recursion"})
        try:
            c.initialize()
            uri = uri_for("deep.charmi")
            t0 = c.server_cpu_time()
            diags = c.open(uri, "pub fn main() i32 { 0 }\n")
            self.assertLess(c.server_cpu_time() - t0, 10.0)
            self.assertEqual([d["code"] for d in diags], ["I0102"])
            self.assertLess(len(diags[0]["message"]), 10000)
            c.sync()
            logs = [n["params"]["message"] for n in c.notifications if n.get("method") == "window/logMessage"]
            # (the Python server logged its Python `RecursionError`; charmi's stack
            # exhaustion has no exception name, only the bounds below.)
            self.assertLess(max(len(m) for m in logs), 20000)
            self.assertLess(sum(len(line) for line in c.stderr_lines), 50000)
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


class UntakenTypingTest(ServerCase):
    """An untaken `comptime if` branch is
    name-resolved, so every prefix of one being typed -- unfinished
    expressions, a half-written `match`, a closure, a `quote`, a nested
    `comptime for` -- is analyzed without a crash (no I0001) or a hang, and
    the server answers hovers throughout."""

    FULL = """\
const P = struct { a: u8, b: u16 }
fn f(comptime T: type, x: u32) u32 {
    comptime if T.size > 100 {
        let y = match x { 0 => helper(x), n => n +% P.size }
        let c = fn |y| (k: u32) u32 { k +% y }
        let q = quote { $x + undefined_token }
        comptime for g in T.fields { let z: g.ty = 0 }
        c(y) +% missing
    } else { x }
}
pub fn main() i32 { f(u8, 1).truncate(i32) }
"""

    def test_every_prefix_of_an_untaken_branch(self):
        uri = uri_for("typing_untaken.charmi")
        start = self.FULL.index("comptime if")
        end = self.FULL.index("} else { x }")
        self.c.open(uri, self.FULL[:start])
        version = 1
        cut = start
        t0 = self.c.server_cpu_time()
        while cut <= end:
            version += 1
            text = self.FULL[:cut] + "\n}\npub fn main() i32 { f(u8, 1).truncate(i32) }\n"
            self.c.change(uri, version, [{"text": text}])
            diags = self.c.diagnostics_for(uri, version)
            self.assertNotIn("I0001", [d["code"] for d in diags], text)
            cut += 7
        version += 1
        self.c.change(uri, version, [{"text": self.FULL}])
        diags = self.c.diagnostics_for(uri, version)
        self.assertEqual(sorted(d["code"] for d in diags), ["N0001", "N0001"], diags)
        self.assertLess(self.c.server_cpu_time() - t0, 120.0)
        line, ch = find(self.FULL, "missing")
        self.assertIsNone(self.c.request("textDocument/hover", self.c.pos(uri, line, ch)))
        self.assert_alive()


# ---------------------------------------------------------------------------
# Rename safety


class RenameSafetyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.c = LspClient()
        cls.c.initialize()
        cls.n = 0

    @classmethod
    def tearDownClass(cls):
        cls.c.shutdown_and_exit()

    def rename(self, text: str, needle: str, delta: int, new_name: str):
        type(self).n += 1
        uri = uri_for(f"rename{self.n}.charmi")
        self.c.open(uri, text)
        line, ch = find(text, needle, 0, delta)
        r = self.c.request("textDocument/rename", {**self.c.pos(uri, line, ch), "newName": new_name})
        return apply_edits(text, r["changes"][uri])

    def refused(self, text: str, needle: str, delta: int, new_name: str, why: str):
        with self.assertRaises(ResponseError) as cm:
            self.rename(text, needle, delta, new_name)
        self.assertEqual(cm.exception.code, REQUEST_FAILED)
        self.assertIn(why, cm.exception.message)

    def test_capture_by_a_later_binding_is_refused(self):
        text = "pub fn main() i32 {\n    let a: i32 = 1\n    let b: i32 = 2\n    a + b\n}\n"
        self.refused(text, "let a", 4, "b", "would hide `a`")

    def test_capturing_an_outer_binding_is_refused(self):
        text = "pub fn main() i32 {\n    let b: i32 = 2\n    let a: i32 = 1\n    a + b\n}\n"
        self.refused(text, "let a", 4, "b", "would hide it")

    def test_shadowing_an_item_that_is_used_is_refused(self):
        text = "fn helper() i32 { 3 }\nfn f(x: i32) i32 { x + helper() }\npub fn main() i32 { f(1) }\n"
        self.refused(text, "x: i32", 0, "helper", "would hide it")
        self.refused(text, "helper()", 0, "x", "would hide `helper`")

    def test_duplicates_are_refused(self):
        self.refused("fn f(a: i32, b: i32) i32 { a }\n", "a: i32", 0, "b", "declared together")
        self.refused("fn g() i32 { 1 }\nfn h() i32 { 2 }\n", "fn g", 3, "h", "already exists")
        self.refused("const P = struct { x: i32, y: i32 }\n", "x: i32", 0, "y", "already has the field `y`")

    def test_meaning_preserving_renames_are_allowed(self):
        text = "pub fn main() i32 {\n    let a: i32 = 1\n    let u = a\n    let b: i32 = 2\n    u +% b\n}\n"
        new = self.rename(text, "let a", 4, "b")
        self.assertIn("let b: i32 = 1\n    let u = b\n    let b: i32 = 2", new)
        # A local may hide an item that is not used in its scope.
        text = "fn helper() i32 { 3 }\nfn f(x: i32) i32 { x }\npub fn main() i32 { f(helper()) }\n"
        self.assertIn("fn f(helper: i32) i32 { helper }", self.rename(text, "x: i32", 0, "helper"))
        # Renaming to the same name is a no-op edit.
        self.assertEqual(self.rename(text, "x: i32", 0, "x"), text)

    def test_extern_functions_and_main_are_not_renamed(self):
        text = ('extern "c" {\n    fn puts(s: *u8) i32\n}\n\n'
                'pub fn main() i32 {\n    unsafe { puts("hi".ptr) }\n    0\n}\n')
        uri = uri_for("extern_rename.charmi")
        self.c.open(uri, text)
        for needle, why in (("puts(s", "extern function"), ("puts(\"", "extern function"),
                            ("main", "entry point")):
            line, ch = find(text, needle, 0, 1)
            for method, extra in (("textDocument/prepareRename", {}), ("textDocument/rename", {"newName": "say"})):
                with self.assertRaises(ResponseError, msg=(needle, method)) as cm:
                    self.c.request(method, {**self.c.pos(uri, line, ch), **extra})
                self.assertEqual(cm.exception.code, REQUEST_FAILED)
                self.assertIn(why, cm.exception.message)
        self.refused("fn go() i32 { 0 }\n", "go", 0, "main", "entry point")


class ComptimeLoopTest(ServerCase):
    """An endless comptime loop in a document is an error at its keyword, not a hung server."""

    def test_infinite_comptime_loop_publishes_c0002_and_the_server_answers(self):
        text = ("const SPIN: u32 = {\n    while true { }\n    0\n}\n\n"
                "fn helper(n: u32) u32 { n }\n\npub fn main() i32 { 0 }\n")
        uri = uri_for("comptime_spin.charmi")
        diags = self.c.open(uri, text)
        self.assertEqual([d["code"] for d in diags], ["C0002"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 1)
        line, ch = find(text, "helper(n")
        r = self.c.request("textDocument/hover", self.c.pos(uri, line, ch))
        self.assertIn("fn helper(n: u32) u32", r["contents"]["value"])
        self.assert_alive()


class SemaErrorsSuppressBorrowTest(ServerCase):
    """When Step.Sema fails, the LSP sets sema_errors so RangeChecksAfterErrors suppresses spurious B0102."""

    def test_c0005_json_decode_tuple_linear_emits_no_b0102(self):
        with open(os.path.join(ROOT, "tests", "reject", "c0005_json_decode_tuple_linear.charmi"),
                  encoding="utf-8") as f:
            text = f.read()
        diags = self.c.open(uri_for("c0005_json_decode_tuple_linear.charmi"), text)
        self.assertEqual([d["code"] for d in diags], ["C0005"])



class EmbedRobustnessTest(ServerCase):
    """`@embed_file` of a FIFO (with no writer),
    a directory, an unreadable file and one over the size limit publishes
    C0201 / I0102 at the literal -- the server neither blocks nor crashes and
    keeps answering."""

    def setUp(self):
        super().setUp()
        self.tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-bad-"))

    def tearDown(self):
        for name in os.listdir(self.tmp):
            p = os.path.join(self.tmp, name)
            if not os.path.islink(p):
                os.chmod(p, 0o700)
        shutil.rmtree(self.tmp, ignore_errors=True)
        super().tearDown()

    def test_bad_files_neither_hang_nor_crash(self):
        lines = []
        expected = []
        if hasattr(os, "mkfifo"):
            os.mkfifo(os.path.join(self.tmp, "pipe"))
            lines.append('const A = @embed_file("pipe")')
            expected.append(("C0201", "not a regular file"))  # charmi's wording
        os.makedirs(os.path.join(self.tmp, "dir"))
        lines.append('const B = @embed_file("dir")')
        expected.append(("C0201", "directory"))
        if os.geteuid() != 0:
            with open(os.path.join(self.tmp, "secret.txt"), "w") as f:
                f.write("x")
            os.chmod(os.path.join(self.tmp, "secret.txt"), 0)
            lines.append('const C = @embed_file("secret.txt")')
            expected.append(("C0201", "permission denied"))
        with open(os.path.join(self.tmp, "huge.bin"), "wb") as f:
            f.truncate(4 * 1024 ** 3)  # one past EMBED_LIMIT (4 GiB - 1), sparse
        lines.append('const D = @embed_file("huge.bin")')
        expected.append(("I0102", "4294967296 bytes"))
        text = "\n".join(lines) + "\n\npub fn main() i32 { 0 }\n"
        path = os.path.join(self.tmp, "main.charmi")
        with open(path, "w") as f:
            f.write(text)
        uri = "file://" + urllib.parse.quote(path)
        diags = self.c.open(uri, text)
        got = [(d["code"], d["range"]["start"]["line"]) for d in diags]
        self.assertEqual(got, [(code, i) for i, (code, _) in enumerate(expected)], diags)
        for d, (_, word) in zip(diags, expected):
            self.assertIn(word, d["message"])
        # Typing re-analyzes; the server is still there and answers.
        self.c.change(uri, 2, [{"text": text + "\n"}])
        self.assertEqual(len(self.c.diagnostics_for(uri, 2)), len(expected))
        self.assert_alive()
        self.assertEqual(self.error_logs(), [])



class EmbedCacheTest(unittest.TestCase):
    """Re-analysis while typing does not read
    a large embedded file again; a change on disk does."""

    def test_large_file_is_read_once_while_typing(self):
        # (How often the file is read, the Python `FileCache.reads`, has no
        # protocol equivalent; what is observable: typing re-analyzes with
        # the cached contents, and a change on disk is read again.)
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-cache-"))
        c = LspClient()
        try:
            c.initialize()
            big = os.path.join(tmp, "big.bin")
            with open(big, "wb") as f:
                f.write(b"x" * (4 * 1024 * 1024))
            path = os.path.join(tmp, "main.charmi")
            text = 'const B = @embed_file("big.bin")\n\npub fn main() i32 { B.len.truncate(i32) }\n'
            uri = "file://" + urllib.parse.quote(path)
            self.assertEqual(c.open(uri, text), [])
            t0 = c.server_cpu_time()
            for i in range(1, 5):
                c.change(uri, i + 1, [{"text": text + "\n" * i}])
                self.assertEqual(c.diagnostics_for(uri, i + 1), [])
            self.assertLess(c.server_cpu_time() - t0, 10.0)
            h = c.request("textDocument/hover", c.pos(uri, 0, 6))
            self.assertIn("4194304", h["contents"]["value"])
            with open(big, "ab") as f:
                f.write(b"y")
            c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": "file://" + big, "type": 2}]})
            c.change(uri, 9, [{"text": text}])
            self.assertEqual(c.diagnostics_for(uri, 9), [])
            h = c.request("textDocument/hover", c.pos(uri, 0, 6))
            self.assertIn("4194305", h["contents"]["value"])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cached_file_that_became_unreadable_is_c0201(self):
        # Review 4d #4: the cache saves the reading, not the open:
        # after `chmod 000` the editor reports what `charmi check` does.
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-chmod-"))
        data = os.path.join(tmp, "t.txt")
        c = LspClient()
        try:
            c.initialize()
            with open(data, "w") as f:
                f.write("abc")
            path = os.path.join(tmp, "main.charmi")
            text = 'const T = @embed_file("t.txt")\n\npub fn main() i32 { T.len.truncate(i32) }\n'
            uri = "file://" + urllib.parse.quote(path)
            self.assertEqual(c.open(uri, text), [])
            os.chmod(data, 0)
            c.change(uri, 2, [{"text": text + "\n"}])
            diags = c.diagnostics_for(uri, 2)
            # The message is `charmi check`'s, with its label and note.
            self.assertEqual([(d["code"], d["message"].split("\n")[0]) for d in diags],
                             [("C0201", f"cannot embed `{data}`: permission denied")])
            os.chmod(data, 0o600)
            c.change(uri, 3, [{"text": text}])
            self.assertEqual(c.diagnostics_for(uri, 3), [])
            c.change(uri, 4, [{"text": text + "\n"}])
            self.assertEqual(c.diagnostics_for(uri, 4), [])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()
            os.chmod(data, 0o600)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_untitled_document_embeds_nothing(self):
        # Review 4d #3 / #15: an `untitled:` document has no
        # directory; the server's working directory is never used.
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-untitled-"))
        try:
            with open(os.path.join(tmp, "here.txt"), "w") as f:
                f.write("SECRET")
            c = LspClient(cwd=tmp)
            c.initialize()
            text = 'const D = @embed_file("here.txt")\n\npub fn main() i32 { D.len.truncate(i32) }\n'
            diags = c.open("untitled:Untitled-1", text)
            self.assertEqual([(d["code"], d["range"]["start"]) for d in diags],
                             [("C0201", {"line": 0, "character": 22})], diags)
            self.assertIn("`untitled:Untitled-1`: it is not saved to a file", diags[0]["message"])
            h = c.request("textDocument/hover", {"textDocument": {"uri": "untitled:Untitled-1"},
                                                 "position": {"line": 0, "character": 12}})
            self.assertIn("not embedded here", h["contents"]["value"])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
