"""A minimal LSP client for the tests: runs ``charmc lsp --stdio`` as a
subprocess and speaks real ``Content-Length``-framed JSON-RPC to it.

The server command is ``CHARMI_LSP_SERVER`` (split like a shell word list),
else HEAD's charmc (tests/compiler.py; decisions D-1455)."""

from __future__ import annotations

import json
import os
import queue
import re
import shlex
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# How long a wait for a response or notification may take before the test
# fails: generous, since ./ci.sh runs the lsp shards alongside the corpus and
# a std-heavy analysis (5f's test_env imports std.env, io, fs, process) took
# over 20 s at load ~70.  Only a hang reaches it; a test that expects no
# message passes its own short timeout.  CHARMI_TIMEOUT_SCALE multiplies it as
# it does run_tests.py's and examples/check.py's (D-1478): a gate at load 40
# timed out on test_minecraft's whole-server diagnostics, which pass alone.
DEFAULT_TIMEOUT = 120.0 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1"))


def server_argv() -> list[str]:
    """The command that starts the server (without ``--stdio``)."""
    cmd = os.environ.get("CHARMI_LSP_SERVER", "")
    if cmd.strip() != "":
        return shlex.split(cmd)
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import compiler  # noqa: E402
    return [compiler.charmc_binary(), "lsp"]


def uri_for(name: str) -> str:
    return "file://" + os.path.join(ROOT, "tests", "lsp", "virtual", name)


def frame(msg: object) -> bytes:
    body = json.dumps(msg).encode("utf-8")
    return f"Content-Length: {len(body)}\r\n\r\n".encode("ascii") + body


class ResponseError(Exception):
    def __init__(self, error: dict):
        super().__init__(f"{error.get('code')}: {error.get('message')}")
        self.code = error.get("code")
        self.message = error.get("message")


