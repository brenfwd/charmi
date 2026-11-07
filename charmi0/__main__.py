"""Command-line interface: ``python -m charmi0 build|run|check|test|fmt``.

::

    python -m charmi0 build [FILE...] [-o OUT] [-O0|-O2|-Os] [-g|-g0] [--emit-llvm[=PATH]] [--emit-deps PATH] [--emit-obj PATH] [--link-arg FLAG]... [--target TRIPLE] [--cpu NAME] [--target-features +a,-b] [--main-stack SIZE] [--error-format=human|short] [--stdlib DIR] [-I DIR]...
    python -m charmi0 run [FILE...] [build flags] [-- program args]
    python -m charmi0 check [FILE...] [--dump-cir] [--emit-deps PATH] [--error-format=human|short] [--stdlib DIR] [-I DIR]...
    python -m charmi0 test [FILE...|DIR] [--filter TEXT]... [--exact] [--timeout SECS] [build flags]
    python -m charmi0 fmt [--check] [--error-format=human|short] [FILE|DIR|-]...
    python -m charmi0 fetch [--offline] [--verify] [--package-cache DIR]
    python -m charmi0 update [NAME...] [--offline] [--package-cache DIR]
    python -m charmi0 cache dir|stats|clean
    python -m charmi0 audit [FILE|DIR|std] [--format=human|json] [--target TRIPLE] [--deny-unsafe] [--require-safety] [--no-tests] [--include-std] [--stdlib DIR] [-I DIR]... [--link-arg FLAG]...
    python -m charmi0 bindgen HEADER [-o OUT.charmi] [--target TRIPLE] [--clang-arg ARG]... [--allow REGEX]... [--block REGEX]... [--link LIB] [--pub]

``fetch`` and ``update`` (phase 7a, decisions D-424; ``deps.py``) resolve the
dependencies of ``charmi.toml``, fill the package cache and write
``charmi.lock``; like ``fmt`` and ``bindgen`` they are dispatched before the
build flags are parsed.  Every other command reads the lock and the cache
only (``--package-cache DIR`` chooses the cache) and never touches the
network.

``cache`` (phase 7c, decisions D-440; ``buildcache.py``) prints the build
cache's directory, its size per namespace, or removes it (never the package
cache); like ``fmt`` it is dispatched before the build flags are parsed and
imports no LLVM.  Every other command uses the cache unless ``--no-cache`` (or
``CHARMI0_NO_CACHE=1``) is given: it only ever makes a compile faster, never
changes what it reports (spec 8.7).

``audit`` (phase 7b, decisions D-430..; ``audit.py``) lists every ``unsafe``
block and ``unsafe fn`` (macro-made ones attributed to the macro's
definition) and the FFI surface of a program, a package or the standard
library, as text or JSON, and checks the ``[audit]`` policy; like ``fmt`` it
runs the front end only, imports no LLVM and is dispatched before the build
flags are parsed.

``bindgen`` (phase 6b, decisions D-340; ``bindgen/``) generates Charmi
bindings from a C header through libclang; like ``fmt`` it is dispatched
before the build flags are parsed and imports no LLVM.

``fmt`` (phase 5.2, decisions D-309; ``fmt/cli.py``) formats Charmi source
in the one canonical style (docs/style.md).  It is dispatched before the
build flags are parsed, and this module imports ``driver`` and ``cir`` (and
so llvmlite) only inside the commands that compile, so ``fmt`` starts fast.

``test`` (phase 5a, decisions D-216; ``testrun.py``) builds the `test`
blocks of FILE (or of the package around the current directory, or of a
DIR holding ``charmi.toml``, or of the standard library's directory) into
one executable in a temporary directory and runs each selected test in its
own process; it prints one ``test <module>: "<name>" ... ok|FAILED`` line
per test, then each failure's description and captured output, then
``test result: ...``.

FILE is the entry module of a program; its imports are absolute module
paths found on the search path (spec 7.6; decisions D-100): the source
roots of the package enclosing FILE (the ``charmi.toml`` above it,
``[source] roots``, default ``src``; without one, FILE's directory), its
``[source] path`` entries, the ``-I DIR`` / ``--path DIR`` roots, then the
standard library (``--stdlib``, default ``<repo>/std``) for ``std.*``.
Without FILE, the package in the current directory (the nearest
``charmi.toml`` above it) is built from its entry module: ``main``
(``src/main.charmi``) or ``[package] main = "app.cli"``.

Exit status: 0 success; 1 compile errors (diagnostics on stderr); 2 usage or
internal errors (``I001``).  ``run`` exits with the program's exit status.
Defaults (decisions D-031): ``build`` writes ``./<stem>``; ``--emit-llvm``
without a path writes the output path with its extension replaced by ``.ll``
(``run``: ``./<stem>.ll``).  ``-g`` emits DWARF debug information, at any
optimization level; it is off unless given (``-g0`` turns it off again;
decisions D-098).  ``--main-stack SIZE`` (``8M``, ``512K``, bytes) is the
main thread's stack bound of the P007 check and of the ``@recursive``
stack-pointer test, overriding ``[package] main-stack`` (default 8 MiB;
decisions D-131).  ``--emit-deps PATH`` (``build`` and ``check``, one FILE)
writes a Make-style dependency file ``TARGET: DEP...`` once the compile
succeeded: the target is the executable (``check``: the entry FILE), the
dependencies every module file read, the ``charmi.toml`` and every file
``@embed_file`` embedded (phase 4d, decisions D-166).  ``--variants
"FLAGS;FLAGS..." -o DIR`` (``build``, ``test``; one FILE or the package)
runs the front end once and the back end once per flag set K, writing
``DIR/K.stdout``, ``DIR/K.stderr``, ``DIR/K.status`` (and for ``build``
the executable ``DIR/K/<stem>``): what the command with only those flags
prints and exits with (``driver.compile_front`` / ``compile_variant``;
tests/run_tests.py and examples/check.py build their variants so).  Several FILEs (e.g. ``run tests/run/*.charmi``,
spec 10) are handled one after another, each under a ``==> FILE <==`` header
on stdout; the exit status is that of the first file that failed (D-046).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import traceback

from . import buildcache
from . import phases
from .diagnostics import Diagnostics

USAGE = """\
usage: python -m charmi0 <command> FILE [options]

