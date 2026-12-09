# `charmi code`: semantic queries and verified edits for agents

Status: design (2026-12-09), merged from three independent designs.  Credits per section: (A) Opus, this file's first
version; (B) Neon, `scratch/agent-lsp-neon.md`; (C) Fable, `scratch/agent-lsp-fable.md`.  Decisions marked "Decided
(coordinator, 2026-12-09)" may still be overridden by the user.

## Why

An agent that wants to find, understand, fix or restructure Charmi code today picks between engines that disagree:

| Need | Today | Engine |
|---|---|---|
| hover, definition, signature, check of a file | `./x hover\|def\|sig\|check` (tools/xcli/lsp.py, 517 lines) | its own JSON-RPC client; spawns `charmc lsp` per call, one document |
| uses, find, outline | `./x uses\|find\|outline` | regex over text |
| rename, move | `charmi rename`, `charmi move` (lsp/rename, refactor, movedecl) | own program analysis; `--map`/`--batch` TSVs; no dirty check |
| machine fixes, rules | `charmi fix [--rule] [-e]` (fixcmd, fix_program) | own analysis; refuses a dirty git tree (not jj) |
| lint fixes, format | `charmi fmt [--fix]` | parse only |
| diagnostics | `charmi check`, editor | compiler / server |

Three spellings of "show, do not write" (`--dry-run`, `--diff`, `--check`), three batch formats, three write
policies.  An agent making 30 queries waits minutes and falls back to regex, which is wrong on shadowing, methods and
re-exports.  The server has what is needed (index, `refindex`, rename, actions, hover, fmt lints, watcher); missing
are a front end shaped for agents and a warm cache behind it.

### Measured baselines (all 2026-12-09, Linux x86_64)

| Source | Measurement |
|---|---|
| (A) | `./x hover charmc/src/lsp/rename.charmi:642` 11.0 s; `charmc check` of one charmc file 78.9 s |
| (B) | `./x hover charmc/src/lsp/server.charmi:100` 285-342 ms; `./x check std/compress/lz4.charmi` 971 ms; `./x check charmc/src/sema/ffi.charmi` 57.7 s; Tuff (722 files, 340k LOC) `charmc check` cold 295.8 s, warm disk cache 9.3 s.  charmc/src + std: 830 files, 570k LOC |
| (C) | a file importing the compiler checks in 8-10 s; `rename std.fs.Fs.write_file` over the tree 16.1 s at -O2, 1.2 GB RSS (docs/checklists/w23-fx-rename.md) |

The numbers differ by file, build (-O2 vs dev) and host load; step 0 re-measures on one script and fixes the targets.
Not yet measured and needed: charmc start-up, RSS of one held charmc analysis, phase split (parse, sema, index), the
stat-walk cost, std support for unix sockets and `flock`.

## Name and tree

**Decided (coordinator, 2026-12-09):** `charmi code VERB`.  `charmi lsp` stays the editor's stdio endpoint only (it
refuses a terminal stdin, so an agent cannot hang on it, C).  Not `lsp` (half the tree is not LSP: transactions,
undo, structural rewrite; A, B, C agree).  Rejected: `charmi ide`, `charmi refactor`, flat top-level verbs.

**Decided (coordinator, 2026-12-09):** deleted without aliases: top-level `charmi fix`, `charmi rename`,
`charmi move`; `charmi fmt --fix`; `--map` and `--batch` TSVs; `--diff`; `--allow-dirty`.  A removed command's usage
error names its replacement (an error, not an alias; C).  `check`, `fmt`, `doc`, `audit` and `explain` stay and
share one diagnostic JSON record (below).

### One target grammar for every verb (C)

**Decided (coordinator, 2026-12-09).**

```
TARGET := MODULE.NAME[.MEMBER]      std.fs.Fs.write_file       through imports
        | FILE:NAME[.MEMBER]        src/util.charmi:Point.x    a declaration of FILE's module
        | FILE:LINE:WORD            src/util.charmi:12:helper  that word on that line (WORD#2: second occurrence)
        | FILE:LINE:'text'          src/util.charmi:12:'a + b' an expression, quoted, matched once on the line
        | FILE:LINE:COL             byte column, 1-based: accepted, never needed
        | FILE:LINE                 every name on the line (reads only)
        | NAME                      workspace symbol; reads answer up to 5 candidates, writes refuse when ambiguous
RANGE  := FILE:A-B | FILE:LINE:'text' | FILE:NAME (the whole declaration)
```

Agents know names and can quote text; they get columns wrong on repeated words and multi-byte characters (C).
**Round trip**: every location the tool prints is a valid TARGET, tested for every verb.  An ambiguous SYMBOL lists
the candidates (`file:line:col kind name`), exit 2; never a silent pick (A).

### Read verbs

