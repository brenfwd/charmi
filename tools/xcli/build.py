"""./x check | fmt | test: the compiler lookup (find_fast_charmc, ensure_test_charmc) and the routing of `./x test`
arguments to unittest, tests/run_tests.py or the quick tier."""

from __future__ import annotations

import ast
import difflib
import fnmatch
import functools
import glob
import os
import re
import subprocess
import sys

from xcli.common import ROOT, exec_or_report, stale_source

CHARMC_SLOT = os.path.join(ROOT, "tools", "coord", "charmc-slot")
COMPILER_PY = os.path.join(ROOT, "tests", "compiler.py")
FMT_DEFAULT_PATHS = ["std", "examples", "tests/run", "tests/reject", "tests/test", "tests/fmt", "charmc"]
UV_TESTS = ["uv", "run", "--group", "bindgen", "python"]
UNITTEST_FLAGS = ("-v", "--verbose", "-f", "--failfast", "-b", "--buffer")
GATE_TIMEOUT_SCALE = "3"
MODULE_FILE_PATTERNS = ("tests.*.py", "tests/*/*.py")


def is_executable(path: str) -> bool:
    return bool(path) and os.path.isfile(path) and os.access(path, os.X_OK)


def compiler_py(check: bool) -> str:
    """The compiler `tests/compiler.py` names ("" when it fails and `check` is off; exits with its status otherwise)."""
    done = subprocess.run(["python3", "-I", COMPILER_PY], stdout=subprocess.PIPE, text=True,
                          stderr=subprocess.DEVNULL if not check else None, check=False)
    if done.returncode != 0:
        if check:
            raise SystemExit(done.returncode)
        return ""
    return done.stdout.strip("\n")


def build_head_compiler(to_stderr: bool) -> None:
    """Bootstrap a HEAD compiler under charmc-slot (its output goes to stderr when stdout carries a result)."""
    done = subprocess.run([CHARMC_SLOT, "uv", "run", "python", "tests/charmc/wasm_build.py"], cwd=ROOT,
                          stdout=sys.stderr if to_stderr else None, check=False)
    if done.returncode != 0:
        raise SystemExit(done.returncode)


def cached_compilers() -> list[str]:
    home = os.path.expanduser("~")
    wasm_head = os.environ.get("CHARMI_WASM_HEAD") or os.path.join(home, ".cache", "charmi-chain", "wasm-head")
    stage1 = os.environ.get("CHARMI_WASM_STAGE1_CACHE") or os.path.join(home, ".cache", "charmi-chain", "wasm-stage1")
    found = glob.glob(os.path.join(wasm_head, "*", "charmc")) \
        + glob.glob(os.path.join(home, ".cache", "charmi-ci", "charmc-O2", "latest", "charmc")) \
        + glob.glob(os.path.join(stage1, "*", "charmc"))
    return sorted(found, key=lambda p: -os.path.getmtime(p))


def find_fast_charmc() -> str:
    """The fastest already-built charmc for check/fmt; a full -O2 HEAD build only when nothing exists."""
    env = os.environ.get("CHARMC", "")
    if is_executable(env):
        return env
    dev = os.path.join(ROOT, "build", "dev", "charmc")
    if is_executable(dev):
        return dev
    cand = compiler_py(check=False)
    if is_executable(cand):
        return cand
    cached = cached_compilers()
    if cached and is_executable(cached[0]):
        return cached[0]
    build_head_compiler(to_stderr=True)
    return compiler_py(check=True)


def rebuild_stale_dev(newer: str) -> None:
    """Rebuild build/dev/charmc (`./x dev`, ~90 s) before a test run: results from the old compiler look like
    regressions or fixes that are not there (2026-11-15: a master-ci failure was \"reproduced\" with a dev charmc
    8 hours old).  Exits if the build fails.  To test an older compiler on purpose, set CHARMC."""
    print(f"x: build/dev/charmc is older than charmc/src (e.g. {newer}); rebuilding it first (./x dev)",
          file=sys.stderr)
    done = subprocess.run(["sh", os.path.join(ROOT, "tools", "coord", "devbuild.sh")], cwd=ROOT,
                          stdout=sys.stderr, check=False)
    if done.returncode != 0:
        sys.exit(f"x: ./x dev failed (exit {done.returncode}); fix the build, or set CHARMC to test another compiler")


