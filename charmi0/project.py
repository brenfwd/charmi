"""Packages, source roots and the search path (spec 7.6; decisions D-100, D-101).

A *package* is a directory with a ``charmi.toml``; its *source roots* are
``[source] roots`` (default ``["src"]``), relative to that file.  Without
a ``charmi.toml`` above the input file, the input file's directory is the
only own root.  The *search path* is, in order: the package's own roots,
the ``[source] path`` entries of ``charmi.toml`` (relative to it), the
``-I DIR`` / ``--path DIR`` entries of the command line, the roots of the
direct dependencies (phase 7a, ``deps.py``: ``[dependencies]`` entries by
path or git URL, each a ``SourceRoot`` of kind ``"dep"`` whose modules
start with the dependency's name), and the standard library, which is the
source root of package ``std`` (its modules have paths ``std.*``).  Imports
resolve in the importing module's *package view* (``SearchPath.view_for``).
The package cache (``$XDG_CACHE_HOME/charmi0/pkg``) chooses which files
are read, but its content is hash-checked, so a build still depends only on
its files and flags.

``charmi.toml`` is read with the standard library's ``tomllib``; only the
keys of decisions D-101 are understood (``[package] name``, ``version``,
``main``; ``[source] roots``, ``path``; ``[build]``; phase 7a:
``[dependencies]`` and ``[dev-dependencies]``), everything else is ignored
with a note.  Malformed files and keys of the wrong type are ``D004``.

Paths are kept in the form diagnostics print: a manifest found by walking
up from a relative input path is named relative to the working directory
(``tests/run/pkg/charmi.toml``), so module files are too
(``tests/run/pkg/src/main.charmi``).  ``SourceRoot.real`` is the
``os.path.realpath`` used for comparisons.
"""

from __future__ import annotations

import os
import tomllib

from . import inputs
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
      ``--leak-check`` wins; phase 5f, D-255; "all", phase 7g, D-512);
    * ``c_malloc``: ``[build] c-malloc`` (None: not given; phase 7g, D-507);
    * ``link_args``: ``[build] link_args``, linker flags (phase 6a, D-337);
    * ``static`` / ``llvm_libc`` / ``openssl``: ``[build] static``, ``llvm-libc`` and
      ``openssl`` (phase 7d, D-447; phase 7e, D-459);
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
        self.leak_check: bool | str | None = None  # True, False or "all" (phase 7g, D-512)
        # ``[build] c-malloc = "scudo"|"charmi"`` (phase 7g, D-507): None is
        # not given (`--c-malloc` wins; default "scudo").
        self.c_malloc: str | None = None
        # ``[build] static = true|false`` and ``llvm-libc = "DIR"`` (phase 7d,
        # D-447): a static build against LLVM-libc; the directory is made
        # absolute (relative to this file's directory).
        self.static: bool | None = None
        # ``[build] pie = true|false`` (phase 7f, D-503): None is on.
        self.pie: bool | None = None
        self.llvm_libc: str | None = None
        self.openssl: str | None = None
        # ``[build] link_args``: flags for the linker after the objects
        # (phase 6a, D-337; `--link-arg` adds more).
        self.link_args: list[str] = []
        # ``[dependencies]`` / ``[dev-dependencies]`` (phase 7a, D-424), in
        # file order; ``unknown_tables``: top-level tables nothing reads
        # (kept as notes so 7b can add ``[audit]``).
        self.dependencies: list[DepSpec] = []
        self.dev_dependencies: list[DepSpec] = []
        self.unknown_tables: list[str] = []
        # ``[audit] allow_unsafe`` (phase 7b, D-436): dependency names and
        # module-path patterns `charmi0 audit --deny-unsafe` accepts `unsafe`
        # in; None: not given (the default is ``["std"]``).
        self.audit_allow: list[str] | None = None


class DepSpec:
    """One ``[dependencies]`` / ``[dev-dependencies]`` entry (phase 7a, D-424):
    ``name`` the key (the module-path prefix the dependency's modules have),
    ``table`` its table, exactly one of ``path`` (relative to the
    ``charmi.toml`` holding it) or ``git`` (a URL) with exactly one of
    ``rev`` / ``tag`` / ``branch``, ``version`` an optional caret
    requirement, ``span`` the key's line, ``manifest`` the file's path."""

    def __init__(self, name: str, table: str, manifest: str, span: Span | None):
        self.name = name
        self.table = table
        self.manifest = manifest
        self.span = span
        self.path: str | None = None
        self.git: str | None = None
        self.rev: str | None = None
        self.tag: str | None = None
        self.branch: str | None = None
        self.version: str | None = None

    def ref(self) -> tuple[str, str]:
        """The requested git ref as (kind, value): ``("rev", "ab12...")``,
        ``("tag", "v1")`` or ``("branch", "main")``; ``("", "")`` for a path
        dependency."""
        if self.rev is not None:
            return ("rev", self.rev)
        if self.tag is not None:
            return ("tag", self.tag)
        if self.branch is not None:
            return ("branch", self.branch)
        return ("", "")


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


