"""lldb data formatters for Charmi programs built with `-g` (docs/debugging.md).

Loaded by `charmi lldb` (or `command script import` it).  Summaries: a slice or `List(T)` shows `len=N`, `[]u8`
and `String` their text, an optional `None` / `Some(x)`, an error union `Ok(x)` / `Err(e)`, an enum its variant
(`Rect(...)`), a tuple `(a, b)`.  Synthetic children make the elements and the payload reachable from `frame
variable` / `p` paths: `v xs[3]`, `v opt.Some`, `v shape.Rect.x`, `v list[0]`.
"""

from __future__ import annotations

import os
import sys

import lldb  # type: ignore[import-not-found]

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import charmi_types as ct  # noqa: E402

MODULE = __name__
ARRAY_KINDS = (ct.SLICE, ct.LIST)
ENUM_KINDS = (ct.OPTIONAL, ct.ERROR_UNION, ct.ENUM)


def _kind(t: lldb.SBType) -> str | None:
    t = t.GetCanonicalType()
    if t.GetTypeClass() != lldb.eTypeClassStruct:
        return None
    return ct.kind_of(t.GetName(), [t.GetFieldAtIndex(k).GetName() for k in range(t.GetNumberOfFields())])


def _raw(val: lldb.SBValue) -> lldb.SBValue:
    """The value's own fields: no synthetic children, and through a reference (`&List(T)`)."""
    if val.GetType().IsPointerType():
        val = val.Dereference()
    return val.GetNonSyntheticValue()


def _uint(val: lldb.SBValue) -> int:
    return val.GetValueAsUnsigned(0)


def _read(val: lldb.SBValue, ptr: lldb.SBValue, n: int) -> bytes:
    if n == 0:
        return b""
    err = lldb.SBError()
    data = val.GetProcess().ReadMemory(_uint(ptr), min(n, ct.MAX_CHILDREN * 100), err)
    return data if err.Success() and data is not None else b""


def _elements(val: lldb.SBValue) -> tuple[lldb.SBValue, int]:
    """A slice's or List's element pointer and length."""
    raw = _raw(val)
    if _kind(raw.GetType()) == ct.LIST:
        return raw.GetChildMemberWithName("buf").GetChildMemberWithName("ptr"), _uint(raw.GetChildMemberWithName("len"))
    return raw.GetChildMemberWithName("ptr"), _uint(raw.GetChildMemberWithName("len"))


def _active_payload(val: lldb.SBValue) -> tuple[str, lldb.SBValue | None]:
    """An enum's variant name and its payload member (None without one)."""
    raw = _raw(val)
    variant = ct.tag_name(raw.GetChildMemberWithName("tag").GetValue() or "?")
    union = raw.GetChildMemberWithName("payload")
    if union.IsValid():
        member = union.GetChildMemberWithName(variant)
        if member.IsValid():
            return variant, member
    return variant, None


def _text(val: lldb.SBValue) -> str:
    """A value as one line: its summary, else its scalar value, else its children."""
    s = val.GetSummary()
    if s:
        return s
    v = val.GetValue()
    if v is not None:
        return v
    items = [f"{c.GetName()} = {_text(c)}" for c in (val.GetChildAtIndex(k) for k in range(val.GetNumChildren()))]
    return "{" + ", ".join(items) + "}"


# Summaries


def text_summary(val: lldb.SBValue, _dict) -> str:
    raw = _raw(val)
    if _kind(raw.GetType()) == ct.STRING:
        raw = raw.GetChildMemberWithName("bytes")
        ptr = raw.GetChildMemberWithName("buf").GetChildMemberWithName("ptr")
    else:
        ptr = raw.GetChildMemberWithName("ptr")
    return ct.utf8_text(_read(val, ptr, _uint(raw.GetChildMemberWithName("len"))))


def array_summary(val: lldb.SBValue, _dict) -> str:
    return f"len={_elements(val)[1]}"


def map_summary(val: lldb.SBValue, _dict) -> str:
    return f"len={_uint(_raw(val).GetChildMemberWithName('len'))}"


def enum_summary(val: lldb.SBValue, _dict) -> str:
    variant, payload = _active_payload(val)
    return ct.variant_text(variant, None if payload is None else _text(payload))


def tuple_summary(val: lldb.SBValue, _dict) -> str:
    raw = _raw(val)
    return "(" + ", ".join(_text(raw.GetChildAtIndex(k)) for k in range(raw.GetNumChildren())) + ")"


# Synthetic children


