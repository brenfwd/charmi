"""Parser: tokens to the untyped AST (spec 2; docs/internals.md "Parser").

Recursive descent for items, statements and patterns; Pratt (binding-power)
parsing for binary operators.  The parser covers the whole surface grammar of
the spec, including syntax whose semantics land in later phases.

Precedence, loosest first (spec 2 table, decisions D-021, D-111, D-133):

    ..                                   non-associative
    |>                                   left-associative (pipeline)
    ??                                   right-associative (option default)
    or
    and
    == != < <= > >=                      non-associative (chaining is S007)
    |
    ^
    &
    << >>
    + - +% -%
    * / % *% **
    as                                   `x as T`, left-associative
    prefix - not ~ & &mut * try          (and type prefixes ? ?? ! *mut [N] [])
    postfix call .f [i] ? ; then `E!T`

Newline rules: decisions D-002 and D-038.  Struct-literal rules: D-039
(`break` / `return` in heads take no `{` value: D-112).

Raw brace groups (spec 6.4; phase 4f, decisions D-180, D-181): the lexer
makes each ``{`` in a candidate argument position one ``group`` token.  The
parser flattens them back (``flatten_groups``: the ``{``, the inner tokens,
the ``}``, remembering where each group starts and ends), so wherever the
grammar needs an ordinary ``{`` -- a block, a struct-literal body, a
pattern -- it parses the tokens exactly as before, reporting the lexical
errors the lexer kept on them (``Token.deferred``) as it reads them and
dropping the rule-6 ``invalid`` tokens (a group with a mid-line ``\\\\``
is flattened into its text lexed again as code, ``lexer.relex_group``,
D-190).  Where the grammar takes a raw group -- a whole call argument
``f({ ... })`` or a trailing ``f(x) { ... }`` group on the same line, never
in a ``no_struct`` head or type position -- it makes an ``ast.RawGroup`` of
the tokens, with their parse as an ordinary block made silently into a
scratch sink (``silent_begin`` / ``silent_end``) for sema's block reading;
a trailing group with the struct-literal shape (D-039) that parses as a
struct-literal body stays an ``ast.StructLit`` with ``raw`` set.  A `{`
after a name is ordinary code: with the struct-literal shape it is a
struct literal (``raw`` set from its tokens) or, when it is none, the
paren-less call ``name({ .. })`` (``parse_parenless``, D-190).

Error handling: a syntax error is reported to ``diags`` and then
``ParseError`` is raised; it is caught at the nearest recovery point (module
item, block statement, struct/enum member, match arm, extern fn), which skips
tokens to a plausible restart point (``recover``).  ``TooManyErrors`` from
``diags`` is never caught here; the driver handles it.  Expressions that fail
never produce a node, so no error nodes reach later stages.

Debugging entry point::

    uv run python -m charmi0.parser FILE [--spans] [--tokens]

prints the AST as an S-expression (``dump``); ``sexp(node)`` is the
single-line form the unit tests compare against.
"""

from __future__ import annotations

import sys

from . import ast
from .diagnostics import Diagnostic, Diagnostics, Label, SourceFile, Span, TooManyErrors
from .lexer import LexError, Token, dump_bytes, dump_str, dump_value, format_tokens, lex, relex_group, tok_list


class ParseError(Exception):
    """Raised after a syntax error was reported; caught at recovery points."""


# Binary operators and their binding power (higher binds tighter).
BINARY_BP: dict[str, int] = {
    "..": 1,
    "|>": 2,  # pipeline (spec 2 "Pipelines", level 13): left-associative, below `??` (D-133)
    "??": 3,  # option default (spec 5.1): right-associative, below `or` (D-111)
    "or": 4,
    "and": 5,
    "==": 6,
    "!=": 6,
    "<": 6,
    "<=": 6,
    ">": 6,
    ">=": 6,
    "|": 7,
    "^": 8,
    "&": 9,
    "<<": 10,
    ">>": 10,
    "+": 11,
    "-": 11,
    "+%": 11,
    "-%": 11,
    "*": 12,
    "/": 12,
    "%": 12,
    "*%": 12,
    "**": 12,
}
RANGE_BP = 1
COMPARE_BP = 6
CAST_BP = 13

ASSIGN_OPS: list[str] = ["=", "+=", "-=", "*=", "&=", "|=", "^="]

# Operators that, at the start of a line, begin a new statement instead of
# continuing a binary expression (D-002).
NEWLINE_BREAKING_OPS: list[str] = ["-", "*", "**", "&"]

ITEM_KEYWORDS: list[str] = ["fn", "pub", "const", "import", "package", "extern", "unsafe", "comptime"]

STATEMENT_KEYWORDS: list[str] = [
    "let", "var", "defer", "errdefer", "return", "break", "continue", "if", "while",
    "for", "loop", "match",
]


def tok_is(tok: Token, text: str) -> bool:
    """True if ``tok`` is the punctuation or keyword ``text``."""
    return (tok.kind == "punct" or tok.kind == "kw") and tok.text == text


def describe(tok: Token) -> str:
    if tok.kind == "eof":
        return "end of file"
    if tok.invisible:
        # The made-up parenthesis of an `Ast(K)` splice (phase 4e, D-174).
        if tok.text == "(":
            return "spliced code"
        return "the end of spliced code"
    if tok.kind == "ident":
        return f"identifier `{tok.text}`"
    if tok.kind == "kw":
        return f"keyword `{tok.text}`"
    if tok.kind == "int" or tok.kind == "float":
        return f"number `{tok.text}`"
    if tok.kind == "str":
        return "string literal"
    if tok.kind == "char":
        return "character literal"
    return f"`{tok.text}`"


def has_attr(attrs: list[ast.Attribute], name: str) -> bool:
    for a in attrs:
        if a.name == name:
            return True
    return False


def closer_of(text: str) -> str:
    if text == "(":
        return ")"
    if text == "[":
        return "]"
    return "}"


def delim_name(text: str) -> str:
    """The ``Delimiter`` variant of an opening delimiter (spec 6.4)."""
    if text == "(":
        return "Paren"
    if text == "[":
        return "Bracket"
    return "Brace"


def can_start_expr(tok: Token) -> bool:
    k = tok.kind
    if k == "int" or k == "float" or k == "str" or k == "char" or k == "ident" or k == "builtin":
        return True
    if k == "kw":
        return tok.text in (
            "true", "false", "null", "not", "try", "if", "match", "while", "for",
            "loop", "break", "continue", "return", "comptime", "unsafe", "fn",
            "struct", "enum", "union", "linear", "quote", "type", "extern", "interface", "dyn",
        )
    if k == "punct":
        return tok.text in ("-", "*", "**", "&", "~", "?", "??", "!", "(", "[", "{", ".")
    return False


def starts_type(tok: Token) -> bool:
    """Tokens that can begin the element type in ``[N]T`` / ``[]T``."""
    k = tok.kind
    if k == "ident" or k == "builtin":
        return True
    if k == "kw":
        return tok.text in ("fn", "struct", "enum", "union", "linear", "type", "extern", "interface", "dyn")
    if k == "punct":
        # `**` is deliberately absent: `[0] ** 4096` is array repetition.
        # `??` is a type start (`[2]??u8`): an array literal is never an
        # option, so `[x] ?? y` could only be a type error (D-111).
        return tok.text in ("*", "&", "?", "??", "[", "(")
    return False


def is_type_decl_start(tok: Token) -> bool:
    return (tok_is(tok, "struct") or tok_is(tok, "enum") or tok_is(tok, "union") or tok_is(tok, "linear")
            or tok_is(tok, "interface"))


def pub_destructure_len(tokens: list[Token], j: int) -> int:
    """The number of tokens of a ``pub destructure`` (2) or ``pub(package)
    destructure`` (5) prefix of a type expression starting at ``tokens[j]``,
    else 0 (decisions D-087, D-104); ``destructure`` is a contextual
    keyword, an identifier elsewhere."""
    if j >= len(tokens) or not tok_is(tokens[j], "pub"):
        return 0
    k = j + 1
    if k + 2 < len(tokens) and tok_is(tokens[k], "(") and tok_is(tokens[k + 1], "package") \
            and tok_is(tokens[k + 2], ")"):
        k += 3
    if k < len(tokens) and tokens[k].kind == "ident" and tokens[k].text == "destructure":
        return k - j + 1
    return 0


def is_struct_lit_type(e: ast.Expr) -> bool:
    """Expressions that may be followed by ``{ ... }`` as a struct literal (D-039)."""
    if isinstance(e, ast.Name):
        return True
    if isinstance(e, ast.Field):
        return True
    if isinstance(e, ast.Call):
        return True
    if isinstance(e, ast.BuiltinCall):
        return True
    if isinstance(e, ast.Paren) and e.invisible:
        # `$P { x: 1 }` with an `Ast(.Type)` (or `Ast(.Expr)`) `P` naming the
        # type: the splice is the type expression itself (decisions D-179).
        return is_struct_lit_type(e.inner)
    return False


def is_block_like(e: ast.Expr) -> bool:
    """Expressions ending in a `}`: a match arm with such a body needs no comma."""
    if isinstance(e, ast.Block):
        return True
    if isinstance(e, ast.If):
        return True
    if isinstance(e, ast.Match):
        return True
    if isinstance(e, ast.While):
        return True
    if isinstance(e, ast.For):
        return True
    if isinstance(e, ast.Loop):
        return True
    return False


def all_digits(s: str) -> bool:
    if s == "":
        return False
    for c in s:
        if c < "0" or c > "9":
            return False
    return True


def closer_of(opener: str) -> str:
    if opener == "(":
        return ")"
    if opener == "[":
        return "]"
    return "}"


def opener_of(closer: str) -> str:
    if closer == ")":
        return "("
    if closer == "]":
        return "["
    return "{"


def flatten_groups(tokens: list[Token], src: SourceFile | None = None) -> tuple[
        list[Token], dict[int, int], dict[int, Token], dict[int, list[LexError]], bool]:
    """The lexer's tokens with every ``group`` token replaced by its braces
    and inner tokens (iteratively; phase 4f, decisions D-180): the flat
    list; for the flat index of each group's ``{`` the index of its ``}``
    (-1 when the file ends inside it, M002) and the ``group`` token; for a
    flat index the ``LexError`` s reported when that token is read as code
    (its own, and those of the ``invalid`` tokens dropped before it); and
    whether some group is unterminated.  A group with a mid-line ``\\\\``
    (``Token.relex``) is flattened into its tokens lexed again as ordinary
    code (``lexer.relex_group``, decisions D-190): these are what the
    parser reads as a block or struct-literal body, while the ``group``
    token keeps rule 4's tokens for ``Tokens`` / ``Ast(K)`` readings."""
    flat: list[Token] = []
    group_end: dict[int, int] = {}
    group_tok: dict[int, Token] = {}
    deferred: dict[int, list[LexError]] = {}
    unterminated = False
    pending: list[LexError] = []
    stack: list[tuple[list[Token], int, int, Token | None]] = [(tokens, 0, -1, None)]
    while len(stack) > 0:
        toks, k, open_i, g = stack.pop()
        if k >= len(toks):
            if g is not None:
                if g.close_tok is not None:
                    if len(pending) > 0:
                        deferred[len(flat)] = pending
                        pending = []
                    group_end[open_i] = len(flat)
                    flat.append(g.close_tok)
                else:
                    group_end[open_i] = -1
                    unterminated = True
            continue
        t = toks[k]
        stack.append((toks, k + 1, open_i, g))
        if t.kind == "group" and t.open_tok is not None:
            i = len(flat)
            if len(pending) > 0:
                deferred[i] = pending
                pending = []
            group_tok[i] = t
            flat.append(t.open_tok)
            inner = tok_list(t)
            if t.relex and src is not None:
                again = relex_group(src, t)
                if again is not None:
                    inner = again
            stack.append((inner, 0, i, t))
            continue
        if t.invalid:
            if t.deferred is not None:
                for le in t.deferred:
                    pending.append(le)
            continue
        if t.deferred is not None or len(pending) > 0:
            errs = pending
            pending = []
            if t.deferred is not None:
                for le in t.deferred:
                    errs.append(le)
            if t.kind != "eof":
                deferred[len(flat)] = errs
        flat.append(t)
    return flat, group_end, group_tok, deferred, unterminated


def report_saved(diags: Diagnostics, errs: list) -> None:
    """Report the diagnostics a silent parse kept (``RawGroup.errors``):
    ``LexError`` s and ``Diagnostic`` s, in order."""
    for d in errs:
        if isinstance(d, LexError):
            diags.error(d.code, d.message, d.span, label=d.label)
        else:
            assert isinstance(d, Diagnostic)
            diags.error(d.code, d.message, d.span, label=d.label, secondary=d.secondary, notes=d.notes,
                        help=d.help)


def has_syntax_error(errs: list) -> bool:
    for d in errs:
        if isinstance(d, Diagnostic):
            return True
    return False


