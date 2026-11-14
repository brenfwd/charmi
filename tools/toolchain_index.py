#!/usr/bin/env python3
"""The index from a compiler build hash to the commit it was built from (WK8, D-2754).

    tools/toolchain_index.py record CHARMC [--commit SHA]   append `HASH COMMIT` (HEAD's commit by default)
    tools/toolchain_index.py find HASH                      the commit of a build hash (8 hex digits or more)

`charmi toolchain show` prints a build's hash, `toolchain = "HASH"` pins it, and a pin that differs from the running
compiler is a warning that names only the hash.  The wasm route builds a tree to the same bytes every time (the chain
audit, D-1951), so the hash is a function of the commit: `tests/charmc/wasm_build.py` records each HEAD build it makes
in `toolchains.txt` next to the cached builds (shared by every checkout on the host), and `find` answers from it.  A
hash that is not in the index is built by checking out a commit and running `tests/charmc/wasm_build.py`, which records it.
A line is `HASH` (64 hex digits, the sha256 of the executable, as `compiler_id` computes it), a space, the commit, and
`+dirty` when the tree had uncommitted changes (such a build is not reproducible from the commit alone).
"""

from __future__ import annotations

import argparse
import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
sys.path.insert(0, ROOT)

MIN_PREFIX = 8  # `charmi toolchain show` prints 12 digits; a pin is 8 to 64 (D-2099)


def index_path() -> str:
    from tests import compiler

    return os.path.join(compiler.wasm_head_dir(), "toolchains.txt")


def hash_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def head_commit() -> str:
    """HEAD's commit, `+dirty` when tracked files differ from it."""
    sha = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()
    dirty = subprocess.run(["git", "diff", "--quiet", "HEAD"], cwd=ROOT).returncode != 0
    return sha + ("+dirty" if dirty else "")


def record(charmc: str, commit: str, index: str) -> bool:
    """Appends the build's line unless the index has it already; whether a line was written."""
    line = f"{hash_of(charmc)} {commit}\n"
    old = read(index)
    if line in old:
        return False
    os.makedirs(os.path.dirname(index), exist_ok=True)
    with open(index, "a", encoding="utf-8") as f:
        f.write(line)
    return True


def read(index: str) -> list[str]:
    try:
        with open(index, encoding="utf-8") as f:
            return f.readlines()
    except OSError:
        return []


def find(prefix: str, index: str) -> list[str]:
    """The commits of the builds whose hash starts with `prefix` (newest recorded last), without repeats."""
    out: list[str] = []
    for line in read(index):
        h, _, commit = line.strip().partition(" ")
        if h.startswith(prefix.lower()) and commit and commit not in out:
            out.append(commit)
    return out


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    sub = ap.add_subparsers(dest="cmd", required=True)
    r = sub.add_parser("record")
    r.add_argument("charmc")
    r.add_argument("--commit")
    r.add_argument("--index")
    f = sub.add_parser("find")
    f.add_argument("hash")
    f.add_argument("--index")
    a = ap.parse_args()
    index = a.index or index_path()
    if a.cmd == "record":
        record(a.charmc, a.commit or head_commit(), index)
        return 0
    if len(a.hash) < MIN_PREFIX or any(c not in "0123456789abcdef" for c in a.hash.lower()):
        print(f"error: a build hash is {MIN_PREFIX} to 64 hex digits (`charmi toolchain show`)", file=sys.stderr)
        return 2
    commits = find(a.hash, index)
    if not commits:
        print(f"error: no build with hash {a.hash} is in {index}", file=sys.stderr)
        print("  = help: check out a commit and run `uv run python tests/charmc/wasm_build.py`: it records the build",
              file=sys.stderr)
        return 1
    for c in commits:
        print(c)
    return 0


if __name__ == "__main__":
    sys.exit(main())
