// VS Code client for the Charmi language server (`charmc lsp`).
//
// The server speaks LSP over stdio. It is launched from the `charmi.server.*`
// settings (see src/config.ts); by default `charmc lsp` (charmc on PATH, else
// ~/.local/bin, else the newest build in the charmi checkout, D-1458), else the
// bundled charmc.wasm under VS Code's own Node (dist/server, D-2110, D-2111).
// `charmi.trace.server` is read by vscode-languageclient itself (the client id is "charmi").
//
// Lifecycle: start/stop/restart jobs run one after another (`enqueue`), but a
// start job only spawns the server and begins the handshake; it does not wait
// for `initialize` to be answered. Stopping (restart, a settings change,
// deactivate) waits a moment for a pending start to finish and otherwise kills
// the server process, so a server that never answers `initialize` (a hung
// start) cannot wedge the extension. The extension spawns
// the server itself (ServerOptions as a function) to own that process handle.
import * as cp from "node:child_process";
import * as os from "node:os";
import { Writable } from "node:stream";
import * as vscode from "vscode";
import {
  CloseAction,
  type CloseHandlerResult,
  ErrorAction,
  type ErrorHandler,
  type ErrorHandlerResult,
  LanguageClient,
  type LanguageClientOptions,
  RevealOutputChannelOn,
  type ServerOptions,
  State,
  type StreamInfo,
} from "vscode-languageclient/node";
import {
  type BundledMode,
  type BundledServer,
  bundledNote,
  buildAuditCommand,
  buildTestCommand,
  DEFAULT_BENCH_COMMAND,
  DEFAULT_BUNDLED_MODE,
  describeLaunch,
  findBundledServer,
  initializationOptions,
  labelBundledLenses,
  launchProblem,
  NEEDS_NATIVE_COMMAND,
  pickWorkspaceFolder,
  resolveServer,
  type ServerLaunch,
  type ServerSettings,
} from "./config";
import { wasiUriToWin, winUriToWasi } from "./wasiPaths";

const CLIENT_ID = "charmi";
const CLIENT_NAME = "Charmi Language Server";
const MAX_RESTARTS = 4; // automatic restarts after a crash ...
const RESTART_WINDOW_MS = 3 * 60 * 1000; // ... within this window
const START_GRACE_MS = 2000; // how long stopping waits for a pending start to finish
const KILL_GRACE_MS = 2000; // SIGTERM, then SIGKILL after this long

/**
 * A LanguageClient that does not pop up errors while the extension itself
 * is stopping it (killing a server stuck in its handshake makes the library
 * report "couldn't create connection to server"); they still go to the
 * output channel.
 */
class CharmiLanguageClient extends LanguageClient {
  quiet = false;

  override error(message: string, data?: unknown, showNotification: boolean | "force" = true): void {
    super.error(message, data, this.quiet ? false : showNotification);
  }
}

/** One language client and the server process(es) it spawns. */
interface Session {
  client: CharmiLanguageClient;
  /** The server process currently attached (a crash restart spawns a new one). */
  process?: cp.ChildProcess;
  /** Set when stopping: no further (re)spawns, a startup failure is not reported. */
  cancelled: boolean;
}

let session: Session | undefined;
let output: vscode.OutputChannel | undefined;
let traceOutput: vscode.OutputChannel | undefined;
let status: vscode.LanguageStatusItem | undefined;
// One watcher for the whole session: vscode-languageclient unhooks its
// listeners on stop but never disposes a watcher passed in `synchronize`.
let watcher: vscode.FileSystemWatcher | undefined;
// Start/stop/restart requests run one after another on this chain.
let queue: Promise<void> = Promise.resolve();
let restartQueued = false;
// The extension's directory (for dist/server) and its global state (the
// one-time "bundled server" notice).
let extensionDir: string | undefined;
let globalState: vscode.Memento | undefined;
const BUNDLED_NOTICE_KEY = "charmi.bundledNoticeShown";

function enqueue(job: () => Promise<void>): Promise<void> {
  queue = queue.then(job, job).catch((err) => log(`internal error: ${errorText(err)}`));
  return queue;
}

function log(message: string): void {
  output?.appendLine(`[client ${new Date().toISOString()}] ${message}`);
}

function errorText(err: unknown): string {
  return err instanceof Error ? err.message : String(err);
}

function setStatus(text: string, severity: vscode.LanguageStatusSeverity, detail: string): void {
  if (status === undefined) return;
  status.text = text;
  status.severity = severity;
  status.detail = detail;
  status.busy = text.includes("starting");
}

