"""./x test --affected (tools/xcli/compiler_affected.py): which test modules a change selects, and why."""

import contextlib
import io
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402
from xcli import compiler_affected as affected  # noqa: E402

# A small tree: `app` uses `lib` (by a name inside it) and std.text; `golden_test` embeds a fixture directory;
# `stdlib` embeds the build step's copy of std/; `lone` imports nothing.
TREE = {
    "std/text.charmi": "pub fn f() {}\n",
    "std/mem.charmi": "pub fn g() {}\n",
    "std/text/scan.charmi": "import std.mem\n",
    "compiler/charmi.toml": "[package]\n",
    "compiler/src/base/lib.charmi": "import std.text.scan.Scanner as S\npub struct Lib {}\n",
    "compiler/src/app/app.charmi": "import base.lib.Lib\nimport std.text\ntest \"app\" {}\n",
    "compiler/src/app/golden_test.charmi": 'const G: embed.Dir = @embed_dir("fixtures/golden")\ntest "g" {}\n',
    "compiler/src/app/fixtures/golden/one.txt": "1\n",
    "compiler/src/driver/stdlib.charmi": ('const T: embed.Dir = @embed_dir("../../target/embedded-std")\n'
                                         '// @embed_file("../not/read.txt") in a comment is no embed\n'),
    "compiler/src/driver/stdlib_test.charmi": "import driver.stdlib\ntest \"s\" {}\n",
    "compiler/src/lone.charmi": "test \"lone\" {}\n",
}


def write_tree(root: str, files: dict[str, str]) -> None:
    for rel, text in files.items():
        path = os.path.join(root, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)


