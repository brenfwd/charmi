"""tools/release_local.py: environment scrubbing and host cgroup harness passthrough."""

import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
import release_local  # noqa: E402


class ReleaseLocalEnvTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()
        self.addCleanup(self.tmp.cleanup)
        self.runner = release_local.Runner(self.tmp.name, ROOT, "HEAD", {})

    def test_base_env_passes_through_no_slice_and_scrubs_build_vars(self):
        host_env = {
            "PATH": "/usr/bin:/bin",
            "CHARMI_X_NO_SLICE": "1",
            "CHARMI_LLVM_LTO": "1",
            "CHARMI_CI_JOBS": "8",
            "CHARMI_LLVM_CONFIG": "/custom/llvm-config",
            "GITHUB_ENV": "/stale/env",
            "RUNNER_TEMP": "/stale/tmp",
            "GH_TOKEN": "secret",
            "CC": "/custom/clang",
            "CXX": "/custom/clang++",
            "CFLAGS": "-O0",
            "LDFLAGS": "-static",
        }
        base = self.runner.base_env(host_env, "deadbeef")
        self.assertEqual(base.get("CHARMI_X_NO_SLICE"), "1")
        for scrubbed in ("CHARMI_LLVM_LTO", "CHARMI_CI_JOBS", "CHARMI_LLVM_CONFIG",
                         "GITHUB_ENV", "GH_TOKEN", "CC", "CXX", "CFLAGS", "LDFLAGS"):
            self.assertNotIn(scrubbed, base)
        self.assertEqual(base["RUNNER_TEMP"], self.runner.temp)
        self.assertEqual(base["GITHUB_SHA"], "deadbeef")

    def test_base_env_omits_no_slice_when_unset(self):
        base = self.runner.base_env({"PATH": "/usr/bin:/bin"}, "deadbeef")
        self.assertNotIn("CHARMI_X_NO_SLICE", base)

    def test_run_job_passes_no_slice_to_step_subprocess(self):
        out_path = os.path.join(self.tmp.name, "seen.txt")
        wf = {
            "jobs": {
                "probe": {
                    "steps": [{
                        "name": "record env",
                        "run": f'printf "%s|%s\\n" "${{CHARMI_X_NO_SLICE:-}}" "${{CHARMI_LLVM_LTO:-}}" > "{out_path}"',
                    }],
                },
            },
        }
        with mock.patch.object(self.runner, "sha", return_value="deadbeef"), \
                mock.patch.object(release_local, "github_token", return_value=""), \
                mock.patch.dict(os.environ, {"CHARMI_X_NO_SLICE": "1", "CHARMI_LLVM_LTO": "1"}):
            self.runner.run_job(wf, "probe", {}, {}, 0, 10)
        with open(out_path, encoding="utf-8") as f:
            self.assertEqual(f.read().strip(), "1|")


if __name__ == "__main__":
    unittest.main()
