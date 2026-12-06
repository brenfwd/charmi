"""Shared helpers of the Charmi ./x commands: the project paths, and the navigation helpers of the xcore core
(outlines, git, argparse dispatch) under the names the command modules always used.  Standard library only."""

from __future__ import annotations

import glob
import os
import subprocess
import sys

from xcli.charmi_lang import CHARMI_CONST, CHARMI_DECL  # noqa: F401
from xcli.charmi_setup import install
from xcore import text as _text
from xcore.cli import OneLineErrorParser, dispatch, exec_or_report, flag_list  # noqa: F401  (shared with the core)
from xcore.text import (  # noqa: F401
    FENCE, MAX_BODY, MAX_OUTLINE, MAX_SECTION, MD_HEADING, PATH_EXTENSIONS, TEXT_WIDTH, Entry, block_end, closest_files,
    code_entries, entries_of, find_file, git, k_pattern, looks_like_path, md_entries, missing_file, next_fence, opens_block,
    per_name, print_entries, print_range, read_lines, resolve, revision_file, shorten, split_names,
)
from xcore.lang import PY_DECL  # noqa: F401

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))  # tools/xcli/common.py -> repo root
_text.ROOT = ROOT
install()


def newest_mtime(folder: str) -> float:
    return max((os.path.getmtime(os.path.join(d, n)) for d, _, names in os.walk(folder) for n in names), default=0.0)


# build/dev/charmc's stamp (tools/coord/devbuild.sh): `src KEY` (source_key of the tree it was built from) and
# `base SHA` (that tree's merge base with the trunk).
DEV_STAMP_SUFFIX = ".src"
SRC_DIR = "charmc/src"


def source_key(top: str) -> str:
    """The content key of `top`'s charmc/src: sha256 of `git ls-files -s` over it (paths and blob ids, so an added
    or deleted file counts too); "" outside git.  devbuild.sh computes the same bytes with sha256sum."""
    import hashlib  # lazy: `./x st` and the nav commands never need it (tests/unit/test_xcli_startup.py)
    done = subprocess.run(["git", "-C", top, "ls-files", "-s", "--", SRC_DIR], capture_output=True, check=False)
    return hashlib.sha256(done.stdout).hexdigest() if done.returncode == 0 else ""


def dev_stamp(compiler: str) -> dict[str, str]:
    """The words of `compiler`'s stamp ({"src": KEY, "base": SHA}); {} when it has none."""
    try:
        with open(compiler + DEV_STAMP_SUFFIX, encoding="utf-8") as f:
            return dict(line.split(" ", 1) for line in f.read().splitlines() if " " in line)
    except OSError:
        return {}


def stale_source(compiler: str, top: str) -> str | None:
    """Why `compiler` is not `top`'s: its stamp names other charmc/src contents (a queue worktree reset to another
    tree keeps the old build, and checked-out files need not be newer than it), or a charmc/src file is newer (an
    uncommitted edit); None when it is current."""
    key = dev_stamp(compiler).get("src", "")
    if key and key != source_key(top):
        return os.path.join(top, SRC_DIR)
    limit = os.path.getmtime(compiler)
    for folder, _, names in os.walk(os.path.join(top, "charmc", "src")):
        for name in names:
            path = os.path.join(folder, name)
            if name.endswith(".charmi") and os.path.getmtime(path) > limit:
                return path
    return None


def pick_compiler(top: str) -> tuple[str, bool]:
    """The compiler for a probe and whether it is older than charmc/src: $CHARMC, else build/dev/charmc when it
    exists (the one `./x test` uses), else the cached HEAD compiler (tests/compiler.py), else the newest cached one."""
    named = os.environ.get("CHARMC")
    if named and os.path.isfile(named):
        return named, False
    dev = os.path.join(top, "build", "dev", "charmc")
    if os.path.isfile(dev):
        return dev, stale_source(dev, top) is not None
    head = subprocess.run([sys.executable, "-I", os.path.join(top, "tests", "compiler.py")], capture_output=True,
                          text=True, check=False).stdout.strip()
    if head and os.path.isfile(head):
        return head, False
    cached = glob.glob(os.path.expanduser("~/.cache/charmi-chain/wasm-head/*/charmc"))
    cached += [p for p in (os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc"),) if os.path.isfile(p)]
    if not cached:
        return "", False
    newest = max(cached, key=os.path.getmtime)
    return newest, stale_source(newest, top) is not None

