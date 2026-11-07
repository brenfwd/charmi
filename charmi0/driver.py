"""Driver: runs the compiler pipeline on one program (docs/internals.md "Driver and CLI").

Stages, in order (each reports through the shared ``Diagnostics`` sink)::

    project -> parse -> resolve -> sema -> lower -> linearity + borrow + ranges + callgraph
            -> codegen -> stack -> link

``project`` builds the search path (spec 7.6): the ``charmi.toml`` above
the entry file, if any (or ``Options.manifest``, already read by the
CLI), its source roots and ``[source] path`` entries, the ``-I`` roots
and the standard library (decisions D-100, D-101); ``parse`` reads the
entry file; ``resolve`` loads (reads and parses) every module the entry
file imports, transitively (decisions D-085, D-103), so a syntax error in
an imported file is reported by the resolve stage, with that file's path.
From sema on the whole program is one unit.  Warnings (N013) never stop a
stage.

Stop rules (docs/internals.md "Pipeline and module APIs"):

* the driver stops after any stage that reported errors, except that the
  four CIR checkers (linearity, borrow, ranges, callgraph -- P006) always
  all run once lowering succeeded;
* ``Options.front_only`` (``charmi0 audit``, phase 7b, decisions D-432)
  returns after sema: no lowering, no checkers, no code generation;
* ``stack`` checks the stack bound of ``main`` (P007, spec 5.5; decisions
  D-130) from the frame sizes LLVM reported while ``codegen`` emitted the
  object, at every optimization level; no executable is linked when it
  fails;
* lowering only runs if sema reported no errors other than the no-panic
  obligations P001-P005 it finds while folding constants (decisions D-044,
  D-114, D-119): those belong to the CIR checks of spec 8.1 step 6, so
  linearity, borrow and range errors are still reported next to them; no
  code is generated for such a program;
* ``TooManyErrors`` (50 errors) aborts the compile;
* a Python exception inside a stage is a compiler bug: it is reported as
  ``I001`` with the traceback in a note, never as a crash;
* ``codegen.CodegenError`` (LLVM rejected the module, unknown target, ...)
  and linker failures are ``D002``; an unreadable input file is ``D001``.
* the stages are recursive over the program's nesting; the driver raises
  Python's recursion limit while compiling, and nesting deeper than even
  that (a ``RecursionError``) is ``D003``, an implementation limit, not an
  internal error (decisions D-045).

The front-end and middle-end modules are imported lazily inside the stage
that needs them, so ``codegen``/``link`` can be used (and tested) without them.
"""

from __future__ import annotations

import copy
import gc
import os
import shlex
import shutil
import subprocess
import sys
import tempfile
import traceback
import zlib

from . import buildcache
from . import inputs
from . import phases
from . import targets
from .diagnostics import CodegenError, CompileError, Diagnostics, SourceFile, Span, TooManyErrors

# The main thread's stack when nothing says otherwise (callgraph.DEFAULT_MAIN_STACK,
# codegen.DEFAULT_MAIN_STACK; tests/unit/test_incremental.py checks they agree).  The
# driver does not import those modules at load: a replayed build (phase 7c) needs
# neither the CIR classes nor LLVM.
DEFAULT_MAIN_STACK = 8 * 1024 * 1024


class Options:
    """``check_only``: stop after the CIR checkers (``charmi0 check``).
    ``output``: executable path to link (None: stop after the object file).
    ``opt_level`` / ``target_triple`` / ``emit_llvm_path`` / ``debug``: see
    ``codegen.Options`` (``debug``: DWARF, ``-g``, decisions D-098).
    ``stdlib``: the directory ``import std.*`` resolves in (None: ``<repo>/std``,
    ``resolve.default_stdlib``; decisions D-084).  ``search_paths``: the
    ``-I DIR`` / ``--path DIR`` roots, searched after the package's own
    roots and ``[source] path`` entries (D-100).  ``manifest``: a
    ``project.Manifest`` the caller already read (``charmi0 build`` without
    FILE), used instead of looking for the one above the entry file.
    ``entry_main``: the entry file is the program's entry point (its
    ``main`` is checked); False checks it as a library module, as the
    language server does for a package's other modules.  ``main_stack``:
    the main thread's stack in bytes (``--main-stack``); None takes
    ``[package] main-stack`` from charmi.toml, else 8 MiB (D-131).
    ``emit_deps_path``: where to write a Make-style depfile once the compile
    succeeded (``--emit-deps PATH``, phase 4d, decisions D-166): its target
    is ``output``, or the entry file when there is none (``check``).
    ``embed_cache``: an ``embed.FileCache`` the files ``@embed_file`` reads
    are looked up in (the language server's; None: none).
    ``use_cache``: this compile may be served by, and stored in, the ``build``
    namespace of the build cache (phase 7c, D-440; spec 8.7); the command-line
    drivers set it.

    Phase 5a (spec 7.5, 8.4; decisions D-211, D-215, D-216): ``tests`` --
    the `test` blocks of the test-root modules are checked (`check`,
    `test`, the language server; False for `build` / `run`, which do not
    even name-resolve a test body); ``test_runner`` -- also generate the
    runner ``charmi:test_main`` and build the test executable (`charmi0
    test`); ``test_scope`` -- which modules are test roots: "file" (the
    entry FILE), "package" (every module of the package's own roots and,
    with ``test_files``, of its ``tests/`` root), "std" (every module of
    the standard library); ``test_files`` -- files loaded as modules too
    (every file of those roots)."""

    def __init__(self, opt_level: object = 0, target_triple: str | None = None,
                 emit_llvm_path: str | None = None, output: str | None = None,
                 check_only: bool = False, stdlib: str | None = None, debug: bool = False,
                 search_paths: list[str] | None = None, manifest: object = None, entry_main: bool = True,
                 main_stack: int | None = None, emit_deps_path: str | None = None, embed_cache: object = None,
                 tests: bool = False, test_runner: bool = False, test_scope: str = "file",
                 test_files: list[str] | None = None, target_info: object = None):
        self.opt_level = opt_level
        self.debug = debug
        # One stripped spelling reaches D005, LLVM and the linker.
        self.target_triple = target_triple.strip() if target_triple is not None else None
        self.emit_llvm_path = emit_llvm_path
        # Hidden (phase 8v, D-982): where `codegen.generate`'s raw text goes,
        # and a codegen phase to stop after ("irbuild"; "verify" is 8w's).
        self.emit_llvm_raw_path: str | None = None
        self.stop_after: str | None = None
        self.output = output
        self.check_only = check_only
        self.stdlib = stdlib
        self.search_paths: list[str] = list(search_paths or [])
        self.manifest = manifest
        self.entry_main = entry_main
        self.main_stack = main_stack
        self.emit_deps_path = emit_deps_path
        self.embed_cache = embed_cache
        self.tests = tests or test_runner
        self.test_runner = test_runner
        self.test_scope = test_scope
        self.test_files: list[str] = list(test_files or [])
        # `--leak-check` (phase 5f, D-255): None takes `[build] leak_check`
        # of charmi.toml (off without it).
        # Phase 7g (D-512): "all" (`--leak-check=all`) also checks the C
        # allocator of `--c-malloc=charmi`.
        self.leak_check: bool | str | None = None
        # `--c-malloc=scudo|charmi` (phase 7g, decisions D-507, D-508): the
        # allocator of C code in a static build; None takes `[build]
        # c-malloc`, else "scudo".  ``settle_static`` settles it.
        self.c_malloc: str | None = None
        # Phase 6a (D-337, D-338): `--link-arg FLAG`s (after `[build]
        # link_args` of charmi.toml), and `--emit-obj PATH`: write the
        # object there instead of linking.
        self.link_args: list[str] = []
        self.emit_obj_path: str | None = None
        # `--static` / `--no-static` (phase 7d, decisions D-447): a static
        # executable linked against LLVM-libc; None takes `[build] static`
        # of charmi.toml (off without it).  `llvm_libc`: `--llvm-libc DIR`
        # (None: `[build] llvm-libc`, `$CHARMI0_LLVM_LIBC`, the cache).
        # ``settle_static`` makes the target static before anything reads it.
        self.static: bool | None = None
        # `--pie` / `--no-pie` (phase 7f, D-503): None takes `[build] pie`
        # (on without it); ``settle_static`` settles it.  A static build is a
        # static-PIE unless it is False; a dynamic Linux link adds `-no-pie`
        # when it is False.
        self.pie: bool | None = None
        self.llvm_libc: str | None = None
        # `--openssl DIR` (phase 7e, D-459): None takes `[build] openssl`,
        # `$CHARMI0_OPENSSL`, the cache entry built against the libc in use.
        self.openssl: str | None = None
        # The build target (phase 5.3, decisions D-324): a
        # `targets.TargetInfo` resolved from `--target` / `--cpu` /
        # `--target-features` once, before resolve; None: the default
        # (`target_of`), resolved when sema starts.
        self.target_info = target_info
        # `--package-cache DIR` (phase 7a, D-424): where git dependencies
        # are read from (None: `$XDG_CACHE_HOME/charmi0/pkg`).
        self.package_cache: str | None = None
        # `charmi0 audit` (phase 7b, D-432): stop after sema succeeded (no
        # CIR, no checkers, no code generation, no `main` required).
        self.front_only = False
        # The `build` namespace of the build cache (phase 7c, D-440): the
        # command-line drivers set it (`--no-cache` and `--dump-cir` do not);
        # code that calls the driver and reads the stages' results (the
        # unit tests, the audit) gets the default, no whole-compile hits.
        # The `ast` and `obj` namespaces do not depend on it.
        self.use_cache = False
        # Phase 8b (D-482): `--emit-tokens` ("tokens": lex only),
        # `--emit-ast` ("ast": parse only), `--dump-modules` ("modules":
        # through resolve), `--dump-hir` ("hir": through sema, phase 8g) stop
        # there and leave the dump in `Result.dump`.
        self.dump = ""
        # Phase 8m (D-802): `--dump-cir=lowered` appends the CIR as lowered
        # (before the checkers change it) to `Result.dump`.
        self.dump_cir_lowered = False

    def target(self) -> "targets.TargetInfo":
        """The resolved build target (the default one -- host triple or
        ``target_triple``, generic CPU -- when none was given)."""
        from . import targets
        if self.target_info is None:
            self.target_info = targets.resolve_target(self.target_triple, None, None)
        assert isinstance(self.target_info, targets.TargetInfo)
        return self.target_info

    def codegen_options(self, main_stack: int = DEFAULT_MAIN_STACK) -> "codegen.Options":
        from . import codegen  # imported by the build paths only (phase 5i, D-285)
        return codegen.Options(self.opt_level, self.target_triple, self.emit_llvm_path, self.debug, main_stack,
                               self.target())


