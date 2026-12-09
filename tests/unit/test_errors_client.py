"""The browser script of the errors package under bun: pkg/errors/web/client.test.ts runs client.js (served at
/_errors/client.js) against a fake window."""

import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "pkg" / "errors" / "web"


class ErrorsClientTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bun"), "bun is not installed")
    def test_client_under_bun(self) -> None:
        r = subprocess.run(
            ["bun", "test", "client.test.ts"], cwd=WEB, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
