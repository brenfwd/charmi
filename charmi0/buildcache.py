"""The build cache (phase 7c, decisions D-440..; docs/internals.md "Build
cache", spec 8.7).  It replaces ``astcache`` (phase 5i, D-286) and holds
four namespaces below ``$XDG_CACHE_HOME/charmi0/`` (default
``~/.cache/charmi0/``):

* ``ast/`` -- the parser's output ``(SourceFile, ast.Module)`` of any source
  file that parsed without a diagnostic (user modules and the standard
  library's alike), keyed by sha256 of the path as given and the text;
* ``check/`` -- the CIR checkers' results per function (``checkcache``, D-446),
  one pack per front-end key;
* ``obj/`` -- the object file LLVM made from one IR text, with its frame
  sizes and the IR itself, keyed by sha256 of the IR text and everything
  LLVM's output depends on;
* ``build/`` -- a whole compile: the diagnostics it reported, what the back
  end needs to finish (the object's ``obj`` key, link libraries, test
  names, the stack bound, ...), and the *input log* (``inputs.py``) it
  depends on: every file it read (sha256), every path it probed, every
  library symbol table it consulted.  A hit replays the log first; any
  difference is a miss.  Keyed by everything the command line and the
  environment say (``build_key``).

Resolve and sema are not cached (spec 8.7).  What the cache holds only ever
makes a compile faster: a hit reports the same diagnostics, writes the same
files and builds the same executable as a compile with the cache off
(``--no-cache``, ``CHARMI0_NO_CACHE=1``).

Entries are pickles in files named by the sha256 key, below a directory
mode 0700 that must be owned by the user (a cache directory owned by anyone
else is neither read nor written); an entry that cannot be read or does not
hold the format and key it is filed under is ignored (silently), and the
compile that missed writes it again.  Writes are atomic (a temporary file
in the same directory, then ``os.replace``).  Every load unpickles a fresh
copy.  The cache is as trusted as the compiler itself (an ``obj`` entry is
linked machine code).

Size: ``limit()`` (1 GiB, ``CHARMI0_CACHE_MAX=SIZE``, ``0`` unlimited); a
process that stored something calls ``maybe_evict`` when it ends, which
(at most every ``SCAN_SECONDS``, under a non-blocking ``flock``) removes
the oldest entries by modification time -- a hit refreshes it once an hour
-- until the namespaces hold 75% of the limit.  ``pkg/`` (the package
cache, ``deps.py``) is never touched.  ``charmi0 cache dir|stats|clean``
(``cache_main``).
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import pickle
import sys
import tempfile
import time

from . import phases
from .diagnostics import SourceFile

NAMESPACES = ("ast", "check", "obj", "build")

# Bumped, per namespace, when the layout of its entries changes.
FORMATS = {"ast": "4", "check": "2", "obj": "1", "build": "1"}

DEFAULT_LIMIT = 1 << 30
EVICT_TO = 0.75
# A hit refreshes the entry's modification time when it is older than this.
REFRESH_SECONDS = 3600
# The eviction scan runs at most this often (``CHARMI0_CACHE_SCAN``).
SCAN_SECONDS = 30

STATE: dict[str, object] = {}  # "enabled", "root", "compiler", "usable", "stored"


# ---------------------------------------------------------------------------
# Switches and locations


def enabled() -> bool:
    """False with ``CHARMI0_NO_CACHE=1`` (read once per process) or after
    ``disable``."""
    if "enabled" not in STATE:
        STATE["enabled"] = os.environ.get("CHARMI0_NO_CACHE", "") != "1"
    return STATE["enabled"] is True and usable()


def disable() -> None:
    """``--no-cache``: nothing is read or written by this process."""
    STATE["enabled"] = False


def namespace_enabled(ns: str) -> bool:
    """``CHARMI0_CACHE_ONLY=ast,obj`` (read once per process) restricts the cache to
    those namespaces: tests/run_tests.py --perf runs its CPU-time budgets with
    ``ast`` only (they measure the compiler, not a replay of it)."""
    if "only" not in STATE:
        text = os.environ.get("CHARMI0_CACHE_ONLY", "").strip()
        STATE["only"] = [] if text == "" else [x.strip() for x in text.split(",")]
    only = STATE["only"]
    assert isinstance(only, list)
    return len(only) == 0 or ns in only


def build_enabled() -> bool:
    """The ``build`` namespace (False under the corpus hooks of
    tests/corpus_hooks.py, which need the front end to run)."""
    return enabled() and STATE.get("no_build") is not True and namespace_enabled("build")


def check_enabled() -> bool:
    """The ``check`` namespace (``checkcache``; off under the corpus hooks
    too: they read what the checkers do)."""
    return enabled() and STATE.get("no_build") is not True and namespace_enabled("check")


def root_dir() -> str:
    """``$XDG_CACHE_HOME/charmi0`` (a relative ``XDG_CACHE_HOME`` is
    ignored, as the XDG specification says), else ``~/.cache/charmi0``."""
    if "root" not in STATE:
        base = os.environ.get("XDG_CACHE_HOME", "")
        if base == "" or not os.path.isabs(base):
            base = os.path.join(os.path.expanduser("~"), ".cache")
        STATE["root"] = os.path.join(base, "charmi0")
    r = STATE["root"]
    assert isinstance(r, str)
    return r


def ns_dir(ns: str) -> str:
    return os.path.join(root_dir(), ns)


def usable() -> bool:
    """The cache directory exists (made mode 0700 when missing, and made
    0700 when it is ours with more) and is owned by this user -- a directory
    of anyone else is neither read nor written; a root that is a symlink is
    left as it is and used only when not group- or other-writable; checked
    once per process."""
    got = STATE.get("usable")
    if got is not None:
        return got is True
    ok = False
    r = root_dir()
    try:
        if not os.path.isdir(r):
            os.makedirs(os.path.dirname(r), exist_ok=True)
            os.makedirs(r, mode=0o700, exist_ok=True)
        st = os.stat(r)
        ok = st.st_uid == os.geteuid()
        if ok and os.path.islink(r):
            # A root that is a symlink is the user's choice of a directory: it is
            # never chmod'ed, and used only when nobody else can write to it
            # (review finding 7c #7, decisions D-440).
            ok = (st.st_mode & 0o022) == 0
        elif ok and (st.st_mode & 0o077) != 0:
            # Made by something else of ours (the package cache, `fetch`) with the
            # user's umask: it is ours, so make it private.
            os.chmod(r, 0o700)
    except OSError:
        ok = False
    STATE["usable"] = ok
    return ok


def reset() -> None:
    """Forget what the process read from the environment (tests)."""
    STATE.clear()


def compiler_hash() -> str:
    """sha256 of charmi0's sources (every ``charmi0/*.py``, sorted by name)."""
    if "compiler" not in STATE:
        here = os.path.dirname(os.path.abspath(__file__))
        h = hashlib.sha256()
        try:
            names = sorted(os.listdir(here))
            for name in names:
                if name.endswith(".py"):
                    with open(os.path.join(here, name), "rb") as f:
                        h.update(name.encode("utf-8") + b"\0")
                        h.update(f.read())
                        h.update(b"\0")
        except OSError:
            h.update(b"unreadable")
        STATE["compiler"] = h.hexdigest()
    c = STATE["compiler"]
    assert isinstance(c, str)
    return c


