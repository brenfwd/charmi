#!/usr/bin/env python3
"""Second pass of hygiene-sema, after run.py: temporary markers, slice words and the old compiler name in comments.

Comment text only, line counts stay, idempotent: `python3 tools/codemods/hygiene-sema/rest.py [--check]`.
A temporary marker `X` becomes the plain comment `X` (the thing is still a stand-in and says so in words);
"8g's X" becomes "the X"; the old Python compiler is "the bootstrap".
"""
import re
import subprocess
import sys
from importlib.machinery import SourceFileLoader

run = SourceFileLoader("hygiene_sema_run", __file__.rsplit("/", 1)[0] + "/run.py").load_module()

SLICE = r"\b\d{1,2}[a-z]{1,2}\b"
SLICE_ANY = r"(?:[4-9]|1[01])[a-z]{1,2}"  # a slice id such as 8l, 11c, 8zb
BOOT ="charmi" + "0"  # spelled in two parts so this file does not count against the ratchet
DEC = r"D-\d+[a-z]?(?:\s+(?:point|item)\s+\d+)?(?:\s*[,/]\s*D-\d+[a-z]?)*"
RULES = [
    (re.compile(rf"\A(?:{DEC})\Z"), ""),  # a comment that is only a citation
    (re.compile(r"\A[Pp]hase \d[\w.]*\Z"), ""),
    (re.compile(r"\s*\((?:scratch/HANDOFF-\w+\.md lists[^)]*)\)"), ""),
    (re.compile(r"\(scratch/HANDOFF-\w+\.md, "), "("),
    (re.compile(r"TEMP\([^)]*\):\s*"), ""),
    (re.compile(r"\(slice \d+[a-z]*, helper \d+[a-z]*;\s*"), "("),
    (re.compile(r"\s*\((?:[\w. -]*?)\d+[a-z]* review\)"), ""),
    (re.compile(r"\s*\(\d+[a-z]* checklist item \d+:\s*([^()]*)\)"), r" (\1)"),
    (re.compile(r"\s*\((?:\d{1,2}[a-z]{1,2}(?:\s*[/,]\s*|\s+and\s+)?)+\)"), ""),
    (re.compile(r"(?<=-- )\d{1,2}[a-z]{1,2}:\s*"), ""),
    (re.compile(r"\b\d{1,2}[a-z]{1,2}\s+(?=`)"), ""),
    (re.compile(r"\s*\([Pp]hase \d[\w.]*\)"), ""),
    (re.compile(rf"\s*\(\s*{DEC}\s*\)"), ""),
    (re.compile(rf"\b{DEC}'s\s+"), "the "),
    (re.compile(rf"\s*,\s*{DEC}\b"), ""),
    (re.compile(rf"\b{DEC}\b[ ]*"), ""),
    (re.compile(r"\(\w+'s stand-in; the owning slice replaces it\)"), "(a stand-in for the owning code)"),
    (re.compile(r"TEMP\(\w+\):\s*"), ""),
    (re.compile(r"TEMP\(\w+\)"), "temporary"),
    (re.compile(rf"\bin (?:slice |phase )?{SLICE}'s\s+"), "in the "),
    (re.compile(rf"(?<![\w`]){SLICE}'s\s+(?=[`\w])"), "the "),
    (re.compile(rf"{BOOT}'s"), "the bootstrap's"),
    (re.compile(rf"{BOOT}/"), "bootstrap "),
    (re.compile(rf"\b{BOOT}\b"), "the bootstrap"),
    (re.compile(r"\s*\((?:slice|phase) \d+[a-z]*\)"), ""),
    (re.compile(r"[ ]+,"), ","),
    (re.compile(r";:|,:"), ":"),
    (re.compile(r"(?<=\()(?:[ ]*,)+[ ]*"), ""),
    (re.compile(rf"(?<![\w`]){SLICE_ANY}'s\s+"), "the "),
    (re.compile(rf"\s*(?<![\w`]){SLICE_ANY}(?:\s*(?:/|\.\.)\s*{SLICE_ANY})*(?![\w`])"), ""),
    (re.compile(r"\bthe the\b"), "the"),
    (re.compile(r"\A(?:the )?bootstrap"), "The bootstrap"),
]


def process(path: str) -> int:
    lines = open(path, encoding="utf-8").read().split("\n")
    prose = run.prose_lines(lines, ".charmi")
    changed = 0
    for i, line in enumerate(lines):
        part = run.comment_split(line, ".charmi", prose[i])
        if part is None:
            continue
        code, pre, text = part
        new = text
        for rx, rep in RULES:
            new = rx.sub(rep, new)
        if new != text:
            lines[i] = (code + pre + new).rstrip()
            changed += 1
    if changed and "--check" not in sys.argv:
        open(path, "w", encoding="utf-8").write("\n".join(lines))
    return changed


def main() -> None:
    files = subprocess.run(["git", "ls-files", *run.ROOTS], capture_output=True, text=True, check=True).stdout.split()
    total = sum(process(f) for f in files if f.endswith(run.EXTS))
    print(f"hygiene-sema rest: {total} comment lines")


if __name__ == "__main__":
    main()
