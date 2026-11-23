# Usage: ./x py tools/codemods/r-split-5/mkbatch.py OUT.tsv SRC.charmi START END DEST.charmi [SKIP_NAME...]
# Appends `SRC:NAME<TAB>DEST` for every named top-level declaration of SRC that starts in lines START..END.
out, src, a, b, dest, *skip = ARGS
a, b = int(a), int(b)
rows = []
for s, e, text in outline(src):
    if not (a <= s <= b) or lines(src)[s - 1][:1] in " \t":
        continue
    m = re.match(r"(?:pub(?:\(package\))? )?(?:unsafe |comptime |inline |extern \"c\" )*(?:fn|const|var|type) (\w+)", text)
    if not m or m.group(1) in skip:
        continue
    rows.append(f"{src}:{m.group(1)}\t{dest}\n")
import os
prev = open(out).read() if os.path.exists(out) else ""
write(out, prev + "".join(rows))
print(len(rows), "declarations")
