#!/usr/bin/env python3
"""Builds SQLite's `libsqlite3.a` from the pinned amalgamation: the library of Charmi's `std.sqlite3`
(decision std-sqlite), the way tools/awslc_build.py builds aws-lc.

    uv run python tools/sqlite_build.py [--arch x86_64|aarch64|all | --host] [--libc DIR] [--cache DIR]

The compiler never runs this.  The source is the `sqlite` entry of third_party/deps.toml (tools/deps.py:
downloaded once, sha256-checked).  One entry per target and recipe where the LLVM-libc entries are
(``staticlink.cache_root()``; ``--cache`` names another)::

    sqlite-<version>-<target>-<recipe hash>/
        lib/libsqlite3.a  include/sqlite3.h  VERSION  COMPLETE

* ``--arch A`` builds against the LLVM-libc of architecture A (``tools/llvm_libc_build.py``; ``--libc DIR``
  names another), for static links (`charmc ... --static`) and cross targets.
* ``--host`` (the default when no ``--arch`` is given) builds with the system compiler and C library, for
  programs linked dynamically against the host's libc (`charmc run`, `charmc build`).

A program that imports `std.sqlite3` or `std.db.sqlite` links ``-lsqlite3``: charmc adds the entry's ``lib``
directory itself (docs/internals.md "Vendored dependencies").  The C flags are the ones the
ORM example used: no extension loading, no localtime, foreign keys on by default, no shared cache.
"""

from __future__ import annotations

import hashlib
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import deps  # noqa: E402  (the pin lives in third_party/deps.toml)
import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import cbuild as ob  # noqa: E402  (the shared helpers: lock, clang, libc recipe)
import staticlink  # noqa: E402

_PIN = deps.manifest()["sqlite"]
SQLITE_VERSION = _PIN["version"]
HOST = "host"
SHIM = os.path.join(HERE, "sqlite_shim.c")

# The compile options, in order (a recipe input).
C_FLAGS = (
    "-O2",
    "-fPIC",
    "-DSQLITE_THREADSAFE=1",
    "-DSQLITE_OMIT_LOAD_EXTENSION",
    "-DSQLITE_DEFAULT_FOREIGN_KEYS=1",
    "-DSQLITE_OMIT_LOCALTIME",
    "-DSQLITE_DQS=0",
    "-DSQLITE_OMIT_DEPRECATED",
    "-DSQLITE_DEFAULT_MEMSTATUS=0",
    "-DSQLITE_LIKE_DOESNT_MATCH_BLOBS",
    "-DSQLITE_OMIT_SHARED_CACHE",
    "-DHAVE_MREMAP=0",
)


def log(text: str) -> None:
    sys.stderr.write("sqlite_build: " + text + "\n")


def die(text: str) -> None:
    sys.exit("sqlite_build: " + text)


def cache_root(override: str = "") -> str:
    return override or staticlink.cache_root()


def file_hash(path: str) -> str:
    with open(path, "rb") as f:
        return hashlib.sha256(f.read()).hexdigest()


def recipe_hash(target: str, libc_recipe: str, clang_version: str) -> str:
    text = SQLITE_VERSION + "\n" + _PIN["sha256"] + "\n" + target + "\n" + "\n".join(C_FLAGS) + "\n"
    text += file_hash(SHIM) + "\n" + clang_version + "\nlibc " + libc_recipe + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def entry_name(target: str, rhash: str) -> str:
    return "sqlite-" + SQLITE_VERSION + "-" + target + "-" + rhash


def compile_flags(target: str, libc_dir: str, resource_dir: str) -> list[str]:
    if target == HOST:
        return list(C_FLAGS)
    return (["--target=" + ob.TRIPLE[target], "-nostdinc", "-isystem" + os.path.join(resource_dir, "include"),
             "-isystem" + os.path.join(libc_dir, "include")] + list(C_FLAGS))


def recipe_of(target: str, libc_dir: str) -> tuple[str, str, str]:
    """(the clang, the libc recipe, the recipe hash) of ``target``'s entry."""
    clang = ob.find_clang()
    lrecipe = "system" if target == HOST else ob.libc_recipe(libc_dir)
    return clang, lrecipe, recipe_hash(target, lrecipe, ob.clang_version_line(clang))


