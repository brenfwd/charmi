"""The differential harness and the port bookkeeping (phase 8b items 2, 3, 5
and 9; decisions D-484..D-486): normalization, eligibility, the parity
ratchet and stale divergences, the fork server's ``phases_path``, reached
stages on an AST-cache hit, batches and their per-file rerun, the memory
cap, port_map.txt / PORTED.md fixtures, and I002 being charmc's alone."""

from __future__ import annotations

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from contextlib import redirect_stdout

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, os.path.join(ROOT, "tests", "charmc"))

import check_port  # noqa: E402
import forkserver  # noqa: E402
import harness  # noqa: E402
import port_map  # noqa: E402
from charmi0 import diagnostics  # noqa: E402


def charmi0(argv: list[str], cwd: str, env: dict[str, str]) -> subprocess.CompletedProcess:
    e = dict(os.environ)
    e["PYTHONPATH"] = ROOT
    e.update(env)
    return subprocess.run([sys.executable, "-m", "charmi0"] + argv, cwd=cwd, env=e, capture_output=True, timeout=300,
                          stdin=subprocess.DEVNULL)


class Normalize(unittest.TestCase):
    def test_tmp_paths(self):
        t = "/tmp/x"
        self.assertEqual(harness.normalize("see /tmp/x/charmi0-run-ab_9/main.o", t), "see <tmp>/main.o")
        self.assertEqual(harness.normalize("see /tmp/x/charmi0-k2x/main.o", t), "see <tmp>/main.o")
        self.assertEqual(harness.normalize("see /tmp/x/charmc-run-Q1/main.o", t), "see <tmp>/main.o")
        # another prefix stays; a compiler's directory under another TMPDIR is temporary too (a
        # cached reference from an earlier ci.sh run, D-1372)
        self.assertEqual(harness.normalize("/tmp/y/charmi0-run-a/m.o /tmp/x/other-a/m.o", t),
                         "<tmp>/m.o /tmp/x/other-a/m.o")
        self.assertEqual(harness.normalize("see /tmp/charmi0-run-ab/main.o", t), "see <tmp>/main.o")
        self.assertEqual(harness.normalize("tests/run/charmc-x/a.charmi", t), "tests/run/charmc-x/a.charmi")

    def test_usage_names_but_not_paths(self):
        from charmi0 import __main__ as cli
        def charmc_usage(text):
            for old, new in (("python -m charmi0 ", "charmc "), ("`charmi0 ", "`charmc ")):
                text = text.replace(old, new)
            return text
        a = harness.normalize("error: x\n\n" + cli.USAGE)
        b = harness.normalize("error: x\n\n" + charmc_usage(cli.USAGE))
        self.assertEqual(a, b)
        self.assertIn("usage: <compiler> <command>", a)
        self.assertIn("$XDG_CACHE_HOME/charmi0", a)  # a path keeps its name
        # outside the usage text and the driver's errors nothing is renamed
        self.assertEqual(harness.normalize("module charmi0 or charmc\n"), "module charmi0 or charmc\n")

    def test_driver_errors(self):
        text = ("error[D003]: the program nests too deeply for charmi0 (stage `parse`)\n"
                " = note: charmi0 handles ... bug in charmi0 (innermost frames):\n  File a\n  File b\n\nnext\n")
        got = harness.normalize(text)
        self.assertIn("too deeply for <compiler> (stage", got)
        self.assertNotIn("File a", got)
        self.assertTrue(got.endswith("(innermost frames):\n\nnext\n"), got)
        self.assertIn(" = help: this is a bug in <compiler>;",
                      harness.normalize(" = help: this is a bug in charmc; please report it\n"))


class Eligibility(unittest.TestCase):
    def test_reached_stages_must_be_ported(self):
        stages = harness.read_stages()
        self.assertEqual(stages["cli"], "8b")
        self.assertEqual(stages["lex"], "8d")
        self.assertEqual(stages["project.file"], "8b")
        ported = harness.ported_stages(stages, {"8b"})
        self.assertTrue(harness.eligible(["cli", "project.file"], ported))
        self.assertFalse(harness.eligible(["cli", "project.file", "parse_user"], ported))
        self.assertFalse(harness.eligible(["cli", "project"], ported))
        ported = harness.ported_stages(stages, {"8b", "8d", "8e"})
        self.assertTrue(harness.eligible(["cli", "lex", "parse_std"], ported))

    def test_done_slices_from_ported_md(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "PORTED.md")
            with open(p, "w") as f:
                f.write("| module | slice | c | b | files |\n|---|---|---|---|---|\n| lexer | 8d | x | y | z |\n")
            self.assertEqual(harness.done_slices(p), {"8d"})
        self.assertIn("8b", harness.done_slices())

    def test_mode_needs_its_stages(self):
        h = harness.Harness.__new__(harness.Harness)
        h.ported = harness.ported_stages(harness.read_stages(), {"8b"})
        self.assertTrue(h.mode_possible("cli"))
        self.assertFalse(h.mode_possible("tokens"))
        h.ported = harness.ported_stages(harness.read_stages(), {"8b", "8d"})
        self.assertTrue(h.mode_possible("tokens"))
        self.assertFalse(h.mode_possible("ast"))


