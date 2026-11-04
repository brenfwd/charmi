"""``charmi0 test`` (spec 7.5, 8.4; phase 5a, decisions D-215, D-216).

::

    python -m charmi0 test [FILE...|DIR] [--filter TEXT]... [--exact] [build flags]

What is tested (``select_targets``):

* a FILE: that module's tests (the modules it imports are compiled, their
  tests are not); several FILEs one after another, each under a ``==> FILE
  <==`` line (D-046);
* no argument, or a DIR holding ``charmi.toml``: the package, as ONE
  executable holding every module of the package's own source roots and
  every file under ``<package>/tests/`` -- a test-only source root searched
  after the own roots and ``[source] path`` (``project.add_tests_root``);
* the standard library's directory (``--stdlib``, default ``<repo>/std``):
  every ``std.*`` module, so ``charmi0 test std`` tests the library;
* any other DIR is a usage error (exit 2).

The build flags are ``build``'s (``-O0|-O2|-Os``, ``-g``,
``--emit-llvm[=PATH]``, ``--main-stack``, ``--stdlib``, ``-I``,
``--error-format``); ``-o`` is rejected.  Everything is compiled first
(``driver.Options.test_runner``: sema generates ``charmi:test_main``), so
diagnostics never depend on ``--filter``; with compile errors no test runs.

Each selected test runs in its own process (``run_one``): the executable
with the test's index as its only argument, standard input empty, standard
output and error captured, and file descriptor 3 the write end of a pipe on
which std.testing's runner writes one verdict record: ``ok``, ``fail``
plus the description, or ``error NAME``.  A test passes only if its
process exits 0 after an ``ok`` record; one that ends the process early or
is killed by a signal is FAILED with the status or signal, and the run goes
on; so is one still running after ``--timeout SECS`` (default 60; 0 for
no limit), which is killed.  Tests run one at a time, in order: modules by path, tests by source
position (``HProgram.tests``).

Output (deterministic: no timings): one ``test <module>: "<name>" ...
ok|FAILED`` line per selected test, then for each failure a block with its
description and its captured standard output and error (a passing test's
output is discarded), then ``test result: ok|FAILED. P passed; F failed; X
filtered out``.  Exit status: 0 when every selected test passed (also for
none), 1 for a failure or for compile errors, 2 for usage or internal
errors.
"""

from __future__ import annotations

import io
import os
import shutil
import signal
import subprocess
import sys
import tempfile

from . import driver
from . import project
from .diagnostics import Diagnostics

# The command line (``__main__.CliArgs``) is only read here: its fields
# ``files``, ``stdlib``, ``search_paths``, ``error_format``, ``opt_level``,
# ``debug``, ``emit_llvm`` / ``emit_llvm_path``, ``main_stack``, ``filters``
# and ``exact``.
CliArgs = object


class Target:
    """One test executable to build: ``path`` its entry file, ``header``
    the ``==> FILE <==`` name (several FILEs), ``scope`` the test roots
    (``driver.Options.test_scope``), ``files`` every file loaded as a
    module, ``manifest`` the package's ``charmi.toml``, ``entry_main`` the
    entry is the program's entry point (its ``main`` is checked)."""

    def __init__(self, path: str, scope: str):
        self.path = path
        self.header = path
        self.scope = scope
        self.files: list[str] = []
        self.manifest: object = None
        self.entry_main = True
        self.empty = False  # a package (or library) without any module file


class TestResult:
    """What running one test gave: ``passed``, the ``verdict`` line text
    (the description, ``error NAME``, the signal or status), and the
    captured output."""

    def __init__(self, passed: bool, verdict: str, stdout: bytes, stderr: bytes):
        self.passed = passed
        self.verdict = verdict
        self.stdout = stdout
        self.stderr = stderr


def exit_status(diags: Diagnostics) -> int:
    """As the CLI's: 2 for an internal error (I001), 1 for other errors."""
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


def file_stem(path: str) -> str:
    stem = os.path.splitext(os.path.basename(path))[0]
    if stem == "":
        return "a.out"
    return stem


def wants_static(args: "CliArgs") -> bool:
    """The test executables are static builds (`--static`, or an `-llvm` target)."""
    from . import targets
    if args.static is True:
        return True
    return args.target is not None and targets.is_static_triple(args.target)


