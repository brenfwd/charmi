"""awslc-safe rule 6: only std/crypto/** imports the raw aws-lc bindings
(`std.awslc`)."""

import re
import unittest
from pathlib import Path

ROOT = Path(__file__).resolve().parents[2]
RAW = re.compile(r"^\s*(?:pub\s+)?import\s+std\.awslc\b", re.M)
PUB_REEXPORT = re.compile(r"^\s*pub\s+import\s+std\.awslc\b", re.M)


class AwslcConfinementTests(unittest.TestCase):
    def sources(self):
        for base in ("std", "packages", "compiler/src"):
            yield from (ROOT / base).rglob("*.charmi")

    def test_only_std_crypto_imports_raw_bindings(self):
        outside = [
            str(p.relative_to(ROOT))
            for p in self.sources()
            if RAW.search(p.read_text())
            and not str(p.relative_to(ROOT)).startswith(("std/crypto/", "std/awslc/"))  # std.awslc.ssl imports std.awslc
        ]
        self.assertEqual(outside, [])

    def test_nothing_reexports_raw_bindings(self):
        leaking = [
            str(p.relative_to(ROOT))
            for p in self.sources()
            if PUB_REEXPORT.search(p.read_text())
        ]
        self.assertEqual(leaking, [])


if __name__ == "__main__":
    unittest.main()
