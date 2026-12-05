"""./x remote (tools/xcli/remote.py): lane path mapping, the machost health decision, which commands may run
remotely, and the fallback to a local run."""

from __future__ import annotations

import io
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

from xcli import remote  # noqa: E402

_TMP = tempfile.TemporaryDirectory()
remote.BUILD_FAIL_CACHE = os.path.join(_TMP.name, "build-failed.json")  # tests never touch the real cache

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
    @unittest.skipUnless(os.path.exists(os.path.join(ROOT, ".git")), "needs a git checkout (an offload copy has none)")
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
        self.assertIn("+HEAD:refs/lanes/p8", cmd)
        self.assertIn(f"+refs/remotes/origin/{remote.TRUNK}:refs/lanes/p8-trunk", cmd)

    def test_setup_script_checks_out_head_and_keeps_the_files(self):
        script = remote.git_setup_script("p8", "abc123")
        self.assertIn("cd ~/charmi-ci/offload/p8", script)
        self.assertIn("git update-ref refs/heads/offload abc123", script)
        self.assertIn("git reset -q", script)  # mixed: the rsynced working tree stays
        self.assertNotIn("--hard", script)
        self.assertIn(f"refs/remotes/origin/{remote.TRUNK}", script)  # ci.sh's merge-base against the trunk
        self.assertIn("refs/lanes/p8-trunk", script)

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
            sh(f"git push -q {home}/{remote.MIRROR} +HEAD:refs/lanes/l +HEAD:refs/lanes/l-trunk", src)
            # Rebase / amend (non-fast-forward) must still push cleanly with `+` refspecs
            sh("echo 1b > f && git commit -qam c2 --amend", src)
            sh(f"git push -q {home}/{remote.MIRROR} +HEAD:refs/lanes/l +HEAD:refs/lanes/l-trunk", src)
            head = sh("git rev-parse HEAD", src)
            lane = os.path.join(home, remote.remote_dir("l"))
            sh("echo 2 > f && echo new > g", lane)  # the rsynced working tree: one modified, one new file
            subprocess.run(["bash", "-s"], input=remote.git_setup_script("l", head), text=True, check=True,
                           env={**os.environ, "HOME": home})
            self.assertEqual(sh("git ls-files", lane), "f")
            self.assertEqual(sh("git status --porcelain", lane), "M f\n?? g")
            self.assertEqual(sh("git log --format=%s", lane), "c2")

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


class TryStdinTests(unittest.TestCase):
    def staged(self, command: list[str], source: str) -> tuple[list[str], str]:
        """stage_try_stdin over a fake stdin: (the command, what the staged file holds)."""
        with mock.patch.object(remote.sys, "stdin", io.StringIO(source)):
            out, path = remote.stage_try_stdin(command)
        self.assertIsNotNone(path)
        try:
            with open(path, encoding="utf-8") as f:
                return out, f.read()
        finally:
            os.unlink(path)

    def test_stdin_becomes_a_file_in_the_lane_dir(self):
        for command, mode in ((["try", "test"], ["test"]), (["try"], []), (["try", "check", "-"], ["check"])):
            out, body = self.staged(command, "test \"a\" { }\n")
            self.assertEqual(out[:1 + len(mode)], ["try", *mode])
            self.assertRegex(out[-1], r"^try-stdin-\d+\.charmi$")
            self.assertEqual(body, "test \"a\" { }\n")

    def test_flags_and_files_are_kept(self):
        out, _ = self.staged(["try", "run", "-t", "5"], "x")
        self.assertEqual(out[:2], ["try", "run"])
        self.assertEqual(out[3:], ["-t", "5"])
        self.assertEqual(remote.stage_try_stdin(["try", "test", "a.charmi"]), (["try", "test", "a.charmi"], None))
        self.assertEqual(remote.stage_try_stdin(["q", "test", "m"]), (["q", "test", "m"], None))

    def test_the_program_reaches_the_ssh_run(self):
        # fake ssh: the remote command line names the staged file, which exists (synced) until main returns
        seen = []

        def fake_offload(command, timeout_s, health):
            seen.append((command, os.path.exists(os.path.join(ROOT, command[-1]))))
            return 0

        with mock.patch.object(remote.sys, "stdin", io.StringIO("src")), mock.patch.object(remote, "offload", fake_offload), \
                mock.patch.object(remote, "read_health", return_value=HEALTHY):
            self.assertEqual(remote.main("remote", ["try", "test"]), 0)
        self.assertEqual(seen[0][0][:2], ["try", "test"])
        self.assertTrue(seen[0][1])
        self.assertFalse(os.path.exists(os.path.join(ROOT, seen[0][0][-1])))


