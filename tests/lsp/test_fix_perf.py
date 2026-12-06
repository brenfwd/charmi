"""`charmi fix` on a package, counted rather than timed (`--stats`): the built-in rules' fixes are applied
file by file without types (`charmi fmt --fix`'s), file arguments and `--rule builtin:NAME` reach their files,
the program is analyzed once (not once per file) to find the files with compiler diagnostics, and only those
go through the compiler fixes; `--rule builtin:option-chain` rewrites T0909 from that one analysis."""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

# Clean modules beside the two with findings: they must cost no analysis of their own.
CLEAN = 12

MAIN = (
    "".join(f"import c{i}\n" for i in range(CLEAN))
    + "import hits\n\npub fn main() void {\n    let _ = hits.bump(1)\n    let _ = hits.age(None)\n"
    + "".join(f"    let _ = c{i}.f{i}()\n" for i in range(CLEAN))
    + "}\n"
)

HITS = """\
const User = struct { age: u32 }

pub fn bump(n: u32) u32 {
    var x = n
    x = x +% 1
    x
}

pub fn age(u: ?User) ?u32 { Some(u?.age) }
"""


# Modules no other imports (generators, tools): analyzed together from one probe, the second analysis
# however many there are.
ORPHANS = 4

ORPHAN = """\
const Point = struct { x: u32 }

pub fn x_of(p: ?Point) ?u32 { Some(p?.x) }
"""


def stats(stderr: str) -> dict[str, int]:
    m = re.search(r"^fix-stats:(.*)$", stderr, re.M)
    assert m, stderr
    return {k: int(v) for k, v in (kv.split("=") for kv in m.group(1).split())}


class FixPerfTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        self.write("charmi.toml", '[package]\nname = "app"\nversion = "0.1.0"\n')
        self.write("src/main.charmi", MAIN)
        self.hits = self.write("src/hits.charmi", HITS)
        self.write("src/orphan.charmi", ORPHAN)
        for i in range(1, ORPHANS):
            self.write(f"src/gen/orphan{i}.charmi", ORPHAN.replace("x_of", f"x{i}_of"))
        for i in range(CLEAN):
            self.write(f"src/c{i}.charmi", f"pub fn f{i}() u32 {{ {i} }}\n")

    def tearDown(self) -> None:
        self.dir.cleanup()

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def read(self) -> str:
        with open(self.hits) as f:
            return f.read()

    def fix(self, *args: str) -> subprocess.CompletedProcess:
        r = subprocess.run(
            [compiler.charmc_binary(), "fix", "--stats", "--progress", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=600,
        )
        self.assertEqual(r.returncode, 0, r.stderr)
        return r

    def test_builtin_rule_on_a_file_argument(self):
        r = self.fix("--allow-dirty", "--rule", "builtin:compound-assign", "src/hits.charmi")
        s = stats(r.stderr)
        self.assertEqual((s["files"], s["rewrites"], s["analyses"]), (1, 1, 0), r.stderr)
        self.assertIn("x +%= 1", self.read())

    def test_option_chain_rule_takes_one_analysis(self):
        r = self.fix("--allow-dirty", "--rule", "builtin:option-chain", "src/hits.charmi")
        s = stats(r.stderr)
        self.assertEqual((s["rewrites"], s["analyses"]), (1, 1), r.stderr)
        self.assertIn("Some((u?).age)", self.read())
        self.assertIn("x = x +% 1", self.read())

    def test_package_run_analyzes_the_package_twice_and_fixes_only_diagnosed_files(self):
        for verify in ([], ["--verify=parse"]):
            with self.subTest(verify=verify):
                r = self.fix("--diff", *verify)
                s = stats(r.stderr)
                self.assertEqual(s["files"], CLEAN + 2 + ORPHANS, r.stderr)
                self.assertEqual(s["analyses"], 2, r.stderr)
                self.assertGreaterEqual(s["rewrites"], 1, r.stderr)
                self.assertIn("+    x +%= 1", r.stdout)
                self.assertIn("+pub fn age(u: ?User) ?u32 { Some((u?).age) }", r.stdout)
                # Progress as it goes, and the compiler fixes only for the two diagnosed files.
                diagnosed = 1 + ORPHANS
                self.assertIn(f"charmi fix: compiler fixes ({diagnosed}/{diagnosed}): ", r.stderr)
                self.assertEqual(r.stderr.count("charmi fix: compiler fixes ("), diagnosed, r.stderr)
                self.assertIn("would apply 1 fix to src/hits.charmi", r.stderr)
                self.assertIn("+pub fn x_of(p: ?Point) ?u32 { Some((p?).x) }", r.stdout)
                for i in range(1, ORPHANS):
                    self.assertIn(f"+pub fn x{i}_of(p: ?Point) ?u32 {{ Some((p?).x) }}", r.stdout)

    def test_warnings_without_a_fix_cost_no_compiler_fix_analysis(self):
        # Every module has a warning no fix applies to (cognitive complexity), and a built-in rewrite
        # (`x = x +% 1`) the analysis must see as rewritten: one analysis finds them all, and no file goes
        # through the compiler fixes.
        nested = "".join(f"{'    ' * (d + 1)}if n > {d} {{\n" for d in range(8))
        closing = "".join(f"{'    ' * (d + 1)}}}\n" for d in reversed(range(8)))
        deep = f"pub fn deep(n: u32) u32 {{\n    var x: u32 = 0\n{nested}{'    ' * 9}x = 1\n{closing}    x = x +% 1\n    x\n}}\n"
        for i in range(CLEAN):
            self.write(f"src/c{i}.charmi", f"pub fn f{i}() u32 {{ {i} }}\n\n{deep}")
        os.remove(self.hits)
        os.remove(os.path.join(self.root, "src/orphan.charmi"))
        shutil.rmtree(os.path.join(self.root, "src/gen"))
        self.write("src/main.charmi", "".join(f"import c{i}\n" for i in range(CLEAN))
                   + "\npub fn main() void {\n" + "".join(f"    let _ = c{i}.f{i}()\n" for i in range(CLEAN)) + "}\n")
        check = subprocess.run([compiler.charmc_binary(), "check"], cwd=self.root, capture_output=True,
                               text=True, timeout=600)
        self.assertEqual(check.stderr.count("cognitive complexity"), CLEAN, check.stderr)
        r = self.fix("--diff")
        s = stats(r.stderr)
        self.assertEqual((s["analyses"], s["fix_analyses"]), (1, 0), r.stderr)
        self.assertNotIn("charmi fix: compiler fixes (", r.stderr)
        self.assertGreaterEqual(s["rewrites"], CLEAN, r.stderr)

    def test_a_nested_module_main_does_not_reach_gets_its_compiler_fix(self):
        # The probe analysis reaches src/gen/leak.charmi; its L0001 fix needs it as the document, so it is
        # diagnosed and fixed, not missed.
        leak = self.write(
            "src/gen/leak.charmi",
            "const Tok = linear struct { id: u32, pub fn deinit(self: Self) void { let Tok { id: _ } = self } }\n"
            "pub fn use_tok() void {\n    let t = Tok { id: 1 }\n}\n",
        )
        r = self.fix("--allow-dirty")
        self.assertEqual(stats(r.stderr)["analyses"], 2, r.stderr)
        with open(leak) as f:
            self.assertIn("defer t.deinit()", f.read())


if __name__ == "__main__":
    unittest.main()
