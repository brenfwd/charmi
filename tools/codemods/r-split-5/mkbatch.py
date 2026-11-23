# Usage: ./x py tools/codemods/r-split-5/mkbatch.py OUT.tsv SRC.charmi START END DEST.charmi [SKIP_NAME...]
# Appends `SRC:NAME<TAB>DEST` for every top-level fn/const of SRC declared in lines START..END
# (a name already in OUT is skipped, so the script can be rerun after the file changed).
import os
out, src, a, b, dest, *skip = ARGS
a, b = int(a), int(b)
prev = read(out) if os.path.exists(out) else ""
rows = []
for n, line in enumerate(lines(src), 1):
    if not a <= n <= b:
        continue
    m = re.match(r"(?:pub(?:\(package\))? )?(?:unsafe |comptime |inline )*(?:fn|const|var|type) (\w+)", line)
    if m and m.group(1) not in skip and f"{src}:{m.group(1)}\t" not in prev:
        rows.append(f"{src}:{m.group(1)}\t{dest}\n")
write(out, prev + "".join(rows))
print(len(rows), "declarations")
