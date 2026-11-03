// How the Charmi language server is launched: settings -> command/args/cwd/env.
//
// Pure functions only (no `vscode` import) so they can be unit-tested with
// `bun test` (test/unit/config.test.ts).
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";

export const DEFAULT_COMMAND = "uv";
export const DEFAULT_ARGS: readonly string[] = ["run", "--project", "${workspaceFolder}", "python", "-m", "charmi0.lsp"];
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
  /**
   * Set when `charmi.server.args` are the defaults: they run the server from
   * the project `${workspaceFolder}` stands for (resolved here), which must
   * therefore be a charmi checkout. Anything else would make `uv run
   * --project` create a virtual environment and lock file in some unrelated
   * project before failing.
   */
  requiredCheckout?: string;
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

/** True if `dir` is a charmi checkout (it contains the charmi0 package). */
export function isCharmiRoot(dir: string): boolean {
  try {
    return fs.statSync(path.join(dir, "charmi0", "__init__.py")).isFile();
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
 * directory. The server must run from the repository root, because
 * `python -m charmi0.lsp` imports the compiler from the working directory.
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
 * Resolve a bare command name against PATH (and PATHEXT on Windows). For the
 * default `uv`, also try the standard install locations, because an editor
 * started from a desktop launcher often lacks ~/.local/bin on its PATH.
 * Paths (anything containing a separator) and unresolvable names are
 * returned unchanged; spawning then reports the error.
 */
export function resolveCommand(
  command: string,
  env: NodeJS.ProcessEnv,
  home: string = os.homedir(),
  platform: NodeJS.Platform = process.platform,
): string {
  if (command.includes("/") || (platform === "win32" && command.includes("\\"))) return command;
  const exts = platform === "win32" ? (env.PATHEXT ?? ".EXE;.CMD;.BAT").split(";").filter((e) => e !== "") : [""];
  const sep = platform === "win32" ? ";" : ":";
  const dirs = (env.PATH ?? env.Path ?? "").split(sep).filter((d) => d !== "");
  if (command === DEFAULT_COMMAND) {
    dirs.push(path.join(home, ".local", "bin"), path.join(home, ".cargo", "bin"));
  }
  for (const d of dirs) {
    for (const e of exts) {
      const candidate = path.join(d, command + e);
      if (isExecutableFile(candidate)) return candidate;
    }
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
  const command = resolveCommand(sub(rawCommand), env, ctx.home);
  const launch: ServerLaunch = { command, args, cwd: sub(rawCwd), env };
  if (isDefaultArgs(settings.args)) launch.requiredCheckout = sub("${workspaceFolder}");
  return launch;
}

/** Shown when the default settings would run the server outside a charmi checkout. */
export const NO_CHECKOUT_PROBLEM =
  "no charmi checkout found: the default charmi.server.args run `uv run --project ${workspaceFolder} python -m charmi0.lsp`, " +
  "which needs ${workspaceFolder} to be the charmi repository (the folder containing charmi0/), but no workspace folder or " +
  "active file is inside one. Open the charmi repository (or a folder in it), or set charmi.server.args to run the server " +
  'from your checkout, e.g. ["run", "--project", "/path/to/charmi", "python", "/path/to/charmi/charmi0/lsp/launch.py"]';

/** A problem that makes launching pointless, phrased for the user; undefined if none. */
export function launchProblem(launch: ServerLaunch): string | undefined {
  if (launch.requiredCheckout !== undefined && !isCharmiRoot(launch.requiredCheckout)) return NO_CHECKOUT_PROBLEM;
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
    const hint = launch.command === DEFAULT_COMMAND ? "install uv (https://docs.astral.sh/uv/) or " : "";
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

/** The default `charmi.test.command`: the repository's `charmi0 test`. */
export const DEFAULT_TEST_COMMAND = "uv run --project ${workspaceFolder} charmi0 test";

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

export const DEFAULT_AUDIT_COMMAND = "uv run --project ${workspaceFolder} charmi0 audit";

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
