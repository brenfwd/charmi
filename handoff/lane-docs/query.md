# Lane: charmc2/src/sema/query (the query engine)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-query (branch rw-query).
Contract: `charmc2/src/sema/query/TODO.md`; `charmc2/PLAN.md` sections 3 (queries) and 6 (the speed budgets this
engine exists to meet); `charmc2/src/sema/TODO.md` for the list of queries that will be declared on it (you
implement none of them: the engine knows nothing about the language; test with toy queries).
`base/` (ids, `AppendTable`, `Fingerprint`/`Hasher`, `Ctx`, `Scratch`, `Stop`) and `diag/` (`Buf`, `Sink`) are
implemented: read their doc comments.  The job pool is being written in parallel in `charmc2/src/jobs/` (another
lane): you need from it only `wait(future)` with a result that is the value, `Cycle(chain of job tags)` or a
stop, and a way to make the future a second asker waits on.  Code against one small interface of your own with
exactly that, with a single-threaded and a simple threaded fake in tests; the design owner will send the real
paths when the pool's surface is stable.
This is the mechanism the whole incremental story rests on (re-check in a second, test verdicts cached by
fingerprint): design the record format first, in the module doc comment: what is stored per result (value,
fingerprint, dependency list, diagnostics), how "green" is verified without recomputing, early cut-off, what
`volatile` means, how a saved table is loaded and matched to the new session's keys (keys must be stable across
sessions: fingerprints of content, never session ids), and what the read path costs.  Send the design owner that
doc comment for confirmation before building the persistence part; build memoization, dependency recording and
same-stack cycle detection meanwhile.
There is no turn or context budget: finish the contract yourself, committing verified work as you go.
