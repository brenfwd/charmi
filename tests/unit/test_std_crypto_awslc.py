"""The std.crypto modules over aws-lc (plan awslc-safe, slice M: mac, kdf, password): their `test`
blocks (RFC 4231, 5869, 6070, 7914 vectors, PHC records) run with `charmc test FILE --static` against
the vendored aws-lc, since `charmc test std` does not link it.  Skipped without an aws-lc entry and an
LLVM-libc entry (see tests/unit/test_awslc.py)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
for p in (ROOT, os.path.join(ROOT, "tools")):
    if p not in sys.path:
        sys.path.insert(0, p)

import staticlink  # noqa: E402
from tests import compiler  # noqa: E402
from tests.unit.test_awslc import x86_entry  # noqa: E402

FILES = [
    "std/crypto/mac.charmi",
    "std/crypto/kdf.charmi",
    "std/crypto/password.charmi",
    "std/crypto.charmi",
    "std/crypto/sign/rsa.charmi",
    "std/crypto/pke.charmi",
    "std/crypto/keys.charmi",
    "std/crypto/tls.charmi",
    "std/crypto/tls/error.charmi",
    "std/crypto/tls/types.charmi",
    "std/crypto/tls/config.charmi",
    "std/crypto/tls/session.charmi",
    "std/crypto/tls/stream.charmi",
    "std/crypto/tls/conn.charmi",
    "std/pipe/tls.charmi",
    "std/crypto/ec_core.charmi",
    "std/crypto/sign/ecdsa.charmi",
    "std/crypto/kx/ecdh.charmi",
]


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only")
class StdCryptoAwslcTests(unittest.TestCase):
    def test_the_test_blocks_pass_against_aws_lc(self):
        entry = x86_entry()
        if not entry:
            self.skipTest("no aws-lc entry: ./x run -- uv run python tools/awslc_build.py --arch x86_64")
        libc, why = staticlink.find_libc("x86_64", None)
        if not libc:
            self.skipTest("no LLVM-libc: " + why)
        cmd = compiler.command() + ["test"] + [os.path.join(ROOT, f) for f in FILES]
        cmd += ["--stdlib", os.path.join(ROOT, "std"), "--static", "--openssl", entry, "--llvm-libc", libc, "--timeout", "120"]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1800, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(" 0 passed", r.stdout)
        self.assertNotIn("FAILED", r.stdout)


if __name__ == "__main__":
    unittest.main()
