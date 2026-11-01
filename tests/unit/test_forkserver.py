"""tests/forkserver.py: a forked compile prints and exits exactly as a
``python -m charmi0`` process does (the reject corpus was compared whole
when the server was introduced; these keep the edge cases covered), and a
compile past its timeout is killed with everything it started."""

from __future__ import annotations

import os
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))

from tests import forkserver  # noqa: E402
from tests import run_tests as rt  # noqa: E402


@unittest.skipUnless(forkserver.available(), "no os.fork")
class ForkServerTests(unittest.TestCase):
    @classmethod
    def setUpClass(cls):
        cls.server = forkserver.CompileServer(rt.COMPILER_ENV)

    @classmethod
    def tearDownClass(cls):
        cls.server.close()

    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-forkserver-")

    def tearDown(self):
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def same(self, args: list[str], cwd: str) -> forkserver.Outcome:
        p = rt.run_process([sys.executable, "-m", "charmi0"] + args, 120, cwd)
        f = self.server.run(args, cwd, 120, self.tmp)
        self.assertFalse(f.timed_out)
        self.assertEqual((f.returncode, f.stdout, f.stderr), (p.returncode, p.stdout, p.stderr), args)
        return f

    def test_errors_warnings_and_success(self):
        bad = self.write("bad.charmi", "pub fn main() i32 {\n    let unused = 1\n    nope\n}\n")
        self.assertEqual(self.same(["check", bad, "--error-format=short"], ROOT).returncode, 1)
        self.same(["check", bad], ROOT)  # the human format
        ok = self.write("ok.charmi", "pub fn main() i32 {\n    let unused = 1\n    0\n}\n")
        out = os.path.join(self.tmp, "ok")
        self.assertEqual(self.same(["build", ok, "-o", out, "--error-format=short"], ROOT).returncode, 0)
        self.assertEqual(subprocess.run([out]).returncode, 0)

    def test_usage_errors_and_help(self):
        self.assertEqual(self.same(["frobnicate"], ROOT).returncode, 2)
        self.assertEqual(self.same([], ROOT).returncode, 2)
        self.assertEqual(self.same(["--help"], ROOT).returncode, 0)

    def test_working_directory_and_package(self):
        pkg = os.path.join(self.tmp, "pkg")
        self.write("pkg/charmi.toml", "[package]\nname = \"demo\"\n")
        self.write("pkg/src/main.charmi", "extern \"c\" { fn puts(s: *u8) i32 }\n"
                                          "pub fn main() i32 {\n    unsafe { puts(\"hi\".ptr) }\n    0\n}\n")
        self.assertEqual(self.same(["run"], pkg).stdout, "hi\n")
        self.assertEqual(self.same(["check"], self.tmp).returncode, 2)  # no package here

    def test_test_command(self):
        f = self.same(["test", os.path.join(ROOT, "tests", "test", "early_exit.charmi"), "--error-format=short"],
                      ROOT)
        self.assertEqual(f.returncode, 1)
        self.assertIn("killed by signal 11", f.stdout)

    def test_timeout_kills_the_process_group(self):
        hang = self.write("hang.charmi", "import std.testing\n\ntest \"spins\" {\n    var i: u32 = 0\n"
                                         "    while true { i = i +% 1 }\n}\n")
        # A server of its own whose compiles make their temporary files
        # (the test executable) below a directory of this test.
        own_tmp = os.path.join(self.tmp, "t")
        os.mkdir(own_tmp)
        env = dict(rt.COMPILER_ENV)
        env["TMPDIR"] = own_tmp
        server = forkserver.CompileServer(env)
        try:
            out = server.run(["build", hang, "-o", os.path.join(self.tmp, "warm")], ROOT, 120, self.tmp)
            self.assertFalse(out.timed_out)  # (T013: no main) the front end is quick, so `test` gets to run it
            t0 = time.monotonic()
            f = server.run(["test", hang, "--timeout", "0"], ROOT, 15, self.tmp)
            self.assertTrue(f.timed_out)
            self.assertLess(time.monotonic() - t0, 60)
            # The test executable (a grandchild) went with it.
            ps = subprocess.run(["pgrep", "-f", own_tmp], capture_output=True, text=True)
            self.assertEqual(ps.stdout.strip(), "")
        finally:
            server.close()

    def test_stopped_server_takes_its_compiles_with_it(self):
        # The children lead process groups of their own, so ./ci.sh's
        # `kill -TERM 0` reaches only the server: it must kill them.
        hang = self.write("hang2.charmi", "import std.testing\n\ntest \"spins\" {\n    var i: u32 = 0\n"
                                          "    while true { i = i +% 1 }\n}\n")
        own_tmp = os.path.join(self.tmp, "t2")
        os.mkdir(own_tmp)
        env = dict(rt.COMPILER_ENV)
        env["TMPDIR"] = own_tmp
        server = forkserver.CompileServer(env)
        try:
            got: list[forkserver.Outcome] = []
            th = threading.Thread(target=lambda: got.append(
                server.run(["test", hang, "--timeout", "0"], ROOT, 120, self.tmp)))
            th.start()
            deadline = time.monotonic() + 90
            while time.monotonic() < deadline:  # until the test executable runs
                ps = subprocess.run(["pgrep", "-f", own_tmp], capture_output=True, text=True)
                if ps.stdout.strip() != "":
                    break
                time.sleep(0.2)
            self.assertNotEqual(ps.stdout.strip(), "", "the test executable never started")
            server.proc.send_signal(signal.SIGTERM)
            th.join(60)
            self.assertFalse(th.is_alive())
            self.assertEqual(got[0].start_error, "the compile server stopped")
            time.sleep(0.5)
            ps = subprocess.run(["pgrep", "-f", own_tmp], capture_output=True, text=True)
            self.assertEqual(ps.stdout.strip(), "")
        finally:
            server.close()


