"""Re-key tools/style-lint-baseline.tsv rows of the declarations the r-split-1 batches moved."""
import glob, os

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
moved = {}  # (source file, decl) -> destination file
for tsv in glob.glob("tools/codemods/r-split-1/*.tsv"):
    for line in open(tsv):
        if "\t" in line and not line.startswith("#"):
            decl, dest = line.rstrip("\n").split("\t")
            src, name = decl.split(":")
            moved[(src, name)] = dest
path = "tools/style-lint-baseline.tsv"
out = []
for line in open(path):
    f = line.rstrip("\n").split("\t")
    if len(f) == 3 and not line.startswith("#"):
        key = (f[1], f[2].split(":")[0])
        if key in moved:
            f[1] = moved[key]
    out.append("\t".join(f))
open(path, "w").write("\n".join(out) + "\n")
