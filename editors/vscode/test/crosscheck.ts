// Differential test: the TextMate grammar against the real charmi lexer.
//
//   bun test/crosscheck.ts [FILE...]
//
// Default inputs: the code blocks of docs/spec/*.md (test/grammar/spec/, kept
// in sync by test/extract-spec-examples.ts), every .charmi file under the
// repository's tests/ directory, and the grammar unit tests in test/grammar/.
// Each file is lexed by charmi (`check --emit-tokens` (via test/lex_json.py, run with uv) and
// tokenized with syntaxes/charmi.tmLanguage.json; then for every lexer token,
// every TextMate token overlapping it must carry a scope of the matching
// family (keyword -> keyword/storage/constant.language, int -> integer
// constant, string -> string, ...), text between lexer tokens must be
// whitespace or a comment (`///` but not `////` a documentation comment), and
// nothing may be scoped `invalid.*`. Files the lexer rejects (S0003-S0006) are
// skipped: those are covered by the invalid-token unit test instead.
import { spawn } from "node:child_process";
import { once } from "node:events";
import * as fs from "node:fs";
import * as path from "node:path";
import { extractSpecBlocks, renderSpecFile, SPEC_OUT_DIR } from "./extract-spec-examples";
import { splitLines, tokenize, type TmToken } from "./tokenize";

const ROOT = path.resolve(import.meta.dir, "..");
const REPO = path.resolve(ROOT, "..", "..");

interface LexToken {
  kind: string;
  text: string;
  line: number;
  start: number;
  end: number;
  lines: number;
  last_end: number;
  suffix: string | null;
  is_byte: boolean;
  is_raw: boolean;
  is_hex: boolean;
  escaped: boolean;
  invalid: boolean;
}

interface LexResult {
  tokens: LexToken[];
  errors: { code: string; line: number; message: string }[];
}

function walk(dir: string, out: string[]): void {
  if (!fs.existsSync(dir)) return;
  for (const e of fs.readdirSync(dir, { withFileTypes: true })) {
    const p = path.join(dir, e.name);
    if (e.isDirectory()) walk(p, out);
    else if (e.name.endsWith(".charmi")) out.push(p);
  }
}

function defaultFiles(): string[] {
  const files: string[] = [];
  walk(SPEC_OUT_DIR, files);
  walk(path.join(REPO, "tests"), files);
  walk(path.join(REPO, "std"), files); // the standard library too
  for (const f of fs.readdirSync(path.join(ROOT, "test", "grammar"))) {
    if (f.endsWith(".charmi")) files.push(path.join(ROOT, "test", "grammar", f));
  }
  return files.sort();
}

// One lex_json.py run's source budget: its JSON is ~25x the source (std/awslc.charmi alone is
// 20 MB of tokens), so the corpus is lexed in batches that each stay far below maxBuffer.
const LEX_BATCH_SOURCE_BYTES = 2 * 1024 * 1024;

function lexBatches(files: string[]): string[][] {
  const batches: string[][] = [];
  let batch: string[] = [];
  let bytes = 0;
  for (const f of files) {
    const size = fs.statSync(f).size;
    if (batch.length > 0 && bytes + size > LEX_BATCH_SOURCE_BYTES) {
      batches.push(batch);
      batch = [];
      bytes = 0;
    }
    batch.push(f);
    bytes += size;
  }
  if (batch.length > 0) batches.push(batch);
  return batches;
}

/** The lexer driver's argv (before the files); `CROSSCHECK_LEX_CMD` (a JSON array) replaces it in tests. */
function lexCommand(): string[] {
  const o = process.env.CROSSCHECK_LEX_CMD;
  return o ? JSON.parse(o) : ["uv", "run", "--project", REPO, "python", path.join(ROOT, "test", "lex_json.py")];
}

/** Milliseconds one lex batch may run before it is killed and reported (`CROSSCHECK_BATCH_TIMEOUT_S`). */
const batchTimeoutMs = () => Number(process.env.CROSSCHECK_BATCH_TIMEOUT_S ?? "900") * 1000;

/**
 * Lexes one batch.  The child's stderr is forwarded live (a `uv` lock wait or a charmi diagnostic shows up
 * instead of a silent hang), and a batch that outlives the timeout is killed with its files named.
 */
