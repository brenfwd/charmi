// Unit tests for src/config.ts (server launch resolution). Run: bun test test/unit
import { afterAll, describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import {
  type BundledServer,
  bundledNote,
  buildServerLaunch,
  buildAuditCommand,
  findBundledServer,
  resolveServer,
  wasiNodeArgs,
  buildTestCommand,
  DEFAULT_AUDIT_COMMAND,
  DEFAULT_ARGS,
  DEFAULT_COMMAND,
  DEFAULT_TEST_COMMAND,
  describeLaunch,
  findCharmiCheckout,
  findCharmiRoot,
  initializationOptions,
  launchProblem,
  checkoutCharmc,
  pickWorkspaceFolder,
  resolveCommand,
  shellQuote,
  substituteVariables,
} from "../../src/config";

const REPO = path.resolve(import.meta.dir, "..", "..", "..", "..");
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "charmi-vscode-"));
afterAll(() => fs.rmSync(tmp, { recursive: true, force: true }));

function mkdirp(...parts: string[]): string {
  const p = path.join(tmp, ...parts);
  fs.mkdirSync(p, { recursive: true });
  return p;
}

function fakeCheckout(name: string): string {
  const root = mkdirp(name);
  mkdirp(name, "charmc");
  fs.writeFileSync(path.join(root, "charmc", "charmi.toml"), "");
  mkdirp(name, "tests", "run");
  return root;
}

function executable(dir: string, name: string): string {
  fs.mkdirSync(dir, { recursive: true });
  const p = path.join(dir, name);
  fs.writeFileSync(p, "#!/bin/sh\nexit 0\n");
  fs.chmodSync(p, 0o755);
  return p;
}

describe("substituteVariables", () => {
  const ctx = { workspaceFolder: "/work/charmi", env: { FOO: "bar" }, home: "/home/me" };
  test("expands the supported variables", () => {
    expect(substituteVariables("${workspaceFolder}/x", ctx)).toBe("/work/charmi/x");
    expect(substituteVariables("${workspaceRoot}", ctx)).toBe("/work/charmi");
    expect(substituteVariables("${workspaceFolderBasename}", ctx)).toBe("charmi");
    expect(substituteVariables("${userHome}/.local", ctx)).toBe("/home/me/.local");
    expect(substituteVariables("a${pathSeparator}b", ctx)).toBe(`a${path.sep}b`);
    expect(substituteVariables("${env:FOO}-${env:MISSING}", ctx)).toBe("bar-");
  });
  test("leaves unknown and unresolvable variables alone", () => {
    expect(substituteVariables("${nope}", ctx)).toBe("${nope}");
    expect(substituteVariables("${workspaceFolder}", { env: {}, home: "/h" })).toBe("${workspaceFolder}");
  });
});

describe("pickWorkspaceFolder", () => {
  const root = fakeCheckout("repo");
  const other = mkdirp("elsewhere");
  test("a workspace folder that is a checkout", () => {
    expect(pickWorkspaceFolder([root])).toBe(root);
  });
  test("a folder inside a checkout maps to the checkout root", () => {
    expect(pickWorkspaceFolder([path.join(root, "tests", "run")])).toBe(root);
    expect(findCharmiRoot(path.join(root, "tests"))).toBe(root);
  });
  test("prefers a checkout over an earlier unrelated folder", () => {
    expect(pickWorkspaceFolder([other, root])).toBe(root);
  });
  test("falls back to the active file's checkout, then the first folder, then the file's directory", () => {
    const file = path.join(root, "tests", "run", "a.charmi");
    expect(pickWorkspaceFolder([other], file)).toBe(root);
    expect(pickWorkspaceFolder([other])).toBe(other);
    expect(pickWorkspaceFolder([], path.join(other, "b.charmi"))).toBe(other);
    expect(pickWorkspaceFolder([])).toBeUndefined();
  });
  test("the real repository is recognised", () => {
    expect(pickWorkspaceFolder([path.join(REPO, "tests")])).toBe(REPO);
  });
  test("findCharmiCheckout finds only checkouts", () => {
    expect(findCharmiCheckout([other])).toBeUndefined();
    expect(findCharmiCheckout([other], path.join(other, "b.charmi"))).toBeUndefined();
    expect(findCharmiCheckout([other], path.join(root, "tests", "a.charmi"))).toBe(root);
    expect(findCharmiCheckout([other, root])).toBe(root);
  });
});

