// End to end: the bundled server (dist/server/charmc.wasm, built by `bun run
// bundle-server`) under dist/wasm-host.js answers diagnostics and hover on a
// small file, launched exactly as the extension launches it (resolveServer's
// bundled launch; decisions D-2110, D-2111).  Skipped when dist/server is not
// built or no Node is found (findNode): the host needs Node's WASI, which VS
// Code's own Node provides.
import { describe, expect, test } from "bun:test";
import * as cp from "node:child_process";
import * as fs from "node:fs";
import * as os from "node:os";
import * as path from "node:path";
import { findBundledServer, resolveCommand, resolveServer, wasiNodeArgs } from "../../src/config";

const ROOT = path.resolve(import.meta.dir, "..", "..");
/** A Node with `node:wasi` (Bun's WASI cannot poll stdin): $CHARMI_NODE, `node` on PATH, else uv's Node wheel. */
function findNode(): string | undefined {
  if (process.env.CHARMI_NODE) return process.env.CHARMI_NODE;
  // (`bun run` puts a `node` shim on PATH that is Bun: it fails `node --version`.)
  const onPath = resolveCommand("node", process.env);
  if (path.isAbsolute(onPath) && /^v\d/.test(cp.spawnSync(onPath, ["--version"], { encoding: "utf8" }).stdout ?? "")) return onPath;
  const r = cp.spawnSync(
    "uv",
    ["run", "--no-project", "--with", "nodejs-wheel-binaries==22.12.0", "python", "-c",
      "import nodejs_wheel, os; print(os.path.join(os.path.dirname(nodejs_wheel.__file__), 'bin', 'node'))"],
    { encoding: "utf8", timeout: 120000 },
  );
  const p = r.status === 0 ? r.stdout.trim() : "";
  return p !== "" && fs.existsSync(p) ? p : undefined;
}
const node = fs.existsSync(path.join(ROOT, "dist", "server", "charmc.wasm")) ? findNode() : undefined;
const nodeVersion = node !== undefined ? cp.execFileSync(node, ["--version"], { encoding: "utf8" }).trim().slice(1) : "";
const found = node !== undefined ? findBundledServer(ROOT, node) : undefined;
// The flags are those of the Node that runs the host, not of the test runner's.
const bundled = found !== undefined ? { ...found, nodeArgs: wasiNodeArgs(nodeVersion) } : undefined;
const bundleSource =
  bundled !== undefined && fs.existsSync(path.join(ROOT, "dist", "server", "version.json"))
    ? (JSON.parse(fs.readFileSync(path.join(ROOT, "dist", "server", "version.json"), "utf8")).source as string | undefined)
    : undefined;

const SOURCE = `fn add(a: i32, b: i32) i32 { a + b }

pub fn main() void {
    let x = add(1, 2)
    let y: bool = x
}
`;

/** A tiny LSP client over the server's stdio. */
class Client {
  private buf = Buffer.alloc(0);
  private waiters: { pred: (m: any) => boolean; resolve: (m: any) => void }[] = [];
  private seen: any[] = [];
  constructor(private proc: cp.ChildProcessWithoutNullStreams) {
    proc.stdout.on("data", (d: Buffer) => this.onData(d));
  }
  private onData(d: Buffer): void {
    this.buf = Buffer.concat([this.buf, d]);
    for (;;) {
      const end = this.buf.indexOf("\r\n\r\n");
      if (end < 0) return;
      const len = Number(/content-length:\s*(\d+)/i.exec(this.buf.subarray(0, end).toString())?.[1]);
      if (this.buf.length < end + 4 + len) return;
      const msg = JSON.parse(this.buf.subarray(end + 4, end + 4 + len).toString("utf8"));
      this.buf = this.buf.subarray(end + 4 + len);
      const w = this.waiters.findIndex((x) => x.pred(msg));
      if (w >= 0) this.waiters.splice(w, 1)[0].resolve(msg);
      else this.seen.push(msg);
    }
  }
  send(method: string, params: unknown, id?: number): void {
    const body = Buffer.from(JSON.stringify({ jsonrpc: "2.0", method, params, ...(id !== undefined ? { id } : {}) }));
    this.proc.stdin.write(`Content-Length: ${body.length}\r\n\r\n`);
    this.proc.stdin.write(body);
  }
  wait(pred: (m: any) => boolean, ms = 60000): Promise<any> {
    const i = this.seen.findIndex(pred);
    if (i >= 0) return Promise.resolve(this.seen.splice(i, 1)[0]);
    return new Promise((resolve, reject) => {
      const t = setTimeout(() => reject(new Error("timed out waiting for the bundled server")), ms);
      this.waiters.push({ pred, resolve: (m) => (clearTimeout(t), resolve(m)) });
    });
  }
}