class Result:
    """What a compile produced.  ``ok`` is True iff no errors were reported and
    every requested step finished.  ``program`` (CIR) is set once lowering
    succeeded, even if the CIR checkers then reported errors (for --dump-cir)."""

    def __init__(self, path: str):
        self.path = path
        self.dump = ""  # `Options.dump`'s text (phase 8b)
        self.ok = False
        self.aborted = False  # TooManyErrors
        self.source: SourceFile | None = None
        self.search: object = None  # project.SearchPath of the program
        self.module: object = None  # ast.Module of the entry file
        self.scope: object = None  # resolve.ModuleScope of the entry file (.graph: every module)
        self.hprog: object = None  # hir.HProgram
        self.embeds: object = None  # embed.EmbedSession of sema (phase 4d): every file `@embed_file` asked for
        self.program: cir.Program | None = None
        self.ir_text: str | None = None
        self.needs_libm = False  # the IR uses an intrinsic LLVM may expand into libm calls (D-329)
        self.object_code: bytes | None = None
        self.exe_path: str | None = None
        self.callgraph: object = None  # callgraph.CallGraph (P006 checked)
        # Frame sizes LLVM reported while emitting the object (CIR symbol ->
        # bytes, D-130, D-132), the main thread's stack and where it comes from,
        # and the bound computed for `main` (P007).
        self.frame_sizes: dict[str, int] = {}
        self.main_stack = DEFAULT_MAIN_STACK
        self.main_stack_how = "of the main thread's default stack"
        self.stack_bound = 0
        # How many of the diagnostics ``mark_dependency_diagnostics`` has
        # looked at (phase 7a).
        self.marked = 0
        # The build cache (phase 7c): the `@link` libraries of the program,
        # the link arguments its packages' charmi.toml files give, the files
        # `--emit-deps` lists (None: computed from the stages' results), and
        # how many diagnostics there were once the stack check had passed
        # (what a cached build keeps; the link and the output files come
        # after).
        self.link_libs: list[str] = []
        self.package_link_args: list[str] = []
        self.dep_files: list[str] | None = None
        self.cache_mark = -1
        self.cache_hit = False  # replayed from the `build` namespace
        self.obj_key = ""  # the `obj` entry of the object (phase 7c)
        self.test_names: list[tuple[str, str]] = []
        # The declaring span of each `extern "c"` function, by C name: what a
        # static build's D012 points at, kept in the `build` entry so a
        # replayed build points there too (phase 7d, D-455).
        self.extern_spans: dict[str, object] = {}
        # The `check` namespace's session while the CIR checkers run
        # (``checkcache.Session``, D-446; None: not cached).
        self.check_cache: object = None


# ---------------------------------------------------------------------------
# Stage execution


def report_internal_error(diags: Diagnostics, stage: str, path: str, exc: BaseException,
                          tb: str) -> None:
    try:
        diags.error(
            "I001",
            f"internal compiler error in stage `{stage}` while compiling `{path}`: "
            f"{type(exc).__name__}: {exc}",
            None,
            notes=["traceback:\n" + tb.rstrip()],
            help="this is a bug in charmi0; please report it with the input file",
        )
    except TooManyErrors:
        pass


def report_driver_error(diags: Diagnostics, code: str, message: str,
                        notes: list[str] | None = None) -> bool:
    """Report D001/D002.  Returns False if the error limit was reached."""
    try:
        diags.error(code, message, None, notes=notes)
    except TooManyErrors:
        return False
    return True


def run_stage(stage: str, res: Result, opts: Options, diags: Diagnostics) -> bool:
    """Run one stage; True iff it finished without reporting errors."""
    before = diags.error_count()
    if stage == "parse":
        phases.begin("parse_user")
    elif stage == "project" and manifest_for(res.path, opts) is None and opts.test_scope != "std":
        # A FILE without a charmi.toml above it: the sub-stage charmc's
        # skeleton has (phase 8b, D-484; tests/charmc/stages.txt).
        phases.begin("stage_project.file")
    else:
        phases.begin("stage_" + stage)
    try:
        do_stage(stage, res, opts, diags)
    except TooManyErrors:
        res.aborted = True
        return False
    except CompileError:
        if diags.error_count() == before:
            report_internal_error(diags, stage, res.path, RuntimeError("CompileError without a diagnostic"),
                                  traceback.format_exc())
        return False
    except CodegenError as exc:
        if not report_driver_error(diags, "D002", f"LLVM failure: {exc}"):
            res.aborted = True
        return False
    except RecursionError:
        # Nesting deeper than RECURSION_LIMIT allows (D-045).  Only the
        # innermost frames are kept: the full traceback has ~limit entries.
        tail = traceback.format_exc(limit=-RECURSION_TRACE_FRAMES)
        if not report_driver_error(
                diags, "D003",
                f"the program nests too deeply for charmi0 (stage `{stage}`)",
                notes=["charmi0 handles several thousand levels of nested expressions, blocks "
                       "and operator chains; if this program is not that deeply nested, this "
                       "is a bug in charmi0 (innermost frames):\n" + tail.rstrip()]):
            res.aborted = True
        return False
    except Exception as exc:  # a compiler bug: report, never crash
        report_internal_error(diags, stage, res.path, exc, traceback.format_exc())
        if diags.error_count() >= 50:
            res.aborted = True
        return False
    finally:
        phases.end()
        mark_dependency_diagnostics(res, diags)
    return diags.error_count() == before


def mark_dependency_diagnostics(res: Result, diags: Diagnostics) -> None:
    """Diagnostics at a file of a dependency package (phase 7a, D-424): an
    error gets a note naming the package (the code is not the user's own),
    a warning is dropped (N013, W001: the dependency's author's concern).
    Looks only at the diagnostics reported since the last call."""
    from . import project
    start = res.marked
    res.marked = len(diags.items)
    sp = res.search
    if not isinstance(sp, project.SearchPath) or len(sp.packages) == 0 or start >= len(diags.items):
        return
    kept = diags.items[:start]
    for d in diags.items[start:]:
        pkg = None
        if d.span is not None:
            pkg = sp.package_of_file(d.span.file.path)
        if pkg is None:
            kept.append(d)
        elif d.severity == "warning":
            continue
        else:
            if d.severity == "error":
                d.notes.append(f"in the dependency package `{pkg.label()}` ({dependency_source(pkg)})")
            kept.append(d)
    diags.items[:] = kept
    res.marked = len(diags.items)


def dependency_source(pkg: object) -> str:
    from . import project
    assert isinstance(pkg, project.PackageInfo)
    if pkg.url != "":
        return f"git {pkg.url} at {pkg.commit[:12]}"
    return f"path {pkg.dir}"


def check_std_target(scope: object, triple: str | None, diags: Diagnostics) -> None:
    """D005 (phase 5b; phase 6h, decisions D-383): `std.sys` is in the
    module graph and the `--target` (or host) triple is not one of the
    supported (arch, OS) pairs (``targets.target_supported``)."""
    from . import targets
    graph = module_graph_of(scope)
    if graph is None:
        return
    found = False
    for ms in graph.modules:
        if ms.display_name == "std.sys":
            found = True
    if not found:
        # Without std.sys any target compiles (D-383), except `-musl`: there is
        # no musl target, with or without std (decisions D-447, D-455).
        if triple is not None and triple != "" and targets.parse_triple(triple).env == "musl":
            diags.error("D005", f"the target `{triple}` is not supported", None,
                        notes=["charmi0's targets are " + ", ".join("`" + x + "`" for x in targets.SUPPORTED_TRIPLES)],
                        help="use `--static` for a static executable (it links LLVM-libc; there is no musl "
                             "target, decisions D-447)")
        return
    t = triple
    if t is None or t == "":
        if sys.platform.startswith("linux"):
            return  # LLVM's host triple is a Linux one: no need to load LLVM (D-285)
        from . import codegen
        t = codegen.host_triple()
    if targets.target_supported(t):
        return
    musl = targets.parse_triple(t).env == "musl"
    diags.error("D005", f"the standard library does not support the target `{t}`", None,
                notes=["std's operating-system layer (std.sys) supports "
                       + ", ".join("`" + x + "`" for x in targets.SUPPORTED_TRIPLES)
                       + "; Windows and x86-64 macOS are not supported in v1 (decisions D-383)"],
                help="use `--static` for a static executable (it links LLVM-libc; there is no musl target, "
                     "decisions D-447)" if musl else None)


def module_graph_of(scope: object) -> object:
    """The module graph of the resolved entry module, or None."""
    from . import resolve
    if not isinstance(scope, resolve.ModuleScope):
        return None
    return scope.graph


def manifest_for(path: str, opts: Options) -> object:
    """The ``project.Manifest`` a compile of ``path`` uses (``opts.manifest``,
    else the charmi.toml above the file), read without reporting anything
    (the compile's own ``project`` stage reports a bad one); None if none."""
    from . import project
    if opts.manifest is not None:
        return opts.manifest
    try:
        found = project.find_manifest(os.path.dirname(os.path.abspath(path)))
    except OSError:
        return None
    if found is None:
        return None
    return project.read_manifest(found, Diagnostics())


def settle_static(path: str, opts: Options, diags: Diagnostics) -> bool:
    """``settle_target`` (static or not), then `--c-malloc` (phase 7g):
    ``opts.c_malloc`` becomes "scudo" or "charmi" (the flag, else ``[build]
    c-malloc``, else "scudo"); "charmi" in a dynamic build is D014, and so is
    `--leak-check=all` without it (decisions D-508, D-512)."""
    if not settle_target(path, opts, diags):
        return False
    manifest = None
    if getattr(opts, "c_malloc", None) is None or opts.leak_check is None:
        manifest = manifest_for(path, opts)
    if opts.c_malloc is None and manifest is not None:
        opts.c_malloc = getattr(manifest, "c_malloc", None)
    if opts.c_malloc is None:
        opts.c_malloc = "scudo"
    if opts.c_malloc == "charmi" and not opts.static:
        diags.error("D014", "the Charmi allocator for C code (`--c-malloc=charmi`) needs a static build", None,
                    notes=["a dynamic executable's C code uses the platform's own `malloc` (glibc, libSystem): "
                           "it serves the dynamic loader and every shared library too, and is not replaced"],
                    help="build with `--static`, or drop `--c-malloc=charmi` (decisions D-508)")
        return False
    leak = opts.leak_check
    if leak is None and manifest is not None:
        leak = getattr(manifest, "leak_check", None)
    if leak == "all" and opts.c_malloc != "charmi":
        diags.error("D014", "`--leak-check=all` needs `--c-malloc=charmi`", None,
                    notes=["it also checks the blocks of the allocator `--c-malloc=charmi` gives C code; "
                           "C's own `malloc` (Scudo, glibc) keeps no count"],
                    help="build with `--static --c-malloc=charmi`, or use `--leak-check` (decisions D-512)")
        return False
    return True


