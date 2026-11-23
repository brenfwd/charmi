"""Usage: privatize.py FILE KEEP... -- drop `pub ` from every top-level pub item of FILE except the KEEP names
(charmc move makes an item that stayed behind and moved declarations share pub; a private item keeps
the linear pre-check off its body)."""
import re, sys
path, keep = sys.argv[1], set(sys.argv[2:])
out = []
for line in open(path).read().split("\n"):
    m = re.match(r"pub (?:comptime |inline )?(?:fn|const|var|type) (\w+)", line)
    if m and m.group(1) not in keep:
        line = line[4:]
    out.append(line)
open(path, "w").write("\n".join(out))
