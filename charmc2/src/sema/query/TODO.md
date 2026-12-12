# sema/query/: the query engine

Layer 5.  Depends on: `base`, `diag`.  Milestone 1, first in `sema/`.  It knows nothing about the language.

## Surface

- A query is declared once, as a value: its name, key type, result type, the function that computes it, and how
  to fingerprint a result.  The set of queries is closed and listed in `sema/TODO.md`.
- `Db.get(Q, key) Stop!&Result`: returns the cached result or computes it.  While a computation runs, every
  `get` it makes is recorded as a dependency of the result.
- **Cycles**: a query that (transitively) asks for itself gets a `Cycle` value naming the chain; the query's
  own code turns that into its diagnostic and a recovery result.  The engine never deadlocks and never recurses
  without bound: computations run on an explicit stack per worker.
- **Concurrency**: any worker may call `get`.  Two workers asking for the same key compute it once; the second
  waits for the first (or helps run other jobs while waiting).  Results are immutable once stored.
- **Diagnostics** produced while computing a result are stored with it and reported once, however many users
  the result has.
- **Fingerprints and reuse**: each result has a fingerprint of its *value*.  With a previous session's table
  loaded (the incremental cache), a result is reused without recomputing when the fingerprints of everything it
  read are unchanged ("green"); if recomputed and the fingerprint comes out equal, its users are not recomputed
  either (early cut-off).  A query whose inputs are cheaper to recompute than to verify is marked `volatile` and
  never stored.
- **Cancellation**: `get` returns `Cancelled` promptly when the session is cancelled; partially computed work
  is discarded, completed results stay valid.

## Invariants

- A result depends only on its key and on the results it read: computing it twice, on any worker, in any
  order, gives the same value, diagnostics and fingerprint.
- The engine holds no reference into a job's arena; results live in session memory.
- Overhead per `get` of a cached result: one hash lookup and one dependency record; no lock on the read path.

## Acceptance

- Unit tests with toy queries (arithmetic over a dependency graph): memoization, dependency recording, cycle
  reports with the right chain, early cut-off, reuse from a saved table after each kind of change.
- A stress test: 16 workers request overlapping keys of a deep random graph; every key is computed exactly once
  and all results equal the sequential run's.
- A cancellation test: cancelling during a long computation returns within a millisecond-scale bound and leaves
  the table consistent.
- Cost recorded: cached `get` under 50 ns, on one core.
