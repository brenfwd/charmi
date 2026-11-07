"""The static build of the server (phase 7e, decisions D-459): with
`CHARMI_MC_STATIC=1` (ci.sh's `static` stage) the server and the bots are
`--static` executables -- no program interpreter, std.crypto's OpenSSL inside
-- and the other tests of this directory run against them (online-mode RSA key
exchange and AES-128-CFB8 framing included).  Skipped without the variable."""

import os
import shutil
import subprocess
import sys
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402


@unittest.skipUnless(_build.static_build(), "CHARMI_MC_STATIC=1 builds the server and the bots statically")
class StaticServer(unittest.TestCase):
    def test_server_and_bots_are_static_executables(self):
        for exe in (_build.binary(), _build.bot_binary()):
            with self.subTest(exe=os.path.basename(exe)):
                self.assertTrue(_build.check_static(exe))
                if shutil.which("file"):
                    out = subprocess.run(["file", exe], capture_output=True, text=True).stdout
                    self.assertIn("static-pie linked", out)  # static-PIE by default (phase 7f, D-503)
                # the size is recorded in D-459 (6.2 MB static against 0.37 MB dynamic at the probe)
                sys.stderr.write(f"[tests/minecraft: {os.path.basename(exe)} is {os.path.getsize(exe)} bytes]\n")
                self.assertLess(os.path.getsize(exe), 16 * 1024 * 1024)

    def test_the_static_server_serves_a_client(self):
        with _build.Server() as s:
            self.assertGreater(s.port, 0)
            _build.check_clean_exit(self, s.stop())


if __name__ == "__main__":
    unittest.main()
