"""charmc's own wasm32-wasi build (`src/main_wasm.charmi`, the wasm seed and the VS Code server) must pass
`charmc check`: a std module WASI cannot back (std.event, std.thread, ...) imported anywhere in its import graph is
F0204 (wave 13's deps.charmi imported std.event).  `check` runs the whole front end, where F0204 is reported,
so it catches what `build --target wasm32-wasi` would, without the code generation.

    uv run python -m unittest tests.charmc.test_wasm_target   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import subprocess
import sys
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 600.0


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


if not _available():
    raise unittest.SkipTest("no charmc built (uv run python tests/charmc/wasm_build.py)")


class WasmTarget(unittest.TestCase):
    def test_main_wasm_checks_for_wasm32_wasi(self) -> None:
        r = subprocess.run([*_compiler.command(), "check", "src/main_wasm.charmi", "--target", "wasm32-wasi"],
                           cwd=os.path.join(ROOT, "charmc"), stdin=subprocess.DEVNULL, capture_output=True,
                           text=True, timeout=TIMEOUT)
        # style lints warn on charmc's own sources; only an error fails the check
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertNotIn("error[", r.stderr)


if __name__ == "__main__":
    unittest.main()
