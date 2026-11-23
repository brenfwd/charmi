// Snippets expand (with their default placeholder values) to code the real
// compiler accepts: `charmc check` must report nothing for snippets of
// implemented features, and no syntax error (S0xx) for snippets of features
// that later phases implement (enum, match, for, defer).
import { afterAll, describe, expect, test } from "bun:test";
import { spawnSync } from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { checkoutCharmc } from "../../src/config";

const ROOT = path.resolve(import.meta.dir, "..", "..");
const REPO = path.resolve(ROOT, "..", "..");
const snippets: Record<string, { prefix: string; body: string[]; description: string }> = JSON.parse(
  fs.readFileSync(path.join(ROOT, "snippets", "charmi.json"), "utf8"),
);
const tmp = fs.mkdtempSync(path.join(os.tmpdir(), "charmi-snippets-"));
afterAll(() => fs.rmSync(tmp, { recursive: true, force: true }));

/** Expand a snippet body the way VS Code does when every placeholder keeps its default. */
export function expand(body: string[]): string {
  const values = new Map<string, string>();
  // `\$` is a literal `$` (a `quote` splice in the snippet text).
  let text = body.join("\n").replace(/\\\$/g, "\u0000");
  // ${N:default} (no nesting in our snippets) and ${N|a,b|} define values; $N / ${N} mirror them.
  text = text.replace(/\$\{(\d+):([^}]*)\}|\$\{(\d+)\|([^|]*)\|\}|\$\{(\d+)\}|\$(\d+)/g, (_m, n1, def, n2, choices, n3, n4) => {
    if (n1 !== undefined) {
      values.set(n1, def);
      return def;
    }
    if (n2 !== undefined) {
      const first = choices.split(",")[0];
      values.set(n2, first);
      return first;
    }
    const n = n3 ?? n4;
    return values.get(n) ?? "";
  });
  return text.replace(/\t/g, "    ").replace(/\u0000/g, "$");
}

const MAIN = "\npub fn main() i32 { 0 }\n";
// How each snippet is embedded in a file, and whether the compiler must accept it fully.
const CASES: Record<string, { wrap: (s: string) => string; full: boolean }> = {
  Function: { wrap: (s) => s + MAIN, full: true },
  "Public function": { wrap: (s) => s + MAIN, full: true },
  Method: { wrap: (s) => `const S = struct {\n    x: i32,\n\n${s}\n}\n${MAIN}`, full: true },
  "Linear struct": {
    wrap: (s) => `${s}\n\npub fn main() i32 {\n    let t = Name.new(7)\n    let v = t.consume()\n    0\n}\n`,
    full: true,
  },
  Struct: { wrap: (s) => s + MAIN, full: true },
  Enum: { wrap: (s) => s + MAIN, full: false },
  // Phase 4g: an interface with a default method, satisfied by a struct.
  Interface: {
    wrap: (s) =>
      `${s}\n\nconst Buf = struct {\n    n: usize,\n    pub fn write(self: &mut Buf, bytes: []u8) usize { bytes.len }\n}\n` +
      `fn twice(comptime W: Writer, w: &mut W) usize { w.write_twice("ab") }\n\n` +
      `pub fn main() i32 {\n    var b = Buf { n: 0 }\n    let n = twice(Buf, &mut b)\n    0\n}\n`,
    full: true,
  },
  "Extern C block": { wrap: (s) => s + MAIN, full: true },
  Main: { wrap: (s) => s + "\n", full: true },
  "Hello world": { wrap: (s) => s + "\n", full: true },
  If: { wrap: (s) => `fn f(cond: bool) void {\n${s}\n}\n${MAIN}`, full: true },
  "If else": { wrap: (s) => `fn f(cond: bool) void {\n${s}\n}\n${MAIN}`, full: true },
  While: { wrap: (s) => `fn f(cond: bool) void {\n${s}\n}\n${MAIN}`, full: true },
  For: { wrap: (s) => `fn f(xs: []u8) void {\n${s}\n}\n${MAIN}`, full: false },
  Loop: { wrap: (s) => `fn f() void {\n${s}\n}\n${MAIN}`, full: true },
  Match: { wrap: (s) => `fn f(value: i32, expr: i32) i32 {\n${s}\n}\n${MAIN}`, full: false },
  "Unsafe block": { wrap: (s) => `fn f() void {\n${s}\n}\n${MAIN}`, full: true },
  "Comptime block": { wrap: (s) => `fn f() i32 {\n${s}\n}\n${MAIN}`, full: true },
  // Phase 4c: a generic's guard (the default condition `T.linear` is false
  // for `u8`, so the `@compile_error` is not evaluated) and an unrolled loop.
  "Comptime if": { wrap: (s) => `fn f(comptime T: type) void {\n${s}\n}\n\npub fn main() i32 {\n    f(u8)\n    0\n}\n`, full: true },
  "Comptime for": {
    wrap: (s) => `const P = struct { x: u8 }\nfn f(comptime T: type) void {\n${s}\n}\n\npub fn main() i32 {\n    f(P)\n    0\n}\n`,
    full: true,
  },
  // Phase 4e: a macro function (comptime-only), called from a constant.
  Quote: { wrap: (s) => `${s}\n\nconst N: usize = twice(quote { x }).len()\n${MAIN}`, full: true },
  Defer: { wrap: (s) => `fn f() void {\n${s}\n}\n${MAIN}`, full: false },
  // Phase 5a: test blocks are checked by `charmc check` (decisions D-211).
  Test: { wrap: (s) => s + MAIN, full: true },
  // Phase 5e: std.str's `fmt`, measured (a lazy `Formatted` value).
  Fmt: {
    wrap: (s) =>
      `import std.str.fmt\n\nfn f(name: []u8, x: f64) usize {\n    ${s}.len()\n}\n${MAIN}`,
    full: true,
  },
  "Expect eq": {
    wrap: (s) => `import std.testing\n\ntest "eq" {\n    let expected: u32 = 1\n    let actual: u32 = 1\n    ${s}\n}\n${MAIN}`,
    full: true,
  },
};

