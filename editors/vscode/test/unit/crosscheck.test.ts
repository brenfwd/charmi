// The grammar crosscheck must not hang silently: a stuck lexer batch is killed at the timeout and the
// files it was lexing are named.  Run: bun test test/unit
import { expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import * as path from "node:path";

const CROSSCHECK = path.resolve(import.meta.dir, "..", "crosscheck.ts");
const SAMPLE = path.resolve(import.meta.dir, "..", "grammar", "keywords.charmi");

test("a hung lexer batch times out and names its files", () => {
  const r = spawnSync("bun", [CROSSCHECK, SAMPLE], {
    encoding: "utf8",
    timeout: 60_000, // only stops the test if the fix regresses
    env: {
      ...process.env,
      CROSSCHECK_LEX_CMD: JSON.stringify(["sh", "-c", "sleep 600", "sh"]),
      CROSSCHECK_BATCH_TIMEOUT_S: "1",
    },
  });
  expect(r.signal).toBeNull();
  expect(r.status).not.toBe(0);
  expect(r.stderr).toContain("lexing batch 1/1");
  expect(r.stderr).toContain("timed out after 1s");
  expect(r.stderr).toContain("keywords.charmi");
});
