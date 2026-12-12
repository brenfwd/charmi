# `charmi code`: semantic queries and verified edits for agents

User documentation is [docs/tooling.md](../tooling.md) ("`charmi code`"); this note keeps the reasons.

## Why

A person or an agent that wants to find, understand, fix or restructure Charmi code otherwise picks between engines
that disagree: regular expressions over text (wrong on shadowing, methods and re-exports), a language-server client
that spawns the server per call, and separate commands for renames, moves and fixes, each with its own analysis, its
own spelling of "show, do not write" and its own batch format.  The language server already has what is needed
(index, reference index, rename, actions, hover, fmt lints); missing were a front end shaped for scripts and agents
and a warm cache behind it.  `charmi code` is that front end: one command tree over the editor's engine, one target
grammar, one transaction engine for every write, and an optional daemon.

## Name and tree

`charmi code VERB`.  `charmi lsp` stays the editor's stdio endpoint only.  Not `lsp`: half the tree is not LSP
(transactions, undo, batch edits).  `charmi code --help` (or `charmi help code`) lists the verbs.

The write commands live only under `code`: there is no top-level `charmi fix`, `charmi rename` or `charmi move`, and
no `charmi fmt --fix`; each prints an error naming `charmi code ...` instead.  `check`, `fmt`, `doc`, `audit` and
`explain` stay top-level.  `charmi fmt` is syntax-only and needs no daemon.

### One target grammar for every verb

```
TARGET := MODULE.NAME[.MEMBER]      std.fs.Fs.write_file       through imports
        | FILE:NAME[.MEMBER]        src/util.charmi:Point.x    a declaration of FILE's module
        | FILE:LINE:WORD            src/util.charmi:12:helper  that word on that line (WORD#2: second occurrence)
        | FILE:LINE:'text'          src/util.charmi:12:'a + b' an expression, quoted, matched once on the line
        | FILE:LINE:COL             byte column, 1-based: accepted, never needed
        | FILE:LINE | FILE:A-B      every name on the line (or lines): reads only
        | NAME                      a declaration under the working directory; several candidates exit 2
```

Agents know names and can quote text; they get columns wrong on repeated words and multi-byte characters.  **Round
trip**: every location the tool prints is a valid TARGET.  An ambiguous name lists the candidates
(`path:line:name`) and exits 2; it never picks silently.

### Verbs

Read verbs: `find`, `refs`, `hover`, `doc`, `members`, `outline`, `symbols`, `diag`, `actions`, `status`, and `q` (one
verb per stdin line, one session).  Write verbs, each a transaction: `fix`, `imports`, `rename`, `move`, `apply` and
`undo`.  Type-of-expression is `hover` on a quoted-text target; there is no separate `type` verb.  Read verbs stop
after the front end (parse to sema plus the index), skipping the borrow, range and linearity checkers and the fmt
plugins; `diag` and the writes run everything.

Common flags: `--json`, `--stats`, `--dry-run`, `--check`, `--daemon`, `--no-daemon`.  Exit codes: 0 done or
answered; 1 findings (`diag` has errors, `--check` has pending edits); 2 usage, unknown or ambiguous target; 4 files
changed under the plan; 5 no semantic answer (the file does not type-check, the answer is from syntax).

## Output

Compact text in the shape of `./x grep`: the path once, then `LINE [decl A-B] source`; columns omitted (the quoted-word
form names the place); no absolute paths, no banner, no ANSI off a terminal.  `--json` is versioned NDJSON, one record
per line, the last a summary; it is not LSP JSON (workspace-relative paths, byte columns, no URIs).

```
$ charmi code find util.helper
src/util.charmi
  4-6 [helper 4-6] pub fn helper(a: i32, b: i32) i32
    Adds two numbers.
  1 refs in 1 files: src/main.charmi 1
```

A truncated answer ends with the flag that gives the rest (`+17 refs: --in DIR`), never a page token.  **Fewer, fatter
answers**: `find` is definition, signature, doc and a reference summary in one call, and `q` batches reads under one
session.  `--stats` prints the counted work (`analyses= docs= bytes_out=`); tests assert counted work and output
bytes, never time.

## Transactions

Every write verb commits through one engine (`charmc/src/code/txn.charmi`); the planners keep their logic and lose
argument parsing, writing and verifying.

1. **Plan** the edits as in-memory overlays on the files.  Nothing touches the disk.
2. **Verify**: re-analyze each affected program with the overlays, so the plan is checked against the compiler, not
   against the planner's own idea of correct.
3. **Commit** with compare-and-swap: each file must still have the text the plan was made from (else exit 4, nothing
   written).  The journal (manifest, pre-images, post-images, state) goes to `target/charmi-code/txn/ID/`, then each
   file is written to a temporary beside it, synced and renamed.  A journal still `pending` at the next invocation is a
   crash and is rolled back first (POSIX has no multi-file rename).
4. **Report**: a summary, per-file counts, the error delta, the transaction id.

- **`--dry-run`** runs the plan and the verification and prints a unified diff (capped; `--full` for all), writing
  nothing; `--check` is the same and exits 1 when edits are pending.
- **`undo`** restores the pre-images of the last (or a named) transaction and refuses a file that changed since.
- **`apply -`** takes one write verb per line (`rename ...`, `move ...`), each planned on the overlays the previous
  left, verified once at the end, as one journal entry and one undo.  It replaces per-command batch files.
- **A dirty tree is never refused.**  A jj working copy is always dirty, and agents run writes mid-edit by
  definition.  The protection is the journal; the tool never calls git or jj.
- **Rollback granularity.**  `fix` verifies per site: a site that adds an error is dropped alone and listed, the rest
  land.  `rename` and `move` are all or nothing.
