"""The comptime interpreter (spec 6, 6.1, 8.1 step 4, 8.4; phase 4a).

It evaluates sema's typed HIR (``hir.py``), not CIR: comptime code runs
inside sema, before lowering, and a function instance's body is HIR
(decisions D-135).  Sema calls it through ``Checker.comptime_eval`` /
``Checker.run_comptime`` for every position that must be known at compile
time (spec 6.1): ``const`` initializers, ``comptime { ... }`` blocks and
``comptime expr``, array lengths, ``[x] ** N`` counts, ``Range`` bounds,
comptime arguments and calls of comptime-only functions.

Structure (so it ports line by line to charmc):

* ``Evaluator`` is a tree walker with an explicit frame stack
  (``Evaluator.frames``).  ``break`` / ``continue`` / ``return`` -- and a
  failed evaluation -- are not Python exceptions: they set
  ``Evaluator.flow`` (``FLOW_*``) and every evaluation step checks it after
  each sub-evaluation.  Dispatch is a table from HIR class to method
  (``Evaluator.expr_table``), no ``eval`` and no dynamic attributes.
* **Value model** (``Value``): integers of every width, ``Range`` values and
  ``comptime_int`` are exact Python ``int`` s; ``f32`` / ``f64`` /
  ``comptime_float`` Python ``float`` s (an ``f32`` already rounded, D-056);
  ``bool`` Python ``bool``; ``void`` the singleton ``VOID``.  Everything
  else is a ``Value`` object: ``VAgg`` (struct, tuple, array; a closure is
  the struct of its captures), ``VEnum`` (enums with payloads, ``Option`` /
  ``Result``, inferred error sets), ``VFn`` (a function value), and the
  handles into ``MemObject`` s: ``VRef`` (``&T`` / ``&mut T``, an object and
  a path), ``VSlice`` (``[]T``: the array at a path, a start and a length)
  and ``VPtr`` (``*T`` / ``*mut T`` / ``?*T``: the array at a path and an
  element index, or one cell; ``obj`` None is ``null``); ``VType`` holds a
  ``types.Type`` (phase 4b, decisions D-145).  Code values (phase 4e,
  decisions D-174) are the immutable objects of ``macros.py`` --
  ``MTokens`` (``Tokens``), ``MTok`` (``Token``), ``MGroup`` (``Group``),
  ``MAst`` (``Ast(K)``) and ``diagnostics.Span`` (``Span``) --, made by
  ``ev_quote`` and the ``hir.HMeta`` operations (``meta_table``).
* **Memory** (``MemObject``): ``frame`` objects hold the locals and
  temporaries of a comptime call and die at the end of their block or call
  (a later dereference is C009); ``static`` objects are read-only -- a
  string literal's ``bytes`` without a copy (O(1) ``.len``, indexing,
  slicing; 4d reuses them for ``@embed_file``) or a frozen value that may
  reach run time (``freeze``); ``heap`` objects come from the comptime
  allocator (``Evaluator.alloc`` / ``free``: ``@comptime_alloc`` /
  ``@comptime_free`` / ``@comptime_slice``), whose cells start
  uninitialized (``None``).
* **Dynamic safety** (spec 5.2-5.3, 5.7): every obligation the CIR checkers
  prove for run-time code is checked on the actual values -- overflow,
  division, shifts, bounds, ``Range`` coercions, dead / null / out-of-object
  / uninitialized memory -- as C009, with one label per comptime call site
  (innermost first, at most ``MAX_FRAME_LABELS``) and one at the top-level
  evaluation site.  C001 is an ``extern`` call or a linear value created;
  C002 the quota (``DEFAULT_QUOTA`` backward branches and calls, plus bulk
  copies at ``WORK_CELLS`` per unit; raisable by ``@set_eval_quota``), the
  call depth (``MAX_CALL_DEPTH``), the nesting depth (``MAX_EVAL_DEPTH``)
  and the memory bound (``MAX_CELLS`` value cells, temporaries included);
  C008 what has no value at compile time.  `@recursive(max_depth = N)`
  functions return ``Err(error.StackExhausted)`` at the (N+1)-th live
  activation, as their compiled prologue does.  (Linearity and borrows of
  comptime code are checked on CIR before it runs: decisions D-144.)
* ``freeze`` turns the result of a top-level evaluation into a value that
  may leave it (shared references and slices into comptime memory that is
  still alive become ``static`` objects; ``&mut``, raw pointers and
  references to dead frame objects are C009); ``to_hir``
  rebuilds run-time HIR from a frozen value (``hir.HStatic`` for static
  data); ``static_image`` gives codegen a static object's bytes and
  pointer relocations; ``canonical_text`` keys comptime instances.

The fold helpers (``wrap_int``, ``fold_int_op``, ``fold_float``, ...) live
here and sema imports them, so check-time folding and evaluation cannot
disagree.  Nothing here iterates a Python set or an ``id``-keyed dict where
the order matters (spec 8.6).
"""

from __future__ import annotations

import hashlib
import math
import struct
import sys

from . import hir
from . import macros as MC
from . import mathfold as MF
from . import simdfold as SF
from . import types as T
from . import lexer as LX
from .diagnostics import Diagnostics, Label, Span
from .lexer import Token


# ---------------------------------------------------------------------------
# Limits (decisions D-141)

DEFAULT_QUOTA = 1_000_000  # backward branches and calls per top-level evaluation (spec 6.1)
MAX_CELLS = 16_777_216  # value cells (frames, temporaries, the comptime heap) per top-level evaluation
MAX_CALL_DEPTH = 1000  # comptime call frames (C002, never a RecursionError)
MAX_FRAME_LABELS = 10  # comptime call-site labels on a C009 / C001 / C002
MAX_INT_BITS = 65536  # magnitude of a `comptime_int` value (C002 beyond)
MAX_LINK_ARGS = 80  # longer canonical argument texts are hashed in link names
# Bulk work (decisions D-144): copying or creating aggregate values costs
# quota like back edges do, so a loop copying a big array per iteration runs
# out of quota instead of running for days.  One unit buys WORK_CELLS
# scalar cells, or one aggregate value (a struct, tuple, array or enum value
# made, which costs about as much as WORK_CELLS cells of a flat array).
WORK_CELLS = 64
# Walking one token of a code value (``to_text``, ``parse``) costs this many
# cells, charged before the walk from the value's memoized size, so a tree
# that shares its groups (exponentially many tokens from a few splices)
# stops at C002 instead of being walked (phase 4e, decisions D-179).
TOKEN_CELLS = 16
# HIR nesting levels the interpreter may have open at once (all comptime
# frames together): deeper is C002, never a RecursionError / D003.  Each
# level takes a few Python frames, so `run` raises Python's recursion limit
# to PYTHON_RECURSION while it evaluates (Python 3.12 keeps Python-to-Python
# calls off the C stack, D-045).
MAX_EVAL_DEPTH = 100_000
PYTHON_FRAMES_PER_LEVEL = 8
PYTHON_RECURSION = MAX_EVAL_DEPTH * PYTHON_FRAMES_PER_LEVEL + 100_000


# ---------------------------------------------------------------------------
# Integer folding helpers (shared with sema)


def wrap_int(value: int, ty: T.IntType) -> int:
    """``value`` modulo 2^bits, as a value of ``ty`` (two's complement)."""
    mask = (1 << ty.bits) - 1
    v = value & mask
    if ty.signed and v >= (1 << (ty.bits - 1)):
        v = v - (1 << ty.bits)
    return v


def trunc_div(a: int, b: int) -> int:
    """Division truncating toward zero (LLVM sdiv/udiv semantics)."""
    q = abs(a) // abs(b)
    if (a < 0) != (b < 0):
        return -q
    return q


def trunc_rem(a: int, b: int) -> int:
    return a - b * trunc_div(a, b)


def fold_int_op(name: str, vals: list[int], ty: T.IntType) -> int:
    """Constant value of an ``HIntOp`` (saturating, min/max/clamp) on
    constants of type ``ty`` (decisions D-116)."""
    a = vals[0]
    if name == "min":
        return min(a, vals[1])
    if name == "max":
        return max(a, vals[1])
    if name == "clamp":
        return min(max(a, vals[1]), vals[2])
    b = vals[1]
    v = a * b
    if name == "saturating_add":
        v = a + b
    elif name == "saturating_sub":
        v = a - b
    if v < ty.min:
        return ty.min
    if v > ty.max:
        return ty.max
    return v


# ---------------------------------------------------------------------------
# Float folding helpers (decisions D-056: comptime floats are f64 in charmi0)


