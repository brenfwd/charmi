"""Workspaces of many packages (phase 12m unit 2, D-2180..D-2183) from the outside: `-j`, `--keep-going` and the
work a command does (manifests read), counted and never timed.

    uv run python -m unittest tests.charmc.test_scale   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import unittest
from unittest import mock

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests.charmc.test_affected import AffectedTest  # noqa: E402

N = 12  # members of the generated workspace; the library packages chain: p000 <- p001 <- ...
GOOD = "pub fn main() void {}\n"
BAD = "pub fn main() void { let x: u8 = true }\n"


class ScaleTest(AffectedTest):
    def make_workspace(self, n: int = N) -> None:
        self.write("charmi.toml", '[workspace]\nmembers = ["pkgs/*"]\n')
        for i in range(n):
            deps = f'\n[dependencies]\np{i - 1:03d} = {{ path = "../p{i - 1:03d}" }}\n' if i else ""
            self.write(f"pkgs/p{i:03d}/charmi.toml", f'[package]\nname = "p{i:03d}"\n{deps}')
            self.write(f"pkgs/p{i:03d}/src/main.charmi", GOOD)

    def break_member(self, i: int) -> None:
        self.write(f"pkgs/p{i:03d}/src/main.charmi", BAD)


class ParallelTests(ScaleTest):
    def test_jobs_output_is_the_serial_output(self) -> None:
        self.make_workspace()
        serial = self.charmi("check")
        self.assertEqual(serial.returncode, 0, serial.stderr)
        for jobs in ("2", "5", "64"):
            par = self.charmi("check", "-j", jobs)
            self.assertEqual((par.returncode, par.stdout, par.stderr),
                             (0, serial.stdout, serial.stderr), jobs)

    def test_failure_stops_scheduling_and_keep_going_does_not(self) -> None:
        self.make_workspace()
        self.break_member(1)
        serial = self.charmi("check")
        self.assertEqual(serial.returncode, 1)
        self.assertIn("note: stopped after a failure; 10 packages not checked "
                      "(p002, p003, p004, p005, p006, and 5 more)\n"
                      "  = help: `--keep-going` finishes the rest\n", serial.stderr)
        par = self.charmi("check", "-j", "2")  # p000 and p001 in the first batch
        self.assertEqual(par.returncode, 1)
        self.assertEqual(par.stderr, serial.stderr)
        self.break_member(5)
        kept = self.charmi("check", "-j", "3", "--keep-going")
        self.assertEqual(kept.returncode, 1)
        self.assertNotIn("stopped after", kept.stderr)
        self.assertEqual(kept.stderr.count("error[T001]"), 2, kept.stderr)
        self.assertEqual(kept.stderr, self.charmi("check", "--keep-going").stderr)

    def test_every_child_that_ran_prints_before_the_stop_note(self) -> None:
        self.make_workspace()
        self.break_member(0)
        self.break_member(2)  # same batch as p000 and p003: all three ran, all their output shows
        r = self.charmi("check", "-j", "4")
        self.assertEqual(r.stderr.count("error[T001]"), 2, r.stderr)
        self.assertIn("note: stopped after a failure; 8 packages not checked (p004,", r.stderr)
        self.assertLess(r.stderr.rindex("error[T001]"), r.stderr.index("note: stopped"))

    def test_jobs_from_the_environment_and_auto(self) -> None:
        self.make_workspace()
        self.break_member(3)
        for value in ("4", "bogus"):
            with mock.patch.dict(os.environ, {"CHARMI_JOBS": value}):
                r = self.charmi("check")
            self.assertEqual(r.returncode, 1, value)
            self.assertIn("(p004, p005, p006, p007, p008, and 3 more)", r.stderr, value)
        with mock.patch.dict(os.environ, {"CHARMI_JOBS": "auto"}):  # as many as this machine holds
            r = self.charmi("check")
        self.assertEqual((r.returncode, r.stderr.count("error[T001]")), (1, 1), r.stderr)
        r = self.charmi("check", "-j", "auto", "--keep-going")
        self.assertEqual(r.stderr.count("error[T001]"), 1, r.stderr)

    def test_jobs_must_be_a_number_or_auto(self) -> None:
        self.make_workspace(2)
        r = self.charmi("check", "-j", "0")
        self.assertEqual(r.returncode, 2)
        self.assertIn("invalid --jobs `0` (expected a whole number above 0, or `auto`)", r.stderr)
        r = self.charmi("build", "--jobs=x")
        self.assertIn("invalid --jobs `x`", r.stderr)

    def test_jobs_with_affected_selects_the_same_members(self) -> None:
        # the children must not select again: in a member's directory `--affected` means that member
        self.make_workspace(6)
        self.git("init", "-q", "-b", "main")
        self.write(".gitignore", "/target/\n/charmi.lock\n")
        self.commit("init")
        self.write("pkgs/p004/src/main.charmi", BAD)  # the leaf p005 depends on p004
        r = self.charmi("check", "--affected", "-j", "2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Affected: 2 of 6 packages (p004, p005)\n", r.stderr)
        self.assertEqual(r.stderr.count("error[T001]"), 1, r.stderr)
        self.assertNotIn("stopped after", r.stderr)  # p005 shared p004's batch

    def test_build_takes_jobs(self) -> None:
        self.make_workspace(3)
        r = self.charmi("build", "-j", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        for i in range(3):
            self.assertTrue(os.path.isfile(os.path.join(self.work, "target", "dev", f"p{i:03d}")), i)


def trace_opens(cmd: list[str], cwd: str, env: dict[str, str]) -> list[str] | None:
    """The paths `cmd` opened (strace -f), None when strace is not usable here."""
    if not shutil.which("strace"):
        return None
    log = os.path.join(cwd, ".trace")
    r = subprocess.run(["strace", "-f", "-e", "trace=openat", "-o", log, *cmd], cwd=cwd, env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    if not os.path.isfile(log) or "ptrace" in r.stderr:
        return None
    with open(log, encoding="utf-8", errors="replace") as f:
        text = f.read()
    os.unlink(log)
    return re.findall(r'openat\(AT_FDCWD, "([^"]*)"', text)


class ManifestReadTests(ScaleTest):
    """The work a command does is counted: manifests opened, not time (D-2182)."""

    def opened_manifests(self, *args: str) -> list[str]:
        from tests import compiler
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        opens = trace_opens([*compiler.command(), *args], self.work, env)
        if opens is None:
            self.skipTest("strace is not usable here")
        return [p for p in opens if p.endswith("charmi.toml")]

    def test_a_member_manifest_is_read_once_per_pass(self) -> None:
        self.make_workspace()
        reads = self.opened_manifests("query", "members")
        # the root once, and each member twice: the workspace listing, then the dependency graph; none
        # reads the root again to find its workspace
        self.assertLessEqual(len(reads), 1 + 2 * N + 1, reads)
        for i in range(N):
            self.assertLessEqual(sum(p.endswith(f"p{i:03d}/charmi.toml") for p in reads), 2, (i, reads))
        self.assertLessEqual(sum(p in ("charmi.toml", "./charmi.toml") for p in reads), 2, reads)

    def test_dash_p_reads_no_member_sources(self) -> None:
        self.make_workspace()
        reads = self.opened_manifests("check", "-p", "p003")
        self.assertLessEqual(len(reads), 1 + 2 * N + 6, reads)  # the listing, and the package itself
        self.assertEqual(sum("p007" in p and "charmi.toml" in p for p in reads), 1, reads)


if __name__ == "__main__":
    unittest.main()
