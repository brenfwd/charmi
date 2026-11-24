"""./x remote (tools/xcli/remote.py): lane path mapping, the machost health decision, which commands may run
remotely, and the fallback to a local run."""

from __future__ import annotations

import os
import sys
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from xcli import remote  # noqa: E402

HEALTHY = "machost: batt 87% discharging -9.0 W (Battery Power) load 1.2 mem free 60% disk 90% charmi procs 0"


class LaneTests(unittest.TestCase):
    def test_lane_name_strips_prefix(self):
        self.assertEqual(remote.lane_name("/w/charmi-machost-offload"), "machost-offload")
        self.assertEqual(remote.lane_name("/w/charmi"), "charmi")

    def test_lane_name_is_path_safe(self):
        self.assertEqual(remote.lane_name("/w/charmi-a b/../c$d"), "c-d")
        self.assertNotIn("/", remote.lane_name("/w/charmi-x"))

    def test_remote_dir_is_under_offload(self):
        self.assertEqual(remote.remote_dir("p8"), "charmi-ci/offload/p8")


class SyncTests(unittest.TestCase):
    def test_tracked_files_the_gitignore_matches_are_synced(self):
        # charmc embeds charmc/testdata/irwriter/*.ll, which .gitignore's `*.ll` matches: without them the remote
        # build of charmc fails (C0201)
        extra = remote.tracked_files(ROOT).split(b"\0")
        self.assertIn(b"charmc/testdata/irwriter/basic.ll", extra)

    def test_files_a_gitignore_negation_takes_back_are_synced(self):
        # `.claude/*` then `!.claude/hooks`: rsync's .gitignore filter drops .claude/ whole (tests/unit/test_hooks_common
        # imports the hooks), and `/charmc/embedded-std/*` then `!.../.keep` drops the directory charmc embeds
        extra = remote.tracked_files(ROOT).split(b"\0")
        self.assertIn(b".claude/hooks/hook_common.py", extra)
        self.assertIn(b"charmc/embedded-std/.keep", extra)


class GitSyncTests(unittest.TestCase):
    """The remote copy is a git work tree at the lane's HEAD (git ls-files/diff/log work there)."""

    def test_push_sends_head_and_trunk_to_the_mirror(self):
        cmd = remote.mirror_push_cmd("p8")
        self.assertEqual(cmd[cmd.index("push") + 2], f"machost:{remote.MIRROR}")
        self.assertIn("HEAD:refs/lanes/p8", cmd)
        self.assertIn(f"refs/remotes/origin/{remote.TRUNK}:refs/lanes/trunk", cmd)

    def test_setup_script_checks_out_head_and_keeps_the_files(self):
        script = remote.git_setup_script("p8", "abc123")
        self.assertIn("cd ~/charmi-ci/offload/p8", script)
        self.assertIn("git update-ref refs/heads/offload abc123", script)
        self.assertIn("git reset -q", script)  # mixed: the rsynced working tree stays
        self.assertNotIn("--hard", script)
        self.assertIn(f"refs/remotes/origin/{remote.TRUNK}", script)  # ci.sh's merge-base against the trunk

    def test_setup_script_makes_a_real_work_tree(self):
        # run the script locally, the mirror standing in for machost's: ls-files, status and log work
        import subprocess, tempfile
        with tempfile.TemporaryDirectory() as home:
            def sh(cmd, cwd=home):
                return subprocess.run(cmd, shell=True, cwd=cwd, capture_output=True, text=True, check=True,
                                      env={**os.environ, "HOME": home}).stdout.strip()
            sh(f"git init -q --bare {remote.MIRROR}")
            sh("mkdir -p src " + remote.remote_dir("l"))
            sh("git init -q -b main . && git config user.email a@b && git config user.name n && echo 1 > f && "
               "git add f && git commit -qm c", os.path.join(home, "src"))
            src = os.path.join(home, "src")
            sh(f"git push -q {home}/{remote.MIRROR} HEAD:refs/lanes/l HEAD:refs/lanes/trunk", src)
            head = sh("git rev-parse HEAD", src)
            lane = os.path.join(home, remote.remote_dir("l"))
            sh("echo 2 > f && echo new > g", lane)  # the rsynced working tree: one modified, one new file
            subprocess.run(["bash", "-s"], input=remote.git_setup_script("l", head), text=True, check=True,
                           env={**os.environ, "HOME": home})
            self.assertEqual(sh("git ls-files", lane), "f")
            self.assertEqual(sh("git status --porcelain", lane), "M f\n?? g")
            self.assertEqual(sh("git log --format=%s", lane), "c")

    def test_sync_fails_when_the_push_fails(self):
        ok = mock.Mock(returncode=0)
        bad = mock.Mock(returncode=1)
        with mock.patch.object(remote.subprocess, "run", side_effect=[ok, bad]) as run, \
                mock.patch.object(remote, "git_out", return_value="abc123"):
            self.assertFalse(remote.sync_git("p8"))
        self.assertEqual(run.call_count, 2)  # mirror init, push: no setup after a failed push

    def test_sync_runs_mirror_init_push_and_setup(self):
        ok = mock.Mock(returncode=0)
        with mock.patch.object(remote.subprocess, "run", return_value=ok) as run, \
                mock.patch.object(remote, "git_out", return_value="abc123"):
            self.assertTrue(remote.sync_git("p8"))
        self.assertEqual(run.call_count, 3)
        self.assertIn("git init -q --bare", run.call_args_list[0].args[0][-1])
        self.assertEqual(run.call_args_list[1].args[0][0], "git")
        self.assertIn(b"git reset -q", run.call_args_list[2].kwargs["input"])


