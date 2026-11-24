"""Semantic answers from the language server, one shot: ./x sig | hover | def.

Starts `charmc lsp`, opens the files named, asks, prints a few lines and exits.  Hover and definition cost well under
a second even inside charmc/src (the server analyzes one document); package-wide references do not, so uses of a
name stay with `./x uses` (text).  When the server has no answer (the tree does not compile, or the compiler is
older than the tree), each command falls back to what the declaration's text says.
Standard library only (run with `python3 -I`).
"""

from __future__ import annotations

import argparse
import json
import os
import re
import select
import subprocess
import sys
import time

from xcli.charmi_lang import CHARMI_DECL
from xcli.common import ROOT, Entry, dispatch, entries_of, git, per_name, pick_compiler, read_lines, resolve
from xcore import text as xtext
from xcore.nav import all_sources, definition_hits, definition_pattern, word_ere

REQUEST_SECONDS = 20
DIAGNOSTICS_SECONDS = 90  # a check of a file that imports the compiler takes ~10 s idle and more than 20 s under load
SLOW_CHECK_SECONDS = 5  # a check slower than this ends with a note on the cost
NOT_CHECKED = 3  # exit code of `./x check FILE...` when the server gave no answer: neither "errors" (1) nor "clean" (0)
NO_DIAGNOSTICS = 60000  # diagnosticsDelayMs for probes that never wait for diagnostics
IMMEDIATE_DIAGNOSTICS = 0
MAX_HOVER_LINES = 10
MAX_TARGETS = 12
IDENT = re.compile(r"[A-Za-z_]\w*")
KEYWORDS = frozenset((
    "pub", "fn", "let", "var", "const", "if", "else", "match", "for", "while", "return", "import", "struct",
    "enum", "union", "interface", "test", "defer", "errdefer", "comptime", "and", "or", "not", "is", "in", "as",
    "true", "false", "unsafe", "mut", "break", "continue", "macro", "extern", "Self", "self",
))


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


class Target:
    """`FILE:LINE[:WORD|:COL]`: a place in a file, and the columns to ask about on that line."""

    def __init__(self, spec: str):
        parts = spec.split(":")
        if len(parts) < 2 or not parts[1].isdigit():
            sys.exit(f"x hover/def: expected FILE:LINE[:WORD] (e.g. charmc/src/sema/types.charmi:2114:is_integer), got {spec}")
        self.path = os.path.abspath(resolve(parts[0]))
        self.line = int(parts[1])
        lines = read_lines(self.path)
        if not 1 <= self.line <= len(lines):
            sys.exit(f"x hover/def: {parts[0]} has {len(lines)} lines")
        self.text = lines[self.line - 1]
        want = parts[2] if len(parts) > 2 else ""
        self.places: list[tuple[str, int]] = []  # (word, 1-based UTF-16 column)
        if want.isdigit():
            self.places.append(("", int(want)))
            return
        seen: set[str] = set()
        for m in IDENT.finditer(self.text.split("//")[0] if not want else self.text):
            word = m.group(0)
            if (want and word != want) or (not want and (word in KEYWORDS or word in seen)):
                continue
            seen.add(word)
            self.places.append((word, utf16_col(self.text, m.start())))
            if want:
                break
        if want and not self.places:
            sys.exit(f"x hover/def: `{want}` is not on {parts[0]}:{self.line}: {self.text.strip()[:100]}")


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


def describe(top: str, path: str, line: int, name: str = "") -> str:
    """`path:start-end` of the declaration of `name` (any name when empty) that starts on `line`, else `path:line`:
    a parameter's definition is on its function's first line, and is not the function."""
    rel = os.path.relpath(path, top)
    if not os.path.isfile(path):
        return f"{rel}:{line}"
    entry = next((e for e in entries_of(path, read_lines(path), consts=True)
                  if e.start == line and name in ("", e.name)), None)
    return f"{rel}:{entry.start}-{entry.end}" if entry else f"{rel}:{line}"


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


