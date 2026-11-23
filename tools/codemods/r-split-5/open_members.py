"""Usage: open_members.py FILE NAME... -- give the private fields and methods of each top-level struct/enum NAME
(its members at one indent level) `pub(package)`, for a type whose users moved to sibling modules."""
import re, sys
path, names = sys.argv[1], set(sys.argv[2:])
L = open(path).read().split("\n")
out, inside = [], False
for line in L:
    m = re.match(r"(?:pub(?:\(package\))? )?(?:const|fn) (\w+)\b.*[{]\s*$", line)
    if re.match(r"\S", line):
        inside = bool(m and m.group(1) in names)
    elif inside:
        mm = re.match(r"( {4}|\t)((?:unsafe )?fn |[a-z_]\w*: |const [A-Za-z_]\w*)", line)
        if mm and not line.lstrip().startswith(("pub", "//", "@")):
            line = mm.group(1) + "pub(package) " + line[len(mm.group(1)):]
    out.append(line)
open(path, "w").write("\n".join(out))