def settle_target(path: str, opts: Options, diags: Diagnostics) -> bool:
    """Phase 7d (decisions D-447): decides whether this is a static build
    (``--static`` / ``--no-static``, else ``[build] static`` of charmi.toml,
    else whether ``--target`` names the ``-llvm`` environment) and makes
    ``opts`` say so before anything reads the target: ``opts.target_info``
    and ``opts.target_triple`` become the static ones (``x86_64-unknown-
    linux-llvm``) and ``opts.llvm_libc`` the directory ``[build] llvm-libc``
    names when no flag did.  Reports D012 for a target without static
    executables (macOS, Windows) and returns False; idempotent."""
    from . import targets
    manifest = None
    if opts.static is None or opts.llvm_libc is None or opts.openssl is None or opts.pie is None:
        manifest = manifest_for(path, opts)
    if opts.pie is None and manifest is not None:
        opts.pie = getattr(manifest, "pie", None)
    if opts.pie is None:
        opts.pie = True
    want = opts.static
    if want is None and manifest is not None:
        want = manifest.static  # type: ignore[attr-defined]
    if opts.llvm_libc is None and manifest is not None:
        opts.llvm_libc = manifest.llvm_libc  # type: ignore[attr-defined]
    if opts.openssl is None and manifest is not None:
        opts.openssl = manifest.openssl  # type: ignore[attr-defined]
    try:
        tinfo = opts.target()
    except targets.TargetError:
        return True  # the sema stage reports it
    if want is None:
        want = tinfo.static
    if not want and not tinfo.static:
        return True
    if tinfo.static and targets.static_triple(tinfo.triple) != "":
        opts.static = True
        return True
    st = targets.make_static(tinfo)  # None for `-llvm` on an OS without static executables too
    if st is None:
        where = tinfo.os if tinfo.os != "" and tinfo.os != "linux" else "this target"
        diags.error("D012", f"static executables are not available for the target `{tinfo.triple}`", None,
                    notes=[f"`--static` links LLVM-libc, which exists for x86-64 and AArch64 Linux; "
                           f"{where} has no static executables (decisions D-447)"])
        return False
    opts.static = True
    opts.target_info = st
    opts.target_triple = st.triple
    return True


# The placeholder answers codegen gets after D013 (the compile fails).
ERRNO_UNRESOLVED = "charmi.errno.unresolved"
C_FACT_UNRESOLVED: dict[str, object] = {"errno": ERRNO_UNRESOLVED, "spawn_chdir": "charmi.spawn_chdir.unresolved",
                                        "layout": {}, "malloc": {}}
# What each fact is, for D013.
C_FACT_WHAT = {"errno": "what `errno` is", "spawn_chdir": "which `posix_spawn_file_actions_addchdir` it has",
               "layout": "the layout of `struct stat`",
               "malloc": "its `free_sized` and `max_align_t` (<stdlib.h>)"}


def c_fact_for(opts: Options, cg: "codegen.Options", diags: Diagnostics, kind: str) -> object:
    """A fact of the target's C headers for this build (decisions D-457,
    D-458; charmi0/cheaders.py): ``kind`` "errno" (the errno-address
    function), "spawn_chdir" (the ``addchdir`` file action) or "layout"
    (``struct stat`` and the pthread sizes) -- from the LLVM-libc entry's
    headers for a static build, the link's C compiler's (or zig's) for the
    others -- cached in the build cache's ``cheaders`` directory.  D013 when
    it cannot be determined, once per compile."""
    from . import buildcache, cheaders, codegen
    tinfo = opts.target()
    libc = ""
    if tinfo.static:
        libc = static_libc(None, opts, diags)
        if libc == "":
            return C_FACT_UNRESOLVED[kind]  # after D012 (no usable LLVM-libc)
    cache = ""
    if buildcache.enabled() and buildcache.usable():
        cache = buildcache.root_dir()
    triple = codegen.target_triple(cg)
    if kind == "errno":
        value, why = cheaders.errno_function(triple, linker_command(), libc, cache)
    elif kind == "spawn_chdir":
        value, why = cheaders.spawn_chdir_function(triple, linker_command(), libc, cache)
    elif kind == "malloc":
        value, why = cheaders.malloc_facts(triple, linker_command(), libc, cache)
    else:
        value, why = cheaders.c_layout(triple, linker_command(), libc, cache)
    if value:
        return value
    if getattr(opts, "c_fact_failed", None) is not diags:
        opts.c_fact_failed = diags  # type: ignore[attr-defined]
        diags.error("D013", f"cannot determine {C_FACT_WHAT[kind]} for the target `{tinfo.triple}`", None,
                    notes=[why, "std calls the C library as the target's C headers declare it: `errno`, "
                                "`posix_spawn_file_actions_addchdir` and `struct stat` (decisions D-457, D-458)"],
                    help="set `$CC` to a C compiler that has the target's C headers (clang with a sysroot, or "
                         "`zig cc -target ...`), or install zig, whose bundled headers are the fallback")
    return C_FACT_UNRESOLVED[kind]


def static_libc(res: Result | None, opts: Options, diags: Diagnostics) -> str:
    """The LLVM-libc directory of a static build ("" after D012).  Asked
    once per compile (code generation needs its headers for `errno`, D-457;
    the link its archives): the answer is kept in ``opts`` for the same
    ``diags``, so D012 is reported once."""
    memo = getattr(opts, "static_libc_dir", None)
    if isinstance(memo, tuple) and memo[0] is diags:
        return str(memo[1])
    libc = find_static_libc(opts, diags)
    opts.static_libc_dir = (diags, libc)  # type: ignore[attr-defined]
    return libc


def find_static_libc(opts: Options, diags: Diagnostics) -> str:
    from . import staticlink
    tinfo = opts.target()
    libc, why = staticlink.find_libc(tinfo.arch, opts.llvm_libc)
    if libc == "":
        diags.error("D012", f"no LLVM-libc for `{tinfo.triple}`", None,
                    notes=[why],
                    help="build it once with `uv run python tools/llvm_libc_build.py` (about "
                         "two minutes; it fills " + staticlink.cache_root() + "), or name a directory with "
                         "`--llvm-libc DIR`, `[build] llvm-libc` or `$" + staticlink.LIBC_ENV + "` (decisions D-448)")
        return libc
    why = staticlink.check_archives(libc, tinfo.arch)
    if why != "":
        diags.error("D012", f"the LLVM-libc in `{libc}` cannot be used", None, notes=[why],
                    help="rebuild it with `uv run python tools/llvm_libc_build.py` (decisions D-448, D-455)")
        return ""
    return libc


def static_openssl(opts: Options, libc: str, libs: list[str], link_args: list[str],
                   diags: Diagnostics) -> tuple[str, bool]:
    """(the OpenSSL directory of a static build, ok): "" when the program
    links no `crypto` library; not ok after D012 when there is none for this libc.  The
    program links libcrypto when `std.crypto.aes` / `rsa` or a user
    `@link("crypto")` is in it (phase 7e, decisions D-459)."""
    from . import staticlink
    wanted = "crypto" in libs
    for a in link_args:
        if a == "-lcrypto":
            wanted = True
    if not wanted:
        return "", True
    tinfo = opts.target()
    ossl, why = staticlink.find_openssl(tinfo.arch, libc, opts.openssl)
    if ossl == "":
        diags.error("D012", f"no OpenSSL for `{tinfo.triple}`", None,
                    notes=[why, "`std.crypto` (and a `@link(\"crypto\")`) links libcrypto.a, which is built "
                           "against the LLVM-libc in use"],
                    help="build it once with `uv run python tools/openssl_build.py` (about a minute; it fills "
                         + staticlink.cache_root() + "), or name a directory with `--openssl DIR`, "
                         "`[build] openssl` or `$" + staticlink.OPENSSL_ENV + "` (decisions D-459)")
        return "", False
    why = staticlink.check_openssl_archive(ossl, tinfo.arch)
    if why != "":
        diags.error("D012", f"the OpenSSL in `{ossl}` cannot be used for `{tinfo.triple}`", None, notes=[why],
                    help="rebuild it with `uv run python tools/openssl_build.py --arch " + tinfo.arch
                         + "`, or name the entry of this architecture (decisions D-460)")
        return "", False
    return ossl, True


def unused_crypto(res: Result, libc: str, arch: str, libs: list[str], link_args: list[str]) -> bool:
    """True when the static link needs nothing from libcrypto although
    `crypto` is in the program's libraries: an imported but unused
    `std.crypto.aes` / `rsa` (or `@link("crypto")` block) leaves every symbol
    to LLVM-libc, so no OpenSSL entry is asked for (decisions D-460).  A
    `-lcrypto` link argument is always linked."""
    from . import staticlink
    if "crypto" not in libs or "-lcrypto" in link_args:
        return False
    assert res.object_code is not None
    rest = [lib for lib in libs if lib != "crypto"]
    return len(staticlink.missing_symbols(res.object_code, libc, arch, link_args, rest, "")) == 0


def refused_static_libs(libs: list[str], diags: Diagnostics) -> bool:
    """D012 for each `@link` library a static build cannot link (``dl``,
    ``ssl``); False when there was one."""
    from . import staticlink
    _, refused = staticlink.link_flags(libs)
    for lib, why in refused:
        diags.error("D012", f"`@link(\"{lib}\")` is not available in static builds", None,
                    notes=[why], help="build without `--static` to link it (decisions D-450, D-459)")
    return len(refused) == 0


