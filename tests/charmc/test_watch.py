"""`charmi watch` (phase 12i, D-2067 / D-2068) from the outside: the watcher sees saves, rename-saves and new
directories, ignores editors' temporary files and target/, turns a burst of saves into one run, cancels a `run` in
progress (its program too), exits when the package is removed, and refuses commands it cannot repeat.

Most tests watch `fmt --check` (milliseconds per run, so the runs are easy to count): each finished run prints
`Waiting for changes...` on stderr.

    uv run python -m unittest tests.charmc.test_watch   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import queue
import shutil
import signal
import subprocess
import sys
import tempfile
import threading
import time
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0
WAITING = "Waiting for changes..."
MAIN = 'pub fn main(env: Env) !void {\n    var o = env.stdout()\n    o.write_all("hi\\n")?\n    env.finish()\n    Ok()\n}\n'


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


class Watcher:
    """A running `charmi watch`: its stderr lines arrive on a queue (read by a thread)."""

    def __init__(self, cwd: str, env: dict[str, str], *args: str) -> None:
        # Its own session, so stop() can send SIGINT to the whole group as a terminal's Ctrl-C does.
        self.proc = subprocess.Popen([*_compiler.command(), "watch", "--no-clear", *args], cwd=cwd, env=env,
                                     stdin=subprocess.DEVNULL, stdout=subprocess.DEVNULL, stderr=subprocess.PIPE,
                                     text=True, start_new_session=True)
        self.lines: queue.Queue[str] = queue.Queue()
        self.seen: list[str] = []
        threading.Thread(target=self._read, daemon=True).start()

    def _read(self) -> None:
        assert self.proc.stderr is not None
        for line in self.proc.stderr:
            self.lines.put(line.rstrip("\n"))
        self.lines.put("<eof>")

    def wait_for(self, text: str, timeout: float = TIMEOUT) -> None:
        """Until a stderr line equal to `text` (fails on timeout or exit)."""
        end = time.monotonic() + timeout
        while True:
            left = end - time.monotonic()
            if left <= 0:
                raise AssertionError(f"no {text!r} within {timeout} s; saw {self.seen}")
            try:
                line = self.lines.get(timeout=left)
            except queue.Empty:
                continue
            self.seen.append(line)
            if line == text:
                return
            if line == "<eof>":
                raise AssertionError(f"watch exited before {text!r}; saw {self.seen}")

    def quiet_for(self, seconds: float) -> list[str]:
        """The lines that arrive within `seconds`."""
        got: list[str] = []
        end = time.monotonic() + seconds
        while (left := end - time.monotonic()) > 0:
            try:
                got.append(self.lines.get(timeout=left))
            except queue.Empty:
                break
        self.seen.extend(got)
        return got

    def stop(self) -> None:
        if self.proc.poll() is None:
            os.killpg(self.proc.pid, signal.SIGINT)
            try:
                self.proc.wait(timeout=10)
            except subprocess.TimeoutExpired:
                self.proc.kill()
                self.proc.wait()


class WatchTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-watch-")
        self.home = os.path.join(self.tmp, "home")
        os.makedirs(self.home)
        self.pkg = os.path.join(self.tmp, "app")
        os.makedirs(os.path.join(self.pkg, "src"))
        self.write("charmi.toml", '[package]\nname = "watchapp"\n')
        self.write("src/main.charmi", MAIN)
        self.env = dict(os.environ, HOME=self.home, XDG_CACHE_HOME=os.path.join(self.home, ".cache"))
        self.watchers: list[Watcher] = []

    def tearDown(self) -> None:
        for w in self.watchers:
            w.stop()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, rel: str, text: str) -> None:
        path = os.path.join(self.pkg, rel)
        os.makedirs(os.path.dirname(path), exist_ok=True)
        with open(path, "w", encoding="utf-8") as f:
            f.write(text)

    def watch(self, *args: str) -> Watcher:
        w = Watcher(self.pkg, self.env, *args)
        self.watchers.append(w)
        return w

    def charmi(self, *args: str) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), *args], cwd=self.pkg, env=self.env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)

    def test_runs_again_on_save(self) -> None:
        w = self.watch("fmt", "--check")
        w.wait_for(WAITING)
        self.assertEqual(w.seen[0], "[Running charmi fmt --check]")
        self.assertRegex(w.seen[1], r"^\[Finished: ok in \d+\.\d\ds\]$")
        self.assertEqual(w.seen[2:], [WAITING])
        self.write("src/main.charmi", MAIN + "\n// edited\n")
        w.wait_for(WAITING, 10)
        # From a subdirectory: the package's root is watched (the nearest charmi.toml).
        w2 = Watcher(os.path.join(self.pkg, "src"), self.env, "fmt", "--check")
        self.watchers.append(w2)
        w2.wait_for(WAITING)
        self.write("charmi.toml", '[package]\nname = "watchapp"\n# edited\n')
        w2.wait_for(WAITING, 10)

    def test_ignored_files_start_no_run(self) -> None:
        w = self.watch("fmt", "--check")
        w.wait_for(WAITING)
        for rel in ("src/main.charmi~", "src/.#main.charmi", "src/.main.charmi.swp", "src/main.charmi.swp",
                    "target/dev/app", ".git/index", "src/4913"):
            self.write(rel, "x")
        self.assertEqual(w.quiet_for(1.0), [])

    def test_gitignored_files_start_no_run(self) -> None:
        # Unit 1's backlog: the root's .gitignore is honoured (a program writing logs under the
        # package no longer restarts itself).
        self.write(".gitignore", "*.log\n/data/\n")
        w = self.watch("fmt", "--check")
        w.wait_for(WAITING)
        for rel in ("server.log", "src/x.log", "data/db"):
            self.write(rel, "x")
        self.assertEqual(w.quiet_for(1.0), [])
        self.write("src/data", "not ignored: /data/ is a directory at the root")
        w.wait_for(WAITING, 10)

    def test_rename_save_and_new_directory(self) -> None:
        w = self.watch("fmt", "--check")
        w.wait_for(WAITING)
        # An editor's atomic save: write a temporary file, rename it over the original.
        self.write("src/.main.charmi.tmp", MAIN + "// saved\n")
        os.rename(os.path.join(self.pkg, "src/.main.charmi.tmp"), os.path.join(self.pkg, "src/main.charmi"))
        w.wait_for(WAITING, 10)
        # A new directory and a file in it.
        self.write("src/net/client.charmi", "pub fn f() u32 { 1 }\n")
        w.wait_for(WAITING, 10)

    def test_burst_of_saves_is_one_run(self) -> None:
        w = self.watch("fmt", "--check")
        w.wait_for(WAITING)
        start = len(w.seen)
        for i in range(100):
            self.write("src/main.charmi", MAIN + f"// save {i}\n")
        w.wait_for(WAITING, 10)
        w.quiet_for(1.5)
        runs = [line for line in w.seen[start:] if line.startswith("[Running ")]
        self.assertEqual(runs, ["[Running charmi fmt --check]"], w.seen)

    def test_removed_package_ends_the_watch(self) -> None:
        w = self.watch("fmt", "--check")
        w.wait_for(WAITING)
        shutil.rmtree(self.pkg)
        w.wait_for("<eof>", 10)
        self.assertEqual(w.proc.wait(timeout=10), 1)
        self.assertIn("error: the watched directory `", w.seen[-3])
        self.assertTrue(w.seen[-3].endswith("/app` is gone"), w.seen)
        self.assertEqual(w.seen[-2], " = help: nothing is left to watch; start `charmi watch` again in the package")

    @unittest.skipUnless(sys.platform.startswith("linux"), "the program's process is found through /proc (D-2067)")
    def test_change_cancels_run(self) -> None:
        pidfile = os.path.join(self.tmp, "pid")
        prog = ("import std.time.Duration\n\npub fn main(env: Env) !void {\n"
                f'    let _ = env.fs().write_file("{pidfile}", "started")\n'
                "    loop { env.clock().sleep(Duration.from_millis(50)) }\n}\n")
        self.write("src/main.charmi", prog)
        w = self.watch("run")
        end = time.monotonic() + TIMEOUT
        while not os.path.exists(pidfile) and time.monotonic() < end:
            # A finished run here means the program did not build.
            self.assertNotIn(WAITING, w.quiet_for(0.05))
        self.assertTrue(os.path.exists(pidfile), w.seen)
        progs = self.programs()
        self.assertEqual(len(progs), 1, progs)
        os.remove(pidfile)
        self.write("src/main.charmi", prog + "// edited\n")
        w.wait_for("Files changed: restarting", 10)
        # The old program is stopped and a new one started.
        end = time.monotonic() + TIMEOUT
        while not os.path.exists(pidfile) and time.monotonic() < end:
            self.assertNotIn(WAITING, w.quiet_for(0.05))
        self.assertTrue(os.path.exists(pidfile), w.seen)
        now = self.programs()
        self.assertNotIn(progs[0], now)
        self.assertEqual(len(now), 1, now)
        # Ctrl-C (SIGINT to the group) ends the watch and the program.
        w.stop()
        time.sleep(0.5)
        self.assertEqual(self.programs(), [])

    def programs(self) -> list[int]:
        """The pids of the running executables of this test's watch (`charmi run` starts a copy in a temporary
        directory of its own: /tmp/charmc-run-PID_N/watchapp), zombies left out."""
        out = []
        for d in os.listdir("/proc"):
            if not d.isdigit():
                continue
            try:
                exe = os.readlink(f"/proc/{d}/exe")
                with open(f"/proc/{d}/stat", encoding="utf-8") as f:
                    state = f.read().rsplit(")", 1)[1].split()[0]
            except OSError:
                continue
            if exe.endswith("/watchapp") and self.in_test(int(d)) and state != "Z":
                out.append(int(d))
        return out

    def in_test(self, pid: int) -> bool:
        """Whether process `pid` is in the session of one of this test's watchers (a program whose parent died
        stays in it, so an orphan is found too)."""
        try:
            return os.getsid(pid) in {w.proc.pid for w in self.watchers}
        except OSError:
            return False

    def test_refusals_and_help(self) -> None:
        r = self.charmi("watch", "fetch")
        self.assertEqual((r.returncode, r.stderr), (2, "error: `charmi watch` cannot repeat `fetch`\n"
                                                        " = help: watch repeats check, build, run, test, bench and fmt\n"))
        r = self.charmi("watch", "--poll", "test")
        self.assertEqual(r.returncode, 2)
        self.assertTrue(r.stderr.startswith("error: unknown option `--poll` of `charmi watch`"), r.stderr)
        r = self.charmi("help", "watch")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("usage: charmi watch [--no-clear] [-q] [CMD [ARGS...]]"), r.stdout)
        self.assertEqual(self.charmi("watch", "--help").stdout, r.stdout)
        self.assertIn("watch [CMD]", self.charmi("help").stdout)
        # cargo-watch's `--` before the command.
        r = self.charmi("watch", "--", "fetch")
        self.assertEqual(r.returncode, 2)
        self.assertIn("cannot repeat `fetch`", r.stderr)
        # `--help` after the command: the command's help, once.
        r = self.charmi("watch", "test", "--help")
        self.assertEqual(r.returncode, 0)
        self.assertTrue(r.stdout.startswith("usage: charmi test"), r.stdout)
        # Outside a package with no FILE: refused, not a watch of the directory.
        empty = os.path.join(self.tmp, "empty")
        os.makedirs(empty)
        r = subprocess.run([*_compiler.command(), "watch"], cwd=empty, env=self.env, stdin=subprocess.DEVNULL,
                           capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual((r.returncode, r.stderr), (2, "error: `charmi watch` works on a package, and there is no "
                                                        "charmi.toml here or above\n = help: make a package with "
                                                        "`charmi init`, or name a file: `charmi watch run hello.charmi`\n"))


if __name__ == "__main__":
    unittest.main()