function readSettings(): ServerSettings & { enable: boolean; bundled: BundledMode; target: string; fmtPlugins: boolean } {
  const cfg = vscode.workspace.getConfiguration("charmi");
  return {
    enable: cfg.get<boolean>("server.enable", true),
    bundled: cfg.get<BundledMode>("server.bundled", DEFAULT_BUNDLED_MODE),
    command: cfg.get<string>("server.command"),
    args: cfg.get<string[]>("server.args"),
    cwd: cfg.get<string>("server.cwd"),
    env: cfg.get<Record<string, string>>("server.env"),
    target: (cfg.get<string>("target") ?? "").trim(),
    fmtPlugins: cfg.get<boolean>("fmtPlugins.enable", true),
  };
}

function workspaceFolderPath(): string | undefined {
  const folders = (vscode.workspace.workspaceFolders ?? []).filter((f) => f.uri.scheme === "file").map((f) => f.uri.fsPath);
  const doc = vscode.window.activeTextEditor?.document;
  const active = doc !== undefined && doc.uri.scheme === "file" ? doc.uri.fsPath : undefined;
  return pickWorkspaceFolder(folders, active);
}

async function reportStartFailure(message: string): Promise<void> {
  log(message);
  setStatus("$(error) Charmi: not running", vscode.LanguageStatusSeverity.Error, message);
  const choice = await vscode.window.showErrorMessage(
    `Charmi language server: ${message}`,
    "Open Settings",
    "Show Output",
    "Restart",
  );
  if (choice === "Open Settings") {
    await vscode.commands.executeCommand("workbench.action.openSettings", "charmi.server");
  } else if (choice === "Show Output") {
    output?.show(true);
  } else if (choice === "Restart") {
    void restartServer();
  }
}

/**
 * A server that exits before the initialize handshake completes is not
 * restarted (it would only fail again; vscode-languageclient reports the
 * failed start itself). After a successful start, a crashed server is
 * restarted up to MAX_RESTARTS times per RESTART_WINDOW_MS.
 */
function makeErrorHandler(s: { cancelled: boolean }): ErrorHandler & { running: boolean } {
  const restarts: number[] = [];
  return {
    running: false,
    error(_error, _message, count): ErrorHandlerResult {
      return { action: count !== undefined && count > 3 ? ErrorAction.Shutdown : ErrorAction.Continue };
    },
    closed(): CloseHandlerResult {
      if (s.cancelled) {
        return { action: CloseAction.DoNotRestart, message: "the server was stopped", handled: true };
      }
      if (!this.running) {
        return { action: CloseAction.DoNotRestart, message: "the server exited during startup", handled: true };
      }
      const now = Date.now();
      restarts.push(now);
      while (restarts.length > 0 && now - restarts[0] > RESTART_WINDOW_MS) restarts.shift();
      if (restarts.length <= MAX_RESTARTS) {
        return { action: CloseAction.Restart, message: "The Charmi language server exited; restarting it." };
      }
      return {
        action: CloseAction.DoNotRestart,
        message: `The Charmi language server crashed ${restarts.length} times in the last 3 minutes and will not be restarted. Run "Charmi: Restart Language Server" to try again.`,
      };
    },
  };
}

function waitUntilSettled(c: LanguageClient, ms: number): Promise<void> {
  return new Promise((resolve) => {
    if (c.state !== State.Starting) return resolve();
    const timer = setTimeout(done, ms);
    const sub = c.onDidChangeState((e) => {
      if (e.newState !== State.Starting) done();
    });
    function done(): void {
      clearTimeout(timer);
      sub.dispose();
      resolve();
    }
  });
}

function isAlive(proc: cp.ChildProcess | undefined): proc is cp.ChildProcess {
  return proc !== undefined && proc.pid !== undefined && proc.exitCode === null && proc.signalCode === null;
}

/** SIGTERM now (or after `delayMs`), SIGKILL if it is still alive KILL_GRACE_MS later. */
function terminate(proc: cp.ChildProcess | undefined, delayMs = 0): void {
  const kill = (signal: NodeJS.Signals) => {
    if (!isAlive(proc)) return;
    try {
      proc.kill(signal);
    } catch {
      // already gone
    }
  };
  const later = (ms: number, fn: () => void) => {
    const t = setTimeout(fn, ms);
    (t as { unref?: () => void }).unref?.();
  };
  const term = () => {
    if (!isAlive(proc)) return;
    log(`terminating language server process ${proc.pid}`);
    kill("SIGTERM");
    later(KILL_GRACE_MS, () => kill("SIGKILL"));
  };
  if (delayMs > 0) later(delayMs, term);
  else term();
}

