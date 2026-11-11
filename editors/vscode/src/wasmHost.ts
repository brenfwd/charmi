// The bundled language server's host (decisions D-1960): runs charmc built for
// wasm32-wasi (dist/server/charmc.wasm) under Node's WASI, with the process's
// own stdin/stdout/stderr, so the extension spawns it like a native server:
//
//     node wasm-host.js CHARMC.wasm STDLIB_DIR [charmc args...]
//
// VS Code runs it with its own Node (process.execPath, ELECTRON_RUN_AS_NODE=1).
// The whole file system is preopened at "/" so the paths in the client's
// file:// URIs are the paths charmc opens; CHARMI_STDLIB names the bundled std.
// `wasiImport` rather than getImportObject(): Node 18 (VS Code 1.82) lacks the latter.
import * as fs from "node:fs";
import * as path from "node:path";
import { WASI } from "node:wasi";

/** The WASI preopens: the root of every drive charmc may be asked to open. */
export function preopens(cwd: string, platform: NodeJS.Platform = process.platform): Record<string, string> {
  if (platform !== "win32") return { "/": "/" };
  // Windows: one preopen per drive, "/c" -> "C:\\" (charmc sees /c/Users/...).
  const drive = path.parse(cwd).root;
  return { [`/${drive[0].toLowerCase()}`]: drive };
}

// The WebAssembly global, typed here: the extension's tsconfig has no DOM lib.
interface WebAssemblyApi {
  compile(bytes: Uint8Array): Promise<object>;
  instantiate(module: object, imports: object): Promise<object>;
}
const wasmApi = (globalThis as unknown as { WebAssembly: WebAssemblyApi }).WebAssembly;

export async function main(argv: readonly string[]): Promise<number> {
  const [wasmPath, stdlib, ...args] = argv;
  if (wasmPath === undefined || stdlib === undefined) {
    process.stderr.write("usage: wasm-host CHARMC.wasm STDLIB_DIR [ARGS...]\n");
    return 2;
  }
  const env: Record<string, string> = {};
  for (const [k, v] of Object.entries(process.env)) if (v !== undefined && k !== "ELECTRON_RUN_AS_NODE") env[k] = v;
  env.CHARMI_STDLIB = stdlib;
  env.CHARMI_BUNDLED_WASM = "1";
  const wasi = new WASI({
    version: "preview1",
    args: ["charmc", ...args],
    env,
    preopens: preopens(process.cwd()),
    returnOnExit: true,
  });
  const compiled = await wasmApi.compile(fs.readFileSync(wasmPath));
  const instance = await wasmApi.instantiate(compiled, { wasi_snapshot_preview1: wasi.wasiImport });
  return wasi.start(instance);
}

if (require.main === module) {
  main(process.argv.slice(2)).then(
    (code) => process.exit(code),
    (err: unknown) => {
      process.stderr.write(`charmi wasm host: ${err instanceof Error ? (err.stack ?? err.message) : String(err)}\n`);
      process.exit(70);
    },
  );
}
