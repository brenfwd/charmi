"""The C calling convention of FFI-safe types (phase 6a; spec 7.2, 8.3;
decisions D-334; docs/internals.md "Codegen").

``classify(params, ret, triple)`` says how each parameter and the result of
a C-ABI function -- an extern, an ``@export`` function, an item-level
``extern "c" fn`` and a call through an ``extern "c" fn`` pointer -- crosses
the boundary, as clang lowers the same C signature to LLVM IR:

* **x86-64 System V**: a struct, union or array field of at most 16 bytes
  is split into eightbytes, each INTEGER or SSE by the scalars it holds
  (INTEGER wins); an unaligned field (``@repr(c, packed)``) or a size above
  16 bytes is MEMORY.  INTEGER eightbytes become ``i64`` / ``ptr`` / the
  exact small integer clang picks, SSE ones ``double`` / ``float`` /
  ``<2 x float>``; two eightbytes are two LLVM parameters (a literal
  ``{ lo, hi }`` result).  MEMORY is a ``byval`` pointer (align at least 8)
  for a parameter and an ``sret`` pointer for a result (which takes an
  integer register).  Six integer and eight SSE registers are counted from
  the left: an aggregate that no longer fits goes ``byval`` (or, with no
  integer register left, an integer of its size when it is at most 8 bytes
  and aligned to at most 8).
* **AAPCS64** (Linux and macOS; small integers are extended by the
  callee on Linux, by the caller on Apple's arm64): a homogeneous float
  aggregate (1 to 4
  ``f32`` or 1 to 4 ``f64``, nested structs, unions and arrays included,
  no padding) is ``[n x float]`` / ``[n x double]`` with ``alignstack(8)`` (none on macOS)
  (a result: a struct of n floats); any other aggregate of at most 16 bytes
  is ``i64`` / ``[2 x i64]`` (``ptr`` / ``[2 x ptr]`` when it holds only
  pointers; ``i128`` when 16-aligned), a result of at most 8 bytes the
  integer of its exact size; a larger one is passed as a pointer to a
  caller-owned copy and returned through ``sret``.

The classifier walks the type's fields at their offsets (``types.
struct_layout_info``) only up to 16 bytes, so a large aggregate costs one
size lookup; the walk is bounded by the layout (no cycle is possible by
value) and uses an explicit work list, so nesting depth never reaches the
Python stack.  Verified against clang 21 for both
triples by tests/unit/test_cabi.py.
"""

from __future__ import annotations

from . import types as T

# Eightbyte classes (x86-64).
NO_CLASS = 0
INTEGER = 1
SSE = 2
MEMORY = 3

class CType:
    """An LLVM type in a C signature: ``kind`` "int" (``bits``), "ptr",
    "float", "double", "v2float", "array" (``count`` x ``elem``), "hfa"
    (a struct of ``count`` x ``elem``, an AArch64 HFA result) or "mem"
    (the Charmi type's own memory type, for scalars)."""

    def __init__(self, kind: str, bits: int = 0, count: int = 0, elem: "CType | None" = None):
        self.kind = kind
        self.bits = bits
        self.count = count
        self.elem = elem

    def size(self) -> int:
        """Allocation size in bytes (LLVM's ``getTypeAllocSize``)."""
        if self.kind == "int":
            return int_alloc_bytes(self.bits)
        if self.kind == "ptr" or self.kind == "double" or self.kind == "v2float":
            return 8
        if self.kind == "float":
            return 4
        if self.kind == "array" or self.kind == "hfa":
            assert self.elem is not None
            return self.count * self.elem.size()
        return 0

    def align(self) -> int:
        if self.kind == "int":
            return int_alloc_bytes(self.bits) if self.bits <= 64 else 16
        if self.kind == "float":
            return 4
        if self.kind == "array" or self.kind == "hfa":
            assert self.elem is not None
            return self.elem.align()
        return 8

    def text(self) -> str:
        """As LLVM prints it (for tests and messages)."""
        if self.kind == "int":
            return "i" + str(self.bits)
        if self.kind == "v2float":
            return "<2 x float>"
        if self.kind == "array":
            assert self.elem is not None
            return "[" + str(self.count) + " x " + self.elem.text() + "]"
        if self.kind == "hfa":
            assert self.elem is not None
            parts: list[str] = []
            for _ in range(self.count):
                parts.append(self.elem.text())
            return "{ " + ", ".join(parts) + " }"
        return self.kind


def int_alloc_bytes(bits: int) -> int:
    n = (bits + 7) // 8
    a = 1
    while a < n and a < 16:
        a = a * 2
    return (n + a - 1) // a * a


