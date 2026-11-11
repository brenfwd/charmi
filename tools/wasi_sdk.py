#!/usr/bin/env python3
"""Installs the WASI SDK that `charmc build --target wasm32-wasi` links with
(decisions D-1943; docs/checklists/wasm.md item 1).

    python3 tools/wasi_sdk.py [--cache DIR] [--archive FILE]

Downloads the pinned wasi-sdk release (``VERSION``) for the build host from
GitHub, checks its sha256 against ``SHA256`` below, and unpacks it to
``<cache>/wasi-sdk`` (``bin/clang`` with its ``clang.cfg`` naming the bundled
``share/wasi-sysroot``, ``bin/wasm-ld``, wasi-libc and ``libclang_rt.builtins``
for ``wasm32-unknown-wasip1``).  The cache is ``$CHARMI_WASI_SDK``'s parent
when that is set, else ``$XDG_CACHE_HOME/charmc``, else ``~/.cache/charmc``;
charmc looks in the same places (driver.charmi ``wasi_sdk``).  ``--archive``
installs an already downloaded tarball (its hash is still checked).  Needs
the network once; stdlib only.

charmc compiles to a wasm32 object with its own LLVM (22.1) and only links
with the SDK's clang, so the SDK's LLVM version (23 for wasi-sdk 34) does not
matter: wasm object files are stable across LLVM releases.
"""

from __future__ import annotations

import argparse
import hashlib
import os
import platform
import shutil
import sys
import tarfile
import tempfile
import urllib.request

VERSION = "34.0"
TAG = "wasi-sdk-34"
URL = "https://github.com/WebAssembly/wasi-sdk/releases/download/{tag}/wasi-sdk-{ver}-{host}.tar.gz"
# GitHub's asset digests of the wasi-sdk-34 release (checked 2026-11-11).
SHA256 = {
    "x86_64-linux": "b761e3a0721dbae9c09a0059e5fdb2bf917d1b4a8a7b430fb3b5aafb0984b2c4",
    "arm64-linux": "f7e243dff54d60bcc576e94d6166b69f410f2500ae4a9ceef34315be10e77971",
    "arm64-macos": "9c59398106b417f8f14913380fdf0097a8cc0ff4af9eb3ce0065a859e88d49e9",
    "x86_64-macos": "87d27fa8adc68dee59bfbf2e22a6d34ef717c34d6bf1d8af2a56fc929d9ce0eb",
}


def host() -> str:
    m = platform.machine().lower()
    arch = "arm64" if m in ("arm64", "aarch64") else "x86_64"
    system = "macos" if sys.platform == "darwin" else "linux"
    return f"{arch}-{system}"


def cache_dir() -> str:
    given = os.environ.get("CHARMI_WASI_SDK", "")
    if given:
        return os.path.dirname(os.path.abspath(given))
    xdg = os.environ.get("XDG_CACHE_HOME", "")
    base = xdg if xdg else os.path.join(os.path.expanduser("~"), ".cache")
    return os.path.join(base, "charmc")


def sdk_dir(cache: str) -> str:
    given = os.environ.get("CHARMI_WASI_SDK", "")
    return os.path.abspath(given) if given else os.path.join(cache, "wasi-sdk")


def installed(dest: str) -> bool:
    try:
        with open(os.path.join(dest, "VERSION")) as f:
            return f.readline().strip() == VERSION and os.path.isfile(os.path.join(dest, "bin", "clang"))
    except OSError:
        return False


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def main() -> int:
    ap = argparse.ArgumentParser(description=__doc__.splitlines()[0])
    ap.add_argument("--cache", help="the cache directory (default: see the module docstring)")
    ap.add_argument("--archive", help="a downloaded wasi-sdk tarball to install")
    a = ap.parse_args()
    h = host()
    if h not in SHA256:
        print(f"wasi_sdk: no pinned wasi-sdk {VERSION} for the host {h}", file=sys.stderr)
        return 2
    cache = os.path.abspath(a.cache) if a.cache else cache_dir()
    dest = sdk_dir(cache) if not a.cache else os.path.join(cache, "wasi-sdk")
    if installed(dest):
        print(f"wasi_sdk: wasi-sdk {VERSION} is installed in {dest}")
        return 0
    os.makedirs(cache, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="wasi-sdk-", dir=cache)
    try:
        archive = a.archive
        if not archive:
            url = URL.format(tag=TAG, ver=VERSION, host=h)
            archive = os.path.join(tmp, os.path.basename(url))
            print(f"wasi_sdk: downloading {url}")
            with urllib.request.urlopen(url) as r, open(archive, "wb") as out:
                shutil.copyfileobj(r, out)
        got = sha256_of(archive)
        if got != SHA256[h]:
            print(f"wasi_sdk: {archive}: sha256 {got}, expected {SHA256[h]}", file=sys.stderr)
            return 1
        with tarfile.open(archive) as t:
            t.extractall(tmp, filter="tar")
        top = os.path.join(tmp, f"wasi-sdk-{VERSION}-{h}")
        if not os.path.isfile(os.path.join(top, "bin", "clang")):
            print(f"wasi_sdk: {archive} has no wasi-sdk-{VERSION}-{h}/bin/clang", file=sys.stderr)
            return 1
        if os.path.exists(dest):
            shutil.rmtree(dest)
        os.rename(top, dest)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)
    print(f"wasi_sdk: installed wasi-sdk {VERSION} in {dest}")
    return 0


if __name__ == "__main__":
    sys.exit(main())
