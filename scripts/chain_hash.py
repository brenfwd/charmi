"""The cache key of HEAD's charmc in the bootstrap chain (decisions D-1374, D-2481).

    python3 -I scripts/chain_hash.py [LEVEL|--tree]

Prints 16 hex digits: sha256 over every source file of charmc/ and std/
(path and contents, uncommitted changes included), the level (default
HEAD_LEVEL) and bootstrap/chain.txt + tools/llvm_config.py (`wasm_head_hash`:
the wasm seed's manifest too; `--tree` / `source_tree_hash`: charmc/ and std/
sources alone).  scripts/bootstrap_chain.sh stores HEAD's charmc in
build/chain/head/<this>/charmc; tests/charmc/wasm_build.py stores the wasm
route's HEAD charmc in ~/.cache/charmi-chain/wasm-head/<wasm_head_hash>/charmc.
Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTS = (".charmi", ".toml", ".txt", ".json")
# The level of the HEAD charmc the chain builds by default, which the tests, the tools and the bootstrap's
# comparison use (D-1872: -O2 runs the corpus, the language server and the self-check several times faster).
HEAD_LEVEL = "O2"


def _source_digest(root: str) -> hashlib._Hash:
    h = hashlib.sha256()
    paths: list[str] = []
    for top in ("charmc", "std"):
        top_dir = os.path.join(root, top)
        if not os.path.isdir(top_dir):
            continue
        for d, dirs, files in os.walk(top_dir):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                if f.endswith(EXTS):
                    paths.append(os.path.relpath(os.path.join(d, f), root))
    for p in sorted(paths):
        h.update(p.encode() + b"\0")
        with open(os.path.join(root, p), "rb") as fh:
            h.update(hashlib.sha256(fh.read()).digest())
    return h


def source_tree_hash(root: str = ROOT) -> str:
    """16-hex sha256 over charmc/ and std/ source files alone (rebase-invariant seed tree identity)."""
    return _source_digest(root).hexdigest()[:16]


def source_tree_hash_at_ref(root: str = ROOT, ref: str = "HEAD") -> str:
    """Exact `source_tree_hash` evaluated at git commit ``ref`` without checking it out."""
    h = hashlib.sha256()
    ls = subprocess.run(
        ["git", "ls-tree", "-r", ref, "--", "charmc", "std"],
        cwd=root, capture_output=True, text=True, check=True,
    )
    items: list[tuple[str, str]] = []
    for ln in ls.stdout.splitlines():
        parts = ln.split(None, 3)
        if len(parts) != 4:
            continue
        rel = parts[3]
        if "__pycache__/" in rel or not rel.endswith(EXTS):
            continue
        items.append((rel, parts[2]))
    for rel, blob_oid in sorted(items):
        blob = subprocess.run(["git", "cat-file", "blob", blob_oid], cwd=root, capture_output=True, check=True).stdout
        h.update(rel.encode("utf-8") + b"\0")
        h.update(hashlib.sha256(blob).digest())
    return h.hexdigest()[:16]


def _tree_hash(level: str, root: str, *recipes: str) -> str:
    """sha256 over charmc/ and std/ (paths and contents), the level and the files `recipes` name (relative to root)."""
    h = _source_digest(root)
    h.update(level.encode() + b"\0")
    for recipe in recipes:
        rpath = os.path.join(root, recipe)
        if os.path.isfile(rpath):
            with open(rpath, "rb") as fh:
                h.update(fh.read())
    return h.hexdigest()[:16]


def chain_hash(level: str = HEAD_LEVEL, root: str = ROOT) -> str:
    return _tree_hash(
        level,
        root,
        os.path.join("bootstrap", "chain.txt"),
        os.path.join("tools", "llvm_config.py"),
    )


def wasm_head_hash(level: str = HEAD_LEVEL, root: str = ROOT) -> str:
    """The key of HEAD's charmc on the wasm route (tests/charmc/wasm_build.py, D-1951): the sources and level as
    above, the chain, the seed's manifest, and tools/llvm_config.py (so linker flag updates get a fresh key)."""
    return _tree_hash(
        level,
        root,
        os.path.join("bootstrap", "chain.txt"),
        os.path.join("bootstrap", "charmc.wasm.txt"),
        os.path.join("tools", "llvm_config.py"),
    )


if __name__ == "__main__":
    arg = sys.argv[1] if len(sys.argv) > 1 else HEAD_LEVEL
    if arg == "--tree":
        if len(sys.argv) > 2:
            print(source_tree_hash_at_ref(ROOT, sys.argv[2]))
        else:
            print(source_tree_hash())
    else:
        print(chain_hash(arg))
