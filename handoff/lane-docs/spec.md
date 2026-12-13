# Lane: the specification desk (open points of the language inventory)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
(rule 1, the clean room, applies to you fully; rules 3-5 about code do not: you write no compiler code).
Worktree: ~/source/rw-spec (branch rw-spec).  You edit only `docs/spec/` and write one report file.

`charmc2/inventory/language.md` section 14 lists 37 open points of the specification (silent, ambiguous or
contradictory places), and its summary lists more as UNKNOWN; `charmc2/inventory/std-contract.md` and
`charmc2/inventory/tests.md` end with their own UNKNOWN lists.  The implementers of the new compiler may not
guess at any of these.  For each one:
1. Find out what the language actually does, by observation: write a small program, run it with the installed
   compiler (`./x run -- ~/source/cp-next/build/bin/charmc run FILE`, or `check`, `test`, `explain`),
   and read `std/`, `docs/` and `tests/` for how the feature is used and documented.  Keep each probe program
   under .../scratchpad/pub/rewrite/probes/ named after the open point.
2. Classify it: (a) the behaviour is clear and reasonable: propose the exact sentence(s) to add or change in
   `docs/spec/`, and make that edit; (b) the specification contradicts the behaviour and the specification is
   right by its own intent (the compiler has a bug): do not edit; report it; (c) the behaviour looks like an
   accident, or a real design decision is needed: do not edit; write the options with a recommendation.
3. Keep the specification's voice and structure; each edit is minimal and placed where a reader would look.
Output: the edits committed on your branch (one commit per chapter), and
.../scratchpad/pub/rewrite/spec-desk.md: a table of every open point: id, class (a/b/c), what was observed (the
probe file), the edit made or the decision needed.  Class (c) items are for the design owner: put them first,
each with options and your recommendation in at most five lines.
Verify: `python3 tools/doc_drift.py` prints nothing; `./x q -t 900 test tests.unit.test_doc_programs
tests.unit.test_docs_drift tests.unit.test_doc_links` passes; `./x preflight` passes.
Final answer: at most 20 lines: counts per class, the class (c) list in one line each, the report's path.