class FakeHarness(harness.Harness):
    """A harness whose two compilers are canned outcomes."""

    def __init__(self, refs: dict[str, harness.Outcome], gots: dict[str, harness.Outcome],
                 divergences: dict[str, str], parity: list[str]):
        self.compiler = ["fake"]
        self.ported = {"cli", "project.file"}
        self.refs = refs
        self.gots = gots
        self.divergences = divergences
        self.parity = parity
        self.parity_set = set(parity)
        self.ref = harness.Reference.__new__(harness.Reference)
        self.ref.runs = 0
        self.ref.hits = 0

    def reference(self, c, mode):
        return self.refs[c.name]

    def tested(self, c, mode):
        return self.gots[c.name]


def outcome(status: int, out: str = "", err: str = "", reached: list[str] | None = None) -> harness.Outcome:
    o = harness.Outcome(status, out, err)
    o.reached = ["cli"] if reached is None else reached
    return o


class Ratchet(unittest.TestCase):
    def case(self, name: str) -> harness.Case:
        return harness.Case(name, "cli", "/x/" + name, "")

    def test_verdicts(self):
        refs = {"a": outcome(2, "", "error: x\n"), "b": outcome(1, "", "e\n"), "c": outcome(0),
                "d": outcome(0, reached=["cli", "lex"]), "e": outcome(0), "f": outcome(1, "", "error[I001]: x\n")}
        gots = {"a": outcome(2, "", "error: x\n"), "b": outcome(1, "", "other\n"), "c": outcome(0),
                "d": outcome(0), "e": outcome(2, "", "error[I002]: not ported yet: lexer.lex\n"),
                "f": outcome(1, "", "error[I001]: x\n")}
        h = FakeHarness(refs, gots, {"cli c": "known (D-485)"}, [])
        v = {n: h.judge(self.case(n), "cli") for n in refs}
        self.assertEqual(v["a"].status, "PASS")
        self.assertEqual(v["b"].status, "FAIL")
        self.assertEqual(v["c"].status, "STALE")  # a divergence that matches
        self.assertEqual(v["d"].status, "INELIGIBLE")
        self.assertEqual(v["e"].status, "INELIGIBLE")  # charmc's I002
        self.assertEqual(v["f"].status, "FAIL")  # charmi0's I001 is never a pass
        self.assertIn("I001", v["f"].detail)
        refs["b"] = outcome(1, "", "e\n")
        h.divergences = {"cli b": "differs (D-485)"}
        self.assertEqual(h.judge(self.case("b"), "cli").status, "DIVERGENT")

    def test_report_ratchet(self):
        h = FakeHarness({}, {}, {}, ["cli a", "cli b", "cli gone"])
        vs = [harness.Verdict("cli", "a", "PASS"), harness.Verdict("cli", "b", "INELIGIBLE", "reaches lex"),
              harness.Verdict("cli", "n", "PASS")]
        buf = io.StringIO()
        with redirect_stdout(buf):
            st = harness.report(h, vs, ["cli"], [], False, False)
        out = buf.getvalue()
        self.assertEqual(st, 1)
        self.assertIn("FAIL cli b: listed in parity.txt but ineligible", out)
        self.assertIn("FAIL cli gone: listed in parity.txt but not run", out)
        self.assertIn("new pass: cli n", out)
        h.parity = ["cli a"]
        buf = io.StringIO()
        with redirect_stdout(buf):
            st = harness.report(h, [harness.Verdict("cli", "a", "PASS")], ["cli"], [], False, False)
        self.assertEqual(st, 0)


