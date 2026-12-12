# Inventory 2: what std, pkg, examples and the tools require of the compiler

Tree: /home/bforward/source/cp-next @ 1c487a2ed.  Paths are relative to it.  Black-box probes ran
`build/bin/charmc` (a wasm-built charmc, `build/wasm-bin/2dbe2b5ed7093200/charmc`) under `./x run`.
Counting method (sections 1 and 7): Python scans of every `*.charmi` file with `//` comments, `"..."` strings and `\\`
raw-string lines stripped before matching (scripts: scratchpad/inv/at2.py, sizes.py); counts are of textual
occurrences, so a macro's `quote` body counts once where written.

## 1. Builtins, intrinsics, attributes and compiler-known names used by std

### 1a. `@` builtins called as expressions (std counts; pkg / examples counts after `/`)

| Builtin | std uses (files) | pkg / ex | Example | Must do (source) |
|---|---|---|---|---|
| `@compile_error(msg)` | 1375 (74) | 2 / 18 | std/blake2_raw.charmi:49 | fail compile with C0005 when evaluated; type `never`; in std, reported at the user's innermost call with a note (06-comptime 6.1) |
| `@compile_error_at(at, msg)` | 171 (35) | 17 / 0 | std/embed.charmi:238 | same, reported at `at`: a token/node span, a `T.fields`/`T.variants` row, a type, `&xs[i]` of a comptime literal slice, or `@caller_span()` (6.4 "Errors from macros") |
| `@compile_warning(msg)` | 2 (1) | 1 / 0 | std/cli/parse.charmi:842 | warning C0006, type `void`; in std reported at the user's call (6.1) |
| `@caller_span()` | 43 (20) | 17 / 0 | std/embed.charmi:238 | comptime only (C0003 elsewhere): `Span` of the call that reached the function; user's innermost call into std (6.4) |
| `@bit_cast(T, x)` | 581 (72) | 8 / 33 | std/bench.charmi:41 | unsafe-only reinterpretation (7.1); used for pointer<->usize and pointer-type casts (e.g. std/sync/channels.charmi:870, 887); enum shows stored tag index (03 "Enums") |
| `@This()` | 71 (29) | 26 / 1 | std/collections.charmi:195 | the enclosing struct type (`const Self = @This()`); does not name the type inside `@satisfies` args (3.5) |
| `@type_of(x)` | 63 (17) | 14 / 0 | std/thread.charmi:685 | the static type of an expression (02 Tokens; 03 3.3); used inside `fmt`'s expansion (std/str.charmi:76) |
| `@field(v, name)` | 95 (23) | 10 / 0 | std/log.charmi:306 | field access by comptime name; `&@field(..)` is a place (std/meta.charmi:257) (02 Tokens; no detailed rule found: UNKNOWN exact rules) |
| `@tag_of(&e)` | 16 (7) | 0 / 0 | std/meta.charmi:61 | the variant index of an enum value (equals `v.tag` of `E.variants`), not the discriminant (03 "Enums") |
| `@payload_of(p, tag)` | 11 (6) | 0 / 0 | std/wire.charmi:1339 | (inferred from use) `?` of a reference to the payload of variant `tag` of the enum behind `p`; used with `?? return`; not in spec |
| `@comptime_alloc(T, n)` | 19 (7) | 1 / 0 | std/meta.charmi:123 | (inferred) comptime-only buffer of `n` `T`s returned as `*mut T`, written through `unsafe`; named in 6.1 "Comptime strings" only |
| `@comptime_slice(buf, n)` | 18 (7) | 1 / 0 | std/meta.charmi:130 | (inferred) turns a `@comptime_alloc` buffer into a comptime `[]T` that can become static data; not in spec |
| `@call(f, args..)` / `@call(x, name, args..)` | 2 (1) | 0 / 0 | std/rpc/server.charmi:1099 | call with tuple(s) spread as arguments; method form with comptime name (03 3.2 "Function types and calls from a tuple") |
| `@in_comptime()` | 2 (2) | 0 / 0 | std/compress/inflate.charmi:1062 | `true` in the interpreter; plain `if @in_comptime()` drops the other branch in each world (6.1) |
| `@embed_file("p", missing=, fetch=)` | 1 (1) | 33 / 11 | std/time/tzdata.charmi:17 | compiler reads file, value `&[N]u8` constant; package-confined (C0201); build input (6.1) |
| `@embed_dir("p", include=, exclude=, hidden=, build=, inputs=, env=)` | 1 (1) | 8 / 2 | std/embed.charmi:338 | constant `std.embed.Dir`; byte-table layout fixed by std/embed.charmi:10-15 (header u32 count + version, 48-byte records, sha256) (6.1) |
| `assert_free(T)` (no `@`) | 57 (3: math 36, mem 12, ct 9) | | std/mem.charmi:130 | compiler-provided comptime function (no std definition: `./x grep 'fn assert_free' std` finds none); `comptime assert_free(T)` at the start of a body skips the linear pre-check (06 6.2) |

Builtins documented but used nowhere in std/pkg/examples: `@set_eval_quota` (removed: N0001 with help, 6.1).
No `@target_arch` / `@target_os` exist (03 3.6).

### 1b. Attributes (on declarations, fields, variants, parameters, type expressions)

| Attribute | std (files) | pkg / ex | Example | Must do (source) |
|---|---|---|---|---|
| `@noescape` (param) | 662 (49) | 8 / 1 | std/awslc.charmi:19637, std/io.charmi:499 | checked promise a param is not kept (B0103); allowed on interface members, `fn` types, extern pointer params (04 4.4) |
| `@escapes` (param) | 0 | 0 / 0 | — | the opposite reservation (04 4.4); T0706 misplaced |
| `@repr(c)` / `@repr(c, packed)` | 375 (17): `c` 372, `c, packed` 3 | 0 / 5 (1 packed, in examples/rejected) | std/awslc.charmi:44; std/event.charmi:79; std/blake2_raw.charmi:204 | C layout; on `enum(T)` stores discriminant (07 7.2).  `packed` is NOT in docs/spec (only docs/proposals/c-interop.md:341): used for x86-64 `struct epoll_event` and blake2 param structs |
| `@link("lib")` | 8 (8): crypto, ssl, blake2, lz4, sqlite3, turbojpeg, iwasm, m | 0 / 0 | std/awslc.charmi:19613 | link a vendored static archive or a libc part (07 7.2) |
| `@export("sym"[, replace_libc])` | 25 (1: heap/cexport) | 1 / 5 (4 replace_libc) | std/heap/cexport.charmi:44; examples/scmjit/scmjit.charmi:57 | define a C symbol; `replace_libc` replaces a libc function (07 7.2) |
| `@stack_hint(N)` (extern fn) | 324 (17): 16384 x159, 2048 x61, 4096 x42, 512 x33, 8192 x14, 2097152 x13, 1024, 64 | 0 / 19 | std/awslc.charmi:19641 | declared stack use of a C function for P0202; default 64 KiB (05 5.5) |
| `@intrinsic("ns.name")` | 121 decls, 97 names (32 files) | 0 / 0 | std/arch.charmi:26 | body-less fn whose meaning the compiler supplies; table 1c (03 3.6 mentions only target intrinsics) |
| `@target_features("f")` | 14 (2): crc32 x6, crc x5, neon, ssse3, sse4.2 | 0 / 1 (avx2) | std/arch/x86.charmi:12 | extra LLVM target-features; calling from code without them needs `unsafe` (03 3.6) |
| `@satisfies(I, ..)` | 98 (36) | 4 / 7 | std/db.charmi:53 | compile-time check of structural satisfaction, T0301/T0704 (03 3.5) |
| `@send(bool)` / `@sync(bool)` | 59 / 66 (28/31) | 0 / 0 | std/collections.charmi:190 (`@send(T.send) @sync(T.sync)`), std/mem.charmi:579 (`true`) | override the computed Send/Sync properties; argument is a comptime bool expression; listed by audit (07 7.1, 7.4) |
| `@not_send` / `@not_sync` | 0 | 0 / 0 | — | spec only (07 7.4) |
| `@from` / `@from(E)` (variant) | 39 (20) | 23 / 51 | std/db.charmi:97 | error lifting into the enum (05 5.1; 02 grammar) |
| `@release` (method) | 47 (24) | 0 / 1 | std/event.charmi:242 | the release method `defer let` / `?T` release / derived release use, else `deinit`; two is L0205 (04 4.6) |
| `@audited("why")` | 7 (4) | 0 / 0 | std/crypto/ct.charmi:28 | no semantic effect; listed by audit; I0002/T0001 shape rules (07 7.1) |
| `@recursive(max_depth = N)` | 3 (1) | 0 / 7 | std/toml.charmi:905 | allows recursion; depth+stack prologue returning `StackExhausted`; `grow` is F0204 (05 5.5, 08 8.3) |
| `@result_below(param)` | 2 (1) | 0 / 0 | std/mem.charmi:128 | the `?usize` result is a proven index of the named slice (05 5.3) |
| `@thread_spawn(kind, stack, f)` | 32 (3): `scoped, F, f` x16, `fiber, stack_size, f` x6, `scoped, stack_size, f` x5, `thread, stack_size, f` x2, `fiber, F, f` x2, `scoped, B, body` x1 | 0 / 0 | std/thread.charmi:238, std/fiber.charmi:867 | marks a spawn function: the compiler checks the closure param at the call (C0005: no params, captures Send, plain spawn holds no loan, result Send/no refs/not never), and P0202 checks the closure's call tree against the comptime stack param (std/thread.charmi:10-17; 07 7.4).  Exact meaning of the three kinds: UNKNOWN beyond these comments |
| `@thread_start` | 1 (1) | 0 / 0 | std/thread.charmi:117 | the C trampoline `extern "c" fn thread_main` every thread starts in; P0202 entry root (std/thread.charmi:23-26) |
| `@annotation` | 29 (8) | 0 / 0 | std/json.charmi:48 | marks a struct as an annotation type (03 3.2) |
| `@doc("..")` | 0 | 0 / 1 | examples/protobuf/runtime/src/emit.charmi:288 | doc attribute; `///` is sugar (02 Tokens) |
| `@sealed`, `@cold`, `@no_trap`, `@unit_symbol` | 0 / 0 / 0 / 0 | `@no_trap` 1 in examples/rejected | — | spec only (07 7.3; 08 8.3; 05 5.2; 03 units) |

User annotations (annotation types from std, used through `@module.name` or a bare imported name; not compiler
attributes): std defines them in std/json.charmi (`field`, `untagged`), std/cli.charmi (`arg`, `app`), std/wire.charmi
(`packet`, `field`, `when`, `otherwise`, `sized_by`, `tagged_by`, `counted_by`, `bits`, `skip`), std/db/orm.charmi
(`primary_key`, `index`, `unique`, `default`, `references`), std/rpc.charmi (`requires`, `idempotent`, `public`),
std/compat.charmi, std/log.charmi, std/meta/annotation.charmi (test `note`, `plain`).  Uses in examples: `@wire.*`
~210, `@cli.*` 60, `@rpc.*` 7, `@orm.*` 5 (at2.py).  Compiler duty: resolve the dotted path as a type, evaluate the
struct literal once, store it for `std.meta.annotation.of_type/of_field` and `f.annotation(A)` (03 3.2).

### 1c. `@intrinsic` names (std declarations; 97 distinct names, 121 declarations)

