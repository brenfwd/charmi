#!/usr/bin/env python3
"""Builds the wasm seed, bootstrap/charmc.wasm.gz, and its manifest
bootstrap/charmc.wasm.txt (docs/bootstrap.md "The wasm seed"; decisions D-1949).

    uv run python tools/wasm_seed.py           # build from this tree; write both files
    uv run python tools/wasm_seed.py --check   # build; compare with the manifest's sha256
    uv run python tools/wasm_seed.py --twice   # build twice; the two must be identical

The seed is charmc/src/main_wasm.charmi built for wasm32-wasi by HEAD's charmc
(tests/compiler.py, or $CHARMC) with FLAGS below, linked by the pinned WASI SDK
(tools/wasi_sdk.py).  It has no LLVM: the LLVM calls left in the program
(backend, debug info) become traps at the link (`--unresolved-symbols=ignore-all`),
and the seed's one job, `--emit-llvm-raw=PATH --stop-after=irbuild`, reaches none
of them.  The build is deterministic: the same tree, the same chain charmc and the
same SDK give the same bytes, so `git checkout COMMIT && tools/wasm_seed.py --check`
reproduces the checked-in seed bit for bit.  The manifest names the uncompressed
module's sha256 (gzip's own bytes may differ between gzip versions).  stdlib only.
"""

from __future__ import annotations

import argparse
import gzip
import hashlib
import os
import subprocess
import sys
import tempfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
SEED = os.path.join(ROOT, "bootstrap", "charmc.wasm.gz")
MANIFEST = os.path.join(ROOT, "bootstrap", "charmc.wasm.txt")
# 640 MiB of stack: the measured P007 bound is 584 MiB on 8e1586f2 (it was about 524 MiB earlier)
# plus headroom; a separate lane is cutting the stack use.  The rest of the 4 GiB address space
# (the runner's max-memory-size) is heap: compiling charmc takes about 2.4 GiB, so 3.4 GiB is enough.
FLAGS = ["build", "src/main_wasm.charmi", "--target", "wasm32-wasi", "-O2", "--main-stack", "640M",
         "--stdlib", "../std", "--link-arg=-Wl,--unresolved-symbols=ignore-all"]
SDK_VERSION = "34.0"


def compiler(override: str = "") -> str:
    if override:
        return override
    sys.path.insert(0, os.path.join(ROOT, "tests"))
    import compiler as c  # noqa: E402
    return c.charmc_binary()


def source_tree_hash() -> str:
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import chain_hash  # noqa: E402
    return chain_hash.source_tree_hash(ROOT)


def build(out: str, cc: str = "") -> None:
    # CHARMI_NO_CACHE: the seed never depends on what charmc's build cache holds.
    env = {"PATH": os.environ.get("PATH", ""), "HOME": os.environ.get("HOME", ""), "TMPDIR": tempfile.gettempdir(),
           "LC_ALL": "C", "TZ": "UTC", "CHARMI_NO_CACHE": "1"}
    for k in ("CHARMI_WASI_SDK", "XDG_CACHE_HOME"):
        if k in os.environ:
            env[k] = os.environ[k]
    r = subprocess.run([compiler(cc)] + FLAGS + ["-o", out], cwd=os.path.join(ROOT, "charmc"), env=env)
    if r.returncode != 0 or not os.path.isfile(out):
        sys.exit(f"wasm_seed: the build failed (exit {r.returncode})")


