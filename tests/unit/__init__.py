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

import atexit
import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.join(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))), "tools"))

if os.environ.get("CHARMI_UNIT_CACHE_DIR", "") == "":
    if os.environ.get("CHARMI_LLVM_LIBC_CACHE", "") == "":
        _xdg = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
        os.environ["CHARMI_LLVM_LIBC_CACHE"] = os.path.join(_xdg, "charmc", "llvm-libc")
    if os.environ.get("CHARMI_WASI_SDK", "") == "":
        # The WASI SDK (tools/wasi_sdk.py, D-1943) is a build tool too.
        _xdg = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
        os.environ["CHARMI_WASI_SDK"] = os.path.join(_xdg, "charmc", "wasi-sdk")
    _cache = tempfile.mkdtemp(prefix="charmi-unit-cache-")
    os.environ["CHARMI_UNIT_CACHE_DIR"] = _cache
    os.environ["XDG_CACHE_HOME"] = _cache
    atexit.register(shutil.rmtree, _cache, True)
