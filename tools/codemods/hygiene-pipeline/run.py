#!/usr/bin/env python3
"""Strip decision/phase citations from comments in the charmc pipeline (reused from hygiene-std).

Only comment text changes (never code or strings) and the line count of every file stays, so corpus
expectations (`expect-error: CODE at line N`) hold.  Re-runnable on any base:
`python3 tools/codemods/hygiene-pipeline/run.py [--check]`.
A citation that carried the reason is reworded ("(D-NNNN: a value never points into itself)" ->
"(a value never points into itself)"); a bare one is dropped with its punctuation.
"""
import re
import subprocess
import sys

ROOTS = ["charmc/src/frontend", "charmc/src/middle", "charmc/src/backend", "charmc/src/build"]
TOP_LEVEL = "charmc/src/"  # plus the *.charmi files directly under it
EXTS = (".charmi",)
SKIP = (
    "tools/codemods/", "tests/run_tests.py", "tests/unit/test_bench", "tests/unit/test_fuzz",
    "tests/unit/test_fmt_plugins", "tools/ratchet", "tools/trunk.py", "tests/unit/test_ratchet",
    "tests/unit/test_style_lint", "tests/unit/test_xcli_nav", "tests/charmc/goldens/", "tests/fmt/", "tests/fmt_builtin/", "tests/unit/test_trunk_const", "node_modules/",
)

DREF = r"(?:(?:decisions?|D)\s+)?D-\d+[a-z]?(?:\s*\.\.\s*D?-?\d*)?(?:\s+addendum)?"
PHASE_WORD = r"[Pp]hases?\s+\d+(?:\.\d+)?[a-z]*(?:\s+(?:review|fixer)(?:\s+#\d+)?|,?\s+item\s+\d+)?"
TOKEN = rf"(?:{DREF}|{PHASE_WORD}|\d+[a-z]+(?:\s*\([a-z]\))?|ergonomics\s+#\d+[a-z]?|lane\s+[\w-]+|item\s+\d+|review\s+#\d+|TEMP\(\w+\)|the user decided)"
# a list of tokens holding at least one real citation (a decision or "phase N")
LIST = (rf"(?=[^()]*?(?:D-\d|[Pp]hases?\s+\d))(?:{TOKEN})(?:\s*(?:[,;]|\band\b)\s*(?:{TOKEN}))*"
        rf"(?:\s*\([^()]*\))?")

RULES = [
    # leading "Phase NNu (D-NNNN): " or "11u (k), (f) (D-NNNN): "
    (re.compile(rf"\A{LIST}\s*[:;]\s+"), ""),
    # a leading "Phase Na float rules" / "Phase NNy unit N: " names the thing, not the phase
    (re.compile(r"\A[Pp]hases?\s+\d+(?:\.\d+)?[a-z]*(?:\s+unit\s+\d+[a-z]?)?\s*[:,]?[ ]+(?=\S)"), ""),
    # a line that starts with a citation parenthesis takes its punctuation with it
    (re.compile(rf"(?m)^[ ]*\(\s*{LIST}\s*\)[ ]*[,.:;]?[ ]*"), ""),
    # a removed citation that ended the previous line leaves its punctuation at this line's start
    (re.compile(r"(?m)^[.:][ ]+(?=\S)"), ""),
    # "(a phase, decisions D-NNNN)" alone
    (re.compile(rf"\s*\(\s*{LIST}\s*\)"), ""),
    # "(D-NNNN: reason)" keeps the reason
    (re.compile(rf"\(\s*{LIST}\s*[:;]\s+([^()]*)\)"), r"(\1)"),
    # "(spec 5.2; a phase, decisions D-NNNN)" loses the tail, "(D-NNNN, text)" the head
    (re.compile(rf"\s*;\s*{LIST}\s*\)"), ")"),
    (re.compile(rf"\(\s*{LIST}\s*[,;]\s*"), "("),
    (re.compile(rf"\s*,\s*{LIST}\s*\)"), ")"),
    (re.compile(rf"\s*--\s*{LIST}"), ""),
    (re.compile(rf"\s+{LIST}(?=\s*[.,;:])"), ""),
]
PREFIX = re.compile(r"^(\s*(?://[/!]?|\*|/\*+|#)[ ]?)")
HASH_PREFIX = re.compile(r"^(\s*#(?!!)[ ]?)")
TRIGGER = re.compile(r"D-\d{2,}|[Pp]hases? \d|TEMP\(|charmi" r"0|the user decided")


