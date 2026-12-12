#!/usr/bin/env python3
"""One-command Phase A -> Wasm seed step (`./x seed-step`).

Automates the bootstrap seed refresh workflow on top of a clean Phase A commit:
1. Verifies the working tree is clean and `charmc/` + `std/` pass the outgoing seed's `$STAGE1 check`.
2. Builds `HEAD`'s compiler via `tests/charmc/wasm_build.py`.
3. Runs `tools/wasm_seed.py --compiler <head-charmc>` (recording both `commit <sha>` and `tree <hash>`), then
   points third_party/deps.toml's `seed` entry at the release asset `seed-<short sha>/charmc.wasm.gz` (url,
   sha256) and installs the new bootstrap/charmc.wasm.gz (not in git) into the deps cache.
4. Warms and verifies the new seed's Stage 1 binary via `sh bootstrap/wasm_bootstrap.sh --stop-after 1`.
5. Uploads the seed as that GitHub release asset (`gh release create`; unless `--no-upload`).
6. Commits `bootstrap/charmc.wasm.txt` and `third_party/deps.toml` on top of Phase A (unless `--no-commit`).
"""

from __future__ import annotations

import argparse
import os
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
sys.path.insert(0, os.path.dirname(COORD_DIR))
import deps  # noqa: E402  (tools/deps.py: the seed's pin is third_party/deps.toml `seed`)
import vcs  # noqa: E402  (tools/vcs.py: git or jj checkouts)

SEED_DEP = "seed"
SEED_GZ = os.path.join("bootstrap", "charmc.wasm.gz")  # wasm_seed.py's output; gitignored
SEED_MANIFEST = os.path.join("bootstrap", "charmc.wasm.txt")
COMMITTED = ["bootstrap/charmc.wasm.txt", "third_party/deps.toml"]
KEY_LEN = 12  # characters of the source tree hash that name a seed


def seed_key(tree: str) -> str:
    """The name of the seed built from charmc/ + std/ sources with this tree hash: the same sources, the same name."""
    return tree[:KEY_LEN]


def release_tag(key: str) -> str:
    return "seed-" + key


def pin_seed(root: str, key: str, gz: str = "") -> dict[str, str]:
    """Points deps.toml's `seed` entry at the release asset of seed `key` (the url keeps the old one's repository)
    and installs the seed `gz` (default: the one just built) into the deps cache; the new entry."""
    path = os.path.join(root, "third_party", "deps.toml")
    old = deps.manifest(path)[SEED_DEP]
    gz = gz or os.path.join(root, SEED_GZ)
    tag = release_tag(key)
    url = old["url"].split("/releases/download/")[0] + f"/releases/download/{tag}/charmc.wasm.gz"
    fields: dict[str, str | None] = {"version": key, "url": url, "sha256": deps.sha256_of(gz), "git": None}
    with open(path, encoding="utf-8") as f:
        text = deps.set_entry(f.read(), SEED_DEP, fields)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)
    new = deps.manifest(path)[SEED_DEP]
    deps.adopt(SEED_DEP, new, gz)
    return new


def upload(root: str, head_sha: str, key: str) -> bool:
    """The built seed as release `seed-<key>`'s asset charmc.wasm.gz (replacing one already there)."""
    tag, gz = release_tag(key), os.path.join(root, SEED_GZ)
    if subprocess.run(["gh", "release", "view", tag], cwd=root, capture_output=True).returncode == 0:
        cmd = ["gh", "release", "upload", tag, gz, "--clobber"]
    else:
        # The release targets the seed commit, so GitHub must have it: push it to the release's branch first.
        if vcs.push(tag, head_sha, root).returncode != 0:
            return False
        cmd = ["gh", "release", "create", tag, gz, "--target", head_sha, "--title", f"wasm seed {key}",
               "--notes", f"charmc for wasm32-wasi built from {head_sha} (bootstrap/charmc.wasm.txt; docs/bootstrap.md)."]
    try:
        return _run(cmd, cwd=root).returncode == 0
    except FileNotFoundError:
        print("seed-step: `gh` is not installed (https://cli.github.com); upload with: " + " ".join(cmd), file=sys.stderr)
        return False


