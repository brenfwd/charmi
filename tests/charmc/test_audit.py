"""Tests for `charmi audit` on [build] c_sources, system_libs, and generate (phase 12h)."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)

from tests import compiler as _compiler  # noqa: E402


class AuditBuildTests(unittest.TestCase):
    def setUp(self) -> None:
        self._td = tempfile.TemporaryDirectory(prefix="charmi-audit-12h-")
        self.tmp = self._td.name

    def tearDown(self) -> None:
        self._td.cleanup()

    def write(self, rel: str, text: str) -> str:
        p = os.path.join(self.tmp, rel)
        os.makedirs(os.path.dirname(p), exist_ok=True)
        with open(p, "w", encoding="utf-8") as f:
            f.write(text)
        return p

    def make_pkg(self) -> str:
        self.write(
            "dep/charmi.toml",
            '[package]\nname = "dep"\nversion = "0.1.0"\n'
            '[build]\n'
            'c_sources = ["c/*.c"]\n'
            'system_libs = ["sqlite3"]\n'
            '[[build.generate]]\n'
            'name = "depgen"\n'
            'module = "gen.make"\n'
            'inputs = ["data/*.txt"]\n',
        )
        self.write("dep/c/helper.c", "int dep_c(void) { return 7; }\n")
        self.write("dep/data/val.txt", "7\n")
        self.write(
            "dep/src/gen/make.charmi",
            'import std.build.gen\n'
            'pub fn generate(comptime input: gen.GenInput) void {\n'
            '    let _ = input.read("data/val.txt")\n'
            '    gen.write("dep_tbl.charmi", "pub const V: i32 = 7\\n")\n'
            '}\n',
        )
        self.write(
            "dep/src/main.charmi",
            'import dep_tbl\n'
            'extern "c" {\n'
            '    fn dep_c() i32\n'
            '}\n'
            'pub fn val() i32 { dep_tbl.V +% unsafe { dep_c() } }\n',
        )

        self.write(
            "app/charmi.toml",
            '[package]\nname = "app"\nversion = "0.1.0"\n'
            '[dependencies]\ndep = { path = "../dep" }\n'
            '[build]\n'
            'c_sources = ["src/*.c"]\n'
            '[[build.generate]]\n'
            'name = "tables"\n'
            'module = "tools.tables"\n'
            'inputs = ["data/*.csv"]\n',
        )
        self.write("app/src/app.c", "int app_c(void) { return 35; }\n")
        self.write("app/data/n.csv", "1\n")
        self.write(
            "app/src/tools/tables.charmi",
            'import std.build.gen\n'
            'pub fn generate(comptime input: gen.GenInput) void {\n'
            '    let _ = input.read("data/n.csv")\n'
            '    gen.write("tables.charmi", "pub const N: i32 = 35\\n")\n'
            '}\n',
        )
        self.write(
            "app/src/main.charmi",
            'import dep.main as dm\nimport tables\n'
            'extern "c" {\n'
            '    fn app_c() i32\n'
            '}\n'
            'pub fn main() i32 { dm.val() +% tables.N +% unsafe { app_c() } }\n',
        )
        return os.path.join(self.tmp, "app")

    def run_audit(self, *args: str, cwd: str) -> subprocess.CompletedProcess[str]:
        env = os.environ.copy()
        env["XDG_CACHE_HOME"] = os.path.join(self.tmp, "xdg")
        return subprocess.run(
            _compiler.command() + ["audit", *args],
            cwd=cwd,
            env=env,
            stdin=subprocess.DEVNULL,
            capture_output=True,
            text=True,
            timeout=120,
        )

    def test_audit_lists_c_sources_system_libs_and_generators(self) -> None:
        app = self.make_pkg()
        r = self.run_audit(cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("c source src/*.c", r.stdout)
        self.assertIn("generator tables (module tools.tables)", r.stdout)
        self.assertIn("c source c/*.c", r.stdout)
        self.assertIn("system lib sqlite3", r.stdout)
        self.assertIn("generator depgen (module gen.make)", r.stdout)

    def test_audit_json_reports_native_and_generators_for_root_and_deps(self) -> None:
        app = self.make_pkg()
        r = self.run_audit("--format=json", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        data = json.loads(r.stdout)
        ffi = data.get("ffi", [])
        kinds_names = {(e["kind"], e["name"]) for e in ffi}
        self.assertIn(("c_source", "src/*.c"), kinds_names)
        self.assertIn(("c_source", "c/*.c"), kinds_names)
        self.assertIn(("system_lib", "sqlite3"), kinds_names)
        self.assertIn(("generator", "tables"), kinds_names)
        self.assertIn(("generator", "depgen"), kinds_names)


if __name__ == "__main__":
    unittest.main()
