// The web extension host entry (vscode.dev / github.dev; package.json "browser", D-2463): no process can be
// spawned, so the same dist/server/charmc.wasm runs through @vscode/wasm-wasi (the *WebAssembly Execution Engine*
// extension, ms-vscode.wasm-wasi-core) and talks LSP over its stdio pipes (@vscode/wasm-wasi-lsp).  The file system
// is mounted as D-2111 planned: the workspace folder(s) at /workspace (or /workspaces/<name>) and the bundled std at
// /std (CHARMI_STDLIB).  The client's URIs (`vscode-vfs://github/o/r/a.charmi`) are mapped to and from the mounts
// (`file:///workspace/a.charmi`) by uriConverters (src/wasiPaths.ts).  Check only, like the desktop bundled server:
// the Run test / audit lenses are relabelled (labelBundledLenses).
import * as vscode from "vscode";
import { BaseLanguageClient, type LanguageClientOptions, type MessageTransports, State } from "vscode-languageclient";
import { labelBundledLenses, NATIVE_LENS_COMMANDS, NEEDS_NATIVE_COMMAND } from "./config";
import { wasmUriToWeb, type WebFolder, webUriToWasm } from "./wasiPaths";

export const WASI_CORE_EXTENSION = "ms-vscode.wasm-wasi-core";
export const STD_MOUNT = "/std";
const CLIENT_NAME = "Charmi Language Server";
const WEB_NATIVE_MSG =
  "Charmi: in the browser the language server only checks; run tests, benchmarks and audits with a native charmi.";

/** The subset of @vscode/wasm-wasi's `Wasm` API used here (injected so unit tests run without VS Code). */
export interface WasmApi {
  compile(source: vscode.Uri): Promise<unknown>;
  createProcess(name: string, module: unknown, options: Record<string, unknown>): Promise<unknown>;
}

export interface WebDeps {
  loadWasm(): Promise<WasmApi>;
  createStdioOptions(): unknown;
  startServer(process: unknown): Promise<MessageTransports>;
}

/** The process options: args, environment and mount points (the workspace, the extension's std at /std). */
export function webProcessOptions(context: { extensionUri: vscode.Uri } & object, stdio: unknown): Record<string, unknown> {
  return {
    args: ["lsp"],
    env: { CHARMI_STDLIB: STD_MOUNT, CHARMI_BUNDLED_WASM: "1" },
    stdio,
    mountPoints: [
      { kind: "workspaceFolder" },
      { kind: "extensionLocation", extension: context, path: "dist/server/std", mountPoint: STD_MOUNT },
    ],
  };
}

/** Starts charmc.wasm under @vscode/wasm-wasi and returns its LSP transports. */
export async function startWebServer(context: { extensionUri: vscode.Uri } & object, deps: WebDeps): Promise<MessageTransports> {
  const wasm = await deps.loadWasm();
  const module = await wasm.compile(vscode.Uri.joinPath(context.extensionUri, "dist", "server", "charmc.wasm"));
  const proc = await wasm.createProcess("charmc", module, webProcessOptions(context, deps.createStdioOptions()));
  return deps.startServer(proc);
}

function folders(): WebFolder[] {
  return (vscode.workspace.workspaceFolders ?? []).map((f) => ({ uri: f.uri.toString(), name: f.name }));
}

/** The client options: charmi documents of any scheme, URIs mapped to the mounts, lenses relabelled. */
export function webClientOptions(stdUri?: string, output?: vscode.OutputChannel): LanguageClientOptions {
  return {
    documentSelector: [{ language: "charmi" }],
    outputChannel: output,
    uriConverters: {
      code2Protocol: (uri) => webUriToWasm(uri.toString(), folders(), stdUri),
      protocol2Code: (value) => vscode.Uri.parse(wasmUriToWeb(value, folders(), stdUri)),
    },
    middleware: {
      provideCodeLenses: async (doc, token, next) => {
        const lenses = await next(doc, token);
        return lenses == null ? lenses : labelBundledLenses(lenses);
      },
    },
  };
}

class WebLanguageClient extends BaseLanguageClient {
  constructor(
    private readonly transports: () => Promise<MessageTransports>,
    options: LanguageClientOptions,
  ) {
    super("charmi", `${CLIENT_NAME} (WebAssembly)`, options);
  }
  protected createMessageTransports(): Promise<MessageTransports> {
    return this.transports();
  }
}

