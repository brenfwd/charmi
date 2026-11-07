"""Forked compiler processes for the test drivers (tests/run_tests.py,
examples/check.py).

Starting ``python -m charmi0`` costs about a quarter of a small compile:
the interpreter, then importing charmi0 and llvmlite.  ``CompileServer``
starts this file once as a server process that imports them and then
forks one child per compile; the child runs ``charmi0.__main__.main(argv)``
exactly as ``python -m charmi0 ARGV`` would -- in its own process (so no
state carries over from one compile to the next and its memory is freed
when it exits), with the working directory asked for, standard input
``/dev/null`` and standard output and error in files -- and exits with
main's status.  ``CompileServer.run`` waits for it with a timeout, after
which the child's whole process group (the linker, the test executables
of ``charmi0 test``) is killed.  The children's groups are the server's
to stop: on SIGTERM, SIGHUP or SIGINT (unless it started with SIGINT
ignored, as ./ci.sh's stages do) the server kills every running child's
group and exits, and when the client goes away (end of its input) it kills
them too.

The children are forked from the server's main thread, the only thread it
has.  ``available()`` is False where ``os.fork`` does not exist; the
drivers then start ``python -m charmi0`` per compile as before.

Protocol (JSON lines; client -> server on the server's standard input,
server -> client on its standard output)::

    {"id": N, "argv": [...], "cwd": DIR, "stdout": PATH, "stderr": PATH}
        (optionally "env": {NAME: VALUE} to add to the child's environment,
        "hooks": {...}, tests/corpus_hooks.py, and "phases_path": PATH,
        the child's CHARMI0_PHASES_REACHED -- the stages it reached and the
        codes it rendered, phase 8b, decisions D-484)
    {"kill": N}
    -> {"id": N, "pid": PID}          once the child runs
    -> {"id": N, "status": WAITSTATUS, "cpu": SECONDS} once it exited
       (os.wait4's status; the CPU time of the child and the processes it
       waited for)
"""

from __future__ import annotations

import json
import os
import select
import signal
import subprocess
import sys
import threading

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(HERE)


def available() -> bool:
    return hasattr(os, "fork") and os.environ.get("CHARMI_NO_FORKSERVER", "") == ""


# ---------------------------------------------------------------------------
# Server


def preload() -> None:
    """Import everything a compile imports (the driver imports the stages
    lazily) and initialize LLVM's native target, as every compile does."""
    import llvmlite.binding  # noqa: F401
    import charmi0.__main__  # noqa: F401
    from charmi0 import (borrow, callgraph, checkcache, cir, codegen, comptime, debuginfo, diagnostics,  # noqa: F401
                         driver, embed, hir, lexer, linearity, lower, macros, parser, project,
                         ranges, reflect, resolve, sema, testrun, types)
    codegen.init_llvm(False)


# The dispositions the server started with (what a ``python -m charmi0``
# started in its place would have), restored in each child.
STOP_SIGNALS = (signal.SIGINT, signal.SIGTERM, signal.SIGHUP)
inherited: dict[int, object] = {}


