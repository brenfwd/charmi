"""Usage: demote_members.py -- members (indented `pub` lines) of std files that HEAD had without `pub`
(plain or `pub(package)`) become `pub(package)`: a split needs a member visible to sibling modules, never to
users (a user must not forge a `DrainOf`; tests/reject/n_collections_forged.charmi)."""
import glob, re, subprocess
IND = re.compile(r"^(\s+)(pub\(package\) |pub )?(.*)$")
n = 0
for f in glob.glob("std/**/*.charmi", recursive=True):
    try:
        head = subprocess.check_output(["git", "show", f"HEAD:{f}"], text=True, stderr=subprocess.DEVNULL)
    except subprocess.CalledProcessError:
        continue
    kinds = {}
    for l in head.split("\n"):
        m = IND.match(l)
        if m and m.group(3):
            kinds.setdefault((m.group(1), m.group(3)), set()).add(m.group(2) or "")
    lines = open(f).read().split("\n")
    for i, l in enumerate(lines):
        m = IND.match(l)
        if m and m.group(2) == "pub " and m.group(3):
            k = kinds.get((m.group(1), m.group(3)))
            if k and "pub " not in k:
                lines[i] = f"{m.group(1)}pub(package) {m.group(3)}"; n += 1
    open(f, "w").write("\n".join(lines))
print("demoted", n)