let client: BaseLanguageClient | undefined;
let output: vscode.OutputChannel | undefined;
let status: vscode.LanguageStatusItem | undefined;

async function realDeps(): Promise<WebDeps> {
  const { Wasm } = await import("@vscode/wasm-wasi/v1");
  const lsp = await import("@vscode/wasm-wasi-lsp");
  return {
    loadWasm: async () => (await Wasm.load()) as unknown as WasmApi,
    createStdioOptions: () => lsp.createStdioOptions(),
    startServer: (p) => lsp.startServer(p as Parameters<typeof lsp.startServer>[0]),
  };
}

function setWebStatus(text: string, severity: vscode.LanguageStatusSeverity, detail: string): void {
  if (status === undefined) return;
  status.text = text;
  status.severity = severity;
  status.detail = detail;
  status.busy = text.includes("starting");
}

/** Stops the running client and releases its subscriptions (a restart must not leak the old one). */
async function disposeClient(): Promise<void> {
  const old = client;
  client = undefined;
  if (old === undefined) return;
  try {
    await old.stop();
  } finally {
    old.dispose();
  }
}

/** Whether the web host can start a server: the WASI core extension provides it (always, when `deps` are injected). */
function wasiCoreMissing(deps: WebDeps | undefined): boolean {
  return deps === undefined && vscode.extensions.getExtension(WASI_CORE_EXTENSION) === undefined;
}

let starting: Promise<void> = Promise.resolve();

/** Restarts are serialized: two quick `charmi.restartServer` calls must not both start a client. */
function startWebClient(context: vscode.ExtensionContext, deps: WebDeps): Promise<void> {
  starting = starting.catch(() => {}).then(() => startWebClientNow(context, deps));
  return starting;
}

async function startWebClientNow(context: vscode.ExtensionContext, deps: WebDeps): Promise<void> {
  await disposeClient();
  const stdUri = vscode.Uri.joinPath(context.extensionUri, "dist", "server", "std").toString();
  const c = new WebLanguageClient(() => startWebServer(context, deps), webClientOptions(stdUri, output));
  client = c;
  c.onDidChangeState((e) => {
    if (e.newState === State.Running) {
      setWebStatus("$(check) Charmi (bundled, check only)", vscode.LanguageStatusSeverity.Information, "running charmc.wasm in browser");
    } else if (e.newState === State.Starting) {
      setWebStatus("$(sync~spin) Charmi: starting", vscode.LanguageStatusSeverity.Information, "starting charmc.wasm in browser");
    } else {
      setWebStatus("$(error) Charmi: stopped", vscode.LanguageStatusSeverity.Warning, "language server stopped");
    }
  });
  await c.start();
}

export async function activate(context: vscode.ExtensionContext, deps?: WebDeps): Promise<void> {
  output = vscode.window.createOutputChannel(CLIENT_NAME);
  status = vscode.languages.createLanguageStatusItem("charmi.server", { language: "charmi" });
  status.name = CLIENT_NAME;
  status.command = { title: "Restart", command: "charmi.restartServer", tooltip: "Restart the Charmi language server" };
  context.subscriptions.push(
    output,
    status,
    vscode.commands.registerCommand("charmi.showServerOutput", () => output?.show(true)),
    vscode.commands.registerCommand(NEEDS_NATIVE_COMMAND, () => vscode.window.showInformationMessage(WEB_NATIVE_MSG)),
    ...NATIVE_LENS_COMMANDS.map((cmd) =>
      vscode.commands.registerCommand(cmd, () => vscode.window.showInformationMessage(WEB_NATIVE_MSG)),
    ),
  );
  // Registered even when the WASI core is missing: the status item points at it, and it re-checks (the user may
  // have installed the extension since).
  const restart = async (): Promise<void> => {
    if (wasiCoreMissing(deps)) {
      setWebStatus("$(warning) Charmi: WASI core missing", vscode.LanguageStatusSeverity.Warning, `install ${WASI_CORE_EXTENSION}`);
      void vscode.window.showWarningMessage(
        `Charmi: the language server needs the WebAssembly Execution Engine extension (${WASI_CORE_EXTENSION}) in the browser; install it and reload.`,
      );
      return;
    }
    await startWebClient(context, deps ?? (await realDeps()));
  };
  context.subscriptions.push(vscode.commands.registerCommand("charmi.restartServer", restart));
  await restart();
}

export async function deactivate(): Promise<void> {
  await disposeClient();
}
