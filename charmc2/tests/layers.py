"""Layering of charmc2/src (PLAN.md section 4), checked from the import lines alone: no compiler needed.

A file may import from its own directory, from a directory of the same or a lower layer, and from `std`.  An import
of a higher layer, of `charmc`, or of a directory the table does not list is a violation.  `src/main.charmi` sits
above every layer and may import anything listed.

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
PLAN = os.path.join(CHARMC2, "PLAN.md")

TABLE_ROW = re.compile(r"^\|\s*(\d+)\s*\|([^|]*)\|")
DIRECTORY = re.compile(r"`([a-z_]+)/`")
IMPORT = re.compile(r"^\s*(?:pub\s+)?import\s+(\S+)", re.MULTILINE)
ENTRY = "main.charmi"
EXTERNAL = ("std",)


def read_layers(plan_text: str) -> dict[str, int]:
    """Directory name -> layer, from the rows of the directory map in PLAN.md section 4."""
    layers: dict[str, int] = {}
    for line in plan_text.splitlines():
        row = TABLE_ROW.match(line)
        if row is None:
            continue
        for name in DIRECTORY.findall(row.group(2)):
            layers[name] = int(row.group(1))
    return layers


def module_of(importer_dir: str, target: str) -> str | None:
    """The absolute module path (dotted, below the source root) an import names; None when a relative path leaves
    the source root.  `importer_dir` is the importing file's directory relative to the source root, '/'-separated."""
    if not target.startswith("."):
        return target
    parts = [p for p in importer_dir.split("/") if p]
    for step in target.split("/"):
        if step == "..":
            if not parts:
                return None
            parts.pop()
        elif step not in (".", ""):
            parts.append(step)
    return ".".join(parts)


def violations_in(root: str, layers: dict[str, int]) -> list[str]:
    """One message per violating import of a `.charmi` file below `root`, in path order."""
    found: list[str] = []
    for folder, dirs, files in os.walk(root):
        dirs.sort()
        for name in sorted(files):
            if name.endswith(".charmi"):
                found += file_violations(root, os.path.join(folder, name), layers)
    return found


def file_violations(root: str, path: str, layers: dict[str, int]) -> list[str]:
    rel = os.path.relpath(path, root).replace(os.sep, "/")
    own = rel.split("/")[0] if "/" in rel else None
    if own is None and rel != ENTRY:
        return [f"{rel}: a file outside every directory of the table (only {ENTRY} may sit in the source root)"]
    if own is not None and own not in layers:
        return [f"{rel}: the directory {own}/ is not in the table of PLAN.md section 4"]
    with open(path, encoding="utf-8") as f:
        text = f.read()
    out = []
    for target in IMPORT.findall(text):
        why = import_problem(rel, own, target, layers)
        if why:
            out.append(f"{rel}: `import {target}`: {why}")
    return out


def import_problem(rel: str, own: str | None, target: str, layers: dict[str, int]) -> str:
    """Why importing `target` from file `rel` (in directory `own`, None for the entry file) is wrong; "" when fine."""
    module = module_of(os.path.dirname(rel), target)
    if module is None:
        return "a relative path that leaves the source root"
    top = module.split(".")[0]
    if top in EXTERNAL or top == own:
        return ""
    if top == "charmc":
        return "charmc2 never imports the previous compiler"
    if top not in layers:
        return f"{top}/ is not in the table of PLAN.md section 4"
    if own is not None and layers[top] > layers[own]:
        return f"{top}/ (layer {layers[top]}) is above {own}/ (layer {layers[own]})"
    return ""


def real_violations() -> list[str]:
    with open(PLAN, encoding="utf-8") as f:
        layers = read_layers(f.read())
    return violations_in(SRC, layers)


class RealTree(unittest.TestCase):
    def test_the_table_lists_every_source_directory(self) -> None:
        with open(PLAN, encoding="utf-8") as f:
            layers = read_layers(f.read())
        self.assertGreaterEqual(len(layers), 20)
        on_disk = {d for d in os.listdir(SRC) if os.path.isdir(os.path.join(SRC, d))}
        self.assertEqual(sorted(on_disk - set(layers)), [])

    def test_no_import_goes_up_or_out(self) -> None:
        self.assertEqual(real_violations(), [])


TABLE = {"base": 0, "source": 1, "syntax": 2, "sema": 5, "cli": 11}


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
            "sema/q/b.charmi": "pub import syntax.tree\nimport sema.x\nimport ../../base/ids\n",
            "main.charmi": "import cli.main\n",
        }
        self.assertEqual(self.check(files), [])

    def test_a_higher_layer_fails(self) -> None:
        got = self.check({"syntax/a.charmi": "import sema.query\n"})
        self.assertEqual(len(got), 1)
        self.assertIn("above", got[0])

    def test_a_relative_import_of_a_higher_layer_fails(self) -> None:
        self.assertEqual(len(self.check({"base/a.charmi": "import ../cli/main\n"})), 1)

    def test_the_previous_compiler_fails(self) -> None:
        got = self.check({"base/a.charmi": "import charmc.codes\n"})
        self.assertIn("previous compiler", got[0])

    def test_an_unlisted_directory_fails(self) -> None:
        self.assertEqual(len(self.check({"base/a.charmi": "import mystery.x\n"})), 1)
        self.assertEqual(len(self.check({"mystery/a.charmi": "import base.x\n"})), 1)

    def test_a_stray_file_in_the_source_root_fails(self) -> None:
        self.assertEqual(len(self.check({"extra.charmi": "import base.x\n"})), 1)

    def test_a_relative_path_leaving_the_root_fails(self) -> None:
        self.assertEqual(len(self.check({"base/a.charmi": "import ../../x\n"})), 1)


if __name__ == "__main__":
    unittest.main()
