"""The vendored C libraries of third_party/deps.toml built by the generic tools/cdep_build.py (docs/internals/index.md
"Adding a static library: 3 steps"):

* every `build = "c-sources"` entry is well formed: a license, sources, known targets;
* `./x deps add` pins a local archive (a file:// url) into a scratch manifest and cache: the table parses, its sha256
  is the archive's, the tree is cached;
* every entry with a `std` module has its raw bindings (`@link("<lib>")`), a `VENDORED` row in charmc (prefix and
  builder), and only its `confine` directories import it;
* BLAKE2's host entry builds and holds `libblake2.a` with the reference functions.
"""

from __future__ import annotations

import os
import pathlib
import re
import shutil
import subprocess
import sys
import tarfile
import tempfile
import tomllib
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import cdep_build  # noqa: E402
import deps  # noqa: E402

STATICLINK = os.path.join(ROOT, "charmc", "src", "backend", "staticlink.charmi")


def raw_import(module: str) -> re.Pattern[str]:
    return re.compile(r"^\s*(?:pub\s+)?import\s+std\." + re.escape(module) + r"\b", re.M)


class ManifestTests(unittest.TestCase):
    def test_every_c_sources_entry_is_well_formed(self):
        libs = cdep_build.c_libs()
        self.assertGreaterEqual({lib.name for lib in libs}, {"sqlite", "blake2", "zlib", "zstd"})
        for lib in libs:
            with self.subTest(lib.name):
                self.assertTrue(lib.pin.get("license"), "every vendored library names its license")
                self.assertTrue(set(lib.targets) <= set(cdep_build.OS_TARGETS))
                self.assertNotIn("-", lib.version, "an entry's name splits its fields at `-`")

    def test_the_recipe_follows_the_flags(self):
        lib = cdep_build.lib_of("blake2")
        base = cdep_build.recipe_hash(lib, "x86_64", "libc", "clang 1")
        self.assertEqual(base, cdep_build.recipe_hash(lib, "x86_64", "libc", "clang 1"))
        lib.defines.append("EXTRA")
        self.assertNotEqual(base, cdep_build.recipe_hash(lib, "x86_64", "libc", "clang 1"))
        self.assertNotEqual(base, cdep_build.recipe_hash(cdep_build.lib_of("blake2"), "aarch64", "libc", "clang 1"))

    def test_version_of_reads_the_release_from_the_url(self):
        self.assertEqual(deps.version_of("https://x/archive/refs/tags/20190724.tar.gz"), "20190724")
        self.assertEqual(deps.version_of("https://x/download/v1.3.1/zlib-1.3.1.tar.gz"), "1.3.1")
        self.assertEqual(deps.version_of("https://x/v2.0.zip"), "2.0")
        self.assertEqual(deps.version_of("https://x/latest.tar.gz"), "")


class AddTests(unittest.TestCase):
    def test_add_pins_a_local_archive(self):
        with tempfile.TemporaryDirectory(prefix="charmi-deps-add-") as tmp:
            src = os.path.join(tmp, "src", "toy-1.2")
            os.makedirs(src)
            with open(os.path.join(src, "toy.c"), "w", encoding="utf-8") as f:
                f.write("int toy(void) { return 1; }\n")
            archive = os.path.join(tmp, "toy-1.2.tar.gz")
            with tarfile.open(archive, "w:gz") as t:
                t.add(src, arcname="toy-1.2")
            manifest = os.path.join(tmp, "deps.toml")
            with open(manifest, "w", encoding="utf-8") as f:
                f.write('[a]\nversion = "1"\nurl = "https://x/a.tar.gz"\nsha256 = "' + "0" * 64 + '"\n\n'
                        '[seed]\nversion = "s"\nurl = "https://x/s.gz"\nsha256 = "' + "1" * 64 + '"\n')
            with mock.patch.dict(os.environ, {deps.CACHE_ENV: os.path.join(tmp, "cache")}):
                root = deps.add("toy", pathlib.Path(archive).as_uri(), "", "MIT", manifest)
                with self.assertRaises(SystemExit):
                    deps.add("toy", pathlib.Path(archive).as_uri(), "", "MIT", manifest)
            self.assertTrue(os.path.isfile(os.path.join(root, "toy.c")))
            with open(manifest, "rb") as f:
                pins = tomllib.load(f)
            self.assertEqual(list(pins), ["a", "toy", "seed"], "the seed stays last")
            self.assertEqual(pins["toy"]["version"], "1.2")
            self.assertEqual(pins["toy"]["sha256"], deps.sha256_of(archive))
            self.assertEqual((pins["toy"]["license"], pins["toy"]["build"]), ("MIT", "c-sources"))


class BindingTests(unittest.TestCase):
    def bound(self) -> list[cdep_build.Lib]:
        return [lib for lib in cdep_build.c_libs() if lib.std]

    def test_every_bound_library_has_its_raw_module_and_a_vendored_row(self):
        with open(STATICLINK, encoding="utf-8") as f:
            table = " ".join(f.read().split())  # the formatter wraps long rows
        for lib in self.bound():
            with self.subTest(lib.name):
                module = os.path.join(ROOT, "std", lib.std.replace(".", "/") + ".charmi")
                with open(module, encoding="utf-8") as f:
                    self.assertIn('@link("' + lib.lib + '")', f.read())
                self.assertIn('Vendored { lib: "' + lib.lib + '", prefix: "' + lib.name + '-", builder: '
                              '"tools/cdep_build.py ' + lib.name + '"', table)

    def test_only_the_confine_directories_import_raw_bindings(self):
        sources = [p for d in ("std", "examples", "tests", "charmc") for p in pathlib.Path(ROOT, d).rglob("*.charmi") if p.is_file()]
        for lib in self.bound():
            if not lib.confine:
                continue
            with self.subTest(lib.name):
                pattern = raw_import(lib.std)
                outside = [str(p.relative_to(ROOT)) for p in sources
                           if not str(p.relative_to(ROOT)).startswith(tuple(lib.confine)) and pattern.search(p.read_text())]
                self.assertEqual(outside, [])


@unittest.skipUnless(shutil.which("nm") and (shutil.which("clang") or os.environ.get("CHARMI_CLANG")), "no nm or clang")
class BuildTests(unittest.TestCase):
    def test_the_blake2_host_entry_has_the_reference_functions(self):
        lib = os.path.join(cdep_build.host_lib_dir("blake2"), "libblake2.a")
        out = subprocess.run(["nm", "-g", "--defined-only", lib], capture_output=True, text=True, check=True).stdout
        for fn in ("blake2b_init_param", "blake2b_update", "blake2b_final", "blake2s_init_param", "blake2s_final"):
            self.assertRegex(out, r"\b[TW] _?" + fn + r"\b")  # Mach-O names start with `_`
        self.assertFalse(os.path.exists(os.path.join(os.path.dirname(lib), "libblake2.so")))


if __name__ == "__main__":
    unittest.main()
