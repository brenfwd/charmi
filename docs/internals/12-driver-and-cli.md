## Driver and CLI

```
charmc build [FILE...] [-o OUT] [-O0|-O2|-Os] [-g|-g0] [--emit-llvm[=PATH]] [--emit-deps PATH] [--target TRIPLE] [--main-stack SIZE] [--leak-check] [--error-format=human|short] [--stdlib DIR] [-I DIR]... [--no-cache]   # --no-cache: phase 7c (D-440..), build/run/check/test
charmc run [FILE...] [build flags] [-- program args]   # build to a temp dir, exec, forward exit status
charmc check [FILE...] [--dump-cir] [--emit-deps PATH] [--error-format=...] [--stdlib DIR] [-I DIR]...  # front end + CIR checks, no codegen
charmc test [FILE...|DIR] [--filter TEXT]... [--exact] [--timeout SECS] [--no-run] [build flags but -o]   # phase 5a (D-216, D-219); --target / --no-run phase 6h (D-387)
charmc fmt [--check] [--error-format=human|short] [FILE|DIR|-]...   # phase 5.2 (D-309); see "Formatter"
charmc audit [FILE|DIR|std] [--format=human|json] [--target TRIPLE] [--deny-unsafe] [--require-safety] [--no-tests] [--include-std] [--stdlib DIR] [-I DIR]... [--link-arg FLAG]...   # phase 7b (D-430..D-438); see "Audit"
charmc cache dir|stats|clean   # phase 7c (D-440..); see "Phase times and the build cache"
```

`cache` is dispatched like `fmt`, before `parse_args`, to
`buildcache.cache_main`; exit status 2 for a missing, unknown or extra
argument.  `--no-cache` (parsed with the build flags; `CHARMI_NO_CACHE=1`
does the same) makes the process neither read nor write the cache
(`buildcache.disable`).

`fmt` is dispatched by `__main__.main_inner` to `fmt.cli.main` before
`parse_args` (it takes no build flags); `__main__` imports `driver` and
`cir` -- and so codegen and llvmlite -- only inside the functions that
compile (`compile_with`, `build_front`, `cmd_build_variants`, `cmd_run`), so
`charmc fmt` starts without them (D-309).

`bench` (phase 12i, D-2069..D-2071) is `test` with `Options.bench`: the parser makes a `bench "x" { .. }` a
`TestDecl` with `is_bench` and `measure { .. }` an `ast.Measure` (S0102 for none or two); `sema.tests.collect_mods`
keeps only the benches in bench mode and skips them in test mode; `control.check_measure` checks the block as
`while std.bench.measure_next() { .. }` (`tests.measure_next_call`; the driver loads std.bench implicitly).
`testrun.run_benches` runs each with `CHARMI_BENCH="BUDGET_NS SAMPLES"` (`run_one_in`), splits the `sample` records
off the verdict (`benchrun.split_record`) and reports, saves and compares with `benchrun` (statistics on the
records, no clock).  The intrinsics `bench.state` (a 1 KiB zeroed global) and `bench.keep_addr` (an empty `asm`
with a memory clobber) are std.bench's.