class Parser:
    def __init__(self, src: SourceFile, tokens: list[Token], diags: Diagnostics):
        self.src = src
        self.raw_groups: list[ast.RawGroup] = []  # every ast.RawGroup made (ast.Module.item_groups)
        flat, group_end, group_tok, deferred, unterminated = flatten_groups(tokens, src)
        self.tokens = flat
        # Raw brace groups (phase 4f, D-180): the flat index of each group's
        # `{` -> its `}` (-1: unterminated) and its `group` token; the lexical
        # errors to report when a token is read as code; while a silent
        # parse runs, the list they go to instead.
        self.group_end = group_end
        self.group_tok = group_tok
        self.deferred_at = deferred
        self.lex_sink: list | None = None
        # The paren-less calls made of struct-literal-shaped groups that are
        # no struct literal (``report_struct_fallbacks``, D-190).
        self.parenless: list[ast.Call] = []
        # The last error `fail` reported (code, message, start, end): a
        # recovery that resumes at the token it failed on does not report
        # the same error at the same span twice.
        self.last_fail: tuple[str, str, int, int] | None = None
        self.last_fail_file: object = None
        self.pos = 0
        self.diags = diags
        self.prev_end = 0
        # Opening delimiters consumed and not yet closed (innermost last);
        # used to point S005 at the unclosed delimiter.
        self.open_stack: list[Token] = []
        # An unterminated raw group was M002 already: no S005 cascade (D-180).
        self.eof_reported = unterminated
        # D-002 newline rules apply only outside `(...)` / `[...]` (D-038).
        self.nl_sensitive = True
        # Attributes not followed by any item (e.g. a trailing `@link("z")`).
        self.module_attrs: list[ast.Attribute] = []
        # The index in `open_stack` of the `{` of the `quote` being parsed
        # (phase 4e): a closer inside it only matches delimiters from there.
        self.quote_base = 0
        # Name of the construct whose head is being parsed (`if`, `while`,
        # `match`, `for`), for the struct-literal-in-head hint; "" elsewhere.
        self.head_kw = ""

    # ------------------------------------------------------------------
    # Token helpers

    def cur(self) -> Token:
        return self.tokens[self.pos]

    def peek(self, k: int) -> Token:
        j = self.pos + k
        if j >= len(self.tokens):
            j = len(self.tokens) - 1
        return self.tokens[j]

    def at(self, text: str) -> bool:
        return tok_is(self.tokens[self.pos], text)

    def at_eof(self) -> bool:
        return self.tokens[self.pos].kind == "eof"

    def at_newline(self) -> bool:
        """True if the current token starts a line and newlines are significant here."""
        return self.nl_sensitive and self.tokens[self.pos].nl_before

    def advance(self) -> Token:
        t = self.tokens[self.pos]
        if t.kind != "eof":
            if len(self.deferred_at) > 0:
                errs = self.deferred_at.get(self.pos)
                if errs is not None:
                    self.report_deferred(errs)
            self.pos += 1
            self.prev_end = t.span.end
        if t.kind == "punct":
            if t.text == "(" or t.text == "[" or t.text == "{":
                self.open_stack.append(t)
            elif t.text == ")" or t.text == "]" or t.text == "}":
                want = opener_of(t.text)
                k = len(self.open_stack) - 1
                while k >= 0 and self.open_stack[k].text != want:
                    k -= 1
                if k >= 0:
                    del self.open_stack[k:]
        return t

    def accept(self, text: str) -> Token | None:
        if self.at(text):
            return self.advance()
        return None

    # ------------------------------------------------------------------
    # Raw brace groups (spec 6.4; phase 4f, decisions D-180, D-181)

    def report_deferred(self, errs: list[LexError]) -> None:
        """The lexical errors of a token inside a raw group, now read as
        code: reported, or kept by the silent parse that reads it."""
        if self.lex_sink is not None:
            for le in errs:
                self.lex_sink.append(le)
            return
        for le in errs:
            self.diags.error(le.code, le.message, le.span, label=le.label)

    def at_group(self) -> bool:
        """The current token is the ``{`` of a raw group."""
        return self.pos in self.group_tok

    def after_group(self) -> Token:
        """The token after the current raw group's ``}``."""
        end = self.group_end[self.pos]
        if end < 0 or end + 1 >= len(self.tokens):
            return self.tokens[len(self.tokens) - 1]
        return self.tokens[end + 1]

    def whole_arg_group(self) -> bool:
        """At a raw group that is a whole call argument (``,`` or ``)``
        follows): ``f({ a } + 1)`` is an ordinary block expression."""
        if not self.at_group():
            return False
        n = self.after_group()
        return n.kind == "eof" or tok_is(n, ",") or tok_is(n, ")")

    def silent_begin(self) -> tuple:
        """Start a silent parse: diagnostics go to a scratch sink, deferred
        lexical errors to a list (both returned by ``silent_end``)."""
        saved = (self.pos, self.prev_end, list(self.open_stack), self.diags, self.lex_sink, self.nl_sensitive,
                 self.head_kw, self.eof_reported, self.quote_base)
        scratch = Diagnostics()
        scratch.limit_suspended = 1
        self.diags = scratch
        self.lex_sink = []
        self.eof_reported = False
        return saved

    def silent_end(self, saved: tuple) -> list:
        """End a silent parse: the state is restored and its diagnostics
        returned (``LexError`` s, then ``Diagnostic`` s)."""
        out: list = []
        sink = self.lex_sink
        assert sink is not None
        for le in sink:
            out.append(le)
        for d in self.diags.items:
            out.append(d)
        (self.pos, self.prev_end, self.open_stack, self.diags, self.lex_sink, self.nl_sensitive, self.head_kw,
         self.eof_reported, self.quote_base) = saved
        return out

    def skip_group(self, i: int) -> None:
        """Move past the raw group whose ``{`` is at ``i``."""
        end = self.group_end[i]
        if end < 0:
            self.pos = len(self.tokens) - 1
            self.prev_end = self.tokens[self.pos].span.start
            return
        self.pos = end + 1
        self.prev_end = self.tokens[end].span.end

    def make_raw_group(self, i: int, block: ast.Block | None, errors: list) -> ast.RawGroup:
        g = self.group_tok[i]
        raw = ast.RawGroup(span=g.span, tokens=tok_list(g), open_tok=g.open_tok, close_tok=g.close_tok,
                           block=block, errors=errors)
        self.raw_groups.append(raw)
        return raw

    def take_raw_group(self) -> ast.RawGroup:
        """The raw group at the current ``{``, with its silent parse as an
        ordinary block (sema's reading for any parameter that is no
        ``comptime Tokens`` / ``comptime Ast(K)``)."""
        i = self.pos
        saved = self.silent_begin()
        block: ast.Block | None = None
        try:
            block = self.parse_block()
        except ParseError:
            block = None
        errs = self.silent_end(saved)
        if has_syntax_error(errs):
            block = None
        raw = self.make_raw_group(i, block, errs)
        self.skip_group(i)
        return raw

    def report_struct_fallbacks(self, module: ast.Module) -> None:
        """The file has syntax errors, so sema -- which reports the errors
        of a paren-less group no macro takes (D-181) -- does not run:
        report those of each ``P { .. }`` whose ``P`` this file declares as
        a ``const`` (a struct literal's, as before macros; D-190)."""
        consts: set[str] = set()
        for it in module.items:
            if isinstance(it, ast.ConstDecl):
                consts.add(it.name)
        for call in self.parenless:
            callee = call.callee
            if isinstance(callee, ast.Name) and callee.ident in consts and len(call.args) == 1:
                raw = call.args[0]
                if isinstance(raw, ast.RawGroup) and not raw.read:
                    raw.read = True
                    report_saved(self.diags, raw.struct_errors)

    def report_saved_lex(self, errs: list) -> None:
        """The deferred lexical errors a silent parse that succeeded kept
        (it had no syntax error): reported now, as by a parse for real."""
        lex_errs: list[LexError] = []
        for d in errs:
            if isinstance(d, LexError):
                lex_errs.append(d)
        if len(lex_errs) > 0:
            self.report_deferred(lex_errs)

    def parse_group_after(self, e: ast.Expr) -> ast.Expr:
        """A same-line raw group after a name, path or call (D-181): a
        struct literal when it has the D-039 shape and parses as one
        (``StructLit.raw`` set), else the call ``e({ ... })`` -- a trailing
        group after a call's arguments, a paren-less call after a name."""
        i = self.pos
        struct_errs: list = []
        if self.struct_lit_ahead():
            saved = self.silent_begin()
            node: ast.StructLit | None = None
            try:
                node = self.parse_struct_lit(e)
            except ParseError:
                node = None
            errs = self.silent_end(saved)
            if node is not None and not has_syntax_error(errs):
                node.raw = self.make_raw_group(i, None, errs)
                self.skip_group(i)
                return node
            struct_errs = errs
        if len(struct_errs) > 0:
            # Only a macro takes it (its block reading reports these, D-181).
            raw = self.make_raw_group(i, None, [])
            self.skip_group(i)
        else:
            raw = self.take_raw_group()
        raw.struct_errors = struct_errs
        span = Span(self.src, e.span.start, raw.span.end)
        if isinstance(e, ast.Call):
            args: list[ast.Expr] = []
            for a in e.args:
                args.append(a)
            args.append(raw)
            return ast.Call(span=span, callee=e.callee, args=args, trailing_group=True)
        return ast.Call(span=span, callee=e, args=[raw], trailing_group=True, paren_less=True)

    def flat_raw_group(self, i: int) -> tuple[ast.RawGroup, int]:
        """The ordinary tokens from the ``{`` at ``i`` to its ``}`` as a
        raw group (a paren-less ``name { .. }``, D-190), with a nested raw
        group as its ``group`` token, and the index of that ``}`` (-1: the
        file ends first).  Escaped braces never count (D-037)."""
        open_tok = self.tokens[i]
        inner: list[Token] = []
        depth = 1
        j = i + 1
        close = -1
        n = len(self.tokens)
        while j < n:
            t = self.tokens[j]
            if t.kind == "eof":
                break
            g = self.group_tok.get(j)
            if g is not None:
                inner.append(g)
                end = self.group_end[j]
                if end < 0:
                    break
                j = end + 1
                continue
            if tok_is(t, "{"):
                depth += 1
            elif tok_is(t, "}"):
                depth -= 1
                if depth == 0:
                    close = j
                    break
            inner.append(t)
            j += 1
        close_tok: Token | None = None
        end_off = self.tokens[n - 1].span.start
        if close >= 0:
            close_tok = self.tokens[close]
            end_off = close_tok.span.end
        raw = ast.RawGroup(span=Span(self.src, open_tok.span.start, end_off), tokens=inner, open_tok=open_tok,
                           close_tok=close_tok)
        self.raw_groups.append(raw)
        return raw, close

    def parse_parenless(self, e: ast.Expr) -> ast.Expr:
        """``name { .. }`` / ``a.b { .. }`` with the struct-literal shape
        (D-039) on one line, ordinary tokens (D-190): a struct literal when
        it parses as one -- ``raw`` set, so sema can still take it as a
        macro's argument (``packet { protocol: VarInt, .. }``) -- else the
        paren-less call ``e({ .. })``, the struct literal's errors kept for
        when no macro takes the group (D-181)."""
        i = self.pos
        raw, close = self.flat_raw_group(i)
        saved = self.silent_begin()
        node: ast.StructLit | None = None
        try:
            node = self.parse_struct_lit(e)
        except ParseError:
            node = None
        after = (self.pos, self.prev_end)
        errs = self.silent_end(saved)
        if node is not None and not has_syntax_error(errs):
            self.pos, self.prev_end = after
            node.raw = raw
            self.report_saved_lex(errs)
            return node
        # No struct-literal body: the paren-less call, whose group is code
        # only for a macro (else these errors are reported, D-181).
        raw.struct_errors = errs
        if close < 0:
            self.pos = len(self.tokens) - 1
            self.prev_end = self.tokens[self.pos].span.start
        else:
            self.pos = close + 1
            self.prev_end = self.tokens[close].span.end
        span = Span(self.src, e.span.start, raw.span.end)
        call = ast.Call(span=span, callee=e, args=[raw], trailing_group=True, paren_less=True)
        if self.lex_sink is None:
            self.parenless.append(call)
        return call

    def span_from(self, start: int) -> Span:
        end = self.prev_end
        if end < start:
            end = start
        return Span(self.src, start, end)

    def start_offset(self) -> int:
        return self.tokens[self.pos].span.start

    # ------------------------------------------------------------------
    # Errors

    def report(self, code: str, message: str, span: Span, label: str = "") -> None:
        """Report without aborting the current construct."""
        self.diags.error(code, message, span, label=label)

    def fail(self, message: str, code: str = "S001", span: Span | None = None, label: str = "",
             help: str | None = None) -> None:
        """Report a syntax error at the current token (or ``span``) and raise ParseError."""
        if span is None:
            t = self.cur()
            if t.kind == "eof":
                self.fail_eof(message)
            span = t.span
        key = (code, message, span.start, span.end)
        if key != self.last_fail or span.file is not self.last_fail_file:
            self.last_fail = key
            self.last_fail_file = span.file
            self.diags.error(code, message, span, label=label, help=help)
        raise ParseError()

    def fail_expected(self, what: str) -> None:
        self.fail(f"expected {what}, found {describe(self.cur())}")

    def fail_eof(self, context: str) -> None:
        """Unexpected end of file: S005 at the innermost unclosed delimiter (D-042)."""
        if not self.eof_reported:
            self.eof_reported = True
            eof = self.cur()
            notes = []
            if context != "":
                notes.append(context)
            if self.open_stack:
                o = self.open_stack[len(self.open_stack) - 1]
                self.diags.error(
                    "S005",
                    f"unclosed delimiter `{o.text}`",
                    o.span,
                    label="this delimiter is never closed",
                    secondary=[Label(eof.span, "end of file reached here")],
                    notes=notes,
                )
            else:
                self.diags.error("S005", "unexpected end of file", eof.span, notes=notes)
        raise ParseError()

    def expect(self, text: str) -> Token:
        if self.at(text):
            return self.advance()
        self.fail_expected(f"`{text}`")
        raise ParseError()  # not reached

    def expect_close(self, text: str, what: str = "") -> Token:
        if self.at(text):
            return self.advance()
        if what == "":
            what = f"`{text}`"
        self.fail_expected(what)
        raise ParseError()  # not reached

    def expect_ident(self, what: str = "identifier") -> Token:
        t = self.cur()
        if t.kind == "ident":
            return self.advance()
        self.fail_expected(what)
        raise ParseError()  # not reached

    def at_item_start(self) -> bool:
        t = self.cur()
        if t.kind == "builtin":
            return True
        if t.kind == "kw" and t.text in ITEM_KEYWORDS:
            return True
        if t.kind == "ident" and t.text == "test" and self.peek(1).kind == "str":
            return True
        return False

    def recover(self, start_pos: int, mark: int, mode: str) -> None:
        """Skip tokens after a ParseError.

        ``mode``: ``"item"`` (stop before the next item keyword at a line
        start), ``"stmt"`` (stop at a line start or before the enclosing
        ``}``), ``"member"`` / ``"arm"`` (as stmt, and also after a ``,``).
        Delimiters opened by the failed construct (``open_stack[mark:]``) are
        skipped as balanced groups.
        """
        self.nl_sensitive = True
        local: list[str] = []
        k = mark
        while k < len(self.open_stack):
            local.append(self.open_stack[k].text)
            k += 1
        while True:
            t = self.cur()
            if t.kind == "eof":
                break
            progressed = self.pos > start_pos
            if not local and progressed and t.nl_before:
                if mode != "item" or self.at_item_start():
                    break
            if mode == "item" and progressed and t.nl_before and t.span.col == 1 and self.at_item_start():
                # An item keyword in column 1 ends recovery even if the failed
                # item left a delimiter open (`fn b( {}`).
                break
            is_punct = t.kind == "punct"
            if is_punct and (t.text == "(" or t.text == "[" or t.text == "{"):
                local.append(t.text)
            elif is_punct and (t.text == ")" or t.text == "]" or t.text == "}"):
                want = opener_of(t.text)
                j = len(local) - 1
                while j >= 0 and local[j] != want:
                    j -= 1
                if j >= 0:
                    del local[j:]
                elif t.text == "}" and mode != "item":
                    # Closes the enclosing block / body: stop before it.
                    break
            self.advance()
            if (mode == "arm" or mode == "member") and is_punct and t.text == "," and not local:
                break
        del self.open_stack[mark:]

    # ------------------------------------------------------------------
    # Module and items

    def parse_module(self) -> ast.Module:
        items: list[ast.Item] = []
        item_groups: list[list[ast.RawGroup]] = []
        package: list[str] | None = None
        package_span: Span | None = None
        package_segs: list[Span] = []
        if self.at("package"):
            start_pos = self.pos
            mark = len(self.open_stack)
            try:
                package, package_span, package_segs = self.parse_package_decl()
            except ParseError:
                self.recover(start_pos, mark, "item")
        while not self.at_eof():
            start_pos = self.pos
            mark = len(self.open_stack)
            before = len(self.raw_groups)
            try:
                item = self.parse_item()
                if item is not None:
                    items.append(item)
                    item_groups.append(self.raw_groups[before:])
            except ParseError:
                self.recover(start_pos, mark, "item")
        return ast.Module(
            span=Span(self.src, 0, len(self.src.text)),
            path=self.src.path,
            items=items,
            attrs=self.module_attrs,
            package=package,
            package_span=package_span,
            package_seg_spans=package_segs,
            item_groups=item_groups,
        )

    def misplaced_package(self, message: str) -> None:
        """S008 for a ``package`` line that is not the plain first item
        (D-102); the line is skipped, so its tokens report nothing else."""
        self.diags.error("S008", message, self.cur().span)
        self.parse_package_decl()

    def parse_package_decl(self) -> tuple[list[str], Span, list[Span]]:
        """``package a.b`` (spec 7.6): only as the first item of a file
        (decisions D-102)."""
        start = self.expect("package").span.start
        path: list[str] = []
        segs: list[Span] = []
        t = self.expect_ident("package name")
        path.append(t.text)
        segs.append(t.span)
        while self.at(".") and not self.cur().nl_before:
            self.advance()
            t = self.expect_ident("package name")
            path.append(t.text)
            segs.append(t.span)
        return path, self.span_from(start), segs

    def parse_visibility(self) -> tuple[bool, bool]:
        """``pub`` -> (True, False); ``pub(package)`` -> (False, True)
        (spec 7.6; decisions D-104); nothing -> (False, False)."""
        if not self.at("pub"):
            return False, False
        self.advance()
        if not self.at("("):
            return True, False
        self.advance()
        if not self.at("package"):
            self.fail_expected("`package` in `pub(...)` (the only restricted visibility is `pub(package)`)")
        self.advance()
        self.expect_close(")")
        return False, True

    def parse_attributes(self) -> list[ast.Attribute]:
        attrs: list[ast.Attribute] = []
        while self.cur().kind == "builtin":
            attrs.append(self.parse_attribute())
        return attrs

    def parse_attribute(self) -> ast.Attribute:
        t = self.advance()
        args: list[ast.Expr] = []
        kwargs: list[tuple[str, ast.Expr]] = []
        if self.at("("):
            self.parse_builtin_args(args, kwargs)
        return ast.Attribute(span=self.span_from(t.span.start), name=str(t.value), args=args, kwargs=kwargs)

    def parse_builtin_args(self, args: list[ast.Expr], kwargs: list[tuple[str, ast.Expr]]) -> None:
        """``( [arg {, arg} [,]] )`` where ``arg`` is ``expr`` or ``name = expr``."""
        self.expect("(")
        saved = self.nl_sensitive
        self.nl_sensitive = False
        while not self.at(")"):
            t = self.cur()
            if t.kind == "ident" and tok_is(self.peek(1), "="):
                self.advance()
                self.advance()
                kwargs.append((t.text, self.parse_expr(0, False)))
            else:
                if kwargs:
                    self.fail("positional argument after keyword argument")
                args.append(self.parse_expr(0, False))
            if not self.accept(","):
                break
        self.expect_close(")", "`,` or `)`")
        self.nl_sensitive = saved

    def parse_item(self) -> ast.Item | None:
        first = self.cur()
        start = first.span.start
        doc = first.doc
        attrs = self.parse_attributes()
        if self.at_eof():
            if attrs:
                # Module-level directives with no item after them (D-041).
                for a in attrs:
                    self.module_attrs.append(a)
                return None
            return None
        if self.at("package") and not attrs:
            self.misplaced_package("the `package` declaration must be the first item of the file")
            return None
        pub_tok = self.cur()
        is_pub, pub_package = self.parse_visibility()
        t = self.cur()
        if self.at("package"):
            self.misplaced_package("a `package` declaration takes no attributes or visibility")
            return None
        item = self.parse_visible_item(start, is_pub, attrs, doc)
        if item is not None:
            item.pub_package = pub_package
            return item
        if t.kind == "ident" and t.text == "test" and self.peek(1).kind == "str":
            return self.parse_test_decl(start, pub_tok, is_pub, pub_package, attrs, doc)
        if self.at("comptime") and tok_is(self.peek(1), "{"):
            self.advance()
            body = self.parse_block(False, True, -1)
            return ast.ComptimeItem(span=self.span_from(start), is_pub=is_pub, attrs=attrs, doc=doc, body=body)
        if t.kind == "ident":
            expr = self.parse_expr(0, False)
            if not isinstance(expr, ast.Call) and not (isinstance(expr, ast.StructLit) and expr.raw is not None):
                self.fail(
                    "expected an item; only macro calls may appear as expressions at module level",
                    "S008",
                    expr.span,
                )
            if is_pub or pub_package:
                # The items a macro generates carry their own visibility
                # (phase 4f, decisions D-183).
                self.report("S008", "`pub` cannot be applied to a module-level macro call", pub_tok.span,
                            label="the generated items carry their own visibility")
            return ast.MacroItem(span=self.span_from(start), is_pub=is_pub, attrs=attrs, doc=doc, expr=expr)
        if t.kind == "kw" and t.text in STATEMENT_KEYWORDS:
            self.fail(f"`{t.text}` is not allowed at module level; expected an item", "S008")
        self.fail_expected("an item (`fn`, `const`, `import`, `extern`, `test`, `comptime`)")
        return None  # not reached

    def parse_test_decl(self, start: int, pub_tok: Token, is_pub: bool, pub_package: bool,
                        attrs: list[ast.Attribute], doc: str | None) -> ast.TestDecl:
        """``test "name" { ... }`` (phase 5a, spec 7.5; decisions D-037,
        D-210): a module-level item only.  It takes no visibility and no
        attributes, and its name is one single-line string literal (escapes
        allowed, not the ``\\\\`` raw form), non-empty, without control
        characters; each violation is S008 and the test is still parsed."""
        if is_pub or pub_package:
            vis = "pub(package)" if pub_package else "pub"
            self.report("S008", f"a `test` block cannot be `{vis}`", self.span_from(pub_tok.span.start),
                        label="tests are never visible outside their module")
        for a in attrs:
            self.report("S008", f"a `test` block takes no attributes (`@{a.name}`)", a.span,
                        label="not allowed on a test")
        self.advance()  # `test`
        name_tok = self.advance()
        data = bytes_value(name_tok.value)
        name = bytes_to_str(name_tok.value)
        if name_tok.is_raw:
            self.report("S008", "a test name must be a single-line string literal, not a `\\\\` raw string",
                        name_tok.span, label="raw string")
        elif len(data) == 0 and name_tok.span.end - name_tok.span.start <= 2:
            # Only a literal written `""`: one whose escapes were all
            # rejected (S003, e.g. `"\xff"`) is not reported again.
            self.report("S008", "a test name must not be empty", name_tok.span, label="empty name")
        else:
            for b in data:
                if b < 0x20 or b == 0x7f:
                    self.report("S008", "a test name must not contain control characters (`\\n`, `\\t`, ...)",
                                name_tok.span, label="control character in the name")
                    break
        params: list[ast.Param] = []
        if self.at("("):
            # `test "x" (env: Env, alloc: Allocator) { ... }` (phase 5f,
            # D-262): which forms are allowed is sema's T037.
            params, _variadic = self.parse_params(False)
        body = self.parse_block()
        return ast.TestDecl(
            span=self.span_from(start), is_pub=False, attrs=[], doc=doc,
            name=name, body=body, name_span=name_tok.span, params=params,
        )

    def parse_visible_item(self, start: int, is_pub: bool, attrs: list[ast.Attribute],
                           doc: str | None) -> ast.Item | None:
        """The items that take a visibility: fn, const, import, extern block
        (None if the current token starts none of them)."""
        if self.at("fn") or (self.at("unsafe") and tok_is(self.peek(1), "fn")):
            return self.parse_fn_decl(start, is_pub, attrs, doc, False, None)
        if self.at("const"):
            return self.parse_const_decl(start, is_pub, attrs, doc)
        if self.at("import"):
            return self.parse_import(start, is_pub, attrs, doc)
        if self.at("extern"):
            if self.peek(1).kind == "str" and tok_is(self.peek(2), "fn"):
                return self.parse_c_fn(start, is_pub, attrs, doc)
            return self.parse_extern_block(start, is_pub, attrs, doc)
        return None

    def parse_c_fn(self, start: int, is_pub: bool, attrs: list[ast.Attribute], doc: str | None) -> ast.FnDecl:
        """``extern "c" fn name(params) R { body }`` (phase 6a, decisions
        D-333): a Charmi function C can call, whose address is an `extern
        "c" fn(..) R` value.  ``abi`` is set, ``is_extern`` is not."""
        self.expect("extern")
        abi = bytes_to_str(self.advance().value)
        fn = self.parse_fn_decl(start, is_pub, attrs, doc, False, None)
        fn.abi = abi
        return fn

    def parse_fn_decl(
        self,
        start: int,
        is_pub: bool,
        attrs: list[ast.Attribute],
        doc: str | None,
        in_extern: bool,
        abi: str | None,
    ) -> ast.FnDecl:
        is_unsafe = False
        unsafe_span: Span | None = None
        if self.at("unsafe"):
            unsafe_span = self.advance().span
            is_unsafe = True
        self.expect("fn")
        name_tok = self.expect_ident("function name")
        params, variadic = self.parse_params(in_extern)
        ret: ast.Expr | None = None
        body: ast.Block | None = None
        if in_extern:
            if self.extern_ret_follows():
                ret = self.parse_type()
        else:
            if not self.at("{"):
                ret = self.parse_type()
            if not self.at("{") and has_attr(attrs, "intrinsic"):
                body = None  # `@intrinsic("...")`: the compiler implements it (std only, D-173)
            elif not self.at("{"):
                # Only an interface's method signatures (spec 3.5) and extern
                # fns are declared without a body (phase 4g, decisions D-191).
                self.fail(f"`{name_tok.text}` has no body: expected `{{`, found {describe(self.cur())}",
                          "S001", name_tok.span, label="no body",
                          help="every function needs a body; a signature without one is only allowed for an "
                               "`interface` method or inside `extern \"c\" { ... }` (spec 3.5, 7.2)")
            else:
                body = self.parse_block()
        return ast.FnDecl(
            span=self.span_from(start),
            is_pub=is_pub,
            attrs=attrs,
            doc=doc,
            name=name_tok.text,
            name_span=name_tok.span,
            params=params,
            ret=ret,
            body=body,
            is_unsafe=is_unsafe,
            is_extern=in_extern,
            is_variadic=variadic,
            abi=abi,
            unsafe_span=unsafe_span,
        )

    def extern_ret_follows(self) -> bool:
        """An extern fn has a return type iff a type starts on the same line."""
        t = self.cur()
        if not can_start_expr(t):
            return False
        if t.nl_before:
            return False
        if tok_is(t, "fn") and self.peek(1).kind == "ident":
            return False
        return True

    def parse_params(self, allow_variadic: bool) -> tuple[list[ast.Param], bool]:
        self.expect("(")
        saved = self.nl_sensitive
        self.nl_sensitive = False
        params: list[ast.Param] = []
        variadic = False
        while not self.at(")"):
            if self.at("..."):
                t = self.advance()
                if not allow_variadic:
                    self.report("S001", "variadic `...` parameters are only allowed in extern functions", t.span)
                variadic = True
                self.accept(",")
                if not self.at(")"):
                    self.fail_expected("`)` after `...`")
                break
            params.append(self.parse_param())
            if not self.accept(","):
                break
        self.expect_close(")", "`,` or `)`")
        self.nl_sensitive = saved
        return params, variadic

    def parse_param(self) -> ast.Param:
        start = self.start_offset()
        is_comptime = False
        if self.accept("comptime"):
            is_comptime = True
        name_tok = self.expect_ident("parameter name")
        self.expect(":")
        rest = False
        if self.at(".."):
            # `comptime args: ..Ast(.Expr)`: a macro's variadic parameter
            # (spec 6.4; phase 5.1c, decisions D-292).
            self.advance()
            rest = True
        ty = self.parse_type()
        return ast.Param(
            span=self.span_from(start),
            name=name_tok.text,
            name_span=name_tok.span,
            ty=ty,
            is_comptime=is_comptime,
            rest=rest,
        )

    def parse_type(self) -> ast.Expr:
        """A type expression: any expression, without struct literals."""
        return self.parse_expr(0, True)

    def parse_const_decl(self, start: int, is_pub: bool, attrs: list[ast.Attribute], doc: str | None) -> ast.ConstDecl:
        self.expect("const")
        name_tok = self.expect_ident("constant name")
        ty: ast.Expr | None = None
        if self.accept(":"):
            ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr(0, False)
        if isinstance(value, (ast.StructType, ast.EnumType, ast.UnionType)):
            # `@satisfies(I) const S = struct { .. }`: the attribute belongs
            # to the type expression (spec 3.5; phase 5.1c, decisions D-294),
            # and so do `@repr(..)` and `@not_send` (D-041; phase 6a, D-330).
            kept: list[ast.Attribute] = []
            moved: list[ast.Attribute] = []
            for a in attrs:
                if a.name in ("satisfies", "repr", "not_send", "send", "sync"):
                    moved.append(a)
                else:
                    kept.append(a)
            if len(moved) > 0:
                attrs = kept
                value.attrs = moved + value.attrs
        return ast.ConstDecl(
            span=self.span_from(start),
            is_pub=is_pub,
            attrs=attrs,
            doc=doc,
            name=name_tok.text,
            name_span=name_tok.span,
            ty=ty,
            value=value,
        )

    def parse_import(self, start: int, is_pub: bool, attrs: list[ast.Attribute], doc: str | None) -> ast.ImportDecl:
        self.expect("import")
        path: list[str] = []
        relative = False
        if self.at(".") and tok_is(self.peek(1), "/"):
            self.advance()
            self.advance()
            relative = True
        elif self.at("..") and tok_is(self.peek(1), "/"):
            relative = True
        if relative:
            while self.at("..") and tok_is(self.peek(1), "/"):
                self.advance()
                self.advance()
                path.append("..")
            path.append(self.expect_ident("module name").text)
            while self.accept("/"):
                path.append(self.expect_ident("module name").text)
        seg_spans: list[Span] = []
        star = False
        if not relative:
            t = self.expect_ident("module path")
            path.append(t.text)
            seg_spans.append(t.span)
            while self.accept("."):
                if self.at("*"):
                    self.advance()
                    star = True
                    break
                t = self.expect_ident("module name, item name or `*`")
                path.append(t.text)
                seg_spans.append(t.span)
        alias: str | None = None
        alias_span: Span | None = None
        if self.at("as"):
            as_tok = self.advance()
            if star:
                self.fail("an on-demand import (`.*`) cannot have an alias", "S001", as_tok.span)
            a = self.expect_ident("import alias")
            alias = a.text
            alias_span = a.span
        return ast.ImportDecl(
            span=self.span_from(start), is_pub=is_pub, attrs=attrs, doc=doc,
            path=path, relative=relative, alias=alias, star=star, seg_spans=seg_spans,
            alias_span=alias_span,
        )

    def parse_extern_block(
        self, start: int, is_pub: bool, attrs: list[ast.Attribute], doc: str | None
    ) -> ast.ExternBlock:
        self.expect("extern")
        abi_tok = self.cur()
        if abi_tok.kind != "str":
            self.fail_expected('an ABI string such as `"c"`')
        self.advance()
        abi = bytes_to_str(abi_tok.value)
        self.expect("{")
        saved = self.nl_sensitive
        self.nl_sensitive = True
        fns: list[ast.FnDecl] = []
        while not self.at("}") and not self.at_eof():
            start_pos = self.pos
            mark = len(self.open_stack)
            try:
                first = self.cur()
                fstart = first.span.start
                fdoc = first.doc
                fattrs = self.parse_attributes()
                fpub, fpkg = self.parse_visibility()
                if not self.at("fn"):
                    self.fail_expected("`fn` declaration in extern block")
                efn = self.parse_fn_decl(fstart, fpub, fattrs, fdoc, True, abi)
                efn.pub_package = fpkg
                fns.append(efn)
            except ParseError:
                self.recover(start_pos, mark, "stmt")
        self.expect_close("}")
        self.nl_sensitive = saved
        return ast.ExternBlock(span=self.span_from(start), is_pub=is_pub, attrs=attrs, doc=doc, abi=abi, fns=fns)

    # ------------------------------------------------------------------
    # Blocks and statements

    def parse_block(self, is_unsafe: bool = False, is_comptime: bool = False, start: int = -1) -> ast.Block:
        open_tok = self.expect("{")
        if start < 0:
            start = open_tok.span.start
        saved = self.nl_sensitive
        self.nl_sensitive = True
        saved_head = self.head_kw
        self.head_kw = ""
        stmts: list[ast.Stmt] = []
        while not self.at("}") and not self.at_eof():
            start_pos = self.pos
            mark = len(self.open_stack)
            try:
                stmt = self.parse_stmt()
                if stmt is not None:
                    stmts.append(stmt)
            except ParseError:
                self.recover(start_pos, mark, "stmt")
        close = self.expect_close("}")
        self.nl_sensitive = saved
        self.head_kw = saved_head
        tail: ast.Expr | None = None
        if stmts:
            last = stmts[len(stmts) - 1]
            if isinstance(last, ast.ExprStmt):
                stmts.pop()
                tail = last.expr
        return ast.Block(
            span=self.span_from(start),
            stmts=stmts,
            tail=tail,
            end_span=close.span,
            is_unsafe=is_unsafe,
            is_comptime=is_comptime,
        )

    def parse_stmt(self) -> ast.Stmt | None:
        t = self.cur()
        start = t.span.start
        if self.at(";"):
            self.advance()
            self.report("S001", "unexpected `;` (Charmi does not use semicolons)", t.span)
            return None
        if self.at("let"):
            return self.parse_let()
        if self.at("var"):
            return self.parse_var()
        if self.at("const"):
            decl = self.parse_const_decl(start, False, [], t.doc)
            return ast.ConstStmt(span=decl.span, decl=decl)
        if self.at("defer"):
            self.advance()
            if not self.at("{"):
                self.fail_expected("`{` after `defer`")
            body = self.parse_block()
            return ast.Defer(span=self.span_from(start), body=body)
        if self.at("errdefer"):
            # `errdefer <call>` (phase 5.1, decisions D-290): one expression;
            # sema checks that it is a call (T038).
            self.advance()
            call = self.parse_expr(0, False)
            return ast.ErrDefer(span=self.span_from(start), call=call)
        c_fn_type = (self.at("extern") and self.peek(1).kind == "str" and tok_is(self.peek(2), "fn")
                     and tok_is(self.peek(3), "("))
        if self.at("pub") or self.at("import") or (self.at("extern") and not c_fn_type) or self.at("package"):
            self.fail(f"`{t.text}` is only allowed at module level", "S008")
        if self.at("fn") and self.peek(1).kind == "ident":
            self.fail("nested function declarations are not supported; use a closure or a module-level fn", "S008")
        if self.at("unsafe") and tok_is(self.peek(1), "fn"):
            self.fail("nested function declarations are not supported", "S008")
        if t.kind == "ident" and t.text == "test" and self.peek(1).kind == "str":
            self.fail("`test` blocks are only allowed at module level", "S008")
        expr = self.parse_expr(0, False)
        op = self.cur()
        if op.kind == "punct" and op.text in ASSIGN_OPS:
            self.advance()
            value = self.parse_expr(0, False)
            return ast.Assign(span=self.span_from(start), target=expr, op=op.text, value=value,
                              op_span=op.span)
        return ast.ExprStmt(span=expr.span, expr=expr)

    def parse_let(self) -> ast.Let:
        start = self.advance().span.start
        pattern = self.parse_pattern()
        ty: ast.Expr | None = None
        if self.accept(":"):
            ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr(0, False)
        return ast.Let(span=self.span_from(start), pattern=pattern, ty=ty, value=value)

    def parse_var(self) -> ast.Var:
        start = self.advance().span.start
        name_tok = self.expect_ident("variable name")
        ty: ast.Expr | None = None
        if self.accept(":"):
            ty = self.parse_type()
        self.expect("=")
        value = self.parse_expr(0, False)
        return ast.Var(span=self.span_from(start), name=name_tok.text, name_span=name_tok.span, ty=ty, value=value)

    # ------------------------------------------------------------------
    # Expressions

    def parse_expr(self, min_bp: int, no_struct: bool) -> ast.Expr:
        """Pratt loop.  ``no_struct`` forbids ``T { ... }`` struct literals
        outside parentheses (if/while/match/for heads, return types)."""
        lhs = self.parse_unary(no_struct)
        nonassoc_level = -1
        # One error per chain: `a < b < c < d` is one mistake (D-042).
        chain_reported = False
        while True:
            t = self.cur()
            if tok_is(t, "as"):
                if CAST_BP < min_bp:
                    break
                self.advance()
                ty = self.parse_unary(no_struct)
                lhs = ast.Cast(span=self.span_from(lhs.span.start), expr=lhs, ty=ty)
                nonassoc_level = -1
                continue
            op = ""
            if t.kind == "punct" and t.text in BINARY_BP:
                op = t.text
            elif t.kind == "kw" and (t.text == "and" or t.text == "or"):
                op = t.text
            if op == "":
                break
            if t.nl_before and self.nl_sensitive and op in NEWLINE_BREAKING_OPS:
                break
            # C-style `&&` / `||` (two adjacent tokens, D-037): report once
            # and continue as `and` / `or` so the rest parses normally.
            c_style = ""
            if op == "&" or op == "|":
                n = self.peek(1)
                if tok_is(n, op) and n.span.start == t.span.end:
                    c_style = op + op
                    if op == "&":
                        op = "and"
                    else:
                        op = "or"
            bp = BINARY_BP[op]
            if bp < min_bp:
                break
            self.advance()
            if c_style != "":
                second = self.advance()
                self.report("S001", f"`{c_style}` is not a Charmi operator; use `{op}`",
                            Span(t.span.file, t.span.start, second.span.end), label=f"write `{op}`")
            if bp == nonassoc_level and not chain_reported:
                chain_reported = True
                if bp == COMPARE_BP:
                    self.report(
                        "S007",
                        "comparison operators cannot be chained",
                        t.span,
                        label="second comparison here",
                    )
                else:
                    self.report("S001", "range operator `..` cannot be chained", t.span)
            rhs_bp = bp + 1
            if op == "??":
                # Right-associative: `a ?? b ?? c` is `a ?? (b ?? c)` (spec 2).
                rhs_bp = bp
                self.check_coalesce_rhs(t)
            rhs = self.parse_expr(rhs_bp, no_struct)
            lhs = ast.Binary(span=self.span_from(lhs.span.start), op=op, lhs=lhs, rhs=rhs, op_span=t.span)
            if bp == COMPARE_BP or bp == RANGE_BP:
                nonassoc_level = bp
            else:
                nonassoc_level = -1
                chain_reported = False
        return lhs

    def check_coalesce_rhs(self, op_tok: Token) -> None:
        """After a binary ``??``: its right-hand side must follow.  ``x??``
        lexes as the operator, never as two postfix ``?`` (spec 5.1), so a
        missing operand most likely meant double propagation: S001 at the
        ``??`` with the fix (decisions D-111)."""
        t = self.cur()
        if can_start_expr(t) or t.kind == "eof":
            return
        self.diags.error(
            "S001",
            f"expected the right-hand side of `??`, found {describe(t)}",
            op_tok.span,
            label="`opt ?? alt` needs an alternative",
            help="`??` is one token, the option-default operator (spec 5.1); to apply `?` twice, "
                 "write `(x?)?` (decisions D-111)",
        )
        raise ParseError()

    def parse_unary(self, no_struct: bool) -> ast.Expr:
        t = self.cur()
        start = t.span.start
        if tok_is(t, "-") or tok_is(t, "~") or tok_is(t, "not") or tok_is(t, "try"):
            self.advance()
            operand = self.parse_unary(no_struct)
            return ast.Unary(span=self.span_from(start), op=t.text, operand=operand)
        if tok_is(t, "&"):
            self.advance()
            op = "&"
            if self.accept("mut"):
                op = "&mut"
            operand = self.parse_unary(no_struct)
            return ast.Unary(span=self.span_from(start), op=op, operand=operand)
        if tok_is(t, "*"):
            self.advance()
            if self.accept("mut"):
                pointee = self.parse_unary(no_struct)
                return ast.PtrType(span=self.span_from(start), pointee=pointee, mut=True)
            operand = self.parse_unary(no_struct)
            return ast.Unary(span=self.span_from(start), op="*", operand=operand)
        if tok_is(t, "**"):
            # `**p` / `**T` / `**mut T`: two pointer prefixes lexed as one token.
            self.advance()
            inner: ast.Expr
            if self.accept("mut"):
                pointee = self.parse_unary(no_struct)
                inner = ast.PtrType(span=self.span_from(start + 1), pointee=pointee, mut=True)
            else:
                operand = self.parse_unary(no_struct)
                inner = ast.Unary(span=self.span_from(start + 1), op="*", operand=operand)
            return ast.Unary(span=self.span_from(start), op="*", operand=inner)
        if tok_is(t, "?"):
            self.advance()
            inner_ty = self.parse_unary(no_struct)
            return ast.OptionalType(span=self.span_from(start), inner=inner_ty)
        if tok_is(t, "??"):
            # `??T`: two option prefixes lexed as one token (like `**`, D-111).
            self.advance()
            inner_ty = self.parse_unary(no_struct)
            inner_opt = ast.OptionalType(span=self.span_from(start + 1), inner=inner_ty)
            return ast.OptionalType(span=self.span_from(start), inner=inner_opt)
        if tok_is(t, "!"):
            self.advance()
            ok = self.parse_unary(no_struct)
            return ast.ErrorUnionType(span=self.span_from(start), error=None, ok=ok)
        e: ast.Expr
        if tok_is(t, "["):
            node = self.parse_bracket_prefix(no_struct)
            if not isinstance(node, ast.ArrayLit):
                return node
            e = self.parse_postfix(node, no_struct)
        else:
            e = self.parse_postfix(self.parse_primary(no_struct), no_struct)
        if self.at("!"):
            self.advance()
            ok_ty = self.parse_unary(no_struct)
            e = ast.ErrorUnionType(span=self.span_from(e.span.start), error=e, ok=ok_ty)
        return e

    def parse_bracket_prefix(self, no_struct: bool) -> ast.Expr:
        """``[N]T``, ``[]T``, ``[]mut T`` (types) or ``[a, b]`` (array literal)."""
        open_tok = self.advance()
        start = open_tok.span.start
        if self.at("]"):
            self.advance()
            nxt = self.cur()
            same_line = not (nxt.nl_before and self.nl_sensitive)
            if tok_is(nxt, "mut") and same_line:
                self.advance()
                elem = self.parse_unary(no_struct)
                return ast.SliceType(span=self.span_from(start), elem=elem, mut=True)
            if starts_type(nxt) and same_line:
                elem = self.parse_unary(no_struct)
                return ast.SliceType(span=self.span_from(start), elem=elem, mut=False)
            return ast.ArrayLit(span=self.span_from(start), elems=[])
        saved = self.nl_sensitive
        self.nl_sensitive = False
        elems: list[ast.Expr] = [self.parse_expr(0, False)]
        trailing_comma = False
        while self.accept(","):
            if self.at("]"):
                trailing_comma = True
                break
            elems.append(self.parse_expr(0, False))
        self.expect_close("]", "`,` or `]`")
        self.nl_sensitive = saved
        if len(elems) == 1 and not trailing_comma:
            nxt = self.cur()
            if starts_type(nxt) and not (nxt.nl_before and self.nl_sensitive):
                elem = self.parse_unary(no_struct)
                return ast.ArrayType(span=self.span_from(start), length=elems[0], elem=elem)
        return ast.ArrayLit(span=self.span_from(start), elems=elems)

    def parse_postfix(self, e: ast.Expr, no_struct: bool) -> ast.Expr:
        while True:
            t = self.cur()
            line_start = t.nl_before and self.nl_sensitive
            if tok_is(t, "(") and not line_start and not t.invisible:
                # The invisible parenthesis of an `Ast(K)` splice is one
                # operand, never call parentheses: `f $a` is `f` then an
                # operand, like `f x` (decisions D-174, D-179).
                args = self.parse_call_args()
                e = ast.Call(span=self.span_from(e.span.start), callee=e, args=args)
            elif tok_is(t, "[") and not line_start:
                e = self.parse_index(e)
            elif tok_is(t, "."):
                n = self.peek(1)
                if n.kind == "ident" or n.kind == "kw":
                    self.advance()
                    self.advance()
                    e = ast.Field(span=self.span_from(e.span.start), base=e, name=n.text, name_span=n.span,
                                  line_start=line_start)
                elif n.kind == "int":
                    self.advance()
                    self.advance()
                    if not all_digits(n.text):
                        self.report("S001", "tuple field index must be a plain decimal number", n.span)
                    e = ast.Field(span=self.span_from(e.span.start), base=e, name=n.text, name_span=n.span)
                elif tok_is(n, "{"):
                    break
                else:
                    self.advance()
                    self.fail_expected("field name after `.`")
            elif tok_is(t, "?"):
                self.advance()
                e = ast.Try(span=self.span_from(e.span.start), operand=e)
            elif self.at_group() and not no_struct and not line_start and isinstance(e, ast.Call):
                # A trailing raw group, or a struct literal that may be a
                # macro's argument (phase 4f, D-181).
                e = self.parse_group_after(e)
            elif (
                tok_is(t, "{")
                and not no_struct
                and not line_start
                and is_struct_lit_type(e)
                and self.struct_lit_ahead()
            ):
                if (isinstance(e, ast.Name) or isinstance(e, ast.Field)) and not self.at_group():
                    # `P { x: 1 }`, or the paren-less macro call `packet {
                    # .. }` in its shape (phase 4f, D-181, D-190).
                    e = self.parse_parenless(e)
                else:
                    e = self.parse_struct_lit(e)
            elif (
                tok_is(t, "{")
                and no_struct
                and self.head_kw != ""
                and not line_start
                and is_struct_lit_type(e)
                and self.struct_lit_in_head_ahead()
            ):
                # `if p == P { x: 1 } {`: a block cannot start with `x:` or
                # `x,`, so this is a struct literal the head rule forbids.
                # Report it with the fix, then parse it as if parenthesized.
                text = self.src.text[e.span.start:e.span.end]
                self.diags.error(
                    "S001",
                    f"struct literals are not allowed in `{self.head_kw}` heads unless parenthesized",
                    Span(self.src, e.span.start, t.span.end),
                    label="struct literal",
                    help=f"wrap it in parentheses: `({text} {{ ... }})` (spec 2; decisions D-039)",
                )
                e = self.parse_struct_lit(e)
            else:
                break
        return e

    def struct_lit_in_head_ahead(self) -> bool:
        """At ``{`` in a head: ``a:`` or ``a,`` follows, which cannot start a block."""
        a = self.peek(1)
        if a.kind != "ident":
            return False
        b = self.peek(2)
        return tok_is(b, ":") or tok_is(b, ",")

    def struct_lit_ahead(self) -> bool:
        """At ``{``: does a struct-literal body follow (``}``, ``a:``, ``a,``, ``a}``)?"""
        a = self.peek(1)
        if tok_is(a, "}"):
            return True
        if a.kind == "ident":
            b = self.peek(2)
            return tok_is(b, ":") or tok_is(b, ",") or tok_is(b, "}")
        return False

    def parse_call_args(self) -> list[ast.Expr]:
        self.expect("(")
        saved = self.nl_sensitive
        self.nl_sensitive = False
        args: list[ast.Expr] = []
        while not self.at(")"):
            if self.whole_arg_group():
                args.append(self.take_raw_group())  # `f({ ... })`: a raw group (phase 4f, D-181)
            else:
                args.append(self.parse_expr(0, False))
            if not self.accept(","):
                break
        self.expect_close(")", "`,` or `)`")
        self.nl_sensitive = saved
        return args

    def parse_index(self, base: ast.Expr) -> ast.Expr:
        self.advance()  # [
        saved = self.nl_sensitive
        self.nl_sensitive = False
        result: ast.Expr
        if self.at(".."):
            self.advance()
            hi: ast.Expr | None = None
            if not self.at("]"):
                hi = self.parse_expr(RANGE_BP + 1, False)
            self.expect_close("]")
            result = ast.SliceExpr(span=self.span_from(base.span.start), base=base, lo=None, hi=hi)
        else:
            lo = self.parse_expr(RANGE_BP + 1, False)
            if self.accept(".."):
                hi2: ast.Expr | None = None
                if not self.at("]"):
                    hi2 = self.parse_expr(RANGE_BP + 1, False)
                self.expect_close("]")
                result = ast.SliceExpr(span=self.span_from(base.span.start), base=base, lo=lo, hi=hi2)
            else:
                self.expect_close("]")
                result = ast.Index(span=self.span_from(base.span.start), base=base, index=lo)
        self.nl_sensitive = saved
        return result

    def parse_struct_lit(self, ty: ast.Expr) -> ast.StructLit:
        self.expect("{")
        saved = self.nl_sensitive
        self.nl_sensitive = True
        fields: list[ast.FieldInit] = []
        while not self.at("}"):
            name_tok = self.expect_ident("field name")
            value: ast.Expr
            if self.accept(":"):
                value = self.parse_expr(0, False)
            else:
                value = ast.Name(span=name_tok.span, ident=name_tok.text)
            fields.append(
                ast.FieldInit(
                    span=self.span_from(name_tok.span.start),
                    name=name_tok.text,
                    name_span=name_tok.span,
                    value=value,
                )
            )
            if not self.accept(","):
                break
        self.expect_close("}", "`,` or `}`")
        self.nl_sensitive = saved
        return ast.StructLit(span=self.span_from(ty.span.start), ty=ty, fields=fields)

    def parse_value_opt(self, no_struct: bool) -> ast.Expr | None:
        """Operand of `return`/`break`: only if it starts on the same line
        (D-038).  In an `if`/`while`/`match`/`for` head (``no_struct``) a
        `{` after them is the body, never their value (D-112): `while o ??
        break {` is `while (o ?? break) {`."""
        t = self.cur()
        if not can_start_expr(t) and pub_destructure_len(self.tokens, self.pos) == 0:
            # `return pub destructure linear struct { .. }` (a type
            # constructor's result, decisions D-087, D-146) is a value too.
            return None
        if t.nl_before and self.nl_sensitive:
            return None
        if no_struct and tok_is(t, "{"):
            return None
        return self.parse_expr(0, no_struct)

    def parse_primary(self, no_struct: bool) -> ast.Expr:
        t = self.cur()
        start = t.span.start
        k = t.kind
        if k == "int":
            self.advance()
            return ast.IntLit(span=t.span, value=int_value(t.value), suffix=t.suffix)
        if k == "float":
            self.advance()
            return ast.FloatLit(span=t.span, value=float_value(t.value), suffix=t.suffix, text=float_text(t))
        if k == "str":
            self.advance()
            return ast.StrLit(span=t.span, value=bytes_value(t.value), is_raw=t.is_raw)
        if k == "char":
            self.advance()
            return ast.CharLit(span=t.span, value=int_value(t.value), is_byte=t.is_byte)
        if k == "ident":
            if t.text == "inline" and tok_is(self.peek(1), "for"):
                self.advance()
                return self.parse_for(start, True)
            self.advance()
            return ast.Name(span=t.span, ident=t.text)
        if k == "builtin":
            return self.parse_builtin_expr()
        if k == "kw":
            w = t.text
            if w == "true" or w == "false":
                self.advance()
                return ast.BoolLit(span=t.span, value=(w == "true"))
            if w == "null":
                self.advance()
                return ast.NullLit(span=t.span)
            if w == "type":
                self.advance()
                return ast.Name(span=t.span, ident="type")
            if w == "if":
                return self.parse_if(start, False)
            if w == "match":
                return self.parse_match()
            if w == "while":
                self.advance()
                cond, body = self.parse_head_and_block("while")
                return ast.While(span=self.span_from(start), cond=cond, body=body)
            if w == "for":
                return self.parse_for(start, False)
            if w == "loop":
                self.advance()
                body = self.parse_block()
                return ast.Loop(span=self.span_from(start), body=body)
            if w == "break":
                self.advance()
                value = self.parse_value_opt(no_struct)
                return ast.Break(span=self.span_from(start), value=value)
            if w == "continue":
                self.advance()
                return ast.Continue(span=t.span)
            if w == "return":
                self.advance()
                nxt = self.cur()
                rvalue = self.parse_value_opt(no_struct)
                ret = ast.Return(span=self.span_from(start), value=rvalue)
                if rvalue is None and can_start_expr(nxt) and nxt.nl_before and not tok_is(nxt, "}"):
                    ret.value_on_next_line = True
                return ret
            if w == "comptime":
                return self.parse_comptime(no_struct)
            if w == "unsafe":
                self.advance()
                if not self.at("{"):
                    self.fail_expected("`{` after `unsafe`")
                return self.parse_block(True, False, start)
            if w == "fn":
                n = self.peek(1)
                if tok_is(n, "|"):
                    return self.parse_closure()
                if tok_is(n, "("):
                    return self.parse_fn_type(start, False)
                self.advance()
                self.fail_expected("`(` (function type) or `|` (closure) after `fn`")
            if w == "dyn":
                return self.parse_dyn(start, False)
            if w == "linear" and tok_is(self.peek(1), "dyn"):
                self.advance()
                return self.parse_dyn(start, True)
            if w == "struct" or w == "enum" or w == "union" or w == "linear":
                return self.parse_type_decl_expr(start, [])
            if w == "interface":
                return self.parse_interface_type(start, [])
            if pub_destructure_len(self.tokens, self.pos) > 0:
                return self.parse_type_decl_expr(start, [])
            if w == "quote":
                return self.parse_quote()
            if w == "extern":
                self.advance()
                abi_tok = self.cur()
                if abi_tok.kind != "str":
                    self.fail_expected('an ABI string such as `"c"`')
                self.advance()
                if bytes_to_str(abi_tok.value) != "c":
                    self.report("S001", 'only the `"c"` ABI is supported for function types', abi_tok.span)
                if not self.at("fn"):
                    self.fail_expected("`fn` after `extern \"c\"`")
                return self.parse_fn_type(start, True)
        if k == "punct":
            if t.text == "(":
                return self.parse_paren()
            if t.text == "{":
                return self.parse_block()
            if t.text == ".":
                return self.parse_dot_name()
        self.fail_expected("expression")
        raise ParseError()  # not reached

    def parse_dyn(self, start: int, linear: bool) -> ast.Expr:
        """``dyn_expr = "dyn" [ "&" ] ( path | "(" expr ")" ) [ "(" expr ")" ]``
        (spec 3.5; phase 4h, decisions D-200): ``ast.DynType`` without an
        argument, ``ast.DynConvert`` with one.  It is a primary, so postfix
        operators apply to the view (``dyn W(&mut f).flush()``).  The
        argument's ``(`` must be on the ``dyn`` line (D-002's call rule).
        ``dyn &I(e)``, no or several arguments and a missing interface are
        S001 with a help."""
        dyn_tok = self.advance()  # dyn
        shared = False
        amp: Token | None = None
        if self.at("&"):
            amp = self.advance()
            shared = True
            if linear:
                # Phase 5c (decisions D-235): an owning value has no shared form.
                self.diags.error("S001", "`linear dyn` has no shared form: `linear dyn &I` is not a type",
                                 Span(self.src, start, amp.span.end), label="`&` after `linear dyn`",
                                 help="a `linear dyn I` owns its box; borrow it instead -- `&ld`, or the view "
                                      "`dyn &I(&ld)` -- or write `dyn &I` for a shared view (decisions D-235)")
                raise ParseError()
        t = self.cur()
        iface: ast.Expr
        if t.kind == "ident":
            self.advance()
            iface = ast.Name(span=t.span, ident=t.text)
            while self.at(".") and self.peek(1).kind == "ident":
                self.advance()
                n = self.advance()
                iface = ast.Field(span=self.span_from(t.span.start), base=iface, name=n.text, name_span=n.span)
        elif tok_is(t, "(") and not t.invisible:
            iface = self.parse_paren()
        elif t.kind == "builtin" or (tok_is(t, "(") and t.invisible):
            # `dyn @This()` is no interface either, but sema says why
            # (N005); an `Ast(.Type)` splice is the interface itself.
            iface = self.parse_primary(False)
        else:
            help = "write the interface's name, `dyn Writer`; a generic one in parentheses, `dyn (Iter(u8))`"
            if tok_is(t, "mut"):
                help = ("a `dyn I` is the view made from `&mut x` and `dyn &I` the one made from `&x`: write "
                        "`dyn I` (decisions D-200)")
            at = t.span
            if t.nl_before or t.kind == "eof":
                at = dyn_tok.span  # nothing follows on its line: the `dyn` itself
                if amp is not None:
                    at = Span(self.src, dyn_tok.span.start, amp.span.end)
            self.diags.error("S001", f"expected an interface after `{'dyn &' if shared else 'dyn'}`, found "
                             f"{describe(t)}", at, label="expected an interface", help=help)
            raise ParseError()
        nxt = self.cur()
        if not tok_is(nxt, "(") or nxt.invisible or (nxt.nl_before and self.nl_sensitive):
            return ast.DynType(span=self.span_from(start), iface=iface, shared=shared, linear=linear)
        open_tok = nxt
        args = self.parse_call_args()
        whole = self.span_from(start)
        if shared and amp is not None:
            text = self.src.text[iface.span.start:iface.span.end]
            self.diags.error("S001", "a conversion is written `dyn I(&x)`, not `dyn &I(x)`",
                             Span(self.src, amp.span.start, whole.end), label="`&` before the interface",
                             help=f"borrow the argument instead: `dyn {text}(&x)` makes the view of `&x`, whose type "
                                  f"is `dyn &{text}` (decisions D-200)")
        if len(args) != 1 and linear:
            what = "no argument" if len(args) == 0 else f"{len(args)} arguments"
            self.diags.error("S001", f"`linear dyn` conversion takes exactly one argument, found {what}",
                             Span(self.src, open_tok.span.start, whole.end), label="expected one argument",
                             help="write `linear dyn I(b)` for a `std.mem.Box(T)` `b`: the box keeps its own "
                                  "allocator, which frees it when a consuming method runs (decisions D-236)")
        elif len(args) != 1:
            what = "no argument" if len(args) == 0 else f"{len(args)} arguments"
            self.diags.error("S001", f"`dyn` conversion takes exactly one argument, found {what}",
                             Span(self.src, open_tok.span.start, whole.end), label="expected one argument",
                             help="write `dyn I(&x)` or `dyn I(&mut x)` (one reference), or `dyn I` alone for the "
                                  "type (decisions D-200)")
        if len(args) == 0 or (shared and amp is not None):
            return ast.DynType(span=whole, iface=iface, shared=shared, linear=linear)
        return ast.DynConvert(span=whole, iface=iface, arg=args[0], linear=linear)

    def parse_paren(self) -> ast.Expr:
        open_tok = self.advance()
        start = open_tok.span.start
        saved = self.nl_sensitive
        self.nl_sensitive = False
        if self.at(")"):
            self.fail("`()` is not a value; write `{}` for the void value")
        first = self.parse_expr(0, False)
        if self.at(","):
            elems: list[ast.Expr] = [first]
            while self.accept(","):
                if self.at(")"):
                    break
                elems.append(self.parse_expr(0, False))
            self.expect_close(")", "`,` or `)`")
            self.nl_sensitive = saved
            return ast.Tuple(span=self.span_from(start), elems=elems)
        self.expect_close(")")
        self.nl_sensitive = saved
        return ast.Paren(span=self.span_from(start), inner=first, invisible=open_tok.invisible)

    def parse_dot_name(self) -> ast.Expr:
        dot = self.advance()
        start = dot.span.start
        if self.at("{"):
            # Phase 5e's anonymous tuples were removed (phase 5.1c,
            # decisions D-293): S001, recovered from like any syntax error.
            self.fail("anonymous tuples `.{..}` were removed", "S001", Span(self.src, start, self.cur().span.end),
                      label="`.{` is no longer an expression",
                      help="write `(a, b)` / `(a,)` / `{}`, or pass the arguments to `fmt` directly: "
                           "`fmt(\"{} {}\", a, b)` (decisions D-293)")
        n = self.cur()
        if n.kind == "ident" or n.kind == "kw":
            self.advance()
            return ast.DotName(span=self.span_from(start), ident=n.text)
        self.fail_expected("a name after `.`")
        raise ParseError()  # not reached

    def attrs_before_type_ahead(self) -> bool:
        """At a builtin token: is this a run of attributes before ``struct``/``enum``/``union``?"""
        j = self.pos
        while self.tokens[j].kind == "builtin":
            j += 1
            if tok_is(self.tokens[j], "("):
                depth = 0
                while True:
                    tj = self.tokens[j]
                    if tj.kind == "eof":
                        return False
                    if tok_is(tj, "(") or tok_is(tj, "[") or tok_is(tj, "{"):
                        depth += 1
                    elif tok_is(tj, ")") or tok_is(tj, "]") or tok_is(tj, "}"):
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
        if pub_destructure_len(self.tokens, j) > 0:
            return True
        return is_type_decl_start(self.tokens[j])

    def parse_builtin_expr(self) -> ast.Expr:
        start = self.start_offset()
        if self.attrs_before_type_ahead():
            attrs = self.parse_attributes()
            return self.parse_type_decl_expr(start, attrs)
        t = self.advance()
        if not self.at("(") or self.at_newline():
            self.fail(f"expected `(` after builtin `{t.text}`", "S001", t.span)
        args: list[ast.Expr] = []
        kwargs: list[tuple[str, ast.Expr]] = []
        self.parse_builtin_args(args, kwargs)
        return ast.BuiltinCall(span=self.span_from(start), name=str(t.value), args=args, kwargs=kwargs)

    def parse_head(self, kw: str) -> ast.Expr:
        """The head of ``if``/``while``/``match``/``for``: no struct literals
        unless parenthesized (spec 2, D-039)."""
        saved = self.head_kw
        self.head_kw = kw
        try:
            e = self.parse_expr(0, True)
        finally:
            self.head_kw = saved
        return e

    def parse_head_and_block(self, kw: str) -> tuple[ast.Expr, ast.Block]:
        """The head of ``if``/``while``/``for`` and the block after it.  A
        head ending in ``.. { ... }`` with no ``{`` after it was an open
        range whose block was taken as the upper bound (``for i in 0.. {``):
        S001 at the ``..`` and the block is the body (decisions D-083)."""
        head = self.parse_head(kw)
        if (not self.at("{") and isinstance(head, ast.Binary) and head.op == ".."
                and isinstance(head.rhs, ast.Block)):
            what = "a `for` range" if kw == "for" else "a range"
            at = head.op_span if head.op_span is not None else head.span
            self.diags.error("S001", f"{what} needs an upper bound", at,
                             label="the block after `..` was read as the upper bound, so no body follows",
                             help="write both bounds, `a..b` (open ranges `a..` are not supported; decisions "
                                  "D-079, D-083); a block bound is followed by the body: `a..{ n } { ... }`")
            return head.lhs, head.rhs
        return head, self.parse_block()

    def parse_if(self, start: int, is_comptime: bool) -> ast.If:
        self.expect("if")
        cond, then = self.parse_head_and_block("if")
        else_: ast.Block | ast.If | None = None
        if self.accept("else"):
            if self.at("if"):
                else_ = self.parse_if(self.start_offset(), is_comptime)
            elif self.at("comptime") and tok_is(self.peek(1), "if"):
                s = self.advance().span.start
                else_ = self.parse_if(s, True)
            else:
                if not self.at("{"):
                    self.fail_expected("`{` or `if` after `else`")
                else_ = self.parse_block()
        return ast.If(span=self.span_from(start), cond=cond, then=then, else_=else_, is_comptime=is_comptime)

    def parse_match(self) -> ast.Match:
        start = self.advance().span.start  # match
        scrutinee = self.parse_head("match")
        self.expect("{")
        saved = self.nl_sensitive
        self.nl_sensitive = True
        arms: list[ast.MatchArm] = []
        while not self.at("}") and not self.at_eof():
            start_pos = self.pos
            mark = len(self.open_stack)
            try:
                arm_start = self.start_offset()
                pattern = self.parse_pattern()
                self.expect("=>")
                body = self.parse_expr(0, False)
                arms.append(ast.MatchArm(span=self.span_from(arm_start), pattern=pattern, body=body))
                if self.accept(","):
                    continue
                if self.at("}"):
                    continue
                if is_block_like(body):
                    continue
                self.fail_expected("`,` or `}` after match arm")
            except ParseError:
                self.recover(start_pos, mark, "arm")
        self.expect_close("}")
        self.nl_sensitive = saved
        return ast.Match(span=self.span_from(start), scrutinee=scrutinee, arms=arms)

    def parse_for(self, start: int, is_comptime: bool) -> ast.For:
        self.expect("for")
        pattern = self.parse_pattern()
        self.expect("in")
        it, body = self.parse_head_and_block("for")
        return ast.For(span=self.span_from(start), pattern=pattern, iter=it, body=body, is_comptime=is_comptime)

    def parse_comptime(self, no_struct: bool) -> ast.Expr:
        t = self.advance()  # comptime
        start = t.span.start
        if self.at("{"):
            return self.parse_block(False, True, start)
        if self.at("if"):
            return self.parse_if(start, True)
        if self.at("for"):
            return self.parse_for(start, True)
        # `comptime expr` is `comptime { expr }` (D-040).
        e = self.parse_expr(0, no_struct)
        end = Span(self.src, e.span.end, e.span.end)
        return ast.Block(span=self.span_from(start), stmts=[], tail=e, end_span=end, is_comptime=True)

    def parse_closure(self) -> ast.Closure:
        start = self.advance().span.start  # fn
        self.expect("|")
        captures: list[ast.Capture] = []
        while not self.at("|"):
            cstart = self.start_offset()
            mode = "move"
            if self.accept("&"):
                mode = "ref"
                if self.accept("mut"):
                    mode = "mut"
            name_tok = self.expect_ident("capture name")
            captures.append(ast.Capture(span=self.span_from(cstart), name=name_tok.text, mode=mode))
            if not self.accept(","):
                break
        self.expect_close("|", "`,` or `|`")
        params, _variadic = self.parse_params(False)
        ret: ast.Expr | None = None
        if not self.at("{"):
            ret = self.parse_type()
        body = self.parse_block()
        return ast.Closure(span=self.span_from(start), captures=captures, params=params, ret=ret, body=body)

    def parse_fn_type(self, start: int, is_extern_c: bool) -> ast.FnTypeExpr:
        self.expect("fn")
        self.expect("(")
        saved = self.nl_sensitive
        self.nl_sensitive = False
        params: list[ast.Expr] = []
        variadic = False
        while not self.at(")"):
            if self.at("..."):
                self.advance()
                variadic = True
                self.accept(",")
                break
            params.append(self.parse_expr(0, True))
            if not self.accept(","):
                break
        self.expect_close(")", "`,` or `)`")
        self.nl_sensitive = saved
        ret: ast.Expr | None = None
        t = self.cur()
        if (starts_type(t) or tok_is(t, "!")) and not (t.nl_before and self.nl_sensitive):
            ret = self.parse_unary(True)
        return ast.FnTypeExpr(
            span=self.span_from(start), params=params, ret=ret, is_extern_c=is_extern_c, variadic=variadic
        )

    def parse_quote(self) -> ast.Quote:
        """``quote { ... }`` (spec 6.4; phase 4e, decisions D-172): the body
        is lexed as ordinary Charmi and parsed into a template of literal
        tokens, balanced groups, ``$path`` splices and ``$( ... )*``
        repetitions; ``$$`` is one literal ``$``."""
        start = self.advance().span.start  # quote
        open_tok = self.expect("{")
        saved_base = self.quote_base
        self.quote_base = len(self.open_stack) - 1
        try:
            parts, close = self.parse_quote_parts("}", open_tok)
        finally:
            self.quote_base = saved_base
        return ast.Quote(span=self.span_from(start), parts=parts, open_span=open_tok.span, close_span=close.span)

    def parse_quote_parts(self, closer: str, opener: Token) -> tuple[list[ast.QuotePart], Token]:
        """The parts up to the ``closer`` matching ``opener`` (consumed and
        returned).  A closer of another kind is S005 at the innermost
        unclosed delimiter when it closes an enclosing one, else a stray
        closer (S001); the end of the file is S005 at the unclosed
        delimiter (``fail_eof``)."""
        parts: list[ast.QuotePart] = []
        while True:
            c = self.cur()
            if c.kind == "eof":
                self.fail_eof("in `quote { ... }`")
            if c.kind == "punct" and (c.text == ")" or c.text == "]" or c.text == "}"):
                if c.text == closer:
                    return parts, self.advance()
                if self.closes_enclosing(c.text):
                    self.diags.error("S005", f"unclosed delimiter `{opener.text}`", opener.span,
                                     label="this delimiter is never closed",
                                     secondary=[Label(c.span, f"`{c.text}` closes an enclosing delimiter here")],
                                     notes=["in `quote { ... }`"])
                    raise ParseError()
                self.fail(f"unexpected closing delimiter `{c.text}` in `quote {{ ... }}`",
                          label="no matching opening delimiter")
            if c.kind == "punct" and (c.text == "(" or c.text == "[" or c.text == "{"):
                o = self.advance()
                inner, cl = self.parse_quote_parts(closer_of(o.text), o)
                parts.append(ast.QuoteGroup(span=Span(self.src, o.span.start, cl.span.end),
                                            delim=delim_name(o.text), parts=inner, open_tok=o, close_tok=cl))
                continue
            if tok_is(c, "$"):
                parts.append(self.parse_quote_dollar())
                continue
            parts.append(ast.QuoteTok(span=c.span, tok=self.advance()))

    def closes_enclosing(self, text: str) -> bool:
        """``text`` closes a delimiter of the quote opened before the
        innermost one (the quote's own ``{`` included)."""
        want = opener_of(text)
        k = len(self.open_stack) - 2
        while k >= self.quote_base and k >= 0:
            if self.open_stack[k].text == want:
                return True
            k -= 1
        return False

    def parse_quote_dollar(self) -> ast.QuotePart:
        """``$$`` (a literal ``$``), ``$( ... )*`` or ``$path`` (decisions
        D-172): token-based, so ``$ x`` is ``$x``; a path is greedy (``$e.name``
        takes ``.name``: write ``($e).name`` for a literal field)."""
        dollar = self.advance()
        n = self.cur()
        if tok_is(n, "$"):
            second = self.advance()
            sp = Span(self.src, dollar.span.start, second.span.end)
            tok = Token(kind="punct", text="$", span=sp, value=None, nl_before=dollar.nl_before)
            return ast.QuoteTok(span=sp, tok=tok)
        if tok_is(n, "("):
            o = self.advance()
            inner, cl = self.parse_quote_parts(")", o)
            if not self.at("*"):
                self.fail("`$( ... )` must be followed by `*`", span=dollar.span,
                          label="a repetition is written `$( ... )*`",
                          help="write `$( ... )*` to repeat over a comptime slice, or `$$( ... )` for a literal "
                               "`$` before a group (decisions D-172)")
            star = self.advance()
            return ast.QuoteRepeat(span=Span(self.src, dollar.span.start, star.span.end), parts=inner,
                                   open_span=Span(self.src, dollar.span.start, o.span.end),
                                   close_span=Span(self.src, cl.span.start, star.span.end))
        if n.kind == "ident":
            t = self.advance()
            path: ast.Expr = ast.Name(span=t.span, ident=t.text)
            while self.at(".") and (self.peek(1).kind == "ident" or self.peek(1).kind == "int"):
                self.advance()
                nt = self.advance()
                path = ast.Field(span=Span(self.src, t.span.start, nt.span.end), base=path, name=nt.text,
                                 name_span=nt.span)
            return ast.QuoteSplice(span=Span(self.src, dollar.span.start, path.span.end), expr=path,
                                   nl_before=dollar.nl_before)
        what = "the end of the quote"
        if n.kind != "eof" and not tok_is(n, "}"):
            what = describe(n)
        self.fail(f"expected a name, `(` or `$` after `$` in `quote`, found {what}", span=dollar.span,
                  label="`$` starts a splice here",
                  help="`$x` / `$x.field` splices a comptime value, `$( ... )*` repeats over a comptime slice, "
                       "and `$$` is a literal `$` (decisions D-172)")
        raise ParseError()  # not reached

    # ------------------------------------------------------------------
    # Splice positions of macro expansions (phase 4f, decisions D-182)

    def parse_fragment_stmts(self, diags: Diagnostics) -> ast.Block:
        """Block contents up to the end: statements and an optional tail
        (the last expression statement), stopping at the first error."""
        stmts: list[ast.Stmt] = []
        while not self.at_eof():
            st = self.parse_stmt()
            if len(diags.items) > 0:
                raise ParseError()
            if st is not None:
                stmts.append(st)
        tail: ast.Expr | None = None
        if len(stmts) > 0:
            last = stmts[len(stmts) - 1]
            if isinstance(last, ast.ExprStmt):
                stmts.pop()
                tail = last.expr
        end = self.cur().span
        return ast.Block(span=Span(self.src, 0, end.end), stmts=stmts, tail=tail, end_span=end)

    def parse_fragment_items(self, diags: Diagnostics) -> ast.Module:
        """Zero or more items up to the end, stopping at the first error."""
        items: list[ast.Item] = []
        while not self.at_eof():
            it = self.parse_item()
            if len(diags.items) > 0:
                raise ParseError()
            if it is not None:
                items.append(it)
        return ast.Module(span=Span(self.src, 0, self.cur().span.end), path=self.src.path, items=items,
                          attrs=self.module_attrs)

    # ------------------------------------------------------------------
    # Type declarations: struct / enum / union

    def parse_type_decl_expr(self, start: int, attrs: list[ast.Attribute]) -> ast.Expr:
        """``[attrs] [pub destructure | pub(package) destructure] [linear]
        struct|enum|union { ... }``, or ``[attrs] interface { ... }``."""
        if self.at("interface"):
            return self.parse_interface_type(start, attrs)
        pub_destructure = False
        package_destructure = False
        n = pub_destructure_len(self.tokens, self.pos)
        if n > 0:
            k = 0
            while k < n:
                self.advance()
                k += 1
            if n == 2:
                pub_destructure = True
            else:
                package_destructure = True
            if not (self.at("linear") or self.at("struct") or self.at("enum")):
                what = "pub destructure" if n == 2 else "pub(package) destructure"
                self.fail_expected(f"`struct` or `enum` after `{what}`")
        is_linear = False
        if self.accept("linear"):
            is_linear = True
        if self.accept("struct"):
            fields: list[ast.FieldDecl] = []
            variants: list[ast.VariantDecl] = []
            decls: list[ast.Item] = []
            self.parse_members("struct", fields, variants, decls)
            return ast.StructType(
                span=self.span_from(start), fields=fields, decls=decls, is_linear=is_linear, attrs=attrs,
                pub_destructure=pub_destructure, package_destructure=package_destructure,
            )
        if self.accept("enum"):
            tag_ty: ast.Expr | None = None
            if self.at("("):
                self.advance()
                saved = self.nl_sensitive
                self.nl_sensitive = False
                tag_ty = self.parse_type()
                self.expect_close(")")
                self.nl_sensitive = saved
            fields2: list[ast.FieldDecl] = []
            variants2: list[ast.VariantDecl] = []
            decls2: list[ast.Item] = []
            self.parse_members("enum", fields2, variants2, decls2)
            return ast.EnumType(
                span=self.span_from(start), tag_ty=tag_ty, variants=variants2, decls=decls2,
                is_linear=is_linear, attrs=attrs, pub_destructure=pub_destructure,
                package_destructure=package_destructure,
            )
        if self.at("union"):
            if is_linear:
                self.fail("a union cannot be `linear`: union fields must be free")
            self.advance()
            fields3: list[ast.FieldDecl] = []
            variants3: list[ast.VariantDecl] = []
            decls3: list[ast.Item] = []
            self.parse_members("union", fields3, variants3, decls3)
            return ast.UnionType(span=self.span_from(start), fields=fields3, decls=decls3, attrs=attrs)
        self.fail_expected("`struct` or `enum` after `linear`")
        raise ParseError()  # not reached

    def parse_interface_type(self, start: int, attrs: list[ast.Attribute]) -> ast.InterfaceType:
        """``[attrs] interface { member* }`` (spec 3.5; phase 4g, decisions
        D-191).  Members, in any order, separated by ``,`` or a newline:
        method signatures (``fn name(params) [Ret]``, the return type on
        the signature's line, as for an extern fn), default methods (a
        signature followed by a body), associated constants (``const NAME:
        T [= value]``) and embedded interfaces (any comptime expression).  A
        field, ``pub`` or an attribute on a member is S001; the parser
        recovers at the next member."""
        self.expect("interface")
        self.expect("{")
        saved = self.nl_sensitive
        self.nl_sensitive = True
        embeds: list[ast.Expr] = []
        decls: list[ast.Item] = []
        while not self.at("}") and not self.at_eof():
            start_pos = self.pos
            mark = len(self.open_stack)
            try:
                self.parse_interface_member(embeds, decls)
            except ParseError:
                self.recover(start_pos, mark, "member")
        self.expect_close("}")
        self.nl_sensitive = saved
        return ast.InterfaceType(span=self.span_from(start), embeds=embeds, decls=decls, attrs=attrs)

    def parse_interface_member(self, embeds: list[ast.Expr], decls: list[ast.Item]) -> None:
        first = self.cur()
        mstart = first.span.start
        doc = first.doc
        if first.kind == "builtin" and self.attrs_before_member_ahead():
            attrs = self.parse_attributes()
            self.fail("attributes are not allowed on interface members", "S001", attrs[0].span,
                      label="not allowed here")
        if self.at("pub"):
            pub_tok = self.cur()
            self.parse_visibility()
            self.fail("interface members cannot be `pub`: they take the interface's visibility", "S001",
                      pub_tok.span, label="remove this",
                      help="make the interface itself `pub` (`pub const Writer = interface { ... }`; spec 3.5, "
                           "decisions D-191)")
        t = self.cur()
        if t.kind == "ident" and t.text == "test" and self.peek(1).kind == "str":
            self.fail("`test` blocks are only allowed at module level", "S008")  # D-210
        if self.at("fn") or (self.at("unsafe") and tok_is(self.peek(1), "fn")):
            decls.append(self.parse_interface_fn(mstart, doc))
        elif self.at("const"):
            decls.append(self.parse_interface_const(mstart, doc))
        elif t.kind == "ident" and tok_is(self.peek(1), ":"):
            self.fail("an interface has no fields", "S001", t.span, label="a field",
                      help="declare a method (`fn name(self: &Self) T`) or an associated constant "
                           "(`const NAME: T`) instead (spec 3.5)")
        elif can_start_expr(t) and not tok_is(t, "{"):
            embeds.append(self.parse_expr(0, True))  # an embedded interface
        else:
            self.fail_expected("an interface member (`fn`, `const` or an embedded interface)")
        self.interface_separator()

    def attrs_before_member_ahead(self) -> bool:
        """At a builtin token in an interface body: an attribute run
        followed by a member keyword (``@inline fn ..``, ``@x(1) const ..``),
        not a builtin call starting an embedded entry."""
        j = self.pos
        while self.tokens[j].kind == "builtin":
            j += 1
            if tok_is(self.tokens[j], "("):
                depth = 0
                while True:
                    tj = self.tokens[j]
                    if tj.kind == "eof":
                        return False
                    if tok_is(tj, "(") or tok_is(tj, "[") or tok_is(tj, "{"):
                        depth += 1
                    elif tok_is(tj, ")") or tok_is(tj, "]") or tok_is(tj, "}"):
                        depth -= 1
                        if depth == 0:
                            j += 1
                            break
                    j += 1
        t = self.tokens[j]
        return tok_is(t, "fn") or tok_is(t, "const") or tok_is(t, "unsafe") or tok_is(t, "pub")

    def interface_separator(self) -> None:
        """Interface members are separated by `,` or a newline (spec 3.5)."""
        if self.accept(","):
            return
        if self.at("}") or self.at_eof():
            return
        if self.cur().nl_before:
            return
        self.fail_expected("`,` or a new line after an interface member")

    def parse_interface_fn(self, start: int, doc: str | None) -> ast.FnDecl:
        """A method signature, or a default method when a body follows.
        The return type starts on the signature's line (``fn flush(self:
        &mut Self)`` followed by a line starting with ``fn`` is two
        members)."""
        is_unsafe = False
        unsafe_span: Span | None = None
        if self.at("unsafe"):
            unsafe_span = self.advance().span
            is_unsafe = True
        self.expect("fn")
        name_tok = self.expect_ident("method name")
        params, _variadic = self.parse_params(False)
        ret: ast.Expr | None = None
        if not self.at("{") and self.extern_ret_follows():
            ret = self.parse_type()
        body: ast.Block | None = None
        if self.at("{"):
            body = self.parse_block()
        return ast.FnDecl(span=self.span_from(start), is_pub=False, attrs=[], doc=doc, name=name_tok.text,
                          name_span=name_tok.span, params=params, ret=ret, body=body, is_unsafe=is_unsafe,
                          unsafe_span=unsafe_span)

    def parse_interface_const(self, start: int, doc: str | None) -> ast.ConstDecl:
        """``const NAME [: T] [= value]``: a required associated constant
        without a value, one with a default with it."""
        self.expect("const")
        name_tok = self.expect_ident("constant name")
        ty: ast.Expr | None = None
        if self.accept(":"):
            ty = self.parse_type()
        value: ast.Expr | None = None
        if self.accept("="):
            value = self.parse_expr(0, False)
        return ast.ConstDecl(span=self.span_from(start), is_pub=False, attrs=[], doc=doc, name=name_tok.text,
                             name_span=name_tok.span, ty=ty, value=value)

    def parse_members(
        self,
        kind: str,
        fields: list[ast.FieldDecl],
        variants: list[ast.VariantDecl],
        decls: list[ast.Item],
    ) -> None:
        """Body of a struct/union (fields + decls) or enum (variants + decls)."""
        self.expect("{")
        saved = self.nl_sensitive
        self.nl_sensitive = True
        while not self.at("}") and not self.at_eof():
            start_pos = self.pos
            mark = len(self.open_stack)
            try:
                first = self.cur()
                mstart = first.span.start
                doc = first.doc
                attrs = self.parse_attributes()
                is_pub, pub_package = self.parse_visibility()
                t = self.cur()
                if t.kind == "ident" and t.text == "test" and self.peek(1).kind == "str":
                    self.fail("`test` blocks are only allowed at module level", "S008")  # D-210
                if self.at("fn") or (self.at("unsafe") and tok_is(self.peek(1), "fn")):
                    mfn = self.parse_fn_decl(mstart, is_pub, attrs, doc, False, None)
                    mfn.pub_package = pub_package
                    decls.append(mfn)
                elif self.at("const"):
                    mconst = self.parse_const_decl(mstart, is_pub, attrs, doc)
                    mconst.pub_package = pub_package
                    decls.append(mconst)
                elif kind != "enum" and t.kind == "ident" and tok_is(self.peek(1), ":"):
                    if attrs:
                        self.report("S001", "attributes are not allowed on fields", attrs[0].span)
                    self.advance()
                    self.advance()
                    ty = self.parse_type()
                    fields.append(
                        ast.FieldDecl(span=self.span_from(mstart), name=t.text, name_span=t.span, ty=ty, is_pub=is_pub,
                                      pub_package=pub_package)
                    )
                    self.member_separator("field")
                elif kind == "enum" and t.kind == "ident":
                    if attrs:
                        self.report("S001", "attributes are not allowed on enum variants", attrs[0].span)
                    if is_pub or pub_package:
                        self.report("S001", "enum variants cannot be `pub`", first.span)
                    self.advance()
                    payload: ast.Expr | None = None
                    if self.at("("):
                        payload = self.parse_variant_payload()
                    variants.append(
                        ast.VariantDecl(span=self.span_from(t.span.start), name=t.text, name_span=t.span, payload=payload)
                    )
                    self.member_separator("variant")
                elif kind == "enum":
                    self.fail_expected("an enum variant or declaration")
                else:
                    self.fail_expected("a field `name: Type` or a declaration")
            except ParseError:
                self.recover(start_pos, mark, "member")
        self.expect_close("}")
        self.nl_sensitive = saved

    def parse_variant_payload(self) -> ast.Expr:
        """``(T)``; ``(A, B)`` is shorthand for ``((A, B))`` (D-040)."""
        self.advance()  # (
        saved = self.nl_sensitive
        self.nl_sensitive = False
        estart = self.start_offset()
        first = self.parse_type()
        payload = first
        if self.at(","):
            elems: list[ast.Expr] = [first]
            while self.accept(","):
                if self.at(")"):
                    break
                elems.append(self.parse_type())
            payload = ast.Tuple(span=self.span_from(estart), elems=elems)
        self.expect_close(")", "`,` or `)`")
        self.nl_sensitive = saved
        return payload

    def member_separator(self, what: str) -> None:
        if self.accept(","):
            return
        if self.at("}"):
            return
        self.fail_expected(f"`,` or `}}` after {what}")

    # ------------------------------------------------------------------
    # Patterns

    def parse_pattern(self) -> ast.Pattern:
        start = self.start_offset()
        first = self.parse_pattern_single()
        if not self.at("|"):
            return first
        alts: list[ast.Pattern] = [first]
        while self.accept("|"):
            alts.append(self.parse_pattern_single())
        return ast.OrPat(span=self.span_from(start), alts=alts)

    def parse_pattern_single(self) -> ast.Pattern:
        t = self.cur()
        start = t.span.start
        if t.kind == "ident":
            self.advance()
            if t.text == "_":
                return ast.WildPat(span=t.span)
            path: ast.Expr = ast.Name(span=t.span, ident=t.text)
            is_path = False
            while self.at(".") and (self.peek(1).kind == "ident" or self.peek(1).kind == "kw"):
                self.advance()
                n = self.advance()
                path = ast.Field(span=self.span_from(start), base=path, name=n.text, name_span=n.span)
                is_path = True
            return self.parse_pattern_after_path(start, path, is_path, t.text)
        if tok_is(t, "."):
            n = self.peek(1)
            if n.kind == "ident" or n.kind == "kw":
                self.advance()
                self.advance()
                dpath = ast.DotName(span=self.span_from(start), ident=n.text)
                return self.parse_pattern_after_path(start, dpath, True, "")
            self.advance()
            self.fail_expected("a variant name after `.`")
        if t.kind == "int" or t.kind == "float" or t.kind == "str" or t.kind == "char":
            lit = self.parse_primary(False)
            return ast.LitPat(span=lit.span, value=lit)
        if tok_is(t, "true") or tok_is(t, "false") or tok_is(t, "null"):
            lit2 = self.parse_primary(False)
            return ast.LitPat(span=lit2.span, value=lit2)
        if tok_is(t, "-"):
            n2 = self.peek(1)
            if n2.kind == "int":
                self.advance()
                self.advance()
                sp = self.span_from(start)
                return ast.LitPat(span=sp, value=ast.IntLit(span=sp, value=-int_value(n2.value), suffix=n2.suffix))
            if n2.kind == "float":
                self.advance()
                self.advance()
                sp2 = self.span_from(start)
                return ast.LitPat(
                    span=sp2, value=ast.FloatLit(span=sp2, value=-float_value(n2.value), suffix=n2.suffix,
                                                 text="-" + float_text(n2))
                )
            self.advance()
            self.fail_expected("a number after `-` in a pattern")
        if tok_is(t, "("):
            self.advance()
            saved = self.nl_sensitive
            self.nl_sensitive = False
            if self.at(")"):
                self.fail("empty tuple pattern `()` is not allowed")
            first = self.parse_pattern()
            if self.at(","):
                elems: list[ast.Pattern] = [first]
                while self.accept(","):
                    if self.at(")"):
                        break
                    elems.append(self.parse_pattern())
                self.expect_close(")", "`,` or `)`")
                self.nl_sensitive = saved
                return ast.TuplePat(span=self.span_from(start), elems=elems)
            self.expect_close(")")
            self.nl_sensitive = saved
            return first
        self.fail_expected("pattern")
        raise ParseError()  # not reached

    def parse_pattern_after_path(self, start: int, path: ast.Expr, is_path: bool, ident: str) -> ast.Pattern:
        if self.at("("):
            self.advance()
            saved = self.nl_sensitive
            self.nl_sensitive = False
            if self.at(")"):
                self.fail("empty payload pattern `()`; omit the parentheses")
            sstart = self.start_offset()
            sub = self.parse_pattern()
            if self.at(","):
                elems: list[ast.Pattern] = [sub]
                while self.accept(","):
                    if self.at(")"):
                        break
                    elems.append(self.parse_pattern())
                sub = ast.TuplePat(span=self.span_from(sstart), elems=elems)
            self.expect_close(")", "`,` or `)`")
            self.nl_sensitive = saved
            return ast.EnumPat(span=self.span_from(start), path=path, sub=sub)
        if self.at("{") and not self.at_newline():
            return self.parse_struct_pat(start, path)
        if is_path:
            return ast.EnumPat(span=self.span_from(start), path=path, sub=None)
        return ast.BindPat(span=path.span, name=ident)

    def parse_struct_pat(self, start: int, path: ast.Expr) -> ast.StructPat:
        self.advance()  # {
        saved = self.nl_sensitive
        self.nl_sensitive = True
        fields: list[ast.FieldPat] = []
        has_rest = False
        while not self.at("}"):
            if self.accept(".."):
                has_rest = True
                break
            name_tok = self.expect_ident("field name")
            pat: ast.Pattern
            if self.accept(":"):
                pat = self.parse_pattern()
            else:
                pat = ast.BindPat(span=name_tok.span, name=name_tok.text)
            fields.append(
                ast.FieldPat(
                    span=self.span_from(name_tok.span.start),
                    name=name_tok.text,
                    name_span=name_tok.span,
                    pattern=pat,
                )
            )
            if not self.accept(","):
                break
        self.expect_close("}", "`,` or `}`")
        self.nl_sensitive = saved
        return ast.StructPat(span=self.span_from(start), path=path, fields=fields, has_rest=has_rest)


