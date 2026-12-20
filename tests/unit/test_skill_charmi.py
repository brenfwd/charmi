"""The `charmi` skill (skills/charmi) says what the compiler does: every block on its pages is run.

The skill is what a coding agent reads before it writes Charmi, so nothing on it may be remembered instead of
checked.  On every page of skills/charmi:

* A ```` ```charmi ```` block with no attributes is a whole file.  It is written as `src/main.charmi` of a fresh
  package and, when no ```` ```console ```` block follows it, checked by what it holds: a `pub fn main` is run
  (`charmi run`, exit 0), a file of `test` / `fuzz` / `bench` blocks is tested (`charmi test`), anything else is
  checked (`charmi check`).  Attributes change that: `check` only checks (a server that would not return),
  `fails=CODE` must be refused with CODE as its first diagnostic.
* A block with `file=PKG/PATH` (```` ```charmi ```` or ```` ```toml ````) is a file of the package PKG, written to
  PATH in its directory.
* A ```` ```console ```` block runs each `$ COMMAND` line with bash, in the package `cwd=PKG` names or else in the
  one of the block before it, with `charmi` on PATH, and compares what it prints (stdout and stderr) with the lines
  under the command.  A command must exit 0 unless its output ends with `[exit N]`.

references/errors.md quotes the compiler's words.  Each file or package in tests/unit/data/skill_charmi/reject
triggers one row: its first diagnostic (or, for a file whose first line is `// run`, the first line its run prints
to stderr, without the location) must appear on the page with its code, and every code in the page's table has
such a repro.  A repro's first line is `// expect CODE` (or `// run: exit N`); a second line `// quote: TEXT`
quotes only the start of a message whose end names a path on this machine.

The compiler is build/next/charmc (`./x next build`), else `charmi` on PATH; std is
this tree's.  After editing a program, refresh its console block with
``uv run python -m tests.unit.test_skill_charmi --update`` and read the diff.  `SkillShape` needs no compiler and
runs in `./x lint`.
"""

from __future__ import annotations

import json
import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest
from typing import NamedTuple

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
SKILL = os.path.join(ROOT, "skills", "charmi")
ERRORS_PAGE = os.path.join(SKILL, "references", "errors.md")
ERROR_REPROS = os.path.join(ROOT, "tests", "unit", "data", "skill_charmi", "reject")
SKILL_BYTES = (12_000, 17_000)  # SKILL.md is loaded whole: dense, and no longer than this
TIMEOUT = 300

FENCE = re.compile(r"^(```+)(\w+)([^\n]*)\n(.*?)^\1\n", re.S | re.M)
MAIN = re.compile(r"^pub fn main\(", re.M)
TEST_ITEM = re.compile(r'^(?:test|fuzz|bench) "', re.M)
CODE = re.compile(r"\b[A-Z]\d{4}\b")
TABLE_CODE = re.compile(r"^\| `([A-Z]\d{4})`", re.M)
LOCATION = re.compile(r"^\S+:\d+:\d+: ")
QUOTE = re.compile(r"^// quote: (.*)$", re.M)
EXIT_LINE = re.compile(r"^\[exit (\d+)\]$")
LINK = re.compile(r"\]\(([^)#]+)(?:#[^)]*)?\)")
TREE_PATH = re.compile(r"`((?:docs|examples|tests/run|pkg|std)/[\w./-]+)`")  # paths in Charmi's tree
PLACEHOLDER = re.compile(r"\b[A-Z]{2,}\b")  # `tests/run/NAME.charmi` names a kind of path, not one
KNOWN_ATTRS = {"file", "cwd", "check", "fails"}


class Block(NamedTuple):
    page: str
    line: int
    lang: str
    attrs: dict[str, str]
    body: str
    start: int  # offsets of the body in the page, for --update
    end: int

    def where(self) -> str:
        return f"{os.path.relpath(self.page, ROOT)}:{self.line}"


class Command(NamedTuple):
    text: str
    expected: str
    status: int


