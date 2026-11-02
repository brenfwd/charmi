"""C types to Charmi types for ``charmi0 bindgen`` (phase 6b, decisions
D-340; the table is in docs/decisions.md and docs/internals.md "bindgen").

``Mapper.map(t, pos)`` turns a ``clang.cindex.Type`` into a ``CType`` tree
whose named parts are keys of declarations (``CType.key``), rendered once
the names are known (``emit.py``).  A C type with no Charmi equivalent
raises ``Skip(reason)``; the declaration using it is skipped with a
``// skipped:`` comment (a record becomes opaque instead).

Positions decide nullability (the safe direction both ways): a pointer a
Charmi caller passes to C (``PARAM``, a callback's ``CB_RESULT``) is
non-null ``*T``; one C hands to Charmi (``RESULT``, ``FIELD``, a
pointee, ``ALIAS``, a callback's ``CB_PARAM``) is ``?*T`` unless C says
``_Nonnull`` on that very pointer (read from clang's attributed types, so
``int * _Nonnull (*p)[3]`` is a nullable pointer to non-null ones).
Function pointers are always ``?extern "c" fn``.

The walk over one type is bounded by the C type expression's own nesting
(named types are references to keys, never followed here); declarations
are reached through ``Ctx.reach``, a worklist in ``walk.py``.
"""

from __future__ import annotations

from . import clang_env

# Positions.
PARAM = "param"
RESULT = "result"
FIELD = "field"
POINTEE = "pointee"
ALIAS = "alias"
ELEM = "elem"
CB_PARAM = "cb_param"
CB_RESULT = "cb_result"

NON_NULL_POSITIONS = (PARAM, CB_RESULT)
VALUE_POSITIONS = (PARAM, RESULT, FIELD, ALIAS, ELEM, CB_PARAM, CB_RESULT)

# C typedef names with a fixed Charmi meaning, mapped by name wherever they
# appear (never emitted as aliases of their target's chain).
KNOWN_TYPEDEFS: dict[str, str] = {
    "int8_t": "i8", "int16_t": "i16", "int32_t": "i32", "int64_t": "i64",
    "uint8_t": "u8", "uint16_t": "u16", "uint32_t": "u32", "uint64_t": "u64",
    "size_t": "usize", "ssize_t": "isize", "ptrdiff_t": "isize",
    "intptr_t": "isize", "uintptr_t": "usize",
}

MAX_TYPE_DEPTH = 64  # nesting of one C type expression (pointers, arrays)


class Skip(Exception):
    def __init__(self, reason: str):
        super().__init__(reason)
        self.reason = reason


class CType:
    """``kind``: "prim" (``name``), "ptr" (``mut``, ``nullable``,
    ``inner``), "array" (``length``, ``inner``), "fn" (``params``,
    ``variadic``, ``result`` -- None for void --, ``nullable``) or
    "named" (``key``)."""

    def __init__(self, kind: str):
        self.kind = kind
        self.name = ""
        self.mut = False
        self.nullable = False
        self.inner: CType | None = None
        self.length = 0
        self.params: list[CType] = []
        self.variadic = False
        self.result: CType | None = None
        self.key = ""


def prim(name: str) -> CType:
    t = CType("prim")
    t.name = name
    return t


def named(key: str) -> CType:
    t = CType("named")
    t.key = key
    return t


def clean_spelling(s: str) -> str:
    """A clang type spelling without file names (anonymous records are
    spelled with their location)."""
    if "(unnamed" in s or "(anonymous" in s:
        return "an anonymous record"
    return s


class Use:
    """A reference from one declaration to another: ``by_value`` false
    when it is only behind a pointer."""

    def __init__(self, key: str, by_value: bool):
        self.key = key
        self.by_value = by_value


class Ctx:
    """What the mapper needs from the walk: ``reach(cursor)`` puts a
    declaration on the worklist and returns its key; ``anon_child(key,
    field)`` records the field an anonymous record is the type of."""

    def reach(self, cursor: object) -> str:
        raise NotImplementedError

    def anon_child(self, key: str, field: str) -> None:
        raise NotImplementedError


