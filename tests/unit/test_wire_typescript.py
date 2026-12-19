"""std.wire.typescript against std.wire: tests/wire_ts/codec.charmi generates the TypeScript codec and std.wire's
bytes for sample values; tests/wire_ts/codec.test.ts (bun) decodes and re-encodes them, and writes values and broken
inputs of its own, which the Charmi decoder must read back byte for byte or refuse with the same error."""

import json
import os
import shutil
import subprocess
import tempfile
import unittest
from pathlib import Path

from tests.unit.gaps import gap
from tests import compiler

ROOT = Path(__file__).resolve().parents[2]
CASE = ROOT / "tests" / "wire_ts"


class WireTypescriptTest(unittest.TestCase):
    maxDiff = None

    @gap("compiler/src/sema/wire/TODO.md", "std.wire TypeScript of `[]u8` fields")
    @unittest.skipUnless(shutil.which("bun"), "bun is not installed")
    def test_typescript_codec_matches_std_wire(self) -> None:
        compiler.skip_without_charmi(self)
        with tempfile.TemporaryDirectory(prefix="wire-ts-") as tmp:
            work = Path(tmp)
            exe = work / "codec"
            b = subprocess.run(
                [*compiler.command(), "build", str(CASE / "codec.charmi"), "-o", str(exe)],
                capture_output=True, text=True, timeout=600, cwd=ROOT,
            )
            self.assertEqual(b.returncode, 0, b.stdout + b.stderr)

            def run(*args: str) -> str:
                r = subprocess.run([str(exe), *args], capture_output=True, text=True, timeout=60)
                self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                return r.stdout

            (work / "codec.ts").write_text(run("ts"))
            (work / "vectors.txt").write_text(run("vectors"))
            shutil.copy(CASE / "codec.test.ts", work / "codec.test.ts")
            t = subprocess.run(
                ["bun", "test", "./codec.test.ts"], cwd=work, capture_output=True, text=True, timeout=120,
                env={**os.environ, "NO_COLOR": "1"},
            )
            self.assertEqual(t.returncode, 0, t.stdout + t.stderr)

            cases = json.loads((work / "out.json").read_text())
            got = run("check", *[c["hex"] for c in cases]).splitlines()
            self.assertEqual(got, [c["want"] for c in cases])


if __name__ == "__main__":
    unittest.main()
