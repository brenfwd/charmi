# backend/x86_64/: the x86-64 machine

Layer 7.  Depends on: `base`, `targets`, `backend/abi`, `backend/lir`, `backend/native`, `backend/obj` (its relocation
kinds, `obj.kinds.RelocKind`).  Milestone 1.

Implements `native.Machine` for x86-64: the baseline instruction set every x86-64 CPU has (SSE2 for floating
point), plus the features a build enables through `targets.Features` where an instruction needs them.

## Contents

- Done: the register file and its ABI mapping (`registers.charmi`: `Gpr`, `Xmm`, `Size`, `SysV`, `Fixed`).
- Done: the **encoder** (`forms.charmi`, the table of forms; `encode.charmi`, `encode` and its operand types;
  `asm.charmi`, the Intel syntax reader of the test tables).  Relocations come back as `Encoded.reloc` in
  `obj.kinds.RelocKind` terms, label distances as `Encoded.patch`.  No instruction is emitted by pushing raw
  bytes elsewhere; a form part 2 needs and the table lacks is a new row there, with its rows in the test table.
  `endbr64` is in the table; part 2 emits it at function entries when the `ibt` feature (`Feature.Ibt`, off by
  default) is enabled.
- `encode` for every LIR instruction, with the constraints the allocator needs (two-operand forms, the fixed
  registers of multiply-high, divide and variable shifts).
- Trapping arithmetic through the flags and a branch to a per-function trap stub; fused compare-and-branch;
  position-independent addressing of symbols; local-exec thread-locals; the call sequences; jump tables.
- Atomics, the fiber context switch, the stack check and stack probe.
- Prologue and epilogue with a frame pointer always kept (development builds favour debuggers and profilers).

## Invariants

- Only instructions the encoder table describes are emitted, and the table is tested against a reference.
- The code never depends on the host: it is generated the same on any machine.

## Acceptance

- Done: encoder tests (`encode_test.charmi`, `fixtures/encode.tsv`, 683 instructions covering every row of every
  form; `fixtures/encode.py` regenerates the bytes with `llvm-mc`).  Encode speed: 41.6 million instructions per
  second (release), 4.5 million at `-O0`, one core (`bench` in `encode_test.charmi`).
- Every LIR fixture, compiled and executed on an x86-64 host, gives the result of `lir.eval`.
- The run corpus cases of the current milestone pass on x86-64 Linux with this back end.
