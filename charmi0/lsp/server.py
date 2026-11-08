"""The Charmi language server: LSP 3.17 over stdio, standard library only.

Threads: a reader thread decodes framed messages from stdin into a queue
(and records ``$/cancelRequest`` ids immediately, so a request that is still
queued can be answered with RequestCancelled); the main thread handles
messages one at a time and runs the debounced analyses.  Only the main thread
runs the compiler.

Diagnostics are published ``diagnostics_delay`` seconds (default 0.2,
clamped to ``MAX_DELAY_MS``) after the last change of a document;
``didOpen``/``didSave`` analyze at once.  A request on a document whose
analysis is stale analyzes it first (and publishes the fresh diagnostics), so
answers always match the current text.

Saving a document, or a ``.charmi`` file changing on disk, re-checks only
the *other* open documents that may read files (``import``).  A file that
``@embed_file`` read changing on disk re-checks exactly the documents
whose analysis embedded it (phase 4d, decisions D-167): the server asks
the client to watch those files (``client/registerCapability`` for
``workspace/didChangeWatchedFiles``, when the client supports dynamic
registration), and keeps their bytes in an ``embed.FileCache`` so a
re-analysis while typing does not read them again.  A document is
analyzed within its package (spec 7.6): its imports are read from the
other open documents' texts when they are open (an *overlay*), so an edit
also re-checks, debounced, the open documents whose last analysis loaded
the edited one.  References search every module of the analysis and the
other files of the package's source roots.  After ``shutdown`` no analysis
runs and nothing but responses is sent.
"""

from __future__ import annotations

import math
import os
import queue
import re
import sys
import threading
import time
import traceback

from . import analysis as AN
from . import features as F
from . import jsonrpc as J
from .documents import DocumentStore, ParamsError, TextDocument, path_to_uri, uri_to_path
from .index import build_index

SERVER_NAME = "charmi0-lsp"
# The server runs on charmi0, frozen at this tag (docs/bootstrap.md, phase 8za).
SERVER_VERSION = "charmi0-seed-1"

DEFAULT_DELAY = 0.2
MAX_DELAY_MS = 60_000  # larger diagnosticsDelayMs values are clamped
MAX_WAIT = 3600.0  # seconds; queue.get timeouts are capped (time_t overflow)
MAX_LOG_CHARS = 20_000  # a longer log message is shortened in the middle
MAX_REFERENCE_FILES = 400  # package files a references request analyzes at most

TEXT_SYNC_INCREMENTAL = 2

# A document that may read other files: an `import` (or an @import/@embed
# style builtin).  Only such documents are re-checked when a file is saved.
READS_FILES_RE = re.compile(r"\bimport\b|@\w*(?:import|embed|include)")

_EOF = object()


# The characters an LSP glob pattern gives a meaning (it has no escape).
GLOB_META = "*?[]{}\\"


def glob_safe(text: str) -> bool:
    """``text`` matches itself as an LSP glob pattern."""
    for ch in text:
        if ch in GLOB_META:
            return False
    return True


class DocState:
    def __init__(self, doc: TextDocument):
        self.doc = doc
        self.analysis: AN.Analysis | None = None
        self.analyzed_text: str | None = None
        self.deadline: float | None = None  # when the debounced analysis is due
        self.last_failure: str | None = None  # last compiler traceback logged

    def reads_files(self) -> bool:
        return READS_FILES_RE.search(self.doc.text) is not None

    def loaded(self, real_path: str) -> bool:
        """True if the last analysis loaded the file ``real_path`` (as one
        of the program's modules, or as a file ``@embed_file`` read)."""
        a = self.analysis
        if self.embeds(real_path):
            return True
        graph = getattr(getattr(a, "scope", None), "graph", None)
        if graph is None:
            return False
        return real_path in graph.by_real_path

    def embeds(self, real_path: str) -> bool:
        """True if the last analysis asked ``@embed_file`` for the file
        ``real_path`` (phase 4d)."""
        a = self.analysis
        if a is None:
            return False
        return real_path in a.embedded or real_path in a.package_files


