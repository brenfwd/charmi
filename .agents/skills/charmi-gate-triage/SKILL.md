---
name: charmi-gate-triage
description: >-
  Diagnose a failed or refused Charmi gate, `./ci.sh` run or master-ci RED from its logs without reading them whole:
  `./x why <lane>`. Use when a gate prints `VERIFY ...=1`, `GATE REFUSED`, `GATE FAILED PREFLIGHT`, a stage row says
  FAIL, master-ci reads RED, or a run ended without its summary line.
---

# Gate failure triage

A full gate log is 3,000-5,000 lines. Do not open it; ask what failed.

1. `./x why <lane>` (or `./x why <log directory>`; default: the current worktree's lane). Logs live in
   `~/.cache/charmi-tmp/<lane>/`: `gp<N>.out` (the gate's own output and verdict), `g-main.log` (`ci.sh`),
   `g-bs.log` (bootstrap), `g-build.log` (the HEAD compiler build), `g-preflight.log`. It prints the verdict and,
   for each stage that did not pass, the stage's line range, its first failure block (the traceback or the
   diagnostic with its span) and its other distinct failure lines. An error that opens several stages is printed
   once with the stages it opens: fix that one first, the others are usually its echo.
2. For more of one stage: `./x why <lane> --stage NAME`; for the blocks about one thing: `./x why <lane> -k PATTERN`.
   Only then a line range of the log (`./x at LOG:A-B`). Never page through the log.
3. Reproduce the one failing test: `./x q test tests.unit.test_x` or `./x q test -k NAME`. Do not re-run the gate
   to reproduce.
4. Fix, add a regression test if it was a real bug, then the `charmi-land` checklist again.

master-ci: `cat ~/.cache/charmi-tmp/master-ci/latest` reads `<sha> GREEN|RED <stages> [culprit <sha>]`; then
`./x why ~/.cache/charmi-tmp/master-ci`. A red trunk is fixed or reverted at once.

Integration train (`RED <stage> ...` or `CONFLICT <lane> <files>` in `./x queue list`): `./x why queue` shows the
red stage's log (`~/.cache/charmi-tmp/queue/train-<stage>.out`, and the full gate's `g-*.log`). The fix goes on a
branch from `origin/integ` and is pushed fast-forward to `origin/integ` (`charmi-coordinator`, "Landing").

## Reading the verdict

| Output | Meaning | Do |
|---|---|---|
| `GATE FAILED PREFLIGHT` | fmt, tracked `scratch/*`, or seed compatibility | `./x q preflight`, fix, re-queue |
| `GATE REFUSED: ... not rebased` | origin/<trunk> moved | `./x rebase` |
| `GATE REFUSED: ... needs the full gate` | paths outside the smoke tier (`tools/affected.py --explain`) | `./x gate full` |
| `fmt --check FAIL` only | unformatted file | `./x fmt`, commit |
| `charmc` stage FAIL on goldens | a curated dump golden differs | `golden.py` prints the diff; if intended `./x run -- uv run python tests/charmc/golden.py --update`, commit |
| stage 1 cannot compile `charmc/` or `std/` | they use a feature newer than the wasm seed | skill `charmi-seed` (phase A / phase B) |
| `bootstrap` FAIL (stage 2 != stage 3) | nondeterminism or a miscompile in charmc | a deep bug: `tools/bootstrap_diff.py`, strongest model |
| `performance (serial) FAIL` | a CPU-time budget | re-run alone: `./x q -- uv run python tests/run_tests.py --perf`; never widen a budget because it failed under load |
| no summary line, exit 137 | killed for memory | `~/.local/state/charmi-rss-guard.log`; a finding, not "still running" |
| a corpus variant or `cache_twice` FAIL, log says `SAMPLED ... seed S` | the train's full gate samples: one variant per case (every 8th: all five), `--cache-smoke` cases by seed (tree hash); master-ci runs all | reproduce with the same seed: `./x run -- ./ci.sh --only=corpus --sample=S`; a variant RED that never reproduces sampled is master-ci's |
| `game server load` FAIL once, passes alone | a known load flake | re-run that stage; if it repeats, it is a bug |

The train's full gate (`gate.sh full`) is sampled (`./ci.sh --sample`, seeded by HEAD's tree hash: the same tree
picks the same work) and runs the bootstrap only when `charmc/`, the seed, the LLVM pin or what builds charmc changed
(`tools/affected.py`, `BOOTSTRAP_INPUTS`; stage 3 never in the train).  That is safe because master-ci
(`tools/master_ci.sh`) runs the full, unsampled tier, every variant, `--cache-twice` and the bootstrap with stage 3, on
each new master: what the sample or the skip missed is a master-ci RED right after landing, bisected to its lane.

Which tier runs what, what the smoke and full gates cover, remote stages, `--charmc-only`, and build costs:
[references/test-tiers.md](references/test-tiers.md).

A failure in code you did not touch is still yours to fix when the fix is reasonable ("pre-existing" is not an
outcome); otherwise a minimal repro in `tests/backlog/` and `docs/backlog.md`.
