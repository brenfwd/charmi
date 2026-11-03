"""``@embed_file("path")``: where a path leads and how the file is read
(spec 6.1, 7.6; phase 4d, decisions D-162..D-166, D-169).

Sema (``Checker.embed``) calls ``resolve_path`` for every call it checks
and, when the path is acceptable, ``EmbedSession.read`` for the file it
names.  Nothing here reports a diagnostic: the results carry the code
(C004, or D003 for a file over ``EMBED_LIMIT``), the message and a note,
and sema reports them at the path literal.

* **Resolution** (``resolve_path``, D-163, D-169, D-206): the path is
  relative to the directory of the module whose source contains the call
  (its real path, ``resolve.ModuleScope.real_path``) and must stay inside
  that module's ``Boundary``: for a module of a package (its source root
  lies inside the directory holding ``charmi.toml``) the package directory,
  or the module's own source root; otherwise (no ``charmi.toml``, or a root
  outside the package: ``[source] path``, ``-I``, ``std``) the module's own
  source root (``project.SourceRoot.real``; an entry file outside every
  root: its own real directory).  ``/`` is the only separator; an empty
  path, a NUL, a ``\\``, an absolute path, a path ending in ``/``, ``/.``
  or ``/..`` and a path that is not UTF-8 are refused before the file
  system is asked.  ``..`` is resolved lexically (``os.path.normpath``) and
  may not leave the boundary; then ``os.path.realpath`` (symbolic links
  followed) must be inside it too.  A module whose real path lies outside
  its boundary (a symbolic link out of it) embeds nothing.  The *printed*
  path, which every message, ``--emit-deps`` and
  ``HProgram.embedded_files`` show, is the boundary as printed (the source
  root for a file inside it, else the package directory) joined with the
  file's path below its real path, so it names the file actually read.
* **Reading** (``read_file``, D-164): ``stat`` first, so a directory, FIFO,
  socket or device is refused without being opened; then ``open`` with
  ``O_RDONLY | O_NONBLOCK`` (a FIFO swapped in after the ``stat`` cannot
  block the compiler), ``fstat`` again, and reads until end of file.  N is
  the number of bytes read, never ``st_size``; a file longer than
  ``EMBED_LIMIT`` is D003.
* **Once per build** (``EmbedSession``): one session per compilation
  memoizes the result of every real path it was asked for, so a file is
  read at most once however many calls, modules or instances embed it, and
  every use sees the same bytes; a failure's message is still worded per
  call (``failure_message``: whether *this* spelling is a dangling link).
  ``attempted`` lists every real path asked for, in order (failed ones
  too: the language server watches them); ``unsaved`` names the modules
  that are editor buffers without a file (their calls are C004).  A
  ``FileCache`` (the language server's) outlives sessions: it keeps the
  bytes of each file by (device, inode, ``st_mtime_ns``, ``st_ctime_ns``,
  ``st_size``) of the opened file, so re-analysis while typing does not
  re-read a large file -- the file is still opened every time, so a file
  that became unreadable fails as in ``charmi0 check``.
"""

from __future__ import annotations

import errno
import hashlib
import os
import stat

from . import inputs

# The largest file charmi0 embeds (an implementation limit, D003; D-164).
EMBED_LIMIT = 16 * 1024 * 1024
READ_CHUNK = 1 << 20


def size_text(n: int) -> str:
    """``16 MiB (16777216 bytes)`` for messages."""
    if n % (1024 * 1024) == 0:
        return f"{n // (1024 * 1024)} MiB ({n} bytes)"
    return f"{n} bytes"


def inside(path: str, root: str) -> bool:
    """``path`` is ``root`` or below it (both normalized, absolute)."""
    if path == root:
        return True
    prefix = root
    if not prefix.endswith(os.sep):
        prefix = prefix + os.sep
    return path.startswith(prefix)


MANIFEST_NAME = "charmi.toml"  # project.MANIFEST_NAME (embed.py imports no stage)


