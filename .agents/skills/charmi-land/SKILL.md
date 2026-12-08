---
name: charmi-land
description: >-
  Finish and hand off a Charmi lane: cheap pre-gate checks (`./x preflight`, `./x regen`, targeted tests), commit and
  push, rebase, queue the gate, write scratch/STATE.md, and the final report format. Use when a unit of work is ready
  to land, when your time box (2 h; 4 h for an XL lane) or context is running out, or when asked for a status/hand-off.
---

# Landing a lane

## Checklist (one pass, in order)

1. `./x fmt <paths you touched>`
2. `./x q regen` only if VS Code spec snapshots or decisions changed.  A change to what charmc dumps for a curated
   case: `./x run -- uv run python tests/charmc/golden.py --update` and commit the readable diff.
   Downstream canary: a lane in `charmc/src/checkers/`, `sema/` or `std/` (`./x queue add` says so) can break Tuff or
   fridgie while its unit tests pass (alloc-sync-2, bt5-neon: 40 and 50 false errors).  master-ci runs `./x canary` on every
   trunk (~5 min, beside its tier; red files a bug naming the merges since the last green).  Run it first, with your -O2
   build, when the lane changes borrow, move or type rules: `./x canary --compiler build/wasm-bin/*/charmc --stdlib std`
   (exit 1 and the first 10 new errors; baseline = the installed charmc on the app's current tip).
3. `./x q test <the tests you added or touched>` -- these names become `GATE_TESTS` -- and, for a compiler or std
   change, the corpus it can affect (`./x q test -k run/ -k reject/`).  **The last such run must come after your
   last code commit.**  If it did not, the report's first line says so in bold.
4. Tick the slice's `docs/checklists/*.md` items you can show evidence for (test name, commit, file:line), with
   `./x sub FILE '- [ ] 3.' '- [x] 3.'` per item. Leave the rest unticked and say why in the report.
   `./x changed` (files, +/-, declarations touched since the base) is the list to check your report against.
5. New decisions: `./x decision new <slug> "Title"` (a conflict-free note; the gate assigns the `D-NNNN`), with the
   decision's text written: no stub is left in `docs/decisions/unassigned/`.  Do not append to `docs/decisions.md`
   by hand.  Ticks and decision text are done BEFORE the report, not promised in it.
   `./x preflight` also runs `./x ratchet`: decision citations, phase/slice wording, files over 1,500 lines, functions
   over 150 and `CHARMI_*` names may only fall (baseline `tools/ratchet.json`; `./x ratchet --update` lowers it).  It runs `./x style-lint` too: a new
   naming or readability offender in std or charmc/src fails with its rule and fix (`--fix-script -k RULE | ./x py -c`
   fixes most); a fixed row of `tools/style-lint-baseline.tsv` is deleted with `./x style-lint --update`.
6. Commit without a `Claude-Session:` trailer (`./x queue add` and preflight refuse it; `Co-Authored-By` is fine) (clean tree; nothing under `scratch/` staged), then `./x rebase`, then `./x q preflight`.
7. `git push -u origin <branch>` (retry with backoff on network errors).  In a jj checkout (`.jj/` at the root; user
   skill `jj`): `jj commit -m MSG` then `jj bookmark set <branch> -r @-`, and push with
   `python3 tools/vcs.py push <branch>` (one bookmark only); scripts reach either VCS through `tools/vcs.py`
   (docs/tooling.md "Git or jj").
   Never `jj workspace forget` + `rm` by hand (unsnapshotted edits vanish with no op-log trace): remove a workspace
   with `python3 tools/vcs.py -C <main> workspace-remove NAME` (snapshots, refuses unpushed work).  Before
   `jj rebase -s X`, check `jj log -r 'X:: & working_copies()'`.
8. Queue it: `./x queue add <branch> --tests "<GATE_TESTS>"` (it prints the lane's path).  `add` is the check: it
   refuses synchronously (exit 1, with the reason) when the lane merged onto the trunk has a source conflict or fails
   preflight (lint, ratchet, fmt) or regen drift (`--no-lint` skips), or when GATE_TESTS fail at its tip (`--no-test`
   skips; a pass is recorded per tip and tests).  The wave then only merges, runs preflight and regen, and pushes.
   The paths below are the legacy classes.  A **fast** lane (nothing
   charmc compiles: not charmc/, bootstrap/, ci.sh, tests/charmc/, deps.toml or a std module charmc imports) is
   merged onto the trunk with its fmt/regen drift, runs preflight and GATE_TESTS, and lands alone in minutes;
   master-ci then runs on the trunk and reverts it if it turns RED.  An **optimistic** lane (its charmc change is
   confined to the table in `tools/coord/lane_class.py`: diagnostics, lsp, fmt, tools, CLI, tests, or a small sema
   change outside the type-system core) lands the same way after `./ci.sh --quick --affected` too; the class comes
   from the diff alone.  A **gated** lane enters the queue at
   once (`add` runs no smoke; `--smoke` opts in) and lands in a batch of up to 4 after the fast gate (bootstrap; master-ci runs the full tier).  A
   conflict, a red check, an eviction or a revert logs `NEEDS-AUTHOR <lane> ...` and holds the lane: you (or a fresh
   agent) fix it, rebase, push, and the queue retries it.  You do not gate it yourself, wait for it, or merge
   anything.  Never run `./ci.sh --quick` first, and never amend or edit a branch that is in the queue: a follow-up
   is a new commit, queued again.  A lane the user needs now: `--priority`.  (In an Antigravity swarm: post
   `DONE <branch> <sha> GATE_TESTS="..."`; the shepherd adds it.)
9. Write `scratch/STATE.md` (below), stop your monitors, report once, end.  **Hand back only after your last
   background job has finished and you have read its result**: no "INCOMPLETE, job still running", and never the
   same report a second time when a later job wakes you.

A gate that fails goes to a fresh short agent with the failure and `STATE.md` (skill `charmi-gate-triage`).

## scratch/STATE.md

Written for an agent with no other context; 40 lines at most.

```
# <lane> -- <UTC time>
Branch <branch> @ <sha>, base origin/<trunk> <sha>. Gate: <queued|running|green|failed: one line>.
GATE_TESTS="tests.unit.test_x tests.unit.test_y"

## Done
- <checklist item>: <evidence>

## Left
- <item>: <exact next step: file:line, command to run>

## Traps
- <anything that cost time and would cost the next agent time>
```

## Final report (25 lines at most)

Per checklist item: `done (evidence)` / `not done (reason)`. Then: branch and sha, gate state, bugs found and fixed,
anything recorded in the backlog and why. No narrative of what you tried, no pasted logs (name the log file).

**"Not done" needs a real reason:** the slice that blocks it, by name, or an L size (a redesign, many sites) with
what makes it large.  "Needs a design decision" is not a reason: decide, record the decision
(`./x decision new`), and do it.  Do not overstate: what you did not re-run or re-check, say.

## When to stop early

Hand off (STATE.md + report) rather than push on when: the time box (2 h; 4 h for an XL lane) has passed; the context budget is reached
(~700k Sonnet, ~600k Opus; first finish any build/test already started, and queue only if verified, never untested
work); or the harness says the conversation was summarized. A fresh agent with a 40-line STATE.md is cheaper
than a long one: every turn re-reads the whole conversation.