def stdlib_dir(args: "CliArgs") -> str:
    """The standard library's directory: ``--stdlib``, else ``<repo>/std``."""
    if args.stdlib is None:
        return project.default_stdlib()
    return args.stdlib


def select_targets(args: "CliArgs", diags: Diagnostics) -> tuple[list[Target], str]:
    """The executables to build (module docstring), or ([], message) for a
    usage error.  Reading a ``charmi.toml`` may report into ``diags``."""
    out: list[Target] = []
    if len(args.files) == 0:
        found = project.find_manifest(".")
        if found is None:
            return out, ("`test` needs a FILE or a DIR, or must run inside a package (a directory with "
                         f"`{project.MANIFEST_NAME}`, here or above)")
        t = package_target(found, args, diags)
        if t is not None:
            out.append(t)
        return out, ""
    if len(args.files) == 1 and os.path.isdir(args.files[0]):
        d = args.files[0]
        if os.path.realpath(d) == os.path.realpath(stdlib_dir(args)):
            out.append(std_target(stdlib_dir(args), static=wants_static(args), tests_only=True))
            return out, ""
        manifest_path = os.path.join(d, project.MANIFEST_NAME)
        if os.path.isfile(manifest_path):
            t = package_target(manifest_path, args, diags)
            if t is not None:
                out.append(t)
            return out, ""
        return out, (f"`{d}` is neither a package (a directory with `{project.MANIFEST_NAME}`) nor the standard "
                     f"library (`{stdlib_dir(args)}`)")
    for f in args.files:
        if os.path.isdir(f):
            return [], f"a DIR is tested alone: `{f}`"
        t = Target(f, "file")
        out.append(t)
    return out, ""


def package_target(manifest_path: str, args: "CliArgs", diags: Diagnostics) -> Target | None:
    """The whole package: every module of its own roots and of ``tests/``;
    the entry is its entry module when it has one (its ``main`` is then
    checked), else the first file."""
    manifest = project.read_manifest(manifest_path, diags)
    if manifest is None or diags.has_errors:
        return None
    sp = project.make_search_path(manifest, "", args.search_paths, args.stdlib)
    project.add_tests_root(sp)
    files: list[str] = []
    for root in sp.roots:
        if root.kind == "package" or root.kind == "tests":
            for f in project.module_files_under(root.dir):
                if f not in files:
                    files.append(f)
    entry, _err = project.entry_module_file(sp)
    t = Target(entry, "package")
    t.manifest = manifest
    t.files = files
    if entry == "":
        t.entry_main = False
        if len(files) == 0:
            t.empty = True
            t.path = manifest_path
        else:
            t.path = files[0]
    t.header = manifest.dir
    return t


# The standard-library modules that need OpenSSL; a static build of the
# library's tests leaves them out (phase 7d, decisions D-452).  The facade
# `std.crypto` is one of them: it `pub import`s `std.crypto.aes` and
# `std.crypto.rsa` (tests/unit/test_static.py checks that no kept module
# imports a left-out one).
OPENSSL_FILES = ("crypto.charmi", os.path.join("crypto", "aes.charmi"), os.path.join("crypto", "openssl.charmi"),
                 os.path.join("crypto", "rsa.charmi"))


def std_target(stdlib: str, static: bool = False, tests_only: bool = False) -> Target:
    """Every std module; ``tests_only`` (`charmi0 test std`) leaves out
    std.llvm (``without_std_llvm``), which `audit std` still lists, and
    ``static`` leaves out the OpenSSL-backed modules (OPENSSL_FILES)."""
    files = project.module_files_under(stdlib)
    if tests_only:
        files = without_std_llvm(stdlib, files)
    if static:
        kept: list[str] = []
        skipped: list[str] = []
        for f in files:
            rel = os.path.relpath(f, stdlib)
            if rel in OPENSSL_FILES:
                skipped.append(rel)
            else:
                kept.append(f)
        if len(skipped) > 0:
            sys.stderr.write("static build: skipping the OpenSSL-backed modules " + ", ".join(skipped)
                             + " (static builds do not link OpenSSL, decisions D-452)\n")
        files = kept
    t = Target(stdlib, "std")
    t.files = files
    t.entry_main = False
    if len(files) == 0:
        t.empty = True
    else:
        t.path = files[0]
    return t


