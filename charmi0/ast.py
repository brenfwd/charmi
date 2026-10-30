"""Untyped AST produced by the parser (spec 2) and consumed by resolve/sema.

The parser covers the *whole* surface grammar of the spec, including syntax
whose semantics arrive in later phases (enums, match, closures, for, defer,
comptime, macros).  Sema reports ``T015`` for constructs not supported yet.

Conventions:

* Every node has ``span`` (the whole construct).  Nodes with a name also have
  ``name_span``.  ``Block.end_span`` is the span of the closing ``}`` -- the
  linearity checker reports end-of-scope errors (L001) there.
* Types are expressions (spec 6): ``&T`` parses as ``Unary("&", T)``,
  ``*T`` as ``Unary("*", T)``, ``*mut T`` as ``PtrType``, ``[N]T`` as
  ``ArrayType``, ``[]T`` as ``SliceType``, ``?T`` as ``OptionalType``,
  ``E!T``/``!T`` as ``ErrorUnionType``, ``fn(A) R`` as ``FnTypeExpr``,
  ``(A, B)`` as ``Tuple``.  Sema decides from context whether an expression
  denotes a type or a value.
* ``while``/``for``/``loop``/``break``/``continue``/``return``/``if``/``match``
  and blocks are expressions (they may appear in expression position, e.g.
  ``Err(e) => return Err((e, x))``).
* Plain classes (not dataclasses with defaults order issues) are avoided:
  every node is a ``@dataclass(eq=False)`` so nodes hash by identity and may be
  used as dict keys by later stages.
"""

from __future__ import annotations

from dataclasses import dataclass, field

from .diagnostics import Span


@dataclass(eq=False)
class Node:
    span: Span


# ---------------------------------------------------------------------------
# Attributes and items


@dataclass(eq=False)
class Attribute(Node):
    """``@name`` or ``@name(args)`` before an item, e.g. ``@link("z")``, ``@repr(c)``,
    ``@recursive(max_depth = 64)``, ``@export("sym")``, ``@not_send``.
    Keyword arguments (``max_depth = 64``) are stored in ``kwargs``.
    ``name`` is stored without the ``@`` (``"link"``); same for ``BuiltinCall``."""

    name: str
    args: list["Expr"] = field(default_factory=list)
    kwargs: list[tuple[str, "Expr"]] = field(default_factory=list)


@dataclass(eq=False)
class Item(Node):
    """``is_pub``: declared ``pub`` (visible everywhere); ``pub_package``:
    declared ``pub(package)`` (visible in the modules of its package
    directory, spec 7.6; decisions D-104) -- at most one of the two is set."""

    is_pub: bool
    attrs: list[Attribute]
    doc: str | None  # concatenated `///` comment text, or None
    pub_package: bool = field(default=False, kw_only=True)


@dataclass(eq=False)
class Param(Node):
    name: str
    name_span: Span
    ty: "Expr"
    is_comptime: bool = False


@dataclass(eq=False)
class FnDecl(Item):
    name: str
    name_span: Span
    params: list[Param]
    ret: "Expr | None"  # None means void
    body: "Block | None"  # None for extern fns
    is_unsafe: bool = False
    is_extern: bool = False
    is_variadic: bool = False  # trailing `...` in params (extern only)
    abi: str | None = None  # "c" for extern fns


@dataclass(eq=False)
class ConstDecl(Item):
    name: str
    name_span: Span
    ty: "Expr | None"
    value: "Expr"


@dataclass(eq=False)
class ImportDecl(Item):
    """``import net.http.client`` -> path=["net","http","client"];
    ``import net.http.*`` -> the same path without ``*`` and ``star`` True
    (spec 7.6).  ``seg_spans[i]`` is the span of ``path[i]``; ``alias_span``
    that of the ``as`` name.  ``import ./util`` / ``import ../x`` still
    parse (``relative`` True, ``../`` segments kept as "..") so that
    resolve can reject them with a help naming the absolute path
    (decisions D-103)."""

    path: list[str]
    relative: bool
    alias: str | None
    star: bool = False
    seg_spans: list[Span] = field(default_factory=list)
    alias_span: Span | None = None


@dataclass(eq=False)
class ExternBlock(Item):
    abi: str
    fns: list[FnDecl]


@dataclass(eq=False)
class TestDecl(Item):
    """``test "name" { ... }`` (phase 5)."""

    name: str
    body: "Block"


@dataclass(eq=False)
class ComptimeItem(Item):
    """Module-level ``comptime { ... }`` block."""

    body: "Block"


@dataclass(eq=False)
class MacroItem(Item):
    """A module-level macro invocation (phase 4): an ``Expr`` in item position."""

    expr: "Expr"


