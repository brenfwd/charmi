"""Tests must not leave files in /tmp (a RAM-backed tmpfs): every unit-test process gets a private temp dir."""

import os
import tempfile
import unittest


class PrivateTmpTests(unittest.TestCase):
    def test_tempfile_lands_in_the_per_run_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(os.path.realpath(d).startswith(os.path.realpath(os.environ["CHARMI_UNIT_CACHE_DIR"]) + os.sep))
