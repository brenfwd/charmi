// Smoke test of the bundled client (dist/extension.js, built by `bun run build`)
// with a mocked `vscode` module (vscode-mock.ts):
//  * against test/unit/fake-server.ts: activation starts the server over stdio,
//    diagnostics are published into VS Code's diagnostic collection, the
//    restart command and a settings change restart it, deactivation sends
//    shutdown + exit, a missing executable is reported to the user, and the
//    default settings with no charmc to be found spawn nothing;
//  * in child processes: a server that exits during startup (startup-crash.ts)
//    and one that never answers initialize (hung-start.ts);
//  * against the real `charmc lsp` with the default settings (charmc found in
//    the checkout's builds, D-1458), if one is built and
//    CHARMI_VSCODE_SKIP_REAL_SERVER is unset.
import { afterAll, beforeAll, describe, expect, mock, spyOn, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { spawnSync } from "node:child_process";
import { checkoutCharmc } from "../../src/config";
import { CancellationTokenSource, createVscodeMock, EventEmitter, fakeDocument, type MockState, waitUntil } from "./vscode-mock";

const ROOT = path.resolve(import.meta.dir, "..", "..");
const REPO = path.resolve(ROOT, "..", "..");
const BUNDLE = path.join(ROOT, "dist", "extension.js");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "charmi-vscode-bundle-"));
const serverLog = path.join(tmp, "server.log");

const state: MockState = {
  settings: {},
  folders: [REPO],
  documents: [],
  output: [],
  errors: [],
  diagnostics: new Map(),
  commands: new Map(),
  configChanged: new EventEmitter(),
};
mock.module("vscode", () => createVscodeMock(state));

/** Synchronizes on the mock's events (no fs.watch needed for `state`-only conditions). */
const waitFor = (_what: string, cond: () => boolean, _ms?: number): Promise<void> => waitUntil(state, cond);
/** Synchronizes on both mock events and writes to the fake server's log directory. */
const waitForLog = (_what: string, cond: () => boolean, _ms?: number): Promise<void> => waitUntil(state, cond, tmp);

// A server's "exit" event can reach the client after the connection close it
// reacts to (the stdout pipe's EOF and the child's reaping are separate
// events, further apart under load), so a test that stops or crashes servers
// waits for their "server process N exited" lines before the next test resets
// the output; otherwise they land in that test's output.
const exitedLines = () => state.output.filter((l) => /server process \d+ exited/.test(l)).length;

const methods = () => (fs.existsSync(serverLog) ? fs.readFileSync(serverLog, "utf8").split("\n").filter((l) => l) : []);
const count = (m: string) => methods().filter((x) => x === m).length;

let ext: { activate(ctx: unknown): Promise<void>; deactivate(): Promise<void> };
// The extension's directory: dist/server is filled in by the bundled-server test (D-2110).
const extDir = path.join(tmp, "ext");
const globalState = new Map<string, unknown>();
const context = {
  subscriptions: [] as { dispose(): unknown }[],
  extensionPath: extDir,
  globalState: { get: (k: string, d?: unknown) => globalState.get(k) ?? d, update: async (k: string, v: unknown) => void globalState.set(k, v) },
};

beforeAll(() => {
  if (!fs.existsSync(BUNDLE)) throw new Error(`${BUNDLE} is missing: run \`bun run build\` first`);
  ext = require(BUNDLE);
});
afterAll(() => fs.rmSync(tmp, { recursive: true, force: true }));

/**
 * Makes `proj` the home directory with nothing on PATH, so no installed charmi (~/.local/bin) is found; returns the
 * undo. os.homedir() is replaced too: Bun's does not follow a changed $HOME.
 */
function homeAt(proj: string): () => void {
  const saved = { PATH: process.env.PATH, HOME: process.env.HOME };
  process.env.PATH = "";
  process.env.HOME = proj;
  const homedir = spyOn(require("node:os") as typeof os, "homedir").mockReturnValue(proj); // the object dist/extension.js uses
  return () => {
    process.env.PATH = saved.PATH;
    process.env.HOME = saved.HOME;
    homedir.mockRestore();
  };
}

