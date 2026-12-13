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
| noescape-vouch | Unsafe code cannot vouch `@noescape` for a safe function's parameter (B0103 when the body hands it to code that keeps it). | noescape-vouch | jobs/job.charmi: `Job.grow_stack_sized`; jobs/image.charmi: `image_of` (byte copy through `memcpy`) | The installed compiler has a way for unsafe code to vouch `@noescape`. | |
| site-by-value | `&Site` for the type-expression walk is refused (B0101, B0102): the borrow checker keeps the site in the diagnostics buffer, so the site is passed by value.  The probe is a patch of the real code. | site-by-value | sema/tyexpr/site.charmi: `Site.syntax` and its by-value uses | `Site` passes by reference and `./x next check` accepts it. | |
| scope-beside-pass | `Pass` holding a `&Scope` fails the linear pre-check (L0006/L0104) of every generic walk that lends a local beside `&mut Pass`, so the `Scope` is a separate parameter. | scope-beside-pass | analysis/borrow/check.charmi: `Pass`, `check_before`, `check_after` | `Scope` is a field of `Pass`. | |
| dyn-alloc-recursion | The recursion check sees `Allocator` dynamic dispatch as reaching `Store.alloc_bytes` again, so the page allocator's call sits in an `unsafe` block. | dyn-alloc-recursion | base/store.charmi: `Chunks.map_chunk` | The call needs no `unsafe` block. | |
| noescape-fiber-join | A function that runs its `@noescape` closure on a fiber and joins it keeps nothing, yet the closure's loans pass to the fiber's handle (B0103), so `Job.grow_stack_sized` copies the bytes of `self` and `f` through `memcpy` and vouches for `@noescape` itself. | noescape-fiber-join | jobs/job.charmi: `Job.grow_stack_sized` | A joined fiber keeps nothing. | |
| scoped-allocator-view | The scoped-thread kind refuses a shared loan of data holding an `Allocator` view (C0005), so `Loans.hold` is a fiber-kind spawn and jobs checks `F.send` itself. | scoped-allocator-view | jobs/scope.charmi: `Scope.loans` (`std.thread.Loans.hold`) | Scoped threads accept shared loans of allocator-view data. | |
| closure-loans-reflection | No comptime question on a closure type (`F.borrows` is N0004), and a `&mut` receiver does not keep a closure's loans, so closures move through `std.thread.run_owned` or `Loans.hold` to get the compiler's spawn checks. | closure-loans-reflection | jobs/job.charmi: `Job.spawn_future`; jobs/scope.charmi: `Scope.spawn_class` | `F.borrows` exists, or a `&mut` receiver keeps loans. | |
| closure-move-capture | A free closure that is not copyable cannot move its capture out when run once (L0106), so its bytes are copied. | closure-move-capture | jobs/job.charmi: `owned`, `held_by` | A closure run once moves its capture out. | |
| stat-uid-offset | `sys.c_layout` gives no offset of `st_uid`, and the installed compiler knows no intrinsic for it (T0001), so std writes the offset down per C library; tests/unit/test_stat_uid_offset.py checks it against LLVM-libc's headers.  The probe is a patch of std. | stat-uid-offset | std/sys/linux.charmi, std/sys/macos.charmi: `STAT_UID` | The installed compiler has `sys.stat_uid_at` (from the target's headers, like `sys.c_layout`). | |
| comptime-if-capture | A capture is not found inside a `comptime if` of a closure body (N0001), so there are two closures, one per branch. | comptime-if-capture | jobs/job.charmi: `owned`, `held_by` | One closure with the `comptime if` compiles. | |
| slice-iter | A `for` over a slice binds its elements by value and a slice has no `iter()` of references (N0004), so a lookup that gives back a reference to an element searches by index. | slice-iter | backend/link/plan.charmi: `vendored_of` | A slice has an `iter()` of references, or `for` over `&[]T` binds references. | |
| closure-enum-mut-capture | One closure that captures `var check` (an enum with a `&mut` payload) and matches `&mut check` is refused (B0101, L0104 in `with_fixture`'s instance), though it stores only a `usize` into its capture and so keeps nothing of `kit` (spec 3.3, 4.4).  The probe is a patch of the real code. | closure-enum-mut-capture | analysis/borrow/suite.charmi: `run` (one `with_fixture` closure per `Check` variant) | One closure for both checks compiles. | |
| mutex-guard-keeps-self | A method that promises `@noescape self` and stores a value holding a reference under the lock of a `Mutex` of `*self` is taken to keep `self` (B0103): `lock()` counts as a keep. | mutex-guard-keeps-self | base/ctx.charmi: `Scratch` (the stop reason: an atomic state, the stop's code, the static text's address and length), `Ctx.bug` | A `Mutex(?StopReason)` in the `Ctx`, recorded under its lock by `bug(@noescape self)`, compiles. | |
| extend-from-literal-keeps-self | A writer that promises `@noescape self` and plans pieces with `plan.extend_from_slice(&[..])` of an array literal is taken to keep `self` (B0103), so the planners push their pieces one at a time. | extend-from-literal-keeps-self | types/display.charmi: the `Display` planners; types/text.charmi: `plan_structural` and the planners below it | `plan.extend_from_slice(&[.Text("["), .Operand(of)])` in a `@noescape self` writer compiles. | |
| scopes-copy-borrows-check | A copy of a field read through the check's context (`cx.source().scopes`), lent to a callee that keeps it, counts as a borrow of the context (B0002), so the scopes are read again from the module's index and types in a macro expansion's body are unimplemented. | scopes-copy-borrows-check | sema/body/block.charmi: `type_of` | `let scopes = cx.source().scopes`, lent to `type_of_syntax`, then `cx.report_all`, compiles. | |
| test-type-in-generic | A type of a `*_test` module given to a production generic as a `comptime` argument: the generic's body gets N0103 on each member it reads through the parameter (`Q.Key`), though the instance is made from test code.  The probe is a patch of the real code. | test-type-in-generic | sema/query/toy.charmi: kept its production name, `expect_calc_runs` and `expect_odd_warnings` are `pub(test)` | `toy.charmi` is `toy_test.charmi` and `./x next check` accepts it. | |
| test-type-satisfies | A type of a `*_test` module does not satisfy a production interface through a nested generic (T0301 "private to its module").  The probe is a patch of the real code. | test-type-satisfies | analysis/ranges/suite.charmi: kept its production name, its fixture helpers are `pub(test)` | `suite.charmi` is `suite_test.charmi` and `./x next check` accepts it. | |

## Ruled out
- `ctx-beside-struct` (`backend.x86_64.isel.Lx`, `backend.native.alloc.BlockWalk` holding no `Ctx`): the cause was
  `base.ctx.Ctx.bug` without `@noescape self`, fixed in base; a `Ctx` beside a `&mut` in a struct now compiles.

- "the installed compiler" in comments across `charmc2/src` (messages, labels, layouts, spellings probed from it): behaviour
  the new compiler reproduces on purpose, listed in `charmc2/tests/differences.tsv`; not a limit of the installed compiler.
- `sema/builtin/method_rows.charmi` edges quoting I0002 on integer methods: the table records what the installed compiler says.
- std/sync (`Tx`, `Rx`, `FirstError`) borrow-checker notes, std/thread attribute docs: older than the rewrite, designs rather than limits.