def cmd_hover(args: argparse.Namespace, top: str) -> int:
    targets = [Target(spec) for spec in args.targets[:MAX_TARGETS]]
    server, note = start(top, targets[0].path)
    status = 0
    for target in targets:
        rel = os.path.relpath(target.path, top)
        print(f"== {rel}:{target.line}  {target.text.strip()[:110]}")
        answered = False
        for word, col in target.places[:8]:
            try:
                result = server.at("textDocument/hover", target.path, target.line, col) if server else None
                lines = hover_text(result, top)
            except NoAnswer as e:
                note, server, lines = str(e), None, []
            if not lines:
                continue
            answered = True
            where = ""
            if args.cmd == "def":
                try:
                    found = server.at("textDocument/definition", target.path, target.line, col) or []
                except NoAnswer:
                    found = []
                if found:
                    where = "  -> " + describe(top, *location_text(top, found[0]), word)
            print(f"{word or col}{where}")
            for line in lines:
                print(f"  {line}")
        if not answered:
            status = 1
            print(f"  no answer from the language server{': ' + note if note else ''}; read the line's names with ./x sym")
    if server:
        server.close()
    return status


def cmd_sig(args: argparse.Namespace, top: str) -> int:
    """The signature, kind and doc comment of each definition of NAME: what a reader of the body is usually after."""
    pattern = definition_pattern(args.name)
    hits = []
    for path, line, text in definition_hits(top, pattern, args.paths):
        m = re.search(rf"\b{re.escape(args.name)}\b", text)
        hits.append((os.path.join(top, path), line, utf16_col(text, m.start()), text))
    if not hits:
        print(f"no definition of `{args.name}` under {' '.join(args.paths) or all_sources()}")
        return 1
    charmi_hits = [h for h in hits if h[0].endswith(".charmi")]
    server, note = start(top, charmi_hits[0][0]) if charmi_hits else (None, "not a Charmi file")
    shown = hits[: args.n]
    for path, line, col, text in shown:
        print(describe(top, path, line))
        try:
            lines = hover_text(server.at("textDocument/hover", path, line, col), top) \
                if server and path.endswith(".charmi") else []
        except NoAnswer as e:
            note, server, lines = str(e), None, []
        if not lines:
            lines = [text.strip().rstrip("{").rstrip() + f"   (declaration text only{': ' + note if note else ''})"]
        for out in lines:
            print(f"  {out}")
    if len(hits) > len(shown):
        rest = hits[len(shown):]
        print(f"({len(rest)} more definitions: " + ", ".join(describe(top, p, ln) for p, ln, _, _ in rest[:10])
              + (" ..." if len(rest) > 10 else "") + "; pass a path or -n)")
    if server:
        server.close()
    return 0


FILE_LOCAL_NOTE = "file-local; ./x check before committing"


def diagnostic_line(top: str, path: str, diagnostic: dict) -> str:
    """`path:line code message` (the first line of the message)."""
    line = diagnostic["range"]["start"]["line"] + 1
    message = diagnostic["message"].split("\n")[0]
    shown = os.path.relpath(path, top) if path.startswith(top + "/") else path
    return f"{shown}:{line} {diagnostic.get('code', '')} {message}"


def check_files(files: list[str], clock=time.monotonic, starter=start) -> int:
    """`./x check FILE.charmi...`: the language server's diagnostics for each file.  Exit 1 when there are any, 0 when
    clean, NOT_CHECKED (3) when the server gave no answer in DIAGNOSTICS_SECONDS (or did not start): never read as
    "has errors" or "clean".  The server analyzes one document, so cross-file errors need the whole-compiler
    `./x check`.  `clock` and `starter` are for tests."""
    top = top_level()
    paths = list(dict.fromkeys(os.path.abspath(resolve(f)) for f in files))
    server, note = starter(top, paths[0], IMMEDIATE_DIAGNOSTICS)
    if not server:
        print(f"x check: {note}; not checked (run ./x q check)")
        return NOT_CHECKED
    server.clock = clock
    if note:
        print(f"x check: {note}; diagnostics may be wrong")
    began = clock()
    count = 0
    try:
        published = server.diagnostics(paths)
    except NoAnswer:
        shown = ", ".join(os.path.relpath(p, top) if p.startswith(top + "/") else p for p in server.unanswered(paths))
        print(f"x check: {shown}: no answer from the language server in {DIAGNOSTICS_SECONDS} s; "
              "not checked (run ./x q check)")
        return NOT_CHECKED
    finally:
        server.close()
    for path in paths:
        for diagnostic in published[path]:
            print(diagnostic_line(top, path, diagnostic))
            count += 1
    print(f"{count} diagnostics in {len(paths)} file(s)" if count else "ok")
    print(FILE_LOCAL_NOTE)
    elapsed = clock() - began
    if elapsed > SLOW_CHECK_SECONDS:
        print(f"({elapsed:.1f} s: this file imports most of the compiler; ./x q check costs about the same)")
    return 1 if count else 0


