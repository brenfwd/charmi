"""The VS Code grammar crosscheck (editors/vscode/test/crosscheck.ts) must not hang silently: a stuck lexer batch is
killed at CROSSCHECK_BATCH_TIMEOUT_S and the files it was lexing are named, with the child's stderr forwarded."""

from __future__ import annotations

import json
import os
import shutil
import subprocess
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
VSCODE = os.path.join(ROOT, "editors", "vscode")
SAMPLE = os.path.join(VSCODE, "test", "grammar", "builtins.charmi")


class CrosscheckHangTest(unittest.TestCase):
    @unittest.skipUnless(shutil.which("bun") and os.path.isdir(os.path.join(VSCODE, "node_modules")),
                         "needs bun and editors/vscode/node_modules")
    def test_hung_lexer_batch_times_out_and_is_named(self):
        env = dict(os.environ, CROSSCHECK_BATCH_TIMEOUT_S="1",
                   CROSSCHECK_LEX_CMD=json.dumps(["sh", "-c", "echo lexer-stderr >&2; sleep 600", "sh"]))
        # the 120 s only stops the test if the timeout regresses (the hang this guards against)
        r = subprocess.run(["bun", os.path.join(VSCODE, "test", "crosscheck.ts"), SAMPLE], env=env, cwd=VSCODE,
                           capture_output=True, text=True, timeout=120)
        self.assertNotEqual(r.returncode, 0)
        self.assertIn("lexing batch 1/1", r.stderr)
        self.assertIn("lexer-stderr", r.stderr)
        self.assertIn("timed out after 1s", r.stderr)
        self.assertIn("builtins.charmi", r.stderr)


if __name__ == "__main__":
    unittest.main()
