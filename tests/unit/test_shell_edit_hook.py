""".claude/hooks/no_shell_edits.py: unchecked shell edits of repository files are refused once ./x sub and ./x py
exist in the worktree, and nothing else is."""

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
HOOK = os.path.join(ROOT, ".claude", "hooks", "no_shell_edits.py")
spec = importlib.util.spec_from_file_location("no_shell_edits", HOOK)
hook = importlib.util.module_from_spec(spec)
spec.loader.exec_module(hook)

X_WITH_BOTH = "#!/bin/sh\nprintf '  ./x sub FILE OLD NEW\\n  ./x py CODE\\n'\n"
X_WITHOUT = "#!/bin/sh\nprintf '  ./x check\\n'\n"


class HookTest(unittest.TestCase):
    def setUp(self):
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        self.top = os.path.realpath(tmp.name)
        self.repo = os.path.join(self.top, "repo")
        os.makedirs(os.path.join(self.repo, "std"))
        os.makedirs(os.path.join(self.repo, "build"))
        self.outside = os.path.join(self.top, "scratch.charmi")
        self.write(self.outside, "x\n")
        self.write(os.path.join(self.repo, "std", "io.charmi"), "pub fn a() void {}\n")
        self.write(os.path.join(self.repo, "new.charmi"), "untracked\n")
        self.write(os.path.join(self.repo, "build", "out.txt"), "ignored\n")
        self.write(os.path.join(self.repo, ".gitignore"), "/build/\n")
        self.set_x(X_WITH_BOTH)
        for argv in (["init", "-q"], ["add", "std/io.charmi", ".gitignore", "x"],
                     ["-c", "user.name=t", "-c", "user.email=t@example.com", "commit", "-q", "-m", "init"]):
            subprocess.run(["git", "-C", self.repo, *argv], check=True, capture_output=True)
        log = mock.patch.object(hook, "LOG", os.path.join(self.top, "hook.log"))
        log.start()
        self.addCleanup(log.stop)

    def write(self, path, text):
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def set_x(self, text):
        path = os.path.join(self.repo, "x")
        self.write(path, text)
        os.chmod(path, 0o755)

    def decide(self, command, cwd=None):
        return hook.verdict(command, cwd or self.repo)

    def test_sed_in_place_on_a_tracked_file_is_refused_with_the_equivalent(self):
        kind, message = self.decide("sed -i 's/a/b/' std/io.charmi")
        self.assertEqual(kind, "deny")
        self.assertIn("std/io.charmi", message)
        self.assertIn("./x sub FILE 'old text' 'new text'", message)
        self.assertIn("# x-ok:", message)

    def test_forms_of_in_place_sed_and_perl(self):
        for command in ("sed -E -i 's/a/b/' std/io.charmi", "sed -i -e 's/a/b/' -e 's/c/d/' std/io.charmi",
                        "sed --in-place 's/a/b/' std/io.charmi", "perl -pi -e 's/a/b/' std/io.charmi",
                        "perl -0pi -e 's/a/b/' std/io.charmi", "git status && sed -i '2d' std/io.charmi; echo ok",
                        f"cd {self.repo}/std && sed -i 's/a/b/' io.charmi"):
            self.assertEqual(self.decide(command, cwd=self.top if command.startswith("cd ") else None)[0], "deny",
                             command)

    def test_reading_with_sed_is_not_an_edit(self):
        for command in ("sed -n '1,20p' std/io.charmi", "sed 's/a/b/' std/io.charmi", "grep -i sed std/io.charmi",
                        "perl -ne 'print if /a/' std/io.charmi"):
            self.assertEqual(self.decide(command)[0], "", command)

    def test_files_outside_the_repository_ignored_files_and_variables_pass(self):
        for command in (f"sed -i 's/a/b/' {self.outside}", "sed -i 's/a/b/' build/out.txt",
                        "sed -i 's/a/b/' \"$F\"", "sed -i 's/a/b/' $S/t.charmi", "sed -i 's/a/b/' std/*.charmi",
                        # a script holding `;` and a word that names a repository file (./x) edits only $f
                        "f=build/out.txt; sed -i 's/s += x/s +%= x/; s/a/b/' $f"):
            self.assertEqual(self.decide(command)[0], "", command)

    def test_an_untracked_file_that_is_not_ignored_counts(self):
        self.assertEqual(self.decide("sed -i 's/a/b/' new.charmi")[0], "deny")

    def test_inline_python_that_writes_a_repository_file_is_refused(self):
        script = ("python3 - <<'EOF'\np='std/io.charmi'\ns=open(p).read()\ns=s.replace('a','b')\n"
                  "open(p,'w').write(s)\nEOF")
        kind, message = self.decide(script)
        self.assertEqual(kind, "deny")
        self.assertIn("./x py <<'EOF'", message)
        self.assertIn("replace_lines(p, start, end, text, expect=", message)
        self.assertIn("sub(p, '- [ ] 3.', '- [x] 3.')", message)
        self.assertNotIn("./x sub FILE", message)
        self.assertEqual(self.decide("python3 -c \"open('std/io.charmi','a').write('x')\"")[0], "deny")

    def test_inline_python_that_only_reads_or_writes_elsewhere_passes(self):
        reads = "python3 - <<'EOF'\nprint(len(open('std/io.charmi').read()))\nEOF"
        elsewhere = f"python3 - <<'EOF'\nopen('{self.outside}','w').write(open('std/io.charmi').read())\nEOF"
        self.assertEqual(self.decide(reads)[0], "")
        self.assertEqual(self.decide(elsewhere)[0], "")

    def test_a_write_through_a_variable_counts_every_file_the_script_names(self):
        script = ("python3 - <<'EOF'\nfor p in ['std/io.charmi']:\n    s = open(p).read()\n"
                  "    open(p, 'w').write(s + 'x')\nEOF")
        self.assertEqual(self.decide(script)[0], "deny")

    def test_an_untracked_python_script_file_that_writes_a_repository_file_is_refused(self):
        script = os.path.join(self.top, "split.py")
        self.write(script, "open('std/io.charmi', 'w').write('x')\n")
        for command in (f"python3 {script}", f"uv run python {script}", f"uv run -q {script}",
                        f"cd {self.repo} && python3 -I {script}", f"uv run --group dev python3 {script}"):
            kind, message = self.decide(command)
            self.assertEqual(kind, "deny", command)
            self.assertIn("std/io.charmi", message)
        # a repository file given on the command line is as good as a literal
        self.write(script, "import sys\nopen(sys.argv[1], 'w').write('x')\n")
        self.assertEqual(self.decide(f"python3 {script} std/io.charmi")[0], "deny")
        self.assertEqual(self.decide(f"python3 {script} std/io.charmi # x-ok: no tool")[0], "marker")

    def test_script_files_that_only_read_write_elsewhere_or_are_tracked_pass(self):
        script = os.path.join(self.top, "read.py")
        self.write(script, "print(open('std/io.charmi').read())\n")
        self.assertEqual(self.decide(f"python3 {script}")[0], "")
        self.write(script, f"open({self.outside!r}, 'w').write('x')\n")
        self.assertEqual(self.decide(f"python3 {script}")[0], "")
        tracked = os.path.join(self.repo, "tool.py")
        self.write(tracked, "open('std/io.charmi', 'w').write('x')\n")
        subprocess.run(["git", "-C", self.repo, "add", "tool.py"], check=True, capture_output=True)
        self.assertEqual(self.decide("python3 tool.py")[0], "")

    def test_x_py_itself_is_not_inline_python(self):
        self.assertEqual(self.decide("./x py <<'EOF'\nsub('std/io.charmi', 'a', 'b')\nEOF")[0], "")

    def test_nothing_is_refused_while_the_worktree_has_no_replacement(self):
        self.set_x(X_WITHOUT)
        self.assertEqual(self.decide("sed -i 's/a/b/' std/io.charmi")[0], "")
        self.assertEqual(self.decide("python3 - <<'EOF'\nopen('std/io.charmi','w').write('')\nEOF")[0], "")

    def test_the_marker_lets_a_command_through_and_is_logged(self):
        kind, message = self.decide("sed -i 's/a/b/' std/io.charmi  # x-ok: regex across 40 generated lines")
        self.assertEqual(kind, "marker")
        self.assertIn("regex across 40 generated lines", message)

    def run_main(self, command, mode=None):
        payload = {"tool_name": "Bash", "tool_input": {"command": command}, "cwd": self.repo}
        env = {k: v for k, v in os.environ.items() if k != "CHARMI_SHELL_EDIT_HOOK"}
        if mode:
            env["CHARMI_SHELL_EDIT_HOOK"] = mode
        out = io.StringIO()
        with mock.patch.object(sys, "stdin", io.StringIO(json.dumps(payload))), \
                mock.patch.object(sys, "stdout", out), mock.patch.dict(os.environ, env, clear=True):
            code = hook.main()
        return code, out.getvalue()

    def test_main_prints_a_deny_decision_and_logs_it(self):
        code, out = self.run_main("sed -i 's/a/b/' std/io.charmi")
        self.assertEqual(code, 0)
        decision = json.loads(out)["hookSpecificOutput"]
        self.assertEqual(decision["hookEventName"], "PreToolUse")
        self.assertEqual(decision["permissionDecision"], "deny")
        self.assertIn("./x sub", decision["permissionDecisionReason"])
        with open(hook.LOG, encoding="utf-8") as f:
            self.assertIn(" DENIED ", f.read())

    def test_main_modes_and_unrelated_commands(self):
        self.assertEqual(self.run_main("ls -la"), (0, ""))
        self.assertEqual(self.run_main("sed -i 's/a/b/' std/io.charmi", mode="off"), (0, ""))
        _, out = self.run_main("sed -i 's/a/b/' std/io.charmi", mode="warn")
        warned = json.loads(out)["hookSpecificOutput"]
        self.assertNotIn("permissionDecision", warned)
        self.assertIn("./x sub", warned["additionalContext"])
        self.assertEqual(self.run_main("sed -i 's/a/b/' std/io.charmi # x-ok: reason"), (0, ""))


if __name__ == "__main__":
    unittest.main()
