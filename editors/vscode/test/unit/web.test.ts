// Smoke test of the browser bundle (dist/web.js, built by `bun run build`) with
// mocked `vscode` and injected @vscode/wasm-wasi / @vscode/wasm-wasi-lsp deps:
//  * warns when ms-vscode.wasm-wasi-core is missing in browser mode;
//  * mounts workspaceFolder and extensionLocation (dist/server/std -> /std),
//    maps vscode-vfs:// URIs to/from file:///workspace and file:///std, and
//    relabels Run test / audit lenses as "(needs a native charmi)".
import { describe, expect, mock, test } from "bun:test";
import * as fs from "node:fs";
import * as path from "node:path";
import { CancellationTokenSource, createVscodeMock, EventEmitter, fakeDocument, type MockState, Uri, waitUntil } from "./vscode-mock";

const ROOT = path.resolve(import.meta.dir, "..", "..");
const WEB_BUNDLE = path.join(ROOT, "dist", "web.js");

/** Synchronizes on the mock's events (diagnostics published, ...), not on a clock. */
const waitFor = (_what: string, cond: () => boolean): Promise<void> => waitUntil(state, cond);

const state: MockState = {
  settings: {},
  folders: ["vscode-vfs://github/o/r"],
  documents: [],
  output: [],
  errors: [],
  diagnostics: new Map(),
  commands: new Map(),
  configChanged: new EventEmitter(),
};
mock.module("vscode", () => createVscodeMock(state));

/** Minimal JSON-RPC MessageReader / MessageWriter pair in memory. */
function makeTransports(onRequest: (msg: any, send: (m: any) => void) => void) {
  let cb: ((m: any) => void) | undefined;
  const errEmitter = new EventEmitter<[Error, any, any]>();
  const closeEmitter = new EventEmitter<void>();
  const partialEmitter = new EventEmitter<any>();
  const send = (m: any) => cb?.({ jsonrpc: "2.0", ...m });
  const reader = {
    onError: errEmitter.event,
    onClose: closeEmitter.event,
    onPartialMessage: partialEmitter.event,
    listen(callback: (m: any) => void) {
      cb = callback;
      return { dispose: () => (cb = undefined) };
    },
    dispose: () => {},
  };
  const writer = {
    onError: errEmitter.event,
    onClose: closeEmitter.event,
    write: async (msg: any) => onRequest(msg, send),
    end: () => {},
    dispose: () => {},
  };
  return { reader, writer, detached: false };
}

describe("dist/web.js browser entrypoint", () => {
  const web = require(WEB_BUNDLE);

  test("warns when ms-vscode.wasm-wasi-core is not installed", async () => {
    state.errors = [];
    state.extensions = {};
    const ctx: any = { extensionUri: Uri.parse("https://example.invalid/ext"), subscriptions: [] };
    await web.activate(ctx);
    expect(state.errors.length).toBe(1);
    expect(state.errors[0]).toContain("ms-vscode.wasm-wasi-core");
    expect(state.status?.text).toContain("WASI core missing");
    // The status item points at charmi.restartServer: it exists, and warns again while the core is missing.
    expect(state.commands.has("charmi.restartServer")).toBe(true);
    await state.commands.get("charmi.restartServer")?.();
    expect(state.errors.length).toBe(2);
  });

  test("mounts workspace + std, maps URIs, runs LSP and relabels code lenses", async () => {
    state.errors = [];
    state.infos = [];
    state.diagnostics.clear();
    state.codeLensProviders = [];
    const docUri = "vscode-vfs://github/o/r/main.charmi";
    state.documents = [fakeDocument(docUri, "pub fn main() void {}\n")];

    const seen: any[] = [];
    let compiledUri: string | undefined;
    let processOpts: any;
    const ctx: any = { extensionUri: Uri.parse("https://example.invalid/ext"), subscriptions: [] };
    expect(fs.existsSync(WEB_BUNDLE)).toBe(true);

    await web.activate(ctx, {
      loadWasm: async () => ({
        compile: async (u: any) => {
          compiledUri = u.toString();
          return { module: true };
        },
        createProcess: async (_name: string, _mod: unknown, opts: any) => {
          processOpts = opts;
          return { proc: true };
        },
      }),
      createStdioOptions: () => ({ in: { kind: "pipeIn" }, out: { kind: "pipeOut" }, err: { kind: "pipeOut" } }),
      startServer: async () =>
        makeTransports((msg, send) => {
          seen.push(msg);
          switch (msg.method) {
            case "initialize":
              send({
                id: msg.id,
                result: {
                  capabilities: {
                    textDocumentSync: 1,
                    definitionProvider: true,
                    codeLensProvider: { resolveProvider: false },
                  },
                },
              });
              break;
            case "textDocument/didOpen":
              send({
                method: "textDocument/publishDiagnostics",
                params: {
                  uri: msg.params.textDocument.uri,
                  diagnostics: [
                    {
                      range: { start: { line: 0, character: 0 }, end: { line: 0, character: 3 } },
                      severity: 1,
                      message: "web diag",
                    },
                  ],
                },
              });
              break;
            case "textDocument/codeLens":
              send({
                id: msg.id,
                result: [
                  { range: { start: { line: 0, character: 0 }, end: { line: 0, character: 1 } }, command: { title: "Run test", command: "charmi.runTest" } },
                  { range: { start: { line: 0, character: 0 }, end: { line: 0, character: 1 } }, command: { title: "1 unsafe", command: "charmi.audit" } },
                ],
              });
              break;
            case "shutdown":
              send({ id: msg.id, result: null });
              break;
          }
        }),
    });

    expect(compiledUri).toBe("https://example.invalid/ext/dist/server/charmc.wasm");
    expect(processOpts.args).toEqual(["lsp"]);
    expect(processOpts.env).toEqual({ CHARMI_STDLIB: "/std", CHARMI_BUNDLED_WASM: "1" });
    expect(processOpts.mountPoints).toEqual([
      { kind: "workspaceFolder" },
      { kind: "extensionLocation", extension: ctx, path: "dist/server/std", mountPoint: "/std" },
    ]);

    const didOpen = seen.find((m) => m.method === "textDocument/didOpen");
    expect(didOpen.params.textDocument.uri).toBe("file:///workspace/main.charmi");
    await waitFor("web diagnostics", () => (state.diagnostics.get(docUri)?.length ?? 0) > 0);
    expect(state.diagnostics.get(docUri)?.[0].message).toBe("web diag");

    const lensProvider = state.codeLensProviders![0];
    const lenses = await lensProvider.provideCodeLenses(state.documents[0], new CancellationTokenSource().token);
    expect(lenses.map((l: any) => [l.command.title, l.command.command])).toEqual([
      ["Run test (needs a native charmi)", "charmi.needsNativeCharmi"],
      ["1 unsafe (needs a native charmi)", "charmi.needsNativeCharmi"],
    ]);

    await web.deactivate();
    expect(seen.some((m) => m.method === "shutdown")).toBe(true);
    expect(seen.some((m) => m.method === "exit")).toBe(true);
  });
});
