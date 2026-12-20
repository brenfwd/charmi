"""Finds statements in the Markdown docs that the tree no longer backs, and internal references anywhere.

    python3 tools/doc_drift.py [FILE ...]    default: every tracked .md file outside third_party/ and tests/ (all
                                             checks), and every other tracked text file (internal references only)

Per file it reports:

* a diagnostic code (`T0905`) that charmc/src/codes.charmi does not define;
* a repository path (`std/fs.charmi`, `tests/run/x.charmi`) that does not exist;
* a `std.a.b.Name` path that names no module of std/, or no item of the module it names;
* project-internal references that a public document does not carry: decision numbers and names, planning
  documents that are not in the repository, the names of branches, tasks and planning rounds, and private
  applications (skill `charmi-docs`, "Rules for every page"), and wording about how the project was built: the
  first compiler, ports from it, hand-off notes, the landing queue.  The last check also covers every other
  tracked text file (source, tests, tools, configuration), where it is the only one.

The exit status is 1 when anything is found.  tests/unit/test_docs_drift.py runs it over the tree, so a doc cannot
name something that was renamed or removed without the test saying so.

A path or name that is a pattern is not checked: one with a placeholder (`std/NAME.charmi`, `tests/run/<name>.charmi`,
`charmc/src/DIR/X.charmi`) or a glob.  ALLOWED lists the few exact texts that only look like findings.
"""

from __future__ import annotations

import os
import re
import subprocess
import sys

ROOT = os.path.dirname(os.path.dirname(os.path.abspath(__file__)))

# Directories whose paths the docs name.  build/ and target/ are outputs, so they are not here.
TOP = ("charmc/", "std/", "tests/", "tools/", "examples/", "docs/", "pkg/", "bootstrap/", "editors/", "third_party/",
       "specs/", ".agents/", ".claude/", ".xcli/", ".github/")
PATH = re.compile(r"(?<![\w/.~-])((?:" + "|".join(re.escape(t) for t in TOP) + r")[\w./*<>{},-]*[\w/*])")
PLACEHOLDER = re.compile(r"[*<>{}]|(?:^|[/._-])[A-Z][A-Z0-9]*(?=$|[/._-])|\.\.\.")
CODE = re.compile(r"(?<![A-Za-z0-9_.-])([SNTLBPCMFKXI][0-9]{4})(?![0-9A-Za-z_])")
STD = re.compile(r"(?<![\w./-])(std(?:\.[a-z_][a-z_0-9]*)+)(?:\.([A-Za-z_][A-Za-z_0-9]*))?")

INTERNAL = (
    ("a decision number", re.compile(r"\bD-(?:[0-9]{3,4}|[a-z]+(?:-[a-z0-9]+)+)\b")),
    ("a decision name", re.compile(r"\bdecisions? [a-z0-9]+(?:-[a-z0-9]+)+\b")),
    ("a planning document", re.compile(r"\bdocs/(?:checklists|decisions)\b")),
    ("the old trunk", re.compile(r"\borigin/master\b|\bmaster-ci\b")),  # the names this check forbids
    ("a planning round", re.compile(r"(?<![\w-])[Pp]hase [0-9]+(?:\.[0-9]+)?[a-z]{0,2}\b|\b[Ss]lices? [0-9]+[a-z]\b"
                                    r"|\b(?:wave|sprint) ?[0-9]+\b|\bw2[0-9]\b")),
    ("a task name", re.compile(r"\blanes? [a-z0-9]+(?:-[a-z0-9]+)+\b")),
    ("a private application", re.compile(r"\b(?:Tuff|[Ff]ridgie|agentio|Moonbeam|Scannie|remoji)\b")),
    ("history wording", re.compile(r"\bcharmi0\b|\bbootstrap'?s? (?:compiler|port)\b|\bported from\b"
                                   r"|\bport of (?:the )?(?:old|Python|original|bootstrap)\b|\bHANDOFF\b|\bSTATE\.md\b")),
    ("queue wording", re.compile(r"\b(?:integration train|queue runner|landing queue|needs-author|GATE_TESTS"
                                 r"|master-ci|coordinator)\b")),
)
# One scan over a large file finds a match of any kind; the kind is then looked up.
ANY_INTERNAL = re.compile("|".join("(?:" + p.pattern + ")" for _, p in INTERNAL))

# Exact texts that only look like findings: (file, text).
ALLOWED = {
    ("docs/bootstrap.md", "bootstrap/charmc.wasm.gz"),  # where a locally built seed is written (gitignored)
    (".agents/skills/charmi-seed/SKILL.md", "bootstrap/charmc.wasm.gz"),
    ("docs/by-example/44-packages.md", "pkg/z"),  # a directory of someone else's repository, in a `--subdir` example
}

# Files that state the patterns themselves, or test the tool that does: not scanned for internal references.
ALLOWED_FILES = {
    "tools/doc_drift.py",
    "tests/unit/test_docs_drift.py",
    "tools/ratchet.py",  # counts the history wording that remains; its baseline and tests name it
    "tools/ratchet.json",
    "tests/unit/test_ratchet.py",
}
# Not source: vendored code, locks, the seed.
NOT_SCANNED = ("third_party/", "editors/vscode/node_modules/", "bootstrap/charmc.wasm", "uv.lock")


