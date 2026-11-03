"""Code as comptime values: ``Tokens``, ``Token``, ``Group``, ``Ast(K)``
(spec 6.4, 8.4; phase 4e, decisions D-170..D-178).

This module holds the value model the comptime interpreter
(``comptime.py``) uses for the built-in comptime-only types of macros, and
the pure operations on it.  It imports no interpreter code: comptime.py
calls it and wraps its results in interpreter values (``VSlice`` of a
``[]u8``, ``VEnum`` of a ``TokenTree`` / ``?T``, ``VAgg`` of a
``CallNode``).

Values (all immutable once made, so the interpreter shares them freely):

* ``MTok``: one token -- the lexer ``Token`` (kind, exact source ``text``,
  ``span``, decoded ``value``, ``suffix``, ``escaped``, ``nl_before``) and
  ``ctx``, the hygiene context: the qualified name of the function whose
  ``quote`` made it ("" for none; ignored until 4f's hygiene).
* ``MGroup``: a balanced ``()`` / ``[]`` / ``{}`` group (``delim`` "Paren",
  "Bracket", "Brace") of nested ``MTokens`` with its delimiters' tokens, or
  an invisible ``Delimiter.None`` group (``delim`` "None") that a splice of
  an ``Ast(K)`` makes (``ast_kind`` = K): the parser reads it as one ``K``
  (decisions D-174).  4f's ``RawGroup`` arguments convert into the same
  representation.
* ``MTokens``: a ``Tokens`` value, a sequence of trees (``MTok`` /
  ``MGroup``).  Value semantics through copy-on-write: a value is a window
  ``items[start:start + length]`` of a shared Python list; ``appended``
  (``push``) appends in place only when the window ends at the end of the
  list -- the old value still sees its own ``length`` -- and copies
  otherwise, so ``let b = a; a.push(t)`` leaves ``b`` unchanged at an
  amortized cost of O(1) per push.  ``span`` is the span of the expression
  that made an empty value (``Tokens.span()`` of no token).
* ``MAst``: an ``Ast(K)`` value -- the AST node a ``Tokens.parse(K)`` made
  (or one of its children), the ``Fragment`` it was parsed from and the
  slot range of its tokens there, so ``to_tokens()`` gives exactly the
  tokens it was parsed from.

``Span`` values are ``diagnostics.Span`` objects.

Phase 4f (decisions D-180..D-189) adds what splicing needs: ``raw_trees``
(a raw ``{ ... }`` argument as a ``Tokens`` value, explicit stacks),
``first_lex_error``, hygiene contexts (``is_definition_ctx``, ``ctx_text``
/ ``ctx_id``, ``stamp``), the expansion records (``Expansion``,
``QuotaState``), ``parse_code`` (a result parsed for its splice position,
raw groups found again) and ``Remapper``, which gives the nodes of an
expansion real spans -- the caller's tokens keep theirs, macro-made code
spans the outermost call with a ``diagnostics.ExpansionLink`` -- and their
hygiene ids (``ast_kids`` lists every child of a node).

Equality and determinism (spec 6.1, 8.6; decisions D-179): ``canonical``
writes a value as a key over everything a program can observe of it --
each token's kind, text, ``escaped``, ``nl_before``, hygiene context and
span, each group's delimiter, ``AstKind`` and spans, an empty value's
span -- memoized per value object and compacted with SHA-256 above
``KEY_HASH_MIN`` characters, so a key costs time linear in the number of
distinct objects even for a tree that shares its groups.  ``size`` (the
tokens a walk visits, memoized the same way) is what the interpreter
charges before it walks a value (``to_text``, ``parse``).  Nothing here
uses ``id()``, ``hash()`` or the iteration order of a set.
"""

from __future__ import annotations

import hashlib
import math
import struct

from . import ast
from . import parser
from . import types as T
from .diagnostics import Diagnostic, Diagnostics, ExpansionLink, SourceFile, Span, TooManyErrors
from .lexer import LexError, Token, nest_groups

# The variants of the built-in enums, in order (decisions D-171).
TOKEN_KIND_NAMES: tuple[str, ...] = ("Ident", "Keyword", "Int", "Float", "Str", "Char", "Punct", "Builtin")
DELIM_NAMES: tuple[str, ...] = ("Brace", "Paren", "Bracket", "None")
LEXER_KINDS: dict[str, str] = {
    "ident": "Ident", "kw": "Keyword", "int": "Int", "float": "Float", "str": "Str", "char": "Char",
    "punct": "Punct", "builtin": "Builtin",
}

# `NodeKind` (decisions D-176): one variant per class of ``ast.py`` that a
# parse of one `AstKind` can produce, in the order of ast.py's sections
# (expressions, type expressions, statements, items, patterns).
NODE_KIND_NAMES: tuple[str, ...] = (
    "IntLit", "FloatLit", "StrLit", "CharLit", "BoolLit", "NullLit", "Name", "DotName", "Field", "Index",
    "Slice", "Call", "BuiltinCall", "Unary", "Try", "Binary", "Cast", "StructLit", "ArrayLit", "Tuple", "Paren",
    "Block", "If", "Match", "While", "For", "Loop", "Break", "Continue", "Return", "Closure", "Quote",
    "StructType", "EnumType", "UnionType", "PtrType", "ArrayType", "SliceType", "OptionalType",
    "ErrorUnionType", "FnType",
    "Let", "Var", "Assign", "ExprStmt", "Defer", "ConstStmt",
    "FnDecl", "ConstDecl", "ImportDecl", "ExternBlock", "TestDecl", "ComptimeItem", "MacroItem",
    "WildPat", "BindPat", "LitPat", "EnumPat", "StructPat", "TuplePat", "OrPat",
    "InterfaceType",  # phase 4g, appended so the earlier indices stay the same
    "DynType", "DynConvert",  # phase 4h, likewise
    "ErrDefer",  # phase 5.1, likewise
)

# The soft built-in type names of macros (decisions D-170): a user
# declaration of the same name wins, and an on-demand import never
# supplies one (D-109).  `Ast` is the type constructor `Ast(K)`.
META_TYPE_NAMES: tuple[str, ...] = ("Tokens", "Ast", "AstKind", "Token", "Group", "TokenTree", "TokenKind",
                                    "Delimiter", "Span", "ParseError", "NodeKind", "AstChild", "CallNode",
                                    "BinaryNode", "FieldNode")

# The built-in API (decisions D-173, D-176): (name, signature) of each
# method, and (name, type) of each field-like member, per receiver type.
# Sema checks calls against these; hovers and completion show them.
TOKENS_METHODS: tuple[tuple[str, str], ...] = (
    ("len", "fn len(self: &Tokens) usize"),
    ("get", "fn get(self: &Tokens, i: usize) ?TokenTree"),
    ("slice", "fn slice(self: &Tokens, a: usize, b: usize) ?Tokens"),
    ("concat", "fn concat(self: &Tokens, other: Tokens) Tokens"),
    ("push", "fn push(self: &mut Tokens, t: TokenTree) void"),
    ("span", "fn span(self: &Tokens) Span"),
    ("parse", "fn parse(self: &Tokens, comptime K: AstKind) ParseError!Ast(K)"),
    ("to_text", "fn to_text(self: &Tokens) []u8"),
)
TOKEN_FIELDS: tuple[tuple[str, str], ...] = (("kind", "TokenKind"), ("text", "[]u8"), ("span", "Span"),
                                             ("escaped", "bool"))
GROUP_FIELDS: tuple[tuple[str, str], ...] = (("delim", "Delimiter"), ("tokens", "Tokens"), ("span", "Span"))
SPAN_FIELDS: tuple[tuple[str, str], ...] = (("line", "u32"), ("col", "u32"), ("file", "[]u8"))
AST_FIELDS: tuple[tuple[str, str], ...] = (("kind_of", "NodeKind"), ("children", "[]AstChild"), ("span", "Span"))
TEXT_METHODS: tuple[tuple[str, str], ...] = (("to_text", "fn to_text(self: &Self) []u8"),)
AST_METHODS: tuple[tuple[str, str], ...] = (
    ("as_ident", "fn as_ident(self: &Self) ?Token"),
    ("as_lit", "fn as_lit(self: &Self) ?Token"),
    ("as_call", "fn as_call(self: &Self) ?CallNode"),
    ("as_binary", "fn as_binary(self: &Self) ?BinaryNode"),
    ("as_field", "fn as_field(self: &Self) ?FieldNode"),
    ("to_tokens", "fn to_tokens(self: &Self) Tokens"),
    ("to_text", "fn to_text(self: &Self) []u8"),
)

# The binary operators `std.meta.ast.binary` accepts (spec 2's table).
BINARY_OPS: tuple[str, ...] = ("*", "/", "%", "*%", "+", "-", "+%", "-%", "<<", ">>", "&", "^", "|", "==", "!=",
                               "<", "<=", ">", ">=", "and", "or", "??", "|>", "..")

# A key text (``canonical``) of a group or a ``Tokens`` value longer than
# this is replaced by ``#`` and its SHA-256 (decisions D-179).
KEY_HASH_MIN = 200


# ---------------------------------------------------------------------------
# Values


class MTok:
    """One token (see the module docstring)."""

    def __init__(self, tok: Token, ctx: str):
        self.tok = tok
        self.ctx = ctx

    def __repr__(self) -> str:
        return f"<tok {self.tok.text!r}>"