commands:
  build [FILE...] [-o OUT] [-O0|-O2|-Os] [-g|-g0] [--emit-llvm[=PATH]] [--emit-deps PATH]
             [--emit-obj PATH] [--link-arg FLAG]... [--target TRIPLE] [--cpu NAME] [--target-features +a,-b] [--main-stack SIZE]
             [--leak-check[=all]] [--static|--no-static] [--pie|--no-pie] [--c-malloc=scudo|charmi] [--llvm-libc DIR] [--openssl DIR] [--error-format=human|short] [--dump-cir]
             [--stdlib DIR] [-I DIR]... [--package-cache DIR] [--no-cache]
      compile FILE (and the modules it imports) to a native executable
      (--cpu NAME: `generic` (default), `native` or a CPU such as
      `x86-64-v3`; --target-features +a,-b adds or removes CPU features;
      both are what std.target and std.arch see, spec 3.6)
      (default: ./<stem>); -g adds DWARF debug information (off by default
      at every optimization level; -g0 turns it off); --main-stack SIZE
      (e.g. 8M, 512K, 65536) is the main thread's stack the stack bound
      (P007) is checked against (default: charmi.toml's [package]
      main-stack, else 8M); --leak-check (also `[build] leak_check = true`
      in charmi.toml) makes the process allocator std's correctness
      allocator (the Gpa: exact leak counts, double frees counted, freed
      blocks poisoned; the platform's malloc otherwise) and a `main(env:
      Env)` program check, once `main` returned `Ok`, that it has no live
      allocation (else `error: N allocations (B bytes) still live at
      exit`, status 1);
      --leak-check=all (also `[build] leak_check = "all"`) also checks the C
      allocator of --c-malloc=charmi (`error: N C allocations ...`)
  run [FILE...] [build options] [-- program args]
      build to a temporary directory and run it; exits with its status
  check [FILE...] [--dump-cir] [--emit-deps PATH] [--error-format=human|short] [--stdlib DIR] [-I DIR]...
      front end and CIR checks only (no code generation)
  check [FILE...] --emit-tokens|--emit-ast|--dump-modules|--dump-hir   (also `test [FILE|DIR] --dump-modules`)
      print FILE's tokens (lex only), its syntax tree (parse only), the
      module graph (through resolve) or its HIR (through sema) on stdout,
      in the formats of docs/internals.md "charmc and the differential
      harness"; several FILEs each under a `== FILE` line

  --no-cache (build, run, check, test): neither read nor write the build cache
  ($XDG_CACHE_HOME/charmi0; also CHARMI0_NO_CACHE=1).  The cache holds parsed
  files, objects and whole compiles, each valid only while every file the
  compile read is unchanged; it never changes what a compile reports or
  builds (spec 8.7).  CHARMI0_CACHE_MAX=SIZE (default 1G, 0 for none) limits it.

  cache dir|stats|clean
      print the cache directory; list its entries and bytes per namespace;
      remove it (the package cache of `fetch` stays)

  --emit-deps PATH (build, check): once the compile succeeded, write a
  Make-style dependency file `TARGET: DEP...` to PATH -- the target is the
  executable (check: FILE), the dependencies every module file, the
  charmi.toml and every file @embed_file embedded

  without FILE: the package around the current directory (the nearest
  charmi.toml above it) is built from its entry module `main`
  (src/main.charmi) or `[package] main = "app.cli"` (default output:
  ./<package name>)

  -I DIR, --path DIR: an extra source root, searched after the package's
  own roots and its charmi.toml `[source] path` entries (repeatable)
  --stdlib DIR: the standard library, the source root of `std.*` (default:
  the std directory of this repository)

  several FILEs are processed in order (each under a `==> FILE <==` header);
  -o, --emit-llvm=PATH, --emit-deps and --emit-obj need a single FILE

  --static / --no-static (build, run, test; also `[build] static = true` in
  charmi.toml; the flag wins): a static executable linked against
  LLVM-libc (full-build mode), the only static libc -- never glibc, no musl
  target.  The target becomes `<arch>-unknown-linux-llvm` (so does
  `--target x86_64-unknown-linux-llvm`, which implies --static); x86-64 and
  AArch64 Linux only.  --llvm-libc DIR (also `[build] llvm-libc = "DIR"`,
  else $CHARMI0_LLVM_LIBC, else the cache `tools/llvm_libc_build.py` fills):
  the LLVM-libc install.  --openssl DIR (also `[build] openssl = "DIR"`,
  else $CHARMI0_OPENSSL, else the cache `tools/openssl_build.py` fills):
  the OpenSSL install `std.crypto` links (libcrypto.a built against that
  LLVM-libc).  A function static builds lack is error D012 at
  compile time (spec 8.3; docs/std.md "Static builds")
  --pie / --no-pie (build, run, test; also `[build] pie = false` in
  charmi.toml; the flag wins; default --pie): a static build is a static-PIE
  (position-independent, loaded at a random address: ASLR); --no-pie links
  a non-PIE static executable at a fixed address.  A dynamic Linux build is
  PIE either way unless --no-pie; macOS executables are always PIE (--no-pie
  is a usage error there)
  --c-malloc=scudo|charmi (build, run, test; also --c-malloc V and `[build]
  c-malloc = "charmi"` in charmi.toml; the flag wins; default scudo): the
  allocator behind C's malloc/free/... in a static build -- LLVM-libc's own
  internals and every C library linked (libcrypto, @link, --link-arg).
  scudo: LLVM-libc's Scudo; charmi: Charmi's allocator (std.heap.cmalloc),
  counted by `env.c_alloc_stats()`.  Charmi code's own allocations are the
  same either way.  charmi needs --static (error D014); in a dynamic build
  scudo means the platform's malloc
  --link-arg FLAG (build, run, test; repeatable; also --link-arg=FLAG):
  passed to the C compiler that links, after the program's objects and
  before the @link libraries (after charmi.toml's [build] link_args)
  --emit-obj PATH (build): write the program's object file to PATH; alone
  (without -o) no executable is linked, and a program without `main` is a
  library for C (its @export functions, no start-up)

  build [FILE] --variants "FLAGS;FLAGS..." -o DIR   (also `test [FILE|DIR] --variants ... -o DIR`)
      one front end, then a back end per flag set K (each of -O0|-O2|-Os
      and -g|-g0; an empty set is the default build): DIR/K/<stem> (build)
      and DIR/K.stdout, DIR/K.stderr, DIR/K.status -- exactly what the
      command with only set K's flags prints and exits with

  test [FILE...|DIR] [--filter TEXT]... [--exact] [--timeout SECS] [--no-run] [-O0|-O2|-Os] [-g|-g0]
             [--emit-llvm[=PATH]] [--link-arg FLAG]... [--target TRIPLE] [--cpu NAME] [--target-features +a,-b] [--main-stack SIZE] [--error-format=human|short]
             [--stdlib DIR] [-I DIR]...
      build the `test` blocks into one executable (in a temporary directory)
      and run each test in its own process: FILE tests that module; no
      argument, or a DIR with charmi.toml, tests the package (its source
      roots and its tests/ directory); the standard library's directory
      tests every std module.  --filter TEXT (repeatable) runs the tests
      whose `module: name` contains TEXT; --exact wants it equal to the
      name or to `module: name`.  --no-run builds and links the test
      executable and runs nothing (needed with a --target this machine
      cannot run, e.g. `test std --target aarch64-apple-darwin --no-run`).  --timeout SECS (default 60, 0 for none)
      kills a test still running after SECS seconds and reports it FAILED.
      Exit status 0 when every selected test passed, 1 for a failure or
      compile errors

  fmt [--check] [--error-format=human|short] [FILE|DIR|-]...
      format FILE in place, every .charmi file below DIR, stdin (-) to
      stdout, or (without a path) the package around the current
      directory, in the one canonical style (docs/style.md); --check writes
      nothing, prints a diff per file that would change and exits 1 if any
      would; `// fmt: ignore-file` as a file's first or last line skips it

  fetch [--offline] [--verify] [--package-cache DIR] [--error-format=human|short]
      resolve the `[dependencies]` of the package around the current
      directory (path and git), keeping the locked commits of unchanged
      entries, fill the package cache (default $XDG_CACHE_HOME/charmi0/pkg)
      and write charmi.lock; --offline uses only mirrors already cached;
      --verify rehashes the cached packages

  update [NAME...] [--offline] [--package-cache DIR] [--error-format=human|short]
      like fetch, but first re-resolve the `tag` / `branch` entries of
      NAME... (all of them without a NAME) to their current commits

  audit [FILE|DIR|std] [--format=human|json] [--target TRIPLE] [--deny-unsafe] [--require-safety]
        [--no-tests] [--include-std] [--stdlib DIR] [-I DIR]... [--link-arg FLAG]... [--package-cache DIR]
      list every `unsafe` block and `unsafe fn` (macro-made ones at the macro call, attributed to the
      macro's definition) and the FFI surface (extern fns, @link, @export, linker arguments, std
      @send/@sync overrides) of FILE's program, of the package around the current directory (or in DIR),
      or of the standard library (`std`), by package; front end only.  --format=json writes one JSON
      document; --deny-unsafe makes an `unsafe` outside `[audit] allow_unsafe` of charmi.toml (default
      ["std"]) the error D010, --require-safety one without a `// SAFETY:` comment D011 (default for
      `std`); `charmi0 audit --help` has the rest

  bindgen HEADER [-o OUT.charmi] [--target TRIPLE] [--clang-arg ARG]... [--allow REGEX]...
             [--block REGEX]... [--link LIB] [--pub] [--error-format=human|short]
      generate Charmi bindings (`extern "c"` functions, `@repr(c)` types,
      constants) from a C header through libclang (`charmi0 bindgen --help`)

