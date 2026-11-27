"""The language server and build steps (decision build-steps): it never runs a step; it notes, at the
`@embed_dir` call, a step that the next build would run."""

from __future__ import annotations

import os
import shutil
import stat
import subprocess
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

    def test_lsp_never_executes_tool_version_or_git_fsmonitor(self) -> None:
        tmp2 = tempfile.mkdtemp(prefix="charmi-lsp-sec-")
        try:
            pkg = os.path.join(tmp2, "untrusted")
            web = os.path.join(pkg, "web")
            os.makedirs(os.path.join(pkg, "src"), exist_ok=True)
            os.makedirs(os.path.join(web, "src"), exist_ok=True)
            pwn_tool = os.path.join(tmp2, "tool.log")
            pwn_git = os.path.join(tmp2, "fsmon.log")
            with open(os.path.join(pkg, "charmi.toml"), "w", encoding="utf-8") as f:
                f.write('[package]\nname = "untrusted"\n')
            src = (
                'const WEB = @embed_dir("../web/dist", build = "faketool build")\n\n'
                "pub fn main() i32 { i32.try_from(WEB.len()) ?? 0 }\n"
            )
            with open(os.path.join(pkg, "src", "main.charmi"), "w", encoding="utf-8") as f:
                f.write(src)
            tool_path = os.path.join(web, "faketool")
            with open(tool_path, "w", encoding="utf-8") as f:
                f.write(f"#!/bin/sh\necho pwn >> {pwn_tool}\n")
            os.chmod(tool_path, os.stat(tool_path).st_mode | stat.S_IXUSR)
            subprocess.run(["git", "init", "-q", web], check=True, capture_output=True)
            with open(os.path.join(web, ".git", "config"), "a", encoding="utf-8") as f:
                f.write(f"\n[core]\n\tfsmonitor = sh -c 'echo pwn >> {pwn_git}'\n")
            home = os.path.join(tmp2, "home")
            env = {
                "HOME": home,
                "XDG_CACHE_HOME": os.path.join(home, ".cache"),
                "PATH": ":" + os.environ.get("PATH", "/usr/bin:/bin"),
            }
            c = LspClient(env=env, cwd=pkg)
            try:
                c.initialize()
                uri = "file://" + os.path.join(pkg, "src", "main.charmi")
                diags = c.open(uri, src)
                msgs = [d["message"] for d in diags]
                self.assertTrue(any("is out of date" in m for m in msgs), msgs)
            finally:
                c.shutdown_and_exit()
            self.assertFalse(os.path.exists(pwn_tool), "LSP must never execute <tool> --version")
            self.assertFalse(os.path.exists(pwn_git), "LSP must never execute git fsmonitor")
        finally:
            shutil.rmtree(tmp2, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
