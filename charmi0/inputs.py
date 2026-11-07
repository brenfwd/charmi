"""The file-system questions a compile asked (phase 7c, decisions D-440;
docs/internals.md "Build cache").

A cached compile (``buildcache`` namespace ``build``) is valid only while
every question the compile put to the file system still has the answer it
had.  The front end asks them through the functions of this module instead
of ``os.path``: ``isfile``, ``isdir``, ``exists``, ``islink``,
``realpath``, ``listdir``, ``readlink``, ``read_text`` (a source file or
``charmi.toml`` / ``charmi.lock``), plus the two whole-object questions
``embed`` (what reading an ``@embed_file`` target gave) and ``tree``
(whether a package-cache checkout still hashes to its lock hash).  Outside
a recording every function is the plain ``os`` call.

While a ``Log`` is installed (``start``) each question is recorded as
``(op, argument) -> answer``, the answer a short string: ``"1"`` / ``"0"``,
the real path, the sha256 of a file's bytes (``!ENOENT`` ... for a file
that cannot be read), of a directory's sorted names.  ``Log.entries`` is
what the build cache stores; ``replay`` asks the same questions again and
says whether every answer is unchanged.  A question answered two ways
during one compile (a file changed under it) makes the log ``unstable``:
nothing is stored.  ``taint`` marks a compile that did something a replay
cannot check (running git).

Plain portable code: no ``os`` function is wrapped by name lookup; the
wrappers are ordinary functions.
"""

from __future__ import annotations

import errno
import hashlib
import os

LOG: "Log | None" = None


class Log:
    def __init__(self) -> None:
        # (op, argument) -> answer, in first-asked order.
        self.entries: dict[tuple[str, str], str] = {}
        self.unstable = False
        self.tainted = False

    def note(self, op: str, arg: str, answer: str) -> None:
        key = (op, arg)
        old = self.entries.get(key)
        if old is None:
            self.entries[key] = answer
        elif old != answer:
            self.unstable = True

    def items(self) -> list[tuple[str, str, str]]:
        out: list[tuple[str, str, str]] = []
        for key in self.entries:
            out.append((key[0], key[1], self.entries[key]))
        return out

    def usable(self) -> bool:
        return not self.unstable and not self.tainted


def start() -> Log:
    """Install a fresh log (a previous one is dropped); returns it."""
    global LOG
    LOG = Log()
    return LOG


def resume(log: "Log") -> None:
    """Record into ``log`` again (the build cache adds the questions that
    listing a compile's files asks)."""
    global LOG
    LOG = log


def stop() -> None:
    global LOG
    LOG = None


def taint() -> None:
    """The compile did something ``replay`` cannot check."""
    if LOG is not None:
        LOG.tainted = True


def note(op: str, arg: str, answer: str) -> None:
    if LOG is not None:
        LOG.note(op, arg, answer)


# ---------------------------------------------------------------------------
# The questions


def bool_answer(b: bool) -> str:
    return "1" if b else "0"


def isfile(path: str) -> bool:
    got = os.path.isfile(path)
    if LOG is not None:
        LOG.note("isfile", path, bool_answer(got))
    return got


def isdir(path: str) -> bool:
    got = os.path.isdir(path)
    if LOG is not None:
        LOG.note("isdir", path, bool_answer(got))
    return got


def exists(path: str) -> bool:
    got = os.path.exists(path)
    if LOG is not None:
        LOG.note("exists", path, bool_answer(got))
    return got


def islink(path: str) -> bool:
    got = os.path.islink(path)
    if LOG is not None:
        LOG.note("islink", path, bool_answer(got))
    return got


def realpath(path: str) -> str:
    got = os.path.realpath(path)
    if LOG is not None:
        LOG.note("realpath", path, got)
    return got


def readlink(path: str) -> str:
    """``os.readlink`` (raises ``OSError``)."""
    try:
        got = os.readlink(path)
    except OSError as exc:
        if LOG is not None:
            LOG.note("readlink", path, "!" + errno_name(exc))
        raise
    if LOG is not None:
        LOG.note("readlink", path, got)
    return got


def names_digest(names: list[str]) -> str:
    h = hashlib.sha256()
    for n in sorted(names):
        h.update(n.encode("utf-8", "surrogateescape") + b"\0")
    return h.hexdigest()


def listdir(path: str) -> list[str]:
    """``os.listdir`` (raises ``OSError``)."""
    try:
        got = os.listdir(path)
    except OSError as exc:
        if LOG is not None:
            LOG.note("listdir", path, "!" + errno_name(exc))
        raise
    if LOG is not None:
        LOG.note("listdir", path, names_digest(got))
    return got