# ---------------------------------------------------------------------------
# Token value helpers (token values are typed `object`)


def int_value(v: object) -> int:
    if isinstance(v, int):
        return v
    return 0


def float_text(t: Token) -> str:
    """The digits of a float literal token: its text without the suffix and
    without `_` separators."""
    text = t.text
    if t.suffix is not None and text.endswith(t.suffix):
        text = text[: len(text) - len(t.suffix)]
    return text.replace("_", "")


def float_value(v: object) -> float:
    if isinstance(v, float):
        return v
    if isinstance(v, int):
        return float(v)
    return 0.0


def bytes_value(v: object) -> bytes:
    if isinstance(v, bytes):
        return v
    return b""


def bytes_to_str(v: object) -> str:
    return bytes_value(v).decode("utf-8", errors="replace")


# ---------------------------------------------------------------------------
# Entry point


# The soft built-in name of std.env's capability bundle (phase 5f, D-255).
ENV_NAME = "Env"


def parse(src: SourceFile, diags: Diagnostics) -> ast.Module:
    """Lex and parse ``src`` into an ``ast.Module`` (errors go to ``diags``)."""
    before = diags.error_count()
    tokens = lex(src, diags)
    p = Parser(src, tokens, diags)
    module = p.parse_module()
    for t in tokens:
        if t.kind == "ident" and t.text == ENV_NAME:
            module.names_env = True  # resolve loads std.env (phase 5f, D-255)
            break
    if diags.error_count() > before:
        p.report_struct_fallbacks(module)
    return module


