// How the Charmi language server is launched: settings -> command/args/cwd/env.
//
// Pure functions only (no `vscode` import) so they can be unit-tested with
// `bun test` (test/unit/config.test.ts).
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

// The server is `charmi lsp` (decisions D-1458, D-2023): `charmi` (else `charmc`, the
// same program, D-2018) on PATH, else in ~/.local/bin, else the newest build in the
// charmi checkout around the workspace (`build/bin/charmi`, `build/dev/charmc`,
// `build/charmc/<hash>/charmc`, `build/chain/head/<hash>/charmc`).
export const DEFAULT_COMMAND = "charmi";
/** The program's two names (D-2018): either one finds the other. */
const SAME_PROGRAM: readonly string[] = ["charmi", "charmc"];
export const DEFAULT_ARGS: readonly string[] = ["lsp"];
export const DEFAULT_CWD = "${workspaceFolder}";

/** The `charmi.server.*` settings as read from the configuration. */
export interface ServerSettings {
  command?: string;
  args?: readonly string[];
  cwd?: string;
  env?: Record<string, string>;
}

export interface VariableContext {
  /** Value of `${workspaceFolder}`; undefined when no folder could be determined. */
  workspaceFolder?: string;
  env: NodeJS.ProcessEnv;
  home: string;
}

export interface ServerLaunch {
  command: string;
  args: string[];
  cwd: string;
  env: NodeJS.ProcessEnv;
}

const VARIABLE = /\$\{([^}]+)\}/g;

/**
 * Expand `${workspaceFolder}` (alias `${workspaceRoot}`), `${workspaceFolderBasename}`,
 * `${userHome}`, `${pathSeparator}` and `${env:NAME}`. A variable that cannot be
 * resolved (no workspace folder) or is unknown is left as written, so the
 * caller can report it.
 */
export function substituteVariables(value: string, ctx: VariableContext): string {
  return value.replace(VARIABLE, (whole: string, name: string) => {
    if (name === "workspaceFolder" || name === "workspaceRoot") return ctx.workspaceFolder ?? whole;
    if (name === "workspaceFolderBasename") return ctx.workspaceFolder ? path.basename(ctx.workspaceFolder) : whole;
    if (name === "userHome") return ctx.home;
    if (name === "pathSeparator") return path.sep;
    if (name.startsWith("env:")) return ctx.env[name.slice(4)] ?? "";
    return whole;
  });
}

/** The first `${...}` left in `value` after substitution, if any. */
export function unresolvedVariable(value: string): string | undefined {
  const m = /\$\{[^}]+\}/.exec(value);
  return m ? m[0] : undefined;
}

/** True if `dir` is a charmi checkout (it contains charmc/charmi.toml). */
export function isCharmiRoot(dir: string): boolean {
  try {
    return fs.statSync(path.join(dir, "charmc", "charmi.toml")).isFile();
  } catch {
    return false;
  }
}

/** Walk up from `start` to the nearest directory that is a charmi checkout. */
export function findCharmiRoot(start: string): string | undefined {
  let dir = path.resolve(start);
  for (;;) {
    if (isCharmiRoot(dir)) return dir;
    const parent = path.dirname(dir);
    if (parent === dir) return undefined;
    dir = parent;
  }
}

/** The charmi checkout containing (or equal to) a workspace folder, else the one containing the active file. */
export function findCharmiCheckout(folders: readonly string[], activeFile?: string): string | undefined {
  for (const f of folders) {
    const root = findCharmiRoot(f);
    if (root !== undefined) return root;
  }
  if (activeFile !== undefined) return findCharmiRoot(path.dirname(activeFile));
  return undefined;
}

/**
 * Choose the directory `${workspaceFolder}` stands for: the charmi checkout
 * containing (or equal to) a workspace folder, else the checkout containing
 * the active file, else the first workspace folder, else the active file's
 * directory (charmc finds the standard library next to itself or above the
 * working directory).
 */
