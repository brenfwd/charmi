#!/usr/bin/env python3
"""A worktree's own view of the shared vendored cache (``staticlink.cache_root()``), so that its links see only the
`c-sources` entries (tools/cdep_build.py) of its own third_party/deps.toml.

    python3 -I tools/vendored_view.py VIEW_DIR

charmc links the newest complete entry of a library (``find_vendored``), whatever its recipe: a lane that adds a
define (sqlite-fts5's ``SQLITE_ENABLE_FTS5``) builds a newer entry in the shared cache, and every other worktree's
tests then link it (fix-perf-3, 2026-12-06).  The view is a directory of symlinks to the shared entries: every
entry of other kinds (LLVM-libc, aws-lc, libc++, ...), and of each `c-sources` library only the entries whose
recipe hash is this tree's.  Pointing ``CHARMI_LLVM_LIBC_CACHE`` at it and ``CHARMI_VENDORED_SHARED_CACHE`` at the
shared cache (the queue runner does, tools/coord/queue_runner.py ``Steps.sh``) makes every link of the worktree
content-keyed; cdep_build still builds into the shared cache and links the new entry into the view.  A complete
entry another builder made inside the view is moved to the shared cache on the next refresh.

Prints ``NAME=VALUE`` lines: the two variables to set.
"""

from __future__ import annotations

import os
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, HERE)

import cache_entry  # noqa: E402
import cdep_build  # noqa: E402
import staticlink  # noqa: E402

# Names beside the entries that are not entries: locks, builds in progress, staged and replaced entries.
NOT_ENTRY_MARKS = (".lock", ".build", ".stage-", ".old-")


def is_entry_name(name: str) -> bool:
    return not any(mark in name for mark in NOT_ENTRY_MARKS)


def recorded_libc(entry: str) -> str:
    """The libc recipe word an entry's VERSION records (``... (TARGET, libc WORD, recipe HASH)``); "" if none."""
    try:
        with open(os.path.join(entry, "VERSION"), encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return ""
    _, sep, rest = text.partition(", libc ")
    return rest.split(",", 1)[0].strip() if sep else ""


class Recipes:
    """Which `c-sources` entries are this tree's: an entry is ``<lib>-<version>-<target>-<hash>`` and kept only when
    ``hash`` is the recipe hash this tree's deps.toml gives for ``target`` and the libc it records."""

    def __init__(self, libs: list | None = None, clang_version=None) -> None:
        # The longest name first: an entry of `zlib-ng` is not one of `zlib`.
        self.libs = sorted(cdep_build.c_libs() if libs is None else libs, key=lambda lib: -len(lib.name))
        self.clang_version = clang_version or self._clang_version
        self.versions: dict[str, str] = {}

    def _clang_version(self, target: str) -> str:
        if target not in self.versions:
            clang = (os.path.join(cdep_build.wasm32_sdk(), "bin", "clang") if target == cdep_build.WASM32
                     else cdep_build.ob.find_clang())
            self.versions[target] = cdep_build.ob.clang_version_line(clang)
        return self.versions[target]

    def library_of(self, name: str):
        return next((lib for lib in self.libs if name.startswith(lib.name + "-")), None)

    def keep(self, name: str, entry: str) -> bool:
        """Whether the shared entry ``name`` (at ``entry``) belongs in the view."""
        lib = self.library_of(name)
        if lib is None:
            return True  # not a `c-sources` entry: its builder keys it
        parts = name[len(lib.name) + 1:].rsplit("-", 2)
        if len(parts) != 3 or parts[0] != lib.version:
            return False  # another version of the library
        _, target, rhash = parts
        try:
            want = cdep_build.recipe_hash(lib, target, recorded_libc(entry), self.clang_version(target))
        except (SystemExit, OSError):  # no compiler for the target (wasi-sdk not installed): not linkable here
            return False
        return rhash == want


def shared_entries(shared: str, recipes: Recipes) -> dict[str, str]:
    """{name: path} of the complete entries of ``shared`` the view links."""
    try:
        names = sorted(os.listdir(shared))
    except OSError:
        return {}
    out = {}
    for name in names:
        path = os.path.join(shared, name)
        if is_entry_name(name) and cache_entry.is_complete(path) and recipes.keep(name, path):
            out[name] = path
    return out


def adopt_built(view: str, shared: str) -> None:
    """A complete entry some builder made in the view itself moves to the shared cache (it is keyed by its builder,
    so every worktree may use it); one the shared cache has already is dropped."""
    for name in os.listdir(view):
        path = os.path.join(view, name)
        if os.path.islink(path) or not is_entry_name(name) or not cache_entry.is_complete(path):
            continue
        cache_entry.publish(path, os.path.join(shared, name))


def refresh(view: str, shared: str, recipes: Recipes | None = None) -> None:
    """Make ``view`` link exactly the entries of ``shared`` that this tree's links may use."""
    os.makedirs(view, exist_ok=True)
    adopt_built(view, shared)
    want = shared_entries(shared, recipes or Recipes())
    for name in os.listdir(view):
        path = os.path.join(view, name)
        if os.path.islink(path) and os.readlink(path) != want.get(name):
            os.unlink(path)
    for name, target in want.items():
        path = os.path.join(view, name)
        if not os.path.lexists(path):
            os.symlink(target, path)


def main(argv: list[str]) -> int:
    if len(argv) != 1:
        sys.exit("usage: vendored_view.py VIEW_DIR")
    view = os.path.abspath(argv[0])
    shared = cdep_build.cache_root()
    if os.path.abspath(shared) == view:
        sys.exit("vendored_view: the view is the shared cache itself")
    refresh(view, shared)
    print(f"{staticlink.CACHE_ENV}={view}")
    print(f"{cdep_build.SHARED_ENV}={shared}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
