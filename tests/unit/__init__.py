"""The unit tests.

Every unit-test process gets an empty build cache of its own (phase 5i,
decisions D-286, D-440): ``XDG_CACHE_HOME`` points at a temporary directory,
removed at exit, so no test reads (or writes) the user's cache.  The
compiler processes the tests start inherit it.  The LLVM-libc cache of
static builds (phase 7d) is the exception: it is a build tool, not a compile
cache, so ``CHARMI_LLVM_LIBC_CACHE`` keeps naming the caller's
(``$XDG_CACHE_HOME/charmc/llvm-libc`` before the override), as ci.sh does;
so does ``CHARMI_WASI_SDK`` (the WASI SDK, decisions D-1943).
"""

import os
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools"))

if os.environ.get("CHARMI_UNIT_CACHE_DIR", "") == "":
    from tests import compiler as _compiler

    _compiler.pin_tool_caches()
    _cache = _compiler.private_tmpdir("unit-cache-")
    # every test's mkdtemp/TemporaryDirectory lands in the per-run dir too: a killed run leaks nothing in /tmp
    os.environ["TMPDIR"] = tempfile.tempdir = os.path.join(_cache, "tmp")
    os.makedirs(tempfile.tempdir)
    os.environ["CHARMI_UNIT_CACHE_DIR"] = _cache
    os.environ["XDG_CACHE_HOME"] = _cache
