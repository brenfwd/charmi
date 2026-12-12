"""`charmi package`: the rest of the hook seam (app packager 12o-12), from the outside.

* `--format zip`: a reproducible zip written natively (fixed DOS time, sorted entries below one top directory,
  Unix modes in the attributes, UTF-8 names, no data descriptors), read back by Python's zipfile; two builds in
  different directories and umasks give the same bytes;
* `SHA256SUMS.unsigned`: the digests of the archives before any hook touched them (equal to `SHA256SUMS` with no
  hook, different once a post-link or post-archive hook changes the bytes);
* `charmi package verify FILE --reproduce`: rebuilds from the source tree and compares byte for byte, a signed
  archive by its digest in `SHA256SUMS.unsigned`; a changed byte is reported with its offset and a rebuild over
  the file itself puts the file back.

    uv run python -m unittest tests.charmc.test_package_hooks   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import hashlib
import os
import stat
import subprocess
import sys
import time
import unittest
import zipfile

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_package_cmd import (  # noqa: E402
    EPOCH, MANIFEST, TARGET, TIMEOUT, TOP, PackageCase, slurp, static_elf)

ZIP_MANIFEST = MANIFEST + '[package.dist]\nformats = ["zip"]\n'
HOOKS = (
    '[package.dist.hooks]\n'
    'post-link = "printf signed >> {binary}"\n'
    'post-archive = "printf notarized >> {archive}"\n'
)
SIGNED_MANIFEST = ZIP_MANIFEST + HOOKS


class HooksCase(PackageCase):
    def out(self, root: str, name: str = "") -> str:
        return os.path.join(root, "target/package", name)

    def sums(self, root: str, name: str) -> dict[str, str]:
        """`file name -> sha256` of a SHA256SUMS-style file."""
        lines = slurp(self.out(root, name)).splitlines()
        return {line[66:]: line[:64] for line in lines}

    def verify(self, root: str, file: str, *args: str) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH}
        return subprocess.run([*_compiler.command(), "package", "verify", file, "--reproduce",
                               "--prebuilt", self.elf, *args], cwd=root, env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=TIMEOUT)


class ZipTest(HooksCase):
    def test_layout_modes_and_time(self) -> None:
        root = self.project("z", ZIP_MANIFEST)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with zipfile.ZipFile(self.out(root, TOP + ".zip")) as z:
            self.assertIsNone(z.testzip())
            names = z.namelist()
            self.assertEqual(names, sorted(names), "entries are sorted bytewise")
            self.assertEqual(names[0], TOP + "/")
            self.assertIn(TOP + "/bin/greet", names)
            self.assertIn(TOP + "/share/man/man1/greet.1", names)
            self.assertFalse([n for n in names if "\\" in n or n.startswith("/") or ".." in n.split("/")])
            for info in z.infolist():
                self.assertEqual(info.date_time, time.gmtime(int(EPOCH))[:5] + (int(EPOCH) % 60 // 2 * 2,),
                                 info.filename)
                self.assertEqual(info.flag_bits, 0x800, "UTF-8 names, no data descriptor")
                self.assertEqual(info.create_system, 3)
                mode = info.external_attr >> 16
                want = 0o755 if info.is_dir() or info.filename.endswith("/bin/greet") else 0o644
                self.assertEqual(stat.S_IMODE(mode), want, info.filename)
                self.assertEqual(stat.S_ISDIR(mode), info.is_dir(), info.filename)
            self.assertEqual(z.read(TOP + "/bin/greet"), static_elf())
            self.assertEqual(z.read(TOP + "/share/doc/greet/LICENSE"), b"MIT\n")

    def test_two_builds_give_identical_bytes(self) -> None:
        a, b = self.project("a", ZIP_MANIFEST), self.project("b", ZIP_MANIFEST)
        self.assertEqual(self.package(a, umask=0o022).returncode, 0)
        self.assertEqual(self.package(b, umask=0o077).returncode, 0)
        first = slurp(self.out(a, TOP + ".zip"), "rb")
        self.assertGreater(len(first), 200)
        self.assertEqual(first, slurp(self.out(b, TOP + ".zip"), "rb"))
        self.assertEqual(slurp(self.out(a, "SHA256SUMS")), slurp(self.out(b, "SHA256SUMS")))

    def test_checksums_cover_the_zip_beside_the_tarball(self) -> None:
        root = self.project("s", ZIP_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        digest = hashlib.sha256(slurp(self.out(root, TOP + ".zip"), "rb")).hexdigest()
        sums = self.sums(root, "SHA256SUMS")
        self.assertEqual(sorted(sums), [TOP + ".tar.gz", TOP + ".zip"])
        self.assertEqual(sums[TOP + ".zip"], digest)

    def test_tar_zst_is_still_planned(self) -> None:
        root = self.project("p", MANIFEST)
        r = self.package(root, "--format", "tar.zst")
        self.assertEqual(r.returncode, 1)
        self.assertIn("`tar.zst` is not supported yet", r.stderr)


class UnsignedSumsTest(HooksCase):
    def test_without_hooks_it_equals_sha256sums(self) -> None:
        root = self.project("n", ZIP_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        self.assertEqual(self.sums(root, "SHA256SUMS.unsigned"), self.sums(root, "SHA256SUMS"))
        self.assertEqual(len(self.sums(root, "SHA256SUMS.unsigned")), 2)

    def test_hooks_change_the_archives_but_not_the_unsigned_sums(self) -> None:
        plain, signed = self.project("plain", ZIP_MANIFEST), self.project("signed", SIGNED_MANIFEST)
        self.assertEqual(self.package(plain).returncode, 0)
        r = self.package(signed)
        self.assertEqual(r.returncode, 0, r.stderr)
        unsigned = self.sums(signed, "SHA256SUMS.unsigned")
        self.assertEqual(unsigned, self.sums(plain, "SHA256SUMS"), "the digests of the unhooked archives")
        shipped = self.sums(signed, "SHA256SUMS")
        for name, digest in unsigned.items():
            self.assertNotEqual(shipped[name], digest, name)
            data = slurp(self.out(signed, name), "rb")
            self.assertTrue(data.endswith(b"notarized"), name)
            self.assertEqual(shipped[name], hashlib.sha256(data).hexdigest())

    def test_a_later_run_keeps_the_earlier_entries(self) -> None:
        root = self.project("m", MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        self.assertEqual(self.package(root, "--format", "zip").returncode, 0)
        self.assertEqual(sorted(self.sums(root, "SHA256SUMS.unsigned")), [TOP + ".tar.gz", TOP + ".zip"])


class ReproduceTest(HooksCase):
    def test_an_untouched_archive_reproduces(self) -> None:
        root = self.project("r", ZIP_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        for name in (TOP + ".tar.gz", TOP + ".zip"):
            before = slurp(self.out(root, name), "rb")
            r = self.verify(root, self.out(root, name))
            self.assertEqual(r.returncode, 0, r.stderr)
            self.assertIn("Reproduced", r.stderr + r.stdout)
            self.assertEqual(slurp(self.out(root, name), "rb"), before)

    def test_a_changed_byte_is_reported_with_its_offset(self) -> None:
        root = self.project("c", ZIP_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        data = bytearray(slurp(self.out(root, TOP + ".zip"), "rb"))
        data[100] ^= 1
        stray = os.path.join(self.tmp, "downloads")
        os.makedirs(stray)
        copy = os.path.join(stray, TOP + ".zip")
        with open(copy, "wb") as f:
            f.write(data)
        r = self.verify(root, copy)
        self.assertEqual(r.returncode, 1)
        self.assertIn("first differing byte 100", r.stderr)

    def test_a_tampered_file_in_target_package_is_put_back(self) -> None:
        root = self.project("t", MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        path = self.out(root, TOP + ".tar.gz")
        data = bytearray(slurp(path, "rb"))
        data[-5] ^= 1
        with open(path, "wb") as f:
            f.write(data)
        r = self.verify(root, path)
        self.assertEqual(r.returncode, 1)
        self.assertIn("differs", r.stderr)
        self.assertEqual(slurp(path, "rb"), bytes(data), "the file under test is not replaced by the rebuild")

    def test_a_signed_archive_reproduces_by_its_unsigned_digest(self) -> None:
        root = self.project("g", SIGNED_MANIFEST)
        self.assertEqual(self.package(root).returncode, 0)
        shipped = os.path.join(self.tmp, "release")
        os.makedirs(shipped)
        for name in (TOP + ".tar.gz", TOP + ".zip", "SHA256SUMS.unsigned", "SHA256SUMS"):
            with open(os.path.join(shipped, name), "wb") as f:
                f.write(slurp(self.out(root, name), "rb"))
        for name in (TOP + ".tar.gz", TOP + ".zip"):
            self.assertTrue(slurp(os.path.join(shipped, name), "rb").endswith(b"notarized"))
            r = self.verify(root, os.path.join(shipped, name))
            self.assertEqual(r.returncode, 0, r.stderr)
        with open(os.path.join(shipped, "SHA256SUMS.unsigned"), "w") as f:
            f.write("0" * 64 + f"  {TOP}.zip\n")
        r = self.verify(root, os.path.join(shipped, TOP + ".zip"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("SHA256SUMS.unsigned", r.stderr)

    def test_a_foreign_file_is_refused(self) -> None:
        root = self.project("f", MANIFEST)
        other = os.path.join(self.tmp, "other-1.0-x86_64-linux.tar.gz")
        with open(other, "wb") as f:
            f.write(b"x")
        r = self.verify(root, other)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not an archive of this package and version", r.stderr)


if __name__ == "__main__":
    unittest.main()
