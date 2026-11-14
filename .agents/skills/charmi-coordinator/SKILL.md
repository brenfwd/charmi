---
name: charmi-coordinator
description: >-
  Runbook for coordinating Charmi (~/source/charmi, GitHub brenfwd/charmi) development as the coordinator of a native
  swarm: planning waves of lanes, writing lane briefs, the author -> verifier -> shepherd protocol, gates and
  integration branches (integ<N>), master-ci, wasm seed refreshes and Phase B, branch cleanup, model/quota policy, and
  the user's standing preferences. Use when resuming or running Charmi lanes/waves, checking wave or checklist status,
  doing a health check, or when quota runs low mid-wave. For handing one piece of work to one agent (brief, model
  tier, budgets, report shape) use charmi-delegate; this skill is the wave-level role on top of it.
---

# Charmi coordinator runbook

Read first: `CLAUDE.md` in the repo (mandatory rules; `AGENTS.md` symlinks to it), then
`~/.local/share/charmi-coord/waves.txt` (newest lines at the bottom) and `scratch/handoff.md`.
Project orientation: [references/project.md](references/project.md). Brief template:
[references/lane-brief.md](references/lane-brief.md).

Scope: this is the coordinator's role -- one agent running a wave of lanes end to end.  How to brief a single worker
cheaply, the model tier table (Claude and Gemini names) and the token budgets are in the `charmi-delegate` skill,
which every agent uses; do not repeat them in briefs.

## User preferences (standing)

- **Delegate; don't do it yourself.** The coordinator doesn't write code or run builds inline. New requests made
  mid-swarm go to a worker (usually `shepherd`, or a new dedicated worker). When the user says "don't look into it
  yourself", don't read those files, not even to write the brief.
- **Everything runs in a native swarm** (`native_swarm` skill). End status/creation replies with the Swarm UI link on
  its own line.
- **Models (2026-11-13):** in an Antigravity swarm, Gemini only: **never pick a Claude model in Antigravity**, its
  Claude quota is very small. Implementers, verifiers and shepherd use `gemini-4-hydrogen-high` (Claude Code
  equivalent: Sonnet 5.5). Hard lanes and escalation use `gemini-4-argon-medium` (Claude Code: Opus 5.5). Holistic
  analysis "on Carbon" uses `gemini-4-carbon-high` (Claude Code: Opus 5.5 at high effort). Searches and log reading:
  Gemini Flash (Claude Code: Haiku 5.5). When the coordinator runs in Claude Code instead, use the Claude column of
  the tier table in `charmi-delegate`. If a worker fails, switch its model in place (`swarm{action:"model"}`); never kill and re-add
  it. Use human-readable model names in chat. (Outside the swarm, the earlier convention was to put the model at the
  start of the subagent title: `[model] [lane] description`.)
- **Quota:** watch it. In Antigravity all Gemini models share ONE pool; Claude and GPT-OSS share another, small
  one (not used). When the pool is low:
  stop non-essential board pings, and schedule ONE one-shot wakeup for just after the reset
  (`schedule{DurationSeconds}`, `TimerCondition:"never"`). After the reset, revive parked/429'd workers by
  @mentioning them on the board; their conversation and worktree are kept. If the user says not to restart workers,
  don't, and tell them about any pending wakeup timer.
- **Status replies:** one line when nominal. Status requests get a table (slice, status, ETA). Times in US Pacific.
  Unactionable notices get an empty reply.
- `docs/llm.md` was removed as stale (`cce61cd3`; the Rust mapping now lives in `docs/getting-started.md`). Keep
  `docs/llm.md` deleted across merges (`git rm -f docs/llm.md` on conflict).

## Swarm roster and protocol

| Member | Job |
|---|---|
| `monitor` | `swarm_monitor` skill; wakes stalled members |
| `verifier-a` | verifies Phase 11 / language / charmc lanes |
| `verifier-b` | verifies Phase 12 / build-tool / tooling lanes |
| `shepherd` | integration branch, gates (`./x gate` / `./x land` / `./x queue`), landing, `tools/coord/publish_o2.sh`, `./x clean-wave`, `waves.txt`/handoff, side tasks |
| `lane-<id>` | one checklist slice in its own worktree; may spawn and kill its own helpers |

