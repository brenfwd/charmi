"""Diagnostic message/help coverage and cross-package test-file checks for `pub(test)` (N0103)."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STD = os.path.join(ROOT, "std")


def find_charmc() -> str:
    dev = os.path.join(ROOT, "build", "dev", "charmc")
    if os.access(dev, os.X_OK):
        return dev
    env = os.environ.get("CHARMC", "")
    if env and os.access(env, os.X_OK):
        return env
    raise RuntimeError("build/dev/charmc not built")


def write_tree(base: str, files: dict[str, str]) -> None:
    for rel, content in files.items():
        path = os.path.join(base, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(content)


class PubTestDiagTests(unittest.TestCase):
    def run_charmc(self, *args: str, cwd: str) -> subprocess.CompletedProcess[str]:
        return subprocess.run(
            [find_charmc(), *args, "--stdlib", STD],
            cwd=cwd,
            text=True,
            capture_output=True,
            timeout=60,
        )

    def test_n0103_messages_and_help_and_tests_dir_allowed(self) -> None:
        with tempfile.TemporaryDirectory(prefix="charmi-pub-test-") as tmp:
            write_tree(
                tmp,
                {
                    "charmi.toml": '[package]\nname = "demo"\n',
                    "src/item/stack.charmi": """\
package item

pub const MintReason = enum(u8) {
    Loot,
    pub(test) Test,
}

pub const Ledger = struct {
    pub id: u32,
    pub(test) mint_count: u64,
    pub(test) mut writable: u64,

    pub fn init(id: u32) Ledger { Ledger { id: id, mint_count: 0, writable: 0 } }
    pub(test) fn init_for_test() Ledger { Ledger { id: 9, mint_count: 1, writable: 2 } }
}
""",
                    "src/main.charmi": """\
import item.stack.Ledger
import item.stack.MintReason

fn prod(led: &Ledger) MintReason {
    let _ = Ledger.init_for_test()
    let _ = led.mint_count
    MintReason.Test
}

pub fn main() void {}
""",
                    # A non-*_test helper module under `tests/` (RootKind.Tests) is a test-only module.
                    "tests/helpers.charmi": """\
import item.stack.Ledger
import item.stack.MintReason

pub fn make_test_ledger() (Ledger, MintReason) {
    (Ledger.init_for_test(), MintReason.Test)
}
""",
                    "tests/ledger_test.charmi": """\
import helpers
import std.testing

test "cross-package tests/ helper and pub(test) fields work" {
    let pair = helpers.make_test_ledger()
    var led = pair.0
    let why = pair.1
    led.writable = 99
    expect led.mint_count == 1
    expect led.writable == 99
    expect @tag_of(&why) == 1
}
""",
                },
            )
            # 1. Production `src/main.charmi` fails with N0103 and actionable help for each door.
            r_prod = self.run_charmc("check", "src/main.charmi", cwd=tmp)
            self.assertNotEqual(r_prod.returncode, 0, r_prod.stdout + r_prod.stderr)
            out = r_prod.stdout + r_prod.stderr
            self.assertIn("error[N0103]", out)
            self.assertIn("`item.stack.Ledger.init_for_test` is test-only (`pub(test)`)", out)
            self.assertIn("field `mint_count` of `item.stack.Ledger` is test-only (`pub(test)`)", out)
            self.assertIn("variant `item.stack.MintReason.Test` is test-only (`pub(test)`)", out)
            self.assertIn("= help:", out)
            self.assertIn("`test` block", out)

            # 2. Cross-package `tests/helpers.charmi` + `tests/ledger_test.charmi` pass `charmc test`!
            r_test = self.run_charmc("test", "tests/ledger_test.charmi", cwd=tmp)
            self.assertEqual(r_test.returncode, 0, r_test.stdout + r_test.stderr)
            self.assertIn("1 passed", r_test.stdout + r_test.stderr)


if __name__ == "__main__":
    unittest.main()
