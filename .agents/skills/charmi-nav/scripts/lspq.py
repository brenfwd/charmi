#!/usr/bin/env python3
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

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import ctx

REQUEST_SECONDS = 20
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


class Server:
    """A `charmc lsp` process spoken to over stdio; one per invocation."""

    def __init__(self, compiler: str, top: str, root: str):
        env = dict(os.environ, CHARMI_STDLIB=os.path.join(top, "std"))
        self.proc = subprocess.Popen([compiler, "lsp"], stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                     stderr=subprocess.DEVNULL, cwd=root, env=env)
        self.next_id = 0
        self.opened: set[str] = set()
        self.buffer = b""
        self.request("initialize", {"processId": os.getpid(), "rootUri": "file://" + root, "capabilities": {},
                                    "initializationOptions": {"diagnosticsDelayMs": 60000}})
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
        left = deadline - time.monotonic()
        if left <= 0 or not select.select([self.proc.stdout], [], [], left)[0]:
            raise NoAnswer(f"no answer in {REQUEST_SECONDS} s")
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
        return json.loads(rest[:length])

    def request(self, method: str, params: dict | None):
        self.next_id += 1
        self.write({"jsonrpc": "2.0", "id": self.next_id, "method": method, "params": params})
        deadline = time.monotonic() + REQUEST_SECONDS
        while True:
            message = self.read_message(deadline)
            if message.get("id") == self.next_id and "method" not in message:
                return message.get("result")

    def open(self, path: str) -> str:
        uri = "file://" + path
        if uri not in self.opened:
            self.opened.add(uri)
            with open(path, encoding="utf-8", errors="replace") as f:
                text = f.read()
            self.notify("textDocument/didOpen",
                        {"textDocument": {"uri": uri, "languageId": "charmi", "version": 1, "text": text}})
        return uri

    def at(self, method: str, path: str, line: int, col: int):
        """A position request; `line` and `col` are 1-based (columns count UTF-16 units, as the protocol does)."""
        uri = self.open(path)
        return self.request(method, {"textDocument": {"uri": uri}, "position": {"line": line - 1, "character": col - 1}})

    def close(self) -> None:
        try:
            self.request("shutdown", None)
            self.notify("exit", None)
            self.proc.wait(timeout=5)
        except (NoAnswer, subprocess.TimeoutExpired):
            self.proc.kill()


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


class Target:
    """`FILE:LINE[:WORD|:COL]`: a place in a file, and the columns to ask about on that line."""

    def __init__(self, spec: str):
        parts = spec.split(":")
        if len(parts) < 2 or not parts[1].isdigit():
            sys.exit(f"lspq: expected FILE:LINE[:WORD] (e.g. charmc/src/types.charmi:2114:is_integer), got {spec}")
        self.path = os.path.abspath(ctx.resolve(parts[0]))
        self.line = int(parts[1])
        lines = ctx.read_lines(self.path)
        if not 1 <= self.line <= len(lines):
            sys.exit(f"lspq: {parts[0]} has {len(lines)} lines")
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
            sys.exit(f"lspq: `{want}` is not on {parts[0]}:{self.line}: {self.text.strip()[:100]}")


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
    entry = next((e for e in ctx.entries_of(path, ctx.read_lines(path), consts=True)
                  if e.start == line and name in ("", e.name)), None)
    return f"{rel}:{entry.start}-{entry.end}" if entry else f"{rel}:{line}"


def start(top: str, path: str) -> tuple[Server | None, str]:
    """The server for `path`'s package, or None and why not."""
    compiler, stale = ctx.pick_compiler(top)
    if not compiler:
        return None, "no compiler built (./x dev)"
    note = "compiler older than charmc/src (./x dev)" if stale else ""
    try:
        return Server(compiler, top, package_root(path, top)), note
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
    pattern = rf"\b(fn|macro|const) +{re.escape(args.name)}\b"
    paths = args.paths or ["charmc", "std", "examples", "tests"]
    globs = [f":(glob){p}/**/*.charmi" if os.path.isdir(os.path.join(top, p)) else p for p in paths]
    grep = subprocess.run(["git", "-C", top, "grep", "-nE", pattern, "--", *globs], capture_output=True, text=True,
                          check=False)
    hits = []
    for row in grep.stdout.splitlines():
        path, line, text = row.split(":", 2)
        m = re.search(rf"\b{re.escape(args.name)}\b", text)
        hits.append((os.path.join(top, path), int(line), utf16_col(text, m.start()), text))
    if not hits:
        print(f"no definition of `{args.name}` under {' '.join(paths)}")
        return 1
    server, note = start(top, hits[0][0])
    shown = hits[: args.n]
    for path, line, col, text in shown:
        print(describe(top, path, line))
        try:
            lines = hover_text(server.at("textDocument/hover", path, line, col), top) if server else []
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


def main(argv: list[str]) -> int:
    p = argparse.ArgumentParser(prog="./x", description=__doc__.split("\n")[0])
    sub = p.add_subparsers(dest="cmd", required=True)
    s = sub.add_parser("sig", help="signature, kind and doc comment of each definition of NAME (no body)")
    s.add_argument("name")
    s.add_argument("paths", nargs="*")
    s.add_argument("-n", type=int, default=5, help="definitions to show (default 5)")
    for name, text in (("hover", "types and signatures of the names on a line: FILE:LINE[:WORD]"),
                       ("def", "the same, and where each name is defined (methods and `Self` resolved)")):
        h = sub.add_parser(name, help=text)
        h.add_argument("targets", nargs="+", metavar="FILE:LINE[:WORD]")
    args = p.parse_args(argv)
    top = ctx.git("rev-parse", "--show-toplevel") or ctx.ROOT
    return cmd_sig(args, top) if args.cmd == "sig" else cmd_hover(args, top)


if __name__ == "__main__":
    try:
        sys.exit(main(sys.argv[1:]))
    except BrokenPipeError:
        sys.exit(0)
