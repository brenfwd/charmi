"""Robustness and scaling regressions of the language server: malformed or
hostile input on the wire, very long lines and large files, deep nesting,
rename conflicts, and lifecycle edge cases.  The subprocess tests drive the
server through real ``Content-Length``-framed JSON-RPC; the others run the
building blocks in-process."""

from __future__ import annotations

import io
import json
import os
import shutil
import tempfile
import time
import unittest
import urllib.parse

from charmi0.lsp import analysis, features, index
from charmi0.lsp import jsonrpc as J
from charmi0.lsp.documents import LineIndex
from tests.lsp.lsp_client import LspClient, ResponseError, find, frame, uri_for

INVALID_REQUEST = -32600
INVALID_PARAMS = -32602
PARSE_ERROR = -32700
REQUEST_FAILED = -32803


def raw_frame(body: bytes, headers: bytes | None = None) -> bytes:
    if headers is None:
        headers = b"Content-Length: " + str(len(body)).encode() + b"\r\n"
    return headers + b"\r\n" + body


def apply_edits(text: str, edits: list) -> str:
    li = LineIndex(text)
    spans = []
    for e in edits:
        r = e["range"]
        s = li.offset_at(r["start"]["line"], r["start"]["character"])
        t = li.offset_at(r["end"]["line"], r["end"]["character"])
        spans.append((s, t, e["newText"]))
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
        headers += b"".join(b"X-Extra-%d: 1\r\n" % i for i in range(J.MAX_HEADER_LINES + 1))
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
        self.c.write_raw(b"X-Junk: " + b"a" * (3 * J.MAX_HEADER_LINE) + b"\r\n\r\n")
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


class FramingUnitTest(unittest.TestCase):
    def read_all(self, data: bytes) -> list:
        r = J.MessageReader(io.BufferedReader(io.BytesIO(data)))
        out = []
        while True:
            try:
                m = r.read()
            except J.FramingError as exc:
                out.append(("framing", str(exc)))
                continue
            except J.ParseError as exc:
                out.append(("parse", str(exc)))
                continue
            if m is None:
                return out
            out.append(m)

    def test_bad_blocks_are_consumed_with_their_body(self):
        good = J.encode_message({"ok": 1})
        body = b'{"skipped": true}'
        data = (b"Content-Length: " + str(len(body)).encode() + b"\r\nno colon\r\n\r\n" + body
                + good
                + b"Content-Length: x\r\n\r\n" + good
                + b"Content-Length: 3\r\n\r\n{x}" + good)
        got = self.read_all(data)
        self.assertEqual([g if isinstance(g, dict) else g[0] for g in got],
                         ["framing", {"ok": 1}, "framing", {"ok": 1}, "parse", {"ok": 1}])

    def test_garbage_before_content_length_resyncs(self):
        good = J.encode_message({"ok": 2})
        got = self.read_all(b'tail of a body"}' + good + b"garbage" + good)
        self.assertEqual(got[0][0], "framing")
        self.assertEqual(got[1], {"ok": 2})
        self.assertEqual(got[2][0], "framing")
        self.assertEqual(got[3], {"ok": 2})

    def test_null_and_recursion(self):
        got = self.read_all(raw_frame(b"null") + raw_frame(b"[" * 50000 + b"]" * 50000)
                            + J.encode_message([1]))
        self.assertIs(got[0], J.NULL_BODY)
        self.assertEqual(got[1][0], "parse")
        self.assertEqual(got[2], [1])


# ---------------------------------------------------------------------------
# Parameters and lifecycle


class HugeDelayTest(ServerCase):
    options = {"diagnosticsDelayMs": 1e13}

    def test_huge_diagnostics_delay_is_clamped(self):
        uri = uri_for("delay.charmi")
        self.c.open(uri, "pub fn main() i32 { 0 }\n")
        self.c.change(uri, 2, [{"text": "pub fn main() i32 { 1 }\n"}])
        time.sleep(0.5)
        self.assert_alive()  # used to abort: queue.get(timeout=1e10) overflows time_t
        # A request analyzes the stale document at once.
        self.assertTrue(self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri}}))
        self.assertEqual(self.c.shutdown_and_exit(), 0)


