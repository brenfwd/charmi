"""Packages, source roots and the search path (spec 7.6; decisions D-100, D-101).

A *package* is a directory with a ``charmi.toml``; its *source roots* are
``[source] roots`` (default ``["src"]``), relative to that file.  Without
a ``charmi.toml`` above the input file, the input file's directory is the
only own root.  The *search path* is, in order: the package's own roots,
the ``[source] path`` entries of ``charmi.toml`` (relative to it), the
``-I DIR`` / ``--path DIR`` entries of the command line, dependencies
(phase 7), and the standard library, which is the source root of package
``std`` (its modules have paths ``std.*``).  There is no environment
variable search path: a build depends only on its files and flags.

``charmi.toml`` is read with the standard library's ``tomllib``; only the
keys of decisions D-101 are understood (``[package] name``, ``version``,
``main``; ``[source] roots``, ``path``), everything else is ignored with a
note.  Malformed files and keys of the wrong type are ``D004``.

Paths are kept in the form diagnostics print: a manifest found by walking
up from a relative input path is named relative to the working directory
(``tests/run/pkg/charmi.toml``), so module files are too
(``tests/run/pkg/src/main.charmi``).  ``SourceRoot.real`` is the
``os.path.realpath`` used for comparisons.
"""

from __future__ import annotations

import os
import tomllib

from .diagnostics import Diagnostics, SourceFile, Span
from .lexer import KEYWORDS

MANIFEST_NAME = "charmi.toml"
DEFAULT_ROOTS = ["src"]
DEFAULT_MAIN = "main"
SOURCE_EXT = ".charmi"


def is_identifier(s: str) -> bool:
    """``[A-Za-z_][A-Za-z0-9_]*`` and not a keyword (spec 2): the shape of a
    module path segment, which an import or a ``package`` line can spell
    (``src/match/`` is no package, ``fn.charmi`` no module; D-109)."""
    if s == "" or s in KEYWORDS:
        return False
    i = 0
    while i < len(s):
        c = s[i]
        letter = (c >= "a" and c <= "z") or (c >= "A" and c <= "Z") or c == "_"
        digit = c >= "0" and c <= "9"
        if not letter and not (i > 0 and digit):
            return False
        i += 1
    return True


def is_file_name(s: str) -> bool:
    """``[package] name`` names the executable built without FILE (D-107):
    it must be one plain file name -- not empty, ``.`` or ``..``, without a
    path separator or a control character, and not starting with ``-``
    (which a linker would read as an option; D-109)."""
    if s == "" or s == "." or s == ".." or s[0] == "-":
        return False
    for c in s:
        if c == "/" or c == "\\" or ord(c) < 32 or ord(c) == 127:
            return False
    return True


def split_module_path(text: str) -> list[str] | None:
    """``"app.cli"`` -> ``["app", "cli"]``; None unless every segment is an
    identifier."""
    segs = text.split(".")
    for s in segs:
        if not is_identifier(s):
            return None
    return segs


# ---------------------------------------------------------------------------
# charmi.toml


class Manifest:
    """What ``charmi.toml`` says (decisions D-101).

    * ``path`` / ``dir``: the file and its directory, as diagnostics print them;
    * ``name`` / ``version``: ``[package] name`` / ``version`` (or None);
    * ``main``: the entry module path (``[package] main``, default ``main``),
      ``main_span`` its value's line in the file (None if defaulted);
    * ``roots``: ``[source] roots`` (default ``["src"]``), ``path_entries``:
      ``[source] path`` (default empty), both relative to ``dir``;
    * ``main_stack``: ``[package] main-stack`` in bytes, the main thread's
      stack bound (None: not given; ``--main-stack`` wins; D-131);
    * ``leak_check``: ``[build] leak_check`` (None: not given;
      ``--leak-check`` wins; phase 5f, D-255);
    * ``link_args``: ``[build] link_args``, linker flags (phase 6a, D-337);
    * ``source``: the file's text, for spans.
    """

    def __init__(self, path: str, source: SourceFile):
        self.path = path
        self.dir = os.path.dirname(path)
        self.source = source
        self.name: str | None = None
        self.version: str | None = None
        self.main = DEFAULT_MAIN
        self.main_span: Span | None = None
        self.roots: list[str] = list(DEFAULT_ROOTS)
        self.path_entries: list[str] = []
        self.main_stack: int | None = None
        self.leak_check: bool | None = None
        # ``[build] link_args``: flags for the linker after the objects
        # (phase 6a, D-337; `--link-arg` adds more).
        self.link_args: list[str] = []


