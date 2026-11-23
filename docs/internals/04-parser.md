## Parser

Recursive descent for items/statements, Pratt for expressions, precedence per
spec §2 plus: `as` binds just below prefix operators (level 2.5), `..` is the
lowest (below `or`), non-associative. `|>` (level 13, phase 2.3, D-133)
binds between `..` and `??` and is left-associative (`ast.Binary` op
`"|>"`; `_` is an ordinary `ast.Name`). `??` (level 12, phase 2.2, D-111) binds
between `|>` and `or` and is right-associative (`ast.Binary` op `"??"`); in
prefix position the `??` token is two option types (`??T`, like `**p`), and a
binary `??` followed by a token that cannot start an expression is S0001 at
the `??` with a help naming `(x?)?` (`Parser.check_coalesce_rhs`). In an
`if`/`while`/`match`/`for` head (`no_struct`), `break` / `return` take no
value starting with `{`: the `{` is the body (`while o ?? break {`, D-112).
`!` (error union) binds like a postfix type operator: after parsing a postfix
expression, `E!T` is `ErrorUnionType`.

Newline rules (the grammar is newline-insensitive, but a few tokens are
ambiguous at the start of a line, see decisions D-002): a `(` or `[` with
`nl_before` does not continue the previous expression as a call/index, a
`{` with `nl_before` does not start a struct literal, and a `-`, `*`, `&`
with `nl_before` starts a new statement rather than continuing a binary
expression (`??` and `|>` are not among them: at the start of a line they
continue, D-111, D-133).  A `.name` at the start of a line still continues the previous
expression; `ast.Field.line_start` records it so sema's errors can explain
that a `.Variant` shorthand cannot start a line there (D-075).

Struct literals are not allowed in `if`/`while`/`match`/`for` heads or in a
function's return-type position unless parenthesized.  An `if`/`while`/`for`
head that is a range with a bare block as its upper bound and no `{` after it
was an open range whose body became the bound (`for i in 0.. { ... }`): S0001
at the `..`, and the block is the body (`parse_head_and_block`, D-083).

The last expression statement of a block (if not followed by `}`-less
statements) becomes the block's `tail`.

Refinements (decisions D-038..D-042): the newline rules apply only outside
`(...)`/`[...]`; `return`/`break` operands must start on the same line;
struct-literal vs block and array-literal vs array-type disambiguation;
`comptime expr` is a comptime `Block`; attributes with no following item go
to `Module.attrs`; S0002 points at the innermost unclosed delimiter. The AST
never contains error nodes: a failed construct is dropped at the recovery
point.  In a file with more `{` than `}`, an item start in column 1 closes every open
block, `match` or member body (`at_resync` / `close_body`, D-3150): one S0002 names the unclosed `{` (the one
whose `}` was misindented, else the innermost) and the later items parse as usual.  Debug dump: `charmc check
--emit-ast FILE` / `--emit-tokens FILE`.

