"""Compiling a run/test case's variants: C objects, bindgen, host skips."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys

from .expectations import Expectations, parse_expectations
from .process import Options, ProcResult, run_compiler, run_process
from .constants import ROOT, TIMEOUT_SCALE
from .cases import TestCase
from .util import command_line, read_file, read_source


class Build:
    """One flag set's compile of a run/test case: the command line it
    stands for (``cmd``), what the compiler printed and exited with
    (``comp``), and for ``build`` the executable it was asked to write and
    the directory the program runs in."""

    def __init__(self, cmd: str, comp: ProcResult, exe: str, run_dir: str) -> None:
        self.cmd = cmd
        self.comp = comp
        self.exe = exe
        self.run_dir = run_dir


def variant_argv(case: TestCase, opts: Options, flags: list[str], exe: str) -> list[str]:
    """The compiler arguments of one flag set's compile (without
    ``opts.compiler``): ``build ... -o EXE`` for a run test, ``test ...``
    for a `tests/test` case."""
    if case.kind == "test":
        return ["test"] + case.target() + ["--error-format=short"] + flags + case.compiler_flags()
    return ["build"] + case.target() + ["-o", exe, "--error-format=short"] + flags + case.compiler_flags()


def compile_timeout(case: TestCase, opts: Options) -> float:
    """Seconds one flag set's compile may take (``charmc test`` runs the
    tests too)."""
    if case.kind == "test":
        return opts.compile_timeout + opts.run_timeout
    return opts.compile_timeout


def c_compiler() -> list[str]:
    cc = os.environ.get("CC", "").strip()
    if cc:
        return cc.split()
    if shutil.which("clang") is not None:
        return ["clang"]
    return ["cc"]


def c_objects(case: TestCase, sets: list[list[str]], tmp: str) -> tuple[list[list[str]], str]:
    """The `// c-source:` files of ``case`` (phase 6a, D-338) compiled with
    ``cc -c`` at each flag set's -O level (-g too): per set the
    ``--link-arg=OBJ`` words to add, and the compiler's output if a C file
    failed to compile ("" otherwise)."""
    try:
        exp = parse_expectations(read_source(case.path))
    except OSError:
        return [[] for _ in sets], ""
    if len(exp.c_sources) == 0:
        return [[] for _ in sets], ""
    base = os.path.dirname(case.path)
    out: list[list[str]] = []
    made: dict[str, str] = {}
    for flags in sets:
        level = "-O0"
        debug = False
        for f in flags:
            if f in ("-O0", "-O2", "-Os"):
                level = f
            elif f == "-g":
                debug = True
            elif f == "-g0":
                debug = False
        words: list[str] = []
        for k, src in enumerate(exp.c_sources):
            key = f"{k}{level}{'-g' if debug else ''}"
            obj = made.get(key)
            if obj is None:
                obj = os.path.join(tmp, f"c{key}.o")
                cmd = c_compiler() + ["-c", "-fPIC", level, os.path.join(base, src), "-o", obj]
                if debug:
                    cmd.append("-g")
                try:
                    proc = subprocess.run(cmd, stdout=subprocess.PIPE, stderr=subprocess.STDOUT, text=True,
                                          timeout=60 * TIMEOUT_SCALE)
                except (OSError, subprocess.TimeoutExpired) as exc:
                    return out, f"$ {' '.join(cmd)}\n{exc}"
                if proc.returncode != 0:
                    return out, f"$ {' '.join(cmd)}\n{proc.stdout}"
                made[key] = obj
            words.append("--link-arg=" + obj)
        out.append(words)
    return out, ""




def host_names() -> tuple[str, str]:
    """(architecture, OS) of this machine, as `// run-hosts:` names them."""
    import platform
    arch = {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())
    return arch, ("macos" if sys.platform == "darwin" else "linux")


def host_skip(exp: Expectations, host: tuple[str, str] | None = None) -> str:
    """Why ``exp``'s `// run-hosts:` skips the test here ("" to run it)."""
    if len(exp.hosts) == 0:
        return ""
    if host is None:
        host = host_names()
    if host[0] in exp.hosts or host[1] in exp.hosts:
        return ""
    return f"skipped: `// run-hosts: {' '.join(exp.hosts)}` (this host is {host[0]} {host[1]})"


def skip_bindgen() -> bool:
    """CHARMI_SKIP_BINDGEN=1: tests that need libclang are skipped (and say
    so), never silently otherwise (phase 6b, D-340)."""
    return os.environ.get("CHARMI_SKIP_BINDGEN", "") == "1"


def system_header(path: str, isfile=os.path.isfile, sdk_path=None) -> str:
    """``path`` (an absolute `// c-bindgen:` header such as
    ``/usr/include/zlib.h``), or on macOS -- whose system headers live in the
    SDK, not ``/usr/include`` -- the same header under ``xcrun
    --show-sdk-path`` when only that exists (decisions D-516)."""
    if isfile(path) or not path.startswith("/usr/include/"):
        return path
    if sdk_path is None:
        sdk_path = macos_sdk_path
    sdk = sdk_path()
    if sdk != "":
        cand = sdk.rstrip("/") + path
        if isfile(cand):
            return cand
    return path