def pages() -> list[str]:
    out = []
    for d, _, files in os.walk(SKILL):
        if os.path.relpath(d, SKILL).split(os.sep)[0] == "evals":
            continue  # the eval tasks are prompts and answers, not pages of the skill
        out += [os.path.join(d, f) for f in files if f.endswith(".md")]
    return sorted(out)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def parse_attrs(text: str) -> dict[str, str]:
    attrs = {}
    for word in text.split():
        key, _, value = word.partition("=")
        attrs[key] = value
    return attrs


def blocks(page: str) -> list[Block]:
    text = read(page)
    return [Block(page, text.count("\n", 0, m.start()) + 1, m.group(2), parse_attrs(m.group(3)), m.group(4),
                  m.start(4), m.end(4)) for m in FENCE.finditer(text)]


def commands(console: str) -> list[Command]:
    """The `$ ` commands of a console block, each with the lines printed under it."""
    out: list[Command] = []
    for chunk in re.split(r"^\$ ", console, flags=re.M)[1:]:
        text, _, rest = chunk.partition("\n")
        lines = rest.splitlines(keepends=True)
        status = 0
        if lines and (m := EXIT_LINE.match(lines[-1].strip())):
            status = int(m.group(1))
            lines = lines[:-1]
        out.append(Command(text, "".join(lines), status))
    return out


def compiler() -> str | None:
    built = os.path.join(ROOT, "build", "next", "charmc")
    return built if os.access(built, os.X_OK) else shutil.which("charmi")


