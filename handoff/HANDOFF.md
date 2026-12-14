# Handoff: charmc2 clean-room rewrite, coordinator ("main")

Written 2026-12-13 about 12:00Z (04:00 PT) by the local coordinator session, which the user moved to a cloud session.
Every background agent was stopped at about 11:50Z. All of their work is pushed to GitHub (brenfwd/charmi); nothing
else lives only on the old machine. This branch (`coord-handoff`) holds this file and the coordinator's tools and
briefs under `handoff/`. Never merge this branch into `rewrite`.

**The old machine ("chowder") is being retired.** Everything that lived only there is in the PRIVATE repository
**brenfwd/charmi-private, branch `chowder-archive`** (orphan; start with its `README.md`): the coordinator's
memory (63 files: the user's standing rules and the plans that exist nowhere else, such as the magic-plan
schedule M1-M5, the burndown plan, packages, post-1.0 guides), the private checkout's `scratch/plan-*.md` design
plans, `waves.txt` and the bug queue, earlier handoffs, user-level skills and settings, and the unpushed or
uncommitted work of every local repository. Clone it: `git clone -b chowder-archive
https://github.com/brenfwd/charmi-private`. Restore the memory by copying `claude-memory/-home-bforward-source-charmi/`
into your environment's Claude Code memory directory. Never copy anything from that branch into this public repo.

## Try this (each command run on `rewrite`, 2026-12-14)

```
export CHARMC=~/source/cp-next/build/bin/charmc CHARMI_STDLIB=$PWD/std CHARMI_LLVM_LIBC_CACHE=$HOME/.cache/charmc/llvm-libc
C=build/next/charmc
./x next build                                       # ok (/..../build/next/charmc), stage 0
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
(cd charmc2 && CHARMI_STDLIB=$PWD/../std CHARMC_SURVEY=1 ../x run -- ../build/next/charmc check src/main.charmi)   # ~10 min; last stderr lines `survey: ROOTS roots, CLEAN clean, N reasons`
```

Notes: without `CHARMI_LLVM_LIBC_CACHE`, a private `XDG_CACHE_HOME` hides the LLVM-libc and every build says
`no LLVM-libc for x86-64: set $CHARMI_LLVM_LIBC`; without `CHARMI_STDLIB`, `import std..` is N0201.  `perf stat`
is installed but its events are unsupported here (no result).  `-g` is for the native back end.

### Does not work yet

- No stage-1 binary: `charmc2 build src/main.charmi` stops in sema (SELFHOST.md "Stage 1": `analysis.linearity.report`
  "not implemented: a declaration where a value is expected"; a method with `self` plus an interface-bounded comptime
  parameter gives "sema.queries.stable: a saved text form that does not read").
- Survey (SELFHOST.md): about 34 reasons remain: module-level `comptime` blocks, struct-valued consts, string
  patterns, `@from` lifts (`sema/errset/TODO.md`), embedded files / `assert_free`, views built from a value.
- `charmc test`: `TempDir` fixtures do not work (`sema/entry/TODO.md`); the `src/base` files do not pass in full yet.
- No `charmc fmt` command (formatting is `./x next fmt`); `charmc build` takes only `-o`, no link words (stage 1 note).
- Every other area's gaps are in its `charmc2/src/DIR/TODO.md`.

## 0. How to resume cold (read this first; it supersedes sections 3-4 where they differ)

The current plan, order and state of every area is **`charmc2/ROADMAP.md` on `origin/rewrite`** (the single index;
per-area contracts are the `TODO.md` files it names).  Sections 3 and 4 below are the state at 2026-12-13 12:00Z and
are stale: `rewrite` has since landed the body checker, the LLVM back end in the driver, cache lanes 1-2 and most of
the stage-1 fixes.

- Build and check: `export CHARMC=~/source/cp-next/build/bin/charmc`; `./x next check`, `./x next build`,
  `./x next test [DIR...]`, `./x next lint`, `./x next fmt`, `./x preflight`, `python3 tools/doc_drift.py`.
  Self-survey and stage-1 commands: top and "Stage 1" sections of `charmc2/SELFHOST.md`.
- Lane process: `git worktree add -b rw-X ../rw-X origin/rewrite`, `touch .clean-room`, commit, push the branch only
  (`git push origin HEAD:rw-X`).
