# Lane: charmc2/src/backend/abi (calling conventions)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-abi (branch rw-abi).
Contract: `charmc2/src/backend/abi/TODO.md` (and `charmc2/TODO.md`: conventions: `unsafe` only in `base` and
`jobs`, no source file over 1,500 lines, both checked by `./x next lint`).
Implemented below you: `base`, `targets` (`Target`, `CAbi`, red zone, stack alignment), `types` (pool, facts,
`Layouts.layout`, and `abi_class`: the leaves of an aggregate, its eightbytes and float members; that function
was checked only against the platform documents, not against a compiler: you are its first real test, and a
wrong answer there is yours to fix with a test, in `types/layout.charmi` or its split modules).
All three conventions in this lane (System V x86-64, AAPCS64 with Apple's arm64 differences, the WebAssembly C
ABI): they are pure functions of types and target, so nothing needs a machine.
The acceptance says "tested, not assumed": the expected parts come from a real C compiler.  Use the clang of the
repository's vendored LLVM (or one on PATH; the layout lane's `charmc2/src/types/c_layout.py` shows how that
lane found and drove clang 21): for each C signature of the table, compile a caller and a callee to assembly or
LLVM IR for each target triple and derive where each argument and the result travel (argument registers in
order, stack offsets, by-reference copies, the hidden result pointer, `sret`/`byval` attributes).  Write that
derivation as the regeneration script, keep the generated expectations in a fixture file with the C
declaration beside each row, and make the test fail on any difference; the test itself needs no C compiler.
Charmi's own convention: the contract lists its only permitted differences from the C convention.  State the
exact rule (which types are split into registers, up to what size, on every target) in the module doc comment
and probe what the installed compiler does only where a program can observe it (it cannot, except through
`extern`/`@export` boundaries, which use the C convention): the new convention need not equal the old one.
The LIR lane is defining, in parallel, the plain-data shape in which a call lists its parts; the design owner
will send it to you when it is settled: until then your `CallShape` is your own and you say in your report how
it maps.  The run tests of the acceptance (Charmi calls C and back, built with each back end) cannot run yet:
leave that item open in the contract file, do not delete the file, and mark what is done.
There is no turn or context budget: finish the rest of the contract yourself, committing verified work as you go.
