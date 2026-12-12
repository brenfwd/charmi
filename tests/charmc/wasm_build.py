#!/usr/bin/env python3
"""The `charmc-build` stage: HEAD's charmc from the wasm route.

    uv run python tests/charmc/wasm_build.py      # prints `wasm: HEAD charmc PATH` last

bootstrap/wasm_bootstrap.sh --stop-after head: the checked-in seed's stage 1 (cached host-wide by the seed, the
host's C facts and LLVM: about 10 minutes cold under bootstrap/wasm.c, nothing warm), which builds this tree's charmc
at -O2.  The result is kept in tests/compiler.wasm_head_dir()/<tools/chain_hash.py wasm_head_hash>/charmc, shared
by every checkout on the host (`$CHARMI_WASM_HEAD` moves it), so a tree another checkout already built costs nothing.
tests/compiler.py runs a hard link of it inside the checkout (build/wasm-bin), so that charmc finds the checkout's std;
`$CHARMC` overrides it.
"""

from __future__ import annotations

import fcntl
import os
import shlex
import shutil
import subprocess
import sys
import threading
import time

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))

import toolchain_index  # noqa: E402
from tests import compiler  # noqa: E402
from xcli import scope as xcli_scope  # noqa: E402

TIMEOUT = int(3600 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1")))  # scaled
# How many HEAD builds the host keeps (each about 130 MB); the newest used ones stay.
KEEP = 16


def scope() -> list[str]:
    """Each build's memory-capped scope (CLAUDE.md), as bootstrap/verify.sh's: $CHARMI_BOOTSTRAP_SCOPE
    (empty: none), else xcli.scope.scope_prefix() (honors CHARMI_X_NO_SLICE=1, idempotent inside charmi.slice,
    and probes systemd-run --user so headless/CI hosts without a user bus fall back cleanly)."""
    s = os.environ.get("CHARMI_BOOTSTRAP_SCOPE")
    if s is not None:
        return shlex.split(s)
    return xcli_scope.scope_prefix()


def link_bin(charmc: str) -> None:
    """build/bin/charmi and build/bin/charmc: stable links to HEAD's binary for PATH, as the chain makes."""
    d = os.path.join(ROOT, "build", "bin")
    os.makedirs(d, exist_ok=True)
    for name in ("charmi", "charmc"):
        tmp = os.path.join(d, f".{name}.{os.getpid()}")
        os.symlink(charmc, tmp)
        os.replace(tmp, os.path.join(d, name))


KEEP_OLD_KEYS = 1  # the previous key stays: a test run started before an edit of charmc/ still execs it (K0203 flake)


def stale_keys(top: str, current: str) -> list[str]:
    """The key directories of `top` other than `current`, newest first."""
    keys = [os.path.join(top, k) for k in os.listdir(top) if os.path.join(top, k) != current]
    return sorted((k for k in keys if os.path.isdir(k)), key=os.path.getmtime, reverse=True)


def place_local(charmc: str) -> str:
    """compiler.wasm_local_binary(): a hard link (else a copy) of the shared binary inside this checkout, so that
    the std charmc finds above its executable is this checkout's; all but the newest older key's link are removed."""
    local = compiler.wasm_local_binary()
    d = os.path.dirname(local)
    top = os.path.dirname(d)
    os.makedirs(d, exist_ok=True)
    # One placement per checkout at a time: a racing run's removal of "older" keys must not take the key another
    # run has just made current, and each run's temp file is its own (pid and thread).
    with open(top + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        os.makedirs(d, exist_ok=True)
        for old in stale_keys(top, d)[KEEP_OLD_KEYS:]:
            shutil.rmtree(old, ignore_errors=True)
        tmp = os.path.join(d, f".charmc.{os.getpid()}.{threading.get_ident()}")
        try:
            os.link(charmc, tmp)
        except OSError:
            shutil.copy2(charmc, tmp)
        try:
            os.replace(tmp, local)  # a no-op that keeps `tmp` when `local` is already a link to the same file
        finally:
            if os.path.lexists(tmp):
                os.unlink(tmp)
    return local


def prune(top: str, keep: str) -> None:
    """Keeps the KEEP most recently used HEAD builds in `top` (a hit touches its directory)."""
    dirs = [os.path.join(top, d) for d in os.listdir(top) if os.path.isdir(os.path.join(top, d))]
    dirs.sort(key=lambda d: os.stat(d).st_mtime, reverse=True)
    for d in dirs[KEEP:]:
        if d != keep:
            shutil.rmtree(d, ignore_errors=True)
            try:
                os.remove(d + ".lock")
            except OSError:
                pass


def build(out: str) -> int:
    """Builds HEAD's charmc into `out`/charmc; the exit status."""
    work = os.path.join(ROOT, "build", "wasm-head")
    cmd = scope() + ["timeout", str(TIMEOUT), "sh", os.path.join(ROOT, "bootstrap", "wasm_bootstrap.sh"),
                     "--stop-after", "head", "--out", work]
    p = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL)
    head = os.path.join(work, "head", "charmc")
    if p.returncode != 0 or not os.path.isfile(head):
        print(f"charmc-build: FAIL: bootstrap/wasm_bootstrap.sh --stop-after head exited with {p.returncode}"
              " (its error is above; only if it reads `head failed` is the seed at fault: the seed's commit,"
              " bootstrap/charmc.wasm.txt, cannot compile this tree; refresh the seed, docs/bootstrap.md"
              " \"Refreshing the seed\")", file=sys.stderr)
        return 1
    part = os.path.join(out, f"charmc.part.{os.getpid()}")
    shutil.copy2(head, part)
    with open(part, "rb") as f:  # on disk, and executable, before the name exists
        os.fsync(f.fileno())
    os.chmod(part, 0o755)
    os.replace(part, os.path.join(out, "charmc"))
    try:  # the hash -> commit index (WK8): a build that cannot be recorded is still a build
        toolchain_index.record(os.path.join(out, "charmc"), toolchain_index.head_commit(), toolchain_index.index_path())
    except (OSError, subprocess.CalledProcessError) as e:
        print(f"wasm: not recorded in the toolchain index: {e}", file=sys.stderr)
    return 0


def main() -> int:
    t0 = time.monotonic()
    charmc = compiler.wasm_binary()
    out = os.path.dirname(charmc)
    top = os.path.dirname(out)
    os.makedirs(out, exist_ok=True)
    # One build per key at a time: another checkout building the same tree is waited for, not repeated.
    with open(out + ".lock", "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if os.access(charmc, os.X_OK):
            print("wasm: HEAD cached")
            os.utime(out)
        else:
            rc = build(out)
            if rc != 0:
                return rc
            print(f"wasm: HEAD built in {time.monotonic() - t0:.0f} s")
            prune(top, out)
    charmc = place_local(charmc)
    link_bin(charmc)
    print(f"wasm: HEAD charmc {charmc}")
    print(f"charmc-build: wasm: {charmc} ({time.monotonic() - t0:.1f} s)")
    return 0


if __name__ == "__main__":
    sys.exit(main())
