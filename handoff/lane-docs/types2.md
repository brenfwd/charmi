# Lane: charmc2/src/types, second part (facts, classification, layout)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-types (branch rw-types; first `git merge rewrite`).
Contract: `charmc2/src/types/TODO.md`, including its last section (what is done, what was decided).  The previous
agent's notes: `scratch/STATE.md` in the worktree (language traps that cost it time are at the end: read them).
Your part, in this order:
1. `types/facts.charmi`: the nominal-facts callback and its `Shape` records.  Another lane (text, display,
   mangling) starts from your commit of this module: make it complete for every nominal kind, commit it with its
   tests, then send the design owner one message with the commit id and the surface (10 lines).  Do this first
   and within your first 25 turns.
2. `types/classify.charmi`: the structural classification queries of the contract.
3. `types/layout.charmi`: `layout`, niches, `abi_class`, against `targets.target.Target`; it must agree with
   section 10.4 of the specification and with the installed compiler wherever a program can observe it (sizes,
   alignments, field offsets through reflection, niches through `@size_of(?T)`): probe, and build the acceptance
   tables against C from the platform documents.
Not yours: `types/text`, `types/display`, `types/mangle`, unit products (the other lane).  Do not delete TODO.md;
remove nothing from it; list in your report which of its sentences are now satisfied.
