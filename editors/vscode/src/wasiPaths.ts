// Path and URI mapping between VS Code and the bundled charmc.wasm under WASI (D-2460, D-2461).
//
// Windows (desktop, Node WASI): wasmHost.ts preopens every drive as "/c", "/d", ... so charmc sees
// `/c/Users/x/a.charmi`.  VS Code's URIs are `file:///c%3A/Users/x/a.charmi` (or `file:///C:/...`); the client's
// uriConverters rewrite them to `file:///c/Users/x/a.charmi` before charmc sees them and back afterwards, so
// charmc's own path code never meets a drive letter.
//
// Web (vscode.dev / github.dev, @vscode/wasm-wasi): the workspace is mounted at `/workspace` (one folder) or
// `/workspaces/<name>` (several); URIs of other schemes (`vscode-vfs://github/o/r/...`) map to `file:///workspace/...`.
// Pure functions, no `vscode` import: unit tests run them directly.

const DRIVE_URI = /^file:\/\/\/([a-zA-Z])(?::|%3[aA])(\/|$)/;
const WASI_DRIVE_URI = /^file:\/\/\/([a-z])(\/|$)/;

/** A Windows `file:///c%3A/...` or `file:///C:/...` URI as the WASI path URI charmc opens (`file:///c/...`). */
export function winUriToWasi(uri: string): string {
  return uri.replace(DRIVE_URI, (_m, d: string, slash: string) => `file:///${d.toLowerCase()}${slash || "/"}`);
}

/** The inverse of winUriToWasi: `file:///c/...` from charmc as VS Code's `file:///c%3A/...`. */
export function wasiUriToWin(uri: string): string {
  return uri.replace(WASI_DRIVE_URI, (_m, d: string, slash: string) => `file:///${d}%3A${slash || "/"}`);
}

/** A native Windows path (`C:\Users\x`) as the WASI path under the drive preopens (`/c/Users/x`); others unchanged. */
export function winPathToWasi(p: string): string {
  const m = /^([a-zA-Z]):[\\/]?(.*)$/.exec(p);
  if (m === null) return p;
  const rest = m[2].replace(/\\/g, "/");
  return `/${m[1].toLowerCase()}${rest === "" ? "" : `/${rest}`}`;
}

/** Longest wait for one drive root to answer: a disconnected network drive or an empty card reader can take far longer. */
export const DRIVE_PROBE_MS = 2000;

/**
 * Drive letters whose root exists, for the preopens (`exists` is injected so tests need no Windows).  The 26 probes
 * run together, and one that has not answered within `timeoutMs` counts as absent, so a hung drive cannot stall startup.
 */
export async function availableDrives(
  exists: (root: string) => Promise<boolean>,
  timeoutMs: number = DRIVE_PROBE_MS,
): Promise<string[]> {
  const letters = Array.from({ length: 26 }, (_, i) => String.fromCharCode(65 + i));
  const answers = await Promise.all(
    letters.map((d) => {
      let timer: ReturnType<typeof setTimeout> | undefined;
      const gaveUp = new Promise<boolean>((resolve) => {
        timer = setTimeout(() => resolve(false), timeoutMs);
      });
      return Promise.race([Promise.resolve().then(() => exists(`${d}:\\`)).catch(() => false), gaveUp]).finally(() => clearTimeout(timer));
    }),
  );
  return letters.filter((_, i) => answers[i]);
}

export interface WebFolder {
  /** The folder's URI as a string (`vscode-vfs://github/o/r`). */
  uri: string;
  name: string;
}

function trimSlash(s: string): string {
  return s.endsWith("/") ? s.slice(0, -1) : s;
}

/**
 * The WASI mount point of each workspace folder (and optional std directory), matching @vscode/wasm-wasi.  Folders
 * of one name share one mount `/workspaces/<name>` there, so only the first of them is mapped: the mapping back from
 * a mount must name one folder.
 */
export function webMounts(folders: readonly WebFolder[], stdUri?: string): { prefix: string; mount: string }[] {
  const mounts =
    folders.length === 1
      ? [{ prefix: trimSlash(folders[0].uri), mount: "/workspace" }]
      : folders
          .filter((f, i) => folders.findIndex((g) => g.name === f.name) === i)
          .map((f) => ({ prefix: trimSlash(f.uri), mount: `/workspaces/${f.name}` }));
  if (stdUri !== undefined && stdUri !== "") mounts.push({ prefix: trimSlash(stdUri), mount: "/std" });
  return mounts;
}

/** A workspace or std URI as the `file://` URI charmc sees under the web mounts; unmapped URIs are returned unchanged. */
export function webUriToWasm(uri: string, folders: readonly WebFolder[], stdUri?: string): string {
  for (const { prefix, mount } of webMounts(folders, stdUri)) {
    if (uri === prefix || uri.startsWith(`${prefix}/`)) return `file://${mount}${uri.slice(prefix.length)}`;
  }
  return uri;
}

/** The inverse of webUriToWasm. */
export function wasmUriToWeb(uri: string, folders: readonly WebFolder[], stdUri?: string): string {
  for (const { prefix, mount } of webMounts(folders, stdUri)) {
    const p = `file://${mount}`;
    if (uri === p || uri.startsWith(`${p}/`)) return prefix + uri.slice(p.length);
  }
  return uri;
}
