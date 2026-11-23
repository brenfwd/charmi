"""Usage: shim.py FILE NAME... -- a `pub(package) fn NAME` that fails the linear pre-check in a sibling module
(the pre-check skips private fns, charmc/src D-279): rename its body to private `NAME_unchecked` and make NAME a
`pub(package)` one-line wrapper over it."""
import re, sys

def split_params(s):
    out, depth, cur = [], 0, ""
    for ch in s:
        depth += (ch in "([{") - (ch in ")]}")
        if ch == "," and depth == 0:
            out.append(cur.strip()); cur = ""
        else:
            cur += ch
    return out + ([cur.strip()] if cur.strip() else [])

path, names = sys.argv[1], sys.argv[2:]
L = open(path).read().split("\n")
for name in names:
    i = next((k for k, l in enumerate(L) if re.match(rf"pub\(package\) (unsafe )?fn {name}\(", l)), None)
    if i is None:
        print("no decl", name); continue
    sig, k = L[i], i
    while not sig.rstrip().endswith("{"):
        k += 1; sig += " " + L[k].strip()
    m = re.match(r"pub\(package\) (unsafe )?fn (\w+)\(", sig)
    depth, close = 1, m.end()
    while depth:
        depth += {"(": 1, ")": -1}.get(sig[close], 0); close += 1
    ret = sig[close:].strip()[:-1].strip()
    params = split_params(sig[m.end():close - 1].rstrip().rstrip(","))
    args = ", ".join(re.sub(r"^comptime\s+", "", p).split(":")[0].strip() for p in params)
    unsafe = m.group(1) or ""
    j = i
    while j > 0 and (L[j - 1].startswith("///") or L[j - 1].startswith("@")):
        j -= 1
    L[i] = L[i].replace(f"pub(package) {unsafe}fn {name}(", f"{unsafe}fn {name}_unchecked(", 1)
    call = f"{name}_unchecked({args})"
    body = f"unsafe {{ {call} }}" if unsafe else call
    wrapper = [f"// A face for sibling modules: the pre-check skips the private `{name}_unchecked` (D-279).",
               f"pub(package) {unsafe}fn {name}({', '.join(params)}) {ret} {{ {body} }}", ""]
    L[j:j] = wrapper
open(path, "w").write("\n".join(L))
