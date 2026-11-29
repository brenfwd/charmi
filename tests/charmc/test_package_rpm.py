"""`charmi package --format rpm`: the native .rpm (no rpmbuild), parsed from the outside.

* the lead, the signature header (SHA-256 of the header, sizes), the header (name, version, files, scriptlets) and
  the gzip cpio payload read back; every file's digest and size match the payload;
* paths install as the .deb does (bin/ below /usr, etc/ conffiles flagged `%config(noreplace)`);
* a `[package.service]` unit adds scriptlets that enable on install, `try-restart` on upgrade and stop on removal;
* two builds in different directories and umasks give the same bytes;
* with rpm installed, `rpm -qip` and `rpm -qlp` read the package (skipped otherwise).

    uv run python -m unittest tests.charmc.test_package_rpm   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import gzip
import hashlib
import os
import shutil
import struct
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests.charmc.test_package_cmd import (  # noqa: E402
    DEB_MANIFEST, EPOCH, SERVICE_MANIFEST, TIMEOUT, PackageCase, slurp, static_elf)

RPM = "greet-1.2.0-1.x86_64.rpm"
RPM_MANIFEST = DEB_MANIFEST.replace('formats = ["deb"]', 'formats = ["rpm"]')
RPM_SERVICE_MANIFEST = SERVICE_MANIFEST.replace('formats = ["deb"]', 'formats = ["rpm"]')
HEADER_MAGIC = b"\x8e\xad\xe8\x01\x00\x00\x00\x00"
# type -> (struct format, size); strings are read separately
INT16, INT32, STRING, BIN, STRING_ARRAY, I18N = 3, 4, 6, 7, 8, 9
TAGS = {"NAME": 1000, "VERSION": 1001, "RELEASE": 1002, "SUMMARY": 1004, "SIZE": 1009, "LICENSE": 1014,
        "URL": 1020, "OS": 1021, "ARCH": 1022, "POSTIN": 1024, "PREUN": 1025, "POSTUN": 1026, "FILESIZES": 1028,
        "FILEMODES": 1030, "FILEDIGESTS": 1035, "FILELINKTOS": 1036, "FILEFLAGS": 1037, "DIRINDEXES": 1116,
        "BASENAMES": 1117, "DIRNAMES": 1118, "PAYLOADFORMAT": 1124, "PAYLOADCOMPRESSOR": 1125, "PACKAGER": 1015,
        "SHA256": 273, "SIGSIZE": 1000, "PAYLOADSIZE": 1007}


def read_header(data: bytes, at: int) -> tuple[dict[int, object], int]:
    """The entries of the header at `at` (tag -> value) and the offset after it."""
    assert data[at:at + 8] == HEADER_MAGIC, data[at:at + 8]
    nindex, hsize = struct.unpack(">II", data[at + 8:at + 16])
    store = at + 16 + nindex * 16
    entries: dict[int, object] = {}
    last_offset = -1
    for i in range(nindex):
        tag, kind, offset, count = struct.unpack(">IIiI", data[at + 16 + i * 16:at + 32 + i * 16])
        if tag in (62, 63):  # the region entry: its trailer is the last 16 bytes of the store
            assert kind == BIN and count == 16 and offset == hsize - 16, (tag, kind, offset, count)
            assert data[store + offset:store + offset + 16] == struct.pack(">IIiI", tag, BIN, -nindex * 16, 16)
            continue
        assert offset >= last_offset, ("offsets rise with tags", tag)
        last_offset = offset
        raw = store + offset
        if kind == INT32:
            assert offset % 4 == 0
            entries[tag] = list(struct.unpack(f">{count}I", data[raw:raw + 4 * count]))
        elif kind == INT16:
            assert offset % 2 == 0
            entries[tag] = list(struct.unpack(f">{count}H", data[raw:raw + 2 * count]))
        elif kind in (STRING, I18N):
            entries[tag] = data[raw:data.index(b"\0", raw)].decode()
        elif kind == STRING_ARRAY:
            items, pos = [], raw
            for _ in range(count):
                end = data.index(b"\0", pos)
                items.append(data[pos:end].decode())
                pos = end + 1
            entries[tag] = items
        else:
            entries[tag] = data[raw:raw + count]
    return entries, store + hsize


def cpio_entries(payload: bytes) -> list[tuple[str, int, bytes]]:
    """(name, mode, data) of every `newc` entry before the trailer."""
    out, at = [], 0
    while True:
        assert payload[at:at + 6] == b"070701", payload[at:at + 6]
        f = [int(payload[at + 6 + 8 * i:at + 14 + 8 * i], 16) for i in range(13)]
        mode, size, namesize = f[1], f[6], f[11]
        name = payload[at + 110:at + 110 + namesize - 1].decode()
        body = (at + 110 + namesize + 3) // 4 * 4
        if name == "TRAILER!!!":
            return out
        out.append((name, mode, payload[body:body + size]))
        at = (body + size + 3) // 4 * 4


def parse(data: bytes) -> tuple[dict[int, object], dict[int, object], bytes]:
    """(signature entries, header entries, payload) of an .rpm; the lead and every digest are checked."""
    assert data[:4] == b"\xed\xab\xee\xdb" and len(data) > 96
    major, minor, kind, arch = struct.unpack(">BBHH", data[4:10])
    assert (major, minor, kind, arch) == (3, 0, 0, 1)
    assert struct.unpack(">HH", data[76:80]) == (1, 5)
    sig, at = read_header(data, 96)
    at = 96 + (at - 96 + 7) // 8 * 8
    header, end = read_header(data, at)
    payload = data[end:]
    assert sig[TAGS["SHA256"]] == hashlib.sha256(data[at:end]).hexdigest()
    assert sig[TAGS["SIGSIZE"]] == [len(data) - at]
    assert sig[TAGS["PAYLOADSIZE"]] == [len(gzip.decompress(payload))]
    return sig, header, payload


class RpmTest(PackageCase):
    def rpm(self, root: str) -> str:
        return os.path.join(root, "target/package", RPM)

    def built(self, name: str, manifest: str) -> tuple[str, bytes]:
        root = self.project(name, manifest)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        return root, slurp(self.rpm(root), "rb")

    def test_header_files_and_payload(self) -> None:
        root, data = self.built("rpm", RPM_MANIFEST)
        _, h, payload = parse(data)
        self.assertEqual([h[TAGS[k]] for k in ("NAME", "VERSION", "RELEASE", "OS", "ARCH")],
                         ["greet", "1.2.0", "1", "linux", "x86_64"])
        self.assertEqual(h[TAGS["SUMMARY"]], "Say hello to people")
        self.assertEqual((h[TAGS["LICENSE"]], h[TAGS["URL"]]), ("MIT", "https://example.com/greet"))
        self.assertEqual(h[TAGS["PACKAGER"]], "Ada <ada@example.com>")
        self.assertEqual((h[TAGS["PAYLOADFORMAT"]], h[TAGS["PAYLOADCOMPRESSOR"]]), ("cpio", "gzip"))
        self.assertNotIn(TAGS["POSTIN"], h, "no unit, no scriptlets")
        dirs, ix, bases = h[TAGS["DIRNAMES"]], h[TAGS["DIRINDEXES"]], h[TAGS["BASENAMES"]]
        paths = [dirs[i] + b for i, b in zip(ix, bases)]
        self.assertEqual(paths, sorted(paths))
        for want in ("/usr/bin/greet", "/etc/greet/greet.toml", "/usr/share/man/man1/greet.1",
                     "/usr/share/doc/greet/LICENSE"):
            self.assertIn(want, paths)
        entries = cpio_entries(gzip.decompress(payload))
        self.assertEqual(["." + p for p in paths], [e[0] for e in entries])
        by = dict(zip(paths, zip(h[TAGS["FILESIZES"]], h[TAGS["FILEDIGESTS"]], h[TAGS["FILEFLAGS"]],
                                 h[TAGS["FILEMODES"]])))
        for (name, mode, body), path in zip(entries, paths):
            size, digest, flags, fmode = by[path]
            self.assertEqual((size, digest, fmode), (len(body), hashlib.sha256(body).hexdigest(), mode), path)
            self.assertEqual(flags & 1, 1 if path.startswith("/etc/") else 0, path)
        self.assertEqual(dict((e[0], e[2]) for e in entries)["./usr/bin/greet"], static_elf())
        self.assertEqual(by["/usr/bin/greet"][3], 0o100755)
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        self.assertIn(f"{hashlib.sha256(data).hexdigest()}  {RPM}\n", sums)

    def test_unit_scriptlets(self) -> None:
        _, data = self.built("svc", RPM_SERVICE_MANIFEST)
        _, h, _ = parse(data)
        post, pre = h[TAGS["POSTIN"]], h[TAGS["PREUN"]]
        self.assertIn("systemctl enable --now 'greet.service'", post)
        self.assertIn("systemctl try-restart 'greet.service'", post)
        self.assertIn('[ "$1" -eq 0 ]', pre)
        self.assertIn("systemctl disable --now 'greet.service'", pre)
        self.assertIn("daemon-reload", h[TAGS["POSTUN"]])
        self.assertIn("/usr/lib/systemd/system/greet.service",
                      [d + b for d, b in zip((h[TAGS["DIRNAMES"]][i] for i in h[TAGS["DIRINDEXES"]]),
                                             h[TAGS["BASENAMES"]])])

    def test_the_same_input_makes_the_same_rpm(self) -> None:
        a, b = self.project("a", RPM_MANIFEST), self.project("b", RPM_MANIFEST)
        self.assertEqual(self.package(a, umask=0o022).returncode, 0)
        self.assertEqual(self.package(b, umask=0o077).returncode, 0)
        self.assertEqual(slurp(self.rpm(a), "rb"), slurp(self.rpm(b), "rb"))
        _, h, _ = parse(slurp(self.rpm(a), "rb"))
        self.assertEqual(h[1006], [int(EPOCH)], "the build time is the archive epoch")

    @unittest.skipUnless(shutil.which("rpm"), "rpm is not installed")
    def test_rpm_reads_the_package(self) -> None:
        root, _ = self.built("rpmq", RPM_MANIFEST)
        info = subprocess.run(["rpm", "-qip", self.rpm(root)], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(info.returncode, 0, info.stderr)
        for line in ("Name        : greet", "Version     : 1.2.0", "Release     : 1", "Architecture: x86_64"):
            self.assertIn(line, info.stdout)
        listing = subprocess.run(["rpm", "-qlp", self.rpm(root)], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(listing.returncode, 0, listing.stderr)
        self.assertIn("/usr/bin/greet", listing.stdout.split())
        check = subprocess.run(["rpm", "-K", self.rpm(root)], capture_output=True, text=True, timeout=TIMEOUT)
        self.assertEqual(check.returncode, 0, check.stdout + check.stderr)


if __name__ == "__main__":
    unittest.main()
