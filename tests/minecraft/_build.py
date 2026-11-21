"""Builds examples/minecraft once per test run (`-O2 --leak-check`), cached by
a hash of its sources, the standard library and the compiler; and starts
the server for a test.

The build is the slow part (about 15 s); every test of tests/minecraft
shares it.  Under ./ci.sh it takes a token of the job server
(tests/jobserver.py) while it runs.  `CHARMI_MC_BINARY` points the tests
at a binary built elsewhere.  `bot_binary()` builds the bots
(examples/minecraft/bot) the same way (`CHARMI_MC_BOT_BINARY`).

`CHARMI_MC_STATIC=1` (ci.sh's `static` stage, phase 7e, decisions D-459)
builds the server and the bots with `--static`: one self-contained
executable each, std.crypto linked against OpenSSL built for LLVM-libc.  The
cache key then includes the static flag and the `VERSION` of the LLVM-libc and
OpenSSL entries in use, and `check_static` says whether a binary is static.
"""

import fcntl
import hashlib
import os
import shutil
import signal
import subprocess
import sys
import tempfile
import time

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, os.path.join(ROOT, "tests"))
import jobserver  # noqa: E402
import compiler  # noqa: E402

compiler.use_private_tmp("minecraft-tmp-")  # every test imports this: temp files never land in /tmp
PKG = os.path.join(ROOT, "examples", "minecraft")
_BINARY = None


BOT_PKG = os.path.join(PKG, "bot")
_BOT_BINARY = None


def static_build():
    return os.environ.get("CHARMI_MC_STATIC", "") == "1"


def _entry_versions():
    """The `VERSION` texts of the LLVM-libc and OpenSSL entries a static build
    uses (they are inputs of the executable)."""
    sys.path.insert(0, ROOT)
    out = []
    root = os.environ.get("CHARMI_LLVM_LIBC_CACHE", "").strip() or os.path.join(
        os.environ.get("XDG_CACHE_HOME", "") or os.path.expanduser("~/.cache"), "charmc", "llvm-libc")

    def newest(openssl: bool) -> str:
        found = []
        try:
            names = os.listdir(root)
        except OSError:
            return ""
        for name in names:
            marker = os.path.join(root, name, "COMPLETE")
            # the cache also holds awslc-/sqlite- entries: an LLVM-libc is the one with lib/libc.a
            wanted = name.startswith("openssl-") if openssl else os.path.isfile(os.path.join(root, name, "lib", "libc.a"))
            if wanted and "-x86_64-" in name and os.path.isfile(marker):
                found.append((os.path.getmtime(marker), os.path.join(root, name)))
        return max(found)[1] if found else ""

    libc, ossl = newest(False), newest(True)
    for d in (libc, ossl):
        try:
            with open(os.path.join(d, "VERSION"), encoding="utf-8") as f:
                out.append(f.read())
        except OSError:
            out.append("none:" + d)
    return out


def check_static(exe):
    """Whether `exe` is a static executable (no program interpreter): a
    static-PIE, the default of `--static` (phase 7f, D-503)."""
    if shutil.which("readelf") is None:
        return True
    out = subprocess.run(["readelf", "-l", exe], capture_output=True, text=True).stdout
    head = subprocess.run(["readelf", "-h", exe], capture_output=True, text=True).stdout
    return "INTERP" not in out and "DYN (Position-Independent Executable file)" in head


def _source_hash(pkg):
    h = hashlib.sha256()
    if static_build():
        h.update(b"static\n")
        for v in _entry_versions():
            h.update(v.encode())
    h.update(compiler.identity().encode() + b"\n")  # charmc's path holds its sources' hash (D-1374)
    tops = [os.path.join(PKG, "src"), os.path.join(ROOT, "std")]
    if pkg != PKG:
        tops.insert(0, os.path.join(pkg, "src"))
    for top in tops:
        for dirpath, dirnames, filenames in os.walk(top):
            dirnames.sort()
            for name in sorted(filenames):
                if name.endswith((".charmi", ".py", ".json")):
                    path = os.path.join(dirpath, name)
                    h.update(path[len(ROOT):].encode())
                    with open(path, "rb") as f:
                        h.update(f.read())
    with open(os.path.join(pkg, "charmi.toml"), "rb") as f:
        h.update(f.read())
    return h.hexdigest()[:16]


