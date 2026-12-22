# driver/cache/: what is remembered between compiles

Layer 8.  Depends on: `base`, `source`, `diag`, `sema/query` (the table format), `cir` and `backend` (their
fingerprints).  Milestone 6 (a no-op cache with the same interface exists from milestone 1).
The user-visible contract is section 8.7 of the specification: a compile with the cache reports, writes and
prints exactly what the same compile without it does; entries are relocatable; the directory is private to its
owner; size limit, `--no-cache`, `--explain-cache`, the remote cache protocol.  The namespaces that section
names describe the previous implementation; this contract replaces them, and the section is rewritten.

## What is cached, and its key

| Entry | Key | Holds |
|---|---|---|
| query results | the session's query table: per result, its fingerprint and the fingerprints it read | values of the queries marked cacheable; diagnostics |
| function | `cir.fingerprint` + the summaries it used + settings | `Proofs`, `Defers`, the function's summary, its diagnostics |
| code | function fingerprint + tables + target + back end + options | the emitted function (machine code or bitcode) |
| shard object | hash of the shard's inputs | the object file and frame sizes (LLVM back end) |
| build | settings + the input log | everything needed to replay a compile whose inputs did not change |
| test verdict | fingerprint of what the test reaches + files read + settings | passed, with its captured output |

All keys are built from content hashes and stable names; none contains an absolute path, an id or a time.

## Surface

- `Cache`: `get(kind, key)`, `put(kind, key, bytes)`; local store under the user's cache directory (atomic
  writes, corrupt or truncated entries ignored and replaced, least-recently-used eviction to the size limit),
  optional remote store (read on a local miss; upload only when asked; an entry is verified against its hash
  before use).
- `explain(...)`: for `--explain-cache`: hit, or the first input that differs, in the user's terms.
- `stats`, `clear`, and what `charmi cache` documents.
- A `NullCache` with the same interface.

## Rules

- A cached entry is used only when recomputation is *known* to give the same bytes: the key covers every input
  the computation can read.  A computation that read something its key does not cover (the input log shows it)
  is not stored.
- Verification mode (a test switch): recompute on every hit and compare; any difference is a failure naming
  the entry.  The CI runs the corpus once in this mode.
- Granularity is chosen by measurement: an entry kind is kept only if a hit costs less than recomputing.

## Acceptance

- The specification's contract as tests: the corpus run twice (cold, warm) gives identical reports and
  outputs; with the cache directory copied to another path and another checkout location, the second run hits.
- Edit suite with budgets, on the compiler's own sources: no edit: under 0.2 s; a comment edit: no function is
  re-analyzed; a one-body edit: that function and only callers whose summaries changed are re-analyzed, under
  1 s; a signature edit in a widely used module: bounded by its users.
- Corruption tests: truncated, bit-flipped and wrong-key entries are ignored and replaced.
- Remote cache tests against a local file store and a local HTTP server, including a server that returns a
  wrong body.

## Decided: source files are not cached between sessions

Lexing, parsing and indexing are fast enough to redo (the parser reads more than two million lines a second on
one core; the index of a whole program is tens of milliseconds), so there is no per-file entry: a cold session
parses and indexes every reachable file, in parallel, and reuse starts at the query table.  Inside a
long-lived session a file's tree and index are kept by content key.  `index/` records the measured numbers.

## Lane 3 (done: the entries and `--explain-cache`; what remains is below)

- Wired in `driver/build` (`reuse`, `memo`, `replay`): `Function` (proofs and decisions, keyed by the function's
  fingerprint and the digest of the types its locals reach), `Code` (keyed by the LIR text), `Shard` (the LLVM
  object, keyed by its bitcode), `Build` (status, diagnostics and object, keyed by the compiler, settings, command
  and every loaded file's path and hash).  A warm build replays; a one-body edit analyzes and compiles that one
  function and relinks; `--verify-cache` compares every kind it used, then a whole fresh compile.
- `charmi cache dir|stats|clean [--dry-run]` (`driver/build/cache_command.charmi`, one row in `cli`).  The compiler identity is
  kept in `DIR/compiler.id` by the executable's path, size and mtime (a record that is cut or flipped is
  rehashed and replaced).  `driver/build/caching_invariants_test` pins: every kind is explained and
  verified or named as without a producer, a moved cache directory still hits.  Precedent: rustc incremental
  red-green and `-Zincremental-verify-ich` (`--verify-cache`), Go GOCACHE action ids (relocatable keys).
- `--explain-cache` prints `cache: KIND NAME: hit` or `miss: WHY` per entry (spec 8.7; CLI help).

## Rows left

| Row | What | Owner |
|---|---|---|
| remote store | `[cache] remote`, `CHARMI_REMOTE_CACHE`: read on a local miss, verified against the entry's hash, upload only with a flag; tests against a file store and a local HTTP server, including a wrong body | cache lane 4 |
| `Function` summaries | the entry holds an empty summary and no diagnostics: store the borrow summary and the diagnostics of a function with errors once `driver/build` schedules summaries bottom-up | `driver/build` |
| `Shard` frames | the entry holds the object only: add LLVM's frame sizes when the stack-bound check reads them; several shards when `driver/build` assigns them | `driver/build` |
| test verdicts | `TestVerdict` has its byte form (lane 1) and no producer: needs the test runner | `driver/test` |
| build steps | `Step` has no producer that `--explain-cache` prints: `driver.build.steps` stores a step's key and prints `Building ..` when it runs one | `driver/build` |
| input log | the `Build` key hashes the files the session loaded; reads after the load (`@embed_file`, build steps, header probes) join it when `sema` and `driver/build` read through `source.inputlog` | `driver/build` |
| edit-suite budgets | the budgets in Acceptance, measured on the compiler's own sources | cache lane 4 |

## Gaps tests/unit skips

What tests/unit tests and this directory does not do yet: each row is skipped by `@gap` on the tests
that need it (tests/unit/gaps.py).  A row goes, with its decorators, when the work lands.
- gap: build-cache counters, store layout and invalidation of tests/unit/test_incremental.py
