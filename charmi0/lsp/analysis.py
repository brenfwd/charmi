"""Run the charmi0 front end and CIR checkers on an in-memory document.

The pipeline and its stop rules mirror ``driver.compile_file_stages`` (the
diagnostics a user sees in the editor are exactly those of
``charmi0 check FILE``)::

    parse -> resolve -> sema -> [lower -> linearity + borrow + ranges + callgraph]

* the published diagnostics stop after the first stage that reported errors;
  lowering runs only if sema reported nothing but the no-panic obligations
  P001-P005 (decisions D-044, D-119), and then the four CIR checkers run
  (linearity, borrow, the range analysis, phase 3a, and the recursion
  check P006 on the call graph, phase 3d; the stack bound P007 needs code
  generation, which ``charmi0 check`` does not run either);
* at most ``diagnostics.MAX_ERRORS`` errors are published (the driver aborts
  there);
* a Python exception inside a stage is reported as ``I001`` (with the
  innermost ``TRACE_FRAMES`` frames of the traceback in a note) and logged;
  ``RecursionError`` is ``D003`` with the innermost ``RECURSION_TRACE_FRAMES``
  frames, like the driver (decisions D-045) -- the server never dies because
  the compiler did, and a 100000-frame traceback is never formatted.

Packages (phase 2.1, spec 7.6): the document is analyzed within the package
around it -- resolve finds the ``charmi.toml`` above it and uses its source
roots -- as the root of the analysis.  It is the program's entry point (its
``main`` is checked) only if it is the package's entry module (``[package]
main``, default ``main``) or is not in a package; any other module of a
package is analyzed like a library module (``entry_main`` False).  The
texts of the other open documents replace their files (``overlay``), so a
document sees its imports' unsaved edits.

Dependencies (phase 7a, decisions D-424): the package's ``[dependencies]``
are read from ``charmi.lock`` and the package cache, offline and read-only
(``project.search_path_with_deps``); D008 / D009 are published on the
document like any resolve error.  A document that lies in a dependency of an
enclosing package (a path dependency in the workspace) is analyzed in that
package's graph, in the dependency's own view and as a library module; a
document in a package of the cache (``.charmi-pkg``) is analyzed on its own
with D009 suppressed (its git dependencies have no lock of their own).
``Analysis.package_files`` lists the real paths the server watches for it:
the manifests, the lock and the dependencies' modules.

Embedded files (phase 4d, ``@embed_file``, decisions D-167, D-169) are
always read from disk, never from the overlay, so the editor shows what
``charmi0 check`` reports after a save; ``files`` (the server's
``embed.FileCache``) keeps their bytes between analyses while the opened
file's (device, inode, ``st_mtime_ns``, ``st_ctime_ns``, ``st_size``) are
unchanged, and ``Analysis.embedded`` lists the real path of every file the
analysis asked for (failed ones too), which the server watches.  An
``untitled:`` document has no directory, so its ``@embed_file`` calls are
C004 (``EmbedSession.unsaved``).

For the editor features (hover, definition, completion) the AST and HIR are
wanted even when a stage reported errors: after a syntax error the parser has
recovered (broken items/statements are dropped), so resolve + sema still run
on the recovered AST, into a *scratch* diagnostics sink whose errors are not
published (they would be cascades the CLI never shows).

The compiler is consumed only through the stage APIs of docs/internals.md
(``parser.parse``, ``resolve.resolve``, ``sema.check``,
``lower.lower_program``, ``linearity.check_program``,
``borrow.check_program``, ``ranges.check_program``,
``callgraph.check_program``) and the
``ast``/``hir``/``diagnostics`` data
structures.  Compiler modules are imported lazily inside the guarded stage, so
a compiler module that fails to import (it is being edited) is an I001
diagnostic too, not a dead server.
"""

from __future__ import annotations

import contextlib
import os
import sys
import time
import traceback

from .. import diagnostics as D
from .documents import is_unsaved_path

# Overall cap on errors a single stage may report before it is stopped (the
# driver stops at diagnostics.MAX_ERRORS; the LSP lets stages run a little
# further so the recovered AST/HIR stay available, and truncates afterwards).
HARD_ERROR_CAP = 1000

OBLIGATION_CODES_DEFAULT = ("P001", "P002", "P003", "P004", "P005")

# Same limit as the driver (decisions D-045): the stages, and the LSP's own
# AST walk (index.py), recurse over the program's nesting.
RECURSION_LIMIT = 100000
RECURSION_TRACE_FRAMES = 25  # innermost frames kept for D003 (as the driver)
TRACE_FRAMES = 100  # innermost frames kept for I001


