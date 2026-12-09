"""Embedded std and vendored libraries (decision embed-vendored):
- `std` is packed into `std.cvp.000` (indexed per-file `CVP2`) and served straight from memory through the
  virtual `std:` root — zero files extracted for builds, checks, or tests; LSP go-to-definition lazily extracts
  into `$XDG_CACHE_HOME/charmi/std-<digest>` only on navigation to a stdlib symbol.
- On Linux with in-process `lld`, embedded vendored C archives (LLVM-libc, aws-lc, SQLite, ...) and link inputs
  are fed from memory via `memfd_create` (`/proc/self/fd/N`) with zero disk writes outside `-o`.  External
  `CHARMI_LINKER=cc` (and macOS) fall back to cache extraction.

    uv run python -m unittest tests.charmc.test_embed_vendored   (CHARMC=path overrides the binary)
"""

from __future__ import annotations

import contextlib
import json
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
# Exercises std.io, std.json, std.time (including @embed_file("tzdata.bin") inside std.time.tzdata),
# std.collections, and std.crypto.hash.
STD_HEAVY = (
    'import std.collections.List\n'
    'import std.crypto.hash\n'
    'import std.env.Env\n'
    'import std.json\n'
    'import std.time.tz\n\n'
    'pub fn main(env: Env) !void {\n'
    '    defer env.finish()\n'
    '    let zone = tz.TimeZone.load("America/Los_Angeles")?\n'
    '    let zdt = zone.parse_rfc3339("2026-06-15T12:00:00-07:00")?\n'
    '    let doc = json.parse(env.allocator(), "{\\"k\\":42}")?\n'
    '    defer doc.deinit()\n'
    '    let v = match doc.root().get("k") {\n'
    '        Some(r) => r.as_i64() ?? 0,\n'
    '        None => 0,\n'
    '    }\n'
    '    let d = hash.sha256("charmi")\n'
    '    defer var xs = List(i64).init(env.allocator())\n'
    '    xs.push(v)?\n'
    '    let x0 = *(xs.get(0) ?? &0)\n'
    '    env.stdout().println("tz={} json={} sha0={}", zdt.offset_secs(), x0, d.as_bytes()[0])\n'
    '}\n'
)
AWSLC_SRC = (
    'import std.crypto.hash\n'
    'import std.env.Env\n\n'
    'pub fn main(env: Env) !void {\n'
    '    defer env.finish()\n'
    '    let d = hash.sha256("charmi")\n'
    '    env.stdout().println("awslc=true b0={}", d.as_bytes()[0])\n'
    '}\n'
)
DIAG_STD_SRC = (
    'import std.collections.List\n\n'
    'pub fn main() void {\n'
    '    let _ = List(i32).init(123)\n'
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


def _build(
    src: str,
    out: str,
    cache: str,
    pack: str,
    target: str,
    extra_env: dict[str, str] | None = None,
) -> subprocess.CompletedProcess:
    env = dict(os.environ, CHARMI_LLVM_LIBC_CACHE=cache, CHARMI_VENDORED_PACK=pack)
    for v in ("CHARMI_LLVM_LIBC",):
        env.pop(v, None)
    if extra_env:
        env.update(extra_env)
    return subprocess.run(_compiler.command() + ["build", src, "--target", target, "-o", out], env=env,
                          capture_output=True, text=True, timeout=TIMEOUT, check=False)


@contextlib.contextmanager
def _ro_dirs(*paths: str) -> Iterator[None]:
    """Creates directories and makes them read-only (0o555) for the block, restoring 0o755 on exit."""
    for p in paths:
        os.makedirs(p, exist_ok=True)
        os.chmod(p, 0o555)
    try:
        yield
    finally:
        for p in paths:
            if os.path.exists(p):
                os.chmod(p, 0o755)


def _lsp_send(proc: subprocess.Popen[bytes], obj: dict) -> None:
    body = json.dumps(obj).encode("utf-8")
    header = f"Content-Length: {len(body)}\r\n\r\n".encode("ascii")
    assert proc.stdin is not None
    proc.stdin.write(header + body)
    proc.stdin.flush()


def _lsp_recv_id(proc: subprocess.Popen[bytes], want_id: int) -> dict:
    assert proc.stdout is not None
    while True:
        headers: dict[str, str] = {}
        while True:
            line = proc.stdout.readline()
            if not line:
                raise AssertionError(f"LSP exited before answering id={want_id}")
            if line in (b"\r\n", b"\n"):
                break
            k, _, v = line.decode("ascii", errors="replace").partition(":")
            headers[k.strip().lower()] = v.strip()
        length = int(headers.get("content-length", "0"))
        msg = json.loads(proc.stdout.read(length).decode("utf-8"))
        if msg.get("id") == want_id:
            return msg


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

    def test_pack_std_cvp2_round_trips(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            embed_vendored.pack_std(d)
            data = embed_vendored.read_bytes(os.path.join(d, "std.cvp.000"))
            self.assertTrue(data.startswith(embed_vendored.MAGIC_INDEXED))
            files = dict(embed_vendored.decode_indexed(data))
            self.assertIn("io.charmi", files)
            self.assertIn("time/tzdata.bin", files)
            self.assertIn(".pkg/web/charmi.toml", files)
            self.assertNotIn("COMPLETE", files)

    def test_embedded_step_selection_includes_deps_runtimes(self) -> None:
        import vendored
        steps = vendored.steps_for("x86_64-linux", "x86_64-linux")
        kept = [s.label for s in steps if embed_vendored._is_embedded_step(s)]
        self.assertIn("llvm-libc x86_64", kept)
        self.assertIn("libc++ x86_64", kept)
        self.assertIn("aws-lc x86_64", kept)
        self.assertNotIn("libc++ (llvm) x86_64", kept)
        self.assertNotIn("llvm+clang+lld x86_64", kept)
        self.assertNotIn("wasm seed", kept)


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(sys.platform.startswith("linux"), "the fake entries are Linux ones")
class ExtractTests(unittest.TestCase):
    def test_external_cc_extracts_once_then_uses_cache(self) -> None:
        """When CHARMI_LINKER=cc asks for an external C driver, embedded entries still extract to cache."""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            cache = os.path.join(d, "cache")
            _build(src, os.path.join(d, "hello"), cache, FAKE_PACK, "x86_64-linux",
                   extra_env={"CHARMI_LINKER": "cc"})
            entry = os.path.join(cache, FAKE_LIBC)
            complete = os.path.join(entry, "COMPLETE")
            self.assertTrue(os.path.isfile(complete), os.listdir(cache) if os.path.isdir(cache) else "no cache")
            with open(os.path.join(entry, "include", "stdio.h"), encoding="utf-8") as f:
                self.assertEqual(f.read(), "#define X 1\n")
            self.assertFalse([n for n in os.listdir(cache) if ".stage-" in n or ".old-" in n])
            stamp = os.stat(complete).st_mtime_ns
            os.remove(os.path.join(entry, "include", "stdio.h"))
            _build(src, os.path.join(d, "hello"), cache, FAKE_PACK, "x86_64-linux",
                   extra_env={"CHARMI_LINKER": "cc"})
            self.assertEqual(os.stat(complete).st_mtime_ns, stamp)
            self.assertFalse(os.path.exists(os.path.join(entry, "include", "stdio.h")))

    def test_in_process_lld_does_not_extract_to_ro_cache(self) -> None:
        """Default in-process lld reads embedded vendored packs in memory without touching a read-only cache."""
        with tempfile.TemporaryDirectory() as d:
            src = os.path.join(d, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            ro_cache = os.path.join(d, "ro-cache")
            ro_tmp = os.path.join(d, "ro-tmp")
            with _ro_dirs(ro_cache, ro_tmp):
                _build(src, os.path.join(d, "hello"), ro_cache, FAKE_PACK, "x86_64-linux",
                       extra_env={"TMPDIR": ro_tmp})
                self.assertEqual(os.listdir(ro_cache), [])
                self.assertEqual(os.listdir(ro_tmp), [])


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(sys.platform.startswith("linux"), "copies the binary away from the repository's std")
class EmbeddedStdTests(unittest.TestCase):
    """A charmc with an embedded std (CHARMI_STD_PACK) serves std from memory with zero disk writes."""

    def test_builds_hello_and_std_heavy_with_ro_dirs_and_zero_writes(self) -> None:
        _compiler.pin_tool_caches()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            work = os.path.join(d, "work")
            os.makedirs(work)
            pack = os.path.join(d, "stdpack")
            embed_vendored.pack_std(pack)
            ro_home = os.path.join(d, "ro-home")
            ro_cache = os.path.join(d, "ro-cache")
            ro_tmp = os.path.join(d, "ro-tmp")
            with _ro_dirs(ro_home, ro_cache, ro_tmp):
                env = dict(
                    os.environ,
                    HOME=ro_home,
                    XDG_CACHE_HOME=ro_cache,
                    TMPDIR=ro_tmp,
                    CHARMI_STD_PACK=pack,
                )
                env.pop("CHARMI_STDLIB", None)
                # 1. Hello world
                src = os.path.join(work, "hello.charmi")
                out = os.path.join(work, "hello")
                with open(src, "w", encoding="utf-8") as f:
                    f.write(HELLO_STD)
                p = subprocess.run([exe, "build", src, "-o", out], env=env, cwd=work,
                                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
                self.assertEqual(p.returncode, 0, p.stderr)
                r = subprocess.run([out], capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertEqual(r.stdout, "Hello, Charmi!\n")
                # 2. Std-heavy test (exercises @embed_file("tzdata.bin"), std.json, std.crypto.hash)
                heavy_src = os.path.join(work, "heavy.charmi")
                heavy_out = os.path.join(work, "heavy")
                with open(heavy_src, "w", encoding="utf-8") as f:
                    f.write(STD_HEAVY)
                p2 = subprocess.run([exe, "build", heavy_src, "-o", heavy_out], env=env, cwd=work,
                                    capture_output=True, text=True, timeout=TIMEOUT, check=False)
                self.assertEqual(p2.returncode, 0, p2.stderr)
                r2 = subprocess.run([heavy_out], capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(r2.returncode, 0, r2.stderr)
                self.assertIn("tz=-25200 json=42 sha0=", r2.stdout)
                # Nothing written anywhere outside the output binaries.
                self.assertEqual(os.listdir(ro_home), [])
                self.assertEqual(os.listdir(ro_cache), [])
                self.assertEqual(os.listdir(ro_tmp), [])
                self.assertEqual(sorted(os.listdir(work)), ["heavy", "heavy.charmi", "hello", "hello.charmi"])

    def test_diagnostics_show_std_path_without_virtual_scheme(self) -> None:
        _compiler.pin_tool_caches()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            broken_std = os.path.join(d, "broken-std")
            shutil.copytree(embed_vendored.STD_SRC, broken_std)
            with open(os.path.join(broken_std, "zz_broken.charmi"), "w", encoding="utf-8") as f:
                f.write('pub fn bad() i32 { "oops" }\n')
            pack = os.path.join(d, "stdpack")
            embed_vendored.pack_std(pack, broken_std)
            src = os.path.join(d, "diag.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.zz_broken\npub fn main() i32 { zz_broken.bad() }\n")
            ro_cache = os.path.join(d, "ro-cache")
            with _ro_dirs(ro_cache):
                env = dict(os.environ, XDG_CACHE_HOME=ro_cache, CHARMI_STD_PACK=pack)
                env.pop("CHARMI_STDLIB", None)
                p = subprocess.run([exe, "check", src], env=env, cwd=d,
                                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
                self.assertNotEqual(p.returncode, 0)
                self.assertIn("std/zz_broken.charmi:1:", p.stderr)
                self.assertNotIn("std:/", p.stderr)
                self.assertEqual(os.listdir(ro_cache), [])

    def test_repacked_std_serves_from_memory_without_extraction(self) -> None:
        _compiler.pin_tool_caches()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            changed_std = os.path.join(d, "changed-std")
            shutil.copytree(embed_vendored.STD_SRC, changed_std)
            with open(os.path.join(changed_std, "zz_marker.charmi"), "w", encoding="utf-8") as f:
                f.write("pub const MARK: i32 = 42\n")
            src = os.path.join(d, "use_marker.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write("import std.zz_marker\npub fn main() i32 { zz_marker.MARK }\n")
            cache_home = os.path.join(d, "cache")
            os.makedirs(cache_home)
            pack_old = os.path.join(d, "pack-old")
            pack_new = os.path.join(d, "pack-new")
            embed_vendored.pack_std(pack_old, embed_vendored.STD_SRC)
            embed_vendored.pack_std(pack_new, changed_std)
            env_old = dict(os.environ, XDG_CACHE_HOME=cache_home, CHARMI_STD_PACK=pack_old)
            env_old.pop("CHARMI_STDLIB", None)
            p_old = subprocess.run([exe, "check", src], env=env_old, cwd=d,
                                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertNotEqual(p_old.returncode, 0)
            env_new = dict(os.environ, XDG_CACHE_HOME=cache_home, CHARMI_STD_PACK=pack_new)
            env_new.pop("CHARMI_STDLIB", None)
            p_new = subprocess.run([exe, "check", src], env=env_new, cwd=d,
                                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertEqual(p_new.returncode, 0, p_new.stderr)
            charmi_cache = os.path.join(cache_home, "charmi")
            if os.path.isdir(charmi_cache):
                std_dirs = [n for n in os.listdir(charmi_cache) if n.startswith("std-")]
                self.assertEqual(std_dirs, [], std_dirs)

    def test_lsp_goto_def_lazily_extracts_std(self) -> None:
        _compiler.pin_tool_caches()
        with tempfile.TemporaryDirectory() as d:
            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            work = os.path.join(d, "work")
            os.makedirs(work)
            pack = os.path.join(d, "stdpack")
            embed_vendored.pack_std(pack)
            std_name = embed_vendored.std_cache_name(pack)
            cache_home = os.path.join(d, "cache")
            os.makedirs(cache_home)
            src = os.path.join(work, "app.charmi")
            text = (
                'import std.io\n'
                'pub fn main(env: Env) !void {\n'
                '    defer env.finish()\n'
                '    io.println(&mut env.stdout(), "hi")\n'
                '}\n'
            )
            with open(src, "w", encoding="utf-8") as f:
                f.write(text)
            env = dict(os.environ, XDG_CACHE_HOME=cache_home, CHARMI_STD_PACK=pack)
            env.pop("CHARMI_STDLIB", None)
            proc = subprocess.Popen(
                [exe, "lsp", "--stdio"],
                stdin=subprocess.PIPE,
                stdout=subprocess.PIPE,
                stderr=subprocess.PIPE,
                cwd=work,
                env=env,
            )
            try:
                uri = f"file://{src}"
                _lsp_send(proc, {"jsonrpc": "2.0", "id": 1, "method": "initialize", "params": {}})
                _lsp_recv_id(proc, 1)
                _lsp_send(proc, {"jsonrpc": "2.0", "method": "initialized", "params": {}})
                _lsp_send(proc, {
                    "jsonrpc": "2.0",
                    "method": "textDocument/didOpen",
                    "params": {"textDocument": {"uri": uri, "languageId": "charmi", "version": 1, "text": text}},
                })
                # Hover must NOT extract std to disk.
                _lsp_send(proc, {
                    "jsonrpc": "2.0",
                    "id": 2,
                    "method": "textDocument/hover",
                    "params": {"textDocument": {"uri": uri}, "position": {"line": 3, "character": 8}},
                })
                _lsp_recv_id(proc, 2)
                charmi_cache = os.path.join(cache_home, "charmi")
                if os.path.isdir(charmi_cache):
                    self.assertEqual([n for n in os.listdir(charmi_cache) if n.startswith("std-")], [])
                # Go-to-definition lazily extracts std so the editor gets a real file:// URI.
                _lsp_send(proc, {
                    "jsonrpc": "2.0",
                    "id": 3,
                    "method": "textDocument/definition",
                    "params": {"textDocument": {"uri": uri}, "position": {"line": 3, "character": 8}},
                })
                resp = _lsp_recv_id(proc, 3)
                locs = resp.get("result") or []
                self.assertTrue(locs, f"empty definition result: {resp}")
                target_uri = locs[0]["uri"]
                self.assertTrue(target_uri.startswith("file://"), target_uri)
                self.assertIn(f"/{std_name}/", target_uri)
                self.assertTrue(os.path.isfile(target_uri.removeprefix("file://")), target_uri)
                _lsp_send(proc, {"jsonrpc": "2.0", "id": 4, "method": "shutdown", "params": None})
                _lsp_recv_id(proc, 4)
                _lsp_send(proc, {"jsonrpc": "2.0", "method": "exit", "params": None})
            finally:
                proc.terminate()
                proc.wait(timeout=30)
                for pipe in (proc.stdin, proc.stdout, proc.stderr):
                    if pipe is not None:
                        pipe.close()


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


def _isolated_env(home: str, xdg_cache: str | None, tmpdir: str | None = None) -> dict[str, str]:
    env = dict(os.environ, HOME=home)
    if xdg_cache is not None:
        env["XDG_CACHE_HOME"] = xdg_cache
    else:
        env.pop("XDG_CACHE_HOME", None)
    if tmpdir is not None:
        env["TMPDIR"] = tmpdir
    for k in ("CHARMI_STDLIB", "CHARMI_STD_PACK"):
        env.pop(k, None)
    return env


@unittest.skipUnless(_available(), "no charmc binary")
class StagedStdTests(unittest.TestCase):
    """The real embedding (one -O0 charmc build): `pack_std` fills charmc/embedded-std, `@embed_dir` compiles it into a
    release-layout charmc, and that charmc—isolated with read-only HOME/XDG_CACHE_HOME/TMPDIR—builds and runs hello
    world and a std-heavy program without writing any file outside the output path."""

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

    def test_builds_hello_and_std_heavy_with_ro_dirs_no_extraction(self) -> None:
        _assert_no_std_above(self, self._exe)
        with tempfile.TemporaryDirectory() as d:
            work = os.path.join(d, "work")
            os.makedirs(work)
            _assert_no_std_above(self, work)
            ro_home = os.path.join(d, "ro-home")
            ro_cache = os.path.join(d, "ro-cache")
            ro_tmp = os.path.join(d, "ro-tmp")
            with _ro_dirs(ro_home, ro_cache, ro_tmp):
                env = _isolated_env(ro_home, ro_cache, ro_tmp)
                src = os.path.join(work, "hello.charmi")
                out = os.path.join(work, "hello")
                with open(src, "w", encoding="utf-8") as f:
                    f.write(HELLO_STD)
                p = subprocess.run([self._exe, "build", src, "-o", out], env=env, cwd=work, capture_output=True,
                                   text=True, timeout=TIMEOUT, check=False)
                self.assertEqual(p.returncode, 0, p.stderr)
                run = subprocess.run([out], capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(run.returncode, 0, run.stderr)
                self.assertEqual(run.stdout, "Hello, Charmi!\n")

                heavy_src = os.path.join(work, "heavy.charmi")
                heavy_out = os.path.join(work, "heavy")
                with open(heavy_src, "w", encoding="utf-8") as f:
                    f.write(STD_HEAVY)
                p2 = subprocess.run([self._exe, "build", heavy_src, "-o", heavy_out], env=env, cwd=work,
                                    capture_output=True, text=True, timeout=TIMEOUT, check=False)
                self.assertEqual(p2.returncode, 0, p2.stderr)
                run2 = subprocess.run([heavy_out], capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(run2.returncode, 0, run2.stderr)
                self.assertIn("tz=-25200 json=42 sha0=", run2.stdout)

                self.assertEqual(os.listdir(ro_home), [])
                self.assertEqual(os.listdir(ro_cache), [])
                self.assertEqual(os.listdir(ro_tmp), [])
                self.assertEqual(sorted(os.listdir(work)), ["heavy", "heavy.charmi", "hello", "hello.charmi"])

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
            self.assertFalse(os.path.exists(extracted))
            # Without --stdlib, embedded std is served from memory (lacks override_probe) with no extraction.
            p_embedded = subprocess.run([self._exe, "build", src, "-o", os.path.join(work, "probe_fail")],
                                        env=env, cwd=work, capture_output=True, text=True, timeout=TIMEOUT, check=False)
            self.assertNotEqual(p_embedded.returncode, 0)
            self.assertFalse(os.path.exists(extracted))


def _real_pack(out: str, target: str = "aarch64-linux") -> bool:
    """A pack of this host's entries for `target` (`make vendored-all`); false when they are not built."""
    try:
        import vendored
        entries = embed_vendored.target_entries(target, vendored.host_target())
    except (SystemExit, ImportError):
        return False
    tdir = os.path.join(out, target)
    os.makedirs(tdir)
    for e in entries:
        embed_vendored.write_entry(e, tdir)
    return True


@unittest.skipUnless(_available(), "no charmc binary")
@unittest.skipUnless(sys.platform.startswith("linux"), "cross-builds from Linux")
class CrossTests(unittest.TestCase):
    def test_cross_build_with_ro_cache_uses_embedded_libraries_in_memory(self) -> None:
        with tempfile.TemporaryDirectory() as d:
            pack = os.environ.get("CHARMI_TEST_VENDORED_PACK", "")  # release.yml: the staged pack
            if not pack:
                pack = os.path.join(d, "pack")
                if not _real_pack(pack, "aarch64-linux"):
                    self.skipTest("no aarch64-linux vendored entries (make vendored-all)")
            src = os.path.join(d, "hello.charmi")
            with open(src, "w", encoding="utf-8") as f:
                f.write(HELLO)
            out = os.path.join(d, "hello")
            ro_cache = os.path.join(d, "ro-cache")
            ro_home = os.path.join(d, "ro-home")
            ro_tmp = os.path.join(d, "ro-tmp")
            with _ro_dirs(ro_cache, ro_home, ro_tmp):
                p = _build(src, out, ro_cache, pack, "aarch64-linux",
                           extra_env={"HOME": ro_home, "XDG_CACHE_HOME": ro_cache, "TMPDIR": ro_tmp})
                self.assertEqual(p.returncode, 0, p.stderr)
                self.assertEqual(os.listdir(ro_cache), [])
                self.assertEqual(os.listdir(ro_home), [])
                self.assertEqual(os.listdir(ro_tmp), [])
            with open(out, "rb") as f:
                head = f.read(20)
            self.assertEqual(head[:4], b"\x7fELF")
            self.assertEqual(int.from_bytes(head[18:20], "little"), AARCH64_MACHINE)

    def test_host_embedded_libc_and_awslc_from_memory(self) -> None:
        """Full standalone test: embedded std + embedded LLVM-libc + embedded aws-lc (libcrypto.a), all from memory
        with read-only HOME, XDG_CACHE_HOME, TMPDIR, and CHARMI_LLVM_LIBC_CACHE — zero files written outside `-o`."""
        with tempfile.TemporaryDirectory() as d:
            # Locate the host's pinned LLVM-libc + aws-lc entries and pack them into a vendored pack.
            cache_root = os.environ.get("CHARMI_LLVM_LIBC_CACHE") or os.path.join(
                os.environ.get("XDG_CACHE_HOME", os.path.expanduser("~/.cache")), "charmc", "llvm-libc"
            )
            if not os.path.isdir(cache_root):
                self.skipTest("no host llvm-libc cache")
            with open(os.path.join(ROOT, "charmc", "llvm_label.txt"), encoding="utf-8") as lf:
                label = lf.read().strip()
            libcs = sorted(
                n for n in os.listdir(cache_root)
                if n.startswith(f"{label}-x86_64-") and os.path.isfile(os.path.join(cache_root, n, "COMPLETE"))
            )
            awslcs = sorted(
                n for n in os.listdir(cache_root)
                if n.startswith("awslc-") and "-x86_64-" in n and os.path.isfile(os.path.join(cache_root, n, "COMPLETE"))
            )
            if not libcs or not awslcs:
                self.skipTest("missing host x86_64 llvm-libc or awslc cache entry")
            # Match awslc built against the chosen libc recipe.
            picked_libc = None
            picked_awslc = None
            for lc in reversed(libcs):
                recipe = lc.rsplit("-", 1)[-1]
                for aw in reversed(awslcs):
                    ver_p = os.path.join(cache_root, aw, "VERSION")
                    if os.path.isfile(ver_p):
                        with open(ver_p, encoding="utf-8") as vf:
                            if recipe in vf.read():
                                picked_libc, picked_awslc = lc, aw
                                break
                if picked_libc:
                    break
            if not picked_libc or not picked_awslc:
                self.skipTest("no host awslc matching pinned x86_64 llvm-libc")

            vpack = os.path.join(d, "vpack")
            tdir = os.path.join(vpack, "x86_64-linux")
            os.makedirs(tdir)
            embed_vendored.write_entry(os.path.join(cache_root, picked_libc), tdir)
            embed_vendored.write_entry(os.path.join(cache_root, picked_awslc), tdir)
            # std.crypto.hash also links libblake2.a.
            recipe = picked_libc.rsplit("-", 1)[-1]
            for name in sorted(os.listdir(cache_root), reverse=True):
                if name.startswith("blake2-") and "-x86_64-" in name and os.path.isfile(os.path.join(cache_root, name, "COMPLETE")):
                    ver_p = os.path.join(cache_root, name, "VERSION")
                    if os.path.isfile(ver_p):
                        with open(ver_p, encoding="utf-8") as vf:
                            if recipe in vf.read():
                                embed_vendored.write_entry(os.path.join(cache_root, name), tdir)
                                break
            spack = os.path.join(d, "spack")
            embed_vendored.pack_std(spack)

            exe = os.path.join(d, "bin", "charmc")
            os.makedirs(os.path.dirname(exe))
            shutil.copy(_compiler.command()[0], exe)
            work = os.path.join(d, "work")
            os.makedirs(work)
            src = os.path.join(work, "crypto.charmi")
            out = os.path.join(work, "crypto")
            with open(src, "w", encoding="utf-8") as f:
                f.write(AWSLC_SRC)

            ro_home = os.path.join(d, "ro-home")
            ro_cache = os.path.join(d, "ro-cache")
            ro_tmp = os.path.join(d, "ro-tmp")
            ro_libc = os.path.join(d, "ro-libc")
            with _ro_dirs(ro_home, ro_cache, ro_tmp, ro_libc):
                env = dict(
                    os.environ,
                    HOME=ro_home,
                    XDG_CACHE_HOME=ro_cache,
                    TMPDIR=ro_tmp,
                    CHARMI_LLVM_LIBC_CACHE=ro_libc,
                    CHARMI_VENDORED_PACK=vpack,
                    CHARMI_STD_PACK=spack,
                )
                for k in ("CHARMI_STDLIB", "CHARMI_LLVM_LIBC"):
                    env.pop(k, None)
                p = subprocess.run([exe, "build", src, "-o", out], env=env, cwd=work,
                                   capture_output=True, text=True, timeout=TIMEOUT, check=False)
                self.assertEqual(p.returncode, 0, p.stderr)
                r = subprocess.run([out], capture_output=True, text=True, timeout=60, check=False)
                self.assertEqual(r.returncode, 0, r.stderr)
                self.assertIn("awslc=true b0=", r.stdout)
                self.assertEqual(os.listdir(ro_home), [])
                self.assertEqual(os.listdir(ro_cache), [])
                self.assertEqual(os.listdir(ro_tmp), [])
                self.assertEqual(os.listdir(ro_libc), [])
                self.assertEqual(sorted(os.listdir(work)), ["crypto", "crypto.charmi"])


if __name__ == "__main__":
    unittest.main()
