"""Which landing path a lane takes (`./x queue add`): `gated` when its diff against the trunk can change what charmc
compiles or how it is built, else `fast`.

Gated paths: charmc/, bootstrap/, tests/charmc/, ci.sh, third_party/deps.toml, and the std modules charmc imports
(directly or through other std modules; a std file that is not a module counts when a module of charmc's sits in
its directory).  That std set is computed from charmc's own imports at the trunk, never hand-listed, and cached in
the queue directory under the tree ids of charmc/src and std at that commit.  Standard library only.
"""

from __future__ import annotations

import json
import os
import subprocess
import sys

COORD_DIR = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(COORD_DIR))  # tools/, for `import affected`
import affected  # noqa: E402

FAST = "fast"
GATED = "gated"
GATED_DIRS = ("charmc/", "bootstrap/", "tests/charmc/")
GATED_FILES = ("ci.sh", "third_party/deps.toml")
CHARMC_SOURCES = "charmc/src"
CACHE_FILE = "charmc-std.json"


def git(root: str, *argv: str, stdin: str | None = None) -> str:
    return subprocess.run(["git", *argv], cwd=root, input=stdin, capture_output=True, text=True,
                          check=False).stdout


def files_at(root: str, rev: str, paths: list[str]) -> dict[str, str]:
    """`path -> text` of `paths` at `rev`, read with one `git cat-file --batch`."""
    if not paths:
        return {}
    done = subprocess.run(["git", "cat-file", "--batch"], cwd=root, capture_output=True, check=False,
                          input="".join(f"{rev}:{p}\n" for p in paths).encode())
    out, texts, at = done.stdout, {}, 0
    for path in paths:
        end = out.index(b"\n", at)
        header = out[at:end].split()
        at = end + 1
        if len(header) < 3 or header[1] == b"missing":
            continue
        size = int(header[2])
        texts[path] = out[at:at + size].decode("utf-8", "replace")
        at += size + 1
    return texts


def charmc_std_modules(root: str, rev: str) -> set[str]:
    """The std module files (`std/a/b.charmi`) charmc/src imports at `rev`, through other std modules too."""
    std_files = [p for p in git(root, "ls-tree", "-r", "--name-only", rev, "--", "std").split() if p.endswith(".charmi")]
    modules = {"std." + p[len("std/"):-len(".charmi")].replace("/", "."): p for p in std_files}
    charmc = [p for p in git(root, "ls-tree", "-r", "--name-only", rev, "--", CHARMC_SOURCES).split()
              if p.endswith(".charmi")]
    texts = files_at(root, rev, charmc + std_files)
    frontier = set()
    for path in charmc:
        frontier |= affected.imported_std_modules(texts.get(path, ""), modules)
    seen: set[str] = set()
    while frontier:
        name = frontier.pop()
        if name not in seen:
            seen.add(name)
            frontier |= affected.imported_std_modules(texts.get(modules[name], ""), modules) - seen
    return {modules[name] for name in seen}


def cached_charmc_std(root: str, rev: str, cache_dir: str) -> set[str]:
    """charmc_std_modules at `rev`, cached in cache_dir/CACHE_FILE under the tree ids of charmc/src and std."""
    key = git(root, "rev-parse", f"{rev}:{CHARMC_SOURCES}", f"{rev}:std").split()
    key_text = " ".join(key)
    path = os.path.join(cache_dir, CACHE_FILE)
    try:
        with open(path, encoding="utf-8") as f:
            cached = json.load(f)
        if cached.get("key") == key_text:
            return set(cached["modules"])
    except (OSError, ValueError, KeyError, TypeError):
        pass
    found = charmc_std_modules(root, rev)
    os.makedirs(cache_dir, exist_ok=True)
    with open(path + ".tmp", "w", encoding="utf-8") as f:
        json.dump({"key": key_text, "modules": sorted(found)}, f, indent=1)
    os.replace(path + ".tmp", path)
    return found


def gated_paths(paths: list[str], charmc_std: set[str]) -> list[str]:
    """The paths among `paths` that put a lane on the gated path."""
    std_dirs = {os.path.dirname(p) for p in charmc_std}
    return [p for p in paths
            if p.startswith(GATED_DIRS) or p in GATED_FILES or p in charmc_std
            or (p.startswith("std/") and not p.endswith(".charmi") and os.path.dirname(p) in std_dirs)]


def classify(root: str, trunk: str, tip: str, cache_dir: str) -> tuple[str, list[str]]:
    """(FAST or GATED, the paths that make it gated) for the lane at `tip` against `trunk` (`trunk...tip`)."""
    changed = git(root, "diff", "--name-only", f"{trunk}...{tip}").split()
    why = gated_paths(changed, cached_charmc_std(root, trunk, cache_dir))
    return (GATED if why else FAST), why