class InfiniteDelayTest(ServerCase):
    options = {"diagnosticsDelayMs": float("inf")}  # sent as `Infinity`

    def test_non_finite_delay_is_ignored(self):
        uri = uri_for("inf.charmi")
        self.c.open(uri, "pub fn main() i32 { 0 }\n")
        self.c.change(uri, 2, [{"text": "pub fn main() i32 { nope }\n"}])
        diags = self.c.diagnostics_for(uri, 2, timeout=10)  # default 200 ms debounce
        self.assertEqual([d["code"] for d in diags], ["N001"])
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
        self.c.drain(0.2)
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
        self.c.drain(0.2)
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
        self.c.drain(0.8)
        self.assertEqual(self.c.notifications[before:], [])
        self.c.notify("exit")
        self.assertEqual(self.c.wait_exit(), 0)


SAVE_DOC = "pub fn f{i}(a: i32) i32 {{\n    let b = a +% {i}\n    b\n}}\n"


class SaveTest(ServerCase):
    def publishes(self) -> list[str]:
        self.c.drain(0.5)
        out = [n["params"]["uri"] for n in self.c.notifications
               if n.get("method") == "textDocument/publishDiagnostics"]
        self.c.notifications.clear()
        return out

    def test_save_reanalyzes_only_documents_that_read_files(self):
        plain = [uri_for(f"save{i}.charmi") for i in range(3)]
        for i, u in enumerate(plain):
            self.c.open(u, "".join(SAVE_DOC.format(i=i * 100 + k) for k in range(50)))
        importer = uri_for("importer.charmi")
        self.c.open(importer, "import save0\npub fn main() i32 { 0 }\n")
        self.publishes()
        # What VS Code sends for a save of save0 with a **/*.charmi watcher.
        self.c.notify("textDocument/didSave", {"textDocument": {"uri": plain[0]}})
        self.c.notify("workspace/didChangeWatchedFiles", {"changes": [{"uri": plain[0], "type": 2}]})
        self.assertEqual(self.publishes(), [importer])
        # A file that is not open changed on disk: only the importer again.
        self.c.notify("workspace/didChangeWatchedFiles",
                      {"changes": [{"uri": uri_for("closed.charmi"), "type": 2}]})
        self.assertEqual(self.publishes(), [importer])
        # Saving the importer itself (unchanged) re-analyzes nothing.
        self.c.notify("textDocument/didSave", {"textDocument": {"uri": importer}})
        self.assertEqual(self.publishes(), [])
        self.assertEqual(self.c.shutdown_and_exit(), 0)


# ---------------------------------------------------------------------------
# Long lines, large files, deep nesting


ONE_LINE = "const K: i32 = 1 " + "".join(
    f"fn g{i}(a: i32) i32 {{ let b = a + K b * K }} " for i in range(3000)) + "\n"


class LongLineTest(unittest.TestCase):
    def test_line_index_is_not_quadratic_in_line_length(self):
        text = "x" * 400000 + "😀" + "y" * 400000
        li = LineIndex(text)
        t0 = time.process_time()  # CPU time: robust on a loaded host
        for off in range(0, len(text), 40):
            p = li.position_at(off)
            self.assertEqual(li.offset_at(p["line"], p["character"]), off)
        self.assertLess(time.process_time() - t0, 2.0)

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
        a = analysis.analyze("big.charmi", text)
        idx = index.build_index(a)
        li = LineIndex(text)
        t0 = time.process_time()  # CPU time: robust on a loaded host
        edits = features.rename(idx, li, "file:///big.charmi", text.index("K"), "KK")["changes"]
        self.assertLess(time.process_time() - t0, 2.0)  # was 6.4 s (quadratic)
        self.assertEqual(len(edits["file:///big.charmi"]), 12001)


