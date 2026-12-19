"""Std.json against Python's ``json``.

One harness program (``HARNESS``, built once per module at ``-O2`` with
``--leak-check``) does, by its first argument:

* ``parse IN OUT [MAX_DEPTH]``: IN is records ``len:u32le bytes``; for each,
  ``json.parse`` (default options, or ``max_depth`` = the argument) and
  ``status:u8`` (0 accepted, else 1 + the ``ParseError`` variant's index),
  ``offset:u32`` (0xFFFFFFFF for ``OutOfMemory``) and ``len:u32 bytes``, the
  compact ``stringify`` of an accepted document;
* ``floats IN OUT``: IN is ``u64le`` bit patterns, OUT ``len:u8 text`` of
  ``Writer.float`` for each;
* ``stress OUT``: nesting and size cases built inside the harness, one
  text line each;
* ``perf IN REPS``: parses IN ``REPS`` times (no output), then stringifies
  it ``REPS`` times.

Tests:

* Differential, both directions: 5,000 seeded documents made by Python's
  ``json.dumps`` parse and re-serialize to the very same bytes; 5,000
  seeded mutations of them are accepted exactly when Python's strict
  ``json`` accepts them (a lone surrogate escape, which Python allows, and
  nesting beyond 128 are rejected here); floats written by the harness read
  back as the same bits in Python.
* Fuzzer: the 2,000 mutated documents of one seed run through one process
  under ``timeout`` with the leak check on, never crashing.
* Truncation: every proper prefix of a 2 KiB document is an ``Err`` whose
  offset is the input length (``UnexpectedEnd``), or the lead byte of the
  cut character (``InvalidUtf8``).
* Limits and sizes (depth 127 / 128 / 129, 10,000 nested ``[`` with
  ``max_depth = 20,000``, a 1 MiB string, 100,000 elements), and the same
  program builds with ``--main-stack 64K``: the parser's stack use does not
  grow with the nesting (P0202).
* The committed corpus tests/run/json_suite is current and Python agrees
  with its ``y_`` / ``n_`` verdicts; performance (parse and write at
  least 50 MB/s at ``-O2``); source rules (no ``extern``, every ``pub``
  item documented).
"""

from __future__ import annotations

import json
import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

from tests.unit.gaps import gap
from tests import compiler
from decimal import Decimal

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
sys.path.insert(0, os.path.join(ROOT, "tests"))
sys.path.insert(0, ROOT)
from tests.procs import instructions_of, run_cpu, performance  # noqa: E402

