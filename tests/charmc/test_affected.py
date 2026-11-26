"""`--affected` and `charmi query` from the outside.

Each test builds a small workspace in a temporary git repository (no network):

    crates/app    program, depends on util
    crates/tools  program, embeds data/seed.txt
    crates/util   library
    crates/other  library, depends on nothing

and asks `charmi query affected` (which needs no compile) which members a change
reaches: a leaf edit, the root of the graph, an untracked file, a rename, a
deleted file, a manifest, the lock, an embedded file outside the member, notes
that no compile reads, a revision, a dirty tree; the refusals (exact text); and
`test` / `check --affected` on real packages.

    uv run python -m unittest tests.charmc.test_affected   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_charmi_cmd import CharmiTest  # noqa: E402

GIT_ENV = {
    "GIT_AUTHOR_NAME": "t", "GIT_AUTHOR_EMAIL": "t@t", "GIT_COMMITTER_NAME": "t", "GIT_COMMITTER_EMAIL": "t@t",
    "GIT_CONFIG_GLOBAL": os.devnull, "GIT_CONFIG_NOSYSTEM": "1",
}


class AffectedTest(CharmiTest):
    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def git(self, *args: str, cwd: str | None = None) -> str:
        env = dict(os.environ)
        env.update(GIT_ENV)
        r = subprocess.run(["git", *args], cwd=cwd or self.work, env=env, capture_output=True, text=True)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def commit(self, msg: str = "c") -> None:
        self.git("add", "-A")
        self.git("commit", "-q", "-m", msg)

    def make_repo(self, branch: str = "main") -> None:
        self.git("init", "-q", "-b", branch)
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\n')
        self.write("crates/app/charmi.toml",
                   '[package]\nname = "app"\n\n[dependencies]\nutil = { path = "../util" }\n')
        self.write("crates/app/src/main.charmi", "pub fn main() void {}\n")
        self.write("crates/tools/charmi.toml", '[package]\nname = "tools"\n')
        self.write("crates/tools/src/main.charmi",
                   'const DATA = @embed_file("../data/seed.txt")\npub fn main() void {}\n')
        self.write("crates/tools/data/seed.txt", "s\n")
        self.write("crates/tools/note.txt", "n\n")
        self.write("crates/util/charmi.toml", '[package]\nname = "util"\n')
        self.write("crates/util/src/util.charmi", "pub fn one() i32 { 1 }\n")
        self.write("crates/other/charmi.toml", '[package]\nname = "other"\n')
        self.write("crates/other/src/other.charmi", "pub fn two() i32 { 2 }\n")
        self.write("shared/data.txt", "x\n")
        self.write("README.md", "hello\n")
        self.write(".gitignore", "/target/\n")
        self.commit("init")

    def affected(self, *args: str) -> list[str]:
        r = self.charmi("query", "affected", *args)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout.split()


class SetTests(AffectedTest):
    def test_clean_tree_selects_nothing(self) -> None:
        self.make_repo()
        self.assertEqual(self.affected(), [])

    def test_leaf_edit(self) -> None:
        self.make_repo()
        self.write("crates/app/src/main.charmi", "pub fn main() void { }\n")
        self.assertEqual(self.affected(), ["app"])

    def test_root_of_graph_edit_reaches_dependents(self) -> None:
        self.make_repo()
        self.write("crates/util/src/util.charmi", "pub fn one() i32 { 3 }\n")
        self.assertEqual(self.affected(), ["app", "util"])

    def test_untracked_file(self) -> None:
        self.make_repo()
        self.write("crates/util/src/new.charmi", "pub fn n() i32 { 0 }\n")
        self.assertEqual(self.affected(), ["app", "util"])

    def test_ignored_file_does_not_count(self) -> None:
        self.make_repo()
        self.write("target/dev/x", "bin\n")
        self.assertEqual(self.affected(), [])

    def test_rename_counts_both_sides(self) -> None:
        self.make_repo()
        self.git("mv", "crates/tools/note.txt", "crates/other/note.txt")
        self.assertEqual(self.affected(), ["other", "tools"])

    def test_deleted_file(self) -> None:
        self.make_repo()
        os.remove(os.path.join(self.work, "crates", "util", "src", "util.charmi"))
        self.assertEqual(self.affected(), ["app", "util"])

    def test_member_manifest_change(self) -> None:
        self.make_repo()
        self.write("crates/util/charmi.toml", '[package]\nname = "util"\nversion = "0.2.0"\n')
        self.assertEqual(self.affected(), ["app", "util"])

    def test_root_manifest_change_is_everything(self) -> None:
        self.make_repo()
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\n# edit\n')
        self.assertEqual(self.affected(), ["app", "other", "tools", "util"])
        r = self.charmi("check", "--affected")
        self.assertTrue(r.stderr.startswith("Affected: all 4 packages (the root charmi.toml changed)\n"), r.stderr)

    def test_lock_change_is_everything(self) -> None:
        self.make_repo()
        self.write("charmi.lock", "# lock\n")
        self.assertEqual(self.affected(), ["app", "other", "tools", "util"])
        r = self.charmi("check", "--affected")
        self.assertTrue(r.stderr.startswith("Affected: all 4 packages (charmi.lock changed)\n"), r.stderr)

    def test_embedded_file_in_the_member(self) -> None:
        self.make_repo()
        self.write("crates/tools/data/seed.txt", "y\n")
        self.assertEqual(self.affected(), ["tools"])

    def test_file_no_package_holds_reaches_no_one(self) -> None:
        self.make_repo()
        self.write("shared/data.txt", "y\n")
        self.assertEqual(self.affected(), [])

    def test_root_package_owns_its_directory(self) -> None:
        self.make_repo()
        self.write("charmi.toml", '[package]\nname = "top"\n\n[workspace]\nmembers = ["crates/*"]\n')
        self.write("src/main.charmi", "pub fn main() void {}\n")
        self.commit("root package")
        self.write("shared/data.txt", "y\n")
        self.assertEqual(self.affected(), ["top"])
        self.write("crates/other/src/other.charmi", "pub fn two() i32 { 9 }\n")
        self.assertEqual(self.affected(), ["top", "other"])

    def test_markdown_counts_when_a_package_holds_it(self) -> None:
        # `@embed_file` can embed a .md file, so one inside a package counts.
        self.make_repo()
        self.write("README.md", "changed\n")  # at the root, which is no package
        self.assertEqual(self.affected(), [])
        self.write("crates/util/NOTES.md", "n\n")
        self.assertEqual(self.affected(), ["app", "util"])

    def test_non_member_dev_dependency_counts_for_test_only(self) -> None:
        self.make_repo()
        self.write("shared/devlib/charmi.toml", '[package]\nname = "devlib"\n')
        self.write("shared/devlib/src/devlib.charmi", "pub fn d() i32 { 0 }\n")
        self.write("crates/other/charmi.toml",
                   '[package]\nname = "other"\n\n[dev-dependencies]\ndevlib = { path = "../../shared/devlib" }\n')
        self.commit("devlib")
        self.write("shared/devlib/src/devlib.charmi", "pub fn d() i32 { 1 }\n")
        self.assertEqual(self.affected(), [])
        self.assertEqual(self.affected("--dev"), ["other"])

    def test_search_directory_reaches_everyone(self) -> None:
        self.make_repo()
        self.write("shared/data.txt", "y\n")
        r = self.charmi("check", "--affected", "-I", "shared")
        self.assertTrue(r.stderr.startswith(
            "Affected: all 4 packages (a `-I` directory changed)\n"), r.stderr)

    def test_retargeted_symlinked_member(self) -> None:
        self.make_repo()
        for d in ("a", "b"):
            self.write(f"real/{d}/charmi.toml", '[package]\nname = "lnk"\n')
            self.write(f"real/{d}/src/lnk.charmi", "pub fn l() i32 { 0 }\n")
        os.symlink("../real/a", os.path.join(self.work, "crates", "lnk"))
        self.commit("link")
        os.remove(os.path.join(self.work, "crates", "lnk"))
        os.symlink("../real/b", os.path.join(self.work, "crates", "lnk"))
        self.assertIn("lnk", self.affected())

    def test_revision_and_dirty_tree(self) -> None:
        self.make_repo()
        self.write("crates/util/src/util.charmi", "pub fn one() i32 { 3 }\n")
        self.commit("util")
        self.assertEqual(self.affected(), [])  # the default branch is where we are
        self.assertEqual(self.affected("HEAD~1"), ["app", "util"])
        self.write("crates/other/src/other.charmi", "pub fn two() i32 { 4 }\n")  # dirty
        self.assertEqual(self.affected("HEAD~1"), ["app", "other", "util"])
        self.git("checkout", "-q", "-b", "feature")
        self.assertEqual(self.affected("main"), ["other"])

    def test_dev_dependencies_count_for_test_only(self) -> None:
        self.make_repo()
        self.write("crates/other/charmi.toml",
                   '[package]\nname = "other"\n\n[dev-dependencies]\nutil = { path = "../util" }\n')
        self.commit("dev")
        self.write("crates/util/src/util.charmi", "pub fn one() i32 { 3 }\n")
        self.assertEqual(self.affected(), ["app", "util"])
        self.assertEqual(self.affected("--dev"), ["app", "other", "util"])

    def test_non_member_path_dependency(self) -> None:
        self.make_repo()
        self.write("vendor/lib/charmi.toml", '[package]\nname = "lib"\n')
        self.write("vendor/lib/src/lib.charmi", "pub fn l() i32 { 1 }\n")
        self.write("crates/other/charmi.toml",
                   '[package]\nname = "other"\n\n[dependencies]\nlib = { path = "../../vendor/lib" }\n')
        self.commit("vendor")
        self.write("vendor/lib/src/lib.charmi", "pub fn l() i32 { 2 }\n")
        self.assertEqual(self.affected(), ["other"])


class RefusalTests(AffectedTest):
    def test_unknown_revision(self) -> None:
        self.make_repo()
        r = self.charmi("query", "affected", "nope")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: unknown revision `nope`\n  = help: give a branch, tag or commit that "
                                   "exists here (`git branch -a`); a CI checkout may need `git fetch origin "
                                   "BRANCH` first\n")

    def test_no_default_branch(self) -> None:
        self.make_repo("trunk")
        r = self.charmi("query", "affected")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: no default branch found to compare with (no `origin/HEAD`, `main` or "
                                   "`master`)\n  = help: name the revision: `--affected=REV`, e.g. "
                                   "`--affected=origin/main`\n")

    def test_not_a_git_repository(self) -> None:
        self.write("charmi.toml", '[package]\nname = "solo"\n')
        r = self.charmi("check", "--affected")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `--affected` needs a git repository", r.stderr)
        self.assertIn("  = help: run it in a clone", r.stderr)

    def test_shallow_clone_without_the_base(self) -> None:
        self.make_repo()
        self.write("a.txt", "1\n")
        self.commit("main2")
        self.git("checkout", "-q", "-b", "side", "HEAD~1")
        self.write("crates/other/src/other.charmi", "pub fn two() i32 { 5 }\n")
        self.commit("side")
        clone = os.path.join(self.tmp, "clone")
        self.git("clone", "-q", "--depth=1", "--no-single-branch", "file://" + self.work, clone, cwd=self.tmp)
        self.git("checkout", "-q", "side", cwd=clone)
        r = self.charmi("query", "affected", "origin/main", cwd=clone)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: this is a shallow clone and does not hold the common ancestor with "
                                   "`origin/main`\n  = help: deepen it: `git fetch --deepen=100` (or `git fetch "
                                   "--unshallow`), or pass a revision the clone has\n")


class QueryTests(AffectedTest):
    def test_members_deps_rdeps(self) -> None:
        self.make_repo()
        self.assertEqual(self.charmi("query", "members").stdout, "app\nother\ntools\nutil\n")
        self.assertEqual(self.charmi("query", "deps", "-p", "app").stdout, "util\n")
        self.assertEqual(self.charmi("query", "rdeps", "util").stdout, "app\n")
        self.assertEqual(self.charmi("query", "rdeps", "other").stdout, "")
        app = os.path.join(self.work, "crates", "app")
        self.assertEqual(self.charmi("query", "deps", cwd=app).stdout, "util\n")

    def test_transitive(self) -> None:
        self.make_repo()
        self.write("crates/util/charmi.toml",
                   '[package]\nname = "util"\n\n[dependencies]\nother = { path = "../other" }\n')
        self.assertEqual(self.charmi("query", "deps", "-p", "app").stdout, "util\n")
        self.assertEqual(self.charmi("query", "deps", "-p", "app", "--transitive").stdout, "other\nutil\n")
        self.assertEqual(self.charmi("query", "rdeps", "other", "--transitive").stdout, "app\nutil\n")

    def test_why_names_the_manifest_line(self) -> None:
        self.make_repo()
        self.write("crates/util/charmi.toml",
                   '[package]\nname = "util"\n\n[dependencies]\nother = { path = "../other" }\n')
        want = ("app -> util  (crates/app/charmi.toml:5)\n"
                "util -> other  (crates/util/charmi.toml:5)\n")
        self.assertEqual(self.charmi("query", "why", "other", "--from", "app").stdout, want)
        # from the first member nothing depends on
        self.assertEqual(self.charmi("query", "why", "other").stdout, want)
        r = self.charmi("query", "why", "tools", "--from", "app")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error: `app` does not depend on `tools`", r.stderr)
        self.assertIn("  = help: ", r.stderr)

    def test_json(self) -> None:
        self.make_repo()
        rows = [json.loads(x) for x in self.charmi("query", "members", "--json").stdout.splitlines()]
        self.assertEqual(rows[0], {"name": "app", "dir": "crates/app"})
        self.assertEqual(len(rows), 4)
        rows = [json.loads(x) for x in
                self.charmi("query", "why", "util", "--from", "app", "--json").stdout.splitlines()]
        self.assertEqual(rows, [{"from": "app", "to": "util", "manifest": "crates/app/charmi.toml",
                                 "line": 5, "dev": False}])

    def test_unknown_package(self) -> None:
        self.make_repo()
        real = os.path.realpath(self.work)
        r = self.charmi("query", "rdeps", "nope")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, f"error: package `nope` is not a member of the workspace at {real}\n"
                                   "  = help: members are: app, other, tools, util; add it to `[workspace] "
                                   "members`\n")
        r = self.charmi("query", "why", "uti")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, f"error: package `uti` is not a member of the workspace at {real}\n"
                                   "  = help: did you mean `util`? members are: app, other, tools, util; "
                                   "add it to `[workspace] members`\n")
        for k in range(6):
            self.write(f"crates/p{k}/charmi.toml", f'[package]\nname = "p{k}"\n')
        r = self.charmi("query", "rdeps", "zzz")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, f"error: package `zzz` is not a member of the workspace at {real}\n"
                                   "  = help: the workspace has 10 members: `charmi query members` lists them; "
                                   "a new one goes in `[workspace] members`\n")

    def test_why_swapped_arguments(self) -> None:
        self.make_repo()
        r = self.charmi("query", "why", "app", "--from", "util")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: `util` does not depend on `app`\n"
                                   "  = help: `app` depends on `util`, so the arguments look swapped: "
                                   "`charmi query why util --from app` shows that path "
                                   "(`why NAME` takes the dependency, `--from` the dependent)\n")

    def test_from_is_only_for_why(self) -> None:
        self.make_repo()
        r = self.charmi("query", "affected", "--from", "main")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: `--from` only applies to `query why`; `query affected` takes the "
                                   "revision as an argument: `charmi query affected REV`\n"
                                   "  = help: `charmi query --help` lists the subcommands and options\n")

    def test_not_a_git_repository(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\n')
        self.write("crates/a/charmi.toml", '[package]\nname = "a"\n')
        r = self.charmi("query", "affected")
        self.assertEqual(r.returncode, 1)
        self.assertTrue(r.stderr.startswith("error: `charmi query affected` needs a git repository, and "), r.stderr)
        self.assertTrue(r.stderr.endswith("is not in one\n  = help: run it in a clone\n"), r.stderr)
        r = self.charmi("check", "--affected")
        self.assertIn("help: run it in a clone, or build everything without `--affected`", r.stderr)

    def test_dash_p_and_exclude_summary(self) -> None:
        self.make_repo()
        self.write("crates/util/src/util.charmi", "pub fn one() i32 { 3 }\n")
        r = self.charmi("check", "--affected", "-p", "util")
        self.assertTrue(r.stderr.startswith("Affected: 1 of 4 packages (util; 1 more affected but not selected)\n"),
                        r.stderr)
        r = self.charmi("check", "--affected", "-p", "tools", "--exclude", "tools")
        self.assertEqual((r.returncode, r.stderr),
                         (0, "Affected: no package selected (`-p` and `--exclude` left none)\n"))

    def test_revision_needs_an_equals_sign(self) -> None:
        self.make_repo()
        r = self.charmi("check", "--affected", "main")
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith(
            "error: `--affected` takes its revision after an `=`: write `--affected=main` (a bare word is read as a "
            "FILE)\n"), r.stderr)

    def test_run_with_nothing_affected(self) -> None:
        self.make_repo()
        r = self.charmi("run", "--affected")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stderr.endswith("Nothing to run: no affected package\n"), r.stderr)

    def test_cycle(self) -> None:
        self.make_repo()
        self.write("crates/util/charmi.toml",
                   '[package]\nname = "util"\n\n[dependencies]\napp = { path = "../app" }\n')
        r = self.charmi("query", "members")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: workspace members depend on each other in a cycle: app -> util -> app\n"
                                   "  = help: break the cycle: move the shared code into a package both depend "
                                   "on\n")
        self.write("crates/util/charmi.toml",
                   '[package]\nname = "util"\n\n[dependencies]\nother = { path = "../other" }\n')
        self.write("crates/other/charmi.toml",
                   '[package]\nname = "other"\n\n[dependencies]\nutil = { path = "../util" }\n')
        real = os.path.realpath(self.work)
        r = self.charmi("check", "-p", "app")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(
            r.stderr,
            "error[K0101]: dependency cycle: util -> other -> util\n"
            f" --> {real}/crates/other/charmi.toml:5:1\n"
            "  |\n"
            '5 | util = { path = "../util" }\n'
            "  | ^^^^^^^^^^^^^^^^^^^^^^^^^^^ part of a cycle\n"
            "  = note: `util` is first required by app -> util\n"
            f"  = note: in the dependency package `other 0.0.0` (path {real}/crates/other)\n"
            "  = help: packages cannot depend on each other in a loop\n\n"
            "error: aborting due to 1 previous error\n",
        )

    def test_sparse_checkout_skips_members_outside_the_cone(self) -> None:
        self.make_repo()
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/app", "crates/util", "crates/tools", "crates/other"]\n')
        self.commit("explicit members")
        self.assertEqual(self.charmi("query", "members").stderr, "")  # no new output in the common case
        self.git("sparse-checkout", "set", "crates/app", "crates/util")
        r = self.charmi("query", "members")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "note: workspace member `crates/tools` is outside the sparse checkout: skipped\n"
                                   "note: workspace member `crates/other` is outside the sparse checkout: skipped\n")
        self.assertEqual([x.split()[0] for x in r.stdout.splitlines()], ["app", "util"])
        self.write("crates/util/src/util.charmi", "pub fn one() i32 { 3 }\n")
        r = self.charmi("check", "--affected")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: workspace member `crates/tools` is outside the sparse checkout: skipped\n"
                      "note: workspace member `crates/other` is outside the sparse checkout: skipped\n", r.stderr)
        self.assertIn("Affected: 2 of 2 packages (app, util)\n", r.stderr)
        self.git("sparse-checkout", "disable")
        os.rename(os.path.join(self.work, "crates", "other"), os.path.join(self.work, "gone"))
        r = self.charmi("query", "members")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(
            r.stderr,
            "error[K0101]: workspace member `crates/other` does not exist\n"
            " --> charmi.toml:2:1\n"
            "  |\n"
            '2 | members = ["crates/app", "crates/util", "crates/tools", "crates/other"]\n'
            "  | ^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^^ listed in `members`\n"
            "  = help: make it a package (`charmi new crates/other`), or remove it from `[workspace] members` "
            "in `charmi.toml`\n\n"
            "error: aborting due to 1 previous error\n",
        )

    def test_usage_errors(self) -> None:
        self.make_repo()
        r = self.charmi("query")
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("error: `charmi query` needs a subcommand"))
        r = self.charmi("query", "bogus")
        self.assertEqual(r.returncode, 2)
        self.assertEqual(r.stderr, "error: unknown query `bogus`\n"
                                   "  = help: `charmi query --help` lists the subcommands and options\n")


class RunTests(AffectedTest):
    def test_single_package_selects_it_or_nothing(self) -> None:
        r = self.charmi("new", "hello", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.work = os.path.join(self.work, "hello")
        self.git("init", "-q", "-b", "main")
        self.commit("init")
        r = self.charmi("test", "--affected")
        self.assertEqual((r.returncode, r.stdout), (0, ""))
        self.assertEqual(r.stderr, "Affected: none of 1 package (no change reaches one)\n")
        self.write("src/main.charmi", self.read("src", "main.charmi") + "\n// edit\n")
        r = self.charmi("test", "--affected")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stderr.startswith("Affected: 1 of 1 package (hello)\n"), r.stderr)
        self.assertIn("1 passed; 0 failed", r.stdout)

    def test_check_and_test_run_only_the_affected(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\n')
        for args in (("new", "crates/app"), ("new", "--lib", "crates/util"), ("new", "crates/lint")):
            r = self.charmi(*args, "--vcs", "none")
            self.assertEqual(r.returncode, 0, r.stderr)
        r = self.charmi("add", "../util", cwd=os.path.join(self.work, "crates", "app"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.write(".gitignore", "/target/\n/charmi.lock\n")
        self.git("init", "-q", "-b", "main")
        self.commit("init")
        self.write("crates/lint/src/main.charmi", self.read("crates", "lint", "src", "main.charmi") + "\n// e\n")
        r = self.charmi("test", "--affected")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Affected: 1 of 3 packages (lint)\n", r.stderr)
        self.assertNotIn("util", r.stdout + r.stderr)
        r = self.charmi("test", "--affected", "-p", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Affected: none of the selected packages (1 more affected but not selected)", r.stderr)
        r = self.charmi("test", "--affected", "-q")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Affected: 1 of 3 packages (lint)", r.stderr)  # kept under -q


if __name__ == "__main__":
    unittest.main()