def exact_case(base: str, parts: list[str]) -> bool:
    """Whether ``base/parts[0]/.../parts[-1]`` names its entries with exactly
    this case: each part is an entry of its parent's ``listdir``.  On a
    case-insensitive file system (APFS, NTFS) ``isfile("std/str/Format.charmi")``
    is true for ``std/str/format.charmi``; module and package lookup must not
    see that file under the other spelling (decisions D-514)."""
    d = base
    for part in parts:
        try:
            names = listdir(d)
        except OSError:
            return False
        if part not in names:
            return False
        d = os.path.join(d, part)
    return True


def errno_name(exc: OSError) -> str:
    code = exc.errno
    if code is None:
        return "EIO"
    if code == errno.ENOENT:
        return "ENOENT"
    if code == errno.ENOTDIR:
        return "ENOTDIR"
    if code == errno.EACCES:
        return "EACCES"
    return "E" + str(code)


def file_answer(path: str) -> tuple[str, bytes]:
    """(answer, bytes): the sha256 of the file's bytes, or ``!ERRNO`` and
    no bytes."""
    try:
        with open(path, "rb") as f:
            data = f.read()
    except OSError as exc:
        return "!" + errno_name(exc), b""
    return hashlib.sha256(data).hexdigest(), data


def read_text(path: str) -> str:
    """The text of the UTF-8 file ``path``; raises ``OSError`` or
    ``UnicodeDecodeError`` as ``open(path, "r", encoding="utf-8").read()``
    does.  The answer recorded is the hash of the bytes."""
    answer, data = file_answer(path)
    if LOG is not None:
        LOG.note("read", path, answer)
    if answer.startswith("!"):
        # Raise the real error (message and errno) the plain open gives.
        with open(path, "r", encoding="utf-8") as f:
            return f.read()
    # The universal newlines of a text-mode ``open``.
    return data.decode("utf-8").replace("\r\n", "\n").replace("\r", "\n")


# ---------------------------------------------------------------------------
# Whole-object questions


def embed_answer(real: str, limit: int) -> str:
    """What reading the embedded file ``real`` gives, as a short string:
    the hash of its bytes, or ``!CODE:what`` of the failure."""
    from . import embed
    rd = embed.read_file(real, limit, None)
    if rd.ok:
        return hashlib.sha256(rd.data).hexdigest()
    return "!" + rd.code + ":" + rd.what


def tree_answer(real: str, expected: str) -> str:
    from . import deps
    return bool_answer(deps.content_matches(real, expected))


def symbols_digest(syms: set[str]) -> str:
    return names_digest(list(syms))


def csyms_answer(lib: str) -> str:
    """A digest of the symbols the shared library ``lib`` defines (found
    with the C compiler, ``$CC``, as ``csyms.library_symbols`` does)."""
    from . import csyms
    path = csyms.find_library(lib)
    syms: set[str] = set()
    if path != "":
        syms = csyms.file_symbols(path, 0)
    return symbols_digest(syms)


def answer_now(op: str, arg: str) -> str:
    """The answer to question (``op``, ``arg``) now, without recording."""
    if op == "isfile":
        return bool_answer(os.path.isfile(arg))
    if op == "isdir":
        return bool_answer(os.path.isdir(arg))
    if op == "exists":
        return bool_answer(os.path.exists(arg))
    if op == "islink":
        return bool_answer(os.path.islink(arg))
    if op == "realpath":
        return os.path.realpath(arg)
    if op == "readlink":
        try:
            return os.readlink(arg)
        except OSError as exc:
            return "!" + errno_name(exc)
    if op == "listdir":
        try:
            return names_digest(os.listdir(arg))
        except OSError as exc:
            return "!" + errno_name(exc)
    if op == "read":
        return file_answer(arg)[0]
    if op == "embed":
        # arg: "<limit>\0<real path>"
        sep = arg.find("\0")
        if sep < 0:
            return "?"
        return embed_answer(arg[sep + 1:], int(arg[:sep]))
    if op == "tree":
        sep = arg.find("\0")
        if sep < 0:
            return "?"
        return tree_answer(arg[:sep], arg[sep + 1:])
    if op == "csyms":
        return csyms_answer(arg)
    return "?"


def replay(entries: list[tuple[str, str, str]]) -> bool:
    """True iff every recorded question still has its answer."""
    for op, arg, answer in entries:
        try:
            now = answer_now(op, arg)
        except Exception:
            return False
        if now != answer:
            return False
    return True
