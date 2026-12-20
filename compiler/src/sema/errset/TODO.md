# sema/errset/: errors, options and early exits

Layer 5.  Depends on: layers 0-4, `sema/ctx`, `sema/query`, `sema/queries`, `sema/tt`.  Milestone 1 (declared sets,
`?`, `??`: part 1, in parallel with `body/`'s parts 2-4), 3 (inferred sets, conversions: part 2).  Specification: the error chapters (3 and 5.1) and section 4.6-4.7; inventory
section 6.

## Owns

- The `error_set(function)` query: for a function whose result type has an inferred error set (`!T`), the set
  of errors its body can produce: every error it constructs, every set propagated by `?` or `try` from a callee
  (the callee's `error_set`, through the conversion in force), every explicit `return Err`.  For recursion the
  set is the smallest that satisfies every body of the cycle; the query engine reports the cycle and this
  directory solves it as a fixed point over the cycle's members.  The inferred set is observable
  (`@type_of(f).Error`), so its contents and order are specified: follow the specification.
- Checking of `?`, `try`, `??` (every right-hand form: a value, `return`, `break`, `continue`, a block),
  `Ok`/`Err`/`Some`/`None` construction, and the conversions between error sets: widening to a superset,
  `@from` conversions on error enums, payload-carrying errors, and the rule that only a `?` operand may see a set
  that is not resolved yet.
- What `main` and test blocks may return, and what the program does with it (the exit status and message), as
  typed-tree nodes that `entry/` uses.
- The warning for an unused error-union result and the rule for what an `E!void` body may end with.

## Surface for `body/`

Each takes `cx: &mut sema.ctx.cx.Cx` and checks sub-expressions back through `cx.value` / `cx.block`:
`propagate(cx, at, operand) NodeId` (`?`, `try`: the `Try` node with its exit), `or_else(cx, at, want) NodeId`
(`??` with each right-hand form), `construct(cx, at, want) NodeId` (`Ok`, `Err`, `Some`, `None`, `Ok()`, `error.Name`),
`coerce_error(cx, node, want) ?NodeId` (the error rows of `body/`'s coercion table; `None` when no row applies),
`end_of_body(cx, block, want) NodeId` (the `E!void` rule).  Every error the item's own code raises goes to
`cx.raise`, every callee whose inferred set flows in to `cx.flows_from`: that is `checked`'s result.

## Notes

- A body job that needs a callee's inferred set asks the query; it does not look into the callee's body.
- The typed tree makes the propagation explicit: the test, the conversion of the error value, the early exit.
  The pending `defer`s that run at that exit are added by `lower/`, from the scope structure.

## Acceptance

- Fixtures: each propagation form with each result shape; conversion between sets, accepted and rejected;
  inferred sets for straight-line, branching, mutually recursive and generic functions, compared with the sets
  the installed compiler reports through `@type_of(f).Error`.
- The reject and run cases of the error family.

## Decided with the query engine

The fixed point over mutually recursive functions is computed in `error_set`'s `recover`, not by the engine:
a separate query that cannot be cyclic, `error_sources(function)`, gives one function's direct error sources
and the callees whose sets flow into it; `recover` walks the strongly connected component over that query
itself (the cycle the engine names is one simple cycle, not the whole component) and returns the least set.
Every member computes the same component, so the results agree whatever the entry point.

## Corrected: there is no `error_sources` query

A function's direct error sources and the callees whose sets flow in are part of `checked(function)` (see
`sema/TODO.md`): the body is checked once, and both `error_set` and `body` read that result.  `error_set`'s
`recover` walks the strongly connected component over `checked`.

## Decided with the query declarations (this wins over the text above)

The cycle recovery of `error_set` lives in its declaration (`sema/queries/error_set.charmi`), because a stage
cannot hook into `recover`: it computes the least set over the cycle and reports nothing.  This directory orders
the members of every set it computes with `error_set.sort_members`, so a set computed here and one recovered
there are equal byte for byte.

## Status

Done (files in this directory; fixtures `body/fixtures/errors` and `error_rejects`, the driver program `ERRORS`):
- `construct.charmi`: `Some`, `None`, `Ok`, `Ok()`, `Err` with an expected type, through options; T0001, T0002, T0101, T0102.
- `ctor.charmi`: `Some`, `Ok`, `Err` named as function values (a thunk per site, `sema.closure.thunk`); T0001, T0002.
- `propagate.charmi`: `?` and `try` on `E!T` (same error type) and `?T`; `body/propagation.charmi` adds T0803.
- `or_else.charmi`: `??` with `T`, `?T` (chains) and diverging right-hand sides; T0901.
- `coerce.charmi`: the `E!void` body end (`Ok()`), the T0001 for another tail type.
- `sema/pattern/site.charmi`: `else |err|` on a result.

- `provide.charmi`: the `error_set` compute (`checked`'s sources and the callees' sets, in `sort_members` order); registered by `sema/wire/register`.  `type_of_decl` of an inferred set is `.ErrorSet(names)` (`sema/decl/typedecl`).
- `widen.charmi`: `take_in` (an error enum raises every variant, another function's set is a `flows_from` callee), `ErrWiden` and `ResultWiden` nodes; used by `?` (`propagate`), `Err(e)` (`construct`) and the `E!T` to `S!T` row (`coerce`).  `BodyFrame` form `.InferredSet` comes from the result type (`body/job result_form`).
- A check reads an inferred set whose function is being checked as the empty set (`queries/facts ensure_check_facts`: no cycle, naming a variant there is T0903 to come); lowering gets the members of every set a tree mentions (`wire/body error_sets`).  Fixtures `body/fixtures/inferred_sets`, `inferred_set_rejects`; driver tests in `build_test` and `compile_test`.

Left:
- `error.Name`: its members need a source `TypeId` that is no enum of the program (a shared sentinel in `types/`); not started.
- Payload-carrying members: `Shape.ErrorSet` holds names only, so an enum with a payload variant widened into a set stops lowering ("an operand without a type").
- `?` / `Err(e)` out of an inferred set into a named enum (variant by variant, 5.1) stops as not implemented.
- `@from` lifts: done for `?` on an `E2!T` into a named `E!U` whose variant lifts `E2` one step (`lift.charmi`; the sources are `EnumShape.lifts`, read by `sema/decl/lifts`; T0705 for a source that is not a payload type, T0904).  A whole `E2!T` coerced to `E!T` at any site is a `ResultWiden` (`coerce.narrowed_result`; lowered error by error, nested lifts included, in `sema/lower/convert`), and nested lifts (`V(P.W(q))`, one step, `lift.listed_lift`) are done.  `?` out of another function's inferred set into a named enum lifts member by member (`narrow.charmi`).  Left: `Err(e)` coerced to an expected `E!T`; `@from(None)`; T0705 for a linear source of a payload-free variant (its facts need the query cycle's stack, `sema/decl` frames are near the 2 MiB fiber limit).
- `match` on an inferred set (`sema/pattern`: T0902, T0903, `.Name` by name) and the display `fn.Error` of a set in a diagnostic (`types/display` prints `fn {}`).
- `main` with an inferred set: `sema/entry` ("a main with parameters or an inferred error set").
- `??` through `&?T`; `?` in a closure without a written result.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`compiler/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "`?` in a closure whose result is not written": only a `?` the closure's own syntax does not show (one a macro expansion in its body makes) reaches it; a `?` written in the body makes the result `!T` (`sema/closure/try_result`).  Left there: a bare `return` (T0001 in `sema/body/block`, `needs_value`), `?` on `?T` and `None` name no closure header in their T0002 help; owner: `sema/errset`.
- "`?` out of an inferred error set still being checked": a set whose function's check is running (recursion through a closure) is not known yet (narrow); owner: `sema/errset`.
