# Desk: sources and judgements for docs/spec/10-compiler-and-standard-library.md

Per-item sources: desk-intrinsics.md (10.1), desk-langitems.md (10.3) keep the [probe]/[std doc]/[impl] tags; probes in probes-desk/.

## 10.2 / 10.4 (desk)
Sources: probes bi_field, bi_field_rt, bi_field_bad, bi_packed, bi_packed_union, bi_intrinsic_user, bi_anytype_user, bi_ctalloc(_ok), bc_* (@bit_cast domain), lay_sizes, lay_sizes2, lay_sizes3, lay_tags, lay_dyn, prelude_fmt.  std doc: std/embed.charmi header.  impl: @result_below unchecked, embed table version 1 and Dir field values, dyn/linear-dyn part order.
- @result_below trusted, not checked: KEEP (std-only promise; checking would need proofs std does not write).
- @embed_dir table layout (version 1, 48-byte records) and Dir{blob,0,n,0}: KEEP as a pair with std.embed (std reads it); may change together.
- dyn view = (data, table); linear dyn = (data, Allocator, table); vtable slot order: FREE (@bit_cast refuses them; no std code reads them).  Only sizes are observable via T.size.
- Struct field reordering (by alignment): FREE (spec already says unspecified).
- Inferred error set variant order: FREE.
- ?extern "c" fn niche (8 bytes): KEEP (std passes nullable C callbacks); 8.3 corrected.
- @bit_cast refuses enums/bool/vectors: KEEP; 3's enum sentence corrected.
- String literals not NUL-terminated: KEEP (std writes "\x00" itself).

## 10.1 (intrinsics sub-agent)

KEEP (recommended contracts; marked *implementation-defined until now* above):
- `@intrinsic` unknown name `T0001`; body-less module-level only (`I0002`); signature mismatch `T0001`: std's
  declarations must be checked or a std typo silently changes an operation.
- `atomic` add/sub/max/min integer-only: an arithmetic RMW on `bool`/pointer has no meaning.
- Atomics at compile time on a non-compile-time pointer `C0003`: the general comptime rule.
- `fiber.switch` fresh start (fresh cleared, limit installed, counts zeroed, fp/lr 0): std's scheduler relies on
  it; backtraces end cleanly.
- `fiber.switch` register sets: exactly the callee-saved set of each ABI plus MXCSR/x87 CW (x86-64); anything
  less breaks compiled code, more is free.  Saving FPCR on aarch64 is an open choice (FREE to add).
- `build.option` errors `K0003`, `gen_write` bad name `K0203`: diagnostics codes in the K family already
  documented by tooling.
- `heap.c_max_align` 16: correct for every supported target today; the contract is "what malloc guarantees".
- `hint.prefetch_at` locality unchecked: std's type checks it; the intrinsic is std-only.
- `math` counts refused on secret types: constant-time policy (spec 5.2 secrets).
- `mem.from_raw_parts` comptime bounds `C0004`: matches comptime UB detection elsewhere.
- run-time `lit`/`ast.*` `I0002`, `ident`/`gensym` `C0003`: tokens exist only at compile time.
- `sys.spawn_addchdir` absent on WASI, unresolved C facts `F0103` at link: fail at build, never at run time.
- `thread.set_stack_low` reserve 64 KiB, no-op without `@recursive`: the reserve is what `@recursive`'s
  stack-overflow guarantee is measured against.
- `valgrind.request` sequences / `F0104`: Valgrind's ABI, not ours.
- `@target_features` on a declaration only for `x86.*`/`aarch64.*` (`T0703`).

FREE (accidents the new design may change):
- Invalid ordering combinations reach the backend as `F0201`: the new compiler should reject them itself with a
  `T0001` naming the ordering (only std can write them; std.sync already rejects them).
- `cmpxchg_weak` never fails spuriously today (strong cmpxchg): allowed by the contract, not promised.
- NaN sign/payload of float results differs between compile time and run time: unspecified.
- `mem.uninit` read before write at compile time yields 0: the new interpreter should report `C0004` (undefined
  behaviour detected at compile time), as `hint.assume`.
- `build.gen_write` outside a running generator (run time or plain `comptime`) silently does nothing: should be a
  compile error (`gen.write` from a non-generator is a mistake).
- `sys.c_layout` on a target whose C layout does not fit std's buffers silently answers zeros: should be a build
  error naming the field.
- `value_barrier` removable when unused: harmless; the new design may make it side-effecting.
- Names accepted as intrinsics but never implemented (`math.min`, `max`, `abs`, `clamp`, `sign`, `pow`) and
  implemented ones std does not declare (`x86.aesenc`, `aesenclast`, `clmul`, `aarch64.aese`, `aesmc`,
  `pmull64`): not part of the contract; the new compiler implements exactly the 97 std declares.
- `--target-features=+crc32` (or `+sse4.2`) with an `x86.crc32c_*` call passes checking but aborts the backend
  ("Cannot select", exit 134); `--cpu=x86-64-v3` works [probe intr_misc].  A bug of the current implementation:
  the contract is that `--target-features` enables the instruction.
- `std.build.package_name()` outside a package: std's doc said `main`, the implementation answers "" (doc now
  says ""); either is acceptable, "" matches `program_name`/`package_version`.

## 10.3 (lang-items sub-agent)

