#!/usr/bin/env python3
"""r-split-3 prep edits that precede the batches (re-runnable after a reset to origin/<trunk>):
  ./x run -- python3 tools/codemods/r-split-3/prep.py
renames (charmc rename) first, then hand edits, then `charmc move --batch` per TSV (see run.sh)."""
import re, subprocess, os
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))
C = os.environ.get("CHARMC", os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc"))
def edit(path, fn):
    p = os.path.join(ROOT, path); s = open(p).read(); t = fn(s)
    if t != s: open(p, "w").write(t)
def rename(target, new):
    subprocess.run([C, "rename", target, new], cwd=ROOT, check=True)

# lexer: GroupFrame's fields are reached from lexer/groups.charmi.  (Kind and Value keep their names and place.)
edit("charmc/src/frontend/lexer.charmi", lambda s: s.replace("const GroupFrame = struct {\n    open_tok: u32,\n    base: u32,\n    depth: u32,\n    relex: bool,", "const GroupFrame = struct {\n    pub open_tok: u32,\n    pub base: u32,\n    pub depth: u32,\n    pub relex: bool,"))
