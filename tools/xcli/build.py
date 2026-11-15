"""./x check | fmt | test: the compiler lookup (find_fast_charmc, ensure_test_charmc) and the routing of `./x test`
arguments to unittest, tests/run_tests.py or the quick tier."""

from __future__ import annotations

import difflib
import fnmatch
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


def ensure_test_charmc() -> None:
    """Set CHARMC to the compiler to test against: build/dev/charmc if built, else tests/compiler.py (bootstrapping)."""
    if is_executable(os.environ.get("CHARMC", "")):
        return
    dev = os.path.join(ROOT, "build", "dev", "charmc")
    if os.environ.get("CHARMI_USE_WASM_HEAD") != "1" and is_executable(dev):
        os.environ["CHARMC"] = dev
        stale = stale_source(dev, ROOT)
        if stale:
            print(f"x: warning: build/dev/charmc is older than charmc/src (e.g. {os.path.relpath(stale, ROOT)}); "
                  "tests run the OLD compiler: ./x dev", file=sys.stderr)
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


def names_a_corpus_test(name: str) -> bool:
    """Whether `name` is a bare word that is no test module but starts a corpus test's name (tests/run/NAME.charmi,
    tests/reject/NAME*, tests/test/NAME*, ...)."""
    return bool(BARE_NAME.match(name)) and not test_module_packages(name) and any(
        glob.glob(os.path.join(ROOT, "tests", kind, glob.escape(name) + "*")) for kind in CORPUS_DIRS)


def names_a_test_module(arg: str) -> bool:
    """Whether `arg` names a unittest module or file (`tests.x.y`, `tests/x/test_y.py`, `test_y`)."""
    return arg.startswith(("tests.", "test_")) or any(fnmatch.fnmatchcase(arg, p) for p in MODULE_FILE_PATTERNS)


def corpus_filter_arguments(argv: list[str]) -> list[str]:
    """`argv` with each bare corpus test name turned into `-k NAME` (run_tests.py takes only -k filters, repeatable)."""
    out: list[str] = []
    rest: list[str] = []
    converted = False
    args = iter(argv)
    following_k = False
    for arg in args:
        if following_k and not arg.startswith("-") and not names_a_test_module(arg):
            kept = ["-k", arg]  # `-k A B C` is `-k A -k B -k C`
            rest += kept
            out += kept
            continue
        elif arg == "-k":  # its value is a pattern, whatever it looks like
            value = next(args, None)
            kept = [arg] if value is None else [arg, value]
            rest += kept
            out += kept
            following_k = value is not None
            continue
        elif names_a_corpus_test(arg):
            out += ["-k", arg]
            converted = True
        else:
            rest.append(arg)
            out.append(arg)
        following_k = False
    return out


def unittest_arguments(argv: list[str]) -> list[str] | None:
    """The `python -m unittest` arguments when every argument names a unittest module, file or flag; else None
    (a run_tests.py corpus filter).  A bare `test_foo` is resolved to its module (TestModuleError when it cannot be);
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


def names_a_module(arguments: list[str]) -> bool:
    """Whether a dotted `tests.*` module is among unittest `arguments` (a `-k` value is a pattern, not a module)."""
    return any(a.startswith("tests.") and not isinstance(a, Pattern) for a in arguments)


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
        files.append("std/" + name.removeprefix("std.").replace(".", "/") + ".charmi")
    return files


def llvm_link_words() -> list[str]:
    """The `--link-arg=` words charmc's own tests link LLVM with (std.llvm; tools/ci_charmc.sh passes the same)."""
    out = subprocess.run(["uv", "run", "python", os.path.join(ROOT, "tools", "llvm_config.py"), "--link", "static"],
                         capture_output=True, text=True, check=True, cwd=ROOT)
    return out.stdout.split()


KIND_CHARMC, KIND_STD, KIND_UNITTEST, KIND_CORPUS = "charmc", "std", "unittest", "corpus"