@contextlib.contextmanager
def deep_recursion():
    """Raise Python's recursion limit to ``RECURSION_LIMIT`` for the block.
    Python 3.12 keeps Python-to-Python calls off the C stack, so this is
    safe; going past it is a ``RecursionError`` the callers handle."""
    old_limit = sys.getrecursionlimit()
    if old_limit < RECURSION_LIMIT:
        sys.setrecursionlimit(RECURSION_LIMIT)
    try:
        yield
    finally:
        sys.setrecursionlimit(old_limit)

# Test hook: CHARMI_LSP_INJECT_FAULT=<stage> raises inside that stage, to
# exercise the I001 path end to end (tests/lsp); <stage>:recursion recurses
# until a RecursionError instead (the D003 path).
FAULT_ENV = "CHARMI_LSP_INJECT_FAULT"


class LspDiagnostics(D.Diagnostics):
    """A ``Diagnostics`` sink that does not abort at ``MAX_ERRORS``.

    ``error`` forwards everything to the real sink (new parameters added by
    later phases pass through); ``TooManyErrors`` is swallowed until
    ``HARD_ERROR_CAP`` so the stage finishes and its output stays usable.
    """

    def error(self, *args, **kwargs):  # type: ignore[override]
        try:
            return super().error(*args, **kwargs)
        except D.TooManyErrors:
            if self.error_count() >= HARD_ERROR_CAP:
                raise
            return self.items[len(self.items) - 1]


class StageFailure:
    def __init__(self, stage: str, exc: BaseException, tb: str):
        self.stage = stage
        self.exc = exc
        self.tb = tb


class Analysis:
    """Everything the editor features need about one document version."""

    def __init__(self, path: str, text: str, version: int | None):
        self.path = path
        self.text = text
        self.version = version
        self.source: D.SourceFile = D.SourceFile(path, text)
        self.module = None  # ast.Module (recovered) or None
        self.scope = None  # resolve.ModuleScope or None
        self.hprog = None  # hir.HProgram or None
        self.program = None  # cir.Program or None
        # Published diagnostics (same set and order as `charmi0 check`).
        self.diagnostics: list[D.Diagnostic] = []
        self.failures: list[StageFailure] = []
        self.stages_run: list[str] = []
        self.parse_ok = False
        self.sema_ok = False
        self.elapsed = 0.0
        self.index = None  # index.Index, built lazily by the server
        self.entry_main = True  # the document is the program's entry module
        self.static = False  # checked as a static build (phase 7d, D-447)
        self.overlay: dict[str, str] = {}  # real path -> text of other open documents
        # The `check` namespace's session while the CIR checkers run (phase 7c, D-446).
        self.check_cache: object = None
        # Phase 4d: the server's embed.FileCache (None: none), sema's
        # embed.EmbedSession, and the real paths `@embed_file` asked for.
        self.files: object = None
        self.embeds: object = None
        self.embedded: list[str] = []
        self.package_files: list[str] = []  # manifests, lock, dependency modules (phase 7a)
        self.target: str | None = None  # the configured triple (None: the host's)

    @property
    def max_errors(self) -> int:
        return D.MAX_ERRORS


def obligation_codes() -> tuple:
    try:
        from .. import driver
        codes = getattr(driver, "OBLIGATION_CODES", None)
        if codes:
            return tuple(codes)
    except Exception:
        pass
    return OBLIGATION_CODES_DEFAULT


def only_obligation_errors(diags: D.Diagnostics, first: int, codes: tuple) -> bool:
    i = first
    while i < len(diags.items):
        d = diags.items[i]
        if d.severity == "error" and d.code not in codes:
            return False
        i += 1
    return True


def _inject_fault(stage: str) -> None:
    want = os.environ.get(FAULT_ENV, "")
    if not want:
        return
    if want == stage:
        raise RuntimeError(f"fault injected into stage `{stage}` ({FAULT_ENV})")
    if want == stage + ":recursion":
        _recurse_a(0)  # a real RecursionError, ~RECURSION_LIMIT frames deep


# Two functions, so consecutive frames differ and `traceback` cannot fold
# them into "[Previous line repeated N more times]" (like a real parser's
# mutual recursion).
def _recurse_a(depth: int) -> int:
    return _recurse_b(depth + 1) + 1


def _recurse_b(depth: int) -> int:
    return _recurse_a(depth + 1) + 1


