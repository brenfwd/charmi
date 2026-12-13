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
| `stat-uid-offset` | `std.sys.linux.STAT_UID`, `std.sys.macos.STAT_UID` | writes `struct stat`'s `st_uid` offset per C library; tests/unit/test_stat_uid_offset.py checks it against LLVM-libc's headers | a seventh `sys.c_layout` word, read from the target's headers like the other six (no probe: `@intrinsic` is std's only, I0002) |
| `comptime-if-capture` | `jobs.job.owned`, `jobs.job.held_by` | two closures, one per branch of a `comptime if` outside them | one closure whose body has the `comptime if` (N0001 today: the capture is not found) |