export function pickWorkspaceFolder(folders: readonly string[], activeFile?: string): string | undefined {
  const root = findCharmiCheckout(folders, activeFile);
  if (root !== undefined) return root;
  if (folders.length > 0) return folders[0];
  if (activeFile !== undefined) return path.dirname(activeFile);
  return undefined;
}

function isExecutableFile(p: string): boolean {
  try {
    const st = fs.statSync(p);
    if (!st.isFile()) return false;
    if (process.platform === "win32") return true;
    fs.accessSync(p, fs.constants.X_OK);
    return true;
  } catch {
    return false;
  }
}

/**
 * The newest release (-O2) charmc binary built in the checkout `root`; the -O0 `build/dev/charmc` only when no
 * release build exists (a debug compiler makes the language server several times slower, BC7).
 */
export function checkoutCharmc(root: string): string | undefined {
  return newestExecutable(releaseCharmcs(root)) ?? newestExecutable([path.join(root, "build", "dev", "charmc")]);
}

function releaseCharmcs(root: string): string[] {
  const found: string[] = [path.join(root, "build", "bin", "charmi")];
  try {
    for (const h of fs.readdirSync(path.join(root, "build", "charmc"))) found.push(path.join(root, "build", "charmc", h, "charmc"));
  } catch {
    // no builds
  }
  try {
    // ci.sh and scripts/bootstrap_chain.sh build HEAD's charmc here
    for (const h of fs.readdirSync(path.join(root, "build", "chain", "head"))) {
      found.push(path.join(root, "build", "chain", "head", h, "charmc"));
    }
  } catch {
    // no chain build
  }
  return found;
}

function newestExecutable(found: readonly string[]): string | undefined {
  let best: string | undefined;
  let bestTime = -1;
  for (const f of found) {
    if (!isExecutableFile(f)) continue;
    const t = fs.statSync(f).mtimeMs;
    if (t > bestTime) {
      best = f;
      bestTime = t;
    }
  }
  return best;
}

/**
 * Resolve a bare command name against PATH (and PATHEXT on Windows). For the
 * default `charmc`, also try ~/.local/bin (an editor started from a desktop
 * launcher often lacks it on its PATH) and then the newest build in the
 * checkout `checkout`. Paths (anything containing a separator) and
 * unresolvable names are returned unchanged; spawning then reports the error.
 */
export function resolveCommand(
  command: string,
  env: NodeJS.ProcessEnv,
  home: string = os.homedir(),
  platform: NodeJS.Platform = process.platform,
  checkout?: string,
): string {
  if (command.includes("/") || (platform === "win32" && command.includes("\\"))) return command;
  const exts = platform === "win32" ? (env.PATHEXT ?? ".EXE;.CMD;.BAT").split(";").filter((e) => e !== "") : [""];
  const sep = platform === "win32" ? ";" : ":";
  const dirs = (env.PATH ?? env.Path ?? "").split(sep).filter((d) => d !== "");
  const ours = SAME_PROGRAM.includes(command);
  if (ours) dirs.push(path.join(home, ".local", "bin"));
  const names = ours ? [command, ...SAME_PROGRAM.filter((n) => n !== command)] : [command];
  for (const name of names) {
    for (const d of dirs) {
      for (const e of exts) {
        const candidate = path.join(d, name + e);
        if (isExecutableFile(candidate)) return candidate;
      }
    }
  }
  if (ours && checkout !== undefined && isCharmiRoot(checkout)) {
    const built = checkoutCharmc(checkout);
    if (built !== undefined) return built;
  }
  return command;
}

/** True if `args` are the default `charmi.server.args` (unset counts as default). */
export function isDefaultArgs(args: readonly string[] | undefined): boolean {
  return args === undefined || (args.length === DEFAULT_ARGS.length && args.every((a, i) => a === DEFAULT_ARGS[i]));
}

