"""./x cache gc: trims the build caches under ~/.cache/charmi (and ~/.cache/charmc, the old compiler's) by age and
size, and never the toolchain store.

    ./x cache gc [--dry-run] [--older-than HOURS] [--max-size GB] [--toolchain]

An entry is one file or directory of a cache kind: `<cache>/<kind>/<entry>`, or `<cache>/<kind>/<2 hex>/<entry>`
in a sharded kind.  Its last use is the newest access or change of anything in it.  Entries unused for
`--older-than` hours (default a week) are removed; then, with `--max-size`, the least recently used others until
the caches hold at most that many GB.  An entry used in the last hour is always kept: a running build may read it.

Never touched: a directory that holds `.toolchain` (tools/cache_entry.py marks every store its builders publish
into: static LLVM, LLVM-libc, libc++, aws-lc, the deps.toml trees), the vendored store and the deps.toml store
themselves (tools/staticlink.py and tools/deps.py `cache_root`, marked by this command too), and the kinds in `KEEP`.

`--toolchain` also prunes the vendored store, keeping every entry a live checkout names.  A live checkout is a
directory beside this one (`~/source/*`) or a git worktree of one, with tools/vendored.py; each is asked for its
entries (`tools/vendored.py --check --targets all`, plain and with `CHARMI_LLVM_LTO=1`), so the LLVM entries of an
older recipe stay while some checkout still uses it.  When one checkout cannot answer, nothing there is removed.
"""

from __future__ import annotations

import argparse
import glob
import hashlib
import os
import re
import shutil
import stat
import subprocess
import sys
import time
from concurrent.futures import ThreadPoolExecutor

from xcli.common import ROOT, dispatch

HOUR = 3600
GB = 1 << 30
DEFAULT_OLDER_THAN_HOURS = 24 * 7
IN_USE_HOURS = 1  # an entry used this recently may be open in a running build
# Kinds that are not build products: package checkouts, the debugger scripts, the toolchain stores' own names.
KEEP = frozenset({"deps", "pkg", "debugger", "fetch", "llvm-libc", "wasi-sdk"})
SHARD = re.compile(r"^[0-9a-f]{2}$")
CHECKOUT_JOBS = 8
# A line of `tools/vendored.py --check`: an entry that is there, or the one that would be built.
NAMED_ENTRY = re.compile(r" present (\S+)$| MISSING: not built \((\S+)\)$")
VENDORED_CHECK = ("--check", "--targets", "all")
LTO_VARIANTS = ("0", "1")  # CHARMI_LLVM_LTO: the dev entries and the release's full-LTO ones
# The files of a checkout that decide its vendored entries' names: checkouts that agree on them are asked once.
RECIPE_INPUTS = ("tools/*.py", "third_party/deps.toml", "third_party/patches/**/*")


class Entry:
    def __init__(self, path: str, size: int, used: float):
        self.path, self.size, self.used = path, size, used


def cache_home() -> str:
    return os.environ.get("XDG_CACHE_HOME", "").strip() or os.path.join(os.path.expanduser("~"), ".cache")


def cache_roots() -> list[str]:
    """The build cache directories, each once (~/.cache/charmc is a link to the old compiler's on some hosts)."""
    roots: list[str] = []
    for name in ("charmi", "charmc"):
        path = os.path.realpath(os.path.join(cache_home(), name))
        if os.path.isdir(path) and path not in roots:
            roots.append(path)
    return roots


def toolchain_stores() -> list[str]:
    """The stores of the vendored builds and of the deps.toml trees, whether or not marked yet."""
    import deps
    import staticlink

    return [os.path.realpath(staticlink.cache_root()), os.path.realpath(deps.cache_root())]


def is_protected(path: str, stores: list[str]) -> bool:
    import cache_entry

    return os.path.realpath(path) in stores or os.path.isfile(os.path.join(path, cache_entry.TOOLCHAIN_MARKER))


def tree_size(path: str, st: os.stat_result) -> tuple[int, float]:
    """(bytes on disk, last use) of the file or directory tree `path` whose own lstat is `st`; links not followed."""
    size, used = st.st_blocks * 512, max(st.st_mtime, st.st_atime)
    if stat.S_ISDIR(st.st_mode):
        for item in scan(path):
            try:
                size_in, used_in = tree_size(item.path, item.stat(follow_symlinks=False))
            except OSError:  # removed meanwhile
                continue
            size, used = size + size_in, max(used, used_in)
    return size, used


