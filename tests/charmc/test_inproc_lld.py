"""charmc links in process (charmc/src/backend/lld.charmi, charmc/native/lld_shim.cpp): a static build needs no `ld.lld`,
`zig cc` or C compiler on PATH, for the host and a cross target, and `--release` links with full LTO.  Every output
and charmc itself are fully static (tools/check_static.py).

    uv run python -m unittest tests.charmc.test_inproc_lld   (CHARMC=path overrides the binary)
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
sys.path.insert(0, os.path.join(ROOT, "tools"))
from tests import compiler as _compiler  # noqa: E402
import check_static  # noqa: E402

TIMEOUT = 600.0
RUN_TIMEOUT = 60.0
SHA256_ABC = "ba7816bf8f01cfea414140de5dae2223b00361a396177a9cb410ff61f20015ad"
CROSS = {"x86_64": ("aarch64-linux", "qemu-aarch64"), "aarch64": ("x86_64-linux", "qemu-x86_64")}


def host_arch() -> str:
    return {"amd64": "x86_64", "arm64": "aarch64"}.get(platform.machine().lower(), platform.machine().lower())


def bare_env(empty_dir: str) -> dict[str, str]:
    """The environment with only `clang` on PATH (charmc reads the C headers' facts with it until the clang driver
    is embedded): no `ld`, `ld.lld` or `zig`, so a link that is not in process fails."""
    env = {k: v for k, v in os.environ.items() if k not in ("CC", "CHARMI_LINKER")}
    env["PATH"] = empty_dir
    return env


class InProcessLldTests(unittest.TestCase):
    def setUp(self) -> None:
        if not sys.platform.startswith("linux"):
            self.skipTest("the in-process ELF link is tested on Linux")
        try:
            self.charmc = _compiler.command()
        except RuntimeError as e:
            self.skipTest(str(e))
        self.tmp = tempfile.mkdtemp(prefix="inproc-lld-")
        self.empty = os.path.join(self.tmp, "empty-path")
        os.mkdir(self.empty)
        clang = shutil.which("clang")
        if clang is None:
            self.skipTest("no clang for the C headers' facts")
        os.symlink(os.path.realpath(clang), os.path.join(self.empty, "clang"))
        self.addCleanup(shutil.rmtree, self.tmp, True)

    def build(self, program: str, flags: list[str]) -> str:
        out = os.path.join(self.tmp, program + "-" + "-".join(f.strip("-") for f in flags))
        src = os.path.join(HERE, "size", program + ".charmi")
        r = subprocess.run(self.charmc + ["build", src, "--static", "-o", out] + flags, capture_output=True,
                           text=True, timeout=TIMEOUT, check=False, env=bare_env(self.empty))
        self.assertEqual(r.returncode, 0, f"charmc build {program} {flags} with no linker on PATH:\n{r.stderr[-3000:]}")
        self.assertEqual(check_static.problems(out), [], out)
        return out

    def check_runs(self, exe: str, runner: list[str]) -> None:
        hello = subprocess.run(runner + [exe], capture_output=True, text=True, timeout=RUN_TIMEOUT, check=False)
        self.assertEqual(hello.returncode, 0, hello.stderr)
        self.assertIn("Hello", hello.stdout)

    def check_sha256(self, exe: str, runner: list[str]) -> None:
        r = subprocess.run(runner + [exe], input="abc\n", capture_output=True, text=True, timeout=RUN_TIMEOUT,
                           check=False)
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertIn(SHA256_ABC, r.stdout)

    def test_host_links_without_an_external_linker(self) -> None:
        for flags in ([], ["--release"]):
            with self.subTest(flags=flags):
                self.check_runs(self.build("hello", flags), [])
                self.check_sha256(self.build("sha256", flags), [])

    def test_release_lto_is_smaller(self) -> None:
        dev = os.path.getsize(self.build("sha256", []))
        release = os.path.getsize(self.build("sha256", ["--release"]))
        self.assertLess(release, dev)

    def test_cross_target_links_in_process(self) -> None:
        cross = CROSS.get(host_arch())
        if cross is None:
            self.skipTest("no cross target for " + host_arch())
        target, qemu = cross
        runner = shutil.which(qemu)
        for program in ("hello", "sha256"):
            try:
                exe = self.build(program, ["--target", target])
            except AssertionError as e:
                if "F0202" in str(e) or "no LLVM-libc" in str(e):
                    self.skipTest(f"no {target} LLVM-libc entry: {e}")
                raise
            if runner is None:
                continue
            if program == "hello":
                self.check_runs(exe, [runner])
            else:
                self.check_sha256(exe, [runner])

    def test_charmc_is_static(self) -> None:
        exe = shutil.which(self.charmc[0]) or self.charmc[0]
        self.assertEqual(check_static.problems(exe), [])


if __name__ == "__main__":
    unittest.main()
