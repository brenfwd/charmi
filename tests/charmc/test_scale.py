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

N = 12  # members of the generated workspace; the library packages chain: p000 <- p0101 <- ...
GOOD = "pub fn main() void {}\n"
BAD = "pub fn main() void { let x: u8 = true }\n"
# passes only under `MAKEFLAGS=-jN --jobserver-auth=fifo:PATH` (the `fifo:` style, GNU make 4.4)
JOBSERVER_TEST = """import std.testing

extern "c" {
    fn getenv(name: *u8) ?*u8
    fn strstr(hay: *u8, needle: *u8) ?*u8
}

pub fn main() void {}

test "sees the jobserver" {
    let p = unsafe { getenv("MAKEFLAGS".ptr) }
    let flags = p ?? return testing.expect(false)
    let q = unsafe { strstr(flags, "-j2 --jobserver-auth=fifo:".ptr) }
    testing.expect(q != null)?
}
"""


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

    def assert_stopped_after_prefix(self, stderr: str, prefix: int) -> None:
        errs = stderr.count("error[T0001]")
        self.assertGreaterEqual(errs, 1, stderr)
        self.assertLessEqual(errs, prefix, stderr)
        m = re.search(r"note: stopped after a failure; (\d+) packages? not checked \(", stderr)
        self.assertIsNotNone(m, stderr)
        assert m is not None
        self.assertEqual(errs + int(m.group(1)), N, stderr)

    def test_failure_stops_scheduling_and_keep_going_does_not(self) -> None:
        self.make_workspace()
        self.break_member(1)
        serial = self.charmi("check")
        self.assertEqual(serial.returncode, 1)
        self.assertIn("note: stopped after a failure; 10 packages not checked "
                      "(p0102, p0103, p0104, p0001, p0201, and 5 more)\n"
                      "  = help: `--keep-going` finishes the rest\n", serial.stderr)
        self.break_member(0)  # both tokens fail: nothing else starts, whatever order they end in
        par = self.charmi("check", "-j", "2")
        self.assertEqual(par.returncode, 1)
        self.assert_stopped_after_prefix(par.stderr, 2)
        self.write("pkgs/p000/src/main.charmi", GOOD)
        self.break_member(5)
        kept = self.charmi("check", "-j", "3", "--keep-going")
        self.assertEqual(kept.returncode, 1)
        self.assertNotIn("stopped after", kept.stderr)
        self.assertEqual(kept.stderr.count("error[T0001]"), 2, kept.stderr)
        self.assertEqual(kept.stderr, self.charmi("check", "--keep-going").stderr)

    def test_every_child_that_ran_prints_before_the_stop_note(self) -> None:
        self.make_workspace()
        for i in range(4):  # every token fails: only p000..p0103 can run, all their output shows
            self.break_member(i)
        r = self.charmi("check", "-j", "4")
        self.assert_stopped_after_prefix(r.stderr, 4)
        self.assertLess(r.stderr.rindex("error[T0001]"), r.stderr.index("note: stopped"))

    def test_jobs_from_the_environment_and_auto(self) -> None:
        self.make_workspace()
        self.break_member(3)
        with mock.patch.dict(os.environ, {"CHARMI_JOBS": "bogus"}):  # serial
            r = self.charmi("check")
        self.assertEqual(r.returncode, 1)
        self.assertIn("(p0104, p0001, p0201, p0202, p0002, and 3 more)", r.stderr)
        for i in range(3):  # under a pool of 4 only all-four-failing pins down what ran
            self.break_member(i)
        with mock.patch.dict(os.environ, {"CHARMI_JOBS": "4"}):
            r = self.charmi("check")
        self.assertEqual(r.returncode, 1)
        self.assert_stopped_after_prefix(r.stderr, 4)
        for i in range(3):
            self.write(f"pkgs/p{i:03d}/src/main.charmi", GOOD)
        with mock.patch.dict(os.environ, {"CHARMI_JOBS": "auto"}):  # as many as this machine holds
            r = self.charmi("check")
        self.assertEqual((r.returncode, r.stderr.count("error[T0001]")), (1, 1), r.stderr)
        r = self.charmi("check", "-j", "auto", "--keep-going")
        self.assertEqual(r.stderr.count("error[T0001]"), 1, r.stderr)

    def test_pool_output_is_in_member_order(self) -> None:
        self.make_workspace()
        for i in (2, 7, 11):
            self.break_member(i)
        serial = self.charmi("check", "--keep-going")
        self.assertEqual(serial.stderr.count("error[T0001]"), 3, serial.stderr)
        runs = [self.charmi("check", "-j", "8", "--keep-going") for _ in range(2)]
        with mock.patch.dict(os.environ, {"CHARMI_JOBS": "8"}):
            runs.append(self.charmi("check", "--keep-going"))
        for r in runs:
            self.assertEqual((r.returncode, r.stdout, r.stderr), (1, serial.stdout, serial.stderr))

    def test_children_share_a_jobserver(self) -> None:
        # each member's test reads MAKEFLAGS: a nested make (a C source, 12h) joins the same budget
        self.make_workspace(3)
        for i in range(3):
            self.write(f"pkgs/p{i:03d}/src/main.charmi", JOBSERVER_TEST)
        env = {k: v for k, v in os.environ.items() if k not in ("MAKEFLAGS", "MFLAGS", "MAKELEVEL")}
        with mock.patch.dict(os.environ, env, clear=True):
            serial = self.charmi("test")
            par = self.charmi("test", "-j", "2")
        self.assertEqual(serial.returncode, 1, serial.stdout + serial.stderr)
        self.assertEqual(par.returncode, 0, par.stdout + par.stderr)
        self.assertEqual(par.stdout.count("test result: ok. 1 passed"), 3, par.stdout)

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
        self.write("pkgs/p0104/src/main.charmi", BAD)  # the leaf p0001 depends on p0104
        r = self.charmi("check", "--affected", "-j", "2")
        self.assertEqual(r.returncode, 1)
        self.assertIn("Affected: 2 of 6 packages (p0104, p0001)\n", r.stderr)
        self.assertEqual(r.stderr.count("error[T0001]"), 1, r.stderr)
        self.assertNotIn("stopped after", r.stderr)  # p0001 shared p0104's batch

    def test_build_takes_jobs(self) -> None:
        self.make_workspace(3)
        r = self.charmi("build", "-j", "2")
        self.assertEqual(r.returncode, 0, r.stderr)
        for i in range(3):
            self.assertTrue(os.path.isfile(os.path.join(self.work, "target", "dev", f"p{i:03d}")), i)