def ensure_test_charmc() -> None:
    """Set CHARMC to the compiler to test against: build/dev/charmc if built, else tests/compiler.py (bootstrapping)."""
    if is_executable(os.environ.get("CHARMC", "")):
        return
    dev = os.path.join(ROOT, "build", "dev", "charmc")
    if os.environ.get("CHARMI_USE_WASM_HEAD") != "1" and is_executable(dev):
        os.environ["CHARMC"] = dev
        stale = stale_source(dev, ROOT)
        if stale:
            rebuild_stale_dev(os.path.relpath(stale, ROOT))
        return
    cand = compiler_py(check=False)
    if not is_executable(cand):
        build_head_compiler(to_stderr=False)
        cand = compiler_py(check=True)
    os.environ["CHARMC"] = cand


class FmtPathError(Exception):
    """A `./x fmt` argument that is neither a .charmi file nor a directory."""


class TestModuleError(Exception):
    """A bare `test_foo` that names no module or several (the message says which)."""


class Pattern(str):
    """The value of a `-k PATTERN` (unittest's name filter): kept with its flag, quoted in the dry-run line."""


def test_module_packages(name: str) -> list[str]:
    """The packages (`unit`, `charmc`, ...) that have a tests/PACKAGE/NAME.py."""
    return [os.path.basename(os.path.dirname(f)) for f in sorted(glob.glob(os.path.join(ROOT, "tests", "*", name + ".py")))
            if os.path.isfile(f)]


def resolve_test_module(name: str) -> str:
    """`test_foo` -> `tests.unit.test_foo` (the one tests/*/test_foo.py)."""
    dirs = test_module_packages(name)
    if len(dirs) == 1:
        return f"tests.{dirs[0]}.{name}"
    if not dirs:
        raise TestModuleError(f"x test: no module tests/*/{name}.py (a corpus filter is -k PATTERN)")
    raise TestModuleError(f"x test: {name} is ambiguous; name one of:" + "".join(f" tests.{d}.{name}" for d in dirs))


CORPUS_DIRS = ("run", "reject", "test")  # the trees tests/run_tests.py discovers
BARE_NAME = re.compile(r"^\w[\w.-]*$")


def names_a_test_module(arg: str) -> bool:
    """Whether `arg` names a unittest module or file (`tests.x.y`, `tests/x/test_y.py`, `test_y`)."""
    return arg.startswith(("tests.", "test_")) or any(fnmatch.fnmatchcase(arg, p) for p in MODULE_FILE_PATTERNS)


def unittest_arguments(argv: list[str]) -> list[str] | None:
    """The `python -m unittest` arguments when every argument names a unittest module, file or flag; else None.  A bare `test_foo` is resolved to its module (TestModuleError when it cannot be);
    each `-k` value is a Pattern."""
    out: list[str] = []
    want_value = False
    for arg in argv:
        if want_value:  # the value of `-k PATTERN` (unittest's name filter) stays with its flag
            out.append(Pattern(arg))
            want_value = False
        elif arg == "-k":
            out.append(arg)
            want_value = True
        elif arg in UNITTEST_FLAGS:
            out.append(arg)
        elif any(fnmatch.fnmatchcase(arg, pat) for pat in MODULE_FILE_PATTERNS):
            out.append(arg.removesuffix(".py").replace("/", "."))
        elif arg.startswith("tests."):
            out.append(arg)
        elif arg.startswith("test_"):
            name = arg.removesuffix(".py")
            if "/" in name or "." in name:
                return None
            out.append(resolve_test_module(name))
        else:
            return None
    return out


def shell_quote(text: str) -> str:
    return "'" + text.replace("'", "'\\''") + "'"


