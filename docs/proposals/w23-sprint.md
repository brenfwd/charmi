# W23: the "break everything" cleanup sprint

Status: proposal, 2026-11-22.  Measured on master `a2a1d4369` on the 16-core development host.  Analysis only: nothing
here is implemented.  Counts are `git grep` line counts unless stated; "est." marks an estimate, everything else was
measured.

Goal (the user's brief): one sprint in which API compatibility, constants, error codes and file layouts may all break,
ending with a codebase that is fit to be made public, easy to maintain and faster to develop.  Added by the user
during the analysis: refactoring itself must become magical, for first-party code and for users (section 8), and
history is rewritten on a new trunk `main` while `master` stays frozen (section 9).

Contents: 1 decision records, 2 error codes, 3 bootstrap and seed, 4 cruft and maintainability, 5 modernizing charmc,
6 development speed, 7 public-release embarrassments, 8 magical refactoring, 9 history rewrite and cut-over,
10 sprint plan, 11 questions for the user.

## Summary of the evidence

| Area | Number |
|---|---|
| Tree | charmc/src 258 files, 317,546 lines; std 133 files, 117,396 lines; 88,082 lines of Python in 277 files |
| Decision citations outside `docs/decisions.md` | 11,951 lines; `docs/decisions.md` itself 3.07 MB |
| Diagnostic codes | 195 in 12 letter groups; `T001` raised at 133 sites; no `explain` command |
| Seed | 9 release assets in 5 days; 19 old seeds (72 MB) still in master's history; 67 tags |
| `-O0` build of charmc | 69 s wall on one core of 16; code generation 48.6 s of it |
| Trains | 61 landed; clean median 23 min, with a RED or CONFLICT 85 min; 51% were not clean |
| Full gate | median 19.9 min, p90 31.7 min, max 42.6 min |
| Refactoring | 33 Python regex codemods, 4 with hand-kept exclude lists; fmt-plugin rewrites are untyped and single-expression |
| History | 1,695 first-parent commits, 303 foldable; 72.3 MB of seeds and 24.2 MB of decisions in old blobs; 333 tooling lines name `master` |

## 1. Decision records

### Current state

- `docs/decisions.md` is 3,065,180 bytes (about 3,400 numbers, D-1 to D-3475) and accounts for 31 MB of git history.
  It is `merge=union`, lanes reserve number blocks, and `./x regen` assigns `docs/decisions/unassigned/*.md` notes.
- Citations outside that file: 11,951 lines.

| Area | Lines | Files |
|---|---|---|
| charmc/src | 4,599 | 236 of 258 |
| docs/checklists | 1,952 | 185 |
| tests/reject | 1,161 | 956 |
| tests/run | 957 | 676 |
| docs/internals/index.md | 700 | 1 |
| std | 563 | 84 |
| tests/charmc | 327 | 32 |
| tests/unit | 312 | 60 |
| tests/lsp | 185 | 57 |
| tools | 167 | 57 |
| docs/spec/index.md | 147 | 1 |
| examples | 117 | 49 |
| editors | 96 | 33 |

- In charmc/src: 3,412 `//` comment lines and 2,362 `///` doc lines (charmc + std) cite a number; 884 string
  literals do, so users see them: `"... (decisions D-1720)"`, `"(spec 4.4, decisions D-1721)"`.  84 test
  expectation lines (`expect-message` and the like) pin such text.
- 343 lines in 169 files say "the user" or "user decision"; the registry header itself cites one
  (`charmc/src/codes.charmi:1`: "the source of truth (D-1600)").
- The mechanism is also a landing cost: `docs/decisions/unassigned/channels-select.md` is the single most conflicted
  path in the train log (10 of 42 CONFLICT lines), `docs/decisions.md` changed in 33 of the last 600 commits.

### Target state

- **`docs/design/<topic>.md`**, about 25 documents by topic (ownership and linearity, borrowing, range proofs, comptime,
  macros, errors, modules and packages, build cache, bootstrap, static linking, crypto, wire, rpc, fibers, formatter,
  language server, ...).  Each has: the rule, why, the alternatives rejected, what would change the answer.  This is
  the RFC-style record a contributor reads; it is edited in place, not appended to.
- **Spec and internals carry their own rationale** in a short "Why" paragraph where the rule is surprising; they never
  cite a number.
- **Code comments explain**: `// the borrow lasts as long as what it was stored in`, never `(D-1720)`.  Where a
  comment's only content is the number, the reason replaces it or the comment goes.
- **Diagnostics cite nothing internal.**  A diagnostic names its code; `charmi explain CODE` (section 2) holds the
  long form and the spec section.
- **No registry, no numbers, no tooling**: `./x d`, `./x decision`, `tools/coord/decisions.py`, the regen step, the
  `merge=union` attribute and number reservation are deleted.  A change's rationale goes in its commit message and, if
  it changes a rule, in the design document.
- `docs/decisions.md` and `docs/checklists/` leave the tree and `main`'s history (question 2); they stay on the
  frozen `master`.
- A preflight lint refuses `D-[0-9]{3,4}` anywhere in the tree.

### Migration

1. Write the design documents **first**, from the decisions (`./x d -k TOPIC`), while the numbers still resolve:
   6 lanes of about 4 topics each.
2. Comment hygiene per directory (one pass per file, shared with section 4's phase, `charmi0` and `TEMP` wording, since
   they are the same files): strip the citation when the sentence already explains, otherwise replace it with a
   one-clause reason from `./x d`.  About 60% of comment citations are parenthetical after a full sentence (est. from
   samples), so a codemod strips those and an agent handles the rest.
3. Diagnostics: 884 literals, then the 84 pinned expectations and the affected message tests.
4. Tests: a codemod strips citations from `tests/**` headers (2,118 lines in tests/run and tests/reject).
5. Delete the registry and its tooling; turn the lint on.

Risk: low for comments; medium for diagnostics (wording pinned by tests in several places).  Rationale lost if step 1
is skipped or thin: a reviewer checks each design document against its decision list.  Cost: **L** (about 16 lanes),
almost all Sonnet.  Depends on: the charmc/src layout move (section 4) landing first, so the per-directory lanes do
not conflict with it.

## 2. Error codes

### Current state

- `charmc/src/codes.charmi` (289 lines): 195 codes in letter groups, numbered in order of addition:
  T 70, D 31, W 24, N 17, C 14, L 13, S 12, M 8, P 8, B 5, I 2, U 1.
- Numbering gaps from deleted codes: `D003`, `D006`, `D013`, `D015`, `D018`..`D025` (most), `T056`, `T059`, `T061`,
  `L013`, `C004`, `M005`, `W005`, `W010`.
- Catch-alls: `T001` "type mismatch" is raised at 133 sites, `S001` at 62, `T002` at 47, `C008` at 40.
- History leaks into user-facing codes: `T015` "feature not supported yet in this compiler phase" (83 sites), `I002`
  "not ported to charmc yet" (`codes.charmi:268`).
- `D` means dependency, build option, generator, target triple, static linking, fuzzing and "charmc ran out of
  memory" (`D031`) at once.  Warnings are a separate list (`WARNING_CODES`, `codes.charmi:272`) that includes `D026`,
  `D027`, `M005` and `N013`, so the letter does not say error or warning.
- There is no `charmi explain`; the only "explain" in the CLI is `--explain-cache` (`charmc/src/cli.charmi:172`).
- Where codes are pinned: 7,690 marker lines in 1,367 test files (`// expect-error:` 3,329, `// <-` 3,280,
  `// expect-warning:` 73); 2,082 test files and 986 goldens are **named** by code (`tests/reject/t007_...`);
  526 lines in tests/unit; 953 lines in docs; 24 files under editors/ and the user docs.

### Target state

- **Format `L` + 4 digits** (`T0201`): the letter is the checker that reports it, the hundreds digit is a documented
  subtopic, numbers within a block are assigned once and never reused.  Proposed letters:

| Letter | Category | Blocks (hundreds) |
|---|---|---|
| S | syntax | 00 lexical, 01 items and statements, 02 expressions |
| N | names and modules | 00 lookup, 01 visibility, 02 imports and packages |
| T | types | 00 mismatch and inference, 01 calls, 02 patterns and `match`, 03 generics and interfaces, 04 literals and casts, 05 declarations |
| L | linearity | 00 unreleased, 01 moved, 02 `defer` |
| B | borrowing | 00 conflicts, 01 escapes, 02 threads |
| P | proofs (no panics) | 00 bounds, 01 arithmetic, 02 stack |
| C | comptime | 00 evaluation, 01 reflection |
| M | macros | 00 expansion, 01 hygiene |
| F | unsafe and FFI | 00 unsafe, 01 C interop, 02 static linking and targets (from `D`) |
| K | packages and build | 00 manifest, 01 dependencies, 02 cache and generators (from `D`) |
| X | tools | 00 test and fuzz, 01 fmt plugins, 02 doc (from `D`, `U`, `W006`) |
| I | internal | 00 compiler bug, 01 resource limit (`D031`) |

- **Severity is not in the code.**  A warning is the same code reported as a warning; `WARNING_CODES` becomes a
  `severity` field.  The `W` letter goes.
- **Every code has a stable name** (`type-mismatch`, `value-not-released`) used by `charmi explain`, by a future
  `@allow`, and in documentation URLs.
- **Registry record**: `{ code, name, category, severity, summary, explain }`, where `explain` is
  `@embed("explain/T0201.md")`: what it means, a minimal failing example, the fix, the spec section.  A test
  compiles every example and asserts it reports exactly that code, so the explanations cannot rot.
- **`charmi explain T0201`** and `charmi explain type-mismatch` print it; every diagnostic's footer says
  `for more: charmi explain T0201`; `docs/errors.md` is generated from the registry.
- Catch-alls are split: `T001` into about 10 codes by situation (argument, return, assignment, branch arms, operand,
  ...); `T015` and `I002` become one "not implemented" internal code with the feature named in the message.

### Migration

1. One Opus lane writes the mapping table `old -> new, name, block` (195 rows) and the registry record; reviewed by
   the user (question 3) before anything moves.
2. One codemod lane, landed **alone in a quiet train** (it touches about 3,500 files): rewrite `codes.charmi`, every
   quoted code in charmc/src, the 7,690 markers, tests/unit, docs, editors; `git mv` the 2,082 test files and their
   goldens; regenerate.  The codemod is driven by the table and is re-runnable, so it can be re-applied on a moved
   base instead of being merged.
3. `charmi explain` and the registry record (Opus, one lane).
4. Explanations: 195 short files, 4 Sonnet lanes by letter group, each example checked by the test.
5. Splitting `T001` and the other catch-alls: 2 Opus lanes, after the renumbering.

Risk: medium.  The renumbering conflicts with every open lane, hence the quiet train and the freeze in wave 0.
Cost: **L**.  Depends on: nothing; must come **before** every per-directory codemod so those do not rebase over it.

## 3. Bootstrap and seed

### Current state

- The seed is `charmc.wasm.gz` (13.5 MB of wasm, about 4.3 MB gzipped), a GitHub release asset pinned by url and sha256
  in `third_party/deps.toml:127`; `bootstrap/charmc.wasm.txt` is its manifest.  9 seed releases exist, cut between
  2026-11-17 and 2026-11-21: almost two a day.
- Before that the seed was in git: 19 versions on master's history, 72 MB of a 157 MB history (all refs: 22 versions,
  84 MB of 185 MB of blobs; the pack is 406 MiB with 136 remote branches and 333 `wip` refs).
