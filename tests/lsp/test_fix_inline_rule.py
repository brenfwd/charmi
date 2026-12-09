"""`charmi code fix --rule - <<'EOF'` and `-e`: a one-off migration written inline, typed and verified, nothing checked in
(docs/tooling.md "One-off migrations").  The worked example is the old `std.fiber.Inbox` to `std.sync.Channel` rename."""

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
import std.env.Env
import std.fiber.Inbox
import std.fiber.InboxReceiver
import std.fiber.InboxSender

fn pump(rx: InboxReceiver(u32), tx: InboxSender(u32)) void {
    let _ = rx
    let _ = tx
}

pub fn main(env: Env) !void {
    defer env.finish()
    defer var ib = Inbox(u32).init(env.allocator(), 4)?
}
"""

# The template of docs/tooling.md; keep the two in step.
INBOX_TO_CHANNEL = """\
import std.syntax.Rule

pub const rules = [
    Rule { name: "import-inbox", on: .Code("import std.fiber.Inbox"), action: .Rewrite, message: "now std.sync.Channel", rewrite: "import std.sync.Channel" },
    Rule { name: "import-inbox-rx", on: .Code("import std.fiber.InboxReceiver"), action: .Rewrite, message: "now std.sync.Receiver", rewrite: "import std.sync.Receiver" },
    Rule { name: "import-inbox-tx", on: .Code("import std.fiber.InboxSender"), action: .Rewrite, message: "now std.sync.Sender", rewrite: "import std.sync.Sender" },
    Rule { name: "inbox", on: .Code("Inbox($t)"), action: .Rewrite, message: "now Channel", rewrite: "Channel($t)" },
    Rule { name: "inbox-rx", on: .Code("InboxReceiver($t)"), action: .Rewrite, message: "now Receiver", rewrite: "Receiver($t)" },
    Rule { name: "inbox-tx", on: .Code("InboxSender($t)"), action: .Rewrite, message: "now Sender", rewrite: "Sender($t)" },
]
"""


def fix(*args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
    return subprocess.run([compiler.charmc_binary(), "code", "fix", *args], input=stdin, capture_output=True, text=True,
                          timeout=300)


class InlineRuleTest(unittest.TestCase):
    def setUp(self) -> None:
        self.dir = tempfile.TemporaryDirectory()
        self.path = os.path.join(self.dir.name, "main.charmi")
        with open(self.path, "w") as f:
            f.write(BEFORE)

    def tearDown(self) -> None:
        self.dir.cleanup()

    def text(self) -> str:
        with open(self.path) as f:
            return f.read()

    def test_rule_from_stdin_previews_with_diff_then_writes_and_is_idempotent(self):
        r = fix("--rule", "-", "--dry-run", self.path, stdin=INBOX_TO_CHANNEL)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("+import std.sync.Channel", r.stdout)
        self.assertEqual(self.text(), BEFORE)
        r = fix("--rule", "-", self.path, stdin=INBOX_TO_CHANNEL)
        self.assertEqual(r.returncode, 0, r.stderr)
        after = self.text()
        self.assertNotIn("Inbox", after)
        self.assertIn("import std.sync.Sender", after)
        self.assertIn("fn pump(rx: Receiver(u32), tx: Sender(u32))", after)
        self.assertIn("defer var ib = Channel(u32).init(env.allocator(), 4)?", after)
        self.assertEqual(fix("--rule", "-", "--check", self.path, stdin=INBOX_TO_CHANNEL).returncode, 0)
        self.assertEqual(self.text(), after)

    def test_one_expression_with_e(self):
        r = fix("-e", "InboxSender($t) => Sender($t)", self.path)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("tx: Sender(u32)", self.text())
        self.assertIn("rx: InboxReceiver(u32)", self.text())


if __name__ == "__main__":
    unittest.main()
