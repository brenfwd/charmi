## Cryptography

`std.crypto` is the safe API over aws-lc, the only crypto library: secure random numbers, constant-time helpers,
`Secret(N)` key material, hashes, MACs, KDFs, password hashing, AEAD ciphers, key exchange, signatures, keys and
certificates, and TLS.  No algorithm is written in Charmi.  `std.awslc` is aws-lc's raw binding, and charmi links the
vendored `libcrypto.a` statically, on every target, into any program that imports it.  There is no OpenSSL and no
`--openssl` flag.  Ciphers, hashers that hold a context and keys are linear: release them with `deinit()` (or
`defer`); failures are `CryptoError` values.

| Module | Offers |
| --- | --- |
| `std.crypto.hash`, `std.crypto.legacy` | SHA-2, SHA-3, SHAKE, BLAKE2; SHA-1 and MD5 for protocols that fix them |
| `std.crypto.mac`, `std.crypto.kdf`, `std.crypto.password` | HMAC, HKDF / PBKDF2 / scrypt, PHC password records |
| `std.crypto.aead`, `std.crypto.box` | AEAD keys with nonce discipline; the one-call sealed box |
| `std.crypto.unauthenticated` | `Aes128Cfb8`, `AesCtr(N)`: stream ciphers with no integrity, for legacy protocols |
| `std.crypto.kx`, `std.crypto.sign`, `std.crypto.pke` | X25519 and ECDH; Ed25519, ECDSA and RSA signatures; RSA encryption |
| `std.crypto.keys`, `pem`, `x509` | keys of any kind, PEM blocks, certificates and chain verification |
| `std.crypto.tls` | TLS 1.2 / 1.3 clients and servers |
| `std.crypto.random`, `ct`, `secret` | the random capability, constant-time helpers, `Secret(N)` / `SecretBytes` |

**Hashes.**  `crypto.sha256(data)` is a `Digest(32)` in one line (`sha224`, `sha384`, `sha512`, `sha512_256`,
`sha3_256`, `sha3_384`, `sha3_512`, `blake2b256`, and `crypto.digest(.Sha256, data)` for generic code).  Streaming:
`var h = crypto.Sha256.init(); h.update(a); let d = h.finish()`; `finish` consumes the hasher (`copy()` first to keep
a prefix) and a hasher is an `io.Writer`.  BLAKE2 of any length, keyed, salted and personalized, comes from the
BLAKE2 reference C: `crypto.blake2b(data)` (BLAKE2b-512), `crypto.blake2s(data)` (BLAKE2s-256),
`crypto.blake2b_keyed(key, data)?` (a MAC), `crypto.blake2s_personal("MyApp", data)?`, and
`crypto.Blake2b(20).init_with(key, salt, personal)?` for every parameter; a key, salt or personalization that is too
long is `InvalidLength`, a digest length outside 1..64 (`Blake2s`: 1..32) a compile error.  SHA-3 and SHAKE hold an
`EVP_MD_CTX` and are linear (`finish` / `finish_into(out)` / `deinit` consume them).  A `Digest` is public data:
`eq` is constant time, `hex()` and `{}` give lowercase hex.  `crypto.legacy.sha1` / `md5` (and `Sha1` / `Md5`) are for
protocols that fix them.

**MAC, KDF, passwords.**  `crypto.hmac(.Sha256, key, msg)?` is a `Tag(32)`; check a received tag with
`tag.verify(received)?` (constant time, `BadTag`; a `Tag` has no `==` and cannot be formatted, `declassify()` gives
the bytes for the wire).  `mac.Hmac(.Sha256).init(key)?` streams with `update` and `finish`.
`crypto.hkdf(.Sha256, 32, &ikm, salt, "app v1")?` is a `Secret(32)` (the output length is a comptime argument, so an
RFC 5869 limit breach is a compile error); `kdf.hkdf_extract` / `Prk.expand` split extract from expand.
`crypto.pbkdf2(.Sha256, pw, salt, 600000, 32)?` and `crypto.scrypt(pw, salt, 32)?` (ln=15, r=8, p=1, memory capped by
`ScryptParams.max_mem`) derive keys.  `password.hash(rng, pw)?` is a PHC string (`$scrypt$ln=15,r=8,p=1$salt$hash`,
`rec.as_str()` to store); `password.verify(stored, attempt)?` is `BadTag` for a wrong password and `BadEncoding` for a
record it does not read; `password.needs_rehash(stored)` finds records that are not what `hash` writes now.  When
`fips.ENABLED` is true, `hash` writes PBKDF2-HMAC-SHA-256 at `PBKDF2_ITERATIONS` (600,000) instead, and scrypt
records are due for a rehash; `hash_pbkdf2` writes that form at any cost.  Passwords are borrowed `[]u8`; one kept in
a `SecretBytes` is passed as `pw.expose()`.

