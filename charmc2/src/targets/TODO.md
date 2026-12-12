# targets/: what the compiler knows about a target

Layer 1.  Depends on: `base`.  Milestone 0.  Pure data and pure functions; no I/O.

## Surface

- `Target`: architecture (`X86_64`, `Aarch64`, `Wasm32`), operating system (`Linux`, `Macos`, `Wasi`), C library
  environment, CPU name, feature set.  `parse(text) ?Target` accepts the triples and the short aliases that
  section 8.3 of the specification lists; `triple()` prints the canonical one; `host()` is given by the driver.
- **Facts** as methods of `Target`: pointer size; the size of `usize` (64 bits on every target, also where
  pointers are 4 bytes); endianness; size and alignment of every primitive type (including 128-bit integers and
  vectors); the maximum alignment; the stack alignment at a call; the red zone; whether threads, processes and
  sockets exist; the page size assumed for guard pages.
- `ObjectFormat = enum { Elf, MachO, Wasm }`, `CAbi = enum { SysV64, Aapcs64, AppleArm64, WasmC }`, relocation
  model (static position-independent executable on Linux), thread-local model.
- `Features`: a set over an enum of the CPU features the language can name (`@target_features`, `std.target`),
  with implication closure (enabling one enables what it requires) and a canonical text form.  `--cpu native` is
  resolved by the driver and arrives here as a concrete name and set.
- Which back ends can produce code for the target: `supports_native()`, `supports_llvm()`.

## Invariants

- Everything `std.target` can observe at compile time is computed from a `Target` by this directory, so the two
  cannot disagree.
- Adding an architecture is a new enum variant plus its facts; no other function in this directory changes shape.

## Acceptance

- Table tests: every alias in the specification parses to the triple it documents; `triple()` round-trips.
- Layout facts for each (architecture, operating system) pair match a table checked against the platform ABI
  documents (System V AMD64, AAPCS64, Apple's arm64 conventions, the WebAssembly C ABI); the table is in the test,
  with the document section beside each row.
