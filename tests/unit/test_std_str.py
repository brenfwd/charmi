"""Phase 5e: std.str (decisions D-247..D-249).

* std/str has no `extern` and no `printf`; its only `unsafe` blocks are
  the float bit casts and std.str.format's comptime cell writes, each with
  a `// SAFETY:` comment; every `pub` item has a `///` doc comment.
* std.str.utf8 against Python's `bytes.decode("utf-8")` and a reference
  classifier of the error kind and offset (written here from Unicode 3.9,
  table 3-7): every 1- and 2-byte input, every 3- and 4-byte input with
  lead E0..F4 and continuation bytes drawn from the boundary values,
  100,000 seeded random strings, and Markus Kuhn's
  stress-test style edge cases; the lossy decoding against
  `decode("utf-8", "replace")` (which substitutes maximal subparts too).
* std.str.num / std.str.parse integers against Python's `format` / `int`.
* std.str.num floats against Python (D-251): seeded random `f64` bit
  patterns plus subnormal, boundary and power-of-ten cases give shortest
  text that `float()` maps back to the same bits with `repr`'s digits,
  `.Nf` / `.Ne` text equal to `format(x, ".Nf")` / `".Ne"`, and
  `parse_f64` of the shortest text gives the bits back; `parse_f64` /
  `parse_f32` against `float()` and an exact f32 rounding on halfway
  cases, extremes, 800- and 1,000-digit mantissas and random decimals.
"""

from __future__ import annotations

import os
import random
import shutil
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
STR_FILES = ["std/str.charmi", "std/str/utf8.charmi", "std/str/num.charmi", "std/str/parse.charmi",
             "std/str/format.charmi"]

KINDS = {"ok": 0, "lead": 1, "cont": 2, "overlong": 3, "surrogate": 4, "large": 5, "trunc": 6}


def classify(b: bytes) -> tuple[int, int]:
    """(kind, offset) of the first error in ``b``, (0, 0) for UTF-8."""
    i = 0
    n = len(b)
    while i < n:
        b0 = b[i]
        if b0 < 0x80:
            i += 1
            continue
        if 0xC2 <= b0 <= 0xDF:
            need, lo, hi = 2, 0x80, 0xBF
        elif 0xE0 <= b0 <= 0xEF:
            need, lo, hi = 3, (0xA0 if b0 == 0xE0 else 0x80), (0x9F if b0 == 0xED else 0xBF)
        elif 0xF0 <= b0 <= 0xF4:
            need, lo, hi = 4, (0x90 if b0 == 0xF0 else 0x80), (0x8F if b0 == 0xF4 else 0xBF)
        else:
            return (KINDS["lead"], i)
        for k in range(1, need):
            if i + k >= n:
                return (KINDS["trunc"], i)
            x = b[i + k]
            if x & 0xC0 != 0x80:
                return (KINDS["cont"], i)
            if k == 1 and x < lo:
                return (KINDS["overlong"], i)
            if k == 1 and x > hi:
                return (KINDS["surrogate"] if b0 == 0xED else KINDS["large"], i)
        i += need
    return (0, 0)


PROGRAM = """
import std.str.utf8
import std.str.utf8.Utf8Error
import std.str.utf8.Piece

extern "c" { fn printf(fmt: *u8, ...) i32 }

const DATA = @embed_file("data.bin")
const LENS = @embed_file("lens.bin")

fn code(b: []u8) (u32, usize) {
    match utf8.validate(b) {
        Ok(_) => (0, 0),
        Err(Utf8Error.InvalidLead(i)) => (1, i),
        Err(Utf8Error.InvalidContinuation(i)) => (2, i),
        Err(Utf8Error.Overlong(i)) => (3, i),
        Err(Utf8Error.Surrogate(i)) => (4, i),
        Err(Utf8Error.TooLarge(i)) => (5, i),
        Err(Utf8Error.Truncated(i)) => (6, i),
    }
}

pub fn main() i32 {
    let data: []u8 = DATA
    let lens: []u8 = LENS
    var at: usize = 0
    for l in lens {
        let n = l as usize
        let b = data.slice(at, at +% n) ?? return 1
        at = at +% n
        let (k, off) = code(b)
        var reps: usize = 0
        var valid: usize = 0
        for p in utf8.lossy(b) {
            match p {
                Piece.Valid(v) => { valid = valid +% v.len },
                Piece.Replacement => { reps = reps +% 1 },
            }
        }
        unsafe { printf("%u %zu %zu %zu\\n".ptr, k, off, reps, valid) }
    }
    0
}
"""


