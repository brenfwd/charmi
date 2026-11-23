"""After `charmc move`: code moved into a new module that spells a module path in full (`sema.core.f(..)`)
needs that module imported there (the source file had the import).  Adds `import <module>` for each such path."""
import glob, os, re, subprocess

new = subprocess.run(["git", "ls-files", "--others", "--exclude-standard", "charmc/src"], capture_output=True, text=True).stdout.split()
PATH = re.compile(r"(?<![\w.\"])((?:sema|support|frontend|middle|backend|checkers|build|tools|diagnostics)(?:\.[a-z_][a-z0-9_]*)*)\.[A-Za-z_]\w*")
for f in new:
    if not f.endswith(".charmi"):
        continue
    lines = open(f).read().split("\n")
    need = []
    for l in lines:
        code = l.split("//")[0]
        if code.startswith("import "):
            continue
        for m in PATH.finditer(code):
            parts = m.group(1).split(".")
            while parts and not os.path.exists("charmc/src/" + "/".join(parts) + ".charmi"):
                parts.pop()
            mod = ".".join(parts)
            if parts and mod not in need and f"import {mod}" not in lines:
                need.append(mod)
    if need:
        at = max(i for i, l in enumerate(lines) if l.startswith("import ")) + 1 if any(l.startswith("import ") for l in lines) else 1
        lines[at:at] = [f"import {m}" for m in need]
        open(f, "w").write("\n".join(lines))
        print(f, need)
