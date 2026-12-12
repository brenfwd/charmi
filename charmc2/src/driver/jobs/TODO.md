# driver/jobs/: the worker pool

Layer 8.  Depends on: `base`.  Milestone 1.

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

- Unit tests: scopes with nested spawns, stealing under imbalance, class limits respected under load,
  cancellation while 10,000 jobs are queued, `wait` on a dependency chain as deep as the pool's stack allows.
- A scaling test: a compute-bound job graph reaches at least 12x speed-up on 16 cores.
- Thread-sanitizer-style stress where the platform has the tool; otherwise a randomized-schedule test mode in
  which the pool picks the next job with a seeded generator and the same seed reproduces a failure.
