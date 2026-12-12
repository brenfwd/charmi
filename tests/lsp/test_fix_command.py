"""`charmi code fix FILE... [--dry-run]`: applies every
machine-applicable fix of the language server's code actions (a quick fix that is the
only one of its diagnostic and passes the check of the fix rules), one at a time, re-checking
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


# One linear value with one release method: exactly one machine-applicable fix.
SINGLE = """\
const Tok = linear struct {
    id: u32,
    pub fn deinit(self: Self) void { let Tok { id: _ } = self }
}

pub fn use_tok() void {
    let t = Tok { id: 1 }
}
"""

# `io` needs `import std.io`; `List` is in the prelude; `c` is never released (L0001, not an import fix).
MISSING_IMPORTS = """\
const Conn = linear struct {
    fd: i32,
    pub fn close(self: Self) void { let Conn { fd: _ } = self }
}

fn open(fd: i32) Conn { Conn { fd: fd } }

fn one(stop: bool) u32 {
    let c = open(1)
    if stop { return 0 }
    1
}

pub fn main(env: Env) !void {
    defer env.finish()
    var xs = List(u32).init(env.allocator())
    defer xs.deinit()
    xs.push(one(false))?
    io.println(&mut env.stdout(), "{}", xs.len())?
    Ok({})
}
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

    def test_fix_sees_more_errors_than_the_compiler_limit(self):
        # 51 errors in one file (the compile stops at 50): every one is still fixed, never a silent no-op.
        n = 51
        src = SINGLE.split("pub fn use_tok")[0]
        src += "".join(f"fn g{i}() void {{\n    let t = Tok {{ id: {i} }}\n}}\n\n" for i in range(n))
        src += "pub fn main() void {}\n"
        with open(self.path, "w") as f:
            f.write(src)
        r = run("code", "fix", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(f"applied {n} fixes to", r.stderr)
        self.assertEqual(self.text().count("defer t.deinit()"), n)
        self.assertEqual(run("check", self.path).returncode, 0)

    def test_dry_run_prints_the_diff_and_writes_nothing(self):
        r = run("code", "fix", "--dry-run", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+    defer c.close()", r.stdout)
        self.assertIn("+    defer p.deinit()", r.stdout)
        self.assertIn("would apply 2 fixes to", r.stderr)
        self.assertIn("charmi code fix: 2 compiler fixes pending in 1 file", r.stderr)
        self.assertEqual(self.text(), PROGRAM)

    def test_check_exits_1_when_fixes_are_pending_and_writes_nothing(self):
        r = run("code", "fix", "--check", self.path)
        self.assertEqual(r.returncode, 1, r.stderr)
        self.assertIn("+    defer c.close()", r.stdout)
        self.assertEqual(self.text(), PROGRAM)

    def test_dry_run_with_a_builtin_rule_prints_the_diff(self):
        src = "fn f(a: u32) u32 {\n    let b = (a + 1)\n    b\n}\n\npub fn main() void {}\n"
        with open(self.path, "w") as f:
            f.write(src)
        r = run("code", "fix", "--dry-run", "--rule", "builtin:needless-parens", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+    let b = a + 1", r.stdout)
        self.assertEqual(self.text(), src)

    def test_expr_rewrite_runs_alone_not_the_web_move(self):
        src = "import std.web\n\nfn f(a: u32) u32 {\n    a\n}\n\npub fn main() void {}\n"
        with open(self.path, "w") as f:
            f.write(src)
        r = run("code", "fix", "-e", "$x.zzz() => $x.yyy()", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.text(), src)

    def test_needless_parens_dropped_after_a_bare_if_value(self):
        src = "fn f(a: u32) u32 {\n    var x = 0\n    x |= (if a > 1 { 1 } else { 2 })\n    x\n}\n\npub fn main() void {}\n"
        with open(self.path, "w") as f:
            f.write(src)
        r = run("code", "fix", "--rule", "builtin:needless-parens", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("x |= if a > 1 { 1 } else { 2 }", self.text())

    def test_fix_writes_and_leaves_only_the_ambiguous_error(self):
        r = run("code", "fix", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("applied 2 fixes to", r.stderr)
        text = self.text()
        self.assertIn("    let c = open(1)\n    defer c.close()\n", text)
        self.assertIn("        let Pair { a, b } = self\n        b.close()\n        a.close()\n", text)
        self.assertIn("    let t = Two { n: 1 }\n}", text)  # two release methods: a choice, not applied
        check = run("check", self.path)
        self.assertEqual(check.stderr.count("error[L0001]"), 1, check.stderr)
        self.assertIn("`t`", check.stderr)

    def test_usage(self):
        r = run("code", "fix")
        self.assertEqual(r.returncode, 2)
        self.assertIn("no charmi.toml here or above: name the FILE or DIR to fix", r.stderr)
        r = run("code", "fix", "--frobnicate", self.path)
        self.assertEqual(r.returncode, 2)
        self.assertIn("unknown option `--frobnicate`", r.stderr)
        self.assertIn("usage: charmi code fix [FILE|DIR...] [--rule FILE|-]... [-e 'PATTERN => REPLACEMENT']...", r.stderr)

    def test_imports_adds_each_missing_import_with_one_answer(self):
        """`--imports`: only the added imports (N0001's one answer), not the other fixes; prelude names need none."""
        with open(self.path, "w") as f:
            f.write(MISSING_IMPORTS)
        r = run("code", "fix", "--imports", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("applied 1 fix to", r.stderr)
        text = self.text()
        self.assertTrue(text.startswith("import std.io\n"), text)
        self.assertNotIn("import std.collections", text)  # `List` is in the prelude
        self.assertIn("    let c = open(1)\n    if", text)  # the L0001 fix is not an import: left alone

    def test_fix_directory(self):
        sub = os.path.join(self.dir.name, "sub")
        os.makedirs(sub)
        second = os.path.join(sub, "other.charmi")
        with open(second, "w") as f:
            f.write(
                "const Tok = linear struct { id: u32, pub fn deinit(self: Self) void { let Tok { id: _ } = self } }\n"
                "pub fn use_tok() void {\n    let t = Tok { id: 1 }\n}\n"
            )
        r = run("code", "fix", self.dir.name)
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
            dry_pkg = run("code", "fix", "--dry-run", cwd=pkg_a)
            self.assertEqual(dry_pkg.returncode, 0, dry_pkg.stderr)
            self.assertIn("+    defer r.close()", dry_pkg.stdout)
            self.assertIn("+    defer h.deinit()", dry_pkg.stdout)
            # Workspace zero-arg dry-run at workspace root covers both members.
            dry_ws = run("code", "fix", "--dry-run", cwd=ws)
            self.assertEqual(dry_ws.returncode, 0, dry_ws.stderr)
            self.assertEqual(dry_ws.stdout.count("+    defer r.close()"), 2)
            # Workspace zero-arg apply fixes both packages cleanly.
            applied = run("code", "fix", cwd=ws)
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

    # fix19c C3, C4: one definition of machine-applicable; `fix` is idempotent and keeps the
    # file's bytes (CRLF, tabs, BOM); the JSON fixes marked MachineApplicable are the ones `fix` applies.

    def write_bytes(self, data: bytes) -> None:
        with open(self.path, "wb") as f:
            f.write(data)

    def read_bytes(self) -> bytes:
        with open(self.path, "rb") as f:
            return f.read()

    def json_applied(self) -> bytes:
        """The file with the edits of every MachineApplicable JSON fix applied (byte offsets)."""
        r = run("check", "--error-format=json", self.path)
        diags = [json.loads(line) for line in r.stderr.splitlines() if line.strip()]
        edits = [e for d in diags for fx in d.get("fixes", []) if fx["safety"] == "MachineApplicable"
                 for e in fx["edits"]]
        data = self.read_bytes()
        for e in sorted(edits, key=lambda e: (e["start"], e["end"]), reverse=True):
            self.assertEqual(e["file"], self.path)
            data = data[: e["start"]] + e["text"].encode() + data[e["end"]:]
        return data

    def check_fix_forms(self, data: bytes) -> bytes:
        """`fix` on `data` (one machine-applicable fix) equals its JSON fix and is idempotent."""
        self.write_bytes(data)
        via_json = self.json_applied()
        first = run("code", "fix", self.path)
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("applied 1 fix to", first.stderr)
        fixed = self.read_bytes()
        self.assertEqual(via_json, fixed)
        again = run("code", "fix", self.path)
        self.assertEqual(again.returncode, 0, again.stderr)
        self.assertNotIn("applied 0 fixes", again.stderr)
        self.assertNotIn("charmi code fix:", again.stderr)
        self.assertIn("applied 0 fixes to", run("code", "fix", "-v", self.path).stderr)
        self.assertEqual(self.read_bytes(), fixed)
        return fixed

    def test_fix_is_idempotent_and_matches_json_fixes(self):
        fixed = self.check_fix_forms(SINGLE.encode())
        self.assertIn(b"    defer t.deinit()\n", fixed)
        # The whole program: twice is the same as once.
        self.write_bytes(PROGRAM.encode())
        self.assertEqual(run("code", "fix", self.path).returncode, 0)
        once = self.read_bytes()
        self.assertNotIn("applied 0 fixes", run("code", "fix", self.path).stderr)
        self.assertEqual(self.read_bytes(), once)

    def test_fix_keeps_a_bom(self):
        fixed = self.check_fix_forms(b"\xef\xbb\xbf" + SINGLE.encode())
        self.assertTrue(fixed.startswith(b"\xef\xbb\xbfconst Tok"), fixed[:20])
        self.assertEqual(fixed.count(b"\xef\xbb\xbf"), 1)
        self.assertIn(b"defer t.deinit()", fixed)

    def test_fix_crlf_and_tab_files(self):
        crlf = self.check_fix_forms(SINGLE.replace("\n", "\r\n").encode())
        self.assertIn(b"defer t.deinit()", crlf)
        self.assertIn(b"pub fn use_tok() void {\r\n", crlf)
        tab = self.check_fix_forms(SINGLE.replace("    ", "\t").encode())
        self.assertIn(b"defer t.deinit()", tab)
        self.assertIn(b"\tlet t = Tok { id: 1 }\n", tab)

if __name__ == "__main__":
    unittest.main()
