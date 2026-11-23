"""Usage: split.py PARENT.charmi BATCH.tsv [--no-forward]

One split step: `charmc move --no-verify --batch`, re-attach the stranded `//` comments, give every
declaration the visibility it had before the move (the move makes shared items `pub`, and a `pub` generic
fn gets the linear pre-check), then loop on `./x check`, making a name the check calls private to a module
`pub(package)`.  A name that was `pub` in PARENT at HEAD and moved gets a forwarder in PARENT
(forward.py).  Prints what is left for the hand."""
import os, re, subprocess, sys

D = "tools/codemods/r-split-5"
CHARMC = os.path.expanduser("~/.cache/charmi-ci/charmc-O2/latest/charmc")
DECL = r"(?:comptime |inline |unsafe )*(?:fn|const|var|type)"
parent, batch = sys.argv[1], sys.argv[2]
rows = [l.rstrip("\n").split("\t") for l in open(batch) if l.strip() and not l.startswith("#")]
dests = sorted({d for _, d in rows})
moved = {}
for decl, dest in rows:
    moved.setdefault(decl.split(":")[0], {})[decl.split(":")[1]] = dest

def run(cmd, **kw):
    return subprocess.run(cmd, capture_output=True, text=True, **kw)

def head(path):
    return run(["git", "show", f"HEAD:{path}"]).stdout

for d in dests:
    if not os.path.exists(d):
        os.makedirs(os.path.dirname(d), exist_ok=True)
        open(d, "w").write("// " + d[:-8].replace("/", ".") + "\n")
if "--resume" not in sys.argv:
    r = run(["./x", "run", "--", CHARMC, "move", "--no-verify", "--batch", batch, "std"])
    print(r.stdout.strip().splitlines()[-1:] or r.stderr[-400:])
    if r.returncode:
        print(r.stdout[-600:], r.stderr[-600:]); sys.exit(1)
    run(["python3", f"{D}/reattach.py", batch])

def vis_of(path):
    pub, pkg = set(), set()
    for l in head(path).split("\n"):
        m = re.match(rf"(pub(?:\(package\))? )?{DECL} (\w+)", l)
        if m:
            (pub if m.group(1) == "pub " else pkg if m.group(1) else set()).add(m.group(2))
    return pub, pkg

orig = {src: vis_of(src) for src in moved}
allpub = set().union(*(p for p, _ in orig.values()))
allpkg = set().union(*(k for _, k in orig.values()))

def fix_visibility(path):
    out = []
    for l in open(path).read().split("\n"):
        l = l.replace("pub pub(package) ", "pub(package) ")
        if l.startswith("pub @"):
            l = l[4:]  # the move put `pub` on an attribute line
        m = re.match(rf"pub (?={DECL} (\w+))", l)
        if m and m.group(1) not in allpub:
            l = ("pub(package) " if m.group(1) in allpkg else "") + l[4:]
        out.append(l)
    open(path, "w").write("\n".join(out))

for f in [parent] + dests:
    fix_visibility(f)

def promote(path, name):
    t = open(path).read()
    t2 = re.sub(rf"^((?:comptime |inline |unsafe )*(?:fn|const|var|type) {re.escape(name)}\b)", r"pub(package) \1", t, count=1, flags=re.M)
    if t2 == t:
        return False
    open(path, "w").write(t2)
    return True

def module_file(mod):
    return mod.replace(".", "/") + ".charmi"

for _ in range(12):
    r = run(["./x", "check", parent] + dests)
    errs = re.findall(r"`(\w+)` is private to module `([\w.]+)`", r.stdout)
    fixed = False
    for name, mod in sorted(set(errs)):
        fixed |= promote(module_file(mod), name)
    if not fixed:
        break
print("remaining:"); print("\n".join(sorted({l for l in r.stdout.splitlines() if " is private" not in l or True})[:30]))
touched = run(["git", "diff", "--name-only", "--", "std"]).stdout.split()
sibling_dir = parent[:-len('.charmi')] + '/'
other = [f for f in touched if f not in [parent] + dests and not f.startswith(sibling_dir)]
if other:
    run(["git", "checkout", "--"] + other)
    print("reverted users (the parent's forwarders keep their names working):", other)
fw = [(src, dest, n) for src, ns in moved.items() for n, dest in ns.items() if n in orig[src][0] or n in orig[src][1]]
if "--no-forward" not in sys.argv and fw:
    for dest in sorted({d for _, d, _ in fw}):
        names = [n for _, d, n in fw if d == dest]
        r = run(["python3", f"{D}/forward.py", parent, dest] + names)
        print("forward", dest, names, r.stderr[-300:])