def nested_manifest(where: str, pkg: str) -> bool:
    """A ``charmi.toml`` lies in ``where`` or a directory above it below
    ``pkg`` (both normalized, absolute; ``where`` inside ``pkg``): a source
    root there belongs to that nested package, not to ``pkg`` (phase 4i
    review, decisions D-206)."""
    cur = where
    while cur != pkg and inside(cur, pkg):
        if inputs.isfile(os.path.join(cur, MANIFEST_NAME)):
            return True
        parent = os.path.dirname(cur)
        if parent == cur:
            return False
        cur = parent
    return False


def show(text: str) -> str:
    """``text`` (a path) for a message: control characters escaped
    (``\\n``, ``\\t``, ``\\r``, ``\\xHH``), so a diagnostic stays one line
    and never sends terminal control sequences (D-169)."""
    out: list[str] = []
    for ch in text:
        c = ord(ch)
        if ch == "\n":
            out.append("\\n")
        elif ch == "\t":
            out.append("\\t")
        elif ch == "\r":
            out.append("\\r")
        elif c < 0x20 or c == 0x7F or 0x80 <= c < 0xA0:
            out.append("\\x" + format(c, "02x"))
        else:
            out.append(ch)
    return "".join(out)


def path_problem(raw: bytes) -> str:
    """Why the literal path ``raw`` is refused before the file system is
    asked, or "" (D-163, D-169)."""
    if len(raw) == 0:
        return "the `@embed_file` path is empty"
    if b"\x00" in raw:
        return "the `@embed_file` path contains a NUL byte"
    try:
        text = raw.decode("utf-8")
    except UnicodeDecodeError:
        return "the `@embed_file` path is not valid UTF-8"
    shown = show(text)
    if "\\" in text:
        return f"the `@embed_file` path `{shown}` contains `\\`: the only path separator is `/`"
    if text.startswith("/"):
        return f"the `@embed_file` path `{shown}` is absolute: it must be relative to the calling file's directory"
    if text.endswith("/"):
        return f"the `@embed_file` path `{shown}` ends in `/`: it must name a file"
    last = text.split("/")[-1]
    if last == "." or last == "..":
        # `f/.` and `f/..` name a directory (or nothing, when `f` is a
        # file), never a file, like a trailing `/`.
        if last == text:
            return f"the `@embed_file` path `{shown}` names a directory: it must name a file"
        return f"the `@embed_file` path `{shown}` ends in `/{last}`: it must name a file"
    return ""


class Boundary:
    """Where the ``@embed_file`` paths of one module may lead (D-163,
    D-206).  ``kind`` "package": the module belongs to the package whose
    ``charmi.toml`` lies in ``dir`` (as printed; ``real`` its real path), so
    a path may lead anywhere in the package directory -- or, as before the
    package rule, anywhere in the module's own source root ``root_dir`` /
    ``root_real``, which matters only for a root that is a symbolic link out
    of the package.  ``kind`` "root": a module of no package (no
    ``charmi.toml``: the input file's directory) or of a root outside the
    package (``[source] path``, ``-I``, ``std``; Phase 7's dependencies will
    get a package directory of their own): its source root alone, so
    ``dir`` / ``real`` equal ``root_dir`` / ``root_real``."""

    def __init__(self, kind: str, dir: str, real: str, root_dir: str, root_real: str) -> None:
        self.kind = kind
        self.dir = dir
        self.real = real
        self.root_dir = root_dir
        self.root_real = root_real

    def contains(self, path: str) -> bool:
        """The absolute normalized ``path`` is inside the boundary."""
        return inside(path, self.real) or inside(path, self.root_real)

    def printed(self, path: str) -> str:
        """``path`` (absolute, normalized) as printed (D-169): below the
        source root as printed when it is inside the root (``src/data/x``),
        else below the package directory as printed (``data/x``)."""
        if inside(path, self.root_real) or self.kind != "package":
            return printed_below(path, self.root_dir, self.root_real)
        return printed_below(path, self.dir, self.real)

    def what(self) -> str:
        """``the package `p``` / ``the source root `src```, for messages."""
        if self.kind == "package":
            return f"the package `{show(self.dir)}`"
        return f"the source root `{show(self.dir)}`"

    def own(self) -> str:
        """``its package`` / ``its source root``."""
        if self.kind == "package":
            return "its package"
        return "its source root"


