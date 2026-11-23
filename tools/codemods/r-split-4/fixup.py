"""After the r-split-4 batches: repair what `charmc move` leaves.

1. `pub @attr(..)` before `fn` (private attributed decl made pub): the attribute goes first.
2. A newer `charmc move` makes a used private item `pub(package)`; charmc/src spells it `pub` (as the seed and
   tools/style_lint.py's declaration reader expect).
3. A moved text that spells a full path (`sema.run.Program`) needs the module's `import sema.run`.
4. MANUAL: the lane's hand fixes (docs/checklists/w23-r-split-4.md); visibility.py re-applies its `pub` / `pub mut`."""
import glob, os, re

os.chdir(os.path.join(os.path.dirname(__file__), "..", "..", ".."))
dests = set()
for tsv in glob.glob("tools/codemods/r-split-4/*.tsv"):
    for line in open(tsv):
        if "\t" in line and not line.startswith("#"):
            decl, dest = line.rstrip("\n").split("\t")
            dests.update((dest, decl.split(":")[0]))


def module_file(dotted):
    return "charmc/src/" + dotted.replace(".", "/") + ".charmi"


def full_path_imports(text):
    """The modules a code line names by full path (`a.b.name`) that `text` does not import."""
    code_lines = (re.sub(r"//.*|\"(?:[^\"\\]|\\.)*\"", "", l) for l in text.split("\n") if not l.startswith("import "))
    code = "\n".join(code_lines)
    have = set(re.findall(r"^import ([\w.]+)\s*$", text, flags=re.M))
    need = set()
    for path in re.findall(r"(?<![\w.])([a-z_]\w*(?:\.\w+)+)", code):
        parts = path.split(".")
        for n in range(len(parts) - 1, 1, -1):  # the longest prefix that is a module, followed by a name
            mod = ".".join(parts[:n])
            if os.path.exists(module_file(mod)):
                if mod not in have:
                    need.add(mod)
                break
    return sorted(need)


for path in glob.glob("charmc/src/**/*.charmi", recursive=True) + glob.glob("charmc/tests/**/*.charmi", recursive=True):
    text = open(path).read()
    new = re.sub(r"^pub (@[^\n]*)\n(fn )", r"\1\npub \2", text, flags=re.M)
    new = re.sub(r"^( *)pub\(package\) ", r"\1pub ", new, flags=re.M)
    need = full_path_imports(new) if path in dests else []
    if need:
        new = new.replace("\nimport ", "\n" + "".join(f"import {m}\n" for m in need) + "import ", 1)
    if new != text:
        open(path, "w").write(new)
        print("fixed", path, need)

INTO_REPORT = """
    /// The finished report; the rest of the collector is released.
    pub fn into_report(self: Self) Report {
        let Collector { ix, comments, report, .. } = self
        ix.deinit()
        comments.deinit()
        report
    }
}
"""
MANUAL = [
    # A linear struct is destructured only in its own module: `audit` takes the report through a method.
    (
        "charmc/src/tools/audit_collect.charmi",
        "        report.deinit()\n    }\n}\n",
        "        report.deinit()\n    }\n" + INTO_REPORT,
    ),
    (
        "charmc/src/tools/audit.charmi",
        "    let Collector { ix, comments, report, .. } = col\n    ix.deinit()\n    comments.deinit()\n",
        "    let report = col.into_report()\n",
    ),
    # One-line structs and members visibility.py cannot align: the fields and methods the new modules use.
    (
        "charmc/src/lsp/actions.charmi",
        "pub const LineEdit = struct { start: u32, end: u32, from: u32, to: u32 }",
        "pub const LineEdit = struct { pub start: u32, pub end: u32, pub from: u32, pub to: u32 }",
    ),
    ("charmc/src/lsp/actions.charmi", "    fn text(self: &Self, from: usize, to: usize)", "    pub fn text(self: &Self, from: usize, to: usize)"),
    (
        "charmc/src/fmt/plugins.charmi",
        "const Pat = struct { m: u32, first: u32, count: u32, sym: ?ast.Sym }",
        "const Pat = struct { m: u32, pub first: u32, pub count: u32, pub sym: ?ast.Sym }",
    ),
    (
        "charmc/src/fmt/plugins.charmi",
        "const Bind = struct { name: ast.Sym, from: u32, scope_start: u32, scope_end: u32, what: Binding }",
        "const Bind = struct { pub name: ast.Sym, pub from: u32, pub scope_start: u32, pub scope_end: u32, pub what: Binding }",
    ),
    (
        "charmc/src/fmt/plugins.charmi",
        "pub const Decl = struct { name: ast.Sym, start: u32, end: u32 }",
        "pub const Decl = struct { pub name: ast.Sym, pub start: u32, pub end: u32 }",
    ),
]
# `new_def` became `pub` with the split, so style-lint's c1-new-prefix now sees it: `init_def`, as on the lane.
for path in glob.glob("charmc/src/lsp/index*.charmi"):
    text = open(path).read()
    new = re.sub(r"\bnew_def\b", "init_def", text)
    if new != text:
        open(path, "w").write(new)
        print("renamed new_def", path)

for path, old, new in MANUAL:
    text = open(path).read()
    if old in text:
        open(path, "w").write(text.replace(old, new, 1))
        print("manual", path)
    else:
        print("MANUAL MISS", path, old[:60])
