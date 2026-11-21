"""Tests must not leave files in /tmp: the minecraft tests' temp files land in the per-run dir."""

import os
import tempfile
import unittest

import _build  # noqa: F401  (every minecraft test imports it; it names the per-run dir)


class PrivateTmpTests(unittest.TestCase):
    def test_tempfile_lands_in_the_per_run_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(os.path.realpath(d).startswith(os.path.realpath(os.environ["CHARMI_PRIVATE_TMP"]) + os.sep))
            self.assertEqual(os.environ["TMPDIR"], os.environ["CHARMI_PRIVATE_TMP"])