class MGroup:
    """A delimited group (see the module docstring).  ``open_tok`` /
    ``close_tok`` are the delimiters' lexer tokens (None for an invisible
    group); ``open_span`` / ``close_span`` their spans (an invisible
    group's: those of its first and last token, or of the expression that
    made it when it is empty); ``nl_before`` that of the opening token."""

    def __init__(self, delim: str, tokens: "MTokens", open_tok: Token | None, close_tok: Token | None,
                 open_span: Span, close_span: Span, nl_before: bool, ast_kind: str = ""):
        self.delim = delim
        self.tokens = tokens
        self.open_tok = open_tok
        self.close_tok = close_tok
        self.open_span = open_span
        self.close_span = close_span
        self.nl_before = nl_before
        self.ast_kind = ast_kind
        self.key = ""  # memoized ``canonical`` text (decisions D-179)
        self.size = -1  # memoized ``tree_size``

    def __repr__(self) -> str:
        return f"<group {self.delim} {self.tokens.length}>"


class MTokens:
    """A ``Tokens`` value (see the module docstring): the trees
    ``items[start:start + length]``."""

    def __init__(self, items: list, start: int, length: int, span: Span | None):
        self.items = items
        self.start = start
        self.length = length
        self.span = span
        self.key = ""  # memoized ``canonical`` text (decisions D-179)
        self.size = -1  # memoized ``tokens_size``

    def tree(self, i: int) -> object:
        return self.items[self.start + i]

    def trees(self) -> list:
        return self.items[self.start:self.start + self.length]

    def appended(self, tree: object) -> "MTokens":
        """This value with ``tree`` added at the end; ``self`` is unchanged
        (copy-on-write, amortized O(1))."""
        end = self.start + self.length
        r: MTokens
        if end == len(self.items):
            self.items.append(tree)
            r = MTokens(self.items, self.start, self.length + 1, self.span)
        else:
            out = self.items[self.start:end]
            out.append(tree)
            r = MTokens(out, 0, len(out), self.span)
        if self.size >= 0:
            r.size = self.size + tree_size(tree)
        return r

    def sliced(self, a: int, b: int, span: Span | None) -> "MTokens":
        """Trees ``a .. b`` (the caller checked ``0 <= a <= b <= length``),
        sharing the list; ``span`` is an empty result's."""
        return MTokens(self.items, self.start + a, b - a, span)

    def __repr__(self) -> str:
        return f"<tokens {self.length}>"


def tokens_of(trees: list, span: Span | None) -> MTokens:
    return MTokens(trees, 0, len(trees), span)


def with_nl(tree: object, nl: bool) -> object:
    """``tree`` starting a line exactly when ``nl`` (a spliced value takes
    the line position of its ``$``, for the newline rules of a later
    ``parse``; decisions D-174)."""
    if isinstance(tree, MTok):
        tok = tree.tok
        if tok.nl_before == nl:
            return tree
        t2 = Token(kind=tok.kind, text=tok.text, span=tok.span, value=tok.value, nl_before=nl, doc=None,
                   suffix=tok.suffix, is_byte=tok.is_byte, is_raw=tok.is_raw, escaped=tok.escaped)
        return MTok(t2, tree.ctx)
    assert isinstance(tree, MGroup)
    if tree.nl_before == nl:
        return tree
    return MGroup(tree.delim, tree.tokens, tree.open_tok, tree.close_tok, tree.open_span, tree.close_span, nl,
                  tree.ast_kind)


def ast_group(a: "MAst", fallback: Span) -> MGroup:
    """The invisible group an ``Ast(K)`` splice inserts (decisions D-174):
    its tokens, read by the parser as one ``K``."""
    toks = a.to_tokens()
    first = fallback
    last = fallback
    if toks.length > 0:
        first = tree_first_span(toks.tree(0))
        last = tree_last_span(toks.tree(toks.length - 1))
    return MGroup("None", toks, None, None, first, last, False, a.kind)


def concat(a: MTokens, b: MTokens) -> MTokens:
    """``a.concat(b)``: ``a`` itself when ``b`` is empty, ``b`` when ``a``
    is; else ``b``'s trees appended in place when ``a``'s window ends at the
    end of its list (copy-on-write as for ``appended``, so ``out =
    out.concat(x)`` in a loop is linear), and a copy otherwise."""
    if b.length == 0:
        return a
    if a.length == 0:
        return b
    end = a.start + a.length
    r: MTokens
    if end == len(a.items):
        k = 0
        while k < b.length:
            a.items.append(b.tree(k))  # b's window lies before `end`, so it is unchanged
            k += 1
        r = MTokens(a.items, a.start, a.length + b.length, None)
    else:
        out = a.trees()
        k = 0
        while k < b.length:
            out.append(b.tree(k))
            k += 1
        r = MTokens(out, 0, len(out), None)
    if a.size >= 0 and b.size >= 0:
        r.size = a.size + b.size
    return r


def concat_cost(a: MTokens, b: MTokens) -> int:
    """The trees ``concat(a, b)`` copies (what the interpreter charges)."""
    if a.length == 0 or b.length == 0:
        return 0
    if a.start + a.length == len(a.items):
        return b.length
    return a.length + b.length


class FlatTok:
    """One slot of a ``Fragment``: ``tree`` is the ``MTok``, or the
    ``MGroup`` whose opening (``role`` 1) or closing (``role`` 2) delimiter
    this is; ``close`` the slot of an opening delimiter's closing one;
    ``real`` the span diagnostics show."""

    def __init__(self, tree: object, role: int, real: Span):
        self.tree = tree
        self.role = role
        self.close = -1
        self.real = real


class Fragment:
    """The tokens one ``Tokens.parse(K)`` parsed (decisions D-175): the
    trees flattened into ``flat`` (groups back into their delimiter
    tokens; an invisible group of an `Expr` or a `Type` into a pair of
    invisible parentheses, so it parses as one operand); the parser saw slot
    ``i`` at the offsets ``[2i, 2i + 1)`` of the blank ``src``, so a node's
    span gives the slots of its tokens.  ``source`` is the parsed value."""

    def __init__(self, source: MTokens):
        self.source = source
        self.flat: list[FlatTok] = []
        self.toks: list[Token] = []
        self.src: SourceFile | None = None

    def slots(self, node: ast.Node) -> tuple[int, int]:
        """The slot range ``[lo, hi)`` of ``node``'s tokens."""
        lo = node.span.start // 2
        hi = (node.span.end + 1) // 2
        if hi < lo:
            hi = lo
        if hi > len(self.flat):
            hi = len(self.flat)
        return lo, hi

    def trees_between(self, lo: int, hi: int) -> MTokens:
        """The token trees of slots ``[lo, hi)``: a group whose delimiters
        are both in the range is the original group (its inner trees once);
        a delimiter whose partner is outside is left out."""
        out: list = []
        i = lo
        while i < hi:
            f = self.flat[i]
            if f.role == 0:
                out.append(f.tree)
                i += 1
            elif f.role == 1 and f.close >= 0 and f.close < hi:
                out.append(f.tree)
                i = f.close + 1
            else:
                i += 1
        sp: Span | None = None
        if len(out) == 0 and lo < len(self.flat):
            sp = self.flat[lo].real
        return MTokens(out, 0, len(out), sp)

    def real_span(self, lo: int, hi: int) -> Span | None:
        """The span of slots ``[lo, hi)``: first to last token when they
        share a file, else the first token's."""
        if lo >= hi or lo >= len(self.flat):
            return None
        a = self.flat[lo].real
        b = self.flat[hi - 1].real
        if a.file is b.file and b.end >= a.start:
            return Span(a.file, a.start, b.end)
        return a

    def slot_tok(self, offset: int) -> MTok | None:
        """The ``MTok`` at the virtual offset ``offset`` (a node's name or
        operator span), None if it is a delimiter or out of range."""
        i = offset // 2
        if i < 0 or i >= len(self.flat):
            return None
        f = self.flat[i]
        if f.role == 0 and isinstance(f.tree, MTok):
            return f.tree
        return None


class MAst:
    """An ``Ast(K)`` value: ``node`` (a parenthesis that an invisible group
    became is looked through, ``visible_node``), its ``kind`` (the
    ``AstKind`` name K), and the slots ``[lo, hi)`` of ``frag`` it was
    parsed from; ``tokens`` is set for the node a parse returned (exactly
    the parsed value)."""

    def __init__(self, kind: str, node: ast.Node, frag: Fragment, lo: int, hi: int,
                 tokens: MTokens | None = None):
        self.kind = kind
        self.node = node
        self.frag = frag
        self.lo = lo
        self.hi = hi
        self.tokens = tokens
        self.key = ""  # memoized ``canonical`` text (decisions D-179)

    def to_tokens(self) -> MTokens:
        if self.tokens is None:
            self.tokens = self.frag.trees_between(self.lo, self.hi)
        return self.tokens

    def span(self) -> Span | None:
        sp = self.frag.real_span(self.lo, self.hi)
        if sp is None:
            return self.frag.source.span
        return sp

    def __repr__(self) -> str:
        return f"<ast {self.kind} {type(self.node).__name__}>"


# ---------------------------------------------------------------------------
# The built-in types of one program