function resetState(settings: Record<string, unknown>, documents = state.documents): void {
  state.settings = settings;
  state.documents = documents;
  state.output.length = 0;
  state.errors.length = 0;
  state.diagnostics.clear();
}

describe("bundled client with a fake server", () => {
  const docPath = path.join(tmp, "a.charmi");
  const fakeSettings = {
    "charmi.server.command": process.execPath, // bun
    "charmi.server.args": [path.join(import.meta.dir, "fake-server.ts")],
    "charmi.server.cwd": "${workspaceFolder}",
    "charmi.server.env": { FAKE_LSP_LOG: serverLog },
  };

  test("activate: registers commands, starts the server, receives diagnostics", async () => {
    resetState(fakeSettings, [fakeDocument(docPath, "fn main() i32 { 0 }\n"), fakeDocument(path.join(tmp, "x.py"), "", "python")]);
    await ext.activate(context);
    expect([...state.commands.keys()].sort()).toEqual([
      "charmi.audit",
      "charmi.needsNativeCharmi",
      "charmi.restartServer",
      "charmi.runBench",
      "charmi.runTest",
      "charmi.runTests",
      "charmi.showServerOutput",
    ]);
    await waitFor("diagnostics", () => state.diagnostics.size > 0);
    const diags = state.diagnostics.get(fakeDocument(docPath, "").uri.toString())!;
    expect(diags.length).toBe(1);
    expect(diags[0].message).toBe("fake diagnostic");
    expect(diags[0].range.start.character).toBe(3);
    expect(methods().filter((m) => !m.startsWith("client-")).slice(0, 3)).toEqual([
      "initialize",
      "initialized",
      "textDocument/didOpen",
    ]);
    expect(count("textDocument/didOpen")).toBe(1); // the python document is not sent
    expect(state.output.some((l) => l.includes("starting: ") && l.includes("fake-server.ts"))).toBe(true);
  });

  test("formatting is advertised and forwarded to the server (phase 5.2)", async () => {
    expect(methods()).toContain("client-formatting yes");
    await waitFor("format provider", () => (state.formatProviders ?? []).length > 0);
    const provider = state.formatProviders![state.formatProviders!.length - 1];
    const src = new CancellationTokenSource();
    const edits = await provider.provideDocumentFormattingEdits(
      fakeDocument(docPath, "fn main() i32 { 0 }\n"),
      { tabSize: 4, insertSpaces: true },
      src.token,
    );
    expect(count("textDocument/formatting")).toBe(1);
    expect(edits.length).toBe(1);
    expect(edits[0].args[1]).toBe("formatted\n");
    expect((state.rangeFormatProviders ?? []).length).toBeGreaterThan(0);
  });

  test("the test lenses' commands run `charmc test` in one terminal (phase 5a)", async () => {
    await waitFor("codeLens provider", () => (state.codeLensProviders ?? []).length > 0);
    const lensProvider = state.codeLensProviders![state.codeLensProviders!.length - 1];
    const lenses = await lensProvider.provideCodeLenses(fakeDocument(docPath, "test \"a\" {}\n"), new CancellationTokenSource().token);
    expect(lenses.map((l: any) => l.command.title)).toEqual([
      "Run test",
      "Run all tests",
      "Run bench",
      "2 unsafe (1 macro-made)",
      "Other",
    ]);
    await state.commands.get("charmi.runTest")!("/w/a.charmi", "adds two");
    await state.commands.get("charmi.runTests")!("/w/a.charmi");
    expect(state.terminals).toBe(1);
    expect(state.terminalText!.length).toBe(2);
    expect(state.terminalText![0]).toMatch(/charmc test \/w\/a\.charmi --filter 'adds two' --exact$/);
    expect(state.terminalText![1]).toMatch(/charmc test \/w\/a\.charmi$/);
  });

  test("charmi.restartServer stops the old server and starts a new one", async () => {
    await state.commands.get("charmi.restartServer")!();
    await waitForLog("second initialize", () => count("initialize") === 2);
    expect(count("shutdown")).toBe(1);
    expect(count("exit")).toBe(1);
    expect(methods().indexOf("exit")).toBeLessThan(methods().lastIndexOf("initialize"));
    expect(state.watchers).toBe(1); // one watcher reused across restarts
  });

  test("changing charmi.server.* restarts the server", async () => {
    state.configChanged.fire({ affectsConfiguration: (s: string) => s === "charmi.server" || s === "charmi" });
    await waitForLog("third initialize", () => count("initialize") === 3);
    // An unrelated setting restarts nothing: fire it, then a relevant change as the sentinel; the
    // restarts are processed in order, so exactly one more initialize shows the first did nothing.
    state.configChanged.fire({ affectsConfiguration: (s: string) => s === "editor" });
    state.configChanged.fire({ affectsConfiguration: (s: string) => s === "charmi.server" });
    await waitForLog("fourth initialize", () => count("initialize") === 4);
    expect(count("initialize")).toBe(4);
  });

  test("deactivate shuts the server down", async () => {
    await ext.deactivate();
    expect(count("shutdown")).toBe(4);
    await waitForLog("exit", () => count("exit") === 4, 5000);
    await waitFor("the four servers' exits", () => exitedLines() === 4, 5000);
  });

  test("a missing executable is reported, not thrown", async () => {
    resetState({ ...fakeSettings, "charmi.server.command": "charmi-no-such-command-xyz" });
    await state.commands.get("charmi.restartServer")!();
    await waitFor("error message", () => state.errors.length > 0);
    expect(state.errors).toEqual([
      "Charmi language server: cannot find `charmi-no-such-command-xyz` on PATH; set charmi.server.command",
    ]);
  });

  test("an unusable cwd is reported before spawning", async () => {
    resetState({ ...fakeSettings, "charmi.server.cwd": path.join(tmp, "missing-dir") });
    await state.commands.get("charmi.restartServer")!();
    await waitFor("error message", () => state.errors.length > 0);
    expect(state.errors.length).toBe(1);
    expect(state.errors[0]).toContain("charmi.server.cwd does not exist");
  });

  test("a server that keeps crashing is restarted 4 times, then given up on", async () => {
    fs.rmSync(serverLog, { force: true });
    resetState({ ...fakeSettings, "charmi.server.env": { FAKE_LSP_LOG: serverLog, FAKE_LSP_CRASH_ON_OPEN: "1" } });
    await state.commands.get("charmi.restartServer")!();
    await waitFor("give-up message", () => state.errors.some((e) => e.includes("will not be restarted")), 20000);
    expect(count("initialize")).toBe(5);
    expect(state.errors.length).toBe(1);
    expect(state.errors[0]).toContain("crashed 5 times");
    await waitFor("the five crashed servers' exits", () => exitedLines() === 5, 5000);
  }, 30000);

  test("default settings with no charmc to be found: a launch problem, nothing spawned", async () => {
    const proj = path.join(tmp, "someone-elses-project");
    fs.mkdirSync(proj, { recursive: true });
    fs.writeFileSync(path.join(proj, "main.charmi"), "pub fn main() i32 { 0 }\n");
    const folders = state.folders;
    state.folders = [proj];
    const restoreHome = homeAt(proj);
    try {
      resetState({}, [fakeDocument(path.join(proj, "main.charmi"), "pub fn main() i32 { 0 }\n")]);
      await state.commands.get("charmi.restartServer")!();
      await waitFor("error message", () => state.errors.length > 0);
      expect(state.errors.length).toBe(1);
      expect(state.errors[0]).toContain("cannot find `charmi` on PATH");
      // Nothing was spawned (earlier tests' servers have all exited: see exitedLines).
      expect(state.output.some((l) => l.includes("server process"))).toBe(false);
    } finally {
      state.folders = folders;
      restoreHome();
    }
  });

  test("default settings, no native charmi, a bundled server: it runs and the status says so (D-2110)", async () => {
    // A stand-in bundle: the "host" is the fake server (run by bun, as VS Code's Node would run the real host).
    fs.mkdirSync(path.join(extDir, "dist", "server", "std"), { recursive: true });
    fs.writeFileSync(path.join(extDir, "dist", "server", "charmc.wasm"), "\0asm");
    fs.writeFileSync(path.join(extDir, "dist", "server", "version.json"), JSON.stringify({ commit: "abcdef0123456789" }));
    fs.writeFileSync(path.join(extDir, "dist", "wasm-host.js"), `require(${JSON.stringify(path.join(import.meta.dir, "fake-server.ts"))});\n`);
    const proj = path.join(tmp, "no-charmi-project");
    fs.mkdirSync(proj, { recursive: true });
    const folders = state.folders;
    state.folders = [proj];
    const restoreHome = homeAt(proj);
    const exits = exitedLines();
    try {
      fs.rmSync(serverLog, { force: true });
      resetState({ "charmi.server.env": { FAKE_LSP_LOG: serverLog } }, [fakeDocument(path.join(proj, "main.charmi"), "pub fn main() i32 { 0 }\n")]);
      const lensProviders = state.codeLensProviders?.length ?? 0;
      await state.commands.get("charmi.restartServer")!();
      await waitFor("the bundled server running", () => (state.status?.text ?? "").includes("bundled"));
      expect(state.errors).toEqual([]);
      expect(state.output.some((l) => l.includes("starting: ") && l.includes("wasm-host.js") && l.includes("[bundled]"))).toBe(true);
      expect(state.status!.text).toBe("$(check) Charmi (bundled, check only)");
      expect(state.status!.detail).toContain("using bundled charmi abcdef01");
      expect(state.status!.detail).toContain("install charmi for full speed and matching diagnostics");
      await waitFor("the one-time notice", () => (state.infos ?? []).length > 0);
      expect(state.infos!.length).toBe(1);
      // Run test / Run bench / audit lenses are labelled "(needs a native charmi)" (D-2462)
      await waitFor("bundled codeLens provider", () => (state.codeLensProviders ?? []).length > lensProviders);
      const lensProvider = state.codeLensProviders![state.codeLensProviders!.length - 1];
      const bundledLenses = await lensProvider.provideCodeLenses(
        fakeDocument(path.join(proj, "main.charmi"), "pub fn main() i32 { 0 }\n"),
        new CancellationTokenSource().token,
      );
      expect(bundledLenses.map((l: any) => [l.command.title, l.command.command])).toEqual([
        ["Run test (needs a native charmi)", "charmi.needsNativeCharmi"],
        ["Run all tests (needs a native charmi)", "charmi.needsNativeCharmi"],
        ["Run bench (needs a native charmi)", "charmi.needsNativeCharmi"],
        ["2 unsafe (1 macro-made) (needs a native charmi)", "charmi.needsNativeCharmi"],
        ["Other", "charmi.other"],
      ]);
      const terminalsBefore = state.terminals ?? 0;
      await state.commands.get("charmi.needsNativeCharmi")!("charmi.runTest");
      expect(state.terminals ?? 0).toBe(terminalsBefore);
      expect(state.infos!.length).toBe(2);
      // the notice is shown once per installation (no extra info after restart)
      await state.commands.get("charmi.restartServer")!();
      await waitForLog("the restarted bundled server", () => count("initialize") >= 2);
      expect(state.infos!.length).toBe(2);
      await ext.deactivate();
      await waitFor("the bundled servers' exits", () => exitedLines() >= exits + 2, 10000);
    } finally {
      state.folders = folders;
      restoreHome();
      fs.rmSync(path.join(extDir, "dist"), { recursive: true, force: true });
    }
  }, 30000);

  test("charmi.server.enable = false starts nothing", async () => {
    const before = count("initialize");
    resetState({ ...fakeSettings, "charmi.server.enable": false });
    await state.commands.get("charmi.restartServer")!();
    expect(count("initialize")).toBe(before);
    expect(state.errors.length).toBe(0);
    await ext.deactivate();
  });
});

