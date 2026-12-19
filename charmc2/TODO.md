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
- There are no re-exporting root modules.  An item is imported from the module that defines it
  (`import base.stop.Stop`); where a contract writes `base.Stop` it names the item.  Each module's doc comment
  starts with the list of what it exports.
- Error sets: a function that can fail because the *input program* is wrong reports a diagnostic and continues with
  a recovery value; it does not return an error.  A function returns an error only for failures of the compiler's
  own environment (out of memory, cancelled, an internal inconsistency, a construct not implemented yet).  The
  shared set is `base.Stop`, a one-byte error enum; the reason for a `Bug` or `Unimplemented` is recorded in the
  job's context (`ctx.bug(what)`, `ctx.unimplemented(what)`), not carried in the result.
  `base.stop.fatal_bug` ends the process instead only where memory safety rests on the
  invariant: a table or function handed an id it did not issue, in any directory.
- A lookup that cannot miss never invents an answer when it does: a table indexed by an id it issued, or an id
  made from a number known to be in range, ends in `?? fatal_bug("...")` (or `?? return Err(ctx.bug("..."))`
  where a context is at hand), or is restructured so that it cannot miss; never `?? Id.MIN`, `?? &0`,
  `?? &None`.  `charmc2/tests/fallbacks.py` (in `./x next lint`) checks it outside test code.
- Cancellation: every loop over a program-sized collection calls `ctx.check()?` (a relaxed atomic load) at least
  once per declaration or per basic block.
- `unsafe` (a block or an `unsafe fn`) appears only in the foundations: `base/` and `jobs/`, plus the
  directories the design owner adds to `ALLOWED` in `charmc2/tests/foundations.py` (checked by `./x next lint`).
  Session-wide memory that outlives a job is a `base.store.Store`.
- No hand-written source file is longer than 1,500 lines (`charmc2/tests/sizes.py`); a long file is split
  along its parts, each module with a doc comment that lists what it exports.  Generated files say so in
  their first line.
- Sizes: a record that exists once per token, node, type or instruction states its size in bytes in its doc
  comment, and a test asserts it.

## Deliberate differences from the installed compiler

The corpus is the oracle, with one refinement: where a test pins a code or a text, the new compiler reproduces
it until the old one is gone; where nothing pins it and the specification or the code table has the better
answer, the new compiler does the better thing from the start.  Decided so far (each belongs to the directory
that reports it; if a corpus case turns out to pin the old behaviour, move the item to the list below):

- `break` with a value in a `while` or `for` reports the code the table has for exactly that, not the general
  type-mismatch code.
- The help of the not-implemented-method diagnostic on floats names `bit_cast`; the help that writes an error
  union writes it as `E!T`; the help of the compile-time side-effect diagnostic says what section 6.1 says
  (compile-time code may create and consume linear values; its result may not be one).
- A `select` evaluated at compile time is reported at the `select` keyword, not inside the standard library.
- A type that holds itself by value (T0502) is one diagnostic per cycle, at its first member in source order with
  a note per link, not one per member; a link through `?T` or an array names the nominal types alone
  (`` `B.a` stores `A` by value ``), not the wrapper (`?A`) and its `Some` (sema/decl, sema/queries/infinite).
- An unknown key in any table of `charmi.toml`, `[package.dist.hooks]` included, is a diagnostic.
- A manifest error inside an inline table (a target, a profile, a generate step written inline) points at the
  entry; the installed compiler prints some of these with no location.
- A `closed()` arm alone in a `select` is accepted (the table's summary is corrected to match).
- The unchecked integer methods that section 7.1 names (`add_unchecked` and its siblings, `get_unchecked`) exist
  (the installed compiler refuses or lacks them).
- An atomic ordering that is not valid for the operation is a compile error at the call, not a back-end failure.
- Reading a `mem.uninit` value at compile time is the uninitialized-read diagnostic, not 0.
- Charmi's own convention passes a vector of 9 to 16 bytes as two 8-byte chunks in two float registers and a mask
  as one integer (`backend/abi/own.charmi` rule 6), whatever the installed compiler does: no target needs a
  register wider than 8 bytes, and nothing outside the compiler observes it.
- `gen_write` and `gen_read` outside a generator, and `c_layout` of a type that does not fit the target, are
  compile errors (today: nothing, a run-time stop, and zeros).
- `charmi help build` says the leak check applies to every form of `main` that takes the environment.
- The too-large-type diagnostic names the limit the compiler has (sizes of 2^61 bytes and up are refused, on
  every target), not `isize.MAX`.

## Diagnostics and rules the spec or a better error decides (no longer kept for the old compiler)

- Glob imports treat every built-in name the same way, one rule: today a glob-imported `Some`, `None`, `Ok` or
  `Err` does not hide the built-in variant while a glob-imported `Vector` hides the built-in type.  Spec 7.3
  writes the split down, so this is a language decision first.
- A comptime-only builtin or value used in run-time code is `C0003` (spec 6.1), the code whose summary is "not
  evaluable at compile time"; the table has `C0007` for it, which needs a spec decision and every such site at once.
- `docs/tooling.md`'s examples of symbol names take the shape `types.mangle` writes (the package is always
  written; no braces around a closure's segment).
- Candidates for better spellings of types and values in messages are listed at the top of
  `charmc2/src/types/fixtures/display/shapes.txt` (the inferred error set written out in full everywhere, a
  two-value payload shown as a tuple, byte arrays against byte slices, private fields shown, enum arguments
  without their type).
- A misplaced attribute with no words of its own is I0002 "not supported yet" (`sema/decl/attr_texts`); T0701.
- A closure literal passed to `map`, `map_err` or `ok_or_else` gets no expected type, so an untyped parameter is
  T0003 (`sema/body/closure_args`); spec 3.3 gives it the payload type.  Needs `closure_against` to take expected
  parameters with the result left to inference.
- The borrow summary of a call through `dyn` joins the implementations' summaries
  (`analysis/borrow/fixtures/calls.cir`, `views.cir`); spec 4.4 applies the type-based rule there.
- An `@intrinsic` declaration whose signature is not the operation's is T0001 (spec 10.1, "implementation-defined
  until now"); the table has the dedicated T0709 for it.

## Acceptance for the package as a whole (milestone 8)

The full CI passes with the new compiler alone; stage 2 equals stage 3 with either back end building the other;
the budgets in `PLAN.md` section 3 are met and recorded; no `TODO.md` remains under `charmc2/`.

## Cutover (see `ROADMAP.md` areas 1 and 3)

After the acceptance above: install stage 3 as the compiler; rename `charmc2/` to `compiler/` in one commit
(manifest, `tests/layers.tsv`, `./x next` commands, `tools/`, `ci.sh`, docs); delete `charmc/` in the next; the
binary is `charmi`, with no `charmc` alias; the changelog gives each downstream application an inline one-off
`charmi code fix --rule - <<'EOF'` for each user-visible rename (nothing checked in).  Delete the workaround
rows, markers and probes at the install.