class MetaBuiltins:
    """The nominal built-in types of macros for one program (decisions
    D-171, D-176), made on first use by sema (``Checker.meta``): the free
    enums ``AstKind``, ``TokenKind``, ``Delimiter``, ``NodeKind`` (their
    values may reach run-time code like ``TypeKind``'s), the comptime-only
    enums ``TokenTree { Token(Token), Group(Group) }`` and ``AstChild``
    (one variant per ``AstKind``, payload ``Ast(K)``), and the
    comptime-only structs ``ParseError { span: Span, message: []u8 }``,
    ``CallNode { callee: Ast(.Expr), args: []Ast(.Expr) }``, ``BinaryNode
    { op: Token, lhs: Ast(.Expr), rhs: Ast(.Expr) }`` and ``FieldNode {
    base: Ast(.Expr), name: Token }`` (every field ``pub``)."""

    def __init__(self) -> None:
        self.ast_kind = builtin_enum("AstKind", T.AST_KIND_NAMES)
        self.token_kind = builtin_enum("TokenKind", TOKEN_KIND_NAMES)
        self.delimiter = builtin_enum("Delimiter", DELIM_NAMES)
        self.node_kind = builtin_enum("NodeKind", NODE_KIND_NAMES)
        tt = T.EnumType(name="TokenTree", exported=True, package_exported=True)
        tt.variants.append(T.EnumVariant("Token", T.TOKEN, None))
        tt.variants.append(T.EnumVariant("Group", T.GROUP, None))
        tt.comptime_only = True
        self.token_tree = tt
        ac = T.EnumType(name="AstChild", exported=True, package_exported=True)
        for k in T.AST_KIND_NAMES:
            ac.variants.append(T.EnumVariant(k, T.ast_type(k), None))
        ac.comptime_only = True
        self.ast_child = ac
        expr = T.ast_type("Expr")
        bytes_ty = T.SliceType(T.U8, False)
        self.parse_error = builtin_struct("ParseError", [("span", T.SPAN), ("message", bytes_ty)])
        self.call_node = builtin_struct("CallNode", [("callee", expr), ("args", T.SliceType(expr, False))])
        self.binary_node = builtin_struct("BinaryNode", [("op", T.TOKEN), ("lhs", expr), ("rhs", expr)])
        self.field_node = builtin_struct("FieldNode", [("base", expr), ("name", T.TOKEN)])

    def free_enums(self) -> list[T.EnumType]:
        return [self.ast_kind, self.token_kind, self.delimiter, self.node_kind]

    def by_name(self, name: str) -> T.Type | None:
        if name == "Tokens":
            return T.TOKENS
        if name == "Token":
            return T.TOKEN
        if name == "Group":
            return T.GROUP
        if name == "Span":
            return T.SPAN
        if name == "AstKind":
            return self.ast_kind
        if name == "TokenKind":
            return self.token_kind
        if name == "Delimiter":
            return self.delimiter
        if name == "NodeKind":
            return self.node_kind
        if name == "TokenTree":
            return self.token_tree
        if name == "AstChild":
            return self.ast_child
        if name == "ParseError":
            return self.parse_error
        if name == "CallNode":
            return self.call_node
        if name == "BinaryNode":
            return self.binary_node
        if name == "FieldNode":
            return self.field_node
        return None


def builtin_enum(name: str, variants: tuple[str, ...]) -> T.EnumType:
    et = T.EnumType(name=name, tag_type=T.U8, exported=True, package_exported=True)
    for v in variants:
        et.variants.append(T.EnumVariant(v, None, None))
    return et


def builtin_struct(name: str, fields: list[tuple[str, T.Type]]) -> T.StructType:
    st = T.StructType(name=name, exported=True, package_exported=True)
    for fname, fty in fields:
        st.fields.append(T.StructField(fname, fty, None, True, False))
    st.comptime_only = True
    return st


def name_index(names: tuple[str, ...], name: str) -> int:
    i = 0
    while i < len(names):
        if names[i] == name:
            return i
        i += 1
    return -1


# ---------------------------------------------------------------------------
# Spans and text


def tree_first_span(tree: object) -> Span:
    if isinstance(tree, MTok):
        return tree.tok.span
    assert isinstance(tree, MGroup)
    return tree.open_span


def tree_last_span(tree: object) -> Span:
    if isinstance(tree, MTok):
        return tree.tok.span
    assert isinstance(tree, MGroup)
    return tree.close_span


def join_spans(a: Span, b: Span) -> Span:
    """``a`` to ``b`` when they share a file (and ``b`` does not start
    before ``a``), else ``a`` (decisions D-173)."""
    if a.file is b.file and b.end >= a.start:
        return Span(a.file, a.start, b.end)
    return a


def tokens_span(t: MTokens, fallback: Span) -> Span:
    """``Tokens.span()``: the first to the last token, or the span of the
    expression that made an empty value."""
    if t.length == 0:
        if t.span is not None:
            return t.span
        return fallback
    return join_spans(tree_first_span(t.tree(0)), tree_last_span(t.tree(t.length - 1)))


def group_span(g: MGroup) -> Span:
    return join_spans(g.open_span, g.close_span)


DELIM_TEXT: dict[str, tuple[str, str]] = {"Brace": ("{", "}"), "Paren": ("(", ")"), "Bracket": ("[", "]"),
                                          "None": ("", "")}


def to_text(t: MTokens) -> str:
    """``to_text()`` (decisions D-173): the tokens' source texts joined with
    single spaces; a group prints its delimiters, an invisible group only
    its tokens."""
    parts: list[str] = []
    text_into(parts, t)
    return " ".join(parts)


def text_into(parts: list[str], t: MTokens) -> None:
    k = 0
    while k < t.length:
        tree_text_into(parts, t.tree(k))
        k += 1


def tree_text_into(parts: list[str], tree: object) -> None:
    if isinstance(tree, MTok):
        parts.append(tree.tok.text)
        return
    assert isinstance(tree, MGroup)
    o, c = DELIM_TEXT[tree.delim]
    if o != "":
        parts.append(o)
    text_into(parts, tree.tokens)
    if c != "":
        parts.append(c)


def tree_text(tree: object) -> str:
    parts: list[str] = []
    tree_text_into(parts, tree)
    return " ".join(parts)


def tokens_size(t: MTokens) -> int:
    """Every token of ``t``, delimiters included: the work of walking it
    (``to_text``, ``parse``), memoized per value and group, so it costs
    time linear in the distinct objects even when groups are shared
    (decisions D-179)."""
    if t.size >= 0:
        return t.size
    n = 0
    k = 0
    while k < t.length:
        n += tree_size(t.tree(k))
        k += 1
    t.size = n
    return n


def tree_size(tree: object) -> int:
    if isinstance(tree, MGroup):
        if tree.size < 0:
            tree.size = 2 + tokens_size(tree.tokens)
        return tree.size
    return 1


def value_size(v: object) -> int:
    """``tokens_size`` of a code value (a token: 1)."""
    if isinstance(v, MTokens):
        return tokens_size(v)
    if isinstance(v, MAst):
        return tokens_size(v.to_tokens())
    return tree_size(v)


def file_name(f: SourceFile) -> str:
    """A file as code values show it (``Span.file``) and instance keys spell
    it: the path as given, ``<std>/meta/ast.charmi`` for a file of the
    standard library (decisions D-179)."""
    return f.value_path


# ---------------------------------------------------------------------------
# Equality (instance keys, decisions D-177, D-179)


def canonical(v: object) -> str:
    """The canonical text of a code value: equal exactly when the values
    are equal for instance memoization (spec 6.1 "by value equality") --
    over everything a program can observe of them: each token's kind, text,
    ``escaped``, ``nl_before``, hygiene context and span (spec 6.4: a
    ``Token`` is kind, text, span and context), each group's delimiter,
    ``AstKind`` (an invisible group parses as its kind) and spans, an empty
    value's span; an ``Ast(K)`` by the value it was parsed from and its
    place there; a ``Span`` by file and offsets.  Memoized per object and
    compacted (``KEY_HASH_MIN``), so shared groups are keyed once."""
    if isinstance(v, MTokens):
        return tokens_key(v)
    if isinstance(v, MTok):
        return tok_key(v)
    if isinstance(v, MGroup):
        return group_key(v)
    if isinstance(v, MAst):
        return ast_key(v)
    if isinstance(v, Span):
        return "s" + span_key(v)
    return "?"


def compact(text: str) -> str:
    if len(text) <= KEY_HASH_MIN:
        return text
    return "#" + hashlib.sha256(text.encode("utf-8")).hexdigest()


def span_key(sp: Span) -> str:
    name = file_name(sp.file)
    return str(len(name)) + ":" + name + ":" + str(sp.start) + "-" + str(sp.end)


def tok_key(m: MTok) -> str:
    tok = m.tok
    flags = ""
    if tok.escaped:
        flags = flags + "e"
    if tok.nl_before:
        flags = flags + "n"
    return ("t" + LEXER_KINDS.get(tok.kind, "?") + ":" + str(len(tok.text)) + ":" + tok.text + ":" + flags
            + "@" + str(len(m.ctx)) + ":" + m.ctx + "@" + span_key(tok.span))


def tree_key(tree: object) -> str:
    if isinstance(tree, MTok):
        return tok_key(tree)
    assert isinstance(tree, MGroup)
    return group_key(tree)


def group_key(g: MGroup) -> str:
    if g.key == "":
        nl = ""
        if g.nl_before:
            nl = "n"
        g.key = compact("g" + g.delim + ":" + g.ast_kind + ":" + nl + "@" + span_key(g.open_span) + "@"
                        + span_key(g.close_span) + tokens_key(g.tokens))
    return g.key


def tokens_key(t: MTokens) -> str:
    if t.key != "":
        return t.key
    parts: list[str] = ["["]
    k = 0
    while k < t.length:
        if k > 0:
            parts.append(",")
        parts.append(tree_key(t.tree(k)))
        k += 1
    parts.append("]")
    if t.length == 0 and t.span is not None:
        parts.append("@" + span_key(t.span))  # what `span()` of an empty value gives
    t.key = compact("".join(parts))
    return t.key


def ast_key(a: MAst) -> str:
    """The value parsed (with spans, newlines and invisible groups, it
    decides the whole tree), the node's kind and class and its slots there:
    so equal keys are the same node."""
    if a.key == "":
        a.key = compact("a" + a.kind + ":" + node_kind_name(a.node) + ":" + str(a.lo) + "-" + str(a.hi) + "<"
                        + tokens_key(a.frag.source) + ">")
    return a.key


