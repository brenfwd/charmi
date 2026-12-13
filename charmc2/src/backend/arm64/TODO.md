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

## Acceptance

- Encoder tests against a reference assembler, as in `x86_64/`.
- Every LIR fixture gives the result of `lir.eval` when executed on arm64 (natively on an arm64 host; under an
  emulator where the test inventory says one is available; otherwise the encoder tests alone gate the commit and
  the execution tests run where a host exists).
- The run corpus passes on arm64 Linux and on macOS with this back end.
- A third machine can be added by implementing `native.Machine` in a new directory, with no edit outside it
  except the list of targets: demonstrate with the toy machine of `native/`'s tests.