def clean(body: str) -> str:
    """Remove citations from a comment block's text, keeping its newline count."""
    def keep_lines(rx, rep):
        def sub(m):
            out = m.expand(rep)
            return out + "\n" * (m.group(0).count("\n") - out.count("\n"))
        return lambda t: rx.sub(sub, t)

    original, prev = body, None
    while prev != body:
        prev = body
        for rx, rep in RULES:
            body = keep_lines(rx, rep)(body)
    if original[:1].isupper() and body[:1].islower():  # a stripped leading "Phase Na" exposed a lowercase word
        body = body[0].upper() + body[1:]
    return body


def prose_lines(lines: list, ext: str) -> list:
    """Per line: True inside a Python docstring or a `/* */` block (prose without a comment prefix)."""
    flags, inside = [], False
    for line in lines:
        if ext == ".py":
            starts = line.strip().startswith('"""')
            closing = inside and starts
            flags.append((inside and not closing) or (starts and not inside and len(line.strip()) > 3))
            if (inside or starts) and line.count('"""') % 2 == 1:
                inside = not inside
        elif ext == ".charmi":
            flags.append(inside)
            if not inside and "/*" in line and "*/" not in line.split("/*", 1)[1]:
                inside = True
            elif inside and "*/" in line:
                inside = False
        else:
            flags.append(False)
    return flags


def comment_split(line: str, ext: str, prose: bool = False):
    """(code, prefix, text) of a line, or None when it has no comment."""
    if prose and not line.strip().startswith(("//", "#", "*", "/*")):
        ws = re.match(r'\s*(?:""")?', line).group(0)
        return "", ws, line[len(ws):]
    m = (HASH_PREFIX if ext in (".py", ".sh") else PREFIX).match(line)
    if m:
        text = line[m.end():]
        if text.startswith("expect"):  # test directives are expectations, never prose
            return None
        return "", m.group(1), text
    if ext == ".charmi":
        k = line.find(" // ")
        if k >= 0 and line[:k].count('"') % 2 == 0:
            return line[:k], " // ", line[k + 4:]
    return None


def process(path: str) -> int:
    ext = "." + path.rsplit(".", 1)[-1]
    try:
        lines = open(path, encoding="utf-8").read().split("\n")
    except (UnicodeDecodeError, OSError):
        return 0
    parts = [comment_split(l, ext, f) for l, f in zip(lines, prose_lines(lines, ext))]
    out, changed, i = list(lines), 0, 0
    while i < len(lines):
        if parts[i] is None:
            i += 1
            continue
        j = i
        while j + 1 < len(lines) and parts[j + 1] is not None and parts[i][0] == "" and parts[j + 1][0] == "":
            j += 1
        block = parts[i:j + 1]
        body = "\n".join(t for _, _, t in block)
        if TRIGGER.search(body):
            new = clean(body).split("\n")
            if len(new) == len(block):
                for k, (code, pre, text) in enumerate(block):
                    if new[k] != text:
                        out[i + k] = (code + pre + new[k]).rstrip()
                        changed += 1
        i = j + 1
    if changed and "--check" not in sys.argv:
        open(path, "w", encoding="utf-8").write("\n".join(out))
    return changed


def source_files() -> list:
    """The tracked sources of the pipeline directories and of charmc/src itself."""
    files = subprocess.run(["git", "ls-files", *ROOTS, TOP_LEVEL + "*.charmi"], capture_output=True, text=True,
                           check=True).stdout.split("\n")
    files = [f for f in files if f.startswith(tuple(r + "/" for r in ROOTS)) or f.count("/") == TOP_LEVEL.count("/")]
    return [f for f in files if f.endswith(EXTS) and not any(s in f for s in SKIP)]


def main() -> None:
    total = n = 0
    for f in source_files():
        c = process(f)
        total += c
        n += bool(c)
    print(f"hygiene-pipeline: {total} comment lines in {n} files")


if __name__ == "__main__":
    main()