class EnvMainRunTests(unittest.TestCase):
    """Phase 5f's run directives (D-263) through every compile path: an
    `main(env: Env)` program built by a forked compile, by a ``python -m
    charmi0`` process (``--no-fork``) and by one compile per flag set
    (``--no-shared-front-end``) gets the same arguments, environment and
    standard input -- and prints and exits the same -- as when ``charmi0
    run FILE -- ARGS`` runs it."""

    NAMES = ("run/env_main.charmi", "run/io_stdio.charmi", "run/pkg_env/")

    def cases(self) -> list:
        found = [c for c in rt.discover(rt.TESTS_DIR) if c.name in self.NAMES]
        self.assertEqual(sorted(c.name for c in found), sorted(self.NAMES))
        return found

    def runs(self, case, server, share: bool) -> list:
        """Every program run of ``case`` (at -O0, and with a shared front
        end -O2 -g too): its arguments after the executable, stdin, the
        variables it adds to COMPILER_ENV, status, stdout, stderr."""
        opts = rt.Options()
        opts.also_variants = [["-O2", "-g"]] if share else [["-O0"]]
        opts.share_front_end = share
        tmp = None
        if server is not None:
            tmp = tempfile.mkdtemp(prefix="charmi-envmain-")
            self.addCleanup(shutil.rmtree, tmp, True)
            opts.server = server
            opts.server_tmp = tmp
        record: list = []
        real = rt.run_process

        def spy(argv, timeout, cwd, stdin=None, env=None):
            res = real(argv, timeout, cwd, stdin, env)
            if argv[:len(opts.compiler)] != opts.compiler:  # the program, not a compile
                added = sorted((k, v) for k, v in (env or rt.COMPILER_ENV).items() if rt.COMPILER_ENV.get(k) != v)
                record.append((argv[1:], stdin, added, res.returncode, res.stdout, res.stderr))
            return res

        rt.run_process = spy
        try:
            main, more = rt.run_case_also(case, opts)
        finally:
            rt.run_process = real
        self.assertEqual((main.status, more.status), (rt.PASS, rt.PASS), main.detail + "\n" + more.detail)
        return record

    def test_same_program_runs_on_every_path(self):
        cases = self.cases()
        server = None
        if forkserver.available():
            server = forkserver.CompileServer(rt.COMPILER_ENV)
            self.addCleanup(server.close)
        for case in cases:
            with self.subTest(case=case.name):
                plain = self.runs(case, None, True)  # --no-fork
                self.assertEqual(len(plain), 2)
                self.assertEqual(plain[0], plain[1])  # -O0 and -O2 -g alike
                # --no-fork --no-shared-front-end (-O0 twice: keeps it short)
                self.assertEqual(self.runs(case, None, False), plain[:1] * 2)
                if server is not None:
                    self.assertEqual(self.runs(case, server, True), plain)  # the fork server
                if case.name == "run/env_main.charmi":
                    exp = rt.parse_expectations(rt.read_source(case.path))
                    self.assertEqual((plain[0][0], plain[0][1]), (exp.run_args, exp.stdin))
                    self.assertEqual(plain[0][2], sorted(exp.run_env))
                    # What `charmi0 run FILE -- ARGS` gives the program.
                    env = dict(rt.COMPILER_ENV)
                    env.update(exp.run_env)
                    cli = rt.run_process([sys.executable, "-m", "charmi0", "run", case.path, "--"] + exp.run_args,
                                         300, case.cwd, exp.stdin, env)
                    self.assertEqual((cli.returncode, cli.stdout, cli.stderr), tuple(plain[0][3:]))


if __name__ == "__main__":
    unittest.main()
