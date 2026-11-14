// Unit tests for bundled lens labelling (D-2462), Windows WASI drive preopens and
// URI/path mapping (D-2461), and browser workspace mount URI conversion (D-2463).
import { describe, expect, test } from "bun:test";
import { labelBundledLenses, NEEDS_NATIVE_COMMAND, NEEDS_NATIVE_SUFFIX } from "../../src/config";
import {
  availableDrives,
  wasiUriToWin,
  wasmUriToWeb,
  webMounts,
  webUriToWasm,
  winPathToWasi,
  winUriToWasi,
} from "../../src/wasiPaths";
import { preopens, wasiPath } from "../../src/wasmHost";

describe("labelBundledLenses", () => {
  test("relabels Run test, Run all tests, Run bench and audit lenses, leaves others unchanged", () => {
    const lenses = [
      { command: { title: "Run test", command: "charmi.runTest", arguments: ["a.charmi", "t"] } },
      { command: { title: "Run all tests", command: "charmi.runTests", arguments: ["a.charmi"] } },
      { command: { title: "Run bench", command: "charmi.runBench", arguments: ["a.charmi", "b"] } },
      { command: { title: "3 unsafe (1 macro-made)", command: "charmi.audit", arguments: ["a.charmi"] } },
      { command: { title: "Other", command: "charmi.other", arguments: ["x"] } },
      {},
    ];
    const out = labelBundledLenses(lenses);
    expect(out[0].command?.title).toBe(`Run test${NEEDS_NATIVE_SUFFIX}`);
    expect(out[0].command?.command).toBe(NEEDS_NATIVE_COMMAND);
    expect(out[0].command?.arguments).toEqual(["charmi.runTest"]);
    expect(out[0].command?.tooltip).toContain("bundled WebAssembly server only checks");
    expect(out[1].command?.title).toBe(`Run all tests${NEEDS_NATIVE_SUFFIX}`);
    expect(out[2].command?.title).toBe(`Run bench${NEEDS_NATIVE_SUFFIX}`);
    expect(out[3].command?.title).toBe(`3 unsafe (1 macro-made)${NEEDS_NATIVE_SUFFIX}`);
    expect(out[4].command).toEqual({ title: "Other", command: "charmi.other", arguments: ["x"] });
    expect(out[5].command).toBeUndefined();
    // Idempotent if called twice
    labelBundledLenses(out);
    expect(out[0].command?.title).toBe(`Run test${NEEDS_NATIVE_SUFFIX}`);
  });
});