def dry_run_line(arguments: list[str], argv: list[str], unittest: bool) -> str:
    """What CHARMI_X_DRY_RUN prints (tests pin the routing with it)."""
    if not unittest:
        return "run_tests " + " ".join(argv)
    return "unittest" + "".join(" " + (shell_quote(a) if isinstance(a, Pattern) else a) for a in arguments)


def is_charmc_module_tests(argv: list[str]) -> bool:
    """Whether every argument is a `.charmi` file of charmc/ (its in-file `test` blocks: `charmc test FILE`)."""
    return bool(argv) and all(a.endswith(".charmi") and a.startswith("charmc/") for a in argv)


STD_DIR = os.path.join(ROOT, "std")
STD_MODULE_SUGGESTIONS = 5


def std_module_names() -> list[str]:
    """Every std module, dotted (`std.os.sigcap` for std/os/sigcap.charmi), sorted."""
    found = glob.glob(os.path.join(STD_DIR, "**", "*.charmi"), recursive=True)
    return sorted("std." + os.path.relpath(f, STD_DIR).removesuffix(".charmi").replace(os.sep, ".") for f in found)


def std_module_name(arg: str) -> str | None:
    """`std/os/sigcap.charmi` or `std.os.sigcap` -> `std.os.sigcap`; None when `arg` names neither form."""
    if arg.startswith("std/") and arg.endswith(".charmi"):
        return arg.removesuffix(".charmi").replace("/", ".")
    if arg.startswith("std.") and BARE_NAME.match(arg):
        return arg
    return None


def is_std_module_tests(argv: list[str]) -> bool:
    """Whether every argument names a std module (`std.NAME` or `std/NAME.charmi`): its in-file `test` blocks."""
    return bool(argv) and all(std_module_name(a) for a in argv)


def std_module_files(argv: list[str]) -> list[str]:
    """The std/ files of the modules `argv` names; TestModuleError (one line, the closest names) for an unknown one."""
    known = std_module_names()
    files = []
    for arg in argv:
        name = std_module_name(arg) or arg
        if name not in known:
            close = difflib.get_close_matches(name, known, n=STD_MODULE_SUGGESTIONS, cutoff=0.5)
            raise TestModuleError(f"x test: no std module {name}" + (f"; closest: {' '.join(close)}" if close else ""))
        files += std_test_files(name)
    return files


def has_in_file_tests(path: str) -> bool:
    try:
        with open(os.path.join(ROOT, path), encoding="utf-8") as f:
            return IN_FILE_TEST.search(f.read()) is not None
    except OSError:
        return True  # charmc reports the missing file


def std_test_files(name: str) -> list[str]:
    """The files `charmc test` takes for std module `name`: its own file, plus the files of its sibling directory
    when the module is a facade (std/db/sqlite.charmi over std/db/sqlite/*.charmi) with no test blocks of its own."""
    stem = "std/" + name.removeprefix("std.").replace(".", "/")
    own = stem + ".charmi"
    if has_in_file_tests(own) or not os.path.isdir(os.path.join(ROOT, stem)):
        return [own]
    nested = glob.glob(os.path.join(ROOT, stem, "**", "*.charmi"), recursive=True)
    return sorted(f for f in (os.path.relpath(n, ROOT) for n in nested) if has_in_file_tests(f)) or [own]


def charmc_module_path(name: str) -> str | None:
    """`tools.debpkg` -> `charmc/src/tools/debpkg.charmi` when that file exists, else None."""
    if not BARE_NAME.match(name) or name.startswith(("std.", "pkg.", "tests.")):
        return None
    path = "charmc/src/" + name.replace(".", "/") + ".charmi"
    return path if os.path.isfile(os.path.join(ROOT, path)) else None


PKG_DIR = "pkg"


def is_pkg_target(arg: str) -> bool:
    """Whether `arg` names a first-party package (pkg/): `pkg/web`, `pkg/web/src/oidc.charmi`, `pkg.web`, `pkg.web.oidc`."""
    if arg.startswith(PKG_DIR + "/"):
        return arg.rstrip("/").endswith(".charmi") or "." not in arg
    return arg.startswith(PKG_DIR + ".") and bool(BARE_NAME.match(arg))


