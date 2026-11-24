"""Create each destination module of the r-split-4 batches (`charmc move` needs them to exist)."""
import glob, os

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
for tsv in sorted(glob.glob("tools/codemods/r-split-4/*.tsv")):
    for line in open(tsv):
        if "\t" in line and not line.startswith("#"):
            src, dest = line.rstrip("\n").split("\t")
            if not os.path.exists(dest):
                open(dest, "w").write(f"// {os.path.basename(dest)[:-7]}: split from {os.path.basename(src.split(':')[0])}.\n")