def exact_module_path(root_dir: str, rest: list[str]) -> bool:
    """Whether module file ``<root_dir>/a/b.charmi`` (``rest`` = ``[a, b]``)
    is spelled with exactly this case (decisions D-514)."""
    parts = list(rest)
    parts[len(parts) - 1] = parts[len(parts) - 1] + SOURCE_EXT
    return inputs.exact_case(root_dir, parts)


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
        if inputs.isfile(cand):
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


def read_manifest(path: str, diags: Diagnostics, dependency: bool = False) -> Manifest | None:
    """Read and check ``charmi.toml`` (decisions D-101).  D004 for a file
    that cannot be read or parsed (then None) and for keys of the wrong
    type (then the default is kept); a note for every key it ignores.
    ``dependency``: the manifest of a dependency, whose ``[audit]`` table is
    ignored whole (spec 7.6, decisions D-436, D-439): a key a later compiler
    adds there must not break the builds of its dependents."""
    try:
        text = inputs.read_text(path)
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
        elif (key == "dependencies" or key == "dev-dependencies") and isinstance(value, dict):
            read_dependency_table(m, key, value, diags)
        elif key == "audit" and dependency:
            continue
        elif key == "audit" and isinstance(value, dict):
            read_audit_table(m, value, diags)
        elif key == "audit" or key == "package" or key == "source" or key == "build" or key == "dependencies" \
                or key == "dev-dependencies":
            diags.error("D004", f"`{key}` in `{path}` must be a table (`[{key}]`)",
                        key_span(src, "", key), label="not a table")
        else:
            m.unknown_tables.append(key)
            where = key_span(src, key, "")
            if where is None:
                where = key_span(src, "", key)
            extra = ""
            if key == "name" or key == "version" or key == "main":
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
    ``link_args = ["-L/opt/lib", ...]`` (phase 6a, D-337); ``static =
    true|false``, ``llvm-libc = "DIR"`` (phase 7d, D-447) and ``openssl =
    "DIR"`` (phase 7e, D-459); ``c-malloc = "scudo"|"charmi"`` and
    ``leak_check = "all"`` (phase 7g, D-507, D-512)."""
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
            if not isinstance(value, bool) and value != "all":
                diags.error("D004", f"`build.leak_check` in `{m.path}` must be `true`, `false` or `\"all\"`",
                            key_span(m.source, "build", key), label="not a boolean or \"all\"",
                            help="write `leak_check = true`, or `leak_check = \"all\"` to check the C allocator "
                                 "of `c-malloc = \"charmi\"` too (decisions D-255, D-512)")
                continue
            m.leak_check = value
        elif key == "c-malloc":
            if value != "scudo" and value != "charmi":
                diags.error("D004", f"`build.c-malloc` in `{m.path}` must be `\"scudo\"` or `\"charmi\"`",
                            key_span(m.source, "build", key), label="not \"scudo\" or \"charmi\"",
                            help='write `c-malloc = "scudo"` or `c-malloc = "charmi"` (decisions D-507)')
                continue
            m.c_malloc = value
        elif key == "static":
            if not isinstance(value, bool):
                diags.error("D004", f"`build.static` in `{m.path}` must be `true` or `false`",
                            key_span(m.source, "build", key), label="not a boolean",
                            help="write `static = true` for a static executable linked against LLVM-libc "
                                 "(decisions D-447)")
                continue
            m.static = value
        elif key == "pie":
            if not isinstance(value, bool):
                diags.error("D004", f"`build.pie` in `{m.path}` must be `true` or `false`",
                            key_span(m.source, "build", key), label="not a boolean",
                            help="write `pie = false` for a non-PIE executable at a fixed address "
                                 "(decisions D-503)")
                continue
            m.pie = value
        elif key == "llvm-libc":
            if not isinstance(value, str) or value == "":
                diags.error("D004", f"`build.llvm-libc` in `{m.path}` must be a directory name",
                            key_span(m.source, "build", key), label="not a non-empty string",
                            help='write e.g. `llvm-libc = "../llvm-libc"` (relative to charmi.toml; decisions D-447)')
                continue
            m.llvm_libc = value if os.path.isabs(value) else os.path.join(m.dir, value)
        elif key == "openssl":
            if not isinstance(value, str) or value == "":
                diags.error("D004", f"`build.openssl` in `{m.path}` must be a directory name",
                            key_span(m.source, "build", key), label="not a non-empty string",
                            help='write e.g. `openssl = "../openssl"` (relative to charmi.toml; decisions D-459)')
                continue
            m.openssl = value if os.path.isabs(value) else os.path.join(m.dir, value)
        else:
            diags.note(f"`build.{key}` in `{m.path}` is ignored", key_span(m.source, "build", key))


def read_audit_table(m: Manifest, table: dict, diags: Diagnostics) -> None:
    """``[audit]`` (phase 7b, D-436): ``allow_unsafe = ["http", "main",
    "net.http.*"]`` -- dependency names (``std`` included) and module paths
    (own modules unprefixed, a dependency's as ``name.module``; a trailing
    ``.*`` takes the module and everything below it).  An unknown key, a
    value that is not a list of non-empty strings, or an entry that is no
    name or pattern is D004."""
    for key in table:
        value = table[key]
        if key != "allow_unsafe":
            diags.error("D004", f"`audit.{key}` in `{m.path}` is not a known key", key_span(m.source, "audit", key),
                        label="unknown key", help="`[audit]` has one key, `allow_unsafe = [\"std\", \"util\"]` "
                                                  "(decisions D-436)")
            continue
        ok = isinstance(value, list)
        if ok:
            for v in value:
                if not isinstance(v, str) or v == "":
                    ok = False
        if not ok:
            diags.error("D004", f"`audit.allow_unsafe` in `{m.path}` must be a list of dependency names and "
                        "module paths", key_span(m.source, "audit", key), label="not a list of strings",
                        help='write e.g. `allow_unsafe = ["std", "net.http.*"]` (decisions D-436)')
            continue
        bad = ""
        for v in value:
            if audit_pattern_problem(v) != "" and bad == "":
                bad = v
        if bad != "":
            diags.error("D004", f"`audit.allow_unsafe` in `{m.path}` holds `{bad}`, " + audit_pattern_problem(bad),
                        key_span(m.source, "audit", key), label="not a name or module-path pattern",
                        help='an entry is a dependency name (`http`, `std`), a module path (`net.http.client`) '
                             'or a pattern ending in `.*` (`net.http.*`) (decisions D-436)')
            continue
        m.audit_allow = list(value)


def audit_pattern_problem(text: str) -> str:
    """Why ``text`` is no ``allow_unsafe`` entry, or ""."""
    body = text
    if body.endswith(".*"):
        body = body[:len(body) - 2]
    if split_module_path(body) is None:
        return "which is not a module path (identifiers separated by `.`, optionally ending in `.*`)"
    return ""


# A tag or branch name `[dependencies]` accepts: the characters of ordinary
# ref names, no ``..``, not starting with ``-`` or ``/`` (D-424).
REF_CHARS = "abcdefghijklmnopqrstuvwxyzABCDEFGHIJKLMNOPQRSTUVWXYZ0123456789._/+@#=-"


def ref_name_problem(text: str) -> str:
    """Why ``text`` cannot be a git tag or branch name, or ""."""
    if text == "":
        return "is empty"
    for c in text:
        if c not in REF_CHARS:
            return f"contains `{c}`"
    if text[0] == "-" or text[0] == "/" or text[len(text) - 1] == "/" or text[0] == ".":
        return "starts or ends in `-`, `.` or `/`"
    if ".." in text or "//" in text or text.endswith(".lock"):
        return "is not a valid ref name"
    return ""


def url_problem(text: str) -> str:
    """Why ``text`` cannot be a git URL, or "": it must not look like an
    option (``--upload-pack=...``) or use a command transport (``ext::``),
    and has no blanks or control characters (D-424)."""
    if text == "":
        return "is empty"
    if text[0] == "-":
        return "starts with `-`"
    cut = text.find("::")
    if cut > 0:
        head = text[:cut]
        helper = True
        for c in head:
            if not ((c >= "a" and c <= "z") or (c >= "A" and c <= "Z") or (c >= "0" and c <= "9") or c == "+"
                    or c == "-" or c == "."):
                helper = False  # `http://[::1]/x.git`: an IPv6 host, not `ext::...`
        if helper:
            return "uses a helper transport (`ext::...`)"
    elif cut == 0:
        return "uses a helper transport (`::`)"
    for c in text:
        if ord(c) <= 32 or ord(c) == 127:
            return "contains a blank or control character"
    return ""


def is_hex(text: str) -> bool:
    if text == "":
        return False
    for c in text:
        if not ((c >= "0" and c <= "9") or (c >= "a" and c <= "f") or (c >= "A" and c <= "F")):
            return False
    return True


def read_dependency_table(m: Manifest, table: str, data: dict, diags: Diagnostics) -> None:
    """``[dependencies]`` / ``[dev-dependencies]`` (phase 7a, D-424): each
    entry is a table (inline or ``[dependencies.NAME]``) with ``path`` or
    ``git`` + one of ``rev`` / ``tag`` / ``branch``, and ``version``.
    Unknown keys, wrong types, ``path`` with ``git`` and a key that is no
    identifier (or is ``std``) are D004 at the key's line."""
    for name in data:
        value = data[name]
        span = key_span(m.source, table, name)
        sub = table + "." + name
        if span is None:
            span = key_span(m.source, sub, "")
        if span is None:
            span = key_span(m.source, "", table)
        if not isinstance(value, dict):
            diags.error("D004", f"`{table}.{name}` in `{m.path}` must be a table such as "
                        f"`{name} = {{ path = \"../{name}\" }}`", span, label="not a table",
                        help="a dependency is `{ path = \"DIR\" }` or `{ git = \"URL\", rev = \"HASH\" }` "
                             "(spec 7.6; decisions D-424)")
            continue
        if not is_identifier(name) or name == "std":
            why = "is `std`, the standard library" if name == "std" else "is not an identifier"
            if "-" in name and is_identifier(name.replace("-", "_")):
                why = "has a `-`"
                hint = f"write `{name.replace('-', '_')}`: the key is the dependency's name with `-` as `_`"
            else:
                hint = "the key is the module path the dependency's modules start with, e.g. `http`"
            diags.error("D004", f"the dependency key `{name}` in `{m.path}` {why}", span, label="not a package name",
                        help=hint + " (decisions D-424)")
            continue
        spec = DepSpec(name, table, m.path, span)
        ok = True
        for key in value:
            v = value[key]
            kspan = key_span(m.source, sub, key)
            if kspan is None:
                kspan = span
            if key == "path" or key == "git" or key == "rev" or key == "tag" or key == "branch" or key == "version":
                if not isinstance(v, str) or v == "":
                    diags.error("D004", f"`{table}.{name}.{key}` in `{m.path}` must be a non-empty string",
                                kspan, label="not a string")
                    ok = False
                    continue
                if key == "path":
                    spec.path = v
                elif key == "git":
                    spec.git = v
                    why2 = url_problem(v)
                    if why2 != "":
                        diags.error("D004", f"`{table}.{name}.git` in `{m.path}` {why2}", kspan,
                                    label="not a usable URL", help="write e.g. `https://host/user/repo.git` "
                                    "or `file:///dir/repo.git` (decisions D-424)")
                        ok = False
                elif key == "rev":
                    if len(v) < 7 or len(v) > 40 or not is_hex(v):
                        diags.error("D004", f"`{table}.{name}.rev` in `{m.path}` must be 7 to 40 hex digits "
                                    f"(a commit), found `{v}`", kspan, label="not a commit",
                                    help="use `tag = \"v1\"` or `branch = \"main\"` to name a ref "
                                         "(decisions D-424)")
                        ok = False
                    else:
                        spec.rev = v.lower()
                elif key == "tag" or key == "branch":
                    why2 = ref_name_problem(v)
                    if why2 != "":
                        diags.error("D004", f"`{table}.{name}.{key}` in `{m.path}` {why2}: `{v}`", kspan,
                                    label=f"not a {key} name")
                        ok = False
                    elif key == "tag":
                        spec.tag = v
                    else:
                        spec.branch = v
                else:
                    spec.version = v
            else:
                diags.error("D004", f"unknown key `{key}` in `{table}.{name}` of `{m.path}`", kspan,
                            label="unknown dependency key",
                            help="a dependency takes `path`, `git` with one of `rev` / `tag` / `branch`, and "
                                 "`version` (decisions D-424)")
                ok = False
        if not ok:
            continue
        refs = 0
        for r in (spec.rev, spec.tag, spec.branch):
            if r is not None:
                refs += 1
        if spec.path is not None and spec.git is not None:
            diags.error("D004", f"`{table}.{name}` in `{m.path}` has both `path` and `git`", span,
                        label="two sources", help="a dependency has one source: remove one of them (decisions D-424)")
            continue
        if spec.path is None and spec.git is None:
            diags.error("D004", f"`{table}.{name}` in `{m.path}` has neither `path` nor `git`", span,
                        label="no source", help=f'write `{name} = {{ path = "../{name}" }}` (decisions D-424)')
            continue
        if spec.path is not None and refs > 0:
            diags.error("D004", f"`{table}.{name}` in `{m.path}` is a path dependency with `rev`, `tag` or "
                        "`branch`", span, label="a ref of a path", help="remove the ref, or use `git` (decisions D-424)")
            continue
        if spec.git is not None and refs != 1:
            diags.error("D004", f"`{table}.{name}` in `{m.path}` must have exactly one of `rev`, `tag` and "
                        f"`branch`, found {refs}", span, label="needs one ref",
                        help='write e.g. `rev = "0123abc"`, `tag = "v1"` or `branch = "main"` (decisions D-424)')
            continue
        if spec.version is not None and parse_requirement(spec.version) is None:
            diags.error("D004", f"`{table}.{name}.version` in `{m.path}` must be a version requirement such as "
                        f"`\"1.2\"`, found `{spec.version}`", span, label="not a version requirement",
                        help="digits separated by dots, optionally after `^` (decisions D-424)")
            continue
        if table == "dependencies":
            m.dependencies.append(spec)
        else:
            m.dev_dependencies.append(spec)


