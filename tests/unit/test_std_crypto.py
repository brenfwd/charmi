"""Phase 6f: std.crypto (decisions D-368..D-374).

* Signatures: the hand-written ``extern "c"`` block of
  std/crypto/openssl.charmi against the host's real OpenSSL headers,
  through ``charmi0 bindgen`` (skipped without libclang), and its
  constants against the headers' ``#define``s (a small C file compiled
  with ``cc``).
* Differential: one harness program (built once, ``-O2 --leak-check``)
  reads records and runs AES-128-CFB8 (streamed in varying chunks, both
  in place and not) and AES-256-GCM seal / open on them; the results are
  compared with a pure-Python AES / CFB8 / GCM written here from FIPS 197
  and SP 800-38A / 38D, an oracle independent of OpenSSL.  PT lengths 0,
  16 and 51 bytes (0, 128, 408 bits) by AAD lengths 0, 16 and 90 bytes
  (0, 128, 720 bits), as gcmEncryptExtIV256.rsp groups them, plus random
  lengths; tampered tags, ciphertexts and AAD give `AuthFailed` and an
  all-zero output.
* RSA: the same harness generates a key, exports its DER public key,
  encrypts and decrypts; the DER is parsed by the ``openssl`` CLI when it
  is installed (a skip line otherwise); the DER truncated at every byte
  and corrupted bytes parse to an `Err`, never a crash.
* IR: at -O2, ``ct.eq``'s loop has no conditional branch on loaded data,
  and a ``ct.zero`` right before a ``free`` survives.
* Source: ``unsafe`` in std/crypto only in random.charmi (none today) and
  in functions calling OpenSSL, each with a ``// SAFETY:`` comment;
  std.crypto.random and std.crypto.ct link nothing.
"""

from __future__ import annotations

import os
import random
import re
import shutil
import struct
import subprocess
import sys
import tempfile
import unittest

ROOT = os.path.dirname(os.path.dirname(os.path.dirname(os.path.abspath(__file__))))
if ROOT not in sys.path:
    sys.path.insert(0, ROOT)

from charmi0 import codegen  # noqa: E402

CRYPTO_DIR = os.path.join(ROOT, "std", "crypto")

# -- a pure-Python AES (FIPS 197), CFB8 (SP 800-38A) and GCM (SP 800-38D) ------


def _xtime(a: int) -> int:
    a <<= 1
    if a & 0x100:
        a ^= 0x11B
    return a & 0xFF


def _gmul(a: int, b: int) -> int:
    r = 0
    while b:
        if b & 1:
            r ^= a
        a = _xtime(a)
        b >>= 1
    return r


def _sbox() -> list[int]:
    inv = [0] * 256
    for x in range(1, 256):
        for y in range(1, 256):
            if _gmul(x, y) == 1:
                inv[x] = y
                break
    box = []
    for x in range(256):
        b = inv[x]
        s = b
        for k in range(1, 5):
            s ^= ((b << k) | (b >> (8 - k))) & 0xFF
        box.append(s ^ 0x63)
    return box


SBOX = _sbox()


def expand_key(key: bytes) -> list[list[int]]:
    nk = len(key) // 4
    nr = nk + 6
    w = [list(key[4 * i:4 * i + 4]) for i in range(nk)]
    rcon = 1
    for i in range(nk, 4 * (nr + 1)):
        t = list(w[i - 1])
        if i % nk == 0:
            t = t[1:] + t[:1]
            t = [SBOX[b] for b in t]
            t[0] ^= rcon
            rcon = _xtime(rcon)
        elif nk > 6 and i % nk == 4:
            t = [SBOX[b] for b in t]
        w.append([a ^ b for a, b in zip(w[i - nk], t)])
    return [sum(w[4 * r:4 * r + 4], []) for r in range(nr + 1)]


def encrypt_block(rk: list[list[int]], block: bytes) -> bytes:
    s = [b ^ k for b, k in zip(block, rk[0])]
    nr = len(rk) - 1
    for r in range(1, nr + 1):
        s = [SBOX[b] for b in s]
        s = [s[(i + 4 * (i % 4)) % 16] for i in range(16)]  # ShiftRows (column-major state)
        if r != nr:
            m = []
            for c in range(4):
                a = s[4 * c:4 * c + 4]
                m += [_gmul(a[0], 2) ^ _gmul(a[1], 3) ^ a[2] ^ a[3],
                      a[0] ^ _gmul(a[1], 2) ^ _gmul(a[2], 3) ^ a[3],
                      a[0] ^ a[1] ^ _gmul(a[2], 2) ^ _gmul(a[3], 3),
                      _gmul(a[0], 3) ^ a[1] ^ a[2] ^ _gmul(a[3], 2)]
            s = m
        s = [b ^ k for b, k in zip(s, rk[r])]
    return bytes(s)