`test` (`charmi0/testrun.py`; `__main__.cmd_test`, `check_test_args`):
`select_targets` turns the arguments into executables (`testrun.Target`:
a FILE; the package around the working directory, or a DIR with
`charmi.toml` -- every file of its own roots and of `tests/`, the entry its
entry module if any, `package_target`; the standard library's directory,
`std_target`); `test_target` compiles each with `driver.Options(tests=True,
test_runner=True, test_scope=..., test_files=...)` into a temporary
directory (compile errors: status 1, no test runs), filters
`HProgram.tests` (`selected`: `--filter` substrings of `module: name`,
`--exact` equality with the name or `module: name`), runs each selected
test in its own process (`run_one`: argument the index, fd 3 a pipe moved
there in the child, stdout / stderr captured; `verdict_of` reads the
record: `ok`, `fail <description>`, `error NAME`; a signal or an exit
without a record fails; a process still running after `--timeout SECS`,
default `__main__.DEFAULT_TEST_TIMEOUT` = 60, 0 for none, is killed and
fails, D-219) and prints the report (`test <module>: "<name>"
... ok|FAILED`, the failures' descriptions and captured output, `test
result: ...`; `write_failures`, `write_summary`).  Exit status 0 when every
selected test passed, 1 for a failure or compile errors, 2 for usage /
internal errors.  `check` sets `Options.tests` (the entry FILE's tests, or
without FILE those of the package's loaded own-root modules); `build` /
`run` do not.

FILE is the entry module of a program; the modules it imports are found
on its search path (spec 7.6; D-100): the source roots of the package
enclosing FILE (the `charmi.toml` at or above its directory, `[source]
roots`, default `src`; without one, FILE's directory), the `[source] path`
entries, the `-I DIR` / `--path DIR` roots (`driver.Options.search_paths`,
repeatable), and the standard library, `--stdlib DIR`
(`driver.Options.stdlib`, default `<repo>/std`,
`project.default_stdlib`), as package `std`.  Without FILE, the package
around the working directory is built from its entry module (`[package]
main`, default `main`; `__main__.find_package_entry`, D-107), the manifest
passed on as `driver.Options.manifest`; the default executable is named
after `[package] name`.  A `-I` / `--path` / `--stdlib` that is not a
directory is a usage error (`__main__.check_search_dirs`), and `link`
reports an output path that is a directory as F0201 before running the
linker (an output starting with `-` is passed as `./-x`; D-109).  `-g` adds DWARF debug information at any
optimization level; it is off by default (`-g0` turns it off again;
`check` rejects it; D-098).  The driver's first stage, `project`, builds
the search path (`res.search`; a K0001 stops there); the `parse` stage
parses the entry file; the `resolve` stage reads and parses the imported
ones, so their syntax errors stop the pipeline after resolve.
`driver.Options.entry_main` False checks the entry as a library module
(its `main` is not checked; the language server, D-107).  After the CIR
checkers (`callgraph` last, P0201) the back end runs `codegen` (which first
chooses the main thread's stack, `choose_main_stack`: `--main-stack SIZE` =
`driver.Options.main_stack`, else `[package] main-stack` of the program's
`charmi.toml` = `project.Manifest.main_stack`, else 8 MiB; sizes by
`project.parse_size`, D-131) and the `stack` stage (P0202 for
`program_entry`, `main`, with `Result.frame_sizes`; `Result.stack_bound`);
no executable is linked when it fails.

`--emit-deps PATH` / `--emit-deps=PATH` (phase 4d, D-166;
`driver.Options.emit_deps_path`) makes `compile_file` write a Make-style
depfile once the compile succeeded (`driver.write_depfile`, atomically
through `embed.write_atomic`; F0201 when it cannot be written; nothing when
the compile failed): `TARGET: DEP...` from `embed.depfile_text` -- the
target is `Options.output` (`-o`, or the default executable), for `check`
the entry FILE; the dependencies (`driver.build_inputs`) are every module
file of `scope.graph.modules` (std included), the `charmi.toml` and every
file of `HProgram.embedded_files`, as printed, sorted, deduplicated, with
`\ ` / `\<TAB>` for a space / tab, `\#` for `#`, `\:` for `:` and `$$`
for `$` (`embed.make_escape`); a path with a newline or carriage return is
F0201 and nothing is written (`embed.depfile_problem`, D-169).  Paths are
written back as their bytes (surrogate escapes).  It needs a single FILE
and is a usage error with `run`.  `driver.Options.embed_cache` (an
`embed.FileCache`) is passed to the sema stage's `embed.EmbedSession`
(`Result.embeds`).

Several FILEs (`run tests/run/*.charmi`, spec 10) are processed one after
another, each under a `==> FILE <==` line on stdout (decisions D-046).

Exit status: 0 success; 1 compile errors (diagnostics on stderr); 2 usage /
internal errors. Linking: `cc` (clang preferred: use `$CC`, else `clang` if on
PATH, else `cc`) with `-no-pie` not required; pass collected `@link` libs.

### `main(env: Env)`, the start-up and the leak checks (phase 5f, D-255, D-262)

* **`main` forms.** D-016's `pub fn main() i32` / `void` keep their
  start-up (the user's `main` has link name `main`).  `pub fn main(env:
  Env) R` (`R` = `void`, `!void`, `E!void`) is an ordinary function:
  `Checker.build_env_start` generates HIR `charmi:env_start(argc: i32,
  argv: usize, envp: usize) i32` with link name `main` that calls std.env's
  private `from_os` and the user's `main`, then `start_ok(leak_check)` or,
  per `Err` variant, `start_err("Variant")` (`error: Variant` on fd 2, exit
  1 through `_exit`).  `Env` is a soft built-in name: the parser sets
  `ast.Module.names_env` when a file has the identifier, and resolve loads
  `std.env` (`ENV_MODULE`).
* **C start-up.** `StartupGen.gen_main` is `i32 @main(i32, ptr, ptr)` for
  every program; the context is `[8 x i64]` (slots 4-6: argc, argv, envp)
  and `gen_start` passes them to a start-up that takes them
  (`StartupGen.takes_os`: an `Env` program's `main`, or a test runner).
  Those programs ignore SIGPIPE (`signal(13, SIG_IGN)`) before the thread
  is created.
* **`--leak-check`** (`CliArgs.leak_check`, `driver.Options.leak_check`,
  `driver.choose_leak_check`: the flag, else `[build] leak_check` of
  charmi.toml via `project.read_build_table`) is passed to
  `sema.check(..., leak_check)`, which bakes it into the `start_ok` call:
  after `Ok` the process allocator must have no live allocation, else
  `error: N allocations (B bytes) still live at exit` and status 1.  Phase
  7h (D-519): sema also folds the typed intrinsic `heap.leak_checked` to
  that setting (`True` or `"all"` is true), so std.heap's
  `ProcessAllocator` compiles to the platform `malloc` path or to the
  process Gpa, never both; the setting is already in the build-cache key.
* **The platform allocator** (phase 7h, D-519, D-520): `heap.c_free(p, n)`
  is a codegen call of `free_sized` or `free` (`ModuleGen.c_free_fn`, through
  `declare_extern`, so it shares std's own `free` extern and cexport's
  `@export("free")`), `heap.c_max_align()` a constant, both from
  `cheaders.malloc_facts` (kind "malloc": <stdlib.h>'s declarations and
  `_Alignof(max_align_t)` compiled to assembly, `MALLOC_PROBE`; cached like
  the other facts, CACHE_VERSION 4; F0103 when unknown).  `heap.tls_stripe`
  is a thread-local word (`charmi:heap_stripe`) holding the thread's stripe
  (1 + a round-robin index) for the counters and the Gpa's heaps.  Layout of
  `heap.process_state` (16 KiB): std.os.signal's self-pipe and busy words at
  992/996 (D-2641), std.testing's fuzz SIGINT words at 1000/1004, std.llvm's words at 1008/1012, std.sys's
  descriptor lock at 1020, the parking lot from 1024, the next stripe at
  10176, 16 counter stripes of 64 bytes at 10240, the reported peak at
  11264, the process Gpa from 11392.  `heap.c_state` is 4096 bytes.
* **Tests.** `test "t" (env: Env, alloc: Allocator)`: `charmi:test_main`
  takes `(index, argc, argv, envp)`; `Checker.test_args` builds `from_os(..)`
  for an `Env` parameter and `heap.process()` for an `Allocator`
  (`test_param_kinds`; X0002 otherwise).  std.testing's `runner_pass`
  writes `leak N B` instead of `ok` when the process allocator has live
  blocks after a passing test; `testrun.verdict_of` reports `leaked N
  allocations (B bytes)`.

### Linking and `--emit-obj` (phase 6a, D-337, D-338)

`Options.link_args` (`--link-arg FLAG`, repeatable; `--link-arg=FLAG` in a `--variants` set, `Variant.link_args`)
and `[build] link_args` (`project.read_build_table`; `driver.manifest_link_args`) are joined by `link_args_of` --
manifest first -- and passed to `cc` after the objects and before the `-l` libraries (`HProgram.link_libs`, unique,
first-seen order).  `Options.emit_obj_path` (`--emit-obj PATH`) adds the "object" stage (`write_object`): the
module's object, with the start-up only when the program has `main`; given alone, no executable is linked.

### Static executables (phase 7d, D-447..D-457)

charmi0/staticlink.py (stdlib only) is the shared module: the LLVM-libc directory (`find_libc`: `--llvm-libc` /
`[build] llvm-libc`, `$CHARMI_LLVM_LIBC`, else the newest complete entry of `cache_root()` for the architecture (charmc:
the one the most vendored dependencies were built against, the newest on a tie, so a newer libc built alone does not
hide aws-lc's; the builders take the newest); the
layout is `lib/{libc.a,libm.a,crt1.o,crti.o,crtn.o,libclang_rt.builtins-<arch>.a}`, `include/`, `VERSION`,
`COMPLETE`), `static_link_command`, `link_flags` (the `@link` libraries a static build maps to nothing or refuses),
the ELF `.symtab` and `ar` readers (`elf_symbols`, `ar_members`, `archive_symbols`) and `missing_symbols`.
`targets.TargetInfo.static` (`make_static`: the triple's environment becomes `llvm`, `target_supported` accepts `-gnu`,
none and, on Linux, `-llvm`; `-musl` is F0204 with the help "use `--static`") is set by `driver.settle_static`, which
`compile_file`, `compile_front` and `cached_variant` call before anything reads the target: it combines `--static` /
`--no-static`, `[build] static` (`project.Manifest.static`, `llvm_libc`) and an `-llvm` `--target`, and rewrites
`Options.target_info` / `target_triple` (F0202 for macOS and Windows).  The build-cache keys include `static`
(`buildcache.target_parts`, `OPTION_KEYED`); `llvm_libc` reaches only the link, which a hit repeats.

No import check runs after `resolve` any more (phase 7d's `check_static_imports` is gone, D-459): `std.crypto` is available
in static builds.  The link stage first reports F0202 for the `@link` libraries a static build refuses
(`refused_static_libs`: `dl`, `ssl`), resolves the libc directory (F0202 "no LLVM-libc for ..." with the build
command; F0202 "cannot be used" when `staticlink.check_archives` finds `libc.a` or the builtins unreadable), drops `crypto` from the
libraries when the object and the link arguments need nothing LLVM-libc lacks (`driver.unused_crypto`: an imported but unused
`std.crypto.aes`, D-460; a `-lcrypto` link argument always stays), resolves the OpenSSL
directory when the program links `crypto` (`driver.static_openssl`, `staticlink.find_openssl`: `--openssl` /
`[build] openssl`, `$CHARMI_OPENSSL`, else the newest complete `openssl-*-<arch>-*` entry whose `VERSION` says it was built against
the libc recipe in use; F0202 "no OpenSSL for ..." with the build command; F0202 "cannot be used for <triple>" when
`staticlink.check_openssl_archive` finds `lib/libcrypto.a` no ELF archive with symbols or built for another architecture, by
the members' `e_machine`, D-460), runs
`check_static_symbols` (every undefined symbol of the object and of the `--link-arg` objects/archives
that no `libc.a`, builtins or object defines is F0202 at its `extern` declaration, with `staticlink.REPLACEMENTS`'
help; `libcrypto.a` is one of those archives; the span comes from `Result.extern_spans`, kept in the build cache, and is used
only for a name the program's own object needs, so a same-named `extern` elsewhere is never blamed for an archive's need; a
name the object needs that the cache's OpenSSL entry defines gets the help to put it in an `@link("crypto")` block,
`driver.libcrypto_names`, D-460) and calls
`link(.., libc_dir, openssl_dir)`, i.e.
`driver.static_link`: `CC [--target=T] -static -nostdlib -nostartfiles -o OUT crt1.o crti.o OBJ LINK_ARGS [-LSSL/lib] -LDIR/lib
-lLIB.. DIR/lib/libc.a DIR/lib/libm.a BUILTINS crtn.o` (the archives by path: `zig cc` reads `-lc` as its own libc;
`-static` alone gives `ET_EXEC`, D-455; `-lcrypto`, only when the program's libs hold `crypto`, stands before libc.a).  A `$CC` that is not clang is F0202; a failed cross link gets
`cross_link_hint`'s `zig cc -target <arch>-linux-none`.  `--target` with the `llvm` environment on another OS or an
unknown architecture is F0202 in `settle_static`.  `charmc test std --static` runs every std module, the crypto ones included.

**Static-PIE (phase 7f, D-501..D-506).**  `Options.pie` (`--pie` / `--no-pie`, else `[build] pie`, else on; settled in
`settle_static`) chooses the link only: it is in `buildcache.OPTION_EXCLUDED`, since the object is the same for both kinds.
Every object is PIC (`create_target_machine`: `reloc="pic"`, amending D-454), and a static build's thread-locals
(`ModuleGen.thread_local_i64`: `charmi:depth:*`, `charmi:stack_limit`, `charmi:fiber_slot`) are
`thread_local(localexec)`, so the object has `R_X86_64_TPOFF32` / `R_AARCH64_TLSLE_*` only and never calls
`__tls_get_addr`; a dynamic build keeps general-dynamic.  The static-PIE link is `CC [--target=T] -static-pie -nostdlib
-nostartfiles -Wl,-e,__charmi_rstart -o OUT rstart.o crt1.o ...` (`zig cc`: `-static -pie`, since it reads `-static-pie`
as a non-PIE link); `rstart.o` is `codegen.self_relocation_object(triple)`, written next to `main.o` by
`driver.static_link`.  Why it exists: LLVM-libc (22.1.2 and the pinned main commit alike) has no `rcrt1.o` and its
`do_start` applies only `IRELATIVE` from `__rela_iplt_*` (which a PIE does not have), never `R_*_RELATIVE`.
`self_relocation_ir` is plain IR: `charmi:self_relocate` walks `_DYNAMIC` (`DT_RELA`/`DT_RELASZ`, `DT_RELR`/`DT_RELRSZ`)
relative to `__ehdr_start` -- both `external hidden`, NOT weak: a weak one is loaded from the GOT, which is not yet
relocated -- applies `RELATIVE` entries and RELR words, skips `NONE`, and calls `charmi:rstart_fail` (machine code in
`.text` like the fiber switch: `write(2, ..)` and `exit_group(127)`, D-391's reason) for anything else;
`__charmi_rstart` (`"stackrealign"` on x86-64: the ELF entry has `rsp` 16-aligned and no return address) calls it and
`musttail`-calls `_start`, which finds `argc` where the kernel left it.  The object has only PC-relative and branch
relocations.  After the link, `staticlink.check_static_pie` (stdlib ELF reader) requires `ET_DYN`, no `PT_INTERP`, a
`PT_DYNAMIC` with no `DT_NEEDED` / `DT_TEXTREL`, and only `RELATIVE` / `NONE` in `DT_RELA` and `DT_JMPREL`, else F0202
"the static-pie executable needs the relocation `R_..`" (the output is removed; help "build with `--no-pie`").  A
link that fails with the linker's "recompile with -fPIE" gets F0201's help to rebuild that input with `-fPIE`.  RELRO:
`StartupGen.protect_relro` (static builds, both kinds) reads the program headers at `__ehdr_start + e_phoff` (GNU ld's
static-PIE has no `PT_PHDR`), takes the load bias from the `PT_LOAD` at file offset 0 and `mprotect`s the whole pages
of `PT_GNU_RELRO` `PROT_READ`; a failure is the start-up failure line and status 71.  `.init_array` callbacks run
before it (in LLVM-libc's `_start`), with RELRO still writable.  `staticlink.elf_relocations` /
`position_dependent_relocations` are the reader `tools/llvm_libc_probe.py --pic DIR` uses (0 non-PIC members in libc.a,
libm.a, the builtins, the crt files and libcrypto.a on both architectures).

tools/openssl_build.py (D-459; stdlib + `staticlink`) builds the OpenSSL entry: it extracts the pinned tarball under
`<cache>/src/`, runs `perl Configure` (`-nostdinc`, the clang resource headers and the libc entry's headers, nothing else:
no shim; what LLVM-libc 22.1.2 lacked the pinned main commit has, D-460, D-500)
out of tree with the option table `OPTIONS` (one comment per option), then `make build_generated` and `make libcrypto.a` (two
runs: one `make` with both targets compiled the asn1 files before the generated headers existed), audits the archive
(`archive_audit`: what it needs and does not define, minus `libc.a`, `libm.a` and the builtins, must be empty; the list is the
entry's `UNDEFINED` file), checks `configuration.h` seeds from `getrandom` only (`staticlink.rand_seed_problem`) and writes
`lib/libcrypto.a`, `include/openssl/`, `LICENSE.txt`, `VERSION`, `UNDEFINED`, `COMPLETE` (last).  The recipe hash covers the version, the
tarball sha256, the architecture, the option table, `clang --version` and the libc recipe; not
`--jobs` or the cache location, and the libc include path is relative to the build directory, so the archive's
bytes do not either (D-460); `<cache>/.<entry>.lock` (`flock`) makes a second build of one entry wait.  tests/unit/test_openssl.py tests it with fake `perl` / `make` / `clang` scripts and a fake
tarball; its `RealOpensslTests` need the built entries.

`std.target.is_static()` is the typed intrinsic `target.is_static` (`sema.TYPED_INTRINSICS`, an `HBoolLit`).  std has no
static-only C paths: the LLVM-libc cache entry is built with third_party/patches/llvm-libc (D-456), so the start-up, std.sys
and std.net call the same functions as a glibc build.  A static object is compiled with the `static` relocation model
(`create_target_machine`, D-454): local-exec thread-locals, no `__tls_get_addr`.
tools/llvm_libc_probe.py `--program OBJ --entrypoints tests/data/llvm_libc_entrypoints/<arch>.txt` is the per-program
coverage check (`test_static.ProgramCoverageTests` adds the entrypoint lines of the patch series to the upstream lists;
compiler-rt builtins are counted apart).

`errno` (D-457): std.sys.errno_slot declares the run-time intrinsic `sys.errno_location` (`fn _() *mut i32`,
`sema.RUNTIME_INTRINSICS`), the only way std reads or sets `errno`.  Codegen (`ModuleGen.errno_location`) declares and
calls `ptr NAME()`, NAME from `codegen.Options.c_fact("errno")`, which the driver sets to `driver.c_fact_for`:
charmi0/cheaders.py (stdlib only) preprocesses `#include <errno.h>` plus a marker and `errno` with the target's headers
(`preprocessor_commands`: for a static build the LLVM-libc entry's `include/` and clang's resource directory with
`-nostdinc`; otherwise the link's C compiler with `--target=`, then `zig cc -target` as the fallback for a cross target
whose headers the compiler lacks) and parses the expansion (`errno_function_of_tokens`: `(*NAME())` under parentheses,
casts, attributes, `__extension__`).  The answer is cached in `<build cache>/cheaders/<sha>.json` with the size and
mtime of every header the line markers name and of the compiler executable.  F0103 when no command gives an answer
(codegen gets the placeholder `charmi.errno.unresolved`; the compile fails).  A static build's libc is resolved once
per compile (`driver.static_libc`, kept in `Options` for the same `Diagnostics`), so F0202 for a missing libc is
reported once, at code generation.  The call graph counts the intrinsic as an extern call of `callgraph.ERRNO_STACK`
(2048) bytes (`callgraph.ERRNO_FN`).

The same machinery gives two more facts (D-458), each its own `cheaders.answer` kind and cache file:
`sys.spawn_addchdir` (`unsafe fn(fa: *mut u8, path: *u8) i32`, declared in std/sys.charmi as
`posix_spawn_file_actions_addchdir`) is lowered by `ModuleGen.spawn_chdir` to a call of the file action the
preprocessed `<spawn.h>` declares (`spawn_chdir_of_text`: the POSIX.1-2024 name, else `_np`; the call graph counts
it as `callgraph.SPAWN_CHDIR_FN`, 16384 bytes), and `sys.c_layout` (`fn() *usize`) is the address of the private
constant `@".charmi.c_layout"` (`ModuleGen.c_layout_global`, `codegen.C_LAYOUT_FIELDS`: the offsets of
`st_mode`, `st_size`, `st_mtim.tv_sec`, `.tv_nsec`, the sizes of `pthread_mutex_t`, `pthread_cond_t`).  The layout
comes from compiling `cheaders.LAYOUT_PROBE` to assembly (`compiled_asm`: the preprocessor command with `-S -o FILE`)
and reading the array back (`layout_of_asm`: `.quad` / `.xword` / `.8byte` after the label, `_`-prefixed on
Mach-O); `layout_problem` refuses what std's 256-byte buffer and 64-byte parking-lot halves cannot hold.  F0103 is
reported once per compile (`driver.C_FACT_WHAT` names the first fact that failed).

tools/llvm_libc_probe.py lists what static builds need (std's `extern "c"` blocks, `staticlink.STARTUP_C_FUNCTIONS`,
`COMPILER_EMITTED`, and for an entry directory its `errno` function) and compares it with an archive or an upstream
`entrypoints.txt`; tools/llvm_libc_build.py builds the cache (the pristine tree copied to `src/x-patched-<hash>` and
the patch series applied with `git apply`, its contents in the recipe hash; two `runtimes` builds: libc with scudo as
its `malloc`, then the compiler-rt builtins against the libc's headers; zig's lld and kernel headers; D-455, D-456;
`--source DIR` builds a developer's tree incrementally into `<version>-<arch>-dev`); tools/ci_static.sh is ci.sh's `static` stage; tests/unit/test_static.py (fake libc directories made with clang,
a `$CC` script that records its arguments) and the cache-gated RealLibcTests are the tests.

### `--c-malloc=charmi` (phase 7g, D-507..D-513)

`Options.c_malloc` / `Manifest.c_malloc` ("scudo" | "charmi", settled in `driver.settle_static` after
`settle_target`; F0104 for `charmi` without a static target and for `--leak-check=all` without `charmi`).
`driver.uses_c_malloc` adds `std.heap.cexport` to the `resolve` stage's implicit modules (the language server's
`lsp/analysis.c_malloc_charmi` likewise); `testrun.std_target(tests_only=True)` leaves the file out.  cexport's
`@export`s are exempt from N0002's extern and C-library checks (`sema.is_c_malloc_export`, `check_c_malloc_extern`:
F0105 for an `extern` of a family name with another C signature), and `ModuleGen.declare_extern` returns the export's
C entry (`exports_by_symbol`) for such an extern.  std.heap.cmalloc's state is the intrinsic `heap.c_state`
(`ModuleGen.c_state_global`, `C_STATE_SIZE` = 1024 bytes, `.charmi.c_state`, emitted on first use): a `GpaState`
and, at byte 1016, the lock.  Scudo stays in the one LLVM-libc entry; the link is unchanged (the object precedes
`libc.a`); `driver.check_c_malloc_family` runs `staticlink.c_malloc_missing` (the WEAK C names of `libc.a`'s
`MALLOC_MEMBER`, `wrappers_c.cpp.o`, read by `libc_malloc_family` / `weak_definitions`) before the link, and
`driver.duplicate_malloc` turns the linker's duplicate-definition message into the F0201 help.  `--leak-check=all`
makes sema's `build_env_start` call std.env's `start_ok_all` (`env_start_all`) instead of `start_ok(true)`.