HARNESS = r"""
import std.collections.List
import std.io
import std.json
import std.json.write
import std.mem
import std.str.fmt
import std.str.parse

fn u32_at(d: []u8, at: usize) ?u32 {
    let b = d.slice(at, at +% 4) ?? return None
    if b.len < 4 { return None }
    Some((b[0] as u32) | ((b[1] as u32) << 8) | ((b[2] as u32) << 16) | ((b[3] as u32) << 24))
}

fn put_u32(out: &mut List(u8), x: u32) mem.AllocError!void {
    let b: [4]u8 = [x.truncate(u8), (x >> 8).truncate(u8), (x >> 16).truncate(u8), (x >> 24).truncate(u8)]
    out.extend_from_slice(&b)
}

fn code_of(e: &json.ParseError) u8 {
    match e {
        .UnexpectedEnd(_) => 1,
        .UnexpectedByte(_) => 2,
        .InvalidNumber(_) => 3,
        .InvalidEscape(_) => 4,
        .InvalidUtf8(_) => 5,
        .LoneSurrogate(_) => 6,
        .ControlChar(_) => 7,
        .TooDeep(_) => 8,
        .TooManyNodes(_) => 9,
        .TrailingData(_) => 10,
        .OutOfMemory => 11,
    }
}

fn dump_into(doc: &json.Document, lw: &mut write.ListWriter) bool {
    var w = json.Writer.init(dyn io.Writer(lw), json.Pretty.compact())
    write.stringify(doc, &mut w).is_ok() and w.finish().is_ok()
}

// The compact text of `doc` (empty when writing failed).
fn canon(a: mem.Allocator, doc: &json.Document) List(u8) {
    var lw = write.ListWriter.init(a)
    let _ = dump_into(doc, &mut lw)
    lw.into_list()
}

fn float_into(lw: &mut write.ListWriter, x: f64) bool {
    var w = json.Writer.init(dyn io.Writer(lw), json.Pretty.compact())
    w.float(x).is_ok() and w.finish().is_ok()
}

fn opts_of(env: &Env) json.ParseOptions {
    var o = json.ParseOptions.default()
    let args = env.args()
    let d = args.get(4) ?? return o
    o.max_depth = parse.parse(usize, d, 10) ?? 128
    o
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
    if mem.eql(u8, mode, "stress") { return stress(env) }
    let inp = args.get(2) ?? return Err(error.Usage)
    let a = env.allocator()
    var data = List(u8).init(a)
    errdefer data.deinit()
    let _ = env.fs().read_into(inp, &mut data)?
    if mem.eql(u8, mode, "perf") {
        let reps = parse.parse_uint(args.get(3) ?? "1", 10) ?? 1
        perf(a, data.as_slice(), reps)
        data.deinit()
        return Ok({})
    }
    let outp = args.get(3) ?? return Err(error.Usage)
    var res = List(u8).init(a)
    errdefer res.deinit()
    if mem.eql(u8, mode, "floats") {
        let all = data.as_slice()
        var pos: usize = 0
        while pos +% 8 <= all.len {
            let lo = u32_at(all, pos) ?? break
            let hi = u32_at(all, pos +% 4) ?? break
            let x = ((((hi as u64) << 32) | (lo as u64)).bit_cast(f64))
            var lw = write.ListWriter.init(a)
            let ok = float_into(&mut lw, x)
            let t = lw.into_list()
            errdefer t.deinit()
            if ok { res.push(t.len().truncate(u8))? } else { res.push(0)? }
            res.extend_from_slice(t.as_slice())?
            t.deinit()
            pos = pos +% 8
        }
    } else {
        let o = opts_of(env)
        let all = data.as_slice()
        var pos: usize = 0
        while pos < all.len {
            let len = (u32_at(all, pos) ?? break) as usize
            let rec = all.slice(pos +% 4, pos +% 4 +% len) ?? break
            pos = pos +% 4 +% len
            match json.parse_with(a, rec, o) {
                Ok(doc) => {
                    let c = canon(a, &doc)
                    doc.deinit()
                    errdefer c.deinit()
                    res.push(0)?
                    put_u32(&mut res, 0)?
                    put_u32(&mut res, c.len().truncate(u32))?
                    res.extend_from_slice(c.as_slice())?
                    c.deinit()
                },
                Err(e) => {
                    res.push(code_of(&e))?
                    put_u32(&mut res, (e.offset() ?? 4294967295).truncate(u32))?
                    put_u32(&mut res, 0)?
                },
            }
        }
    }
    env.fs().write_file(outp, res.as_slice())?
    res.deinit()
    data.deinit()
    Ok({})
}

fn perf(a: mem.Allocator, text: []u8, reps: u64) void {
    var n: u64 = 0
    var keep = List(u8).init(a)
    while n < reps {
        match json.parse(a, text) {
            Ok(doc) => {
                if n +% 1 == reps {
                    let c = canon(a, &doc)
                    keep.extend_from_slice(c.as_slice()).is_ok()
                    c.deinit()
                }
                doc.deinit()
            },
            Err(_) => {},
        }
        n = n +% 1
    }
    keep.deinit()
}

// One line: the case's name and how the parse of `text` ended.
fn report(o: &mut io.Stdout, a: mem.Allocator, name: []u8, text: []u8, opts: json.ParseOptions) io.IoError!void {
    match json.parse_with(a, text, opts) {
        Ok(doc) => {
            let n = doc.node_count()
            doc.deinit()
            fmt("{}: ok nodes={}\n", name, n).write_to(dyn io.Writer(o))?
        },
        Err(e) => {
            fmt("{}: err {} at {}\n", name, code_of(&e), e.offset() ?? 0).write_to(dyn io.Writer(o))?
        },
    }
    Ok({})
}

fn repeat(out: &mut List(u8), b: u8, n: usize) mem.AllocError!void {
    var i: usize = 0
    while i < n {
        out.push(b)?
        i = i +% 1
    }
    Ok({})
}

fn nested(a: mem.Allocator, n: usize, open: []u8, close: []u8, mid: []u8) mem.AllocError!List(u8) {
    var l = List(u8).init(a)
    errdefer l.deinit()
    var i: usize = 0
    while i < n {
        l.extend_from_slice(open)?
        i = i +% 1
    }
    l.extend_from_slice(mid)?
    i = 0
    while i < n {
        l.extend_from_slice(close)?
        i = i +% 1
    }
    Ok(l)
}

fn stress(env: &Env) !void {
    var o = env.stdout()
    let a = env.allocator()
    let d = json.ParseOptions.default()
    for n in [127usize, 128, 129] {
        let l = nested(a, n, "[", "]", "")?
        errdefer l.deinit()
    errdefer l.deinit()
        var name: []u8 = "depth"
        if n == 127 { name = "depth127" }
        if n == 128 { name = "depth128" }
        if n == 129 { name = "depth129" }
        report(&mut o, a, name, l.as_slice(), d)?
        l.deinit()
    }
    var big = json.ParseOptions.default()
    big.max_depth = 20000
    let l = nested(a, 10000, "[", "]", "")?
    errdefer l.deinit()
    report(&mut o, a, "nested10000", l.as_slice(), big)?
    l.deinit()
    let l2 = nested(a, 10000, "{\"a\":", "}", "1")?
    errdefer l2.deinit()
    report(&mut o, a, "objects10000", l2.as_slice(), big)?
    l2.deinit()
    let l3 = nested(a, 10000, "[", "]", "")?
    errdefer l3.deinit()
    report(&mut o, a, "nested10000_default", l3.as_slice(), d)?
    l3.deinit()
    var s = List(u8).init(a)
    errdefer s.deinit()
    s.push(34)?
    repeat(&mut s, 97, 1048576)?
    s.push(34)?
    report(&mut o, a, "string1MiB", s.as_slice(), d)?
    s.clear()
    s.push(91)?
    var i: usize = 0
    while i < 100000 {
        if i > 0 { s.push(44)? }
        s.push(48)?
        i = i +% 1
    }
    s.push(93)?
    report(&mut o, a, "array100000", s.as_slice(), d)?
    var few = json.ParseOptions.default()
    few.max_nodes = 5
    report(&mut o, a, "max_nodes", "[1,2,3,4,5,6]", few)?
    s.deinit()
    fmt("live allocations: {}\n", env.alloc_stats().live_allocations).write_to(dyn io.Writer(&mut o))?
    Ok({})
}
"""

