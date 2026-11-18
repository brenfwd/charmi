"""Every third_party/deps.toml entry names its SPDX license and the license text is found (tools/third_party_licenses.py)."""

from __future__ import annotations

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import deps  # noqa: E402
import third_party_licenses as tpl  # noqa: E402


class ThirdPartyLicenses(unittest.TestCase):
    def test_every_entry_has_a_license_and_its_text(self) -> None:
        manifest = deps.manifest()
        for name, d in deps.primary(manifest).items():
            with self.subTest(dep=name):
                found = tpl.texts(name, d, manifest)
                self.assertTrue(all(text.strip() for _, text in found))

    def test_missing_license_or_text_fails(self) -> None:
        with self.assertRaises(ValueError):
            tpl.texts("x", {"version": "1"}, {})
        with self.assertRaises(ValueError):
            tpl.texts("x", {"version": "1", "license": "MIT"}, {})
        with self.assertRaises(ValueError):
            tpl.texts("x", {"license": "MIT", "license_text": "no/such/file"}, {})

    def test_generated_file_names_every_dependency(self) -> None:
        manifest = deps.manifest()
        text = tpl.generate(manifest)
        for name, d in deps.primary(manifest).items():
            self.assertIn(f"{name} {d['version']}\nSPDX: {d['license']}", text)
        self.assertIn("Linux-syscall-note", text)


if __name__ == "__main__":
    unittest.main()
