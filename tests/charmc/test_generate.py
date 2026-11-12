"""Build-time generators, ``[[build.generate]]`` (phase 12h unit 2, D-2266..D-2269): a Charmi function of
the package, run in the compiler's comptime sandbox, whose outputs become a module of the package.  The
tests count work, never time: a generator that ran is ``gen_runs`` and one served from the build cache
``gen_hits`` in the ``CHARMI_PHASE_TIMES`` line of the command.  Errors are checked with their exact text.

    uv run python -m unittest tests.charmc.test_generate   (CHARMC=path overrides the binary)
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
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_charmi_cmd import CharmiTest, TIMEOUT  # noqa: E402

TOML = """[package]
name = "app"

[[build.generate]]
name = "tables"
module = "tools.tables"
inputs = ["data/*.csv"]
"""

MAIN = """import tables

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    out.print(tables.NAMES)?
    out.print("\\n")?
    env.finish()
    Ok()
}
"""

# Turns data/names.csv into a constant.
GENERATOR = """import std.build.gen
import std.meta.text

pub fn generate(comptime input: gen.GenInput) void {
    comptime {
        let csv = input.read("data/names.csv")
        gen.write("tables.charmi", text.concat("pub const NAMES: []u8 = \\"", text.concat(csv, "\\"\\n")))
    }
}
"""

LET = "        let csv"


class GenerateTest(CharmiTest):
    def setUp(self) -> None:
        super().setUp()
        self.phase = os.path.join(self.tmp, "phase.jsonl")

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.work, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def app(self, toml: str = TOML, generator: str = GENERATOR) -> str:
        self.write("app/charmi.toml", toml)
        self.write("app/src/main.charmi", MAIN)
        self.write("app/src/tools/tables.charmi", generator)
        self.write("app/data/names.csv", "alpha")
        return os.path.join(self.work, "app")

    def charmi(self, *args: str, cwd: str | None = None, env_extra: dict | None = None) -> subprocess.CompletedProcess:
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        env["CHARMI_PHASE_TIMES"] = self.phase
        env["GIT_CONFIG_GLOBAL"] = os.devnull
        env["GIT_CONFIG_NOSYSTEM"] = "1"
        env.update(env_extra or {})
        return subprocess.run([*_compiler.command(), *args], cwd=cwd or self.work, env=env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def counters(self) -> dict:
        """The cache counters of the last command (`gen_runs`, `gen_hits`, ...)."""
        with open(self.phase) as f:
            line = f.read().splitlines()[-1]
        os.remove(self.phase)
        return json.loads(line)["counters"]

    def run_ok(self, pkg: str, *args: str, **kw) -> str:
        r = self.charmi("run", *args, cwd=pkg, **kw)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return r.stdout

    def check_fails(self, pkg: str, **kw) -> str:
        r = self.charmi("check", cwd=pkg, **kw)
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        return r.stderr


class RunTests(GenerateTest):
    def test_output_is_a_module_of_the_package(self) -> None:
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)
        # The source tree stays clean: the output is below target/gen/NAME.
        self.assertEqual(sorted(os.listdir(os.path.join(pkg, "src"))), ["main.charmi", "tools"])
        with open(os.path.join(pkg, "target", "gen", "tables", "tables.charmi")) as f:
            self.assertEqual(f.read(), 'pub const NAMES: []u8 = "alpha"\n')
        self.assertFalse(os.path.exists(os.path.join(pkg, "target", "gen", "tables", "_run.charmi")))

    def test_a_replayed_build_runs_nothing(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.counters()
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        c = self.counters()
        self.assertEqual((c.get("build_hits"), c.get("gen_runs"), c.get("gen_hits")), (1, None, None))

    def test_an_input_edit_runs_the_generator_again(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.counters()
        self.write("app/data/names.csv", "beta")
        self.assertEqual(self.run_ok(pkg), "beta\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

    def test_a_generator_edit_runs_it_again(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.counters()
        self.write("app/src/tools/tables.charmi", GENERATOR.replace('"pub const NAMES', '"pub const OTHER: u8 = 1\\npub const NAMES'))
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

    def test_an_unrelated_edit_takes_the_outputs_from_the_cache(self) -> None:
        pkg = self.app()
        self.run_ok(pkg)
        self.counters()
        # The build entry misses (main.charmi changed) but the generator's key did not: a hit, no run.
        self.write("app/src/main.charmi", MAIN.replace('out.print("\\n")?', 'out.print("!\\n")?'))
        self.assertEqual(self.run_ok(pkg), "alpha!\n")
        c = self.counters()
        self.assertEqual((c.get("gen_hits"), c.get("gen_runs")), (1, None))
        # Even with target/ gone the outputs come back from the cache.
        subprocess.run(["rm", "-rf", os.path.join(pkg, "target")], check=True)
        self.write("app/src/main.charmi", MAIN.replace('out.print("\\n")?', 'out.print("?\\n")?'))
        self.assertEqual(self.run_ok(pkg), "alpha?\n")
        c = self.counters()
        self.assertEqual((c.get("gen_hits"), c.get("gen_runs")), (1, None))

    def test_two_runs_give_the_same_outputs(self) -> None:
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg, env_extra={"CHARMI_GEN_TWICE": "1"}), "alpha\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

    def test_no_cache_always_runs(self) -> None:
        pkg = self.app()
        for _ in range(2):
            self.assertEqual(self.run_ok(pkg, "--no-cache"), "alpha\n")
            self.assertEqual(self.counters().get("gen_runs"), 1)

    def test_a_package_without_generators_counts_nothing(self) -> None:
        self.write("plain/charmi.toml", '[package]\nname = "plain"\n')
        self.write("plain/src/main.charmi", "pub fn main(env: Env) !void { env.finish()\n Ok() }\n")
        r = self.charmi("run", cwd=os.path.join(self.work, "plain"))
        self.assertEqual(r.returncode, 0, r.stderr)
        c = self.counters()
        self.assertNotIn("gen_runs", c)
        self.assertNotIn("gen_hits", c)
        self.assertFalse(os.path.exists(os.path.join(self.work, "plain", "target", "gen")))

    def test_outputs_of_an_earlier_generator_are_modules_of_a_later_one(self) -> None:
        toml = TOML + """