```charmi
import std.crypto

fn demo(env: &Env, received: []u8) !void {
    let d = crypto.sha256("abc")
    env.println("{}", d)                                     // ba7816bf...
    let tag = crypto.hmac(.Sha256, "key", "msg")?
    tag.verify(received)?                                    // BadTag unless equal, in constant time
    defer let key = crypto.hkdf(.Sha256, 32, "ikm", "salt", "app v1")?
    let rec = crypto.password.hash(env.random(), "hunter2")?
    crypto.password.verify(rec.as_str(), "hunter2")?
}
```

**AEAD and boxes** (`std.crypto.aead`, `std.crypto.box`).  `aead.Key(algo).generate(rng)` / `.from(&secret)` /
`.from_bytes(&bytes)` (algo: `Aes128Gcm`, `Aes256Gcm`, `ChaCha20Poly1305`, `XChaCha20Poly1305`, `Aes256GcmSiv`)
owns the cipher context (linear, `deinit` wipes; `Sync`).  `key.seal(nonce, aad, &mut list)` encrypts in place and
appends the 16-byte tag; `key.open(nonce_bytes, aad, &mut list)` is `BadTag` for any wrong key, nonce, aad or
altered byte (and empties the list).  A `Nonce(algo)` is linear and consumed by `seal`, so reusing one is a
use-after-move error; they come from `var s = key.sealer(prefix)` (counter nonces; `s.seal(&key, aad, &mut buf)`,
`NonceExhausted` at 2^64-1; `s.finish()` releases it; the receiver's `key.opener(prefix)` follows the same sequence),
from `Nonce(.XChaCha20Poly1305).random(rng)` (the only algorithm whose nonce is long enough for random choice; for
the others it is a compile error), or from `Nonce.from_wire_unchecked`.  Use `.Aes256GcmSiv` when a nonce might
repeat.  `seal_into` / `open_into` write to caller slices.  `crypto.box.seal(rng, &secret, msg, alloc)` /
`crypto.box.open(&secret, blob, alloc)` is the one-call form: `version || nonce || ciphertext || tag`
(XChaCha20-Poly1305, random nonce, version byte authenticated).

```charmi
import std.crypto
import std.crypto.aead
import std.crypto.box

fn demo(env: &Env) !void {
    let alloc = env.allocator()
    let rng = env.random()
    defer let key = aead.Key(aead.Algo.Aes256Gcm).generate(rng)?
    defer var sealer = key.sealer([0u8] ** 4)                // a 4-byte nonce prefix, then a counter
    var buf = List(u8).from_slice(alloc, "hello")?
    defer buf.deinit()
    sealer.seal(&key, "header", &mut buf)?                   // buf: ciphertext + 16-byte tag

    defer let secret = crypto.Secret(32).random(rng)?
    let blob = box.seal(rng, &secret, "hi", alloc)?
    defer blob.deinit()
    let back = box.open(&secret, blob.as_slice(), alloc)?
    defer back.deinit()
}
```

**Unauthenticated ciphers** (`std.crypto.unauthenticated`): `Aes128Cfb8` (`encryptor` / `decryptor`,
`update(input, &mut out)`, `update_in_place`, `deinit`) and `AesCtr(N)` have no integrity check, are marked
`@audited`, and exist for protocols that mandate them.  They are streams: any split of the input gives the same
bytes.  An output of the wrong length is `InvalidLength` and nothing is written.  Use an AEAD for anything new.

```charmi
import std.crypto
import std.crypto.unauthenticated

fn demo(env: &Env) !void {
    defer let key = crypto.Secret(16).random(env.random())?
    let iv: [16]u8 = [0u8] ** 16
    defer var e = unauthenticated.Aes128Cfb8.encryptor(&key, &iv)?
    var data = [1u8, 2, 3, 4, 5]
    e.update_in_place(&mut data)?
}
```

**Key exchange and signatures.**  `kx.StaticSecret` / `kx.EphemeralSecret` (X25519: `generate(env)`, `public()`,
`diffie_hellman(&peer)?` gives a `Secret(32)`; an ephemeral secret is consumed by it) and `kx.ecdh` (P-256, P-384).
`sign.Ed25519` (`generate(env)`, `from_seed`, `sign(msg)`, `public().verify(msg, &sig)?`), `sign.ecdsa`
(`EcdsaP256`, `EcdsaP384`: `KeyPair`, `Public`, `Signature` in fixed or DER form) and `sign.rsa` (PKCS#1 v1.5 and
PSS, the scheme a comptime argument: `key.sign(.PssSha256, msg, &mut sig)?`, `pubk.verify(.PssSha256, msg, sig)?`;
keys under 2048 bits are refused for signing).  A bad signature is `Err(BadSignature)`, never a `bool`.  RSA
encryption is `std.crypto.pke`: `encrypt_oaep(&pubk, .Sha256, msg, label, &mut out)?` / `decrypt_oaep`, and the
legacy `legacy_pkcs1_encrypt` / `legacy_pkcs1_decrypt` for protocols that require PKCS#1 v1.5.

```charmi
import std.crypto.pke
import std.crypto.sign
import std.crypto.sign.rsa

fn demo(env: &Env) !void {
    let alloc = env.allocator()
    defer let kp = sign.Ed25519.generate(env)?
    let sig = kp.sign("msg")
    kp.public().verify("msg", &sig)?

    defer let key = rsa.RsaPrivateKey.generate(.B2048)?
    defer let pubk = key.public()
    defer var sealed = List(u8).init(alloc)
    pke.encrypt_oaep(&pubk, .Sha256, "secret", "", &mut sealed)?
    defer var plain = List(u8).init(alloc)
    pke.decrypt_oaep(&key, .Sha256, sealed.as_slice(), "", &mut plain)?
}
```

**Randomness** is a capability: only `env.random()` lends a `Random`.  `fill(buf)` reads the kernel's getrandom
(there is no fallback: a kernel without it is an `IoError`), `next_u64()`, `below(n)` (unbiased; `n == 0` is
`Os(EINVAL)`) and `siphash_key()` for `hash.SipHash24.init_key`.  **`ct.eq(a, b)`** compares in time that depends
only on the length: use it for tags, MACs and tokens, never `==` or `mem.eql`.  `ct.zero(buf)` wipes secrets in a way
the optimizer keeps; `ct.select_u8(c, a, b)` picks without a branch.

**`Secret(N)`** (`std.crypto.secret`) holds key material: linear (no implicit copy; `duplicate()` is the explicit
one), wiped by `deinit` (`ct.zero`), compared only in constant time (`eq`, `eq_bytes`), and never printed:
`fmt("{}", &key)` or `{:?}` is a compile error ("`Secret(16)` cannot be formatted: key material is never printed"),
and inside another value's debug text it shows as `Secret(16) { .. }`.  Make one with `Secret(16).take(&mut buf)`
(copies, then wipes `buf`), `from(&bytes)` (a copy; the caller keeps the original), `take_slice(s)` or `random(rng)`;
read it with `expose()` (a name a review can grep).  A move is a bitwise copy, so the storage a `Secret` moved out of
keeps its bytes until reused.  **`SecretBytes`** is the variable-length, heap-owned form for passwords, key text and
tokens: `SecretBytes.copy_of(alloc, bytes)?` or `take(list)`, `expose()`, `len()`, constant-time `eq_bytes`, wiped
and freed by `deinit`, never printed.  `PrivateKey.to_pkcs8_pem` returns one.

**Keys, PEM and X.509** (`std.crypto.keys`, `pem`, `x509`) read and verify what a config file holds.  `PrivateKey` /
`PublicKey` are linear refcounted handles of any kind (RSA, P-256, P-384, Ed25519, X25519: `kind()`), loaded with
`from_pem` (PKCS#8, `RSA` / `EC PRIVATE KEY`), `from_pem_encrypted(text, password)`, `from_der` or
`PublicKey.from_spki_pem`; `clone()` is a cheap `up_ref`, and a private key is never printed (`fmt` is a compile
error) and is wiped when its last handle is released.  `sign(msg, &mut out)` / `verify(msg, sig)` use the key's
default scheme (Ed25519, ECDSA over SHA-256/384, RSA-PSS-SHA256).  `as_rsa()`, `as_ecdsa_p256/p384()`,
`as_ecdh_p256/p384()` (private), `as_ed25519()` and `as_x25519()` give the family type (`None` for another kind).
`x509.Cert` reads subject, issuer, validity, SANs, `spiffe_id`, `matches_host` and the SHA-256 fingerprint; `Roots`
(`system`, `from_pem`, `from_pem_file`, `add`) verify a `Chain` for a `Purpose` at a given POSIX time and return the
verified path, or `VerifyError.Cert(Expired | NotYetValid | UntrustedRoot | ..)`.

```charmi
import std.crypto

fn sign_and_verify(alloc: Allocator, key_pem: []u8, leaf_pem: []u8, msg: []u8, now: i64) !void {
    let key = crypto.keys.PrivateKey.from_pem(key_pem)?
    defer key.deinit()
    var sig = List(u8).init(alloc)
    defer sig.deinit()
    key.sign(msg, &mut sig)?                                    // default scheme for the key's kind
    let roots = crypto.x509.Roots.system()?                     // or Roots.from_pem(ca_text)
    defer roots.deinit()
    let chain = crypto.x509.Chain.from_pem(alloc, leaf_pem)?    // leaf first
    defer chain.deinit()
    let path = roots.verify(alloc, &chain, .TlsServer, now)?    // VerifyError on failure
    path.deinit()
}
```

**TLS** (`std.crypto.tls`): TLS 1.3 by default (1.2 is `min_version(Version.Tls12)`), no 0-RTT, the host name always
checked.  The core is sans-io: a `Session` over memory BIOs (`feed`, `take_output`, `read`, `write`); configs are
immutable and cheap to `clone()`.  `tls.connect(env, "example.com:443")?` is a blocking `io.Reader` / `io.Writer`
stream in one line.  Options are builder calls: `ClientConfig.builder(alloc)` with `.roots(r)`, `.identity(id)`,
`.alpn(&["h2"])`, `.min_version(..)`, `.session_cache(64)` (resumption by server name, off by default: it lets a
server link a client's connections), `.trust_pinned(..)`, `.peer_verifier(hook)`; `ServerConfig.builder(alloc)` with
`.identity_for("host", id)` and `.client_auth(ClientAuth.Require(roots))`.  Turning verification off is spelled out:
`ClientConfig.builder(alloc).insecure().skip_verify().build()?`.  `std.pipe.tls.Layer` sits between a transport and a
`pipe.Stack`; `tls.Conn` plugs a session into an `event.Poller` loop.

```charmi
import std.crypto.tls

fn configs(alloc: Allocator, env: &Env) !void {
    defer let ccfg = tls.ClientConfig.default(alloc)?                              // system roots, SNI
    defer let scfg = tls.ServerConfig.from_pem_files(env, "cert.pem", "key.pem")?  // a server in one line
    defer var client = ccfg.session("example.com")?
}
```

A bad PEM file is `TlsError.File(f)`: `f.file` is `PemFile.Certificate` or `.Key`, `f.cause` `Read(IoError)` or
`Parse(CryptoError)`.  `ServerConfig.from_pem(alloc, cert_pem, key_pem)?` takes the texts.  In a FIPS build
(`fips.ENABLED`) the entry points of non-approved algorithms (MD5, BLAKE2, scrypt, X25519, ChaCha20-Poly1305,
AES-CFB8, PKCS#1 v1.5 encryption) are refused at compile time.
