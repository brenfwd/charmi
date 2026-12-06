"""tools/vendored_view.py: a worktree's view of the shared vendored cache links only its own `c-sources` recipes
(charmc links the newest entry, so another lane's define leaked into every link: fix-perf-3, 2026-12-06); and
build/dev/charmc's content stamp (tools/xcli/common.py stale_source)."""

import os
import shutil
import subprocess
import sys
import tempfile
import types
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import cdep_build  # noqa: E402
import vendored_view  # noqa: E402
from xcli import common  # noqa: E402

SQLITE = types.SimpleNamespace(name="sqlite", version="3.54.1")
OURS, THEIRS = "aaaaaaaaaaaa", "bbbbbbbbbbbb"  # this tree's recipe hash; another lane's (FTS5 on)


def fake_recipe_hash(lib, target, libc, clang_version):
    return OURS if (target, libc) in (("host", "system"), ("x86_64", "c0ffee000000")) else "none"


class ViewTests(unittest.TestCase):
    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        self.shared = os.path.join(self.d, "shared")
        self.view = os.path.join(self.d, "view")
        os.makedirs(self.shared)
        patch = mock.patch.object(cdep_build, "recipe_hash", side_effect=fake_recipe_hash)
        patch.start()
        self.addCleanup(patch.stop)
        self.recipes = vendored_view.Recipes(libs=[SQLITE], clang_version=lambda target: "clang 1")

    def entry(self, name: str, libc: str = "system", root: str = "") -> str:
        path = os.path.join(root or self.shared, name)
        os.makedirs(path)
        with open(os.path.join(path, "VERSION"), "w", encoding="utf-8") as f:
            f.write(f"x 1 (t, libc {libc}, recipe r)\n")
        with open(os.path.join(path, "COMPLETE"), "w", encoding="utf-8") as f:
            f.write("ok\n")
        return path

    def refresh(self) -> list[str]:
        vendored_view.refresh(self.view, self.shared, self.recipes)
        return sorted(os.listdir(self.view))

    def test_only_this_trees_recipe_of_a_library_is_linked(self):
        self.entry(f"sqlite-3.54.1-host-{OURS}")
        self.entry(f"sqlite-3.54.1-host-{THEIRS}")  # newer, another lane's: what charmc picked before
        self.entry(f"sqlite-3.54.1-x86_64-{OURS}", libc="c0ffee000000")
        self.entry(f"sqlite-3.40.0-host-{OURS}")  # another version
        self.entry("awslc-1.0-x86_64-123456789abc")  # another builder's entry: always linked
        os.makedirs(os.path.join(self.shared, f"sqlite-3.54.1-host-{OURS}.build"))  # not an entry
        self.assertEqual(self.refresh(), ["awslc-1.0-x86_64-123456789abc", f"sqlite-3.54.1-host-{OURS}",
                                          f"sqlite-3.54.1-x86_64-{OURS}"])
        self.assertEqual(os.readlink(os.path.join(self.view, f"sqlite-3.54.1-host-{OURS}")),
                         os.path.join(self.shared, f"sqlite-3.54.1-host-{OURS}"))

    def test_a_refresh_for_another_tree_drops_the_old_links(self):
        self.entry(f"sqlite-3.54.1-host-{OURS}")
        self.entry(f"sqlite-3.54.1-host-{THEIRS}")
        self.refresh()
        with mock.patch.object(cdep_build, "recipe_hash", return_value=THEIRS):
            self.assertEqual(self.refresh(), [f"sqlite-3.54.1-host-{THEIRS}"])

    def test_a_longer_library_name_is_not_the_shorter_ones(self):
        zng = types.SimpleNamespace(name="sqlite-ng", version="1")
        self.recipes = vendored_view.Recipes(libs=[SQLITE, zng], clang_version=lambda target: "clang 1")
        self.entry(f"sqlite-ng-1-host-{OURS}")
        self.assertEqual(self.refresh(), [f"sqlite-ng-1-host-{OURS}"])

    def test_an_entry_built_inside_the_view_moves_to_the_shared_cache(self):
        os.makedirs(self.view)
        self.entry("libc-x86_64-0123456789ab", root=self.view)
        self.assertEqual(self.refresh(), ["libc-x86_64-0123456789ab"])
        self.assertTrue(os.path.islink(os.path.join(self.view, "libc-x86_64-0123456789ab")))
        self.assertTrue(os.path.isfile(os.path.join(self.shared, "libc-x86_64-0123456789ab", "COMPLETE")))

    def test_cdep_builds_into_the_shared_cache_and_links_into_the_view(self):
        os.makedirs(self.view)
        final = self.entry(f"sqlite-3.54.1-host-{OURS}")
        env = {cdep_build.SHARED_ENV: self.shared, cdep_build.staticlink.CACHE_ENV: self.view}
        with mock.patch.dict(os.environ, env):
            self.assertEqual(cdep_build.cache_root(), self.shared)
            cdep_build.link_into_view(final)
        self.assertEqual(os.readlink(os.path.join(self.view, os.path.basename(final))), final)


class DevStampTests(unittest.TestCase):
    """build/dev/charmc built from other charmc/src contents is stale though no file is newer than it."""

    def setUp(self):
        self.d = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.d)
        git = lambda *a: subprocess.run(["git", "-C", self.d, *a], check=True, capture_output=True)  # noqa: E731
        git("init", "-q")
        os.makedirs(os.path.join(self.d, "charmc", "src"))
        with open(os.path.join(self.d, "charmc", "src", "main.charmi"), "w", encoding="utf-8") as f:
            f.write("fn main() {}\n")
        git("add", ".")
        self.charmc = os.path.join(self.d, "charmc.bin")
        with open(self.charmc, "w", encoding="utf-8") as f:
            f.write("")
        os.utime(self.charmc, (2**31, 2**31))  # newer than every source file: the mtime check passes

    def stamp(self, key: str) -> None:
        with open(self.charmc + common.DEV_STAMP_SUFFIX, "w", encoding="utf-8") as f:
            f.write(f"src {key}\nbase abc\n")

    def test_the_stamp_of_this_tree_is_current(self):
        self.stamp(common.source_key(self.d))
        self.assertIsNone(common.stale_source(self.charmc, self.d))

    def test_the_stamp_of_another_tree_is_stale(self):
        self.stamp("0" * 64)
        self.assertEqual(common.stale_source(self.charmc, self.d), os.path.join(self.d, "charmc", "src"))

    def test_no_stamp_falls_back_to_mtimes(self):
        self.assertIsNone(common.stale_source(self.charmc, self.d))

    def test_the_shell_key_is_the_python_key(self):
        sh = subprocess.run("git ls-files -s -- charmc/src | sha256sum | cut -c1-64", shell=True, cwd=self.d,
                            capture_output=True, text=True, check=True)
        self.assertEqual(sh.stdout.strip(), common.source_key(self.d))


if __name__ == "__main__":
    unittest.main()
