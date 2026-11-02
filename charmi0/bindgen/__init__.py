"""``charmi0 bindgen HEADER [-o OUT.charmi] [--target TRIPLE] [--clang-arg
ARG]... [--allow REGEX]... [--block REGEX]... [--link LIB] [--pub]``
(spec 7.2, 11 Phase 6 item 2; decisions D-340; docs/internals.md
"bindgen").

Generates Charmi declarations from a C header through libclang:
``clang_env.py`` finds and loads libclang, ``walk.py`` collects the
declarations, ``types.py`` maps C types, ``emit.py`` writes the module,
which is formatted with ``charmi0 fmt``'s formatter.  The bindings are raw:
every call stays ``unsafe``.

Exit status: 0 written; 1 the header does not parse (D007, nothing is
written) or cannot be read (D001); 2 usage errors, no libclang (D006), or
an internal error.
"""

from __future__ import annotations

import os
import re
import sys
import tempfile
import traceback

from .. import targets
from ..diagnostics import Diagnostics, SourceFile, Span, TooManyErrors

USAGE = """\
usage: charmi0 bindgen HEADER [-o OUT.charmi] [--target TRIPLE] [--clang-arg ARG]...
                      [--allow REGEX]... [--block REGEX]... [--link LIB] [--pub]
                      [--error-format=human|short]

  generate Charmi `extern "c"` declarations, `@repr(c)` types and constants
  from the C header HEADER through libclang (written to OUT, else stdout)

  --target TRIPLE     the ABI to bind for (`long` width, `char` signedness,
                      layouts; default: the host); passed to clang
  --clang-arg ARG     an extra clang argument (repeatable: -I, -D, --sysroot)
  --allow REGEX       bind only declarations whose C name, or whose header's
                      path or file name, the REGEX matches in full
                      (repeatable; default: the declarations of HEADER)
  --block REGEX       never bind a declaration whose C name the REGEX
                      matches in full (repeatable)
  --link LIB          emit `@link("LIB")`
  --pub               make the declarations `pub` (default `pub(package)`)

  every type the bound declarations reach is bound too; declarations Charmi
  cannot express are skipped with a `// skipped:` comment
  libclang: CHARMI_LIBCLANG, the PyPI wheel (`uv sync --group bindgen`),
  ctypes.util.find_library("clang"), then /usr/lib/llvm-*/lib
  exit status: 0 written, 1 the header has errors (nothing written), 2 usage
  errors or no libclang
"""


class UsageError(Exception):
    pass


def take(argv: list[str], i: int, flag: str) -> str:
    if i + 1 >= len(argv):
        raise UsageError(f"`{flag}` needs a value")
    return argv[i + 1]


def parse_args(argv: list[str]) -> tuple[object, str, bool]:
    """(options, error format, help)."""
    from .walk import Options
    opts = Options()
    fmt = "human"
    help_ = False
    headers: list[str] = []
    i = 0
    while i < len(argv):
        a = argv[i]
        value = ""
        flag = a
        if a.startswith("--") and "=" in a:
            flag = a[:a.index("=")]
            value = a[a.index("=") + 1:]
            if value == "":
                raise UsageError(f"`{flag}` needs a value")
        elif a in ("-o", "--target", "--clang-arg", "--allow", "--block", "--link", "--error-format"):
            value = take(argv, i, a)
            i += 1
        if a == "-h" or a == "--help":
            help_ = True
        elif flag == "-o":
            opts.output = value
        elif flag == "--target":
            opts.target = value
        elif flag == "--clang-arg":
            opts.clang_args.append(value)
        elif flag == "--allow" or flag == "--block":
            try:
                re.compile(value)
            except re.error as exc:
                raise UsageError(f"`{flag} {value}` is not a valid regular expression: {exc}")
            if flag == "--allow":
                opts.allow.append(value)
            else:
                opts.block.append(value)
        elif flag == "--link":
            if re.fullmatch(r"[A-Za-z0-9_][A-Za-z0-9_.+-]*", value) is None:
                raise UsageError(f"`--link {value}` must be a library name such as `z` (it becomes @link)")
            opts.link = value
        elif flag == "--pub" and value == "":
            opts.pub = True
        elif flag == "--error-format":
            fmt = value
        elif a.startswith("-") and a != "-":
            raise UsageError(f"unknown option `{a}`")
        else:
            headers.append(a)
        i += 1
    if help_:
        return opts, fmt, True
    if fmt != "human" and fmt != "short":
        raise UsageError(f"invalid --error-format `{fmt}` (expected human or short)")
    if len(headers) != 1:
        raise UsageError("expected one HEADER" if len(headers) == 0 else "expected a single HEADER")
    opts.header = headers[0]
    if opts.target != "" and targets.arch_of_triple(opts.target) == "":
        raise UsageError(f"unsupported --target `{opts.target}` (x86_64-* or aarch64-*)")
    return opts, fmt, False


