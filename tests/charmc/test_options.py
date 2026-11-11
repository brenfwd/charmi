"""`[options]` and `std.build.option` / `std.build.profile` (phase 12f unit 2, D-2151..D-2155) from the
outside: typed defaults in charmi.toml, `--option NAME=VALUE` (and `PKG/NAME=VALUE`), the build cache keyed by
the values, and the errors (exact text).

The real std/build.charmi does not declare `option` and `profile` yet: the checked-in wasm seed cannot compile
a std that does (phase A, charmc only).  These tests run against a copy of std with the two declarations
appended; phase B moves them into std/build.charmi (scratch/STATE.md).

    uv run python -m unittest tests.charmc.test_options   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_charmi_cmd import CharmiTest  # noqa: E402

# What phase B adds to std/build.charmi.
STD_ADDITION = """
/// The value of the calling package's `[options]` entry `name`: its default, or what `--option` set.
@intrinsic("build.option")
pub fn option(comptime T: type, comptime name: []u8) T

/// How the build is optimised: `Debug` (`-O0`), `Release` (`-O1` to `-O3`) or `Size` (`-Os`).
pub const Profile = enum { Debug, Release, Size }

@intrinsic("build.profile")
fn profile_raw() u8

/// The calling build's profile.
pub fn profile() Profile {
    match profile_raw() {
        0 => Profile.Debug,
        2 => Profile.Size,
        _ => Profile.Release,
    }
}
"""

APP_TOML = """[package]
name = "app"

