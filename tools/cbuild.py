#!/usr/bin/env python3
"""Helpers shared by the native-dependency builders (tools/awslc_build.py, tools/cdep_build.py):
the target triples, the system clang and its resource directory, the LLVM-libc recipe hash,
the per-entry lock, the undefined-symbol audit against an LLVM-libc entry, and `--jobs` parsing.

This module used to be the OpenSSL builder; aws-lc is the only crypto library now and is built by
tools/awslc_build.py.  Nothing here builds anything on its own.
"""

from __future__ import annotations

import functools
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import _common  # noqa: E402
import staticlink  # noqa: E402  (tools/staticlink.py, stdlib only)

# The triple the objects of each architecture are compiled for (the `-llvm` environment of static builds).
TRIPLE = {"x86_64": "x86_64-unknown-linux-llvm", "aarch64": "aarch64-unknown-linux-llvm"}

# `SOURCE_DATE_EPOCH` makes `buildinf.h`'s date, and so the archive, the same
# on every build.
SOURCE_DATE_EPOCH = "1700000000"

# Output size, in every vendored archive (a recipe input of each builder): one section per function and per
# variable, so a link's `--gc-sections` (macOS: `-dead_strip`) drops what the program never reaches.
SECTION_FLAGS = ("-ffunction-sections", "-fdata-sections")
# ELF archives are also fat LTO objects: a normal link uses their machine code, `--release` their bitcode
# (lld's `--fat-lto-objects`), full LTO across the program and the library.  Clang has fat LTO objects only
# for ELF (not Mach-O, not wasm).
FAT_LTO_FLAGS = ("-flto=full", "-ffat-lto-objects")


# A recipe line for `path_map_flags`: an entry built before them names the builder's directories, so its key differs.
PATH_MAP_RECIPE = "file-prefix-map: source tree -> name-version"


def path_map_flags(tree: str, name: str) -> list[str]:
    """Map ``tree`` to ``name`` in what the compiler writes (``__FILE__`` in assertion messages, debug info), so an
    archive names no builder's directory (``/home/<user>/.cache/...``) and is the same on every host."""
    return ["-ffile-prefix-map=" + tree + "=" + name]


def size_flags(elf: bool = True) -> tuple[str, ...]:
    """The size flags of an archive: ``SECTION_FLAGS``, and ``FAT_LTO_FLAGS`` for an ``elf`` target."""
    return SECTION_FLAGS + (FAT_LTO_FLAGS if elf else ())


def host_is_elf() -> bool:
    """Whether the system compiler's objects (a `host` entry) are ELF."""
    return sys.platform.startswith("linux")
# The archives an entry holds (aws-lc: libssl is an empty placeholder, see tools/awslc_build.py).
ARCHIVES = ("libcrypto.a", "libssl.a")

def log(text: str) -> None:
    sys.stderr.write("cbuild: " + text + "\n")


die = functools.partial(_common.die, "cbuild")


def parse_jobs(text: str) -> int:
    """The positive integer ``text`` spells, else 0."""
    if text == "" or not text.isdigit():
        return 0
    return int(text)


# -- the recipe ----------------------------------------------------------------

def libc_recipe(libc_dir: str) -> str:
    """The recipe hash of the LLVM-libc entry (from its ``VERSION``, else its
    directory name); "" for a directory that carries neither (a hand-made one)."""
    return staticlink.libc_recipe(libc_dir)


# -- tools ---------------------------------------------------------------------

class Tools:
    """The programs the build runs (paths); tests substitute fakes."""

    def __init__(self, cc: str, ar: str, ranlib: str) -> None:
        self.cc = cc
        self.ar = ar
        self.ranlib = ranlib


REPO_VENV_BIN = os.path.join(os.path.dirname(os.path.dirname(os.path.abspath(__file__))), ".venv", "bin")


def venv_tool(name: str) -> str:
    """``name`` (cmake, ninja) from the interpreter's own environment (`uv run`), else the repository's
    `.venv/bin` (`uv sync --group libcbuild`; `./x deps build` runs the system python), else the PATH.

    The interpreter's directory counts only inside a virtual environment: the system python's is /usr/bin,
    whose distribution cmake can be older than LLVM's minimum and would shadow the pinned wheel."""
    in_venv = sys.prefix != sys.base_prefix
    for directory in ((os.path.dirname(sys.executable),) if in_venv else ()) + (REPO_VENV_BIN,):
        here = os.path.join(directory, name)
        if os.path.isfile(here):
            return here
    found = shutil.which(name)
    if found is None:
        die(name + " not found: run `uv sync --group libcbuild` once (cmake and ninja are the wheels of that "
            "dependency group, installed in .venv/bin), or run the builder with `uv run --group libcbuild`")
    assert found is not None
    return found


