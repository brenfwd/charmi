# charmc2 roadmap: the single index

Read `PLAN.md` first (design), then this file (what is left and in what order).  Per-area contracts are the `TODO.md`
files named below; this file only orders them.  State was read from `origin/rewrite` tip `199d951f30` (2026-12-14);
`./x next test` there is about 962 tests (a count given by the design owner; a local run of this lane, taken while other jobs ran, showed 837 `ok` before it was stopped and one failure, `driver.build.backend_test` "examples/01_hello.charmi agrees on both back ends", not investigated: re-run it alone first).  Re-read `git log --oneline origin/rewrite` before trusting a sha.

## Try this (each command run on `rewrite`, 2026-12-14)

```
export CHARMC=~/source/cp-next/build/bin/charmc CHARMI_LLVM_LIBC_CACHE=$HOME/.cache/charmc/llvm-libc
C=build/next/charmc
./x next build                                       # embeds ../std (no CHARMI_STDLIB needed to run it); ok (/..../build/next/charmc), stage 0
./x run -- $C run P.charmi                           # P = std-free `pub fn main() i32 { return 7 }`: exit status 7
./x run -- $C run examples/01_hello.charmi           # Hello, Charmi!  (native, -O0)
./x run -- $C run --backend llvm -O2 examples/01_hello.charmi   # Hello, Charmi!
./x run -- $C run --release examples/01_hello.charmi            # Hello, Charmi!  (LLVM -O2)
./x run -- $C build examples/01_hello.charmi -o /tmp/hello      # cold ~0.7 s; again (warm) ~0.35 s
./x run -- $C build --explain-cache examples/01_hello.charmi -o /tmp/hello   # warm: `cache: build examples/01_hello.charmi: hit`; empty XDG_CACHE_HOME: `miss: new: nothing was stored for it before`
./x run -- $C build --verify-cache examples/01_hello.charmi -o /tmp/hello    # recomputes, no output, exit 0
./x run -- $C build --no-cache examples/01_hello.charmi -o /tmp/hello        # reads and writes no entry
./x run -- $C build -g examples/01_hello.charmi -o /tmp/hellog
./x run -- gdb -batch -ex 'break run_on_main_stack' -ex run -ex bt /tmp/hellog   # frames with file:line (/charmi-runtime/start.charmi:250)
./x run -- lldb -b -o 'b main' -o run -o bt /tmp/hellog                          # frames main, do_start, _start
./x run -- $C test T.charmi                          # T = `test "adds" { testing.expect_eq(i32, 2 + 2, 4)? }`: `test result: 1 passed; 0 failed; 0 skipped`
./x run -- $C check examples/01_hello.charmi         # no output, exit 0
./x next check | lint | test                         # lint: `OK`; check: whole-package test build; test: all `test` blocks
./x next fmt; ./x preflight; python3 tools/doc_drift.py
(cd charmc2 && CHARMC_SURVEY=1 ../x run -- ../build/next/charmc check src/main.charmi)   # ~10 min; last stderr lines `survey: ROOTS roots, CLEAN clean, N reasons`
```

Notes: without `CHARMI_LLVM_LIBC_CACHE`, a private `XDG_CACHE_HOME` hides the LLVM-libc and every build says
`no LLVM-libc for x86-64: set $CHARMI_LLVM_LIBC`; `import std..` needs no environment: the binary carries `std/` (`driver/build/stdlib.charmi`; `--stdlib DIR`, else `$CHARMI_STDLIB`, else the embedded copy; a diagnostic names it `/charmi-std/..`).  `perf stat`
is installed but its events are unsupported here (no result).  `-g` is for the native back end.

### Does not work yet

- No stage-1 binary: `charmc2 build src/main.charmi` stops in sema (`./x next selfhost`: `analysis.linearity.report`
  "not implemented: a declaration where a value is expected"; a method with `self` plus an interface-bounded comptime
  parameter gives "sema.queries.stable: a saved text form that does not read").
