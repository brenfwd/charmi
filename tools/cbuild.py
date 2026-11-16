#!/usr/bin/env python3
"""Helpers shared by the native-dependency builders (tools/awslc_build.py, tools/sqlite_build.py):
the target triples, the system clang and its resource directory, the LLVM-libc recipe hash,
the per-entry lock, the undefined-symbol audit against an LLVM-libc entry, and `--jobs` parsing.

This module used to be the OpenSSL builder; aws-lc is the only crypto library now and is built by
tools/awslc_build.py.  Nothing here builds anything on its own.
"""

from __future__ import annotations

import fcntl
import hashlib
import os
import re
import shutil
import subprocess
import sys
import tarfile
import urllib.request

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)
sys.path.insert(0, ROOT)
sys.path.insert(0, HERE)

import staticlink  # noqa: E402  (tools/staticlink.py, stdlib only)

# OpenSSL 3.5 is the LTS line (supported to 2030-04-08); packages/crypto/src/openssl.charmi
# binds the OpenSSL 3 ABI, so 3.6 and 4.x are not tried (D-459).

# `Configure`'s target per architecture, and the triple the objects are
# compiled for (the `-llvm` environment of D-447).
TRIPLE = {"x86_64": "x86_64-unknown-linux-llvm", "aarch64": "aarch64-unknown-linux-llvm"}

# `SOURCE_DATE_EPOCH` makes `buildinf.h`'s date, and so the archive, the same
# on every build.
SOURCE_DATE_EPOCH = "1700000000"
# The archives an entry holds (aws-lc: libssl is an empty placeholder, see tools/awslc_build.py).
ARCHIVES = ("libcrypto.a", "libssl.a")

# The Configure options in order (D-459); the architecture-dependent flags
# (`--target`, `-isystem`, `--prefix`) follow, see ``configure_args``.
# Two `make` runs in this order: with both targets on one command line `-j`
# compiles `crypto/asn1/*.c` before `build_generated` has written the generated
# headers (`openssl/conf.h`, ...) -- measured on the AArch64 build, D-459.
# The archives an entry holds: libssl for std.tls (T35), on top of libcrypto.

def log(text: str) -> None:
    sys.stderr.write("openssl_build: " + text + "\n")


def die(text: str) -> None:
    sys.exit("openssl_build: " + text)


def parse_jobs(text: str) -> int:
    """The positive integer ``text`` spells, else 0."""
    if text == "" or not text.isdigit():
        return 0
    return int(text)


def lock_entry(entry: str) -> int:
    """Takes the exclusive lock ``<cache>/.<entry name>.lock`` (waiting for
    another build of the same entry to finish) and returns its descriptor;
    the lock ends with the process.  Two builds of one entry would share
    ``<entry>.build``."""
    path = os.path.join(os.path.dirname(entry), "." + os.path.basename(entry) + ".lock")
    fd = os.open(path, os.O_RDWR | os.O_CREAT, 0o644)
    try:
        fcntl.flock(fd, fcntl.LOCK_EX | fcntl.LOCK_NB)
    except OSError:
        log("waiting for another build of " + os.path.basename(entry) + " (" + path + ")")
        fcntl.flock(fd, fcntl.LOCK_EX)
    return fd


# -- the recipe ----------------------------------------------------------------

def libc_recipe(libc_dir: str) -> str:
    """The recipe hash of the LLVM-libc entry (from its ``VERSION``, else its
    directory name); "" for a directory that carries neither (a hand-made one)."""
    return staticlink.libc_recipe(libc_dir)












# -- tools ---------------------------------------------------------------------

class Tools:
    """The programs the build runs (paths); tests substitute fakes."""

    def __init__(self, make: str, perl: str, cc: str, ar: str, ranlib: str) -> None:
        self.make = make
        self.perl = perl
        self.cc = cc
        self.ar = ar
        self.ranlib = ranlib


def venv_tool(name: str) -> str:
    """``make`` from the environment `uv run` made (the wheel), else the PATH."""
    here = os.path.join(os.path.dirname(sys.executable), name)
    if os.path.isfile(here):
        return here
    found = shutil.which(name)
    if found is None:
        die(name + " not found; run it as `uv run python tools/openssl_build.py` (GNU make is the `gnumake` "
            "wheel of the `libcbuild` dependency group)")
    assert found is not None
    return found


def find_clang() -> str:
    env_cc = os.environ.get("CC", "").strip()
    if env_cc != "" and "clang" in os.path.basename(env_cc.split()[0]):
        return env_cc.split()[0]
    found = shutil.which("clang")
    if found is None:
        die("clang not found (put it on the PATH, or set $CC to a clang)")
    assert found is not None
    return found


def find_tools() -> Tools:
    perl = shutil.which("perl")
    if perl is None:
        die("perl not found: OpenSSL's Configure and its assembler generators are Perl 5 scripts (core modules "
            "only); install it with the system package manager (e.g. `apt install perl`)")
    assert perl is not None
    cc = find_clang()
    ar = shutil.which("llvm-ar") or shutil.which("ar")
    ranlib = shutil.which("llvm-ranlib") or shutil.which("ranlib")
    if ar is None or ranlib is None:
        die("neither llvm-ar nor ar (with ranlib) found")
    assert ar is not None and ranlib is not None
    return Tools(venv_tool("make"), perl, cc, ar, ranlib)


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
    sys.stderr.write("+ " + " ".join(cmd) + "\n")
    proc = subprocess.run(cmd, cwd=cwd, env=env)
    if proc.returncode != 0:
        die("`" + os.path.basename(cmd[0]) + "` failed (exit status " + str(proc.returncode) + "): " + " ".join(cmd))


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


def entrypoint_note(arch: str, name: str) -> str:
    path = os.path.join(ROOT, "tests", "data", "llvm_libc_entrypoints", arch + ".txt")
    try:
        with open(path, encoding="utf-8") as f:
            text = f.read()
    except OSError:
        return "no entrypoint list"
    for line in text.splitlines():
        if line.startswith("libc.src.") and line.endswith("." + name):
            return "LLVM-libc has an entrypoint (" + line + ") but this libc build lacks it"
    return "LLVM-libc has no entrypoint for it"