class LspClient:
    def __init__(self, extra_args: list[str] | None = None, env: dict | None = None,
                 argv: list[str] | None = None, cwd: str | None = None):
        full_env = dict(os.environ)
        if env:
            full_env.update(env)
        if argv is None:
            # The documented launch: `charmc lsp --stdio`.
            argv = server_argv() + ["--stdio"]
        self.proc = subprocess.Popen(
            argv + list(extra_args or []),
            stdin=subprocess.PIPE, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
            cwd=cwd if cwd is not None else ROOT, env=full_env,
        )
        self.next_id = 1
        self.messages: queue.Queue = queue.Queue()
        self.responses: dict = {}
        self.notifications: list[dict] = []
        self.stderr_lines: list[str] = []
        self.lock = threading.Lock()
        self.reader = threading.Thread(target=self._read_stdout, daemon=True)
        self.reader.start()
        self.err_reader = threading.Thread(target=self._read_stderr, daemon=True)
        self.err_reader.start()

    # -- transport ------------------------------------------------------------

    def _read_stdout(self) -> None:
        out = self.proc.stdout
        while True:
            length = None
            while True:
                line = out.readline()
                if not line:
                    self.messages.put(None)
                    return
                if line in (b"\r\n", b"\n"):
                    break
                name, _, value = line.decode("ascii").partition(":")
                if name.strip().lower() == "content-length":
                    length = int(value.strip())
            body = out.read(length)
            self.messages.put(json.loads(body.decode("utf-8")))

    def _read_stderr(self) -> None:
        for line in self.proc.stderr:
            with self.lock:
                self.stderr_lines.append(line.decode("utf-8", errors="replace"))

    def write_raw(self, data: bytes) -> None:
        self.proc.stdin.write(data)
        self.proc.stdin.flush()

    def send(self, msg: dict) -> None:
        self.write_raw(frame(msg))

    def _pump(self, timeout: float) -> bool:
        """Move one incoming message into responses/notifications."""
        try:
            msg = self.messages.get(timeout=timeout)
        except queue.Empty:
            return False
        if msg is None:
            raise EOFError("server closed its stdout\n" + "".join(self.stderr_lines[-40:]))
        if "id" in msg and "method" not in msg:
            self.responses[msg["id"]] = msg
        else:
            self.notifications.append(msg)
        return True

    # -- requests ---------------------------------------------------------------

    def request_async(self, method: str, params: object = None) -> int:
        msg_id = self.next_id
        self.next_id += 1
        msg = {"jsonrpc": "2.0", "id": msg_id, "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)
        return msg_id

    def wait_response(self, msg_id: object, timeout: float = DEFAULT_TIMEOUT) -> dict:
        deadline = time.monotonic() + timeout
        while msg_id not in self.responses:
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no response to request {msg_id}\n" + "".join(self.stderr_lines[-40:]))
            self._pump(left)
        return self.responses.pop(msg_id)

    def request(self, method: str, params: object = None, timeout: float = DEFAULT_TIMEOUT) -> object:
        msg = self.wait_response(self.request_async(method, params), timeout)
        if "error" in msg:
            raise ResponseError(msg["error"])
        return msg.get("result")

    def notify(self, method: str, params: object = None) -> None:
        msg = {"jsonrpc": "2.0", "method": method}
        if params is not None:
            msg["params"] = params
        self.send(msg)

    def wait_notification(self, method: str, pred=None, timeout: float = DEFAULT_TIMEOUT) -> dict:
        deadline = time.monotonic() + timeout
        seen = 0
        while True:
            while seen < len(self.notifications):
                n = self.notifications[seen]
                if n.get("method") == method and (pred is None or pred(n.get("params"))):
                    self.notifications.pop(seen)
                    return n.get("params")
                seen += 1
            left = deadline - time.monotonic()
            if left <= 0:
                raise TimeoutError(f"no {method} notification\n" + "".join(self.stderr_lines[-40:]))
            self._pump(left)

    def drain(self, quiet: float = 0.3) -> None:
        while self._pump(quiet):
            pass

    def sync(self) -> None:
        """A round trip: the server answers requests in order, so everything it sent before the
        answer has been read when this returns.  Use it instead of waiting for a quiet window."""
        try:
            self.request("charmi/sync")
        except ResponseError:  # method not found: the answer is all that matters
            pass

    # -- LSP helpers --------------------------------------------------------------

    def initialize(self, options: dict | None = None, capabilities: dict | None = None) -> dict:
        caps = capabilities if capabilities is not None else {
            "textDocument": {"documentSymbol": {"hierarchicalDocumentSymbolSupport": True}},
            "general": {"positionEncodings": ["utf-16"]},
        }
        result = self.request("initialize", {
            "processId": os.getpid(),
            "rootUri": "file://" + ROOT,
            "capabilities": caps,
            "initializationOptions": options if options is not None else {"diagnosticsDelayMs": 0},
            "clientInfo": {"name": "charmi-lsp-tests"},
        })
        self.notify("initialized", {})
        return result

    def diagnostics_for(self, uri: str, version: object = None, timeout: float = DEFAULT_TIMEOUT) -> list:
        def match(p):
            return p.get("uri") == uri and (version is None or p.get("version") == version)
        return self.wait_notification("textDocument/publishDiagnostics", match, timeout)["diagnostics"]

    def open(self, uri: str, text: str, version: int = 1) -> list:
        self.notify("textDocument/didOpen", {"textDocument": {
            "uri": uri, "languageId": "charmi", "version": version, "text": text}})
        return self.diagnostics_for(uri, version)

    def change(self, uri: str, version: int, changes: list) -> None:
        self.notify("textDocument/didChange", {"textDocument": {"uri": uri, "version": version},
                                               "contentChanges": changes})

    def pos(self, uri: str, line: int, character: int) -> dict:
        return {"textDocument": {"uri": uri}, "position": {"line": line, "character": character}}

    def shutdown_and_exit(self, timeout: float = DEFAULT_TIMEOUT) -> int:
        self.request("shutdown")
        self.notify("exit")
        return self.wait_exit(timeout)

    def server_cpu_time(self) -> float:
        """CPU seconds (user + system, all threads) the server process has
        used so far, from /proc; wall-clock time where /proc is unavailable.
        Timing assertions use differences of it, so a loaded host (or tests
        running in parallel shards) does not fail them."""
        try:
            with open(f"/proc/{self.proc.pid}/stat") as f:
                fields = f.read().rsplit(")", 1)[1].split()
            # fields[0] is the state (field 3); utime and stime are fields 14, 15.
            return (int(fields[11]) + int(fields[12])) / os.sysconf("SC_CLK_TCK")
        except (OSError, ValueError, IndexError):
            return time.monotonic()

    def wait_exit(self, timeout: float = DEFAULT_TIMEOUT) -> int:
        try:
            return self.proc.wait(timeout)
        finally:
            self.close()

    def close(self) -> None:
        if self.proc.poll() is None:
            try:
                self.proc.kill()
            except OSError:
                pass
            self.proc.wait(5)
        for f in (self.proc.stdin, self.proc.stdout, self.proc.stderr):
            try:
                f.close()
            except Exception:
                pass


def find(text: str, needle: str, nth: int = 0, delta: int = 0) -> tuple[int, int]:
    """(line, UTF-16 character) of the nth occurrence of ``needle`` (+delta chars)."""
    pos = -1
    for _ in range(nth + 1):
        pos = text.index(needle, pos + 1)
    pos += delta
    line = text.count("\n", 0, pos)
    line_start = text.rfind("\n", 0, pos) + 1
    seg = text[line_start:pos]
    units = sum(2 if ord(c) > 0xFFFF else 1 for c in seg)
    return line, units


def offset_to_pos(text: str, off: int) -> dict:
    """The LSP position (UTF-16) of character offset ``off`` of ``text``."""
    line = text.count("\n", 0, off)
    seg = text[text.rfind("\n", 0, off) + 1:off]
    return {"line": line, "character": sum(2 if ord(c) > 0xFFFF else 1 for c in seg)}


def pos_to_offset(text: str, pos: dict) -> int:
    """The character offset of LSP position ``pos`` (UTF-16) in ``text``."""
    lines = text.split("\n")
    off = sum(len(l) + 1 for l in lines[:pos["line"]])
    units = 0
    for c in lines[pos["line"]] if pos["line"] < len(lines) else "":
        if units >= pos["character"]:
            break
        units += 2 if ord(c) > 0xFFFF else 1
        off += 1
    return off


class Doc:
    """An open document of a server, queried at character offsets (the
    protocol-level replacement of the tests that called charmi0.lsp's
    features directly, decisions D-1455)."""

    def __init__(self, client: LspClient, name: str, text: str, uri: str | None = None):
        self.client = client
        self.text = text
        self.uri = uri if uri is not None else uri_for(name)
        self.diagnostics = client.open(self.uri, text)

    def codes(self) -> list:
        """[(code, 1-based line)] of the published diagnostics."""
        return [(d.get("code"), d["range"]["start"]["line"] + 1) for d in self.diagnostics]

    def symbols(self) -> list:
        return self.client.request("textDocument/documentSymbol", {"textDocument": {"uri": self.uri}}) or []

    def _p(self, off: int) -> dict:
        return {"textDocument": {"uri": self.uri}, "position": offset_to_pos(self.text, off)}

    def span(self, rng: dict) -> tuple[int, int]:
        return pos_to_offset(self.text, rng["start"]), pos_to_offset(self.text, rng["end"])

    def at(self, needle: str, nth: int = 0, delta: int = 0) -> int:
        pos = -1
        for _ in range(nth + 1):
            pos = self.text.index(needle, pos + 1)
        return pos + delta

    def hover(self, off: int):
        """(markdown, (start, end)) or None."""
        h = self.client.request("textDocument/hover", self._p(off))
        if h is None:
            return None
        rng = self.span(h["range"]) if "range" in h else None
        return h["contents"]["value"], rng

    def definition(self, off: int) -> list:
        """[(uri, start, end)] (offsets only for this document)."""
        r = self.client.request("textDocument/definition", self._p(off))
        if r is None:
            return []
        if isinstance(r, dict):
            r = [r]
        out = []
        for loc in r:
            if loc["uri"] == self.uri:
                out.append((loc["uri"],) + self.span(loc["range"]))
            else:
                out.append((loc["uri"], loc["range"]["start"]["line"], loc["range"]["start"]["character"]))
        return out

    def references(self, off: int, decl: bool = True) -> list:
        p = self._p(off)
        p["context"] = {"includeDeclaration": decl}
        r = self.client.request("textDocument/references", p) or []
        return sorted(self.span(l["range"]) for l in r if l["uri"] == self.uri)

    def highlights(self, off: int) -> list:
        r = self.client.request("textDocument/documentHighlight", self._p(off)) or []
        return sorted(self.span(h["range"]) for h in r)

    def rename(self, off: int, new: str):
        p = self._p(off)
        p["newName"] = new
        return self.client.request("textDocument/rename", p)

    def completion(self, off: int) -> list:
        r = self.client.request("textDocument/completion", self._p(off))
        if isinstance(r, dict):
            r = r.get("items", [])
        return r or []

    def tokens(self, legend: list, modifiers: list | None = None) -> list:
        """[(start, end, type name)] of the semantic tokens; with the
        ``modifiers`` legend, [(start, end, type name, [modifier names])]."""
        r = self.client.request("textDocument/semanticTokens/full", {"textDocument": {"uri": self.uri}})
        data = r["data"]
        out, line, ch = [], 0, 0
        for i in range(0, len(data), 5):
            dl, dc, ln, ty, m = data[i], data[i + 1], data[i + 2], data[i + 3], data[i + 4]
            line += dl
            ch = ch + dc if dl == 0 else dc
            s = pos_to_offset(self.text, {"line": line, "character": ch})
            e = pos_to_offset(self.text, {"line": line, "character": ch + ln})
            if modifiers is None:
                out.append((s, e, legend[ty]))
            else:
                out.append((s, e, legend[ty], [modifiers[k] for k in range(len(modifiers)) if m & (1 << k)]))
        return out

    def close(self) -> None:
        self.client.notify("textDocument/didClose", {"textDocument": {"uri": self.uri}})


class Shared:
    """One initialized server for a test class (``setUpClass``)."""

    client: LspClient | None = None
    legend: list = []
    modifiers: list = []

    @classmethod
    def start(cls, env: dict | None = None) -> LspClient:
        c = LspClient(env=env)
        caps = c.initialize()["capabilities"]
        leg = caps.get("semanticTokensProvider", {}).get("legend", {})
        cls.legend = leg.get("tokenTypes", [])
        cls.modifiers = leg.get("tokenModifiers", [])
        return c


def charmc_check(path: str, cwd: str | None = None, timeout: float = 300) -> list[tuple]:
    """[(path, 1-based line, 1-based column, severity, code, message)] of
    `charmc check --error-format=short PATH` (the binary of the server
    command), the protocol-level reference for the published diagnostics."""
    argv = server_argv()
    binary = argv[0]  # `charmc lsp`: the charmc binary
    p = subprocess.run([binary, "check", "--error-format=short", path], cwd=cwd or ROOT,
                       capture_output=True, timeout=timeout)
    out = []
    pat = re.compile(r"^(.*?):(\d+):(\d+): (error|warning|note|help)\[(\w+)\]: (.*)$")
    for line in (p.stdout + p.stderr).decode("utf-8", errors="replace").splitlines():
        m = pat.match(line)
        if m:
            out.append((m.group(1), int(m.group(2)), int(m.group(3)), m.group(4), m.group(5), m.group(6)))
    return out


# The server's fmt findings (plugin and built-in rules), and the codes `charmc check` gives the same findings.
# The check lints only an error-free program of the package around its working directory, the server every package
# file it opens, so a comparison of the compiler's own diagnostics leaves both out.
FMT_SOURCE = "charmi-fmt"
FMT_CODES = ("W009", "D030")


def compiler_diagnostics(diags: list) -> list:
    """The published diagnostics `diags` without the server's fmt findings."""
    return [d for d in diags if d.get("source") != FMT_SOURCE]
