"""std.http `http.serve` under systemd: sd_notify (`READY=1` on bind, `STOPPING=1` on shutdown), socket activation
(`LISTEN_FDS`: serve on the passed socket) and a graceful stop (a request in flight at SIGTERM completes)."""

from __future__ import annotations

import os
import signal
import socket
import subprocess
import tempfile
import unittest

from tests import compiler
from tests.unit.socket_path import short_socket_path

BUILD_TIMEOUT = 900
RUN_TIMEOUT = 60

SERVER_SRC = """\
import std.http
import std.service
import std.time.Duration

fn ok(req: &http.Request, res: &mut http.Response) !void {
    let _ = req
    res.text("ok\\n")
    Ok()
}

// A request in flight across the shutdown: it says it started, then answers once the server is stopping.
fn wait(env: &Env, req: &http.Request, res: &mut http.Response) !void {
    let _ = service.notify(env, "STATUS=in-flight")
    while req.stop().sleep(Duration.from_secs(1)) {}
    res.text("drained\\n")
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    // ADDR: the socket-activation tests pass the port number of the socket they hand over.
    let addr = env.vars().get("ADDR") ?? "127.0.0.1:0"
    http.serve_with(&env, addr, &env, (http.get("/", ok), http.get("/wait", wait)))?
    Ok()
}
"""


class HttpServiceNotifyTest(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.TemporaryDirectory(prefix="charmi-http-notify-")
        src = os.path.join(cls.tmp.name, "server.charmi")
        with open(src, "w", encoding="utf-8") as f:
            f.write(SERVER_SRC)
        cls.exe = os.path.join(cls.tmp.name, "server")
        proc = subprocess.run(
            compiler.command() + ["build", src, "-o", cls.exe],
            capture_output=True,
            text=True,
            timeout=BUILD_TIMEOUT,
        )
        if proc.returncode != 0:
            raise AssertionError(f"building server failed:\n{proc.stdout}{proc.stderr}")

    @classmethod
    def tearDownClass(cls) -> None:
        cls.tmp.cleanup()

    def test_serve_sends_ready_and_stopping_to_notify_socket(self) -> None:
        sock_path = short_socket_path(self)
        with socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as sock:
            sock.bind(sock_path)
            sock.settimeout(RUN_TIMEOUT)
            env = {k: v for k, v in os.environ.items() if k != "NOTIFY_SOCKET"}
            env["NOTIFY_SOCKET"] = sock_path
            proc = subprocess.Popen(
                [self.exe],
                env=env,
                stdin=subprocess.DEVNULL,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                text=True,
            )
            try:
                self.assertEqual(sock.recv(64), b"READY=1")
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(sock.recv(64), b"STOPPING=1")
                _, err = proc.communicate(timeout=RUN_TIMEOUT)
                self.assertEqual(proc.returncode, 0, err)
            finally:
                if proc.poll() is None:
                    proc.kill()
                    proc.wait(timeout=RUN_TIMEOUT)

    def start(self, notify_path: str, listener: socket.socket | None = None) -> subprocess.Popen[str]:
        env = {k: v for k, v in os.environ.items() if k not in ("NOTIFY_SOCKET", "LISTEN_PID", "LISTEN_FDS")}
        env["NOTIFY_SOCKET"] = notify_path
        cmd = [self.exe]
        pass_fds: tuple[int, ...] = ()
        if listener is not None:
            env["ADDR"] = "127.0.0.1:%d" % listener.getsockname()[1]
            # As systemd does: the socket as descriptor 3, LISTEN_PID naming the server's own pid.
            fd = listener.fileno()
            pass_fds = (fd,)
            cmd = ["sh", "-c", f'export LISTEN_PID=$$ LISTEN_FDS=1; exec "$0" 3<&{fd}', self.exe]
        return subprocess.Popen(
            cmd,
            env=env,
            pass_fds=pass_fds,
            stdin=subprocess.DEVNULL,
            stdout=subprocess.PIPE,
            stderr=subprocess.PIPE,
            text=True,
        )

    def finish(self, proc: subprocess.Popen[str]) -> None:
        if proc.poll() is None:
            proc.kill()
            proc.wait(timeout=RUN_TIMEOUT)

    def test_serves_on_the_socket_systemd_passes(self) -> None:
        sock_path = short_socket_path(self)
        with (
            socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify,
            socket.create_server(("127.0.0.1", 0)) as listener,
        ):
            notify.bind(sock_path)
            notify.settimeout(RUN_TIMEOUT)
            port = listener.getsockname()[1]
            # A connection made before the server starts waits in the backlog (a restart under socket activation).
            early = socket.create_connection(("127.0.0.1", port), timeout=RUN_TIMEOUT)
            proc = self.start(sock_path, listener)
            listener.close()  # the server owns it now
            try:
                self.assertEqual(notify.recv(64), b"READY=1")
                with early:
                    early.sendall(b"GET / HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nConnection: close\r\n\r\n" % port)
                    self.assertIn(b"200", read_all(early).split(b"\r\n", 1)[0])
                proc.send_signal(signal.SIGTERM)
                self.assertEqual(notify.recv(64), b"STOPPING=1")
                _, err = proc.communicate(timeout=RUN_TIMEOUT)
                self.assertEqual(proc.returncode, 0, err)
            finally:
                self.finish(proc)

    def test_a_request_in_flight_at_sigterm_completes(self) -> None:
        sock_path = short_socket_path(self)
        with (
            socket.socket(socket.AF_UNIX, socket.SOCK_DGRAM) as notify,
            socket.create_server(("127.0.0.1", 0)) as listener,
        ):
            notify.bind(sock_path)
            notify.settimeout(RUN_TIMEOUT)
            port = listener.getsockname()[1]
            proc = self.start(sock_path, listener)
            listener.close()
            try:
                self.assertEqual(notify.recv(64), b"READY=1")
                with socket.create_connection(("127.0.0.1", port), timeout=RUN_TIMEOUT) as conn:
                    conn.sendall(b"GET /wait HTTP/1.1\r\nHost: 127.0.0.1:%d\r\nConnection: close\r\n\r\n" % port)
                    self.assertEqual(notify.recv(64), b"STATUS=in-flight")
                    proc.send_signal(signal.SIGTERM)
                    self.assertEqual(notify.recv(64), b"STOPPING=1")
                    response = read_all(conn)
                    self.assertIn(b"200", response.split(b"\r\n", 1)[0])
                    self.assertTrue(response.endswith(b"drained\n"), response)
                _, err = proc.communicate(timeout=RUN_TIMEOUT)
                self.assertEqual(proc.returncode, 0, err)
            finally:
                self.finish(proc)


def read_all(conn: socket.socket) -> bytes:
    out = b""
    while chunk := conn.recv(4096):
        out += chunk
    return out


if __name__ == "__main__":
    unittest.main()
