# backend/dwarf/: debug and unwind information for the native back end

Layer 7.  Depends on: `base`, `source`, `targets`, `types`, `backend/obj`.  Milestone 5 (line tables and frame
information are needed from milestone 1 for stack traces in tools; variables and types follow).

## What is produced (DWARF version 5)

- **Line tables** from the line rows each function reports.
- **Call frame information** from the frame description of each function, so that debuggers and profilers
  unwind through native-built code, and through mixed native and LLVM-built code.
- **Functions and scopes** with their names (demangled name, linkage name), ranges and declaration positions.
- **Variables**: every named local and parameter with a location.  In this back end a named local has one frame
  offset for its whole scope, so a location is a single frame-base expression: no location lists.
- **Types**: integers, floats, pointers and references, structs with member offsets, enums (the tag and each
  case's payload as a variant part), options, slices, arrays, tuples, function pointers.
- Paths follow `--debug-prefix-map` and are otherwise anchored, so output is reproducible.

## Surface

- `DebugBuilder`: receives functions (rows, frames, scopes, variables) and types; `finish(obj builder)` writes
  the sections and their relocations.
- Nothing is produced, and no cost is paid, when debug information is off.

## Acceptance

- The vendored LLVM's DWARF verifier accepts every object built from the fixtures (expected output stored).
- A scripted debugger session on a fixture program (the debugger the test inventory says is available): break
  on a line, print a local, a struct field and a slice element, step out, and get a backtrace through three
  frames.  The same script runs against an LLVM-built binary of the same program.
- Unwinding test: a sampling of return addresses during a deep call chain unwinds to `main` in every frame.

## State (see `charmc2/ROADMAP.md` area 4)

In progress by the lane `rw-dwarf` (`origin/rw-dwarf`): `.eh_frame`, the line table, the compile unit and subprogram
entries, path anchoring and `--debug-prefix-map`.  Not started: variables and locations, types, `-g` in
`driver/build` for both back ends (the LLVM path stops "debug information (-g)"), mixed native/LLVM unwinding.
Precedent: Cranelift's unwind info and `gimli`, LLVM `DIBuilder`, Go `cmd/internal/dwarf`.
