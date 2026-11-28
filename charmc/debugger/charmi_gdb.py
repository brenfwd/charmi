"""gdb pretty-printers for Charmi programs built with `-g` (docs/debugging.md).

Loaded by `charmi gdb` (or `source` it): slices and `List(T)` print as arrays, `[]u8` and `String` as text, an
optional as `None` / `Some(x)`, an error union as `Ok(x)` / `Err(e)`, an enum as its variant (`Rect({x = 3, y =
4})`), a `Map(K, V)` as `{[k] = v, ...}`, a tuple as `(a, b)`.
"""

from __future__ import annotations

import os
import sys

import gdb  # type: ignore[import-not-found]

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import charmi_types as ct  # noqa: E402


def _fields(t: gdb.Type) -> list[str]:
    return [f.name for f in t.fields()] if t.code == gdb.TYPE_CODE_STRUCT else []


def _bytes(ptr: gdb.Value, n: int) -> bytes:
    if n == 0:
        return b""
    return bytes(gdb.selected_inferior().read_memory(int(ptr), min(n, ct.MAX_CHILDREN * 100)))


def _count(n: gdb.Value) -> int:
    return min(int(n), ct.MAX_CHILDREN)


class TextPrinter:
    """`[]u8` and `String`: their bytes as UTF-8 text."""

    def __init__(self, ptr: gdb.Value, n: gdb.Value) -> None:
        self.ptr, self.n = ptr, int(n)

    def to_string(self) -> str:
        return ct.utf8_text(_bytes(self.ptr, self.n))


class ArrayPrinter:
    """A slice or a `List(T)`: its `len` elements."""

    def __init__(self, ptr: gdb.Value, n: gdb.Value) -> None:
        self.ptr, self.n = ptr, _count(n)

    def to_string(self) -> str:
        return f"len={self.n}"

    def display_hint(self) -> str:
        return "array"

    def children(self):
        for k in range(self.n):
            yield f"[{k}]", (self.ptr + k).dereference()


class MapPrinter:
    """`Map(K, V)`: each full slot's key and value."""

    def __init__(self, val: gdb.Value) -> None:
        self.val = val

    def to_string(self) -> str:
        return f"len={int(self.val['len'])}"

    def display_hint(self) -> str:
        return "map"

    def children(self):
        cap = _count(self.val["cap"])
        ctrl = self.val["ctrl"]["ptr"]
        words = [int((ctrl + g).dereference()) for g in range((cap + ct.MAP_GROUP_SLOTS - 1) // ct.MAP_GROUP_SLOTS)]
        keys, vals = self.val["keys"]["ptr"], self.val["vals"]["ptr"]
        for slot in range(cap):
            if ct.ctrl_full(words, slot):
                yield f"k{slot}", (keys + slot).dereference()
                yield f"v{slot}", (vals + slot).dereference()


class EnumPrinter:
    """An enum, optional or error union: the variant, with its payload if it has one."""

    def __init__(self, val: gdb.Value) -> None:
        self.val = val

    def to_string(self) -> str:
        variant = ct.tag_name(str(self.val["tag"]))
        payload = None
        if "payload" in _fields(self.val.type.strip_typedefs()):
            union = self.val["payload"]
            if variant in [f.name for f in union.type.strip_typedefs().fields()]:
                payload = str(union[variant])
        return ct.variant_text(variant, payload)


class TuplePrinter:
    def __init__(self, val: gdb.Value) -> None:
        self.val = val

    def to_string(self) -> str:
        items = [str(self.val[f]) for f in _fields(self.val.type.strip_typedefs())]
        return "(" + ", ".join(items) + ")"


def lookup(val: gdb.Value):
    t = val.type.strip_typedefs()
    if t.code == gdb.TYPE_CODE_PTR and int(val) != 0:
        # A reference (`&List(T)`): printed as what it refers to, as lldb does.
        inner = _value_printer(val.dereference())
        return None if inner is None else RefPrinter(val, inner)
    return _value_printer(val)


class RefPrinter:
    """A non-null pointer to a value with a printer: the address, then the value."""

    def __init__(self, ptr: gdb.Value, inner) -> None:
        self.ptr, self.inner = ptr, inner

    def to_string(self) -> str:
        return f"{hex(int(self.ptr))} {self.inner.to_string()}"

    def display_hint(self):
        return getattr(self.inner, "display_hint", lambda: None)()

    def children(self):
        return getattr(self.inner, "children", lambda: iter(()))()


def _value_printer(val: gdb.Value):
    t = val.type.strip_typedefs()
    kind = ct.kind_of(t.name or t.tag, _fields(t))
    if kind == ct.BYTES:
        return TextPrinter(val["ptr"], val["len"])
    if kind == ct.SLICE:
        return ArrayPrinter(val["ptr"], val["len"])
    if kind == ct.LIST:
        return ArrayPrinter(val["buf"]["ptr"], val["len"])
    if kind == ct.STRING:
        return TextPrinter(val["bytes"]["buf"]["ptr"], val["bytes"]["len"])
    if kind == ct.MAP:
        return MapPrinter(val)
    if kind in (ct.OPTIONAL, ct.ERROR_UNION, ct.ENUM):
        return EnumPrinter(val)
    if kind == ct.TUPLE:
        return TuplePrinter(val)
    return None


def register(objfile=None) -> None:
    """Add the printers to `objfile` (an auto-loaded script's), else to every program gdb debugs."""
    target = objfile if objfile is not None else gdb
    target.pretty_printers.append(lookup)


register(gdb.current_objfile())