# The largest stack size `--main-stack` / `[package] main-stack` accept.
MAX_STACK_SIZE = 1 << 40


def parse_size(text: str) -> int:
    """A stack size (decisions D-131): decimal digits, a single ``_``
    allowed between two of them, directly followed by an optional suffix
    ``K``/``KiB``, ``M``/``MiB``, ``G``/``GiB`` (powers of 1024, any case) or
    ``B``; no spaces anywhere.  -1 if ``text`` is not one."""
    lower = text.lower()
    mult = 1
    suffixes = [("kib", 1024), ("mib", 1024 * 1024), ("gib", 1024 * 1024 * 1024),
                ("k", 1024), ("m", 1024 * 1024), ("g", 1024 * 1024 * 1024), ("b", 1)]
    for suf, factor in suffixes:
        if lower.endswith(suf):
            lower = lower[:len(lower) - len(suf)]
            mult = factor
            break
    if lower == "":
        return -1
    digits = ""
    prev = ""
    for ch in lower:
        if ch == "_":
            if prev == "" or prev == "_":
                return -1  # leading or doubled
        elif ch < "0" or ch > "9":
            return -1
        else:
            digits = digits + ch
        prev = ch
    if prev == "_":
        return -1  # trailing
    return int(digits) * mult


def find_manifest(start_dir: str) -> str | None:
    """The ``charmi.toml`` in ``start_dir`` or the nearest directory above
    it, or None.  A relative ``start_dir`` gives a path relative to the
    working directory when the manifest is below it (so diagnostics print
    short paths), else an absolute one."""
    if start_dir == "":
        start_dir = "."
    cur = os.path.abspath(start_dir)
    while True:
        cand = os.path.join(cur, MANIFEST_NAME)
        if os.path.isfile(cand):
            if os.path.isabs(start_dir):
                return cand
            rel = os.path.relpath(cand)
            if rel.startswith(".."):
                return cand
            return rel
        parent = os.path.dirname(cur)
        if parent == cur:
            return None
        cur = parent


def line_span(src: SourceFile, line: int) -> Span:
    """The text of line ``line`` (1-based, clamped) of ``src``, without its
    leading blanks (so the caret starts at the key)."""
    n = len(src.line_starts)
    if line < 1:
        line = 1
    if line > n:
        line = n
    start = src.line_starts[line - 1]
    text = src.line_text(line)
    end = start + len(text)
    k = 0
    while k < len(text) and (text[k] == " " or text[k] == "\t"):
        k += 1
    return Span(src, start + k, end)


def key_span(src: SourceFile, table: str, key: str) -> Span | None:
    """The line of ``key = ...`` in table ``[table]`` ("" for the top
    level), or of the ``[table]`` header itself when ``key`` is "" -- a
    plain line scan, enough to point at a key (``tomllib`` keeps no
    positions)."""
    cur = ""
    line = 1
    for raw in src.text.split("\n"):
        t = raw.strip()
        if t.startswith("[") and not t.startswith("[["):
            close = t.find("]")
            if close > 0:
                cur = t[1:close].strip()
                if key == "" and cur == table:
                    return line_span(src, line)
        elif key != "" and cur == table:
            eq = t.find("=")
            if eq > 0:
                k = t[:eq].strip().strip('"').strip("'")
                if k == key:
                    return line_span(src, line)
        line += 1
    return None


