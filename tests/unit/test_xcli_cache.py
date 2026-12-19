"""./x cache gc (tools/xcli/cache.py): build cache entries go by last use and size, the toolchain store never, and
`--toolchain` keeps every vendored entry a live checkout names.  Times are given to the planner, never measured."""

from __future__ import annotations

import argparse
import contextlib
import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import cache_entry  # noqa: E402
import staticlink  # noqa: E402
from xcli import cache  # noqa: E402

NOW = 1_000_000_000.0
DAY = 24 * cache.HOUR


def write(path: str, size: int = 4096, used: float = NOW) -> str:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "wb") as f:
        f.write(b"x" * size)
    os.utime(path, (used, used))
    return path


def age(path: str, used: float) -> None:
    """Sets the last use of every file and directory under `path` (and of `path`)."""
    for folder, dirs, names in os.walk(path, topdown=False):
        for name in dirs + names:
            os.utime(os.path.join(folder, name), (used, used))
    os.utime(path, (used, used))


def gc_args(**kw) -> argparse.Namespace:
    base = {"dry_run": False, "older_than": cache.DEFAULT_OLDER_THAN_HOURS, "max_size": None, "toolchain": False}
    return argparse.Namespace(**{**base, **kw})


class CacheTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.home = self.tmp.name
        self.store = os.path.join(self.home, "charmc", "llvm-libc")
        self.deps = os.path.join(self.home, "charmi", "deps")
        env = {"XDG_CACHE_HOME": self.home, staticlink.CACHE_ENV: self.store, "CHARMI_DEPS_CACHE": self.deps}
        patcher = mock.patch.dict(os.environ, env)
        patcher.start()
        self.addCleanup(patcher.stop)
        self.addCleanup(self.tmp.cleanup)

    def path(self, *parts: str) -> str:
        return os.path.join(self.home, *parts)

    def run_gc(self, now: float = NOW, **kw) -> str:
        out = io.StringIO()
        with mock.patch.object(cache.time, "time", return_value=now), contextlib.redirect_stdout(out):
            self.assertEqual(cache.cmd_gc(gc_args(**kw)), 0)
        return out.getvalue()


class BuildCacheTest(CacheTest):
    def test_entries_unused_past_the_limit_go_and_recent_ones_stay(self) -> None:
        old = write(self.path("charmi", "obj", "ab", "old.o"), used=NOW - 8 * DAY)
        recent = write(self.path("charmi", "obj", "ab", "recent.o"), used=NOW - 2 * DAY)
        old_dir = self.path("charmi", "queries", "cd", "q1")
        write(os.path.join(old_dir, "a"))
        age(old_dir, NOW - 9 * DAY)
        self.run_gc()
        self.assertFalse(os.path.exists(old))
        self.assertFalse(os.path.exists(old_dir))
        self.assertTrue(os.path.exists(recent))

    def test_a_directory_entry_used_inside_recently_stays(self) -> None:
        entry = self.path("charmi", "code", "ef", "unit")
        write(os.path.join(entry, "old"), used=NOW - 30 * DAY)
        write(os.path.join(entry, "fresh"), used=NOW - DAY)
        os.utime(entry, (NOW - 30 * DAY, NOW - 30 * DAY))
        self.run_gc()
        self.assertTrue(os.path.exists(os.path.join(entry, "old")))

    def test_the_toolchain_stores_and_kept_kinds_are_never_touched(self) -> None:
        llvm = os.path.join(self.store, "llvm-static-bb55-x86_64-164920e38e20")
        write(os.path.join(llvm, cache_entry.COMPLETE))
        dep = os.path.join(self.deps, "aws-lc-8895a9d2434e")
        write(os.path.join(dep, cache_entry.COMPLETE))
        marked = self.path("charmi", "toolchain-extra")
        write(os.path.join(marked, cache_entry.TOOLCHAIN_MARKER))
        write(os.path.join(marked, "ab", "entry"))
        package = write(self.path("charmi", "pkg", "git", "repo"))
        for path in (llvm, dep, marked, os.path.dirname(package)):
            age(path, NOW - 400 * DAY)
        self.run_gc(max_size=0.0)
        for path in (llvm, dep, os.path.join(marked, "ab", "entry"), package):
            self.assertTrue(os.path.exists(path), path)

    def test_gc_marks_the_toolchain_stores(self) -> None:
        os.makedirs(self.store)
        os.makedirs(self.deps)
        self.run_gc()
        self.assertTrue(os.path.isfile(os.path.join(self.store, cache_entry.TOOLCHAIN_MARKER)))
        self.assertTrue(os.path.isfile(os.path.join(self.deps, cache_entry.TOOLCHAIN_MARKER)))

    def test_dry_run_removes_nothing(self) -> None:
        old = write(self.path("charmi", "obj", "ab", "old.o"), used=NOW - 8 * DAY)
        out = self.run_gc(dry_run=True)
        self.assertTrue(os.path.exists(old))
        self.assertIn("would remove 1 ", out)

    def test_max_size_removes_least_recently_used_first_and_never_one_in_use(self) -> None:
        sizes = 1 << 20
        oldest = write(self.path("charmi", "obj", "00", "a"), sizes, NOW - 5 * DAY)
        middle = write(self.path("charmi", "obj", "01", "b"), sizes, NOW - 4 * DAY)
        newer = write(self.path("charmi", "obj", "02", "c"), sizes, NOW - 3 * DAY)
        in_use = write(self.path("charmi", "check", "03", "d"), 3 * sizes, NOW - 60)
        # 6 MiB in all; a 2.5 MiB cap removes the two oldest, then stops at the entry in use
        self.run_gc(max_size=2.5 / 1024)
        self.assertFalse(os.path.exists(oldest))
        self.assertFalse(os.path.exists(middle))
        self.assertFalse(os.path.exists(newer))
        self.assertTrue(os.path.exists(in_use))

    def test_plan_stops_once_under_the_cap(self) -> None:
        mib = 1 << 20
        found = [cache.Entry("a", mib, NOW - 5 * DAY), cache.Entry("b", mib, NOW - 4 * DAY),
                 cache.Entry("c", mib, NOW - 3 * DAY)]
        chosen = cache.plan(found, NOW, cache.DEFAULT_OLDER_THAN_HOURS, 2 / 1024)
        self.assertEqual([e.path for e in chosen], ["a"])


