"""Editor features over an ``index.Index``: hover, definition, references,
rename, document highlights, document symbols, completion, and the
conversion of compiler diagnostics to LSP diagnostics.

Every function takes code point offsets and returns plain dicts shaped like
the LSP 3.17 result types; positions are converted by the caller's
``documents.LineIndex``.
"""

from __future__ import annotations

import os
import re

from .. import ast as A
from .. import comptime as CT
from .. import project
from .. import macros as MC
from .. import reflect as RF
from .. import resolve as R
from .. import types as T
from .documents import LineIndex, path_to_uri
from .index import (FN_KINDS, IDENT_RE, LOCAL_KINDS, TYPE_KINDS, Def, Index, is_error_type,
                    node_children, unparen)

# LSP enums
SEVERITY = {"error": 1, "warning": 2, "info": 3, "information": 3, "note": 3, "hint": 4, "help": 4}

SK_FILE, SK_MODULE, SK_NAMESPACE, SK_CLASS, SK_METHOD = 1, 2, 3, 5, 6
SK_INTERFACE = 11
SK_FIELD, SK_FUNCTION, SK_VARIABLE, SK_CONSTANT = 8, 12, 13, 14
SK_ENUM, SK_ENUM_MEMBER, SK_STRUCT, SK_EVENT = 10, 22, 23, 24

CK_TEXT, CK_METHOD, CK_FUNCTION, CK_FIELD, CK_VARIABLE = 1, 2, 3, 5, 6
CK_MODULE, CK_KEYWORD, CK_SNIPPET = 9, 14, 15
CK_ENUM, CK_CONSTANT, CK_STRUCT, CK_ENUM_MEMBER, CK_TYPE_PARAMETER = 13, 21, 22, 20, 25
CK_PROPERTY = 10
CK_INTERFACE = 8

# Hovers list at most this many `comptime for` iterations (phase 4c).
MAX_SHOWN_ITERATIONS = 8

HL_TEXT, HL_READ, HL_WRITE = 1, 2, 3

FALLBACK_KEYWORDS = (
    "fn struct enum union type const let var mut if else while for in loop break continue "
    "return match comptime pub import package extern unsafe linear and or not true false null defer "
    "errdefer try as quote"
).split()

PRIMITIVE_DOCS = {
    "bool": "boolean: `true` or `false`",
    "void": "zero-sized unit type; its only value is `{}`",
    "never": "type of `return`, `break`, `continue` and diverging calls; coerces to any type",
    "type": "the type of types (comptime only)",
    "comptime_int": "arbitrary-precision integer constant (comptime only)",
    "comptime_float": "arbitrary-precision float constant (comptime only)",
    "f32": "32-bit IEEE 754 float",
    "f64": "64-bit IEEE 754 float",
}

# Phase 4e (spec 6.4, decisions D-170..D-176): the built-in types of macros,
# for hover (a user declaration of the same name wins: it has an occurrence).
META_DOCS: dict[str, str] = {
    "Tokens": "a token tree (comptime only): a sequence of `TokenTree`s, made by `quote { ... }`",
    "Ast": "`Ast(K)`: a parsed piece of code of the `AstKind` `K` (comptime only), made by `toks.parse(K)` "
           "or the `std.meta.ast` constructors",
    "AstKind": "the kinds of code `Tokens.parse` makes: `Expr`, `Stmt`, `Block`, `Item`, `Type`, `Pattern`",
    "Token": "one token of a `Tokens` value (comptime only)",
    "Group": "a delimited group of a `Tokens` value (comptime only): `()`, `[]`, `{}`, or the invisible "
             "group of an `Ast(K)` splice (`Delimiter.None`)",
    "TokenTree": "`enum { Token(Token), Group(Group) }` (comptime only): one element of a `Tokens` value",
    "TokenKind": "`enum { Ident, Keyword, Int, Float, Str, Char, Punct, Builtin }`: the kind of a `Token`",
    "Delimiter": "`enum { Brace, Paren, Bracket, None }`: the delimiter of a `Group`",
    "Span": "where code came from (comptime only): file, line and column",
    "ParseError": "`struct { span: Span, message: []u8 }` (comptime only): why `Tokens.parse` failed",
    "NodeKind": "the syntax class of an `Ast(K)` node: `Binary`, `Call`, `Name`, `Let`, `FnDecl`, ... "
                "(one per class of `charmi0/ast.py`)",
    "AstChild": "`enum { Expr(Ast(.Expr)), Stmt(Ast(.Stmt)), Block(Ast(.Block)), Item(Ast(.Item)), "
                "Type(Ast(.Type)), Pattern(Ast(.Pattern)) }` (comptime only): one of `node.children`",
    "CallNode": "`struct { callee: Ast(.Expr), args: []Ast(.Expr) }` (comptime only): `node.as_call()`",
    "BinaryNode": "`struct { op: Token, lhs: Ast(.Expr), rhs: Ast(.Expr) }` (comptime only): `node.as_binary()`",
    "FieldNode": "`struct { base: Ast(.Expr), name: Token }` (comptime only): `node.as_field()`",
}


def meta_members(name: str) -> list[tuple[str, str, bool]]:
    """(name, type or signature, is a method) of the API of a code type."""
    out: list[tuple[str, str, bool]] = []
    if name == "Tokens":
        for m in MC.TOKENS_METHODS:
            out.append((m[0], m[1], True))
    elif name == "Token":
        for f in MC.TOKEN_FIELDS:
            out.append((f[0], f[1], False))
        out.append(("to_text", "fn to_text(self: &Self) []u8", True))
    elif name == "Group":
        for f in MC.GROUP_FIELDS:
            out.append((f[0], f[1], False))
        out.append(("to_text", "fn to_text(self: &Self) []u8", True))
    elif name == "Span":
        for f in MC.SPAN_FIELDS:
            out.append((f[0], f[1], False))
    elif name == "Ast":
        for f in MC.AST_FIELDS:
            out.append((f[0], f[1], False))
        for m in MC.AST_METHODS:
            out.append((m[0], m[1], True))
    return out


def meta_hover(name: str) -> str:
    notes = [META_DOCS[name] + " (spec 6.4)"]
    members = meta_members(name)
    if len(members) > 0:
        lines: list[str] = []
        for m in members:
            if m[2]:
                lines.append("- `" + m[1] + "`")
            else:
                lines.append("- `" + m[0] + ": " + m[1] + "`")
        notes.append("members:\n" + "\n".join(lines))
    shown = name
    if name == "Ast":
        shown = "Ast(K)"
    return hover_markdown(shown, notes, None)


def meta_type_name(t: object) -> str:
    """The `META_DOCS` key of a code type (`Ast` for any `Ast(K)`), else ""."""
    if isinstance(t, T.AstType):
        return "Ast"
    if isinstance(t, T.MetaType):
        return t.name
    return ""


def meta_items(name: str) -> list[dict]:
    """Completion after `.` on a value of a code type (phase 4e)."""
    items: list[dict] = []
    for m in meta_members(name):
        kind = CK_METHOD if m[2] else CK_PROPERTY
        items.append({"label": m[0], "kind": kind, "detail": m[1], "documentation": "spec 6.4",
                      "sortText": "1" + m[0]})
    return items


def ast_kind_items() -> list[dict]:
    """`.Expr`, `.Stmt`, ... inside `Ast(` and `.parse(` (phase 4e)."""
    items: list[dict] = []
    for k in T.AST_KIND_NAMES:
        items.append({"label": k, "kind": CK_ENUM_MEMBER, "detail": "AstKind." + k, "sortText": "0" + k})
    return items


KIND_WORDS = {
    "fn": "function", "method": "method", "assoc_fn": "associated function",
    "extern_fn": "extern function", "struct": "struct", "enum": "enum", "union": "union", "interface": "interface",
    "field": "field", "variant": "variant", "const": "constant", "assoc_const": "associated constant",
    "param": "parameter", "let": "local", "var": "local (mutable)", "binding": "binding",
    "local_const": "local constant", "import": "import", "test": "test", "extern_block": "extern block",
    "module": "module", "item": "item",
}


def keywords() -> list[str]:
    try:
        from .. import lexer
        kws = getattr(lexer, "KEYWORDS", None)
        if kws:
            return sorted(kws)
    except Exception:
        pass
    return sorted(FALLBACK_KEYWORDS)


def primitives() -> dict:
    p = getattr(T, "PRIMITIVES", None)
    if isinstance(p, dict):
        return p
    return {}


# ---------------------------------------------------------------------------
# Text helpers


def squash(s: str, limit: int = 80) -> str:
    s = " ".join(s.split())
    if len(s) > limit:
        s = s[: limit - 3] + "..."
    return s


def node_text(idx: Index, node: object, limit: int = 80) -> str | None:
    span = getattr(node, "span", None)
    if span is None:
        return None
    return squash(idx.text[span.start:span.end], limit)


def type_str(ty: object) -> str | None:
    if ty is None or is_error_type(ty):
        return None
    try:
        return str(ty)
    except Exception:
        return None


def value_type_text(idx: Index, d: Def) -> str | None:
    if len(d.hir_types) > 1:
        # A local of an unrolled `comptime for` body: its type in each
        # iteration, at most 8 (phase 4c, decisions D-161).
        shown: list[str] = []
        for t0 in d.hir_types[:MAX_SHOWN_ITERATIONS]:
            shown.append(type_str(t0) or str(t0))
        text = " / ".join(shown)
        if len(d.hir_types) > MAX_SHOWN_ITERATIONS:
            text += " / ..."
        return text
    t = type_str(d.hir_type)
    if t is not None:
        return t
    if d.type_expr is not None:
        return node_text(idx, d.type_expr)
    td = idx.value_type_def(d)
    if td is not None:
        return td.name
    return None


def kind_of(idx: Index, d: Def) -> str | None:
    """``"linear"``/``"free"`` for a type def (spec 3: computed, never guessed)."""
    if d.ctype is not None:
        try:
            return "linear" if T.is_linear(d.ctype) else "free"
        except Exception:
            pass
    return "linear" if ast_is_linear(idx, d, set()) else "free"


def ast_is_linear(idx: Index, d: Def, visiting: set) -> bool:
    if d.kind not in TYPE_KINDS or id(d) in visiting:
        return False
    if bool(getattr(unparen(getattr(d.node, "value", None)), "is_linear", False)):
        return True
    visiting.add(id(d))
    for m in d.children:
        if m.kind in ("field", "variant") and m.type_expr is not None:
            if is_by_value(m.type_expr):
                td = idx.type_def_of_expr(m.type_expr)
                if td is not None and ast_is_linear(idx, td, visiting):
                    return True
    return False


def is_by_value(e: object) -> bool:
    e = unparen(e)
    return not (isinstance(e, A.Unary) and e.op in ("&", "&mut", "*")) and not isinstance(e, A.PtrType)


def is_linear_type(ty: object) -> bool:
    if ty is None or is_error_type(ty):
        return False
    try:
        return T.is_linear(ty)
    except Exception:
        return False


def fn_signature(idx: Index, d: Def) -> str:
    head, parts, tail = fn_signature_parts(idx, d)
    return head + ", ".join(parts) + tail


def fn_signature_parts(idx: Index, d: Def) -> tuple[str, list[str], str]:
    """``fn_signature`` split for signature help (phase 6a): the text up to
    and including ``(``, one entry per parameter (``...`` last for a
    variadic extern) and the text from ``)`` on."""
    fn = d.node
    hf = d.hfunc
    parts: list[str] = []
    params = list(getattr(fn, "params", []) or [])
    hparams = list(getattr(hf, "params", []) or []) if hf is not None else []
    i = 0
    while i < len(params):
        p = params[i]
        ty = None
        if i < len(hparams):
            hp = hparams[i]
            ty = type_str(getattr(hp, "ty", hp))  # HFunction: HLocal; HExtern: Type
        if ty is None:
            ty = node_text(idx, p.ty, 60) or "?"
        pre = "comptime " if getattr(p, "is_comptime", False) else ""
        if getattr(p, "rest", False):
            # A variadic macro parameter (phase 5.1c, D-292): as written.
            ty = ".." + (node_text(idx, p.ty, 60) or "?")
        parts.append(f"{pre}{p.name}: {ty}")
        i += 1
    if getattr(fn, "is_variadic", False):
        parts.append("...")
    ret = None
    if hf is not None:
        r = getattr(hf, "ret", None)
        if not (isinstance(r, T.VoidType) and getattr(fn, "ret", None) is None):
            ret = type_str(r)
    if ret is None and getattr(fn, "ret", None) is not None:
        ret = node_text(idx, fn.ret, 60)
    head = ""
    if getattr(fn, "is_pub", False):
        head += "pub "
    if d.kind == "extern_fn" or getattr(fn, "abi", None):
        # An extern declaration, or an item-level `extern "c" fn` callback
        # with a body (phase 6a, D-333).
        head += f'extern "{getattr(fn, "abi", None) or "c"}" '
    if getattr(fn, "is_unsafe", False):
        head += "unsafe "
    tail = ")"
    if ret:
        tail += " " + ret
    return f"{head}fn {d.name}(", parts, tail


def interface_decl_text(idx: Index, d: Def, max_members: int = 24) -> str:
    """An interface's hover (phase 4g, decisions D-194): its embedded
    interfaces and its own members' signatures, defaults marked."""
    val = unparen(getattr(d.node, "value", None))
    head = ""
    if getattr(d.node, "is_pub", False):
        head = "pub "
    lines = [f"{head}const {d.name} = interface {{"]
    n = 0
    for em in getattr(val, "embeds", []) or []:
        n += 1
        if n <= max_members:
            lines.append(f"    {node_text(idx, em, 60) or '?'},")
    for m in d.children:
        if m.kind not in ("method", "assoc_fn", "assoc_const"):
            continue
        n += 1
        if n > max_members:
            continue
        node = m.node
        if m.kind == "assoc_const":
            ty = node_text(idx, getattr(node, "ty", None), 60) or "?"
            line = f"    const {m.name}: {ty}"
            value = getattr(node, "value", None)
            if value is not None:
                line += " = " + (node_text(idx, value, 40) or "..") + "  // default"
            lines.append(line)
        else:
            line = "    " + fn_signature(idx, m)
            if getattr(node, "body", None) is not None:
                line += " { .. }  // default"
            lines.append(line)
    if n > max_members:
        lines.append(f"    // ... {n - max_members} more")
    lines.append("}")
    return "\n".join(lines)


def interface_of_member(d: Def) -> Def | None:
    """The interface def that declares ``d`` (a method or constant)."""
    if d.owner is not None and d.owner.kind == "interface":
        return d.owner
    return None


def type_decl_text(idx: Index, d: Def, max_members: int = 24) -> str:
    if d.kind == "interface":
        return interface_decl_text(idx, d, max_members)
    val = unparen(getattr(d.node, "value", None))
    head = ""
    if getattr(d.node, "is_pub", False):
        head = "pub "
    word = d.kind
    if bool(getattr(val, "is_linear", False)):
        word = "linear " + word
    tag = getattr(val, "tag_ty", None)
    if tag is not None:
        word += "(" + (node_text(idx, tag, 30) or "?") + ")"
    lines = [f"{head}const {d.name} = {word} {{"]
    n = 0
    for m in d.children:
        if m.kind == "field":
            n += 1
            if n <= max_members:
                ty = type_str(m.hir_type) or node_text(idx, m.type_expr, 60) or "?"
                pub = "pub " if m.is_pub else ""
                lines.append(f"    {pub}{m.name}: {ty},")
        elif m.kind == "variant":
            n += 1
            if n <= max_members:
                if m.type_expr is not None:
                    ty = type_str(m.hir_type) or node_text(idx, m.type_expr, 60) or "?"
                    lines.append(f"    {m.name}({ty}),")
                else:
                    lines.append(f"    {m.name},")
    if n > max_members:
        lines.append(f"    // ... {n - max_members} more")
    lines.append("}")
    return "\n".join(lines)


def const_text(idx: Index, d: Def) -> str:
    cv = d.const_value
    ty = None
    val = None
    if cv is not None:
        k = getattr(cv, "kind", None)
        if k == "int":
            ty = type_str(getattr(cv, "ty", None))
            val = str(getattr(cv, "int_value", ""))
        elif k == "float":
            ty = type_str(getattr(cv, "ty", None))
            val = repr(getattr(cv, "float_value", 0.0))
        elif k == "bool":
            ty = "bool"
            val = "true" if getattr(cv, "bool_value", False) else "false"
        elif k == "type":
            ty = "type"
            val = type_str(getattr(cv, "type_value", None))
        elif k == "value":
            # Any other comptime value (phase 4a): its evaluated value, an
            # aggregate shortened (`[256]u32 = [0, 1996959894, ...]`).
            cty = getattr(cv, "ty", None)
            ty = type_str(cty)
            if isinstance(cty, T.Type):
                val = squash(CT.display_text(getattr(cv, "value", None), cty, 4), 72)
    if ty is None and d.type_expr is not None:
        ty = node_text(idx, d.type_expr, 40)
    if val is None and d.init_expr is not None:
        val = node_text(idx, d.init_expr, 60)
    s = f"const {d.name}"
    if ty:
        s += f": {ty}"
    if val:
        s += f" = {val}"
    if getattr(d.node, "is_pub", False):
        s = "pub " + s
    return s


