"""The cache key of HEAD's charmc in the bootstrap chain (decisions D-1374).

    python3 -I scripts/chain_hash.py [LEVEL]

Prints 16 hex digits: sha256 over every source file of charmc/ and std/
(path and contents, uncommitted changes included), the level (default
HEAD_LEVEL) and bootstrap/chain.txt.  scripts/bootstrap_chain.sh stores HEAD's charmc in
build/chain/head/<this>/charmc; tests/charmc/harness.py finds it the same
way.  Standard library only.
"""

from __future__ import annotations

import hashlib
import os
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
EXTS = (".charmi", ".toml", ".txt", ".json")
# The level of the HEAD charmc the chain builds by default, which the tests, the tools and the bootstrap's
# comparison use (D-1872: -O2 runs the corpus, the language server and the self-check several times faster).
HEAD_LEVEL = "O2"


def chain_hash(level: str = HEAD_LEVEL, root: str = ROOT) -> str:
    h = hashlib.sha256()
    paths: list[str] = []
    for top in ("charmc", "std"):
        for d, dirs, files in os.walk(os.path.join(root, top)):
            dirs[:] = [x for x in dirs if x != "__pycache__"]
            for f in files:
                if f.endswith(EXTS):
                    paths.append(os.path.relpath(os.path.join(d, f), root))
    for p in sorted(paths):
        h.update(p.encode() + b"\0")
        with open(os.path.join(root, p), "rb") as fh:
            h.update(hashlib.sha256(fh.read()).digest())
    h.update(level.encode() + b"\0")
    with open(os.path.join(root, "bootstrap", "chain.txt"), "rb") as fh:
        h.update(fh.read())
    return h.hexdigest()[:16]


if __name__ == "__main__":
    print(chain_hash(sys.argv[1] if len(sys.argv) > 1 else HEAD_LEVEL))
