# charmc2/: the package and its scaffolding

Read `PLAN.md` first.  This file is the contract for the package itself; it is deleted when the scaffolding below
exists and the last directory contract is gone.

## Scaffolding (milestone 0)

Done.  Commands: `./x next check | build | test [DIR...] | corpus [-k PATTERN] | lint`; the CI stage `next` runs
check, test and lint.  `charmc2/tests/layers.tsv` is the table of allowed imports; `charmc2/data/codes.tsv` and
`charmc2/explain/` hold the diagnostic codes and their texts.

## Conventions every directory follows

- Layout: `charmc2/src/DIR/` holds the modules; `charmc2/src/DIR/fixtures/` holds input files and expected
  outputs for stage tests; a module's unit tests are `test` blocks at its end.
- A directory's public surface is what its `TODO.md` lists under "Surface".  Everything else is private to the
  directory; another directory that needs more asks for the surface to grow.
- Error sets: a function that can fail because the *input program* is wrong reports a diagnostic and continues with
  a recovery value; it does not return an error.  A function returns an error only for failures of the compiler's
  own environment (out of memory, cancelled, an internal inconsistency, a construct not implemented yet).  The
  shared set is `base.Stop`, a one-byte error enum; the reason for a `Bug` or `Unimplemented` is recorded in the
  job's context (`ctx.bug(what)`, `ctx.unimplemented(what)`), not carried in the result.
- Cancellation: every loop over a program-sized collection calls `ctx.check()?` (a relaxed atomic load) at least
  once per declaration or per basic block.
- Sizes: a record that exists once per token, node, type or instruction states its size in bytes in its doc
  comment, and a test asserts it.

## After the flip (changes of behaviour that wait until the old compiler is gone, because the corpus must pass
on both until then)

- Report `;`, `&&` and `||` with the foreign-syntax code and a help that names the Charmi form, instead of the
  unexpected-token code.

## Acceptance for the package as a whole (milestone 8)

The full CI passes with the new compiler alone; stage 2 equals stage 3 with either back end building the other;
the budgets in `PLAN.md` section 3 are met and recorded; no `TODO.md` remains under `charmc2/`.