def pkg_target_path(arg: str) -> str:
    """The path `charmc test` takes for a pkg target: a package directory or one of its source files.  `pkg.P.M` is
    `pkg/P/src/M.charmi` (nested `pkg.P.a.b` is `pkg/P/src/a/b.charmi`); TestModuleError when nothing exists there."""
    if "/" in arg:
        candidates = [arg.rstrip("/")]
    else:
        package, *rest = arg.split(".")[1:]
        base = f"{PKG_DIR}/{package}"
        module = "/".join(rest)
        candidates = [f"{base}/src/{module}.charmi", f"{base}/{module}.charmi"] if rest else [base]
    for candidate in candidates:
        if os.path.exists(os.path.join(ROOT, candidate)):
            return candidate
    raise TestModuleError(f"x test: no package module {arg} (looked for {', '.join(candidates)})")


def llvm_link_words() -> list[str]:
    """The `--link-arg=` words charmc's own tests link LLVM with (std.llvm; tools/ci_charmc.sh passes the same):
    tools/llvm_static_build.py's static entry over LLVM-libc."""
    out = subprocess.run(["uv", "run", "python", os.path.join(ROOT, "tools", "llvm_config.py"), "--link", "static"],
                         capture_output=True, text=True, check=True, cwd=ROOT)
    return out.stdout.split()


KIND_CHARMC, KIND_STD, KIND_PKG, KIND_UNITTEST, KIND_CORPUS = "charmc", "std", "pkg", "unittest", "corpus"
CORPUS_VALUE_FLAGS = ("-j", "--jobs", "--compiler", "--timeout", "--compile-timeout", "--variants", "--also-variants",
                      "--cache-twice-remote")  # run_tests.py flags whose value is the next argument
CORPUS_MANIFEST = "charmi.toml"  # a directory holding one is one package test (run_tests.py's discover)
UNITTEST_NO_TESTS_RAN = 5  # unittest's exit status when nothing matched
IN_FILE_TEST = re.compile(r'^\s*test\s+"', re.MULTILINE)


@functools.cache
def corpus_test_names() -> tuple[str, ...]:
    """The names run_tests.py's `-k` matches: `run/x.charmi`, `reject/pkg/`, ... (every `.charmi` file outside a
    package test, so a few helper modules too: a superset, which only makes the no-match check lenient)."""
    names = []
    tests_dir = os.path.join(ROOT, "tests")
    for kind in CORPUS_DIRS:
        base = os.path.join(tests_dir, kind)
        for dirpath, dirnames, filenames in os.walk(base):
            rel = os.path.relpath(dirpath, tests_dir).replace(os.sep, "/")
            if dirpath != base and CORPUS_MANIFEST in filenames:
                names.append(rel + "/")
                dirnames[:] = []
                continue
            names += [f"{rel}/{fn}" for fn in filenames if fn.endswith(".charmi")]
    return tuple(names)


def matches_a_corpus_test(pattern: str) -> bool:
    """Whether run_tests.py's `-k pattern` (a substring of the test's name) selects any corpus test."""
    return any(pattern in name for name in corpus_test_names())


def corpus_filter(arg: str) -> str:
    """A bare corpus target as run_tests.py's `-k` value: `tests/run/x.charmi` is `run/x.charmi`."""
    return arg.removeprefix("tests/")


def unittest_module_file(arg: str) -> str | None:
    """The tests/PKG/NAME.py file of a unittest group's module argument (None for a flag or an unknown name)."""
    if arg.startswith("-"):
        return None
    try:
        module = (unittest_arguments([arg]) or [""])[0]
    except TestModuleError:
        return None
    path = os.path.join(ROOT, *module.split(".")) + ".py"
    return path if module.startswith("tests.") and os.path.isfile(path) else None


