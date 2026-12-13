# Lane: scaffolding of the new compiler's package

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-scaffold (branch rw-scaffold).
Contract: `charmc2/TODO.md`, section "Scaffolding (milestone 0, before any directory)".  Implement every bullet of
that section.  You are infrastructure, so two extra permissions: you may edit `tools/xcli` (for the `./x next`
commands), `ci.sh` and the test harness under `tests/` where the contract requires it; and to produce
`charmc2/data/codes.tsv` and `charmc2/explain/` you may read `charmc/explain/` and print the installed compiler's
code table through its command line (`charmc explain`, or the listing command `charmc help` names); if the only
source of the table is a file under `charmc/src/`, do not read it: ask the design owner, who will hand you the
table as data.
Notes: the corpus runner already accepts another compiler (`tests/run_tests.py --compiler`, the `CHARMC`
variable; `charmc2/inventory/tests.md` section 3 lists every place that assumes the old compiler's paths).
`./x next corpus` must cope with a compiler that does not exist yet or rejects everything: it then reports every
case as not yet supported, without failing.  The main module may print "not implemented" for every command for
now; `cli/` replaces it later.  Do not delete `charmc2/TODO.md` (its other sections stay until the end): remove
only the "Scaffolding" section's bullets that you completed, leaving a one-line note of the commands that exist.
Acceptance: `./x next check` and `./x next build` succeed on the stub; `./x next test` runs zero tests and exits
0; `./x next corpus -k hello` reports its counts; the two tests (`charmc2/tests/layers`, `charmc2/tests/clean`)
pass and each fails when you plant a violation (show both in your report, then remove the plants); `./x help`
lists the new commands and the `./x` help golden test still passes; the CI stage runs.
