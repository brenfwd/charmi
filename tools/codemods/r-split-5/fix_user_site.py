"""Usage: fix_user_site.py LOG... -- read N0101 / N0102 privacy errors a user program got from a split std type
(`std.pipe.framers.Switch(Xor).put` is private; `cannot construct std.sync.channels.Consumer(u64)`: fields
`ch`, `live` are private) and make those members `pub(package)` in the module that defines the type: generic std code
of a sibling module is only checked when a program instantiates it.  Prints what it opened."""
import re, sys, os
todo = {}
for log in sys.argv[1:]:
    for line in open(log).read().split("\n"):
        m = re.search(r"error\[N0101\]: `(std(?:\.\w+)+?)(?:\([^`]*\))?\.(\w+)` is private to the module", line)
        if m:
            todo.setdefault(m.group(1), set()).add(m.group(2)); continue
        m = re.search(r"error\[N0102\]: cannot construct `(std(?:\.\w+)+?)(?:\([^`]*\))?` outside its module: fields? (.*) (?:is|are) private", line)
        if m:
            todo.setdefault(m.group(1), set()).update(re.findall(r"`(\w+)`", m.group(2))); continue
        m = re.search(r"error\[N0102\]: field `(\w+)` of `(std(?:\.\w+)+?)(?:\([^`]*\))?` is private", line)
        if m:
            todo.setdefault(m.group(2), set()).add(m.group(1))
for path_type, members in sorted(todo.items()):
    parts = path_type.split(".")
    typ = parts[-1]
    f = "/".join(parts[:-1]) + ".charmi"
    if not os.path.exists(f):
        print("no file", f, typ, members); continue
    lines = open(f).read().split("\n")
    start = next((i for i, l in enumerate(lines) if re.match(rf"(?:pub(?:\(package\))? )?(?:const|fn) {typ}\b", l)), None)
    if start is None:
        print("no type", f, typ); continue
    end = next((i for i in range(start + 1, len(lines)) if re.match(r"\S", lines[i]) and not lines[i].startswith("}")), len(lines))
    left = set(members)
    for i in range(start, end):
        for mem in sorted(left):
            m = re.match(rf"^(\s+)((?:(?:mut|unsafe|comptime) )*(?:fn )?{mem}\b[(:].*)$", lines[i])
            if m and not re.match(r"\s*pub", lines[i]):
                lines[i] = m.group(1) + "pub(package) " + m.group(2); left.discard(mem)
    open(f, "w").write("\n".join(lines))
    print("opened", f, typ, sorted(members - left), "left", sorted(left))