def parse_version(text: str) -> list[int] | None:
    """``"1.2.3"`` -> [1, 2, 3] (one to three numeric components; a
    ``-pre`` or ``+build`` suffix is dropped), else None."""
    t = text.strip()
    cut = len(t)
    for i in range(len(t)):
        if t[i] == "-" or t[i] == "+":
            cut = i
            break
    t = t[:cut]
    if t == "":
        return None
    out: list[int] = []
    for part in t.split("."):
        if part == "" or len(part) > 9:
            return None
        for c in part:
            if c < "0" or c > "9":
                return None
        out.append(int(part))
    if len(out) > 3:
        return None
    return out


def parse_requirement(text: str) -> list[int] | None:
    """A caret requirement ``"1.2"`` / ``"^1.2.3"`` as its components."""
    t = text.strip()
    if t.startswith("^"):
        t = t[1:]
    return parse_version(t)


def version_matches(req: list[int], version: list[int]) -> bool:
    """Caret semantics: at least ``req``, below the next bump of its first
    non-zero component (``1.2`` -> ``< 2``, ``0.2`` -> ``< 0.3``, ``0.0.3``
    -> exactly ``0.0.3``)."""
    r = list(req)
    while len(r) < 3:
        r.append(0)
    v = list(version)
    while len(v) < 3:
        v.append(0)
    if v < r:
        return False
    pivot = len(req) - 1
    for i in range(len(req)):
        if req[i] != 0:
            pivot = i
            break
    upper = r[:pivot] + [r[pivot] + 1] + [0] * (2 - pivot)
    return v < upper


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


