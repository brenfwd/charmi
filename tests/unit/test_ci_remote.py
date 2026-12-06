"""./ci.sh --remote: a remote run's output split back into the stages' logs and rows, and the
fallback to running a stage here when the remote did not run it."""

from __future__ import annotations

import os
import subprocess
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

REMOTE_OUT = """ci-remote: abc pushed to mac in 1 s
ci-remote: ran abc on mac (Darwin arm64, 14 CPUs, load 1.0)
ci.sh: ONLY the stages game_server performance
==== ci.sh: game_server (55 s, exit 0) ====
ok game_server
==== ci.sh: game server load (0 s, exit 0) ====
SKIP (not affected by the change against HEAD)
==== ci.sh: performance (serial) (158 s, exit 1) ====
FAIL     test_std_thread_sync: 1 performance test (2.5s)

ci.sh stage                result  seconds
  game_server                PASS    55
ci-remote: exit 1 (300 s)
"""


def ci_function(name: str) -> str:
    with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
        text = f.read()
    start = text.index(f"\n{name}() {{\n") + 1
    return text[start:text.index("\n}\n", start) + 3]


class RemoteStageTests(unittest.TestCase):
    def run_stage(self, name: str, label: str, out: str | None) -> tuple[int, str, dict[str, str]]:
        with tempfile.TemporaryDirectory() as logs:
            os.mkdir(os.path.join(logs, "remote"))
            if out is not None:
                with open(os.path.join(logs, "remote", "out"), "w", encoding="utf-8") as f:
                    f.write(out)
                with open(os.path.join(logs, "remote", "status"), "w", encoding="utf-8") as f:
                    f.write("ran\n" if "ci-remote: exit" in out else "failed: cannot reach mac\n")
            open(os.path.join(logs, "remote", "done"), "w").close()
            script = (ci_function("remote_stage") + f'logs={logs}; remote_host=mac; CHARMI_CI_REMOTE_TIMEOUT=10\n'
                      f'remote_stage {name} "{label}" sh -c "echo ran here; exit 7"\n')
            p = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60)
            files = {}
            for n in os.listdir(logs):
                if os.path.isfile(os.path.join(logs, n)):
                    with open(os.path.join(logs, n), encoding="utf-8") as f:
                        files[n] = f.read().strip()
            return p.returncode, p.stdout, files

    def test_a_remote_stage_has_its_own_log_status_and_seconds(self) -> None:
        rc, log, files = self.run_stage("performance", "performance (serial)", REMOTE_OUT)
        self.assertEqual(rc, 1)
        self.assertIn("FAIL     test_std_thread_sync", log)
        self.assertNotIn("ci.sh stage", log)  # the remote's table is not part of the stage's log
        self.assertEqual(files["performance.rsecs"], "158")
        self.assertEqual(files["performance.where"], "@mac")
        rc, log, files = self.run_stage("game_server", "game_server", REMOTE_OUT)
        self.assertEqual((rc, files["game_server.rsecs"]), (0, "55"))
        self.assertIn("ok game_server", log)
        self.assertNotIn("SKIP", log)  # `game server load` is another stage

    def test_a_stage_the_remote_did_not_run_runs_here(self) -> None:
        for out in (None, "ci-remote: REFUSED mac is on battery (40%)\n", REMOTE_OUT):
            for name, label in (("examples", "examples"), ("game_server_load", "game server load")):
                rc, log, files = self.run_stage(name, label, out)
                self.assertEqual(rc, 7, out)
                self.assertIn("did not run this stage", log)
                self.assertIn("ran here", log)
                self.assertNotIn(f"{name}.rsecs", files)
                self.assertIn("did not run it", files[f"{name}.where"])


class UnreachableRemoteTests(unittest.TestCase):
    def test_an_unreachable_host_runs_the_stage_here(self) -> None:
        # tools/ci_remote.sh against a host ssh cannot reach (a lent Mac taken back): the driver ends at once with
        # `done` and a failed status, and the stage then runs here instead of failing or stopping the run.
        with tempfile.TemporaryDirectory() as tmp:
            bindir = os.path.join(tmp, "bin")
            os.mkdir(bindir)
            fake_ssh = os.path.join(bindir, "ssh")
            with open(fake_ssh, "w", encoding="utf-8") as f:
                f.write("#!/bin/sh\necho 'ssh: connect to host mac port 22: No route to host' >&2\nexit 255\n")
            os.chmod(fake_ssh, 0o755)
            logs = os.path.join(tmp, "logs")
            os.mkdir(logs)
            env = {**os.environ, "PATH": bindir + os.pathsep + os.environ["PATH"]}
            driver = subprocess.run(["sh", os.path.join(ROOT, "tools", "ci_remote.sh"), "mac", "performance",
                                     os.path.join(logs, "remote")], capture_output=True, text=True, timeout=60,
                                    env=env)
            self.assertEqual(driver.returncode, 0, driver.stderr)
            self.assertTrue(os.path.exists(os.path.join(logs, "remote", "done")))
            with open(os.path.join(logs, "remote", "status"), encoding="utf-8") as f:
                self.assertIn("failed: cannot reach mac (ssh: connect to host mac", f.read())
            script = (ci_function("remote_stage") + f'logs={logs}; remote_host=mac; CHARMI_CI_REMOTE_TIMEOUT=10\n'
                      'remote_stage performance "performance (serial)" sh -c "echo ran here; exit 0"\n')
            p = subprocess.run(["sh", "-c", script], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0)
            self.assertIn("did not run this stage (failed: cannot reach mac", p.stdout)
            self.assertIn("ran here", p.stdout)


class RemoteOptionTests(unittest.TestCase):
    def test_option_and_variable(self) -> None:
        with open(os.path.join(ROOT, "ci.sh"), encoding="utf-8") as f:
            text = f.read()
        start = text.index('quick=""; charmc_only=""')
        end = text.index("\ndone\n", start) + len("\ndone\n")
        script = text[start:end] + 'echo "remote=$remote rest=$*"\n'
        run = lambda env, *args: subprocess.run(  # noqa: E731
            ["sh", "-c", script, "ci.sh", *args], capture_output=True, text=True, timeout=30, cwd=ROOT,
            env={**os.environ, **env}).stdout.strip()
        self.assertEqual(run({}, "--remote=mac:examples,performance", "-k", "x"),
                         "remote=mac:examples,performance rest=-k x")
        self.assertEqual(run({"CHARMI_CI_REMOTE": "mac:lsp"}, "-v"), "remote=mac:lsp rest=-v")
        self.assertEqual(run({"CHARMI_CI_REMOTE": "mac:lsp"}, "--remote=", "-v"), "remote= rest=-v")


if __name__ == "__main__":
    unittest.main()