def display(v: object, limit: int = 40) -> str:
    """A code value as messages and hovers show it: ``quote { a + 1 }``,
    ``Ast(.Expr) { a + 1 }``, cut to ``limit`` characters.  Only about
    ``limit`` characters of the text are made (``text_prefix``), so a huge
    value is cheap to show."""
    if isinstance(v, MTokens):
        text = "quote { " + text_prefix(v, limit) + " }"
    elif isinstance(v, MTok):
        text = "`" + v.tok.text + "`"
    elif isinstance(v, MGroup):
        text = text_prefix(tokens_of([v], None), limit)
    elif isinstance(v, MAst):
        text = "Ast(." + v.kind + ") { " + text_prefix(v.to_tokens(), limit) + " }"
    elif isinstance(v, Span):
        text = f"{file_name(v.file)}:{v.line}:{v.col}"
    else:
        text = "?"
    if len(text) > limit:
        text = text[0:limit - 3] + "..."
    return text


def text_prefix(t: MTokens, limit: int) -> str:
    """``to_text(t)``, or a prefix of it longer than ``limit`` characters."""
    parts: list[str] = []
    budget = [limit + 2]
    prefix_into(parts, t, budget)
    return " ".join(parts)


def prefix_into(parts: list[str], t: MTokens, budget: list[int]) -> None:
    k = 0
    while k < t.length and budget[0] > 0:
        tree = t.tree(k)
        if isinstance(tree, MTok):
            parts.append(tree.tok.text)
            budget[0] -= len(tree.tok.text) + 1
        else:
            assert isinstance(tree, MGroup)
            o, c = DELIM_TEXT[tree.delim]
            if o != "":
                parts.append(o)
                budget[0] -= 2
            prefix_into(parts, tree.tokens, budget)
            if c != "" and budget[0] > 0:
                parts.append(c)
                budget[0] -= 2
        k += 1


# ---------------------------------------------------------------------------
# Parsing (decisions D-175)


def virtual_token(tok: Token, k: int, src: SourceFile, invisible: bool, nl_before: bool) -> Token:
    """A copy of ``tok`` for slot ``k`` of a fragment.  The lexical errors
    the lexer kept on a raw group's token (``5px``, a bad escape; phase 4f,
    decisions D-180) come along at the slot, so parsing the token as code
    fails there however it reached the parse (``Tokens.parse``, a splice)."""
    t2 = Token(kind=tok.kind, text=tok.text, span=Span(src, 2 * k, 2 * k + 1), value=tok.value,
               nl_before=nl_before, doc=None, suffix=tok.suffix, is_byte=tok.is_byte, is_raw=tok.is_raw,
               escaped=tok.escaped, invisible=invisible)
    if tok.deferred is not None and len(tok.deferred) > 0:
        errs: list[LexError] = []
        for le in tok.deferred:
            errs.append(LexError(le.code, le.message, Span(src, 2 * k, 2 * k + 1), le.label))
        t2.deferred = errs
    return t2


def flatten(frag: Fragment, t: MTokens) -> None:
    k = 0
    while k < t.length:
        tree = t.tree(k)
        if isinstance(tree, MTok):
            frag.flat.append(FlatTok(tree, 0, tree.tok.span))
        else:
            assert isinstance(tree, MGroup)
            visible = tree.delim != "None" or tree.ast_kind == "Expr" or tree.ast_kind == "Type"
            if not visible:
                flatten(frag, tree.tokens)
            else:
                open_slot = len(frag.flat)
                frag.flat.append(FlatTok(tree, 1, tree.open_span))
                flatten(frag, tree.tokens)
                frag.flat[open_slot].close = len(frag.flat)
                frag.flat.append(FlatTok(tree, 2, tree.close_span))
        k += 1


def delim_token(g: MGroup, role: int) -> Token:
    """The lexer token of a group's delimiter (an invisible group's are made
    up: a parenthesis marked ``invisible``)."""
    if role == 1 and g.open_tok is not None:
        return g.open_tok
    if role == 2 and g.close_tok is not None:
        return g.close_tok
    text = "("
    span = g.open_span
    if role == 2:
        text = ")"
        span = g.close_span
    return Token(kind="punct", text=text, span=span, value=None, nl_before=g.nl_before and role == 1)


def build_fragment(t: MTokens) -> Fragment:
    frag = Fragment(t)
    flatten(frag, t)
    n = len(frag.flat)
    src = SourceFile("<fragment>", " " * (2 * n + 2))
    frag.src = src
    k = 0
    while k < n:
        f = frag.flat[k]
        if f.role == 0:
            assert isinstance(f.tree, MTok)
            frag.toks.append(virtual_token(f.tree.tok, k, src, False, f.tree.tok.nl_before))
        else:
            assert isinstance(f.tree, MGroup)
            dt = delim_token(f.tree, f.role)
            nl = dt.nl_before
            if f.role == 1:
                nl = f.tree.nl_before
            frag.toks.append(virtual_token(dt, k, src, f.tree.delim == "None", nl))
        k += 1
    eof = Token(kind="eof", text="", span=Span(src, 2 * n, 2 * n), value=None, nl_before=True)
    frag.toks.append(eof)
    return frag


class ParseFailure:
    """The first diagnostic of a failed ``parse`` (decisions D-175): where
    (the offending token's real span; an unexpected end: the end of the
    last token) and the message."""

    def __init__(self, span: Span, message: str):
        self.span = span
        self.message = message


def parse_tokens(t: MTokens, kind: str, fallback: Span, end: Span | None = None) -> "MAst | ParseFailure":
    """``t.parse(K)``: exactly one ``kind`` from all of ``t``'s tokens.
    ``end``: where an unexpected end is reported (a raw group's ``}``,
    decisions D-181), else just after the last token.  Raw brace groups are
    found again (``lexer.nest_groups``) as for a macro's result
    (``parse_code``), so a macro call with a trailing ``{ .. }`` argument
    parses as it does in a file (decisions D-295)."""
    frag = build_fragment(t)
    diags = Diagnostics()
    node: ast.Node | None = None
    assert frag.src is not None
    toks = nest_groups(frag.src, frag.toks)
    try:
        node = parser.parse_fragment(frag.src, toks, kind, diags)
    except TooManyErrors:
        node = None
    if node is None or len(diags.items) > 0:
        if len(diags.items) == 0:
            return ParseFailure(tokens_span(t, fallback), f"expected {article(kind)}")
        d = diags.items[0]
        return ParseFailure(failure_span(frag, d.span.start, t, fallback, end), fragment_message(d.message))
    lo, hi = 0, len(frag.flat)
    return MAst(kind, visible_node(node), frag, lo, hi, t)


def article(kind: str) -> str:
    if kind == "Expr" or kind == "Item":
        return "an " + kind
    return "a " + kind


def fragment_message(message: str) -> str:
    """A parser message as a fragment's ``ParseError`` reads it."""
    if message == "unexpected end of file":
        return "unexpected end of the tokens"
    return message.replace("found end of file", "found the end of the tokens")


def failure_span(frag: Fragment, offset: int, t: MTokens, fallback: Span, end: Span | None = None) -> Span:
    i = offset // 2
    if 0 <= i < len(frag.flat):
        return frag.flat[i].real
    if end is not None:
        return end
    if len(frag.flat) > 0:
        last = frag.flat[len(frag.flat) - 1].real
        return Span(last.file, last.end, last.end)
    return tokens_span(t, fallback)


# ---------------------------------------------------------------------------
# `Ast(K)` accessors (decisions D-176)


def visible_node(node: ast.Node) -> ast.Node:
    """``node``, or the operand of the invisible parenthesis it is (an
    `Ast(.Expr)` / `Ast(.Type)` splice, D-174)."""
    while isinstance(node, ast.Paren) and node.invisible:
        node = node.inner
    return node


def node_kind_name(node: ast.Node) -> str:
    """The ``NodeKind`` variant of ``node`` (its ``ast.py`` class)."""
    name = type(node).__name__
    if name == "SliceExpr":
        return "Slice"
    if name == "FnTypeExpr":
        return "FnType"
    if name_index(NODE_KIND_NAMES, name) < 0:
        return "Name"
    return name


def child(a: MAst, kind: str, node: ast.Node) -> MAst:
    lo, hi = a.frag.slots(node)
    return MAst(kind, visible_node(node), a.frag, lo, hi)


def children(a: MAst) -> list[MAst]:
    """``node.children``: the sub-nodes in source order, each with the
    ``AstKind`` of its position (a type annotation is a `Type`, a body a
    `Block`, a statement of a block a `Stmt`)."""
    out: list[MAst] = []
    for kind, n in child_nodes(a.node):
        out.append(child(a, kind, n))
    return out


