## Codegen (CIR -> LLVM IR text -> object)

Code generation is charmc/src/backend/.  `codegen.charmi` and `codegen/` turn the checked CIR into LLVM IR **text**
through the writer in `llvmir.charmi` (types, values, instructions and globals in an arena, printed once).  Only
`llvm.charmi` uses LLVM itself (through `std.llvm`): it parses the text, runs the pass pipeline and writes the
object; `lld.charmi` links in process.  The wasm32 build of charmc (the seed) has no LLVM: it writes IR text only
(`NO_LLVM` in `llvm.charmi` is its message), so codegen must not need LLVM.  `--emit-llvm=PATH` writes the text;
`charmc debug llvm-raw PATH FILE` writes it unverified.

| File | Job |
| --- | --- |
| `codegen.charmi` | `generate`, `emitted_program`, constants (`INDIRECT_BYTES`, `MAIN_SYMBOL`, `START_SYMBOL`) |
| `codegen/bodies.charmi`, `places.charmi`, `views.charmi` | function bodies, places and operands, operators, casts, views |
| `codegen/decls.charmi`, `types.charmi`, `static_data.charmi` | declarations and symbols, LLVM types and layouts, vtables, static objects |
| `codegen/startup.charmi`, `rstart.charmi` | the program entry, the static-PIE self-relocation entry, CPU probes |
| `codegen/vectors.charmi`, `atomics.charmi` | vector operations, atomics, `std.hint`, `std.arch` and math intrinsics |
| `codegen/traps.charmi`, `forward.charmi`, `lifetimes.charmi` | overflow traps, move forwarding, lifetime markers |
| `codegen/c_entries.charmi`, `fibers.charmi`, `valgrind.charmi` | C entry wrappers, fiber switches and C facts, valgrind requests |
| `cabi.charmi`, `debuginfo.charmi` | the C calling convention, DWARF metadata |
| `shards.charmi`, `modules.charmi`, `codegen/parallel.charmi`, `workers.charmi` | splitting the work across modules and threads |

### What is emitted

* `emitted_program` keeps the functions and function tables the call graph marked reachable at run time
  (`Function.reachable`, `VTable.reachable`) and drops functions for a foreign target, so a function only comptime
  code calls has no symbol in the IR or the object, and the trap audit covers exactly what is emitted.
  `charmc debug cir` prints the lowered functions.
* Every CIR local is an `alloca` in the entry block; LLVM's passes promote them (`llvm.charmi` `optimize`: `-O0` runs
  SROA only, or nothing with `-g` so each statement keeps its line-table row; `-O1` to `-O3` the default pipeline;
  `-Os` the `-O2` pipeline with the size options).  Code generation may split the pipeline's two halves across
  threads (`EmitIn.parts`).
* All functions are `nounwind` (there are no landing pads).  Defined functions carry `"warn-stack-size"="0"`, so LLVM
  reports every non-empty frame; `emit_object` collects the sizes (`parse_frame_sizes`) for the stack checker
  (P0202).  A failure inside LLVM is F0201.
* **Shards.**  At `-O0` the text is split into one LLVM module per Charmi module (`shards.split`), each an object
  keyed by its text in the build cache, so a one-file edit runs LLVM on the changed modules only: functions are
  `hidden` rather than `internal`, a private constant goes into each shard that reaches it, and internal globals live
  in the root shard.  `codegen/parallel.charmi` makes function bodies on worker threads and merges them in program
  order, so the module is the serial build's byte for byte.
* `codegen/forward.charmi` (at `-O0` only) lets a call write its result straight into the destination of a move,
  and passes a moved value by the address of its source, so large by-pointer values do not keep a copy per temporary.
* `codegen/lifetimes.charmi` turns `StorageLive` / `StorageDead` of a block-scoped local into `llvm.lifetime.*`
  markers at `-O2`, only for a local that the CIR shows is live on every path where it is named and whose address
  does not escape; the others keep their slot for the whole function.

### Arithmetic, memory and types

* Integer `+`, `-`, `*` and negation get `nsw` / `nuw` when the range analysis proved them (`cir.Assign.proven`).
  An unproven one calls `llvm.*.with.overflow` and branches to the module's cold, `noreturn` `charmi.overflow_trap`
  with the source location (`codegen/traps.charmi`; exit status 101).  A shift amount is masked to `bits - 1` unless
  proven; divisions are never `exact`; no `llvm.assume`.  Index and slice operations never emit a check: the range
  analysis has proven them, and a GEP is `inbounds` only then (or for a constant element of an array).  Loads of a
  `Range(T, lo, hi)` place carry `!range`.
* `iN`, `i1` for `bool`, `float` / `double` (IEEE operations, ordered comparisons except `!=`, no fast-math flags).
  `void` has no value in signatures; a `never` call is a `noreturn` call site followed by `unreachable`.
* References and raw pointers, also `?*T`, `?&T` and `?&mut T` (null is `None`), are the opaque `ptr`.  A slice is
  `{ ptr, i64 }`, a tuple a literal struct, an array `[N x T]`.  A string literal is a private constant of its
  bytes plus a NUL.
* Structs are identified types `struct.<Name>.<N>` (`N`: position in `Program.structs`, so the text does not depend
  on what else was compiled), their fields ordered by descending alignment (stable) unless `repr_c`; `packed` and
  union layouts are in `codegen/types.charmi` (`struct_layout`).  Layout (`size_of`, `align_of`, `enum_layout`,
  `struct_field_order`) is shared with sema (`sema/types_layout.charmi`).
* Enums are `{ iTAG, [n x iUNIT] }` (`{ iTAG }` without payload); niche enums are one `ptr` (or the payload's
  integer for a `distinct(.niche = N)` id).
