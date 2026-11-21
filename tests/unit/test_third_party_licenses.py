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

    def test_every_license_is_compatible_with_ours(self) -> None:
        for name, d in deps.primary(deps.manifest()).items():
            with self.subTest(dep=name):
                self.assertEqual(tpl.disallowed(d["license"]), [], f"{name}: license id not allowed (see CLAUDE.md)")

    def test_expression_rules(self) -> None:
        self.assertEqual(tpl.disallowed("MIT OR GPL-3.0-only"), [])
        self.assertEqual(tpl.disallowed("(MIT OR ISC) AND BSD-3-Clause"), [])
        self.assertEqual(tpl.disallowed("MIT AND GPL-2.0-only"), ["GPL-2.0-only"])
        self.assertEqual(tpl.disallowed("GPL-2.0-only OR MPL-2.0"), ["GPL-2.0-only", "MPL-2.0"])
        self.assertEqual(tpl.disallowed("Apache-2.0 WITH LLVM-exception"), [])
        self.assertEqual(tpl.disallowed("GPL-2.0-only WITH Classpath-exception-2.0"),
                         ["GPL-2.0-only WITH Classpath-exception-2.0"])


if __name__ == "__main__":
    unittest.main()