def cfb8(key: bytes, iv: bytes, data: bytes, encrypt: bool) -> bytes:
    rk = expand_key(key)
    reg = bytearray(iv)
    out = bytearray()
    for b in data:
        o = encrypt_block(rk, bytes(reg))[0] ^ b
        out.append(o)
        reg = reg[1:] + bytes([o if encrypt else b])
    return bytes(out)


def _gf_mul(x: int, y: int) -> int:
    r = 0xE1 << 120
    z = 0
    v = y
    for i in range(127, -1, -1):
        if (x >> i) & 1:
            z ^= v
        v = (v >> 1) ^ r if v & 1 else v >> 1
    return z


def _ghash(h: int, aad: bytes, c: bytes) -> int:
    def blocks(d: bytes) -> list[int]:
        d = d + b"\x00" * (-len(d) % 16)
        return [int.from_bytes(d[i:i + 16], "big") for i in range(0, len(d), 16)]

    y = 0
    for b in blocks(aad) + blocks(c) + [(len(aad) * 8) << 64 | (len(c) * 8)]:
        y = _gf_mul(y ^ b, h)
    return y


def gcm_seal(key: bytes, nonce: bytes, aad: bytes, pt: bytes) -> tuple[bytes, bytes]:
    rk = expand_key(key)
    h = int.from_bytes(encrypt_block(rk, b"\x00" * 16), "big")
    j0 = nonce + b"\x00\x00\x00\x01"
    out = bytearray()
    ctr = 2
    for i in range(0, len(pt), 16):
        ks = encrypt_block(rk, nonce + ctr.to_bytes(4, "big"))
        out += bytes(a ^ b for a, b in zip(pt[i:i + 16], ks))
        ctr += 1
    s = _ghash(h, aad, bytes(out))
    tag = (int.from_bytes(encrypt_block(rk, j0), "big") ^ s).to_bytes(16, "big")
    return bytes(out), tag


# -- the harness ---------------------------------------------------------------

