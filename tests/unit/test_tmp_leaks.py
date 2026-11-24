"""Tests must not leave files in /tmp (a RAM-backed tmpfs): every unit-test process gets a private temp dir."""

import os
import tempfile
import unittest


class PrivateTmpTests(unittest.TestCase):
    def test_tempfile_lands_in_the_per_run_dir(self):
        with tempfile.TemporaryDirectory() as d:
            root = os.environ.get("CHARMI_TMP_ROOT") or os.path.join(os.path.expanduser("~"), ".cache", "charmi-tmp")
            self.assertEqual(os.path.realpath(tempfile.gettempdir()), os.path.realpath(os.environ["TMPDIR"]))
            self.assertTrue(os.path.realpath(d).startswith(os.path.realpath(root) + os.sep))


class StaleTmpTests(unittest.TestCase):
    def test_a_live_runs_dir_is_kept_a_dead_runs_removed(self):
        # The sweep of dead runs' dirs once tested /proc/PID, which macOS lacks: every concurrent run's dir was removed
        import subprocess, sys
        sys.path.insert(0, os.path.join(os.path.dirname(__file__), ".."))
        import compiler
        dead = subprocess.Popen([sys.executable, "-c", "pass"])
        dead.wait()
        with tempfile.TemporaryDirectory() as root:
            live_dir = os.path.join(root, f"sweep-{os.getpid()}-live")
            dead_dir = os.path.join(root, f"sweep-{dead.pid}-dead")
            os.makedirs(live_dir)
            os.makedirs(dead_dir)
            old = os.environ.get("CHARMI_TMP_ROOT")
            os.environ["CHARMI_TMP_ROOT"] = root
            try:
                compiler.private_tmpdir("sweep-")
            finally:
                if old is None:
                    os.environ.pop("CHARMI_TMP_ROOT")
                else:
                    os.environ["CHARMI_TMP_ROOT"] = old
            self.assertTrue(os.path.isdir(live_dir))
            self.assertFalse(os.path.exists(dead_dir))


class RunnerTmpTests(unittest.TestCase):
    def test_runners_set_a_private_tmpdir(self):
        import subprocess, sys
        code = ("import sys; sys.path.insert(0, 'tests'); import run_tests as rt, os, tempfile; "
                "rt.use_private_tmp('probe-'); print(tempfile.gettempdir()); print(os.environ['TMPDIR'])")
        env = {k: v for k, v in os.environ.items() if k not in ("CHARMI_PRIVATE_TMP", "TMPDIR")}
        out = subprocess.run([sys.executable, "-c", code], capture_output=True, text=True, env=env, check=True).stdout.split()
        self.assertEqual(out[0], out[1])
        self.assertIn("charmi-tmp", out[0])
