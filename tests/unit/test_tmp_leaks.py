"""Tests must not leave files in /tmp (a RAM-backed tmpfs): every unit-test process gets a private temp dir."""

import os
import tempfile
import unittest


class PrivateTmpTests(unittest.TestCase):
    def test_tempfile_lands_in_the_per_run_dir(self):
        with tempfile.TemporaryDirectory() as d:
            self.assertTrue(os.path.realpath(d).startswith(os.path.realpath(os.environ["CHARMI_UNIT_CACHE_DIR"]) + os.sep))

    def test_no_stale_unit_cache_in_tmp(self):
        stale = [n for n in os.listdir("/tmp") if n.startswith("charmi-unit-cache-")] if os.path.isdir("/tmp") else []
        self.assertEqual(stale, [], "leaked by an older harness: remove by hand")
