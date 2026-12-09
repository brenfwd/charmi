"""The language-server client behind `./x py`'s helpers (hover, defn, refs, diagnostics, fix, rename): one session per
package, fed the staged text.  The verbs `./x hover|def|sig|check` forward to `charmi code` (tools/xcli/code.py); this
client goes when `charmi code` takes staged overlays and applies edits (docs/design/agent-lsp-cli.md, step 2).
Standard library only (run with `python3 -I`)."""

from __future__ import annotations

import json
import os
import re
import select
import subprocess
import time

from xcli.common import ROOT, pick_compiler

REQUEST_SECONDS = 20
DIAGNOSTICS_SECONDS = 90  # a check of a file that imports the compiler takes ~10 s idle and more than 20 s under load
NO_DIAGNOSTICS = 60000  # diagnosticsDelayMs for probes that never wait for diagnostics
IMMEDIATE_DIAGNOSTICS = 0
MAX_HOVER_LINES = 10


class NoAnswer(Exception):
    """The server did not answer in time or went away."""


class ServerError(Exception):
    """The server answered a request with an error (its message)."""


class Server:
    """A `charmc lsp` process spoken to over stdio; one per invocation."""

    def __init__(self, compiler: str, top: str, root: str, diagnostics_delay_ms: int = NO_DIAGNOSTICS):
        env = dict(os.environ, CHARMI_STDLIB=os.path.join(top, "std"))
        self.proc = subprocess.Popen([compiler, "lsp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, cwd=root, env=env)
        self.next_id = 0
        self.opened: set[str] = set()
        self.versions: dict[str, int] = {}
        self.texts: dict[str, str] = {}  # the text each open document has on the server
        self.published: dict[str, list[dict]] = {}  # uri -> the latest diagnostics
        self.logs: list[str] = []  # window/logMessage texts, in order
        self.buffer = b""
        self.clock = time.monotonic  # injected by tests
        self.request("initialize", {"processId": os.getpid(), "rootUri": "file://" + root, "capabilities": {},
                                    "initializationOptions": {"diagnosticsDelayMs": diagnostics_delay_ms}})
        self.notify("initialized", {})

    def write(self, message: dict) -> None:
        body = json.dumps(message).encode()
        try:
            self.proc.stdin.write(b"Content-Length: %d\r\n\r\n" % len(body) + body)
            self.proc.stdin.flush()
        except OSError as e:
            raise NoAnswer(str(e)) from e

    def notify(self, method: str, params: dict | None) -> None:
        self.write({"jsonrpc": "2.0", "method": method, "params": params})

    def fill(self, deadline: float) -> None:
        left = deadline - self.clock()
        if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
            raise NoAnswer("no answer in time")
        chunk = os.read(self.proc.stdout.fileno(), 1 << 16)
        if not chunk:
            raise NoAnswer("the server exited")
        self.buffer += chunk

    def read_message(self, deadline: float) -> dict:
        while b"\r\n\r\n" not in self.buffer:
            self.fill(deadline)
        head, rest = self.buffer.split(b"\r\n\r\n", 1)
        length = int(re.search(rb"content-length: *(\d+)", head, re.IGNORECASE).group(1))
        while len(rest) < length:
            self.fill(deadline)
            head, rest = self.buffer.split(b"\r\n\r\n", 1)
        self.buffer = rest[length:]
        message = json.loads(rest[:length])
        self.observe(message)
        return message

    def observe(self, message: dict) -> None:
        """Remember the notifications a request loop would otherwise drop."""
        method = message.get("method")
        if method == "textDocument/publishDiagnostics":
            self.published[message["params"]["uri"]] = message["params"]["diagnostics"]
        elif method == "window/logMessage":
            self.logs.append(message["params"].get("message", ""))

    def request(self, method: str, params: dict | None, raise_errors: bool = False):
        """The result of a request; with `raise_errors`, an error answer is a ServerError (else it is a None result)."""
        self.next_id += 1
        self.write({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        deadline = self.clock() + REQUEST_SECONDS
        while True:
            message = self.read_message(deadline)
            if message.get("id") == self.next_id and "method" not in message:
                if raise_errors and "error" in message:
                    raise ServerError(message["error"].get("message", "request failed"))
                return message.get("result")

    def sync(self, path: str, text: str) -> str:
        """Make the server's copy of `path` read `text` (didOpen the first time, then didChange); returns the uri."""
        uri = "file://" + path
        if uri not in self.opened:
            self.opened.add(uri)
            self.versions[uri] = 1
            self.texts[uri] = text
            self.notify("textDocument/didOpen",
                        {"textDocument": {"uri": uri, "languageId": "charmi", "version": 1, "text": text}})
        elif self.texts[uri] != text:
            self.versions[uri] += 1
            self.texts[uri] = text
            self.published.pop(uri, None)
            self.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": self.versions[uri]},
                                                   "contentChanges": [{"text": text}]})
        return uri

    def open(self, path: str) -> str:
        uri = "file://" + path
        if uri not in self.opened:
            with open(path, encoding="utf-8", errors="replace") as f:
                self.sync(path, f.read())
        return uri

    def at(self, method: str, path: str, line: int, col: int):
        """A position request; `line` and `col` are 1-based (columns count UTF-16 units, as the protocol does)."""
        uri = self.open(path)
        return self.request(method, {"textDocument": {"uri": uri}, "position": {"line": line - 1, "character": col - 1}})

    def diagnostics(self, paths: list[str], seconds: float = DIAGNOSTICS_SECONDS) -> dict[str, list[dict]]:
        """Open `paths` and wait (at most `seconds`) for the server to publish diagnostics for each:
        {path: [diagnostic]}."""
        uris = {self.open(path): path for path in paths}
        deadline = self.clock() + seconds
        while any(uri not in self.published for uri in uris):
            self.read_message(deadline)
        return {path: self.published[uri] for uri, path in uris.items()}

    def unanswered(self, paths: list[str]) -> list[str]:
        """The `paths` the server has published nothing for."""
        return [path for path in paths if "file://" + path not in self.published]

    def close(self) -> None:
        try:
            self.request("shutdown", None)
            self.notify("exit", None)
            self.proc.wait(timeout=5)
        except (NoAnswer, subprocess.TimeoutExpired):
            self.proc.kill()
        for pipe in (self.proc.stdin, self.proc.stdout):
            pipe.close()


def utf16_col(text: str, index: int) -> int:
    """The 1-based UTF-16 column of the character at `index` of `text`."""
    return len(text[:index].encode("utf-16-le")) // 2 + 1


def package_root(path: str, top: str) -> str:
    """The nearest directory at or above `path` with a charmi.toml, else the repository."""
    folder = os.path.dirname(path)
    while folder.startswith(top) and folder != top:
        if os.path.isfile(os.path.join(folder, "charmi.toml")):
            return folder
        folder = os.path.dirname(folder)
    return top


def utf16_index(line: str, column: int) -> int:
    """The index into `line` of the 0-based UTF-16 `column` (the inverse of `utf16_col`; clamped to the line's end)."""
    units = 0
    for index, char in enumerate(line):
        if units >= column:
            return index
        units += 2 if ord(char) > 0xFFFF else 1
    return len(line)


def text_offset(text: str, position: dict, starts: list[int]) -> int:
    """The index into `text` of a protocol position (0-based line, UTF-16 character); `starts` are the indices where
    its lines start."""
    line = position["line"]
    if line >= len(starts):
        return len(text)
    end = starts[line + 1] - 1 if line + 1 < len(starts) else len(text)
    return starts[line] + utf16_index(text[starts[line]:end].removesuffix("\r"), position["character"])


def apply_text_edits(text: str, edits: list[dict]) -> str:
    """`text` with LSP TextEdits applied (positions in UTF-16 units, all relative to the original text)."""
    starts = [0] + [i + 1 for i, c in enumerate(text) if c == "\n"]
    spans = sorted(((text_offset(text, e["range"]["start"], starts), text_offset(text, e["range"]["end"], starts),
                     e["newText"]) for e in edits), key=lambda s: s[:2])  # stable: same-position inserts keep their order
    out, last = [], 0
    for begin, end, new in spans:
        if end < begin or begin < last:
            raise ValueError("overlapping text edits")
        out += [text[last:begin], new]
        last = end
    return "".join(out) + text[last:]
def hover_text(result, top: str = "") -> list[str]:
    """A hover result as plain lines: the code, then the notes, without Markdown fences and rules; paths under
    `top` are printed relative to it."""
    if not result:
        return []
    contents = result.get("contents")
    value = contents.get("value", "") if isinstance(contents, dict) else str(contents or "")
    if top:
        value = value.replace(top.rstrip("/") + "/", "")
    lines = [ln.rstrip() for ln in value.split("\n") if ln.strip() and not ln.startswith("```") and ln.strip() != "---"]
    if len(lines) > MAX_HOVER_LINES:
        lines = lines[:MAX_HOVER_LINES] + [f"({len(lines) - MAX_HOVER_LINES} more lines)"]
    return [ln if len(ln) <= 200 else ln[:197] + "..." for ln in lines]


def location_text(top: str, location: dict) -> tuple[str, int]:
    path = location["uri"].removeprefix("file://")
    return path, location["range"]["start"]["line"] + 1
def start(top: str, path: str, diagnostics_delay_ms: int = NO_DIAGNOSTICS) -> tuple[Server | None, str]:
    """The server for `path`'s package, or None and why not."""
    compiler, stale = pick_compiler(top)
    if not compiler:
        return None, "no compiler built (./x dev)"
    note = "compiler older than charmc/src (./x dev)" if stale else ""
    try:
        return Server(compiler, top, package_root(path, top), diagnostics_delay_ms), note
    except (NoAnswer, OSError) as e:
        return None, f"the language server did not start: {e}"

def diagnostic_line(top: str, path: str, diagnostic: dict) -> str:
    """`path:line code message` (the first line of the message)."""
    line = diagnostic["range"]["start"]["line"] + 1
    message = diagnostic["message"].split("\n")[0]
    shown = os.path.relpath(path, top) if path.startswith(top + "/") else path
    return f"{shown}:{line} {diagnostic.get('code', '')} {message}"

