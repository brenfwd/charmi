"""Workspaces (phase 12e, D-2034..D-2037) from the outside: a root charmi.toml
with ``[workspace] members``, one ``charmi.lock`` and one ``target/`` at the
root, ``-p`` / ``--workspace`` / ``--exclude``, ``charmi new`` adding a member,
``tree`` and ``clean`` across the members, profiles from the root, and the
errors (exact text).  A single package is unchanged (test_charmi_cmd covers it
byte for byte; here: no lock or ``target/`` moves and no new output).

    uv run python -m unittest tests.charmc.test_workspace   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_charmi_cmd import CharmiTest  # noqa: E402


class WorkspaceTest(CharmiTest):
    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def exists(self, *parts: str) -> bool:
        return os.path.exists(os.path.join(self.work, *parts))

    def make_workspace(self) -> None:
        """crates/app (a program using crates/util), crates/util (a library),
        tools/lint (a program, added by `charmi new`)."""
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\n')
        for args in (("new", "crates/app"), ("new", "--lib", "crates/util")):
            r = self.charmi(*args, "--vcs", "none")
            self.assertEqual(r.returncode, 0, r.stderr)
        r = self.charmi("add", "../util", cwd=os.path.join(self.work, "crates", "app"))
        self.assertEqual(r.returncode, 0, r.stderr)
        main = self.read("crates", "app", "src", "main.charmi")
        self.write("crates/app/src/main.charmi", main.replace(
            "pub fn main(env: Env) !void {", "import util\n\npub fn main(env: Env) !void {"))


class LayoutTests(WorkspaceTest):
    def test_new_adds_a_member(self) -> None:
        self.make_workspace()
        # a glob covers crates/*: nothing written
        self.assertEqual(self.read("charmi.toml"), '[workspace]\nmembers = ["crates/*"]\n')
        r = self.charmi("new", "tools/lint", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "     Created program package `lint` in tools/lint/\n"
                                   "       Added tools/lint to `[workspace] members` in charmi.toml\n"
                                   "        Next: cd tools/lint && charmi run\n")
        self.assertEqual(self.read("charmi.toml"), '[workspace]\nmembers = ["crates/*", "tools/lint"]\n')

    def test_one_lock_one_target(self) -> None:
        self.make_workspace()
        self.charmi("new", "tools/lint", "--vcs", "none")
        r = self.charmi("build")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Skipping util (a library: `charmi test` checks it)", r.stderr)
        self.assertTrue(self.exists("target", "dev", "app"))
        self.assertTrue(self.exists("target", "dev", "lint"))
        self.assertFalse(self.exists("crates", "app", "target"))
        self.assertTrue(self.exists("charmi.lock"))
        self.assertFalse(self.exists("crates", "app", "charmi.lock"))
        lock = self.read("charmi.lock")
        self.assertIn('name = "util"', lock)
        self.assertIn('source = "path+crates/util"', lock)
        # a member built from its own directory uses the root's target/ and lock
        os.remove(os.path.join(self.work, "target", "dev", "app"))
        app = os.path.join(self.work, "crates", "app")
        r = self.charmi("run", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "Hello, world!\n")
        r = self.charmi("build", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.exists("target", "dev", "app"))
        self.assertFalse(self.exists("crates", "app", "target"))
        self.assertFalse(self.exists("crates", "app", "charmi.lock"))
        self.assertEqual(self.read("charmi.lock"), lock)

    def test_select(self) -> None:
        self.make_workspace()
        self.charmi("new", "tools/lint", "--vcs", "none")
        r = self.charmi("run", "-p", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "Hello, world!\n")
        r = self.charmi("run")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: `run` runs one program, and 2 are selected: app, lint\n"
                                   "  = help: pick one: `charmi run -p NAME`\n")
        r = self.charmi("run", "-p", "util")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: `util` is a library: `run` needs a program (a package with "
                                   "`src/main.charmi` or `[package] main`)\n"
                                   "  = help: test it with `charmi test -p util`\n")
        r = self.charmi("build", "-p", "util")
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: `util` is a library: `build` works on programs\n"
                                   "  = help: `charmi test -p util` checks and tests it\n")
        r = self.charmi("build", "-p", "nope")
        self.assertEqual(r.returncode, 1)
        real = os.path.realpath(self.work)
        self.assertEqual(r.stderr, f"error: package `nope` is not a member of the workspace at {real}\n"
                                   "  = help: members are: app, util, lint; add it to `[workspace] members`\n")
        r = self.charmi("build", "--workspace", "--exclude", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.exists("target", "dev", "lint"))
        self.assertFalse(self.exists("target", "dev", "app"))
        r = self.charmi("build", "-p", "app", "src/main.charmi")
        self.assertEqual(r.returncode, 2)
        self.assertIn("`-p`, `--workspace`, `--exclude` and `--affected` select packages: give them without a FILE", r.stderr)
        # -p from inside a member picks another member
        r = self.charmi("check", "-p", "lint", cwd=os.path.join(self.work, "crates", "app"))
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_test_summary(self) -> None:
        self.make_workspace()
        r = self.charmi("test")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(r.stderr.endswith("test summary (2 packages):\n"
                                          "  ok      app (crates/app)\n"
                                          "  ok      util (crates/util)\n"), r.stderr)
        self.write("crates/util/src/util.charmi", self.read("crates", "util", "src", "util.charmi")
                   .replace("testing.expect_eq(u32, 5,", "testing.expect_eq(u32, 6,"))
        r = self.charmi("test")
        self.assertEqual(r.returncode, 1)
        self.assertIn("  FAILED  util (crates/util)\n", r.stderr)
        self.assertIn("Testing util", r.stdout)

    def test_test_jobs(self) -> None:
        # D-2073: `--jobs N` runs the members' tests in parallel children; the output is the sequential
        # run's, in member order, whichever finished first.
        self.make_workspace()
        seq = self.charmi("test")
        self.assertEqual(seq.returncode, 0, seq.stderr)
        par = self.charmi("test", "--jobs", "2")
        self.assertEqual(par.returncode, 0, par.stderr)
        self.assertEqual(par.stdout, seq.stdout)
        self.assertTrue(par.stderr.endswith("test summary (2 packages):\n"
                                            "  ok      app (crates/app)\n"
                                            "  ok      util (crates/util)\n"), par.stderr)
        self.write("crates/util/src/util.charmi", self.read("crates", "util", "src", "util.charmi")
                   .replace("testing.expect_eq(u32, 5,", "testing.expect_eq(u32, 6,"))
        r = self.charmi("test", "-j", "2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("  FAILED  util (crates/util)\n", r.stderr)
        self.assertIn("  ok      app (crates/app)\n", r.stderr)
        self.assertLess(r.stdout.index("Testing app"), r.stdout.index("Testing util"))
        r = self.charmi("test", "--jobs", "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid --jobs `0` (expected a whole number above 0, or `auto`)", r.stderr)

    def test_test_jobs_report_every_member_after_a_compile_error(self) -> None:
        # D-2181: `test` reports every member.  A member that does not compile in the first batch used to keep
        # the later batches from starting, and the summary then failed with an internal error.
        self.make_workspace()
        r = self.charmi("new", "--lib", "crates/zed", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        main = self.read("crates", "app", "src", "main.charmi")
        self.write("crates/app/src/main.charmi", main.replace("Ok()", "let x: u32 = true\n    Ok()"))
        r = self.charmi("test", "-j", "2")
        self.assertEqual(r.returncode, 1)
        self.assertNotIn("internal compiler error", r.stderr)
        self.assertIn("  FAILED  app (crates/app)\n", r.stderr)
        self.assertIn("  ok      util (crates/util)\n", r.stderr)
        self.assertIn("  ok      zed (crates/zed)\n", r.stderr)

    def test_tree_and_clean(self) -> None:
        self.make_workspace()
        self.charmi("new", "tools/lint", "--vcs", "none")
        r = self.charmi("tree")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, "app\n└── util v0.0.0 (path ../util)\n\nutil\n\nlint\n")
        r = self.charmi("tree", "-p", "lint")
        self.assertEqual(r.stdout, "lint\n")
        self.assertEqual(self.charmi("build").returncode, 0)
        r = self.charmi("clean", "-p", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.exists("target", "dev", "app"))
        self.assertTrue(self.exists("target", "dev", "lint"))
        r = self.charmi("clean", cwd=os.path.join(self.work, "tools", "lint"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertFalse(self.exists("target"))

    def test_profiles_from_the_root(self) -> None:
        self.make_workspace()
        with open(os.path.join(self.work, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write('\n[profile.fast]\ninherits = "release"\n')
        app = os.path.join(self.work, "crates", "app")
        r = self.charmi("build", "--profile", "fast", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.exists("target", "fast", "app"))
        with open(os.path.join(app, "charmi.toml"), "a", encoding="utf-8") as f:
            f.write('\n[profile.mine]\ninherits = "dev"\n')
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("the `[profile.*]` tables of a workspace member are ignored", r.stderr)
        # the note points at the first `[profile.NAME]` header
        self.assertRegex(r.stderr, r"--> charmi\.toml:\d+:1\n")
        r = self.charmi("build", "--profile", "nope", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("or one you define: `[profile.nope]` in ../../charmi.toml\n", r.stderr)

    def test_check_of_a_library_member(self) -> None:
        # WK4: a library has no entry module, so `check` checks its modules as `test --no-run` does
        self.make_workspace()
        util = os.path.join(self.work, "crates", "util")
        r = self.charmi("check", "-p", "util")
        self.assertEqual(r.returncode, 0, r.stderr)
        r = self.charmi("check")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Skipping util", r.stderr)
        r = self.charmi("check", cwd=util)
        self.assertEqual(r.returncode, 0, r.stderr)
        src = os.path.join(util, "src", "util.charmi")
        with open(src, "a", encoding="utf-8") as f:
            f.write("\npub fn broken() i32 { true }\n")
        for args, cwd in ((("check", "-p", "util"), self.work), (("check",), util), (("check",), self.work)):
            r = self.charmi(*args, cwd=cwd)
            self.assertNotEqual(r.returncode, 0, (args, cwd))
            self.assertIn("util.charmi", r.stderr)
        # `build` still has nothing to build in a library
        r = self.charmi("build", "-p", "util")
        self.assertEqual(r.returncode, 1)
        self.assertIn("is a library: `build` works on programs", r.stderr)

    def test_new_in_a_workspace_writes_no_member_gitignore(self) -> None:
        # WK6 (h): the member builds into the root's target/, so its own .gitignore would ignore nothing
        self.make_workspace()
        self.assertFalse(self.exists("crates", "app", ".gitignore"))
        self.assertFalse(self.exists("crates", "util", ".gitignore"))

    def test_clean_of_a_library_says_nothing_was_built(self) -> None:
        self.make_workspace()
        r = self.charmi("clean", "-p", "util")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stderr, "       Clean util (nothing built)\n")


class OutsidePathDependencyTests(WorkspaceTest):
    def test_a_path_dependency_outside_the_workspace_is_allowed_with_a_note(self) -> None:
        # D-2038: it builds as part of its requester; the note says it is not a member.
        self.make_workspace()
        outside = os.path.join(os.path.dirname(self.work), os.path.basename(self.work) + "-outside")
        self.addCleanup(shutil.rmtree, outside, ignore_errors=True)
        os.makedirs(os.path.join(outside, "src"))
        with open(os.path.join(outside, "charmi.toml"), "w", encoding="utf-8") as f:
            f.write('[package]\nname = "extra"\n')
        with open(os.path.join(outside, "src", "extra.charmi"), "w", encoding="utf-8") as f:
            f.write("pub fn one() i32 { 1 }\n")
        toml = self.read("crates", "app", "charmi.toml")
        self.write("crates/app/charmi.toml", toml + 'extra = { path = "%s" }\n' % outside)
        r = self.charmi("check", "-p", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        root = os.path.realpath(self.work)
        self.assertIn("note: the path dependency `extra` of `app` is outside the workspace at " + root + "\n", r.stderr)
        self.assertIn("= help: it is not a member: `-p` and `charmi test` at the root do not reach it; move it under "
                      "the root and list it in `[workspace] members` to work on it with the others\n", r.stderr)
        # A member dependency inside the workspace says nothing.
        self.assertEqual(r.stderr.count("is outside the workspace"), 1, r.stderr)


class MemberDirectoryTests(WorkspaceTest):
    """Commands run from inside a member (12e/12n review findings)."""

    def test_p_from_another_member_prints_relative_paths(self) -> None:
        self.make_workspace()
        self.charmi("new", "tools/lint", "--vcs", "none")
        self.write("tools/lint/src/main.charmi", "pub fn main(env: Env) !void {\n    let x: u8 = true\n    Ok()\n}\n")
        app = os.path.join(self.work, "crates", "app")
        r = self.charmi("check", "-p", "lint", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("--> ../../tools/lint/src/main.charmi:2:", r.stderr)
        self.assertNotIn(self.work, r.stderr)
        r = self.charmi("check", "-p", "lint", "--error-format=short", cwd=app)
        self.assertTrue(r.stderr.startswith("../../tools/lint/src/main.charmi:2:"), r.stderr)

    def test_one_compile_from_the_root_and_from_the_member(self) -> None:
        self.make_workspace()
        # the repository anchors `../util` (the cache holds no path outside an anchor)
        os.makedirs(os.path.join(self.work, ".git"))
        app = os.path.join(self.work, "crates", "app")
        r = self.charmi("build", "-v", "-p", "app")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Compiling app", r.stderr)
        r = self.charmi("build", "-v", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Compiling app", r.stderr)

    def test_invalid_root_manifest_is_reported_from_a_member(self) -> None:
        self.make_workspace()
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\nmembers = []\n')
        root = self.charmi("check")
        self.assertEqual(root.returncode, 1)
        app = os.path.join(self.work, "crates", "app")
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 1)
        self.assertIn("is not valid TOML", root.stderr)
        self.assertIn("is not valid TOML", r.stderr)
        self.assertIn("../../charmi.toml", r.stderr)

    def test_member_toolchain_pin_is_a_note(self) -> None:
        self.make_workspace()
        app = os.path.join(self.work, "crates", "app")
        manifest = os.path.join(app, "charmi.toml")
        with open(manifest, encoding="utf-8") as f:
            text = f.read()
        with open(manifest, "w", encoding="utf-8") as f:
            f.write(text.replace("[package]\n", '[package]\ntoolchain = "deadbeefcafe"\n', 1))
        r = self.charmi("check", cwd=app)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("note: the `toolchain` of a workspace member is ignored: a workspace's pin is its root's "
                      "(`toolchain` in the root charmi.toml's `[workspace]`; `charmi toolchain pin` writes it)", r.stderr)


@unittest.skipUnless(hasattr(os, "symlink"), "needs symlinks")
class SymlinkedMemberTests(WorkspaceTest):
    """WK6 (e), D-2750: the real path of a directory decides where it is.  A member that is a symlink to a package
    outside the workspace is a member of it from the root; from inside (where the working directory is the real
    path) the package is on its own, with its own `target/`."""

    def test_the_real_path_wins(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\n')
        real = os.path.join(self.tmp, "ext", "pkg")
        r = self.charmi("new", real, "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        os.makedirs(os.path.join(self.work, "crates"))
        os.symlink(real, os.path.join(self.work, "crates", "pkg"))
        r = self.charmi("build", "-p", "pkg")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.exists("target", "dev", "pkg"))
        self.assertFalse(os.path.exists(os.path.join(real, "target")))
        r = self.charmi("build", cwd=os.path.join(self.work, "crates", "pkg"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(os.path.exists(os.path.join(real, "target", "dev", "pkg")))


class ErrorTests(WorkspaceTest):
    def test_missing_member(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["app"]\n')
        r = self.charmi("build")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0101]: workspace member `app` does not exist", r.stderr)
        self.assertIn("= help: make it a package (`charmi new app`), or remove it from `[workspace] members`"
                      " in `charmi.toml`", r.stderr)
        # WK6 (g): the error points at the `members` key
        self.assertRegex(r.stderr, r"--> charmi\.toml:2:1\n")

    def test_duplicate_names_and_entries(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["a", "b"]\n')
        self.write("a/charmi.toml", '[package]\nname = "x"\n')
        self.write("b/charmi.toml", '[package]\nname = "x"\n')
        r = self.charmi("build")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0001]: two workspace members are named `x`: `a` and `b`", r.stderr)
        self.assertRegex(r.stderr, r"--> charmi\.toml:2:1\n")
        self.write("charmi.toml", '[workspace]\nmembers = ["a", "a"]\n')
        r = self.charmi("build")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0001]: `a` is listed twice in `[workspace] members`", r.stderr)

    def test_nested_workspace_and_no_name(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["a", "b"]\n')
        self.write("a/charmi.toml", '[package]\nname = "a"\n\n[workspace]\nmembers = []\n')
        self.write("b/charmi.toml", '[package]\nversion = "1.0.0"\n')
        r = self.charmi("build")
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0001]: workspace member `a` is a workspace root itself", r.stderr)
        self.assertIn("a member cannot be a workspace root", r.stderr)
        self.assertIn("error[K0101]: workspace member `b` has no `[package] name`", r.stderr)

    def test_bad_members_value(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = "crates"\n')
        r = self.charmi("build")
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("`workspace.members` in `charmi.toml` must be a list of directory names", r.stderr)
        self.assertIn('write e.g. `members = ["crates/*"]`', r.stderr)


class SinglePackageTests(WorkspaceTest):
    def test_unlisted_package_is_on_its_own(self) -> None:
        # a package below a workspace root that does not list it keeps its own lock and target/
        self.write("charmi.toml", '[workspace]\nmembers = ["crates/*"]\nexclude = ["crates/old"]\n')
        r = self.charmi("new", "crates/old", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotIn("Added", r.stderr)
        r = self.charmi("build", cwd=os.path.join(self.work, "crates", "old"))
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.exists("crates", "old", "target", "dev", "old"))
        self.assertFalse(self.exists("target"))

    def test_p_on_a_single_package(self) -> None:
        r = self.charmi("new", "kv", "--vcs", "none")
        self.assertEqual(r.returncode, 0, r.stderr)
        kv = os.path.join(self.work, "kv")
        r = self.charmi("build", "-p", "kv", cwd=kv)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertTrue(self.exists("kv", "target", "dev", "kv"))
        r = self.charmi("build", "-p", "other", cwd=kv)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error: package `other` is not this package (`kv`)\n"
                                   "  = help: to work on several packages together, make a workspace: "
                                   "`[workspace] members = [\"crates/*\"]` in the root charmi.toml\n")


if __name__ == "__main__":
    unittest.main()
