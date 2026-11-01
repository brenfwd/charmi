"""A minimal LSP client for the tests: runs ``python -m charmi0.lsp --stdio``
as a subprocess and speaks real ``Content-Length``-framed JSON-RPC to it."""

from __future__ import annotations

import json
import os
import queue
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# How long a wait for a response or notification may take before the test
# fails: generous, since ./ci.sh runs the lsp shards alongside the corpus and
# a std-heavy analysis (5f's test_env imports std.env, io, fs, process) took
# over 20 s at load ~70.  Only a hang reaches it; a test that expects no
# message passes its own short timeout.
DEFAULT_TIMEOUT = 120.0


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
            # The documented launch: `python -m charmi0.lsp --stdio` from the repo root.
            argv = [sys.executable, "-m", "charmi0.lsp", "--stdio"]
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