- 67 tags: 56 `charmc-seed-N`, `charmi0-seed-1`, 9 `seed-<sha>`, `green`.  The audit chain they served is retired
  (D-3353), which said the tags are never deleted; the user allowed deleting tags on 2026-11-22.
- Remnants of the retired chain: `Makefile` still has `ROUTE ?= wasm  # wasm or chain` and names the deleted
  `tests/charmc/build.py`; `scripts/chain_hash.py`; the caches live in `~/.cache/charmi-chain/`; `docs/bootstrap.md`
  has a "History: the Python seed and the audit chain" section.
- Five scripts make the route: `bootstrap/wasm_bootstrap.sh` (356 lines), `scripts/bootstrap.sh` (203),
  `tests/charmc/wasm_build.py` (137), `tools/wasm_seed.py` (226), `tools/coord/seed_step.py` (161), plus
  `bootstrap/wasm.c` (2,318 lines, the C interpreter that is the trust root).
- Stage 0 compiles the **seed commit's** source taken with `git archive`, so the seed's commit must stay in history,
  merged `--no-ff` and never squashed (`docs/bootstrap.md:89`).  The gate refuses otherwise.
- Phase A / phase B: a feature lands unused, a seed is cut on a GREEN master-ci commit and passes a full gate, then
  a `*-phaseb` branch uses it.  It is a planning step on every language feature and the reason for the refresh rate.
- `charmi0` (the deleted Python compiler) is still named 1,950 times in the tree: 156 times in 99 charmc/src files,
  17 of them "port of charmi0/..." file headers (`charmc/src/frontend/ast.charmi:1`, `astprint.charmi:1`, `audit.charmi:1`,
  `backend.charmi:2`), and `charmc/src/support/` holds `pyfmt`, `pyrepr`, `pyfloat` (Python's number formats, kept
  for parity with a compiler that no longer exists).

### Target state

- **One command**: `./x bootstrap` (and `make`), which fetches the seed, runs stage 0 and 1, builds HEAD, and with
  `--verify` builds stages 2 and 3 and compares them.  The five scripts become one Python module behind it;
  `bootstrap/wasm.c` and the POSIX-shell entry point for packagers stay.
- **The seed stays a pinned release asset** (question 4).  In plain git it would add 4.3 MB per refresh, which at this
  week's rate is about 50 MB a week; git LFS on a public repository spends a bandwidth quota on every clone.  A
  tagged release additionally ships a source tarball with its seed inside, so a packager needs no network.
- **Phase A / phase B disappears as a planning step.**  Every train that lands builds a candidate seed from its green
  commit (2.5 min, in the background after the push) and uploads it; the next train's first commit pins it.  A
  feature that landed in train N is usable in `charmc/` and `std/` in train N+1 with no lane, no `*-phaseb` branch
  and no separate full gate: the pin rides the next train's gate.  Preflight's seed check (D-1953) stays as the guard.
- **No history requirement.**  Stage 0 takes the seed commit's source from a small source archive stored beside the
  seed asset (same sha256 pin) when the commit is not in history, so squashes, rebases and tarballs all work and the
  two `GATE REFUSED` seed-history cases go away.
- **Retention**: seeds of tagged releases are kept forever; others for 90 days.
- **Deleted**: every tag, locally and on origin (section 9; `green` becomes a branch); `ROUTE=chain`; the history
  section;
  `scripts/` (two files, folded into `tools/`); the name `charmi-chain` for caches; every `charmi0` mention;
  `support/py*` renamed for what they do (`numfmt`, `repr`, `floatfmt`).

### Migration

1. Chain remnants and renames (Sonnet, 1 lane).  2. `./x bootstrap` consolidation (Sonnet, 1 lane).  3. Source
archive for stage 0 and removal of the history checks (Opus, 1 lane: it is the trust path).  4. Train-built candidate
seeds and auto-pin (Sonnet, 1 lane, in `tools/coord/queue_runner.py`).  5. Tags and releases cleanup at the cut-over
(section 9).

Risk: medium for step 3 (a wrong archive is caught by the manifest's tree hash and by `--check`, which rebuilds the
seed bit for bit).  Cost: **M**.  Depends on: section 9 (the rewrite needs step 3) and question 4.

## 4. Other cruft and maintainability

### Compiler structure

- **87 files at the top of `charmc/src`**, beside `sema/` (93 files), `codegen/` (11), `lsp/` (11), `support/` (10),
  `fmt/` (9), `ct/` (8 + 4), `lower/` (8), `bindgen/` (6), `borrow_fn/` (6), `ranges_fn/` (5).
- **Confusing pairs**: `borrow.charmi` (1,047 lines) + `borrow_fn.charmi` (1,732) + `borrow_fn/`; the same for
  `ranges`; `ct/` beside `sema/ct_for`, `sema/ct_misc`, `sema/ct_state`, `sema/comptime_check`,
  `lower/comptime_only`; `buildcache`, `buildstore`, `checkcache`, `checkkey`, `cacheverify`, `remotecache` side by
  side; abbreviations `sigb`, `hirq`, `vsel`, `sema/untaken`.
- **Giant files**: 45 files over 2,000 lines hold 156,975 lines, half the compiler.  The largest:
  `lsp/features.charmi` 7,708, `parser.charmi` 7,417, `driver.charmi` 6,224, `types.charmi` 5,713,
  `lsp/actions.charmi` 5,489, `deps.charmi` 5,480, `project.charmi` 5,462.  Four files exceed 50,000 tokens and 29 more
  exceed 25,000 (bytes / 4): one read of `lsp/features.charmi` is about 67,000 tokens, a third of an agent's budget.
