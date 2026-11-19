// A small stand-in for the `vscode` module, enough to run the bundled
// extension (dist/extension.js) and vscode-languageclient outside VS Code.
// Explicit implementations cover what the tests observe (configuration,
// documents, diagnostics, commands, output channels, messages); every other
// API resolves to an inert "universal" value that can be called, constructed,
// subscribed to and disposed.
import * as fs from "node:fs";
import * as path from "node:path";

function universal(): any {
  const target = function () {};
  return new Proxy(target, {
    get(_t, p) {
      if (p === "then") return undefined; // never a thenable
      if (p === Symbol.iterator) return function* () {};
      if (p === Symbol.toPrimitive) return () => "";
      if (p === "toJSON") return () => undefined;
      if (p === "dispose") return () => {};
      return universal();
    },
    apply: () => universal(),
    construct: () => universal(),
  });
}

/** `obj` plus inert values for every property it does not define. */
function withFallback<T extends object>(obj: T): T {
  return new Proxy(obj, {
    get(t, p) {
      if (p in t) return (t as any)[p];
      if (p === "then") return undefined;
      return universal();
    },
  });
}

type Listener = (e: any) => any;

export class EventEmitter<T = any> {
  private listeners: Listener[] = [];
  event = (l: Listener, thisArg?: any, disposables?: { dispose(): any }[]) => {
    const bound = thisArg ? l.bind(thisArg) : l;
    this.listeners.push(bound);
    const d = { dispose: () => (this.listeners = this.listeners.filter((x) => x !== bound)) };
    disposables?.push(d);
    return d;
  };
  fire(e: T): void {
    for (const l of [...this.listeners]) l(e);
  }
  dispose(): void {
    this.listeners = [];
  }
}

export class Disposable {
  constructor(private cb?: () => any) {}
  static from(...ds: { dispose(): any }[]): Disposable {
    return new Disposable(() => ds.forEach((d) => d?.dispose?.()));
  }
  dispose(): void {
    this.cb?.();
    this.cb = undefined;
  }
}