HARNESS = r"""
import std.collections.List
import std.crypto.aes
import std.crypto.rsa
import std.mem

const CryptoError = aes.CryptoError

fn u32_at(d: []u8, at: usize) ?u32 {
    let b = d.slice(at, at +% 4) ?? return None
    if b.len < 4 { return None }
    Some((b[0] as u32) | ((b[1] as u32) << 8) | ((b[2] as u32) << 16) | ((b[3] as u32) << 24))
}

fn put_u32(out: &mut List(u8), x: u32) mem.AllocError!void {
    let b: [4]u8 = [x.truncate(u8), (x >> 8).truncate(u8), (x >> 16).truncate(u8), (x >> 24).truncate(u8)]
    out.extend_from_slice(&b)
}

fn code(e: CryptoError) u8 {
    match e {
        CryptoError.OutOfMemory => 1,
        CryptoError.InvalidLength => 2,
        CryptoError.InvalidKey => 3,
        CryptoError.DecryptFailed => 4,
        CryptoError.AuthFailed => 5,
        CryptoError.Backend(_) => 6,
    }
}

fn copy16(s: []u8) [16]u8 {
    var k: [16]u8 = [0u8] ** 16
    for (i, b) in s.enumerate() { if i < 16 { k[i] = b } }
    k
}

fn copy32(s: []u8) [32]u8 {
    var k: [32]u8 = [0u8] ** 32
    for (i, b) in s.enumerate() { if i < 32 { k[i] = b } }
    k
}

fn copy12(s: []u8) [12]u8 {
    var k: [12]u8 = [0u8] ** 12
    for (i, b) in s.enumerate() { if i < 12 { k[i] = b } }
    k
}

fn zeros(out: &mut List(u8), n: usize) mem.AllocError!void {
    out.clear()
    for _ in 0usize..n { out.push(0)? }
    Ok({})
}

// CFB8 over `data` in chunks of `step` (op 0 encrypt into a second buffer,
// op 1 decrypt in place).
fn cfb8(op: u8, key: []u8, iv: []u8, data: []u8, step: usize, buf: &mut List(u8)) !void {
    let k = copy16(key)
    let v = copy16(iv)
    var c = if op == 0 { aes.Aes128Cfb8.encryptor(&k, &v)? } else { aes.Aes128Cfb8.decryptor(&k, &v)? }
    errdefer c.deinit()
    zeros(buf, data.len)?
    if op == 1 { mem.copy(u8, buf.as_mut_slice(), data)? }
    var at: usize = 0
    while at < data.len {
        let end = (at +% step).min(data.len)
        let dst = buf.as_mut_slice().slice_mut(at, end) ?? break
        if op == 0 {
            let src = data.slice(at, end) ?? break
            c.update(src, dst)?
        } else {
            c.update_in_place(dst)?
        }
        at = end
    }
    c.deinit()
    Ok({})
}

// Field `j` of the `nf` fields (`len:u32 bytes` each) at `pos` ("" if absent).
fn field(all: []u8, pos: usize, nf: u8, j: usize) []u8 {
    var at = pos
    var k: usize = 0
    while k < (nf as usize) {
        let len = (u32_at(all, at) ?? return "") as usize
        let s = all.slice(at +% 4, at +% 4 +% len) ?? return ""
        if k == j { return s }
        at = at +% 4 +% len
        k = k +% 1
    }
    ""
}

// The position after the `nf` fields at `pos`.
fn skip(all: []u8, pos: usize, nf: u8) usize {
    var at = pos
    for _ in 0u8..nf {
        let len = (u32_at(all, at) ?? return all.len) as usize
        at = at +% 4 +% len
    }
    at
}

pub fn main(env: Env) !void {
    errdefer env.finish()
    run(&env)?
    env.finish()
    Ok({})
}

fn run(env: &Env) !void {
    let args = env.args()
    let inp = args.get(1) ?? return Err(error.Usage)
    let outp = args.get(2) ?? return Err(error.Usage)
    let a = env.allocator()
    var data = List(u8).init(a)
    errdefer data.deinit()
    var res = List(u8).init(a)
    errdefer res.deinit()
    var buf = List(u8).init(a)
    errdefer buf.deinit()
    let _ = env.fs().read_into(inp, &mut data)?
    let all = data.as_slice()
    var pos: usize = 0
    var i: usize = 0
    while pos < all.len {
        // op:u8 nfields:u8 then each field len:u32 bytes
        let op = *(all.get(pos) ?? break)
        let nf = *(all.get(pos +% 1) ?? break)
        pos = pos +% 2
        let f0 = field(all, pos, nf, 0)
        let f1 = field(all, pos, nf, 1)
        let f2 = field(all, pos, nf, 2)
        let f3 = field(all, pos, nf, 3)
        let f4 = field(all, pos, nf, 4)
        pos = skip(all, pos, nf)
        buf.clear()
        let step = 1 +% (i *% 7919) % 97
        var status: u8 = 0
        if op == 0 or op == 1 {
            match cfb8(op, f0, f1, f2, step, &mut buf) {
                Ok(_) => {},
                Err(_) => { status = 9 },
            }
        } else if op == 2 or op == 3 {
            let k = copy32(f0)
            let n = copy12(f1)
            var g = aes.Aes256Gcm.init(&k)?
            errdefer g.deinit()
            zeros(&mut buf, f3.len)?
            if op == 2 {
                var tag: [16]u8 = [0u8] ** 16
                match g.seal(&n, f2, f3, buf.as_mut_slice(), &mut tag) {
                    Ok(_) => { buf.extend_from_slice(&tag)? },
                    Err(e) => { status = code(e) },
                }
            } else {
                let t = copy16(f4)
                // a non-zero canary, so the test sees `open` wipe it
                let cv = buf.as_mut_slice()
                for q in 0usize..cv.len { cv[q] = 0x5a ^ q.truncate(u8) }
                match g.open(&n, f2, f3, &t, buf.as_mut_slice()) {
                    Ok(_) => {},
                    Err(e) => { status = code(e) },
                }
            }
            g.deinit()
        } else if op == 4 {
            match rsa.RsaPublicKey.from_der(f0) {
                Ok(k) => { k.deinit() },
                Err(e) => { status = code(e) },
            }
        } else if op == 5 {
            // generate, export, re-import, encrypt f0, decrypt; output DER || ct || pt
            let k = rsa.RsaPrivateKey.generate(env.random(), 1024)?
            errdefer k.deinit()
            k.public_key_der(&mut buf)?
            let derlen = buf.len()
            let der = buf.as_slice().slice(0, derlen) ?? return Err(error.Bad)
            let pk = rsa.RsaPublicKey.from_der(der)?
            errdefer pk.deinit()
            var ctext = List(u8).init(a)
            errdefer ctext.deinit()
            pk.encrypt_pkcs1v15(env.random(), f0, &mut ctext)?
            var back = List(u8).init(a)
            errdefer back.deinit()
            k.decrypt_pkcs1v15(ctext.as_slice(), &mut back)?
            // a ciphertext of all zeros, one of all 0xff and one too short
            var zs: [128]u8 = [0u8] ** 128
            var r0 = List(u8).init(a)
            errdefer r0.deinit()
            let z0 = k.decrypt_pkcs1v15(&zs, &mut r0)
            for x in 0usize..128 { zs[x] = 0xff }
            let z1 = k.decrypt_pkcs1v15(&zs, &mut r0)
            let z2 = k.decrypt_pkcs1v15("short", &mut r0)
            r0.deinit()
            if z0.is_ok() { status = status | 16 }
            if z1.is_err() { status = status | 32 }
            if z2.is_err() { status = status | 64 }
            buf.extend_from_slice(ctext.as_slice())?
            buf.extend_from_slice(back.as_slice())?
            back.deinit()
            ctext.deinit()
            pk.deinit()
            k.deinit()
        }
        res.push(status)?
        put_u32(&mut res, buf.len().truncate(u32))?
        res.extend_from_slice(buf.as_slice())?
        i = i +% 1
    }
    env.fs().write_file(outp, res.as_slice())?
    buf.deinit()
    res.deinit()
    data.deinit()
    Ok({})
}
"""