describe("resolveCommand", () => {
  const bin = mkdirp("bin");
  const tool = executable(bin, "charmi-fake-tool");
  test("finds a bare name on PATH", () => {
    expect(resolveCommand("charmi-fake-tool", { PATH: `/nonexistent:${bin}` }, "/h", "linux")).toBe(tool);
  });
  test("returns paths and unknown names unchanged", () => {
    expect(resolveCommand("./x/uv", { PATH: bin }, "/h", "linux")).toBe("./x/uv");
    expect(resolveCommand("no-such-tool-xyz", { PATH: bin }, "/h", "linux")).toBe("no-such-tool-xyz");
  });
  test("charmc is also looked up in ~/.local/bin, then in the checkout's builds (D-1458)", () => {
    const home = mkdirp("home");
    const co = fakeCheckout("repo-builds");
    expect(resolveCommand("charmc", { PATH: "" }, home, "linux", co)).toBe("charmc");
    const hashed = executable(path.join(co, "build", "charmc", "abc123"), "charmc");
    expect(checkoutCharmc(co)).toBe(hashed);
    expect(resolveCommand("charmc", { PATH: "" }, home, "linux", co)).toBe(hashed);
    const dev = executable(path.join(co, "build", "dev"), "charmc");
    fs.utimesSync(dev, new Date(), new Date(Date.now() + 10000));
    // a newer -O0 dev build does not displace a release build (BC7), but is used when it is the only one
    expect(resolveCommand("charmc", { PATH: "" }, home, "linux", co)).toBe(hashed);
    const devOnly = fakeCheckout("repo-dev-only");
    expect(checkoutCharmc(devOnly)).toBeUndefined();
    const onlyDev = executable(path.join(devOnly, "build", "dev"), "charmc");
    expect(checkoutCharmc(devOnly)).toBe(onlyDev);
    const local = executable(path.join(home, ".local", "bin"), "charmc");
    expect(resolveCommand("charmc", { PATH: "" }, home, "linux", co)).toBe(local);
    // `charmi` (the default, D-2023) finds the same program under its other name
    expect(resolveCommand("charmi", { PATH: "" }, home, "linux", co)).toBe(local);
    const linked = executable(path.join(home, ".local", "bin"), "charmi");
    expect(resolveCommand("charmi", { PATH: "" }, home, "linux", co)).toBe(linked);
  });
  test("non-executable files are skipped", () => {
    const d = mkdirp("noexec");
    fs.writeFileSync(path.join(d, "plain"), "");
    fs.chmodSync(path.join(d, "plain"), 0o644);
    expect(resolveCommand("plain", { PATH: d }, "/h", "linux")).toBe("plain");
  });
});

describe("buildServerLaunch", () => {
  const root = fakeCheckout("repo2");
  const ctx = { workspaceFolder: root, env: { PATH: "", KEEP: "1" }, home: mkdirp("emptyhome") };
  test("defaults: charmi lsp in <root>", () => {
    const l = buildServerLaunch({}, ctx);
    expect(l.command).toBe("charmi"); // not on this PATH, not built in the checkout
    expect(l.args).toEqual(["lsp"]);
    expect(l.cwd).toBe(root);
    expect(l.env.KEEP).toBe("1");
    expect(launchProblem(l)).toBe(
      "cannot find `charmi` on PATH; put charmi on PATH (`export PATH=$PWD/build/bin:$PATH` in the charmi checkout) or set charmi.server.command",
    );
    expect(describeLaunch(l)).toBe(`charmi lsp  (cwd: ${root})`);
    const charmc = executable(mkdirp("charmcbin"), "charmc");
    const found = buildServerLaunch({}, { ...ctx, env: { PATH: path.dirname(charmc) } });
    expect(found.command).toBe(charmc);
    expect(launchProblem(found)).toBeUndefined();
    const built = executable(path.join(root, "build", "dev"), "charmc");
    expect(buildServerLaunch({}, ctx).command).toBe(built);
  });
  test("the package.json defaults equal the built-in defaults", () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(import.meta.dir, "..", "..", "package.json"), "utf8"));
    const props = pkg.contributes.configuration.properties;
    expect(props["charmi.server.command"].default).toBe(DEFAULT_COMMAND);
    expect(props["charmi.server.args"].default).toEqual([...DEFAULT_ARGS]);
    expect(props["charmi.server.cwd"].default).toBe("${workspaceFolder}");
    expect(props["charmi.trace.server"].enum).toEqual(["off", "messages", "verbose"]);
  });
  test("settings override everything; empty strings mean the default", () => {
    const l = buildServerLaunch(
      { command: "/opt/charmi/bin/charmc", args: ["lsp", "--log-file=${workspaceFolderBasename}"], cwd: "", env: { A: "${userHome}" } },
      ctx,
    );
    expect(l.command).toBe("/opt/charmi/bin/charmc");
    expect(l.args).toEqual(["lsp", "--log-file=repo2"]);
    expect(l.cwd).toBe(root);
    expect(l.env.A).toBe(ctx.home);
  });
  test("problems are reported before spawning", () => {
    const noFolder = buildServerLaunch({}, { env: {}, home: "/h" });
    expect(launchProblem(noFolder)).toContain("${workspaceFolder}");
    const badCwd = buildServerLaunch({ cwd: path.join(tmp, "missing") }, ctx);
    expect(launchProblem(badCwd)).toContain("does not exist");
    const notExec = buildServerLaunch({ command: path.join(tmp, "nope", "server") }, ctx);
    expect(launchProblem(notExec)).toContain("not an executable file");
  });
});

