"""Incremental preflight: the fmt and seed checks look only at the files a lane changed.

A wave's merged tree is new every time, so "a compiler proven to be this tree's" meant a `./x dev` rebuild (minutes)
and a whole-tree fmt before every wave (2026-12-07: fmt 236 s, seed 53 s).  Instead:

* fmt: when no changed file is in `charmc/` or `bootstrap/` or a `charmi.toml`, the trunk's compiler (master-ci's
  `charmc-O2/latest`, whose sha is compared with the tree's `charmc/`) formats exactly like this tree's, and the
  unchanged files were formatted on the trunk.  Only the changed `.charmi` files are checked.
* seed: a `charmc/` or `std/` change checks `charmc/src/main.charmi` with the seed's stage 1: the seed only has to build charmc and the non-test std code it imports.  A std file is never checked alone: that includes its `test` blocks, which HEAD's compiler always compiles and a stale seed may reject (2026-12-08: Pool tests, C0005).
* Both skip a file whose content hash passed before: results live in `$XDG_CACHE_HOME/charmi-preflight/`, outside the clones, so every runner clone and workspace shares them.
* master-ci's full fmt stage and the gate's builds still check everything."""

import hashlib
import os

import vcs

FORMATTER_INPUTS = ("charmc/", "bootstrap/")  # a change here can change what the formatter says about every file


def cache_dir() -> str:
    return os.path.join(os.environ.get("XDG_CACHE_HOME") or os.path.expanduser("~/.cache"), "charmi-preflight")


def digest(root: str, rel: str) -> str:
    with open(os.path.join(root, rel), "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def compiler_tree_digest(root: str) -> str:
    """One hash of every file under charmc/ and std/ (what the whole-compiler seed check reads): a retried precheck of
    the same merge skips that minutes-long check."""
    h = hashlib.sha256()
    for top in ("charmc", "std"):
        for here, dirs, names in os.walk(os.path.join(root, top)):
            dirs.sort()
            for name in sorted(names):
                path = os.path.join(here, name)
                h.update(os.path.relpath(path, root).encode() + b"\0")
                with open(path, "rb") as f:
                    h.update(hashlib.sha256(f.read()).digest())
    return h.hexdigest()


class PassedFiles:
    """Content hashes of files that passed check `kind` under `salt` (the compiler's identity): a marker file each."""

    def __init__(self, kind: str, salt: str, root: str):
        key = hashlib.sha256(salt.encode()).hexdigest()[:16]
        self.dir, self.root = os.path.join(cache_dir(), kind, key), root

    def key(self, rel: str) -> str:
        """The file's hash; the whole-compiler entry is keyed by the hash of charmc/ and std/."""
        return compiler_tree_digest(self.root) if rel == SEED_MAIN else digest(self.root, rel)

    def passed(self, rel: str) -> bool:
        return os.path.exists(os.path.join(self.dir, self.key(rel)))

    def record(self, rels: list[str]) -> None:
        os.makedirs(self.dir, exist_ok=True)
        for rel in rels:
            open(os.path.join(self.dir, self.key(rel)), "w").close()

    def unchecked(self, rels: list[str]) -> list[str]:
        return [r for r in rels if not self.passed(r)]


def trunk_compiler(root: str) -> tuple[str, str]:
    """`(charmc, sha)` of master-ci's latest -O2 build when this tree's `charmc/` and `bootstrap/` equal that
    commit's (so it formats like this tree's own compiler would), else `("", "")`."""
    latest = os.path.join(os.path.expanduser("~"), ".cache", "charmi-ci", "charmc-O2", "latest")
    cc = os.path.join(latest, "charmc")
    if not os.access(cc, os.X_OK):
        return "", ""
    sha = os.path.basename(os.path.realpath(latest))
    same = vcs.git(root, "diff", "--quiet", sha, "--", "charmc", "bootstrap")
    return (cc, sha) if same.returncode == 0 else ("", "")


def fmt_incremental(changed: list[str], trees: tuple[str, ...], root: str) -> tuple[str, str, list[str]] | None:
    """`(charmc, salt, files)` to check, or None when the whole-tree check with this tree's compiler is needed."""
    if any(p.startswith(FORMATTER_INPUTS) or os.path.basename(p) == "charmi.toml" for p in changed):
        return None
    cc, sha = trunk_compiler(root)
    if not cc:
        return None
    files = [p for p in changed if p.endswith(".charmi") and p.startswith(tuple(t + "/" for t in trees))
             and os.path.isfile(os.path.join(root, p))]
    return cc, sha, files


SEED_MAIN = "charmc/src/main.charmi"


def seed_entries(changed: list[str], root: str) -> list[str]:
    """What the seed's stage 1 must check: `charmc/src/main.charmi` (the whole compiler, ~1 min) when `charmc/` or
    an existing `std/` source changed.  Never a `std/` file alone: that would compile its test blocks, which only
    HEAD's compiler builds, so a seed older than the syntax in a test would refuse an unrelated edit."""
    def exists(p: str) -> bool:
        return p.endswith(".charmi") and os.path.isfile(os.path.join(root, p))
    std_changed = any(p.startswith("std/") and exists(p) for p in changed)
    return [SEED_MAIN] if std_changed or any(p.startswith("charmc/") for p in changed) else []
