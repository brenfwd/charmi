#!/usr/bin/env python3
"""Second pass of hygiene-std: the citations and `charmi0` mentions run.py leaves (they carry a reason or sit mid-sentence).

Literal, idempotent; line counts stay.  Run after run.py: `tools/codemods/hygiene-std/rest.py`.
"""
import re
import subprocess
from pathlib import Path

LITERAL = [
    ("// (D-3397 slice O1).", "//"),
    (" (D-3397 slice O1)", ""), (" (D-3397 R2 + O1)", ""),
    (" (D-3397 invariant 1: no unsealed frames by default)", " (no unsealed frames by default)"),
    (" of D-3397 section 1.3:", ":"), (" (D-3397 section 1.4)", ""),
    (" (D-3384's same-key rule, for certs)", " (the same-key rule, for certs)"),
    ("(D-3384 invariant 10)", "(no secret reaches a log by accident)"),
    (" (D-3111 amended)", ""),
    ("; Phase 6h gives macOS its", "; macOS gets its"),
    (" (D-348's seam)", " (the seam between them)"), ("; D-348's facts)", ")"), (" (D-348's facts)", ""),
    ("applies D-256's list:", "applies the errno list:"),
    (" (D-099's `may_own`)", " (`may_own`)"),
    (": D-2840)", ")"), (" (D-2841 lifts D-1781's padding rule)", " (a later rule lifts the old padding rule)"),
    (" since D-3044)", ")"), (" (no OpenSSL)", " (no OpenSSL)"),
    (" (D-2920 codegen-split-3)", ""),
    (": D-1849)", ")"), (": decisions D-227)", ")"),
    ("what D-132 gives the main", "what the runtime gives the main"),
    (" (D-130's child is charmi0's)", " (the bootstrap's child process is its own)"),
    ("the per-heap counters of D-521 gave", "the per-heap counters gave"),
    (" for D-343)", ")"),
    (": D-477        ", ")" + " " * 14), ("amends D-029's \"off\")", "was \"off\")" + " " * 11),
    (" (re-viewing one resets the depth bound of D-224 (f))", " (re-viewing one resets the depth bound)"),
    (" (phase 11y unit 4)", ""), (" (phase 11y unit 6)", ""),
    ("arrives with Phase 6h)", "arrives later)"), ("Phase 6h added", "The OS layer added"),
    ("(5f extends it,; phase 6h makes it a facade)\n// .", "(a facade over its parts).\n//"),
    ("; phase 7h raised the largest", "; a later change raised the largest"),
    ("Adler-32 belongs to Phase 6's std.compress", "Adler-32 belongs to std.compress"),
    ("arrive with Phase 6's std.crypto)", "arrive with std.crypto)"),
    ("11\n// Phase 8).", "11).\n//"), ("(phase 8a items 3, 5, 6, 7;", "("),
    ("; phase 4f's `ident` and `gensym`)", "; `ident` and `gensym`)"),
    ("(phase 8a,", "("),
    ("// charmi0 (codegen.py `optimize`) runs", "// The bootstrap (codegen.py `optimize`) runs"),
    ("level     charmi0   ", "level     bootstrap "), ("llvmlite (charmi0)  ", "llvmlite (bootstrap)"),
    ("is not a charmi0 flag", "is not a bootstrap flag"),
]
CH0 = [(re.compile(r"charmi0's"), "the bootstrap's"), (re.compile(r"charmi0/"), "bootstrap "),
       (re.compile(r"\bcharmi0\b"), "the bootstrap")]


def main():
    files = subprocess.run(["git", "ls-files", "std"], capture_output=True, text=True, check=True).stdout.split()
    for f in files:
        p = Path(f)
        if p.suffix not in (".charmi", ".h"):
            continue
        text = old = p.read_text()
        for a, b in LITERAL:
            text = text.replace(a, b)
        text = "\n".join(re.sub(r"charmi0", "bootstrap", l) if ("// " in l and "level" in l and "bootstrap" in l) else l
                         for l in text.split("\n"))
        for rx, rep in CH0:
            text = "\n".join(rx.sub(rep, l) if re.match(r"\s*(//|\[)|.* // ", l) else l for l in text.split("\n"))
        if text != old:
            p.write_text(text)


main()
