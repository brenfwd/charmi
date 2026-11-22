"""Build artifacts computed at compile time (`std.build.emit`, `charmi build --emit-artifacts`)
from the outside, on a small temporary package with a private ``XDG_CACHE_HOME``:

* ``--emit-artifacts`` writes every artifact below ``target/<profile>/artifacts/`` with a ``.manifest``; without
  the flag nothing is written; ``--emit-artifacts=DIR`` picks the directory;
* an artifact computed from a type (run-time position) and one per round of a ``comptime`` loop;
* a build cache hit writes the artifacts without compiling, whether or not the storing build asked for them;
* an artifact the program no longer emits is removed by the next write (the manifest);
* a cross build (object only, never linked or run) gets its artifacts;
* ``check --emit-artifacts`` is a usage error.

    uv run python -m unittest tests.charmc.test_artifacts   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
from tests import compiler as _compiler  # noqa: E402
from tests.charmc.test_buildcache import CACHE_ENV, cache_outcome, entries  # noqa: E402

_compiler.pin_tool_caches()

TIMEOUT = 300.0

TOML = """[package]
name = "app"
version = "1.2.3"
"""

LOOP = """    comptime {
        for i in 0..2 {
            build.emit(text.fmt("share/app/part-{}.txt", (i,)), text.fmt("part {}\\n", (i,)))
        }
    }
"""

MAIN = """import std.build
import std.meta.text

const Args = struct {
    verbose: bool,
}

fn man(comptime T: type) []u8 { text.fmt(".TH APP 1\\n.SH NAME\\n{}\\n", (T.name,)) }

pub fn main() i32 {
    build.emit("share/man/man1/app.1", man(Args))
LOOP    0
}
"""

ALL = {"share/man/man1/app.1", "share/app/part-0.txt", "share/app/part-1.txt"}


def charmc() -> str:
    return os.path.abspath(os.environ.get("CHARMC", "") or _compiler.charmc_binary())


def write(path: str, text: str) -> None:
    os.makedirs(os.path.dirname(path), exist_ok=True)
    with open(path, "w", encoding="utf-8") as f:
        f.write(text)


def tree(d: str) -> dict[str, bytes]:
    """Every file below ``d``: relative path -> bytes."""
    out: dict[str, bytes] = {}
    for dirpath, _dirs, files in os.walk(d):
        for f in files:
            p = os.path.join(dirpath, f)
            with open(p, "rb") as fh:
                out[os.path.relpath(p, d)] = fh.read()
    return out


class ArtifactCase(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmc-artifacts-")
        self.addCleanup(shutil.rmtree, self.tmp, True)
        self.xdg = os.path.join(self.tmp, "xdg")
        self.pkg = os.path.join(self.tmp, "app")
        write(os.path.join(self.pkg, "charmi.toml"), TOML)
        self.set_main(MAIN.replace("LOOP", LOOP))
        self.arts = os.path.join(self.pkg, "target", "dev", "artifacts")

    def set_main(self, text: str) -> None:
        write(os.path.join(self.pkg, "src", "main.charmi"), text)

    def charmc(self, *args: str) -> subprocess.CompletedProcess:
        env = {k: v for k, v in os.environ.items() if k not in CACHE_ENV}
        env["XDG_CACHE_HOME"] = self.xdg
        try:
            return subprocess.run([charmc(), *args], cwd=self.pkg, env=env, stdin=subprocess.DEVNULL,
                                  capture_output=True, timeout=TIMEOUT)
        except subprocess.TimeoutExpired:
            self.fail(f"charmc {' '.join(args)}: no answer in {TIMEOUT:.0f} s")

    def build(self, *args: str) -> tuple[subprocess.CompletedProcess, str]:
        before = entries(self.xdg)
        p = self.charmc("build", *args)
        self.assertEqual(p.returncode, 0, p.stderr.decode())
        return p, cache_outcome(before, entries(self.xdg))

    def assertArtifacts(self, d: str, want: set[str]) -> dict[str, bytes]:
        got = tree(d)
        self.assertEqual(set(got), want | {".manifest"})
        self.assertEqual(set(got[".manifest"].decode().splitlines()), want)
        return got


class EmitTests(ArtifactCase):
    def test_written_below_the_profile(self) -> None:
        self.build("--emit-artifacts")
        got = self.assertArtifacts(self.arts, ALL)
        self.assertTrue(got["share/man/man1/app.1"].startswith(b".TH APP 1\n.SH NAME\n"), got["share/man/man1/app.1"])
        self.assertIn(b"Args", got["share/man/man1/app.1"])
        self.assertEqual(got["share/app/part-1.txt"], b"part 1\n")

    def test_nothing_without_the_flag(self) -> None:
        self.build()
        self.assertFalse(os.path.exists(self.arts))

    def test_dir_option(self) -> None:
        out = os.path.join(self.tmp, "out")
        os.mkdir(out)
        self.build("src/main.charmi", "-o", os.path.join(out, "prog"), "--emit-artifacts=" + os.path.join(out, "a"))
        self.assertArtifacts(os.path.join(out, "a"), ALL)

    def test_cache_hit_writes_them(self) -> None:
        # The flag is not part of the key: a build without it stores the artifacts, a hit with it writes them.
        _, first = self.build()
        self.assertEqual(first, "miss")
        _, again = self.build("--emit-artifacts")
        self.assertEqual(again, "hit")
        self.assertArtifacts(self.arts, ALL)
        shutil.rmtree(self.arts)
        _, third = self.build("--emit-artifacts")
        self.assertEqual(third, "hit")
        self.assertArtifacts(self.arts, ALL)

    def test_stale_artifact_removed(self) -> None:
        self.build("--emit-artifacts")
        self.set_main(MAIN.replace("LOOP", ""))
        self.build("--emit-artifacts")
        self.assertArtifacts(self.arts, {"share/man/man1/app.1"})

    def test_cross_build_gets_them(self) -> None:
        # An object for another architecture: never linked, never run.
        host_arm = os.uname().machine in ("aarch64", "arm64")
        triple = "x86_64-linux" if host_arm else "aarch64-linux"
        d = os.path.join(self.tmp, "cross")
        self.build("--target", triple, "--emit-obj", os.path.join(self.tmp, "app.o"), "--emit-artifacts=" + d)
        self.assertArtifacts(d, ALL)

    def test_check_refuses_the_flag(self) -> None:
        p = self.charmc("check", "--emit-artifacts")
        self.assertEqual(p.returncode, 2, p.stderr.decode())
        self.assertIn(b"--emit-artifacts", p.stderr)


if __name__ == "__main__":
    unittest.main()
