#!/usr/bin/env python3
"""One-command Phase A -> Wasm seed step (`./x seed-step`, D-1953, D-2486).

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
import datetime
import json
import os
import shutil
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
DEFAULT_ROOT = os.path.dirname(os.path.dirname(COORD_DIR))
sys.path.insert(0, os.path.dirname(COORD_DIR))
import deps  # noqa: E402  (tools/deps.py: the seed's pin is third_party/deps.toml `seed`)

SEED_DEP = "seed"
SEED_GZ = os.path.join("bootstrap", "charmc.wasm.gz")  # wasm_seed.py's output; gitignored
SEED_MANIFEST = os.path.join("bootstrap", "charmc.wasm.txt")
COMMITTED = ["bootstrap/charmc.wasm.txt", "third_party/deps.toml"]
KEY_LEN = 12  # characters of the source tree hash that name a seed
RETENTION_DAYS = 90  # an untagged seed release is deleted after this many days (docs/proposals/w23-sprint.md section 3)
CANDIDATE_FILE = "candidate.json"  # in the runner's candidate directory, beside the seed and its manifest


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
        if _run(["git", "push", "-q", "origin", f"{head_sha}:refs/heads/{tag}"], cwd=root).returncode != 0:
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


def read_candidate(state_dir: str) -> dict:
    """The candidate seed the last train left in `state_dir` ({} when none)."""
    try:
        with open(os.path.join(state_dir, CANDIDATE_FILE), encoding="utf-8") as f:
            return json.load(f)
    except (FileNotFoundError, ValueError):
        return {}


def candidate(root: str, sha: str, state_dir: str, do_upload: bool) -> int:
    """Builds the seed of commit `sha` (a green trunk commit) in a detached worktree and leaves it in `state_dir` with
    its manifest and candidate.json.  The release asset is uploaded only with `do_upload`; the next train pins a
    candidate only once it is uploaded.  A seed already built from the same sources is not built again."""
    wt = os.path.join(state_dir, "build")
    shutil.rmtree(wt, ignore_errors=True)
    _run(["git", "worktree", "prune"], cwd=root)
    if _run(["git", "worktree", "add", "-q", "--detach", wt, sha], cwd=root).returncode != 0:
        return 1
    try:
        return _build_candidate(wt, sha, state_dir, do_upload)
    finally:
        _run(["git", "worktree", "remove", "--force", wt], cwd=root)


def _build_candidate(wt: str, sha: str, state_dir: str, do_upload: bool) -> int:
    tree = subprocess.run([sys.executable, "-I", os.path.join(wt, "tools", "wasm_seed.py"), "--tree-hash"],
                          cwd=wt, capture_output=True, text=True).stdout.strip()
    if not tree:
        print("seed-step: cannot compute the source tree hash", file=sys.stderr)
        return 1
    key, have = seed_key(tree), read_candidate(state_dir)
    if have.get("key") == key and (have.get("uploaded") or not do_upload):
        print(f"seed-step: candidate {key} already built")
        return 0
    if build_seed(wt) != 0:
        return 1
    uploaded = do_upload and upload(wt, sha, key)
    if do_upload and not uploaded:
        print("seed-step: uploading the candidate seed failed", file=sys.stderr)
    gz, manifest = os.path.join(wt, SEED_GZ), os.path.join(wt, SEED_MANIFEST)
    shutil.copy(gz, os.path.join(state_dir, "charmc.wasm.gz"))
    shutil.copy(manifest, os.path.join(state_dir, "charmc.wasm.txt"))
    record = {"key": key, "commit": sha, "tree": tree, "sha256": deps.sha256_of(gz), "uploaded": uploaded}
    with open(os.path.join(state_dir, CANDIDATE_FILE), "w", encoding="utf-8") as f:
        json.dump(record, f)
    if uploaded:
        prune_releases(wt, pinned=release_tag(key))
    return 0 if uploaded or not do_upload else 1


def pinned_sha256(root: str) -> str:
    return deps.manifest(os.path.join(root, "third_party", "deps.toml"))[SEED_DEP]["sha256"]


def pin_candidate(root: str, state_dir: str) -> str:
    """Commits the uploaded candidate seed as the pin (deps.toml and the manifest) on the checked-out branch;
    its key, or "" when there is none, it is already the pin, or the candidate was never uploaded."""
    cand = read_candidate(state_dir)
    gz = os.path.join(state_dir, "charmc.wasm.gz")
    if not cand.get("uploaded") or cand["sha256"] == pinned_sha256(root):
        return ""
    if not os.path.isfile(gz) or deps.sha256_of(gz) != cand["sha256"]:
        return ""
    shutil.copy(os.path.join(state_dir, "charmc.wasm.txt"), os.path.join(root, SEED_MANIFEST))
    pin_seed(root, cand["key"], gz)
    subprocess.run(["git", "add", "--", *COMMITTED], cwd=root, check=True)
    msg = f"bootstrap: pin candidate seed {cand['key']} (built by the train from {cand['commit'][:8]})"
    subprocess.run(["git", "commit", "-q", "-m", msg], cwd=root, check=True)
    return cand["key"]


def expired_seeds(releases: list[dict], pinned: str, now: datetime.datetime, days: int = RETENTION_DAYS) -> list[str]:
    """Tags of `seed-*` releases (`tagName`, `createdAt` as `gh release list --json` prints them) older than `days`.
    The pinned one and every release not named by a seed key (a tagged release) are kept forever."""
    old = []
    for r in releases:
        tag = r["tagName"]
        created = datetime.datetime.fromisoformat(r["createdAt"].replace("Z", "+00:00"))
        if tag.startswith("seed-") and tag != pinned and now - created > datetime.timedelta(days=days):
            old.append(tag)
    return old


def prune_releases(root: str, pinned: str) -> None:
    """Deletes the expired seed releases (and their branch) from GitHub.  Failures are not fatal."""
    listing = subprocess.run(["gh", "release", "list", "--limit", "500", "--json", "tagName,createdAt"], cwd=root,
                             capture_output=True, text=True)
    if listing.returncode != 0:
        return
    now = datetime.datetime.now(datetime.timezone.utc)
    for tag in expired_seeds(json.loads(listing.stdout or "[]"), pinned, now):
        _run(["gh", "release", "delete", tag, "--yes", "--cleanup-tag"], cwd=root)
        _run(["git", "push", "-q", "origin", "--delete", tag], cwd=root)


def _run(cmd: list[str], cwd: str) -> subprocess.CompletedProcess[str]:
    return subprocess.run(cmd, cwd=cwd, stdin=subprocess.DEVNULL)


def main(argv: list[str]) -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--root", default="", help="repository root (default: git toplevel)")
    ap.add_argument("-m", "--message", default="", help="custom commit message for the seed refresh commit")
    ap.add_argument("--no-commit", action="store_true", help="leave the manifest and deps.toml uncommitted")
    ap.add_argument("--no-upload", action="store_true", help="do not upload the release asset (the commit's url is dead "
                    "until someone does)")
    ap.add_argument("--candidate", metavar="SHA", default="",
                    help="build the seed of this green trunk commit in a detached worktree (the train runner's step)")
    ap.add_argument("--state-dir", default="", help="with --candidate: where the seed and candidate.json are left")
    ap.add_argument("--upload", action="store_true", help="with --candidate: upload the release asset (off by default)")
    ap.add_argument("--skip-warm", action="store_true", help="skip warming wasm-stage1 after refreshing the seed")
    args = ap.parse_args(argv)

    root = args.root
    if not root:
        p = subprocess.run(["git", "rev-parse", "--show-toplevel"], capture_output=True, text=True)
        root = p.stdout.strip() if p.returncode == 0 and p.stdout.strip() else DEFAULT_ROOT

    if args.candidate:
        return candidate(root, args.candidate, args.state_dir, args.upload)

    dirty = subprocess.run(
        ["git", "status", "--porcelain", "--untracked-files=no"],
        cwd=root, capture_output=True, text=True, check=True,
    ).stdout.strip()
    if dirty:
        print("seed-step: working tree has uncommitted tracked changes; commit Phase A first:", file=sys.stderr)
        print(dirty, file=sys.stderr)
        return 2

    head_sha = subprocess.run(
        ["git", "rev-parse", "HEAD"], cwd=root, capture_output=True, text=True, check=True,
    ).stdout.strip()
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

    subprocess.run(["git", "add", "--", *COMMITTED], cwd=root, check=True)
    if subprocess.run(["git", "diff", "--cached", "--quiet"], cwd=root).returncode == 0:
        print(f"seed-step: the seed manifest and deps.toml already up to date on {short_sha}")
        return 0

    msg = args.message.strip() or f"bootstrap: refresh wasm seed on {short_sha}"
    subprocess.run(["git", "commit", "-m", msg], cwd=root, check=True)
    new_sha = subprocess.run(["git", "rev-parse", "--short", "HEAD"], cwd=root, capture_output=True, text=True, check=True).stdout.strip()
    print(f"seed-step: committed {new_sha} ({msg}); Phase B edits can now use the new language/std constructs")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
