"""The std.crypto modules over aws-lc (plan awslc-safe, slice M: mac, kdf, password): their `test`
blocks (RFC 4231, 5869, 6070, 7914 vectors, PHC records) run with `charmi test FILE --static` against
the vendored aws-lc, since `charmi test std` does not link it.  Skipped without an aws-lc entry and an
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

from tests import compiler  # noqa: E402
from tests.unit.gaps import gap  # noqa: E402


FILES = ["std/crypto/mac.charmi", "std/crypto/kdf.charmi", "std/crypto/password.charmi", "std/crypto.charmi",
         "std/crypto/hash.charmi", "std/crypto/legacy.charmi", "std/crypto/error.charmi", "std/crypto/algo.charmi",
         "std/crypto/ec_core.charmi", "std/crypto/sign/ecdsa.charmi", "std/crypto/kx/ecdh.charmi",
         "std/crypto/sign/rsa.charmi", "std/crypto/pke.charmi", "std/crypto/keys.charmi",
         "std/crypto/aead.charmi", "std/crypto/box.charmi", "std/crypto/unauthenticated.charmi",
         "std/crypto/kx/x25519.charmi", "std/crypto/sign/ed25519.charmi", "std/crypto/tls.charmi", "std/crypto/tls/error.charmi", "std/crypto/tls/types.charmi",
         "std/crypto/tls/config.charmi", "std/crypto/tls/cache.charmi", "std/crypto/tls/session.charmi", "std/crypto/tls/stream.charmi",
         "std/crypto/tls/conn.charmi", "std/pipe/tls.charmi"]


class StdCryptoAwslcTests(unittest.TestCase):
    @gap("compiler/src/cli/TODO.md", "`charmi test --no-run`, `--timeout`")
    def test_the_test_blocks_pass_against_aws_lc(self):
        # No flags: charmi links the host aws-lc entry itself;
        # a missing entry is a F0202 that names the build command, so a failure, never a skip.
        cmd = compiler.command() + ["test"] + [os.path.join(ROOT, f) for f in FILES]
        cmd += ["--stdlib", os.path.join(ROOT, "std"), "--timeout", "120"]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1800, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(" 0 passed", r.stdout)
        self.assertNotIn("FAILED", r.stdout)


if __name__ == "__main__":
    unittest.main()