def llvm_signature() -> str:
    """The llvmlite version and a signature of its shared library (size and
    modification time): the LLVM that makes objects.  Not
    ``llvm_version_info``, which would load LLVM for a compile that needs
    none; the same library gives the same version."""
    if "llvm" not in STATE:
        text = "no llvmlite"
        try:
            # Without importing it: a `check` loads no LLVM (phase 5i, D-285).
            import importlib.util
            spec = importlib.util.find_spec("llvmlite")
            if spec is not None and spec.origin is not None:
                top = os.path.dirname(os.path.abspath(spec.origin))
                text = "llvmlite " + top
                with open(os.path.join(top, "_version.py"), "rb") as f:
                    text = text + " " + hashlib.sha256(f.read()).hexdigest()
                d = os.path.join(top, "binding")
                for name in sorted(os.listdir(d)):
                    if name.startswith("libllvmlite") or name.endswith(".so") or name.endswith(".dylib"):
                        st = os.stat(os.path.join(d, name))
                        text = text + f" {name}:{st.st_size}:{st.st_mtime_ns}"
        except (ImportError, OSError):
            pass
        STATE["llvm"] = text
    t = STATE["llvm"]
    assert isinstance(t, str)
    return t


def limit() -> int:
    """The size limit in bytes (``CHARMI0_CACHE_MAX``: bytes, optionally with
    K, M or G; 0 unlimited; an invalid value is the default)."""
    text = os.environ.get("CHARMI0_CACHE_MAX", "").strip()
    if text == "":
        return DEFAULT_LIMIT
    n = parse_size(text)
    if n < 0:
        return DEFAULT_LIMIT
    return n


