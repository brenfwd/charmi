# backend/obj/: relocatable object files

Layer 7.  Depends on: `base`, `targets`.  Milestone 1 (ELF), 5 (Mach-O).

Writes the objects the native back end produces.  (The LLVM back end gets its objects from LLVM.)  No LLVM, no
external tool.

## Surface

- `ObjectBuilder`: sections (code, read-only data, data, zero-initialized data, thread-local data, and the
  debug sections that `dwarf/` fills), symbols (name, section, offset, size, binding, kind), relocations (an
  abstract kind such as "32-bit pc-relative call" or "page-relative high part" plus symbol and addend).
- `write_elf(builder, target) bytes` for x86-64 and arm64; `write_macho(builder, target) bytes` for arm64 and
  x86-64.  Each maps the abstract relocation kinds to the format's numbers; a kind a format cannot express is a
  `Bug`.
- A reader for both formats sufficient for tests and for the stack-bound check on LLVM's objects (sections,
  symbols, relocations).  It validates as it reads and never trusts sizes or offsets from the file.

## Invariants

- Output is deterministic: symbols and sections in a defined order, no timestamps, no padding left
  uninitialized.
- The writers allocate the output once, at its final size.

## Acceptance

- Each written object is read back by this directory's reader and equals what was built.
- Objects for a set of fixtures link with lld and run; the same objects are accepted without complaint by the
  vendored LLVM's object dump tool (the test stores its expected listing).
- Reader fuzz target: arbitrary bytes never crash it.
