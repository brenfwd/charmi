"""tools/release_local.py unpacks downloaded tool tarballs with the `data` filter and accepts only plain tool
versions: a member named `top/../../x` must not land outside the directory, and a version is part of a URL and a
directory name."""

from __future__ import annotations

import hashlib
import io
import os
import re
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


class PinTest(unittest.TestCase):
    """SA-03: a downloaded tool tarball is unpacked only when it hashes to its pin."""

    def install(self, d: str, data: bytes, sha256: str) -> str:
        runner = release_local.Runner.__new__(release_local.Runner)
        runner.tools = os.path.join(d, "tools")
        runner.temp = os.path.join(d, "temp")
        os.makedirs(runner.temp, exist_ok=True)

        def fetch(url: str, dest: str) -> None:
            with open(dest, "wb") as f:
                f.write(data)

        runner.fetch = fetch
        return runner.install_tarball("https://example.invalid/zig-1.tar.xz", "zig-1", sha256)

    def test_a_tarball_that_is_not_the_pinned_one_is_not_unpacked(self):
        with tempfile.TemporaryDirectory() as d:
            good = os.path.join(d, "good.tar.xz")
            make_tarball(good, [("zig-1/zig", b"bin")])
            with open(good, "rb") as f:
                data = f.read()
            with self.assertRaises(SystemExit):
                self.install(d, data + b"x", hashlib.sha256(data).hexdigest())
            self.assertFalse(os.path.exists(os.path.join(d, "tools", "zig-1")))
            out = self.install(d, data, hashlib.sha256(data).hexdigest())
            self.assertEqual(os.listdir(out), ["zig"])

    def test_an_unpinned_version_is_refused(self):
        with self.assertRaises(SystemExit):
            release_local.pinned_sha256("zig", "0.0.0-none", "x86_64-linux")

    def test_release_yml_tool_versions_are_pinned_for_every_host(self):
        with open(os.path.join(release_local.ROOT, release_local.WORKFLOW), encoding="utf-8") as f:
            text = f.read()
        for tool, var in (("zig", "ZIG_VERSION"), ("wasmtime", "WASMTIME_VERSION")):
            m = re.search(rf'^\s*{var}: "([^"]+)"', text, re.M)
            self.assertIsNotNone(m, var)
            for host in ("x86_64-linux", "aarch64-linux", "x86_64-macos", "aarch64-macos"):
                with self.subTest(tool=tool, host=host):
                    self.assertRegex(release_local.pinned_sha256(tool, m.group(1), host), "^[0-9a-f]{64}$")


if __name__ == "__main__":
    unittest.main()