def clang_arguments(opts: object) -> list[str]:
    from . import clang_env
    args = ["-x", "c", "-std=gnu17"]
    host = targets.host_triple_guess()
    cross = False
    if opts.target != "":
        args += ["-target", opts.target]
        cross = (targets.arch_of_triple(opts.target) != targets.arch_of_triple(host)
                 or targets.os_of_triple(opts.target) != targets.os_of_triple(host))
    args += clang_env.include_args(cross)
    args += opts.clang_args
    return args


def error_span(path: str, line: int, col: int) -> Span | None:
    try:
        with open(path, "r", encoding="utf-8", errors="replace") as f:
            text = f.read()
    except OSError:
        return None
    sf = SourceFile(path, text)
    if line < 1 or line > len(sf.line_starts):
        return None
    off = sf.line_starts[line - 1] + max(col - 1, 0)
    if off > len(text):
        off = len(text)
    end = off + 1 if off < len(text) and text[off] != "\n" else off
    return Span(sf, off, end)


def generate(opts: object, diags: Diagnostics) -> str | None:
    """The formatted module, or None after reporting errors in
    ``diags``."""
    from . import clang_env, emit, walk
    from .. import fmt as fmtmod
    clang = clang_env.load()
    extra = clang_env.Extra(clang)
    w = walk.Walker(clang, extra, opts, clang_arguments(opts))
    if not w.parse():
        try:
            for e in w.errors:
                diags.error("D007", f"the C header does not parse: {e.message}", error_span(e.path, e.line, e.col),
                            label="clang reports an error here")
        except TooManyErrors:
            pass
        return None
    decls = w.run()
    emit.assign_names(decls)
    target = opts.target if opts.target != "" else targets.host_triple_guess()
    text = emit.Emitter(decls, opts, target).render()
    res = fmtmod.format_source(text, "<bindgen>")
    if res.status != fmtmod.OK:
        raise RuntimeError("the generated module does not format: " + res.diags.render("short") + "\n" + text)
    return res.text


def write_atomic(path: str, text: str) -> None:
    d = os.path.dirname(os.path.abspath(path))
    fd, tmp = tempfile.mkstemp(prefix=".bindgen-", dir=d)
    try:
        with os.fdopen(fd, "w", encoding="utf-8") as f:
            f.write(text)
        os.replace(tmp, path)
    except BaseException:
        try:
            os.unlink(tmp)
        except OSError:
            pass
        raise


def main(argv: list[str]) -> int:
    try:
        return main_inner(argv)
    except KeyboardInterrupt:
        return 130
    except Exception as exc:  # never a bare traceback
        sys.stderr.write(f"error[I001]: internal error in charmi0 bindgen: {type(exc).__name__}: {exc}\n"
                         f" = note: traceback:\n{traceback.format_exc()}")
        return 2


def main_inner(argv: list[str]) -> int:
    from . import clang_env
    try:
        opts, fmt, help_ = parse_args(argv)
    except UsageError as exc:
        sys.stderr.write(f"error: {exc}\n\n{USAGE}")
        return 2
    if help_:
        sys.stdout.write(USAGE)
        return 0
    diags = Diagnostics()
    if not os.path.isfile(opts.header):
        diags.error("D001", f"cannot read C header `{opts.header}`", None)
        sys.stderr.write(diags.render(fmt))
        return 1
    try:
        text = generate(opts, diags)
    except clang_env.EnvError as exc:
        notes = []
        if len(exc.tried) > 0:
            notes.append("tried " + ", ".join(exc.tried))
        for h in clang_env.FIX_HINTS:
            notes.append("to fix it: " + h)
        diags.error("D006", f"libclang is not available: {exc.message}", None, notes=notes)
        sys.stderr.write(diags.render(fmt))
        return 2
    if text is None:
        sys.stderr.write(diags.render(fmt))
        return 1
    if opts.output == "":
        sys.stdout.write(text)
    else:
        try:
            write_atomic(opts.output, text)
        except OSError as exc:
            sys.stderr.write(f"error: cannot write `{opts.output}`: {exc}\n")
            return 2
    return 0
