"""Usage: narrow.py FILE NAME... -- make the module's top-level `pub X` of each NAME `pub(package) X`
(charmc move makes a moved-and-shared private item pub; split modules keep it internal)."""
import re, sys
path, names = sys.argv[1], set(sys.argv[2:])
out = []
for line in open(path).read().split("\n"):
    m = re.match(r"pub (?:comptime |inline )?(?:fn|const|var|type) (\w+)", line)
    if m and m.group(1) in names:
        line = "pub(package) " + line[4:]
    out.append(line)
open(path, "w").write("\n".join(out))
