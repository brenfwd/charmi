# sema/wire/: the session's semantic wiring

Layer 5, the top of `sema/`.  Depends on: every `sema/` directory, `interp`, and layers 0-4.  Milestone 1 (the
`body` query, providers), 3 (the `Evaluator` and the template pre-check).  One part, after `body/` part 1 and
`lower/`.

The one place that may import both the checker and lowering.  The directories below it meet here.

## Owns

- `register(engine: &mut Engine(Host))`: every query's compute function, each from its owner's `provide`
  (`decl/`, `resolve/`, `comptime/`, `iface/`, `errset/`, `generic/`, `macro/`, `body/`), plus `body`'s.  The
  driver calls nothing else to make a session's queries work.
- The `body` query's compute function: read `checked(item)` and, when the item infers its set, `error_set(item)`;
  take the parked tree from `Pending` (or, when it is gone, run the check again and keep none of its diagnostics);
  lower it (`lower/`) to the item's CIR functions (its own, then one per closure; for a tree with `@in_comptime()`
  the interpreter's second set); hash each (`cir.hash.fingerprint`); collect the facts for tools when the session
  records them (`sema.tt.facts`); free the tree.  A template's tree (`Tree.is_template()`) is lowered
  for the linear pre-check only and handed to `analysis/linearity` (L0006 at the definition); it gives no code.
- The `Evaluator` (`sema.ctx.cx.Evaluator`): lower a compile-time region's tree, run it in `interp` with
  `comptime/`'s `Host` through the asking job's `Db`, freeze the result (`comptime/`), report failures (C0001-C0005
  with the compile-time call stack) into the check's buffer.  One `Evaluator` value per check, made by the
  `checked` job and passed down in its `Cx`; never stored in `Host` or anything shared.
- The `Checker` view `body/` makes and the `Evaluator` are joined in the `checked` job here: the job function is
  `sema.body.job.check(db, item, evaluator: dyn &Evaluator) Stop!Check`, which wire's own compute of `checked`
  calls with its `Evaluator`.  `sema.body.job.provide` registers a compute whose evaluator stops as not implemented
  ("compile-time regions"), for the tests of `body/` and its siblings; wire never calls it.

## Invariants

- No checking decision and no lowering decision is made here: this directory calls stages in order.
- The `body` query never reports a diagnostic of checking (they are `checked`'s); the one diagnostic lowering reports, B0003 (an operand read after a later operand of the same call writes it, 4.4), comes in `Lowered.diagnostics` and `body` reports it.
- What the interpreter reads is read through the job's `Db`, so it is recorded on the query that asked.

## Acceptance

- Unit tests over `sema.queries.kit_test.Session`: `body` lowers the parked tree once and checks again when the tree is
  gone, with the same CIR and no second diagnostic; a failed check gives no function; a region evaluates to its
  frozen value and a failing one reports C0004 once.
- The cross-check that `lower/` cannot make in its own directory (layers): this directory's tests run the real
  analyses (`analysis/`) and the interpreter (`interp`) over lowered output.  For every `body/` fixture that
  lowers, CIR passes `cir.verify`, the analyses report exactly the fixture's expected L/B/P diagnostics, and the
  run fixtures give the same result in `interp` as their expectation.
- The run cases of the corpus that need no standard library, through the native back end (M1), with `entry/`.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`compiler/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "attribute arguments": not handled yet (const_value); owner: `sema/wire`.

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: std.wire TypeScript of `[]u8` fields