def corpus() -> list[bytes]:
    out: list[bytes] = [b""]
    for a in range(256):
        out.append(bytes([a]))
    bounds = [0x00, 0x41, 0x7F, 0x80, 0x8F, 0x90, 0x9F, 0xA0, 0xBF, 0xC0, 0xFF]
    for a in range(256):
        for b in range(256):
            out.append(bytes([a, b]))
    for a in range(0xE0, 0xF5):
        for b in bounds:
            for c in bounds:
                out.append(bytes([a, b, c]))
                if a >= 0xF0:
                    for d in (0x80, 0xBF, 0x41):
                        out.append(bytes([a, b, c, d]))
    # Kuhn-style edge cases: boundaries, overlongs, surrogates, the
    # largest scalars, and sequences cut short.
    for s in ["\u0000", "\u0080", "߿", "ࠀ", "￿", "\U00010000", "\U0010ffff", "퟿", "",
              "�"]:
        out.append(s.encode("utf-8"))
    for s in [b"\xc0\xaf", b"\xe0\x80\xaf", b"\xf0\x80\x80\xaf", b"\xed\xa0\x80\xed\xb0\x80", b"\xf4\x90\x80\x80",
              b"\xf8\x88\x80\x80\x80", b"\xfe\xff", b"\xe2\x82", b"a\xf0\x9f\x98", b"\xf0\x9f\x98\x80\xff"]:
        out.append(s)
    rnd = random.Random(5)
    pool = [0x41, 0x7F, 0x80, 0xBF, 0xC2, 0xDF, 0xE0, 0xED, 0xEF, 0xF0, 0xF4, 0xF5, 0xFF, 0xA0, 0x90]
    for _ in range(100000):
        n = rnd.randrange(1, 12)
        if rnd.random() < 0.5:
            out.append(bytes(rnd.choice(pool) for _ in range(n)))
        else:
            chars = "".join(chr(rnd.choice([rnd.randrange(0x20, 0x7F), rnd.randrange(0x80, 0x800),
                                            rnd.randrange(0x800, 0xD800), rnd.randrange(0x10000, 0x110000)]))
                            for _ in range(n // 3 + 1))
            out.append(chars.encode("utf-8")[:255])
    return out


class StdStrSource(unittest.TestCase):
    def test_no_extern_printf_or_unsafe(self) -> None:
        # The only `unsafe` blocks: the float bit casts of std.str.num and
        # std.str.parse, and std.str.format's writes into comptime-only
        # `@comptime_alloc` cells (decisions D-251, D-252, D-253).
        for rel in STR_FILES:
            with open(os.path.join(ROOT, rel)) as fh:
                lines = fh.read().splitlines()
            for n, line in enumerate(lines):
                code = line.split("//")[0]
                for word in ("extern", "printf"):
                    self.assertNotIn(word, code, "%s:%d uses `%s`" % (rel, n + 1, word))
                if "unsafe" in code:
                    ok = False
                    if rel in ("std/str/num.charmi", "std/str/parse.charmi") and "@bit_cast(" in code:
                        ok = True
                    if rel == "std/str/format.charmi" and (".add(" in code and "unsafe { *" in code):
                        ok = True
                    self.assertTrue(ok, "%s:%d uses `unsafe`: %s" % (rel, n + 1, line.strip()))
                    self.assertIn("SAFETY", line + (lines[n - 1] if n > 0 else "") + (lines[n - 2] if n > 1 else ""),
                                  "%s:%d: an `unsafe` block without a `// SAFETY:` comment" % (rel, n + 1))

    def test_every_pub_item_has_a_doc_comment(self) -> None:
        for rel in STR_FILES:
            with open(os.path.join(ROOT, rel)) as fh:
                lines = fh.read().splitlines()
            prev = ""
            for n, line in enumerate(lines):
                s = line.strip()
                if (s.startswith("pub fn ") or s.startswith("pub const ")) and not prev.startswith("///"):
                    self.fail("%s:%d: `pub` item without a `///` doc comment: %s" % (rel, n + 1, s))
                if s != "":
                    prev = s


class Utf8Differential(unittest.TestCase):
    def test_against_python(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-5e-")
        try:
            inputs = corpus()
            with open(os.path.join(tmp, "data.bin"), "wb") as fh:
                fh.write(b"".join(inputs))
            with open(os.path.join(tmp, "lens.bin"), "wb") as fh:
                fh.write(bytes(len(x) for x in inputs))
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write(PROGRAM)
            exe = os.path.join(tmp, "prog")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([exe], capture_output=True, text=True, timeout=120)
            self.assertEqual(p.returncode, 0, p.stderr)
            lines = p.stdout.splitlines()
            self.assertEqual(len(lines), len(inputs))
            for b, line in zip(inputs, lines):
                k, off, reps, valid = (int(x) for x in line.split())
                try:
                    b.decode("utf-8")
                    py_ok = True
                except UnicodeDecodeError as e:
                    py_ok = False
                    self.assertEqual(off, e.start, repr(b))
                self.assertEqual(k == 0, py_ok, repr(b))
                self.assertEqual((k, off), classify(b), repr(b))
                lossy = b.decode("utf-8", "replace")
                self.assertEqual(reps, lossy.count("�") - b.decode("utf-8", "ignore").count("�"), repr(b))
                self.assertEqual(valid, len(b.decode("utf-8", "ignore").encode("utf-8")), repr(b))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


INT_PROGRAM = """
import std.str

extern "c" { fn printf(fmt: *u8, ...) i32 }

fn put(b: []u8) void { unsafe { printf("%.*s\\n".ptr, b.len.truncate(i32), b.ptr) } }

pub fn main() i32 {
    var b: [str.INT_BUF]u8 = [0u8] ** 129
@BODY@
    0
}
"""


class IntDifferential(unittest.TestCase):
    def test_fmt_and_parse(self) -> None:
        types = [("i8", 8, True), ("u8", 8, False), ("i16", 16, True), ("u32", 32, False), ("i64", 64, True),
                 ("u64", 64, False), ("i128", 128, True), ("u128", 128, False)]
        rnd = random.Random(55)
        body: list[str] = []
        expect: list[str] = []
        for name, bits, signed in types:
            lo = -(1 << (bits - 1)) if signed else 0
            hi = (1 << (bits - 1)) - 1 if signed else (1 << bits) - 1
            vals = [lo, hi, 0, 1] + ([-1] if signed else []) + [rnd.randint(lo, hi) for _ in range(3)]
            for v in vals:
                for radix in (2, 8, 10, 16, 36):
                    lit = name + ".MIN" if v == lo and signed else str(v) + name
                    body.append("    put(str.fmt_int(%s, &mut b, %s, %d, false))" % (name, lit, radix))
                    expect.append(to_base(v, radix))
                    text = to_base(v, radix)
                    body.append("    put(if (str.parse_t(%s, \"%s\", %d) ?? 0) == %s { \"y\" } else { \"n\" })"
                                % (name, text.upper(), radix, lit))
                    expect.append("y")
        prog = INT_PROGRAM.replace("@BODY@", "\n".join(body))
        tmp = tempfile.mkdtemp(prefix="charmi-5e-")
        try:
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write(prog)
            r = subprocess.run([sys.executable, "-m", "charmi0", "run", path], cwd=ROOT, capture_output=True,
                               text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            self.assertEqual(r.stdout.splitlines(), expect)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


FLOAT_PROGRAM = """
import std.str

extern "c" { fn printf(fmt: *u8, ...) i32 }

const DATA = @embed_file("f.bin")

fn word(b: []u8, i: usize) u64 {
    var v: u64 = 0
    var k: usize = 0
    while k < 8 {
        v = v.shl_wrapping(8) | (*(b.get(i +% k) ?? return v) as u64)
        k = k +% 1
    }
    v
}

fn put(b: []u8) void { unsafe { printf("%.*s|".ptr, b.len.truncate(i32), b.ptr) } }

pub fn main() i32 {
    let data: []u8 = DATA
    var i: usize = 0
    while i +% 10 <= data.len {
        let bits = word(data, i)
        let nf = (*(data.get(i +% 8) ?? return 1) % 65) as u32
        let ne = (*(data.get(i +% 9) ?? return 1) % 65) as u32
        i = i +% 10
        // SAFETY: every u64 bit pattern is an f64.
        let x = unsafe { @bit_cast(f64, bits) }
        var a: [str.F64_BUF]u8 = [0u8] ** 32
        let short = str.fmt_f64(&mut a, x)
        put(short)
        var b: [str.F64_FIXED_BUF]u8 = [0u8] ** 384
        put(str.fmt_f64_fixed(&mut b, x, nf))
        var c: [str.F64_FIXED_BUF]u8 = [0u8] ** 384
        put(str.fmt_f64_exp(&mut c, x, ne))
        let back = str.parse_f64(short) ?? 0.0
        // SAFETY: as above.
        let bb = unsafe { @bit_cast(u64, back) }
        unsafe { printf("%016llx\\n".ptr, bb) }
    }
    0
}
"""

PARSE_PROGRAM = """
import std.str

extern "c" { fn printf(fmt: *u8, ...) i32 }

const DATA = @embed_file("p.txt")

pub fn main() i32 {
    let data: []u8 = DATA
    var start: usize = 0
    var i: usize = 0
    while i < data.len {
        if *(data.get(i) ?? return 1) == 10 {
            let s = data.slice(start, i) ?? return 1
            match str.parse_f64(s) {
                // SAFETY: every f64 bit pattern is a u64.
                Some(x) => unsafe { printf("%016llx ".ptr, @bit_cast(u64, x)) },
                None => unsafe { printf("none ".ptr) },
            }
            match str.parse_f32(s) {
                // SAFETY: every f32 bit pattern is a u32.
                Some(x) => unsafe { printf("%08x\\n".ptr, @bit_cast(u32, x)) },
                None => unsafe { printf("none\\n".ptr) },
            }
            start = i +% 1
        }
        i = i +% 1
    }
    0
}
"""


def f32_bits(v: float) -> int:
    import struct
    return struct.unpack("<I", struct.pack("<f", v))[0]


def float_values(count: int) -> list[int]:
    import struct
    rnd = random.Random(77)
    out: list[int] = []
    special = [0.0, -0.0, 1.0, 0.1, 0.5, 2.5, 1e23, 5e-324, 2.2250738585072014e-308, 2.2250738585072011e-308,
               1.7976931348623157e308, 9007199254740993.0, 123456.789, 1e21, 1e-5, 1e-6, 1e20, 0.3, 100.0]
    for k in range(-30, 31):
        special.append(10.0 ** k)
    for v in special:
        out.append(struct.unpack("<Q", struct.pack("<d", v))[0])
    for e in (0, 1, 2, 0x7FE, 0x433, 0x3FF):
        out.append(e << 52)
        out.append((e << 52) | ((1 << 52) - 1))
    while len(out) < count:
        r = rnd.random()
        if r < 0.6:
            b = rnd.getrandbits(64)
        elif r < 0.8:
            b = rnd.getrandbits(52)  # subnormal
        else:
            b = (rnd.randrange(0x3C0, 0x440) << 52) | rnd.getrandbits(52)
        if (b >> 52) & 0x7FF == 0x7FF:
            continue
        out.append(b)
    return out


def shortest_digits(text: str) -> tuple[str, int]:
    """(significant digits, decimal exponent) of a float's text."""
    t = text.lstrip("-")
    mant, _, exp = t.lower().partition("e")
    e = int(exp) if exp else 0
    ip, _, fp = mant.partition(".")
    digits = (ip + fp).lstrip("0")
    lead = len(ip) - (len(ip + fp) - len((ip + fp).lstrip("0")))
    digits = digits.rstrip("0") or "0"
    return digits, e + lead


class FloatDifferential(unittest.TestCase):
    COUNT = 100000

    def test_fmt_against_python(self) -> None:
        import struct
        vals = float_values(self.COUNT)
        rnd = random.Random(78)
        precs: list[tuple[int, int]] = []
        data = bytearray()
        for b in vals:
            nf = rnd.randrange(0, 18) if rnd.random() < 0.9 else rnd.randrange(18, 65)
            ne = rnd.randrange(0, 18) if rnd.random() < 0.9 else rnd.randrange(18, 65)
            precs.append((nf, ne))
            data += b.to_bytes(8, "big") + bytes([nf, ne])
        tmp = tempfile.mkdtemp(prefix="charmi-5e-")
        try:
            with open(os.path.join(tmp, "f.bin"), "wb") as fh:
                fh.write(bytes(data))
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write(FLOAT_PROGRAM)
            exe = os.path.join(tmp, "prog")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([exe], capture_output=True, text=True, timeout=300)
            self.assertEqual(p.returncode, 0, p.stderr)
            lines = p.stdout.splitlines()
            self.assertEqual(len(lines), len(vals))
            for b, (nf, ne), line in zip(vals, precs, lines):
                x = struct.unpack("<d", struct.pack("<Q", b))[0]
                short, fixed, exp, back = line.split("|")
                self.assertEqual(struct.unpack("<Q", struct.pack("<d", float(short)))[0], b, (x, short))
                self.assertEqual(shortest_digits(short), shortest_digits(repr(x)), (repr(x), short))
                self.assertEqual(fixed, format(x, ".%df" % nf), (repr(x), nf))
                self.assertEqual(exp, format(x, ".%de" % ne), (repr(x), ne))
                self.assertEqual(int(back, 16), b, (repr(x), short, "parse_f64 round trip"))
        finally:
            shutil.rmtree(tmp, ignore_errors=True)

    def test_parse_against_python(self) -> None:
        import struct
        rnd = random.Random(79)
        cases = ["0", "-0", "1", "0.1", ".5", "5.", "1e23", "9007199254740993", "5e-324", "2.4703282292062328e-324",
                 "2.4703282292062327e-324", "2.2250738585072011e-308", "2.2250738585072012e-308",
                 "1.7976931348623157e308", "1.7976931348623158e308", "1.7976931348623159e308", "1e309", "-1e309",
                 "1e-400", "1e999999999999", "1e-999999999999", "inf", "-Infinity", "nan", "NaN", "+inf",
                 "0.000000000000000000000000000000000001", "1" + "0" * 400, "1" * 800, "1" * 1000,
                 "0." + "0" * 300 + "1", "3.4028235e38", "3.4028236e38", "1.17549435e-38", "1.4e-45", "7e-46",
                 "0.1e-0", "1E5", "1e+5", "123.456e-7"]
        # Halfway cases: midpoints between adjacent doubles, written exactly.
        from decimal import Decimal, getcontext
        getcontext().prec = 1200
        getcontext().Emax = 10 ** 15
        getcontext().Emin = -(10 ** 15)
        for _ in range(40):
            b = rnd.getrandbits(62)
            lo = struct.unpack("<d", struct.pack("<Q", b))[0]
            hi = struct.unpack("<d", struct.pack("<Q", b + 1))[0]
            mid = (Decimal(lo) + Decimal(hi)) / 2
            cases.append(format(mid, "f") if abs(mid) > Decimal("1e-30") else format(mid, "e"))
        for _ in range(3000):
            n = rnd.randrange(1, 25)
            digits = "".join(rnd.choice("0123456789") for _ in range(n))
            k = rnd.randrange(0, n + 1)
            text = digits[:k] + "." + digits[k:] if rnd.random() < 0.7 else digits
            if rnd.random() < 0.5:
                text += "e" + str(rnd.randrange(-340, 320))
            if rnd.random() < 0.3:
                text = "-" + text
            cases.append(text)
        rejects = ["", ".", "-", "+", "e5", "1e", "1e+", "1.2.3", " 1", "1 ", "0x10", "1_0", "--1", "1e5.5", "in",
                   "infinit", "nana", "1,5"]
        all_cases = cases + rejects
        tmp = tempfile.mkdtemp(prefix="charmi-5e-")
        try:
            with open(os.path.join(tmp, "p.txt"), "w") as fh:
                fh.write("".join(c + "\n" for c in all_cases))
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write(PARSE_PROGRAM)
            exe = os.path.join(tmp, "prog")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            p = subprocess.run([exe], capture_output=True, text=True, timeout=300)
            self.assertEqual(p.returncode, 0, p.stderr)
            lines = p.stdout.splitlines()
            self.assertEqual(len(lines), len(all_cases))
            for c, line in zip(all_cases, lines):
                got64, got32 = line.split()
                if c in rejects:
                    self.assertEqual((got64, got32), ("none", "none"), c)
                    continue
                v = float(c)
                want = struct.unpack("<Q", struct.pack("<d", v))[0]
                if v != v:
                    self.assertEqual(int(got64, 16) & 0x7FF8000000000000, 0x7FF8000000000000, c)
                    continue
                self.assertEqual(int(got64, 16), want, c)
                # f32: rounded once from the exact decimal value.
                exact = Decimal(c) if "inf" not in c.lower() else None
                if exact is not None:
                    self.assertEqual(int(got32, 16), f32_nearest(exact), c)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def f32_nearest(x) -> int:
    """The bits of the f32 nearest to the Decimal ``x`` (half to even)."""
    import struct
    from decimal import Decimal
    neg = x < 0 or (x == 0 and str(x).startswith("-"))
    a = abs(x)
    sign = 0x80000000 if neg else 0
    if a == 0:
        return sign
    lo, hi = 0, 0x7F800000  # binary search over positive f32 bit patterns
    while lo < hi:
        mid = (lo + hi + 1) // 2
        if Decimal(struct.unpack("<f", struct.pack("<I", mid))[0]) <= a:
            lo = mid
        else:
            hi = mid - 1
    below = lo
    vb = Decimal(struct.unpack("<f", struct.pack("<I", below))[0])
    if below == 0x7F800000:
        return sign | below
    above = below + 1
    if above >= 0x7F800000:
        # Beyond the largest finite f32: inf once at or past the halfway point to 2^128.
        top = Decimal(2) ** 128
        return sign | (0x7F800000 if a >= (vb + top) / 2 else below)
    va = Decimal(struct.unpack("<f", struct.pack("<I", above))[0])
    if a == vb:
        return sign | below
    d1 = a - vb
    d2 = va - a
    if d1 < d2 or (d1 == d2 and below % 2 == 0):
        return sign | below
    return sign | above


STACK_PROGRAM = """
import std.str
import std.str.Str
import std.str.String
import std.str.StrBuf
import std.str.fmt
import std.str.utf8
import std.io
import std.heap

const Point = struct { pub x: i32, pub y: f64 }

fn texts(fb: &heap.FixedBuffer) !usize {
    var s = String.from(fb.allocator(), Str.lit("h\\u{e9}llo"))?
    let r = more(&mut s)
    let n = s.len()
    s.deinit()
    r?
    Ok(n)
}

fn more(s: &mut String) !void {
    s.push_char(0x1F600)?
    s.push_str(Str.lit(" w"))?
    let t = s.clone()?
    let same = t.eq(s)
    t.deinit()
    if not same { return Ok({}) }
    fmt("{} {:>8.3} {:?} {:x} {:e}", .{"abc", 2.5, Point { x: 1, y: 0.5 }, 255, 1.5e300}).append_to(s)?
    let _ = s.pop()
    let _ = s.truncate(1)
    Ok({})
}

pub fn main() i32 {
    var b20: [20]u8 = [0u8] ** 20
    var bi: [str.INT_BUF]u8 = [0u8] ** 129
    var bf: [str.F64_BUF]u8 = [0u8] ** 32
    var bx: [str.F64_FIXED_BUF]u8 = [0u8] ** 384
    var by: [str.F64_FIXED_BUF]u8 = [0u8] ** 384
    var n = str.fmt_u64(&mut b20, 7).len +% str.fmt_int(i128, &mut bi, -5, 16, false).len
    n = n +% str.fmt_f64(&mut bf, 0.1).len +% str.fmt_f64_fixed(&mut bx, 1e300, 64).len
    n = n +% str.fmt_f64_exp(&mut by, 5e-324, 64).len
    n = n +% ((str.parse_f64("2.2250738585072011e-308") ?? 0.0) > 0.0) as usize
    n = n +% ((str.parse_f32("1e-45") ?? 0.0f32) > 0.0f32) as usize
    n = n +% ((str.parse_int("-12", 10) ?? 0) == -12) as usize
    let v = Str.lit(" a\\u{4e16} b ").trim()
    n = n +% v.char_count() +% v.utf16_len() +% (utf8.validate("ok").is_ok()) as usize
    for c in v.chars() { n = n +% (c as usize) % 3 }
    var sb = StrBuf(32).new()
    let _ = fmt("{}|{:^6}", .{n, "x"}).write_to(dyn io.Writer(&mut sb))
    n = n +% sb.as_str().len()
    // A FixedBuffer (no OS call, whose `extern` stack would be the default
    // budget of D-130's unknown callee).
    var mem_buf: [4096]u8 = [0u8] ** 4096
    var fb = heap.FixedBuffer.init(&mut mem_buf)
    n = n +% match texts(&fb) { Ok(k) => k, Err(_) => 0 }
    (n % 2).truncate(i32)
}
"""


class StackBound(unittest.TestCase):
    def test_std_str_fits_a_64k_main_stack(self) -> None:
        # P007 (spec 5.5): a program calling the std.str functions -- the
        # float formatting and parsing with their exact decimals, fmt's
        # writers, String growth over a FixedBuffer -- is proven to fit a
        # 64 KiB main stack.
        tmp = tempfile.mkdtemp(prefix="charmi-5e-")
        try:
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write(STACK_PROGRAM)
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", os.path.join(tmp, "p"),
                                "--main-stack", "64K"], cwd=ROOT, capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


def to_base(v: int, radix: int) -> str:
    digits = "0123456789abcdefghijklmnopqrstuvwxyz"
    if v == 0:
        return "0"
    neg = v < 0
    v = abs(v)
    out = ""
    while v:
        out = digits[v % radix] + out
        v //= radix
    return ("-" if neg else "") + out


if __name__ == "__main__":
    unittest.main()
