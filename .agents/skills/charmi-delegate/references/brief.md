# Brief template

Fill in the angle brackets; delete lines that do not apply. Keep it under 25 lines.

```
You own <lane>: docs/checklists/<file> items <N..M>.  <One sentence: what is true when you are done.>

Worktree <path>, branch <lane>, base origin/master <sha>.
Skills: charmi-nav, charmi-inner-loop, charmi-land<, charmi-language-feature><, charmi-seed> (read each SKILL.md if
your harness does not load it).
Tools (CLAUDE.md table): first call `./x st; ./x todo <checklist> -k <lane>`.  Find with `./x sym|uses|outline|map|doc|d`,
then read a line range; never grep -rn, cat, or page with sed/head/tail.  Name everything you need to look up from
the checklist item, then ONE call: `./x find a b; ./x at f:120 g:88; ./x grep -e x -e y dir --at`.  An exploration needing 8+ lookups goes to a smallest-tier
search agent that returns file:line conclusions.  Build/test/probe only as `./x q check|dev|
test <mods>`, `./x q -- <cmd>`, `./x try`; grep build/q/*.log, never re-run for more output.
Reserved error codes: <codes>.  Decisions: ./x decision new <slug> "Title".
Start at: <file:line or ./x sym NAME -- only if you already know>.
Known traps / ruled out: <...>.
Budget: 2 h wall time, ~100 turns.  If you run out: commit, push, scratch/STATE.md, report.
Done: <post DONE <branch> <sha> GATE_TESTS="..." | ./x land auto in the background>.
Report once, 25 lines at most: per-item status with evidence, branch+sha, GATE_TESTS, bugs fixed, what is left.
```

## Read-only tasks (search, log reading, review)

```
<Question, in one sentence.>  Scope: <paths or log directory>.
Use ./x find | sym | uses | outline | map | doc | d | why, then read a line range; no grep -rn, cat, or sed/head/tail paging.
Answer in at most <10> lines: <the exact shape: file:line list / failing test name + first error line / findings
as file:line -- defect -- scenario>.  No edits, no builds.
```