def child_nodes(n: ast.Node) -> list[tuple[str, ast.Node]]:
    out: list[tuple[str, ast.Node]] = []
    if isinstance(n, ast.Field):
        out.append(("Expr", n.base))
    elif isinstance(n, ast.Index):
        out.append(("Expr", n.base))
        out.append(("Expr", n.index))
    elif isinstance(n, ast.SliceExpr):
        out.append(("Expr", n.base))
        if n.lo is not None:
            out.append(("Expr", n.lo))
        if n.hi is not None:
            out.append(("Expr", n.hi))
    elif isinstance(n, ast.Call):
        out.append(("Expr", n.callee))
        for x in n.args:
            out.append(("Expr", x))
    elif isinstance(n, ast.BuiltinCall):
        for x in n.args:
            out.append(("Expr", x))
        for kw in n.kwargs:
            out.append(("Expr", kw[1]))
    elif isinstance(n, ast.Unary) or isinstance(n, ast.Try):
        out.append(("Expr", n.operand))
    elif isinstance(n, ast.Binary):
        out.append(("Expr", n.lhs))
        out.append(("Expr", n.rhs))
    elif isinstance(n, ast.Cast):
        out.append(("Expr", n.expr))
        out.append(("Type", n.ty))
    elif isinstance(n, ast.StructLit):
        out.append(("Type", n.ty))
        for fi in n.fields:
            out.append(("Expr", fi.value))
    elif isinstance(n, ast.ArrayLit) or isinstance(n, ast.Tuple):
        for x in n.elems:
            out.append(("Expr", x))
    elif isinstance(n, ast.Paren):
        out.append(("Expr", n.inner))
    elif isinstance(n, ast.Block):
        for st in n.stmts:
            out.append(("Stmt", st))
        if n.tail is not None:
            out.append(("Expr", n.tail))
    elif isinstance(n, ast.If):
        out.append(("Expr", n.cond))
        out.append(("Block", n.then))
        if n.else_ is not None:
            if isinstance(n.else_, ast.Block):
                out.append(("Block", n.else_))
            else:
                out.append(("Expr", n.else_))
    elif isinstance(n, ast.Match):
        out.append(("Expr", n.scrutinee))
        for arm in n.arms:
            out.append(("Pattern", arm.pattern))
            out.append(("Expr", arm.body))
    elif isinstance(n, ast.While):
        out.append(("Expr", n.cond))
        out.append(("Block", n.body))
    elif isinstance(n, ast.For):
        out.append(("Pattern", n.pattern))
        out.append(("Expr", n.iter))
        out.append(("Block", n.body))
    elif isinstance(n, ast.Loop):
        out.append(("Block", n.body))
    elif isinstance(n, ast.Break) or isinstance(n, ast.Return):
        if n.value is not None:
            out.append(("Expr", n.value))
    elif isinstance(n, ast.Closure):
        for p in n.params:
            out.append(("Type", p.ty))
        if n.ret is not None:
            out.append(("Type", n.ret))
        out.append(("Block", n.body))
    elif isinstance(n, ast.StructType) or isinstance(n, ast.UnionType):
        for fd in n.fields:
            out.append(("Type", fd.ty))
        for d in n.decls:
            out.append(("Item", d))
    elif isinstance(n, ast.EnumType):
        if n.tag_ty is not None:
            out.append(("Type", n.tag_ty))
        for v in n.variants:
            if v.payload is not None:
                out.append(("Type", v.payload))
        for d in n.decls:
            out.append(("Item", d))
    elif isinstance(n, ast.PtrType):
        out.append(("Type", n.pointee))
    elif isinstance(n, ast.ArrayType):
        out.append(("Expr", n.length))
        out.append(("Type", n.elem))
    elif isinstance(n, ast.SliceType):
        out.append(("Type", n.elem))
    elif isinstance(n, ast.OptionalType):
        out.append(("Type", n.inner))
    elif isinstance(n, ast.DynType):
        out.append(("Type", n.iface))  # phase 4h (decisions D-200)
    elif isinstance(n, ast.DynConvert):
        out.append(("Type", n.iface))
        out.append(("Expr", n.arg))
    elif isinstance(n, ast.ErrorUnionType):
        if n.error is not None:
            out.append(("Type", n.error))
        out.append(("Type", n.ok))
    elif isinstance(n, ast.FnTypeExpr):
        for x in n.params:
            out.append(("Type", x))
        if n.ret is not None:
            out.append(("Type", n.ret))
    elif isinstance(n, ast.Let):
        out.append(("Pattern", n.pattern))
        if n.ty is not None:
            out.append(("Type", n.ty))
        out.append(("Expr", n.value))
    elif isinstance(n, ast.Var):
        if n.ty is not None:
            out.append(("Type", n.ty))
        out.append(("Expr", n.value))
    elif isinstance(n, ast.Assign):
        out.append(("Expr", n.target))
        out.append(("Expr", n.value))
    elif isinstance(n, ast.ExprStmt):
        out.append(("Expr", n.expr))
    elif isinstance(n, ast.Defer):
        out.append(("Block", n.body))
    elif isinstance(n, ast.ErrDefer):
        out.append(("Expr", n.call))
    elif isinstance(n, ast.ConstStmt):
        out.append(("Item", n.decl))
    elif isinstance(n, ast.FnDecl):
        for p in n.params:
            out.append(("Type", p.ty))
        if n.ret is not None:
            out.append(("Type", n.ret))
        if n.body is not None:
            out.append(("Block", n.body))
    elif isinstance(n, ast.ConstDecl):
        if n.ty is not None:
            out.append(("Type", n.ty))
        if n.value is not None:  # None: a required constant of an interface (phase 4g)
            out.append(("Expr", n.value))
    elif isinstance(n, ast.InterfaceType):
        for em in n.embeds:
            out.append(("Type", em))
        for d in n.decls:
            out.append(("Item", d))
    elif isinstance(n, ast.ExternBlock):
        for f in n.fns:
            out.append(("Item", f))
    elif isinstance(n, ast.TestDecl) or isinstance(n, ast.ComptimeItem):
        out.append(("Block", n.body))
    elif isinstance(n, ast.MacroItem):
        out.append(("Expr", n.expr))
    elif isinstance(n, ast.LitPat):
        out.append(("Expr", n.value))
    elif isinstance(n, ast.EnumPat):
        out.append(("Expr", n.path))
        if n.sub is not None:
            out.append(("Pattern", n.sub))
    elif isinstance(n, ast.StructPat):
        out.append(("Expr", n.path))
        for fp in n.fields:
            out.append(("Pattern", fp.pattern))
    elif isinstance(n, ast.TuplePat):
        for p in n.elems:
            out.append(("Pattern", p))
    elif isinstance(n, ast.OrPat):
        for p in n.alts:
            out.append(("Pattern", p))
    return out


def as_ident(a: MAst) -> MTok | None:
    n = a.node
    if isinstance(n, ast.Name) or isinstance(n, ast.BindPat):
        return a.frag.slot_tok(n.span.start)
    return None


LITERAL_KINDS: tuple[str, ...] = ("int", "float", "str", "char")


def as_lit(a: MAst) -> MTok | None:
    """The literal token of a literal expression or pattern; None for
    anything else -- also for a negative number, which is a unary `-` in an
    expression and so is no literal in a pattern either (decisions D-176,
    D-179)."""
    n = a.node
    if isinstance(n, ast.LitPat):
        n = n.value
    if (isinstance(n, ast.IntLit) or isinstance(n, ast.FloatLit) or isinstance(n, ast.StrLit)
            or isinstance(n, ast.CharLit) or isinstance(n, ast.BoolLit) or isinstance(n, ast.NullLit)):
        m = a.frag.slot_tok(n.span.start)
        if m is None:
            return None
        tok = m.tok
        if tok.kind in LITERAL_KINDS:
            return m
        if tok.kind == "kw" and (tok.text == "true" or tok.text == "false" or tok.text == "null"):
            return m
    return None


def as_call(a: MAst) -> tuple[MAst, list[MAst]] | None:
    n = a.node
    if not isinstance(n, ast.Call):
        return None
    args: list[MAst] = []
    for x in n.args:
        args.append(child(a, "Expr", x))
    return child(a, "Expr", n.callee), args


def as_binary(a: MAst) -> tuple[MTok, MAst, MAst] | None:
    n = a.node
    if not isinstance(n, ast.Binary) or n.op_span is None:
        return None
    op = a.frag.slot_tok(n.op_span.start)
    if op is None:
        return None
    return op, child(a, "Expr", n.lhs), child(a, "Expr", n.rhs)


def as_field(a: MAst) -> tuple[MAst, MTok] | None:
    n = a.node
    if not isinstance(n, ast.Field):
        return None
    name = a.frag.slot_tok(n.name_span.start)
    if name is None:
        return None
    return child(a, "Expr", n.base), name


# ---------------------------------------------------------------------------
# `std.meta.lit` (decisions D-173)


def lit_token(kind: str, text: str, value: object, span: Span, ctx: str, suffix: str | None = None) -> MTok:
    tok = Token(kind=kind, text=text, span=span, value=value, nl_before=False)
    tok.suffix = suffix
    return MTok(tok, ctx)


def negated(inner: MTok, span: Span, ctx: str) -> MGroup:
    """``( - x )``: a negative literal as one atomic operand."""
    minus = lit_token("punct", "-", None, span, ctx)
    open_tok = Token(kind="punct", text="(", span=span, value=None)
    close_tok = Token(kind="punct", text=")", span=span, value=None)
    return MGroup("Paren", tokens_of([minus, inner], None), open_tok, close_tok, span, span, False)


def f32_round(v: float) -> float:
    """``v`` rounded to the nearest `f32` (an infinity beyond its range)."""
    try:
        return struct.unpack("<f", struct.pack("<f", v))[0]
    except OverflowError:
        return math.copysign(math.inf, v)


def reads_back(text: str, v: float, bits: int) -> bool:
    x = float(text)
    if bits == 32:
        x = f32_round(x)
    return x == v