def manifest_tree(root: str) -> str:
    """The `tree` line of bootstrap/charmc.wasm.txt: the source tree hash the seed was built from."""
    with open(os.path.join(root, SEED_MANIFEST), encoding="utf-8") as f:
        for line in f:
            if line.startswith("tree "):
                return line.split()[1]
    return ""


def build_seed(root: str) -> int:
    """HEAD's compiler (tests/charmc/wasm_build.py), then bootstrap/charmc.wasm.{gz,txt} from it; 0 on success."""
    slot = os.path.join(COORD_DIR, "charmc-slot")
    prefix = [slot] if os.access(slot, os.X_OK) else []
    if _run([*prefix, "uv", "run", "python", "tests/charmc/wasm_build.py"], cwd=root).returncode != 0:
        print("seed-step: failed to build the compiler via wasm_build.py", file=sys.stderr)
        return 1
    compiler_bin = subprocess.run(
        [sys.executable, "-I", os.path.join(root, "tests", "compiler.py")],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.strip()
    if _run(["uv", "run", "python", "tools/wasm_seed.py", "--compiler", compiler_bin], cwd=root).returncode != 0:
        print("seed-step: tools/wasm_seed.py failed", file=sys.stderr)
        return 1
    return 0


def _run(cmd: list[str], cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root (default: git toplevel)")
    ap.add_argument("-m", "--message", default="", help="custom commit message for the seed refresh commit")
    ap.add_argument("--no-commit", action="store_true", help="leave the manifest and deps.toml uncommitted")
    ap.add_argument("--no-upload", action="store_true", help="do not upload the release asset (the commit's url is dead "
                    "until someone does)")
    ap.add_argument("--skip-warm", action="store_true", help="skip warming wasm-stage1 after refreshing the seed")
    args = ap.parse_args(argv)

    root = args.root
    if not root:
        try:
            root = vcs.root()
        except vcs.VcsError:
            root = DEFAULT_ROOT

    dirty = "\n".join(vcs.blocking_changes(root))  # jj: none, the seed commit takes only its own files
    if dirty:
        print("seed-step: working tree has uncommitted tracked changes; commit Phase A first:", file=sys.stderr)
        print(dirty, file=sys.stderr)
        return 2

    head_sha = vcs.head(root)
    short_sha = head_sha[:8]

    # 1. Preflight check on Phase A before building seed
    pf = _run([sys.executable, "-I", os.path.join(root, "tools", "preflight.py")], cwd=root)
    if pf.returncode != 0:
        print("seed-step: Phase A preflight failed (fix before refreshing the wasm seed)", file=sys.stderr)
        return 1

    # 2-3. Build HEAD's compiler and refresh bootstrap/charmc.wasm.{gz,txt}
    if build_seed(root) != 0:
        return 1
    key = seed_key(manifest_tree(root))
    slot = os.path.join(COORD_DIR, "charmc-slot")
    seed = pin_seed(root, key)
    print(f"seed-step: third_party/deps.toml seed -> {seed['url']} ({seed['sha256'][:12]})")

    # 4. Warm and verify the new seed's host-wide stage 1 cache
    if not args.skip_warm:
        warm_cmd = [slot, "sh", "bootstrap/wasm_bootstrap.sh", "--stop-after", "1"] if os.access(slot, os.X_OK) else ["sh", "bootstrap/wasm_bootstrap.sh", "--stop-after", "1"]
        if _run(warm_cmd, cwd=root).returncode != 0:
            print("seed-step: new wasm seed failed Stage 1 bootstrap verification", file=sys.stderr)
            return 1

    # 5. Publish the release asset the new deps.toml entry names
    if not args.no_upload and not upload(root, head_sha, key):
        print("seed-step: uploading the seed's release asset failed (re-run, or upload it by hand)", file=sys.stderr)
        return 1

    # 6. Commit on top of Phase A
    if args.no_commit:
        print(f"seed-step: refreshed the seed manifest and deps.toml on {short_sha} (--no-commit)")
        return 0

    if not set(vcs.status(root)) & set(COMMITTED):
        print(f"seed-step: the seed manifest and deps.toml already up to date on {short_sha}")
        return 0

    msg = args.message.strip() or f"bootstrap: refresh wasm seed on {short_sha}"
    new_sha = vcs.commit(msg, COMMITTED, root)[:7]
    print(f"seed-step: committed {new_sha} ({msg}); Phase B edits can now use the new language/std constructs")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
