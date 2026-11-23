#!/usr/bin/env python3
"""r-split-3 hand fixes that follow the batches: name clashes `charmc move` cannot resolve.
Re-runnable: a pair already applied (its new text present, its old text gone) is skipped."""
import glob
import os
import re

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__)))))


def edit(path, *pairs):
    p = os.path.join(ROOT, path)
    s = open(p).read()
    for a, b in pairs:
        if a not in s and b in s:
            continue
        assert a in s, (path, a)
        s = s.replace(a, b)
    open(p, "w").write(s)


# `@embed_file` paths are relative to the file: charmc move does not rewrite them.
edit("charmc/src/backend/staticlink/dirs.charmi",
     ('@embed_file("../../llvm_label.txt")', '@embed_file("../../../llvm_label.txt")'))


# `charmc move` makes a used private item `pub(package)`; charmc/src spells it `pub` (as the wasm seed and
# tools/style_lint.py's declaration reader expect; r-split-1's fixup does the same).
for path in glob.glob(os.path.join(ROOT, "charmc/src/**/*.charmi"), recursive=True):
    text = open(path).read()
    new = re.sub(r"^( *)pub\(package\) ", r"\1pub ", text, flags=re.M)
    if new != text:
        open(path, "w").write(new)


# charmc move misses a constant used only as a `for` range bound (`0..MAX_INHERITS`).
edit("charmc/src/build/project.charmi", ("\nconst MAX_INHERITS: u32 = 64", "\npub const MAX_INHERITS: u32 = 64"))
edit("charmc/src/build/project/sections.charmi", ("import build.mvs\n", "import build.mvs\nimport build.project.MAX_INHERITS\n"))