- Survey (command in "Self-host commands"): about 34 reasons remain: module-level `comptime` blocks, struct-valued consts, string
  patterns, `@from` lifts (`sema/errset/TODO.md`), embedded files / `assert_free`, views built from a value.
- `charmc test`: `TempDir` fixtures do not work (`sema/entry/TODO.md`); the `src/base` files do not pass in full yet.
- Every other area's gaps are in its `charmc2/src/DIR/TODO.md`.

## How to resume cold

Setup (once per machine):

```
export CHARMC=~/source/cp-next/build/bin/charmc     # the installed compiler: bootstrap and oracle (a black box)
git fetch origin && git worktree add -b rw-X ../rw-X origin/rewrite && cd ../rw-X && touch .clean-room
```

Build and check (everything through `./x`; never run a compiler by hand):

| Need | Command |
|---|---|
| whole-package test build, runs nothing (~10 s cold); before every commit | `./x next check` |
| build charmc2 with the installed compiler (stage 0) -> `build/next/charmc` | `./x next build` |
| a lane's tests: the test modules whose imports reach a changed file (default base `rewrite@origin`; prints each with its import chain; `--dry-run` only prints) | `./x next test --affected [REV]` |
| the `test` blocks of some directories, or all (whole package, uncached) | `./x next test [DIR...]` |
| corpus with charmc2 | `./x next corpus [-k PATTERN]` |
| land lane bookmarks on `rewrite` in one merge and one gate run (culprits found by halving, the rest land; verdict in `build/next/land-verdict.json`); from an empty landing workspace, in a gate slot | `~/w19/gate-slot ./x next land BOOKMARK... [--dry-run] [--workspace DIR]` |
| dependency table, clean room, workaround rows, patterns | `./x next lint` |
| formatting, preflight, doc drift | `./x next fmt`, `./x preflight`, `python3 tools/doc_drift.py` (prints nothing) |
| self-survey: roots charmc2 cannot check in its own sources (~10 min) | "Self-host commands" below |
| stages 1-3 and the byte compare of stage 2 and 3 | `./x next selfhost [--backend native\|llvm]` |
| the self-built binary as a user runs it: copied outside the repo, `--version`, `run`, `build -o`, `check`, `test` of a file and of a two-module package, no `CHARMI_STDLIB`/`CHARMC` (the land stage `smoke`, after `selfbuild`) | `./x next smoke` |
| the landing gate (every stage below, one summary line, logs in `build/gate/`) | `./x next gate [--push]` |

The lane process:

1. One worktree and branch per lane (`rw-X`), from `origin/rewrite`; commit as you go, each message ending exactly
   `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`; push only your branch: `git push origin HEAD:rw-X`.
2. Landing: lanes branch from the current `origin/rewrite` tip and land only through `./x next gate --push`, run on the
   tip merged with `origin/rewrite`.  The gate runs `./x next check`; then in parallel `./x next lint`, `./x next fmt`,
   `./x preflight`, `python3 tools/doc_drift.py` and the uncached `CHARMI_NO_CACHE=1 ./x next test` (a cached pass proves
   nothing); then WARM (the cached whole-package test, `./x next build`, `examples/01_hello.charmi` cold, warm and
   `--verify-cache` in a private `XDG_CACHE_HOME`); then `./x next selfhost`.  It writes the line
   `Gate: CHECK=0 FMT=0 DRIFT=0 LINT=0 PRE=0 TEST=0 (N passed, F failed, S skipped) WARM=0 SELFHOST=0` to
   `build/gate/last`.  `--push` pushes `HEAD:rewrite` (fast-forward only) only when every stage is 0, HEAD's tree is
   unchanged since the gate started, `origin/rewrite` is an ancestor of HEAD, and the HEAD commit message contains
   that exact line (commit with it, then gate again only if the tree changes).  Never push `rewrite` by hand.