# Inventories that cite sources in shorthand (`07:35`, `charmc/test_x.py` for a file under tests/): only the
# internal-reference check applies to them.
SHORTHAND_CITATIONS = ("compiler/inventory/",)


def tracked_docs() -> list[str]:
    out = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    skip = ("third_party/", "tests/", "editors/vscode/node_modules/")
    # A link (AGENTS.md, the `charmi` skill) is checked once, as the file it points to.
    return [f for f in out.split("\n") if f and not f.startswith(skip) and os.path.isfile(os.path.join(ROOT, f))
            and not os.path.islink(os.path.join(ROOT, f))]


def tracked_text() -> list[str]:
    """Every tracked text file that is not a Markdown doc (those get the full check), link, or vendored file."""
    out = subprocess.run(["git", "ls-files", "-z"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\0") if f and not f.endswith(".md") and not f.startswith(NOT_SCANNED)
            and f not in ALLOWED_FILES and os.path.isfile(os.path.join(ROOT, f))
            and not os.path.islink(os.path.join(ROOT, f))]


def read_text(path: str) -> str | None:
    """The file's text, or None for a binary file."""
    with open(os.path.join(ROOT, path), "rb") as f:
        data = f.read()
    try:
        return data.decode("utf-8") if b"\0" not in data[:4096] else None
    except UnicodeDecodeError:
        return None


def internal_findings(path: str) -> list[tuple[int, str, str]]:
    """(line, kind, text) for each internal reference in a file that is not a doc."""
    text = read_text(path)
    if text is None:
        return []
    out: list[tuple[int, str, str]] = []
    for m in ANY_INTERNAL.finditer(text):
        kind = next(k for k, p in INTERNAL if p.fullmatch(m.group(0)))
        if (path, m.group(0)) not in ALLOWED:
            out.append((text.count("\n", 0, m.start()) + 1, "internal reference (" + kind + ")", m.group(0)))
    return out


def known_codes() -> set[str]:
    with open(os.path.join(ROOT, "charmc", "src", "codes.charmi"), encoding="utf-8") as f:
        return set(re.findall(r'"([A-Z][0-9]{4})", *"[a-z0-9-]+"', f.read()))


def path_exists(doc: str, path: str) -> bool:
    """`path` from the repository root, or from the directory of the doc that names it."""
    path = path.rstrip("/")
    return os.path.exists(os.path.join(ROOT, path)) or os.path.exists(os.path.join(ROOT, os.path.dirname(doc), path))


_std_text: dict[str, str] = {}


def std_resolves(module: str, item: str | None) -> bool:
    """`std.a.b` is a module file or directory of std/; a longer path names something its module mentions."""
    parts = module.split(".")[1:]
    if parts[-1] == "md":  # `std.md`: a file name, not a module
        return True
    for cut in range(len(parts), 0, -1):
        file = os.path.join(ROOT, "std", *parts[:cut]) + ".charmi"
        if os.path.isfile(file):
            rest = parts[cut:] + ([item] if item else [])
            if not rest:
                return True
            if file not in _std_text:
                with open(file, encoding="utf-8") as f:
                    _std_text[file] = f.read()
            return re.search(r"\b" + re.escape(rest[0]) + r"\b", _std_text[file]) is not None
        if cut == len(parts) and not item and os.path.isdir(os.path.join(ROOT, "std", *parts)):
            return True
    return False


def findings(doc: str, codes: set[str]) -> list[tuple[int, str, str]]:
    """(line, kind, text) for each finding of `doc` (a path below the repository root)."""
    out: list[tuple[int, str, str]] = []
    with open(os.path.join(ROOT, doc), encoding="utf-8") as f:
        lines = f.read().split("\n")

    def add(line: int, kind: str, text: str) -> None:
        if (doc, text) not in ALLOWED:
            out.append((line, kind, text))

    names_checked = not doc.startswith(SHORTHAND_CITATIONS)
    for number, text in enumerate(lines, 1):
        for m in CODE.finditer(text) if names_checked else ():
            if m.group(1) not in codes:
                add(number, "unknown diagnostic code", m.group(1))
        for m in PATH.finditer(text) if names_checked else ():
            path = m.group(1).rstrip(".,")
            if not PLACEHOLDER.search(path) and not path_exists(doc, path):
                add(number, "missing path", path)
        for m in STD.finditer(text) if names_checked else ():
            if not std_resolves(m.group(1), m.group(2)):
                add(number, "unknown std name", m.group(0))
        for kind, pattern in INTERNAL:
            for m in pattern.finditer(text):
                add(number, "internal reference (" + kind + ")", m.group(0))
    return out


def main(argv: list[str]) -> int:
    given = [os.path.relpath(os.path.abspath(a), ROOT) for a in argv]
    docs = [d for d in given if d.endswith(".md")] if given else tracked_docs()
    others = [d for d in given if not d.endswith(".md")] if given else tracked_text()
    codes = known_codes()
    total = 0
    for doc in docs:
        for line, kind, text in findings(doc, codes):
            print(f"{doc}:{line}: {kind}: {text}")
            total += 1
    for path in others:
        for line, kind, text in internal_findings(path):
            print(f"{path}:{line}: {kind}: {text}")
            total += 1
    docs += others
    if total:
        print(f"doc_drift: {total} findings in {len(docs)} files", file=sys.stderr)
    return 1 if total else 0


if __name__ == "__main__":
    sys.exit(main(sys.argv[1:]))