class ArrayProvider:
    """A slice's or List's elements, `[0]` to `[len - 1]`."""

    def __init__(self, val: lldb.SBValue, _dict) -> None:
        self.val = val
        self.update()

    def update(self) -> bool:
        self.ptr, n = _elements(self.val)
        self.n = min(n, ct.MAX_CHILDREN)
        self.elem = self.ptr.GetType().GetPointeeType()
        return False

    def num_children(self) -> int:
        return self.n

    def get_child_index(self, name: str) -> int:
        try:
            return int(name.strip("[]"))
        except ValueError:
            return -1

    def get_child_at_index(self, k: int) -> lldb.SBValue | None:
        if not 0 <= k < self.n:
            return None
        addr = _uint(self.ptr) + k * self.elem.GetByteSize()
        return self.val.CreateValueFromAddress(f"[{k}]", addr, self.elem)

    def has_children(self) -> bool:
        return True


class EnumProvider:
    """An enum's active payload, one child named after the variant (`Some`, `Ok`, `Rect`)."""

    def __init__(self, val: lldb.SBValue, _dict) -> None:
        self.val = val
        self.update()

    def update(self) -> bool:
        self.variant, self.payload = _active_payload(self.val)
        return False

    def num_children(self) -> int:
        return 0 if self.payload is None else 1

    def get_child_index(self, name: str) -> int:
        return 0 if self.payload is not None and name == self.variant else -1

    def get_child_at_index(self, k: int) -> lldb.SBValue | None:
        return self.payload if k == 0 else None

    def has_children(self) -> bool:
        return self.payload is not None


class MapProvider:
    """A Map's entries, `[key]` children holding the values."""

    def __init__(self, val: lldb.SBValue, _dict) -> None:
        self.val = val
        self.update()

    def update(self) -> bool:
        raw = _raw(self.val)
        cap = min(_uint(raw.GetChildMemberWithName("cap")), ct.MAX_CHILDREN)
        ctrl = raw.GetChildMemberWithName("ctrl").GetChildMemberWithName("ptr")
        groups = (cap + ct.MAP_GROUP_SLOTS - 1) // ct.MAP_GROUP_SLOTS
        data = _read(self.val, ctrl, groups * 8)
        words = [int.from_bytes(data[8 * g:8 * g + 8], "little") for g in range(len(data) // 8)]
        self.keys = raw.GetChildMemberWithName("keys").GetChildMemberWithName("ptr")
        self.vals = raw.GetChildMemberWithName("vals").GetChildMemberWithName("ptr")
        self.slots = [s for s in range(min(cap, 8 * len(words))) if ct.ctrl_full(words, s)]
        return False

    def num_children(self) -> int:
        return len(self.slots)

    def get_child_index(self, name: str) -> int:
        for k in range(len(self.slots)):
            if self.get_child_at_index(k).GetName() == name:
                return k
        return -1

    def _at(self, base: lldb.SBValue, slot: int, name: str) -> lldb.SBValue:
        t = base.GetType().GetPointeeType()
        return self.val.CreateValueFromAddress(name, _uint(base) + slot * t.GetByteSize(), t)

    def get_child_at_index(self, k: int) -> lldb.SBValue | None:
        if not 0 <= k < len(self.slots):
            return None
        slot = self.slots[k]
        key = _text(self._at(self.keys, slot, "key"))
        return self._at(self.vals, slot, f"[{key}]")

    def has_children(self) -> bool:
        return True


# Recognizers: which formatter a type gets


def is_text(t: lldb.SBType, _dict) -> bool:
    return _kind(t) in (ct.BYTES, ct.STRING)


def is_array(t: lldb.SBType, _dict) -> bool:
    return _kind(t) in ARRAY_KINDS


def is_map(t: lldb.SBType, _dict) -> bool:
    return _kind(t) == ct.MAP


def is_enum(t: lldb.SBType, _dict) -> bool:
    return _kind(t) in ENUM_KINDS


def is_tuple(t: lldb.SBType, _dict) -> bool:
    return _kind(t) == ct.TUPLE


FORMATTERS = (
    # (recognizer, summary, synthetic provider or None, children shown under the summary)
    ("is_text", "text_summary", None, False),
    ("is_array", "array_summary", "ArrayProvider", True),
    ("is_map", "map_summary", "MapProvider", True),
    ("is_enum", "enum_summary", "EnumProvider", False),
    ("is_tuple", "tuple_summary", None, False),
)


def __lldb_init_module(debugger: lldb.SBDebugger, _dict) -> None:
    for recognizer, summary, provider, expand in FORMATTERS:
        rec = f"--recognizer-function {MODULE}.{recognizer}"
        flags = " -e" if expand else ""
        debugger.HandleCommand(f"type summary add -w charmi{flags} -F {MODULE}.{summary} {rec}")
        if provider is not None:
            debugger.HandleCommand(f"type synthetic add -w charmi -l {MODULE}.{provider} {rec}")
    debugger.HandleCommand("type category enable charmi")
