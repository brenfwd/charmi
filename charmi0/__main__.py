"""Command-line interface: ``python -m charmi0 build|run|check|test``.

::

    python -m charmi0 build FILE... [-o OUT] [-O0|-O2|-Os] [-g|-g0] [--emit-llvm[=PATH]] [--target TRIPLE] [--error-format=human|short] [--stdlib DIR]
    python -m charmi0 run FILE... [build flags] [-- program args]
    python -m charmi0 check FILE... [--dump-cir] [--error-format=human|short] [--stdlib DIR]
    python -m charmi0 test ...

FILE is the entry module of a program; the modules it imports are found
from it (``import ./util`` next to FILE, ``import std.net`` in the
``--stdlib`` directory, default ``<repo>/std``; decisions D-084).

Exit status: 0 success; 1 compile errors (diagnostics on stderr); 2 usage or
internal errors (``I001``).  ``run`` exits with the program's exit status.
Defaults (decisions D-031): ``build`` writes ``./<stem>``; ``--emit-llvm``
without a path writes the output path with its extension replaced by ``.ll``
(``run``: ``./<stem>.ll``).  ``-g`` emits DWARF debug information, at any
optimization level; it is off unless given (``-g0`` turns it off again;
decisions D-098).  Several FILEs (e.g. ``run tests/run/*.charmi``,
spec 10) are handled one after another, each under a ``==> FILE <==`` header
on stdout; the exit status is that of the first file that failed (D-046).
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import traceback

from . import cir
from . import driver
from .diagnostics import Diagnostics

USAGE = """\
usage: python -m charmi0 <command> FILE [options]

commands:
  build FILE... [-o OUT] [-O0|-O2|-Os] [-g|-g0] [--emit-llvm[=PATH]] [--target TRIPLE]
             [--error-format=human|short] [--dump-cir] [--stdlib DIR]
      compile FILE (and the modules it imports) to a native executable
      (default: ./<stem>); -g adds DWARF debug information (off by default
      at every optimization level; -g0 turns it off)
  run FILE... [build options] [-- program args]
      build to a temporary directory and run it; exits with its status
  check FILE... [--dump-cir] [--error-format=human|short] [--stdlib DIR]
      front end and CIR checks only (no code generation)

  --stdlib DIR: where `import std.name` looks for name.charmi or
  name/mod.charmi (default: the std directory of this repository)

  several FILEs are processed in order (each under a `==> FILE <==` header);
  -o and --emit-llvm=PATH need a single FILE
  test ...
      run `test` blocks (arrives with std.testing in phase 5)

exit status: 0 success, 1 compile errors, 2 usage or internal errors
"""

COMMANDS = ("build", "run", "check", "test")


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
        self.target: str | None = None
        self.error_format = "human"
        self.dump_cir = False
        self.stdlib: str | None = None  # --stdlib DIR (None: resolve.default_stdlib)
        self.program_args: list[str] = []
        self.help = False
        self.rest: list[str] = []  # arguments of `test`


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
    if first == "test":
        args.rest = argv[1:]
        return args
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
        elif a == "--target":
            args.target = take_value(argv, i, a)
            i += 1
        elif a.startswith("--target="):
            args.target = a[len("--target="):]
        elif a == "--error-format":
            args.error_format = take_value(argv, i, a)
            i += 1
        elif a.startswith("--error-format="):
            args.error_format = a[len("--error-format="):]
        elif a == "--dump-cir":
            args.dump_cir = True
        elif a == "--stdlib":
            args.stdlib = take_value(argv, i, a)
            i += 1
        elif a.startswith("--stdlib="):
            args.stdlib = a[len("--stdlib="):]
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
    if args.stdlib is not None and not args.stdlib:
        raise UsageError("`--stdlib` needs a directory")
    if len(args.files) == 0:
        raise UsageError(f"`{args.command}` needs a FILE")
    if len(args.files) > 1:
        for f in args.files:
            if not f.endswith(".charmi"):
                if args.command == "run":
                    raise UsageError(f"unexpected argument `{f}` (put program arguments after `--`)")
                raise UsageError(f"unexpected argument `{f}` (several FILEs must all end in `.charmi`)")
        if args.output is not None:
            raise UsageError("`-o` needs a single FILE")
        if args.emit_llvm_path is not None:
            raise UsageError("`--emit-llvm=PATH` needs a single FILE")
    args.file = args.files[0]
    if args.command == "check":
        if args.output is not None:
            raise UsageError("`-o` is not valid with `check`")
        if args.emit_llvm:
            raise UsageError("`--emit-llvm` is not valid with `check`")
        if args.debug:
            raise UsageError("`-g` is not valid with `check`")
    return args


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
    opts = driver.Options(
        opt_level=args.opt_level,
        target_triple=args.target,
        emit_llvm_path=emit_llvm_path,
        output=output,
        check_only=check_only,
        stdlib=args.stdlib,
        debug=args.debug,
    )
    diags = Diagnostics()
    res = driver.compile_file(args.file, opts, diags)
    if args.dump_cir and res.program is not None:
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


def cmd_build(args: CliArgs) -> int:
    output = args.output
    if output is None:
        output = file_stem(args.file)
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


def cmd_run(args: CliArgs) -> int:
    emit_path = None
    if args.emit_llvm:
        emit_path = args.emit_llvm_path
        if emit_path is None:
            emit_path = file_stem(args.file) + ".ll"
    tmpdir = tempfile.mkdtemp(prefix="charmi0-run-")
    try:
        output = args.output
        if output is None:
            output = os.path.join(tmpdir, file_stem(args.file))
        res, diags = compile_with(args, output, emit_path, False)
        status = exit_status(diags)
        if status != 0:
            return status
        if not res.ok or res.exe_path is None:
            return 2
        exe = res.exe_path
        if os.path.dirname(exe) == "":
            exe = os.path.join(".", exe)
        return driver.run_executable(exe, args.program_args)
    finally:
        shutil.rmtree(tmpdir, ignore_errors=True)


def run_command(args: CliArgs) -> int:
    """``build``/``run``/``check`` for ``args.file``."""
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
    sys.stderr.write(
        "charmi0 test: `test` blocks arrive with std.testing in roadmap phase 5; nothing to run\n"
    )
    return 0


def main(argv: list[str]) -> int:
    try:
        args = parse_args(argv)
    except UsageError as exc:
        sys.stderr.write(f"error: {exc}\n\n{USAGE}")
        return 2
    if args.help:
        sys.stdout.write(USAGE)
        return 0
    try:
        if args.command == "test":
            return cmd_test(args)
        if len(args.files) == 1:
            return run_command(args)
        status = 0
        for path in args.files:
            args.file = path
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


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