/** Runs startup-crash.ts (a child process: see there for why) and returns its JSON result. */
function startupCrash(env: Record<string, string> = {}): { errors: string[]; output: string[]; unexpected: string[] } {
  const script = path.join(import.meta.dir, "startup-crash.ts");
  const r = spawnSync(process.execPath, [script], { encoding: "utf8", timeout: 30000, env: { ...process.env, ...env } });
  expect(r.status).toBe(0);
  return JSON.parse(r.stdout.trim().split("\n").pop()!);
}

test("a server that exits during startup is reported once and not restarted", () => {
  const res = startupCrash();
  expect(res.unexpected).toEqual([]);
  expect(res.errors).toEqual(["Charmi Language Server client: couldn't create connection to server."]);
  const starts = res.output.filter((l: string) => l.includes("starting: /bin/sh"));
  expect(starts.length).toBe(1);
  expect(res.output.some((l: string) => l.includes("failed to start: the server exited during startup"))).toBe(true);
  expect(res.output.some((l: string) => l.includes("language server started"))).toBe(false);
  expect(res.output.some((l: string) => l.includes("error: charmc lsp failed to start"))).toBe(true); // server stderr
});

test("a server that never answers initialize can still be restarted and stopped", () => {
  // In a child process, like the startup crash: see hung-start.ts.
  const r = spawnSync(process.execPath, [path.join(import.meta.dir, "hung-start.ts")], { encoding: "utf8", timeout: 60000 });
  expect(r.status).toBe(0);
  const res = JSON.parse(r.stdout.trim().split("\n").pop()!);
  expect(res.unexpected).toEqual([]);
  expect(res.stoppedAtActivate).toBe(false); // activation does not wait for the handshake
  expect(res.restartResolved).toBe(true);
  expect(res.pidsAfterRestart).toBe(2); // the restart command + settings change: one restart
  expect(res.alive).toEqual([]); // every hung server was killed
  expect(res.errors).toEqual([]); // stopping a hung start is not reported as a failure
  expect(res.output.some((l: string) => l.includes("did not finish starting; stopping it"))).toBe(true);
}, 70000);