def without_std_llvm(stdlib: str, files: list[str]) -> list[str]:
    """``files`` without ``std.llvm`` (std/llvm.charmi and std/llvm/): it has
    no `test` blocks and its functions call LLVM, which a test executable
    of every std module would then have to link; tests/llvm tests it
    (phase 8a, decisions D-473)."""
    out: list[str] = []
    top = os.path.join(stdlib, "llvm.charmi")
    sub = os.path.join(stdlib, "llvm") + os.sep
    for f in files:
        if f == top or f.startswith(sub):
            continue
        out.append(f)
    return out


def run_tests(args: "CliArgs", usage: str) -> int:
    """``charmi0 test`` for the parsed command line ``args`` (a
    ``__main__.CliArgs``); ``usage`` is the CLI's usage text."""
    diags = Diagnostics()
    targets, err = select_targets(args, diags)
    if err != "":
        sys.stderr.write(f"error: {err}\n\n{usage}")
        return 2
    if len(targets) == 1 and args.variants is not None:
        # Printed with each set's own output, as a test run of its own would.
        pre = diags.render(args.error_format) if diags.items else ""
        return test_target_variants(args, targets[0], pre)
    if diags.items:
        print_diagnostics(diags, args.error_format)
    if len(targets) == 0:
        status = exit_status(diags)
        if status == 0:
            status = 1
        return status
    if len(targets) == 1:
        return test_target(args, targets[0])
    status = 0
    for t in targets:
        sys.stdout.write(f"==> {t.header} <==\n")
        sys.stdout.flush()
        st = test_target(args, t)
        if status == 0:
            status = st
    return status


class Captured:
    """``sys.stdout`` and ``sys.stderr`` replaced by string buffers while
    the ``with`` block runs (each `--variants` result is printed as if by a
    compile of its own)."""

    def __init__(self, out: str = "", err: str = ""):
        self.out = io.StringIO()
        self.err = io.StringIO()
        self.out.write(out)
        self.err.write(err)

    def __enter__(self) -> "Captured":
        sys.stdout.flush()
        sys.stderr.flush()
        self.saved = (sys.stdout, sys.stderr)
        sys.stdout = self.out
        sys.stderr = self.err
        return self

    def __exit__(self, *exc: object) -> None:
        sys.stdout, sys.stderr = self.saved


def write_variant_result(directory: str, k: int, cap: Captured, status: int) -> None:
    """``DIR/K.stdout``, ``DIR/K.stderr``, then ``DIR/K.status`` (the exit
    status a compile with only those flags gives; written last, by rename,
    so a reader that sees it sees the outputs complete)."""
    base = os.path.join(directory, str(k))
    with open(base + ".stdout", "w", encoding="utf-8") as f:
        f.write(cap.out.getvalue())
    with open(base + ".stderr", "w", encoding="utf-8") as f:
        f.write(cap.err.getvalue())
    with open(base + ".status.tmp", "w", encoding="utf-8") as f:
        f.write(f"{status}\n")
    os.replace(base + ".status.tmp", base + ".status")


def variant_dirs(args: "CliArgs") -> str:
    """Create ``-o DIR`` and ``DIR/K`` per `--variants` set."""
    assert args.output is not None and args.variants is not None
    os.makedirs(args.output, exist_ok=True)
    for k in range(len(args.variants)):
        os.makedirs(os.path.join(args.output, str(k)), exist_ok=True)
    return args.output


def selected(module: str, name: str, filters: list[str], exact: bool) -> bool:
    """``--filter`` / ``--exact`` (D-216): any filter selects; a filter is
    contained in the qualified name ``module: name`` (``--exact``: equal to
    the name or to the qualified name)."""
    if len(filters) == 0:
        return True
    qualified = module + ": " + name
    for f in filters:
        if exact:
            if f == name or f == qualified:
                return True
        elif f in qualified:
            return True
    return False


