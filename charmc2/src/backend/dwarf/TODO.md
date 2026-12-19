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

## Status

Written (`./x next test backend/dwarf`; `driver/build/debug_test` runs `llvm-dwarfdump --verify`, `readelf`
and `gdb` on a linked program when they are installed):

- `.eh_frame`: one CIE and an FDE per function from its unwind rows, always written for the native back end
  (a debugger or profiler unwinds through every function); `.debug_frame` is not written (`.eh_frame` serves
  gdb, lldb, libunwind and `perf --call-graph dwarf`).
- With `-g`: `.debug_line` (v5: directory and file tables in `.debug_line_str`, a sequence per function, the
  prologue attributed to the declaration line), `.debug_info` and `.debug_abbrev` (one compile unit, a
  subprogram per function with names, range, declaration place and the CFA frame base), `.debug_str`,
  `.debug_aranges`.
- Paths are anchored to the build directory and rewritten by `--debug-prefix-map` (last matching rule), so
  equal input gives equal bytes; ELF fields that point into another DWARF section are relocations, Mach-O's
  are the offsets.

- Unwinding in practice (`driver/build/link` passes `--eh-frame-hdr -z separate-code`): gdb and lldb give
  `deepest <- middle <- outer <- main <- C main <- do_start <- _start` for a native `-g` build; `perf record
  --call-graph dwarf` unwinds the same chain.  lld packs the file of a default link tighter than memory, and
  perf's libdw then rejects the mappings as overlapping modules: `-z separate-code` keeps separate code
  segments and pads the file like memory.  Frame-pointer unwinding (`--call-graph fp`) needs neither.
- The compile unit's language is `DW_LANG_C99` (no registered code for Charmi; lldb reads the functions of a
  unit only for a language it has a type system for).  Ask for a DWARF language code once the language is
  public; no `DW_AT_linkage_name` is written (gdb would name the function by it, and `break NAME` would find
  nothing).

Variables (`DW_TAG_variable`/`formal_parameter`, `DW_OP_breg` from the stack pointer; `-g` keeps every named local in
a slot), types (base, pointer, struct, array; enum, option and result as variant parts; `driver/build/debug_types`)
and `prologue_end`/`is_stmt` rows are written; `driver/build/debug_vars_test` runs gdb and lldb (arguments, a struct
field, `bt` through four frames, a caller's local).

Left:

- Lexical blocks and inlined-subroutine scopes for macro expansions; functions, closures, vectors and `dyn` views
  are opaque structs.
- `-g` on the LLVM path: that back end writes bitcode itself with no metadata records and `std.llvm` binds no
  DIBuilder, so DI metadata in `backend/llvm/bc` (or bindings) comes first; `--debug-prefix-map` applies to its
  file names then.
- A `.debug_frame` and compact-unwind (`__unwind_info`) for Mach-O, with arm64's CFI.
- `DW_AT_ranges` for functions split into parts.
- The `file`/`line` of a function from a macro expansion (its `Origin`) names the call site only.