- 10.x.1.1 global `main` symbol: KEEP: C tools, `nm`, debuggers and the C runtime need a C `main`.
- 10.x.1.2 `SIGPIPE` ignored for `Env` programs: KEEP: makes broken pipes an `IoError`, observable by every CLI.
- 10.x.1.2 RELRO before code, CPU detect once: KEEP as stated in 8.3; order FREE.
- 10.x.1.3 main stack +128 KiB, 64 KiB guard, retries: KEEP the guarantee "main-stack size usable, guard below"; the
  exact slack, rounding and retry count FREE.
- 10.x.1.3 test executable default 64 MiB: FREE: a driver choice.
- 10.x.1.4 status 71 and the message texts: KEEP status 71 (scripts see it); texts FREE.
- 10.x.1.5 wasm32 entry `__main_argc_argv`: KEEP (WASI command ABI).
- 10.x.1.6 `main() void|i32` calls no std, no leak check: KEEP: the std-free program form (9) must not need std.
- 10.x.1.7 std.env start-up call order (finish before reporting): KEEP: std and compiler must agree; names FREE as a
  pair with std.
- 10.x.1.8 payload's `format` used for the message: KEEP: matches 7.5's test rule; spec 7.3 should say it.
- 10.x.1.9 leak check also for `main(env: &Env)`: KEEP; fix `charmi help build`'s wording.
- 10.x.1.10 T0501 for non-enum / linear-payload error: KEEP (7.3 already implies it).
- 10.x.2.2 test numbering order: KEEP: `--list`, `--filter` and reports depend on it.
- 10.x.2.3 index argument, usage text, status 2: index protocol FREE (driver and runner are one program); status 2
  KEEP.
- 10.x.2.4 `alloc` is `std.heap.process()`, fixtures after `Env`: KEEP: leak counts of tests rely on it.
- 10.x.2.5 exit statuses 0/1 per verdict: FREE: the record on fd 3 is the verdict.
- 10.x.2.8 `CHARMI_FUZZ_*` variables: FREE: driver-to-runner plumbing.
- 10.x.2.9 bench selection, `CHARMI_BENCH`: KEEP `CHARMI_BENCH` (documented in std); selection FREE.
- 10.x.3.1 trap is generated code, one `write`, `_exit(101)`, path as given: KEEP status, text and stream; the
  routine's location and single-write FREE (single write is worth keeping for atomic lines).
- 10.x.3.2 no division/shift/index trap: KEEP: follows from 5.2, 5.3.
- 10.x.3.4 `gen_read` at run time traps with 101: FREE: better made a compile-time error.
- 10.x.3.5 F0204 compile-time only: KEEP.
- 10.x.3.6 status table: KEEP 0/1/101/134; 2 and 71 as above.
- 10.x.4.3 compiler never heap-allocates: KEEP: core to "all allocation is explicit" (5.4).
- 10.x.4.4 `Box.from_raw` / `unbox` for `linear dyn`: FREE: any std hook pair works; the view layout is internal.
- 10.x.4.5 comptime `page()` recognised by type name: FREE: mechanism; 6.1 states the guarantee.
- 10.x.4.6 `Allocator` recognised by name: KEEP (test parameter rule in 7.5).
- 10.x.5.3 `format` found by name and signature, not an interface: KEEP: 7.3 states it that way.
- 10.x.5.6 `fmt` in the prelude: KEEP (std docs and programs use it); add it to 7.5.
- 10.x.6.1 channels identified by source text, one arm per channel: KEEP: T0807 is stated that way in 7.4.
- 10.x.6.2-4 exact call names and shapes: FREE as a pair with std (both sides change together); the semantics in
  7.4 and turn()'s two-pass rule (6.5) KEEP.
- 10.x.6.6 arms on the stack, no cleanup: KEEP: a `select` must not allocate (it runs in fibers and OOM paths).
- 10.x.7.1 `@thread_spawn` form: KEEP: std's spawn functions are written against it.
- 10.x.7.3 P0202 reserves 1,024 / 256 / 4,096 bytes and fiber −16 KiB: FREE numbers; KEEP that P0202 counts the
  entry and the fiber record.
- 10.x.7.4 `@thread_start` and `set_stack_low` + 64 KiB: KEEP the attribute; the 64 KiB FREE.
- 10.x.7.5 foreign-thread limit at `@export` entry: KEEP: `@recursive` must be safe in C callbacks.
- 10.x.8.1 `Context` offsets: KEEP: std and the switch must agree; written once in std.
- 10.x.8.2 saved registers (incl. MXCSR / x87 CW, not FPCR): KEEP "callee-saved per ABI"; MXCSR/CW FREE.
- 10.x.8.3 fresh start (zero return address, `fiber_entry` clears `fresh`, sets limit, zeroes counts): KEEP the
  effects; the `charmi:fiber_entry` name FREE.
- 10.x.8.5 fiber stack layout: FREE: std's choice, only the record size enters P0202.
- 10.x.9.1 the four TLS words and their absence without `@recursive`: KEEP the two intrinsics' contract; names FREE.
- 10.x.10.1 native list: FREE: an optimisation; 10.x.10.2's invisibility KEEP.
- Symbol names `charmi:main`, `charmi:start`, `charmi:test_main`, `charmi:test_case.K`, `charmi:test:<module>:<k>`,
  `charmi:stack_limit`, `charmi:depth:<fn>`, `charmi:fiber_*`, `charmi:foreign_limit`, `charmi:c:<sym>`,
  `charmi:ldyn.*`, `charmi.overflow_trap`, `__charmi_rstart`: FREE: internal (local) symbols; only `main`, `@export`
  names and (static) the entry before `_start` are visible.
