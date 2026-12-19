"""Regression tests for the tooling findings: the systemd-run fallback of tools/coord/lib.sh and preflight's fmt
output.  No wall-clock assertions.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for _p in (ROOT, os.path.join(ROOT, "tools"), os.path.join(ROOT, "tools", "coord")):
    if _p not in sys.path:
        sys.path.insert(0, _p)

import preflight  # noqa: E402

COORD = os.path.join(ROOT, "tools", "coord")
LIB_SH = os.path.join(COORD, "lib.sh")


def sh(script: str, env: dict[str, str] | None = None, cwd: str | None = None) -> subprocess.CompletedProcess[str]:
    return subprocess.run(["/bin/sh", "-c", script], capture_output=True, text=True, timeout=60, cwd=cwd,
                          env=dict(os.environ, **(env or {})))


class ScopeHelperTests(unittest.TestCase):
    """B5: one charmi_scope helper that falls back when systemd-run cannot start a scope."""

    def scope(self, shim: str | None, cgroup_text: str = "0::/user.slice/x\n", arg: str = "",
              mem: str = "") -> subprocess.CompletedProcess[str]:
        with tempfile.TemporaryDirectory() as d:
            bindir = os.path.join(d, "bin")
            os.makedirs(bindir)
            if shim is None:  # a PATH with the tools lib.sh needs, but no systemd-run
                for tool in ("uname", "grep"):
                    os.symlink(shutil.which(tool), os.path.join(bindir, tool))
            else:
                path = os.path.join(bindir, "systemd-run")
                with open(path, "w", encoding="utf-8") as f:
                    f.write(shim)
                os.chmod(path, 0o755)
            cgroup = os.path.join(d, "cgroup")
            with open(cgroup, "w", encoding="utf-8") as f:
                f.write(cgroup_text)
            env = {"CHARMI_CGROUP_FILE": cgroup, "PATH": bindir if shim is None else bindir + ":/usr/bin:/bin"}
            if mem:
                env["CHARMI_MEMORY_MAX"] = mem
            return sh(f'. "{LIB_SH}"; charmi_scope {arg}; echo "[$SCOPE]"', env=env)

    def test_missing_user_bus_falls_back_with_a_warning(self) -> None:
        p = self.scope("#!/bin/sh\necho 'Failed to connect to user scope bus' >&2\nexit 1\n")
        self.assertEqual(p.stdout.strip(), "[]")
        self.assertIn("WITHOUT the 8G memory cap", p.stderr)

    def test_working_systemd_run_gives_the_slice_prefix(self) -> None:
        p = self.scope("#!/bin/sh\nexit 0\n")
        self.assertTrue(p.stdout.startswith("[systemd-run --user --scope -q --slice=charmi.slice"), p.stdout)
        self.assertIn("MemoryMax=8G", p.stdout)
        self.assertEqual(p.stderr, "")

    def test_a_raised_cap_for_lto_links_gets_its_own_scope(self) -> None:
        in_slice = "0::/user.slice/charmi.slice/run-1.scope\n"
        p = self.scope("#!/bin/sh\nexit 0\n", in_slice, mem="14G")
        self.assertIn("MemoryMax=14G", p.stdout)
        refused = self.scope("#!/bin/sh\nexit 0\n", mem="64G")
        self.assertIn("not one of", refused.stderr)

    def test_already_in_the_slice_needs_no_scope_unless_nested(self) -> None:
        in_slice = "0::/user.slice/charmi.slice/run-1.scope\n"
        self.assertEqual(self.scope("#!/bin/sh\nexit 0\n", in_slice).stdout.strip(), "[]")
        self.assertIn("systemd-run", self.scope("#!/bin/sh\nexit 0\n", in_slice, "nested").stdout)

    def test_no_systemd_run_is_silent(self) -> None:
        p = self.scope(None)
        self.assertEqual((p.stdout.strip(), p.stderr), ("[]", ""))

    def test_every_script_uses_the_helper(self) -> None:
        for rel in (os.path.join("tools", "coord", n) for n in
                    ("regen.sh",)):
            with open(os.path.join(ROOT, rel), encoding="utf-8") as f:
                text = f.read()
            self.assertNotIn("--slice=charmi.slice", text, rel)
            self.assertIn("charmi_scope", text, rel)


class PreflightFmtOutputTests(unittest.TestCase):
    def test_skipped_files_are_left_out_and_errors_kept(self) -> None:
        text = ("skipped tests/reject/a.charmi\nerror: tests/reject/b.charmi not formatted: it has syntax errors\n"
                "skipped tests/reject/c.charmi\n2 of 9 files would be reformatted\n")
        self.assertEqual(preflight.without_skipped_lines(text),
                         "error: tests/reject/b.charmi not formatted: it has syntax errors\n"
                         "2 of 9 files would be reformatted\n")


if __name__ == "__main__":
    unittest.main()
