import { afterAll, describe, expect, spyOn, test } from "bun:test";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { activeWatchCount, waitUntil } from "./vscode-mock";

const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "charmi-vscode-mock-"));
afterAll(() => fs.rmSync(tmp, { recursive: true, force: true }));

describe("waitUntil directory watcher lifecycle", () => {
  test("concurrent waits on one directory share one watcher and dispose it when done", async () => {
    const state = {};
    const flag = path.join(tmp, "shared.txt");
    const watchSpy = spyOn(fs, "watch");
    try {
      const p1 = waitUntil(state, () => fs.existsSync(flag), tmp);
      const p2 = waitUntil(state, () => fs.existsSync(flag), tmp);
      expect(activeWatchCount()).toBe(1);
      expect(watchSpy.mock.calls.length).toBe(1);
      fs.writeFileSync(flag, "ok\n");
      await Promise.all([p1, p2]);
      expect(activeWatchCount()).toBe(0);
    } finally {
      watchSpy.mockRestore();
      fs.rmSync(flag, { force: true });
    }
  });

  test("disposes the watcher when cond throws", async () => {
    const state = {};
    const trigger = path.join(tmp, "throw.txt");
    let calls = 0;
    const p = waitUntil(
      state,
      () => {
        calls += 1;
        if (calls >= 3) throw new Error("boom");
        return false;
      },
      tmp,
    );
    expect(activeWatchCount()).toBe(1);
    fs.writeFileSync(trigger, "1\n");
    await expect(p).rejects.toThrow("boom");
    expect(activeWatchCount()).toBe(0);
    fs.rmSync(trigger, { force: true });
  });

  test("falls back cleanly when fs.watch throws EMFILE and cleans up afterwards", async () => {
    const state = {};
    const flag = path.join(tmp, "emfile.txt");
    const err = Object.assign(new Error("EMFILE: too many open files"), { code: "EMFILE" });
    const watchSpy = spyOn(fs, "watch").mockImplementation(() => {
      throw err;
    });
    try {
      const p = waitUntil(state, () => fs.existsSync(flag), tmp);
      expect(activeWatchCount()).toBe(1);
      fs.writeFileSync(flag, "ok\n");
      await p;
      expect(activeWatchCount()).toBe(0);
    } finally {
      watchSpy.mockRestore();
      fs.rmSync(flag, { force: true });
    }
  });
});
