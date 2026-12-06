"""charmc links a `c-sources` vendored library (tools/cdep_build.py) only from the entry built from its own
third_party/deps.toml recipe: the entry's `INPUTS` file is `inputs_digest`, and charmc's table
(charmc/src/backend/staticlink/recipes.charmi) is generated from the same function.  A newer entry of another
recipe is never linked, and an architecture with no entry of this recipe is F0202 naming the build command
(fix-perf-3 and the aarch64 miss, 2026-12-06).  Entries here are fake directories: nothing is built."""

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import cdep_build  # noqa: E402
from tests.unit.test_static import clang, charmc, make_fake_cc, make_fake_libc, write  # noqa: E402

PROGRAM = """import std.db.sqlite
import std.heap

pub fn main() i32 {
    var conn = sqlite.Conn.open(heap.page(), ":memory:").ok() ?? return 1
    conn.close()
    0
}
"""
NO_ENTRY = "no vendored `libsqlite3.a`"
OTHER_RECIPE = "000000000000"
TRIPLE = {"x86_64": [], "aarch64": ["--target", "aarch64-linux"]}


class TableTests(unittest.TestCase):
    def test_the_generated_table_is_current(self):
        with open(cdep_build.RECIPES_PATH, encoding="utf-8") as f:
            self.assertEqual(f.read(), cdep_build.recipes_charmi(), "run `uv run python tools/cdep_build.py recipes`")

    def test_the_table_is_the_same_in_another_checkout(self):
        """The generator reads only the repository's own files: a copy at another path (as the queue's checkout is)
        yields the same table."""
        with tempfile.TemporaryDirectory(prefix="charmi-recipes-copy-") as other:
            shutil.copytree(os.path.join(ROOT, "tools"), os.path.join(other, "tools"),
                            ignore=shutil.ignore_patterns("__pycache__"))
            shutil.copytree(os.path.join(ROOT, "third_party", "patches"), os.path.join(other, "third_party", "patches"))
            shutil.copy(os.path.join(ROOT, "third_party", "deps.toml"), os.path.join(other, "third_party", "deps.toml"))
            code = "import sys; sys.path.insert(0, 'tools'); import cdep_build; sys.stdout.write(cdep_build.recipes_charmi())"
            out = subprocess.run([sys.executable, "-c", code], cwd=other, capture_output=True, text=True, check=True).stdout
        self.assertEqual(out, cdep_build.recipes_charmi())

    def test_the_digest_follows_the_recipe_and_the_target(self):
        lib = cdep_build.lib_of("sqlite")
        self.assertEqual(cdep_build.inputs_digest(lib, "x86_64"), cdep_build.inputs_digest(lib, "x86_64"))
        self.assertNotEqual(cdep_build.inputs_digest(lib, "x86_64"), cdep_build.inputs_digest(lib, "aarch64"))
        lib.defines = lib.defines + ["SQLITE_ENABLE_FTS5_X"]  # another lane's define: another recipe
        self.assertNotEqual(cdep_build.inputs_digest(lib, "x86_64"), cdep_build.inputs_digest(cdep_build.lib_of("sqlite"), "x86_64"))


@unittest.skipIf(clang() is None, "no clang to make a fake libc")
class LinkTests(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory(prefix="charmi-recipes-")
        self.addCleanup(tmp.cleanup)
        self.d = tmp.name
        self.cache = os.path.join(self.d, "cache")
        os.makedirs(self.cache)
        self.log = os.path.join(self.d, "cc.log")
        self.src = os.path.join(self.d, "main.charmi")
        write(self.src, PROGRAM)

    def entry(self, arch: str, rhash: str, inputs: str) -> str:
        """A complete fake sqlite entry (the link is the fake cc's, so its archive is empty) of the inputs digest."""
        lib = cdep_build.lib_of("sqlite")
        path = os.path.join(self.cache, cdep_build.entry_name(lib, arch, rhash))
        write(os.path.join(path, "lib", "libsqlite3.a"), "")
        write(os.path.join(path, "VERSION"), "sqlite fake\n")
        write(os.path.join(path, "INPUTS"), inputs + "\n")
        write(os.path.join(path, "COMPLETE"), "ok\n")
        return path

    def ours(self, arch: str) -> str:
        return cdep_build.inputs_digest(cdep_build.lib_of("sqlite"), arch)

    def build(self, arch: str) -> str:
        """charmc's output for a static link of the program for ``arch``."""
        libc = make_fake_libc(os.path.join(self.d, "libc-" + arch), arch)
        env = {"CC": make_fake_cc(self.d), "FAKE_CC_LOG": self.log, "CHARMI_LINKER": "cc",
               "CHARMI_LLVM_LIBC_CACHE": self.cache}
        r = charmc(["build", self.src, "--static", "--llvm-libc", libc, "-o", os.path.join(self.d, "out")] + TRIPLE[arch],
                   env_extra=env)
        return r.stdout + r.stderr

    def test_the_entry_of_this_recipe_is_linked_not_the_newer_one(self):
        mine = self.entry("x86_64", "aaaaaaaaaaaa", self.ours("x86_64"))
        self.entry("x86_64", "bbbbbbbbbbbb", OTHER_RECIPE)  # made later, by a lane with another define
        os.utime(os.path.join(mine, "COMPLETE"), (1, 1))
        self.assertNotIn(NO_ENTRY, self.build("x86_64"))  # (its empty archive then fails the symbol audit)

    def test_only_another_recipe_names_the_command_that_builds_this_one(self):
        self.entry("x86_64", "bbbbbbbbbbbb", OTHER_RECIPE)
        self.entry("x86_64", "cccccccccccc", "")  # no INPUTS: made before they were recorded
        out = self.build("x86_64")
        self.assertIn("error[F0202]: no vendored `libsqlite3.a` for `x86_64`", out)
        self.assertIn("tools/cdep_build.py sqlite --arch x86_64", out)

    def test_an_aarch64_cross_link_never_falls_back_to_the_x86_64_or_an_old_entry(self):
        self.entry("x86_64", "aaaaaaaaaaaa", self.ours("x86_64"))
        self.entry("aarch64", "bbbbbbbbbbbb", OTHER_RECIPE)  # the old recipe's aarch64 entry
        out = self.build("aarch64")
        self.assertIn("error[F0202]: no vendored `libsqlite3.a` for `aarch64`", out)
        self.assertIn("tools/cdep_build.py sqlite --arch aarch64", out)
        self.entry("aarch64", "dddddddddddd", self.ours("aarch64"))
        self.assertNotIn(NO_ENTRY, self.build("aarch64"))


if __name__ == "__main__":
    unittest.main()