def def_code(idx: Index, d: Def) -> str:
    """The code line(s) shown in a hover / completion detail for ``d``."""
    k = d.kind
    if k in FN_KINDS:
        return fn_signature(idx, d)
    if k in TYPE_KINDS:
        return type_decl_text(idx, d)
    if k in ("const", "assoc_const"):
        return const_text(idx, d)
    if k == "local_const":
        return const_text(idx, d)
    if k == "field":
        ty = value_type_text(idx, d) or "?"
        owner = d.owner.name + "." if d.owner is not None else ""
        return f"{'pub ' if d.is_pub else ''}{owner}{d.name}: {ty}"
    if k == "variant":
        owner = d.owner.name + "." if d.owner is not None else ""
        if d.type_expr is not None:
            return f"{owner}{d.name}({type_str(d.hir_type) or node_text(idx, d.type_expr, 60)})"
        return f"{owner}{d.name}"
    if is_type_param(d):
        if d.constraint is not None:
            return f"comptime {d.name}: {d.constraint.name}"  # a constrained parameter (phase 4g)
        return f"comptime {d.name}: type"  # phase 4b
    if k in ("param", "let", "var", "binding"):
        ty = value_type_text(idx, d)
        word = {"param": "", "let": "let ", "var": "var ", "binding": "let "}[k]
        return f"{word}{d.name}: {ty}" if ty else f"{word}{d.name}"
    if k == "import":
        return node_text(idx, d.node, 120) or f"import {d.name}"
    if k == "extern_block":
        return d.name
    return d.name


def test_notes(d: Def) -> list[str]:
    """A `test` block (phase 5a, decisions D-211): what `charmi0 test` runs
    and the errors it may fail with (its inferred set)."""
    notes = ["a test: `charmi0 test` runs it in its own process; `build` and `run` ignore it"]
    ret = d.hir_type
    if isinstance(ret, T.EnumType) and T.is_result(ret):
        notes.append(f"returns `{type_str(ret) or ret}`")
    return notes


def satisfies_names(idx: Index, node: object) -> list[str]:
    """The interfaces a ``struct`` / ``enum`` type expression declares with
    ``@satisfies(..)``, as written (phase 5.1c, decisions D-294)."""
    out: list[str] = []
    for a in getattr(node, "attrs", []) or []:
        if getattr(a, "name", "") != "satisfies":
            continue
        for x in getattr(a, "args", []) or []:
            sp = getattr(x, "span", None)
            src = getattr(sp, "file", None)
            if sp is None or src is None:
                continue
            text = squash(src.text[sp.start:sp.end], 60)  # its own file's text (std's too)
            if text:
                out.append(text)
    return out


def def_notes(idx: Index, d: Def) -> list[str]:
    notes: list[str] = []
    k = d.kind
    if k == "test":
        return test_notes(d)
    iface = interface_of_member(d)
    if k in ("method", "assoc_fn", "assoc_const") and iface is not None:
        # An interface member (phase 4g): written with `Self`, the satisfying type.
        has_default = getattr(d.node, "body", None) is not None or (
            k == "assoc_const" and getattr(d.node, "value", None) is not None)
        what = "method" if k != "assoc_const" else "associated constant"
        if has_default:
            notes.append(f"default {what} of the interface `{iface.name}` (a type's own `{d.name}` wins)")
        else:
            notes.append(f"required {what} of the interface `{iface.name}`")
    elif k in ("method", "assoc_fn", "assoc_const") and d.owner is not None:
        notes.append(f"{KIND_WORDS[k]} of `{d.owner.name}`")
    if k == "interface":
        n = len(idx.all_members(d))
        names = [e.name for e in d.embed_defs]
        line = f"interface: {n} member{'' if n == 1 else 's'}; a type satisfies it by declaring them (spec 3.5)"
        notes.append(line)
        if names:
            notes.append("embeds " + ", ".join(f"`{x}`" for x in names))
    elif k in TYPE_KINDS:
        kind = kind_of(idx, d)
        declared = bool(getattr(unparen(getattr(d.node, "value", None)), "is_linear", False))
        if kind == "linear" and declared:
            notes.append("kind: **linear** — every value must be consumed exactly once")
        elif kind == "linear":
            notes.append("kind: **linear** (it contains a linear field) — every value must be "
                         "consumed exactly once")
        else:
            notes.append("kind: **free** — values may be copied and discarded implicitly")
        declared_ifaces = satisfies_names(idx, unparen(getattr(d.node, "value", None)))
        if declared_ifaces:
            # `@satisfies(..)` (phase 5.1c, decisions D-294).
            notes.append("satisfies (declared): " + ", ".join(f"`{n}`" for n in declared_ifaces))
        fns = [m.name for m in d.children if m.kind in ("method", "assoc_fn")]
        if fns:
            notes.append("associated fns: " + ", ".join(f"`{n}`" for n in fns))
        cl = c_layout_note(d.ctype)
        if cl is not None:
            notes.append(cl)
    if k in ("field", "variant") and d.owner is not None:
        owner_kind = kind_of(idx, d.owner)
        notes.append(f"{KIND_WORDS[k]} of {owner_kind} {d.owner.kind} `{d.owner.name}`")
    if k in LOCAL_KINDS or k == "field":
        if is_linear_type(d.hir_type):
            notes.append("linear value: must be consumed exactly once")
        if is_type_param(d) and d.constraint is not None:
            notes.append(f"type parameter satisfying `{d.constraint.name}`: in the body it has exactly "
                         f"`{d.constraint.name}`'s members (spec 3.5)")
        elif is_type_param(d):
            notes.append("type parameter: bound to a type argument in each instance (decisions D-145)")
        elif k == "param":
            notes.append("parameter")
        elif k == "var":
            notes.append("mutable local")
    return notes


def c_layout_note(ct: object) -> str | None:
    """A `@repr(c)` / packed struct's or a union's C layout (phase 6a,
    D-330..D-332): its size, alignment and each field's offset."""
    if not isinstance(ct, T.StructType):
        return None
    if not (ct.repr_c or ct.packed or ct.is_union):
        return None
    try:
        info = T.struct_layout_info(ct)
    except Exception:
        return None
    if info.size < 0 or len(info.offsets) != len(ct.fields):
        return None
    word = "union" if ct.is_union else ("packed" if ct.packed else "`@repr(c)`")
    parts = [f"`{f.name}` @{info.offsets[k]}" for k, f in enumerate(ct.fields[:MAX_LAYOUT_FIELDS])]
    if len(ct.fields) > MAX_LAYOUT_FIELDS:
        parts.append(f"... {len(ct.fields) - MAX_LAYOUT_FIELDS} more")
    line = f"C layout ({word}): size {info.size}, align {info.align}"
    if parts:
        line += "; offsets " + ", ".join(parts)
    return line


# A C-layout hover note lists at most this many field offsets (phase 6a).
MAX_LAYOUT_FIELDS = 16


# A generic's hover lists at most this many of its instances (phase 4b).
MAX_HOVER_INSTANCES = 8


def constructed_type_text(ty: object) -> str:
    """A type made by a type-constructor call (phase 4b, decisions D-146):
    the struct or enum with its fields / variants at their concrete types
    (``struct Pair(i32, u8) { first: i32, second: u8 }``)."""
    name = type_str(ty) or "?"
    if isinstance(ty, T.StructType):
        word = "linear struct" if ty.declared_linear else "struct"
        parts: list[str] = []
        for f in ty.fields:
            if len(parts) == 12:
                parts.append("...")
                break
            parts.append(f"{f.name}: {type_str(f.ty) or '?'}")
        return f"{word} {name} {{ " + ", ".join(parts) + " }" if parts else f"{word} {name} {{}}"
    if isinstance(ty, T.EnumType):
        word = "linear enum" if ty.declared_linear else "enum"
        vparts: list[str] = []
        for v in ty.variants:
            if len(vparts) == 12:
                vparts.append("...")
                break
            if v.payload is not None:
                vparts.append(f"{v.name}({type_str(v.payload) or '?'})")
            else:
                vparts.append(v.name)
        return f"{word} {name} {{ " + ", ".join(vparts) + " }"
    return name


def constructed_notes(ty: object) -> list[str]:
    if is_linear_type(ty):
        return ["kind: **linear** (computed from its contents) — every value must be consumed exactly once"]
    return ["kind: **free** — values may be copied and discarded implicitly"]


def is_generic_def(d: Def) -> bool:
    """A fn declared with ``comptime`` parameters: only its instances
    have HIR (phase 4a, 4b)."""
    for p in list(getattr(d.node, "params", []) or []):
        if getattr(p, "is_comptime", False):
            return True
    return False


def instance_notes(idx: Index, d: Def) -> list[str]:
    """Up to ``MAX_HOVER_INSTANCES`` instances of the generic ``d``."""
    node = d.node
    span = getattr(node, "span", None)
    if span is None:
        return []
    insts = idx.instances_of.get((span.start, span.end), [])
    if not insts:
        return []
    shown = ", ".join("`" + x + "`" for x in insts[:MAX_HOVER_INSTANCES])
    more = len(insts) - MAX_HOVER_INSTANCES
    if more > 0:
        shown += f", and {more} more"
    word = "instance" if len(insts) == 1 else "instances"
    return [f"{word}: {shown}"]


def body_instance_note(idx: Index, offset: int) -> str | None:
    """The instance whose HIR the hovers in a generic's body show (phase
    4b): "in instance `max(T = i32)`"; None in a pre-checked body (its
    types are the parameters themselves) or a non-generic one."""
    fr = idx.fn_at(offset)
    while fr is not None:
        fd = fr.fn
        node = getattr(fd, "node", None) if fd is not None else None
        span = getattr(node, "span", None)
        if span is not None:
            text = idx.body_instance.get((span.start, span.end))
            if text is not None:
                return f"in instance `{text}`"
        break
    return None


def hover_markdown(code: str, notes: list[str], doc: str | None) -> str:
    out = "```charmi\n" + code + "\n```"
    if notes:
        out += "\n\n" + "  \n".join(notes)
    if doc:
        out += "\n\n---\n\n" + doc
    return out


# ---------------------------------------------------------------------------
# Hover / definition / references / rename / highlights


def word_at(text: str, offset: int) -> tuple[int, int] | None:
    n = len(text)
    s = offset
    while s > 0 and (text[s - 1].isalnum() or text[s - 1] == "_") and text[s - 1].isascii():
        s -= 1
    e = offset
    while e < n and (text[e].isalnum() or text[e] == "_") and text[e].isascii():
        e += 1
    if s == e:
        return None
    if not IDENT_RE.fullmatch(text[s:e]):
        return None
    return s, e


def follow(idx: Index, d: Def) -> tuple[Index, Def]:
    """The index and def to describe for ``d``: an import's target, and an
    external def's own module (phase 2.1); else ``d`` itself."""
    if d.kind == "import" and d.target is not None:
        d = d.target
    prog = idx.program
    if d.is_external and d.kind != "module" and prog is not None:
        hit = prog.resolve(d)
        if hit is not None:
            return hit
    return idx, d


def module_hover(d: Def) -> str:
    notes = [f"file `{d.path}`"]
    return hover_markdown(f"module {d.module_path or d.name}", notes, None)


COALESCE_DOC = ("option default `opt ?? alt` (spec 5.1): the payload of `opt` when it is `Some`, "
                "otherwise `alt`, which is evaluated only then")


def coalesce_hover(idx: Index, op: tuple[int, int]) -> str:
    """Hover text of a ``??`` operator (phase 2.2, decisions D-111): the
    operand and result types when sema typed it."""
    notes = [COALESCE_DOC]
    types = idx.coalesce_types.get(op)
    if types is None:
        return hover_markdown("??", notes, None)
    lt, rt, res = types
    ls = type_str(lt)
    rs = type_str(rt)
    out = type_str(res)
    if ls is None or rs is None or out is None:
        return hover_markdown("??", notes, None)
    notes.append(f"result: `{out}`")
    if isinstance(rt, T.NeverType):
        notes.append("the right-hand side leaves (`return`, `break`, `continue`) when `opt` is `None`")
    elif T.is_option(res):
        notes.append("the right-hand side is an option too, so the result is one (`a ?? b ?? c` chains)")
    if is_linear_type(lt):
        notes.append("`opt` is consumed: its linear payload is moved out")
    return hover_markdown(f"{ls} ?? {rs}", notes, None)


PIPE_DOC = ("pipeline `lhs |> rhs` (spec 2, Pipelines): evaluates `lhs` once, then `rhs`, in which every `_` "
            "is that value; the result is the value of `rhs`")


def short_source(idx: Index, span: tuple[int, int]) -> str:
    """The source text of ``span`` on one line, or ``...`` when long."""
    text = idx.text[span[0]:span[1]]
    if "\n" in text or len(text) > 40:
        return "..."
    return text


def literal_text(lit: object) -> str:
    """The value of a constant topic (an ``HIntLit`` / ``HFloatLit`` /
    ``HBoolLit``) as source text."""
    v = getattr(lit, "value", None)
    if isinstance(v, bool):
        return "true" if v else "false"
    if isinstance(v, int) and getattr(lit, "is_char", False) and 32 <= v < 127 and v != 39 and v != 92:
        return "'" + chr(v) + "'"
    return str(v)


def is_untyped(ty: object) -> bool:
    """``comptime_int`` / ``comptime_float``: an untyped constant."""
    return type_str(ty) in ("comptime_int", "comptime_float")


def pipe_types_of(idx: Index, op: tuple[int, int]) -> tuple[object, object]:
    """(topic type, result type) of the pipeline at ``op`` (D-133): a
    constant topic's type (D-134), else its hidden local's, else -- no HIR
    block -- from its `_`s; the result from the HIR block or the right-hand
    side."""
    types = idx.pipe_types.get(op)
    const = idx.pipe_constants.get(op)
    topic_ty = None
    res = None
    if types is not None:
        topic_ty = types[0]
        res = types[1]
    if const is not None:
        topic_ty = getattr(const, "ty", None)
    if topic_ty is None:
        uses = idx.topic_uses(op)
        if len(uses) > 0:
            topic_ty = idx.type_of_span(uses[0][0], uses[0][1])
    parts = idx.pipe_parts.get(op)
    if res is None and parts is not None:
        res = idx.type_of_span(parts[1][0], parts[1][1])
    return (topic_ty, res)


def constant_note(idx: Index, op: tuple[int, int]) -> str | None:
    """What a constant topic is (D-133, D-134): the literal, or the constant
    expression and the value it folds to."""
    parts = idx.pipe_parts.get(op)
    if parts is None:
        return None
    src = short_source(idx, parts[0])
    const = idx.pipe_constants.get(op)
    if const is None:
        if op in idx.pipe_literal:
            return f"`_` is the literal `{src}` (a constant at every use)"
        return None
    val = literal_text(const)
    if src == val:
        return f"`_` is the literal `{src}` (a constant at every use)"
    return f"`_` is the constant `{src}` = `{val}` (a constant at every use)"


def pipe_hover(idx: Index, op: tuple[int, int]) -> str:
    """Hover text of a ``|>`` operator (phase 2.3, decisions D-133): what it
    does, and the topic and result types when sema typed them."""
    notes = [PIPE_DOC]
    cn = constant_note(idx, op)
    if cn is not None:
        notes.append(cn)
    if not idx.has_hir:
        return hover_markdown("|>", notes, None)
    tt, res = pipe_types_of(idx, op)
    ts = type_str(tt)
    rs = type_str(res)
    if ts is None or rs is None:
        return hover_markdown("|>", notes, None)
    n = len(idx.topic_uses(op))
    notes.append(f"`_`: `{ts}` ({n} use{'' if n == 1 else 's'}); result: `{rs}`")
    if is_linear_type(tt):
        notes.append("`_` is linear: the right-hand side must consume it exactly once")
    return hover_markdown(f"{ts} |> {rs}", notes, None)


def topic_type(idx: Index, ref: tuple[int, int]) -> object:
    """The type of the topic ``_`` at ``ref``: a constant topic's (D-134),
    else its pipeline's hidden local's.  A ``_`` may also be the span of an
    adjustment (the auto-borrow of a receiver ``_.f()``), so its own HIR
    type is only the fallback (D-133)."""
    op = idx.topic_refs[ref]
    const = idx.pipe_constants.get(op)
    if const is not None:
        return getattr(const, "ty", None)
    types = idx.pipe_types.get(op)
    if types is not None and types[0] is not None:
        return types[0]
    return idx.type_of_span(ref[0], ref[1])


def topic_hover(idx: Index, ref: tuple[int, int]) -> str:
    """Hover text of a ``_`` in a pipeline's right-hand side (D-133): the
    topic's type and which pipeline it belongs to."""
    op = idx.topic_refs[ref]
    ty = topic_type(idx, ref)
    line = idx.text.count("\n", 0, op[0]) + 1
    notes = []
    parts = idx.pipe_parts.get(op)
    if parts is not None:
        notes.append(f"the value of the pipeline `{short_source(idx, parts[0])} |> ...` (line {line})")
    if is_linear_type(ty):
        notes.append("linear value: the right-hand side must consume it exactly once")
    ts = type_str(ty)
    const = idx.pipe_constants.get(op)
    if const is not None:
        # A constant topic (D-134): its value, and its type unless untyped.
        notes.append("a constant: every `_` is this value (decisions D-133, D-134)")
        if ts is None or is_untyped(ty):
            if ts is not None:
                notes.append(f"untyped (`{ts}`): it takes the type each use needs")
            return hover_markdown("_ = " + literal_text(const), notes, None)
        return hover_markdown("_: " + ts + " = " + literal_text(const), notes, None)
    if ts is None:
        if op in idx.pipe_literal and parts is not None:
            notes.append("a literal: every `_` is this constant (decisions D-133)")
            return hover_markdown("_ = " + short_source(idx, parts[0]), notes, None)
        return hover_markdown("_", notes, None)
    return hover_markdown("_: " + ts, notes, None)


