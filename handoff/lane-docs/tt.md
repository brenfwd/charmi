# Lane: charmc2/src/sema/tt (the typed tree) and charmc2/src/sema/queries (the query declarations)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-tt (branch rw-tt).
Contracts: `charmc2/src/sema/tt/TODO.md` and `charmc2/src/sema/queries/TODO.md`; read `charmc2/src/sema/TODO.md`
whole first (the stage list, the closed list of queries, and its last section, decided with the query engine),
and `sema/query/engine.charmi` + `decl.charmi` (what a declaration type must provide).
These two directories are the vocabulary every semantic stage is written in; about fifteen lanes will code
against them at once, so the design comes first and is confirmed before anything is built:
1. `tt`: the typed tree a body job builds and throws away: node kinds (complete list, with what each records:
   its type, its resolved target, the conversion applied, the place or value category), the 20-byte node, how
   patterns, closures and macro expansions appear, what `lower` needs from it to write CIR without asking
   anything again, and what tools (`hover`, `definition`, inlay hints) read from it.  Derive it from chapters
   2-6 of the specification and from `cir/inst.charmi` (the target of lowering).
2. `queries`: for each query of the closed list: `Key`, `Result`, what the result means, what it may read,
   `STORE`, what its `fingerprint` covers, what `recover` returns in a cycle; and `Host`.  State for each how
   it serves the incremental budgets (what an edit to one function body invalidates).
Send both designs (the two module doc comments) to the design owner; build the records, builders, views and
the declarations after confirmation.  `index/` is being designed in parallel by another lane: you need from it
only `DeclId` (in `base.decl`) and the fact that a declaration has a kind and a syntax node; ask the design
owner for anything more.