class DecideTests(unittest.TestCase):
    def test_healthy(self):
        self.assertEqual(remote.decide(HEALTHY), (True, ""))

    def test_unreachable(self):
        for line in (None, "", "machost: UNREACHABLE"):
            self.assertFalse(remote.decide(line)[0])

    def test_low_battery(self):
        use, why = remote.decide(HEALTHY.replace("87%", "19%"))
        self.assertFalse(use)
        self.assertIn("19%", why)
        self.assertTrue(remote.decide(HEALTHY.replace("87%", "20%"))[0])

    def test_no_reading(self):
        self.assertFalse(remote.decide("machost: load 1")[0])


class AllowedTests(unittest.TestCase):
    def test_tests_only(self):
        for ok in (["q", "test", "std.json"], ["test", "-k", "x"], ["try", "run"]):
            self.assertTrue(remote.is_allowed(ok), ok)
        for bad in (["queue", "add", "b"], ["gate"], ["q", "dev"], ["run", "--", "./ci.sh"], ["land"], []):
            self.assertFalse(remote.is_allowed(bad), bad)


class OffloadTests(unittest.TestCase):
    def test_refuses_the_gate(self):
        with mock.patch.object(remote, "run_local") as local, mock.patch.object(remote, "sync") as sync:
            self.assertEqual(remote.offload(["queue", "add", "b"], 60, HEALTHY), 2)
        local.assert_not_called()
        sync.assert_not_called()

    def test_falls_back_when_unreachable(self):
        with mock.patch.object(remote, "run_local", return_value=7) as local, mock.patch.object(remote, "sync") as sync:
            self.assertEqual(remote.offload(["q", "test", "m"], 60, "machost: UNREACHABLE"), 7)
        local.assert_called_once_with(["q", "test", "m"])
        sync.assert_not_called()

    def test_falls_back_when_sync_fails(self):
        with mock.patch.object(remote, "sync", return_value=False), mock.patch.object(remote, "run_local", return_value=0) as local:
            self.assertEqual(remote.offload(["q", "test", "m"], 60, HEALTHY), 0)
        local.assert_called_once()

    def test_falls_back_when_host_refuses(self):
        with mock.patch.object(remote, "sync", return_value=True), \
                mock.patch.object(remote, "run_remote", return_value=(False, 3)), \
                mock.patch.object(remote, "run_local", return_value=0) as local:
            self.assertEqual(remote.offload(["q", "test", "m"], 60, HEALTHY), 0)
        local.assert_called_once()

    def test_remote_exit_code_is_the_result(self):
        with mock.patch.object(remote, "sync", return_value=True), \
                mock.patch.object(remote, "run_remote", return_value=(True, 1)), \
                mock.patch.object(remote, "run_local") as local:
            self.assertEqual(remote.offload(["q", "test", "m"], 60, HEALTHY), 1)
        local.assert_not_called()

    def remote_lines(self, lines: list[str]) -> tuple[bool, int]:
        """run_remote over a fake ssh that prints `lines`."""
        proc = mock.MagicMock()
        proc.stdout = iter(line + "\n" for line in lines)
        with mock.patch.object(remote.subprocess, "Popen", return_value=proc), mock.patch("builtins.print"):
            return remote.run_remote("lane", ["q", "test", "m"], 60)

    def test_a_build_failure_after_the_start_falls_back(self):
        lines = ["offload: started", "charmc-build: FAIL: bootstrap/wasm_bootstrap.sh exited with 1", "offload: exit 1"]
        self.assertEqual(self.remote_lines(lines), (False, 1))
        lines = ["offload: started", "wasm_bootstrap: stage 0 failed (the seed under wasmtime)", "offload: exit 1"]
        self.assertFalse(self.remote_lines(lines)[0])

    def test_a_refused_build_never_starts(self):
        self.assertFalse(self.remote_lines(["offload: building charmc", "offload: REFUSED the charmc build failed"])[0])

    def test_a_test_failure_is_the_result(self):
        lines = ["offload: started", "FAIL: test_x (tests.unit.test_y.T.test_x)", "offload: exit 1"]
        self.assertEqual(self.remote_lines(lines), (True, 1))


