// package.json contributions and language-configuration.json behave as intended.
import { describe, expect, test } from "bun:test";
import * as fs from "node:fs";
import * as path from "node:path";

const ROOT = path.resolve(import.meta.dir, "..", "..");
const read = (p: string) => JSON.parse(fs.readFileSync(path.join(ROOT, p), "utf8"));
const pkg = read("package.json");
const langConf = read("language-configuration.json");

describe("package.json", () => {
  test("language, grammar, snippets and configuration contributions", () => {
    expect(pkg.name).toBe("charmi");
    expect(pkg.main).toBe("./dist/extension.js");
    const lang = pkg.contributes.languages.find((l: any) => l.id === "charmi");
    expect(lang.extensions).toEqual([".charmi"]);
    expect(fs.existsSync(path.join(ROOT, lang.configuration))).toBe(true);
    const grammar = pkg.contributes.grammars.find((g: any) => g.language === "charmi");
    expect(grammar.scopeName).toBe("source.charmi");
    expect(read(grammar.path).scopeName).toBe("source.charmi");
    const snip = pkg.contributes.snippets.find((s: any) => s.language === "charmi");
    expect(fs.existsSync(path.join(ROOT, snip.path))).toBe(true);
    const props = Object.keys(pkg.contributes.configuration.properties).sort();
    expect(props).toEqual([
      "charmi.audit.command",
      "charmi.fmtPlugins.enable",
      "charmi.server.args",
      "charmi.server.bundled",
      "charmi.server.command",
      "charmi.server.cwd",
      "charmi.server.enable",
      "charmi.server.env",
      "charmi.target",
      "charmi.test.command",
      "charmi.trace.server",
    ]);
    const cmds = pkg.contributes.commands.map((c: any) => c.command).sort();
    // The test code lenses' commands (phase 5a, decisions D-218) and the audit lens's (phase 7b, D-437).
    expect(cmds).toEqual(["charmi.audit", "charmi.restartServer", "charmi.runBench", "charmi.runTest", "charmi.runTests",
      "charmi.showServerOutput"]);
    expect(pkg.contributes.configuration.properties["charmi.test.command"].default).toBe(
      "charmc test",
    );
    expect(pkg.activationEvents).toContain("onLanguage:charmi");
    // Phase 5.2 (decisions D-314): the server formats; VS Code's own "Format
    // Document" / "Format Selection" and format-on-save use it with no setup.
    expect(pkg.contributes.configurationDefaults).toEqual({
      "[charmi]": {
        "editor.defaultFormatter": "charmi.charmi",
        "editor.formatOnSave": true,
        "editor.tabSize": 4,
        "editor.insertSpaces": true,
      },
    });
    expect(`${pkg.publisher}.${pkg.name}`).toBe("charmi.charmi");
    expect(pkg.description).toContain("formatting");
    expect(pkg.contributes.semanticTokenModifiers.map((m: any) => m.id)).toEqual(["linear"]);
  });

  test("the server's semantic token modifiers are declared or standard", () => {
    const src = fs.readFileSync(path.join(ROOT, "..", "..", "charmc", "src", "lsp", "features.charmi"), "utf8");
    const m = /TOKEN_MODIFIERS: \[\d+\]\[\]u8 = \[([^\]]*)\]/.exec(src);
    if (m === null) return; // server not present / legend moved: nothing to compare
    const standard = new Set(["declaration", "definition", "readonly", "static", "deprecated", "abstract", "async",
      "modification", "documentation", "defaultLibrary"]);
    const declared = new Set(pkg.contributes.semanticTokenModifiers.map((x: any) => x.id));
    const mods = [...m[1].matchAll(/"([^"]+)"/g)].map((x) => x[1]);
    // `mutable` is not standard either, but VS Code's default themes ignore it; only `linear` is ours to describe.
    const unknown = mods.filter((x) => !standard.has(x) && !declared.has(x) && x !== "mutable");
    expect(unknown).toEqual([]);
  });
});

describe("language-configuration.json", () => {
  const re = (s: string) => new RegExp(s);
  const inc = re(langConf.indentationRules.increaseIndentPattern);
  const dec = re(langConf.indentationRules.decreaseIndentPattern);

  test("comments, brackets, auto-closing pairs", () => {
    expect(langConf.comments.lineComment).toBe("//");
    expect(langConf.comments.blockComment).toBeUndefined(); // spec 2: no block comments
    expect(langConf.brackets).toEqual([["{", "}"], ["[", "]"], ["(", ")"]]);
    const pairs = langConf.autoClosingPairs.map((p: any) => p.open + p.close);
    expect(pairs).toEqual(["{}", "[]", "()", '""', "''"]);
  });

  test("indentation rules", () => {
    for (const l of ["fn f() i32 {", "    if x {   // why", "const P = linear struct {", "    foo(", "let xs = [", "match v {"]) {
      expect(inc.test(l)).toBe(true);
    }
    for (const l of ["fn f() i32 { 0 }", "// a comment {", "    let s = \"{\"", "let a = f(x)", "}"]) {
      expect(inc.test(l)).toBe(false);
    }
    for (const l of ["}", "    }", "  ) i32 {", "]"]) expect(dec.test(l)).toBe(true);
    for (const l of ["x }", "let a = 1"]) expect(dec.test(l)).toBe(false);
  });

  test("indentation rules take linear time on long lines", () => {
    // VS Code evaluates them synchronously on Enter. The pattern looks at the
    // last opener of each kind only (a run stops at the next bracket of its
    // kind), so a line of thousands of open brackets is not rescanned per
    // bracket (it used to be quadratic: 360 ms at 20k characters).
    const n = 80000;
    const lines = [
      "(".repeat(n) + ")", "{".repeat(n) + "}", "[".repeat(n) + "]", "{" + " ".repeat(n) + "}",
      "({[ ".repeat(n / 4) + ")}]", "\t".repeat(n / 2) + "{" + "\t".repeat(n / 2) + "}",
    ];
    // No time bound: a quadratic rule would take minutes here, and bun's test timeout reports that as hung.
    for (const l of lines) {
      inc.test(l);
      dec.test(l);
    }
    // Same answers as before for the bracket/comment/string cases.
    expect(inc.test("foo({ // {")).toBe(true);
    expect(inc.test("a ( b ) (")).toBe(true);
    expect(inc.test("({ a })")).toBe(false);
    expect(inc.test("a ( b ( c ) ")).toBe(false);
    expect(inc.test("    let s = \"{\" + f(")).toBe(true);
  });

  test("Enter in a /// doc comment continues it", () => {
    const rule = langConf.onEnterRules[0];
    expect(rule.action.appendText).toBe("/// ");
    const before = re(rule.beforeText);
    expect(before.test("    /// Returns the id")).toBe(true);
    expect(before.test("//// not a doc comment")).toBe(false);
    expect(before.test("// plain")).toBe(false);
  });

  test("word pattern keeps builtins, suffixed literals and identifiers whole", () => {
    const words = (s: string) => [...s.matchAll(new RegExp(langConf.wordPattern, "g"))].map((m) => m[0]);
    expect(words("@compile_error(x)")).toEqual(["@compile_error", "x"]);
    expect(words("let n = 0x7fu8 +% 1.5e10f32")).toEqual(["let", "n", "0x7fu8", "1.5e10f32"]);
    expect(words("self.items_len")).toEqual(["self", "items_len"]);
    expect(words("t.0.1")).toEqual(["t", "0.1"]); // like VS Code's default pattern for numbers
  });
});
