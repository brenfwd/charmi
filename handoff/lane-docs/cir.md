# Lane: charmc2/src/cir

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-cir (branch rw-cir).
Contract: `charmc2/src/cir/TODO.md` (and `charmc2/TODO.md`: the conventions, the decided differences).
`base/` is implemented: read its modules' doc comments.  Directories you depend on that are being written in
parallel (`source`, `diag`, `target`): use only what their contracts' "Surface" sections promise; where you
need one before it exists, write against the promised surface behind a small fake in your tests and say so.
This directory is one of the three representations the whole compiler is built on.  Other lanes will write
fixtures in its text form and code against its reader views before anything can produce it from source, so:
get the surface right first, document the text form completely in the module that implements it, and treat any
doubt about the representation as a question for the design owner rather than a local choice.
`types/` is being written in parallel by another lane: you need `TypeId`, `ValueId`, the type-kind queries and
`layout` only through their promised surface; coordinate nothing with that lane directly, ask the design owner.
Before coding, write the complete instruction list with each instruction's operands and typing rule as the
doc comment of the definition module, derived from your contract, chapters 3-5 and section 8.2 of the
specification, and `docs/spec/10-compiler-and-standard-library.md` if it exists by then (the intrinsics), and
send the list to the design owner for confirmation; start the builder, reader and text form only for the parts
that list does not put in doubt.