class PackageInfo:
    """A package of the build (phase 7a, D-424): the program's own
    (``kind`` "root"; ``manifest`` None without a ``charmi.toml``), a
    dependency ("dep") or the standard library ("std").  ``name``: the
    module-path prefix of a dependency's modules (its ``[package] name``
    with ``-`` as ``_``); ``deps`` / ``dev_deps``: the packages its
    ``[dependencies]`` / ``[dev-dependencies]`` entries name;
    ``dev_only``: only a dev-dependency of the root reaches it; ``spec``:
    the entry that first required it (None for the root), ``chain``: the
    package names from the root to it; ``source`` / ``url`` / ``commit`` /
    ``hash`` / ``subdir``: the ``charmi.lock`` fields (``source`` is
    ``path+DIR`` or ``git+URL``); ``checkout``: the real path of the git
    checkout it lies in ("" for a path package); ``roots``: its source
    root directories as printed."""

    def __init__(self, name: str, dir: str, manifest: "Manifest | None", kind: str):
        self.name = name
        self.dir = dir
        self.real = inputs.realpath(dir) if dir != "" else ""
        self.manifest = manifest
        self.kind = kind
        self.version = ""
        self.deps: list[PackageInfo] = []
        self.dev_deps: list[PackageInfo] = []
        self.dev_only = False
        self.spec: DepSpec | None = None
        self.chain: list[str] = []
        self.source = ""
        self.url = ""
        self.commit = ""
        self.hash = ""
        self.subdir = ""
        self.checkout = ""
        self.roots: list[str] = []

    def label(self) -> str:
        """``util`` / ``http 1.2.0``, for messages."""
        if self.version != "":
            return f"{self.name} {self.version}"
        return self.name


