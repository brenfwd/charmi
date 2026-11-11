"""docs/by-example: every page's program compiles, runs and prints what the page shows.

Each page ``docs/by-example/NN-topic.md`` shows ``NN-topic.charmi`` in its first ```` ```charmi ```` block and the
output in a ```` ```console ```` block whose first line is the command, ``$ charmi run NN-topic.charmi`` (optionally
``-- ARGS``) or ``$ charmi test NN-topic.charmi`` or ``$ charmi bench NN-topic.charmi --list`` (benchmark times vary, so only
the list is checked).  The test checks that the block equals the file, runs the command
in a fresh directory holding a copy of the file, and compares stdout with the rest of the console block.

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

DIR = os.path.join(ROOT, "docs", "by-example")
CODE = re.compile(r"^(```+)charmi\n(.*?)^\1\n", re.S | re.M)  # four backticks when the code holds three
CONSOLE = re.compile(r"```console\n\$ (charmi [^\n]*)\n(.*?)```\n", re.S)
TIMEOUT = 300


def programs() -> list[str]:
    return sorted(f[:-len(".charmi")] for f in os.listdir(DIR) if re.match(r"\d\d-.*\.charmi$", f))


def run_page(name: str, command: str) -> subprocess.CompletedProcess:
    """Runs the page's `charmi ...` command on a copy of its program in a fresh directory."""
    words = shlex.split(command)
    ok = words[:1] == ["charmi"] and len(words) >= 3 and words[2] == name + ".charmi"
    ok = ok and (words[1] in ("run", "test") or words[1:] == ["bench", name + ".charmi", "--list"])
    if not ok:
        raise ValueError(f"{name}: unsupported command `{command}`")
    tmp = tempfile.mkdtemp(prefix="by-example-")
    try:
        shutil.copy(os.path.join(DIR, name + ".charmi"), tmp)
        env = dict(os.environ, CHARMI_STDLIB=os.path.join(ROOT, "std"))
        return subprocess.run(compiler.command() + words[1:], cwd=tmp, capture_output=True, text=True,
                              timeout=TIMEOUT, env=env)
    finally:
        shutil.rmtree(tmp, ignore_errors=True)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


class ByExample(unittest.TestCase):
    def test_index_lists_every_page(self):
        index = read(os.path.join(DIR, "README.md"))
        for name in programs():
            self.assertIn(f"({name}.md)", index, f"README.md does not link {name}.md")

    def test_pages(self):
        names = programs()
        self.assertGreater(len(names), 0)
        for name in names:
            with self.subTest(page=name):
                page = read(os.path.join(DIR, name + ".md"))
                code = CODE.search(page)
                self.assertIsNotNone(code, f"{name}.md has no ```charmi block")
                self.assertEqual(code.group(2), read(os.path.join(DIR, name + ".charmi")),
                                 f"{name}.md's code differs from {name}.charmi (run with --update)")
                out = CONSOLE.search(page)
                self.assertIsNotNone(out, f"{name}.md has no ```console block")
                proc = run_page(name, out.group(1))
                self.assertEqual(proc.returncode, 0, f"{name}: exit {proc.returncode}\n{proc.stderr}")
                self.assertEqual(proc.stdout, out.group(2), f"{name}: output differs from the page")


def update(names: list[str]) -> None:
    for name in names or programs():
        path = os.path.join(DIR, name + ".md")
        page = read(path)
        src = read(os.path.join(DIR, name + ".charmi"))
        fence = "````" if "```" in src else "```"
        page = CODE.sub(lambda _m: fence + "charmi\n" + src + fence + "\n", page, count=1)
        m = CONSOLE.search(page)
        if m is None:
            print(f"{name}: no console block", file=sys.stderr)
            continue
        proc = run_page(name, m.group(1))
        if proc.returncode != 0:
            print(f"{name}: exit {proc.returncode}\n{proc.stdout}{proc.stderr}", file=sys.stderr)
        page = page[:m.start(2)] + proc.stdout + page[m.end(2):]
        with open(path, "w", encoding="utf-8") as f:
            f.write(page)
        print(f"{name}: updated")


if __name__ == "__main__":
    if sys.argv[1:2] == ["--update"]:
        update(sys.argv[2:])
    else:
        unittest.main()
