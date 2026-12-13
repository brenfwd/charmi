# Lane: charmc2/src/analysis/callgraph (the call graph, components, whole-program checks)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-callgraph (branch rw-callgraph).
Contract: `charmc2/src/analysis/callgraph/TODO.md`.  Specification: 5.x on recursion (`@recursive`, the
bounded-recursion rule and its diagnostic), 7.4 on thread and fiber entries and stack bounds, 10.3 where it
states what the compiler checks about stacks, and `cir/program.charmi` (`Program`, `VTable`, `needs`: what a
function calls, including through views).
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
Your consumers: the other analyses (the order in which summaries are computed: components bottom-up, levels
that can run in parallel through `jobs`), the driver (reachability from the roots: only reachable functions
are emitted), `driver/test` (what a test can reach: the fingerprint that decides whether its verdict is
reused), and the whole-program checks.  Design the incremental form too: what changes in the graph when one
function's body changes, and how levels are recomputed without redoing the whole program.
