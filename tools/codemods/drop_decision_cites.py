"""Remove citations of private planning records from source: decision numbers and names
(`(decisions D-163, D-206)`, `(decision si-unit-symbols)`, `; decisions D-039`, `, D-1234`) and pointers to
documents that are not in the repository (docs/decisions, docs/checklists, docs/proposals/w2*, docs/ergonomics-*,
docs/review-*, docs/minecraft-writeup.md, spec chapters 10 and 11).  `(spec 5.2)` pointers stay.

Rewrites `.charmi` files, and `.py` / `.sh` files (comments, docstrings and expected message texts), under the
directories given (default: charmc/src charmc/explain std tools tests).  After a deletion no line keeps empty
parentheses, a doubled space or a space before `.`, `,` or `)`; a comment that only cited a record is deleted.
Every rewrite is listed (file:line, kind, before, after) in build/q/drop_decision_cites.log.  Re-runnable.

Usage: uv run python tools/codemods/drop_decision_cites.py [--check] [DIR...]
  --check: change nothing; exit 1 if a rewrite is due."""
import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
DEFAULT_DIRS = ("charmc/src", "charmc/explain", "std", "tools", "tests")
LOG = os.path.join(ROOT, "build", "q", "drop_decision_cites.log")
# Files that handle decision records or the residue patterns themselves.
SKIP = ("tools/doc_drift.py", "tests/unit/test_docs_drift.py", "tools/codemods/drop_decision_cites.py",
        "tools/decisions", "tools/codemods/hygiene-tests/", "tools/coord/", "tests/unit/test_decisions", "tests/unit/test_coord")

DNUM = r"D-[0-9]{3,4}[a-z]?"
DNAME = r"(?:[a-z0-9]+(?:-[a-z0-9]+)+|[a-z][a-z0-9]*(?=[),;:]))"  # one word only before closing punctuation
DOC = (r"`?(?:docs/(?:decisions|checklists)[\w./-]*|docs/proposals/w2[\w./-]*|docs/ergonomics-[\w./-]*"
       r"|docs/review-[\w./-]*|docs/minecraft-writeup\.md)`?(?: \"[^\"]*\"| §[\w.]+)?")
SPEC_PRIVATE = r"spec (?:ch(?:apter)?\.? ?)?1[01](?:\.[0-9]+)*"
ITEM = rf"(?:{DNUM}|{DOC}|{SPEC_PRIVATE})"
# One citation list: "decisions D-1, D-2 and foo-bar", "D-1690", "docs/checklists/x.md".
CITE = (rf"(?:(?:see |per |cf\. )?(?:(?:[Dd]ecisions?|[Dd]ecision records?) (?:{DNUM}|{DNAME})|{ITEM})"
        rf"(?:(?:, ?| and | ?/ ?)(?:decisions? )?(?:{DNUM}|{ITEM}|{DNAME}))*)")

RULES = [
    # "(decisions D-1, D-2)" alone in parentheses.
    (re.compile(rf" ?\(\s*{CITE}\s*\)"), ""),
    # "(spec 4.4, decisions D-1721)" / "(x; D-1)": the cite after other content.
    (re.compile(rf"\s*[;,]\s*{CITE}(?=\s*\))"), ""),
    # "(decisions D-1; spec 4.4)": the cite before other content.
    (re.compile(rf"(?<=\(){CITE}\s*[;,]\s*"), ""),
    # "D-1234: text" at the start of a comment or sentence.
    (re.compile(rf"(?<=// )\s*{CITE}:\s*|(?<=# )\s*{CITE}:\s*"), ""),
    # A sentence that only points at a record: "See decision X."
    (re.compile(rf"\s*\b(?:[Ss]ee|[Pp]er) {CITE}\.(?=\s|$|\")"), ""),
    # "; decisions D-1" / ", D-1234" / " - D-1" elsewhere.
    (re.compile(rf"\s*(?:[;,]| [-—]) ?{CITE}"), ""),
    # A trailing bare cite: "... decisions D-039".
    (re.compile(rf" {CITE}(?=[.\"]|$)"), ""),
]
# Each deletion leaves MARK; the tidy rules look only at the text around a MARK, never elsewhere in the line.
MARK = "\x00"
TIDY = [
    (re.compile(r"\(\s*(?:\x00\s*)+\)"), MARK),  # the parentheses held only cites
    (re.compile(r"([;,])\s*\x00+\s*[;,]"), r"\1"),
    (re.compile(r" *\x00+ *(?=[.,;:)\]\"]|\\n|$)"), ""),
    (re.compile(r"(?<=\() *\x00+ *"), ""),
    (re.compile(r"^(\s*)\x00+ *"), r"\1"),
    (re.compile(r" *\x00+ *"), " "),
    (re.compile(r"\x00"), ""),
]
COMMENT = re.compile(r"^\s*(?://[/!]?|#)\s*$")
# A statement that appended only the cite to a message: `say(ck, "")?`, `ds.push("")?`.
APPENDERS = r"(?:say|add|put|push|hlp|s|[\w.]*\.push|[\w.]*\.extend_from_slice)"
EMPTY_APPEND = re.compile(rf'^\s*{APPENDERS}\((?:[^"]*, )?""\)\?\s*$')