Phase 4f (D-180, D-181): `Parser.__init__` flattens `group` tokens back
(`flatten_groups`: the braces and inner tokens, `group_end` / `group_tok`
by flat index, `deferred_at` the lexical errors `advance` reports when it
consumes a token, rule-6 `invalid` tokens dropped).  Where the grammar needs
an ordinary `{` the tokens parse exactly as before.  A raw group that is a
whole call argument (`,` / `)` after it) is `take_raw_group` ->
`ast.RawGroup` (tokens, braces, its block parse made silently --
`silent_begin` / `silent_end`, a scratch sink -- and that parse's errors);
a same-line group after a call, a name or a path (`parse_group_after`, not
in `no_struct` heads or type positions) is a struct literal with `raw` set
when it has the D-039 shape and parses as one, else a call
(`trailing_group`, `paren_less`) whose last argument is the group
(`struct_errors` keeps the failed struct-literal parse's diagnostics).
`pub` before a module-level macro call is S0101.  `parse_fragment`'s
"Stmts" / "Items" (`parse_fragment_stmts` / `parse_fragment_items`) read
block contents / items up to the end.

Phase 4e (D-172): `quote { ... }` is `Parser.parse_quote`, a template in
`ast.Quote.parts` -- `QuoteTok` (one lexer token; `$$` is one `$` token over
both characters), `QuoteGroup` (a balanced group: `delim`, both delimiter
tokens, inner parts; `parse_quote_parts` recurses), `QuoteSplice` (`$` and a
greedy path `Name { .IDENT | .INT }` as ordinary AST, `nl_before` of the
`$`), `QuoteRepeat` (`$( ... )*`, `open_span` / `close_span`).
`parse_quote_dollar` reports S0001 at the `$` for anything else after it and
for `$( ... )` without `*`; `closes_enclosing` (delimiters from
`quote_base`, the quote's own `{`, up) tells an unclosed delimiter (S0002 at
it) from a stray closer (S0001).  `parse_fragment` (D-175) runs one `K`
parse on a token list and fails on a trailing token ("unexpected ... after
the expression"; an invisible parenthesis reads as the token after it).
An invisible parenthesis (`Token.invisible`, an `Ast(K)` splice) is never
call parentheses in `parse_postfix`, and `is_struct_lit_type` looks
through it, so `$P { x: 1 }` is a struct literal (D-179).  A function declared with `@intrinsic` may omit its body
(`has_attr`, D-173).

Phase 4g (D-191): `interface { ... }` is `Parser.parse_interface_type`
(from `parse_primary`, and after attributes through `is_type_decl_start`):
`ast.InterfaceType(embeds, decls, attrs)`.  `parse_interface_member` reads
a member -- `parse_interface_fn` (a signature whose return type starts on
its line, `extern_ret_follows`, then an optional body: a default method),
`parse_interface_const` (`const NAME [: T] [= value]`; `ConstDecl.value`
None for a required constant), or any expression (an embedded interface)
-- and `interface_separator` wants `,` or a newline; a field, `pub` or an
attribute on a member is S0001 with recovery at the member
(`attrs_before_member_ahead` tells attributes from a builtin call).  A
body-less `fn` elsewhere is S0001 at its name.

Phase 4h (D-200): `dyn` is `Parser.parse_dyn` (from `parse_primary`;
`linear dyn` too): `dyn [&] (path | "(" expr ")")` is `ast.DynType`
(`shared` for `&`, `linear`), with a same-line `( arg )` after it
`ast.DynConvert`.  A primary, so postfix operators apply to the view.
S0001 with a help for `dyn &I(e)`, no or several arguments, a missing
interface (at the `dyn` when nothing follows on its line) and `dyn &mut`.
`can_start_expr` / `starts_type` accept `dyn` (`[3]dyn &I`, `?dyn I`).
The dump prints `(dyn & Shape)` / `(dyn-convert Writer (&mut f))`.

Phase 5a (D-210): `test "name" { ... }` is `Parser.parse_test_decl`
(after the visibility and attributes `parse_item` read): `ast.TestDecl`
(`name` decoded, `name_span` the literal, `doc`), never `pub` and without
attributes -- S0101 for `pub` / `pub(package)`, each attribute, a raw,
empty or control-character name, without aborting the item; a test in a
body stays `parse_stmt`'s S0101.

Phase 2.1 (D-102..D-104): `package a.b` is parsed only as the first item
(`Module.package`, `package_span`, `package_seg_spans`; elsewhere S0101);
`Parser.parse_visibility` reads `pub` / `pub(package)` before items, struct
members and extern fns (`Item.pub_package` -- a keyword-only dataclass
field, so every item class has it -- and `FieldDecl.pub_package`);
`pub_destructure_len` recognizes the `pub destructure` / `pub(package)
destructure` type prefixes (`StructType/EnumType.package_destructure`).
An import path is identifiers joined by `.`, optionally ending in `.*`
(`ImportDecl.star`, no alias allowed), with `seg_spans` per segment and
`alias_span`; relative `./` / `../` paths still parse (`relative`) so that
resolve can reject them with a helpful N0201.