/**
 * The client's end of the server's stdin. A server that exits before or while the client writes (a crash during
 * startup) makes the write fail with EPIPE; vscode-languageclient would leave that rejection unhandled, so a write
 * after the server is gone is dropped here and logged once: the closed connection reports the exit.
 */
function serverStdin(proc: cp.ChildProcess): Writable {
  const stdin = proc.stdin!;
  let gone = false;
  const lost = (err: Error) => {
    if (!gone) log(`server stdin closed: ${errorText(err)}`);
    gone = true;
  };
  stdin.on("error", lost);
  return new Writable({
    write(chunk, _encoding, done) {
      if (gone || !isAlive(proc)) return done();
      stdin.write(chunk, (err) => {
        if (err) lost(err);
        done();
      });
    },
    final(done) {
      if (!gone) stdin.end();
      done();
    },
  });
}

/** ServerOptions function: spawn the server ourselves, so stopping can kill it. */
function spawnServer(s: Session, launch: ServerLaunch): Promise<StreamInfo> {
  if (s.cancelled) return Promise.reject(new Error("the language server is being stopped"));
  return new Promise((resolve, reject) => {
    const proc = cp.spawn(launch.command, launch.args, { cwd: launch.cwd, env: launch.env, stdio: "pipe", windowsHide: true });
    s.process = proc;
    proc.on("error", (err) => log(`server process error: ${errorText(err)}`));
    proc.once("error", reject); // e.g. ENOENT: no "spawn" event follows
    proc.once("spawn", () => {
      proc.off("error", reject);
      proc.stderr!.on("data", (data: Buffer | string) => output?.append(data.toString()));
      resolve({ reader: proc.stdout!, writer: serverStdin(proc) });
    });
    proc.once("exit", (code, signal) => log(`server process ${proc.pid ?? "?"} exited (${signal ?? `code ${code}`})`));
  });
}

async function startClient(): Promise<void> {
  if (session !== undefined) return;
  const settings = readSettings();
  if (!settings.enable) {
    log("charmi.server.enable is false; not starting the language server");
    setStatus("Charmi: server disabled", vscode.LanguageStatusSeverity.Information, "charmi.server.enable is false");
    return;
  }
  const bundled = extensionDir !== undefined ? findBundledServer(extensionDir) : undefined;
  const ctx = { workspaceFolder: workspaceFolderPath(), env: process.env, home: os.homedir() };
  const { launch, source } = resolveServer(settings, ctx, bundled, settings.bundled);
  log(`starting: ${describeLaunch(launch)} [${source}]`);
  const runningBundled = source === "bundled" && bundled !== undefined ? bundled : undefined;
  if (runningBundled !== undefined) log(bundledNote(runningBundled));
  const problem = launchProblem(launch);
  if (problem !== undefined) {
    void reportStartFailure(problem);
    return;
  }

  const s = { cancelled: false } as Session;
  const errorHandler = makeErrorHandler(s);
  const serverOptions: ServerOptions = () => spawnServer(s, launch);
  const clientOptions: LanguageClientOptions = {
    documentSelector: [
      { scheme: "file", language: "charmi" },
      { scheme: "untitled", language: "charmi" },
    ],
    initializationOptions: initializationOptions(settings.target, settings.fmtPlugins),
    synchronize: { fileEvents: watcher },
    outputChannel: output,
    traceOutputChannel: traceOutput,
    revealOutputChannelOn: RevealOutputChannelOn.Never,
    errorHandler,
    // Log instead of a second notification next to the library's own
    // "couldn't create connection to server" message.
    initializationFailedHandler: (error) => {
      log(`initialization failed: ${errorText(error)}`);
      return false;
    },
  };
  if (runningBundled !== undefined) {
    // The Run test / audit lenses need a native charmi (D-2462).
    clientOptions.middleware = {
      provideCodeLenses: async (doc, token, next) => {
        const lenses = await next(doc, token);
        return lenses == null ? lenses : labelBundledLenses(lenses);
      },
    };
    // Windows: charmc under WASI sees drives as /c, /d (wasmHost.ts preopens); map file:///c%3A/... both ways (D-2461).
    if (process.platform === "win32") {
      clientOptions.uriConverters = {
        code2Protocol: (uri) => winUriToWasi(uri.toString()),
        protocol2Code: (value) => vscode.Uri.parse(wasiUriToWin(value)),
      };
    }
  }

  const c = new CharmiLanguageClient(CLIENT_ID, CLIENT_NAME, serverOptions, clientOptions);
  s.client = c;
  c.onDidChangeState((e) => {
    if (e.newState === State.Running && runningBundled !== undefined) {
      setStatus("$(check) Charmi (bundled, check only)", vscode.LanguageStatusSeverity.Information, bundledNote(runningBundled));
      void showBundledNotice(runningBundled, settings.bundled);
    } else if (e.newState === State.Running) {
      setStatus("$(check) Charmi", vscode.LanguageStatusSeverity.Information, "language server running");
    } else if (e.newState === State.Starting) {
      setStatus("$(sync~spin) Charmi: starting", vscode.LanguageStatusSeverity.Information, describeLaunch(launch));
    } else {
      setStatus("$(error) Charmi: stopped", vscode.LanguageStatusSeverity.Warning, "language server stopped");
    }
  });
  session = s;
  // Not awaited: the queue must stay free for a stop while the handshake runs.
  void c
    .start()
    .then(() => {
      // When the server exits mid-handshake, start() can resolve without the
      // client running (vscode-languageclient 9 race), so check the state.
      if (c.state !== State.Running) throw new Error("the server exited during startup");
      errorHandler.running = true;
      log("language server started");
    })
    .catch((err) => {
      if (session === s) session = undefined;
      if (s.cancelled) {
        log("the pending start was cancelled");
        return;
      }
      // vscode-languageclient has already shown an error notification.
      const message = `failed to start: ${errorText(err)}`;
      log(message);
      setStatus("$(error) Charmi: not running", vscode.LanguageStatusSeverity.Error, message);
    });
}