def parse_size(text: str) -> int:
    """``123``, ``64K``, ``8M``, ``1G`` as bytes; -1 if invalid."""
    mult = 1
    digits = text
    if len(text) > 0 and text[-1] in "kKmMgG":
        c = text[-1].lower()
        mult = 1024 if c == "k" else (1024 * 1024 if c == "m" else 1024 * 1024 * 1024)
        digits = text[:-1]
    if digits == "" or not digits.isdigit() or not digits.isascii() or len(digits) > 12:
        return -1
    return int(digits) * mult


# ---------------------------------------------------------------------------
# Keys and entries


def digest(parts: list[str]) -> str:
    """sha256 of ``parts``, each followed by a NUL."""
    h = hashlib.sha256()
    for p in parts:
        h.update(p.encode("utf-8", "surrogateescape"))
        h.update(b"\0")
    return h.hexdigest()


def key_of(ns: str, parts: list[str]) -> str:
    """The key of an entry of ``ns``: its format, the compiler's hash, the
    Python version and ``parts``."""
    return digest([ns, FORMATS[ns], compiler_hash(), sys.version] + parts)


def entry_path(ns: str, key: str) -> str:
    return os.path.join(ns_dir(ns), key[:2], key + ".pickle")


def load(ns: str, key: str) -> object | None:
    """The payload stored under ``key`` (a fresh copy), or None.  Counts a
    hit or a miss (``<ns>_hits`` / ``<ns>_misses``)."""
    got = load_quiet(ns, key)
    if got is None:
        phases.count(ns + "_misses", 1)
    else:
        phases.count(ns + "_hits", 1)
    return got


def load_quiet(ns: str, key: str) -> object | None:
    if not enabled() or not namespace_enabled(ns):
        return None
    path = entry_path(ns, key)
    try:
        with open(path, "rb") as f:
            data = f.read()
        got = pickle.loads(data)
    except Exception:
        return None
    if not isinstance(got, tuple) or len(got) != 3 or got[0] != FORMATS[ns] or got[1] != key:
        return None
    refresh(path)
    return got[2]


def refresh(path: str) -> None:
    """Touch ``path`` when its modification time is over an hour old."""
    try:
        st = os.stat(path)
        if time.time() - st.st_mtime > REFRESH_SECONDS:
            os.utime(path)
    except OSError:
        pass


def store(ns: str, key: str, payload: object) -> bool:
    """Write the entry atomically; False if it could not be (silently)."""
    if not enabled() or not namespace_enabled(ns):
        return False
    try:
        data = pickle.dumps((FORMATS[ns], key, payload), protocol=pickle.HIGHEST_PROTOCOL)
    except Exception:
        return False  # e.g. nested too deeply to pickle: compile it every time
    return write_entry(ns, key, data)


