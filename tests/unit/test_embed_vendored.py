"""tools/embed_vendored.py: the std chunks listed in MANIFEST.txt."""

from __future__ import annotations

import hashlib
import os
import sys
import tempfile
import unittest
from unittest import mock

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import embed_vendored  # noqa: E402


class StdManifestTests(unittest.TestCase):
    def test_the_std_entry_carries_the_first_party_packages(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, pkg, out = os.path.join(tmp, "std"), os.path.join(tmp, "pkg"), os.path.join(tmp, "out")
            os.makedirs(src)
            os.makedirs(os.path.join(pkg, "web", "src"))
            with open(os.path.join(src, "mem.charmi"), "w") as f:
                f.write("")
            with open(os.path.join(pkg, "web", "charmi.toml"), "w") as f:
                f.write('[package]\nname = "web"\n')
            packed: list[str] = []

            def capture(entry: str, _out: str) -> None:
                for d, _, files in os.walk(entry):
                    packed.extend(os.path.relpath(os.path.join(d, n), entry) for n in files)

            with mock.patch.object(embed_vendored, "write_entry", capture):
                embed_vendored.pack_std(out, src, pkg)
            self.assertIn(os.path.join(".pkg", "web", "charmi.toml"), packed)
            self.assertIn("mem.charmi", packed)

    def test_manifest_lists_every_std_chunk(self) -> None:
        with tempfile.TemporaryDirectory() as tmp:
            src, out = os.path.join(tmp, "std"), os.path.join(tmp, "out")
            os.makedirs(src)
            with open(os.path.join(src, "big.charmi"), "wb") as f:
                f.write(os.urandom(4096))  # incompressible: a tiny CHUNK cuts the pack into several files
            with mock.patch.object(embed_vendored, "CHUNK", 1024):
                embed_vendored.pack_std(out, src, os.path.join(tmp, "no-pkg"))
            chunks = sorted(os.listdir(out))
            self.assertGreater(len(chunks), 1)
            lines = embed_vendored.std_manifest_lines(out)
            self.assertEqual(len(lines), len(chunks))
            for name, line in zip(chunks, lines):
                with open(os.path.join(out, name), "rb") as fh:
                    self.assertEqual(line, f"std/{name} {hashlib.sha256(fh.read()).hexdigest()}\n")


if __name__ == "__main__":
    unittest.main()
