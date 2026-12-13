# Lane: charmc2/src/analysis/linear (linear values: moves, releases, deferred calls)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-linear (branch rw-linear).
Contract: `charmc2/src/analysis/linear/TODO.md`.  Specification: chapter 4 (4.5 linear types, 4.6 defer and
errdefer and which deferred calls run at which exit, 4.9), chapter 3 on what is linear.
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
You also fill `Defers` (run or skip per deferred occurrence): state the rule that decides it and prove in the
doc comment that it is a function of the path-insensitive facts you compute (or say what more is needed).