def unittest_test_ids(modules: list[str]) -> list[str]:
    """`tests.unit.test_x.SomeTests.test_y` for each test method the named modules define statically (tests a module
    generates at load time are missing: a pattern matching only those still goes to unittest, as no corpus test
    matches it)."""
    ids = []
    for arg in modules:
        path = unittest_module_file(arg)
        if path is None:
            continue
        module = os.path.relpath(path, ROOT).removesuffix(".py").replace(os.sep, ".")
        with open(path, encoding="utf-8") as f:
            tree = ast.parse(f.read(), path)
        for cls in (n for n in tree.body if isinstance(n, ast.ClassDef)):
            ids += [f"{module}.{cls.name}.{fn.name}" for fn in cls.body
                    if isinstance(fn, (ast.FunctionDef, ast.AsyncFunctionDef)) and fn.name.startswith("test")]
    return ids


def unittest_pattern_matches(pattern: str, test_id: str) -> bool:
    """unittest's `-k`: an fnmatch pattern, a bare word being `*word*`."""
    return fnmatch.fnmatchcase(test_id, pattern if "*" in pattern else f"*{pattern}*")


def target_kind(arg: str) -> str:
    if is_charmc_module_tests([arg]):
        return KIND_CHARMC
    if std_module_name(arg):
        return KIND_STD
    if is_pkg_target(arg):
        return KIND_PKG
    if names_a_test_module(arg) or arg in UNITTEST_FLAGS:
        return KIND_UNITTEST
    return KIND_CORPUS  # a corpus name, path or run_tests.py flag


def split_test_targets(argv: list[str]) -> dict[str, list[str]]:
    """`argv` grouped by the runner that takes each argument, in the order the kinds first appear: charmc in-file test
    files (`charmc/src/x.charmi`), std modules (`std.NAME`), unittest modules and files (with unittest flags), corpus
    filters for run_tests.py (bare names and paths become `-k NAME`; run_tests.py flags keep their values).  A
    `-k PATTERN` that matches a corpus test's name filters the corpus only, so a named module still runs whole
    (2026-11-15: `-k units_convert ... tests.lsp.test_distinct` ran 1 of the module's 29 tests); otherwise it is a
    unittest name filter when it matches a test of a named module, or when a module is named at all (the tests a
    module generates at load time), else a corpus filter (where the no-match check reports it)."""
    groups: dict[str, list[str]] = {}
    patterns: list[str] = []
    following_k = False
    args = iter(argv)
    for arg in args:
        if arg == "-k":
            value = next(args, None)
            if value is None:
                raise TestModuleError("x test: -k needs a pattern")
            following_k = True
            if (path := charmc_module_path(value)):
                groups.setdefault(KIND_CHARMC, []).append(path)
            elif names_a_test_module(value) and unittest_module_file(value):
                groups.setdefault(KIND_UNITTEST, []).append(value)  # `-k tests.unit.test_x` names the module
            else:
                patterns.append(value)
            continue
        if (path := charmc_module_path(arg)) and not names_a_test_module(arg):
            groups.setdefault(KIND_CHARMC, []).append(path)  # `tools.debpkg`, `-k tools.debpkg` too
            continue
        kind = target_kind(arg)
        if following_k and kind == KIND_CORPUS and not arg.startswith("-"):
            patterns.append(arg)  # `-k A B C` is `-k A -k B -k C`
            continue
        following_k = False
        if kind == KIND_CORPUS and arg in CORPUS_VALUE_FLAGS:
            groups.setdefault(kind, []).extend([arg, *(v for v in [next(args, None)] if v is not None)])
        elif kind == KIND_CORPUS and not arg.startswith("-"):
            groups.setdefault(kind, []).extend(["-k", corpus_filter(arg)])
        else:
            groups.setdefault(kind, []).append(arg)
    modules = groups.get(KIND_UNITTEST, [])
    test_ids = unittest_test_ids(modules)
    has_module = any(not a.startswith("-") for a in modules)
    for pattern in patterns:
        in_unittest = any(unittest_pattern_matches(pattern, i) for i in test_ids)
        in_corpus = matches_a_corpus_test(pattern)
        if not in_corpus and (in_unittest or has_module):
            groups.setdefault(KIND_UNITTEST, []).extend(["-k", pattern])
        else:
            groups.setdefault(KIND_CORPUS, []).extend(["-k", pattern])
    return groups


