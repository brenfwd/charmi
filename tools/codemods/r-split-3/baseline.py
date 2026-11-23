"""Re-key tools/style-lint-baseline.tsv rows of the declarations the r-split-3 batch moved (all.tsv, from run.sh).
    python3 tools/codemods/r-split-3/baseline.py     (r-split-1's baseline.py over this kit's TSV)"""
import os

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
moved = {}  # (source file, decl) -> destination file
for line in open("tools/codemods/r-split-3/all.tsv"):
    if "\t" in line and not line.startswith("#"):
        decl, dest = line.rstrip("\n").split("\t")
        src, name = decl.split(":")
        moved[(src, name)] = dest
path = "tools/style-lint-baseline.tsv"
out = []
for line in open(path):
    f = line.rstrip("\n").split("\t")
    if len(f) == 3 and not line.startswith("#"):
        # A method's row (`Type.method:local`) moved with its type.
        key = (f[1], f[2].split(":")[0].split(".")[0])
        if key in moved:
            f[1] = moved[key]
    out.append("\t".join(f))
open(path, "w").write("\n".join(out) + "\n")