def parse_fragment(src: SourceFile, tokens: list[Token], kind: str, diags: Diagnostics) -> ast.Node | None:
    """Parse exactly one ``kind`` (an ``AstKind`` name: "Expr" -- struct
    literals allowed --, "Stmt", "Block" -- one ``{ }`` --, "Item", "Type"
    or "Pattern") from ``tokens``, which end with an ``eof`` token and carry
    spans into ``src`` (phase 4e, decisions D-175: ``Tokens.parse(K)``).
    Every token must be consumed: a token after the ``kind`` is S001 at that
    token.  None after an error (reported to ``diags``).
    The plural kinds of phase 4f's splice positions (decisions D-182):
    "Stmts" -- block contents, statements and an optional tail, as an
    ``ast.Block`` without braces (``end_span`` the end) -- and "Items" --
    zero or more items, as an ``ast.Module``."""
    p = Parser(src, tokens, diags)
    node: ast.Node | None = None
    try:
        if kind == "Expr":
            node = p.parse_expr(0, False)
        elif kind == "Type":
            node = p.parse_type()
        elif kind == "Pattern":
            node = p.parse_pattern()
        elif kind == "Block":
            if not p.at("{"):
                p.fail_expected("a block `{ ... }`")
            node = p.parse_block()
        elif kind == "Stmt":
            if p.at_eof():
                p.fail_expected("a statement")
            node = p.parse_stmt()
            if node is None and len(diags.items) == 0:
                p.fail_expected("a statement")
        elif kind == "Item":
            if p.at_eof():
                p.fail_expected("an item")
            node = p.parse_item()
            if node is None and len(diags.items) == 0:
                p.fail_expected("an item")
        elif kind == "Stmts":
            node = p.parse_fragment_stmts(diags)
        elif kind == "Items":
            node = p.parse_fragment_items(diags)
        else:
            raise ValueError(f"unknown AstKind {kind!r}")
        if len(diags.items) == 0 and not p.at_eof():
            extra = p.cur()
            if extra.invisible and extra.text == "(":
                extra = p.peek(1)  # a spliced operand reads as its first token (D-179)
            p.fail(f"unexpected {describe(extra)} after the {kind_noun(kind)}", label="expected the end here")
    except ParseError:
        return None
    if len(diags.items) > 0:
        return None
    return node


