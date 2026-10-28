"""JSON-RPC 2.0 over a byte stream with LSP ``Content-Length`` framing.

The base protocol (LSP 3.17 "Base Protocol")::

    Content-Length: 52\\r\\n
    \\r\\n
    {"jsonrpc":"2.0","id":1,"method":"initialize",...}

``MessageReader.read`` blocks until one whole message has arrived, however
the bytes are split across reads (``readline``/``read`` on a buffered binary
stream loop until the requested amount is available).  Header names are
case-insensitive; ``Content-Type`` is accepted and ignored; a bare ``\\n``
line terminator is tolerated.

Bad input never desynchronizes the stream for later messages:

* a malformed header block (a line without ``:``, too many or too long
  lines, a bad ``Content-Length``) is consumed up to its blank line, and so is
  its body when a usable ``Content-Length`` was among the headers; then a
  ``FramingError`` is raised so the server can log it and keep reading;
* bytes that precede a ``Content-Length`` header on the same line (the rest
  of a body whose ``Content-Length`` was too small, or other garbage) are
  dropped with a ``FramingError`` and the header is parsed as the start of
  the next frame;
* a body that is not JSON -- including JSON nested too deeply for the
  decoder -- is a ``ParseError`` (the server answers -32700);
* a body that is JSON ``null`` decodes to ``NULL_BODY``, not to ``None``,
  which ``read`` reserves for end of input.

``MessageWriter.write`` serializes one message and writes header + body in
a single call under a lock, so concurrent writers never interleave frames.
"""

from __future__ import annotations

import json
import threading

# JSON-RPC / LSP error codes.
PARSE_ERROR = -32700
INVALID_REQUEST = -32600
METHOD_NOT_FOUND = -32601
INVALID_PARAMS = -32602
INTERNAL_ERROR = -32603
SERVER_NOT_INITIALIZED = -32002
UNKNOWN_ERROR_CODE = -32001
REQUEST_FAILED = -32803
SERVER_CANCELLED = -32802
CONTENT_MODIFIED = -32801
REQUEST_CANCELLED = -32800

# Refuse absurd frames instead of trying to allocate them.
MAX_CONTENT_LENGTH = 256 * 1024 * 1024
MAX_HEADER_LINES = 64
MAX_HEADER_LINE = 8192  # bytes; longer lines are consumed in chunks and rejected

_CONTENT_LENGTH = b"content-length:"


class _NullBody:
    """The decoded value of a body that is JSON ``null`` (``None`` means EOF)."""

    _instance = None

    def __new__(cls):
        if cls._instance is None:
            cls._instance = super().__new__(cls)
        return cls._instance

    def __repr__(self) -> str:
        return "NULL_BODY"


NULL_BODY = _NullBody()


class JsonRpcError(Exception):
    """Raised by a request handler to answer with a JSON-RPC error."""

    def __init__(self, code: int, message: str, data: object = None):
        super().__init__(message)
        self.code = code
        self.message = message
        self.data = data

    def to_json(self) -> dict:
        err: dict = {"code": self.code, "message": self.message}
        if self.data is not None:
            err["data"] = self.data
        return err


class FramingError(Exception):
    """A header block that cannot be framed (no/invalid Content-Length)."""


class ParseError(Exception):
    """A framed body that is not valid JSON (or not UTF-8)."""