3. A sweep (a dedup, a rename, a lint's fixes) touches only directories no running lane owns.
4. Never wait in the foreground: start long runs in the background and end the turn.

Standing rules (full text: `handoff/COMMON.md` in branch `coord-handoff`, never merged into `rewrite`; `CLAUDE.md`):

- Clean room: never open, search, list or count the old compiler directory's sources and tests, or the internals docs (the list is in `.clean-room`);
  give every `./x find|grep|uses|map|sym` explicit paths.  The installed compiler is observed as a black box only.
- `./x` for everything that compiles or runs Charmi (8 GB cap).  No ratchets, baselines, allowlists or "new code
  only" modes: a new lint lands with zero findings.  Every bad pattern becomes a lint (`lint/TODO.md` row).
- Every design names its precedent; a workaround is `// TODO(workaround/<id>)` + a `WORKAROUNDS.md` row + a refused
  probe in `charmc2/tests/workarounds/`.  Use std before writing a helper.  Bugs are fixed on discovery with a test.
- New end-to-end tests go to a per-feature `driver/build/*_test.charmi` file (or `tests/run`), never to
  `build_test.charmi` or `compile_test.charmi`, which test only the API of `build.charmi` and `compile.charmi`
  (`api-test-name`, `tests/patterns.py`).  Helpers they share are in `build_kit_test.charmi` and `compile_kit_test.charmi`.
- No `Claude-Session:` trailer.  Terse reports.  Python through `uv`.
- P0202: a fiber stack is 2 MiB; deep recursion in safe code is refused, so walk with work lists, `@recursive`
  with a bound, or `job.grow_stack`.
- `std/` and `charmc2/` must compile with the installed compiler (the oracle); a feature it lacks is reported and
  marked as a workaround, not silently avoided.

## Self-host commands

`./x next selfhost` runs stage 0 (`build/next/charmc`, from `./x next build`), then stage 1 (stage 0 builds
`charmc2/src/main.charmi`), stage 2 (stage 1 builds it) and stage 3 (stage 2 builds it), each in `charmc2/` with
`CHARMI_STDLIB=$PWD/../std`, under `./x q -t`, with `--link-arg=--threads=1` for a deterministic link.  Binaries and
logs are in `build/selfhost/`.  It prints size, seconds and sha256 per stage and exits 0 only when stage 2 and stage 3 are
byte-identical.

The self-survey (about 10 minutes) lists the roots charmc2 cannot check in its own sources:

```
./x next build && (cd charmc2 && CHARMI_STDLIB=$PWD/../std CHARMC_SURVEY=1 ../x run -- ../build/next/charmc check src/main.charmi)
```

Last stderr lines: `survey: ROOTS roots, CLEAN clean, N reasons`, then one line per reason
(`COUNT x <stop kind> <reason>: first <root>`).  Always build first (a stale binary measures an older tip) and always set
`CHARMI_STDLIB` (without it every `import std..` is N0201 and about 4,800 roots vanish).  A root counts once, under the
first stop it meets, so counts are weights, not distinct bugs.  The survey is deterministic for a given binary and std.

Open survey groups (owner directory): module-level `comptime` blocks that make items (`sema/decl`); struct-valued
associated consts (`sema/consteval`); `default_of` for a default the declaration does not have (`sema/wire/const_value`);
computed `@compile_error` messages (`sema/body`); string patterns (`sema/pattern`); calls through the bound of a type
parameter (`sema/generic`); compile-time-only built-in types such as `Range(..)`; `@embed_file` and `assert_free`;
views built from a value; `@from` lifts (`sema/errset/TODO.md`).  Reflection members of `type` (`Id.signed`, `K.send`)
are owned by `sema/body/reflect*`.

`charmc test FILE|DIR` builds one test executable and runs each test in its own process (verdict on fd 3, 120 s
timeout); `TempDir` fixtures do not work yet (`sema/entry/TODO.md`).

## Lanes

Lanes branch from the current `origin/rewrite` tip and land only through `./x next gate --push`.  One row per active
lane (branch is `rw-<lane>`):

| Lane | Scope |
|---|---|
| tooling | the gate, selfhost and corpus commands; this roadmap |
| spec64-narrow | spec 6.4 narrowing |
| one-owner | semantic clone check over normalized AST bodies (`tools/charmi_ast.py`, `charmc dump-syntax`); fix every duplicate predicate that disagrees (`takes_code.is_code` vs `signature.is_code_type` first); zero findings |
| no-catch-all | lint against `_ =>` and `else =>` on enums declared in `charmc2/src`; explicit arms instead |
| attrs-total | a test enumerates every attribute the parser accepts and asserts a lowering or a diagnostic for each; the same for `ctx.unimplemented` sites against the "Deliberate stubs" rows |
| id-types | separate types for session-local ids (`DeclId`, `TypeId`, `ValueId`, `InstanceId`, `Sym`) and persistent keys, so hashing a session id into a saved key does not compile; retires the session-local-hash lint |
| one-formatter | the gate runs charmc2's formatter only (`fmt.corpus_test`, `./x next fmt` through `build/next/charmc`); the disagreement case becomes a fixture |

Order of the plan after these lanes (each lane lands with zero findings, no allowlists or markers, a row in `lint/TODO.md`):

- Rule checks from the implicit-rules survey: diag codes total (enum, explain text, reject test and an emit
  site, all directions); the cache never stores failures (a test drives every stop and result kind through cache put);
  query round trip (encode, decode, re-encode equal, fixed-seed fuzz over the registry); module `Exports:` header equals
  the pub items both ways; every pub item has a `///` line; stub rows both ways (a row with no call site fails);
  no module-scope `var` outside base/jobs; deterministic output (no hash-map-order iteration in diag, cir text, driver
  and cache encoders; corpus twice, byte diff); CLI flags documented (flag table against docs, `--explain-cache` and
  `--verify-cache` cover every entry kind); function length 60 (brace-matched; generated tables exempt by file kind);
  `ctx.check()` in loops over program-sized collections (exempt only by syntax: fixed-size array or range literal
  bound).  Later: surface imports (needs `pub(dir)` or a machine-readable Surface list); `errdefer` after alloc.
- Next: stack depth and the corpus tail.  Nesting: deep checker paths on work lists or `job.grow_stack`, budgets
  restored, NESTING tuning deleted, deep-input tests.  `run/` remainder: ICE (rc=70) stubs, N0004, N0001, B0101,
  web/orm/wire chains; sec-audit ICEs (LLVM operand in memory, borrow place path, comptime calls through computed values).
- After that: false accepts and quality bugs.  The 146 `reject/` false accepts (real diagnostics bugs only: wrong code or
  line); the remaining cloud-review bugs and open-bugs items; sec-audit pass 2 over the unaudited list.
- Then: stage 1-3 fixed point on both back ends, stage-1 test parity, goldens, cutover (area 3).

Sema conflict policy (57% of commits touch `sema/body` or `sema/ctx`; `Cx` has 118 pub methods):

- At most one active lane edits `charmc2/src/sema/body` or `sema/ctx` at a time; the others work outside sema.
- New end-to-end tests go to a per-feature test file or `tests/run`, not `driver/build/build_test.charmi` or
  `compile_test.charmi` (32 and 19 test blocks today; a lint that requires their names to start with the function
  they test waits for moving the rest out).
- First sema lane: split `Cx` into narrow capability types (diagnostics, expectations, regions and frames, sources),
  passed explicitly (precedent: rustc `FnCtxt` against `InferCtxt` and `DiagCtxt`), before the corpus tail.
- After the cutover: comptime evaluation and macro expansion become queries with clear boundaries (like
  `sema/queries/expansion`); `sema/body` asks for results instead of running them inline.

Not mechanical, so not lints: precedent citations, no-history comments, diagnostics-versus-`Err`, clean room (transcript
audit only).

## Order of the whole plan

```
A  self-host: stage 1 -> test sweep -> stage 2 == stage 3 -> oracle/golden compare   (area 1)
   needs: area 7 (sema gaps), area 5 (the `test` command)
B  features that do not block A, in any order:  cache lane 3 (2), DWARF (4), cross/shards (5), tools (6)
C  cutover (area 3): rename charmc2 -> compiler, retire charmc/, one `charmi` binary
   needs: A complete; milestone 8 of PLAN.md (full CI passes with the new compiler alone)
D  workaround and stub removal (7) runs throughout; the last rows go when the installed compiler is retired
```

## 1. Self-host and stage-1 cutover

Order: (1) stage-1 build: `charmc2 build src/main.charmi -o /tmp/stage1` (stage 0 = `build/next/charmc`);
(2) the stage-1 binary's `test` sweep over `charmc2/src` (needs area 5's `test` command); (3) stage 2: stage 1
builds charmc2 again; stage 2 equals stage 3 byte for byte (the fixed point), with either back end building the
other (PLAN.md milestone 8); (4) oracle and golden comparisons: the corpus (`./x next corpus`) against the
installed compiler's verdicts, `./x golden` hashes, `differences.tsv` for deliberate changes; (5) only then
retire `charmc/` (area 3).

