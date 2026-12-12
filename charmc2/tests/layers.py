"""Layering of charmc2/src (PLAN.md section 1), checked from the import lines alone: no compiler needed.

The rule is the table `layers.tsv`: a file may import its own directory, `std`, and the directories its directory
lists.  Any other import, an import of `charmc`, a directory the table does not list, and a cycle in the table are
failures.  `src/main.charmi` may import only `cli`.

Run: `python3 charmc2/tests/layers.py` (or `./x next lint`).
"""

from __future__ import annotations

import os
import re
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
CHARMC2 = os.path.dirname(HERE)
SRC = os.path.join(CHARMC2, "src")
TABLE_FILE = os.path.join(HERE, "layers.tsv")

IMPORT = re.compile(r"^\s*(?:pub\s+)?import\s+(\S+)", re.MULTILINE)
ENTRY = "main.charmi"
ENTRY_MAY_IMPORT = ("cli",)
EXTERNAL = "std"

Table = dict[str, frozenset[str]]


def read_table(text: str) -> Table:
    """Directory (below the source root, '/'-separated) -> the directories it may import."""
    table: Table = {}
    for line in text.splitlines():
        if line.strip() and not line.startswith("#"):
            name, _, deps = line.partition("\t")
            table[name] = frozenset(deps.split())
    return table


def owner(table: Table, parts: list[str]) -> str | None:
    """The deepest directory of the table that holds a path (or a module path) of these components."""
    for n in range(len(parts), 0, -1):
        if "/".join(parts[:n]) in table:
            return "/".join(parts[:n])
    return None


def module_parts(importer_dir: str, target: str) -> list[str] | None:
    """The components of the module path an import names, below the source root; None when a relative path leaves
    the root.  `importer_dir` is the importing file's directory relative to the root."""
    if not target.startswith("."):
        return target.split(".")
    parts = [p for p in importer_dir.split("/") if p]
    for step in target.split("/"):
        if step == "..":
            if not parts:
                return None
            parts.pop()
        elif step not in (".", ""):
            parts.append(step)
    return parts


def table_problems(table: Table) -> list[str]:
    """Edges to unknown directories, and one cycle if there is one."""
    found = [f"{k}: lists {d}, which has no line" for k, ds in sorted(table.items()) for d in sorted(ds) if d not in table]
    state: dict[str, int] = {}

    def visit(k: str, path: list[str]) -> None:
        if state.get(k) == 2 or found and found[-1].startswith("cycle"):
            return
        if state.get(k) == 1:
            found.append("cycle: " + " -> ".join(path[path.index(k):] + [k]))
            return
        state[k] = 1
        for d in sorted(table.get(k, ())):
            visit(d, path + [d])
        state[k] = 2

    for k in sorted(table):
        visit(k, [k])
    return found


def violations_in(root: str, table: Table) -> list[str]:
    """One message per violating file or import below `root`, in path order."""
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".charmi"):
                found += file_violations(root, os.path.join(folder, name), table)
    return found


def file_violations(root: str, path: str, table: Table) -> list[str]:
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    directory = os.path.dirname(rel)
    own = owner(table, directory.split("/")) if directory else None
    if rel != ENTRY and own is None:
        return [f"{rel}: not inside a directory of layers.tsv (only {ENTRY} may sit in the source root)"]
    allowed = frozenset(ENTRY_MAY_IMPORT) if own is None else table[own] | {own}
    with open(path, encoding="utf-8") as f:
        text = f.read()
    out = []
    for target in IMPORT.findall(text):
        why = import_problem(table, directory, allowed, target)
        if why:
            out.append(f"{rel}: `import {target}`: {why}")
    return out


def import_problem(table: Table, directory: str, allowed: frozenset[str], target: str) -> str:
    """Why a file in `directory` (allowed to import `allowed`) may not import `target`; "" when it may."""
    parts = module_parts(directory, target)
    if parts is None:
        return "a relative path that leaves the source root"
    if parts[0] == EXTERNAL:
        return ""
    if parts[0] == "charmc":
        return "charmc2 never imports the previous compiler"
    imported = owner(table, parts)
    if imported is None:
        return f"{parts[0]}/ is not a directory of layers.tsv"
    if imported not in allowed:
        return f"{imported} is not among the directories its own directory may import"
    return ""


