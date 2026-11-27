"""The merge drivers of tools/ratchet.json and tools/style-lint-baseline.tsv (tools/coord/merge_drivers.py): synthetic
three-way merges, a real `git merge` through the installed driver, and the train's own settling of the same clash.

    uv run python -m unittest tests.unit.test_merge_drivers
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "coord"))
import merge_drivers as md  # noqa: E402
import merge_queue  # noqa: E402

FILES, DEEP = "files over 1500 lines", "functions over 150 lines"
HEADER = "# header\n"


def ratchet(counts: dict, items: dict | None = None) -> str:
    return json.dumps({"counts": counts, "items": items or {}}, indent=1) + "\n"


def baseline(*rows: str) -> str:
    return HEADER + "".join(r.replace(" ", "\t") + "\n" for r in rows)


class RatchetMergeTests(unittest.TestCase):
    def merge(self, base: str, ours: str, theirs: str) -> dict:
        return json.loads(md.merge_ratchet(base, ours, theirs))

    def test_each_counter_takes_the_lower_value_and_keys_are_unioned(self) -> None:
        base = ratchet({"a": 10, "b": 10, "c": 5})
        merged = self.merge(base, ratchet({"a": 8, "b": 10, "c": 5}), ratchet({"a": 9, "b": 7, "c": 5, "d": 1}))
        self.assertEqual(merged["counts"], {"a": 8, "b": 7, "c": 5, "d": 1})

    def test_item_lists_merge_as_sets_and_their_counter_follows(self) -> None:
        base = ratchet({FILES: 3}, {"long_files": ["x", "y", "z"]})
        merged = self.merge(base, ratchet({FILES: 2}, {"long_files": ["x", "y"]}),
                            ratchet({FILES: 2}, {"long_files": ["x", "z"]}))
        self.assertEqual(merged["items"]["long_files"], ["x"])
        self.assertEqual(merged["counts"][FILES], 1)

    def test_a_new_offender_of_one_side_is_kept(self) -> None:
        base = ratchet({DEEP: 1}, {"long_functions": ["f"]})
        merged = self.merge(base, ratchet({DEEP: 1}, {"long_functions": ["g"]}), ratchet({DEEP: 0}, {"long_functions": []}))
        self.assertEqual(merged["items"]["long_functions"], ["g"])

    def test_the_output_is_the_baseline_format(self) -> None:
        text = ratchet({"b": 1, "a": 2})
        self.assertEqual(md.merge_ratchet(text, text, text), ratchet({"a": 2, "b": 1}))


class BaselineMergeTests(unittest.TestCase):
    def test_rows_either_side_deleted_stay_deleted(self) -> None:
        base = baseline("r a.charmi A", "r b.charmi B", "r c.charmi C")
        merged = md.merge_baseline(base, baseline("r b.charmi B", "r c.charmi C"), baseline("r a.charmi A", "r b.charmi B"))
        self.assertEqual(merged, baseline("r b.charmi B"))

    def test_a_rekeyed_row_replaces_the_old_one(self) -> None:
        base = baseline("r a.charmi A", "r b.charmi B")
        merged = md.merge_baseline(base, baseline("r a2.charmi A", "r b.charmi B"), baseline("r a.charmi A"))
        self.assertEqual(merged, baseline("r a2.charmi A"))

    def test_duplicate_rows_are_a_multiset(self) -> None:
        base = baseline("r a.charmi A", "r a.charmi A")
        merged = md.merge_baseline(base, baseline("r a.charmi A"), baseline("r a.charmi A", "r a.charmi A"))
        self.assertEqual(merged, baseline("r a.charmi A"))

    def test_identical_sides_keep_the_file(self) -> None:
        text = baseline("r b.charmi B", "r a.charmi A")
        self.assertEqual(md.merge_baseline(text, text, text), baseline("r a.charmi A", "r b.charmi B"))


class GitMergeTests(unittest.TestCase):
    """Two branches lowering both files: a plain merge conflicts, the driver and the train's own settling do not."""

    def setUp(self) -> None:
        self.top = tempfile.mkdtemp(prefix="merge-drivers-")
        self.addCleanup(subprocess.run, ["rm", "-rf", self.top], check=False)
        self.git("init", "-q", "-b", "main")
        with open(os.path.join(self.top, ".gitattributes"), "w", encoding="utf-8") as f:
            f.write("tools/ratchet.json merge=ratchet\ntools/style-lint-baseline.tsv merge=style-baseline\n")
        os.makedirs(os.path.join(self.top, "tools"))
        self.put(ratchet({"a": 5, "b": 5}), baseline("r a.charmi A", "r b.charmi B", "r c.charmi C"))
        self.commit("base")
        self.git("checkout", "-qb", "one")
        self.put(ratchet({"a": 4, "b": 5}), baseline("r b.charmi B", "r c.charmi C"))
        self.commit("one")
        self.git("checkout", "-q", "main")
        self.put(ratchet({"a": 5, "b": 3}), baseline("r a.charmi A", "r b.charmi B"))
        self.commit("two")

    def git(self, *argv: str) -> subprocess.CompletedProcess:
        return subprocess.run(["git", "-C", self.top, "-c", "user.name=t", "-c", "user.email=t@example.com", *argv],
                              capture_output=True, text=True, check=False)

    def put(self, counters: str, rows: str) -> None:
        for name, text in (("ratchet.json", counters), ("style-lint-baseline.tsv", rows)):
            with open(os.path.join(self.top, "tools", name), "w", encoding="utf-8") as f:
                f.write(text)

    def commit(self, message: str) -> None:
        self.git("add", "-A")
        self.git("commit", "-qm", message)

    def read(self, name: str) -> str:
        with open(os.path.join(self.top, "tools", name), encoding="utf-8") as f:
            return f.read()

    def test_a_plain_merge_conflicts_in_both_files(self) -> None:
        self.assertNotEqual(self.git("merge", "-q", "one", "--no-edit").returncode, 0)  # no driver in this repo

    def test_the_installed_driver_merges_both_files(self) -> None:
        script = os.path.join(ROOT, "tools", "coord", "merge_drivers.py")
        for kind in (md.RATCHET, md.BASELINE):
            self.git("config", f"merge.{kind}.driver", f"python3 -I {script} {kind} %O %A %B")
        self.assertEqual(self.git("merge", "-q", "one", "--no-edit").returncode, 0)
        self.assertEqual(json.loads(self.read("ratchet.json"))["counts"], {"a": 4, "b": 3})
        self.assertEqual(self.read("style-lint-baseline.tsv"), baseline("r b.charmi B"))

    def test_install_writes_the_given_clones_config(self) -> None:
        # It wrote the config of the clone holding merge_drivers.py instead, so tests touched the real one.
        self.assertTrue(md.install(self.top))
        self.assertFalse(md.install(self.top))
        self.assertIn("merge_drivers.py ratchet", self.git("config", "--get", "merge.ratchet.driver").stdout)
        self.assertEqual(self.git("merge", "-q", "one", "--no-edit").returncode, 0)

    def test_the_train_settles_a_clash_without_the_driver(self) -> None:
        self.assertNotEqual(self.git("merge", "--no-edit", "--no-commit", "one").returncode, 0)
        self.assertEqual(merge_queue.conflicting_files(self.top, "HEAD", "one"), [])
        ok, bad = merge_queue._resolve_merge_conflicts(self.top, "HEAD")
        self.assertEqual((ok, bad), (True, []))
        self.assertEqual(json.loads(self.read("ratchet.json"))["counts"], {"a": 4, "b": 3})
        self.assertEqual(self.read("style-lint-baseline.tsv"), baseline("r b.charmi B"))


if __name__ == "__main__":
    unittest.main()
