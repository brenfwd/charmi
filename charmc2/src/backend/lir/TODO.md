# backend/lir/: the low-level IR of the native back end

Layer 7.  Depends on: `base`, `targets`, `types`, `cir`, `backend/abi`.  Milestone 1.  Surface frozen before
`backend/native`, `backend/x86_64` and `backend/arm64` start.

**What remains is the lowering's speed target (see Acceptance).**  The lowering from CIR is done (`lower` and
the `lower_*` modules; its design is the doc comment of `lower.charmi`).  The IR itself is done: the
definition is the doc comment of `inst.charmi`, the text form is documented in `text.charmi`, and the modules are
`inst` (instructions), `function` (the stored form and its reader), `builder`, `caps` (optional groups),
`verify`, `text` and `read` (the text form), `ops` (the meaning of each computing instruction), `eval` (the
reference interpreter) and `fixture` (functions with data and runs, for the target directories).

LIR is a portable assembly language: what a simple register machine would execute, with no machine named.  A
target is an encoder for it; adding one must not require a change here.  Its purpose is fast, debuggable code for
development builds, not optimized code: release builds go through `backend/llvm`.

## The machine it describes

- **Virtual registers** (`VReg`), unlimited, each with a class: integer of 8, 16, 32 or 64 bits, or floating
  point of 32 or 64 bits.  A 128-bit integer is two 64-bit registers; a vector is lowered to scalars or to a
  stack slot here (full-quality vector code is the LLVM back end's job).
- **Every virtual register is local to one basic block.**  A value that lives across blocks is kept in a stack
  slot by the lowering.  This is the baseline-compiler design: named variables are always in memory, where a
  debugger finds them, and register allocation needs no liveness analysis across blocks.
- **Stack slots**: size and alignment; addressed by `slot + offset`.  The frame is laid out by `backend/native`.
  A slot may carry the description of the variable that lives in it (name, `TypeId`, the range of source
  positions in which it is in scope) for `backend/dwarf`; there is no other debug construct but `pos`.
- **Memory** is explicit: `load` and `store` name a width, an extension and an address; an address is a base
  register, slot, symbol or stack argument area, an optional index register with a scale of 1, 2, 4 or 8, and a
  constant displacement.  Targets that lack a form legalize it.
- **No flags.**  Comparison is fused with its use: `cmp_branch(cond, a, b, then, else)`, `cmp_set(cond, a, b)`,
  `select(cond, a, b, x, y)`, `cmp_trap(cond, a, b, site)`.  Checked arithmetic is one instruction that traps
  on overflow (`add_trap`, `sub_trap`, `mul_trap`, `neg_trap`, signed or unsigned), so each target uses its own
  cheapest sequence.
- **Traps** know nothing of operators or messages: a function has a table of trap sites, each a read-only
  message (a symbol the lowering makes: the full bytes the program prints, specification 10.3) and its length.
  An encoder's stub for a site passes both to the one routine named `inst.TRAP_ROUTINE`, which `backend/native`
  emits once per program.  Nothing depends on `pos` markers.
- **Calls** are explicit about the ABI but not about registers: a call lists its arguments as ABI parts
  (`backend/abi/parts.charmi`: the k-th integer register argument, the k-th float register argument, a stack
  argument at an offset, a dedicated result-pointer register) and its results likewise.  Which machine register
  is "the k-th" is the target's knowledge.  Function entry receives parameters the same way.
- **Required and optional instructions.**  An encoder never emits a hidden call.  The instruction list says
  which instructions every target encodes and which belong to an optional group (`caps.Capability`), with the
  expansion of each group into required instructions (or, for `fma`, a call of the C library); the shared
  legalizer of `backend/native` applies them for the groups a target does not declare, and
  `verify(ctx, function, capabilities)` checks the result.

## Instructions (complete list in `inst.charmi`; additions go through the design owner)

Constants and moves: integer and float constants, `addr` (symbol, slot and computed addresses), thread-local
address, move, sign and zero extension, truncation, integer-float conversions (strict and saturating), float
widening and narrowing, bit casts.
Integer: add, sub, mul, the unsigned high multiply, signed and unsigned divide and remainder, and, or, xor, shifts,
rotate, negate, not, count leading and trailing zeros, population count, byte swap; add-with-carry and
subtract-with-borrow for wide integers (two results); the trapping forms and `cmp_trap`.
Floating point: add, sub, mul, div, negate, absolute value, square root, fused multiply-add, comparisons, min and
max with the language's semantics.
Memory: load, store, block copy (no overlap), block fill (constant or register length).
Atomics: load, store, read-modify-write (exchange and fetch-and-op), compare-exchange (two results), each with
an ordering; fence.
Control: jump, `cmp_branch`, jump table switch, return, trap (at a site), unreachable.
Calls: direct, indirect, and the context switch that fibers need.
Stack: the bounded-recursion check.
Start-up (specification 10.1 `start`, `x86`): the entry `trampoline`; `cpuid` and `xgetbv` (group `cpuid`, x86 only).  (The stack probe for large frames is `backend/native`'s: it knows the frame.)
Debug: a source position marker.

Each instruction is one 16-byte record in a flat array, with side runs for call parts, branch targets and
operands past the third.

## Lowering from CIR (`lir/lower`) (done)

One pass per function, in block order, reading the CIR function with its `Proofs` and `Defers` tables:
- a CIR local becomes a stack slot unless it is marked as a non-addressed scalar temporary that lives within one
  block, which becomes a virtual register;
- an operation whose obligation is proven lowers to the plain instruction, an unproven overflow obligation to the
  trapping one; an obligation that had to be proven and was not never reaches the back end;
- aggregates are moved by block copy; fields by offset from `types.layout`;
- a `Deferred` that the analysis resolved to "run" lowers to its call, one resolved to "skip" to nothing;
- calls follow `backend/abi`: the lowering reads the richer description that directory keeps and does with
  ordinary instructions what a convention asks (extension of narrow arguments, the width of stack arguments,
  aggregates in the `out` area, copies passed by address); LIR's parts carry registers only;
- each trap site's message is a read-only data object the lowering makes.

## Surface

- Done: `Function`, `Builder`, reader views (`Function.inst` gives an `Inst`), `verify`, and a **text form**
  with exact round trip, documented in the text module with a complete example.
- Done: `eval`, a small reference interpreter of LIR (integers, floats, memory in a byte array, calls to other
  LIR functions and to a table of host functions, traps, context switches), and `fixture`, the file format in
  which the target directories' tests give functions, data and runs.
- Done: `lower(ctx, env, function, proofs, defers) Stop!Lowered`: `Env` is the types, the layouts and the
  driver-filled `Names` table (function symbols and linkage, frozen objects, method tables), read-only;
  `Lowered` is the function, its trap sites (span and `backend.abi.runtime.TrapKind`) and the data objects it
  names (`Data`: a thread-local or process word, its own or a shared state word, specification 10.1 `rt`).
- Open: an `Env` cannot be captured by a pool job yet: a job closure capturing `&cir.types.Types` is refused
  (C0005 "a job's closure must be Send"; its `facts` is a `dyn Nominals` view), while `&Layouts`, `&Names` and
  `&Program` are accepted.  `Types` (or the `Nominals` view) needs to be `Send`/`Sync` before a driver lowers in
  parallel jobs.
- Done: the start-up intrinsics (`rt.*`, `start.*`, `x86.cpuid`, `x86.xgetbv`), as LIR's `trampoline`,
  `cpuid`, `xgetbv`, `linker` symbols and shared `Data` (`Lowered.data`).
- Done: the process and CPU intrinsics (`bench.*`, `sys.*`, `arch.cpu_has`, `x86.pshufb`, `x86.crc32c`,
  `aarch64.tbl1`, `aarch64.crc32`): `lower_system`, `lower_machine`, `lower_vec` (`fixtures/lower/machine.cir`, its
  run lines under `eval` agree with the interpreter).  `sys.c_layout` stores its constants at each use (LIR data
  has no initial contents).
- Unimplemented: a trapping 128-bit product; a 128-bit division or shift whose obligation a fixture leaves to a trap.

## Invariants

- Nothing in this directory names a machine register, an instruction encoding or an object format.
- Lowering is linear in the size of the function and allocates only in the job's arena.
- The same CIR and tables give the same LIR bytes on every host.

## Acceptance

- Done: round trip of the text form (`fixtures/text/`); verifier and reader fuzz targets (`read.charmi`); the
  verifier refuses each of `fixtures/verify/rejects.lir` for its rule; the reader refuses each text of
  `fixtures/text/refused.txt` with its reason.
- Done: size test for the instruction record (16 bytes).
- Done: `eval` passes `fixtures/eval/basic.lir`, and every optional instruction ends as its expansion does
  (`fixtures/eval/expansions.lir`, 153 runs made of both).
- Done: every function of every CIR fixture (cir, analysis, interp, and this directory's
  `fixtures/lower/conversions.cir`: 301) lowers and verifies, 65 refused by the CIR verifier (`lower_suite_test`).
  Under `eval` the lowered code agrees with the CIR interpreter on results and trap kinds
  (`backend/crossrun/runs_test.charmi`): 108 run lines, 331 calls of fixture functions with integer and bool
  parameters, and the calls of generated programs (`lower_gen_test`: integers, floats, vectors, shifts past
  the width, division, calls, array reads and writes); every obligation is left to a trap there.  The calls of
  the generated programs give the same again on the processor, compiled for x86-64 (`crossrun.native_test`).
  Memory effects are compared through results only.
- Partial: lowering speed recorded (`lower_speed_test.charmi`, `charmc bench src/backend/lir/lower_speed_test.charmi`, release,
  100,000 generated CIR instructions, proofs and decisions made beforehand): 92-102 ms median per 100,000
  under a load of 8-16 on 16 vCPUs, minimum 41.6-53.8 ms (1.9-2.4 million a second).  The target, at least 2
  million CIR instructions per second on one core, is met by the best samples only; per-function setup (the
  type and call-shape caches are per function) is the first place to look.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`charmc2/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "lir.lower: a 128-bit division or shift checked by a trap": not handled yet (lower_wide); owner: `backend/lir`.
- "lir.lower: a 128-bit product that traps": not handled yet (lower_wide); owner: `backend/lir`.
- "lir.lower: an enum's number as a 128-bit integer": not handled yet (lower_wide); owner: `backend/lir`.
- "the native back end for a target with 32-bit pointers": not handled yet (lower); owner: `backend/lir`.
- "lir.lower: a checked 128-bit division or remainder": not handled yet (`lower_wide.int_op`); owner: `backend/lir`.