class ArgABI:
    """How one parameter or the result crosses: ``kind``

    * "ignore": no LLVM parameter (``void`` / ``never``); a result: ``void``;
    * "direct": one LLVM value of ``parts[0]`` (``ext`` "zeroext" /
      "signext" for small scalar integers, D-030; ``alignstack`` > 0 for an
      AArch64 HFA parameter);
    * "pair": two LLVM parameters ``parts[0]``, ``parts[1]`` (x86-64), a
      result: the literal struct of both;
    * "byval": a pointer to a copy the callee owns (``align``);
    * "ref": a pointer to a copy the caller makes (AArch64);
    * "sret" (results only): the caller passes where the result goes
      (``align``)."""

    def __init__(self, kind: str, parts: list[CType] | None = None, align: int = 0):
        self.kind = kind
        self.parts: list[CType] = []
        if parts is not None:
            for p in parts:
                self.parts.append(p)
        self.align = align
        self.ext = ""
        self.alignstack = 0

    def text(self) -> str:
        if self.kind == "ignore":
            return "void"
        if self.kind == "direct":
            out = self.parts[0].text()
            if self.alignstack > 0:
                out = out + " alignstack(" + str(self.alignstack) + ")"
            return out
        if self.kind == "pair":
            return self.parts[0].text() + ", " + self.parts[1].text()
        return "ptr " + self.kind + " align " + str(self.align)


class FnABI:
    def __init__(self, params: list[ArgABI], ret: ArgABI):
        self.params = params
        self.ret = ret

    def text(self) -> str:
        """``ret (params)`` in clang's terms, for tests."""
        ps: list[str] = []
        if self.ret.kind == "sret":
            ps.append(self.ret.text())
        for p in self.params:
            if p.kind != "ignore":
                ps.append(p.text())
        r = "void"
        if self.ret.kind == "direct":
            r = self.ret.parts[0].text()
        elif self.ret.kind == "pair":
            r = "{ " + self.ret.parts[0].text() + ", " + self.ret.parts[1].text() + " }"
        return r + " (" + ", ".join(ps) + ")"


def is_aarch64(triple: str) -> bool:
    return triple.startswith("aarch64") or triple.startswith("arm64")


def is_aggregate(t: T.Type) -> bool:
    return isinstance(t, (T.StructType, T.ArrayType))


def is_novalue(t: T.Type) -> bool:
    return isinstance(t, (T.VoidType, T.NeverType))


def ext_of(t: T.Type) -> str:
    """D-030's extension attribute of a scalar."""
    if isinstance(t, T.BoolType):
        return "zeroext"
    b = T.int_base(t)
    if b is not None and b.bits < 32:
        if b.signed:
            return "signext"
        return "zeroext"
    return ""


def classify(params: list[T.Type], ret: T.Type, triple: str) -> FnABI:
    """The C convention of a function with these (fixed) parameters and
    result on ``triple``."""
    if is_aarch64(triple):
        # AAPCS64 leaves the extension of small integers to the callee on
        # Linux (clang marks nothing); Apple's arm64 ABI has the caller
        # extend them, like x86-64 (D-030, D-334).
        return classify_aarch64(params, ret, "apple" in triple or "darwin" in triple)
    return classify_x86_64(params, ret)


def scalar_arg(t: T.Type, extend: bool = True) -> ArgABI:
    if is_novalue(t):
        return ArgABI("ignore")
    a = ArgABI("direct", [CType("mem")])
    if extend:
        a.ext = ext_of(t)
    return a


# --- the scalars of an aggregate ------------------------------------------


class Leaf:
    """One scalar of an aggregate: at byte ``offset``, ``size`` bytes, of
    ``kind`` "int" / "ptr" / "bool" / "float" / "double"; ``align`` its
    natural alignment."""

    def __init__(self, offset: int, size: int, align: int, kind: str):
        self.offset = offset
        self.size = size
        self.align = align
        self.kind = kind


def leaf_of(t: T.Type, base: int) -> Leaf:
    lay = T.layout_of(t)
    if isinstance(t, T.FloatType):
        kind = "float" if t.bits == 32 else "double"
    elif isinstance(t, T.BoolType):
        kind = "bool"
    elif isinstance(t, (T.RawPtrType, T.FnType)) or T.is_niche(t):
        kind = "ptr"
    else:
        kind = "int"
    return Leaf(base, lay.size, lay.align, kind)


def flat(t: T.Type) -> list[Leaf]:
    """The scalars of ``t`` (at most 32 bytes) in field order.  The walk
    uses an explicit work list, so a deeply nested small aggregate
    (``[1][1]...[1]f32``) costs its depth and never the Python stack;
    zero-sized members hold no scalars and are skipped."""
    out: list[Leaf] = []
    work_ty: list[T.Type] = [t]
    work_base: list[int] = [0]
    while len(work_ty) > 0:
        cur = work_ty.pop()
        base = work_base.pop()
        if isinstance(cur, T.StructType):
            info = T.struct_layout_info(cur)
            k = len(cur.fields) - 1
            while k >= 0:
                fty = cur.fields[k].ty
                if T.size_of(fty) > 0:
                    off = 0
                    if k < len(info.offsets):
                        off = info.offsets[k]
                    work_ty.append(fty)
                    work_base.append(base + off)
                k -= 1
            continue
        if isinstance(cur, T.ArrayType):
            es = T.size_of(cur.elem)
            if es <= 0:
                continue
            i = cur.length - 1
            while i >= 0:
                work_ty.append(cur.elem)
                work_base.append(base + i * es)
                i -= 1
            continue
        out.append(leaf_of(cur, base))
    return out


