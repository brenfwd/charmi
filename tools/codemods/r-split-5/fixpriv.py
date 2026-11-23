"""Usage: fixpriv.py FILE... -- loop: `./x check` the files; for each type named in a privacy error
(N007/N008) open its members with open_members.py (--mut) in the file of its module.  Prints what is left."""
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
    if not want:
        break
    for f, ts in want.items():
        subprocess.run(["python3", f"{D}/open_members.py", f, "--mut"] + sorted(ts))
        print("opened", f, sorted(ts))
print("\n".join(out.splitlines()[:12]))
