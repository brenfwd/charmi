"""Tests for the vendored IANA tzdata bundle (`std/time/tzdata.bin`) and `tools/tzdata_gen.py`."""

from __future__ import annotations

import os
import shutil
import struct
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import deps  # noqa: E402
import tzdata_gen  # noqa: E402

BUNDLE_PATH = os.path.join(ROOT, "std", "time", "tzdata.bin")


class TzdataBundleTests(unittest.TestCase):
    def test_bundle_header_version_and_sorted_index(self) -> None:
        self.assertTrue(os.path.isfile(BUNDLE_PATH), "std/time/tzdata.bin must exist")
        with open(BUNDLE_PATH, "rb") as f:
            data = f.read()
        self.assertGreaterEqual(len(data), 16)
        magic, zone_count, blob_count, ver_len, reserved = struct.unpack_from("<4sIIHH", data, 0)
        self.assertEqual(magic, b"CTZ1")
        self.assertEqual(reserved, 0)
        self.assertGreaterEqual(zone_count, 500)
        self.assertGreaterEqual(blob_count, 300)
        self.assertLessEqual(blob_count, zone_count)

        version = data[16 : 16 + ver_len].decode("utf-8")
        manifest = deps.manifest()
        self.assertIn("tzdata", manifest)
        self.assertEqual(version, manifest["tzdata"]["version"])

        idx_off = 16 + ((ver_len + 3) & ~3)
        blob_tbl_off = idx_off + zone_count * 12
        names: list[bytes] = []
        for i in range(zone_count):
            name_off, name_len, pad, blob_idx = struct.unpack_from("<IHHI", data, idx_off + i * 12)
            self.assertEqual(pad, 0)
            self.assertLess(blob_idx, blob_count)
            name = data[name_off : name_off + name_len]
            names.append(name)
            data_off, data_len = struct.unpack_from("<II", data, blob_tbl_off + blob_idx * 8)
            self.assertEqual(data[data_off : data_off + 4], b"TZif")
            self.assertLessEqual(data_off + data_len, len(data))

        self.assertEqual(names, sorted(names), "zone index must be sorted bytewise for binary search")
        self.assertIn(b"America/Los_Angeles", names)
        self.assertIn(b"Australia/Sydney", names)
        self.assertIn(b"Pacific/Apia", names)
        self.assertIn(b"UTC", names)

    def test_bundle_matches_generator(self) -> None:
        if not any(
            p and os.path.isfile(p) for p in (shutil.which("zic"), "/usr/sbin/zic", "/sbin/zic")
        ):
            self.skipTest("zic not installed on host")
        self.assertEqual(tzdata_gen.main(["--check", "--out", BUNDLE_PATH]), 0)


if __name__ == "__main__":
    unittest.main()