def toml_error_line(message: str) -> int:
    """The line number in a ``tomllib.TOMLDecodeError`` message
    (``"... (at line 3, column 8)"``), else 1."""
    pos = message.find("at line ")
    if pos < 0:
        return 1
    j = pos + len("at line ")
    digits = ""
    while j < len(message) and "0" <= message[j] <= "9":
        digits += message[j]
        j += 1
    if digits == "":
        return 1
    return int(digits)


def read_manifest(path: str, diags: Diagnostics) -> Manifest | None:
    """Read and check ``charmi.toml`` (decisions D-101).  D004 for a file
    that cannot be read or parsed (then None) and for keys of the wrong
    type (then the default is kept); a note for every key it ignores."""
    try:
        with open(path, "r", encoding="utf-8") as f:
            text = f.read()
    except (OSError, UnicodeDecodeError) as exc:
        diags.error("D004", f"cannot read `{path}`: {exc}", None)
        return None
    src = SourceFile(path, text)
    try:
        data = tomllib.loads(text)
    except tomllib.TOMLDecodeError as exc:
        msg = str(exc)
        diags.error("D004", f"`{path}` is not valid TOML: {msg}", line_span(src, toml_error_line(msg)),
                    label="here")
        return None
    m = Manifest(path, src)
    for key in data:
        value = data[key]
        if key == "package" and isinstance(value, dict):
            read_package_table(m, value, diags)
        elif key == "source" and isinstance(value, dict):
            read_source_table(m, value, diags)
        elif key == "build" and isinstance(value, dict):
            read_build_table(m, value, diags)
        elif key == "package" or key == "source" or key == "build":
            diags.error("D004", f"`{key}` in `{path}` must be a table (`[{key}]`)",
                        key_span(src, "", key), label="not a table")
        else:
            where = key_span(src, key, "")
            if where is None:
                where = key_span(src, "", key)
            extra = ""
            if key == "dependencies" or key == "dev-dependencies":
                extra = " (dependencies arrive with the package manager in phase 7)"
            elif key == "name" or key == "version" or key == "main":
                extra = f" (write it in the `[package]` table: `[package]` then `{key} = ...`)"
            elif key == "roots" or key == "path":
                extra = f" (write it in the `[source]` table: `[source]` then `{key} = [...]`)"
            diags.note(f"`{key}` in `{path}` is ignored{extra}", where)
    return m


def check_string(m: Manifest, table: str, key: str, value: object, diags: Diagnostics) -> str | None:
    if isinstance(value, str):
        return value
    diags.error("D004", f"`{table}.{key}` in `{m.path}` must be a string", key_span(m.source, table, key),
                label="not a string")
    return None


def check_string_list(m: Manifest, table: str, key: str, value: object, diags: Diagnostics) -> list[str] | None:
    ok = isinstance(value, list)
    if ok:
        for v in value:
            if not isinstance(v, str) or v == "":
                ok = False
    if ok:
        out: list[str] = []
        for v in value:
            out.append(v)
        return out
    diags.error("D004", f"`{table}.{key}` in `{m.path}` must be a list of directory names",
                key_span(m.source, table, key), label="not a list of strings",
                help=f'write e.g. `{key} = ["src"]` (decisions D-101)')
    return None


