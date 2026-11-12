"""Cross targets from the outside (phase 12j-c, D-2271, D-2272): the short aliases name the same build as the
full triple, and a cross build links with `zig cc` and runs under `qemu-<arch>` with no setup.

    uv run python -m unittest tests.charmc.test_targets   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import platform
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 600.0
EXIT_CODE = 7
SOURCE = f"pub fn main() i32 {{ {EXIT_CODE} }}\n"
# short alias -> the triple it stands for (targets.ALIASES)
ALIASES = {
    "aarch64-linux": "aarch64-unknown-linux-llvm",
    "x86_64-linux": "x86_64-unknown-linux-llvm",
}


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


def _x86_linux() -> bool:
    return sys.platform.startswith("linux") and platform.machine() in ("x86_64", "AMD64")


def _run(args: list[str]) -> subprocess.CompletedProcess:
    return subprocess.run(
        _compiler.command() + args, capture_output=True, text=True, timeout=TIMEOUT, check=False
    )


def _elf_machine(path: str) -> int:
    with open(path, "rb") as f:
        head = f.read(20)
    assert head[:4] == b"\x7fELF", head[:4]
    return int.from_bytes(head[18:20], "little")


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(_x86_linux() and shutil.which("zig"), "needs an x86-64 Linux host with zig")
class AliasTests(unittest.TestCase):
    def setUp(self):
        self.tmp = tempfile.mkdtemp(prefix="charmc-targets-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.src = os.path.join(self.tmp, "main.charmi")
        with open(self.src, "w", encoding="utf-8") as f:
            f.write(SOURCE)

    def build(self, target: str, name: str) -> str:
        exe = os.path.join(self.tmp, name)
        r = _run(["build", self.src, "--target", target, "-o", exe])
        self.assertEqual(r.returncode, 0, r.stderr)
        return exe

    def test_alias_builds_the_same_program_as_the_triple(self):
        for alias, triple in ALIASES.items():
            short = self.build(alias, "short-" + alias)
            full = self.build(triple, "full-" + alias)
            with open(short, "rb") as a, open(full, "rb") as b:
                self.assertEqual(a.read(), b.read(), alias)

    def test_aarch64_alias_makes_an_aarch64_executable_with_no_cc(self):
        exe = self.build("aarch64-linux", "hello")
        self.assertEqual(_elf_machine(exe), 0xB7)  # EM_AARCH64

    @unittest.skipUnless(shutil.which("qemu-aarch64"), "needs qemu-aarch64")
    def test_run_goes_through_qemu(self):
        r = _run(["run", self.src, "--target", "aarch64-linux"])
        self.assertEqual(r.returncode, EXIT_CODE, r.stderr)

    def test_run_without_qemu_is_d002_with_help(self):
        bindir = os.path.join(self.tmp, "bin")
        os.mkdir(bindir)
        for d in ("/usr/bin", "/bin"):
            for name in os.listdir(d) if os.path.isdir(d) else []:
                link = os.path.join(bindir, name)
                if not name.startswith("qemu-") and not os.path.lexists(link):
                    os.symlink(os.path.join(d, name), link)
        env = dict(os.environ, PATH=bindir)
        r = subprocess.run(
            _compiler.command() + ["run", self.src, "--target", "aarch64-linux"],
            capture_output=True, text=True, timeout=TIMEOUT, check=False, env=env,
        )
        self.assertEqual(r.returncode, 2, r.stderr)
        self.assertIn("cannot run `aarch64-unknown-linux-llvm` programs on this host: `qemu-aarch64` is not on PATH", r.stderr)
        self.assertIn("install qemu-user", r.stderr)


if __name__ == "__main__":
    unittest.main()
