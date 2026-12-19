"""No module-scope mutable state outside `base/` and `jobs/`.

A top-level `var` is state shared by every job and session of the compiler; the deterministic, incremental compiler
keeps such state only in the foundations that make it safe (`base/`, `jobs/`).  Everything else passes its state
in a value.  A `var` inside a function or a type body is not module state.

Run: `python3 charmc2/tests/module_state.py` (or `./x next lint`).
"""

from __future__ import annotations

import sys
import unittest

import srckit
from srckit import Files, ct

# Directories (below charmc2/src) that may hold module-scope `var`s; a subdirectory is included.
ALLOWED = ("base/", "jobs/")


def findings(files: Files) -> list[str]:
    found = []
    for rel, text in files.items():
        if rel.startswith(ALLOWED):
            continue
        for item in srckit.top_items(ct.tokenize(text)):
            if item.keyword == "var":
                found.append(f"{rel}:{item.line}: module-scope `var {item.name}`")
    return found


def main() -> int:
    found = findings(srckit.load())
    for line in found:
        print(line)
    print(f"module state: {len(found)} finding(s)" if found else "module state: ok")
    return 1 if found else 0


class RealTree(unittest.TestCase):
    def test_no_module_var_outside_the_foundations(self) -> None:
        self.assertEqual(findings(srckit.load()), [])


class Detection(unittest.TestCase):
    def test_a_top_level_var_is_found(self) -> None:
        self.assertEqual(findings({"a/x.charmi": "pub var counter: u32 = 0\n"}), ["a/x.charmi:1: module-scope `var counter`"])

    def test_the_foundations_may_hold_one(self) -> None:
        self.assertEqual(findings({"base/x.charmi": "var n: u32 = 0\n", "jobs/y.charmi": "var m: u32 = 0\n"}), [])

    def test_locals_and_fields_are_not_module_state(self) -> None:
        text = "const S = struct {\n    pub mut n: u32,\n}\nfn f() void {\n    var x = 1\n}\n"
        self.assertEqual(findings({"a/x.charmi": text}), [])

    def test_a_const_is_not_a_var(self) -> None:
        self.assertEqual(findings({"a/x.charmi": "const LIMIT: u32 = 3\n"}), [])


if __name__ == "__main__":
    if len(sys.argv) > 1 and sys.argv[1] == "--list":
        sys.exit(main())
    unittest.main()
