## Parser

`frontend.parser` (`charmc/src/frontend/parser.charmi` and `parser/*.charmi`) turns a token list into the untyped AST of
`frontend/ast.charmi`.  It is recursive descent for items, statements and patterns and Pratt parsing for binary
operators; each method is a free function over `p: &mut Parser`.  The parser owns the compile's `Ast` arena,
`Diagnostics` and `TokenArena` while it runs (`parser.init` takes them, `Parser.done` gives them back as `Parts`), so
the `&mut` functions receive a struct that holds no references.

### The AST

One `Ast` arena holds the nodes of every module of a compile, because macro fragments are spliced across modules and
later stages need ids that are unique in the compile.  A node is `Node { span, kind }`; `Kind` has one variant per
concrete node, its payload a struct (`Call`, `Binary`, `If`, ...).  A child is a `NodeId`, an optional child a
`?NodeId`, a child list a `Range` of `Ast.ids`.  Identifiers are `Sym`s of the compile's interner; other strings (doc
comments, literal bytes) are `Text`s of the pool.  Fields a later stage sets (`Call.expansion`, `RawGroup.block`,
`MacroItem.expanded`) are plain mutable fields reached through `Ast.get_mut`.  The AST never contains error nodes: a
failed construct is dropped at the recovery point.

`charmi debug ast FILE` prints the tree as S-expressions (`frontend/astprint.charmi`) and `charmi debug tokens FILE`
the tokens.

