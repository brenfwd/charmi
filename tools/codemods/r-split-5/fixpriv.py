"""Usage: fixpriv.py FILE... -- loop: `./x check` the files; for each type named in a privacy error
(N0101/N0102) open its members with open_members.py (--mut) in the file of its module.  Prints what is left."""
import os, re, subprocess, sys
files = sys.argv[1:]
D = os.path.dirname(os.path.abspath(__file__))
for _ in range(8):
    out = subprocess.run(["./x", "check"] + files, capture_output=True, text=True).stdout
    want = {}
    for mod, typ in re.findall(r"`(std(?:\.\w+)+?)\.([A-Z]\w*)(?:[(.`][^`]*)?`(?: is private| outside| \(|)", "\n".join(l for l in out.splitlines() if re.search(r"N00[78]|private|cannot construct", l))):
        f = mod.replace(".", "/") + ".charmi"
        if os.path.exists(f):
            want.setdefault(f, set()).add(typ)
    for mod, fn in set(re.findall(r"`(std(?:\.\w+)+?)\.(\w+)` fails the linear pre-check", out)):
        f = mod.replace(".", "/") + ".charmi"
        if os.path.exists(f):
            subprocess.run(["python3", f"{D}/shim.py", f, fn])
            print("shim", f, fn)
            want.setdefault(f, set())
    for mod, typ in re.findall(r"cannot destructure linear type `(std(?:\.\w+)+?)\.([A-Z]\w*)", out):
        f = mod.replace(".", "/") + ".charmi"
        if os.path.exists(f):
            L = open(f).read().split("\n")
            for i, l in enumerate(L):
                if re.match(rf"(?:pub(?:\(package\))? )?(?:const|fn) {typ}\b", l):
                    for j in range(i, min(i + 4, len(L))):
                        if "destructure" not in L[j] and re.search(r"\blinear (struct|enum)\b", L[j]):
                            L[j] = re.sub(r"\blinear (struct|enum)\b", r"pub(package) destructure linear \1", L[j], count=1)
                            want.setdefault(f, set())
                            print("destructure", f, typ)
                            break
                    break
            open(f, "w").write("\n".join(L))
    if not want:
        break
    for f, ts in want.items():
        subprocess.run(["python3", f"{D}/open_members.py", f, "--mut"] + sorted(ts))
        print("opened", f, sorted(ts))
print("\n".join(out.splitlines()[:12]))
