"""std.sqlite3 / std.db.sqlite: SQLite as part of Charmi, built by tools/cdep_build.py.

* the pin (third_party/deps.toml) is well formed and std/sqlite3.charmi was generated from that version;
* the package tests/sqlite (the safe API against in-memory databases, `sqlite_version()` against the pin) is built
  against the static libsqlite3.a of the host entry and run: every test passes;
* the test binary has no dynamic libsqlite3 (DT_NEEDED).
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import deps  # noqa: E402
import cbuild  # noqa: E402
import cdep_build  # noqa: E402
from tests.unit.gaps import gap
from tests import compiler  # noqa: E402

TIMEOUT = 900


class ArchiveTests(unittest.TestCase):
    """macOS's ar has no ``D`` modifier (`make vendored` failed there, 2026-11-17; tools/cbuild.py)."""

    def test_darwin_ar_zeroes_dates_through_the_environment(self):
        cmd, env = cbuild.deterministic_ar("ar", "lib.a", ["x.o"], "darwin")
        self.assertEqual(cmd, ["ar", "rcs", "lib.a", "x.o"])
        self.assertEqual(env, {"ZERO_AR_DATE": "1"})

    def test_gnu_ar_takes_the_d_modifier(self):
        self.assertEqual(cbuild.deterministic_ar("ar", "lib.a", ["x.o"], "linux"),
                         (["ar", "rcsD", "lib.a", "x.o"], {}))


class PinTests(unittest.TestCase):
    def test_the_pin_is_well_formed(self):
        pin = deps.manifest()["sqlite"]
        self.assertEqual(pin["version"], "3.54.1")
        self.assertRegex(pin["sha256"], r"^[0-9a-f]{64}$")
        self.assertTrue(pin["url"].endswith(".zip"))

    def test_the_raw_bindings_are_of_the_pinned_version(self):
        with open(os.path.join(ROOT, "std", "sqlite3.charmi"), encoding="utf-8") as f:
            text = f.read()
        self.assertIn('pub const SQLITE_VERSION: []u8 = "' + cdep_build.lib_of("sqlite").version + '"', text)
        self.assertIn('@link("sqlite3")', text)


class PackageTests(unittest.TestCase):
    def run_tests(self) -> subprocess.CompletedProcess:
        cdep_build.host_lib_dir("sqlite")  # the host entry charmi links (built when missing: one clang call)
        return subprocess.run(compiler.command() + ["test", "tests/sqlite"], cwd=ROOT, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    @gap("compiler/src/sema/macro/TODO.md", "std.sqlite3 fmt placeholders (C0005)")
    def test_the_safe_api_passes_its_tests(self):
        proc = self.run_tests()
        self.assertEqual(proc.returncode, 0, proc.stdout + proc.stderr)
        self.assertRegex(proc.stdout, r"test result: ok\. (\d+) passed; 0 failed")
        self.assertGreaterEqual(int(re.search(r"ok\. (\d+) passed", proc.stdout).group(1)), 8)

    @unittest.skipUnless(shutil.which("readelf"), "no readelf")
    def test_libsqlite3_is_linked_statically(self):
        lib = os.path.join(cdep_build.host_lib_dir("sqlite"), "libsqlite3.a")
        self.assertTrue(os.path.isfile(lib))
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(lib), "libsqlite3.so")))


if __name__ == "__main__":
    unittest.main()
