"""Embedded vendored libraries (decision embed-vendored): tools/embed_vendored.py packs cache entries, and charmc extracts the ones
a link needs into an empty cache on first use, atomically, then uses the cache.  charmc reads the pack from
`$CHARMI_VENDORED_PACK`, the directory a release build embeds, so a dev charmc tests the same code.

    uv run python -m unittest tests.charmc.test_embed_vendored   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib

HERE = os.path.dirname(os.path.abspath(__file__))
ROOT = os.path.dirname(os.path.dirname(HERE))
sys.path.insert(0, ROOT)
sys.path.insert(0, os.path.join(ROOT, "tools"))
import embed_vendored  # noqa: E402
from tests import compiler as _compiler  # noqa: E402

TIMEOUT = 600.0
FAKE_PACK = os.path.join(ROOT, "charmc", "testdata", "vendored_pack")
FAKE_LIBC = "24.0.0git-c42928e0fdd9-x86_64-0123456789ab"
HELLO = "pub fn main() i32 { 7 }\n"
AARCH64_MACHINE = 183


def _available() -> bool:
    try:
        _compiler.command()
        return True
    except RuntimeError:
        return False


def _build(src: str, out: str, cache: str, pack: str, target: str) -> subprocess.CompletedProcess:
    env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=cache, CHARMI_VENDORED_PACK=pack)
    for v in ("CHARMI_LLVM_LIBC",):
        env.pop(v, None)
    return subprocess.run(_compiler.command() + ["build", src, "--target", target, "-o", out], env=env,
                          capture_output=True, text=True, timeout=TIMEOUT, check=False)


class PackTests(unittest.TestCase):
    def test_pack_round_trips_with_complete_last(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            cache = os.path.join(d, "cache")
            embed_vendored.unpack(FAKE_PACK, cache)
            entry = os.path.join(cache, FAKE_LIBC)
            self.assertTrue(os.path.isfile(os.path.join(entry, "COMPLETE")))
            self.assertEqual(embed_vendored.read_bytes(os.path.join(entry, "lib", "libc.a")), b"!<arch>\n")
            files = embed_vendored.entry_files(entry)
            self.assertEqual(files[-1], "COMPLETE")
            out = os.path.join(d, "x86_64-linux")
            os.makedirs(out)
            embed_vendored.write_entry(entry, out)
            with open(os.path.join(out, FAKE_LIBC + ".cvp.000"), "rb") as f:
                names = [n for n, _ in embed_vendored.decode(zlib.decompress(f.read()))]
            self.assertEqual(names, files)

    def test_a_large_entry_is_cut_into_chunks_under_the_file_limit(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            entry = os.path.join(d, "sqlite-3.54.1-x86_64-0123456789ab")
            os.makedirs(os.path.join(entry, "lib"))
            with open(os.path.join(entry, "lib", "libsqlite3.a"), "wb") as f:
                f.write(os.urandom(embed_vendored.CHUNK + 1000))  # incompressible
            open(os.path.join(entry, "COMPLETE"), "w").close()
            out = os.path.join(d, "pack", "x86_64-linux")
            os.makedirs(out)
            embed_vendored.write_entry(entry, out)
            self.assertEqual(sorted(os.listdir(out)), [os.path.basename(entry) + ".cvp.000",
                                                       os.path.basename(entry) + ".cvp.001"])
            cache = os.path.join(d, "cache")
            embed_vendored.unpack(os.path.dirname(out), cache)
            with open(os.path.join(entry, "lib", "libsqlite3.a"), "rb") as a, \
                    open(os.path.join(cache, os.path.basename(entry), "lib", "libsqlite3.a"), "rb") as b:
                self.assertEqual(a.read(), b.read())


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(sys.platform.startswith("linux"), "the fake entries are Linux ones")
class ExtractTests(unittest.TestCase):
    def test_first_use_extracts_then_the_cache_is_used(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            cache = os.path.join(d, "cache")
            # The fake LLVM-libc has no real archives: the link fails, after the entry is extracted.
            _build(src, os.path.join(d, "hello"), cache, FAKE_PACK, "x86_64-linux")
            entry = os.path.join(cache, FAKE_LIBC)
            complete = os.path.join(entry, "COMPLETE")
            self.assertTrue(os.path.isfile(complete), os.listdir(cache) if os.path.isdir(cache) else "no cache")
            self.assertEqual(open(os.path.join(entry, "include", "stdio.h")).read(), "#define X 1\n")
            self.assertFalse([n for n in os.listdir(cache) if ".stage-" in n or ".old-" in n])
            stamp = os.stat(complete).st_mtime_ns
            os.remove(os.path.join(entry, "include", "stdio.h"))  # a cache hit does not write the entry again
            _build(src, os.path.join(d, "hello"), cache, FAKE_PACK, "x86_64-linux")
            self.assertEqual(os.stat(complete).st_mtime_ns, stamp)
            self.assertFalse(os.path.exists(os.path.join(entry, "include", "stdio.h")))


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(sys.platform.startswith("linux"), "copies the binary away from the repository's std")
class EmbeddedStdTests(unittest.TestCase):
    """A charmc with an embedded std (CHARMI_STD_PACK, the pack a release embeds) compiles with no std directory."""

    def test_extracts_once_then_compiles_hello(self) -> None:
        _compiler.pin_tool_caches()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            work = os.path.join(d, "work")
            os.makedirs(work)
            pack = os.path.join(d, "stdpack")
            embed_vendored.pack_std(pack)
            src = os.path.join(work, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            cache = os.path.join(d, "cache", "charmi")
            env = dict(os.environ, XDG_CACHE_HOME=os.path.join(d, "cache"), CHARMI_STD_PACK=pack)
            env.pop("CHARMI_STDLIB", None)
            args = [exe, "build", src, "-o", os.path.join(work, "hello")]
            p = subprocess.run(args, env=env, cwd=work, capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            std = [n for n in os.listdir(cache) if n.startswith("std-") and not n.endswith(".lock")]
            self.assertEqual(len(std), 1, std)
            complete = os.path.join(cache, std[0], "COMPLETE")
            self.assertTrue(os.path.isfile(os.path.join(cache, std[0], "env.charmi")))
            stamp = os.stat(complete).st_mtime_ns
            p = subprocess.run(args, env=env, cwd=work, capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertEqual(os.stat(complete).st_mtime_ns, stamp)  # a second run does not extract again
            self.assertFalse([n for n in os.listdir(cache) if ".stage-" in n])


def _real_pack(out: str) -> bool:
    """A pack of this host's aarch64-linux entries (`make vendored-all`); false when they are not built."""
    try:
        import vendored
        entries = embed_vendored.target_entries("aarch64-linux", vendored.host_target())
    except (SystemExit, ImportError):
        return False
    tdir = os.path.join(out, "aarch64-linux")
    os.makedirs(tdir)
    for e in entries:
        embed_vendored.write_entry(e, tdir)
    return True


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(sys.platform.startswith("linux"), "cross-builds from Linux")
class CrossTests(unittest.TestCase):
    def test_cross_build_with_an_empty_cache_uses_the_embedded_libraries(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            pack = os.environ.get("CHARMI_TEST_VENDORED_PACK", "")  # release.yml: the staged pack
            if not pack:
                pack = os.path.join(d, "pack")
                if not _real_pack(pack):
                    self.skipTest("no aarch64-linux vendored entries (make vendored-all)")
            src = os.path.join(d, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            out = os.path.join(d, "hello")
            p = _build(src, out, os.path.join(d, "empty-cache"), pack, "aarch64-linux")
            self.assertEqual(p.returncode, 0, p.stderr)
            with open(out, "rb") as f:
                head = f.read(20)
            self.assertEqual(head[:4], b"\x7fELF")
            self.assertEqual(int.from_bytes(head[18:20], "little"), AARCH64_MACHINE)
            shutil.rmtree(os.path.join(d, "empty-cache"))


if __name__ == "__main__":
    unittest.main()
