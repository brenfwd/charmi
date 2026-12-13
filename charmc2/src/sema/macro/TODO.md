# sema/macro/: macros

Layer 5.  Depends on: layers 0-4, `syntax` (the parser, re-entered on expansions), `interp`, `sema/query`,
`sema/consteval`, `sema/resolve`.  Milestone 3.  Specification: section 6.4; inventory sections 1.10 and 9.5.

A macro is a compile-time function that takes or returns code.  Expansion is: check and lower the macro like
any function, run it in the interpreter with the call's arguments as code values, parse what it returns, and
check the result in place of the call.

## Owns

- The `expansion(call site)` query: the syntax the call expands to, as a new tree with its **hygiene context**,
  and the mapping from expanded positions back to the macro definition and the call (for diagnostics, debug
  information and tools).  Expansions are cached by the call's tokens and the macro's identity.
- **Code values**: `Tokens` (tokens and delimited groups with spans and hygiene) and `Ast(K)` for each kind;
  the operations the specification gives them; `quote` with splices and repetition; `meta.ident`,
  `meta.gensym`, `meta.lit` and the node constructors.  These are frozen compile-time values like any other.
- **Arguments**: a brace argument is passed raw, parsed as a kind, or checked as a block, depending on the
  parameter (which is why the lexer has a raw-group mode); variadic code parameters; method macros (chosen
  after the receiver's type is known, through the `member` query).
- **Where expansions go**: expression, statement, item, type and pattern positions; item-level expansions feed
  `module_items`.
- **Hygiene**: identifiers written in a quote resolve in the macro definition's scope; identifiers from
  arguments in the caller's; generated names never capture.  Implemented by tagging each identifier token with
  its context; `index/` and `resolve/` honour the tags.
- Limits: expansion depth; the cases where macros are not expanded (the specification lists them).
- `unsafe` inside expansions is attributed to the macro's definition, for the audit.

## Invariants

- An expansion is a pure function of the macro's code and the argument tokens.
- A diagnostic inside expanded code points at user code where the specification says so, with a note naming
  the macro.

## Acceptance

- Fixtures: each argument form, each splice form, hygiene (a macro that declares a temporary named like a
  caller's variable; a macro that refers to an item of its own module), method macros, item-level macros,
  depth limits, each diagnostic of the macro family.
- The standard library's macros (`println`, `fmt` and the others the std inventory lists) expand and check;
  their format-string diagnostics match the corpus.
- The reject and run cases of the macro family.

## Status (piece 5)

Done: the `expansion` query (`expand`), run by its own small evaluator (`eval`) over code, string,
integer, bool and list values (`value`, `env`); `quote` with `$x`, `$( .. )*`, `$$` (`template`);
parenthesising of a non-operand splice (`splice`); hygiene by marks on the text (`code` runs,
`fragment.token_marks`); a macro call `m(args..)` in `sema/body/macro_call` (arity, M0003 depth,
Expr then Stmts reading, `Cx.check_expansion`); caller names in arguments resolve at the call
(`Cx.binding`, `Cx.module_of`); `@compile_error` is C0005 at the macro.

## Left

- **The interpreter route.**  `interp` has no code values (`types.key.ValueKey` has no code kind, `lower`
  has no `quote`, `consteval` evaluates part of the language), so `eval` runs a macro's syntax itself.  It
  supports `quote`, `let`, `return`, `if` / `comptime if`, `args.len`, indexing and slicing of the variadic
  tail, `meta.ident|gensym|lit`, calls of other macro functions, `@compile_error`, and integer, string and
  bool operators; anything else is `unimplemented`.  The std macros (`fmt`, `println`, `writer_call`) need
  `for`, `comptime if` on types and `format.width_names`: they wait for code values in `interp`; then
  `eval` and `value` go away and `expand` calls the interpreter.
- `@compile_error_at` and C0005 at the caller's tokens: `Expanded` carries one `failed` flag, no error list.
- M0001 for a brace argument parsed as `Ast(K)`, M0002 and M0005; brace calls `m { .. }` and `x.m { .. }`
  (M0007), method macros (`comptime self: Ast(.Expr)`), `Take.Literal` and `Take.Items` arguments.
- Item, type and pattern positions; item-level expansions into `module_items` (`sema/decl`).
- A repetition inside a repetition (`template.emit_inner`); `meta` node constructors.
- A syntax error in an expansion is M0001 at the call (the spec names no code for it).
- `unsafe` in an expansion attributed to the macro for the audit; generic macros.
- Stack: `Eval` depth limits (`CALL_DEPTH`, `EXPRESSION_DEPTH`) are small because the compute runs
  inside `Db.descend` (P0202 on the 1 MiB job stack); an interpreter on its own segment lifts them.
- The tree of an expansion lives in the check's scratch arena (`Opened.into_arena`, one `unsafe`): a
  checker's source frame outlives the call that made it.
- A macro's own body is not type-checked: `sema.body.job` skips a function with `is_macro` (the checker
  has no `quote`, code types or `meta`); with code values in `interp` it is checked and run like any function.
