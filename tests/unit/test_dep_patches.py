"""Patches of a vendored dependency (third_party/deps.toml `patches`; tools/dep_patches.py): they apply in order,
one that does not apply stops the build naming it and the upstream version, they are part of the recipe hash, and
`./x deps patch NAME [--save]` round-trips them through a git checkout."""
from __future__ import annotations

import contextlib
import io
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import cdep_build  # noqa: E402
import dep_patches  # noqa: E402
import deps  # noqa: E402

FAKE = "fakedep"
SHA = "0" * 64


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def read(path: str) -> str:
    with open(path, encoding="utf-8") as f:
        return f.read()


def diff(path: str, old: str, new: str) -> str:
    """A one-line git-style patch of ``path``."""
    return f"diff --git a/{path} b/{path}\n--- a/{path}\n+++ b/{path}\n@@ -1 +1 @@\n-{old}\n+{new}\n"


@unittest.skipIf(shutil.which("git") is None, "no git")
class PatchTests(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-dep-patches-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.pdir = os.path.join(self.tmp, "patches")
        self.src = os.path.join(self.tmp, "src", "fake-1.0")
        write(os.path.join(self.src, "a.c"), "int a = 1;\n")
        write(os.path.join(self.src, "b.c"), "int b = 1;\n")

    def pin(self) -> dict:
        return {"version": "1.0", "url": "https://example.invalid/fake-1.0.tar.gz", "sha256": SHA, "license": "MIT",
                "build": "c-sources", "sources": ["*.c"], "patches": self.pdir + "/"}

    def test_patches_apply_in_order(self) -> None:
        write(os.path.join(self.pdir, "0001-a.patch"), diff("a.c", "int a = 1;", "int a = 2;"))
        write(os.path.join(self.pdir, "0002-a-again.patch"), diff("a.c", "int a = 2;", "int a = 3;"))
        write(os.path.join(self.pdir, "README.md"), "not a patch\n")
        files = dep_patches.files(self.pin())
        self.assertEqual([os.path.basename(p) for p in files], ["0001-a.patch", "0002-a-again.patch"])
        root = dep_patches.patched_tree(self.src, os.path.join(self.tmp, "out"), files, "fake 1.0")
        self.assertEqual(read(os.path.join(root, "a.c")), "int a = 3;\n")
        self.assertEqual(read(os.path.join(self.src, "a.c")), "int a = 1;\n")  # the pristine tree is untouched

    def test_a_patch_that_does_not_apply_names_itself_and_the_upstream_version(self) -> None:
        write(os.path.join(self.pdir, "0001-bad.patch"), diff("a.c", "not what is there", "x"))
        with self.assertRaises(SystemExit) as cm:
            dep_patches.patched_tree(self.src, os.path.join(self.tmp, "out"), dep_patches.files(self.pin()), "fake 1.0")
        self.assertIn("0001-bad.patch does not apply to fake 1.0", str(cm.exception))
        self.assertIn("refusing to build", str(cm.exception))
        self.assertFalse(os.path.exists(os.path.join(self.tmp, "out")))

    def test_a_missing_patch_directory_is_an_error(self) -> None:
        with self.assertRaises(SystemExit) as cm:
            dep_patches.files(self.pin())
        self.assertIn("does not exist", str(cm.exception))

    def test_the_recipe_hash_covers_the_patches(self) -> None:
        pin = self.pin()
        del pin["patches"]
        plain = cdep_build.recipe_hash(cdep_build.Lib(FAKE, pin), "host", "system", "clang")
        write(os.path.join(self.pdir, "0001-a.patch"), diff("a.c", "int a = 1;", "int a = 2;"))
        lib = cdep_build.Lib(FAKE, self.pin())
        first = cdep_build.recipe_hash(lib, "host", "system", "clang")
        self.assertNotEqual(first, plain)
        write(os.path.join(self.pdir, "0001-a.patch"), diff("a.c", "int a = 1;", "int a = 4;"))
        changed = cdep_build.recipe_hash(lib, "host", "system", "clang")
        self.assertNotEqual(changed, first)
        os.rename(os.path.join(self.pdir, "0001-a.patch"), os.path.join(self.pdir, "0002-a.patch"))
        self.assertNotEqual(cdep_build.recipe_hash(lib, "host", "system", "clang"), changed)
        shutil.rmtree(self.pdir)
        os.makedirs(self.pdir)  # an empty series keeps the key of an entry without `patches`
        self.assertEqual(cdep_build.recipe_hash(lib, "host", "system", "clang"), plain)

    def test_deps_patch_round_trip(self) -> None:
        """`deps patch NAME` opens the patched tree as a git checkout; a new commit there becomes a patch file
        with `--save`, and the next patched tree has it."""
        write(os.path.join(self.pdir, "0001-a.patch"), diff("a.c", "int a = 1;", "int a = 2;"))
        cache = os.path.join(self.tmp, "cache")
        manifest = os.path.join(self.tmp, "deps.toml")
        pin = self.pin()
        write(manifest, f'[{FAKE}]\nversion = "1.0"\nurl = "{pin["url"]}"\nsha256 = "{SHA}"\nlicense = "MIT"\n'
                        f'build = "c-sources"\nsources = ["*.c"]\npatches = "{self.pdir}/"\n')
        # a complete cache entry of the fake archive: its unpacked tree
        entry = deps.entry_dir(FAKE, pin, cache)
        shutil.copytree(self.src, os.path.join(entry, "tree", "fake-1.0"))
        write(os.path.join(entry, "COMPLETE"), "ok\n")
        saved = (deps.MANIFEST, dep_patches.WORK_DIR, os.environ.get(deps.CACHE_ENV))
        deps.MANIFEST, dep_patches.WORK_DIR = manifest, os.path.join(self.tmp, "work")
        os.environ[deps.CACHE_ENV] = cache

        def restore() -> None:
            deps.MANIFEST, dep_patches.WORK_DIR = saved[0], saved[1]
            if saved[2] is None:
                os.environ.pop(deps.CACHE_ENV, None)
            else:
                os.environ[deps.CACHE_ENV] = saved[2]
        self.addCleanup(restore)

        def run(*args: str) -> str:
            out = io.StringIO()
            with contextlib.redirect_stdout(out), contextlib.redirect_stderr(io.StringIO()):
                self.assertEqual(deps.main(["patch", FAKE, *args]), 0)
            return out.getvalue()

        def git(*args: str) -> str:
            return subprocess.run(["git", *args], cwd=work, check=True, capture_output=True, text=True,
                                  env=dict(os.environ, **dep_patches.FIXED_IDENTITY)).stdout

        work = run().strip()
        self.assertEqual(work, os.path.join(self.tmp, "work", FAKE))
        self.assertEqual(read(os.path.join(work, "a.c")), "int a = 2;\n")
        self.assertEqual(git("log", "--format=%s").split("\n")[:2], ["0001-a", FAKE + " 1.0"])
        write(os.path.join(work, "b.c"), "int b = 2;\n")
        with self.assertRaises(SystemExit):  # uncommitted edits are not saved
            run("--save")
        git("commit", "-q", "-am", "Change b")
        self.assertIn("wrote 2 patches", run("--save"))
        names = sorted(os.listdir(self.pdir))
        self.assertEqual(names, ["0001-0001-a.patch", "0002-Change-b.patch"])
        first = {n: read(os.path.join(self.pdir, n)) for n in names}
        self.assertTrue(first["0002-Change-b.patch"].startswith("From 0000000000000000000000000000000000000000 "))
        # the next build's tree has both patches
        root = deps.patched(FAKE, deps.manifest(manifest), cache)
        self.assertEqual((read(os.path.join(root, "a.c")), read(os.path.join(root, "b.c"))),
                         ("int a = 2;\n", "int b = 2;\n"))
        # reopened from the saved files and saved again: the same bytes
        shutil.rmtree(work)
        self.assertEqual(run().strip(), work)
        run("--save")
        self.assertEqual({n: read(os.path.join(self.pdir, n)) for n in sorted(os.listdir(self.pdir))}, first)


class ManifestTests(unittest.TestCase):
    def test_llvm_libc_is_a_regular_entry_with_its_patches(self) -> None:
        pins = deps.manifest()
        for name in ("llvm-libc", "libcxx", "llvm-static"):
            self.assertEqual((pins[name]["source"], pins[name]["build"]), ("llvm", cdep_build.HOOK_KIND), name)
            self.assertTrue(os.path.isfile(os.path.join(ROOT, pins[name]["hook"])), name)
            self.assertEqual(pins[name]["version"], pins["llvm"]["version"])
        self.assertGreaterEqual(len(dep_patches.files(pins["llvm-libc"])), 7)
        self.assertNotIn("llvm-libc", deps.primary(pins))


if __name__ == "__main__":
    unittest.main()
