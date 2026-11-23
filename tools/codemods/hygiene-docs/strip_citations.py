#!/usr/bin/env python3
"""Strip decision citations (D-NNNN) from docs/spec, docs/internals, docs/std and docs/*.md.

Re-runnable and idempotent.  Handles only the mechanical shapes; a citation that carried a reason
(or sits in prose, a table cell or a heading) is left for a hand rewrite: run with --list to see them.
"""
import re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKIP = {"docs/decisions.md"}
ONE = r"(?:decisions?\s+)?D-\d+(?:(?:\.\.|/|-)(?:D-)?\d+)*"
CIT = rf"{ONE}(?:(?:,|;| and|,? and)?\s*{ONE})*"
def R(pattern):
    return re.compile(pattern, re.M)


PH = r"[Pp]hase \d[\w.]*"
RULES = [
    (R(rf"\.\.{CIT}"), ""),              # "(phase 7a..D-N)" -> "(phase 7a)"
    (R(rf" \({CIT}\)"), ""),             # "text (D-1)"
    (R(rf"\({CIT}[,;] "), "("),          # "(D-1, more)"
    (R(rf"[,;] {CIT}(?=[),;.:]|$)"), ""),  # "(spec 4, D-1)"
    (R(rf" \((?:the )?{PH}\)"), ""),      # "text (phase 4e)"
    (R(rf"\({PH}[,;] "), "("),            # "(phase 4e, more)"
    (R(rf"[,;] {PH}(?: / \d\w*)*(?=[),;])"), ""),  # "(spec 4, phase 4e)"
    (R(rf"^(\s*[*-] )?{PH}: (.)"), lambda m: (m[1] or "") + m[2].upper()),  # "* Phase 4e: x"
    (R(rf"^(\s*[*-] ){PH} \(([^()]*)\)([.:]?)"),                         # "* Phase 4b (generics)."
     lambda m: m[1] + m[2][:1].upper() + m[2][1:] + m[3]),
    (R(rf"^(\s*# )phase \d[\w.]*: "), r"\1"),                                    # "# phase 5a: tests"
    (R(rf"^\| {PH} \((.*?)\) \|"), r"| \1 |"),  # "| Phase 5f (`Env`) | ..." -> "| `Env` | ..."
    (R(rf"\| [Pp]hase \d[\w.]*: "), "| "),     # "| phase 6h: the triple"
    (R(rf" [—-] [Pp]hase \d[\w.]*(?=[ :])"), ""),  # "`f.py` -- phase 6e over ..."
    (R(rf"^(#+) {PH}: "), r"\1 "),         # "### Phase 5g: vectors"
    (R(rf"^(#+ .*?) \({PH}\)$"), r"\1"),   # "### Vectors (phase 5.3)"
]
STILL = re.compile(r"\bD-\d+")


def files():
    only = [a for a in sys.argv[1:] if not a.startswith("--")]
    if only:  # explicit paths: run on just these files
        yield from (ROOT / a for a in only)
        return
    for pat in ("docs/spec/**/*.md", "docs/internals/**/*.md", "docs/std/**/*.md", "docs/*.md", "editors/vscode/README.md"):
        for p in sorted(ROOT.glob(pat)):
            if str(p.relative_to(ROOT)) not in SKIP:
                yield p


def strip(text):
    for rx, rep in RULES:
        text = rx.sub(rep, text)
    return text


def main():
    listing = "--list" in sys.argv
    for p in files():
        old = p.read_text()
        new = strip(old)
        if listing:
            for i, l in enumerate(new.split("\n"), 1):
                if STILL.search(l):
                    print(f"{p.relative_to(ROOT)}:{i}: {l.strip()[:160]}")
        elif new != old:
            p.write_text(new)


main()