def unrolled_notes(d: Def) -> list[str]:
    """Hover notes of a local of an unrolled `comptime for`: its type in
    each iteration, or -- the loop pattern's name -- the iterations' values
    (phase 4c, decisions D-161)."""
    out: list[str] = []
    if len(d.hir_types) > 1:
        names: list[str] = []
        for t in d.hir_types[:MAX_SHOWN_ITERATIONS]:
            names.append("`" + (type_str(t) or str(t)) + "`")
        more = "" if len(d.hir_types) <= MAX_SHOWN_ITERATIONS else f", ... ({len(d.hir_types)} types)"
        out.append("in the `comptime for` iterations: " + ", ".join(names) + more)
    if len(d.unroll_labels) > 0:
        shown: list[str] = []
        for label in d.unroll_labels[:MAX_SHOWN_ITERATIONS]:
            shown.append("`" + label + "`")
        more = ""
        if len(d.unroll_labels) > MAX_SHOWN_ITERATIONS:
            more = f", ... ({len(d.unroll_labels)} iterations)"
        out.append("a constant of each `comptime for` iteration: " + ", ".join(shown) + more)
    return out


def reflect_hover(uses: list[tuple[object, str, str]]) -> str:
    """A reflection member (phase 4c, decisions D-154): its type and value
    -- ``usize = 8`` -- or, for a member answered several times (instances,
    `comptime for` iterations), each distinct answer."""
    first_ty, member, text = uses[0]
    rtype = RF.MEMBER_TYPES.get(member, "")
    if member in RF.FLOAT_ONLY_MEMBERS or (member == "MAX" and isinstance(first_ty, T.FloatType)):
        rtype = type_str(first_ty) or str(first_ty)  # `f64.INF` is an `f64` (phase 5g, D-267)
    shown: list[str] = []
    for (ty, _m, value) in uses:
        line = f"`{type_str(ty) or ty}.{member}`"
        if value != "":
            line += f" = {value}"
        if line not in shown:
            shown.append(line)
    code = rtype
    notes: list[str] = []
    if len(shown) == 1 and text != "" and member not in ("fields", "variants", "decls"):
        code = f"{rtype} = {text}"
    elif len(shown) == 1 and text != "":
        notes.append(text)
    notes.append(f"reflection member `{member}` of `{type_str(first_ty) or first_ty}` (spec 3.2)")
    if len(shown) > 1:
        notes.append("answered for each instance or `comptime for` iteration:")
        for line in shown[:MAX_SHOWN_ITERATIONS]:
            notes.append(line)
        if len(shown) > MAX_SHOWN_ITERATIONS:
            notes.append(f"... and {len(shown) - MAX_SHOWN_ITERATIONS} more")
    return hover_markdown(code, notes, None)


def embed_hover(idx: Index, node: A.BuiltinCall) -> str:
    """``@embed_file("path")`` (phase 4d, D-167): its type ``&[N]u8`` and
    the file it read; the signature when sema did not embed it."""
    doc = "`@embed_file(\"path\")`: the bytes of a file, read by the compiler, as a constant (spec 6.1)"
    got = idx.embed_uses.get((node.span.start, node.span.end))
    if got is None:
        return hover_markdown("@embed_file(\"path\") &[N]u8", [doc, "not embedded here"], None)
    ty, printed, real = got
    size = "?"
    if isinstance(ty, T.RefType) and isinstance(ty.pointee, T.ArrayType):
        n = ty.pointee.length
        size = f"{n} byte{'' if n == 1 else 's'}"
    notes = [doc, f"embeds `{printed}` ({size})"]
    if real != os.path.abspath(printed):
        notes.append(f"real path: `{real}`")
    return hover_markdown(type_str(ty) or str(ty), notes, None)


def builtin_hover(idx: Index, node: A.BuiltinCall) -> str | None:
    """``@This()`` (the type it names, with its kind),
    ``@compile_error(msg)`` (its message) (phase 4c, D-157, D-158) and
    ``@embed_file("path")`` (its type and file, phase 4d)."""
    key = (node.span.start, node.span.end)
    if node.name == "embed_file":
        return embed_hover(idx, node)
    if node.name == "This":
        t = idx.this_types.get(key)
        notes = ["`@This()`: the innermost enclosing `struct` / `enum` type expression, like `Self` (spec 6.3)"]
        if t is None:
            return hover_markdown("@This()", notes, None)
        kind = RF.kind_name(t) if isinstance(t, T.Type) else ""
        word = kind.lower() if kind in ("Struct", "Enum") else "type"
        if isinstance(t, T.Type) and T.is_linear(t):
            word = "linear " + word
        return hover_markdown(f"{word} {type_str(t) or t}", notes + [f"kind: `TypeKind.{kind}`"], None)
    if node.name == "compile_error":
        msg = idx.compile_errors.get(key)
        notes = ["`@compile_error(msg)`: fails compilation with `msg` when it is evaluated (spec 6.1)"]
        if msg is not None:
            return hover_markdown("@compile_error(\"" + msg + "\")", notes + ["evaluated here: error C011"], None)
        lit = ""
        if len(node.args) == 1 and isinstance(node.args[0], A.StrLit):
            lit = node.args[0].value.decode("utf-8", "replace")
            return hover_markdown("@compile_error(\"" + lit + "\")", notes + ["not evaluated here"], None)
        return hover_markdown("@compile_error(msg)", notes, None)
    if node.name == "type_of":
        # Phase 5e (D-249): the type `@type_of(e)` named here.
        got = idx.tuple_types.get(key)
        notes = ["`@type_of(e)`: the type of `e`, checked without evaluating it (nothing is moved or borrowed)"]
        if got is not None:
            return hover_markdown("type " + (type_str(got[0]) or str(got[0])), notes, None)
    for name, sig, doc in BUILTINS:
        if name == node.name:
            return hover_markdown(sig, [doc], None)
    return None


FMT_SIGNATURE = "pub fn fmt(comptime f: []u8, comptime args: ..Ast(.Expr)) Tokens"


def unescape_charmi(lit: str) -> str:
    """The text of a Charmi string literal's token text (``"a\\n"``):
    the common escapes only (hover text, not code)."""
    body = lit[1:-1] if len(lit) >= 2 else lit
    out: list[str] = []
    i = 0
    while i < len(body):
        c = body[i]
        if c == "\\" and i + 1 < len(body):
            d = body[i + 1]
            if d == "n":
                out.append("\n")
            elif d == "t":
                out.append("\t")
            elif d == "u" and i + 2 < len(body) and body[i + 2] == "{":
                j = body.find("}", i + 3)
                if j > 0:
                    try:
                        out.append(chr(int(body[i + 3:j], 16)))
                    except ValueError:
                        out.append("?")
                    i = j + 1
                    continue
            else:
                out.append(d)
            i += 2
            continue
        out.append(c)
        i += 1
    return "".join(out)


def fmt_placeholders(f: str) -> list[str]:
    """The placeholders of a `fmt` format string, as written (``{}``,
    ``{:>8.3}``); ``{{`` / ``}}`` are text."""
    out: list[str] = []
    i = 0
    while i < len(f):
        if f.startswith("{{", i) or f.startswith("}}", i):
            i += 2
            continue
        if f[i] == "{":
            j = f.find("}", i)
            if j < 0:
                break
            out.append(f[i:j + 1])
            i = j + 1
            continue
        i += 1
    return out


def fmt_hover_notes(idx: "Index", m: tuple[int, int, str, str]) -> list[str]:
    """For a `std.str.fmt` call (phase 5e, D-252): each placeholder with
    the type of its argument, read from the `Formatted` type the call
    made."""
    text = m[3]
    k = text.find("format . check ( ")
    if k < 0:
        return []
    start = k + len("format . check ( ")
    end = text.find('" , ', start)
    if end < 0:
        return []
    f = unescape_charmi(text[start:end + 1])
    args: list[object] = []
    for ty in idx.macro_types.get(m[0], []):
        if isinstance(ty, T.TupleType):
            args = list(ty.elems)
    lines: list[str] = []
    for i, ph in enumerate(fmt_placeholders(f)):
        at = type_str(args[i]) if i < len(args) else None
        lines.append(f"placeholder {i + 1} `{ph}`" + (f": `{at}`" if at else ""))
    return lines


def macro_hover(m: tuple[int, int, str, str], idx: "Index | None" = None) -> str:
    """A macro call (phase 4f, decisions D-189): the macro's signature and
    the code its expansion spliced here (pretty-printed tokens, cut); for
    `std.str.fmt`, its placeholders and their argument types too."""
    text = m[3]
    if len(text) > 300:
        text = text[0:297] + "..."
    head = "```charmi\n" + m[2] + "\n```\n\n"
    if idx is not None and m[2] == FMT_SIGNATURE:
        notes = fmt_hover_notes(idx, m)
        if len(notes) > 0:
            head = head + "\n\n".join(notes) + "\n\n"
    made = ""
    if idx is not None and m[0] in idx.macro_unsafe:
        made = "\n\n" + "\n\n".join(["This call " + n for n in idx.macro_unsafe[m[0]]])
    return head + "expands to:\n\n```charmi\n" + text + "\n```" + made


# The built-in methods of integer and float values, and the associated
# functions of the numeric types (phase 5g, decisions D-268, D-269): name ->
# (signature, one-line doc, receiver kinds "int" / "float").
NUMERIC_METHODS: dict[str, tuple[str, str, str]] = {
    "bit_cast": ("bit_cast(U) U", "the bits of an integer or float read as an integer or float `U` of the same "
                                  "size; safe, every bit pattern is valid (spec 9.6, D-268)", "int float"),
    "truncate": ("truncate(U) U", "wraps modulo 2^bits(U) (spec 5.2)", "int"),
    "checked_add": ("checked_add(b) ?T", "None on overflow (spec 5.2)", "int"),
    "checked_sub": ("checked_sub(b) ?T", "None on overflow (spec 5.2)", "int"),
    "checked_mul": ("checked_mul(b) ?T", "None on overflow (spec 5.2)", "int"),
    "checked_div": ("checked_div(b) ?T", "None for 0 and for MIN / -1 (spec 5.2)", "int"),
    "checked_rem": ("checked_rem(b) ?T", "None for 0 and for MIN % -1 (spec 5.2)", "int"),
    "saturating_add": ("saturating_add(b) T", "clamps at the type's bounds (D-116)", "int"),
    "saturating_sub": ("saturating_sub(b) T", "clamps at the type's bounds (D-116)", "int"),
    "saturating_mul": ("saturating_mul(b) T", "clamps at the type's bounds (D-116)", "int"),
    "shl_wrapping": ("shl_wrapping(n) T", "shifts by `n` masked to the bit width (D-116)", "int"),
    "shr_wrapping": ("shr_wrapping(n) T", "shifts by `n` masked to the bit width (D-116)", "int"),
    "min": ("min(b) T", "the smaller operand (D-116)", "int"),
    "max": ("max(b) T", "the larger operand (D-116)", "int"),
    "clamp": ("clamp(lo, hi) T", "limited to [lo, hi] (D-116)", "int"),
}
NUMERIC_STATICS: dict[str, tuple[str, str, str]] = {
    "try_from": ("try_from(x) ?U", "`x` as a `U`, None unless exactly representable; integers and floats (5.2, D-269)",
                 "int float"),
    "round_from": ("round_from(x) F", "an integer or float rounded to the nearest `F` (ties to even, overflow to "
                                      "infinity); never fails (D-269)", "float"),
}


# The built-in members of `Vector(N, T)` (phase 5.3, spec 3.6, decisions
# D-319): name -> (signature, one-line doc).  `V` is the vector type, `T` its
# lane type, `M` the mask `Vector(N, bool)`; which names a value has is
# reflect.py's `vector_value_members` (by lane type).
VECTOR_MEMBER_DOCS: dict[str, tuple[str, str]] = {
    "splat": ("V.splat(x: T) V", "every lane `x`"),
    "from_array": ("V.from_array(a: [N]T) V", "the lanes of an array"),
    "load": ("V.load(xs: []T, at: usize) ?V", "`xs[at..at + N]`, or None past the end of `xs`"),
    "load_unchecked": ("V.load_unchecked(xs: []T, at: usize) V", "unsafe: `at + N <= xs.len` is the caller's proof"),
    "try_from": ("V.try_from(v: Vector(N, U)) ?V", "every lane converted exactly, else None (a NaN lane is None)"),
    "Index": ("V.Index", "`Range(usize, 0, N - 1)`: a lane index that needs no proof"),
    "to_array": ("to_array() [N]T", "the lanes as an array"),
    "get": ("get(i: usize) ?T", "lane `i`, or None when `i >= N`"),
    "shuffle": ("shuffle(b: V, idx: [M]u32) Vector(M, T)", "lanes of `self` (indices below N) and `b` (N to "
                                                              "2N - 1); the indices are constants"),
    "swizzle": ("swizzle(idx: [M]u32) Vector(M, T)", "lanes of `self` picked by constant indices"),
    "store": ("store(xs: []mut T, at: usize) bool", "writes the lanes to `xs[at..at + N]`; false (nothing written) "
                                                    "past the end"),
    "store_unchecked": ("store_unchecked(xs: []mut T, at: usize) void", "unsafe: `at + N <= xs.len` is the caller's "
                                                                        "proof"),
    "bit_cast": ("bit_cast(U) U", "the same bits as another vector or scalar of the same size"),
    "truncate": ("truncate(U) Vector(N, U)", "each lane wrapped to a narrower integer type"),
    "checked_add": ("checked_add(b: V) ?V", "None when some lane overflows"),
    "checked_sub": ("checked_sub(b: V) ?V", "None when some lane overflows"),
    "checked_mul": ("checked_mul(b: V) ?V", "None when some lane overflows"),
    "checked_div": ("checked_div(b: V) ?V", "None when some lane divides by 0 or is MIN / -1"),
    "checked_rem": ("checked_rem(b: V) ?V", "None when some lane divides by 0 or is MIN % -1"),
    "saturating_add": ("saturating_add(b: V) V", "lane-wise, clamped at the lane type's bounds"),
    "saturating_sub": ("saturating_sub(b: V) V", "lane-wise, clamped at the lane type's bounds"),
    "saturating_mul": ("saturating_mul(b: V) V", "lane-wise, clamped at the lane type's bounds"),
    "shl_wrapping": ("shl_wrapping(n: V) V", "lane-wise shift by `n` masked to the lane width"),
    "shr_wrapping": ("shr_wrapping(n: V) V", "lane-wise shift by `n` masked to the lane width"),
    "min": ("min(b: V) V", "the lane-wise smaller"),
    "max": ("max(b: V) V", "the lane-wise larger"),
    "clamp": ("clamp(lo: V, hi: V) V", "each lane limited to [lo, hi]"),
    "count_ones": ("count_ones() V", "set bits per lane"),
    "leading_zeros": ("leading_zeros() V", "leading zero bits per lane"),
    "trailing_zeros": ("trailing_zeros() V", "trailing zero bits per lane"),
    "byte_swap": ("byte_swap() V", "bytes of each lane reversed"),
    "reverse_bits": ("reverse_bits() V", "bits of each lane reversed"),
    "reduce_add_wrapping": ("reduce_add_wrapping() T", "the wrapping sum of the lanes"),
    "reduce_mul_wrapping": ("reduce_mul_wrapping() T", "the wrapping product of the lanes"),
    "reduce_min": ("reduce_min() T", "the smallest lane"),
    "reduce_max": ("reduce_max() T", "the largest lane"),
    "reduce_and": ("reduce_and() T", "the lanes AND-ed"),
    "reduce_or": ("reduce_or() T", "the lanes OR-ed"),
    "reduce_xor": ("reduce_xor() T", "the lanes XOR-ed"),
    "sqrt": ("sqrt() V", "IEEE square root per lane"),
    "floor": ("floor() V", "per lane"),
    "ceil": ("ceil() V", "per lane"),
    "trunc": ("trunc() V", "per lane"),
    "round": ("round() V", "per lane, ties away from zero"),
    "round_even": ("round_even() V", "per lane, ties to even"),
    "abs": ("abs() V", "per lane"),
    "copysign": ("copysign(b: V) V", "the magnitude of `self` with the sign of `b`, per lane"),
    "minimum": ("minimum(b: V) V", "IEEE 754-2019 minimum per lane (a NaN wins, -0.0 < 0.0)"),
    "maximum": ("maximum(b: V) V", "IEEE 754-2019 maximum per lane"),
    "fma": ("fma(b: V, c: V) V", "`self * b + c` rounded once, per lane"),
    "reduce_add": ("reduce_add() T", "the lanes added in order from -0.0 (no reassociation)"),
    "reduce_mul": ("reduce_mul() T", "the lanes multiplied in order"),
    "reduce_minimum": ("reduce_minimum() T", "the IEEE minimum of the lanes"),
    "reduce_maximum": ("reduce_maximum() T", "the IEEE maximum of the lanes"),
    "select": ("select(a: Vector(N, T), b: Vector(N, T)) Vector(N, T)", "lane k of `a` where this mask is true, "
                                                                          "else of `b`"),
    "all": ("all() bool", "every lane is true"),
    "any": ("any() bool", "some lane is true"),
    "count": ("count() Range(u32, 0, N + 1)", "how many lanes are true"),
    "to_bits": ("to_bits() uN", "lane k is bit k (an unsigned integer of at least N bits)"),
}


def vector_of(t: object) -> T.VectorType | None:
    """The vector type of ``t`` (through references and an Option), if any."""
    n = 0
    while isinstance(t, T.RefType) and n < 16:
        t = t.pointee
        n += 1
    if isinstance(t, T.EnumType) and T.is_option(t):
        for v in t.variants:
            if v.payload is not None:
                t = v.payload
    if isinstance(t, T.VectorType):
        return t
    return None


def vector_method_items(ty: T.VectorType) -> list[dict]:
    """Method completion for a vector value (phase 5.3)."""
    out: list[dict] = []
    for name in RF.vector_value_members(ty):
        sig, doc = VECTOR_MEMBER_DOCS.get(name, (name + "()", ""))
        out.append({"label": name, "kind": CK_METHOD, "detail": sig, "documentation": doc, "sortText": "1" + name})
    return out