def check_static_symbols(res: Result, opts: Options, libc: str, libs: list[str], link_args: list[str],
                         diags: Diagnostics, openssl: str = "") -> bool:
    """D012 for every function the static link would leave undefined
    (decisions D-450): at compile time, with the declaring `extern`'s line
    when the program is at hand, instead of a linker error."""
    from . import staticlink
    assert res.object_code is not None
    tinfo = opts.target()
    missing = staticlink.missing_symbols(res.object_code, libc, tinfo.arch, link_args, libs, openssl)
    if len(missing) == 0:
        return True
    _, own_needs = staticlink.elf_symbols(res.object_code)
    crypto_names: set[str] | None = None
    for name in missing:
        # an `extern` line only when the program's object needs the name: a
        # same-named `extern` elsewhere (std.sys.macos's `stat`) is not the
        # cause when an archive of the link needs it (D-460)
        span = res.extern_spans.get(name) if name in own_needs else None
        help_text = staticlink.REPLACEMENTS.get(name, "")
        if help_text == "" and openssl == "" and name in own_needs:
            if crypto_names is None:
                crypto_names = libcrypto_names(tinfo.arch, libc)
            if name in crypto_names:
                help_text = ("`" + name + "` is a libcrypto function: put its `extern` in an `@link(\"crypto\")` "
                             "block, or call `std.crypto` (decisions D-460)")
        if help_text == "" and name.startswith("__"):
            help_text = ("neither LLVM-libc nor compiler-rt's builtins define `" + name + "`; build without "
                         "`--static`")
        elif help_text == "":
            help_text = ("LLVM-libc" + (" and libcrypto do" if openssl != "" else " does") + " not define `" + name
                         + "`; call `std` instead, or build without `--static`")
        notes: list[str] = []
        if span is None:
            if name in own_needs:
                notes.append("the program's object refers to it")
            else:
                notes.append("an object or archive of the link arguments refers to it")
        diags.error("D012", f"`{name}` is not available in static builds", span,
                    label=("not defined by LLVM-libc" + (" or libcrypto" if openssl != "" else "")) if span is not None else "",
                    help=help_text, notes=notes)
    return False


def check_c_malloc_family(res: Result, libc: str, diags: Diagnostics) -> bool:
    """`--c-malloc=charmi` (phase 7g, D-511): the program's object defines
    every malloc-family function of LLVM-libc's Scudo member, else D002
    naming the missing ones -- never a link that mixes the two
    allocators."""
    from . import staticlink
    assert res.object_code is not None
    missing = staticlink.c_malloc_missing(res.object_code, libc)
    if len(missing) == 0:
        return True
    diags.error("D002", "`--c-malloc=charmi` does not define " + ", ".join("`" + n + "`" for n in missing)
                + " of LLVM-libc's malloc family", None,
                notes=["`" + os.path.join(libc, "lib", "libc.a") + "`'s `" + staticlink.MALLOC_MEMBER + "` (Scudo) "
                       "defines it: the link would mix Scudo's blocks with Charmi's (decisions D-511)"],
                help="this LLVM-libc is newer than std.heap.cexport: add the function there, or build with "
                     "`--c-malloc=scudo`")
    return False


def libcrypto_names(arch: str, libc: str) -> set[str]:
    """What the OpenSSL entry for ``libc`` defines (empty when there is
    none): the D012 of a libcrypto function the program does not
    `@link("crypto")` says where it lives."""
    from . import staticlink
    ossl, _ = staticlink.find_openssl(arch, libc, None)
    if ossl == "":
        entries = staticlink.openssl_entries(arch)  # one of another libc still names the functions
        if len(entries) == 0:
            return set()
        ossl = entries[0]
    return staticlink.archive_index(os.path.join(ossl, "lib", "libcrypto.a"))


def do_stage(stage: str, res: Result, opts: Options, diags: Diagnostics) -> None:
    if stage == "project":
        from . import project
        if opts.test_scope == "std":
            # The standard library tested as itself (phase 5a, D-216): its
            # files are `std.*` modules, so it is the only source root.
            res.search = project.make_search_path(None, "", opts.search_paths, opts.stdlib)
            project.drop_file_root(res.search)
        elif opts.manifest is not None:
            assert isinstance(opts.manifest, project.Manifest)
            res.search = project.search_path_with_deps(opts.manifest, os.path.dirname(res.path), opts.search_paths,
                                                       opts.stdlib, diags, opts.package_cache)
        else:
            res.search = project.search_path_for_file(res.path, opts.search_paths, opts.stdlib, diags,
                                                      opts.package_cache)
        if ((opts.test_runner or opts.front_only) and opts.test_scope == "package"
                and isinstance(res.search, project.SearchPath)):
            project.add_tests_root(res.search, diags)  # a package's `tests/` (phase 5a, D-216; the audit's, 7b)
        elif opts.test_scope != "std" and isinstance(res.search, project.SearchPath):
            project.add_tests_root_for_file(res.search, res.path, diags)  # a file of `tests/` (D-429)
    elif stage == "lex":
        # `--emit-tokens` (phase 8b, D-482): the tokens of the entry file.
        from . import lexer
        assert res.source is not None
        res.dump = "".join(line + "\n" for line in lexer.format_tokens(lexer.lex(res.source, diags)))
    elif stage == "parse":
        from . import buildcache
        assert res.source is not None
        res.source, res.module = buildcache.parse_cached(res.source, diags, False)
    elif stage == "resolve":
        from . import resolve
        implicit: list[list[str]] = []
        if opts.test_runner:
            implicit.append(["std", "testing"])  # runs the tests (phase 5a, D-215)
        if uses_c_malloc(opts):
            implicit.append(["std", "heap", "cexport"])  # `--c-malloc=charmi` (phase 7g, D-510)
        res.scope = resolve.resolve(res.module, diags, opts.stdlib, res.search, opts.entry_main,
                                    extra=opts.test_files, implicit=implicit)
        check_std_target(res.scope, opts.target_triple, diags)
    elif stage == "sema":
        from . import embed
        from . import sema
        cache = None
        if isinstance(opts.embed_cache, embed.FileCache):
            cache = opts.embed_cache
        res.embeds = embed.EmbedSession(cache)
        mode = None
        if opts.tests:
            mode = sema.TestMode(test_roots(res.scope, opts.test_scope), opts.test_runner)
        from . import targets
        try:
            tinfo = opts.target()
        except targets.TargetError as exc:
            diags.error("D002", f"unsupported target: {exc}", None)
            return
        res.hprog = sema.check(res.module, res.scope, diags, res.embeds, mode, choose_leak_check(res, opts),
                               tinfo)
    elif stage == "lower":
        from . import lower
        res.program = lower.lower_program(res.hprog, diags)
    elif stage == "linearity":
        from . import linearity
        linearity.check_program(res.program, diags, res.check_cache)
    elif stage == "borrow":
        from . import borrow
        borrow.check_program(res.program, diags, res.check_cache)
    elif stage == "ranges":
        from . import ranges
        ranges.check_program(res.program, diags, res.check_cache)
    elif stage == "callgraph":
        from . import callgraph
        res.callgraph = callgraph.check_program(res.program, diags)
    elif stage == "codegen":
        from . import codegen
        choose_main_stack(res, opts)
        cg = opts.codegen_options(res.main_stack)
        cg.c_fact = lambda kind: c_fact_for(opts, cg, diags, kind)
        res.link_libs = list(res.program.link_libs)
        for e in res.program.externs:
            if e.name not in res.extern_spans:
                res.extern_spans[e.name] = e.span
        phases.begin("cg_irbuild")
        res.ir_text = codegen.generate(res.program, cg)
        res.needs_libm = needs_libm(res.ir_text)
        phases.end()
        raw_path = getattr(opts, "emit_llvm_raw_path", None)
        if raw_path is not None:
            try:
                with open(raw_path, "w", encoding="utf-8") as f:
                    f.write(res.ir_text)
            except OSError as exc:
                diags.error("D001", f"cannot write `{raw_path}`: {exc}", None)
                return
        if getattr(opts, "stop_after", None) == "irbuild":
            return
        phases.begin("cg_emit")
        try:
            res.object_code, raw, res.obj_key = object_for(res.ir_text, cg)
        finally:
            phases.end()
        res.frame_sizes = codegen.charmi_frames(raw)  # by CIR symbol (D-132)
    elif stage == "stack":
        from . import callgraph
        entry = program_entry(res.program)
        g = res.callgraph
        if not isinstance(g, callgraph.CallGraph):
            g = callgraph.build(res.program)
        if entry is not None:
            res.stack_bound = callgraph.check_stack_bounds(g, res.frame_sizes, entry, res.main_stack,
                                                           res.main_stack_how, diags)
        # Each function C calls, against what a C caller leaves (phase 6a, D-336).
        for fn in g.functions:
            if fn.c_abi and not fn.thread_start:
                callgraph.check_stack_bounds(g, res.frame_sizes, fn, callgraph.FOREIGN_STACK,
                                             "a C caller must leave", diags, True)
            # Each thread std.thread starts, against its `stack_size` (phase 6d,
            # D-353), and each fiber std.fiber starts (phase 6i, D-393).
            for size, site, kind in fn.thread_entries:
                if fn.reachable:
                    callgraph.check_stack_bounds(g, res.frame_sizes, fn, size, "given to `spawn`", diags,
                                                 False, site, kind == "fiber")
    elif stage == "link":
        libs = list(res.link_libs)
        if "m" not in libs and res.needs_libm:
            libs.append("m")
        largs = link_args_of(res, opts)
        libc = ""
        ossl = ""
        if opts.target().static:
            if not refused_static_libs(libs, diags):
                return
            libc = static_libc(res, opts, diags)
            if libc == "":
                return
            if unused_crypto(res, libc, opts.target().arch, libs, largs):
                libs = [lib for lib in libs if lib != "crypto"]
            ossl, ok = static_openssl(opts, libc, libs, largs, diags)
            if not ok:
                return
            if not check_static_symbols(res, opts, libc, libs, largs, diags, ossl):
                return
            if uses_c_malloc(opts) and not check_c_malloc_family(res, libc, diags):
                return
        if link(res.object_code, opts.output, libs, opts.target_triple, diags, largs, libc, ossl,
                opts.pie is not False):
            res.exe_path = opts.output
    elif stage == "ir_file":
        from . import codegen
        assert res.ir_text is not None
        codegen.write_ir_file(res.ir_text, opts.codegen_options(res.main_stack))
    elif stage == "object":
        write_object(res.object_code, opts.emit_obj_path, diags)
    else:
        raise ValueError(f"unknown stage {stage!r}")


def link_args_of(res: Result, opts: Options) -> list[str]:
    """``[build] link_args`` of the program's charmi.toml, then the
    ``--link-arg`` flags (phase 6a, D-337).  The dependencies' ``[build]
    link_args`` come after the root's, in graph order (phase 7a, D-424)."""
    out: list[str] = []
    for a in package_link_args_of(res):
        out.append(a)
    for a in opts.link_args:
        out.append(a)
    return out


def package_link_args_of(res: Result) -> list[str]:
    """The link arguments charmi.toml files give: the root's, then the
    dependencies' (a cached build keeps them in ``res.package_link_args``)."""
    from . import project
    if res.cache_hit:
        return list(res.package_link_args)
    out: list[str] = []
    manifest = None
    if res.search is not None:
        manifest = manifest_of(res.search)
    if manifest is not None:
        for a in manifest_link_args(manifest):
            out.append(a)
    if isinstance(res.search, project.SearchPath):
        for a in res.search.dependency_link_args():
            out.append(a)
    return out


