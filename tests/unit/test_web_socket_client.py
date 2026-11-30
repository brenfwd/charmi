"""The browser side of web.socket under bun: pkg/web/web/socket.test.ts runs `connect` (web.CLIENT_TS, checked in
as pkg/web/web/charmi.ts and kept current by a test in pkg/web/src/client.charmi) against a fake WebSocket."""

import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "pkg" / "web" / "web"


class SocketClientTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bun"), "bun is not installed")
    def test_connect_under_bun(self) -> None:
        r = subprocess.run(
            ["bun", "test", "socket.test.ts"], cwd=WEB, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