def record(op: int, *fields: bytes) -> bytes:
    out = bytes([op, len(fields)])
    for f in fields:
        out += struct.pack("<I", len(f)) + f
    return out


def parse(raw: bytes) -> list[tuple[int, bytes]]:
    out = []
    i = 0
    while i < len(raw):
        st = raw[i]
        n = struct.unpack("<I", raw[i + 1:i + 5])[0]
        out.append((st, raw[i + 5:i + 5 + n]))
        i += 5 + n
    return out


class Harness:
    tmp = ""
    exe = ""

    @classmethod
    def build(cls) -> None:
        if cls.exe:
            return
        cls.tmp = tempfile.mkdtemp(prefix="charmi-crypto-")
        src = os.path.join(cls.tmp, "h.charmi")
        with open(src, "w") as fh:
            fh.write(HARNESS)
        exe = os.path.join(cls.tmp, "h")
        r = subprocess.run([sys.executable, "-m", "charmi0", "build", src, "-O2", "--leak-check", "-o", exe],
                           cwd=ROOT, capture_output=True, text=True, timeout=900)
        if r.returncode != 0:
            raise AssertionError(r.stdout + r.stderr)
        cls.exe = exe

    @classmethod
    def run(cls, recs: list[bytes], timeout: int = 300) -> list[tuple[int, bytes]]:
        cls.build()
        inp = os.path.join(cls.tmp, "in")
        outp = os.path.join(cls.tmp, "out")
        with open(inp, "wb") as fh:
            fh.write(b"".join(recs))
        p = subprocess.run(["timeout", str(timeout), cls.exe, inp, outp], capture_output=True, timeout=timeout + 30)
        if p.returncode != 0:
            raise AssertionError("harness exited %d: %r %r" % (p.returncode, p.stdout[-2000:], p.stderr[-2000:]))
        with open(outp, "rb") as fh:
            got = parse(fh.read())
        if len(got) != len(recs):
            raise AssertionError("%d results for %d records" % (len(got), len(recs)))
        return got


def tearDownModule() -> None:
    if Harness.tmp:
        shutil.rmtree(Harness.tmp, ignore_errors=True)