def root_boundary(root_dir: str, root_real: str) -> Boundary:
    """The boundary of a module of no package: its source root alone."""
    return Boundary("root", root_dir, root_real, root_dir, root_real)


def package_boundary(pkg_dir: str, pkg_real: str, root_dir: str, root_real: str) -> Boundary:
    """The boundary of a module of the package in ``pkg_dir`` whose source
    root is ``root_dir`` (D-206)."""
    if pkg_dir == "":
        pkg_dir = "."
    return Boundary("package", pkg_dir, pkg_real, root_dir, root_real)


class Resolved:
    """Where an ``@embed_file`` path leads.  ``problem``: "" when it may be
    read, else the C004 message (``note`` says why); ``text``: the path as
    written; ``printed``: the file as the driver prints paths -- the
    boundary as printed joined with the file's path below its real path
    (``Boundary.printed``: what diagnostics, ``--emit-deps`` and
    ``HProgram.embedded_files`` show, so it names the file actually read,
    D-169); ``lexical``: the real directory of the module joined with
    ``text``, normalized; ``real``: its ``os.path.realpath``; ``boundary``:
    where it must stay (``Boundary``); ``root_dir`` / ``root_real``: the
    boundary as printed and its real path (the package directory for a
    module of a package); ``from_dir``: the module's real directory as
    printed (what ``text`` is relative to); ``module_shown``: the module's
    real path as printed (differs from the module's printed path when it
    is reached through a symbolic link)."""

    def __init__(self, boundary: Boundary) -> None:
        self.problem = ""
        self.note = ""
        self.text = ""
        self.printed = ""
        self.lexical = ""
        self.real = ""
        self.boundary = boundary
        self.root_dir = boundary.dir
        self.root_real = boundary.real
        self.from_dir = ""
        self.module_shown = ""


def root_note(res: Resolved) -> str:
    b = res.boundary
    if b.kind == "package":
        return (f"`@embed_file` paths are relative to the calling file's directory and must stay inside its package "
                f"`{show(b.dir)}`, the directory holding `charmi.toml` (decisions D-163, D-206)")
    return f"`@embed_file` paths are relative to the calling file's directory and must stay inside its source root " \
           f"`{show(b.dir)}` (decisions D-163)"


def printed_below(real: str, root_dir: str, root_real: str) -> str:
    """The absolute normalized path ``real`` as printed: ``root_dir`` (the
    root as printed, whose real path is ``root_real``) joined with
    ``real``'s path relative to ``root_real`` (D-169).  For a path inside
    the root this names the same file as ``real``."""
    rel = os.path.relpath(real, root_real)
    if rel == ".":
        return os.path.normpath(root_dir)
    return os.path.normpath(os.path.join(root_dir, rel))


