"""Builds examples/minecraft once per test run (`-O2 --leak-check`), cached by
a hash of its sources, the standard library and the compiler; and starts
the server for a test.

The build is the slow part (about 15 s); every test of tests/minecraft
shares it.  Under ./ci.sh it takes a token of the job server
(tests/jobserver.py) while it runs.  `CHARMI_MC_BINARY` points the tests
at a binary built elsewhere.
"""

import fcntl
import hashlib
import os
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import jobserver  # noqa: E402
PKG = os.path.join(ROOT, "examples", "minecraft")
_BINARY = None


def _source_hash():
    h = hashlib.sha256()
    for top in (os.path.join(PKG, "src"), os.path.join(ROOT, "std"), os.path.join(ROOT, "charmi0")):
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames.sort()
            for name in sorted(filenames):
                if name.endswith((".charmi", ".py")):
                    path = os.path.join(dirpath, name)
                    h.update(path[len(ROOT):].encode())
                    with open(path, "rb") as f:
                        h.update(f.read())
    with open(os.path.join(PKG, "charmi.toml"), "rb") as f:
        h.update(f.read())
    return h.hexdigest()[:16]


def binary():
    """The server executable, built if needed."""
    global _BINARY
    if _BINARY is not None:
        return _BINARY
    pre = os.environ.get("CHARMI_MC_BINARY", "")
    if pre:
        _BINARY = pre
        return pre
    out_dir = os.path.join(tempfile.gettempdir(), "charmi-minecraft-" + _source_hash())
    os.makedirs(out_dir, exist_ok=True)
    exe = os.path.join(out_dir, "minecraft")
    with open(os.path.join(out_dir, "lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.exists(exe):
            env = dict(os.environ)
            env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
            t0 = time.time()
            with jobserver.token():  # one job of ./ci.sh's job server (tests/jobserver.py)
                proc = subprocess.run([sys.executable, "-m", "charmi0", "build", "-O2", "--leak-check", "-o",
                                       exe + ".tmp"], cwd=PKG, env=env, capture_output=True, text=True, timeout=600,
                                      stdin=subprocess.DEVNULL)
            if proc.returncode != 0:
                raise RuntimeError("building examples/minecraft failed:\n" + proc.stdout + proc.stderr)
            os.replace(exe + ".tmp", exe)
            sys.stderr.write(f"[tests/minecraft: built the server in {time.time() - t0:.1f} s]\n")
    _BINARY = exe
    return exe


class Server:
    """The server on a free port: `port`; `stop()` / `eof()` end it and
    return (exit status, stdout, stderr)."""

    def __init__(self, *args):
        self.proc = subprocess.Popen([binary(), "--port", "0"] + list(args), stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True)
        line = self.proc.stdout.readline()
        if not line.startswith("listening on "):
            self.proc.kill()
            out, err = self.proc.communicate(timeout=10)
            raise RuntimeError(f"the server did not start: {line!r}{out}{err}")
        self.port = int(line.strip().rsplit(":", 1)[1])
        self.first = line

    def command(self, line):
        self.proc.stdin.write(line + "\n")
        self.proc.stdin.flush()

    def _finish(self, timeout):
        try:
            out, err = self.proc.communicate(timeout=timeout)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            out, err = self.proc.communicate(timeout=10)
            return -9, self.first + out, err
        return self.proc.returncode, self.first + out, err

    def stop(self, timeout=10):
        self.command("stop")
        return self._finish(timeout)

    def eof(self, timeout=10):
        # `communicate` closes stdin: the end of the server's input
        return self._finish(timeout)

    def kill(self):
        if self.proc.poll() is None:
            self.proc.kill()
            self.proc.communicate(timeout=10)

    def __enter__(self):
        return self

    def __exit__(self, *exc):
        self.kill()


def check_clean_exit(test, result):
    """Exit 0, `connections: opened N, disconnected N` last with equal
    counts, nothing on stderr (no leak line)."""
    rc, out, err = result
    test.assertEqual(rc, 0, f"exit status {rc}\nstdout:\n{out}\nstderr:\n{err}")
    test.assertEqual(err, "", "stderr is not empty (a leak?)")
    last = out.strip().splitlines()[-1]
    test.assertRegex(last, r"^connections: opened \d+, disconnected \d+$")
    a, b = [int(x) for x in last.replace(",", "").split() if x.isdigit()]
    test.assertEqual(a, b, last)
    return a