- Gate (git, no queue): `./x next check`; then in parallel `lint`, `fmt`, `preflight`, `doc_drift` and
  `CHARMI_NO_CACHE=1 ./x next test`; then the WARM stage: driver and backend tests with the cache on in a private
  `XDG_CACHE_HOME`, and `examples/01_hello.charmi` built and run cold, warm and with `--verify-cache` (equal output
  and status); then fast-forward `git push origin HEAD:rewrite`.
- Standing rules unchanged: clean room, `./x` only, no ratchets/baselines/allowlists, no `Claude-Session:` trailer,
  commits end `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`, terse reports, workaround markers with
  rows and probes, P0202 (a fiber stack is 2 MiB: no deep recursion in safe code), and `std`/`charmc2` must compile
  with the installed compiler.  Never merge this branch into `rewrite`.
- In progress at 2026-12-14: `rw-dwarf` (DWARF line tables, CFI, compile unit), `rw-stage1c` (stage-1 test fix,
  not landed).  Next: stage-1 build, then the order in ROADMAP.md.

## 1. What you are

You coordinate the clean-room re-implementation of the Charmi compiler in `charmc2/` on branch `rewrite`. You own
the design: you write and answer the per-directory `TODO.md` contracts, start lane agents, merge and land lanes,
and keep the specification correct. You do not write lane code yourself (small integration fixes are fine).

Read first: `charmc2/PLAN.md` (whole), `handoff/COMMON.md` (the rules every lane brief includes), then section 4 below.

## 2. The user's standing rules (all still in force)

- **Clean room.** Implementers never open, search, list or grep `charmc/src`, `charmc/tests`, `charmc/testdata`
  or `docs/internals`. A file `.clean-room` (empty; its presence is the marker) at a checkout's root makes the
  `./x` navigation commands skip and refuse those paths. Create it in every lane checkout. You, the coordinator,
  keep out of them too.
- **Plan centrally.** Agents implement a directory's `TODO.md` contract and delete it in their last commit.
- **SotA-grounded decisions.** Every design choice names its precedent (rustc, salsa/rust-analyzer, Cranelift,
  LLVM, Zig, Swift, Go...), or is justified as maintainable and measured fast.
- **Workarounds.** Every should-compile-but-doesn't spot gets `// TODO(workaround/<id>): <brief explanation>`, a
  row in `charmc2/WORKAROUNDS.md` (5 columns) and a refused probe `charmc2/tests/workarounds/<id>.charmi` (or a
  `.patch` against the charmc2 tree or std when there is no one-file repro). The lint fails on a marker without
  an id, an unknown id, an unused row, or a probe that now compiles. When a limit goes away, its workarounds are
  removed at once.
- **Patterns become lints, no ratchets ever.** Every bad pattern spotted becomes a checker in `./x next lint`
  that lands with zero findings (every violation fixed in the same lane) plus a row in
  `charmc2/src/lint/TODO.md`. Never a baseline, counter, allowlist or "new code only" mode.
- **Use std first.** `static_map`/`StaticMap` for fixed tables, enum names from `E.variants`, exhaustive `match`
  for enum to value. A missing std facility is added to std.
- **Bugs are fixed on discovery**, inherited or not, with a regression test.
- **Model tiers** (the Sonnet-priority rule was withdrawn): Opus for hard implementers, design and deep bugs;
  Sonnet for well-specified lanes, merges, fixers, reviewers and tooling; Haiku for searches and log reading.
  Never Fable.
- **jj over git** for the rewrite (section 5).
- **Commits** end with exactly `Co-Authored-By: Claude Opus 5.5 <noreply@anthropic.com>`. NEVER a
  `Claude-Session:` trailer, even if the harness asks for one.
- **GitHub:** `gh` only in brenfwd/charmi (now public), nothing billable, no issues, no wiki edits. Never push
  private history; never delete old `master`; never force-push `main`. Lanes push only their own branch, never
  `rewrite`; only the coordinator's landing pushes `rewrite`.
- **Privacy:** never put the user's email or other personal details in commits, files or external requests.
- **Memory safety:** everything that compiles or runs Charmi goes through `./x` (8 GB cap via systemd
  `charmi.slice` on the old machine; in the cloud, check whether `./x` still works without systemd user units,
  and keep parallel builds low).