def static_build(a: "Analysis", search: object) -> bool:
    """The document is checked as a static build (phase 7d, D-447): its
    package's `[build] static = true`, or a configured `-llvm` target."""
    from .. import project, targets
    if a.target is not None and targets.is_static_triple(a.target):
        return True
    if not isinstance(search, project.SearchPath):
        return False
    manifest = search.manifest
    return manifest is not None and manifest.static is True


def c_malloc_charmi(search: object) -> bool:
    """The package's `[build] c-malloc = "charmi"` (phase 7g, D-507): a
    static build's document is checked with std.heap.cexport loaded, as
    `charmi0 build` does."""
    from .. import project
    if not isinstance(search, project.SearchPath):
        return False
    manifest = search.manifest
    return manifest is not None and getattr(manifest, "c_malloc", None) == "charmi"


def _do_stage(stage: str, a: Analysis, diags: D.Diagnostics) -> None:
    _inject_fault(stage)
    if stage == "parse":
        from .. import parser
        a.module = parser.parse(a.source, diags)
    elif stage == "resolve":
        from .. import resolve
        search, in_workspace = analysis_search_path(a.path, diags)
        a.entry_main = False if in_workspace else is_entry_module(a.path)
        a.static = static_build(a, search)
        implicit: list[list[str]] = []
        if a.static and c_malloc_charmi(search):
            implicit.append(["std", "heap", "cexport"])  # `c-malloc = "charmi"` (phase 7g, D-510)
        a.scope = resolve.resolve(a.module, diags, search=search, entry_main=a.entry_main, overlay=a.overlay,
                                  implicit=implicit)
    elif stage == "sema":
        from .. import embed
        from .. import sema
        cache = None
        if isinstance(a.files, embed.FileCache):
            cache = a.files
        session = embed.EmbedSession(cache)
        if is_unsaved_path(a.path):
            # An `untitled:` document has no directory: its `@embed_file`
            # calls are C004, never resolved against the server's working
            # directory (D-169).
            session.unsaved.add(a.path)
        a.embeds = session
        # The document's `test` blocks are checked, as by `charmi0 check FILE`
        # (phase 5a, decisions D-211); the runner is `charmi0 test`'s only.
        mode = sema.TestMode([a.scope], False)
        from .. import targets
        tinfo = None
        if a.target is not None:
            t = targets.parse_triple(a.target)
            if t.arch != "" and t.os != "":
                try:
                    tinfo = targets.resolve_target(a.target, None, None)
                except targets.TargetError:
                    tinfo = None
            # An unknown architecture or OS: the host's, as without the option.
        if a.static:
            base = tinfo if tinfo is not None else targets.default_target()
            tinfo = targets.make_static(base) or tinfo
        a.hprog = sema.check(a.module, a.scope, diags, session, mode, False, tinfo)
    elif stage == "lower":
        from .. import lower
        a.program = lower.lower_program(a.hprog, diags)
    elif stage == "linearity":
        from .. import linearity
        linearity.check_program(a.program, diags, a.check_cache)
    elif stage == "borrow":
        from .. import borrow
        borrow.check_program(a.program, diags, a.check_cache)
    elif stage == "ranges":
        from .. import ranges
        ranges.check_program(a.program, diags, a.check_cache)
    elif stage == "callgraph":
        from .. import callgraph
        callgraph.check_program(a.program, diags)
    else:
        raise ValueError(f"unknown stage {stage!r}")


def _report_failure(a: Analysis, stage: str, exc: BaseException, diags: D.Diagnostics,
                    publish: bool) -> None:
    # Only the innermost frames: a RecursionError carries ~RECURSION_LIMIT of
    # them, and formatting them all takes seconds and megabytes.  (Negative
    # limits walk the traceback without looking up source lines.)
    deep = isinstance(exc, RecursionError)
    tb = traceback.format_exc(limit=-(RECURSION_TRACE_FRAMES if deep else TRACE_FRAMES))
    try:
        exc = exc.with_traceback(None)  # do not keep 100000 frames (and their locals) alive
    except Exception:
        pass
    a.failures.append(StageFailure(stage, exc, tb))
    if not publish:
        return
    try:
        if deep:
            diags.error(
                "D003", f"the program nests too deeply for charmi0 (stage `{stage}`)", None,
                notes=["charmi0 handles several thousand levels of nested expressions, blocks "
                       "and operator chains; if this program is not that deeply nested, this "
                       "is a bug in charmi0 (innermost frames):\n" + tb.rstrip()],
            )
        else:
            diags.error(
                "I001",
                f"internal compiler error in stage `{stage}` while compiling `{a.path}`: "
                f"{type(exc).__name__}: {exc}",
                None,
                notes=["traceback:\n" + tb.rstrip()],
                help="this is a bug in charmi0; please report it with the input file",
            )
    except Exception:
        pass


