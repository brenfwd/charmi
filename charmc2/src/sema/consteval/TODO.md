# sema/consteval/: compile-time evaluation in the language

(Renamed from `sema/comptime`: `comptime` is a keyword, so no module under it could be imported.)

Layer 5.  Depends on: layers 0-4, `interp`, `sema/query`, `sema/queries`, `sema/decl`, `sema/generic`.
Milestone 3.  Specification: chapter 6; inventory section 9.

The interpreter (`interp/`) executes CIR and knows nothing about the language.  This directory decides *what*
is evaluated at compile time, prepares it, and implements the interpreter's `Host` interface.

## State

Done (compiles, borrow- and stack-checked; `./x next check`):

- `reach.charmi`: `Reach`, the closed set of functions an evaluation can call (roots plus everything
  `cir.program.needs` names, through `body`) and the pool's nominal facts; places, not references into query results.
- `host.charmi`: `QueryHost`, `interp.host.Host` over a `Reach` and the job's `Db` (`callee`, `layout` through
  `layout_of`, `locate` with relative/absolute positions).
- `eval.charmi`: `evaluate(db, home, roots, entry)` on its own stack segment: frozen value or the C000x
  diagnostic of `interp.report`.
- `sema/wire`: `body` (moved from `driver/build/wire`, now with instances and the interpreter's copies),
  `Regions` (the `Evaluator`), `checked` (the compute with it), `register`.  `sema.queries.facts.pool_facts` /
  `cover_pool` moved out of the driver.  `Cx.facts()` added.

Left, in order (each is a named stop today):

1. Done: `sema/wire/evaluate_test` (a call chain evaluating to 49, an overflow giving C0004, the work counted).  The
   earlier SIGSEGV was `jobs`: a job box with a 16-aligned result (`u128`) put the record after the result; the
   boxes are `@repr(c)` now (`jobs/wide_test`).  A Bug with no `Err` came from `.ok_or(ctx.bug(..))`, which
   records its reason when evaluated (lint `eager-ok-or`).  A test engine registers `LayoutOf` for the host.
2. Done: `sema/wire/const_value` (registered in `wire/register`): slots `Value`, `Expr` (array lengths, `**` counts),
   `Default` (parameter and field defaults) and `Discriminant` (`decl/enums` asks it for a non-literal number), through
   `body.job.check_expression` (`Mode.Const`).  `AttrArg` is a named stop.  Fixtures: `sema/wire/fixtures/*.src`.
   `cover_pool` skips a type whose `type_of_decl` this job is computing (`Db.is_computing`): an enum's own
   discriminant evaluation would otherwise cycle through the pool's types.
3. Done: `.Comptime` blocks and `comptime if` (`body/region.charmi`), `[N]T` with a computed `N`, `a ** N`, C0003 for a
   run-time local in a region, the C0004 evaluation labels (`evaluate_reported`).  Left: `comptime match`,
   `comptime for` / `inline for` (need types and arrays as values), template-mode regions, `return` inside a
   `comptime` block, the label "evaluating the comptime argument `n`", a `**` count that only a region's code
   computes, the N0001 note for the untaken branch (names resolve, bodies do not check).  Done since: `comptime match`
   (`body/region.charmi`; the index walks its arms as type expressions, so they bind nothing), `comptime for` and
   `inline for` over a frozen array or slice (the pattern is one name or `_`; each round is checked with the name bound as
   a constant; `break` / `continue` inside are not supported); fixture `sema/wire/fixtures/typevalues.src`.  Left in
   it: a tuple pattern (`comptime for (i, v) in xs.enumerate()`), a slice that does not start at its object, template-mode
   regions.
4. Host (`host.charmi`): `answer` done for `@compile_error` / `@compile_error_at` (C0005, `builtin_ops`: a call of
   a path of the package `builtin`, answered as a body-less function; a macro body's `@compile_error` fires when
   the run reaches it, not at check), `std.target` facts (`target_facts`: `arch`, `os`, `cpu`, `is_static`;
   `has_feature` now too: `target_facts.feature_fact`, T1007 for an unknown name, fixture `target_facts.src`),
   `code.span` / `code.to_text()` (`macro/meta`), `@type_of(x)` (checker).  Types as values are done: a primitive
   type's name read as a value (`body/names.charmi`), `==` / `!=` on `type` (`body/equality.charmi`).  Left: reflection
   (`T.fields`, `T.variants`, `kind_of`, `size`, ...: none of the members exists; `Field`, `Variant` and `TypeKind` are
   prelude names with no declaration behind them, so they need compiler-declared types in the way `TargetArch` is
   served, then rows frozen as aggregates for `comptime for` to walk), `@caller_span`, `@This` (the bodies' type sites
   have no `Self` yet: `written.type_of` passes `self_type: None`), `@call`, `instance`, `vtable`, machine ops,
   `@compile_error_at` outside a macro body (its first argument is a type, a row or a span: needs the declaration's
   position; a region would take the same host call), `@compile_warning` at run time (`interp.host.Answer` has no
   warning answer, and `message()` already reports it when the body is checked).  A type-valued constant is not printed
   by the fixtures (`wire/fixtures_test.one` skips every constant with a declared type).
5. B0003 of a region's lowering is dropped in `Regions.evaluate_tree` (probe `sema/wire/fixtures/lowering.src`: the
   one in the region is still reported once, by the item's own lowering); deferred groups run unconditionally
   (`Reach` doc); closures at compile time need `type_of_decl` of a closure.  The borrow analyses (B0001) are not run
   on a region's tree.
6. `@thread_spawn` C0005/B0101 notes and T0109 (stack size) wait on builtin calls; parameters typed by another
   parameter wait on generic functions (`body/job.charmi` `param_type`).  An enum discriminant that calls a function
   evaluates here; the installed compiler rejects it (T0505 "not a constant integer").

## Owns

- The `const_value(constant)` query and the evaluation of every other compile-time position: type
  expressions that are not types by syntax, array lengths, compile-time arguments, `comptime` blocks,
  `comptime if` / `comptime for` / `comptime match`, constant folding of expressions the specification says are
  folded.  Each is: check the code as a body (same checker), lower it, run the analyses the specification
  requires for compile-time code, execute it, freeze the result into the pool.  The compute is registered by
  `sema/wire` (it needs the checker and lowering, which are above this directory).
- Reflection (one table from name to implementation), creating types at compile time, compile-time-only types,
  `@compile_error` and relatives, the quota diagnostics, `@embed_file` / `@embed_dir`, `std.build` / `std.target`.

## Invariants

- A compile-time result equals what the same code would compute at run time on the target.
- Every evaluation is a function of the code it ran and the values it read; what it read is recorded for the
  fingerprint of the query that asked.

## Acceptance

- Fixtures per item of inventory section 9.1-9.4 and 9.6, with expected values or diagnostics.
- The reject and run cases of the compile-time family; the standard library's compile-time tables evaluate to
  the same bytes as with the installed compiler.
