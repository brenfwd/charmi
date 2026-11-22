"""`charmi package` (the tarball and the hook seam of the app packager) from the outside.

Each test packages a fixture package in a fresh directory with `--prebuilt` (a hand-made static ELF, or a dynamic
system binary for the refusal), so no build runs:

* the same input packaged twice, in two directories with different umasks, is byte-identical;
* the layout: one top directory `NAME-VERSION-TARGET/`, sorted entries, every directory listed, owner root, fixed
  mtime, modes 0755 / 0644; the artifacts directory and the licenses are picked up;
* a dynamic executable is refused (nothing written);
* hooks run in order (post-link, then post-archive) with the placeholders filled and only PATH, HOME and `pass-env`
  in their environment, and the checksums cover the bytes the hooks left.

    uv run python -m unittest tests.charmc.test_package_cmd   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import hashlib
import os
import shutil
import struct
import subprocess
import sys
import tarfile
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 300.0
EPOCH = "1700000000"
TARGET = "x86_64-linux"
TOP = f"greet-1.2.0-{TARGET}"
MANIFEST = '[package]\nname = "greet"\nversion = "1.2.0"\n'


def slurp(path: str, mode: str = "r"):
    with open(path, mode) as f:
        return f.read()


def static_elf() -> bytes:
    """A 64-bit little-endian ELF with one PT_LOAD and no interpreter or dynamic section."""
    header = b"\x7fELF" + bytes([2, 1, 1, 0]) + bytes(8)
    header += struct.pack("<HHIQQQIHHHHHH", 2, 62, 1, 0, 64, 0, 0, 64, 56, 1, 64, 0, 0)
    phdr = struct.pack("<IIQQQQQQ", 1, 5, 0, 0, 0, 0, 0, 4096)
    return header + phdr + b"code"


class PackageTest(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-package-")
        self.addCleanup(shutil.rmtree, self.tmp, ignore_errors=True)
        self.elf = os.path.join(self.tmp, "greet.elf")
        with open(self.elf, "wb") as f:
            f.write(static_elf())

    def project(self, name: str, manifest: str = MANIFEST) -> str:
        """A package directory with artifacts and a license."""
        root = os.path.join(self.tmp, name)
        os.makedirs(os.path.join(root, "target/release/artifacts/share/man/man1"))
        os.makedirs(os.path.join(root, "target/release/artifacts/etc/greet"))
        for rel, text in (("share/man/man1/greet.1", ".TH GREET 1\n"), ("etc/greet/greet.toml", "name = 1\n")):
            with open(os.path.join(root, "target/release/artifacts", rel), "w") as f:
                f.write(text)
        with open(os.path.join(root, "charmi.toml"), "w") as f:
            f.write(manifest)
        with open(os.path.join(root, "LICENSE"), "w") as f:
            f.write("MIT\n")
        return root

    def package(self, root: str, *args: str, umask: int = 0o022, extra_env: dict | None = None,
                prebuilt: str | None = None) -> subprocess.CompletedProcess:
        env = {**os.environ, "HOME": self.tmp, "SOURCE_DATE_EPOCH": EPOCH, **(extra_env or {})}
        old = os.umask(umask)
        try:
            return subprocess.run([*_compiler.command(), "package", "--target", TARGET,
                                   "--prebuilt", prebuilt or self.elf, *args], cwd=root, env=env,
                                  stdin=subprocess.DEVNULL, capture_output=True, text=True, timeout=TIMEOUT)
        finally:
            os.umask(old)

    def archive(self, root: str) -> str:
        return os.path.join(root, "target/package", TOP + ".tar.gz")

    def test_same_input_twice_is_byte_identical(self) -> None:
        a, b = self.project("a"), self.project("b")
        self.assertEqual(self.package(a, umask=0o022).returncode, 0)
        self.assertEqual(self.package(b, umask=0o077).returncode, 0)
        with open(self.archive(a), "rb") as fa, open(self.archive(b), "rb") as fb:
            self.assertEqual(fa.read(), fb.read())
        with open(os.path.join(a, "target/package/SHA256SUMS")) as fa, \
                open(os.path.join(b, "target/package/SHA256SUMS")) as fb:
            self.assertEqual(fa.read(), fb.read())

    def test_cross_target_reads_the_triple_artifacts_dir(self) -> None:
        root = self.project("x")
        shutil.rmtree(os.path.join(root, "target/release/artifacts"))
        art = os.path.join(root, "target/release/x86_64-unknown-linux-gnu/artifacts")
        os.makedirs(os.path.join(art, "share/man/man1"))
        with open(os.path.join(art, "share/man/man1/greet.1"), "w") as f:
            f.write(".TH GREET 1\n")
        with open(os.path.join(art, ".manifest"), "w") as f:
            f.write("share/man/man1/greet.1\n")
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            names = t.getnames()
        self.assertIn(TOP + "/share/man/man1/greet.1", names)
        self.assertFalse([n for n in names if n.endswith(".manifest")], names)

    def test_layout(self) -> None:
        root = self.project("p")
        r = self.package(root)
        self.assertEqual(r.returncode, 0, r.stderr)
        with tarfile.open(self.archive(root)) as t:
            members = t.getmembers()
            names = [m.name for m in members]
            self.assertEqual(names, sorted(names), "entries are sorted bytewise")
            self.assertEqual(names, [
                TOP, TOP + "/bin", TOP + "/bin/greet",
                TOP + "/etc", TOP + "/etc/greet", TOP + "/etc/greet/greet.toml",
                TOP + "/share", TOP + "/share/doc", TOP + "/share/doc/greet", TOP + "/share/doc/greet/LICENSE",
                TOP + "/share/man", TOP + "/share/man/man1", TOP + "/share/man/man1/greet.1",
            ])
            for m in members:
                self.assertEqual((m.uid, m.gid, m.uname, m.gname, m.mtime), (0, 0, "root", "root", int(EPOCH)), m.name)
                want = 0o755 if m.isdir() or m.name.endswith("/bin/greet") else 0o644
                self.assertEqual(m.mode, want, m.name)
            self.assertEqual(t.extractfile(TOP + "/bin/greet").read(), static_elf())
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        digest = hashlib.sha256(slurp(self.archive(root), "rb")).hexdigest()
        self.assertEqual(sums, f"{digest}  {TOP}.tar.gz\n")
        self.assertEqual(slurp(self.archive(root) + ".sha256"), sums)

    def test_dynamic_binary_is_refused(self) -> None:
        root = self.project("d")
        r = self.package(root, prebuilt=shutil.which("ls"))
        self.assertEqual(r.returncode, 1)
        self.assertIn("not fully static", r.stderr)
        self.assertIn("dynamic loader", r.stderr)
        self.assertFalse(os.path.exists(self.archive(root)))

    def test_hooks_run_in_order_and_checksums_follow_them(self) -> None:
        hooks = (
            '[package.dist.hooks]\n'
            'post-link = "echo link {name} {target} >> hooks.log; printf signed >> {binary}"\n'
            'post-archive = "echo archive {name} >> hooks.log; printf notarized >> {archive}; env > hooks.env"\n'
            'pass-env = ["KEPT"]\n'
        )
        root = self.project("h", MANIFEST + hooks)
        r = self.package(root, extra_env={"KEPT": "yes", "SECRET": "no"})
        self.assertEqual(r.returncode, 0, r.stderr)
        self.assertEqual(slurp(os.path.join(root, "hooks.log")),
                         f"link greet {TARGET}\narchive greet\n")
        env_names = {line.split("=")[0] for line in slurp(os.path.join(root, "hooks.env")).splitlines()}
        self.assertIn("KEPT", env_names)
        self.assertNotIn("SECRET", env_names)
        data = slurp(self.archive(root), "rb")
        self.assertTrue(data.endswith(b"notarized"), "the post-archive hook's bytes are in the file")
        sums = slurp(os.path.join(root, "target/package/SHA256SUMS"))
        self.assertEqual(sums, f"{hashlib.sha256(data).hexdigest()}  {TOP}.tar.gz\n")

    def test_target_hook_wins_over_the_shared_one(self) -> None:
        hooks = (
            '[package.dist.hooks]\npost-link = "echo shared >> hooks.log"\n'
            f'[package.dist.hooks."{TARGET}"]\npost-link = "echo own >> hooks.log"\n'
        )
        root = self.project("t", MANIFEST + hooks)
        self.assertEqual(self.package(root).returncode, 0)
        self.assertEqual(slurp(os.path.join(root, "hooks.log")), "own\n")

    def test_a_failing_hook_fails_the_package(self) -> None:
        root = self.project("f", MANIFEST + '[package.dist.hooks]\npost-link = "exit 3"\n')
        r = self.package(root)
        self.assertEqual(r.returncode, 1)
        self.assertIn("post-link hook failed", r.stderr)
        self.assertFalse(os.path.exists(self.archive(root)))


if __name__ == "__main__":
    unittest.main()