exit status: 0 success, 1 compile errors, 2 usage or internal errors
"""

COMMANDS = ("build", "run", "check", "test", "fmt", "bindgen", "fetch", "update", "audit", "cache")


# `charmi0 test`'s default per-test time limit in seconds (D-216).
DEFAULT_TEST_TIMEOUT = 60


class UsageError(Exception):
    pass


class CliArgs:
    def __init__(self) -> None:
        self.command = ""
        self.file: str | None = None  # the file being processed
        self.files: list[str] = []
        self.output: str | None = None
        self.opt_level: object = 0
        self.debug = False  # -g (decisions D-098)
        self.emit_llvm = False
        self.emit_llvm_path: str | None = None
        # Hidden (phase 8v, D-982): `generate()`'s raw text, and stopping after a codegen phase.
        self.emit_llvm_raw_path: str | None = None
        self.stop_after: str | None = None
        self.emit_deps_path: str | None = None  # --emit-deps PATH (phase 4d, decisions D-166)
        self.target: str | None = None
        # --cpu NAME / --target-features +a,-b (phase 5.3, spec 3.6, 8.3).
        self.cpu: str | None = None
        self.target_features: str | None = None
        self.target_info: object = None  # targets.TargetInfo, resolved once the flags are read
        self.error_format = "human"
        self.dump_cir = False
        self.dump_cir_lowered = False  # `--dump-cir=lowered` (phase 8m, D-802)
        # Phase 8b (D-482): "tokens" (`--emit-tokens`), "ast" (`--emit-ast`)
        # or "modules" (`--dump-modules`); "" for none.
        self.dump = ""
        self.stdlib: str | None = None  # --stdlib DIR (None: resolve.default_stdlib)
        self.search_paths: list[str] = []  # -I DIR / --path DIR (decisions D-100)
        self.manifest: object = None  # project.Manifest of the package built without FILE
        self.package_name = ""  # its `[package] name`, for the default output name
        # `--package-cache DIR` (phase 7a, D-424): None takes
        # `$XDG_CACHE_HOME/charmi0/pkg`.
        self.package_cache: str | None = None
        # Diagnostics of reading that charmi.toml (notes about ignored keys),
        # printed with the compile's own.
        self.pre_diagnostics: list = []
        self.program_args: list[str] = []
        self.main_stack: int | None = None  # --main-stack SIZE (decisions D-131)
        # --leak-check (phase 5f, D-255): None takes `[build] leak_check`.
        # `--leak-check=all` (phase 7g, D-512) is "all".
        self.leak_check: bool | str | None = None
        # --c-malloc=scudo|charmi (phase 7g, D-507): None takes `[build] c-malloc`.
        self.c_malloc: str | None = None
        # --static / --no-static (phase 7d, D-447): None takes `[build] static`;
        # --llvm-libc DIR: the LLVM-libc install of a static build.
        self.static: bool | None = None
        # --pie / --no-pie (phase 7f, D-503): None takes `[build] pie` (on).
        self.pie: bool | None = None
        self.llvm_libc: str | None = None
        # --openssl DIR: the OpenSSL install `std.crypto` links statically.
        self.openssl: str | None = None
        self.help = False
        # `test` (phase 5a, decisions D-216): `--filter TEXT` (repeatable)
        # and `--exact`.
        self.filters: list[str] = []
        self.exact = False
        # `--no-run` (phase 6h, decisions D-387): build the test executable
        # (for any `--target`), run nothing.
        self.no_run = False
        # `--timeout SECS` (review 5a, decisions D-216): a test still running
        # after it is killed and FAILED; 0 means no limit.
        self.timeout = DEFAULT_TEST_TIMEOUT
        # `--variants "FLAGS;FLAGS..."` (build, test): one front end, one back
        # end per flag set (`VariantFlags`), results below the `-o DIR`.
        self.variants: list[VariantFlags] | None = None
        # Phase 6a (D-337, D-338): `--link-arg FLAG` (repeatable) and
        # `--emit-obj PATH` (build: the object, not linked).
        self.link_args: list[str] = []
        self.emit_obj: str | None = None
        # `--no-cache` (phase 7c, D-440): the build cache is neither read nor written.
        self.no_cache = False


class VariantFlags:
    """One flag set of `--variants`: its text (e.g. ``-O2 -g``) and the
    `opt_level` and `debug` it gives."""

    def __init__(self, text: str, opt_level: object, debug: bool, link_args: list[str] | None = None):
        self.text = text
        self.opt_level = opt_level
        self.debug = debug
        self.link_args: list[str] = list(link_args or [])  # `--link-arg=FLAG` words (phase 6a, D-338)


def parse_variants(text: str) -> list[VariantFlags]:
    """``--variants "-O0;-O2;-Os -g"``: semicolon-separated flag sets, each
    of ``-O0|-O2|-Os`` (at most one) and ``-g|-g0``; an empty set is the
    default build (``-O0``, no DWARF)."""
    out: list[VariantFlags] = []
    for part in text.split(";"):
        words = part.split()
        opt: object = 0
        debug = False
        seen_opt = False
        link_args: list[str] = []
        for w in words:
            if w.startswith("--link-arg=") and len(w) > len("--link-arg="):
                link_args.append(w[len("--link-arg="):])  # e.g. a C helper built at this level (D-338)
            elif w == "-O0" or w == "-O2" or w == "-Os":
                if seen_opt:
                    raise UsageError(f"more than one optimization level in the `--variants` set `{part.strip()}`")
                seen_opt = True
                opt = 0 if w == "-O0" else (2 if w == "-O2" else "s")
            elif w == "-g":
                debug = True
            elif w == "-g0":
                debug = False
            else:
                raise UsageError(f"`{w}` is not valid in `--variants` (only -O0, -O2, -Os, -g, -g0 and "
                                 "--link-arg=FLAG)")
        out.append(VariantFlags(" ".join(words), opt, debug, link_args))
    return out


def take_value(argv: list[str], i: int, flag: str) -> str:
    if i + 1 >= len(argv):
        raise UsageError(f"`{flag}` needs a value")
    return argv[i + 1]


def parse_args(argv: list[str]) -> CliArgs:
    args = CliArgs()
    if not argv:
        raise UsageError("missing command")
    first = argv[0]
    if first == "-h" or first == "--help" or first == "help":
        args.help = True
        return args
    if first not in COMMANDS:
        raise UsageError(f"unknown command `{first}`")
    args.command = first
    seen_opt = False
    i = 1
    while i < len(argv):
        a = argv[i]
        if a == "--":
            if args.command != "run":
                raise UsageError("`--` (program arguments) is only valid with `run`")
            args.program_args = argv[i + 1:]
            break
        if a == "-h" or a == "--help":
            args.help = True
        elif a == "-o":
            args.output = take_value(argv, i, a)
            i += 1
        elif a.startswith("-o") and len(a) > 2:
            args.output = a[2:]
        elif a == "-O0" or a == "-O2" or a == "-Os":
            if seen_opt:
                raise UsageError("more than one optimization level given")
            seen_opt = True
            if a == "-O0":
                args.opt_level = 0
            elif a == "-O2":
                args.opt_level = 2
            else:
                args.opt_level = "s"
        elif a == "-g":
            args.debug = True
        elif a == "-g0":
            args.debug = False
        elif a == "--emit-llvm":
            args.emit_llvm = True
        elif a.startswith("--emit-llvm="):
            args.emit_llvm = True
            args.emit_llvm_path = a[len("--emit-llvm="):]
            if not args.emit_llvm_path:
                raise UsageError("`--emit-llvm=` needs a path")
        elif a.startswith("--emit-llvm-raw="):
            args.emit_llvm_raw_path = a[len("--emit-llvm-raw="):]
            if not args.emit_llvm_raw_path:
                raise UsageError("`--emit-llvm-raw=` needs a path")
        elif a.startswith("--stop-after="):
            args.stop_after = a[len("--stop-after="):]
            if args.stop_after not in ("irbuild", "verify"):
                raise UsageError("`--stop-after=` takes `irbuild` or `verify`")
        elif a == "--emit-deps":
            args.emit_deps_path = take_value(argv, i, a)
            i += 1
        elif a.startswith("--emit-deps="):
            args.emit_deps_path = a[len("--emit-deps="):]
        elif a == "--target":
            # Surrounding whitespace is stripped once, here (6h review).
            args.target = take_value(argv, i, a).strip()
            i += 1
        elif a.startswith("--target="):
            args.target = a[len("--target="):].strip()
        elif a == "--cpu":
            args.cpu = take_value(argv, i, a)
            i += 1
        elif a.startswith("--cpu="):
            args.cpu = a[len("--cpu="):]
        elif a == "--target-features":
            args.target_features = take_value(argv, i, a)
            i += 1
        elif a.startswith("--target-features="):
            args.target_features = a[len("--target-features="):]
        elif a == "--error-format":
            args.error_format = take_value(argv, i, a)
            i += 1
        elif a.startswith("--error-format="):
            args.error_format = a[len("--error-format="):]
        elif (args.command == "build" or args.command == "test") and (a == "--variants"
                                                                        or a.startswith("--variants=")):
            if a == "--variants":
                text = take_value(argv, i, a)
                i += 1
            else:
                text = a[len("--variants="):]
            args.variants = parse_variants(text)
        elif a == "--link-arg" or (a.startswith("--link-arg=") and len(a) > len("--link-arg=")):
            if a == "--link-arg":
                args.link_args.append(take_value(argv, i, a))
                i += 1
            else:
                args.link_args.append(a[len("--link-arg="):])
        elif args.command == "build" and (a == "--emit-obj" or a.startswith("--emit-obj=")):
            if a == "--emit-obj":
                args.emit_obj = take_value(argv, i, a)
                i += 1
            else:
                args.emit_obj = a[len("--emit-obj="):]
            if args.emit_obj == "":
                raise UsageError("`--emit-obj` needs a path")
        elif a == "--no-cache":
            args.no_cache = True
        elif a == "--dump-cir":
            args.dump_cir = True
        elif a == "--dump-cir=lowered":
            args.dump_cir_lowered = True
        elif a == "--emit-tokens" or a == "--emit-ast" or a == "--dump-modules" or a == "--dump-hir":
            kind = DUMP_FLAGS[a]
            if args.dump != "" and args.dump != kind:
                raise UsageError("only one of `--emit-tokens`, `--emit-ast`, `--dump-modules` and `--dump-hir` can be given")
            args.dump = kind
        elif a == "--main-stack" or a.startswith("--main-stack="):
            if a == "--main-stack":
                text = take_value(argv, i, a)
                i += 1
            else:
                text = a[len("--main-stack="):]
            args.main_stack = parse_main_stack(text)
        elif a == "--leak-check":
            args.leak_check = True
        elif a.startswith("--leak-check="):
            v = a[len("--leak-check="):]
            if v != "all":
                raise UsageError(f"invalid `--leak-check={v}` (expected `--leak-check` or `--leak-check=all`)")
            args.leak_check = "all"
        elif a == "--c-malloc" or a.startswith("--c-malloc="):
            if a == "--c-malloc":
                v = take_value(argv, i, a)
                i += 1
            else:
                v = a[len("--c-malloc="):]
            if v != "scudo" and v != "charmi":
                raise UsageError(f"invalid `--c-malloc` value `{v}` (expected `scudo` or `charmi`)")
            args.c_malloc = v
        elif a == "--static":
            args.static = True
        elif a == "--no-static":
            args.static = False
        elif a == "--pie":
            args.pie = True
        elif a == "--no-pie":
            args.pie = False
        elif a == "--llvm-libc" or a.startswith("--llvm-libc="):
            if a == "--llvm-libc":
                args.llvm_libc = take_value(argv, i, a)
                i += 1
            else:
                args.llvm_libc = a[len("--llvm-libc="):]
            if args.llvm_libc == "":
                raise UsageError("`--llvm-libc` needs a directory")
        elif a == "--openssl" or a.startswith("--openssl="):
            if a == "--openssl":
                args.openssl = take_value(argv, i, a)
                i += 1
            else:
                args.openssl = a[len("--openssl="):]
            if args.openssl == "":
                raise UsageError("`--openssl` needs a directory")
        elif a == "--package-cache":
            args.package_cache = take_value(argv, i, a)
            i += 1
        elif a.startswith("--package-cache="):
            args.package_cache = a[len("--package-cache="):]
        elif a == "--stdlib":
            args.stdlib = take_value(argv, i, a)
            i += 1
        elif a.startswith("--stdlib="):
            args.stdlib = a[len("--stdlib="):]
        elif a == "-I" or a == "--path":
            args.search_paths.append(take_value(argv, i, a))
            i += 1
        elif a.startswith("-I") and len(a) > 2:
            args.search_paths.append(a[2:])
        elif a.startswith("--path="):
            args.search_paths.append(a[len("--path="):])
        elif args.command == "test" and a == "--filter":
            args.filters.append(take_value(argv, i, a))
            i += 1
        elif args.command == "test" and a.startswith("--filter="):
            args.filters.append(a[len("--filter="):])
        elif args.command == "test" and a == "--exact":
            args.exact = True
        elif args.command == "test" and a == "--no-run":
            args.no_run = True
        elif args.command == "test" and a == "--timeout":
            args.timeout = parse_timeout(take_value(argv, i, a))
            i += 1
        elif args.command == "test" and a.startswith("--timeout="):
            args.timeout = parse_timeout(a[len("--timeout="):])
        elif a.startswith("-") and a != "-":
            raise UsageError(f"unknown option `{a}`")
        else:
            args.files.append(a)
        i += 1
    if args.help:
        return args
    if args.error_format != "human" and args.error_format != "short":
        raise UsageError(f"invalid --error-format `{args.error_format}` (expected human or short)")
    if args.target is not None and not args.target:
        raise UsageError("`--target` needs a triple")
    if args.cpu is not None and not args.cpu:
        raise UsageError("`--cpu` needs a CPU name (`generic`, `native`, `x86-64-v3`, ...)")
    resolve_target_args(args)
    if args.static is False and args.target is not None and targets_static(args.target):
        raise UsageError(f"`--no-static` contradicts `--target {args.target}`: the `-llvm` environment is the "
                         "static one")
    if args.pie is False and args.target is not None and targets_macos(args.target):
        raise UsageError(f"`--no-pie` contradicts `--target {args.target}`: macOS executables are always "
                         "position-independent")
    if args.stdlib is not None and not args.stdlib:
        raise UsageError("`--stdlib` needs a directory")
    if args.package_cache is not None and not args.package_cache:
        raise UsageError("`--package-cache` needs a directory")
    for d in args.search_paths:
        if not d:
            raise UsageError("`-I` / `--path` needs a directory")
    if args.emit_deps_path is not None:
        if not args.emit_deps_path:
            raise UsageError("`--emit-deps` needs a path")
        if args.command == "run":
            raise UsageError("`--emit-deps` is not valid with `run` (use `build` or `check`)")
    if args.dump != "":
        check_dump_args(args)
    if args.variants is not None:
        check_variants_args(args)
    if args.command == "test":
        check_test_args(args)
    elif len(args.files) > 1:
        for f in args.files:
            if not f.endswith(".charmi"):
                if args.command == "run":
                    raise UsageError(f"unexpected argument `{f}` (put program arguments after `--`)")
                raise UsageError(f"unexpected argument `{f}` (several FILEs must all end in `.charmi`)")
        if args.output is not None:
            raise UsageError("`-o` needs a single FILE")
        if args.emit_llvm_path is not None:
            raise UsageError("`--emit-llvm=PATH` needs a single FILE")
        if args.emit_deps_path is not None:
            raise UsageError("`--emit-deps` needs a single FILE")
        if args.emit_obj is not None:
            raise UsageError("`--emit-obj` needs a single FILE")
    if len(args.files) > 0:
        args.file = args.files[0]
    if args.command == "check":
        if args.output is not None:
            raise UsageError("`-o` is not valid with `check`")
        if args.emit_llvm:
            raise UsageError("`--emit-llvm` is not valid with `check`")
        if args.debug:
            raise UsageError("`-g` is not valid with `check`")
    return args


def targets_macos(triple: str) -> bool:
    from . import targets
    return targets.os_of_triple(triple) == "macos"


# The dump flags of `check` (phase 8b, decisions D-482) and `Options.dump`'s
# value for each.
DUMP_FLAGS = {"--emit-tokens": "tokens", "--emit-ast": "ast", "--dump-modules": "modules", "--dump-hir": "hir"}


def dump_flag(kind: str) -> str:
    for flag in DUMP_FLAGS:
        if DUMP_FLAGS[flag] == kind:
            return flag
    return ""


def check_dump_args(args: CliArgs) -> None:
    """`--emit-tokens` / `--emit-ast` / `--dump-modules` (phase 8b, D-482):
    `check` only (`test` also takes `--dump-modules`), not with
    `--dump-cir`."""
    flag = dump_flag(args.dump)
    if args.command == "test" and args.dump == "modules":
        if args.variants is not None:
            raise UsageError("`--variants` cannot be combined with `--dump-modules`")
        return
    if args.command != "check":
        raise UsageError(f"`{flag}` is not valid with `{args.command}` (use `check {flag}`)")
    if args.dump_cir:
        raise UsageError(f"`{flag}` cannot be combined with `--dump-cir`")


def targets_static(triple: str) -> bool:
    from . import targets
    return targets.is_static_triple(triple)


def check_variants_args(args: CliArgs) -> None:
    """``--variants`` (build, test): ``-o DIR`` names the results directory,
    one FILE (or the package without FILE); the flags each set gives are
    not given outside it."""
    if args.output is None:
        raise UsageError("`--variants` needs `-o DIR` (the directory of the results)")
    if len(args.files) > 1:
        raise UsageError("`--variants` needs a single FILE")
    if args.emit_llvm or args.emit_deps_path is not None or args.dump_cir:
        raise UsageError("`--variants` cannot be combined with `--emit-llvm`, `--emit-deps` or `--dump-cir`")
    if args.opt_level != 0 or args.debug:
        raise UsageError("give -O / -g inside the `--variants` sets, not next to them")


def resolve_target_args(args: CliArgs) -> None:
    """The build target of ``--target`` / ``--cpu`` / ``--target-features``,
    resolved once (phase 5.3, decisions D-324); a bad name is a usage
    error."""
    from . import targets
    if args.cpu is None and args.target_features is None and args.target is None:
        return  # the default target, resolved by the driver
    try:
        args.target_info = targets.resolve_target(args.target, args.cpu, args.target_features)
    except targets.TargetError as exc:
        raise UsageError(str(exc))


def check_test_args(args: CliArgs) -> None:
    """The flags `test` takes (phase 5a, decisions D-216): the build flags
    but `-o` (the executable lives in a temporary directory), `--dump-cir`,
    `--emit-deps` and `--target` (it runs here)."""
    if args.output is not None and args.variants is None:
        raise UsageError("`-o` is not valid with `test`: the test executable lives in a temporary directory")
    if args.dump_cir:
        raise UsageError("`--dump-cir` is not valid with `test` (use `check --dump-cir`)")
    if args.emit_deps_path is not None:
        raise UsageError("`--emit-deps` is not valid with `test` (use `build` or `check`)")
    if args.target is not None and not args.no_run and not target_runs_here(args.target):
        raise UsageError(f"`--target {args.target}` needs `--no-run` with `test`: its tests cannot run on this "
                         "machine (decisions D-387)")
    if args.no_run and args.variants is not None:
        raise UsageError("`--no-run` cannot be combined with `--variants`")
    if args.exact and len(args.filters) == 0:
        raise UsageError("`--exact` needs a `--filter TEXT`")
    if len(args.files) > 1:
        for f in args.files:
            if not f.endswith(".charmi"):
                raise UsageError(f"unexpected argument `{f}` (several FILEs must all end in `.charmi`; a DIR is "
                                 "tested alone)")
        if args.emit_llvm_path is not None:
            raise UsageError("`--emit-llvm=PATH` needs a single FILE")


def target_runs_here(triple: str) -> bool:
    """``--target`` names the build host's OS (any supported architecture:
    an aarch64 executable runs on an x86-64 Linux host through qemu-user's
    binfmt_misc entry), so `test` may run what it builds (D-387)."""
    from . import targets
    t = targets.parse_triple(triple)
    h = targets.parse_triple(targets.host_triple_guess())
    return t.arch != "" and t.os == h.os


def parse_timeout(text: str) -> int:
    """``--timeout SECS``: a whole number of seconds, 0 for no limit."""
    if len(text) == 0 or len(text) > 9 or not text.isdigit() or not text.isascii():
        raise UsageError(f"invalid --timeout `{text}` (expected a whole number of seconds, 0 for no limit)")
    return int(text)


def parse_main_stack(text: str) -> int:
    from . import project
    size = project.parse_size(text)
    if size <= 0 or size > project.MAX_STACK_SIZE:
        raise UsageError(f"invalid `--main-stack` size `{text}` (expected bytes, optionally with the suffix K, "
                         "M or G, e.g. `8M`)")
    return size


def file_stem(path: str) -> str:
    base = os.path.basename(path)
    stem = os.path.splitext(base)[0]
    if not stem:
        return "a.out"
    return stem


def exit_status(diags: Diagnostics) -> int:
    for d in diags.items:
        if d.code == "I001":
            return 2
    if diags.has_errors:
        return 1
    return 0


def print_diagnostics(diags: Diagnostics, fmt: str) -> None:
    if diags.items:
        sys.stdout.flush()
        sys.stderr.write(diags.render(fmt))
        sys.stderr.flush()


def compile_with(args: CliArgs, output: str | None, emit_llvm_path: str | None,
                 check_only: bool) -> tuple[driver.Result, Diagnostics]:
    from . import driver  # lazily: `fmt` imports neither llvmlite nor codegen (decisions D-309)
    opts = driver.Options(
        opt_level=args.opt_level,
        target_triple=args.target,
        emit_llvm_path=emit_llvm_path,
        output=output,
        check_only=check_only,
        stdlib=args.stdlib,
        debug=args.debug,
        search_paths=args.search_paths,
        manifest=args.manifest,
        main_stack=args.main_stack,
        emit_deps_path=args.emit_deps_path,
    )
    opts.package_cache = args.package_cache
    opts.target_info = args.target_info
    opts.leak_check = args.leak_check
    opts.static = args.static
    opts.c_malloc = args.c_malloc
    opts.pie = args.pie
    opts.llvm_libc = args.llvm_libc
    opts.openssl = args.openssl
    opts.link_args = list(args.link_args)
    opts.emit_obj_path = args.emit_obj
    opts.use_cache = not args.dump_cir and not args.dump_cir_lowered and args.dump == ""  # --dump-cir needs the CIR itself
    opts.dump_cir_lowered = args.dump_cir_lowered
    opts.emit_llvm_raw_path = args.emit_llvm_raw_path
    opts.stop_after = args.stop_after
    if args.emit_llvm_raw_path is not None or args.stop_after is not None:
        opts.use_cache = False  # both need codegen itself to run
    opts.dump = args.dump
    if args.command == "check":
        # `check` checks the tests of the entry FILE, or of the package's
        # modules without FILE; `build` / `run` ignore them (phase 5a, D-211).
        opts.tests = True
        if args.manifest is not None:
            opts.test_scope = "package"
    diags = Diagnostics()
    for d in args.pre_diagnostics:
        diags.items.append(d)
    assert args.file is not None
    res = driver.compile_file(args.file, opts, diags)
    if res.dump != "":
        sys.stdout.write(res.dump)
        sys.stdout.flush()
    if args.dump_cir and res.program is not None:
        from . import cir
        sys.stdout.write(cir.format_program(res.program))
        sys.stdout.flush()
    print_diagnostics(diags, args.error_format)
    return res, diags


def cmd_check(args: CliArgs) -> int:
    res, diags = compile_with(args, None, None, True)
    status = exit_status(diags)
    if status == 0 and not res.ok:
        return 2
    return status


def output_stem(args: CliArgs) -> str:
    """The default executable name: the package's name when built without
    FILE (D-107), else FILE's stem."""
    if args.package_name != "" and "/" not in args.package_name and os.sep not in args.package_name:
        return args.package_name
    assert args.file is not None
    return file_stem(args.file)