def vector_member_hover(idx: Index, offset: int) -> tuple[int, int, str] | None:
    """Hover on a vector member: `reduce_add` in `v.reduce_add()` (the
    receiver's type says it is a vector) and `splat` in `V.splat(x)` (the
    call makes a vector): the signature, the vector type and one line."""
    w = word_at(idx.text, offset)
    if w is None:
        return None
    name = idx.text[w[0]:w[1]]
    if name not in VECTOR_MEMBER_DOCS:
        return None
    k = w[0] - 1
    while k >= 0 and idx.text[k] in " \t":
        k -= 1
    if k < 1 or idx.text[k] != ".":
        return None
    vt: T.VectorType | None = None
    if name in RF.VECTOR_TYPE_MEMBERS:
        made = idx.type_at(w[0])
        if made is not None:
            vt = vector_of(made[2])
    if vt is None:
        recv = idx.type_at(k - 1)
        if recv is not None and recv[1] <= k:
            vt = vector_of(recv[2])
        if vt is not None and name not in RF.vector_value_members(vt) and name not in RF.VECTOR_TYPE_MEMBERS:
            return None
    if vt is None:
        return None
    sig, doc = VECTOR_MEMBER_DOCS[name]
    return (w[0], w[1], hover_markdown(sig, [doc + " (spec 3.6)", "member of `" + str(vt) + "`"], None))


def numeric_method_items(ty: T.Type) -> list[dict]:
    """Method completion for an integer or float value (phase 5g)."""
    kind = "int" if isinstance(ty, T.IntType) else "float"
    out: list[dict] = []
    for name, (sig, doc, kinds) in NUMERIC_METHODS.items():
        if kind in kinds.split(" "):
            out.append({"label": name, "kind": CK_METHOD, "detail": sig, "documentation": doc,
                        "sortText": "1" + name})
    return out


def numeric_static_items(ty: T.Type) -> list[dict]:
    """`u8.try_from(x)`, `f64.round_from(x)`: the associated functions of a
    numeric type (phase 5g)."""
    kind = "int" if isinstance(ty, T.IntType) else "float"
    out: list[dict] = []
    for name, (sig, doc, kinds) in NUMERIC_STATICS.items():
        if kind in kinds.split(" "):
            out.append({"label": name, "kind": CK_FUNCTION, "detail": f"{ty}.{sig}", "documentation": doc,
                        "sortText": "1" + name})
    return out


def numeric_method_hover(idx: Index, offset: int) -> tuple[int, int, str] | None:
    """Hover on `bit_cast` in `x.bit_cast(u32)`, on `try_from` in
    `i32.try_from(f)` and on `round_from`: the signature and one line."""
    w = word_at(idx.text, offset)
    if w is None:
        return None
    name = idx.text[w[0]:w[1]]
    k = w[0] - 1
    while k >= 0 and idx.text[k] in " \t":
        k -= 1
    if k < 0 or idx.text[k] != ".":
        return None
    if name in NUMERIC_STATICS:
        sig, doc, _kinds = NUMERIC_STATICS[name]
        return (w[0], w[1], hover_markdown(sig, [doc], None))
    if name in NUMERIC_METHODS:
        sig, doc, _kinds = NUMERIC_METHODS[name]
        return (w[0], w[1], hover_markdown(sig, [doc], None))
    return None


def hover(idx: Index, li: LineIndex, offset: int) -> dict | None:
    mc = idx.macro_at(offset)
    if mc is not None:
        return {"contents": {"kind": "markdown", "value": macro_hover(mc, idx)}, "range": li.range_of(mc[0], mc[1])}
    anode = idx.attr_at(offset)
    if anode is not None:
        amd = attribute_hover(idx, anode)
        if amd is not None:
            end = anode.span.start + 1 + len(anode.name)
            return {"contents": {"kind": "markdown", "value": amd}, "range": li.range_of(anode.span.start, end)}
    bnode = idx.builtin_at(offset)
    if bnode is not None:
        bmd = builtin_hover(idx, bnode)
        if bmd is not None:
            end = bnode.span.start + 1 + len(bnode.name)
            if bnode.name == "This":
                end = bnode.span.end
            return {"contents": {"kind": "markdown", "value": bmd}, "range": li.range_of(bnode.span.start, end)}
    rm = idx.reflect_at(offset)
    if rm is not None:
        return {"contents": {"kind": "markdown", "value": reflect_hover(rm[2])}, "range": li.range_of(rm[0], rm[1])}
    op = idx.coalesce_at(offset)
    if op is not None:
        md = coalesce_hover(idx, op)
        return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(op[0], op[1])}
    pop = idx.pipe_at(offset)
    if pop is not None:
        md = pipe_hover(idx, pop)
        return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(pop[0], pop[1])}
    ref = idx.topic_at(offset)
    if ref is not None:
        md = topic_hover(idx, ref)
        return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(ref[0], ref[1])}
    ed = errdefer_at(idx, offset)
    if ed is not None:
        return {"contents": {"kind": "markdown", "value": ed[2]}, "range": li.range_of(ed[0], ed[1])}
    lconv = ldyn_conversion_at(idx, offset)
    if lconv is not None:
        return {"contents": {"kind": "markdown", "value": lconv[2]}, "range": li.range_of(lconv[0], lconv[1])}
    conv = view_conversion_at(idx, offset)
    if conv is not None:
        return {"contents": {"kind": "markdown", "value": conv[2]}, "range": li.range_of(conv[0], conv[1])}
    o = idx.occurrence_at(offset)
    if o is None:
        vm = vector_member_hover(idx, offset)
        if vm is not None:
            return {"contents": {"kind": "markdown", "value": vm[2]}, "range": li.range_of(vm[0], vm[1])}
        nm = numeric_method_hover(idx, offset)
        if nm is not None:
            return {"contents": {"kind": "markdown", "value": nm[2]}, "range": li.range_of(nm[0], nm[1])}
    if o is not None:
        hidx, d = follow(idx, o.defn)
        inst = idx.instance_calls.get((o.start, o.end))
        made = idx.type_calls.get((o.start, o.end))
        if d.kind == "module":
            md = module_hover(d)
        elif made is not None:
            # A type-constructor call in a type position: the type it made
            # (phase 4b, decisions D-146).
            md = hover_markdown(constructed_type_text(made),
                                constructed_notes(made) + ["made by `" + d.name + "` (a type constructor)"], d.doc)
        elif inst is not None:
            # A call of a function with comptime parameters: the instance it
            # calls (phase 4a, decisions D-142).
            md = hover_markdown(inst, ["instance of `" + d.name + "` (comptime parameters bound)"], d.doc)
        else:
            notes = def_notes(hidx, d)
            if d.kind in FN_KINDS and is_generic_def(d):
                notes = notes + instance_notes(hidx, d)
            if d.kind in LOCAL_KINDS and not is_type_param(d):
                where = body_instance_note(idx, o.start)
                if where is not None:
                    notes = notes + [where]
                notes = notes + unrolled_notes(d)
            cv = d.const_value
            tv = getattr(cv, "type_value", None)
            if (d.kind in ("const", "assoc_const", "local_const") and getattr(cv, "kind", None) == "type"
                    and isinstance(tv, (T.StructType, T.EnumType)) and tv.constructed):
                notes = notes + ["`" + constructed_type_text(tv) + "`"] + constructed_notes(tv)
            if (o.start, o.end) in idx.untaken_spans:
                # Name-resolved but not type-checked (phase 4i, D-208).
                notes = ["untaken `comptime if` branch: not type-checked"] + notes
            lu = idx.ldyn_uses.get((o.start, o.end))
            if lu is not None and lu[2] != "":
                # A consuming call through a `linear dyn` (phase 5c, D-238).
                notes = ["consumes `" + receiver_text(idx, o.start) + "`: unboxes through the function table of `"
                         + str(lu[0]) + "`"] + notes
            vu = idx.view_uses.get((o.start, o.end))
            if vu is not None:
                # A member used through a view (phase 4h, decisions D-204).
                what = "dynamic call through the function table"
                if d.kind == "assoc_const":
                    what = "read from the function table"
                notes = [what + " of `" + str(vu[0]) + "`"] + notes
            md = hover_markdown(def_code(hidx, d), notes, d.doc)
            if hidx is not idx:
                md = md + f"\n\n*defined in `{hidx.path}`*"
        return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(o.start, o.end)}
    w = word_at(idx.text, offset)
    if w is not None:
        word = idx.text[w[0]:w[1]]
        prims = primitives()
        if word in prims and not in_comment_or_string(idx.text, offset):
            t = prims[word]
            if isinstance(t, T.IntType):
                note = (f"{t.bits}-bit {'signed' if t.signed else 'unsigned'} integer, "
                        f"range `{t.min}..={t.max}`")
            else:
                note = PRIMITIVE_DOCS.get(word, "primitive type")
            md = hover_markdown(word, ["primitive type: " + note + " (free)"], None)
            return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(w[0], w[1])}
        if word == "Vector" and not in_comment_or_string(idx.text, offset):
            # The built-in type constructor (phase 5.3, spec 3.6), named where
            # no declaration of the name exists (a user `Vector` shadows it).
            md = hover_markdown("fn Vector(comptime N: usize, comptime T: type) type",
                                ["built-in type constructor: `N` lanes of an integer, float or `bool` type `T` "
                                 "(N a power of two, at most 512 bits; `bool` lanes make a mask) (spec 3.6)",
                                 "lane-wise operators, comparisons give masks, `v[i]` reads a lane"], None)
            return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(w[0], w[1])}
        if word in META_DOCS and not in_comment_or_string(idx.text, offset):
            # A soft built-in type of macros, named where no declaration of
            # the name exists (that one would have an occurrence; D-170).
            return {"contents": {"kind": "markdown", "value": meta_hover(word)}, "range": li.range_of(w[0], w[1])}
    hit = idx.type_at(offset)
    if hit is not None:
        s, e, ty = hit
        ts = type_str(ty)
        if ts:
            notes = []
            if is_linear_type(ty):
                notes.append("linear value: must be consumed exactly once")
            where = body_instance_note(idx, offset)
            if where is not None:
                notes.append(where)
            per = idx.unrolled_types.get((s, e))
            if per is not None and len(per) > 1:
                # Inside an unrolled `comptime for` (phase 4c, D-156).
                names: list[str] = []
                for t in per[:MAX_SHOWN_ITERATIONS]:
                    names.append("`" + (type_str(t) or str(t)) + "`")
                more = "" if len(per) <= MAX_SHOWN_ITERATIONS else f", ... ({len(per)} types)"
                notes.append("in the `comptime for` iterations: " + ", ".join(names) + more)
                ts = " / ".join(type_str(t) or str(t) for t in per[:MAX_SHOWN_ITERATIONS])
            md = hover_markdown(ts, notes, None)
            return {"contents": {"kind": "markdown", "value": md}, "range": li.range_of(s, e)}
    return None


def receiver_text(idx: Index, name_start: int) -> str:
    """The identifier before the ``.`` that precedes ``name_start`` (``t``
    of ``t.close()``), else "the value"."""
    j = name_start - 1
    while j >= 0 and idx.text[j] in " \t":
        j -= 1
    if j < 0 or idx.text[j] != ".":
        return "the value"
    j -= 1
    end = j + 1
    while j >= 0 and (idx.text[j].isalnum() or idx.text[j] == "_"):
        j -= 1
    if end - (j + 1) <= 0:
        return "the value"
    return idx.text[j + 1:end]


def errdefer_at(idx: Index, offset: int) -> tuple[int, int, str] | None:
    """On an `errdefer` keyword sema checked (phase 5.1, decisions D-290):
    when its call runs and the linear values it names."""
    for key in idx.errdefers:
        s, e = key
        if not (s <= offset <= e):
            continue
        names = idx.errdefers[key]
        notes = ["runs at the error exits of its block after this point (a `?` / `try` that propagates, "
                 "`return Err(..)`, `return None`), innermost scope first, in reverse order with the "
                 "`defer`s; the block's normal end, `break` and `continue` skip it"]
        if len(names) > 0:
            notes.append("names " + ", ".join("`" + n + "`" for n in names) + ": consumed by the call at an "
                         "error exit where they are live, skipped where they were consumed already")
        else:
            notes.append("names no linear value: runs at every error exit")
        return (s, e, hover_markdown("errdefer", notes, None))
    return None


def ldyn_conversion_at(idx: Index, offset: int) -> tuple[int, int, str] | None:
    """On the `linear` keyword of a `linear dyn I(b)` sema checked (phase
    5c): the type, the erased `Box(T)` and the members that consume it."""
    for key in idx.ldyn_uses:
        lty, boxed, member = idx.ldyn_uses[key]
        s, e = key
        if member != "" or not (s <= offset <= s + 6) or not idx.text.startswith("linear", s):
            continue
        notes: list[str] = []
        if boxed is not None:
            notes.append("owns the erased `" + str(boxed) + "`")
        it = getattr(lty, "iface", None)
        lay = getattr(it, "view_layout", None)
        cons = list(getattr(lay, "consumers", []) or [])
        if len(cons) > 0:
            notes.append("consumed exactly once by " + ", ".join("`" + c + "`" for c in cons)
                         + ", which unbox it through the function table")
        notes.append("linear value: must be consumed exactly once (spec 3.5)")
        return (s, s + 6, hover_markdown(str(lty), notes, None))
    return None


def view_conversion_at(idx: Index, offset: int) -> tuple[int, int, str] | None:
    """On the `dyn` keyword of a conversion sema checked (phase 4h,
    decisions D-204): its range and hover -- the view type, the erased
    concrete type and what it borrows (an upcast: the view it reuses)."""
    for key in idx.view_uses:
        vty, concrete, text = idx.view_uses[key]
        s, e = key
        if not (s <= offset <= s + 3) or not idx.text.startswith("dyn", s):
            continue
        notes: list[str] = []
        if concrete is not None:
            notes.append("a view of `" + str(concrete) + "` (erased) through its function table for `"
                         + str(getattr(vty, "iface", "?")) + "`")
        if text != "":
            notes.append(text)
        if getattr(vty, "mut", False):
            # Made from `&mut x`: affine like `&mut T` (decisions D-200).
            notes.append("a mutable `dyn` view: two pointers, affine like `&mut T` (moved, not copied; reborrowed "
                         "for calls), borrow-checked as a view (spec 3.5, 4.4)")
        else:
            notes.append("a shared `dyn &` view: free and copyable like `&T`, two pointers, borrow-checked as a view "
                         "(spec 3.5, 4.4)")
        return (s, s + 3, hover_markdown(str(vty), notes, None))
    return None


def external_location(idx: Index, d: Def) -> dict:
    """The location of an external def (another file of the program)."""
    text = None
    if idx.program is not None:
        text = idx.program.source_text(d.path)
    if text is None:
        try:
            with open(d.path, "r", encoding="utf-8") as f:
                text = f.read()
        except (OSError, UnicodeDecodeError):
            text = ""
    oli = LineIndex(text)
    return {"uri": path_to_uri(d.path), "range": oli.range_of(d.name_start, d.name_end)}


def definition(idx: Index, li: LineIndex, uri: str, offset: int) -> list[dict]:
    emb = idx.embed_path_at(offset)
    if emb is not None:
        # The path literal of `@embed_file`: the file it embedded (D-167).
        got = idx.embed_uses.get((emb[0].span.start, emb[0].span.end))
        if got is None:
            return []
        zero = {"line": 0, "character": 0}
        return [{"uri": path_to_uri(got[2]), "range": {"start": zero, "end": zero}}]
    ref = idx.topic_at(offset)
    if ref is not None:
        # `_` is defined by its pipeline's left operand (D-133).
        parts = idx.pipe_parts.get(idx.topic_refs[ref])
        if parts is not None:
            return [{"uri": uri, "range": li.range_of(parts[0][0], parts[0][1])}]
        return []
    o = idx.occurrence_at(offset)
    if o is None:
        return []
    d = o.defn
    if d.kind == "import" and d.target is not None:
        d = d.target
    if d.is_external:
        return [external_location(idx, d)]
    return [{"uri": uri, "range": li.range_of(d.name_start, d.name_end)}]


def references(idx: Index, li: LineIndex, uri: str, offset: int, include_decl: bool,
               more: list | None = None) -> list[dict]:
    """Every occurrence of the symbol under ``offset``: in this document, in
    the other modules of its analysis, and in the indexes ``more`` (other
    modules of the package, analyzed by the server; phase 2.1).  On a
    pipeline's ``_``: every ``_`` of that pipeline (D-133)."""
    ref = idx.topic_at(offset)
    if ref is not None:
        return [{"uri": uri, "range": li.range_of(s, e)} for (s, e) in idx.topic_uses(idx.topic_refs[ref])]
    o = idx.occurrence_at(offset)
    if o is None:
        return []
    d = o.defn
    if d.kind == "import" and d.target is not None:
        d = d.target
    key = idx.def_key(d)
    out: list[dict] = []
    seen: set[tuple[str, int, int]] = set()
    indexes: list[Index] = [idx]
    if idx.program is not None:
        for other in idx.program.all_indexes():
            if other is not idx:
                indexes.append(other)
    for other in list(more or []):
        indexes.append(other)
    for other in indexes:
        if other.path in [x.path for x in indexes[:indexes.index(other)]]:
            continue
        ouri = uri if other is idx else path_to_uri(other.path)
        oli = li if other is idx else None
        for r in matching_occurrences(other, key):
            if r.is_def and not include_decl:
                continue
            rkey = (other.path, r.start, r.end)
            if rkey in seen:
                continue
            seen.add(rkey)
            if oli is None:
                oli = LineIndex(other.text)
            out.append({"uri": ouri, "range": oli.range_of(r.start, r.end)})
    return out