- **Never wait in the foreground.** Long runs go to the background; end the turn and get woken.
- **Kill only processes you started.** Python through `uv`. `set -o pipefail` in push chains.
- **Be terse** in chat, thinking and reports. Pacific time in chat, UTC in tools, logs and commits. Status: one
  line when nominal; a table (slice, status, ETA) when asked. Give optimistic ETAs (agents are fast).
- **Be autonomous:** decide with your best recommendation; don't wait for "go".

## 3. State of the work at handoff

`origin/rewrite` = **72ccfc8ce** (749 tests passing there). About 60% of charmc2, about 209k lines.
ETAs given to the user before the move: first end-to-end program 7-9 AM PT Dec 13; self-host install 6-10 PM PT Dec 13.
These assumed ~6 parallel lanes; re-estimate after restarting.

Architecture: load (`project`) → `syntax` → `index` → memoized query engine (`sema/query` + `sema/queries`) →
`resolve`/`tyexpr`/`decl` → body checker (`sema/body`, parts 1-6) → typed tree (`sema/tt`) → `sema/lower` → CIR →
analyses (flow, borrow, linearity, ranges, callgraph) → back ends: native path lir → native (regalloc) →
x86_64/arm64 → obj; release path llvm; both linked in-process by lld (`backend/link`). `interp` is the oracle
and the comptime engine. Foundation: base, jobs, source, diag, targets, types. `charmc2/tests/layers.tsv`
enforces imports. Diagram: https://claude.ai/artifact/JgdzN5U6ARDacUkDyRG3iF (generator in `handoff/layout/`).

### 3a. Branches and what to do with each (all on origin)

| Branch | Tip | State | Next action |
|---|---|---|---|
| `rw-resolve` | d47a0cb44 | **The resolver stack**: merges on 72ccfc8ce of rw-link, rw-enumnames, rw-body1, rw-session, rw-r2sema, rw-r2back, rw-r2front, conflicts resolved. The top merge (r2front) carries in-progress edits: test-only renames done for `tyexpr/stand_in`→`stand_in_test`, `layout_kit`→`layout_kit_test` and others; **NOT yet done: rename `backend/llvm/{rules,speed,suite}.charmi` to `*_test.charmi`** (testonly.py lint fails on them). Checks never ran on this tip. | Finish the three llvm renames (update importers), make every lint zero, then run all checks once on the tip (section 5) and land it. This unblocks almost everything. |
| `rw-r2mid` | af9cc70c4 | Review-2 fixes for cir/interp/analysis. Committed: merge of rewrite 72ccfc8ce, plus `e5107abcd` moving `backend/llvm/lower/views.charmi:52,226` to the `Members` API (was CHECK RED). Top commit `af9cc70c4` is **unverified WIP** (limb checks in llvm `lower/arith.charmi`, `lir/lower_wide`, `interp/decode`, `types/key`, `llvm/suite`). | Fresh Opus agent: read `handoff/briefs/r2mid.md`, verify/finish the WIP, check, land. |
| `rw-body-ops` | 4169aedcd | Body part 2 (operators, comparisons, casts, units). Agent said "final verification green; doc-only edit, then commit and push" when stopped; the doc edit may be missing. Not yet merged with rw-body1/the stack. | After the stack lands: merge rewrite, run checks, land. Brief: `handoff/briefs/body2-ops.md`. |
| `rw-body-place` | 25c60abaf | Body part 3 (places, aggregate literals, enum cases, assignments). Top commit `25c60abaf` is **unverified WIP** (`require_union_read`, exported `read_before_write` for compound assignment). Open items: union literals, the pub(test) field report, cross-file N0102 "declared here" label. | Fresh Opus agent from `handoff/briefs/body3-place.md`: finish, merge rewrite after the stack lands, check, land. |
| `rw-body-flow` | b48d26437 | Body part 4 (control flow). Items 1-3 done and pushed (T0804, defer-let of optional and borrowing releases, counter and char helps). Was waiting for the stack to land to merge rewrite and run full checks. | Merge rewrite after the stack, run checks, land. Brief `handoff/briefs/body4-flow.md`. Whichever of ops/flow lands second dedups the duplicate `Cx.token_pos`. |
| body part 5 (calls) | none | Was in jj workspace `rw-body-call` on 3406be413; **no code written yet** (agent was probing T0101 wording). | Restart from `handoff/briefs/body5-call.md` (Opus) once parts 3/4 land, or now on rw-body-place. |
| back-end lane (r2back follow-up) | in stack | Finished; was waiting for the stack to land to do the **ctx-beside-struct cleanup**: `Lx` and `BlockWalk` hold the ctx; remove the 17 bare `Err(.Bug)` sites and the threaded params. | New lane after the stack lands. Context: `handoff/briefs/r2back-backends.md`. |
| `rw-dedup` | b9c855b5d | Dedup checkers `tools/clones.py`, `tools/magic_numbers.py`, `charmi_tokens.py` (60 commits ahead). | Land after the sema/decl + sema/ctx sweep (section 6), zero findings. |
| `rw-r2back`, `rw-r2sema`, `rw-r2front`, `rw-link`, `rw-enumnames`, `rw-body1`, `rw-session` | | Already inside `rw-resolve`. | Nothing; delete after the stack lands. |
| `rw-checkbench`, `rw-fixes2`, `rw-lower2`, `rw-r2lower`, `rw-x86speed`, `rw-llvm`, `rw-cleanx`, `rw-jobsrace`, `rw-dedup-*`, `rw-workarounds`, `rw-rtintr` | | Merged into rewrite. | Cleanup only. |

