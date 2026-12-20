# backend/arm64/: the arm64 machine

Layer 7.  Depends on: `base`, `targets`, `backend/abi`, `backend/lir`, `backend/native`, `backend/obj` (its relocation
kinds, `obj.kinds.RelocKind`).  Milestone 5.

Implements `native.Machine` for AArch64 (ARMv8.0-A baseline; later features only where `targets.Features` enables
them), for Linux and macOS.  It is written after `x86_64/` and must not need a change to `lir/` or `native/`: if
it does, that is a design question.

## Contents

- The register file and its ABI mappings: AAPCS64, and Apple's variant (argument packing on the stack, variadic
  arguments on the stack, the reserved platform register).
- A typed **encoder** for the fixed 32-bit instruction formats used.
- `encode` for every LIR instruction: immediates materialized by the shortest move sequence; addressing modes
  legalized (scaled and unscaled offsets, register offsets); compare-and-branch forms; conditional select.
- Trapping arithmetic with the flag-setting forms; multiply overflow by comparing the high half.
- Symbol addresses through page-relative pairs; thread-local access for each object format; branch range
  handling (veneers for calls and conditional branches that are out of range).
- Atomics with exclusive load and store (and the single-instruction forms when the feature is enabled), the fiber
  context switch, the stack check and probe.
- Prologue and epilogue with the frame record.
- The start-up (specification 10.1 `start`, `rt`; LIR's `trampoline` and `linker` symbols):
  - `trampoline @prepare, @start` is the whole function, with no prologue (`native.compile`
    already emits none for it).  The kernel enters with `sp` at `argc` and the C start-up's
    finalizer in `x0`: `mov x29, #0; mov x30, #0` (end the frame chain), `mov x19, sp`,
    `mov x20, x0` (callee-saved, so `prepare` keeps them), `mov x0, sp`, `and sp` to 16 through
    `x16` (`mov x16, sp; and x16, x16, #-16; mov sp, x16`), `bl prepare`, `mov x0, x20`,
    `mov sp, x19`, `b start` (`_start`, LLVM-libc's).  `bl`/`b` take `R_AARCH64_CALL26` and
    `R_AARCH64_JUMP26`.
  - An `addr` of a `linker` symbol (`__ehdr_start`, `_DYNAMIC`) is `adrp` + `add :lo12:` with no
    GOT (`R_AARCH64_ADR_PREL_PG_HI21`, `R_AARCH64_ADD_ABS_LO12_NC`), valid before relocation; the
    object references the symbol hidden (`harness.program_object` on x86-64 shows how).
  - The shared state words (`lir.lower.Data` with `shared`: `charmi.cpu_features` in `.bss`,
    `charmi.stack_low` in `.tbss`) are defined weak and hidden in every object that names them.
  - No `cpuid` group: arm64 does not declare `CpuId`.  The start-up reads the features with
    LLVM-libc's `getauxval(AT_HWCAP)` and `getauxval(AT_HWCAP2)`, ordinary C calls, so the
    back end has nothing to add for them.
  - Acceptance as x86-64's `start_test`: the probes linked static-pie with C that applies the
    relocations, run on an arm64 host.

## Acceptance

- Encoder tests against a reference assembler, as in `x86_64/`.
- Every LIR fixture gives the result of `lir.eval` when executed on arm64 (natively on an arm64 host; under an
  emulator where the test inventory says one is available; otherwise the encoder tests alone gate the commit and
  the execution tests run where a host exists).
- The run corpus passes on arm64 Linux and on macOS with this back end.
- A third machine can be added by implementing `native.Machine` in a new directory, with no edit outside it
  except the list of targets: demonstrate with the toy machine of `native/`'s tests.
