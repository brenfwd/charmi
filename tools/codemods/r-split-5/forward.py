"""Usage: forward.py PARENT SUBMODULE NAME...
Add to PARENT the public face of each `pub` NAME that moved to SUBMODULE (a file): a `pub fn` that calls
the submodule's (comptime functions cannot be aliased with `const`), or `pub const NAME = sub.NAME`, with the
doc comment; plus `import <module of SUBMODULE>`.  The submodule's NAME is made `pub(package)`."""
import re, sys

def split_params(s):
    out, depth, cur = [], 0, ""
    for ch in s:
        if ch in "([{": depth += 1
        if ch in ")]}": depth -= 1
        if ch == "," and depth == 0:
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    if cur.strip():
        out.append(cur.strip())
    return out

parent, sub_path, names = sys.argv[1], sys.argv[2], sys.argv[3:]
modname = sub_path[:-len(".charmi")].replace("/", ".")
alias = modname.split(".")[-1]
lines = open(sub_path).read().split("\n")
parent_lines = open(parent).read().split("\n")
chunks = []
for name in names:
    i = next(k for k, l in enumerate(lines) if re.match(rf"pub (?:comptime )?(fn|const) {re.escape(name)}\b", l))
    j = i
    while j > 0 and (lines[j - 1].startswith("///") or lines[j - 1].startswith("@")):
        j -= 1
    docs = [l for l in lines[j:i] if l.startswith("///")]
    first = lines[i]
    if first.startswith("pub fn"):
        sig = first
        k = i
        while not sig.rstrip().endswith("{"):
            k += 1
            sig += " " + lines[k].strip()
        m = re.match(r"pub fn (\w+)\((.*)\)\s*(.*?)\s*\{$", sig)
        params = split_params(m.group(2).rstrip(",").strip())
        args = [re.sub(r"^comptime\s+", "", p).split(":")[0].strip() for p in params]
        ret = m.group(3)
        chunks.append("\n".join(docs + [f"pub fn {name}({', '.join(params)}) {ret} {{ {alias}.{name}({', '.join(args)}) }}"]))
    else:
        m = re.match(r"pub const (\w+)(: [^=]+)? =", first)
        ty = m.group(2) or ""
        chunks.append("\n".join(docs + [f"pub const {name}{ty} = {alias}.{name}"]))
    lines[i] = "pub(package) " + first[4:]
open(sub_path, "w").write("\n".join(lines))
last_import = max(k for k, l in enumerate(parent_lines) if re.match(r"(pub )?import ", l))
imp = f"import {modname}"
if imp not in parent_lines:
    parent_lines.insert(last_import + 1, imp)
    last_import += 1
parent_lines[last_import + 1:last_import + 1] = ["", "\n\n".join(chunks)]
open(parent, "w").write("\n".join(parent_lines))
