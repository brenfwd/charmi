"""The tree's own compiler (build/next/charmc, `./x next build`) builds and runs a one-file program named the way
a user types it, from a directory outside every package: `run hello.charmi`, `run ./hello.charmi`.

`normalize` writes `./hello.charmi` as `hello.charmi`, whose directory is `.`: the program's root must hold it
(index/graph.charmi `file_module`, source/loader.charmi `below_dir`).  These run the binary, so they need it built."""

import os
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tools"))
from xcli import next as xnext  # noqa: E402

CHARMC = os.path.join(ROOT, "build", "next", "charmc")
HELLO = 'pub fn main(env: &Env) !void { env.stdout().write_all("Hello\\n")? }\n'
TIMEOUT = 300  # only stops a hung compile


@unittest.skipUnless(os.access(CHARMC, os.X_OK), "build/next/charmc is not built (`./x next build`)")
class RelativeProgramTests(unittest.TestCase):
    def run_hello(self, spelled: str) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory() as tmp:
            with open(os.path.join(tmp, "hello.charmi"), "w", encoding="utf-8") as f:
                f.write(HELLO)
            return subprocess.run([CHARMC, "run", spelled], cwd=tmp, env=xnext.own_std_env(), capture_output=True,
                                  text=True, timeout=TIMEOUT, check=False)

    def test_a_bare_file_name_runs(self):
        proc = self.run_hello("hello.charmi")
        self.assertEqual((proc.returncode, proc.stdout), (0, "Hello\n"), proc.stderr)

    def test_a_dot_slash_file_name_runs(self):
        proc = self.run_hello("./hello.charmi")
        self.assertEqual((proc.returncode, proc.stdout), (0, "Hello\n"), proc.stderr)


if __name__ == "__main__":
    unittest.main()
