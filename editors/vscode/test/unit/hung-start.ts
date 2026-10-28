// Child process of bundle.test.ts: a server that never answers `initialize`
// (uv waiting on a lock, a hung import). Restart, a settings change and
// deactivate must still work: the hung server is killed and replaced, and
// nothing waits for its handshake forever. Run as a plain Bun script for the
// same reason as startup-crash.ts (vscode-languageclient leaves two
// rejections unhandled when a server dies mid-handshake).
// Prints one JSON line: { activateMs, pidsAfterRestart, restartResolved, deactivateMs, alive, errors, output, unexpected }.
import { plugin } from "bun";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { createVscodeMock, EventEmitter, fakeDocument, type MockState } from "./vscode-mock";

const ROOT = path.resolve(import.meta.dir, "..", "..");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "charmi-vscode-hang-"));
const log = path.join(tmp, "server.log");
const state: MockState = {
  settings: {
    "charmi.server.command": process.execPath,
    "charmi.server.args": [path.join(import.meta.dir, "fake-server.ts")],
    "charmi.server.cwd": tmp,
    "charmi.server.env": { FAKE_LSP_LOG: log, FAKE_LSP_HANG: "1" },
  },
  folders: [tmp],
  documents: [fakeDocument(path.join(tmp, "a.charmi"), "pub fn main() i32 { 0 }\n")],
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
const sleep = (ms: number) => new Promise((r) => setTimeout(r, ms));
const pids = () =>
  (fs.existsSync(log) ? fs.readFileSync(log, "utf8") : "")
    .split("\n")
    .filter((l) => l.startsWith("pid "))
    .map((l) => Number(l.slice(4)));
const alive = (pid: number) => {
  try {
    process.kill(pid, 0);
    return true;
  } catch {
    return false;
  }
};
async function until(cond: () => boolean, ms: number): Promise<void> {
  const t0 = Date.now();
  while (!cond() && Date.now() - t0 < ms) await sleep(25);
}

const ext = require(path.join(ROOT, "dist", "extension.js"));
let t0 = Date.now();
await ext.activate({ subscriptions: [] });
const activateMs = Date.now() - t0;
await until(() => pids().length >= 1, 5000);
await sleep(300);
// The restart command and a settings change while the server hangs.
let restartResolved = false;
void state.commands.get("charmi.restartServer")!().then(() => (restartResolved = true));
state.configChanged.fire({ affectsConfiguration: (s: string) => s === "charmi.server" });
await until(() => pids().length >= 2 && restartResolved, 15000);
const pidsAfterRestart = pids().length;
t0 = Date.now();
await ext.deactivate();
const deactivateMs = Date.now() - t0;
await sleep(2500); // SIGTERM grace
const result = {
  activateMs,
  pidsAfterRestart,
  restartResolved,
  deactivateMs,
  alive: pids().filter(alive),
  errors: state.errors,
  output: state.output,
  unexpected,
};
for (const pid of pids()) if (alive(pid)) process.kill(pid, "SIGKILL");
fs.rmSync(tmp, { recursive: true, force: true });
console.log(JSON.stringify(result));
process.exit(0);