class DeepNestingTest(unittest.TestCase):
    def test_index_handles_operator_chains_the_compiler_accepts(self):
        n = 2000
        text = ("const P = struct { a: i32, b: i32 }\n"
                "fn main() i32 {\n"
                "    let p = P { a: 1, b: 2 }\n"
                "    let ok = " + " and ".join(["true"] * n) + "\n"
                "    let after = p.a\n"
                "    if ok { after } else { p.b }\n"
                "}\n")
        a = analysis.analyze("chain.charmi", text)
        self.assertEqual([d.code for d in a.diagnostics], ["T013"])  # main is not pub
        idx = index.build_index(a)
        self.assertEqual(idx.errors, [])
        use = idx.occurrence_at(text.index("after }"))
        self.assertEqual((use.defn.kind, use.defn.name), ("let", "after"))
        fld = idx.occurrence_at(text.index("p.a") + 2)
        self.assertEqual((fld.defn.kind, fld.defn.name), ("field", "a"))
        self.assertIn("after", [d.name for d in idx.visible_locals(text.index("after }"))])

    def test_d003_keeps_only_the_innermost_frames(self):
        """A RecursionError ~100000 frames deep is D003 with a short note and
        a short log entry, quickly (formatting the whole traceback took
        ~12 s and 16 MB)."""
        c = LspClient(env={analysis.FAULT_ENV: "resolve:recursion"})
        try:
            c.initialize()
            uri = uri_for("deep.charmi")
            t0 = c.server_cpu_time()
            diags = c.open(uri, "pub fn main() i32 { 0 }\n")
            self.assertLess(c.server_cpu_time() - t0, 10.0)
            self.assertEqual([d["code"] for d in diags], ["D003"])
            self.assertLess(len(diags[0]["message"]), 10000)
            c.drain(0.3)
            logs = [n["params"]["message"] for n in c.notifications if n.get("method") == "window/logMessage"]
            self.assertTrue(any("RecursionError" in m for m in logs))
            self.assertLess(max(len(m) for m in logs), 20000)
            self.assertLess(sum(len(line) for line in c.stderr_lines), 50000)
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            c.close()


