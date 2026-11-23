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
    i = next((k for k, l in enumerate(lines) if re.match(rf"pub(?:\(package\))? (?:comptime )?(?:unsafe )?(?:fn|const) {re.escape(name)}\b", l)), None)
    if i is None:
        print("not forwarded (not a fn/const):", name)
        continue
    first = lines[i]
    head = re.match(r"pub(\(package\))? (unsafe )?", first)
    vis = "pub(package) " if head.group(1) else "pub "
    unsafe = bool(head.group(2))
    j = i
    while j > 0 and (lines[j - 1].startswith("///") or lines[j - 1].startswith("@")):
        j -= 1
    docs = [l for l in lines[j:i] if l.startswith("///")]
    if re.match(r"pub(?:\(package\))? (?:unsafe )?fn ", first):
        sig, k = first, i
        while sig.count("(") > sig.count(")") or "{" not in sig[sig.rfind(")"):]:
            k += 1
            sig += " " + lines[k].strip()
        m = re.match(r"pub(?:\(package\))? (?:unsafe )?fn (\w+)\(", sig)
        depth, close = 1, m.end()
        while depth:
            depth += {"(": 1, ")": -1}.get(sig[close], 0)
            close += 1
        ret_text = sig[close:sig.index("{", close)].strip()
        params = split_params(sig[m.end():close - 1].rstrip().rstrip(",").strip())
        args = [re.sub(r"^comptime\s+", "", q).split(":")[0].strip() for q in params]
        call = f"{alias}.{name}({', '.join(args)})"
        sig_out = f"fn {name}({', '.join(params)}) {ret_text}"
        if unsafe:
            chunks.append("\n".join(docs + ["// SAFETY: forwards the caller's guarantee.", f"{vis}unsafe {sig_out} {{ unsafe {{ {call} }} }}"]))
        else:
            chunks.append("\n".join(docs + [f"{vis}{sig_out} {{ {call} }}"]))
    else:
        m = re.match(r"pub(?:\(package\))? const (\w+)(: [^=]+)? =", first)
        chunks.append("\n".join(docs + [f"{vis}const {name}{m.group(2) or ''} = {alias}.{name}"]))
    if not first.startswith("pub(package)"):
        lines[i] = "pub(package) " + first[4:]
open(sub_path, "w").write("\n".join(lines))
parent_lines = [l for l in parent_lines if l not in {f"import {modname}.{n}" for n in names}]
last_import = max(k for k, l in enumerate(parent_lines) if re.match(r"(pub )?import ", l))
imp = f"import {modname}"
if imp not in parent_lines:
    parent_lines.insert(last_import + 1, imp)
    last_import += 1
parent_lines[last_import + 1:last_import + 1] = ["", "\n\n".join(chunks)]
open(parent, "w").write("\n".join(parent_lines))
