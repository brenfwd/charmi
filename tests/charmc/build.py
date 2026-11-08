"""Builds HEAD's charmc through the bootstrap chain (scripts/bootstrap_chain.sh,
D-1374) into ``build/chain/head/<hash>/charmc``, the compiler every test uses.
With ``--charmi0``: builds charmc with charmi0 into ``build/charmc/<hash>/charmc`` (phase 8b,
decisions D-485/D-487): the hash covers charmc/, std/ and charmi0/ (minus
lsp/, fmt/, bindgen/), uncommitted changes included, so an unchanged tree
reuses the binary; the three newest builds are kept.  Prints the build's
wall time, CPU time and peak RSS (``ru_maxrss`` of the compile).

    uv run python tests/charmc/build.py [-O0|-O2] [--force]

ci.sh's ``charmc-build`` stage runs it; ``CHARMC_OPT`` chooses the level
(default -O0, D-487).
"""

from __future__ import annotations

import os
import resource
import shutil
import subprocess
import sys
import time

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import harness  # noqa: E402

KEEP = 3
BUILD_TIMEOUT = 1800


def prune(keep: int = KEEP) -> None:
    """Keep the ``keep`` newest hash directories of build/charmc/."""
    try:
        names = os.listdir(harness.BUILD)
    except OSError:
        return
    dirs: list[tuple[float, str]] = []
    for n in names:
        p = os.path.join(harness.BUILD, n)
        if n == "ref" or n == "dev" or not os.path.isdir(p) or len(n) != 16:
            continue
        dirs.append((os.path.getmtime(p), p))
    dirs.sort(reverse=True)
    for _, p in dirs[keep:]:
        shutil.rmtree(p, ignore_errors=True)


def llvm_link_words() -> list[str]:
    p = subprocess.run([sys.executable, os.path.join(harness.ROOT, "tools", "llvm_config.py"), "--link", "static"],
                       capture_output=True, text=True, timeout=120)
    if p.returncode != 0:
        print(f"charmc-build: no LLVM to link: {p.stderr.strip()}", file=sys.stderr)
        return []
    return p.stdout.split()


def build(opt: str = "-O0", force: bool = False) -> int:
    out = harness.charmi0_built_binary()
    if os.path.isfile(out) and not force:
        os.utime(os.path.dirname(out))
        print(f"charmc-build: up to date: {os.path.relpath(out, harness.ROOT)}")
        return 0
    os.makedirs(os.path.dirname(out), exist_ok=True)
    tmp = out + ".part"
    argv = [sys.executable, "-m", "charmi0", "build", opt, "--no-cache", "-o", tmp]
    # charmc's backend links LLVM through std.llvm (phase 8w, D-473): the
    # words `tools/llvm_config.py --link static` prints (host paths, never
    # written into charmc/charmi.toml).
    argv += llvm_link_words()
    t0 = time.monotonic()
    before = resource.getrusage(resource.RUSAGE_CHILDREN)
    try:
        p = subprocess.run(argv, cwd=os.path.join(harness.ROOT, "charmc"), stdin=subprocess.DEVNULL,
                           capture_output=True, timeout=BUILD_TIMEOUT)
    except subprocess.TimeoutExpired:
        print(f"charmc-build: FAIL: timed out after {BUILD_TIMEOUT} s", file=sys.stderr)
        return 1
    wall = time.monotonic() - t0
    after = resource.getrusage(resource.RUSAGE_CHILDREN)
    cpu = (after.ru_utime - before.ru_utime) + (after.ru_stime - before.ru_stime)
    rss_mb = after.ru_maxrss / 1024.0
    sys.stdout.write(p.stdout.decode("utf-8", "replace"))
    sys.stderr.write(p.stderr.decode("utf-8", "replace"))
    if p.returncode != 0 or not os.path.isfile(tmp):
        print(f"charmc-build: FAIL: charmi0 exited with {p.returncode}", file=sys.stderr)
        return 1
    os.replace(tmp, out)
    print(f"charmc-build: built {os.path.relpath(out, harness.ROOT)} at {opt} in {wall:.1f} s wall, "
          f"{cpu:.1f} s CPU, peak RSS {rss_mb:.0f} MB")
    prune()
    return 0


def build_chain() -> int:
    """HEAD's charmc through the bootstrap chain (D-1374)."""
    t0 = time.monotonic()
    p = subprocess.run(["sh", os.path.join(harness.ROOT, "scripts", "bootstrap_chain.sh")], cwd=harness.ROOT,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=2 * BUILD_TIMEOUT)
    sys.stdout.write(p.stdout)
    sys.stderr.write(p.stderr)
    out = harness.charmc_binary()
    if p.returncode != 0 or not os.path.isfile(out):
        print(f"charmc-build: FAIL: the bootstrap chain exited with {p.returncode}", file=sys.stderr)
        return 1
    print(f"charmc-build: chain: {os.path.relpath(out, harness.ROOT)} ({time.monotonic() - t0:.1f} s)")
    return 0


def main(argv: list[str]) -> int:
    opt = os.environ.get("CHARMC_OPT", "-O0")
    force = False
    charmi0 = False
    for a in argv:
        if a in ("-O0", "-O2", "-Os"):
            opt = a
        elif a == "--force":
            force = True
        elif a == "--charmi0":
            charmi0 = True
        else:
            print("usage: build.py [--charmi0 [-O0|-O2] [--force]]", file=sys.stderr)
            return 2
    if charmi0:
        return build(opt, force)
    return build_chain()


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
