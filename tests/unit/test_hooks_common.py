"""`.claude/hooks/hook_common.py` and the four hooks run as the harness runs them (`python3 -I`): a hook starts, answers a
sample payload, and fails open (exit 0, MALFORMED line in its log) on a payload that is not JSON."""

import io
import json
import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOKS = os.path.join(ROOT, ".claude", "hooks")
sys.path.insert(0, HOOKS)
import hook_common  # noqa: E402

HOOK_LOGS = {"no_shell_edits.py": "charmi-shell-edit-hook.log", "no_shell_waits.py": "charmi-shell-wait-hook.log",
             "use_x.py": "charmi-use-x.log", "batch_lookups.py": "charmi-lookup-nudge.log"}


class CommonTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.tmp = tmp.name

    def test_log_line_format(self):
        path = os.path.join(self.tmp, "sub", "h.log")
        hook_common.log(path, "DENIED", "first\nsecond", "echo hi")
        with open(path, encoding="utf-8") as f:
            line = f.read()
        self.assertRegex(line, r"^\d{4}-\d\d-\d\dT\d\d:\d\d:\d\dZ DENIED first \| 'echo hi'\n$")

    def test_read_payload_rejects_non_objects_and_logs(self):
        path = os.path.join(self.tmp, "h.log")
        self.assertEqual(hook_common.read_payload(path, io.StringIO('{"a": 1}')), {"a": 1})
        self.assertIsNone(hook_common.read_payload(path, io.StringIO("nope")))
        self.assertIsNone(hook_common.read_payload(path, io.StringIO("[1]")))
        with open(path, encoding="utf-8") as f:
            self.assertEqual(f.read().count(" MALFORMED "), 2)

    def test_base_directory(self):
        self.assertEqual(hook_common.base_directory("cd /a/b && ls", "/c"), "/a/b")
        self.assertEqual(hook_common.base_directory("cd b && ls", "/c"), "/c/b")
        self.assertEqual(hook_common.base_directory("ls", "/c"), "/c")

    def test_git_failure_is_nonzero_and_empty(self):
        code, out = hook_common.git("/nonexistent-dir-for-hooks-test", "status")
        self.assertNotEqual(code, 0)
        self.assertEqual(out, "")


class HookProcessTest(unittest.TestCase):
    def run_hook(self, name, stdin):
        home = tempfile.TemporaryDirectory()
        self.addCleanup(home.cleanup)
        env = dict(os.environ, HOME=home.name)
        done = subprocess.run([sys.executable, "-I", os.path.join(HOOKS, name)], input=stdin, text=True,
                              capture_output=True, env=env, timeout=30, check=False)
        log = os.path.join(home.name, ".local", "state", HOOK_LOGS[name])
        text = ""
        if os.path.exists(log):
            with open(log, encoding="utf-8") as f:
                text = f.read()
        return done, text

    def test_malformed_payload_fails_open_and_logs(self):
        for name in HOOK_LOGS:
            done, log = self.run_hook(name, "not json")
            self.assertEqual((name, done.returncode, done.stdout), (name, 0, ""))
            self.assertIn(" MALFORMED ", log, name)

    def test_sample_payload_runs_under_isolated_python(self):
        payload = json.dumps({"tool_name": "Bash", "tool_input": {"command": "sed -i s/a/b/ x.py"}, "cwd": "/tmp"})
        done, _ = self.run_hook("no_shell_edits.py", payload)
        self.assertEqual(done.returncode, 0)
        self.assertEqual(done.stderr, "")
        for name in ("no_shell_waits.py", "use_x.py", "batch_lookups.py"):
            done, _ = self.run_hook(name, json.dumps({"tool_name": "Read"}))
            self.assertEqual((name, done.returncode, done.stderr), (name, 0, ""))


if __name__ == "__main__":
    unittest.main()