class Mapper:
    def __init__(self, cindex: object, ctx: Ctx, extra: clang_env.Extra):
        self.ci = cindex
        self.ctx = ctx
        self.extra = extra
        self.uses: list[Use] = []  # of the declaration being mapped
        self.field = ""  # the field being mapped (anonymous record names)
        K = cindex.TypeKind
        self.ints = {
            K.SHORT.value: True, K.INT.value: True, K.LONG.value: True, K.LONGLONG.value: True,
            K.SCHAR.value: True, K.CHAR_S.value: True,
            K.USHORT.value: False, K.UINT.value: False, K.ULONG.value: False, K.ULONGLONG.value: False,
            K.UCHAR.value: False, K.CHAR_U.value: False, K.CHAR16.value: False, K.CHAR32.value: False,
        }

    def start(self) -> None:
        self.uses = []
        self.field = ""

    def map(self, t: object, pos: str, nonnull: bool = False, depth: int = 0) -> CType:
        ci = self.ci
        K = ci.TypeKind
        steps = 0
        decided = False  # the outermost nullability attribute wins
        const_array = False  # a `const` on an array typedef (its elements are const)
        while True:
            steps += 1
            if steps > 10000 or depth > MAX_TYPE_DEPTH:
                raise Skip("a C type nested too deeply")
            if self.extra.kind_id(t) == clang_env.KIND_ATTRIBUTED:
                t, n = self.extra.strip_attributed(t)
                if not decided and n != -1:
                    nonnull = n == clang_env.NULLABILITY_NONNULL
                    decided = True
                continue
            if not self.extra.known_kind(t):
                raise Skip(f"the C type `{clean_spelling(t.spelling)}`")
            k = t.kind
            if t.is_const_qualified():
                const_array = True  # used only when this names an array parameter
            if k == K.ELABORATED:
                t = t.get_named_type()
                continue
            if k == K.TYPEDEF:
                name = t.get_typedef_name()
                if name == "":
                    name = t.get_declaration().spelling
                if name in KNOWN_TYPEDEFS:
                    return prim(KNOWN_TYPEDEFS[name])
                canon = t.get_canonical()
                if not self.extra.known_kind(canon):
                    raise Skip(f"the C type `{clean_spelling(canon.spelling)}`")
                ck = canon.kind
                if ck == K.VOID:
                    return prim("void")
                if ck == K.POINTER and not self.is_fn(canon.get_pointee()):
                    # A data pointer typedef is expanded at each use, so the
                    # position decides its nullability (D-340).
                    t = t.get_declaration().underlying_typedef_type
                    continue
                if (ck == K.CONSTANTARRAY or ck == K.INCOMPLETEARRAY) and pos == PARAM:
                    t = canon
                    continue
                decl = t.get_declaration()
                key = self.ctx.reach(decl)
                self.uses.append(Use(key, pos != POINTEE))
                return named(key)
            if k == K.RECORD:
                decl = t.get_declaration()
                key = self.ctx.reach(decl)
                if self.field != "" and depth == 0:
                    self.ctx.anon_child(key, self.field)
                self.uses.append(Use(key, pos != POINTEE))
                return named(key)
            if k == K.ENUM:
                decl = t.get_declaration()
                key = self.ctx.reach(decl)
                if is_anonymous_name(decl.spelling):
                    return prim(self.int_name(decl.enum_type.get_canonical()))
                self.uses.append(Use(key, pos != POINTEE))
                return named(key)
            if k == K.POINTER:
                return self.map_pointer(t, pos, nonnull, depth)
            if k == K.CONSTANTARRAY or k == K.INCOMPLETEARRAY:
                if pos == PARAM:
                    return self.decay(t, depth, const_array)
                if k == K.INCOMPLETEARRAY:
                    raise Skip("a flexible array member" if pos == FIELD else "an array of unknown length")
                n = t.get_array_size()
                if n <= 0:
                    raise Skip("a zero-length array")
                out = CType("array")
                out.length = n
                out.inner = self.map(t.get_array_element_type(), ELEM, False, depth + 1)
                return out
            if k == K.VOID:
                if pos == RESULT or pos == CB_RESULT:
                    return prim("void")
                raise Skip("a `void` value")
            if k == K.BOOL:
                return prim("bool")
            if k == K.FLOAT:
                return prim("f32")
            if k == K.DOUBLE:
                return prim("f64")
            if k == K.LONGDOUBLE:
                raise Skip("`long double`")
            if k == K.INT128 or k == K.UINT128:
                raise Skip("`__int128`")
            if k == K.COMPLEX:
                raise Skip("`_Complex`")
            if k == K.WCHAR:
                raise Skip("`wchar_t` (its signedness depends on the target)")
            if k.value in self.ints:
                return prim(self.int_name(t))
            if k == K.FUNCTIONPROTO or k == K.FUNCTIONNOPROTO:
                raise Skip("a function type that is not a pointer")
            canon = t.get_canonical()
            if self.extra.kind_id(canon) != k.value:
                t = canon  # other sugar (attributes, `typeof`, ...)
                continue
            raise Skip(f"the C type `{clean_spelling(t.spelling)}`")

    def int_name(self, t: object) -> str:
        if not self.extra.known_kind(t):
            raise Skip(f"the C type `{clean_spelling(t.spelling)}`")
        k = t.kind
        if k.value not in self.ints:
            raise Skip(f"the C type `{clean_spelling(t.spelling)}`")
        size = t.get_size()
        if size not in (1, 2, 4, 8):
            raise Skip(f"a {size}-byte integer")
        bits = str(size * 8)
        if self.ints[k.value]:
            return "i" + bits
        return "u" + bits

    def is_fn(self, t: object) -> bool:
        K = self.ci.TypeKind
        ck = self.extra.kind_id(t.get_canonical())
        return ck == K.FUNCTIONPROTO.value or ck == K.FUNCTIONNOPROTO.value

    def decay(self, t: object, depth: int, const_array: bool) -> CType:
        """An array parameter: a non-null pointer to its element (``const``
        when the element or the array typedef is)."""
        elem = t.get_array_element_type()
        out = CType("ptr")
        out.mut = not (elem.is_const_qualified() or const_array or t.is_const_qualified())
        out.nullable = False
        out.inner = self.map(elem, POINTEE, False, depth + 1)
        return out

    def map_pointer(self, t: object, pos: str, nonnull: bool, depth: int) -> CType:
        K = self.ci.TypeKind
        pointee = t.get_pointee()
        if self.is_fn(pointee):
            return self.map_fn(pointee.get_canonical(), depth)
        out = CType("ptr")
        out.mut = not pointee.is_const_qualified()
        out.nullable = not (nonnull or pos in NON_NULL_POSITIONS)
        if self.extra.kind_id(pointee.get_canonical()) == K.VOID.value:
            out.inner = prim("u8")  # `void *` is a byte pointer (D-340)
        else:
            out.inner = self.map(pointee, POINTEE, False, depth + 1)
        return out

    def map_fn(self, fn: object, depth: int) -> CType:
        """``?extern "c" fn(..) R``: a callback's parameters are what C
        hands to Charmi (nullable pointers), its result what Charmi hands
        back (non-null)."""
        K = self.ci.TypeKind
        out = CType("fn")
        out.nullable = True
        if self.extra.kind_id(fn) == K.FUNCTIONPROTO.value:
            for a in self.extra.arg_types(fn):
                out.params.append(self.map(a, CB_PARAM, False, depth + 1))
            out.variadic = fn.is_function_variadic()
        r = self.map(fn.get_result(), CB_RESULT, False, depth + 1)
        if not (r.kind == "prim" and r.name == "void"):
            out.result = r
        return out


def is_anonymous_name(spelling: str) -> bool:
    return spelling == "" or "(" in spelling or " " in spelling
