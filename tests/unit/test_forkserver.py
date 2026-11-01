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


if __name__ == "__main__":
    unittest.main()
