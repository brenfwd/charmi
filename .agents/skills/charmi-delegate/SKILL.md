---
name: charmi-delegate
description: >-
  How any Charmi agent hands work to another agent, in any harness (Claude Code subagents, Antigravity workers): when
  to delegate, model tiers (Claude and Gemini names), the short brief template, turn and context budgets, and what
  must come back. Use before spawning any subagent, worker or reviewer, and when your own conversation has grown
  long. Running a whole wave (integration, gates, cleanup, quota) is the charmi-coordinator skill.
---

# Delegating Charmi work

This skill is the unit operation: one agent giving one piece of work to another, cheaply.  It applies to every
agent, including a lane agent spawning a search helper.  `charmi-coordinator` is the role built on top of it: the
one agent that runs a wave of lanes (swarm roster, board protocol, integration branch, gates, landing, seed
refresh, cleanup, quota) and holds the user's standing preferences.  A coordinator uses both; everyone else only
this one.

## What the numbers say (measured 2026-11-14)

| | Claude Code (885 agents) | Antigravity (76 agents) |
|---|---|---|
| Input tokens | 16.8 billion, 97% cache re-reads | 0.95 billion, 93% cache re-reads |
| Context per generation, mean / p90 | 210k / 398k | 123k / 222k (window capped at 256k) |
| Generations per agent, median / max | 58 / 2,070 | 56 / 699 |
| Share of input from generations over 200k context | 68% | 33% |
| Tool calls per generation | 1.3 (75% make one or none) | 1.7 |
| Input tokens per checklist item ticked (rough) | ~9.6 million | ~5.2 million |

- **Cost = turns x context size.**  Nearly all input is the conversation being re-read.
- **Large contexts are where the tokens go**, not long agents as such: both harnesses run the same number of
  turns per agent, but Claude Code's 1M window let contexts grow to 400k-785k.  Antigravity's 256k cap is most of
  why it used about half the input per unit of work.
- 35% of Claude Code's tool output came from results over 10 KB (whole logs, whole docs); `sed -n` paging was 40%
  of all shell output and `grep -n` 14%.

So: many short agents with small contexts, each started from a small brief, beat a few long ones.

After the `./x` tools and the hooks (lane agents started after 2026-11-14 12:00 UTC, 101 of them, against the 868
before): input per agent 7.2 M -> 2.7 M (median), context per turn 208k -> 144k (mean), turns per agent 61 -> 29,
share of input from turns over 200k 67% -> 32%. Part of that is smaller briefs. What is left is lookups in runs:
48% of a lane's calls are read-only lookups and 31% of all calls are the second-or-later lookup of a consecutive
run, so name what you need first and ask for it in one call, and give an exploration of eight or more lookups to
a smallest-tier search agent.

## Rules

1. **One landable unit per agent**, sized for under ~100 turns. Split a slice by checklist item groups when it is
   bigger. A unit that needs the same files stays in one agent; do not split what must be understood together.
2. **Keep the context under ~200k tokens.**  In Claude Code, lane agents do not need the 1M-token window: hand
   off before it fills rather than growing into it.
3. **Fresh agent over long agent.** At a hand-off point (unit landed, gate failed, context summarized, ~150 tool
   calls) the work continues in a new agent from `scratch/STATE.md` (skill `charmi-land`), not in the old one.
4. **The coordinator stays small.** It reads reports and verdict lines, never logs, diffs or source. Anything that
   needs reading goes to a worker that returns a conclusion in under 25 lines.
5. **Searches and log reading go to the cheapest model** and return conclusions (`file:line`, the failing test
   name), not excerpts.
6. **Briefs are short and point at skills.** Do not restate CLAUDE.md or a skill in a brief; name the skill. A
   brief carries only what the worker cannot find: the unit, the checklist path and items, the base sha, reserved
   error codes, traps you already know, and what has been ruled out.
7. **Parallelize independent work in one message**; do not run a worker's task yourself as well.
8. **Reviewers get the diff range and the checklist, not your conclusion**, and report findings as
   `file:line -- defect -- failing scenario`, most severe first, 15 at most.

## Model tiers

| Tier | Claude Code | Antigravity (Gemini only) | Work |
|---|---|---|---|
| smallest | Haiku 5.5 | Gemini Flash | find usages, count sites, name the failing test in a log |
| middle | Sonnet 5.5 | Gemini 4 Hydrogen (High) | mechanical or well-specified edits, merges and conflicts, codemods, seed cuts, checklist/doc ticks, gate failures with a clear log, reviewers and verifiers |
| strongest | Opus 5.5 | Gemini 4 Argon (Medium) | designing and implementing a language feature, deep compiler bugs (bootstrap mismatch, miscompiles), work a middle-tier attempt failed |
| whole-project analysis | Opus 5.5, high effort | Gemini 4 Carbon (High) | holistic reviews and audits, asked for by the user |

**In Antigravity never pick a Claude model**, although the picker offers them: their quota there is very small.
Claude models are used through Claude Code only.  Argon and Carbon are slow (measured 15-33 output tokens/s
against ~105 for Hydrogen and Flash): escalate to them, do not default to them.

## Brief

Template: [references/brief.md](references/brief.md). Every brief names a `- [ ]` checklist file (run `ls` on the
path first) and the report gives per-item status with evidence.

## What comes back

One report, once, 25 lines at most: per-item status with evidence, branch and sha, `GATE_TESTS`, bugs found and
fixed, what is left (also in `scratch/STATE.md`). An agent that ends its turn to wait for its own background job
has not reported; it continues when woken.