def cmd_build(args: CliArgs) -> int:
    output = args.output
    if args.emit_obj is not None and output is None:
        # `--emit-obj PATH` alone: the object, no executable (phase 6a, D-338).
        emit0 = None
        if args.emit_llvm:
            emit0 = args.emit_llvm_path
            if emit0 is None:
                emit0 = output_stem(args) + ".ll"  # as `build FILE --emit-llvm` writes
        res0, diags0 = compile_with(args, None, emit0, False)
        status0 = exit_status(diags0)
        if status0 == 0 and not res0.ok:
            return 2
        return status0
    if output is None:
        output = output_stem(args)
    emit_path = None
    if args.emit_llvm:
        emit_path = args.emit_llvm_path
        if emit_path is None:
            emit_path = os.path.splitext(output)[0] + ".ll"
    res, diags = compile_with(args, output, emit_path, False)
    status = exit_status(diags)
    if status == 0 and not res.ok:
        return 2
    return status


def front_options(args: CliArgs) -> driver.Options:
    """The options of the front end ``build`` runs for ``args``, shared by the
    `--variants` sets."""
    from . import driver
    opts = driver.Options(target_triple=args.target, stdlib=args.stdlib, search_paths=args.search_paths,
                          manifest=args.manifest, main_stack=args.main_stack)
    opts.package_cache = args.package_cache
    opts.target_info = args.target_info
    opts.static = args.static
    opts.c_malloc = args.c_malloc
    opts.pie = args.pie
    opts.llvm_libc = args.llvm_libc
    opts.openssl = args.openssl
    opts.link_args = list(args.link_args)
    opts.use_cache = True
    return opts