def measure(path: str) -> tuple[int, float]:
    return tree_size(path, os.lstat(path))


def scan(folder: str) -> list[os.DirEntry]:
    try:
        with os.scandir(folder) as it:
            return sorted(it, key=lambda item: item.name)
    except OSError:
        return []


def children(folder: str) -> list[str]:
    return [item.path for item in scan(folder)]


def entries(roots: list[str], stores: list[str]) -> list[Entry]:
    """Every entry of every kind of `roots` that may be removed (one lstat per file: a cache holds millions)."""
    found: list[Entry] = []
    for root in roots:
        for kind in scan(root):
            if not kind.is_dir(follow_symlinks=False) or kind.name in KEEP or is_protected(kind.path, stores):
                continue
            for child in scan(kind.path):
                sharded = SHARD.match(child.name) and child.is_dir(follow_symlinks=False)
                for item in scan(child.path) if sharded else [child]:
                    if item.is_dir(follow_symlinks=False) and is_protected(item.path, stores):
                        continue
                    try:
                        found.append(Entry(item.path, *tree_size(item.path, item.stat(follow_symlinks=False))))
                    except OSError:
                        continue
    return found


def plan(found: list[Entry], now: float, older_than_hours: float, max_size_gb: float | None) -> list[Entry]:
    """The entries to remove: those unused for `older_than_hours`, then the least recently used others until the
    rest is at most `max_size_gb`; never one used in the last `IN_USE_HOURS`."""
    removable = sorted((e for e in found if now - e.used >= IN_USE_HOURS * HOUR), key=lambda e: e.used)
    chosen = [e for e in removable if now - e.used >= older_than_hours * HOUR]
    if max_size_gb is not None:
        left = sum(e.size for e in found) - sum(e.size for e in chosen)
        for e in removable[len(chosen):]:  # sorted by last use, so the old ones are the prefix
            if left <= max_size_gb * GB:
                break
            chosen.append(e)
            left -= e.size
    return chosen


def remove(path: str) -> None:
    if os.path.isdir(path) and not os.path.islink(path):
        shutil.rmtree(path, ignore_errors=True)
    elif os.path.lexists(path):
        os.unlink(path)


def live_checkouts(beside: str = ROOT) -> list[str]:
    """This checkout, the checkouts beside it and the git worktrees of those, each with tools/vendored.py."""
    found: list[str] = []

    def add(path: str) -> None:
        path = os.path.realpath(path)
        if path not in found and os.path.isfile(os.path.join(path, "tools", "vendored.py")):
            found.append(path)

    add(beside)
    for sibling in sorted(glob.glob(os.path.join(os.path.dirname(os.path.realpath(beside)), "*"))):
        add(sibling)
        if os.path.isdir(os.path.join(sibling, ".git")):
            listing = subprocess.run(["git", "-C", sibling, "worktree", "list", "--porcelain"], capture_output=True,
                                     text=True, check=False).stdout
            for line in listing.splitlines():
                if line.startswith("worktree "):
                    add(line[len("worktree "):])
    return found


def recipe_key(checkout: str) -> str:
    """The hash of the files that decide `checkout`'s entry names."""
    digest = hashlib.sha256()
    for pattern in RECIPE_INPUTS:
        for path in sorted(glob.glob(os.path.join(checkout, pattern), recursive=True)):
            if os.path.isfile(path):
                digest.update(os.path.relpath(path, checkout).encode() + b"\0")
                with open(path, "rb") as f:
                    digest.update(hashlib.sha256(f.read()).digest())
    return digest.hexdigest()


def named_entries(checkout: str) -> set[str] | None:
    """The vendored entries `checkout` uses or would build (real paths), or None when it cannot say."""
    named: set[str] = set()
    for lto in LTO_VARIANTS:
        job = subprocess.run([sys.executable, os.path.join(checkout, "tools", "vendored.py"), *VENDORED_CHECK],
                             cwd=checkout, env={**os.environ, "CHARMI_LLVM_LTO": lto}, capture_output=True, text=True,
                             check=False)
        paths = [m.group(1) or m.group(2) for m in map(NAMED_ENTRY.search, job.stdout.splitlines()) if m]
        if job.returncode not in (0, 1) or not paths:  # 1: some entry is missing, which is an answer
            return None
        named.update(os.path.realpath(p) for p in paths)
    return named


