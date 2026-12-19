"""The write verbs of `charmi code` as transactions (compiler/src/code/txn.charmi): a dirty tree is not refused, the
journal and `undo`, the compare-and-swap refusal (unit-tested in txn.charmi), byte-budget diffs, and the removed
commands' errors."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

# One linear value with one release method: exactly one machine-applicable fix per `use_tok`.
TOK = """\
const Tok = linear struct {
    id: u32,
    pub fn deinit(self: Self) void { let Tok { id: _ } = self }
}

"""
USE = "pub fn use_NAME() void {\n    let t = Tok { id: 1 }\n}\n\n"
FIXED = "pub fn use_NAME() void {\n    let t = Tok { id: 1 }\n    defer t.deinit()\n}\n\n"
MAIN = "pub fn main() void {}\n"


def source(n: int, fixed: bool = False) -> str:
    return TOK + "".join((FIXED if fixed else USE).replace("NAME", str(i)) for i in range(n)) + MAIN


def charmi(*args: str, cwd: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([compiler.charmi_binary(), *args], cwd=cwd, capture_output=True, text=True, timeout=300,
                          input=stdin)


class CodeWriteTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.root = self.dir.name
        self.path = os.path.join(self.root, "tok.charmi")
        self.put(source(1))

    def tearDown(self) -> None:
        self.dir.cleanup()

    def put(self, text: str) -> None:
        with open(self.path, "w") as f:
            f.write(text)

    def text(self) -> str:
        with open(self.path) as f:
            return f.read()

    def test_a_dirty_tree_is_not_refused_and_undo_restores_the_file(self) -> None:
        git = ["git", "-c", "user.name=t", "-c", "user.email=t@example.com"]
        subprocess.run(["git", "init", "-q"], cwd=self.root, check=True)
        subprocess.run(git + ["add", "."], cwd=self.root, check=True)
        subprocess.run(git + ["commit", "-qm", "x"], cwd=self.root, check=True)
        self.put(source(1) + "// uncommitted\n")
        before = self.text()
        r = charmi("code", "fix", "tok.charmi", cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("transaction 000001 (charmi code undo)", r.stderr)
        self.assertIn("defer t.deinit()", self.text())
        self.assertTrue(os.path.isfile(os.path.join(self.root, "target", "charmi-code", "txn", "000001", "manifest")))
        u = charmi("code", "undo", cwd=self.root)
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertIn("undid transaction 000001", u.stdout)
        self.assertEqual(self.text(), before)
        again = charmi("code", "undo", cwd=self.root)
        self.assertEqual(again.returncode, 2, again.stderr)
        self.assertIn("no transaction to undo", again.stderr)

    def test_undo_refuses_a_file_changed_since_the_transaction(self) -> None:
        r = charmi("code", "fix", "tok.charmi", cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.put(self.text() + "// edited after\n")
        u = charmi("code", "undo", "000001", cwd=self.root)
        self.assertEqual(u.returncode, 4, u.stderr)
        self.assertIn("not restored (changed since)", u.stderr)
        self.assertIn("// edited after", self.text())

    def test_a_dry_run_diff_is_capped_and_full_prints_everything(self) -> None:
        # 400 rewrites of one file (a rule, not a compiler fix: those stop past the error limit of one analysis).
        self.put("".join(f"pub fn f{i}(n: i32) i32 {{ n + 0 }}\n\n" for i in range(400)) + MAIN)
        rule = ["-e", "$a + 0 => $a"]
        short = charmi("code", "fix", "--dry-run", *rule, "tok.charmi", cwd=self.root)
        self.assertEqual(short.returncode, 0, short.stderr)
        self.assertLessEqual(len(short.stdout), 13000)
        self.assertIn("more bytes (--full)", short.stdout)
        full = charmi("code", "fix", "--dry-run", "--full", *rule, "tok.charmi", cwd=self.root)
        self.assertNotIn("more bytes", full.stdout)
        self.assertGreater(len(full.stdout), len(short.stdout))
        self.assertIn("n + 0", self.text())

    def test_check_exits_1_when_edits_are_pending_and_writes_nothing(self) -> None:
        r = charmi("code", "fix", "--check", "tok.charmi", cwd=self.root)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertEqual(self.text(), source(1))
        self.assertFalse(os.path.exists(os.path.join(self.root, "target")))

    def test_removed_commands_are_usage_errors_naming_the_replacement(self) -> None:
        for old in ("fix", "rename", "move"):
            r = charmi(old, "x", cwd=self.root)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn(f"`charmi {old}` was removed: use `charmi code {old}`", r.stderr)
        fmt = charmi("fmt", "--fix", "tok.charmi", cwd=self.root)
        self.assertEqual(fmt.returncode, 2, fmt.stderr)
        self.assertIn("`--fix` was removed: `charmi code fix`", fmt.stderr)
        for flag in ("--allow-dirty", "--diff"):
            r = charmi("code", "fix", flag, "tok.charmi", cwd=self.root)
            self.assertEqual(r.returncode, 2, r.stderr)
            self.assertIn(f"unknown option `{flag}`", r.stderr)
        m = charmi("code", "rename", "--map", "x.tsv", cwd=self.root)
        self.assertEqual(m.returncode, 2, m.stderr)
        self.assertIn("`--map` was removed: `charmi code apply -`", m.stderr)

    def test_rename_commits_one_transaction_and_undo_restores_it(self) -> None:
        with open(os.path.join(self.root, "util.charmi"), "w") as f:
            f.write("pub fn helper(n: i32) i32 { n }\n")
        with open(os.path.join(self.root, "main.charmi"), "w") as f:
            f.write("import util\n\npub fn main() void {\n    let x = util.helper(1)\n}\n")
        r = charmi("code", "rename", "util.helper", "double", cwd=self.root)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("errors ", r.stderr)
        self.assertIn("transaction 000001", r.stderr)
        self.assertIn("util.double(1)", open(os.path.join(self.root, "main.charmi")).read())
        u = charmi("code", "undo", cwd=self.root)
        self.assertEqual(u.returncode, 0, u.stderr)
        self.assertIn("util.helper(1)", open(os.path.join(self.root, "main.charmi")).read())
        self.assertIn("pub fn helper", open(os.path.join(self.root, "util.charmi")).read())

    def write_util_and_main(self) -> None:
        with open(os.path.join(self.root, "util.charmi"), "w") as f:
            f.write("pub fn helper(n: i32) i32 { n }\n")
        with open(os.path.join(self.root, "main.charmi"), "w") as f:
            f.write("import util\n\npub fn main() void {\n    let x = util.helper(1)\n}\n")

    def test_a_failed_move_leaves_no_destination_file_behind(self) -> None:
        self.write_util_and_main()
        r = charmi("code", "move", "util.nosuch", "fresh.charmi", cwd=self.root)
        self.assertNotEqual(r.returncode, 0, r.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "fresh.charmi")))
        d = charmi("code", "move", "--dry-run", "util.helper", "fresh.charmi", cwd=self.root)
        self.assertEqual(d.returncode, 0, d.stderr)
        self.assertFalse(os.path.exists(os.path.join(self.root, "fresh.charmi")))

    def test_the_ledger_of_a_killed_move_is_swept_by_the_next_command(self) -> None:
        orphan = os.path.join(self.root, "orphan.charmi")
        kept = os.path.join(self.root, "kept.charmi")
        open(orphan, "w").close()
        with open(kept, "w") as f:
            f.write("pub fn f() void {}\n")
        store = os.path.join(self.root, "target", "charmi-code", "txn")
        os.makedirs(store)
        with open(os.path.join(store, "ph-2147483646"), "w") as f:  # a pid that is gone
            f.write(f"{orphan}\n{kept}\n")
        charmi("code", "undo", cwd=self.root)
        self.assertFalse(os.path.exists(orphan))
        self.assertTrue(os.path.exists(kept))
        self.assertFalse(os.path.exists(os.path.join(store, "ph-2147483646")))

    def test_a_long_run_prints_progress_on_stderr_unless_json(self) -> None:
        self.write_util_and_main()
        r = charmi("code", "move", "--dry-run", "util.helper", "fresh.charmi", cwd=self.root)
        self.assertIn("charmi: analyzing ", r.stderr)
        j = charmi("code", "move", "--dry-run", "--json", "util.helper", "fresh.charmi", cwd=self.root)
        self.assertNotIn("charmi: analyzing", j.stderr)


if __name__ == "__main__":
    unittest.main()
