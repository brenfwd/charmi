#!/usr/bin/env python3
"""Strip decision citations (D-NNNN) from docs/spec, docs/internals, docs/std and docs/*.md.

Re-runnable and idempotent.  Handles only the mechanical shapes; a citation that carried a reason
(or sits in prose, a table cell or a heading) is left for a hand rewrite: run with --list to see them.
"""
import re, sys
from pathlib import Path

ROOT = Path(__file__).resolve().parents[3]
SKIP = {"docs/decisions.md"}
ONE = r"(?:decisions? )?D-\d+(?:(?:\.\.|/|-)(?:D-)?\d+)*"
CIT = rf"{ONE}(?:(?:,|;| and|,? and)? ?{ONE})*"
PH = r"[Pp]hase \d[\w.]*"
RULES = [
    (re.compile(rf"\.\.{CIT}"), ""),              # "(phase 7a..D-428)" -> "(phase 7a)"
    (re.compile(rf" \({CIT}\)"), ""),             # "text (D-1)"
    (re.compile(rf"\({CIT}[,;] "), "("),          # "(D-1, more)"
    (re.compile(rf"[,;] {CIT}(?=[),;.:]|$)"), ""),  # "(spec 4, D-1)"
    (re.compile(rf" \((?:the )?{PH}\)"), ""),      # "text (phase 4e)"
    (re.compile(rf"\({PH}[,;] "), "("),            # "(phase 4e, more)"
    (re.compile(rf"[,;] {PH}(?: / \d\w*)*(?=[),;])"), ""),  # "(spec 4, phase 4e)"
    (re.compile(rf"^(\s*[*-] )?{PH}: (.)"), lambda m: (m[1] or "") + m[2].upper()),  # "* Phase 4e: x"
    (re.compile(rf"^(\s*[*-] ){PH} \(([^()]*)\)([.:]?)"),                         # "* Phase 4b (generics)."
     lambda m: m[1] + m[2][:1].upper() + m[2][1:] + m[3]),
    (re.compile(rf"^(\s*# )phase \d[\w.]*: "), r"\1"),                                    # "# phase 5a: tests"
    (re.compile(rf"^(#+) {PH}: "), r"\1 "),          # "### Phase 5g: vectors"
    (re.compile(rf"^(#+ .*?) \({PH}\)$"), r"\1"),   # "### Vectors (phase 5.3)"
]
STILL = re.compile(r"\bD-\d+")


def files():
    for pat in ("docs/spec/**/*.md", "docs/internals/**/*.md", "docs/std/**/*.md", "docs/*.md"):
        for p in sorted(ROOT.glob(pat)):
            if str(p.relative_to(ROOT)) not in SKIP:
                yield p


def strip(line):
    for rx, rep in RULES:
        line = rx.sub(rep, line)
    return line


def main():
    listing = "--list" in sys.argv
    for p in files():
        old = p.read_text().split("\n")
        new = [strip(l) for l in old]
        if listing:
            for i, l in enumerate(new, 1):
                if STILL.search(l):
                    print(f"{p.relative_to(ROOT)}:{i}: {l.strip()[:160]}")
        elif new != old:
            p.write_text("\n".join(new))


main()