def read_package_table(m: Manifest, table: dict, diags: Diagnostics) -> None:
    for key in table:
        value = table[key]
        if key == "name":
            name = check_string(m, "package", key, value, diags)
            if name is not None and not is_file_name(name):
                diags.error("D004", f"`package.name` in `{m.path}` must be usable as the executable's file name, "
                            f"found `{name}`", key_span(m.source, "package", key), label="not a file name",
                            help="write a name such as `hello` or `my-tool`: not empty, `.` or `..`, without "
                                 "`/` or `\\`, not starting with `-` (decisions D-101, D-109)")
                name = None
            m.name = name
        elif key == "version":
            m.version = check_string(m, "package", key, value, diags)
        elif key == "main":
            s = check_string(m, "package", key, value, diags)
            if s is None:
                continue
            span = key_span(m.source, "package", "main")
            if split_module_path(s) is None:
                diags.error("D004", f"`package.main` in `{m.path}` must be a module path such as `app.cli`, "
                            f"found `{s}`", span, label="not a module path")
                continue
            m.main = s
            m.main_span = span
        elif key == "main-stack":
            size = -1
            if isinstance(value, str):
                size = parse_size(value)
            elif isinstance(value, int) and not isinstance(value, bool) and value > 0:
                size = value
            if size <= 0 or size > MAX_STACK_SIZE:
                diags.error("D004", f"`package.main-stack` in `{m.path}` must be a stack size such as "
                            f"`\"8M\"`, `\"512K\"` or `65536`", key_span(m.source, "package", key),
                            label="not a stack size",
                            help="a positive number of bytes, optionally with the suffix K, M or G "
                                 "(KiB, MiB, GiB); at most 1 TiB (decisions D-131)")
                continue
            m.main_stack = size
        else:
            diags.note(f"`package.{key}` in `{m.path}` is ignored", key_span(m.source, "package", key))


def read_build_table(m: Manifest, table: dict, diags: Diagnostics) -> None:
    """``[build]`` (phase 5f, D-255): ``leak_check = true|false``;
    ``link_args = ["-L/opt/lib", ...]`` (phase 6a, D-337)."""
    for key in table:
        value = table[key]
        if key == "link_args":
            ok = isinstance(value, list)
            empty = False
            if ok:
                for v in value:
                    if not isinstance(v, str):
                        ok = False
                    elif v == "":
                        empty = True
            if ok and empty:
                diags.error("D004", f"`build.link_args` in `{m.path}` holds an empty argument",
                            key_span(m.source, "build", key), label="an empty link argument",
                            help='each entry is one linker flag, e.g. `link_args = ["-L/opt/zlib/lib"]`; remove '
                                 'the `""` (decisions D-337)')
                continue
            if not ok:
                diags.error("D004", f"`build.link_args` in `{m.path}` must be a list of strings",
                            key_span(m.source, "build", key), label="not a list of strings",
                            help='write e.g. `link_args = ["-L/opt/zlib/lib"]` (decisions D-337)')
                continue
            for v in value:
                m.link_args.append(v)
        elif key == "leak_check":
            if not isinstance(value, bool):
                diags.error("D004", f"`build.leak_check` in `{m.path}` must be `true` or `false`",
                            key_span(m.source, "build", key), label="not a boolean",
                            help="write `leak_check = true` (decisions D-255)")
                continue
            m.leak_check = value
        else:
            diags.note(f"`build.{key}` in `{m.path}` is ignored", key_span(m.source, "build", key))


def read_source_table(m: Manifest, table: dict, diags: Diagnostics) -> None:
    for key in table:
        value = table[key]
        if key == "roots":
            roots = check_string_list(m, "source", key, value, diags)
            if roots is not None:
                if len(roots) == 0:
                    diags.error("D004", f"`source.roots` in `{m.path}` must name at least one directory",
                                key_span(m.source, "source", key), label="empty")
                else:
                    m.roots = roots
        elif key == "path":
            entries = check_string_list(m, "source", key, value, diags)
            if entries is not None:
                m.path_entries = entries
        else:
            diags.note(f"`source.{key}` in `{m.path}` is ignored", key_span(m.source, "source", key))


# ---------------------------------------------------------------------------
# Source roots and the search path


class SourceRoot:
    """One directory of the search path.  ``dir``: as printed; ``real``:
    its real path; ``prefix``: the module-path segments its modules start
    with (``["std"]`` for the standard library, else empty); ``kind``:
    ``"package"`` (an own root from ``charmi.toml``), ``"file"`` (the input
    file's directory, no ``charmi.toml``), ``"path"`` (``[source] path``),
    ``"cli"`` (``-I``), ``"std"``, ``"tests"`` (a package's ``tests/``
    directory while `charmi0 test` tests the package, phase 5a)."""

    def __init__(self, dir: str, prefix: list[str], kind: str):
        self.dir = dir
        self.real = os.path.realpath(dir)
        self.prefix = prefix
        self.kind = kind

    def describe(self) -> str:
        if self.kind == "std":
            return f"`{self.dir}` (standard library, `std.*`)"
        return f"`{self.dir}`"


