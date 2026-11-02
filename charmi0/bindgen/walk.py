"""The cursor walk of ``charmi0 bindgen`` (phase 6b, decisions D-340).

``Walker.run()`` parses the header with libclang and builds the list of
``Decl``s to emit:

1. **Roots.**  The translation unit's top-level cursors, in source order,
   whose location is in HEADER -- or, when ``--allow`` is given, whose C
   name or header path an ``--allow`` regex matches -- and whose name no
   ``--block`` regex matches: functions, records, enums, typedefs,
   variables (skipped with a comment) and object-like macros.
2. **Reachability.**  Mapping a declaration's types (``types.Mapper``)
   reaches every record, enum and typedef it names; each is put on a FIFO
   worklist once, keyed by its USR (``visited``), so self-referential and
   mutually recursive records, typedef chains and a header included twice
   give each declaration once and nothing recurses over declarations.
3. **Propagation.**  A declaration that uses a skipped or blocked one, or an
   opaque record by value, is itself skipped (a function or typedef) or made
   opaque (a record), again through a worklist over the reverse use edges.
4. **Macros.**  Object-like macros are evaluated by clang in a second
   translation unit (``static const __auto_type m = NAME;`` per macro,
   ``clang_Cursor_Evaluate``): integers, floats and string literals become
   constants, everything else is skipped with a comment.

Parse errors (severity error or fatal) stop the run: ``errors`` holds them
and nothing is emitted.
"""

from __future__ import annotations

import os
import re

from . import clang_env
from . import types as TY

MACRO_VAR_PREFIX = "__charmi_bindgen_macro_"
MACRO_SIZE_PREFIX = "__charmi_bindgen_size_"

# Builtin macros whose value depends on where or when they are expanded: a
# macro using one (directly or through other macros) is skipped, so the
# output stays deterministic and never holds the evaluation TU's path or
# line (D-340).
DYNAMIC_MACROS = ("__FILE__", "__LINE__", "__DATE__", "__TIME__", "__TIMESTAMP__", "__COUNTER__", "__BASE_FILE__",
                  "__FILE_NAME__", "__INCLUDE_LEVEL__")


class Options:
    def __init__(self) -> None:
        self.header = ""
        self.target = ""  # --target TRIPLE ("" for the host)
        self.clang_args: list[str] = []
        self.allow: list[str] = []
        self.block: list[str] = []
        self.link = ""
        self.pub = False
        self.output = ""


class ClangError:
    """A clang diagnostic of severity error or fatal."""

    def __init__(self, path: str, line: int, col: int, message: str):
        self.path = path
        self.line = line
        self.col = col
        self.message = message


class Field:
    def __init__(self, c_name: str, ty: TY.CType, offset: int, anonymous: bool):
        self.c_name = c_name
        self.ty = ty
        self.offset = offset
        self.anonymous = anonymous
        self.name = c_name  # the Charmi name (``emit.assign_names``)
        self.note = ""


class Param:
    def __init__(self, c_name: str, ty: TY.CType):
        self.c_name = c_name
        self.ty = ty
        self.name = c_name
        self.note = ""


class Decl:
    """One C declaration.  ``kind``: "record", "enum", "typedef", "func",
    "var" or "macro".  ``status``: "ok", "opaque" (a record emitted as an
    empty `@repr(c) struct {}`), "skipped" (a comment only), "blocked"
    (nothing), "omitted" (a typedef naming its own tag, or an empty macro:
    nothing).  ``problem``: why it is skipped or opaque."""

    def __init__(self, key: str, kind: str, cursor: object, c_name: str):
        self.key = key
        self.kind = kind
        self.cursor = cursor
        self.c_name = c_name
        self.order: tuple = ()
        self.status = "ok"
        self.problem = ""
        self.root = False
        # By-value uses are not possible: an opaque record, or a typedef
        # naming one (still emitted, usable behind pointers).
        self.value_opaque = False
        self.uses: list[TY.Use] = []
        # Records.
        self.is_union = False
        self.packed = False
        self.incomplete = False
        self.fields: list[Field] = []
        self.size = 0
        self.align = 0
        self.anonymous = False
        self.parent = ""  # an anonymous record: the key of the record whose field it types
        self.parent_field = ""
        # Enums.
        self.enum_int = ""
        self.consts: list[tuple[str, int]] = []
        self.const_names: list[str] = []
        # Typedefs.
        self.alias: TY.CType | None = None
        self.alias_target = ""  # an omitted typedef: the key of the tag it names
        # Functions.
        self.params: list[Param] = []
        self.result: TY.CType | None = None
        self.variadic = False
        self.asm_label = ""  # `__asm__("sym")` on some declaration of the function
        # Macros.
        self.value_kind = 0
        self.value: object = None
        # Names.
        self.name = c_name
        self.note = ""


