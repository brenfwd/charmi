"""Which Charmi type a debugger value is, from its DWARF type name and fields.

Shared by charmi_gdb.py and charmi_lldb.py (docs/debugging.md).  charmc's `-g` describes each Charmi type as a C
type (charmc/src/backend/debuginfo.charmi): a slice `[]T` is `struct { T *ptr; usize len; }`, an enum (optional
`?T` and error union `E!T` included) is `struct { enum X.tag tag; union X.payload payload; }` with one union member
per variant that has a payload, a tuple's fields are `0`, `1`, ...  This module only reads names, so it runs under
either debugger's Python.
"""

from __future__ import annotations

import re

SLICE = "slice"
BYTES = "bytes"  # []u8: shown as text
LIST = "list"
STRING = "string"
MAP = "map"
OPTIONAL = "optional"
ERROR_UNION = "error_union"
ENUM = "enum"
TUPLE = "tuple"

SLICE_RE = re.compile(r"^\[\](?:mut )?(.+)$")
LIST_RE = re.compile(r"^std\.collections\.List\((.+)\)$")
MAP_RE = re.compile(r"^std\.collections\.map\.Map\((.+)\)$")
STRING_NAME = "std.str.String"
BYTE_NAMES = ("u8",)
TUPLE_RE = re.compile(r"^\(.*\)$")

# std.collections.map: one control byte per slot; a full slot's byte is below 0x80.
MAP_CTRL_FULL_BELOW = 0x80
MAP_GROUP_SLOTS = 8
# The most elements a printer reads (a corrupt length must not hang the debugger).
MAX_CHILDREN = 10_000


def kind_of(name: str | None, fields: list[str]) -> str | None:
    """The printer kind of a struct type named `name` with `fields`, or None for a plain struct."""
    if not name:
        return None
    m = SLICE_RE.match(name)
    if m and fields == ["ptr", "len"]:
        return BYTES if m.group(1) in BYTE_NAMES else SLICE
    if name == STRING_NAME:
        return STRING
    if LIST_RE.match(name):
        return LIST
    if MAP_RE.match(name):
        return MAP
    if fields[:1] == ["tag"] and len(fields) <= 2:
        if name.startswith("?"):
            return OPTIONAL
        if "!" in name:
            return ERROR_UNION
        return ENUM
    if TUPLE_RE.match(name) and fields and all(f.isdigit() for f in fields):
        return TUPLE
    return None


def variant_text(variant: str, payload: str | None) -> str:
    """`Some(7)`, `None`, `Rect({x = 3, y = 4})`."""
    return variant if payload is None else f"{variant}({payload})"


def tag_name(tag_text: str) -> str:
    """A tag value as the debugger prints it (`Some`, or `(Worse | unknown: 0xfe)` for a corrupt one)."""
    return tag_text.strip()


def ctrl_full(ctrl_words: list[int], slot: int) -> bool:
    """Whether `slot` of a Map holds an entry, from its control words (8 slots per little-endian u64)."""
    word = ctrl_words[slot // MAP_GROUP_SLOTS]
    byte = (word >> (8 * (slot % MAP_GROUP_SLOTS))) & 0xFF
    return byte < MAP_CTRL_FULL_BELOW


def utf8_text(data: bytes) -> str:
    """Bytes as a quoted string, invalid UTF-8 replaced."""
    text = data.decode("utf-8", errors="replace")
    return '"' + text.replace("\\", "\\\\").replace('"', '\\"').replace("\n", "\\n") + '"'
