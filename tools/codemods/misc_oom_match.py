"""EG6b: a hand-written `match ALLOC_CALL { Ok(_) => .., Err(_) => Err(Abort.Internal) }` -> `oom(ALLOC_CALL)` (value
position) or `oom(ALLOC_CALL)?` (statement with `return Err(..)`), `diagnostics.oom` imported when missing.  The
matched call must be an `AllocError!void`; a non-void call fails the type check (revert that site by hand).
Re-runnable; one or more files per invocation: uv run python tools/codemods/misc_oom_match.py FILE...
Prints one line per changed file."""
import re
import sys

VALUE_ARM = r"Ok\(_\) => Ok\(\),?"
STMT_ARM = r"Ok\(_\) => \{\},?"
ERR_VALUE = r"Err\(_\) => Err\(Abort\.Internal\),?"
ERR_STMT = r"Err\(_\) => return Err\(Abort\.Internal\),?"

ONE_LINE = re.compile(
    r"^(\s*)match (.+?) \{ (?:(" + VALUE_ARM + r") (" + ERR_VALUE + r")|(" + STMT_ARM + r") (" + ERR_STMT + r")) \}$"
)
MATCH_OPEN = re.compile(r"^(\s*)match (.+) \{$")
IMPORT = "import diagnostics.oom"
EXCLUDE_FILE = __file__.removesuffix(".py") + ".exclude"


def load_exclusions() -> set[tuple[str, str]]:
    """(path, matched expression) pairs whose call is not an `AllocError!void` (found by the type check)."""
    with open(EXCLUDE_FILE) as f:
        return {tuple(line.rstrip("\n").split("\t", 1)) for line in f if line.strip()}


def multi_line(lines: list[str], i: int, skip: set[str]):
    """(replacement line, lines consumed) for a four-line match at `i`, else None."""
    m = MATCH_OPEN.match(lines[i])
    if not m or i + 3 >= len(lines):
        return None
    indent, expr = m.group(1), m.group(2)
    ok, err, close = (s.strip() for s in lines[i + 1:i + 4])
    if close != "}" or expr in skip:
        return None
    if re.fullmatch(VALUE_ARM, ok) and re.fullmatch(ERR_VALUE, err):
        return f"{indent}oom({expr})", 4
    if re.fullmatch(STMT_ARM, ok) and re.fullmatch(ERR_STMT, err):
        return f"{indent}oom({expr})?", 4
    return None


def add_import(lines: list[str]) -> list[str]:
    if IMPORT in lines:
        return lines
    last = max((k for k, l in enumerate(lines) if l.startswith("import diagnostics.")), default=None)
    if last is None:
        return lines
    at = last + 1
    for k, l in enumerate(lines):
        if l.startswith("import diagnostics.") and l > IMPORT:
            at = k
            break
    return lines[:at] + [IMPORT] + lines[at:]


def rewrite(text: str, skip: set[str]) -> tuple[str, int]:
    lines = text.split("\n")
    out: list[str] = []
    n = 0
    i = 0
    while i < len(lines):
        line = lines[i]
        one = ONE_LINE.match(line)
        if one and one.group(2) not in skip:
            suffix = "" if one.group(3) else "?"
            out.append(f"{one.group(1)}oom({one.group(2)}){suffix}")
            n += 1
            i += 1
            continue
        multi = multi_line(lines, i, skip)
        if multi:
            out.append(multi[0])
            n += 1
            i += multi[1]
            continue
        out.append(line)
        i += 1
    if n:
        out = add_import(out)
    return "\n".join(out), n


def main(paths: list[str]) -> None:
    excluded = load_exclusions()
    for path in paths:
        with open(path) as f:
            text = f.read()
        new, n = rewrite(text, {e for p, e in excluded if p == path})
        if n:
            with open(path, "w") as f:
                f.write(new)
            print(f"{path}: {n}")


if __name__ == "__main__":
    main(sys.argv[1:])