def full_match(patterns: list[str], text: str) -> bool:
    for p in patterns:
        if re.fullmatch(p, text) is not None:
            return True
    return False


class Walker(TY.Ctx):
    def __init__(self, clang: clang_env.Clang, extra: clang_env.Extra, opts: Options, args: list[str]):
        self.clang = clang
        self.ci = clang.cindex
        self.extra = extra
        self.opts = opts
        self.args = args
        self.header_real = os.path.realpath(opts.header)
        self.decls: dict[str, Decl] = {}
        self.queue: list[Decl] = []
        self.file_order: dict[str, int] = {}
        self.file_allowed: dict[str, bool] = {}
        self.errors: list[ClangError] = []
        self.mapper = TY.Mapper(self.ci, self, extra)
        # Every macro definition of the translation unit by name (the last
        # one wins), for the taint check of `__FILE__` / `__LINE__` uses.
        self.macro_defs: dict[str, object] = {}
        self.tu: object = None
        self.current = ""  # the key of the declaration being analyzed

    # -- parsing ------------------------------------------------------------

    def parse(self) -> bool:
        ci = self.ci
        index = ci.Index.create()
        flags = (ci.TranslationUnit.PARSE_DETAILED_PROCESSING_RECORD | ci.TranslationUnit.PARSE_SKIP_FUNCTION_BODIES
                 | clang_env.PARSE_INCLUDE_ATTRIBUTED_TYPES)
        try:
            self.tu = index.parse(self.opts.header, args=self.args, options=flags)
        except ci.TranslationUnitLoadError:
            self.errors.append(ClangError(self.opts.header, 0, 0, "clang could not parse the header"))
            return False
        for d in self.tu.diagnostics:
            if d.severity >= 3:
                loc = d.location
                path = loc.file.name if loc.file is not None else self.opts.header
                self.errors.append(ClangError(path, loc.line, loc.column, d.spelling))
        return len(self.errors) == 0

    # -- positions ----------------------------------------------------------

    def file_of(self, cursor: object) -> str:
        loc = cursor.location
        if loc.file is None:
            return ""
        return loc.file.name

    def order_of(self, cursor: object, name: str) -> tuple:
        f = self.file_of(cursor)
        idx = self.file_order.get(f, len(self.file_order) + 1)
        return (idx, cursor.location.offset, name)

    def in_scope(self, cursor: object, name: str) -> bool:
        f = self.file_of(cursor)
        if f == "":
            return False
        if len(self.opts.allow) == 0:
            allowed = self.file_allowed.get(f)
            if allowed is None:
                allowed = os.path.realpath(f) == self.header_real
                self.file_allowed[f] = allowed
            return allowed
        if name != "" and full_match(self.opts.allow, name):
            return True
        allowed = self.file_allowed.get(f)
        if allowed is None:
            allowed = full_match(self.opts.allow, f) or full_match(self.opts.allow, os.path.basename(f))
            self.file_allowed[f] = allowed
        return allowed

    # -- the worklist (types.Ctx) --------------------------------------------

    def key_of(self, cursor: object, kind: str) -> str:
        usr = cursor.get_usr()
        if usr != "":
            return usr
        return f"{kind}@{self.file_of(cursor)}@{cursor.location.offset}"

    def reach(self, cursor: object) -> str:
        K = self.ci.CursorKind
        k = cursor.kind
        kind = "typedef"
        if k == K.STRUCT_DECL or k == K.UNION_DECL:
            kind = "record"
        elif k == K.ENUM_DECL:
            kind = "enum"
        elif k == K.FUNCTION_DECL:
            kind = "func"
        elif k == K.VAR_DECL:
            kind = "var"
        if kind == "record" or kind == "enum":
            d = cursor.get_definition()
            if d is not None:
                cursor = d
        key = self.key_of(cursor, kind)
        found = self.decls.get(key)
        if found is not None:
            if kind == "func":
                self.redeclared(found, cursor)
            return key
        name = cursor.spelling
        decl = Decl(key, kind, cursor, name)
        decl.order = self.order_of(cursor, name)
        if kind == "record" or kind == "enum":
            decl.anonymous = TY.is_anonymous_name(name)
        if kind == "func":
            decl.asm_label = self.asm_label(cursor)
        self.decls[key] = decl
        if not decl.anonymous and full_match(self.opts.block, name):
            decl.status = "blocked"
        else:
            self.queue.append(decl)
        return key

    def asm_label(self, cursor: object) -> str:
        for ch in cursor.get_children():
            try:
                k = ch.kind
            except ValueError:
                continue  # a cursor kind the bindings do not know
            if k == self.ci.CursorKind.ASM_LABEL_ATTR:
                return ch.spelling
        return ""

    def redeclared(self, d: Decl, cursor: object) -> None:
        """Another declaration of the function ``d``: clang merges them, so
        a prototype replaces a K&R declaration seen first (`int f();`
        then `int f(int x);`), and an `__asm__` label on any of them names
        the symbol."""
        K = self.ci.TypeKind
        label = self.asm_label(cursor)
        if label != "" and d.asm_label == "":
            d.asm_label = label
        old = self.extra.kind_id(d.cursor.type)
        new = self.extra.kind_id(cursor.type)
        if old == K.FUNCTIONNOPROTO.value and new != K.FUNCTIONNOPROTO.value:
            d.cursor = cursor

    def anon_child(self, key: str, field: str) -> None:
        d = self.decls.get(key)
        if d is not None and d.kind == "record" and d.anonymous and d.parent == "":
            d.parent = self.current
            d.parent_field = field

    # -- collection ---------------------------------------------------------

    def run(self) -> list[Decl]:
        ci = self.ci
        K = ci.CursorKind
        macros: list[Decl] = []
        seen_macros: set[str] = set()
        for c in self.tu.cursor.get_children():
            f = self.file_of(c)
            if f == "":
                continue
            if f not in self.file_order:
                self.file_order[f] = len(self.file_order)
            try:
                k = c.kind
            except ValueError:
                continue  # a cursor kind the bindings do not know: nothing to bind

            if k == K.MACRO_DEFINITION:
                name = c.spelling
                self.macro_defs[name] = c
                if name in seen_macros or not self.in_scope(c, name):
                    continue
                seen_macros.add(name)
                d = Decl("macro:" + name, "macro", c, name)
                d.order = self.order_of(c, name)
                d.root = True
                if full_match(self.opts.block, name):
                    d.status = "blocked"
                self.decls[d.key] = d
                macros.append(d)
                continue
            if k not in (K.FUNCTION_DECL, K.STRUCT_DECL, K.UNION_DECL, K.ENUM_DECL, K.TYPEDEF_DECL, K.VAR_DECL):
                continue
            name = c.spelling
            if (k == K.STRUCT_DECL or k == K.UNION_DECL) and TY.is_anonymous_name(name):
                continue  # reached through the typedef or field that names it
            if k == K.ENUM_DECL and TY.is_anonymous_name(name) and not c.is_definition():
                continue
            if not self.in_scope(c, name):
                continue
            key = self.reach(c)
            self.decls[key].root = True
        i = 0
        while i < len(self.queue):
            d = self.queue[i]
            i += 1
            self.analyze(d)
        self.queue = []
        self.propagate()
        self.eval_macros(macros)
        out = list(self.decls.values())
        out.sort(key=lambda d: d.order)
        return out

    def analyze(self, d: Decl) -> None:
        self.current = d.key
        self.mapper.start()
        try:
            if d.kind == "record":
                self.analyze_record(d)
            elif d.kind == "enum":
                self.analyze_enum(d)
            elif d.kind == "typedef":
                self.analyze_typedef(d)
            elif d.kind == "func":
                self.analyze_func(d)
            else:
                d.status = "skipped"
                d.problem = "global variables are not bound"
        except ValueError:
            # A type kind the libclang Python bindings do not know (they
            # raise ValueError from `TypeKind.from_id`), past the mapper's
            # own checks: never a crash (D-340).
            d.fields = []
            d.params = []
            d.result = None
            if d.kind == "record":
                d.status = "opaque"
                d.value_opaque = True
            else:
                d.status = "skipped"
            d.problem = "a C type the libclang bindings do not know"
        d.uses = self.mapper.uses
        self.mapper.start()

    def analyze_record(self, d: Decl) -> None:
        ci = self.ci
        K = ci.CursorKind
        c = d.cursor
        d.is_union = c.kind == K.UNION_DECL
        if not c.is_definition():
            d.incomplete = True
            d.status = "opaque"
            d.value_opaque = True
            return
        t = c.type
        d.size = t.get_size()
        d.align = t.get_align()
        for ch in c.get_children():
            if ch.kind == K.PACKED_ATTR:
                d.packed = True
        anon = 0
        problem = ""
        for f in t.get_fields():
            fname = f.spelling
            is_anon = TY.is_anonymous_name(fname)
            if is_anon:
                fname = f"anon{anon}"
                anon += 1
            if f.is_bitfield():
                if problem == "":
                    problem = f"bitfield `{fname}`"
                continue
            bits = f.get_field_offsetof()
            self.mapper.field = fname
            try:
                ty = self.mapper.map(f.type, TY.FIELD)
            except TY.Skip as e:
                if problem == "":
                    problem = f"field `{fname}` has {e.reason}"
                self.mapper.field = ""
                continue
            self.mapper.field = ""
            if bits < 0 or bits % 8 != 0:
                if problem == "":
                    problem = f"field `{fname}` is not at a byte offset"
                continue
            d.fields.append(Field(fname, ty, bits // 8, is_anon))
        if problem == "" and len(d.fields) == 0 and len(list(t.get_fields())) == 0:
            # GNU C's `struct e {}` (size 0): Charmi's empty struct is not
            # FFI-safe by value (T001), so it is opaque (D-340).
            problem = "an empty struct (a GNU extension) cannot be passed or held by value"
        if problem == "":
            problem = self.layout_problem(d, t)
        if problem != "":
            d.status = "opaque"
            d.value_opaque = True
            d.problem = problem

    def layout_problem(self, d: Decl, t: object) -> str:
        """"" when Charmi's C layout of the fields (D-330, D-332) gives
        clang's offsets, size and alignment; else why not (an `aligned`
        attribute, `#pragma pack`, a packed union)."""
        fields = list(t.get_fields())
        if len(fields) != len(d.fields):
            return "a field that cannot be bound"
        packed = d.packed
        if d.is_union and packed:
            packed = False  # Charmi unions are never packed: fine when it changes nothing
        cur = 0
        max_align = 1
        for j in range(len(fields)):
            # The canonical type: Charmi's alignment of the mapped type, without
            # a typedef's `aligned(N)` (which C honours and Charmi cannot
            # express, so such a record is opaque).
            ft = fields[j].type.get_canonical()
            fsize = ft.get_size()
            falign = 1 if packed else ft.get_align()
            if fsize < 0 or falign <= 0:
                return f"field `{d.fields[j].c_name}` has no size in C"
            if falign > max_align:
                max_align = falign
            off = 0
            if not d.is_union:
                off = (cur + falign - 1) // falign * falign
                cur = off + fsize
            elif fsize > cur:
                cur = fsize
            if off != d.fields[j].offset:
                return f"a layout Charmi cannot express (field `{d.fields[j].c_name}` at offset {d.fields[j].offset})"
        size = (cur + max_align - 1) // max_align * max_align
        if size != d.size or max_align != d.align:
            if d.is_union and d.packed:
                return "a packed union"
            return f"a layout Charmi cannot express (size {d.size}, alignment {d.align})"
        if d.is_union:
            d.packed = False
        return ""

    def analyze_enum(self, d: Decl) -> None:
        K = self.ci.CursorKind
        c = d.cursor
        if not c.is_definition():
            # `enum fwd;` (a GNU extension): no underlying type yet, so it is
            # opaque like an incomplete struct, usable behind pointers.
            d.incomplete = True
            d.status = "opaque"
            d.value_opaque = True
            d.problem = "an incomplete enum"
            return
        try:
            d.enum_int = self.mapper.int_name(c.enum_type.get_canonical())
        except TY.Skip as e:
            d.status = "skipped"
            d.problem = f"its underlying type is {e.reason}"
            return
        for ch in c.get_children():
            if ch.kind == K.ENUM_CONSTANT_DECL:
                d.consts.append((ch.spelling, ch.enum_value))

    def analyze_typedef(self, d: Decl) -> None:
        K = self.ci.TypeKind
        c = d.cursor
        if d.c_name in TY.KNOWN_TYPEDEFS:
            d.alias = TY.prim(TY.KNOWN_TYPEDEFS[d.c_name])
            return
        under = c.underlying_typedef_type
        u, _n = self.extra.strip_attributed(under)
        while self.extra.kind_id(u) == K.ELABORATED.value:
            u, _n = self.extra.strip_attributed(u.get_named_type())
        if self.extra.kind_id(u) == K.RECORD.value or self.extra.kind_id(u) == K.ENUM.value:
            target = u.get_declaration()
            if target.spelling == d.c_name:
                key = self.reach(target)
                d.status = "omitted"
                d.alias_target = key
                d.uses = [TY.Use(key, True)]
                self.mapper.uses = [TY.Use(key, True)]
                return
        try:
            d.alias = self.mapper.map(under, TY.ALIAS)
        except TY.Skip as e:
            d.status = "skipped"
            d.problem = f"it names {e.reason}"

    def analyze_func(self, d: Decl) -> None:
        ci = self.ci
        c = d.cursor
        if c.storage_class == ci.StorageClass.STATIC:
            d.status = "skipped"
            d.problem = "a `static` function has no symbol to link"
            return
        if self.extra.is_inlined(c):
            d.status = "skipped"
            d.problem = "an `inline` function may have no symbol to link"
            return
        if d.asm_label != "" and d.asm_label != d.c_name:
            d.status = "skipped"
            d.problem = (f"its symbol is `{d.asm_label}` (an `__asm__` label), and an extern's Charmi name is its "
                         "C symbol")
            return
        ft, _n = self.extra.strip_attributed(c.type)
        names: list[str] = []
        for a in c.get_arguments():
            names.append(a.spelling)
        try:
            if self.extra.kind_id(ft) == ci.TypeKind.FUNCTIONPROTO.value:
                j = 0
                for a in self.extra.arg_types(ft):
                    n = names[j] if j < len(names) else ""
                    if n == "":
                        n = f"a{j}"
                    d.params.append(Param(n, self.mapper.map(a, TY.PARAM)))
                    j += 1
                d.variadic = ft.is_function_variadic()
            r = self.mapper.map(ft.get_result(), TY.RESULT)
            if not (r.kind == "prim" and r.name == "void"):
                d.result = r
        except TY.Skip as e:
            d.status = "skipped"
            d.problem = f"it uses {e.reason}"

    # -- propagation --------------------------------------------------------

    def propagate(self) -> None:
        users: dict[str, list[tuple[str, bool]]] = {}
        for d in self.decls.values():
            for u in d.uses:
                lst = users.get(u.key)
                if lst is None:
                    lst = []
                    users[u.key] = lst
                lst.append((d.key, u.by_value))
        work: list[str] = []
        for d in self.decls.values():
            if d.status == "skipped" or d.status == "blocked" or d.value_opaque:
                work.append(d.key)
        i = 0
        while i < len(work):
            dep = self.decls[work[i]]
            i += 1
            for user_key, by_value in users.get(dep.key, []):
                user = self.decls[user_key]
                if user.status == "skipped" or user.status == "blocked":
                    continue
                gone = dep.status == "skipped" or dep.status == "blocked"
                if not gone and not (dep.value_opaque and by_value):
                    continue  # an opaque record behind a pointer is fine
                what = self.describe(dep)
                if user.kind == "record":
                    if user.value_opaque:
                        continue
                    user.status = "opaque"
                    user.value_opaque = True
                    user.problem = f"it holds {what} by value"
                elif user.kind == "typedef" and not gone:
                    if user.value_opaque:
                        continue
                    user.value_opaque = True  # an alias of an opaque record: fine behind pointers
                else:
                    if dep.status == "blocked":
                        reason = "it uses blocked " + what
                    elif gone:
                        reason = "it uses skipped " + what
                    else:
                        reason = f"it takes or returns {what} by value"
                    user.status = "skipped"
                    user.problem = reason
                work.append(user.key)

    def describe(self, d: Decl) -> str:
        if d.kind == "record":
            if d.status == "blocked":
                return f"`{d.c_name}`"
            what = "union" if d.is_union else "struct"
            if d.anonymous:
                return f"an anonymous {what}"
            return f"opaque {what} `{d.c_name}`"
        if d.kind == "typedef":
            if d.value_opaque:
                return f"`{d.c_name}` (an opaque struct)"
            return f"typedef `{d.c_name}`"
        return f"`{d.c_name}`"

    # -- macros ---------------------------------------------------------------

    def macro_body(self, cursor: object) -> list[str] | None:
        """The tokens after a macro's name, or None when one is not UTF-8."""
        try:
            toks = [t.spelling for t in cursor.get_tokens()]
        except UnicodeDecodeError:
            return None
        return toks[1:]

    def dynamic_use(self, body: list[str]) -> str:
        """The builtin of ``DYNAMIC_MACROS`` the tokens ``body`` expand to use,
        through any chain of macros (a worklist with a visited set), or ""."""
        seen: set[str] = set()
        work: list[list[str]] = [body]
        i = 0
        while i < len(work):
            toks = work[i]
            i += 1
            for t in toks:
                if t in DYNAMIC_MACROS:
                    return t
                if t in seen:
                    continue
                seen.add(t)
                c = self.macro_defs.get(t)
                if c is not None:
                    more = self.macro_body(c)
                    if more is not None:
                        work.append(more)
        return ""

    def eval_macros(self, macros: list[Decl]) -> None:
        ci = self.ci
        T = ci.TypeKind
        cands: list[Decl] = []
        for d in macros:
            if d.status == "blocked":
                continue
            c = d.cursor
            body0 = self.macro_body(c)
            if body0 is None:
                d.status = "skipped"
                d.problem = "its tokens are not UTF-8"
                continue
            body = body0
            if self.extra.is_function_like(c):
                d.status = "skipped"
                d.problem = "a function-like macro"
                continue
            if len(body) == 0:
                d.status = "omitted"  # `#define GUARD`: defines nothing to bind
                continue
            depth = 0
            bad = False
            for s in body:
                if s in ("{", "}", ";", "#", "##"):
                    bad = True
                elif s == "(":
                    depth += 1
                elif s == ")":
                    depth -= 1
                    if depth < 0:
                        bad = True
            if bad or depth != 0:
                d.status = "skipped"
                d.problem = "not an integer, float or string constant"
                continue
            dyn = self.dynamic_use(body)
            if dyn != "":
                d.status = "skipped"
                d.problem = f"it uses `{dyn}`, whose value depends on where or when it is expanded"
                continue
            cands.append(d)
        if len(cands) == 0:
            return
        # The header comes in through `-include` (a path holding `"` cannot
        # be spelled in an `#include` line); `sizeof` of a string literal
        # tells an embedded NUL, where clang's string result stops.
        src = ""
        for j in range(len(cands)):
            src += f"static const __auto_type {MACRO_VAR_PREFIX}{j} = {cands[j].c_name};\n"
            src += f"static const unsigned long long {MACRO_SIZE_PREFIX}{j} = sizeof({cands[j].c_name});\n"
        index = ci.Index.create()
        here = os.path.dirname(self.header_real)
        name = os.path.join(here, "__charmi_bindgen_macros.c")
        unsaved: list[tuple[str, object]] = [(name, src)]
        extra_args = ["-include", self.header_real]
        if '"' in self.header_real or "\\" in self.header_real or "\n" in self.header_real:
            # clang spells `-include` as an `#include "..."` line, which such
            # a path cannot be written in: include a same-directory copy by
            # a plain name found through `-iquote` (its own `#include
            # "..."`s still resolve beside it).
            copy = os.path.join(here, "__charmi_bindgen_header.h")
            try:
                with open(self.header_real, "rb") as f:
                    unsaved.append((copy, f.read()))
                extra_args = ["-iquote", here, "-include", "__charmi_bindgen_header.h"]
            except OSError:
                pass
        try:
            tu = index.parse(name, args=self.args + extra_args, unsaved_files=unsaved,
                             options=ci.TranslationUnit.PARSE_SKIP_FUNCTION_BODIES)
        except ci.TranslationUnitLoadError:
            tu = None
        values: dict[int, tuple[int, object, object]] = {}
        sizes: dict[int, int] = {}
        if tu is not None:
            for c in tu.cursor.get_children():
                if c.kind != ci.CursorKind.VAR_DECL:
                    continue
                if c.spelling.startswith(MACRO_SIZE_PREFIX):
                    kind, value = self.extra.evaluate(c)
                    if kind == clang_env.EVAL_INT:
                        sizes[int(c.spelling[len(MACRO_SIZE_PREFIX):])] = value
                    continue
                if not c.spelling.startswith(MACRO_VAR_PREFIX):
                    continue
                j = int(c.spelling[len(MACRO_VAR_PREFIX):])
                kind, value = self.extra.evaluate(c)
                values[j] = (kind, value, c.type.get_canonical())
        ints = (T.BOOL, T.CHAR_S, T.CHAR_U, T.SCHAR, T.UCHAR, T.SHORT, T.USHORT, T.INT, T.UINT, T.LONG, T.ULONG,
                T.LONGLONG, T.ULONGLONG, T.ENUM)
        for j in range(len(cands)):
            d = cands[j]
            got = values.get(j)
            ok = False
            why = ""
            if got is not None:
                kind, value, ty = got
                if kind == clang_env.EVAL_INT and self.extra.known_kind(ty) and ty.kind in ints:
                    ok = True
                elif kind == clang_env.EVAL_FLOAT and self.extra.kind_id(ty) in (T.DOUBLE.value, T.FLOAT.value):
                    ok = value == value and value not in (float("inf"), float("-inf"))
                elif kind == clang_env.EVAL_STR and self.extra.kind_id(ty) == T.POINTER.value:
                    # Narrow strings only (`L".."`, `u".."` are not bytes),
                    # and no embedded NUL (`"a\0b"` would be cut at it).
                    pk = self.extra.kind_id(ty.get_pointee().get_canonical())
                    narrow = pk in (T.CHAR_S.value, T.CHAR_U.value, T.SCHAR.value, T.UCHAR.value)
                    whole = isinstance(value, bytes) and sizes.get(j, -1) == len(value) + 1
                    ok = narrow and whole and string_literal(value) is not None
                    if narrow and whole and not ok:
                        why = "not a UTF-8 string"
                if ok:
                    d.value_kind = kind
                    d.value = value
            if not ok:
                d.status = "skipped"
                d.problem = "not an integer, float or string constant"
                if why != "":
                    d.problem = why
                elif got is not None and got[0] == clang_env.EVAL_STR:
                    d.problem = "a wide string or one with an embedded NUL (not a `[]u8` constant)"


def string_literal(value: object) -> str | None:
    """The Charmi string literal of C string bytes, or None when they are
    not UTF-8."""
    if not isinstance(value, bytes):
        return None
    try:
        text = value.decode("utf-8")
    except UnicodeDecodeError:
        return None
    out = '"'
    for ch in text:
        o = ord(ch)
        if ch == "\\":
            out += "\\\\"
        elif ch == '"':
            out += '\\"'
        elif ch == "\n":
            out += "\\n"
        elif ch == "\t":
            out += "\\t"
        elif o < 0x20 or o == 0x7F:
            out += "\\x" + format(o, "02x")
        else:
            out += ch
    return out + '"'