def kind_noun(kind: str) -> str:
    if kind == "Stmts":
        return "statements"
    if kind == "Items":
        return "items"
    if kind == "Expr":
        return "expression"
    if kind == "Stmt":
        return "statement"
    if kind == "Block":
        return "block"
    if kind == "Item":
        return "item"
    if kind == "Type":
        return "type"
    return "pattern"


# ---------------------------------------------------------------------------
# S-expression dump (debugging, unit tests and `check --emit-ast`, phase 8b,
# decisions D-482)
#
# ``to_tree`` turns a node into nested lists of strings; ``sexp`` prints it on
# one line, ``dump`` breaks long lists over several indented lines.  All
# three are iterative (a work list, no recursion), so any nesting the parser
# accepts dumps without D003.  Scalars are spelled by ``lexer.dump_value`` /
# ``dump_str`` / ``dump_bytes`` (never Python's ``repr``); ``_`` is an absent
# optional child.


class Pending:
    """A child node whose tree ``to_tree`` has not made yet."""

    def __init__(self, node: object):
        self.node = node


def sexp(node: object, spans: bool = False) -> str:
    return format_flat(to_tree(node, spans))


def dump(node: object, spans: bool = False, width: int = 100) -> str:
    return format_pretty(to_tree(node, spans), 0, width)


