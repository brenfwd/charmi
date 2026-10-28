// Tokenize Charmi source with the extension's TextMate grammar, using the same
// engine as VS Code (vscode-textmate + vscode-oniguruma).
//
//   bun test/tokenize.ts FILE.charmi        # print every token with its scopes
//
// Also imported by test/crosscheck.ts.
import * as fs from "node:fs";
import * as path from "node:path";
import * as oniguruma from "vscode-oniguruma";
import * as vsctm from "vscode-textmate";

export interface TmToken {
  line: number; // 0-based
  start: number; // UTF-16 column, inclusive
  end: number; // UTF-16 column, exclusive
  text: string;
  scopes: string[];
}

const ROOT = path.resolve(import.meta.dir, "..");
export const GRAMMAR_PATH = path.join(ROOT, "syntaxes", "charmi.tmLanguage.json");

let grammarPromise: Promise<vsctm.IGrammar> | undefined;

export function loadGrammar(): Promise<vsctm.IGrammar> {
  if (grammarPromise === undefined) {
    grammarPromise = (async () => {
      const wasmPath = require.resolve("vscode-oniguruma/release/onig.wasm");
      const wasm = fs.readFileSync(wasmPath);
      await oniguruma.loadWASM(wasm.buffer.slice(wasm.byteOffset, wasm.byteOffset + wasm.byteLength));
      const registry = new vsctm.Registry({
        onigLib: Promise.resolve({
          createOnigScanner: (sources: string[]) => new oniguruma.OnigScanner(sources),
          createOnigString: (s: string) => new oniguruma.OnigString(s),
        }),
        loadGrammar: async (scopeName: string) => {
          if (scopeName !== "source.charmi") return null;
          const text = fs.readFileSync(GRAMMAR_PATH, "utf8");
          return vsctm.parseRawGrammar(text, GRAMMAR_PATH);
        },
      });
      const grammar = await registry.loadGrammar("source.charmi");
      if (grammar === null) throw new Error("could not load source.charmi");
      return grammar;
    })();
  }
  return grammarPromise;
}

/** Split like VS Code does: on \n, dropping a trailing \r. */
export function splitLines(text: string): string[] {
  return text.split("\n").map((l) => (l.endsWith("\r") ? l.slice(0, -1) : l));
}

export async function tokenize(text: string): Promise<TmToken[]> {
  const grammar = await loadGrammar();
  const out: TmToken[] = [];
  let state = vsctm.INITIAL;
  const lines = splitLines(text);
  for (let i = 0; i < lines.length; i++) {
    const line = lines[i];
    const r = grammar.tokenizeLine(line, state);
    for (const t of r.tokens) {
      const end = Math.min(t.endIndex, line.length);
      if (end <= t.startIndex) continue;
      out.push({ line: i, start: t.startIndex, end, text: line.slice(t.startIndex, end), scopes: t.scopes });
    }
    state = r.ruleStack;
  }
  return out;
}

if (import.meta.main) {
  const file = process.argv[2];
  if (!file) {
    console.error("usage: bun test/tokenize.ts FILE");
    process.exit(2);
  }
  const toks = await tokenize(fs.readFileSync(file, "utf8"));
  for (const t of toks) {
    if (t.text.trim() === "") continue;
    console.log(`${t.line + 1}:${t.start + 1}\t${JSON.stringify(t.text)}\t${t.scopes.slice(1).join(" ")}`);
  }
}
