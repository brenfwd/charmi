# jobs/: the worker pool

Layer 1.  Depends on: `base`.  Milestone 1.

## Surface

- `Pool`: N workers (default: the number of cores; `--threads N`; 1 gives a fully sequential run on the calling
  thread, which every test of determinism compares against).
- `spawn(job)`, `scope(fn)`: structured concurrency: a scope does not return until every job spawned inside it
  has finished, and a job may borrow from the scope's stack.  Jobs are stolen between workers' queues
  (work stealing), so a job that spawns many small jobs spreads them without a global lock.
- `wait(future)`: a job that needs another job's result helps run other jobs while waiting; it never blocks a
  worker idle.  The query engine uses this for two workers that want the same query.
- **Job classes** with separate concurrency limits: ordinary jobs up to the pool size; memory-heavy jobs (the
  LLVM shards, links) up to a limit computed from the memory budget.  A class limit is a property of the pool,
  not something callers implement with their own semaphores.
- **Cancellation**: a `Cancel` token per session, checked by jobs (`base.Ctx.check`); after cancellation no new
  job starts and `scope` returns `Cancelled` when the running ones have stopped.
- **Scratch arenas**: each worker owns reusable arenas and lends one to each job (`base.Scratch`); an arena is
  reset, not freed, between jobs.
- **Accounting**: per job class, time and peak arena size, for `--timings` and for the budgets in `PLAN.md`.

## Invariants

- No job's result depends on which worker ran it or when.  The pool offers no way to observe either.
- A panic-free guarantee: a job that fails returns its error to the scope; nothing is left half-run.
- With `--threads 1` there is no second thread at all (needed for platforms and tests without threads).

## Acceptance

Done (jobs/*.charmi, specs/tla/jobs) unless marked open:

- [x] Unit tests: scopes with nested spawns, stealing under imbalance, class limits respected under load,
  cancellation while 10,000 jobs are queued, `wait` on a dependency chain as deep as the pool's stack allows.
- [x] Scaling, restated as what the pool controls (no wall-clock assertion anywhere): with N slots and N or
  more ready jobs no thread idles (`Stats.idle_while_ready` is 0 in seeded runs), and the pool's own cost
  per job (record allocations, lock acquisitions, wake-ups) is counted and bounded; the measured wall-clock
  table is information in the module's doc comment.
- [x] A randomized-schedule test mode (`Schedule.Seeded`): the same seed replays a schedule on one thread;
  stress over seeds on four threads, repeated under the release profile.
- [x] The one budget: nested fan-out (scopes, futures, sleeping waiters, spare threads) never runs more jobs
  than the budget.
- [x] The wait protocol (queued, running, sleeping-on, done; the slot hand-off; the cycle check; futures made
  lazily for a running producer) model-checked in specs/tla/jobs.
- [x] `JobId`, `future_for`, `Future.complete` / `fail`, `grow_stack` (100,000-deep nesting).
- [x] The jobserver: a GNU make compatible fifo jobserver (`--jobserver-auth=fifo:PATH` in `MAKEFLAGS`, the
  implicit slot never returned), as client and as server, behind the `Tokens` seam (jobs/jobserver.charmi;
  std `fs.make_fifo`, `OpenOptions.nonblocking`).