Dependencies: area 7 (every stop in the self-survey is a stage-1 stop), the LLVM and native back ends agreeing.

Precedent: rustc's stage0/1/2 bootstrap and its stage-2 == stage-3 compare (`x.py --stage`, the `-Zbuild-std`
reproducibility tests); Go's `bootstrap.bash` then `go tool dist` three-stage compare; Zig's stage3 == stage4 check.

Verify: stage 1 builds; `stage1 test` passes everything `./x next test` passes; `cmp stage2 stage3`; the corpus
counts do not fall.

State: the self-survey on 5b298192a0 was 13,524 roots, 13,390 clean, 34 reasons.  Stage 1 does not build yet; the
first stop is whatever `./x next selfhost` prints for stage 1.

First step: `./x next build`, then `./x next selfhost`; record the first stop with a one-line repro under "Sema gaps"
in area 7, fix it in its owning directory, repeat.

## 2. Cache lane 3

Contract: `driver/cache/TODO.md` (section "Lane 3"), `PLAN-LANE1.md` (byte forms, all done), spec 8.7.
Order: (a) function and code entries wired in `driver/build` (key = `cir.fingerprint` + used summaries + settings;
code key adds tables, target, back end, options); (b) `--explain-cache` (`TableKey.explain` and `Observed` exist);
(c) `charmc cache` (dir, stats, clean); (d) memoize the compiler identity by the executable's stat (today
`caching.charmi` hashes the executable per command); (e) shard and build entries, test verdicts (with area 5);
(f) remote store (local file store, then HTTP; verify each entry against its hash); (g) edit-suite budgets on the
compiler's own sources (no edit < 0.2 s; comment edit re-analyzes nothing; one-body edit < 1 s).

