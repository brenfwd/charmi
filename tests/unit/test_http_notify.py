"""std.http `http.serve` automatic systemd sd_notify (`READY=1` on bind, `STOPPING=1` on shutdown)."""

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

fn ok(req: &http.Request, res: &mut http.Response) !void {
    let _ = req
    res.text("ok\\n")
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    http.serve(&env, "127.0.0.1:0", (http.get("/", ok),))?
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


if __name__ == "__main__":
    unittest.main()