def store_copy(ns: str, key: str, payload: object) -> object | None:
    """``store``, then the payload as a hit would load it (a fresh copy of
    what was written), or None when it was not written.  The ``ast``
    namespace uses it so that a file parsed now and the same file loaded
    later give objects shared alike (equal strings one object or not):
    the ``check`` fingerprints are pickles, whose memo follows identity
    (review finding 7c #3, decisions D-446)."""
    if not enabled() or not namespace_enabled(ns):
        return None
    try:
        data = pickle.dumps((FORMATS[ns], key, payload), protocol=pickle.HIGHEST_PROTOCOL)
    except Exception:
        return None
    if not write_entry(ns, key, data):
        return None
    try:
        got = pickle.loads(data)
    except Exception:
        return None
    return got[2]


def write_entry(ns: str, key: str, data: bytes) -> bool:
    path = entry_path(ns, key)
    d = os.path.dirname(path)
    tmp = ""
    ok = False
    try:
        make_dirs(d)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        tmp = ""
        ok = True
        STATE["stored"] = True
    except OSError:
        ok = False
    finally:
        if tmp != "":
            try:
                os.unlink(tmp)
            except OSError:
                pass
    return ok


def make_dirs(d: str) -> None:
    """``d``, a ``<root>/<ns>/<xx>`` directory, and the ones above it below
    the cache root, each mode 0700."""
    if os.path.isdir(d):
        return
    parent = os.path.dirname(d)
    if parent != root_dir() and parent != d:
        make_dirs(parent)
    try:
        os.mkdir(d, 0o700)
    except FileExistsError:
        pass


# ---------------------------------------------------------------------------
# `ast`: parsed source files


def ast_key(src: SourceFile) -> str:
    return key_of("ast", [src.path, src.text])


def parse_cached(src: SourceFile, diags: "object", in_std: bool) -> tuple[SourceFile, "object"]:
    """Parse ``src`` through the ``ast`` namespace (phase 7c; phase 5i's std
    cache, D-286, for every root): a cached parse is a fresh copy of the
    module and of its ``SourceFile`` (which its spans point to, returned in
    place of ``src``); a parse without diagnostics is cached.  A source
    that is not the file on disk (``src.volatile``: the language server's
    unsaved buffer) is read but never written."""
    from . import ast
    from . import parser

    phases.begin("parse_std" if in_std else "parse_user")
    try:
        key = ""
        if enabled():
            key = ast_key(src)
            got = load("ast", key)
            if got is not None and valid_ast(got, src):
                if in_std:
                    phases.count("std_cache_hits", 1)
                assert isinstance(got, tuple)
                return got[0], got[1]
        if in_std:
            phases.count("std_parses", 1)
        before = len(diags.items)  # type: ignore[attr-defined]
        module = parser.parse(src, diags)  # type: ignore[arg-type]
        if key != "" and len(diags.items) == before and not getattr(src, "volatile", False):  # type: ignore[attr-defined]
            assert isinstance(module, ast.Module)
            again = store_copy("ast", key, (src, module))
            if again is not None and valid_ast(again, src):
                assert isinstance(again, tuple)
                return again[0], again[1]
        return src, module
    finally:
        phases.end()


def valid_ast(got: object, src: SourceFile) -> bool:
    from . import ast
    if not isinstance(got, tuple) or len(got) != 2:
        return False
    file = got[0]
    module = got[1]
    if not isinstance(file, SourceFile) or not isinstance(module, ast.Module):
        return False
    return file.path == src.path and file.text == src.text


# ---------------------------------------------------------------------------
# Size limit, `cache stats`, `cache clean`


def namespace_files(ns: str) -> list[tuple[str, int, float]]:
    """(path, size, mtime) of every entry of ``ns``."""
    out: list[tuple[str, int, float]] = []
    top = ns_dir(ns)
    try:
        subs = os.listdir(top)
    except OSError:
        return out
    for sub in subs:
        d = os.path.join(top, sub)
        try:
            names = os.listdir(d)
        except OSError:
            continue
        for name in names:
            p = os.path.join(d, name)
            try:
                st = os.stat(p)
            except OSError:
                continue
            out.append((p, st.st_size, st.st_mtime))
    return out