class Batches(unittest.TestCase):
    def test_split(self):
        out = "== a.charmi\nA1\nA2\n== b.charmi\n== c.charmi\nC\n"
        got = harness.split_batch(out, ["a.charmi", "b.charmi", "c.charmi"])
        assert got is not None
        self.assertEqual([o.stdout for o in got], ["A1\nA2\n", "", "C\n"])
        self.assertIsNone(harness.split_batch(out, ["a.charmi", "c.charmi", "b.charmi"]))  # out of order
        self.assertIsNone(harness.split_batch("junk\n" + out, ["a.charmi", "b.charmi", "c.charmi"]))

    def test_failed_batch_reruns_per_file(self):
        """A batch with error output is run again one file at a time."""
        with tempfile.TemporaryDirectory() as d:
            log = os.path.join(d, "log")
            fake = os.path.join(d, "fake.py")
            with open(fake, "w") as f:
                f.write("import sys\nopen(%r, 'a').write(' '.join(sys.argv[1:]) + '\\n')\n"
                        "files = sys.argv[3:]\n"
                        "if len(files) > 1:\n    sys.stderr.write('boom\\n'); sys.exit(1)\n"
                        "print('tokens of ' + files[0])\n" % log)
            cases = [harness.Case(f"std/{n}.charmi", "std", os.path.join(ROOT, "std", n + ".charmi"), ROOT)
                     for n in ("io", "mem")]
            refs = {c.name: outcome(0, "tokens of " + os.path.relpath(c.path, ROOT) + "\n") for c in cases}
            h = FakeHarness(refs, {}, {}, [])
            h.compiler = [sys.executable, fake]
            h.tested = lambda c, mode: harness.run_under_test(h.compiler, c.argv(mode), c.cwd, 60)
            vs = h.judge_batch(cases, "tokens")
            self.assertEqual([v.status for v in vs], ["PASS", "PASS"])
            with open(log) as f:
                runs = f.read().strip().split("\n")
            self.assertEqual(len(runs), 3)  # the batch, then each file


class MemoryCap(unittest.TestCase):
    def test_procs_times_cap_fit(self):
        self.assertEqual(harness.clamp_procs(100, harness.CHARMC_AS_LIMIT), 4)
        self.assertEqual(harness.clamp_procs(0, harness.CHARMC_AS_LIMIT), 1)
        self.assertLessEqual(harness.charmc_procs() * harness.CHARMC_AS_LIMIT, harness.CHARMC_TOTAL)
        old = os.environ.get("CHARMI_CHARMC_PROCS")
        os.environ["CHARMI_CHARMC_PROCS"] = "64"
        try:
            self.assertEqual(harness.charmc_procs(), 4)
        finally:
            if old is None:
                del os.environ["CHARMI_CHARMC_PROCS"]
            else:
                os.environ["CHARMI_CHARMC_PROCS"] = old

    def test_cap_kill_is_a_failure_not_a_hang(self):
        # More than the RLIMIT_AS cap (charmc's limit plus the pipeline stack
        # reservation): refused at once, nothing is touched.
        big = harness.CHARMC_AS_LIMIT + harness.PIPELINE_STACK_RESERVE + 1024 ** 3
        o = harness.run_under_test([sys.executable, "-c", f"x = bytearray({big})"], [], ROOT, 60)
        self.assertEqual(o.failure, "memory cap")
        h = FakeHarness({"x": outcome(0)}, {"x": o}, {}, [])
        v = h.judge(harness.Case("x", "cli", "/x", ""), "cli")
        self.assertEqual((v.status, v.detail), ("FAIL", "memory cap"))
        t = harness.run_under_test([sys.executable, "-c", "import time; time.sleep(30)"], [], ROOT, 1)
        self.assertEqual(t.failure, "timeout")


class Phases(unittest.TestCase):
    def test_forkserver_phases_path(self):
        if not forkserver.available():
            self.skipTest("no fork")
        server = forkserver.CompileServer()
        try:
            with tempfile.TemporaryDirectory() as d:
                p = os.path.join(d, "phases.jsonl")
                r = server.run(["check", "missing.charmi"], d, 120, d, phases_path=p)
                self.assertEqual(r.returncode, 1)
                with open(p) as f:
                    line = json.loads(f.readline())
                self.assertEqual(line["argv"], ["check", "missing.charmi"])
                self.assertEqual(line["reached"], ["cli", "project.file"])
                self.assertEqual(line["codes"], [["D001", "cli"]])
                q = os.path.join(d, "q.jsonl")
                server.run(["--help"], d, 120, d, phases_path=q)
                with open(q) as f:
                    self.assertEqual(json.loads(f.readline())["reached"], ["cli"])
        finally:
            server.close()

    def test_std_parse_reached_on_a_cache_hit(self):
        """parse_std is begun before the AST cache is read, so a hit still
        records it (the eligibility of a case cannot depend on the cache)."""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "m.charmi")
            with open(src, "w") as f:
                f.write("import std.mem\npub fn main() i32 { 0 }\n")
            # The `ast` namespace only: a whole-compile hit of the `build` /
            # `check` namespaces reaches no stage (the harness compiles
            # with CHARMI0_NO_CACHE=1).
            env = {"XDG_CACHE_HOME": os.path.join(d, "cache"), "CHARMI0_PHASES_REACHED": os.path.join(d, "r.jsonl"),
                   "CHARMI0_CACHE_ONLY": "ast"}
            for _ in range(2):
                p = charmi0(["check", "m.charmi"], d, env)
                self.assertEqual(p.returncode, 0, p.stderr)
            with open(env["CHARMI0_PHASES_REACHED"]) as f:
                lines = [json.loads(x) for x in f]
            self.assertEqual(len(lines), 2)
            for line in lines:
                self.assertIn("parse_std", line["reached"])
                self.assertIn("sema", line["reached"])
            stats = os.listdir(os.path.join(d, "cache"))
            self.assertNotEqual(stats, [])

    def test_codes_carry_their_stage(self):
        with tempfile.TemporaryDirectory() as d:
            with open(os.path.join(d, "m.charmi"), "w") as f:
                f.write("pub fn main() i32 { x }\n")
            env = {"CHARMI0_NO_CACHE": "1", "CHARMI0_PHASES_REACHED": os.path.join(d, "r.jsonl")}
            p = charmi0(["check", "m.charmi"], d, env)
            self.assertEqual(p.returncode, 1)
            with open(env["CHARMI0_PHASES_REACHED"]) as f:
                line = json.loads(f.readline())
            self.assertEqual(line["codes"], [["N001", "sema"]])
            self.assertEqual(line["reached"][:3], ["cli", "project.file", "parse_user"])


