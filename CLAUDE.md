# Working in this repository

## `./x` developer & lane CLI and memory safety (mandatory)

Run every command that compiles or runs Charmi code through `./x` (or an explicit `charmi.slice` scope). On Linux with
`systemd-run`, `./x` prepends `~/.local/bin:~/.bun/bin:~/.cargo/bin` to `PATH` and enters `charmi.slice` (`MemoryMax=8G`,
`MemorySwapMax=2G`, `CPUWeight=1000`) **idempotently (never nesting)**; on macOS or non-systemd hosts it runs directly:

```sh
./x doctor                 # check LLVM 22, lld, wasmtime, optional tools, charmi.slice, and /tmp space
./x check                  # ~8s type-check of charmc/src/main.charmi (no LLVM link, no slot)
./x dev                    # ~90s -O0 build into build/dev/charmc (uses charmc-slot + lld)
./x test [targets...]      # targeted unittest / run_tests.py (uses build/dev/charmc when present; quick tier if no args)
./x fmt [--check] [paths]  # format Charmi trees (or check formatting)
./x preflight              # ~10s fail-fast check: tracked scratch/*, fmt --check, and $STAGE1 seed compatibility
./x regen                  # regenerate dump goldens, VS Code spec snapshots, and docs/decisions/unassigned/*.md
./x seed-step              # 1-command Phase A -> Wasm seed refresh + Stage 1 cache warm + commit
./x rebase                 # rebase onto origin/master auto-resolving goldens, logs, deleted docs/llm.md, and seed manifests
./x gate [smoke|full]      # run pre-merge gate in two 8G scopes (affected CI + self-hosting bootstrap)
./x land [auto|smoke|full] # gate and push to origin/master with optimistic rebase retry
./x queue [lanes...]       # merge, gate, and auto-bisect a 1-4 lane micro-batch
./x clean-wave [lanes...]  # archive STATE.md and delete verified-merged remote branches & worktrees
./x run -- <command...>    # run any command inside PATH + idempotent charmi.slice 8G scope
```

If invoking `./ci.sh`, `tests/run_tests.py`, `examples/check.py`, `charmc`, `scripts/bootstrap.sh`, or any fuzzer/probe
directly without `./x`, wrap it in the memory-capped scope:

```
systemd-run --user --scope -q --slice=charmi.slice -p MemoryMax=8G -p MemorySwapMax=2G -p CPUWeight=1000 -- <command>
```

`--slice=charmi.slice` puts every scope under one shared cap (~/.config/systemd/user/charmi.slice: MemoryMax=24G on
this 30 GiB host). Per-scope caps alone are not enough: on 2026-11-07 about 20 parallel agents each ran a 4-5 GB build
inside its own 8G scope, the host ran out of memory, and the kernel's global OOM killer took out dbus, ssh-agent and
the rss-guard and ended the session. With the shared slice, overcommit kills a build inside the slice instead.

`CPUWeight=1000` (ten times the default) gives the run CPU priority over the user's heavy
unrelated builds on the same host, so time budgets in the tests are not failed by them.

Building HEAD's charmc through the wasm route (`tests/charmc/wasm_build.py`, D-1951, D-2482: the checked-in wasm seed's
stage 1, cached host-wide per seed in `~/.cache/charmi-chain/wasm-stage1`, builds HEAD at -O2 with `lld` when present;
Stage 0 uses `wasmtime` when on `PATH` and falls back to `bootstrap/wasm.c`; the result is cached host-wide in
`~/.cache/charmi-chain/wasm-head`) takes nothing when cached, ~2 min for a new tree, and ~4 min cold with `wasmtime`
(~11-13 min with the C interpreter fallback), 2.7-3.0 GB per step; wrap direct builds in `tools/coord/charmc-slot`
(`~/.local/bin/charmc-slot CMD`: at most 3 at once).  The Python-rooted chain (`tests/charmc/build.py`) and interpreted
Stage 0 are audited daily by `tools/master_ci.sh`.  For compile errors while editing charmc, run `./x check` (~8-10 s,
1.4 GB, no LLVM link, no slot).