- **Editors.**  An unsaved buffer is invisible to the transaction (the disk is what agents share); the editor's
  server learns of the write through `workspace/didChangeWatchedFiles`.

## Build daemon

The daemon is a cache with the disk as the truth.  It is opt-in, and every command gives the same output with and
without it, byte for byte.

- **One daemon per user and compiler.**  `charmi daemon start|stop|status`, or started by the first `charmi code`
  when `[daemon] enabled = true` is in `~/.config/charmi/config.toml`.  With `build = true` (or `--daemon` on one
  command) `charmc build|check|test|run` forward to it too.  `--no-daemon` runs in process.  A daemon of another
  compiler build never answers: the socket name holds the build id (device, inode, size and mtime of the binary), and
  the old daemon exits when its binary is replaced.
- **Per-workspace state in one process**, keyed by the workspace root's real path, so several worktrees, agents and
  editors share one process and its memory budget.
- **Not an LSP session.**  The client sends one request per connection (`CHD1` magic, a kind byte, cwd, argv, stdin)
  and receives the exit status, stdout and stderr.  The daemon runs the same code as one-shot with warm state behind
  it.  A build, check, test or run is a child process on the client's own descriptors (`SCM_RIGHTS`), so a terminal
  stays a terminal and Ctrl-C kills the run.
- **Transport.**  A Unix socket in `$XDG_RUNTIME_DIR/charmi/` (else, or when that path is too long for a socket,
  `/tmp/charmi-UID/`, the uid in 16 hex digits); the peer's uid is checked on
  every connection.  A client that finds no daemon takes a `flock` on `<sock>.lock`, connects again (another client may
  have won), removes a stale socket, and spawns the daemon; the daemon unlinks its socket while holding the lock when
  it stops, so a starting client never races it.  The races (two starters, a stopper against a starter, a client
  connecting during shutdown) are modelled in `specs/tla/daemon/` and checked with `./x tla check`.
- **Truth is the disk, validated on every job.**  Before a job runs, the workspace's sources are stat-ed and their
  fingerprint compared with the one the cached state was built from.  Only file contents changed: the state is kept,
  its open documents re-read from disk and every analysis marked stale (the reference indexes check file texts
  themselves); a file added, removed or renamed, or a changed `charmi.toml`: a fresh state.  A lost file-change event
  costs latency, never correctness.  The first query after an edit still re-runs one whole front analysis of the
  program (sema has no per-module reuse yet), so on the compiler's own tree it costs a cold analysis.
- **Memory.**  The cached states are held under a budget (`charmc daemon serve --memory MIB`, default 4096); after each
  job the least recently used workspace states are dropped, and everything is shed above 70% of the cgroup's limit.
  `oom_score_adj` is 1000, so a cache dies before an agent does.  The daemon exits after ten idle minutes, when asked,
  or when its binary is replaced.

### Concurrency: many clients, one scheduler

The daemon serves several agents, worktrees and editors at once (`specs/tla/daemon/Scheduler.tla`).

- Jobs have two classes: interactive (`charmi code` verbs) and batch (`build`, `check`, `test`, `run`, `bench`).
  Interactive jobs always start first; within a class the client served least goes first, oldest job first, so one long
  test run never starves another worktree.
- A job starts only within free slots; builds and test runs, each a child process, are admitted by the memory budget.
- **Single-flight**: identical runs (same cwd, argv and environment) never run at once.
- A client that disconnects before its job starts is dropped.

## Why this shape

- **One engine for the editor and the CLI.**  The editor and the command line cannot disagree about a symbol or a fix.
- **Names and quoted text, not columns.**  See the target grammar.
- **Verification by the compiler.**  A rename that leaves the program as broken as before, or a fix that adds an
  error, is rolled back at the site.  The check is type-level only: it cannot see a behaviour change, so tests stay the
  author's job.
- **Output is the budget.**  Every call an agent makes costs the tokens of its answer, so answers are capped and say
  how to get the rest.
- **A CLI first, MCP as a facade.**  A CLI works in every harness, hook and script and costs no tool-schema tokens per
  turn; `charmi code mcp` serves the same verbs as MCP tools for a harness that wants them, running each exactly as
  the command line does (docs/tooling.md).
- **Not mirrored: one method per LSP request** (hover, definition, declaration, typeDefinition, signatureHelp as five
  verbs, LSP JSON out): it costs three calls where one answers.
- **Compared.**  gopls has `definition|references|rename` one-shot; rust-analyzer has `ssr` and `search` but no query
  CLI; clangd offers nothing; Zig none.

## Alternatives rejected

- `charmi ide`, `charmi refactor`, flat top-level verbs, and `charmi lsp` for the agent surface.
- Refusing a dirty tree (a jj working copy is always dirty) and `--allow-dirty` flags.
- Per-command TSV batch files: one `apply -` script is one transaction.
- A daemon that holds editor-style document state: it would make output depend on who talked to it first.
- One daemon per worktree: it multiplies the memory a shared host must budget.
- Sharing one analysis host between the editor's `charmi lsp` and the CLI: they stay separate processes.

## Risks

| Risk | Answer |
|---|---|
| A stale daemon answer leads to a wrong edit | content validation per job; the file watcher is only a hint; writes verify against disk |
| Memory: several worktrees on one shared slice | budget, shedding above 70%, high `oom_score_adj`, idle exit |
| "No new error" passes a behaviour change | type-level guarantee only; tests stay the author's job |
| Macro `quote` templates are not indexed, so rename refuses there | the refusal names the template line |
| An older compiler than the tree | the daemon is keyed by compiler build id |

## What would change the answer

- A compiler with per-module incremental analysis: the daemon's per-workspace state would shrink to invalidating the
  changed module's dependents.
- A harness that needs more than the MCP facade's tool schemas (streaming, resources): a richer MCP surface.
