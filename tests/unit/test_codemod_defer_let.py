"""tools/codemods/defer_let.py: a binding plus its release on the next line becomes `defer let` (D-defer-let)."""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools", "codemods"))

import defer_let  # noqa: E402


class DeferLetCodemod(unittest.TestCase):
    def assert_converts(self, src: str, want: str, count: int) -> None:
        got, n = defer_let.convert(src)
        self.assertEqual(got, want)
        self.assertEqual(n, count)
        self.assertEqual(defer_let.convert(got), (got, 0))  # re-runnable

    def test_every_release_method(self) -> None:
        for m in defer_let.RELEASE_METHODS:
            with self.subTest(method=m):
                self.assert_converts(
                    f"    var x = make()?\n    defer x.{m}()\n    use(x)\n",
                    "    defer var x = make()?\n    use(x)\n",
                    1,
                )

    def test_errdefer_and_typed_let(self) -> None:
        self.assert_converts(
            "    let f: File = open(p)?\n    errdefer f.close()\n    var g = m.lock()\n    defer g.unlock()\n",
            "    errdefer let f: File = open(p)?\n    defer var g = m.lock()\n",
            2,
        )

    def test_left_alone(self) -> None:
        cases = {
            "other method": "    var x = make()\n    defer x.flush()\n",
            "other name": "    var x = make()\n    defer y.close()\n",
            "other indent": "    var x = make()\n        defer x.close()\n",
            "with arguments": "    var x = make()\n    defer x.close(1)\n",
            "a gap": "    var x = make()\n\n    defer x.close()\n",
            "multi-line value": "    var x = make(\n    defer x.close()\n",
            "let else": "    let x = get() else return\n    defer x.close()\n",
            "discard": "    let _ = make()\n    defer _.close()\n",
            "in a string": '    let s = """\n    var x = make()\n    defer x.close()\n"""\n',
            "in a quote": "    quote {\n    var x = make()\n    defer x.close()\n    }\n",
        }
        for what, src in cases.items():
            with self.subTest(case=what):
                self.assertEqual(defer_let.convert(src), (src, 0))

    def test_tree_is_converted(self) -> None:
        """charmc/ and std/ hold no binding the codemod would still convert (phase B ran it)."""
        files = subprocess.run(
            ["git", "ls-files", "charmc/src", "std"], cwd=ROOT, capture_output=True, text=True, check=True
        ).stdout.split()
        left = []
        for f in files:
            if f.endswith(".charmi"):
                with open(os.path.join(ROOT, f)) as fh:
                    if defer_let.convert(fh.read())[1]:
                        left.append(f)
        self.assertEqual(left, [])


if __name__ == "__main__":
    unittest.main()
