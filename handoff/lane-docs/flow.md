# Lane: charmc2/src/analysis/flow (the shared flow analysis and the dataflow solver)

Worktree: ~/source/rw-flow (branch rw-flow).  Contract: `charmc2/src/analysis/flow/TODO.md`; read `charmc2/src/analysis/TODO.md` and skim the contracts of `analysis/linear`, `borrow`, `ranges`, `callgraph` (your clients, written after you: your surface must serve all of them).
Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Conventions (`charmc2/TODO.md`): `unsafe` only in `base` and `jobs`; no hand-written source file over 1,500
lines; both checked by `./x next lint`.  There is no turn or context budget: finish the contract yourself,
committing verified work as you go.  Send design questions to the design owner (SendMessage to `main`), batched,
and keep working on what they do not block.
Language traps earlier lanes met: `package`, `union`, `type`, `linear` are keywords; `.{ .. }` does not exist
(name the struct in a literal); a line beginning with `.Variant(` continues the statement above; safe code may
not recurse (use work lists, or `@recursive` with a bound); `pub(test)` items are usable only inside `test`
blocks; a `Ctx` is linear; a struct holding `&T` beside a `Ctx` keeps `T` borrowed for the session (pass the
big thing as its own parameter); a method named `name` on a type breaks `expect a == b` on it.
Implemented below you and complete: `base` (ids, `BitSet`, tables, `Ctx`), `cir` (read `cir/inst.charmi`'s doc
comment, `cir/func` for the reader views and places with `is_prefix`, `cir/side` for `Proofs` and `Defers`,
`cir/text` and `cir/parse` for fixtures as text).
Design first, in the module doc comment, and send it for confirmation before building: the control-flow facts
you compute once per function and share (orders, dominators or what replaces them, loops), the move-path or
place representation the clients index their bit sets by, the solver's interface (forward and backward, the
lattice a client supplies, how transfer functions are stated per instruction so that a client cannot forget a
kind: an exhaustive `match` that fails to compile when CIR gains an instruction), its cost model (linear in
practice; state the bound), and how a client reads results at a program point without re-running.  Tests are
CIR text fixtures; include reducible and irreducible graphs and functions of 100,000 instructions for the cost.