/** Once per installation: say that the bundled server is in use and why a native charmi is better (D-2110). */
async function showBundledNotice(bundled: BundledServer, mode: BundledMode): Promise<void> {
  if (globalState === undefined || globalState.get<boolean>(BUNDLED_NOTICE_KEY, false)) return;
  await globalState.update(BUNDLED_NOTICE_KEY, true);
  const why = mode === "always"
    ? "charmi.server.bundled is \"always\", so"
    : "no charmi was found (on PATH, in ~/.local/bin or built in the charmi checkout), so";
  const choice = await vscode.window.showInformationMessage(
    `Charmi: ${why} the language server is the bundled WebAssembly charmi ${bundled.version} (check only). ` +
      "Install charmi (or set charmi.server.command) for full speed, diagnostics matching your compiler, and the Run test and audit lenses.",
    "Open Settings",
  );
  if (choice === "Open Settings") await vscode.commands.executeCommand("workbench.action.openSettings", "charmi.server");
}

async function stopClient(): Promise<void> {
  const s = session;
  session = undefined;
  if (s === undefined) return;
  s.cancelled = true;
  const c = s.client;
  c.quiet = true;
  // A start (or an automatic restart after a crash) may be in progress; give
  // it a moment, then kill a server that does not finish the handshake.
  if (c.state === State.Starting) await waitUntilSettled(c, START_GRACE_MS);
  if (c.state === State.Starting) {
    log("the language server did not finish starting; stopping it");
    terminate(s.process);
    await waitUntilSettled(c, KILL_GRACE_MS * 2);
  }
  try {
    if (c.state === State.Running) await c.stop(5000);
  } catch (err) {
    log(`error while stopping: ${errorText(err)}`);
  }
  // The server exits on `exit`; make sure of it (stop() does not kill a
  // process it did not spawn).
  terminate(s.process, KILL_GRACE_MS);
}

// The terminal the test code lenses run `charmc test` in (phase 5a,
// decisions D-218): reused while it is open.
let testTerminal: vscode.Terminal | undefined;

/** `charmi.runTest` (file, name) / `charmi.runTests` (file): run `charmc test` in a terminal;
 * `charmi.runBench` (file, name): `charmc bench` (D-2069). */