- **Giant functions**, 15 over 316 lines: `sema/template_call.charmi:1432` `call_in` 745; `astprint.charmi:151`
  `node_tree` 715; `fmt/equiv.charmi:473` `node_eq` 616; `hir.charmi:2987` `expr_fields` 610;
  `workspace.charmi:586` `members_of` 506; `sema/closures.charmi:903` `finish_closure` 387;
  `cli.charmi:2371` `run_members` 374; `sema/reflect_check.charmi:339` `reflect_in` 371;
  `sema/methods.charmi:465` `method_call_on` 364; `sema/coerce.charmi:343` `coerce` 358;
  `project.charmi:4391` `dep_entries_in` 344; `query.charmi:123` `main` 327; `lsp/index.charmi:2361` `walk_expr`
  322; `sema/embed_dir_check.charmi:566` `scan_and_build` 318; `stack.charmi:1016` `check_in` 316.
  `node_tree`, `node_eq`, `expr_fields` and `walk_expr` are per-node-kind tables that reflection could generate.
- **Duplicated helpers**: FNV hash 5 times (`affected.charmi:133`, `ast.charmi:1340`, `fastcheck.charmi:60`,
  `fmt/diff.charmi:54`, `fmt/doc.charmi:646`); hex helpers 14 times (`buildcache.charmi:418`, `ct/keys.charmi:19`,
  `embed.charmi:105`, `lexer.charmi:1923`, `project.charmi:744`, `staticlink.charmi:625`, ...); path join 3 times
  (`cheaders.charmi:1022`, `fastcheck.charmi:308`, `inputs.charmi:452`); 7 string-escape routines; a 1,605-line
  `charmc/src/support/toml.charmi` beside a 175-line `std/toml.charmi`; per-feature JSON writers in `audit`, `cli`,
  `phases`, `lsp/actions` and a separate `hir.charmi:2039` `add_json`.
- **History in the code**: 618 `TEMP(8x)` markers (`TEMP(8l)` 252, `TEMP(8h)` 66, `TEMP(8j)` 47; for example
  `driver.charmi:4242`); 620 "phase N" lines in 253 charmc and std files; 177 in std comments
  (`std/crypto.charmi:35` "(slice R)"); 8 `tests/unit/test_phase*` modules; 140 tracked paths with `phaseN` in the name.
- **Internal knobs**: about 56 `CHARMI_*` environment variables, at least 14 test-only (`CHARMI_LSP_INJECT_FAULT`,
  `CHARMI_TEST_FASTCHECK_EDIT`, `CHARMI_GEN_TWICE`, `CHARMI_FMT_FAIL_REPLACE`, ...), and debug flags in the public
  CLI's flag list (`--dump-cir`, `--dump-hir`, `--dump-modules`, `--emit-tokens`, `--emit-ast`, `--emit-llvm-raw`).

Target: `charmc/src/{frontend,sema,checkers,middle,backend,build,tools,lsp,fmt,support}/`, with `main`,
`main_wasm`, `cli`, `diagnostics`, `codes` at the root; no file over 1,500 lines and no function over 150 (a preflight
lint with a ratchet: the count of offenders may only fall); one helper per job in `support/` or std; test-only
variables behind one `CHARMI_TEST_HOOKS` gate and debug flags under `charmi debug ...`.

Migration: (1) the layout move, a pure `git mv` plus an import codemod, in a quiet train; (2) file splits as pure
moves, 8 lanes by directory in parallel (recorded in `.git-blame-ignore-revs`); (3) helper dedup, 1 lane;
(4) long functions, 4 Opus lanes for the sema ones, 1 for the reflection-generated tables.
Risk: the move conflicts with everything (hence quiet train); splits are safe when pure.  Cost: **L**.

### Standard library API

- Constructors: `init` 66, `new` 31, `open` 11, `from` 9, `with_capacity` 8, `create` 6.  Eight modules define both
  `init` and `new` (event, io, llvm/ir, log, metrics, pipe, str, sync); `std/log.charmi:262` uses `new` and `:344`
  `init` in one file; `create` means "open for writing" in `std/fs.charmi:240` and "allocate a T" in
  `std/mem.charmi:502`.
- Destructors: `deinit` 99, `close` 31, plus `release`, `free`, `drop` (`std/json/derive.charmi:598`), `dispose`
  (`std/mem.charmi:378`).  `fs` `close` returns `IoError!void` (`std/fs.charmi:374`), `net` `close` returns `void`
  (`std/net.charmi:980`).
- Accessors: `len` 29 against `is_empty` 18; `count` means occurrences in `std/str.charmi:246` and current value in
  `std/metrics.charmi:199`; `get` 25 and `at` 10; `push`, `add`, `append`; `as_slice`, `bytes`, `slice`, `items`.
- Errors: 28 `*Error` enums plus three bare `Error`; "invalid" is spelled `Invalid`, `InvalidInput`, `Malformed`
  and seven `InvalidX`; end of input is `EndOfStream` and `Short`.  The w22 error-context checklist still has items
  4 to 7 open.
- Allocators: first parameter in 71 constructors, after `self` in 24 methods, last in 21
  (`std/str/format.charmi:838`).
- Layout: `std/collections.charmi` is one 4,169-line file; `std/embed_testdata/` is test data inside std; possible
  duplicate pairs to check: `std/hash` and `std/crypto/hash`, `std/sqlite3` and `std/db/sqlite`.
  (`std/awslc.charmi`, 26,102 lines, is generated by bindgen and is fine.)

Target: one written naming table in `docs/style.md` and a lint for it.  `init` constructs (allocator first), `new` is
gone; `deinit` releases memory, `close` ends an OS resource and always returns its error; `len` + `is_empty` on every
sized type; `count(x)` only for occurrences; one error vocabulary (`Invalid*`, `EndOfInput`, `NotFound`); the
allocator always first after `self`.

Migration: an Opus lane writes the table from the counts above; 4 Sonnet lanes apply it by module group with the
language server's rename; examples and tests follow by codemod.  Risk: medium (wide, but the compiler finds every
miss).  Cost: **M**.  Depends on: the error-code renumbering only for the test files it renames.

### Tests

- 4,873 tracked files under `tests/` in 21 directories, 8 of them with under 10 files (`tests/heap7h` 1,
  `tests/fmt_plugins` 1, `tests/vendored` 1, `tests/sqlite` 2, `tests/awslc` 2, `tests/perf` 2, `tests/c_malloc` 4,
  `tests/llvm` 6).
- `tests/run_tests.py` is 2,629 lines and 99 functions, and understands 14 kinds of `// name:` directive.
- **2,023 dump goldens** (`tests/charmc/goldens/dumps/`): one file per corpus case holding four opaque digests
  (`ast 372ca1f8...`, `cir ...`, `modules ...`, `tokens ...`).  They were the parity check against `charmi0`.  Now they
  only say "something changed": 21,865 golden-file changes in the last 300 commits that touched them; 109 of the last
  week's 1,287 commits are "generated test data regenerated"; the train's regen stage is a median 1.6 min and p90
  4.5 min per attempt; goldens are 4 of the 16 most-changed paths.
- Python: tests/unit 117 files and 29,159 lines, tests/lsp 69 files and 15,547, tests/charmc 34 files and 13,535.

Target: `tests/{corpus/{run,reject,test},compiler,lsp,tools,data}`; `run_tests.py` as a package of modules under 500
lines; the digest goldens **deleted**, replaced by about 40 readable goldens of chosen cases; unit tests named for
what they test.  Porting the corpus runner into `charmi test` is worth doing but is not in this sprint (cost L).
Cost: **M**.  Risk: low; the digests have no reviewer today.

### Tools and docs

- `tools/`: 122 files; `tools/codemods/` holds 33 one-off scripts named by slice (`11x_comptime_arg.py`,
  `ab5_option_try.py`, `eg6a_arena_loans.py`, `st3b_new_like.py`); 23 shell scripts; `tools/coord` (19 files) and
  `tools/xcli` (15) overlap in purpose; 9 tools files are referenced by at most one other file.
- `docs/`: 7.2 MB.  `docs/checklists/` is 173 files and 2.5 MB (110 named `phase*`, 23 `w*`).  Internal working papers
  sit beside user docs: `review-2026-11-10.md`, `ergonomics-charmc.md`, `ergonomics-minecraft.md`,
  `protobuf-findings.md`, `minecraft-writeup.md`, `backlog.md`, `future.md`.
- `docs/internals/index.md`: 55 of 72 headings carry a phase or slice name; 300 "phase N" lines.  `docs/spec/index.md`: sections
  10 and 11 are "Checkpoint 1" and "Roadmap", 19 of 100 headings carry a phase name; it is one 277 KB file with
  153-character average lines, the second most conflicted and the most changed file (52 of the last 600 commits).
  `docs/std/index.md` is 170 KB and changed in 49.

Target: `docs/{spec/NN-chapter.md, std/<module>.md (generated from doc comments), internals/<stage>.md, design/,
guide/}`; a roadmap file outside the spec; working papers and checklists in the archive; codemods deleted after wave 4
(one generic codemod helper kept); `tools/coord` + `tools/xcli` merged under `tools/x/`.
Cost: **M**.  Risk: low.  Splitting the spec also removes the largest conflict and context cost in the docs.