def manifest_link_args(manifest: object) -> list[str]:
    from . import project
    if isinstance(manifest, project.Manifest):
        return manifest.link_args
    return []


def write_object(object_code: bytes | None, path: str | None, diags: Diagnostics) -> None:
    """``--emit-obj PATH`` (phase 6a, D-338): the object file, start-up
    included only when the program has `main`; D002 if it cannot be
    written."""
    if object_code is None or path is None:
        return
    try:
        with open(path, "wb") as f:
            f.write(object_code)
    except OSError as exc:
        diags.error("D002", f"cannot write the object file `{path}`: {exc.strerror}", None)


def uses_c_malloc(opts: Options) -> bool:
    """A static build with `--c-malloc=charmi` (phase 7g, D-510): the
    program defines C's malloc family (std.heap.cexport)."""
    if getattr(opts, "c_malloc", None) != "charmi":
        return False
    from . import targets
    try:
        return opts.target().static
    except targets.TargetError:
        return False


def choose_leak_check(res: Result, opts: Options) -> bool | str:
    """`--leak-check` (phase 5f, D-255): the flag, else ``[build]
    leak_check`` of the program's charmi.toml, else off; "all" (phase 7g,
    D-512) checks the C allocator too."""
    if opts.leak_check is not None:
        return opts.leak_check
    manifest = None
    if res.search is not None:
        manifest = manifest_of(res.search)
    if manifest is not None and manifest.leak_check is not None:
        return manifest.leak_check
    return False


def choose_main_stack(res: Result, opts: Options) -> None:
    """The main thread's stack (D-131): ``--main-stack``, else ``[package]
    main-stack`` of the program's charmi.toml, else 8 MiB."""
    if opts.main_stack is not None:
        res.main_stack = opts.main_stack
        res.main_stack_how = "given by `--main-stack`"
        return
    manifest = None
    if res.search is not None:
        manifest = manifest_of(res.search)
    if manifest is not None and manifest.main_stack is not None:
        res.main_stack = manifest.main_stack
        res.main_stack_how = f"of `[package] main-stack` in `{manifest.path}`"
        return
    res.main_stack = DEFAULT_MAIN_STACK
    res.main_stack_how = "of the main thread's default stack (`--main-stack SIZE` changes it)"


def manifest_of(search: object) -> object:
    from . import project
    if isinstance(search, project.SearchPath):
        return search.manifest
    return None


def report_no_main(res: Result, diags: Diagnostics) -> bool:
    """T013 when an executable is built from an entry module without
    `main` (review 5a, decisions D-219): at the module's first `test`
    (with a help naming `charmi0 test`) or at its start, instead of a
    linker error.  False if the error limit was reached."""
    from . import ast
    if not isinstance(res.source, SourceFile):
        return report_driver_error(diags, "T013", "the entry module has no `main` function")
    span = Span(res.source, 0, 0)
    first_test: ast.TestDecl | None = None
    if isinstance(res.module, ast.Module):
        for item in res.module.items:
            if isinstance(item, ast.TestDecl) and first_test is None:
                first_test = item
    label = "no `main` in this module"
    help_text = "add `pub fn main() void { ... }` (or `pub fn main() i32`) to the entry module (decisions D-016)"
    if first_test is not None:
        span = first_test.span
        if first_test.name_span is not None:
            span = first_test.span.to(first_test.name_span)
        label = "this module has tests but no `main`"
        help_text = ("run its tests with `charmi0 test " + res.source.path + "`, or add `pub fn main() void "
                     "{ ... }` (decisions D-016, D-219)")
    try:
        diags.error("T013", "the entry module has no `main` function, so there is no program to build", span,
                    label=label, help=help_text)
    except TooManyErrors:
        return False
    return True


def program_entry(prog: cir.Program | None) -> cir.Function | None:
    """The program's entry point: the test runner ``charmi:test_main`` of a
    test executable (phase 5a, D-215), else ``main``, or None (a library
    module)."""
    if prog is None:
        return None
    if prog.test_main is not None:
        return prog.test_main
    for fn in prog.functions:
        if fn.symbol == "main":
            return fn
    return None


def test_roots(scope: object, how: str) -> list:
    """The test-root modules of the program (phase 5a, decisions D-211):
    "file" -- the entry module; "package" -- the modules of the package's
    own roots and of its ``tests/`` root; "std" -- the standard library's
    modules.  `std`, ``-I`` and ``[source] path`` modules are never roots
    otherwise."""
    from . import resolve
    out: list = []
    if not isinstance(scope, resolve.ModuleScope):
        return out
    if how == "file" or scope.graph is None:
        out.append(scope)
        return out
    for ms in scope.graph.modules:
        kind = ""
        if ms.root is not None:
            kind = ms.root.kind
        if how == "package" and (kind == "package" or kind == "tests"):
            out.append(ms)
        elif how == "std" and kind == "std":
            out.append(ms)
    return out


# ---------------------------------------------------------------------------
# Entry points


def modules_dump(res: Result, opts: Options) -> str:
    """`--dump-modules` (phase 8b, D-482): the module graph resolve built."""
    from . import resolve
    implicit: list[list[str]] = []
    if opts.test_runner:
        implicit.append(["std", "testing"])
    return resolve.format_modules(res.scope, opts.test_files, implicit)


def read_source(path: str, diags: Diagnostics) -> SourceFile | None:
    try:
        text = inputs.read_text(path)
    except (OSError, UnicodeDecodeError) as exc:
        report_driver_error(diags, "D001", f"cannot read input file `{path}`: {exc}")
        return None
    return SourceFile(path, text)


# The stages recurse over the program's nesting (a few Python frames per
# level), so the default limit of 1000 would turn ~160 nested `if`s or a
# ~250-term operator chain into an error.  Python 3.12 keeps Python-to-Python
# calls off the C stack, so a high limit is safe; past it is D003 (D-045).
RECURSION_LIMIT = 100000
RECURSION_TRACE_FRAMES = 25


def compile_file(path: str, opts: Options, diags: Diagnostics) -> Result:
    """Compile ``path``: front end, CIR checks, and (unless ``check_only``)
    codegen to an object file and, if ``opts.output`` is set, linking."""
    if not settle_static(path, opts, diags):
        return Result(path)
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    old_gc = gc.get_threshold()
    tune_collector()
    session = begin_build(path, opts, diags)
    try:
        if session is not None:
            hit = replay_build(path, opts, diags, session.key)
            if hit is not None:
                write_depfile(hit, opts, diags)
                return hit
            session.start_log()
        res = compile_file_stages(path, opts, diags)
    finally:
        inputs.stop()
        sys.setrecursionlimit(old_limit)
        gc.set_threshold(old_gc[0], old_gc[1], old_gc[2])
    if session is not None:
        store_build(session, opts, res, diags)
    write_depfile(res, opts, diags)
    return res


# The cyclic garbage collector's generation-0 threshold while compiling
# (decisions D-253): the compiler makes millions of small objects that
# live for the whole run (tokens, AST, types, HIR, CIR), and with
# Python's default of 700 the collector rescans them so often that it
# costs 15-25% of a large compile.  Nothing in charmi0 relies on prompt
# collection (no finalizers; cycles are freed at the next collection).
GC_THRESHOLD = 100000


def tune_collector() -> None:
    """Collect less often while compiling (``GC_THRESHOLD``); only the
    Python bootstrap has a collector to tune."""
    gc.set_threshold(GC_THRESHOLD, 50, 100)


# ---------------------------------------------------------------------------
# One front end, several back ends (``charmi0 build --variants``)
#
# Nothing before codegen reads the build flags (``opt_level``, ``debug``,
# ``output``, ``emit_llvm_path``), and codegen, the stack check and the
# linker only read the CIR (tests/unit/test_variants.py checks that the
# program is unchanged by codegen at every flag set), so the program can
# be checked once and generated once per flag set.  Each variant gets its
# own copies of the ``Result`` and of the diagnostics, so what it reports
# (and its exit status) is exactly what a compile with only its flags gives.


class Variant:
    """The build flags of one back end: ``opt_level``, ``debug``, the
    executable ``output`` (None: stop after the object file) and
    ``emit_llvm_path``."""

    def __init__(self, opt_level: object = 0, debug: bool = False, output: str | None = None,
                 emit_llvm_path: str | None = None, link_args: list[str] | None = None):
        self.opt_level = opt_level
        self.debug = debug
        self.output = output
        self.emit_llvm_path = emit_llvm_path
        # The set's own `--link-arg`s, after the front end's (phase 6a, D-337).
        self.link_args: list[str] = list(link_args or [])


class FrontEnd:
    """What ``compile_front`` produced: the ``Result`` and ``Diagnostics``
    so far, ``opts``, and ``ok`` (the CIR checkers passed: the back end
    runs)."""

    def __init__(self, res: Result, opts: Options, diags: Diagnostics, ok: bool):
        self.res = res
        self.opts = opts
        self.diags = diags
        self.ok = ok
        # The build cache (phase 7c): the front end's input log (None: no
        # `build` entries for its variants) and how many diagnostics the
        # caller had put into ``diags`` before it ran.
        self.log: inputs.Log | None = None
        self.start = 0


def compile_front(path: str, opts: Options, diags: Diagnostics) -> FrontEnd:
    """The stages of ``compile_file`` up to and including the CIR checkers
    (``opts.check_only`` is ignored); ``compile_variant`` adds a back end."""
    if not settle_static(path, opts, diags):
        return FrontEnd(Result(path), opts, diags, False)
    front_opts = copy.copy(opts)
    front_opts.check_only = True
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    old_gc = gc.get_threshold()
    tune_collector()
    log: inputs.Log | None = None
    start = len(diags.items)
    if opts.use_cache and buildcache.build_enabled() and opts.embed_cache is None:
        log = inputs.start()
    try:
        res = compile_file_stages(path, front_opts, diags)
    finally:
        inputs.stop()
        sys.setrecursionlimit(old_limit)
        gc.set_threshold(old_gc[0], old_gc[1], old_gc[2])
    ok = res.ok
    res.ok = False
    front = FrontEnd(res, opts, diags, ok)
    front.log = log
    front.start = start
    return front