@dataclass(eq=False)
class Module(Node):
    path: str
    items: list[Item]
    # Attributes not followed by any item (module-level directives such as a
    # trailing ``@link("z")``, decisions D-041).  Collect ``@link`` from here
    # *and* from every item's ``attrs``.
    attrs: list[Attribute] = field(default_factory=list)
    # ``package net.http`` (spec 7.6): the dotted path, or None without a
    # package line; ``package_span`` covers the whole declaration and
    # ``package_seg_spans`` each segment (decisions D-102).
    package: list[str] | None = None
    package_span: Span | None = None
    package_seg_spans: list[Span] = field(default_factory=list)


# ---------------------------------------------------------------------------
# Expressions


@dataclass(eq=False)
class Expr(Node):
    pass


@dataclass(eq=False)
class IntLit(Expr):
    value: int
    suffix: str | None = None  # "u8", "i32", "usize", ...


@dataclass(eq=False)
class FloatLit(Expr):
    value: float
    suffix: str | None = None
    # The literal as written, without `_` and suffix (`"1.5e10"`), so sema
    # can round it exactly to `f32` (decisions D-056); "" if unknown.
    text: str = ""


@dataclass(eq=False)
class StrLit(Expr):
    value: bytes  # decoded UTF-8 bytes, escapes processed, no NUL terminator
    is_raw: bool = False  # multiline `\\` raw string


@dataclass(eq=False)
class CharLit(Expr):
    value: int  # Unicode scalar for 'a', byte value for b'a'
    is_byte: bool = False


@dataclass(eq=False)
class BoolLit(Expr):
    value: bool


@dataclass(eq=False)
class NullLit(Expr):
    pass


@dataclass(eq=False)
class Name(Expr):
    ident: str
    # Hygiene context for macro-generated identifiers (phase 4); 0 = user code.
    hygiene: int = 0


@dataclass(eq=False)
class DotName(Expr):
    """Leading-dot enum literal / anonymous tuple: ``.Expr`` in ``Ast(.Expr)``,
    or ``.{a, b}`` (``elems`` set) in ``fmt("{}", .{a, b})``."""

    ident: str | None
    elems: list["Expr"] | None = None


@dataclass(eq=False)
class Field(Expr):
    """``base.name``; tuple fields use the digit string (``t.0`` -> name "0").
    ``line_start``: the ``.`` began a line (it still continues ``base``,
    decisions D-002); sema's diagnostics mention that a ``.Variant``
    shorthand cannot start a line (D-067)."""

    base: Expr
    name: str
    name_span: Span
    line_start: bool = False


@dataclass(eq=False)
class Index(Expr):
    base: Expr
    index: Expr


@dataclass(eq=False)
class SliceExpr(Expr):
    """``base[lo..hi]`` (either bound may be None)."""

    base: Expr
    lo: Expr | None
    hi: Expr | None


@dataclass(eq=False)
class RawGroup(Expr):
    """A raw ``{ ... }`` token tree in call-argument position (phase 4).
    ``tokens`` is the list of lexer tokens between the braces."""

    tokens: list


@dataclass(eq=False)
class Call(Expr):
    callee: Expr
    args: list[Expr]
    # True if the last argument was written as a trailing brace group
    # after the closing paren: `html() { ... }`.
    trailing_group: bool = False


@dataclass(eq=False)
class BuiltinCall(Expr):
    """``@This()``, ``@compile_error(msg)``, ``@bit_cast(x)``, ``@set_eval_quota(n)``..."""

    name: str
    args: list[Expr]
    kwargs: list[tuple[str, Expr]] = field(default_factory=list)


@dataclass(eq=False)
class Unary(Expr):
    """op in {"-", "not", "~", "&", "&mut", "*", "try"}."""

    op: str
    operand: Expr


@dataclass(eq=False)
class Try(Expr):
    """Postfix ``expr?``."""

    operand: Expr


@dataclass(eq=False)
class Binary(Expr):
    """op in {"*","/","%","*%","+","-","+%","-%","<<",">>","&","^","|",
    "==","!=","<","<=",">",">=","and","or","..","**","??","|>"}.
    (``**`` is array repetition: ``[0] ** 4096``; ``??`` the option
    default ``opt ?? alt``, spec 5.1, decisions D-111; ``|>`` the pipeline
    ``lhs |> rhs``, whose ``rhs`` refers to the value of ``lhs`` as ``_`` --
    an ordinary ``Name`` -- spec 2 "Pipelines", decisions D-133.)"""

    op: str
    lhs: Expr
    rhs: Expr
    op_span: Span | None = None


@dataclass(eq=False)
class Cast(Expr):
    """``expr as Type``.  Binds tighter than ``*``/``/``, looser than prefix ops."""

    expr: Expr
    ty: Expr