export class Uri {
  private constructor(
    readonly scheme: string,
    readonly authority: string,
    readonly path: string,
    readonly query = "",
    readonly fragment = "",
  ) {}
  static file(p: string): Uri {
    return new Uri("file", "", path.resolve(p));
  }
  static parse(s: string): Uri {
    const m = /^([a-z][\w+.-]*):(?:\/\/([^/]*))?([^?#]*)(?:\?([^#]*))?(?:#(.*))?$/i.exec(s);
    if (m === null) return new Uri("file", "", s);
    return new Uri(m[1], m[2] ?? "", decodeURIComponent(m[3]), m[4] ?? "", m[5] ?? "");
  }
  static joinPath(base: Uri, ...parts: string[]): Uri {
    const joined = path.posix.join(base.path || "/", ...parts);
    return new Uri(base.scheme, base.authority, joined, base.query, base.fragment);
  }
  get fsPath(): string {
    return this.path;
  }
  with(change: Partial<{ scheme: string; path: string }>): Uri {
    return new Uri(change.scheme ?? this.scheme, this.authority, change.path ?? this.path);
  }
  toString(): string {
    const enc = this.path
      .split("/")
      .map((seg) => encodeURIComponent(seg))
      .join("/");
    return `${this.scheme}://${this.authority}${enc}`;
  }
  toJSON(): any {
    return { scheme: this.scheme, path: this.path };
  }
}

export class Position {
  constructor(
    readonly line: number,
    readonly character: number,
  ) {}
}

export class Range {
  readonly start: Position;
  readonly end: Position;
  constructor(a: any, b: any, c?: number, d?: number) {
    if (typeof a === "number") {
      this.start = new Position(a, b);
      this.end = new Position(c!, d!);
    } else {
      this.start = a;
      this.end = b;
    }
  }
}

export class Location {
  constructor(
    readonly uri: Uri,
    readonly range: Range,
  ) {}
}

export class Diagnostic {
  code?: any;
  source?: string;
  relatedInformation?: any[];
  tags?: number[];
  constructor(
    readonly range: Range,
    readonly message: string,
    readonly severity: number = 0,
  ) {}
}

export class DiagnosticRelatedInformation {
  constructor(
    readonly location: Location,
    readonly message: string,
  ) {}
}

export class MarkdownString {
  constructor(public value = "") {}
}

export class CancellationError extends Error {}

export class CancellationTokenSource {
  private emitter = new EventEmitter<void>();
  token = { isCancellationRequested: false, onCancellationRequested: this.emitter.event };
  cancel(): void {
    this.token.isCancellationRequested = true;
    this.emitter.fire();
  }
  dispose(): void {}
}

export class CodeLens {
  constructor(
    public range: Range,
    public command?: { title: string; command: string; arguments?: unknown[]; tooltip?: string },
  ) {}
  get isResolved(): boolean {
    return this.command !== undefined;
  }
}

// Classes the client only constructs, extends or tests with instanceof here.
const GENERIC_CLASSES = [
  "CallHierarchyIncomingCall", "CallHierarchyItem", "CallHierarchyOutgoingCall", "CodeAction",
  "Color", "ColorInformation", "ColorPresentation", "CompletionItem", "CompletionList", "DocumentHighlight",
  "DocumentLink", "DocumentSymbol", "FoldingRange", "Hover", "InlayHint", "InlayHintLabelPart",
  "InlineCompletionItem", "InlineCompletionList", "InlineValueEvaluatableExpression", "InlineValueText",
  "InlineValueVariableLookup", "LinkedEditingRanges", "ParameterInformation", "RelativePattern",
  "SelectionRange", "SemanticTokens", "SemanticTokensEdit", "SemanticTokensEdits", "SignatureHelp",
  "SignatureInformation", "SnippetString", "SymbolInformation", "TabInputCustom", "TabInputText",
  "TabInputTextDiff", "TextEdit", "TypeHierarchyItem", "WorkspaceEdit",
];
// Enums: any member is a distinct number (CodeActionKind members are inert objects).
const ENUMS = [
  "CodeActionTriggerKind", "CompletionItemKind", "CompletionItemTag", "CompletionTriggerKind",
  "DocumentHighlightKind", "FileType", "FoldingRangeKind", "NotebookCellKind", "ProgressLocation",
  "SignatureHelpTriggerKind", "SymbolKind", "SymbolTag", "TextDocumentSaveReason",
];

function genericClass(name: string): unknown {
  const cls = {
    [name]: class {
      args: unknown[];
      constructor(...args: unknown[]) {
        this.args = args;
      }
    },
  };
  return cls[name];
}

function enumObject(): unknown {
  const values = new Map<string | symbol, number>();
  return new Proxy(
    {},
    {
      get(_t, p) {
        if (p === "then") return undefined;
        if (!values.has(p)) values.set(p, values.size + 1);
        return values.get(p);
      },
    },
  );
}

export const DiagnosticSeverity = { Error: 0, Warning: 1, Information: 2, Hint: 3 };
export const DiagnosticTag = { Unnecessary: 1, Deprecated: 2 };
export const LanguageStatusSeverity = { Information: 0, Warning: 1, Error: 2 };

export interface FakeDocument {
  uri: Uri;
  languageId: string;
  version: number;
  getText(): string;
  fileName: string;
  isClosed: boolean;
  lineCount: number;
}

export function fakeDocument(file: string, text: string, languageId = "charmi"): FakeDocument {
  const uri = /^[a-z][\w+.-]*:\/\//i.test(file) ? Uri.parse(file) : Uri.file(file);
  return {
    uri,
    languageId,
    version: 1,
    getText: () => text,
    fileName: file,
    isClosed: false,
    lineCount: text.split("\n").length,
  };
}

const wakers = new WeakMap<object, Set<() => void>>();

/** Tells the `waitUntil` calls on `state` that something they may be waiting for changed. */
function notify(state: object): void {
  for (const wake of [...(wakers.get(state) ?? [])]) wake();
}

interface DirWatch {
  listeners: Set<() => void>;
  watcher?: fs.FSWatcher;
  fallback?: ReturnType<typeof setInterval>;
}

const dirWatches = new Map<string, DirWatch>();

/** Number of active directory watches held by `waitUntil` (used by tests to assert no watcher leaks). */
export function activeWatchCount(): number {
  return dirWatches.size;
}

function isWatchLimitError(err: unknown): boolean {
  const code = (err as { code?: unknown } | null)?.code;
  return code === "EMFILE" || code === "ENOSPC";
}

function startWatchFallback(entry: DirWatch): void {
  if (entry.fallback !== undefined) return;
  entry.fallback = setInterval(() => {
    for (const cb of [...entry.listeners]) cb();
  }, 25);
  entry.fallback.unref?.();
}

function watchDirectory(dir: string, listener: () => void): () => void {
  let entry = dirWatches.get(dir);
  if (entry === undefined) {
    entry = { listeners: new Set() };
    const fire = () => {
      for (const cb of [...entry!.listeners]) cb();
    };
    try {
      const watcher = fs.watch(dir, fire);
      watcher.on("error", (err) => {
        watcher.close();
        if (entry!.watcher === watcher) entry!.watcher = undefined;
        if (isWatchLimitError(err) && entry!.listeners.size > 0) startWatchFallback(entry!);
      });
      entry.watcher = watcher;
    } catch (err) {
      if (!isWatchLimitError(err)) throw err;
      // Host inotify instances/watches exhausted: fall back until the wait completes.
      startWatchFallback(entry);
    }
    dirWatches.set(dir, entry);
  }
  entry.listeners.add(listener);
  let active = true;
  return () => {
    if (!active) return;
    active = false;
    entry!.listeners.delete(listener);
    if (entry!.listeners.size === 0) {
      entry!.watcher?.close();
      if (entry!.fallback !== undefined) clearInterval(entry!.fallback);
      dirWatches.delete(dir);
    }
  };
}

/**
 * Resolves once `cond()` holds, re-checked after every change the mock makes to `state` (output, messages,
 * diagnostics, providers, status) and, when `watchDir` is given, after every change in that directory (a fake server's
 * log).  Shares one watcher per directory, disposes it when all waits finish or reject, and falls back if the host's
 * inotify limit is exhausted (`EMFILE`/`ENOSPC`).
 */
export function waitUntil(state: object, cond: () => boolean, watchDir?: string): Promise<void> {
  if (cond()) return Promise.resolve();
  return new Promise((resolve, reject) => {
    const set = wakers.get(state) ?? new Set<() => void>();
    wakers.set(state, set);
    let done = false;
    let unwatch: (() => void) | undefined;
    const cleanup = (): void => {
      done = true;
      set.delete(wake);
      unwatch?.();
      unwatch = undefined;
    };
    const wake = (): void => {
      if (done) return;
      let ok = false;
      try {
        ok = cond();
      } catch (err) {
        cleanup();
        reject(err);
        return;
      }
      if (!ok) return;
      cleanup();
      resolve();
    };
    set.add(wake);
    try {
      unwatch = watchDir === undefined ? undefined : watchDirectory(watchDir, wake);
    } catch (err) {
      cleanup();
      reject(err);
      return;
    }
    wake(); // a change between the first check and the watcher's start
  });
}

export interface MockState {
  settings: Record<string, unknown>;
  folders: string[];
  documents: FakeDocument[];
  output: string[];
  errors: string[];
  diagnostics: Map<string, Diagnostic[]>;
  commands: Map<string, (...args: any[]) => any>;
  configChanged: EventEmitter<{ affectsConfiguration(s: string): boolean }>;
  /** number of FileSystemWatchers created */
  watchers?: number;
  /** formatting and code lens providers registered through `languages` */
  formatProviders?: any[];
  rangeFormatProviders?: any[];
  codeLensProviders?: any[];
  /** optional extensions map (`extensions.getExtension`) */
  extensions?: Record<string, unknown>;
  /** the language status item (createLanguageStatusItem) and the information messages shown (D-2110) */
  status?: { text: string; detail: string; severity: number };
  infos?: string[];
  /** text sent to terminals created with `window.createTerminal` (phase 5a's test lenses) */
  terminalText?: string[];
  /** number of terminals created */
  terminals?: number;
}

export function createVscodeMock(state: MockState): any {
  const outputChannel = (name: string) => ({
    name,
    append: (s: string) => (state.output.push(s), notify(state)),
    appendLine: (s: string) => (state.output.push(s), notify(state)),
    replace: () => {},
    clear: () => {},
    show: () => {},
    hide: () => {},
    dispose: () => {},
  });
  const event = () => new EventEmitter().event;
  const workspace = {
    get workspaceFolders() {
      return state.folders.map((f, index) => {
        const uri = /^[a-z][\w+.-]*:\/\//i.test(f) ? Uri.parse(f) : Uri.file(f);
        return { uri, name: path.posix.basename(uri.path) || path.basename(f), index };
      });
    },
    get textDocuments() {
      return state.documents;
    },
    notebookDocuments: [],
    name: "mock",
    getConfiguration: (section?: string) => ({
      get: (key: string, def?: unknown) => {
        const full = section ? `${section}.${key}` : key;
        return full in state.settings ? state.settings[full] : def;
      },
      has: (key: string) => (section ? `${section}.${key}` : key) in state.settings,
      inspect: () => undefined,
      update: async () => {},
    }),
    getWorkspaceFolder: (uri: Uri) => workspace.workspaceFolders.find((f) => uri.fsPath.startsWith(f.uri.fsPath)),
    onDidChangeConfiguration: state.configChanged.event,
    onDidOpenTextDocument: event(),
    onDidCloseTextDocument: event(),
    onDidChangeTextDocument: event(),
    onDidSaveTextDocument: event(),
    onWillSaveTextDocument: event(),
    onDidChangeWorkspaceFolders: event(),
    onDidOpenNotebookDocument: event(),
    onDidCloseNotebookDocument: event(),
    onDidChangeNotebookDocument: event(),
    onDidSaveNotebookDocument: event(),
    onDidCreateFiles: event(),
    onDidRenameFiles: event(),
    onDidDeleteFiles: event(),
    onWillCreateFiles: event(),
    onWillRenameFiles: event(),
    onWillDeleteFiles: event(),
    createFileSystemWatcher: () => (state.watchers = (state.watchers ?? 0) + 1, {
      onDidCreate: event(),
      onDidChange: event(),
      onDidDelete: event(),
      dispose: () => {},
    }),
  };
  const message = async (msg: string) => {
    state.errors.push(msg);
    notify(state);
    return undefined;
  };
  const window = {
    activeTextEditor: undefined,
    visibleTextEditors: [],
    createOutputChannel: outputChannel,
    createTerminal: (_opts?: unknown) => {
      state.terminals = (state.terminals ?? 0) + 1;
      return {
        exitStatus: undefined,
        show: () => {},
        sendText: (text: string) => (state.terminalText = state.terminalText ?? []).push(text),
        dispose: () => {},
      };
    },
    showErrorMessage: message,
    showWarningMessage: message,
    showInformationMessage: async (m: string) => {
      (state.infos = state.infos ?? []).push(m);
      notify(state);
      return undefined;
    },
    onDidChangeActiveTextEditor: event(),
    onDidChangeVisibleTextEditors: event(),
    onDidChangeTextEditorSelection: event(),
  };
  const languages = {
    match: (selector: any, doc: FakeDocument) => {
      const filters = Array.isArray(selector) ? selector : [selector];
      for (const f of filters) {
        const filter = typeof f === "string" ? { language: f } : f;
        if (filter.language !== undefined && filter.language !== doc.languageId) continue;
        if (filter.scheme !== undefined && filter.scheme !== doc.uri.scheme) continue;
        return 10;
      }
      return 0;
    },
    createDiagnosticCollection: (name?: string) => ({
      name,
      set: (uri: any, diags: Diagnostic[]) => {
        if (Array.isArray(uri)) {
          for (const [u, d] of uri) state.diagnostics.set(u.toString(), d ?? []);
        } else state.diagnostics.set(uri.toString(), diags ?? []);
        notify(state);
      },
      delete: (uri: Uri) => state.diagnostics.delete(uri.toString()),
      clear: () => state.diagnostics.clear(),
      forEach: () => {},
      get: (uri: Uri) => state.diagnostics.get(uri.toString()),
      has: (uri: Uri) => state.diagnostics.has(uri.toString()),
      dispose: () => {},
    }),
    registerDocumentFormattingEditProvider: (_selector: unknown, provider: any) => {
      (state.formatProviders = state.formatProviders ?? []).push(provider);
      notify(state);
      return new Disposable(() => {});
    },
    registerDocumentRangeFormattingEditProvider: (_selector: unknown, provider: any) => {
      (state.rangeFormatProviders = state.rangeFormatProviders ?? []).push(provider);
      return new Disposable(() => {});
    },
    registerCodeLensProvider: (_selector: unknown, provider: any) => {
      (state.codeLensProviders = state.codeLensProviders ?? []).push(provider);
      notify(state);
      return new Disposable(() => {});
    },
    createLanguageStatusItem: (id: string, selector: unknown) =>
      (state.status = new Proxy({
        id,
        selector,
        name: "",
        text: "",
        detail: "",
        severity: 0,
        busy: false,
        command: undefined,
        dispose: () => {},
      } as { text: string; detail: string; severity: number }, {
        set(target, key, value) {
          const ok = Reflect.set(target, key, value);
          notify(state);
          return ok;
        },
      })),
  };
  const commands = {
    registerCommand: (id: string, cb: (...a: any[]) => any) => {
      state.commands.set(id, cb);
      return new Disposable(() => state.commands.delete(id));
    },
    executeCommand: async (id: string, ...args: any[]) => state.commands.get(id)?.(...args),
  };
  const base: Record<string, unknown> = {
    version: "1.82.0",
    env: withFallback({ machineId: "mock", sessionId: "mock", language: "en", appName: "mock", appRoot: "/", uiKind: 1, uriScheme: "vscode" }),
    extensions: withFallback({ getExtension: (id: string) => state.extensions?.[id], all: [], onDidChange: event() }),
    workspace: withFallback(workspace),
    window: withFallback(window),
    languages: withFallback(languages),
    commands: withFallback(commands),
    EventEmitter,
    Disposable,
    Uri,
    Position,
    Range,
    Location,
    CodeLens,
    Diagnostic,
    DiagnosticRelatedInformation,
    DiagnosticSeverity,
    DiagnosticTag,
    MarkdownString,
    LanguageStatusSeverity,
    CancellationError,
    CancellationTokenSource,
    CodeActionKind: universal(),
  };
  for (const name of GENERIC_CLASSES) base[name] = genericClass(name);
  for (const name of ENUMS) base[name] = enumObject();
  // Bun copies the module object's own properties, so the fallback below only
  // helps for direct use of the returned object; everything the bundle names
  // must be listed above.
  return new Proxy(base, {
    get(t, p) {
      if (typeof p === "string" && p in t) return t[p];
      if (p === "then" || p === "__esModule" || p === "default") return undefined;
      return universal();
    },
  });
}
