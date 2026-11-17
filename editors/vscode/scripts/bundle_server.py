#!/usr/bin/env python3
"""Builds the extension's bundled language server, dist/server/ (decisions D-1960, D-1961):

    uv run python editors/vscode/scripts/bundle_server.py              # charmc.wasm from this tree
    uv run python editors/vscode/scripts/bundle_server.py --from-seed  # unpack the wasm seed (deps cache) instead

dist/server/charmc.wasm is charmc for wasm32-wasi, built exactly as the wasm seed is (tools/wasm_seed.py: the same
entry point, flags and pinned WASI SDK, by this tree's charmc: tests/compiler.py or $CHARMC), so the .vsix tracks the
commit it is packaged from.  dist/server/std is this tree's std, and dist/server/version.json names the commit, the
module's sha256 and whether the tree was dirty.  `--from-seed` takes the checked-in seed (no build, seconds), which is
master's charmc as of the manifest's commit; it warns when charmc/ or std/ changed since.  stdlib only.
"""

from __future__ import annotations

import argparse
import gzip
import json
import os
import shutil
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import wasm_seed  # noqa: E402

OUT = os.path.join(ROOT, "editors", "vscode", "dist", "server")


def changed_since(commit: str) -> bool:
    r = subprocess.run(["git", "diff", "--quiet", commit, "--", "charmc", "std"], cwd=ROOT, capture_output=True)
    return r.returncode != 0


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--from-seed", action="store_true", help="unpack the wasm seed (./x deps fetch seed) instead of building")
    ap.add_argument("--out", default=OUT, help="output directory (default editors/vscode/dist/server)")
    a = ap.parse_args()
    os.makedirs(a.out, exist_ok=True)
    wasm = os.path.join(a.out, "charmc.wasm")
    if a.from_seed:
        commit = wasm_seed.manifest_commit()
        with gzip.open(wasm_seed.fetched_seed(), "rb") as src, open(wasm + ".tmp", "wb") as dst:
            shutil.copyfileobj(src, dst)
        os.replace(wasm + ".tmp", wasm)
        if wasm_seed.sha256(wasm) != wasm_seed.manifest_sha():
            sys.exit("bundle_server: the seed does not match its manifest's sha256")
        dirty = changed_since(commit)
        if dirty:
            print(f"bundle_server: warning: charmc/ or std/ changed since the seed's commit {commit[:12]}; "
                  "the bundled server is older than this tree (build it without --from-seed)", file=sys.stderr)
    else:
        commit = wasm_seed.head_commit()
        dirty = wasm_seed.dirty()
        wasm_seed.build(wasm + ".tmp")
        os.replace(wasm + ".tmp", wasm)
    std = os.path.join(a.out, "std")
    shutil.rmtree(std, ignore_errors=True)
    shutil.copytree(os.path.join(ROOT, "std"), std)
    info = {"commit": commit, "dirty": dirty, "sha256": wasm_seed.sha256(wasm), "size": os.path.getsize(wasm),
            "source": "seed" if a.from_seed else "tree"}
    with open(os.path.join(a.out, "version.json"), "w", encoding="utf-8") as f:
        json.dump(info, f, indent=2)
        f.write("\n")
    print(f"bundle_server: {wasm} ({info['size']} bytes, commit {commit[:12]}{', dirty' if dirty else ''})")
    return 0


if __name__ == "__main__":
    sys.exit(main())
