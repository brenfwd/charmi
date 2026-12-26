"""Performance budgets of std.math, std.hash and std.compress, in instructions executed at ``-O2``
(tests/procs.py ``instructions_of``): the count is the same at every machine load.  A budget is the measured count
plus 10%, so an accidental per-byte call or a lost optimization fails and a busy host does not.  The size deflate
reaches is held within 5% of Python's ``zlib``."""

from __future__ import annotations

import os
import shutil
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler

import random
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from tests.procs import instructions_of, performance  # noqa: E402

# The budgets: the measured count plus 10%.
HASH_INSTRUCTIONS = {"crc32": 30_500_000, "sip24": 23_000_000, "fx": 50_700_000}  # 4 MiB each
ISQRT_INSTRUCTIONS = 4_100_000_000  # 10,000,000 calls
COMPRESS_INSTRUCTIONS = 1_100_000_000  # 2 MiB: inflate, deflate at level 1, deflate at level 6

HASH = """
import std.hash
extern "c" { fn printf(fmt: *u8, ...) i32 }
fn lcg(s: u64) u64 { s *% 6364136223846793005 +% 1442695040888963407 }
pub fn main() i32 {
    var buf: [65536]u8 = [0u8] ** 65536
    var s: u64 = 1
    for i in 0usize..65536usize {
        s = lcg(s)
        buf[i] = (s >> 56).truncate(u8)
    }
    let key: [16]u8 = [0, 1, 2, 3, 4, 5, 6, 7, 8, 9, 10, 11, 12, 13, 14, 15]
    var h = HASHER
    for _ in 0u32..64u32 { h.update(&buf) }
    unsafe { printf("%llx %u\\n".ptr, h.finish() as u64, key[1] as u32) }
    0
}
"""

HASHERS = {"crc32": "hash.Crc32.init()", "sip24": "hash.SipHash24.init_key(&key)", "fx": "hash.FxHasher.init()"}

ISQRT = """
import std.math
extern "c" {
    fn printf(fmt: *u8, ...) i32
}
pub fn main() i32 {
    var acc: u64 = 0
    var x: u64 = 1
    for _ in 0u32..10000000u32 {
        x = x *% 6364136223846793005 +% 1442695040888963407
        acc = acc +% (math.isqrt(u64, x) as u64)
    }
    unsafe { printf("%llu\\n".ptr, acc) }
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
        r = subprocess.run([*compiler.command(), "build", path, "-O2", *flags, "-o", exe], cwd=ROOT,
                           capture_output=True, text=True, timeout=900)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        return exe

    def within(self, program: str, budget: int) -> list[str]:
        """The words `program` prints; it must succeed in fewer than `budget` instructions."""
        p, count = instructions_of([self.build(program)], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(count, budget)
        return p.stdout.split()


@performance
class Throughput(Tmp):
    def test_hash_instructions(self) -> None:
        for name, hasher in HASHERS.items():
            with self.subTest(name):
                self.within(HASH.replace("HASHER", hasher), HASH_INSTRUCTIONS[name])

    def test_isqrt_ten_million(self) -> None:
        self.within(ISQRT, ISQRT_INSTRUCTIONS)



class CompileSide(Tmp):

    @gap("compiler/src/cli/TODO.md", "`--emit-llvm`: the IR printer")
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
        r = subprocess.run([*compiler.command(), "build", path, "--emit-llvm=" + ll, "-o",
                            os.path.join(self.tmp, "p")], cwd=ROOT, capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        with open(ll) as fh:
            ir = fh.read()
        tables = [ln for ln in ir.splitlines() if ln.startswith("@.static") and "[1024 x i8]" in ln]
        self.assertEqual(len(tables), 1, "\n".join(tables))


COMPRESS = """
import std.collections.List
import std.compress.deflate
import std.compress.zlib
import std.heap
extern "c" { fn printf(fmt: *u8, ...) i32 }
const Z = @embed_file("text.zz")
pub fn main() i32 {
    var text = List(u8).init(heap.page())
    var z = List(u8).init(heap.page())
    let r = zlib.decompress(Z, &mut text, 1 << 26)
    let r1 = deflate.compress(heap.page(), text.as_slice(), 1, &mut z)
    let n1 = z.len()
    z.clear()
    let r6 = deflate.compress(heap.page(), text.as_slice(), 6, &mut z)
    let ok = r.is_ok() and r1.is_ok() and r6.is_ok()
    unsafe { printf("%llu %llu %llu\\n".ptr, text.len() as u64, n1 as u64, z.len() as u64) }
    text.deinit()
    z.deinit()
    if ok { 0 } else { 1 }
}
"""

COMPRESS_CORPUS = """
import std.collections.List
import std.compress.zlib
import std.heap
extern "c" { fn printf(fmt: *u8, ...) i32 }
const CORPUS = @embed_file("corpus.txt")
pub fn main() i32 {
    var z = List(u8).init(heap.page())
    let r = zlib.compress(heap.page(), CORPUS, 6, &mut z)
    unsafe { printf("%llu\\n".ptr, z.len() as u64) }
    z.deinit()
    if r.is_ok() { 0 } else { 1 }
}
"""

CORPUS_FILES = ["docs/spec", "docs/design", "std/collections.charmi", "std/str/format.charmi"]


def read_corpus_file(rel: str) -> bytes:
    """A file, or a directory of Markdown chapters (docs/spec/: the split spec) read in name order."""
    path = os.path.join(ROOT, rel)
    names = sorted(os.listdir(path)) if os.path.isdir(path) else [None]
    out = b""
    for name in names:
        with open(os.path.join(path, name) if name else path, "rb") as fh:
            out += fh.read()
    return out


def word_text(n: int) -> bytes:
    words = read_corpus_file("docs/spec").split()
    rng = random.Random(6005)
    out = bytearray()
    while len(out) < n:
        out += rng.choice(words) + (b"\n" if rng.random() < 0.08 else b" ")
    return bytes(out[:n])


@performance
class Compress(Tmp):
    def test_instructions_and_sizes_of_words(self) -> None:
        text = word_text(2 << 20)
        with open(os.path.join(self.tmp, "text.zz"), "wb") as fh:
            fh.write(zlib.compress(text, 6))
        length, level1, level6 = map(int, self.within(COMPRESS, COMPRESS_INSTRUCTIONS))
        self.assertEqual(length, len(text))
        self.assertLess(level1, len(zlib.compress(text, 1)) * 1.05)
        self.assertLess(level6, len(zlib.compress(text, 6)) * 1.05)

    def test_size_of_documents_is_close_to_zlibs(self) -> None:
        corpus = b"".join(read_corpus_file(f) for f in CORPUS_FILES)
        with open(os.path.join(self.tmp, "corpus.txt"), "wb") as fh:
            fh.write(corpus)
        p = subprocess.run([self.build(COMPRESS_CORPUS)], capture_output=True, text=True, timeout=300)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        self.assertLess(int(p.stdout), len(zlib.compress(corpus, 6)) * 1.05)


if __name__ == "__main__":
    unittest.main()
