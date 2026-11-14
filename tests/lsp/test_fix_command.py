"""`charmc fix FILE... [--dry-run]` (phase 11aa, decisions D-1860 (5)): applies every
machine-applicable fix of the language server's code actions (a quick fix that is the
only one of its diagnostic and passes the check of D-1862), one at a time, re-checking
after each.  --dry-run prints the unified diff and leaves the file alone; a fix with a
choice (two release methods, none named `deinit`) is not applied."""

from __future__ import annotations

import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

PROGRAM = """\
const Conn = linear struct {
    fd: i32,
    pub fn close(self: Self) void { let Conn { fd: _ } = self }
}

const Pair = linear struct {
    a: Conn,
    b: Conn,
}

const Two = linear struct {
    n: u32,
    pub fn send(self: Self) void { let Two { n: _ } = self }
    pub fn drop(self: Self) void { let Two { n: _ } = self }
}

fn open(fd: i32) Conn { Conn { fd: fd } }

fn one(stop: bool) u32 {
    let c = open(1)
    if stop { return 0 }
    1
}

fn pair() void {
    let p = Pair { a: open(1), b: open(2) }
}

fn ambiguous() void {
    let t = Two { n: 1 }
}

pub fn main() void {}
"""


def run(*args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([compiler.charmc_binary(), *args], cwd=cwd, capture_output=True, text=True, timeout=300)


class FixCommandTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "fixme.charmi")
        with open(self.path, "w") as f:
            f.write(PROGRAM)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def text(self) -> str:
        with open(self.path) as f:
            return f.read()

    def test_dry_run_prints_the_diff_and_writes_nothing(self):
        r = run("fix", "--dry-run", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+    defer c.close()", r.stdout)
        self.assertIn("+    defer p.deinit()", r.stdout)
        self.assertIn("would apply 2 fixes to", r.stderr)
        self.assertEqual(self.text(), PROGRAM)

    def test_fix_writes_and_leaves_only_the_ambiguous_error(self):
        r = run("fix", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("applied 2 fixes to", r.stderr)
        text = self.text()
        self.assertIn("    let c = open(1)\n    defer c.close()\n", text)
        self.assertIn("        let Pair { a, b } = self\n        b.close()\n        a.close()\n", text)
        self.assertIn("    let t = Two { n: 1 }\n}", text)  # two release methods: a choice, not applied
        check = run("check", self.path)
        self.assertEqual(check.stderr.count("error[L001]"), 1, check.stderr)
        self.assertIn("`t`", check.stderr)

    def test_usage(self):
        r = run("fix")
        self.assertEqual(r.returncode, 2)
        self.assertIn("usage: charmi fix [FILE|DIR...] [--dry-run]", r.stderr)
        r = run("fix", "--frobnicate", self.path)
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option `--frobnicate`", r.stderr)

    def test_fix_directory(self):
        sub = os.path.join(self.dir.name, "sub")
        os.makedirs(sub)
        second = os.path.join(sub, "other.charmi")
        with open(second, "w") as f:
            f.write(
                "const Tok = linear struct { id: u32, pub fn deinit(self: Self) void { let Tok { id: _ } = self } }\n"
                "pub fn use_tok() void {\n    let t = Tok { id: 1 }\n}\n"
            )
        r = run("fix", self.dir.name)
        self.assertEqual(r.returncode, 0, r.stderr)
        with open(second) as f:
            self.assertIn("defer t.deinit()", f.read())
        self.assertIn("defer c.close()", self.text())

    def test_fix_package_and_workspace(self):
        with tempfile.TemporaryDirectory() as ws:
            with open(os.path.join(ws, "charmi.toml"), "w") as f:
                f.write('[workspace]\nmembers = ["pkg_a", "pkg_b"]\n')
            for name in ("pkg_a", "pkg_b"):
                pdir = os.path.join(ws, name)
                os.makedirs(os.path.join(pdir, "src"))
                os.makedirs(os.path.join(pdir, "tests"))
                with open(os.path.join(pdir, "charmi.toml"), "w") as f:
                    f.write(f'[package]\nname = "{name}"\nversion = "0.1.0"\n')
                with open(os.path.join(pdir, "src", "main.charmi"), "w") as f:
                    f.write(
                        "const Res = linear struct { fd: i32, pub fn close(self: Self) void { let Res { fd: _ } = self } }\n"
                        "pub fn main() void {\n    let r = Res { fd: 1 }\n}\n"
                    )
                with open(os.path.join(pdir, "tests", "basic.charmi"), "w") as f:
                    f.write(
                        "const H = linear struct { x: u32, pub fn deinit(self: Self) void { let H { x: _ } = self } }\n"
                        'test "leak" {\n    let h = H { x: 2 }\n}\n'
                    )
            # Single-package zero-arg dry-run inside pkg_a.
            pkg_a = os.path.join(ws, "pkg_a")
            dry_pkg = run("fix", "--dry-run", cwd=pkg_a)
            self.assertEqual(dry_pkg.returncode, 0, dry_pkg.stderr)
            self.assertIn("+    defer r.close()", dry_pkg.stdout)
            self.assertIn("+    defer h.deinit()", dry_pkg.stdout)
            # Workspace zero-arg dry-run at workspace root covers both members.
            dry_ws = run("fix", "--dry-run", cwd=ws)
            self.assertEqual(dry_ws.returncode, 0, dry_ws.stderr)
            self.assertEqual(dry_ws.stdout.count("+    defer r.close()"), 2)
            # Workspace zero-arg apply fixes both packages cleanly.
            applied = run("fix", cwd=ws)
            self.assertEqual(applied.returncode, 0, applied.stderr)
            chk = run("check", cwd=ws)
            self.assertEqual(chk.returncode, 0, chk.stderr)

    def test_error_format_json_fixes(self):
        r = run("check", "--error-format=json", self.path)
        self.assertEqual(r.returncode, 1)
        self.assertEqual(r.stdout, "")
        diags = [json.loads(line) for line in r.stderr.splitlines() if line.strip()]
        by_msg = {d["message"]: d for d in diags}
        one = by_msg["linear value `c` is not consumed on this path"]
        self.assertEqual(len(one["fixes"]), 1)
        f0 = one["fixes"][0]
        self.assertEqual(f0["title"], "Add `defer c.close()`")
        self.assertEqual(f0["safety"], "MachineApplicable")
        self.assertEqual(len(f0["edits"]), 1)
        self.assertEqual(f0["edits"][0]["file"], self.path)
        self.assertIn("defer c.close()", f0["edits"][0]["text"])
        amb = by_msg["linear value `t` is not consumed on this path"]
        self.assertEqual(len(amb["fixes"]), 2)
        self.assertTrue(all(fx["safety"] == "MaybeIncorrect" for fx in amb["fixes"]))


if __name__ == "__main__":
    unittest.main()