// The bundled wasm server and the resolution order (decisions D-2110, D-2111).
describe("resolveServer", () => {
  const root = fakeCheckout("repo3");
  const home = mkdirp("home3");
  const ctx = { workspaceFolder: root, env: { PATH: "" }, home };
  const ext = mkdirp("ext");
  mkdirp("ext", "dist", "server", "std");
  fs.writeFileSync(path.join(ext, "dist", "server", "charmc.wasm"), "\0asm");
  fs.writeFileSync(path.join(ext, "dist", "wasm-host.js"), "");
  fs.writeFileSync(path.join(ext, "dist", "server", "version.json"), JSON.stringify({ commit: "440a58cbcfa91543", dirty: false }));
  const node = executable(mkdirp("nodebin"), "node");
  const bundled = findBundledServer(ext, node) as BundledServer;

  test("findBundledServer reads dist/server and its version", () => {
    expect(bundled).toBeDefined();
    expect(bundled.wasm).toBe(path.join(ext, "dist", "server", "charmc.wasm"));
    expect(bundled.stdlib).toBe(path.join(ext, "dist", "server", "std"));
    expect(bundled.version).toBe("440a58cb");
    expect(findBundledServer(mkdirp("ext-empty"), node)).toBeUndefined();
    expect(bundledNote(bundled)).toContain("using bundled charmi 440a58cb");
    expect(bundledNote(bundled)).toContain("install charmi for full speed and matching diagnostics");
  });
  test("Node 18 needs the WASI flag, Node 20 does not", () => {
    expect(wasiNodeArgs("18.15.0")).toContain("--experimental-wasi-unstable-preview1");
    expect(wasiNodeArgs("20.9.0")).toEqual(["--no-warnings"]);
  });
  test("1. an explicit charmi.server.command wins and is never replaced", () => {
    const r = resolveServer({ command: "/opt/x/charmc" }, ctx, bundled);
    expect(r.source).toBe("setting");
    expect(r.launch.command).toBe("/opt/x/charmc");
    // even when missing: the user's setting is reported, not silently replaced
    expect(resolveServer({ command: "nope-charmi" }, ctx, bundled, "always").source).toBe("setting");
  });
  test("2a. charmi on PATH", () => {
    const onPath = executable(mkdirp("pathbin3"), "charmi");
    const r = resolveServer({}, { ...ctx, env: { PATH: path.dirname(onPath) } }, bundled);
    expect(r.source).toBe("path");
    expect(r.launch.command).toBe(onPath);
  });
  test("2b. the charmi checkout's own build", () => {
    const co = fakeCheckout("repo4");
    const built = executable(path.join(co, "build", "dev"), "charmc");
    const r = resolveServer({}, { ...ctx, workspaceFolder: co }, bundled);
    expect(r.source).toBe("checkout");
    expect(r.launch.command).toBe(built);
  });
  test("3. no native charmi: the bundled server under VS Code's Node", () => {
    const r = resolveServer({}, ctx, bundled);
    expect(r.source).toBe("bundled");
    expect(r.launch.command).toBe(node);
    expect(r.launch.args).toEqual([...bundled.nodeArgs, bundled.host, bundled.wasm, bundled.stdlib, "lsp"]);
    expect(r.launch.env.ELECTRON_RUN_AS_NODE).toBe("1");
    expect(r.launch.cwd).toBe(root);
    expect(launchProblem(r.launch)).toBeUndefined();
  });
  test("a lone file (no workspace folder) runs the bundled server in the home directory", () => {
    const r = resolveServer({}, { env: { PATH: "" }, home }, bundled);
    expect(r.source).toBe("bundled");
    expect(r.launch.cwd).toBe(home);
    expect(launchProblem(r.launch)).toBeUndefined();
  });
  test("charmi.server.bundled: never reports the missing charmi; always skips the native one", () => {
    const never = resolveServer({}, ctx, bundled, "never");
    expect(never.source).toBe("path");
    expect(launchProblem(never.launch)).toContain("cannot find `charmi` on PATH");
    const onPath = executable(mkdirp("pathbin5"), "charmi");
    expect(resolveServer({}, { ...ctx, env: { PATH: path.dirname(onPath) } }, bundled, "always").source).toBe("bundled");
  });
  test("no bundle in the .vsix, or custom args: no fallback", () => {
    expect(resolveServer({}, ctx, undefined).source).toBe("path");
    expect(resolveServer({ args: ["lsp", "--log-file=/tmp/x"] }, ctx, bundled).source).toBe("path");
  });
  test("package.json declares charmi.server.bundled with the same default", () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(import.meta.dir, "..", "..", "package.json"), "utf8"));
    const prop = pkg.contributes.configuration.properties["charmi.server.bundled"];
    expect(prop.default).toBe("fallback");
    expect(prop.enum).toEqual(["fallback", "always", "never"]);
  });
});