def _build(pkg, name):
    """Builds the package `pkg` (`-O2 --leak-check`) into a cache directory
    keyed by its sources' hash; the executable's path."""
    out_dir = os.path.join(tempfile.gettempdir(), f"charmi-{name}-" + _source_hash(pkg))
    os.makedirs(out_dir, exist_ok=True)
    exe = os.path.join(out_dir, name)
    with open(os.path.join(out_dir, "lock"), "w") as lock:
        fcntl.flock(lock, fcntl.LOCK_EX)
        if not os.path.exists(exe):
            env = dict(os.environ)
            env["PYTHONPATH"] = ROOT + os.pathsep + env.get("PYTHONPATH", "")
            t0 = time.time()
            with jobserver.token():  # one job of ./ci.sh's job server (tests/jobserver.py)
                cmd = compiler.command() + ["build", "-O2", "--leak-check"]
                if static_build():
                    cmd.append("--static")
                proc = subprocess.run(cmd + ["-o", exe + ".tmp"], cwd=pkg, env=env, capture_output=True, text=True,
                                      timeout=600 * max(1.0, float(os.environ.get("CHARMI_TIMEOUT_SCALE", "1") or "1")), stdin=subprocess.DEVNULL)
            if proc.returncode != 0:
                raise RuntimeError(f"building {os.path.relpath(pkg, ROOT)} failed:\n" + proc.stdout + proc.stderr)
            os.replace(exe + ".tmp", exe)
            kind = ", static" if static_build() else ""
            sys.stderr.write(f"[tests/minecraft: built {name} in {time.time() - t0:.1f} s{kind}, "
                             f"{os.path.getsize(exe)} bytes]\n")
            if static_build() and not check_static(exe):
                raise RuntimeError(f"{name} was built with --static but has a program interpreter")
    return exe


def binary():
    """The server executable, built if needed."""
    global _BINARY
    if _BINARY is not None:
        return _BINARY
    pre = os.environ.get("CHARMI_MC_BINARY", "")
    _BINARY = pre if pre else _build(PKG, "minecraft")
    return _BINARY


def bot_binary():
    """The bots' executable (examples/minecraft/bot), built if needed."""
    global _BOT_BINARY
    if _BOT_BINARY is not None:
        return _BOT_BINARY
    pre = os.environ.get("CHARMI_MC_BOT_BINARY", "")
    _BOT_BINARY = pre if pre else _build(BOT_PKG, "minecraft-bot")
    return _BOT_BINARY


def _child_setup(preexec):
    """The server starts with the stop signals at their default actions: a
    background job of a non-interactive shell (ci.sh's stages) inherits
    SIGINT ignored, and std.os.signal keeps an ignored signal ignored
    (D-2643), so Ctrl-C would never reach it.  Then `preexec`, if any."""

    def run():
        for s in (signal.SIGINT, signal.SIGTERM, signal.SIGHUP):
            signal.signal(s, signal.SIG_DFL)
        if preexec is not None:
            preexec()

    return run


class Server:
    """The server on a free port: `port`; `stop()` / `eof()` end it and
    return (exit status, stdout, stderr).  Without a `--world` argument it
    saves into a fresh temporary directory (`world`, removed with the
    server); `preexec` runs in the child before exec (resource limits)."""

    def __init__(self, *args, preexec=None, binary_path=None):
        args = list(args)
        self.own_world = None
        if "--world" not in args:
            self.own_world = tempfile.mkdtemp(prefix="charmi-mc-world-")
            args += ["--world", self.own_world]
        self.world = args[args.index("--world") + 1]
        self.proc = subprocess.Popen([binary_path or binary(), "--port", "0"] + args, stdin=subprocess.PIPE,
                                     stdout=subprocess.PIPE, stderr=subprocess.PIPE, text=True,
                                     preexec_fn=_child_setup(preexec))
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

    def wait_exit(self, timeout=10):
        """Waits for the server to stop by itself (a signal) with stdin still
        open: `_finish` closes stdin, an end of input that also stops the
        server and would race the signal."""
        try:
            self.proc.wait(timeout=timeout)
        except subprocess.TimeoutExpired:
            pass
        return self._finish(10)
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
        if self.own_world is not None:
            shutil.rmtree(self.own_world, ignore_errors=True)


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
