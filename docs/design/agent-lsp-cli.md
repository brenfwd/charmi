# `charmi code`: one agent-friendly command tree over the language server

Status: design (2026-12-09).  Lane agent-lsp-cli.  Implementation is the slices at the end.

## Why

An agent (or a human at a shell) that wants to find, understand, fix or restructure Charmi code today picks between
four engines that disagree:

| Need | Today | Engine |
|---|---|---|
| hover, definition, signature | `./x hover\|def\|sig` (tools/xcli/lsp.py) | spawns `charmc lsp` per call over stdio, one document |
| uses, find, outline | `./x uses\|find\|outline` | regex over text |
| rename, move a decl/module | `charmi rename`, `charmi move` (charmc/src/lsp/rename.charmi, refactor.charmi, movedecl.charmi) | own program analysis per run |
| machine fixes, rules | `charmi fix [--rule] [-e]` (lsp/fixcmd.charmi, fix_program.charmi) | own analysis, `actions_json.fix_text` |
| lint fixes, format | `charmi fmt [--fix]` (fmt.cli) | parse only |
| diagnostics | `charmi check`, editor diagnostics | compiler / server |
| package graph | `charmi query` (tools/query.charmi) | workspace graph |

Every one of them starts cold.  Measured 2026-12-09 on this host: `./x hover charmc/src/lsp/rename.charmi:642`
11.0 s wall (server spawn plus one-document analysis of a charmc file, whose imports are the whole compiler);
`charmc check` of one charmc file 78.9 s.  An agent that makes 30 such queries in a task spends minutes waiting and
falls back to regex, which is wrong on shadowing, methods and re-exports.

The language server already has everything: an index (lsp/index*.charmi), per-file reference indexes kept across
requests (lsp/refindex.charmi), rename (features_rename), code actions and their JSON form (actions*.charmi),
hover/definition/signature/symbols/completion (features_*), formatting, fmt-plugin lint findings (fmtlint.charmi) and
a file watcher (server_watch.charmi).  What is missing is (1) a command-line front end shaped for agents and (2) a
warm process to ask.

## Name: `charmi code`

Chosen over `charmi lsp ...` because:

- `charmi lsp` is already the editor's stdio server (`charmc lsp --stdio`); overloading it with subcommands mixes a
  protocol endpoint with a user tool, and LSP is an implementation detail the user should not need to know.
- "code" reads as the object: `charmi code rename`, `charmi code hover`, `charmi code fix`.  It mirrors
  `charmi package`, `charmi query` (graph of packages; `code` is the graph of declarations).
- Short to type, unambiguous in help, and generic (not repo-specific).