def resolve_path(raw: bytes, module_path: str, module_real: str, boundary: Boundary) -> Resolved:
    """Resolve the literal path ``raw`` of a call in the module printed as
    ``module_path`` (real path ``module_real``) whose paths must stay inside
    ``boundary`` (its package directory or source root, D-206)."""
    res = Resolved(boundary)
    why = path_problem(raw)
    if why != "":
        res.problem = why
        res.note = root_note(res)
        return res
    text = raw.decode("utf-8")
    res.text = text
    real_dir = os.path.dirname(module_real)
    if not boundary.contains(real_dir):
        # The module file is a symbolic link out of its boundary: every file
        # next to its real path is outside it (D-169).
        res.problem = (f"`@embed_file` cannot be used in `{show(module_path)}`: its real path `{show(module_real)}` "
                       f"lies outside {boundary.own()} `{show(boundary.dir)}`")
        res.note = (f"`{show(module_path)}` is reached through a symbolic link; `@embed_file` paths are relative to "
                    f"the directory of the file's real path, and every file there is outside {boundary.own()} "
                    f"(decisions D-163, D-169, D-206)")
        return res
    res.from_dir = boundary.printed(real_dir)
    res.module_shown = boundary.printed(module_real)
    parts = text.split("/")
    res.lexical = os.path.normpath(os.path.join(real_dir, *parts))
    res.printed = boundary.printed(res.lexical)
    if not boundary.contains(res.lexical):
        res.problem = f"the `@embed_file` path `{show(text)}` leaves {boundary.what()}"
        res.note = (f"`{show(text)}` from `{show(res.from_dir)}` is `{show(res.printed)}`, outside "
                    f"{boundary.what()}; `..` may not leave it (decisions D-163, D-206)")
        return res
    res.real = inputs.realpath(res.lexical)
    if not boundary.contains(res.real):
        res.problem = (f"the `@embed_file` path `{show(text)}` leads outside {boundary.what()} "
                       "through a symbolic link")
        res.note = (f"`{show(res.printed)}` leads to `{show(res.real)}`, outside {boundary.what()} "
                    "(decisions D-163, D-206)")
        return res
    return res


class EmbedRead:
    """The result of reading one file: ``ok`` with ``data``, or ``code``
    (C004 / D003) with ``what`` and ``note``.  ``missing``: the file does
    not exist (``ENOENT`` / ``ENOTDIR``); whether the spelling a call used
    is a dangling symbolic link is decided per call (``failure_message``),
    since one real path may be reached through several spellings."""

    def __init__(self, ok: bool, data: bytes, code: str, what: str, note: str) -> None:
        self.ok = ok
        self.data = data
        self.code = code
        self.what = what  # "no such file", "it is a directory, not a regular file", ...
        self.note = note
        self.missing = False


def failure_message(res: Resolved, rd: EmbedRead) -> str:
    """The message of a failed read for the call that resolved to
    ``res``: ``cannot embed `PRINTED`: WHAT``."""
    what = rd.what
    if rd.missing and inputs.islink(res.lexical):
        try:
            target = inputs.readlink(res.lexical)
        except OSError:
            target = "?"
        what = f"it is a symbolic link to `{show(target)}`, which does not exist"
    return f"cannot embed `{show(res.printed)}`: {what}"


def failed(code: str, what: str, note: str = "") -> EmbedRead:
    return EmbedRead(False, b"", code, what, note)


def file_kind(mode: int) -> str:
    """What a file that is not a regular file is."""
    if stat.S_ISDIR(mode):
        return "a directory"
    if stat.S_ISFIFO(mode):
        return "a FIFO (named pipe)"
    if stat.S_ISSOCK(mode):
        return "a socket"
    if stat.S_ISCHR(mode):
        return "a character device"
    if stat.S_ISBLK(mode):
        return "a block device"
    return "not a regular file"


def not_regular(mode: int) -> EmbedRead:
    kind = file_kind(mode)
    if kind == "not a regular file":
        return failed("C004", "it is not a regular file")
    return failed("C004", f"it is {kind}, not a regular file",
                  "only regular files are embedded; the compiler never opens anything else (decisions D-164)")


def os_failure(exc: OSError) -> EmbedRead:
    """The C004 for a failed ``stat`` / ``open`` / ``read``."""
    code = exc.errno
    if code == errno.ENOENT or code == errno.ENOTDIR:
        rd = failed("C004", "no such file")
        rd.missing = True
        return rd
    if code == errno.EACCES or code == errno.EPERM:
        return failed("C004", "permission denied")
    if code == errno.ELOOP:
        return failed("C004", "too many levels of symbolic links (a symbolic link loop?)")
    reason = exc.strerror
    if reason is None or reason == "":
        reason = str(exc)
    return failed("C004", f"an I/O error: {reason}")