Precedent: rustc's incremental compilation (query dep-graph, red-green marking, `-Zincremental-verify-ich`, which
is our `--verify-cache`); salsa's durability and backdating; Cranelift's `cranelift-codegen` incremental cache keyed
by function content; Go's `GOCACHE` action IDs (content-hashed, relocatable); Bazel/sccache for the remote store
(entry verified by hash).  Granularity is chosen by measurement: an entry kind stays only if a hit beats recompute.

Verify: `./x next test charmc2/src/driver/cache charmc2/src/driver/build` (caching tests use the cache whatever
`CHARMI_NO_CACHE` says since `4014f151d8`); the corpus cold vs warm identical; the cache directory copied to another
path and checkout hits; corruption (truncated, bit-flipped, wrong key) ignored and replaced; `--verify-cache` on the
corpus once in CI.

State: lane 1 (byte forms) and lane 2 (query table, `--verify-cache`, `--no-cache`, executable hash in blocks)
landed (`a6482f0245`, `9e1faabae9`, `3d3448b604`, `4014f151d8` on `rewrite`).  Lane 3 not started: no producer or
consumer of `Function`, `Code`, `Shard`, `Build`, `TestVerdict` in `driver/build`.

First step: wire `function.encode`/`decode` around the analyses in `driver/build/analyze.charmi`, with a
cold/warm equality test; then `Code`.

