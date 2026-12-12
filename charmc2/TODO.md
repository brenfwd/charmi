# charmc2/: the package and its scaffolding

Read `PLAN.md` first.  This file is the contract for the package itself; it is deleted when the scaffolding below
exists and the last directory contract is gone.

## Scaffolding (milestone 0, before any directory)

- `charmc2/charmi.toml`: a package named `charmc-next` with one binary, built by the installed compiler.  Lints
  at the levels `charmc/charmi.toml` uses, plus `unused-import = "forbid"`.  No dependency on the `charmc` package.
- `charmc2/src/main.charmi`: calls `cli.main`; nothing else.
- Commands (through `./x`, so the memory cap applies): `./x next check`, `./x next build` (binary at
  `build/next/charmc`), `./x next test [DIR...]` (the `test` blocks of the named source directories, default all),
  `./x next corpus [-k PATTERN]` (the corpus runner with `--compiler build/next/charmc`; it prints pass, fail and
  not-yet-supported counts and stores them under `build/next/` so a later run can show what changed).
- `charmc2/tests/layers`: a fast test (no compiler) that reads the import lines of every file under
  `charmc2/src/` and fails when a directory imports from a higher layer of the table in `PLAN.md` section 4, from
  `charmc`, or from a directory that table does not list.
- `charmc2/tests/clean`: a test that fails when a file under `charmc2/` names a path under `charmc/src/` or
  `docs/internals/`.
- A CI stage `next` that runs `./x next check`, `./x next test` and the two tests above; it joins the quick tier.
- `charmc2/explain/`: the texts `charmi explain CODE` prints, one file per code, copied once from
  `charmc/explain/` (they are user documentation); from then on this copy is the one that is edited.
- `charmc2/data/codes.tsv`: the diagnostic codes (code, name, family, default severity), written once from the
  installed compiler's table; `diag/` generates its code table from it.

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

## Acceptance for the package as a whole (milestone 8)

The full CI passes with the new compiler alone; stage 2 equals stage 3 with either back end building the other;
the budgets in `PLAN.md` section 3 are met and recorded; no `TODO.md` remains under `charmc2/`.