def macos_sdk_path() -> str:
    """``xcrun --show-sdk-path`` on macOS, else ""."""
    if sys.platform != "darwin" or shutil.which("xcrun") is None:
        return ""
    try:
        p = subprocess.run(["xcrun", "--show-sdk-path"], stdout=subprocess.PIPE, stderr=subprocess.DEVNULL,
                           text=True, timeout=30)
    except (OSError, subprocess.SubprocessError):
        return ""
    return p.stdout.strip() if p.returncode == 0 else ""


def bindgen_modules(case: TestCase, tmp: str, opts: Options) -> tuple[list[str], str]:
    """Run the `// c-bindgen:` directives of ``case`` (phase 6b, D-340):
    the compiler flags that find the generated modules (``-I DIR``), and
    bindgen's output if one failed ("" otherwise)."""
    try:
        exp = parse_expectations(read_source(case.path))
    except OSError:
        return [], ""
    if len(exp.bindgens) == 0:
        return [], ""
    out_dir = os.path.join(tmp, "bindgen")
    os.makedirs(out_dir, exist_ok=True)
    base = os.path.dirname(case.path)
    for words in exp.bindgens:
        args = list(words)
        if not os.path.isabs(args[0]):
            args[0] = os.path.join(base, args[0])
        else:
            args[0] = system_header(args[0])
        for k in range(len(args) - 1):
            if args[k] == "-o":
                args[k + 1] = os.path.join(out_dir, args[k + 1])  # a module path below the root: `c/zlib.charmi`
                os.makedirs(os.path.dirname(args[k + 1]), exist_ok=True)
        argv = list(opts.compiler) + ["bindgen"] + args
        res = run_process(argv, 120, ROOT)
        if res.timed_out or res.start_error != "" or res.returncode != 0:
            return [], f"$ {command_line(argv)}\n{res.start_error}{res.stdout}{res.stderr}"
    return ["-I", out_dir], ""


def compile_variants(case: TestCase, opts: Options, sets: list[list[str]], tmp: str,
                     hooks: dict | None = None) -> list[Build]:
    """Compile ``case`` once per flag set into ``tmp``.  With several sets
    the front end runs once (``charmc build|test --variants``): every
    set's output and exit status are what its own compile prints and exits
    with, which ``judge_variant`` checks as before (and, with ``hooks``,
    that compile also runs those checks: tests/corpus_hooks.py).
    `// c-source:` objects join each set as `--link-arg=OBJ` (phase 6a,
    D-338)."""
    extra, c_error = c_objects(case, sets, tmp)
    if c_error != "":
        failed: list[Build] = []
        for flags in sets:
            comp = ProcResult()
            comp.returncode = 2
            comp.stderr = "the `// c-source:` helper did not compile:\n" + c_error
            failed.append(Build("cc", comp, "", tmp))
        return failed
    bind_flags, bind_error = bindgen_modules(case, tmp, opts)
    if bind_error != "":
        failed = []
        for flags in sets:
            comp = ProcResult()
            comp.returncode = 2
            comp.stderr = "the `// c-bindgen:` bindings were not generated:\n" + bind_error
            failed.append(Build("bindgen", comp, "", tmp))
        return failed
    with_c: list[list[str]] = []
    for k, flags in enumerate(sets):
        with_c.append(list(flags) + extra[k])
    sets = with_c
    builds: list[Build] = []
    if len(sets) == 1 or not opts.share_front_end:
        for k, flags in enumerate(sets):
            d = tmp if len(sets) == 1 else os.path.join(tmp, str(k))
            os.makedirs(d, exist_ok=True)
            exe = os.path.join(d, "a.out")
            args = variant_argv(case, opts, flags, exe) + bind_flags
            comp = run_compiler(opts, args, compile_timeout(case, opts), case.cwd)
            builds.append(Build(command_line(opts.compiler + args), comp, exe, d))
        return builds
    vdir = os.path.join(tmp, "variants")
    args = [case.kind if case.kind == "test" else "build"] + case.target() + ["--error-format=short", "--variants",
                                                                              ";".join(" ".join(f) for f in sets),
                                                                              "-o", vdir] + case.compiler_flags()
    args += bind_flags
    whole = run_compiler(opts, args, compile_timeout(case, opts) * len(sets), case.cwd, hooks)
    for k, flags in enumerate(sets):
        base = os.path.join(vdir, str(k))
        exe = os.path.join(base, "a.out")
        try:
            for name in os.listdir(base):
                if not name.endswith(".dSYM"):  # macOS: a -g build's debug information beside it
                    exe = os.path.join(base, name)
            # one program name for every build (a usage line prints argv[0]): what the other builds call it
            if os.path.basename(exe) != "a.out" and not os.path.isdir(exe):
                os.replace(exe, os.path.join(base, "a.out"))
                exe = os.path.join(base, "a.out")
        except OSError:
            pass
        cmd = command_line(opts.compiler + variant_argv(case, opts, flags, os.path.join(base, "a.out")))
        comp = ProcResult()
        status = read_file(base + ".status")
        if status is not None and status.strip().lstrip("-").isdigit():
            comp.returncode = int(status.strip())
            comp.stdout = read_file(base + ".stdout") or ""
            comp.stderr = read_file(base + ".stderr") or ""
        elif whole.timed_out:
            comp.timed_out = True
        else:
            # Stopped before this set (a usage error, an unreadable
            # charmi.toml, a crash): what the compiler printed, as a compile
            # with only this set's flags would have.
            comp = whole
        builds.append(Build(cmd, comp, exe, base))
    return builds
