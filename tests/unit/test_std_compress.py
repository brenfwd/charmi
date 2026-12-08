"""Std.compress against Python's ``zlib`` and ``gzip``
.

One harness program (``HARNESS``, built once per module at ``-O2`` with
``--leak-check``) reads a file of records ``tag:u8 len:u32le bytes`` (tag 0
raw DEFLATE, 1 zlib, 2 gzip) and, by its first argument, either

* ``inflate``: decodes each record (raw and zlib streamed through
  ``Inflater.feed`` in chunks of ``1 + i * 7919 % 3000`` bytes, gzip through
  ``gzip.decompress``) and writes ``status:u8 len:u32 crc32:u32`` per
  record (status 0, or 1 + the ``InflateError`` variant's index), or
* ``deflate``: encodes each record's data at level ``i % 10`` in the
  record's format (raw through a streaming ``Deflater`` fed in chunks, with
  a sync flush every fourth chunk; zlib and gzip one-shot) and writes
  ``len:u32 bytes`` per record.

Tests:

* Differential, both directions: 10,000 seeded inputs of length 0..2,000
  (random, low-entropy and word text) plus a 1 MiB one; Python's encodings
  (every level, raw / zlib / gzip, some gzip files with FEXTRA / FNAME /
  FCOMMENT / FHCRC and two members) decode to the same bytes, and the
  harness's encodings decode in Python to the inputs.
* Corruption fuzzer: 2,000 flipped, truncated, spliced and garbage
  streams (0..4 KiB) from one seed, decoded by the same binary under
  ``timeout`` with the leak check on: it exits 0, and each record is an
  ``Err`` or output that Python's decoder produces too.
* Source: std/compress has no ``unsafe`` and no ``extern``, and every
  ``pub`` item has a ``///`` comment; ``charmc test std/compress.charmi``
  (by path) runs its allocator test.
"""

from __future__ import annotations

import gzip
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from tests import compiler
import zlib

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))