class SourceRoot:
    """One directory of the search path.  ``dir``: as printed; ``real``:
    its real path; ``prefix``: the module-path segments its modules start
    with (``["std"]`` for the standard library, the dependency's name for a
    dependency, else empty); ``kind``: ``"package"`` (an own root from
    ``charmi.toml``), ``"file"`` (the input file's directory, no
    ``charmi.toml``), ``"path"`` (``[source] path``), ``"cli"`` (``-I``),
    ``"dep"`` (a dependency's source root, phase 7a), ``"std"``,
    ``"tests"`` (a package's ``tests/`` directory while `charmi0 test`
    tests the package, phase 5a).  ``package``: the ``PackageInfo`` it
    belongs to (None only for roots built by hand)."""

    def __init__(self, dir: str, prefix: list[str], kind: str, package: PackageInfo | None = None):
        self.dir = dir
        self.real = inputs.realpath(dir)
        self.prefix = prefix
        self.kind = kind
        self.package = package

    def describe(self) -> str:
        if self.kind == "std":
            return f"`{self.dir}` (standard library, `std.*`)"
        if self.kind == "dep" and self.package is not None:
            return f"`{self.dir}` (package `{self.package.name}`)"
        return f"`{self.dir}`"


class SearchPath:
    """The source roots imports search, in order (spec 7.6 "Search path").
    ``manifest`` is the package's ``charmi.toml`` (None without one);
    ``stdlib`` the standard library directory.  Phase 7a (D-424):
    ``root_pkg`` is the program's own package, ``packages`` the
    dependencies in graph order, ``std_pkg`` the standard library; an
    import resolves in the importing module's *view* (``view_for``)."""

    def __init__(self, manifest: Manifest | None, stdlib: str):
        self.manifest = manifest
        self.stdlib = stdlib
        self.roots: list[SourceRoot] = []
        self.root_pkg = PackageInfo("", "", None, "root")
        self.std_pkg = PackageInfo("std", stdlib, None, "std")
        self.packages: list[PackageInfo] = []
        self.failed_packages: set[str] = set()  # dependencies that did not resolve (deps.Graph.failed)
        self.views: dict[tuple[int, bool], list[tuple[SourceRoot, list[str]]]] = {}

    def own_roots(self) -> list[SourceRoot]:
        out: list[SourceRoot] = []
        for r in self.roots:
            if r.kind == "package" or r.kind == "file":
                out.append(r)
        return out

    def view_for(self, pkg: PackageInfo | None, tests: bool) -> list[tuple[SourceRoot, list[str]]]:
        """The roots a module of package ``pkg`` imports from, each with the
        prefix an import spells for it (phase 7a, D-424): the package's own
        roots unprefixed, then its direct dependencies' roots under their
        names (the root package's dev-dependencies only for a module of its
        ``tests/`` root, ``tests``), then ``std``.  None and the standard
        library see the root package's view (no behaviour change)."""
        if pkg is None or pkg.kind == "std":
            pkg = self.root_pkg
            tests = False
        key = (id(pkg), tests)
        got = self.views.get(key)
        if got is not None:
            return got
        visible: list[PackageInfo] = list(pkg.deps)
        if pkg.kind == "root" and tests:
            for d in pkg.dev_deps:
                if d not in visible:
                    visible.append(d)
        out: list[tuple[SourceRoot, list[str]]] = []
        for r in self.roots:
            if r.kind == "std" or r.package is None or r.package is pkg:
                out.append((r, [] if r.package is pkg and r.kind != "std" else r.prefix))
            elif r.package in visible:
                out.append((r, r.prefix))
        self.views[key] = out
        return out

    def global_view(self) -> list[tuple[SourceRoot, list[str]]]:
        """Every root under its global prefix (the module paths of the
        whole build)."""
        out: list[tuple[SourceRoot, list[str]]] = []
        for r in self.roots:
            out.append((r, r.prefix))
        return out

    def rest_in(self, root: SourceRoot, segs: list[str], prefix: list[str] | None = None) -> list[str] | None:
        """``segs`` without ``prefix`` (default ``root.prefix``), or None if
        it does not start with it."""
        if prefix is None:
            prefix = root.prefix
        if len(segs) < len(prefix):
            return None
        i = 0
        while i < len(prefix):
            if segs[i] != prefix[i]:
                return None
            i += 1
        return segs[len(prefix):]

    def module_entries(self, segs: list[str],
                       view: list[tuple[SourceRoot, list[str]]] | None = None) -> list[tuple[SourceRoot, str, list[str]]]:
        """Every ``(root, file, global segments)`` where module ``segs``
        (as imported from ``view``; default: the global paths) exists, in
        search order: ``<root>/a/b.charmi`` for module ``a.b``."""
        if view is None:
            view = self.global_view()
        out: list[tuple[SourceRoot, str, list[str]]] = []
        for root, prefix in view:
            rest = self.rest_in(root, segs, prefix)
            if rest is None or len(rest) == 0:
                continue
            path = os.path.join(root.dir, *rest) + SOURCE_EXT
            if inputs.isfile(path) and exact_module_path(root.dir, rest):
                out.append((root, path, list(root.prefix) + rest))
        return out

    def module_files(self, segs: list[str],
                     view: list[tuple[SourceRoot, list[str]]] | None = None) -> list[tuple[SourceRoot, str]]:
        """Every ``(root, file)`` where module ``segs`` exists, in search
        order: ``<root>/a/b.charmi`` for module ``a.b`` (a regular file)."""
        out: list[tuple[SourceRoot, str]] = []
        for root, path, _g in self.module_entries(segs, view):
            out.append((root, path))
        return out

    def odd_module_paths(self, segs: list[str], view: list[tuple[SourceRoot, list[str]]] | None = None) -> list[str]:
        """Paths ``<root>/a/b.charmi`` that exist but are not regular files
        (a directory named ``b.charmi``), for N009's message."""
        if view is None:
            view = self.global_view()
        out: list[str] = []
        for root, prefix in view:
            rest = self.rest_in(root, segs, prefix)
            if rest is None or len(rest) == 0:
                continue
            path = os.path.join(root.dir, *rest) + SOURCE_EXT
            if inputs.exists(path) and not inputs.isfile(path) and exact_module_path(root.dir, rest):
                out.append(path)
        return out

    def package_dirs(self, segs: list[str],
                     view: list[tuple[SourceRoot, list[str]]] | None = None) -> list[tuple[SourceRoot, str]]:
        """Every ``(root, directory)`` of package ``segs``, in search order
        (``std`` alone is the standard library root itself)."""
        if view is None:
            view = self.global_view()
        out: list[tuple[SourceRoot, str]] = []
        for root, prefix in view:
            rest = self.rest_in(root, segs, prefix)
            if rest is None:
                continue
            path = root.dir
            if len(rest) > 0:
                path = os.path.join(root.dir, *rest)
            if inputs.isdir(path) and inputs.exact_case(root.dir, rest):
                out.append((root, path))
        return out

    def dependency_link_args(self) -> list[str]:
        """The ``[build] link_args`` of the dependencies in graph order (a
        self-contained ``-L`` / ``-l`` / ``-Wl,`` flag once; D-337, D-424)."""
        out: list[str] = []
        for pkg in self.packages:
            if pkg.manifest is None:
                continue
            for a in pkg.manifest.link_args:
                if (a.startswith("-L") or a.startswith("-l") or a.startswith("-Wl,")) and a in out:
                    continue
                out.append(a)
        return out

    def package_of_file(self, path: str) -> PackageInfo | None:
        """The dependency whose directory holds the file ``path`` (as
        printed; the innermost one), or None."""
        norm = os.path.normpath(path)
        best: PackageInfo | None = None
        for p in self.packages:
            d = os.path.normpath(p.dir if p.dir != "" else ".")
            if norm.startswith(d + os.sep):
                if best is None or len(os.path.normpath(best.dir)) < len(d):
                    best = p
        return best

    def hidden_package(self, segs: list[str], pkg: PackageInfo | None, tests: bool) -> PackageInfo | None:
        """The package of the build named ``segs[0]`` that the view of
        ``pkg`` does not see (a transitive dependency, or a dev-dependency
        outside ``tests/``), for N009's help; None if there is none."""
        if len(segs) == 0:
            return None
        view = self.view_for(pkg, tests)
        for p in self.packages:
            if p.name != segs[0]:
                continue
            for r, _prefix in view:
                if r.package is p:
                    return None
            return p
        return None

    def locate(self, path: str) -> tuple[SourceRoot, list[str]] | None:
        """The first root containing the file ``path`` and its module path
        there (``src/net/http/client.charmi`` -> ``net.http.client``), or
        None if it is under no root (or not named like a module)."""
        real = inputs.realpath(path)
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
        real = inputs.realpath(d)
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
        real = inputs.realpath(path)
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

    def describe(self, view: list[tuple[SourceRoot, list[str]]] | None = None) -> str:
        """The roots, for messages: ``` `src`, `vendor` and `std` ```."""
        names: list[str] = []
        if view is None:
            for r in self.roots:
                names.append(r.describe())
        else:
            for r, _prefix in view:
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
                     stdlib: str | None, graph: object = None) -> SearchPath:
    """The search path of a program: the package's roots and ``[source]
    path`` entries (both relative to ``charmi.toml``) when there is a
    manifest, else ``entry_dir``; then ``cli_paths`` (``-I``), then the
    roots of the dependencies of ``graph`` (a ``deps.Graph``, phase 7a),
    then the standard library (decisions D-100, D-424)."""
    if stdlib is None:
        stdlib = default_stdlib()
    sp = SearchPath(manifest, stdlib)
    root_pkg = sp.root_pkg
    if manifest is not None:
        root_pkg.dir = manifest.dir
        root_pkg.real = inputs.realpath(manifest.dir if manifest.dir != "" else ".")
        root_pkg.manifest = manifest
        if manifest.name is not None:
            root_pkg.name = manifest.name
        if manifest.version is not None:
            root_pkg.version = manifest.version
        for r in manifest.roots:
            sp.roots.append(SourceRoot(os.path.normpath(os.path.join(manifest.dir, r)), [], "package", root_pkg))
        for p in manifest.path_entries:
            sp.roots.append(SourceRoot(os.path.normpath(os.path.join(manifest.dir, p)), [], "path", root_pkg))
    else:
        if entry_dir == "":
            entry_dir = "."
        sp.roots.append(SourceRoot(entry_dir, [], "file", root_pkg))
    for p in cli_paths:
        sp.roots.append(SourceRoot(os.path.normpath(p), [], "cli", root_pkg))
    if graph is not None:
        graph.install(sp)  # type: ignore[attr-defined]
    sp.roots.append(SourceRoot(stdlib, ["std"], "std", sp.std_pkg))
    return sp