def compile_variant(front: FrontEnd, v: Variant) -> tuple[Result, Diagnostics]:
    """``compile_file(path, opts with v's flags)`` given its front end:
    the back end (codegen, stack, link) on a copy of the front end's result
    and diagnostics.  The front end is left as it was, for the next
    variant."""
    opts = variant_options(front.opts, v)
    diags = copy.copy(front.diags)
    diags.items = list(front.diags.items)
    diags.instance_seen = dict(front.diags.instance_seen)
    res = copy.copy(front.res)
    res.ok = False
    res.ir_text = None
    res.needs_libm = False
    res.object_code = None
    res.exe_path = None
    res.frame_sizes = {}
    res.main_stack = DEFAULT_MAIN_STACK
    res.main_stack_how = "of the main thread's default stack"
    res.stack_bound = 0
    res.cache_mark = -1
    res.obj_key = ""
    res.link_libs = []
    res.dep_files = None
    session = None
    if front.log is not None:
        session = begin_build(front.res.path, opts, None)
    if not front.ok:
        if session is not None:
            session.log = front.log
            session.start = front.start
            store_build(session, opts, res, diags)
        return res, diags
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    old_gc = gc.get_threshold()
    tune_collector()
    try:
        finish_backend(res, opts, diags)
    finally:
        sys.setrecursionlimit(old_limit)
        gc.set_threshold(old_gc[0], old_gc[1], old_gc[2])
    if session is not None:
        session.log = front.log
        session.start = front.start
        store_build(session, opts, res, diags)
    write_depfile(res, opts, diags)
    return res, diags


def variant_options(front: Options, v: "Variant") -> Options:
    """The options of the compile that ``v``'s flags give on top of the front
    end's (``compile_variant``)."""
    opts = copy.copy(front)
    opts.check_only = False
    opts.opt_level = v.opt_level
    opts.debug = v.debug
    opts.output = v.output
    opts.emit_llvm_path = v.emit_llvm_path
    opts.link_args = list(front.link_args) + v.link_args
    return opts


def cached_variant(path: str, front_opts: Options, v: "Variant", diags: Diagnostics) -> tuple[Result, Diagnostics] | None:
    """The result of ``compile_variant`` for the front end ``compile_front(path,
    front_opts, ...)`` would give, from the build cache without running
    the front end (phase 7c), or None: ``diags`` holds the diagnostics the
    caller started with, which the result's come after."""
    if not settle_static(path, front_opts, Diagnostics()):
        return None  # the front end reports it
    opts = variant_options(front_opts, v)
    if not (opts.use_cache and buildcache.build_enabled()) or opts.embed_cache is not None or opts.front_only:
        return None
    key = buildcache.build_key(path, opts)
    if key is None:
        return None
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    try:
        res = replay_build(path, opts, diags, key)
    finally:
        sys.setrecursionlimit(old_limit)
    if res is None:
        return None
    write_depfile(res, opts, diags)
    return res, diags


def compile_file_stages(path: str, opts: Options, diags: Diagnostics) -> Result:
    res = Result(path)
    if not run_stage("project", res, opts, diags):
        return res
    res.source = read_source(path, diags)
    if res.source is None:
        return res
    if opts.dump == "tokens":
        res.ok = run_stage("lex", res, opts, diags)
        return res
    if opts.dump != "":
        # The dumps (phase 8b, D-482) show what the stage made despite its
        # errors, unless the error limit stopped it.
        parsed = run_stage("parse", res, opts, diags)
        if opts.dump == "ast":
            if res.module is not None and not res.aborted:
                from . import parser
                res.dump = parser.dump(res.module, True) + "\n"
            res.ok = parsed
            return res
        if not parsed:
            return res
        resolved = run_stage("resolve", res, opts, diags)
        if opts.dump == "hir":
            # Through sema (phase 8g, D-680): the HIR sema made, despite its
            # errors unless the error limit stopped it.
            if not resolved:
                return res
            checked = run_stage("sema", res, opts, diags)
            if res.hprog is not None and not res.aborted:
                from . import hir
                res.dump = hir.format_program(res.hprog)
            res.ok = checked and not diags.has_errors
            return res
        if res.scope is not None and not res.aborted:
            res.dump = modules_dump(res, opts)
        res.ok = resolved
        return res
    for stage in ("parse", "resolve"):
        if not run_stage(stage, res, opts, diags):
            return res
    first_sema_item = len(diags.items)
    sema_ok = run_stage("sema", res, opts, diags)
    if opts.front_only:
        res.ok = sema_ok and not diags.has_errors
        return res
    if not sema_ok:
        if res.aborted or not only_obligation_errors(diags, first_sema_item):
            return res
        if res.hprog is not None and not res.hprog.lowerable:
            return res  # an error was left to one of its P005s (D-119)
    if not run_stage("lower", res, opts, diags):
        return res
    if opts.dump_cir_lowered and res.program is not None:
        from . import cir
        res.dump += cir.format_program(res.program)
    return check_and_finish(res, opts, diags, sema_ok)


# No-panic obligation codes that sema reports when it folds constants (two
# constant operands, a constant zero divisor or out-of-range shift amount;
# decisions D-114; a constant index or constant slice bounds past an array's
# end, D-119); the range analysis on CIR reports all the others (and P008).
# They do not stop lowering and the CIR checkers (decisions D-044).  Nor does
# C003, which sema reports for a pre-check function only (phase 4b,
# decisions D-148): the program's HIR is complete, and the other pre-check
# functions are still checked on CIR.
OBLIGATION_CODES = ("P001", "P002", "P003", "P004", "P005", "C003")


def only_obligation_errors(diags: Diagnostics, first: int) -> bool:
    """True iff every error reported since ``diags.items[first]`` is one of
    ``OBLIGATION_CODES`` (so sema's HIR is complete and well typed)."""
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.severity == "error" and d.code not in OBLIGATION_CODES:
            return False
        i += 1
    return True


def compile_program(prog: cir.Program, opts: Options, diags: Diagnostics,
                    path: str = "<cir>") -> Result:
    """Compile a ready CIR program (built by hand in unit tests): the CIR
    checkers, then (unless ``check_only``) codegen and, if ``opts.output``
    is set, linking."""
    res = Result(path)
    res.program = prog
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    try:
        return check_and_finish(res, opts, diags)
    finally:
        sys.setrecursionlimit(old_limit)


def check_and_finish(res: Result, opts: Options, diags: Diagnostics,
                     front_ok: bool = True) -> Result:
    """Run the four CIR checkers, then (if everything passed and not
    ``check_only``) the back end.  ``front_ok`` is False when sema reported
    obligation errors (D-044): the checkers still run, nothing is generated."""
    # The CIR checkers always run once lowering succeeded; no code is
    # generated for a program any of them rejected.  The range analysis
    # also marks the proven operations codegen relies on (D-117).  Their
    # results per function come from the build cache's `check` namespace
    # when it has them (phase 7c, D-446).
    from . import checkcache
    res.check_cache = checkcache.session_for(res.path, opts)
    try:
        lin_ok = run_stage("linearity", res, opts, diags)
        if res.aborted:
            return res
        borrow_ok = run_stage("borrow", res, opts, diags)
        if res.aborted:
            return res
        ranges_ok = run_stage("ranges", res, opts, diags)
        if res.aborted:
            return res
    finally:
        if res.check_cache is not None:
            phases.begin("check_store")
            res.check_cache.finish()
            phases.end()
            res.check_cache = None
    calls_ok = run_stage("callgraph", res, opts, diags)
    if not (front_ok and lin_ok and borrow_ok and ranges_ok and calls_ok):
        return res
    if opts.check_only:
        res.ok = True
        res.cache_mark = len(diags.items)
        return res
    return finish_backend(res, opts, diags)


def finish_backend(res: Result, opts: Options, diags: Diagnostics) -> Result:
    if opts.output is not None and res.program is not None and program_entry(res.program) is None:
        if not report_no_main(res, diags):
            res.aborted = True
        return res
    if not run_stage("codegen", res, opts, diags):
        return res
    if getattr(opts, "stop_after", None) == "irbuild":
        res.ok = diags.error_count() == 0
        return res
    if not run_stage("stack", res, opts, diags):
        return res
    res.cache_mark = len(diags.items)  # what the build cache keeps ends here (phase 7c)
    if opts.emit_obj_path is not None:
        if not run_stage("object", res, opts, diags) or diags.error_count() > 0:
            return res
    if opts.output is not None:
        if not run_stage("link", res, opts, diags):
            return res
    res.ok = True
    return res


# ---------------------------------------------------------------------------
# The build cache (phase 7c, decisions D-440..; docs/internals.md "Build
# cache", spec 8.7)
#
# Two namespaces are used here.  ``obj``: the object LLVM makes from an IR
# text (``object_for``), whatever front end produced the text.  ``build``: a
# whole compile -- what it reported and what the back end needs to finish --
# valid while the input log of the compile (inputs.py) replays unchanged.


class CachedTest:
    """A test of a cached build: the two names the runner prints."""

    def __init__(self, name: str, module: str):
        self.name = name
        self.module = module


class CachedProgram:
    """What ``charmi0 test`` needs of a cached build's ``HProgram``."""

    def __init__(self, tests: list[CachedTest]):
        self.tests = tests


# Diagnostics that make a compile uncacheable: an internal error, a file
# that could not be read, an LLVM failure, the recursion limit.
UNCACHEABLE_CODES = ("I001", "D001", "D002", "D003")


class BuildSession:
    """One compile that may store a ``build`` entry: its key, the number of
    diagnostics the caller had before it, and the input log."""

    def __init__(self, key: str, start: int):
        self.key = key
        self.start = start
        self.log: inputs.Log | None = None

    def start_log(self) -> None:
        self.log = inputs.start()


def begin_build(path: str, opts: Options, diags: Diagnostics | None) -> BuildSession | None:
    """A session for compiling ``path`` with ``opts`` if the compile uses the
    ``build`` namespace, else None."""
    if not opts.use_cache or not buildcache.build_enabled() or opts.embed_cache is not None or opts.front_only:
        return None
    key = buildcache.build_key(path, opts)
    if key is None:
        return None
    start = 0
    if diags is not None:
        start = len(diags.items)
    return BuildSession(key, start)


def wants_object(opts: Options) -> bool:
    return opts.output is not None or opts.emit_obj_path is not None or opts.emit_llvm_path is not None


def valid_build_entry(entry: object) -> bool:
    if not isinstance(entry, dict):
        return False
    for name in ("inputs", "diags", "ok", "aborted", "obj_key", "link_libs", "package_link_args", "dep_files",
                 "tests", "needs_libm", "frame_sizes", "main_stack", "main_stack_how", "stack_bound",
                 "extern_spans"):
        if name not in entry:
            return False
    return isinstance(entry["inputs"], list) and isinstance(entry["diags"], list)