/** Turn the settings into a concrete process launch. */
export function buildServerLaunch(settings: ServerSettings, ctx: VariableContext): ServerLaunch {
  const sub = (v: string) => substituteVariables(v, ctx);
  const rawCommand = settings.command !== undefined && settings.command.trim() !== "" ? settings.command : DEFAULT_COMMAND;
  const args = (settings.args ?? DEFAULT_ARGS).map(sub);
  const rawCwd = settings.cwd !== undefined && settings.cwd.trim() !== "" ? settings.cwd : DEFAULT_CWD;
  const env: NodeJS.ProcessEnv = { ...ctx.env };
  for (const [k, v] of Object.entries(settings.env ?? {})) env[k] = sub(String(v));
  const command = resolveCommand(sub(rawCommand), env, ctx.home, process.platform, ctx.workspaceFolder);
  return { command, args, cwd: sub(rawCwd), env };
}

// -- the bundled wasm server (decisions D-2110, D-2111) ------------------------

/**
 * `charmi.server.bundled`: when the bundled charmc.wasm serves instead of a
 * native charmi. "fallback" (default): only when the default command finds no
 * native charmi; "always": even if it does; "never": not at all.
 */
export type BundledMode = "fallback" | "always" | "never";
export const DEFAULT_BUNDLED_MODE: BundledMode = "fallback";

/** Where a launch came from (shown in the output channel and the status item). */
export type ServerSource = "setting" | "path" | "checkout" | "bundled";

/** The extension's bundled server: dist/server/ (editors/vscode/scripts/bundle_server.py). */
export interface BundledServer {
  /** dist/server/charmc.wasm */
  wasm: string;
  /** dist/server/std */
  stdlib: string;
  /** dist/wasm-host.js (src/wasmHost.ts) */
  host: string;
  /** The Node that runs the host: VS Code's own (process.execPath with ELECTRON_RUN_AS_NODE=1). */
  node: string;
  /** Flags for that Node before the host script (findBundledServer). */
  nodeArgs: string[];
  /** The commit it was built from, abbreviated (version.json). */
  version: string;
}

/**
 * Node flags the host needs: Node 18 (VS Code before 1.90) loads `node:wasi`
 * only with --experimental-wasi-unstable-preview1; --no-warnings drops the
 * "WASI is experimental" line from the server's stderr.
 */
export function wasiNodeArgs(nodeVersion: string = process.versions.node): string[] {
  const major = Number.parseInt(nodeVersion.split(".")[0] ?? "0", 10);
  return major < 20 ? ["--no-warnings", "--experimental-wasi-unstable-preview1"] : ["--no-warnings"];
}

export interface ResolvedServer {
  launch: ServerLaunch;
  source: ServerSource;
}

/** The bundled server inside the extension directory `extDir`, if the .vsix has one. */
export function findBundledServer(extDir: string, node: string = process.execPath): BundledServer | undefined {
  const dir = path.join(extDir, "dist", "server");
  const wasm = path.join(dir, "charmc.wasm");
  const stdlib = path.join(dir, "std");
  const host = path.join(extDir, "dist", "wasm-host.js");
  try {
    if (!fs.statSync(wasm).isFile() || !fs.statSync(stdlib).isDirectory() || !fs.statSync(host).isFile()) return undefined;
  } catch {
    return undefined;
  }
  let version = "unknown";
  try {
    const info = JSON.parse(fs.readFileSync(path.join(dir, "version.json"), "utf8")) as { commit?: string; dirty?: boolean };
    if (typeof info.commit === "string") version = info.commit.slice(0, 8) + (info.dirty ? "+dirty" : "");
  } catch {
    // no version.json: still usable
  }
  return { wasm, stdlib, host, node, nodeArgs: wasiNodeArgs(), version };
}

/** The bundled server as a launch: `node wasm-host.js charmc.wasm std ARGS` (D-2111). */
export function bundledLaunch(bundled: BundledServer, settings: ServerSettings, ctx: VariableContext): ServerLaunch {
  const native = buildServerLaunch({ ...settings, command: bundled.node }, ctx);
  // With no workspace folder (a lone file) `${workspaceFolder}` stays unresolved;
  // the bundled server needs no checkout, so it runs in the home directory.
  const cwd = unresolvedVariable(native.cwd) === undefined ? native.cwd : ctx.home;
  return {
    command: bundled.node,
    args: [...bundled.nodeArgs, bundled.host, bundled.wasm, bundled.stdlib, ...native.args],
    cwd,
    env: { ...native.env, ELECTRON_RUN_AS_NODE: "1" },
  };
}

