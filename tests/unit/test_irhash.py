"""tools/irhash.py: the IR-hash oracle's decisions (decisions D-1479); no compiles."""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

REQUIRES_CHARMC = True  # tests/run_tests.py: a skip here fails the gate
ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))

import irhash  # noqa: E402


def keys(salt: str = "s", static_salt: str = "ss", **k: str) -> dict:
    return {"version": irhash.VERSION, "salt": salt, "static_salt": static_salt,
            "keys": {f"tests/run/{n}.charmi": v for n, v in k.items()}}


def master(cross: dict[str, list[str]], static_pass: bool = True, **k: str) -> dict:
    m = keys(**k)
    m["cross_pass"] = {f"tests/run/{n}.charmi": t for n, t in cross.items()}
    m["static_pass"] = static_pass
    return m


class OracleTests(unittest.TestCase):
    def test_cross_skips_only_unchanged_passed_items(self) -> None:
        m = master({"a": ["t1", "t2"], "b": ["t1"]}, a="1", b="2", c="3")
        got = irhash.cross_skips(m, keys(a="1", b="9", c="3", d="4"))
        self.assertEqual(got, {("tests/run/a.charmi", "t1"), ("tests/run/a.charmi", "t2")})

    def test_cross_salt_or_version_change_skips_nothing(self) -> None:
        m = master({"a": ["t1"]}, a="1")
        self.assertEqual(irhash.cross_skips(m, keys(salt="other", a="1")), set())
        k = keys(a="1")
        k["version"] = irhash.VERSION + 1
        self.assertEqual(irhash.cross_skips(m, k), set())

    def test_static_verdict(self) -> None:
        m = master({}, a="1", b="2")
        self.assertTrue(irhash.static_verdict(m, keys(a="1", b="2", new="5"))[0])  # a new program does not count
        self.assertFalse(irhash.static_verdict(m, keys(a="1", b="3"))[0])
        self.assertFalse(irhash.static_verdict(m, keys(static_salt="x", a="1", b="2"))[0])
        self.assertFalse(irhash.static_verdict(master({}, static_pass=False, a="1"), keys(a="1"))[0])

    def test_globs(self) -> None:
        self.assertTrue(irhash.matches("std/a/b.charmi", ("std/**",)))
        self.assertFalse(irhash.matches("std/a/b.charmi", irhash.SALT_GLOBS))
        self.assertTrue(irhash.matches("std/a/b.charmi", irhash.STATIC_SALT_GLOBS))
        self.assertTrue(irhash.matches("tests/compiler.py", ("tests/*.py",)))
        self.assertFalse(irhash.matches("tests/unit/test_x.py", ("tests/*.py",)))
        self.assertTrue(irhash.matches("charmc/src/sema/ct/eval.charmi", irhash.TARGET_SENSITIVE))
        self.assertFalse(irhash.matches("charmc/src/sema/expr.charmi", irhash.SALT_GLOBS))
        self.assertTrue(irhash.matches("tests/run/pkg/src/m.charmi", irhash.STATIC_SALT_GLOBS))
        self.assertFalse(irhash.matches("tests/run/a.charmi", irhash.STATIC_SALT_GLOBS))

    def test_parse_depfile_normalizes_std_and_continuations(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            dep_text = (
                f"{d}/out/a.out: {d}/tests/run/foo.charmi \\\n"
                f"  /other/checkout/std/json.charmi {d}/std/mem.charmi\n"
            )
            deps = irhash.parse_depfile(dep_text, root=d)
            self.assertEqual(deps, ["std/json.charmi", "std/mem.charmi", "tests/run/foo.charmi"])

    def test_target_sensitive_files_exist(self) -> None:
        for g in irhash.TARGET_SENSITIVE:
            if "*" not in g:
                self.assertTrue(os.path.isfile(os.path.join(ROOT, g)), g)

    def test_find_walks_first_parents(self) -> None:
        head = subprocess.run(["git", "rev-parse", "HEAD~1"], cwd=ROOT, capture_output=True, text=True)
        if head.returncode != 0:
            self.skipTest("no parent commit")
        with tempfile.TemporaryDirectory() as d:
            self.assertEqual(irhash.find("HEAD", d), "")
            p = os.path.join(d, head.stdout.strip() + ".json")
            irhash.write_json(p, keys())
            self.assertEqual(irhash.find("HEAD", d), p)
            self.assertEqual(irhash.read_json(p)["salt"], "s")


if __name__ == "__main__":
    unittest.main()
