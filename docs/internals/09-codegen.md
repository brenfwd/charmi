## Codegen (CIR -> LLVM IR via llvmlite)

* What is emitted (phase 4i, D-207): `generate` takes
  `emitted_program(prog)`, the functions and function tables the call graph
  marked reachable at run time (`Function.reachable`, `VTable.reachable`;
  both default to True for a program the call graph never saw, such as a
  hand-built one), so a function only comptime code calls, or that no
  root reaches, has no symbol in `--emit-llvm` or the object, and the trap
  audit covers exactly what is emitted.  `--dump-cir` still prints every
  lowered function and function table, an unreachable one after a `; not
  reachable at run time` line (`cir.format_program`; tables: D-209).
* Every local is an `alloca` in the entry block; run `mem2reg`/`sroa` (new
  pass manager) at all levels but `-O0 -g`, which runs no pass so every
  statement keeps its line-table row (D-099); `-O2` runs the full O2 pipeline, `-Os` the
  O2 pipeline on `optsize` functions with a smaller inline threshold and
  no unrolling or vectorization (D-029); every run test and example is
  verified at each level, with and without `-g` (D-098).
* All functions `nounwind`; never `mustprogress`; no landing pads.
* Frame sizes (phase 3d, D-130): every defined function carries
  `"warn-stack-size"="0"` (`FrameSizeAttributes`), so LLVM's
  prologue/epilogue inserter reports each non-empty frame through the
  default diagnostic handler on standard error; `emit_object` emits in a
  child process (`emit_capturing_stderr`, `os.fork`) whose file descriptor
  2 is a temporary file, collects the sizes (`parse_frame_sizes`,
  `FRAME_SIZE_RE`) into its `frames` argument and writes anything else LLVM
  printed back to standard error; a child that LLVM ended (a fatal error
  aborts, an error diagnostic exits) is a `CodegenError` with what it
  printed (F0201).  `init_llvm` turns off x86's call-frame optimization
  (`-no-x86-call-frame-opt`), whose `push`ed arguments would lie outside
  the reported frames.
* `@recursive` functions (phase 3d, D-129): `EnterRecursion` loads the
  function's thread-local count `@"charmi:depth:<symbol>"`, stores it plus 1
  and is `count < N and stacksave() >= @"charmi:stack_limit"` (both
  thread-local `i64`s, `ModuleGen.thread_local_i64`); every `ret` of the
  function stores the count minus 1 (`leave_recursion`); the start-up's
  thread entry sets the limit to its stack pointer minus
  `Options.main_stack` when the program has an `@recursive` function
  (nothing of this is emitted otherwise).