def replay_build(path: str, opts: Options, diags: Diagnostics, key: str) -> Result | None:
    """The result of compiling ``path`` from the ``build`` entry ``key``, if
    it is there and every input of its log is unchanged (the diagnostics
    are appended to ``diags``; the executable, ``--emit-obj`` and
    ``--emit-llvm`` files are written as a compile writes them), else
    None."""
    entry = buildcache.load_quiet("build", key)
    if not valid_build_entry(entry):
        phases.count("build_misses", 1)
        return None
    assert isinstance(entry, dict)
    if not inputs.replay(entry["inputs"]):
        phases.count("build_misses", 1)
        return None
    obj: dict | None = None
    if entry["ok"] and not opts.check_only and wants_object(opts):
        obj = load_object(entry["obj_key"])
        if obj is None:
            phases.count("build_misses", 1)
            return None
    phases.count("build_hits", 1)
    res = Result(path)
    res.cache_hit = True
    for d in entry["diags"]:
        diags.items.append(d)
    res.marked = len(diags.items)
    res.aborted = entry["aborted"] is True
    res.link_libs = list(entry["link_libs"])
    res.package_link_args = list(entry["package_link_args"])
    res.dep_files = entry["dep_files"]
    res.needs_libm = entry["needs_libm"] is True
    res.frame_sizes = dict(entry["frame_sizes"])
    res.main_stack = entry["main_stack"]
    res.main_stack_how = entry["main_stack_how"]
    res.stack_bound = entry["stack_bound"]
    res.extern_spans = dict(entry["extern_spans"])
    tests = entry["tests"]
    if tests is not None:
        res.hprog = CachedProgram([CachedTest(t[0], t[1]) for t in tests])
    if not entry["ok"]:
        return res
    if opts.check_only:
        res.ok = True
        return res
    if obj is not None:
        res.object_code = zlib.decompress(obj["object"])
        res.ir_text = zlib.decompress(obj["ir"]).decode("utf-8")
        for text in obj["leftover"]:
            sys.stderr.write(text)
            sys.stderr.flush()
        if opts.emit_llvm_path is not None:
            if not run_stage("ir_file", res, opts, diags):
                return res
    if opts.emit_obj_path is not None:
        if not run_stage("object", res, opts, diags) or diags.error_count() > 0:
            return res
    if opts.output is not None:
        if not run_stage("link", res, opts, diags):
            return res
    res.ok = True
    return res


def load_object(key: object) -> dict | None:
    """The ``obj`` entry ``key``, or None."""
    if not isinstance(key, str) or key == "":
        return None
    got = buildcache.load_quiet("obj", key)
    if not isinstance(got, dict):
        return None
    for name in ("object", "ir", "frames", "leftover"):
        if name not in got:
            return None
    return got


def store_build(session: BuildSession, opts: Options, res: Result, diags: Diagnostics) -> None:
    """Store the ``build`` entry of the compile that just ended, if it ended
    where the cache can replay it: every stage it started finished (no
    internal error, unreadable file, LLVM failure, ``KeyboardInterrupt``),
    and its input log is stable."""
    log = session.log
    if log is None or not log.usable():
        return
    ok = res.cache_mark >= 0
    mark = res.cache_mark if ok else len(diags.items)
    kept = diags.items[session.start:mark]
    has_error = False
    for d in kept:
        if d.code in UNCACHEABLE_CODES:
            return
        if d.severity == "error":
            has_error = True
    if not ok and not has_error:
        return
    obj_key = ""
    if ok and not opts.check_only:
        if res.obj_key == "" or res.object_code is None:
            return
        obj_key = res.obj_key
    tests: list[tuple[str, str]] | None = None
    dep_files: list[str] | None = None
    if ok:
        from . import hir
        if isinstance(res.hprog, hir.HProgram) and opts.tests:
            tests = []
            for t in res.hprog.tests:
                tests.append((t.name, t.module))
        inputs.resume(log)  # the lock's presence is an input of the list
        try:
            dep_files = build_inputs(res)
        finally:
            inputs.stop()
    entry = {
        "inputs": log.items(),
        "diags": kept,
        "ok": ok,
        "aborted": res.aborted,
        "obj_key": obj_key,
        "link_libs": list(res.link_libs),
        "package_link_args": package_link_args_of(res) if ok else [],
        "dep_files": dep_files,
        "tests": tests,
        "needs_libm": res.needs_libm,
        "frame_sizes": dict(res.frame_sizes),
        "main_stack": res.main_stack,
        "main_stack_how": res.main_stack_how,
        "stack_bound": res.stack_bound,
        "extern_spans": dict(res.extern_spans),
    }
    buildcache.store("build", session.key, entry)


def object_for(ir_text: str, cg: "codegen.Options") -> tuple[bytes, dict[str, int], str]:
    """The object file for the IR text ``ir_text`` and LLVM's frame sizes
    (by LLVM name) and the ``obj`` key ("" without the cache), from the
    ``obj`` namespace when it is there; writes ``cg.emit_llvm_path``
    either way."""
    from . import codegen
    key = ""
    if buildcache.enabled() and buildcache.namespace_enabled("obj"):
        key = buildcache.obj_key(ir_text, cg)
        got = load_object(key)
        if got is None:
            phases.count("obj_misses", 1)
        else:
            phases.count("obj_hits", 1)
            codegen.write_ir_file(ir_text, cg)
            for text in got["leftover"]:
                sys.stderr.write(text)
                sys.stderr.flush()
            return zlib.decompress(got["object"]), dict(got["frames"]), key
    raw: dict[str, int] = {}
    leftover: list[str] = []
    obj = codegen.emit_object(ir_text, cg, raw, leftover)
    for text in leftover:
        sys.stderr.write(text)
        sys.stderr.flush()
    if key != "":
        buildcache.store("obj", key, {"object": zlib.compress(obj, 1), "frames": raw, "leftover": leftover,
                                      "ir": zlib.compress(ir_text.encode("utf-8"), 1)})
    return obj, raw, key


# ---------------------------------------------------------------------------
# Build inputs (``--emit-deps``, phase 4d, decisions D-166)


def build_inputs(res: Result) -> list[str]:
    """Every file the compile read, as printed: each module of the program
    (the standard library's too), the package's ``charmi.toml`` and every
    file ``@embed_file`` embedded; sorted, without duplicates."""
    from . import hir
    from . import project
    from . import resolve
    if res.dep_files is not None:
        return list(res.dep_files)
    deps: list[str] = []
    if isinstance(res.scope, resolve.ModuleScope) and res.scope.graph is not None:
        for ms in res.scope.graph.modules:
            deps.append(ms.path)
    elif res.source is not None:
        deps.append(res.source.path)
    manifest = manifest_of(res.search)
    if manifest is not None:
        deps.append(manifest.path)
        lock = os.path.join(manifest.dir, "charmi.lock")
        if inputs.isfile(lock):
            deps.append(lock)
    if isinstance(res.search, project.SearchPath):
        for pkg in res.search.packages:
            if pkg.manifest is not None:
                deps.append(pkg.manifest.path)
    if isinstance(res.hprog, hir.HProgram):
        for entry in res.hprog.embedded_files:
            deps.append(entry[0])
    out = sorted(set(deps))
    return out


def write_depfile(res: Result, opts: Options, diags: Diagnostics) -> bool:
    """Write ``opts.emit_deps_path`` (atomically) once the compile
    succeeded; D002 when it cannot be written (D-166)."""
    from . import embed
    path = opts.emit_deps_path
    if path is None or not res.ok:
        return True
    target = opts.output
    if target is None:
        target = res.path
    try:
        text = embed.depfile_text(target, build_inputs(res))
    except ValueError as exc:
        # A path with no Make spelling (a newline; D-169): no depfile at all,
        # never a wrong one.
        res.ok = False
        report_driver_error(diags, "D002", f"cannot write the dependency file `{embed.show(path)}`: {exc}")
        return False
    try:
        embed.write_atomic(path, text)
    except (OSError, ValueError) as exc:
        res.ok = False
        report_driver_error(diags, "D002", f"cannot write the dependency file `{embed.show(path)}`: {exc}")
        return False
    return True


# ---------------------------------------------------------------------------
# Linking


def linker_command() -> list[str]:
    """``$CC`` if set, else ``clang`` if on PATH, else ``cc``."""
    cc = os.environ.get("CC", "").strip()
    if cc:
        return shlex.split(cc)
    if shutil.which("clang") is not None:
        return ["clang"]
    return ["cc"]


# LLVM intrinsics that the backend may expand into libm calls (`roundf`,
# `fmaf`, `floor`, ...) when the CPU has no instruction for them: a float
# vector method needs no import (spec 3.6), so the driver links libm itself
# when the program uses one (decisions D-329).
LIBM_INTRINSICS = ("floor", "ceil", "trunc", "round", "roundeven", "fma", "rint", "nearbyint")


def needs_libm(ir_text: str) -> bool:
    """llvmlite spells the declarations `@"llvm.round.v4f32"`, LLVM's printer
    `@llvm.round.v4f32`."""
    for name in LIBM_INTRINSICS:
        if "@\"llvm." + name + "." in ir_text or "@llvm." + name + "." in ir_text:
            return True
    return False