def split_test_targets(argv: list[str]) -> dict[str, list[str]]:
    """`argv` grouped by the runner that takes each argument, in the order the kinds first appear: charmc in-file test
    files, std modules, unittest modules (with unittest flags), corpus filters (bare names, run_tests.py flags).  A
    `-k PATTERN` belongs to the unittest group when a module is named (unittest's name filter), else to the corpus
    group."""
    groups: dict[str, list[str]] = {}
    filters: list[str] = []
    has_module = any(names_a_test_module(a) for a in argv)
    following_k = False
    args = iter(argv)
    for arg in args:
        if arg == "-k":
            value = next(args, None)
            filters += [arg] if value is None else [arg, value]
            following_k = value is not None
            continue
        if following_k and not arg.startswith("-") and not names_a_test_module(arg) and not std_module_name(arg):
            filters += ["-k", arg]  # `-k A B C` is `-k A -k B -k C`
            continue
        following_k = False
        if is_charmc_module_tests([arg]):
            kind = KIND_CHARMC
        elif std_module_name(arg):
            kind = KIND_STD
        elif names_a_test_module(arg) or arg in UNITTEST_FLAGS:
            kind = KIND_UNITTEST
        else:
            kind = KIND_CORPUS  # a bare corpus name or a run_tests.py flag
        groups.setdefault(kind, []).append(arg)
    if filters:
        groups.setdefault(KIND_UNITTEST if has_module else KIND_CORPUS, []).extend(filters)
    return groups


def test_group_plan(kind: str, argv: list[str]) -> tuple[str, list[str]]:
    """(the dry-run line, the command) of one group of targets; TestModuleError for a bad target."""
    if kind == KIND_CHARMC:
        return "charmc test " + " ".join(argv) + " <llvm link words>", [os.environ.get("CHARMC", "charmc"), "test", *argv]
    if kind == KIND_STD:
        files = std_module_files(argv)
        return "charmc test " + " ".join(files), [os.environ.get("CHARMC", "charmc"), "test", *files]
    if kind == KIND_UNITTEST:
        arguments = unittest_arguments(argv) or []
        return dry_run_line(arguments, argv, True), [*UV_TESTS, "-m", "unittest", *arguments]
    routed = corpus_filter_arguments(argv)
    return dry_run_line([], routed, False), [*UV_TESTS, "tests/run_tests.py", *routed]


def run_test_groups(plans: list[tuple[str, list[str]]]) -> int:
    """Run each group's command in turn (stdout and stderr shared); one summary line, nonzero when any group failed."""
    results = []
    for kind, command in plans:
        if kind == KIND_CHARMC:
            command = [*command, *llvm_link_words()]
        results.append((kind, subprocess.run(command, cwd=ROOT).returncode))
    print("x test: " + ", ".join(f"{kind} {'passed' if code == 0 else f'FAILED (exit {code})'}" for kind, code in results))
    return max((code for _, code in results), default=0)


def cmd_test(argv: list[str]) -> int:
    os.chdir(ROOT)
    os.environ.setdefault("CHARMI_TIMEOUT_SCALE", GATE_TIMEOUT_SCALE)  # the gate's timeout margins (tools/coord/gate.sh)
    if not argv:
        return exec_or_report([os.path.join(ROOT, "ci.sh"), "--quick"])
    try:
        groups = split_test_targets(argv)
        plans = [(kind, test_group_plan(kind, args)) for kind, args in groups.items()]
    except TestModuleError as error:
        print(error, file=sys.stderr)
        return 2
    if os.environ.get("CHARMI_X_DRY_RUN"):
        for _, (line, _command) in plans:
            print(line)
        return 0
    ensure_test_charmc()  # sets CHARMC, which the commands above read at run time
    commands = [(kind, [os.environ["CHARMC"], *command[1:]] if kind in (KIND_CHARMC, KIND_STD) else command)
                for kind, (_line, command) in plans]
    if len(commands) == 1:  # one runner: it takes over this process
        kind, command = commands[0]
        return exec_or_report(command + (llvm_link_words() if kind == KIND_CHARMC else []))
    return run_test_groups(commands)


def check_files(argv: list[str]) -> list[str]:
    """The `.charmi` files `./x check` is asked about (empty: the whole-compiler check, which takes any flags);
    files with anything else beside them are a usage error."""
    files = [a for a in argv if a.endswith(".charmi")]
    if files and len(files) != len(argv):
        sys.exit("x check: pass only .charmi files (or nothing, for the whole-compiler check)")
    return files


def cmd_check(argv: list[str]) -> int:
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