class HostEvictionTests(unittest.TestCase):
    def test_a_running_lane_is_never_evicted(self):
        # tools/machost_offload_host.sh with a zero cap: the idle lane goes, the one whose run is live stays (a lane
        # evicted mid-run lost its build/ and its run, 2026-11-24)
        import subprocess, tempfile
        with tempfile.TemporaryDirectory() as home:
            offload = os.path.join(home, "charmi-ci", "offload")
            for lane in ("idle", "busy"):
                os.makedirs(os.path.join(offload, lane))
                with open(os.path.join(offload, lane, "data"), "wb") as f:
                    f.write(b"x" * 65536)
                open(os.path.join(offload, lane, ".last-used"), "w").close()
            with open(os.path.join(offload, "busy", ".running"), "w") as f:
                f.write(str(os.getpid()))
            os.utime(os.path.join(offload, "busy", ".last-used"), (1, 1))  # the oldest
            fake = os.path.join(home, "bin")
            os.makedirs(fake)
            with open(os.path.join(fake, "uv"), "w") as f:
                f.write("#!/bin/sh\nexit 1\n")  # the charmc build fails: the script stops after the eviction
            os.chmod(os.path.join(fake, "uv"), 0o755)
            env = {**os.environ, "HOME": home, "PATH": fake + os.pathsep + os.environ["PATH"]}
            with open(remote.HOST_SCRIPT, "rb") as script:
                out = subprocess.run(["bash", "-s", "new", "60", "0", "q", "test", "m"], stdin=script, env=env,
                                     capture_output=True, text=True, timeout=60).stdout
            self.assertIn("offload: evicting " + os.path.join(offload, "idle"), out)
            self.assertFalse(os.path.exists(os.path.join(offload, "idle")))
            self.assertTrue(os.path.exists(os.path.join(offload, "busy", "data")), out)
            self.assertIn("offload: REFUSED", out)
            self.assertFalse(os.path.exists(os.path.join(offload, "new", ".running")))


if __name__ == "__main__":
    unittest.main()
