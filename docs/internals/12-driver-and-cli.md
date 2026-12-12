## Driver and CLI

The command line is described for users in docs/tooling.md and by `charmi help CMD`; chapter 10 says how the commands
are dispatched.  This chapter keeps how the driver (charmc/src/build/driver.charmi and charmc/src/build/driver/) and
the commands that compile are built.

`cache` is dispatched like `fmt`, before the argument parser, to `buildcache.cache_main`; exit status 2 for a
missing, unknown or extra argument.  `--no-cache` (parsed with the build flags; `CHARMI_NO_CACHE=1` does the same)
makes the process neither read nor write the cache.  `fmt` takes no build flags and is dispatched before the parser
too.

`bench` is `test` with `Options.bench`: the parser makes a `bench "x" { .. }` a `TestDecl` with `is_bench` and
`measure { .. }` an `ast.Measure` (S0102 for none or two); `sema.tests.collect_mods` keeps only the benches in bench
mode and skips them in test mode; `control.check_measure` checks the block as `while std.bench.measure_next() { .. }`
(`tests.measure_next_call`; the driver loads std.bench implicitly).  `testrun_bench` runs each with
`CHARMI_BENCH="BUDGET_NS SAMPLES"`, splits the `sample` records off the verdict (`benchrun.split_record`) and
reports, saves and compares with `benchrun` (statistics on the records, no clock).  The intrinsics `bench.state` (a
zeroed global) and `bench.keep_addr` (an empty `asm` with a memory clobber) are std.bench's.

