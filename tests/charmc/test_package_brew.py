"""`charmi package --format brew`: the Homebrew formula, from the outside.

* the formula names the tarball's url (from `[package.dist] url`) and the sha256 of the bytes written;
* a service gets `service do`; `instances = true` gets caveats naming `service install --instance I` instead;
* a missing or malformed `url` is refused before anything is built.

The formula text itself is unit-tested in charmc/src/tools/brewformula.charmi.

    uv run python -m unittest tests.charmc.test_package_brew   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import hashlib
import os
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
sys.path.insert(0, os.path.dirname(os.path.dirname(HERE)))
from tests.charmc.test_package_cmd import MANIFEST, TARGET, TOP, PackageCase, slurp  # noqa: E402

URL = "https://example.com/greet/v{version}/{archive}"
BREW = (
    MANIFEST + 'description = "Say hello"\nhomepage = "https://example.com/greet"\n'
    f'[package.dist]\nformats = ["brew"]\nurl = "{URL}"\n'
)


class BrewTest(PackageCase):
    def formula(self, root: str) -> str:
        return slurp(os.path.join(root, "target/package/greet.rb"))

    def test_formula_names_the_url_and_the_sha_of_the_tarball(self) -> None:
        root = self.project("brew", BREW)
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        sha = hashlib.sha256(slurp(self.archive(root), "rb")).hexdigest()
        text = self.formula(root)
        self.assertTrue(text.startswith('class Greet < Formula\n  desc "Say hello"\n'), text)
        self.assertIn('  homepage "https://example.com/greet"\n  version "1.2.0"\n  license "MIT"\n', text)
        self.assertIn(f'    on_intel do\n      url "https://example.com/greet/v1.2.0/{TOP}.tar.gz"\n'
                      f'      sha256 "{sha}"\n', text)
        self.assertIn('    bin.install "bin/greet"\n', text)
        self.assertNotIn("service", text)

    def test_service_do_for_one_instance_caveats_for_instances(self) -> None:
        one = self.project("one", BREW + "[package.service]\n")
        self.assertEqual(self.package(one).returncode, 0)
        text = self.formula(one)
        self.assertIn('  service do\n    run [opt_bin/"greet"]\n', text)
        self.assertNotIn("caveats", text)
        many = self.project("many", BREW + "[package.service]\ninstances = true\n")
        self.assertEqual(self.package(many).returncode, 0)
        text = self.formula(many)
        self.assertNotIn("service do", text)
        self.assertIn("      greet service install --instance I\n", text)

    def test_url_is_required_and_checked_before_building(self) -> None:
        bare = self.project("bare", MANIFEST + '[package.dist]\nformats = ["brew"]\n')
        r = self.package(bare)
        self.assertEqual(r.returncode, 1)
        self.assertIn("the brew format needs `[package.dist] url`", r.stderr)
        self.assertIn("{version} and {archive}", r.stderr)
        self.assertFalse(os.path.exists(self.archive(bare)), "nothing is built first")
        typo = self.project("typo", BREW.replace("{archive}", "{archve}"))
        r = self.package(typo)
        self.assertEqual(r.returncode, 1)
        self.assertIn("not {version} or {archive}", r.stderr)


if __name__ == "__main__":
    unittest.main()
