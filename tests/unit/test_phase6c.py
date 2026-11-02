"""Phase 6c: std.net and std.event (decisions D-343..D-348).

* StressTests: tests/run/net_stress.charmi (1,000 serial loopback
  connections, a `Poller` with 200 registered connections, no descriptor
  leak) runs in under 5 s.
* CompileTests: `Events(0)` is its `@compile_error` (C011) with a note at
  the user's instantiation; D005 still stops a darwin `--target` with
  std.net in the module graph (the kqueue backend is Phase 6h's); the
  epoll calls stay behind std.event's private backend functions and the
  `MSG_NOSIGNAL` flag behind std.net's `send_flags` (the D-348 seam).
* A `main(env: Env)` program that never imports std.net or std.event does
  not load them (std.env imports only std.netcap, D-349): checked with a
  copy of std whose net and event modules do not parse.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from tests.procs import performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi0(args: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    return subprocess.run([sys.executable, "-m", "charmi0"] + args, cwd=REPO, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)


class StressTests(unittest.TestCase):
    @performance
    def test_stress_under_five_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "stress")
            r = charmi0(["build", os.path.join(REPO, "tests", "run", "net_stress.charmi"), "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            start = time.monotonic()
            p = subprocess.run([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL)
            took = time.monotonic() - start
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn("fds before == after: true", p.stdout)
            self.assertLess(took, 5.0)


class CompileTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.TemporaryDirectory()

    def tearDown(self):
        self.tmp.cleanup()

    def write(self, name: str, text: str) -> str:
        path = os.path.join(self.tmp.name, name)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)
        return path

    def test_events_zero_is_c011(self):
        src = self.write("ev0.charmi", "import std.event\n"
                         "pub fn main() void {\n    let e = event.Events(0).new()\n    let _ = e.len()\n}\n")
        r = charmi0(["check", src])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[C011]: Events needs room for at least one event", r.stderr)
        self.assertIn("ev0.charmi:3:", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1)

    def test_d005_for_darwin(self):
        src = self.write("netprog.charmi", "import std.net\npub fn main(env: Env) void { env.finish() }\n")
        r = charmi0(["build", src, "--target", "aarch64-apple-darwin", "-o", os.path.join(self.tmp.name, "x")])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[D005]", r.stderr)

    def test_env_program_does_not_load_net(self):
        lib = os.path.join(self.tmp.name, "std")
        shutil.copytree(os.path.join(REPO, "std"), lib)
        for name in ("net.charmi", "event.charmi"):
            with open(os.path.join(lib, name), "w", encoding="utf-8") as f:
                f.write("this does not parse (\n")
        src = self.write("hello.charmi", "pub fn main(env: Env) !void {\n    errdefer env.finish()\n"
                         "    var o = env.stdout()\n    o.print(\"hi\\n\")?\n    env.finish()\n    Ok({})\n}\n")
        r = charmi0(["check", src, "--stdlib", lib])
        self.assertEqual(r.returncode, 0, r.stderr)
        net = self.write("usesnet.charmi", "import std.net\npub fn main(env: Env) void { env.finish() }\n")
        r = charmi0(["check", net, "--stdlib", lib])
        self.assertNotEqual(r.returncode, 0)

    def test_os_facts_behind_the_seam(self):
        # D-348: 6h swaps the backend without touching a `pub` signature.
        def functions_using(path: str, pattern: str) -> set[str]:
            names: set[str] = set()
            current = ""
            with open(path, encoding="utf-8") as f:
                for line in f:
                    m = re.match(r"^(?:\s*)(?:pub(?:\(package\))? )?(?:unsafe )?fn (\w+)", line)
                    if m:
                        current = m.group(1)
                    if re.search(pattern, line.split("//")[0]):
                        names.add(current)
            return names
        ev = functions_using(os.path.join(REPO, "std", "event.charmi"), r"sys\.(epoll_\w+|eventfd)\(")
        self.assertEqual(ev, {"backend_init", "backend_ctl", "backend_wait", "waker_init"})
        nosig = functions_using(os.path.join(REPO, "std", "net.charmi"), r"sys\.MSG_NOSIGNAL")
        self.assertEqual(nosig, {"send_flags"})


if __name__ == "__main__":
    unittest.main()
