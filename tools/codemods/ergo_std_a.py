"""ergo-std-a: std API renames of decision ergo-scan-2 (part A).  Re-runnable; run over the tracked tree:
uv run python tools/codemods/ergo_std_a.py [FILE...]   (no FILE: every tracked .charmi/.md/.py except the
decision log and the checklists).  Prints one line per changed file.

* `fs.read_file(path, alloc)` -> `fs.read_file(alloc, path)`  (the method call with exactly two arguments).
* `json.parse(alloc, text, json.ParseOptions.default())` -> `json.parse(alloc, text)`; with other options
  -> `json.parse_with(alloc, text, opts)`; `parse_default(alloc, text)` -> `parse(alloc, text)`.
  (`parse` called without a `json.` prefix is rewritten only inside std/json.charmi, where it is std.json's.)
* `d.secs()` -> `d.as_secs()` on a Duration."""
import re
import subprocess
import sys

SKIP = ("docs/decisions.md", "docs/checklists/", "docs/decisions/", "tools/codemods/")


def split_args(text: str, open_at: int):
    """(args, close_at) of the call whose `(` is at `open_at`: top-level comma-separated pieces, raw."""
    depth = 0
    pieces, start = [], open_at + 1
    i = open_at
    in_str = False
    while i < len(text):
        c = text[i]
        if in_str:
            if c == "\\":
                i += 1
            elif c == '"':
                in_str = False
        elif c == '"':
            in_str = True
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
            if depth == 0:
                pieces.append(text[start:i])
                return pieces, i
        elif c == "," and depth == 1:
            pieces.append(text[start:i])
            start = i + 1
        i += 1
    return None, -1


def rewrite_calls(text: str, pattern: re.Pattern, fix) -> tuple[str, int]:
    """Apply `fix(callee, args) -> (callee, args text) | None` to each call matched by `pattern` (ends at `(`)."""
    out, pos, n = [], 0, 0
    for m in pattern.finditer(text):
        if m.start() < pos:
            continue
        args, close = split_args(text, m.end() - 1)
        if args is None:
            continue
        new = fix(m.group(0)[:-1], args)
        if new is None:
            continue
        out.append(text[pos:m.start()])
        out.append(new[0] + "(" + new[1])
        pos = close
        n += 1
    out.append(text[pos:])
    return "".join(out), n


def swap_read_file(callee, args):
    if len(args) != 2 or any(not a.strip() or "\n" in a for a in args):
        return None
    return callee, f"{args[1].strip()}, {args[0].strip()}"


DEFAULT_OPTS = re.compile(r"^\s*(json\.)?ParseOptions\.default\(\)\s*$")


def fix_parse(callee, args):
    """Two- and three-argument forms: default options drop, others go to `parse_with` (a trailing comma kept)."""
    tail = ""
    if len(args) == 4 and not args[3].strip():
        tail, args = "," + args[3], args[:3]
    if len(args) != 3:
        return None
    if DEFAULT_OPTS.match(args[2]):
        return callee, f"{args[0]},{args[1]}{tail}"
    return callee.replace("parse", "parse_with"), ",".join(args) + tail


def rewrite(path: str, text: str) -> tuple[str, int]:
    text, n = rewrite_calls(text, re.compile(r"\.read_file\("), swap_read_file)
    text, k = rewrite_calls(text, re.compile(r"\bjson\.parse\("), fix_parse)
    n += k
    if path == "std/json.charmi":
        text, k = rewrite_calls(text, re.compile(r"(?<![.\w])parse\("), fix_parse)
        n += k
        text = text.replace("parse_default(", "parse(")
    text, k = re.subn(r"\.secs\(\)", ".as_secs()", text)
    return text, n + k


def main() -> None:
    files = sys.argv[1:]
    if not files:
        out = subprocess.run(["git", "ls-files", "*.charmi", "*.md", "*.py"], capture_output=True, text=True, check=True)
        files = [f for f in out.stdout.split("\n") if f and not f.startswith(SKIP)]
    for f in files:
        try:
            text = open(f).read()
        except OSError:
            continue
        new, n = rewrite(f, text)
        if new != text:
            open(f, "w").write(new)
            print(f"{f}: {n}")


main()
