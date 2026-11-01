"""Phase 5g: performance sanity checks of std.math and std.hash (decisions
D-273..D-277).  They measure CPU time (the child's own ``clock()`` for
throughput, this process's ``process_time`` for the compile side), best of
three runs, against generous limits, so a loaded CI host does not fail them
(as PERF_LIMIT in tests/unit/test_ranges.py).

* Throughput: an ``-O2`` program hashes 64 MiB per algorithm; floors far
  above code with an accidental per-byte call or branch.
* IR (after the ``-O2`` pipeline): the compression functions use
  ``llvm.fshl.i32`` / ``llvm.fshr.i32`` and call no ``rotl`` / ``rotr``
  instance, ``ilog2`` uses ``llvm.ctlz.i64``, ``from_be_bytes`` uses
  ``llvm.bswap``; each hasher's ``update`` / ``finish`` frame is under 1 KiB.
* Compile side: ``import std.math`` + ``import std.hash`` adds under 3 s of
  CPU to ``check``; the comptime CRC table is one static global; ``const``
  SHA-256 and MD5 digests of a 1 KiB string evaluate under the default
  quota in under 2 s.
* 10,000,000 ``isqrt(u64, ..)`` calls run in under 1 s at ``-O2``.
"""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import time
import unittest

from charmi0 import codegen, driver
from charmi0.diagnostics import Diagnostics

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

# MB/s floors (expected speed is several times higher).
FLOORS = {"crc32": 150, "md5": 150, "sha1": 100, "sha256": 60, "sip24": 300, "fx": 500}

THROUGHPUT = """
import std.hash
extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn clock() i64
}
fn lcg(s: u64) u64 { s *% 6364136223846793005 +% 1442695040888963407 }
pub fn main() i32 {
    var buf: [65536]u8 = [0u8] ** 65536
    var s: u64 = 1
    for i in 0usize..65536usize {
        s = lcg(s)
        buf[i] = (s >> 56).truncate(u8)
    }
    let key: [16]u8 = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    var h1 = hash.Sha256.init()
    var t0 = unsafe { clock() }
    for _ in 0u32..1024u32 { h1.update(&buf) }
    var t1 = unsafe { clock() }
    unsafe { printf("sha256 %lld\\n".ptr, t1 -% t0) }
    var h2 = hash.Sha1.init()
    t0 = unsafe { clock() }
    for _ in 0u32..1024u32 { h2.update(&buf) }
    t1 = unsafe { clock() }
    unsafe { printf("sha1 %lld\\n".ptr, t1 -% t0) }
    var h3 = hash.Md5.init()
    t0 = unsafe { clock() }
    for _ in 0u32..1024u32 { h3.update(&buf) }
    t1 = unsafe { clock() }
    unsafe { printf("md5 %lld\\n".ptr, t1 -% t0) }
    var h4 = hash.Crc32.init()
    t0 = unsafe { clock() }
    for _ in 0u32..1024u32 { h4.update(&buf) }
    t1 = unsafe { clock() }
    unsafe { printf("crc32 %lld\\n".ptr, t1 -% t0) }
    var h5 = hash.SipHash24.init_key(&key)
    t0 = unsafe { clock() }
    for _ in 0u32..1024u32 { h5.update(&buf) }
    t1 = unsafe { clock() }
    unsafe { printf("sip24 %lld\\n".ptr, t1 -% t0) }
    var h6 = hash.FxHasher.init()
    t0 = unsafe { clock() }
    for _ in 0u32..1024u32 { h6.update(&buf) }
    t1 = unsafe { clock() }
    unsafe { printf("fx %lld\\n".ptr, t1 -% t0) }
    unsafe { printf("%llx %llx %x %llx\\n".ptr, h1.finish()[0] as u64, h2.finish()[0] as u64, h4.finish(), h5.finish() ^ h6.finish() ^ (h3.finish()[0] as u64)) }
    0
}
"""

IR_PROGRAM = """
import std.hash
import std.math
extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn clock() i64
}
pub fn main() i32 {
    let msg = math.to_le_bytes(u32, unsafe { clock() }.truncate(u32))
    let d = hash.sha256.digest("abc")
    let e = hash.sha1.digest("abc")
    let f = hash.md5.digest("abc")
    let n = math.from_be_bytes(u32, msg)
    var k: u64 = 0
    for i in 0usize..20usize { k = k +% (math.ilog2(u64, (d[i] as u64) +% 1) ?? 0) as u64 }
    unsafe { printf("%u %u %u %u %llu\\n".ptr, d[0] as u32, e[0] as u32, f[0] as u32, n as u64 +% k) }
    0
}
"""

ISQRT = """
import std.math
extern "c" {
    fn printf(fmt: *u8, ...) i32
    fn clock() i64
}
pub fn main() i32 {
    var acc: u64 = 0
    var x: u64 = 1
    let t0 = unsafe { clock() }
    for _ in 0u32..10000000u32 {
        x = x *% 6364136223846793005 +% 1442695040888963407
        acc = acc +% (math.isqrt(u64, x) as u64)
    }
    let t1 = unsafe { clock() }
    unsafe { printf("%llu %lld\\n".ptr, acc, t1 -% t0) }
    0
}
"""


class Tmp(unittest.TestCase):
    def setUp(self) -> None:
        self.tmp = tempfile.mkdtemp(prefix="charmi-perf-")

    def tearDown(self) -> None:
        shutil.rmtree(self.tmp, ignore_errors=True)

    def write(self, text: str, name: str = "t.charmi") -> str:
        path = os.path.join(self.tmp, name)
        with open(path, "w") as fh:
            fh.write(text)
        return path

    def build(self, text: str, *flags: str) -> str:
        path = self.write(text)
        exe = os.path.join(self.tmp, "prog")
        r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", *flags, "-o", exe], cwd=ROOT,
                           capture_output=True, text=True, timeout=900)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return exe

    def check(self, text: str) -> list[str]:
        diags = Diagnostics()
        driver.compile_file(self.write(text), driver.Options(check_only=True), diags)
        return [d.code for d in diags.items if d.severity == "error"]


