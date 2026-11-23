"""Usage: open_members.py FILE [--mut] NAME... -- give the private fields and methods of each top-level type
NAME (a `const X = struct {..}` or a `fn X(..) type` returning one) `pub(package)`, for a type whose users
moved to sibling modules.  --mut: fields become `pub(package) mut` (other modules assign them)."""
import re, sys
args = [a for a in sys.argv[1:] if a != "--mut"]
mut = "mut " if "--mut" in sys.argv else ""
path, names = args[0], set(args[1:])
BODY = re.compile(r"^(\s*)(?:return )?(?:@\w+(?:\([^)]*\))? )*(?:pub )?(?:destructure )?(?:linear )?(?:struct|enum|union)\b.*\{\s*$")
out, inside, indent = [], False, None
for line in open(path).read().split("\n"):
    if re.match(r"\S", line):
        m = re.match(r"(?:pub(?:\(package\))? )?(?:const|fn) (\w+)\b", line)
        inside, indent = bool(m and m.group(1) in names), None
        if inside and re.search(r"\b(?:struct|enum|union)\b[^{]*\{\s*$", line):
            indent = 4  # `const X = struct {` at column 0
    elif inside:
        if indent is None and (b := BODY.match(line)):
            indent = len(b.group(1)) + 4
        elif indent is not None:
            pad = " " * indent
            if line.startswith(pad) and not line[indent:indent + 1].isspace() and not line[indent:].startswith(("pub", "//", "@", "}", ")")):
                mm = re.match(r"((?:unsafe )?fn |const [A-Za-z_]\w*|([a-z_]\w*): )", line[indent:])
                if mm:
                    line = pad + "pub(package) " + (mut if mm.group(2) else "") + line[indent:]
            elif mut and line.startswith(pad + "pub(package) ") and re.match(r"[a-z_]\w*: ", line[indent + 13:]):
                line = pad + "pub(package) mut " + line[indent + 13:]
    out.append(line)
open(path, "w").write("\n".join(out))