`parse` also records on `ast.Module` which names the file spells: `prelude_names` (a bit per prelude name the file
mentions), `names_env`, `names_embed_dir` and `names_units`.  Resolve uses them to load the standard-library modules the
file needs without an `import` (`std.env`, `std.embed`, `std.units`, the prelude's modules).

### Errors and recovery

A syntax error is reported once (S0001 for an unexpected token, S0002 for an unclosed delimiter, S0101 for a construct
in the wrong place) and unwinds to a recovery point: a module item, a block statement, a member, a `match` arm, an
`extern` function or a silent parse.  `PErr` joins that `Syntax` outcome with `Abort`'s variants; only `Syntax` is
caught at a recovery point.  S0002 points at the innermost unclosed delimiter.  In a file with more `{` than `}`, an
item start in column 1 closes every open block, `match` or member body (`at_resync`, `close_body`): one S0002 names the
unclosed `{` (the one whose `}` was misindented, else the innermost) and the later items parse as usual.

The parser nests at most `MAX_NESTING` (256) levels of blocks, expressions, types, patterns and operator chains; one
more
is I0102.  The environment variable `CHARMI_MAX_NESTING` overrides the limit.  The recursive functions carry
`@recursive(max_depth = 272)`, so this limit is always reached first.

### Expressions

Precedence follows the spec's operator table (`binary_bp`).  From lowest: `..` / `..=` (non-associative), `|>`, `??`,
`or`, `and`, comparisons, `|`, `^`, `&`, shifts, `+ - +% -%`, `* / % *% **`; `as` binds just below the prefix
operators.  `|>` is left-associative, `??` right-associative.  `!` (error union) binds like a postfix type operator:
`E!T` is an `ErrorUnionType`.  In prefix position the token `??` is two option types (`??T`), and a binary `??` followed
by a token that cannot start an expression is S0001 at the `??` with a help naming `(x?)?` (`check_coalesce_rhs`).

Newline rules.  The grammar is newline-insensitive except where a token at the start of a line is ambiguous (and only
outside `(...)` and `[...]`): a `(` or `[` with `nl_before` is not a call or index, a `{` with `nl_before` does not
start a struct literal, and `-`, `*`, `**`, `&` with `nl_before` start a new statement (`newline_breaking`).  `??`,
`|>` and a `.name` at the start of a line continue the previous expression; `ast.Field.line_start` records the `.name`
case so sema can explain that a `.Variant` shorthand cannot start a line.  `return` and `break` operands must start on
the same line.

Struct literals are not allowed in an `if`, `while`, `match` or `for` head or in a function's return-type position
unless parenthesized (`no_struct`); there, `break` and `return` take no value starting with `{`, which is the body.  A
`for` head that is a range with a bare block as its upper bound and no `{` after it (`for i in 0.. { .. }`) is S0001 at
the `..`: the block is taken as the body (`parse_head_and_block`).  The last expression statement of a block is the
block's `tail`.  `comptime expr` is a comptime `Block`.  An attribute with no following item goes to `Module.attrs`.

### Raw groups

`parse` flattens `Group` tokens back into their braces and inner tokens (`flatten_groups`; a token of a group keeps its
lexical errors, reported when `advance` consumes it), so wherever the grammar wants an ordinary `{` the tokens parse as
they would without grouping.  A raw group that is a whole call argument (a `,` or `)` follows) is `ast.RawGroup`
(`take_raw_group`): its tokens and braces, a block parse of them made silently (`silent_begin` / `silent_end`, a
scratch sink) and that parse's errors, which sema reports only if the callee reads the group as a block.  A group on
the same line after a call, a name or a path (`parse_group_after`, not in a `no_struct` head or a type position) is a
struct literal with `raw` set when it has that shape and parses as one, else a call whose last argument is the group
(`trailing_group`).  The paren-less call `name({ .. })` is made only of a struct-literal-shaped group of ordinary
tokens that is not a struct literal (`parse_parenless`).  `Module.item_groups` lists, per item, the `RawGroup`s its
parse made, so sema walks only items with groups it has not read.  When the file has syntax errors sema does not run,
so `parse` itself reports the struct-literal errors of a paren-less `P { .. }` of a `const` the file declares
(`report_struct_fallbacks`).  `pub` before a module-level macro call is S0101.

### `quote` and fragments

`quote { ... }` (`parse_quote`) is `ast.Quote` with a template in `Quote.parts`: `QuoteTok` (one token; `$$` is one
`$` token), `QuoteGroup` (a balanced group with its delimiter tokens and inner parts), `QuoteSplice` (`$` and a greedy
path `Name { .IDENT | .INT }`, parsed as an ordinary expression) and `QuoteRepeat` (`$( ... )*`).  `parse_quote_dollar`
reports S0001 at the `$` for anything else after it and for `$( ... )` without `*`; `closes_enclosing` tells an
unclosed delimiter (S0002 at it) from a stray closer (S0001).

`parse_fragment(p, kind)` parses exactly one `FragKind` (`Expr`, `Type`, `Pattern`, `Block`, `Stmt`, `Item`, and `Stmts`
and `Items` for block contents and module items) from a token list, and fails on a trailing token.  Macro expansion
uses it (see "Macros").  A parenthesis with `Token.invisible` (an `Ast(K)` splice) is never call parentheses in
`parse_postfix`, and `is_struct_lit_type` looks through it, so `$P { x: 1 }` is a struct literal.

### Items and types

- `package a.b` is accepted only as the first item (`Module.package_`, `package_span`, `package_seg_spans`); elsewhere
  it is S0101.  `parse_visibility` reads `pub` or `pub(package)` before items, struct members and extern functions;
  `pub destructure` and `pub(package) destructure` are type prefixes.
- An import path is identifiers joined by `.`, optionally ending in `.*` (no alias allowed), with a span per segment;
  relative `./` and `../` paths still parse so that resolve can reject them with N0201 and a help.
- `interface { ... }` (`parse_interface_type`) is `InterfaceType(embeds, decls, attrs)`.  A member is a function
  signature with an optional body (a default method), a `const NAME [: T] [= value]`, or an embedded interface; members
  are separated by `,` or a newline.  A field, `pub` or an attribute on a member is S0001.  A body-less `fn` elsewhere
  is S0001 at its name, except an `@intrinsic` one.
- `dyn [&] I` (`parse_dyn`, also `linear dyn`) is `DynType`; a same-line `( arg )` after it is `DynConvert`.  It is a
  primary, so postfix operators apply (`[3]dyn &I`, `?dyn I`).  `dyn &I(e)`, no or several arguments, a missing
  interface and `dyn &mut I` are S0001 with a help.
- `test "name" { ... }` (`parse_test_decl`) is `ast.TestDecl`, never `pub` and without attributes: `pub`, an attribute,
  or a raw, empty or control-character name is S0101 without aborting the item.  A test inside a body is S0101.
