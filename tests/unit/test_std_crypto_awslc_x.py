"""The std.crypto X25519 and Ed25519 wrappers over aws-lc (plan awslc-safe, slice X): their `test`
blocks (RFC 7748 5.2 / 6.1, RFC 8032 7.1 vectors) run with `charmc test FILE --static` against the
vendored aws-lc, since `charmc test std` does not link it.  Skipped without an aws-lc entry and an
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

FILES = ["std/crypto/kx/x25519.charmi", "std/crypto/sign/ed25519.charmi"]


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only")
class X25519Ed25519AwslcTests(unittest.TestCase):
    def test_the_test_blocks_pass_against_aws_lc(self):
        # No flags: charmc links the host aws-lc entry itself.
        cmd = compiler.command() + ["test"] + [os.path.join(ROOT, f) for f in FILES]
        cmd += ["--stdlib", os.path.join(ROOT, "std"), "--timeout", "120"]
        r = subprocess.run(cmd, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=1800, cwd=ROOT)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn(" 0 passed", r.stdout)
        self.assertNotIn("FAILED", r.stdout)


if __name__ == "__main__":
    unittest.main()
