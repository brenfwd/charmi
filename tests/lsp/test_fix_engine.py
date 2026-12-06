"""`charmi fix --rule FILE` (docs/proposals/w23-sprint.md section 8; the typed fixed point
fix.typed `fix_point`, and fmt.fixpoint for `--verify=parse`): rewrites to a fixed point, the inner
one of overlapping matches rewritten by the next pass, rules that undo each other, a rewrite that
would drop a comment, per-site rollback of a rewrite that breaks the type check, `--diff` /
`--check`, the dirty-tree guard, and the budget: the work counted by `--stats` (files, prefilter
skips, parses, passes, analyses), never time."""

from __future__ import annotations

import os
import re
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

BAG = """\
const Bag = struct {
    n: u32,
    pub fn count(self: &Self) u32 { self.n }
    pub fn total(self: &Self) u32 { self.n }
    pub fn size(self: &Self) u32 { self.n }
    pub fn len(self: &Self) u32 { self.n }
}

pub fn first(b: &Bag) u32 { b.count() }

pub fn second(b: &Bag) u32 { b.size() }
"""


def rule(name: str, method: str, rewrite: str) -> str:
    return (
        f'    Rule {{ name: "{name}", on: .Method("{method}"), action: .Rewrite, '
        f'message: "{name}", rewrite: "{rewrite}" }},\n'
    )


def rules(*items: str) -> str:
    return "import std.syntax.Rule\n\npub const rules = [\n" + "".join(items) + "]\n"


def stats(stderr: str) -> dict[str, int]:
    m = re.search(r"^fix-stats:(.*)$", stderr, re.M)
    assert m, stderr
    return {k: int(v) for k, v in (kv.split("=") for kv in m.group(1).split())}


class FixEngineTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name

    def tearDown(self) -> None:
        self.dir.cleanup()

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.root, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w") as f:
            f.write(text)
        return path

    def read(self, path: str) -> str:
        with open(path) as f:
            return f.read()

    def fix(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run(
            [compiler.charmc_binary(), "fix", *args],
            cwd=self.root,
            capture_output=True,
            text=True,
            timeout=300,
        )

    def test_rewrites_reach_a_fixed_point(self):
        # count -> size, then (next pass) size -> len; typed, and each file alone.
        r_path = self.write("r.charmi", rules(rule("count-size", "count", "$recv.size()"), rule("size-len", "size", "$recv.len()")))
        for verify in ("--verify=check", "--verify=parse"):
            with self.subTest(verify=verify):
                src = self.write("bag.charmi", BAG)
                r = self.fix("--rule", r_path, "--stats", verify, src)
                self.assertEqual(r.returncode, 0, r.stderr)
                text = self.read(src)
                self.assertIn("pub fn first(b: &Bag) u32 { b.len() }", text)
                self.assertIn("pub fn second(b: &Bag) u32 { b.len() }", text)
                self.assertIn("charmi fix: 3 rewrites in 1 of 1 files (count-size 1, size-len 2)", r.stderr)
                self.assertEqual(stats(r.stderr)["passes"], 2)
                again = self.fix("--rule", r_path, "--check", src)
                self.assertEqual(again.returncode, 0, again.stderr)
                self.assertEqual(again.stdout, "")

    def test_overlapping_matches_converge(self):
        # A pass rewrites the outer `id(..)`; the next pass the inner one.
        r_path = self.write(
            "r.charmi",
            'import std.syntax.Rule\n\npub const rules = [\n'
            '    Rule { name: "no-id", on: .Call("id"), action: .Rewrite, message: "no-id", rewrite: "$1" },\n]\n',
        )
        src = self.write("ids.charmi", "pub fn id(x: u32) u32 { x }\n\npub fn f() u32 { id(id(3)) }\n")
        r = self.fix("--rule", r_path, "--stats", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pub fn f() u32 { 3 }", self.read(src))
        self.assertIn("charmi fix: 2 rewrites in 1 of 1 files (no-id 2)", r.stderr)
        self.assertEqual(stats(r.stderr)["passes"], 2)

    def test_a_field_to_method_rewrite_applies_once(self):
        # `$r.body => $r.body()`: the output's callee `r.body` is a method, not the field the pattern names, so the
        # rule does not match its own output again (it once gave `r.body()()()...`).
        src = self.write("req.charmi", "pub fn f(r: &Req) []u8 { r.body }\n")
        r = self.fix("-e", "$r.body => $r.body()", "--verify=parse", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("pub fn f(r: &Req) []u8 { r.body() }\n", self.read(src))
        again = self.fix("-e", "$r.body => $r.body()", "--verify=parse", src)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertIn("{ r.body() }\n", self.read(src))

    def test_rules_that_undo_each_other_are_named(self):
        r_path = self.write("r.charmi", rules(rule("to-len", "size", "$recv.len()"), rule("to-size", "len", "$recv.size()")))
        for verify in ("--verify=check", "--verify=parse"):
            with self.subTest(verify=verify):
                src = self.write("bag.charmi", BAG)
                r = self.fix("--rule", r_path, "--stats", verify, src)
                self.assertIn("rules undo each other", r.stderr)
                self.assertIn("`to-size`", r.stderr)
                s = stats(r.stderr)
                self.assertEqual(s["cycles"], 1)
                self.assertLessEqual(s["passes"], 8)

    def test_a_rewrite_that_drops_a_comment_is_refused(self):
        r_path = self.write("r.charmi", rules(rule("drop-args", "size", "$recv.len()")))
        before = "pub fn f(b: &Bag) u32 {\n    b.size(\n        // SAFETY: kept\n    )\n}\n"
        src = self.write("bag.charmi", before)
        for verify in ("--verify=check", "--verify=parse"):
            with self.subTest(verify=verify):
                r = self.fix("--rule", r_path, verify, src)
                self.assertIn("would drop a comment", r.stderr)
                self.assertEqual(self.read(src), before)

    def test_a_site_that_breaks_the_check_is_rolled_back_alone(self):
        r_path = self.write("r.charmi", rules(rule("good", "count", "$recv.total()"), rule("bad", "size", "$recv.nope()")))
        src = self.write("bag.charmi", BAG)
        r = self.fix("--rule", r_path, "--stats", src)
        self.assertEqual(r.returncode, 0, r.stderr)
        text = self.read(src)
        self.assertIn("{ b.total() }", text)
        self.assertIn("{ b.size() }", text)
        self.assertRegex(r.stderr, r"bag\.charmi:11:\d+: skipped `bad`: .*type-check; rolled back")
        self.assertIn("skipped 1 site", r.stderr)
        self.assertEqual(stats(r.stderr)["rolled_back"], 1)

    def test_diff_and_check_write_nothing(self):
        r_path = self.write("r.charmi", rules(rule("size-len", "size", "$recv.len()")))
        src = self.write("bag.charmi", BAG)
        d = self.fix("--rule", r_path, "--diff", src)
        self.assertEqual(d.returncode, 0, d.stderr)
        self.assertIn("+pub fn second(b: &Bag) u32 { b.len() }", d.stdout)
        c = self.fix("--rule", r_path, "--check", src)
        self.assertEqual(c.returncode, 1, c.stderr)
        self.assertIn("1 rewrite pending", c.stderr)
        self.assertEqual(self.read(src), BAG)

    def test_a_dirty_git_tree_is_refused(self):
        r_path = self.write("r.charmi", rules(rule("size-len", "size", "$recv.len()")))
        src = self.write("bag.charmi", BAG)
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(git + ["add", "."], cwd=self.root, check=True)
        subprocess.run(git + ["commit", "-qm", "x"], cwd=self.root, check=True)
        self.write("bag.charmi", BAG + "\n")
        r = self.fix("--rule", r_path, src)
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("uncommitted changes", r.stderr)
        self.assertIn("--allow-dirty", r.stderr)
        ok = self.fix("--rule", r_path, "--allow-dirty", src)
        self.assertEqual(ok.returncode, 0, ok.stderr)
        self.assertIn("b.len()", self.read(src))

    def budget_files(self) -> str:
        # 100 files, 3 with the rule's word.
        for i in range(100):
            body = BAG if i % 40 == 0 else f"pub fn f{i}() u32 {{ {i} }}\n"
            self.write(f"src/f{i:03}.charmi", body)
        return self.write("r.charmi", rules(rule("size-len", "size", "$recv.len()")))

    def test_budget_counts_the_work(self):
        # Typed: the 97 files without the word are neither analyzed nor parsed (the prefilter).
        # The first of the 3 is a program; the other two share one probe analysis: a pass that matches (2
        # analyses), verifies (2) and one that finds nothing (2), 3 parses each pass.
        r_path = self.budget_files()
        r = self.fix("--rule", r_path, "--stats", "--diff", "src")
        self.assertEqual(r.returncode, 0, r.stderr)
        s = stats(r.stderr)
        self.assertEqual(s["files"], 100)
        self.assertEqual(s["prefiltered"], 97)
        self.assertEqual(s["parses"], 6)
        self.assertEqual(s["passes"], 1)
        self.assertEqual(s["analyses"], 6)
        self.assertEqual(s["rewrites"], 3)
        self.assertEqual(s["parallel"], 0)
        self.assertEqual(r.stdout.count("+pub fn second(b: &Bag) u32 { b.len() }"), 3)

    def test_budget_parse_only(self):
        # `--verify=parse`: each of the 3 files takes one match pass that rewrites, one verifying
        # parse and one match pass that finds nothing; no analysis.
        r_path = self.budget_files()
        r = self.fix("--rule", r_path, "--stats", "--diff", "--verify=parse", "src")
        self.assertEqual(r.returncode, 0, r.stderr)
        s = stats(r.stderr)
        self.assertEqual(s["files"], 100)
        self.assertEqual(s["prefiltered"], 97)
        self.assertEqual(s["parses"], 9)
        self.assertEqual(s["passes"], 3)
        self.assertEqual(s["analyses"], 0)
        self.assertEqual(s["rewrites"], 3)
        # The 3 files that passed the prefilter are fixed on worker threads (native charmc).
        self.assertEqual(s["parallel"], 3 if (os.cpu_count() or 1) > 1 else 0)
        self.assertEqual(r.stdout.count("+pub fn second(b: &Bag) u32 { b.len() }"), 3)


if __name__ == "__main__":
    unittest.main()
