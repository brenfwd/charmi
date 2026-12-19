"""Shared helpers of the Charmi ./x commands: the project paths, and the navigation helpers of the xcore core
(outlines, git, argparse dispatch) under the names the command modules always used.  Standard library only."""

from __future__ import annotations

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


def pick_compiler(top: str) -> tuple[str, bool]:
    """The compiler for a probe and whether it is older than compiler/src: `top`'s build/bin/charmi (`./x build`);
    ("", False) when it is not built."""
    built = os.path.join(top, "build", "bin", "charmi")
    if not os.path.isfile(built):
        return "", False
    return built, newest_mtime(os.path.join(top, "compiler", "src")) > os.path.getmtime(built)