describe("buildTestCommand (phase 5a, decisions D-218)", () => {
  const ctx = { workspaceFolder: "/repo", env: { HOME: "/home/u" }, home: "/home/u" };

  test("the default runs charmc test on the file", () => {
    expect(DEFAULT_TEST_COMMAND).toBe("charmc test");
    expect(buildTestCommand(undefined, "/repo/a.charmi", undefined, ctx)).toBe(
      "charmc test /repo/a.charmi",
    );
    expect(buildTestCommand("  ", "/repo/a.charmi", undefined, ctx)).toBe(
      "charmc test /repo/a.charmi",
    );
  });

  test("one test is selected with --filter NAME --exact, quoted for the shell", () => {
    expect(buildTestCommand(undefined, "/repo/a.charmi", "adds", ctx)).toBe(
      "charmc test /repo/a.charmi --filter adds --exact",
    );
    expect(buildTestCommand(undefined, "/my dir/b.charmi", "it's \"odd\"", ctx)).toBe(
      "charmc test '/my dir/b.charmi' --filter 'it'\\''s \"odd\"' --exact",
    );
  });

  test("the setting replaces the command and expands variables", () => {
    expect(buildTestCommand("${userHome}/bin/charmc test -O2", "x.charmi", undefined, ctx)).toBe(
      "/home/u/bin/charmc test -O2 x.charmi",
    );
  });

  test("shellQuote", () => {
    expect(shellQuote("plain-name_1.charmi")).toBe("plain-name_1.charmi");
    expect(shellQuote("two words")).toBe("'two words'");
    expect(shellQuote("a'b")).toBe("'a'\\''b'");
  });
});

describe("buildAuditCommand (phase 7b, decisions D-437)", () => {
  const ctx = { workspaceFolder: "/repo", env: { HOME: "/home/u" }, home: "/home/u" };

  test("the default runs charmc audit on the file", () => {
    expect(DEFAULT_AUDIT_COMMAND).toBe("charmc audit");
    expect(buildAuditCommand(undefined, "/repo/a.charmi", ctx)).toBe("charmc audit /repo/a.charmi");
    expect(buildAuditCommand(" ", "/my dir/b.charmi", ctx)).toBe("charmc audit '/my dir/b.charmi'");
  });

  test("the setting replaces the command and expands variables", () => {
    expect(buildAuditCommand("${userHome}/bin/charmc audit --deny-unsafe", "x.charmi", ctx)).toBe(
      "/home/u/bin/charmc audit --deny-unsafe x.charmi",
    );
  });
});

describe("initializationOptions", () => {
  test("nothing for the defaults", () => {
    expect(initializationOptions("", true)).toBeUndefined();
  });
  test("the target", () => {
    expect(initializationOptions("wasm32-wasi", true)).toEqual({ target: "wasm32-wasi" });
  });
  test("fmt plugin findings turned off (charmi.fmtPlugins.enable)", () => {
    expect(initializationOptions("", false)).toEqual({ fmtPlugins: false });
    expect(initializationOptions("aarch64-linux", false)).toEqual({ target: "aarch64-linux", fmtPlugins: false });
  });
});