class Sandbox:
    """Directories for the packages of one page, and a `charmi` on PATH that is the compiler under test."""

    def __init__(self, charmi: str):
        scratch = os.path.join(ROOT, "build", "skill-charmi")
        os.makedirs(scratch, exist_ok=True)
        self.root = tempfile.mkdtemp(prefix="page-", dir=scratch)
        bin_dir = os.path.join(self.root, ".bin")
        os.makedirs(bin_dir)
        os.symlink(os.path.abspath(charmi), os.path.join(bin_dir, "charmi"))
        # No build cache: every program here is a package `demo`, and the cache keys a closure instance by its
        # qualified name (`demo.main::main.closure#0`), so one program's entry would answer for another's.
        self.env = dict(os.environ, CHARMI_STDLIB=os.path.join(ROOT, "std"), CHARMI_NO_CACHE="1",
                        PATH=bin_dir + os.pathsep + os.environ.get("PATH", ""))
        self.count = 0

    def close(self) -> None:
        shutil.rmtree(self.root, ignore_errors=True)

    def package(self, name: str) -> str:
        d = os.path.join(self.root, name)
        if not os.path.isdir(d):
            os.makedirs(d)
        return d

    def write(self, pkg: str, rel: str, body: str) -> None:
        path = os.path.join(self.package(pkg), rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(body)

    def program(self, body: str) -> str:
        """A fresh package `demo` whose `src/main.charmi` is `body`; returns its directory's name."""
        self.count += 1
        name = f"program{self.count}"
        self.write(name, "charmi.toml", '[package]\nname = "demo"\nversion = "0.1.0"\n')
        self.write(name, "src/main.charmi", body)
        return name

    def run(self, pkg: str, command: str) -> subprocess.CompletedProcess:
        return subprocess.run(["bash", "-c", command], cwd=self.package(pkg), env=self.env, text=True,
                              stdout=subprocess.PIPE, stderr=subprocess.STDOUT, timeout=TIMEOUT)


def first_diagnostic(output: str) -> dict | None:
    for line in output.splitlines():
        if line.startswith("{"):
            d = json.loads(line)
            if d.get("type") == "diagnostic":
                return d
    return None


class SkillShape(unittest.TestCase):
    """What needs no compiler: the front matter, the size, the block attributes, links and paths."""

    def test_front_matter_and_size(self):
        raw = read(os.path.join(SKILL, "SKILL.md"))
        head = raw.split("---\n")
        self.assertTrue(raw.startswith("---\n") and len(head) >= 3, "SKILL.md starts with front matter")
        self.assertRegex(head[1], r"(?m)^name: charmi$")
        self.assertRegex(head[1], r"(?m)^description: ")
        self.assertRegex(head[1], r"(?m)^license: Apache-2.0 WITH LLVM-exception$")
        size = len(raw.encode("utf-8"))
        self.assertTrue(SKILL_BYTES[0] <= size <= SKILL_BYTES[1], f"SKILL.md is {size} bytes, not in {SKILL_BYTES}")

    def test_block_attributes(self):
        for page in pages():
            for b in blocks(page):
                with self.subTest(block=b.where()):
                    self.assertLessEqual(set(b.attrs), KNOWN_ATTRS, "unknown block attribute")
                    if "file" in b.attrs:
                        self.assertRegex(b.attrs["file"], r"^\w+/[\w./]+$", "file=PKG/PATH")
                    if "fails" in b.attrs:
                        self.assertRegex(b.attrs["fails"], CODE)

    def test_links_and_paths_exist(self):
        for page in pages():
            text = read(page)
            for target in LINK.findall(text):
                if "://" not in target:
                    with self.subTest(page=page, link=target):
                        self.assertTrue(os.path.exists(os.path.join(os.path.dirname(page), target)))
            for path in TREE_PATH.findall(text):
                if PLACEHOLDER.search(path):
                    continue
                with self.subTest(page=page, path=path):
                    self.assertTrue(os.path.exists(os.path.join(ROOT, path.rstrip("."))), f"{path} does not exist")

    def test_every_error_row_has_a_repro(self):
        repro_codes = {first_line_code(os.path.join(ERROR_REPROS, n)) for n in os.listdir(ERROR_REPROS)}
        for code in TABLE_CODE.findall(read(ERRORS_PAGE)):
            with self.subTest(code=code):
                self.assertIn(code, repro_codes, f"no repro in {ERROR_REPROS} for {code}")


def first_line_code(path: str) -> str:
    """What a repro expects, from the first line of the file (of src/main.charmi for a package): `// expect CODE`,
    or `// run: exit N` for a program that compiles and fails when it runs."""
    first = read(repro_main(path)).split("\n", 1)[0]
    if first.startswith("// run"):
        return first.partition(": ")[2].strip()
    m = CODE.search(first)
    return m.group(0) if m else ""


def repro_main(path: str) -> str:
    return os.path.join(path, "src", "main.charmi") if os.path.isdir(path) else path


def walk(page: str, box: Sandbox, program, console) -> None:
    """Writes the page's files into `box` in order, calls `program(block, pkg)` for each whole program that no
    console block follows, and `console(block, pkg)` for each console block, with the package it runs in."""
    found = blocks(page)
    last_pkg = ""
    for i, b in enumerate(found):
        followed = i + 1 < len(found) and found[i + 1].lang == "console" and "cwd" not in found[i + 1].attrs
        if "file" in b.attrs:
            pkg, _, rel = b.attrs["file"].partition("/")
            box.write(pkg, rel, b.body)
            last_pkg = pkg
        elif b.lang == "charmi":
            last_pkg = box.program(b.body)
            if not followed:
                program(b, last_pkg)
        elif b.lang == "console":
            console(b, b.attrs.get("cwd", last_pkg))


@unittest.skipUnless(compiler(), "no compiler: `./x next build`, or install `charmi`")
class SkillPrograms(unittest.TestCase):
    def test_every_block(self):
        """The pages share one sandbox, in order (SKILL.md first), so a reference may use SKILL.md's package."""
        box = Sandbox(compiler())
        checked = []

        def program(b: Block, pkg: str) -> None:
            with self.subTest(block=b.where()):
                self.check_program(b, box, pkg)
            checked.append(b)

        def console(b: Block, pkg: str) -> None:
            with self.subTest(block=b.where()):
                self.assertTrue(pkg, f"{b.where()}: a console block needs a program or cwd= before it")
                for c in commands(b.body):
                    proc = box.run(pkg, c.text)
                    self.assertEqual(proc.returncode, c.status, f"{b.where()}: `{c.text}`\n{proc.stdout}")
                    self.assertEqual(proc.stdout, c.expected, f"{b.where()}: `{c.text}` prints otherwise (--update)")
                    checked.append(c)

        try:
            for page in pages():
                walk(page, box, program, console)
        finally:
            box.close()
        self.assertGreater(len(checked), 20)

    def check_program(self, b: Block, box: Sandbox, pkg: str) -> None:
        if "fails" in b.attrs:
            proc = box.run(pkg, "charmi check --error-format json")
            d = first_diagnostic(proc.stdout)
            self.assertEqual(proc.returncode, 1, f"{b.where()}: must be refused\n{proc.stdout}")
            self.assertEqual(d and d["code"], b.attrs["fails"], f"{b.where()}: first diagnostic\n{proc.stdout}")
            return
        if "check" in b.attrs:
            verb = "check"
        elif MAIN.search(b.body):
            verb = "run"
        else:
            verb = "test" if TEST_ITEM.search(b.body) else "check"
        proc = box.run(pkg, f"charmi {verb}")
        self.assertEqual(proc.returncode, 0, f"{b.where()}: `charmi {verb}` exit {proc.returncode}\n{proc.stdout}")

    def test_error_page_quotes_the_compiler(self):
        page = read(ERRORS_PAGE)
        box = Sandbox(compiler())
        try:
            for name in sorted(os.listdir(ERROR_REPROS)):
                with self.subTest(repro=name):
                    code, words = self.trigger(box, os.path.join(ERROR_REPROS, name))
                    self.assertEqual(code, first_line_code(os.path.join(ERROR_REPROS, name)), words)
                    self.assertIn(words, page, f"{name}: errors.md does not quote `{words}`")
        finally:
            box.close()

    def trigger(self, box: Sandbox, path: str) -> tuple[str, str]:
        """(code, words) of what the repro makes the compiler (or the program) say first."""
        pkg = os.path.basename(path).removesuffix(".charmi")
        if os.path.isdir(path):
            shutil.copytree(path, box.package(pkg), dirs_exist_ok=True)
        else:
            box.write(pkg, "charmi.toml", f'[package]\nname = "{pkg}"\nversion = "0.1.0"\n')
            box.write(pkg, "src/main.charmi", read(path))
        if read(repro_main(path)).startswith("// run"):
            proc = subprocess.run(["bash", "-c", "charmi run"], cwd=box.package(pkg), env=box.env, text=True,
                                  capture_output=True, timeout=TIMEOUT)
            line = proc.stderr.split("\n", 1)[0]
            return f"exit {proc.returncode}", LOCATION.sub("", line)
        proc = box.run(pkg, "charmi check --error-format json")
        d = first_diagnostic(proc.stdout)
        self.assertIsNotNone(d, f"{path}: no diagnostic\n{proc.stdout}")
        quote = QUOTE.search(read(repro_main(path)))
        if quote:  # the part of a message that does not depend on where std is
            self.assertTrue(d["message"].startswith(quote.group(1)), d["message"])
            return d["code"], quote.group(1)
        return d["code"], d["message"]


def update() -> None:
    """Rewrites the output under each console command with what the command prints."""
    charmi = compiler()
    if not charmi:
        sys.exit("no compiler")
    box = Sandbox(charmi)
    try:
        for page in pages():
            edits = []

            def console(b: Block, pkg: str) -> None:
                out = ""
                for c in commands(b.body):
                    proc = box.run(pkg, c.text)
                    status = f"[exit {proc.returncode}]\n" if proc.returncode else ""
                    out += f"$ {c.text}\n{proc.stdout}{status}"
                edits.append((b.start, b.end, out))

            walk(page, box, lambda b, pkg: None, console)
            text = read(page)
            for start, end, out in reversed(edits):
                text = text[:start] + out + text[end:]
            with open(page, "w", encoding="utf-8") as f:
                f.write(text)
            print(f"{os.path.relpath(page, ROOT)}: {len(edits)} console block(s) refreshed")
    finally:
        box.close()


if __name__ == "__main__":
    if sys.argv[1:2] == ["--update"]:
        update()
    else:
        unittest.main()
