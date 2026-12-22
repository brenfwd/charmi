# sema/macro/: macros

Layer 5.  Depends on: layers 0-4, `syntax` (the parser, re-entered on expansions), `interp`, `sema/query`,
`sema/consteval`, `sema/resolve`, `sema/tyexpr` (what a type body closes over).  Milestone 3.  Specification: section 6.4; inventory sections 1.10 and 9.5.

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

Done: the `expansion` query (`expand`) runs the macro's lowered body in the interpreter
(`consteval.evaluate_call`, `MetaHost` answering the code operations).  `sema/body` checks a macro body
as any function (`job`: its `comptime` parameters are ordinary values, a `..Ast(.Expr)` one a slice) and
`body/quoted` turns `quote { .. }` into calls of `std.meta.quote_text`, `quote_splice` and `quote_join`
(`$x`, `$x.a.0` field and tuple paths, `$$`, `$( .. )*` as a counted loop over the first slice or array it splices, nested up to `MAX_REPEAT_DEPTH`; a `Token`, `Group` or `TokenTree` splices with its delimiters; M0004 and N0001 at the splice);
parenthesising of a non-operand splice (`splice`); hygiene by marks on the text (`code` runs,
`fragment.token_marks`); a macro call `m(args..)` in `sema/body/macro_call` (arity, M0003 depth,
Expr then Stmts reading, `Cx.check_expansion`); caller names in arguments resolve at the call
(`Cx.binding`, `Cx.module_of`); `meta.lit/ident/ident_at/gensym` are `.Host` intrinsics typed by their row
(`body/host_call`; `HOST_FUNCTIONS` has 7 rows), `$x` of a `[]u8`, integer or bool is `meta.lit`; method
macros (`x.m(..)` passes the receiver first, `method_macro_call`; `Self` in their quotes is the type whose body declares them, `Sources.macro_self`); string-literal arguments for `comptime`
`[]u8` parameters; a helper called from a macro body is an ordinary call of code values
(`macro_body.in_macro_body`), also over `[]Ast(.Expr)`; `Token` is `Tokens`; `@compile_error` in a macro is C0005 from its own check.  The
syntactic evaluator (`eval`, `value`, `env`, `template`) is gone.  End-to-end tests and fixtures are in
`sema/wire` (`macro_test`, `fixtures/macros`, `fixtures/macro_rejects`): the session needs `std.meta`.

## Left

- Statement macros: a name the call wrote and the expansion declares (`const $name = ..`) is a name of the
  caller's block (`Sources.give_names`, `body/block.splice`).  Open: it does not hide an earlier local of
  the caller with its name, and a closure written after the call does not capture it.  `children`, `as_binary`
  and `as_call` of `Ast(.Stmt)` / `Ast(.Item)` read (an expression statement is its expression; `pub` and
  attributes are looked through).  Module-level item expansions wait for `module_items` (`sema/decl`).

- **Names of the quote operations.**  The host recognises the three `std.meta` functions by path
  (`meta.HOST_FUNCTIONS`, the one table to change); they have `loop {}` bodies only so the installed
  compiler accepts `std/meta.charmi`.  Option (b): a `FnRef.Host(op)` variant of `types.key` (about 16
  files: entry, mangle, text, display, pool, cir.parse, driver) would drop the path and the stub bodies.
- Std macros (`fmt`, `println`, `writer_call`; the hello example): `check_print_args` now runs (K4:
  `@compile_error`, `@compile_error_at`, `code.span`, `code.to_text()` in a macro body are calls the run
  answers, `consteval/builtin_ops`).  `01_hello` stops at "generic methods".  After that: `for`
  (rw-forloop), generic functions and `comptime if` on types (rw-generic2), types written in an
  expansion (`dyn Writer($out)`), `format.check` / `Formatted`.
- C0005 of `@compile_error_at` at the caller's tokens: the run knows the `Span` (offsets of the argument's
  first byte, `MetaOp.Span`) but not where the call is written, so the label is at the `@compile_error_at`
  call, in the macro's file.  `Expanded` carries one `failed` flag, no error list.
- M0001 for a brace argument parsed as `Ast(K)`, M0002 and M0005; brace calls `m { .. }` and `x.m { .. }`
  (M0007), `Take.Items` and non-string `Take.Literal` arguments, `T.m(x)` (a method macro through the type
  path, N0004 today).
- Item, type and pattern positions; item-level expansions into `module_items` (`sema/decl`).
- Nested repetitions (`body/quoted.emit_inside`); `meta` node constructors.
- A syntax error in an expansion is M0001 at the call (the spec names no code for it).
- `unsafe` in an expansion attributed to the macro for the audit; generic macros.
- Stack: the interpreter's call-depth quota bounds a macro's recursion (`meta_test` recurses 20 deep).
- The tree of an expansion lives in the check's scratch arena (`Opened.into_arena`, one `unsafe`): a
  checker's source frame outlives the call that made it.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`compiler/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a macro argument that is a list of code": not handled yet (expand); owner: `sema/macro`.
- "a macro argument that is no code": not handled yet (expand); owner: `sema/macro`.
- "a macro that no file writes": not handled yet (expand); owner: `sema/macro`.
- "a macro whose parameters need type arguments": not handled yet (expand); owner: `sema/macro`.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: macro-made code: spans and help texts
- gap: not implemented: a macro whose parameters need type arguments
- gap: SQL conformance corpus statuses
- gap: std.sqlite3 fmt placeholders (C0005)