def too_large(n: int, limit: int, exact: bool) -> EmbedRead:
    size = f"{n} bytes" if exact else f"more than {limit} bytes"
    return failed("D003", f"it is {size}, more than charmi0 embeds (at most {size_text(limit)})",
                  "this is an implementation limit of charmi0 (decisions D-164)")


class CachedFile:
    def __init__(self, st: os.stat_result, data: bytes) -> None:
        self.dev = st.st_dev
        self.ino = st.st_ino
        self.mtime_ns = st.st_mtime_ns
        self.ctime_ns = st.st_ctime_ns
        self.size = st.st_size
        self.data = data

    def matches(self, st: os.stat_result) -> bool:
        return (self.dev == st.st_dev and self.ino == st.st_ino and self.mtime_ns == st.st_mtime_ns
                and self.ctime_ns == st.st_ctime_ns and self.size == st.st_size)


class FileCache:
    """The bytes of embedded files across compilations (the language
    server's), by real path, valid while (device, inode, ``st_mtime_ns``,
    ``st_ctime_ns``, ``st_size``) of the opened file are unchanged.  It
    saves the reading only: ``read_file`` opens the file every time, so
    an embedded file that became unreadable (``chmod 000``) is C004 as in
    ``charmi0 check`` (D-167, D-169)."""

    def __init__(self) -> None:
        self.files: dict[str, CachedFile] = {}
        self.reads = 0  # files actually read (tests)

    def lookup(self, real: str, st: os.stat_result) -> bytes | None:
        c = self.files.get(real)
        if c is None or not c.matches(st):
            return None
        return c.data

    def store(self, real: str, st: os.stat_result, data: bytes) -> None:
        self.files[real] = CachedFile(st, data)


def read_file(real: str, limit: int, cache: FileCache | None) -> EmbedRead:
    """Read the regular file ``real`` (D-164): never blocks, never reads
    more than ``limit`` + 1 bytes.  With a ``cache``, the bytes of an
    unchanged file are taken from it once the file has been opened."""
    try:
        st = os.stat(real)
    except OSError as exc:
        return os_failure(exc)
    if not stat.S_ISREG(st.st_mode):
        return not_regular(st.st_mode)
    if st.st_size > limit:
        return too_large(st.st_size, limit, True)
    try:
        fd = os.open(real, os.O_RDONLY | os.O_NONBLOCK | os.O_CLOEXEC | os.O_NOFOLLOW)
    except OSError as exc:
        return os_failure(exc)
    chunks: list[bytes] = []
    total = 0
    try:
        fst = os.fstat(fd)
        if not stat.S_ISREG(fst.st_mode):
            return not_regular(fst.st_mode)
        if fst.st_size > limit:
            return too_large(fst.st_size, limit, True)
        if cache is not None:
            hit = cache.lookup(real, fst)
            if hit is not None:
                return EmbedRead(True, hit, "", "", "")
        while True:
            want = limit + 1 - total
            if want > READ_CHUNK:
                want = READ_CHUNK
            chunk = os.read(fd, want)
            if len(chunk) == 0:
                break
            chunks.append(chunk)
            total += len(chunk)
            if total > limit:
                return too_large(total, limit, False)
    except OSError as exc:
        return os_failure(exc)
    finally:
        os.close(fd)
    data = b"".join(chunks)
    if cache is not None:
        cache.reads += 1
        cache.store(real, fst, data)
    return EmbedRead(True, data, "", "", "")


def embed_read_answer(rd: EmbedRead) -> str:
    """``inputs.embed_answer``'s string for a read result."""
    if rd.ok:
        return hashlib.sha256(rd.data).hexdigest()
    return "!" + rd.code + ":" + rd.what