def test_target(args: "CliArgs", t: Target) -> int:
    """Build ``t``'s test executable, run its selected tests and print the
    report; the exit status."""
    if t.empty:
        write_report([], [], 0)
        return 0
    tmpdir = tempfile.mkdtemp(prefix="charmi0-test-")
    try:
        exe = os.path.join(tmpdir, "tests")
        emit_path = None
        if args.emit_llvm:
            emit_path = args.emit_llvm_path
            if emit_path is None:
                emit_path = file_stem(t.path) + ".ll"
        opts = test_options(args, t, exe, emit_path)
        diags = Diagnostics()
        res = driver.compile_file(t.path, opts, diags)
        return run_built(args, res, diags)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def test_options(args: "CliArgs", t: Target, output: str | None, emit_path: str | None) -> driver.Options:
    opts = driver.Options(
        opt_level=args.opt_level, target_triple=args.target, emit_llvm_path=emit_path, output=output,
        stdlib=args.stdlib,
        debug=args.debug, search_paths=args.search_paths, manifest=t.manifest, entry_main=t.entry_main,
        main_stack=args.main_stack, tests=True, test_runner=True, test_scope=t.scope, test_files=t.files,
        target_info=args.target_info,
    )
    opts.link_args = list(args.link_args)  # `--link-arg` (phase 6a, D-337)
    opts.static = args.static  # `--static` (phase 7d, D-447)
    opts.llvm_libc = args.llvm_libc
    opts.package_cache = args.package_cache  # `--package-cache` (phase 7a, D-424)
    opts.use_cache = True  # the build cache (phase 7c, D-440)
    return opts


def test_target_variants(args: "CliArgs", t: Target, pre_stderr: str = "") -> int:
    """``test FILE|DIR --variants "FLAGS;..." -o DIR``: the front end once,
    then per flag set K the test executable and its run, with
    ``DIR/K.stdout`` / ``.stderr`` / ``.status`` exactly what ``test
    FILE|DIR FLAGS`` prints and exits with (``write_variant_result``); the
    exit status is the first nonzero one."""
    assert args.variants is not None
    directory = variant_dirs(args)
    status = 0
    front = None
    fopts = test_options(args, t, None, None)
    for k, v in enumerate(args.variants):
        tmpdir = tempfile.mkdtemp(prefix="charmi0-test-")
        try:
            with Captured("", pre_stderr) as cap:
                if t.empty:
                    write_report([], [], 0)
                    st = 0
                else:
                    exe = os.path.join(tmpdir, "tests")
                    variant = driver.Variant(v.opt_level, v.debug, exe, None, v.link_args)
                    # A variant the build cache holds needs no front end (phase 7c).
                    got = driver.cached_variant(t.path, fopts, variant, Diagnostics())
                    if got is None:
                        if front is None:
                            front = driver.compile_front(t.path, fopts, Diagnostics())
                        got = driver.compile_variant(front, variant)
                    res, diags = got
                    st = run_built(args, res, diags)
        finally:
            shutil.rmtree(tmpdir, ignore_errors=True)
        write_variant_result(directory, k, cap, st)
        if status == 0:
            status = st
    return status


def run_built(args: "CliArgs", res: driver.Result, diags: Diagnostics) -> int:
    """After the build of a test executable: its diagnostics, then (if it
    built) each selected test's run and the report; the exit status."""
    from . import sema
    print_diagnostics(diags, args.error_format)
    status = exit_status(diags)
    if status != 0:
        return status
    if not res.ok or res.exe_path is None or res.hprog is None:
        return 2
    if args.no_run:
        # `--no-run` (phase 6h, D-387): built and linked, nothing run.
        n = len(res.hprog.tests)
        sys.stdout.write(f"built {n} test{'' if n == 1 else 's'} (not run: --no-run)\n")
        sys.stdout.flush()
        return 0
    lines: list[tuple[str, TestResult | None]] = []
    failures: list[tuple[str, TestResult]] = []
    filtered = 0
    k = 0
    tests = res.hprog.tests
    while k < len(tests):
        ht = tests[k]
        label = ht.module + ": " + sema.test_display(ht.name)[len("test "):]
        if not selected(ht.module, ht.name, args.filters, args.exact):
            filtered += 1
            k += 1
            continue
        r = run_one(res.exe_path, k, args.timeout)
        lines.append((label, r))
        sys.stdout.write(f"test {label} ... {'ok' if r.passed else 'FAILED'}\n")
        sys.stdout.flush()
        if not r.passed:
            failures.append((label, r))
        k += 1
    write_failures(failures)
    passed = len(lines) - len(failures)
    write_summary(len(lines) > 0, passed, len(failures), filtered)
    if len(failures) > 0:
        return 1
    return 0


