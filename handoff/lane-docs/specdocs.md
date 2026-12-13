# Lane: bring the specification up to date with the documentation

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
(rule 1, the clean room, applies fully; you write no compiler code).
Worktree: ~/source/rw-specdocs (branch rw-specdocs).  You edit `docs/spec/` (and a documentation page
only where the page is the one that is wrong), and write one report file.

Why: a new compiler is being written from `docs/spec/` as the source of truth.  The rest of the documentation
was rewritten and checked against the real compiler this week, statement by statement (docs/by-example: 65
pages; docs/std: the library guide; docs/tooling.md; docs/idioms.md; docs/style.md; docs/llms.md;
docs/getting-started.md; docs/lsp.md; docs/bootstrap.md; docs/design/: notes on implemented designs).  The
specification was audited too, but it is older in places.  The owner: "read the updated docs too since those
might be more recent than the spec; update the spec if needed".

Do, chapter by chapter of the specification (2 through 7; chapter 8's implementation-structure parts are being
replaced separately: there, check only its statements about observable behaviour):
1. For each documentation page, extract the statements about the language and the tools' behaviour (a rule, a
   limit, a diagnostic code and when it fires, a default, a syntax form, a method of a built-in type, a flag) and
   find where the specification covers the same thing.
2. Three outcomes per statement: the specification says the same (nothing to do); the specification is silent
   (the feature or rule is missing from it); the two disagree.  For "silent" and "disagree", run a probe program
   with the installed compiler to see what is true (keep probes under .../scratchpad/pub/rewrite/probes-docs/),
   then: add or correct the specification so that it states the true rule, in its own voice and in the section a
   reader would look in; if the documentation page is the wrong one, correct the page; if the compiler's
   behaviour looks like a bug or an accident, change nothing and report it for a decision.
3. Do not restate tutorials in the specification: add the rule, its limits and its diagnostic, not the example.
   Library APIs belong to the library guide; the specification gets only what the language or the compiler
   gives meaning to (the std inventory, `charmc2/inventory/std-contract.md` section 2, lists the library items the
   compiler treats specially: each of those should be findable in the specification).
4. Another lane is resolving the open points listed in `charmc2/inventory/language.md` section 14 and editing
   the specification for them: do not work on those items (read the list first); if you touch a paragraph one
   of them concerns, keep your edit minimal so the two merge.
Output: commits on your branch, one per specification chapter, and
.../scratchpad/pub/rewrite/spec-docs.md: per chapter, a table: statement, the page it came from, outcome, the
probe, the edit; then the list of items that need a decision (with options and your recommendation, five lines
each at most) and the list of documentation pages you corrected.
Verify: `python3 tools/doc_drift.py` prints nothing; `./x q -t 1500 test tests.unit.test_doc_programs
tests.unit.test_docs_drift tests.unit.test_doc_links tests.unit.test_by_example` passes; `./x preflight` passes.
Final answer: at most 20 lines: counts per outcome and chapter, the decisions needed in one line each, the path.