class EmbedSession:
    """The embedded files of one compilation (D-165): each real path is
    read at most once, and every later request gets the same result.
    ``unsaved``: the printed paths of modules whose text is an editor
    buffer with no file (the language server's ``untitled:`` documents):
    they have no directory, so their ``@embed_file`` calls are C004
    (D-169)."""

    def __init__(self, cache: FileCache | None = None, limit: int = EMBED_LIMIT) -> None:
        self.cache = cache
        self.limit = limit
        self.results: dict[str, EmbedRead] = {}
        self.attempted: list[str] = []
        self.unsaved: set[str] = set()

    def read(self, res: Resolved) -> EmbedRead:
        got = self.results.get(res.real)
        if got is not None:
            return got
        self.attempted.append(res.real)
        got = read_file(res.real, self.limit, self.cache)
        self.results[res.real] = got
        if inputs.LOG is not None:
            # The build cache's input log (phase 7c): what this read gave.
            inputs.LOG.note("embed", str(self.limit) + "\0" + res.real, embed_read_answer(got))
        return got

    def note_attempt(self, real: str) -> None:
        """A path that was refused before reading (it escapes the root):
        still a file whose appearance matters to the language server."""
        if real != "" and real not in self.results and real not in self.attempted:
            self.attempted.append(real)


# ---------------------------------------------------------------------------
# Make-style dependency files (``--emit-deps``, D-166)


def depfile_problem(path: str) -> str:
    """Why ``path`` cannot be written in a Make rule, or "": a newline or
    carriage return has no Make spelling (D-166, D-169)."""
    if "\n" in path:
        return f"the path `{show(path)}` contains a newline, which a Make rule cannot express"
    if "\r" in path:
        return f"the path `{show(path)}` contains a carriage return, which a Make rule cannot express"
    return ""


def make_escape(path: str) -> str:
    """A path as one word of a Make rule (D-166, D-169), as GCC's ``-MD``
    writes it plus ``:``: a space or tab as ``\\ `` / ``\\<TAB>`` (the
    backslashes before it doubled), ``#`` as ``\\#``, ``:`` as ``\\:``, ``$``
    as ``$$``, and backslashes at the end of the path doubled (so the
    separator after it is not escaped).  ``depfile_problem`` refuses what
    has no spelling."""
    out: list[str] = []
    slashes = 0
    for ch in path:
        if ch == "\\":
            slashes += 1
            out.append(ch)
            continue
        if ch == " " or ch == "\t":
            out.append("\\" * slashes)
            out.append("\\" + ch)
        elif ch == "#" or ch == ":":
            out.append("\\" + ch)
        elif ch == "$":
            out.append("$$")
        else:
            out.append(ch)
        slashes = 0
    out.append("\\" * slashes)
    return "".join(out)


def depfile_text(target: str, deps: list[str]) -> str:
    """``TARGET: DEP...`` with the dependencies sorted and deduplicated,
    one per continuation line.  Raises ``ValueError`` (the message) for a
    path ``depfile_problem`` refuses."""
    seen: set[str] = set()
    uniq: list[str] = []
    for d in deps:
        if d not in seen:
            seen.add(d)
            uniq.append(d)
    uniq.sort()
    for p in [target] + uniq:
        why = depfile_problem(p)
        if why != "":
            raise ValueError(why)
    lines = [make_escape(target) + ":"]
    for d in uniq:
        lines.append(" " + make_escape(d))
    return " \\\n".join(lines) + "\n"


def write_atomic(path: str, text: str) -> None:
    """Write ``text`` to ``path`` through a temporary file in the same
    directory, renamed over it (a reader never sees half a file).  Paths
    are bytes on POSIX: a path that is not UTF-8 reaches ``text`` with
    surrogate escapes (``os.fsdecode``) and is written back as the same
    bytes (D-169).  Raises ``OSError``; the temporary file never stays
    behind."""
    d = os.path.dirname(path)
    if d == "":
        d = "."
    base = os.path.basename(path)
    tmp = os.path.join(d, "." + base + f".tmp{os.getpid()}")
    data = text.encode("utf-8", "surrogateescape")
    done = False
    try:
        with open(tmp, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        done = True
    finally:
        if not done:
            try:
                os.unlink(tmp)
            except OSError:
                pass