class SearchPath:
    """The source roots imports search, in order (spec 7.6 "Search path").
    ``manifest`` is the package's ``charmi.toml`` (None without one);
    ``stdlib`` the standard library directory."""

    def __init__(self, manifest: Manifest | None, stdlib: str):
        self.manifest = manifest
        self.stdlib = stdlib
        self.roots: list[SourceRoot] = []

    def own_roots(self) -> list[SourceRoot]:
        out: list[SourceRoot] = []
        for r in self.roots:
            if r.kind == "package" or r.kind == "file":
                out.append(r)
        return out

    def rest_in(self, root: SourceRoot, segs: list[str]) -> list[str] | None:
        """``segs`` without ``root.prefix``, or None if it does not start
        with it."""
        if len(segs) < len(root.prefix):
            return None
        i = 0
        while i < len(root.prefix):
            if segs[i] != root.prefix[i]:
                return None
            i += 1
        return segs[len(root.prefix):]

    def module_files(self, segs: list[str]) -> list[tuple[SourceRoot, str]]:
        """Every ``(root, file)`` where module ``segs`` exists, in search
        order: ``<root>/a/b.charmi`` for module ``a.b`` (a regular file)."""
        out: list[tuple[SourceRoot, str]] = []
        for root in self.roots:
            rest = self.rest_in(root, segs)
            if rest is None or len(rest) == 0:
                continue
            path = os.path.join(root.dir, *rest) + SOURCE_EXT
            if os.path.isfile(path):
                out.append((root, path))
        return out

    def odd_module_paths(self, segs: list[str]) -> list[str]:
        """Paths ``<root>/a/b.charmi`` that exist but are not regular files
        (a directory named ``b.charmi``), for N009's message."""
        out: list[str] = []
        for root in self.roots:
            rest = self.rest_in(root, segs)
            if rest is None or len(rest) == 0:
                continue
            path = os.path.join(root.dir, *rest) + SOURCE_EXT
            if os.path.exists(path) and not os.path.isfile(path):
                out.append(path)
        return out

    def package_dirs(self, segs: list[str]) -> list[tuple[SourceRoot, str]]:
        """Every ``(root, directory)`` of package ``segs``, in search order
        (``std`` alone is the standard library root itself)."""
        out: list[tuple[SourceRoot, str]] = []
        for root in self.roots:
            rest = self.rest_in(root, segs)
            if rest is None:
                continue
            path = root.dir
            if len(rest) > 0:
                path = os.path.join(root.dir, *rest)
            if os.path.isdir(path):
                out.append((root, path))
        return out

    def locate(self, path: str) -> tuple[SourceRoot, list[str]] | None:
        """The first root containing the file ``path`` and its module path
        there (``src/net/http/client.charmi`` -> ``net.http.client``), or
        None if it is under no root (or not named like a module)."""
        real = os.path.realpath(path)
        if not real.endswith(SOURCE_EXT):
            return None
        for root in self.roots:
            base = root.real
            if not real.startswith(base + os.sep):
                continue
            rel = real[len(base) + 1:len(real) - len(SOURCE_EXT)]
            parts = rel.split(os.sep)
            ok = True
            for p in parts:
                if not is_identifier(p):
                    ok = False
            if not ok:
                continue
            segs: list[str] = []
            for p in root.prefix:
                segs.append(p)
            for p in parts:
                segs.append(p)
            return root, segs
        return None

    def locate_dir(self, d: str) -> tuple[SourceRoot, list[str]] | None:
        """The first root containing (or equal to) the directory ``d`` and
        the package it is there (``src/net`` -> ``net``), or None.  For an
        entry file named unlike a module (``src/net/my-test.charmi``): it
        is in that package, but has no module path (D-109)."""
        real = os.path.realpath(d)
        for root in self.roots:
            base = root.real
            parts: list[str] = []
            if real == base:
                parts = []
            elif real.startswith(base + os.sep):
                parts = real[len(base) + 1:].split(os.sep)
            else:
                continue
            ok = True
            for p in parts:
                if not is_identifier(p):
                    ok = False
            if not ok:
                continue
            segs: list[str] = []
            for p in root.prefix:
                segs.append(p)
            for p in parts:
                segs.append(p)
            return root, segs
        return None

    def no_module_path_reason(self, path: str) -> str:
        """Why the file ``path`` under a root has no module path, for
        messages (`` `match` is a keyword``), or "" if it is under no root."""
        real = os.path.realpath(path)
        for root in self.roots:
            base = root.real
            if not real.startswith(base + os.sep):
                continue
            rel = real[len(base) + 1:]
            if rel.endswith(SOURCE_EXT):
                rel = rel[:len(rel) - len(SOURCE_EXT)]
            for p in rel.split(os.sep):
                if p in KEYWORDS:
                    return f"its path under the source root `{root.dir}` has the keyword `{p}`"
                if not is_identifier(p):
                    return f"its path under the source root `{root.dir}` has `{p}`, which is not an identifier"
        return ""

    def describe(self) -> str:
        """The roots, for messages: ``` `src`, `vendor` and `std` ```."""
        names: list[str] = []
        for r in self.roots:
            names.append(r.describe())
        if len(names) == 0:
            return "(no source roots)"
        if len(names) == 1:
            return names[0]
        return ", ".join(names[:len(names) - 1]) + " and " + names[len(names) - 1]