def run_stage(stage: str, a: Analysis, diags: D.Diagnostics, publish: bool = True) -> bool:
    """Run one stage; True iff it finished without reporting errors.
    ``publish`` False: a scratch run whose failures are not reported."""
    before = diags.error_count()
    a.stages_run.append(stage)
    try:
        _do_stage(stage, a, diags)
    except D.TooManyErrors:
        return False
    except D.CompileError:
        if diags.error_count() == before:
            _report_failure(a, stage, RuntimeError("CompileError without a diagnostic"), diags, publish)
        return False
    except (Exception, RecursionError) as exc:  # a compiler bug: report, never crash
        _report_failure(a, stage, exc, diags, publish)
        return False
    return diags.error_count() == before


def is_entry_module(path: str) -> bool:
    """True if ``path`` is the entry module of the package around it (or is
    in no package: then it is a program of its own)."""
    from .. import project

    found = project.find_manifest(os.path.dirname(path))
    if found is None:
        return True
    manifest = project.read_manifest(found, D.Diagnostics())
    if manifest is None:
        return True
    sp = project.make_search_path(manifest, "", [], None)
    entry, err = project.entry_module_file(sp)
    if entry == "":
        return False
    return os.path.realpath(entry) == os.path.realpath(path)


def workspace_search(path: str, found: str | None) -> object:
    """The search path of an enclosing package whose dependencies include
    the package holding ``path`` (``found``: its ``charmi.toml``), or None:
    the document is then analyzed in that package's graph, in the
    dependency's view (phase 7a, D-424)."""
    from .. import project

    if found is None:
        return None
    pkg_real = os.path.realpath(os.path.dirname(found))
    cur = os.path.dirname(os.path.dirname(os.path.abspath(found)))
    seen = 0
    while seen < 64:
        seen += 1
        up = project.find_manifest(cur)
        if up is None:
            return None
        m = project.read_manifest(up, D.Diagnostics())
        if m is not None and (len(m.dependencies) > 0 or len(m.dev_dependencies) > 0):
            sp = project.search_path_with_deps(m, "", [], None, D.Diagnostics())
            for p in sp.packages:
                if os.path.realpath(p.dir) == pkg_real:
                    return sp
        parent = os.path.dirname(os.path.dirname(os.path.abspath(up)))
        if parent == cur:
            return None
        cur = parent
    return None


def analysis_search_path(path: str, diags: D.Diagnostics) -> tuple[object, bool]:
    """(search path, whether it is a workspace package's graph) for the
    document ``path``; resolve errors of the dependencies (D008, D009) go
    to ``diags``."""
    from .. import deps, project

    found = project.find_manifest(os.path.dirname(path))
    ws = workspace_search(path, found)
    if ws is not None:
        return ws, True
    local = D.Diagnostics()
    sp = project.search_path_for_file(path, [], None, local)
    project.add_tests_root_for_file(sp, path, local)  # a file of `tests/` sees the dev-dependencies (D-429)
    cached = found is not None and os.path.isfile(os.path.join(os.path.dirname(found), deps.MARKER_NAME))
    for item in local.items:
        if cached and item.code == "D009":
            continue  # a cached package has no lock of its own: standalone, git dependencies unresolved
        diags.items.append(item)
    return sp, False


def package_files_of(a: Analysis) -> list[str]:
    """The real paths of the files the analysis's package setup read: the
    root manifest and lock, every dependency's manifest, and the modules
    of the dependencies."""
    out: list[str] = []
    graph = getattr(a.scope, "graph", None)
    search = getattr(graph, "search", None)
    if search is None or len(search.packages) == 0:
        return out
    try:
        m = search.manifest
        if m is not None:
            out.append(os.path.realpath(m.path))
            out.append(os.path.realpath(os.path.join(m.dir, "charmi.lock")))
        for pkg in search.packages:
            if pkg.manifest is not None:
                out.append(os.path.realpath(pkg.manifest.path))
        for ms in graph.modules:
            if ms.in_dependency():
                out.append(ms.real_path)
    except Exception:
        return out
    return out


