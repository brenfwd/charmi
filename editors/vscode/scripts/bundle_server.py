#!/usr/bin/env python3
"""Builds the extension's bundled language server, dist/server/:

    uv run python editors/vscode/scripts/bundle_server.py

dist/server/charmi.wasm is charmi for wasm32-wasi, built from this tree's compiler/ by build/bin/charmi
(`./x build`; tests/compiler.py or $CHARMI), so the .vsix tracks the commit it is packaged from.  dist/server/std is
this tree's std, and dist/server/version.json names the commit, the module's sha256 and whether the tree was dirty.
stdlib only.
"""

from __future__ import annotations

import argparse
import hashlib
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

OUT = os.path.join(ROOT, "editors", "vscode", "dist", "server")
TARGET = "wasm32-wasi"


def git(*args: str) -> str:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True, text=True, check=True).stdout.strip()


def sha256(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--out", default=OUT, help="output directory (default editors/vscode/dist/server)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    wasm = os.path.join(a.out, "charmi.wasm")
    commit = git("rev-parse", "HEAD")
    dirty = git("status", "--porcelain", "--", "compiler", "std") != ""
    r = subprocess.run([*compiler.command(), "build", "--target", TARGET, "-o", wasm + ".tmp"],
                       cwd=os.path.join(ROOT, "compiler"))
    if r.returncode != 0:
        sys.exit(f"bundle_server: charmi build --target {TARGET} failed")
    os.replace(wasm + ".tmp", wasm)
    std = os.path.join(a.out, "std")
    shutil.rmtree(std, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "std"), std)
    info = {"commit": commit, "dirty": dirty, "sha256": sha256(wasm), "size": os.path.getsize(wasm), "source": "tree"}
    with open(os.path.join(a.out, "version.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
        f.write("\n")
    print(f"bundle_server: {wasm} ({info['size']} bytes, commit {commit[:12]}{', dirty' if dirty else ''})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
