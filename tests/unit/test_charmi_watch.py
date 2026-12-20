"""`charmi watch`, run as a user runs it: the tree's own compiler (build/bin/charmi, `./x build`) in a fresh
package made by `charmi new`, outside the repository.

Each step waits for the line watch prints after it (`Waiting for changes...`, `[Run 2, changed ...]`), never for
a time: the deadline only stops a hung watch."""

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

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import compiler as xcompiler  # noqa: E402

CHARMC = xcompiler.BINARY
TIMEOUT = 300  # only stops a hung compile or watch
BROKEN = 'pub fn main(env: &Env) !void {\n    let n: i32 = "seven"\n}\n'
STOPPED = 130


class Watch:
    """A running `charmi watch` whose output and standard error are read line by line, each by a thread (a
    `select` on a buffered text stream misses the lines already in its buffer)."""

    def __init__(self, cwd: str, *words: str):
        self.proc = subprocess.Popen([CHARMC, "watch", *words], cwd=cwd, env=xcompiler.own_std_env(),
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        self.lines = {"stdout": queue.Queue(), "stderr": queue.Queue()}
        for name, stream in (("stdout", self.proc.stdout), ("stderr", self.proc.stderr)):
            threading.Thread(target=self.pump, args=(stream, self.lines[name]), daemon=True).start()
        self.seen: list[str] = []

    @staticmethod
    def pump(stream, lines: queue.Queue):
        for line in stream:
            lines.put(line)
        lines.put(None)

    def wait_for(self, text: str, stdout: bool = False) -> str:
        """Reads standard error (or output) until a line holds `text`; that line."""
        lines = self.lines["stdout" if stdout else "stderr"]
        deadline = time.monotonic() + TIMEOUT
        while (left := deadline - time.monotonic()) > 0:
            try:
                line = lines.get(timeout=left)
            except queue.Empty:
                break
            if line is None:
                break
            self.seen.append(line)
            if text in line:
                return line
        raise AssertionError(f"no line holds {text!r}; watch printed:\n{''.join(self.seen)}")

    def stop(self) -> int:
        """Ctrl-C; the status, once every line watch printed is in `seen`."""
        self.proc.send_signal(signal.SIGINT)
        status = self.proc.wait(timeout=TIMEOUT)
        while (line := self.lines["stderr"].get(timeout=TIMEOUT)) is not None:
            self.seen.append(line)
        return status


@unittest.skipUnless(os.access(CHARMC, os.X_OK), "build/bin/charmi is not built (`./x build`)")
class WatchTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmi-watch-")
        self.addCleanup(shutil.rmtree, self.tmp)
        made = subprocess.run([CHARMC, "new", "app", "--no-git"], cwd=self.tmp, env=xcompiler.own_std_env(),
                              capture_output=True, text=True, timeout=TIMEOUT, check=False)
        self.assertEqual(made.returncode, 0, made.stderr)
        self.pkg = os.path.join(self.tmp, "app")
        self.main = os.path.join(self.pkg, "src", "main.charmi")

    def save(self, text: str):
        with open(self.main, "w", encoding="utf-8") as f:
            f.write(text)

    def test_a_save_checks_again_and_the_build_outputs_do_not(self):
        watch = Watch(self.pkg)
        try:
            watch.wait_for("[Running charmi check]")
            self.assertEqual(watch.wait_for("[Finished"), "[Finished: ok]\n")
            watch.wait_for("Waiting for changes...")
            self.save(BROKEN)
            self.assertEqual(watch.wait_for("[Run 2"), "[Run 2, changed src/main.charmi]\n")
            self.assertEqual(watch.wait_for("[Finished"), "[Finished: failed (exit 1)]\n")
            watch.wait_for("Waiting for changes...")
        finally:
            status = watch.stop()
        self.assertEqual(status, STOPPED)
        self.assertNotIn("[Run 3", "".join(watch.seen))

    def test_a_save_restarts_a_running_program(self):
        self.save('pub fn main(env: &Env) !void {\n    env.stdout().write_all("up\\n")?\n'
                  '    loop {}\n}\n')
        watch = Watch(self.pkg, "run")
        try:
            watch.wait_for("[Running charmi run]")
            watch.wait_for("up", stdout=True)
            self.save('pub fn main(env: &Env) !void {\n    env.stdout().write_all("again\\n")?\n}\n')
            watch.wait_for("[Run 2, changed src/main.charmi]")
            self.assertEqual(watch.wait_for("[Finished"), "[Finished: ok]\n")
            watch.wait_for("again", stdout=True)
        finally:
            status = watch.stop()
        self.assertEqual(status, STOPPED)

    def test_a_command_line_charmi_refuses_is_refused_before_anything_runs(self):
        typo = subprocess.run([CHARMC, "watch", "tset"], cwd=self.pkg, env=xcompiler.own_std_env(),
                              capture_output=True, text=True, timeout=TIMEOUT, check=False)
        self.assertEqual(typo.returncode, 2, typo.stderr)
        self.assertIn("test", typo.stderr)
        self.assertNotIn("[Running", typo.stderr)
        itself = subprocess.run([CHARMC, "watch", "watch"], cwd=self.pkg, env=xcompiler.own_std_env(),
                                capture_output=True, text=True, timeout=TIMEOUT, check=False)
        self.assertEqual(itself.returncode, 2)
        self.assertIn("cannot watch itself", itself.stderr)


if __name__ == "__main__":
    unittest.main()