def read_real_table() -> Table:
    with open(TABLE_FILE, encoding="utf-8") as f:
        return read_table(f.read())


class RealTree(unittest.TestCase):
    def test_the_table_is_sound(self) -> None:
        table = read_real_table()
        self.assertGreaterEqual(len(table), 40)
        self.assertEqual(table_problems(table), [])
        self.assertEqual(table["base"], frozenset())

    def test_every_source_directory_has_a_line(self) -> None:
        table = read_real_table()
        on_disk = {d for d in os.listdir(SRC) if os.path.isdir(os.path.join(SRC, d))}
        self.assertEqual(sorted(on_disk - set(table)), [])

    def test_no_import_is_outside_the_table(self) -> None:
        self.assertEqual(violations_in(SRC, read_real_table()), [])


TABLE = read_table("base\t\nsource\tbase\nsyntax\tbase source\nsema\tsema/query base\nsema/query\tbase\ncli\tsyntax\n")


class Detection(unittest.TestCase):
    """The check fails on planted violations (and not on legal imports)."""

    def check(self, files: dict[str, str]) -> list[str]:
        with tempfile.TemporaryDirectory(prefix="layers-") as root:
            for rel, text in files.items():
                path = os.path.join(root, rel)
                os.makedirs(os.path.dirname(path), exist_ok=True)
                with open(path, "w", encoding="utf-8") as f:
                    f.write(text)
            return violations_in(root, TABLE)

    def test_legal_imports_pass(self) -> None:
        files = {
            "syntax/a.charmi": "import base.ids\nimport std.mem\nimport source.span\nimport syntax.b\n",
            "sema/a.charmi": "pub import sema.query.table\nimport ./b\nimport ../base/ids\n",
            "main.charmi": "import cli.main\n",
        }
        self.assertEqual(self.check(files), [])

    def test_an_import_missing_from_the_table_fails(self) -> None:
        got = self.check({"source/a.charmi": "import syntax.tree\n"})
        self.assertEqual(len(got), 1)
        self.assertIn("syntax", got[0])

    def test_a_child_does_not_import_its_parent(self) -> None:
        self.assertEqual(len(self.check({"sema/query/a.charmi": "import sema.b\n"})), 1)

    def test_a_relative_import_is_checked_too(self) -> None:
        self.assertEqual(len(self.check({"base/a.charmi": "import ../cli/main\n"})), 1)

    def test_the_previous_compiler_fails(self) -> None:
        got = self.check({"base/a.charmi": "import charmc.codes\n"})
        self.assertIn("previous compiler", got[0])

    def test_an_unlisted_directory_fails(self) -> None:
        self.assertEqual(len(self.check({"base/a.charmi": "import mystery.x\n"})), 1)
        self.assertEqual(len(self.check({"mystery/a.charmi": "import base.x\n"})), 1)

    def test_the_entry_file_imports_only_cli(self) -> None:
        self.assertEqual(len(self.check({"main.charmi": "import syntax.tree\n"})), 1)

    def test_a_stray_file_in_the_source_root_fails(self) -> None:
        self.assertEqual(len(self.check({"extra.charmi": "import base.x\n"})), 1)

    def test_a_relative_path_leaving_the_root_fails(self) -> None:
        self.assertEqual(len(self.check({"base/a.charmi": "import ../../x\n"})), 1)

    def test_a_cycle_in_the_table_fails(self) -> None:
        cyclic = read_table("a\tb\nb\tc\nc\ta\n")
        self.assertTrue(table_problems(cyclic)[0].startswith("cycle"))
        self.assertEqual(table_problems(read_table("a\tb\nb\t\n")), [])
        self.assertEqual(len(table_problems(read_table("a\tzzz\n"))), 1)


if __name__ == "__main__":
    unittest.main()