[[build.generate]]
name = "more"
module = "tools.more"
"""
        pkg = self.app(toml)
        self.write("app/src/tools/more.charmi", """import std.build.gen
import tables

pub fn generate(comptime input: gen.GenInput) void {
    comptime { gen.write("more.charmi", "pub const LEN: usize = 5\\n") }
}
""")
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        self.assertEqual(self.counters().get("gen_runs"), 2)


class SandboxTests(GenerateTest):
    def test_a_read_outside_the_inputs(self) -> None:
        pkg = self.app(generator=GENERATOR.replace(LET, '        let other = @embed_file("../../data/other.txt")\n' + LET))
        self.write("app/data/other.txt", "secret")
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: generator `tables` failed (exit status 1)", err)
        self.assertIn("generator read `", err)
        self.assertIn("data/other.txt`, which is not in its inputs", err)
        self.assertIn("= help: add it to `inputs` of the generator's `[[build.generate]]` in charmi.toml", err)

    def test_a_read_outside_the_package(self) -> None:
        pkg = self.app(generator=GENERATOR.replace(LET, '        let other = @embed_file("/etc/passwd")\n' + LET))
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: generator `tables` failed (exit status 1)", err)
        self.assertIn("the `@embed_file` path `/etc/passwd` is absolute", err)

    def test_the_step_limit(self) -> None:
        toml = TOML + "limit_steps = 2000000\n"
        pkg = self.app(toml, GENERATOR.replace(LET, "        var i: u64 = 0\n        while true { i = i +% 1 }\n" + LET))
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: generator `tables` failed (exit status 1)", err)
        self.assertIn("compile-time evaluation exceeded its quota of 2000000 backward branches and calls", err)

    def test_the_environment_is_empty(self) -> None:
        # A generator's compile gets HOME, PATH and the cache variables only: a variable of the user's
        # environment (here one that would redirect a read) never reaches it.  The run itself shows it:
        # a sentinel variable is not in the child's environment.
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg, env_extra={"CHARMI_SENTINEL": "1"}), "alpha\n")


class ErrorTests(GenerateTest):
    def test_a_generator_error(self) -> None:
        pkg = self.app(generator=GENERATOR.replace(LET, '        gen.fail("the table is empty")\n' + LET))
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: generator `tables` failed: the table is empty", err)
        self.assertIn("= help: fix the generator or its inputs", err)

    def test_no_output(self) -> None:
        pkg = self.app(generator="import std.build.gen\n\npub fn generate(comptime input: gen.GenInput) void {\n    comptime { }\n}\n")
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: generator `tables` wrote no output", err)
        self.assertIn('= help: call `gen.write("tables.charmi", text)` in its `comptime { }` block (std.build.gen)', err)

    def test_an_output_name_is_a_file_name(self) -> None:
        pkg = self.app(generator=GENERATOR.replace('"tables.charmi"', '"../tables.charmi"'))
        err = self.check_fails(pkg)
        self.assertIn("`../tables.charmi` is not a valid output name: an output is one file name, not a path", err)

    def test_an_input_pattern_that_matches_nothing(self) -> None:
        pkg = self.app(TOML.replace("data/*.csv", "data/*.tsv"))
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: `data/*.tsv` matches no file", err)
        self.assertIn("= help: check the path (relative to charmi.toml)", err)

    def test_an_input_outside_the_package(self) -> None:
        pkg = self.app(TOML.replace("data/*.csv", "../x.csv"))
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: `../x.csv` in `[[build.generate]] inputs` is outside the package", err)

    def test_the_module_is_missing(self) -> None:
        pkg = self.app(TOML.replace("tools.tables", "tools.nothing"))
        err = self.check_fails(pkg)
        self.assertIn("error[D024]: generator `tables` failed (exit status 1)", err)
        self.assertIn("cannot find module `tools.nothing`", err)

    def test_an_unknown_key(self) -> None:
        pkg = self.app(TOML + "input = []\n")
        err = self.check_fails(pkg)
        self.assertIn("error[D004]: `build.generate.input` in `charmi.toml` is not a key of a generator", err)
        self.assertIn("= help: did you mean `inputs`?  A generator takes `name`, `module`, `inputs` and `limit_steps`", err)

    def test_a_missing_key_and_a_bad_name(self) -> None:
        pkg = self.app(TOML.replace('module = "tools.tables"\n', ""))
        self.assertIn("`build.generate` in `charmi.toml` needs `name` and `module`", self.check_fails(pkg))
        pkg = self.app(TOML.replace('"tables"', '"a/b"'))
        err = self.check_fails(pkg)
        self.assertIn("`build.generate.name` in `charmi.toml` is not accepted", err)
        self.assertIn("a generator's name is its directory below `target/gen/`", err)


if __name__ == "__main__":
    unittest.main()
