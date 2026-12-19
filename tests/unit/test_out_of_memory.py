"""Running out of memory is I0101 (exit status 3), never I0001 (an internal compiler error).

The child compiler runs under a small RLIMIT_DATA (not RLIMIT_AS: a static charmi's Scudo allocator reserves
about 180 GiB of address space up front and aborts when an address-space cap refuses it): the pipeline thread's 8 GiB stack reservation (compiler/src/main.charmi,
PIPELINE_STACK) must still fit, so the limits are measured from that reservation.  A limit below it fails to start the
compiler thread; a limit a little above it leaves too little for a compile of a large source (and if the baseline differs, the thread fails to start: still I0101).  Either way the output
is I0101 and never I0001.  No timing is asserted; each child has a timeout that only stops a hang.
"""

from __future__ import annotations

import os
import resource
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler
from tests.unit.test_embed import ROOT, cli_env

STDLIB = ["--stdlib", os.path.join(ROOT, "std")]
MIB = 1024 * 1024
STACK_MIB = 8 * 1024  # PIPELINE_STACK
LINES = 300_000  # a source of about 9 MB: far more heap than the margins below leave


def limited(limit_mib: int):
    def apply() -> None:
        limit = limit_mib * MIB
        resource.setrlimit(resource.RLIMIT_DATA, (limit, limit))
    return apply


@unittest.skipUnless(sys.platform.startswith("linux"), "the data cap (RLIMIT_DATA) is enforced on Linux only")
class OutOfMemoryTests(unittest.TestCase):
    def check(self, source: str, margin_mib: int) -> subprocess.CompletedProcess:
        with tempfile.TemporaryDirectory(prefix="charmi-oom-") as d:
            os.makedirs(os.path.join(d, "src"))
            with open(os.path.join(d, "charmi.toml"), "w") as f:
                f.write('[package]\nname = "p"\n')
            with open(os.path.join(d, "src", "main.charmi"), "w") as f:
                f.write(source)
            return subprocess.run([*compiler.command(), "check", *STDLIB], cwd=d, env=cli_env(),
                                  capture_output=True, text=True, timeout=600,
                                  preexec_fn=limited(STACK_MIB + margin_mib))

    def assert_out_of_memory(self, proc: subprocess.CompletedProcess) -> None:
        self.assertNotIn("I0001", proc.stderr)
        self.assertNotIn("internal compiler error", proc.stderr)
        self.assertIn("error[I0101]", proc.stderr)
        self.assertIn("the compiler needs more memory", proc.stderr)
        self.assertEqual(proc.returncode, 3, proc.stderr)

    @gap("compiler/src/driver/build/TODO.md", "I0101 when the compiler runs out of memory")
    def test_no_room_for_the_compiler_thread_is_i0101(self):
        self.assert_out_of_memory(self.check("pub fn main() i32 { 0 }\n", margin_mib=100))

    @gap("compiler/src/driver/build/TODO.md", "I0101 when the compiler runs out of memory")
    def test_a_large_source_in_a_small_address_space_is_i0101(self):
        body = "".join(f"    let a{i}: i32 = {i}\n" for i in range(LINES))
        self.assert_out_of_memory(self.check("pub fn main() i32 {\n" + body + "    0\n}\n", margin_mib=510))


if __name__ == "__main__":
    unittest.main()