class Reference(unittest.TestCase):
    """The pure-Python oracle reproduces the published vectors."""

    def test_vectors(self) -> None:
        h = bytes.fromhex
        k = h("2b7e151628aed2a6abf7158809cf4f3c")
        self.assertEqual(encrypt_block(expand_key(k), h("6bc1bee22e409f96e93d7e117393172a")).hex(),
                         "3ad77bb40d7a3660a89ecaf32466ef97")  # FIPS 197 / SP 800-38A F.1.1
        iv = bytes(range(16))
        pt = h("6bc1bee22e409f96e93d7e117393172aae2d")
        self.assertEqual(cfb8(k, iv, pt, True).hex(), "3b79424c9c0dd436bace9e0ed4586a4f32b9")  # F.3.7
        self.assertEqual(cfb8(k, iv, h("3b79424c9c0dd436bace9e0ed4586a4f32b9"), False), pt)  # F.3.8
        c, t = gcm_seal(bytes(32), bytes(12), b"", bytes(16))  # McGrew-Viega test case 14
        self.assertEqual((c.hex(), t.hex()), ("cea7403d4d606b6e074ec5d3baf39d18", "d0d1c8a799996bf0265b98b5d48ab919"))
        _, t0 = gcm_seal(h("b52c505a37d78eda5dd34f20c22540ea1b58963cf8e5bf8ffa85f9f2492505b4"),
                         h("516c33929df5a3284ff463d7"), b"", b"")  # gcmEncryptExtIV256 count 0
        self.assertEqual(t0.hex(), "bdc1ac884d332457a1d2664f168c76f0")


class Differential(unittest.TestCase):
    def test_cfb8(self) -> None:
        rng = random.Random(6006)
        cases = []
        for n in list(range(0, 301)) + [rng.randrange(300, 5000) for _ in range(20)]:
            key = rng.randbytes(16)
            iv = rng.randbytes(16)
            pt = rng.randbytes(n)
            cases.append((key, iv, pt))
        recs = []
        for key, iv, pt in cases:
            recs.append(record(0, key, iv, pt))
            recs.append(record(1, key, iv, cfb8(key, iv, pt, True)))
        got = Harness.run(recs)
        for i, (key, iv, pt) in enumerate(cases):
            self.assertEqual(got[2 * i], (0, cfb8(key, iv, pt, True)), "encrypt %d bytes" % len(pt))
            self.assertEqual(got[2 * i + 1], (0, pt), "decrypt %d bytes" % len(pt))

    def test_gcm(self) -> None:
        rng = random.Random(6007)
        cases = []
        for plen in (0, 16, 51):
            for alen in (0, 16, 90):
                for _ in range(5):
                    cases.append((rng.randbytes(32), rng.randbytes(12), rng.randbytes(alen), rng.randbytes(plen)))
        for _ in range(30):
            cases.append((rng.randbytes(32), rng.randbytes(12), rng.randbytes(rng.randrange(200)),
                          rng.randbytes(rng.randrange(1000))))
        recs = []
        expect = []
        for key, nonce, aad, pt in cases:
            c, t = gcm_seal(key, nonce, aad, pt)
            recs.append(record(2, key, nonce, aad, pt))
            expect.append((0, c + t))
            recs.append(record(3, key, nonce, aad, c, t))
            expect.append((0, pt))
            # tamper: the tag, the ciphertext, the AAD (each one byte)
            bad_t = bytearray(t)
            bad_t[rng.randrange(16)] ^= 1 << rng.randrange(8)
            recs.append(record(3, key, nonce, aad, c, bytes(bad_t)))
            expect.append((5, bytes(len(pt))))
            if len(c) > 0:
                bad_c = bytearray(c)
                bad_c[rng.randrange(len(c))] ^= 0x80
                recs.append(record(3, key, nonce, aad, bytes(bad_c), t))
                expect.append((5, bytes(len(pt))))
            if len(aad) > 0:
                bad_a = bytearray(aad)
                bad_a[rng.randrange(len(aad))] ^= 0x01
                recs.append(record(3, key, nonce, bytes(bad_a), c, t))
                expect.append((5, bytes(len(pt))))
        got = Harness.run(recs)
        for i, (g, e) in enumerate(zip(got, expect)):
            self.assertEqual(g, e, "record %d" % i)


