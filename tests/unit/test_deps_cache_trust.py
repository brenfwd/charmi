"""tools/deps.py refuses a dependency cache another user could have filled: a complete entry's tree is used without
hashing it again, so the directory must be the user's own and not writable by every user."""

from __future__ import annotations

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))

import deps  # noqa: E402


class CacheTrustTest(unittest.TestCase):
    def test_a_private_directory_is_trusted(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o700)
            self.assertEqual(deps.untrusted_cache(root), "")

    def test_a_missing_directory_is_trusted(self):
        with tempfile.TemporaryDirectory() as root:
            self.assertEqual(deps.untrusted_cache(os.path.join(root, "not-yet")), "")

    def test_a_world_writable_directory_is_refused(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o777)
            self.assertIn("writable", deps.untrusted_cache(root))

    def test_fetch_refuses_a_world_writable_cache_before_reading_an_entry(self):
        with tempfile.TemporaryDirectory() as root:
            os.chmod(root, 0o777)
            planted = os.path.join(root, "x-" + "0" * 12)
            os.makedirs(os.path.join(planted, "tree", "evil"))
            with open(os.path.join(planted, "COMPLETE"), "w", encoding="utf-8") as f:
                f.write("ok\n")
            d = {"url": "https://example.invalid/x.tar.gz", "sha256": "0" * 64}
            with self.assertRaises(SystemExit):
                deps.fetch("x", {"x": d}, root)


if __name__ == "__main__":
    unittest.main()