def default_stdlib() -> str:
    """``<repo>/std``: the ``std`` directory next to the ``charmi0`` package."""
    here = os.path.dirname(os.path.abspath(__file__))
    return os.path.join(os.path.dirname(here), "std")


def make_search_path(manifest: Manifest | None, entry_dir: str, cli_paths: list[str],
                     stdlib: str | None) -> SearchPath:
    """The search path of a program: the package's roots and ``[source]
    path`` entries (both relative to ``charmi.toml``) when there is a
    manifest, else ``entry_dir``; then ``cli_paths`` (``-I``), then the
    standard library (decisions D-100)."""
    if stdlib is None:
        stdlib = default_stdlib()
    sp = SearchPath(manifest, stdlib)
    if manifest is not None:
        for r in manifest.roots:
            sp.roots.append(SourceRoot(os.path.normpath(os.path.join(manifest.dir, r)), [], "package"))
        for p in manifest.path_entries:
            sp.roots.append(SourceRoot(os.path.normpath(os.path.join(manifest.dir, p)), [], "path"))
    else:
        if entry_dir == "":
            entry_dir = "."
        sp.roots.append(SourceRoot(entry_dir, [], "file"))
    for p in cli_paths:
        sp.roots.append(SourceRoot(os.path.normpath(p), [], "cli"))
    sp.roots.append(SourceRoot(stdlib, ["std"], "std"))
    return sp


# The test-only source root of a package (spec 7.6's layout; phase 5a,
# decisions D-216): ``<package>/tests``, searched after the package's own
# roots and its ``[source] path`` entries when `charmi0 test` tests the
# package.
TESTS_DIR = "tests"


def add_tests_root(sp: SearchPath) -> SourceRoot | None:
    """Add the package's ``tests/`` directory (if it exists) as a source
    root of kind ``"tests"`` after the own roots and ``[source] path``
    entries; returns it (None without a package or the directory)."""
    m = sp.manifest
    if m is None:
        return None
    d = os.path.normpath(os.path.join(m.dir, TESTS_DIR))
    if not os.path.isdir(d):
        return None
    for r in sp.roots:
        if r.kind == "tests" or r.real == os.path.realpath(d):
            return None
    root = SourceRoot(d, [], "tests")
    k = 0
    while k < len(sp.roots) and (sp.roots[k].kind == "package" or sp.roots[k].kind == "path"):
        k += 1
    sp.roots.insert(k, root)
    return root