class Rsa(unittest.TestCase):
    def test_round_trip_and_der(self) -> None:
        secret = bytes(range(16))
        got = Harness.run([record(5, secret)])
        st, out = got[0]
        # bit 16: an all-zero ciphertext decrypts to a pseudo-random message
        # (implicit rejection); 32: all 0xff (not below the modulus) and 64:
        # a short ciphertext are errors.
        self.assertEqual(st, 16 | 32 | 64)
        self.assertEqual(out[-16:], secret)
        ctext = out[-16 - 128:-16]
        der = out[:-16 - 128]
        self.assertEqual(len(ctext), 128)
        self.assertEqual(der[0], 0x30)
        self.assertEqual(len(der), 162)
        openssl = shutil.which("openssl")
        if openssl is None:
            print("skip: no `openssl` CLI to parse the DER key", file=sys.stderr)
        else:
            p = subprocess.run([openssl, "pkey", "-pubin", "-inform", "DER", "-noout", "-text"], input=der,
                               capture_output=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
            self.assertIn(b"1024 bit", p.stdout)
        # truncated at every byte, and corrupted bytes: values, never crashes
        recs = [record(4, der[:n]) for n in range(len(der))]
        rng = random.Random(6008)
        bads = []
        for _ in range(200):
            b = bytearray(der)
            b[rng.randrange(len(b))] ^= 1 << rng.randrange(8)
            bads.append(bytes(b))
        recs += [record(4, b) for b in bads]
        recs.append(record(4, der))
        recs.append(record(4, der + b"\x00"))
        got = Harness.run(recs)
        for n in range(len(der)):
            self.assertEqual(got[n][0], 3, "truncated at %d" % n)
        for i in range(len(bads)):
            self.assertIn(got[len(der) + i][0], (0, 3))
        self.assertEqual(got[-2][0], 0)
        self.assertEqual(got[-1][0], 3)


# -- the extern block against the headers ---------------------------------------


def extern_signatures(text: str) -> dict[str, tuple[list[str], str]]:
    """``fn NAME(params) RET`` of every extern function in ``text``: the
    parameter types and the result, without names, whitespace or `?`."""
    out: dict[str, tuple[list[str], str]] = {}
    lines = [ln.split("//")[0] for ln in text.splitlines()]
    flat = re.sub(r"\*mut\s+", "*mut", " ".join(lines))
    for m in re.finditer(r"\bfn\s+(\w+)\s*\(([^)]*)\)\s*((?!fn\b)[^\s{}]*)", flat):
        name = m.group(1)
        params = []
        for p in m.group(2).split(","):
            p = p.strip()
            if p == "":
                continue
            ty = p.split(":", 1)[1].strip().replace(" ", "").replace("?", "")
            params.append(ty)
        ret = m.group(3).strip().replace("?", "")
        if ret == "" or ret == "fn":
            ret = "void"
        out[name] = (params, ret)
    return out


class Signatures(unittest.TestCase):
    def test_extern_block_matches_the_headers(self) -> None:
        with open(os.path.join(CRYPTO_DIR, "openssl.charmi")) as fh:
            ours_text = fh.read()
        block = ours_text[ours_text.index('extern "c" {'):]
        block = block[:block.index("\n}")]
        ours = extern_signatures(block)
        self.assertGreaterEqual(len(ours), 25)
        tmp = tempfile.mkdtemp(prefix="charmi-ossl-")
        try:
            hdr = os.path.join(tmp, "ossl.h")
            with open(hdr, "w") as fh:
                fh.write("#include <openssl/evp.h>\n#include <openssl/err.h>\n#include <openssl/rsa.h>\n"
                         "#include <openssl/x509.h>\n#include <openssl/crypto.h>\n")
            allow = "|".join(sorted(ours))
            p = subprocess.run([sys.executable, "-m", "charmi0", "bindgen", hdr, "--allow", allow],
                               cwd=ROOT, capture_output=True, text=True, timeout=300)
            if p.returncode == 2:
                self.skipTest("no libclang: " + p.stderr.strip()[:200])
            self.assertEqual(p.returncode, 0, p.stderr)
            theirs = extern_signatures(p.stdout[p.stdout.index('extern "c" {'):])
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        for name, sig in ours.items():
            self.assertIn(name, theirs, "bindgen found no `%s`" % name)
            self.assertEqual(sig, theirs[name], name)

    def test_constants_match_the_headers(self) -> None:
        with open(os.path.join(CRYPTO_DIR, "openssl.charmi")) as fh:
            text = fh.read()
        consts = dict(re.findall(r"pub\(package\) const (\w+): i32 = (0x[0-9a-f]+|\d+)", text))
        self.assertEqual(set(consts), {"EVP_CTRL_GCM_SET_IVLEN", "EVP_CTRL_GCM_GET_TAG", "EVP_CTRL_GCM_SET_TAG",
                                       "EVP_PKEY_RSA", "RSA_PKCS1_PADDING"})
        cc = shutil.which("cc")
        if cc is None:
            self.skipTest("no C compiler")
        tmp = tempfile.mkdtemp(prefix="charmi-ossl-")
        try:
            src = os.path.join(tmp, "c.c")
            with open(src, "w") as fh:
                fh.write("#include <stdio.h>\n#include <openssl/evp.h>\n#include <openssl/rsa.h>\nint main(void){\n")
                for n in sorted(consts):
                    fh.write('printf("%%s %%d\\n", "%s", (int)(%s));\n' % (n, n))
                fh.write("return 0;}\n")
            exe = os.path.join(tmp, "c")
            r = subprocess.run([cc, src, "-o", exe], capture_output=True, text=True, timeout=120)
            self.assertEqual(r.returncode, 0, r.stderr)
            out = subprocess.run([exe], capture_output=True, text=True, timeout=60).stdout
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        for line in out.split("\n"):
            if line:
                n, v = line.split()
                self.assertEqual(int(consts[n], 0), int(v), n)


# -- IR checks ----------------------------------------------------------------

IR_PROGRAM = r"""
import std.crypto.ct
import std.heap
import std.mem
extern "c" {
    fn printf(fmt: *u8, ...) i32
}
fn wipe_and_free() mem.AllocError!void {
    let a = heap.page()
    let p = a.alloc(u8, 64)?
    // SAFETY: `p` is a fresh 64-byte block, freed once.
    unsafe {
        let s = mem.from_raw_parts_mut(u8, p, 64)
        ct.zero(s)
        a.free(u8, p, 64)
    }
    Ok({})
}
// Only `ct.eq`'s code, whether or not LLVM inlines it here.
@export("charmi_ct_eq_probe")
pub fn probe(a: *u8, b: *u8, n: usize) bool {
    // SAFETY: the caller passes two readable `n`-byte buffers.
    let x = unsafe { mem.from_raw_parts(u8, a, n) }
    // SAFETY: as above.
    let y = unsafe { mem.from_raw_parts(u8, b, n) }
    ct.eq(x, y)
}
// A control: an early-exit comparison, which the branch check must flag.
@export("charmi_naive_eq_probe")
pub fn naive(a: *u8, b: *u8, n: usize) bool {
    // SAFETY: as in `probe`.
    let x = unsafe { mem.from_raw_parts(u8, a, n) }
    // SAFETY: as above.
    let y = unsafe { mem.from_raw_parts(u8, b, n) }
    for (i, v) in x.enumerate() {
        let w = y.get(i) ?? return false
        if v != *w { return false }
    }
    true
}
pub fn main(env: Env) !void {
    errdefer env.finish()
    let args = env.args()
    let x = args.get(0) ?? ""
    let y = args.get(1) ?? ""
    let same = ct.eq(x, y)
    wipe_and_free()?
    unsafe { printf("%d\n".ptr, same as i32) }
    env.finish()
    Ok({})
}
"""


def fn_body(ir: str, needle: str) -> str | None:
    for m in re.finditer(r"^define [^\n]*$", ir, re.M):
        if needle in m.group(0):
            end = ir.find("\n}", m.start())
            return ir[m.start():end]
    return None


def branches_on_loads(body: str) -> list[str]:
    """The conditional branches whose condition depends (through the SSA
    definitions in ``body``) on a ``load``."""
    defs: dict[str, str] = {}
    for line in body.split("\n"):
        m = re.match(r"\s*(%[\w.\-]+) = (.*)", line)
        if m:
            defs[m.group(1)] = m.group(2)
    memo: dict[str, bool] = {}

    def loaded(v: str, depth: int = 0) -> bool:
        if v in memo:
            return memo[v]
        memo[v] = False  # cycles through phis: assume not, unless shown
        d = defs.get(v)
        if d is None or depth > 200:
            return False
        if d.startswith("load ") or " load " in d.split(",")[0]:
            memo[v] = True
            return True
        res = False
        for op in re.findall(r"%[\w.\-]+", d):
            if op != v and loaded(op, depth + 1):
                res = True
                break
        memo[v] = res
        return res

    bad = []
    for line in body.split("\n"):
        m = re.match(r"\s*br i1 (%[\w.\-]+),", line)
        if m and loaded(m.group(1)):
            bad.append(line.strip())
    return bad


class IrChecks(unittest.TestCase):
    def test_eq_loop_and_secure_zero(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-ctir-")
        try:
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write(IR_PROGRAM)
            ll = os.path.join(tmp, "t.ll")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-O2", "--emit-llvm=" + ll, "-o",
                                os.path.join(tmp, "t")], cwd=ROOT, capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            with open(ll) as fh:
                text = fh.read()
            tm = codegen.create_target_machine(codegen.Options(opt_level=2))
            mod = codegen.parse_and_verify(text)
            codegen.optimize(mod, tm, 2)
            post = str(mod)
            p = subprocess.run([os.path.join(tmp, "t"), "abc"], capture_output=True, text=True, timeout=60)
            self.assertEqual(p.returncode, 0, p.stderr)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)
        eq = fn_body(post, "@charmi_ct_eq_probe(")
        self.assertIsNotNone(eq)
        assert eq is not None
        self.assertIn("xor", eq)
        self.assertEqual(branches_on_loads(eq), [], "a branch on loaded data in ct.eq")
        naive = fn_body(post, "@charmi_naive_eq_probe(")
        assert naive is not None
        self.assertNotEqual(branches_on_loads(naive), [], "the control's early exit was not found")
        # the volatile memset survives right before the free
        wipe = fn_body(post, "wipe_and_free") or fn_body(post, "main")
        assert wipe is not None
        self.assertRegex(wipe, r"call void @llvm\.memset\.[^\n]*i1 true\)")


