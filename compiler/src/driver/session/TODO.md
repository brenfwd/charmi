# driver/session/: one compile, wired

Layer 8.  Depends on: every layer below, `jobs`, `driver/cache`.  Milestone 1.

## Surface

- `Session.open(settings, loader, pool, cache) Stop!Session`: holds the symbols, the files, the intern pool, the
  query engine, the diagnostics sink.
- `Session.check(roots) Stop!Report`, `Session.build(roots, outputs) Stop!Report`: run the pipeline:
  1. load the project and the module graph;
  2. parse and index reachable files (parallel, cached by content);
  3. start from the roots (`sema/entry`): ask for bodies; each body job checks, lowers; then `analysis/` runs per
     function in call-graph level order (summaries first, then the function checks, both parallel within a
     level); then the back end emits the function;
  4. whole-program checks on summaries and, after emission, on frame sizes;
  5. back end `finish`, link, write outputs.
  The stages are not phases over the whole program: a function may be emitted while another file is still being
  parsed.  The only barriers are the ones the language needs (a call-graph level before its callers; summaries
  of a recursive component together; whole-program checks last).
- `Report`: diagnostics in reporting order, the outputs written, timings, and the input log.
- **Long-lived sessions** for the daemon and the language server: `Session.update(changed files)` produces a new
  revision that shares everything unchanged with the previous one; readers of the old revision keep a
  consistent view until they finish.  Results are reused through the query engine's fingerprints.
- **Partial results**: when the program has errors, everything that could be computed still is (other files
  are checked, tools get facts); only emission of the affected functions and the link are skipped.

## Invariants

- The report of a compile is identical for any thread count, with or without a warm cache, in a fresh process
  or in a long-lived session at the same revision.
- A session never reads the file system except through its loader, so a compile can be replayed from its
  input log.

## Acceptance

- The corpus through `check`, `build` and `run` (milestone 1 subset first).
- Determinism tests: the same program with 1 and 16 threads, cold and warm, gives byte-identical reports and
  outputs.
- A revision test: edit, update, check, repeated 100 times over a fixture project with random single-file
  edits, always equals a fresh session's report on the same files.

## Rules the query engine and the pool hand to the session

- The pool outlives every generation of the engine (parked futures are released with their generation).
- When any job ends with a real stop (not `Abandoned`), the session is cancelled at once: members of a cycle
  that are parked wait for the cycle to close and rely on cancellation to be released.
- A stop of `Exhausted` is reported as a fatal error that names the limit and how to raise it; `Bug` and
  `Unimplemented` as the conventions in `compiler/TODO.md` say.
- Each job gets its own `Db` (the engine's per-job handle); a compute function never hands its `get`s to jobs
  it spawns.
- After each revision the session asks `engine.wasteful()` and takes `next_compact()` instead of `next()` when
  it says so.
