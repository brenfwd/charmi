"""The language server and build steps (decision build-steps): it never runs a step; it notes, at the
`@embed_dir` call, a step that the next build would run."""

from __future__ import annotations

import os
import shutil
import stat
import tempfile
import unittest

from tests.lsp.lsp_client import LspClient

BUILD = "#!/bin/sh\necho run >> ../runs.log\nmkdir -p dist\ncp src/msg.txt dist/index.html\n"
MAIN = """const WEB = @embed_dir("../web/dist", build = "./build.sh")

pub fn main() i32 {
    i32.try_from(WEB.len()) ?? 0
}
"""


class BuildStepHintTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-lsp-steps-")
        self.pkg = os.path.join(self.tmp, "app")
        for rel, text in [("charmi.toml", '[package]\nname = "app"\n'), ("src/main.charmi", MAIN),
                          ("web/build.sh", BUILD), ("web/src/msg.txt", "hello")]:
            path = os.path.join(self.pkg, rel)
            os.makedirs(os.path.dirname(path), exist_ok=True)
            with open(path, "w", encoding="utf-8") as f:
                f.write(text)
        script = os.path.join(self.pkg, "web", "build.sh")
        os.chmod(script, os.stat(script).st_mode | stat.S_IXUSR)
        home = os.path.join(self.tmp, "home")
        self.c = LspClient(env={"HOME": home, "XDG_CACHE_HOME": os.path.join(home, ".cache")}, cwd=self.pkg)
        self.c.initialize()

    def tearDown(self) -> None:
        self.c.shutdown_and_exit()
        shutil.rmtree(self.tmp, ignore_errors=True)

    def test_a_stale_step_is_a_note_and_never_runs(self) -> None:
        uri = "file://" + os.path.join(self.pkg, "src", "main.charmi")
        diags = self.c.open(uri, MAIN)
        msgs = [d["message"] for d in diags]
        self.assertTrue(any("is out of date: its build step `./build.sh` runs on the next" in m for m in msgs), msgs)
        hint = next(d for d in diags if "is out of date" in d["message"])
        self.assertEqual(hint["range"]["start"]["line"], 0)
        self.assertFalse(os.path.exists(os.path.join(self.pkg, "runs.log")))


if __name__ == "__main__":
    unittest.main()