def link(object_code: bytes, output: str, libs: list[str], triple: str | None,
         diags: Diagnostics, link_args: list[str] | None = None, libc_dir: str = "", openssl_dir: str = "",
         pie: bool = True) -> bool:
    """Link one object file into the executable ``output``: the object,
    then ``link_args`` (`[build] link_args`, `--link-arg`; phase 6a, D-337),
    then ``-l`` for each `@link` library.  D002 on failure, with the
    linker's output in a note (``TooManyErrors`` propagates).  A non-empty
    ``libc_dir`` makes it a static link against that LLVM-libc directory
    (``staticlink.static_link_command``, phase 7d, D-448); D012 when the
    C compiler is not clang or a `@link` library cannot be linked
    statically.  ``pie`` False (`--no-pie`, phase 7f, D-503) links a
    non-PIE executable: 7d's ``ET_EXEC`` for a static build, ``-no-pie``
    for a dynamic Linux one (macOS executables are always PIE)."""
    if os.path.isdir(output):
        diags.error("D002", f"cannot write the executable `{output}`: it is a directory", None,
                    notes=["choose another output path with `-o PATH` (or another `[package] name`)"])
        return False
    if output.startswith("-"):
        output = os.path.join(".", output)  # never an option of the linker
    tmpdir = tempfile.mkdtemp(prefix="charmi0-")
    try:
        obj_path = os.path.join(tmpdir, "main.o")
        with open(obj_path, "wb") as f:
            f.write(object_code)
        cmd = linker_command()
        if libc_dir != "":
            return static_link(cmd, obj_path, output, libs, triple, diags, link_args or [], libc_dir, openssl_dir,
                               pie)
        if triple and "clang" in os.path.basename(cmd[0]):
            cmd.append("--target=" + triple)
        if triple and targets.os_of_triple(triple) == "macos":
            # Every darwin build targets macOS 11 (phase 6h, decisions D-383).
            cmd.append("-mmacosx-version-min=" + targets.MACOS_MIN)
        cmd.append(obj_path)
        cmd.append("-o")
        cmd.append(output)
        cmd.append("-pthread")  # the start-up runs `main` on a thread (decisions D-132)
        # Every symbol is bound at load on Linux (phase 6i, D-393): lazy
        # binding would run the dynamic linker's resolver -- kilobytes of
        # saved vector state -- on whatever stack makes the first call, a
        # fiber's too, beyond the `@stack_hint`s of std's I/O calls.  (macOS
        # gets no flag: zig's Mach-O linker refuses `-bind_at_load`, D-393.)
        if targets.os_of_triple(triple or targets.host_triple_guess()) != "macos":
            cmd.append("-Wl,-z,now")
            if not pie:
                cmd.append("-no-pie")  # the toolchain's default is PIE (D-503)
        if link_args is not None:
            for a in link_args:
                cmd.append(a)
        if "crypto" in libs and targets.os_of_triple(triple or targets.host_triple_guess()) == "macos":
            d = macos_openssl_libdir(link_args or [])
            if d != "":
                cmd.append("-L" + d)
        for lib in libs:
            cmd.append("-l" + lib)
        try:
            proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
        except OSError as exc:
            diags.error("D002", f"cannot run linker `{cmd[0]}`: {exc}", None,
                        notes=["command: " + shlex.join(cmd)])
            return False
        if proc.returncode != 0:
            notes = ["command: " + shlex.join(cmd)]
            if proc.stdout.strip():
                notes.append("linker output:\n" + proc.stdout.rstrip())
            hint = cross_link_hint(triple)
            if hint != "":
                notes.append(hint)
            help_text = None
            if "crypto" in libs and ("'crypto'" in proc.stdout or "-lcrypto" in proc.stdout):
                help_text = ("install OpenSSL 3 (macOS: `brew install openssl@3`; Debian: `apt install libssl-dev`), "
                             "or name its library directory with `$CHARMI0_OPENSSL_LIBDIR` or `--link-arg=-LDIR` "
                             "(decisions D-515)")
            diags.error("D002", f"linking failed (exit status {proc.returncode})", None, notes=notes,
                        help=help_text)
            return False
        return True
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


LIBCRYPTO_NAMES = ("libcrypto.dylib", "libcrypto.tbd", "libcrypto.a")
# Keg-only Homebrew OpenSSL (Apple Silicon, then Intel), then MacPorts.
MACOS_OPENSSL_PREFIXES = ("/opt/homebrew/opt/openssl@3", "/usr/local/opt/openssl@3",
                          "/opt/homebrew/opt/openssl", "/usr/local/opt/openssl", "/opt/local")


def has_libcrypto(d: str, isfile=os.path.isfile) -> bool:
    for n in LIBCRYPTO_NAMES:
        if isfile(os.path.join(d, n)):
            return True
    return False


def macos_openssl_libdir(link_args: list[str], isfile=os.path.isfile, env=None, pkg_config=None) -> str:
    """The directory of libcrypto for a dynamic macOS link of a
    `@link("crypto")` program, or "" (decisions D-515): none when a ``-L``
    of ``link_args`` already has it (the override: `--link-arg -L...`,
    `[build] link_args`); else ``$CHARMI0_OPENSSL_LIBDIR``; else
    ``pkg-config --variable=libdir libcrypto``; else ``$HOMEBREW_PREFIX/opt/openssl@3/lib``
    and the usual Homebrew and MacPorts prefixes.  Homebrew's openssl@3 is
    keg-only, so the system linker never searches it, and macOS ships no
    linkable libcrypto of its own."""
    if env is None:
        env = os.environ
    for a in link_args:
        if a.startswith("-L") and has_libcrypto(a[2:], isfile):
            return ""
    explicit = env.get("CHARMI0_OPENSSL_LIBDIR", "").strip()
    if explicit != "":
        return explicit
    if pkg_config is None:
        pkg_config = pkg_config_libdir
    d = pkg_config("libcrypto")
    if d != "" and has_libcrypto(d, isfile):
        return d
    prefixes: list[str] = []
    brew = env.get("HOMEBREW_PREFIX", "").strip()
    if brew != "":
        prefixes.append(os.path.join(brew, "opt", "openssl@3"))
    for p in MACOS_OPENSSL_PREFIXES:
        prefixes.append(p)
    for p in prefixes:
        d = os.path.join(p, "lib")
        if has_libcrypto(d, isfile):
            return d
    return ""


def pkg_config_libdir(name: str) -> str:
    """``pkg-config --variable=libdir NAME``, or "" without pkg-config or
    the package."""
    exe = shutil.which("pkg-config")
    if exe is None:
        return ""
    try:
        proc = subprocess.run([exe, "--variable=libdir", name], stdout=subprocess.PIPE,
                              stderr=subprocess.DEVNULL, text=True, timeout=10)
    except (OSError, subprocess.SubprocessError):
        return ""
    if proc.returncode != 0:
        return ""
    return proc.stdout.strip()


def static_link(cc: list[str], obj_path: str, output: str, libs: list[str], triple: str | None,
                diags: Diagnostics, link_args: list[str], libc_dir: str, openssl_dir: str = "",
                pie: bool = True) -> bool:
    """The static link of ``link`` (phase 7d, decisions D-448): a static-PIE
    with the self-relocation entry written next to the object, checked
    after the link (phase 7f, D-501, D-504), or with ``pie`` False 7d's
    non-PIE ``ET_EXEC``."""
    from . import staticlink
    t = triple if triple else targets.static_triple(targets.host_triple_guess())
    arch = targets.arch_of_triple(t)
    if not staticlink.is_clang(cc):
        diags.error("D012", f"static builds need clang, but the C compiler is `{shlex.join(cc)}`", None,
                    notes=["a static link passes clang's `-static -nostdlib -nostartfiles` and the crt files of "
                           "LLVM-libc; set `CC` to clang (or `zig cc -target ...`) or unset it (decisions D-448)"])
        return False
    if not refused_static_libs(libs, diags):
        return False
    stub = ""
    if pie:
        from . import codegen
        stub = os.path.join(os.path.dirname(obj_path), "rstart.o")
        with open(stub, "wb") as f:
            f.write(codegen.self_relocation_object(t))
    cmd = staticlink.static_link_command(cc, libc_dir, t, arch, obj_path, output, link_args, libs, openssl_dir,
                                         stub)
    try:
        proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True)
    except OSError as exc:
        diags.error("D002", f"cannot run linker `{cmd[0]}`: {exc}", None, notes=["command: " + shlex.join(cmd)])
        return False
    if proc.returncode != 0:
        notes = ["command: " + shlex.join(cmd)]
        if proc.stdout.strip():
            notes.append("linker output:\n" + proc.stdout.rstrip())
        hint = cross_link_hint(t)
        if hint != "":
            notes.append(hint)
        help_text = None
        if pie and ("-fPIE" in proc.stdout or "-fPIC" in proc.stdout or "PIE object" in proc.stdout):
            help_text = ("this input is not position-independent; rebuild it with `-fPIE` or build with "
                         "`--no-pie` (decisions D-504)")
        dup = duplicate_malloc(proc.stdout)
        if dup != "" and dup in staticlink.file_symbols(obj_path)[0]:
            help_text = ("`--c-malloc=charmi` already defines the malloc family (`" + dup + "`); drop the C "
                         "definition or use `--c-malloc=scudo` (decisions D-511)")
        diags.error("D002", f"linking failed (exit status {proc.returncode})", None, notes=notes, help=help_text)
        return False
    if pie:
        why = staticlink.check_static_pie(output, arch)
        if why != "":
            try:
                os.unlink(output)
            except OSError:
                pass
            msg = ("the static-pie executable " + why if why.startswith("needs ")
                   else "the static-pie link did not give a static-pie executable: " + why)
            inputs = [a for a in link_args if not a.startswith("-")]
            notes = ["command: " + shlex.join(cmd),
                     "the self-relocation entry applies only `RELATIVE` relocations (decisions D-501, D-504)"]
            if len(inputs) > 0:
                notes.append("the link's own inputs besides the program: " + ", ".join(inputs))
            diags.error("D012", msg, None, notes=notes, help="build with `--no-pie`")
            return False
    return True


def duplicate_malloc(linker_output: str) -> str:
    """The malloc-family function a link reports defined twice ("" when
    none): with `--c-malloc=charmi`, a C input defining it collides with
    std.heap.cexport (phase 7g, D-511).  GNU ld says "multiple definition of
    `malloc'", ld.lld "duplicate symbol: malloc"."""
    from . import staticlink
    for line in linker_output.splitlines():
        for name in staticlink.C_MALLOC_FAMILY:
            if ("multiple definition of `" + name + "'" in line or "multiple definition of '" + name + "'" in line
                    or line.rstrip().endswith("duplicate symbol: " + name)):
                return name
    return ""


def cross_link_hint(triple: str | None) -> str:
    """The note of a failed cross link with the default linker: how to set
    ``$CC`` for the target (D-386), or "" for a native build or a set
    ``$CC``."""
    if not triple or os.environ.get("CC", "").strip() != "":
        return ""
    t = targets.parse_triple(triple)
    host = targets.parse_triple(targets.host_triple_guess())
    if t.arch == host.arch and t.os == host.os:
        return ""
    zig = ""
    more = ""
    static = t.env == targets.STATIC_ENV
    if t.os == "macos" and t.arch == "aarch64":
        zig = "zig cc -target aarch64-macos"
    elif t.os == "linux" and t.arch == "aarch64" and static:
        zig = "zig cc -target aarch64-linux-none"  # its lld; the libc is LLVM-libc's libc.a (D-455)
    elif t.os == "linux" and t.arch == "aarch64":
        zig = "zig cc -target aarch64-linux-gnu.2.35"
        more = " (or build static with `--static`, which links LLVM-libc; decisions D-448)"
    elif t.os == "linux" and t.arch == "x86_64" and static:
        zig = "zig cc -target x86_64-linux-none"
    elif t.os == "linux" and t.arch == "x86_64":
        zig = "zig cc -target x86_64-linux-gnu"
    if zig == "":
        return ""
    return ("a cross build links with the C compiler in `$CC`; for `" + triple + "` set, for example, `CC=\""
            + zig + "\"`" + more)


def run_executable(exe: str, args: list[str]) -> int:
    """Run ``exe`` with inherited stdin/stdout/stderr; return its exit status
    (128 + N if it was killed by signal N, like a shell)."""
    proc = subprocess.run([exe] + args)
    if proc.returncode < 0:
        return 128 - proc.returncode
    return proc.returncode