def float_text(v: float, bits: int) -> str:
    """The shortest decimal text that reads back as the finite ``v >= 0``
    at ``bits`` precision (decisions D-173, D-179): the fewest significant
    digits that do, written in plain notation (``0.1``, ``2.5``,
    ``1234.5``) or with an exponent (``1e-7``, ``1e15``,
    ``1.2345679e8``), whichever is shorter -- the plain form on a tie unless
    it pads the digits with zeros before its `.0` -- and always with a `.`
    or an exponent."""
    if v == 0.0:
        return "0.0"
    sci = ""
    p = 1
    while p <= 17:
        cand = format(v, "." + str(p - 1) + "e")
        if reads_back(cand, v, bits):
            sci = cand
            break
        p += 1
    if sci == "":
        sci = format(v, ".16e")
    mant, exp_text = sci.split("e")
    exp = int(exp_text)
    digits = mant.replace(".", "").rstrip("0")
    if digits == "":
        digits = "0"
    n = len(digits)
    with_exp = digits[0]
    if n > 1:
        with_exp = with_exp + "." + digits[1:]
    with_exp = with_exp + "e" + str(exp)
    padded = False
    if exp >= 0:
        if exp + 1 >= n:
            plain = digits + "0" * (exp + 1 - n) + ".0"
            padded = exp + 1 > n
        else:
            plain = digits[0:exp + 1] + "." + digits[exp + 1:]
    else:
        plain = "0." + "0" * (-exp - 1) + digits
    if len(plain) < len(with_exp) or (len(plain) == len(with_exp) and not padded):
        return plain
    return with_exp


def escape_str(data: bytes) -> str | None:
    """``data`` as the body of a string literal (None if it is not UTF-8)."""
    try:
        s = data.decode("utf-8")
    except UnicodeDecodeError:
        return None
    out: list[str] = []
    for ch in s:
        c = ord(ch)
        if ch == "\\":
            out.append("\\\\")
        elif ch == "\"":
            out.append("\\\"")
        elif ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif c == 0:
            out.append("\\0")
        elif c < 0x20 or c == 0x7F:
            out.append("\\x" + format(c, "02x"))
        else:
            out.append(ch)
    return "".join(out)


def lit_int(v: int, suffix: str | None, span: Span, ctx: str) -> object:
    text = str(abs(v))
    if suffix is not None:
        text = text + suffix
    tok = lit_token("int", text, abs(v), span, ctx, suffix)
    if v < 0:
        return negated(tok, span, ctx)
    return tok


def lit_float(v: float, bits: int, suffix: str | None, span: Span, ctx: str) -> object | None:
    if math.isnan(v) or math.isinf(v):
        return None
    neg = v < 0 or (v == 0.0 and math.copysign(1.0, v) < 0)
    mag = abs(v)
    text = float_text(mag, bits)
    if suffix is not None:
        text = text + suffix
    tok = lit_token("float", text, mag, span, ctx, suffix)
    if neg:
        return negated(tok, span, ctx)
    return tok


def lit_bool(v: bool, span: Span, ctx: str) -> MTok:
    if v:
        return lit_token("kw", "true", None, span, ctx)
    return lit_token("kw", "false", None, span, ctx)


def lit_str(data: bytes, span: Span, ctx: str) -> MTok | None:
    body = escape_str(data)
    if body is None:
        return None
    return lit_token("str", "\"" + body + "\"", data, span, ctx)


# ---------------------------------------------------------------------------
# Phase 4f: raw brace arguments, splicing and hygiene (spec 6.4; decisions
# D-180..D-189)


class RawFrame:
    """An open delimiter while a raw group's tokens become trees: its kind
    (``(`` / ``[`` / ``{``, "" for the result), its token, and the trees so
    far."""

    def __init__(self, kind: str, open_tok: Token | None):
        self.kind = kind
        self.open_tok = open_tok
        self.items: list = []


def opener_kind(text: str) -> str:
    if text == ")":
        return "("
    if text == "]":
        return "["
    return "{"


def delim_of(kind: str) -> str:
    if kind == "(":
        return "Paren"
    if kind == "[":
        return "Bracket"
    return "Brace"


def dissolve_top(frames: list[RawFrame], ctx: str) -> None:
    """The innermost frame was never closed: an unbalanced ``(`` / ``[``
    stays a plain ``Punct`` with its trees after it (decisions D-181)."""
    f = frames.pop()
    parent = frames[len(frames) - 1].items
    if f.open_tok is not None:
        parent.append(MTok(f.open_tok, ctx))
    for x in f.items:
        parent.append(x)


def close_raw_frame(frames: list[RawFrame], j: int, close_tok: Token | None, ctx: str) -> None:
    """Close ``frames[j]`` (dissolving the unbalanced ones above it) into
    an ``MGroup`` of its parent."""
    while len(frames) - 1 > j:
        dissolve_top(frames, ctx)
    f = frames.pop()
    assert f.open_tok is not None
    inner = tokens_of(f.items, f.open_tok.span)
    close_span = f.open_tok.span
    if close_tok is not None:
        close_span = close_tok.span
    elif len(f.items) > 0:
        close_span = tree_last_span(f.items[len(f.items) - 1])
    frames[len(frames) - 1].items.append(MGroup(delim_of(f.kind), inner, f.open_tok, close_tok, f.open_tok.span,
                                                close_span, f.open_tok.nl_before))


def raw_trees(tokens: list[Token], ctx: str, span: Span | None) -> MTokens:
    """The ``Tokens`` value of a raw ``{ ... }`` argument's inner tokens
    (spec 6.4 table: ``comptime Tokens``; decisions D-181), every token with
    the caller's hygiene context ``ctx``: balanced ``{}`` / ``()`` / ``[]``
    are ``Group`` s (a nested raw group too), an unbalanced ``(`` / ``[`` /
    ``)`` / ``]`` stays a plain ``Punct``, escaped braces and ``\\\\`` are
    ``Punct`` tokens with ``escaped`` set, rule-6 characters ``Punct`` s.
    Built with explicit stacks: arbitrarily deep nesting, no recursion."""
    frames: list[RawFrame] = [RawFrame("", None)]
    work: list[tuple[list[Token], int, Token | None]] = [(tokens, 0, None)]
    while len(work) > 0:
        toks, k, owner = work.pop()
        if k >= len(toks):
            if owner is not None:
                j = len(frames) - 1
                while j > 0 and not (frames[j].kind == "{" and frames[j].open_tok is owner.open_tok):
                    j -= 1
                close_raw_frame(frames, j, owner.close_tok, ctx)
            continue
        t = toks[k]
        work.append((toks, k + 1, owner))
        if t.kind == "group" and t.open_tok is not None:
            frames.append(RawFrame("{", t.open_tok))
            v = t.value
            inner: list[Token] = []
            if isinstance(v, list):
                inner = v
            work.append((inner, 0, t))
            continue
        if t.kind == "punct" and (t.text == "(" or t.text == "[" or t.text == "{"):
            frames.append(RawFrame(t.text, t))
            continue
        if t.kind == "punct" and (t.text == ")" or t.text == "]" or t.text == "}"):
            want = opener_kind(t.text)
            j = len(frames) - 1
            while j > 0 and frames[j].kind != want and not (want != "{" and frames[j].kind == "{"):
                j -= 1
            if j > 0 and frames[j].kind == want:
                close_raw_frame(frames, j, t, ctx)
            else:
                frames[len(frames) - 1].items.append(MTok(t, ctx))  # a stray closer
            continue
        frames[len(frames) - 1].items.append(MTok(t, ctx))
    while len(frames) > 1:
        dissolve_top(frames, ctx)
    return tokens_of(frames[0].items, span)


def first_lex_error(tokens: list[Token]) -> object:
    """The first lexical error the lexer kept in a raw group's tokens
    (``Token.deferred``, nested groups included), or None."""
    work: list[tuple[list[Token], int]] = [(tokens, 0)]
    while len(work) > 0:
        toks, k = work.pop()
        if k >= len(toks):
            continue
        t = toks[k]
        work.append((toks, k + 1))
        if t.deferred is not None and len(t.deferred) > 0:
            return t.deferred[0]
        if t.kind == "group":
            v = t.value
            if isinstance(v, list):
                work.append((v, 0))
    return None


def is_definition_ctx(ctx: str) -> bool:
    """A hygiene context 4e's ``quote`` stamps (the defining function's
    qualified name, ``<const>``), which a splice replaces by the
    expansion's own (decisions D-185); "" (code the user wrote) and
    ``#N`` (an expansion's or ``gensym`` 's) are kept."""
    return ctx != "" and not ctx.startswith("#")


def ctx_text(hyg: int) -> str:
    if hyg == 0:
        return ""
    return "#" + str(hyg)


def ctx_id(ctx: str) -> int:
    """The hygiene id of a context: 0 for the user's, N for ``#N``."""
    if ctx.startswith("#"):
        k = 1
        n = 0
        while k < len(ctx) and "0" <= ctx[k] <= "9":
            n = n * 10 + (ord(ctx[k]) - 48)
            k += 1
        return n
    return 0


def stamp(t: MTokens, ctx: str) -> MTokens:
    """``t`` with every definition context replaced by ``ctx`` (an
    expansion's fresh context, decisions D-185): a copy, made with an
    explicit stack (shared groups are copied once per occurrence, which
    the splice's quota charge bounds)."""
    root: list = []
    stack: list[tuple[MTokens, int, list, MGroup | None]] = [(t, 0, root, None)]
    while len(stack) > 0:
        src, k, out, g = stack.pop()
        if k >= src.length:
            if g is not None:
                ng = MGroup(g.delim, MTokens(out, 0, len(out), g.tokens.span), g.open_tok, g.close_tok, g.open_span,
                            g.close_span, g.nl_before, g.ast_kind)
                stack[len(stack) - 1][2].append(ng)
            continue
        stack.append((src, k + 1, out, g))
        tree = src.tree(k)
        if isinstance(tree, MTok):
            if is_definition_ctx(tree.ctx):
                out.append(MTok(tree.tok, ctx))
            else:
                out.append(tree)
        else:
            assert isinstance(tree, MGroup)
            stack.append((tree.tokens, 0, [], tree))
    return MTokens(root, 0, len(root), t.span)