class PublishMarkTest(CacheTest):
    def test_publishing_an_entry_marks_its_store(self) -> None:
        entry = os.path.join(self.store, "awslc-5.14.0-x86_64-66436f641289")
        stage = cache_entry.stage_dir(entry)
        write(os.path.join(stage, cache_entry.COMPLETE))
        cache_entry.publish(stage, entry)
        self.assertTrue(os.path.isfile(os.path.join(self.store, cache_entry.TOOLCHAIN_MARKER)))


FAKE_VENDORED = """\
import os, sys
store = os.environ["CHARMI_LLVM_LIBC_CACHE"]
lto = os.environ.get("CHARMI_LLVM_LTO") == "1"
print("vendored: x86_64-linux   llvm-libc x86_64   present " + os.path.join(store, "libc-{recipe}"))
print("vendored: x86_64-linux   llvm+clang+lld x86_64 MISSING: not built ("
      + os.path.join(store, "llvm-static-" + ("lto-" if lto else "") + "{recipe}") + ")")
print("vendored: aarch64-linux  aws-lc aarch64     MISSING: needs LLVM-libc first")
sys.exit({status})
"""


class ToolchainPruneTest(CacheTest):
    def checkout(self, name: str, recipe: str, status: int = 1) -> str:
        path = self.path("source", name)
        write(os.path.join(path, "third_party", "deps.toml"), 8)
        with open(write(os.path.join(path, "tools", "vendored.py"), 0), "w", encoding="utf-8") as f:
            f.write(FAKE_VENDORED.format(recipe=recipe, status=status))
        return path

    def entry(self, name: str) -> str:
        path = os.path.join(self.store, name)
        write(os.path.join(path, cache_entry.COMPLETE))
        write(path + ".lock", 0)
        return path

    def test_entries_named_by_any_checkout_stay_and_the_others_go(self) -> None:
        main, lane = self.checkout("main", "aaa"), self.checkout("lane", "bbb")
        kept = [self.entry(n) for n in ("libc-aaa", "llvm-static-aaa", "llvm-static-lto-bbb", "libc-bbb")]
        stale = self.entry("llvm-static-ccc")
        named, silent = cache.entries_in_use(cache.live_checkouts(main))
        self.assertEqual(silent, [])
        self.assertEqual(cache.live_checkouts(main), [os.path.realpath(main), os.path.realpath(lane)])
        self.assertEqual(cache.unused_toolchain_entries(self.store, named), [stale])
        out = io.StringIO()
        with mock.patch.object(cache, "live_checkouts", return_value=[main, lane]), contextlib.redirect_stdout(out):
            self.assertEqual(cache.prune_toolchain(dry_run=False), 0)
        self.assertFalse(os.path.exists(stale))
        self.assertFalse(os.path.exists(stale + ".lock"))
        for path in kept:
            self.assertTrue(os.path.exists(path), path)

    def test_a_checkout_that_cannot_answer_keeps_everything(self) -> None:
        good, broken = self.checkout("good", "aaa"), self.checkout("broken", "bbb", status=2)
        stale = self.entry("llvm-static-ccc")
        out = io.StringIO()
        with mock.patch.object(cache, "live_checkouts", return_value=[good, broken]), contextlib.redirect_stdout(out):
            self.assertEqual(cache.prune_toolchain(dry_run=False), 1)
        self.assertTrue(os.path.exists(stale))
        self.assertIn("no answer from " + broken, out.getvalue())

    def test_checkouts_with_one_recipe_are_asked_once(self) -> None:
        first, second = self.checkout("one", "aaa"), self.checkout("two", "aaa")
        asked: list[str] = []
        with mock.patch.object(cache, "named_entries", side_effect=lambda c: asked.append(c) or set()):
            cache.entries_in_use([first, second])
        self.assertEqual(asked, [first])


class HintTest(unittest.TestCase):
    def test_the_missing_entry_hint_names_this_checkout(self) -> None:
        hint = staticlink.vendored_hint()
        self.assertIn("make -C " + staticlink.CHECKOUT + " vendored", hint)
        self.assertIn("TARGETS=wasm32-wasi", staticlink.vendored_hint("wasm32-wasi"))
        self.assertIn("cd " + staticlink.CHECKOUT + " && ", staticlink.missing_libc("e", "x86_64"))


if __name__ == "__main__":
    unittest.main()