def write_report(lines: list, failures: list, filtered: int) -> None:
    write_failures(failures)
    write_summary(len(lines) > 0, len(lines) - len(failures), len(failures), filtered)


def write_failures(failures: list[tuple[str, TestResult]]) -> None:
    """Each failure: its description, then the output it captured."""
    for label, r in failures:
        sys.stdout.write(f"\n---- {label} ----\n")
        sys.stdout.write(r.verdict + "\n")
        if len(r.stdout) > 0:
            sys.stdout.write(f"---- {label} stdout ----\n")
            sys.stdout.write(text_of(r.stdout))
        if len(r.stderr) > 0:
            sys.stdout.write(f"---- {label} stderr ----\n")
            sys.stdout.write(text_of(r.stderr))
    sys.stdout.flush()


def text_of(data: bytes) -> str:
    text = data.decode("utf-8", errors="replace")
    if not text.endswith("\n"):
        text += "\n"
    return text


def write_summary(any_run: bool, passed: int, failed: int, filtered: int) -> None:
    verdict = "ok"
    if failed > 0:
        verdict = "FAILED"
    if any_run:
        sys.stdout.write("\n")
    sys.stdout.write(f"test result: {verdict}. {passed} passed; {failed} failed; {filtered} filtered out\n")
    sys.stdout.flush()


# The file descriptor of the verdict pipe in the test's process (D-215).
VERDICT_FD = 3


def run_one(exe: str, index: int, timeout: int) -> TestResult:
    """Run test ``index`` of ``exe`` in its own process: standard input
    empty, standard output and error captured, file descriptor 3 the write
    end of a pipe for its verdict record (D-215).  A process still running
    after ``timeout`` seconds (0: no limit) is killed and the test FAILED
    (D-216)."""
    r, w = os.pipe()
    try:
        def child_fds() -> None:
            os.dup2(w, VERDICT_FD)
        try:
            proc = subprocess.Popen([exe, str(index)], stdin=subprocess.DEVNULL, stdout=subprocess.PIPE,
                                    stderr=subprocess.PIPE, pass_fds=(VERDICT_FD,), preexec_fn=child_fds)
        except OSError as exc:
            os.close(w)
            w = -1
            return TestResult(False, f"cannot run the test executable: {exc}", b"", b"")
        os.close(w)
        w = -1
        limit: int | None = None
        if timeout > 0:
            limit = timeout
        try:
            out, err = proc.communicate(timeout=limit)
        except subprocess.TimeoutExpired:
            proc.kill()
            out, err = proc.communicate()
            return TestResult(False, f"timed out: still running after {timeout} s (`--timeout SECS`)", out, err)
        record = b""
        while True:
            chunk = os.read(r, 65536)
            if not chunk:
                break
            record += chunk
        return verdict_of(proc.returncode, record, out, err)
    finally:
        os.close(r)
        if w >= 0:
            os.close(w)


def verdict_of(status: int, record: bytes, out: bytes, err: bytes) -> TestResult:
    """The verdict of one test process (D-215): it passed only if it
    exited 0 after an ``ok`` record."""
    text = record.decode("utf-8", errors="replace")
    if text.endswith("\n"):
        text = text[:len(text) - 1]
    if status < 0:
        return TestResult(False, f"killed by signal {-status} ({signal_name(-status)})", out, err)
    if text == "ok":
        if status == 0:
            return TestResult(True, "ok", out, err)
        return TestResult(False, f"reported ok but exited with status {status}", out, err)
    if text.startswith("fail "):
        return TestResult(False, text[len("fail "):], out, err)
    if text.startswith("error "):
        return TestResult(False, text, out, err)  # `error BadDigit`: an error no expectation made
    if text.startswith("leak "):
        # The test returned `Ok` with blocks of the process allocator still
        # live (phase 5f, D-262): `leak N B`.
        parts = text.split(" ")
        if len(parts) == 3 and parts[1].isdigit() and parts[2].isdigit():
            return TestResult(False, f"leaked {parts[1]} allocations ({parts[2]} bytes)", out, err)
    if text == "":
        return TestResult(False, f"exited with status {status} before reporting a verdict", out, err)
    return TestResult(False, f"unreadable verdict {text!r} (exit status {status})", out, err)


def signal_name(n: int) -> str:
    try:
        return signal.Signals(n).name
    except ValueError:
        return "unknown signal"