## 3. Rename and retire: `charmc2/` -> `compiler/`, `charmc/` gone, one `charmi` binary

Decided: no alias, no compatibility (project rule: no backward compatibility before 1.0).  The binary is `charmi`
(`cli/TODO.md`: today `charmc` and `charmi` are one program selected by name; after the cutover only `charmi`).

Cutover ORDER (each step lands alone and leaves the trunk green):
1. Area 1 complete (stage 2 == stage 3, corpus and goldens agree), and milestone 8 of PLAN.md.
2. Installed compiler replaced by stage 3 (the seed/bootstrap chain then builds `compiler/` from itself; the
   workaround rows and probes are deleted together, area 7).
3. Rename `charmc2/` to `compiler/` in one commit: `charmc2/charmi.toml`, `tests/layers.tsv`, `./x next` commands
   (rename to `./x build|check|test`), `tools/`, `ci.sh`, docs.  Clean-room rules end here.
4. Delete `charmc/` (and the old goldens/tests it alone used) in the next commit; move `charmc/explain` texts only
   if not already in `compiler/explain`.
5. Rename the binary to `charmi` everywhere (docs, install, `tools/`); no `charmc` alias or wrapper.
6. Changelog entry with an inline one-off `charmi code fix --rule - <<'EOF' ... EOF` for each downstream app
   (each application) covering any user-visible rename; nothing checked in.

Precedent: rustc and Go moved from C/bootstrap implementations by freezing the old one as the seed, never aliasing;
Zig deleted its C++ stage1 only after stage3 == stage4.  Verify: `git grep -n charmc2` and `charmc/` references are
empty; `./ci.sh` green; the trunk-name test under `tests/unit/`.

State: not started (needs area 1).  First step: list every textual reference to `charmc2` and `charmc/` outside those
trees (`./x grep` with explicit paths: `tools`, `docs`, `tests`, `ci.sh`) into a checklist.

## 4. DWARF 5: line tables, CFI, `-g` on native and LLVM

Contract: `backend/dwarf/TODO.md` (line tables, call frame information, functions, variables, types, paths with
`--debug-prefix-map`, zero cost when off).  Order: `.eh_frame` and line table, compile unit and subprograms
(in progress), then variables and locations, then types; `-g` flag in `driver/build` for both back ends (done on
the LLVM path: DI metadata records written by `backend/llvm/bc/metadata`); unwinding across mixed native and LLVM objects.