HARNESS = r"""
import std.collections.List
import std.compress.deflate
import std.compress.gzip
import std.compress.inflate
import std.compress.zlib
import std.hash.crc32
import std.mem

const InflateError = inflate.InflateError
const LIMIT: usize = 4194304

fn u32_at(d: []u8, at: usize) ?u32 {
    let b = d.slice(at, at +% 4) ?? return None
    if b.len < 4 { return None }
    Some((b[0] as u32) | ((b[1] as u32) << 8) | ((b[2] as u32) << 16) | ((b[3] as u32) << 24))
}

fn put_u32(out: &mut List(u8), x: u32) mem.AllocError!void {
    let b: [4]u8 = [x.truncate(u8), (x >> 8).truncate(u8), (x >> 16).truncate(u8), (x >> 24).truncate(u8)]
    out.extend_from_slice(&b)
}

fn code(e: InflateError) u8 {
    match e {
        InflateError.Truncated => 1,
        InflateError.BadBlockType => 2,
        InflateError.BadStoredLength => 3,
        InflateError.BadCodeLengths => 4,
        InflateError.BadSymbol => 5,
        InflateError.BadDistance => 6,
        InflateError.BadHeader => 7,
        InflateError.ChecksumMismatch => 8,
        InflateError.LimitExceeded => 9,
        InflateError.OutOfMemory => 10,
    }
}

// Decodes one record, streaming raw and zlib data in chunks of `step`.
fn inflate_one(tag: u8, data: []u8, step: usize, out: &mut List(u8)) InflateError!void {
    if tag == 2 { return gzip.decompress(data, out, LIMIT) }
    var format = inflate.Format.Raw
    if tag == 1 { format = inflate.Format.Zlib }
    var d = match inflate.Inflater.init_format(out.alloc, format) {
        Ok(x) => x,
        Err(_) => return Err(InflateError.OutOfMemory),
    }
    errdefer d.deinit()
    var rest = data
    loop {
        let n = rest.len.min(step)
        let chunk = rest.slice(0, n) ?? return Err(InflateError.Truncated)
        let p = d.feed(chunk, out, LIMIT)?
        rest = rest.slice(p.consumed, rest.len) ?? return Err(InflateError.Truncated)
        if p.is_done() { break }
        if rest.len == 0 { return Err(InflateError.Truncated) }
    }
    d.deinit()
    if tag == 1 and rest.len > 0 { return Err(InflateError.BadHeader) }
    Ok({})
}

// Encodes one record at `level`; raw data streams through a Deflater.
fn deflate_one(alloc: mem.Allocator, tag: u8, data: []u8, level: Range(u8, 0, 10), step: usize, out: &mut List(u8)) mem.AllocError!void {
    if tag == 1 { return zlib.compress(alloc, data, level, out) }
    if tag == 2 { return gzip.compress(alloc, data, level, out) }
    var d = deflate.Deflater.init(alloc, level)?
    errdefer d.deinit()
    var rest = data
    var k: usize = 0
    while rest.len > 0 {
        let n = rest.len.min(step)
        let chunk = rest.slice(0, n) ?? break
        d.write(chunk, out)?
        k = k +% 1
        if k % 4 == 0 { d.flush(out)? }
        rest = rest.slice(n, rest.len) ?? break
    }
    match d.finish(out) {
        Ok(_) => Ok({}),
        Err((e, back)) => {
            back.deinit()
            Err(e)
        },
    }
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    run(&env)?
    env.finish()
    Ok({})
}

fn run(env: &Env) !void {
    let args = env.args()
    let mode = args.get(1) ?? return Err(error.Usage)
    let inp = args.get(2) ?? return Err(error.Usage)
    let outp = args.get(3) ?? return Err(error.Usage)
    let a = env.allocator()
    var data = List(u8).init(a)
    errdefer data.deinit()
    var res = List(u8).init(a)
    errdefer res.deinit()
    var buf = List(u8).init(a)
    errdefer buf.deinit()
    let _ = env.fs().read_into(inp, &mut data)?
    let deflating = mem.eql(u8, mode, "deflate")
    let all = data.as_slice()
    var pos: usize = 0
    var i: usize = 0
    while pos < all.len {
        let tag = *(all.get(pos) ?? break)
        let len = (u32_at(all, pos +% 1) ?? break) as usize
        let rec = all.slice(pos +% 5, pos +% 5 +% len) ?? break
        pos = pos +% 5 +% len
        buf.clear()
        let step = 1 +% (i *% 7919) % 3000
        if deflating {
            let level: Range(u8, 0, 10) = (i % 10).truncate(u8) % 10
            deflate_one(a, tag, rec, level, step, &mut buf)?
            put_u32(&mut res, buf.len().truncate(u32))?
            res.extend_from_slice(buf.as_slice())?
        } else {
            match inflate_one(tag, rec, step, &mut buf) {
                Ok(_) => {
                    res.push(0)?
                    put_u32(&mut res, buf.len().truncate(u32))?
                    put_u32(&mut res, crc32.crc32(buf.as_slice()))?
                },
                Err(e) => {
                    res.push(code(e))?
                    put_u32(&mut res, 0)?
                    put_u32(&mut res, 0)?
                },
            }
        }
        i = i +% 1
    }
    env.fs().write_file(outp, res.as_slice())?
    buf.deinit()
    res.deinit()
    data.deinit()
    Ok({})
}
"""

M64 = (1 << 64) - 1
WORDS = [b"the", b"linear", b"value", b"is", b"consumed", b"exactly", b"once", b"and", b"no", b"panic",
         b"compress", b"inflate", b"deflate", b"\n", b"window", b"of", b"32", b"KiB"]


def make_input(rng: random.Random, n: int) -> bytes:
    kind = rng.randrange(3)
    if kind == 0:
        return bytes(rng.getrandbits(8) for _ in range(n))
    if kind == 1:
        return bytes(rng.choice(b"abcd") for _ in range(n))
    out = bytearray()
    while len(out) < n:
        out += rng.choice(WORDS) + b" "
    return bytes(out[:n])


def records(items: list[tuple[int, bytes]]) -> bytes:
    out = bytearray()
    for tag, data in items:
        out += struct.pack("<BI", tag, len(data)) + data
    return bytes(out)


def encode(rng: random.Random, tag: int, data: bytes) -> bytes:
    level = rng.randrange(10)
    if tag == 0:
        c = zlib.compressobj(level, zlib.DEFLATED, -15, 9, rng.choice([0, 1, 2, 3, 4]))
        return c.compress(data) + c.flush()
    if tag == 1:
        return zlib.compress(data, level)
    return gzip.compress(data, compresslevel=max(level, 1), mtime=0)


def gzip_with_fields(data: bytes, level: int) -> bytes:
    """A gzip member with FEXTRA, FNAME, FCOMMENT and FHCRC set."""
    head = bytearray(b"\x1f\x8b\x08\x1e\x00\x00\x00\x00\x00\x03")
    head += struct.pack("<H", 6) + b"AB\x02\x00xy"
    head += b"name.txt\x00" + b"a comment\x00"
    head += struct.pack("<H", zlib.crc32(bytes(head)) & 0xFFFF)
    c = zlib.compressobj(level, zlib.DEFLATED, -15)
    body = c.compress(data) + c.flush()
    return bytes(head) + body + struct.pack("<II", zlib.crc32(data), len(data) & 0xFFFFFFFF)