class TryNoTestsTests(unittest.TestCase):
    def run_try(self, mode: str, code: int, text: str) -> int:
        from xcli import run
        args = mock.Mock(file="p.charmi", mode=mode, t=5, flags=[], after="")
        done = mock.Mock(returncode=code, stdout=text, stderr="")
        with mock.patch.object(run.subprocess, "run", return_value=done), \
                mock.patch.object(run, "pick_compiler", return_value=("/c/charmc", False)), \
                mock.patch.object(run.os, "makedirs"), mock.patch("builtins.print"):
            return run.cmd_try(args)

    def test_no_tests_is_an_error_for_try_test(self):
        self.assertEqual(self.run_try("test", 0, "no tests found\n"), 1)
        self.assertEqual(self.run_try("test", 0, "1 passed\n"), 0)
        self.assertEqual(self.run_try("check", 0, "no tests found\n"), 0)


class DefaultOffloadTests(unittest.TestCase):
    """`./x test` offloads on its own (maybe_offload) and falls back quietly; ssh is faked."""

    LINE = "machost: batt 87% load {load} cores 14"
    GROUPS = {"std": ["std.mem"]}

    def setUp(self):
        import tempfile
        tmp = tempfile.TemporaryDirectory()
        self.addCleanup(tmp.cleanup)
        patches = [mock.patch.object(remote, "PROBE_CACHE", os.path.join(tmp.name, "probe.json")),
                   mock.patch.dict(os.environ, {}, clear=False),
                   mock.patch.object(remote, "local_load_per_core", return_value=0.1)]
        for p in patches:
            p.start()
            self.addCleanup(p.stop)
        os.environ.pop(remote.OFFLOAD_ENV, None)

    def fake_ssh(self, stdout="", returncode=0, raises=None):
        done = mock.Mock(stdout=stdout, returncode=returncode)
        return mock.patch.object(remote.subprocess, "run", side_effect=raises, return_value=done)

    def run_offload(self, line, argv=("std.mem",), groups=None, ran=(True, 0), sync=True):
        groups = self.GROUPS if groups is None else groups
        with mock.patch.object(remote, "probe", return_value=line), \
                mock.patch.object(remote, "sync", return_value=sync), \
                mock.patch.object(remote, "run_remote", return_value=ran) as run, \
                mock.patch("builtins.print") as out:
            code = remote.maybe_offload(list(argv), groups)
        return code, run, out

    def test_reachable_runs_remotely_with_the_exit_code(self):
        code, run, _ = self.run_offload(self.LINE.format(load=1.0), ran=(True, 3))
        self.assertEqual(code, 3)
        self.assertEqual(run.call_args.args[1], ["test", "std.mem"])

    def test_unreachable_is_one_quiet_line_and_local(self):
        code, run, out = self.run_offload(None)
        self.assertIsNone(code)
        run.assert_not_called()
        self.assertEqual(out.call_count, 1)
        self.assertIn("machost unavailable, running locally", out.call_args.args[0])

    def test_probe_of_an_unreachable_host_returns_none_and_is_cached(self):
        with self.fake_ssh(returncode=255) as run:
            self.assertIsNone(remote.probe(now=100.0))
            self.assertIsNone(remote.probe(now=130.0))
        self.assertEqual(run.call_count, 1)
        self.assertIn(f"ConnectTimeout={remote.PROBE_CONNECT_S}", run.call_args.args[0])
        with self.fake_ssh(stdout=self.LINE.format(load=1.0)) as run:
            self.assertIn("batt 87%", remote.probe(now=200.0))  # the cache expired

    def test_probe_timeout_is_unreachable(self):
        with self.fake_ssh(raises=remote.subprocess.TimeoutExpired("ssh", 1)):
            self.assertIsNone(remote.probe(now=1.0))

    def test_on_battery_below_20_percent_stays_local(self):
        code, run, _ = self.run_offload(self.LINE.format(load=1.0).replace("87%", "15%"))
        self.assertIsNone(code)
        run.assert_not_called()

    def test_overloaded_machost_stays_local(self):
        code, run, _ = self.run_offload(self.LINE.format(load=28.0))  # 2.0 per core
        self.assertIsNone(code)
        run.assert_not_called()

    def test_idle_devhost_and_busy_machost_stays_local_silently(self):
        code, run, out = self.run_offload(self.LINE.format(load=10.0))  # 0.71 per core vs 0.1
        self.assertIsNone(code)
        out.assert_not_called()

    def test_both_busy_picks_the_less_loaded(self):
        self.assertTrue(remote.choose(self.LINE.format(load=7.0), 3.0)[0])  # 0.5 vs 3.0
        self.assertFalse(remote.choose(self.LINE.format(load=11.0), 0.2)[0])  # 0.79 vs 0.2

    def test_a_dropped_connection_reruns_locally_and_says_so(self):
        code, _, out = self.run_offload(self.LINE.format(load=1.0), ran=(False, 1))
        self.assertIsNone(code)
        self.assertEqual(os.environ[remote.OFFLOAD_ENV], "0")
        self.assertIn("running locally", out.call_args.args[0])

    def test_a_dropped_stream_is_not_a_result(self):
        proc = mock.MagicMock()
        proc.stdout = iter(["offload: started\n", "partial\n"])
        with mock.patch.object(remote.subprocess, "Popen", return_value=proc), mock.patch("builtins.print"):
            self.assertFalse(remote.run_remote("lane", ["test", "m"], 60)[0])

    def test_opt_outs(self):
        line = self.LINE.format(load=1.0)
        code, run, _ = self.run_offload(line, argv=("--local", "std.mem"))
        self.assertIsNone(code)
        os.environ[remote.OFFLOAD_ENV] = "0"
        self.assertIsNone(self.run_offload(line)[0])
        os.environ.pop(remote.OFFLOAD_ENV)
        run.assert_not_called()

    def test_remote_flag_errors_when_unavailable(self):
        code, run, _ = self.run_offload(None, argv=("--remote", "std.mem"))
        self.assertEqual(code, 2)
        code, run, _ = self.run_offload(self.LINE.format(load=28.0), argv=("--remote", "std.mem"))
        self.assertEqual(code, 0)  # forced: an overloaded but usable machost still runs it

    def test_local_only_targets(self):
        for groups in ({}, {"charmc": ["charmc/src/x.charmi"]}, {"unittest": ["tests.lsp.test_x"]},
                       {"unittest": ["tests.unit.test_llvm_libc_bump"]}, {"unittest": ["tests.unit.test_gate"]}):
            self.assertTrue(remote.local_only(groups), groups)
            code, run, _ = self.run_offload(self.LINE.format(load=1.0), groups=groups)
            self.assertIsNone(code)
        self.assertFalse(remote.local_only({"std": ["std.mem"], "corpus": ["run/x.charmi"]}))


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


class BuildBrokenTests(unittest.TestCase):
    def test_refused_build_line_counts_as_build_failure(self):
        line = "offload: REFUSED the charmc build failed on machost: 404 seed-00dc28a9d1aa/charmc.wasm.gz"
        self.assertTrue(remote.BUILD_FAILED.match(line))

    def test_failed_build_is_remembered_and_skips_remote(self):
        with tempfile.TemporaryDirectory() as tmp:
            cache = os.path.join(tmp, "failed.json")
            self.assertFalse(remote.build_known_broken(cache))
            remote.remember_build_broken(cache)
            self.assertTrue(remote.build_known_broken(cache))
            with mock.patch.object(remote, "build_key", return_value="other-pin"):
                self.assertFalse(remote.build_known_broken(cache))

    def test_maybe_offload_runs_locally_at_once_when_build_known_broken(self):
        with mock.patch.object(remote, "build_known_broken", return_value=True), \
                mock.patch.object(remote, "probe") as probe, mock.patch.object(remote, "sync") as sync, \
                mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop(remote.OFFLOAD_ENV, None)
            self.assertIsNone(remote.maybe_offload(["std.json"], {"std": ["std.json"]}))
        probe.assert_not_called()
        sync.assert_not_called()