def trace_opens(cmd: list[str], cwd: str, env: dict[str, str]) -> list[str] | None:
    """The paths `cmd` (and its `charmc` children) opened via strace -f, ignoring `git` subcommands."""
    if not shutil.which("strace"):
        return None
    log = os.path.join(cwd, ".trace")
    r = subprocess.run(["strace", "-f", "-e", "trace=openat,execve", "-o", log, *cmd], cwd=cwd, env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)
    if not os.path.isfile(log) or "ptrace" in r.stderr:
        return None
    with open(log, encoding="utf-8", errors="replace") as f:
        lines = f.read().splitlines()
    os.unlink(log)
    cmd_of: dict[str, str] = {}
    opens: list[str] = []
    for line in lines:
        m_ex = re.match(r'^(?:\[pid\s+(\d+)\]|(\d+))?\s*execve\("([^"]+)"', line)
        if m_ex:
            pid = m_ex.group(1) or m_ex.group(2) or "root"
            cmd_of[pid] = os.path.basename(m_ex.group(3))
            continue
        m_op = re.match(r'^(?:\[pid\s+(\d+)\]|(\d+))?\s*openat\(AT_FDCWD, "([^"]*)"', line)
        if m_op:
            pid = m_op.group(1) or m_op.group(2) or "root"
            if cmd_of.get(pid) == "git":
                continue
            opens.append(m_op.group(3))
    return opens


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
        # cold pass: root + each member once (ws.deps shared with affected.build)
        self.assertLessEqual(len(reads), 1 + N + 1, reads)
        for i in range(N):
            self.assertLessEqual(sum(p.endswith(f"p{i:03d}/charmi.toml") for p in reads), 1, (i, reads))
        self.assertLessEqual(sum(p in ("charmi.toml", "./charmi.toml") for p in reads), 2, reads)
        # warm pass hits stat/hash wsmeta memo: zero member manifest opens
        warm = self.opened_manifests("query", "members")
        for i in range(N):
            self.assertEqual(sum(p.endswith(f"p{i:03d}/charmi.toml") for p in warm), 0, (i, warm))
        # editing one member manifest re-reads only that member
        self.write("pkgs/p0103/charmi.toml", '[package]\nname = "p0103"\nversion = "0.2.0"\n')
        edited = self.opened_manifests("query", "members")
        self.assertEqual(sum(p.endswith("p0103/charmi.toml") for p in edited), 1, edited)
        self.assertEqual(sum(p.endswith("p0202/charmi.toml") for p in edited), 0, edited)

    def test_dash_p_reads_no_member_sources(self) -> None:
        self.make_workspace()
        reads = self.opened_manifests("check", "-p", "p0103")
        # p0103 depends on p0102 -> p0101 -> p000, so it reads only that chain and zero unrelated members.
        self.assertLessEqual(len(reads), 16, reads)
        for i in range(4, N):
            self.assertEqual(sum(f"p{i:03d}" in p and "charmi.toml" in p for p in reads), 0, (i, reads))