`./ci.sh` runs its stages and test shards in parallel (the cross and charmc stages first; the charmc test compile
holds two job tokens), then the performance stage alone; the full tier fits one `MemoryMax=8G` run (D-1479).
`./ci.sh --bootstrap` (stage 2 == stage 3 plus the stage-2 corpus) also fits 8G. Lower `CHARMI_CI_JOBS` rather than
raising the cap on a smaller machine.

## Test tiers

The pre-push gate (D-1479, D-1480): `gatepush.sh` picks it from the paths (`tools/affected.py --gate`).
`gate.sh smoke` (about five minutes) is the default: the wasm route's build of HEAD's charmc, `./ci.sh --bootstrap
--affected` (stage 2 must equal the wasm route's HEAD charmc: self-hosting is never skipped) and `./ci.sh --smoke
--affected` (the quick tier, `fmt --check`, charmc's goldens, the VS Code snapshots, and the lane's own tests named
in `GATE_TESTS="tests.unit.test_x NAME ..."`).  `gate.sh full` (`./ci.sh --affected` beside `./ci.sh --bootstrap
--affected`) is required for ci.sh, tools/, scripts/, bootstrap/ (seed links), the test harness and charmc's target,
link and backend files.  `tools/affected.py` maps the changed paths to the stages that can see them (`--explain`
says why; a path it does not know runs everything) and the others print `SKIP (not affected)`; the cross and static
stages are narrowed by the IR-hash oracle (`tools/irhash.py`).  The full tier runs on every new origin/master
(`charmi-master-ci.timer`, `tools/master_ci.sh`): `~/.cache/charmi-tmp/master-ci/latest` reads `<sha> GREEN|RED
<stages> [culprit <sha>]`, a green run moves the tag `green`, a red one bisects to `master-ci/culprit`, which is
fixed or reverted at once.  Seeds and checkpoint tags only from green commits (`scripts/seed_check.sh`).  When a
change's reach is unusual, run the full `./ci.sh` by hand before landing it.

Remote stages (D-1481): `./ci.sh --remote=HOST:STAGE,...` (or `CHARMI_CI_REMOTE`; the full tier only) pushes HEAD
over ssh to `HOST:charmi-ci/repo.git` and runs those stages there (`tools/ci_remote.sh`; the host side,
`tools/ci_remote_host.sh`, builds charmc through the chain and runs `./ci.sh --only=...`), beside the local stages;
their logs and rows come back, marked `@HOST`.  A stage the remote does not run (unreachable, on battery, busy,
its chain build failed) runs locally afterwards with a WARN, never a silent skip; a dirty tree runs everything
locally.  Full gates offload `performance,examples,lsp,minecraft,minecraft_load` to `machost` (the idle M4 Mac),
master-ci only `performance`.  `CHARMI_CI_REMOTE=` turns it off.  Host setup: `~/.config/charmi/ci-remote.env`
there puts uv, zig, bun, `flock`, `timeout` and the pinned LLVM (`CHARMI_LLVM_CONFIG`) on PATH.

Phase 8 (charmc) lanes: a commit whose changes are all under `charmc/`, `tests/charmc/` and `docs/` runs
`./ci.sh --charmc-only` instead of the full tier: the charmc stages, the charmc unit tests and `fmt --check`, a few
minutes instead of ~22.  The script refuses (exit 2, listing the files) when anything else changed (std, the corpus,
tools, tests/unit): those commits run the full `./ci.sh`.  master gets a full run after charmc pushes, so interactions are still caught.

Inner loop: `./ci.sh --quick` (corpus at -O0, unit tests without the corpus-wide and
performance tests, std at -O0; about a minute) or targeted tests
(`tests/run_tests.py -k NAME`, `python -m unittest tests.unit.test_x`). The full `./ci.sh`
(what `--affected` narrows) adds the -O2/-Os/-g variants, the corpus-wide and performance
tests, std at -O2 -g, the cross stage (aarch64 Linux under qemu, macOS IR and link), the
examples, the Minecraft server tests and the tooling tests (about 14 minutes). The performance tests
(`@performance`, CPU-time budgets) do not run in the parallel unit stage
(`CHARMI_PERF=skip` skips them there): after every parallel stage has finished, ci.sh
runs them alone in a serial `performance` stage (`tests/run_tests.py --perf`, one process
at a time, about 75 s), which has its own row in the summary table. Run that stage alone
with `uv run python tests/run_tests.py --perf`. Do not widen a budget because it failed
under load; check it with `--perf` on an idle machine first.

Why: the agent session runs in a tmux systemd scope with `OOMPolicy=stop`. If the
kernel OOM killer kills any process inside it, the whole session is stopped and every
running agent dies. On 2026-10-31 a review probe (a compile of a file with 6,000
`test` blocks) grew to 25.8 GB and took the session down. Inside its own capped scope,
a runaway command is killed alone (exit 137) and can be reported as a finding.

Also: never generate stress inputs larger than needed to show a scaling problem (start
small — 100, 1,000 — and extrapolate), and always put a `timeout` on commands that run
compiled test binaries, which may loop forever.

A command killed for memory (by its scope's cap or by the `charmi-rss-guard` service, which
kills any charmi or charmc process above 8 GiB and logs to `~/.local/state/charmi-rss-guard.log`) ends
without printing its summary. So never wait for a summary line with an open-ended
`until grep ...; do sleep N; done`: give every wait loop a timeout, and treat a missing summary
as a crash to investigate (check that log), not as "still running".

## charmc is the compiler (2026-11-08; charmi0 deleted from HEAD, D-1477)

charmc (charmc/src, written in Charmi) is self-hosting: stage 2 == stage 3 at -O0, -O2 and -g (docs/bootstrap.md).
The Python compiler charmi0 is gone from HEAD; it lives at the tag `charmi0-seed-1`, the first link of the bootstrap
chain (bootstrap/chain.txt).  There are no freeze rules any more: language work, new error codes and new language
decisions go to charmc.  `charmc/` and `std/` stay in the language the wasm seed's commit (bootstrap/charmc.wasm.txt)
accepts until the seed is refreshed (D-1953; docs/bootstrap.md "Refreshing the seed"): refresh the seed with
`tools/wasm_seed.py`, do not cut a `charmc-seed-N` link.  A feature that charmc or std will use lands in two phases:
phase A adds it to charmc without using it; the seed is refreshed on A's master commit (a seed commit on top of it,
merged `--no-ff`, never squashed: the manifest's commit must stay in master's history); phase B uses it.  Links are
cut only for the daily chain audit, and only by a refresh (`tools/wasm_seed.py` says when the outgoing seed's commit
must be tagged).  Compiler tests run `charmc` (tests/compiler.py).

## Language features must be ergonomic (user, 2026-11-07)

Every new language feature, and every std API that users write against, must be pleasant to use in real code,
not only correct.  A slice that adds or changes one is not done until:

- **Before/after on real code.**  Its checklist shows the feature applied to existing code (examples/minecraft,
  std, tests/run, charmc), side by side with what it replaces, and the "after" is clearly shorter or clearer.  If
  it is not, change the design, not the example.
- **Common case first.**  The common case needs no ceremony: sensible defaults, inference where it is unambiguous,
  no mandatory annotations that the compiler can work out, no boilerplate a user must repeat at each use.  Safety
  guarantees stay, but their cost is paid by the compiler, not the user (see docs/ergonomics-minecraft.md for the
  patterns to avoid: release ceremony, error re-wrapping, empty match arms, never-taken fallbacks).
- **Diagnostics are part of the feature.**  Each new error says what is wrong in the user's terms (types printed
  as written, e.g. `f64 in m/s`, not internal encodings), points at the right span, and gives a `help` with the
  fix.  Tests check the message text of the main errors.
- **Compared with other languages.**  The design note says how Rust, Swift, Zig, F#/Ada (whichever are
  relevant) spell the same thing, and why Charmi's spelling is at least as easy.
- **Taught.**  `docs/by-example/` and `docs/spec.md` get a short idiomatic example; the formatter and language server handle
  the new syntax (hover, completion) in the same slice.
- **Reviewed for ergonomics.**  Slice reviews include an ergonomics reviewer who writes a small program with the
  feature from the docs alone and reports friction; friction findings are fixed or recorded in docs/backlog.md
  with a reason.

## Working as a lane agent (user, 2026-11-11)

Many agents work in parallel, each in its own worktree, and land through a shared gate.  These rules come from
reading their transcripts: the long-running lanes spent 85-97% of their wall time blocked in a shell command.

- **Time box: 2 hours of wall time per agent.**  Plan so a landable unit is done well inside it.  When it is ready:
  commit, rebase, run the cheap checks, queue the gate (the coordinator's gate script lands it), write the lane's
  `scratch/STATE.md` (what is queued, what is left, the exact next steps), report, and end.  A gate failure goes to a
  fresh, short agent with the failure and STATE.md.
- **Never wait in the shell**, for any length of time: no `until grep ...; do sleep ...; done`, no loops of
  `git fetch` waiting for master to move, not even short ones.  Start your own long job with the Bash tool's
  `run_in_background`; a subagent that ends its turn IS woken again when that job finishes, so ending the turn is
  safe.  To watch for a condition, use the Monitor tool, not a Bash loop (the Bash tool's hint about "an until-loop"
  means inside Monitor).  Meanwhile do independent work, or end your turn.  But do not over-correct: ending after
  every small step and leaving the rest "for the next agent" is also wrong.  End when the work is queued, done, or
  blocked on someone else.
- **Cheap checks before the gate are `./x preflight` (`fmt --check`, tracked `scratch/*`, and `$STAGE1 check`), goldens (`./x regen` if needed), and `./x test <your-tests>`.**  Do not
  run `./ci.sh --quick` before queueing: the smoke gate runs that tier itself.
- **Inner loop for charmc work: no HEAD build per edit.**  `tests/charmc/wasm_build.py` rebuilds HEAD at -O2 (minutes).  Use `./x check` for compile errors (seconds), `./x dev` for one -O0 compile into `build/dev/charmc` (under `charmi.slice`, `charmc-slot`, and `lld`), and `./x test <targets>` (which automatically uses `build/dev/charmc` when built).  The -O2 HEAD build is the gate's job.
- **Kill only processes you started** (record their PIDs).  Never `pkill -f <pattern>`: a broad pattern kills other
  lanes' work and the coordinator's own shell.  Never kill a gate you do not own.
- **Never amend or edit a worktree whose gate is queued or running**: it voids the gate.
- **Save expensive output to a file once** (`> log 2>&1`) and grep the file, instead of re-running the command to see
  another part of it.
- **Bugs are fixed immediately** (user, 2026-11-11): any bug you find or a reviewer reports -- in charmc, std, the
  tools, the extension, or a lane you merged -- is fixed in your lane now, with a regression test, whenever the fix
  is reasonable.  The backlog is only for a bug that is pervasive and needs a large code change (many sites or a
  redesign): then a minimal repro in tests/backlog/ and docs/backlog.md, and the coordinator gives it a fresh agent.
  "Recorded in the backlog" is not an outcome for a bug, and neither is "pre-existing" or "another lane's".  A
  design limitation that a planned slice owns is not a bug, but name the slice.
- **Readable code.**  Never copy a function to make a variant (a target, a mode): extract the shared part and call it
  from both.  Name magic indices and slots (an enum or constants, the layout checked in one place).  No throwaway names
  (`s3`, `z5`) for values that mean something; when a two-line pattern repeats, write the helper.  Reviewers report an
  unreadable function as a finding, like a bug.
- **No wall-clock tests** (user, 2026-11-11): a test must not pass or fail by elapsed real time.  No assertions on
  measured durations (`time.time()`, `monotonic`, `perf_counter`, `Instant` deltas compared with a bound), no `sleep`
  to wait for another process or thread to get somewhere, no "finishes within N s" checks: they are flaky under load.
  Assert on what happened instead: synchronize on an event, a file, a pipe line or a process exit; count work
  (iterations, allocations, compiles, cache hits); inject a fake clock.  A `timeout` that only stops a hung test is
  fine (it fails the test as hung, never as slow).  The CPU-time budgets of the serial `performance` stage are not
  wall-clock tests.  Reviewers report a wall-clock test as a finding.

## Process rules (user, collected 2026-11-11 from the coordinator's notes)

- **Waves.**  Lanes work in parallel on their own branches and do not gate one by one.  When a wave's lanes are done
  (or at their time box), one integration branch merges them all (`--no-ff`, one merge commit per lane so master-ci's
  bisect can name a lane), conflicts and failures are fixed there, ONE full gate runs, and it lands on master; then the
  next wave starts.  A migration that needs a seed goes in the wave after its feature lands (the seed is cut on the
  feature's master commit).  An integration branch is brought up to date by merging master, never by a rebase.
- **Models for subagents.**  Haiku for pure searches and log reading (find usages, count sites, the failing test in a
  log).  Sonnet for mechanical or well-specified edits (re-landing branches, merges and conflicts, codemod migrations,
  seed cuts, checklist and doc ticks, gate failures with a clear log) and for reviewers.  Opus for designing and
  implementing a new language feature, deep compiler bugs, and work where a Sonnet attempt failed.
- **Checklists.**  Every delegated task names its `- [ ]` checklist (docs/checklists/*.md); items are ticked only with
  evidence, and the report gives per-item status.
- **One report, once.**  A subagent's final answer is its report; it does not also message it, and does not repeat it
  when a background job wakes it later.  Ending the turn to wait for your own background job is not a hand-back: do not
  report then; continue the remaining steps yourself when you are woken.
- **Monitors end with their job.**  A watcher on a log exits when the job ends (summary or crash line, or the PID); no
  bare `tail -F | grep` that outlives the agent; stop every monitor before reporting.
- **Branch cleanup after every wave (explicitly approved by the user, 2026-11-11, standing permission for every
  wave):** once a wave is on master, delete from origin the branches it made redundant: `wip/*` snapshots and lane
  branches whose tip is an ancestor of origin/master or of another branch that is kept, and branches whose every commit
  is on master by patch id (`git cherry origin/master B` prints no `+` line).  Verify each one that way first; keep
  anything with a commit found nowhere else.  Record the deleted names and tips in a file before deleting (any can be
  pushed back), list the names explicitly in the `git push origin --delete ...` command, and clear the WIP pusher's
  local markers (`git update-ref -d refs/wip/<lane>-head` and `-tree`) for deleted `wip/<lane>` branches.
- **Always push** after a commit (`git push -u origin <branch>`; retry with backoff on network errors).
- **Python through uv** (`uv sync`, `uv run ...`), never pip or a hand-made venv.
- **Never block on a question.**  Do not use a blocking question tool; ask in plain text, state the default you are
  proceeding with, record it in the decision, and keep working.
- **Times:** US Pacific in chat with the user; UTC in tools, logs, commits, docs and schedules.
- **Status and health checks:** one line when everything is nominal, detail only when something is abnormal; status
  requests get a table (slice, status, ETA).  While work runs on the Mac (`ssh machost`), health checks include
  `~/.local/bin/machost-health` (battery and charge rate; flag battery < 20%).
- **Unactionable notices get an empty reply** (user, 2026-11-11): when a background notice needs nothing (an agent
  waiting on its own background work, a lane's reviewer finished, a repeated report), end the turn with no text at all.
  Write only when a notice needs action or carries a report.
- **Estimates:** agent work is far faster than human-calibrated intuition; measure the current rate and give the
  optimistic figure as the estimate, the slow case as the risk.
- **LLVM tracks tip of tree** through pinned, sha256-verified main commits and a bump tool, not release versions.
