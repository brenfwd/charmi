"""The build daemon behind ``charmi code`` (docs/design/agent-lsp-cli.md "Build daemon"): start, forward, warm
answers, disk as the truth, concurrent clients, status and stop.  Each test class has a private
``XDG_RUNTIME_DIR``, so its daemon is its own.  Counted work (``--stats``) and output bytes are asserted, never time;
waiting for the daemon's exit is a pidfd event.

    uv run python -m unittest tests.lsp.test_code_daemon
"""

from __future__ import annotations

import concurrent.futures
import os
import re
import select
import shutil
import subprocess
import tempfile
import textwrap
import unittest

from tests.lsp.lsp_client import server_argv

TIMEOUT = 240
FILES = {
    "charmi.toml": '[package]\nname = "codedaemon"\n',
    "src/main.charmi": """\
        import util

        pub fn main() i32 {
            util.helper(1) +% util.helper(2)
        }
        """,
    "src/util.charmi": """\
        /// Doubles `n`.
        pub fn helper(n: i32) i32 { n *% 2 }
        """,
}


def analyses(stderr: str) -> int:
    m = re.search(r"stats: analyses=(\d+)", stderr)
    assert m, stderr
    return int(m.group(1))


@unittest.skipUnless(hasattr(os, "pidfd_open"), "Linux: the daemon's exit is awaited with a pidfd")
class CodeDaemon(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory(dir="/tmp")  # short: a unix socket path holds ~104 bytes
        self.work = os.path.join(self.tmp.name, "work")
        os.makedirs(os.path.join(self.work, ".git"))  # the workspace root
        for name, text in FILES.items():
            self.write(name, textwrap.dedent(text))
        self.runtime = os.path.join(self.tmp.name, "run")
        os.makedirs(self.runtime, mode=0o700)
        self.env = dict(os.environ, XDG_RUNTIME_DIR=self.runtime, HOME=os.path.join(self.tmp.name, "home"))
        self.env.pop("XDG_CONFIG_HOME", None)
        # The real cache: `run` links against the LLVM-libc built there.
        self.env["XDG_CACHE_HOME"] = os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache"))

    def tearDown(self):
        self.stop()
        self.tmp.cleanup()

    def write(self, name: str, text: str) -> None:
        path = os.path.join(self.work, name)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def charmi(self, *args: str, stdin: str | None = None) -> subprocess.CompletedProcess:
        argv = server_argv()[:-1] + list(args)
        return subprocess.run(argv, cwd=self.work, env=self.env, input=stdin, capture_output=True, text=True,
                              timeout=TIMEOUT, check=False)

    def start_warm(self) -> None:
        """Starts the daemon for a test that counts warm answers.  The daemon sheds its states while its cgroup is
        nearly full (serve.charmi enforce_memory), as it is when ./ci.sh's stages fill charmi.slice: started in a
        scope of its own (with systemd-run), its cgroup is its own and the counts are the same under any load."""
        argv = server_argv()[:-1] + ["daemon", "start"]
        env = self.env
        if shutil.which("systemd-run") and os.environ.get("XDG_RUNTIME_DIR"):
            # systemd-run finds the user manager through the caller's XDG_RUNTIME_DIR; the daemon gets the test's.
            argv = ["systemd-run", "--user", "--scope", "-q", "-p", "MemoryMax=2G", "--", "env",
                    "XDG_RUNTIME_DIR=" + self.runtime, "HOME=" + self.env["HOME"]] + argv
            env = dict(self.env, XDG_RUNTIME_DIR=os.environ["XDG_RUNTIME_DIR"])
        r = subprocess.run(argv, cwd=self.work, env=env, capture_output=True, text=True, timeout=TIMEOUT,
                           check=False)
        self.assertEqual(r.returncode, 0, r.stderr)

    def daemon_pid(self) -> int | None:
        r = self.charmi("daemon", "status")
        m = re.search(r"daemon pid (\d+)", r.stdout)
        return int(m.group(1)) if m else None

    def stop(self) -> None:
        """Stops the daemon and waits for its exit (a pidfd event, no sleep)."""
        pid = self.daemon_pid()
        if pid is None:
            return
        try:
            fd = os.pidfd_open(pid)
        except ProcessLookupError:
            return
        try:
            self.charmi("daemon", "stop")
            p = select.poll()
            p.register(fd, select.POLLIN)
            self.assertTrue(p.poll(TIMEOUT * 1000), "the daemon did not exit after stop")
        finally:
            os.close(fd)

    def test_status_says_not_running_until_started(self):
        r = self.charmi("daemon", "status")
        self.assertEqual(r.returncode, 3, r.stderr)
        self.assertIn("not running", r.stdout)
        r = self.charmi("daemon", "start")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIsNotNone(self.daemon_pid())
        sock = [n for n in os.listdir(os.path.join(self.runtime, "charmi")) if n.endswith(".sock")]
        self.assertEqual(len(sock), 1)
        self.assertEqual(os.stat(os.path.join(self.runtime, "charmi", sock[0])).st_mode & 0o777, 0o600)

    def test_answers_are_byte_identical_and_warm(self):
        self.start_warm()
        one_shot = self.charmi("code", "--no-daemon", "hover", "src/util.charmi:2:helper")
        self.assertEqual(one_shot.returncode, 0, one_shot.stderr)
        first = self.charmi("code", "--daemon", "hover", "src/util.charmi:2:helper", "--stats")
        self.assertEqual((first.returncode, first.stdout), (0, one_shot.stdout), first.stderr)
        self.assertGreaterEqual(analyses(first.stderr), 1)
        # Unchanged sources: answered from the warm state, no analysis.
        again = self.charmi("code", "hover", "src/util.charmi:2:helper", "--stats")
        self.assertEqual(again.stdout, one_shot.stdout)
        self.assertEqual(analyses(again.stderr), 0)
        for verb in (["refs", "src/util.charmi:helper"], ["outline", "src/util.charmi"]):
            self.assertEqual(self.charmi("code", *verb).stdout, self.charmi("code", "--no-daemon", *verb).stdout,
                             verb)

    def test_an_edit_on_disk_is_seen(self):
        self.charmi("code", "--daemon", "hover", "src/util.charmi:2:helper")
        self.write("src/util.charmi", "/// Triples `n`.\npub fn helper(n: i32) i32 { n *% 3 }\n")
        r = self.charmi("code", "doc", "src/util.charmi:helper", "--stats")
        self.assertIn("Triples", r.stdout)
        self.assertGreaterEqual(analyses(r.stderr), 1)
        self.assertEqual(r.stdout, self.charmi("code", "--no-daemon", "doc", "src/util.charmi:helper").stdout)

    def test_an_edit_keeps_the_warm_state_and_a_new_file_does_not(self):
        self.start_warm()
        self.charmi("code", "--daemon", "hover", "src/util.charmi:2:helper")
        self.charmi("code", "diag", "src/main.charmi")
        self.write("src/util.charmi", "/// Triples `n`.\npub fn helper(n: i32) i32 { n *% 3 }\n")
        for verb in (["doc", "src/util.charmi:helper"], ["diag", "src/main.charmi"], ["refs", "src/util.charmi:helper"]):
            self.assertEqual(self.charmi("code", *verb).stdout, self.charmi("code", "--no-daemon", *verb).stdout, verb)
        status = self.charmi("daemon", "status").stdout
        self.assertIn("fresh states: 1\n", status)
        self.assertIn("states kept across an edit: 1\n", status)
        self.write("src/extra.charmi", "pub fn extra() i32 { 1 }\n")  # a new file: the package changed shape
        self.charmi("code", "hover", "src/util.charmi:2:helper")
        self.assertIn("fresh states: 2\n", self.charmi("daemon", "status").stdout)

    def test_a_warm_diag_answers_again(self):
        self.write("src/bad.charmi", "pub fn broken() i32 { \"text\" }\n")
        want = self.charmi("code", "--no-daemon", "diag", "src/bad.charmi")
        for _ in range(2):
            got = self.charmi("code", "--daemon", "diag", "src/bad.charmi")
            self.assertEqual((got.returncode, got.stdout), (want.returncode, want.stdout), got.stderr)

    def test_a_client_in_another_directory_gets_its_own_paths(self):
        argv = server_argv()[:-1] + ["code", "hover", "util.charmi:2:helper"]
        src = os.path.join(self.work, "src")
        run = lambda *flag: subprocess.run(argv + list(flag), cwd=src, env=self.env, capture_output=True, text=True,
                                           timeout=TIMEOUT, check=False)
        self.charmi("code", "--daemon", "hover", "src/util.charmi:2:helper")  # the daemon's state is warm already
        want, got = run("--no-daemon"), run("--daemon")
        self.assertEqual((got.returncode, got.stdout), (0, want.stdout), got.stderr)
        self.assertTrue(got.stdout.startswith("util.charmi\n"), got.stdout)

    def test_q_scripts_carry_their_stdin(self):
        script = "hover src/util.charmi:2:helper\noutline src/util.charmi\n"
        want = self.charmi("code", "--no-daemon", "q", stdin=script)
        got = self.charmi("code", "--daemon", "q", stdin=script)
        self.assertEqual((got.returncode, got.stdout), (want.returncode, want.stdout), got.stderr)

    def test_concurrent_clients_are_all_answered(self):
        self.start_warm()
        self.charmi("daemon", "start")
        want = self.charmi("code", "--no-daemon", "hover", "src/util.charmi:2:helper").stdout
        with concurrent.futures.ThreadPoolExecutor(6) as pool:
            outs = list(pool.map(lambda _: self.charmi("code", "hover", "src/util.charmi:2:helper"), range(6)))
        self.assertEqual([o.stdout for o in outs], [want] * 6)
        status = self.charmi("daemon", "status").stdout
        self.assertIn("served: 6\n", status)
        self.assertIn("fresh states: 1\n", status)

    def test_stop_removes_the_socket(self):
        self.charmi("daemon", "start")
        self.stop()
        self.assertEqual([n for n in os.listdir(os.path.join(self.runtime, "charmi")) if n.endswith(".sock")], [])
        self.assertIn("not running", self.charmi("daemon", "status").stdout)

    def test_check_runs_in_the_daemon_with_one_shot_output(self):
        self.write("src/bad.charmi", "pub fn main() i32 { nope }\n")
        for target in ("src/main.charmi", "src/bad.charmi"):
            want = self.charmi("check", "--no-daemon", target)
            got = self.charmi("check", "--daemon", target)
            self.assertEqual((got.returncode, got.stdout, got.stderr), (want.returncode, want.stdout, want.stderr))
        self.assertNotEqual(want.returncode, 0)
        self.assertIn("builds started: 2\n", self.charmi("daemon", "status").stdout)

    def test_a_run_whose_client_dies_is_killed(self):
        self.write("src/wait.charmi", textwrap.dedent("""\
            pub fn main(env: Env) !void {
                defer env.finish()
                var out = env.stdout()
                out.write_all("ready\\n")?
                var buf: [16]u8 = [0u8] ** 16
                _ = env.stdin().read(&mut buf)
            }
            """))
        self.charmi("daemon", "start")
        argv = server_argv()[:-1] + ["run", "--daemon", "src/wait.charmi"]
        client = subprocess.Popen(argv, cwd=self.work, env=self.env, stdin=subprocess.PIPE, stdout=subprocess.PIPE,
                                  stderr=subprocess.DEVNULL)
        try:
            self.assertEqual(client.stdout.readline(), b"ready\n")  # the program runs, on the client's stdout
            client.kill()
            client.wait(TIMEOUT)
            # The program shares the pipe: end of file once the daemon has killed it.  Its stdin is still open on
            # our side, so nothing but the kill ends it.
            self.assertEqual(client.stdout.read(), b"")
        finally:
            client.stdin.close()
            client.stdout.close()
        self.assertIn("builds cancelled (client gone): 1\n", self.charmi("daemon", "status").stdout)

    def test_a_stale_socket_file_is_replaced(self):
        self.charmi("daemon", "start")
        pid = self.daemon_pid()
        fd = os.pidfd_open(pid)
        os.kill(pid, 9)  # a crash: the socket file stays behind
        p = select.poll()
        p.register(fd, select.POLLIN)
        p.poll(TIMEOUT * 1000)
        os.close(fd)
        r = self.charmi("code", "--daemon", "hover", "src/util.charmi:2:helper")
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertNotEqual(self.daemon_pid(), pid)

    def test_an_unrelated_ancestor_std_is_not_the_standard_library(self):
        want = self.charmi("code", "--no-daemon", "hover", "src/util.charmi:2:helper")
        self.assertEqual(want.returncode, 0, want.stderr)
        # A `std/` above the project that is not a Charmi checkout's (no compiler/src beside it).
        os.makedirs(os.path.join(self.tmp.name, "std"))
        with open(os.path.join(self.tmp.name, "std", "env.charmi"), "w", encoding="utf-8") as f:
            f.write("this is not the standard library\n")
        got = self.charmi("code", "--no-daemon", "hover", "src/util.charmi:2:helper")
        self.assertEqual((got.returncode, got.stdout), (0, want.stdout), got.stderr)

    def test_status_answers_while_a_query_is_served(self):
        go = os.path.join(self.tmp.name, "go")
        self.env["CHARMI_TEST_HOOKS"] = "daemon-hold=" + go
        self.charmi("daemon", "start")
        argv = server_argv()[:-1] + ["code", "hover", "src/util.charmi:2:helper"]
        client = subprocess.Popen(argv, cwd=self.work, env=self.env, stdout=subprocess.PIPE, stderr=subprocess.PIPE,
                                  text=True)
        try:
            # The daemon holds the query until `go` exists: every status asked meanwhile is answered.  Bounded by
            # attempts, not time: the status file names the query once the daemon has taken it.
            status = ""
            for _ in range(10000):
                r = self.charmi("daemon", "status")
                self.assertEqual(r.returncode, 0, r.stderr)
                status = r.stdout
                if "serving: hover\n" in status:
                    break
            self.assertIn("serving: hover\n", status)
            self.assertIn("served: 0\n", status)
        finally:
            open(go, "w").close()
            out, err = client.communicate(timeout=TIMEOUT)
        self.assertEqual(client.returncode, 0, err)
        self.assertIn("Doubles", out)
        self.assertIn("served: 1\n", self.charmi("daemon", "status").stdout)


if __name__ == "__main__":
    unittest.main()
