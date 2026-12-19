"""Unit tests for the workflow and DX tooling (`./x`, `tools/preflight.py`, `tools/doctor.py`, the corpus cache
smoke).  No compiler builds and no wall-clock timing assertions.
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import time
import unittest
import unittest.mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tools", "coord"), os.path.join(ROOT, "tests")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import doctor  # noqa: E402
import preflight  # noqa: E402
import run_tests  # noqa: E402


def _git_init(repo: str) -> None:
    subprocess.run(["git", "init", "-q", "-b", "master"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.email", "test@example.com"], cwd=repo, check=True)
    subprocess.run(["git", "config", "user.name", "Test"], cwd=repo, check=True)


def _write(path: str, content: str, executable: bool = False) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(content)
    if executable:
        os.chmod(path, 0o755)


class XWrapperTests(unittest.TestCase):
    def test_help_and_run_path(self) -> None:
        x_bin = os.path.join(ROOT, "x")
        p = subprocess.run([x_bin, "--help"], capture_output=True, text=True, timeout=30)
        self.assertEqual(p.returncode, 0, p.stderr)
        for subcmd in ("check", "build", "fmt", "test", "preflight", "bootstrap", "doctor", "grep", "changed"):
            self.assertIn(f"./x {subcmd}", p.stdout)

        env = dict(os.environ, CHARMI_X_NO_SLICE="1")
        r = subprocess.run([x_bin, "run", "--", "sh", "-c", "printf '%s' \"$PATH\""],
                           env=env, capture_output=True, text=True, timeout=30)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(".local/bin", r.stdout)


class PreflightTests(unittest.TestCase):
    def setUp(self) -> None:  # lint runs real unittest subprocesses on the real tree: tested in test_xlint
        patcher = unittest.mock.patch.object(preflight.lint, "run_lint", return_value=0)
        patcher.start()
        self.addCleanup(patcher.stop)

    def test_tracked_scratch_fails_while_untracked_passes(self) -> None:
        with tempfile.TemporaryDirectory() as repo:
            _git_init(repo)
            _write(os.path.join(repo, ".gitignore"), "scratch/\n")
            _write(os.path.join(repo, "README.md"), "hi\n")
            subprocess.run(["git", "add", ".gitignore", "README.md"], cwd=repo, check=True)
            subprocess.run(["git", "commit", "-qm", "init"], cwd=repo, check=True)

            # Untracked scratch file is allowed
            _write(os.path.join(repo, "scratch", "notes.md"), "local scratch\n")
            self.assertEqual(preflight.run_preflight(repo, skip_fmt=True, quiet=True), 0)

            # Force-tracked scratch file fails immediately
            subprocess.run(["git", "add", "-f", "scratch/notes.md"], cwd=repo, check=True)
            self.assertEqual(preflight.run_preflight(repo, skip_fmt=True, quiet=True), 1)


class DoctorTmpSweepTests(unittest.TestCase):
    def test_clean_stale_tmp_respects_age_and_open_fds(self) -> None:
        with tempfile.TemporaryDirectory() as tmp_root:
            stale_dir = os.path.join(tmp_root, "charmi-ci.stale1")
            fresh_dir = os.path.join(tmp_root, "charmi-ci.fresh1")
            active_dir = os.path.join(tmp_root, "charmi-ci.active1")
            for d in (stale_dir, fresh_dir, active_dir):
                _write(os.path.join(d, "stage.log"), "hello\n")

            old_ts = time.time() - 7200  # 2 hours ago
            for d in (stale_dir, active_dir):
                os.utime(os.path.join(d, "stage.log"), (old_ts, old_ts))
                os.utime(d, (old_ts, old_ts))

            fd = os.open(os.path.join(active_dir, "stage.log"), os.O_RDONLY)
            try:
                res = doctor.clean_stale_tmp(tmp_root=tmp_root, min_age_minutes=60.0, dry_run=False)
            finally:
                os.close(fd)

            self.assertEqual(res["removed"], [stale_dir])
            self.assertFalse(os.path.exists(stale_dir))
            self.assertTrue(os.path.exists(fresh_dir))
            if os.path.isdir("/proc"):
                self.assertIn(active_dir, res["skipped_active"])
                self.assertTrue(os.path.exists(active_dir))


class CacheSmokeTests(unittest.TestCase):
    def test_select_cache_smoke_is_deterministic_and_balanced(self) -> None:
        all_cases = run_tests.discover(run_tests.TESTS_DIR)
        sample1 = run_tests.select_cache_smoke(all_cases)
        sample2 = run_tests.select_cache_smoke(all_cases)
        self.assertEqual([c.name for c in sample1], [c.name for c in sample2])
        self.assertGreaterEqual(len(sample1), 24)
        self.assertLessEqual(len(sample1), 32)
        kinds = {c.kind for c in sample1}
        self.assertEqual(kinds, {"run", "reject", "test"})
        self.assertTrue(any(c.kind == "run" and not c.multi for c in sample1))
        self.assertTrue(any(c.multi for c in sample1))


if __name__ == "__main__":
    unittest.main()
