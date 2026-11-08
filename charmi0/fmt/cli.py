"""``charmi0 fmt [--check] [--error-format=human|short] [FILE|DIR|-]...``
(spec 11 Phase 5.2; decisions D-309, D-310).

* FILE is formatted in place; DIR is walked recursively for ``*.charmi``
  in sorted order (dot-directories, ``node_modules`` and symlinked
  directories skipped, paths deduplicated by real path); with no path the
  package around the current directory -- its ``[source] roots`` and its
  ``tests/`` -- is formatted; ``-`` reads stdin and writes stdout.
* ``--check`` writes nothing: a unified diff per file that would change on
  stdout, ``N of M files would be reformatted`` on stderr.
* Exit status: 0 everything is (or already was) formatted; 1 ``--check``
  found unformatted files, or a file does not parse or holds a lone
  ``\\r``; 2 usage or I/O errors, a non-UTF-8 file, or I001.

An unchanged file is never written (its mtime stays); a changed one is
written atomically (``write_atomic``).  This module imports neither the
driver nor codegen (llvmlite).
"""

from __future__ import annotations

import difflib
import os
import shutil
import sys
import tempfile

from .. import project
from ..diagnostics import Diagnostics
from . import FormatResult, INTERNAL, LONE_CR, OK, SKIPPED, SYNTAX, format_source

USAGE = """\
usage: charmi0 fmt [--check] [--error-format=human|short] [FILE|DIR|-]...

  format FILE in place, every .charmi file below DIR, or stdin (-) to
  stdout; without a path, every .charmi file of the package around the
  current directory (its [source] roots and its tests/ directory)

  --check                  write nothing: print a diff for each file that
                           would change and exit 1 if any would
  --error-format=FORMAT    human (default) or short, for syntax errors

  a file with `// fmt: ignore-file` as its first or last line is skipped
  exit status: 0 formatted, 1 unformatted (--check) or syntax errors,
  2 usage, I/O or internal errors
"""


class Options:
    def __init__(self) -> None:
        self.check = False
        self.error_format = "human"
        self.paths: list[str] = []
        self.stdin = False


class UsageError(Exception):
    pass


def parse(argv: list[str]) -> Options:
    o = Options()
    for a in argv:
        if a == "--check":
            o.check = True
        elif a.startswith("--error-format="):
            v = a[len("--error-format="):]
            if v != "human" and v != "short":
                raise UsageError(f"unknown --error-format `{v}` (expected human or short)")
            o.error_format = v
        elif a == "-":
            o.stdin = True
        elif a == "-h" or a == "--help":
            raise UsageError("")
        elif a.startswith("-"):
            if a == "-I" or a.startswith("--stdlib") or a == "--path" or a.startswith("-I"):
                raise UsageError(f"`{a}` is not a `fmt` option: the formatter never resolves imports")
            raise UsageError(f"`{a}` is not a `fmt` option (only --check and --error-format)")
        else:
            o.paths.append(a)
    if o.stdin and len(o.paths) > 0:
        raise UsageError("`-` (stdin) cannot be combined with other paths")
    return o


# charmi0, and so its formatter, is frozen at the tag charmi0-seed-1 (phase 8za):
# a syntax error may be language that only charmc accepts.
FROZEN_NOTE = ("note: charmi0 fmt is frozen at charmi0-seed-1; syntax added later is not supported "
               "(docs/bootstrap.md)\n")


def walk_dir(d: str, out: list[str], seen: set[str]) -> None:
    """The ``*.charmi`` files below ``d``, sorted; dot-directories,
    ``node_modules`` and symlinked directories are skipped."""
    for dirpath, dirnames, filenames in os.walk(d):
        keep: list[str] = []
        for dn in sorted(dirnames):
            if dn.startswith(".") or dn == "node_modules":
                continue
            if os.path.islink(os.path.join(dirpath, dn)):
                continue
            keep.append(dn)
        dirnames[:] = keep
        for fn in sorted(filenames):
            if fn.endswith(".charmi"):
                add_file(os.path.join(dirpath, fn), out, seen)


def add_file(p: str, out: list[str], seen: set[str]) -> None:
    rp = os.path.realpath(p)
    if rp in seen:
        return
    seen.add(rp)
    out.append(p)


def package_files() -> list[str] | None:
    """The files of the package around the current directory, or None
    outside a package."""
    mpath = project.find_manifest(".")
    if mpath is None:
        return None
    diags = Diagnostics()
    m = project.read_manifest(mpath, diags)
    if m is None:
        return None
    out: list[str] = []
    seen: set[str] = set()
    dirs: list[str] = []
    for r in m.roots:
        dirs.append(os.path.join(m.dir, r))
    dirs.append(os.path.join(m.dir, "tests"))
    for d in dirs:
        if os.path.isdir(d):
            walk_dir(d, out, seen)
    return out


def render_diags(diags: Diagnostics, error_format: str) -> str:
    return diags.render(error_format)


def unified(path: str, old: str, new: str, label_old: str, label_new: str) -> str:
    lines = difflib.unified_diff(old.splitlines(True), new.splitlines(True), label_old, label_new, n=3)
    out: list[str] = []
    for ln in lines:
        if not ln.endswith("\n"):
            ln += "\n\\ No newline at end of file\n"
        out.append(ln)
    return "".join(out)


