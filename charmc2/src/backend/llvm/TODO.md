# backend/llvm/: the optimizing back end

Layer 7.  Depends on: `base`, `source`, `targets`, `types`, `cir`, `backend/abi`.  Milestone 4.  The lowering rules
are section 8.3 of the specification.

## Design

- **IR is built in the compiler's own data structure and written as LLVM bitcode.**  No LLVM API call constructs
  IR, and no IR text is produced except for `--emit-llvm` (which disassembles the bitcode with LLVM).  Bitcode is
  plain bytes: the WebAssembly build of the compiler can write it without linking LLVM, and LLVM reads the
  bitcode of older writers, which keeps a tip-of-tree LLVM pin from breaking the writer.
- **LLVM is called through its C API for three things only**: reading a bitcode buffer into a module, running
  the optimization pipeline for the profile, and emitting an object (plus the frame sizes it reports).
  The calls go through `std.llvm` (`run.charmi`); this directory declares no bindings of its own.
- **Shards**: functions are grouped into modules by stable identity; each module is optimized and emitted on its
  own worker.  Optimizing across shards is done by the compiler, not by a link-time step: a release shard
  imports `available_externally` copies of the functions of other shards it calls (`Shard.push_import`), so
  sharding costs no inlining; the development LLVM profile uses many small shards and imports nothing.
- Optimization facts come from the analyses: `nsw`/`nuw`, `inbounds`, `exact` and range metadata are attached
  only where `Proofs` says proven (8.3).  Unproven shifts are masked.  Overflow traps use the
  `with.overflow` intrinsics and a cold call.

## Contents

- `ir/`: types, constants, instructions, metadata and attributes as flat arrays; a builder.
- `bc/`: the bitcode writer (abbreviations, the bitstream, the module, type, constant, function and metadata
  blocks).
- `lower/`: CIR function plus tables to `ir`, one function at a time, in parallel.
- `run.charmi`: target machine set-up from `targets/`, pipelines per profile, object emission, through `std.llvm`.
- Debug information as LLVM metadata, equivalent in content to what `dwarf/` writes for the native back end.

## The start-up intrinsics (specification 10.1 `rt`, `start`, `x86.cpuid`, `x86.xgetbv`)

What the native back end does for them is in `lir.lower_intrinsic` and `x86_64.lower_control`;
the LLVM lowering gives the same program:
- `start.trampoline(prepare)`: the entry `charmi_entry` is a function with the `naked` attribute
  (no prologue, `nounwind`), whose body is one inline `asm` with `prepare` and `_start` as
  symbol operands, ending in `unreachable`.  x86-64: `xor ebp, ebp; mov r12, rsp; mov r13, rdx;
  mov rdi, rsp; and rsp, -16; call prepare; mov rdx, r13; mov rsp, r12; jmp _start`.  aarch64:
  `mov x29, #0; mov x30, #0; mov x19, sp; mov x20, x0; mov x0, sp; mov x16, sp; and x16, x16,
  #-16; mov sp, x16; bl prepare; mov x0, x20; mov sp, x19; b _start` (Zig's `start.zig` is the
  precedent).
- `start.symbol_address(name)`: `ptrtoint` of an external global `name` declared `hidden` and
  `dso_local`, so the code generator reaches it pc-relative with no GOT entry.
- `rt.cpu_features`, `rt.stack_low`: globals `charmi.cpu_features` (`i64`, align 8) and
  `charmi.stack_low` (`i64`, align 8, `thread_local(localexec)` in a static build), each
  `linkonce_odr hidden` with a zero initializer, defined in every module that uses one.
- `x86.cpuid(leaf, subleaf)`: inline `asm "cpuid"` with outputs `={eax},={ebx},={ecx},={edx}` and
  inputs `{eax},{ecx}`, its four results stored into the `[4 x i32]`.
- `x86.xgetbv(index)`: `llvm.x86.xgetbv` (which needs the `xsave` feature on the function: give
  the function `"target-features"="+xsave"`), or inline `asm "xgetbv"` with `={eax},={edx}` and
  `{ecx}` and the halves joined; the inline form needs no feature.
- Acceptance: x86-64's `start_test` (the probes and `fixtures/start.c`) passes with the probes
  written by this back end.

## Invariants

- The same CIR, tables, target and options produce the same bitcode bytes on every host and thread count.
- This directory is the only place that mentions LLVM.  The rest of the compiler builds and runs without it
  when only the native back end is used.

## Acceptance

- Bitcode written for every fixture is accepted by the vendored LLVM's verifier, and its disassembly is stable
  (stored expected text for a small set).
- The run corpus passes at every profile and for every target, including `wasm32-wasi`; results agree with the
  native back end.
- The specification's lowering rules each have a fixture that checks the emitted IR for the flag or its absence.
- Build time recorded for the compiler itself at the release profile on 16 cores, with the share spent in LLVM
  and the number of cores it used on average.
- `targets/`'s CPU and feature tables were written from documents, not from LLVM: a test asks LLVM for each
  table CPU's feature set and for every feature's implications and fails on any difference, on every target.
- A function built with a target feature given on the command line (`--target-features=+crc32`) selects the
  instructions that feature gives (the installed compiler fails in instruction selection there).

## Next: debug information

Not written yet: a session with `Options.debug` (`-g`) stops in `lower_function` with `Unimplemented`
("llvm: debug information (-g)"), so no build silently gets an object without DWARF.  The item that removes that
stop delivers, per spec 8.3 ("Debug info (DWARF 5) with `-g` ... `DICompileUnit`, line tables, local variables"):

- `ir/`: a metadata table (strings, nodes, distinct nodes for `DICompileUnit`/`DISubprogram`) interned like the
  other tables, remapped by `absorb`; an instruction's `!dbg` location kept beside it in `Body`.
- `bc/`: the METADATA_KIND, METADATA (with its own abbreviations: `DILocation` is the hot record) and
  METADATA_ATTACHMENT blocks, `FUNC_CODE_DEBUG_LOC` / `DEBUG_LOC_AGAIN` after each located instruction, and the
  module flags `Dwarf Version` = 5 and `Debug Info Version` = 3.
- `lower/`: a `DICompileUnit` per shard, a `DISubprogram` per function (linkage name = its symbol), a location
  for each instruction from `cir` spans through `backend.abi.positions`, `DILocalVariable` + `#dbg_declare` for
  each named local's slot, and types as `dwarf/` describes them for the native back end (the same content).
- Acceptance: `llvm-dwarfdump --verify` passes on the objects of the run corpus built with `-g` at `-O0` and `-O2`;
  a breakpoint by file:line resolves in a test program; `-g` builds stay byte-identical across thread counts;
  the bitcode-size and read benches (`speed.charmi`) are re-measured with `-g`.
