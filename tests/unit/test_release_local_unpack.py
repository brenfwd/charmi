"""tools/release_local.py unpacks downloaded tool tarballs with the `data` filter and accepts only plain tool
versions: a member named `top/../../x` must not land outside the directory, and a version is part of a URL and a
directory name."""

from __future__ import annotations

import io
import os
import sys
import tarfile
import tempfile
import unittest

sys.path.insert(0, os.path.join(os.path.dirname(os.path.abspath(__file__)), "..", "..", "tools"))

import release_local  # noqa: E402


def make_tarball(path: str, members: list[tuple[str, bytes]]) -> None:
    with tarfile.open(path, "w:xz") as t:
        for name, data in members:
            info = tarfile.TarInfo(name)
            info.size = len(data)
            t.addfile(info, io.BytesIO(data))


class UnpackTest(unittest.TestCase):
    def test_the_top_directory_is_stripped(self):
        with tempfile.TemporaryDirectory() as d:
            tarball = os.path.join(d, "t.tar.xz")
            make_tarball(tarball, [("zig-1/zig", b"bin"), ("zig-1/lib/a", b"a")])
            out = os.path.join(d, "out")
            os.makedirs(out)
            release_local.unpack_stripped(tarball, out)
            self.assertEqual(sorted(os.listdir(out)), ["lib", "zig"])

    def test_a_member_leading_out_is_refused(self):
        with tempfile.TemporaryDirectory() as d:
            tarball = os.path.join(d, "t.tar.xz")
            make_tarball(tarball, [("zig-1/../../escape", b"x")])
            out = os.path.join(d, "a", "out")
            os.makedirs(out)
            with self.assertRaises(tarfile.FilterError):
                release_local.unpack_stripped(tarball, out)
            self.assertFalse(os.path.exists(os.path.join(d, "escape")))

    def test_only_plain_versions(self):
        for good in ("0.14.1", "v30.0.2", "0.15.0-dev.1+abc"):
            self.assertTrue(release_local.TOOL_VERSION.fullmatch(good), good)
        for bad in ("../x", "1.0/../../y", "1.0?x=1", ""):
            self.assertFalse(release_local.TOOL_VERSION.fullmatch(bad), bad)


if __name__ == "__main__":
    unittest.main()