def drop_file_root(sp: SearchPath) -> None:
    """Remove the input file's directory from ``sp`` (`charmi0 test` of the
    standard library: its files are found under the ``std`` root only)."""
    roots: list[SourceRoot] = []
    for r in sp.roots:
        if r.kind != "file":
            roots.append(r)
    sp.roots = roots


def module_files_under(d: str) -> list[str]:
    """Every ``*.charmi`` file below the directory ``d``, sorted by path
    (directories in name order, files before subdirectories): the modules
    `charmi0 test` loads from a source root (D-216)."""
    out: list[str] = []
    try:
        names = sorted(os.listdir(d))
    except OSError:
        return out
    subdirs: list[str] = []
    for n in names:
        full = os.path.join(d, n)
        if os.path.isdir(full):
            if not n.startswith("."):
                subdirs.append(full)
        elif n.endswith(SOURCE_EXT) and os.path.isfile(full):
            out.append(full)
    for sd in subdirs:
        for f in module_files_under(sd):
            out.append(f)
    return out


def search_path_for_file(path: str, cli_paths: list[str], stdlib: str | None,
                         diags: Diagnostics) -> SearchPath:
    """The search path of a program whose entry is the file ``path``: the
    ``charmi.toml`` found by walking up from its directory, if any
    (``charmi0 build FILE`` uses the enclosing package's roots)."""
    d = os.path.dirname(path)
    found = find_manifest(d)
    manifest: Manifest | None = None
    if found is not None:
        manifest = read_manifest(found, diags)
    return make_search_path(manifest, d, cli_paths, stdlib)


def entry_module_file(sp: SearchPath) -> tuple[str, str]:
    """For ``charmi0 build`` without FILE: the file of the package's entry
    module (``[package] main``, default ``main``) in its own roots, or ""
    plus an error message naming the files that do not exist."""
    m = sp.manifest
    if m is None:
        return "", "no `charmi.toml` here"
    segs = split_module_path(m.main)
    if segs is None:
        return "", f"`{m.main}` is not a module path"
    tried: list[str] = []
    dirs: list[str] = []
    for root in sp.own_roots():
        path = os.path.join(root.dir, *segs) + SOURCE_EXT
        if os.path.isfile(path):
            return path, ""
        tried.append("`" + path + "`")
        d = os.path.join(root.dir, *segs)
        if os.path.isdir(d):
            dirs.append("`" + d + "`")
    what = ""
    if len(tried) == 1:
        what = tried[0] + " does not exist"
    elif len(tried) == 2:
        what = "neither " + tried[0] + " nor " + tried[1] + " exists"
    else:
        what = "none of " + ", ".join(tried[:len(tried) - 1]) + " or " + tried[len(tried) - 1] + " exists"
    if len(dirs) > 0:
        what = what + " (" + dirs[0] + " is a directory: a package, not a module)"
    return "", f"cannot find the entry module `{m.main}` of `{m.path}`: " + what


def entry_module_help(sp: SearchPath) -> str:
    """The help of the N009 for a missing entry module: what to create, and
    -- only if ``main`` was defaulted -- how to name another module."""
    m = sp.manifest
    if m is None:
        return "run inside a package (decisions D-107)"
    segs = split_module_path(m.main)
    roots = sp.own_roots()
    if segs is None or len(roots) == 0:
        return "set `main` in `[package]` to a module path (decisions D-107)"
    first = os.path.join(roots[0].dir, *segs) + SOURCE_EXT
    if m.main_span is None:
        return (f"create `{first}`, or name another entry module with `main = \"app.cli\"` in `[package]` "
                "(spec 7.6; decisions D-107)")
    return (f"create `{first}`, or set `main` to the module path of an existing module "
            "(spec 7.6; decisions D-107)")


def entry_module_span(m: Manifest) -> Span:
    """Where a problem with the entry module is reported: the ``main`` key,
    else the ``[package]`` header, else the first line of ``charmi.toml``."""
    if m.main_span is not None:
        return m.main_span
    span = key_span(m.source, "package", "")
    if span is not None:
        return span
    return line_span(m.source, 1)
