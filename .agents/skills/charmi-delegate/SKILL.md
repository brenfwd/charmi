---
name: charmi-delegate
description: >-
  How to split Charmi work across subagents or swarm workers for throughput per token: when to delegate, which model
  tier, the short brief template, budgets, and what a worker must return. Use before spawning any subagent, worker,
  reviewer or lane, when planning a wave, and when an agent's conversation has grown long.
---

# Delegating Charmi work

## What the numbers say (1,032 past agent sessions, 2026-11)

- Input was 99.9% re-read context: 41 billion cached tokens against 19 million written. **Cost = turns x context
  size**, not what an agent writes.
- The median agent took 68 turns at ~130k tokens of context. The ten most expensive ran 220-2,100 turns at
  300k-575k average: one such agent costs as much as 15-70 median ones.
- 37% of tool output came from results over 10 KB (whole logs, whole docs).

So: many short agents with small contexts, each started from a small brief, beat a few long ones.

## Rules

1. **One landable unit per agent**, sized for under ~100 turns. Split a slice by checklist item groups when it is
   bigger. A unit that needs the same files stays in one agent; do not split what must be understood together.
2. **Fresh agent over long agent.** At a hand-off point (unit landed, gate failed, context summarized, ~150 tool
   calls) the work continues in a new agent from `scratch/STATE.md` (skill `charmi-land`), not in the old one.
3. **The coordinator stays small.** It reads reports and verdict lines, never logs, diffs or source. Anything that
   needs reading goes to a worker that returns a conclusion in under 25 lines.
4. **Searches and log reading go to the cheapest model** and return conclusions (`file:line`, the failing test
   name), not excerpts.
5. **Briefs are short and point at skills.** Do not restate CLAUDE.md or a skill in a brief; name the skill. A
   brief carries only what the worker cannot find: the unit, the checklist path and items, the base sha, reserved
   error codes, traps you already know, and what has been ruled out.
6. **Parallelize independent work in one message**; do not run a worker's task yourself as well.
7. **Reviewers get the diff range and the checklist, not your conclusion**, and report findings as
   `file:line -- defect -- failing scenario`, most severe first, 15 at most.

## Model tiers

| Work | Tier |
|---|---|
| Find usages, count sites, name the failing test in a log | smallest (Haiku-class) |
| Mechanical or well-specified edits, merges and conflicts, codemods, seed cuts, checklist/doc ticks, gate failures with a clear log, reviewers | middle (Sonnet-class) |
| Designing and implementing a language feature, deep compiler bugs (bootstrap mismatch, miscompiles), work a middle-tier attempt failed | strongest (Opus-class) |

In an Antigravity swarm the current model names and the board protocol are in the `charmi-coordinator` skill.

## Brief

Template: [references/brief.md](references/brief.md). Every brief names a `- [ ]` checklist file (run `ls` on the
path first) and the report gives per-item status with evidence.

## What comes back

One report, once, 25 lines at most: per-item status with evidence, branch and sha, `GATE_TESTS`, bugs found and
fixed, what is left (also in `scratch/STATE.md`). An agent that ends its turn to wait for its own background job
has not reported; it continues when woken.
