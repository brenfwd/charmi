"""Usage: reattach.py BATCH.tsv
charmc move carries `///` and `@attr` lines but strands the plain `//` comment block above a moved
declaration in the source file.  For each moved declaration, take that block from the source at HEAD,
put it above the declaration in its new module and delete it from the source (exact text match)."""
import re, subprocess, sys

def decl_re(name):
    return re.compile(rf"^(pub(\(package\))? )?(comptime |inline )?(fn|const|var|type) {re.escape(name)}\b")

def comment_block(lines, i):
    """Plain `//` lines directly above the decl at i (past its `///` / `@` lines), and the index of the decl's first doc line."""
    j = i
    while j > 0 and (lines[j - 1].startswith("///") or lines[j - 1].startswith("@")):
        j -= 1
    k = j
    while k > 0 and lines[k - 1].startswith("//") and not lines[k - 1].startswith("///") \
            and not re.match(r"// --", lines[k - 1]):
        k -= 1
    return lines[k:j], j

def main():
    moves = [l.rstrip("\n").split("\t") for l in open(sys.argv[1]) if l.strip() and not l.startswith("#")]
    srcs = {}
    for decl, dest in moves:
        src, name = decl.split(":")
        if src not in srcs:
            srcs[src] = subprocess.run(["git", "show", f"HEAD:{src}"], capture_output=True, text=True, check=True).stdout.split("\n")
        orig = srcs[src]
        idx = next((i for i, l in enumerate(orig) if decl_re(name).match(l)), None)
        if idx is None:
            continue
        block, _ = comment_block(orig, idx)
        if not block:
            continue
        text = "\n".join(block) + "\n"
        s = open(src).read()
        if text in s:
            open(src, "w").write(s.replace(text, "", 1))
        d = open(dest).read().split("\n")
        di = next((i for i, l in enumerate(d) if decl_re(name).match(l)), None)
        if di is None:
            print("no decl in dest:", name)
            continue
        _, first = comment_block(d, di)
        if d[max(first - 1, 0)].startswith("//") and not d[first - 1].startswith("///"):
            continue
        d[first:first] = block
        open(dest, "w").write("\n".join(d))

main()
