"""std.crypto modules over aws-lc (awslc-safe slice H): their `test` blocks call std.awslc, so they
link the vendored aws-lc statically (`./x test std.crypto.X` links no aws-lc: a dynamic test binary
has no `ERR_put_error`, `EVP_blake2b256`, ...).  Skipped without an aws-lc entry and an LLVM-libc
(`./x run -- uv run python tools/awslc_build.py` makes the entry)."""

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

MODULES = ("hash", "legacy", "error", "algo")


@unittest.skipUnless(sys.platform.startswith("linux"), "static executables are Linux-only")
class StdCryptoOverAwsLc(unittest.TestCase):
    def setUp(self):
        self.entry = x86_entry()
        if not self.entry:
            self.skipTest("no aws-lc entry: ./x run -- uv run python tools/awslc_build.py --arch x86_64")
        self.libc, why = staticlink.find_libc("x86_64", None)
        if not self.libc:
            self.skipTest("no LLVM-libc: " + why)

    def test_modules(self):
        for name in MODULES:
            with self.subTest(module=name):
                cmd = compiler.command() + ["test", os.path.join("std", "crypto", name + ".charmi"),
                                            "--static", "--openssl", self.entry, "--llvm-libc", self.libc]
                r = subprocess.run(cmd, cwd=ROOT, stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=900)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                self.assertIn(" 0 failed", r.stdout)
                self.assertNotIn(" 0 passed", r.stdout)


if __name__ == "__main__":
    unittest.main()
