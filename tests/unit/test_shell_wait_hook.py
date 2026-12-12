""".claude/hooks/no_shell_waits.py: wait loops and long sleeps in a Bash command are refused; short settles, push
retries and scripts being written are not.  (The hook reads commands; nothing here sleeps.)"""

import importlib.util
import io
import json
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HOOK = os.path.join(ROOT, ".claude", "hooks", "no_shell_waits.py")
spec = importlib.util.spec_from_file_location("no_shell_waits", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

REFUSED = (
    "t=0; until grep -q 'EXIT' build.log || [ $t -ge 580 ]; do sleep 10; t=$((t+10)); done; tail -5 build.log",
    "while ! grep -q VERIFY gp1.out; do sleep 30; done",
    "while pgrep -f wasm_build >/dev/null; do sleep 2; done; echo built",
    "for i in 1 2 3 4 5 6; do git fetch -q; git log -1 origin/master; sleep 60; done",
    "for i in $(seq 1 20); do [ -f out.txt ] && break; sleep 1; done",
    "sleep 60; cat ~/.cache/charmi-tmp/embed/build.log",
    "cd /home/x/charmi-12a && grep -n check tests/unit/test_x.py | head; sleep 20; cat scratch/bld.out",
    "sleep 2m && tail -3 log",
    "sleep 10",
    "timeout 580 sh -c 'until grep -q BUILD bfix.log; do sleep 5; done'; head -20 bfix.log",
    'timeout 590 bash -c "while [ ! -s out.txt ]; do sleep 3; done"; cat out.txt',
)
ALLOWED = (
    "kill 2570437 2>/dev/null; sleep 1; pgrep -f 'agy --hub' || echo gone",
    "systemctl --user restart agy-hub; sleep 4; tail -3 hub.log",
    "./server & sleep 0.5; curl -s localhost:8080/health",
    "for i in 1 2 3 4; do git push -u origin lane && break; sleep $((i * 2)); done",
    "cat > wait.sh <<'EOF'\nuntil grep -q done log; do sleep 30; done\nEOF\nchmod +x wait.sh",
    "echo 'until x; do sleep 60; done' > notes.txt",
    "git grep -n 'sleep 30' -- tests",
    "ls sleepy_dir && wc -l sleep.charmi",
)


class WaitHookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.dir = tmp.name
        # The hook pauses between looks for a call in the transcript; the tests must not.
        pause = mock.patch.object(hook.time, "sleep", lambda seconds: None)
        pause.start()
        self.addCleanup(pause.stop)
        log = mock.patch.object(hook, "LOG", os.path.join(tmp.name, "hook.log"))
        log.start()
        self.addCleanup(log.stop)

    def test_waits_are_refused(self):
        for command in REFUSED:
            self.assertEqual(hook.verdict(command)[0], "deny", command)

    def test_settles_push_retries_and_written_scripts_pass(self):
        for command in ALLOWED:
            self.assertEqual(hook.verdict(command)[0], "", command)

    def test_x_wait_belongs_in_the_background(self):
        command = "./x wait ~/.cache/charmi-tmp/integ26/gate.out -k '^VERIFY|^GATE' -t 3600"
        self.assertEqual(hook.verdict(command), ("deny", "./x wait in the foreground"))
        self.assertIn('"deny"', self.run_main(command)[1])
        self.assertEqual(self.run_main(command, background=True), (0, ""))
        self.assertIn("./x wait FILE -k REGEX", self.run_main("until grep -q x f; do sleep 9; done")[1])
        self.assertEqual(hook.verdict("./x outline x.py; ./x st")[0], "")

    def test_what_was_found_is_named(self):
        self.assertEqual(hook.verdict("until x; do sleep 5; done"), ("deny", "a loop that sleeps"))
        self.assertEqual(hook.verdict("sleep 90; cat log"), ("deny", "sleep 90 s"))
        self.assertEqual(hook.verdict("sleep 1.5m"), ("deny", "sleep 90 s"))

    def test_the_marker_lets_a_wait_through(self):
        kind, found = hook.verdict("sleep 45; curl -s host/status  # wait-ok: rate limit of the remote API")
        self.assertEqual(kind, "marker")
        self.assertIn("rate limit of the remote API", found)

    def run_main(self, command, mode=None, tool="Bash", background=False):
        payload = {"tool_name": tool, "tool_input": {"command": command, "run_in_background": background}}
        env = {k: v for k, v in os.environ.items() if k != "CHARMI_SHELL_WAIT_HOOK"}
        if mode:
            env["CHARMI_SHELL_WAIT_HOOK"] = mode
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(sys, "stdout", out), mock.patch.dict(os.environ, env, clear=True):
            code = hook.main()
        return code, out.getvalue()

    def test_main_prints_a_deny_decision_with_the_alternatives_and_logs_it(self):
        code, out = self.run_main("until grep -q EXIT log; do sleep 10; done")
        self.assertEqual(code, 0)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["permissionDecision"], "deny")
        reason = decision["permissionDecisionReason"]
        self.assertIn("a loop that sleeps", reason)
        self.assertIn("run_in_background", reason)
        self.assertIn("Monitor tool", reason)
        with open(hook.LOG, encoding="utf-8") as f:
            self.assertIn(" DENIED a loop that sleeps ", f.read())

    def test_a_background_command_may_wait(self):
        loop = "until grep -q '^done' corpus.out; do sleep 5; done; tail -3 corpus.out"
        self.assertEqual(self.run_main(loop, background=True), (0, ""))
        self.assertIn('"deny"', self.run_main(loop)[1])
        self.assertIn("run_in_background set", self.run_main(loop)[1])

    LOOP = "while kill -0 2733304 2>/dev/null; do sleep 2; done; echo dev build finished"

    def transcript(self, name, call_id, tool, subagent=False):
        """A session transcript (or one of its subagents') holding the model's tool_use block for `call_id`."""
        main = os.path.join(self.dir, "session.jsonl")
        if not os.path.exists(main):
            with open(main, "w", encoding="utf-8") as f:
                f.write(json.dumps({"type": "user", "message": {"content": "hi"}}) + "\n")
        path = main
        if subagent:
            os.makedirs(os.path.join(self.dir, "session", "subagents"), exist_ok=True)
            path = os.path.join(self.dir, "session", "subagents", name)
        block = {"type": "tool_use", "id": call_id, "name": tool, "input": {"command": self.LOOP}}
        with open(path, "a", encoding="utf-8") as f:
            f.write(json.dumps({"type": "assistant", "message": {"content": [{"type": "text", "text": "x"}, block]}}))
            f.write("\n")
        return main

    def run_payload(self, payload):
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), mock.patch.object(sys, "stdout", out):
            self.assertEqual(hook.main(), 0)
        return out.getvalue()

    def payload(self, call_id, transcript):
        # What the harness sends for Monitor and for a foreground Bash call alike (captured 2026-11-14).
        return {"tool_name": "Bash", "tool_use_id": call_id, "transcript_path": transcript,
                "tool_input": {"command": self.LOOP, "description": "dev build finishing"}}

    def test_a_monitor_call_is_recognised_from_the_transcript(self):
        main = self.transcript("", "toolu_monitor", "Monitor")
        self.transcript("", "toolu_bash", "Bash")
        self.assertEqual(self.run_payload(self.payload("toolu_monitor", main)), "")
        self.assertIn('"deny"', self.run_payload(self.payload("toolu_bash", main)))
        with open(hook.LOG, encoding="utf-8") as f:
            self.assertIn("[tool in transcript: Bash]", f.read())

    def test_a_subagents_monitor_call_is_found_in_its_own_transcript(self):
        main = self.transcript("agent-a1.jsonl", "toolu_sub", "Monitor", subagent=True)
        self.assertEqual(hook.called_tool(self.payload("toolu_sub", main)), "Monitor")
        self.assertEqual(self.run_payload(self.payload("toolu_sub", main)), "")

    def test_a_call_written_a_moment_later_is_found_on_a_later_look(self):
        main = self.transcript("", "toolu_other", "Bash")
        pauses = []

        def harness_writes_the_call(seconds):
            pauses.append(seconds)
            if len(pauses) == 3:
                self.transcript("", "toolu_late", "Monitor")

        self.assertEqual(hook.called_tool(self.payload("toolu_late", main), pause=harness_writes_the_call), "Monitor")
        self.assertEqual(pauses, [hook.LOOKUP_PAUSE] * 3)

    def test_an_unknown_call_is_treated_as_bash(self):
        main = self.transcript("", "toolu_other", "Monitor")
        looks = []
        self.assertEqual(hook.called_tool(self.payload("toolu_missing", main), pause=looks.append), "")
        self.assertEqual(len(looks), hook.LOOKUP_ATTEMPTS - 1)
        self.assertIn('"deny"', self.run_payload(self.payload("toolu_missing", main)))
        self.assertIn('"deny"', self.run_payload({"tool_name": "Bash", "tool_input": {"command": self.LOOP}}))
        self.assertFalse(hook.holds_the_turn({"command": "x", "run_in_background": True}))
        self.assertTrue(hook.holds_the_turn({"command": "x", "timeout": 600000}))

    def test_main_modes_other_tools_and_plain_commands(self):
        self.assertEqual(self.run_main("ls -la"), (0, ""))
        self.assertEqual(self.run_main("sleep 60", mode="off"), (0, ""))
        self.assertEqual(self.run_main("until x; do sleep 9; done", tool="Monitor"), (0, ""))
        self.assertEqual(self.run_main("sleep 60 # wait-ok: reason"), (0, ""))
        _, out = self.run_main("sleep 60", mode="warn")
        warned = json.loads(out)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", warned)
        self.assertIn("run_in_background", warned["additionalContext"])


if __name__ == "__main__":
    unittest.main()