`test` (charmc/src/tools/testrun.charmi, testrun_select, testrun_variants, testrun_snapshots): `select_targets` turns the
arguments into executables (`testrun_select.Target`: a FILE; the package around the working directory, or a DIR
with `charmi.toml` -- every file of its own roots and of `tests/`, the entry its entry module if any,
`package_target`; the standard library's directory, `std_target`); `test_target` compiles each with
`Options.tests`, `test_runner`, `test_scope` and `test_files` into a temporary directory (compile errors: status 1,
no test runs), filters the program's tests (`selected`: `--filter` substrings of `module: name`, `--exact` equality
with the name or `module: name`), runs each selected test in its own process (`run_one`: argument the index, fd 3 a
pipe moved there in the child, stdout and stderr captured; `verdict_of` reads the record: `ok`, `fail
<description>`, `error NAME`; a signal or an exit without a record fails; a process still running after `--timeout
SECS`, default 60, 0 for none, is killed and fails) and prints the report (`test <module>: "<name>" ... ok|FAILED`,
the failures' descriptions and captured output, `test result: ...`; `write_failures`, `write_summary`).  Exit status 0
when every selected test passed, 1 for a failure or compile errors, 2 for usage or internal errors.  `check` sets
`Options.tests` (the entry FILE's tests, or without FILE those of the package's loaded own-root modules); `build` and
`run` do not.

FILE is the entry module of a program; the modules it imports are found on its search path (spec 7.6): the source
roots of the package enclosing FILE (the `charmi.toml` at or above its directory, `[source] roots`, default `src`;
without one, FILE's directory), the `[source] path` entries, the `-I DIR` / `--path DIR` roots
(`Options.search_paths`, repeatable), and the standard library, `--stdlib DIR` (`Options.stdlib`, default found by
`driver.default_stdlib`), as package `std`.  Without FILE, the package around the working directory is built from its
entry module (`[package] main`, default `main`), the manifest passed on as `Options.manifest`; the default executable
is named after `[package] name`.  `-g` adds DWARF debug information at any optimization level; it is off by default
(`-g0` turns it off again; `check` rejects it).  The driver's first stage, `project` (driver/settle.charmi
`stage_project`), builds the search path (`res.search`; a K0001 stops there); the `parse` stage parses the entry
file; the `resolve` stage reads and parses the imported ones, so their syntax errors stop the pipeline after
resolve.  `Options.entry_main` false checks the entry as a library module (its `main` is not checked; the language
server).  After the CIR checkers (`callgraph` last, P0201) the back end runs `codegen` (which first chooses the main
thread's stack: `--main-stack SIZE` = `Options.main_stack`, else `[package] main-stack` of the program's
`charmi.toml`, else `DEFAULT_MAIN_STACK`, 8 MiB) and the `stack` stage (P0202 for the entry `main`, with the frame
sizes and `Result.stack_bound`); no executable is linked when it fails.

`--emit-deps PATH` / `--emit-deps=PATH` (`Options.emit_deps_path`) makes the compile write a Make-style depfile once it
succeeded (`driver.write_depfile`, atomically; F0201 when it cannot be written; nothing when the compile failed):
`TARGET: DEP...` from `embed.depfile_text` -- the target is `Options.output` (`-o`, or the default executable), for
`check` the entry FILE; the dependencies (`driver.build_inputs`) are every module file of the module graph (std
included), the `charmi.toml` and every embedded file, as printed, sorted, deduplicated, with `\ ` / `\<TAB>` for a
space / tab, `\#` for `#`, `\:` for `:` and `$$` for `$` (`embed.make_escape`); a path with a newline or carriage
return is F0201 and nothing is written (`embed.depfile_problem`).  It needs a single FILE and is a usage error with
`run`.

Several FILEs (`run tests/run/*.charmi`) are processed one after another, each under a `==> FILE <==` line on stdout.

Exit status: 0 success; 1 compile errors (diagnostics on stderr); 2 usage or internal errors.

### `main(env: &Env)`, the start-up and the leak checks

* **`main` forms.**  `pub fn main() i32` / `void` keep their start-up (the user's `main` has link name `main`).
  `pub fn main(env: &Env) R` (`R` = `void`, `!void`, `E!void`) is an ordinary function: `sema/entry.charmi`
  (`build_env_start`) generates a HIR start function with link name `main` that calls std.env's private `from_os` and
  the user's `main`, then `start_ok(leak_check)` or, per `Err` variant, `start_err("Variant")` (`error: Variant` on
  fd 2, exit 1 through `_exit`).  `Env` is a soft built-in name: the parser sets `ast.Module.names_env` when a file
  has the identifier, and resolve loads `std.env`.
* **C start-up.**  The generated `main` is `i32 @main(i32, ptr, ptr)` for every program; the context is a word array
  (the `Slot` enum of backend/codegen/startup.charmi; argc, argv and envp among them) and `gen_start` passes them to a
  start-up that takes them (an `Env` program's `main`, or a test runner).  Those programs ignore SIGPIPE before the
  thread is created.
* **`--leak-check`** (`CliArgs.leak_check`, `Options.leak_check`; the flag, else `[build] leak_check` of charmi.toml)
  is passed to sema, which bakes it into the `start_ok` call: after `Ok` the process allocator must have no live
  allocation, else `error: N allocations (B bytes) still live at exit` and status 1.  Sema also folds the typed
  intrinsic `heap.leak_checked` to that setting (`true` or `"all"` is true), so std.heap's `ProcessAllocator`
  compiles to the platform `malloc` path or to the process Gpa, never both; the setting is already in the
  build-cache key.
* **The platform allocator**: `heap.c_free(p, n)` is a codegen call of `free_sized` or `free` (through
  `declare_extern`, so it shares std's own `free` extern and cexport's `@export("free")`), `heap.c_max_align()` a
  constant, both from `cheaders.malloc_facts` (kind "malloc": the target's `<stdlib.h>` declarations and
  `_Alignof(max_align_t)` compiled to assembly; cached like the other facts; F0103 when unknown).  `heap.tls_stripe`
  is a thread-local word holding the thread's stripe (1 + a round-robin index) for the counters and the Gpa's heaps.
* **Tests.**  `test "t" (env: &Env, alloc: Allocator)`: the test entry takes `(index, argc, argv, envp)`; sema builds
  `from_os(..)` for an `Env` parameter and `heap.process()` for an `Allocator` (X0002 otherwise).  std.testing's
  `runner_pass` writes `leak N B` instead of `ok` when the process allocator has live blocks after a passing test;
  `testrun.verdict_of` reports `leaked N allocations (B bytes)`.

### Linking and `--emit-obj`

`Options.link_args` (`--link-arg FLAG`, repeatable; `--link-arg=FLAG` in a `--variants` set) and `[build] link_args`
(`driver.manifest_link_args`; a dependency's are filtered by `project.dependency_link_arg_allowed`, K0001) are joined
by `link_args_of` -- manifest first, then `[targets."TRIPLE"]` overrides -- and passed after the objects and before the
`-l` libraries (`@link` libraries, unique, first-seen order).  `Options.emit_obj_path` (`--emit-obj PATH`) adds the
"object" stage: the module's object, with the start-up only when the program has `main`; given alone, no executable
is linked.

Linking is in process (backend/lld.charmi): charmc links with the lld of its own static LLVM through a C shim, so a
link needs no `ld.lld`, `zig cc` or C compiler; `--release` adds full LTO over the program's bitcode and the vendored
libraries' LTO objects (`ld.lto_wanted`).  `CHARMI_LINKER=cc` asks for the C compiler driver's link instead (`$CC`,
else `clang`, else `cc`; `zig cc` for a cross target, `driver.linker_command_for`).  The wasm32 build of charmc has no
LLVM and reports that it cannot link.  macOS links with `ld64.lld` against the SDK (`macos_lld_link`; `dsymutil`
makes the `.dSYM` for `-g`), wasm32-wasi with lld.WASM against LLVM-libc for wasm32 (`wasi_link`).
`--sanitize=address` links AddressSanitizer's static runtime over LLVM-libc (`add_asan_runtime`; F0104 where it is
not built, F0202 without the entry).

### Static executables

Every Linux executable is static, against LLVM-libc: backend/staticlink.charmi holds the command builders
(`lld_link_command`, `static_link_command` for the driver path), the `@link` rules (`is_system_lib`, `lib_refused`)
and the ELF and `ar` readers; build/driver/static_checks.charmi finds the libraries and checks the program before the
link.

* The LLVM-libc directory (`static_libc`, `find_static_libc`): `--llvm-libc` / `[build] llvm-libc`,
  `$CHARMI_LLVM_LIBC`, else the cache entry for the architecture; a missing one is built (`charmi target add`) unless
  `CHARMI_NO_AUTO_TARGET=1` (F0203).  Its layout is `lib/{libc.a,libm.a,crt1.o,crti.o,crtn.o,
  libclang_rt.builtins-<arch>.a}`, `include/`, `VERSION`, `COMPLETE`.  The vendored dependencies (aws-lc, SQLite,
  ...) are entries of the same cache (`vendored_dirs`; F0202 names the command that builds a missing one).
* `settle_static` (driver/settle.charmi) combines `--static` / `--no-static`, `[build] static` and an `-llvm`
  `--target`, and rewrites `Options.target_info` / `target_triple` (F0202 for macOS and Windows); `settle_target`
  merges `[targets."TRIPLE"]`.  The build-cache keys include the static setting; the libc directory reaches only the
  link, which a hit repeats.
* Before the link, `static_checks` reports F0202 for the `@link` libraries a static build refuses
  (`refused_static_libs`: `dl`, `ssl`; `refused_system_libs` for a dynamic build's shared libraries), for a missing or
  unusable libc, and via `check_static_symbols` for every undefined symbol of the object and of the `--link-arg`
  objects and archives that no `libc.a`, builtin or archive defines, at its `extern` declaration (`extern_span`) with
  `staticlink.replacement`'s help.  `check_replaced_libc_members` refuses a replaced libc function whose member would
  define a symbol twice, and `check_c_malloc_family` the same for `--c-malloc=charmi`.
* `--pie` / `--no-pie` (else `[build] pie`, else on) chooses a static-PIE or a non-PIE `ET_EXEC` and only changes the
  link.  Every object is PIC and a static build's thread-locals are local-exec, so the object never calls
  `__tls_get_addr`.  LLVM-libc has no `rcrt1.o` and its start-up applies only `IRELATIVE`, so the static-PIE link adds
  a self-relocation object (`ld.static_link`, `emit_rstart_bytes`, `backend.self_relocation_object`): `__charmi_rstart`
  walks `_DYNAMIC` relative to `__ehdr_start` (both `external hidden`, not weak: a weak one is loaded through the
  not yet relocated GOT), applies `RELATIVE` and RELR entries, calls `charmi:rstart_fail` for anything else, and
  tail-calls `_start`.  After the link `staticlink.check_static_pie` requires `ET_DYN`, no `PT_INTERP`, a `PT_DYNAMIC`
  without `DT_NEEDED` / `DT_TEXTREL`, and only `RELATIVE` / `NONE` relocations, else F0202 (the output is removed;
  help "build with `--no-pie`").  RELRO: `StartupGen.protect_relro` makes the pages of `PT_GNU_RELRO` read-only at
  start-up (a failure is the start-up failure line and status 71); `.init_array` callbacks run before it.
* `std.target.is_static()` is the typed intrinsic `target.is_static`.  std has no static-only C paths: the LLVM-libc
  entry is built with third_party/patches/llvm-libc, so std calls the same functions as on any libc.
* `errno`: std.sys.errno_slot declares the run-time intrinsic `sys.errno_location`, the only way std reads or sets
  `errno`.  Codegen declares and calls `ptr NAME()`, NAME from the C fact `errno`: `cheaders` preprocesses `#include
  <errno.h>` plus a marker and `errno` with the target's headers (a static build: the LLVM-libc entry's `include/` and
  clang's resource directory; otherwise the link's C compiler, then `zig cc -target` for a cross target) and parses
  the expansion (`errno_function_of_tokens`).  The answer is cached in `<build cache>/cheaders/<sha>.json` with the
  size and mtime of every header and of the compiler.  F0103 when no command gives an answer.  The call graph counts
  the intrinsic as an extern call of `callgraph.ERRNO_STACK` bytes.
* Two more facts use the same machinery, each its own `cheaders.answer` kind: `sys.spawn_addchdir` is lowered to the
  call of the file action `<spawn.h>` declares (the POSIX.1-2024 name, else `_np`), and `sys.c_layout` is the
  address of a private constant (`C_LAYOUT_FIELDS`: offsets of `st_mode`, `st_size`, `st_mtim`, and the sizes of
  `pthread_mutex_t` and `pthread_cond_t`) read back from `cheaders.LAYOUT_PROBE` compiled to assembly;
  `layout_problem` refuses what std's buffers cannot hold.  F0103 is reported once per compile.

### `--c-malloc=charmi`

`Options.c_malloc` / `Manifest.c_malloc` ("scudo" | "charmi", settled in `settle_static` after `settle_target`; F0104
for `charmi` without a static target and for `--leak-check=all` without `charmi`).  `driver.uses_c_malloc` adds
`std.heap.cexport` to the `resolve` stage's implicit modules; `testrun.std_target(tests_only=True)` leaves the file
out.  cexport's `@export`s are exempt from N0002's extern and C-library checks (`sema.is_c_malloc_export`; F0105 for an
`extern` of a family name with another C signature).  std.heap.cmalloc's state is the intrinsic `heap.c_state`
(emitted on first use).  Scudo stays in the one LLVM-libc entry; the object precedes `libc.a`;
`static_checks.check_c_malloc_family` runs before the link, and `ld.duplicate_malloc` turns the linker's
duplicate-definition message into the F0201 help.  `--leak-check=all` makes sema's `build_env_start` call std.env's
`start_ok_all`.

### `charmc bindgen`

charmc/src/tools/bindgen.charmi (with charmc/src/tools/bindgen/) turns a C header into a Charmi module through libclang; it shares no
stage with the compiler.  libclang's C API is linked statically into charmc (a static executable has no `dlopen`):
`bindgen.clang` declares by hand the handful of `clang-c/Index.h` functions it calls.  The command is dispatched
before the argument parser, like `fmt`.  Exit status: 0 written; 1 the header does not parse (F0101, nothing written)
or cannot be read (K0301); 2 usage or internal errors.

1. **`clang_env`** gives the include arguments: the builtin headers from `clang -print-resource-dir`, else the
   `/clang/` include directory of `cc -E -v`, and for a host build the include search list of `cc -E -v`.
2. **`walk`** parses the header (`-x c -std=gnu17`, `-target`, the include arguments, `--clang-arg`s; the detailed
   preprocessing record for macros; errors are F0101) and walks the top-level cursors once, in order.  Roots are the
   header's own declarations, or with `--allow` a match of the C name or the header path; `--block` marks a
   declaration blocked.  Reached declarations (a record, enum or typedef a mapped type names) go on a FIFO worklist
   once, keyed by USR, so nothing recurses over declarations and cycles are linear.  Records take their fields and
   offsets from clang; `layout_problem` recomputes Charmi's C layout and compares it with clang's.  A second
   worklist propagates skips over the reverse use edges (a use of a skipped or blocked declaration is skipped; an
   opaque record by value too).  Object-like macros are evaluated by clang in a second translation unit
   (`walk_macros`); integer, float and narrow string results are kept.  The type mapper (`walk_types`) returns a
   type tree or a skip reason; an attributed type is unwrapped, its nullability deciding the pointer under it.
   Declarations come out sorted by (file's first-include index, offset, name).
3. **`emit`** names everything (`assign_names`: ordinary names, then tags, anonymous records `Parent_field`, macros;
   a keyword or built-in name, or a taken one, gets a trailing `_` and a `// renamed:` comment; an extern that would
   need a rename is skipped) and writes the module in the formatter's layout: the header lines, the types and
   constants in source order (a typedef deferred until what it names is written; each struct and union followed by a
   `comptime` layout check that calls `@compile_error` on a size mismatch), `@link`, and one extern block.  Output
   is written atomically or to stdout.

Skip reasons in the output: `long double`, `_Complex`, `__int128`, `wchar_t`, a C type Charmi does not know, an
`__asm__` label, a name that is not a Charmi identifier (for a function), an empty struct or incomplete enum
(opaque), a macro using `__FILE__` / `__LINE__` / ..., a wide or NUL-holding string macro, non-UTF-8 tokens, a
flexible, zero-length or unknown-length array, a bitfield, a field not at a byte offset, a layout Charmi cannot
express (attribute or pragma), a packed union, a `static` or `inline` function, a global variable, a function-like
macro, a macro that is not an integer, float or string constant, and the uses of any of these (by value for an
opaque record).  Tests: tests/charmc/test_bindgen_charmc.py and the goldens of tests/bindgen (x86-64 and aarch64,
each checked with `charmc check` for its target).

### The build target

build/targets.charmi: `FEATURES` / `IMPLIES` / CPUs per architecture, `resolve_target(triple, cpu, features)` giving a
`TargetInfo` (a feature set is a bit set over the architecture's `FEATURES`), the closure and minimal sets, a
feature's bit for `cpu_has`, `fn_features_attr`, and `native_cpu`.  The driver resolves one `TargetInfo` from
`--target`, `--cpu` and `--target-features` before resolve and sema run (a usage error, exit 2, for a bad name; the
sema stage reports a target error as F0201); `Options.target_info` carries the result.  `parse_triple` never fails (an
unknown arch or OS gives ""), `target_supported` checks `SUPPORTED_TRIPLES`, `ALIASES` holds the short spellings
(`aarch64-linux`, `x86_64-linux`, `aarch64-macos`), and `llvm_triple` turns a darwin triple into
`arm64-apple-macosx11.0.0` (`MACOS_MIN`).

`charmi target list|add|remove` (charmc/src/tools/targetcmd.charmi) manages cached LLVM-libc, aws-lc and WASI SDK installs; cross
builds install missing runtimes on first use unless `CHARMI_NO_AUTO_TARGET=1` (F0203).  `Manifest.targets` holds
`[targets."TRIPLE"]` (`c_flags`, `link_args`, `static`, `runner`), merged by `settle_target`,
`package_link_args_for` and `csources.manifest_words_for`; charmc/src/tools/testrun.charmi wraps test, fuzz, bench and run
processes with `runner` or `qemu-<arch>`.  `charmi fuzz` (charmc/src/tools/testrun_fuzz.charmi) runs N worker processes (`-j N`)
with deterministic per-worker seeds, Ctrl-C stopping through std.testing's fuzz SIGINT words, shrunk counterexamples
persisted as files in `fuzz/corpus/<target>/<hash>.bin`, and replay before the PRNG.

### F0204

F0204 means the program uses a standard-library module the target does not support.  `check_std_target`
(driver/static_checks.charmi) reports it after `resolve` when the module graph holds `std.sys` and the target
(`--target` or the host) is not in `SUPPORTED_TRIPLES`; for wasm32-wasi, `check_wasi_calls` reports one F0204 per
refused module (`WASI_REFUSED`), at a call reached at run time in the program's own modules when there is one.
`std.target`'s `os` / `arch` of an unsupported target is F0204 at the use.

### The remote build cache

charmc/src/build/remotecache.charmi.  `buildcache.load` asks the remote after a local miss (`remotecache.fetch`), checks
the bytes with `buildcache.open_entry` (the same check as a local entry: header, namespace, format, key, sha256) and
only then writes them locally by the usual temporary-file rename; `buildcache.store` uploads after the local write
when writes are on (`remotecache.upload`).  `load_here` / `store_here` never touch the remote: a checkout's own
`build` key (buildstore.local_key) and a failing compile's entry.  The settings travel in `driver.Options.remote`
(`remotecache.Settings`: the manifest URL and the two flags; the environment is read at each use and wins);
`remotecache.none()` is the default, so the language server and anything not built by cli.flags_to_options never
use the network.  `validate` runs before a compile (cli.run_args) and again at each use (`live`), so a bad URL
from any path is never contacted.  HTTP is one `curl -q --globoff` per request: credentials on its stdin (`-H @-`),
the body on its stdout with the status appended (`-w "\n%{http_code}"`), killed past the 256 MiB cap.  Per-command
counts (failures, hits, misses, bytes down / up) are `<cache>/remote-state` (`PID` and five numbers), which turns
the remote off after two failures and feeds `charmi cache stats`.  The line is `PID COUNTS...
NONCE`, the nonce being `Settings.nonce` (the clock's nanoseconds, made once in cli.run_args), so a command that
reuses a pid does not inherit the failure count of the last.  Every remote hit is appended to `<cache>/remote-hits`
(`cmd TAB CWD TAB ARGS...` once per command, `hit TAB NS TAB KEY` per entry; a `build` or `check` command only is
recorded for a rebuild; the file is dropped at 256 KiB): `charmi cache verify` (charmc/src/build/cacheverify.charmi) runs a
random sample of those commands again with an empty `XDG_CACHE_HOME` below the cache root, no remote and the
executable at a temporary `-o`, and compares each hit entry with the rebuild's byte for byte.  A `build` entry is
compared from the part after its input log (`buildcache.build_tail`): the log probes every parent directory's
charmi.toml, so its bytes depend on how deep the checkout is.  `build --variants` reads `[cache] remote` too
(cli.manifest_remote); `-v` prints `Downloaded N cache entries (SIZE)` before `Finished`.

`remotecache.upload` only appends to `<cache>/remote-pending/<pid>-<nonce>`;
`buildcache.flush_uploads` (end of `driver.compile_file_tests` and of `build --variants`) sends the journal side by
side (one `curl --parallel --parallel-immediate`; a `file://` remote entry by entry).  `buildcache.prefetch` fetches
the `build` entry's two keys together (`remotecache.fetch_many`, downloads land in `<cache>/remote-tmp`).
`driver.stage_link` runs `buildcache.begin_uploads` (`remotecache.flush_begin`) before linking and
`buildcache.end_uploads` (`remotecache.flush_end`) after, so `obj` and `check` entries upload in the background while
the linker runs; the `build` entry stored after `stage_link` uploads in `buildcache.flush_uploads`.

### Phase times and the build cache

`CHARMI_PHASE_TIMES=<file>` (charmc/src/build/phases.charmi, wired into the driver): `driver.compile_file_tests`
reads it (`start_phases`; unset: no timers at all), `driver.run_stage` times each pipeline stage as `stage_<name>`
(`phases.begin` / `end`, exclusive: a nested stage pauses its parent) and the compile appends one JSON line,
`{"argv", "counters", "stages"}`, keys sorted.  The times are seconds of the monotonic clock (wall time, not CPU: std
has no CPU clock), so time a loaded host's runs with `/usr/bin/time` too.  Stages: `imports` (always 0.0),
`stage_project`, `stage_parse` (lexing and parsing every source file, whichever stage reached it: the entry file
in its own stage, the modules an import reaches during `stage_resolve`, whose time `driver.phase_end` moves to
`stage_parse`), `stage_resolve` (name resolution only), `stage_sema`, `stage_lower`, `stage_linearity`,
`stage_borrow`, `stage_ranges`, `stage_callgraph`, then for a build `stage_codegen`, `stage_stack`, `stage_object`,
`stage_link`.  `counters` (`diagnostics.COUNTER_NAMES`, slots `BUILD_HITS` ... `PARSED_FILES`): the build cache's
`build_hits`, `build_misses`, `obj_hits` and `obj_misses` and `parsed_files`, the files lexed and parsed
(none on a `build` hit); a counter that is 0 is left out.  For example `cd charmc && CHARMI_PHASE_TIMES=pt.jsonl charmc check src/main.charmi`.

**Stack**.  `CHARMI_STACK_REPORT=1` prints the program entry's static stack bound (P0202) on stderr: every
note of its deepest path, none left out (each recursion's pieces: `max_depth` times the deepest path back into the
recursion, per `@recursive` function), then the 60 largest frames. 

**Memory**.  `CHARMI_MEM_STATS=1` prints `charmc mem: STAGE live N MiB, peak N MiB` on stderr after each
stage (the process allocator's counters), and after each top-level comptime
evaluation `charmc ct: objects N aggs N enums N steps N branches N` (the evaluator's counters so far,
`fnbody.ct_stats_line`; tests/unit/test_comptime_iter_cost.py bounds objects per loop round with it).  A dead
local's object that no place expression named is reused by the next `bind` (`Evaluator.free_objs`), so a comptime
loop stays at flat memory.  A compile that goes past the checkers frees
the front end once `lower` has made the CIR (`driver.release_front_end`: the syntax trees, the tokens and the HIR's
bodies; not for check-only compiles, which the language server reads afterwards), then gives the CIR's instruction
list exact room for the checkers' additions (`Cir.make_check_room`); `--emit-llvm-raw` with `--stop-after=irbuild`
writes the IR as it is made (`llvmir.Module.write_spilling`).

The equivalence oracle of a performance change: every corpus file's `check` output and every buildable one's
`--emit-llvm` sha256, before and after, plus the bootstrap's stage 2 == stage 3.

**Build cache** (spec 8.7).  Below `$XDG_CACHE_HOME/charmi/` (default `~/.cache/charmi/`) the namespaces
`buildcache.NAMESPACES` (`obj/`, `build/`, `ast/`, `check/`, `gen/`, `step/`, `fmt/`, `ct/`), `compiler/` (the
memoized identity), `cheaders/` (the C header facts) and `pkg/` (the package cache, never touched); `cache stats`
and `clean` count and remove the namespaces that nothing reads yet.

* **Store** (charmc/src/build/buildcache.charmi).  An entry is `<ns>/<key[:2]>/<key>.entry`: `charmc-cache NUL ns NUL
  format NUL key NUL`, the payload's sha256 (hex) and a NUL, then the payload (little-endian records, `w_*` / `Rd`).
  `key_of(ns, compiler, parts)` is the sha256 of the namespace, its format word, `compiler_id` (the sha256 of
  `/proc/self/exe`, memoized in `compiler/<digest of path, device, inode, size, mtime, ctime>`; support/sys.charmi
  `stat_ids` knows `struct stat` on Linux x86-64 / AArch64 and macOS AArch64, elsewhere there is no cache) and the
  parts.  `load` is a miss for a missing, short, misfiled, other-format or corrupt (sha256) entry, and refreshes the
  mtime of a hit once an hour; `store` writes `<entry>.tmp-<pid>` and renames.  Directories are 0700 (`usable`: an
  own root is chmod'ed, another user's is never used, a symlinked root only when its target is not group- or
  other-writable).  `--no-cache` / `CHARMI_NO_CACHE=1` clear `Options.use_cache`; `CHARMI_CACHE_ONLY=a,b` (tests)
  limits the namespaces (`active`).
* **Limit** (`limit`, `evict`, `maybe_evict`).  `CHARMI_CACHE_MAX` (default 10 GiB, `0` none; a value that is not a
  size is the default and `cache stats` says so).  After each store: when `.evict-stamp` is older than 30 s or holds
  this process's id, under `.evict-lock` (created exclusively; stale after 10 minutes), `evict` removes the oldest
  entries of `ast`..`build` to 75 %.
* **`obj`** (driver.stage_codegen): key = the IR text, triple, CPU, features, `-O`, `-g`, whether the IR is wanted
  (`--emit-llvm`); payload = the frame sizes (P0202), the object and the module text when wanted.
* **`build`** (charmc/src/build/buildstore.charmi; driver.compile_cached for every compile without a dump; not `--static`,
  not `--variants`): `build_key` = the entry path as given, the working directory, the front end's and the back end's
  flags (`--target`, `--cpu` and for `native` the host's CPU and features, `--target-features`, `--stdlib` and std's
  directory, the `-I` roots, the package cache, `--main-stack`, `--leak-check`, `--c-malloc`, `--pie`, check / test
  flags and test files, `-O`, `-g`, the debug prefix maps, whether there is an output), the anchors' order
  (`order_words`), the C compiler by the program `PATH` finds (`tool_words`: real path and size) and `ENV_NAMES`
  (`CHARMI_MAX_NESTING`, `CHARMI_STDLIB`, `PKG_CONFIG_PATH`, the C compiler's include-path variables), each path
  word tokenized (below).  `begin` starts the input
  log; `store` writes, when the compile may be stored (spec 8.7's exclusions), the deduplicated log, the diagnostics
  (`Diagnostics.export_from`), success, the `obj` key, `@link` libraries, libm, the package link arguments, the
  `--emit-deps` list (asked with the log on) and the test names.  `replay` loads, replays the log
  (`inputs.replay`: every question asked again, any other answer is a miss), loads the `obj` entry when an output
  is wanted (one without the module text is a miss under `--emit-llvm`), imports the diagnostics
  (`import_from`) and finishes (`driver.finish_cached`: `--emit-llvm`, `--emit-obj`, the link, `--emit-deps`).
* **Relocation**.  `buildstore.anchors_of` finds the anchors (`P` package root, `W` repository,
  `S` std, `C` package cache, `H` `$HOME`; lower case: the real path when it differs); `buildcache.tokenize` /
  `expand` turn an anchor directory that starts a path into byte 1 and the letter and back (a 1 of the text is
  doubled); `mentions` finds an anchor directory anywhere.  The key words, the stored log (`relocate_log`, after
  `dedupe`) and the `--emit-deps` list are tokenized; `inputs.replay` expands each argument, asks it and compares
  the tokenized answer.  A compile is pinned (`pin` = the sha256 of its anchors list; a replay under other anchors
  misses) when its diagnostics, link arguments, libraries, IR or object name an anchor directory, when a source
  file's value path does (`files_mention`: `span.file` of an absolute path), or when a file it read does
  (`inputs.note_content` sets `InputLog.pinned` against `InputLog.anchors`, set by `log_start_at`).  Each entry is
  stored under the shared key and under `local_key` (the key and the anchors); `replay` tries the local one first.
  `build` format 3.
* **The input log** (charmc/src/build/inputs.charmi, `Diagnostics.log`: `InputLog`).  `project`, `resolve`, `embed`, `deps`,
  `csyms` and the codegen stage ask through `inputs.isfile` / `isdir` / `exists` / `islink` / `realpath` /
  `readlink` / `listdir` / `read_text` with the compile's `Diagnostics`; whole questions `embed`, `tree`, `csyms`,
  `cfacts` (`answer_now` recomputes each); `log_pause` around a whole question's own reads, `log_taint` when git ran.
  cheaders' cache (`cheaders/<sha>.json`) keys a fact by the command, the C compiler's include-path variables and the
  stamps of the user's include directories (`search_inputs`), so a header created where the compiler looks first is
  a new key.
* **Counters.**  `CHARMI_PHASE_TIMES=FILE`: each compile's line (the stage times; `driver.flush_phases`) also
  counts `build_hits`, `build_misses`, `obj_hits` and `obj_misses` (`InputLog.counts`); a command whose compiles
  wrote no line through its own `Diagnostics` (`test`, `build --variants`) ends with a line of the sums
  (phases.write_counters).  tests/unit/
  test_incremental.py reads them; tests/charmc/test_buildcache.py judges hits by the entries alone.

Every unit-test process gets a cache of its own (tests/unit/__init__.py).
