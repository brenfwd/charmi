"""Base-protocol tests: the server runs as a subprocess and is driven through
real ``Content-Length``-framed JSON-RPC over its stdin/stdout."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import time
import unittest

from tests.lsp.lsp_client import ROOT, LspClient, ResponseError, frame, uri_for

METHOD_NOT_FOUND = -32601
INVALID_REQUEST = -32600
PARSE_ERROR = -32700
SERVER_NOT_INITIALIZED = -32002
REQUEST_CANCELLED = -32800


class ProtocolTest(unittest.TestCase):
    def setUp(self):
        self.c = LspClient()

    def tearDown(self):
        self.c.close()

    def test_initialize_advertises_implemented_capabilities(self):
        result = self.c.initialize()
        caps = result["capabilities"]
        self.assertEqual(result["serverInfo"]["name"], "charmi0-lsp")
        # The server runs on charmi0, frozen at the seed tag (phase 8za).
        self.assertEqual(result["serverInfo"]["version"], "charmi0-seed-1")
        self.assertEqual(caps["positionEncoding"], "utf-16")
        sync = caps["textDocumentSync"]
        self.assertTrue(sync["openClose"])
        self.assertIn(sync["change"], (1, 2))  # full or incremental
        for key in ("hoverProvider", "definitionProvider", "referencesProvider",
                    "documentSymbolProvider", "documentHighlightProvider"):
            self.assertTrue(caps[key], key)
        self.assertEqual(caps["completionProvider"]["triggerCharacters"], ["."])
        self.assertTrue(caps["renameProvider"]["prepareProvider"])
        legend = caps["semanticTokensProvider"]["legend"]
        self.assertIn("struct", legend["tokenTypes"])
        self.assertIn("linear", legend["tokenModifiers"])
        self.assertTrue(caps["semanticTokensProvider"]["full"])
        # Formatting (phase 5.2, decisions D-313), but no on-type formatting.
        self.assertTrue(caps["documentFormattingProvider"])
        self.assertTrue(caps["documentRangeFormattingProvider"])
        # Nothing that is not implemented is advertised.
        # Signature help (phase 6a), triggered by `(` and `,`.
        self.assertEqual(caps["signatureHelpProvider"]["triggerCharacters"], ["(", ","])
        for key in ("codeActionProvider", "documentOnTypeFormattingProvider",
                    "workspaceSymbolProvider", "inlayHintProvider"):
            self.assertNotIn(key, caps)
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_request_before_initialize(self):
        with self.assertRaises(ResponseError) as cm:
            self.c.request("textDocument/hover", self.c.pos(uri_for("a.charmi"), 0, 0))
        self.assertEqual(cm.exception.code, SERVER_NOT_INITIALIZED)
        self.c.initialize()
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_unknown_request_and_notification(self):
        self.c.initialize()
        with self.assertRaises(ResponseError) as cm:
            self.c.request("charmi/noSuchMethod", {})
        self.assertEqual(cm.exception.code, METHOD_NOT_FOUND)
        # Unknown notifications (also `$/...` ones) are ignored, no response.
        self.c.notify("charmi/noSuchNotification", {"x": 1})
        self.c.notify("$/someExtension", {})
        self.c.notify("workspace/didChangeConfiguration", {"settings": {}})
        # The server is still alive and answers in order.
        with self.assertRaises(ResponseError) as cm:
            self.c.request("$/unknownRequest", {})
        self.assertEqual(cm.exception.code, METHOD_NOT_FOUND)
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_partial_reads(self):
        """A message split into tiny chunks (even inside the header) and
        several messages in one write are both framed correctly."""
        msg = {"jsonrpc": "2.0", "id": 1, "method": "initialize",
               "params": {"processId": None, "rootUri": None, "capabilities": {},
                          "initializationOptions": {"diagnosticsDelayMs": 0}}}
        data = frame(msg)
        for i in range(0, len(data), 7):
            self.c.write_raw(data[i:i + 7])
            time.sleep(0.005)
        r = self.c.wait_response(1)
        self.assertIn("capabilities", r["result"])
        # Two requests in one write; header names are case-insensitive and
        # an extra Content-Type header is accepted.
        body1 = json.dumps({"jsonrpc": "2.0", "id": 2, "method": "charmi/x"}).encode()
        body2 = json.dumps({"jsonrpc": "2.0", "id": 3, "method": "charmi/y"}).encode()
        blob = (b"content-length: " + str(len(body1)).encode() + b"\r\n"
                b"Content-Type: application/vscode-jsonrpc; charset=utf-8\r\n\r\n" + body1
                + b"Content-Length: " + str(len(body2)).encode() + b"\r\n\r\n" + body2)
        self.c.write_raw(blob)
        self.assertEqual(self.c.wait_response(2)["error"]["code"], METHOD_NOT_FOUND)
        self.assertEqual(self.c.wait_response(3)["error"]["code"], METHOD_NOT_FOUND)
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_utf8_body_length_in_bytes(self):
        self.c.initialize()
        uri = uri_for("bytes.charmi")
        # Multi-byte characters: Content-Length counts bytes, not characters.
        diags = self.c.open(uri, "// héllo wörld 😀 ünïcode\npub fn main() i32 { 0 }\n")
        self.assertEqual(diags, [])
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_invalid_json_gets_parse_error(self):
        self.c.initialize()
        bad = b"{not json"
        self.c.write_raw(b"Content-Length: " + str(len(bad)).encode() + b"\r\n\r\n" + bad)
        r = self.c.wait_response(None)
        self.assertEqual(r["error"]["code"], PARSE_ERROR)
        # Still serving.
        with self.assertRaises(ResponseError) as cm:
            self.c.request("charmi/afterParseError", {})
        self.assertEqual(cm.exception.code, METHOD_NOT_FOUND)
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_cancel_request(self):
        self.c.initialize()
        uri = uri_for("cancel.charmi")
        self.c.open(uri, "pub fn main() i32 { 0 }\n")
        # Send a request and its cancellation in a single write: the server
        # sees the cancel before it handles the request.
        req = {"jsonrpc": "2.0", "id": 99, "method": "textDocument/hover",
               "params": self.c.pos(uri, 0, 8)}
        cancel = {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 99}}
        self.c.write_raw(frame(req) + frame(cancel))
        r = self.c.wait_response(99)
        # Either cancelled, or (if it raced) answered normally -- but always answered.
        if "error" in r:
            self.assertEqual(r["error"]["code"], REQUEST_CANCELLED)
        # Cancelling an unknown/finished request is harmless.
        self.c.notify("$/cancelRequest", {"id": 12345})
        self.assertIsNotNone(self.c.request("textDocument/hover", self.c.pos(uri, 0, 8)))
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_cancel_queued_request_is_cancelled(self):
        self.c.initialize()
        uri = uri_for("cancel2.charmi")
        # A document whose first analysis takes a moment keeps the main loop
        # busy while the request + cancel arrive.
        body = "\n".join(f"fn f{i}(a: i32) i32 {{ let b = a +% {i}\n b }}" for i in range(800))
        self.c.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": "charmi", "version": 1, "text": body + "\npub fn main() i32 { 0 }\n"}})
        req = {"jsonrpc": "2.0", "id": 77, "method": "textDocument/documentSymbol",
               "params": {"textDocument": {"uri": uri}}}
        cancel = {"jsonrpc": "2.0", "method": "$/cancelRequest", "params": {"id": 77}}
        self.c.write_raw(frame(req) + frame(cancel))
        r = self.c.wait_response(77)
        self.assertIn("error", r)
        self.assertEqual(r["error"]["code"], REQUEST_CANCELLED)
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_requests_after_shutdown_are_rejected(self):
        self.c.initialize()
        self.assertIsNone(self.c.request("shutdown"))
        with self.assertRaises(ResponseError) as cm:
            self.c.request("textDocument/documentSymbol", {"textDocument": {"uri": uri_for("x.charmi")}})
        self.assertEqual(cm.exception.code, INVALID_REQUEST)
        self.c.notify("exit")
        self.assertEqual(self.c.wait_exit(), 0)

    def test_exit_without_shutdown_is_status_1(self):
        self.c.initialize()
        self.c.notify("exit")
        self.assertEqual(self.c.wait_exit(), 1)

    def test_stdin_eof_terminates(self):
        self.c.initialize()
        self.c.proc.stdin.close()
        self.assertEqual(self.c.wait_exit(), 1)

    def test_launcher_from_another_directory(self):
        """`python <repo>/charmi0/lsp/launch.py` works from any cwd."""
        self.c.close()
        launcher = os.path.join(ROOT, "charmi0", "lsp", "launch.py")
        self.c = LspClient(argv=[sys.executable, launcher, "--stdio"], cwd=tempfile.gettempdir())
        self.c.initialize()
        diags = self.c.open(uri_for("launch.charmi"), "pub fn main() i32 { nope }\n")
        self.assertEqual([d["code"] for d in diags], ["N001"])
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_exits_when_client_process_dies(self):
        self.c.close()
        parent = subprocess.Popen([sys.executable, "-c", "import time; time.sleep(60)"])
        try:
            self.c = LspClient(env={"CHARMI_LSP_PARENT_POLL": "0.1"})
            r = self.c.request("initialize", {"processId": parent.pid, "rootUri": None,
                                              "capabilities": {}})
            self.assertIn("capabilities", r)
            parent.kill()
            parent.wait(10)
            self.assertEqual(self.c.wait_exit(10), 1)
        finally:
            if parent.poll() is None:
                parent.kill()
                parent.wait(10)

    def test_version_flag(self):
        self.c.close()
        out = subprocess.run([sys.executable, "-m", "charmi0.lsp", "--version"], cwd=ROOT,
                             stdout=subprocess.PIPE, stderr=subprocess.PIPE, timeout=60)
        self.assertEqual(out.returncode, 0)
        self.assertIn(b"charmi0-lsp", out.stdout)

    def test_did_close_clears_diagnostics(self):
        self.c.initialize()
        uri = uri_for("close.charmi")
        diags = self.c.open(uri, "pub fn main() i32 { nope }\n")
        self.assertEqual([d["code"] for d in diags], ["N001"])
        self.c.notify("textDocument/didClose", {"textDocument": {"uri": uri}})
        self.assertEqual(self.c.diagnostics_for(uri), [])
        self.assertEqual(self.c.shutdown_and_exit(), 0)

    def test_charmc_only_file_gets_an_info_diagnostic(self):
        # A `// expect-compiler: charmc` file (phase 8za): one information
        # diagnostic on that line, and the file is still analysed (N001).
        self.c.initialize()
        uri = uri_for("only.charmi")
        diags = self.c.open(uri, "// expect-compiler: charmc\npub fn main() i32 { nope }\n")
        info = [d for d in diags if d.get("severity") == 3]
        self.assertEqual(len(info), 1, diags)
        self.assertIn("charmc-only file", info[0]["message"])
        self.assertIn("charmi0-seed-1", info[0]["message"])
        self.assertEqual(info[0]["range"]["start"]["line"], 0)
        self.assertIn("N001", [d.get("code") for d in diags])
        diags = self.c.open(uri_for("plain.charmi"), "pub fn main() i32 { 0 }\n")
        self.assertEqual(diags, [])
        self.assertEqual(self.c.shutdown_and_exit(), 0)


if __name__ == "__main__":
    unittest.main()
