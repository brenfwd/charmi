## Macros (raw arguments, splicing, hygiene)

A macro is a comptime function whose result type is written `Tokens` or `Ast(K)`; its call is replaced, in place, by
the code it returns.  The user-facing rules are spec 6.4; this chapter is how sema does it.  The code is in
`charmc/src/sema/`: `macro_body.charmi` (the body checker's side: raw arguments, `quote`), `macro_check.charmi` (the
checker's side: expansion, generated items, the sweep of unread groups), `macro_callee.charmi` and `macro_util.charmi`
(what a call names, splice positions), and the value model and token plumbing in `macros*.charmi`.  Both checkers are
state structs (`Checker`, `BodyChecker`) and these functions take them as `ck` and `bc`.

* **Code values** (`macros.charmi`).  One `Code` arena holds every `Tokens` / `Ast(K)` value the comptime evaluator
  makes: `MTok` (a lexer token id plus its hygiene context), `MGroup` (a delimited or invisible group of trees) and
  `MTokens` (a window of a shared tree list; appending to a list that ends the shared storage is done in place).
  `Tree` is a token or a group id.  Every walk over nested groups uses an explicit stack.
* **Raw arguments** (`check_raw_group`).  An `ast.RawGroup` argument checked against a `comptime Tokens` parameter is
  a meta value of `raw_trees(tokens, ctx)` (balanced groups become `MGroup`s, an unbalanced `(` `[` `)` `]` a plain
  token, all stamped with the caller's hygiene context); against `comptime Ast(K)` it is `parse_tokens` of the tokens
  as `K` (M0001 at the offending token); against anything else it is the group read as a block (`raw_block`, which
  reports the errors the parser kept).  A struct-literal-shaped group whose type names a function whose remaining
  parameter takes code is a macro call (`struct_macro_call`).  Every reading sets `RawGroup.read`; at the end of sema,
  `check_unread_groups` visits the groups no phase read (untaken `comptime if` branches, uninstantiated generics,
  unused comptime functions): the callee is looked up by name only (`sweep_callee`), a block or struct-literal reading
  reports its kept errors, an `Ast(.K)` one its M0001, and a callee that depends on a comptime parameter is left
  alone.  It walks only the items `Module.item_groups` says hold a group.  A token of a group keeps its lexical errors
  in a fragment (`virtual_token`), so parsing it as code fails there with M0001.
* **Expansion** (`expand_macro_call`, wrapped by `expand_call(call, sym, pos, owner, scope)`).  The call is checked as
  a comptime expression in a fresh `BodyChecker` and evaluated once (`finish_comptime`, run under the root expansion's
  `QuotaState`).  The result must be a `Tokens` or an `Ast(K)` whose kind fits the splice position (`ast_kind_fits`);
  anything else is M0001.  It is then charged to the quota (`SPLICE_TOKEN_UNITS` per token plus `SPLICE_UNITS`; the
  quota is the evaluator's step limit), stamped with the expansion's context (`stamp`), parsed for the position
  (`pos` is `"Expr"`, `"Stmts"`, `"Items"` or `"Type"`; `parse_code` re-finds raw groups with `nest_groups`) and given
  real spans and hygiene ids by the `Remapper` (`macros_remap.charmi`).  An expansion beyond `MAX_EXPANSION_TOKENS`
  (4 Mi tokens) is C0002; nesting beyond `MAX_EXPANSION_DEPTH` (128) is M0003 (`report_depth`), and either stops the
  root expansion.  Only a result type written `Tokens` or `Ast(K)` makes a macro (`returns_code`); a `?Tokens`,
  `E!Tokens` or `[N]Tokens` result is an ordinary comptime value, and using it at run time is C0003.  Calls in
  comptime code are values and are never expanded.
* **Where expansion happens.**  Module-level calls first, in `run_phases` (`expand_module_macros`, the modules a
  module imports before it; the generated items are inserted after the call and defined by `define_generated`; a
  callee nothing defines is N0001, `unknown_callee`).  Then, while checking: expressions (`spliced_expr` expands a
  `for` iterable and an index first, so a macro-made range slices), statements and block tails, types
  (`expand_type`, cached per call and scope), and constants (`const_macro_call`, again while the expansion is
  itself a macro call).  Method-position macros (`self` taking `Tokens` or an expression) go through
  `expand_method_call`, and a macro a type's interface supplies through `iface_method_macro`.
* **Records.**  `macros_flat.Expansion` has the id (also the hygiene context `#id`), `gensym` (a context made by
  `std.meta.gensym`, not a call), the macro and its definition span and module, the caller-written call, `parent`,
  `depth`, `root`, `quota` and `stopped`, and `def_owner`, the struct or enum whose body declares the macro.
  `Checker.mac.expansions` holds them and `mac.expanding` is the stack being evaluated, which is how the interpreter's
  `ident_ctx` / `gensym_ctx` give `std.meta.ident` and `gensym` the right context.
* **Spans.**  A node of an expansion has the span of its tokens when the caller wrote all of them (inside
  `Expansion.call`), else the span of the call, with a `diagnostics.ExpansionLink(macro, origin)` naming the macro
  whose `quote` made the origin token (`remap_exp_at`, by the token's context: a token an outer macro passed in is the
  outer macro's).  `Diagnostics.error` adds the origin label and the note ("`std.io.Stdout.println` made this code").
  A span derived from a node's (a keyword, a `?`, a capture name) keeps the link whole.  `@embed_file` resolves a
  macro-made literal against the link's origin file.
* **Hygiene.**  Every identifier a `quote` makes carries the expansion's context; `resolve.hkey(name, hyg)` keys each
  local entry (bindings, comptime parameters, local constants, closure captures and parameters) and `hkey_name` shows
  `tmp#3` as `tmp`.  Name lookups pass the name's hygiene: `lookup_hygienic` looks a macro's free names, in value
  and type positions, up in the macro's module (N0101 for an item the caller may not see) and among the generated
  items.  So `let tmp = $e` in a quote never captures a `tmp` in the caller's argument.  A macro-made `Self` names
  the macro's own struct (`self_owner`, `Expansion.def_owner`) unless it is inside a type the same expansion wrote.  A
  pipeline's topic `_` is hygienic: it refers to the nearest `|>` of its own context.
* **Audit.**  `macro_origin` (a `hir.MacroOrigin`) on a block and a function names the macro whose `quote` wrote an
  `unsafe` keyword
  (by the token's context, so one an outer macro passed through an inner one is the outer's); with
  `HFunction.unsafe_blocks` and `hir.unsafe_sites` it is the input of `charmi audit`.
* **Tools.**  Beside the HIR, sema hands back `run.Tools`: per expansion the call, callee, signature and text
  (`expansion_uses`), and the `raw_token_args` the language server shows.

`charmi debug hir FILE` prints the HIR after expansion.
