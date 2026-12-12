# backend/link/: from objects to an executable

Layer 7.  Depends on: `base`, `source`, `diag`, `targets`, `backend/obj`.  Milestone 1.  The requirements are
section 8.3 of the specification: static position-independent executables on Linux against the pinned C library,
the start-up entry, the main-thread stack, the WebAssembly module, macOS against the system library.

## Contents

- `plan`: from the objects, the C libraries a program names with `@link`, the vendored libraries and the
  target, the exact link: inputs in a deterministic order, the entry symbol, the output kind.  A pure function;
  its text form is what `--verbose` prints and what tests compare.
- `lld`: running the lld that is linked into the compiler, in process, for ELF, Mach-O and WebAssembly; its
  diagnostics mapped to the compiler's (an undefined symbol names the Charmi declaration that needs it).
- `entry`: the code the compiler adds before the C library's start-up: self-relocation of a static
  position-independent executable, mapping the main thread's stack with its guard, the handoff to `main`.  It is
  generated as CIR (or LIR) by this directory and compiled by the chosen back end like any function; no assembly
  text and no dependency on a C compiler.
- The external-linker path that the specification documents (`CHARMI_LINKER=cc`).
- The post-link checks the specification requires: no relocation kind left that the entry cannot apply; the
  stack-bound facts gathered from frame sizes.

## Invariants

- The link is reproducible: the same inputs give the same bytes.
- Nothing is read from the system at link time except what the plan lists.

## Acceptance

- The plan's text for a set of fixture programs equals stored expectations for each target.
- Hello-world and a program using each vendored library link and run on each target the host can run; the
  executable is static and position independent where the specification says so (checked by reading it with
  `obj`'s reader).
- The reject cases of the linking family report their codes.