def entries_in_use(checkouts: list[str]) -> tuple[set[str], list[str]]:
    """(the entries any of `checkouts` names, the checkouts that could not say)."""
    by_recipe: dict[str, str] = {}
    for checkout in checkouts:
        by_recipe.setdefault(recipe_key(checkout), checkout)
    with ThreadPoolExecutor(CHECKOUT_JOBS) as pool:
        answers = dict(zip(by_recipe.values(), pool.map(named_entries, by_recipe.values())))
    named: set[str] = set()
    for answer in answers.values():
        named |= answer or set()
    return named, [c for c, answer in answers.items() if answer is None]


def unused_toolchain_entries(store: str, named: set[str]) -> list[str]:
    """The complete entries of the vendored store that no checkout names (their `.lock` files go with them)."""
    import cache_entry

    return [path for path in children(store)
            if os.path.isdir(path) and cache_entry.is_complete(path) and os.path.realpath(path) not in named]


def gb(size: int) -> str:
    return f"{size / GB:.1f} GB"


def prune_toolchain(dry_run: bool) -> int:
    import staticlink

    store = os.path.realpath(staticlink.cache_root())
    checkouts = live_checkouts()
    named, silent = entries_in_use(checkouts)
    if silent:
        print(f"cache gc --toolchain: kept every entry of {store}: no answer from " + ", ".join(silent))
        return 1
    unused = unused_toolchain_entries(store, named)
    size = sum(measure(p)[0] for p in unused)
    verb = "would remove" if dry_run else "removed"
    print(f"cache gc --toolchain: {len(checkouts)} checkouts name {len(named)} entries; {verb} {len(unused)} unnamed ({gb(size)})")
    for path in unused:
        print(f"  {os.path.basename(path)}")
        if not dry_run:
            remove(path)
            remove(path + ".lock")
    return 0


def kind_of(path: str) -> str:
    """`charmi/obj` for an entry of ~/.cache/charmi/obj (sharded or not)."""
    for root in cache_roots():
        if path.startswith(root + os.sep):
            parts = os.path.relpath(path, root).split(os.sep)
            return os.path.basename(root) + "/" + parts[0]
    return os.path.dirname(path)


def cmd_gc(args: argparse.Namespace) -> int:
    import cache_entry

    stores = toolchain_stores()
    if not args.dry_run:
        for store in stores:
            if os.path.isdir(store):
                cache_entry.mark_toolchain_store(store)
    found = entries(cache_roots(), stores)
    chosen = plan(found, time.time(), args.older_than, args.max_size)
    by_kind: dict[str, list[Entry]] = {}
    for e in chosen:
        by_kind.setdefault(kind_of(e.path), []).append(e)
    verb = "would remove" if args.dry_run else "removed"
    for kind, removed in sorted(by_kind.items()):
        print(f"  {kind}: {len(removed)} entries, {gb(sum(e.size for e in removed))}")
        if not args.dry_run:
            for e in removed:
                remove(e.path)
    total, freed = sum(e.size for e in found), sum(e.size for e in chosen)
    print(f"cache gc: {len(found)} entries, {gb(total)}; {verb} {len(chosen)} ({gb(freed)}); toolchain stores kept: "
          + ", ".join(stores))
    return prune_toolchain(args.dry_run) if args.toolchain else 0


def add_cache(sub) -> None:
    p = sub.add_parser("cache", help="trim the build caches")
    p.add_argument("action", choices=["gc"])
    p.add_argument("--dry-run", action="store_true", help="say what would go, remove nothing")
    p.add_argument("--older-than", type=float, default=DEFAULT_OLDER_THAN_HOURS, metavar="HOURS",
                   help=f"remove entries unused this long (default {DEFAULT_OLDER_THAN_HOURS})")
    p.add_argument("--max-size", type=float, default=None, metavar="GB",
                   help="then remove the least recently used until the caches hold at most this much")
    p.add_argument("--toolchain", action="store_true",
                   help="also remove vendored toolchain entries that no live checkout names")
    p.set_defaults(run=cmd_gc)


ADDERS = {"cache": add_cache}


def main(cmd: str, argv: list[str]) -> int:
    return dispatch(cmd, argv, ADDERS)
