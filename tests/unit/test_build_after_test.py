"""`charmi build`, `check` and `test` of one package share its build cache (spec 8.7).

`T.name` is written as seen from the module the program starts from (3.2), which is `main` for a build and the first
file with a test for `charmi test`: a result the one command left in the cache is no result for the other.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import tempfile
import unittest

from tests import compiler

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
HANG = 300  # seconds: only stops a hung compiler

MAIN = """import api

pub fn main(env: &Env) !void { env.println("{}", api.shown()) }
"""

# `label` is a generic function, so its body is a cached result of the package.
API = """const Export = struct { pub at: i32 }

fn label(comptime T: type, x: &T) []u8 {
    _ = x
    T.name
}

pub fn shown() []u8 { label(Export, &Export { at: 1 }) }

test "a type of the first file is written by its name alone" { expect shown() == "Export" }
"""


class OneCacheForEveryCommand(unittest.TestCase):
    def setUp(self) -> None:
        self.work = os.path.realpath(tempfile.mkdtemp(prefix="charmi-warm-"))
        self.addCleanup(shutil.rmtree, self.work, ignore_errors=True)
        os.makedirs(os.path.join(self.work, "app", "src"))
        for rel, text in {"charmi.toml": '[package]\nname = "app"\n', "src/main.charmi": MAIN, "src/api.charmi": API}.items():
            with open(os.path.join(self.work, "app", rel), "w", encoding="utf-8") as f:
                f.write(text)

    def charmi(self, command: str) -> str:
        env = {**os.environ, "XDG_CACHE_HOME": os.path.join(self.work, "cache")}
        done = subprocess.run([*compiler.command(), command, "--stdlib", os.path.join(ROOT, "std")],
                              cwd=os.path.join(self.work, "app"), env=env, stdin=subprocess.DEVNULL,
                              capture_output=True, text=True, timeout=HANG)
        self.assertEqual(done.returncode, 0, f"charmi {command}: {done.stdout}{done.stderr}")
        return done.stdout

    def test_a_test_after_a_check(self) -> None:
        self.charmi("check")
        self.assertIn("1 passed", self.charmi("test"))

    def test_a_check_after_a_test(self) -> None:
        self.charmi("test")
        self.charmi("check")


if __name__ == "__main__":
    unittest.main()
