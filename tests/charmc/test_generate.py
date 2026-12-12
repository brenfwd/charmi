"""Build-time generators, ``[[build.generate]]``: a Charmi function of
the package, run in the compiler's comptime sandbox, whose outputs become a module of the package.  The
tests count work, never time: a generator that ran is ``gen_runs`` and one served from the build cache
``gen_hits`` in the ``CHARMI_PHASE_TIMES`` line of the command.  Errors are checked with their exact text.

    uv run python -m unittest tests.charmc.test_generate   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import embed_vendored  # noqa: E402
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
        self.assertEqual(self.run_ok(pkg, env_extra={"CHARMI_TEST_HOOKS": "gen-twice"}), "alpha\n")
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


class TrackedReadTests(GenerateTest):
    """`input.read` of a file `inputs` does not match: read on demand and recorded as an input of the run."""

    NO_INPUTS = TOML.replace('inputs = ["data/*.csv"]\n', "")

    def test_an_undeclared_read_works_and_its_edit_reruns(self) -> None:
        pkg = self.app(toml=self.NO_INPUTS)
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)
        self.write("app/data/names.csv", "beta")
        self.assertEqual(self.run_ok(pkg), "beta\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

    def test_an_edit_to_a_file_it_did_not_read_runs_nothing(self) -> None:
        pkg = self.app(toml=self.NO_INPUTS)
        self.write("app/data/other.csv", "one")
        self.run_ok(pkg)
        self.counters()
        self.write("app/data/other.csv", "two")
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        self.assertIsNone(self.counters().get("gen_runs"))

    def test_a_missing_file(self) -> None:
        pkg = self.app(toml=self.NO_INPUTS, generator=GENERATOR.replace('"data/names.csv"', '"data/typo.csv"'))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed: ", err)
        self.assertIn("generator read `data/typo.csv`, which does not exist", err)


# A loot-table-shaped generator (a game server's `loot_table` decodes 1201 such files): every file of `inputs` decoded with
# `json.parse` (comptime-native), summing a field.
JSON_GENERATOR = """import std.build.gen
import std.heap
import std.json
import std.meta.text

pub fn generate(comptime input: gen.GenInput) void {
    comptime {
        var total: i64 = 0
        for f in input.files {
            defer let doc = json.parse(heap.page(), f.data).ok() ?? return gen.fail(f.name)
            let root = doc.root()
            let rolls = (root.get("rolls") ?? return gen.fail(f.name)).as_i64() ?? 0
            let entries = root.get("entries") ?? return gen.fail(f.name)
            for i in 0..entries.len() {
                let e = entries.at(i) ?? return gen.fail(f.name)
                total += ((e.get("weight") ?? return gen.fail(f.name)).as_i64() ?? 0) * rolls
            }
        }
        gen.write("tables.charmi", text.fmt("pub const NAMES: []u8 = \\"{}\\"\\n", total))
    }
}
"""


# The same generator with `json.decode_const` into typed structs: `f.data` is computed by the comptime loop, so
# each call is made when the loop runs (spec 6.1); a game server wrote its own json tape for want of this.
DECODE_GENERATOR = """import std.build.gen
import std.json
import std.meta.text

const Entry = struct { pub name: []u8, pub weight: i64 }
const Table = struct { pub pool: []u8, pub rolls: i64, pub entries: []Entry }