def pre_diagnostics(args: CliArgs) -> Diagnostics:
    """The diagnostics reading ``charmi.toml`` gave (printed with the compile's)."""
    diags = Diagnostics()
    for d in args.pre_diagnostics:
        diags.items.append(d)
    return diags


def build_front(args: CliArgs) -> driver.FrontEnd:
    """The front end ``build`` runs for ``args`` (``driver.compile_front``)."""
    from . import driver
    assert args.file is not None
    return driver.compile_front(args.file, front_options(args), pre_diagnostics(args))


def cmd_build_variants(args: CliArgs) -> int:
    """``build [FILE] --variants "FLAGS;..." -o DIR``: the front end once,
    then for each flag set K the back end, the executable ``DIR/K/<stem>``
    and ``DIR/K.stdout`` / ``.stderr`` / ``.status``: exactly what
    ``build [FILE] FLAGS -o DIR/K/<stem>`` prints and exits with.  The exit
    status is the first nonzero one of the sets (0 if every set built)."""
    assert args.variants is not None and args.file is not None
    from . import driver
    from .testrun import Captured, variant_dirs, write_variant_result
    directory = variant_dirs(args)
    stem = output_stem(args)
    front = None
    fopts = front_options(args)
    status = 0
    for k, v in enumerate(args.variants):
        with Captured() as cap:
            out = os.path.join(directory, str(k), stem)
            variant = driver.Variant(v.opt_level, v.debug, out, None, v.link_args)
            # A variant the build cache holds needs no front end (phase 7c).
            got = driver.cached_variant(args.file, fopts, variant, pre_diagnostics(args))
            if got is None:
                if front is None:
                    front = build_front(args)
                got = driver.compile_variant(front, variant)
            res, vdiags = got
            print_diagnostics(vdiags, args.error_format)
        st = exit_status(vdiags)
        if st == 0 and not res.ok:
            st = 2
        write_variant_result(directory, k, cap, st)
        if status == 0:
            status = st
    return status