def search_path_with_deps(manifest: Manifest | None, entry_dir: str, cli_paths: list[str], stdlib: str | None,
                          diags: Diagnostics, package_cache: str | None = None) -> SearchPath:
    """``make_search_path`` with the dependencies of ``manifest``, read
    from its ``charmi.lock`` and the package cache without touching the
    network (D009 for a git dependency that is stale or not cached, D008
    for a dependency that cannot be resolved; phase 7a, D-424)."""
    graph = None
    if manifest is not None and (len(manifest.dependencies) > 0 or len(manifest.dev_dependencies) > 0):
        from . import deps
        graph = deps.load_for_build(manifest, diags, package_cache)
    sp = make_search_path(manifest, entry_dir, cli_paths, stdlib, graph)
    if graph is not None:
        from . import deps
        deps.check_roots(sp, diags)
    return sp


# The test-only source root of a package (spec 7.6's layout; phase 5a,
# decisions D-216): ``<package>/tests``, searched after the package's own
# roots and its ``[source] path`` entries when `charmi0 test` tests the
# package.
TESTS_DIR = "tests"


def add_tests_root(sp: SearchPath, diags: Diagnostics | None = None) -> SourceRoot | None:
    """Add the package's ``tests/`` directory (if it exists) as a source
    root of kind ``"tests"`` after the own roots and ``[source] path``
    entries; returns it (None without a package or the directory)."""
    m = sp.manifest
    if m is None:
        return None
    d = os.path.normpath(os.path.join(m.dir, TESTS_DIR))
    if not inputs.isdir(d):
        return None
    for r in sp.roots:
        if r.kind == "tests" or r.real == inputs.realpath(d):
            return None
    root = SourceRoot(d, [], "tests", sp.root_pkg)
    k = 0
    while k < len(sp.roots) and (sp.roots[k].kind == "package" or sp.roots[k].kind == "path"):
        k += 1
    sp.roots.insert(k, root)
    sp.views = {}
    if diags is not None and len(sp.packages) > 0:
        from . import deps
        deps.check_roots(sp, diags)
    return root