@dataclass(eq=False)
class StructLit(Expr):
    """``Type { a: x, b }``.  Shorthand ``b`` stores ``Name("b")`` as the value."""

    ty: Expr
    fields: list["FieldInit"]


@dataclass(eq=False)
class FieldInit(Node):
    name: str
    name_span: Span
    value: Expr


@dataclass(eq=False)
class ArrayLit(Expr):
    elems: list[Expr]


@dataclass(eq=False)
class Tuple(Expr):
    """``(a, b)`` or ``(a,)``; ``()`` is not valid (use ``{}`` for void)."""

    elems: list[Expr]


@dataclass(eq=False)
class Paren(Expr):
    """``(expr)``; kept so struct-literal-in-head rules and spans are exact.
    ``invisible``: made by a fragment parse for the invisible group of an
    ``Ast(.Expr)`` / ``Ast(.Type)`` splice (phase 4e, decisions D-174),
    never by source text."""

    inner: Expr
    invisible: bool = False


@dataclass(eq=False)
class Block(Expr):
    stmts: list["Stmt"]
    tail: Expr | None
    end_span: Span  # the closing `}`
    is_unsafe: bool = False
    is_comptime: bool = False


@dataclass(eq=False)
class If(Expr):
    cond: Expr
    then: Block
    else_: "Block | If | None"
    is_comptime: bool = False


@dataclass(eq=False)
class MatchArm(Node):
    pattern: "Pattern"
    body: Expr


@dataclass(eq=False)
class Match(Expr):
    scrutinee: Expr
    arms: list[MatchArm]


@dataclass(eq=False)
class While(Expr):
    cond: Expr
    body: Block


@dataclass(eq=False)
class For(Expr):
    pattern: "Pattern"
    iter: Expr
    body: Block
    is_comptime: bool = False  # `comptime for` / `inline for`


@dataclass(eq=False)
class Loop(Expr):
    body: Block


@dataclass(eq=False)
class Break(Expr):
    value: Expr | None


@dataclass(eq=False)
class Continue(Expr):
    pass


@dataclass(eq=False)
class Return(Expr):
    value: Expr | None
    # True if `value` is None only because the next token, which could start
    # an expression, is on the next line (D-038); sema mentions the rule.
    value_on_next_line: bool = False


@dataclass(eq=False)
class Capture(Node):
    """A closure capture: mode in {"move", "ref", "mut"} for ``x``, ``&x``, ``&mut x``."""

    name: str
    mode: str


@dataclass(eq=False)
class Closure(Expr):
    """``fn |captures| (params) Ret { body }``."""

    captures: list[Capture]
    params: list[Param]
    ret: Expr | None
    body: Block


@dataclass(eq=False)
class Quote(Expr):
    """``quote { ... }`` (spec 6.4; phase 4e, decisions D-172): a template.
    ``parts`` are ``QuoteTok`` / ``QuoteGroup`` / ``QuoteSplice`` /
    ``QuoteRepeat`` nodes in source order; ``open_span`` / ``close_span``
    the quote's own braces."""

    parts: list["QuotePart"]
    open_span: Span
    close_span: Span


@dataclass(eq=False)
class QuotePart(Node):
    """A part of a ``quote`` template (phase 4e)."""


@dataclass(eq=False)
class QuoteTok(QuotePart):
    """One literal token (a ``lexer.Token``; ``$$`` is one ``$`` token
    spanning both characters).  String and char literals are opaque: no
    splicing inside them."""

    tok: object


@dataclass(eq=False)
class QuoteGroup(QuotePart):
    """A balanced ``(...)`` / ``[...]`` / ``{...}``: ``delim`` "Paren",
    "Bracket" or "Brace"; ``open_tok`` / ``close_tok`` the delimiters'
    lexer tokens.  ``\\{`` / ``\\}`` are plain ``QuoteTok`` s."""

    delim: str
    parts: list[QuotePart]
    open_tok: object
    close_tok: object


@dataclass(eq=False)
class QuoteSplice(QuotePart):
    """``$path``: ``expr`` is the path as ordinary AST -- an ``ast.Name``
    followed by ``.IDENT`` / ``.INT`` steps (``ast.Field``), so resolve,
    sema and the language server walk it; ``span`` covers the ``$`` too;
    ``nl_before``: the ``$`` starts a line (the spliced code does, for the
    newline rules of a later ``parse``)."""

    expr: Expr
    nl_before: bool = False


@dataclass(eq=False)
class QuoteRepeat(QuotePart):
    """``$( ... )*``: ``parts`` repeated once per element of the comptime
    slices its splices name; ``span`` covers ``$(`` to ``)*``,
    ``open_span`` the ``$(`` and ``close_span`` the ``)*``."""

    parts: list[QuotePart]
    open_span: Span
    close_span: Span


# Type expressions -----------------------------------------------------------


