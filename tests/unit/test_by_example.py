"""docs/by-example: every page's program compiles, runs and prints what the page shows.

A single-file page ``docs/by-example/NN-topic.md`` shows ``NN-topic.charmi`` in its first ```` ```charmi ```` block.
A package page (several modules, ``charmi.toml``, embedded data) is a directory ``NN-topic/`` beside ``NN-topic.md``:
every file of the package is shown in a block (``charmi``, ``toml``, ``text``, ``html`` ...) whose first line before the
fence is the file's path in backticks, e.g. `` `src/main.charmi` ``; the blocks must equal the files and show all of them.

Each ```` ```console ```` block starts with the command, which is run on a copy of the program in a fresh directory:
``$ charmi run NN-topic.charmi`` (optionally ``--target wasm32-wasi``, ``-- ARGS``), ``$ charmi test NN-topic.charmi`` or
``$ charmi bench NN-topic.charmi --list`` (benchmark times vary, so only the list is checked); for a package page
``$ charmi run`` or ``$ charmi test``.  The rest of the block is stdout.  A ``wasm32-wasi`` command needs LLVM-libc
built for wasm32 (``make vendored TARGETS=wasm32-wasi``; the page is skipped without it) and runs under wasmtime, or
under bootstrap/wasm.c when there is none.

After editing a program, refresh its page with
``uv run python -m tests.unit.test_by_example --update [NN-topic ...]`` and read the diff.
"""

from __future__ import annotations

import os
import re
import shlex
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402
from tests.unit.gaps import gap
from tests.unit import test_wasm  # noqa: E402  (the WASI SDK and interpreter helpers)

DIR = os.path.join(ROOT, "docs", "by-example")
CODE = re.compile(r"^(```+)charmi\n(.*?)^\1\n", re.S | re.M)  # four backticks when the code holds three
FILE_BLOCK = re.compile(r"^`([^`\n]+)`\n(```+)(\w*)\n(.*?)^\2\n", re.S | re.M)  # a package file under its path
CONSOLE = re.compile(r"```console\n\$ (charmi [^\n]*)\n(.*?)```\n", re.S)
TIMEOUT = 300
WASM_TARGET = "wasm32-wasi"


def is_package(name: str) -> bool:
    return os.path.isfile(os.path.join(DIR, name, "charmi.toml"))


def programs() -> list[str]:
    """Every page's name: a `NN-topic.charmi` file or a `NN-topic/` package directory."""
    names = set()
    for f in os.listdir(DIR):
        if re.match(r"\d\d-.*\.charmi$", f):
            names.add(f[:-len(".charmi")])
        elif re.match(r"\d\d-", f) and is_package(f):
            names.add(f)
    return sorted(names)


def package_files(name: str) -> list[str]:
    """The package's files as `/`-separated paths below its directory, sorted (build output left out)."""
    root = os.path.join(DIR, name)
    out = []
    for base, dirs, files in os.walk(root):
        dirs[:] = [d for d in dirs if d != "target"]
        out += [os.path.relpath(os.path.join(base, f), root).replace(os.sep, "/") for f in files]
    return sorted(out)


def command_ok(name: str, words: list[str]) -> bool:
    if is_package(name):
        return words[:1] == ["charmi"] and words[1:2] in (["run"], ["test"])
    if words[:1] != ["charmi"] or len(words) < 3 or words[2] != name + ".charmi":
        return False
    return words[1] in ("run", "test") or words[1:] == ["bench", name + ".charmi", "--list"]


def wasm_env(env: dict[str, str]) -> None:
    """A `charmi run --target wasm32-wasi` needs a WASI runtime: wasmtime, else the bootstrap's interpreter."""
    if "CHARMI_WASM_RUNNER" not in env and shutil.which("wasmtime") is None:
        env["CHARMI_WASM_RUNNER"] = test_wasm.interpreter() + " --dir ."


