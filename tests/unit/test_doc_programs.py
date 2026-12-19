"""The whole programs shown in the documentation compile.

A block (```` ```charmi ````, or ```` ```rs ```` in the top-level README, which GitHub highlights) is checked with
`charmi check` when it is a whole program: it defines `pub fn main` and imports only std (a program of a package
walkthrough imports its dependency).  The other blocks are fragments; a fragment that leaves code out does not
define `main`, so that nobody copies a program that cannot compile.  Not checked here: skills/charmi
(tests/unit/test_skill_charmi.py runs every block of it), docs/by-example (tests/unit/test_by_example.py runs its
programs), docs/spec (its examples are in plain fences, and some are rejected on purpose), docs/proposals (designs
of what does not exist yet) and compiler/explain (an `Example` there must be rejected).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

MUST_SHOW_A_PROGRAM = ("README.md", os.path.join("docs", "getting-started.md"))
UNCHECKED = ("third_party/", "tests/", "skills/", "docs/by-example/", "docs/spec/", "docs/proposals/", "compiler/explain/",
             "compiler/explain/", "compiler/inventory/", "editors/vscode/node_modules/")
# A fenced block and, when one follows it directly, the console block that shows its output.
BLOCK = re.compile(r"^(```+)(\w+)\n(.*?)^\1\n(?:\n```console\n\$ charmi run\n(.*?)```\n)?", re.S | re.M)
MAIN = re.compile(r"^pub fn main\(", re.M)
OWN_IMPORT = re.compile(r"^import (?!std\.)", re.M)
TIMEOUT = 300


def read(rel: str) -> str:
    with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
        return f.read()


def blocks(rel: str, langs: tuple[str, ...]) -> list[tuple[int, str, str | None]]:
    """(line, code, expected output or None) of each fenced block of `rel` written in one of `langs`."""
    text = read(rel)
    out = []
    for m in BLOCK.finditer(text):
        if m.group(2) in langs:
            out.append((text.count("\n", 0, m.start()) + 1, m.group(3), m.group(4)))
    return out


def charmi(args: list[str], code: str) -> subprocess.CompletedProcess:
    """Runs `charmi ARGS main.charmi` on `code` in a fresh directory below build/ (a program may write files)."""
    scratch = os.path.join(ROOT, "build", "doc-programs")
    os.makedirs(scratch, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="doc-", dir=scratch)
    try:
        with open(os.path.join(tmp, "main.charmi"), "w", encoding="utf-8") as f:
            f.write(code)
        env = dict(os.environ, CHARMI_STDLIB=os.path.join(ROOT, "std"))
        return subprocess.run(compiler.command() + args + ["main.charmi"], cwd=tmp, capture_output=True, text=True,
                              timeout=TIMEOUT, env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def checked_docs() -> list[str]:
    """Every tracked Markdown file whose whole programs must compile (a link is checked as its target)."""
    out = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\n") if f and not f.startswith(UNCHECKED)
            and os.path.isfile(os.path.join(ROOT, f)) and not os.path.islink(os.path.join(ROOT, f))]


class ShownPrograms(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "ICE: body")
    def test_whole_programs_compile(self):
        docs = checked_docs()
        self.assertGreater(len(docs), 50)
        for rel in docs:
            langs = ("charmi", "rs") if rel == "README.md" else ("charmi",)
            programs = [(line, code) for line, code, _ in blocks(rel, langs)
                        if MAIN.search(code) and not OWN_IMPORT.search(code)]
            if rel in MUST_SHOW_A_PROGRAM:
                self.assertGreater(len(programs), 0, f"{rel} shows no whole program")
            for line, code in programs:
                with self.subTest(file=rel, line=line):
                    proc = charmi(["check"], code)
                    self.assertEqual(proc.returncode, 0, f"{rel}:{line} does not compile\n{proc.stderr}")


if __name__ == "__main__":
    unittest.main()
