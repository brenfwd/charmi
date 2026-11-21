"""tools/xcli/scope.py: the idempotent charmi.slice entry (a fake /proc/self/cgroup and a fake systemd-run)."""

import os
import subprocess
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
from tests.charmc import wasm_build  # noqa: E402
from xcli import scope  # noqa: E402

OUTSIDE = "0::/user.slice/user-1000.slice/session-1.scope\n"
INSIDE = "0::/user.slice/user-1000.slice/charmi.slice/run-1.scope\n"


@unittest.skipUnless(sys.platform.startswith("linux"), "the memory scope is systemd's: a no-op off Linux")
class ScopeTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.bindir = os.path.join(self.tmp.name, "bin")
        os.makedirs(self.bindir)

    def fake_systemd_run(self, exit_code: int) -> None:
        path = os.path.join(self.bindir, "systemd-run")
        with open(path, "w", encoding="utf-8") as f:
            f.write(f"#!/bin/sh\nexit {exit_code}\n")
        os.chmod(path, 0o755)

    def env(self, cgroup: str, **extra):
        path = os.path.join(self.tmp.name, "cgroup")
        with open(path, "w", encoding="utf-8") as f:
            f.write(cgroup)
        base = {"CHARMI_CGROUP_FILE": path, "PATH": self.bindir, "CHARMI_X_NO_SLICE": ""}
        return mock.patch.dict(os.environ, {**base, **extra}, clear=False)

    def test_outside_the_slice_the_prefix_is_systemd_run(self):
        self.fake_systemd_run(0)
        with self.env(OUTSIDE):
            prefix = scope.scope_prefix()
        self.assertEqual(prefix[0], "systemd-run")
        self.assertIn("--slice=charmi.slice", prefix)
        self.assertIn("MemoryMax=8G", prefix)
        self.assertEqual(prefix[-1], "--")

    def test_inside_the_slice_there_is_no_prefix_unless_nested(self):
        self.fake_systemd_run(0)
        with self.env(INSIDE):
            self.assertEqual(scope.scope_prefix(), [])
            self.assertNotEqual(scope.scope_prefix(nested=True), [])

    def test_a_scope_that_cannot_start_warns_and_runs_uncapped(self):
        self.fake_systemd_run(1)
        with self.env(OUTSIDE), mock.patch("sys.stderr") as err:
            self.assertEqual(scope.scope_prefix(), [])
        written = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("WITHOUT the 8G memory cap", written)

    def test_no_systemd_run_is_silent(self):
        with self.env(OUTSIDE), mock.patch("sys.stderr") as err:
            self.assertEqual(scope.scope_prefix(), [])
        err.write.assert_not_called()

    def test_enter_re_execs_x_with_the_same_arguments(self):
        self.fake_systemd_run(0)
        with self.env(OUTSIDE), mock.patch("os.execvp") as execvp:
            scope.enter("test", ["tests.unit.test_x", "-k", "a b"])
        prog, argv = execvp.call_args.args
        self.assertEqual(prog, "systemd-run")
        self.assertEqual(argv[-5:], [os.path.join(scope.ROOT, "x"), "test", "tests.unit.test_x", "-k", "a b"])

    def test_enter_does_nothing_inside_the_slice_or_with_the_opt_out(self):
        self.fake_systemd_run(0)
        with self.env(INSIDE), mock.patch("os.execvp") as execvp:
            scope.enter("check", [])
        execvp.assert_not_called()
        with self.env(OUTSIDE, CHARMI_X_NO_SLICE="1"), mock.patch("os.execvp") as execvp:
            scope.enter("check", [])
        execvp.assert_not_called()

    def test_prefix_honors_no_slice_even_when_nested(self):
        self.fake_systemd_run(0)
        with self.env(OUTSIDE, CHARMI_X_NO_SLICE="1"):
            self.assertEqual(scope.scope_prefix(), [])
            self.assertEqual(scope.scope_prefix(nested=True), [])

    def test_wasm_build_scope_honors_no_slice_and_probes_systemd_run(self):
        self.fake_systemd_run(0)
        with self.env(OUTSIDE), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHARMI_BOOTSTRAP_SCOPE", None)
            prefix = wasm_build.scope()
        self.assertEqual(prefix[0], "systemd-run")
        self.assertIn("--slice=charmi.slice", prefix)
        self.assertIn("MemoryMax=8G", prefix)

        with self.env(OUTSIDE, CHARMI_X_NO_SLICE="1"), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHARMI_BOOTSTRAP_SCOPE", None)
            self.assertEqual(wasm_build.scope(), [])

        with self.env(INSIDE), mock.patch.dict(os.environ, {}, clear=False):
            os.environ.pop("CHARMI_BOOTSTRAP_SCOPE", None)
            self.assertEqual(wasm_build.scope(), [])

        # Headless / GHA runner: systemd-run exists on PATH but cannot connect to a user bus.
        self.fake_systemd_run(1)
        with self.env(OUTSIDE), mock.patch.dict(os.environ, {}, clear=False), mock.patch("sys.stderr") as err:
            os.environ.pop("CHARMI_BOOTSTRAP_SCOPE", None)
            self.assertEqual(wasm_build.scope(), [])
        written = "".join(c.args[0] for c in err.write.call_args_list)
        self.assertIn("WITHOUT the 8G memory cap", written)

    def test_lane_scopes_get_a_low_weight_and_the_train_asks_for_more(self):
        self.fake_systemd_run(0)
        with self.env(OUTSIDE, CHARMI_CPU_WEIGHT="", CHARMI_IO_WEIGHT=""):
            prefix = scope.scope_prefix()
        self.assertIn("CPUWeight=" + scope.LANE_WEIGHT, prefix)
        self.assertIn("IOWeight=" + scope.LANE_WEIGHT, prefix)
        with self.env(OUTSIDE, CHARMI_CPU_WEIGHT="10000", CHARMI_IO_WEIGHT="10000"):  # the queue runner's stages
            prefix = scope.scope_prefix(nested=True)
        self.assertIn("CPUWeight=10000", prefix)
        self.assertIn("IOWeight=10000", prefix)
        with self.env(OUTSIDE, CHARMI_CPU_WEIGHT="0"), self.assertRaises(SystemExit):
            scope.slice_props()

    def test_the_shell_scope_has_the_same_weights(self):
        self.fake_systemd_run(0)
        lib = os.path.join(ROOT, "tools", "coord", "lib.sh")
        for env, want in (({}, "CPUWeight=100 -p IOWeight=100"),
                          ({"CHARMI_CPU_WEIGHT": "10000", "CHARMI_IO_WEIGHT": "10000"}, "CPUWeight=10000 -p IOWeight=10000")):
            with self.env(OUTSIDE, **{"CHARMI_CPU_WEIGHT": "", "CHARMI_IO_WEIGHT": "", **env}):
                done = subprocess.run(["/bin/sh", "-c", f'PATH="$PATH:/usr/bin:/bin"; . "{lib}"; charmi_scope; echo "$SCOPE"'],
                                      capture_output=True, text=True, check=True, timeout=60)
            self.assertIn(want, done.stdout)

    def test_wasm_build_explicit_bootstrap_scope_wins(self):
        self.fake_systemd_run(0)
        with self.env(OUTSIDE, CHARMI_BOOTSTRAP_SCOPE=""):
            self.assertEqual(wasm_build.scope(), [])
        with self.env(OUTSIDE, CHARMI_X_NO_SLICE="1", CHARMI_BOOTSTRAP_SCOPE="custom --flag"):
            self.assertEqual(wasm_build.scope(), ["custom", "--flag"])


if __name__ == "__main__":
    unittest.main()