def stats() -> dict[str, tuple[int, int]]:
    """Namespace -> (entries, bytes); ``pkg`` and ``std-ast`` are listed
    too (their files are not entries: counted by file)."""
    out: dict[str, tuple[int, int]] = {}
    for ns in NAMESPACES:
        files = namespace_files(ns)
        total = 0
        for f in files:
            total += f[1]
        out[ns] = (len(files), total)
    for other in ("std-ast", "pkg"):
        n = 0
        total = 0
        for dirpath, _dirs, names in os.walk(os.path.join(root_dir(), other)):
            for name in names:
                try:
                    total += os.lstat(os.path.join(dirpath, name)).st_size
                    n += 1
                except OSError:
                    pass
        out[other] = (n, total)
    return out


def evict(max_bytes: int | None = None) -> int:
    """Remove the oldest entries of the four namespaces until they hold 75%
    of ``max_bytes`` (default ``limit()``; 0: nothing), under a
    non-blocking lock (another process evicting: nothing).  Returns the
    number of entries removed."""
    if max_bytes is None:
        max_bytes = limit()
    if max_bytes <= 0:
        return 0
    r = root_dir()
    lock_path = os.path.join(r, ".lock")
    try:
        fd = os.open(lock_path, os.O_RDWR | os.O_CREAT, 0o600)
    except OSError:
        return 0
    try:
        try:
            fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
        except OSError:
            return 0
        files: list[tuple[str, int, float]] = []
        total = 0
        for ns in NAMESPACES:
            for f in namespace_files(ns):
                files.append(f)
                total += f[1]
        if total <= max_bytes:
            return 0
        target = int(max_bytes * EVICT_TO)
        files.sort(key=lambda f: (f[2], f[0]))
        removed = 0
        for path, size, _mtime in files:
            if total <= target:
                break
            try:
                os.unlink(path)
            except OSError:
                continue
            total -= size
            removed += 1
        return removed
    finally:
        os.close(fd)


def maybe_evict() -> None:
    """At the end of a process that stored an entry: ``evict``, at most
    every ``SCAN_SECONDS`` (``CHARMI0_CACHE_SCAN`` seconds)."""
    if STATE.get("stored") is not True or not enabled():
        return
    STATE["stored"] = False
    if limit() <= 0:
        return
    interval = SCAN_SECONDS
    text = os.environ.get("CHARMI0_CACHE_SCAN", "")
    if text.isdigit():
        interval = int(text)
    stamp = os.path.join(root_dir(), ".scanned")
    try:
        age = time.time() - os.stat(stamp).st_mtime
    except OSError:
        age = interval + 1.0
    if age < interval:
        return
    try:
        with open(stamp, "w") as f:
            f.write("")
    except OSError:
        return
    evict()


def clean() -> int:
    """Remove the four namespaces and the pre-7c ``std-ast``; never
    ``pkg``.  Returns the number of files removed."""
    import shutil
    n = 0
    for ns in NAMESPACES + ("std-ast",):
        d = ns_dir(ns)
        for dirpath, _dirs, names in os.walk(d):
            n += len(names)
        shutil.rmtree(d, ignore_errors=True)
    return n


CACHE_USAGE = """usage:
  charmi0 cache dir      print the cache directory ($XDG_CACHE_HOME/charmi0)
  charmi0 cache stats    entries and bytes per namespace (ast, check, obj, build; std-ast and pkg too)
  charmi0 cache clean    remove the compiler cache (ast, check, obj, build and the old std-ast), never pkg
"""


