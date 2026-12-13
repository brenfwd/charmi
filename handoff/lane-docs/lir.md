# Lane: charmc2/src/backend/lir, first part (the IR itself)

Rules: /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/pub/rewrite/COMMON.md
Worktree: ~/source/rw-lir (branch rw-lir).
Contract: `charmc2/src/backend/lir/TODO.md` (and `charmc2/TODO.md`: conventions; `charmc2/PLAN.md` section 3,
the native back end, and section 6, the budgets it exists to meet: a rebuild of the compiler in 3 seconds).
This is the machine-independent low-level IR the user asked for by name: "a machine-agnostic IR that's close to
assembly, that lowers to arm64 or x86, also, with easy support for more later".  Three later lanes (the
allocator and frame layout, the x86-64 encoder, the arm64 encoder) will be written against your surface and
your text form before any of them can see the others, and a fourth target must be addable without touching
this directory.  So the design comes first:
1. Write the complete instruction list as the doc comment of the definition module: every instruction with its
   operands, register classes, what it reads and writes, and its exact semantics (including edge cases: shift
   amounts, division by zero and overflow in the non-trapping forms, float min/max and conversions, the
   trapping forms, atomics' orderings, what is undefined); the addressing forms; how calls, parameters and
   results are written in ABI parts without naming a register; the block-local rule for virtual registers;
   what a target must legalize.  Check each choice against BOTH x86-64 and AArch64 (and, on paper, RISC-V 64
   and wasm as the "more later" test): an instruction that only one of them has cheaply needs a stated
   legalization on the other; nothing may assume flags, a fixed register, or two-address form.  Send the list
   to the design owner for confirmation (SendMessage to `main`) before building the parts it puts in doubt.
2. Then: records (16 bytes per instruction, side runs), `Builder`, reader views, `verify`, the text form with
   exact round trip (documented with a complete example), and `eval`, the reference interpreter.
Not in this lane: `lower` from CIR (CIR and `backend/abi` are still being written; a later lane does it).  You
need from the ABI only the SHAPE of a call's parts; define that shape here as plain data (the k-th integer
register argument, the k-th float register argument, a stack argument at an offset, an indirect result
pointer, and the same for results) and say in your report exactly what `backend/abi` must produce.
Implemented below you: `base`, `targets`, `types` (ids and pool; layout is about to land), `diag`, `source`.
Do not delete TODO.md (the lowering remains); mark what is done in it.
There is no turn or context budget: finish this part yourself, committing verified work as you go.