# --- x86-64 System V --------------------------------------------------------


def merge(a: int, b: int) -> int:
    if a == b:
        return a
    if a == NO_CLASS:
        return b
    if b == NO_CLASS:
        return a
    if a == MEMORY or b == MEMORY:
        return MEMORY
    if a == INTEGER or b == INTEGER:
        return INTEGER
    return SSE


def x86_classes(t: T.Type, ls: list[Leaf]) -> list[int]:
    """The classes of ``t``'s eightbytes, or ``[MEMORY]``."""
    size = T.size_of(t)
    if size > 16 or size <= 0:
        return [MEMORY]
    n = (size + 7) // 8
    cls: list[int] = []
    for _ in range(n):
        cls.append(NO_CLASS)
    for lf in ls:
        if lf.align > 1 and lf.offset % lf.align != 0:
            return [MEMORY]  # an unaligned field (clang: MEMORY)
        c = SSE if lf.kind == "float" or lf.kind == "double" else INTEGER
        e = lf.offset // 8
        last = (lf.offset + lf.size - 1) // 8
        while e <= last and e < n:
            cls[e] = merge(cls[e], c)
            e += 1
    for c in cls:
        if c == MEMORY:
            return [MEMORY]
    return cls


def no_data(ls: list[Leaf], start: int, end: int) -> bool:
    """No scalar overlaps the bytes ``[start, end)``."""
    for lf in ls:
        if lf.offset < end and lf.offset + lf.size > start:
            return False
    return True


def leaf_at(ls: list[Leaf], offset: int) -> Leaf | None:
    for lf in ls:
        if lf.offset == offset:
            return lf
    return None


def x86_int_part(ls: list[Leaf], e: int, size: int) -> CType:
    """clang's ``GetINTEGERTypeAtOffset`` for eightbyte ``e``."""
    start = 8 * e
    lf = leaf_at(ls, start)
    if lf is not None:
        if lf.kind == "ptr" and lf.size == 8:
            return CType("ptr")
        if lf.kind == "int" and lf.size == 8:
            return CType("int", 64)
        if (lf.kind == "int" or lf.kind == "bool") and lf.size in (1, 2, 4):
            if no_data(ls, start + lf.size, start + 8):
                return CType("int", lf.size * 8)
    n = size - start
    if n > 8:
        n = 8
    return CType("int", n * 8)


def x86_sse_part(ls: list[Leaf], e: int) -> CType:
    """clang's ``GetSSETypeAtOffset`` for eightbyte ``e``."""
    start = 8 * e
    lf = leaf_at(ls, start)
    if lf is not None and lf.kind == "float":
        nxt = leaf_at(ls, start + 4)
        if nxt is not None and nxt.kind == "float":
            return CType("v2float")
        if no_data(ls, start + 4, start + 8):
            return CType("float")
    return CType("double")


def x86_parts(t: T.Type, ls: list[Leaf], cls: list[int]) -> list[CType]:
    size = T.size_of(t)
    parts: list[CType] = []
    e = 0
    while e < len(cls):
        if cls[e] == SSE:
            parts.append(x86_sse_part(ls, e))
        else:
            parts.append(x86_int_part(ls, e, size))
        e += 1
    if len(parts) == 2:
        lo = parts[0]
        hi = parts[1]
        hi_start = (lo.size() + hi.align() - 1) // hi.align() * hi.align()
        if hi_start != 8:
            if lo.kind == "float":
                parts[0] = CType("double")
            else:
                parts[0] = CType("int", 64)
    return parts


def x86_needs(cls: list[int]) -> tuple[int, int]:
    ni = 0
    ns = 0
    for c in cls:
        if c == INTEGER:
            ni += 1
        elif c == SSE:
            ns += 1
    return ni, ns


