## Macros (phase 4f: raw arguments, splicing, hygiene; decisions D-180..D-189)

* **Raw arguments** (`sema.BodyChecker.check_raw_group`): an
  `ast.RawGroup` checked against a `comptime Tokens` parameter is an
  `hir.HMetaValue` of `macros.raw_trees(tokens, ctx)` (explicit stacks;
  balanced groups are `Group`s, unbalanced `(` `[` `)` `]` plain `Punct`s,
  the caller's hygiene context); against `comptime Ast(K)` its
  `macros.parse_tokens` (M0001 at the offending token, label at the group,
  `BodyChecker.raw_param` names the parameter); against anything else its
  block (`raw_block`, reporting the parse's kept errors).  A
  `StructLit.raw` is a macro call when its type names a function whose
  remaining parameter takes code (`Checker.struct_macro_call`).  The
  parser makes the paren-less call `name({ .. })` only of a
  struct-literal-shaped group of ordinary tokens that is no struct literal
  (`Parser.parse_parenless`, `flat_raw_group`; D-190).  Every reading sets
  `RawGroup.read`; at the end of sema, `Checker.check_unread_groups`
  checks the groups of code no phase checked (untaken `comptime if`
  branches, uninstantiated generics, unused comptime fns): the callee is
  looked up by name only (`sweep_callee`), and a block / struct-literal
  reading reports its kept errors, an `Ast(.K)` one its M0001; a callee
  that depends on a comptime parameter is left alone.  It walks only the
  items with a group sema did not read: the parser lists, per item, the
  groups its parse made (`ast.Module.item_groups`, None for a fragment:
  walk every item; phase 7c, it was a tenth of a rebuild).  When the file has
  syntax errors (sema does not run), `parser.parse` reports the
  struct-literal errors of a paren-less `P { .. }` of a `const` the file
  declares (`Parser.report_struct_fallbacks`).  A token of a group keeps
  its lexical errors in a fragment (`macros.virtual_token`), so parsing it
  as code -- `Tokens.parse`, a splice -- fails there (M0001).
* **Expansion** (`Checker.expand_call(call, sym, pos, owner, scope)`):
  the call is checked by a fresh comptime `BodyChecker` over `scope` and
  evaluated once (`finish_comptime`; `Checker.quota_state` hands the root
  expansion's `macros.QuotaState` to `run_comptime`), its `Tokens` /
  `Ast(K)` value charged (`SPLICE_TOKEN_UNITS` per token +
  `SPLICE_UNITS`), stamped with the expansion's context (`macros.stamp`),
  parsed for `pos` ("Expr", "Stmts", "Items", "Type"; `macros.parse_code`
  re-finds raw groups with `lexer.nest_groups`) and given real spans and
  hygiene ids by `macros.Remapper`.  Only a result type written `Tokens` /
  `Ast(K)` makes a macro (`sema.returns_code`); a `?Tokens` / `E!Tokens`
  / `[N]Tokens` result is a comptime-only value (C0003 at run time).
  Callers: `BodyChecker.check_call` (expressions; `spliced_expr` expands
  a `for` iterable and an index first, so a macro-made range slices),
  `block_stmt` / `check_block` (statements, the tail),
  `Checker.expand_type` (types, cached per call and scope),
  `compute_const` (`const_macro_call`: brace-argument forms, again while
  the expansion is one), and `expand_macro_items` (module level, first in
  `run_phases`, the modules a module imports first:
  `expand_module_macros`; generated items inserted after the call and
  defined by `define_generated`; a callee nothing defines is N0001,
  `unknown_callee`).  Calls in comptime code are values, never expanded.
* **Records**: `macros.Expansion` (id = hygiene context `#id`, kind
  "macro" / "gensym", macro, definition span and module, the outermost
  caller-written call, parent, depth, root, the root's quota and
  `stopped`, `def_owner` the struct or enum whose body declares the
  macro), in `Checker.expansions`; `Checker.expanding` is the stack
  being evaluated (`ident_ctx`, `gensym_ctx`: the interpreter's host
  interface for `std.meta.ident` / `gensym`).  M0003 beyond depth 128
  (`report_depth`).
* **Spans** (D-184): a node of an expansion spans its tokens when the
  caller wrote all of them (inside `Expansion.call`), else the call, with
  a `diagnostics.ExpansionLink(macro, origin)` naming the macro whose
  `quote` made the origin token (`Remapper.exp_at`, by the token's
  context: a token an outer macro passed in is the outer macro's);
  `Diagnostics.error` adds the origin label and the note.  A span derived
  from a node's (`kw_span`, a `?`, a capture name) keeps the link whole.
  `@embed_file` resolves a macro-made literal against the link's origin
  file.
* **Hygiene** (D-185, D-190): `resolve.hkey(name, hyg)` keys every local
  entry -- bindings, comptime parameters, local constants, closure
  captures and parameters (`sema.scope_entry`; `resolve.hkey_name` shows
  `tmp#3` as `tmp`); every name lookup of sema passes the name's
  `hygiene`, so `Checker.lookup_name(name, span, hyg)` looks up a
  macro's free names -- in value and type positions -- in the macro's
  module (`lookup_hygienic`, N0101 for an item the caller may not see) and
  among generated items (`Symbol.generated`; a gensym-named item is kept
  under `hkey`, `Symbol.gensym`, its link name spelled with
  `Symbol.link_qual` = `hkey(qual, N)` and its type's members' with
  `types.StructType.link_base`).  A macro-made `Self` names the macro's
  own struct (`Checker.self_owner`, `Expansion.def_owner`) unless it is
  inside a type the same expansion wrote (`StructType.hygiene`).  A
  pipeline's topic `_` is hygienic: `_` refers to the nearest `|>` of its
  context (`ast.Binary.hygiene`, `TopicCtx.hygiene`,
  `BodyChecker.topic_of`).
* **Audit** (D-188): `hir.MacroOrigin` on `HBlock` / `HFunction` -- the
  macro whose `quote` wrote the `unsafe` keyword (by the token's context,
  so one an outer macro passed through an inner one is the outer's) --,
  `HFunction.unsafe_blocks`, and `hir.unsafe_sites(prog)` -- the input of
  Phase 7's `charmi audit`.
* **Tools** (D-189): `HProgram.expansions` (call, callee, signature,
  text) and `raw_token_args` for the language server.