### `charmc bindgen` (phase 6b, D-340, D-341)

`charmi0/bindgen/` turns a C header into a Charmi module through libclang; it shares no stage with the compiler
(it imports only `targets`, `diagnostics`, `lexer` / `resolve` for the reserved names, and `fmt`).  The command
is dispatched in `__main__.main_inner` before `parse_args`, like `fmt`.

Pipeline (`bindgen.generate`):

1. **`clang_env.py`** -- `load()` imports `clang.cindex` (the `bindgen` uv group: the PyPI `libclang==18.1.1`
   wheel; `uv sync --group bindgen` verified on the reference host, which also has `libclang-21.so.1`) and
   chooses the library: `CHARMI_LIBCLANG`, the wheel's `clang/native/libclang.so`, `ctypes.util.find_library
   ("clang")`, `/usr/lib/llvm-*/lib/libclang*.so*` and `/usr/lib/*/libclang-*.so.*` newest first
   (`system_candidates`, `version_key`); once per process (`LOADED`), `EnvError` -> D006 otherwise.
   `include_args(cross)` gives `-resource-dir` (`clang -print-resource-dir`, else `cc -E -v`) and, for a host
   build, `cc -E -v`'s search list as `-isystem`.  `Extra` declares, with ctypes, the libclang calls the
   bindings lack: `clang_Cursor_Evaluate` and the `clang_EvalResult_*` getters, `clang_Cursor_isFunctionInlined`,
   `clang_Cursor_isMacroFunctionLike`, `clang_Type_getNullability` / `clang_Type_getModifiedType`
   (`strip_attributed`), and `arg_types` / `kind_id` / `known_kind`, which read type kinds without the bindings'
   `TypeKind.from_id` (it raises ValueError for attributed types and `_Float16`; an unknown kind is a skip, and
   `Walker.analyze` turns any ValueError left into a skip, never I0001).
2. **`walk.py`** -- `Walker.parse()` (`-x c -std=gnu17`, `-target`, the include arguments, `--clang-arg`s;
   `PARSE_DETAILED_PROCESSING_RECORD` for macros, `CXTranslationUnit_IncludeAttributedTypes` for `_Nonnull`);
   errors become `ClangError`s -> F0101.  `run()` walks the
   translation unit's top-level cursors once, in order: roots (`in_scope`: HEADER's own declarations, or with
   `--allow` a full match of the C name, the header path or its base name) are `reach`ed -- a `Decl` keyed by
   USR (location for the rare cursor without one) put on a FIFO worklist once (`decls` is the visited map);
   `--block` marks a decl "blocked" instead.  A function reached again (`redeclared`) takes a prototype over a
   K&R declaration and records an `__asm__` label (`asm_label`; such a function is skipped).  `analyze` maps each worklist decl's types (`types.Mapper`), which
   `reach`es every record, enum and typedef it names and records the uses (`Use(key, by_value)`); nothing
   recurses over declarations, so self-referential records, cycles, chains and repeated inclusion are linear.
   Records: fields from `Type.get_fields()` (C11 anonymous members included, named `anonN`), offsets from
   `get_field_offsetof`, `layout_problem` recomputes Charmi's C layout (D-330/D-332) and compares it with
   clang's size, alignment and offsets.  `propagate()` is a second worklist over the reverse use edges
   (skipped / blocked / `value_opaque`, D-340).  `eval_macros` builds the second translation unit
   (`__charmi_bindgen_macros.c`, unsaved, beside the header, the header through `-include`; a `sizeof` per macro
   tells an embedded NUL) and keeps integer, float and narrow string results; `dynamic_use` (a worklist over
   `macro_defs`, every macro of the TU) skips macros reaching `__FILE__`, `__LINE__`, `__DATE__`, ....
   Decls are returned sorted by `order` = (file's first-include index, offset, name).
3. **`types.py`** -- `Mapper.map(t, pos)` returns a `CType` tree ("prim", "ptr", "array", "fn", "named" by key);
   `Skip(reason)` for what Charmi cannot express.  An attributed type is unwrapped, its outermost nullability
   deciding the pointer under it.  Positions (`PARAM`, `RESULT`, `FIELD`, `POINTEE`, `ALIAS`,
   `ELEM`, `CB_PARAM`, `CB_RESULT`) decide nullability; `KNOWN_TYPEDEFS` maps `size_t`, `intN_t`, ... by name.
   The loop over one type is bounded by the C type expression (`MAX_TYPE_DEPTH`).
4. **`emit.py`** -- `assign_names` (ordinary names, then tags, anonymous records `Parent_field`, macros;
   `is_reserved` = keywords, built-in types and variants, `_`, `Self`, `Range`, `Vector`, `Option`, `Result`;
   trailing `_` with a `// renamed:` comment; `charmi_ident` replaces characters a Charmi identifier cannot hold
   by `_`; an extern needing a rename is skipped).  `Emitter.render` writes the header lines, the types and
   constants in order (`emission_order`: source order, a typedef deferred until the records and typedefs it
   names are written, with counts so it is linear) (each struct and union followed by its `comptime` layout
   block of `comptime if T.size != N { @compile_error(..) }` lines), `@link`, and one extern block.  The text
   is then formatted with `fmt.format_source`; output is written atomically (`write_atomic`) or to stdout.

Mapping table and skip reasons: D-340.  Skip reasons in the output: `long double`, `_Complex`, `__int128`,
`wchar_t`, a C type the bindings do not know (`_Float16`), an `__asm__` label, a name that is not a Charmi
identifier (for a function), an empty struct or incomplete enum (opaque), a macro using `__FILE__` / `__LINE__` /
..., a wide or NUL-holding string macro, non-UTF-8 tokens, a flexible / zero-length / unknown-length array, a bitfield, a field not at a byte offset, a layout
Charmi cannot express (attribute or pragma), a packed union, a `static` or `inline` function, a global variable,
a function-like macro, a macro that is not an integer, float or string constant, a name an extern cannot be
renamed from, and the uses of any of these (by value for an opaque record).  Tests: tests/unit/test_bindgen.py
(goldens in tests/bindgen for x86-64 and aarch64, each `charmc check`ed for its target; committed bindings
current; CLI; robustness and @performance scaling), the `c-bindgen` run tests (bindgen_clib, bindgen_zlib,
bindgen_pkg, bindgen_regress, tests/test/bindgen_tests), the rejects c0005_bindgen_layout, n0101_bindgen_not_pub,
p0001_bindgen_const_len, n0001_bindgen_skipped, and tests/lsp `BindgenFeatureTest`; the review regressions are the
golden tests/bindgen/regressions.h and `ReviewTests`.

### The build target (phase 5.3, D-324)

charmi0/targets.py: `FEATURES` / `IMPLIES` / `CPUS` per architecture,
`resolve_target(triple, cpu, features) -> TargetInfo` (`TargetError` on a bad
name), `closure`, `minimal`, `implied_by`, `known_anywhere`, `arch_knows`,
`feature_index` (a feature's bit for `cpu_has`), `fn_features_attr`,
`native_cpu` (the only LLVM use).  `__main__.resolve_target_args` reads
`--target` / `--cpu` / `--target-features` (usage error, exit 2);
`driver.Options(target_info=)` carries the result and `Options.target()`
resolves the default lazily.  Phase 6h (D-383): `parse_triple` (never raises;
"" for an unknown arch / OS), `target_supported` over `SUPPORTED`,
`llvm_triple` (a darwin triple becomes `arm64-apple-macosx11.0.0`, used by
`codegen.target_triple`), `MACOS_MIN`; the linker gets
`-mmacosx-version-min=11.0` for darwin; the sema stage reports a `TargetError` as F0201
and passes it to `sema.check`; `codegen_options` passes it to `codegen.Options.target`.  testrun.py passes it through to the test build.

Phase 12j (`tools/targetcmd.charmi`, `build/project.charmi`, `build/csources.charmi`, `tools/testrun.charmi`, D-2430..D-2432):
`charmi target list|add|remove` queries and manages cached LLVM-libc / OpenSSL (`tools/llvm_libc_build.py`,
`tools/openssl_build.py`) and WASI SDK (`tools/wasi_sdk.py`) installs; cross builds auto-install missing
runtimes in `driver.find_static_libc` / `driver.wasi_link` unless `CHARMI_NO_AUTO_TARGET=1` (`F0203`).
`project.Manifest.targets` holds `[targets."TRIPLE"]` (`c_flags`, `link_args`, `static`, `runner`),
merged by `driver.settle_target`, `driver.package_link_args_for`, `csources.manifest_words_for`, and `cli.charmi` /
`tools/testrun.charmi` (wrapping test/fuzz/bench/run processes via `runner` or `qemu-<arch>`).
`charmi fuzz` runs N worker processes (`-j N`) with deterministic per-worker seeds, Ctrl-C stopping via
`std.testing.fuzz_sigint_*`, shrunk counterexample persistence (`CHRMFUZ1` files in `fuzz/corpus/<target>/<hash>.bin`),
and replay-before-PRNG execution.

### F0204 (phase 5b)

After `resolve`, `driver.check_std_target` reports F0204 when the module
graph holds `std.sys` and `targets.target_supported(--target or host
triple)` is false: the supported (arch, OS) pairs are `targets.SUPPORTED`
(x86-64 and aarch64 Linux, aarch64 macOS; phase 6h, D-383).  The note names
`targets.SUPPORTED_TRIPLES`.  `targets.parse_triple` never raises (an
unknown arch or OS is ""); `std.target`'s `os` / `arch` of such a target is
F0204 at the use.

### The remote build cache (phase 12l, D-2090..D-2093)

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
the remote off after two failures and feeds `charmi cache stats`.  Unit 2 (D-2130..D-2132): the line is `PID COUNTS...
NONCE`, the nonce being `Settings.nonce` (the clock's nanoseconds, made once in cli.run_args), so a command that
reuses a pid does not inherit the failure count of the last.  Every remote hit is appended to `<cache>/remote-hits`
(`cmd TAB CWD TAB ARGS...` once per command, `hit TAB NS TAB KEY` per entry; a `build` or `check` command only is
recorded for a rebuild; the file is dropped at 256 KiB): `charmi cache verify` (charmc/src/build/cacheverify.charmi) runs a
random sample of those commands again with an empty `XDG_CACHE_HOME` below the cache root, no remote and the
executable at a temporary `-o`, and compares each hit entry with the rebuild's byte for byte.  A `build` entry is
compared from the part after its input log (`buildcache.build_tail`): the log probes every parent directory's
charmi.toml, so its bytes depend on how deep the checkout is.  `build --variants` reads `[cache] remote` too
(cli.manifest_remote); `-v` prints `Downloaded N cache entries (SIZE)` before `Finished`.  tests/run_tests.py
`--cache-twice` builds one case in 16 (`--cache-twice-remote N`) also with a writer and a reader of a `file://`
remote, each with an empty local cache.

Unit 3 (D-2255, D-2256): `remotecache.upload` only appends to `<cache>/remote-pending/<pid>-<nonce>`;
`buildcache.flush_uploads` (end of `driver.compile_file_tests` and of `build --variants`) sends the journal side by
side (one `curl --parallel --parallel-immediate`; a `file://` remote entry by entry).  `buildcache.prefetch` fetches
the `build` entry's two keys together (`remotecache.fetch_many`, downloads land in `<cache>/remote-tmp`).
Unit 4 (D-2440): `driver.stage_link` runs `buildcache.begin_uploads` (`remotecache.flush_begin`) before linking and
`buildcache.end_uploads` (`remotecache.flush_end`) after, so `obj` and `check` entries upload in the background while
the linker runs; the `build` entry stored after `stage_link` uploads in `buildcache.flush_uploads`.

### Phase times and the build cache (phase 5i, D-282, D-286; phase 7c, D-440)

`CHARMI_PHASE_TIMES=<file>` (charmc/src/build/phases.charmi, wired into the driver by D-1870): `driver.compile_file_tests`
reads it (`start_phases`; unset: no timers at all), `driver.run_stage` times each pipeline stage as `stage_<name>`
(`phases.begin` / `end`, exclusive: a nested stage pauses its parent) and the compile appends one JSON line,
`{"argv", "counters", "stages"}`, keys sorted.  The times are seconds of the monotonic clock (wall time, not CPU: std
has no CPU clock, D-1040), so time a loaded host's runs with `/usr/bin/time` too.  Stages: `imports` (always 0.0),
`stage_project`, `stage_parse` (lexing and parsing every source file, whichever stage reached it: the entry file
in its own stage, the modules an import reaches during `stage_resolve`, whose time `driver.phase_end` moves to
`stage_parse`, D-2010), `stage_resolve` (name resolution only), `stage_sema`, `stage_lower`, `stage_linearity`,
`stage_borrow`, `stage_ranges`, `stage_callgraph`, then for a build `stage_codegen`, `stage_stack`, `stage_object`,
`stage_link`.  `counters` (`diagnostics.COUNTER_NAMES`, slots `BUILD_HITS` ... `PARSED_FILES`): the build cache's
`build_hits`, `build_misses`, `obj_hits` and `obj_misses` (D-2000) and `parsed_files`, the files lexed and parsed
(none on a `build` hit); a counter that is 0 is left out.  charmi0's other counters (the checkers' fixpoint visits,
D-288) have no `phases.count` call in charmc.  A self-check of charmc (D-1870, 2026-11-11):

```
cd charmc && CHARMI_PHASE_TIMES=/tmp/pt.jsonl charmc check src/main.charmi
```

**Stack** (D-3230).  `CHARMI_STACK_REPORT=1` prints the program entry's static stack bound (P0202) on stderr: every
note of its deepest path, none left out (each recursion's pieces: `max_depth` times the deepest path back into the
recursion, per `@recursive` function), then the 60 largest frames.  The wasm seed's bound is held under tests/unit/test_wasm.py's `STACK_BUDGET`.

**Memory** (D-1964).  `CHARMI_MEM_STATS=1` prints `charmc mem: STAGE live N MiB, peak N MiB` on stderr after each
stage (the process allocator's counters; the wasm seed prints them too).  A compile that goes past the checkers frees
the front end once `lower` has made the CIR (`driver.release_front_end`: the syntax trees, the tokens and the HIR's
bodies; not for check-only compiles, which the language server reads afterwards), then gives the CIR's instruction
list exact room for the checkers' additions (`Cir.make_check_room`); `--emit-llvm-raw` with `--stop-after=irbuild`
writes the IR as it is made (`llvmir.Module.write_spilling`).  Compiling charmc itself peaks at the end of `lower`
(about 1.75 GiB allocated).

The equivalence oracle of a performance change: every corpus file's `check` output and every buildable one's
`--emit-llvm` sha256, before and after (D-1870 lists the files), plus the bootstrap's stage 2 == stage 3.

**Profiling charmc** (D-1871).  charmc's functions carry neither frame pointers nor unwind tables (`nounwind`, no
`uwtable`), so `perf record -g` and `--call-graph dwarf` stop at the first charmc frame and show self time only.  For
call graphs build a profiling copy from charmc's own IR: `charmc build src/main.charmi -O0 --emit-llvm=c.ll ...`, add
`"frame-pointer"="all" uwtable` to the function attribute groups (`sed -E '/^attributes #[0-9]+ = \{ (noreturn
|noinline )*nounwind( "warn-stack-size"="0")? \}/ s/\{ /{ "frame-pointer"="all" uwtable /'`), compile it with the
pinned LLVM's `llc -O0 -filetype=obj --relocation-model=static` and link as `driver.link_in` does (`clang c.o -o
charmc-fp -pthread -Wl,-z,now -no-pie` plus the chain's `--link-arg` words without the prefix).  Then `perf record
-F 499 -g charmc-fp check ...` gives full stacks (a self-check: about 50,000 samples, 18 MB).  The copy runs the same
code as an -O0 build, slightly slower.  The chain's HEAD charmc is -O2 since D-1872: a plain `perf record` of it
still names functions (symbols are kept) but folds inlined callees into their callers; profile the frame-pointer
copy to see where -O0-level code spends its time, and compare against the -O2 binary for what users pay.

**Build cache** (charmc, phase 12a, D-2000; relocatable entries 12a2, D-2006; spec 8.7; the `ast` and `check` namespaces and the checked std of
charmi0's phase 7c, D-440..D-446, are 12b's: `git show charmi0-seed-1:charmi0/buildcache.py`, `checkcache.py`).
Below `$XDG_CACHE_HOME/charmi/` (default `~/.cache/charmi/`; `charmc/` before D-2023): `obj/` and `build/`, `compiler/` (the memoized
identity), `cheaders/` (the C header facts), `pkg/` (the package cache, never touched); `ast/`, `check/` and
`std-ast/` are counted and cleaned only.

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
* **Limit** (`limit`, `evict`, `maybe_evict`).  `CHARMI_CACHE_MAX` (default 1 GiB, `0` none; a value that is not a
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
* **Relocation** (phase 12a2, D-2006).  `buildstore.anchors_of` finds the anchors (`P` package root, `W` repository,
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
* **Counters.**  `CHARMI_PHASE_TIMES=FILE`: each compile's line (D-1870's stage times; `driver.flush_phases`) also
  counts `build_hits`, `build_misses`, `obj_hits` and `obj_misses` (`InputLog.counts`); a command whose compiles
  wrote no line through its own `Diagnostics` (`test`, `build --variants`) ends with a line of the sums
  (phases.write_counters).  tests/unit/
  test_incremental.py reads them; `test_buildcache.py` judges hits by the entries alone.

./ci.sh points `XDG_CACHE_HOME` at its own temporary directory (`UV_CACHE_DIR` keeps uv's cache; the VS Code stage
gets the caller's) and runs the corpus once more with `tests/run_tests.py --cache-twice` (each case three times: the
second from `build`, the third with `CHARMI_CACHE_ONLY=ast,check,obj`, so the front end runs and LLVM's output comes
from `obj`); every unit-test process gets a cache of its own
(tests/unit/__init__.py).

The driver imports `codegen` (and llvmlite) only in the build paths
(`do_stage("codegen")`, `Options.codegen_options`): `check`, the reject
path and the language server never load LLVM.  `CodegenError` lives in
diagnostics.py, the default main stack is `callgraph.DEFAULT_MAIN_STACK`,
and F0204's host check asks LLVM for its triple only off Linux.