def default_sdkroot() -> None:
    """macOS: ``$SDKROOT`` from ``xcrun`` when unset.  Apple's clang finds the SDK itself; an upstream clang (the
    release job's LLVM tarball) finds no <stdio.h> without it.  Set in this process, so every compile it runs sees it."""
    if sys.platform != "darwin" or os.environ.get("SDKROOT", "") != "":
        return
    try:
        sdk = subprocess.run(["xcrun", "--show-sdk-path"], capture_output=True, text=True, check=True).stdout.strip()
    except (OSError, subprocess.CalledProcessError):
        return
    if sdk != "":
        os.environ["SDKROOT"] = sdk


def find_clang() -> str:
    default_sdkroot()
    env_cc = os.environ.get("CC", "").strip()
    if env_cc != "" and "clang" in os.path.basename(env_cc.split()[0]):
        return env_cc.split()[0]
    found = shutil.which("clang")
    if found is None:
        die("clang not found (put it on the PATH, or set $CC to a clang)")
    assert found is not None
    return found


def find_tools() -> Tools:
    ar = shutil.which("llvm-ar") or shutil.which("ar")
    ranlib = shutil.which("llvm-ranlib") or shutil.which("ranlib")
    if ar is None or ranlib is None:
        die("neither llvm-ar nor ar (with ranlib) found")
    assert ar is not None and ranlib is not None
    return Tools(find_clang(), ar, ranlib)


def clang_version_line(clang: str) -> str:
    try:
        out = subprocess.run([clang, "--version"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        die("cannot run `" + clang + " --version`")
        return ""
    lines = out.splitlines()
    return lines[0].strip() if len(lines) > 0 else ""


def clang_resource_dir(clang: str) -> str:
    try:
        out = subprocess.run([clang, "-print-resource-dir"], capture_output=True, text=True, check=True).stdout
    except (OSError, subprocess.CalledProcessError):
        die("cannot run `" + clang + " -print-resource-dir`")
        return ""
    return out.strip()


# -- the source ------------------------------------------------------------------


# -- the build -------------------------------------------------------------------

def run(cmd: list[str], cwd: str, env: dict[str, str]) -> None:
    _common.run("cbuild", cmd, cwd, env)


def archive_audit(archive: str, libc_dir: str, arch: str, beside: str = "") -> tuple[list[str], list[str]]:
    """(what the archive needs and does not define, sorted; the part of it
    the libc directory does not define either).  ``beside`` is an archive
    linked with it (libssl's libcrypto) whose definitions count too."""
    defined, undefined = staticlink.file_symbols(archive)
    if beside != "":
        defined = defined | staticlink.file_symbols(beside)[0]
    needs = sorted(undefined - defined)
    lib = os.path.join(libc_dir, "lib")
    avail = staticlink.archive_index(os.path.join(lib, "libc.a")) | staticlink.archive_index(os.path.join(lib, "libm.a"))
    avail |= staticlink.archive_index(os.path.join(lib, staticlink.builtins_name(arch)))
    missing = [n for n in needs if n not in avail and n not in staticlink.LINKER_SYMBOLS]
    return needs, missing

def archives_audit(lib_dir: str, libc_dir: str, arch: str) -> tuple[list[str], list[str]]:
    """``archive_audit`` of every archive of ``ARCHIVES`` in ``lib_dir`` (libssl's
    with libcrypto beside it), merged: what they need, and what of it the libc lacks."""
    crypto = os.path.join(lib_dir, ARCHIVES[0])
    needed: set[str] = set()
    missing: set[str] = set()
    for name in ARCHIVES:
        archive = os.path.join(lib_dir, name)
        needs, lacks = archive_audit(archive, libc_dir, arch, "" if archive == crypto else crypto)
        needed |= set(needs)
        missing |= set(lacks)
    return sorted(needed), sorted(missing)


def deterministic_ar(ar: str, archive: str, members: list[str], platform: str = sys.platform
                     ) -> tuple[list[str], dict[str, str]]:
    """The command (and extra environment) that writes ``archive`` from ``members`` with zero timestamps and
    ids: GNU and LLVM ar take the ``D`` modifier; macOS's cctools ar has none and reads ``ZERO_AR_DATE``."""
    if platform == "darwin":
        return [ar, "rcs", archive] + members, {"ZERO_AR_DATE": "1"}
    return [ar, "rcsD", archive] + members, {}