The many `rw-*` jj bookmarks/branches from earlier lanes (rw-abi, rw-base, rw-borrow...) are merged history.

### 3b. Design decisions made this session (already told to lanes; keep them)

- `**` follows Zig: `a ** N` with `a: [k]T` is `[k*N]T`; `Repeat`'s operand is always an array value; the ops lane
  owns `**` entirely (no `literal.repeat_array`).
- Body part 2 adds `Cx.token_pos` and `Cx.diag_at` (rustc `struct_span_err`), placed right after `diag`.
- Body part 4 replaces `BodyFrame.defer_depth` with a defer stack (Zig AstGen defer scopes):
  `DeferForm {Block, Call}`, `DeferFrame {at, form, body, loops}`, `enter_defer`/`leave_defer`/`innermost_defer`/
  `defer_left_by_jump`. errset's `?` will use `innermost_defer`.
- Body part 3: index type per spec (T0001, spec 05:36); `FieldInfo.write_vis: Vis` (Swift `private(set)`);
  `default_node` covers field defaults; N0102/N0103 carry a "declared here" label in the other file (rustc).
- Workaround probes may be `.patch` files (against charmc2, or std; `patched_copy` copies std).
- `stat-uid-offset`'s natural form is a new intrinsic `sys.stat_uid_at`.
- `ctx-beside-struct` is gone (body1), so Lx and BlockWalk should hold the ctx (back-end cleanup above).
- Layout is O(n²) today; the fix is a `sema/` layout query like rustc `layout_of` (lane after r2sema lands).
- Full body checker design: `handoff/lane-docs/body-design.md`.

## 4. Pending work, in order

1. Land `rw-resolve` (section 3a). Then `rw-r2mid`.
2. Body parts 4 (flow), 2 (ops), 3 (place): each merges rewrite, checks, lands. Then part 5 (calls).
3. Back-end ctx cleanup lane (Lx/BlockWalk hold the ctx).
4. Layout query lane (`sema/` `layout_of`), after r2sema is on rewrite (it is, via the stack).
5. Sweep `sema/decl` and `sema/ctx` once the body parts land; then land `rw-dedup` checkers at zero findings.
6. Not started (diagram "todo"): body part 6 (needs generic, iface, closure, comptime, macro); sema/{pattern,
   errset} (M1); sema.wire; sema/entry; driver/build + cli; driver/{pkg,test}; LLVM lowering of the start-up
   intrinsics (Unimplemented in llvm `lower/intrinsics.charmi`); arm64; dwarf; lsp; lint; doc and other tools.
7. Follow-ups: settle `backend/llvm/TODO.md` design-line drift (ThinLTO / `run/` lines vs `std.llvm`,
   `run.charmi`, `push_import`); charmi-language findings list (noescape vouching, mutex-guard keeps self, closure
   loans reflection, the `measure` lexical limit); the macro-body types regression behind the
   `scopes-copy-borrows-check` workaround.

## 5. How to build, check and land