const realCharmc = process.env.CHARMI_VSCODE_SKIP_REAL_SERVER ? undefined : checkoutCharmc(REPO);

describe.if(realCharmc !== undefined)("bundled client with the real charmc language server (default settings)", () => {
  test("diagnostics from charmc lsp reach the editor", async () => {
    const file = path.join(tmp, "unknown_name.charmi");
    const text = "pub fn main() i32 {\n    undefined_name\n}\n";
    resetState({}, [fakeDocument(file, text)]);
    for (const d of context.subscriptions.splice(0)) d.dispose();
    const emptyHome = path.join(tmp, "empty-home");
    fs.mkdirSync(emptyHome, { recursive: true });
    const restoreHome = homeAt(emptyHome); // the checkout's build, not one on PATH or in ~/.local/bin
    try {
      await ext.activate(context);
      const key = fakeDocument(file, "").uri.toString();
      await waitFor("diagnostics from charmc lsp", () => (state.diagnostics.get(key)?.length ?? 0) > 0, 60000);
      const diags = state.diagnostics.get(key)!;
      expect(diags.some((d) => d.range.start.line === 1)).toBe(true);
      expect(state.output.some((l) => l.includes(`${realCharmc} lsp`))).toBe(true);
      await ext.deactivate();
    } finally {
      restoreHome();
    }
  }, 90000);
});

test("a server that closed its stdin: the failed writes (EPIPE) are not unhandled rejections", () => {
  const res = startupCrash({ CLOSE_STDIN: "1" });
  expect(res.unexpected).toEqual([]);
  expect(res.output.filter((l) => l.includes("starting: /bin/sh")).length).toBe(1);
  expect(res.output.some((l) => l.includes("failed to start: the server exited during startup"))).toBe(true);
});
