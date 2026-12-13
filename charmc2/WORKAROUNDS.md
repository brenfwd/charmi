# Workarounds for the installed compiler

Code of `charmc2/` (and std code written for it) that takes a less natural form because the installed compiler
(the bootstrap) refuses or mishandles the natural one.  Each limit has a row here, a marker
`// TODO(workaround/<id>): <what the code does instead>` at every instance, and, once reproduced, a probe
`charmc2/tests/workarounds/<id>.charmi`: the natural form, whose first line `// refused: CODE` names the code the
installed compiler gives today.  `./x next lint` (`charmc2/tests/workarounds.py`) compiles every probe and fails
when one is accepted ("limit <id> is gone: remove its workarounds"), when a marker names a row that does not exist,
and when a row has no marker or (status `confirmed`) no probe.  Once charmc2 is installed, delete the rows, the
markers and the probes together.

A probe is a program (`.charmi`) or, where the limit needs the real types, a patch of the real code (`.patch`, with
`refused: CODE` and `check: FILE` lines before its first `diff`).  A row without a probe fails the lint.

| id | limit of the installed compiler | probe | worked around in | removal condition |
|---|---|---|---|---|
| noescape-vouch | Unsafe code cannot vouch `@noescape` for a safe function's parameter (B0103 when the body hands it to code that keeps it). | noescape-vouch | jobs/job.charmi: `Job.grow_stack_sized`, `image_of` (byte copy through `memcpy`) | The installed compiler has a way for unsafe code to vouch `@noescape`. | |
| site-by-value | `&Site` for the type-expression walk is refused (B0101, B0102): the borrow checker keeps the site in the diagnostics buffer, so the site is passed by value.  The probe is a patch of the real code. | site-by-value | sema/tyexpr/site.charmi: `Site.syntax` and its by-value uses | `Site` passes by reference and `./x next check` accepts it. | |
| ctx-beside-struct | A `Ctx` (or what holds one) read out of a struct that also holds a `&mut` keeps that borrow alive; `ctx.bug` through `Lx` keeps its `Emit`. | ctx-beside-struct | backend/native/alloc.charmi: `BlockWalk`; backend/x86_64/isel.charmi: `Lx`; backend/x86_64/lower.charmi: `lower_inst` | `Ctx` is a field of `BlockWalk` and `Lx` and `ctx.bug` is called from them. | |
| scope-beside-pass | `Pass` holding a `&Scope` fails the linear pre-check (L0006/L0104) of every generic walk that lends a local beside `&mut Pass`, so the `Scope` is a separate parameter. | scope-beside-pass | analysis/borrow/check.charmi: `Pass`, `check_before`, `check_after` | `Scope` is a field of `Pass`. | |
| dyn-alloc-recursion | The recursion check sees `Allocator` dynamic dispatch as reaching `Store.alloc_bytes` again, so the page allocator's call sits in an `unsafe` block. | dyn-alloc-recursion | base/store.charmi: `Chunks.map_chunk` | The call needs no `unsafe` block. | |
| noescape-fiber-join | A function that runs its `@noescape` closure on a fiber and joins it keeps nothing, yet the closure's loans pass to the fiber's handle (B0103), so `Job.grow_stack_sized` copies the bytes of `self` and `f` through `memcpy` and vouches for `@noescape` itself. | noescape-fiber-join | jobs/job.charmi: `Job.grow_stack_sized` | A joined fiber keeps nothing. | |
| scoped-allocator-view | The scoped-thread kind refuses a shared loan of data holding an `Allocator` view (C0005), so `Loans.hold` is a fiber-kind spawn and jobs checks `F.send` itself. | scoped-allocator-view | jobs/scope.charmi: `Scope.loans` (`std.thread.Loans.hold`) | Scoped threads accept shared loans of allocator-view data. | |
| closure-loans-reflection | No comptime question on a closure type (`F.borrows` is N0004), and a `&mut` receiver does not keep a closure's loans, so closures move through `std.thread.run_owned` or `Loans.hold` to get the compiler's spawn checks. | closure-loans-reflection | jobs/job.charmi: `Job.spawn_future`; jobs/scope.charmi: `Scope.spawn_class` | `F.borrows` exists, or a `&mut` receiver keeps loans. | |
| closure-move-capture | A free closure that is not copyable cannot move its capture out when run once (L0106), so its bytes are copied. | closure-move-capture | jobs/job.charmi: `owned`, `held_by` | A closure run once moves its capture out. | |
| comptime-if-capture | A capture is not found inside a `comptime if` of a closure body (N0001), so there are two closures, one per branch. | comptime-if-capture | jobs/job.charmi: `owned`, `held_by` | One closure with the `comptime if` compiles. | |
| closure-enum-mut-capture | One closure that captures `var check` (an enum with a `&mut` payload) and matches `&mut check` is refused (B0101, L0104 in `with_fixture`'s instance), though it stores only a `usize` into its capture and so keeps nothing of `kit` (spec 3.3, 4.4).  The probe is a patch of the real code. | closure-enum-mut-capture | analysis/borrow/suite.charmi: `run` (one `with_fixture` closure per `Check` variant) | One closure for both checks compiles. | |
| test-type-in-generic | A type of a `*_test` module given to a production generic as a `comptime` argument: the generic's body gets N0103 on each member it reads through the parameter (`Q.Key`), though the instance is made from test code.  The probe is a patch of the real code. | test-type-in-generic | sema/query/toy.charmi: kept its production name, `expect_calc_runs` and `expect_odd_warnings` are `pub(test)` | `toy.charmi` is `toy_test.charmi` and `./x next check` accepts it. | |
| test-type-satisfies | A type of a `*_test` module does not satisfy a production interface through a nested generic (T0301 "private to its module").  The probe is a patch of the real code. | test-type-satisfies | analysis/ranges/suite.charmi: kept its production name, its fixture helpers are `pub(test)` | `suite.charmi` is `suite_test.charmi` and `./x next check` accepts it. | |

## Ruled out

- "the installed compiler" in comments across `charmc2/src` (messages, labels, layouts, spellings probed from it): behaviour
  the new compiler reproduces on purpose, listed in `charmc2/tests/differences.tsv`; not a limit of the installed compiler.
- `sema/builtin/method_rows.charmi` edges quoting I0002 on integer methods: the table records what the installed compiler says.
- `types/display.charmi` `Display.write_type`: no workaround found in this tree (only a wrapper over `write`).
- std/sync (`Tx`, `Rx`, `FirstError`) borrow-checker notes, std/thread attribute docs: older than the rewrite, designs rather than limits.