State: **in progress** (agent `rw-dwarf`): `origin/rw-dwarf` `ead31256af` ("`.eh_frame`, line table, compile unit and
subprogram entries, path anchoring and mapping"), 1 commit ahead of `rewrite`.  Do not start overlapping work; take
variables/types after it lands.

Precedent: Cranelift `cranelift-codegen::isa::unwind` and `gimli` write (frame table, line program); Zig's
self-hosted LLVM back end (`Builder.zig` writes the metadata records) for the LLVM path; Go `cmd/internal/dwarf`; DWARF 5 spec section 6.2 (line program), 6.4 (CFI).
Verify: the vendored LLVM DWARF verifier accepts fixture objects; the scripted-debugger acceptance in the contract;
the unwinding test over a deep call chain.  First step (after rw-dwarf): `-g` parsed in `driver/build/settings`.

## 5. `test` and package commands, `--target` and cross builds, parallel LLVM shards

- `test` (`driver/test/TODO.md`): `charmi test FILE|DIR` builds the test executable (`sema/entry` gives the test
  table), runs it and prints the text format with failures, skips, leaks and the summary; it takes the build flags.
  Next: JSON events; then `--affected` and verdict caching (area 2e); then doc tests, `bench`, `fuzz`; then
  `charmc corpus`.  Precedent: rustc libtest
  harness; Go `go test` result caching (keyed by inputs); Zig `zig test`.  Verify: `tests/test` suite with the new
  binary; the std tests under both back ends.
- Packages (`driver/pkg/TODO.md`): fetch, lock, verify, vendor.  Not started.  Precedent: Cargo lock + content
  hashes; Go modules `go.sum`.  Verify: local-git suites, tamper/moved-tag/offline failures.
- Targets (`driver/build/TODO.md` "LLVM back end in the driver"): both back ends are x86-64 Linux; `--target`,
  `--cpu`, `--target-features`, `--emit-llvm` and cross links are not parsed.  Precedent: Zig `zig cc -target`;
  `CHARMI_LINKER` options in the contract.  Verify: cross-build the corpus's portable subset per target.
- Shards: one shard per program today; wire stable-hash shards, `available_externally` imports
  (`Shard.push_import`) and parallel LLVM jobs.  Precedent: rustc codegen units (CGUs) with ThinLTO; Cranelift
  parallel function compile.  Blocked by workaround `llvm-lower-keeps-args` for the analyses/lowering split.

State: `--release/--profile/-O/--backend` landed (`aa416f8835`); back ends agree on `01_hello` at -O0/-O2.

## 6. `charmi code` (fix, doc, fmt) and the language server

Contracts: `code/TODO.md` (one verb table, CLI/MCP/daemon front ends, write verbs as transactions with `undo`),
`lsp/TODO.md` (adapter over `api/`; no analysis of its own), `doc/TODO.md`, `api/TODO.md` (the queries both use),
`lint/TODO.md` (rules with fixes).  Order: `api/` queries -> `fmt` and `lint` (the fix engine) -> `code` verbs
(`fix` first: downstream migrations in area 3 depend on it) -> `doc` -> daemon -> `lsp` (native, then WebAssembly).
Precedent: rust-analyzer (one analysis database, LSP as a thin adapter), `rustfix`/`cargo fix`, Go `gopls`,
Swift SourceKit-LSP; rustdoc for doc tests.
Verify: the matrix test (every read verb in process, via daemon, via MCP gives identical records); the language-server
suites; latency budgets in the contracts.  State: these directories hold only `TODO.md` (nothing implemented, except
that `lint` rules exist in the interim as `charmc2/tests/*.py`).  First step: `api/` first query (`find`) over a
session, then `code fix` applying one lint's edits as a transaction.

## 7. Workarounds, stubs and remaining sema gaps

- Workarounds: `WORKAROUNDS.md` has 19 rows (each a limit of the installed compiler, a marker, a probe).  They go
  when the installed compiler is replaced (area 3 step 2): delete rows, markers and probes together; before that, a
  row whose probe starts compiling is removed at once (`./x next lint` says so).  `llvm-lower-keeps-args` and the
  `@noescape` rows are the ones that shape live APIs.
- Stubs: every `ctx.unimplemented("what")` needs a "Deliberate stubs" row in a `TODO.md` of its directory or an ancestor
  (`unimplemented-stub`, first version in `charmc2/tests/patterns.py`, a `lint/TODO.md` row for the real rule).
  Rows live in `sema/*/TODO.md`, `backend/abi/TODO.md`, `interp/TODO.md`, `driver/build/TODO.md` (e.g. "a function
  value in a frozen object", "the native back end for a generic instance").  Goal: zero rows; each removal deletes
  the row in the same commit.
- Sema gaps found by the survey and stage 1 (each a stage-1 stop; reproduce small, fix in the owner directory):
  `@from` lifts (T0001 `?` of `AllocError` into `Stop`; owner `sema/errset`); closure lowering; interp vector op on
  `?u32`; the macro API (`sema/macro/TODO.md`); `TempDir` fixtures (`std.fs.TempDir` in `driver/build/build_test.charmi`
  tests); embedded files / `assert_free` (`@embed_file` through the session); struct-valued associated consts;
  L0106 in a template bounded by a type-function interface.  For the vector-op, closure-lowering and `TempDir`
  items no repro is recorded in the tree: the first step is to write one (a fixture under the owner directory).
- Precedent: rustc's `-Zunstable`-free self-compile discipline (the compiler must pass its own checks); Zig's
  stage2 "TODO"-free self-hosting milestone.
Verify: `./x next lint` (workaround and stub verdicts), the self-survey's reason count falls to 0.

## After the cutover (areas 8 to 10; each starts only when area 3 is done)

### 8. Error-tolerant analysis (before the language server goes wide)

Item isolation already exists: signatures and bodies are separate queries (`sema/query`, rust-analyzer's split), so
an error in one body does not stop another item.  Constraint-based blame (SHErrLoc and similar) is skipped for now.

Order, with sizes:
1. Resilient LL parsing (moderate, items 1-4 together about 4-6 h): recovery sets from follow sets, and
   indentation-guided brace recovery; the tree stays complete and every byte is in some node.  Precedent: matklad
   "Resilient LL Parsing Tutorial"; tree-sitter's cost-based recovery; rust-analyzer's parser.  Dependency: `syntax/`.
   Verify: `./x next test charmc2/src/syntax`; every corpus rejection case still gets its expected problems and a sound
   tree (`syntax.corpus_test`), plus new fixtures with a missing brace or paren in the middle of a file whose later
   items parse as the same tree as without the error.  First step: list the parser's recovery points in
   `syntax/TODO.md`, then one fixture for an unclosed `{`.
2. Poison type audit (moderate): every error flows through one error type that suppresses follow-on diagnostics.
   Precedent: rustc `TyKind::Error` / `ErrorGuaranteed`.  Dependency: `sema/`.  Verify: fixtures with one error whose
   uses produce no second diagnostic; a lint (no baseline) that no diagnostic site returns a plain value.  First step:
   grep the checker for sites that report and then return a real type.
3. Dummy-identifier completion (small, about 1 lane): completion inserts a placeholder identifier at the cursor so
   the file parses, then asks for the scope there.  Precedent: IntelliJ's `IntellijIdeaRulezzz`, rust-analyzer
   (`completion` inserts `intellijRulezz`).  Dependency: item 1, `api/`.  Verify: completion fixtures on broken code.
4. Deferred errors in dev builds (moderate): a dev build turns a broken item into a run-time trap through the existing
   trap machinery (`driver/build/traps`), the build still reporting the diagnostics.  Precedent: GHC
   `-fdefer-type-errors`.  Dependency: item 2.  Verify: a fixture whose broken function is never called runs and exits
   0 with the diagnostic printed; calling it traps naming the diagnostic.  Release profiles refuse.
5. Marked holes (big, several lanes): sema is total: every failed check yields a typed tree with a marked hole, and
   later stages accept holes.  Precedent: Hazel, "Total Type Error Localization and Recovery with Holes" (POPL 2024),
   Lean's `sorry`, GHC typed holes.  Rolled out one checker directory at a time; enforced by a lint, no ratchet:
   every diagnostic site returns a marked result, landing with zero findings per directory it covers.  Dependency:
   items 2 and 4.  Verify: the same corpus, a property test that a tree with holes lowers or is refused by name.
   First step: define the hole node in `sema/tt` and make one checker (literals) produce it.

### 9. Tools order

`charmi code` first (`code/TODO.md`), then the daemon (opt-in; its output exactly equals a one-shot run's, checked in
CI by running the matrix test both ways), then the language server and an MCP server in parallel.  MCP is a thin
adapter over the `charmi code` verbs (one verb table), the language server a thin adapter over `api/`.  Precedent:
rust-analyzer, gopls (daemon mode), Go's `gopls` MCP.  Verify: the matrix test of area 6.

### 10. Language server definition of done

The language server is not done until the VS Code extension in `editors/vscode/` runs against it and its tests pass,
landed with it or in the very next lane: binary name `charmi`, the advertised features, settings, the spawn path,
the snapshot and regen tests (`./x regen`), the vsix build.  First step: list in the extension which server
features, settings and the spawn command it assumes today (`editors/vscode/src`, `package.json`).
