"""Tests that pkg/pdf/src/srgb.icc matches the pinned [compact-icc-profiles] entry in third_party/deps.toml."""

from __future__ import annotations

import hashlib
import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import deps  # noqa: E402

ICC_PATH = os.path.join(ROOT, "pkg", "pdf", "src", "srgb.icc")
EXPECTED_SHA256 = "0a8a33aea66a6f154a5642ebe168ef287e73265d9f7b51c42a45e6eedbacda7a"


class SrgbIccTests(unittest.TestCase):
    def test_srgb_icc_matches_pinned_dep(self) -> None:
        self.assertTrue(os.path.isfile(ICC_PATH), "pkg/pdf/src/srgb.icc must exist")
        with open(ICC_PATH, "rb") as f:
            committed = f.read()
        self.assertEqual(hashlib.sha256(committed).hexdigest(), EXPECTED_SHA256)

        manifest = deps.manifest()
        self.assertIn("compact-icc-profiles", manifest)
        self.assertEqual(manifest["compact-icc-profiles"]["license"], "CC0-1.0")
        tree = deps.fetch("compact-icc-profiles", manifest)
        upstream = os.path.join(tree, "profiles", "sRGB-v2-micro.icc")
        self.assertTrue(os.path.isfile(upstream))
        with open(upstream, "rb") as f:
            self.assertEqual(committed, f.read())


if __name__ == "__main__":
    unittest.main()
