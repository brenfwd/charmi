"""8zb items 4a.7 / 4a.8 (split-checker, D-1376): a sema function whose only use of `ck: &Checker` / `&mut Checker`
(or `bc: &mut BodyChecker`) is one owner (`ck.hir`, `ck.ts`, `bc.exits`, ...) takes that owner instead:
`fn f(ck: &mut Checker, e: ExprId) { ck.hir.x(e) }` becomes `fn f(h: &mut Hir, e: ExprId) { h.x(e) }`, and its calls
pass `&mut ck.hir` (`&ck.hir` for a `&Checker`).  Repeated to a fixpoint: a caller whose only use of `ck` was
`&mut ck.hir` is narrowed in the next round.

Calls are found as sema_drop_unused_param.py finds them (by name and arity); a function is left alone when a call
passes something other than a plain name for `ck`, or when the owner's parameter name is already used in it.  List a
function the compiler rejects narrowed in sema_narrow_owner.exclude (`file:name`).  Re-runnable.

    uv run python tools/codemods/sema_narrow_owner.py RECEIVER OWNER

RECEIVER is `ck` or `bc`, OWNER a key of its OWNERS; prints one line per round and the functions changed."""
import pathlib
import re
import sys

sys.path.insert(0, str(pathlib.Path(__file__).parent))
from sema_drop_unused_param import Fn, arities, call_sites, read_sources, scan, split_top  # noqa: E402

EXCLUDE = pathlib.Path(__file__).with_suffix(".exclude")
# The receiver parameter -> its type, and its owner fields -> (the parameter's name, its type, the import that names
# the type).
OWNERS: dict[str, tuple[str, dict[str, tuple[str, str, str]]]] = {
    "ck": ("Checker", {
        "hir": ("h", "Hir", "import hir.Hir"),
        "ts": ("ts", "Types", "import types.Types"),
        "ds": ("ds", "Diagnostics", "import diagnostics.Diagnostics"),
        "ast": ("ar", "Ast", "import ast.Ast"),
        "res": ("res", "Resolve", "import resolve.Resolve"),
    }),
    "bc": ("BodyChecker", {
        "v": ("vars", "BodyVars", "import sema.body.BodyVars"),
        "ct": ("region", "CtRegion", "import sema.body.CtRegion"),
        "exits": ("exits", "BodyExits", "import sema.body.BodyExits"),
        "places": ("places", "BodyPlaces", "import sema.body.BodyPlaces"),
        "results": ("results", "BodyResults", "import sema.body.BodyResults"),
        "pats": ("pats", "BodyPats", "import sema.body.BodyPats"),
        "closure": ("closure", "BodyClosure", "import sema.body.BodyClosure"),
        "scopes": ("scopes", "BodyScopes", "import sema.body.BodyScopes"),
    }),
}


def only_owner(field: str, param: str):
    """`wanted` for `scan`: every use of `ck` in the body is `ck.FIELD`, and PARAM names nothing else there."""
    def wanted(name: str, body: str) -> bool:
        uses = len(re.findall(rf"\b{name}\b", body))
        owner_uses = len(re.findall(rf"\b{name}\.{field}\b(?!\s*\()", body))
        return uses > 0 and uses == owner_uses and not re.search(rf"(?<!\.)\b{param}\b", body)
    return wanted


def owner_uses(src: str, body: tuple[int, int], receiver: str, field: str, param: str) -> list[tuple[int, int, str]]:
    """The edits that make each `RECEIVER.FIELD` in the body PARAM; `&ck.FIELD` / `&mut ck.FIELD` (a borrow of the
    whole owner, not of a part: `&mut bc.closure.topic` keeps its `&mut`) become PARAM itself."""
    b0, b1 = body
    whole = rf"&\s*(mut\s+)?\b{receiver}\.{field}\b(?!\s*[.\[])"
    return [(b0 + m.start(), b0 + m.end(), param)
            for m in re.finditer(rf"{whole}|\b{receiver}\.{field}\b", src[b0:b1 + 1])]


def add_import(src: str, line: str) -> str:
    """`src` with the import `line`, in sorted place among its imports."""
    if re.search(rf"^{re.escape(line)}$", src, re.M):
        return src
    imports = list(re.finditer(r"^import [\w.]+\n", src, re.M))
    for m in imports:
        if m.group(0).rstrip() > line:
            return src[:m.start()] + line + "\n" + src[m.start():]
    end = imports[-1].end() if imports else 0
    return src[:end] + line + "\n" + src[end:]


def one_round(receiver: str, field: str, excluded: set[str]) -> list[str]:
    receiver_type, fields = OWNERS[receiver]
    param, type_, import_line = fields[field]
    files = read_sources()
    targets = scan(files, receiver, receiver_type, excluded, only_owner(field, param))
    shapes = arities(files)
    by_name: dict[str, list[Fn]] = {}
    for f in targets:
        by_name.setdefault(f.name, []).append(f)
    # file -> [(start, end, replacement)]
    edits: dict[pathlib.Path, list[tuple[int, int, str]]] = {}
    changed = []
    for fname, fs in by_name.items():
        f = fs[0]
        src, masked = files[f.path]
        p_items = split_top(masked, f.params[0] + 1, f.params[1])
        if f.is_method or re.search(rf"(?<!\.)\b{param}\b", masked[f.params[0]:f.body[0]]):
            continue
        sites = call_sites(files, fs, shapes)
        if sites is None:
            continue
        if any(not re.fullmatch(r"[A-Za-z_]\w*", files[path][0][a:b]) for path, args, i in sites for a, b in [args[i]]):
            continue
        a, b = p_items[f.index]
        mut = "mut " if re.search(r"&\s*mut\b", src[a:b]) else ""
        for path, args, i in sites:
            s, e = args[i]
            edits.setdefault(path, []).append((s, e, f"&{mut}{files[path][0][s:e]}.{field}"))
        edits.setdefault(f.path, []).append((a, b, f"{param}: &{mut}{type_}"))
        edits[f.path].extend(owner_uses(src, f.body, receiver, field, param))
        changed.append(f"{f.path}:{fname}")
    for path, spans in edits.items():
        src = files[path][0]
        for s, e, text in sorted(set(spans), reverse=True):
            src = src[:s] + text + src[e:]
        if any(c.startswith(f"{path}:") for c in changed):
            src = add_import(src, import_line)
        path.write_text(src)
    return changed


def main(argv: list[str]) -> None:
    receiver, field = argv
    excluded = set(EXCLUDE.read_text().split()) if EXCLUDE.exists() else set()
    total = 0
    for round_ in range(1, 20):
        changed = one_round(receiver, field, excluded)
        if not changed:
            break
        total += len(changed)
        print(f"round {round_}: {len(changed)} functions take `{OWNERS[receiver][1][field][0]}` for `{receiver}`")
        for c in changed:
            print("  ", c)
    print(f"total {total}")


if __name__ == "__main__":
    main(sys.argv[1:])