def unmatched_targets(groups: dict[str, list[str]]) -> list[str]:
    """The targets that select no test: corpus filters matching no corpus test's name, std modules and charmc files
    without a `test` block (unittest's own no-match is its exit status 5, after it ran)."""
    unmatched = []
    corpus = iter(groups.get(KIND_CORPUS, []))
    for flag in corpus:
        value = next(corpus, None) if flag == "-k" or flag in CORPUS_VALUE_FLAGS else None
        if flag == "-k" and value is not None and not matches_a_corpus_test(value):
            unmatched.append(f"-k {value}")
    for kind in (KIND_STD, KIND_PKG, KIND_CHARMC):
        for arg in groups.get(kind, []):
            if kind == KIND_PKG:
                try:
                    path = pkg_target_path(arg)
                except TestModuleError:
                    unmatched.append(arg)
                    continue
                if os.path.isdir(os.path.join(ROOT, path)):
                    continue  # a package directory: charmc test finds its blocks
            elif kind == KIND_STD:
                try:
                    path = std_module_files([arg])[0]
                except TestModuleError:
                    unmatched.append(arg)  # no such std module: it selects no test
                    continue
            else:
                path = arg
            if not has_in_file_tests(path):
                unmatched.append(arg)
    return unmatched


def test_group_plan(kind: str, argv: list[str]) -> tuple[str, list[str]]:
    """(the dry-run line, the command) of one group of targets; TestModuleError for a bad target."""
    if kind == KIND_CHARMC:
        return "charmc test " + " ".join(argv) + " <llvm link words>", [os.environ.get("CHARMC", "charmc"), "test", *argv]
    if kind == KIND_STD:
        files = std_module_files(argv)
        return "charmc test " + " ".join(files), [os.environ.get("CHARMC", "charmc"), "test", *files]
    if kind == KIND_PKG:
        paths = [pkg_target_path(a) for a in argv]
        return "charmc test " + " ".join(paths), [os.environ.get("CHARMC", "charmc"), "test", *paths]
    if kind == KIND_UNITTEST:
        arguments = unittest_arguments(argv)
        if arguments is None:
            bad = [a for a in argv if not a.startswith("-") and unittest_arguments([a]) is None]
            raise TestModuleError(f"x test: not a unittest module: {' '.join(bad)} (tests.PKG.test_x, tests/PKG/test_x.py "
                                  "or test_x)")
        return dry_run_line(arguments, argv, True), [*UV_TESTS, "-m", "unittest", *arguments]
    return dry_run_line([], argv, False), [*UV_TESTS, "tests/run_tests.py", *argv]


def group_result(kind: str, code: int) -> str:
    if code == 0:
        return f"{kind} passed"
    if kind == KIND_UNITTEST and code == UNITTEST_NO_TESTS_RAN:
        return f"{kind} FAILED (no test matched)"
    return f"{kind} FAILED (exit {code})"


def run_test_groups(plans: list[tuple[str, list[str]]], targets: dict[str, list[str]]) -> int:
    """Run each group's command in turn (stdout and stderr shared); one summary line, nonzero when any group failed.
    A unittest group that ran nothing (exit 5) also gets a line naming its targets."""
    results = []
    for kind, command in plans:
        if kind == KIND_CHARMC:
            command = [*command, *llvm_link_words()]
        code = subprocess.run(command, cwd=ROOT).returncode
        if kind == KIND_UNITTEST and code == UNITTEST_NO_TESTS_RAN:
            print("x test: no unittest test matched: " + " ".join(targets[kind]))
        results.append((kind, code))
    print("x test: " + ", ".join(group_result(kind, code) for kind, code in results))
    return max((code for _, code in results), default=0)


def offload_test(argv: list[str], groups: dict[str, list[str]]) -> int | None:
    """The exit code of `./x test ARGV` run on machost (tools/xcli/remote.py), None to run it here."""
    from xcli import remote

    return remote.maybe_offload(argv, groups)


