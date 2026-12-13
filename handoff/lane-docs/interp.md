# Lane: charmc2/src/interp (the interpreter over CIR)

Worktree: ~/source/rw-interp (branch rw-interp).  Contract: `charmc2/src/interp/TODO.md`.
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
Implemented below you and complete: `base`, `source`, `diag`, `targets`, `types` (pool, facts, classify,
`Layouts`, text with `Defs`, display), `cir` (read `cir/inst.charmi`'s doc comment: it is the complete list of
what you execute, with typing rules and obligations; `cir/text` and `cir/parse` give you fixtures as text;
`cir/side` has `Proofs`, `Defers` and `executed`, the walk that yields only what runs).
Specification: chapter 6 (compile-time evaluation: what it may and may not do, the limits), chapter 5 (what
traps and what must be proven), section 10.1 (each intrinsic's semantics and whether it runs at compile time)
and 10.4 (layouts).
This interpreter is two things at once: the compile-time evaluator of the language (through the `Host`
interface, so that it knows nothing of sema) and the reference semantics of CIR that every later stage is
tested against (the LIR lane's `eval` and both back ends are checked differentially against you).  So its
behaviour on every instruction, including traps and the result of every intrinsic at the edges, must be exact
and stated; where the specification leaves a case open, ask.
Design first, in the module doc comment, and send it for confirmation before building the parts it puts in
doubt: the value and memory model (how a frame's locals, aggregates, pointers into frozen and live memory,
uninitialized bytes and provenance are represented; how a result becomes an interned `ValueId`, including
pointers and slices into memory that must be frozen), the `Host` interface in full, how limits are counted so
that they are a function of the program and not of the implementation (steps, memory, depth), and how the
performance target of the contract is met (what is pre-decoded, what a call costs).
Tests are CIR text fixtures in `fixtures/`, read and run by `test` blocks.
