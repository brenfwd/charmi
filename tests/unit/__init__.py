"""charmi0's unit tests.

Every unit-test process gets an empty build cache of its own (phase 5i,
decisions D-286, D-440): ``XDG_CACHE_HOME`` points at a temporary directory,
removed at exit, so no test reads (or writes) the user's cache.  The
compiler processes the tests start inherit it.
"""

import atexit
import os
import shutil
import tempfile

if os.environ.get("CHARMI_UNIT_CACHE_DIR", "") == "":
    _cache = tempfile.mkdtemp(prefix="charmi-unit-cache-")
    os.environ["CHARMI_UNIT_CACHE_DIR"] = _cache
    os.environ["XDG_CACHE_HOME"] = _cache
    atexit.register(shutil.rmtree, _cache, True)
