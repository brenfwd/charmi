#!/usr/bin/env python3
"""Fetches the vendored dependencies of third_party/deps.toml.

    python3 tools/deps.py fetch [NAME...] [--link DIR] [--cache DIR]
    python3 tools/deps.py list

``fetch`` downloads each archive (once), checks its sha256 (a mismatch or an unreachable host
is fatal: it fails closed and unpacks nothing), unpacks it into
``<cache>/<name>-<sha256[:12]>/`` (``$CHARMI_DEPS_CACHE``, else ``~/.cache/charmi/deps``) and
prints the tree's root: the archive's single top-level directory, else the entry itself.  With one
NAME, ``--link DIR`` also makes DIR a symbolic link to that root, which is how a package's
`[build] c_sources` / `c_include` (relative to its charmi.toml) reach a fetched tree.
Stdlib only; ``./x deps`` runs it.
"""

from __future__ import annotations

import cache_entry
import hashlib
import os
import shutil
import sys
import tarfile
import tomllib
import urllib.request
import zipfile

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
MANIFEST = os.path.join(ROOT, "third_party", "deps.toml")
CACHE_ENV = "CHARMI_DEPS_CACHE"
KEYS = ("version", "url", "sha256")


def die(text: str) -> None:
    sys.exit("deps: " + text)


def manifest(path: str = MANIFEST) -> dict[str, dict[str, str]]:
    with open(path, "rb") as f:
        deps = tomllib.load(f)
    for name, d in deps.items():
        for k in KEYS:
            if not isinstance(d.get(k), str) or d[k] == "":
                die(f"{path}: [{name}] needs `{k}`")
        if len(d["sha256"]) != 64:
            die(f"{path}: [{name}] sha256 is not 64 hex digits")
    return deps


def cache_root(override: str = "") -> str:
    return override or os.environ.get(CACHE_ENV, "") or os.path.join(os.path.expanduser("~"), ".cache", "charmi", "deps")


def sha256_of(path: str) -> str:
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()


def unpack(archive: str, out: str) -> None:
    if archive.endswith(".zip"):
        with zipfile.ZipFile(archive) as z:
            z.extractall(out)
    else:
        with tarfile.open(archive) as t:
            t.extractall(out, filter="data")


def install(name: str, d: dict[str, str], entry: str) -> None:
    """Downloads (checked) and unpacks dependency ``name`` into ``entry``; the tree is staged and renamed into
    place, then the COMPLETE marker is written."""
    tree, marker = os.path.join(entry, "tree"), os.path.join(entry, "COMPLETE")
    os.makedirs(entry, exist_ok=True)
    archive = os.path.join(entry, os.path.basename(d["url"]))
    if not os.path.isfile(archive) or sha256_of(archive) != d["sha256"]:
        sys.stderr.write(f"deps: downloading {d['url']}\n")
        part = archive + ".part"
        try:
            urllib.request.urlretrieve(d["url"], part)
        except OSError as exc:
            if os.path.exists(part):
                os.unlink(part)
            die(f"cannot reach {d['url']}: {exc} (the host must be reachable once)")
        if sha256_of(part) != d["sha256"]:
            got = sha256_of(part)
            os.unlink(part)
            die(f"{name}: sha256 of {d['url']} is {got}, not {d['sha256']}; refusing to unpack")
        os.replace(part, archive)
    staged = cache_entry.stage_dir(tree)
    unpack(archive, staged)
    cache_entry.publish(staged, tree, replace=True)  # the marker is absent: any tree here is a leftover
    with open(marker + ".part", "w", encoding="utf-8") as f:
        f.write("ok\n")
    os.replace(marker + ".part", marker)


def fetch(name: str, deps: dict[str, dict[str, str]], cache: str = "") -> str:
    """The root of dependency ``name``'s unpacked tree (downloading and checking when needed)."""
    if name not in deps:
        die(f"no dependency `{name}` in {MANIFEST} (have: {', '.join(deps)})")
    d = deps[name]
    entry = os.path.join(cache_root(cache), f"{name}-{d['sha256'][:12]}")
    tree, marker = os.path.join(entry, "tree"), os.path.join(entry, "COMPLETE")
    if not os.path.isfile(marker):
        with cache_entry.exclusive(entry):
            if not os.path.isfile(marker):
                install(name, d, entry)
    tops = os.listdir(tree)
    return os.path.join(tree, tops[0]) if len(tops) == 1 and os.path.isdir(os.path.join(tree, tops[0])) else tree


def link(root: str, dest: str) -> None:
    if os.path.islink(dest):
        os.unlink(dest)
    elif os.path.exists(dest):
        die(f"{dest} exists and is not a symbolic link")
    os.makedirs(os.path.dirname(os.path.abspath(dest)), exist_ok=True)
    os.symlink(root, dest)


def main(argv: list[str]) -> int:
    if not argv or argv[0] not in ("fetch", "list"):
        sys.stderr.write(__doc__ or "")
        return 2
    deps = manifest()
    if argv[0] == "list":
        for name, d in deps.items():
            sys.stdout.write(f"{name} {d['version']} {d['sha256'][:12]} {d.get('build', '')}\n")
        return 0
    names, dest, cache, i = [], "", "", 1
    while i < len(argv):
        if argv[i] in ("--link", "--cache") and i + 1 < len(argv):
            if argv[i] == "--link":
                dest = argv[i + 1]
            else:
                cache = argv[i + 1]
            i += 1
        elif argv[i].startswith("-"):
            sys.stderr.write(__doc__ or "")
            return 2
        else:
            names.append(argv[i])
        i += 1
    if dest and len(names) != 1:
        die("--link needs exactly one NAME")
    for name in names or list(deps):
        root = fetch(name, deps, cache)
        if dest:
            link(root, dest)
        sys.stdout.write(root + "\n")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