# ParseError variants, by the harness's status codes.
NAMES = ["ok", "UnexpectedEnd", "UnexpectedByte", "InvalidNumber", "InvalidEscape", "InvalidUtf8", "LoneSurrogate",
         "ControlChar", "TooDeep", "TooManyNodes", "TrailingData", "OutOfMemory"]


class Harness:
    tmp = ""
    exe = ""

    @classmethod
    def build(cls, extra: tuple[str, ...] = ()) -> str:
        if cls.exe and not extra:
            return cls.exe
        if not cls.tmp:
            cls.tmp = tempfile.mkdtemp(prefix="charmi-json-")
        src = os.path.join(cls.tmp, "h.charmi")
        with open(src, "w") as fh:
            fh.write(HARNESS)
        exe = os.path.join(cls.tmp, "h" + ("".join(extra).replace("-", "").replace(" ", "") or ""))
        r = subprocess.run([*compiler.command(), "build", src, "-O2", "--leak-check", "-o", exe, *extra],
                           cwd=ROOT, capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        if not extra:
            cls.exe = exe
        return exe

    @classmethod
    def run(cls, mode: str, data: bytes, *args: str, timeout: int = 300) -> bytes:
        exe = cls.build()
        inp = os.path.join(cls.tmp, mode + ".in")
        outp = os.path.join(cls.tmp, mode + ".out")
        with open(inp, "wb") as fh:
            fh.write(data)
        p = subprocess.run(["timeout", str(timeout), exe, mode, inp, outp, *args], capture_output=True,
                           timeout=timeout + 30)
        if p.returncode != 0:
            raise AssertionError("harness exited %d: %r %r" % (p.returncode, p.stdout[-2000:], p.stderr[-2000:]))
        with open(outp, "rb") as fh:
            return fh.read()

    @classmethod
    def parse(cls, docs: list[bytes], *args: str) -> list[tuple[int, int, bytes]]:
        raw = cls.run("parse", b"".join(struct.pack("<I", len(d)) + d for d in docs), *args)
        out = []
        pos = 0
        while pos < len(raw):
            st, off, n = struct.unpack_from("<BII", raw, pos)
            pos += 9
            out.append((st, off, raw[pos:pos + n]))
            pos += n
        return out


def tearDownModule() -> None:
    if Harness.tmp:
        shutil.rmtree(Harness.tmp, ignore_errors=True)


# -- generators --------------------------------------------------------------------------

WORDS = ["", "a", "key", "value", "x y", "café", "あい", "\U0001f600", "q\"uote", "back\\slash", "tab\t", "nl\n",
         "\x01\x1f", " ", "del\x7f", "/slash", "1e5", "null"]


def make_value(rng: random.Random, depth: int):
    k = rng.randrange(8 if depth < 5 else 6)
    if k == 0:
        return None
    if k == 1:
        return rng.random() < 0.5
    if k == 2:
        return rng.choice([0, 1, -1, 7, 255, 2 ** 31, -2 ** 63, 2 ** 64 - 1, 2 ** 100, rng.randrange(-10 ** 9, 10 ** 9)])
    if k == 3:
        return rng.choice([0.0, -0.0, 0.1, 1.5, -2.5e-8, 1e21, 1e300, 5e-324, 123456.789, rng.random() * 10 ** rng.randrange(-20, 20)])
    if k == 4 or k == 5:
        return rng.choice(WORDS) + rng.choice(WORDS)
    if k == 6:
        return [make_value(rng, depth + 1) for _ in range(rng.randrange(5))]
    return {rng.choice(WORDS) + str(i): make_value(rng, depth + 1) for i in range(rng.randrange(5))}


def make_doc(rng: random.Random) -> bytes:
    v = make_value(rng, 0)
    if rng.random() < 0.7 and not isinstance(v, (list, dict)):
        v = [v]
    return json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode("utf-8")


JUNK = [b"", b" ", b"\n", b",", b":", b"[", b"]", b"{", b"}", b"\"", b"\\", b"\\u", b"\\ud800", b"\\udc00", b"0", b"-", b"1e", b".",
        b"true", b"nul", b"\x00", b"\xff", b"\xc3", b"\x7f", b"\t", b"'", b"/*", b"NaN", b"+", b"\xef\xbb\xbf"]


def mutate(rng: random.Random, doc: bytes) -> bytes:
    b = bytearray(doc)
    for _ in range(rng.randrange(1, 4)):
        k = rng.randrange(4)
        i = rng.randrange(len(b) + 1)
        if k == 0 and b:
            del b[min(i, len(b) - 1)]
        elif k == 1:
            b[i:i] = rng.choice(JUNK)
        elif k == 2 and b:
            b[min(i, len(b) - 1)] = rng.randrange(256)
        elif k == 3 and b:
            j = min(len(b), i + rng.randrange(1, 6))
            del b[i:j]
    return bytes(b)


def has_lone_surrogate(v) -> bool:
    if isinstance(v, str):
        return any(0xD800 <= ord(c) <= 0xDFFF for c in v)
    if isinstance(v, list):
        return any(has_lone_surrogate(x) for x in v)
    if isinstance(v, dict):
        return any(has_lone_surrogate(k) or has_lone_surrogate(x) for k, x in v.items())
    return False


def depth_of(v) -> int:
    best = 0
    stack = [(v, 1)]
    while stack:
        x, d = stack.pop()
        if isinstance(x, list):
            best = max(best, d)
            stack.extend((y, d + 1) for y in x)
        elif isinstance(x, dict):
            best = max(best, d)
            stack.extend((y, d + 1) for y in x.values())
    return best


def reject_constant(c: str):
    raise ValueError(c)


def py_accepts(data: bytes, max_depth: int = 128) -> bool:
    """Python's strict reading, with this parser's choices for the cases
    Python allows: a lone surrogate escape and nesting beyond 128 are
    rejected."""
    try:
        text = data.decode("utf-8")
    except UnicodeDecodeError:
        return False
    try:
        v = json.loads(text, parse_constant=reject_constant)
    except (ValueError, RecursionError):
        return False
    return not has_lone_surrogate(v) and depth_of(v) <= max_depth


def same_json(a: bytes, b: bytes) -> bool:
    kw = {"parse_float": Decimal, "parse_constant": reject_constant}
    return json.loads(a.decode("utf-8"), **kw) == json.loads(b.decode("utf-8"), **kw)


# -- tests -------------------------------------------------------------------------------

class Differential(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_python_documents_round_trip(self) -> None:
        rng = random.Random(6007)
        docs = [make_doc(rng) for _ in range(5000)]
        got = Harness.parse(docs)
        self.assertEqual(len(got), len(docs))
        for i, (d, (st, off, out)) in enumerate(zip(docs, got)):
            self.assertEqual(st, 0, "doc %d %r: %s at %d" % (i, d[:80], NAMES[st], off))
            self.assertEqual(out, d, "doc %d" % i)

    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_mutations_accepted_as_python_does(self) -> None:
        rng = random.Random(6008)
        base = [make_doc(rng) for _ in range(5000)]
        docs = [mutate(rng, d) for d in base]
        got = Harness.parse(docs)
        for i, (d, (st, off, out)) in enumerate(zip(docs, got)):
            want = py_accepts(d)
            self.assertEqual(st == 0, want, "doc %d %r: harness %s at %d, python %s" % (i, d[:120], NAMES[st], off, want))
            if want:
                self.assertTrue(same_json(d, out), "doc %d" % i)
            else:
                self.assertTrue(off == 0xFFFFFFFF or off <= len(d), "doc %d offset %d of %d" % (i, off, len(d)))

    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_floats_read_back_as_the_same_bits(self) -> None:
        rng = random.Random(6009)
        bits = []
        for _ in range(4000):
            k = rng.randrange(4)
            if k == 0:
                bits.append(rng.getrandbits(64))
            elif k == 1:
                bits.append(struct.unpack("<Q", struct.pack("<d", rng.random() * 10 ** rng.randrange(-30, 30)))[0])
            elif k == 2:
                bits.append(struct.unpack("<Q", struct.pack("<d", float(rng.randrange(-10 ** 6, 10 ** 6))))[0])
            else:
                bits.append(rng.choice([0, 1 << 63, 1, 0x7FEFFFFFFFFFFFFF, 0x0010000000000000, 0x3FF0000000000000]))
        raw = Harness.run("floats", b"".join(struct.pack("<Q", b) for b in bits))
        pos = 0
        for i, b in enumerate(bits):
            n = raw[pos]
            text = raw[pos + 1:pos + 1 + n]
            pos += 1 + n
            x = struct.unpack("<d", struct.pack("<Q", b))[0]
            if x != x or x in (float("inf"), float("-inf")):
                self.assertEqual(n, 0, "bits %x" % b)
                continue
            self.assertGreater(n, 0)
            back = struct.unpack("<Q", struct.pack("<d", float(text.decode())))[0]
            self.assertEqual(back, b, "bits %x text %r" % (b, text))


class Fuzzer(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_two_thousand_mutated_documents(self) -> None:
        rng = random.Random(6010)
        docs = []
        for _ in range(2000):
            d = make_doc(rng)
            for _ in range(rng.randrange(3)):
                d = mutate(rng, d)
            docs.append(d)
        docs.append(bytes(rng.getrandbits(8) for _ in range(300)))
        got = Harness.parse(docs, "16")
        self.assertEqual(len(got), len(docs))
        accepted = 0
        for d, (st, off, out) in zip(docs, got):
            self.assertEqual(st == 0, py_accepts(d, 16), "%r: %s at %d" % (d[:120], NAMES[st], off))
            accepted += st == 0
        self.assertGreater(accepted, 100)
        self.assertLess(accepted, len(docs))


class Truncation(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_every_prefix_of_a_2_kib_document(self) -> None:
        rng = random.Random(6011)
        v = {"items": [make_value(rng, 1) for _ in range(60)], "text": "café \U0001f600 \\ \"q\" \n"}
        doc = json.dumps(v, ensure_ascii=rng.random() < 0.5, separators=(",", ":")).encode("utf-8")
        while len(doc) < 2048:
            v["items"].append(make_value(rng, 1))
            doc = json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        doc = doc[:4096]
        v = json.loads(json.dumps(v)) if len(doc) < 4096 else v
        doc = json.dumps(v, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        prefixes = [doc[:k] for k in range(len(doc))]
        got = Harness.parse(prefixes)
        self.assertEqual(len(got), len(prefixes))
        for k, (st, off, _) in enumerate(got):
            self.assertNotEqual(st, 0, "prefix %d parsed" % k)
            p = prefixes[k]
            if NAMES[st] == "UnexpectedEnd":
                self.assertEqual(off, k, "prefix %d" % k)
            else:
                # cut inside a multi-byte character: the lead byte
                self.assertEqual(NAMES[st], "InvalidUtf8", "prefix %d: %s" % (k, NAMES[st]))
                self.assertGreaterEqual(off, k - 3)
                self.assertLess(off, k)
            self.assertFalse(py_accepts(p))


class Limits(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_stress_cases(self) -> None:
        exe = Harness.build()
        outp = os.path.join(Harness.tmp, "stress.out")
        p = subprocess.run(["timeout", "300", exe, "stress", outp], capture_output=True, text=True, timeout=330)
        self.assertEqual(p.returncode, 0, p.stdout + p.stderr)
        lines = dict(l.split(": ", 1) for l in p.stdout.strip().splitlines())
        self.assertEqual(lines["depth127"], "ok nodes=127")
        # 128 nested arrays are closed again, so they are accepted
        self.assertEqual(lines["depth128"], "ok nodes=128")
        self.assertEqual(lines["depth129"], "err 8 at 128")
        self.assertEqual(lines["nested10000"], "ok nodes=10000")
        self.assertEqual(lines["objects10000"], "ok nodes=%d" % (10000 * 2 + 1))
        self.assertEqual(lines["nested10000_default"], "err 8 at 128")
        self.assertEqual(lines["string1MiB"], "ok nodes=1")
        self.assertEqual(lines["array100000"], "ok nodes=100001")
        self.assertEqual(lines["max_nodes"], "err 9 at 9")
        self.assertEqual(lines["live allocations"], "0")

    @gap("compiler/src/cli/TODO.md", "`--main-stack SIZE`")
    def test_nesting_needs_no_stack(self) -> None:
        """The iterative parser's frame bound does not depend on the nesting:
        the harness builds with a 64 KiB main stack (P0202 would reject it
        otherwise)."""
        exe = Harness.build(("--main-stack", "64K"))
        self.assertTrue(os.path.exists(exe))


class Corpus(unittest.TestCase):
    def test_committed_corpus_is_current_and_python_agrees(self) -> None:
        import gen_json_suite as g
        blob, text = g.render()
        with open(os.path.join(ROOT, "tests", "run", "json_suite", "cases.bin"), "rb") as fh:
            self.assertEqual(fh.read(), blob)
        with open(os.path.join(ROOT, "tests", "run", "json_suite", "cases.txt")) as fh:
            self.assertEqual(fh.read(), text)
        self.assertGreaterEqual(len(g.CASES), 150)
        for name, data in g.CASES:
            if name.startswith(("y_", "n_")):
                self.assertEqual(py_accepts(data), g.verdict(name) == 1, name)

    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    def test_corpus_verdicts_in_the_harness(self) -> None:
        import gen_json_suite as g
        got = Harness.parse([d for _, d in g.CASES])
        for (name, _), (st, _, _) in zip(g.CASES, got):
            self.assertEqual(st == 0, g.verdict(name) == 1, name)


# Measured 55.1 and 68.1 (about 50 MB/s at -O2) plus 10%.
PARSE_INSTR_PER_BYTE = 60.0
WRITE_INSTR_PER_BYTE = 75.0


class Performance(unittest.TestCase):
    @gap("compiler/src/sema/TODO.md", "std.json `Formatted.write_to` (false T0101)")
    @performance
    def test_parse_and_write_throughput(self) -> None:
        rng = random.Random(6012)
        rec = {"id": 123456, "name": "café value", "tags": ["alpha", "beta", "gamma"], "x": 3.14159, "ok": True,
               "nested": {"a": [1, 2, 3, 4, 5], "b": None, "c": "text with \"escapes\" and \\ slashes\n"}}
        items = []
        total = 0
        while total < 8 * 1024 * 1024:
            r = dict(rec)
            r["id"] = rng.randrange(10 ** 9)
            items.append(r)
            total += 200
        data = json.dumps(items, ensure_ascii=False, separators=(",", ":")).encode("utf-8")
        exe = Harness.build()
        inp = os.path.join(Harness.tmp, "perf.in")
        with open(inp, "wb") as fh:
            fh.write(data)
        def instructions(reps: int) -> int:
            _, n = instructions_of([exe, "perf", inp, str(reps)], check=True, capture_output=True, timeout=1800)
            return n

        # Instructions executed, not seconds: the same on every run and machine load.
        base, one, five = instructions(0), instructions(1), instructions(5)
        parse_n = (five - one) // 4
        write_n = one - base - parse_n
        parse_per_byte = parse_n / len(data)
        write_per_byte = write_n / len(data)
        _, cpu = run_cpu([exe, "perf", inp, "5"], check=True, capture_output=True)  # information only
        print("json parse: %.1f instr/byte, write: %.1f instr/byte over %d bytes (%.2f s CPU for 5 reps)"
              % (parse_per_byte, write_per_byte, len(data), cpu), file=sys.stderr)
        self.assertLess(parse_per_byte, PARSE_INSTR_PER_BYTE)
        self.assertLess(write_per_byte, WRITE_INSTR_PER_BYTE)


class ImportCost(unittest.TestCase):
    @performance
    def test_import_adds_under_three_seconds_to_check(self) -> None:
        import resource
        tmp = tempfile.mkdtemp(prefix="charmi-json-hello-")
        try:
            cpu = {}
            for name, text in (("plain", "pub fn main() i32 { 0 }\n"), ("json", "import std.json\npub fn main() i32 { 0 }\n")):
                src = os.path.join(tmp, name + ".charmi")
                with open(src, "w") as fh:
                    fh.write(text)
                best = 1e9
                for _ in range(2):
                    before = resource.getrusage(resource.RUSAGE_CHILDREN)
                    r = subprocess.run([*compiler.command(), "check", src], cwd=ROOT, capture_output=True,
                                       text=True, timeout=300)
                    after = resource.getrusage(resource.RUSAGE_CHILDREN)
                    self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
                    best = min(best, (after.ru_utime + after.ru_stime) - (before.ru_utime + before.ru_stime))
                cpu[name] = best
            print("check of hello: %.2fs, with import std.json: %.2fs" % (cpu["plain"], cpu["json"]), file=sys.stderr)
            self.assertLess(cpu["json"] - cpu["plain"], 3.0)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


class Source(unittest.TestCase):
    FILES = ["std/json.charmi", "std/json/write.charmi", "std/json/derive.charmi"]

    def test_no_extern_and_every_pub_item_documented(self) -> None:
        for f in self.FILES:
            with open(os.path.join(ROOT, f)) as fh:
                lines = fh.read().splitlines()
            for i, l in enumerate(lines):
                self.assertNotIn("extern", l.split("//")[0], f)
                if re.match(r"\s*pub (const|fn|unsafe fn) ", l) and "DISPOSABLE" not in l:
                    j = i - 1
                    while j >= 0 and lines[j].strip().startswith("@"):
                        j -= 1
                    self.assertTrue(lines[j].strip().startswith("///"), "%s:%d undocumented: %s" % (f, i + 1, l.strip()))

    def test_unsafe_only_comptime_string_building(self) -> None:
        with open(os.path.join(ROOT, "std/json/derive.charmi")) as fh:
            src = fh.read()
        n = len(re.findall(r"\bunsafe\b", src.replace("//", "\n//")))
        self.assertLessEqual(n, 14)  # comptime string building + the erased decode root
        for f in ("std/json.charmi", "std/json/write.charmi"):
            with open(os.path.join(ROOT, f)) as fh:
                # std/json.charmi has exactly one: the `json.decode` expansion calling
                # the `unsafe fn derive.run`.
                code = re.sub(r"//.*", "", fh.read()).replace("unsafe { derive.run(", "(")
                self.assertNotRegex(code, r"\bunsafe\b", f)


if __name__ == "__main__":
    unittest.main()
