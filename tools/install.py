"""Self-contained, versioned charmc install: `<share>/charmi/<sha>/{bin,std,INSTALL}`, links in `<prefix>/bin`.

charmc finds its std above its own (resolved) executable (driver.default_stdlib), so the copy under
`<sha>/bin` reads `<sha>/std`, never the checkout.  `INSTALL` (`charmc=<12 hex> std=<sha>`) lets
`charmc --version` show the std sha and lets charmc refuse a std that is not its own.
"""

import argparse
import hashlib
import os
import shutil
import subprocess
import sys

BINARIES = ("charmc", "charmi")
KEEP = 3
ID_DIGITS = 12


def compiler_id(path: str) -> str:
    """The first digits of the executable's sha256: charmc's own identity (buildcache.compiler_id)."""
    h = hashlib.sha256()
    with open(path, "rb") as f:
        for chunk in iter(lambda: f.read(1 << 20), b""):
            h.update(chunk)
    return h.hexdigest()[:ID_DIGITS]


def install(root: str, build_bin: str, share: str, link_dir: str, sha: str, keep: int = KEEP) -> str:
    """Copy the binaries and `root/std` into `share/<sha>`, point `link_dir` links at them, prune old installs."""
    os.makedirs(share, exist_ok=True)
    dest = os.path.join(share, sha)
    staging = dest + ".new"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(os.path.join(staging, "bin"))
    for name in BINARIES:
        src = os.path.join(build_bin, name)
        if os.path.lexists(src):
            shutil.copy2(src, os.path.join(staging, "bin", name), follow_symlinks=False)
    shutil.copytree(os.path.join(root, "std"), os.path.join(staging, "std"))
    with open(os.path.join(staging, "INSTALL"), "w") as f:
        f.write("charmc=%s std=%s\n" % (compiler_id(os.path.join(staging, "bin", "charmc")), sha))
    shutil.rmtree(dest, ignore_errors=True)
    os.rename(staging, dest)
    os.makedirs(link_dir, exist_ok=True)
    for name in BINARIES:  # all checked before any link is made
        link = os.path.join(link_dir, name)
        if os.path.lexists(link) and not os.path.islink(link):
            sys.exit("error: %s is a file, not a link: not replacing it" % link)
    for name in BINARIES:
        link = os.path.join(link_dir, name)
        if os.path.lexists(os.path.join(dest, "bin", name)):
            fresh = link + ".new"
            os.symlink(os.path.join(dest, "bin", name), fresh)
            os.replace(fresh, link)
    prune(share, keep, current=sha)
    return dest


def prune(share: str, keep: int, current: str) -> list[str]:
    """Drop all but the `keep` newest installs (the current one always stays); the names dropped."""
    found = [d for d in os.listdir(share) if os.path.isfile(os.path.join(share, d, "INSTALL"))]
    found.sort(key=lambda d: os.stat(os.path.join(share, d, "INSTALL")).st_mtime_ns, reverse=True)
    keepers = set(found[:keep]) | {current}
    gone = [d for d in found if d not in keepers]
    for d in gone:
        shutil.rmtree(os.path.join(share, d))
    return gone


def main() -> None:
    root = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))
    ap = argparse.ArgumentParser(description=__doc__)
    ap.add_argument("--prefix", default=os.path.expanduser("~/.local"))
    ap.add_argument("--keep", type=int, default=KEEP)
    a = ap.parse_args()
    sha = subprocess.check_output(["git", "-C", root, "rev-parse", "--short=12", "HEAD"], text=True).strip()
    dest = install(root, os.path.join(root, "build", "bin"), os.path.join(a.prefix, "share", "charmi"),
                   os.path.join(a.prefix, "bin"), sha, a.keep)
    print("installed: %s/bin/charmc -> %s/bin/charmc" % (a.prefix, dest))


if __name__ == "__main__":
    main()
