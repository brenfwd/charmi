"""Staged and cancellable analysis in the language server (lane lsp-staged, BC6; D-2970..D-2974).

A request on a stale document waits for the front only (project, parse, resolve, sema and the symbol index); the
back (lowering and the CIR checkers) completes the diagnostics later, from the stored front.  Between two steps an
analysis stops for a newer edit of its document or for the cancellation of its request, and a background analysis
is put aside after its front while messages wait.  The tests count stages through the server's
``analysis: URI: STAGES -> OUTCOME`` trace lines, and make a message arrive while an analysis runs with the
``CHARMI_LSP_PAUSE_BEFORE`` hook (the server logs that it paused and waits for input): event order, never time.

    uv run python -m unittest tests.lsp.test_staged
"""

from __future__ import annotations

import os
import unittest

from tests.lsp.lsp_client import ROOT, LspClient, ResponseError, offset_to_pos, uri_for

PROGRAM = """\
const Point = struct {
    x: i32,
    y: i32,
}

fn sum(p: Point) i32 { p.x +% p.y }

pub fn main() void {
    let p = Point { x: 1, y: 2 }
    let _ = sum(p)
}
"""

FRONT = "project parse resolve sema"
BACK = "lower linearity borrow ranges callgraph"
REQUEST_CANCELLED = -32800


class StagedAnalysisTest(unittest.TestCase):
    def start(self, delay_ms: int, pause: str | None = None) -> None:
        env = {"CHARMI_LSP_PAUSE_BEFORE": pause} if pause else None
        self.c = LspClient(env=env)
        self.c.request("initialize", {
            "processId": os.getpid(), "rootUri": "file://" + ROOT, "capabilities": {},
            "initializationOptions": {"diagnosticsDelayMs": delay_ms}, "trace": "verbose"})
        self.c.notify("initialized", {})
        self.uri = uri_for("staged.charmi")

    def tearDown(self) -> None:
        self.c.shutdown_and_exit()

    def did_open(self, text: str = PROGRAM) -> None:
        self.c.notify("textDocument/didOpen", {"textDocument": {
            "uri": self.uri, "languageId": "charmi", "version": 1, "text": text}})

    def hover_async(self, text: str, needle: str) -> int:
        return self.c.request_async("textDocument/hover", {
            "textDocument": {"uri": self.uri}, "position": offset_to_pos(text, text.index(needle))})

    def wait_log(self, message: str) -> None:
        self.c.wait_notification("window/logMessage", lambda p: p.get("message") == message)

    def traces(self) -> list[str]:
        """The analysis trace lines so far, as `STAGES -> OUTCOME`, in order (taken out)."""
        self.c.sync()
        prefix = f"analysis: {self.uri}: "
        out, rest = [], []
        for n in self.c.notifications:
            m = (n.get("params") or {}).get("message", "") if n.get("method") == "window/logMessage" else ""
            (out if m.startswith(prefix) else rest).append(m[len(prefix):] if m.startswith(prefix) else n)
        self.c.notifications[:] = rest
        return out

    def test_request_answered_after_the_front(self):
        # A long debounce: only the request starts an analysis of the edited text.
        self.start(60000)
        self.did_open()
        self.c.diagnostics_for(self.uri, 1)
        self.assertEqual(self.traces(), [f"{FRONT} {BACK} -> published"])
        edited = PROGRAM.replace("y: 2", "y: 3")
        self.c.change(self.uri, 2, [{"text": edited}])
        r = self.c.wait_response(self.hover_async(edited, "sum(p)"))
        self.assertIn("fn sum", r["result"]["contents"]["value"])
        # The hover waited for the front only; the back continues from the stored front once the server is idle,
        # whatever the debounce (the text is analyzed already): no second front.
        self.c.diagnostics_for(self.uri, 2)
        self.assertEqual(self.traces(), [f"{FRONT} -> front", f"{BACK} -> published"])

    def test_background_analysis_yields_to_a_request(self):
        self.start(0, pause="lower")
        self.did_open()
        self.wait_log("analysis paused before lower")
        # Sent while the analysis is between sema and lowering: answered from the front.
        r = self.c.wait_response(self.hover_async(PROGRAM, "sum(p)"))
        self.assertIn("fn sum", r["result"]["contents"]["value"])
        self.c.diagnostics_for(self.uri, 1)
        self.assertEqual(self.traces(), [f"{FRONT} -> yielded", f"{BACK} -> published"])

    def test_newer_edit_stops_the_front(self):
        self.start(0, pause="sema")
        self.did_open()
        self.wait_log("analysis paused before sema")
        self.c.change(self.uri, 2, [{"text": PROGRAM.replace("y: 2", "y: 3")}])
        self.c.diagnostics_for(self.uri, 2)
        self.assertEqual(self.traces(), ["project parse resolve -> stopped: newer edit", f"{FRONT} {BACK} -> published"])
        # Version 1 was never published.
        self.assertFalse(any(n.get("method") == "textDocument/publishDiagnostics" for n in self.c.notifications))

    def test_cancel_request_stops_its_analysis(self):
        self.start(60000, pause="sema@request")
        self.did_open()
        self.c.diagnostics_for(self.uri, 1)
        edited = PROGRAM.replace("y: 2", "y: 3")
        self.c.change(self.uri, 2, [{"text": edited}])
        hid = self.hover_async(edited, "sum(p)")
        self.wait_log("analysis paused before sema")
        self.c.notify("$/cancelRequest", {"id": hid})
        r = self.c.wait_response(hid)
        self.assertEqual(r["error"]["code"], REQUEST_CANCELLED)
        # The next request analyzes again and is answered.
        r2 = self.c.wait_response(self.hover_async(edited, "sum(p)"))
        self.assertIn("fn sum", r2["result"]["contents"]["value"])
        self.c.diagnostics_for(self.uri, 2)
        self.assertEqual(self.traces(), [
            f"{FRONT} {BACK} -> published", "project parse resolve -> stopped: request cancelled", f"{FRONT} -> front",
            f"{BACK} -> published"])

    def test_code_action_waits_for_the_whole_pipeline(self):
        self.start(60000)
        self.did_open()
        self.c.diagnostics_for(self.uri, 1)
        self.traces()
        edited = PROGRAM.replace("y: 2", "y: 3")
        self.c.change(self.uri, 2, [{"text": edited}])
        pos = offset_to_pos(edited, edited.index("let p"))
        try:
            self.c.request("textDocument/codeAction", {
                "textDocument": {"uri": self.uri}, "range": {"start": pos, "end": pos}, "context": {"diagnostics": []}})
        except ResponseError as e:  # pragma: no cover - the trace below is the point
            self.fail(str(e))
        self.assertEqual(self.traces()[0], f"{FRONT} {BACK} -> published")


if __name__ == "__main__":
    unittest.main()
