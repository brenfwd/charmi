"""`charmi code fix` rewrites `x?.f` / `x?[i]` / `x?.m()` on an option to `(x?).f` (T0909, the quick fix of the
optional-chaining plan): the meaning today, and still the meaning once `?.` short-circuits.  An `E!T` receiver,
an already parenthesized `(x?)` and a `?` not followed by `.` or `[` are left alone."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import compiler  # noqa: E402

BEFORE = """\
const User = struct { age: u32, xs: [2]u32, pub fn twice(self: &Self) u32 { self.age * 2 } }

const Bad = enum { Missing }

fn field(u: ?User) ?u32 { Some(u?.age) }
fn index(u: ?User) ?u32 { Some(u?.xs[0]) }
fn method(u: ?User) ?u32 { Some(u?.twice()) }
fn deep(u: ?User) ?u32 { Some(u.map(fn (x: User) User { x })?.age) }
fn kept(u: ?User) ?u32 { Some((u?).age) }
fn result(r: Bad!User) Bad!u32 { Ok(r?.age) }
fn whole(u: ?User) ?User { Some(u?) }

pub fn main() void {}
"""

AFTER = """\
const User = struct { age: u32, xs: [2]u32, pub fn twice(self: &Self) u32 { self.age * 2 } }

const Bad = enum { Missing }

fn field(u: ?User) ?u32 { Some((u?).age) }
fn index(u: ?User) ?u32 { Some((u?).xs[0]) }
fn method(u: ?User) ?u32 { Some((u?).twice()) }
fn deep(u: ?User) ?u32 { Some((u.map(fn (x: User) User { x })?).age) }
fn kept(u: ?User) ?u32 { Some((u?).age) }
fn result(r: Bad!User) Bad!u32 { Ok(r?.age) }
fn whole(u: ?User) ?User { Some(u?) }

pub fn main() void {}
"""


def run(*args: str) -> subprocess.CompletedProcess:
    return subprocess.run([compiler.charmc_binary(), *args], capture_output=True, text=True, timeout=300)


class FixOptionChainTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "chain.charmi")
        with open(self.path, "w") as f:
            f.write(BEFORE)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def text(self) -> str:
        with open(self.path) as f:
            return f.read()

    def test_check_warns_on_option_receivers_only(self):
        r = run("check", self.path)
        self.assertEqual(r.stderr.count("warning[T0909]"), 4, r.stderr)
        self.assertIn("write `(x?).f` to keep returning `None`", r.stderr)

    def test_fix_wraps_the_option_receiver(self):
        r = run("code", "fix", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("applied 4 fixes to", r.stderr)
        self.assertEqual(self.text(), AFTER)
        self.assertNotIn("T0909", run("check", self.path).stderr)

    def test_fix_is_idempotent(self):
        run("code", "fix", self.path)
        r = run("code", "fix", "--dry-run", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(self.text(), AFTER)


if __name__ == "__main__":
    unittest.main()