def add_tests_root_for_file(sp: SearchPath, path: str, diags: Diagnostics | None = None) -> SourceRoot | None:
    """``add_tests_root`` when the file ``path`` is below the package's
    ``tests/`` directory: a test file built, checked or tested on its own
    (or open in the language server) is a module of the ``tests/`` root
    and sees the ``[dev-dependencies]`` (decisions D-429)."""
    m = sp.manifest
    if m is None:
        return None
    d = inputs.realpath(os.path.join(m.dir, TESTS_DIR))
    real = inputs.realpath(path)
    if not real.startswith(d + os.sep):
        return None
    return add_tests_root(sp, diags)


def drop_file_root(sp: SearchPath) -> None:
    """Remove the input file's directory from ``sp`` (`charmi0 test` of the
    standard library: its files are found under the ``std`` root only)."""
    roots: list[SourceRoot] = []
    for r in sp.roots:
        if r.kind != "file":
            roots.append(r)
    sp.roots = roots
    sp.views = {}


def module_files_under(d: str) -> list[str]:
    """Every ``*.charmi`` file below the directory ``d``, sorted by path
    (directories in name order, files before subdirectories): the modules
    `charmi0 test` loads from a source root (D-216)."""
    out: list[str] = []
    try:
        names = sorted(inputs.listdir(d))
    except OSError:
        return out
    subdirs: list[str] = []
    for n in names:
        full = os.path.join(d, n)
        if inputs.isdir(full):
            if not n.startswith("."):
                subdirs.append(full)
        elif n.endswith(SOURCE_EXT) and inputs.isfile(full):
            out.append(full)
    for sd in subdirs:
        for f in module_files_under(sd):
            out.append(f)
    return out


def search_path_for_file(path: str, cli_paths: list[str], stdlib: str | None,
                         diags: Diagnostics, package_cache: str | None = None) -> SearchPath:
    """The search path of a program whose entry is the file ``path``: the
    ``charmi.toml`` found by walking up from its directory, if any
    (``charmi0 build FILE`` uses the enclosing package's roots)."""
    d = os.path.dirname(path)
    found = find_manifest(d)
    manifest: Manifest | None = None
    if found is not None:
        manifest = read_manifest(found, diags)
    return search_path_with_deps(manifest, d, cli_paths, stdlib, diags, package_cache)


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
        if inputs.isfile(path) and exact_module_path(root.dir, segs):
            return path, ""
        tried.append("`" + path + "`")
        d = os.path.join(root.dir, *segs)
        if inputs.isdir(d):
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
