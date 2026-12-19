""".claude/hooks/batch_lookups.py: one note after three lookups in a row, one after eight, none otherwise; an action
ends the run; runs are kept per session and worktree.  (The clock is passed in; nothing here waits.)"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOK = os.path.join(ROOT, ".claude", "hooks", "batch_lookups.py")
spec = importlib.util.spec_from_file_location("batch_lookups", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

LOOKUPS = (
    "./x at compiler/src/sema/types.charmi:120",
    "cd /w/charmi-lane && ./x grep 'foo|bar' compiler/src/sema | head -20; ./x sym baz",
    "sed -n 10,40p std/io.charmi; grep -n main std/io.charmi",
    "git log --oneline -5 && git status --short; git diff --stat",
    "./x st; ./x doc spec; ./x outline std/io.charmi",
    "cat docs/notes/x.md 2>/dev/null | wc -l",
    "ls build/dev 2>&1; echo done",
)
ACTIONS = (
    "./x sub std/io.charmi 'a' 'b'",
    "./x py -c <<'EOF'\nsub('a', 'b', 'c')\nEOF",
    "./x q test tests.unit.test_x",
    "./x at a.charmi:1 && ./x check a.charmi",
    "git add -A && git commit -m x",
    "python3 - <<'EOF'\nprint(1)\nEOF",
    "grep -n foo a.charmi > /tmp/out.txt",
    "cat > probe.charmi <<'EOF'\nx\nEOF",
    "sed -i 's/a/b/' scratch.txt",
    "mkdir -p build/t && ls build",
)


class BatchLookupsTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        for name, value in (("STATE_DIR", os.path.join(tmp.name, "state")), ("LOG", os.path.join(tmp.name, "log"))):
            patch = mock.patch.object(hook, name, value)
            patch.start()
            self.addCleanup(patch.stop)
        self.now = 1_000_000.0

    def call(self, command, session="s1", cwd="/w/charmi", tool="Bash", step=5.0):
        self.now += step
        payload = {"tool_name": tool, "session_id": session, "cwd": cwd, "tool_input": {"command": command}}
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stdout", out):
            self.assertEqual(hook.main(now=self.now), 0)
        text = out.getvalue()
        return json.loads(text)["hookSpecificOutput"]["additionalContext"] if text else ""

    def test_lookups_and_actions_are_told_apart(self):
        for command in LOOKUPS:
            self.assertTrue(hook.is_lookup(command), command)
        for command in ACTIONS:
            self.assertFalse(hook.is_lookup(command), command)
        self.assertTrue(hook.is_lookup("./x grep 'a>b' src 2>&1 | head"))
        self.assertFalse(hook.is_lookup(""))

    def test_the_third_and_the_eighth_lookup_in_a_row_get_a_note_and_no_other(self):
        notes = [self.call(f"./x at a.charmi:{i}") for i in range(1, 12)]
        self.assertEqual([bool(n) for n in notes], [False, False, True, False, False, False, False, True, False,
                                                    False, False])
        self.assertIn("3 lookups in a row", notes[2])
        self.assertIn("ONE call", notes[2])
        self.assertIn("8 lookups in a row", notes[7])
        self.assertIn("search agent", notes[7])
        with open(hook.LOG, encoding="utf-8") as f:
            self.assertEqual(f.read().count(" NUDGE "), 2)

    def test_an_action_ends_the_run(self):
        self.assertEqual([bool(self.call("./x sym a")) for _ in range(2)], [False, False])
        self.assertEqual(self.call("./x sub f 'a' 'b'"), "")
        self.assertEqual([bool(self.call("./x sym a")) for _ in range(3)], [False, False, True])

    def test_a_long_pause_starts_a_new_run(self):
        self.call("./x sym a")
        self.call("./x sym b")
        self.assertEqual(self.call("./x sym c", step=hook.RUN_GAP_SECONDS + 1), "")
        self.assertEqual(self.call("./x sym d"), "")
        self.assertNotEqual(self.call("./x sym e"), "")

    def test_runs_are_per_session_and_worktree(self):
        self.call("cd /w/charmi-a && ./x sym a")
        self.call("cd /w/charmi-b && ./x sym a")
        self.call("cd /w/charmi-a && ./x sym b")
        self.assertEqual(self.call("cd /w/charmi-b && ./x sym b"), "")
        self.assertEqual(self.call("cd /w/charmi-a && ./x sym c", session="other"), "")
        self.assertNotEqual(self.call("cd /w/charmi-a && ./x sym c"), "")
        self.assertNotEqual(self.call("cd /w/charmi-b && ./x sym c"), "")

    def test_off_other_tools_and_bad_input(self):
        for _ in range(4):
            self.assertEqual(self.call("./x sym a", tool="Read"), "")
        with mock.patch.dict(os.environ, {"CHARMI_LOOKUP_NUDGE": "off"}):
            self.assertEqual([self.call("./x sym a") for _ in range(4)], [""] * 4)
        with mock.patch.object(sys, "stdin", io.StringIO("not json")):
            self.assertEqual(hook.main(), 0)


if __name__ == "__main__":
    unittest.main()
