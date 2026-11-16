// Child process of bundle.test.ts: a server that exits before answering
// `initialize` (like a Python import error: a traceback on stderr, exit 1).
// Run as a plain Bun script (not under `bun test`) because
// vscode-languageclient 9 leaves rejections unhandled on this path: it calls
// `void this.stop()` after a failed handshake, and the start promise it
// rejects is no longer the one start() returned. VS Code only logs those two,
// and so do we, while any other unhandled rejection fails the run.
// With CLOSE_STDIN=1 the server closes its stdin first, so every write to it
// fails with EPIPE while it is still running. Prints one JSON line: { errors, output, unexpected }.
import { plugin } from "bun";
import * as path from "node:path";
import { createVscodeMock, EventEmitter, fakeDocument, type MockState } from "./vscode-mock";

const ROOT = path.resolve(import.meta.dir, "..", "..");
const REPO = path.resolve(ROOT, "..", "..");
const crash = "echo 'error: charmc lsp failed to start' >&2; exit 1";
const script = `${process.env.CLOSE_STDIN ? "exec 0<&-; " : ""}sleep 0.3; ${crash}`;
const state: MockState = {
  settings: { "charmi.server.command": "/bin/sh", "charmi.server.args": ["-c", script], "charmi.server.cwd": REPO },
  folders: [REPO],
  documents: [fakeDocument(path.join(REPO, "x.charmi"), "fn main() i32 { 0 }\n")],
  output: [],
  errors: [],
  diagnostics: new Map(),
  commands: new Map(),
  configChanged: new EventEmitter(),
};
const vscode = createVscodeMock(state);
plugin({
  name: "vscode-mock",
  setup(build) {
    build.module("vscode", () => ({ exports: vscode, loader: "object" }));
  },
});
const unexpected: string[] = [];
process.on("unhandledRejection", (reason: unknown) => {
  const msg = reason instanceof Error ? reason.message : String(reason);
  if (/^Client is not running and can't be stopped/.test(msg)) return;
  if (/^Pending response rejected since connection got disposed/.test(msg)) return;
  unexpected.push(msg);
});
const ext = require(path.join(ROOT, "dist", "extension.js"));
await ext.activate({ subscriptions: [] });
// until the failure and the server stderr are both in the output (a hang is stopped by the caller's timeout)
const reported = (t: string) => state.output.some((l: string) => l.includes(t));
while (!(reported("failed to start: the server exited during startup") && reported("error: charmc lsp failed to start"))) {
  await new Promise((r) => setTimeout(r, 25));
}
await ext.deactivate();
console.log(JSON.stringify({ errors: state.errors, output: state.output, unexpected }));
