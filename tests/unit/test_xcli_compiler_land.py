"""./x land (tools/xcli/compiler_land.py) against a real jj repository with a bare git remote and fake stages:
one merge and one run when green, the culprit found and the rest landed when red, conflicts named, dry runs push
nothing, and `rewrite` only moves forward."""

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler_land  # noqa: E402

# A bookmark that adds a file named `bad` breaks the fake test stage; the stage prints a result line counting
# the files of the tree, so the verdict's counts come from a real log.
FAKE_CHECK = (("check", ["true"]),)
FAKE_BESIDE = (
    ("test", ["sh", "-c", 'n=$(ls *.txt | wc -l); echo "test result: ok. $n passed; 0 failed; 0 filtered out"; '
              "test ! -e bad"]),
    ("lint", ["true"]),
)


@unittest.skipUnless(shutil.which("jj") and shutil.which("git"), "needs jj and git")
class LandTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        config = os.path.join(self.tmp.name, "jj.toml")
        with open(config, "w", encoding="utf-8") as f:
            f.write('[user]\nname = "t"\nemail = "t@t"\n[git]\nprivate-commits = "none()"\n')
        mock_env = {**os.environ, "JJ_CONFIG": config}
        self.patch = mock.patch.dict(os.environ, mock_env)
        self.patch.start()
        self.remote = os.path.join(self.tmp.name, "remote.git")
        subprocess.run(["git", "init", "-q", "--bare", "-b", "rewrite", self.remote], check=True)
        self.lane = os.path.join(self.tmp.name, "lane")
        self.jj_at(self.tmp.name, "git", "init", "lane")
        self.jj("git", "remote", "add", "origin", self.remote)
        self.write("base.txt", "base\n")
        self.write(".gitignore", "build/\n")
        self.jj("commit", "-m", "base")
        self.jj("bookmark", "set", "rewrite", "-r", "@-")
        self.jj("git", "push", "-b", "rewrite")
        self.land_dir = os.path.join(self.tmp.name, "land")
        self.jj("workspace", "add", self.land_dir, "-r", "rewrite")

    def tearDown(self):
        self.patch.stop()
        self.tmp.cleanup()

    def jj_at(self, cwd: str, *argv: str) -> str:
        done = subprocess.run(["jj", "--no-pager", *argv], cwd=cwd, capture_output=True, text=True, check=False)
        if done.returncode:
            raise AssertionError(f"jj {argv}: {done.stderr}")
        return done.stdout

    def jj(self, *argv: str) -> str:
        return self.jj_at(self.lane, *argv)

    def write(self, name: str, text: str) -> None:
        with open(os.path.join(self.lane, name), "w", encoding="utf-8") as f:
            f.write(text)

    def lane_bookmark(self, name: str, files: dict[str, str]) -> None:
        """A pushed bookmark NAME: one commit on rewrite writing `files`."""
        self.jj("new", "rewrite@origin")
        for path, text in files.items():
            self.write(path, text)
        self.jj("commit", "-m", name)
        self.jj("bookmark", "set", name, "-r", "@-")
        self.jj("git", "push", "-b", name)

    def remote_rewrite(self) -> str:
        return subprocess.run(["git", "--git-dir", self.remote, "rev-parse", "rewrite"], capture_output=True,
                              text=True, check=True).stdout.strip()

    def land(self, *bookmarks: str, dry_run: bool = False) -> tuple[int, dict]:
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE)
        return compiler_land.land(repo, list(bookmarks), dry_run, lander)

    def land_with_corpus(self, *bookmarks: str) -> tuple[int, dict]:
        """`land` with a corpus stage that passes, or fails, as the merged tree's `corpus` file says."""
        stage = ("corpus", ["sh", "-c", f"mkdir -p build/corpus; cp corpus {compiler_land.CORPUS_LAST}; "
                                        f"test -e {compiler_land.CORPUS_TIP} && ! grep -q regressed corpus"])
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE, (stage,))
        return compiler_land.land(repo, list(bookmarks), False, lander)

    def corpus_tip(self) -> str:
        with open(os.path.join(self.land_dir, compiler_land.CORPUS_TIP), encoding="utf-8") as f:
            return f.read()

    def test_a_landing_records_the_corpus_results_and_a_regression_does_not(self):
        self.lane_bookmark("a", {"corpus": "pass\tx\n"})
        self.assertEqual(self.land_with_corpus("a")[0], 0)
        self.assertEqual(self.corpus_tip(), "pass\tx\n")
        tip = self.remote_rewrite()
        self.lane_bookmark("b", {"corpus": "regressed\tx\n"})
        status, verdict = self.land_with_corpus("b")
        self.assertEqual((status, verdict["bookmarks"]["b"]["result"]), (1, "culprit"))
        self.assertEqual((self.corpus_tip(), self.remote_rewrite()), ("pass\tx\n", tip))

    def files_at_remote_rewrite(self) -> list[str]:
        out = subprocess.run(["git", "--git-dir", self.remote, "ls-tree", "--name-only", "rewrite"],
                             capture_output=True, text=True, check=True).stdout
        return sorted(out.split())

    def test_green_bookmarks_land_in_one_merge_with_a_gate_line(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        self.lane_bookmark("b", {"b.txt": "b\n"})
        status, verdict = self.land("a", "b")
        self.assertEqual(status, 0)
        self.assertEqual(len(verdict["attempts"]), 1)
        self.assertEqual({b: v["result"] for b, v in verdict["bookmarks"].items()}, {"a": "landed", "b": "landed"})
        self.assertEqual(verdict["counts"], {"passed": 3, "failed": 0, "skipped": 0, "filtered": 0, "results": 1})
        self.assertEqual(self.remote_rewrite(), verdict["pushed"])
        self.assertEqual(self.files_at_remote_rewrite(), [".gitignore", "a.txt", "b.txt", "base.txt"])
        message = subprocess.run(["git", "--git-dir", self.remote, "log", "-1", "--format=%B", "rewrite"],
                                 capture_output=True, text=True, check=True).stdout
        self.assertIn("Gate: check ok; test ok; lint ok; tests 3 passed, 0 failed, 0 skipped (uncached)", message)
        self.assertTrue(message.rstrip().endswith(compiler_land.TRAILER))
        with open(os.path.join(self.land_dir, compiler_land.VERDICT), encoding="utf-8") as f:
            self.assertEqual(json.load(f)["pushed"], verdict["pushed"])

    def test_a_red_bookmark_is_found_and_the_rest_land(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        self.lane_bookmark("bad", {"bad": "x\n"})
        self.lane_bookmark("c", {"c.txt": "c\n"})
        status, verdict = self.land("a", "bad", "c")
        self.assertEqual(status, 1)
        self.assertEqual({b: v["result"] for b, v in verdict["bookmarks"].items()},
                         {"a": "landed", "bad": "culprit", "c": "landed"})
        self.assertEqual(self.files_at_remote_rewrite(), [".gitignore", "a.txt", "base.txt", "c.txt"])
        heads = self.jj_at(self.land_dir, "log", "--no-graph", "-r", "heads(all()) ~ @ ~ bookmarks()",
                           "-T", 'description.first_line() ++ "\\n"')
        self.assertNotIn("land:", heads)  # red and superseded merges are abandoned

    def test_a_bookmark_breaking_only_the_self_build_is_the_culprit(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        self.lane_bookmark("selfbreak", {"selfbreak": "x\n"})
        repo = compiler_land.Repo(self.land_dir)
        beside = (*FAKE_BESIDE, ("selfbuild", ["sh", "-c", "test ! -e selfbreak"]))
        status, verdict = compiler_land.land(repo, ["a", "selfbreak"], False, compiler_land.Lander(repo, FAKE_CHECK, beside))
        self.assertEqual(status, 1)
        self.assertEqual({b: v["result"] for b, v in verdict["bookmarks"].items()},
                         {"a": "landed", "selfbreak": "culprit"})
        red = next(a for a in verdict["attempts"] if a["bookmarks"] == ["selfbreak"])
        self.assertEqual([s["name"] for s in red["stages"] if s["status"]], ["selfbuild"])

    def test_a_failed_first_stage_skips_the_rest(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        repo = compiler_land.Repo(self.land_dir)
        first = (("check", ["false"]), ("prepare", ["true"]))
        status, verdict = compiler_land.land(repo, ["a"], True, compiler_land.Lander(repo, first, FAKE_BESIDE))
        self.assertEqual(status, 1)
        self.assertEqual([s["name"] for s in verdict["attempts"][0]["stages"]], ["check"])

    def test_the_real_stages_prepare_first_and_run_the_own_tests_beside_the_self_build(self):
        self.assertEqual([name for name, _ in compiler_land.FIRST], ["prepare"])
        self.assertIn(("test", ["./x", "test"]), compiler_land.BESIDE)
        self.assertIn(("selfbuild", ["./x", "selfbuild"]), compiler_land.BESIDE)
        self.assertEqual([name for name, _ in compiler_land.AFTER], ["smoke", "corpus"])

    def test_after_stages_run_in_order_only_when_every_beside_stage_passed(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        repo = compiler_land.Repo(self.land_dir)
        after = (("smoke", ["true"]),)
        _, verdict = compiler_land.land(repo, ["a"], True, compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE, after))
        self.assertEqual([s["name"] for s in verdict["attempts"][0]["stages"]], ["check", "test", "lint", "smoke"])
        self.lane_bookmark("bad", {"bad": "x\n"})
        _, verdict = compiler_land.land(repo, ["bad"], True, compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE, after))
        self.assertNotIn("smoke", [s["name"] for s in verdict["attempts"][0]["stages"]])

    def test_a_conflict_names_files_and_bookmarks_and_lands_nothing(self):
        before = self.remote_rewrite()
        self.lane_bookmark("one", {"base.txt": "one\n"})
        self.lane_bookmark("two", {"base.txt": "two\n"})
        status, verdict = self.land("one", "two")
        self.assertEqual(status, 1)
        self.assertEqual(verdict["attempts"][0]["conflicts"], {"base.txt": ["one", "two"]})
        self.assertEqual(verdict["attempts"][0]["stages"], [])
        self.assertEqual(self.remote_rewrite(), before)

    def test_dry_run_pushes_nothing(self):
        before = self.remote_rewrite()
        self.lane_bookmark("a", {"a.txt": "a\n"})
        status, verdict = self.land("a", dry_run=True)
        self.assertEqual(status, 0)
        self.assertTrue(verdict["dry_run"])
        self.assertEqual(verdict["pushed"], "")
        self.assertEqual(verdict["bookmarks"]["a"]["result"], "landed")
        self.assertEqual(self.remote_rewrite(), before)

    def test_rewrite_moved_during_the_run_is_refused(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        self.lane_bookmark("sneak", {"s.txt": "s\n"})
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE)
        real_stages = lander.stages

        def stages_then_someone_pushes(attempt):
            real_stages(attempt)
            self.jj("bookmark", "set", "rewrite", "-r", "sneak")
            self.jj("git", "push", "-b", "rewrite")

        lander.stages = stages_then_someone_pushes
        with self.assertRaisesRegex(compiler_land.LandError, "not a fast-forward"):
            compiler_land.land(repo, ["a"], False, lander)

    def test_a_bookmark_amended_during_the_run_is_refused(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE)
        real_stages = lander.stages

        def stages_then_the_lane_amends(attempt):
            real_stages(attempt)
            self.jj("describe", "-r", "a", "-m", "a, amended")

        lander.stages = stages_then_the_lane_amends
        with self.assertRaisesRegex(compiler_land.LandError, "a changed during the run"):
            compiler_land.land(repo, ["a"], False, lander)
        self.assertNotIn("amended", self.jj("log", "--no-graph", "-r", "rewrite@origin", "-T", "description"))

    def test_a_conflicted_commit_in_a_bookmark_is_refused(self):
        self.lane_bookmark("one", {"base.txt": "one\n"})
        self.jj("new", "rewrite@origin")
        self.write("base.txt", "other\n")
        self.jj("commit", "-m", "other")
        self.jj("new", "one", "@-", "-m", "conflicted merge")
        self.jj("bookmark", "set", "conflicted", "-r", "@")  # local only: jj refuses to push a conflict
        with self.assertRaisesRegex(compiler_land.LandError, "conflicted commits"):
            self.land("conflicted")

    def test_a_stage_writing_an_unignored_file_fails_the_merge(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, (("check", ["sh", "-c", "echo x > stray.out"]),), FAKE_BESIDE)
        status, verdict = compiler_land.land(repo, ["a"], False, lander)
        self.assertEqual(status, 1)
        self.assertEqual(verdict["bookmarks"]["a"]["result"], "culprit")
        self.assertIn("stray.out", verdict["attempts"][0]["stages"][-1]["log"])

    def test_workspace_option_lands_from_another_checkout(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        with (mock.patch.object(compiler_land, "FIRST", FAKE_CHECK), mock.patch.object(compiler_land, "BESIDE", FAKE_BESIDE),
              mock.patch.object(compiler_land, "AFTER", ())):
            status = compiler_land.main(["a", "--dry-run", "--workspace", self.land_dir], ROOT)
        self.assertEqual(status, 0)
        self.assertTrue(os.path.exists(os.path.join(self.land_dir, compiler_land.VERDICT)))

    def test_a_test_stage_without_a_summary_fails(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, FAKE_CHECK, (("test", ["true"]),))
        status, verdict = compiler_land.land(repo, ["a"], False, lander)
        self.assertEqual(status, 1)
        self.assertEqual(verdict["bookmarks"]["a"]["result"], "culprit")
        self.assertEqual(verdict["attempts"][0]["stages"][-1]["name"], "test-summary")

    def test_a_selftest_stage_without_a_summary_fails(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        repo = compiler_land.Repo(self.land_dir)
        lander = compiler_land.Lander(repo, FAKE_CHECK, FAKE_BESIDE, (("selftest", ["true"]),))
        status, verdict = compiler_land.land(repo, ["a"], False, lander)
        self.assertEqual(status, 1)
        self.assertEqual(verdict["attempts"][0]["stages"][-1]["name"], "selftest-summary")

    def test_a_bookmark_already_in_rewrite_is_refused(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        self.assertEqual(self.land("a")[0], 0)
        tip = self.remote_rewrite()
        with self.assertRaisesRegex(compiler_land.LandError, "already in rewrite: nothing to land"):
            self.land("a")
        self.assertEqual(self.remote_rewrite(), tip)

    def test_a_bookmark_that_is_not_what_origin_has_is_refused(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        self.jj("new", "a")
        self.write("more.txt", "more\n")
        self.jj("commit", "-m", "not pushed")
        self.jj("bookmark", "set", "a", "-r", "@-")
        tip = self.remote_rewrite()
        with self.assertRaisesRegex(compiler_land.LandError, "push it"):
            self.land("a")
        self.assertEqual(self.remote_rewrite(), tip)

    def test_a_dirty_working_copy_is_refused(self):
        self.lane_bookmark("a", {"a.txt": "a\n"})
        with open(os.path.join(self.land_dir, "stray.txt"), "w", encoding="utf-8") as f:
            f.write("x\n")
        with self.assertRaisesRegex(compiler_land.LandError, "working copy has changes"):
            self.land("a")


class UsageTest(unittest.TestCase):
    def test_no_bookmark_or_a_repeated_one_is_a_usage_error(self):
        self.assertEqual(compiler_land.main([], ROOT), 2)
        self.assertEqual(compiler_land.main(["a", "a"], ROOT), 2)
        self.assertEqual(compiler_land.main(["a", "--workspace"], ROOT), 2)

    def test_counts_sum_every_result_line(self):
        with tempfile.NamedTemporaryFile("w", suffix=".log", delete=False) as f:
            f.write("test result: ok. 3 passed; 0 failed; 1 filtered out\n"
                    "test result: ok. 1269 passed; 0 failed; 2 skipped; 0 filtered out\n"
                    "test result: FAILED. 2 passed; 1 failed; 0 filtered out\n")
        try:
            self.assertEqual(compiler_land.test_counts(f.name),
                             {"passed": 1274, "failed": 1, "skipped": 2, "filtered": 1, "results": 3})
        finally:
            os.unlink(f.name)


if __name__ == "__main__":
    unittest.main()