Rejected: `charmi ide` (implies an editor), `charmi refactor` (read commands do not fit), top-level verbs
(`charmi rename`, today's form: a flat namespace that grows a verb per feature and hides that they share an engine).

## Command reference

Common to every command:

- Locations are `FILE:LINE[:COL]` (1-based, COL in bytes of UTF-8, as compiler diagnostics print them), or a
  `SYMBOL` path: `NAME`, `module.NAME`, `Type.method`, `pkg.module.NAME`.  An ambiguous SYMBOL lists the candidates
  (`file:line:col kind name`) and exits 2; never a silent pick.
- Output: compact text, one result per line, `file:line:col` first, paths relative to the cwd.  `--json`: one JSON
  object per line (JSON Lines), stable keys documented per command; `--json` errors are `{"error":..,"help":..}`.
- Size: `-n N` (default 50 for lists; a footer `… 212 more (-n 0 for all, --page 2)`), `--page P`, `-k REGEX`
  (filter on the line), `-C N` (context lines; default 0, `hover`/`doc` 0).  Nothing is ever printed unbounded by
  default: agents pay per token.
- `--one-shot`: skip the daemon (the fallback is automatic; this forces it).
- Exit: 0 answer, 1 no answer / findings exist (`diag`), 2 usage or ambiguous, 3 the program does not analyze
  (with its first errors, so the agent sees why).

### Read

| Command | Prints |
|---|---|
| `find SYMBOL...` | per name: `file:line:col kind signature` and the first doc line; `--uses` adds the reference count |
| `def LOC\|SYMBOL` | the definition's location and its signature line |
| `refs LOC\|SYMBOL` | every reference, `file:line:col` + the source line trimmed; `--kind read\|write\|call\|import` |
| `hover LOC` | the hover text as plain text (markdown stripped to text, code fences kept as indented code) |
| `doc SYMBOL` | the rendered doc comment and signature (what `charmi doc` shows for one item); `--members` for a type |
| `sig LOC\|SYMBOL` | the signature only (params, effects/errors, return); at a call site, the active parameter |
| `type LOC` | the type of the expression at LOC (and its kind: linear, comptime, ...) |
| `outline FILE...` | declarations with line ranges, nested members indented; `--pub` |
| `symbols QUERY` | workspace symbol search (fuzzy, ranked), `file:line:col kind name` |
| `callers SYMBOL` / `callees SYMBOL` | call hierarchy one level; `--depth N` (default 1) |
| `impls TRAIT\|TYPE` | implementations both ways |
| `diag [PATHS]` | errors, warnings and lint findings: `file:line:col severity CODE message`, then `= help:` and `fix: ID` lines when a machine-applicable fix exists; `--severity`, `--code C`, `--fixable`; whole package by default |
| `actions LOC` | the code actions at LOC: `ID title` (the IDs feed `apply`) |

### Write

Every write command is a transaction:

1. plan the edits (in the daemon, on its in-memory documents);
2. apply them in memory and re-analyze every affected file of the package (and the workspace members that import
   it); a new error that the pre-state did not have aborts with that error and nothing is written;
3. `--dry-run` prints the unified diff (`--stat` a per-file count) and writes nothing; otherwise the files are
   written (each atomically: temp + rename) and a one-line summary is printed (`renamed 41 occurrences in 9 files`).

`--allow-dirty` as today's `charmi fix`: a write refuses files with uncommitted changes in a VCS tree unless given
(an agent usually passes it; the rollback is the transaction, not git).

| Command | Does | Replaces |
|---|---|---|
| `fix [PATHS] [--rule R]... [-e EXPR] [--code C] [--imports]` | the compiler's and lints' machine-applicable fixes to a fixed point, plus `[fmt] plugins` rewrites and `--rule` rules (charmi.toml `[lints]` decides which lints are on); `--check` exits 1 if anything would change | `charmi fix`, `charmi fmt --fix` |
| `rename LOC\|SYMBOL NEW` / `rename --map FILE.tsv` | cross-file rename, also of modules (file rename and import rewrite) | `charmi rename` |
| `move SYMBOL... --to MODULE\|FILE` / `move --batch FILE` / `move MODULE --to PATH` | move declarations or modules, rewriting imports; `--keep-forwarders` stays | `charmi move` |
| `extract fn\|const\|module NAME --range FILE:L1[:C1]-L2[:C2]` | extract a function (captures become parameters, linear values moved explicitly), a constant, or a set of declarations into a new module | new |
| `inline LOC\|SYMBOL` | inline a const or a single-expression fn at one site or (`--all`) every site, then delete it | new |
| `imports [PATHS]` | organize imports: sort, dedupe, drop unused, add missing (`--add-only`) | part of `charmi fix --imports` |
| `apply ID...` | apply code actions listed by `actions` or `diag` (IDs are stable for one document version; a stale ID is refused with the new list) | new |
| `fmt [PATHS]` | format (same as `charmi fmt`, through the daemon's documents) | see migration |

### Session

`charmi code daemon start|stop|status|log`: explicit control; `status` prints pid, root, uptime, RSS, documents,
last analysis time.  Normally never typed.

## Daemon

- **What runs.** `charmc lsp --daemon --root ROOT`: the existing server (server.charmi) with a second transport.  The
  same index, refindex, analysis cache and watcher serve editor and CLI.  An editor's stdio server stays separate (an
  editor owns its process); sharing one daemon with the editor is a later option, not part of this plan.
- **Where.** One per workspace root (the nearest charmi.toml workspace, else package, else cwd).  Socket:
  `$XDG_RUNTIME_DIR/charmi/code-<hash(realpath ROOT)>-<charmc build id>.sock` (macOS: `$TMPDIR`; Windows: a named
  pipe `\\.\pipe\charmi-code-<hash>`).  The charmc build id in the name means a new compiler never talks to an old
  daemon; the old one idles out.  Socket mode 0600, directory 0700; the daemon checks the peer uid
  (`SO_PEERCRED` / `getpeereid`).
- **Start.** The client connects; on ENOENT/ECONNREFUSED it takes `flock` on `<sock>.lock`, re-checks, spawns
  `charmc lsp --daemon` detached (setsid, stdio to `<sock>.log`, capped and rotated at 1 MiB), waits for the
  socket's ready line (an event on a pipe, not a sleep), then sends the request.  The first request pays the cold
  cost once.
- **Memory.** On Linux the daemon is spawned inside a transient scope when `systemd-run --user` exists and the
  caller is not already in a memory-limited slice: `--slice=charmi.slice -p MemoryMax=$CHARMI_CODE_MEMORY_MAX`
  (default 4G, half of the repo's 8G slice so a daemon and a build fit).  Elsewhere it uses `RLIMIT_AS`-free
  self-policing: after each analysis it compares its RSS to the limit and drops cold documents' analyses (LRU), and
  exits (the client restarts it) when still above.
- **Exit.** Idle timeout `CHARMI_CODE_IDLE` (default 15 min) after the last request; `daemon stop`; the root
  directory deleted; a newer daemon for the same root.
- **Fallback.** No socket support, `--one-shot`, `CHARMI_CODE_DAEMON=0`, a spawn failure or a crashed daemon: the
  same command runs in-process (it links the same lsp modules), slower, same output.  A daemon that dies mid-request
  is retried once one-shot.
- **Freshness.** The watcher (server_watch) marks changed files; every request first stats the files it will touch
  (mtime+size, then hash on a change), so an edit made by another tool a millisecond ago is seen.  Write commands
  hold the daemon's write lock; concurrent read requests are served from the last consistent analysis.

### Protocol

JSON-RPC 2.0, LSP `Content-Length` framing (lsp/jsonrpc.charmi as is), on the socket.  One method:

```
-> {"jsonrpc":"2.0","id":1,"method":"charmi/code","params":{"cwd":"/abs","argv":["refs","lexer.Token","-n","20"],
     "env":{"NO_COLOR":"1"},"tty":false}}
<- {"jsonrpc":"2.0","method":"charmi/codeOutput","params":{"id":1,"stream":"stdout","text":"..."}}   (0..n chunks)
<- {"jsonrpc":"2.0","id":1,"result":{"exit":0}}
```

The command is parsed and run in the daemon by the same code as one-shot (argv in, text out), so there is one
implementation and the client is a thin pipe (~150 lines).  `$/cancelRequest` on client SIGINT.  Standard LSP methods
stay available on the socket too, so tools (tools/xcli/lsp.py) can speak plain LSP to a warm server.  A
`charmi/hello` request returns `{"version", "build_id", "root", "pid"}`.

## Performance targets

Measured today (this host, 2026-12-09): one-shot hover in charmc/src 11.0 s; cold `charmc check` of a charmc file
78.9 s (the whole compiler is its program).

| Operation (warm daemon, unless said) | Target |
|---|---|
| connect + `charmi/hello` | < 5 ms |
| `hover`, `def`, `sig`, `type` (file unchanged) | < 50 ms |
| same after a one-file edit | < 300 ms (re-analysis of the edited file, dependents lazily) |
| `refs`, `callers` on a 500-file package | < 300 ms |
| `symbols`, `find`, `outline` | < 30 ms |
| `diag` of the package after a one-file edit | < 1 s |
| `rename` on a 500-file package, including verify | < 2 s |
| `fix` of one file | < 500 ms |
| one-shot fallback hover on a small package (< 50 files) | < 1 s |
| daemon RSS on charmc itself | < 3 GiB |

Each target is a bench in `tests/bench/code/` (counted work and a CPU budget in the `performance` stage, not
wall-clock asserts).

## Migration (no compat aliases)

| Today | After | Notes |
|---|---|---|
| `charmi rename` | `charmi code rename` | deleted; rename.charmi/refactor.charmi move under the tree |
| `charmi move` | `charmi code move` | deleted; movedecl.charmi/movetext.charmi |
| `charmi fix` | `charmi code fix` | deleted; fixcmd, fix_program, fix_web_move(s) |
| `charmi fmt --fix` | `charmi code fix` | `--fix` removed from fmt; built-in lint fixes are part of `code fix` |
| `charmi fmt` | stays | formatting is a build-tool verb like `go fmt`; `code fmt` is the same function via the daemon (used by `apply`/writes); one implementation |
| `charmi check` | stays | builds the program; `code diag` is the editor's view (plus lint codes and fix IDs) |
| `charmi doc` | stays (site/HTML generator) | `code doc SYMBOL` renders one item for the terminal |
| `charmi query` | stays | package graph, not code |
| `charmi audit` | stays | supply-chain audit, not code |
| `./x hover\|def\|sig` | thin wrappers over `charmi code hover\|def\|sig` | tools/xcli/lsp.py's private server dropped |
| `./x uses`, `./x find`, `./x outline` (Charmi files) | backed by `code refs\|find\|outline` with regex fallback when the tree does not analyze | xcli core keeps text mode for other languages |
| `./x sub` | stays | literal text edits; `code rename` for identifiers |
| `charmi fix --rule -` one-off migrations | `charmi code fix --rule -` | docs/tooling.md "One-off migrations", changelog entries, the no-compat rule in CLAUDE.md |

Callers to update in the same slice as each move: docs/tooling.md ("Renames and moves", "charmi fix", "Migrating to
a new charmc", "One-off migrations"), docs/changelog, CLAUDE.md's no-compat paragraph, `.agents/skills`
(charmi-coordinator, charmi-delegate, charmi-inner-loop, charmi-language-feature), tools/xcli, tests/charmc
(rename/move/fix corpus drivers), the VS Code extension's commands, man pages (mancmd), help_for in cli.charmi,
COMMANDS, and the fish/bash/zsh completions.

### Lint config and autofix lanes

- charmi.toml `[lints]` (manifest-lints lane, landing now) is read once per analysis by the daemon and re-read when
  the watcher sees the manifest change; `code diag` and `code fix` both obey it; `--code C` filters within it.
- The autofix-1 lane's fixes (naming-verbs, T0001 `&`-insert, L0205, B0001 help) are code actions with
  machine-applicable edits in actions_diag.charmi; they appear in `code diag` as `fix: ID` and are applied by
  `code fix` with no further work.  Rule for every future lint: a fix is a code action first; the CLI gets it free.

## Ergonomics (charmi-language-feature gate)

Before, an agent renaming a method and fixing fallout:

```
./x uses parse_expr            # regex: 63 hits, 9 are another type's method
charmi rename charmc/src/parser/expr.charmi:parse_expr parse_expression
charmi check ...               # 79 s
charmi fix --allow-dirty       # another cold analysis
```

After:

```
charmi code refs Parser.parse_expr -n 0 --kind call   # 54 exact hits, 40 ms
charmi code rename Parser.parse_expr parse_expression # verified, 1.2 s
charmi code diag --fixable                            # 300 ms
charmi code fix --code L0205
```

Comparison: rust-analyzer has no CLI for queries (only `ra-multiplex` and `analysis-stats`); gopls has `gopls
definition|references|rename|...` but it is one-shot (no shared daemon by default; `-remote=auto` is opt-in);
Zig has none.  Charmi ships the gopls surface with the `-remote=auto` behaviour on by default, plus transactions.

## Implementation plan (Sonnet-sized slices, in order)

1. **S1 tree skeleton + read commands one-shot.** `charmc/src/tools/codecmd.charmi`: argv parsing, LOC/SYMBOL
   resolution (symbol path over the index), output (text/JSON Lines, `-n`/`--page`/`-k`/`-C`).  `find def refs hover
   sig outline symbols` in-process.  Corpus tests in tests/charmc/code/.  `charmi code` in COMMANDS, help, man.
2. **S2 daemon transport.** `charmc lsp --daemon`: unix socket in server.charmi beside stdio, `charmi/code` and
   `charmi/hello`, peer-uid check, idle exit, log.  Client side: connect, flock-guarded spawn with ready pipe,
   one-shot fallback, build-id socket name.  TLA+ spec for start/connect/stop races (`specs/tla/code_daemon.tla`,
   charmi-tla).
3. **S3 freshness + memory.** stat-on-request, watcher integration, LRU drop under RSS limit, systemd-run scope
   spawn.  Bench harness tests/bench/code/ with the targets above.
4. **S4 `diag`, `actions`, `apply`, `type`, `doc`, `callers/callees`, `impls`.**  Fix IDs from actions_json; manifest
   `[lints]` honoured.
5. **S5 transactions + `fix`.**  A shared `lsp/txn.charmi` (plan, in-memory re-check, diff, atomic write); move
   fixcmd/fix_program under `code fix`; fold `fmt --fix`; delete `charmi fix`; update docs, skills, changelog fix rule.
6. **S6 `rename` + `move` migration.** Port rename.charmi/refactor.charmi/movedecl.charmi onto txn; delete top-level
   `rename`/`move`; update tests/charmc drivers, extension, docs.
7. **S7 `./x` on the tree.**  tools/xcli/lsp.py becomes a client of `charmi code` (keep its text fallback); `./x
   uses|find|outline` for .charmi via `code refs|find|outline`; skills (charmi-nav, x-core notes) updated.
8. **S8 `imports`, `inline`.**
9. **S9 `extract fn|const|module`** (XL-ish: capture analysis, linear values made explicit; ergonomics review).

S1-S3 are the critical path (the speed); S5-S6 are the migration; S7 is where this repo's agents feel it.

## Open questions

1. Share one daemon between the editor and the CLI (the editor connects to the socket instead of spawning stdio)?
   Saves a second warm copy (GBs on charmc); defer until S3's RSS numbers are in.
2. `charmi fmt` stay top-level (proposed) or move to `code fmt` only?
3. Default memory cap 4G vs. the repo's 8G slice: one daemon per worktree times many agents could exceed host RAM;
   may need a per-user cap on live daemons (evict the least recently used).
4. Should write commands refuse on a dirty tree by default (today's `fix`) or rely on the transaction alone
   (proposed for agents: `--allow-dirty` default on when stdout is not a TTY?).
