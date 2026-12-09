"""The extension-tag loader under bun: pkg/web/web/heads.test.ts runs `ensureHeads` (heads.js, appended to
/_web/client.js by web.spa) against a fake document."""

import shutil
import subprocess
import unittest
from pathlib import Path

WEB = Path(__file__).resolve().parents[2] / "pkg" / "web" / "web"


class HeadsClientTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bun"), "bun is not installed")
    def test_ensure_heads_under_bun(self) -> None:
        r = subprocess.run(
            ["bun", "test", "heads.test.ts"], cwd=WEB, capture_output=True, text=True, timeout=120
        )
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)


if __name__ == "__main__":
    unittest.main()