- Bootstrap compiler (the "installed compiler" lanes target): built from commit **1c487a2ed** (an ancestor of
  `rewrite`) from the wasm seed; locally it was `~/source/cp-next/build/bin/charmc` →
  `build/wasm-bin/<hash>/charmc`. In the cloud: check out 1c487a2ed in a separate worktree, run `./x help` to find
  the bootstrap step (it was `./x bootstrap`-style; verify), and point `CHARMC=` at the result. Lanes run it
  only as a black box via `./x run -- ...`.
- Lane commands: `./x next check` (whole-package test build, run before every commit), `./x next build`,
  `./x next test [DIR...]`, `./x next corpus`, `./x next lint`, `./x next fmt`, `./x preflight`,
  `python3 tools/doc_drift.py` (must print nothing).
- **Landing** (`handoff/landb.sh`; paths inside are the old machine's, fix `S=` and the repo dir):
  `landb.sh add REF "Merge rw-x: summary"` queues; `landb.sh run` (in the background) fetches, makes one
  two-parent jj merge per lane onto `rewrite@origin` (a conflicting lane is set aside: `CONFLICT REF: files`),
  runs on the tip once: `./x next check`, `./x next lint`, `./x next fmt`, `CHARMI_NO_CACHE=1 ./x next test`,
  `./x preflight`; green → `jj bookmark set rewrite` + `jj git push -b rewrite`, prints `PUSHED <sha>`; a red
  batch is retried lane by lane and the merges it made are abandoned. Output lines: `LANDED PUSHED RED CONFLICT
  EMPTY UNKNOWN ALREADY`.
- jj rules: the landing checkout is a colocated jj repo (`jj git init --colocate`, `jj bookmark track
  rewrite@origin`). New lanes get a jj workspace (`jj workspace add ../rw-<lane> -r rewrite@origin --name
  rw-<lane>`), `jj describe -m` first, `jj commit -m` as they go, `jj bookmark set rw-<lane> -r @-`, push
  `jj git push -b rw-<lane>` (add `--allow-new` only on jj versions that need it), rebase with
  `jj rebase -b @ -o rewrite@origin`. Never interactive jj commands; always `-m`. jj refuses to push a commit
  with no description. Snapshot a workspace (`jj -R <ws> st`) before rewriting or forgetting it.
- **Conflict resolution pattern:** one agent builds a stack of lane merges in its own jj workspace, resolves
  conflicts in place, runs checks once on the tip, reports the tip change id; you land it with `landb.sh`.
- **Sweeps wait for owners:** a dedup/rename/codemod/lint-fix sweep touches only directories no running lane owns.

## 6. Pitfalls seen this session

- Serial full-test landings plus cross-cutting sweeps produced ~12 merge conflicts; batching + resolver stacks +
  "sweeps wait for owners" fixed it.
- `.gitignore` has `*.ll`; fixtures under `backend/llvm/bc/fixtures/*.ll` are negated explicitly.
- `testonly.py` lint: a module holding only tests must be named `*_test.charmi`.
- Lanes that branched before dd4b683cb saw spurious B0103 errors with exit 0 from `next check` (stale base, not a
  cache bug).
- `./x find`/`sig` clean-room leaks were fixed by one shared `clean_room.allowed` filter (3262ff532).
- A lane reporting "waiting for my build" may stop if poked; ask it to continue rather than restarting it.
- Lane feedback you enforce: workaround rows need probes; leftover review items are finished in the lane; a dedup
  refusal of the natural form is a workaround (e.g. `closure-enum-mut-capture`).

## 7. Files in `handoff/`

- `HANDOFF.md` this file. `COMMON.md` the rules pasted into every lane brief (update its machine paths).
- `landb.sh` the batch lander. `land.sh`, `landq.sh` are not included (superseded).
- `briefs/<lane>.md` the brief and every follow-up message main sent to each lane running at handoff, plus the
  lane's last messages: body2-ops, body3-place, body4-flow, body5-call, resolver, r2mid, r2back-backends.
- `lane-docs/` the per-directory brief notes and design docs main wrote (body-design.md, borrow-questions.md,
  desk-*.md, strip-*.md, review-1.md, review2/...). Read the relevant one before restarting a lane.
- `layout/` the generator (`gen.py`) and template for the layout diagram artifact.