class MessageReader:
    """Reads framed messages from a binary stream (``sys.stdin.buffer``)."""

    def __init__(self, stream):
        self.stream = stream
        self._pushback: bytes | None = None  # a header line to parse next

    def _read_exact(self, n: int) -> bytes | None:
        chunks: list[bytes] = []
        remaining = n
        while remaining > 0:
            chunk = self.stream.read(remaining)
            if not chunk:
                return None  # EOF in the middle of a body
            chunks.append(chunk)
            remaining -= len(chunk)
        return b"".join(chunks)

    def _skip(self, n: int) -> bool:
        """Consume ``n`` bytes without keeping them; False at EOF."""
        remaining = n
        while remaining > 0:
            chunk = self.stream.read(min(remaining, 1 << 20))
            if not chunk:
                return False
            remaining -= len(chunk)
        return True

    def _readline(self) -> tuple[bytes, bool]:
        """One line (with its terminator) and whether it was too long.  An
        over-long line is consumed entirely; only its last bytes are returned
        (enough to find a ``Content-Length`` header at its end)."""
        if self._pushback is not None:
            line, self._pushback = self._pushback, None
            return line, False
        line = self.stream.readline(MAX_HEADER_LINE)
        if not line or line.endswith(b"\n") or len(line) < MAX_HEADER_LINE:
            return line, False
        tail = line
        while True:
            more = self.stream.readline(MAX_HEADER_LINE)
            if not more:
                return tail[-256:], True
            tail = (tail + more)[-(MAX_HEADER_LINE + 256):]
            if more.endswith(b"\n"):
                return tail[-256:], True

    def read(self) -> object | None:
        """The next decoded message (a dict, or a list for a batch;
        ``NULL_BODY`` for a JSON ``null``), or None at EOF.

        Raises ``FramingError`` for a bad header block (the block, and its
        body if its length is known, are consumed) and ``ParseError`` for a
        body that is not JSON (the body is consumed)."""
        length: int | None = None
        problem: str | None = None
        saw_header = False
        lines = 0
        while True:
            line, too_long = self._readline()
            if not line:
                return None  # EOF
            if line in (b"\r\n", b"\n"):
                if not saw_header:
                    continue  # stray blank line between messages
                break
            # A Content-Length header preceded by garbage on the same line:
            # whatever came before belongs to no frame we can use.  Drop it
            # and start a new header block at the header.
            at = line.lower().find(_CONTENT_LENGTH)
            if at > 0:
                self._pushback = line[at:]
                raise FramingError(f"discarded {at if not too_long else 'many'} bytes of garbage "
                                   f"before a Content-Length header")
            saw_header = True
            lines += 1
            if too_long:
                problem = problem or "header line too long"
                continue
            if lines > MAX_HEADER_LINES:
                problem = problem or "too many header lines"
                continue
            text = line.decode("ascii", errors="replace").strip()
            name, sep, value = text.partition(":")
            if not sep:
                problem = problem or f"malformed header line {text[:80]!r}"
                continue
            if name.strip().lower() == "content-length":
                try:
                    n = int(value.strip())
                except ValueError:
                    problem = problem or f"invalid Content-Length {value.strip()[:40]!r}"
                    continue
                if n < 0 or n > MAX_CONTENT_LENGTH:
                    problem = problem or f"unsupported Content-Length {n}"
                    continue
                length = n
        if problem is not None:
            # Consume the frame's body too (when its length is known), so the
            # next read starts at the next frame.
            if length is not None and not self._skip(length):
                return None
            raise FramingError(problem + ("" if length is not None else "; no usable Content-Length"))
        if length is None:
            raise FramingError("header block without Content-Length")
        body = self._read_exact(length)
        if body is None:
            return None
        try:
            msg = json.loads(body.decode("utf-8"))
        except (UnicodeDecodeError, ValueError) as exc:
            raise ParseError(str(exc)) from None
        except RecursionError:
            raise ParseError("JSON nested too deeply") from None
        return NULL_BODY if msg is None else msg


def encode_message(msg: object) -> bytes:
    try:
        body = json.dumps(msg, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
    except UnicodeEncodeError:
        # Lone surrogates cannot be UTF-8 encoded; escape everything.
        body = json.dumps(msg, ensure_ascii=True, separators=(",", ":")).encode("ascii")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    return header + body


class MessageWriter:
    """Writes framed messages to a binary stream; thread-safe."""

    def __init__(self, stream):
        self.stream = stream
        self.lock = threading.Lock()
        self.closed = False

    def write(self, msg: object) -> None:
        data = encode_message(msg)
        with self.lock:
            if self.closed:
                return
            try:
                self.stream.write(data)
                self.stream.flush()
            except (BrokenPipeError, OSError, ValueError):
                self.closed = True


def is_request(msg: dict) -> bool:
    return "method" in msg and "id" in msg


def is_notification(msg: dict) -> bool:
    return "method" in msg and "id" not in msg


def is_response(msg: dict) -> bool:
    return "method" not in msg and ("result" in msg or "error" in msg)


def response(msg_id: object, result: object) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "result": result}


def error_response(msg_id: object, err: JsonRpcError) -> dict:
    return {"jsonrpc": "2.0", "id": msg_id, "error": err.to_json()}


def notification(method: str, params: object) -> dict:
    return {"jsonrpc": "2.0", "method": method, "params": params}
