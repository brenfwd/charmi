// Every keyword of the real lexer (`keyword` in compiler/src/syntax/token.charmi) and every
// keyword of spec section 2 gets a keyword-like scope, so a keyword added to
// the compiler fails here until the grammar knows it.
import { expect, test } from "bun:test";
import * as fs from "node:fs";
import * as path from "node:path";
import { tokenize } from "../tokenize";

const REPO = path.resolve(import.meta.dir, "..", "..", "..", "..");

function lexerKeywords(): string[] {
  const src = fs.readFileSync(path.join(REPO, "compiler", "src", "syntax", "token.charmi"), "utf8");
  const body = /pub fn keyword\([^\n]*\{\n([\s\S]*?)\n\}\n/.exec(src);
  if (body === null) throw new Error("`keyword` not found in compiler/src/syntax/token.charmi");
  return [...body[1].matchAll(/"([a-z_]+)" => \.Kw/g)].map((x) => x[1]);
}

function specKeywords(): string[] {
  const spec = fs.readFileSync(path.join(REPO, "docs", "spec", "02-lexical-structure-and-grammar.md"), "utf8");
  const m = /\*\*Keywords:\*\*\s*`([^`]+)`/.exec(spec);
  if (m === null) throw new Error("keyword list not found in docs/spec/02-lexical-structure-and-grammar.md");
  return m[1].split(/\s+/).filter((k) => k !== "");
}

test("all lexer and spec keywords are highlighted as keywords", async () => {
  const kws = [...new Set([...lexerKeywords(), ...specKeywords(), "quote"])].sort();
  expect(kws.length).toBeGreaterThanOrEqual(35); // 34 in spec 2, plus quote
  const bad: string[] = [];
  for (const kw of kws) {
    const toks = await tokenize(`x ${kw} y\n`);
    const t = toks.find((x) => x.text === kw);
    const scope = t?.scopes[t.scopes.length - 1] ?? "(none)";
    if (!/^(keyword|storage|constant\.language)\./.test(scope)) bad.push(`${kw}: ${scope}`);
  }
  expect(bad).toEqual([]);
});