/** True if `settings.command` names a program other than the default `charmi`. */
export function isExplicitCommand(settings: ServerSettings): boolean {
  const c = settings.command?.trim();
  return c !== undefined && c !== "" && c !== DEFAULT_COMMAND;
}

/**
 * The language server to start (D-2110): an explicit `charmi.server.command`
 * as written (never replaced: a broken explicit setting is reported); else the
 * default `charmi` from PATH / ~/.local/bin, else the newest build of the
 * charmi checkout around the workspace; else, with `charmi.server.bundled`
 * "fallback" and the default args, the bundled charmc.wasm. "always" uses the
 * bundled server unless the command is explicit; "never" never does.
 */
export function resolveServer(
  settings: ServerSettings,
  ctx: VariableContext,
  bundled: BundledServer | undefined,
  mode: BundledMode = DEFAULT_BUNDLED_MODE,
): ResolvedServer {
  if (isExplicitCommand(settings)) return { launch: buildServerLaunch(settings, ctx), source: "setting" };
  const canBundle = bundled !== undefined && mode !== "never" && isDefaultArgs(settings.args);
  if (canBundle && mode === "always") return { launch: bundledLaunch(bundled, settings, ctx), source: "bundled" };
  const launch = buildServerLaunch(settings, ctx);
  if (path.isAbsolute(launch.command)) {
    const inCheckout = ctx.workspaceFolder !== undefined && launch.command.startsWith(path.join(ctx.workspaceFolder, "build") + path.sep);
    return { launch, source: inCheckout ? "checkout" : "path" };
  }
  if (canBundle) return { launch: bundledLaunch(bundled, settings, ctx), source: "bundled" };
  return { launch, source: "path" };
}

/** The status item's note for a bundled server (D-2110). */
export function bundledNote(bundled: BundledServer): string {
  return `using bundled charmi ${bundled.version} (WebAssembly, check only: the Run test and audit lenses need a native charmi); install charmi for full speed and matching diagnostics`;
}

/** A problem that makes launching pointless, phrased for the user; undefined if none. */
export function launchProblem(launch: ServerLaunch): string | undefined {
  for (const v of [launch.command, launch.cwd, ...launch.args]) {
    const u = unresolvedVariable(v);
    if (u !== undefined) {
      return `cannot resolve ${u} in the charmi.server settings; open the charmi repository as a workspace folder or set charmi.server.cwd/args explicitly`;
    }
  }
  try {
    if (!fs.statSync(launch.cwd).isDirectory()) return `charmi.server.cwd is not a directory: ${launch.cwd}`;
  } catch {
    return `charmi.server.cwd does not exist: ${launch.cwd}`;
  }
  // resolveCommand turns every name it finds into an absolute path.
  const isPath = path.isAbsolute(launch.command) || launch.command.includes("/") || launch.command.includes("\\");
  if (!isPath) {
    const hint =
      SAME_PROGRAM.includes(launch.command)
        ? "put charmi on PATH (`export PATH=$PWD/build/bin:$PATH` in the charmi checkout) or "
        : "";
    return `cannot find \`${launch.command}\` on PATH; ${hint}set charmi.server.command`;
  }
  if (!isExecutableFile(path.resolve(launch.cwd, launch.command))) {
    return `charmi.server.command is not an executable file: ${launch.command}`;
  }
  return undefined;
}

/** Shell-like rendering of a launch for the output channel. */
export function describeLaunch(launch: ServerLaunch): string {
  const q = (s: string) => (/^[\w@%+=:,./-]+$/.test(s) ? s : `'${s.replace(/'/g, "'\\''")}'`);
  return `${[launch.command, ...launch.args].map(q).join(" ")}  (cwd: ${launch.cwd})`;
}

// -- running tests (phase 5a, decisions D-218) --------------------------------

/** The default `charmi.test.command`: `charmc test`. */
export const DEFAULT_TEST_COMMAND = "charmc test";

