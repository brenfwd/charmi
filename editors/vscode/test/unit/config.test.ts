// Unit tests for src/config.ts (server launch resolution). Run: bun test test/unit
import { afterAll, describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import {
  buildServerLaunch,
  buildAuditCommand,
  buildTestCommand,
  DEFAULT_AUDIT_COMMAND,
  DEFAULT_ARGS,
  DEFAULT_TEST_COMMAND,
  describeLaunch,
  findCharmiCheckout,
  findCharmiRoot,
  launchProblem,
  NO_CHECKOUT_PROBLEM,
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
  mkdirp(name, "charmi0");
  fs.writeFileSync(path.join(root, "charmi0", "__init__.py"), "");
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
  test("uv is also looked up in ~/.local/bin and ~/.cargo/bin", () => {
    const home = mkdirp("home");
    const uv = executable(path.join(home, ".cargo", "bin"), "uv");
    expect(resolveCommand("uv", { PATH: "" }, home, "linux")).toBe(uv);
    const uv2 = executable(path.join(home, ".local", "bin"), "uv");
    expect(resolveCommand("uv", { PATH: "" }, home, "linux")).toBe(uv2);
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
  test("defaults: uv run --project <root> python -m charmi0.lsp in <root>", () => {
    const l = buildServerLaunch({}, ctx);
    expect(l.command).toBe("uv"); // not on this PATH
    expect(l.args).toEqual(["run", "--project", root, "python", "-m", "charmi0.lsp"]);
    expect(l.cwd).toBe(root);
    expect(l.env.KEEP).toBe("1");
    expect(launchProblem(l)).toBe("cannot find `uv` on PATH; install uv (https://docs.astral.sh/uv/) or set charmi.server.command");
    expect(describeLaunch(l)).toBe(`uv run --project ${root} python -m charmi0.lsp  (cwd: ${root})`);
    const uv = executable(mkdirp("uvbin"), "uv");
    const found = buildServerLaunch({}, { ...ctx, env: { PATH: path.dirname(uv) } });
    expect(found.command).toBe(uv);
    expect(launchProblem(found)).toBeUndefined();
  });
  test("the package.json defaults equal the built-in defaults", () => {
    const pkg = JSON.parse(fs.readFileSync(path.join(import.meta.dir, "..", "..", "package.json"), "utf8"));
    const props = pkg.contributes.configuration.properties;
    expect(props["charmi.server.command"].default).toBe("uv");
    expect(props["charmi.server.args"].default).toEqual([...DEFAULT_ARGS]);
    expect(props["charmi.server.cwd"].default).toBe("${workspaceFolder}");
    expect(props["charmi.trace.server"].enum).toEqual(["off", "messages", "verbose"]);
  });
  test("settings override everything; empty strings mean the default", () => {
    const l = buildServerLaunch(
      { command: "/opt/py/bin/python", args: ["-m", "charmi0.lsp", "--x=${workspaceFolderBasename}"], cwd: "", env: { A: "${userHome}" } },
      ctx,
    );
    expect(l.command).toBe("/opt/py/bin/python");
    expect(l.args).toEqual(["-m", "charmi0.lsp", "--x=repo2"]);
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
  test("the default args need ${workspaceFolder} to be a charmi checkout", () => {
    // Otherwise `uv run --project <folder>` would create .venv/uv.lock in
    // someone else's project before failing.
    const other = mkdirp("someone-elses-project");
    fs.writeFileSync(path.join(other, "pyproject.toml"), '[project]\nname = "x"\nversion = "0.1.0"\n');
    const uv = executable(mkdirp("uvbin2"), "uv");
    const env = { PATH: path.dirname(uv) };
    const foreign = buildServerLaunch({}, { workspaceFolder: other, env, home: "/h" });
    expect(foreign.requiredCheckout).toBe(other);
    expect(launchProblem(foreign)).toBe(NO_CHECKOUT_PROBLEM);
    // The defaults spelled out count as the defaults.
    const spelled = buildServerLaunch({ args: [...DEFAULT_ARGS] }, { workspaceFolder: other, env, home: "/h" });
    expect(launchProblem(spelled)).toBe(NO_CHECKOUT_PROBLEM);
    // Explicit args are trusted (e.g. launch.py, which works from anywhere).
    const custom = buildServerLaunch(
      { args: ["run", "--project", root, "python", path.join(root, "charmi0", "lsp", "launch.py")] },
      { workspaceFolder: other, env, home: "/h" },
    );
    expect(custom.requiredCheckout).toBeUndefined();
    expect(launchProblem(custom)).toBeUndefined();
    expect(launchProblem(buildServerLaunch({}, { workspaceFolder: root, env, home: "/h" }))).toBeUndefined();
    expect(launchProblem(buildServerLaunch({}, { env, home: "/h" }))).toBe(NO_CHECKOUT_PROBLEM);
    expect(fs.readdirSync(other)).toEqual(["pyproject.toml"]);
  });
});

describe("buildTestCommand (phase 5a, decisions D-218)", () => {
  const ctx = { workspaceFolder: "/repo", env: { HOME: "/home/u" }, home: "/home/u" };

  test("the default runs the repository's charmi0 test on the file", () => {
    expect(DEFAULT_TEST_COMMAND).toBe("uv run --project ${workspaceFolder} charmi0 test");
    expect(buildTestCommand(undefined, "/repo/a.charmi", undefined, ctx)).toBe(
      "uv run --project /repo charmi0 test /repo/a.charmi",
    );
    expect(buildTestCommand("  ", "/repo/a.charmi", undefined, ctx)).toBe(
      "uv run --project /repo charmi0 test /repo/a.charmi",
    );
  });

  test("one test is selected with --filter NAME --exact, quoted for the shell", () => {
    expect(buildTestCommand(undefined, "/repo/a.charmi", "adds", ctx)).toBe(
      "uv run --project /repo charmi0 test /repo/a.charmi --filter adds --exact",
    );
    expect(buildTestCommand(undefined, "/my dir/b.charmi", "it's \"odd\"", ctx)).toBe(
      "uv run --project /repo charmi0 test '/my dir/b.charmi' --filter 'it'\\''s \"odd\"' --exact",
    );
  });

  test("the setting replaces the command and expands variables", () => {
    expect(buildTestCommand("${userHome}/bin/charmi0 test -O2", "x.charmi", undefined, ctx)).toBe(
      "/home/u/bin/charmi0 test -O2 x.charmi",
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

  test("the default runs the repository's charmi0 audit on the file", () => {
    expect(DEFAULT_AUDIT_COMMAND).toBe("uv run --project ${workspaceFolder} charmi0 audit");
    expect(buildAuditCommand(undefined, "/repo/a.charmi", ctx)).toBe("uv run --project /repo charmi0 audit /repo/a.charmi");
    expect(buildAuditCommand(" ", "/my dir/b.charmi", ctx)).toBe("uv run --project /repo charmi0 audit '/my dir/b.charmi'");
  });

  test("the setting replaces the command and expands variables", () => {
    expect(buildAuditCommand("${userHome}/bin/charmi0 audit --deny-unsafe", "x.charmi", ctx)).toBe(
      "/home/u/bin/charmi0 audit --deny-unsafe x.charmi",
    );
  });
});