def to_tree(node: object, spans: bool) -> object:
    """The tree of ``node``: ``node_tree`` of it, then of every ``Pending``
    child, through a work list of the lists still holding some."""
    top: list = [Pending(node)]
    work: list[list] = [top]
    while len(work) > 0:
        lst = work.pop()
        i = 0
        while i < len(lst):
            x = lst[i]
            while isinstance(x, Pending):
                x = node_tree(x.node, spans)
            lst[i] = x
            if isinstance(x, list):
                work.append(x)
            i += 1
    return top[0]


class FlatTree:
    """A tree as arrays, in pre-order: ``atoms[k]`` the string of node ``k``
    (None for a list), ``kids[k]`` a list's children, ``width[k]`` the
    length of its one-line spelling."""

    def __init__(self, t: object):
        self.atoms: list[str | None] = []
        self.kids: list[list[int]] = []
        self.width: list[int] = []
        stack: list[tuple[object, int]] = [(t, -1)]
        while len(stack) > 0:
            x, parent = stack.pop()
            k = len(self.atoms)
            if parent >= 0:
                self.kids[parent].append(k)
            if isinstance(x, list):
                self.atoms.append(None)
                self.kids.append([])
                self.width.append(0)
                j = len(x) - 1
                while j >= 0:
                    stack.append((x[j], k))
                    j -= 1
            else:
                s = x if isinstance(x, str) else "?"
                self.atoms.append(s)
                self.kids.append([])
                self.width.append(len(s))
        k = len(self.atoms) - 1
        while k >= 0:  # children come after their list in pre-order
            if self.atoms[k] is None:
                w = 2
                for c in self.kids[k]:
                    w += self.width[c]
                if len(self.kids[k]) > 1:
                    w += len(self.kids[k]) - 1
                self.width[k] = w
            k -= 1

    def flat(self, k: int, out: list[str]) -> None:
        """Append node ``k``'s one-line spelling to ``out``."""
        stack: list[tuple[int, int]] = [(k, 0)]
        while len(stack) > 0:
            n, pos = stack.pop()
            a = self.atoms[n]
            if a is not None:
                out.append(a)
                continue
            kids = self.kids[n]
            if pos == 0:
                out.append("(")
            if pos >= len(kids):
                out.append(")")
                continue
            if pos > 0:
                out.append(" ")
            stack.append((n, pos + 1))
            stack.append((kids[pos], 0))