class QuotaState:
    """The eval quota all nested expansions of one top-level expansion
    share (spec 6.4 "shares the comptime eval quota"; decisions D-186):
    the backward branches and calls used so far and the quota (raised by
    ``@set_eval_quota``)."""

    def __init__(self, quota: int):
        self.quota = quota
        self.branches = 0


class Expansion:
    """One expansion of a macro call (or one ``std.meta.gensym`` context,
    ``kind`` "gensym"), whose id is the hygiene context of the identifiers
    its ``quote`` s made (decisions D-185): the macro's qualified name and
    definition (name span, module), ``call`` the outermost caller-written
    call (a real span), the enclosing expansion (``parent``) and the depth
    it makes (M003 beyond 128, D-187); the root's ``quota`` and
    ``stopped`` (M003 or C002 reported: nothing more is expanded);
    ``caller_ctx`` the context of the call (what ``std.meta.ident`` uses);
    ``name`` the identifier of a gensym context."""

    def __init__(self, id: int, kind: str, macro: str, def_span: Span | None, def_module: object, call: Span,
                 parent: "Expansion | None", caller_ctx: str, name: str = ""):
        self.id = id
        self.kind = kind
        self.macro = macro
        self.def_span = def_span
        self.def_module = def_module
        self.call = call
        self.parent = parent
        self.caller_ctx = caller_ctx
        self.name = name
        self.depth = 1
        self.root: Expansion = self
        if parent is not None:
            self.depth = parent.depth + 1
            self.root = parent.root
        self.stopped = False
        self.quota: QuotaState | None = None
        if parent is not None:
            self.quota = parent.root.quota
        # The struct or enum whose body declares the macro (``types.Type``,
        # None at module level): a `Self` its code writes names it (D-185).
        self.def_owner: object = None

    def __repr__(self) -> str:
        return f"<expansion #{self.id} of {self.macro}>"


def strip_link(sp: Span) -> Span:
    if sp.expansion is None:
        return sp
    return Span(sp.file, sp.start, sp.end)


def inside(sp: Span, outer: Span) -> bool:
    return sp.file is outer.file and outer.start <= sp.start and sp.end <= outer.end


def parse_code(t: MTokens, kind: str, fallback: Span) -> "tuple[ast.Node, Fragment] | ParseFailure":
    """The code a macro returned parsed as ``kind`` for its splice position
    (decisions D-182): "Expr", "Stmts", "Items" or "Type" -- raw brace
    groups are found again (``lexer.nest_groups``), so nested macro calls
    with brace arguments work; a failure is the first diagnostic."""
    frag = build_fragment(t)
    assert frag.src is not None
    toks = nest_groups(frag.src, frag.toks)
    diags = Diagnostics()
    node: ast.Node | None = None
    try:
        node = parser.parse_fragment(frag.src, toks, kind, diags)
    except TooManyErrors:
        node = None
    if node is None or len(diags.items) > 0:
        if len(diags.items) == 0:
            return ParseFailure(tokens_span(t, fallback), f"expected {article(kind)}")
        d = diags.items[0]
        return ParseFailure(failure_span(frag, d.span.start, t, fallback), fragment_message(d.message))
    return node, frag


class Remapper:
    """Gives the nodes a fragment parse made real spans and hygiene
    contexts (decisions D-184, D-185): a node whose tokens the caller wrote
    (all inside ``call``) spans them; any other one spans ``call`` with an
    ``ExpansionLink`` to its first macro-made token.  ``exp`` is the
    expansion (stamped on calls); ``by_id`` every expansion by id - 1, so
    a token another macro's ``quote`` made and passed in through an
    argument is that macro's (in the link, and for an ``unsafe`` block or
    fn it starts: D-184, D-188)."""

    def __init__(self, frag: Fragment, exp: Expansion, by_id: "list[Expansion] | None" = None):
        self.frag = frag
        self.exp = exp
        self.by_id = by_id
        self.call = exp.call
        n = len(frag.flat)
        self.made: list[bool] = []
        self.count: list[int] = [0]
        c = 0
        for f in frag.flat:
            m = not inside(f.real, self.call)
            self.made.append(m)
            if m:
                c += 1
            self.count.append(c)
        self.next_made: list[int] = [n] * (n + 1)
        i = n - 1
        while i >= 0:
            if self.made[i]:
                self.next_made[i] = i
            else:
                self.next_made[i] = self.next_made[i + 1]
            i -= 1
        self.seen: set = set()

    def slots(self, sp: Span) -> tuple[int, int]:
        n = len(self.frag.flat)
        lo = sp.start // 2
        hi = (sp.end + 1) // 2
        if lo >= n:
            lo = n - 1
        if lo < 0:
            lo = 0
        if hi <= lo:
            hi = lo + 1
        if hi > n:
            hi = n
        return lo, hi

    def span(self, sp: Span) -> Span:
        if sp.file is not self.frag.src or len(self.frag.flat) == 0:
            return sp
        lo, hi = self.slots(sp)
        flat = self.frag.flat
        if self.count[hi] - self.count[lo] == 0:
            a = flat[lo].real
            b = flat[hi - 1].real
            if a.file is b.file and b.end >= a.start:
                return Span(a.file, a.start, b.end)
            return a
        j = self.next_made[lo]
        if j >= hi:
            j = lo
        origin = strip_link(flat[j].real)
        return Span(self.call.file, self.call.start, self.call.end, ExpansionLink(self.exp_at(j).macro, origin))

    def opt(self, sp: Span | None) -> Span | None:
        if sp is None:
            return None
        return self.span(sp)

    def exp_at(self, i: int) -> Expansion:
        """The expansion whose ``quote`` made the token of slot ``i`` -- by
        its hygiene context, so a token an enclosing macro wrote and passed
        in is the enclosing macro's -- else this one."""
        if self.by_id is None or i < 0 or i >= len(self.frag.flat):
            return self.exp
        f = self.frag.flat[i]
        if f.role != 0 or not isinstance(f.tree, MTok):
            return self.exp
        k = ctx_id(f.tree.ctx)
        if k <= 0 or k > len(self.by_id):
            return self.exp
        e = self.by_id[k - 1]
        if e.kind == "gensym" and e.parent is not None:
            return e.parent  # a gensym name: made by the macro that asked for it
        if e.kind != "macro":
            return self.exp
        return e

    def keyword_at(self, i: int) -> Span | None:
        """The real span of the token in slot ``i`` (a keyword a ``quote``
        wrote: its place in the macro's definition; phase 7b, D-430)."""
        if i < 0 or i >= len(self.frag.flat):
            return None
        return strip_link(self.frag.flat[i].real)

    def made_at(self, sp: Span) -> bool:
        """The first token of ``sp`` is macro-made."""
        if sp.file is not self.frag.src or len(self.frag.flat) == 0:
            return False
        lo, _hi = self.slots(sp)
        return self.made[lo]

    def hyg_at(self, offset: int) -> int:
        """The hygiene id of the token at the virtual ``offset``."""
        m = self.frag.slot_tok(offset)
        if m is None:
            return 0
        return ctx_id(m.ctx)

    def token(self, tok: object) -> object:
        """A copy of a lexer token with its span remapped."""
        if not isinstance(tok, Token):
            return tok
        t2 = Token(kind=tok.kind, text=tok.text, span=self.span(tok.span), value=tok.value, nl_before=tok.nl_before,
                   doc=tok.doc, suffix=tok.suffix, is_byte=tok.is_byte, is_raw=tok.is_raw, escaped=tok.escaped,
                   invisible=tok.invisible)
        return t2

    def errors(self, errs: list) -> None:
        for d in errs:
            if isinstance(d, Diagnostic):
                if d.span is not None:
                    d.span = self.span(d.span)
                for lab in d.secondary:
                    lab.span = self.span(lab.span)
            else:
                d.span = self.span(d.span)

    def raw(self, g: ast.RawGroup) -> None:
        """A raw group in the expansion: the original trees between its
        braces (with their spans and contexts) for a nested macro."""
        sp = g.span
        if sp.file is self.frag.src and len(self.frag.flat) > 0:
            lo, hi = self.slots(sp)
            inner_hi = hi - 1
            if g.close_tok is None:
                inner_hi = hi
            if inner_hi < lo + 1:
                inner_hi = lo + 1
            g.trees = self.frag.trees_between(lo + 1, inner_hi)
        if g.block is not None:
            self.node(g.block)
        self.errors(g.errors)
        self.errors(g.struct_errors)
        g.open_tok = self.token(g.open_tok)
        g.close_tok = self.token(g.close_tok)
        g.span = self.span(g.span)

    def nodes(self, xs: list) -> None:
        for x in xs:
            self.node(x)

    def node(self, n: object) -> None:
        """Remap ``n`` and everything under it, once."""
        if n is None or not isinstance(n, ast.Node):
            return
        if n in self.seen:
            return
        self.seen.add(n)
        if isinstance(n, ast.RawGroup):
            self.raw(n)
            return
        if isinstance(n, ast.Name):
            n.hygiene = self.hyg_at(n.span.start)
        elif isinstance(n, ast.BindPat):
            n.hygiene = self.hyg_at(n.span.start)
        elif isinstance(n, ast.Var):
            n.hygiene = self.hyg_at(n.name_span.start)
            n.name_span = self.span(n.name_span)
        elif isinstance(n, ast.Param):
            n.hygiene = self.hyg_at(n.name_span.start)
            n.name_span = self.span(n.name_span)
        elif isinstance(n, ast.Capture):
            n.hygiene = self.hyg_at(n.span.end - 1)
        elif isinstance(n, ast.Call):
            n.expansion = self.exp.id
            if n.span.file is self.frag.src:
                # Each argument's slots, for a variadic code parameter
                # (phase 5.1c, decisions D-292), before the spans are real.
                arg_slots: list[tuple[int, int]] = []
                for a in n.args:
                    arg_slots.append(self.frag.slots(a))
                n.code_frag = self.frag
                n.arg_slots = arg_slots
        elif isinstance(n, ast.StructLit):
            n.expansion = self.exp.id
        elif isinstance(n, ast.StructType) or isinstance(n, ast.EnumType) or isinstance(n, ast.InterfaceType):
            n.hygiene = self.hyg_at(n.span.start)
        elif isinstance(n, ast.Block):
            if n.is_unsafe and self.made_at(n.span):
                n.macro_origin = self.exp_at(self.slots(n.span)[0])
                n.macro_keyword = self.keyword_at(self.slots(n.span)[0])
            n.end_span = self.span(n.end_span)
        elif isinstance(n, ast.FnDecl):
            n.hygiene = self.hyg_at(n.name_span.start)
            if n.unsafe_span is not None:
                if self.made_at(n.unsafe_span):
                    n.macro_origin = self.exp_at(self.slots(n.unsafe_span)[0])
                    n.macro_keyword = self.keyword_at(self.slots(n.unsafe_span)[0])
                n.unsafe_span = self.span(n.unsafe_span)
            n.name_span = self.span(n.name_span)
        elif isinstance(n, ast.ConstDecl):
            n.hygiene = self.hyg_at(n.name_span.start)
            n.name_span = self.span(n.name_span)
        elif isinstance(n, ast.FieldDecl) or isinstance(n, ast.VariantDecl):
            n.name_span = self.span(n.name_span)
        elif isinstance(n, ast.Field) or isinstance(n, ast.FieldInit) or isinstance(n, ast.FieldPat):
            n.name_span = self.span(n.name_span)
        elif isinstance(n, ast.Binary) or isinstance(n, ast.Assign):
            if isinstance(n, ast.Binary) and n.op_span is not None:
                n.hygiene = self.hyg_at(n.op_span.start)
            n.op_span = self.opt(n.op_span)
        elif isinstance(n, ast.ImportDecl):
            segs: list[Span] = []
            for sp in n.seg_spans:
                segs.append(self.span(sp))
            n.seg_spans = segs
            n.alias_span = self.opt(n.alias_span)
        elif isinstance(n, ast.Quote):
            n.open_span = self.span(n.open_span)
            n.close_span = self.span(n.close_span)
        elif isinstance(n, ast.QuoteTok):
            n.tok = self.token(n.tok)
        elif isinstance(n, ast.QuoteGroup):
            n.open_tok = self.token(n.open_tok)
            n.close_tok = self.token(n.close_tok)
        elif isinstance(n, ast.QuoteRepeat):
            n.open_span = self.span(n.open_span)
            n.close_span = self.span(n.close_span)
        for c in ast_kids(n):
            self.node(c)
        n.span = self.span(n.span)