def round_f32(v: float) -> float:
    """``v`` rounded to the nearest f32 (round to nearest even); +-inf when it
    is too large for f32, like the IEEE conversion."""
    if math.isnan(v) or math.isinf(v):
        return v
    try:
        return struct.unpack("<f", struct.pack("<f", v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


def f32_from_bits(bits: int) -> float:
    """The f32 with the bit pattern ``bits``, held as a Python float.  A NaN
    keeps its sign, quiet bit and payload: its 23 payload bits are the top
    of the double's mantissa (``struct``'s float-to-double conversion would
    quiet a signalling NaN; decisions D-135)."""
    bits = bits & 0xFFFFFFFF
    mant = bits & 0x7FFFFF
    if (bits >> 23) & 0xFF == 0xFF and mant != 0:
        b64 = ((bits >> 31) << 63) | (0x7FF << 52) | (mant << 29)
        return f64_from_bits(b64)
    return struct.unpack("<f", struct.pack("<I", bits))[0]


def f32_bits(v: float) -> int:
    """The bit pattern of the f32 ``v`` (the inverse of ``f32_from_bits``;
    a NaN keeps its sign, quiet bit and payload)."""
    if math.isnan(v):
        b64 = f64_bits(v)
        mant = (b64 >> 29) & 0x7FFFFF
        if mant == 0:
            mant = 0x400000  # a payload only in the low double bits: the quiet NaN
        return ((b64 >> 63) << 31) | (0xFF << 23) | mant
    return struct.unpack("<I", struct.pack("<f", v))[0]


def f64_bits(v: float) -> int:
    return struct.unpack("<Q", struct.pack("<d", v))[0]


def f64_from_bits(bits: int) -> float:
    return struct.unpack("<d", struct.pack("<Q", bits & 0xFFFFFFFFFFFFFFFF))[0]


def quiet_nan(v: float) -> float:
    """``v`` with a NaN quieted (its quiet bit set), as an IEEE conversion
    such as `f32 as f64` does (``fpext``)."""
    if not math.isnan(v):
        return v
    return f64_from_bits(f64_bits(v) | (1 << 51))


# The std.arch / std.hint intrinsics the interpreter evaluates (phase 5.3,
# D-326; `arch.cpu_has` is run-time only: C008), and the bytes each CRC
# instruction folds.
CT_ARCH_NAMES: tuple[str, ...] = ("hint.likely", "hint.unlikely", "hint.assume", "hint.unreachable",
                                  "hint.prefetch_at", "x86.pshufb", "aarch64.tbl1", "x86.crc32c_u8",
                                  "x86.crc32c_u16", "x86.crc32c_u32", "x86.crc32c_u64", "aarch64.crc32b",
                                  "aarch64.crc32h", "aarch64.crc32w", "aarch64.crc32x")
CT_CRC_BYTES: dict[str, int] = {"x86.crc32c_u8": 1, "x86.crc32c_u16": 2, "x86.crc32c_u32": 4, "x86.crc32c_u64": 8,
                                "aarch64.crc32b": 1, "aarch64.crc32h": 2, "aarch64.crc32w": 4, "aarch64.crc32x": 8}
MF_INT_NAMES: tuple[str, ...] = ("math.count_ones", "math.leading_zeros", "math.trailing_zeros", "math.byte_swap",
                                 "math.reverse_bits")
MF_FLOAT_NAMES: tuple[str, ...] = ("float.sqrt", "float.floor", "float.ceil", "float.trunc", "float.round",
                                   "float.round_even", "float.abs", "float.copysign", "float.minimum",
                                   "float.maximum", "float.fma")


def round_float(v: float, ty: T.Type) -> float:
    if isinstance(ty, T.FloatType) and ty.bits == 32:
        return round_f32(v)
    return v


def int_to_float(v: int, ty: T.Type) -> float:
    """``F.round_from(v)`` for an integer ``v`` (phase 5g, decisions D-269):
    the float nearest to ``v``, ties to even, rounded once (an f32 never
    goes through f64); infinity on overflow."""
    neg = v < 0
    m = -v if neg else v
    n = m.bit_length()
    if isinstance(ty, T.FloatType) and ty.bits == 32 and n > 24:
        shift = n - 24
        q = m >> shift
        rem = m & ((1 << shift) - 1)
        half = 1 << (shift - 1)
        if rem > half or (rem == half and (q & 1) == 1):
            q += 1
        m = q << shift
    try:
        f = float(m)
    except OverflowError:
        f = math.inf
    if neg:
        f = -f
    return round_float(f, ty)


def num_try_from(v: object, src: T.Type, dst: T.Type) -> object:
    """``U.try_from(x)`` over numeric types where one is a float (phase 5g,
    decisions D-269): the converted value, or None unless ``v`` is exactly
    representable.  The same decisions as the lowered range and integrality
    tests of the compiled code."""
    if isinstance(dst, T.FloatType):
        if isinstance(src, T.FloatType):
            assert isinstance(v, float)
            if dst.bits >= src.bits or math.isnan(v) or math.isinf(v):
                return v
            g = round_f32(v)
            if math.isinf(g) or g != v:
                return None
            return g
        assert isinstance(v, int)
        f = int_to_float(v, dst)
        if math.isinf(f) or int(f) != v:
            return None
        return f
    base = T.int_base(dst)
    assert isinstance(v, float) and base is not None
    if math.isnan(v) or math.isinf(v) or v != math.floor(v):
        return None
    i = int(v)
    if not base.contains(i):
        return None
    return i


def fold_float(op: str, a: float, b: float) -> float:
    """IEEE arithmetic in f64 (Python raises on division by zero, IEEE
    gives an infinity or NaN)."""
    if op == "+":
        return a + b
    if op == "-":
        return a - b
    if op == "*":
        return a * b
    if b == 0.0:
        if a == 0.0 or math.isnan(a):
            return math.nan
        neg = (math.copysign(1.0, a) < 0) != (math.copysign(1.0, b) < 0)
        if neg:
            return -math.inf
        return math.inf
    return a / b


def source_text(span: Span | None, fallback: str) -> str:
    """The source text of ``span`` for a message (``fallback`` when it is
    long or spans lines)."""
    if span is None:
        return fallback
    text = span.file.text[span.start:span.end]
    if "\n" in text or len(text) > 40 or len(text) == 0:
        return fallback
    return text


# ---------------------------------------------------------------------------
# Values


class Value:
    """Base class of the object values (scalars are plain Python values,
    see the module docstring)."""


class VoidValue(Value):
    def __repr__(self) -> str:
        return "{}"


VOID = VoidValue()


class VAgg(Value):
    """A struct, tuple or array value: ``elems[i]`` is field / element i (a
    heap object's cells are ``None`` until written)."""

    def __init__(self, ty: T.Type, elems: list):
        self.ty = ty
        self.elems = elems

    def __repr__(self) -> str:
        return f"<agg {self.ty} {self.elems!r}>"


class VEnum(Value):
    """Variant ``variant`` of the enum ``ty`` with its payload (None for a
    unit variant)."""

    def __init__(self, ty: T.Type, variant: int, payload: object):
        self.ty = ty
        self.variant = variant
        self.payload = payload

    def __repr__(self) -> str:
        return f"<enum {self.ty}.{self.variant} {self.payload!r}>"


class VVector(Value):
    """A ``Vector(N, T)`` value (spec 3.6; phase 5.3, decisions D-323):
    ``ty`` the vector type, ``lanes`` a tuple of lane values (ints, floats
    rounded to the lane type, bools).  Immutable: operations make new ones
    (``charmi0/simdfold.py``), so copies share it."""

    def __init__(self, ty: T.Type, lanes: tuple):
        self.ty = ty
        self.lanes = lanes

    def __repr__(self) -> str:
        return f"<vector {self.ty} {self.lanes!r}>"


class VFn(Value):
    """A function value: ``func`` is the ``hir.HFunction``."""

    def __init__(self, func: object):
        self.func = func


class VType(Value):
    """A value of type ``type`` (phase 4b, spec 3, 6.1, decisions D-145):
    ``ty`` is the ``types.Type``.  Two type values are equal when their
    types are (``types.py`` equality: identity for nominal types, structure
    for structural ones)."""

    def __init__(self, ty: T.Type):
        self.ty = ty

    def __repr__(self) -> str:
        return f"<type {self.ty}>"


class VRef(Value):
    """``&T`` / ``&mut T``: the place at ``path`` in ``obj``."""

    def __init__(self, obj: "MemObject", path: tuple, mut: bool):
        self.obj = obj
        self.path = path
        self.mut = mut


class VSlice(Value):
    """``[]T``: elements ``start .. start + length`` of the array at ``path``
    in ``obj``."""

    def __init__(self, obj: "MemObject", path: tuple, start: int, length: int):
        self.obj = obj
        self.path = path
        self.start = start
        self.length = length


class VPtr(Value):
    """A raw pointer: element ``index`` of the array at ``path`` in ``obj``
    (``single``: the place at ``path`` itself, only index 0 is in the
    object); ``obj`` None is ``null``."""

    def __init__(self, obj: "MemObject | None", path: tuple, index: int, single: bool):
        self.obj = obj
        self.path = path
        self.index = index
        self.single = single


NULL_PTR = VPtr(None, (), 0, True)

# The path step into an enum's payload.
PAYLOAD = -1


class MemObject:
    """A block of comptime memory (see the module docstring): ``kind``
    "frame", "static" or "heap"; ``ty`` the type of ``value`` (a heap
    object's is ``[n]T``); ``data`` the bytes of a string literal (a static
    ``[N]u8`` without a copy) and ``origins`` where they came from, in the
    order seen: "" for a string literal, else the file ``@embed_file``
    read (phase 4d; one object serves every source with these bytes, so
    messages name all of them, D-169); ``alive`` False once its block or
    call ended or it was freed (``freed``); ``name`` for messages."""

    def __init__(self, kind: str, ty: T.Type, value: object, name: str, cells: int):
        self.kind = kind
        self.ty = ty
        self.value = value
        self.data: bytes | None = None
        self.origins: list[str] = []
        self.alive = True
        self.freed = False
        self.name = name
        self.cells = cells


class Memory:
    """The comptime memory of one top-level evaluation (decisions D-138,
    D-141): it counts the live value cells of its frame and heap objects
    against ``limit`` (``MAX_CELLS``), so a huge comptime value is C002, not
    a Python ``MemoryError``.  ``alloc`` / ``free`` are the comptime
    allocator under ``@comptime_alloc`` / ``@comptime_free``."""

    def __init__(self, limit: int = MAX_CELLS):
        self.cells = 0
        self.limit = limit

    def fits(self, n: int) -> bool:
        return self.cells + n <= self.limit

    def frame_object(self, ty: T.Type, value: object, name: str, cells: int) -> MemObject:
        """A frame object (the caller checked ``fits``)."""
        obj = MemObject("frame", ty, value, name, cells)
        self.cells += cells
        return obj

    def alloc(self, elem_ty: T.Type, n: int, elem_cells: int) -> MemObject | None:
        """A heap object of ``n`` uninitialized cells of ``elem_ty`` (each of
        ``elem_cells`` value cells), or None when it would exceed the bound."""
        cells = n * elem_cells
        if n < 0 or not self.fits(cells):
            return None
        ty = T.ArrayType(elem_ty, n)
        cell_list: list = [None] * n
        obj = MemObject("heap", ty, VAgg(ty, cell_list), "a `@comptime_alloc` block", cells)
        self.cells += cells
        return obj

    def free(self, obj: MemObject) -> str:
        """Free a heap object: "" on success, else why it cannot be freed."""
        if obj.kind != "heap":
            return "not an allocation"
        if not obj.alive:
            return "freed twice"
        self.release(obj)
        obj.freed = True
        return ""

    def release(self, obj: MemObject) -> None:
        """The object dies (its block or call ended, or it was freed)."""
        if obj.alive:
            obj.alive = False
            self.cells -= obj.cells


def bytes_name(origins: list[str]) -> str:
    """How messages name static bytes from ``origins`` (``MemObject.origins``,
    D-169): "a string literal", "the embedded file `x`", or, when one object
    serves several sources with the same bytes, all of them."""
    names: list[str] = []
    for o in origins:
        if o == "":
            names.append("a string literal")
        else:
            names.append(f"the embedded file `{o}`")
    if len(names) == 0:
        return "a string literal"
    if len(names) == 1:
        return names[0]
    return "the bytes shared by " + ", ".join(names[:len(names) - 1]) + " and " + names[len(names) - 1]


def add_origin(obj: MemObject, origin: str) -> None:
    """Record that ``obj``'s bytes are also reached from ``origin``."""
    if origin not in obj.origins:
        obj.origins.append(origin)
        obj.name = bytes_name(obj.origins)


def string_object(data: bytes, origins: list[str] | None = None) -> MemObject:
    """A read-only static object over a string literal's bytes (or those
    of a file that ``@embed_file`` read, phase 4d; ``origins`` as in
    ``MemObject``, None: a string literal)."""
    obj = MemObject("static", T.ArrayType(T.U8, len(data)), None, "", 0)
    obj.data = data
    if origins is None:
        obj.origins.append("")
    else:
        for o in origins:
            if o not in obj.origins:
                obj.origins.append(o)
    obj.name = bytes_name(obj.origins)
    return obj


def lit_origins(e: hir.HStrLit) -> list[str]:
    """Every source of the bytes of ``e`` (``HStrLit.origin`` and
    ``shared``)."""
    out = [e.origin]
    for o in e.shared:
        if o not in out:
            out.append(o)
    return out


def static_object(ty: T.Type, value: object) -> MemObject:
    """A read-only static object holding the frozen ``value`` of ``ty``."""
    return MemObject("static", ty, value, "static data", 0)


def flat_array_type(ty: T.Type) -> bool:
    """An array whose elements are immutable scalars or handles (a copy of
    its list shares nothing mutable)."""
    if not isinstance(ty, T.ArrayType):
        return False
    el = ty.elem
    return not (isinstance(el, T.ArrayType) or isinstance(el, T.StructType) or isinstance(el, T.TupleType)
                or isinstance(el, T.EnumType))


def copy_value(v: object) -> object:
    """A copy of ``v`` that shares nothing mutable with it (aggregates and
    enums are copied; scalars and handles are immutable)."""
    if isinstance(v, VAgg):
        if flat_array_type(v.ty):
            return VAgg(v.ty, list(v.elems))
        out: list = []
        for x in v.elems:
            if isinstance(x, VAgg) or isinstance(x, VEnum):
                out.append(copy_value(x))
            else:
                out.append(x)
        return VAgg(v.ty, out)
    if isinstance(v, VEnum):
        return VEnum(v.ty, v.variant, copy_value(v.payload))
    return v


# Control flow (``Evaluator.flow``).
FLOW_NONE = 0
FLOW_BREAK = 1
FLOW_CONTINUE = 2
FLOW_RETURN = 3
FLOW_ABORT = 4  # the evaluation failed (reported, or silently after an error elsewhere)


class Frame:
    """One comptime call (``func`` None for the top-level evaluation):
    ``locals`` maps each bound ``hir.HLocal`` to its object (looked up,
    never iterated); ``call_span`` is the call (a C009 label).  ``objects``
    is a stack of the frame's live objects and ``defers`` of its pending
    ``defer`` bodies: a block remembers both heights when it starts and, at
    its exit, runs the defers above its height (innermost first) and kills
    the objects above it."""

    def __init__(self, func: object, call_span: Span | None):
        self.func = func
        self.call_span = call_span
        self.locals: dict = {}
        self.objects: list[MemObject] = []
        # `defer` bodies and `errdefer` statements (phase 5.1, D-290).
        self.defers: list[hir.HBlock | hir.HErrDefer] = []
        # The memoized call this frame runs (a function returning `type`;
        # phase 4b, decisions D-146), else None.
        self.memo: "MemoEntry | None" = None


# ``MemoEntry.state`` (phase 4b, decisions D-146).
MEMO_RUNNING = 0
MEMO_DONE = 1
MEMO_FAILED = 2


class MemoEntry:
    """One memoized comptime call of a function whose result type holds
    ``type`` (phase 4b, spec 6.1 "Calling ``List(u8)`` twice yields the same
    type", decisions D-146), kept by sema per (function, canonical argument
    text).  ``display`` is the call as types made by it are named
    (``Pair(i32, u8)``); ``partial`` the first nominal type the running call
    made -- what a recursive call with the same arguments returns while the
    body still runs (``next: ?*Node(T)``); ``made`` how many it made."""

    def __init__(self, display: str, span: Span | None):
        self.state = MEMO_RUNNING
        self.value: object = None
        self.partial: T.Type | None = None
        self.display = display
        self.span = span
        self.made = 0
        self.started = False
        # sema's: a call with a ``ParamType`` argument (the generic
        # pre-check, D-148), and the pre-check depth a real evaluation
        # started inside the pre-check restores (-1: none).
        self.precheck_only = False
        self.saved_precheck = -1
        self.arg_spans: dict[str, Span] = {}
        # The instance note of the errors its evaluation reports, from
        # ``first_diag`` on (D-150).
        self.note = ""
        self.first_diag = 0
        # The constructor's body has a result expression (``HTypeExpr.result``):
        # only the type it makes is named after the call (D-146).
        self.has_result = False


# The HIR statement and pattern classes the interpreter evaluates
# (``Evaluator.exec_stmt``, ``match_pat`` / ``bind_value``); every expression
# class is a key of ``Evaluator.expr_table``.  Anything else is C008, never
# an internal error (tests/unit/test_comptime.py enumerates `hir`).
EVALUATED_STMTS = (hir.HLet, hir.HAssign, hir.HExprStmt, hir.HDefer, hir.HErrDefer)
EVALUATED_PATTERNS = (hir.HPatBind, hir.HPatLit, hir.HPatVariant, hir.HPatWild, hir.HPatTuple, hir.HPatStruct)

# The comptime-only builtins (``hir.HComptimeBuiltin.name``), D-138.
COMPTIME_BUILTINS = ("comptime_alloc", "comptime_free", "comptime_slice", "set_eval_quota")

# The error a `@recursive` function returns when its depth is exhausted (D-128).
STACK_EXHAUSTED = "StackExhausted"



def ct_equal(a: object, b: object) -> bool:
    """Equality of two scalar comptime values (an integer, a `bool`, a raw
    pointer) for a compare-exchange (phase 6d)."""
    if isinstance(a, VPtr) and isinstance(b, VPtr):
        return a.obj is b.obj and a.path == b.path and a.index == b.index
    if isinstance(a, bool) or isinstance(b, bool):
        return isinstance(a, bool) and isinstance(b, bool) and a == b
    if isinstance(a, int) and isinstance(b, int):
        return a == b
    return False

class Evaluator:
    """One top-level evaluation (spec 6.1): its quota, memory bound and
    frames.  ``host`` is sema's ``Checker``, which provides function bodies
    on demand (``comptime_body``) and the variants of inferred error sets
    (``comptime_set_variant``); ``site`` / ``site_label`` the evaluation
    site every diagnostic labels."""

    def __init__(self, host: object, diags: Diagnostics, site: Span, site_label: str):
        self.host = host
        self.diags = diags
        self.site = site
        self.site_label = site_label
        self.quota = DEFAULT_QUOTA
        self.branches = 0
        self.work = 0  # value cells copied or created since the last quota unit (D-141)
        self.depth = 0  # HIR nesting levels open (MAX_EVAL_DEPTH)
        self.memory = Memory()
        self.frames: list[Frame] = []
        self.frame = Frame(None, None)  # the innermost frame
        # Live activations of each `@recursive(max_depth = N)` function
        # (looked up, never iterated; D-128 at compile time).
        self.active: dict = {}
        self.flow = FLOW_NONE
        self.flow_target: object = None
        self.flow_value: object = VOID
        self.flow_error = False  # FLOW_RETURN at an error exit (D-290)
        self.strings: dict[bytes, MemObject] = {}
        self.linear_memo: dict[T.Type, bool] = {}
        self.cells_memo: dict[T.Type, int] = {}
        self.work_memo: dict[T.Type, int] = {}
        self.flat_memo: dict[T.Type, bool] = {}
        # The dispatch tables are built once, below the class (an Evaluator
        # is made for every top-level evaluation; phase 5e, D-253).
        self.expr_table = EXPR_TABLE
        self.meta_table = META_TABLE  # the operations of `hir.HMeta` (phase 4e, D-173, D-176)
        self.binop_table = BINOP_TABLE

    # -- entry point ----------------------------------------------------------

    def run(self, e: hir.HExpr) -> object:
        """The value of ``e``, or None after a failure (reported).  The
        top-level frame's objects -- the evaluation's temporaries and, when
        ``e`` is a block, that outermost block's locals -- stay alive: the
        result may refer to them, and freezing copies what it refers to
        (decisions D-140); everything is discarded afterwards.  (The borrow
        check of comptime code treats them the same way, D-144.)"""
        frame = Frame(None, None)
        self.frames.append(frame)
        self.frame = frame
        old_limit = sys.getrecursionlimit()
        if old_limit < PYTHON_RECURSION:
            sys.setrecursionlimit(PYTHON_RECURSION)
        try:
            if isinstance(e, hir.HBlock):
                v = self.block_value(e, False)
            else:
                v = self.eval(e)
        finally:  # also when 50 errors abort the compile (TooManyErrors)
            if old_limit < PYTHON_RECURSION:
                sys.setrecursionlimit(old_limit)
        self.frames.pop()
        if self.flow == FLOW_ABORT:
            return None
        if self.flow != FLOW_NONE:
            # Sema rejects control flow leaving a comptime evaluation (T024).
            self.flow = FLOW_NONE
            self.fail("C008", "control flow leaves the compile-time evaluation", e.span,
                      "cannot be evaluated here")
            return None
        return v

    # -- diagnostics ----------------------------------------------------------

    def fail(self, code: str, message: str, span: Span | None, label: str = "",
             notes: list[str] | None = None, help: str | None = None,
             secondary: list[Label] | None = None, site_label: bool = True) -> object:
        """Report ``code`` with the comptime frame labels and stop the
        evaluation (``FLOW_ABORT``).  Returns ``VOID`` for convenience.
        Without ``site_label`` the evaluation site is not labelled when no
        call frame is either (a secondary label already points into it)."""
        if self.flow == FLOW_ABORT:
            return VOID
        sec: list[Label] = []
        if secondary is not None:
            for lab in secondary:
                sec.append(lab)
        # The comptime call sites, innermost first; a call whose span is the
        # evaluation site is covered by the site's own label (it is neither
        # labelled again nor counted as a hidden frame).
        calls: list[Span] = []
        i = len(self.frames) - 1
        while i >= 0:
            cs = self.frames[i].call_span
            if cs is not None and cs != self.site:
                calls.append(cs)
            i -= 1
        nts: list[str] = []
        if notes is not None:
            for n in notes:
                nts.append(n)
        k = 0
        while k < len(calls) and k < MAX_FRAME_LABELS:
            sec.append(Label(calls[k], "in this call, evaluated at compile time"))
            k += 1
        if len(calls) > MAX_FRAME_LABELS:
            more = len(calls) - MAX_FRAME_LABELS
            nts.append(f"... {more} more frame{'' if more == 1 else 's'}")
        if site_label or len(calls) > 0:
            sec.append(Label(self.site, self.site_label))
        self.flow = FLOW_ABORT
        self.diags.error(code, message, span, label=label, secondary=sec, notes=nts, help=help)
        return VOID

    def abort(self) -> object:
        """Stop silently: the reason was reported elsewhere (a function body
        with errors, a cycle)."""
        self.flow = FLOW_ABORT
        return VOID

    def safety(self, message: str, span: Span | None, label: str, help: str | None = None) -> object:
        return self.fail("C009", message, span, label, None, help)

    # -- quota and memory (decisions D-141) -----------------------------------

    def tick(self, span: Span | None) -> bool:
        """One backward branch or call; False after C002."""
        self.branches += 1
        if self.branches <= self.quota:
            return True
        return self.over_quota(span)

    def over_quota(self, span: Span | None) -> bool:
        """C002 for the quota (always returns False)."""
        self.fail("C002", f"compile-time evaluation exceeded its quota of {self.quota} backward branches and calls",
                  span, "the quota ran out here",
                  help=f"raise it with `@set_eval_quota(n)` in the evaluation (the current quota is {self.quota}); "
                       "every back edge of a `while`, `loop` or `for`, every `continue` and every call counts 1, "
                       f"and so does copying or creating {WORK_CELLS} scalar values or one aggregate value "
                       "(decisions D-141, D-144)")
        return False

    def work_of(self, ty: T.Type) -> int:
        """The work of copying or creating a value of ``ty``, in cells: one
        per scalar, ``WORK_CELLS`` per aggregate value (``charge``)."""
        w = self.work_memo.get(ty)
        if w is not None:
            return w
        self.work_memo[ty] = WORK_CELLS  # a recursive type (T019)
        w = 1
        if isinstance(ty, T.ArrayType):
            el = ty.elem
            if is_aggregate(el):
                w = WORK_CELLS + ty.length * self.work_of(el)
            else:
                w = WORK_CELLS + ty.length
        elif isinstance(ty, T.StructType) or isinstance(ty, T.TupleType):
            w = WORK_CELLS
            n = 0
            if isinstance(ty, T.StructType):
                n = len(ty.fields)
            else:
                n = len(ty.elems)
            i = 0
            while i < n:
                w += self.work_of(elem_type(ty, i))
                i += 1
        elif isinstance(ty, T.EnumType):
            best = 0
            for v in ty.variants:
                if v.payload is not None:
                    pw = self.work_of(v.payload)
                    if pw > best:
                        best = pw
            w = WORK_CELLS + best
        self.work_memo[ty] = w
        return w

    def charge(self, cells: int, span: Span | None) -> bool:
        """Bulk work: ``cells`` of work (``work_of``) costs one quota unit per
        ``WORK_CELLS`` (decisions D-144); False after C002."""
        self.work += cells
        if self.work < WORK_CELLS:
            return True
        units = self.work // WORK_CELLS
        self.work -= units * WORK_CELLS
        self.branches += units
        if self.branches <= self.quota:
            return True
        return self.over_quota(span)

    def copy(self, v: object, span: Span | None) -> object:
        """``copy_value(v)``, charged as bulk work (the copy is made even
        after C002; the evaluation stops at the next check)."""
        if isinstance(v, VAgg) or isinstance(v, VEnum):
            self.charge(self.work_of(v.ty), span)
        return copy_value(v)

    def hold(self, ty: T.Type, span: Span | None) -> int:
        """Count a temporary value of ``ty`` held while its siblings are
        evaluated (the elements of a literal, the arguments of a call, the
        operands of a binary operator) toward the memory bound: the cells
        added (release them with ``unhold``), or -1 after C002."""
        if isinstance(ty, T.IntType) or isinstance(ty, T.BoolType) or isinstance(ty, T.RangeType):
            return 0  # one cell: nothing to hold (the common case, D-253)
        n = self.cells_of(ty)
        if n <= 1:
            return 0
        if not self.reserve(n, span):
            return -1
        self.memory.cells += n
        return n

    def unhold(self, n: int) -> None:
        self.memory.cells -= n

    def cells_of(self, ty: T.Type) -> int:
        c = self.cells_memo.get(ty)
        if c is not None:
            return c
        self.cells_memo[ty] = 1  # a recursive type (T019) counts as one cell
        n = 1
        if isinstance(ty, T.ArrayType):
            # Every element counts at least one cell: an element of a
            # zero-sized type is still an entry of the interpreter's list
            # (`[{}] ** (1 << 40)` is C002, not a Python MemoryError; D-141).
            n = ty.length * max(1, self.cells_of(ty.elem))
        elif isinstance(ty, T.StructType):
            n = 0
            for f in ty.fields:
                n += self.cells_of(f.ty)
        elif isinstance(ty, T.TupleType):
            n = 0
            for el in ty.elems:
                n += self.cells_of(el)
        elif isinstance(ty, T.VectorType):
            n = ty.lanes  # one cell per lane (phase 5.3)
        elif isinstance(ty, T.EnumType):
            best = 0
            for v in ty.variants:
                if v.payload is not None:
                    pc = self.cells_of(v.payload)
                    if pc > best:
                        best = pc
            n = 1 + best
        elif isinstance(ty, T.VoidType):
            n = 0
        self.cells_memo[ty] = n
        return n

    def reserve(self, n: int, span: Span | None) -> bool:
        """Room for ``n`` more cells (a new object or aggregate); False after C002."""
        if self.memory.fits(n):
            return True
        self.fail("C002", f"compile-time evaluation exceeds the memory bound of {MAX_CELLS} value cells",
                  span, f"needs {n} more cells here",
                  help="frames, temporaries and the comptime heap of one top-level evaluation hold at most "
                       f"{MAX_CELLS} scalar values (decisions D-141)")
        return False

    def big_int(self, v: int, span: Span | None) -> bool:
        if v.bit_length() <= MAX_INT_BITS:
            return True
        self.fail("C002", f"a `comptime_int` value exceeds the compiler's limit of {MAX_INT_BITS} bits", span,
                  "this value is too large", help="comptime integers are exact but bounded (decisions D-141)")
        return False

    def is_linear(self, ty: T.Type) -> bool:
        r = self.linear_memo.get(ty)
        if r is None:
            r = T.is_linear(ty)
            self.linear_memo[ty] = r
        return r

    def linear_value(self, ty: T.Type, span: Span | None, what: str) -> bool:
        """C001 when ``ty`` is linear: comptime code cannot create linear
        values (spec 6.1).  Returns True after reporting."""
        if not self.is_linear(ty):
            return False
        self.fail("C001", f"compile-time code cannot create a value of the linear type `{ty}`", span,
                  what, help="a linear value must be consumed exactly once at run time; comptime code may not "
                             "create one (spec 6.1, decisions D-136)")
        return True

    # -- objects --------------------------------------------------------------

    def new_object(self, ty: T.Type, value: object, name: str, span: Span | None) -> MemObject | None:
        """A frame object in the innermost block (or the frame), or None after C002."""
        n = self.cells_of(ty)
        if not self.reserve(n, span):
            return None
        obj = self.memory.frame_object(ty, value, name, n)
        self.frame.objects.append(obj)
        return obj

    def kill_objects(self, objs: list[MemObject], base: int) -> None:
        """Kill ``objs[base:]`` and drop them from the list."""
        i = len(objs) - 1
        while i >= base:
            self.memory.release(objs[i])
            i -= 1
        del objs[base:]

    def bind(self, local: hir.HLocal, value: object, span: Span | None) -> bool:
        obj = self.new_object(local.ty, value, "`" + local.name + "`", span)
        if obj is None:
            return False
        self.frame.locals[local] = obj
        return True

    def string_obj(self, data: bytes, origins: list[str]) -> MemObject:
        """The static object of these bytes (one per content: a literal and
        an embedded file with the same bytes share it, as their global does,
        D-055, D-162; it is named after every source, D-169)."""
        obj = self.strings.get(data)
        if obj is None:
            obj = string_object(data, origins)
            self.strings[data] = obj
            return obj
        for o in origins:
            add_origin(obj, o)
        return obj

    def lookup_local(self, local: hir.HLocal, span: Span) -> MemObject | None:
        obj = self.frame.locals.get(local)
        if obj is not None:
            return obj
        sec: list[Label] = []
        if local.span is not None:
            sec.append(Label(local.span, f"`{local.name}` declared here"))
        self.fail("C008", f"`{local.name}` is a run-time value; it is not known at compile time", span,
                  "not known at compile time", secondary=sec,
                  help="compile-time code can use constants, comptime parameters and its own locals "
                       "(decisions D-139)")
        return None

    # -- reading and writing places -------------------------------------------

    def dead_message(self, obj: MemObject) -> str:
        if obj.freed:
            return f"this uses {obj.name} after `@comptime_free`"
        return f"this uses {obj.name}, which no longer exists (its block or call ended)"

    def check_alive(self, obj: MemObject, span: Span | None) -> bool:
        if obj.alive:
            return True
        self.safety(self.dead_message(obj), span, "dangling reference")
        return False

    def peek(self, obj: MemObject, path: tuple, span: Span | None) -> object:
        """The stored value at ``path`` (not copied; None after C009)."""
        if obj.data is not None:
            if len(path) == 0:
                elems: list = []
                for b in obj.data:
                    elems.append(b)
                return VAgg(obj.ty, elems)
            return obj.data[path[0]]
        v = obj.value
        for step in path:
            if v is None:
                break
            if isinstance(v, VAgg):
                v = v.elems[step]
            elif isinstance(v, VEnum):
                v = v.payload
            elif isinstance(v, VSlice):
                if step == 0:
                    v = VPtr(v.obj, v.path, v.start, False)
                else:
                    v = v.length
            # a nullable raw pointer's `Some` payload is the pointer itself
        if v is None:
            self.safety(f"this reads an uninitialized cell of {obj.name}", span, "uninitialized",
                        help="write every cell of a `@comptime_alloc` block before reading it (decisions D-138)")
            return None
        return v

    def read(self, obj: MemObject, path: tuple, span: Span | None) -> object:
        v = self.peek(obj, path, span)
        if isinstance(v, VAgg) or isinstance(v, VEnum):
            return self.copy(v, span)
        return v

    def write(self, obj: MemObject, path: tuple, value: object, span: Span | None) -> None:
        if obj.kind == "static":
            self.safety("this writes to read-only static data", span, "read-only memory")
            return
        if len(path) == 0:
            obj.value = value
            return
        parent = obj.value
        i = 0
        while i < len(path) - 1:
            step = path[i]
            if parent is None:
                break
            if isinstance(parent, VAgg):
                parent = parent.elems[step]
            elif isinstance(parent, VEnum):
                parent = parent.payload
            i += 1
        last = path[len(path) - 1]
        if isinstance(parent, VAgg):
            parent.elems[last] = value
            return
        if isinstance(parent, VEnum):
            parent.payload = value
            return
        if parent is None:
            self.safety(f"this writes part of an uninitialized cell of {obj.name}", span, "uninitialized",
                        help="write the whole cell first (decisions D-138)")
            return
        self.fail("C008", "this place cannot be written at compile time", span, "not writable here")

    # -- evaluation -----------------------------------------------------------

    def eval(self, e: hir.HExpr) -> object:
        f = self.expr_table.get(type(e))
        if f is None:
            return self.fail("C008", f"`{source_text(e.span, 'this expression')}` cannot be evaluated at compile time",
                             e.span, "not evaluable at compile time")
        if self.depth >= MAX_EVAL_DEPTH:
            return self.fail("C002", f"compile-time evaluation nests deeper than {MAX_EVAL_DEPTH} levels", e.span,
                             "too deeply nested",
                             help="the expressions open in all comptime calls together are bounded; recurse less "
                                  "deeply or loop instead (decisions D-141)")
        self.depth += 1
        v = f(self, e)
        self.depth -= 1
        return v

    def ev_int_lit(self, e: hir.HIntLit) -> object:
        return e.value

    def ev_float_lit(self, e: hir.HFloatLit) -> object:
        return e.value

    def ev_bool_lit(self, e: hir.HBoolLit) -> object:
        return e.value

    def ev_null_lit(self, e: hir.HNullLit) -> object:
        return NULL_PTR

    def ev_void_lit(self, e: hir.HVoidLit) -> object:
        return VOID

    def ev_str_lit(self, e: hir.HStrLit) -> object:
        return VRef(self.string_obj(e.value, lit_origins(e)), (), False)

    def ev_type_value(self, e: hir.HTypeValue) -> object:
        return VType(e.value)

    def ev_type_op(self, e: hir.HTypeOp) -> object:
        """A type expression naming a comptime local, built now (decisions
        D-153): ``[n]t``, ``[]t``, ``?t``, ``E!t``, ``*mut t``, ``fn(A) R``;
        no bigger than ``types.MAX_TYPE_PARTS``."""
        parts: list[T.Type] = []
        for o in e.operands:
            v = self.eval(o)
            if self.flow != FLOW_NONE:
                return VOID
            assert isinstance(v, VType)
            parts.append(v.ty)
        t: T.Type | None = None
        if e.op == "array":
            assert e.length is not None
            n = self.eval(e.length)
            if self.flow != FLOW_NONE:
                return VOID
            assert isinstance(n, int)
            t = T.ArrayType(parts[0], n)
        elif e.op == "slice":
            t = T.SliceType(parts[0], False)
        elif e.op == "ptr":
            t = T.RawPtrType(parts[0], e.mut)
        elif e.op == "fn":
            params: list[T.Type] = []
            k = 0
            while k < len(parts) - 1:
                params.append(parts[k])
                k += 1
            t = T.FnType(tuple(params), parts[len(parts) - 1])
        elif e.op == "option" or e.op == "result":
            for p in parts:
                if isinstance(p, T.NeverType):
                    return self.fail("C009", f"cannot make `{'?never' if e.op == 'option' else 'an error union of never'}`",
                                     e.span, "no value of type `never` exists")
            if e.op == "option":
                t = self.host.option_of(parts[0])
            else:
                t = self.host.result_of(parts[0], parts[1])
        assert t is not None
        if T.type_parts(t, T.MAX_TYPE_PARTS) > T.MAX_TYPE_PARTS:
            return self.fail("C002", f"the type `{clip_text(str(t), MAX_ARG_TEXT)}` has more than "
                             f"{T.MAX_TYPE_PARTS} parts", e.span, "too large a type",
                             help="a type may have at most that many parts counted as a tree, so that compile "
                                  "time stays bounded (decisions D-153)")
        return VType(t)

    def ev_dyn_call(self, e: hir.HDynCall) -> object:
        """A type constructor called with comptime arguments this code
        computed (decisions D-153): the host makes (or finds) the instance
        for their values, then it is called like any memoized call."""
        args = self.eval_list(e.args)
        if args is None:
            return VOID
        func = self.host.dyn_instance(e.template, args, e.param_types, e.span)
        if func is None:
            return self.abort()  # reported
        return self.call_function(func, [], e.span)

    def ev_reflect(self, e: hir.HReflect) -> object:
        """A reflection member of a type this code computed (phase 4c,
        decisions D-154): sema answers it (``Checker.reflect_dynamic``)."""
        t = self.eval(e.operand)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(t, VType)
        arg: object = None
        if e.arg is not None:
            arg = self.eval(e.arg)
            if self.flow != FLOW_NONE:
                return VOID
        v = self.host.reflect_dynamic(e.member, t.ty, arg, e.module, e.span)
        if v is None:
            return self.abort()  # reported
        return v

    def ev_unrolled(self, e: hir.HUnrolled) -> object:
        """A `comptime for` unrolled by sema (phase 4c, decisions D-156):
        its blocks in order; ``continue`` goes on with the next one, ``break``
        leaves.  No back edge, so no quota."""
        for blk in e.blocks:
            self.ev_block(blk)
            if self.flow != FLOW_NONE:
                k = self.loop_flow(e)
                if k == 1:
                    self.flow_value = VOID
                    return VOID
                if k == 2:
                    return VOID
        return VOID

    def ev_opaque(self, e: hir.HOpaque) -> object:
        """A value the generic pre-check could not type (D-148): it has no
        value at compile time."""
        return self.fail("C008", "a value of an opaque type parameter cannot be evaluated at compile time", e.span,
                         "not known in the generic pre-check")

    def ev_view(self, e: hir.HExpr) -> object:
        """A `dyn` conversion, a call or constant through a view, an upcast:
        views are run-time only in v1 (phase 4h, decisions D-201)."""
        return self.fail("C008", "a `dyn` view cannot be made or used at compile time", e.span,
                         "not evaluable at compile time")

    def ev_type_expr(self, e: hir.HTypeExpr) -> object:
        """A ``struct`` / ``enum`` expression (decisions D-145, D-146): each
        evaluation makes a new nominal type (sema's ``make_nominal``), its
        body seeing the values the visible comptime locals have now; in a
        memoized call (a type constructor), named like the call."""
        binds: list = []
        for local in e.locals:
            obj = self.frame.locals.get(local)
            if obj is None or not obj.alive:
                continue
            v = peek_quiet(obj, ())
            if v is None:
                continue
            binds.append((local, v))
        entry = self.frame.memo
        t = self.host.make_nominal(e, binds, entry)
        if t is None:
            return self.abort()
        return VType(t)

    def ev_static(self, e: hir.HStatic) -> object:
        obj = e.obj
        assert isinstance(obj, MemObject)
        if isinstance(e.ty, T.SliceType):
            n = 0
            if isinstance(obj.ty, T.ArrayType):
                n = obj.ty.length
            return VSlice(obj, (), 0, n)
        return VRef(obj, (), False)

    def ev_local_ref(self, e: hir.HLocalRef) -> object:
        obj = self.frame.locals.get(e.local)
        if obj is None:
            obj = self.lookup_local(e.local, e.span)
            if obj is None:
                return VOID
        v = obj.value
        if isinstance(v, VAgg) or isinstance(v, VEnum):
            return self.copy(v, e.span)
        return v

    def ev_fn_ref(self, e: hir.HFnRef) -> object:
        return VFn(e.func)

    def ev_extern_ref(self, e: hir.HExternRef) -> object:
        # Its address is a link-time constant (`const G = abs`); only a call
        # needs the C function itself (decisions D-339).
        return VFn(e.ext)

    def ev_field(self, e: hir.HField) -> object:
        if hir.is_place(e):
            loc = self.place(e)
            if loc is None:
                return VOID
            return self.read(loc[0], loc[1], e.span)
        v = self.eval(e.base)
        if self.flow != FLOW_NONE:
            return VOID
        if isinstance(v, VSlice):
            if e.index == 0:
                return VPtr(v.obj, v.path, v.start, False)
            return v.length
        if isinstance(v, VAgg):
            return v.elems[e.index]
        return self.fail("C008", "this field cannot be read at compile time", e.span, "not evaluable")

    def ev_index(self, e: hir.HIndex) -> object:
        if hir.is_place(e):
            loc = self.place(e)
            if loc is None:
                return VOID
            return self.read(loc[0], loc[1], e.span)
        v = self.eval(e.base)
        if self.flow != FLOW_NONE:
            return VOID
        i = self.eval(e.index)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(v, VAgg) and isinstance(i, int)
        if not self.index_ok(i, len(v.elems), e.base.ty, e.index.span):
            return VOID
        return v.elems[i]

    def index_ok(self, i: int, n: int, ty: T.Type, span: Span | None) -> bool:
        if 0 <= i < n:
            return True
        self.safety(f"index {i} is out of bounds for `{ty}` (length {n})", span, "index out of bounds",
                    help="test the index first (`if i < xs.len`), or use `xs.get(i)` (spec 5.3)")
        return False

    def ev_deref(self, e: hir.HDeref) -> object:
        loc = self.place(e)
        if loc is None:
            return VOID
        return self.read(loc[0], loc[1], e.span)

    def place(self, e: hir.HExpr) -> tuple | None:
        """The location ``(object, path)`` of a place expression (a value is
        put in a temporary object); None after a failure."""
        if isinstance(e, hir.HLocalRef):
            obj = self.lookup_local(e.local, e.span)
            if obj is None:
                return None
            return (obj, ())
        if isinstance(e, hir.HField) and hir.is_place(e.base):
            loc = self.place(e.base)
            if loc is None:
                return None
            return (loc[0], loc[1] + (e.index,))
        if isinstance(e, hir.HIndex):
            if isinstance(e.base.ty, T.SliceType):
                s = self.eval(e.base)
                if self.flow != FLOW_NONE:
                    return None
                i = self.eval(e.index)
                if self.flow != FLOW_NONE:
                    return None
                assert isinstance(s, VSlice) and isinstance(i, int)
                if not self.index_ok(i, s.length, e.base.ty, e.index.span):
                    return None
                if not self.check_alive(s.obj, e.span):
                    return None
                return (s.obj, s.path + (s.start + i,))
            if hir.is_place(e.base):
                loc = self.place(e.base)
                if loc is None:
                    return None
                i = self.eval(e.index)
                if self.flow != FLOW_NONE:
                    return None
                bt = e.base.ty
                assert isinstance(bt, T.ArrayType) and isinstance(i, int)
                if not self.index_ok(i, bt.length, bt, e.index.span):
                    return None
                return (loc[0], loc[1] + (i,))
        if isinstance(e, hir.HDeref):
            p = self.eval(e.base)
            if self.flow != FLOW_NONE:
                return None
            if isinstance(p, VRef):
                if not self.check_alive(p.obj, e.span):
                    return None
                return (p.obj, p.path)
            if isinstance(p, VPtr):
                return self.ptr_place(p, e.span)
            self.fail("C008", "this dereference cannot be evaluated at compile time", e.span, "not evaluable")
            return None
        v = self.eval(e)
        if self.flow != FLOW_NONE:
            return None
        obj = self.new_object(e.ty, v, "a temporary", e.span)
        if obj is None:
            return None
        return (obj, ())

    def ptr_place(self, p: VPtr, span: Span | None) -> tuple | None:
        """The place a raw pointer dereference reaches (spec 5.7, 7.1: C009
        for null, dead, freed or out-of-object pointers)."""
        obj = p.obj
        if obj is None:
            self.safety("this dereferences a null pointer", span, "null pointer")
            return None
        if not obj.alive:
            self.safety(self.dead_message(obj), span, "dangling pointer")
            return None
        if p.single:
            if p.index != 0:
                self.safety(f"this raw pointer is {p.index} element{'' if abs(p.index) == 1 else 's'} away from "
                            f"{obj.name}, outside it", span, "out of its object")
                return None
            return (obj, p.path)
        target = self.peek(obj, p.path, span)
        if self.flow != FLOW_NONE:
            return None
        n = 0
        if isinstance(target, VAgg):
            n = len(target.elems)
        if p.index < 0 or p.index >= n:
            self.safety(f"this raw pointer points to element {p.index} of {obj.name}, which has {n} element"
                        f"{'' if n == 1 else 's'}", span, "out of its object")
            return None
        return (obj, p.path + (p.index,))

    def ev_addr_of(self, e: hir.HAddrOf) -> object:
        loc = self.place(e.place)
        if loc is None:
            return VOID
        return VRef(loc[0], loc[1], e.mut)

    def ev_raw_addr(self, e: hir.HRawAddr) -> object:
        loc = self.place(e.place)
        if loc is None:
            return VOID
        return VPtr(loc[0], loc[1], 0, False)

    def slice_of(self, v: object) -> VSlice:
        """A ``&[N]T`` / ``[]T`` value as a slice."""
        if isinstance(v, VSlice):
            return v
        assert isinstance(v, VRef)
        n = 0
        if v.obj.data is not None and len(v.path) == 0:
            n = len(v.obj.data)
        else:
            target = v.obj.value
            for step in v.path:
                if isinstance(target, VAgg):
                    target = target.elems[step]
                elif isinstance(target, VEnum):
                    target = target.payload
            if isinstance(target, VAgg):
                n = len(target.elems)
        return VSlice(v.obj, v.path, 0, n)

    def ev_make_slice(self, e: hir.HMakeSlice) -> object:
        p = self.eval(e.ptr)
        if self.flow != FLOW_NONE:
            return VOID
        if isinstance(p, VSlice):
            return VSlice(p.obj, p.path, p.start + e.start, e.length)
        assert isinstance(p, VRef)
        return VSlice(p.obj, p.path, e.start, e.length)

    def ev_subslice(self, e: hir.HSubslice) -> object:
        b = self.eval(e.base)
        if self.flow != FLOW_NONE:
            return VOID
        s = self.slice_of(b)
        lo = 0
        hi = s.length
        if e.lo is not None:
            lo = self.eval(e.lo)
            if self.flow != FLOW_NONE:
                return VOID
        if e.hi is not None:
            hi = self.eval(e.hi)
            if self.flow != FLOW_NONE:
                return VOID
        assert isinstance(lo, int) and isinstance(hi, int)
        if lo > hi or hi > s.length:
            what = f"the start {lo} is after the end {hi}"
            if lo <= hi:
                what = f"the end {hi} is past the length {s.length}"
            return self.safety(f"slice bounds {lo}..{hi} are out of range: {what}", e.span, "slice out of range",
                               help="test the bounds first, or use `xs.slice(a, b)` (spec 5.3)")
        return VSlice(s.obj, s.path, s.start + lo, hi - lo)

    def eval_list(self, exprs: list[hir.HExpr]) -> list | None:
        """Evaluate ``exprs`` left to right, each value counted toward the
        memory bound while the later ones are evaluated (a temporary,
        decisions D-141); None after a failure or a jump."""
        out: list = []
        held = 0
        n = len(exprs)
        k = 0
        while k < n:
            x = exprs[k]
            v = self.eval(x)
            if self.flow != FLOW_NONE:
                self.unhold(held)
                return None
            out.append(v)
            k += 1
            if k < n:
                h = self.hold(x.ty, x.span)
                if h < 0:
                    self.unhold(held)
                    return None
                held += h
        self.unhold(held)
        return out

    def ev_tuple_lit(self, e: hir.HTupleLit) -> object:
        if self.linear_value(e.ty, e.span, "a linear tuple is created here"):
            return VOID
        if not self.reserve(self.cells_of(e.ty), e.span):  # no aggregate bigger than the bound (D-141)
            return VOID
        elems = self.eval_list(e.elems)
        if elems is None:
            return VOID
        return VAgg(e.ty, elems)

    def ev_array_lit(self, e: hir.HArrayLit) -> object:
        if self.linear_value(e.ty, e.span, "a linear array is created here"):
            return VOID
        if not self.reserve(self.cells_of(e.ty), e.span):
            return VOID
        elems = self.eval_list(e.elems)
        if elems is None:
            return VOID
        return VAgg(e.ty, elems)

    def is_flat(self, ty: T.Type) -> bool:
        """Elements of ``ty`` (an array) are immutable scalars or handles."""
        r = self.flat_memo.get(ty)
        if r is None:
            r = True
            if isinstance(ty, T.ArrayType):
                el = ty.elem
                if (isinstance(el, T.ArrayType) or isinstance(el, T.StructType) or isinstance(el, T.TupleType)
                        or isinstance(el, T.EnumType)):
                    r = False
            self.flat_memo[ty] = r
        return r

    def ev_array_repeat(self, e: hir.HArrayRepeat) -> object:
        if not self.reserve(self.cells_of(e.ty), e.span):
            return VOID
        b = self.eval(e.base)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(b, VAgg)
        if not self.charge(self.work_of(e.ty), e.span):
            return VOID
        if self.is_flat(e.ty):
            return VAgg(e.ty, b.elems * e.count)
        out: list = []
        k = 0
        while k < e.count:
            for x in b.elems:
                out.append(copy_value(x))
            k += 1
        return VAgg(e.ty, out)

    def ev_struct_lit(self, e: hir.HStructLit) -> object:
        if e.union_member >= 0:
            # Phase 6a (D-332): no union value exists at compile time, so no
            # member read needs to be judged there.
            return self.fail("C001", f"compile-time code cannot create a value of the union `{e.struct}`", e.span,
                             "a union value", help="reading a union member is `unsafe` (spec 7.1), which compile-"
                                                   "time code cannot check; build the union at run time "
                                                   "(decisions D-332)")
        what = "a linear struct is created here"
        if e.struct.closure is not None:
            what = "a linear closure is created here"
        if self.linear_value(e.ty, e.span, what):
            return VOID
        if not self.reserve(self.cells_of(e.ty), e.span):  # no aggregate bigger than the bound (D-141)
            return VOID
        elems = self.eval_list(e.fields)
        if elems is None:
            return VOID
        return VAgg(e.ty, elems)

    def ev_make_enum(self, e: hir.HMakeEnum) -> object:
        if self.linear_value(e.ty, e.span, "a linear enum value is created here"):
            return VOID
        payload: object = None
        if e.payload is not None:
            payload = self.eval(e.payload)
            if self.flow != FLOW_NONE:
                return VOID
        return VEnum(e.ty, e.variant, payload)

    def set_variant(self, ty: T.Type, name: str, span: Span | None) -> int:
        k = self.host.comptime_set_variant(ty, name, span)
        if k < 0:
            self.abort()
        return k

    def widen(self, v: object, target: T.Type, span: Span | None) -> object:
        """An error value of a user enum or another set as a variant of the
        inferred set ``target`` (decisions D-124)."""
        assert isinstance(v, VEnum)
        src = v.ty
        name = T.variant_name(src, v.variant)
        k = self.set_variant(target, name, span)
        if k < 0:
            return VOID
        return VEnum(target, k, v.payload)

    def ev_err_widen(self, e: hir.HErrWiden) -> object:
        v = self.eval(e.expr)
        if self.flow != FLOW_NONE:
            return VOID
        ty = e.ty
        if T.is_result(ty):
            assert isinstance(v, VEnum) and isinstance(ty, T.EnumType)
            if v.variant == T.OK_VARIANT:
                return VEnum(ty, T.OK_VARIANT, v.payload)
            inner = self.widen(v.payload, ty.args[1], e.span)
            if self.flow != FLOW_NONE:
                return VOID
            return VEnum(ty, T.ERR_VARIANT, inner)
        return self.widen(v, ty, e.span)

    def ev_error_name(self, e: hir.HErrorName) -> object:
        k = self.set_variant(e.ty, e.name, e.span)
        if k < 0:
            return VOID
        return VEnum(e.ty, k, None)

    # -- calls ----------------------------------------------------------------

    def ev_call(self, e: hir.HCall) -> object:
        args = self.eval_list(e.args)
        if args is None:
            return VOID
        func = e.func
        if isinstance(func, hir.HExtern):
            return self.fail("C001", f"compile-time code cannot call the extern function `{func.name}`", e.span,
                             "extern call at compile time",
                             help="comptime code may not perform I/O or call `extern` functions; only an untaken "
                                  "branch may contain such a call (spec 6.1, decisions D-136)")
        return self.call_function(func, args, e.span)

    def ev_call_indirect(self, e: hir.HCallIndirect) -> object:
        f = self.eval(e.callee)
        if self.flow != FLOW_NONE:
            return VOID
        args = self.eval_list(e.args)
        if args is None:
            return VOID
        assert isinstance(f, VFn)
        if isinstance(f.func, hir.HExtern):
            return self.fail("C001", f"compile-time code cannot call the C function `{f.func.name}`", e.span,
                             "a C function", help="C functions exist only at run time; call it from run-time "
                                                  "code (decisions D-333, D-339)")
        return self.call_function(f.func, args, e.span)

    def call_function(self, func: object, args: list, span: Span) -> object:
        assert isinstance(func, hir.HFunction)
        entry: MemoEntry | None = None
        if self.host.memoized(func):
            # A function returning `type` (decisions D-146): one evaluation
            # per argument tuple; a hit costs no quota.
            entry = self.host.memo_entry(func, args, span)
            if entry is None:
                return self.abort()  # reported (C002 depth, T018)
            if entry.state == MEMO_DONE:
                return copy_value(entry.value)
            if entry.state == MEMO_FAILED:
                return self.abort()
            if entry.state == MEMO_RUNNING and entry.partial is not None:
                return VType(entry.partial)
            if entry.state == MEMO_RUNNING and entry.started:
                return self.fail("T018", f"`{entry.display}` depends on itself before it has made its type", span,
                                 "cyclic type constructor call",
                                 help="a type constructor may name its own result only inside the `struct` / "
                                      "`enum` it returns, behind a pointer (`next: ?*Node(T)`; decisions D-146)")
        if not self.tick(span):
            if entry is not None:
                self.host.memo_finish(entry, None, func.ret)
            return VOID
        if func.max_depth > 0:
            # `@recursive(max_depth = N)` (D-128): like the compiled
            # prologue, the (N+1)-th live activation returns
            # `Err(error.StackExhausted)` without running the body (only the
            # depth is counted at compile time, not the stack).
            live = self.active.get(func, 0)
            if live >= func.max_depth:
                return self.stack_exhausted(func, span)
        if len(self.frames) > MAX_CALL_DEPTH:
            # A function only compile-time code calls is outside the
            # run-time call graph, so no P006 bounds its recursion: this
            # depth and the quota do (spec 5.5, 6.1; decisions D-136, D-207).
            return self.fail("C002", f"compile-time calls nest deeper than {MAX_CALL_DEPTH} frames", span,
                             "too deep",
                             notes=[f"compile-time recursion is bounded by a call depth of {MAX_CALL_DEPTH} frames "
                                    "and the eval quota; a function only compile-time code calls is not part of the "
                                    "run-time call graph, so P006 does not reject its recursion (spec 5.5, 6.1)"],
                             help="comptime recursion is bounded by the call depth and the quota "
                                  "(decisions D-141, D-207)")
        if self.linear_value(func.ret, span, f"`{func.name}` returns a linear value"):
            return VOID
        body = self.host.comptime_body(func, span)
        if body is None:
            if entry is not None:
                self.host.memo_finish(entry, None, func.ret)
            return self.abort()
        if func.max_depth > 0:
            self.active[func] = self.active.get(func, 0) + 1
        frame = Frame(func, span)
        frame.memo = entry
        if entry is not None:
            self.host.memo_start(entry)
        caller = self.frame
        self.frames.append(frame)
        self.frame = frame
        i = 0
        while i < len(func.params) and i < len(args):
            p = func.params[i]
            obj = self.new_object(p.ty, args[i], "`" + p.name + "`", span)
            if obj is None:
                break
            frame.locals[p] = obj
            i += 1
        v: object = VOID
        if self.flow == FLOW_NONE:
            v = self.ev_block(body)
        self.frames.pop()
        self.frame = caller
        self.kill_objects(frame.objects, 0)
        if func.max_depth > 0:
            self.active[func] = self.active.get(func, 0) - 1
        if self.flow == FLOW_RETURN:
            v = self.flow_value
            self.flow = FLOW_NONE
            self.flow_value = VOID
        if entry is not None:
            if self.flow != FLOW_NONE:
                self.host.memo_finish(entry, None, func.ret)
            elif not self.host.memo_finish(entry, v, func.ret):
                return self.abort()
        return v

    def stack_exhausted(self, func: hir.HFunction, span: Span | None) -> object:
        """``Err(error.StackExhausted)`` of ``func``'s result type, as its
        ``@recursive`` prologue returns it (D-128, D-129)."""
        ret = func.ret
        assert isinstance(ret, T.EnumType) and T.is_result(ret)
        err_ty = ret.args[1]
        k = self.set_variant(err_ty, STACK_EXHAUSTED, span)
        if k < 0:
            return VOID
        return VEnum(ret, T.ERR_VARIANT, VEnum(err_ty, k, None))

    # -- operators ------------------------------------------------------------

    def ev_binary(self, e: hir.HBinary) -> object:
        op = e.op
        if op == "land" or op == "lor":
            a = self.eval(e.lhs)
            if self.flow != FLOW_NONE:
                return VOID
            if op == "land" and not a:
                return False
            if op == "lor" and a:
                return True
            return self.eval(e.rhs)
        a = self.eval(e.lhs)
        if self.flow != FLOW_NONE:
            return VOID
        held = self.hold(e.lhs.ty, e.lhs.span)
        if held < 0:
            return VOID
        b = self.eval(e.rhs)
        self.unhold(held)
        if self.flow != FLOW_NONE:
            return VOID
        return self.binop(e, op, a, b)

    def overflow(self, e: hir.HBinary, ty: T.Type, a: object, b: object, sym: str) -> object:
        text = source_text(e.span, f"a {sym} b")
        return self.safety(f"`{text}` overflows `{ty}`: {a} {sym} {b}", e.op_span or e.span,
                           f"overflows `{ty}`",
                           help="use the wrapping operators (`+%`, `-%`, `*%`), `checked_*` or `saturating_*` "
                                "(spec 5.2)")

    def binop(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        f = self.binop_table.get(op)
        if f is None:
            return self.fail("C008", f"operator `{op}` cannot be evaluated at compile time", e.span, "not evaluable")
        return f(self, e, op, a, b)

    def op_arith(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        assert isinstance(a, int) and isinstance(b, int)
        ty = e.ty
        if isinstance(ty, T.RangeType):
            ty = ty.base
        sym = "+"
        if op == "add":
            v = a + b
        elif op == "sub":
            v = a - b
            sym = "-"
        else:
            v = a * b
            sym = "*"
        if isinstance(ty, T.IntType):
            if v < ty.min or v > ty.max:
                return self.overflow(e, ty, a, b, sym)
        elif not self.big_int(v, e.span):
            return VOID
        return v

    def op_wrap(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        ty = e.ty
        assert isinstance(a, int) and isinstance(b, int) and isinstance(ty, T.IntType)
        if op == "add_wrap":
            return wrap_int(a + b, ty)
        if op == "sub_wrap":
            return wrap_int(a - b, ty)
        return wrap_int(a * b, ty)

    def op_div(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        assert isinstance(a, int) and isinstance(b, int)
        ty = e.ty
        sym = "/" if op == "div" else "%"
        if b == 0:
            text = source_text(e.span, f"a {sym} b")
            return self.safety(f"`{text}` divides by zero", e.op_span or e.span, "divisor is zero",
                               help="test the divisor first, or use `checked_div` / `checked_rem` (spec 5.2)")
        if isinstance(ty, T.IntType) and ty.signed and a == ty.min and b == -1:
            text = source_text(e.span, f"a {sym} b")
            return self.safety(f"`{text}` overflows `{ty}`: {a} {sym} -1", e.op_span or e.span,
                               "MIN / -1 overflows", help="use `checked_div` / `checked_rem` (spec 5.2)")
        if op == "div":
            return trunc_div(a, b)
        return trunc_rem(a, b)

    def op_shift(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        assert isinstance(a, int) and isinstance(b, int)
        ty = e.ty
        sym = "<<" if op == "shl" else ">>"
        if isinstance(ty, T.IntType):
            if b < 0 or b >= ty.bits:
                text = source_text(e.span, f"a {sym} b")
                return self.safety(f"`{text}` shifts `{ty}` by {b}, outside [0, {ty.bits})",
                                   e.op_span or e.span, "shift amount out of range",
                                   help=f"test the amount, or use `{'shl' if op == 'shl' else 'shr'}_wrapping` "
                                        "(spec 5.2)")
            if op == "shl":
                return wrap_int(a << b, ty)
            return a >> b
        if b < 0:
            return self.safety(f"shift amount {b} is negative", e.op_span or e.span, "negative shift amount")
        if op == "shl":
            if a != 0 and b > MAX_INT_BITS:
                self.big_int(1 << (MAX_INT_BITS + 1), e.span)
                return VOID
            v = a << b
            if not self.big_int(v, e.span):
                return VOID
            return v
        return a >> b

    def op_bits(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        if isinstance(a, bool):
            if op == "and":
                return a and b
            if op == "or":
                return a or b
            return a != b
        assert isinstance(a, int) and isinstance(b, int)
        if op == "and":
            return a & b
        if op == "or":
            return a | b
        return a ^ b

    def op_eq(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        same = self.values_equal(a, b, e.lhs.ty)
        if op == "eq":
            return same
        return not same

    def op_lt(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        return a < b  # type: ignore[operator]

    def op_le(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        return a <= b  # type: ignore[operator]

    def op_gt(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        return a > b  # type: ignore[operator]

    def op_ge(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        return a >= b  # type: ignore[operator]

    def op_float(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        assert isinstance(a, float) and isinstance(b, float)
        sym = "+"
        if op == "fsub":
            sym = "-"
        elif op == "fmul":
            sym = "*"
        elif op == "fdiv":
            sym = "/"
        return round_float(fold_float(sym, a, b), e.ty)

    def op_ptr(self, e: hir.HBinary, op: str, a: object, b: object) -> object:
        assert isinstance(a, VPtr) and isinstance(b, int)
        if op == "ptr_add":
            return VPtr(a.obj, a.path, a.index + b, a.single)
        return VPtr(a.obj, a.path, a.index - b, a.single)

    def values_equal(self, a: object, b: object, ty: T.Type) -> bool:
        if isinstance(a, VType) and isinstance(b, VType):
            return a.ty == b.ty  # identity for nominal types (D-145)
        if isinstance(a, VPtr) and isinstance(b, VPtr):
            if a.obj is None or b.obj is None:
                return a.obj is None and b.obj is None
            return a.obj is b.obj and a.path == b.path and a.index == b.index
        if isinstance(a, VAgg) and isinstance(b, VAgg):
            i = 0
            elems: tuple = ()
            if isinstance(ty, T.TupleType):
                elems = ty.elems
            while i < len(a.elems):
                et: T.Type = T.VOID
                if i < len(elems):
                    et = elems[i]
                if not self.values_equal(a.elems[i], b.elems[i], et):
                    return False
                i += 1
            return True
        return a == b

    def ev_unary(self, e: hir.HUnary) -> object:
        v = self.eval(e.operand)
        if self.flow != FLOW_NONE:
            return VOID
        op = e.op
        if op == "not":
            return not v
        if op == "fneg":
            assert isinstance(v, float)
            return -v
        assert isinstance(v, int)
        ty = e.ty
        if isinstance(ty, T.RangeType):
            ty = ty.base
        if op == "bitnot":
            assert isinstance(ty, T.IntType)
            return wrap_int(~v, ty)
        r = -v
        if isinstance(ty, T.IntType) and not (ty.min <= r <= ty.max):
            text = source_text(e.span, "-x")
            return self.safety(f"`{text}` overflows `{ty}`: -({v})", e.span, f"overflows `{ty}`",
                               help="use `0 -% x` or `checked_sub` (spec 5.2)")
        return r

    def ev_cast(self, e: hir.HCast) -> object:
        v = self.eval(e.expr)
        if self.flow != FLOW_NONE:
            return VOID
        src = e.expr.ty
        dst = e.ty
        if isinstance(dst, T.FloatType) or isinstance(dst, T.ComptimeFloatType):
            if isinstance(v, bool):
                return float(int(v))
            if isinstance(v, float):
                return round_float(quiet_nan(v), dst)  # `f32 as f64` quiets a NaN, like `fpext`
            return round_float(float(v), dst)
        if isinstance(dst, T.IntType) or isinstance(dst, T.RangeType) or isinstance(dst, T.ComptimeIntType):
            if isinstance(v, bool):
                return 1 if v else 0
            if isinstance(v, VEnum):
                return v.variant  # a payload-free enum's tag (decisions D-067)
            return v
        if isinstance(dst, T.RawPtrType):
            if isinstance(v, VRef):
                return self.ref_to_ptr(v)
            return v
        _ = src
        return v

    def ref_to_ptr(self, r: VRef) -> VPtr:
        """``&x as *T``: a pointer to one place, or to an element of the
        array it is in (so ``p.add(1)`` reaches the next element)."""
        if len(r.path) > 0:
            last = r.path[len(r.path) - 1]
            parent_path = r.path[0:len(r.path) - 1]
            parent = r.obj.value
            if r.obj.data is not None:
                return VPtr(r.obj, parent_path, last, False)
            for step in parent_path:
                if isinstance(parent, VAgg):
                    parent = parent.elems[step]
                elif isinstance(parent, VEnum):
                    parent = parent.payload
            if isinstance(parent, VAgg) and isinstance(parent.ty, T.ArrayType) and last >= 0:
                return VPtr(r.obj, parent_path, last, False)
        return VPtr(r.obj, r.path, 0, True)

    def ev_coerce(self, e: hir.HCoerce) -> object:
        v = self.eval(e.expr)
        if self.flow != FLOW_NONE:
            return VOID
        kind = e.kind
        if kind == "slice_shared":
            return v  # `[]mut T` -> `[]T` (phase 5b)
        if kind == "mut_to_shared":
            if isinstance(v, VRef):
                return VRef(v.obj, v.path, False)
            return v
        if kind == "range":
            ty = e.ty
            if e.checked and isinstance(ty, T.RangeType) and isinstance(v, int) and not ty.contains(v):
                text = source_text(e.expr.span, "the value")
                return self.safety(f"`{text}` is {v}, outside `{ty}`", e.span, f"not in `{ty}`",
                                   help=f"test the value first: `{ty}` holds {ty.lo} up to, not including, {ty.hi} "
                                        "(spec 5.2, decisions D-120)")
            return v
        if kind == "comptime_int":
            ty = e.ty
            if isinstance(ty, T.IntType) and isinstance(v, int) and not ty.contains(v):
                text = source_text(e.expr.span, "the value")
                return self.safety(f"`{text}` is {v}, which does not fit in `{ty}`", e.span,
                                   f"out of range for `{ty}`",
                                   help=f"`{ty}` holds {ty.min} to {ty.max} (spec 3.4, decisions D-137)")
            return v
        if kind == "comptime_float":
            assert isinstance(v, float)
            return round_float(v, e.ty)
        return v  # "ptr" (the same pointer), "never" (not reached)

    def ev_bit_cast(self, e: hir.HBitCast) -> object:
        v = self.eval(e.expr)
        if self.flow != FLOW_NONE:
            return VOID
        src = e.expr.ty
        dst = e.ty
        if isinstance(src, T.RawPtrType) and isinstance(dst, T.RawPtrType) and src.pointee == dst.pointee:
            return v
        if contains_ptr(src) or contains_ptr(dst):
            return self.fail("C008", f"`@bit_cast` from `{src}` to `{dst}` cannot be evaluated at compile time",
                             e.span, "addresses are not known at compile time",
                             help="comptime pointers are handles into comptime memory, not numbers: they convert "
                                  "only to pointers to the same type (decisions D-139)")
        data = value_bytes(v, src)
        return bytes_value(data, 0, dst)

    # -- integer helpers ------------------------------------------------------

    def ev_int_convert(self, e: hir.HIntConvert) -> object:
        v = self.eval(e.expr)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(v, int)
        if e.kind == "truncate":
            ty = e.ty
            if isinstance(ty, T.RangeType):
                ty = ty.base
            assert isinstance(ty, T.IntType)
            return wrap_int(v, ty)
        opt = e.ty
        assert isinstance(opt, T.EnumType)
        target = T.int_base(opt.args[0])
        if target is not None and target.contains(v):
            return VEnum(opt, T.SOME_VARIANT, v)
        return VEnum(opt, T.NONE_VARIANT, None)

    def ev_num_convert(self, e: hir.HNumConvert) -> object:
        """``U.try_from(x)`` / ``F.round_from(x)`` over floats (phase 5g,
        decisions D-269), bit for bit like the compiled code."""
        v = self.eval(e.expr)
        if self.flow != FLOW_NONE:
            return VOID
        src = e.expr.ty
        if e.kind == "round_from":
            if isinstance(v, float):
                return round_float(v, e.ty)
            assert isinstance(v, int)
            return int_to_float(v, e.ty)
        opt = e.ty
        assert isinstance(opt, T.EnumType)
        dst = opt.args[0]
        r = num_try_from(v, T.int_base(src) if T.int_base(src) is not None else src, dst)
        if r is None:
            return VEnum(opt, T.NONE_VARIANT, None)
        return VEnum(opt, T.SOME_VARIANT, r)

    def ev_checked_arith(self, e: hir.HCheckedArith) -> object:
        a = self.eval(e.lhs)
        if self.flow != FLOW_NONE:
            return VOID
        b = self.eval(e.rhs)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(a, int) and isinstance(b, int)
        opt = e.ty
        assert isinstance(opt, T.EnumType)
        ty = T.int_base(opt.args[0])
        assert ty is not None
        op = e.op
        v = 0
        if op == "add":
            v = a + b
        elif op == "sub":
            v = a - b
        elif op == "mul":
            v = a * b
        else:
            if b == 0 or (ty.signed and a == ty.min and b == -1):
                return VEnum(opt, T.NONE_VARIANT, None)
            if op == "div":
                v = trunc_div(a, b)
            else:
                v = trunc_rem(a, b)
        if not ty.contains(v):
            return VEnum(opt, T.NONE_VARIANT, None)
        return VEnum(opt, T.SOME_VARIANT, v)

    def ev_int_op(self, e: hir.HIntOp) -> object:
        vals: list[int] = []
        for a in e.args:
            v = self.eval(a)
            if self.flow != FLOW_NONE:
                return VOID
            assert isinstance(v, int)
            vals.append(v)
        ty = e.ty
        if isinstance(ty, T.RangeType):
            ty = ty.base
        assert isinstance(ty, T.IntType)
        if e.op == "shl_wrapping" or e.op == "shr_wrapping":
            amount = vals[1] & (ty.bits - 1)
            if e.op == "shl_wrapping":
                return wrap_int(vals[0] << amount, ty)
            return vals[0] >> amount
        return fold_int_op(e.op, vals, ty)

    def ev_index_get(self, e: hir.HIndexGet) -> object:
        b = self.eval(e.base)
        if self.flow != FLOW_NONE:
            return VOID
        i = self.eval(e.index)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(i, int)
        s = self.slice_of(b)
        if 0 <= i < s.length:
            return VEnum(e.ty, T.SOME_VARIANT, VRef(s.obj, s.path + (s.start + i,), False))
        return VEnum(e.ty, T.NONE_VARIANT, None)

    def ev_slice_get(self, e: hir.HSliceGet) -> object:
        b = self.eval(e.base)
        if self.flow != FLOW_NONE:
            return VOID
        lo = self.eval(e.lo)
        if self.flow != FLOW_NONE:
            return VOID
        hi = self.eval(e.hi)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(lo, int) and isinstance(hi, int)
        s = self.slice_of(b)
        if 0 <= lo <= hi <= s.length:
            return VEnum(e.ty, T.SOME_VARIANT, VSlice(s.obj, s.path, s.start + lo, hi - lo))
        return VEnum(e.ty, T.NONE_VARIANT, None)

    # -- blocks and control flow ----------------------------------------------

    def ev_block(self, e: hir.HBlock) -> object:
        return self.block_value(e, True)

    def block_value(self, e: hir.HBlock, kill: bool) -> object:
        """The value of a block: its statements, its tail, then its pending
        defers; ``kill``: its objects die at its end (not for the outermost
        block of a top-level evaluation, whose locals the result may refer
        to until it is frozen, decisions D-140)."""
        frame = self.frame
        base_o = len(frame.objects)
        base_d = len(frame.defers)
        v: object = VOID
        for st in e.stmts:
            self.exec_stmt(st)
            if self.flow != FLOW_NONE:
                break
        if self.flow == FLOW_NONE and e.tail is not None:
            v = self.eval(e.tail)
        if len(frame.defers) > base_d:
            self.run_defers(frame, base_d)
        if kill and len(frame.objects) > base_o:
            self.kill_objects(frame.objects, base_o)
        return v

    def run_defers(self, frame: Frame, base: int) -> None:
        """Run the pending ``defer`` bodies above ``base``, innermost first
        (spec 4.6): also when a ``break`` / ``continue`` / ``return`` leaves
        the block, whose flow they keep; not after a failure."""
        while len(frame.defers) > base:
            body = frame.defers.pop()
            if self.flow == FLOW_ABORT:
                continue
            if isinstance(body, hir.HErrDefer) and (self.flow != FLOW_RETURN or not self.flow_error):
                continue  # an `errdefer` runs only at an error exit (D-290)
            saved_flow = self.flow
            saved_target = self.flow_target
            saved_value = self.flow_value
            saved_error = self.flow_error
            self.flow = FLOW_NONE
            if isinstance(body, hir.HErrDefer):
                self.eval(body.call)
            else:
                self.ev_block(body)
            if self.flow != FLOW_ABORT:
                self.flow = saved_flow
                self.flow_target = saved_target
                self.flow_value = saved_value
                self.flow_error = saved_error

    def leave(self, base_o: int, base_d: int) -> None:
        """End a scope that is not a block (a `match` arm, a loop iteration)."""
        frame = self.frame
        if len(frame.defers) > base_d:
            self.run_defers(frame, base_d)
        if len(frame.objects) > base_o:
            self.kill_objects(frame.objects, base_o)

    def exec_stmt(self, st: hir.HStmt) -> None:
        if isinstance(st, hir.HAssign):
            self.exec_assign(st)
            return
        if isinstance(st, hir.HLet):
            v = self.eval(st.init)
            if self.flow != FLOW_NONE:
                return
            pat = st.pattern
            if isinstance(pat, hir.HPatBind):
                self.bind(pat.local, v, pat.span)
                return
            self.bind_value(pat, v, st.span)
            return
        if isinstance(st, hir.HExprStmt):
            self.eval(st.expr)
            return
        if isinstance(st, hir.HDefer):
            self.frame.defers.append(st.body)
            return
        if isinstance(st, hir.HErrDefer):
            self.frame.defers.append(st)
            return
        self.fail("C008", "this statement cannot be evaluated at compile time", st.span, "not evaluable")

    def exec_assign(self, st: hir.HAssign) -> None:
        val = st.value
        place = st.place
        if st.compound and isinstance(val, hir.HBinary):
            # `place op= v`: `v` first, then the read and the write (D-050).
            b = self.eval(val.rhs)
            if self.flow != FLOW_NONE:
                return
            if isinstance(place, hir.HLocalRef):
                obj = self.frame.locals.get(place.local)
                if obj is not None:
                    r = self.binop(val, val.op, obj.value, b)
                    if self.flow == FLOW_NONE:
                        obj.value = r
                    return
            loc = self.place(place)
            if loc is None:
                return
            a = self.read(loc[0], loc[1], place.span)
            if self.flow != FLOW_NONE:
                return
            r = self.binop(val, val.op, a, b)
            if self.flow != FLOW_NONE:
                return
            self.write(loc[0], loc[1], r, st.span)
            return
        v = self.eval(val)
        if self.flow != FLOW_NONE:
            return
        if isinstance(place, hir.HLocalRef):
            obj = self.frame.locals.get(place.local)
            if obj is not None:
                obj.value = v
                return
        loc = self.place(place)
        if loc is None:
            return
        self.write(loc[0], loc[1], v, st.span)

    def bind_value(self, pat: hir.HPattern, v: object, span: Span | None) -> None:
        """An irrefutable ``let`` pattern over the value ``v``."""
        if isinstance(pat, hir.HPatBind):
            self.bind(pat.local, v, pat.span)
            return
        if isinstance(pat, hir.HPatWild):
            return
        if isinstance(pat, hir.HPatTuple) or isinstance(pat, hir.HPatStruct):
            subs: list[hir.HPattern] = []
            if isinstance(pat, hir.HPatTuple):
                subs = pat.elems
            else:
                subs = pat.fields
            assert isinstance(v, VAgg)
            i = 0
            while i < len(subs):
                self.bind_value(subs[i], v.elems[i], span)
                if self.flow != FLOW_NONE:
                    return
                i += 1
            return
        obj = self.new_object(pat.ty, v, "a temporary", span)
        if obj is None:
            return
        binds: list = []
        if not self.match_pat(pat, obj, (), "value", binds):
            if self.flow == FLOW_NONE:
                self.fail("C008", "this pattern does not match at compile time", pat.span, "no match")
            return
        self.bind_all(binds, span)

    def bind_all(self, binds: list, span: Span | None) -> None:
        for local, val in binds:
            if not self.bind(local, val, span):
                return

    def match_pat(self, pat: hir.HPattern, obj: MemObject, path: tuple, mode: str, binds: list) -> bool:
        """Test ``pat`` against the place ``path`` in ``obj``, collecting the
        bindings (by value: copies; ``mode`` "ref" / "mut": references)."""
        if isinstance(pat, hir.HPatWild):
            return True
        if isinstance(pat, hir.HPatBind):
            if mode == "value":
                v = self.read(obj, path, pat.span)
                if self.flow != FLOW_NONE:
                    return False
                binds.append((pat.local, v))
            else:
                binds.append((pat.local, VRef(obj, path, mode == "mut")))
            return True
        if isinstance(pat, hir.HPatLit):
            v = self.peek(obj, path, pat.span)
            if self.flow != FLOW_NONE:
                return False
            if isinstance(v, bool):
                return (1 if v else 0) == pat.value
            return v == pat.value
        if isinstance(pat, hir.HPatVariant):
            v = self.peek(obj, path, pat.span)
            if self.flow != FLOW_NONE:
                return False
            k = 0
            sub_path = path + (PAYLOAD,)
            if isinstance(v, VPtr):
                k = T.SOME_VARIANT
                if v.obj is None:
                    k = T.NONE_VARIANT
                sub_path = path
            else:
                assert isinstance(v, VEnum)
                k = v.variant
            if k != pat.variant:
                return False
            if pat.sub is None:
                return True
            return self.match_pat(pat.sub, obj, sub_path, mode, binds)
        if isinstance(pat, hir.HPatTuple) or isinstance(pat, hir.HPatStruct):
            subs: list[hir.HPattern] = []
            if isinstance(pat, hir.HPatTuple):
                subs = pat.elems
            else:
                subs = pat.fields
            i = 0
            while i < len(subs):
                if not self.match_pat(subs[i], obj, path + (i,), mode, binds):
                    return False
                i += 1
            return True
        self.fail("C008", "this pattern cannot be evaluated at compile time", pat.span, "not evaluable")
        return False

    def ev_match(self, e: hir.HMatch) -> object:
        frame = self.frame
        base_o = len(frame.objects)
        base_d = len(frame.defers)
        loc: tuple | None = None
        if e.ref_mode == "" and not hir.is_place(e.scrutinee):
            v = self.eval(e.scrutinee)
            if self.flow != FLOW_NONE:
                return VOID
            obj = self.new_object(e.scrutinee.ty, v, "a temporary", e.span)
            if obj is None:
                return VOID
            loc = (obj, ())
        else:
            loc = self.place(e.scrutinee)
            if loc is None:
                return VOID
        mode = "value"
        if e.ref_mode == "ref":
            mode = "ref"
        elif e.ref_mode == "mut":
            mode = "mut"
        for arm in e.arms:
            for pat in arm.pats:
                binds: list = []
                if self.match_pat(pat, loc[0], loc[1], mode, binds):
                    self.bind_all(binds, arm.span)
                    v2: object = VOID
                    if self.flow == FLOW_NONE:
                        v2 = self.eval(arm.body)
                    self.leave(base_o, base_d)
                    return v2
                if self.flow != FLOW_NONE:
                    return VOID
        return self.fail("C008", "no `match` arm matches at compile time", e.match_span, "no arm matches")

    def ev_if(self, e: hir.HIf) -> object:
        c = self.eval(e.cond)
        if self.flow != FLOW_NONE:
            return VOID
        if c:
            return self.ev_block(e.then)
        if e.else_ is None:
            return VOID
        return self.eval(e.else_)

    def loop_flow(self, e: hir.HExpr) -> int:
        """After a loop body: 0 go on, 1 leave the loop (``break``), 2
        propagate (another loop's jump, ``return``, a failure)."""
        if self.flow == FLOW_NONE:
            return 0
        if self.flow == FLOW_CONTINUE and self.flow_target is e:
            self.flow = FLOW_NONE
            return 0
        if self.flow == FLOW_BREAK and self.flow_target is e:
            self.flow = FLOW_NONE
            return 1
        return 2

    def ev_loop(self, e: hir.HLoop) -> object:
        body = e.body
        while True:
            self.ev_block(body)
            if self.flow != FLOW_NONE:
                k = self.loop_flow(e)
                if k == 1:
                    v = self.flow_value
                    self.flow_value = VOID
                    return v
                if k == 2:
                    return VOID
            self.branches += 1
            if self.branches > self.quota and not self.tick(e.kw_span):
                return VOID

    def ev_while(self, e: hir.HWhile) -> object:
        cond = e.cond
        body = e.body
        while True:
            c = self.eval(cond)
            if self.flow != FLOW_NONE:
                return VOID
            if not c:
                return VOID
            self.ev_block(body)
            if self.flow != FLOW_NONE:
                k = self.loop_flow(e)
                if k == 1:
                    self.flow_value = VOID
                    return VOID
                if k == 2:
                    return VOID
            self.branches += 1
            if self.branches > self.quota and not self.tick(e.kw_span):
                return VOID

    def ev_for(self, e: hir.HFor) -> object:
        frame = self.frame
        base_o = len(frame.objects)
        base_d = len(frame.defers)
        if e.kind == "range":
            assert e.lo is not None and e.hi is not None
            lo = self.eval(e.lo)
            if self.flow != FLOW_NONE:
                return VOID
            hi = self.eval(e.hi)
            if self.flow != FLOW_NONE:
                return VOID
            assert isinstance(lo, int) and isinstance(hi, int)
            i = lo
            while i < hi:
                self.bind_value(e.pattern, i, e.kw_span)
                if self.flow == FLOW_NONE:
                    self.ev_block(e.body)
                self.leave(base_o, base_d)
                if self.flow != FLOW_NONE:
                    k = self.loop_flow(e)
                    if k == 1:
                        break
                    if k == 2:
                        return VOID
                i += 1
                if not self.tick(e.kw_span):
                    return VOID
            self.flow_value = VOID
            return VOID
        assert e.iterable is not None
        if e.kind == "iter" or e.kind == "drain":
            # Phase 5d (decisions D-244): iterator protocols run only at run
            # time (their `next` calls are ordinary method calls).
            return self.fail("C001", "a `for` over an iterator or a drain cannot run in comptime code", e.kw_span,
                             help="loop with `while` and call `next()` yourself (decisions D-244)")
        it = self.eval(e.iterable)
        if self.flow != FLOW_NONE:
            return VOID
        if e.kind == "tokens":
            assert isinstance(it, MC.MTokens)
            return self.for_tokens(e, it)
        holder: MemObject | None = None
        sl: VSlice | None = None
        n = 0
        if e.kind == "array":
            assert isinstance(it, VAgg)
            holder = self.new_object(e.iterable.ty, it, "the iterated array", e.kw_span)
            if holder is None:
                return VOID
            n = len(it.elems)
        else:
            sl = self.slice_of(it)
            n = sl.length
        base_o = len(frame.objects)
        mode = e.mode
        k = 0
        while k < n:
            if e.index_pat is not None:
                self.bind_value(e.index_pat, k, e.kw_span)
            if self.flow == FLOW_NONE:
                if holder is not None:
                    self.bind_value(e.pattern, self.read(holder, (k,), e.kw_span), e.kw_span)
                else:
                    assert sl is not None
                    if self.check_alive(sl.obj, e.kw_span):
                        binds: list = []
                        if self.match_pat(e.pattern, sl.obj, sl.path + (sl.start + k,), mode, binds):
                            self.bind_all(binds, e.kw_span)
            if self.flow == FLOW_NONE:
                self.ev_block(e.body)
            self.leave(base_o, base_d)
            if self.flow != FLOW_NONE:
                r = self.loop_flow(e)
                if r == 1:
                    break
                if r == 2:
                    if holder is not None:
                        self.kill_objects(frame.objects, base_o - 1)
                    return VOID
            k += 1
            if not self.tick(e.kw_span):
                return VOID
        if holder is not None:
            self.kill_objects(frame.objects, base_o - 1)
        self.flow_value = VOID
        return VOID

    # -- code values (phase 4e, spec 6.4, decisions D-172..D-177) -------------

    def bytes_value(self, data: bytes) -> VSlice:
        """A ``[]u8`` over static bytes (a token's text, ``to_text()``)."""
        return VSlice(self.string_obj(data, [""]), (), 0, len(data))

    def static_slice(self, elem: T.Type, values: list) -> VSlice:
        """A read-only ``[]elem`` over ``values`` (``node.children``, a
        call's ``args``)."""
        aty = T.ArrayType(elem, len(values))
        obj = static_object(aty, VAgg(aty, values))
        return VSlice(obj, (), 0, len(values))

    def ev_intrinsic_call(self, e: hir.HIntrinsicCall) -> object:
        """A run-time std intrinsic (phase 5b, decisions D-222) has no
        meaning at compile time: C008 -- except the math intrinsics of
        phase 5g (D-270), which are exact (charmi0/mathfold.py)."""
        if e.name in MF_INT_NAMES or e.name in MF_FLOAT_NAMES:
            vals: list = []
            for a in e.args:
                v = self.eval(a)
                if self.flow != FLOW_NONE:
                    return VOID
                vals.append(v)
            if e.name in MF_INT_NAMES:
                ity = e.type_arg
                assert isinstance(ity, T.IntType) and isinstance(vals[0], int)
                return MF.fold_int(e.name, vals[0], ity.bits, ity.signed)
            fty = e.ty
            assert isinstance(fty, T.FloatType)
            return MF.fold_float(e.name, vals, fty.bits)
        if e.name in CT_ARCH_NAMES:
            return self.ev_arch_intrinsic(e)
        if e.name.startswith("atomic."):
            return self.ev_atomic(e)
        if e.name.startswith("fiber."):
            return self.fail_fiber(e)
        return self.fail("C008", f"`{e.name}` is a run-time operation; it cannot be evaluated at compile time",
                         e.span, "not evaluable at compile time")

    def fail_fiber(self, e: hir.HIntrinsicCall) -> object:
        """C008 for std.fiber at compile time (phase 6i, D-398): fibers do not
        exist there.  Reported at the call that entered std.fiber -- the
        outermost frame of one of its functions -- naming that function,
        with the frames outside it labelled as usual."""
        k = 0
        while k < len(self.frames):
            fr = self.frames[k]
            fn = fr.func
            name = ""
            if isinstance(fn, hir.HFunction):
                name = fn.name
            if fr.call_span is not None and (name.startswith("fiber.") or name.startswith("std.fiber.")):
                inner = self.frames
                self.frames = inner[:k]
                shown = name
                if shown.startswith("std."):
                    shown = shown[4:]
                r = self.fail("C008", f"`{shown}` is a fiber operation; fibers do not exist at compile time",
                              fr.call_span, "not evaluable at compile time",
                              notes=["a fiber needs a run-time stack and scheduler (spec 7.4; decisions D-398)"])
                self.frames = inner
                return r
            k += 1
        return self.fail("C008", f"`{e.name}` is a run-time operation; it cannot be evaluated at compile time",
                         e.span, "not evaluable at compile time")

    def ev_atomic(self, e: hir.HIntrinsicCall) -> object:
        """std.sync's atomics at compile time (phase 6d, decisions D-354):
        exact and single-threaded -- a read-modify-write of the cell the
        pointer reaches (C009 for a bad pointer, as for `p.read()`); the
        ordering means nothing here, and a fence does nothing."""
        vals: list = []
        for a in e.args:
            v = self.eval(a)
            if self.flow != FLOW_NONE:
                return VOID
            vals.append(v)
        if e.name == "atomic.fence":
            return VOID
        p = vals[0]
        if not isinstance(p, VPtr):
            return self.fail("C008", "this atomic operation needs a pointer known at compile time", e.span,
                             "not evaluable at compile time")
        loc = self.ptr_place(p, e.span)
        if loc is None:
            return VOID
        old = self.read(loc[0], loc[1], e.span)
        if self.flow != FLOW_NONE or old is None:
            return VOID
        op = e.name[len("atomic."):]
        if op == "load":
            return old
        if op == "store":
            self.write(loc[0], loc[1], vals[1], e.span)
            return VOID
        if op == "cmpxchg" or op == "cmpxchg_weak":
            if ct_equal(old, vals[1]):
                self.write(loc[0], loc[1], vals[2], e.span)
            return old
        new: object = vals[1]
        ty = e.type_arg
        if isinstance(ty, T.IntType) and isinstance(old, int) and isinstance(vals[1], int):
            x = old
            y = vals[1]
            r = y
            if op == "add":
                r = x + y
            elif op == "sub":
                r = x - y
            elif op == "and":
                r = x & y
            elif op == "or":
                r = x | y
            elif op == "xor":
                r = x ^ y
            elif op == "max":
                r = x if x > y else y
            elif op == "min":
                r = x if x < y else y
            new = wrap_int(r, ty)
        elif isinstance(old, bool) and isinstance(vals[1], bool):
            if op == "and":
                new = old and vals[1]
            elif op == "or":
                new = old or vals[1]
            elif op == "xor":
                new = old != vals[1]
        self.write(loc[0], loc[1], new, e.span)
        return old

    def ev_arch_intrinsic(self, e: hir.HIntrinsicCall) -> object:
        """std.arch's instructions and std.hint at compile time (phase 5.3,
        D-326): the instructions lane by lane (``simdfold.py``); a false
        ``assume`` or a reached ``unreachable`` is C009 (spec 3.6)."""
        vals: list = []
        for a in e.args:
            v = self.eval(a)
            if self.flow != FLOW_NONE:
                return VOID
            vals.append(v)
        name = e.name
        if name == "hint.likely" or name == "hint.unlikely":
            return vals[0]
        if name == "hint.prefetch_at":
            return VOID
        if name == "hint.assume":
            if vals[0] is True:
                return VOID
            return self.safety("`hint.assume` was given `false` at compile time", e.span, "assumption is false",
                               help="a false assumption is undefined behavior at run time (spec 3.6)")
        if name == "hint.unreachable":
            return self.safety("`hint.unreachable` was reached at compile time", e.span, "reached",
                               help="reaching it is undefined behavior at run time (spec 3.6)")
        if name == "x86.pshufb" or name == "aarch64.tbl1":
            a0 = vals[0]
            b0 = vals[1]
            assert isinstance(a0, VVector) and isinstance(b0, VVector)
            if name == "x86.pshufb":
                return VVector(e.ty, tuple(SF.pshufb(list(a0.lanes), list(b0.lanes))))
            return VVector(e.ty, tuple(SF.tbl1(list(a0.lanes), list(b0.lanes))))
        crc = vals[0]
        x = vals[1]
        assert isinstance(crc, int) and isinstance(x, int)
        nbytes = CT_CRC_BYTES[name]
        poly = SF.CRC32C_POLY if name.startswith("x86.") else SF.CRC32_POLY
        return SF.crc_step(crc, x, nbytes, poly)

    def ev_vector_op(self, e: hir.HVectorOp) -> object:
        """A vector operation at compile time, lane by lane with the scalar
        rules (spec 3.6; phase 5.3, decisions D-323; ``simdfold.py``).  A lane
        index out of range is C009 (as an array index is); the unchecked
        memory operations are evaluated like their checked forms after the
        test, which unsafe code upheld."""
        if e.op == "const":
            assert isinstance(e.extra, VVector)
            return e.extra
        vals: list = []
        for a in e.args:
            v = self.eval(a)
            if self.flow != FLOW_NONE:
                return VOID
            vals.append(v)
        op = e.op
        ty = e.ty
        if op == "splat":
            assert isinstance(ty, T.VectorType)
            lanes0: list = []
            k = 0
            while k < ty.lanes:
                lanes0.append(vals[0])
                k += 1
            return VVector(ty, tuple(lanes0))
        if op == "from_array":
            arr = vals[0]
            assert isinstance(arr, VAgg)
            return VVector(ty, tuple(arr.elems))
        if op == "load" or op == "load_unchecked":
            return self.vector_load(e, vals[0], vals[1])
        if op == "store" or op == "store_unchecked":
            return self.vector_store(e, vals[0], vals[1], vals[2])
        v0 = vals[0]
        assert isinstance(v0, VVector)
        vt = v0.ty
        assert isinstance(vt, T.VectorType)
        elem = vt.elem
        lanes = list(v0.lanes)
        if op == "to_array":
            return VAgg(ty, lanes)
        if op == "extract" or op == "insert" or op == "get":
            i = vals[1]
            assert isinstance(i, int)
            if op == "get":
                if 0 <= i < vt.lanes:
                    return VEnum(ty, T.SOME_VARIANT, lanes[i])
                return VEnum(ty, T.NONE_VARIANT, None)
            if not self.index_ok(i, vt.lanes, vt, e.site if e.site is not None else e.span):
                return VOID
            if op == "extract":
                return lanes[i]
            lanes[i] = vals[2]
            return VVector(vt, tuple(lanes))
        if op == "shl" or op == "shr":
            amt = vals[1]
            assert isinstance(amt, int) and isinstance(elem, T.IntType)
            if amt < 0 or amt >= elem.bits:
                return self.safety(f"shift amount {amt} is out of range for `{vt}` lanes", e.site, "invalid shift",
                                   help="vector lanes shift by 0 to T.BITS - 1 (spec 3.6)")
            amts: list = []
            for _x in lanes:
                amts.append(amt)
            out = SF.lane_op(op, [lanes, amts], elem)
            return VVector(vt, tuple(out or []))
        others: list[list] = [lanes]
        k2 = 1
        while k2 < len(vals):
            vk = vals[k2]
            if isinstance(vk, VVector):
                others.append(list(vk.lanes))
            k2 += 1
        if op in SF.CMP_NAMES:
            out2 = SF.lane_op(op, others, elem)
            return VVector(ty, tuple(out2 or []))
        if op in ("checked_add", "checked_sub", "checked_mul"):
            assert isinstance(elem, T.IntType)
            if SF.overflows(op, others[0], others[1], elem):
                return VEnum(ty, T.NONE_VARIANT, None)
            stem = op[len("checked_"):]
            out3 = SF.lane_op(stem + "_wrap", others, elem)
            return VEnum(ty, T.SOME_VARIANT, VVector(vt, tuple(out3 or [])))
        if op == "checked_div" or op == "checked_rem":
            assert isinstance(elem, T.IntType)
            if not SF.div_ok(others[0], others[1], elem):
                return VEnum(ty, T.NONE_VARIANT, None)
            out4 = SF.lane_op(op[len("checked_"):], others, elem)
            return VEnum(ty, T.SOME_VARIANT, VVector(vt, tuple(out4 or [])))
        if op == "select":
            a = vals[1]
            b = vals[2]
            assert isinstance(a, VVector) and isinstance(b, VVector)
            sel: list = []
            k3 = 0
            while k3 < len(lanes):
                sel.append(a.lanes[k3] if lanes[k3] else b.lanes[k3])
                k3 += 1
            return VVector(ty, tuple(sel))
        if op == "all":
            return all(lanes)
        if op == "any":
            return any(lanes)
        if op == "count":
            n = 0
            for x in lanes:
                if x:
                    n += 1
            return n
        if op == "to_bits":
            return SF.to_bits(lanes)
        if op == "shuffle" or op == "swizzle":
            idx = e.extra
            assert isinstance(idx, tuple)
            second = others[1] if op == "shuffle" else lanes
            return VVector(ty, tuple(SF.shuffle(lanes, second, idx)))
        if op.startswith("reduce_"):
            return SF.reduce(op, lanes, elem)
        if op == "widen" or op == "truncate":
            assert isinstance(ty, T.VectorType)
            conv: list = []
            for x in lanes:
                if op == "widen":
                    conv.append(SF.widen(x, elem, ty.elem))
                else:
                    dl = ty.elem
                    assert isinstance(dl, T.IntType)
                    conv.append(SF.truncate(x, dl))
            return VVector(ty, tuple(conv))
        if op == "try_from":
            dst = T.variant_payload(ty, T.SOME_VARIANT)
            assert isinstance(dst, T.VectorType)
            conv2: list = []
            for x in lanes:
                r = SF.try_lane(x, elem, dst.elem)
                if r is None:
                    return VEnum(ty, T.NONE_VARIANT, None)
                conv2.append(r)
            return VEnum(ty, T.SOME_VARIANT, VVector(dst, tuple(conv2)))
        if op == "bit_cast":
            data = value_bytes(v0, vt)
            return bytes_value(data, 0, ty)
        out5 = SF.lane_op(op, others, elem)
        if out5 is None:
            return self.fail("C008", f"the vector operation `{op}` cannot be evaluated at compile time", e.span,
                             "not evaluable at compile time")
        return VVector(ty, tuple(out5))

    def vector_load(self, e: hir.HVectorOp, xs: object, at: object) -> object:
        assert isinstance(xs, VSlice) and isinstance(at, int)
        vt = e.ty
        if e.op == "load":
            vt = T.variant_payload(e.ty, T.SOME_VARIANT)
        assert isinstance(vt, T.VectorType)
        if at + vt.lanes > xs.length:
            if e.op == "load":
                return VEnum(e.ty, T.NONE_VARIANT, None)
            return self.safety(f"`load_unchecked` of {vt.lanes} lanes at {at} is out of bounds for a slice of "
                               f"length {xs.length}", e.span, "out of bounds")
        if not self.check_alive(xs.obj, e.span):
            return VOID
        lanes: list = []
        k = 0
        while k < vt.lanes:
            x = self.read(xs.obj, xs.path + (xs.start + at + k,), e.span)
            if self.flow != FLOW_NONE:
                return VOID
            lanes.append(x)
            k += 1
        v = VVector(vt, tuple(lanes))
        if e.op == "load":
            return VEnum(e.ty, T.SOME_VARIANT, v)
        return v

    def vector_store(self, e: hir.HVectorOp, v: object, xs: object, at: object) -> object:
        assert isinstance(v, VVector) and isinstance(xs, VSlice) and isinstance(at, int)
        n = len(v.lanes)
        if at + n > xs.length:
            if e.op == "store":
                return False
            return self.safety(f"`store_unchecked` of {n} lanes at {at} is out of bounds for a slice of length "
                               f"{xs.length}", e.span, "out of bounds")
        if not self.check_alive(xs.obj, e.span):
            return VOID
        k = 0
        while k < n:
            self.write(xs.obj, xs.path + (xs.start + at + k,), v.lanes[k], e.span)
            if self.flow != FLOW_NONE:
                return VOID
            k += 1
        if e.op == "store":
            return True
        return VOID

    def ev_meta_value(self, e: hir.HMetaValue) -> object:
        return e.value

    def ev_quote(self, e: hir.HQuote) -> object:
        """``quote { ... }``: the template's tokens, with the splices'
        values inserted (decisions D-172, D-174)."""
        out: list = []
        if not self.emit_parts(e.parts, out, e.span):
            return VOID
        return MC.tokens_of(out, e.span)

    def emit_parts(self, parts: list, out: list, span: Span) -> bool:
        self.charge(len(parts), span)
        for p in parts:
            if isinstance(p, hir.HQuoteTok):
                out.append(p.tok)
            elif isinstance(p, hir.HQuoteGroup):
                inner: list = []
                if not self.emit_parts(p.parts, inner, span):
                    return False
                o = p.open_tok
                c = p.close_tok
                assert isinstance(o, Token) and isinstance(c, Token)
                out.append(MC.MGroup(p.delim, MC.tokens_of(inner, o.span), o, c, o.span, c.span, o.nl_before))
            elif isinstance(p, hir.HQuoteSplice):
                v = self.eval(p.expr)
                if self.flow != FLOW_NONE:
                    return False
                self.splice_into(out, v, p)
            elif isinstance(p, hir.HQuoteRepeat):
                if not self.emit_repeat(p, out, span):
                    return False
            if self.flow != FLOW_NONE:
                return False
        return True

    def splice_into(self, out: list, v: object, p: hir.HQuoteSplice) -> None:
        """Insert a spliced value: a ``Tokens`` value's trees, a token or
        group as it is, an ``Ast(K)`` as one invisible group of its tokens
        that the parser reads as one ``K`` (D-174).  The first inserted tree
        starts a line exactly when the ``$`` did."""
        first = len(out)
        if p.kind == "tokens":
            assert isinstance(v, MC.MTokens)
            self.charge(v.length, p.span)
            k = 0
            while k < v.length:
                out.append(v.tree(k))
                k += 1
        elif p.kind == "tree":
            assert isinstance(v, VEnum)
            out.append(v.payload)
        elif p.kind == "ast":
            assert isinstance(v, MC.MAst)
            out.append(MC.with_nl(MC.ast_group(v, p.span), p.nl_before))
            return
        else:
            out.append(v)
        if len(out) > first:
            out[first] = MC.with_nl(out[first], p.nl_before)

    def emit_repeat(self, p: hir.HQuoteRepeat, out: list, span: Span) -> bool:
        """``$( ... )*``: once per element of the driving slices, which must
        have one length (M004 at the ``$(`` otherwise); each iteration
        counts one backward branch of the quota (D-177)."""
        seqs: list[VSlice] = []
        k = 0
        while k < len(p.drivers):
            d = p.drivers[k]
            v = self.eval(d)
            if self.flow != FLOW_NONE:
                return False
            if isinstance(v, VAgg):
                holder = self.new_object(d.ty, v, "the repeated array", p.open_span)
                if holder is None:
                    return False
                seqs.append(VSlice(holder, (), 0, len(v.elems)))
            else:
                seqs.append(self.slice_of(v))
            k += 1
        n = seqs[0].length
        k = 1
        while k < len(seqs):
            if seqs[k].length != n:
                a = p.elems[0].name
                b = p.elems[k].name
                self.fail("M004", "the slices of this repetition have different lengths", p.open_span,
                          "repeats over all of them at once",
                          notes=[f"`{a}` has {n} element{'' if n == 1 else 's'}, `{b}` has {seqs[k].length}"],
                          help="every comptime slice a `$( ... )*` names is iterated in step; give them one length, "
                               "or repeat over one of them (decisions D-172)")
                return False
            k += 1
        if n == 0:
            return True
        # One object per element local, rebound to the next element each
        # iteration (what an iteration makes dies at its end).
        frame = self.frame
        objs: list[MemObject] = []
        k = 0
        while k < len(seqs):
            if not self.check_alive(seqs[k].obj, p.open_span):
                return False
            if not self.bind(p.elems[k], VOID, p.open_span):
                return False
            objs.append(frame.locals[p.elems[k]])
            k += 1
        base_o = len(frame.objects)
        base_d = len(frame.defers)
        i = 0
        while i < n:
            k = 0
            while k < len(seqs):
                sl = seqs[k]
                val = self.read(sl.obj, sl.path + (sl.start + i,), p.open_span)
                if self.flow != FLOW_NONE:
                    return False
                objs[k].value = val
                k += 1
            ok = self.emit_parts(p.parts, out, span)
            self.leave(base_o, base_d)
            if not ok or self.flow != FLOW_NONE:
                return False
            i += 1
            if not self.tick(p.close_span):
                return False
        return True

    def ev_meta(self, e: hir.HMeta) -> object:
        vals: list = []
        for a in e.args:
            v = self.eval(a)
            if self.flow != FLOW_NONE:
                return VOID
            vals.append(v)
        f = self.meta_table.get(e.op)
        if f is None:
            return self.fail("C008", f"`{e.op}` cannot be evaluated at compile time", e.span, "unknown operation")
        return f(self, e, vals)

    def meta_tokens_len(self, e: hir.HMeta, vals: list) -> object:
        t = vals[0]
        assert isinstance(t, MC.MTokens)
        return t.length

    def tree_value(self, tt: T.Type, tree: object) -> VEnum:
        """A ``TokenTree`` value: variant ``Token`` or ``Group``."""
        if isinstance(tree, MC.MTok):
            return VEnum(tt, 0, tree)
        return VEnum(tt, 1, tree)

    def meta_tokens_get(self, e: hir.HMeta, vals: list) -> object:
        t = vals[0]
        i = vals[1]
        assert isinstance(t, MC.MTokens) and isinstance(i, int) and isinstance(e.ty, T.EnumType)
        if 0 <= i < t.length:
            return VEnum(e.ty, T.SOME_VARIANT, self.tree_value(e.ty.args[0], t.tree(i)))
        return VEnum(e.ty, T.NONE_VARIANT, None)

    def meta_tokens_slice(self, e: hir.HMeta, vals: list) -> object:
        t = vals[0]
        a = vals[1]
        b = vals[2]
        assert isinstance(t, MC.MTokens) and isinstance(a, int) and isinstance(b, int)
        if 0 <= a <= b <= t.length:
            return VEnum(e.ty, T.SOME_VARIANT, t.sliced(a, b, e.span))
        return VEnum(e.ty, T.NONE_VARIANT, None)

    def meta_tokens_concat(self, e: hir.HMeta, vals: list) -> object:
        a = vals[0]
        b = vals[1]
        assert isinstance(a, MC.MTokens) and isinstance(b, MC.MTokens)
        if not self.charge(MC.concat_cost(a, b), e.span):
            return VOID
        r = MC.concat(a, b)
        if r.length == 0:
            return MC.tokens_of([], e.span)
        return r

    def meta_tokens_push(self, e: hir.HMeta, vals: list) -> object:
        r = vals[0]
        tree = vals[1]
        assert isinstance(r, VRef) and isinstance(tree, VEnum)
        if not self.check_alive(r.obj, e.span):
            return VOID
        cur = self.read(r.obj, r.path, e.span)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(cur, MC.MTokens)
        self.write(r.obj, r.path, cur.appended(tree.payload), e.span)
        return VOID

    def meta_tokens_span(self, e: hir.HMeta, vals: list) -> object:
        t = vals[0]
        assert isinstance(t, MC.MTokens)
        return MC.tokens_span(t, e.span)

    def charge_walk(self, v: object, span: Span) -> bool:
        """Charge walking every token of the code value ``v`` before it is
        walked (``TOKEN_CELLS`` each); False after C002 (decisions D-179)."""
        return self.charge(MC.value_size(v) * TOKEN_CELLS, span)

    def meta_tokens_parse(self, e: hir.HMeta, vals: list) -> object:
        t = vals[0]
        assert isinstance(t, MC.MTokens) and isinstance(e.ty, T.EnumType)
        if not self.charge_walk(t, e.span):
            return VOID
        res = MC.parse_tokens(t, e.kind, e.span)
        if isinstance(res, MC.MAst):
            return VEnum(e.ty, T.OK_VARIANT, res)
        pe = e.ty.args[1]
        assert isinstance(res, MC.ParseFailure)
        return VEnum(e.ty, T.ERR_VARIANT, VAgg(pe, [res.span, self.bytes_value(res.message.encode("utf-8"))]))

    def meta_to_text(self, e: hir.HMeta, vals: list) -> object:
        v = vals[0]
        if not self.charge_walk(v, e.span):
            return VOID
        text = ""
        if isinstance(v, MC.MTokens):
            text = MC.to_text(v)
        elif isinstance(v, MC.MAst):
            text = MC.to_text(v.to_tokens())
        else:
            text = MC.tree_text(v)
        if not self.charge(len(text), e.span):
            return VOID
        return self.bytes_value(text.encode("utf-8"))

    def meta_token_member(self, e: hir.HMeta, vals: list) -> object:
        m = vals[0]
        assert isinstance(m, MC.MTok)
        tok = m.tok
        if e.op == "token.kind":
            return VEnum(e.ty, MC.name_index(MC.TOKEN_KIND_NAMES, MC.LEXER_KINDS.get(tok.kind, "Punct")), None)
        if e.op == "token.text":
            return self.bytes_value(tok.text.encode("utf-8"))
        if e.op == "token.span":
            return tok.span
        return tok.escaped

    def meta_group_member(self, e: hir.HMeta, vals: list) -> object:
        g = vals[0]
        assert isinstance(g, MC.MGroup)
        if e.op == "group.delim":
            return VEnum(e.ty, MC.name_index(MC.DELIM_NAMES, g.delim), None)
        if e.op == "group.tokens":
            return g.tokens
        return MC.group_span(g)

    def meta_span_member(self, e: hir.HMeta, vals: list) -> object:
        sp = vals[0]
        assert isinstance(sp, Span)
        if e.op == "span.line":
            return sp.line
        if e.op == "span.col":
            return sp.col
        return self.bytes_value(MC.file_name(sp.file).encode("utf-8", errors="replace"))

    def meta_ast_member(self, e: hir.HMeta, vals: list) -> object:
        a = vals[0]
        assert isinstance(a, MC.MAst)
        op = e.op
        if op == "ast.kind_of":
            return VEnum(e.ty, MC.name_index(MC.NODE_KIND_NAMES, MC.node_kind_name(a.node)), None)
        if op == "ast.span":
            sp = a.span()
            if sp is None:
                return e.span
            return sp
        if op == "ast.children":
            assert isinstance(e.ty, T.SliceType)
            ac = e.ty.elem
            kids = MC.children(a)
            if not self.charge(len(kids) * TOKEN_CELLS, e.span):
                return VOID
            values: list = []
            for c in kids:
                values.append(VEnum(ac, MC.name_index(T.AST_KIND_NAMES, c.kind), c))
            return self.static_slice(ac, values)
        if op == "ast.to_tokens":
            return a.to_tokens()
        assert isinstance(e.ty, T.EnumType)
        if op == "ast.as_ident" or op == "ast.as_lit":
            tok = MC.as_ident(a) if op == "ast.as_ident" else MC.as_lit(a)
            if tok is None:
                return VEnum(e.ty, T.NONE_VARIANT, None)
            return VEnum(e.ty, T.SOME_VARIANT, tok)
        node_ty = e.ty.args[0]
        assert isinstance(node_ty, T.StructType)
        if op == "ast.as_call":
            c = MC.as_call(a)
            if c is None:
                return VEnum(e.ty, T.NONE_VARIANT, None)
            args_ty = node_ty.fields[1].ty
            assert isinstance(args_ty, T.SliceType)
            return VEnum(e.ty, T.SOME_VARIANT, VAgg(node_ty, [c[0], self.static_slice(args_ty.elem, c[1])]))
        if op == "ast.as_binary":
            b = MC.as_binary(a)
            if b is None:
                return VEnum(e.ty, T.NONE_VARIANT, None)
            return VEnum(e.ty, T.SOME_VARIANT, VAgg(node_ty, [b[0], b[1], b[2]]))
        fl = MC.as_field(a)
        if fl is None:
            return VEnum(e.ty, T.NONE_VARIANT, None)
        return VEnum(e.ty, T.SOME_VARIANT, VAgg(node_ty, [fl[0], fl[1]]))

    def meta_lit(self, e: hir.HMeta, vals: list) -> object:
        """``std.meta.lit(v)`` (decisions D-173): one literal token, a
        negative number the group ``( - x )``; M004 for a value that has no
        literal."""
        v = vals[0]
        ty = e.args[0].ty
        tree: object = None
        why = ""
        if isinstance(ty, T.BoolType):
            tree = MC.lit_bool(bool(v), e.span, e.ctx)
        elif isinstance(ty, T.IntType) or isinstance(ty, T.ComptimeIntType) or isinstance(ty, T.RangeType):
            assert isinstance(v, int)
            suffix: str | None = None
            if isinstance(ty, T.IntType):
                suffix = ty.name
            elif isinstance(ty, T.RangeType):
                suffix = ty.base.name
            tree = MC.lit_int(v, suffix, e.span, e.ctx)
        elif isinstance(ty, T.FloatType) or isinstance(ty, T.ComptimeFloatType):
            assert isinstance(v, float)
            bits = 64
            fsuffix: str | None = None
            if isinstance(ty, T.FloatType):
                bits = ty.bits
                fsuffix = ty.name
            tree = MC.lit_float(v, bits, fsuffix, e.span, e.ctx)
            if tree is None:
                why = f"the float {v!r} has no literal (it is not finite)"
        else:
            data: bytes | None = None
            if isinstance(v, VSlice):
                data = slice_bytes(v)
            elif isinstance(v, VRef):
                data = slice_bytes(self.slice_of(v))
            if data is not None:
                tree = MC.lit_str(data, e.span, e.ctx)
                if tree is None:
                    why = "the bytes are not valid UTF-8, so they have no string literal"
            else:
                why = f"a value of type `{ty}` has no literal"
        if tree is None:
            return self.fail("M004", f"`std.meta.lit` cannot make a literal: {why}", e.span, "no literal for this value",
                             help="`std.meta.lit(v)` makes one literal token from an integer, a finite float, a "
                                  "`bool` or a UTF-8 `[]u8` (decisions D-173)")
        return MC.tokens_of([tree], e.span)

    def ident_name(self, e: hir.HMeta, v: object, what: str) -> str | None:
        """The identifier text ``std.meta.ident`` / ``gensym`` takes (M004
        for bytes that are no identifier)."""
        data: bytes | None = None
        if isinstance(v, VSlice):
            data = slice_bytes(v)
        elif isinstance(v, VRef):
            data = slice_bytes(self.slice_of(v))
        text = ""
        if data is not None:
            text = data.decode("utf-8", "replace")
        ok = len(text) > 0 and text not in LX.KEYWORDS and LX.is_ident_start(text[0])
        for c in text:
            if not LX.is_ident_char(c):
                ok = False
        if not ok:
            self.fail("M004", f"`std.meta.{what}` needs an identifier, not `{text}`", e.span, "not an identifier",
                      help="an identifier is `[A-Za-z_][A-Za-z0-9_]*` and no keyword (spec 2, decisions D-185)")
            return None
        return text

    def meta_ident(self, e: hir.HMeta, vals: list) -> object:
        """``std.meta.ident("name")`` (spec 6.4 "Hygiene", decisions D-185):
        an identifier with the hygiene context of the call being expanded --
        deliberate capture of (and by) the caller's names."""
        text = self.ident_name(e, vals[0], "ident")
        if text is None:
            return VOID
        ctx = self.host.ident_ctx()
        tok = Token(kind="ident", text=text, span=e.span, value=None, nl_before=False)
        return MC.MTok(tok, ctx)

    def meta_gensym(self, e: hir.HMeta, vals: list) -> object:
        """``std.meta.gensym("tmp")`` (decisions D-185): an identifier
        ``tmp`` with a fresh hygiene context of its own, numbered in
        expansion order."""
        text = self.ident_name(e, vals[0], "gensym")
        if text is None:
            return VOID
        ctx = self.host.gensym_ctx(text, e.span)
        tok = Token(kind="ident", text=text, span=e.span, value=None, nl_before=False)
        return MC.MTok(tok, ctx)

    def parsed_expr(self, t: MC.MTokens, e: hir.HMeta) -> object:
        """``t`` parsed as an `Expr` (built well formed by the caller)."""
        if not self.charge_walk(t, e.span):
            return VOID
        res = MC.parse_tokens(t, "Expr", e.span)
        if isinstance(res, MC.MAst):
            return res
        assert isinstance(res, MC.ParseFailure)
        return self.fail("M004", f"the code built here does not parse: {res.message}", e.span, "built here")

    def meta_ast_lit(self, e: hir.HMeta, vals: list) -> object:
        """``std.meta.ast.lit(v)``: ``std.meta.lit(v)`` as an `Ast(.Expr)`."""
        t = self.meta_lit(e, vals)
        if self.flow != FLOW_NONE:
            return VOID
        assert isinstance(t, MC.MTokens)
        return self.parsed_expr(t, e)

    def meta_ast_binary(self, e: hir.HMeta, vals: list) -> object:
        """``std.meta.ast.binary(op, l, r)`` (decisions D-176): ``l op r``
        for a binary operator of spec 2's table (M004 at the call for any
        other text)."""
        op = vals[0]
        l = vals[1]
        r = vals[2]
        data: bytes | None = None
        if isinstance(op, VSlice):
            data = slice_bytes(op)
        elif isinstance(op, VRef):
            data = slice_bytes(self.slice_of(op))
        text = ""
        if data is not None:
            text = data.decode("utf-8", errors="replace")
        if text not in MC.BINARY_OPS:
            return self.fail("M004", f"`{MC.escape_str(data or b'') or '?'}` is not a binary operator", e.span,
                             "expected a binary operator",
                             help="the binary operators are " + " ".join("`" + o + "`" for o in MC.BINARY_OPS)
                                  + " (spec 2; decisions D-176)")
        assert isinstance(l, MC.MAst) and isinstance(r, MC.MAst)
        kind = "punct"
        if text == "and" or text == "or":
            kind = "kw"
        tok = MC.lit_token(kind, text, None, e.span, e.ctx)
        trees: list = [MC.ast_group(l, e.span), tok, MC.ast_group(r, e.span)]
        return self.parsed_expr(MC.tokens_of(trees, e.span), e)

    def meta_ast_field(self, e: hir.HMeta, vals: list) -> object:
        """``std.meta.ast.field(base, name)`` (decisions D-176, D-179):
        ``base.name`` for a name token that is an identifier or a plain
        decimal tuple index; M004 at the call for any other token."""
        base = vals[0]
        name = vals[1]
        assert isinstance(base, MC.MAst) and isinstance(name, MC.MTok)
        tok = name.tok
        plain_index = tok.kind == "int" and len(tok.text) > 0
        for ch in tok.text:
            if ch < "0" or ch > "9":
                plain_index = False
        if tok.kind != "ident" and not plain_index:
            return self.fail("M004", f"`{tok.text}` is not a field name", e.span,
                             "expected an identifier or a tuple index",
                             help="`std.meta.ast.field(base, name)` takes an identifier token (`quote { name }`) or a "
                                  "decimal tuple index such as `0` (decisions D-176, D-179)")
        dot = MC.lit_token("punct", ".", None, e.span, e.ctx)
        trees: list = [MC.ast_group(base, e.span), dot, MC.with_nl(name, False)]
        return self.parsed_expr(MC.tokens_of(trees, e.span), e)

    def for_tokens(self, e: hir.HFor, it: MC.MTokens) -> object:
        """``for t in toks`` (phase 4e, D-173): one ``TokenTree`` per
        iteration of the value ``toks`` had when the loop started; every
        iteration counts one backward branch (D-177)."""
        frame = self.frame
        base_o = len(frame.objects)
        base_d = len(frame.defers)
        k = 0
        while k < it.length:
            if e.index_pat is not None:
                self.bind_value(e.index_pat, k, e.kw_span)
            if self.flow == FLOW_NONE:
                self.bind_value(e.pattern, self.tree_value(e.elem, it.tree(k)), e.kw_span)
            if self.flow == FLOW_NONE:
                self.ev_block(e.body)
            self.leave(base_o, base_d)
            if self.flow != FLOW_NONE:
                r = self.loop_flow(e)
                if r == 1:
                    break
                if r == 2:
                    return VOID
            k += 1
            if not self.tick(e.kw_span):
                return VOID
        self.flow_value = VOID
        return VOID

    def ev_break(self, e: hir.HBreak) -> object:
        v: object = VOID
        if e.value is not None:
            v = self.eval(e.value)
            if self.flow != FLOW_NONE:
                return VOID
        self.flow = FLOW_BREAK
        self.flow_target = e.target
        self.flow_value = v
        return VOID

    def ev_continue(self, e: hir.HContinue) -> object:
        self.flow = FLOW_CONTINUE
        self.flow_target = e.target
        return VOID

    def ev_return(self, e: hir.HReturn) -> object:
        v: object = VOID
        if e.value is not None:
            v = self.eval(e.value)
            if self.flow != FLOW_NONE:
                return VOID
        self.flow = FLOW_RETURN
        self.flow_value = v
        self.flow_error = e.error_exit  # runs the pending `errdefer`s (D-290)
        return VOID

    # -- the comptime allocator and @set_eval_quota (decisions D-138, D-141) ---

    def ev_builtin(self, e: hir.HComptimeBuiltin) -> object:
        args: list = []
        for a in e.args:
            v = self.eval(a)
            if self.flow != FLOW_NONE:
                return VOID
            args.append(v)
        name = e.name
        if name == "compile_error":
            if len(args) == 0:
                return self.abort()  # reported by sema (C011): its code is never evaluated (D-157)
            # In a comptime-only function that is no instance, C011 is
            # reported when the evaluation reaches it (decisions D-179).
            m = args[0]
            data: bytes | None = None
            if isinstance(m, VSlice):
                data = slice_bytes(m)
            elif isinstance(m, VRef):
                data = slice_bytes(self.slice_of(m))
            msg = "?"
            if data is not None:
                msg = data.decode("utf-8", "replace")
            return self.fail("C011", msg, e.span, "`@compile_error` evaluated here")
        if name == "compile_error_at":
            # Phase 4f (spec 6.4 "Errors from macros", decisions D-188): C011
            # at the span comptime code computed.
            at = args[0]
            m2 = args[1]
            data2: bytes | None = None
            if isinstance(m2, VSlice):
                data2 = slice_bytes(m2)
            elif isinstance(m2, VRef):
                data2 = slice_bytes(self.slice_of(m2))
            msg2 = "?"
            if data2 is not None:
                msg2 = data2.decode("utf-8", "replace")
            where = e.span
            if isinstance(at, Span):
                where = at
            return self.fail("C011", msg2, where, "reported here by `@compile_error_at`",
                             secondary=[Label(e.span, "`@compile_error_at` called here")])
        if name == "set_eval_quota":
            n = args[0]
            assert isinstance(n, int)
            if n < 0 or n > T.U64.max:
                return self.fail("T004", f"the eval quota {n} is outside [0, {T.U64.max}]", e.args[0].span,
                                 "out of range")
            if n > self.quota:
                self.quota = n
            return VOID
        if name == "comptime_alloc":
            assert e.type_arg is not None
            n = args[0]
            assert isinstance(n, int)
            return self.alloc(e.type_arg, n, e.span)
        if name == "comptime_free":
            p = args[0]
            assert isinstance(p, VPtr)
            self.free(p, e.span)
            return VOID
        if name == "comptime_slice":
            p = args[0]
            n = args[1]
            assert isinstance(p, VPtr) and isinstance(n, int)
            return self.heap_slice(p, n, e.span)
        if name == "assert_free":
            # `comptime assert_free(T)` (decisions D-149): checked when it
            # is evaluated, so an untaken branch checks nothing; C010 at
            # the instantiating call's type argument (``e.at``).
            t = args[0]
            assert isinstance(t, VType)
            if T.is_linear(t.ty):
                at = e.at
                if at is None:
                    at = e.span
                written = "T"
                if len(e.args) == 1 and e.args[0].span is not None:
                    a_span = e.args[0].span
                    written = a_span.file.text[a_span.start:a_span.end]
                return self.fail("C010", f"type argument must be free: `{t.ty}` is linear", at, "a linear type",
                                 secondary=[Label(e.span, "required free by this `assert_free`")],
                                 help=f"this generic copies or drops its `{written}` values, so it accepts only "
                                      "free types; pass a free type, or consume the values explicitly (decisions "
                                      "D-149)", site_label=False)
            return VOID
        return self.fail("C008", f"`@{name}` cannot be evaluated at compile time", e.span, "not evaluable")

    def alloc(self, elem: T.Type, n: int, span: Span | None) -> object:
        """``@comptime_alloc(T, n)``: a heap object of ``n`` uninitialized
        cells (each counts at least one toward the bound, also of a
        zero-sized ``T``)."""
        elem_cells = max(1, self.cells_of(elem))
        cells = n * elem_cells
        if not self.reserve(cells, span):
            return VOID
        obj = self.memory.alloc(elem, n, elem_cells)
        if obj is None:
            return self.safety(f"`@comptime_alloc` of {n} cells", span, "invalid size")
        return VPtr(obj, (), 0, False)

    def free(self, p: VPtr, span: Span | None) -> None:
        obj = p.obj
        if obj is None or obj.kind != "heap" or len(p.path) != 0 or p.index != 0:
            self.safety("`@comptime_free` needs a pointer returned by `@comptime_alloc`", span, "not an allocation")
            return
        if self.memory.free(obj) != "":
            self.safety(self.dead_message(obj), span, "freed twice")

    def heap_slice(self, p: VPtr, n: int, span: Span | None) -> object:
        """``@comptime_slice(p, n)``: a ``[]T`` over ``n`` written cells."""
        obj = p.obj
        if obj is None:
            return self.safety("`@comptime_slice` of a null pointer", span, "null pointer")
        if not obj.alive:
            return self.safety(self.dead_message(obj), span, "dangling pointer")
        if obj.kind != "heap":
            return self.safety(f"`@comptime_slice` needs a pointer into a `@comptime_alloc` block, not into "
                               f"{obj.name}", span, "not a comptime allocation",
                               help="a slice of a local or of static data is `xs[a..b]` or `&xs`; "
                                    "`@comptime_slice` only reaches the cells of a `@comptime_alloc` block "
                                    "(decisions D-138)")
        target = self.peek(obj, p.path, span)
        if self.flow != FLOW_NONE:
            return VOID
        size = 1
        if not p.single:
            size = 0
            if isinstance(target, VAgg):
                size = len(target.elems)
        if n < 0 or p.index < 0 or p.index + n > size:
            return self.safety(f"`@comptime_slice` of {n} element{'' if n == 1 else 's'} from element {p.index} "
                               f"leaves {obj.name}, which has {size}", span, "out of its object")
        if p.single:
            return VSlice(obj, p.path, 0, n)
        assert isinstance(target, VAgg)
        k = p.index
        while k < p.index + n:
            if target.elems[k] is None:
                return self.safety(f"`@comptime_slice` covers the uninitialized element {k} of {obj.name}", span,
                                   "uninitialized", help="write every cell before making a slice of it "
                                                         "(decisions D-138)")
            k += 1
        return VSlice(obj, p.path, p.index, n)


# ---------------------------------------------------------------------------
# Bytes of plain data (`@bit_cast`, static data)


# The interpreter's dispatch tables (``Evaluator.expr_table`` and friends):
# from HIR class, `hir.HMeta` operation and binary operator to the method
# that evaluates it, called as ``f(self, ...)``.

EXPR_TABLE: dict = {
    hir.HIntLit: Evaluator.ev_int_lit,
    hir.HFloatLit: Evaluator.ev_float_lit,
    hir.HBoolLit: Evaluator.ev_bool_lit,
    hir.HNullLit: Evaluator.ev_null_lit,
    hir.HStrLit: Evaluator.ev_str_lit,
    hir.HVoidLit: Evaluator.ev_void_lit,
    hir.HLocalRef: Evaluator.ev_local_ref,
    hir.HFnRef: Evaluator.ev_fn_ref,
    hir.HExternRef: Evaluator.ev_extern_ref,
    hir.HField: Evaluator.ev_field,
    hir.HIndex: Evaluator.ev_index,
    hir.HDeref: Evaluator.ev_deref,
    hir.HAddrOf: Evaluator.ev_addr_of,
    hir.HRawAddr: Evaluator.ev_raw_addr,
    hir.HMakeSlice: Evaluator.ev_make_slice,
    hir.HSubslice: Evaluator.ev_subslice,
    hir.HTupleLit: Evaluator.ev_tuple_lit,
    hir.HArrayLit: Evaluator.ev_array_lit,
    hir.HArrayRepeat: Evaluator.ev_array_repeat,
    hir.HBitCast: Evaluator.ev_bit_cast,
    hir.HMakeEnum: Evaluator.ev_make_enum,
    hir.HErrWiden: Evaluator.ev_err_widen,
    hir.HErrorName: Evaluator.ev_error_name,
    hir.HMatch: Evaluator.ev_match,
    hir.HIndexGet: Evaluator.ev_index_get,
    hir.HSliceGet: Evaluator.ev_slice_get,
    hir.HIntConvert: Evaluator.ev_int_convert,
    hir.HNumConvert: Evaluator.ev_num_convert,
    hir.HCheckedArith: Evaluator.ev_checked_arith,
    hir.HIntOp: Evaluator.ev_int_op,
    hir.HCall: Evaluator.ev_call,
    hir.HCallIndirect: Evaluator.ev_call_indirect,
    hir.HBinary: Evaluator.ev_binary,
    hir.HUnary: Evaluator.ev_unary,
    hir.HCast: Evaluator.ev_cast,
    hir.HCoerce: Evaluator.ev_coerce,
    hir.HStructLit: Evaluator.ev_struct_lit,
    hir.HBlock: Evaluator.ev_block,
    hir.HIf: Evaluator.ev_if,
    hir.HLoop: Evaluator.ev_loop,
    hir.HWhile: Evaluator.ev_while,
    hir.HFor: Evaluator.ev_for,
    hir.HBreak: Evaluator.ev_break,
    hir.HContinue: Evaluator.ev_continue,
    hir.HReturn: Evaluator.ev_return,
    hir.HStatic: Evaluator.ev_static,
    hir.HComptimeBuiltin: Evaluator.ev_builtin,
    hir.HTypeValue: Evaluator.ev_type_value,
    hir.HTypeExpr: Evaluator.ev_type_expr,
    hir.HTypeOp: Evaluator.ev_type_op,
    hir.HDynCall: Evaluator.ev_dyn_call,
    hir.HOpaque: Evaluator.ev_opaque,
    hir.HMakeView: Evaluator.ev_view,
    hir.HMakeLinearDyn: Evaluator.ev_view,
    hir.HLinearDynView: Evaluator.ev_view,
    hir.HCallView: Evaluator.ev_view,
    hir.HViewConst: Evaluator.ev_view,
    hir.HUpcast: Evaluator.ev_view,
    hir.HReflect: Evaluator.ev_reflect,
    hir.HUnrolled: Evaluator.ev_unrolled,
    hir.HQuote: Evaluator.ev_quote,
    hir.HMeta: Evaluator.ev_meta,
    hir.HMetaValue: Evaluator.ev_meta_value,
    hir.HIntrinsicCall: Evaluator.ev_intrinsic_call,
    hir.HVectorOp: Evaluator.ev_vector_op,
}

META_TABLE: dict = {
    "tokens.len": Evaluator.meta_tokens_len, "tokens.get": Evaluator.meta_tokens_get,
    "tokens.slice": Evaluator.meta_tokens_slice, "tokens.concat": Evaluator.meta_tokens_concat,
    "tokens.push": Evaluator.meta_tokens_push, "tokens.span": Evaluator.meta_tokens_span,
    "tokens.parse": Evaluator.meta_tokens_parse, "tokens.to_text": Evaluator.meta_to_text,
    "token.to_text": Evaluator.meta_to_text, "group.to_text": Evaluator.meta_to_text, "ast.to_text": Evaluator.meta_to_text,
    "token.kind": Evaluator.meta_token_member, "token.text": Evaluator.meta_token_member,
    "token.span": Evaluator.meta_token_member, "token.escaped": Evaluator.meta_token_member,
    "group.delim": Evaluator.meta_group_member, "group.tokens": Evaluator.meta_group_member,
    "group.span": Evaluator.meta_group_member, "span.line": Evaluator.meta_span_member,
    "span.col": Evaluator.meta_span_member, "span.file": Evaluator.meta_span_member,
    "ast.kind_of": Evaluator.meta_ast_member, "ast.children": Evaluator.meta_ast_member,
    "ast.span": Evaluator.meta_ast_member, "ast.as_ident": Evaluator.meta_ast_member,
    "ast.as_lit": Evaluator.meta_ast_member, "ast.as_call": Evaluator.meta_ast_member,
    "ast.as_binary": Evaluator.meta_ast_member, "ast.as_field": Evaluator.meta_ast_member,
    "ast.to_tokens": Evaluator.meta_ast_member, "meta.lit": Evaluator.meta_lit,
    "meta.ast.lit": Evaluator.meta_ast_lit, "meta.ast.binary": Evaluator.meta_ast_binary,
    "meta.ast.field": Evaluator.meta_ast_field, "meta.ident": Evaluator.meta_ident, "meta.gensym": Evaluator.meta_gensym,
}

BINOP_TABLE: dict = {
    "add": Evaluator.op_arith, "sub": Evaluator.op_arith, "mul": Evaluator.op_arith,
    "add_wrap": Evaluator.op_wrap, "sub_wrap": Evaluator.op_wrap, "mul_wrap": Evaluator.op_wrap,
    "div": Evaluator.op_div, "rem": Evaluator.op_div, "shl": Evaluator.op_shift, "shr": Evaluator.op_shift,
    "and": Evaluator.op_bits, "or": Evaluator.op_bits, "xor": Evaluator.op_bits,
    "eq": Evaluator.op_eq, "ne": Evaluator.op_eq, "lt": Evaluator.op_lt, "le": Evaluator.op_le, "gt": Evaluator.op_gt,
    "ge": Evaluator.op_ge, "fadd": Evaluator.op_float, "fsub": Evaluator.op_float, "fmul": Evaluator.op_float,
    "fdiv": Evaluator.op_float, "ptr_add": Evaluator.op_ptr, "ptr_sub": Evaluator.op_ptr,
}


def contains_ptr(ty: T.Type) -> bool:
    if isinstance(ty, (T.RawPtrType, T.RefType, T.SliceType, T.FnType)):
        return True
    if isinstance(ty, T.ArrayType):
        return contains_ptr(ty.elem)
    return False


def value_bytes(v: object, ty: T.Type) -> bytes:
    """The little-endian bytes of a plain-data value (integers, floats,
    arrays of them; decisions D-061)."""
    if isinstance(ty, T.RangeType):
        ty = ty.base
    if isinstance(ty, T.IntType):
        size = T.size_of(ty)
        assert isinstance(v, int)
        return (v & ((1 << (size * 8)) - 1)).to_bytes(size, "little")
    if isinstance(ty, T.FloatType):
        assert isinstance(v, float)
        if ty.bits == 32:
            return f32_bits(v).to_bytes(4, "little")
        return struct.pack("<d", v)
    if isinstance(ty, T.BoolType):
        return bytes([1 if v else 0])
    if isinstance(ty, T.ArrayType):
        assert isinstance(v, VAgg)
        out = bytearray()
        for x in v.elems:
            out.extend(value_bytes(x, ty.elem))
        return bytes(out)
    if isinstance(ty, T.VectorType):
        assert isinstance(v, VVector)
        if ty.is_mask():
            # Bit-packed (spec 3.6): lane k is bit k.
            return SF.to_bits(list(v.lanes)).to_bytes(T.size_of(ty), "little")
        out2 = bytearray()
        for x in v.lanes:
            out2.extend(value_bytes(x, ty.elem))
        return bytes(out2)
    return b""


def bytes_value(data: bytes, offset: int, ty: T.Type) -> object:
    """The plain-data value of ``ty`` stored at ``offset`` in ``data``."""
    if isinstance(ty, T.RangeType):
        ty = ty.base
    if isinstance(ty, T.IntType):
        size = T.size_of(ty)
        raw = int.from_bytes(data[offset:offset + size], "little")
        return wrap_int(raw, ty)
    if isinstance(ty, T.FloatType):
        if ty.bits == 32:
            return f32_from_bits(int.from_bytes(data[offset:offset + 4], "little"))
        return struct.unpack("<d", data[offset:offset + 8])[0]
    if isinstance(ty, T.BoolType):
        return data[offset] != 0
    if isinstance(ty, T.ArrayType):
        size = T.size_of(ty.elem)
        elems: list = []
        k = 0
        while k < ty.length:
            elems.append(bytes_value(data, offset + k * size, ty.elem))
            k += 1
        return VAgg(ty, elems)
    if isinstance(ty, T.VectorType):
        lanes: list = []
        if ty.is_mask():
            bits = int.from_bytes(data[offset:offset + T.size_of(ty)], "little")
            k2 = 0
            while k2 < ty.lanes:
                lanes.append(((bits >> k2) & 1) == 1)
                k2 += 1
            return VVector(ty, tuple(lanes))
        esize = T.lane_bits(ty) // 8
        k3 = 0
        while k3 < ty.lanes:
            lanes.append(bytes_value(data, offset + k3 * esize, ty.elem))
            k3 += 1
        return VVector(ty, tuple(lanes))
    return VOID


# ---------------------------------------------------------------------------
# Freezing: values that leave a top-level evaluation (decisions D-140)


class Freezer:
    """Makes a value independent of the evaluation that computed it: every
    shared reference or slice into comptime memory that is still alive (the
    evaluation's top-level frame, the heap, a string literal's bytes)
    becomes a read-only ``static`` object (string literals stay
    themselves), sharing what was shared; a ``&mut``, a non-null raw
    pointer or a reference to a dead frame object is C009 (it cannot be
    used at run time, and a constant is immutable; decisions D-140,
    D-144).  ``site`` / ``label``: the
    evaluation site, labelled in every error."""

    def __init__(self, diags: Diagnostics, site: Span, site_label: str):
        self.diags = diags
        self.site = site
        self.site_label = site_label
        self.failed = False
        # (id(object), path, start, length) -> its static copy: lookups only.
        self.memo: dict[tuple, MemObject] = {}

    def error(self, message: str, label: str, help: str) -> None:
        if self.failed:
            return
        self.failed = True
        self.diags.error("C009", message, self.site, label=label, help=help)

    def run(self, v: object, ty: T.Type) -> object:
        """``freeze(v, ty)`` with the interpreter's recursion budget (a
        frozen value is as deep as the data the evaluation built)."""
        old_limit = sys.getrecursionlimit()
        if old_limit < PYTHON_RECURSION:
            sys.setrecursionlimit(PYTHON_RECURSION)
        try:
            return self.freeze(v, ty)
        finally:
            if old_limit < PYTHON_RECURSION:
                sys.setrecursionlimit(old_limit)

    def freeze(self, v: object, ty: T.Type) -> object:
        if self.failed:
            return VOID
        if isinstance(v, VAgg):
            out: list = []
            i = 0
            while i < len(v.elems):
                out.append(self.freeze(v.elems[i], elem_type(ty, i)))
                i += 1
            return VAgg(v.ty, out)
        if isinstance(v, VEnum):
            payload: object = None
            if v.payload is not None:
                pt = T.variant_payload(v.ty, v.variant)
                if pt is None:
                    pt = T.VOID
                payload = self.freeze(v.payload, pt)
            return VEnum(v.ty, v.variant, payload)
        if isinstance(v, VRef):
            if v.mut:
                self.error("a `&mut` reference into compile-time memory cannot be used at run time", self.site_label,
                           "comptime memory is gone at run time; only shared references and slices become read-only "
                           "static data (decisions D-140)")
                return VOID
            pointee = T.VOID
            if isinstance(ty, T.RefType):
                pointee = ty.pointee
            return self.freeze_ref(v, pointee)
        if isinstance(v, VSlice):
            et = T.U8
            if isinstance(ty, T.SliceType):
                et = ty.elem
            return self.freeze_slice(v, et)
        if isinstance(v, VPtr):
            if v.obj is None:
                return v
            if v.obj.data is not None:
                self.error("a raw pointer computed at compile time cannot be used at run time, even one into a "
                           "string literal", self.site_label,
                           "only `null` raw pointers leave a compile-time evaluation; keep the string itself "
                           "(`const S: []u8 = \"...\"`) and take `S.ptr` at run time (decisions D-140)")
                return VOID
            self.error("a raw pointer into compile-time memory cannot be used at run time", self.site_label,
                       "comptime memory is gone at run time; a raw pointer cannot point into it "
                       "(decisions D-140)")
            return VOID
        return v

    def check_obj(self, obj: MemObject) -> bool:
        if obj.freed:
            self.error(f"the value refers to {obj.name} after `@comptime_free`", self.site_label,
                       "keep the block allocated while the value refers to it (decisions D-138)")
            return False
        if not obj.alive:
            # Only the evaluation's own temporaries outlive it (until it is
            # frozen); a block's or a returned call's objects are gone.
            self.error(f"the value refers to {obj.name}, which no longer exists (its block or call ended)",
                       self.site_label, "a reference that leaves a compile-time evaluation must point to data "
                                        "that is still alive when it ends: a constant, a string literal, a "
                                        "`@comptime_alloc` block or the evaluation's own temporaries "
                                        "(decisions D-140)")
            return False
        return True

    def freeze_ref(self, r: VRef, pointee: T.Type) -> object:
        obj = r.obj
        if obj.kind == "static" and len(r.path) == 0:
            return VRef(obj, (), False)
        if not self.check_obj(obj):
            return VOID
        key = (id(obj), r.path, -1, -1)
        found = self.memo.get(key)
        if found is not None:
            return VRef(found, (), False)
        target = peek_quiet(obj, r.path)
        if target is None:
            self.error(f"the value refers to an uninitialized cell of {obj.name}", self.site_label,
                       "write every cell before the value refers to it (decisions D-138)")
            return VOID
        st = static_object(pointee, None)
        self.memo[key] = st
        st.value = self.freeze(copy_value(target), pointee)
        return VRef(st, (), False)

    def freeze_slice(self, s: VSlice, elem: T.Type) -> object:
        obj = s.obj
        if obj.data is not None:
            if s.start == 0 and s.length == len(obj.data):
                return VSlice(obj, (), 0, s.length)
            return VSlice(string_object(obj.data[s.start:s.start + s.length], obj.origins), (), 0, s.length)
        if obj.kind == "static" and len(s.path) == 0 and s.start == 0 and isinstance(obj.ty, T.ArrayType) \
                and obj.ty.length == s.length:
            return VSlice(obj, (), 0, s.length)
        if not self.check_obj(obj):
            return VOID
        key = (id(obj), s.path, s.start, s.length)
        found = self.memo.get(key)
        if found is not None:
            return VSlice(found, (), 0, s.length)
        arr = peek_quiet(obj, s.path)
        aty = T.ArrayType(elem, s.length)
        st = static_object(aty, None)
        self.memo[key] = st
        elems: list = []
        k = s.start
        while k < s.start + s.length:
            x: object = None
            if isinstance(arr, VAgg) and 0 <= k < len(arr.elems):
                x = arr.elems[k]
            if x is None:
                self.error(f"the value refers to an uninitialized cell of {obj.name}", self.site_label,
                           "write every cell before the value refers to it (decisions D-138)")
                return VOID
            elems.append(self.freeze(copy_value(x), elem))
            k += 1
        st.value = VAgg(aty, elems)
        return VSlice(st, (), 0, s.length)


def peek_quiet(obj: MemObject, path: tuple) -> object:
    """The stored value at ``path`` in ``obj`` (None if uninitialized)."""
    if obj.data is not None:
        if len(path) == 0:
            elems: list = []
            for b in obj.data:
                elems.append(b)
            return VAgg(obj.ty, elems)
        return obj.data[path[0]]
    v = obj.value
    for step in path:
        if v is None:
            return None
        if isinstance(v, VAgg):
            v = v.elems[step]
        elif isinstance(v, VEnum):
            v = v.payload
    return v


def elem_type(ty: T.Type, i: int) -> T.Type:
    """The type of field / element ``i`` of an aggregate type."""
    if isinstance(ty, T.ArrayType):
        return ty.elem
    if isinstance(ty, T.TupleType):
        return ty.elems[i]
    if isinstance(ty, T.StructType):
        return ty.fields[i].ty
    return T.VOID


def reaches_fn(v: object, only_behind_refs: bool) -> bool:
    """A function value in ``v`` -- in its aggregates and enum payloads, or
    in the static data its references and slices reach (``only_behind_refs``:
    only there).  Iterative, each static object visited once (looked up by
    ``id``, never iterated), so shared and cyclic frozen data is walked in
    linear time (decisions D-140)."""
    seen: dict[int, bool] = {}
    work: list = [(v, False)]
    while len(work) > 0:
        item = work.pop()
        x = item[0]
        behind = item[1]
        if isinstance(x, VFn):
            if behind or not only_behind_refs:
                return True
        elif isinstance(x, VAgg):
            for el in x.elems:
                if isinstance(el, Value):
                    work.append((el, behind))
        elif isinstance(x, VEnum):
            if isinstance(x.payload, Value):
                work.append((x.payload, behind))
        elif isinstance(x, VRef) or isinstance(x, VSlice):
            obj = x.obj
            if obj.kind == "static" and obj.data is None and id(obj) not in seen:
                seen[id(obj)] = True
                if isinstance(obj.value, Value):
                    work.append((obj.value, True))
    return False


def foreign_fn_in(v: object, ty: T.Type) -> object:
    """The first function in the frozen value ``v`` of ``ty`` (a function
    value in its aggregates and enum payloads, or the call of a closure type
    in ``ty``) that is never emitted for this target (``foreign_target``,
    D-325), else None (decisions D-329).  Iterative; each struct type and
    static object walked once."""
    seen: dict[int, bool] = {}
    seen_enums: dict[int, bool] = {}
    work: list = [v]
    while len(work) > 0:
        x = work.pop()
        if isinstance(x, VFn):
            if is_foreign_fn(x.func):
                return x.func
        elif isinstance(x, VAgg):
            for el in x.elems:
                if isinstance(el, Value):
                    work.append(el)
        elif isinstance(x, VEnum):
            if isinstance(x.payload, Value):
                work.append(x.payload)
    tys: list[T.Type] = [ty]
    while len(tys) > 0:
        t = tys.pop()
        if isinstance(t, T.StructType):
            if t.uid in seen:
                continue
            seen[t.uid] = True
            if t.closure is not None and t.closure.call is not None and is_foreign_fn(t.closure.call):
                return t.closure.call
            for f in t.fields:
                tys.append(f.ty)
        elif isinstance(t, T.TupleType):
            for e in t.elems:
                tys.append(e)
        elif isinstance(t, T.ArrayType):
            tys.append(t.elem)
        elif isinstance(t, T.EnumType):
            if id(t) in seen_enums:
                continue
            seen_enums[id(t)] = True
            for var in t.variants:
                if var.payload is not None:
                    tys.append(var.payload)
    return None


def is_foreign_fn(func: object) -> bool:
    """``func`` (an ``hir.HFunction``) is never emitted for this target."""
    return isinstance(func, hir.HFunction) and func.foreign_target


def has_fn_value(v: object) -> bool:
    """A frozen value holding a function value, directly or in the static
    data it refers to (static data cannot hold one yet: decisions D-140)."""
    return reaches_fn(v, False)


def fn_in_static(v: object) -> bool:
    """A reference or slice in ``v`` points to static data holding a
    function value, which static data cannot hold yet (D-140)."""
    return reaches_fn(v, True)


# ---------------------------------------------------------------------------
# Run-time HIR from frozen values (decisions D-140)

# Arrays longer than this become static data instead of an array literal.
STATIC_ARRAY_MIN = 16


def str_lit_hir(ty: T.Type, span: Span, obj: MemObject) -> hir.HStrLit:
    """The ``HStrLit`` of the bytes of ``obj`` (a string object), with all
    its origins (D-169)."""
    assert obj.data is not None
    origin = ""
    shared: list[str] = []
    if len(obj.origins) > 0:
        origin = obj.origins[0]
        shared = obj.origins[1:]
    return hir.HStrLit(ty, span, obj.data, origin, tuple(shared))


def to_hir(v: object, ty: T.Type, span: Span, consts_static: bool) -> hir.HExpr:
    """Run-time HIR for the frozen value ``v`` of ``ty``: scalars become
    literals, aggregates ``HStructLit`` / ``HTupleLit`` / ``HArrayLit`` /
    ``HMakeEnum`` (an array of more than ``STATIC_ARRAY_MIN`` elements, and
    -- ``consts_static`` -- every aggregate, read-only static data instead,
    when it holds no function value), shared references and slices into
    static data ``hir.HStatic``."""
    if isinstance(ty, T.TypeType):
        assert isinstance(v, VType)
        return hir.HTypeValue(ty, span, v.ty)  # comptime code only (D-145)
    if T.is_meta(ty):
        return hir.HMetaValue(ty, span, v)  # comptime code only (phase 4e)
    if isinstance(ty, T.RangeType):
        return hir.HCoerce(ty, span, hir.HIntLit(ty.base, span, v), "range")
    if isinstance(ty, T.IntType) or isinstance(ty, T.ComptimeIntType):
        return hir.HIntLit(ty, span, v)
    if isinstance(ty, T.FloatType) or isinstance(ty, T.ComptimeFloatType):
        return hir.HFloatLit(ty, span, v)
    if isinstance(ty, T.BoolType):
        return hir.HBoolLit(ty, span, bool(v))
    if isinstance(ty, T.VectorType):
        assert isinstance(v, VVector)
        return hir.HVectorOp(ty, span, "const", [], v, None)  # a vector constant (phase 5.3)
    if isinstance(ty, T.VoidType):
        return hir.HVoidLit(ty, span)
    if isinstance(ty, T.RawPtrType):
        return hir.HNullLit(ty, span)
    if isinstance(ty, T.FnType):
        assert isinstance(v, VFn)
        if isinstance(v.func, hir.HExtern):
            return hir.HExternRef(ty, span, v.func)
        return hir.HFnRef(ty, span, v.func)
    if isinstance(ty, T.RefType):
        assert isinstance(v, VRef)
        obj = v.obj
        if obj.data is not None and isinstance(ty.pointee, T.ArrayType):
            return str_lit_hir(ty, span, obj)
        return hir.HStatic(ty, span, obj)
    if isinstance(ty, T.SliceType):
        assert isinstance(v, VSlice)
        obj = v.obj
        if obj.data is not None:
            lit = str_lit_hir(T.RefType(T.ArrayType(T.U8, len(obj.data)), False), span, obj)
            return hir.HMakeSlice(ty, span, lit, v.start, v.length)
        # A slice of the static array, like a string literal's: its length
        # is a constant the range analysis sees (`if s.len > 1 { s[1] }`,
        # decisions D-121).
        if isinstance(obj.ty, T.ArrayType):
            arr = hir.HStatic(T.RefType(obj.ty, False), span, obj)
            return hir.HMakeSlice(ty, span, arr, v.start, v.length)
        return hir.HStatic(ty, span, obj)
    if is_aggregate(ty) and not has_fn_value(v):
        if consts_static or (isinstance(ty, T.ArrayType) and ty.length > STATIC_ARRAY_MIN):
            obj = static_object(ty, v)
            place = hir.HDeref(ty, span, hir.HStatic(T.RefType(ty, False), span, obj))
            if consts_static:
                return place
            return hir.HBlock(ty, span, [], place, span, False)
    if isinstance(ty, T.StructType):
        assert isinstance(v, VAgg)
        fields: list[hir.HExpr] = []
        i = 0
        while i < len(v.elems):
            fields.append(to_hir(v.elems[i], ty.fields[i].ty, span, False))
            i += 1
        return hir.HStructLit(ty, span, ty, fields)
    if isinstance(ty, T.TupleType):
        assert isinstance(v, VAgg)
        elems: list[hir.HExpr] = []
        i = 0
        while i < len(v.elems):
            elems.append(to_hir(v.elems[i], ty.elems[i], span, False))
            i += 1
        return hir.HTupleLit(ty, span, elems)
    if isinstance(ty, T.ArrayType):
        assert isinstance(v, VAgg)
        items: list[hir.HExpr] = []
        for x in v.elems:
            items.append(to_hir(x, ty.elem, span, False))
        return hir.HArrayLit(ty, span, items)
    if isinstance(ty, T.EnumType):
        assert isinstance(v, VEnum)
        payload: hir.HExpr | None = None
        pt = T.variant_payload(ty, v.variant)
        if pt is not None:
            payload = to_hir(v.payload, pt, span, False)
        return hir.HMakeEnum(ty, span, v.variant, payload)
    return hir.HVoidLit(ty, span)


def is_aggregate(ty: T.Type) -> bool:
    return (isinstance(ty, T.ArrayType) or isinstance(ty, T.StructType) or isinstance(ty, T.TupleType)
            or isinstance(ty, T.EnumType))


# ---------------------------------------------------------------------------
# Static data for codegen (decisions D-140)


def field_offsets(ty: T.Type) -> list[int]:
    """Byte offsets of the fields of a struct (declaration order) or the
    elements of a tuple, as ``types.layout_of`` lays them out."""
    parts: list[T.Type] = []
    order: list[int] = []
    if isinstance(ty, T.StructType) and (ty.is_union or ty.packed or ty.repr_c):
        # C layouts (phase 6a, D-330..D-332): the offsets types.py computed.
        out: list[int] = []
        info = T.struct_layout_info(ty)
        for k in range(len(ty.fields)):
            if k < len(info.offsets):
                out.append(info.offsets[k])
            else:
                out.append(0)
        return out
    if isinstance(ty, T.StructType):
        for f in ty.fields:
            parts.append(f.ty)
        order = T.struct_field_order(ty)
    elif isinstance(ty, T.TupleType):
        for el in ty.elems:
            parts.append(el)
        i = 0
        while i < len(parts):
            order.append(i)
            i += 1
    offsets: list[int] = []
    for _ in parts:
        offsets.append(0)
    off = 0
    for i in order:
        lay = T.layout_of(parts[i])
        a = lay.align
        if a > 1:
            off = (off + a - 1) // a * a
        offsets[i] = off
        off += lay.size
    return offsets


def static_image(obj: MemObject) -> tuple[bytes, list[tuple[int, object]]]:
    """The bytes of a static object as codegen lays out its type (little
    endian, zero padding) and its pointer relocations: (offset, target),
    target another static ``MemObject`` or the ``bytes`` of a string
    literal; the pointer is to the target's first byte."""
    size = T.size_of(obj.ty)
    if size < 0:
        size = 0
    buf = bytearray(size)
    relocs: list[tuple[int, object]] = []
    if obj.data is not None:
        buf[0:len(obj.data)] = obj.data
        return (bytes(buf), relocs)
    write_image(buf, relocs, 0, obj.value, obj.ty)
    return (bytes(buf), relocs)


def pointer_target(obj: MemObject) -> object:
    if obj.data is not None:
        return obj.data
    return obj


def write_image(buf: bytearray, relocs: list, off: int, v: object, ty: T.Type) -> None:
    if isinstance(ty, T.RangeType):
        ty = ty.base
    if isinstance(ty, T.IntType):
        size = T.size_of(ty)
        assert isinstance(v, int)
        buf[off:off + size] = (v & ((1 << (size * 8)) - 1)).to_bytes(size, "little")
        return
    if isinstance(ty, T.BoolType):
        buf[off] = 1 if v else 0
        return
    if isinstance(ty, T.FloatType):
        assert isinstance(v, float)
        if ty.bits == 32:
            buf[off:off + 4] = f32_bits(v).to_bytes(4, "little")
        else:
            buf[off:off + 8] = struct.pack("<d", v)
        return
    if isinstance(ty, T.RefType):
        assert isinstance(v, VRef)
        relocs.append((off, pointer_target(v.obj)))
        return
    if isinstance(ty, T.SliceType):
        assert isinstance(v, VSlice)
        if v.length > 0 or v.obj.data is not None:
            relocs.append((off, pointer_target(v.obj)))
        buf[off + 8:off + 16] = v.length.to_bytes(8, "little")
        return
    if isinstance(ty, T.RawPtrType):
        return  # null (a frozen raw pointer is never anything else)
    if isinstance(ty, T.VectorType):
        data = value_bytes(v, ty)  # numeric lanes in order; a mask bit-packed (phase 5.3)
        buf[off:off + len(data)] = data
        return
    if isinstance(ty, T.ArrayType):
        assert isinstance(v, VAgg)
        stride = T.size_of(ty.elem)
        k = 0
        while k < len(v.elems):
            write_image(buf, relocs, off + k * stride, v.elems[k], ty.elem)
            k += 1
        return
    if isinstance(ty, T.StructType) or isinstance(ty, T.TupleType):
        assert isinstance(v, VAgg)
        offs = field_offsets(ty)
        i = 0
        while i < len(v.elems):
            write_image(buf, relocs, off + offs[i], v.elems[i], elem_type(ty, i))
            i += 1
        return
    if isinstance(ty, T.EnumType):
        assert isinstance(v, VEnum)
        if ty.niche:
            if v.variant == T.SOME_VARIANT:
                pt = T.variant_payload(ty, v.variant)
                assert pt is not None
                write_image(buf, relocs, off, v.payload, pt)
            return
        lay = T.enum_layout(ty)
        assert lay is not None
        tsize = T.size_of(lay.tag)
        buf[off:off + tsize] = v.variant.to_bytes(tsize, "little")
        pt = T.variant_payload(ty, v.variant)
        if pt is not None and v.payload is not None:
            write_image(buf, relocs, off + lay.payload_offset, v.payload, pt)
        return
    # void, zero-sized types: nothing


# ---------------------------------------------------------------------------
# Instance keys and texts (decisions D-142)


class TypeKeys:
    """Identity numbers for nominal types in instance keys (phase 4b,
    decisions D-147): one per program (sema's ``Checker.type_keys``), in
    order of first use -- never a ``uid``, which is process-wide.  The dict
    is only looked up."""

    def __init__(self) -> None:
        self.serials: dict[int, int] = {}

    def serial(self, uid: int) -> int:
        s = self.serials.get(uid)
        if s is None:
            s = len(self.serials)
            self.serials[uid] = s
        return s


def type_key(t: T.Type, keys: TypeKeys) -> str:
    """A text equal for two types exactly when they are equal (``types.py``
    equality, spec 3.4): structural types by their parts, nominal ones by an
    identity number (decisions D-147)."""
    out: list[str] = []
    type_key_into(out, t, keys)
    return "".join(out)


def type_key_into(out: list[str], t: T.Type, keys: TypeKeys) -> None:
    if isinstance(t, T.EnumType) and t.builtin == "Option" and len(t.args) == 1:
        out.append("?(")
        type_key_into(out, t.args[0], keys)
        out.append(")")
        return
    if isinstance(t, T.EnumType) and t.builtin == "Result" and len(t.args) == 2:
        out.append("(")
        type_key_into(out, t.args[1], keys)
        out.append(")!(")
        type_key_into(out, t.args[0], keys)
        out.append(")")
        return
    if (isinstance(t, T.StructType) or isinstance(t, T.EnumType) or isinstance(t, T.ParamType)
            or isinstance(t, T.InterfaceType)):
        out.append("%" + str(keys.serial(t.uid)))
        return
    if isinstance(t, T.RangeType):
        out.append("Range(" + t.base.name + "," + str(t.lo) + "," + str(t.hi) + ")")
        return
    if isinstance(t, T.LinearDynType):
        out.append("ldyn(")  # phase 5c (decisions D-235)
        type_key_into(out, t.iface, keys)
        out.append(")")
        return
    if isinstance(t, T.DynType):
        out.append("dyn(" if t.mut else "dyn&(")  # phase 4h (decisions D-200)
        type_key_into(out, t.iface, keys)
        out.append(")")
        return
    if isinstance(t, T.RefType):
        out.append("&mut(" if t.mut else "&(")
        type_key_into(out, t.pointee, keys)
        out.append(")")
        return
    if isinstance(t, T.RawPtrType):
        head = "*"
        if t.mut:
            head = "*mut"
        if t.nullable:
            head = "?" + head
        out.append(head + "(")
        type_key_into(out, t.pointee, keys)
        out.append(")")
        return
    if isinstance(t, T.SliceType):
        out.append("[](")
        type_key_into(out, t.elem, keys)
        out.append(")")
        return
    if isinstance(t, T.ArrayType):
        out.append("[" + str(t.length) + "](")
        type_key_into(out, t.elem, keys)
        out.append(")")
        return
    if isinstance(t, T.TupleType):
        out.append("(")
        i = 0
        while i < len(t.elems):
            if i > 0:
                out.append(",")
            type_key_into(out, t.elems[i], keys)
            i += 1
        out.append(",)")
        return
    if isinstance(t, T.FnType):
        out.append("fn(")
        i = 0
        while i < len(t.params):
            if i > 0:
                out.append(",")
            type_key_into(out, t.params[i], keys)
            i += 1
        out.append(")(")
        type_key_into(out, t.ret, keys)
        out.append(")")
        return
    out.append(str(t))


def type_link_text(t: T.Type) -> str:
    """A type as link names spell it (phase 4b, decisions D-147): its
    display text without spaces (``Pair(i32,u8)``, ``[]u8``, ``&mut.T``);
    nominal types by their (module-qualified) names.  Two different types may
    spell alike; sema then adds a ``#k`` suffix."""
    return link_spelling(str(t))


def link_spelling(text: str) -> str:
    """``text`` with ``", "`` written ``","``, any other space ``.`` and a
    control character as ``\\xNN`` (as ``resolve.link_safe``; D-252)."""
    t = text.replace(", ", ",").replace(" ", ".")
    out: list[str] = []
    for ch in t:
        o = ord(ch)
        if o < 0x20 or o == 0x7F:
            out.append("\\x%02x" % o)
        else:
            out.append(ch)
    return "".join(out)


def canonical_text(v: object, ty: T.Type, keys: "TypeKeys | None" = None) -> str:
    """The canonical text of a frozen comptime argument: equal exactly when
    the values are equal for instance memoization -- integers by value (the
    parameter's type is fixed), floats by bit pattern, aggregates fieldwise,
    references and slices by contents (a ``[]u8`` is ``b"..."`` whatever
    holds its bytes), function values by symbol.  A referent that holds
    references is written once: reached again (shared, or a cycle) it is
    ``@k``, the k-th such referent in the walk, so the text stays linear in
    the value's size (decisions D-142)."""
    out: list[str] = []
    seen: dict[tuple, int] = {}
    if keys is None:
        keys = TypeKeys()
    canon_into(out, v, ty, seen, keys)
    return "".join(out)


def slice_bytes(v: VSlice) -> bytes | None:
    """The bytes a ``[]u8`` value covers (None if a cell is not a byte)."""
    if v.obj.data is not None:
        return v.obj.data[v.start:v.start + v.length]
    arr = peek_quiet(v.obj, v.path)
    out = bytearray()
    k = v.start
    while k < v.start + v.length:
        x: object = None
        if isinstance(arr, VAgg) and 0 <= k < len(arr.elems):
            x = arr.elems[k]
        if not isinstance(x, int) or isinstance(x, bool) or x < 0 or x > 255:
            return None
        out.append(x)
        k += 1
    return bytes(out)


def canon_into(out: list[str], v: object, ty: T.Type, seen: dict[tuple, int], keys: TypeKeys) -> None:
    if T.is_meta(ty):
        out.append(MC.canonical(v))  # all a program can observe, spans included (phase 4e, D-179)
        return
    if isinstance(ty, T.TypeType):
        assert isinstance(v, VType)
        out.append("type:" + type_key(v.ty, keys))
        return
    if isinstance(ty, T.RangeType) or isinstance(ty, T.IntType) or isinstance(ty, T.ComptimeIntType):
        out.append(str(v))
        return
    if isinstance(ty, T.FloatType):
        assert isinstance(v, float)
        if ty.bits == 32:
            out.append("f32:" + format(f32_bits(v), "08x"))
        else:
            out.append("f64:" + format(f64_bits(v), "016x"))
        return
    if isinstance(ty, T.ComptimeFloatType):
        assert isinstance(v, float)
        out.append("f64:" + format(f64_bits(v), "016x"))
        return
    if isinstance(ty, T.BoolType):
        out.append("true" if v else "false")
        return
    if isinstance(ty, T.VectorType):
        assert isinstance(v, VVector)
        out.append("<")
        first = True
        for x in v.lanes:
            if not first:
                out.append(",")
            first = False
            canon_into(out, x, ty.elem, seen, keys)
        out.append(">")
        return
    if isinstance(ty, T.VoidType):
        out.append("{}")
        return
    if isinstance(ty, T.RawPtrType):
        out.append("null")
        return
    if isinstance(ty, T.FnType):
        assert isinstance(v, VFn)
        f = v.func
        if isinstance(f, hir.HExtern):
            out.append("extern:" + f.name)
            return
        assert isinstance(f, hir.HFunction)
        out.append("fn:" + f.symbol)
        return
    if isinstance(ty, T.RefType):
        assert isinstance(v, VRef)
        if T.contains_ref(ty.pointee):
            key = (id(v.obj), v.path, -1, -1)
            k = seen.get(key)
            if k is not None:
                out.append("@" + str(k))
                return
            seen[key] = len(seen)
        out.append("&")
        canon_into(out, peek_quiet(v.obj, v.path), ty.pointee, seen, keys)
        return
    if isinstance(ty, T.SliceType):
        assert isinstance(v, VSlice)
        if ty.elem == T.U8:
            data = slice_bytes(v)
            if data is not None:
                out.append("b\"" + escape_bytes(data) + "\"")
                return
        if T.contains_ref(ty.elem):
            key = (id(v.obj), v.path, v.start, v.length)
            k = seen.get(key)
            if k is not None:
                out.append("@" + str(k))
                return
            seen[key] = len(seen)
        arr = peek_quiet(v.obj, v.path)
        out.append("&[")
        k2 = v.start
        while k2 < v.start + v.length:
            if k2 > v.start:
                out.append(",")
            x: object = None
            if isinstance(arr, VAgg):
                x = arr.elems[k2]
            canon_into(out, x, ty.elem, seen, keys)
            k2 += 1
        out.append("]")
        return
    if isinstance(ty, T.ArrayType) or isinstance(ty, T.TupleType) or isinstance(ty, T.StructType):
        assert isinstance(v, VAgg)
        if isinstance(ty, T.ArrayType):
            out.append("[")
        elif isinstance(ty, T.TupleType):
            out.append("(")
        else:
            out.append(type_key(ty, keys) + "{")
        i = 0
        while i < len(v.elems):
            if i > 0:
                out.append(",")
            canon_into(out, v.elems[i], elem_type(ty, i), seen, keys)
            i += 1
        if isinstance(ty, T.ArrayType):
            out.append("]")
        elif isinstance(ty, T.TupleType):
            out.append(")")
        else:
            out.append("}")
        return
    if isinstance(ty, T.EnumType):
        assert isinstance(v, VEnum)
        name = T.variant_name(ty, v.variant)
        pt = T.variant_payload(ty, v.variant)
        out.append("." + name)
        if pt is not None:
            out.append("(")
            canon_into(out, v.payload, pt, seen, keys)
            out.append(")")
        return
    out.append("?")


def escape_bytes(data: bytes) -> str:
    out: list[str] = []
    for b in data:
        if 0x30 <= b <= 0x39 or 0x41 <= b <= 0x5A or 0x61 <= b <= 0x7A or b == 0x5F:
            out.append(chr(b))
        else:
            out.append("\\x" + format(b, "02x"))
    return "".join(out)


# How many values ``display_text`` writes at most (shared and cyclic data
# would otherwise be expanded again at every reference).
DISPLAY_BUDGET = 200


def display_text(v: object, ty: T.Type, limit: int = 8) -> str:
    """A comptime value as messages and hovers show it (aggregates of more
    than ``limit`` elements truncated: ``[0, 1996959894, ...]``; at most
    ``DISPLAY_BUDGET`` values in all, and a referent that refers back to
    itself shown as ``...``)."""
    budget = [DISPLAY_BUDGET]
    on_path: dict[tuple, bool] = {}
    return disp(v, ty, limit, budget, on_path)


def quoted_text(text: str) -> str:
    """``text`` as a string literal: ``\\n``, ``\\t``, ``\\0``, ``\\\\``,
    ``\\"`` and ``\\x7f``-style escapes, so an instance name or a note
    stays one line (phase 5e, decisions D-252)."""
    out: list[str] = ["\""]
    for ch in text:
        o = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif o == 0:
            out.append("\\0")
        elif ch == "\\":
            out.append("\\\\")
        elif ch == "\"":
            out.append("\\\"")
        elif o < 0x20 or o == 0x7F:
            out.append("\\x%02x" % o)
        else:
            out.append(ch)
    out.append("\"")
    return "".join(out)


def disp(v: object, ty: T.Type, limit: int, budget: list[int], on_path: dict[tuple, bool]) -> str:
    if budget[0] <= 0:
        return "..."
    budget[0] -= 1
    if T.is_meta(ty):
        return MC.display(v)
    if isinstance(ty, T.TypeType) and isinstance(v, VType):
        return str(v.ty)
    if isinstance(ty, T.RangeType) or isinstance(ty, T.IntType) or isinstance(ty, T.ComptimeIntType):
        return str(v)
    if isinstance(ty, T.FloatType) or isinstance(ty, T.ComptimeFloatType):
        return repr(v)
    if isinstance(ty, T.BoolType):
        if v:
            return "true"
        return "false"
    if isinstance(ty, T.VectorType) and isinstance(v, VVector):
        lane_texts: list[str] = []
        for x in v.lanes:
            if len(lane_texts) == limit:
                lane_texts.append("...")
                break
            lane_texts.append(disp(x, ty.elem, limit, budget, on_path))
        return f"{ty}.from_array([" + ", ".join(lane_texts) + "])"
    if isinstance(ty, T.VoidType):
        return "{}"
    if isinstance(ty, T.RawPtrType):
        return "null"
    if isinstance(ty, T.FnType):
        if isinstance(v, VFn) and isinstance(v.func, hir.HFunction):
            return v.func.name
        if isinstance(v, VFn) and isinstance(v.func, hir.HExtern):
            return v.func.name
        return "fn"
    if isinstance(ty, T.RefType) and isinstance(v, VRef):
        if v.obj.data is not None and len(v.path) == 0:
            return quoted_text(v.obj.data.decode("utf-8", errors="replace"))
        key = (id(v.obj), v.path, -1, -1)
        if key in on_path:
            return "&..."
        on_path[key] = True
        text = "&" + disp(peek_quiet(v.obj, v.path), ty.pointee, limit, budget, on_path)
        del on_path[key]
        return text
    if isinstance(ty, T.SliceType) and isinstance(v, VSlice):
        if v.obj.data is not None:
            return quoted_text(v.obj.data[v.start:v.start + v.length].decode("utf-8", errors="replace"))
        key = (id(v.obj), v.path, v.start, v.length)
        if key in on_path:
            return "[...]"
        on_path[key] = True
        arr = peek_quiet(v.obj, v.path)
        if isinstance(ty.elem, T.IntType) and ty.elem.bits == 8 and not ty.elem.signed and isinstance(arr, VAgg):
            # A byte string built at compile time (`cat(a, b)`) shows as text,
            # like a literal does (`path = "R.idx"`).
            raw = arr.elems[v.start:v.start + v.length]
            if len(raw) == v.length and all(isinstance(b, int) and 0 <= b < 256 for b in raw):
                del on_path[key]
                return quoted_text(bytes(raw).decode("utf-8", errors="replace"))
        items: list[str] = []
        k = v.start
        while k < v.start + v.length:
            if len(items) == limit:
                items.append("...")
                break
            x: object = None
            if isinstance(arr, VAgg):
                x = arr.elems[k]
            items.append(disp(x, ty.elem, limit, budget, on_path))
            k += 1
        del on_path[key]
        return "[" + ", ".join(items) + "]"
    if isinstance(v, VAgg):
        parts: list[str] = []
        i = 0
        while i < len(v.elems):
            if len(parts) == limit:
                parts.append("...")
                break
            parts.append(disp(v.elems[i], elem_type(ty, i), limit, budget, on_path))
            i += 1
        if isinstance(ty, T.TupleType):
            if len(parts) == 1:
                return "(" + parts[0] + ",)"
            return "(" + ", ".join(parts) + ")"
        if isinstance(ty, T.StructType):
            names: list[str] = []
            i = 0
            while i < len(parts):
                if parts[i] == "..." and i >= limit:
                    names.append("...")
                else:
                    names.append(ty.fields[i].name + ": " + parts[i])
                i += 1
            return ty.name + " { " + ", ".join(names) + " }"
        return "[" + ", ".join(parts) + "]"
    if isinstance(v, VEnum) and isinstance(ty, T.EnumType):
        name = T.variant_name(ty, v.variant)
        pt = T.variant_payload(ty, v.variant)
        if pt is None or v.payload is None:
            return name
        return name + "(" + disp(v.payload, pt, limit, budget, on_path) + ")"
    return "?"


# The longest a comptime argument's text is shown in the name of an
# instance or of a constructed type (decisions D-153): ``max(T = ....)``,
# ``Pair(Pair(Pair(Pair(..., ...``.  Names that differ only after the cut get
# D-147's ``#k`` where they must differ (link names, type names).
MAX_ARG_TEXT = 48


def clip_text(text: str, limit: int) -> str:
    """``text``, cut to ``limit`` characters ending in ``...`` if longer."""
    if len(text) <= limit:
        return text
    return text[0:limit - 3] + "..."


def link_arg_text(v: object, ty: T.Type) -> str:
    """A comptime argument as an instance's link name spells it (phase 4b,
    decisions D-147): a type by ``type_link_text``, a value by its display
    text without spaces (``3``, ``true``, ``[1,2]``)."""
    if isinstance(ty, T.TypeType) and isinstance(v, VType):
        return type_link_text(v.ty)
    return link_spelling(display_text(v, ty))


def link_suffix(canon: str) -> str:
    """The deterministic part of an instance's link name built from its
    argument text: the text itself when it is short and plain, else ``#``
    and 16 hex digits of its SHA-256 (decisions D-142, D-147)."""
    plain = True
    for ch in canon:
        if not (ch.isalnum() or ch in "_.:,=-+&[](){}?!*\"\\"):
            plain = False
            break
    if plain and len(canon) <= MAX_LINK_ARGS and "\"" not in canon and "\\" not in canon:
        return canon
    return "#" + hashlib.sha256(canon.encode("utf-8")).hexdigest()[0:16]