| Verb | Args | Answers |
|---|---|---|
| `find` | `TARGET... [--body] [--refs N]` | definition range, kind, visibility, signature, first doc paragraph, reference counts by file |
| `refs` | `TARGET... [--in PATH] [--kind call\|read\|write\|import\|doc]` | uses grouped by file and enclosing declaration |
| `hover` | `TARGET...` | type, signature, constant value, instance note |
| `doc` | `TARGET [--members]` | full `///` text and signature; a type's members, a module's public items |
| `members` | `TARGET` | what can be called on this value or type, with signatures (C; replaces B's `complete`) |
| `outline` | `FILE... [-k PAT] [--pub]` | declarations with `start-end` |
| `symbols` | `QUERY [--kind K] [PATH...]` | workspace symbols, fuzzy (needs the new `workspace/symbol`) |
| `calls` | `TARGET [--in\|--out] [--depth N]` | callers or callees (callgraph stage data) |
| `impls` | `TRAIT\|TYPE` | implementations both ways (A) |
| `search` | `-e 'PATTERN' [PATH...]` | typed structural matches: the `.Code` patterns of `fix -e`, without a replacement; the dry run before any `rewrite` (C) |
| `diag` | `[PATH...] [--code C] [--severity S] [--fixable] [--no-lints]` | compiler diagnostics and fmt-plugin lints, each with its fixes and names/ids |
| `actions` | `RANGE` | refactors offered there, with ids |
| `q` | script on stdin | several read verbs, one validation, one answer per script line |
| `status` | `[--timings] [--stop]` | daemon, caches, counted work, per-verb latency histogram |
| `daemon` | `status\|stop\|restart\|gc` | explicit control (B); normally never typed |

Type-of-expression is `hover` on a quoted-text target; there is no separate `type` verb.  Read verbs stop at
`Goal.Front` (parse to sema plus index, skipping CIR, borrow/range/linearity checkers and fmt plugins); `diag` and
writes run to `Goal.Done` (B).

### Write verbs (all transactions)

| Verb | Args | Does |
|---|---|---|
| `fix` | `[PATH...] [--safe \| CODE[.FIX]...]` | every matching fix to a fixed point (was `charmi fix` compiler fixes and `fmt --fix`); `[lints]` in charmi.toml decides which lints are on |
| `apply` | `ID...` or `-` | listed fixes/actions by id; or a script of write verbs as one transaction |
| `rewrite` | `-e 'PAT => REPL'... \| --rule FILE\|-  [PATH...] [--typed]` | typed structural rewrite (was `fix -e/--rule`) |
| `rename` | `TARGET NEW [PATH...]` | symbols and modules (file rename + import rewrite) |
| `move` | `TARGET DEST.charmi [--keep-forwarders]` or `OLD.charmi NEW.charmi` | declarations or modules, rewriting imports |
| `imports` | `[PATHS] [--add-only]` | sort, dedupe, drop unused, add missing (A); also `fix N0001.import` |
| `extract` | `RANGE --fn NAME \| --const NAME \| --let NAME [--to FILE]` | new: captures become parameters, linear values moved explicitly |
| `inline` | `TARGET [--at TARGET]` | new: a local, a const, a one-expression fn |
| `undo` | `[TXN]` | restores the pre-images of the last (or named) transaction |

Common flags: `--json`, `--dry-run`, `--check`, `--no-daemon`, `--stats`, `--max N`, `--timeout S`, `-k REGEX`,
`-C N`.  `charmi fmt` stays top-level: formatting is syntax-only and needs no daemon (C; resolves A's open question).

Exit codes (C): 0 done or answered; 1 findings (`diag` has errors, `--check` has pending edits); 2 usage, unknown or
ambiguous target; 3 refused, nothing written; 4 files changed under the plan (retry); 5 no semantic answer, answered
from syntax (first line `note: FILE does not type-check (N errors): answers from syntax`).  A daemon unavailable is
never an exit: the command runs one-shot.

## Output (C, with B's versioned JSON)

**Decided (coordinator, 2026-12-09):** compact text in `./x grep` shape: path once, then `LINE [decl A-B] source`;
columns omitted (the quoted-word form names the place); no absolute paths, no banner, no echo of a lone query, no
ANSI off a TTY.  `--json` is versioned NDJSON, one record per line, the last a summary; it is not LSP JSON
(workspace-relative paths, byte columns, no URIs).

```
$ charmi code find Fs.write_file
std.fs.Fs.write_file  pub fn  std/fs.charmi:412-431
  fn write_file(self: &Self, path: []u8, data: []u8) FsError!void
  Writes `data` to `path`, replacing the file.
  37 refs in 12 files: charmc/src/build/driver.charmi 6, charmc/src/fmt/cli.charmi 3, tests/run 11 (+9 files)

$ charmi code diag src
src/main.charmi
  6:18 [main 3-9] error T0001 mismatched types: expected `i32`, found `usize`
    a1c3 T0001.cast    safe    xs.len() as i32
    9e02 T0001.retype  review  let n: usize
1 error in 1 of 9 files; 2 fixes (1 safe): charmi code fix --safe src

$ charmi code rename src/util.charmi:Point.x px
renamed Point.x -> px: 14 edits in 5 files, verified (2 analyses), txn 3f2a
errors 0 -> 0; undo: charmi code undo
```

```
{"v":1,"t":"ref","target":"std.fs.Fs.write_file","path":"charmc/src/fmt/cli.charmi","line":498,"col":9,"decl":{"name":"write_atomic","start":483,"end":506},"text":"...","kind":"call","at":"charmc/src/fmt/cli.charmi:498:write_file"}
{"v":1,"t":"summary","records":3,"truncated":0,"stats":{"analyses":0,"cache":"hit"}}
```

A refusal is at most three lines: what, where, the next command.

**One diagnostic record.**  The `diag` record is `build/events.charmi`'s record plus `id` and fix `id`/`name`;
`charmi check --error-format=json`, `audit --format=json` and `code diag` emit it from one writer (C).

**Token budget, tested by output bytes on a golden scenario set (C).**  A truncated answer ends with the exact
command that gives the rest (`+17 refs: --in charmc/src/lsp`, never a page token).

| Call | Default cap | Budget |
|---|---|---|
| `find` | 1 definition, 3 ref files named | 120 tokens per name |
| `hover` | 10 lines per target | 60 per target |
| `refs` | 20 refs, then counts per remaining file | 25 per ref |
| `diag` | 20 diagnostics, 3 fixes each, then counts by code | 40 per diagnostic, 15 per fix |
| a write | summary, per-file counts, error delta | 80 plus 8 per file |
| `--dry-run` | 150 diff lines, then a per-file stat and `--full` | - |

**Fewer, fatter answers (C).**  `find` is definition + signature + doc + reference summary; `diag` carries its fixes;
a write carries its error delta and the remaining diagnostics of the declarations it touched, so no `diag` follows a
fix.  `q` batches reads:

```
charmi code q <<'EOF'
find Fs.write_file
hover src/main.charmi:6
refs src/util.charmi:Point.x --in src
EOF
```

Each answer follows `== <the line>`; a failing line says so and the rest answer; the exit is the highest.  `apply -`
is the write form.

## Fix names and site ids (C)

**Decided (coordinator, 2026-12-09).**  A fix has a *name* stable across runs and releases, `CODE.kebab-name`
(`T0001.cast`, `L0203.delete-release`, `N0001.import`; refactors `refactor.match-to-is`), kept in one table that
`charmi explain CODE` also prints (today they are title strings in actions_diag.charmi).  A *site id* is 4+ hex digits
of a hash of: fix name, package-relative path, the enclosing declaration path, the normalized text of the primary
span, and its ordinal among equal spans in that declaration.  No line number is hashed, so an id survives edits
elsewhere and reformatting; the shortest unique prefix is printed.  `apply a1c3` applies one site; `fix --safe`
every `MachineApplicable` fix to a fixed point; `fix T0001.cast src` one kind.  `review` fixes only by id or name.  An
id that no longer resolves exits 4 and prints the current diagnostics of that declaration.  Rule for every lint
(A): a fix is a code action first; the CLI gets it free.  Property tests: stable under edits elsewhere and reformat,
distinct for equal spans, prefix lengthens on collision.

## Transactions: one engine for every write verb

**Decided (coordinator, 2026-12-09)** (C + B), one module `code.txn` under `fix`, `apply`, `rewrite`, `rename`,
`move`, `extract`, `inline`, `imports`; the planners (fixcmd, fix_program, rename, refactor, movedecl) keep their
logic and lose argument parsing, writing, verifying and dirty checks.

1. **Snapshot** the content hash of every file the plan reads; take the per-workspace write lock (serializes
   parallel subagents; B).
2. **Plan** edits as in-memory overlays (`ds.overlay_of`, already used by lsp/analysis; B).  Nothing touches disk.
3. **Verify**: re-analyze each affected program with the overlays.  Rule: **no new error identity**, identity being
   (code, declaration path, message), not today's "more errors than before" count, which lets one error replace
   another; it also works in a tree that does not compile (C).  Touched files are formatted if format-clean before.
4. **Commit** with compare-and-swap: each file must still have its snapshot hash (else exit 4 after one automatic
   re-plan; B also re-checks mtime+size+hash right before the rename).  Write the journal (pre-images, manifest) to
   `target/charmi-code/txn/ID/`, then each file to a temp beside it, fsync, rename.  Created files and module moves are
   journal entries.  A journal found incomplete at the next invocation is rolled back first (crash consistency; POSIX
   has no multi-file rename).  The daemon refreshes its hashes for the written files, so the next query is warm (B).
5. **Report**: summary, per-file counts, error delta, transaction id.

- **Rollback granularity (B).**  `fix` and `rewrite` keep `fix.typed`'s per-site rule: a site that adds an error is
  dropped alone and listed in `skipped[]` with its code, the rest land.  `rename`, `move`, `extract`, `inline` abort
  whole: exit 3, nothing written, the offending error printed.
- **`--dry-run`** runs 1-3 in full and prints a unified diff (capped; `--full`), exit 0; `--check` is the same and
  exits 1 when edits are pending.
- **`apply -`** replaces both TSV layouts: one write verb per line, each planned on the overlays the previous left,
  verified once at the end (`--verify-each` names the failing line), one journal entry, one undo:
  ```
  charmi code apply - <<'EOF'
  rename std.fiber.Inbox Channel
  move std/fiber.charmi:Channel std/sync.charmi
  rewrite -e 'InboxSender($t) => Sender($t)'
  EOF
  ```
- **Never refuse a dirty tree (C + B).**  **Decided (coordinator, 2026-12-09).**  A jj working copy is always dirty,
  the old check was git-only, and agents run writes mid-edit by definition.  The protection is the journal:
  `charmi code undo` restores the pre-images and refuses per file when a file changed since the transaction.  The
  tool never calls git or jj.  `--require-clean` for CI and release scripts only, through one probe that knows both.
- **Editors.**  An unsaved buffer is invisible to the transaction (disk is what agents share); the editor's server
  learns of the write via `workspace/didChangeWatchedFiles`.

## Daemon: a cache with disk as the truth

**Decided (coordinator, 2026-12-09)** (C; memory C + B; socket A).

- **Protocol.**  Not an LSP session: the client sends `{protocol version, charmc build id, cwd, argv, the few env
  values that matter, stdin}` in one length-prefixed frame and receives `stdout`/`stderr` chunks and an exit code.
  The daemon runs the same `code.main(argv)` as one-shot with a warm cache behind it, so **output is byte-identical
  with and without the daemon**; the golden suite runs in both modes and a difference is a bug.  The client is a
  branch at the top of `main` (same static binary, ~150 lines).  `$/cancel` on SIGINT.  No `didOpen`, no watcher
  session, no document state.
- **Identity.**  One daemon per (workspace root real path, charmc build id, std real path); one per worktree, not one
  multi-workspace process (B: no cross-workspace lock contention, bounded RSS).  A rebuilt charmc is another build
  id, so a new compiler never talks to an old daemon; the old one exits when its binary is replaced.  Socket and lock
  `$XDG_RUNTIME_DIR/charmi/code-HASH.sock` (macOS `$TMPDIR`, Windows a named pipe); directory 0700, socket 0600,
  **peer-uid check** (`SO_PEERCRED`/`getpeereid`) (A).
- **Start.**  Connect; on ENOENT/ECONNREFUSED take `flock` on `<sock>.lock`, re-check, spawn detached (setsid, log
  capped at 1 MiB), wait for the ready line on a pipe (an event, not a sleep), send the request.  TLA+ spec for the
  start/connect/stop races (charmi-tla; A).
- **Truth is the disk, validated on every request.**  Each cached analysis carries a fingerprint of its inputs (path,
  size, mtime, inode; content hash on a mismatch; the build-input log `build.inputs` that buildcache uses, B).  A
  request stats the inputs of the programs it touches (~1 ms per 500 files) and answers from cache only on a match.
  inotify (`server_watch`) only starts re-analysis early and lets a request join the analysis in flight; a lost event
  costs latency, never correctness.  Writes re-verify from disk hashes regardless (B).
- **Memory.**  Budget `min(1 GiB, 1/8 of the cgroup's memory.max)` (`[code] daemon-memory`); after each analysis
  compare RSS and evict LRU programs; one program over budget is answered, then dropped.  Read the cgroup's
  `memory.current`/`memory.max` and shed all cached analyses above 70%.  Set `oom_score_adj` high: if something must
  die in `charmi.slice` it is a cache.  The daemon inherits the caller's cgroup (under `./x`, `charmi.slice`).  At
  most **3 live daemons per user** via a registry directory of sockets; a fourth asks the longest-idle one to exit.
  Drop `Cir` arenas right after diagnostics are extracted; keep `Index` + `FileRefs` + compact diagnostics (B).
  RSS of a held charmc analysis is unknown (a rename peaked at 1.2 GB): step 0 measures; if over budget the daemon
  keeps the disk tiers only for that program.
- **Lifetime.**  Exit after 10 minutes idle (the idle-timeout setting), when the workspace root is gone (a pruned jj
  worktree), the socket is unlinked, the binary is replaced, or after 8 hours.  A watchdog aborts a request past twice
  its deadline (docs/lsp.md "compiler bug that loops"); the client then answers one-shot.
- **Concurrency.**  One compiler thread plus an accept thread; cached reads are served at the existing analysis
  checkpoints; writers serialize on the workspace lock.  The editor's `charmi lsp` stays a separate process; the two
  share only the content-addressed disk tiers (written atomically).  One shared host is step 7, only if measured.
- **One-shot fallback.**  `--no-daemon`, the daemon-off setting, CI, no runtime dir, a spawn failure, a daemon that
  died mid-request (retried once), or over budget: same code, same output, disk tiers still apply.

## Speed: three tiers

**Decided (coordinator, 2026-12-09)** (C; B's diagnosis).  Keeping the process alive fixes only the *unchanged* case.
After a one-line edit in charmc, today's analysis re-runs the whole transitive sema (8-58 s) per document, and
`refindex` clears the *entire* `RefCache` on any single-file change (B).  So the disk tiers are **required** for the
post-edit case, not optional:

1. **Program analyses in memory**: one per program root (an entry module, as fix_program and rename plan them), not one
   per document as the editor server keeps; any file of the program is answered from it; LRU.
2. **Closure-keyed facts on disk** (`~/.cache/charmi`, new `code` namespace): a file's `FileRefs` (occurrences by
   def) and declaration facts (signature, doc, range), keyed by the hash of the file, its transitive imports and the
   build id, plus the recorded input log (a program with unlogged inputs, e.g. comptime file reads or `@embed`, is not
   stored).  A leaf edit invalidates that file only; per-file `RefCache` invalidation replaces the whole-cache wipe.
   The SCIP idea with a compiler-exact key.  One-shot reads it too, so cold is not slow.
3. **charmc's own caches**: analysis opens the `ct` (comptime) and `check` (per-function) sessions the driver opens
   (build/driver.charmi, sema/ct_cache.charmi), which the server skips today.  Immutable `std` and unchanged
   dependency `Ast`/`Resolve`/sema results are shared across documents (B: the single biggest win).

### Targets (warm daemon, -O2, idle host)

Warm read p50 **15-30 ms**; **1.5 s after a leaf edit in charmc** (p95 4 s).

| Scenario | p50 | p95 | Today (see baselines) |
|---|---|---|---|
| client overhead (connect, forward, print) | 3 ms | 10 ms | - |
| warm, unchanged: `find hover doc outline members` | 15 ms (small file) to 30 ms (Tuff-size) | 50 ms | 0.3-11 s |
| warm, unchanged: `refs symbols diag` | 40 ms (B: refs <= 80 ms on Tuff) | 120 ms | 1-10 s |
| after a leaf edit, small | 150 ms | 400 ms | ~1 s |
| after a leaf edit, charmc (tiers 2+3 in) | 1.5 s | 4 s | 8-58 s |
| `diag` after a leaf edit, Tuff | 1.5 s (B) | - | 9.3 s warm disk |
| cold daemon start + first query, charmc | 8 s (B) | 15 s | 8-79 s |
| `rename`, 50 refs, small, warm | 500 ms | 1.5 s | seconds |
| `rename` over the whole tree (the w23 case) | 5 s | 10 s | 16.1 s |
| daemon RSS on charmc | within the budget above, else disk tiers only | | |

**Tests assert counted work and output bytes, never time.**  **Decided (coordinator, 2026-12-09).**  `--stats`
prints `analyses= parses= stats= hashed= tier1= tier2= bytes_out=`.  Tests assert a repeated query is `analyses=0
parses=0`, a leaf edit is `analyses=1`, a comment-only edit re-verifies nothing downstream, and `bytes_out` is within
the token budget (like `tests/lsp/test_references_bound.py`).  Wall time is a `performance`-stage benchmark over a
fixed script (hello, `examples/minecraft`, `charmc/src`; 20 queries, 5 edits, 3 writes) reporting p50/p95 per verb
with the phase split `connect validate analyze answer render`; `status --timings` shows the live histogram (last
1,000 requests) and the cache hit rate.

## Scope choices

- **No MCP server first.**  A CLI works in every harness, hook and script and costs no tool-schema tokens per turn; a
  facade over `--json` is a day's work when a harness wants it (C).  **Decided (coordinator, 2026-12-09).**
- **Structural `search` and `rewrite` verbs** (C): the `.Code` pattern engine becomes a typed grep and the one-off
  migration form.  **Decided (coordinator, 2026-12-09).**
- Not mirrored: one-method-per-verb (hover, definition, declaration, typeDefinition, signatureHelp as five verbs,
  LSP JSON out) costs three calls where one answers (C).
- Comparison (A, C): gopls has `definition|references|rename` one-shot (`-remote=auto` opt-in); rust-analyzer has
  `ssr` and `search` but no query CLI; clangd offers nothing; Zig none.  Charmi ships a gopls-like surface with a
  daemon on by default, symbol addressing, and verified transactions.

## Migration (no compat aliases)

| Today | Becomes | Note |
|---|---|---|
| `charmi rename` | `charmi code rename` | `--map` gone: `apply -`; `tools/std-renames.tsv` users converted |
| `charmi move` | `charmi code move` | `--batch` gone: `apply -` |
| `charmi fix` compiler fixes | `charmi code fix` | `--imports` is `fix N0001.import` / `imports` |
| `charmi fix -e / --rule` | `charmi code rewrite` | one-off migrations: `charmi code rewrite --rule - <<'EOF'` (docs/tooling.md, changelog, CLAUDE.md no-compat rule) |
| `charmi fix --diff/--allow-dirty/--no-verify` | deleted | `--dry-run`; journal and undo; verification not optional (`rewrite --verify=parse` for parse-only bulk runs) |
| `charmi fmt --fix` | deleted | `code fix` applies the built-in rules' fixes |
| `charmi fmt`, `--check`, `--list` | stay | syntax-only, no daemon |
| `charmi check` | stays, daemon-free | the gate's truth; its JSON record gains `id` and fix `id`/`name` |
| `charmi doc` | stays (HTML site) | one symbol in the terminal is `code doc` |
| `charmi audit`, `charmi explain`, `charmi query` | stay | shared diagnostic record; `explain` also lists fix names |
| `charmi lsp` | stays, editor only | its handlers call the same `code.query` layer |
| `./x hover\|def\|sig`, `./x check FILE` | argv forwards to `charmi code` (via `pick_compiler`'s binary) | tools/xcli/lsp.py deleted; `./x check FILE` stops being "one document only" |
| `./x find\|uses\|sym` | Charmi hook answers from `code find\|refs --json`, text fallback saying so | still serve Python and Markdown |
| `./x outline\|at\|grep\|map\|sub` | stay text | must work on trees that do not parse |
| new `./x rename\|fix\|diag` | forwards | |

Inside charmc: a `code.query` layer (target resolution, typed answers `Location`, `Symbol`, `RefGroup`, `Diag`,
`FixSite`, `EditPlan`) sits between `lsp/index*`, `features_*`, `actions*`, `refindex` and two front ends, the
JSON-RPC server and the CLI renderers.  Same-slice caller updates: docs/tooling.md ("Renames and moves", "charmi
fix", "Migrating to a new charmc", "One-off migrations"), changelog (each downstream app, fridgie and agentio, gets
the renamed commands and an inline one-off rule if its source needs one), CLAUDE.md, `.agents/skills` (charmi-nav,
inner-loop, coordinator, delegate, language-feature), tools/xcli, tests/charmc rename/move/fix drivers, the VS Code
extension's commands, man pages, `help_for`, COMMANDS, shell completions.  charmi.toml `[lints]` is read per analysis
and re-read on manifest change; `diag` and `fix` both obey it.

## Risks

| Risk | Answer |
|---|---|
| Stale daemon answer leads to a wrong edit | content validation per request; watcher is a hint; dual-mode golden suite; writes re-verify disk hashes (jj rewrites working copies, inotify lags: B) |
| Memory: several worktrees, one 8G slice, an OOM kill ends every agent | budget, 70% shedding, high `oom_score_adj`, 3-daemon cap, idle exit; step 0 measures first |
| Post-edit gap stays 8-10 s in charmc until the disk tiers land | stated in the targets; step 5 is gated on a real 1-file-edit benchmark (charmc and Tuff) |
| Closure-keyed facts wrong when a fact depends on more than the import closure | key includes the input log; programs with unlogged inputs are not stored |
| "No new error identity" passes a behaviour change | type-level guarantee only; rename's shadowing/capture refusals stay; tests stay the agent's job |
| Fix ids collide or shift | property tests (above) |
| Macro `quote` templates not indexed, so rename refuses there | unchanged; the refusal names the template line |
| Compiler older than the tree (this repo's daily case) | build-id keyed daemon; one note line; `./x` picks the binary |
| charmc must stay in the seed's language (the wasm seed rule in CLAUDE.md) | nothing needs a new language feature; sockets and `flock` from std or small `extern` shims, checked in step 0 |
| Tree too wide | `extract`/`inline` are last and can slip without hurting the rest |

## Steps

**Decided (coordinator, 2026-12-09)**, C's order.  Each is Sonnet-sized with its tests; 3 and 4 run in parallel after 2.

0. **Measure**: charmc start-up, phase split and RSS of one analysis for hello / minecraft / charmc / Tuff, stat-walk
   cost, std unix-socket and `flock` support; fix budgets and targets from the numbers.
1. **Read verbs one-shot**: `code.query`, target grammar, text and NDJSON renderers, token-budget tests, `q`;
   `find def refs hover doc outline diag actions`; `./x` forwards; **delete tools/xcli/lsp.py**; `charmi lsp` refuses a
   terminal stdin.
2. **Transactions and migration**: `code.txn` under rename, move, fix, rewrite; `apply -`, `undo`, `--dry-run`;
   **delete** top-level `fix`/`rename`/`move`, `fmt --fix`, TSVs, `--diff`, `--allow-dirty`; docs, skills, CLAUDE.md,
   changelog and downstream rules.
3. **Fix names and site ids** (parallel with 4): name table, ids in `diag`, `actions`, `check --error-format=json`,
   `apply ID`, `fix --safe`, `explain`.
4. **Daemon** (parallel with 3): argv-forward protocol, tier 1, fingerprint validation, memory rules, lifetime,
   peer-uid, `status`, dual-mode suite, counted-work tests, benchmark, TLA+ spec.
5. **Disk tiers**: closure-keyed `FileRefs` and declaration facts, per-file `RefCache` invalidation, `ct` and `check`
   sessions in analysis, early re-analysis and join-in-flight.  Moves the charmc numbers.
6. **New semantics**: `symbols`, `calls`, `members`, `impls`, `search`; then `imports`, `extract`, `inline`
   (ergonomics review).
7. **Only if measurements justify them**: a shared editor host; an MCP facade.

## Open questions for the user

1. Overturn any "Decided (coordinator)" item above?  The weightiest: never refusing a dirty tree, deleting
   `--allow-dirty` and the TSV batch formats outright, and `charmi fmt` staying top-level.
2. Daemon memory budget `min(1 GiB, 1/8 cgroup)` may be below one held charmc analysis (unknown until step 0): accept
   disk-tiers-only for charmc, or raise the budget for that program?
3. Live-daemon cap of 3 per user: right for two work lanes plus one infra, or per-slice (charmi.slice) instead?
4. Is a one-release usage-error message naming the replacement of a removed command acceptable under the no-compat
   rule (it is an error, not an alias)?
5. Share one analysis host between editor and CLI later (gopls `-remote=auto`), or keep them separate for good?
6. Windows and macOS: daemon support on day one (named pipe, `$TMPDIR`, `getpeereid`) or Linux first with one-shot
   elsewhere?
7. Should `charmi check` itself ever use the daemon (kept daemon-free as the gate's truth in this design)?

## Answers to the open questions (coordinator, 2026-12-09)

1. The "Decided" items stand.
2. The 1 GiB budget is decided by the step 0 numbers below: a held analysis of one charmc file is 2.2 GiB, so the
   charmc program is answered and dropped (disk tiers only); every smaller program (150 MiB and less) fits the budget.
3. The cap of 3 live daemons is per user.
4. A removed command may print a plain usage error naming `charmi code <verb>` (an error message, not an alias).
5. The editor server and the CLI stay separate for now.
6. Daemon support: Linux and macOS first; Windows is one-shot only.
7. `charmi check` does not use the daemon yet.

## Step 0 results: baselines

Measured 2026-12-09 on Linux x86_64 with the installed -O2 charmc (`charmc 0d4a0a576672`), on a busy shared host
(load from other lanes: read the numbers as upper bounds), by `tools/code_baseline.py` (one `charmc lsp` session
per target, `/proc/PID/status` `VmHWM` for RSS, `charmc check --timings --no-cache` for the phase split).

| Target | `check` wall | `check` peak RSS | hover cold / warm | held-analysis RSS (lsp) |
|---|---|---|---|---|
| `examples/01_hello.charmi` | 1.3 s | 158 MiB | 1.00 s / 0.13 s | 151 MiB |
| `std/compress/lz4.charmi` | 0.8 s | 158 MiB | 0.35 s / 0.04 s | 108 MiB |
| `charmc/src/lsp/server.charmi` | 67.7 s | 2245 MiB | 14.8 s / 3.6 s | 2190 MiB |
| small package (`pkg/errors`) | 0.004 s (a cache replay; the lsp session answered null, so no row) | - | - | - |

- charmc start-up (`charmc --version`, median of 5): 8 ms.
- Phase split of `check` (share of the total): hello: sema 41%, parse 17%, borrow 14.5%, ranges 11%, lower 7%,
  linearity 5%, resolve 4%.  std file: sema 23%, borrow 21%, ranges 21%, parse 13%, linearity 12%.  charmc file:
  borrow 28.4 s (58%), sema 7.8 s (16%), lower 3.4 s, ranges 2.8 s, resolve 2.6 s, parse 2.1 s, linearity 1.3 s.  The
  read verbs stop at `Goal.Front` (parse, resolve, sema, index), which skips borrow, ranges, linearity and lower:
  about 55% of the charmc time, and the 2.2 GiB analysis is held for what is left.
- `charmi rename --dry-run std.fs.Fs.write_file write_file2` over the tree: 112 s wall at this load (16.1 s idle in
  the w23 checklist), peak RSS 1.73 GiB, 50 analyses, 122 edits in 56 files.
- Held-analysis RSS decides the budget: hello and std files are 100-150 MiB (many fit in 1 GiB); one charmc program is
  2.2 GiB (over it).  Hence, as designed, the daemon keeps the disk tiers only for the charmc program.
- `charmi code` one-shot at -O0 on a 3-file package: `hover` 1 analysis, `bytes_out` 78; `refs` and `find` analyze every
  package file that spells the name (`maxReferenceFiles`), so over `charmc/src` they take minutes at -O0: the reason for
  the disk tiers (step 5).
- Not measured here: the stat-walk cost (needs the daemon's fingerprint code) and std support for unix sockets and
  `flock` (`std/net.charmi` has sockets; AF_UNIX and `flock` are checked when the daemon step starts).

## Build daemon (addendum, 2026-12-09)

**Decided (user + coordinator, 2026-12-09).**  This section supersedes the per-worktree identity, the 3-daemon cap
and the one-compiler-thread concurrency of "Daemon: a cache with disk as the truth" above; the rest of that section
(disk is the truth, byte-identical output, fallback) stands.  Steps 4 and 5 are delivered as the slices at the end.

### One machine-wide daemon

- **One opt-in daemon per (user, charmc build id)**: `charmi daemon start|stop|status`, or auto-started by the
  first `charmi code` when `[daemon] enabled = true` in the user config (`~/.config/charmi/config.toml`).  It serves
  `charmi code` queries **and** `charmc build|test|check` RPC: when a daemon of the same build id is running, those
  commands forward their argv to it; otherwise they run one-shot with the same output, byte for byte.  CI and the
  landing queue stay one-shot unless they opt in (`--daemon`).  `--no-daemon` forces one-shot.
- **Per-workspace state inside one process**, keyed by the workspace root's real path; immutable std (keyed by
  std real path + content fingerprint) is shared by every workspace.  A new compiler (another build id) never talks
  to an old daemon: the socket name contains the build id, and the old daemon exits when idle or when its binary
  is replaced.
- **No new `CHARMI_*` environment variables**: flags and config only.

### Transport and protocol

- Socket `$XDG_RUNTIME_DIR/charmi/daemon-<build id>.sock` (macOS `$TMPDIR/charmi-<uid>/`); directory 0700, socket
  0600, every accepted connection checked with `SO_PEERCRED` (`getpeereid`) against the daemon's uid.  Windows:
  one-shot only.
- One request per connection.  Frame: `u32 length` + body.  Request body: `CHD1` magic, build id, cwd, argv (count +
  strings), the env values that change output (`NO_COLOR`, `TERM`, `CHARMI_*` read today), and stdin.  Reply: a
  sequence of `{stream: out|err, bytes}` frames and a final `{exit: u8}` frame, so a long build streams its output.
  A client that disconnects cancels its request (the daemon sees EOF/EPIPE on the socket at the next checkpoint).
- **Start.**  Connect; on ENOENT/ECONNREFUSED take `flock` on `<sock>.lock`, connect again (another client may have
  won), else remove a stale socket, spawn `charmc daemon serve` detached (new session, log capped at 1 MiB), and wait
  for its ready line on a pipe (an event, never a sleep).  The daemon binds before writing the ready line; the lock
  is released after the ready line or the child's exit.  **Stop.**  `charmi daemon stop` sends a stop request; the
  daemon stops accepting, finishes or cancels in-flight work (`--now`), unlinks the socket **while holding the lock**,
  and exits.  A client never unlinks a socket it did not find dead under the lock.
- These races (two starters, a stopper against a starter, a client connecting during shutdown, swap-out against a
  reader) are modelled in `specs/tla/daemon/` and checked by `./x tla check` before the code lands.

### Concurrency: many clients, one scheduler

The daemon serves several agents, worktrees and editors at once; concurrency is designed in from the transport
slice on, not added later.

- **Versioned, immutable module store.**  Every cached artifact (parsed `Ast`, resolved/checked module, lowered IR,
  codegen object, `FileRefs`) is immutable once published and keyed by its **content key**: the hash of its source,
  its transitive inputs' keys, the build id and the options that change it.  A request first **snapshots** its
  inputs (stat + hash validation against the disk) into a set of keys; it then reads only those keys.  An edit does
  not mutate anything: it produces new keys, so a request in flight sees a consistent old snapshot and the next one
  sees the new state; no request sees a half-updated store.  Old versions are reclaimed by reference count when no
  snapshot holds them (and by the LRU below).
- **Single-flight.**  The store maps `key -> Ready(value) | Running(waiters) | Swapped(path)`.  The first request
  that needs a missing key runs it; every other request needing the same key waits on that one computation.  If
  the running computation is cancelled because all its waiters left, it stops at the next checkpoint; if one
  waiter remains it continues.  A failed computation publishes its diagnostics as the value (failure is cached per
  key, like success).
- **One global scheduler.**  A machine-wide job pool: workers = CPUs (from `sched_getaffinity` and the cgroup's
  `cpu.max`), and **admission by memory**: each job has an estimated peak (from the module's last measured RSS
  delta, default by source size) and starts only when `held + running estimates <= budget`.  Over the budget a job
  waits in the queue (never OOM); a query whose program cannot fit is **degraded**: answered from disk tiers only,
  or run one-shot in a child process when it must.
- **Priorities and fairness.**  Three classes: interactive (`code hover|find|refs|...`, single-file `check`), build
  (`build`, `check`), test runs.  Interactive jobs always go first; within a class, **fair share** round-robins
  between clients (one queue per connection), then workspaces, so one 384-file test run does not starve another
  worktree's build.  Cancellation: a client disconnect, or a stat change of a job's input (a newer snapshot),
  cancels jobs no other waiter needs.
- **Parallel within a build.**  Module-level parallelism along the import DAG (a module's check job becomes ready
  when its imports' jobs are published), parallel codegen of objects, and parallel test execution: a package's test
  binaries run as scheduled jobs, each with its per-test timeout (`--timeout`, killed with its process group).
- **Ownership.**  No shared mutable state without an owner: the store's index and the run queues are behind one
  lock (short holds only); a computation owns its arena until it publishes; a published value is read-only and
  shared by `Rc`/refcount.  The LSP engine's `Server` (mutable per-document state) stays per-workspace and is used by
  one worker at a time (a workspace lock), until its analyses are moved onto the store (the shared-store step).

### Memory

- Budget: `min([daemon] memory, 1/2 of the cgroup's memory.max or of MemTotal)`, default `[daemon] memory = 4 GiB`;
  above **70% of the cgroup's `memory.current / memory.max`** the daemon sheds: first swaps out, then drops cold
  entries, and stops admitting batch jobs until below 60%.
- LRU across workspaces (std's entries count once); `oom_score_adj = 1000` so a cache dies before an agent; idle
  exit after `[daemon] idle-exit` (10 minutes), and when its binary is replaced.
- **Swap tier (optional, `[daemon] swap-dir`)**: under pressure a cold module state is serialized to the scratch
  dir instead of dropped, reusing charmc's own cache formats (`ct` comptime cache, `check` per-function cache,
  objects) where they exist; it is reloaded on demand.  An entry is `Swapped(path)` in the store, so single-flight
  covers the reload too.  The swap dir is per daemon and deleted at exit.

### Build intermediates across roots

Today every root re-checks its import closure: `charmc test .` over 384 test files re-parses and re-checks the same
std and package modules 384 times (scratch/pkg-test-build.md).  In the daemon the closure's modules are store keys,
so the second root finds them `Ready`: parsed, checked and lowered modules and codegen objects are reused across
roots, workspaces and requests.  A package's tests are built and run in parallel from that shared store.

### Measuring (counted work, never time, in tests)

`--stats` adds `daemon= jobs= reused= waited= swapped=`.  Tests assert: a repeated query is `analyses=0`; two
concurrent identical requests run one job (`waited=1`); the second root of a package test run has `reused>0`; a
1-file edit re-runs only that module's dependents.  Wall time and peak RSS are benchmarks only: warm hover/refs/
rename; Tuff `charmc test . --no-run` cold vs warm and after a 1-file edit; `charmc/src` check after a leaf edit;
N concurrent clients (4 worktrees building + an agent querying) against N one-shot charmc (throughput, peak RSS).

### Slices

1. **Transport + scheduler + code queries**: `charmi daemon start|stop|status|serve`, socket, peer-uid, lock,
   framing, the job pool with priorities and fair share, workspace `Server`s, `charmi code` forwarding, TLA+ spec.
2. **Build/test/check RPC**: `charmc build|test|check|run` forward; streamed output; parallel test execution.
   Delivered as a child process per run on the client's own descriptors (`SCM_RIGHTS`), in its own process group
   and directory, with the client's environment: byte-identical, streamed, a terminal stays a terminal, Ctrl-C
   kills the run.  Admission by the memory budget, single-flight by (cwd, argv, environment).
3. **Cross-root reuse**: the versioned store and single-flight for parse/check/lower/codegen.
4. **Swap tier.**
