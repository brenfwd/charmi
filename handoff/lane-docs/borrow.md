# Lane: charmc2/src/analysis/borrow (references, loans, escapes)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-borrow (branch rw-borrow).
Contract: `charmc2/src/analysis/borrow/TODO.md`.  Specification: chapter 4 (4.1-4.4 borrowing rules, two-phase
argument borrows, constant borrows, what may be stored where, 4.8 if present), the `@noescape` and promise
rules, 7.1 raw pointers (no loans).
Read `charmc2/src/analysis/TODO.md` (how the analyses fit: summaries bottom-up over call-graph components, the
side tables `Proofs` and `Defers`, CIR never changed) and `analysis/flow/flow.charmi`'s doc comment: the graph,
dominators, loops, the move-path tree (`Paths`), `Problem(Fact)` with one transfer method per instruction kind,
`AccessProblem` for clients that only need reads, writes, moves and borrows, `Solution` and `Cursor`.  CIR is
`cir/inst.charmi` (its doc comment lists every instruction, operand tag, projection and obligation).  The
interpreter (`interp/`, in progress) will run every fixture you accept; you do not depend on it.
Design first, in the module doc comment, and send it to the design owner for confirmation before building:
the lattice and the fact representation (bit sets over what, sized how), the transfer rule of every
instruction kind stated as a table, what the function SUMMARY holds and how a call applies a callee's
summary (so that a function is analyzed once and its callers do not re-read its body), what is reported with
which code and at which position, and the cost bound.  Every rule cites the sentence of the specification it
implements; where the specification is silent or ambiguous, probe the installed compiler as a black box with a
small program and, if it is still unclear, ask.  Tests are CIR text fixtures (accepting and rejecting), plus,
for each diagnostic code you own, the corpus cases under `tests/reject` that expect it: list which of them you
can already express as CIR by hand and which need the front end.
Lanes writing the new compiler have met borrow diagnostics of the installed compiler that they judged false
positives (a slice field in a long-lived struct; results tied to reference arguments; a view struct holding a
reference beside a context).  You are not asked to change the rules, but for each such shape say in your
design whether the specification requires the rejection; list the ones it does not as candidates for the
design owner.
A finding from the lane that integrated the new tree, which your design must address explicitly: in the
installed compiler a call through a view (`dyn`) takes its keep/return summary from the implementations
PRESENT IN THE COMPILED PROGRAM, unless the interface member is annotated (`@noescape` on a parameter of the
member; an implementation that violates the annotation is its own diagnostic).  So whether a caller compiles
can depend on which other types in the program implement an interface.  Programs accepted today must stay
accepted, so reproduce the accepted set; but say in your design (1) exactly what the specification says about
it, (2) what the summary of an interface member is in your analysis and what it depends on (so that the
engine can record the dependency: adding an implementation must re-check the callers and nothing else), and
(3) whether a modular rule (the interface member's declared contract only) could replace it after the old
compiler is gone, and what it would reject that is accepted today: list that for the design owner.