# -- source rules ---------------------------------------------------------------


class Source(unittest.TestCase):
    def test_unsafe_only_near_openssl_with_safety(self) -> None:
        for name in sorted(os.listdir(CRYPTO_DIR)):
            with open(os.path.join(CRYPTO_DIR, name)) as fh:
                lines = fh.read().split("\n")
            if name in ("ct.charmi", "random.charmi"):
                self.assertFalse(any(re.search(r"\bunsafe\b", ln.split("//")[0]) for ln in lines), name)
                continue
            # each `unsafe` has a SAFETY comment in the 6 lines before it
            for i, ln in enumerate(lines):
                code = ln.split("//")[0]
                if re.search(r"\bunsafe\b", code):
                    window = "\n".join(lines[max(0, i - 6):i + 1])
                    self.assertIn("SAFETY:", window, "%s:%d" % (name, i + 1))
        with open(os.path.join(ROOT, "std", "crypto.charmi")) as fh:
            self.assertNotIn("unsafe", fh.read())

    def test_random_and_ct_link_nothing(self) -> None:
        for name in ("random.charmi", "ct.charmi"):
            with open(os.path.join(CRYPTO_DIR, name)) as fh:
                text = "\n".join(ln.split("//")[0] for ln in fh.read().split("\n"))
            self.assertNotIn("@link", text)
            self.assertNotIn("import std.crypto.openssl", text)
            self.assertNotIn("import std.crypto.aes", text)
        with open(os.path.join(ROOT, "std", "env.charmi")) as fh:
            env = fh.read()
        self.assertIn("import std.crypto.random", env)
        self.assertNotIn("import std.crypto\n", env)

    def test_env_program_links_no_libcrypto(self) -> None:
        tmp = tempfile.mkdtemp(prefix="charmi-ctlink-")
        try:
            path = os.path.join(tmp, "t.charmi")
            with open(path, "w") as fh:
                fh.write("pub fn main(env: Env) !void {\n    errdefer env.finish()\n    var b: [4]u8 = [0u8] ** 4\n"
                         "    env.random().fill(&mut b)?\n    env.finish()\n    Ok({})\n}\n")
            exe = os.path.join(tmp, "t")
            r = subprocess.run([sys.executable, "-m", "charmi0", "build", path, "-o", exe], cwd=ROOT,
                               capture_output=True, text=True, timeout=600)
            self.assertEqual(r.returncode, 0, r.stdout + r.stderr)
            ld = subprocess.run(["readelf", "-d", exe], capture_output=True, text=True, timeout=60)
            if ld.returncode == 0:
                self.assertNotIn("libcrypto", ld.stdout)
        finally:
            shutil.rmtree(tmp, ignore_errors=True)


if __name__ == "__main__":
    unittest.main()