class FastCheckTests(ScaleTest):
    def opened_all(self, *args: str) -> list[str]:
        from tests import compiler
        env = dict(os.environ)
        env["HOME"] = self.home
        env["XDG_CACHE_HOME"] = os.path.join(self.home, ".cache")
        opens = trace_opens([*compiler.command(), *args], self.work, env)
        if opens is None:
            self.skipTest("strace is not usable here")
        return opens

    def test_warm_root_check_skips_clean_members(self) -> None:
        self.make_workspace(4)
        self.assertEqual(self.charmi("check").returncode, 0)
        # Warm root check: fastcheck hits skip all 4 members without opening any member .charmi source.
        warm_opens = self.opened_all("check")
        self.assertEqual([p for p in warm_opens if "pkgs/" in p and p.endswith(".charmi")], [], warm_opens)
        # Warm root check with -j 4 spawns no children and opens no member .charmi sources.
        par_opens = self.opened_all("check", "-j", "4")
        self.assertEqual([p for p in par_opens if "pkgs/" in p and p.endswith(".charmi")], [], par_opens)
        # Editing p0101 re-checks p0101 (+ dependents p0102, p0103) without reopening p000 sources.
        self.write("pkgs/p0101/src/main.charmi", GOOD + "\n// edit\n")
        edit_opens = self.opened_all("check")
        self.assertEqual([p for p in edit_opens if "p000/" in p and p.endswith(".charmi")], [], edit_opens)
        self.assertTrue(any("p0101/" in p and p.endswith(".charmi") for p in edit_opens), edit_opens)

    def test_fast_check_composes_with_affected_and_invalidates_cleanly(self) -> None:
        self.make_workspace(5)
        self.git("init", "-q", "-b", "main")
        self.write(".gitignore", "/target/\n/charmi.lock\n")
        self.commit("init")
        self.assertEqual(self.charmi("check").returncode, 0)
        self.write("pkgs/p0103/src/main.charmi", GOOD + "\n// edit\n")
        r = self.charmi("check", "--affected")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn("Affected: 2 of 5 packages (p0103, p0104)\n", r.stderr)
        # Second `--affected` check sees clean fastcheck entries for p0103 & p0104.
        aff_opens = self.opened_all("check", "--affected")
        self.assertEqual([p for p in aff_opens if "pkgs/" in p and p.endswith(".charmi")], [], aff_opens)
        # Invalidates after `cache clean`.
        self.assertEqual(self.charmi("cache", "clean").returncode, 0)
        clean_opens = self.opened_all("check")
        self.assertTrue(any("p000/" in p and p.endswith(".charmi") for p in clean_opens), clean_opens)

    def test_fast_check_does_not_suppress_warnings(self) -> None:
        self.make_workspace(2)
        self.write(
            "pkgs/p000/src/main.charmi",
            "fn helper() i32!i32 { Ok(1) }\npub fn main() void {\n    helper()\n}\n",
        )
        r1 = self.charmi("check")
        self.assertEqual(r1.returncode, 0)
        self.assertIn("warning[T0905]", r1.stderr)
        r2 = self.charmi("check")
        self.assertEqual(r2.returncode, 0)
        self.assertIn("warning[T0905]", r2.stderr)

    def test_a_save_during_the_check_is_not_cached_as_clean(self) -> None:
        # fix19c C1 (D-2550): the seam CHARMI_TEST_FASTCHECK_EDIT appends a syntax error to a source
        # after the check read it and before its fast-check entry is stored (a save racing the check).
        self.make_workspace(1)
        src = os.path.join(self.work, "pkgs/p000/src/main.charmi")
        with mock.patch.dict(os.environ, {"CHARMI_TEST_FASTCHECK_EDIT": src}):
            first = self.charmi("check")
        self.assertEqual(first.returncode, 0, first.stderr)
        self.assertIn("edited during the check", self.read("pkgs/p000/src/main.charmi"))
        again = self.charmi("check")
        self.assertNotEqual(again.returncode, 0, again.stderr)
        self.assertIn("main.charmi", again.stderr)

    def test_fast_check_invalidates_on_manifest_lock_and_embed_edit(self) -> None:
        self.make_workspace(2)
        self.write("pkgs/p000/data.txt", "v1\n")
        self.write(
            "pkgs/p000/src/main.charmi",
            'const D: []u8 = @embed_file("../data.txt")\npub fn main() void {\n    let _ = D.len\n}\n',
        )
        self.assertEqual(self.charmi("check").returncode, 0)
        self.assertEqual([p for p in self.opened_all("check") if "pkgs/" in p and p.endswith(".charmi")], [])
        # Editing @embed file invalidates p000 fastcheck.
        self.write("pkgs/p000/data.txt", "v22\n")
        opens_embed = self.opened_all("check")
        self.assertTrue(any("p000/" in p and p.endswith(".charmi") for p in opens_embed), opens_embed)
        # Re-warming skips again; editing charmi.lock invalidates.
        self.assertEqual([p for p in self.opened_all("check") if "pkgs/" in p and p.endswith(".charmi")], [])
        self.write("charmi.lock", "# empty lock edit\n")
        opens_lock = self.opened_all("check")
        self.assertTrue(any("p000/" in p and p.endswith(".charmi") for p in opens_lock), opens_lock)
        # Re-warming skips again; editing member manifest invalidates.
        self.assertEqual([p for p in self.opened_all("check") if "pkgs/" in p and p.endswith(".charmi")], [])
        self.write("pkgs/p000/charmi.toml", '[package]\nname = "p000"\nversion = "0.2.0"\n')
        opens_toml = self.opened_all("check")
        self.assertTrue(any("p000/" in p and p.endswith(".charmi") for p in opens_toml), opens_toml)


if __name__ == "__main__":
    unittest.main()