def run_page(name: str, command: str) -> subprocess.CompletedProcess:
    """Runs the page's `charmi ...` command on a copy of its program in a fresh directory."""
    words = shlex.split(command)
    if not command_ok(name, words):
        raise ValueError(f"{name}: unsupported command `{command}`")
    # Three levels below the repository root, as docs/by-example/NN-topic/ is, so a page's relative paths hold.
    scratch = os.path.join(ROOT, "build", "by-example")
    os.makedirs(scratch, exist_ok=True)
    tmp = tempfile.mkdtemp(prefix="page-", dir=scratch)
    try:
        if is_package(name):
            shutil.copytree(os.path.join(DIR, name), tmp, dirs_exist_ok=True,
                            ignore=shutil.ignore_patterns("target"))
        else:
            shutil.copy(os.path.join(DIR, name + ".charmi"), tmp)
        env = dict(os.environ, CHARMI_STDLIB=os.path.join(ROOT, "std"))
        if WASM_TARGET in words:
            wasm_env(env)
        return subprocess.run(compiler.command() + words[1:], cwd=tmp, capture_output=True, text=True,
                              timeout=TIMEOUT, env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def fence(text: str) -> str:
    return "````" if "```" in text else "```"  # four backticks when the code holds three


class ByExample(unittest.TestCase):
    def test_index_lists_every_page(self):
        index = read(os.path.join(DIR, "README.md"))
        for name in programs():
            self.assertIn(f"({name}.md)", index, f"README.md does not link {name}.md")

    def check_code(self, name: str, page: str) -> None:
        if not is_package(name):
            code = CODE.search(page)
            self.assertIsNotNone(code, f"{name}.md has no ```charmi block")
            self.assertEqual(code.group(2), read(os.path.join(DIR, name + ".charmi")),
                             f"{name}.md's code differs from {name}.charmi (run with --update)")
            return
        shown = {}
        for m in FILE_BLOCK.finditer(page):
            self.assertNotIn(m.group(1), shown, f"{name}.md shows {m.group(1)} twice")
            shown[m.group(1)] = m.group(4)
        self.assertEqual(sorted(shown), package_files(name), f"{name}.md must show every file of {name}/")
        for path, text in shown.items():
            self.assertEqual(text, read(os.path.join(DIR, name, path)),
                             f"{name}.md's `{path}` differs from the file (run with --update)")

    def test_every_page_shows_its_program(self):
        """The page's code is its program, file for file (no compiler: preflight's lint runs it)."""
        names = programs()
        self.assertGreater(len(names), 0)
        for name in names:
            with self.subTest(page=name):
                self.check_code(name, read(os.path.join(DIR, name + ".md")))

    def test_programs_are_formatted(self):
        """`charmi fmt` leaves every page's program as it is (README "adding a page"), so a reader who formats
        the copied code sees no change; ci.sh and preflight check the tree too, this names the page."""
        proc = subprocess.run(compiler.command() + ["fmt", "--check", DIR], capture_output=True, text=True,
                              timeout=TIMEOUT, env=dict(os.environ, CHARMI_STDLIB=os.path.join(ROOT, "std")))
        self.assertEqual(proc.returncode, 0, f"run `./x fmt docs/by-example` and --update the pages\n{proc.stdout}")

    @gap("compiler/src/sema/TODO.md", "docs/by-example programs and `charmi test` names")
    def test_pages(self):
        names = programs()
        self.assertGreater(len(names), 0)
        for name in names:
            with self.subTest(page=name):
                page = read(os.path.join(DIR, name + ".md"))
                consoles = list(CONSOLE.finditer(page))
                self.assertTrue(consoles, f"{name}.md has no ```console block")
                for out in consoles:
                    if WASM_TARGET in out.group(1) and test_wasm.wasm_libc() is None:
                        self.skipTest("no LLVM-libc for wasm32 (build with `uv run --group libcbuild python tools/deps.py build llvm-libc-wasm`)")
                    proc = run_page(name, out.group(1))
                    self.assertEqual(proc.returncode, 0, f"{name}: exit {proc.returncode}\n{proc.stderr}")
                    self.assertEqual(proc.stdout, out.group(2), f"{name}: output of `{out.group(1)}` differs from the page")


def update(names: list[str]) -> None:
    for name in names or programs():
        path = os.path.join(DIR, name + ".md")
        page = read(path)
        if is_package(name):
            def show(m):
                text = read(os.path.join(DIR, name, m.group(1)))
                f = fence(text)
                return f"`{m.group(1)}`\n{f}{m.group(3)}\n{text}{f}\n"
            page = FILE_BLOCK.sub(show, page)
        else:
            src = read(os.path.join(DIR, name + ".charmi"))
            f = fence(src)
            page = CODE.sub(lambda _m: f + "charmi\n" + src + f + "\n", page, count=1)

        def run(m):
            proc = run_page(name, m.group(1))
            if proc.returncode != 0:
                print(f"{name}: exit {proc.returncode}\n{proc.stdout}{proc.stderr}", file=sys.stderr)
            return f"```console\n$ {m.group(1)}\n{proc.stdout}```\n"
        if CONSOLE.search(page) is None:
            print(f"{name}: no console block", file=sys.stderr)
            continue
        page = CONSOLE.sub(run, page)
        with open(path, "w", encoding="utf-8") as fh:
            fh.write(page)
        print(f"{name}: updated")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--update"]:
        update(sys.argv[2:])
    else:
        unittest.main()
