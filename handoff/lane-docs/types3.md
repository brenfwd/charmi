# Lane: charmc2/src/types, third part (text form, display, mangling, unit products)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-types3 (branch rw-types3).
Contract: `charmc2/src/types/TODO.md`, including its last section (what is done, what was decided).
`types/key`, `types/pool`, `types/kit`, `base/decl` and `types/facts` (the nominal-facts callback) exist: read
their doc comments.  Another lane is writing `types/classify` and `types/layout` in parallel: do not touch those
files or `facts.charmi` (ask the design owner if the callback lacks something).
Your part, in this order:
1. `types/text.charmi`: the grammar (documented in the module's doc comment), print and parse of types, values,
   nominal definition items and function references, and `Defs`, the table the parser builds that implements
   the facts callback.  The cir lane embeds this form in its own and codes against a seam until you land: once
   the surface is stable, send the design owner the module paths and signatures (15 lines).
2. `types/display.charmi`: the diagnostic spelling; reproduce the installed compiler's (probe a dozen shapes:
   nested generics, function types, slices of options, error unions, views, tuples, closures, ranges, units);
   list shapes whose installed spelling you think is poor rather than improving them silently.
3. `types/mangle.charmi` with `demangle` (requirements in the contract; first search `tests/`, `std/`, `tools/`
   with explicit paths for symbol names that expected outputs pin).
4. Unit products, last; if time runs out it is the one named open item.
Do not delete TODO.md; list in your report which of its sentences are now satisfied.
There is no turn or context budget: finish your whole part yourself, committing verified work as you go.
`types.facts` as committed (dec752e09): `Nominals` interface (`shape`, `marks`), `Shape` (Struct, Enum, Union,
Interface, ErrorSet, Distinct, Closure, Opaque), `Marks`, and `Table` (`define`, `shape`, `marks`), which
satisfies `Nominals`: your `Defs` is that table plus a parser.  A structural `SelfType` key (text spelling
`Self`, only inside an interface's member signatures) is being added to `types.key` by the other lane: merge
branch `rw-types` when the design owner tells you it is committed.