def child(req: dict, close_fds: list[int]) -> None:
    """In the forked child: become ``python -m charmi0 ARGV`` and exit."""
    status = 1
    try:
        for fd in close_fds:
            try:
                os.close(fd)
            except OSError:
                pass
        signal.set_wakeup_fd(-1)
        signal.signal(signal.SIGCHLD, signal.SIG_DFL)
        for sig, how in inherited.items():
            signal.signal(sig, how)  # type: ignore[arg-type]
        signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
        signal.signal(signal.SIGPIPE, signal.SIG_IGN)  # as the interpreter sets it at start-up
        os.setpgid(0, 0)
        devnull = os.open(os.devnull, os.O_RDONLY)
        out = os.open(req["stdout"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        err = os.open(req["stderr"], os.O_WRONLY | os.O_CREAT | os.O_TRUNC, 0o644)
        os.dup2(devnull, 0)
        os.dup2(out, 1)
        os.dup2(err, 2)
        for fd in (devnull, out, err):
            if fd > 2:
                os.close(fd)
        os.chdir(req["cwd"])
        for k, v in req.get("env", {}).items():
            os.environ[k] = v
        if req.get("phases_path"):
            os.environ["CHARMI0_PHASES_REACHED"] = req["phases_path"]
        sys.argv = ["charmi0"] + list(req["argv"])
        if req.get("hooks"):
            # tests/run_tests.py --check-front-unchanged / --trap-audit.
            sys.path.insert(0, HERE)
            import corpus_hooks
            corpus_hooks.install(req["hooks"])
        from charmi0 import __main__ as cli
        try:
            rc = cli.main(list(req["argv"]))
            status = rc if isinstance(rc, int) else (0 if rc is None else 1)
        except SystemExit as e:
            code = e.code
            if code is None:
                status = 0
            elif isinstance(code, int):
                status = code
            else:
                sys.stderr.write(str(code) + "\n")
                status = 1
        except BaseException:  # what the interpreter does with an uncaught exception
            import traceback
            traceback.print_exc()
            status = 1
        try:
            sys.stdout.flush()
        except BaseException:
            status = 120  # the interpreter's status when flushing stdout fails at exit
        try:
            sys.stderr.flush()
        except BaseException:
            pass
    finally:
        os._exit(status & 0xFF)


def serve() -> int:
    preload()
    import gc
    gc.collect()
    gc.freeze()  # keep the imported objects' pages shared with the children
    proto_in = os.dup(0)
    proto_out = os.dup(1)
    null = os.open(os.devnull, os.O_RDWR)
    os.dup2(null, 0)
    os.dup2(null, 1)
    os.close(null)
    wake_r, wake_w = os.pipe()
    os.set_blocking(wake_r, False)
    os.set_blocking(wake_w, False)
    signal.set_wakeup_fd(wake_w)
    signal.signal(signal.SIGCHLD, lambda _s, _f: None)
    close_in_child = [proto_in, proto_out, wake_r, wake_w]
    children: dict[int, int] = {}  # pid -> request id
    pids: dict[int, int] = {}  # request id -> pid

    # Each child leads its own process group, so a signal to the client's
    # group (Ctrl-C, ./ci.sh's `kill -TERM 0`) does not reach it: the
    # server takes the children's groups with it when it is stopped.
    def stop(sig: int, _frame: object) -> None:
        for pid in list(children):
            try:
                os.killpg(pid, signal.SIGKILL)
            except OSError:
                pass
        os._exit(128 + sig)

    for sig in STOP_SIGNALS:
        how = signal.getsignal(sig)
        inherited[sig] = how
        if how != signal.SIG_IGN:
            signal.signal(sig, stop)
    buf = b""
    eof = False

    def send(msg: dict) -> None:
        data = (json.dumps(msg) + "\n").encode()
        while data:
            n = os.write(proto_out, data)
            data = data[n:]

    def reap() -> None:
        while children:
            try:
                pid, status, usage = os.wait4(-1, os.WNOHANG)
            except ChildProcessError:
                return
            if pid == 0:
                return
            rid = children.pop(pid, None)
            if rid is not None:
                pids.pop(rid, None)
                send({"id": rid, "status": status, "cpu": round(usage.ru_utime + usage.ru_stime, 3)})

    while not (eof and not children):
        fds = [wake_r] if eof else [proto_in, wake_r]
        try:
            ready, _, _ = select.select(fds, [], [], 1.0)
        except InterruptedError:
            ready = []
        if wake_r in ready:
            try:
                while os.read(wake_r, 4096):
                    pass
            except BlockingIOError:
                pass
        reap()
        if proto_in in ready:
            chunk = os.read(proto_in, 65536)
            if not chunk:
                eof = True
                # The client is gone: stop what still runs.
                for pid in list(children):
                    try:
                        os.killpg(pid, signal.SIGKILL)
                    except OSError:
                        pass
                continue
            buf += chunk
            while b"\n" in buf:
                line, buf = buf.split(b"\n", 1)
                req = json.loads(line)
                if "kill" in req:
                    pid = pids.get(req["kill"])
                    if pid is not None:
                        try:
                            os.killpg(pid, signal.SIGKILL)
                        except OSError:
                            pass
                    continue
                # No stop signal between the fork and the child's entry in
                # ``children`` (``stop`` would miss it).
                signal.pthread_sigmask(signal.SIG_BLOCK, STOP_SIGNALS)
                pid = os.fork()
                if pid == 0:
                    child(req, close_in_child)
                try:
                    os.setpgid(pid, pid)  # also here: no kill may come before the child's own call
                except OSError:
                    pass
                children[pid] = req["id"]
                pids[req["id"]] = pid
                signal.pthread_sigmask(signal.SIG_UNBLOCK, STOP_SIGNALS)
                send({"id": req["id"], "pid": pid})
        reap()
    return 0


# ---------------------------------------------------------------------------
# Client


class Outcome:
    """What one compile gave: ``returncode`` (negative: killed by that
    signal, as ``subprocess`` reports it), ``timed_out``, ``stdout`` and
    ``stderr`` (decoded with replacement), ``start_error``."""

    def __init__(self) -> None:
        self.returncode = 0
        self.timed_out = False
        self.start_error = ""
        self.stdout = ""
        self.stderr = ""
        self.cpu = 0.0  # CPU seconds of the compile (and what it waited for)


class CompileServer:
    """One server process; ``run`` may be called from many threads."""

    def __init__(self, env: dict[str, str] | None = None) -> None:
        self.proc = subprocess.Popen([sys.executable, os.path.abspath(__file__), "--serve"], cwd=ROOT, env=env,
                                     stdin=subprocess.PIPE, stdout=subprocess.PIPE)
        self.lock = threading.Lock()
        self.next_id = 0
        self.waiting: dict[int, dict] = {}  # id -> {"event", "pid", "status", "started"}
        self.dead = False
        self.reader = threading.Thread(target=self.read_loop, daemon=True)
        self.reader.start()

    def read_loop(self) -> None:
        assert self.proc.stdout is not None
        for raw in self.proc.stdout:
            msg = json.loads(raw)
            with self.lock:
                w = self.waiting.get(msg["id"])
            if w is None:
                continue
            if "pid" in msg:
                w["pid"] = msg["pid"]
            else:
                w["status"] = msg["status"]
                w["cpu"] = msg.get("cpu", 0.0)
                w["event"].set()
        with self.lock:
            self.dead = True
            for w in self.waiting.values():
                w["event"].set()

    def send(self, msg: dict) -> bool:
        assert self.proc.stdin is not None
        try:
            self.proc.stdin.write((json.dumps(msg) + "\n").encode())
            self.proc.stdin.flush()
        except (OSError, ValueError):
            return False
        return True

    def run(self, argv: list[str], cwd: str, timeout: float, tmpdir: str,
            hooks: dict | None = None, env: dict[str, str] | None = None,
            phases_path: str = "") -> Outcome:
        """``python -m charmi0 ARGV`` in ``cwd`` (forked), its output in
        files below ``tmpdir``; killed after ``timeout`` seconds.  ``env``
        is set in the child's environment (the server's, plus these).
        With ``hooks``, the child first runs ``corpus_hooks.install(hooks)``
        (tests/corpus_hooks.py).  ``phases_path``: the file the child appends
        its reached stages to (``charmi0.phases``, D-484)."""
        res = Outcome()
        with self.lock:
            rid = self.next_id
            self.next_id += 1
            w = {"event": threading.Event(), "pid": None, "status": None}
            self.waiting[rid] = w
            out = os.path.join(tmpdir, f"compile-{rid}.stdout")
            err = os.path.join(tmpdir, f"compile-{rid}.stderr")
            req = {"id": rid, "argv": argv, "cwd": cwd, "stdout": out, "stderr": err}
            if hooks is not None:
                req["hooks"] = hooks
            if env is not None:
                req["env"] = env
            if phases_path != "":
                req["phases_path"] = phases_path
            ok = not self.dead and self.send(req)
        try:
            if not ok:
                res.start_error = "the compile server is not running"
                return res
            if not w["event"].wait(timeout):
                res.timed_out = True
                with self.lock:
                    self.send({"kill": rid})
                w["event"].wait(30)
            status = w["status"]
            res.cpu = w.get("cpu") or 0.0
            if status is None and not res.timed_out:
                res.start_error = "the compile server stopped"
            elif status is not None and not res.timed_out:
                if os.WIFSIGNALED(status):
                    res.returncode = -os.WTERMSIG(status)
                else:
                    res.returncode = os.WEXITSTATUS(status)
            res.stdout = read_text(out)
            res.stderr = read_text(err)
            return res
        finally:
            with self.lock:
                del self.waiting[rid]
            for p in (out, err):
                try:
                    os.unlink(p)
                except OSError:
                    pass

    def close(self) -> None:
        try:
            if self.proc.stdin is not None:
                self.proc.stdin.close()
        except OSError:
            pass
        try:
            self.proc.wait(60)
        except subprocess.TimeoutExpired:
            self.proc.kill()
            self.proc.wait()
        self.reader.join(10)
        if self.proc.stdout is not None:
            self.proc.stdout.close()


def read_text(path: str) -> str:
    try:
        with open(path, "rb") as f:
            return f.read().decode("utf-8", "replace")
    except OSError:
        return ""


if __name__ == "__main__":
    if sys.argv[1:] == ["--serve"]:
        sys.path.insert(0, ROOT)
        sys.exit(serve())
    sys.exit("usage: forkserver.py --serve (started by CompileServer)")
