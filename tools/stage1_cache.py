"""The wasm stage-1 cache: which cached stage-1 charmc may be run.

bootstrap/wasm_bootstrap.sh caches the stage-1 charmc it links at <cache>/<key>/charmc and records its sha256 in
<cache>/<key>/charmc.sha256.  A cached compiler is run (by the bootstrap, preflight and `./x`) only when the entry
is this user's, not writable by every user, and the file still hashes to the recorded value: a planted or
half-written binary is rebuilt, never executed.  wasm_bootstrap.sh's `stage1_cached` makes the same checks in sh.
"""

from __future__ import annotations

import glob
import hashlib
import os

CACHE_ENV = "CHARMI_WASM_STAGE1_CACHE"


def cache_root() -> str:
    """The stage-1 cache directory, as wasm_bootstrap.sh computes it."""
    xdg = os.environ.get("XDG_CACHE_HOME", "") or os.path.join(os.path.expanduser("~"), ".cache")
    return os.environ.get(CACHE_ENV, "") or os.path.join(xdg, "charmi-chain", "wasm-stage1")


def _ours(path: str) -> bool:
    """True when `path` belongs to this user and is not writable by every user (group-writable is allowed:
    per-user groups with umask 002 make it the default, as tools/deps.py's cache check allows)."""
    try:
        st = os.stat(path)
    except OSError:
        return False
    if hasattr(os, "getuid") and st.st_uid != os.getuid():
        return False
    return not st.st_mode & 0o002


def sha256_file(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for block in iter(lambda: f.read(1 << 20), b""):
            h.update(block)
    return h.hexdigest()


def verified(path: str) -> bool:
    """True when the cached stage-1 compiler `path` may be run: an executable file that this user's entry holds,
    with a `.sha256` beside it that matches its contents."""
    if not (os.path.isfile(path) and os.access(path, os.X_OK)):
        return False
    recorded = path + ".sha256"
    if not all(_ours(p) for p in (os.path.dirname(path), path, recorded)):
        return False
    try:
        with open(recorded, encoding="ascii") as f:
            want = f.read().strip()
        return len(want) == 64 and sha256_file(path) == want
    except (OSError, UnicodeDecodeError):
        return False


def verified_compilers() -> list[str]:
    """Every cached stage-1 compiler that `verified` accepts."""
    return [p for p in glob.glob(os.path.join(cache_root(), "*", "charmc")) if verified(p)]