def rewrite_line(line: str) -> str:
    new = line
    for pattern, repl in RULES:
        new = pattern.sub(MARK, new)
    if new == line:
        return line
    for pattern, repl in TIDY:
        new = pattern.sub(repl, new)
    return new


def kind(line: str, ext: str) -> str:
    stripped = line.lstrip()
    if ext == ".charmi":
        if stripped.startswith("///"):
            return "doc"
        if stripped.startswith("//"):
            return "comment"
        return "string" if '"' in line.split("//")[0] else "comment"
    return "comment" if stripped.startswith("#") else "string"


def wanted(path: str) -> bool:
    """Source files, and in tests/ and tools/ the expected outputs and inputs that quote messages."""
    if path.endswith((".charmi", ".py", ".sh")):
        return True
    data = (".out", ".findings", ".toml", ".lock", ".in", ".txt", ".h")
    return path.startswith(("tests/", "tools/", "std/")) and path.endswith(data)


def files(dirs: list[str]) -> list[str]:
    out = subprocess.run(["git", "ls-files", "--", *dirs], cwd=ROOT, capture_output=True, text=True,
                         check=True).stdout.split("\n")
    return [f for f in out if wanted(f) and not f.startswith(SKIP) and os.path.isfile(os.path.join(ROOT, f))]


def convert(path: str, log: list[str]) -> str | None:
    full = os.path.join(ROOT, path)
    with open(full, encoding="utf-8") as f:
        lines = f.read().split("\n")
    ext = os.path.splitext(path)[1]
    out = []
    changed = False
    in_cite_test = False  # a test of the code that strips cites keeps its cases
    for i, line in enumerate(lines):
        if line.startswith("test \"") and "decision" in line:
            in_cite_test = True
        elif in_cite_test and line.startswith("}"):
            in_cite_test = False
        new = line if in_cite_test else rewrite_line(line)
        if new != line:
            changed = True
            log.append(f"{path}:{i + 1}: {kind(line, ext)}\n  - {line.strip()}\n  + {new.strip()}")
            if (COMMENT.match(new) and not COMMENT.match(line)) or EMPTY_APPEND.match(new):
                continue  # the line only cited a record
        out.append(new)
    return "\n".join(out) if changed else None


def main() -> None:
    args = sys.argv[1:]
    check = "--check" in args
    dirs = [a for a in args if a != "--check"] or list(DEFAULT_DIRS)
    log: list[str] = []
    changed = []
    for path in files(dirs):
        text = convert(path, log)
        if text is None:
            continue
        changed.append(path)
        if not check:
            with open(os.path.join(ROOT, path), "w", encoding="utf-8") as f:
                f.write(text)
    os.makedirs(os.path.dirname(LOG), exist_ok=True)
    with open(LOG, "w", encoding="utf-8") as f:
        f.write("\n".join(log) + "\n")
    print(f"{len(log)} rewrites in {len(changed)} files; listed in {os.path.relpath(LOG, ROOT)}")
    if check and changed:
        sys.exit(1)


if __name__ == "__main__":
    main()
