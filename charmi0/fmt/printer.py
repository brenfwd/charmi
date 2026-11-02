"""The formatter's printer: ``ast.Module`` to a ``doc.Doc`` (phase 5.2;
docs/internals.md "Formatter"; decisions D-296..D-310).

Every source token is emitted through the token cursor (``Cursor``):
``tok(text)`` takes the next source token, checks that its text is
``text`` and emits the comments before it first.  Only ``synth`` tokens
(an added trailing comma or match-arm comma) and ``skip`` ped ones (a
removed interface-member comma) diverge from the source, and
``tok_if_break`` keeps a source trailing comma only in the broken layout.
So no comment can be lost or printed twice, and a printer bug shows as a
cursor mismatch (``FmtError``, reported as I001 with the file untouched).

Verbatim regions -- every raw brace group (``ast.RawGroup``) and every
``quote { .. }`` body -- are emitted byte for byte with their comments
(``Cursor.verbatim``).  Imports are sorted per run (``import_runs``) and
emitted out of source order through ``Cursor.emit_range``.

The printer recurses over the AST (the parser does too, under the raised
recursion limit ``format_source`` sets); the doc printer and the break
propagation are iterative.
"""

from __future__ import annotations

from .. import ast
from ..lexer import Token
from . import doc as D
from .trivia import Cursor, FmtError


# ---------------------------------------------------------------------------
# Node helpers


def item_keyword_offset(it: ast.Item) -> int:
    """Where an item's own tokens start after its attributes."""
    if isinstance(it, ast.FnDecl) or isinstance(it, ast.ConstDecl):
        return it.name_span.start
    return it.span.start


def import_key(it: ast.ImportDecl) -> list[tuple[int, str]]:
    """The sort key of an import (decisions D-305): absolute before
    relative, `../` before `./`, then segment by segment in ASCII order with
    a glob `*` after its siblings."""
    key: list[tuple[int, str]] = []
    if it.relative:
        if len(it.path) > 0 and it.path[0] == "..":
            key.append((1, ""))
        else:
            key.append((2, ""))
    else:
        key.append((0, ""))
    for seg in it.path:
        if seg == "..":
            key.append((0, ""))
        else:
            key.append((1, seg))
    if it.star:
        key.append((2, "*"))
    return key


def import_bound_name(it: ast.ImportDecl) -> str:
    if it.alias is not None:
        return it.alias
    if it.star or len(it.path) == 0:
        return ""
    return it.path[len(it.path) - 1]


def is_atom(e: ast.Expr) -> bool:
    if isinstance(e, ast.Name) or isinstance(e, ast.IntLit) or isinstance(e, ast.FloatLit) \
            or isinstance(e, ast.CharLit) or isinstance(e, ast.BoolLit) or isinstance(e, ast.NullLit) \
            or isinstance(e, ast.DotName):
        return True
    if isinstance(e, ast.StrLit):
        return not e.is_raw
    if isinstance(e, ast.Field):
        return is_atom(e.base)
    return False


def is_huggable(e: ast.Expr) -> bool:
    """A last argument that may keep its opening bracket on the call's line
    (decisions D-299)."""
    if isinstance(e, ast.Closure) or isinstance(e, ast.RawGroup) or isinstance(e, ast.Block):
        return True
    if isinstance(e, ast.StructLit):
        return len(e.fields) > 0
    if isinstance(e, ast.ArrayLit):
        return len(e.elems) > 0
    if isinstance(e, ast.Call) and not e.paren_less and not e.trailing_group and len(e.args) > 0:
        # `Ok(Waited.Running(Child { .. }))`: hugs through the inner call.
        return is_huggable(e.args[len(e.args) - 1])
    return False


def is_block_like(e: ast.Expr) -> bool:
    """An expression that ends in a ``}`` it opened on its first line."""
    return isinstance(e, ast.Block) or isinstance(e, ast.If) or isinstance(e, ast.Match) \
        or isinstance(e, ast.Loop) or isinstance(e, ast.While) or isinstance(e, ast.For) \
        or isinstance(e, ast.Closure)


def binary_class(op: str) -> int:
    """Operators of one class chain into one group (`a + b - c`)."""
    if op == "+" or op == "-" or op == "+%" or op == "-%":
        return 11
    if op == "*" or op == "/" or op == "%" or op == "*%" or op == "**":
        return 12
    if op == "<<" or op == ">>":
        return 10
    if op == "==" or op == "!=" or op == "<" or op == "<=" or op == ">" or op == ">=":
        return 6
    if op == "and":
        return 5
    if op == "or":
        return 4
    if op == "??":
        return 3
    if op == "|>":
        return 2
    if op == "..":
        return 1
    if op == "|":
        return 7
    if op == "^":
        return 8
    if op == "&":
        return 9
    return 0


class Entry:
    """One element of a bracketed list: how to print it, and its comma
    rules."""

    def __init__(self, node: object, kind: str):
        self.node = node
        self.kind = kind  # "expr" | "pattern" | "param" | "field" | "fieldinit" | "fieldpat" | "arm" | ...