def cmd_run(args: CliArgs) -> int:
    emit_path = None
    if args.emit_llvm:
        emit_path = args.emit_llvm_path
        if emit_path is None:
            emit_path = output_stem(args) + ".ll"
    tmpdir = tempfile.mkdtemp(prefix="charmi0-run-")
    try:
        output = args.output
        if output is None:
            output = os.path.join(tmpdir, output_stem(args))
        res, diags = compile_with(args, output, emit_path, False)
        status = exit_status(diags)
        if status != 0:
            return status
        if not res.ok or res.exe_path is None:
            return 2
        exe = res.exe_path
        if os.path.dirname(exe) == "":
            exe = os.path.join(".", exe)
        from . import driver
        return driver.run_executable(exe, args.program_args)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def find_package_entry(args: CliArgs) -> int:
    """``build``/``run``/``check`` without FILE (spec 7.6 "Entry point";
    D-107): the package around the current directory is built from its
    entry module.  Sets ``args.file`` / ``args.manifest`` and returns 0, or
    prints the problem and returns its exit status."""
    from . import project

    found = project.find_manifest(".")
    if found is None:
        sys.stderr.write(f"error: `{args.command}` needs a FILE, or must run inside a package (a directory with "
                         f"`{project.MANIFEST_NAME}`, here or above)\n\n{USAGE}")
        return 2
    diags = Diagnostics()
    manifest = project.read_manifest(found, diags)
    if manifest is None or diags.has_errors:
        print_diagnostics(diags, args.error_format)
        return 1
    sp = project.make_search_path(manifest, "", args.search_paths, args.stdlib)
    path, err = project.entry_module_file(sp)
    if path == "":
        diags.error("N009", err, project.entry_module_span(manifest), label="the entry module",
                    help=project.entry_module_help(sp))
        print_diagnostics(diags, args.error_format)
        return 1
    # The notes about ignored keys are printed with the compile's own
    # diagnostics (the driver reuses this manifest, so it reads it once).
    args.pre_diagnostics = list(diags.items)
    args.file = path
    args.manifest = manifest
    if manifest.name is not None:
        args.package_name = manifest.name
    return 0