def format_flat(t: object) -> str:
    ft = FlatTree(t)
    out: list[str] = []
    ft.flat(0, out)
    return "".join(out)


def format_pretty(t: object, indent: int, width: int) -> str:
    """A list that fits in ``width`` columns from ``indent`` on one line, else
    its first child after the ``(`` and each other on a line of its own,
    indented two more."""
    ft = FlatTree(t)
    out: list[str] = []
    stack: list[tuple[int, int, int]] = [(0, indent, -1)]
    while len(stack) > 0:
        n, ind, pos = stack.pop()
        if pos < 0:
            if ft.atoms[n] is not None or ind + ft.width[n] <= width:
                ft.flat(n, out)
                continue
            out.append("(")
            pos = 0
        kids = ft.kids[n]
        if pos >= len(kids):
            out.append(")")
            continue
        stack.append((n, ind, pos + 1))
        if pos == 0:
            stack.append((kids[0], ind + 1, -1))
        else:
            out.append("\n" + " " * (ind + 2))
            stack.append((kids[pos], ind + 2, -1))
    return "".join(out)


def head(name: str, node: ast.Node, spans: bool) -> str:
    if spans:
        return f"{name}@{node.span.line}:{node.span.col}"
    return name


def opt_tree(node: object, spans: bool) -> object:
    if node is None:
        return "_"
    return Pending(node)


def attrs_tree(attrs: list[ast.Attribute], spans: bool) -> list:
    out: list = []
    for a in attrs:
        out.append(Pending(a))
    return out


def item_flags(item: ast.Item) -> list:
    out: list = []
    if item.is_pub:
        out.append("pub")
    if item.pub_package:
        out.append("pub-package")
    if item.doc is not None:
        out.append("doc=" + dump_str(item.doc))
    return out