def classify_x86_64(params: list[T.Type], ret: T.Type) -> FnABI:
    free_int = 6
    free_sse = 8
    if is_novalue(ret):
        r = ArgABI("ignore")
    elif is_aggregate(ret):
        ls = flat(ret) if T.size_of(ret) <= 16 else []
        cls = x86_classes(ret, ls)
        if cls[0] == MEMORY:
            r = ArgABI("sret", None, T.align_of(ret))
            free_int -= 1
        else:
            parts = x86_parts(ret, ls, cls)
            r = ArgABI("direct" if len(parts) == 1 else "pair", parts)
    else:
        r = scalar_arg(ret)
    out: list[ArgABI] = []
    for p in params:
        if not is_aggregate(p):
            a = scalar_arg(p)
            if a.kind != "ignore":
                if isinstance(p, T.FloatType):
                    if free_sse > 0:
                        free_sse -= 1
                else:
                    need = 1
                    b = T.int_base(p)
                    if b is not None and b.bits > 64:
                        need = 2
                    if free_int >= need:
                        free_int -= need
            out.append(a)
            continue
        size = T.size_of(p)
        ls = flat(p) if size <= 16 else []
        cls = x86_classes(p, ls)
        byval_align = T.align_of(p)
        if byval_align < 8:
            byval_align = 8
        if cls[0] == MEMORY:
            out.append(ArgABI("byval", None, byval_align))
            continue
        ni, ns = x86_needs(cls)
        if free_int >= ni and free_sse >= ns:
            free_int -= ni
            free_sse -= ns
            parts = x86_parts(p, ls, cls)
            out.append(ArgABI("direct" if len(parts) == 1 else "pair", parts))
            continue
        if free_int == 0 and byval_align == 8 and size <= 8:
            out.append(ArgABI("direct", [CType("int", size * 8)]))
            continue
        out.append(ArgABI("byval", None, byval_align))
    return FnABI(out, r)


# --- AAPCS64 ------------------------------------------------------------------


def hfa(t: T.Type, ls: list[Leaf]) -> tuple[str, int]:
    """A homogeneous float aggregate: (``"float"`` / ``"double"``, members)
    or ("", 0)."""
    if len(ls) == 0:
        return "", 0
    kind = ls[0].kind
    if kind != "float" and kind != "double":
        return "", 0
    width = 4 if kind == "float" else 8
    offsets: list[int] = []
    for lf in ls:
        if lf.kind != kind or lf.offset % width != 0:
            return "", 0
        if lf.offset not in offsets:
            offsets.append(lf.offset)
    n = len(offsets)
    if n > 4 or n * width != T.size_of(t):
        return "", 0
    return kind, n


def only_pointers(ls: list[Leaf]) -> bool:
    if len(ls) == 0:
        return False
    for lf in ls:
        if lf.kind != "ptr":
            return False
    return True


def aarch64_hfa(t: T.Type) -> tuple[str, int]:
    """An HFA has at most 4 doubles: 32 bytes."""
    if T.size_of(t) > 32:
        return "", 0
    return hfa(t, flat(t))


def aarch64_arg(t: T.Type, darwin: bool) -> ArgABI:
    size = T.size_of(t)
    base, n = aarch64_hfa(t)
    if n > 0:
        a = ArgABI("direct", [CType("array", 0, n, CType(base))])
        if not darwin:
            # AAPCS64 rounds a stack-passed HFA's slot to 8 bytes (clang:
            # alignstack(8)); Apple's DarwinPCS packs stack arguments to
            # their natural alignment (clang: no alignstack).
            a.alignstack = 8
        return a
    if size > 16:
        return ArgABI("ref", None, T.align_of(t))
    ls = flat(t)
    unit = 128 if T.align_of(t) >= 16 else 64
    bits = (size * 8 + unit - 1) // unit * unit
    elem = CType("int", unit)
    if unit == 64 and only_pointers(ls):
        elem = CType("ptr")
    if bits == unit:
        return ArgABI("direct", [elem])
    return ArgABI("direct", [CType("array", 0, bits // unit, elem)])


def aarch64_ret(t: T.Type) -> ArgABI:
    size = T.size_of(t)
    base, n = aarch64_hfa(t)
    if n > 0:
        return ArgABI("direct", [CType("hfa", 0, n, CType(base))])
    if size > 16:
        return ArgABI("sret", None, T.align_of(t))
    if size <= 8:
        return ArgABI("direct", [CType("int", size * 8)])
    if T.align_of(t) < 16:
        return ArgABI("direct", [CType("array", 0, 2, CType("int", 64))])
    return ArgABI("direct", [CType("int", 128)])


def classify_aarch64(params: list[T.Type], ret: T.Type, darwin: bool) -> FnABI:
    """``darwin``: Apple's arm64 variant (the caller extends small
    integers; stack arguments are packed, no ``alignstack``)."""
    extend = darwin
    if is_novalue(ret):
        r = ArgABI("ignore")
    elif is_aggregate(ret):
        r = aarch64_ret(ret)
    else:
        r = scalar_arg(ret, extend)
    out: list[ArgABI] = []
    for p in params:
        if is_aggregate(p):
            out.append(aarch64_arg(p, darwin))
        else:
            out.append(scalar_arg(p, extend))
    return FnABI(out, r)