## 5. Modernizing charmc

The compiler already uses what the seed has long accepted: `??` 5,861 times (3,597 as `?? return|break|continue`),
`let`-`else` 1,090, `is` patterns 848, `[_]` 687, `distinct` 291.  What it does not use is the newest work, part of
which is **still in the queue and not on master** (`m-coerce-slice`, `m-dyn-coerce`, `m-defer-init`, `m-codemods` were
pending or in conflict in the train of 2026-11-22T08:24Z).

| Feature | Old-idiom sites in charmc/src | Codemod | Kind | Worth |
|---|---|---|---|---|
| container to slice coercion | 6,361 `.as_slice()` (`deps.charmi` 365, `lsp/features.charmi` 290, `driver.charmi` 276) | none yet | compile-checked loop | highest: about 2% of all lines lose noise |
| `defer let` | 3,871 `defer x.deinit()`, of which adjacent `let`/`defer` pairs convert | none yet | mechanical on adjacent pairs | high |
| counter loops to `for` / ranges | up to 1,392 `var i = 0` counters; 3,222 `while` against 3,154 `for` | `idiom_index_loops.py`, `idiom_range_loops.py` | mechanical, conservative; rest manual | high |
| `for` over a container | 124 `.iter()` / `.iter_mut()` headers | `for_into_iter.py` | mechanical | medium |
| `heap.page()` ambient allocator | 249 | `misc_page_alloc.py` + exclude list | compile-checked loop | medium |
| error lifting | 101 trailing `Ok(e?)`; 196 `?? return Err(Abort...)` | `errlift_whole_result.py`, `ab5_option_try.py` | compile-checked loop | medium |
| array length inference | 76 `: [N]T = [` | `arrinfer_b.py` | mechanical | low |
| inferable generic arguments | 29 (regex undercounts) | `drop_inferable_T.py` | compile-checked loop | low |
| `say` merging | some of 3,091 `say(ck, "...")` lines | `idiom_say_merge.py` (`--count` sizes it) | mechanical | low |
| error context (`e.errno()`) | checklist item 6, a handful | none | manual | low |
| implicit `dyn` views | about 20 explicit `dyn I(x)` | partial | needs types | low: charmc barely uses `dyn` |
| method macros | 2 | `method_macros_println.py` | mechanical | none: charmc does not print this way |
| `is_some()` then use | 535 `if ...is_some()` lines (upper bound) | none | manual | medium, opportunistic |

Estimated effect: 7,000 to 9,000 lines touched, about 2,000 to 3,000 removed (est.).  Mechanical or compile-checked:
slices, `defer let`, `for`, arrays, `say`, `heap.page`, error lifting.  Manual: the counter loops the conservative
codemod refuses, `is_some` chains, and the reflection-generated tables of section 4.

Order: the pending feature lanes land, a seed is cut (S1), then the codemods run **after** the layout move and file
splits, each as a re-runnable script that is re-applied on a moved base ("take ours, re-run") instead of merged.
Each codemod lane is partitioned by directory.  Risk: low per codemod (the compiler and the bootstrap fixed point
check them); the bootstrap NOTE "codegen shift" will fire and needs one more seed (S2).  Cost: **M**.

## 6. Development-flow speed

### Where the time goes