describe.skipIf(bundled === undefined)("the bundled wasm server", () => {
  test("answers diagnostics and hover on a small file", async () => {
    const dir = fs.mkdtempSync(path.join(os.tmpdir(), "charmi-wasm-server-"));
    const file = path.join(dir, "hello.charmi");
    fs.writeFileSync(file, SOURCE);
    const { launch, source } = resolveServer({}, { workspaceFolder: dir, env: { PATH: "" }, home: dir }, bundled);
    expect(source).toBe("bundled");
    const proc = cp.spawn(launch.command, launch.args, { cwd: launch.cwd, env: { ...process.env, ...launch.env } });
    const stderr: string[] = [];
    proc.stderr.on("data", (d: Buffer) => stderr.push(d.toString()));
    const c = new Client(proc);
    try {
      const uri = `file://${file}`;
      c.send("initialize", { processId: process.pid, rootUri: `file://${dir}`, capabilities: {} }, 1);
      const init = await c.wait((m) => m.id === 1);
      expect(init.result.capabilities.hoverProvider).toBeTruthy();
      c.send("initialized", {});
      c.send("textDocument/didOpen", { textDocument: { uri, languageId: "charmi", version: 1, text: SOURCE } });
      const diags = await c.wait((m) => m.method === "textDocument/publishDiagnostics" && m.params.uri === uri);
      // `let y: bool = x` (x: i32) is a type mismatch on line 4
      expect(diags.params.diagnostics.length).toBeGreaterThan(0);
      expect(diags.params.diagnostics.some((d: any) => d.range.start.line === 4)).toBe(true);
      c.send("textDocument/hover", { textDocument: { uri }, position: { line: 3, character: 13 } }, 2);
      const hover = await c.wait((m) => m.id === 2);
      expect(JSON.stringify(hover.result.contents)).toContain("fn add(a: i32, b: i32) i32");
      if (bundleSource === "tree") {
        // Tree-built charmc.wasm normalizes Windows drive URIs under WASI (D-2461):
        // uri_to_path maps file:///C%3A/... and file:///c:/... to /c/..., which relatedInformation emits via path_to_uri.
        const winSrc = "const L = linear struct { v: i32 }\npub fn f() i32 {\n    let a = L { v: 1 }\n    let b = a\n    let c = a\n    b.v + c.v\n}\n";
        for (const winUri of ["file:///C%3A/proj/win.charmi", "file:///d:/proj/win2.charmi"]) {
          const want = winUri.includes("C%3A") ? "file:///c/proj/win.charmi" : "file:///d/proj/win2.charmi";
          c.send("textDocument/didOpen", { textDocument: { uri: winUri, languageId: "charmi", version: 1, text: winSrc } });
          const wd = await c.wait((m) => m.method === "textDocument/publishDiagnostics" && m.params.uri === winUri);
          expect(wd.params.diagnostics.length).toBeGreaterThan(0);
          expect(wd.params.diagnostics[0].relatedInformation?.[0]?.location?.uri).toBe(want);
        }
      }
      c.send("shutdown", null, 3);
      await c.wait((m) => m.id === 3);
      c.send("exit", null);
      const code = await new Promise<number | null>((r) => proc.once("exit", (status) => r(status)));
      expect(code).toBe(0);
    } catch (err) {
      throw new Error(`${err}\nserver stderr:\n${stderr.join("")}`);
    } finally {
      proc.kill();
      fs.rmSync(dir, { recursive: true, force: true });
    }
  }, 120000);
});
