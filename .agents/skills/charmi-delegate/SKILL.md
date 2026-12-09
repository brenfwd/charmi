---
name: charmi-delegate
description: >-
  How a Charmi agent hands work to another agent in any harness (Claude Code subagents, Antigravity workers): when
  to delegate, the model tier, the brief template, turn and context budgets, what must come back. Use before
  spawning any subagent, worker or reviewer, and when your own conversation has grown long. Running a whole wave
  is charmi-coordinator.
---

# Delegating Charmi work

Cost = turns x context size: nearly all input is the conversation being re-read.  Measured 2026-11-14: before the
`./x` tools a lane agent took 7.2 M input tokens (median), 61 turns at 208k of context, and 67% of all input came
from turns over 200k; after, 2.7 M, 29 turns at 144k.  Many short agents with small contexts, each started from a
small brief, beat a few long ones.  What is left is lookups in runs (31% of a lane's calls are the second-or-later
lookup of a run).

## Rules

1. **One landable unit per agent**, under ~100 turns and 2 h; an XL lane (cross-cutting feature, compiler threading,
   `charmi code fix` work, big codemod) gets ~200 turns and 4 h, and the brief says "XL".  Split a slice by checklist item groups when it is bigger;
   keep together what must be understood together.
2. **Within the context budget:** ~700k tokens Sonnet, ~600k Opus, ~300k Fable.  Hand off rather than grow past it.
   At the budget an agent finishes any build/test already started, then queues (only if verified) or hands off via
   `scratch/STATE.md`; never queue untested work.
3. **Fresh agent over long agent.**  At a hand-off point (unit landed, gate failed, conversation summarized, context
   budget reached) the work continues in a new agent from `scratch/STATE.md` (`charmi-land`).
4. **The delegator stays small.**  It reads reports and verdict lines, never logs, diffs or source; anything that
   needs reading goes to a worker that answers in under 25 lines.
5. **Searches, log reading and explorations of 8+ lookups go to the smallest tier** and return conclusions
   (`file:line`, the failing test's name), not excerpts.
6. **Briefs are short and name skills** instead of restating them.  A brief carries only what the worker cannot
   find: the unit, the checklist path and items, the base sha, reserved error codes, known traps, what has been
   ruled out.  Template: [references/brief.md](references/brief.md).  Run `ls` on the checklist path first.
7. **Parallelize independent work in one message**; do not also do a worker's task yourself.
8. **Reviewers get the diff range (`./x changed BASE`) and the checklist, not your conclusion**, and report
   `file:line -- defect -- failing scenario`, most severe first, 15 at most.

Workspaces (jj): never `jj workspace forget` + `rm` by hand; use `python3 tools/vcs.py -C <main> workspace-remove NAME`
(snapshots, refuses unpushed work).  Before `jj rebase -s X`, check `jj log -r 'X:: & working_copies()'`.

## Model tiers

| Tier | Claude Code | Antigravity (Gemini only) | Work |
|---|---|---|---|
| smallest | Haiku 5.5 | Gemini Flash | find usages, count sites, read a log, explore an area |
| middle | Sonnet 5.5 | Gemini 4 Hydrogen (High) | well-specified edits, tooling, merges and conflicts, codemods, seed cuts, checklist/doc ticks, clear gate failures, reviewers and verifiers |
| strongest | Opus 5.5 | Gemini 4 Argon (Medium) | designing and implementing a language feature, deep compiler bugs (bootstrap mismatch, miscompiles), work a middle-tier attempt failed |
| whole-project analysis | Opus 5.5, high effort | Gemini 4 Carbon (High) | holistic reviews and audits, when the user asks; Fable/Carbon only with the user's explicit permission for the task |

**In Antigravity never pick a Claude model** (its quota there is very small).  Argon and Carbon are several times
slower per turn than Hydrogen and Flash: escalate to them, do not default to them.

## What comes back

One report, once, 25 lines at most: per-item status with evidence, branch and sha, `GATE_TESTS`, bugs found and
fixed, what is left (also in `scratch/STATE.md`).  An agent that ends its turn to wait for its own background job
has not reported; it continues when woken, and hands back only after its last job has finished and been read.  A
report that arrives twice, or says "incomplete, still running", is a brief problem: say so in the next brief.
