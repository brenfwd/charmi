# Lane: charmc2/src/sema/builtin (the tables of builtins, built-in methods and intrinsics)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md (read all of it, including the section added 2026-12-15).
Worktree: ~/source/rw-builtin (branch rw-builtin).
Contract: `charmc2/src/sema/builtin/TODO.md` (including its last bullets: `std.target`'s enums; the intrinsic
table checked one to one against section 10.1 of the specification).
Sources of truth: specification chapters 3 (built-in methods of numbers, vectors, slices, options), 6.1 and
10.2 (the `@` builtins and attributes), 10.1 (every `@intrinsic` name std declares: signature, semantics,
compile-time rule), and `cir/inst.charmi` + `cir/builtin.charmi` (the `IntrinsicOp` each run-time intrinsic
lowers to; that reconciliation was done there: reuse it, do not redo it differently).
This directory is tables and nothing else: data that the stages index.  The completeness tests are the point:
every `@intrinsic` name in `std/` has a row (a test walks std's declarations through `syntax/`), every `@`
builtin and attribute the specification names has a row, every row names where the specification defines it,
and every run-time row names its `IntrinsicOp` or documented lowering.  Where the installed compiler accepts
or refuses something the specification does not say (arity, argument kinds, the diagnostic code), probe it
and record the answer in the row.
