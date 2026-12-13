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
2. `const_value` compute (wire): slot `Value` of a constant = `body(item)` run by `evaluate`; the other slots
   (`Default`, `Discriminant`, `AttrArg`, `Expr`) need a `body.job` entry that checks one expression node of an item
   in `Mode.Const`; type-valued constants go through `tyexpr`.
3. `body/dispatch.charmi` `.Comptime`: region = `cx.enter_region`, check, `cx.leave_region(at, Body{name})`; the
   region function's name is `FnRef.Instance` of `InstanceKey { template: item decl, args: [Int(offset), Type(ERROR)] }`.
   Then `comptime if/for/match` (taken branch only), `[N]T` with comptime `N`, `a ** N`.
4. Host: `answer` (`@compile_error` C0005, reflection), `instance` (deferred comptime calls), machine ops, `vtable`.
5. B0003 of a region's lowering is dropped (its diagnostics borrow the tree); deferred groups run unconditionally
   (`Reach` doc); closures at compile time need `type_of_decl` of a closure.
6. `@thread_spawn` C0005/B0101 notes and T0109 (stack size), parameters typed by another parameter.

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