| Namespace | Names (xN = declared N times) | First declaration |
|---|---|---|
| `arch.` | cpu_has (run-time CPU feature test; C0003 at comptime) | std/arch.charmi:26 |
| `bench.` | state (zeroed 1 KiB global), keep_addr (empty asm, memory clobber) | std/bench.charmi:18 |
| `build.` | feature, package_name, program_name, package_version, emit, option, profile, gen_write, gen_read, gen_fetched | std/build.charmi:28, std/build/gen.charmi:48 |
| `math.` | value_barrier (ct.charmi), count_ones, leading_zeros, trailing_zeros, byte_swap, reverse_bits | std/ct.charmi:27, std/math.charmi:476 |
| `float.` | sqrt, fma, floor, ceil, trunc, round, round_even, abs, copysign, minimum, maximum (each x2: f64, `_f32`) | std/math/float.charmi:46 |
| `fiber.` | switch (save callee-saved regs + sp into `from`, resume/start `to`), tls_slot(x2) (one thread-local word) | std/fiber.charmi:236 |
| `crypto.` | secure_zero(x2) (volatile memset 0) | std/heap.charmi:212 |
| `hint.` | likely, unlikely, assume, unreachable, prefetch_at | std/hint.charmi:12 |
| `heap.` | process_state(x7) (16 KiB zeroed private global, aligned 16), c_state, tls_stripe (thread-local word), leak_checked (comptime bool of `--leak-check`), c_free (`free_sized` or `free` per headers), c_max_align (`_Alignof(max_align_t)`) | std/heap/gpa.charmi:982 |
| `mem.` | leak, uninit, copy, set(x3), from_raw_parts, from_raw_parts_mut | std/mem.charmi:38 |
| `meta.` | lit, ident, ident_at, gensym, annotation.of_type, annotation.of_field, ast.lit, ast.binary, ast.field, build, build_variant, concat, fmt, name | std/meta.charmi:29 |
| `sys.` | spawn_addchdir (lowers to `posix_spawn_file_actions_addchdir` or `_np` per headers), c_layout (six words: stat offsets, pthread mutex/cond sizes), errno_location(x2) | std/sys.charmi:233 |
| `atomic.` | load(x2), store(x2), swap, cmpxchg, cmpxchg_weak, add, sub, and, or, xor, max, min, fence; `T` int <=64 bits, bool or raw ptr; order 0 Relaxed,1 Acquire,2 Release,3 AcqRel,4 SeqCst | std/sys.charmi:257-313 |
| `target.` | arch, os, cpu, is_static, has_feature | std/target.charmi:13 |
| `thread.` | set_stack_low (set `@recursive` stack limit) | std/thread.charmi:136 |
| `valgrind.` | request (client request) | std/valgrind.charmi:17 |
| `x86.` / `aarch64.` | pshufb, crc32c_u8/u16/u32/u64 / tbl1, crc32b/h/w/x | std/arch/x86.charmi:11, std/arch/aarch64.charmi:10 |

Note: several intrinsics declare dummy result types (`meta.build ... void`, `of_type ... ?void`); the compiler
supplies the real type (std/meta/build.charmi:22, std/meta/annotation.charmi:27).  Intrinsic signatures use
`anytype` params (std/meta.charmi:29), a type not in the spec grammar (inferred: intrinsic-only).

### 1d. Reflection members and comptime-only built-in types std relies on (03 3.2, 06 6.4)

`T.linear size align name kind_of fields variants decls has() satisfies() view copyable send sync child lanes
params result param_names unit MIN MAX BITS signed niche INF NAN EPSILON MIN_POSITIVE private_fields Error`;
rows `f.name ty offset owner doc is_pub param_names annotation()`, `v.name payload has_payload tag owner doc annotation()`,
`d.name is_fn is_method ty param_names`.  Built-in types without a std definition: `TypeKind`, `Field`, `Variant`,
`EnumLiteral`, `Tokens`, `Token`, `Group`, `Ast(K)`, `AstKind`, `Span`, `Vector(N,T)`, `Range(T,lo,hi)`,
`Option`/`Result` (names not in scope: probe N0001 "Charmi calls this `?T`"), `comptime_int`, `comptime_float`, `type`,
`never`, `anytype` (intrinsic params).  `std.units` is loaded by the compiler for `in` symbols (03 "SI symbols").

## 2. Compiler-known library items ("lang items")