[options]
max_players = 20
verbose = false
motd = "hello"
"""

APP_MAIN = """import std.build

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    out.println(u32, build.option(u32, "max_players"))?
    comptime if build.option(bool, "verbose") { out.print("verbose\\n")? }
    out.print(build.option([]u8, "motd"))?
    out.print("\\n")?
    comptime if build.profile() == build.Profile.Debug { out.print("debug\\n")? }
    comptime if build.profile() == build.Profile.Release { out.print("release\\n")? }
    comptime if build.profile() == build.Profile.Size { out.print("size\\n")? }
    env.finish()
    Ok()
}
"""

_std_dir: str | None = None


def stand_in_std() -> str:
    global _std_dir
    if _std_dir is None:
        _std_dir = tempfile.mkdtemp(prefix="charmi-std-options-")
        dst = os.path.join(_std_dir, "std")
        shutil.copytree(os.path.join(ROOT, "std"), dst)
        with open(os.path.join(dst, "build.charmi"), "a", encoding="utf-8") as f:
            f.write(STD_ADDITION)
    return os.path.join(_std_dir, "std")


def tearDownModule() -> None:
    if _std_dir:
        shutil.rmtree(_std_dir, ignore_errors=True)


class OptionTest(CharmiTest):
    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def app(self, toml: str = APP_TOML, main: str = APP_MAIN) -> str:
        self.write("app/charmi.toml", toml)
        self.write("app/src/main.charmi", main)
        return os.path.join(self.work, "app")

    def charmi_std(self, cmd: str, *args: str, cwd: str):
        return self.charmi(cmd, "--stdlib", stand_in_std(), *args, cwd=cwd)

    def run_ok(self, pkg: str, *args: str) -> str:
        r = self.charmi_std("run", *args, cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout

    def check_err(self, pkg: str, *args: str) -> str:
        r = self.charmi_std("check", *args, cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        return r.stderr


class ValueTests(OptionTest):
    def test_defaults_and_overrides(self) -> None:
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg), "20\nhello\ndebug\n")
        self.assertEqual(self.run_ok(pkg, "--option", "max_players=50"), "50\nhello\ndebug\n")
        self.assertEqual(self.run_ok(pkg, "--option=verbose=true", "--option", "motd=hi there"),
                         "20\nverbose\nhi there\ndebug\n")
        self.assertEqual(self.run_ok(pkg, "--option", "app/max_players=7"), "7\nhello\ndebug\n")
        # a name set twice: the last value
        self.assertEqual(self.run_ok(pkg, "--option", "max_players=1", "--option", "max_players=2"),
                         "2\nhello\ndebug\n")

    def test_profile(self) -> None:
        pkg = self.app()
        self.assertTrue(self.run_ok(pkg, "-O2").endswith("release\n"))
        self.assertTrue(self.run_ok(pkg, "-Os").endswith("size\n"))
        self.assertTrue(self.run_ok(pkg, "-O0").endswith("debug\n"))

    def test_cache_keyed_by_options(self) -> None:
        pkg = self.app()

        def compiled(*args: str) -> bool:
            r = self.charmi_std("build", "-v", *args, cwd=pkg)
            self.assertEqual(r.returncode, 0, r.stderr)
            return "Compiling app" in r.stderr
        self.assertTrue(compiled())
        self.assertTrue(compiled("--option", "max_players=50"))  # another value: a miss
        self.assertFalse(compiled("--option", "max_players=50"))  # then a hit
        self.assertFalse(compiled())  # the default's entry still serves
        self.assertTrue(compiled("--option", "max_players=50", "--option", "verbose=true"))
        self.assertFalse(compiled("--option", "verbose=true", "--option", "max_players=50"))  # one spelling
        # `a` and `app/a` name one option: the order decides, so it is part of the key
        self.assertTrue(compiled("--option", "app/max_players=3", "--option", "max_players=1"))
        self.assertTrue(compiled("--option", "max_players=1", "--option", "app/max_players=3"))
        # an edit of the default in charmi.toml is a miss too
        self.app(APP_TOML.replace("= 20", "= 21"))
        self.assertTrue(compiled())

    def test_negative_integer(self) -> None:
        pkg = self.app(APP_TOML.replace("max_players = 20", "delta = -5"),
                       APP_MAIN.replace('u32, build.option(u32, "max_players")', 'i32, build.option(i32, "delta")')
                       .replace('build.option(bool, "verbose")', 'false'))
        self.assertTrue(self.run_ok(pkg).startswith("-5\n"))


class ErrorTests(OptionTest):
    def test_undeclared_option_in_code(self) -> None:
        pkg = self.app(main=APP_MAIN.replace('"max_players"', '"max_playes"'))
        self.assertEqual(self.check_err(pkg),
                         "error[D023]: option `max_playes` is not declared in charmi.toml\n"
                         " --> src/main.charmi:6:40\n"
                         "  |\n"
                         '6 |     out.println(u32, build.option(u32, "max_playes"))?\n'
                         "  |                                        ^^^^^^^^^^^^ not in `[options]`\n"
                         "  = help: did you mean `max_players`?  options are: max_players, verbose, motd\n"
                         "\n"
                         "error: aborting due to 1 previous error\n")

    def test_no_options_table(self) -> None:
        pkg = self.app('[package]\nname = "app"\n')
        err = self.check_err(pkg)
        self.assertIn("error[D023]: option `max_players` is not declared in charmi.toml\n", err)
        self.assertIn("= help: add it under [options], e.g. `[options]` then `max_players = 0`\n", err)

    def test_wrong_type(self) -> None:
        pkg = self.app(main=APP_MAIN.replace('build.option(bool, "verbose")', 'build.option(u32, "verbose")'))
        err = self.check_err(pkg)
        self.assertIn("error[D023]: option `verbose` is a boolean in charmi.toml, but it is read as `u32`\n", err)
        self.assertIn("^^^ not the option's type\n", err)
        self.assertIn("= help: read it as `bool`, or change its default under [options]\n", err)

    def test_wrong_type_int_as_string(self) -> None:
        pkg = self.app(main=APP_MAIN.replace('build.option(u32, "max_players")', 'build.option([]u8, "max_players")'))
        err = self.check_err(pkg)
        self.assertIn("option `max_players` is an integer in charmi.toml, but it is read as `[]u8`\n", err)
        self.assertIn("= help: read it as an integer type such as `u32`, or change its default under [options]\n", err)

    def test_value_does_not_fit(self) -> None:
        pkg = self.app(main=APP_MAIN.replace('build.option(u32, "max_players")', 'build.option(u8, "max_players")')
                       .replace("println(u32", "println(u8"))
        self.assertIn("option `max_players` is 20", self.run_ok(pkg, "--option", "max_players=20") and "option `max_players` is 20")
        err = self.check_err(pkg, "--option", "max_players=300")
        self.assertIn("error[D023]: option `max_players` is 300, which does not fit `u8`\n", err)
        self.assertIn("= help: read it as a wider integer type, or change its default under `[options]` (or `--option`)\n", err)

    def test_unknown_option_on_the_command_line(self) -> None:
        pkg = self.app()
        err = self.check_err(pkg, "--option", "max_playes=3")
        self.assertIn("error[D023]: package `app` has no option `max_playes`\n", err)
        self.assertIn("= help: did you mean `max_players`?  options are: max_players, verbose, motd\n", err)

    def test_bad_value_on_the_command_line(self) -> None:
        pkg = self.app()
        err = self.check_err(pkg, "--option", "max_players=lots")
        self.assertIn("error[D023]: `--option max_players=lots`: `max_players` is an integer, not `lots`\n", err)
        self.assertIn("= help: write a whole number, e.g. `--option max_players=32`\n", err)
        err = self.check_err(pkg, "--option", "verbose=yes")
        self.assertIn("`verbose` is a boolean, not `yes`\n", err)
        self.assertIn("= help: write `--option verbose=true` or `--option verbose=false`\n", err)

    def test_option_without_a_value(self) -> None:
        err = self.check_err(self.app(), "--option", "max_players")
        self.assertIn("error[D023]: `--option max_players` needs a value\n", err)
        self.assertIn("= help: write `--option NAME=VALUE`, e.g. `--option max_players=50`\n", err)

    def test_unknown_package(self) -> None:
        err = self.check_err(self.app(), "--option", "nope/max_players=1")
        self.assertIn("error[D023]: `--option nope/max_players=1`: there is no package `nope` in this build\n", err)

    def test_manifest_values(self) -> None:
        err = self.check_err(self.app(APP_TOML + "ratio = 1.5\n"))
        self.assertIn("error[D004]: `options.ratio` in `", err)
        self.assertIn("must be `true`/`false`, a whole number or a one-line string\n", err)
        err = self.check_err(self.app(APP_TOML + "1x = 1\n".replace("1x", '"1x"')))
        self.assertIn("is not a name\n", err)


class CommandLineTests(OptionTest):
    def test_empty_and_multiline_values(self) -> None:
        pkg = self.app()
        r = self.charmi_std("check", "--option", "", cwd=pkg)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`--option` takes NAME=VALUE, not an empty text", r.stderr)
        r = self.charmi_std("check", "--option", "motd=a\nb", cwd=pkg)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("`--option` takes one line: a value cannot contain a newline", r.stderr)

    def test_usage_lists_option(self) -> None:
        for cmd in ("build", "test", "check"):
            r = self.charmi("help", cmd)
            self.assertIn("--option NAME=VALUE", r.stdout + r.stderr, cmd)

    def test_tree_rejects_option(self) -> None:
        r = self.charmi("tree", "--option", "max_players=3", cwd=self.app())
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("--option", r.stderr)

    def test_integer_default_too_large(self) -> None:
        err = self.check_err(self.app(APP_TOML + "huge = " + "9" * 31 + "\n"))
        self.assertIn("is an integer too large: an option's integer has at most 30 digits\n", err)
        self.assertIn("= help: use a smaller number, or a string if it is an identifier\n", err)

    def test_help_example_has_the_type_read(self) -> None:
        for t, example in (("bool", "false"), ("u32", "0"), ("[]u8", '""')):
            main = APP_MAIN.replace('build.option(bool, "verbose")', f'build.option({t}, "nope")' if t == "bool" else "false")
            if t != "bool":
                main = APP_MAIN.replace('build.option([]u8, "motd")', f'build.option({t}, "nope")') if t == "[]u8" else \
                    APP_MAIN.replace('build.option(u32, "max_players")', f'build.option({t}, "nope")')
            err = self.check_err(self.app('[package]\nname = "app"\n', main))
            self.assertIn(f"then `nope = {example}`\n", err)


class WorkspaceTests(OptionTest):
    def test_option_goes_to_the_members_that_declare_it(self) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["a", "b"]\n')
        self.write("a/charmi.toml", APP_TOML.replace('"app"', '"a"'))
        self.write("a/src/main.charmi", APP_MAIN)
        self.write("b/charmi.toml", '[package]\nname = "b"\n')
        self.write("b/src/main.charmi", 'pub fn main(env: Env) !void {\n    env.finish()\n    Ok()\n}\n')
        for args in (("--workspace",), ("-p", "a")):
            r = self.charmi_std("check", *args, "--option", "max_players=7", "--option", "b/zzz=1", cwd=self.work)
            self.assertEqual(r.returncode, 0, (args, r.stderr))
        # a name no selected member declares is an error, with the options of all of them
        r = self.charmi_std("check", "--workspace", "--option", "max_playes=7", cwd=self.work)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[D023]: no selected package has the option `max_playes`\n", r.stderr)
        self.assertIn("= help: did you mean `max_players`?  options are: max_players, verbose, motd\n", r.stderr)
        r = self.charmi_std("check", "-p", "b", "--option", "max_players=7", cwd=self.work)
        self.assertEqual(r.returncode, 1, r.stderr)
        # a single package still rejects an unknown name
        r = self.charmi_std("check", "--option", "max_playes=7", cwd=os.path.join(self.work, "a"))
        self.assertEqual(r.returncode, 1, r.stderr)


class LspProfileTests(unittest.TestCase):
    def test_profile_in_the_language_server_is_debug(self) -> None:
        from tests.lsp.lsp_client import LspClient
        from tests.lsp.test_packages import uri_of
        tmp = tempfile.mkdtemp(prefix="charmi-lsp-prof-")
        env = dict(os.environ, CHARMI_STDLIB=stand_in_std())
        c = LspClient(env=env)
        try:
            os.makedirs(os.path.join(tmp, "src"))
            with open(os.path.join(tmp, "charmi.toml"), "w") as f:
                f.write('[package]\nname = "app"\n')
            main = ("import std.build\n\npub fn main() i32 {\n"
                    "    comptime if build.profile() == build.Profile.Debug { let x: u32 = true }\n    0\n}\n")
            path = os.path.join(tmp, "src", "main.charmi")
            with open(path, "w") as f:
                f.write(main)
            c.initialize()
            uri = uri_of(path)
            diags = c.open(uri, main)
            self.assertEqual([d.get("code") for d in diags], ["T001"])
        finally:
            c.shutdown_and_exit()
            shutil.rmtree(tmp, ignore_errors=True)


class DependencyTests(OptionTest):
    def test_a_dependency_reads_its_own_options(self) -> None:
        self.write("util/charmi.toml", '[package]\nname = "util"\n\n[options]\nloud = false\n')
        self.write("util/src/util.charmi",
                   'import std.build\n\npub fn loud() bool { comptime if build.option(bool, "loud") { true } else { false } }\n')
        main = ('import std.build\nimport util\n\npub fn main(env: Env) !void {\n    errdefer env.finish()\n'
                '    var out = env.stdout()\n    out.println(bool, util.loud())?\n    out.println(u32, build.option(u32, "max_players"))?\n'
                '    env.finish()\n    Ok()\n}\n')
        pkg = self.app(APP_TOML + '\n[dependencies]\nutil = { path = "../util" }\n', main)
        self.assertEqual(self.run_ok(pkg), "false\n20\n")
        self.assertEqual(self.run_ok(pkg, "--option", "util/loud=true"), "true\n20\n")
        err = self.check_err(pkg, "--option", "loud=true")
        self.assertIn("error[D023]: package `app` has no option `loud`\n", err)


if __name__ == "__main__":
    unittest.main()