def analyze(path: str, text: str, version: int | None = None,
            overlay: dict[str, str] | None = None, files: object = None, target: str | None = None) -> Analysis:
    """Analyze ``text`` as the contents of ``path`` (used for imports and
    messages; the file on disk is not read).  ``overlay``: texts of other
    files by real path (open documents), used instead of the disk.
    ``files``: an ``embed.FileCache`` for the files ``@embed_file`` reads
    (``new_file_cache``; they are always read from disk).  ``target``: the
    triple to check for (`initializationOptions.target`, phase 6h, D-389);
    None: the host's, as a plain `charmi0 check`."""
    t0 = time.monotonic()
    a = Analysis(path, text, version)
    a.target = target
    if overlay is not None:
        for k in overlay:
            a.overlay[k] = overlay[k]
    a.files = files
    with deep_recursion():
        try:
            _analyze(a)
        finally:
            a.embedded = embedded_paths(a)
            a.package_files = package_files_of(a)
    a.elapsed = time.monotonic() - t0
    return a


def new_file_cache() -> object:
    """An ``embed.FileCache`` for the server, or None when the compiler
    module cannot be imported (it is being edited: analyses report I001)."""
    try:
        from .. import embed
        return embed.FileCache()
    except Exception:
        return None


def embedded_paths(a: Analysis) -> list[str]:
    """The real paths the analysis's ``@embed_file`` calls asked for."""
    try:
        from .. import embed
    except Exception:
        return []
    if isinstance(a.embeds, embed.EmbedSession):
        return list(a.embeds.attempted)
    return []


def _analyze(a: Analysis) -> None:
    diags = LspDiagnostics()
    published_upto = -1  # number of diags.items that are published; -1 = all

    a.parse_ok = run_stage("parse", a, diags)
    if a.module is None:
        a.diagnostics = _truncate(diags.items)
        return
    if not a.parse_ok:
        published_upto = len(diags.items)
    resolve_ok = run_stage("resolve", a, diags, publish=published_upto < 0)
    if a.scope is None:
        a.diagnostics = _truncate(_published(diags.items, published_upto))
        return
    if not resolve_ok and published_upto < 0:
        published_upto = len(diags.items)
    first_sema = len(diags.items)
    a.sema_ok = run_stage("sema", a, diags, publish=published_upto < 0)
    if published_upto >= 0:
        a.diagnostics = _truncate(_published(diags.items, published_upto))
        return
    if not a.sema_ok:
        if a.hprog is None or not only_obligation_errors(diags, first_sema, obligation_codes()) \
                or not a.hprog.lowerable:
            a.diagnostics = _truncate(diags.items)
            return
        if diags.error_count() >= D.MAX_ERRORS:
            a.diagnostics = _truncate(diags.items)  # the driver aborts here
            return
    if run_stage("lower", a, diags) and a.program is not None:
        open_check_cache(a)
        try:
            run_stage("linearity", a, diags)
            if diags.error_count() < HARD_ERROR_CAP:
                run_stage("borrow", a, diags)
            if diags.error_count() < HARD_ERROR_CAP:
                run_stage("ranges", a, diags)
        finally:
            close_check_cache(a)
        if diags.error_count() < HARD_ERROR_CAP:
            run_stage("callgraph", a, diags)
    a.diagnostics = _truncate(diags.items)


def open_check_cache(a: Analysis) -> None:
    """The build cache's `check` namespace for the CIR checkers (phase 7c,
    D-446): entries are read for any buffer text, and stored only for
    functions that reach no unsaved buffer (the document itself counts as
    one when its text is not the file's)."""
    a.check_cache = None
    try:
        from .. import checkcache
        from .. import resolve
        a.check_cache = checkcache.lsp_session(a.path, a.target)
        if a.check_cache is not None:
            a.source.volatile = is_unsaved_path(a.path) or resolve.overlay_differs(a.path, a.text)
    except Exception:
        a.check_cache = None


def close_check_cache(a: Analysis) -> None:
    s = a.check_cache
    a.check_cache = None
    if s is None:
        return
    try:
        s.finish()  # type: ignore[attr-defined]
    except Exception:
        pass


def _published(items: list[D.Diagnostic], upto: int) -> list[D.Diagnostic]:
    if upto < 0:
        return list(items)
    return list(items[:upto])


def _truncate(items: list[D.Diagnostic]) -> list[D.Diagnostic]:
    """Keep what the driver would have reported before aborting at MAX_ERRORS."""
    out: list[D.Diagnostic] = []
    errors = 0
    for d in items:
        out.append(d)
        if d.severity == "error":
            errors += 1
            if errors >= D.MAX_ERRORS:
                break
    return out
