"""Usage: prune_imports.py FILE... -- drop (non-pub) imports whose bound name the file never mentions again
(`import a.b.C` binds C; `import a.b as x` binds x)."""
import re, sys
for path in sys.argv[1:]:
    L = open(path).read().split("\n")
    body = "\n".join(l for l in L if not re.match(r"(pub )?import ", l))
    out = []
    for l in L:
        m = re.match(r"import ([\w.]+)(?: as (\w+))?$", l)
        if m:
            name = m.group(2) or m.group(1).split(".")[-1]
            if not re.search(rf"(?<![\w.]){re.escape(name)}\b", re.sub(r"//.*", "", body)):
                continue
        out.append(l)
    open(path, "w").write("\n".join(out))