**The compiler compiling itself** (`CHARMI_PHASE_TIMES=-`, `-O0`, `--no-cache`, HEAD's `-O2` charmc):

| Stage | Seconds |
|---|---|
| code generation | 48.6 |
| borrow | 4.2 |
| stack | 4.1 |
| sema | 3.5 |
| ranges | 3.3 |
| linearity | 2.0 |
| parse | 1.3 |
| lower | 1.2 |
| resolve, call graph | 0.9 |
| **total** | **69.4** (63 s user: one core of 16; 3.7 GB peak) |

`check` alone is 18.8 s, also on one core.  `-O0` code generation in shards exists (D-2880) but only with the build
cache on, without `-g`, for the Linux host (`charmc/src/build/driver.charmi:4254`); `-O2` is split by default
(`driver.charmi:4285`) and takes 154 s per stage.  A corpus case compiles in 0.3 s (`tests/run/hello.charmi`) to 1.8 s
(`tests/run/rpc_ambient_many.charmi`), so the corpus cost is the number of cases and variants, not the compiler.

**The full tier** (master-ci on `f2d62736`, 1,877 s wall; stages run in parallel, seconds are each stage's own wall):
corpus + variants + unit 1,407; build cache (`--cache-twice`) 1,401; cross 944; examples 908; charmc tests 894;
lsp 681; static 200; bootstrap 526 (stage 2 154 s, stage 3 160 s).

**Trains** (`~/.local/share/charmi-coord/queue/log`, 61 landed trains, 231 lanes):

| Measure | Value |
|---|---|
| preflight | median 0.1 min |
| regen | median 1.6 min, p90 4.5 |
| spot checks | median 0.6 min, p90 7.2 |
| full gate | median 19.9 min, p90 31.7, max 42.6 |
| train wall time | median 45 min, p90 162, max 499 |
| clean trains (30) | median 23 min |
| trains with a RED or CONFLICT (31) | median 85 min |
| RED events | 69: full gate 47 (20 of them the bootstrap stage), spot checks 19, regen 2, preflight 1 |
| CONFLICT lines | 42 in 14 trains; 85 fixer pushes |
| lane-weighted time from train start to landing | 94 min |

So a lane that takes 2 hours to write waits about 1.5 more to land, and half of that is other lanes' failures.

**Agents**: 33 source files cost over 25,000 tokens to read once; the spec, internals and std docs are single files of
277, 389 and 170 KB.

### Proposals

| # | Change | Expected gain (est.) | Cost | Tier |
|---|---|---|---|---|
| 1 | `-O0` code generation in parallel by default (shards without the cache condition, and with `-g`) | codegen 48.6 s to about 8 s; dev build 69 s to about 30 s | M | Opus |
| 2 | The per-function checkers (borrow, stack, ranges, linearity: 13.6 s) on the worker threads | `check` 18.8 s to about 8 s; dev build to about 20 s with #1 | M | Opus |
| 3 | Delete the digest goldens (section 4) | regen stage 1.6 to 4.5 min per attempt gone; 109 commits a week gone; fewer conflicts | S | Sonnet |
| 4 | Conflict probe at `./x queue add` (`git merge-tree` against integ and the pending lanes): the author resolves before the train | most of the 42 CONFLICT stops | S | Sonnet |
| 5 | A red train bisects by lane merge and moves the failing lane to the next train with its fixer, instead of holding every lane | dirty-train median 85 min toward 40; lane latency 94 toward 50 min | M | Sonnet |
| 6 | Affected smoke in the lane before queueing (`./ci.sh --affected`, 3.5 to 7.5 min, on the lane's own time) | most of the 19 spot-check and part of the 47 gate REDs caught before the train | S | Sonnet |
| 7 | Gate runs one variant per corpus case plus a rotating sample and `--cache-twice` on a sample; master-ci keeps the full set | full gate 20 min to about 12 | S | Sonnet |
| 8 | Affected-test selection for the corpus by import closure (charmc already has `--affected`) in spot checks | spot checks p90 7.2 min to about 2 | M | Sonnet |
| 9 | File and function size lint (1,500 and 150 lines) and the docs split | no file over about 15,000 tokens; fewer same-file conflicts | with section 4 | Sonnet |
| 10 | Train-built seeds (section 3) | no phase-B lanes, no seed-refresh gates (9 last week at 20 to 35 min each) | S | Sonnet |
| 11 | Bootstrap stage in the gate only when `charmc/` or `std/` changed (it is the largest single RED source, 20) and stage 3 only on master-ci | 5 to 10 min off gates of tooling and docs trains | S | Sonnet |

#1 and #2 pay on every build by every agent and human, so they go first.  #4 to #6 attack the 51% of trains that are
not clean, which is where most landing time goes.  Risk: #5 and #7 change what the gate promises (question 5); #1 and
#2 must keep the output byte-identical (the stage 2 == stage 3 check proves it).

## 7. What a public release would be embarrassed by

- **Personal and host details**: `/home/user` in 23 files (tools/coord 6, tests/run 5, the skills), `machost` in
  7, `devhost`, `armhost`; model and vendor names in 48 files (406 lines); "swarm", "coordinator", "lane" in 281 files.
- **No project files**: `CONTRIBUTING.md`, `SECURITY.md`, `CODE_OF_CONDUCT.md`, `CHANGELOG.md` are missing;
  `.github/workflows/` has only `release.yml`, so a pull request has no CI: the gate runs only on the development host.
- **History** (rewritten on `main`, section 9): 3,689 commits, 2,620 with a `Co-Authored-By` trailer, 1,287 in the
  last 7 days, subjects such as
  "integ: tests follow std-error-context"; 136 remote branches; 333 `wip` refs; 72 MB of old seeds.
- **Stray files**: `examples/site/index.html~`, `tests/run/embed_dir_data/notes.txt~`,
  `tests/test/embed_dir_data/notes.txt~` (check whether the embed tests need them); example numbers skip 32, 34, 40.
- **Third-party data**: `tests/minecraft/data/blockstates-1.21.1.json` (230 KB) and the protocol tables derive from
  Mojang's game data; the examples use the Minecraft name.  A license and trademark check is needed before
  publishing; the fallback is to generate the data at test time.
- **User-visible history**: `T015` "...in this compiler phase", `I002` "not ported to charmc yet", "(decisions
  D-NNNN)" in 884 strings, `charmc/src/build/driver.charmi:4242` "TEMP(8w): LLVM's leftover stderr text is not printed yet".
- **A diagnostic that points at the wrong place**: building charmc without the LLVM link words reports `D012`
  "`LLVMDisposeModule` is not available in static builds" with the caret under `@stack_hint(2097152)` in
  `std/llvm/heavy.charmi:78`, 50 times.  It should be one error naming the missing link input.
- **Two names for one tool**: the binary is linked as both `charmi` and `charmc`; messages and docs use both
  ("`charmc check`" in `codes.charmi:244`, "`charmi doc`" in `:254`).  Pick `charmi` for users and keep `charmc` as
  the compiler's internal name.
- **Version**: `0.1.0` in `pyproject.toml` and the extension, with no release notes or stability statement.
- No secret was found by a pattern scan of the tracked tree (GitHub tokens, AWS keys, private keys); history was not
  scanned and must be before any history is published.

## 8. Magical refactoring

The sprint is a few dozen refactors of a 435,000-line tree.  Charmi's bar for a feature is that the right thing is
easy; a refactor should meet it, for first-party code and for a user's own project.  This section makes one tool do
that, uses the sprint as its first customer, and leaves users a way to follow a library's breaking changes with one
command.

### Current state

- **First-party codemods are Python regex scripts**: 33 files in `tools/codemods/`, named by slice, each a one-off.
  Four keep a hand-maintained `.exclude` file (51 entries) listing the sites where the rewrite did not compile: the
  script cannot ask the compiler, so a person found them by running `check` in a loop.
  The repository's own `./x py` already has `rename(...)`, `refs(...)` and `fix(...)` helpers over the language
  server, which a user of Charmi does not get.
- **fmt plugins exist and are good** (`docs/tooling.md:3`, `charmc/src/fmt/plugins.charmi` 4,027 lines,
  `std/syntax.charmi` 825): rules as constant data, 17 matchers (`std/syntax.charmi:77`), lint / forbid / rewrite,
  templates and `where` / `fix` code in a child process, plugins from dependencies, `// fmt-allow:`, editor quick
  fixes, a findings cache, and `./x fmt-try` for a one-shot rule.
- **Their limits**, each from the documentation:

| Limit | Where |
|---|---|
| A rewrite never has types: `charmc fmt` "matches one file at a time, without running the type checker"; `charmc check` has sema's types but "`.Rewrite` rules are left to `charmc fmt`" | `docs/tooling.md:79`, `:180`; `charmc/src/fmt/lint.charmi` is 220 lines and report-only |
| A match is one expression or declaration; no statement sequence (`var x = init` then `defer x.deinit()`) | `std/syntax.charmi:77` |
| Composition is `All`, `Any`, `Not`, `Inside`; no `has`, no parent, no named bindings; a template sees only `$0`..`$9`, `$args`, `$recv` | `docs/tooling.md:44`, `:64` |
| `where` / `fix` code sees only the outermost function around the match | `docs/tooling.md:96` |
| Overlapping rewrites: the outer is applied, the inner is reported "run again" | `docs/tooling.md:156` |
| Nothing crosses files: no rename, no move of a symbol, module or file from the command line | the language server has rename and a reference index (`lsp/features.charmi`, `lsp/refindex.charmi`), but no CLI and no `willRenameFiles` |
| No test harness for a rule; no migrations a library ships | `tests/fmt_plugins/` holds one file |

### Target state: `charmi fix`

Rules stay what they are (`std.syntax.Rule`, constant data plus optional code) and become the **only** codemod
mechanism.  `charmi fmt` keeps running the cheap, file-local ones; a new command applies any rule with full knowledge:

```
charmi fix                      # apply the project's rewrite rules, typed, to a fixed point
charmi fix --diff | --check     # show the edits; exit 1 when something is pending (for CI)
charmi fix -e 'PATTERN => REPLACEMENT' [PATHS]      # a one-off, no file
charmi fix --rule FILE [PATHS]  # one rule file
charmi rename std.collections.List.size len         # a symbol, field, method, module or package
charmi move charmc/src/frontend/lexer.charmi charmc/src/frontend/lexer.charmi
charmi move charmc.driver.sharding_wanted charmc.build.shards   # a declaration to another module
```

**1. Typed matching and rewriting.**  `charmi fix` checks the workspace once and matches against sema's answers, as
`charmc check` does today, then rewrites.  Types appear in patterns (below), and every matcher that guesses in
`fmt` mode (`.MethodOn`, `.Call`, `.MatchOn`) is exact.  A tree that does not check falls back to file-local
matching with a note, or stops with `--typed`.

**2. Verify, and roll back per site.**  After applying, `charmi fix` checks again.  A rewrite that breaks the build
is undone **at that site only**, by bisecting the edits of the failing function, and listed: `skipped 5 of 412: would
not type-check` with each place and the compiler's message.  This replaces the `.exclude` files and the agent's
check loop, and it is what makes a 6,000-site rewrite safe to run unattended.

**3. Patterns written as code.**  Beside the enum matchers, a pattern in Charmi syntax with holes:

```
Rule {
    name: "defer-let",
    on: .Code("var $x = $init; $..between; defer $x.deinit()"),
    where_types: [("x", .Linear)],
    action: .Rewrite,
    rewrite: "defer let $x = $init; $..between",
    message: "bind and schedule the release together",
    examples: [("var b = Buf.init(a); defer b.deinit()", "defer let b = Buf.init(a)")],
}
```

- `$name` is one expression, pattern, type or identifier; the same name twice must be the same code.
  `$name: T` constrains its type (`$xs: List(_)`).  `$..name` is a run of statements or arguments, possibly empty.
- Statements separated by `;` match consecutive statements of one block; `$..between` allows a gap, and the engine
  checks that the gap does not use what the rewrite moves.
- Composition with bindings, as in clang-tidy: `.Has(&m)`, `.HasParent(&m)`, `.HasAncestor(&m)` (today's
  `.Inside`), `.Bind("name", &m)`.  A bound node is `$name` in a template and `n.bound("name")` in `fix` code.
  `fix` code may ask sema about a node: `n.type_name()`, `n.resolves_to()`, `n.is_used_after()`.
- Comments and blank lines inside a match are kept: a hole carries its trivia, and the formatter runs only on the
  lines that changed.

**4. Renames and moves across files.**  `charmi rename` and `charmi move` are the language server's rename and
reference index behind a command, extended to modules, packages and files: imports, re-exports, doc links,
`charmi.toml` paths and the moved code's own visibility (`pub` added where a move makes it necessary, reported) are
updated together.  The same operations are rule actions, so a migration can state them:
`Rule { name: "list-size", action: .Rename, from: "std.collections.List.size", to: "len" }`, `.Move { from, to }`.
In the editor, renaming or dragging a file updates its importers (`workspace/willRenameFiles`).

**5. Fixes on the declaration.**  The lowest rung needs no rule file:

```
@deprecated("use `len`", fix: "$recv.len()")
pub fn size(self: &Self) usize { self.len() }
```

Every caller gets a warning with a quick fix, and `charmi fix` applies it everywhere.  A library author's migration
is written where the old name lives.

**6. One engine: to a fixed point, never twice.**  All rules' edits are collected per file, the largest
non-overlapping set is applied, the file is parsed again, and this repeats until nothing changes (at most 8 passes).
Two rules that undo each other are detected by a repeated file hash and reported by name.  Idempotence is checked,
not hoped for: the harness runs every rule twice.  `charmi fix` refuses a dirty working tree without
`--allow-dirty`, and prints one summary: files, rewrites per rule, skipped sites.

**7. In the editor.**  Every rewrite, template or code, typed or not, is a quick fix with a preview, plus "apply
in this file" and "apply in the workspace"; a rename or move previews its file list.

**8. A test harness.**  `examples: [(before, after)]` in the rule itself are run by `charmi test`, shown by
`charmi explain` and in the generated docs; `std.syntax.testing.expect_rewrite(rules, before, after)` and
`expect_no_match` for the rest; fixture directories (`NAME.in.charmi`, `NAME.out.charmi`) for large cases.  Each
example is also run a second time and must not change.

**9. A performance budget, enforced by a counted test.**

| Run over charmc/src (317,546 lines) | Budget |
|---|---|
| A syntactic rule, cold | 2 s (parsing is 1.3 s on one core today; files in parallel; files without the rule's required identifiers are skipped by a token prefilter) |
| A typed rule | one `check` plus 2 s (18.8 s today, about 8 s after section 6 #2) |
| A second run with nothing changed | under 0.5 s (findings cached by content, as the language server's are today) |
| `where` / `fix` code | one child process, matches sent in batches, not one round trip each |

The budget test counts work (files parsed, matches sent, cache hits), not seconds, as the no-wall-clock rule requires.

### The scaling ladder

| Rung | Who | What they write | How it runs |
|---|---|---|---|
| 1. One-off | anyone, in seconds | `charmi fix -e 'xs.size() => xs.len()'` | once, with `--diff` first |
| 2. Project rule | a team | a `Rule` in `tools/fmt/rules.charmi`, with examples | in `fmt`, `check`, the editor and CI, so the old form cannot come back |
| 3. On the declaration | a library author | `@deprecated(..., fix: ...)` | a warning and quick fix in every dependent |
| 4. Shared plugin | an organization | a package that exports rules (`[fmt] export`, today) | `plugins = ["dep:house-style"]` |
| 5. Library migrations | a library release | `[migrations] "2.0.0" = ["migrate/v2.charmi"]` | `charmi upgrade` |
| 6. Toolchain and fleet | the language; a platform team | std's and the compiler's own migrations; JSON output | `charmi upgrade --toolchain`; `charmi fix --workspace --json` over many repositories with the remote cache |

**`charmi upgrade [DEP]`** raises the dependency in `charmi.toml` and `charmi.lock`, then applies that package's
migrations for every version in (old, new], in order, typed and verified as above, and shows the diff and what it
skipped.  A user's upgrade across a breaking release is one command and a review.

**The user-facing story for this sprint**: everything the sprint breaks in std (the naming table of section 4, the
error vocabulary, moved modules) is written as std's first migration and applied to `examples/` and `tests/` with
`charmi upgrade --toolchain`.  The sprint's breaking changes ship with the command that repairs them.

**Safety of rules from dependencies**: constant-data rules run no code.  `where` / `fix` code from a dependency runs
in the existing child process; before rung 5 ships, that process is confined (no file system, no network: the wasm
target and the bundled interpreter already exist), and `charmi upgrade` names the packages whose code it will run.

### Using it to drive the sprint

| Sprint task | With this tooling |
|---|---|
| charmc/src layout move | `charmi move` per file from a list: imports fixed by the tool, no import codemod |
| Splitting 45 large files | `charmi move DECL MODULE` from a split plan per file: 8 agent lanes become plan review plus commands |
| std naming table | `.Rename` rules, which then **are** std's first migration |
| Helper dedup, `support/py*` renames | `charmi rename` |
| `.as_slice()` removal (6,361) | a typed rule; per-site rollback replaces the compile loop |
| `defer let` (3,871 candidates) | the statement-sequence rule above |
| Loops, array inference, error lifting, `heap.page()` | the live Python codemods ported to rules with examples; `tools/codemods/` deleted |
| Error-code renumbering | the quoted codes in charmc/src by a `.Literal(.Str)` rule; the 7,690 comment markers and 2,082 file names stay a table-driven script (comments and file names are outside a syntax tool) |
| Decision citations in comments | not this tool: prose needs a reader |

### Migration, risk, cost

Lanes (all in the compiler, so Opus unless stated): typed rewrite and verify-with-rollback; code patterns with holes,
sequences, `Has` / `Bind`; `charmi rename` and `charmi move`; the fixed-point engine with `--diff`, `--check`, the
dirty-tree guard, parallelism and the prefilter; the harness (Sonnet); then, after the sprint's renames have used
it: editor previews and `willRenameFiles`; `@deprecated(fix:)`; `[migrations]` and `charmi upgrade` with the
confined runner; porting the live codemods (Sonnet).  Also `read_rule` (`fmt/plugins.charmi:1177`, 300 lines) is
split as part of the pattern lane.

Risk: the tooling is new and the sprint depends on it.  The fallback is explicit: if `charmi move` is not green
within a day of wave 1, the layout move uses `git mv` and an import script, and each modernization lane may fall back
to its existing Python codemod.  Verify-with-rollback bounds the damage of a wrong rule to "nothing changed there".
Cost: **L** (about 10 lanes), repaid inside the sprint by waves 2 to 4.  Depends on: section 6 #2 for the typed
budget; no seed (the tool runs as HEAD's compiler over the tree).

## 9. History rewrite on `main` and the cut-over

Authorized by the user on 2026-11-22: history is rewritten on a **new branch `main`** that replaces `master` as the
trunk.  `master` is never rewritten and never deleted: it is kept, frozen.  Tags may be deleted, locally and on
origin.  Author and commit dates stay identical, or as close as a squash allows.

### Current state

| Measure | Value |
|---|---|
| Commits on master | 3,689 (768 merges, 2,921 others), 2026-10-28 to 2026-11-22; 1,695 on the first-parent chain, 614 of them merges |
| Foldable first-parent commits | 303: "generated test data ... regenerated" (246 on master), `integ: ...` fixes (49), checklist `tick` commits (22) |
| Seeds in history | `bootstrap/charmc.wasm.gz`, 19 versions, 72.3 MB |
| `docs/decisions.md` | 26 versions over 300 KB, 24.2 MB (31 MB with the small ones) |
| Other large or dead paths | `examples/orm/orm/vendor/sqlite/sqlite3.c` (2.5 MB), `charmi0/` (the deleted Python compiler), `scratch/` |
| Identities | one author; 3 commits carry a personal mail address, 3,686 the GitHub noreply address |
| Trailers | 2,620 commits with `Co-Authored-By` |
| Host details | `/home/user` in 23 files at the tip and in old blobs; `machost`, `devhost`, `armhost`; 1 commit message |
| Refs | 67 tags, 136 remote branches, 333 `wip` refs, 9 seed releases |
| Trunk name in tooling | 333 lines in 47 files of tools, hooks, skills, `ci.sh`, `x`, CLAUDE.md name `master` |
| `git filter-repo` | not installed on the host |

### Tooling: one reproducible script

`tools/history/rewrite.py`, run as `uv run tools/history/rewrite.py --from <master sha> --out DIR`, with
`git-filter-repo` (MIT) pinned in `pyproject.toml`.  It works on a fresh mirror clone, never in a checkout, and is
driven only by rule files in `tools/history/`:

| File | Rules |
|---|---|
| `strip-paths.txt` | paths removed from every commit |
| `rename-paths.txt` | old path to new path, generated from the layout move's list |
| `replace-text.txt` | literal and regex replacements in file contents |
| `replace-message.txt`, `mailmap` | the same for commit messages and identities |
| `squash-rules.py` | which first-parent commits fold into which |
| `expect.txt` | the checks of "Verification" below, as data |

No hand edits: a wrong result is fixed by changing a rule and running again.  The script is deterministic (same
input commit, same rules, same output hashes; run twice and compared in its own test), so it is re-run as master
advances and one last time at the cut-over.  It writes `commit-map.txt` (old sha, new sha, and for a squash every old
sha of the group).

### What is stripped and squashed

**Pass 1, paths.**
- Removed from all history: `bootstrap/charmc.wasm.gz` (72.3 MB); `scratch/`; `**/__pycache__/`; `*~`, `*.orig`,
  `*.rej`; `examples/orm/orm/vendor/sqlite/sqlite3.c`; any blob over 1 MB whose path is not at the tip (an allowlist
  names the exceptions, such as the bigint test data).
- If question 2 is yes: `docs/decisions.md`, `docs/decisions/`, `docs/checklists/` (about 33 MB).
- `charmi0/` is **kept** by default: it is the project's origin, 0.3 MB at its largest file, and removing it would
  empty the first weeks of history.  It is one line in `strip-paths.txt` if the user prefers otherwise.
- Renamed, not removed: every file the layout move relocates is rewritten to its new path in all history
  (`charmc/src/frontend/lexer.charmi` was always `charmc/src/frontend/lexer.charmi`), so `git log` and `git blame` follow a
  file to its beginning without `--follow`.

**Pass 2, text.**  Every `Claude-Session:` trailer line is removed from commit messages (user rule 2026-11-23; no
commit carries one on master from then on; `tools/session_trailer.py:strip_trailer` is the one implementation the
rewrite script calls; `Co-Authored-By` stays).  `/home/user` to `/home/user`; the three host names to `devhost`, `machost`, `armhost`; the
personal mail address to the noreply one (`mailmap`); the same in messages.  The patterns are those of the tip
scrub lane (`pub-scrub`), which lands on master first, so at the tip this pass changes nothing.

**Pass 3, squash**, on the filtered first-parent chain:

| Rule | Effect |
|---|---|
| A lane's `--no-ff` merge | one commit: the merge's tree, the lane's name and summary as the subject, the subjects of its commits as the body |
| "generated test data regenerated" | folded into the commit before it |
| `integ: ...` fix and `tick` commits | folded into the train or lane merge they follow |
| A commit left empty by pass 1 | dropped |
| Everything else (direct commits, seed manifests) | kept one to one |

The result is linear, about 1,400 commits (1,695 minus 303 folded), one per landed lane.

**Dates and identity.**  A commit kept one to one keeps its author date, committer date and author exactly.  A
squashed commit takes the author date of the lane's **last** commit and the committer date of its merge, so dates
never run backwards.  `Co-Authored-By` trailers: question 1.

### Verification (the script fails unless all hold)

1. **Tip tree identical**: `main^{tree}` equals `master^{tree}` at the commit the run started from.  This is exact
   equality of one hash, and holds because the cruft is already deleted on master by then and pass 2 is a no-op at the
   tip.
2. **Every kept commit's tree** equals the filter applied to its original (checked for all, not sampled: it is a hash
   comparison per commit).
3. **Nothing forbidden in any object reachable from `main`**: no path of `strip-paths.txt`; no blob over 1 MB off
   the allowlist; no match of the replace patterns or of the secret patterns in any blob or message.
4. **Dates**: equal for every one-to-one commit; inside the group's range for a squash; committer dates monotonic.
5. **Determinism**: a second run gives the same tip sha.
6. **It builds alone**: a fresh clone holding only `main` runs `./x bootstrap --verify` and the full gate.  This
   needs the stage-0 source archive of section 3 (`boot-3`), since the seed's commit no longer exists under its old
   sha.
7. **Size**: the pack of a fresh clone is under 60 MB (est.: 157 MB of blobs today, minus 72 of seeds and 31 of
   decisions).

### Tags and branches

| Ref | On `main` |
|---|---|
| 56 `charmc-seed-N`, `charmi0-seed-1` | deleted, locally and on origin (retired chain; this supersedes D-3353's "never deleted") |
| 9 `seed-<sha>` tags and their releases | deleted after seed S3 is cut on `main`; seeds are then named by their source tree hash (`seed-t<16 hex>`, the `tree` field the manifest already records), which no rewrite changes |
| `green` | deleted; a branch `green` that master-ci (then main-ci) moves |
| lane and `wip` refs | none survive: the cut-over happens with an empty queue; the 136 branches and 333 `wip` refs are deleted after their tips are recorded in `commit-map.txt`'s companion `refs-archive.txt` |
| `master` | untouched, frozen (below) |

### The cut-over

Preparation, any time before: `trunk-const`, a small lane that replaces the 333 hard-coded `master` lines with one
constant (`tools/x/config.py: TRUNK`, read by the queue runner, master-ci, `./x st`, `rebase`, `land`, `preflight`,
the hooks and the gate scripts), and makes the skills and CLAUDE.md say "the trunk".  The cut-over is then one value.

On the day, with the user present:

1. Freeze: the queue is empty, `charmi-queue.service` and `charmi-master-ci.timer` are stopped, no lane is open.
2. Final run of `rewrite.py` from master's tip; all seven checks pass; `commit-map.txt` and `refs-archive.txt` are saved
   in the archive.
3. Push `main` to `brenfwd/charmi`.  Set it as the default branch there.  Protect `master` against pushes
   (frozen, **not deleted**).
4. Set `TRUNK = "main"`: the train merges onto and pushes `origin/main` (`origin/integ` is recreated from it),
   master-ci runs on `main` and moves `green`, `publish_o2` and the wip-snapshot timer follow, `release.yml` builds
   from `main`.  The systemd units are restarted; the stale `charmi-master-ci.service.bak*` files are removed.
5. The main checkout switches to `main`; `./x worktrees --prune` removes the rest.  Caches keyed by commit sha
   (`~/.cache/charmi-ci/charmc-O2/<sha>`, `irhash`) miss once and refill; tree-keyed caches still hit.
6. Cut seed S3 on `main`; delete the old tags and seed releases; delete the lane and `wip` refs.
7. One empty train (a no-op lane) proves the runner, the gate and main-ci end to end on `main`.

Rollback at any step before 6: set `TRUNK` and the default branch back; nothing on master was touched.

### Going public (decided by the user, 2026-11-22)

Publication is a **new repository that holds only `main`, created and pushed by the user himself**.  The present
repository stays as it is, with the frozen `master`, so no old object (seeds, host paths, decisions) is ever in the
public one.  The agents' part ends at "`main` is ready":

- `main` exists in `brenfwd/charmi`, the seven checks pass, the proving train is green;
- `tools/history/verify-public.sh`, which the user runs on a fresh clone before pushing it anywhere.  It needs no
  network and no credentials, and checks: the clone has exactly one branch and no tags; checks 3, 4 and 7 above over
  every object; no remote, URL, mail address or host name of the private setup in any file or message; the tree
  equals the recorded tip tree; `./x bootstrap --verify` passes with the seed supplied from a local file
  (`$CHARMI_SEED_GZ`).  It prints one PASS or the list of findings.
- a short `docs/publishing.md` checklist for the user: create the repository, push `main`, upload the seed asset
  named in `third_party/deps.toml`, then update the seed URL (the one line that names the repository).

Limits on every agent in this sprint: no repository is created; `gh` is used only on `brenfwd/charmi`; nothing that
could bill beyond the user's plan.  Consequences in this plan: no git LFS (section 3); the pull-request workflows of
`pub-ci` are written but run only when the repository is not `brenfwd/charmi` (a condition on each job) or by manual
dispatch, so they spend no Actions minutes on the private repository; seed releases stay ordinary release assets,
pruned to 90 days, with nothing uploaded anywhere else.

Risk: a history rewrite invalidates every open branch and every sha written in a document or cache; the freeze, the
map file and the rollback bound it.  Squashing by first parent loses the internal commits of a lane; they remain on
`master`.  Cost: **M** (3 lanes: the script and rules, `trunk-const`, the cut-over).  Depends on: `pub-scrub`,
`boot-3`, the layout move's rename list, questions 1 and 2.

## 10. Sprint plan

Rules for the sprint: feature work is frozen from wave 0 to the public cut.  Every codemod is a re-runnable script.
"Quiet train" means the queue is closed, the lane lands alone, and open lanes rebase after it.  Each lane is one agent
of at most 2 hours (4 for an XL lane).  Two ratchet lints go in first (wave 0), so parallel lanes cannot regress each other: counts of
decision citations, phase words, oversized files and functions may only fall.

**What must be sequential**

1. Pending `m-*` lanes land, then seed **S1** (so `charmc/` may use slice coercion and `defer let`).
2. Speed lanes and the refactoring tool (`fx-*`) before the mass edits: every later lane builds and lands faster, and
   waves 2 to 4 are run with the tool.
3. Error-code renumbering, then the layout move, then file splits: each a quiet train, in this order, before any
   per-directory lane.
4. Design documents are written before decision citations are removed and before `docs/decisions.md` leaves.
5. Modernization codemods after the splits; seed **S2** after them (the compiler's own code changed shape).
6. The tip scrub (`pub-scrub`) and the bootstrap source-archive change (`boot-3`) land on master before the final
   history rewrite; the cut-over happens with an empty queue; seed **S3** is the first seed cut on `main`.

### Wave 0: decide, freeze, prepare (half a day)

| Lane | Scope | Tier |
|---|---|---|
| w0-queue | Land or fix the pending train (`m-coerce-slice`, `m-dyn-coerce`, `m-defer-init`, `m-codemods`, `diag-helps*`, `cleanup-sema-split*`) | Opus fixer |
| w0-seed | Seed S1 on the green result | Sonnet |
| w0-ratchet | Preflight ratchet lints: citations, phase words, file and function size, `CHARMI_*` names | Sonnet |
| w0-codes-table | The code mapping table and registry design (section 2), for the user's review | Opus |
| w0-naming-table | The std naming table (section 4), for the user's review | Opus |

### Wave 1: speed and the refactoring tool (parallel)

| Lane | Scope | Tier |
|---|---|---|
| sp-codegen | Parallel `-O0` code generation by default (#1) | Opus |
| sp-checkers | Per-function checkers on worker threads (#2) | Opus |
| sp-goldens | Delete digest goldens, keep about 40 readable ones, drop their regen step (#3) | Sonnet |
| sp-probe | Conflict probe at `queue add`; affected smoke before queueing (#4, #6) | Sonnet |
| sp-evict | Red-train bisect and lane eviction (#5), if question 5 is yes | Sonnet |
| sp-gate | Variant and cache sampling in the gate; bootstrap stage only when the compiler changed (#7, #11) | Sonnet |
| sp-affected | Corpus selection by import closure in spot checks (#8) | Sonnet |
| fx-typed | `charmi fix`: typed matching and rewriting, verify with per-site rollback (section 8) | Opus |
| fx-pattern | Code patterns with holes, statement sequences, `Has` / `HasParent` / `Bind`, bound nodes in rewrites | Opus |
| fx-rename | `charmi rename` and `charmi move` (symbol, module, file) over the reference index | Opus |
| fx-engine | Fixed-point application, `--diff` / `--check`, dirty-tree guard, parallel run, prefilter, budget test | Opus |
| fx-harness | `examples:` in rules, `expect_rewrite`, fixtures, the run-twice check | Sonnet |
| trunk-const | The trunk's name as one constant in tools, hooks, skills and docs (section 9) | Sonnet |

### Wave 2: the three renames (quiet trains, in order)

| Lane | Scope | Tier |
|---|---|---|
| r-codes | Renumber by the table: registry, sources, markers, file names, docs, editors | Sonnet + Opus review |
| r-layout | `charmc/src` into `frontend/ sema/ checkers/ middle/ backend/ build/ tools/` with `charmi move` (fallback: `git mv` and an import script); `tests/` and `tools/` layout; the move list is kept for section 9's path renames | Sonnet + Opus review |
| r-split-1..4 | Split plans for the 45 files over 2,000 lines, applied with `charmi move DECL MODULE`; parallel after `r-layout` (8 lanes of hand moves if `fx-rename` is late) | Sonnet |
| r-docs-split | `docs/spec/`, `docs/internals/`, `docs/std/` as files per chapter, stage and module | Sonnet |

### Wave 3: parallel cleanup (about 30 lanes, disjoint by directory)

| Lanes | Scope | Tier |
|---|---|---|
| design-1..6 | `docs/design/<topic>.md` from the decisions, 4 topics each | Sonnet, Opus review |
| hygiene-1..8 | Per directory of charmc/src and std: decision citations, phase and slice words, `charmi0`, `TEMP(...)`, "the user" | Sonnet |
| hygiene-diag | The 884 diagnostic strings and their pinned tests | Sonnet, Opus review |
| hygiene-tests, hygiene-docs | Citations and phase names in tests, tools, editors, examples; internals and spec headings | Sonnet |
| explain-cmd | `charmi explain`, the registry record, the example-checking test | Opus |
| explain-1..4 | 195 explanations by letter group | Sonnet |
| codes-split-1..2 | Split `T001` and the other catch-alls | Opus |
| std-api-1..4 | The naming table as `.Rename` rules, by module group; error vocabulary; allocator position; the rules are kept as std's first migration | Sonnet, Opus review |
| std-errors | Finish the w22 error-context items 4 to 7 | Opus |
| dedup | One FNV, hex, path-join, escape, JSON writer; `toml` once; `support/py*` renamed | Sonnet |
| longfn-1..4 | The sema functions over 300 lines (`call_in`, `coerce`, `method_call_on`, `finish_closure`, `reflect_in`) | Opus |
| longfn-tables | `node_tree`, `node_eq`, `expr_fields`, `walk_expr` generated by reflection | Opus |
| cli-knobs | Debug flags under `charmi debug`; test-only variables behind one gate; `charmi` vs `charmc` naming; the `D012` caret | Opus |
| tests-runner | `run_tests.py` as a package; small test directories merged; `test_phase*` renamed | Sonnet |
| tools-merge | `tools/coord` + `tools/xcli` into `tools/x/`; unreferenced tools deleted | Sonnet |
| boot-1..3 | Chain remnants and renames; `./x bootstrap`; stage-0 source archive and no history checks | Sonnet, Sonnet, Opus |
| boot-train-seed | Train-built candidate seeds and auto-pin; seeds named by source tree hash | Sonnet |
| fx-lsp | Quick fixes with preview for every rewrite, apply in file / workspace, `willRenameFiles` | Opus |
| fx-deprecated | `@deprecated(..., fix:)` with warning, quick fix and `charmi fix` | Opus |
| fx-migrations | `[migrations]`, `charmi upgrade`, the confined runner for dependency code | Opus |
| fx-port | The live Python codemods as rules with examples | Sonnet |
| hist-script | `tools/history/rewrite.py`, its rule files and its seven checks, run against master nightly from here on | Sonnet, Opus review |

### Wave 4: modernize charmc (rules applied with `charmi fix`, re-run on base, landed last)

| Lane | Scope | Tier |
|---|---|---|
| mod-slices | Remove `.as_slice()` where the coercion applies: one typed rule, by directory (2 lanes) | Sonnet |
| mod-defer | `let` + `defer x.deinit()` pairs to `defer let`: the statement-sequence rule | Sonnet |
| mod-loops | `for` over containers, ranges, counter loops (codemod, then a manual pass per directory) | Sonnet, Opus for the manual pass in sema |
| mod-small | Array inference, inferable arguments, `say` merging, error lifting, `heap.page()` | Sonnet |
| mod-seed | Seed S2; delete `tools/codemods/`; `charmi upgrade --toolchain` over `examples/` and `tests/` as the proof of the user story | Sonnet |

### Wave 5: ready for publication, and the cut-over to `main`

| Lane | Scope | Tier |
|---|---|---|
| pub-docs | README, CONTRIBUTING, SECURITY, CHANGELOG, roadmap; working papers and checklists to the archive | Sonnet |
| pub-ci | GitHub Actions workflows for the public repository (preflight and an affected tier on pull requests), inert in `brenfwd/charmi` | Sonnet |
| pub-scrub | Host paths, names, stray files; history secret scan; the Minecraft data check | Sonnet |
| pub-review | An adversarial read of the whole tree as a first-time visitor; every finding becomes a lane | Opus |
| pub-cut | Decision registry and tooling deleted; then the cut-over of section 9: final rewrite, checks, push `main`, default branch, `TRUNK`, seed S3, tags and old refs deleted, `master` frozen, one proving train; ends at "`main` ready" plus `verify-public.sh` and `docs/publishing.md` for the user | Sonnet, the user present |

Size: about 82 lanes (12 added for sections 8 and 9, about 6 saved in waves 2 and 4).  With 8 to 10 lanes in flight
and the wave 1 gains, an optimistic 4 days; the risk case is 7 to 8 days, driven by wave 2's quiet trains, by fixer
rounds in wave 3, and by the refactoring tool being late (each use of it has a named fallback).

## 11. Questions for the user

1. **Shape of the rewritten history.**  One commit per landed lane (about 1,400, linear), with `Co-Authored-By`
   trailers removed and `charmi0/` kept?  **Recommended: yes** to all three.  Alternatives: one commit per train
   (about 120, coarser dates) or no squash (3,689 commits, only stripped).
2. **Decision archive.**  Remove `docs/decisions.md` and `docs/checklists/` from the tree and from `main`'s
   history once `docs/design/` is written and reviewed (they stay on `master`)?  **Recommended: yes**; it is 33 MB of
   history and the largest source of internal vocabulary.
3. **Code format.**  Letter + 4 digits with documented blocks and a stable name per code (`T0201`,
   `type-mismatch`), no `W` letter, `D` split into `F`, `K`, `X`?  **Recommended: yes**; the alternative is a single
   `E####` space in thousands blocks, which loses the mnemonic letter that 2,082 test file names use.
4. **Seed storage.**  Keep the seed as a sha256-pinned release asset, built by every landed train, named by its
   source tree hash, with a seed inside each tagged release's source tarball?  **Recommended: yes.**  Plain git
   costs 4.3 MB per refresh; LFS costs clone bandwidth quota.
5. **Train policy.**  May a red train move the failing lane to the next train (with its fixer) instead of holding
   every lane, may the gate sample variants while master-ci runs them all, and must a lane run the affected smoke
   before queueing?  **Recommended: yes to all three.**  The first changes the 2026-11-15 rule "nothing is bounced".

Already decided by the user: publication is a new repository with only `main`, which the user creates and pushes
(section 9).  Decided here without a question, to be changed if the user prefers otherwise: the refactoring command is
`charmi fix`; `./x`, `AGENTS.md` and the generalized skills stay in the public tree while the host-specific parts
(queue runner units, coordinator skill, health and snapshot tools) move to the archive repository; the corpus
runner's port to Charmi waits until after the sprint.

Planning proceeds on the recommendations.  Wave 2 does not start without the answer to 3, sp-evict without 5, and
the cut-over without 1 and 2.
