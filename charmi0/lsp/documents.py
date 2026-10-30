"""Open text documents and LSP position <-> character offset conversion.

The compiler's spans are offsets in *code points* into the source ``str``
(``diagnostics.Span``).  LSP positions are ``(line, character)`` where
``character`` counts **UTF-16 code units** (the default and only encoding
this server negotiates, ``positionEncoding: "utf-16"``): a code point above
U+FFFF (e.g. an emoji) is two units.  Lines are separated by ``\\n``,
``\\r\\n`` or a lone ``\\r`` (LSP 3.17 "Text Documents").

``LineIndex`` converts in both directions.  Out-of-range positions are
clamped (a character past the end of its line means the end of the line, a
line past the end means the end of the document), as the spec requires.
"""

from __future__ import annotations

import bisect
import os
import re
import sys
import urllib.parse
import urllib.request

_NEWLINE = re.compile(r"\r\n|\r|\n")
_ASTRAL = re.compile("[\U00010000-\U0010FFFF]")


class ParamsError(ValueError):
    """Malformed request parameters (a position, a range, a content change);
    the server answers ``InvalidParams`` (or logs a warning for a
    notification)."""


def utf16_len(s: str) -> int:
    return len(s) + sum(1 for _ in _ASTRAL.finditer(s))


def _uint(v: object) -> bool:
    return isinstance(v, int) and not isinstance(v, bool) and v >= 0


def position_from_json(pos: object) -> tuple[int, int]:
    """``(line, character)`` of an LSP ``Position``; ``ParamsError`` unless
    both are non-negative integers."""
    if not isinstance(pos, dict):
        raise ParamsError(f"a position must be an object {{line, character}}, not {type(pos).__name__}")
    line = pos.get("line")
    ch = pos.get("character")
    if not _uint(line) or not _uint(ch):
        raise ParamsError("position.line and position.character must be non-negative integers, "
                          f"not {type(line).__name__} and {type(ch).__name__}")
    return line, ch


class LineIndex:
    """Line starts plus the offsets of every code point above U+FFFF, so both
    conversions take O(log n) (plus the number of such code points on the
    line, for ``offset_at``), however long the line is."""

    def __init__(self, text: str):
        self.text = text
        starts = [0]
        # line_ends[i]: offset of the terminator of line i (or len(text)).
        ends: list[int] = []
        for m in _NEWLINE.finditer(text):
            ends.append(m.start())
            starts.append(m.end())
        ends.append(len(text))
        self.line_starts = starts
        self.line_ends = ends
        self.astral = [m.start() for m in _ASTRAL.finditer(text)]

    @property
    def line_count(self) -> int:
        return len(self.line_starts)

    def line_of(self, offset: int) -> int:
        if offset < 0:
            return 0
        return bisect.bisect_right(self.line_starts, offset) - 1

    def offset_at(self, line: int, character: int) -> int:
        """Code point offset of an LSP (line, UTF-16 character) position."""
        if line < 0:
            return 0
        if line >= len(self.line_starts):
            return len(self.text)
        start = self.line_starts[line]
        end = self.line_ends[line]
        if character <= 0:
            return start
        astral = self.astral
        extra = 0  # astral code points before the target on this line
        i = bisect.bisect_left(astral, start) if astral else 0
        while i < len(astral) and astral[i] < end:
            p = astral[i]
            units = (p - start) + extra  # UTF-16 units before p
            if character <= units:
                break
            if character == units + 1:
                return p  # inside a surrogate pair: snap to the start of the code point
            extra += 1
            i += 1
        return min(start + character - extra, end)

    def position_at(self, offset: int) -> dict:
        """LSP ``Position`` of a code point offset."""
        if offset < 0:
            offset = 0
        if offset > len(self.text):
            offset = len(self.text)
        line = self.line_of(offset)
        start = self.line_starts[line]
        end = self.line_ends[line]
        if offset > end:
            offset = end  # inside a \r\n terminator
        ch = offset - start
        if self.astral:
            ch += bisect.bisect_left(self.astral, offset) - bisect.bisect_left(self.astral, start)
        return {"line": line, "character": ch}

    def range_of(self, start: int, end: int) -> dict:
        if end < start:
            end = start
        return {"start": self.position_at(start), "end": self.position_at(end)}

    def line_text(self, line: int) -> str:
        if line < 0 or line >= len(self.line_starts):
            return ""
        return self.text[self.line_starts[line]:self.line_ends[line]]


class TextDocument:
    def __init__(self, uri: str, text: str, version: int | None, language_id: str = "charmi"):
        self.uri = uri
        self.language_id = language_id
        self.version = version
        self.path = uri_to_path(uri)
        self.set_text(text)

    def set_text(self, text: str) -> None:
        self.text = text
        self.index = LineIndex(text)

    def offset_at(self, position: object) -> int:
        """Offset of an LSP ``Position`` (``ParamsError`` if malformed)."""
        return self.index.offset_at(*position_from_json(position))

    def position_at(self, offset: int) -> dict:
        return self.index.position_at(offset)

    def range_of(self, start: int, end: int) -> dict:
        return self.index.range_of(start, end)

    def apply_change(self, change: object) -> None:
        """One ``TextDocumentContentChangeEvent``: full text, or a range edit.
        ``ParamsError`` (and the text unchanged) if it is malformed."""
        if not isinstance(change, dict):
            raise ParamsError("a content change must be an object")
        new_text = change.get("text")
        if not isinstance(new_text, str):
            raise ParamsError("a content change needs a string `text`")
        rng = change.get("range")
        if rng is None:
            self.set_text(new_text)
            return
        if not isinstance(rng, dict):
            raise ParamsError("a content change `range` must be an object {start, end}")
        start = self.offset_at(rng.get("start"))
        end = self.offset_at(rng.get("end"))
        if end < start:
            start, end = end, start
        self.set_text(self.text[:start] + new_text + self.text[end:])


class DocumentStore:
    def __init__(self):
        self.docs: dict[str, TextDocument] = {}

    def open(self, uri: str, text: str, version: int | None, language_id: str = "charmi") -> TextDocument:
        doc = TextDocument(uri, text, version, language_id)
        self.docs[uri] = doc
        return doc

    def get(self, uri: str) -> TextDocument | None:
        return self.docs.get(uri)

    def close(self, uri: str) -> TextDocument | None:
        return self.docs.pop(uri, None)

    def all(self) -> list[TextDocument]:
        return list(self.docs.values())


# ---------------------------------------------------------------------------
# URIs


def uri_to_path(uri: str) -> str:
    """Filesystem path of a ``file:`` URI; other schemes (``untitled:``) are
    returned unchanged so diagnostics still have a name."""
    parsed = urllib.parse.urlparse(uri)
    if parsed.scheme != "file":
        return uri
    path = urllib.parse.unquote(parsed.path)
    if parsed.netloc and parsed.netloc != "localhost":
        path = "//" + parsed.netloc + path
    if sys.platform == "win32":
        path = urllib.request.url2pathname(path)
    return path


def is_unsaved_path(path: str) -> bool:
    """``path`` (from ``uri_to_path``) is an editor buffer with no file on
    disk: an ``untitled:`` document, or a URI of another non-file scheme."""
    return "://" in path or path.startswith("untitled:")


def path_to_uri(path: str) -> str:
    if is_unsaved_path(path):
        return path
    return "file://" + urllib.parse.quote(os.path.abspath(path).replace(os.sep, "/"))