function runTests(file: unknown, name?: unknown, bench = false): void {
  let path = typeof file === "string" ? file : undefined;
  if (path === undefined) {
    const doc = vscode.window.activeTextEditor?.document;
    if (doc === undefined || doc.uri.scheme !== "file") {
      void vscode.window.showErrorMessage("Charmi: save the file to run its tests");
      return;
    }
    path = doc.uri.fsPath;
  }
  const setting = bench ? DEFAULT_BENCH_COMMAND
    : vscode.workspace.getConfiguration("charmi").get<string>("test.command");
  const cmd = buildTestCommand(setting, path, typeof name === "string" ? name : undefined,
    { workspaceFolder: workspaceFolderPath(), env: process.env, home: os.homedir() });
  if (testTerminal === undefined || testTerminal.exitStatus !== undefined) {
    testTerminal = vscode.window.createTerminal({ name: "Charmi Tests", cwd: workspaceFolderPath() });
  }
  testTerminal.show(true);
  testTerminal.sendText(cmd);
  log(`running tests: ${cmd}`);
}

// The terminal of the "N unsafe" lens (phase 7b, decisions D-437).
let auditTerminal: vscode.Terminal | undefined;

/** `charmi.audit` (file): run `charmc audit FILE` in a terminal. */
function runAudit(file: unknown): void {
  let path = typeof file === "string" ? file : undefined;
  if (path === undefined) {
    const doc = vscode.window.activeTextEditor?.document;
    if (doc === undefined || doc.uri.scheme !== "file") {
      void vscode.window.showErrorMessage("Charmi: save the file to audit it");
      return;
    }
    path = doc.uri.fsPath;
  }
  const setting = vscode.workspace.getConfiguration("charmi").get<string>("audit.command");
  const cmd = buildAuditCommand(setting, path, { workspaceFolder: workspaceFolderPath(), env: process.env, home: os.homedir() });
  if (auditTerminal === undefined || auditTerminal.exitStatus !== undefined) {
    auditTerminal = vscode.window.createTerminal({ name: "Charmi Audit", cwd: workspaceFolderPath() });
  }
  auditTerminal.show(true);
  auditTerminal.sendText(cmd);
  log(`auditing: ${cmd}`);
}

export function restartServer(): Promise<void> {
  if (restartQueued) return queue; // coalesce: one restart that has not begun yet covers this one
  restartQueued = true;
  return enqueue(async () => {
    restartQueued = false;
    log("restarting the language server");
    await stopClient();
    await startClient();
  });
}

export async function activate(context: vscode.ExtensionContext): Promise<void> {
  extensionDir = context.extensionPath;
  globalState = context.globalState;
  output = vscode.window.createOutputChannel(CLIENT_NAME);
  traceOutput = vscode.window.createOutputChannel(`${CLIENT_NAME} Trace`);
  status = vscode.languages.createLanguageStatusItem("charmi.server", { language: "charmi" });
  watcher = vscode.workspace.createFileSystemWatcher("**/*.charmi");
  status.name = CLIENT_NAME;
  status.command = { title: "Restart", command: "charmi.restartServer", tooltip: "Restart the Charmi language server" };
  setStatus("Charmi", vscode.LanguageStatusSeverity.Information, "language server not started");

  context.subscriptions.push(
    output,
    traceOutput,
    status,
    watcher,
    vscode.commands.registerCommand("charmi.restartServer", () => restartServer()),
    vscode.commands.registerCommand("charmi.showServerOutput", () => output?.show(true)),
    vscode.commands.registerCommand("charmi.runTest", (file: unknown, name: unknown) => runTests(file, name)),
    vscode.commands.registerCommand("charmi.runTests", (file: unknown) => runTests(file)),
    vscode.commands.registerCommand("charmi.runBench", (file: unknown, name: unknown) => runTests(file, name, true)),
    vscode.commands.registerCommand("charmi.audit", (file: unknown) => runAudit(file)),
    vscode.commands.registerCommand(NEEDS_NATIVE_COMMAND, () =>
      vscode.window.showInformationMessage(
        "Charmi: the bundled WebAssembly server only checks. Install charmi (or set charmi.server.command) to run tests, benchmarks and audits from the lenses.",
      ),
    ),
    vscode.workspace.onDidChangeConfiguration((e) => {
      if (
        e.affectsConfiguration("charmi.server") ||
        e.affectsConfiguration("charmi.target") ||
        e.affectsConfiguration("charmi.fmtPlugins")
      ) {
        log("charmi.server, charmi.target or charmi.fmtPlugins settings changed");
        void restartServer();
      }
    }),
  );
  await enqueue(startClient);
}

export function deactivate(): Promise<void> {
  return enqueue(stopClient);
}
