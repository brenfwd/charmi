"""method-macros-b (D-3060, D-3062): `io.println(&mut X, args..)` -> `X.println(args..)`, `io.print` likewise.

Phase A (default): only where `X` is a standard stream, which already has the `println` method macro: `env.stdout()`
/ `env.stderr()` themselves, a name the same file binds to one (`var out = env.stdout()`), or a parameter declared
`&mut io.Stdout` / `&mut io.Stderr` (passed as `io.println(out, ..)`).

`--all` (phase B, after the seed refresh that lets `io.Writer` carry the `println` / `print` method macros): every
writer, and also `fmt(args..).write_to(&mut X)` -> `X.print(args..)` / `.write_to(X)` with `X` a `&mut` parameter.

charmc/ and std/ are never rewritten in phase A (they must stay in the wasm seed's language, D-1953); `--count`
prints the sites per tree, phase-B ones included, without writing.  tests/reject is left alone (its files pin
diagnostics on the old spellings).

  uv run python tools/codemods/method_macros_println.py [--write] [--all] [--count] [PATH ...]  (default: examples tests)

Re-runnable after a rebase or merge."""
import pathlib
import re
import sys

CALL = re.compile(r"\bio\.(print|println)\(")
WRITE_TO = re.compile(r"\bfmt\(")
STREAM = re.compile(r"env\.std(out|err)\(\)")
PARAM_STREAM = re.compile(r"\b(\w+): &mut (?:io\.)?Std(?:out|err)\b")
BOUND_STREAM = re.compile(r"\b(?:let|var) (\w+)(?:: (?:io\.)?Std(?:out|err))? = env\.std(?:out|err)\(\)")
# Tests whose subject is the free `io.println` itself: kept on it; std.io, whose macros expand to `fmt(..).write_to`
# (a `w.print` there would expand into itself).
EXCLUDE = {"tests/run/println.charmi", "tests/run/fmt_width_user_local.charmi", "std/io.charmi"}
NAME = re.compile(r"[A-Za-z_]\w*(?:\.[A-Za-z_]\w*)*")


def close_paren(s: str, i: int) -> int:
    """Index of the `)` matching the `(` just before s[i], or -1."""
    depth = 1
    while i < len(s):
        c = s[i]
        if c == '"':
            i += 1
            while i < len(s) and s[i] != '"':
                i += 2 if s[i] == "\\" else 1
        elif c == "/" and s.startswith("//", i):
            nl = s.find("\n", i)
            i = len(s) if nl < 0 else nl
            continue
        elif c == "(":
            depth += 1
        elif c == ")":
            depth -= 1
            if depth == 0:
                return i
        i += 1
    return -1


def first_comma(s: str, start: int, end: int) -> int:
    """Index of the first top-level `,` in s[start:end], or -1."""
    depth = 0
    i = start
    while i < end:
        c = s[i]
        if c == '"':
            i += 1
            while i < end and s[i] != '"':
                i += 2 if s[i] == "\\" else 1
        elif c in "([{":
            depth += 1
        elif c in ")]}":
            depth -= 1
        elif c == "," and depth == 0:
            return i
        i += 1
    return -1


def receiver(writer: str, streams: set[str], params: set[str], every: bool) -> str | None:
    """The receiver `X` of `X.println(..)` for the writer argument `writer`, or None to leave the call."""
    w = writer.strip()
    if w.startswith("&mut "):
        x = w[len("&mut ") :].strip()
        if STREAM.fullmatch(x) or x in streams:
            return x
        if every and (NAME.fullmatch(x) or x.endswith("()")):
            return x
        return None
    if w in params:
        return w
    if every and NAME.fullmatch(w):
        return w
    return None


def rewrite(s: str, every: bool) -> tuple[str, int]:
    streams = set(BOUND_STREAM.findall(s))
    params = set(PARAM_STREAM.findall(s))
    out, pos, n = [], 0, 0
    for m in CALL.finditer(s):
        if m.start() < pos:
            continue
        end = close_paren(s, m.end())
        if end < 0:
            continue
        comma = first_comma(s, m.end(), end)
        if comma < 0:
            continue
        x = receiver(s[m.end() : comma], streams, params, every)
        if x is None:
            continue
        if x.endswith(")") and "\n" in s[m.end() : end]:
            continue  # the formatter would split `env.stdout().println(` into a chain over three lines
        rest = s[comma + 1 : end].lstrip(" ")
        out.append(s[pos : m.start()])
        out.append(f"{x}.{m.group(1)}({rest})")
        pos = end + 1
        n += 1
    out.append(s[pos:])
    s = "".join(out)
    if every:
        s, k = rewrite_write_to(s)
        n += k
    return s, n


def rewrite_write_to(s: str) -> tuple[str, int]:
    """`fmt(args..).write_to(&mut X)` -> `X.print(args..)` (phase B)."""
    out, pos, n = [], 0, 0
    for m in WRITE_TO.finditer(s):
        before = s[m.start() - 1] if m.start() > 0 else " "
        if m.start() < pos or before == "." or before == "_" or before.isalnum():
            continue
        end = close_paren(s, m.end())
        if end < 0 or not s.startswith(".write_to(", end + 1):
            continue
        wend = close_paren(s, end + len(".write_to(") + 1)
        if wend < 0:
            continue
        w = s[end + len(".write_to(") + 1 : wend].strip()
        x = w[len("&mut ") :] if w.startswith("&mut ") else w
        if not NAME.fullmatch(x):
            continue
        out.append(s[pos : m.start()])
        out.append(f"{x}.print({s[m.end() : end]})")
        pos = wend + 1
        n += 1
    out.append(s[pos:])
    return "".join(out), n


def files(paths: list[str]) -> list[pathlib.Path]:
    found = []
    for p in paths:
        q = pathlib.Path(p)
        found.extend(sorted(q.rglob("*.charmi")) if q.is_dir() else [q])
    return [f for f in found if "tests/reject" not in f.as_posix() and f.as_posix() not in EXCLUDE]


def main(argv: list[str]) -> int:
    write = "--write" in argv
    every = "--all" in argv
    count = "--count" in argv
    paths = [a for a in argv if not a.startswith("--")]
    if count:
        for tree in paths or ["examples", "tests", "std", "charmc"]:
            a = sum(rewrite(f.read_text(), False)[1] for f in files([tree]))
            b = sum(rewrite(f.read_text(), True)[1] for f in files([tree]))
            print(f"{tree}: {a} phase-A sites, {b} with --all")
        return 0
    total = 0
    for f in files(paths or ["examples", "tests"]):
        if not every and f.as_posix().startswith(("charmc/", "std/")):
            continue
        old = f.read_text()
        new, n = rewrite(old, every)
        if n:
            total += n
            print(f"{f}: {n}")
            if write:
                f.write_text(new)
    print(f"{total} sites{'' if write else ' (dry run: --write to apply)'}")
    return 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
