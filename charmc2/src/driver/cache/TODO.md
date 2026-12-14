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
- `stats`, `clear`, and what `charmc cache` documents.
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

## Lane 3 (not done; lane 2 wired the query table only)

- Entries of kind `Function`, `Code`, `Shard`, `Build`, `TestVerdict`: the byte forms exist (lane 1); no
  producer or consumer is wired in `driver/build`.
- `--explain-cache` (`TableKey.explain` and `Observed` are ready for it) and `charmc cache` (dir, stats, clean).
- The compiler identity (`driver.build.caching`) hashes the executable on every command; memoize it by the
  executable's stat as spec 8.7 says, once the edit-suite budget (under 0.2 s for no edit) is measured.
- Remote cache, size limit tests through the driver, the edit suite with budgets on the compiler's sources.

### Lane 3 order and state (see `charmc2/ROADMAP.md` area 2)

1. `Function` entries around the analyses (`driver/build/analyze.charmi`); cold/warm equality test.  2. `Code` entries
(key adds tables, target, back end, options).  3. `--explain-cache`.  4. `charmc cache` (dir, stats, clean).
5. Memoize the compiler identity by the executable's stat.  6. `Shard`, `Build`, `TestVerdict` entries (the last
with `driver/test`).  7. Remote store: a local file store first, then HTTP; a wrong body is refused by its hash.
8. The edit suite with budgets.  Precedent: rustc incremental (red-green, `-Zincremental-verify-ich` = `--verify-cache`),
salsa backdating, Go `GOCACHE`.  State: the byte forms and the query-table wiring are on `rewrite` (`4014f151d8`); the entries below are not started.
Verify: `./x next test charmc2/src/driver/cache charmc2/src/driver/build`, the warm stage of the gate.