def matching_occurrences(idx: Index, key: tuple[str, int, int]) -> list:
    """The occurrences in ``idx`` of the def whose identity is ``key``."""
    out = []
    for o in idx.occ_list:
        if idx.def_key(o.defn) == key:
            out.append(o)
    return out


def highlights(idx: Index, li: LineIndex, offset: int) -> list[dict]:
    ref = idx.topic_at(offset)
    if ref is not None:
        # The `_`s of one pipeline (D-133).
        return [{"range": li.range_of(s, e), "kind": HL_READ} for (s, e) in idx.topic_uses(idx.topic_refs[ref])]
    o = idx.occurrence_at(offset)
    if o is None:
        return []
    out = []
    seen = set()
    for r in o.defn.occurrences:
        key = (r.start, r.end)
        if key in seen:
            continue
        seen.add(key)
        kind = HL_WRITE if (r.is_def or r.write) else HL_READ
        out.append({"range": li.range_of(r.start, r.end), "kind": kind})
    return out


class RenameError(Exception):
    """A rename that is refused, with the reason shown to the user."""


ENTRY_POINT = "main"  # `pub fn main` is the program's entry point (sema T013)


def renameable(idx: Index, offset: int) -> tuple[int, int, Def] | None:
    """(start, end, def) of the renameable name at ``offset``; None if there
    is no symbol there; ``RenameError`` for a symbol whose name means
    something outside this file and must not be renamed."""
    o = idx.occurrence_at(offset)
    if o is None:
        return None
    d = o.defn
    if d.kind in ("extern_block", "test"):
        return None
    if d.generated:
        raise RenameError(f"`{d.name}` is named by the code a macro generates: rename it in the macro")
    raw = idx.in_raw_tokens(d.name)
    if raw is not None:
        line = idx.text.count("\n", 0, raw[0]) + 1
        raise RenameError(f"`{d.name}` also occurs in the raw `{{ ... }}` argument of a macro on line {line}, "
                          "whose tokens are not code the editor can follow: rename it there by hand "
                          "(decisions D-189)")
    if d.kind == "import" and getattr(d.node, "alias", None) is None:
        return None  # the name is the module path itself (`import std.io`)
    if d.kind == "module":
        return None  # a module's name is its file path
    if d.is_external:
        raise RenameError(f"`{d.name}` is defined in another module (`{d.path}`): rename it there "
                          "(rename stays within one file)")
    if idx.text[o.start:o.end] != d.name:
        return None  # e.g. `Self` standing for the struct
    if d.kind == "param" and d.name == "self":
        return None  # methods are recognized by it
    if d.kind == "extern_fn":
        raise RenameError(f"`{d.name}` is an extern function: its name is the symbol it links "
                          "against, so renaming it would break linking")
    if is_module_item(idx, d) and d.name == ENTRY_POINT:
        raise RenameError(f"`{ENTRY_POINT}` is the program's entry point and cannot be renamed")
    return o.start, o.end, d


def prepare_rename(idx: Index, li: LineIndex, offset: int) -> dict | None:
    r = renameable(idx, offset)
    if r is None:
        return None
    s, e, d = r
    return {"range": li.range_of(s, e), "placeholder": d.name}


def is_module_item(idx: Index, d: Def) -> bool:
    return idx.module_scope.get(d.name) is d


def is_member(d: Def) -> bool:
    """A field, variant or associated decl: named as ``x.name`` / ``T.name``,
    so it lives in its type's namespace, not in a lexical scope."""
    return d.kind not in LOCAL_KINDS and d.owner is not None and d.owner.members.get(d.name) is d


def describe(idx: Index, d: Def) -> str:
    line = idx.text.count("\n", 0, d.name_start) + 1
    return f"the {KIND_WORDS.get(d.kind, d.kind)} `{d.name}` (line {line})"


def line_of(idx: Index, offset: int) -> int:
    return idx.text.count("\n", 0, offset) + 1


def visible_at(d: Def, offset: int) -> bool:
    return d.visible_from <= offset <= d.visible_to


def rename_conflict(idx: Index, d: Def, new_name: str) -> str | None:
    """Why renaming ``d`` to ``new_name`` would change what a name in this
    file refers to, or None if it would not.

    Charmi has one namespace for values and types, lexical scopes in which a
    later binding hides an earlier one (also in the same block), and N002 for
    a duplicate item or parameter.  The rename is refused if

    * another member of the same type already has the name (members);
    * another item already has the name (items);
    * a binding of the new name would hide the renamed symbol at one of its
      uses (it is visible there and was declared later, i.e. is inner);
    * the renamed symbol would hide another symbol of the new name at one of
      that symbol's uses (``x`` -> ``helper`` inside a fn calling ``helper()``);
    * it would become a duplicate of a binding declared together with it
      (two parameters, two bindings of one pattern)."""
    if new_name == d.name:
        return None
    if is_member(d):
        other = d.owner.members.get(new_name)
        if other is not None and other is not d:
            return f"`{d.owner.name}` already has {describe(idx, other)}"
        return None
    if is_module_item(idx, d) and new_name == ENTRY_POINT:
        return f"`{ENTRY_POINT}` is the program's entry point"
    others = [x for x in idx.defs if x.name == new_name and x is not d and not is_member(x)
              and x.kind not in ("extern_block", "test")]
    if not others:
        return None
    uses = [o for o in d.occurrences if not o.is_def]
    if not d.is_local:
        # A module item: one scope with every other item, below every local.
        clash = idx.module_scope.get(new_name)
        if clash is not None and clash is not d:
            return f"{describe(idx, clash)} already exists"
        for e in others:
            if not e.is_local:
                continue
            for o in uses:
                if visible_at(e, o.start):
                    return (f"{describe(idx, e)} would hide `{d.name}` where it is used "
                            f"at line {line_of(idx, o.start)}")
        return None
    for e in others:
        if e.is_local:
            if e.visible_from == d.visible_from and e.visible_to == d.visible_to:
                return f"{describe(idx, e)} is declared together with `{d.name}`"
            for o in uses:
                if visible_at(e, o.start) and e.visible_from > d.visible_from:
                    return (f"{describe(idx, e)} would hide `{d.name}` where it is used "
                            f"at line {line_of(idx, o.start)}")
        for o in e.occurrences:
            if o.is_def or not visible_at(d, o.start):
                continue
            if not e.is_local or (d.visible_from > e.visible_from and visible_at(e, o.start)):
                return (f"`{new_name}` at line {line_of(idx, o.start)} refers to {describe(idx, e)}; "
                        f"the renamed `{d.name}` would hide it there")
    return None


def rename(idx: Index, li: LineIndex, uri: str, offset: int, new_name: str) -> dict:
    r = renameable(idx, offset)
    if r is None:
        raise RenameError("there is no renameable symbol at this position")
    _, _, d = r
    if not IDENT_RE.fullmatch(new_name or ""):
        raise RenameError(f"`{new_name}` is not a valid identifier")
    if new_name in keywords():
        raise RenameError(f"`{new_name}` is a keyword")
    if new_name in primitives():
        raise RenameError(f"`{new_name}` is a built-in type name")
    if new_name in ("Self", "self", "_"):
        raise RenameError(f"`{new_name}` is reserved")
    why = rename_conflict(idx, d, new_name)
    if why is not None:
        raise RenameError(f"cannot rename `{d.name}` to `{new_name}`: {why}")
    edits = []
    seen = set()
    for o in d.occurrences:
        key = (o.start, o.end)
        if key in seen:
            continue
        seen.add(key)
        text = idx.text[o.start:o.end]
        if text != d.name:
            continue
        others = [x for x in idx.same_span(o) if x.defn is not d]
        if others:
            # Shorthand `P { x }`: one span names both the field and the local.
            if o.role == "field":
                new_text = f"{new_name}: {d.name}"
            else:
                new_text = f"{d.name}: {new_name}"
        else:
            new_text = new_name
        edits.append({"range": li.range_of(o.start, o.end), "newText": new_text})
    return {"changes": {uri: edits}}


# ---------------------------------------------------------------------------
# Document symbols


def symbol_kind(d: Def) -> int:
    return {
        "fn": SK_FUNCTION, "method": SK_METHOD, "assoc_fn": SK_FUNCTION, "extern_fn": SK_FUNCTION,
        "struct": SK_STRUCT, "union": SK_STRUCT, "enum": SK_ENUM, "field": SK_FIELD, "interface": SK_INTERFACE,
        "variant": SK_ENUM_MEMBER, "const": SK_CONSTANT, "assoc_const": SK_CONSTANT,
        "import": SK_MODULE, "extern_block": SK_NAMESPACE, "test": SK_EVENT,
    }.get(d.kind, SK_VARIABLE)


def symbol_detail(idx: Index, d: Def) -> str:
    k = d.kind
    if k in FN_KINDS:
        sig = fn_signature(idx, d)
        i = sig.find("(")
        return squash(sig[i:], 100) if i >= 0 else ""
    if k == "interface":
        return "interface"
    if k in TYPE_KINDS:
        val = unparen(getattr(d.node, "value", None))
        word = k
        if bool(getattr(val, "is_linear", False)):
            word = "linear " + k
        if kind_of(idx, d) == "linear" and not word.startswith("linear"):
            word += " (linear)"
        return word
    if k in ("field", "variant"):
        return value_type_text(idx, d) or ""
    if k in ("const", "assoc_const"):
        t = const_text(idx, d)
        i = t.find(":")
        return squash(t[i + 1:], 80).strip() if i >= 0 else ""
    return ""


# The VS Code commands the test code lenses run (phase 5a, decisions D-218;
# editors/vscode/src/extension.ts registers them).
RUN_TEST_COMMAND = "charmi.runTest"
RUN_TESTS_COMMAND = "charmi.runTests"
# The audit lens's command (phase 7b, decisions D-437): runs `charmi0 audit FILE`.
AUDIT_COMMAND = "charmi.audit"


def code_lenses(idx: Index, li: LineIndex, path: str) -> list[dict]:
    """`textDocument/codeLens` (phase 5a, decisions D-218): a "Run test"
    lens on each `test` block -- command ``charmi.runTest`` with the file
    and the test's name -- and a "Run all tests" lens (``charmi.runTests``
    with the file) on the file's first test.  Phase 7b (decisions D-437): a
    lens "N unsafe (M macro-made)" on the file's first line when the HIR saw
    any `unsafe` there (the count `charmi0 audit` lists); its command runs
    the audit on the file."""
    out: list[dict] = []
    if idx.unsafe_total > 0:
        title = f"{idx.unsafe_total} unsafe ({idx.unsafe_macro} macro-made)"
        out.append({"range": li.range_of(0, 0), "command": {"title": title, "command": AUDIT_COMMAND,
                                                            "arguments": [path]}})
    first = True
    for d in idx.top:
        if d.kind != "test" or not isinstance(d.node, A.TestDecl):
            continue
        rng = li.range_of(d.name_start, d.name_end)
        if first:
            out.append({"range": rng, "command": {"title": "Run all tests", "command": RUN_TESTS_COMMAND,
                                                   "arguments": [path]}})
            first = False
        out.append({"range": rng, "command": {"title": "Run test", "command": RUN_TEST_COMMAND,
                                               "arguments": [path, d.node.name]}})
    return out


def document_symbols(idx: Index, li: LineIndex, hierarchical: bool, uri: str) -> list[dict]:
    if hierarchical:
        return [symbol_tree(idx, li, d) for d in idx.top]
    out: list[dict] = []
    stack = [(d, None) for d in reversed(idx.top)]
    while stack:
        d, container = stack.pop()
        item = {"name": d.name, "kind": symbol_kind(d),
                "location": {"uri": uri, "range": li.range_of(d.start, d.end)}}
        if container:
            item["containerName"] = container
        out.append(item)
        for c in reversed(d.children):
            if not c.is_local:
                stack.append((c, d.name))
    return out


def symbol_tree(idx: Index, li: LineIndex, d: Def) -> dict:
    start = min(d.start, d.name_start)
    end = max(d.end, d.name_end)
    sym = {
        "name": d.name,
        "detail": symbol_detail(idx, d),
        "kind": symbol_kind(d),
        "range": li.range_of(start, end),
        "selectionRange": li.range_of(d.name_start, d.name_end),
    }
    kids = [symbol_tree(idx, li, c) for c in d.children if not c.is_local]
    if kids:
        sym["children"] = kids
    return sym


# ---------------------------------------------------------------------------
# Completion


def in_comment_or_string(text: str, offset: int) -> bool:
    line_start = text.rfind("\n", 0, offset) + 1
    i = line_start
    in_str = False
    in_char = False
    while i < offset:
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif in_char:
            if c == "\\":
                i += 1
            elif c == "'":
                in_char = False
        else:
            if c == "/" and i + 1 < len(text) and text[i + 1] == "/":
                return True
            if c == "\\" and i + 1 < len(text) and text[i + 1] == "\\":
                return True  # multiline raw string line
            if c == '"':
                in_str = True
            elif c == "'" and not (i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_")
                                   and text[i - 1] != "b"):
                in_char = True
        i += 1
    return in_str or in_char


class Segment:
    def __init__(self, name: str, start: int, end: int, call: bool):
        self.name = name
        self.start = start
        self.end = end
        self.call = call


def receiver_chain(text: str, dot: int) -> list[Segment] | None:
    """``a.b().c`` before the ``.`` at ``dot``, as segments (root first)."""
    segs: list[Segment] = []
    pos = dot
    while True:
        j = pos - 1
        while j >= 0 and text[j] in " \t\r\n":
            j -= 1
        call = False
        if j >= 0 and text[j] == ")":
            depth = 0
            k = j
            while k >= 0:
                if text[k] == ")":
                    depth += 1
                elif text[k] == "(":
                    depth -= 1
                    if depth == 0:
                        break
                k -= 1
            if k < 0:
                return None
            call = True
            j = k - 1
            while j >= 0 and text[j] in " \t":
                j -= 1
        end = j + 1
        while j >= 0 and (text[j].isalnum() or text[j] == "_") and text[j].isascii():
            j -= 1
        start = j + 1
        name = text[start:end]
        if not name or not IDENT_RE.fullmatch(name):
            return None
        segs.append(Segment(name, start, end, call))
        k = start - 1
        while k >= 0 and text[k] in " \t\r\n":
            k -= 1
        if k >= 0 and text[k] == "." and not (k > 0 and text[k - 1] == "."):
            pos = k
            continue
        break
    segs.reverse()
    return segs


class Target:
    """What a receiver chain evaluates to: a type (``T.``), a value of a
    struct/enum type (``x.``), or nothing known."""

    def __init__(self, tdef: Def | None, is_type: bool):
        self.tdef = tdef
        self.is_type = is_type
        # The chain names an interface itself (`Writer.`): only its methods
        # follow (phase 4g).
        self.iface_itself = False
        # A `dyn I` view (phase 4h): "mut" / "shared", else "".
        self.view = ""
        # A constant naming a type with no def of its own (`const R =
        # Range(u8, 3, 10)`, `const A = [4]u16`): that type, whose
        # reflection members follow (review 5a).
        self.type_value: T.Type | None = None


def receiver_meta_type(idx: Index, segs: list[Segment] | None, dot: int, offset: int) -> str:
    """The code type (``meta_type_name``) of the receiver before the ``.``
    at ``dot`` -- a local or parameter of type `Tokens`, `Ast(K)`, ... --,
    or "" (phase 4e)."""
    hit = None
    j = dot - 1
    while j >= 0 and idx.text[j] in " \t\r\n":
        j -= 1
    if j >= 0:
        hit = idx.type_at(j)
    if hit is not None and hit[1] == j + 1:
        name = meta_type_name(hit[2])
        if name != "":
            return name
    if segs is None or len(segs) != 1 or segs[0].call:
        return ""
    for loc in idx.visible_locals(offset):
        if loc.name == segs[0].name:
            name = meta_type_name(loc.hir_type)
            if name == "" and loc.type_expr is not None:
                te = unparen(loc.type_expr)
                if isinstance(te, A.Name) and te.ident in META_DOCS:
                    name = te.ident
                elif isinstance(te, A.Call) and isinstance(unparen(te.callee), A.Name) and \
                        unparen(te.callee).ident == "Ast":
                    name = "Ast"
            return name if name in ("Tokens", "Token", "Group", "Span", "Ast") else ""
    return ""


def module_member_items(idx: Index, segs: list[Segment], offset: int) -> list[dict] | None:
    """After `m.` where `m` names an imported module (`testing.`, phase
    5a): its `pub` items, with their docs; None when the receiver is no
    module."""
    if len(segs) != 1 or segs[0].call:
        return None
    root = segs[0]
    for loc in idx.visible_locals(offset):
        if loc.name == root.name:
            return None
    d = idx.module_scope.get(root.name)
    if d is not None and d.kind == "import" and d.target is not None:
        d = d.target
    if d is None or d.kind != "module" or idx.program is None or not d.path:
        return None
    midx = idx.program.index_for(d.path)
    if midx is None:
        return None
    items: list[dict] = []
    for m in midx.top:
        if m.kind == "import":
            # A `pub import` of a module re-exports it (`crypto.ct.eq`,
            # phase 6f): offered as a module.
            node = m.node
            tgt = m.target
            if (isinstance(node, A.ImportDecl) and node.is_pub and not node.star and tgt is not None
                    and tgt.kind == "module"):
                items.append({"label": m.name, "kind": CK_MODULE, "detail": "module (re-exported)",
                              "sortText": "1" + m.name})
            continue
        if not m.is_pub or m.kind in ("test", "extern_block", "module"):
            continue
        kind = ITEM_COMPLETION_KIND.get(m.kind, CK_VARIABLE)
        items.append(completion_item(midx, m, kind, "0"))
    return items