async function lexBatch(batch: string[], label: string): Promise<Record<string, LexResult>> {
  const [cmd, ...args] = lexCommand();
  console.error(`crosscheck: lexing ${label}: ${batch.length} files, first ${path.relative(REPO, batch[0])}`);
  const child = spawn(cmd, [...args, ...batch], { cwd: REPO, stdio: ["ignore", "pipe", "inherit"], detached: true });
  const chunks: Buffer[] = [];
  child.stdout.on("data", (c: Buffer) => chunks.push(c));
  let timedOut = false;
  const timer = setTimeout(() => {
    timedOut = true;
    process.kill(-child.pid!, "SIGKILL"); // the whole group: uv, python, charmi
  }, batchTimeoutMs());
  const [code] = (await once(child, "close")) as [number | null];
  clearTimeout(timer);
  if (timedOut) {
    throw new Error(`lexing ${label} timed out after ${batchTimeoutMs() / 1000}s; files: ${batch.join(" ")}`);
  }
  if (code !== 0) throw new Error(`lex_json.py failed (${code}) on ${label}`);
  return JSON.parse(Buffer.concat(chunks).toString("utf8"));
}

async function lexAll(files: string[]): Promise<Record<string, LexResult>> {
  const all: Record<string, LexResult> = {};
  const batches = lexBatches(files);
  for (const [i, batch] of batches.entries()) {
    Object.assign(all, await lexBatch(batch, `batch ${i + 1}/${batches.length}`));
  }
  return all;
}

const has = (t: TmToken, prefix: string) => t.scopes.some((s) => s.startsWith(prefix));
const last = (t: TmToken) => t.scopes[t.scopes.length - 1];
const lastIs = (t: TmToken, ...prefixes: string[]) => prefixes.some((p) => last(t).startsWith(p));

/** Does TextMate token `t` (overlapping lexer token `k`) have an acceptable scope? */
function acceptable(k: LexToken, t: TmToken): boolean {
  switch (k.kind) {
    case "kw":
      if (k.text === "true" || k.text === "false" || k.text === "null") return lastIs(t, "constant.language.");
      // after `.` a keyword is a member name (`T.linear`)
      return lastIs(t, "keyword.", "storage.", "variable.other.member.", "entity.name.function.method.");
    case "ident":
      return lastIs(
        t,
        "variable.",
        "entity.name.",
        "support.type.primitive.",
        "support.type.builtin.",
        "keyword.other.test.",
        "storage.modifier.inline.",
        "storage.modifier.destructure.",
        "keyword.operator.is.",
        "keyword.control.measure.", // `measure { .. }` in a bench block
        "storage.type.distinct.", // `distinct` is a contextual keyword
      );
    case "int":
      return lastIs(t, "constant.numeric.integer.", "entity.name.type.numeric.");
    case "float":
      return lastIs(t, "constant.numeric.float.", "entity.name.type.numeric.");
    case "str":
      if (k.is_raw) return has(t, "string.quoted.other.raw.");
      return has(t, k.is_hex ? "string.quoted.double.hex." : "string.quoted.double.");
    case "char":
      return has(t, k.is_byte ? "string.quoted.single.byte." : "string.quoted.single.char.");
    case "builtin":
      return has(t, "support.function.builtin.") || has(t, "meta.attribute.");
    case "punct":
      // Inside a raw brace group: rule 6's
      // characters are `Punct` tokens, `\\` (rule 4) one escaped backslash.
      if (k.invalid && k.escaped) return lastIs(t, "constant.character.escape.backslash.");
      if (k.invalid) return lastIs(t, "punctuation.other.raw.");
      if (k.escaped) return lastIs(t, "constant.character.escape.brace.");
      return lastIs(t, "keyword.operator.", "punctuation.", "constant.character.escape.dollar.");
    default:
      return false;
  }
}

function fmtTok(t: TmToken): string {
  return `${JSON.stringify(t.text)} [${t.scopes.slice(1).join(" ")}]`;
}

