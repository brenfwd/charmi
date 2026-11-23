// A minimal stdio LSP server for the extension smoke test (bundle.test.ts).
// Logs every received method name, one per line, to $FAKE_LSP_LOG; answers
// initialize/shutdown; publishes one diagnostic for every opened document
// (or, with $FAKE_LSP_CRASH_ON_OPEN set, exits with status 1 instead);
// advertises document formatting, logs `client-formatting yes|no` (whether
// the client advertised it) and answers `textDocument/formatting` with one
// edit replacing line 0 by `formatted\n` (phase 5.2). With
// $FAKE_LSP_HANG set it never answers anything (a server stuck in startup),
// and logs `pid <n>` when it starts.
import * as fs from "node:fs";

const logFile = process.env.FAKE_LSP_LOG ?? "/dev/null";
const hang = Boolean(process.env.FAKE_LSP_HANG);
let buf = Buffer.alloc(0);
if (hang) {
  fs.appendFileSync(logFile, `pid ${process.pid}\n`);
  setInterval(() => {}, 1000); // stay alive even after stdin closes ...
  setTimeout(() => process.exit(0), 120000); // ... but never leak past a failed test run
}

function send(msg: object): void {
  const body = Buffer.from(JSON.stringify({ jsonrpc: "2.0", ...msg }), "utf8");
  process.stdout.write(`Content-Length: ${body.length}\r\n\r\n`);
  process.stdout.write(body);
}

function handle(msg: { id?: number | string; method?: string; params?: any }): void {
  if (msg.method === undefined) return; // a response to a server->client request
  fs.appendFileSync(logFile, msg.method + "\n");
  if (hang) return;
  switch (msg.method) {
    case "initialize":
      fs.appendFileSync(
        logFile,
        `client-formatting ${msg.params?.capabilities?.textDocument?.formatting !== undefined ? "yes" : "no"}\n`,
      );
      send({
        id: msg.id,
        result: {
          capabilities: {
            textDocumentSync: 1,
            documentFormattingProvider: true,
            documentRangeFormattingProvider: true,
            codeLensProvider: { resolveProvider: false },
          },
          serverInfo: { name: "fake-charmi-lsp", version: "0" },
        },
      });
      return;
    case "textDocument/didOpen":
      if (process.env.FAKE_LSP_CRASH_ON_OPEN) process.exit(1);
      send({
        method: "textDocument/publishDiagnostics",
        params: {
          uri: msg.params.textDocument.uri,
          diagnostics: [
            {
              range: { start: { line: 0, character: 3 }, end: { line: 0, character: 7 } },
              severity: 1,
              code: "T0001",
              source: "charmi",
              message: "fake diagnostic",
            },
          ],
        },
      });
      return;
    case "textDocument/formatting":
      send({
        id: msg.id,
        result: [{ range: { start: { line: 0, character: 0 }, end: { line: 1, character: 0 } }, newText: "formatted\n" }],
      });
      return;
    case "textDocument/codeLens": {
      const range = { start: { line: 0, character: 0 }, end: { line: 0, character: 1 } };
      send({
        id: msg.id,
        result: [
          { range, command: { title: "Run test", command: "charmi.runTest", arguments: ["a.charmi", "t"] } },
          { range, command: { title: "Run all tests", command: "charmi.runTests", arguments: ["a.charmi"] } },
          { range, command: { title: "Run bench", command: "charmi.runBench", arguments: ["a.charmi", "b"] } },
          { range, command: { title: "2 unsafe (1 macro-made)", command: "charmi.audit", arguments: ["a.charmi"] } },
          { range, command: { title: "Other", command: "charmi.other" } },
        ],
      });
      return;
    }
    case "shutdown":
      send({ id: msg.id, result: null });
      return;
    case "exit":
      process.exit(0);
    default:
      if (msg.id !== undefined) send({ id: msg.id, error: { code: -32601, message: `unhandled ${msg.method}` } });
  }
}

process.stdin.on("data", (chunk: Buffer) => {
  buf = Buffer.concat([buf, chunk]);
  for (;;) {
    const sep = buf.indexOf("\r\n\r\n");
    if (sep < 0) return;
    const m = /Content-Length: *(\d+)/i.exec(buf.subarray(0, sep).toString("ascii"));
    if (m === null) throw new Error("missing Content-Length");
    const len = Number(m[1]);
    if (buf.length < sep + 4 + len) return;
    const body = buf.subarray(sep + 4, sep + 4 + len).toString("utf8");
    buf = buf.subarray(sep + 4 + len);
    handle(JSON.parse(body));
  }
});
process.stdin.on("end", () => {
  if (!hang) process.exit(0);
});
