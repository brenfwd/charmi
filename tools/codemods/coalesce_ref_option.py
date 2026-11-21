"""`let X = match &E { Some(v) => B, None => return|break|continue .. }` becomes `let X = B[v := (&E ?? exit)]`
(`??` through a reference to an option yields the reference), for the three-line and the one-line form, `&mut E` too,
B `v`, `*v` or `v.f..`.  Re-runnable.  Usage:  uv run python tools/codemods/coalesce_ref_option.py [FILE...]
(default: charmc/src and std)."""
import pathlib
import re
import sys

EXIT = r"(?:return|break|continue)\b[^\n{}]*?"
REF = r"(?P<e>&(?:mut )?[^\n{}]+?)"
MULTI = re.compile(
    r"^(?P<ind>[ ]*)let (?P<name>\w+) = match " + REF + r" \{\n"
    r"[ ]*Some\((?P<v>\w+)\) => (?P<b>[^\n{}]+?),\n"
    r"[ ]*None => (?P<x>" + EXIT + r"),\n[ ]*\}$", re.M)
SINGLE = re.compile(
    r"^(?P<ind>[ ]*)let (?P<name>\w+) = match " + REF + r" \{ Some\((?P<v>\w+)\) => (?P<b>[^\n{},]+?), "
    r"None => (?P<x>" + EXIT + r") \}$", re.M)


def rewrite(m: re.Match) -> str:
    v, body = m["v"], m["b"]
    opt = f"{m['e']} ?? {m['x']}"
    if body == v:
        new = opt
    elif body == f"*{v}":
        new = f"*({opt})"
    elif re.fullmatch(rf"{v}(\.\w+)+", body):
        new = f"({opt}){body[len(v):]}"
    else:
        return m[0]
    return f"{m['ind']}let {m['name']} = {new}"


def main(paths: list[str]) -> None:
    files = [pathlib.Path(p) for p in paths] or sorted(
        list(pathlib.Path("charmc/src").rglob("*.charmi")) + list(pathlib.Path("std").rglob("*.charmi")))
    for f in files:
        text = f.read_text()
        new = SINGLE.sub(rewrite, MULTI.sub(rewrite, text))
        if new != text:
            f.write_text(new)
            print(f"{f}: {sum(1 for a, b in zip(text.split(chr(10)), new.split(chr(10))) if a != b)} lines")


main(sys.argv[1:])
