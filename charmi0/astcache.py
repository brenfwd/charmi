"""The standard library's front-end cache (phase 5i, decisions D-286;
docs/internals.md "Driver").

Parsing std's modules was about a tenth of every compile's CPU time
(each process parses the std modules it imports), and the test drivers run
one process per compile, so only an on-disk cache can help them.  What is
cached is the parser's output only -- the ``(SourceFile, ast.Module)`` pair
of a std module that parsed without any diagnostic -- never anything
resolved or checked (sema depends on the program's instantiations, macros
and comptime code).

An entry is a pickle in ``$XDG_CACHE_HOME/charmi0/std-ast/`` (default
``~/.cache/charmi0/std-ast/``) named by the sha256 of: the file's path as
given and its text, the sha256 of charmi0's own sources (``charmi0/*.py``,
computed once per process) and the Python version.  So an edited std file,
another path to it, a changed compiler or another Python never reads a
stale entry.  Writes are atomic (a temporary file in the same directory,
then ``os.replace``), so concurrent writers each leave a whole entry; an
entry that cannot be read or unpickled, or does not hold the same path and
text, is ignored (the module is parsed again and the entry rewritten).
Every load unpickles a fresh copy: nothing is shared between two compiles
or two language-server analyses.

``CHARMI0_NO_CACHE=1`` turns the cache off (read in ``enabled``, once per
process).  Every failure is silent: the cache can only make a compile
faster, never change what it reports.
"""

from __future__ import annotations

import hashlib
import os
import pickle
import sys
import tempfile

from . import ast
from .diagnostics import SourceFile

# Bumped when the entry layout changes.
FORMAT = "1"

STATE: dict[str, object] = {}  # "enabled": bool, "dir": str, "compiler": str


def enabled() -> bool:
    if "enabled" not in STATE:
        STATE["enabled"] = os.environ.get("CHARMI0_NO_CACHE", "") != "1"
    return STATE["enabled"] is True


def cache_dir() -> str:
    if "dir" not in STATE:
        base = os.environ.get("XDG_CACHE_HOME", "")
        if base == "" or not os.path.isabs(base):
            base = os.path.join(os.path.expanduser("~"), ".cache")
        STATE["dir"] = os.path.join(base, "charmi0", "std-ast")
    d = STATE["dir"]
    assert isinstance(d, str)
    return d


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


def entry_path(src: SourceFile) -> str:
    h = hashlib.sha256()
    h.update(FORMAT.encode("utf-8") + b"\0")
    h.update(compiler_hash().encode("utf-8") + b"\0")
    h.update(sys.version.encode("utf-8") + b"\0")
    h.update(src.path.encode("utf-8", "surrogatepass") + b"\0")
    h.update(src.text.encode("utf-8", "surrogatepass"))
    return os.path.join(cache_dir(), h.hexdigest() + ".pickle")


def load(src: SourceFile) -> tuple[SourceFile, ast.Module] | None:
    """The cached parse of ``src`` (a fresh copy), or None."""
    if not enabled():
        return None
    try:
        with open(entry_path(src), "rb") as f:
            data = f.read()
        got = pickle.loads(data)
    except Exception:
        return None
    if not isinstance(got, tuple) or len(got) != 2:
        return None
    file = got[0]
    module = got[1]
    if not isinstance(file, SourceFile) or not isinstance(module, ast.Module):
        return None
    if file.path != src.path or file.text != src.text:
        return None
    return file, module


def store(src: SourceFile, module: ast.Module) -> None:
    """Write the entry of ``src`` (parsed without diagnostics) atomically."""
    if not enabled():
        return
    try:
        data = pickle.dumps((src, module), protocol=pickle.HIGHEST_PROTOCOL)
    except Exception:
        return  # e.g. nested too deeply to pickle: parse it every time
    path = entry_path(src)
    d = os.path.dirname(path)
    tmp = ""
    try:
        os.makedirs(d, exist_ok=True)
        fd, tmp = tempfile.mkstemp(prefix=".tmp-", dir=d)
        with os.fdopen(fd, "wb") as f:
            f.write(data)
        os.replace(tmp, path)
        tmp = ""
    except OSError:
        pass
    finally:
        if tmp != "":
            try:
                os.unlink(tmp)
            except OSError:
                pass