def node_tree(node: object, spans: bool) -> object:
    """One node's tree, its child nodes left as ``Pending`` (``to_tree``
    expands them)."""
    # -- items --
    if isinstance(node, ast.Module):
        t: list = [head("module", node, spans)]
        if node.names_env:
            t.append("names-env")
        if node.package is not None:
            t.append(["package", ".".join(node.package)])
        for a in node.attrs:
            t.append(Pending(a))
        for it in node.items:
            t.append(Pending(it))
        return t
    if isinstance(node, ast.Attribute):
        t = [head("@" + node.name, node, spans)]
        for e in node.args:
            t.append(Pending(e))
        for kw in node.kwargs:
            t.append(["=", kw[0], Pending(kw[1])])
        return t
    if isinstance(node, ast.FnDecl):
        t = [head("fn", node, spans), node.name]
        t.extend(item_flags(node))
        if node.is_unsafe:
            t.append("unsafe")
        if node.is_extern:
            t.append("extern")
        elif node.abi is not None:
            t.append("extern " + dump_str(node.abi))  # an item-level `extern "c" fn` (D-333)
        t.extend(attrs_tree(node.attrs, spans))
        ps: list = ["params"]
        for p in node.params:
            ps.append(Pending(p))
        if node.is_variadic:
            ps.append("...")
        t.append(ps)
        t.append(opt_tree(node.ret, spans))
        if node.body is not None:
            t.append(Pending(node.body))
        return t
    if isinstance(node, ast.Param):
        ty_tree = Pending(node.ty)
        if node.rest:
            ty_tree = ["..", ty_tree]  # a variadic macro parameter (phase 5.1c)
        if node.is_comptime:
            return [head("comptime", node, spans), node.name, ty_tree]
        return [head(node.name, node, spans), ty_tree]
    if isinstance(node, ast.ConstDecl):
        t = [head("const", node, spans), node.name]
        t.extend(item_flags(node))
        t.extend(attrs_tree(node.attrs, spans))
        t.append(opt_tree(node.ty, spans))
        t.append(opt_tree(node.value, spans))
        return t
    if isinstance(node, ast.ImportDecl):
        if node.relative and len(node.path) > 0 and node.path[0] == "..":
            p = "/".join(node.path)
        elif node.relative:
            p = "./" + "/".join(node.path)
        else:
            p = ".".join(node.path)
            if node.star:
                p = p + ".*"
        t = [head("import", node, spans), p]
        t.extend(item_flags(node))
        t.extend(attrs_tree(node.attrs, spans))
        if node.alias is not None:
            t.append("as")
            t.append(node.alias)
        return t
    if isinstance(node, ast.ExternBlock):
        t = [head("extern", node, spans), dump_str(node.abi)]
        t.extend(item_flags(node))
        t.extend(attrs_tree(node.attrs, spans))
        for f in node.fns:
            t.append(Pending(f))
        return t
    if isinstance(node, ast.TestDecl):
        t = [head("test", node, spans), dump_str(node.name)]
        t.extend(item_flags(node))
        t.extend(attrs_tree(node.attrs, spans))
        if len(node.params) > 0:
            ps4: list = ["params"]
            for p in node.params:
                ps4.append(Pending(p))
            t.append(ps4)
        t.append(Pending(node.body))
        return t
    if isinstance(node, ast.ComptimeItem):
        t = [head("comptime-item", node, spans)]
        t.extend(item_flags(node))
        t.extend(attrs_tree(node.attrs, spans))
        t.append(Pending(node.body))
        return t
    if isinstance(node, ast.MacroItem):
        t = [head("macro", node, spans)]
        t.extend(item_flags(node))
        t.extend(attrs_tree(node.attrs, spans))
        t.append(Pending(node.expr))
        return t
    # -- statements --
    if isinstance(node, ast.Let):
        return [head("let", node, spans), Pending(node.pattern), opt_tree(node.ty, spans), Pending(node.value)]
    if isinstance(node, ast.Var):
        return [head("var", node, spans), node.name, opt_tree(node.ty, spans), Pending(node.value)]
    if isinstance(node, ast.Assign):
        return [head(node.op, node, spans), Pending(node.target), Pending(node.value)]
    if isinstance(node, ast.ExprStmt):
        return Pending(node.expr)
    if isinstance(node, ast.Defer):
        return [head("defer", node, spans), Pending(node.body)]
    if isinstance(node, ast.ErrDefer):
        return [head("errdefer", node, spans), Pending(node.call)]
    if isinstance(node, ast.ConstStmt):
        return Pending(node.decl)
    # -- patterns --
    if isinstance(node, ast.WildPat):
        return head("_", node, spans)
    if isinstance(node, ast.BindPat):
        return head(node.name, node, spans)
    if isinstance(node, ast.LitPat):
        return Pending(node.value)
    if isinstance(node, ast.EnumPat):
        t = [head("enumpat", node, spans), Pending(node.path)]
        if node.sub is not None:
            t.append(Pending(node.sub))
        return t
    if isinstance(node, ast.StructPat):
        t = [head("structpat", node, spans), Pending(node.path)]
        for fp in node.fields:
            t.append([fp.name, Pending(fp.pattern)])
        if node.has_rest:
            t.append("..")
        return t
    if isinstance(node, ast.TuplePat):
        t = [head("tuplepat", node, spans)]
        for e in node.elems:
            t.append(Pending(e))
        return t
    if isinstance(node, ast.OrPat):
        t = [head("|", node, spans)]
        for e in node.alts:
            t.append(Pending(e))
        return t
    # -- expressions --
    if isinstance(node, ast.IntLit):
        s = str(node.value)
        if node.suffix is not None:
            s += node.suffix
        return head(s, node, spans)
    if isinstance(node, ast.FloatLit):
        s = dump_value(node.value)
        if node.suffix is not None:
            s += node.suffix
        return head(s, node, spans)
    if isinstance(node, ast.StrLit):
        if node.is_raw:
            return [head("raw", node, spans), dump_bytes(node.value)]
        return head(dump_bytes(node.value), node, spans)
    if isinstance(node, ast.CharLit):
        if node.is_byte:
            return [head("byte", node, spans), str(node.value)]
        return [head("char", node, spans), str(node.value)]
    if isinstance(node, ast.BoolLit):
        if node.value:
            return head("true", node, spans)
        return head("false", node, spans)
    if isinstance(node, ast.NullLit):
        return head("null", node, spans)
    if isinstance(node, ast.Name):
        return head(node.ident, node, spans)
    if isinstance(node, ast.DotName):
        return head("." + str(node.ident), node, spans)
    if isinstance(node, ast.Field):
        if node.line_start:
            return [head(".", node, spans), "line-start", Pending(node.base), node.name]
        return [head(".", node, spans), Pending(node.base), node.name]
    if isinstance(node, ast.Index):
        return [head("index", node, spans), Pending(node.base), Pending(node.index)]
    if isinstance(node, ast.SliceExpr):
        return [head("slice", node, spans), Pending(node.base), opt_tree(node.lo, spans), opt_tree(node.hi, spans)]
    if isinstance(node, ast.RawGroup):
        return [head("rawgroup", node, spans), str(len(node.tokens))]
    if isinstance(node, ast.Call):
        t = [head("call", node, spans)]
        if node.paren_less:
            t.append("paren-less")
        elif node.trailing_group:
            t.append("trailing")
        t.append(Pending(node.callee))
        for e in node.args:
            t.append(Pending(e))
        return t
    if isinstance(node, ast.BuiltinCall):
        t = [head("@" + node.name, node, spans)]
        for e in node.args:
            t.append(Pending(e))
        for kw in node.kwargs:
            t.append(["=", kw[0], Pending(kw[1])])
        return t
    if isinstance(node, ast.Unary):
        return [head(node.op, node, spans), Pending(node.operand)]
    if isinstance(node, ast.Try):
        return [head("?", node, spans), Pending(node.operand)]
    if isinstance(node, ast.Binary):
        return [head(node.op, node, spans), Pending(node.lhs), Pending(node.rhs)]
    if isinstance(node, ast.Cast):
        return [head("as", node, spans), Pending(node.expr), Pending(node.ty)]
    if isinstance(node, ast.StructLit):
        t = [head("structlit", node, spans), Pending(node.ty)]
        for fi in node.fields:
            t.append([fi.name, Pending(fi.value)])
        return t
    if isinstance(node, ast.ArrayLit):
        t = [head("array", node, spans)]
        for e in node.elems:
            t.append(Pending(e))
        return t
    if isinstance(node, ast.Tuple):
        t = [head("tuple", node, spans)]
        for e in node.elems:
            t.append(Pending(e))
        return t
    if isinstance(node, ast.Paren):
        return [head("paren", node, spans), Pending(node.inner)]
    if isinstance(node, ast.Block):
        name = "block"
        if node.is_unsafe:
            name = "unsafe-block"
        if node.is_comptime:
            name = "comptime-block"
        t = [head(name, node, spans)]
        for st in node.stmts:
            t.append(Pending(st))
        if node.tail is not None:
            t.append(["tail", Pending(node.tail)])
        return t
    if isinstance(node, ast.If):
        name = "if"
        if node.is_comptime:
            name = "comptime-if"
        t = [head(name, node, spans), Pending(node.cond), Pending(node.then)]
        if node.else_ is not None:
            t.append(Pending(node.else_))
        return t
    if isinstance(node, ast.Match):
        t = [head("match", node, spans), Pending(node.scrutinee)]
        for arm in node.arms:
            t.append([head("arm", arm, spans), Pending(arm.pattern), Pending(arm.body)])
        return t
    if isinstance(node, ast.While):
        return [head("while", node, spans), Pending(node.cond), Pending(node.body)]
    if isinstance(node, ast.For):
        name = "for"
        if node.is_comptime:
            name = "comptime-for"
        return [head(name, node, spans), Pending(node.pattern), Pending(node.iter), Pending(node.body)]
    if isinstance(node, ast.Loop):
        return [head("loop", node, spans), Pending(node.body)]
    if isinstance(node, ast.Break):
        if node.value is None:
            return [head("break", node, spans)]
        return [head("break", node, spans), Pending(node.value)]
    if isinstance(node, ast.Continue):
        return [head("continue", node, spans)]
    if isinstance(node, ast.Return):
        if node.value is None:
            return [head("return", node, spans)]
        if node.value_on_next_line:
            return [head("return", node, spans), "value-next-line", Pending(node.value)]
        return [head("return", node, spans), Pending(node.value)]
    if isinstance(node, ast.Closure):
        caps: list = ["captures"]
        for c in node.captures:
            if c.mode == "ref":
                caps.append("&" + c.name)
            elif c.mode == "mut":
                caps.append("&mut " + c.name)
            else:
                caps.append(c.name)
        ps2: list = ["params"]
        for p in node.params:
            ps2.append(Pending(p))
        return [head("closure", node, spans), caps, ps2, opt_tree(node.ret, spans), Pending(node.body)]
    if isinstance(node, ast.Quote):
        t = [head("quote", node, spans)]
        for part in node.parts:
            t.append(Pending(part))
        return t
    if isinstance(node, ast.QuoteTok):
        tok = node.tok
        assert isinstance(tok, Token)
        text = tok.text
        if tok.kind == "str" or tok.kind == "char" or text == "(" or text == ")" or text == " ":
            text = dump_str(text)
        return head(text, node, spans)
    if isinstance(node, ast.QuoteGroup):
        t = [head(node.delim, node, spans)]
        for part in node.parts:
            t.append(Pending(part))
        return t
    if isinstance(node, ast.QuoteSplice):
        if node.nl_before:
            return [head("$", node, spans), "nl", Pending(node.expr)]
        return [head("$", node, spans), Pending(node.expr)]
    if isinstance(node, ast.QuoteRepeat):
        t = [head("$*", node, spans)]
        for part in node.parts:
            t.append(Pending(part))
        return t
    # -- type expressions --
    if isinstance(node, ast.StructType):
        name = "struct"
        if node.is_linear:
            name = "linear-struct"
        t = [head(name, node, spans)]
        if node.pub_destructure:
            t.append("pub-destructure")
        if node.package_destructure:
            t.append("package-destructure")
        t.extend(attrs_tree(node.attrs, spans))
        for fd in node.fields:
            t.append(Pending(fd))
        for d in node.decls:
            t.append(Pending(d))
        return t
    if isinstance(node, ast.InterfaceType):
        t = [head("interface", node, spans)]
        t.extend(attrs_tree(node.attrs, spans))
        for em in node.embeds:
            t.append(["embed", Pending(em)])
        for d in node.decls:
            t.append(Pending(d))
        return t
    if isinstance(node, ast.FieldDecl):
        t = [head("field", node, spans), node.name]
        if node.is_pub:
            t.append("pub")
        if node.pub_package:
            t.append("pub-package")
        t.append(Pending(node.ty))
        return t
    if isinstance(node, ast.EnumType):
        name = "enum"
        if node.is_linear:
            name = "linear-enum"
        t = [head(name, node, spans)]
        if node.pub_destructure:
            t.append("pub-destructure")
        if node.package_destructure:
            t.append("package-destructure")
        t.extend(attrs_tree(node.attrs, spans))
        if node.tag_ty is not None:
            t.append(["tag", Pending(node.tag_ty)])
        for v in node.variants:
            t.append(Pending(v))
        for d in node.decls:
            t.append(Pending(d))
        return t
    if isinstance(node, ast.VariantDecl):
        if node.payload is None:
            return [head("variant", node, spans), node.name]
        return [head("variant", node, spans), node.name, Pending(node.payload)]
    if isinstance(node, ast.UnionType):
        t = [head("union", node, spans)]
        t.extend(attrs_tree(node.attrs, spans))
        for fd in node.fields:
            t.append(Pending(fd))
        for d in node.decls:
            t.append(Pending(d))
        return t
    if isinstance(node, ast.PtrType):
        if node.mut:
            return [head("*mut", node, spans), Pending(node.pointee)]
        return [head("*", node, spans), Pending(node.pointee)]
    if isinstance(node, ast.ArrayType):
        return [head("arraytype", node, spans), Pending(node.length), Pending(node.elem)]
    if isinstance(node, ast.SliceType):
        if node.mut:
            return [head("slicetype", node, spans), "mut", Pending(node.elem)]
        return [head("slicetype", node, spans), Pending(node.elem)]
    if isinstance(node, ast.OptionalType):
        return [head("optional", node, spans), Pending(node.inner)]
    if isinstance(node, ast.DynType):
        t = [head("dyn", node, spans)]
        if node.linear:
            t.append("linear")
        if node.shared:
            t.append("&")
        t.append(Pending(node.iface))
        return t
    if isinstance(node, ast.DynConvert):
        t = [head("dyn-convert", node, spans)]
        if node.linear:
            t.append("linear")
        t.append(Pending(node.iface))
        t.append(Pending(node.arg))
        return t
    if isinstance(node, ast.ErrorUnionType):
        return [head("errunion", node, spans), opt_tree(node.error, spans), Pending(node.ok)]
    if isinstance(node, ast.FnTypeExpr):
        t = [head("fntype", node, spans)]
        if node.is_extern_c:
            t.append("extern-c")
        ps3: list = ["params"]
        for e in node.params:
            ps3.append(Pending(e))
        if node.variadic:
            ps3.append("...")
        t.append(ps3)
        t.append(opt_tree(node.ret, spans))
        return t
    return "<?unknown-node>"


def main(argv: list[str]) -> int:
    spans = False
    show_tokens = False
    path: str | None = None
    for a in argv:
        if a == "--spans":
            spans = True
        elif a == "--tokens":
            show_tokens = True
        elif a.startswith("-") or path is not None:
            sys.stderr.write("usage: python -m charmi0.parser FILE [--spans] [--tokens]\n")
            return 2
        else:
            path = a
    if path is None:
        sys.stderr.write("usage: python -m charmi0.parser FILE [--spans] [--tokens]\n")
        return 2
    try:
        with open(path, "r", encoding="utf-8", newline="") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        sys.stderr.write(f"error: cannot read `{path}`: {exc}\n")
        return 2
    src = SourceFile(path, text)
    diags = Diagnostics()
    try:
        if show_tokens:
            for line in format_tokens(lex(src, diags)):
                print(line)
        else:
            module = parse(src, diags)
            print(dump(module, spans))
    except TooManyErrors:
        pass
    if diags.items:
        sys.stderr.write(diags.render("human"))
        return 1
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
