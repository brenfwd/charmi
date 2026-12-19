"""The programs shown in the documentation compile, and docs/llms.md's behave as the page says.

docs/llms.md is the reference handed to coding agents (it is also the skill `.agents/skills/charmi`), so it is held
to the strictest rule: every ```` ```charmi ```` block is a whole file.  A file with `pub fn main` is built and run
in an empty directory and must exit 0; when a ```` ```console ```` block follows it (``$ charmi run`` and the
output), the program must print exactly that.  A file of `test` / `fuzz` / `bench` blocks must pass `charmi test`.
The file stays under 40 000 bytes, because agents load it whole.

In every other document a block (```` ```charmi ````, or ```` ```rs ```` in the top-level README, which GitHub
highlights) is checked with `charmi check` when it is a whole program: it defines `pub fn main` and imports only std
(a program of a package walkthrough imports its dependency).  The other blocks are fragments; a fragment that
leaves code out does not define `main`, so that nobody copies a program that cannot compile.  Not checked here:
docs/by-example (tests/unit/test_by_example.py runs its programs), docs/spec (its examples are in plain fences, and
some are rejected on purpose), docs/proposals (designs of what does not exist yet) and charmi/explain (an `Example`
there must be rejected).

After editing a program of docs/llms.md, refresh its console block with
``uv run python -m tests.unit.test_doc_programs --update`` and read the diff.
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

LLMS = os.path.join("docs", "llms.md")
LLMS_MAX_BYTES = 40_000
MUST_SHOW_A_PROGRAM = ("README.md", os.path.join("docs", "getting-started.md"))
UNCHECKED = ("third_party/", "tests/", "docs/by-example/", "docs/spec/", "docs/proposals/", "charmi/explain/",
             "compiler/explain/", "compiler/inventory/", "editors/vscode/node_modules/")
# A fenced block and, when one follows it directly, the console block that shows its output.
BLOCK = re.compile(r"^(```+)(\w+)\n(.*?)^\1\n(?:\n```console\n\$ charmi run\n(.*?)```\n)?", re.S | re.M)
MAIN = re.compile(r"^pub fn main\(", re.M)
TEST_ITEM = re.compile(r'^(?:test|fuzz|bench) "', re.M)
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


class LlmsReference(unittest.TestCase):
    def test_size_and_front_matter(self):
        raw = read(LLMS)
        self.assertLessEqual(len(raw.encode("utf-8")), LLMS_MAX_BYTES,
                             f"{LLMS} is loaded whole by agents: keep it under {LLMS_MAX_BYTES} bytes")
        head = raw.split("---\n")
        self.assertTrue(raw.startswith("---\n") and len(head) >= 3, f"{LLMS} starts with skill front matter")
        self.assertRegex(head[1], r"(?m)^name: charmi$")
        self.assertRegex(head[1], r"(?m)^description: ")

    def test_skill_is_the_reference(self):
        """`.agents/skills/charmi/SKILL.md` is a link to docs/llms.md: one text, two uses."""
        skill = os.path.join(ROOT, ".agents", "skills", "charmi", "SKILL.md")
        self.assertTrue(os.path.islink(skill), "the skill is a symlink, not a copy that drifts")
        self.assertEqual(os.path.realpath(skill), os.path.realpath(os.path.join(ROOT, LLMS)))

    @gap("compiler/src/sema/TODO.md", "docs/llms.md programs (T0006 on ranges)")
    def test_every_block_is_a_program_that_works(self):
        found = blocks(LLMS, ("charmi",))
        self.assertGreater(len(found), 5)
        for line, code, expected in found:
            with self.subTest(line=line):
                if MAIN.search(code):
                    proc = charmi(["run"], code)
                    self.assertEqual(proc.returncode, 0, f"{LLMS}:{line}: exit {proc.returncode}\n{proc.stderr}")
                    if expected is not None:
                        self.assertEqual(proc.stdout, expected, f"{LLMS}:{line}: the output differs (--update)")
                else:
                    self.assertRegex(code, TEST_ITEM, f"{LLMS}:{line}: a block is a whole file: `pub fn main` or tests")
                    self.assertIsNone(expected, f"{LLMS}:{line}: a console block needs a `main`")
                    proc = charmi(["test"], code)
                    self.assertEqual(proc.returncode, 0, f"{LLMS}:{line}: tests failed\n{proc.stdout}{proc.stderr}")


def checked_docs() -> list[str]:
    """Every tracked Markdown file whose whole programs must compile (a link is checked as its target)."""
    out = subprocess.run(["git", "ls-files", "*.md"], cwd=ROOT, capture_output=True, text=True, check=True).stdout
    return [f for f in out.split("\n") if f and f != LLMS and not f.startswith(UNCHECKED)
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


def update() -> None:
    """Rewrites each console block of docs/llms.md with what its program prints."""
    text = read(LLMS)

    def refresh(m: re.Match) -> str:
        if m.group(2) != "charmi" or m.group(4) is None:
            return m.group(0)
        proc = charmi(["run"], m.group(3))
        if proc.returncode != 0:
            print(f"exit {proc.returncode}\n{proc.stderr}", file=sys.stderr)
            return m.group(0)
        return f"{m.group(1)}charmi\n{m.group(3)}{m.group(1)}\n\n```console\n$ charmi run\n{proc.stdout}```\n"

    with open(os.path.join(ROOT, LLMS), "w", encoding="utf-8") as f:
        f.write(BLOCK.sub(refresh, text))
    print(f"{LLMS}: updated")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--update"]:
        update()
    else:
        unittest.main()