def check_search_dirs(args: CliArgs) -> None:
    """A ``-I`` / ``--path`` root or a ``--stdlib`` that is not a directory
    is a usage error, not a silently empty root (``-I=vendor`` names
    ``=vendor``; decisions D-109)."""
    for d in args.search_paths:
        if not os.path.isdir(d):
            hint = ""
            if d.startswith("="):
                hint = f" (write `-I {d[1:]}`, `-I{d[1:]}` or `--path={d[1:]}`)"
            raise UsageError(f"`-I` / `--path` directory `{d}` does not exist{hint}")
    if args.stdlib is not None and not os.path.isdir(args.stdlib):
        raise UsageError(f"`--stdlib` directory `{args.stdlib}` does not exist")


def run_command(args: CliArgs) -> int:
    """``build``/``run``/``check`` for ``args.file`` (the package's entry
    module without FILE)."""
    if args.file is None:
        status = find_package_entry(args)
        if status != 0:
            return status
    if args.command == "build" and args.variants is not None:
        return cmd_build_variants(args)
    if args.command == "build":
        return cmd_build(args)
    if args.command == "run":
        return cmd_run(args)
    return cmd_check(args)


# 128 + SIGPIPE (13): what a shell reports for a process killed by a closed
# pipe, the same convention `run` uses for programs killed by a signal.
BROKEN_PIPE_STATUS = 141


