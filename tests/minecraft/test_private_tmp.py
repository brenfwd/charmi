"""Tests must not leave files in /tmp: the minecraft tests' temp files land under the private tmp root."""

import os
import sys
import tempfile
import unittest

sys.path.insert(0, os.path.dirname(os.path.abspath(__file__)))
import _build  # noqa: E402,F401  (every minecraft test imports it; it names the per-run dir)


class PrivateTmpTests(unittest.TestCase):
    def test_tempfile_lands_in_the_per_run_dir(self):
        # A sharded runner gives each shard its own TMPDIR subdir, so only the invariant is asserted.
        tmp = os.path.realpath(os.environ["TMPDIR"])
        self.assertEqual(os.path.realpath(tempfile.gettempdir()), tmp)
        root = os.path.realpath(os.path.expanduser("~/.cache/charmi-tmp"))
        self.assertTrue(tmp.startswith(root + os.sep), tmp)
        self.assertFalse(tmp.startswith("/tmp/"), tmp)
