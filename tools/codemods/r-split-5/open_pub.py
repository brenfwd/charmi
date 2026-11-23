"""Usage: open_pub.py FILE NAME... -- make top-level struct NAME and its private fields and methods `pub`: a
type that comptime code instantiated in a user package reads (`pub(package)` is not visible there)."""
import re, sys
path, names = sys.argv[1], set(sys.argv[2:])
out, inside = [], False
for line in open(path).read().split("\n"):
    m = re.match(r"(?:pub(?:\(package\))? )?const (\w+)\b.*=.*\b(?:struct|enum|union)\b.*\{\s*$", line)
    if m:
        inside = m.group(1) in names
        if inside:
            line = re.sub(r"^(?:pub(?:\(package\))? )?const", "pub const", line)
    elif inside and re.match(r"\S", line):
        inside = False
    elif inside:
        mm = re.match(r"^(    )((?:mut )?(?:fn |unsafe fn |comptime fn )?)(\w+)\b(.*)$", line)
        if mm and not line.lstrip().startswith(("//", "@", "pub", "}")) and re.match(r"    (?:\w+:|fn |unsafe fn |comptime fn )", line):
            line = "    pub " + line[4:]
    out.append(line)
open(path, "w").write("\n".join(out))