describe("Windows WASI drive preopens and URI/path mapping", () => {
  const on = (...roots: string[]) => (r: string) => Promise.resolve(roots.includes(r));

  test("availableDrives probes A..Z roots", async () => {
    expect(await availableDrives(on("C:\\", "D:\\", "Z:\\"))).toEqual(["C", "D", "Z"]);
  });

  test("availableDrives does not wait for a probe that never answers, and a failing probe is absent", async () => {
    const probe = (r: string): Promise<boolean> =>
      r === "A:\\" ? new Promise<boolean>(() => {}) : r === "B:\\" ? Promise.reject(new Error("EIO")) : Promise.resolve(r === "C:\\");
    expect(await availableDrives(probe, 1)).toEqual(["C"]);
  });

  test("preopens maps / on POSIX and every available drive on win32 (plus cwd drive)", async () => {
    expect(await preopens("/home/u/proj", "linux")).toEqual({ "/": "/" });
    expect(await preopens("D:\\repo", "win32", on("C:\\", "D:\\"))).toEqual({
      "/c": "C:\\",
      "/d": "D:\\",
    });
    // cwd's drive is always included even if exists() returned false for it
    expect(await preopens("E:\\work", "win32", on("C:\\"))).toEqual({
      "/c": "C:\\",
      "/e": "E:\\",
    });
  });

  test("wasiPath converts Windows paths under win32 and leaves POSIX paths alone", () => {
    expect(wasiPath("C:\\Users\\a\\dist\\server\\std", "win32")).toBe("/c/Users/a/dist/server/std");
    expect(wasiPath("D:/repo/std", "win32")).toBe("/d/repo/std");
    expect(wasiPath("C:", "win32")).toBe("/c");
    expect(wasiPath("/home/a/std", "linux")).toBe("/home/a/std");
  });

  test("winUriToWasi and wasiUriToWin round-trip drive URIs", () => {
    expect(winUriToWasi("file:///c:/Users/x/a.charmi")).toBe("file:///c/Users/x/a.charmi");
    expect(winUriToWasi("file:///C%3A/Users/x/a.charmi")).toBe("file:///c/Users/x/a.charmi");
    expect(winUriToWasi("file:///d%3a")).toBe("file:///d/");
    expect(winUriToWasi("file:///tmp/a.charmi")).toBe("file:///tmp/a.charmi");
    expect(winUriToWasi("untitled:Untitled-1")).toBe("untitled:Untitled-1");

    expect(wasiUriToWin("file:///c/Users/x/a.charmi")).toBe("file:///c%3A/Users/x/a.charmi");
    expect(wasiUriToWin("file:///d")).toBe("file:///d%3A/");
    expect(wasiUriToWin("file:///tmp/a.charmi")).toBe("file:///tmp/a.charmi");
    expect(wasiUriToWin("untitled:Untitled-1")).toBe("untitled:Untitled-1");
  });
});

describe("web workspace mount URI conversion", () => {
  const single = [{ uri: "vscode-vfs://github/o/r", name: "r" }];
  const multi = [
    { uri: "vscode-vfs://github/o/app/", name: "app" },
    { uri: "vscode-vfs://github/o/lib", name: "lib" },
  ];
  const stdUri = "https://example.invalid/ext/dist/server/std";

  test("single-root workspace maps to /workspace and /std", () => {
    expect(webMounts(single, stdUri)).toEqual([
      { prefix: "vscode-vfs://github/o/r", mount: "/workspace" },
      { prefix: stdUri, mount: "/std" },
    ]);
    expect(webUriToWasm("vscode-vfs://github/o/r/src/main.charmi", single, stdUri)).toBe("file:///workspace/src/main.charmi");
    expect(wasmUriToWeb("file:///workspace/src/main.charmi", single, stdUri)).toBe("vscode-vfs://github/o/r/src/main.charmi");
    expect(wasmUriToWeb("file:///std/io.charmi", single, stdUri)).toBe(`${stdUri}/io.charmi`);
    expect(webUriToWasm(`${stdUri}/io.charmi`, single, stdUri)).toBe("file:///std/io.charmi");
    expect(webUriToWasm("untitled:Untitled-1", single, stdUri)).toBe("untitled:Untitled-1");
  });

  test("multi-root workspace maps each folder to /workspaces/<name>", () => {
    expect(webUriToWasm("vscode-vfs://github/o/lib/a.charmi", multi)).toBe("file:///workspaces/lib/a.charmi");
    expect(wasmUriToWeb("file:///workspaces/app/main.charmi", multi)).toBe("vscode-vfs://github/o/app/main.charmi");
  });

  test("folders with one name share one mount: only the first is mapped, and it maps back to itself", () => {
    const same = [
      { uri: "vscode-vfs://github/a/lib", name: "lib" },
      { uri: "vscode-vfs://github/b/lib", name: "lib" },
      { uri: "vscode-vfs://github/o/app", name: "app" },
    ];
    expect(webMounts(same).map((m) => m.mount)).toEqual(["/workspaces/lib", "/workspaces/app"]);
    expect(wasmUriToWeb("file:///workspaces/lib/x.charmi", same)).toBe("vscode-vfs://github/a/lib/x.charmi");
    expect(webUriToWasm("vscode-vfs://github/b/lib/x.charmi", same)).toBe("vscode-vfs://github/b/lib/x.charmi");
  });
});
