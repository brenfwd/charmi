# Lane: charmc2/src/analysis/ranges (integer ranges, the proofs of chapter 5)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-ranges (branch rw-ranges).
Contract: `charmc2/src/analysis/ranges/TODO.md`.  Specification: chapter 5 whole (what must be proven, what may
trap, `Range` types, the refinement rules a program can rely on: these are language rules, so which facts the
analysis derives is observable: a program that compiles must keep compiling), sections on `@no_trap`.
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
You fill `Proofs` (proven, traps, reported per obligation).  The set of programs accepted is part of the
language: for each refinement rule of chapter 5 write the accepting and the rejecting fixture, and probe the
installed compiler on boundary cases (loop counters, `len` relations between slices, arithmetic on ranges,
narrowing after `is` and comparisons, across calls through summaries); a case the installed compiler accepts
and the specification does not promise is listed for the design owner, and accepted by you all the same.
Narrowing after widening is yours (through `Cursor` replay); if you need it inside the solver, ask.