/** The "Run bench" code lens's command (phase 12i, D-2069): `buildTestCommand` with this base. */
export const DEFAULT_BENCH_COMMAND = "charmc bench";

/** A word for a POSIX shell: quoted unless it is plainly safe. */
export function shellQuote(s: string): string {
  return /^[\w@%+=:,./-]+$/.test(s) ? s : `'${s.replace(/'/g, "'\\''")}'`;
}

/**
 * The command line the "Run test" / "Run all tests" code lenses type into a
 * terminal: `charmi.test.command` (default `DEFAULT_TEST_COMMAND`, with its
 * `${...}` variables expanded) followed by the file and, for one test,
 * `--filter NAME --exact` (the name alone selects it within the file).
 */
export function buildTestCommand(setting: string | undefined, file: string, name: string | undefined,
                                 ctx: VariableContext): string {
  const base = setting !== undefined && setting.trim() !== "" ? setting : DEFAULT_TEST_COMMAND;
  const parts = [substituteVariables(base, ctx).trim(), shellQuote(file)];
  if (name !== undefined) parts.push("--filter", shellQuote(name), "--exact");
  return parts.join(" ");
}

export const DEFAULT_AUDIT_COMMAND = "charmc audit";

/**
 * The command line the "N unsafe (M macro-made)" code lens types into a
 * terminal (phase 7b, decisions D-437): `charmi.audit.command` (default
 * `DEFAULT_AUDIT_COMMAND`, with its `${...}` variables expanded) followed by
 * the file.
 */
export function buildAuditCommand(setting: string | undefined, file: string, ctx: VariableContext): string {
  const base = setting !== undefined && setting.trim() !== "" ? setting : DEFAULT_AUDIT_COMMAND;
  return [substituteVariables(base, ctx).trim(), shellQuote(file)].join(" ");
}

/** The code lens commands that run a native charmi in a terminal (test, bench, audit). */
export const NATIVE_LENS_COMMANDS: readonly string[] = ["charmi.runTest", "charmi.runTests", "charmi.runBench", "charmi.audit"];
/** The command a relabelled lens runs under the bundled server: it explains, it does not run anything (D-2462). */
export const NEEDS_NATIVE_COMMAND = "charmi.needsNativeCharmi";
export const NEEDS_NATIVE_SUFFIX = " (needs a native charmi)";

interface LensLike {
  command?: { title: string; command: string; arguments?: unknown[]; tooltip?: string };
}

/**
 * The language server's `initializationOptions`: the target (`charmi.target`, when set) and `fmtPlugins: false` when
 * `charmi.fmtPlugins.enable` is off (the server then publishes no `charmi-fmt` diagnostics, D-3350); undefined when both
 * are the server's defaults.
 */
export function initializationOptions(target: string, fmtPlugins: boolean): Record<string, unknown> | undefined {
  const opts: Record<string, unknown> = {};
  if (target !== "") opts.target = target;
  if (!fmtPlugins) opts.fmtPlugins = false;
  return Object.keys(opts).length > 0 ? opts : undefined;
}

/**
 * Under the bundled server (WebAssembly, check only) the Run test / Run bench / audit lenses cannot run: there is no
 * native charmc to type into a terminal.  They stay visible, say "(needs a native charmi)", and their command explains
 * instead of failing in a terminal (D-2462).  Other lenses pass through unchanged.
 */
export function labelBundledLenses<T extends LensLike>(lenses: readonly T[]): T[] {
  return lenses.map((l) => {
    const c = l.command;
    if (c === undefined || !NATIVE_LENS_COMMANDS.includes(c.command)) return l;
    if (c.title.endsWith(NEEDS_NATIVE_SUFFIX)) return l;
    l.command = {
      title: `${c.title}${NEEDS_NATIVE_SUFFIX}`,
      command: NEEDS_NATIVE_COMMAND,
      arguments: [c.command],
      tooltip: "The bundled WebAssembly server only checks; install charmi (or set charmi.server.command) to run tests and audits.",
    };
    return l;
  });
}