def cmd_test(argv: list[str]) -> int:
    os.chdir(ROOT)
    raw_argv = argv
    argv = [a for a in argv if a not in ("--local", "--remote")]
    os.environ.setdefault("CHARMI_TIMEOUT_SCALE", GATE_TIMEOUT_SCALE)  # the gate's timeout margins (tools/coord/gate.sh)
    if not argv:
        return exec_or_report([os.path.join(ROOT, "ci.sh"), "--quick"])
    try:
        groups = split_test_targets(argv)
        plans = [(kind, test_group_plan(kind, args)) for kind, args in groups.items()]
        unmatched = unmatched_targets(groups)
    except TestModuleError as error:
        print(error, file=sys.stderr)
        return 2
    if unmatched:
        print("x test: FAILED: no test matched " + ", ".join(unmatched), file=sys.stderr)
        return 1
    if os.environ.get("CHARMI_X_DRY_RUN"):
        for _, (line, _command) in plans:
            print(line)
        return 0
    offloaded = offload_test(raw_argv, groups)
    if offloaded is not None:
        return offloaded
    ensure_test_charmc()  # sets CHARMC, which the commands above read at run time
    commands = [(kind, [os.environ["CHARMC"], *command[1:]] if kind in (KIND_CHARMC, KIND_STD, KIND_PKG) else command)
                for kind, (_line, command) in plans]
    if len(commands) == 1 and commands[0][0] != KIND_UNITTEST:  # one runner: it takes over this process
        kind, command = commands[0]
        return exec_or_report(command + (llvm_link_words() if kind == KIND_CHARMC else []))
    return run_test_groups(commands, groups)  # (unittest's exit 5 is reported, so it is not exec'd)


def check_files(argv: list[str]) -> list[str]:
    """The `.charmi` files `./x check` is asked about (empty: the whole-compiler check, which takes any flags);
    files with anything else beside them are a usage error."""
    files = [a for a in argv if a.endswith(".charmi")]
    if files and len(files) != len(argv):
        sys.exit("x check: pass only .charmi files (or nothing, for the whole-compiler check)")
    return files


def without_target_word(argv: list[str]) -> list[str]:
    """`./x check charmc` names the whole-compiler check (the default); the word is not a charmc argument."""
    return [a for a in argv if a != "charmc"]


def cmd_check(argv: list[str]) -> int:
    argv = without_target_word(argv)
    files = check_files(argv)
    if files:
        from xcli import lsp

        return lsp.check_files(files)
    compiler = find_fast_charmc()
    os.chdir(os.path.join(ROOT, "charmc"))
    return exec_or_report([compiler, "check", "src/main.charmi", "--stdlib", os.path.join(ROOT, "std"), *argv])


def fmt_arguments(argv: list[str]) -> tuple[list[str], list[str]]:
    """(flags, paths) for `charmc fmt`: the paths named, else the default trees.  Only .charmi files and directories
    are the formatter's; any other file raises FmtPathError, so nothing is formatted."""
    flags = [a for a in argv if a.startswith("-")]
    paths = [a for a in argv if not a.startswith("-")]
    for path in paths:
        if not path.endswith(".charmi") and not os.path.isdir(os.path.join(ROOT, path)):
            raise FmtPathError(f"x fmt: not a Charmi file or directory: {path} (Python is checked by ruff in ci.sh's lint)")
    return flags, paths or FMT_DEFAULT_PATHS


def cmd_fmt(argv: list[str]) -> int:
    try:
        flags, paths = fmt_arguments(argv)
    except FmtPathError as error:
        print(error, file=sys.stderr)
        return 2
    compiler = find_fast_charmc()
    stale = stale_source(compiler, ROOT) if compiler.endswith(os.path.join("build", "dev", "charmc")) else None
    if stale:
        print(f"x fmt: warning: build/dev/charmc is older than charmc/src (e.g. {os.path.relpath(stale, ROOT)}); "
              "if the formatter changed, `./x dev` first", file=sys.stderr)
    os.chdir(ROOT)
    return exec_or_report([compiler, "fmt", *flags, *paths])


HANDLERS = {"check": cmd_check, "fmt": cmd_fmt, "test": cmd_test}


def main(cmd: str, argv: list[str]) -> int:
    return HANDLERS[cmd](argv)
