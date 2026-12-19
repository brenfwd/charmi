"""Std.net and std.event.

* StressTests: tests/run/net_stress.charmi (1,000 serial loopback
  connections, a `Poller` with 200 registered connections, no descriptor
  leak) runs in under 5 s.
* CompileTests: `Events(0)` is its `@compile_error` (C0005) with a note at
  the user's instantiation; F0204 stops an x86-64 macOS or Windows
  `--target` with std.net in the module graph (6h added the kqueue backend
  for aarch64 macOS); the epoll and kqueue calls stay behind std.event's
  private backend functions and the socket flags behind std.sys's per-OS
  functions (the seam).
* A `main(env: Env)` program that never imports std.net or std.event does
  not load them (std.env imports only std.netcap): checked with a
  copy of std whose net and event modules do not parse.
"""

from __future__ import annotations

import os
import re
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

from tests.procs import run_cpu, performance  # noqa: E402

REPO = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))


def charmi(args: list[str]) -> subprocess.CompletedProcess:
    env = dict(os.environ)
    old = env.get("PYTHONPATH", "")
    env["PYTHONPATH"] = REPO if old == "" else REPO + os.pathsep + old
    return subprocess.run(compiler.command() + args, cwd=REPO, env=env,
                          stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=600)


def more_descriptors() -> None:
    """preexec_fn: at least 1,024 descriptors (macOS's default soft limit is 256)."""
    import resource
    soft, hard = resource.getrlimit(resource.RLIMIT_NOFILE)
    want = 4096 if hard == resource.RLIM_INFINITY else min(hard, 4096)
    if soft != resource.RLIM_INFINITY and soft < want:
        resource.setrlimit(resource.RLIMIT_NOFILE, (want, hard))


class StressTests(unittest.TestCase):
    @performance
    def test_stress_under_five_cpu_seconds(self):
        with tempfile.TemporaryDirectory() as tmp:
            exe = os.path.join(tmp, "stress")
            r = charmi(["build", os.path.join(REPO, "tests", "run", "net_stress.charmi"), "-o", exe])
            self.assertEqual(r.returncode, 0, r.stderr)
            p, took = run_cpu([exe], capture_output=True, text=True, timeout=60, stdin=subprocess.DEVNULL,
                              preexec_fn=more_descriptors)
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

    def test_events_zero_is_c0005(self):
        src = self.write("ev0.charmi", "import std.event\n"
                         "pub fn main() void {\n    let e = event.Events(0).init()\n    let _ = e.len()\n}\n")
        r = charmi(["check", src])
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("error[C0005]: Events needs room for at least one event", r.stderr)
        self.assertIn("ev0.charmi:3:", r.stderr)
        self.assertEqual(r.stderr.count("error["), 1)

    @gap("compiler/src/cli/TODO.md", "`--target T`: cross builds")
    def test_f0204_for_unsupported_targets(self):
        # Aarch64 macOS builds std.net (kqueue); x86-64
        # macOS and Windows stay F0204.
        src = self.write("netprog.charmi", "import std.net\npub fn main(env: Env) void { env.finish() }\n")
        obj = os.path.join(self.tmp.name, "x.o")
        r = charmi(["build", src, "--target", "aarch64-apple-darwin", "--emit-obj", obj])
        self.assertEqual(r.returncode, 0, r.stderr)
        for triple in ("x86_64-apple-darwin", "x86_64-pc-windows-msvc"):
            r = charmi(["build", src, "--target", triple, "--emit-obj", obj])
            self.assertNotEqual(r.returncode, 0)
            self.assertIn("error[F0204]", r.stderr)

    @gap("compiler/src/sema/TODO.md", "not implemented: `@embed_dir` in a program that does not import `std.embed`")
    def test_env_program_does_not_load_net(self):
        lib = os.path.join(self.tmp.name, "std")
        shutil.copytree(os.path.join(REPO, "std"), lib)
        for name in ("net.charmi", "event.charmi", "fiber.charmi", "os/signal.charmi"):
            with open(os.path.join(lib, name), "w", encoding="utf-8") as f:
                f.write("this does not parse (\n")
        src = self.write("hello.charmi", "pub fn main(env: Env) !void {\n    errdefer env.finish()\n"
                         "    var o = env.stdout()\n    o.print(\"hi\\n\")?\n    env.finish()\n    Ok({})\n}\n")
        r = charmi(["check", src, "--stdlib", lib])
        self.assertEqual(r.returncode, 0, r.stderr)
        net = self.write("usesnet.charmi", "import std.net\npub fn main(env: Env) void { env.finish() }\n")
        r = charmi(["check", net, "--stdlib", lib])
        self.assertNotEqual(r.returncode, 0)

    @gap("compiler/src/sema/TODO.md", "not implemented: `@embed_dir` in a program that does not import `std.embed`")
    def test_sync_program_does_not_load_fiber(self):
        # std.sync must not import std.fiber (the actor lives in std.sync.actor, imported by its users).
        lib = os.path.join(self.tmp.name, "std")
        shutil.copytree(os.path.join(REPO, "std"), lib)
        for name in ("fiber.charmi", "sync/actor.charmi"):
            with open(os.path.join(lib, name), "w", encoding="utf-8") as f:
                f.write("this does not parse (\n")
        src = self.write("usesync.charmi", "import std.sync.Mutex\npub fn main(env: Env) void { env.finish() }\n")
        r = charmi(["check", src, "--stdlib", lib])
        self.assertEqual(r.returncode, 0, r.stderr)

    def test_os_facts_behind_the_seam(self):
        # 6h swaps the backend without touching a `pub` signature.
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
        ev = functions_using(os.path.join(REPO, "std", "event.charmi"), r"linux\.(epoll_\w+|eventfd\w*)\(")
        self.assertEqual(ev, {"epoll_init", "epoll_ctl_of", "epoll_wait_of", "eventfd_waker_init"})
        kq = functions_using(os.path.join(REPO, "std", "event.charmi"), r"macos\.(kqueue|kevent)\(")
        self.assertEqual(kq, {"kq_init", "kq_change", "kq_wait"})
        nosig = functions_using(os.path.join(REPO, "std", "net.charmi"), r"MSG_NOSIGNAL|SO_NOSIGPIPE|accept4")
        self.assertEqual(nosig, set())
        with open(os.path.join(REPO, "std", "sys", "linux.charmi"), encoding="utf-8") as f:
            code = [line.split("//")[0] for line in f]
        uses = [c.strip() for c in code
                if "MSG_NOSIGNAL" in c and "const MSG_NOSIGNAL" not in c and "testing." not in c]
        self.assertEqual(uses, ["pub(package) fn send_flags() i32 { MSG_NOSIGNAL }"])


if __name__ == "__main__":
    unittest.main()
