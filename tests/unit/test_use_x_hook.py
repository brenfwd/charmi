""".claude/hooks/use_x.py: a hand-run `charmi test` on a compiler source is refused with the ./x form; raw sed, grep,
cat and compiler habits on repository files get one line of advice each, at most once per quiet period."""

import importlib.util
import io
import json
import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOK = os.path.join(ROOT, ".claude", "hooks", "use_x.py")
spec = importlib.util.spec_from_file_location("use_x", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)


class UseXTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        self.repo = os.path.join(self.top, "repo")
        for folder in ("compiler/src/sema", "docs/notes", "build"):
            os.makedirs(os.path.join(self.repo, folder))
        for rel in ("compiler/src/sema/types.charmi", "docs/spec.md", "docs/notes/w1.md", "build/out.log"):
            with open(os.path.join(self.repo, rel), "w", encoding="utf-8") as f:
                f.write("x\n" * 50)
        with open(os.path.join(self.repo, ".gitignore"), "w", encoding="utf-8") as f:
            f.write("/build/\n")
        for argv in (["init", "-q"], ["add", "compiler", "docs", ".gitignore"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init"]):
            subprocess.run(["git", "-C", self.repo, *argv], check=True, capture_output=True)
        for name, value in (("STATE_DIR", os.path.join(self.top, "state")), ("LOG", os.path.join(self.top, "log"))):
            patch = mock.patch.object(hook, name, value)
            patch.start()
            self.addCleanup(patch.stop)

    def kinds(self, command):
        return [kind for kind, _ in hook.advice(command, self.repo)]

    def call(self, command, event="PostToolUse", session="s1"):
        payload = {"tool_name": "Bash", "hook_event_name": event, "session_id": session, "cwd": self.repo,
                   "tool_input": {"command": command}}
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stdout", out):
            self.assertEqual(hook.main(), 0)
        return json.loads(out.getvalue())["hookSpecificOutput"] if out.getvalue() else {}

    def test_a_hand_run_charmi_test_on_a_compiler_source_is_refused_with_the_x_form(self):
        for command in ("build/bin/charmi test compiler/src/sema/types.charmi --stdlib std",
                        "cd /w/lane && $CC test compiler/src/sema/core.charmi 2>&1 | tail -5",
                        "systemd-run --user --scope -q -- ./build/bin/charmi test /w/lane/compiler/src/types.charmi"):
            self.assertIn("./x q test compiler/src/", hook.refusal(command), command)
        decision = self.call("build/bin/charmi test compiler/src/sema/types.charmi", event="PreToolUse")
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("`./x q test compiler/src/sema/types.charmi`", decision["permissionDecisionReason"])
        self.assertEqual(self.call("build/bin/charmi test compiler/src/sema/types.charmi  # x-ok: probing the linker",
                                   event="PreToolUse"), {})

    def test_the_x_forms_and_other_tests_are_not_refused(self):
        for command in ("./x q test compiler/src/sema/types.charmi", "./x test compiler/src/sema/types.charmi",
                        "./x q -t 600 test compiler/src/sema/types.charmi", "build/bin/charmi test std/io.charmi",
                        "./x try test tests/test/t.charmi", "git log --oneline -- compiler/src/sema/types.charmi"):
            self.assertEqual(hook.refusal(command), "", command)

    def test_sed_paging_of_a_repository_file_gets_the_exact_replacement(self):
        notes = dict(hook.advice("sed -n 10,40p compiler/src/sema/types.charmi; sed -n '5,9p' docs/spec.md", self.repo))
        self.assertIn("`./x at compiler/src/sema/types.charmi:10-40 docs/spec.md:5-9`", notes["sed -n"])

    def test_what_is_and_is_not_a_raw_habit(self):
        self.assertEqual(self.kinds("grep -rn 'foo(' compiler/src | head"), ["grep"])
        self.assertEqual(self.kinds("git grep -n -E 'a|b' -- std compiler"), ["grep"])
        self.assertEqual(self.kinds("cat docs/spec.md | wc -l"), ["cat doc"])
        self.assertEqual(self.kinds("head -40 docs/notes/w1.md"), ["cat doc"])
        self.assertEqual(self.kinds("build/bin/charmi run probe.charmi --stdlib std"), ["compiler"])
        for command in ("sed -n 1,20p build/out.log", "sed -n 1,20p $F", "sed -n 1,20p /nonexistent/x.charmi",
                        "./x grep foo compiler/src", "./x at compiler/src/sema/types.charmi:10-40",
                        "./x q test t 2>&1; grep -n FAIL build/q/last.log", "git status | grep modified",
                        "cat build/out.log", "./x try run probe.charmi", "ls compiler/src"):
            self.assertEqual(self.kinds(command), [], command)

    def test_a_kind_is_mentioned_once_per_quiet_period(self):
        sed = "sed -n 1,5p compiler/src/sema/types.charmi"
        first = self.call(sed)
        self.assertIn("./x at compiler/src/sema/types.charmi:1-5", first["additionalContext"])
        self.assertEqual([self.call(sed) for _ in range(hook.QUIET_CALLS - 1)], [{}] * (hook.QUIET_CALLS - 1))
        self.assertIn("./x at", self.call(sed)["additionalContext"])
        self.assertIn("./x grep", self.call("grep -rn x compiler/src")["additionalContext"])
        self.assertIn("./x at", self.call(sed, session="another")["additionalContext"])
        with open(hook.LOG, encoding="utf-8") as f:
            self.assertEqual(f.read().count(" NOTE "), 4)

    def test_off_and_other_tools(self):
        with mock.patch.dict(os.environ, {"CHARMI_USE_X_HOOK": "off"}):
            self.assertEqual(self.call("sed -n 1,5p compiler/src/sema/types.charmi"), {})
        payload = {"tool_name": "Read", "hook_event_name": "PostToolUse", "tool_input": {"command": "sed -n 1,5p x"}}
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stdout", out):
            self.assertEqual(hook.main(), 0)
        self.assertEqual(out.getvalue(), "")


if __name__ == "__main__":
    unittest.main()
