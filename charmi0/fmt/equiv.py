"""Structural equivalence of two parses (phase 5.2, the formatter's safety
net; decisions D-297).

``equivalent(a, b)`` compares two ``ast`` trees field by field.  It
ignores the fields that only say *where* the code is, chosen by their
annotated type, not by a list of names, so a field added to ``ast`` later
is compared by default:

* every field annotated ``Span``, ``Span | None`` or ``list[Span]``
  (``span``, ``name_span``, ``end_span``, ``op_span``, ...);
* ``IGNORED_FIELDS``: the hygiene contexts and expansion links (always 0 /
  None in a parse of user code), the parser's derived data (``RawGroup``
  parse results and diagnostics, ``Module.item_groups``), and ``Field.line_start``, a layout flag
  that only words a diagnostic's help (D-067): a method chain broken before
  ``.name(`` sets it.

``StructLit.raw`` (the same literal's tokens, which a macro may take as its
``comptime Tokens`` argument) compares by its token sequence ``(kind,
text)``, nested groups too, without ``nl_before``: the formatter lays the
literal out (D-304) but must not add or drop a token (D-318).

Tokens (``QuoteTok.tok``, a raw group's tokens) compare by ``(kind, text,
nl_before)``, a group token's inner tokens too.  The items of a module's
import runs compare as multisets (the formatter sorts them, D-305).

The walk is iterative (an explicit stack): trees nest arbitrarily deep.  It
reads the ``ast`` dataclasses' fields with ``dataclasses.fields`` -- the
one reflective module of charmi0, recorded in D-297: the Phase 8 port
writes the same comparison out per node.
"""

from __future__ import annotations

import dataclasses

from .. import ast
from ..lexer import Token

SPAN_TYPES: tuple[str, ...] = ("Span", "Span | None", "list[Span]", "'Span'", "\"Span\"")

IGNORED_FIELDS: dict[str, tuple[str, ...]] = {
    "*": ("hygiene", "expansion", "macro_origin"),
    "RawGroup": ("open_tok", "close_tok", "block", "errors", "struct_errors", "trees", "read"),
    "Call": ("code_frag", "arg_slots"),
    "MacroItem": ("expanded",),
    "Field": ("line_start",),
    # The parser's index of the raw groups per item (phase 7c): the groups themselves are compared where they are.
    "Module": ("item_groups",),
    "QuoteGroup": ("open_tok", "close_tok"),
}


def ignored(cls_name: str, f: dataclasses.Field) -> bool:
    ty = f.type
    if isinstance(ty, str) and ty in SPAN_TYPES:
        return True
    if f.name in IGNORED_FIELDS["*"]:
        return True
    names = IGNORED_FIELDS.get(cls_name)
    if names is not None and f.name in names:
        return True
    return False


def compared_fields(node: object) -> list[str]:
    """The names of the fields of ``node`` that ``equivalent`` compares."""
    out: list[str] = []
    for f in dataclasses.fields(node):  # type: ignore[arg-type]
        if not ignored(type(node).__name__, f):
            out.append(f.name)
    return out


def token_key(t: Token) -> tuple:
    inner: list = []
    if t.kind == "group" and isinstance(t.value, list):
        for x in t.value:
            if isinstance(x, Token):
                inner.append(token_key(x))
    return (t.kind, t.text, t.nl_before, tuple(inner))


def text_key(t: Token) -> tuple:
    """``t``'s kind and text, a group token's inner tokens too (no layout)."""
    inner: list = []
    if t.kind == "group" and isinstance(t.value, list):
        for x in t.value:
            if isinstance(x, Token):
                inner.append(text_key(x))
    return (t.kind, t.text, tuple(inner))


def raw_texts(g: object) -> tuple:
    """The token texts of a ``StructLit.raw`` group (``()`` for none)."""
    if not isinstance(g, ast.RawGroup):
        return ()
    out: list = []
    for t in g.tokens:
        if isinstance(t, Token) and t.kind != "eof":
            out.append(text_key(t))
    return tuple(out)


def import_runs(items: list) -> list:
    """``items`` with each run of consecutive imports sorted canonically."""
    out: list = []
    run: list = []
    for it in items:
        if isinstance(it, ast.ImportDecl):
            run.append(it)
            continue
        if len(run) > 0:
            flush_run(run, out)
            run = []
        out.append(it)
    if len(run) > 0:
        flush_run(run, out)
    return out


def flush_run(run: list, out: list) -> None:
    keyed: list[tuple[str, int]] = []
    k = 0
    while k < len(run):
        it = run[k]
        keyed.append((repr((it.path, it.relative, it.alias, it.star, it.is_pub, it.pub_package, it.doc,
                            len(it.attrs))), k))
        k += 1
    keyed.sort()
    for _key, idx in keyed:
        out.append(run[idx])


def equivalent(a: object, b: object) -> tuple[bool, str]:
    """(True, "") if the trees are equivalent, else (False, a description
    of the first difference: the path to it)."""
    stack: list[tuple[object, object, str]] = [(a, b, type(a).__name__)]
    while len(stack) > 0:
        x, y, path = stack.pop()
        if isinstance(x, ast.Node) or isinstance(y, ast.Node):
            if type(x) is not type(y):
                return False, f"{path}: {type(x).__name__} vs {type(y).__name__}"
            name = type(x).__name__
            fields = dataclasses.fields(x)  # type: ignore[arg-type]
            k = len(fields) - 1
            while k >= 0:
                f = fields[k]
                k -= 1
                if ignored(name, f):
                    continue
                xv = getattr(x, f.name)
                yv = getattr(y, f.name)
                if isinstance(x, ast.StructLit) and f.name == "raw":
                    if raw_texts(xv) != raw_texts(yv):
                        return False, f"{path}.raw: the literal's tokens differ"
                    continue
                if isinstance(x, ast.Module) and f.name == "items":
                    xv = import_runs(xv)
                    yv = import_runs(yv)
                stack.append((xv, yv, f"{path}.{f.name}"))
            continue
        if isinstance(x, Token) or isinstance(y, Token):
            if not (isinstance(x, Token) and isinstance(y, Token)) or token_key(x) != token_key(y):
                return False, f"{path}: token {x!r} vs {y!r}"
            continue
        if isinstance(x, list) or isinstance(x, tuple):
            if type(x) is not type(y) or len(x) != len(y):  # type: ignore[arg-type]
                return False, f"{path}: length {len(x)} vs {len(y) if isinstance(y, (list, tuple)) else '-'}"
            k = len(x) - 1
            while k >= 0:
                stack.append((x[k], y[k], f"{path}[{k}]"))  # type: ignore[index]
                k -= 1
            continue
        if x != y or type(x) is not type(y):
            return False, f"{path}: {x!r} vs {y!r}"
    return True, ""
