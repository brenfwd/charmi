"""After `charmc move --no-verify`: a moved declaration whose name a file also declares (or imports from elsewhere)
was imported by bare name, and the file's qualified uses (`types.is_linear(..)`) became bare ones, which is wrong.
Qualify those uses with the destination module (`types_kind.is_linear(..)`) and import the module instead.
Run from the repo root after the move; reads moves.tsv and `git diff HEAD`."""
import difflib, re, subprocess

IMPORT = re.compile(r"^import (sema\.(\w+))\.(\w+)$")
moved = {}  # (dest module, name) -> True
for row in open("tools/codemods/r-split-2/moves.tsv"):
    src, dest = row.rstrip("\n").split("\t")
    moved[(dest.rsplit("/", 1)[1][:-7], src.split(":")[1])] = True

def head_text(path):
    r = subprocess.run(["git", "show", f"HEAD:{path}"], capture_output=True, text=True)
    return r.stdout if r.returncode == 0 else None

changed = subprocess.run(["git", "diff", "HEAD", "--name-only", "--", "charmc", "std"], capture_output=True, text=True).stdout.split()
for path in changed:
    old = head_text(path)
    if old is None:
        continue
    cur = open(path).read()
    lines = cur.split("\n")
    added = [(i, IMPORT.match(l)) for i, l in enumerate(lines) if IMPORT.match(l) and l not in old.split("\n")]
    conflicts = []
    for i, m in added:
        dest, name = m.group(2), m.group(3)
        if (dest, name) not in moved:
            continue
        declared = re.search(rf"^(pub )?(fn|const|struct|enum) {name}\b", cur, re.M)
        imports = [l for l in lines if re.match(rf"^import [\w.]+\.{name}$", l)]
        if declared or len(imports) > 1:
            conflicts.append((i, dest, name))
    if not conflicts:
        continue
    body_old = [l for l in old.split("\n") if not l.startswith("import ")]
    keep = [i for i, l in enumerate(lines) if not l.startswith("import ")]
    body_new = [lines[i] for i in keep]
    sm = difflib.SequenceMatcher(None, body_old, body_new, autojunk=False)
    for tag, a0, a1, b0, b1 in sm.get_opcodes():
        if tag != "replace" or a1 - a0 != b1 - b0:
            continue
        for k in range(a1 - a0):
            o, n = body_old[a0 + k], body_new[b0 + k]
            for _, dest, name in conflicts:
                if re.search(rf"\b\w+\.{name}\b", o) and re.search(rf"(?<![.\w]){name}\b", n):
                    n = re.sub(rf"(?<![.\w])(?<!fn )(?<!const )(?<!struct )(?<!enum ){name}\b", f"{dest}.{name}", n)
            lines[keep[b0 + k]] = n
    for i, dest, name in conflicts:
        lines[i] = f"import sema.{dest}" if f"import sema.{dest}" not in lines else None
    lines = [l for l in lines if l is not None]
    open(path, "w").write("\n".join(lines))
    print(path, [n for _, _, n in conflicts])