@dataclass(eq=False)
class FieldDecl(Node):
    """A struct/union field; ``is_pub`` / ``pub_package`` as for ``Item``."""

    name: str
    name_span: Span
    ty: Expr
    is_pub: bool = False
    pub_package: bool = False


@dataclass(eq=False)
class StructType(Expr):
    """``[pub destructure | pub(package) destructure] [linear] struct { ... }``.
    ``pub_destructure``: code outside the defining module may destructure
    the type and move its linear fields out (spec 4.1 rule 4, 7.3;
    decisions D-087); ``package_destructure``: the same, but only for the
    modules of its package directory (spec 7.6; decisions D-104)."""

    fields: list[FieldDecl]
    decls: list[Item]  # FnDecl / ConstDecl inside the body
    is_linear: bool = False
    attrs: list[Attribute] = field(default_factory=list)
    pub_destructure: bool = False
    package_destructure: bool = False


@dataclass(eq=False)
class VariantDecl(Node):
    name: str
    name_span: Span
    payload: Expr | None


@dataclass(eq=False)
class EnumType(Expr):
    """``[pub destructure | pub(package) destructure] [linear] enum [(Tag)]
    { ... }`` (``pub_destructure`` / ``package_destructure``: see
    ``StructType``)."""

    tag_ty: Expr | None
    variants: list[VariantDecl]
    decls: list[Item]
    is_linear: bool = False
    attrs: list[Attribute] = field(default_factory=list)  # `@repr(c) enum(u8) {...}`
    pub_destructure: bool = False
    package_destructure: bool = False


@dataclass(eq=False)
class UnionType(Expr):
    fields: list[FieldDecl]
    decls: list[Item]
    attrs: list[Attribute] = field(default_factory=list)  # `@repr(c) union {...}`


@dataclass(eq=False)
class PtrType(Expr):
    """``*mut T`` (``*T`` parses as ``Unary("*", T)``)."""

    pointee: Expr
    mut: bool


@dataclass(eq=False)
class ArrayType(Expr):
    length: Expr
    elem: Expr


@dataclass(eq=False)
class SliceType(Expr):
    elem: Expr
    mut: bool = False


@dataclass(eq=False)
class OptionalType(Expr):
    inner: Expr


@dataclass(eq=False)
class ErrorUnionType(Expr):
    """``E!T`` (error=E) or ``!T`` (error=None, inferred set)."""

    error: Expr | None
    ok: Expr


@dataclass(eq=False)
class FnTypeExpr(Expr):
    params: list[Expr]
    ret: Expr | None
    is_extern_c: bool = False
    variadic: bool = False


# ---------------------------------------------------------------------------
# Statements


@dataclass(eq=False)
class Stmt(Node):
    pass


@dataclass(eq=False)
class Let(Stmt):
    pattern: "Pattern"
    ty: Expr | None
    value: Expr


@dataclass(eq=False)
class Var(Stmt):
    name: str
    name_span: Span
    ty: Expr | None
    value: Expr


@dataclass(eq=False)
class Assign(Stmt):
    """op in {"=", "+=", "-=", "*=", "&=", "|=", "^="}."""

    target: Expr
    op: str
    value: Expr
    op_span: Span | None = None  # the operator token (P001 on `+=` points here)


@dataclass(eq=False)
class ExprStmt(Stmt):
    expr: Expr


@dataclass(eq=False)
class Defer(Stmt):
    body: Block


@dataclass(eq=False)
class ConstStmt(Stmt):
    """A ``const`` declaration inside a block (allowed for convenience)."""

    decl: ConstDecl


# ---------------------------------------------------------------------------
# Patterns


@dataclass(eq=False)
class Pattern(Node):
    pass


@dataclass(eq=False)
class WildPat(Pattern):
    pass


@dataclass(eq=False)
class BindPat(Pattern):
    name: str
    hygiene: int = 0


@dataclass(eq=False)
class LitPat(Pattern):
    value: Expr  # IntLit / CharLit / BoolLit / StrLit / negative IntLit


@dataclass(eq=False)
class EnumPat(Pattern):
    """``Some(x)``, ``Ok(0)``, ``Color.Red`` (sub=None).  ``path`` is a Name/Field chain."""

    path: Expr
    sub: Pattern | None


@dataclass(eq=False)
class FieldPat(Node):
    name: str
    name_span: Span
    pattern: Pattern  # shorthand `{ id }` stores BindPat("id")


@dataclass(eq=False)
class StructPat(Pattern):
    path: Expr
    fields: list[FieldPat]
    has_rest: bool = False  # trailing `..`


@dataclass(eq=False)
class TuplePat(Pattern):
    elems: list[Pattern]


@dataclass(eq=False)
class OrPat(Pattern):
    alts: list[Pattern]