async function checkFile(file: string, lex: LexResult): Promise<string[]> {
  const text = fs.readFileSync(file, "utf8");
  const lines = splitLines(text);
  const tm = await tokenize(text);
  const problems: string[] = [];
  const rel = path.relative(REPO, file);
  const where = (line: number, col: number) => `${rel}:${line + 1}:${col + 1}`;

  // Coverage of each line by lexer tokens: owner[line][col] = token index or -1.
  const owner: Int32Array[] = lines.map((l) => new Int32Array(l.length).fill(-1));
  lex.tokens.forEach((k, idx) => {
    for (let c = k.start; c < k.end; c++) owner[k.line][c] = idx;
    // continuation lines of a multiline raw string (from the `\\` to the end)
    // or hex byte string (to the closing `"` on its last line)
    for (let d = 1; d < k.lines; d++) {
      const ln = lines[k.line + d];
      const from = ln.search(/\S/);
      const to = d === k.lines - 1 ? Math.min(k.last_end, ln.length) : ln.length;
      for (let c = Math.max(from, 0); c < to; c++) owner[k.line + d][c] = idx;
    }
  });

  for (const t of tm) {
    if (has(t, "invalid.")) problems.push(`${where(t.line, t.start)}: invalid scope on ${fmtTok(t)}`);
    const seen = new Set<number>();
    let uncovered = false;
    for (let c = t.start; c < t.end; c++) {
      const o = owner[t.line][c];
      if (o >= 0) seen.add(o);
      else if (!/\s/.test(lines[t.line][c])) uncovered = true;
    }
    for (const o of seen) {
      const k = lex.tokens[o];
      if (!acceptable(k, t)) {
        problems.push(`${where(t.line, t.start)}: lexer ${k.kind} ${JSON.stringify(k.text)} highlighted as ${fmtTok(t)}`);
      }
    }
    if (suffixMismatch(t, seen, lex)) {
      problems.push(`${where(t.line, t.start)}: numeric suffix mismatch on ${fmtTok(t)}`);
    }
    if (uncovered) {
      // Non-token text is a comment; `///` (not `////`) is a doc comment.
      const lineText = lines[t.line];
      const cstart = lineText.indexOf("//", firstUncovered(owner[t.line], lineText));
      const isDoc = lineText.startsWith("///", cstart) && !lineText.startsWith("////", cstart);
      const want = isDoc ? "comment.line.documentation." : "comment.line.double-slash.";
      if (!has(t, want)) problems.push(`${where(t.line, t.start)}: expected ${want.slice(0, -1)} on ${fmtTok(t)}`);
    }
  }
  return problems;
}

function firstUncovered(own: Int32Array, line: string): number {
  for (let c = 0; c < line.length; c++) if (own[c] < 0 && !/\s/.test(line[c])) return c;
  return 0;
}

/** A TM token scoped as a numeric suffix must be exactly the lexer token's suffix. */
function suffixMismatch(t: TmToken, seen: Set<number>, lex: LexResult): boolean {
  if (!lastIs(t, "entity.name.type.numeric.")) return false;
  for (const o of seen) {
    const k = lex.tokens[o];
    if ((k.kind !== "int" && k.kind !== "float") || k.suffix !== t.text) return true;
  }
  return false;
}

async function main(): Promise<number> {
  const args = process.argv.slice(2);
  // The committed spec examples must match docs/spec/*.md.
  for (const b of extractSpecBlocks()) {
    const p = path.join(SPEC_OUT_DIR, b.file);
    if (!fs.existsSync(p) || fs.readFileSync(p, "utf8") !== renderSpecFile(b)) {
      console.error(`${path.relative(ROOT, p)} is out of date with docs/spec/*.md: run \`bun run spec-examples\``);
      return 1;
    }
  }
  const files = (args.length > 0 ? args : defaultFiles()).map((f) => path.resolve(f));
  const lexed = await lexAll(files);
  let checked = 0;
  let skipped = 0;
  let failures = 0;
  for (const f of files) {
    const lex = lexed[f];
    const lexErrors = lex.errors.filter((e) => /^S000[2-7]$/.test(e.code));
    if (lexErrors.length > 0) {
      skipped++;
      continue;
    }
    checked++;
    const problems = await checkFile(f, lex);
    for (const p of problems) console.error(p);
    if (problems.length > 0) failures++;
  }
  console.log(`crosscheck: ${checked} files checked, ${skipped} skipped (lexer errors), ${failures} with problems`);
  return failures > 0 ? 1 : 0;
}

process.exit(await main());