def sha256(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for b in iter(lambda: f.read(1 << 20), b""):
            h.update(b)
    return h.hexdigest()


def head_commit() -> str:
    r = subprocess.run(["git", "rev-parse", "HEAD"], cwd=ROOT, capture_output=True, text=True, check=True)
    return r.stdout.strip()


def dirty() -> bool:
    r = subprocess.run(["git", "status", "--porcelain", "--", "charmc", "std"], cwd=ROOT, capture_output=True,
                       text=True, check=True)
    return r.stdout.strip() != ""


def manifest_sha() -> str:
    with open(MANIFEST, encoding="utf-8") as f:
        for line in f:
            if line.startswith("sha256 "):
                return line.split()[1]
    sys.exit(f"wasm_seed: {MANIFEST} has no `sha256` line")


def manifest_commit() -> str:
    with open(MANIFEST, encoding="utf-8") as f:
        for line in f:
            if line.startswith("commit "):
                return line.split()[1]
    return ""


def git_ok(*args: str) -> bool:
    return subprocess.run(["git", *args], cwd=ROOT, capture_output=True).returncode == 0


def outgoing_needs_link(old: str) -> str:
    """The chain's last tag when the outgoing seed's commit `old` comes after it, else "".

    The audit chain (scripts/bootstrap_chain.sh) ends with the current seed's commit (D-1953); once the seed moves on,
    the outgoing commit must stay in the chain as a tag, or the last tag may not build the new seed's commit."""
    with open(os.path.join(ROOT, "bootstrap", "chain.txt"), encoding="utf-8") as f:
        refs = [x.split()[0] for x in f if x.strip() and not x.lstrip().startswith("#")]
    if not old or not refs or not git_ok("cat-file", "-e", old + "^{commit}"):
        return ""
    last = subprocess.run(["git", "rev-parse", "-q", "--verify", refs[-1] + "^{commit}"], cwd=ROOT,
                          capture_output=True, text=True).stdout.strip()
    if last and last != old and git_ok("merge-base", "--is-ancestor", last, old):
        return refs[-1]
    return ""


def manifest_tree() -> str:
    with open(MANIFEST, encoding="utf-8") as f:
        for line in f:
            if line.startswith("tree "):
                return line.split()[1]
    return ""


def restamp(commit_ref: str = "HEAD", root: str = ROOT, manifest_path: str = "") -> int:
    """Re-stamp `commit <sha>` (and `tree <hash>` if missing) in bootstrap/charmc.wasm.txt after a rebase when
    the charmc/ + std/ source tree matches the seed's tree hash (D-2486)."""
    r_dirty = subprocess.run(["git", "status", "--porcelain", "--", "charmc", "std"], cwd=root,
                             capture_output=True, text=True, check=True)
    if r_dirty.stdout.strip() != "":
        print("wasm_seed --restamp: charmc/ or std/ has uncommitted changes", file=sys.stderr)
        return 1
    r = subprocess.run(["git", "rev-parse", commit_ref], cwd=root, capture_output=True, text=True)
    if r.returncode != 0:
        print(f"wasm_seed --restamp: invalid ref {commit_ref}", file=sys.stderr)
        return 1
    new_commit = r.stdout.strip()
    sys.path.insert(0, os.path.join(ROOT, "scripts"))
    import chain_hash  # noqa: E402
    cur_tree = chain_hash.source_tree_hash_at_ref(root, new_commit)

    mpath = manifest_path or os.path.join(root, "bootstrap", "charmc.wasm.txt")
    old_tree = ""
    with open(mpath, encoding="utf-8") as f:
        lines = f.readlines()
    for ln in lines:
        if ln.startswith("tree "):
            old_tree = ln.split()[1]
            break
    if old_tree and old_tree != cur_tree:
        print(f"wasm_seed --restamp: charmc/ + std/ tree {cur_tree} differs from seed manifest tree {old_tree}; "
              "rebuild seed with `./x seed-step`", file=sys.stderr)
        return 1
    out_lines: list[str] = []
    saw_tree = False
    for ln in lines:
        if ln.startswith("commit "):
            out_lines.append(f"commit {new_commit}\n")
            if not old_tree:
                out_lines.append(f"tree {cur_tree}\n")
                saw_tree = True
        elif ln.startswith("tree "):
            out_lines.append(f"tree {cur_tree}\n")
            saw_tree = True
        else:
            out_lines.append(ln)
    if not saw_tree and old_tree:
        out_lines.append(f"tree {cur_tree}\n")
    with open(mpath, "w", encoding="utf-8") as f:
        f.writelines(out_lines)
    print(f"wasm_seed: restamped {os.path.relpath(mpath, root)} -> commit {new_commit[:12]} (tree {cur_tree})")
    return 0


def main(argv: list[str] | None = None) -> int:
    ap = argparse.ArgumentParser(description=__doc__.split("\n")[0])
    ap.add_argument("--check", action="store_true", help="compare a fresh build with the manifest")
    ap.add_argument("--twice", action="store_true", help="build twice and compare (determinism)")
    ap.add_argument("--compiler", default="", help="explicit charmc binary to compile the wasm seed with")
    ap.add_argument("--restamp", nargs="?", const="HEAD", default="",
                    help="re-stamp `commit <sha>` in charmc.wasm.txt when charmc/ + std/ tree hash matches")
    a = ap.parse_args(argv)
    if a.restamp:
        return restamp(a.restamp)
    with tempfile.TemporaryDirectory(prefix="charmi-wasm-seed-") as tmp:
        wasm = os.path.join(tmp, "charmc.wasm")
        build(wasm, a.compiler)
        got = sha256(wasm)
        if a.twice:
            again = os.path.join(tmp, "again.wasm")
            build(again, a.compiler)
            if sha256(again) != got:
                print("wasm_seed: two builds differ", file=sys.stderr)
                return 1
            print(f"wasm_seed: two builds are identical ({got})")
        if a.check:
            want = manifest_sha()
            if got != want:
                print(f"wasm_seed: the build's sha256 is {got}, {os.path.relpath(MANIFEST, ROOT)} says {want}",
                      file=sys.stderr)
                return 1
            print(f"wasm_seed: reproduced bit for bit ({got})")
            return 0
        if a.twice:
            return 0
        if dirty():
            # bootstrap/wasm_bootstrap.sh compiles the manifest's commit: the seed must be that commit's.
            print("wasm_seed: charmc/ or std/ has uncommitted changes: commit them first", file=sys.stderr)
            return 1
        commit = head_commit()
        tree = source_tree_hash()
        old = manifest_commit()
        last = outgoing_needs_link(old) if old != commit else ""
        with open(wasm, "rb") as f:
            data = f.read()
        # mtime 0 and no file name: the same module gives the same .gz with the same gzip.
        with open(SEED, "wb") as f:
            with gzip.GzipFile(filename="", mode="wb", fileobj=f, compresslevel=9, mtime=0) as z:
                z.write(data)
        with open(MANIFEST, "w", encoding="utf-8") as f:
            f.write("# bootstrap/charmc.wasm.gz: charmc for wasm32-wasi, the wasm seed (docs/bootstrap.md\n"
                    "# \"The wasm seed\", decisions D-1949, D-2486).  Built by `uv run python tools/wasm_seed.py` from\n"
                    "# `commit` (`tree` = charmc/ + std/ source hash) with that commit's charmc and wasi-sdk "
                    + SDK_VERSION + "; reproduce it with\n"
                    "# `git checkout COMMIT && uv run python tools/wasm_seed.py --check`.\n"
                    f"commit {commit}\n"
                    f"tree {tree}\n"
                    f"sha256 {got}\n"
                    f"size {len(data)}\n"
                    f"gzip-size {os.path.getsize(SEED)}\n"
                    f"flags {' '.join(FLAGS)}\n")
        print(f"wasm_seed: wrote {os.path.relpath(SEED, ROOT)} ({os.path.getsize(SEED)} bytes; "
              f"{len(data)} uncompressed) and {os.path.relpath(MANIFEST, ROOT)} (tree {tree})")
        if last:
            print(f"wasm_seed: the outgoing seed's commit {old[:12]} comes after the chain's last link {last}: "
                  "tag it as the next charmc-seed-N, push the tag and append it to bootstrap/chain.txt in the same "
                  "commit as the seed (docs/bootstrap.md \"Refreshing the seed\")", file=sys.stderr)
    return 0


if __name__ == "__main__":
    sys.exit(main())