class SelectTest(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        write_tree(self.tmp.name, TREE)
        self.graph = affected.build_graph(self.tmp.name)

    def tearDown(self):
        self.tmp.cleanup()

    def selected(self, *changed: str) -> affected.Selection:
        return affected.select(self.graph, list(changed))

    def test_only_modules_with_test_blocks_under_src_are_tests(self):
        self.assertEqual(self.graph.tests, {"compiler/src/app/app.charmi", "compiler/src/app/golden_test.charmi",
                                            "compiler/src/driver/stdlib_test.charmi", "compiler/src/lone.charmi"})

    def test_import_of_a_name_resolves_to_its_module(self):
        self.assertEqual(self.graph.deps["compiler/src/app/app.charmi"],
                         {"compiler/src/base/lib.charmi", "std/text.charmi"})

    def test_a_changed_module_selects_its_transitive_importers_with_the_chain(self):
        got = self.selected("std/mem.charmi")
        self.assertEqual(got.tests, ["compiler/src/app/app.charmi", "compiler/src/driver/stdlib_test.charmi"])
        self.assertEqual(got.why["compiler/src/app/app.charmi"],
                         ["compiler/src/app/app.charmi", "compiler/src/base/lib.charmi", "std/text/scan.charmi",
                          "std/mem.charmi"])

    def test_a_changed_test_module_selects_itself(self):
        got = self.selected("compiler/src/lone.charmi")
        self.assertEqual(got.tests, ["compiler/src/lone.charmi"])
        self.assertEqual(got.why["compiler/src/lone.charmi"], ["compiler/src/lone.charmi"])

    def test_a_file_inside_an_embedded_directory_selects_the_embedder(self):
        got = self.selected("compiler/src/app/fixtures/golden/one.txt")
        self.assertEqual(got.tests, ["compiler/src/app/golden_test.charmi"])
        self.assertEqual(got.why["compiler/src/app/golden_test.charmi"],
                         ["compiler/src/app/golden_test.charmi", "compiler/src/app/fixtures/golden",
                          "compiler/src/app/fixtures/golden/one.txt"])

    def test_the_embedded_std_copy_stands_for_std(self):
        self.assertIn("std", self.graph.deps["compiler/src/driver/stdlib.charmi"])
        self.assertIn("compiler/src/driver/stdlib_test.charmi", self.selected("std/text.charmi").tests)

    def test_an_embed_in_a_comment_is_ignored(self):
        self.assertNotIn("compiler/src/not/read.txt", self.graph.deps["compiler/src/driver/stdlib.charmi"])

    def test_the_manifest_selects_everything(self):
        got = self.selected("docs/x.md", "compiler/charmi.toml")
        self.assertEqual(got.everything, "compiler/charmi.toml")
        self.assertEqual(len(got.tests), 4)
        self.assertIn("every test module", "\n".join(affected.report(got, ["compiler/charmi.toml"], 4)))

    def test_files_outside_the_graph_select_nothing(self):
        got = self.selected("docs/x.md", "tools/xcli/compiler.py")
        self.assertEqual(got.tests, [])
        self.assertIn("0 of 4", affected.report(got, ["docs/x.md"], 4)[0])

    def test_report_names_each_selected_module_and_its_chain(self):
        got = self.selected("compiler/src/base/lib.charmi")
        lines = affected.report(got, ["compiler/src/base/lib.charmi"], 4)
        self.assertEqual(lines[1], "  compiler/src/app/app.charmi  <- compiler/src/base/lib.charmi")


class ChangedFilesTest(unittest.TestCase):
    """The change set from a git checkout: the lane's commits and its uncommitted edits, not the base's."""

    def git(self, *argv: str) -> None:
        subprocess.run(["git", "-c", "user.name=t", "-c", "user.email=t@t", *argv], cwd=self.repo, check=True,
                       capture_output=True)

    def test_lane_commits_and_working_copy_but_not_later_base_commits(self):
        with tempfile.TemporaryDirectory() as tmp:
            self.repo = os.path.join(tmp, "repo")
            write_tree(self.repo, {"a.txt": "a\n", "b.txt": "b\n", "c.txt": "c\n"})
            self.git("init", "-q", "-b", "rewrite")
            self.git("add", ".")
            self.git("commit", "-qm", "base")
            self.git("checkout", "-qb", "lane")
            write_tree(self.repo, {"a.txt": "lane\n"})
            self.git("commit", "-qam", "lane")
            self.git("checkout", "-q", "rewrite")
            write_tree(self.repo, {"c.txt": "landed later\n"})
            self.git("commit", "-qam", "later")
            self.git("update-ref", "refs/remotes/origin/rewrite", "rewrite")
            self.git("checkout", "-q", "lane")
            write_tree(self.repo, {"b.txt": "edited\n"})
            self.assertEqual(affected.changed_files(self.repo, "rewrite@origin"), ["a.txt", "b.txt"])


class RunTest(unittest.TestCase):
    """What `--affected` runs: nothing, the files one by one, or one whole-package build filtered to them."""

    def run_affected(self, selected):
        with mock.patch.object(xcompiler, "affected_tests", return_value=selected), \
                mock.patch.object(xcompiler, "current_binary", return_value=True), \
                mock.patch.object(xcompiler, "llvm_lld_words", return_value=["-L"]), \
                mock.patch.object(xcompiler, "run", return_value=0) as run, \
                contextlib.redirect_stdout(io.StringIO()):
            self.assertEqual(xcompiler.cmd_test(["--affected"]), 0)
        if not run.called:
            return None, None
        return run.call_args.args[0], run.call_args.kwargs["env"].get("CHARMI_NO_CACHE")

    def test_no_selected_module_runs_nothing(self):
        self.assertEqual(self.run_affected([]), (None, None))

    def test_a_few_modules_run_file_by_file(self):
        argv, _ = self.run_affected(["compiler/src/a.charmi", "compiler/src/b/c.charmi"])
        self.assertEqual(argv, [xcompiler.BINARY, "test", "-L", os.path.join(xcompiler.ROOT, "compiler/src/a.charmi"),
                                os.path.join(xcompiler.ROOT, "compiler/src/b/c.charmi")])

    def test_many_modules_build_the_package_once_filtered_to_them(self):
        files = [f"compiler/src/m{i}.charmi" for i in range(affected.PER_FILE_MAX + 1)]
        argv, no_cache = self.run_affected(files)
        self.assertEqual(argv[:3], [xcompiler.BINARY, "test", "-L"])
        self.assertEqual(argv[3:5], ["--filter", "m0\t"])
        self.assertEqual(argv.count("--filter"), len(files))
        self.assertEqual(no_cache, "1")

    def test_a_whole_build_input_runs_everything(self):
        argv, no_cache = self.run_affected(None)
        self.assertEqual((argv, no_cache), ([xcompiler.BINARY, "test", "-L"], "1"))

    def test_module_filter_names_the_module(self):
        self.assertEqual(affected.module_filter("compiler/src/cli/lsp.charmi"), "cli.lsp\t")


class ParseTest(unittest.TestCase):
    def test_default_base_and_dry_run(self):
        self.assertEqual(xcompiler.parse_affected(["--affected"]), ("rewrite@origin", False))
        self.assertEqual(xcompiler.parse_affected(["--affected", "main@origin", "--dry-run"]), ("main@origin", True))

    def test_unknown_flag_is_refused(self):
        with self.assertRaises(SystemExit):
            xcompiler.parse_affected(["--affected", "--bogus"])


if __name__ == "__main__":
    unittest.main()
