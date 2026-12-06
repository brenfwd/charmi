"""`testing.skip` in `charmi test` (text and `--json`), and a file test running in its package root.

    uv run python -m unittest tests.charmc.test_test_skip   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0

MAIN = """import std.testing
import std.fs

pub fn main(env: Env) !void {
    env.finish()
    Ok()
}

test "reads a package fixture" (env: &Env) {
    defer var data = env.fs().read_file(env.allocator(), "fixtures/x.txt")?
    testing.expect(data.len() == 5)?
}

test "skips a missing optional fixture" (env: &Env) {
    testing.skip_unless(env.fs().exists("fixtures/big.jpg"), "no fixtures/big.jpg")?
    testing.expect(false)?
}

test "fails" {
    testing.expect(false)?
}
"""


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


class TestSkip(unittest.TestCase):
    @classmethod
    def setUpClass(cls) -> None:
        cls.tmp = tempfile.mkdtemp(prefix="charmi-testskip-")
        cls.pkg = os.path.join(cls.tmp, "skips")
        os.makedirs(os.path.join(cls.pkg, "src"))
        os.makedirs(os.path.join(cls.pkg, "fixtures"))
        for rel, text in {"charmi.toml": '[package]\nname = "skips"\n', "src/main.charmi": MAIN,
                          "fixtures/x.txt": "hello"}.items():
            with open(os.path.join(cls.pkg, rel), "w", encoding="utf-8") as f:
                f.write(text)
        cls.env = dict(os.environ, HOME=cls.tmp, XDG_CACHE_HOME=os.path.join(cls.tmp, ".cache"))

    @classmethod
    def tearDownClass(cls) -> None:
        shutil.rmtree(cls.tmp, ignore_errors=True)

    def run_test(self, *args: str, cwd: str | None = None) -> subprocess.CompletedProcess:
        return subprocess.run([*_compiler.command(), "test", *args], cwd=cwd or self.pkg, env=self.env,
                              stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)

    def test_text_report(self) -> None:
        r = self.run_test("--filter", "fixture")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn('test main: "reads a package fixture" ... ok\n', r.stdout)
        self.assertIn('test main: "skips a missing optional fixture" ... SKIPPED (no fixtures/big.jpg)\n', r.stdout)
        self.assertIn('\nskipped:\n    main: "skips a missing optional fixture": no fixtures/big.jpg\n', r.stdout)
        self.assertIn("test result: ok. 1 passed; 0 failed; 1 skipped; 1 filtered out\n", r.stdout)

    def test_a_failure_still_fails_the_run(self) -> None:
        r = self.run_test()
        self.assertEqual(r.returncode, 1, r.stdout + r.stderr)
        self.assertIn("test result: FAILED. 1 passed; 1 failed; 1 skipped; 0 filtered out\n", r.stdout)

    def test_json(self) -> None:
        r = self.run_test("--json", "--filter", "skips")
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        events = [json.loads(line) for line in r.stdout.splitlines() if line.startswith("{")]
        skipped = [e for e in events if e.get("type") == "test"]
        self.assertEqual([(e["result"], e["reason"]) for e in skipped], [("skipped", "no fixtures/big.jpg")])

    def test_file_in_package_runs_in_the_package_root(self) -> None:
        # a file target, started from elsewhere, still finds the package's fixtures
        r = self.run_test(os.path.join(self.pkg, "src", "main.charmi"), "--filter", "reads", cwd=self.tmp)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 passed; 0 failed", r.stdout)


if __name__ == "__main__":
    unittest.main()