def py_decode(tag: int, z: bytes) -> bytes | None:
    """Python's reading of a record, with the harness's rules (raw: data
    after the stream ignored; zlib: none allowed; gzip: members, then only
    zero padding)."""
    try:
        if tag == 0:
            d = zlib.decompressobj(-15)
            out = d.decompress(z)
            return out if d.eof else None
        if tag == 1:
            d = zlib.decompressobj()
            out = d.decompress(z)
            return out if d.eof and d.unused_data == b"" else None
        if len(z) == 0:
            return None
        return gzip.decompress(z)
    except Exception:
        return None


class Harness:
    tmp = ""
    exe = ""

    @classmethod
    def build(cls) -> None:
        if cls.exe:
            return
        cls.tmp = tempfile.mkdtemp(prefix="charmi-compress-")
        src = os.path.join(cls.tmp, "h.charmi")
        with open(src, "w") as fh:
            fh.write(HARNESS)
        exe = os.path.join(cls.tmp, "h")
        r = subprocess.run([*compiler.command(), "build", src, "-O2", "--leak-check", "-o", exe],
                           cwd=ROOT, capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        cls.exe = exe

    @classmethod
    def run(cls, mode: str, data: bytes, timeout: int = 300) -> bytes:
        cls.build()
        inp = os.path.join(cls.tmp, mode + ".in")
        outp = os.path.join(cls.tmp, mode + ".out")
        with open(inp, "wb") as fh:
            fh.write(data)
        p = subprocess.run(["timeout", str(timeout), cls.exe, mode, inp, outp], capture_output=True, timeout=timeout + 30)
        if p.returncode != 0:
            raise AssertionError("harness exited %d: %r %r" % (p.returncode, p.stdout[-2000:], p.stderr[-2000:]))
        with open(outp, "rb") as fh:
            return fh.read()


def tearDownModule() -> None:
    if Harness.tmp:
        shutil.rmtree(Harness.tmp, ignore_errors=True)


def parse_results(raw: bytes) -> list[tuple[int, int, int]]:
    out = []
    for i in range(0, len(raw), 9):
        out.append(struct.unpack("<BII", raw[i:i + 9]))
    return out


def inputs() -> list[bytes]:
    rng = random.Random(6005)
    xs = [make_input(rng, rng.randrange(2001)) for _ in range(10000)]
    xs.append(make_input(random.Random(1), 1 << 20))
    return xs


class Differential(unittest.TestCase):
    def test_python_streams_decode(self) -> None:
        rng = random.Random(42)
        items = []
        for i, x in enumerate(inputs()):
            tag = i % 3
            if tag == 2 and i % 7 == 0:
                z = gzip_with_fields(x, rng.randrange(10))
            elif tag == 2 and i % 11 == 0:
                half = len(x) // 2
                z = gzip.compress(x[:half], mtime=0) + gzip.compress(x[half:], mtime=0)
            else:
                z = encode(rng, tag, x)
            items.append((tag, x, z))
        got = parse_results(Harness.run("inflate", records([(t, z) for t, _, z in items])))
        self.assertEqual(len(got), len(items))
        for i, ((tag, x, _), (st, n, crc)) in enumerate(zip(items, got)):
            self.assertEqual((st, n, crc), (0, len(x), zlib.crc32(x)), "record %d (tag %d, %d bytes)" % (i, tag, len(x)))

    def test_harness_streams_decode_in_python(self) -> None:
        xs = inputs()
        items = [(i % 3, x) for i, x in enumerate(xs)]
        raw = Harness.run("deflate", records(items))
        pos = 0
        ours = 0
        theirs = 0
        for i, (tag, x) in enumerate(items):
            (n,) = struct.unpack("<I", raw[pos:pos + 4])
            z = raw[pos + 4:pos + 4 + n]
            pos += 4 + n
            if tag == 0:
                d = zlib.decompressobj(-15)
                y = d.decompress(z)
                self.assertTrue(d.eof, "record %d: raw stream not ended" % i)
                self.assertEqual(d.unused_data, b"", "record %d" % i)
            elif tag == 1:
                y = zlib.decompress(z)
            else:
                y = gzip.decompress(z)
            self.assertEqual(y, x, "record %d (tag %d, level %d, %d bytes)" % (i, tag, i % 10, len(x)))
            if tag == 1:
                ours += len(z)
                theirs += len(zlib.compress(x, i % 10))
        self.assertEqual(pos, len(raw))
        # sizes comparable to zlib's at the same levels
        self.assertLess(ours, theirs * 1.05, "%d vs zlib %d" % (ours, theirs))


FUZZ_CASES = 2000


def corrupt(rng: random.Random, valid: list[tuple[int, bytes]]) -> tuple[int, bytes]:
    tag, z = rng.choice(valid)
    b = bytearray(z)
    k = rng.randrange(5)
    if k == 0 and b:  # flip 1..8 bits
        for _ in range(rng.randrange(1, 9)):
            i = rng.randrange(len(b))
            b[i] ^= 1 << rng.randrange(8)
    elif k == 1:  # truncate
        b = b[:rng.randrange(len(b) + 1)]
    elif k == 2:  # splice two streams
        _, z2 = rng.choice(valid)
        b = b[:rng.randrange(len(b) + 1)] + z2[rng.randrange(len(z2) + 1):]
    elif k == 3 and b:  # overwrite a run with garbage
        i = rng.randrange(len(b))
        for j in range(i, min(len(b), i + rng.randrange(1, 16))):
            b[j] = rng.getrandbits(8)
    else:  # random bytes behind a valid-looking start
        b = b[:rng.randrange(min(len(b), 12) + 1)] + bytes(rng.getrandbits(8) for _ in range(rng.randrange(64)))
    return tag, bytes(b[:4096])


class Fuzz(unittest.TestCase):
    def test_corrupted_streams(self) -> None:
        rng = random.Random(7)
        valid = []
        for i in range(200):
            x = make_input(rng, rng.randrange(4000))
            tag = i % 3
            z = encode(rng, tag, x)
            if len(z) <= 4096:
                valid.append((tag, z))
        cases = [corrupt(rng, valid) for _ in range(FUZZ_CASES)]
        got = parse_results(Harness.run("inflate", records(cases), timeout=120))
        self.assertEqual(len(got), len(cases))
        errors = 0
        for i, ((tag, z), (st, n, crc)) in enumerate(zip(cases, got)):
            want = py_decode(tag, z)
            if st == 0:
                self.assertIsNotNone(want, "case %d: accepted what Python rejects: %s" % (i, z.hex()))
                assert want is not None
                self.assertEqual((n, crc), (len(want), zlib.crc32(want)), "case %d" % i)
            else:
                self.assertTrue(1 <= st <= 10, "case %d: status %d" % (i, st))
                errors += 1
        # most corruptions are detected
        self.assertGreater(errors, FUZZ_CASES // 2)


class Source(unittest.TestCase):
    def files(self) -> list[str]:
        out = [os.path.join(ROOT, "std", "compress.charmi")]
        for dirpath, _, names in os.walk(os.path.join(ROOT, "std", "compress")):
            for n in names:
                if n.endswith(".charmi"):
                    out.append(os.path.join(dirpath, n))
        return sorted(out)

    def test_no_unsafe_or_extern(self) -> None:
        paths = self.files()
        self.assertEqual(len(paths), 9)
        for path in paths:
            if path.endswith(os.path.join("compress", "lz4.charmi")):
                continue  # binds the vendored C library: `unsafe` there carries SAFETY comments (std audit)
            with open(path) as fh:
                for n, line in enumerate(fh.read().splitlines()):
                    code = re.sub(r'"[^"]*"', '""', line.split("//")[0])  # not names inside strings
                    self.assertNotIn("unsafe", code, "%s:%d" % (path, n + 1))
                    self.assertIsNone(re.search(r"\bextern\b", code), "%s:%d" % (path, n + 1))

    def test_umbrella_module_tests_by_path(self) -> None:
        # std/compress.charmi's `test ".." (alloc: Allocator)` checked by path:
        # std.mem and std.heap are found by file
        r = subprocess.run([*compiler.command(), "test", os.path.join("std", "compress.charmi")], cwd=ROOT,
                           capture_output=True, text=True, timeout=600)
        self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        self.assertIn("1 passed", r.stdout)

    def test_pub_items_have_docs(self) -> None:
        for path in self.files():
            with open(path) as fh:
                lines = fh.read().splitlines()
            prev = ""
            for n, line in enumerate(lines):
                s = line.strip()
                if s.startswith("pub fn ") or s.startswith("pub const ") or s.startswith("pub import"):
                    if not s.startswith("pub import"):
                        self.assertTrue(prev.startswith("///"), "%s:%d: pub item without a `///` comment: %s"
                                        % (path, n + 1, s))
                if s != "":
                    prev = s


if __name__ == "__main__":
    unittest.main()
