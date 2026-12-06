# Brief template

Fill in the angle brackets; delete lines that do not apply.  Keep it under 20 lines: CLAUDE.md and the skills carry
the rules, the brief carries only what is particular to this unit.

```
You own <lane>: docs/checklists/<file> items <N..M>.  <One sentence: what is true when you are done.>

Worktree <path>, branch <lane>, base origin/<trunk> <sha>.
<jj checkout: workspace <repo>-ws-<lane> (`python3 tools/vcs.py worktree-add`), bookmark <lane>; describe first
(`jj describe -m "<intent>"`), one workspace per agent, conflicts are resolved in place, never aborted (skill jj).>
Skills: charmi-nav, charmi-inner-loop, charmi-land<, charmi-language-feature><, charmi-seed> (read each SKILL.md if
your harness does not load it).  First call: `./x st; ./x todo <checklist> -k <lane>`.  Then name everything you
need and look it up in ONE call (`./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`).
Reserved error codes: <codes>.  Decisions: ./x decision new <slug> "Title"; decide open design questions yourself and
record them.  A deferred item names its blocking slice or an L size; "needs a decision" is not a reason.
Start at: <file:line or ./x find NAME -- only if you already know>.
Known traps / ruled out: <...>.
Budget: 2 h wall time, ~100 turns (XL lane: 4 h, ~200 turns), context ~700k (Sonnet) / ~600k (Opus).  At the budget finish started builds/tests, queue only if verified, else commit, push, scratch/STATE.md, report.
Done: push, then `./x queue add <branch> --tests "<GATE_TESTS>"` (the queue lands it: fast or gated).
Limitation claims ("Charmi can't X") need a `./x try` probe or spec/decision cite before they shape an API or report.
Report once, 25 lines at most: per-item status with evidence, branch+sha, GATE_TESTS, bugs fixed, what is left; limitation claims cite their probe.
```

## Read-only tasks (search, log reading, review)

```
<Question, in one sentence.>  Scope: <paths or log directory>.
Use ./x find | at | grep | outline | map | doc | d | why | changed; never cat, sed -n or grep -rn.  No edits, no builds.
Answer in at most <10> lines: <the exact shape: file:line list / failing test name + first error line / findings
as file:line -- defect -- scenario>.
```