Board messages (keep this exact shape so the shepherd can parse them):
1. Author: `@verifier-x DONE <branch> <sha> GATE_TESTS="tests.mod.a tests.mod.b"` plus per-item checklist evidence.
2. Verifier (reads only; re-runs the seed check, `fmt --check` and the lane's tests, checks the checklist ticks):
   `@shepherd VERIFIED <branch> <sha> GATE_TESTS="..."`, or bounces it back to the author with exact findings.
3. Shepherd merges all VERIFIED lanes into `integ<N>` once the wave is complete, or when told.

## Wave lifecycle

1. **Plan:** pick open slices from `docs/checklists/phase11-ergonomics.md` / `phase12-build-tool.md` (per-slice files
   `docs/checklists/phase<id>-*.md`). Count progress with `grep -c '^\s*- \[x\]' F` against
   `grep -cE '^\s*- \[( |~)\]' F`.
2. **Reserve** a block of 10 `D-NNNN` decision numbers per lane (`tools/coord/decisions.py next` checks `origin/master`
   AND live branches) and any new error codes (`T0xx`, `D0xx`, `B0xx`, ...). `docs/decisions.md` is `merge=union`, so
   duplicate numbers merge silently.
3. **Brief** each lane from [references/lane-brief.md](references/lane-brief.md). **Run `ls` on the checklist path
   before posting.**
4. **Worktrees:** `/home/user/source/charmi-<lane>`, branch `<lane>`, from origin/master, pushed. The
   `charmi-wip-snapshot.timer` pushes `wip/<lane>` refs.
5. **Integrate** (shepherd): `integ<N>` from origin/master; `git merge --no-ff` each lane (one merge commit per lane,
   so master-ci's bisect can name the lane); fix conflicts there; `./x regen` (`tools/coord/regen.sh`) for goldens and
   VS Code snapshots; tick the finished slices in the phase checklists and in `docs/spec.md` §11. Run the gate
   (`tools/coord/gate.sh` + `tools/coord/gatepush.sh`, or `./x land full`, or `./x queue` for 1-4 lanes). It prints
   `VERIFY full=0 bootstrap=0 <s>` and then `PUSHED <sha>`. An integration branch catches up by merging master, never by
   rebasing.
6. **After landing:** `git -C ~/source/charmi merge --ff-only origin/master`; `tools/coord/publish_o2.sh`; master-ci
   result in `~/.cache/charmi-tmp/master-ci/latest` (`<sha> GREEN|RED ...`); check `CLAUDE.md` is still under 24,000
   bytes.
7. **Cleanup** (standing approval): run `./x clean-wave [lanes...]` (`tools/coord/clean_wave.py`) or delete merged lane
   and `wip/<lane>` branches only after checking them with `git cherry origin/master B` (no `+` lines) or the ancestor
   test. Record names and tips in `~/.local/share/charmi-coord/deleted-branches-<date>.txt` first; list names explicitly
   in `git push origin --delete`; `git update-ref -d refs/wip/<lane>-head` / `-tree`; remove the worktrees. **Keep
   `*-phaseb` branches.**
8. **Seed refresh + Phase B:** after master-ci is GREEN on the wave, run `./x seed-step` (`tools/coord/seed_step.py`,
   wrapping `tools/wasm_seed.py`) on that master commit (merge `--no-ff`, never squash). Then rebase (`./x rebase`,
   wrapping `tools/coord/rebase_auto.sh`) and land the deferred `*-phaseb` branches, which use the new features inside
   `charmc/` or `std/`.
9. Log every event in `waves.txt` (`<UTC> DONE|LANDED|START <lane> tip=<sha> GATE_TESTS=...`) and refresh
   `scratch/handoff.md`.

## Typical costs (devhost, 2026-11)

`$STAGE1 check src/main.charmi` 10–40 s · `-O0` dev build 1.5–2.5 min · wasm HEAD `-O2` build 2.5 min (cached by tree
hash) · smoke gate 3.5–7.5 min · full gate + bootstrap 10–13 min · master-ci ~10 min.

## Pitfalls seen in practice

- **Seed check compiler:** D-1953 compatibility of `charmc/` and `std/` is checked by `./x preflight` using
  `STAGE1=$(ls -t ~/.cache/charmi-chain/wasm-stage1/*/charmc | head -n1)`, **not** `charmc-O2/latest`. That one is
  master's compiler and accepts features the seed doesn't.
- **Rebase editor:** `./x rebase` (`tools/coord/rebase_auto.sh`) handles goldens, logs, deleted `docs/llm.md`, and
  seed manifests automatically. Manually, the environment sets the editor to `false`, so use
  `GIT_EDITOR=true git rebase --continue`.
- **Parked workers:** after a model switch or a finished turn, workers sometimes sit in `waiting` without posting.
  Check `swarm{action:"status"}` (`last_post_seq`, dirty worktree) and nudge them by @mention. Verifiers do this too.
- **Unticked checklists:** lanes sometimes report DONE without ticking items. Verifiers must refuse that.
- **New repo-root files:** `tools/affected.py` maps unknown paths to every stage. Add new docs-only files to its docs
  rule (as done for `AGENTS.md`).
- **One gate at a time** on origin/master: run side tasks (e.g. agents-md) before the wave gate, not alongside it.
- **Lane-spawned helpers** (e.g. `jobs12m`, `sparse12m`) leave worktrees like `charmi-<lane>-<helper>`. Clean them up
  with the lane.
