"""The source checks of compiler/tests (exports header, pub doc, stub rows, module state, catch-all arms, CLI flags,
diagnostic codes): each detects what it forbids and passes what it allows, on small in-memory trees."""

import os
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "compiler", "tests"))

import cli_flags  # noqa: E402
import diag_codes  # noqa: E402
import exports_header  # noqa: E402
import module_state  # noqa: E402
import no_catch_all  # noqa: E402
import pub_doc  # noqa: E402
import stub_rows  # noqa: E402

CHECKS = (cli_flags, diag_codes, exports_header, module_state, no_catch_all, pub_doc, stub_rows)


def load_tests(loader, tests, pattern):
    suite = unittest.TestSuite()
    for module in CHECKS:
        suite.addTests(loader.loadTestsFromTestCase(module.Detection))
    return suite


if __name__ == "__main__":
    unittest.main()