def resolve_chain(idx: Index, segs: list[Segment], offset: int) -> Target | None:
    root = segs[0]
    cur: Target | None = None
    if root.call:
        f = idx.module_scope.get(root.name)
        if f is not None and f.kind in FN_KINDS:
            cur = Target(idx.ret_type_def(f), False)
            cur.view = idx.view_of(f)  # a function returning a view (phase 4h review)
    else:
        o = idx.occurrence_at(root.start)
        d = o.defn if (o is not None and o.start == root.start and o.end == root.end) else None
        if d is None:
            for loc in idx.visible_locals(offset):
                if loc.name == root.name:
                    d = loc
                    break
        if d is None and root.name == "Self":
            r = idx.fn_at(offset)
            if r is not None and r.owner is not None:
                d = r.owner
        if d is None:
            d = idx.module_scope.get(root.name)
        if d is None:
            return None
        if d.kind in TYPE_KINDS:
            cur = Target(d, True)
            cur.iface_itself = d.kind == "interface"
        elif d.kind in ("const", "assoc_const", "local_const") and idx.as_type_def(d, 0) is not None:
            cur = Target(idx.as_type_def(d, 0), True)
        elif d.kind in ("const", "assoc_const", "local_const") and const_type_value(d) is not None:
            cur = Target(None, True)
            cur.type_value = const_type_value(d)
        elif d.kind in FN_KINDS:
            return None
        elif is_type_param(d) and d.constraint is not None:
            cur = Target(d.constraint, True)  # `W.` for `comptime W: Writer`: its members (phase 4g)
        elif is_type_param(d):
            cur = Target(None, True)  # `T.` for `comptime T: type` (phase 4c)
        else:
            cur = Target(idx.value_type_def(d), False)
            cur.view = idx.view_of(d)
    i = 1
    while i < len(segs) and cur is not None and cur.tdef is not None:
        s = segs[i]
        m = idx.member_lookup(cur.tdef, s.name)
        if m is None:
            return None
        if m.kind in FN_KINDS:
            cur = None
            if s.call:
                cur = Target(idx.ret_type_def(m), False)
                cur.view = idx.view_of(m)  # a method returning a view (phase 4h review)
        elif m.kind in TYPE_KINDS:
            cur = Target(m, True)
        elif m.kind == "variant":
            cur = Target(cur.tdef, False)
        else:
            cur = Target(idx.value_type_def(m), False)
            cur.view = idx.view_of(m)  # a field holding a view: `s.v.` (phase 4h review)
        i += 1
    return cur


def const_type_value(d: Def) -> T.Type | None:
    """The type a constant names, from its evaluated value, or None."""
    cv = d.const_value
    if isinstance(cv, R.ConstValue) and cv.kind == "type" and isinstance(cv.type_value, T.Type):
        return cv.type_value
    return None


def member_items(idx: Index, t: Target, iface_itself: bool = False) -> list[dict]:
    items = []
    d = t.tdef
    if d is None:
        return items
    members = d.children
    if d.kind == "interface":
        # Embedded members too (phase 4g); after `Writer.` only its methods
        # (`Writer.write_all(&mut f, ..)`; v1 has no `I.CONST`).
        members = idx.all_members(d)
        if t.view == "linear" and not t.is_type:
            # A `linear dyn` (phase 5c, decisions D-238): every member; the
            # consuming ones are marked.
            for m in members:
                if isinstance(m.node, A.ConstDecl):
                    items.append(completion_item(idx, m, CK_CONSTANT, "1"))
                elif m.kind == "method" or m.kind == "assoc_fn":
                    it = completion_item(idx, m, CK_METHOD, "0")
                    if consuming_member(m):
                        it["detail"] = str(it.get("detail", "")) + "  (consumes the linear dyn)"
                    items.append(it)
            return items
        if t.view != "" and not t.is_type:
            # Through a view (phase 4h): the methods it can call and the
            # constants it can read (decisions D-201).
            for m in members:
                ok = view_member_kind(m, t.view == "shared")
                if ok == "method":
                    items.append(completion_item(idx, m, CK_METHOD, "0"))
                elif ok == "const":
                    items.append(completion_item(idx, m, CK_CONSTANT, "1"))
            return items
        if iface_itself:
            for m in members:
                if m.kind == "method" or m.kind == "assoc_fn":
                    items.append(completion_item(idx, m, CK_METHOD, "0"))
            return items
    for m in members:
        k = m.kind
        if t.is_type:
            if k == "field":
                continue
            if k == "method" or k == "assoc_fn":
                items.append(completion_item(idx, m, CK_FUNCTION if k == "assoc_fn" else CK_METHOD, "0"))
            elif k == "variant":
                items.append(completion_item(idx, m, CK_ENUM_MEMBER, "0"))
            elif k in TYPE_KINDS:
                items.append(completion_item(idx, m, CK_STRUCT if k != "enum" else CK_ENUM, "1"))
            elif k == "assoc_const":
                items.append(completion_item(idx, m, CK_CONSTANT, "1"))
        else:
            if k == "field":
                items.append(completion_item(idx, m, CK_FIELD, "0"))
            elif k == "method":
                items.append(completion_item(idx, m, CK_METHOD, "1"))
    if t.is_type:
        # After the associated items, the reflection members their names do
        # not hide (spec 3.2, decisions D-154).
        hidden: set[str] = set()
        for m in d.children:
            if m.kind != "field":
                hidden.add(m.name)
        items.extend(reflect_items(hidden, "spec"))
    return items


def consuming_member(m: Def) -> bool:
    """The interface method ``m`` takes ``self: Self`` (phase 5c)."""
    node = m.node
    if not isinstance(node, A.FnDecl) or len(node.params) == 0 or node.params[0].name != "self":
        return False
    rt = unparen(node.params[0].ty)
    return not (isinstance(rt, A.Unary) and (rt.op == "&" or rt.op == "&mut"))


def view_member_kind(m: Def, shared: bool) -> str:
    """"method" / "const" when the interface member ``m`` can be used
    through a view (a `dyn &I` when ``shared``), else "": no `self: Self`
    method, no `&mut Self` one through `dyn &I`, nothing mentioning `Self`
    outside the receiver, no `type` constant (spec 3.5, decisions D-201)."""
    node = m.node
    if isinstance(node, A.ConstDecl):
        te = unparen(node.ty)
        if te is None or mentions_self(te) or (isinstance(te, A.Name) and te.ident in ("type", "comptime_int",
                                                                                       "comptime_float")):
            return ""
        return "const"
    if not isinstance(node, A.FnDecl) or len(node.params) == 0 or node.params[0].name != "self":
        return ""
    rt = unparen(node.params[0].ty)
    if not isinstance(rt, A.Unary) or (rt.op != "&" and rt.op != "&mut"):
        return ""  # `self: Self`: consuming
    if rt.op == "&mut" and shared:
        return ""
    k = 1
    while k < len(node.params):
        if mentions_self(node.params[k].ty):
            return ""
        k += 1
    if node.ret is not None and mentions_self(node.ret):
        return ""
    return "method"


def mentions_self(e: object) -> bool:
    """The type expression ``e`` names `Self` (a walk of its nodes)."""
    stack: list[object] = [e]
    n = 0
    while len(stack) > 0 and n < 512:
        cur = stack.pop()
        n += 1
        if isinstance(cur, A.Name) and cur.ident == "Self":
            return True
        for ch in node_children(cur):
            stack.append(ch)
    return False


def reflect_items(hidden: set[str], which: str = "all", of_type: T.Type | None = None) -> list[dict]:
    """The reflection members of a type value (phase 4c), less those an
    associated item or variant hides.  ``which``: "all" (a type the editor
    cannot know: a type parameter), "spec" (spec 3.2's: a struct, enum or
    a non-integer primitive), "int" (those and phase 5a's `MIN` / `MAX` /
    `BITS` / `signed`: an integer type), "float" (those and phase 5g's `INF` /
    `NAN` / `EPSILON` / `MAX` / `MIN_POSITIVE`: `f32`, `f64`), "type" (spec 3.2's and those of
    phase 5a that apply to ``of_type``, ``reflect.applies``: a constant
    naming a `Range`, an array, ...)."""
    items: list[dict] = []
    for name in RF.MEMBERS:
        if name in hidden:
            continue
        if name == "copyable" or name == "send" or name == "sync":
            pass  # every type has them (phase 5d, D-241 (l); phase 6d, D-350)
        elif name == "result" and of_type is not None and RF.applies(name, of_type) != "":
            continue  # closures and `fn` types only (D-352)
        elif which == "type" and name not in RF.SPEC_MEMBERS and (of_type is None
                                                               or RF.applies(name, of_type) != ""):
            continue
        elif which == "spec" and name not in RF.SPEC_MEMBERS:
            continue
        elif which == "int" and name not in RF.SPEC_MEMBERS and name not in RF.INT_MEMBERS:
            continue
        elif which == "float" and name not in RF.SPEC_MEMBERS and name not in RF.FLOAT_MEMBERS:
            continue
        label = name
        detail = RF.MEMBER_TYPES[name]
        if which == "float" and name in RF.FLOAT_MEMBERS:
            detail = "f32 or f64"  # the type of the receiver (phase 5g, D-267)
        if name == "has":
            detail = "has(name: []u8) bool"
        doc = RF.MEMBER_DOCS.get(name, "")
        where = "type reflection (spec 3.2)"
        if name == "copyable":
            where = "type reflection (phase 5d, decisions D-241)"
        elif name == "send" or name == "sync" or name == "result":
            where = "type reflection (phase 6d, decisions D-350, D-352)"
        elif name not in RF.SPEC_MEMBERS:
            where = "type reflection (phase 5a, decisions D-214)"
        if doc != "":
            doc = doc + " -- " + where
        else:
            doc = where
        items.append({"label": label, "kind": CK_PROPERTY, "detail": detail,
                      "documentation": doc, "sortText": "2" + name})
    return items


def completion_item(idx: Index, d: Def, kind: int, sort: str) -> dict:
    item = {"label": d.name, "kind": kind, "sortText": sort + d.name}
    try:
        code = def_code(idx, d)
        if d.kind in TYPE_KINDS:
            word = "linear " + d.kind if kind_of(idx, d) == "linear" else d.kind
            item["detail"] = word
        elif d.kind in FN_KINDS:
            sig = fn_signature(idx, d)
            i = sig.find("(")
            item["detail"] = sig[i:] if i >= 0 else sig
        else:
            t = value_type_text(idx, d) if d.kind not in ("const", "assoc_const", "local_const") else None
            item["detail"] = t if t else squash(code, 60)
        if d.doc:
            item["documentation"] = {"kind": "markdown", "value": d.doc}
    except Exception:
        pass
    return item


ITEM_COMPLETION_KIND = {
    "fn": CK_FUNCTION, "extern_fn": CK_FUNCTION, "struct": CK_STRUCT, "union": CK_STRUCT,
    "enum": CK_ENUM, "const": CK_CONSTANT, "import": CK_MODULE, "interface": CK_INTERFACE,
}


IMPORT_LINE_RE = re.compile(r"^\s*(?:pub(?:\s*\(\s*package\s*\))?\s+)?import\s+((?:[A-Za-z_][A-Za-z0-9_]*\s*\.\s*)*)"
                            r"([A-Za-z_][A-Za-z0-9_]*)?$")


def import_completion(idx: Index, offset: int) -> dict | None:
    """Completion of module paths and item names after ``import`` (phase
    2.1): the packages and modules of the search path below the path typed
    so far, and the visible items of the module it names (plus ``*``).
    None if the cursor is not in an import path."""
    text = idx.text
    line_start = text.rfind("\n", 0, offset) + 1
    m = IMPORT_LINE_RE.match(text[line_start:offset])
    if m is None:
        return None
    segs = [x.strip() for x in m.group(1).split(".") if x.strip() != ""]
    scope = idx.scope
    graph = getattr(scope, "graph", None)
    search = getattr(graph, "search", None)
    items: list[dict] = []
    if search is None:
        return {"isIncomplete": False, "items": items}
    seen: set[str] = set()
    view = None
    if hasattr(scope, "view") and graph is not None:
        view = scope.view()  # the document's package view (phase 7a, D-424)
    for _root, d in search.package_dirs(segs, view) if len(segs) > 0 else root_dirs(search, view):
        try:
            entries = sorted(os.listdir(d))
        except OSError:
            continue
        for fn in entries:
            full = os.path.join(d, fn)
            name = fn
            detail = "package"
            if fn.endswith(".charmi"):
                name = fn[:len(fn) - len(".charmi")]
                detail = "module"
                if not os.path.isfile(full):
                    continue
            elif not os.path.isdir(full):
                continue
            if not project.is_identifier(name) or (detail + ":" + name) in seen:  # no keywords (D-109)
                continue
            seen.add(detail + ":" + name)
            path = ".".join(segs + [name])
            items.append({"label": name, "kind": CK_MODULE, "detail": f"{detail} {path}",
                          "sortText": ("0" if detail == "module" else "1") + name})
    if len(segs) == 0:
        if view is not None:
            for _r, prefix in view:
                if len(prefix) > 0 and prefix[0] != "std" and ("package:" + prefix[0]) not in seen:
                    seen.add("package:" + prefix[0])  # a dependency's name (phase 7a)
                    items.append({"label": prefix[0], "kind": CK_MODULE, "detail": f"package {prefix[0]} (dependency)",
                                  "sortText": "1" + prefix[0]})
        if "package:std" not in seen:
            items.append({"label": "std", "kind": CK_MODULE, "detail": "package std (standard library)",
                          "sortText": "1std"})
        return {"isIncomplete": False, "items": items}
    files = search.module_files(segs, view)
    if len(files) > 0:
        target = graph.by_module_path.get(".".join(segs)) if graph is not None else None
        for name, kind, detail in module_items(target, files[0][1], scope):
            items.append({"label": name, "kind": kind, "detail": detail, "sortText": "2" + name})
        items.append({"label": "*", "kind": CK_KEYWORD, "detail": "every visible item, on demand",
                      "sortText": "3*"})
    elif len(search.package_dirs(segs, view)) > 0:
        items.append({"label": "*", "kind": CK_KEYWORD, "detail": "every module of the package, on demand",
                      "sortText": "3*"})
    return {"isIncomplete": False, "items": items}


def root_dirs(search: object, view: object = None) -> list:
    """(root, directory) of the roots whose modules start at the top of an
    import path: those of ``view`` (the document's package view) imported
    unprefixed, else every root without a prefix."""
    out = []
    if view is not None:
        for r, prefix in view:
            if prefix == [] and os.path.isdir(r.dir):
                out.append((r, r.dir))
        return out
    for r in getattr(search, "roots", []):
        if getattr(r, "prefix", []) == [] and os.path.isdir(r.dir):
            out.append((r, r.dir))
    return out


def module_items(target: object, path: str, viewer: object) -> list[tuple[str, int, str]]:
    """(name, completion kind, detail) of the items of a module visible to
    ``viewer``: from the loaded module, else from parsing its file."""
    from .. import resolve as R

    syms = []
    if isinstance(target, R.ModuleScope):
        syms = list(target.order)
    else:
        try:
            from .. import parser as PR
            from ..diagnostics import Diagnostics, SourceFile
            with open(path, "r", encoding="utf-8") as f:
                src = SourceFile(path, f.read())
            ms = R.ModuleScope(PR.parse(src, Diagnostics()))
            # Its package directory decides `pub(package)` (D-104), as for a
            # loaded module, so the items offered are the visible ones.
            ms.real_path = os.path.realpath(path)
            ms.package_dir = os.path.dirname(ms.real_path)
            R.define_module_names(ms, Diagnostics())
            syms = list(ms.order)
        except Exception:
            syms = []
    out: list[tuple[str, int, str]] = []
    for sym in syms:
        if isinstance(sym, R.ImportSymbol) and not sym.is_pub:
            continue
        if isinstance(viewer, R.ModuleScope):
            if not R.visible_from(sym, viewer):
                continue
        elif not sym.is_pub:
            continue
        kind = CK_TEXT
        detail = "item"
        if isinstance(sym, R.FnSymbol) or isinstance(sym, R.ExternFnSymbol):
            kind, detail = CK_FUNCTION, "function"
        elif isinstance(sym, R.ConstSymbol):
            kind, detail = CK_CONSTANT, "constant"
            val = getattr(sym.decl, "value", None)
            while isinstance(val, A.Paren):
                val = val.inner
            if isinstance(val, A.StructType) or isinstance(val, A.UnionType):
                kind, detail = CK_STRUCT, "struct"
            elif isinstance(val, A.EnumType):
                kind, detail = CK_ENUM, "enum"
        elif isinstance(sym, R.ImportSymbol):
            kind, detail = CK_MODULE, "module (re-exported)"
        out.append((sym.name, kind, detail))
    return out