MAX_SIGS = 25
STRING_LITERAL = re.compile(r'"(?:[^"\\]|\\.)*"')
LOCAL_BINDING = re.compile(r"\b(?:let|var) +(?:mut +)?([A-Za-z_]\w*)|\b([A-Za-z_]\w*) *:(?!:)")
NOT_CALLEE_DIRS = ("tests/", "examples/")  # their fixtures define throwaway functions and types


def referenced_names(lines: list[str], own: str) -> list[str]:
    """The identifiers of a body (comments dropped; keywords, `own`, and names the body binds as parameters or
    locals skipped) in order of first appearance."""
    code = [STRING_LITERAL.sub('""', text).split("//")[0] for text in lines]
    bound = {m[m.lastindex] for text in code for m in LOCAL_BINDING.finditer(text)}
    seen: dict[str, None] = {}
    for text in code:
        for m in IDENT.finditer(text):
            if m.group(0) not in KEYWORDS and m.group(0) != own and m.group(0) not in bound:
                seen.setdefault(m.group(0))
    return list(seen)


def callee_definitions(top: str, names: list[str], near: str) -> dict[str, tuple[str, int, str]]:
    """{name: (path, line, declaration text)} of the function or type each of `names` is declared as, one tracked
    `.charmi` definition each (the one in the file `near` when there is one)."""
    pattern = word_ere(rf"(fn|macro|const) +({'|'.join(map(re.escape, names))})")
    found: dict[str, tuple[str, int, str]] = {}
    for path, line, text in definition_hits(top, pattern, []):
        m = CHARMI_DECL.match(text)
        name = m and (m.group("name") or m.group("tname"))
        fixture = path.startswith(NOT_CALLEE_DIRS) and not near.startswith(NOT_CALLEE_DIRS)
        if name in names and path.endswith(".charmi") and not fixture and (name not in found or path == near):
            found[name] = (path, line, text)
    return found


def describe_definitions(name: str, paths: list[str]) -> int:
    """`find`'s definition part: what `sig NAME` prints (the core calls it through the Charmi language)."""
    return cmd_sig(argparse.Namespace(name=name, paths=paths, n=3), xtext.ROOT)


def print_signatures(top: str, path: str, lines: list[str], entry: Entry) -> None:
    """After a printed body: one line per distinct function or type it references, with its signature from the
    language server (the declaration's text when there is no answer)."""
    near = os.path.relpath(path, top)
    names = referenced_names(lines[entry.start - 1:entry.end], entry.name)
    found = callee_definitions(top, names, near) if names else {}
    shown = [n for n in names if n in found][:MAX_SIGS]
    print(f"-- signatures of what the body references: {len(shown)}"
          + (f" of {len(found)}" if len(found) > len(shown) else ""))
    server, _ = start(top, path) if shown else (None, "")
    for name in shown:
        where, line, text = found[name]
        signature = text.strip().rstrip("{").rstrip()
        if server:
            col = utf16_col(text, re.search(rf"\b{re.escape(name)}\b", text).start())
            try:
                lines_of = hover_text(server.at("textDocument/hover", os.path.join(top, where), line, col), top)
                signature = lines_of[0] if lines_of else signature
            except NoAnswer:
                server.close()
                server = None
        print(f"  {signature}\t{where}:{line}")
    if server:
        server.close()


def add_sig(sub) -> None:
    s = sub.add_parser("sig")
    s.add_argument("name")
    s.add_argument("paths", nargs="*")
    s.add_argument("-n", type=int, default=5, help="definitions to show (default 5)")
    s.set_defaults(run=run_sig)


def add_hover(sub) -> None:
    h = sub.add_parser("hover")
    h.add_argument("targets", nargs="+", metavar="FILE:LINE[:WORD]")
    h.set_defaults(run=run_hover)


def add_def(sub) -> None:
    h = sub.add_parser("def")
    h.add_argument("targets", nargs="+", metavar="FILE:LINE[:WORD]")
    h.set_defaults(run=run_hover)


ADDERS = {"sig": add_sig, "hover": add_hover, "def": add_def}


def top_level() -> str:
    return git("rev-parse", "--show-toplevel") or ROOT


@per_name
def run_sig(args: argparse.Namespace) -> int:
    return cmd_sig(args, top_level())


def run_hover(args: argparse.Namespace) -> int:  # `def` is hover plus the definition (args.cmd tells them apart)
    return cmd_hover(args, top_level())


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
