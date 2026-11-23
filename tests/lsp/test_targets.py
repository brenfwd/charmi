"""The language server and phase 6h's targets (decisions D-383..D-389), end
to end over JSON-RPC: without `initializationOptions.target` the server
checks for the host (hover on `target.os` shows `Linux` on this Linux
host); with `target: "aarch64-apple-darwin"` the same document hovers as
`Macos` / `Aarch64` / `macos_min = 11`, and a leak on the macOS-only path is
L0001 there and nowhere else; completion after `target.` lists what 6h added
to std.target (`is_linux`, `is_macos`, `is_windows`, `macos_min`); a bad
triple is ignored (the host's); opening std/sys/macos.charmi and
std/sys/linux.charmi publishes nothing."""

from __future__ import annotations

import os
import sys
import unittest

from tests.lsp.lsp_client import LspClient, find, uri_for
from tests.lsp.test_simd import hover_text

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

PROGRAM = """\
import std.fs.File
import std.fs.Fs
import std.io.IoError
import std.target

fn per_os(fs: &Fs) IoError!void {
    let f = File.open(fs, "/etc/hostname")?
    comptime if target.is_macos() {
        let _ = 1
    } else {
        f.close()?
    }
    Ok({})
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    let os = target.os
    let a = target.arch
    let m = target.macos_min
    per_os(env.fs())?
    env.finish()
    Ok({})
}
"""


def codes(diags: list) -> list[str]:
    return sorted(str(d.get("code")) for d in diags)


@unittest.skipUnless(sys.platform.startswith("linux"), "the host-default hovers are written for a Linux host")
class TargetFeatureTest(unittest.TestCase):
    def hover(self, c: LspClient, uri: str, needle: str, delta: int) -> str:
        line, ch = find(PROGRAM, needle, 0, delta)
        return hover_text(c.request("textDocument/hover", c.pos(uri, line, ch)))

    def test_host_default(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("targets_host.charmi")
            self.assertEqual(c.open(uri, PROGRAM), [])
            self.assertIn("pub const os: TargetOs = Linux", self.hover(c, uri, "target.os", 8))
            self.assertIn("pub const macos_min: u32 = 0", self.hover(c, uri, "target.macos_min", 8))
        finally:
            c.shutdown_and_exit()

    def test_configured_macos(self):
        c = LspClient()
        try:
            c.initialize({"target": "aarch64-apple-darwin"})
            uri = uri_for("targets_mac.charmi")
            diags = c.open(uri, PROGRAM)
            self.assertEqual(codes(diags), ["L0001"])  # the macOS path leaks `f`
            self.assertIn("pub const os: TargetOs = Macos", self.hover(c, uri, "target.os", 8))
            self.assertIn("pub const arch: TargetArch = Aarch64", self.hover(c, uri, "target.arch", 8))
            self.assertIn("pub const macos_min: u32 = 11", self.hover(c, uri, "target.macos_min", 8))
        finally:
            c.shutdown_and_exit()

    def test_bad_triple_is_the_host(self):
        c = LspClient()
        try:
            c.initialize({"target": "not a triple at all"})
            uri = uri_for("targets_bad.charmi")
            self.assertEqual(c.open(uri, PROGRAM), [])
            self.assertIn("pub const os: TargetOs = Linux", self.hover(c, uri, "target.os", 8))
        finally:
            c.shutdown_and_exit()

    def test_completion_after_target(self):
        c = LspClient()
        try:
            c.initialize()
            uri = uri_for("targets_complete.charmi")
            text = "import std.target\n\npub fn main() i32 {\n    let x = target.\n    0\n}\n"
            c.open(uri, text)
            line, ch = find(text, "target.\n", 0, len("target."))
            items = c.request("textDocument/completion", c.pos(uri, line, ch))["items"]
            labels = [i["label"] for i in items]
            for name in ("os", "arch", "is_linux", "is_macos", "is_windows", "macos_min", "has_feature"):
                self.assertIn(name, labels)
        finally:
            c.shutdown_and_exit()

    def test_per_os_modules_open_clean(self):
        c = LspClient()
        try:
            c.initialize()
            for name in ("linux.charmi", "macos.charmi"):
                path = os.path.join(ROOT, "std", "sys", name)
                with open(path, encoding="utf-8") as f:
                    text = f.read()
                self.assertEqual(c.open("file://" + path, text), [], name)
        finally:
            c.shutdown_and_exit()


if __name__ == "__main__":
    unittest.main()