pub fn generate(comptime input: gen.GenInput) void {
    comptime {
        var total: i64 = 0
        for f in input.files {
            let t = json.decode_const(Table, f.data)
            for e in t.entries { total += e.weight * t.rolls }
        }
        gen.write("tables.charmi", text.fmt("pub const NAMES: []u8 = \\"{}\\"\\n", total))
    }
}
"""


def loot_json(i: int) -> str:
    entries = ",".join(
        '{"name": "minecraft:item_%d_%d", "weight": %d, "tags": ["a%d", "b%d", "c%d"]}' % (i, k, k + 1, k, k, k)
        for k in range(20))
    return '{"pool": "minecraft:blocks/b%d", "rolls": 2, "entries": [%s]}' % (i, entries)


class MemoryBudgetTests(GenerateTest):
    """The comptime json pipeline stays within a memory budget: peak RSS of the compile, a count, not a time."""

    FILES = 400
    BUDGET_KB = 1_500_000  # a game server's 1201-file loot generator took 8.3 GB on the 2026-11-28 compiler.

    def test_many_json_files_decode_within_budget(self) -> None:
        toml = TOML.replace('"data/*.csv"', '"data/loot/*.json"')
        pkg = self.app(toml=toml, generator=JSON_GENERATOR)
        expect = 0
        for i in range(self.FILES):
            self.write("app/data/loot/t%04d.json" % i, loot_json(i))
            expect += sum(k + 1 for k in range(20)) * 2
        probe = ("import resource, subprocess, sys; "
                 "r = subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL, capture_output=True, text=True); "
                 "sys.stderr.write(r.stdout + r.stderr); "
                 "print(r.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)")
        env = dict(os.environ, HOME=self.home, XDG_CACHE_HOME=os.path.join(self.home, ".cache"))
        r = subprocess.run([sys.executable, "-c", probe, *_compiler.command(), "run"], cwd=pkg, env=env,
                           stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        code, peak_kb = (int(x) for x in r.stdout.split()[-2:])
        self.assertEqual(code, 0, r.stderr)
        self.assertIn("%d\n" % expect, r.stderr)
        self.assertLess(peak_kb, self.BUDGET_KB, "peak RSS of the compile")


class DecodeConstTests(GenerateTest):
    def test_decode_const_over_every_input_file(self) -> None:
        toml = TOML.replace('"data/*.csv"', '"data/loot/*.json"')
        pkg = self.app(toml=toml, generator=DECODE_GENERATOR)
        for i in range(5):
            self.write("app/data/loot/t%04d.json" % i, loot_json(i))
        self.assertIn("%d\n" % (5 * sum(k + 1 for k in range(20)) * 2), self.run_ok(pkg))


class SandboxTests(GenerateTest):
    def test_an_embed_outside_the_inputs_is_tracked(self) -> None:
        # `@embed_file` of a package file `inputs` does not list works and is an input of the run, as
        # `input.read`'s is: an edit to it runs the generator again.
        gen = GENERATOR.replace(LET, '        let other = @embed_file("../../data/other.txt")\n' + LET)
        gen = gen.replace("text.concat(csv, ", "text.concat(text.concat(csv, other), ")
        pkg = self.app(generator=gen)
        self.write("app/data/other.txt", "-one")
        self.assertEqual(self.run_ok(pkg), "alpha-one\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)
        self.write("app/data/other.txt", "-two")
        self.assertEqual(self.run_ok(pkg), "alpha-two\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

    def test_input_read_outside_the_package(self) -> None:
        pkg = self.app(generator=GENERATOR.replace('"data/names.csv"', '"../outside.txt"'))
        self.write("outside.txt", "secret")
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed: ", err)
        self.assertIn("../outside.txt", err)
        self.assertNotIn("secret", err)

    def test_a_read_outside_the_package(self) -> None:
        pkg = self.app(generator=GENERATOR.replace(LET, '        let other = @embed_file("/etc/passwd")\n' + LET))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed: the `@embed_file` path `/etc/passwd` is absolute", err)
        self.assertIn("--> src/tools/tables.charmi:", err)

    def test_embed_dir_outside_the_inputs(self) -> None:
        gen_src = (
            "import std.build.gen\n"
            "pub fn generate(comptime input: gen.GenInput) void {\n"
            "    comptime {\n"
            '        let d = @embed_dir("../../secret")\n'
            '        gen.write("tables.charmi", gen.HEADER)\n'
            "    }\n"
            "}\n"
        )
        self.write("app/secret/key.txt", "secret")
        pkg = self.app(generator=gen_src)
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed: generator embedded the directory `secret`, but it may read only the files of its inputs", err)

    def test_the_step_limit(self) -> None:
        toml = TOML + "limit_steps = 2000000\n"
        pkg = self.app(toml, GENERATOR.replace(LET, "        var i: u64 = 0\n        while true { i = i +% 1 }\n" + LET))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed: ", err)
        self.assertIn("ran past its `limit_steps` of ", err)
        self.assertIn("backward branches and calls", err)

    def test_step_limit_is_shared(self) -> None:
        toml = TOML + "limit_steps = 500\n"
        gen_src = (
            "import std.build.gen\n"
            "fn work() u64 {\n"
            "    var s: u64 = 0\n"
            "    var i: u64 = 0\n"
            "    while i < 350 {\n"
            "        s = s +% i\n"
            "        i = i +% 1\n"
            "    }\n"
            "    s\n"
            "}\n"
            "pub fn generate(comptime input: gen.GenInput) void {\n"
            "    let a = comptime { work() }\n"
            "    let b = comptime { work() }\n"
            '    comptime { gen.write("tables.charmi", "pub const X: u64 = 1\\n") }\n'
            "}\n"
        )
        pkg = self.app(toml, gen_src)
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed:", err)
        self.assertIn("ran past its `limit_steps`", err)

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
        self.assertIn("error[K0203]: generator `tables` failed: the table is empty", err)
        self.assertIn("= help: fix the generator or its inputs", err)

    def test_read_typo_names_the_file_at_the_call(self) -> None:
        pkg = self.app(generator=GENERATOR.replace('"data/names.csv"', '"data/typo.csv"'))
        err = self.check_fails(pkg)
        self.assertIn("generator read `data/typo.csv`, which does not exist", err)
        self.assertIn("in the instance `tools.tables.generate(", err)

    def test_no_output(self) -> None:
        pkg = self.app(generator="import std.build.gen\n\npub fn generate(comptime input: gen.GenInput) void {\n    comptime { }\n}\n")
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` wrote no output", err)
        self.assertIn('= help: call `gen.write("tables.charmi", text)` in its `comptime { }` block (std.build.gen)', err)

    def test_an_output_name_is_a_file_name(self) -> None:
        pkg = self.app(generator=GENERATOR.replace('"tables.charmi"', '"../tables.charmi"'))
        err = self.check_fails(pkg)
        self.assertIn("`../tables.charmi` is not a valid output name: an output is one file name, not a path", err)

    def test_an_output_that_cannot_be_written_is_reported_once(self) -> None:
        # fix19c C7: a write failure is a K0203 with the reason (it was a silent failure), once
        # (a cache restore that fails is a miss, not a second report).
        pkg = self.app()
        self.run_ok(pkg)
        out = os.path.join(pkg, "target", "gen", "tables", "tables.charmi")
        os.remove(out)
        os.makedirs(os.path.join(out, "blocker"))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` cannot write its output `", err)
        self.assertEqual(err.count("error["), 1, err)

    def test_scratch_of_a_dead_compile_is_removed(self) -> None:
        # fix19c C7: `.w<pid><a|b>` of a process that is gone does not stay for good.
        pkg = self.app()
        stale = os.path.join(pkg, "target", "gen", "tables", ".w999999999a")
        self.write("app/target/gen/tables/.w999999999a/out/x.charmi", "x")
        self.write("app/target/gen/tables/.w999999999a/_run.charmi", "x")
        self.assertEqual(self.run_ok(pkg, "--no-cache"), "alpha\n")
        self.assertFalse(os.path.exists(stale))

    def test_output_clash_and_reserved_name(self) -> None:
        pkg = self.app(generator=GENERATOR.replace('"tables.charmi"', '"_run.charmi"'))
        self.assertIn("is not a valid output name", self.check_fails(pkg))
        pkg2 = self.app(generator=GENERATOR.replace('"tables.charmi"', '"main.charmi"'))
        self.assertIn("which clashes with `src/main.charmi`", self.check_fails(pkg2))

    def test_two_thousand_long_path_inputs_all_reach_the_generator(self) -> None:
        # The list was one environment string capped at 128 KiB; 2,000 paths of ~110 bytes overflow it.
        count = 2000
        for i in range(count):
            self.write(f"app/data/{'d' * 80}/f{i:04}.dat", "x")
        gen_src = (
            "import std.build.gen\n"
            "pub fn generate(comptime input: gen.GenInput) void {\n"
            "    comptime {\n"
            "        var n = input.files.len\n"
            '        var digits: []u8 = ""\n'
            "        while n > 0 {\n"
            '            digits = text.concat("x", digits)\n'
            "            n -= 1\n"
            "        }\n"
            '        gen.write("tables.charmi", text.concat("pub const NAMES: []u8 = \\"", text.concat(digits, "\\"\\n")))\n'
            "    }\n"
            "}\n"
        ).replace("import std.build.gen\n", "import std.build.gen\nimport std.meta.text\n")
        pkg = self.app(TOML.replace("data/*.csv", "data/*/*.dat"), generator=gen_src)
        self.assertEqual(self.run_ok(pkg), "x" * count + "\n")  # one "x" per input seen

    def test_an_input_pattern_that_matches_nothing(self) -> None:
        pkg = self.app(TOML.replace("data/*.csv", "data/*.tsv"))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: `data/*.tsv` matches no file", err)
        self.assertIn("= help: check the path (relative to charmi.toml)", err)

    def test_an_input_outside_the_package(self) -> None:
        pkg = self.app(TOML.replace("data/*.csv", "../x.csv"))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: `../x.csv` in `[[build.generate]] inputs` is outside the package", err)

    def test_the_module_is_missing(self) -> None:
        pkg = self.app(TOML.replace("tools.tables", "tools.nothing"))
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: generator `tables` failed: cannot find module `tools.nothing`", err)
        self.assertIn("--> target/gen/tables/", err)

    def test_an_unknown_key(self) -> None:
        pkg = self.app(TOML + "input = []\n")
        err = self.check_fails(pkg)
        self.assertIn("error[K0001]: `build.generate.input` in `charmi.toml` is not a key of a generator", err)
        self.assertIn("= help: did you mean `inputs`?  A generator takes `name`, `module`, `inputs` and `limit_steps`", err)

    def test_a_missing_key_and_a_bad_name(self) -> None:
        pkg = self.app(TOML.replace('module = "tools.tables"\n', ""))
        self.assertIn("`build.generate` in `charmi.toml` needs `name` and `module`", self.check_fails(pkg))
        pkg = self.app(TOML.replace('"tables"', '"a/b"'))
        err = self.check_fails(pkg)
        self.assertIn("`build.generate.name` in `charmi.toml` is not accepted", err)
        self.assertIn("a generator's name is its directory below `target/gen/`", err)
        pkg_mod = self.app(TOML.replace('"tools.tables"', '"tools..tables"'))
        self.assertIn("error[K0001]: `build.generate.module`", self.check_fails(pkg_mod))
        pkg_dup = self.app(TOML + '\n[[build.generate]]\nname = "tables"\nmodule = "tools.tables"\ninputs = ["data/*.csv"]\n')
        err_dup = self.check_fails(pkg_dup)
        self.assertIn("error[K0001]: `build.generate`", err_dup)
        self.assertIn("repeats generator `tables`", err_dup)


class ReviewRegressionTests(GenerateTest):
    def test_adding_or_removing_a_matching_input_reruns_generator(self) -> None:
        gen_src = (
            "import std.build.gen\n"
            "import std.meta.text\n"
            "pub fn generate(comptime input: gen.GenInput) void {\n"
            "    comptime {\n"
            '        let n = input.files.len\n'
            '        gen.write("tables.charmi", text.fmt("pub const COUNT: usize = {}\\n", n))\n'
            "    }\n"
            "}\n"
        )
        main_src = (
            "import std.io\n"
            "import std.str.fmt\n"
            "import tables\n"
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            '    fmt("{}\\n", tables.COUNT).write_to(dyn io.Writer(&mut out))?\n'
            "    env.finish()\n"
            "    Ok()\n"
            "}\n"
        )
        pkg = self.app(generator=gen_src)
        self.write("app/src/main.charmi", main_src)
        self.assertEqual(self.run_ok(pkg), "1\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

        # Adding a file matched by `data/*.csv` must invalidate the replayed build and rerun.
        extra = os.path.join(self.work, "app/data/extra.csv")
        self.write("app/data/extra.csv", "beta,2\n")
        self.assertEqual(self.run_ok(pkg), "2\n")
        self.assertEqual(self.counters().get("gen_runs"), 1)

        # A second run with no changes hits both build and gen caches.
        self.assertEqual(self.run_ok(pkg), "2\n")
        self.assertIsNone(self.counters().get("gen_runs"))

        # Removing the added file must also invalidate the build and return to the original output
        # (hitting the Run 1 `gen` cache entry rather than the stale Run 2 `build` entry).
        os.remove(extra)
        self.assertEqual(self.run_ok(pkg), "1\n")
        c = self.counters()
        self.assertEqual(c.get("build_misses"), 1)
        self.assertEqual(c.get("gen_hits"), 1)

    def test_ergonomics_helpers_header_line_and_part(self) -> None:
        gen_src = (
            "import std.build.gen\n"
            "import std.meta.text\n"
            "pub fn generate(comptime input: gen.GenInput) void {\n"
            "    comptime {\n"
            '        let raw = input.read("data/names.csv")\n'
            "        var out = gen.HEADER\n"
            "        for i in 0..gen.line_count(raw) {\n"
            "            let row = gen.line(raw, i)\n"
            "            if row.len == 0 { continue }\n"
            '            let k = gen.part(row, 44, 0)\n'
            '            let v = gen.part(row, 44, 1)\n'
            '            let kl = text.concat(text.fmt("pub const K_{}: ", i), text.fmt("[]u8 = \\"{}\\"\\n", k))\n'
            '            let vl = text.concat(text.fmt("pub const V_{}: ", i), text.fmt("[]u8 = \\"{}\\"\\n", v))\n'
            '            out = text.concat(out, text.concat(kl, vl))\n'
            "        }\n"
            '        gen.write("tables.charmi", out)\n'
            "    }\n"
            "}\n"
        )
        main_src = (
            "import tables\n"
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            "    out.print(tables.K_0)?\n"
            '    out.print(":")?\n'
            "    out.print(tables.V_1)?\n"
            '    out.print("\\n")?\n'
            "    env.finish()\n"
            "    Ok()\n"
            "}\n"
        )
        pkg = self.app(generator=gen_src)
        self.write("app/data/names.csv", "alpha,10\nbeta,20\n\n")
        self.write("app/src/main.charmi", main_src)
        self.assertEqual(self.run_ok(pkg), "alpha:20\n")
        with open(os.path.join(pkg, "target", "gen", "tables", "tables.charmi"), encoding="utf-8") as f:
            self.assertTrue(f.read().startswith("// Generated at build time by a `[[build.generate]]`"))

    def test_failed_rerun_clears_stale_outputs_and_symlink_dir(self) -> None:
        pkg = self.app()
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        out_file = os.path.join(pkg, "target", "gen", "tables", "tables.charmi")
        self.assertTrue(os.path.exists(out_file))

        # Break the generator: stale generated outputs must be cleared.
        self.write(
            "app/src/tools/tables.charmi",
            GENERATOR.replace(LET, '        gen.fail("broken")\n' + LET),
        )
        err = self.check_fails(pkg)
        self.assertIn("broken", err)
        self.assertFalse(os.path.exists(out_file), "stale generated output remained after failure")

        # Restore working generator and replace target/gen/tables with a symlink to an outside directory.
        self.write("app/src/tools/tables.charmi", GENERATOR)
        outside = os.path.join(self.tmp, "outside-secret")
        os.makedirs(outside, exist_ok=True)
        gdir = os.path.join(pkg, "target", "gen", "tables")
        shutil.rmtree(gdir, ignore_errors=True)
        os.symlink(outside, gdir)
        self.assertEqual(self.run_ok(pkg), "alpha\n")
        self.assertFalse(os.path.exists(os.path.join(outside, "tables.charmi")), "wrote through symlink")

    def test_dependency_generator_and_c_sources_are_isolated_and_cached(self) -> None:
        self.write(
            "dep/charmi.toml",
            '[package]\nname = "dep"\nversion = "0.1.0"\n'
            '[build]\n'
            'c_sources = ["c/*.c"]\n'
            '[[build.generate]]\n'
            'name = "depgen"\n'
            'module = "gen.make"\n'
            'inputs = ["data/*.txt"]\n',
        )
        self.write("dep/c/helper.c", "int dep_c(void) { return 40; }\n")
        self.write("dep/data/val.txt", "2\n")
        self.write(
            "dep/src/gen/make.charmi",
            'import std.build.gen\n'
            'import std.meta.text\n'
            'pub fn generate(comptime input: gen.GenInput) void {\n'
            '    comptime {\n'
            '        let raw = input.read("data/val.txt")\n'
            '        let v = gen.line(raw, 0)\n'
            '        gen.write("dep_tbl.charmi", text.fmt("pub const V: i32 = {}\\n", v))\n'
            '    }\n'
            '}\n',
        )
        self.write(
            "dep/src/main.charmi",
            'import dep_tbl\n'
            'extern "c" {\n'
            '    fn dep_c() i32\n'
            '}\n'
            'pub fn val() i32 { dep_tbl.V +% unsafe { dep_c() } }\n',
        )
        toml = (
            '[package]\nname = "app"\nversion = "0.1.0"\n'
            '[dependencies]\ndep = { path = "../dep" }\n'
            '[[build.generate]]\n'
            'name = "tables"\n'
            'module = "tools.tables"\n'
            'inputs = ["data/*.csv"]\n'
        )
        main_src = (
            "import std.io\n"
            "import std.str.fmt\n"
            "import dep.main as dm\n"
            "import tables\n"
            "pub fn main(env: Env) !void {\n"
            "    errdefer env.finish()\n"
            "    var out = env.stdout()\n"
            '    fmt("{}:{}\\n", tables.NAMES, dm.val()).write_to(dyn io.Writer(&mut out))?\n'
            "    env.finish()\n"
            "    Ok()\n"
            "}\n"
        )
        pkg = self.app(toml=toml)
        self.write("app/src/main.charmi", main_src)
        self.assertEqual(self.run_ok(pkg), "alpha:42\n")
        self.assertEqual(self.counters().get("gen_runs"), 2)

        # Warm rebuild with no changes runs 0 generators and hits cache.
        self.assertEqual(self.run_ok(pkg), "alpha:42\n")
        self.assertIsNone(self.counters().get("gen_runs"))

        # Dependency generator attempting to declare an input outside dep fails with K0203.
        self.write("app/secret.txt", "nope")
        self.write(
            "dep/charmi.toml",
            '[package]\nname = "dep"\nversion = "0.1.0"\n'
            '[[build.generate]]\n'
            'name = "depgen"\n'
            'module = "gen.make"\n'
            'inputs = ["../app/secret.txt"]\n',
        )
        err = self.check_fails(pkg)
        self.assertIn("error[K0203]: `../app/secret.txt`", err)


class RelocatedCompilerTests(GenerateTest):
    """A charmc copied out of its build directory, below a tree that has an unrelated `std/` (a scratch directory,
    an old snapshot), still uses its own standard library: the generator runs and reads its input."""

    def relocated(self, *args: str, cwd: str) -> subprocess.CompletedProcess:
        stale = os.path.join(self.tmp, "stale")
        os.makedirs(os.path.join(stale, "std", "build"))
        for rel in ("env.charmi", "build/gen.charmi"):
            with open(os.path.join(stale, "std", rel), "w", encoding="utf-8") as f:
                f.write("// stale\n")
        exe = os.path.join(stale, "bin", "charmc")
        os.makedirs(os.path.dirname(exe))
        shutil.copy(_compiler.command()[0], exe)
        env = dict(os.environ, HOME=self.home, XDG_CACHE_HOME=os.path.join(self.home, ".cache"))
        env.pop("CHARMI_STDLIB", None)
        # Stands for the std embedded in a release charmc (a dev build embeds none).
        env["CHARMI_STD_PACK"] = os.path.join(self.tmp, "stdpack")
        embed_vendored.pack_std(env["CHARMI_STD_PACK"])
        return subprocess.run([exe, *args], cwd=cwd, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def test_a_copied_charmc_ignores_a_stale_std_above_it(self) -> None:
        pkg = self.app()
        r = self.relocated("run", cwd=pkg)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertEqual(r.stdout, "alpha\n")


if __name__ == "__main__":
    unittest.main()