class PortBookkeeping(unittest.TestCase):
    def test_duplicate_def_is_one_row(self):
        with tempfile.TemporaryDirectory() as d:
            p = os.path.join(d, "mod.py")
            with open(p, "w") as f:
                f.write("def a():\n    pass\n\n\nclass K:\n    def m(self):\n        pass\n\n\ndef a():\n"
                        "    return 1\n")
            defs = port_map.defs_of("mod", p)
            quals = [x.qual for x in defs]
            self.assertEqual(quals, ["mod.K", "mod.K.m", "mod.a"])
            a = defs[2]
            self.assertEqual(a.line, 10)
            self.assertIn("redefined", a.note)
            self.assertEqual(defs[0].lines, 1)  # the class row without its methods

    def test_real_map_has_parser_closer_of_once(self):
        rows = port_map.read_map()
        self.assertIn("parser.closer_of", rows)
        self.assertIn("redefined", rows["parser.closer_of"][3])
        self.assertNotIn("parser.main", rows)
        self.assertNotIn("lexer.main", rows)
        self.assertFalse(any(q.startswith("lsp.") for q in rows))
        # charmi0/fmt is ported by the tooling lane: its rows are slice `tool` (D-1417).
        self.assertTrue(all(r[0] == "tool" for q, r in rows.items() if q == "fmt" or q.startswith("fmt.")))
        self.assertIn("fmt.printer.Fmt.module", rows)

    def test_check_fixtures(self):
        rows = {"m.f": ["8b", "3", "-", ""], "m.g": ["8d", "3", "-", ""], "m.h": ["8b", "1", "-", ""],
                "m.old": ["8d", "1", "-", ""], "m.bad": ["9z", "1", "-", ""]}
        defs = ["m.f", "m.g", "m.h", "m.bad", "m.new"]
        ports = {"m.f": ["x:1"], "m.g": ["x:2"], "m.unknown": ["x:3"]}
        stubs = {"m.h": ["x:4"], "m.g": ["x:5"]}
        ported = [["lexer", "8b", "abc", "0000", "charmc/src/nope.charmi"]]
        problems = check_port.check(rows, defs, {"8b"}, ports, stubs, ported, blob_of=lambda p: "1111")
        text = "\n".join(problems)
        self.assertIn("no row for m.new", text)
        self.assertIn("m.old is not a def", text)
        self.assertIn("unknown slice 9z", text)
        self.assertIn("m.h (8b, done) has no `// port: m.h`", text)
        self.assertIn("`// port: m.g` but its slice 8d is not done", text)
        self.assertIn("`// port: m.unknown` names no row", text)
        self.assertIn('not_ported("m.h") names a row of the done slice 8b', text)
        self.assertNotIn('not_ported("m.g")', text)
        self.assertIn("charmi0/lexer.py changed since it was ported", text)
        self.assertIn("nope.charmi does not exist", text)

    def test_repository_is_consistent(self):
        buf = io.StringIO()
        with redirect_stdout(buf):
            st = check_port.main([])
        self.assertEqual(st, 0, buf.getvalue())


class Codes(unittest.TestCase):
    def test_i002_is_charmc_only(self):
        """charmi0 never reports I002 (8d's ERROR_CODES diff exempts it):
        charmc's "not ported yet" disappears once the port is done (8y)."""
        self.assertNotIn("I002", diagnostics.ERROR_CODES)
        with open(os.path.join(ROOT, "charmc", "src", "driver.charmi")) as f:
            self.assertIn('ds.error("I002"', f.read())
        with open(os.path.join(ROOT, "docs", "internals.md")) as f:
            self.assertTrue("| I002 (charmc only) |" in f.read(), "docs/internals.md lists I002")


if __name__ == "__main__":
    unittest.main()