* Aggregates larger than `INDIRECT_BYTES` (64) are not first-class values: copies are `llvm.memmove` / `memcpy`,
  parameters are passed as a pointer the callee copies from, results come back through a leading `sret` pointer
  (`by_pointer`, which also covers a vector wider than 16 bytes).
* Function values are `ptr`; an indirect call passes arguments exactly like a direct one.  Functions are internal
  `charmi.<qualified name>` (`charmi.<module>:<module>.<name>` outside the entry module) except `main` and exports;
  externs are declared once per C name.
* Variadic extern calls apply the C default promotions (integers narrower than 32 bits to `i32`, `f32` to `double`).
* Static data: a constant whose value is a frozen comptime object is a private, constant, **not** `unnamed_addr`
  global (`.static.N`, in order of first use): the bytes of the value in its layout, with `ptr` relocations to other
  static objects or string literals (`codegen/static_data.charmi`).  String constants are `.str.N`.
* Float constants write a NaN as the hex of the double that holds it, so an `f32` signalling NaN keeps its payload.

### Views and `linear dyn`

A view (`dyn`) is `{ ptr, ptr }` (reference, table).  Every function table is a private `unnamed_addr` constant named
after the table (`.k` added for a repeated spelling) in `Program.vtables` order: a `ptr` per method slot, the
constant slots, a `ptr` per embedded interface.  `MakeView` builds the pair; a view call loads the slot from the table
and calls the concrete method with the data pointer first (no thunk); `ViewConst` loads a constant slot, `Upcast`
follows one embedded-table pointer per level, a `Cast` between views is no code.  A `linear dyn` is
`{ ptr, Allocator, ptr }`; a table with consuming entries has one more `ptr` per consumer, and a consuming call passes
the data pointer and the allocator.

### `@recursive`

`EnterRecursion` loads the function's thread-local count `charmi:depth:<symbol>`, stores it plus 1, and succeeds when
the count is below `N` and the stack pointer is above the thread-local `charmi:stack_limit`; every `ret` stores the
count minus 1.  Nothing is emitted for a program without an `@recursive` function.  Fibers and C entries keep and
restore the count and limit (`codegen/fibers.charmi`, `charmi:foreign_limit`).

### The start-up

The Charmi `main` is the internal, `noinline` `charmi:main`.  The C `main` (`codegen/startup.charmi`) maps a stack of
the main thread's size (`--main-stack`) plus a reserve behind a `PROT_NONE` guard, starts a POSIX thread on it, and
returns its result; the thread starts at `charmi:start`, which measures the room it has, sets `charmi:stack_limit`
and calls `charmi:main`, or reports the deficit so that `main` maps a larger stack (at most `START_TRIES` times).  A
failure to start a thread writes a line to standard error and exits with status 71.  On WASI the entry runs `start`
on the module's one stack.  A test build (`Program.test_main`) takes exactly one decimal argument below
`Program.test_count` (else status 2) and calls `charmi:test_main(index)` instead.  A static-PIE executable starts in
`__charmi_rstart` (`codegen/rstart.charmi`), which relocates the image and makes the `PT_GNU_RELRO` segment
read-only before constructors run.  `cpu_has` reads `.charmi.cpu_features`, filled once by `charmi:cpu_detect` (x86
`cpuid` / `xgetbv`; AArch64 `getauxval` or `sysctlbyname`).

### The C ABI, exports and callbacks

`cabi.charmi` `classify(ts, params, ret, triple)` says how each parameter and result of a C-ABI function crosses the
boundary, as clang lowers the same C signature (x86-64 System V and AAPCS64, Linux and macOS).  An `ArgABI` kind is
ignore, direct, pair, byval, ref or sret, with `zeroext` / `signext` and `alignstack` where the ABI wants them.
`codegen/decls.charmi` turns it into the LLVM function type and attributes (`c_sig`); calls to externs and through C
pointers coerce arguments and results through scratch slots (`codegen/places.charmi`).  An `export` or a callback is
a C entry (`c_entry`, `codegen/c_entries.charmi`): a wrapper `@sym` (export) or internal `charmi:c:<symbol>` that
rebuilds the Charmi arguments, calls the internal Charmi function (a C-ABI function's Charmi body is always internal)
and returns the C way.

### Vectors and target features

A vector is an LLVM vector (`<N x i1>` for masks).  `codegen/vectors.charmi` emits lane-wise instructions,
`llvm.vector.reduce.*` (ordered float sum and product from `-0.0` and `1.0`), saturating multiplies,
conversions, `shufflevector` with constant masks, and loads and stores at the element's alignment.  A function with
`target_features` carries `"target-features"` (`targets.fn_features_attr`).  The driver links libm when the IR
declares an intrinsic LLVM may expand into libm calls (`llvm.round.*`, `llvm.fma.*`).  `codegen/atomics.charmi` emits
std.sync's atomics, `std.hint`, the `std.arch` instructions and the math intrinsics: `llvm.ctpop`, `ctlz` / `cttz`
(defined at 0), `bswap`, `bitreverse`, and `sqrt`, `floor`, `ceil`, `trunc`, `round`, `fabs`, `copysign`, `fma` ... at
`.f32` / `.f64`.

### Debug information

With `-g`, `debuginfo.charmi` writes DWARF metadata beside the IR: the compile unit, one `DISubprogram` per function
(an artificial one for the start-up), `llvm.dbg.declare` for parameters and named locals, and a `!dbg` location on
every instruction from the CIR span.  Nodes are uniqued by their operands.  A vector is a `DW_TAG_array_type` with
`DIFlagVector`; a view a struct with `data` and `vtable` members; packed and union members are described at their C
offsets.
