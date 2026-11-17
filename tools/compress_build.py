#!/usr/bin/env python3
"""Builds zlib's `libz.a` and zstd's `libzstd.a` against LLVM-libc: the compression libraries LLVM's static
libraries refer to (`llvm::compression`), so that charmc's own Linux link is static (dlopen plan, slice 2).

    uv run python tools/compress_build.py [--arch x86_64|aarch64|all] [--libc DIR] [--cache DIR]

The compiler never runs this.  The sources are the `zlib` and `zstd` entries of third_party/deps.toml
(tools/deps.py: downloaded once, sha256-checked).  One entry per architecture and recipe where the LLVM-libc
entries are (``staticlink.cache_root()``; ``--cache`` names another)::

    compress-<arch>-<recipe hash>/
        lib/libz.a  lib/libzstd.a  VERSION  COMPLETE

tools/llvm_config.py names the entry's archives in charmc's static link words.
"""

from __future__ import annotations

import glob
import hashlib
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import deps  # noqa: E402  (the pins live in third_party/deps.toml)
import cache_entry  # noqa: E402  (atomic entries: stage, lock, rename)
import cbuild as ob  # noqa: E402  (the shared helpers: clang, libc recipe)
import staticlink  # noqa: E402

# The compile options of both libraries, in order (a recipe input).  zstd: no assembly decoder (its .S files
# need a GNU assembler dialect per arch), single-threaded (LLVM never asks for workers), no legacy formats.
C_FLAGS = ("-O2", "-fPIC", "-DZSTD_DISABLE_ASM", "-DZSTD_LEGACY_SUPPORT=0", "-DHAVE_UNISTD_H")
# The zstd source directories of a compressor and decompressor (no dictionary builder).
ZSTD_DIRS = ("common", "compress", "decompress")
LIBS = ("zlib", "zstd")


def die(text: str) -> None:
    sys.exit("compress_build: " + text)


def cache_root(override: str = "") -> str:
    return override or staticlink.cache_root()


def recipe_hash(arch: str, libc_recipe: str, clang_version: str) -> str:
    pins = deps.manifest()
    text = "".join(pins[n]["version"] + " " + pins[n]["sha256"] + "\n" for n in LIBS)
    text += arch + "\n" + "\n".join(C_FLAGS + ob.size_flags()) + "\n" + clang_version + "\nlibc " + libc_recipe + "\n"
    return hashlib.sha256(text.encode("utf-8")).hexdigest()[:12]


def entry_name(arch: str, rhash: str) -> str:
    return "compress-" + arch + "-" + rhash


def recipe_of(arch: str, libc_dir: str) -> tuple[str, str, str]:
    """(the clang, the libc recipe, the recipe hash) of ``arch``'s entry."""
    clang = ob.find_clang()
    lrecipe = ob.libc_recipe(libc_dir)
    return clang, lrecipe, recipe_hash(arch, lrecipe, ob.clang_version_line(clang))


def entry_path(arch: str, cache: str, libc_dir: str) -> str:
    """The entry ``build`` makes or reuses (tools/vendored.py and tools/llvm_config.py check it without building)."""
    return os.path.join(cache, entry_name(arch, recipe_of(arch, libc_dir)[2]))


def sources(name: str, src: str) -> list[str]:
    """The C files of library ``name`` (zlib: the top directory; zstd: ZSTD_DIRS under lib/)."""
    if name == "zlib":
        return sorted(glob.glob(os.path.join(src, "*.c")))
    return sorted(f for d in ZSTD_DIRS for f in glob.glob(os.path.join(src, "lib", d, "*.c")))


def archive(name: str, src: str, out: str, flags: list[str], clang: str, build_dir: str) -> None:
    """Compiles library ``name`` into the static archive ``out``."""
    env = dict(os.environ, SOURCE_DATE_EPOCH=ob.SOURCE_DATE_EPOCH, LC_ALL="C")
    objs = []
    for c in sources(name, src):
        obj = os.path.join(build_dir, name + "-" + os.path.basename(c) + ".o")
        ob.run([clang, "-c", "-I" + src, "-o", obj] + flags + [c], build_dir, env)
        objs.append(obj)
    subprocess.run([ob.find_tools().ar, "rcsD", out] + objs, check=True)


def build(arch: str, cache: str, libc_dir: str) -> str:
    clang, lrecipe, rhash = recipe_of(arch, libc_dir)
    final = os.path.join(cache, entry_name(arch, rhash))
    os.makedirs(cache, exist_ok=True)
    if cache_entry.is_complete(final):
        return final
    with cache_entry.exclusive(final):
        if cache_entry.is_complete(final):
            return final
        build_dir = final + ".build"
        shutil.rmtree(build_dir, ignore_errors=True)
        os.makedirs(build_dir)
        entry = cache_entry.stage_dir(final)
        flags = ["--target=" + ob.TRIPLE[arch], "-nostdinc", "-isystem" + os.path.join(ob.clang_resource_dir(clang), "include"),
                 "-isystem" + os.path.join(libc_dir, "include")] + list(C_FLAGS + ob.size_flags())
        lib = os.path.join(entry, "lib")
        os.makedirs(lib)
        pins = deps.manifest()
        for name, out in (("zlib", "libz.a"), ("zstd", "libzstd.a")):
            archive(name, deps.fetch(name, pins), os.path.join(lib, out), flags, clang, build_dir)
        with open(os.path.join(entry, "VERSION"), "w", encoding="utf-8") as f:
            f.write("zlib " + pins["zlib"]["version"] + ", zstd " + pins["zstd"]["version"] + " (" + arch + ", libc "
                    + lrecipe + ", recipe " + rhash + ")\n")
        with open(os.path.join(entry, "COMPLETE"), "w", encoding="utf-8") as f:
            f.write("ok\n")
        cache_entry.publish(entry, final)
        shutil.rmtree(build_dir, ignore_errors=True)
        return final


def libc_of(arch: str, libc: str) -> str:
    """``libc`` or the newest LLVM-libc entry of ``arch``; stops with the command that builds a missing one."""
    libc_dir, why = (libc, "") if libc else staticlink.find_libc(arch, None)
    if libc_dir == "":
        die("no LLVM-libc for " + arch + " (" + why + "); build it with "
            "`uv run python tools/llvm_libc_build.py --arch " + arch + "`")
    bad = staticlink.check_dir(libc_dir, arch)
    if bad != "":
        die("no usable LLVM-libc for " + arch + ": " + bad)
    return libc_dir


def main(argv: list[str]) -> int:
    archs = [os.uname().machine.replace("arm64", "aarch64")]
    cache, libc = "", ""
    i = 0
    while i < len(argv):
        a = argv[i]
        if a in ("--arch", "--cache", "--libc") and i + 1 < len(argv):
            v = argv[i + 1]
            if a == "--arch":
                archs = list(ob.TRIPLE) if v == "all" else [v]
            elif a == "--cache":
                cache = v
            else:
                libc = v
            i += 2
            continue
        sys.stderr.write(__doc__ or "")
        return 2
    for a in archs:
        if a not in ob.TRIPLE:
            die("unknown architecture " + a)
    if libc != "" and len(archs) != 1:
        die("--libc names one architecture's entry; add --arch")
    for a in archs:
        sys.stdout.write(build(a, cache_root(cache), libc_of(a, libc)) + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
