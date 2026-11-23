"""Every `module.name` that a Python file in the repository reads from one of our own script modules
(tools/*.py, scripts/*.py, imported by putting their directory on sys.path) names something that module
defines.  Python only finds a removed or renamed helper when the line runs: D-3353 removed
`wasm_seed.manifest_commit` and editors/vscode/scripts/bundle_server.py --from-seed failed only in the gate's
`vscode` stage.  Static (ast), so no script is imported or run.
"""

from __future__ import annotations

import ast
import os
import unittest

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
MODULE_DIRS = ["tools", "scripts"]
CALLER_DIRS = ["tools", "scripts", "editors", "tests", "bootstrap"]
SKIP_DIRS = {"node_modules", "build", ".git", "dist", "__pycache__"}


def local_modules() -> dict[str, str]:
    """Module name -> path, for the script modules other files import by name."""
    mods: dict[str, str] = {}
    for d in MODULE_DIRS:
        if not os.path.isdir(os.path.join(REPO, d)):
            continue  # `scripts/` is gone: its modules live in tools/
        for name in os.listdir(os.path.join(REPO, d)):
            if name.endswith(".py"):
                mods[name[:-3]] = os.path.join(REPO, d, name)
    return mods


def _bound_names(stmts: list[ast.stmt], out: set[str]) -> None:
    """The names a module's top level binds, through `if`/`try`/`with` blocks."""
    for s in stmts:
        if isinstance(s, (ast.FunctionDef, ast.AsyncFunctionDef, ast.ClassDef)):
            out.add(s.name)
        elif isinstance(s, (ast.Assign, ast.AnnAssign, ast.AugAssign)):
            targets = s.targets if isinstance(s, ast.Assign) else [s.target]
            for t in targets:
                out.update(n.id for n in ast.walk(t) if isinstance(n, ast.Name))
        elif isinstance(s, (ast.Import, ast.ImportFrom)):
            out.update((a.asname or a.name).split(".")[0] for a in s.names)
        for block in ("body", "orelse", "finalbody"):
            if isinstance(s, (ast.If, ast.Try, ast.With)) and hasattr(s, block):
                _bound_names(getattr(s, block), out)
        for h in getattr(s, "handlers", []):
            _bound_names(h.body, out)


def module_names(path: str) -> set[str] | None:
    """The module's top-level names, or None when a module `__getattr__` makes any name valid."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    names: set[str] = set()
    _bound_names(tree.body, names)
    return None if "__getattr__" in names else names


def python_files() -> list[str]:
    files = []
    for d in CALLER_DIRS:
        for dirpath, dirnames, filenames in os.walk(os.path.join(REPO, d)):
            dirnames[:] = [n for n in dirnames if n not in SKIP_DIRS]
            files.extend(os.path.join(dirpath, n) for n in filenames if n.endswith(".py"))
    return sorted(files)


def unresolved_references(path: str, mods: dict[str, str]) -> list[str]:
    """`file:line: alias.name` for each attribute of an imported local module that the module lacks."""
    with open(path, encoding="utf-8") as f:
        tree = ast.parse(f.read(), path)
    aliases = {(a.asname or a.name): a.name for n in ast.walk(tree) if isinstance(n, ast.Import)
               for a in n.names if a.name in mods}
    missing = []
    for n in ast.walk(tree):
        if isinstance(n, ast.Attribute) and isinstance(n.value, ast.Name) and n.value.id in aliases:
            names = module_names(mods[aliases[n.value.id]])
            if names is not None and n.attr not in names:
                missing.append(f"{os.path.relpath(path, REPO)}:{n.lineno}: {n.value.id}.{n.attr}")
    return missing


class ToolImportTests(unittest.TestCase):
    def test_local_module_attributes_resolve(self) -> None:
        mods = local_modules()
        missing = [m for p in python_files() for m in unresolved_references(p, mods)]
        self.assertEqual(missing, [], "names read from tools/ or scripts/ modules that they do not define")

    def test_bundle_server_is_checked(self) -> None:
        # The file that motivated this test reads wasm_seed's helpers; keep it in the scan.
        path = os.path.join(REPO, "editors", "vscode", "scripts", "bundle_server.py")
        self.assertIn(path, python_files())
        self.assertIn("manifest_commit", module_names(local_modules()["wasm_seed"]) or set())


if __name__ == "__main__":
    unittest.main()
