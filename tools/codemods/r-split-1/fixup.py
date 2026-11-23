"""After the r-split-1 batches: repair what `charmc move` leaves.

1. `pub @attr(..)` before `fn` (private attributed decl made pub): the attribute goes first.
2. A moved text that spells a full path (`sema.core.is_err`) needs the module's `import sema.core`.
Run with the new module files as arguments (default: the ones listed in the batches)."""
import glob, re, sys, os

root = os.path.join(os.path.dirname(__file__), "..", "..", "..")
os.chdir(root)
dests = set()
for tsv in glob.glob("tools/codemods/r-split-1/*.tsv"):
    for line in open(tsv):
        if "\t" in line:
            dests.add(line.rstrip("\n").split("\t")[1])
for path in sorted(sys.argv[1:] or dests):
    text = open(path).read()
    new = re.sub(r"^pub (@[^\n]*)\n(fn )", r"\1\npub \2", text, flags=re.M)
    body = "\n".join(l for l in new.split("\n") if not l.startswith("import "))
    have = set(re.findall(r"^import (sema\.\w+)\s*$", new, flags=re.M))
    need = sorted(m for m in set(re.findall(r"(?<![\w.])(sema\.\w+)\.\w+", body)) - have if os.path.exists("charmc/src/" + m.replace(".", "/") + ".charmi"))
    if need:
        new = new.replace("\nimport ", "\n" + "".join(f"import {m}\n" for m in need) + "import ", 1)
    if new != text:
        open(path, "w").write(new)
        print("fixed", path, need)

# 3. A wrapper that shares its name with the moved item it calls (`hir.expr_children` -> bare `expr_children`
# would call itself): keep the call qualified.
MANUAL = [
    ("charmc/src/middle/lower.charmi", "import sema.hir_walk.expr_children", "import sema.hir_walk"),
    ("charmc/src/middle/lower.charmi", "\n    expr_children(h, e, out)\n}", "\n    hir_walk.expr_children(h, e, out)\n}"),
    ("charmc/src/sema/paths.charmi", "import sema.hir_walk.is_place", "import sema.hir_walk"),
    ("charmc/src/sema/paths.charmi", "{ is_place(&ck.hir, &ck.ts, h) }", "{ hir_walk.is_place(&ck.hir, &ck.ts, h) }"),
    # A method of a moved struct used from another new module (hir_fields) is not made pub by the tool.
    ("charmc/src/sema/hir_dump.charmi", "    fn pending(self: &mut Self, what: PendKind)", "    pub fn pending(self: &mut Self, what: PendKind)"),
]
# 4. A newer `charmc move` makes a used private item `pub(package)`; charmc/src spells it `pub` (as the seed and
# tools/style_lint.py's declaration reader expect).
for path in glob.glob("charmc/src/**/*.charmi", recursive=True):
    text = open(path).read()
    new = re.sub(r"^( *)pub\(package\) ", r"\1pub ", text, flags=re.M)
    if new != text:
        open(path, "w").write(new)
        print("pub", path)

for path, old, new in MANUAL:
    text = open(path).read()
    if old in text:
        open(path, "w").write(text.replace(old, new, 1))
        print("fixed", path)
