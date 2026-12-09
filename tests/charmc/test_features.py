"""Features and std.build from the outside: ``[features]``
in charmi.toml, ``--features`` / ``--no-default-features`` / ``--all-features``,
``std.build.feature`` read at comptime, a dependency's features (``features = [..]``,
``default-features = false``, ``optional = true`` with ``dep:``), the build cache
keyed by the selection, and the errors (exact text).  A package without
``[features]`` builds as before (test_charmi_cmd covers it byte for byte).

    uv run python -m unittest tests.charmc.test_features   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_charmi_cmd import CharmiTest  # noqa: E402

# A program that prints which of its features are on.
APP_MAIN = """import std.build

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    comptime if build.feature("tls") { out.print("tls\\n")? }
    comptime if build.feature("fast") { out.print("fast\\n")? }
    out.print(build.package_name())?
    out.print("\\n")?
    env.finish()
    Ok()
}
"""

APP_TOML = """[package]
name = "app"
version = "1.2.0"

[features]
default = ["fast"]
fast = []
tls = []
"""


class FeatureTest(CharmiTest):
    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def app(self, toml: str = APP_TOML, main: str = APP_MAIN) -> str:
        self.write("app/charmi.toml", toml)
        self.write("app/src/main.charmi", main)
        return os.path.join(self.work, "app")

    def run_ok(self, pkg: str, *args: str) -> str:
        r = self.charmi("run", *args, cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        return r.stdout


class SelectionTests(FeatureTest):
    def test_default_and_flags(self) -> None:
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg), "fast\napp\n")
        self.assertEqual(self.run_ok(pkg, "--features", "tls"), "tls\nfast\napp\n")
        self.assertEqual(self.run_ok(pkg, "--no-default-features"), "app\n")
        self.assertEqual(self.run_ok(pkg, "--no-default-features", "--features=tls"), "tls\napp\n")
        self.assertEqual(self.run_ok(pkg, "--all-features", "--no-default-features"), "tls\nfast\napp\n")

    def test_no_features_table(self) -> None:
        """No `[features]`: nothing to select, and `default` reads false."""
        main = APP_MAIN.replace('build.feature("tls")', 'build.feature("default")').replace(
            '    comptime if build.feature("fast") { out.print("fast\\n")? }\n', "")
        pkg = self.app('[package]\nname = "app"\n', main)
        self.assertEqual(self.run_ok(pkg), "app\n")

    def test_unknown_feature_on_the_command_line(self) -> None:
        pkg = self.app()
        r = self.charmi("check", "--features", "tsl", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0002]: package `app` has no feature `tsl`\n", r.stderr)
        self.assertIn("= help: did you mean `tls`?  features are: fast, tls\n", r.stderr)

    def test_unknown_feature_in_code(self) -> None:
        pkg = self.app(main=APP_MAIN.replace('build.feature("tls")', 'build.feature("tsl")'))
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stderr, "error[K0002]: package `app` has no feature `tsl`\n"
                                   " --> src/main.charmi:6:31\n"
                                   "  |\n"
                                   '6 |     comptime if build.feature("tsl") { out.print("tls\\n")? }\n'
                                   "  |                               ^^^^^ not in `[features]`\n"
                                   "  = help: did you mean `tls`?  features are: fast, tls\n"
                                   "\n"
                                   "error: aborting due to 1 previous error\n")

    def test_cache_keyed_by_selection(self) -> None:
        pkg = self.app()
        def compiled(*args: str) -> bool:
            r = self.charmi("build", "-v", *args, cwd=pkg)
            self.assertEqual(r.returncode, 0, r.stderr)
            return "Compiling app" in r.stderr
        self.assertTrue(compiled())
        self.assertTrue(compiled("--features", "tls"))  # a miss: another selection
        self.assertFalse(compiled("--features", "tls"))  # then a hit
        self.assertFalse(compiled())  # and the first entry still serves
        self.assertTrue(compiled("--features", "tls,fast"))
        self.assertFalse(compiled("--features", "fast", "--features", "tls"))  # one spelling: one entry


class ManifestTests(FeatureTest):
    def check_err(self, toml: str) -> str:
        pkg = self.app(toml)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        return r.stderr

    def test_unknown_feature_in_a_list(self) -> None:
        err = self.check_err(APP_TOML + 'all = ["tls", "fsat"]\n')
        self.assertIn("error[K0002]: feature `all` turns on `fsat`, which `charmi.toml` does not declare\n", err)
        self.assertIn("= help: did you mean `fast`?  features are: fast, tls, all\n", err)

    def test_cycle(self) -> None:
        err = self.check_err(APP_TOML + 'a = ["b"]\nb = ["a"]\n')
        self.assertIn("error[K0002]: feature `a` turns itself on through `b`\n", err)
        self.assertEqual(err.count("turns itself on"), 1)

    def test_dep_of_a_dependency_that_is_not_optional(self) -> None:
        self.write("util/charmi.toml", '[package]\nname = "util"\n')
        self.write("util/src/util.charmi", "pub fn one() u32 { 1 }\n")
        err = self.check_err(APP_TOML + 'net = ["dep:util"]\n\n[dependencies]\nutil = { path = "../util" }\n')
        self.assertIn("error[K0002]: feature `net` names `dep:util`, but `util` is not an optional dependency\n", err)
        self.assertIn("= help: write `optional = true` in its entry", err)
        err = self.check_err(APP_TOML + 'net = ["dep:http"]\n')
        self.assertIn("error[K0002]: feature `net` names `dep:http`, but `charmi.toml` has no dependency `http`\n",
                      err)

    def test_optional_dependency_never_built(self) -> None:
        self.write("util/charmi.toml", '[package]\nname = "util"\n')
        self.write("util/src/util.charmi", "pub fn one() u32 { 1 }\n")
        pkg = self.app(APP_TOML + '\n[dependencies]\nutil = { path = "../util", optional = true }\n')
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("warning[K0107]: the optional dependency `util` is never built: no feature turns it on\n",
                      r.stderr)
        self.assertIn('= help: add a feature under `[features]`, e.g. `util = ["dep:util"]`', r.stderr)

    def test_bad_values(self) -> None:
        err = self.check_err(APP_TOML + 'x = "tls"\n')
        self.assertIn("error[K0001]: `features.x` in `charmi.toml` must be a list of features and `dep:NAME` entries",
                      err)
        self.write("util/charmi.toml", '[package]\nname = "util"\n')
        err = self.check_err(APP_TOML + '\n[dependencies]\nutil = { path = "../util", optional = "yes" }\n')
        self.assertIn("error[K0001]: `dependencies.util.optional` in `charmi.toml` must be `true` or `false`", err)


class DependencyTests(FeatureTest):
    def util(self, default: str = "[]") -> None:
        self.write("util/charmi.toml", f'[package]\nname = "util"\n\n[features]\ndefault = {default}\nloud = []\n')
        self.write("util/src/util.charmi", 'import std.build\n\npub fn word() []u8 {\n'
                   '    comptime if build.feature("loud") { return "LOUD" }\n    "quiet"\n}\n')

    def main_using_util(self) -> str:
        return APP_MAIN.replace("import std.build\n", "import std.build\nimport util\n").replace(
            'out.print(build.package_name())?', 'out.print(util.word())?')

    def test_requested_features_and_own_view(self) -> None:
        self.util()
        toml = APP_TOML + '\n[dependencies]\nutil = { path = "../util", features = ["loud"] }\n'
        pkg = self.app(toml, self.main_using_util())
        self.assertEqual(self.run_ok(pkg), "fast\nLOUD\n")
        # the dependency's features are its own: `loud` is not app's
        main = self.main_using_util().replace('build.feature("tls")', 'build.feature("loud")')
        pkg = self.app(toml, main)
        r = self.charmi("check", cwd=pkg)
        self.assertIn("error[K0002]: package `app` has no feature `loud`\n", r.stderr)

    def test_default_features_of_a_dependency(self) -> None:
        self.util('["loud"]')
        pkg = self.app(APP_TOML + '\n[dependencies]\nutil = { path = "../util" }\n', self.main_using_util())
        self.assertEqual(self.run_ok(pkg), "fast\nLOUD\n")
        pkg = self.app(APP_TOML + '\n[dependencies]\nutil = { path = "../util", default-features = false }\n',
                       self.main_using_util())
        self.assertEqual(self.run_ok(pkg), "fast\nquiet\n")

    def test_dev_dependency_features(self) -> None:
        """A dev-dependency gets its default features in the package's tests."""
        self.util('["loud"]')
        pkg = self.app(APP_TOML + '\n[dev-dependencies]\nutil = { path = "../util" }\n')
        self.write("app/tests/word_test.charmi", 'import std.testing\nimport util\n\n'
                   'test "loud" {\n    testing.expect(util.word() == "LOUD")?\n}\n')
        r = self.charmi("test", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 passed", r.stdout)

    def test_unknown_feature_of_a_dependency(self) -> None:
        self.util()
        pkg = self.app(APP_TOML + '\n[dependencies]\nutil = { path = "../util", features = ["lowd"] }\n',
                       self.main_using_util())
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0002]: package `util` has no feature `lowd`\n", r.stderr)
        self.assertIn("= help: did you mean `loud`?  features are: loud\n", r.stderr)

    def test_requests_checked_when_off(self) -> None:
        """A typo in an optional dependency's `features` shows before a feature turns it on."""
        self.util()
        toml = APP_TOML.replace('tls = []', 'tls = ["dep:util"]') + \
            '\n[dependencies]\nutil = { path = "../util", optional = true, features = ["lowd"] }\n'
        pkg = self.app(toml)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0002]: package `util` has no feature `lowd`\n", r.stderr)

    def test_bare_dependency_name_in_a_feature(self) -> None:
        self.util()
        pkg = self.app(APP_TOML.replace('tls = []', 'tls = ["util"]') +
                       '\n[dependencies]\nutil = { path = "../util", optional = true }\n')
        r = self.charmi("check", cwd=pkg)
        self.assertIn("error[K0002]: feature `tls` turns on `util`, which `charmi.toml` does not declare\n", r.stderr)
        self.assertIn('= help: `util` is a dependency: write `"dep:util"` to turn it on (it needs `optional = true`)\n',
                      r.stderr)

    def test_optional_dependency_turned_on(self) -> None:
        self.util()
        toml = APP_TOML.replace('tls = []', 'tls = ["dep:util"]') + \
            '\n[dependencies]\nutil = { path = "../util", optional = true, features = ["loud"] }\n'
        main = APP_MAIN.replace('comptime if build.feature("tls") { out.print("tls\\n")? }',
                                'comptime if build.feature("tls") { out.print(util.word())? }').replace(
            "import std.build\n", "import std.build\nimport util\n")
        pkg = self.app(toml, main)
        self.assertEqual(self.run_ok(pkg, "--features", "tls"), "LOUDfast\napp\n")
        self.assertEqual(self.run_ok(pkg), "fast\napp\n")

    def optional_app(self, main: str) -> str:
        self.util()
        toml = APP_TOML.replace('tls = []', 'tls = ["dep:util"]') + \
            '\n[dependencies]\nutil = { path = "../util", optional = true }\n'
        return self.app(toml, main.replace("import std.build\n", "import std.build\nimport util\n"))

    def test_off_dependency_use_is_an_error(self) -> None:
        """An import of an optional dependency that is off resolves; a use outside an untaken `comptime if` is K0002."""
        main = APP_MAIN.replace('comptime if build.feature("tls") { out.print("tls\\n")? }',
                                'out.print(util.word())?')
        pkg = self.optional_app(main)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0002]: `util` is an optional dependency that is off in this build\n", r.stderr)
        self.assertIn("needs feature `tls`", r.stderr)
        self.assertIn('= help: build with `--features tls`, or keep this use under `comptime if build.feature("tls") { .. }`',
                      r.stderr)
        r = self.charmi("check", "--features", "tls", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_off_dependency_use_in_untaken_branch(self) -> None:
        main = APP_MAIN.replace('comptime if build.feature("tls") { out.print("tls\\n")? }',
                                'comptime if build.feature("tls") { out.print(util.word())? }')
        pkg = self.optional_app(main)
        self.assertEqual(self.run_ok(pkg), "fast\napp\n")

    def test_off_dependency_use_through_an_item_import(self) -> None:
        """`import util.word` then `word()` is a use of the off dependency too."""
        main = APP_MAIN.replace("import std.build\n", "import std.build\nimport util.util.word\n").replace(
            'comptime if build.feature("tls") { out.print("tls\\n")? }', "out.print(word())?")
        self.util()
        toml = APP_TOML.replace('tls = []', 'tls = ["dep:util"]') + \
            '\n[dependencies]\nutil = { path = "../util", optional = true }\n'
        pkg = self.app(toml, main)
        r = self.charmi("check", cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[K0002]: `util` is an optional dependency that is off in this build\n", r.stderr)
        r = self.charmi("check", "--features", "tls", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_off_dependency_type_in_untaken_branch(self) -> None:
        self.util()
        main = APP_MAIN.replace('comptime if build.feature("tls") { out.print("tls\\n")? }',
                                'comptime if build.feature("tls") { let w: []u8 = util.word()\n    out.print(w)? }')
        pkg = self.optional_app(main)
        self.assertEqual(self.run_ok(pkg), "fast\napp\n")

    def test_off_dependency_bodies_are_not_checked(self) -> None:
        """An off dependency's function bodies are neither checked nor compiled (even under `--all`); turned on, they are."""
        pkg = self.optional_app(APP_MAIN)
        self.write("util/src/util.charmi", 'pub fn word() []u8 { "quiet" }\n\n'
                   'pub fn broken() u32 {\n    let n: u32 = "not a number"\n    n\n}\n')
        self.assertEqual(self.run_ok(pkg), "fast\napp\n")
        r_off_all = self.charmi("check", "--all", cwd=pkg)
        self.assertEqual(r_off_all.returncode, 0, r_off_all.stderr)
        r = self.charmi("check", "--all", "--features", "tls", cwd=pkg)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("error[T0001]", r.stderr)

    def test_package_feature_on_the_command_line(self) -> None:
        """`--features util/loud` builds the optional dependency `util` with `loud` (Cargo's `dep/feat`)."""
        main = APP_MAIN.replace('comptime if build.feature("tls") { out.print("tls\\n")? }',
                                'out.print(util.word())?')
        pkg = self.optional_app(main)
        self.assertEqual(self.run_ok(pkg, "--features", "util/loud"), "LOUDfast\napp\n")
        r = self.charmi("check", "--features", "nope/loud", cwd=pkg)
        self.assertEqual(r.returncode, 1)
        self.assertIn("error[K0002]: `--features nope/loud`: there is no package `nope` in this build\n", r.stderr)
        self.assertIn("= help: the packages of this build are: app, util\n", r.stderr)
        r = self.charmi("check", "--features", "util/lowd", cwd=pkg)
        self.assertIn("error[K0002]: package `util` has no feature `lowd`\n", r.stderr)

    def test_verbose_prints_the_selected_sets(self) -> None:
        self.util()
        toml = APP_TOML.replace('tls = []', 'tls = ["dep:util"]') + \
            '\n[dependencies]\nutil = { path = "../util", optional = true }\n'
        pkg = self.app(toml)
        r = self.charmi("check", "-v", cwd=pkg)
        self.assertIn("Features app [default, fast], util (off)\n", r.stderr)
        r = self.charmi("check", "-v", "--features", "tls", cwd=pkg)
        self.assertIn("Features app [default, fast, tls], util [default]\n", r.stderr)
        r = self.charmi("check", cwd=pkg)
        self.assertNotIn("Features", r.stderr)

    def test_flag_typo_hint(self) -> None:
        pkg = self.app()
        r = self.charmi("check", "--feature", "tls", cwd=pkg)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("unknown option `--feature` (did you mean `--features`?)", r.stderr)
        r = self.charmi("check", "--frobnicate-everything", cwd=pkg)
        self.assertIn("unknown option `--frobnicate-everything`", r.stderr)
        self.assertNotIn("did you mean", r.stderr)
        # a flag another command takes is not a typo of itself
        r = self.charmi("test", "--keep-going", cwd=pkg)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("unknown option `--keep-going`", r.stderr)
        self.assertNotIn("did you mean", r.stderr)


class TreeAndAddTests(FeatureTest):
    def setUp(self) -> None:
        super().setUp()
        self.write("util/charmi.toml", '[package]\nname = "util"\n\n[features]\nloud = []\n')
        self.write("util/src/util.charmi", "pub fn word() []u8 { \"w\" }\n")

    def test_tree_marks_the_gating_feature(self) -> None:
        toml = APP_TOML.replace('tls = []', 'tls = ["dep:util"]') + \
            '\n[dependencies]\nutil = { path = "../util", optional = true }\n'
        pkg = self.app(toml)
        r = self.charmi("tree", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(r.stdout, 'app v1.2.0\n└── util v0.0.0 (path ../util) (feature "tls")\n')
        r = self.charmi("tree", "--features", cwd=pkg)
        self.assertEqual(r.stdout, 'app v1.2.0 [default, fast]\n└── util v0.0.0 (path ../util) (feature "tls") (off)\n')

    def test_tree_of_a_dependency_with_features(self) -> None:
        toml = APP_TOML + '\n[dependencies]\nutil = { path = "../util", features = ["loud"] }\n'
        pkg = self.app(toml)
        r = self.charmi("tree", "--features", cwd=pkg)
        self.assertEqual(r.stdout, "app v1.2.0 [default, fast]\n└── util v0.0.0 (path ../util) [loud]\n")

    def test_add_optional_and_features(self) -> None:
        pkg = self.app()
        r = self.charmi("add", "../util", "--optional", "--features", "loud", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('util = { path = "../util", optional = true, features = ["loud"] }', self.read("app", "charmi.toml"))
        r = self.charmi("add", "../util", "--features", "bad name!", cwd=pkg)
        self.assertEqual(r.returncode, 2, r.stderr)
        r = self.charmi("add", "../util", "--optional", "--dev", cwd=pkg)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("a dev-dependency cannot be `--optional`", r.stderr)

    def test_add_features_without_optional(self) -> None:
        pkg = self.app()
        r = self.charmi("add", "../util", "--features", "loud,fast", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn('util = { path = "../util", features = ["loud", "fast"] }', self.read("app", "charmi.toml"))


if __name__ == "__main__":
    unittest.main()