class UntakenTypingTest(ServerCase):
    """Phase 4i (decisions D-208): an untaken `comptime if` branch is
    name-resolved, so every prefix of one being typed -- unfinished
    expressions, a half-written `match`, a closure, a `quote`, a nested
    `comptime for` -- is analyzed without a crash (no I001) or a hang, and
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
            self.assertNotIn("I001", [d["code"] for d in diags], text)
            cut += 7
        version += 1
        self.c.change(uri, version, [{"text": self.FULL}])
        diags = self.c.diagnostics_for(uri, version)
        self.assertEqual(sorted(d["code"] for d in diags), ["N001", "N001"], diags)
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
    """Phase 4a (decisions D-141): an endless comptime loop in a document is
    a C002 at its keyword after the eval quota, not a hung server."""

    def test_infinite_comptime_loop_publishes_c002_and_the_server_answers(self):
        text = ("const SPIN: u32 = {\n    while true { }\n    0\n}\n\n"
                "fn helper(n: u32) u32 { n }\n\npub fn main() i32 { 0 }\n")
        uri = uri_for("comptime_spin.charmi")
        diags = self.c.open(uri, text)
        self.assertEqual([d["code"] for d in diags], ["C002"])
        self.assertEqual(diags[0]["range"]["start"]["line"], 1)
        line, ch = find(text, "helper(n")
        r = self.c.request("textDocument/hover", self.c.pos(uri, line, ch))
        self.assertIn("fn helper(n: u32) u32", r["contents"]["value"])
        self.assert_alive()



class EmbedRobustnessTest(ServerCase):
    """Phase 4d (decisions D-167): `@embed_file` of a FIFO (with no writer),
    a directory, an unreadable file and one over the size limit publishes
    C004 / D003 at the literal -- the server neither blocks nor crashes and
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
            expected.append(("C004", "FIFO"))
        os.makedirs(os.path.join(self.tmp, "dir"))
        lines.append('const B = @embed_file("dir")')
        expected.append(("C004", "directory"))
        if os.geteuid() != 0:
            with open(os.path.join(self.tmp, "secret.txt"), "w") as f:
                f.write("x")
            os.chmod(os.path.join(self.tmp, "secret.txt"), 0)
            lines.append('const C = @embed_file("secret.txt")')
            expected.append(("C004", "permission denied"))
        with open(os.path.join(self.tmp, "huge.bin"), "wb") as f:
            f.truncate(16 * 1024 * 1024 + 1)
        lines.append('const D = @embed_file("huge.bin")')
        expected.append(("D003", "16 MiB"))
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
    """Phase 4d (decisions D-167): re-analysis while typing does not read
    a large embedded file again; a change on disk does."""

    def test_large_file_is_read_once_while_typing(self):
        from charmi0 import embed
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-cache-"))
        try:
            with open(os.path.join(tmp, "big.bin"), "wb") as f:
                f.write(b"x" * (4 * 1024 * 1024))
            path = os.path.join(tmp, "main.charmi")
            text = 'const B = @embed_file("big.bin")\n\npub fn main() i32 { B.len.truncate(i32) }\n'
            cache = analysis.new_file_cache()
            self.assertIsInstance(cache, embed.FileCache)
            for i in range(5):
                a = analysis.analyze(path, text + "\n" * i, i, None, cache)
                self.assertEqual(a.diagnostics, [])
                self.assertEqual(a.embedded, [os.path.join(tmp, "big.bin")])
            self.assertEqual(cache.reads, 1)
            with open(os.path.join(tmp, "big.bin"), "ab") as f:
                f.write(b"y")
            analysis.analyze(path, text, 9, None, cache)
            self.assertEqual(cache.reads, 2)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_cached_file_that_became_unreadable_is_c004(self):
        # Review 4d #4 (D-169): the cache saves the reading, not the open:
        # after `chmod 000` the editor reports what `charmi0 check` does.
        if os.geteuid() == 0:
            self.skipTest("root reads any file")
        tmp = os.path.realpath(tempfile.mkdtemp(prefix="charmi-lsp-embed-chmod-"))
        data = os.path.join(tmp, "t.txt")
        try:
            with open(data, "w") as f:
                f.write("abc")
            path = os.path.join(tmp, "main.charmi")
            text = 'const T = @embed_file("t.txt")\n\npub fn main() i32 { T.len.truncate(i32) }\n'
            cache = analysis.new_file_cache()
            self.assertEqual(analysis.analyze(path, text, 1, None, cache).diagnostics, [])
            self.assertEqual(cache.reads, 1)
            os.chmod(data, 0)
            a = analysis.analyze(path, text, 2, None, cache)
            self.assertEqual([(d.code, d.message) for d in a.diagnostics],
                             [("C004", f"cannot embed `{data}`: permission denied")])
            os.chmod(data, 0o600)
            self.assertEqual(analysis.analyze(path, text, 3, None, cache).diagnostics, [])
            # `chmod` changed `st_ctime_ns`: read again, once, then cached.
            self.assertEqual(cache.reads, 2)
            self.assertEqual(analysis.analyze(path, text, 4, None, cache).diagnostics, [])
            self.assertEqual(cache.reads, 2)
        finally:
            os.chmod(data, 0o600)
            shutil.rmtree(tmp, ignore_errors=True)

    def test_untitled_document_embeds_nothing(self):
        # Review 4d #3 / #15 (D-169): an `untitled:` document has no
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
                             [("C004", {"line": 0, "character": 22})], diags)
            self.assertIn("`untitled:Untitled-1`: it is not saved to a file", diags[0]["message"])
            h = c.request("textDocument/hover", {"textDocument": {"uri": "untitled:Untitled-1"},
                                                 "position": {"line": 0, "character": 12}})
            self.assertIn("not embedded here", h["contents"]["value"])
            self.assertEqual(c.shutdown_and_exit(), 0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
