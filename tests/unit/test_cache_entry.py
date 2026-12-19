"""tools/cache_entry.py: a builder writing a vendored cache entry never exposes a half-built one, and two
concurrent builders of one entry produce one complete entry."""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import threading
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import cache_entry  # noqa: E402

LIBS = ("libcrypto.a", "libssl.a")


def entry_names(cache: str) -> list[str]:
    """The names in ``cache`` other than lock files and the toolchain store's marker."""
    return sorted(n for n in os.listdir(cache) if not n.endswith(".lock") and n != cache_entry.TOOLCHAIN_MARKER)


def fake_build(entry: str, half_built: threading.Event | None = None, may_finish: threading.Event | None = None) -> bool:
    """What a builder does: returns True when it did the work (it holds the lock and finds no complete entry)."""
    with cache_entry.exclusive(entry):
        if cache_entry.is_complete(entry):
            return False
        stage = cache_entry.stage_dir(entry)
        os.makedirs(os.path.join(stage, "lib"))
        with open(os.path.join(stage, "lib", LIBS[0]), "w", encoding="utf-8") as f:
            f.write("a")
        if half_built is not None and may_finish is not None:
            half_built.set()
            may_finish.wait()
        with open(os.path.join(stage, "lib", LIBS[1]), "w", encoding="utf-8") as f:
            f.write("a")
        with open(os.path.join(stage, cache_entry.COMPLETE), "w", encoding="utf-8") as f:
            f.write("ok\n")
        cache_entry.publish(stage, entry)
        return True


def entry_state(entry: str) -> str:
    """"absent", "complete", or what is wrong with the entry."""
    if not os.path.lexists(entry):
        return "absent"
    missing = [n for n in LIBS if not os.path.isfile(os.path.join(entry, "lib", n))]
    if missing or not cache_entry.is_complete(entry):
        return "partial: missing " + ",".join(missing)
    return "complete"


class CacheEntryTest(unittest.TestCase):
    def setUp(self) -> None:
        self.cache = tempfile.mkdtemp()
        self.addCleanup(shutil.rmtree, self.cache, True)
        self.entry = os.path.join(self.cache, "awslc-x86_64-abc")

    def test_reader_sees_absent_or_complete(self) -> None:
        half_built, may_finish, stop = threading.Event(), threading.Event(), threading.Event()
        seen: list[str] = []

        def reader() -> None:
            while not stop.is_set():
                seen.append(entry_state(self.entry))
            seen.append(entry_state(self.entry))

        builder = threading.Thread(target=fake_build, args=(self.entry, half_built, may_finish))
        r = threading.Thread(target=reader)
        r.start()
        builder.start()
        half_built.wait()
        self.assertEqual(entry_state(self.entry), "absent")  # the stage has libcrypto.a only
        may_finish.set()
        builder.join()
        stop.set()
        r.join()
        self.assertEqual(entry_state(self.entry), "complete")
        self.assertEqual(set(seen) - {"absent", "complete"}, set())

    def test_concurrent_builders_make_one_complete_entry(self) -> None:
        results: list[bool] = []
        start = threading.Barrier(4)

        def worker() -> None:
            start.wait()
            results.append(fake_build(self.entry))

        threads = [threading.Thread(target=worker) for _ in range(4)]
        for t in threads:
            t.start()
        for t in threads:
            t.join()
        self.assertEqual(results.count(True), 1)
        self.assertEqual(entry_state(self.entry), "complete")
        self.assertEqual(entry_names(self.cache), [os.path.basename(self.entry)])

    def test_publish_keeps_a_complete_entry_and_discards_its_stage(self) -> None:
        fake_build(self.entry)
        with open(os.path.join(self.entry, "marker"), "w", encoding="utf-8") as f:
            f.write("first")
        stage = cache_entry.stage_dir(self.entry)
        cache_entry.publish(stage, self.entry)
        self.assertFalse(os.path.exists(stage))
        self.assertTrue(os.path.isfile(os.path.join(self.entry, "marker")))

    def test_replacing_a_complete_entry_never_makes_the_name_absent(self) -> None:
        """A rebuild with `replace` (the LLVM-libc builders) swaps the entry in one step: at every rename and
        removal it makes, the old entry is still there for a reader."""
        fake_build(self.entry)
        stage = cache_entry.stage_dir(self.entry)
        with open(os.path.join(stage, cache_entry.COMPLETE), "w", encoding="utf-8") as f:
            f.write("new\n")
        seen: list[bool] = []
        real_rename, real_rmtree = os.rename, shutil.rmtree

        def rename(a: str, b: str, *args: object, **kw: object) -> None:
            seen.append(os.path.isdir(self.entry))
            real_rename(a, b, *args, **kw)

        def rmtree(path: str, *args: object, **kw: object) -> None:
            seen.append(os.path.isdir(self.entry))
            real_rmtree(path, *args, **kw)

        with mock.patch.object(os, "rename", rename), mock.patch.object(shutil, "rmtree", rmtree):
            cache_entry.publish(stage, self.entry, replace=True)
        self.assertTrue(all(seen), seen)
        with open(os.path.join(self.entry, cache_entry.COMPLETE), encoding="utf-8") as f:
            self.assertEqual(f.read(), "new\n")
        self.assertEqual(entry_names(self.cache), [os.path.basename(self.entry)])

    def test_publish_replaces_an_incomplete_leftover(self) -> None:
        os.makedirs(os.path.join(self.entry, "lib"))
        self.assertTrue(fake_build(self.entry))
        self.assertEqual(entry_state(self.entry), "complete")


if __name__ == "__main__":
    unittest.main()