def ast_kids(n: ast.Node) -> list:
    """Every node directly under ``n`` (in any position), for ``Remapper``."""
    out: list = []
    if isinstance(n, ast.Item):
        for a in n.attrs:
            out.append(a)
    if isinstance(n, ast.Attribute) or isinstance(n, ast.BuiltinCall):
        for x in n.args:
            out.append(x)
        for kw in n.kwargs:
            out.append(kw[1])
        return out
    if isinstance(n, ast.Module):
        for a in n.attrs:
            out.append(a)
        for it in n.items:
            out.append(it)
        return out
    if isinstance(n, ast.FnDecl):
        for p in n.params:
            out.append(p)
        out.append(n.ret)
        out.append(n.body)
        return out
    if isinstance(n, ast.Param):
        out.append(n.ty)
        return out
    if isinstance(n, ast.ConstDecl):
        out.append(n.ty)
        out.append(n.value)
        return out
    if isinstance(n, ast.ExternBlock):
        for f in n.fns:
            out.append(f)
        return out
    if isinstance(n, ast.TestDecl) or isinstance(n, ast.ComptimeItem):
        out.append(n.body)
        return out
    if isinstance(n, ast.MacroItem):
        out.append(n.expr)
        return out
    if isinstance(n, ast.DotName):
        return out
    if isinstance(n, ast.Field):
        out.append(n.base)
        return out
    if isinstance(n, ast.Index):
        out.append(n.base)
        out.append(n.index)
        return out
    if isinstance(n, ast.SliceExpr):
        out.append(n.base)
        out.append(n.lo)
        out.append(n.hi)
        return out
    if isinstance(n, ast.Call):
        out.append(n.callee)
        for x in n.args:
            out.append(x)
        return out
    if isinstance(n, ast.Unary) or isinstance(n, ast.Try):
        out.append(n.operand)
        return out
    if isinstance(n, ast.Binary):
        out.append(n.lhs)
        out.append(n.rhs)
        return out
    if isinstance(n, ast.Cast):
        out.append(n.expr)
        out.append(n.ty)
        return out
    if isinstance(n, ast.StructLit):
        out.append(n.ty)
        for fi in n.fields:
            out.append(fi)
        out.append(n.raw)
        return out
    if isinstance(n, ast.FieldInit):
        out.append(n.value)
        return out
    if isinstance(n, ast.ArrayLit) or isinstance(n, ast.Tuple):
        for x in n.elems:
            out.append(x)
        return out
    if isinstance(n, ast.Paren):
        out.append(n.inner)
        return out
    if isinstance(n, ast.Block):
        for st in n.stmts:
            out.append(st)
        out.append(n.tail)
        return out
    if isinstance(n, ast.If):
        out.append(n.cond)
        out.append(n.then)
        out.append(n.else_)
        return out
    if isinstance(n, ast.MatchArm):
        out.append(n.pattern)
        out.append(n.body)
        return out
    if isinstance(n, ast.Match):
        out.append(n.scrutinee)
        for arm in n.arms:
            out.append(arm)
        return out
    if isinstance(n, ast.While):
        out.append(n.cond)
        out.append(n.body)
        return out
    if isinstance(n, ast.For):
        out.append(n.pattern)
        out.append(n.iter)
        out.append(n.body)
        return out
    if isinstance(n, ast.Loop):
        out.append(n.body)
        return out
    if isinstance(n, ast.Break) or isinstance(n, ast.Return):
        out.append(n.value)
        return out
    if isinstance(n, ast.Closure):
        for cap in n.captures:
            out.append(cap)
        for p in n.params:
            out.append(p)
        out.append(n.ret)
        out.append(n.body)
        return out
    if isinstance(n, ast.Quote):
        for p in n.parts:
            out.append(p)
        return out
    if isinstance(n, ast.QuoteGroup) or isinstance(n, ast.QuoteRepeat):
        for p in n.parts:
            out.append(p)
        return out
    if isinstance(n, ast.QuoteSplice):
        out.append(n.expr)
        return out
    if isinstance(n, ast.FieldDecl):
        out.append(n.ty)
        return out
    if isinstance(n, ast.StructType) or isinstance(n, ast.UnionType):
        for a in n.attrs:
            out.append(a)
        for fd in n.fields:
            out.append(fd)
        for d in n.decls:
            out.append(d)
        return out
    if isinstance(n, ast.InterfaceType):
        for a in n.attrs:
            out.append(a)
        for em in n.embeds:
            out.append(em)
        for d in n.decls:
            out.append(d)
        return out
    if isinstance(n, ast.VariantDecl):
        out.append(n.payload)
        return out
    if isinstance(n, ast.EnumType):
        for a in n.attrs:
            out.append(a)
        out.append(n.tag_ty)
        for v in n.variants:
            out.append(v)
        for d in n.decls:
            out.append(d)
        return out
    if isinstance(n, ast.PtrType):
        out.append(n.pointee)
        return out
    if isinstance(n, ast.ArrayType):
        out.append(n.length)
        out.append(n.elem)
        return out
    if isinstance(n, ast.SliceType):
        out.append(n.elem)
        return out
    if isinstance(n, ast.OptionalType):
        out.append(n.inner)
        return out
    if isinstance(n, ast.DynType):
        out.append(n.iface)
        return out
    if isinstance(n, ast.DynConvert):
        out.append(n.iface)
        out.append(n.arg)
        return out
    if isinstance(n, ast.ErrorUnionType):
        out.append(n.error)
        out.append(n.ok)
        return out
    if isinstance(n, ast.FnTypeExpr):
        for x in n.params:
            out.append(x)
        out.append(n.ret)
        return out
    if isinstance(n, ast.Let):
        out.append(n.pattern)
        out.append(n.ty)
        out.append(n.value)
        return out
    if isinstance(n, ast.Var):
        out.append(n.ty)
        out.append(n.value)
        return out
    if isinstance(n, ast.Assign):
        out.append(n.target)
        out.append(n.value)
        return out
    if isinstance(n, ast.ExprStmt):
        out.append(n.expr)
        return out
    if isinstance(n, ast.Defer):
        out.append(n.body)
        return out
    if isinstance(n, ast.ErrDefer):
        out.append(n.call)
        return out
    if isinstance(n, ast.ConstStmt):
        out.append(n.decl)
        return out
    if isinstance(n, ast.LitPat):
        out.append(n.value)
        return out
    if isinstance(n, ast.EnumPat):
        out.append(n.path)
        out.append(n.sub)
        return out
    if isinstance(n, ast.StructPat):
        out.append(n.path)
        for fp in n.fields:
            out.append(fp)
        return out
    if isinstance(n, ast.FieldPat):
        out.append(n.pattern)
        return out
    if isinstance(n, ast.TuplePat):
        for p in n.elems:
            out.append(p)
        return out
    if isinstance(n, ast.OrPat):
        for p in n.alts:
            out.append(p)
        return out
    return out