describe("snippets", () => {
  test("required snippets exist (fn, linear struct, extern \"c\", main)", () => {
    const prefixes = Object.values(snippets).map((s) => s.prefix);
    for (const p of ["fn", "linear struct", 'extern "c"', "main"]) expect(prefixes).toContain(p);
  });

  test("every snippet has a test case", () => {
    expect(Object.keys(snippets).sort()).toEqual(Object.keys(CASES).sort());
  });

  test("expansion", () => {
    expect(expand(["fn ${1:name}(${2}) ${3:void} {", "\t$0", "}"])).toBe("fn name() void {\n    \n}");
    expect(expand(["${1|a,b|} $1"])).toBe("a a");
  });

  test("expanded snippets compile with charmc check", () => {
    const files: { name: string; file: string; full: boolean }[] = [];
    Object.entries(snippets).forEach(([name, sn], i) => {
      const file = path.join(tmp, `snippet_${i}.charmi`);
      fs.writeFileSync(file, CASES[name].wrap(expand(sn.body)));
      files.push({ name, file, full: CASES[name].full });
    });
    // charmc checks one file per run (CHARMC, else the checkout's build).
    const charmc = process.env.CHARMC ?? checkoutCharmc(REPO) ?? "charmc";
    let stderr = "";
    for (const f of files) {
      const r = spawnSync(charmc, ["check", "--error-format=short", f.file], { cwd: REPO, encoding: "utf8", timeout: 120000 });
      expect(r.error).toBeUndefined();
      stderr += r.stderr;
    }
    const r = { stderr };
    const diags = r.stderr.split("\n").filter((l) => /: (error|warning)\[[A-Z]\d{4}\]/.test(l));
    const problems: string[] = [];
    for (const f of files) {
      const mine = diags.filter((l) => l.startsWith(f.file + ":"));
      const bad = f.full ? mine : mine.filter((l) => /\[S\d{4}\]/.test(l));
      if (bad.length > 0) problems.push(`${f.name}:\n${fs.readFileSync(f.file, "utf8")}\n${bad.join("\n")}`);
    }
    expect(problems).toEqual([]);
    const unattributed = r.stderr.split("\n").filter((l) => /error\[/.test(l) && !files.some((f) => l.startsWith(f.file)));
    expect(unattributed).toEqual([]);
  }, 120000);
});