class Server:
    def __init__(self, reader: J.MessageReader, writer: J.MessageWriter, log_file=None):
        self.reader = reader
        self.writer = writer
        self.log_file = log_file
        self.queue: queue.Queue = queue.Queue()
        self.cancelled: set = set()
        self.cancel_lock = threading.Lock()
        self.docs = DocumentStore()
        self.states: dict[str, DocState] = {}
        self.initialized = False
        self.shutdown_requested = False
        self.exit_code: int | None = None
        self.delay = DEFAULT_DELAY
        self.hierarchical_symbols = True
        self.trace = "off"
        self.client_info: dict = {}
        self.root_uri: str | None = None
        # Phase 4d (D-167): the bytes of embedded files across analyses, the
        # client's dynamic registration of file watchers, and the embedded
        # files already watched.
        self.embed_cache = AN.new_file_cache()
        # `initializationOptions.target` (phase 6h, decisions D-389): the
        # triple documents are checked for; None: the host's.
        self.target: str | None = None
        self.watch_dynamic = False
        self.watch_relative = False
        self.watched: set[str] = set()
        self.broad_dirs: set[str] = set()  # watched through `*` (D-169)
        self.broad_trees: set[str] = set()  # watched through `DIR/**` (D-169)
        self.patterns: set[str] = set()  # glob patterns registered
        self.registrations = 0
        # Phase 5.2 (decisions D-313): the analyses started (a test hook:
        # formatting never runs or waits for one).
        self.analysis_runs = 0
        self.handlers = {
            "initialize": self.on_initialize,
            "shutdown": self.on_shutdown,
            "textDocument/hover": self.on_hover,
            "textDocument/definition": self.on_definition,
            "textDocument/declaration": self.on_definition,
            "textDocument/references": self.on_references,
            "textDocument/documentHighlight": self.on_highlight,
            "textDocument/documentSymbol": self.on_document_symbol,
            "textDocument/codeLens": self.on_code_lens,
            "textDocument/completion": self.on_completion,
            "textDocument/signatureHelp": self.on_signature_help,
            "textDocument/prepareRename": self.on_prepare_rename,
            "textDocument/rename": self.on_rename,
            "textDocument/semanticTokens/full": self.on_semantic_tokens,
            "textDocument/formatting": self.on_formatting,
            "textDocument/rangeFormatting": self.on_range_formatting,
        }
        self.notification_handlers = {
            "initialized": self.on_initialized,
            "exit": self.on_exit,
            "$/cancelRequest": self.on_cancel,
            "$/setTrace": self.on_set_trace,
            "textDocument/didOpen": self.on_did_open,
            "textDocument/didChange": self.on_did_change,
            "textDocument/didClose": self.on_did_close,
            "textDocument/didSave": self.on_did_save,
            "workspace/didChangeWatchedFiles": self.on_watched_files,
            "workspace/didChangeConfiguration": self.on_ignored,
        }

    # -- logging -------------------------------------------------------------

    def log(self, message: str, level: int = 4) -> None:
        """level: 1 error, 2 warning, 3 info, 4 log (window/logMessage)."""
        if len(message) > MAX_LOG_CHARS:
            keep = MAX_LOG_CHARS // 2
            message = (message[:keep] + f"\n... ({len(message) - 2 * keep} characters omitted) ...\n"
                       + message[len(message) - keep:])
        line = f"[{SERVER_NAME}] {message}\n"
        try:
            sys.stderr.write(line)
            sys.stderr.flush()
        except Exception:
            pass
        if self.log_file is not None:
            try:
                self.log_file.write(time.strftime("%H:%M:%S ") + line)
                self.log_file.flush()
            except Exception:
                pass
        if self.initialized and not self.shutdown_requested and (level <= 3 or self.trace != "off"):
            self.send(J.notification("window/logMessage", {"type": level, "message": message}))

    def send(self, msg: dict) -> None:
        self.writer.write(msg)

    # -- main loop ----------------------------------------------------------

    def read_loop(self) -> None:
        failures = 0
        while True:
            try:
                msg = self.reader.read()
                failures = 0
            except J.FramingError as exc:
                self.queue.put(("framing", str(exc)))
                continue
            except J.ParseError as exc:
                self.queue.put(("parse", str(exc)))
                continue
            except (OSError, ValueError) as exc:  # stream closed under us
                self.queue.put(("framing", f"read failed: {exc!r}"))
                self.queue.put(_EOF)
                return
            except Exception as exc:  # a reader bug: report it, keep reading
                failures += 1
                self.queue.put(("framing", f"read failed: {exc!r}"))
                if failures >= 100:
                    self.queue.put(_EOF)
                    return
                continue
            if msg is None:
                self.queue.put(_EOF)
                return
            if isinstance(msg, dict) and msg.get("method") == "$/cancelRequest":
                params = msg.get("params")
                if isinstance(params, dict) and "id" in params:
                    with self.cancel_lock:
                        self.cancelled.add(_id_key(params["id"]))
            self.queue.put(msg)

    def serve(self) -> int:
        t = threading.Thread(target=self.read_loop, name="lsp-reader", daemon=True)
        t.start()
        while self.exit_code is None:
            timeout = self.next_timeout()
            try:
                item = self.queue.get(timeout=timeout)
            except queue.Empty:
                try:
                    self.run_due()
                except Exception:
                    self.log("unexpected error while analyzing:\n" + traceback.format_exc(limit=-50), 1)
                continue
            if item is _EOF:
                self.log("stdin closed; exiting", 3)
                self.exit_code = 0 if self.shutdown_requested else 1
                break
            try:
                self.dispatch(item)
                if self.exit_code is None:
                    self.run_due()
            except Exception:
                self.log("unexpected error while handling a message:\n" + traceback.format_exc(limit=-50), 1)
        return self.exit_code if self.exit_code is not None else 1

    def next_timeout(self) -> float | None:
        best = None
        for st in self.states.values():
            if st.deadline is not None and (best is None or st.deadline < best):
                best = st.deadline
        if best is None:
            return None
        return min(MAX_WAIT, max(0.0, best - time.monotonic()))

    def run_due(self) -> None:
        if self.shutdown_requested:
            return  # after `shutdown` only `exit` is expected: no more work
        now = time.monotonic()
        for uri, st in list(self.states.items()):
            if st.deadline is not None and st.deadline <= now:
                # Do not analyze while more edits are already waiting.
                if not self.queue.empty():
                    return
                self.refresh(uri)

    def dispatch(self, item: object) -> None:
        if isinstance(item, tuple):
            kind, detail = item
            if kind == "parse":
                self.log(f"invalid JSON message: {detail}", 1)
                self.send(J.error_response(None, J.JsonRpcError(J.PARSE_ERROR, f"Parse error: {detail}")))
            else:
                self.log(f"bad message frame: {detail}", 1)
            return
        if isinstance(item, list):
            if not item:
                self.send(J.error_response(None, J.JsonRpcError(J.INVALID_REQUEST, "empty batch")))
            for sub in item:
                if isinstance(sub, list):  # batches do not nest (JSON-RPC 2.0 section 6)
                    self.send(J.error_response(None, J.JsonRpcError(J.INVALID_REQUEST, "nested batch")))
                else:
                    self.dispatch(sub)
            return
        if not isinstance(item, dict):
            self.send(J.error_response(None, J.JsonRpcError(J.INVALID_REQUEST, "message is not an object")))
            return
        method = item.get("method")
        if J.is_response(item):
            return  # answers to our client/registerCapability requests (D-167) need nothing
        if not isinstance(method, str):
            self.send(J.error_response(item.get("id"), J.JsonRpcError(J.INVALID_REQUEST, "missing method")))
            return
        params = item.get("params")
        if params is None:
            params = {}
        if "id" in item:
            self.handle_request(item["id"], method, params)
        else:
            self.handle_notification(method, params)

    def handle_request(self, msg_id: object, method: str, params: object) -> None:
        key = _id_key(msg_id)
        with self.cancel_lock:
            was_cancelled = key in self.cancelled
            self.cancelled.discard(key)
        if was_cancelled:
            self.send(J.error_response(msg_id, J.JsonRpcError(J.REQUEST_CANCELLED, "request cancelled")))
            return
        if self.shutdown_requested and method != "exit":
            self.send(J.error_response(msg_id, J.JsonRpcError(J.INVALID_REQUEST, "server is shutting down")))
            return
        if not self.initialized and method != "initialize":
            self.send(J.error_response(msg_id, J.JsonRpcError(J.SERVER_NOT_INITIALIZED, "server not initialized")))
            return
        handler = self.handlers.get(method)
        if handler is None:
            self.send(J.error_response(msg_id, J.JsonRpcError(J.METHOD_NOT_FOUND, f"method not found: {method}")))
            return
        try:
            result = handler(params if isinstance(params, dict) else {})
            self.send(J.response(msg_id, result))
        except J.JsonRpcError as err:
            self.send(J.error_response(msg_id, err))
        except ParamsError as exc:
            self.send(J.error_response(msg_id, J.JsonRpcError(J.INVALID_PARAMS, f"invalid params: {exc}")))
        except Exception as exc:
            self.log(f"{method} failed:\n{traceback.format_exc(limit=-50)}", 1)
            self.send(J.error_response(msg_id, J.JsonRpcError(J.INTERNAL_ERROR,
                                                              f"{method} failed: {type(exc).__name__}: {exc}")))

    def handle_notification(self, method: str, params: object) -> None:
        if method == "exit":
            self.on_exit(params)
            return
        if method == "$/cancelRequest":
            self.on_cancel(params if isinstance(params, dict) else {})
            return
        if not self.initialized or self.shutdown_requested:
            return  # dropped (LSP 3.17: notifications before initialize are dropped)
        handler = self.notification_handlers.get(method)
        if handler is None:
            return  # unknown notifications (incl. `$/...`) are ignored
        try:
            handler(params if isinstance(params, dict) else {})
        except (ParamsError, J.JsonRpcError) as exc:
            self.log(f"ignored {method} with invalid params: {exc}", 2)
        except Exception:
            self.log(f"{method} failed:\n{traceback.format_exc(limit=-50)}", 1)

    # -- lifecycle --------------------------------------------------------------

    def on_initialize(self, params: dict) -> dict:
        if self.initialized:
            raise J.JsonRpcError(J.INVALID_REQUEST, "initialize was already called")
        caps = _obj(params.get("capabilities"))
        td = _obj(caps.get("textDocument"))
        ds = _obj(td.get("documentSymbol"))
        self.hierarchical_symbols = bool(ds.get("hierarchicalDocumentSymbolSupport", False))
        ws = _obj(caps.get("workspace"))
        watch = _obj(ws.get("didChangeWatchedFiles"))
        self.watch_dynamic = watch.get("dynamicRegistration") is True
        self.watch_relative = watch.get("relativePatternSupport") is True
        opts = _obj(params.get("initializationOptions"))
        delay = opts.get("diagnosticsDelayMs", opts.get("debounceMs"))
        if (isinstance(delay, (int, float)) and not isinstance(delay, bool)
                and math.isfinite(delay) and delay >= 0):
            self.delay = min(float(delay), MAX_DELAY_MS) / 1000.0
        tgt = opts.get("target")
        if isinstance(tgt, str) and tgt.strip() != "" and len(tgt) < 200:
            self.target = tgt.strip()
        self.trace = str(params.get("trace") or "off")
        self.client_info = _obj(params.get("clientInfo"))
        root = params.get("rootUri")
        self.root_uri = root if isinstance(root, str) else None
        pid = params.get("processId")
        if isinstance(pid, int) and pid > 0 and pid != os.getpid():
            threading.Thread(target=self.watch_parent, args=(pid,), name="lsp-parent-watch",
                             daemon=True).start()
        self.initialized = True
        return {
            "capabilities": capabilities(),
            "serverInfo": {"name": SERVER_NAME, "version": SERVER_VERSION},
        }

    def watch_parent(self, pid: int) -> None:
        """LSP: exit when the client process is gone (stdin EOF usually comes first)."""
        while True:
            time.sleep(PARENT_POLL_SECONDS)
            if not process_alive(pid):
                self.log(f"client process {pid} is gone; exiting", 2)
                os._exit(1)

    def on_initialized(self, params: dict) -> None:
        name = self.client_info.get("name", "unknown client") if isinstance(self.client_info, dict) else "?"
        self.log(f"initialized ({name}); python {sys.version.split()[0]}", 4)

    def on_shutdown(self, params: dict) -> None:
        self.shutdown_requested = True
        for st in self.states.values():
            st.deadline = None  # pending debounced analyses are dropped
        return None

    def on_exit(self, params: object) -> None:
        self.exit_code = 0 if self.shutdown_requested else 1

    def on_cancel(self, params: dict) -> None:
        # The reader thread recorded the id when it read this notification; a
        # request queued before it has already checked the set.  Anything
        # still there now refers to a finished (or unknown) request.
        if "id" in params:
            with self.cancel_lock:
                self.cancelled.discard(_id_key(params["id"]))

    def on_set_trace(self, params: dict) -> None:
        self.trace = str(params.get("value") or "off")

    def on_ignored(self, params: dict) -> None:
        pass

    # -- documents --------------------------------------------------------------

    def on_did_open(self, params: dict) -> None:
        td = _obj(params.get("textDocument"))
        uri = td.get("uri")
        if not isinstance(uri, str):
            raise ParamsError("didOpen without textDocument.uri")
        text = td.get("text", "")
        if not isinstance(text, str):
            raise ParamsError("didOpen textDocument.text must be a string")
        lang = td.get("languageId")
        doc = self.docs.open(uri, text, _version(td.get("version")), lang if isinstance(lang, str) else "charmi")
        self.states[uri] = DocState(doc)
        self.refresh(uri)

    def on_did_change(self, params: dict) -> None:
        td = _obj(params.get("textDocument"))
        uri = td.get("uri")
        st = self.states.get(uri) if isinstance(uri, str) else None
        if st is None:
            return
        changes = params.get("contentChanges")
        if not isinstance(changes, list):
            raise ParamsError("didChange contentChanges must be an array")
        try:
            for change in changes:
                st.doc.apply_change(change)
        finally:
            if "version" in td:
                st.doc.version = _version(td.get("version"))
            st.deadline = time.monotonic() + self.delay
            self.recheck_dependents(uri)

    def on_did_close(self, params: dict) -> None:
        uri = _obj(params.get("textDocument")).get("uri")
        if not isinstance(uri, str):
            return
        self.docs.close(uri)
        self.states.pop(uri, None)
        self.send(J.notification("textDocument/publishDiagnostics", {"uri": uri, "diagnostics": []}))

    def on_did_save(self, params: dict) -> None:
        uri = _obj(params.get("textDocument")).get("uri")
        st = self.states.get(uri) if isinstance(uri, str) else None
        if st is None:
            return
        text = params.get("text")
        if isinstance(text, str) and text != st.doc.text:
            st.doc.set_text(text)
        # Analyzes only if the text changed since the last analysis (or a
        # debounced analysis is pending): the saved buffer is what the editor
        # features already reflect.
        self.refresh(uri)
        self.recheck_file_readers(exclude=uri)

    def on_watched_files(self, params: dict) -> None:
        changes = params.get("changes")
        if not isinstance(changes, list):
            return
        # Open documents are owned by the editor (their saves arrive as
        # didSave); only a change to another file can affect an open one.
        # A file `@embed_file` read re-checks exactly the documents that
        # embed it (D-167); any other file (a module) every document that
        # may read files.
        readers = False
        due = time.monotonic() + self.delay
        for c in changes:
            if not isinstance(c, dict):
                continue
            uri = c.get("uri")
            if not isinstance(uri, str) or uri in self.states:
                continue
            real = os.path.realpath(uri_to_path(uri))
            embedded = False
            for st in self.states.values():
                if st.embeds(real):
                    embedded = True
                    st.analyzed_text = None
                    if st.deadline is None or st.deadline > due:
                        st.deadline = due
            if embedded and not real.endswith(".charmi"):
                continue
            if not embedded and self.broadly_watched(real):
                # Only our wider pattern for a file name LSP globs cannot
                # spell (D-169) reported it: no document reads it.
                continue
            readers = True
        if readers:
            self.recheck_file_readers(exclude=None)

    def broadly_watched(self, real: str) -> bool:
        """``real`` (no module, no ``charmi.toml``) lies where only a wider
        watcher of ours (``watch_pattern``) looks."""
        if real.endswith(".charmi") or os.path.basename(real) == "charmi.toml":
            return False
        if os.path.dirname(real) in self.broad_dirs:
            return True
        for d in self.broad_trees:
            if real.startswith(d.rstrip(os.sep) + os.sep):
                return True
        return False

    def watch_pattern(self, p: str) -> object:
        """The ``globPattern`` watching the file ``p`` (D-167, D-169).  LSP
        globs have no escape, so a name with a glob metacharacter is
        watched through a wider pattern -- every file of its directory
        (``RelativePattern`` ``*``), or without ``relativePatternSupport``
        every file below the nearest directory a glob can spell -- and
        the server filters the events itself (``on_watched_files``)."""
        d = os.path.dirname(p)
        name = os.path.basename(p)
        if self.watch_relative:
            if glob_safe(name):
                return {"baseUri": path_to_uri(d), "pattern": name}
            self.broad_dirs.add(d)
            return {"baseUri": path_to_uri(d), "pattern": "*"}
        if glob_safe(p):
            return p
        while not glob_safe(d) and os.path.dirname(d) != d:
            d = os.path.dirname(d)
        if not glob_safe(d):
            d = os.sep
        self.broad_trees.add(d)
        return d.rstrip(os.sep) + "/**"

    def watch_embedded(self, a: AN.Analysis) -> None:
        """Ask the client to watch the embedded files of ``a`` not watched
        yet (D-167): its VS Code watcher covers only ``**/*.charmi``."""
        if not self.watch_dynamic or not self.initialized or self.shutdown_requested:
            return
        new: list[str] = []
        for p in a.embedded + a.package_files:
            if p not in self.watched and p not in new:
                new.append(p)
        if len(new) == 0:
            return
        watchers = []
        for p in new:
            self.watched.add(p)
            pat = self.watch_pattern(p)
            key = str(pat)
            if isinstance(pat, dict):
                key = str(pat.get("baseUri")) + "\0" + str(pat.get("pattern"))
            if key in self.patterns:
                continue  # a wider pattern already covers it
            self.patterns.add(key)
            watchers.append({"globPattern": pat})
        if len(watchers) == 0:
            return
        self.registrations += 1
        n = self.registrations
        self.send({"jsonrpc": "2.0", "id": f"charmi0-watch-{n}", "method": "client/registerCapability",
                   "params": {"registrations": [{"id": f"charmi0-embedded-files-{n}",
                                                 "method": "workspace/didChangeWatchedFiles",
                                                 "registerOptions": {"watchers": watchers}}]}})

    def recheck_dependents(self, uri: str) -> None:
        """Schedule a re-check of the other open documents whose analysis
        loaded ``uri`` (they read its text through the overlay)."""
        st = self.states.get(uri)
        if st is None:
            return
        real = os.path.realpath(st.doc.path)
        due = time.monotonic() + self.delay
        for other_uri, other in self.states.items():
            if other_uri != uri and other.loaded(real):
                other.analyzed_text = None
                if other.deadline is None or other.deadline > due:
                    other.deadline = due

    def overlay_for(self, uri: str) -> dict[str, str]:
        """The texts of the open documents other than ``uri``, by real path."""
        out: dict[str, str] = {}
        for other_uri, other in self.states.items():
            if other_uri != uri:
                out[os.path.realpath(other.doc.path)] = other.doc.text
        return out

    def recheck_file_readers(self, exclude: str | None) -> None:
        """Schedule a re-check of the open documents (but ``exclude``) whose
        analysis may depend on files on disk."""
        due = time.monotonic() + self.delay
        for uri, st in self.states.items():
            if uri != exclude and st.reads_files():
                st.analyzed_text = None
                st.deadline = due

    # -- analysis ---------------------------------------------------------------

    def refresh(self, uri: str) -> DocState | None:
        """Analyze ``uri`` now if its analysis is stale, and publish."""
        st = self.states.get(uri)
        if st is None:
            return None
        st.deadline = None
        if st.analysis is not None and st.analyzed_text == st.doc.text:
            return st
        doc = st.doc
        self.analysis_runs += 1
        try:
            a = AN.analyze(doc.path, doc.text, doc.version, self.overlay_for(uri), self.embed_cache, self.target)
        except Exception as exc:  # analyze() guards every stage; this is a last resort
            tb = traceback.format_exc(limit=-50)
            a = AN.Analysis(doc.path, doc.text, doc.version)
            a.failures.append(AN.StageFailure("analysis", exc.with_traceback(None), tb))
        sig = "\n".join(f.tb for f in a.failures) or None
        if sig != st.last_failure:  # log a persistent crash once, not per keystroke
            for f in a.failures:
                self.log(f"compiler failure in stage `{f.stage}` for {uri}:\n{f.tb.rstrip()}", 1)
            st.last_failure = sig
        try:
            a.index = build_index(a)
            for err in a.index.errors:
                self.log(f"index: {err}", 2)
        except Exception:
            self.log("index build failed:\n" + traceback.format_exc(limit=-50), 1)
            a.index = None
        st.analysis = a
        st.analyzed_text = doc.text
        self.publish(st)
        try:
            self.watch_embedded(a)
        except Exception:
            self.log("cannot register file watchers:\n" + traceback.format_exc(limit=-50), 2)
        return st

    def publish(self, st: DocState) -> None:
        a = st.analysis
        if a is None:
            return
        doc = st.doc
        others: dict = {}
        out = []
        for d in a.diagnostics:
            try:
                out.append(F.to_lsp_diagnostic(d, a.path, a.source, doc.index, others))
            except Exception:
                self.log("cannot convert a diagnostic:\n" + traceback.format_exc(), 2)
        note = F.charmc_only_diagnostic(doc.index)
        if note is not None:
            out.append(note)
        params = {"uri": doc.uri, "diagnostics": out}
        if isinstance(doc.version, int):
            params["version"] = doc.version
        self.send(J.notification("textDocument/publishDiagnostics", params))

    def state_for(self, params: dict) -> DocState:
        uri = _obj(params.get("textDocument")).get("uri")
        if not isinstance(uri, str):
            raise J.JsonRpcError(J.INVALID_PARAMS, "missing textDocument.uri")
        st = self.states.get(uri)
        if st is None:
            raise J.JsonRpcError(J.INVALID_PARAMS, f"document is not open: {uri}")
        st = self.refresh(uri)
        assert st is not None
        return st

    def index_and_offset(self, params: dict):
        st = self.state_for(params)
        offset = st.doc.offset_at(params.get("position"))  # ParamsError -> InvalidParams
        idx = st.analysis.index if st.analysis is not None else None
        return st, idx, offset

    # -- features ---------------------------------------------------------------

    def on_hover(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return None
        return F.hover(idx, st.doc.index, offset)

    def on_definition(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return []
        return F.definition(idx, st.doc.index, st.doc.uri, offset)

    def on_references(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return []
        ctx = _obj(params.get("context"))
        more = []
        if idx.occurrence_at(offset) is not None:
            more = self.package_indexes(st)
        return F.references(idx, st.doc.index, st.doc.uri, offset, bool(ctx.get("includeDeclaration", True)),
                            more)

    def package_indexes(self, st: DocState) -> list:
        """The indexes of the package's other files (its own source roots)
        that the document's analysis did not load: each analyzed on its own,
        for references across the package (phase 2.1)."""
        from .. import project

        a = st.analysis
        graph = getattr(getattr(a, "scope", None), "graph", None)
        search = getattr(graph, "search", None)
        if graph is None or search is None or search.manifest is None:
            return []
        covered = set(graph.by_real_path.keys())
        open_docs: dict[str, DocState] = {}
        for other in self.states.values():
            open_docs[os.path.realpath(other.doc.path)] = other
        out = []
        files = 0
        for root in search.own_roots():
            for dirpath, dirnames, filenames in os.walk(root.dir):
                dirnames.sort()
                for fn in sorted(filenames):
                    if not fn.endswith(project.SOURCE_EXT):
                        continue
                    path = os.path.join(dirpath, fn)
                    real = os.path.realpath(path)
                    if real in covered or files >= MAX_REFERENCE_FILES:
                        continue
                    covered.add(real)
                    files += 1
                    idx = self.file_index(path, real, open_docs)
                    if idx is not None:
                        out.append(idx)
        return out

    def file_index(self, path: str, real: str, open_docs: dict) -> object:
        other = open_docs.get(real)
        if other is not None:
            for uri, s2 in self.states.items():
                if s2 is other:
                    self.refresh(uri)
            if other.analysis is not None:
                return other.analysis.index
            return None
        try:
            with open(path, "r", encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError):
            return None
        try:
            a = AN.analyze(path, text, None, self.overlay_for(""), None, self.target)
            return build_index(a)
        except Exception:
            self.log("references: cannot index " + path + ":\n" + traceback.format_exc(limit=-20), 2)
            return None

    def on_highlight(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return []
        return F.highlights(idx, st.doc.index, offset)

    def on_document_symbol(self, params: dict):
        st = self.state_for(params)
        idx = st.analysis.index if st.analysis is not None else None
        if idx is None:
            return []
        return F.document_symbols(idx, st.doc.index, self.hierarchical_symbols, st.doc.uri)

    def on_code_lens(self, params: dict):
        """"Run test" / "Run all tests" lenses on `test` blocks (phase 5a,
        decisions D-218)."""
        st = self.state_for(params)
        idx = st.analysis.index if st.analysis is not None else None
        if idx is None:
            return []
        return F.code_lenses(idx, st.doc.index, uri_to_path(st.doc.uri))

    def on_completion(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return {"isIncomplete": False, "items": []}
        return F.completion(idx, offset)

    def on_signature_help(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return None
        return F.signature_help(idx, offset)

    def on_prepare_rename(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            return None
        try:
            return F.prepare_rename(idx, st.doc.index, offset)
        except F.RenameError as exc:
            raise J.JsonRpcError(J.REQUEST_FAILED, str(exc)) from None

    def on_semantic_tokens(self, params: dict):
        st = self.state_for(params)
        idx = st.analysis.index if st.analysis is not None else None
        if idx is None:
            return {"data": []}
        return F.semantic_tokens(idx, st.doc.index)

    def on_rename(self, params: dict):
        st, idx, offset = self.index_and_offset(params)
        if idx is None:
            raise J.JsonRpcError(J.REQUEST_FAILED, "the document could not be analyzed")
        new_name = params.get("newName")
        if not isinstance(new_name, str):
            raise J.JsonRpcError(J.INVALID_PARAMS, "rename needs a string newName")
        try:
            return F.rename(idx, st.doc.index, st.doc.uri, offset, new_name)
        except F.RenameError as exc:
            raise J.JsonRpcError(J.REQUEST_FAILED, str(exc)) from None


    # -- formatting (phase 5.2, decisions D-313) ---------------------------------

    def open_doc(self, params: dict) -> TextDocument:
        """The open document of a request, without analyzing it."""
        uri = _obj(params.get("textDocument")).get("uri")
        if not isinstance(uri, str):
            raise J.JsonRpcError(J.INVALID_PARAMS, "missing textDocument.uri")
        doc = self.docs.get(uri)
        if doc is None:
            raise J.JsonRpcError(J.INVALID_PARAMS, f"document is not open: {uri}")
        return doc

    def on_formatting(self, params: dict):
        """The current text formatted: minimal whole-line edits, ``[]`` when
        nothing changes, ``null`` (and a log line) when the document cannot
        be formatted.  ``FormattingOptions`` are ignored: there is one
        style."""
        doc = self.open_doc(params)
        out = F.format_document(doc.text, doc.path)
        if out.edits is None:
            self.log(f"{doc.uri}: {out.message}", 3)
        return out.edits

    def on_range_formatting(self, params: dict):
        doc = self.open_doc(params)
        rng = _obj(params.get("range"))
        lo = doc.offset_at(rng.get("start"))
        hi = doc.offset_at(rng.get("end"))
        out = F.format_range(doc.text, doc.path, lo, hi)
        if out.edits is None:
            self.log(f"{doc.uri}: {out.message}", 3)
        return out.edits


def capabilities() -> dict:
    """Only what is implemented."""
    return {
        "positionEncoding": "utf-16",
        "textDocumentSync": {
            "openClose": True,
            "change": TEXT_SYNC_INCREMENTAL,
            "save": {"includeText": False},
        },
        "hoverProvider": True,
        "definitionProvider": True,
        "declarationProvider": True,
        "referencesProvider": True,
        "documentHighlightProvider": True,
        "documentSymbolProvider": True,
        "completionProvider": {"triggerCharacters": ["."], "resolveProvider": False},
        "signatureHelpProvider": {"triggerCharacters": ["(", ","], "retriggerCharacters": [")"]},
        "renameProvider": {"prepareProvider": True},
        "codeLensProvider": {"resolveProvider": False},
        "semanticTokensProvider": {"legend": F.semantic_legend(), "full": True, "range": False},
        "documentFormattingProvider": True,
        "documentRangeFormattingProvider": True,
    }


def _poll_seconds() -> float:
    try:
        return max(0.05, float(os.environ.get("CHARMI_LSP_PARENT_POLL", "5")))
    except ValueError:
        return 5.0


PARENT_POLL_SECONDS = _poll_seconds()


def process_alive(pid: int) -> bool:
    try:
        os.kill(pid, 0)
    except ProcessLookupError:
        return False
    except PermissionError:
        return True  # exists, owned by someone else
    except OSError:
        return True  # cannot tell (e.g. platform without signal 0): assume alive
    return True


def _obj(v: object) -> dict:
    """``v`` if it is a JSON object, else ``{}`` (malformed optional params)."""
    return v if isinstance(v, dict) else {}


def _version(v: object) -> int | None:
    return v if isinstance(v, int) and not isinstance(v, bool) else None


def _id_key(msg_id: object) -> object:
    # 1 and "1" are different ids in JSON-RPC.
    return (type(msg_id).__name__, msg_id if isinstance(msg_id, (int, str)) else repr(msg_id))


def main(argv: list[str] | None = None) -> int:
    import argparse

    ap = argparse.ArgumentParser(prog="python -m charmi0.lsp",
                                 description="Charmi language server (LSP 3.17 over stdio)")
    ap.add_argument("--stdio", action="store_true", help="use stdio (the default; accepted for vscode-languageclient)")
    ap.add_argument("--log-file", help="also append the server log to this file")
    ap.add_argument("--version", action="store_true", help="print the version and exit")
    ap.add_argument("--clientProcessId", help=argparse.SUPPRESS)
    args, _unknown = ap.parse_known_args(argv)
    if args.version:
        print(f"{SERVER_NAME} {SERVER_VERSION}")
        return 0
    # Protocol output goes to a private duplicate of fd 1; fd 1 itself (and
    # sys.stdout) is pointed at stderr so a stray print() anywhere in the
    # compiler can never corrupt the JSON-RPC stream.
    proto_out = os.fdopen(os.dup(sys.stdout.fileno()), "wb", buffering=0)
    try:
        sys.stdout.flush()
    except Exception:
        pass
    os.dup2(sys.stderr.fileno(), sys.stdout.fileno())
    sys.stdout = sys.stderr
    stdin = sys.stdin.buffer
    log_file = None
    if args.log_file:
        try:
            log_file = open(args.log_file, "a", encoding="utf-8")
        except OSError as exc:
            sys.stderr.write(f"cannot open log file {args.log_file}: {exc}\n")
    server = Server(J.MessageReader(stdin), J.MessageWriter(proto_out), log_file)
    try:
        code = server.serve()
    except KeyboardInterrupt:
        code = 1
    except Exception:  # never die with a traceback (and a blocked reader thread)
        server.log("server loop failed:\n" + traceback.format_exc(limit=-50), 1)
        code = 1
    try:
        proto_out.flush()
    except Exception:
        pass
    return code


def run_and_exit(entry, argv: list[str]) -> None:
    """Run ``entry(argv)`` and leave the process with its status.

    ``os._exit`` skips interpreter shutdown, which would otherwise wait on
    (or abort over) the daemon reader thread still blocked on stdin."""
    try:
        code = entry(argv)
    except SystemExit as exc:  # argparse --help / usage errors
        code = exc.code if isinstance(exc.code, int) else (0 if exc.code is None else 2)
    except BaseException:
        traceback.print_exc()
        code = 1
    for stream in (sys.stdout, sys.stderr, sys.__stdout__, sys.__stderr__):
        try:
            stream.flush()
        except Exception:
            pass
    os._exit(code if isinstance(code, int) else 1)
