# Brief template

Fill in the angle brackets; delete lines that do not apply. Keep it under 25 lines.

```
You own <lane>: docs/checklists/<file> items <N..M>.  <One sentence: what is true when you are done.>

Worktree <path>, branch <lane>, base origin/master <sha>.
Skills: charmi-nav (find code/docs: do not page through files), charmi-inner-loop (./x q check|dev|test),
charmi-land (pre-gate checks, STATE.md, report)<, charmi-language-feature><, charmi-seed>.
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
Use ./x map | outline | sym | doc | d | why; do not read whole files or logs.
Answer in at most <10> lines: <the exact shape: file:line list / failing test name + first error line / findings
as file:line -- defect -- scenario>.  No edits, no builds.
```