| Item | std definition | Evidence the compiler treats it specially |
|---|---|---|
| Prelude: `List`, `Map`, `Set` | std/collections.charmi:188, :112, :115 (Map/Set forward to std/collections/map.charmi:63, :764) | 07 7.5 "The prelude"; probe p/prelude.charmi checks clean with no import |
| `String`, `Str` | std/str.charmi:560, :91 | 07 7.5; literal and `@embed_file` coerce to `Str` with UTF-8 check T0403 (03 3.4); `&s` -> `[]u8` coercion (03 3.4); ordering operators on `Str`/`String` (03 "Ordering") |
| `Allocator`, `AllocError` | std/mem.charmi:579, :28 (`RawAllocator` interface :544) | 07 7.5; 05 5.4 (free view of `RawAllocator`; OOM at `main` prints `error: Out of memory: an allocation failed.`) |
| `IoError` | std/io.charmi:26 | 07 7.5 |
| `Env` | std/env.charmi:34 (`@sync(true) linear struct`) | 07 7.3: `pub fn main(env: &Env) !void` or `env: Env`; start-up builds it and calls `finish` |
| `fmt` | std/str.charmi:58, a macro (`..Ast(.Expr)` -> `Tokens`) | in prelude per docs/std/03-strings-and-printing.md:27 and probe; NOT in 07 7.5's prelude list (disagreement).  Format string checked in std itself: `format.check` / `format.why` at comptime (std/str.charmi:76) -> C0101-style errors come from std (inferred) |
| `testing` (module) | std/testing.charmi | in scope in a file with a `test` block (07 7.5); probe: `try testing.expect(true)` without import passes |
| `Vector`, `Range`, `TypeKind` | built in | probe resolves them with no import |
| `Option(T)` / `Result(T,E)` | none (built in); `?T`, `E!T` sugar | 03 "Optionals", "Results"; probe: names are N0001 |
| `Box(T)` | std/mem.charmi:723 | not prelude (probe N0001 help "add `import std.mem.Box`"); `linear dyn I(b)` takes a `Box` (03 3.5) |
| Format protocol `Format` | std/str/format.charmi:42 (`fn format(self:&Self, w: dyn io.Writer) io.IoError!void`); re-exported std/str.charmi:40 | 07 7.3 (main's `Err` printed via it); 07 7.5 (test errors) |
| Writer `println`/`print` | std/io.charmi:494-535 interface method macros; `Env.println/print/eprintln/eprint` std/env.charmi:64-81 | 3.5 "Method macros": interface macro applies to every satisfying type |
| Iteration for `for` | any type with `next(self:&mut Self) ?X`; else `iter(self)` / `iter_mut()` (for `&mut v`); arrays, slices, `List` (as `as_slice()`), ranges; `for try` over `next` returning `E!?X` | 05 5.1 (line 10), 5.3 (lines 37-38); probe p/iter.charmi (custom `next`, `&xs`, `enumerate()`) runs |
| `List` indexing / coercion | `as_slice`, `as_mut_slice` std/collections.charmi:346, :361 | 03 3.4 (`&xs` -> `[]T`); 05 5.3 (`xs[i]` is `xs.as_slice()[i]`, accessor proofs `List.len` etc.) |
| `mem.Order` | std/mem.charmi:25 | `a.cmp(b)` returns it (03 "Ordering") |
| `mem.disposable`, `mem.dispose`, `mem.Deinit` | std/mem.charmi:464, :474, :396 | 04 4.8/4.9, 06 6.3 |
| `mem.leak`, `mem.uninit` | std/mem.charmi:40, :46 (`@intrinsic`) | unsafe-only (07 7.1) |
| `meta.release_fields` | std/meta.charmi:175 (macro) | 04 4.9 |
| `meta.build.build` / `build_variant` | std/meta/build.charmi:22, :44 (intrinsics) | 03 3.2 |
| `meta.annotation.of_type/of_field` | std/meta/annotation.charmi:27, :39 (intrinsics) | 03 3.2 |
| `meta.text.concat/fmt/name` | std/meta/text.charmi:18-37 (intrinsics) | 06 6.1 "Comptime strings" |
| `meta.lit/ident/ident_at/gensym`, `meta.ast.*` | std/meta.charmi:29-52, std/meta/ast.charmi (intrinsics) | 06 6.4 |
| `meta.send/sync/size/align`, `meta.TypeSet` | std/meta.charmi:146-168, :100 | 03 3.2, 06 6.1 |
| `std.build` (`feature`, `option`, `profile`, `package_name`, `package_version`, `program_name`, `emit`; `std.build.gen` I/O) | std/build.charmi:28-69, std/build/gen.charmi:48-67 | 07 7.6 Features/Options/Build artifacts; generators |
| `std.target` (`arch`, `os`, `cpu`, `is_static`, `has_feature`, `is_*`) | std/target.charmi:13-67 | 03 3.6.  Disagreement: 03 3.6 says these enums "have no `==`", but std uses `target.arch == .X86_64` (std/sys/seccomp.charmi:140, std/sys/linux.charmi:62) and 03 "Equality" defines derived `==` |
| `std.embed.Dir`/`Entry` | std/embed.charmi:136, :22 | value of `@embed_dir` (6.1); layout fixed by std (std/embed.charmi:10-15) |
| `std.units` | std/units.charmi | loaded by the compiler for `N in U` (03 "SI symbols") |
| `std.hint` | std/hint.charmi:12-31 | 03 "Optimizer hints"; `assume`/`unreachable` unsafe |
| `std.ct` / secret types | std/ct.charmi (`value_barrier` intrinsic) | 03 "Secret types" (`declassify`) |
| `std.arch.cpu_has` | std/arch.charmi:26 | 03 3.6 (constant-false for another arch; branch folding) |
| Concurrency: `thread.spawn/Scope/scope/try_scope/Group/TryGroup/Pool/JoinHandle/Task`, `fiber.Scheduler/scope` | std/thread.charmi:239-836, std/fiber.charmi | `@thread_spawn` attribute; 07 7.4; Send/Sync checks C0005 |
| `select` lowering | `pub(package)` `Select`, `SelectArm(T)` in std/sync/channels.charmi:662, :856; `select_arm()` on `Sender`, `Receiver`, `Consumer` (std/sync.charmi:188, 229, 288), `Tx`/`Rx` (std/sync/owned.charmi:141, 213), `Watcher` (std/sync/watch.charmi:244), `Cancel` (std/sync/cancel.charmi:51); `Select.init(arms, biased, seed)`, `timer_after`, `mix_into`, `recv`/`closed`/`send(.., sel)` | std comments "the compiler writes these calls" (std/sync/channels.charmi:654, :897); 07 7.4 `select`.  Exact call sequence: UNKNOWN (only the std side is visible) |
| `std.sync.Cancel` | std/sync/cancel.charmi:31 | `closed()` arm in `select` (07 7.4) |
| Program start-up | private fns in std/env.charmi: `from_os(argc, argv, envp) Env` :237, `start_ok(check) i32` :256, `start_ok_all()` :272, `start_err(variant)` :290, `start_err_out() ErrOut` :301, `start_err_done(r)` :308 | std/env.charmi:226-230 "The program's generated `main(argc, argv, envp)` ... builds the `Env` with `from_os` and reports `main`'s result with `start_ok` / `start_err`.  User code cannot name them."; 07 7.3 error printing rules (Format, variant doc, variant name), exit 1 |
| Main thread stack | start-up `mmap`s the stack with a `PROT_NONE` guard and `pthread_attr_setstack`, size `--main-stack` (default 8 MiB) | 08 8.3; 05 5.5 |
| Exit/abort/fatal | `process.exit(code: u8) never` std/process.charmi:30 -> `sys.exit_now` (`_exit`) std/sys.charmi:1388; `process.abort()` unsafe :35; `process.fatal(fmt, ..)` macro :52 (writes `path:line:col: fatal: ` and exits 101) | 05 5.6 |
| Overflow trap | no std function (`./x grep 'arithmetic overflow' std` finds only fatal's doc): compiler-emitted cold call writing `path:line:col: arithmetic overflow in `+`` and exit 101 | 05 5.2.  Trap routine's location: UNKNOWN (not in std) |
| Test runner | `charmi:test_main` generated by `charmc test` calls private std/testing.charmi fns `runner_pass()` :1183, `runner_fail(name, Failure)` :1201, `runner_error(name, variant)` :1215, `runner_error_out()` :1231, `runner_error_done(r)` :1236; records on fd 3: `ok`, `fail <desc>`, `skip <msg>`, `error <NAME>`, `leak N B`; WASI: `CHARMI_VERDICT_FILE` | std/testing.charmi:1174-1260 |
| `opt?` on None in a test | `testing.none_failed(msg)` std/testing.charmi:564, message ``EXPR` is None at FILE:LINE:COL` | std comment "charmc calls it"; 07 7.5 |
| `expect COND` | `testing.expect_that` macro std/testing.charmi:220 | 07 7.5 |
| Test fixtures | `testing.Context.init(name)`, `testing.fixture(T, &mut ctx)?`, `defer testing.teardown(T, x)`; types with `pub fn test_fixture(t:&mut testing.Context) !Self` | std/testing/fixtures.charmi:8-19 (exact desugaring) |
| Fuzz blocks | `testing.fuzz_run("name", fn (st) { let xs = st.arg("xs", []u8); ..; body })?`; `pub fn arbitrary(f:&mut testing.Fuzz) Self` | std/testing.charmi:1300-1306; 07 7.5 |
| Bench blocks | `measure { body }` is `while measure_next() { body }` (private std/bench.charmi:99); `keep(x)`; records `sample ITERS CPU_NS WALL_NS ALLOCS` on fd 3; budget env `CHARMI_BENCH` | std/bench.charmi:1-11 |
| Snapshots | `expect_snapshot` macro std/testing.charmi:558; texts sent to `charmc test` on the verdict pipe | std/testing/snapshot.charmi:8-10, :77 |
| Leak check | `heap.leak_checked()` intrinsic (comptime `--leak-check`); start-up `start_ok(check)` counts live blocks of the process allocator; `--leak-check=all` adds C allocator (`start_ok_all`); per-test check in `runner_pass` | std/env.charmi:254-285, std/heap/gpa.charmi:989 |
| `--c-malloc=charmi` | driver adds module `std.heap.cexport` (25 `@export`s of the malloc family) to the module graph | std/heap/cexport.charmi:1-11; 08 8.3 |
| Comptime heap | `std.heap.page()` std/heap.charmi:205 is the comptime heap at compile time | 06 6.1 |
| Comptime-native fast paths | `std.compress.{inflate,gzip,zlib}` "charmc runs natively" std/compress/inflate.charmi:1061; `std.math.float` evaluates bit-identically | 06 6.1 |
| `json.parse_const` / `decode_const` | std/json.charmi | 06 6.1 (C0005 at comptime); plain functions (comptime arguments computed, 6.1) |
| fmt plugins | `std.syntax.Rule`; a plugin module's `pub const rules` read as constant data by `charmc fmt` | std/syntax.charmi:1-20 |
| Program-name/`charmi:` symbols | `charmi:test_main`, `charmi:fiber_entry` (calls a fresh context's `run(arg)`) | std/testing.charmi:1176, std/fiber.charmi:232 |
| Prelude-name hiding | a local declaration of the same name hides a prelude name | 07 7.5 |

## 3. Runtime and ABI facts std and vendored C depend on

| Fact | Source |
|---|---|
| Only ABI string used: `extern "c"` (std 682 occurrences: 30 blocks, 4988 block fns, 14 `extern "c" fn NAME {..}` definitions, 638 `extern "c" fn(..)` types); variadic decls (`fcntl(fd, cmd, ...)`) | sizes.py; std/sys/macos.charmi:57; 07 7.2 |
| `pub(package) extern "c" { .. }` blocks (visibility on a block) | std/sys/wasi.charmi:18 |
| Struct layout shared with C: `@repr(c)` x372, `@repr(c, packed)` x3, `@repr(c) union` (std/awslc.charmi:26); `@repr(c) enum(i32)` stores discriminant | attrs.txt; 07 7.2 |
| Fiber `Context` is `@repr(c) { sp, fresh, run: fn(*mut u8) never, arg, limit }`; "codegen reads it by these offsets (codegen.FIBER_CTX_*)" | std/fiber.charmi:244-254 |
| Fiber switch saves callee-saved registers + sp, starts fresh contexts through `charmi:fiber_entry`; keeps `@recursive` limit and activation counts across switches; FIBER_RESERVE 16 KiB, stacks 32 KiB..1 GiB | std/fiber.charmi:228-271 |
| Threads: std maps each thread's stack (guard page, `pthread_attr_setstack`) on Linux; macOS uses `pthread_attr_setstacksize` + `pthread_get_stackaddr_np`; trampoline `@thread_start extern "c" fn thread_main` calls `set_stack_low` | std/thread.charmi:10-26, :114-137 |
| TLS: thread-local words via intrinsics `fiber.tls_slot`, `heap.tls_stripe`; `@recursive` limits are thread-local; static builds use local-exec TLS | std/fiber.charmi:241, std/heap/gpa.charmi:299; 08 8.3 |
| Process-global zeroed state: `heap.process_state` 16 KiB aligned 16 (llvm words @1008, fd lock @1020, parking lot @1024, counters, process Gpa); `bench.state` 1 KiB | std/heap/gpa.charmi:982-987, std/sys.charmi:244 |
| Atomics: LLVM `load atomic`/`store atomic`/`atomicrmw`/`cmpxchg`(weak)/`fence` on ints <= 64 bits, bool, raw pointers; no vector atomics | std/sys.charmi:257-313; 03 3.6 |
| Futex-free parking lot over pthread mutex/cond; compiler checks the target's pthread type sizes fit; `struct stat` <= 256 bytes and offsets from headers (`sys.c_layout`) | std/sys.charmi:236-242, :410-418, :698-701; 08 8.3 "target's C headers" |
| errno through the headers' `errno` function (`__llvm_libc_errno`, `__errno_location`, `__error`) via intrinsic `sys.errno_location` | std/sys/errno_slot.charmi:11; 08 8.3 |
| 128-bit integers: `i128`/`u128` 117 occurrences in std (str/num, str/parse, time/core, uuid, toml, testing, math) | sizes.py |
| Vectors: `Vector(` 17 in std (simd, arch); `<N x T>`, masks `<N x i1>`; no C ABI for vectors | 03 3.6; 08 8.3 |
| No inline `asm` in source (0 occurrences); `bench.keep_addr` is an intrinsic empty asm | sizes.py; std/bench.charmi:21 |
| Stack: `@stack_hint` on 324 std extern fns; default 64 KiB; frame sizes from LLVM stack-size section; main 8 MiB | 05 5.5 |
| Strict floats, no FMA contraction, no fast-math; libm from LLVM-libc (`std/math/libm.charmi` `@link("m")`, 49 fns) | 03 "Strict floats"; std/math/libm.charmi:13 |
| `usize`/`isize` 64-bit on every target incl. wasm32 (C pointer 4 bytes: `sys.PTR_SIZE`) | 03 primitive table; std/sys.charmi:1380-1384 |
| Static Linux: static-PIE, LLVM-libc full build (`crt1.o`, `libc.a`, compiler-rt builtins), self-relocation entry before `_start`; macOS: libSystem only | 08 8.3 |
| Malloc family: Scudo default, or std.heap.cmalloc via `--c-malloc=charmi` (25 exports in std/heap/cexport.charmi) | 08 8.3 |
| Vendored C libs linked by std: aws-lc (`crypto`, `ssl`), blake2, lz4, sqlite3, turbojpeg, wamr (`iwasm`), LLVM (std/llvm/c.charmi 837 extern fns) | attrs.txt; extern counts |
| x86_64-specific: `struct epoll_event` packed (`@repr(c, packed)`); seccomp `AUDIT_ARCH_X86_64`; `std.arch.x86` intrinsics (`pshufb` ssse3, `crc32c_*` sse4.2/crc32) | std/event.charmi:76-80; std/sys/seccomp.charmi:59,140; std/arch/x86.charmi |
| aarch64-specific: `O_DIRECTORY` 16384 / `O_NOFOLLOW` 32768 (vs 65536/131072); seccomp `AUDIT_ARCH_AARCH64`; `std.arch.aarch64` (`tbl1` neon, `crc32*` crc); macOS AArch64 only Apple target | std/sys/linux.charmi:62-63; std/arch/aarch64.charmi |
| wasm32-specific: `PTR_SIZE` 4; `MAX_RW` 16 MiB on WASI; std/sys/wasi.charmi stubs (ENOSYS); thread/net/event/fiber F0204 when reached; fd 3 replaced by `CHARMI_VERDICT_FILE`.  Disagreement: std/sys/wasi.charmi:6 says the C library is wasi-libc (WASI SDK); 08 8.3 says wasm32 links LLVM-libc built for wasm32 | std/sys.charmi:1375-1384; std/sys/wasi.charmi:1-15; std/testing.charmi:1242 |
| macOS-specific: std/sys/macos.charmi (23 extern fns: `kqueue`, `kevent`, `__ulock_wait2/wake`, `_NSGetExecutablePath`, `pthread_get_stackaddr_np` ...) | std/sys/macos.charmi:47-92 |
| Target branches in std: `is_macos` 46, `is_linux` 26, `is_wasi` 25, `is_windows` 9, `is_wasm32` 6, `.Aarch64` 5, `.X86_64` 4, `.Wasm32` 4 across 18 files (most: std/fs/watch, std/testing/fuzz_runner, std/sys, std/process) | scan |
| Windows: `TargetOs.Windows` exists and std branches on it (cli/app, service), but no Windows target triple is supported (08 8.3 lists 4 targets) | std/target.charmi; 08 8.3 |

## 4. Command surface

Sources: `charmc help` and `charmc help CMD` (probe: `./x run -- build/bin/charmc help [CMD]`, version `charmi 0.1.0 (edition 2026; charmc 80cacb2d75f8)` from `charmc -V`), docs/tooling.md, docs/lsp.md, docs/getting-started.md section 9, docs/spec/07 sections 7.5-7.6, docs/spec/08 sections 8.5-8.7, docs/bootstrap.md (bootstrap only, no CLI of its own read here).
`charmc` and `charmi` are the same program (help line 1). "Tests" column = number of files under tests/ that mention the command near `charmc|charmi` (regex `charm(c|i)...CMD`, inferred, over 4224 files) / files with the quoted word `"CMD"` in a file that mentions charm*; "-" none.

### 4.1 `charmc help` main listing (probe: `charmc help`)
Exit status line: `0 success, 1 errors, 2 usage or internal errors`. Without FILE a command works on the package around cwd (nearest charmi.toml); `charmi run FILE.charmi` runs a single file.
Groups: Start (new, init); Build (run, build, check, test, bench, fuzz, watch, fmt, audit, doc, man, package); Dependencies (add, remove, tree, query, update, fetch, vendor); More (bindgen, clean, cache, target, toolchain, gdb, lldb, help, explain, lsp, debug, `-V`).

### 4.2 Commands and flags

| Command | Flags / forms (grouped) | Meaning | Tests (cli-form / quoted) | Source |
|---|---|---|---|---|
| `new PATH` | `--lib`, `--template web`, `--name NAME`, `--vcs git\|none` | make dir + package (charmi.toml, src/main.charmi, .gitignore) | 28/12 | probe: help new |
| `init [PATH]` | same as new | package in an existing dir, overwrites nothing | 13/22 | probe: help init |
| `run [FILE...] [build opts] [-- ARGS]` | `--bin NAME`, `-p/--package`, `--workspace`, `--exclude`, `-q`, `-v`, `--json`, `--release`, `--profile NAME` | build to temp dir and run; exit status = program's | 114/60 | probe: help run |
| `build [FILE...]` | `-o OUT`, `--release`, `--profile NAME`, `-O0 -O1 -O2 -O3 -Os`, `-g`, `-g0`, `--emit-llvm[=PATH]`, `--emit-deps PATH`, `--emit-artifacts[=DIR]`, `--emit-obj PATH`, `--link-arg FLAG` (also `=FLAG`), `--target TRIPLE`, `--cpu NAME`, `--target-features +a,-b`, `--main-stack SIZE`, `--max-grow-stack SIZE`, `--threads N`, `--leak-check[=all]`, `--static`/`--no-static`, `--pie`/`--no-pie`, `--c-malloc=scudo\|charmi` (or `--c-malloc V`), `--valgrind`, `--sanitize=address`, `--seal-report`, `--llvm-libc DIR`, `--error-format=human\|short`, `--stdlib DIR`, `-I DIR`/`--path DIR`, `--package-cache DIR`, `--no-cache`, `--explain-cache`, `--locked`, `--locked-toolchain`, `--offline`, `--allow-host HOST`, `--features A,B`, `--no-default-features`, `--all-features`, `--all`, `--option NAME=VALUE`, `--no-remote-cache`, `--remote-cache-write`, `--timings`, `--stack-report`(docs only), `--daemon`/`--no-daemon`, `--affected[=REV]`, `-j N/--jobs N`, `--keep-going`, `-p/--package`, `--workspace`, `--exclude`, `-q`, `-v`, `--json`, `--bin NAME`, `--bins`, `--variants "FLAGS;FLAGS" -o DIR` | compile to native exe: `target/<profile>/NAME` (`target/<profile>/<triple>/` with --target) | 122/114 | probe: help build; docs/tooling.md "--stack-report" |
| `check [FILE...\|--tests]` | `--tests`, `--emit-deps PATH`, `--error-format=human\|short`, `--stdlib`, `-I`, `--features`, `--option`, `-p/--package`, `--workspace`, `--exclude`, `-q`, `-v`, `--json`; also accepts build's `--release/--profile` (no effect), `--timings`, `--explain-cache`, `--no-cache`, `--affected`, `-j`, `--keep-going`, `--locked-toolchain`, `--offline`, `--daemon` | front end + CIR checks, no codegen (`--tests`: whole package incl. `*_tests` and `tests/`, front end only, no CIR checks) | 132/101 | probe: help check, help build; docs/tooling.md "Checking the tests" |
| `test [FILE...\|DIR]` | `--filter TEXT` (repeatable), `--exact`, `--list`, `--fail-fast`, `--update-snapshots`, `--shuffle`, `--sim`, `--seed N`, `--fuzz-cases N`, `--fuzz-time S`, `--jobs/-j N\|auto`, `--timeout SECS` (default 60, 0 none), `--no-run`, `--release\|--profile`, `-O*`, `-g/-g0`, `--emit-llvm`, `--link-arg`, `--target`, `--cpu`, `--target-features`, `--main-stack`, `--error-format=human\|short`, `--stdlib`, `-I`, `--features`, `--no-default-features`, `--all-features`, `--all`, `--option`, `--json`, `--variants ... -o DIR`, `--valgrind`, `--sanitize=address`, `--static`, `--bin NAME` | build `test` blocks into one exe, run each test in its own process | 128/65 | probe: help test; docs/spec/07 7.5 |
| `bench [FILE...\|DIR]` | `--filter`, `--exact`, `--list`, `--time SECS` (default 1), `--samples N`, `--save NAME` (writes target/bench/NAME.json), `--compare NAME`, `--json`, `--timeout SECS`, `--profile NAME`, `-O*` | time `bench` blocks (release profile default) | 6/4 | probe: help bench |
| `fuzz [NAME] [FILE...\|DIR]` | `--cases N`, `--time SECS`, `--seed S` (dec or 0x), `-j/--jobs N`, `--filter`, `--exact`, `--list`, `--fail-fast`, `--json`, `--timeout`, `--no-run`, `--release\|--profile`, `-O*`, `--target` | run `fuzz` targets until failure/limit/SIGINT; corpus `fuzz/corpus/<name>/<hash>.bin` (`CHRMFUZ1`, spec 7.5) | 4/2 | probe: help fuzz |
| `watch [CMD [ARGS]]` | `--no-clear`, `-q`, `--ignore GLOB` (repeatable); CMD in check, build, run, test, bench, fmt (default check) | rerun CMD on each save | 2/1 | probe: help watch |
| `fmt [FILE\|DIR\|-]...` | `--check`, `--list`, `--rule FILE` (repeatable; `builtin[:NAME,..]`), `--examples`, `--error-format=human\|short` | format in place / stdin to stdout; `// fmt: ignore-file` skips | 54/22 | probe: help fmt |
| `audit [FILE\|DIR\|std]` | `--format=human\|json`, `--target`, `--deny-unsafe`, `--deny-audited`, `--require-safety`, `--no-tests`, `--include-std`, `--stdlib`, `-I`, `--link-arg`, `--package-cache`, `--error-format` | list `unsafe` + FFI surface per package; front end only | 20/6 | probe: help audit |
| `doc [std\|DIR]` | `--open`, `--private`, `-o DIR`, `--stdlib DIR` | HTML docs into target/doc; doc examples run by `charmi test` as `doc: NAME (line N)` | 15/9 | probe: help doc |
| `man [CMD]` | `--raw`, `-h/--help` | build with `--emit-artifacts`, show generated man page (`man -l`; roff when not a tty) | 2/2 | probe: help man |
| `package` | `--target T` (repeatable), `--all-targets`, `--format F,..` (deb rpm oci zip brew), `--prebuilt FILE` (or `NAME=FILE`), `--sign KEYFILE`, `--passphrase-file FILE`, `--dry-run`, `--json`, `--show PATH`, `--unsigned`, `--locked`, `--allow-toolchain-mismatch`, `-h`; sub: `package keygen [--out PATH] [--pub PATH] [--passphrase-file FILE\|--no-passphrase]`, `package verify FILE [--pub FILE\|--public-key BASE64] [--sig FILE]`, `package verify FILE --reproduce [--prebuilt FILE]` | release archives .tar.gz (+deb/rpm/oci/zip/brew), .sha256, SHA256SUMS, minisign `.minisig` | 167/15 (`--all-targets`: 0) | probe: help package; spec 7.6 |
| `add DEP` | `PATH`, `NAME --path PATH`, `HOST/OWNER/REPO[@TAG]`, `URL [--tag T\|--branch B\|--rev C] [--subdir DIR]`, `--dev`, `--optional`, `--features a,b`, `--package-cache DIR` | add dependency to charmi.toml, fetch, write charmi.lock | 19/27 | probe: help add |
| `remove NAME...` | `--dev` | drop dependencies, rewrite lock | 10/2 | probe: help remove |
| `tree` | `-p NAME`, `--workspace`, `--depth N`, `--features`, `--locked`, `-v`, `--json`, `--outdated`, `--check`, `--why NAME` | dependency tree from lock + cache (no network) | 19/7 | probe: help tree |
| `query` | `members`, `deps [-p NAME] [--transitive] [--dev]`, `rdeps NAME [--transitive] [--dev]`, `why NAME [--from START]`, `affected [REV] [--dev]`, `--json` | workspace package graph, one name per line | 2/4 | probe: help query |
| `update [NAME...]` | `--offline`, `--dry-run`, `--allow-host HOST`, `--package-cache DIR`, `--error-format` | move tag/branch deps to current commits | 15/6 | probe: help update |
| `fetch` | `--offline`, `--locked`, `--verify`, `--allow-host`, `--package-cache`, `--error-format` | download deps, write charmi.lock | 12/10 | probe: help fetch |
| `vendor [DIR]` | `--offline`, `--locked`, `--package-cache` | copy resolved git deps into `vendor/` + `vendor/charmi-vendor.txt` | 5/5 | probe: help vendor |
| `bindgen HEADER` | `-o OUT.charmi`, `--target`, `--clang-arg ARG`, `--allow REGEX`, `--block REGEX`, `--link LIB`, `--pub`, `--error-format` | C header to `extern "c"` decls via libclang (exit 1 header errors) | 55/6 | probe: help bindgen |
| `clean` | `-p NAME`, `--cache` | remove target/ (and cache) | 6/7 | probe: help clean |
| `cache` | `dir`, `stats`, `verify [--sample N\|--all]`, `clean [--dry-run]`; env `CHARMI_CACHE_MAX`, `CHARMI_NO_CACHE`, `CHARMI_REMOTE_CACHE`, `CHARMI_REMOTE_CACHE_WRITE`, `CHARMI_NO_REMOTE_CACHE` | build cache (spec 8.7); namespaces ast, check, obj, build, gen, step, ct, fmt, pkg, std-ast, cheaders, compiler | 28/19 | probe: help cache; spec 8.7 |
| `target` | `list [--json]`, `add TARGET`, `remove TARGET`; env `CHARMI_NO_AUTO_TARGET` | cross targets: x86_64-unknown-linux-llvm (x86_64-linux), aarch64-unknown-linux-llvm (aarch64-linux), aarch64-apple-darwin (aarch64-macos), wasm32-wasi | 45/21 | probe: help target |
| `toolchain` | `show`, `pin` (env `CHARMI_LOCKED_TOOLCHAIN`) | compiler identity / workspace pin | 8/5 | probe: help toolchain |
| `gdb`, `lldb` | `--print-init`, passthrough args | debugger with pretty-printers | 2/1, 2/1 | probe: help gdb |
| `help [CMD]` | `charmc help help` is `error: no command `help`` (probe) | list commands / options | 24/20 | probe |
| `explain CODE\|NAME...` | none | print registry record + explanation | 6/1 | probe: help explain |
| `lsp` | `--stdio` (accepted, ignored), `--log-file PATH`, `--version` (prints `charmc-lsp 0.1.0`) | language server, LSP 3.17 on stdio | 45/7 | probe: help lsp; docs/lsp.md "Running it" |
| `debug WHAT [FILE...]` | WHAT = `tokens`, `ast`, `modules`, `test-modules`, `hir`, `cir`, `cir-lowered`, `llvm-raw PATH`; options of check/test/build; several FILEs under `== FILE` lines | internal views; output formats defined in docs/internals (not read) | 7/3 | probe: help debug |
| `-V` | `charmc -V` prints `charmi 0.1.0 (edition 2026; charmc 80cacb2d75f8)`; `charmc help -V`/`version` are errors | version | n/a | probe |
| `code VERB` | NOT in the main `charmc help` list; `charmc code --help` and `charmc help code` print the verb table. Flags: `--json` (NDJSON, `"v":1`), `--stats`, `--daemon`/`--no-daemon`, `--dry-run`, `--check`, `--full`; verbs below | semantic queries / edits from the LSP engine | 106/61 | probe: help code; docs/tooling.md "`charmi code`" |
| `daemon start\|stop\|status` | NOT in the main list; `charmc help daemon` works. Config `[daemon] enabled = true` / `build = true` in `$XDG_CONFIG_HOME/charmi/config.toml` | build daemon, one per user | 4/4 | probe: help daemon; docs/tooling.md |
| `completion`, `version` | not commands (probe: `error: no command`) | | | probe |

Unknown option: `error: unknown option `--x` (did you mean `--y`?)` + usage + `run `charmi help check``, exit 2 (probe: `check --nope`). Not accepted by `check` (probe): `--color`, `-W`, `-D`, `-Wall`, `--error-limit`, `--max-errors`.

### 4.3 Flag test usage (files under tests/ containing the flag string; inferred, counted by substring)

`--error-format=short` 65; `--error-format=json` 4 (not in `help` text, see 4.6); `--error-format=human` 2; `--json` 26; `--timings` 2; `--stack-report` 2; `--release` 12; `--profile` 4; `--emit-llvm` 68; `--emit-obj` 28; `--emit-deps` 11; `--emit-artifacts` 4; `--filter` 12; `--exact` 6; `--list` 27; `--fail-fast` 2; `--update-snapshots` 2; `--shuffle` 2; `--sim` 2; `--seed` 12; `--fuzz-cases` 2; `--timeout` 8; `--no-run` 7; `--features` 11; `--option` 12; `--target` 81; `--leak-check` 36; `--valgrind` 2; `--sanitize` 2; `--check` 46; `--rule` 25; `--examples` 4; `--format=json` 6; `--deny-unsafe` 5; `--require-safety` 1; `--deny-audited` 2; `--affected` 9; `--locked` 6; `--offline` 8; `--no-cache` 16; `--explain-cache` 2; `--main-stack` 16; `--threads` 6; `--keep-going` 3; `--workspace` 6; `--bin` 2; `--bins` 2; `--variants` 22; `-O2` 106; `-O0` 59; `--static` 34; `--pie` 2; `--c-malloc` 11; `--link-arg` 28; `--stdlib` 57; `--time` 10; `--samples` 4; `--save` 5; `--compare` 2; `--dry-run` 37; `--daemon` 4; `--no-daemon` 6; `--stats` 10; `--print-init` 2; `--raw` 4; `--open` 3; `--private` 2; `--no-clear` 2; `--all-targets` none; `--prebuilt` 6; `--sign` 2; `--reproduce` 2; `--tests` 5; `--verbose` 22; `--quiet` 3; `--remote-cache-write` 1; `--locked-toolchain` 2; `--debug-prefix-map` 2; `--max-grow-stack` 2; `--cpu` 6; `--target-features` 2; `--no-default-features` 2; `--all-features` 2; `--package-cache` 6. (probe: python count over tests/)

### 4.4 `charmi code` verbs (docs/tooling.md "`charmi code`: semantic queries"; identical table in probe `charmc code --help`)

| Verb | Kind | Args | Meaning |
|---|---|---|---|
| find | read | `TARGET...` | definition range, signature, doc, uses |
| refs | read | `TARGET... [--in PATH]` | uses by file and declaration |
| hover | read | `TARGET...` | type, signature, value |
| doc | read | `TARGET...` | full doc comment + signature |
| members | read | `TARGET` | members of a type / methods on `FILE:LINE:'value.'` |
| outline | read | `FILE... [-k PAT] [--pub]` | declarations with start-end |
| symbols | read | `QUERY [PATH...] [--kind K]` | subsequence name match, text only |
| diag | read | `[PATH...] [--code C] [--severity S]` | diagnostics; exit 1 when errors |
| actions | read | `TARGET` | refactors/fixes offered |
| status | read | | what answers (probe: `charmi code: one-shot, in process (no daemon); 0.1.0` / `std: <path>`) |
| q | cli | | one verb per stdin line |
| fix | write | `[PATH...] [--rule R] [-e 'P => R'] [--dry-run] [--check] [--full]` | compiler fixes + lint fixes, per-site rollback |
| imports | write | `[PATH...] [--dry-run] [--check] [--full]` | add missing imports |
| rename | write | `TARGET NEW [PATH...] [--dry-run] [--check] [--full]` | symbol + references, all or nothing |
| move | write | `[FROM] [TO] [PATH...] [--batch FILE] [--keep-forwarders] [--dry-run] [--check] [--full]` | declaration or module file |
| apply | cli | | `rename`/`move` lines from stdin, planned together |
| undo | write | `[ID]` | restore a transaction's pre-images |
| mcp | cli | | MCP server on stdio |
| verbs | cli | | print the table as Markdown |

Total 19 verbs (probe). TARGET forms: `MODULE.NAME[.MEMBER]`, `FILE:NAME[.MEMBER]`, `FILE:LINE:WORD[#N]`, `FILE:LINE:'text'`, `FILE:LINE:COL`, `FILE:LINE`, `FILE:A-B`, bare `NAME` (probe help code; tooling.md).
Exit: 0 answered, 1 findings, 2 usage/unknown/ambiguous target, 5 no semantic answer (probe; tooling.md). Text output grep-shaped: path once then `  LINE [decl A-B] source`.
`--json` NDJSON records, each `{"v":1,"t":KIND,...}`; kinds seen: `ref` (path,line,decl{name,start,end},word,at,text), `diag` (path,line,decl,text), `note` (text), `summary` (records,truncated) (probe: `code refs --json`, `code diag --json`). Other `t` kinds: UNKNOWN (per-verb list not in docs read).
Tests: tests/lsp/test_code_cli.py, test_code_daemon.py, test_code_mcp.py, test_code_write.py (and 88 `test_*.py` in tests/lsp).
`charmi code fix` plugin rules: docs/tooling.md "In `charmi code fix`", "One-off migrations" (`charmi code fix --rule - <<EOF` per CLAUDE.md), tests/fix_harness/{rules,size.in,size.out}.charmi.
`charmi code verbs` table is compared with MCP schemas by tests/lsp/test_code_mcp.py (docs/tooling.md).

### 4.5 MCP server (`charmi code mcp`; docs/tooling.md "`charmi code mcp`")
- stdio JSON-RPC; protocol revision 2026-07-28 stateless (`_meta` revision per request, `server/discover`), after `initialize` also 2025-11-25, 2025-06-18, 2025-03-26, 2024-11-05.
- Tools: `find refs hover doc members outline symbols diag actions status fix imports rename move undo` (15). `apply`, `q` (need stdin), `mcp`, `verbs` are not tools.
- Args = the verb's table parameters by name (`targets`, `in`, `dry_run`, ...; `Words` param takes string or array); `stats: true` adds work counters.
- Result: text content = CLI stdout (stderr as 2nd block); read verbs add `structuredContent` `{"status":0,"records":[...]}`; CLI exit >= 2 is a tool error; malformed call/unknown tool is a JSON-RPC error. Exits when stdin closes. Registration: `claude mcp add --scope project charmi -- charmi code mcp` or `.mcp.json` `{"mcpServers":{"charmi":{"command":"charmi","args":["code","mcp"]}}}`.

### 4.6 `--json` NDJSON events (command `--json`; docs/getting-started.md section 9, help text, probes)
| `type` | Fields (probe) | Emitted by |
|---|---|---|
| `diagnostic` | code, level, message, file, line, column, labels[{file,line,column,message}], notes[], help (string or null) | build/check/run/test (`--json`) |
| `artifact` | path, profile | build (probe: `{"type":"artifact","path":..,"profile":"dev"}`) |
| `test` | name (`module: "name"`), result (`ok`/`failed`), time (seconds), on failure stdout, stderr | test (probe) |
| `bench` | name, median_ps, min_ps, mad_ps, wall_ps, allocs_milli, samples, iters | bench (probe) |
| `finished` | status (`ok`/`failed`), exit, profile (absent from check, present in build/test/bench) | all (probe) |
| `fuzz` | one per target; fields UNKNOWN (not probed) | fuzz (help) |
| `staged` | target, path, size, source, kind | package `--json` (help) |
| `package` | one per line | tree `--json` (help) |
| `target` | triple, alias, host, status (`installed`/`available`) | target list --json (probe) |
Help lists `diagnostic, artifact, test, finished` for run/check/test. `check --json` finished record: `{"type":"finished","status":"failed","exit":1}` (probe).

### 4.7 Text outputs tests parse (probe + tests)
| Output | Exact shape | Tests that match it |
|---|---|---|
| test line | `test MODULE: "NAME" ... ok` / `... FAILED` | `... ok` 49 files, `... FAILED` 25 (tests/test/*.charmi, tests/charmc/test_test_flags.py) |
| failure block | blank, `---- MODULE: "NAME" ----`, body (e.g. `expect failed: 1 == 2 (left 1, right 2), line 3`) | in tests/test/*.charmi |
| summary | `test result: FAILED. 1 passed; 1 failed; 0 filtered out` (`ok.` form UNKNOWN: not probed) | `test result:` 50 files, `filtered out` 48 |
| `--list` | `MODULE: "NAME"` lines, blank, `N tests` | tests/charmc/test_test_flags.py (inferred) |
| `--shuffle` / `--sim` | `shuffle seed: N`; `sim seed: 0xN` and replay command `--sim --seed 0xN` | 1 file each |
| `--update-snapshots` | `updated PATH` | 7 files |
| bench line | `bench MODULE: "NAME" ... 0.71 ns/iter (+- 10.4%, min 0.64 ns, wall 0.71 ns, 0 allocs, 6 samples)`; possible preceding `warning: bench `NAME` takes about as long as an empty `measure` loop...` + `= help:` | `ns/iter` 1 file (tests/charmc/test_bench.py), `median_ps` 1 |
| status lines | `Compiling NAME vVERSION`, `Finished dev [-O0] target/dev/NAME in 1.2s` (stderr tty or `-v`; `-q` off) | `Finished dev` 1 file, `Compiling ` 5 |
| watch | `[Run N, changed FILE]`, `[Running charmi CMD]`, `[Finished: ok in 0.82s]` / `failed (exit 1)`, `Waiting for changes...` (stderr) | `[Run N` 1 file (tests/charmc/test_watch.py) |
| `--timings` (stderr) | `timings (wall clock):` then rows `  STAGE  SECS s  PCT %`, `total`, `sema, by step:`, slowest bodies, slowest modules (probe stages seen: parse, sema, resolve, borrow, ranges, linearity, lower) | tests: `--timings` 2 files; `CHARMI_PHASE_TIMES=FILE` is the JSON-line form (tooling.md) |
| `--stack-report` (stderr) | `stack report: each entry's worst-case stack bound...`, then `  main `charmi:env_start`: N bytes (about N KiB) of M bytes`, `    path: A -> B`, `  thread ...` | 2 files |
| `--explain-cache` (stderr) | `cache: FILE: hit` / `miss: WHY` / `stored` / `not stored: WHY` / `not used: WHY` (spec 8.7) | 2 files |
| fmt plugin findings (stderr) | `path:LINE:COL: warning[NAME]: message` (`error[...]` forbid, `note[...]` rewrite) (tooling.md "Using plugins") | tests/fmt_plugins, tests/fmt |
| leak check | `error: N allocations (B bytes) still live at exit` (help build) | `--leak-check` 36 files |
| `audit --format=json` | one JSON doc: `version` (1), `ok`, `groups`[{name,kind,package,version,source,commit,hash,blocks,fns,macro_made,unchecked,externs,links,exports,audited,overrides,link_args,missing_safety}], `sites`, `ffi`, `violations` (probe) | tests/audit/ (6 dirs: audited basic ffi generics macros pkg) |
| `fmt --list` | header `rule level group fix message` then rows (probe); `--examples`: RULE, BEFORE, AFTER tab-separated, escaped (help) | `--examples` 4 files |
| `explain CODE` | see 6.5 | 6 files |
| corpus harness parsers | human: `^(error\|warning)\[([A-Z][0-9]{4})\]: ` and `^\s*--> (.+?):([0-9]+):([0-9]+)\s*$`; short: `^(.+?):([0-9]+):([0-9]+): (error\|warning\|note)\[([A-Z][0-9]{4})\]: (.*)$` | tests/corpus_runner/judge.py:131-132, diagnostics.py:15-17 |

### 4.8 LSP surface (docs/lsp.md; method strings seen in tests/lsp via grep with counts)
Server: stdin/stdout, single thread, `poll(2)` framing; options `--stdio`, `--log-file PATH`, `--version`; initializationOptions `diagnosticsDelayMs` (default 200, clamp 0-60000; alias `debounceMs`), `target` (triple); also `maxReferenceFiles` mentioned (docs/lsp.md Navigation; default UNKNOWN).
| Method | In docs/lsp.md | Test mentions |
|---|---|---|
| initialize / initialized / shutdown / exit | implied | 6 / 2 / 3 / 4 |
| textDocument/didOpen, didChange, didClose, didSave | didOpen named | 6, 4, 10, 5 |
| textDocument/publishDiagnostics | yes (debounced, limit 50 errors, `source:"charmc"`; fmt findings `source:"charmi-fmt"`) | 7 |
| textDocument/hover | yes | 139 |
| textDocument/definition, declaration | yes | 58 (declaration not in test list) |
| textDocument/references, documentHighlight | yes | 18, 5 |
| textDocument/documentSymbol (hierarchical or flat) | yes | 18 |
| textDocument/signatureHelp | yes | 7 |
| textDocument/completion | yes | 65 |
| textDocument/prepareRename, rename | yes | 6, 18 |
| textDocument/semanticTokens/full, /range | yes (legend below) | 17 (full); range named in docs |
| textDocument/codeLens | yes ("Run test", "Run all tests", "Run bench", "N unsafe (M macro-made)") | 4 |
| textDocument/codeAction (kinds `quickfix`, `refactor.rewrite`; max 4 actions checked per request) | yes | 43 |
| textDocument/formatting, rangeFormatting | yes (no on-type) | 8, 2 |
| textDocument/inlayHint | named in docs | not in test grep |
| workspace/executeCommand | commands `charmi.runTest` (file, test name), `charmi.runTests` (file), `charmi.runBench`, `charmi.audit` (client-side; VS Code runs in terminal) | tests: charmi.runTest 4, runTests 3, audit 1 |
| workspace/didChangeWatchedFiles; client/registerCapability | yes | 13; 5 |
| workspace/didChangeConfiguration; workspaceSymbolProvider | not in docs read | 1; 1 |
| $/cancelRequest, $/setTrace; window/logMessage | yes | 5, 1; 11 |
Semantic token legend types: namespace, type, struct, enum, parameter, variable, property, enumMember, function, method, operator, typeParameter, interface, keyword; modifiers: declaration, readonly, linear, mutable (docs/lsp.md "Semantic tokens"). Code actions by code: L0001, T0404, T0202, N0001, T0301, T0001/L0101, skeleton and rewrite actions (docs/lsp.md "Code actions"). Positions: byte spans converted to UTF-16 per line. VS Code extension: editors/vscode (docs/lsp.md).

### 4.9 fmt plugin interface (docs/tooling.md "fmt plugins")
- Plugin = Charmi module exporting `pub const rules = [Rule {..}]`, `import std.syntax.Rule`; loaded via `[fmt] plugins = ["lint/rules.charmi"]` (charmi.toml) or `charmc fmt --rule FILE`. Rules are read as constant data (every field a literal), not run, except `where` and `fix` code (take `std.syntax.Node`).
- `Rule` fields: name (kebab-case), on (matcher), action (`.Lint` warning X0102, `.Forbid` error X0101 exit 1, `.Rewrite`), message, help, rewrite (`$0 $1..$9 $args $recv $name $..name $$`), args, skip_tests, examples (`&[(before, after)]`), where, fix.
- Matchers (`std.syntax.Match`): `.Call(path)`, `.Method(name)`, `.MethodOn(type,name)`, `.Literal(.Int|.Float|.Str|.Char|.Bool|.Null)`, `.Import(path)`, `.StructLit(type)`, `.Field(name)`, `.MatchOn(type)`, `.For(.Index|.Range|.Each|.Any)`, `.Code("pattern with $x $x: T $..xs")`, combinators `.All`, `.Any`, `.Not`, `.Inside`, `.InTest`, `.Fn(name)`, `.Bind` (tooling.md; the full table has more rows: UNKNOWN beyond these, table lines starting `|` were not all read).
- `Node` API: kind, text, name, line, col, arg(k), arg_count(), recv(), kid(k), kid_count(), any(f), parent(), inside(kind); missing node is `.Absent`.
- Levels: `[lints]` table (level = "warn"|"forbid"; per-rule/group "allow"|"warn"("lint")|"forbid"("deny")); `// fmt-allow: NAME`; `// fmt: ignore-file`; misspelt name X0104; `[fmt.rules]` is X0104. `fmt.plugins.findings` is read by the language server. Wire protocol between charmc and any plugin process: UNKNOWN (docs say rules are constant data).
- Built-in rules list: `charmc fmt --list` (probe: header `rule level group fix message`); docs/tooling.md "Built-in rules" (not enumerated here).
- Tests: tests/fmt (arrinfer.in etc.), tests/fmt_builtin, tests/fmt_plugins/rules.charmi, tests/fix_harness.

### 4.10 Env vars named in help/docs
`CHARMI_JOBS`, `CHARMI_CI_JOBS` (repo only), `CHARMI_CACHE_MAX`, `CHARMI_NO_CACHE`, `CHARMI_REMOTE_CACHE`, `CHARMI_REMOTE_CACHE_WRITE`, `CHARMI_NO_REMOTE_CACHE`, `CHARMI_REMOTE_CACHE_TOKEN`, `CHARMI_REMOTE_CACHE_HEADERS`, `CHARMI_CACHE_ONLY` (test switch), `CHARMI_PHASE_TIMES`, `CHARMI_LOCKED_TOOLCHAIN`, `CHARMI_NO_AUTO_TARGET`, `CHARMI_ALLOW_HOSTS`, `CHARMI_LLVM_LIBC`, `CHARMI_LLVM_LIBC_CACHE`, `CHARMI_MAX_NESTING`, `CHARMI_STDLIB`, `SOURCE_DATE_EPOCH`, `XDG_CACHE_HOME`, `XDG_CONFIG_HOME`, `$CC`, `$BROWSER` (spec 8.6-8.7, help texts, tooling.md).

### 4.11 Differences: `charmc help` vs docs
| Item | help | docs |
|---|---|---|
| `charmi code`, `charmi daemon` | not in main listing; have their own `help code` / `help daemon` | documented in tooling.md; `charmi help code` named there |
| `--error-format` | `human\|short` | probe accepts `json` as well (4.6/6.2); docs/design/fixes.md line 27 names `--error-format=json` with a `fixes` array; tooling.md names only human\|short for fmt |
| `--variants`, `--bins`, `--debug-prefix-map` | `--variants`, `--bins` in help build; `--debug-prefix-map` not read in help | spec 8.7 names `build --variants` and `--debug-prefix-map`s |
| `--stack-report`, `--seal-report` | `--seal-report` in help build; `--stack-report` not in help build | tooling.md documents `--stack-report` (build, run, test) |
| `fmt` options | `--examples` listed | tooling.md "The other commands" fmt line lists it too |
| `toolchain` hash | `help toolchain` shows a 12-hex example | spec 7.6 "Toolchain pinning" `"3f9a1c07b2e4"` |
| spec 7.6 command list | `new, run, test, build, check, add, remove, tree, update, clean` | main help lists far more (fuzz, watch, audit, package, ...) |
| spec 7.5 fuzz flags | `--fuzz-cases N --fuzz-time S --seed S` on test | help test same; `charmi fuzz` flags match |
| `test` exit status | help: 0 pass, 1 failure/compile errors | consistent |
| `charmi help help` | error | UNKNOWN whether documented |


## 5. Project model
Sources: S7.6 = docs/spec/07-unsafe-ffi-modules-standard-library.md 7.6; S8.7 = docs/spec/08-compiler-architecture-and-llvm-lowering.md 8.7 (build cache); S8.6 = same, 8.6; T = docs/tooling.md; GS = docs/getting-started.md; APK = docs/design/app-packager.md; HB = `charmi help build`; HP = `charmi help package`. "(obs)" = observed by running build/bin/charmi.
General: a table of unknown name is ignored with a note; known name with non-table value is K0001 (S7.6 Manifest). Dependency manifests' `[audit] [profile.*] [targets.*] [cache] [workspace]` are not read. Edition: `"2026"` only.
### 5.1 charmi.toml tables and keys
| Table.key | Type / default | Meaning | Source |
|---|---|---|---|
| [package] name, version | string; version missing = 0.0.0 (dependency) | name required for build; version needed by `charmi package` | S7.6 Dependencies; `charmi help new` |
| package.main | string, default `main` | entry module (e.g. "app.cli"); ignored for dependencies | S7.6 Entry point |
| package.id | string | reverse-DNS id, checked vs repo URL; mismatch = warning K0005 | S7.6 Dependencies |
| package.toolchain | 8-64 lowercase hex digits, optional | compiler pin (only in `[package]` of a standalone package) | S7.6 Toolchain pinning |
| package.edition | "2026" (default, only) | other value K0001 | S7.6 Manifest |
| package.main-stack, max-grow-stack | size string ("8M"); defaults 8M / 64M | defaults of `--main-stack` / `--max-grow-stack` (P0202 bound) | S7.6; HB |
| package.description, license, homepage | string | metadata (unit Description, deb/rpm/OCI, SPDX license) | S7.6; APK:37-42 |
| package.authors | list of strings | first = deb Maintainer | S7.6; APK:41 |
| [package.dist] name | string | overrides archive/.deb/share-doc name; binary stays bin/<package.name> | S7.6 Packaging |
| dist.targets | list of triples/aliases; default host | targets for `--all-targets` | APK:45; HP |
| dist.formats | list: deb rpm oci zip brew (tar.gz always) | extra package formats | S7.6; HP |
| dist.url | string with `{version}`,`{archive}` | brew formula url | S7.6; APK:47 |
| dist.include | list of paths (may use `../`) | extra files to share/doc/NAME/ | S7.6; APK:48 |
| dist.links | table `"bin/alias" = "NAME"` | symlinks in archive | S7.6 |
| dist.etc | list of str or `{src,dst}` | extra conffiles under etc/NAME/ | T Packaging services |
| dist.post-link, post-archive | string commands with `{binary}`,`{archive}` | hooks | APK:353-354 (design doc; not in S7.6) |
| dist.overview | path | man PACKAGE(7) source (several programs) | APK:323 (design doc) |
| [package.dist.deb] recommends, suggests | lists | deb control fields | S7.6 |
| [package.service] kind | "notify" (default)\|"simple"\|"oneshot" | systemd Type | T:1151+; APK:51 |
| service.listen, ports | address / bare port=127.0.0.1:PORT | socket unit; refused with instances | T Packaging services |
| service.watchdog, stop_timeout (default "90s"), restart_delay (default "5s") | duration strings | WatchdogSec, TimeoutStopSec/ExitTimeOut, RestartSec/ThrottleInterval | T |
| service.hardening, state, logs, private_tmp, private_devices, no_new_privileges, socket | bool, default on/true | systemd hardening opt-outs; `socket=false` omits NAME@.socket | T |
| service.user ("dynamic"\|NAME\|"root"), protect_system, protect_home, capabilities, read_write_paths, open_files, systemd (252), credentials, label | strings/lists/ints | unit fields, credentials, macOS Label prefix | T Instances; APK:52 |
| dist.entrypoint, ca-roots, strip, sign-key, sign-passphrase-file, sign | OCI entrypoint, CA bundle or false, bool (default true), signing paths, hook "CMD {file}" | packaging | S7.6; HP |
| service.instances | bool | template unit + target; `NAME --instance I` | T Instances |
| service full key table | UNKNOWN: T points at charmc/src/tools/sdunit.charmi (not readable) | | T:1151 |
| [source] roots | list, default ["src"] | source roots | S7.6 Source roots |
| source.path | list, relative to charmi.toml | extra classpath roots | S7.6 Search path |
| [dependencies] NAME | string `"host/user/repo@vX[.Y[.Z]]"`, `"toolchain"`, or table | see 5.2 | S7.6 |
| dependency keys | path, git, rev, tag, branch, version (caret req), subdir, optional, features, default-features | | S7.6 Dependencies, Features, Version requirements |
| [dev-dependencies] | same form; visible only to the package's `tests/` root; name not in both tables | | S7.6 |
| [patch] NAME = { path = ".." } | non-path entry K0001; dir w/o charmi.toml K0101 | replaces a dependency; relative to the file | S7.6 Patches |
| charmi.local.toml | only `[patch]` read; written by `charmi dev NAME PATH`, added to .gitignore; `charmi dev NAME --off` removes | no env var/global setting for patches | S7.6 Patches |
| [features] NAME = [..] | `default = [..]`; items: feature names or `dep:NAME` | boolean features, additive, unified by union; read `std.build.feature("x")` | S7.6 Features |
| [options] NAME = default | bool, whole number, one-line string | typed per-build values; `--option NAME=VALUE` / `PKG/NAME=VALUE`; `std.build.option(T,"name")`; K0003 | S7.6 Options |
| [build] c_sources | globs rel. charmi.toml (`*`,`**`) | C files compiled with -fPIC -O2; K0004 if no match | S7.6 C sources |
| build.c_include, c_flags | lists; c_flags allow only -D -U -std= -O -g -W and few -f | | S7.6 C sources |
| build.link_args | list | link args; a dependency's follow the root's | S7.6 Dependencies, Targets |
| build.system_libs, [build.system_libs.NAME], targets."T".system_libs | rejected: K0001 (static only) | | S7.6 C sources |
| build.static | bool; `false` = F0204 (Linux always static) | | S7.6 Static executables |
| build.pie | bool, default true (static-PIE) | `--no-pie` wins | S7.6; S8.3 |
| build.c-malloc | "scudo" (default)\|"charmi" | allocator behind C malloc | S7.6 |
| build.llvm-libc | dir rel. charmi.toml | else $CHARMI_LLVM_LIBC else cache | S7.6 |
| build.leak_check | true\|false\|"all" | | S7.6 Leak check |
| build.fetch-limit | MiB int; 0 = off (default 500) | per-fetch size cap | T:927 |
| build.allow_dep_steps | list of dep names | allow dependency build steps (else K0206); also `[workspace.build] allow_dep_steps` | T:848 |
| [[build.generate]] name, module, inputs, limit_steps | str, str, globs, int (default 100000000) | comptime generators; output to target/gen/NAME/ | S7.6 Generators |
| [[build.fetch]] name, url, sha256 | strings | fetched input, cache `$XDG_CACHE_HOME/charmi/fetch/<sha256>`; K0207 | T Generators |
| [[build.step]] run, out, inputs, env | str, path rel. charmi.toml, globs, var names | shell build step, 30 min limit, K0206 | S7.6 Build steps; T |
| [[bin]] name, main | main default `bin.NAME` (src/bin/NAME.charmi) | several programs; `--bin`/`--bins`; K0006, K0007 | S7.6 Several programs |
| bin.service | table, same keys as [package.service] | per-program unit | APK:335 (design) |
| [profile.NAME] opt-level (0,1,2,3,"s"), debug, static, leak-check, inherits | built-in dev(-O0 default) release(-O2) small(-Os); only root's counts | out target/<profile>/[<triple>/] | S7.6 Profiles |
| [targets."TRIPLE"] c_flags, link_args, static, runner | canonical triple or alias | CLI > targets > [build]; unknown key K0001 | S7.6 Targets |
| [workspace] members (globs), exclude | lists | shared lock, target/, profiles | S7.6 Workspaces |
| workspace.toolchain, fetch-limit | hex str; MiB | | S7.6 |
| [audit] allow_unsafe (list), deny_unsafe (bool) | default `["std"]`; `charmi new` writes true | F0002 | S7.6 Audit policy |
| [lints] max_file_lines (int>=1), level ("warn"\|"forbid"), RULE/GROUP = "allow"\|"warn"\|"forbid" ("lint","deny" aliases) | X0101-X0104 | | S7.6 Lints; T Lint levels |
| [cache] remote | URL (https, file:///, http to localhost) | remote build cache; credentials key = K0001 | S8.7 Remote cache |
| [fmt] plugins (list, rel. charmi.toml), export, groups, limits | `[fmt.rules]` = X0104 | | T:168-216, T:650 |
| User config ~/.config/charmi/config.toml ($XDG_CONFIG_HOME) | `[daemon]` key: `enabled = true` (T:589) vs `build = true` (HB). SOURCES DISAGREE | opt-in build/code daemon | T:589; HB |
### 5.2 charmi.lock
- Header `# This file is generated by `charmi fetch` and `charmi update`; do not edit it.` then `version = 2` (v1 upgraded by `fetch` with note) (obs; S7.6 Lock and cache). No checked-in example exists under examples/, pkg/, tests/; the two below were generated (obs).
```
[[package]]                         [[package]]
name = "util"                       name = "http"
version = "0.1.0"                   version = "1.0.0"
source = "path+../util"             source = "git+file:///.../g"
dependencies = []                   dependencies = []
                                    tag = "v1.0.0"   commit = "9643c4..."   hash = "sha256:4156..."
[[package]] name="web" source = "toolchain"  toolchain = "80cacb2d75f8"
```
- Fields seen: name, version, source (`path+REL`, `git+URL`, `toolchain`), dependencies, tag, commit, hash (`sha256:`), toolchain (12 hex), aliases (tests/charmc/test_mvs.py:1472), reserved id, key_fingerprint (test_mvs.py:1306). Packages sorted. Git entries: commit + sha256 of files; `rev`/`branch` entry fields: UNKNOWN.
- Errors: K0201 not in lock/stale/uncached; K0202 `--locked` and lock missing/out of date; K0204 moved tag warning; `subdir` recorded, hashes whole commit.
### 5.3 Package resolution (S7.6)
Imports search, in order: own source roots, `[source] path`, `-I`/`--path`, direct dependencies' roots, `std`; first root wins (N0205 warning if shadowed). Dependency key (name, `-` as `_`) is the first module segment; git deps also mount under reverse-DNS id (`com.github.foo.http`). One source per package name, breadth-first from the root; root entry overrides transitive; other conflicts, cycles, root-name dependency = K0101. Git versions: minimal version selection per repository over tags `vX.Y.Z[-pre]`; two majors K0102, no satisfying tag K0103, pre-release mix K0104. Builds never use network or write the lock; `fetch`/`update` choose lock content. Dependency requirements naming private/local hosts K0105 unless `--allow-host`/CHARMI_ALLOW_HOSTS. First-party `pkg/{errors,image,linalg,pdf,wasm,web}` via `NAME = "toolchain"`.
Dependency's `main`, `main-stack`, out-of-package `[source] path` ignored; `pub(package)` stays private.
### 5.4 Features/options API (std.build)
`feature("x")` compile-time bool; `package_name()`, `package_version()`; `option(T,"name")` constant; `profile()` -> `Profile.Debug|Release|Size`; `emit(comptime path, comptime bytes)` (K0205, artifacts via `--emit-artifacts[=DIR]`); `std.build.gen`: `GenInput` (`read`, `fetched`, `files`), `write`, `HEADER`, `line_count`, `line`, `part_count`, `part`; `gen.fail(msg)`. Source: S7.6.
### 5.5 Targets
| Canonical triple | Alias | Status (`charmi target list`, obs) |
|---|---|---|
| x86_64-unknown-linux-llvm | x86_64-linux | installed |
| aarch64-unknown-linux-llvm | aarch64-linux | installed |
| aarch64-apple-darwin | aarch64-macos | available |
| wasm32-wasi | wasm32-wasip1, wasm32-unknown-wasi | installed |
Source S8.3 (spec 08 lines 50-56). `-musl`/`-gnu` Linux targets F0204. `x86_64-macos` appears in HP (`charmi package --target`) but not in the S8.3 target list (SOURCES DIFFER). `--target` installs a missing target on first use unless CHARMI_NO_AUTO_TARGET=1; `charmi target list|add|remove`. `--cpu NAME` (generic default, native, x86-64-v3), `--target-features +a,-b`. Outputs in target/<profile>/<triple>/.
### 5.6 Directories
| Path | Content | Source |
|---|---|---|
| `$XDG_CACHE_HOME/charmi/` (default ~/.cache/charmi), mode 0700, owner-only | namespaces ast, check, obj, build, gen, step, ct, fmt (S8.7); also seen (obs): cheaders, compiler, debugger, deps, fetch, fmt-plugin, pkg | S8.7 |
| `.../charmi/pkg` | git package cache (`--package-cache DIR`), read-only commit copies, `.charmi-pkg` marker, never evicted, not disabled by CHARMI_NO_CACHE; layout (obs) `pkg/git/db/<hash>.git` (mirror) and `pkg/git/src/NAME-<12 hex>` | S7.6 Lock and cache |
| `.../charmi/fetch/<sha256>` | `[[build.fetch]]` downloads | T:920 |
| `.../charmi/debugger/` | debugger scripts | docs/debugging.md:59 |
| build cache limit | 10 GiB default, LRU to 75%, `charmi cache dir\|stats\|verify\|clean` | S8.7 |
| `~/.cache/charmc` (obs; docs: "cached under ~/.cache/charmc and ~/.cache/charmi") | vendored libs (llvm-libc etc.) | README.md:140 |
| `~/.cache/charmi/deps/seed-<sha256[:12]>/` ($CHARMI_DEPS_CACHE) | seed | docs/bootstrap.md:158 |
| `~/.cache/charmi-chain/` | bootstrap stage caches (wasm-stage1/<key>, wasm-head/<key>) | README.md:145; bootstrap.md:172-190 |
| `$XDG_RUNTIME_DIR/charmi/` | daemon socket | T:593 |
| target/<profile>/[<triple>/]NAME; target/gen/NAME/; target/doc; target/package/ | build outputs | S7.6; T |
| vendor/ + vendor/charmi-vendor.txt | `charmi vendor [DIR]` | S7.6 |
### 5.7 Install layout
- `make install [PREFIX=~/.local]`: copies compiler + snapshot of `std/` to `~/.local/share/charmi/<build>/` (3 latest kept); `charmi` and `charmc` (one program, two names) symlinked in `~/.local/bin`; std found beside the binary (real path has `std/` above it); `CHARMI_STDLIB` / `--stdlib DIR` override (README.md:146-149; GS:47-50).
- `build/bin/{charmi,charmc}` symlink to HEAD's binary (bootstrap.md:106; obs: -> build/wasm-bin/<id>/charmc).
- `pkg/` first-party packages come from the toolchain's copy (no download) (S7.6). Per-target C runtime = LLVM-libc cache entry `lib/{libc.a,libm.a,crt1.o,crti.o,crtn.o,...}` (only from docs/internals; UNKNOWN from permitted sources). Exact contents of an installed `~/.local/share/charmi/<build>/` (bin/std/pkg/lib): UNKNOWN.
- Version line: `charmi 0.1.0 (edition 2026; charmc 22a6ddcb68a0)` (GS:44).
### 5.8 Environment variables (non-internals docs)
| Var | Meaning | Source |
|---|---|---|
| XDG_CACHE_HOME | cache root (default ~/.cache) | S8.7 |
| XDG_CONFIG_HOME / XDG_STATE_HOME | config.toml dir; OCI image sets /etc and /var/lib | T:589; S7.6 Packaging |
| CC | C compiler for C sources/link (else zig cc on cross, clang, cc) | S7.6; bootstrap.md:150 |
| CLANG, LLVM_CONFIG | bootstrap clang / llvm-config | bootstrap.md:150-151 |
| SOURCE_DATE_EPOCH | archive mtime (else HEAD commit time, else 0); set for aws-lc build | HP; S8.6 |
| CHARMI_STDLIB | other std dir | README.md:149 |
| CHARMI_MAX_NESTING | parser nesting limit (default 256) | design/formatter.md:94; S8.7 |
| CHARMI_NO_CACHE | off for 1 command (anything not empty/0/false/no/off) | S8.7 |
| CHARMI_CACHE_MAX | size (K/M/G; 0=none; default 10G) | S8.7 |
| CHARMI_CACHE_ONLY | test switch: only named namespaces | S8.7 |
| CHARMI_REMOTE_CACHE, _WRITE, _TOKEN, _HEADERS | remote cache URL / upload (=1) / bearer token / header file | S8.7 |
| CHARMI_NO_REMOTE_CACHE | bypass remote (=1) | S8.7; HB |
| CHARMI_PHASE_TIMES | FILE: JSON line of stage times and counters (`-` table) | S8.7; HB |
| CHARMI_MEM_STATS | =1 prints allocator peak per stage | bootstrap.md:66 |
| CHARMI_GIT_PROTOCOL | ssh\|git\|http rewrites https:// transport | S7.6 |
| CHARMI_GIT_TIMEOUT | seconds, default 900, 0 none | S7.6 |
| CHARMI_ALLOW_HOSTS | comma hosts allowed for private mirrors (`file` allows file: URLs) | S7.6; T:929 |
| CHARMI_FETCH_MAX | per-repo / fetch size cap, default 500 MiB | S7.6; T:927 |
| CHARMI_JOBS | `-j` for workspace build/check/test | S7.6 |
| CHARMI_LOCKED_TOOLCHAIN | 1/true/yes: pin mismatch is error (exit 2) | S7.6 |
| CHARMI_NO_AUTO_TARGET | =1: require `charmi target add` | T:1055; S8.3 |
| CHARMI_LLVM_LIBC | LLVM-libc install dir | S7.6 |
| CHARMI_LLVM_LIBC_CACHE | cache of libc and vendored libs (cache anchor) | S8.7 |
| CHARMI_LINKER | `cc` links via C compiler instead of in-process lld | S8.1 (line 15) |
| CHARMI_VCS | git\|jj override | T:1112 |
| NO_COLOR, CLICOLOR, CHARMI_FUZZ_CASES/SEED(by-example/50), CHARMI_FMT_PLUGIN_TIMEOUT(T:160, default 10 s) | NO_COLOR/CLICOLOR: UNKNOWN (not in docs examined) | |
| CHARMI_WASM_RUNNER | command replacing wasmtime for wasm32-wasi run | by-example/46 |
| ASAN_OPTIONS | `detect_leaks=0` | S7.6 |
| CHARMI_LLVM_CONFIG, CHARMI_LLVM_LINK_ARGS | llvm-config path; link words replacement | GS:17; bootstrap.md:151 |
| CHARMI_DEPS_CACHE, CHARMI_SEED_GZ, CHARMI_C_FACTS, CHARMI_BOOTSTRAP_SCOPE, CHARMI_WASM_RUNTIME, CHARMI_WASM_STAGE1_CACHE, CHARMI_WASM_HEAD | bootstrap tuning | docs/bootstrap.md |
| CHARMI_TEST_HOOKS, CHARMI_LSP_SERVER, CHARMI_TEST_RFCOMM_ADDR | tests/LSP hooks | docs/lsp.md:269; design/language-server.md:97; std/33 |
`CHARMI_*` set total (non-internals docs): 41 names. Others seen: CC, CLANG, LLVM_CONFIG, CPATH, PKG_CONFIG_PATH, SOURCE_DATE_EPOCH, XDG_*, ASAN_OPTIONS, HOME, PATH.
### 5.9 charmi.toml census: examples/ + pkg/ (28 files: examples 22, pkg 6; 26 packages + 2 workspace roots)
| Key | Files |
|---|---|
| [package] name, version | 26 each |
| [package] main | 1 (examples/minecraft/bot) |
| [dependencies] total tables | 8 (`web = "toolchain"` x3 (pkg users); `notes_api = { path }` x2; `protobuf = { path }` 1; `util = { path, version = "1.2" }` 1) |
| [workspace] members (`["*"]`) | 2 |
| [source] path | 1 |
| [audit] allow_unsafe | 1 |
| [package.service] kind, state | 1 each |
| every other table/key above (features, options, build, bin, profile, targets, lints, cache, fmt, dev-dependencies, patch, package.dist, git deps) | 0 |
Files: pkg/{errors,image,linalg,pdf,wasm,web}; examples/{protobuf(+demo,runtime),raft_kv,web_spa,websocket,cli_app,dns,http,minecraft(+bot),orm(+demo),notes/{api,notes,notesd},packages/{audit_demo,deps_app(+deps/util),embed_table,hello_pkg,incremental}}. 235 charmi.toml exist incl. tests/.

## 6. Diagnostics contract

### 6.1 Human rendering (probe: `charmc check FILE`; spec 8.5)
```
error[T0001]: mismatched types: expected `i32`, found a string literal (`Str`)
 --> PATH:2:18
  |
2 |     let x: i32 = "hi"
  |                  ^^^^ expected `i32`
  = for more: charmi explain T0001

error: aborting due to 3 previous errors
```
- Header `error[CODE]: message` or `warning[CODE]: message` (spec 8.5: warnings render `warning[CODE]`). Location line ` --> PATH:LINE:COL` (1-based; column of primary span start; 1 space before `-->`). Blank gutter `  |`; source line `N | text`; caret line `  | <spaces>^^^^ label` (carets cover the span; label text after carets). Footers start `  = `: `= note: TEXT`, `= help: TEXT`, `= for more: charmi explain CODE` (only for codes with an explain file, 6.5). Blocks separated by a blank line.
- Sample with note+help (probe): `  = note: `main` must be `pub`` then `  = help: use `pub fn main() i32`, ...`.
- Final line: `error: aborting due to N previous error(s)` with optional `; M warning(s) emitted` (probe: `aborting due to 1 previous error; 1 warning emitted`). No final line when only warnings (inferred; not probed). Tests with `aborting due`: 20 files.
- Secondary labels, multi-file spans, instantiation chains (C0005), "created here" (L0001): format of extra labels in human output UNKNOWN (not probed; LSP maps them to relatedInformation, docs/lsp.md "Diagnostics").
- Syntax errors of `fmt`: `--error-format=human|short` (help fmt); docs/style.md line 25 names the same.
- Spec 8.5: errors have a code, a primary span, optional secondary spans with labels, a help line; "Format like rustc"; linearity errors name the value, where created, and the escaping path; "The test harness matches on error code and line".

### 6.2 Short and JSON formats (probes: `check --error-format=short|json` and `check --json`)
Short, one line per diagnostic, no footer, no `aborting` line (probe):
`PATH:LINE:COL: error[T0001]: mismatched types: expected `i32`, found a string literal (`Str`)`
(severity `error|warning|note`, per harness regex tests/corpus_runner/diagnostics.py:15; notes/help are not shown in short, probe).
`--error-format=json` (probe; not listed in help text) one object per line:
`{"type":"diagnostic","code":"T0501","level":"error","message":"...","file":"PATH","line":1,"column":4,"labels":[{"file":"PATH","line":1,"column":4,"message":"invalid signature"}],"notes":["`main` must be `pub`"],"help":"use ...","fixes":[]}` ; `help` is `null` when absent; `fixes` is an array (docs/design/fixes.md line 27: items have `title`, `safety`, `edits` of file...; `MachineApplicable`).
`--json` (events, 4.6): same object without the `fixes` key, followed by `{"type":"finished","status":"failed","exit":1}` (probe). `level` values seen: `error`, `warning`.
Error span position: `line`/`column` are of the primary span start; label has its own file/line/column; end offset not present (probe).
`charmi code diag --json`: `{"v":1,"t":"diag","path":..,"line":..,"decl":{"name","start","end"},"text":"error T0001 <message>"}` + `{"v":1,"t":"note","text":"1 errors in 1 files"}` + `{"v":1,"t":"summary","records":N,"truncated":0}`; text form `  LINE [decl A-B] error CODE message` (probe).
LSP diagnostics: `code`, `source:"charmc"`, severity Error/Warning/Information (ignored `charmi.toml` keys = Information), related information, 50-error limit (docs/lsp.md "Diagnostics").

### 6.3 Exit statuses (help texts; probes)
| Command | 0 | 1 | 2 | Source |
|---|---|---|---|---|
| check, build, run | success | compile errors | usage or internal errors; run: else the program's status | help run/check |
| test | all selected tests passed | a failure or compile errors | usage/internal | help test (probe: failed test = 1) |
| bench, fuzz | ok | failed benchmark/target or compile errors | usage/internal | help bench/fuzz |
| fmt | formatted | unformatted (`--check`), syntax errors, or `forbid` finding | usage, I/O, internal | help fmt |
| audit | clean | compile errors or violations | usage/internal | help audit |
| bindgen | written | header has errors (nothing written) | usage | help bindgen |
| explain | found | unknown code (probe: `explain Z9999` exit 1) | | probe |
| code verbs | answered | findings | usage/unknown/ambiguous target | 5 = no semantic answer | tooling.md |
| tree/query | `query affected` none: no output, exit 0 | | | help query |
| unknown option | | | 2 (probe) | probe |
Internal compiler error code I0001 (unreadable input K0301, LLVM failure F0201, recursion limit I0102, generator K0203, build step K0206 are not cached, spec 8.7). A leak-check failure at exit: status 1 (help build).
Warnings never fail a build and do not count toward the error limit (spec 8.5), except a `forbid` lint level which turns lint findings into errors (X0101; tooling.md "Lint levels"). Error limit: 50 errors (probe: 60-error file prints 50 diagnostics and `aborting due to 50 previous errors`; docs/lsp.md "limited to 50 errors like the command line").

### 6.4 Ordering, levels, colour
- Ordering: diagnostics appear in source order within the file in the probe (lines 1, 2, 4); across stages/files the guarantee is UNKNOWN (spec 8.5 states none; docs/internals not read). Help: `--threads N` "the output does not depend on it" (help build); `-j N`: member output printed in member order (help build/test); spec 8.6: output deterministic (sorted symbol emission, no timestamps). Cache: a cached compile reports the same diagnostics, exit status, files and output as uncached (spec 8.7).
- Lint/warning levels: no `-W`/`-D`/`--deny` flags (probe: unknown option). Levels are configured in charmi.toml `[lints]` (`level = "warn"|"forbid"`, per-rule/group "allow"/"warn"/"forbid"/"deny"); built-in rule `unformatted` (group `style`, warning by default); X0101 forbid, X0102 warning, X0104 misspelt lint name (docs/tooling.md "Lint levels"). `[audit] allow_unsafe` + `charmi audit --deny-unsafe|--deny-audited|--require-safety` (F0002, F0004, F0003). Also tooling.md "Lints in charmi.toml: file size and `unsafe`" (file-size rule: details UNKNOWN, not read).
- Silencing: `// fmt-allow: NAME`, `// fmt: ignore-file` (tooling.md).
- Colour: no `--color` flag and no documented colour control (probe: `--color` unknown; docs grep for NO_COLOR/CLICOLOR: none). Probe with `NO_COLOR=1 CLICOLOR_FORCE=1` produced no escape sequences when piped (inferred: output is uncoloured when not a tty; tty behaviour UNKNOWN). Status lines (`Compiling`, `Finished`) are tty-only or with `-v`.
- Warning codes that exist in the registry (17): N0009, N0205, T0108, T0810, T0905, T0909, L0203, L0204, C0006, M0005, K0005, K0106, K0107, K0204, X0102, X0201, X0202 (charmc/src/codes.charmi:612-630); spec 8.5 names N0205, K0106, K0005, M0005, T0905, X0201, X0202.
- Test-harness directive `// expect-message:` checks text in human output; `expect error`-style header directives are matched on code and line (spec 8.5; tests/corpus_runner/judge.py:168-182). Directive grammar of tests/: not enumerated here (UNKNOWN).

### 6.5 Code families (charmc/src/codes.charmi; counted by script over the file)
Registry layout: `ERROR_CODES` StaticMap code -> summary (line 11), `CODE_NAMES` code -> kebab name (line 370), `WARNING_CODES` (612, 17 codes, all also in ERROR_CODES), `EXPLAINED` (635: T0001, T0202, N0001, L0001, B0001); `is_warning`, `has_explanation`. A code = letter + 4 digits (block, number); blocks defined in tools/codes/mapping.tsv and blocks.tsv (not read: UNKNOWN). 238 distinct codes, 238 names; T uses blocks T00-T09 (82) and T10 (14).

| Prefix | Count | Meaning (inferred from names/summaries in the registry; example names) |
|---|---|---|
| S | 17 | syntax: lexer/parser (unexpected-token, unclosed-delimiter, unterminated-literal, invalid-escape) |
| N | 18 | name resolution / modules / imports (unknown-name, duplicate-definition, unknown-field, unknown-member) |
| T | 96 | types / sema (type-mismatch, type-not-inferred, closure-param-type-not-inferred, comptime-argument-not-inferred) |
| L | 19 | linearity (value-not-released, branches-disagree-on-release, linear-value-discarded) |
| B | 6 | borrow checking (use-while-mut-borrowed, conflict-while-borrowed, borrow-outlives-value) |
| P | 8 | no-panic / range proofs and stack (index-not-proven, overflow-not-proven, divisor-not-proven; P0201 recursion, P0202 stack bound) |
| C | 15 | comptime (comptime-side-effect, comptime-quota-exceeded, not-comptime-evaluable; C0201 embed_file) |
| M | 7 | macros (macro-argument-parse, unterminated-brace-group, macro-depth-exceeded) |
| F | 15 | unsafe / FFI / audit / back end / static builds (unsafe-required, missing-safety-comment, audited-not-allowed; F0104, F0201, F0202, F0204, F0205 appear in help text) |
| K | 24 | package manifest / dependencies / build steps (invalid-manifest, invalid-feature, invalid-build-option; K0006, K0007, K0101, K0201, K0203, K0206, K0301) |
| X | 9 | tests, fuzz, fmt/lint plugins, doc (fuzz-type-not-generable, invalid-test-signature, fmt-plugin-forbid; X0101, X0102, X0104, X0201, X0202) |
| I | 4 | internal (internal-error I0001, not-implemented, out-of-memory, implementation-limit I0102) |
| Total | 238 | 12 prefixes; letter meanings are inferred, not stated in a file I read |
Warnings by prefix: C 1, K 4, L 2, M 1, N 2, T 4, X 3 = 17.
Codes cited in docs/ (excluding internals) but absent from the registry: only `B2048` (inferred to be a non-code string, e.g. an example).
Tests: reject corpus tests/reject/tNNNN_*.charmi named by code (e.g. t0001_*); registry checked by tests/unit/test_codes.py (named in codes.charmi header).

### 6.6 Explain texts
- charmc/explain/: 6 files: `README.md` plus `B0001.md`, `L0001.md`, `N0001.md`, `T0001.md`, `T0202.md` (5 explanations; probe `ls`). Matches `EXPLAINED` (codes.charmi:635). tests/charmc/test_explain.py checks each (README.md in the dir).
- Format (charmc/explain/README.md): `# CODE: kebab-name`; prose paragraph(s); `## Example` with one ```charmi block (whole file that `charmi check` rejects with only this code); `## Fix` with prose + one block that checks clean; `## Spec` naming a chapter file under `docs/spec/` and a section. Lines under 100 columns.
- `charmi explain CODE|NAME...` (probe `explain T0001`): first line `T0001 type-mismatch (error, types)` (code, name, severity, category), indented summary line `  type mismatch`, blank, then the `.md` body from the prose paragraph on (the `# heading` line is not repeated). `explain type-mismatch` prints the same. For a code in the registry without a file: output UNKNOWN (not probed).
- Unknown: `error: no diagnostic code or name `Z9999`` + `  = help: codes look like `T0001`, names like `type-mismatch``, exit 1 (probe).
- A diagnostic whose code is in `EXPLAINED` ends with `  = for more: charmi explain CODE` (probe, human format; absent in short/JSON, probe).
- docs/tooling.md "charmi explain": "A code is a letter (the checker that reports it) and four digits (block, number); every code has a kebab-case name."

## 7. Sizes (std / pkg / examples)

Counted with scratchpad/inv/sizes.py over `*.charmi`, comments and strings stripped.  "generic fn" = a `fn NAME(`
whose parameter list contains `comptime`; "type fn" = result is exactly `type`; "macro" = result starts with
`Tokens` or `Ast(`; extern decls = `fn` lines inside `extern "c" { }` blocks.

| Metric | std | pkg | examples |
|---|---|---|---|
| files | 282 | 47 | 190 |
| lines (non-blank) | 181,819 (161,692) | 23,170 (21,194) | 38,711 (35,893) |
| `fn` declarations | 13,607 | 1,187 | 1,725 |
| generic fns | 2,175 | 237 | 96 |
| type functions | 294 | 37 | 13 |
| macros | 74 | 3 | 20 |
| `quote { }` | 227 | 3 | 229 |
| `comptime { }` blocks | 660 | 15 | 4 |
| `comptime if` / `comptime for`+`inline for` | 2,627 / 210 | 91 / 14 | 43 / 3 |
| `unsafe { }` blocks / `unsafe fn` | 1,827 / 258 | 32 / 0 | 74 / 17 |
| extern blocks / extern fns in them / `extern "c" fn` defs | 30 / 4,988 / 14 | 1 / 1 / 1 | 9 / 37 / 1 |
| `test` / `bench` / `fuzz` blocks | 851 / 8 / 1 | 162 / 10 / 0 | 150 / 4 / 0 |
| interfaces | 24 | 1 | 14 |
| `linear struct/enum` | 235 | 26 | 59 |
| `defer`/`errdefer` | 1,229 | 665 | 475 |
| `select { }` | 0 | 3 | 0 |
| method families `fn [` | 2 | 0 | 0 |
| `distinct` | 35 | 0 | 1 |
| `import` lines | 3,487 | 554 | 1,018 |

Largest std files by extern fns: std/awslc.charmi 2,643, std/llvm/c.charmi 837, std/awslc/ssl.charmi 614,
std/sqlite3.charmi 300, std/wamr_raw.charmi 167, std/lz4_raw.charmi 100, std/sys.charmi 82.
Caveat: generated binding files (awslc, llvm/c, sqlite3, *_raw) dominate extern and `@repr` counts.

## UNKNOWN (all sections)

- `@field` exact rules; `@payload_of`, `@comptime_alloc`, `@comptime_slice` semantics (not in spec; inferred from std use).
- `@thread_spawn` kinds (`thread`, `scoped`, `fiber`) beyond std/thread.charmi:10-17.
- The exact call sequence the compiler writes for `select` (only std's `Select`/`SelectArm` side is visible).
- Where the overflow-trap routine lives (not in std).
- 4/6: see the subsections' UNKNOWN notes (secondary-label rendering, ordering across stages, colour on a tty, fuzz event fields, plugin wire protocol, code-prefix meanings).
- 5: full `[package.service]` keys; installed toolchain layout; `rev`/`branch` lock fields; NO_COLOR/CLICOLOR.