* The start-up (phase 3d, D-132; `StartupGen`): the Charmi `main` is the
  internal, `noinline` `@"charmi:main"` (`MAIN_SYMBOL`, `llvm_symbol`);
  the C `@main` maps a stack of `thread_stack_size(Options.main_stack)`
  (the main thread's stack + `STACK_RESERVE` + `THREAD_SLACK`) above a
  `STACK_ROUND` `PROT_NONE` guard (`mmap`, `mprotect`; D-458, on every
  target), gives it to a POSIX thread with `pthread_attr_setstack`, joins
  it and returns its result; the thread starts at `@"charmi:start"`
  (`START_SYMBOL`), which takes the stack's lowest address from context
  slot 7, measures the room below its stack pointer and either reports the
  deficit (`main` unmaps the stack and maps a larger one, `START_TRIES` in
  all) or sets the limit and calls `@"charmi:main"`.  With no thread: a line on standard
  error, exit status `START_FAILED` (71).  With `-g` both get an artificial
  `DISubprogram` (`DebugInfo.startup_subprogram`).  The driver links with
  `-pthread`.
* The test start-up (phase 5a, D-215; `StartupGen(.., tests)` when
  `Program.test_main` is set): the C `@main(i32, ptr)` takes exactly one
  decimal argument below `Program.test_count` (`parse_test_index`; else a
  usage line on standard error and status `TEST_USAGE`, 2), stores it in
  the context's fourth slot, and the thread calls the internal, `noinline`
  `@"charmi:test_main"(i32 index)` instead of the Charmi `main` (which is
  then an ordinary internal function nothing calls).  P0202's entry is
  `charmi:test_main` (`driver.program_entry`).
* Integer `add`/`sub`/`mul` and negation get `nsw` (signed) / `nuw`
  (unsigned) exactly when the range analysis proved them
  (`cir.Assign.proven`), else they are plain; a shift amount is brought to
  the shifted value's width and masked to `bits - 1` unless proven in
  range; divisions never get `exact`; no `llvm.assume` (decisions D-117).
  Phase 3b (D-123): GEPs are `inbounds` for constant array elements and
  for `IndexRef` / `TakeElem` / `MakeSlice` the range analysis proved
  (`elem_gep(..., inbounds)`); loads of a `Range(T, lo, hi)` place carry
  `!range !{T lo, T hi}` (`load_place`, `ModuleGen.range_metadata`; none
  for a range covering all of `T`).  A `RangeType` is its base integer
  everywhere else (`mem_type`, constants, casts, comparisons, DWARF); a
  `MakeSlice` whose `ptr` is a slice uses its data pointer.  No index or
  slicing ever emits a runtime check or a trap.
* Integers: `iN`; `bool`: `i1`; `f32`/`f64`: `float`/`double` (plain IEEE
  ops, ordered compares except `!=` = `une`, no fast-math flags, D-056);
  `void`: `{}` in memory, no value in signatures (void functions return
  `void`); `never` returns are followed by `unreachable`, and every call
  whose result type is `never` is a `noreturn` call site (also an indirect
  one, whose callee is a value; D-125).
* Phase 4b (D-147): `emit_object` parses each module into a fresh LLVM
  context (`parse_and_verify(text, context)`), so identified struct types
  are never renamed by what the process compiled before; struct and
  function names of instances and constructed types (`Pair(i32, u8)`,
  `charmi.max(i32)`) are quoted LLVM names; an instance's `DISubprogram`
  name is `cir.Function.debug_name` (`max(i32)`).
* Static data (phase 4a, D-140): a `cir.Const` whose value is a
  `comptime.MemObject` is a pointer to `ModuleGen.static_global(obj)` --
  `.static.N` in order of first use, private, constant, *not*
  `unnamed_addr` (each has its own address at every optimization level,
  D-144),
  aligned like `obj.ty`, its initializer `comptime.static_image(obj)`: the
  bytes of the value in the type's layout (little endian, zero padding) as
  `[size x i8]`, or a packed struct of byte runs and `ptr` relocations (to
  other static objects or string literals); a `[]T` constant is `{ptr,
  len}` over the object's whole array.
* Views (phase 4h, D-202): a `DynType` is the literal struct `{ ptr, ptr
  }` (reference, table).  `ModuleGen.declare_vtables` emits every
  `cir.VTable` as a `private unnamed_addr constant` global named after it
  (`vtable.File.Writer`, `.k` for a repeated spelling) in
  `Program.vtables` order, typed `vtable_type(I)` -- the literal struct of
  `I.view_layout`: a `ptr` per method slot, the constant slots, a `ptr`
  per embedded interface -- its initializer the functions' addresses, the
  constants (`ModuleGen.const_value`, shared with operands) and the
  embedded tables' addresses.  `MakeView` is two `insertvalue`s; a view
  call (`FunctionGen.view_call`) extracts the table, loads the slot
  (`table_slot`, an `inbounds` GEP) as a pointer to `charmi_fn_type` of the
  member's signature with an opaque `ptr` receiver, and calls it with the
  extracted reference first (the concrete method itself: no thunk);
  `ViewConst` loads a constant slot, `Upcast` one embedded-table pointer
  per level; `Ref(*w)` is the view value itself (`view_of_deref`); a
  `Cast` between views is no code.  `debuginfo.py`: a struct with `data`
  and `vtable` pointer members.
* References and raw pointers (also `?*T`, null = `ptr null`): opaque `ptr`.
  String literals (`&[N]u8`, D-055): private constant arrays of N bytes plus
  a NUL; the operand value is a pointer to the first byte.
* Tuples: literal structs in declaration order; arrays: `[N x T]`;
  `ProjIndex(i)` is a GEP `[0, i]` (`inbounds`, D-123); slices: `{ptr, i64}` (`ProjField` 0/1).
  `MakeAggregate` is an `insertvalue` chain; `RepeatArray` a store loop into
  the destination (no code for a zero-sized element); `MakeSlice` a GEP by
  `start` elements plus two `insertvalue`s; `BitCast` stores the source
  bits into the destination's memory at the destination's alignment
  (D-061); `ptr_add`/`ptr_sub` are GEPs by elements, never `inbounds`
  (spec 8.3: flags only for proven facts, D-123). `TakeElem` loads
  (or, for an element over 64 bytes, copies) the element at a GEP
  `[0, index]` into its destination; `IterEnd` emits nothing. Layout
  (`types.align_of` / `size_of` / `struct_field_order`) is shared with sema.
* Aggregates (arrays, structs, tuples, enums) larger than `codegen.INDIRECT_BYTES` (64) are never
  first-class values (D-065): copies are `llvm.memmove`, literals are
  stored per element, parameters are passed as a `ptr` the callee copies
  from on entry, results go through a leading `sret` pointer argument.
* Enums (D-067): the literal struct `{ iTAG, [n x iUNIT] }` of
  `types.enum_layout` (`{ iTAG }` without payload bytes); niche enums
  (`?&T`, `?&mut T`) and `?*T` are one `ptr`, null = `None`.  `MakeEnum`
  stores the tag and the payload into the destination (a scratch slot if
  the destination is behind a reference), `Discriminant` loads the tag (for
  a niche: `zext (icmp eq p, null)`), `ProjVariant` is a GEP to the payload
  area (the pointer itself for a niche).  `IndexRef` is a GEP into the
  array / slice data; `OverflowOp` calls `llvm.{s,u}{add,sub,mul}.with.
  overflow.iN`, whose `{iN, i1}` result is the `(T, bool)` tuple.
  A payload that is itself a pointer (`E!&T`, `??&T`, `P(*u8)`) is stored
  through the payload area addressed as `i8**` (`FunctionGen.typed_ptr`):
  llvmlite cannot spell a typed pointer to the opaque `ptr`.
* Structs: LLVM identified struct types named `struct.<Name>.<N>` (`N`: position in `Program.structs`, so the IR does not depend on what else the process compiled), fields
  reordered by descending alignment (stable) unless `repr_c` (decisions D-010);
  `ProjField(i)` maps through the reordering.
* Layout (`types.layout_of`: size and alignment in one pass) is cached on
  each struct (`StructType.layout_info`: field order, size, alignment) and
  enum (`EnumType.layout_cache`) the first time it is asked for, which sema
  does only once every type is complete (`layout_ready`, after T0502), so
  layouts cost linear time even for `?`^80 `T` or struct chains whose
  fields share a type at every level.  The kind queries (`is_linear`,
  `contains_ref`, `contains_mut_ref`) visit each nominal type once per
  query for the same reason.
* Function values (D-090): `FnType` is an opaque `ptr`; a function constant
  is the opaque constant `ptr @f` (`ir.values.FormattedConstant`, so it
  stores into any pointer slot); one LLVM function type per `(params, ret)`
  (`ModuleGen.charmi_fn_type`, also used by `declare_function`); an
  indirect call loads the callee as a typed function pointer
  (`FunctionGen.indirect_callee`; a constant callee is a direct call) and
  passes arguments exactly like a direct Charmi call (`sret`, large
  parameters by pointer).  Closure structs are ordinary identified structs
  (`%"struct.{closure@f.charmi:3:9}.N"`), their call functions ordinary
  internal functions (`@"charmi.main.{closure#1}"`).
* Symbols: `main` and `is_export` functions have external linkage; all other
  Charmi functions are `internal` with the `symbol` given by lowering
  (`charmi.<qualified name>` in the entry module, `charmi.<module>:<module>.<qualified
  name>` in another one, e.g. `@"charmi.util:util.Point.new"`, D-085).
  Externs are declared with their C name, once per name across modules
  (sema guarantees identical signatures up to raw pointers' pointees, which
  are all one `ptr`, F0105, D-375; a mismatch here is a
  `CodegenInternalError`, D-030/D-089).
* Variadic extern calls: integer arguments narrower than 32 bits are
  sign/zero-extended to `i32`, `f32` to `double` (C default promotions).
* `codegen.Options`: `opt_level` (0 or 2, also "s"), `target_triple`
  (default host; only little-endian targets with 64-bit pointers, else
  F0201, decisions D-052, D-144), `emit_llvm_path`, `debug` (`-g`),
  `main_stack` (bytes, D-129, D-131), `target` (phase 5.3, D-324: the
  build's `targets.TargetInfo`; `create_target_machine` passes its
  `llvm_cpu` / `llvm_features`; None is the generic CPU).
* Float constants: a NaN is written as the hex of the double that holds it
  (`ir.FormattedConstant`), so an f32 signalling NaN (its payload at the
  top of the double's mantissa, `comptime.f32_from_bits`) keeps its bits
  (llvmlite's own formatting would quiet it; D-144).
* Debug information (`-g`, decisions D-098; `charmi0/debuginfo.py`, an
  extra module beside codegen): `ModuleGen.dbg` is a `debuginfo.DebugInfo`
  (None without `-g`) holding the compile unit, the `DIFile`s and the type
  nodes; `FunctionGen.run` creates the function's `DISubprogram`
  (`debuginfo.Subprogram`), gives the entry block the function's line,
  emits `llvm.dbg.declare` for parameters and named user locals after the
  allocas, and sets `IRBuilder.debug_metadata` from every CIR
  instruction's and terminator's span before generating it
  (`FunctionGen.set_location`; no span keeps the current location), so
  every LLVM instruction has a `!dbg` location (an `unreachable` is a
  `codegen.LocatedUnreachable`, which prints it; llvmlite's does not).
  Metadata nodes are uniqued by `DebugInfo.node` / `tuple` (child nodes by
  identity), not by llvmlite's recursive hashing; `DILocalVariable`s are
  distinct.  The compile unit has `nameTableKind: None` (no
  `.debug_names`), `fn` types name their signature's types through the
  forward-declaration guard of pointees, and sizes / offsets beyond 64 bits
  are left out (D-099).

### Intrinsics (phase 5b, D-222)

`FnCodegen.intrinsic` emits a `cir.Intrinsic` per name: `mem.leak` /
`mem.uninit` no code; `mem.copy` `llvm.memcpy(dst, src, n * T.size)`;
`mem.set` `llvm.memset`; `heap.process_state` stores the address of the
module's `.charmi.process_state` global (`PROCESS_STATE_SIZE` = 1024 bytes,
zero-initialized, internal, aligned to 16).  A slice reborrow `Ref(*s)` is a
copy of the slice (`view_of_deref`).  Phase 6f's `crypto.secure_zero`
(D-370; operand a `[]mut u8` slice) is `llvm.memset(ptr, 0, len,
isvolatile = true)`, which dead-store elimination keeps.

### Math intrinsics (phase 5g, D-270)

`FnCodegen.math_intrinsic` emits the LLVM intrinsic named after the
operation at the operand's width (`ModuleGen.llvm_intrinsic` declares it
once): `math.count_ones` `llvm.ctpop.iN`, `leading_zeros` / `trailing_zeros`
`llvm.ctlz.iN` / `llvm.cttz.iN` with `i1 false` (defined for 0), `byte_swap`
`llvm.bswap.iN` (the identity for 8 bits), `reverse_bits`
`llvm.bitreverse.iN`; the counts are widened or truncated to the `u32`
result.  `float.*` map to `llvm.sqrt`, `floor`, `ceil`, `trunc`, `round`,
`roundeven`, `fabs`, `copysign`, `minimum`, `maximum`, `fma` at `.f32` /
`.f64`, with no fast-math flags.  `cast` also emits `fptosi` / `fptoui` for
a float-to-integer `Cast` (only lowered after a range test).

### The C ABI, exports and callbacks (phase 6a, D-334..D-336)

* charmi0/cabi.py: `classify(params, ret, triple) -> FnABI` over `CType` trees (built by
  `ModuleGen.c_type` from Charmi types) with x86-64 SysV and AAPCS64 classifiers; `ArgABI.kind` is `ignore`,
  `direct`, `pair`, `byval`, `ref` or `sret`, plus `ext` (`zeroext` / `signext`) and `alignstack` (an AAPCS64
  Linux HFA argument; none on Apple arm64, whose stack arguments are packed, D-390).  `FnABI.text()`
  prints the clang-style signature tests/unit/test_cabi.py compares.  `cabi.flat` lists an aggregate's scalars
  with an explicit work list (no recursion: any nesting depth is fine, D-390).
* `ModuleGen.c_sig(params, ret, variadic) -> CSig` (memoized) gives the LLVM function type and `CArgAttributes`
  (raw `byval(T)`, `sret(T)`, `align N`, `alignstack(8)`; `apply_c_attrs`).  Extern declarations
  (`declare_extern`), calls to externs and through C pointers (`FunctionGen.c_call`: arguments and results coerced
  through scratch slots, `bytes_slot`, `value_address`) use it.  A slot is `coerce_bytes(size, abi)` bytes: the
  value's size or its ABI parts', at least 16, rounded to 16 (an AArch64 HFA of four `f64` needs 32; phase 6h,
  D-386 -- the 16-byte slots lost its last members).
* C entries: `ModuleGen.c_entry(fn)` declares the wrapper -- `@sym` (external) for an export, internal
  `@"charmi:c:<name>"` for a callback -- and `CEntryGen` fills it: `charmi:foreign_limit` when the program has
  `@recursive` functions, rebuild the Charmi arguments, call the internal Charmi function, return the C way.  A
  C-ABI function's Charmi body is always internal.  A constant `Function` / `ExternFn` of C fn type is its C entry
  / declaration.
* Layout: `struct_layout` builds packed LLVM structs for `packed`, an array of alignment-sized integer units
  (`[size/align x iN]`) for a union; `FunctionGen.builder` is an `AlignBuilder`, which gives loads and stores through a pointer
  it marked (a packed field's address) `align 1`.  debuginfo describes packed and union members at their C offsets.

### Vectors and target features (phase 5.3, D-319, D-325..D-327)

* `mem_type(VectorType)` is `ir.VectorType` (`<N x i1>` for masks).
  `FnCodegen.vector_op` emits every `VectorOp`: lane-wise instructions,
  `vec_reduction` (`llvm.vector.reduce.*`; float add / mul start at `-0.0` /
  `1.0`, no `reassoc`), `vec_saturating_mul`, `vec_convert` /
  `vec_convert_ok`, `shufflevector` with constant masks, loads and stores
  through `vec_elem_ptr` / `byte_gep` with the element's alignment.  The
  lifted math uses `VEC_FLOAT_INTRINSICS` / `vector_suffix` (`.v4f32`).
  `vector_constant` writes a `Const` whose value is a lane tuple.
* `FeatureAttributes` (a subclass of the frame-size attributes) adds
  `"target-features"="+a,+b,..."` (`targets.fn_features_attr`) to a function
  with `target_features`; `emitted_program` skips `foreign_target` functions
  (a function-table slot for one is null: sema allows such a table only in
  code that is not lowered, D-329).
* `by_pointer(ty)` (D-329): a parameter or result holding a vector wider
  than 16 bytes (a mask of more than 16 lanes), directly or in a struct /
  tuple / array field (`holds_wide_vector`), crosses a Charmi call through a
  pointer like a large aggregate (`arg_address` spills a first-class value),
  because its register convention depends on the CPU features.  An enum's
  payload unit past `i128` is `<k x i64>` (LLVM aligns it to its size, as
  `layout_of` does).  With `-g` a mask is an unsigned integer of its bytes.
* The driver links libm (`needs_libm`) when the IR declares an intrinsic
  LLVM may expand into libm calls (`llvm.round.*`, `llvm.fma.*`, ...).
* `arch_intrinsic` emits std.arch's intrinsics (`llvm.x86.ssse3.pshuf.b.128`,
  `llvm.x86.sse42.crc32.*`, `llvm.aarch64.neon.tbl1`, `llvm.aarch64.crc32*`).
* `cpu_has`: `cpu_features_global` (`.charmi.cpu_features`, an `i64`),
  `cpu_detect` (`charmi:cpu_detect`: x86 `cpuid` / `xgetbv` as `ir.InlineAsm`
  mapped by `X86_CPUID_BITS`, AArch64 `getauxval(AT_HWCAP)` by
  `AARCH64_HWCAP`), called from the start-up's `main` or registered with
  `add_constructor` (`llvm.global_ctors`) in a library build.  `init_llvm`
  calls `initialize_native_asmparser` (only the host's parser exists).
* `hint.unreachable` is a `LocatedUnreachable` with `!charmi.hint` metadata
  (the trap audit's tag).  debuginfo.py: a vector is `DW_TAG_array_type` with
  `DIFlagVector`.

### `linear dyn` (phase 5c, D-237)

* `mem_type(LinearDynType)` is `{ ptr, Allocator, ptr }`.
  `make_view` builds it from a `MakeLinearDyn` (the box's `ptr` / `alloc`
  fields by their LLVM indices, then the table) and reads `{ data, vtable
  }` through the reference of a `LinearDynView`.  A table with consuming
  entries is `ldyn_table_type(iface)`: 4h's `vtable_type` plus one `ptr`
  per consumer.  `consumer_callee` loads slot `consumer_field(k)` typed
  `charmi_fn_type((*mut u8, Allocator, params..), ret)`; `view_call` then
  passes the data pointer and the allocator (by pointer when it is
  indirect).  DWARF: a struct with `data`, `alloc` and `vtable`.