def entry_path(target: str, cache: str, libc_dir: str) -> str:
    """The entry ``build`` makes or reuses for ``target`` (tools/vendored.py checks it without building)."""
    return os.path.join(cache, entry_name(target, recipe_of(target, libc_dir)[2]))


def build(target: str, cache: str, libc_dir: str) -> str:
    clang, lrecipe, rhash = recipe_of(target, libc_dir)
    entry = os.path.join(cache, entry_name(target, rhash))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(entry):
        return entry
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return entry
        return build_locked(target, libc_dir, clang, lrecipe, rhash, entry)


def deterministic_ar(ar: str, archive: str, obj: str, platform: str) -> tuple[list[str], dict[str, str]]:
    """The command (and extra environment) that archives ``obj`` with zero timestamps and ids: GNU and
    LLVM ar take the ``D`` modifier; macOS's cctools ar has none and reads ``ZERO_AR_DATE`` instead."""
    if platform == "darwin":
        return [ar, "rcs", archive, obj], {"ZERO_AR_DATE": "1"}
    return [ar, "rcsD", archive, obj], {}


def build_locked(target: str, libc_dir: str, clang: str, lrecipe: str, rhash: str, entry: str) -> str:
    src = deps.fetch("sqlite", deps.manifest())
    build_dir = entry + ".build"
    shutil.rmtree(build_dir, ignore_errors=True)
    os.makedirs(build_dir)
    final, entry = entry, cache_entry.stage_dir(entry)
    obj = os.path.join(build_dir, "sqlite3.o")
    flags = compile_flags(target, libc_dir, "" if target == HOST else ob.clang_resource_dir(clang))
    env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
    ob.run([clang, "-c", "-I" + src, "-o", obj] + flags + [SHIM], build_dir, env)
    lib = os.path.join(entry, "lib")
    os.makedirs(lib)
    ar_cmd, ar_env = deterministic_ar(ob.find_tools().ar, os.path.join(lib, "libsqlite3.a"), obj, sys.platform)
    subprocess.run(ar_cmd, env=dict(env, **ar_env), check=True)
    os.makedirs(os.path.join(entry, "include"))
    shutil.copy2(os.path.join(src, "sqlite3.h"), os.path.join(entry, "include", "sqlite3.h"))
    with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
        f.write("SQLite " + SQLITE_VERSION + " (" + target + ", libc " + lrecipe + ", recipe " + rhash + ")\n")
    with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
        f.write("ok\n")
    cache_entry.publish(entry, final)
    shutil.rmtree(build_dir, ignore_errors=True)
    return final


def host_lib_dir() -> str:
    """The `lib` directory of the host entry, built first when it is missing (tests and tools that link
    `-lsqlite3` dynamically against the host's libc call this)."""
    explicit = os.environ.get("CHARMI_SQLITE_LIBDIR", "")
    if explicit:
        return explicit
    return os.path.join(build(HOST, cache_root(), ""), "lib")


def main(argv: list[str]) -> int:
    targets = [HOST]
    cache, libc = "", ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a == "--arch" and i + 1 < len(argv):
            targets = ["x86_64", "aarch64"] if argv[i + 1] == "all" else [argv[i + 1]]
            i += 1
        elif a == "--host":
            targets = [HOST]
        elif a == "--cache" and i + 1 < len(argv):
            cache = argv[i + 1]
            i += 1
        elif a == "--libc" and i + 1 < len(argv):
            libc = argv[i + 1]
            i += 1
        else:
            sys.stderr.write(__doc__ or "")
            return 2
        i += 1
    for t in targets:
        if t != HOST and t not in ob.TRIPLE:
            sys.stderr.write("sqlite_build: unknown architecture " + t + "\n")
            return 2
    if libc != "" and len(targets) != 1:
        sys.stderr.write("sqlite_build: --libc names one architecture's entry; add --arch\n")
        return 2
    for t in targets:
        libc_dir = libc
        if t != HOST:
            if libc_dir == "":
                libc_dir, why = staticlink.find_libc(t, None)
                if libc_dir == "":
                    die("no LLVM-libc for " + t + " (" + why + "); build it with "
                        "`uv run python tools/llvm_libc_build.py --arch " + t + "`")
            why = staticlink.check_dir(libc_dir, t)
            if why != "":
                die("no usable LLVM-libc for " + t + ": " + why)
        sys.stdout.write(build(t, cache_root(cache), libc_dir) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
