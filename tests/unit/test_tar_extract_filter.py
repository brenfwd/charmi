"""Lint: every tarfile extraction in the repository's Python passes ``filter=`` (``"data"`` for anything downloaded).

Without a filter, ``TarFile.extractall`` writes members named ``../x`` or ``/etc/x``, follows links planted by
earlier members and keeps set-uid bits: an archive from a mirror can write outside its directory (CVE-2007-4559).
PEP 706's ``filter="data"`` refuses all of these.  The rule: a ``.extract`` or ``.extractall`` call on a name bound
by ``with tarfile.open(...) as NAME``, or on ``tarfile.open(...)`` itself, has a ``filter`` keyword."""

from __future__ import annotations

import ast
import os
import unittest

ROOT = os.path.normpath(os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", ".."))
# The Python of the tooling; charmi/ and the vendored trees hold none of ours.
SCANNED = ("tools", "bootstrap", "tests")
SKIPPED_DIRS = {"__pycache__", ".venv", "node_modules"}


def is_tarfile_open(node: ast.AST) -> bool:
    return (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute) and node.func.attr == "open"
            and isinstance(node.func.value, ast.Name) and node.func.value.id == "tarfile")


def unfiltered_extractions(source: str) -> list[int]:
    """The lines of tarfile extractions in ``source`` that pass no ``filter``."""
    tree = ast.parse(source)
    archives: set[str] = set()
    for node in ast.walk(tree):
        if isinstance(node, (ast.With, ast.AsyncWith)):
            for item in node.items:
                if is_tarfile_open(item.context_expr) and isinstance(item.optional_vars, ast.Name):
                    archives.add(item.optional_vars.id)
        elif isinstance(node, ast.Assign) and is_tarfile_open(node.value):
            archives.update(t.id for t in node.targets if isinstance(t, ast.Name))
    lines = []
    for node in ast.walk(tree):
        if not (isinstance(node, ast.Call) and isinstance(node.func, ast.Attribute)):
            continue
        if node.func.attr not in ("extract", "extractall"):
            continue
        receiver = node.func.value
        on_tar = is_tarfile_open(receiver) or (isinstance(receiver, ast.Name) and receiver.id in archives)
        if on_tar and not any(k.arg == "filter" for k in node.keywords):
            lines.append(node.lineno)
    return sorted(lines)


def python_files() -> list[str]:
    out = []
    for top in SCANNED:
        path = os.path.join(ROOT, top)
        if os.path.isfile(path):
            out.append(path)
            continue
        for d, dirs, files in os.walk(path):
            dirs[:] = [x for x in dirs if x not in SKIPPED_DIRS]
            out.extend(os.path.join(d, f) for f in files if f.endswith(".py"))
    return sorted(out)


class TarExtractFilterTest(unittest.TestCase):
    def test_the_rule_finds_an_unfiltered_extraction(self):
        bad = "import tarfile\nwith tarfile.open(p) as t:\n    t.extractall(out)\ntarfile.open(p).extract(m)\n"
        self.assertEqual(unfiltered_extractions(bad), [3, 4])
        good = "import tarfile\nwith tarfile.open(p) as t:\n    t.extractall(out, filter='data')\n"
        self.assertEqual(unfiltered_extractions(good), [])
        zipped = "import zipfile\nwith zipfile.ZipFile(p) as z:\n    z.extractall(out)\n"
        self.assertEqual(unfiltered_extractions(zipped), [])

    def test_no_unfiltered_tar_extraction_in_the_tooling(self):
        found = []
        for path in python_files():
            with open(path, encoding="utf-8") as f:
                try:
                    lines = unfiltered_extractions(f.read())
                except SyntaxError:
                    continue
            found.extend(f"{os.path.relpath(path, ROOT)}:{n}" for n in lines)
        self.assertEqual(found, [], "tarfile extraction without filter= (use filter=\"data\")")


if __name__ == "__main__":
    unittest.main()
