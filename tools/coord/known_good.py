#!/usr/bin/env python3
"""The known-good compiler (`./x known-good`): a charmc plus its std at a path no cleanup touches.

Downstream apps (Tuff, fridgie) pin `~/.local/share/charmi/known-good/current/bin/charmc`.  Layout:
`<base>/<id>/{bin/charmc,std,INSTALL}` (`id` = the first 12 hex of the binary's sha256, what `charmc --version` shows;
charmc finds std above its own resolved executable, driver.default_stdlib), `<base>/current` a symlink to one `<id>`.
The autopilot publishes after every install whose canary held no new errors; `--set` pins one by hand.  Nothing here
reads the build cache, and no cleanup (clean-wave, worktree prune, the O2 cache, tools/install.py prune, which only
looks at `<share>/*/INSTALL`) deletes under `<base>`: only `prune` below, which never removes `current`'s target.
"""

import argparse
import os
import shutil
import subprocess
import sys

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(HERE))
import install as install_tool  # noqa: E402  (tools/install.py: compiler_id)

BASE = os.path.expanduser("~/.local/share/charmi/known-good")
BIN_LINK = os.path.expanduser("~/.local/bin/charmc")
CURRENT = "current"
README = "README"
KEEP = 3
INSTALL_FILE = "INSTALL"
README_LINE = ("Known-good charmc + std, published by the autopilot after an install whose canary passed (or `./x known-good "
               "--set`); `current` is the one to pin: current/bin/charmc.  Never deleted by cleanup; the last 3 are kept.\n")


def entries(base: str) -> list[str]:
    """The published ids, newest first."""
    found = [d for d in os.listdir(base) if d != CURRENT and os.path.isfile(os.path.join(base, d, INSTALL_FILE))] if os.path.isdir(base) else []
    return sorted(found, key=lambda d: os.stat(os.path.join(base, d, INSTALL_FILE)).st_mtime_ns, reverse=True)


def current(base: str) -> str:
    """The id `current` points to, or ""."""
    link = os.path.join(base, CURRENT)
    return os.path.basename(os.readlink(link)) if os.path.islink(link) else ""


def set_current(base: str, ident: str) -> None:
    """Repoint `current` atomically (a symlink built beside it, renamed over it)."""
    if not os.path.isfile(os.path.join(base, ident, INSTALL_FILE)):
        raise ValueError(f"no known-good build {ident} under {base}")
    fresh = os.path.join(base, CURRENT + ".new")
    if os.path.lexists(fresh):
        os.unlink(fresh)
    os.symlink(ident, fresh)
    os.replace(fresh, os.path.join(base, CURRENT))


def link_bin(bin_link: str, base: str = BASE) -> None:
    """Make `bin_link` (~/.local/bin/charmc) a symlink to `<base>/current/bin/charmc`, atomically.  Through `current`, the
    binary and its std (found above the binary's real path) always come from one published directory, never a live
    checkout whose std moves before its charmc is rebuilt."""
    target = os.path.join(base, CURRENT, "bin", "charmc")
    if os.path.islink(bin_link) and os.readlink(bin_link) == target:
        return
    fresh = f"{bin_link}.new{os.getpid()}"
    if os.path.lexists(fresh):
        os.unlink(fresh)
    os.symlink(target, fresh)
    os.replace(fresh, bin_link)


def resolve(base: str, prefix: str) -> str:
    """The one published id starting with `prefix`."""
    hits = [d for d in entries(base) if d.startswith(prefix)]
    if len(hits) != 1:
        raise ValueError(f"{prefix!r} matches {len(hits)} known-good builds ({', '.join(entries(base)) or 'none'})")
    return hits[0]


def prune(base: str, keep: int = KEEP) -> list[str]:
    """Drop all but the `keep` newest builds; `current`'s target always stays.  The ids dropped."""
    keepers = set(entries(base)[:keep]) | {current(base)}
    gone = [d for d in entries(base) if d not in keepers]
    for d in gone:
        shutil.rmtree(os.path.join(base, d))
    return gone


def publish(root: str, charmc: str, sha: str, base: str = BASE, keep: int = KEEP) -> str:
    """Copy `charmc` (symlinks followed) and `root/std` to `<base>/<id>`, point `current` at it, prune; the id."""
    os.makedirs(base, exist_ok=True)
    ident = install_tool.compiler_id(charmc)
    dest = os.path.join(base, ident)
    staging = dest + ".new"
    shutil.rmtree(staging, ignore_errors=True)
    os.makedirs(os.path.join(staging, "bin"))
    shutil.copy2(charmc, os.path.join(staging, "bin", "charmc"))
    shutil.copytree(os.path.join(root, "std"), os.path.join(staging, "std"))
    with open(os.path.join(staging, INSTALL_FILE), "w", encoding="utf-8") as f:
        f.write(f"charmc={ident} std={sha}\n")
    shutil.rmtree(dest, ignore_errors=True)
    os.rename(staging, dest)
    with open(os.path.join(base, README), "w", encoding="utf-8") as f:
        f.write(README_LINE)
    set_current(base, ident)
    prune(base, keep)
    return ident


def show(base: str) -> str:
    cur = current(base)
    lines = [f"known-good: {os.path.join(base, CURRENT, 'bin', 'charmc')} -> {cur or 'unset'}"]
    for d in entries(base):
        with open(os.path.join(base, d, INSTALL_FILE), encoding="utf-8") as f:
            lines.append(f"{'*' if d == cur else ' '} {d}  {f.read().strip()}")
    return "\n".join(lines)


def main(argv: list[str], base: str = BASE) -> int:
    ap = argparse.ArgumentParser(prog="known-good", description="show or pin the known-good compiler")
    ap.add_argument("--set", metavar="HASH", help="point `current` at this published build (a prefix of its id)")
    ap.add_argument("--publish", metavar="CHECKOUT", help="copy CHECKOUT/build/bin/charmc and CHECKOUT/std, then pin it")
    ap.add_argument("--charmc", help="with --publish: the compiler to copy (default CHECKOUT/build/bin/charmc)")
    ap.add_argument("--sha", help="with --publish: the commit it was built from (default CHECKOUT's HEAD)")
    args = ap.parse_args(argv)
    try:
        if args.publish:
            sha = args.sha or subprocess.run(["git", "-C", args.publish, "rev-parse", "HEAD"], capture_output=True, text=True,
                                             check=True).stdout.strip()
            charmc = args.charmc or os.path.join(args.publish, "build", "bin", "charmc")
            print(f"published {publish(args.publish, charmc, sha, base)}")
        if args.set:
            set_current(base, resolve(base, args.set))
    except (OSError, ValueError, subprocess.CalledProcessError) as e:
        print(f"known-good: {e}", file=sys.stderr)
        return 1
    print(show(base))
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