def write_atomic(path: str, text: str) -> str | None:
    """Write ``text`` to ``path`` (through a symlink to its target) by a
    temporary file in the same directory, fsync and rename; the original is
    left intact on any failure.  Returns an error message or None."""
    target = os.path.realpath(path)
    if not os.access(target, os.W_OK):
        return f"cannot write `{path}`: permission denied"
    d = os.path.dirname(target)
    fd = -1
    tmp = ""
    try:
        fd, tmp = tempfile.mkstemp(prefix=".charmi-fmt-", suffix=".tmp", dir=d)
        data = text.encode("utf-8")
        view = 0
        while view < len(data):
            view += os.write(fd, data[view:])
        os.fsync(fd)
        os.close(fd)
        fd = -1
        shutil.copymode(target, tmp)
        replace_file(tmp, target)
        tmp = ""
    except OSError as exc:
        return f"cannot write `{path}`: {exc.strerror or exc}"
    finally:
        if fd >= 0:
            os.close(fd)
        if tmp != "":
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return None


def replace_file(tmp: str, target: str) -> None:
    """``os.replace`` (a separate function so a test can inject a crash
    between the write and the rename)."""
    os.replace(tmp, target)


class Run:
    def __init__(self, opts: Options):
        self.opts = opts
        self.status = 0
        self.changed = 0
        self.total = 0

    def bump(self, st: int) -> None:
        if st > self.status:
            self.status = st

    def report_result(self, path: str, r: FormatResult) -> bool:
        """The messages of a result that is not formatted text; True if
        the file can be written / diffed."""
        if r.status == SKIPPED:
            if self.opts.check:
                sys.stderr.write(f"skipped {path}\n")
            return False
        if r.status == SYNTAX:
            sys.stderr.write(render_diags(r.diags, self.opts.error_format))
            sys.stderr.write(f"error: {path} not formatted: it has syntax errors\n")
            sys.stderr.write(FROZEN_NOTE)
            self.bump(1)
            return False
        if r.status == LONE_CR:
            sys.stderr.write(f"error: {path} not formatted: it contains a carriage return that does not end a line\n")
            self.bump(1)
            return False
        if r.status == INTERNAL:
            sys.stderr.write(render_diags(r.diags, self.opts.error_format))
            sys.stderr.write(f"error: {path} not formatted\n")
            self.bump(2)
            return False
        return r.status == OK

    def file(self, path: str) -> None:
        self.total += 1
        try:
            with open(path, "rb") as f:
                data = f.read()
        except OSError as exc:
            sys.stderr.write(f"error: cannot read `{path}`: {exc.strerror or exc}\n")
            self.bump(2)
            return
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            sys.stderr.write(f"error: cannot read `{path}`: it is not valid UTF-8\n")
            self.bump(2)
            return
        r = format_source(text, path)
        if not self.report_result(path, r):
            return
        if not r.changed:
            return
        self.changed += 1
        if self.opts.check:
            sys.stdout.write(f"Diff in {path}:\n")
            sys.stdout.write(unified(path, text, r.text, path, path + " (formatted)"))
            self.bump(1)
            return
        err = write_atomic(path, r.text)
        if err is not None:
            sys.stderr.write(f"error: {err}\n")
            self.bump(2)

    def stdin(self) -> None:
        data = sys.stdin.buffer.read()
        try:
            text = data.decode("utf-8")
        except UnicodeDecodeError:
            sys.stderr.write("error: cannot read `<stdin>`: it is not valid UTF-8\n")
            self.bump(2)
            return
        r = format_source(text, "<stdin>")
        ok = self.report_result("<stdin>", r)
        if self.opts.check:
            if ok and r.changed:
                sys.stdout.write(unified("<stdin>", text, r.text, "<stdin>", "<stdin> (formatted)"))
                self.bump(1)
            return
        if ok:
            sys.stdout.write(r.text)
        elif r.status == SKIPPED or r.status == LONE_CR:
            sys.stdout.write(text)


def main(argv: list[str]) -> int:
    try:
        opts = parse(argv)
    except UsageError as exc:
        msg = str(exc)
        if msg == "":
            sys.stdout.write(USAGE)
            return 0
        sys.stderr.write(f"error: {msg}\n\n{USAGE}")
        return 2
    run = Run(opts)
    try:
        if opts.stdin:
            run.stdin()
            return run.status
        files: list[str] = []
        seen: set[str] = set()
        if len(opts.paths) == 0:
            pkg = package_files()
            if pkg is None:
                sys.stderr.write("error: `fmt` needs a FILE or DIR, or must run inside a package\n\n" + USAGE)
                return 2
            files = pkg
        for p in opts.paths:
            if os.path.isdir(p):
                walk_dir(p, files, seen)
            elif os.path.exists(p):
                add_file(p, files, seen)
            else:
                sys.stderr.write(f"error: cannot read `{p}`: no such file or directory\n")
                run.bump(2)
        for p in files:
            run.file(p)
        if opts.check and run.changed > 0:
            sys.stderr.write(f"{run.changed} of {run.total} files would be reformatted\n")
        return run.status
    except KeyboardInterrupt:
        return 130
    except BrokenPipeError:
        return 141