def cache_main(argv: list[str]) -> int:
    """``charmi0 cache dir|stats|clean`` (exit 2 on misuse)."""
    if len(argv) == 1 and (argv[0] == "-h" or argv[0] == "--help"):
        sys.stdout.write(CACHE_USAGE)
        return 0
    if len(argv) != 1 or argv[0] not in ("dir", "stats", "clean"):
        if len(argv) == 0:
            sys.stderr.write("error: `cache` needs dir, stats or clean\n\n" + CACHE_USAGE)
        elif len(argv) > 1:
            sys.stderr.write(f"error: unexpected argument `{argv[1]}` to `cache {argv[0]}`\n\n" + CACHE_USAGE)
        else:
            sys.stderr.write(f"error: unknown `cache` command `{argv[0]}`\n\n" + CACHE_USAGE)
        return 2
    cmd = argv[0]
    if cmd == "dir":
        sys.stdout.write(root_dir() + "\n")
        return 0
    if cmd == "stats":
        got = stats()
        sys.stdout.write(f"cache directory: {root_dir()}\n")
        lim = limit()
        sys.stdout.write("limit: " + ("none" if lim == 0 else f"{lim} bytes") + "\n")
        for ns in NAMESPACES + ("std-ast", "pkg"):
            count, size = got[ns]
            sys.stdout.write(f"{ns:8} {count:8} files {size:12} bytes\n")
        return 0
    n = clean()
    sys.stdout.write(f"removed {n} files from {root_dir()}\n")
    return 0


# ---------------------------------------------------------------------------
# Keys of `build` and `obj` entries

# The attributes of ``driver.Options``, each either part of the key of a
# compile (``build_key``) or excluded for a reason (tests/unit/test_incremental.py
# fails for an attribute in neither list):
#
# * ``output`` is excluded as a path (only whether there is one matters: a
#   program without `main` is T013 with an output, a library without; it is
#   added to the key by ``build_key``);
# * ``emit_llvm_path``, ``emit_obj_path`` and ``emit_deps_path`` name files a
#   compile writes after it (a hit writes them too);
# * ``link_args`` reach only the link, which a hit repeats (a manifest's own
#   ``[build] link_args`` are read by the compile, so they are inputs);
# * ``embed_cache`` is the language server's (a compile with one is never
#   cached);
# * ``use_cache`` says whether this compile uses the ``build`` namespace;
# * ``dump`` (phase 8b, D-482): a compile that dumps never uses it
#   (``use_cache`` is off);
# * ``dump_cir_lowered`` (8m, D-802), ``emit_llvm_raw_path`` and
#   ``stop_after`` (the differential harness's IR dumps): each turns
#   ``use_cache`` off, since it needs lowering or codegen itself to run.
#
# ``manifest`` (a ``project.Manifest`` the CLI already read) is keyed by its
# file's path and text.
OPTION_KEYED = (
    "opt_level", "debug", "target_triple", "check_only", "stdlib", "search_paths", "manifest", "entry_main",
    "main_stack", "tests", "test_runner", "test_scope", "test_files", "leak_check", "target_info",
    "package_cache", "front_only", "static", "c_malloc",
)
# ``llvm_libc`` (phase 7d) and ``openssl`` (phase 7e) name the directories the
# link reads LLVM-libc and OpenSSL from: a hit repeats the link, so they are not
# inputs of the compile.  ``pie`` (phase 7f, D-503) chooses the link only: a
# static build's object is the same for both kinds (PIC, local-exec TLS).
OPTION_EXCLUDED = (
    "output", "emit_llvm_path", "emit_obj_path", "emit_deps_path", "embed_cache", "link_args", "use_cache",
    "llvm_libc", "openssl", "pie", "dump", "dump_cir_lowered", "emit_llvm_raw_path", "stop_after",
)


def target_parts(t: object) -> list[str]:
    """The fields of a ``targets.TargetInfo`` (or None: the generic CPU)."""
    if t is None:
        return ["generic target"]
    return [str(getattr(t, "triple", "")), str(getattr(t, "arch", "")), str(getattr(t, "os", "")),
            str(getattr(t, "cpu", "")), ",".join(sorted(getattr(t, "features", set()))),
            str(getattr(t, "llvm_cpu", "")), str(getattr(t, "llvm_features", "")), str(getattr(t, "static", False))]