class Fmt:
    def __init__(self, cursor: Cursor):
        self.c = cursor

    # -- small helpers -------------------------------------------------------

    def t(self, s: str) -> D.Doc:
        return self.c.tok(s)

    def sp(self) -> D.Doc:
        return D.text(" ")

    # -- module and items ----------------------------------------------------

    def module(self, m: ast.Module) -> D.Doc:
        parts: list[D.Doc] = []
        c = self.c
        first = True
        if m.package is not None:
            parts.append(c.leading(False))
            parts.append(self.package_decl(m))
            parts.append(c.trailing())
            first = False
        items = m.items
        i = 0
        while i < len(items):
            it = items[i]
            if isinstance(it, ast.ImportDecl):
                j = i
                while j + 1 < len(items) and isinstance(items[j + 1], ast.ImportDecl) and \
                        self.contiguous(items[j], items[j + 1]):
                    j += 1
                if j > i:
                    if not first:
                        parts.append(D.hardline())
                        if c.blank_before_next():
                            parts.append(D.blank())
                    parts.append(self.import_run(items[i:j + 1], first))
                    first = False
                    i = j + 1
                    continue
            if not first:
                parts.append(D.hardline())
                if c.blank_before_next():
                    parts.append(D.blank())
            parts.append(c.leading(True))
            parts.append(self.item(it))
            parts.append(c.trailing())
            first = False
            i += 1
        for a in m.attrs:
            if not first:
                parts.append(D.hardline())
                if c.blank_before_next():
                    parts.append(D.blank())
            parts.append(c.leading(True))
            parts.append(self.attribute(a))
            parts.append(c.trailing())
            first = False
        rest = c.leading(True, True)
        parts.append(rest)
        parts.append(c.trailing())
        return D.concat(parts)

    def package_decl(self, m: ast.Module) -> D.Doc:
        parts: list[D.Doc] = [self.t("package"), self.sp()]
        assert m.package is not None
        k = 0
        while k < len(m.package):
            if k > 0:
                parts.append(self.t("."))
            parts.append(self.t(m.package[k]))
            k += 1
        return D.concat(parts)

    def contiguous(self, a: ast.Item, b: ast.Item) -> bool:
        """No blank line between two items (comments may be)."""
        text = self.c.text
        seg = text[a.span.end:b.span.start]
        # Skip comments line by line: a blank line is two newlines with only
        # blanks between them.
        lines = seg.split("\n")
        k = 1
        while k < len(lines) - 1:
            if lines[k].strip(" \t\r") == "":
                return False
            k += 1
        return True

    def import_run(self, run: list[ast.Item], first: bool) -> D.Doc:
        """A run of imports, sorted (decisions D-305): each import with its
        own comments and attributes is emitted from its own token range."""
        c = self.c
        imports: list[ast.ImportDecl] = []
        for it in run:
            assert isinstance(it, ast.ImportDecl)
            imports.append(it)
        # The token index range of each import.
        ranges: list[tuple[int, int]] = []
        p = c.pos
        for it in imports:
            lo = p
            # The import starts at the cursor (its attributes first).
            while p < c.tok_limit and c.toks[p].span.start < it.span.end:
                p += 1
            ranges.append((lo, p))
        # The comment range of each: the leading comments directly above it
        # (the first one's after the run's last blank line only), the ones
        # inside it and its trailing comment.
        cranges: list[tuple[int, int]] = []
        q = c.cpos
        head_end = q  # comments before the run that stay in place
        k = 0
        while k < len(imports):
            lo_tok = ranges[k][0]
            start_off = c.toks[lo_tok].span.start
            lo = q
            if k == 0:
                # Leading comments before the first import: those after the
                # last blank line move with it.
                j = q
                while j < c.com_limit and c.comments[j].span.start < start_off:
                    j += 1
                attach = j
                if c.newlines.get(start_off, 0) < 2:
                    while attach > q and c.comments[attach - 1].own_line:
                        cm = c.comments[attach - 1]
                        attach -= 1
                        if cm.blank_lines_before > 0:
                            break
                else:
                    attach = j
                head_end = attach
                lo = attach
            end_off = imports[k].span.end
            hi = lo
            if k == 0:
                hi = head_end
            while hi < c.com_limit and c.comments[hi].span.start < end_off:
                hi += 1
            # Its trailing comment (on its last line).
            if hi < c.com_limit and not c.comments[hi].own_line:
                nxt = len(c.text)
                if ranges[k][1] < c.tok_limit:
                    nxt = c.toks[ranges[k][1]].span.start
                if c.comments[hi].span.start < nxt:
                    hi += 1
            cranges.append((lo, hi))
            q = hi
            k += 1
        order = self.sorted_order(imports)
        parts: list[D.Doc] = []
        # The comments that stay above the run.
        stay = c.save()
        c.com_limit = head_end
        parts.append(c.leading(True, True))
        if head_end > stay[1]:
            parts.append(D.hardline())
            first_tok = c.toks[ranges[0][0]].span.start
            lo0 = cranges[0][0]
            if lo0 < len(c.comments) and c.comments[lo0].span.start < first_tok:
                if c.comments[lo0].blank_lines_before > 0:
                    parts.append(D.blank())
            elif c.newlines.get(first_tok, 0) >= 2:
                parts.append(D.blank())
        c.restore((c.pos, c.cpos, stay[2], stay[3]))
        end_state = (ranges[len(ranges) - 1][1], cranges[len(cranges) - 1][1])
        n = 0
        for idx in order:
            saved = c.save()
            c.pos = ranges[idx][0]
            c.cpos = cranges[idx][0]
            c.tok_limit = ranges[idx][1]
            c.com_limit = cranges[idx][1]
            if n > 0:
                parts.append(D.hardline())
            parts.append(c.leading(False))
            parts.append(self.item(imports[idx]))
            parts.append(c.trailing())
            if c.pos != ranges[idx][1] or c.cpos != cranges[idx][1]:
                raise FmtError("an import's tokens or comments were not all emitted", imports[idx].span.start)
            c.restore(saved)
            n += 1
        c.pos = end_state[0]
        c.cpos = end_state[1]
        return D.concat(parts)

    def sorted_order(self, imports: list[ast.ImportDecl]) -> list[int]:
        """The emission order of a run: sorted by ``import_key``, unless two
        imports bind the same name (then the source order, D-305)."""
        names: set[str] = set()
        for it in imports:
            nm = import_bound_name(it)
            if nm != "":
                if nm in names:
                    return list(range(len(imports)))
                names.add(nm)
        keyed: list[tuple[list[tuple[int, str]], int]] = []
        k = 0
        while k < len(imports):
            keyed.append((import_key(imports[k]), k))
            k += 1
        keyed.sort()
        out: list[int] = []
        for _key, idx in keyed:
            out.append(idx)
        return out

    def visibility(self, is_pub: bool, pub_package: bool) -> D.Doc:
        if pub_package:
            return D.concat([self.t("pub"), self.t("("), self.t("package"), self.t(")"), self.sp()])
        if is_pub:
            return D.concat([self.t("pub"), self.sp()])
        return D.concat([])

    def item_attrs(self, attrs: list[ast.Attribute]) -> D.Doc:
        parts: list[D.Doc] = []
        for a in attrs:
            parts.append(self.attribute(a))
            parts.append(self.c.trailing())
            parts.append(D.hardline())
            parts.append(self.c.leading(False))
        return D.concat(parts)

    def attrs_of(self, it: ast.Item) -> list[ast.Attribute]:
        """The attributes written before an item's keyword, in source order
        (a ``@satisfies`` the parser moved to the type expression of a
        ``const`` included, decisions D-294)."""
        out: list[ast.Attribute] = []
        for a in it.attrs:
            out.append(a)
        if isinstance(it, ast.ConstDecl) and it.value is not None:
            v = it.value
            if isinstance(v, ast.StructType) or isinstance(v, ast.EnumType) or isinstance(v, ast.UnionType):
                for a in v.attrs:
                    if a.span.start < it.name_span.start:
                        out.append(a)
        k = 1
        while k < len(out):
            j = k
            while j > 0 and out[j - 1].span.start > out[j].span.start:
                tmp = out[j - 1]
                out[j - 1] = out[j]
                out[j] = tmp
                j -= 1
            k += 1
        return out

    def attribute(self, a: ast.Attribute) -> D.Doc:
        parts: list[D.Doc] = [self.t("@" + a.name)]
        if self.c.at("(") and self.c.peek(0) is not None and self.c.peek(0).span.start < a.span.end:
            parts.append(self.builtin_args(a.args, a.kwargs))
        return D.concat(parts)

    def item(self, it: ast.Item) -> D.Doc:
        parts: list[D.Doc] = []
        if not isinstance(it, ast.MacroItem) and not isinstance(it, ast.TestDecl):
            parts.append(self.item_attrs(self.attrs_of(it)))
        if isinstance(it, ast.FnDecl):
            parts.append(self.visibility(it.is_pub, it.pub_package))
            parts.append(self.fn_decl(it))
        elif isinstance(it, ast.ConstDecl):
            parts.append(self.visibility(it.is_pub, it.pub_package))
            parts.append(self.const_decl(it))
        elif isinstance(it, ast.ImportDecl):
            parts.append(self.visibility(it.is_pub, it.pub_package))
            parts.append(self.import_decl(it))
        elif isinstance(it, ast.ExternBlock):
            parts.append(self.visibility(it.is_pub, it.pub_package))
            parts.append(self.extern_block(it))
        elif isinstance(it, ast.TestDecl):
            parts.append(self.t("test"))
            parts.append(self.sp())
            parts.append(self.c.tok_any())
            if self.c.at("("):
                parts.append(self.sp())
                parts.append(self.params(it.params, False))
            parts.append(self.sp())
            parts.append(self.block(it.body))
        elif isinstance(it, ast.ComptimeItem):
            parts.append(self.visibility(it.is_pub, it.pub_package))
            parts.append(self.t("comptime"))
            parts.append(self.sp())
            parts.append(self.block(it.body))
        elif isinstance(it, ast.MacroItem):
            parts.append(self.item_attrs(it.attrs))
            parts.append(self.visibility(it.is_pub, it.pub_package))
            parts.append(self.expr(it.expr))
        else:
            raise FmtError(f"unknown item {type(it).__name__}", it.span.start)
        return D.concat(parts)

    def fn_decl(self, f: ast.FnDecl) -> D.Doc:
        parts: list[D.Doc] = []
        if not f.is_extern and f.abi is not None and self.c.at("extern"):
            # An item-level `extern "c" fn` (phase 6a, D-333).
            parts.append(self.t("extern"))
            parts.append(self.sp())
            parts.append(self.c.tok_any())
            parts.append(self.sp())
        if self.c.at("unsafe"):
            parts.append(self.t("unsafe"))
            parts.append(self.sp())
        parts.append(self.t("fn"))
        parts.append(self.sp())
        parts.append(self.t(f.name))
        parts.append(self.params(f.params, f.is_variadic))
        if f.ret is not None:
            parts.append(self.sp())
            parts.append(self.expr(f.ret))
        if f.body is not None:
            parts.append(self.sp())
            parts.append(self.block(f.body))
        return D.concat(parts)

    def params(self, params: list[ast.Param], variadic: bool) -> D.Doc:
        entries: list[Entry] = []
        for p in params:
            entries.append(Entry(p, "param"))
        if variadic:
            entries.append(Entry(None, "variadic"))
        return self.bracket_list("(", ")", entries, "call", False)

    def param(self, p: ast.Param) -> D.Doc:
        parts: list[D.Doc] = []
        if p.is_comptime:
            parts.append(self.t("comptime"))
            parts.append(self.sp())
        parts.append(self.t(p.name))
        parts.append(self.t(":"))
        parts.append(self.sp())
        if p.rest:
            parts.append(self.t(".."))
        parts.append(self.expr(p.ty))
        return D.concat(parts)

    def const_decl(self, cd: ast.ConstDecl) -> D.Doc:
        parts: list[D.Doc] = [self.t("const"), self.sp(), self.t(cd.name)]
        if cd.ty is not None:
            parts.append(self.t(":"))
            parts.append(self.sp())
            parts.append(self.expr(cd.ty))
        if cd.value is not None:
            parts.append(self.sp())
            parts.append(self.t("="))
            parts.append(self.rhs(cd.value))
        return D.concat(parts)

    def import_decl(self, it: ast.ImportDecl) -> D.Doc:
        """``import a.b.c [as x]``, ``import a.*``, ``import ./a/b``,
        ``import ../c``: no spaces inside the path (decisions D-298)."""
        parts: list[D.Doc] = [self.t("import"), self.sp()]
        c = self.c
        while True:
            t = c.peek(0)
            if t is None or t.span.start >= it.span.end:
                break
            if t.kind == "kw" and t.text == "as":
                parts.append(self.sp())
                parts.append(self.t("as"))
                parts.append(self.sp())
                continue
            parts.append(c.tok_any())
        return D.concat(parts)

    def extern_block(self, eb: ast.ExternBlock) -> D.Doc:
        parts: list[D.Doc] = [self.t("extern"), self.sp(), self.c.tok_any(), self.sp()]
        members: list[ast.Node] = []
        for f in eb.fns:
            members.append(f)
        parts.append(self.member_body(members, "extern"))
        return D.concat(parts)

    def extern_fn(self, f: ast.FnDecl) -> D.Doc:
        parts: list[D.Doc] = [self.item_attrs(f.attrs), self.visibility(f.is_pub, f.pub_package), self.fn_decl(f)]
        return D.concat(parts)

    # -- blocks and statements -----------------------------------------------

    def one_line_ok(self, b: ast.Block) -> bool:
        """``b`` may stay on one line (decisions D-300): the source had its
        braces on one line, it holds at most one statement and no comment."""
        n = len(b.stmts)
        if b.tail is not None:
            n += 1
        if n > 1:
            return False
        brace = self.c.text.find("{", b.span.start)
        if brace < 0 or self.newline_after_brace(brace):
            return False
        return not self.c.comments_between(b.span.start, b.end_span.end)

    def block(self, b: ast.Block, allow_one_line: bool = True, inline: bool = False) -> D.Doc:
        """``{ stmts tail }``: on one line only when the source had it on
        one line, it holds at most one statement, has no comment and fits
        (decisions D-300)."""
        c = self.c
        open_tok = c.peek(0)
        if open_tok is None:
            raise c.fail("{")
        close_off = b.end_span.start
        n = len(b.stmts)
        if b.tail is not None:
            n += 1
        open_doc = D.concat([self.t("{"), c.trailing()])
        if n == 0:
            if not c.has_comment_before(close_off):
                return D.concat([open_doc, self.t("}")])
            inner = c.leading(False, True)
            return D.concat([open_doc, D.indent([inner]), D.hardline(), self.t("}")])
        one_line = allow_one_line and n == 1 and not self.newline_after_brace(open_tok.span.start) and \
            not c.comments_between(open_tok.span.start, b.end_span.end) and len(c.pending) == 0
        body: list[D.Doc] = []
        k = 0
        for st in b.stmts:
            if k > 0:
                body.append(D.hardline())
                if c.blank_before_next():
                    body.append(D.blank())
            body.append(c.leading(k > 0))
            body.append(self.stmt(st))
            body.append(c.trailing())
            k += 1
        if b.tail is not None:
            if k > 0:
                body.append(D.hardline())
                if c.blank_before_next():
                    body.append(D.blank())
            body.append(c.leading(k > 0))
            body.append(self.expr(b.tail))
            body.append(c.trailing())
        dangling = c.leading(True, True)
        if one_line and D.has_hard_break(D.concat(body)):
            one_line = False
        if one_line and inline:
            # Part of an `if` / `else` chain laid out as one group.
            return D.concat([open_doc, D.indent([D.line(), D.concat(body), dangling]), D.line(), self.t("}")])
        if one_line:
            return D.group([open_doc, D.indent([D.line(), D.concat(body), dangling]), D.line(), self.t("}")])
        return D.concat([open_doc, D.indent([D.hardline(), D.concat(body), dangling]), D.hardline(), self.t("}")])

    def newline_after_brace(self, brace: int) -> bool:
        """The source has a newline right after the ``{`` at ``brace``
        (the author-controlled bit of the one-line rule, decisions D-300)."""
        text = self.c.text
        k = brace + 1
        while k < len(text) and (text[k] == " " or text[k] == "\t"):
            k += 1
        return k < len(text) and text[k] == "\n"

    def same_line(self, a: int, b: int) -> bool:
        return self.c.text.find("\n", a, b) < 0

    def stmt(self, st: ast.Stmt) -> D.Doc:
        if isinstance(st, ast.Let):
            parts: list[D.Doc] = [self.t("let"), self.sp(), self.pattern(st.pattern)]
            if st.ty is not None:
                parts.append(self.t(":"))
                parts.append(self.sp())
                parts.append(self.expr(st.ty))
            parts.append(self.sp())
            parts.append(self.t("="))
            parts.append(self.rhs(st.value))
            return D.concat(parts)
        if isinstance(st, ast.Var):
            parts = [self.t("var"), self.sp(), self.t(st.name)]
            if st.ty is not None:
                parts.append(self.t(":"))
                parts.append(self.sp())
                parts.append(self.expr(st.ty))
            parts.append(self.sp())
            parts.append(self.t("="))
            parts.append(self.rhs(st.value))
            return D.concat(parts)
        if isinstance(st, ast.Assign):
            return D.concat([self.expr(st.target), self.sp(), self.t(st.op), self.rhs(st.value)])
        if isinstance(st, ast.ExprStmt):
            return self.expr(st.expr)
        if isinstance(st, ast.Defer):
            return D.concat([self.t("defer"), self.sp(), self.block(st.body)])
        if isinstance(st, ast.ErrDefer):
            return D.concat([self.t("errdefer"), self.sp(), self.expr(st.call)])
        if isinstance(st, ast.ConstStmt):
            return self.const_decl(st.decl)
        raise FmtError(f"unknown statement {type(st).__name__}", st.span.start)

    def rhs(self, value: ast.Expr) -> D.Doc:
        """The right-hand side after ``=``: its own groups break first; a
        break after ``=`` is the last resort, for an atom (decisions
        D-302).  A raw string the source started on the next line stays
        there."""
        c = self.c
        tr = c.trailing()
        if isinstance(value, ast.StrLit) and value.is_raw and c.newline_before_next():
            return D.concat([tr, D.indent([D.hardline(), self.expr(value)])])
        if is_atom(value) and not c.comments_between(value.span.start, value.span.end):
            return D.concat([tr, D.group([D.indent([D.line(), self.expr(value)])])])
        if c.has_comment_before(c.next_offset()):
            return D.concat([tr, D.indent([D.line(), self.expr(value)])])
        return D.concat([tr, self.sp(), self.expr(value)])

    # -- bracketed lists -------------------------------------------------------

    def entry_doc(self, e: Entry) -> D.Doc:
        k = e.kind
        n = e.node
        if k == "expr":
            assert isinstance(n, ast.Expr)
            return self.expr(n)
        if k == "pattern":
            assert isinstance(n, ast.Pattern)
            return self.pattern(n)
        if k == "param":
            assert isinstance(n, ast.Param)
            return self.param(n)
        if k == "variadic":
            return self.t("...")
        if k == "kwarg":
            assert isinstance(n, tuple)
            name = n[0]
            v = n[1]
            return D.concat([self.t(name), self.sp(), self.t("="), self.sp(), self.expr(v)])
        if k == "capture":
            assert isinstance(n, ast.Capture)
            parts: list[D.Doc] = []
            if n.mode == "ref" or n.mode == "mut":
                parts.append(self.t("&"))
            if n.mode == "mut":
                parts.append(self.t("mut"))
                parts.append(self.sp())
            parts.append(self.t(n.name))
            return D.concat(parts)
        if k == "fieldinit":
            assert isinstance(n, ast.FieldInit)
            parts = [self.t(n.name)]
            if self.c.at(":"):
                parts.append(self.t(":"))
                parts.append(self.c.trailing())
                parts.append(self.sp())
                parts.append(self.expr(n.value))
            return D.concat(parts)
        if k == "fieldpat":
            assert isinstance(n, ast.FieldPat)
            parts = [self.t(n.name)]
            if self.c.at(":"):
                parts.append(self.t(":"))
                parts.append(self.sp())
                parts.append(self.pattern(n.pattern))
            return D.concat(parts)
        if k == "rest":
            return self.t("..")
        if k == "arm":
            assert isinstance(n, ast.MatchArm)
            return D.concat([self.pattern(n.pattern), self.sp(), self.t("=>"), self.arm_body(n.body)])
        if k == "field":
            assert isinstance(n, ast.FieldDecl)
            return D.concat([self.visibility(n.is_pub, n.pub_package), self.t(n.name), self.t(":"), self.sp(),
                             self.expr(n.ty)])
        if k == "variant":
            assert isinstance(n, ast.VariantDecl)
            parts = [self.t(n.name)]
            if n.payload is not None:
                parts.append(self.variant_payload(n.payload))
            return D.concat(parts)
        raise FmtError(f"unknown list entry {k}")

    def bracket_list(self, open_text: str, close_text: str, entries: list[Entry], kind: str, keep_single: bool,
                     brk: bool = False) -> D.Doc:
        """``open e1, e2, .. close``: on one line when it fits, else one
        element per line at +4 with a trailing comma (decisions D-299).
        ``kind``: "call" (a trailing comma means nothing, so a single
        element gets one too), "tuple" (a 1-tuple keeps its comma),
        "single" (no comma is ever added after a single element: a payload,
        a variant pattern).  ``keep_single``: the source's comma after a
        single element is kept in both layouts."""
        c = self.c
        open_doc = self.t(open_text)
        tr_open = c.trailing()
        if len(entries) == 0:
            if c.has_comment_before(c.next_offset()):
                inner = c.leading(False, True)
                return D.concat([open_doc, tr_open, D.indent([inner]), D.hardline(), self.t(close_text)])
            return D.concat([open_doc, tr_open, self.t(close_text)])
        before = c.comments_out
        body: list[D.Doc] = []
        n = len(entries)
        k = 0
        last_kind = entries[n - 1].kind
        while k < n:
            if k > 0:
                body.append(D.line())
            body.append(c.leading(False))
            body.append(self.entry_doc(entries[k]))
            if k < n - 1:
                body.append(self.t(","))
                body.append(c.trailing())
            k += 1
        # The trailing comma.
        no_comma = last_kind == "variadic" or last_kind == "rest"
        last_node = entries[n - 1].node
        if isinstance(last_node, ast.StrLit) and last_node.is_raw:
            no_comma = True  # a `\\` line ends its line: no comma after it (D-299)
        if c.at(","):
            if n == 1 and keep_single:
                body.append(self.t(","))
            elif no_comma:
                body.append(self.t(","))
            else:
                body.append(c.tok_if_break(","))
        elif not no_comma and (n > 1 or kind == "call"):
            d = D.text(",")
            d.attach = True
            body.append(D.if_break([d]))
        body.append(c.trailing())
        dangling = c.leading(False, True)
        if c.comments_out > before:
            brk = True
        close_doc = self.t(close_text)
        return D.group([open_doc, tr_open, D.indent([D.softline(), D.concat(body), dangling]), D.softline(),
                        close_doc], brk)

    def brace_list(self, entries: list[Entry], kind: str, brk: bool, keep_comma: bool = False) -> D.Doc:
        """``{ e1, e2 }`` (struct literal and pattern fields, match arms,
        field-only type bodies): one line with spaces inside when it fits,
        else one member per line with a comma after each (decisions
        D-300).  ``brk``: the source had a newline after ``{``.
        ``keep_comma``: the source's trailing comma is kept, or left out, in
        both layouts -- a struct literal a macro may take as its tokens
        (``StructLit.raw``, decisions D-318)."""
        c = self.c
        open_tok = c.peek(0)
        open_doc = self.t("{")
        tr_open = c.trailing()
        if open_tok is not None and c.newline_before_next():
            brk = True
        if len(entries) == 0:
            if c.has_comment_before(c.next_offset()):
                inner = c.leading(False, True)
                return D.concat([open_doc, tr_open, D.indent([inner]), D.hardline(), self.t("}")])
            return D.concat([open_doc, tr_open, self.t("}")])
        before = c.comments_out
        body: list[D.Doc] = []
        n = len(entries)
        k = 0
        last_kind = entries[n - 1].kind
        while k < n:
            if k > 0:
                body.append(D.line())
                if kind == "members" and c.blank_before_next():
                    body.append(D.blank())
            body.append(c.leading(kind == "members" and k > 0))
            body.append(self.entry_doc(entries[k]))
            if k < n - 1:
                if c.at(","):
                    body.append(self.t(","))
                else:
                    d = D.text(",")
                    d.attach = True
                    body.append(d)  # a match arm with a block body (synth)
                body.append(c.trailing())
            k += 1
        if last_kind != "rest":
            if c.at(",") and keep_comma:
                body.append(self.t(","))
            elif c.at(","):
                body.append(c.tok_if_break(","))
            elif not keep_comma:
                d = D.text(",")
                d.attach = True
                body.append(D.if_break([d]))
        body.append(c.trailing())
        dangling = c.leading(kind == "members", True)
        if c.comments_out > before:
            brk = True
        close_doc = self.t("}")
        return D.group([open_doc, tr_open, D.indent([D.line(), D.concat(body), dangling]), D.line(), close_doc],
                       brk)

    def builtin_args(self, args: list[ast.Expr], kwargs: list[tuple[str, ast.Expr]]) -> D.Doc:
        if len(kwargs) == 0:
            return self.call_args(args)
        entries: list[Entry] = []
        for a in args:
            entries.append(Entry(a, "expr"))
        for kw in kwargs:
            entries.append(Entry(kw, "kwarg"))
        return self.bracket_list("(", ")", entries, "call", False)

    def call_args(self, args: list[ast.Expr]) -> D.Doc:
        """A call's arguments, with the last-argument hug (decisions
        D-299): a closure, block, raw group or non-empty struct or array
        literal as the last argument keeps its opening bracket on the
        call's line when the other arguments fit there."""
        c = self.c
        entries: list[Entry] = []
        for a in args:
            entries.append(Entry(a, "expr"))
        n = len(args)
        if n == 0 or not is_huggable(args[n - 1]):
            return self.bracket_list("(", ")", entries, "call", False)
        k = 0
        while k < n - 1:
            if is_huggable(args[k]):
                return self.bracket_list("(", ")", entries, "call", False)
            k += 1
        # Comments anywhere in the arguments: the plain list.
        start = c.next_offset()
        if c.has_comment_before(start) or self.list_level_comment(start, args):
            return self.bracket_list("(", ")", entries, "call", False)
        open_doc = self.t("(")
        docs: list[D.Doc] = []
        commas: list[D.Doc] = []
        k = 0
        while k < n:
            docs.append(self.expr(args[k]))
            if k < n - 1:
                commas.append(self.t(","))
            k += 1
        trailing_src: D.Doc | None = None
        if c.at(","):
            trailing_src = c.tok_if_break(",")
        close_doc = self.t(")")
        # State 0 / 1: everything on the call's line (the last argument's
        # own groups may break); state 2: one argument per line.
        flat: list[D.Doc] = [open_doc]
        k = 0
        while k < n:
            flat.append(docs[k])
            if k < n - 1:
                flat.append(commas[k])
                flat.append(self.sp())
            k += 1
        if trailing_src is not None:
            flat.append(trailing_src)
        flat.append(close_doc)
        hug = D.concat(flat)
        last = docs[n - 1]
        hug2_parts: list[D.Doc] = []
        for p in flat:
            if p is last:
                hug2_parts.append(D.group([last], True))
            else:
                hug2_parts.append(p)
        hug2 = D.concat(hug2_parts)
        body: list[D.Doc] = []
        k = 0
        while k < n:
            if k > 0:
                body.append(D.line())
            body.append(docs[k])
            if k < n - 1:
                body.append(commas[k])
            k += 1
        if trailing_src is not None:
            body.append(trailing_src)
        else:
            d = D.text(",")
            d.attach = True
            body.append(D.if_break([d]))
        broken = D.group([open_doc, D.indent([D.softline(), D.concat(body)]), D.softline(), close_doc], True)
        return D.cond_group([hug, hug2, broken])

    def list_level_comment(self, start: int, args: list[ast.Expr]) -> bool:
        """A comment between ``start`` and the ``)`` after ``args`` that is
        not inside an argument (one before or after an argument)."""
        c = self.c
        end = args[len(args) - 1].span.end
        # The `)` (or a trailing `,`) follows the last argument.
        j = c.pos
        while j < c.tok_limit and c.toks[j].span.start < end:
            j += 1
        while j < c.tok_limit and c.toks[j].text != ")":
            j += 1
        if j < c.tok_limit:
            end = c.toks[j].span.start
        k = c.cpos
        while k < c.com_limit:
            off = c.comments[k].span.start
            if off >= end:
                return False
            if off >= start:
                inside = False
                for a in args:
                    if a.span.start <= off and off < a.span.end:
                        inside = True
                        break
                if not inside:
                    return True
            k += 1
        return False

    # -- expressions ----------------------------------------------------------

    def expr(self, e: ast.Expr) -> D.Doc:
        c = self.c
        if isinstance(e, ast.Name):
            return self.t(e.ident)
        if isinstance(e, ast.IntLit) or isinstance(e, ast.FloatLit) or isinstance(e, ast.CharLit) \
                or isinstance(e, ast.BoolLit) or isinstance(e, ast.NullLit):
            return c.tok_any()
        if isinstance(e, ast.StrLit):
            if e.is_raw:
                return c.raw_string()
            return c.tok_any()
        if isinstance(e, ast.DotName):
            return D.concat([self.t("."), c.tok_any()])
        if isinstance(e, ast.Field) or isinstance(e, ast.Call) or isinstance(e, ast.Try) \
                or isinstance(e, ast.Index) or isinstance(e, ast.SliceExpr):
            return self.postfix_chain(e)
        if isinstance(e, ast.Binary):
            return self.binary(e)
        if isinstance(e, ast.Unary):
            return self.unary(e)
        if isinstance(e, ast.Cast):
            return D.concat([self.expr(e.expr), self.sp(), self.t("as"), self.sp(), self.expr(e.ty)])
        if isinstance(e, ast.Paren):
            return D.concat([self.t("("), self.expr(e.inner), self.t(")")])
        if isinstance(e, ast.Tuple):
            entries: list[Entry] = []
            for x in e.elems:
                entries.append(Entry(x, "expr"))
            return self.bracket_list("(", ")", entries, "tuple", True)
        if isinstance(e, ast.ArrayLit):
            entries = []
            for x in e.elems:
                entries.append(Entry(x, "expr"))
            return self.bracket_list("[", "]", entries, "tuple", False)
        if isinstance(e, ast.ArrayType):
            return D.concat([self.t("["), self.expr(e.length), self.t("]"), self.expr(e.elem)])
        if isinstance(e, ast.SliceType):
            parts: list[D.Doc] = [self.t("["), self.t("]")]
            if e.mut:
                parts.append(self.t("mut"))
                parts.append(self.sp())
            parts.append(self.expr(e.elem))
            return D.concat(parts)
        if isinstance(e, ast.StructLit):
            entries = []
            for f in e.fields:
                entries.append(Entry(f, "fieldinit"))
            return D.concat([self.expr(e.ty), self.sp(), self.brace_list(entries, "fields", False,
                                                                        e.raw is not None)])
        if isinstance(e, ast.Block):
            return self.block_expr(e)
        if isinstance(e, ast.If):
            return self.if_expr(e)
        if isinstance(e, ast.Match):
            return self.match_expr(e)
        if isinstance(e, ast.While):
            return D.concat([self.t("while"), self.sp(), self.expr(e.cond), self.sp(), self.block(e.body)])
        if isinstance(e, ast.For):
            parts = []
            if e.is_comptime:
                parts.append(c.tok_any())  # `comptime` / `inline`
                parts.append(self.sp())
            parts.append(self.t("for"))
            parts.append(self.sp())
            parts.append(self.pattern(e.pattern))
            parts.append(self.sp())
            parts.append(self.t("in"))
            parts.append(self.sp())
            parts.append(self.expr(e.iter))
            parts.append(self.sp())
            parts.append(self.block(e.body))
            return D.concat(parts)
        if isinstance(e, ast.Loop):
            return D.concat([self.t("loop"), self.sp(), self.block(e.body)])
        if isinstance(e, ast.Break):
            if e.value is None:
                return self.t("break")
            return D.concat([self.t("break"), self.sp(), self.expr(e.value)])
        if isinstance(e, ast.Continue):
            return self.t("continue")
        if isinstance(e, ast.Return):
            if e.value is None:
                return self.t("return")
            return D.concat([self.t("return"), self.sp(), self.expr(e.value)])
        if isinstance(e, ast.Closure):
            return self.closure(e)
        if isinstance(e, ast.Quote):
            return D.concat([self.t("quote"), self.sp(), c.verbatim(e.open_span.start, e.close_span.end)])
        if isinstance(e, ast.RawGroup):
            return c.verbatim(e.span.start, e.span.end)
        if isinstance(e, ast.BuiltinCall):
            return D.concat([self.t("@" + e.name), self.builtin_args(e.args, e.kwargs)])
        if isinstance(e, ast.StructType) or isinstance(e, ast.EnumType) or isinstance(e, ast.UnionType) \
                or isinstance(e, ast.InterfaceType):
            return self.type_decl(e)
        if isinstance(e, ast.DynType) or isinstance(e, ast.DynConvert):
            return self.dyn(e)
        if isinstance(e, ast.PtrType):
            return D.concat([self.t("*"), self.t("mut"), self.sp(), self.expr(e.pointee)])
        if isinstance(e, ast.OptionalType):
            if c.at("??"):
                inner = e.inner
                if not isinstance(inner, ast.OptionalType):
                    raise c.fail("?")
                return D.concat([self.t("??"), self.expr(inner.inner)])
            return D.concat([self.t("?"), self.expr(e.inner)])
        if isinstance(e, ast.ErrorUnionType):
            if e.error is None:
                return D.concat([self.t("!"), self.expr(e.ok)])
            return D.concat([self.expr(e.error), self.t("!"), self.expr(e.ok)])
        if isinstance(e, ast.FnTypeExpr):
            return self.fn_type(e)
        raise FmtError(f"unknown expression {type(e).__name__}", e.span.start)

    def unary(self, e: ast.Unary) -> D.Doc:
        c = self.c
        op = e.op
        if op == "not" or op == "try":
            return D.concat([self.t(op), self.sp(), self.expr(e.operand)])
        if op == "&mut":
            return D.concat([self.t("&"), self.t("mut"), self.sp(), self.expr(e.operand)])
        if op == "*" and c.at("**"):
            inner = e.operand
            if isinstance(inner, ast.Unary) and inner.op == "*":
                return D.concat([self.t("**"), self.expr(inner.operand)])
            if isinstance(inner, ast.PtrType):
                return D.concat([self.t("**"), self.t("mut"), self.sp(), self.expr(inner.pointee)])
            raise c.fail("*")
        return D.concat([self.t(op), self.expr(e.operand)])

    def binary(self, e: ast.Binary) -> D.Doc:
        """A chain of one operator class: break after each operator at +4
        (``a +`` / ``b``), except ``|>`` and ``??``, which break before
        (decisions D-303); ``..`` takes no spaces and never breaks."""
        c = self.c
        if e.op == "..":
            return D.concat([self.expr(e.lhs), self.t(".."), self.expr(e.rhs)])
        cls = binary_class(e.op)
        # Flatten the chain: left-associative operators nest on the left,
        # `??` (right-associative) on the right.
        operands: list[ast.Expr] = []
        ops: list[str] = []
        if e.op == "??":
            cur: ast.Expr = e
            while isinstance(cur, ast.Binary) and cur.op == "??":
                operands.append(cur.lhs)
                ops.append("??")
                cur = cur.rhs
            operands.append(cur)
        else:
            stack: list[ast.Binary] = []
            cur = e
            while isinstance(cur, ast.Binary) and cur.op != ".." and binary_class(cur.op) == cls:
                stack.append(cur)
                cur = cur.lhs
            operands.append(cur)
            k = len(stack) - 1
            while k >= 0:
                ops.append(stack[k].op)
                operands.append(stack[k].rhs)
                k -= 1
        first = self.operand(operands[0], cls)
        rest: list[D.Doc] = []
        before_op = e.op == "|>" or e.op == "??"
        k = 0
        while k < len(ops):
            # A trailing comment between an operand and its operator (the
            # operator starting the next source line) stays on the
            # operand's line: before a `|>` / `??` break, after the other
            # operators (`y +  // c`).
            tr = c.trailing()
            if before_op:
                rest.append(tr)
                rest.append(D.line())
                rest.append(self.t(ops[k]))
                rest.append(c.trailing())
                rest.append(self.sp())
                rest.append(self.operand(operands[k + 1], cls))
            else:
                rest.append(self.sp())
                rest.append(self.t(ops[k]))
                rest.append(tr)
                rest.append(c.trailing())
                rest.append(D.line())
                rest.append(self.operand(operands[k + 1], cls))
            k += 1
        last = operands[len(operands) - 1]
        if is_block_like(last) and not c.comments_between(e.span.start, e.span.end):
            # `o ?? {` / `x == if c {`: a block-like last operand keeps its
            # `{` on the operator's line (a conditional group: its own
            # breaks do not break the chain, decisions D-303).
            flat = D.concat([first, D.concat(rest)])
            return D.cond_group([flat, D.concat([first, D.indent(rest)])])
        return D.group([first, D.indent(rest)])

    def operand(self, e: ast.Expr, cls: int) -> D.Doc:
        return self.expr(e)

    def postfix_chain(self, e: ast.Expr) -> D.Doc:
        """Calls, fields, indexes and ``?`` on a head: a chain with two or
        more method calls breaks before each ``.name(`` (all or nothing,
        decisions D-303); fields and tuple indexes stay on their receiver."""
        links: list[ast.Expr] = []
        cur = e
        while True:
            if isinstance(cur, ast.Field):
                links.append(cur)
                cur = cur.base
            elif isinstance(cur, ast.Call) and not cur.paren_less:
                links.append(cur)
                cur = cur.callee
            elif isinstance(cur, ast.Try):
                links.append(cur)
                cur = cur.operand
            elif isinstance(cur, ast.Index) or isinstance(cur, ast.SliceExpr):
                links.append(cur)
                cur = cur.base
            else:
                break
        # links are outermost first; the head is ``cur``.
        links.reverse()
        methods = 0
        k = 0
        while k < len(links):
            lk = links[k]
            if isinstance(lk, ast.Field) and k + 1 < len(links):
                nx = links[k + 1]
                if isinstance(nx, ast.Call) and nx.callee is lk:
                    methods += 1
            k += 1
        head: D.Doc
        if isinstance(cur, ast.Call) and cur.paren_less:
            head = self.paren_less(cur)
        else:
            head = self.expr(cur)
        breakable = methods >= 2
        out: list[D.Doc] = [head]
        tail: list[D.Doc] = []
        k = 0
        while k < len(links):
            lk = links[k]
            # A trailing comment before a line-leading `.` stays on the
            # receiver's line (D-317), never between `.` and its name.
            tr: D.Doc = D.EMPTY
            if isinstance(lk, ast.Field):
                tr = self.c.trailing()
            d = self.link(lk)
            is_method = False
            if isinstance(lk, ast.Field) and k + 1 < len(links):
                nx = links[k + 1]
                if isinstance(nx, ast.Call) and nx.callee is lk:
                    is_method = True
            has_tr = tr is not D.EMPTY
            if has_tr:
                # The comment ends the line: the rest of the chain goes on
                # the next lines at +4, as a broken chain would.
                tail.append(tr)
                tail.append(D.hardline())
            elif breakable and is_method:
                tail.append(D.softline())
            if (breakable and is_method) or len(tail) > 0:
                tail.append(d)
            else:
                out.append(d)
            k += 1
        if len(tail) == 0:
            return D.concat(out)
        return D.group([D.concat(out), D.indent(tail)])

    def link(self, lk: ast.Expr) -> D.Doc:
        c = self.c
        if isinstance(lk, ast.Field):
            return D.concat([self.t("."), c.tok_any()])
        if isinstance(lk, ast.Try):
            return self.t("?")
        if isinstance(lk, ast.Index):
            return D.concat([self.t("["), self.expr(lk.index), self.t("]")])
        if isinstance(lk, ast.SliceExpr):
            parts: list[D.Doc] = [self.t("[")]
            if lk.lo is not None:
                parts.append(self.expr(lk.lo))
            parts.append(self.t(".."))
            if lk.hi is not None:
                parts.append(self.expr(lk.hi))
            parts.append(self.t("]"))
            return D.concat(parts)
        assert isinstance(lk, ast.Call)
        args = lk.args
        if lk.trailing_group:
            n = len(args)
            group_arg = args[n - 1]
            parts = []
            if c.at("("):
                parts.append(self.call_args(args[0:n - 1]))
            parts.append(self.sp())
            parts.append(self.expr(group_arg))
            return D.concat(parts)
        return self.call_args(args)

    def paren_less(self, call: ast.Call) -> D.Doc:
        return D.concat([self.expr(call.callee), self.sp(), self.expr(call.args[0])])

    def block_expr(self, b: ast.Block) -> D.Doc:
        c = self.c
        if b.is_unsafe and c.at("unsafe"):
            return D.concat([self.t("unsafe"), self.sp(), self.block(b)])
        if b.is_comptime and c.at("comptime"):
            if c.peek_text(1) == "{" and not (len(b.stmts) == 0 and b.tail is not None
                                               and b.end_span.start == b.end_span.end):
                return D.concat([self.t("comptime"), self.sp(), self.block(b)])
            # `comptime e` (D-040): the same node as `comptime { e }`.
            assert b.tail is not None
            return D.concat([self.t("comptime"), self.sp(), self.expr(b.tail)])
        return self.block(b)

    def if_expr(self, e: ast.If, inline: bool = False, expanded: bool = False) -> D.Doc:
        """``if c { a } else if d { b } else { c }``: when every block may
        stay on one line, the chain is one group -- all on one line, or
        every block expanded (decisions D-300)."""
        c = self.c
        top = False
        if not inline and not expanded:
            chain_ok = True
            cur: ast.Expr | None = e
            while isinstance(cur, ast.If):
                if not self.one_line_ok(cur.then):
                    chain_ok = False
                    break
                nxt = cur.else_
                if isinstance(nxt, ast.Block):
                    if not self.one_line_ok(nxt):
                        chain_ok = False
                    break
                cur = nxt
            if chain_ok:
                inline = True
                top = True
        # A chain that cannot be one line has every block expanded.
        one = inline or top
        parts: list[D.Doc] = []
        if e.is_comptime and c.at("comptime"):
            parts.append(self.t("comptime"))
            parts.append(self.sp())
        parts.append(self.t("if"))
        parts.append(self.sp())
        parts.append(self.expr(e.cond))
        parts.append(self.sp())
        parts.append(self.block(e.then, one, inline))
        if e.else_ is not None:
            parts.append(self.sp())
            parts.append(self.t("else"))
            parts.append(self.sp())
            if isinstance(e.else_, ast.If):
                parts.append(self.if_expr(e.else_, inline, not one))
            else:
                parts.append(self.block(e.else_, one, inline))
        if top:
            return D.group(parts)
        return D.concat(parts)

    def match_expr(self, e: ast.Match) -> D.Doc:
        entries: list[Entry] = []
        for arm in e.arms:
            entries.append(Entry(arm, "arm"))
        return D.concat([self.t("match"), self.sp(), self.expr(e.scrutinee), self.sp(),
                         self.brace_list(entries, "arms", False)])

    def arm_body(self, body: ast.Expr) -> D.Doc:
        """After ``=>``: a comment there puts the body on the next line."""
        c = self.c
        if c.has_comment_before(c.next_offset()):
            return D.indent([c.trailing(), D.line(), self.expr(body)])
        return D.concat([self.sp(), self.expr(body)])

    def closure(self, e: ast.Closure) -> D.Doc:
        c = self.c
        parts: list[D.Doc] = [self.t("fn"), self.sp()]
        entries: list[Entry] = []
        for cap in e.captures:
            entries.append(Entry(cap, "capture"))
        if len(entries) == 0:
            parts.append(self.t("|"))
            parts.append(self.t("|"))
        else:
            parts.append(self.bracket_list("|", "|", entries, "single", False))
        parts.append(self.sp())
        parts.append(self.params(e.params, False))
        if e.ret is not None:
            parts.append(self.sp())
            parts.append(self.expr(e.ret))
        parts.append(self.sp())
        parts.append(self.block(e.body))
        return D.concat(parts)

    def fn_type(self, e: ast.FnTypeExpr) -> D.Doc:
        c = self.c
        parts: list[D.Doc] = []
        if e.is_extern_c:
            parts.append(self.t("extern"))
            parts.append(self.sp())
            parts.append(c.tok_any())
            parts.append(self.sp())
        parts.append(self.t("fn"))
        entries: list[Entry] = []
        for p in e.params:
            entries.append(Entry(p, "expr"))
        if e.variadic:
            entries.append(Entry(None, "variadic"))
        parts.append(self.bracket_list("(", ")", entries, "call", False))
        if e.ret is not None:
            parts.append(self.sp())
            parts.append(self.expr(e.ret))
        return D.concat(parts)

    def dyn(self, e: ast.Expr) -> D.Doc:
        c = self.c
        parts: list[D.Doc] = []
        if c.at("linear"):
            parts.append(self.t("linear"))
            parts.append(self.sp())
        parts.append(self.t("dyn"))
        parts.append(self.sp())
        if isinstance(e, ast.DynType):
            if e.shared:
                parts.append(self.t("&"))
            parts.append(self.expr(e.iface))
            return D.concat(parts)
        assert isinstance(e, ast.DynConvert)
        parts.append(self.expr(e.iface))
        parts.append(self.call_args([e.arg]))
        return D.concat(parts)

    def variant_payload(self, payload: ast.Expr) -> D.Doc:
        """``(T)``, ``(A, B)`` (shorthand for ``((A, B))``, D-040) or
        ``((A, B))``; ``A(u8,)`` is a 1-tuple and keeps its comma."""
        c = self.c
        if isinstance(payload, ast.Tuple) and c.peek_text(1) != "(" and payload.span.start == c.peek(1).span.start:
            entries: list[Entry] = []
            for x in payload.elems:
                entries.append(Entry(x, "expr"))
            return self.bracket_list("(", ")", entries, "tuple", True)
        return self.bracket_list("(", ")", [Entry(payload, "expr")], "single", True)

    # -- type declarations -----------------------------------------------------

    def type_decl(self, e: ast.Expr) -> D.Doc:
        c = self.c
        parts: list[D.Doc] = []
        attrs: list[ast.Attribute] = []
        if isinstance(e, ast.StructType) or isinstance(e, ast.EnumType) or isinstance(e, ast.UnionType) \
                or isinstance(e, ast.InterfaceType):
            for a in e.attrs:
                if a.span.start >= e.span.start:
                    attrs.append(a)
        for a in attrs:
            parts.append(self.attribute(a))
            parts.append(self.sp())
        if c.at("pub"):
            parts.append(self.t("pub"))
            if c.at("("):
                parts.append(self.t("("))
                parts.append(self.t("package"))
                parts.append(self.t(")"))
            parts.append(self.sp())
            parts.append(self.t("destructure"))
            parts.append(self.sp())
        if c.at("linear"):
            parts.append(self.t("linear"))
            parts.append(self.sp())
        members: list[ast.Node] = []
        if isinstance(e, ast.StructType):
            parts.append(self.t("struct"))
            for f in e.fields:
                members.append(f)
            for d in e.decls:
                members.append(d)
            kind = "struct"
        elif isinstance(e, ast.UnionType):
            parts.append(self.t("union"))
            for f in e.fields:
                members.append(f)
            for d in e.decls:
                members.append(d)
            kind = "struct"
        elif isinstance(e, ast.EnumType):
            parts.append(self.t("enum"))
            if e.tag_ty is not None:
                parts.append(self.t("("))
                parts.append(self.expr(e.tag_ty))
                parts.append(self.t(")"))
            for v in e.variants:
                members.append(v)
            for d in e.decls:
                members.append(d)
            kind = "enum"
        else:
            assert isinstance(e, ast.InterfaceType)
            parts.append(self.t("interface"))
            for em in e.embeds:
                members.append(em)
            for d in e.decls:
                members.append(d)
            kind = "interface"
        parts.append(self.sp())
        sort_by_start(members)
        parts.append(self.member_body(members, kind))
        return D.concat(parts)

    def member_body(self, members: list[ast.Node], kind: str) -> D.Doc:
        """A type body or an extern block.  Fields / variants only, without
        comments: a comma list (``brace_list``).  With a method, an
        interface with more than one member, a comment, an extern block:
        one member per line (decisions D-300)."""
        c = self.c
        open_tok = c.peek(0)
        if open_tok is None:
            raise c.fail("{")
        only_fields = kind != "interface" and kind != "extern"
        for m in members:
            if not (isinstance(m, ast.FieldDecl) or isinstance(m, ast.VariantDecl)):
                only_fields = False
        close_off = self.closing_brace_offset(open_tok)
        has_comments = c.comments_between(open_tok.span.start, close_off)
        if only_fields and not has_comments:
            entries: list[Entry] = []
            for m in members:
                if isinstance(m, ast.FieldDecl):
                    entries.append(Entry(m, "field"))
                else:
                    entries.append(Entry(m, "variant"))
            return self.brace_list(entries, "members", False)
        open_doc = D.concat([self.t("{"), c.trailing()])
        if len(members) == 0:
            if not c.has_comment_before(c.next_offset()):
                return D.concat([open_doc, self.t("}")])
            inner = c.leading(False, True)
            return D.concat([open_doc, D.indent([inner]), D.hardline(), self.t("}")])
        one_line = (kind == "interface" or kind == "extern") and len(members) == 1 and \
            not self.newline_after_brace(open_tok.span.start) \
            and not has_comments
        body: list[D.Doc] = []
        k = 0
        for m in members:
            if k > 0:
                body.append(D.hardline())
                if c.blank_before_next():
                    body.append(D.blank())
            body.append(c.leading(k > 0))
            body.append(self.member(m, kind))
            if isinstance(m, ast.FieldDecl) or isinstance(m, ast.VariantDecl):
                if c.at(","):
                    body.append(self.t(","))
                else:
                    d = D.text(",")
                    d.attach = True
                    body.append(d)
            elif c.at(",") and kind == "interface":
                body.append(c.skip(","))
            body.append(c.trailing())
            k += 1
        dangling = c.leading(True, True)
        if one_line:
            return D.group([open_doc, D.indent([D.line(), D.concat(body), dangling]), D.line(), self.t("}")])
        return D.concat([open_doc, D.indent([D.hardline(), D.concat(body), dangling]), D.hardline(), self.t("}")])

    def closing_brace_offset(self, open_tok: Token) -> int:
        """The offset of the ``}`` matching the ``{`` at the cursor."""
        c = self.c
        depth = 0
        j = c.pos
        while j < len(c.toks):
            t = c.toks[j]
            if t.kind == "punct" and t.text == "{":
                depth += 1
            elif t.kind == "punct" and t.text == "}":
                depth -= 1
                if depth == 0:
                    return t.span.start
            j += 1
        return len(c.text)

    def member(self, m: ast.Node, kind: str) -> D.Doc:
        if isinstance(m, ast.FieldDecl):
            return self.entry_doc(Entry(m, "field"))
        if isinstance(m, ast.VariantDecl):
            return self.entry_doc(Entry(m, "variant"))
        if kind == "extern":
            assert isinstance(m, ast.FnDecl)
            return self.extern_fn(m)
        if isinstance(m, ast.FnDecl) or isinstance(m, ast.ConstDecl):
            return self.item(m)
        if isinstance(m, ast.Expr):
            return self.expr(m)  # an embedded interface
        raise FmtError(f"unknown member {type(m).__name__}", m.span.start)

    # -- patterns ----------------------------------------------------------------

    def pattern(self, p: ast.Pattern) -> D.Doc:
        """A pattern, with the parentheses the parser drops around a single
        pattern (``(x)``)."""
        c = self.c
        opens = 0
        parts: list[D.Doc] = []
        while c.at("(") and c.next_offset() < p.span.start:
            parts.append(self.t("("))
            opens += 1
        parts.append(self.pattern_inner(p))
        while opens > 0:
            parts.append(self.t(")"))
            opens -= 1
        return D.concat(parts)

    def pattern_inner(self, p: ast.Pattern) -> D.Doc:
        c = self.c
        if isinstance(p, ast.WildPat):
            return self.t("_")
        if isinstance(p, ast.BindPat):
            return self.t(p.name)
        if isinstance(p, ast.LitPat):
            if c.at("-"):
                return D.concat([self.t("-"), c.tok_any()])
            return self.expr(p.value)
        if isinstance(p, ast.EnumPat):
            parts: list[D.Doc] = [self.expr(p.path)]
            if p.sub is not None:
                sub = p.sub
                nxt = c.peek(1)
                if isinstance(sub, ast.TuplePat) and nxt is not None and nxt.text != "(" and \
                        sub.span.start == nxt.span.start:
                    entries: list[Entry] = []
                    for x in sub.elems:
                        entries.append(Entry(x, "pattern"))
                    parts.append(self.bracket_list("(", ")", entries, "tuple", True))
                else:
                    parts.append(self.bracket_list("(", ")", [Entry(sub, "pattern")], "single", True))
            return D.concat(parts)
        if isinstance(p, ast.StructPat):
            entries = []
            for fp in p.fields:
                entries.append(Entry(fp, "fieldpat"))
            if p.has_rest:
                entries.append(Entry(None, "rest"))
            return D.concat([self.expr(p.path), self.sp(), self.brace_list(entries, "fields", False)])
        if isinstance(p, ast.TuplePat):
            entries = []
            for x in p.elems:
                entries.append(Entry(x, "pattern"))
            return self.bracket_list("(", ")", entries, "tuple", True)
        if isinstance(p, ast.OrPat):
            rest: list[D.Doc] = []
            first = self.pattern(p.alts[0])
            k = 1
            while k < len(p.alts):
                # A trailing comment before a line-leading `|` goes after
                # the `|` (the operator rule, D-317).
                tr = c.trailing()
                rest.append(self.sp())
                rest.append(self.t("|"))
                rest.append(tr)
                rest.append(c.trailing())
                rest.append(D.line())
                rest.append(self.pattern(p.alts[k]))
                k += 1
            return D.group([first, D.indent(rest)])
        raise FmtError(f"unknown pattern {type(p).__name__}", p.span.start)


def sort_by_start(nodes: list[ast.Node]) -> None:
    """Insertion sort by span start (members are nearly sorted)."""
    k = 1
    while k < len(nodes):
        j = k
        while j > 0 and nodes[j - 1].span.start > nodes[j].span.start:
            tmp = nodes[j - 1]
            nodes[j - 1] = nodes[j]
            nodes[j] = tmp
            j -= 1
        k += 1