def silence_stdout() -> None:
    """Point file descriptor 1 at /dev/null so that flushing the rest of
    ``sys.stdout`` (here or at interpreter exit) cannot fail again."""
    try:
        devnull = os.open(os.devnull, os.O_WRONLY)
        os.dup2(devnull, sys.stdout.fileno())
        os.close(devnull)
    except (OSError, ValueError):
        pass


def cmd_test(args: CliArgs) -> int:
    """``charmi0 test [FILE...|DIR] [--filter TEXT]... [--exact] [build
    flags]`` (phase 5a, decisions D-216): see ``testrun.run_tests``."""
    from . import testrun
    return testrun.run_tests(args, USAGE)


def main(argv: list[str]) -> int:
    phases.init(argv)  # CHARMI0_PHASE_TIMES (phase 5i, D-282)
    try:
        return main_inner(argv)
    finally:
        buildcache.maybe_evict()  # the size limit (phase 7c, D-440)
        phases.flush()


def main_inner(argv: list[str]) -> int:
    if len(argv) > 0 and argv[0] == "cache":
        # `cache dir|stats|clean` (phase 7c, decisions D-440); no LLVM, no build flags.
        return buildcache.cache_main(argv[1:])
    if len(argv) > 0 and argv[0] == "fmt":
        # Before `parse_args`, which parses build flags (decisions D-309).
        from .fmt import cli as fmt_cli
        return fmt_cli.main(argv[1:])
    if len(argv) > 0 and (argv[0] == "fetch" or argv[0] == "update"):
        # Their own flags and the network (phase 7a, decisions D-424).
        from . import deps
        return deps.main(argv[0], argv[1:])
    if len(argv) > 0 and argv[0] == "audit":
        # Its own flags; the front end only, no LLVM (phase 7b, decisions D-430).
        from . import audit
        return audit.main(argv[1:])
    if len(argv) > 0 and argv[0] == "bindgen":
        # Its own flags (phase 6b, decisions D-340); needs no LLVM.
        from . import bindgen
        return bindgen.main(argv[1:])
    try:
        args = parse_args(argv)
    except UsageError as exc:
        sys.stderr.write(f"error: {exc}\n\n{USAGE}")
        return 2
    if args.help:
        sys.stdout.write(USAGE)
        return 0
    if args.no_cache:
        buildcache.disable()
    try:
        try:
            check_search_dirs(args)
        except UsageError as exc:
            sys.stderr.write(f"error: {exc}\n\n{USAGE}")
            return 2
        if args.command == "test":
            return cmd_test(args)
        if len(args.files) <= 1:
            return run_command(args)
        status = 0
        for path in args.files:
            args.file = path
            if args.dump != "":
                sys.stdout.write(f"== {path}\n")  # what the harness splits a batch by (D-482)
            else:
                sys.stdout.write(f"==> {path} <==\n")
            sys.stdout.flush()
            st = run_command(args)
            if status == 0:
                status = st
        return status
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        # stdout was closed early (`run a.charmi b.charmi | head -1`): stop
        # quietly with the status of a process killed by SIGPIPE (D-052).
        silence_stdout()
        return BROKEN_PIPE_STATUS
    except Exception as exc:  # last-resort guard: never crash with a bare traceback
        sys.stderr.write(
            f"error[I001]: internal compiler error in the command-line driver: "
            f"{type(exc).__name__}: {exc}\n = note: traceback:\n{traceback.format_exc()}"
        )
        return 2


def console_main() -> int:
    """Entry point of the `charmi0` console script (pyproject `[project.scripts]`)."""
    return main(sys.argv[1:])


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
