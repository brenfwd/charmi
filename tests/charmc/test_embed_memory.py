"""A large ``@embed_file`` costs a small multiple of its size in compiler memory: a count (peak RSS), never a time.

A 20 MB embed peaked at 968 MB in ``charmc check`` (45x: each checker worker copied the whole source pool, and
every check key held a copy of the bytes); the pool is now shared with the workers and long texts are keyed by
their sha256.

    uv run python -m unittest tests.charmc.test_embed_memory   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

SIZE = 20_000_000
TIMEOUT = 600

# Runs the command and prints its exit code and the peak RSS (KiB) of the children.
PROBE = ("import resource, subprocess, sys; "
         "r = subprocess.run(sys.argv[1:], stdin=subprocess.DEVNULL, capture_output=True, text=True); "
         "sys.stderr.write(r.stdout + r.stderr); "
         "print(r.returncode, resource.getrusage(resource.RUSAGE_CHILDREN).ru_maxrss)")


def peak_check_kb(work: str, src: str) -> tuple[int, int, str]:
    path = os.path.join(work, "main.charmi")
    with open(path, "w", encoding="utf-8") as f:
        f.write(src)
    env = dict(os.environ, XDG_CACHE_HOME=os.path.join(work, "cache"))
    r = subprocess.run([sys.executable, "-c", PROBE, *_compiler.command(), "check", path], cwd=work, env=env,
                       stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
    code, kb = (int(x) for x in r.stdout.split()[-2:])
    return code, kb, r.stderr


class EmbedMemoryTests(unittest.TestCase):
    def test_a_20mb_embed_checks_within_eight_times_its_size(self) -> None:
        with tempfile.TemporaryDirectory() as work:
            with open(os.path.join(work, "big.bin"), "wb") as f:
                f.write(bytes(range(256)) * (SIZE // 256))
            code, base_kb, err = peak_check_kb(work, "pub fn main() i32 { 0 }\n")
            self.assertEqual(code, 0, err)
            code, kb, err = peak_check_kb(
                work,
                'const BIG: []u8 = @embed_file("big.bin")\n'
                "pub fn main() i32 { (BIG[BIG.len - 1] as i32) + (BIG.len % 7).truncate(i32) }\n",
            )
            self.assertEqual(code, 0, err)
            # 117 MB over an empty program's check when this was written (968 MB before).
            self.assertLess(kb - base_kb, 8 * SIZE // 1024, f"peak {kb} KiB, empty program {base_kb} KiB")


if __name__ == "__main__":
    unittest.main()