def foreign_member_items(idx: Index, name: str, offset: int) -> list[dict] | None:
    """The fields and associated items of the struct / enum type of the
    local ``name`` when another module declares that type (phase 5f, D-255:
    `env.` lists `Env`'s accessors, `caps.` the fields of `Caps`): from the
    HIR type, those visible from this module; None when the local's type is
    unknown or no struct / enum."""
    d = None
    for loc in idx.visible_locals(offset):
        if loc.name == name:
            d = loc
            break
    if d is None:
        return None
    ty = d.hir_type
    if ty is None and d.kind == "param":
        # A body that failed to check links no locals: the parameter's type
        # from the function's signature.
        r = idx.fn_at(offset)
        hfn = getattr(r.fn, "hfunc", None) if r is not None and r.fn is not None else None
        for p in getattr(hfn, "params", []) or []:
            if p.name == name:
                ty = p.ty
    n = 0
    while isinstance(ty, T.RefType) and n < 16:
        ty = ty.pointee
        n += 1
    if isinstance(ty, (T.IntType, T.FloatType)):
        return numeric_method_items(ty)  # `x.bit_cast(u32)`, `x.truncate(u8)` (phase 5g)
    if isinstance(ty, T.VectorType):
        return vector_method_items(ty)  # `v.reduce_add()`, `m.any()` (phase 5.3)
    if not isinstance(ty, (T.StructType, T.EnumType)):
        return None
    here = idx.scope if isinstance(idx.scope, R.ModuleScope) else None
    same = ty.module is here
    items: list[dict] = []
    seen: set[str] = set()
    if isinstance(ty, T.StructType):
        for f in ty.fields:
            if not same and not f.is_pub:
                continue
            seen.add(f.name)
            items.append({"label": f.name, "kind": CK_FIELD, "detail": str(f.ty), "sortText": "0" + f.name})
    for mname in sorted(ty.assoc):
        sym = ty.assoc[mname]
        if mname in seen or not isinstance(sym, R.Symbol) or not R.visible_from(sym, here):
            continue
        seen.add(mname)
        kind = CK_CONSTANT
        detail = ""
        if isinstance(sym, R.FnSymbol):
            kind = CK_METHOD if sym.self_kind is not None else CK_FUNCTION
            hfn = sym.hfn
            if hfn is not None:
                ps: list[str] = []
                for p in hfn.params:
                    ps.append(f"{p.name}: {p.ty}")
                detail = "(" + ", ".join(ps) + ") " + str(hfn.ret)
        item = {"label": mname, "kind": kind, "sortText": "1" + mname}
        if detail != "":
            item["detail"] = detail
        doc = getattr(sym.decl, "doc", None)
        if isinstance(doc, str) and doc != "":
            item["documentation"] = {"kind": "markdown", "value": doc}
        items.append(item)
    return items


def completion(idx: Index, offset: int) -> dict:
    text = idx.text
    if in_comment_or_string(text, offset):
        return {"isIncomplete": False, "items": []}
    try:
        imp = import_completion(idx, offset)
    except Exception:
        imp = None
    if imp is not None:
        return imp
    j = offset
    while j > 0 and (text[j - 1].isalnum() or text[j - 1] == "_") and text[j - 1].isascii():
        j -= 1
    prefix_start = j
    k = prefix_start - 1
    while k >= 0 and text[k] in " \t":
        k -= 1
    if k >= 0 and text[k] == "." and not (k > 0 and text[k - 1] == "."):
        # `Ast(.`, `.parse(.`: the `AstKind` variants (phase 4e).
        before = text[:k].rstrip()
        if before.endswith("(") and (before[:len(before) - 1].rstrip().endswith("Ast")
                                     or before[:len(before) - 1].rstrip().endswith(".parse")):
            return {"isIncomplete": False, "items": ast_kind_items()}
        # Member completion after `.`
        segs = receiver_chain(text, k)
        mt = receiver_meta_type(idx, segs, k, offset)
        if mt != "":
            return {"isIncomplete": False, "items": meta_items(mt)}
        if segs is None:
            return {"isIncomplete": False, "items": []}
        mitems = module_member_items(idx, segs, offset)
        if mitems is not None:
            return {"isIncomplete": False, "items": mitems}
        try:
            target = resolve_chain(idx, segs, offset)
        except Exception:
            target = None
        which = "all"
        if target is None and len(segs) == 1 and not segs[0].call and (
                segs[0].name in primitives() or segs[0].name in RF.BUILTIN_TYPE_NAMES):
            target = Target(None, True)  # `u8.`: a primitive type's reflection members (phase 4c)
            which = "spec"
            if isinstance(primitives().get(segs[0].name), T.IntType):
                which = "int"  # `u32.MAX` (phase 5a, D-214)
            elif isinstance(primitives().get(segs[0].name), T.FloatType):
                which = "float"  # `f64.INF` (phase 5g, D-267)
        if target is not None and target.tdef is None and target.is_type and target.type_value is not None:
            return {"isIncomplete": False, "items": reflect_items(set(), "type", target.type_value)}
        if target is not None and target.tdef is None and target.is_type:
            extra: list[dict] = []
            prim = primitives().get(segs[0].name) if len(segs) == 1 and not segs[0].call else None
            if isinstance(prim, (T.IntType, T.FloatType)):
                extra = numeric_static_items(prim)  # `i32.try_from(x)`, `f64.round_from(x)` (phase 5g)
            return {"isIncomplete": False, "items": reflect_items(set(), which) + extra}
        if target is None or target.tdef is None:
            # A value whose type another module declares (`env.`, `caps.`;
            # phase 5f): the members the HIR type lists, as visible here.
            if len(segs) == 1 and not segs[0].call:
                ext = foreign_member_items(idx, segs[0].name, offset)
                if ext is not None:
                    return {"isIncomplete": False, "items": ext}
            return {"isIncomplete": False, "items": []}
        mi = member_items(idx, target, target.iface_itself and len(segs) == 1)
        if len(mi) == 0 and len(segs) == 1 and not segs[0].call and not target.is_type:
            ext = foreign_member_items(idx, segs[0].name, offset)  # an external def has no members here
            if ext is not None:
                return {"isIncomplete": False, "items": ext}
        return {"isIncomplete": False, "items": mi}
    if prefix_start > 0 and text[prefix_start - 1] == "@":
        return {"isIncomplete": False, "items": builtin_items()}
    if in_repr_args(text, prefix_start):
        return {"isIncomplete": False, "items": repr_arg_items()}
    items: list[dict] = []
    seen: set[str] = set()
    for d in sorted(idx.visible_locals(offset), key=lambda x: x.name):
        if d.name in seen:
            continue
        seen.add(d.name)
        kind = CK_CONSTANT if d.kind == "local_const" else CK_VARIABLE
        items.append(completion_item(idx, d, kind, "0"))
    r = idx.fn_at(offset)
    if r is not None and r.owner is not None and "Self" not in seen:
        seen.add("Self")
        items.append({"label": "Self", "kind": CK_STRUCT, "detail": r.owner.name, "sortText": "1Self"})
    for name, d in sorted(idx.module_scope.items()):
        if name in seen:
            continue
        seen.add(name)
        items.append(completion_item(idx, d, ITEM_COMPLETION_KIND.get(d.kind, CK_TEXT), "1"))
    for name in sorted(primitives()):
        if name in seen:
            continue
        seen.add(name)
        items.append({"label": name, "kind": CK_TYPE_PARAMETER, "detail": "primitive type",
                      "sortText": "2" + name})
    for kw in keywords():
        if kw in seen:
            continue
        seen.add(kw)
        items.append({"label": kw, "kind": CK_KEYWORD, "sortText": "3" + kw})
    return {"isIncomplete": False, "items": items}


# The builtins completed after `@` (phase 4a; later slices extend the table):
# name, signature, what it does.
BUILTINS: list[tuple[str, str, str]] = [
    ("bit_cast", "@bit_cast(T, x)", "reinterpret the bits of plain data as `T` (unsafe; decisions D-061)"),
    ("set_eval_quota", "@set_eval_quota(n)", "raise the comptime eval quota of this evaluation to `n` (decisions D-141)"),
    ("comptime_alloc", "@comptime_alloc(T, n) *mut T", "allocate `n` cells of comptime memory (decisions D-138)"),
    ("comptime_free", "@comptime_free(p)", "free a `@comptime_alloc` block (decisions D-138)"),
    ("comptime_slice", "@comptime_slice(p, n) []T", "a slice over `n` written cells of a comptime block (D-138)"),
    ("type_of", "@type_of(e) type",
     "the type of `e`, checked without evaluating it: nothing is moved or borrowed (phase 5e, D-249)"),
    ("This", "@This() type", "the innermost enclosing `struct` / `enum` type, like `Self` (spec 6.3, D-158)"),
    ("compile_error", "@compile_error(msg) never",
     "fail compilation with `msg` when evaluated: in a taken `comptime if` branch or a used instance (D-157)"),
    ("compile_error_at", "@compile_error_at(span, msg) never",
     "fail compilation with `msg` at `span` -- a token's or node's `Span`, so a macro reports in the caller's "
     "code -- when comptime code evaluates it (spec 6.4, D-188)"),
    ("embed_file", "@embed_file(\"path\") &[N]u8",
     "the bytes of a file, read by the compiler, as a constant: the path is a string literal relative to this "
     "file's directory, inside its source root (spec 6.1, D-162)"),
]


# Item attributes (phase 6a): hover on `@name` and completion after `@`.
ATTRIBUTES: list[tuple[str, str, str]] = [
    ("repr", "@repr(c) / @repr(c, packed)",
     "C layout for a struct or union type expression: fields in declaration order with C padding; "
     "`packed` drops padding (alignment 1) and forbids references to its fields (T051) (spec 7.2, D-330, D-331)"),
    ("export", "@export(\"symbol\") pub fn",
     "export a `pub fn` under a C symbol with the C ABI, callable from C on any thread; FFI-safe signature "
     "(spec 7.2, D-335)"),
    ("link", "@link(\"name\")",
     "link the C library `name` (`-lname`), once per program in first-seen order (spec 7.2, D-337)"),
    ("recursive", "@recursive(max_depth = N)",
     "allow recursion through this function: depth checked at run time, `!T` return (spec 5.5, D-128)"),
    ("stack_hint", "@stack_hint(bytes)",
     "the stack bytes an extern function needs, for the static stack bound (P007)"),
    ("satisfies", "@satisfies(I, ..)", "declare that a type satisfies interfaces; checked here (D-294)"),
    ("not_send", "@not_send", "values of this type may not cross threads"),
    ("target_features", "@target_features(\"..\")", "CPU features this function may use (phase 5.3, D-325)"),
]

# `@repr(` arguments.
REPR_ARGS: list[tuple[str, str]] = [
    ("c", "C layout: declaration order, C padding and alignment"),
    ("packed", "with `c`: no padding, alignment 1; field references are refused (T051)"),
]


def attribute_hover(idx: Index, node: A.Attribute) -> str | None:
    for name, sig, doc in ATTRIBUTES:
        if name == node.name:
            return hover_markdown(sig, [doc], None)
    return None


def builtin_items() -> list[dict]:
    items: list[dict] = []
    for name, sig, doc in BUILTINS:
        items.append({"label": name, "kind": CK_FUNCTION, "detail": sig, "documentation": doc,
                      "sortText": "0" + name})
    for name, sig, doc in ATTRIBUTES:
        items.append({"label": name, "kind": CK_KEYWORD, "detail": sig, "documentation": doc,
                      "sortText": "1" + name})
    return items


def in_repr_args(text: str, at: int) -> bool:
    """Whether ``at`` is inside the parentheses of a `@repr(` on its line."""
    line_start = text.rfind("\n", 0, at) + 1
    k = text.rfind("@repr(", line_start, at)
    return k >= 0 and ")" not in text[k:at]


def repr_arg_items() -> list[dict]:
    return [{"label": n, "kind": CK_KEYWORD, "detail": "@repr(" + n + ")", "documentation": doc, "sortText": "0" + n}
            for n, doc in REPR_ARGS]


# ---------------------------------------------------------------------------
# Diagnostics


def diagnostic_message(d: object) -> str:
    msg = str(getattr(d, "message", ""))
    label = getattr(d, "label", "")
    if label:
        msg += f"\n{label}"
    for note in list(getattr(d, "notes", []) or []):
        note = str(note)
        if note.startswith("traceback:"):
            lines = note.rstrip().split("\n")
            if len(lines) > 12:
                note = "\n".join(lines[:1] + ["  ..."] + lines[len(lines) - 10:])
        msg += f"\nnote: {note}"
    hlp = getattr(d, "help", None)
    if hlp:
        msg += f"\nhelp: {hlp}"
    return msg


CHARMC_ONLY_RE = re.compile(r"^[ \t]*//[ \t]*expect-compiler[ \t]*:[ \t]*charmc[ \t]*$", re.MULTILINE)


def charmc_only_diagnostic(li: LineIndex) -> dict | None:
    """An information diagnostic on a `// expect-compiler: charmc` line: the
    file uses language that only charmc accepts, and the server runs on charmi0,
    frozen at charmi0-seed-1 (phase 8za; docs/bootstrap.md).  The file is still
    analysed."""
    m = CHARMC_ONLY_RE.search(li.text)
    if m is None:
        return None
    return {
        "range": li.range_of(m.start(), m.end()),
        "severity": 3,
        "source": "charmi0",
        "message": "charmc-only file: the language server runs on charmi0 (frozen at charmi0-seed-1), "
                   "so its diagnostics here may be wrong (docs/bootstrap.md)",
    }


def to_lsp_diagnostic(d: object, own_path: str, own_file: object, li: LineIndex,
                      other_index: dict) -> dict:
    """Convert a ``diagnostics.Diagnostic``.  Spans in other files (imported
    modules) become related information, the diagnostic itself is shown at the
    top of this document."""
    span = getattr(d, "span", None)
    rng = {"start": {"line": 0, "character": 0}, "end": {"line": 0, "character": 0}}
    related = []
    prefix = ""
    if span is not None:
        if is_own(span, own_file, own_path):
            s, e = span.start, span.end
            if e <= s and s < len(li.text) and li.text[s] not in "\r\n":
                e = s + 1  # make zero-width spans visible
            rng = li.range_of(s, e)
        else:
            path = getattr(span.file, "path", "?")
            oli = other_line_index(span.file, other_index)
            prefix = f"{path}:{span.line}:{span.col}: "
            related.append({"location": {"uri": path_to_uri(path), "range": oli.range_of(span.start, span.end)},
                            "message": str(getattr(d, "label", "") or getattr(d, "message", ""))})
            if str(getattr(d, "code", "")) == "C011" and str(getattr(d, "message", "")):
                # A `@compile_error` in another module (std.json's derive names the type and the field path,
                # decisions D-381): its text is a related message too, not only the generic label.
                related.append({"location": {"uri": path_to_uri(path), "range": oli.range_of(span.start, span.end)},
                                "message": str(getattr(d, "message", ""))})
            # Anchored at its first label in this document -- for a comptime
            # error in another module, the evaluation site (phase 4a) --
            # rather than at the top of the file.
            for lab in list(getattr(d, "secondary", []) or []):
                lspan = getattr(lab, "span", None)
                if lspan is not None and is_own(lspan, own_file, own_path):
                    rng = li.range_of(lspan.start, lspan.end)
                    break
    for lab in list(getattr(d, "secondary", []) or []):
        lspan = getattr(lab, "span", None)
        if lspan is None:
            continue
        if is_own(lspan, own_file, own_path):
            loc_uri = path_to_uri(own_path)
            lrng = li.range_of(lspan.start, lspan.end)
        else:
            lpath = getattr(lspan.file, "path", "?")
            loc_uri = path_to_uri(lpath)
            lrng = other_line_index(lspan.file, other_index).range_of(lspan.start, lspan.end)
        related.append({"location": {"uri": loc_uri, "range": lrng},
                        "message": str(getattr(lab, "message", ""))})
    out = {
        "range": rng,
        "severity": SEVERITY.get(str(getattr(d, "severity", "error")), 1),
        "code": str(getattr(d, "code", "")),
        "source": "charmi0",
        "message": prefix + diagnostic_message(d),
    }
    for note in list(getattr(d, "notes", []) or []):
        # "in the instance `max(T = Point)`, first instantiated at
        # FILE:LINE:COL" (and a member's "made at" / "first used at"): the
        # instantiation chain of a C011 (phase 4c) or any instance error.
        loc = note_location(str(note), own_path, li, other_index)
        if loc is not None:
            related.append({"location": loc, "message": str(note)})
    if related:
        out["relatedInformation"] = related
    return out


NOTE_AT_RE = re.compile(r" at (\S+):(\d+):(\d+)(?:,|$)")


def note_location(note: str, own_path: str, li: LineIndex, other_index: dict) -> dict | None:
    """The last ``at FILE:LINE:COL`` of a note as an LSP location (lines
    and columns are 1-based code points)."""
    found = None
    for m in NOTE_AT_RE.finditer(note):
        found = m
    if found is None:
        return None
    path = found.group(1)
    line = int(found.group(2)) - 1
    col = int(found.group(3)) - 1
    if line < 0 or col < 0:
        return None
    text = None
    if path == own_path:
        text = li.text
    if text is None:
        start = {"line": line, "character": col}
        return {"uri": path_to_uri(path), "range": {"start": start, "end": start}}
    lines = text.split("\n")
    if line >= len(lines):
        return None
    offset = 0
    k = 0
    while k < line:
        offset += len(lines[k]) + 1
        k += 1
    offset += min(col, len(lines[line]))
    return {"uri": path_to_uri(path), "range": li.range_of(offset, offset)}


def is_own(span: object, own_file: object, own_path: str) -> bool:
    f = getattr(span, "file", None)
    return f is own_file or getattr(f, "path", None) == own_path


def other_line_index(f: object, cache: dict) -> LineIndex:
    li = cache.get(id(f))
    if li is None:
        li = LineIndex(str(getattr(f, "text", "")))
        cache[id(f)] = li
    return li


# ---------------------------------------------------------------------------
# Semantic tokens


TOKEN_TYPES = ["namespace", "type", "struct", "enum", "parameter", "variable", "property",
               "enumMember", "function", "method", "operator", "typeParameter", "interface"]
TOKEN_MODIFIERS = ["declaration", "readonly", "linear", "mutable"]

_TT = {name: i for i, name in enumerate(TOKEN_TYPES)}
_TM = {name: 1 << i for i, name in enumerate(TOKEN_MODIFIERS)}

KIND_TOKEN = {
    "struct": "struct", "union": "struct", "enum": "enum", "field": "property", "variant": "enumMember",
    "fn": "function", "assoc_fn": "function", "extern_fn": "function", "method": "method",
    "param": "parameter", "let": "variable", "binding": "variable", "var": "variable",
    "local_const": "variable", "const": "variable", "assoc_const": "variable", "import": "namespace",
    "module": "namespace", "interface": "interface",
}


