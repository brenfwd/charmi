#!/usr/bin/env python3
"""Copies a directory tree to a destination that concurrent builds share, atomically.

    python3 tools/copy_tree.py SRC DEST

The copy is made in a fresh staging directory beside DEST and then swapped in (tools/cache_entry.py `swap_in`), so
two builds running the same step in one checkout both succeed, and a compile reading DEST meanwhile sees the old tree
or the new one, never a half-removed or half-copied one.  charmc2/charmi.toml's `[[build.step]]` copying `../std`
runs it: `rm -rf DEST && cp -r SRC/. DEST/` failed when two builds of the package overlapped.
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import cache_entry  # noqa: E402

# A swap fails only when another copy created DEST between its two renames (no renameat2, or DEST was absent);
# the next attempt finds DEST and swaps with it.
ATTEMPTS = 5


def copy_tree(src: str, dest: str) -> None:
    parent = os.path.dirname(os.path.abspath(dest))
    os.makedirs(parent, exist_ok=True)
    stage = tempfile.mkdtemp(prefix=os.path.basename(dest) + ".stage-", dir=parent)
    try:
        shutil.copytree(src, stage, symlinks=True, dirs_exist_ok=True)
        for attempt in range(ATTEMPTS):
            try:
                cache_entry.swap_in(stage, dest)
                return
            except OSError:
                if attempt == ATTEMPTS - 1 or not os.path.isdir(dest):
                    raise
    finally:
        shutil.rmtree(stage, ignore_errors=True)


def main(argv: list[str]) -> int:
    if len(argv) != 2:
        sys.stderr.write(__doc__ or "")
        return 2
    copy_tree(argv[0], argv[1])
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
