"""Embedded vendored libraries (decision embed-vendored): tools/embed_vendored.py packs cache entries, and charmc extracts the ones
a link needs into an empty cache on first use, atomically, then uses the cache.  charmc reads the pack from
`$CHARMI_VENDORED_PACK`, the directory a release build embeds, so a dev charmc tests the same code.

    uv run python -m unittest tests.charmc.test_embed_vendored   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import contextlib
import os
import shutil
import subprocess
import sys
import tempfile
import unittest
import zlib
from collections.abc import Iterator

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
HELLO_STD = (
    'import std.env.Env\n\n'
    'pub fn main(env: Env) !void {\n'
    '    defer env.finish()\n'
    '    env.stdout().println("Hello, {}!", "Charmi")\n'
    '}\n'
)
OVERRIDE_MOD = 'pub fn tag() []u8 {\n    "from-stdlib-override"\n}\n'
OVERRIDE_SRC = (
    'import std.env.Env\n'
    'import std.override_probe\n\n'
    'pub fn main(env: Env) !void {\n'
    '    defer env.finish()\n'
    '    env.stdout().println("{}", override_probe.tag())\n'
    '}\n'
)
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
            with open(os.path.join(entry, "include", "stdio.h"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "#define X 1\n")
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

    def test_a_repacked_std_of_the_same_version_is_extracted_afresh(self) -> None:
        # The extracted std is keyed by the pack's content, not the charmc version: a newer release of one
        # version must not compile against the std the previous one extracted.
        _compiler.pin_tool_caches()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            src = os.path.join(d, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            changed_std = os.path.join(d, "changed-std")  # not `std`: charmc would find it above the cwd
            shutil.copytree(embed_vendored.STD_SRC, changed_std)
            with open(os.path.join(changed_std, "zz_marker.charmi"), "w", encoding="utf-8") as f:
                f.write("pub const MARK: u8 = 1\n")
            cache = os.path.join(d, "cache", "charmi")
            for name, std_src in (("old", embed_vendored.STD_SRC), ("new", changed_std)):
                pack = os.path.join(d, "pack-" + name)
                embed_vendored.pack_std(pack, std_src)
                env = dict(os.environ, XDG_CACHE_HOME=os.path.join(d, "cache"), CHARMI_STD_PACK=pack)
                env.pop("CHARMI_STDLIB", None)
                args = [exe, "build", src, "-o", os.path.join(d, "hello-" + name)]
                p = subprocess.run(args, env=env, cwd=d, capture_output=True, text=True, timeout=TIMEOUT, check=False)
                self.assertEqual(p.returncode, 0, p.stderr)
            std = sorted(n for n in os.listdir(cache) if n.startswith("std-") and not n.endswith(".lock"))
            names = [embed_vendored.std_cache_name(os.path.join(d, "pack-" + n)) for n in ("old", "new")]
            self.assertEqual(std, sorted(names))
            self.assertFalse(os.path.isfile(os.path.join(cache, names[0], "zz_marker.charmi")))
            self.assertTrue(os.path.isfile(os.path.join(cache, names[1], "zz_marker.charmi")))


@contextlib.contextmanager
def _staged_std() -> Iterator[None]:
    """Pack `std/` into `charmc/embedded-std` for a real `@embed_dir` build, restoring its prior contents on exit."""
    stage_dir = embed_vendored.STD_STAGE_DIR
    with tempfile.TemporaryDirectory() as backup_root:
        backup = os.path.join(backup_root, "embedded-std")
        shutil.copytree(stage_dir, backup)
        try:
            for name in os.listdir(stage_dir):
                if name != embed_vendored.KEEP:
                    path = os.path.join(stage_dir, name)
                    if os.path.isdir(path) and not os.path.islink(path):
                        shutil.rmtree(path)
                    else:
                        os.remove(path)
            embed_vendored.pack_std(stage_dir)
            yield
        finally:
            shutil.rmtree(stage_dir, ignore_errors=True)
            shutil.copytree(backup, stage_dir)


def _assert_no_std_above(tc: unittest.TestCase, path: str) -> None:
    cur = os.path.realpath(path)
    while True:
        tc.assertFalse(os.path.isfile(os.path.join(cur, "std", "env.charmi")), f"unexpected std under {cur}")
        parent = os.path.dirname(cur)
        if parent == cur:
            break
        cur = parent




def _isolated_env(home: str, xdg_cache: str | None) -> dict[str, str]:
    env = dict(os.environ, HOME=home)
    if xdg_cache is not None:
        env["XDG_CACHE_HOME"] = xdg_cache
    else:
        env.pop("XDG_CACHE_HOME", None)
    for k in ("CHARMI_STDLIB", "CHARMI_STD_PACK"):
        env.pop(k, None)
    return env


def _assert_std_extracted(tc: unittest.TestCase, charmi_cache: str, std_name: str) -> str:
    entries = os.listdir(charmi_cache)
    std_dirs = [n for n in entries if n.startswith("std-") and not n.endswith(".lock")]
    tc.assertEqual(std_dirs, [std_name], entries)
    tc.assertFalse([n for n in entries if ".stage-" in n or ".old-" in n], entries)
    extracted = os.path.join(charmi_cache, std_dirs[0])
    complete = os.path.join(extracted, "COMPLETE")
    tc.assertTrue(os.path.isfile(complete), os.listdir(extracted))
    tc.assertTrue(os.path.isfile(os.path.join(extracted, "env.charmi")))
    return complete


@unittest.skipUnless(_available(), "no charmc binary")
class StagedStdTests(unittest.TestCase):
    """The real embedding (one -O0 charmc build): `pack_std` fills charmc/embedded-std, `@embed_dir` compiles it into a
    dev charmc, and that charmc—isolated with no std directory—extracts std into `$XDG_CACHE_HOME` or `~/.cache` and
    honors `--stdlib`."""

    _tmp: tempfile.TemporaryDirectory[str]
    _exe: str
    _std_name: str

    @classmethod
    def setUpClass(cls) -> None:
        _compiler.pin_tool_caches()
        llvm_config = os.path.join(ROOT, "tools", "llvm_config.py")
        link = subprocess.run([sys.executable, "-I", llvm_config, "--link", "static"], capture_output=True, text=True,
                              check=True).stdout.split()
        slot = os.path.join(ROOT, "tools", "coord", "charmc-slot")
        prefix = [slot] if os.access(slot, os.X_OK) else []
        cls._tmp = tempfile.TemporaryDirectory()
        try:
            cls._exe = os.path.join(cls._tmp.name, "bin", "charmc")
            os.makedirs(os.path.dirname(cls._exe))
            with _staged_std():
                build = [*prefix, *_compiler.command(), "build", "src/main.charmi", "-O0", "--stdlib",
                         os.path.join(ROOT, "std"), "-o", cls._exe, *link]
                p = subprocess.run(build, cwd=os.path.join(ROOT, "charmc"), capture_output=True, text=True,
                                   timeout=1800, check=False)
                cls._std_name = embed_vendored.std_cache_name(embed_vendored.STD_STAGE_DIR)
            if p.returncode != 0:
                raise AssertionError(f"failed to build embedded-std charmc:\n{p.stderr[-2000:]}")
        except BaseException:
            cls._tmp.cleanup()
            raise

    @classmethod
    def tearDownClass(cls) -> None:
        cls._tmp.cleanup()

    def test_extracts_into_xdg_cache_once_and_runs_hello(self) -> None:
        _assert_no_std_above(self, self._exe)
        with tempfile.TemporaryDirectory() as d:
            work = os.path.join(d, "work")
            os.makedirs(work)
            _assert_no_std_above(self, work)
            src = os.path.join(work, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO_STD)
            cache = os.path.join(d, "cache")
            env = _isolated_env(os.path.join(d, "home"), cache)
            out1 = os.path.join(work, "hello")
            p = subprocess.run([self._exe, "build", src, "-o", out1], env=env, cwd=work, capture_output=True,
                               text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            run1 = subprocess.run([out1], capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(run1.returncode, 0, run1.stderr)
            self.assertEqual(run1.stdout, "Hello, Charmi!\n")
            complete = _assert_std_extracted(self, os.path.join(cache, "charmi"), self._std_name)
            stamp = os.stat(complete).st_mtime_ns
            out2 = os.path.join(work, "hello2")
            p2 = subprocess.run([self._exe, "build", src, "-o", out2], env=env, cwd=work, capture_output=True,
                                text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p2.returncode, 0, p2.stderr)
            self.assertEqual(os.stat(complete).st_mtime_ns, stamp)  # second compile reuses the extracted cache
            run2 = subprocess.run([out2], capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(run2.returncode, 0, run2.stderr)
            self.assertEqual(run2.stdout, "Hello, Charmi!\n")

    def test_extracts_into_home_cache_when_xdg_unset(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            work = os.path.join(d, "work")
            os.makedirs(work)
            _assert_no_std_above(self, work)
            src = os.path.join(work, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO_STD)
            home = os.path.join(d, "home")
            env = _isolated_env(home, None)
            out = os.path.join(work, "hello")
            p = subprocess.run([self._exe, "build", src, "-o", out], env=env, cwd=work, capture_output=True,
                               text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            run = subprocess.run([out], capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout, "Hello, Charmi!\n")
            _assert_std_extracted(self, os.path.join(home, ".cache", "charmi"), self._std_name)

    def test_stdlib_flag_overrides_embedded_std(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            work = os.path.join(d, "work")
            os.makedirs(work)
            _assert_no_std_above(self, work)
            alt_std = os.path.join(d, "alt_std")
            shutil.copytree(os.path.join(ROOT, "std"), alt_std, ignore=shutil.ignore_patterns("__pycache__", ".*"))
            with open(os.path.join(alt_std, "override_probe.charmi"), "w", encoding="utf-8") as f:
                f.write(OVERRIDE_MOD)
            src = os.path.join(work, "probe.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(OVERRIDE_SRC)
            cache = os.path.join(d, "cache")
            env = _isolated_env(os.path.join(d, "home"), cache)
            out = os.path.join(work, "probe")
            p = subprocess.run([self._exe, "build", src, "--stdlib", alt_std, "-o", out], env=env, cwd=work,
                               capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p.returncode, 0, p.stderr)
            run = subprocess.run([out], capture_output=True, text=True, timeout=60, check=False)
            self.assertEqual(run.returncode, 0, run.stderr)
            self.assertEqual(run.stdout, "from-stdlib-override\n")
            extracted = os.path.join(cache, "charmi", self._std_name)
            self.assertFalse(os.path.exists(extracted), "--stdlib should not trigger embedded std extraction")
            # Without --stdlib, embedded std is extracted and lacks override_probe.
            p_embedded = subprocess.run([self._exe, "build", src, "-o", os.path.join(work, "probe_fail")],
                                        env=env, cwd=work, capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertNotEqual(p_embedded.returncode, 0)
            _assert_std_extracted(self, os.path.join(cache, "charmi"), self._std_name)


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