def is_type_param(d: Def) -> bool:
    """A ``comptime T: type`` parameter (phase 4b, decisions D-145)."""
    if d.kind != "param":
        return False
    if d.constraint is not None:
        return True  # `comptime W: Writer` (phase 4g)
    node = d.node
    if not getattr(node, "is_comptime", False):
        return False
    ty = unparen(getattr(node, "ty", None))
    return isinstance(ty, A.Name) and ty.ident == "type"


def is_type_alias(d: Def) -> bool:
    """A constant whose value is a type other than a struct, union or enum
    declaration (those have their own kinds): a function pointer, array,
    pointer, slice, optional or primitive type."""
    cv = d.const_value
    return getattr(cv, "kind", None) == "type" and getattr(cv, "type_value", None) is not None


def semantic_legend() -> dict:
    return {"tokenTypes": list(TOKEN_TYPES), "tokenModifiers": list(TOKEN_MODIFIERS)}


def semantic_tokens(idx: Index, li: LineIndex) -> dict:
    """``SemanticTokens`` for every resolved identifier and every binary
    ``??`` operator (an ``operator``: the TextMate grammar can only guess
    which ``??`` is the operator and which two option prefixes ``??T``,
    D-111), every ``|>`` (an ``operator``) and every pipeline topic ``_``
    (a ``readonly`` ``variable``, ``linear`` when it is: the grammar cannot
    tell it from a wildcard, D-133), in relative encoding with UTF-16
    columns."""
    toks: list[tuple[int, int, int, int]] = []  # (start, end, type index, modifiers)
    last_key = None
    for o in idx.occ_list:  # sorted by (start, end)
        if (o.start, o.end) == last_key:
            continue  # shorthand `P { x }`: one token for the shared span
        d = o.defn
        tname = KIND_TOKEN.get(d.kind)
        if tname is None:
            continue
        if o.role == "field":
            others = [x for x in idx.same_span(o) if x.role == "name"]
            if others:
                d = others[0].defn
                tname = KIND_TOKEN.get(d.kind, tname)
        if is_type_param(d):
            tname = "typeParameter"  # `comptime T: type` and its uses (phase 4b)
        elif d.kind in ("const", "local_const") and is_type_alias(d):
            # `const Cmp = extern "c" fn(*u8, *u8) i32`, `const B = [4]u8`:
            # a name for a type is a `type` token (phase 6a).
            tname = "type"
        last_key = (o.start, o.end)
        mods = 0
        if o.is_def:
            mods |= _TM["declaration"]
        if d.kind in ("let", "binding", "local_const", "const", "assoc_const", "param"):
            mods |= _TM["readonly"]
        if d.kind == "var" or d.mutable:
            mods |= _TM["mutable"]
        if d.kind in TYPE_KINDS:
            if kind_of(idx, d) == "linear":
                mods |= _TM["linear"]
        elif is_linear_type(d.hir_type):
            mods |= _TM["linear"]
        toks.append((o.start, o.end, _TT[tname], mods))
    taken: set[tuple[int, int]] = set()
    for t0 in toks:
        taken.add((t0[0], t0[1]))
    for (s, e) in idx.reflect_members:
        # `Point.size`: a read-only property (phase 4c, D-154).
        if (s, e) not in taken:
            toks.append((s, e, _TT["property"], _TM["readonly"]))
    for (s, e) in idx.coalesce_ops:
        toks.append((s, e, _TT["operator"], 0))
    for (s, e) in idx.pipe_ops:
        toks.append((s, e, _TT["operator"], 0))
    for (s, e) in idx.topic_refs:
        # A pipeline's `_` is a (read-only) variable, not a wildcard (D-133).
        mods = _TM["readonly"]
        if is_linear_type(topic_type(idx, (s, e))):
            mods |= _TM["linear"]
        toks.append((s, e, _TT["variable"], mods))
    toks.sort()
    data: list[int] = []
    prev_line = 0
    prev_char = 0
    for (start, end, tt, mods) in toks:
        p = li.position_at(start)
        q = li.position_at(end)
        if q["line"] != p["line"]:
            continue
        line = p["line"]
        char = p["character"]
        length = q["character"] - char
        if length <= 0:
            continue
        dl = line - prev_line
        dc = char - prev_char if dl == 0 else char
        data.extend([dl, dc, length, tt, mods])
        prev_line = line
        prev_char = char
    return {"data": data}


# ---------------------------------------------------------------------------
# Formatting (phase 5.2, decisions D-313): `textDocument/formatting` and
# `textDocument/rangeFormatting` over `fmt.format_source`.


def line_segments(text: str) -> list[tuple[str, bool]]:
    """The lines of ``text`` as (content, ends with a line break), split
    like the LSP's own positions (``documents._NEWLINE``: ``\\r\\n``,
    ``\\r``, ``\\n``), never ``str.splitlines``."""
    idx = LineIndex(text)
    out: list[tuple[str, bool]] = []
    n = idx.line_count
    k = 0
    while k < n:
        out.append((text[idx.line_starts[k]:idx.line_ends[k]], k < n - 1))
        k += 1
    return out


def line_edits(old: str, new: str) -> list[dict]:
    """Minimal whole-line ``TextEdit`` s turning ``old`` (any line endings)
    into ``new`` (LF): difflib's hunks, in document order, positions in
    UTF-16 through ``LineIndex``.  Lines that differ only in their line
    ending are equal (an editor keeps a document's line endings)."""
    import difflib

    a = line_segments(old)
    b = line_segments(new)
    idx = LineIndex(old)
    sm = difflib.SequenceMatcher(None, a, b, autojunk=False)
    edits: list[dict] = []
    for tag, i1, i2, j1, j2 in sm.get_opcodes():
        if tag == "equal":
            continue
        start = len(old)
        if i1 < idx.line_count:
            start = idx.line_starts[i1]
        end = len(old)
        if i2 < idx.line_count:
            end = idx.line_starts[i2]
        parts: list[str] = []
        j = j1
        while j < j2:
            parts.append(b[j][0])
            if b[j][1]:
                parts.append("\n")
            j += 1
        edits.append({"range": idx.range_of(start, end), "newText": "".join(parts)})
    return edits


class FormatOutcome:
    """``edits`` (None: nothing can be done, ``message`` says why)."""

    def __init__(self, edits: list[dict] | None, message: str = ""):
        self.edits = edits
        self.message = message


def format_document(text: str, path: str) -> FormatOutcome:
    """The edits that format the whole document ``text`` (the editor's
    current text, never the file on disk)."""
    from .. import fmt

    r = fmt.format_source(text, path)
    if r.status == fmt.SKIPPED:
        return FormatOutcome([])
    if r.status != fmt.OK:
        return FormatOutcome(None, format_refusal(r))
    norm, _cr = fmt.normalize(text)
    if r.text == norm:
        return FormatOutcome([])
    return FormatOutcome(line_edits(text, r.text))


def format_refusal(r: object) -> str:
    from .. import fmt

    assert isinstance(r, fmt.FormatResult)
    if r.status == fmt.SYNTAX:
        return "not formatted: the document has syntax errors"
    if r.status == fmt.LONE_CR:
        return "not formatted: the document contains a carriage return that does not end a line"
    msg = ""
    if len(r.diags.items) > 0:
        msg = r.diags.items[0].message
    return "not formatted: " + msg


def format_range(text: str, path: str, lo: int, hi: int) -> FormatOutcome:
    """The edits that format the top-level items touching ``[lo, hi)``
    (grown to whole items, and to a whole import run when it touches one);
    the result must parse equivalent to the document, else None."""
    from .. import fmt, parser
    from ..diagnostics import Diagnostics, SourceFile
    from ..fmt import equiv
    from ..lexer import TriviaSink, lex

    r = fmt.format_source(text, path)
    if r.status == fmt.SKIPPED:
        return FormatOutcome([])
    if r.status != fmt.OK:
        return FormatOutcome(None, format_refusal(r))
    norm, _cr = fmt.normalize(text)
    # Offsets of the request are in `text`; `norm` drops a BOM and `\r`s.
    lo = norm_offset(text, lo)
    hi = norm_offset(text, hi)
    d = Diagnostics()
    module = parser.parse(SourceFile(path, norm), d)
    items = module.items
    first = -1
    last = -1
    k = 0
    while k < len(items):
        it = items[k]
        if it.span.end >= lo and it.span.start <= hi:
            if first < 0:
                first = k
            last = k
        k += 1
    if first < 0:
        return FormatOutcome([])
    while first > 0 and isinstance(items[first], A.ImportDecl) and isinstance(items[first - 1], A.ImportDecl):
        first -= 1
    while last + 1 < len(items) and isinstance(items[last], A.ImportDecl) and \
            isinstance(items[last + 1], A.ImportDecl):
        last += 1
    src_lo = line_start_of(norm, items[first].span.start)
    # The own-line comments directly above the first item belong to it.
    while src_lo > 0:
        prev = line_start_of(norm, src_lo - 1)
        ln = norm[prev:src_lo - 1].strip(" \t")
        if ln.startswith("//"):
            src_lo = prev
        else:
            break
    src_hi = line_end_of(norm, items[last].span.end)
    # Where those tokens and comments went in the output.
    sink = TriviaSink()
    toks = lex(SourceFile(path, norm), Diagnostics(), sink)
    offs: list[int] = []
    for t in toks:
        if src_lo <= t.span.start < src_hi and t.kind != "eof":
            offs.append(t.span.start)
            if t.kind == "group":
                offs.append(t.span.end - 1)
    for c in sink.comments:
        if src_lo <= c.span.start < src_hi:
            offs.append(c.span.start)
    out_lo = len(r.text)
    out_hi = 0
    for o in offs:
        m = r.offset_map.get(o)
        if m is None:
            continue
        if m < out_lo:
            out_lo = m
        if m > out_hi:
            out_hi = m
    if out_lo > out_hi:
        return FormatOutcome(None, "not formatted: the range could not be placed")
    out_lo = line_start_of(r.text, out_lo)
    out_hi = line_end_of(r.text, out_hi)
    new_text = norm[:src_lo] + r.text[out_lo:out_hi] + norm[src_hi:]
    d2 = Diagnostics()
    module2 = parser.parse(SourceFile(path, new_text), d2)
    if d2.error_count() > 0 or not equiv.equivalent(module, module2)[0]:
        return FormatOutcome(None, "not formatted: the range does not format on its own")
    s1 = TriviaSink()
    lex(SourceFile(path, norm), Diagnostics(), s1)
    s2 = TriviaSink()
    lex(SourceFile(path, new_text), Diagnostics(), s2)
    c1 = sorted([c.text.rstrip(" \t") for c in s1.comments])
    c2 = sorted([c.text.rstrip(" \t") for c in s2.comments])
    if c1 != c2:
        return FormatOutcome(None, "not formatted: the range does not format on its own")
    if new_text == norm:
        return FormatOutcome([])
    return FormatOutcome(line_edits(text, new_text))


def norm_offset(text: str, off: int) -> int:
    """``off`` in ``text`` as an offset in ``fmt.normalize(text)``."""
    k = off
    if text.startswith("﻿") and off > 0:
        k -= 1
    k -= text.count("\r\n", 0, off)
    if k < 0:
        k = 0
    return k


def line_start_of(text: str, off: int) -> int:
    if off > len(text):
        off = len(text)
    return text.rfind("\n", 0, off) + 1


def line_end_of(text: str, off: int) -> int:
    """The offset just past the line break of the line holding ``off``."""
    k = text.find("\n", off)
    if k < 0:
        return len(text)
    return k + 1


# -- signature help (phase 6a) ----------------------------------------------

MAX_SIGNATURE_SCAN = 200_000  # characters scanned before the cursor


def open_call_at(text: str, offset: int) -> tuple[int, int] | None:
    """(offset of the ``(``, index of the argument under ``offset``) of the
    innermost call parenthesis still open at ``offset``; ``None`` in a
    comment or string, or when the innermost open bracket is not a ``(``
    (a struct literal or array inside the arguments).  A plain forward scan
    with a bracket stack: strings, character literals, ``//`` comments and
    ``\\\\`` raw lines are skipped; a ``;`` or a ``}`` that closes nothing
    resets it."""
    start = 0
    if offset > MAX_SIGNATURE_SCAN:
        start = text.rfind("\n", 0, offset - MAX_SIGNATURE_SCAN) + 1
    stack: list[list[object]] = []  # [bracket, offset, commas]
    i = start
    n = min(offset, len(text))
    while i < n:
        c = text[i]
        if c == "/" and i + 1 < n and text[i + 1] == "/":
            nl = text.find("\n", i)
            if nl < 0 or nl >= n:
                return None
            i = nl + 1
            continue
        if c == "\\" and i + 1 < n and text[i + 1] == "\\":
            nl = text.find("\n", i)
            if nl < 0 or nl >= n:
                return None
            i = nl + 1
            continue
        if c == '"' or (c == "'" and not (i > 0 and (text[i - 1].isalnum() or text[i - 1] == "_")
                                          and text[i - 1] != "b")):
            q = c
            i += 1
            while i < n and text[i] != q and text[i] != "\n":
                if text[i] == "\\":
                    i += 1
                i += 1
            if i >= n:
                return None
            i += 1
            continue
        if c == "(" or c == "[" or c == "{":
            stack.append([c, i, 0])
        elif c == ")" or c == "]" or c == "}":
            want = "(" if c == ")" else ("[" if c == "]" else "{")
            # Pop to the matching opener; an unmatched closer resets.
            k = len(stack) - 1
            while k >= 0 and stack[k][0] != want:
                k -= 1
            if k < 0:
                stack = []
            else:
                del stack[k:]
        elif c == "," and stack:
            stack[-1][2] = int(stack[-1][2]) + 1
        i += 1
    if not stack or stack[-1][0] != "(":
        return None
    return int(stack[-1][1]), int(stack[-1][2])


def signature_info(label_head: str, parts: list[str], tail: str, doc: str | None) -> dict:
    label = label_head
    params: list[dict] = []
    k = 0
    while k < len(parts):
        if k > 0:
            label += ", "
        params.append({"label": [len(label), len(label) + len(parts[k])]})
        label += parts[k]
        k += 1
    label += tail
    info: dict = {"label": label, "parameters": params}
    if doc:
        info["documentation"] = {"kind": "markdown", "value": doc}
    return info


def fn_type_signature(ty: T.FnType) -> dict:
    """A C function pointer or a Charmi ``fn`` value: its type, one
    parameter per argument type (phase 6a, D-333)."""
    parts = [type_str(p) or str(p) for p in ty.params]
    if ty.variadic:
        parts.append("...")
    head = 'extern "c" fn(' if ty.c_abi else "fn("
    return signature_info(head, parts, ") " + (type_str(ty.ret) or str(ty.ret)), None)


def callee_def(idx: Index, s: int, e: int) -> Def | None:
    o = idx.occurrence_at(s)
    if o is not None and o.start == s and o.end == e and o.defn is not None:
        return o.defn
    # A stale or partial analysis (the call being typed does not parse
    # yet): a unique function of that name declared in this file.
    name = idx.text[s:e]
    found: Def | None = None
    for d in idx.defs:
        if d.name == name and d.kind in FN_KINDS:
            if found is not None:
                return None
            found = d
    return found


def drops_self(idx: Index, d: Def, s: int) -> bool:
    """A method called as ``x.m(..)``: its ``self`` is the receiver, not an
    argument; ``T.m(x, ..)`` passes it explicitly."""
    if d.kind != "method":
        return False
    j = s
    while j > 0 and idx.text[j - 1] in " \t":
        j -= 1
    if j == 0 or idx.text[j - 1] != ".":
        return False
    r = word_at(idx.text, j - 1)
    if r is None:
        return True  # `f().m(`, `a[0].m(`: a value
    ro = idx.occurrence_at(r[0])
    if ro is not None and ro.defn is not None and ro.defn.kind in TYPE_KINDS + ("const",):
        return False
    return True


def signature_help(idx: Index, offset: int) -> dict | None:
    """``textDocument/signatureHelp`` (phase 6a): the signature of the
    function or function value called by the innermost open ``(`` before
    the cursor, and the argument the cursor is in.  Functions show their
    declared signature (an extern or item-level C function with its
    ``extern "c"`` prefix, a variadic one with a trailing ``...`` that stays
    active for every extra argument); a value of ``extern "c" fn`` or
    ``fn`` type shows the type."""
    text = idx.text
    oc = open_call_at(text, offset)
    if oc is None:
        return None
    paren, active = oc
    j = paren
    while j > 0 and text[j - 1] in " \t":
        j -= 1
    w = word_at(text, j - 1) if j > 0 else None
    if w is None or w[1] != j:
        return None
    s, e = w
    info: dict | None = None
    d = callee_def(idx, s, e)
    if d is not None:
        hidx, td = follow(idx, d)
        if td.kind in FN_KINDS:
            head, parts, tail = fn_signature_parts(hidx, td)
            if drops_self(idx, td, s) and parts and parts[0].startswith("self"):
                parts = parts[1:]
            info = signature_info(head, parts, tail, td.doc)
        elif isinstance(td.hir_type, T.FnType):
            info = fn_type_signature(td.hir_type)
    if info is None:
        hit = idx.type_at(s)
        if hit is not None and hit[1] == e and isinstance(hit[2], T.FnType):
            info = fn_type_signature(hit[2])
    if info is None:
        return None
    nparams = len(info["parameters"])
    if nparams == 0:
        active = 0
    elif active >= nparams and info["label"][info["parameters"][-1]["label"][0]:].startswith("..."):
        # Past the last parameter of a variadic: its `...` stays active.
        active = nparams - 1
    return {"signatures": [info], "activeSignature": 0, "activeParameter": active}