class Throughput(Tmp):
    def test_hash_throughput(self) -> None:
        exe = self.build(THROUGHPUT)
        best: dict[str, float] = {}
        for _ in range(3):
            p = subprocess.run([exe], capture_output=True, text=True, timeout=300)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            for line in p.stdout.splitlines()[:6]:
                name, ticks = line.split()
                secs = max(int(ticks), 1) / 1_000_000  # CLOCKS_PER_SEC on Linux
                best[name] = min(best.get(name, float("inf")), secs)
            if all(64 / best[k] >= FLOORS[k] for k in FLOORS):
                break
        for name, floor in FLOORS.items():
            mbs = 64 * 1.048576 / best[name]
            self.assertGreaterEqual(mbs, floor, "%s: %.0f MB/s" % (name, mbs))

    def test_isqrt_ten_million(self) -> None:
        exe = self.build(ISQRT)
        best = float("inf")
        for _ in range(3):
            p = subprocess.run([exe], capture_output=True, text=True, timeout=300)
            self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
            best = min(best, int(p.stdout.split()[1]) / 1_000_000)
            if best < 1.0:
                break
        self.assertLess(best, 1.0)


class IrChecks(Tmp):
    def optimized(self, level: int = 2) -> tuple[str, dict[str, int]]:
        path = self.write(IR_PROGRAM)
        ll = os.path.join(self.tmp, "pre.ll")
        exe = os.path.join(self.tmp, "prog")
        r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "--emit-llvm=" + ll, "-o", exe],
                           cwd=ROOT, capture_output=True, text=True, timeout=900)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(ll) as fh:
            text = fh.read()
        opts = codegen.Options(opt_level=level)
        tm = codegen.create_target_machine(opts)
        mod = codegen.parse_and_verify(text)
        codegen.optimize(mod, tm, level)
        _obj, report = codegen.emit_capturing_stderr(tm, mod)
        frames: dict[str, int] = {}
        codegen.parse_frame_sizes(report, frames)
        mod2 = codegen.parse_and_verify(text)
        codegen.optimize(mod2, tm, level)
        return str(mod2), frames

    def test_rotations_are_funnel_shifts_and_ilog2_uses_ctlz(self) -> None:
        ir, frames = self.optimized()
        # LLVM canonicalizes a rotate right by a constant to `fshl` as well
        self.assertTrue("llvm.fshl.i32" in ir or "llvm.fshr.i32" in ir)
        self.assertNotIn("std.math.rotl", ir)
        self.assertNotIn("std.math.rotr", ir)
        self.assertIn("llvm.ctlz.i64", ir)
        self.assertIn("llvm.bswap", ir)

    def test_hasher_frames_are_small(self) -> None:
        # -O0 keeps every update / finish frame (at -O2 they are inlined)
        _ir, frames = self.optimized(0)
        seen = set()
        for name, size in frames.items():
            if name.endswith(".update") or name.endswith(".finish"):
                seen.add(name)
                self.assertLess(size, 1024, "%s: %d bytes" % (name, size))
        for h in ("Sha1", "Sha256", "Md5"):
            for fn in ("update", "finish"):
                self.assertTrue(any(n.endswith(h + "." + fn) for n in seen), "no %s.%s frame in %s" % (h, fn, sorted(frames)))


class CompileSide(Tmp):
    def test_import_budget(self) -> None:
        def timed(text: str) -> float:
            best = float("inf")
            for _ in range(5):
                start = time.process_time()
                self.assertEqual(self.check(text), [])
                best = min(best, time.process_time() - start)
            return best

        plain = timed("pub fn main() void {}\n")
        with_import = timed("import std.math\nimport std.hash\npub fn main() void {}\n")
        self.assertLess(with_import - plain, 3.0)

    def test_crc_table_is_one_static_global(self) -> None:
        text = """
import std.hash
fn a() u32 { hash.crc32.crc32("a") }
fn b() u32 { hash.crc32.crc32("b") }
fn c() u32 { var h = hash.Crc32.init()
    h.update("c")
    h.finish() }
pub fn main() i32 { (a() ^ b() ^ c()).truncate(i32) }
"""
        path = self.write(text)
        ll = os.path.join(self.tmp, "t.ll")
        r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "--emit-llvm=" + ll, "-o",
                            os.path.join(self.tmp, "p")], cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(ll) as fh:
            ir = fh.read()
        tables = [ln for ln in ir.splitlines() if ln.startswith("@.static") and "[1024 x i8]" in ln]
        self.assertEqual(len(tables), 1, "\n".join(tables))

    def test_const_digests_of_a_kilobyte(self) -> None:
        body = "x" * 1024
        text = """
import std.hash
const S = "%s"
const A = hash.sha256.digest(S)
const B = hash.md5.digest(S)
pub fn main() i32 { (A[0] ^ B[0]).truncate(i32) as i32 }
""" % body

        def timed(src: str) -> float:
            best = float("inf")
            for _ in range(3):
                start = time.process_time()
                self.assertEqual(self.check(src), [])
                best = min(best, time.process_time() - start)
            return best

        plain = timed("import std.hash\npub fn main() i32 { 0 }\n")
        # The default eval quota is not exceeded (no C002: check() is clean)
        # and the two digests take under 2 s on top of loading std.hash.
        self.assertLess(timed(text) - plain, 2.0)


if __name__ == "__main__":
    unittest.main()
