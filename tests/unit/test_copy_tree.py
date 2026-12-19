"""tools/copy_tree.py and charmc2/charmi.toml's embedded-std build step: concurrent runs in one checkout all succeed
and leave the whole tree, and a reader never finds the destination missing."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import threading
import tomllib
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import copy_tree  # noqa: E402

MANIFEST = os.path.join(ROOT, "charmc2", "charmi.toml")
STEP_OUT = "target/embedded-std"
RUNS = 4  # concurrent runs of the step
FILES = 400  # enough that one run's copy overlaps another's removal


def embedded_std_step() -> str:
    with open(MANIFEST, "rb") as f:
        steps = tomllib.load(f)["build"]["step"]
    return next(s["run"] for s in steps if s["out"] == STEP_OUT)


def make_tree(root: str) -> dict[str, str]:
    files = {}
    for i in range(FILES):
        rel = os.path.join(f"dir{i % 7}", f"file{i}.charmi")
        files[rel] = f"// {i}\n" * 20
        os.makedirs(os.path.join(root, os.path.dirname(rel)), exist_ok=True)
        with open(os.path.join(root, rel), "w", encoding="utf-8") as f:
            f.write(files[rel])
    return files


def read_tree(root: str) -> dict[str, str]:
    out = {}
    for folder, _, names in os.walk(root):
        for name in names:
            with open(os.path.join(folder, name), encoding="utf-8") as f:
                out[os.path.relpath(os.path.join(folder, name), root)] = f.read()
    return out


class CopyTreeTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.src = os.path.join(self.tmp.name, "std")
        self.files = make_tree(self.src)

    def test_concurrent_runs_of_the_embedded_std_step_succeed(self) -> None:
        """The step as charmc2/charmi.toml writes it, run in a package beside a `std` and the real tools/."""
        package = os.path.join(self.tmp.name, "charmc2")
        os.makedirs(package)
        os.symlink(os.path.join(ROOT, "tools"), os.path.join(self.tmp.name, "tools"))
        step = embedded_std_step()
        for _ in range(2):  # the second round replaces an existing tree
            jobs = [subprocess.Popen(["sh", "-c", step], cwd=package, stderr=subprocess.PIPE, text=True)
                    for _ in range(RUNS)]
            for job in jobs:
                _, err = job.communicate()
                self.assertEqual(job.returncode, 0, err)
            self.assertEqual(read_tree(os.path.join(package, STEP_OUT)), self.files)
        self.assertEqual(sorted(os.listdir(os.path.join(package, "target"))), ["embedded-std"])

    def test_a_reader_always_finds_the_whole_tree(self) -> None:
        dest = os.path.join(self.tmp.name, "out", "embedded-std")
        copy_tree.copy_tree(self.src, dest)
        done = threading.Event()
        seen: list[int] = []

        def read_until_done() -> None:
            while not done.is_set():
                seen.append(len(read_tree(dest)))

        reader = threading.Thread(target=read_until_done)
        reader.start()
        try:
            for _ in range(RUNS):
                copy_tree.copy_tree(self.src, dest)
        finally:
            done.set()
            reader.join()
        self.assertTrue(seen)
        self.assertEqual(set(seen), {FILES})


if __name__ == "__main__":
    unittest.main()