def environment_parts() -> list[str]:
    """What the environment adds to every compile's key: the C compiler
    (the library symbol tables of N002 and the link), the dataflow-check
    switch, the platform."""
    import platform
    return ["CC=" + os.environ.get("CC", ""), "DF=" + os.environ.get("CHARMI0_DATAFLOW_CHECK", ""),
            sys.platform, platform.machine(), llvm_signature()]


def front_parts(path: str, opts: object) -> list[str] | None:
    """The parts of a front-end key (every flag the stages before code
    generation read, and the environment); None when the options cannot
    be keyed (an unsupported target: the compile reports it)."""
    from . import project
    try:
        tinfo = opts.target()  # type: ignore[attr-defined]
    except Exception:
        return None
    parts: list[str] = ["path", path, os.path.realpath(path), "cwd", os.getcwd()]
    parts.append("target")
    for p in target_parts(tinfo):
        parts.append(p)
    stdlib = opts.stdlib  # type: ignore[attr-defined]
    parts.append("stdlib")
    parts.append("" if stdlib is None else stdlib)
    parts.append(os.path.realpath(project.default_stdlib() if stdlib is None else stdlib))
    parts.append("roots")
    for d in opts.search_paths:  # type: ignore[attr-defined]
        parts.append(d)
    m = opts.manifest  # type: ignore[attr-defined]
    parts.append("manifest")
    if m is not None:
        parts.append(m.path)
        parts.append(hashlib.sha256(m.source.text.encode("utf-8", "surrogateescape")).hexdigest())
    from . import deps
    parts.append("pkgcache")
    parts.append(deps.package_cache_dir(opts.package_cache))  # type: ignore[attr-defined]
    parts.append(repr(opts.target_triple))  # type: ignore[attr-defined]
    parts.append(repr(opts.leak_check))  # type: ignore[attr-defined]
    parts.append(repr(opts.static))  # type: ignore[attr-defined]
    parts.append("c_malloc=" + repr(getattr(opts, "c_malloc", None)))  # phase 7g: std.heap.cexport or not
    parts.append(repr(opts.main_stack))  # type: ignore[attr-defined]
    parts.append(repr((opts.tests, opts.test_runner, opts.test_scope, opts.entry_main, opts.check_only,  # type: ignore[attr-defined]
                       opts.front_only)))  # type: ignore[attr-defined]
    parts.append("test_files")
    for f in opts.test_files:  # type: ignore[attr-defined]
        parts.append(f)
    for p in environment_parts():
        parts.append(p)
    return parts


def build_key(path: str, opts: object) -> str | None:
    """The key of the ``build`` entry of compiling ``path`` with ``opts``:
    the front-end key plus the back end's flags (``opt_level``, ``debug``,
    whether there is an ``output``)."""
    parts = front_parts(path, opts)
    if parts is None:
        return None
    parts.append("backend")
    parts.append(repr(opts.opt_level))  # type: ignore[attr-defined]
    parts.append(repr(opts.debug))  # type: ignore[attr-defined]
    parts.append(repr(opts.output is not None))  # type: ignore[attr-defined]
    return key_of("build", parts)


def obj_key(ir_text: str, cg: object) -> str:
    """The key of the ``obj`` entry of the IR text ``ir_text`` built with
    the ``codegen.Options`` ``cg``: everything LLVM's output depends on."""
    import platform
    parts: list[str] = [llvm_signature(), repr(cg.opt_level), repr(cg.debug), repr(cg.target_triple),  # type: ignore[attr-defined]
                        sys.platform, platform.machine()]
    for p in target_parts(cg.target):  # type: ignore[attr-defined]
        parts.append(p)
    parts.append(hashlib.sha256(ir_text.encode("utf-8", "surrogateescape")).hexdigest())
    return key_of("obj", parts)
