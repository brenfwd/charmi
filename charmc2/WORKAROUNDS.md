# Installed-compiler workarounds

Code that should compile but does not on the installed compiler carries `// TODO(workaround/<id>): ...`
on the line above it.  Each id has a row here and a probe, `tests/workarounds/<id>.charmi`: the natural
form, refused today.  When a probe compiles, the workaround goes and so do its row and probe.

| id | where | what the code does instead | the natural form |
|---|---|---|---|
| `noescape-fiber-join` | `jobs.Job.grow_stack_sized` | copies the bytes of `self` and `f` through `memcpy` so the fiber holds no loans, and vouches for `@noescape` itself | spawn `f` on the fiber and join it; a joined fiber keeps nothing (B0103 today) |
| `scoped-allocator-view` | `jobs.Scope.loans` (`std.thread.Loans.hold`) | `Loans.hold` is a fiber-kind spawn, and jobs checks `F.send` itself | the scoped-thread kind, whose closures may share read-only data holding an `Allocator` view (C0005 today) |
| `closure-loans-reflection` | `jobs.Job.spawn_future`, `jobs.Scope.spawn_class` | moves each closure through `std.thread.run_owned` or `std.thread.Loans.hold` to get the compiler's spawn checks | a comptime question on the closure type (`F.borrows`), or a `&mut` receiver that keeps the closure's loans |
| `closure-move-capture` | `jobs.job.owned`, `jobs.job.held_by` | copies the bytes of a free closure that is not copyable instead of moving it out | a closure run once moves its capture out (L0106 today) |
| `comptime-if-capture` | `jobs.job.owned`, `jobs.job.held_by` | two closures, one per branch of a `comptime if` outside them | one closure whose body has the `comptime if` (N0001 today: the capture is not found) |
| `mutex-guard-keeps-self` | `base.ctx.Scratch` (the stop reason), `base.ctx.Ctx.bug` | keeps the reason lock-free in the job's `Scratch`: an atomic state, the stop's code and the static text's address and length | a `Mutex(?StopReason)` in the `Ctx`, recorded under its lock by `bug(@noescape self)` (B0103 today: `lock()` is taken to keep `self`) |
| `extend-from-literal-keeps-self` | `types.display.Display` planners, `types.text.plan_structural` | pushes each piece with its own `push` | `plan.extend_from_slice(&[.Text("["), .Operand(of)])` in a writer that promises `@noescape self` (B0103 today) |
| `scopes-copy-borrows-check` | `sema.body.block.type_of` | reads the item's scopes again from the module's index (and leaves types in a macro expansion's body unimplemented) | `let scopes = cx.source().scopes`, lent to `type_of_syntax`, then `cx.report_all` (B0002 today: the copy counts as a borrow of `cx`) |
