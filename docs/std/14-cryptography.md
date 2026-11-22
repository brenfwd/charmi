## Cryptography (phase 6f)

`std.crypto` (decisions D-368..D-374) has secure random numbers,
constant-time helpers, `Secret(N)` key material, AES-256-GCM and
ChaCha20-Poly1305 for new protocols, and AES-128-CFB8 and RSA PKCS#1 v1.5
for old protocols that require them (std.pipe's layers over them:
"Encryption" in the std.pipe section).  Everything is aws-lc, the only crypto library: `std.awslc` is its raw binding,
`std.crypto.*` the safe API, and charmc links the vendored `libcrypto.a` (`tools/awslc_build.py`) into any program that
imports it, statically, on every target.  RSA is `std.crypto.sign.rsa` and `std.crypto.pke`, TLS is `std.crypto.tls`;
there is no OpenSSL, no package `crypto` and no `--openssl` flag.

Planned reorganization (docs/decisions/unassigned/awslc-safe.md): one crypto over aws-lc.  Each family slice
replaces its own placeholder line below with its paragraph.

**Hashes** (`std.crypto.hash`, `std.crypto.legacy`; aws-lc's own SHA-2, SHA-3, SHAKE, BLAKE2b-256, SHA-1, MD5):
`crypto.sha256(data)` is a `Digest(32)` in one line (`sha224/384/512/512_256`, `sha3_256/384/512`, `blake2b256`, and
`crypto.digest(HashAlgo.Sha256, data)` for generic code).  Streaming: `var h = crypto.Sha256.init(); h.update(a);
let d = h.finish()`; `finish` consumes the hasher (`copy()` first to keep a prefix) and a hasher is an `io.Writer`.
BLAKE2 of any length, keyed, salted and personalized, comes from the BLAKE2 reference C (std.blake2_raw, a vendored
static library): `crypto.blake2b(data)` (BLAKE2b-512), `crypto.blake2s(data)` (BLAKE2s-256),
`crypto.blake2b_keyed(key, data)?` (a MAC), `crypto.blake2s_personal("MyApp", data)?`, and
`crypto.Blake2b(20).init_with(key, salt, personal)?` for every parameter; a key, salt or personalization that is too
long is `InvalidLength`, a digest length outside 1..64 (`Blake2s`: 1..32) a compile error.
SHA-3 and SHAKE hold an `EVP_MD_CTX` and are linear (`finish` / `finish_into(out)` / `deinit` consume them):
`var x = crypto.Shake128.init(); x.update(m); x.finish_into(&mut out)`.  A `Digest` is public data: `eq` is constant
time, `hex()` and `{}` give lowercase hex.  `crypto.legacy.Sha1` / `Md5` are for protocols that fix them (Minecraft's
server hash, offline UUIDs); `Md5` and `Blake2b256` are refused in a FIPS build.


`std.crypto.mac` (aws-lc HMAC): `crypto.hmac(.Sha256, key, msg)?` is a `Tag(32)`; check a received tag with
`tag.verify(received)?` (constant time, `BadTag`; a `Tag` has no `==` and cannot be formatted, `declassify()` gives the
bytes for the wire).  `mac.Hmac(.Sha256).init(key)?` streams with `update` and `finish`.  Tests: RFC 4231.

`std.crypto.kdf`: `crypto.hkdf(.Sha256, 32, &ikm, salt, "app v1")?` is a `Secret(32)` (the output length is a
comptime argument, so an RFC 5869 limit breach is a compile error); `kdf.hkdf_extract` / `Prk.expand` split extract
from expand.  `crypto.pbkdf2(.Sha256, pw, salt, 600000, 32)?` and `crypto.scrypt(pw, salt, 32)?` (ln=15, r=8, p=1, memory
capped by `ScryptParams.max_mem`) derive keys.  Tests: RFC 5869 A.1-A.3, RFC 6070, RFC 7914 sections 11-12.

`std.crypto.password`: `password.hash(&rng, pw)?` is a PHC string (`$scrypt$ln=15,r=8,p=1$salt$hash`, `rec.as_str()` to
store); `password.verify(stored, attempt)?` is `BadTag` for a wrong password and `BadEncoding` for a record it does not
read; `password.needs_rehash(stored)` finds records that are not what `hash` writes now.  In a FIPS build (`fips.ENABLED`)
`hash` writes PBKDF2-HMAC-SHA-256 at `PBKDF2_ITERATIONS` (600,000) instead, and scrypt records are due for a rehash;
`hash_pbkdf2` writes that form at any cost.  Passwords are borrowed `[]u8`; one kept in a `SecretBytes` is passed as
`pw.expose()`.

**AEAD and boxes** (`std.crypto.aead`, `std.crypto.box`; over aws-lc).  `aead.Key(algo).generate(rng)` /
`.from(&secret)` (algo: `Aes128Gcm`, `Aes256Gcm`, `ChaCha20Poly1305`, `XChaCha20Poly1305`, `Aes256GcmSiv`) owns the cipher
context (linear, `deinit` wipes; `Sync`).  `key.seal(nonce, aad, &mut list)` encrypts in place and appends the 16-byte
tag; `key.open(nonce_bytes, aad, &mut list)` is `BadTag` for any wrong key, nonce, aad or altered byte (and empties the
list).  A `Nonce(algo)` is linear and consumed by `seal`, so reusing one is a use-after-move error; they come from
`var s = key.sealer(prefix)` (counter nonces; `s.seal(&key, aad, &mut buf)`, `NonceExhausted` at 2^64-1; the receiver's
`key.opener(prefix)` follows the same sequence), from `Nonce(.XChaCha20Poly1305).random(rng)` (the only algorithm whose nonce is long enough
for random choice; for the others it is a compile error), or from `Nonce.from_wire_unchecked`.  Use `.Aes256GcmSiv` when
a nonce might repeat.  `seal_into` / `open_into` write to caller slices.  `crypto.box.seal(rng, &secret, msg, alloc)` /
`crypto.box.open(&secret, blob, alloc)` is the one-call form: `version || nonce || ciphertext || tag` (XChaCha20-Poly1305, random
nonce, version byte authenticated).  The tests run against the static aws-lc (`tests/unit/test_std_crypto_aead.py`).

// family: unauthenticated (slice U)

// family: kx (slices X, E)

// family: sign (slices X, E, R)

// family: keys (slice P)
pub import std.crypto.keys
pub import std.crypto.pem

// family: x509 (slice P)
pub import std.crypto.x509

// family: tls (slices T1, T2)
pub import std.crypto.tls

// TLS 1.3 by default (1.2 is `min_version(Version.Tls12)`), no 0-RTT, host name always checked.
// The sans-io core: a Session over memory BIOs; configs are immutable and cheap to clone.
let ccfg = tls.ClientConfig.default(alloc)?                       // system roots, SNI, host check
let scfg = tls.ServerConfig.from_pem(alloc, cert_pem, key_pem)?   // a server in one line
let scfg = tls.ServerConfig.from_pem_files(env, "cert.pem", "key.pem")?   // from disk; a bad file is
// TlsError.File(f): f.file is PemFile.Certificate or .Key, f.cause Read(IoError) or Parse(CryptoError)
let mut client = ccfg.session("example.com")?                     // feed / take_output / read / write
// Enterprise options are builder calls: .roots(r) .identity(id) .alpn(&["h2"]) .min_version(..)
// .client_auth(ClientAuth.Require(roots)) .identity_for("host", id) .peer_verifier(hook)
// Resumption: ClientConfig.builder(alloc).session_cache(64) keeps sessions by server name (off by default:
// it lets a server link a client's connections); session.resumed() / stream.resumed() say a handshake resumed.
// One line to a server: let mut s = tls.connect(env, "example.com:443")?   // blocking, io.Reader/io.Writer
// Poller loops: tls.Conn.new(alloc, session, tcp)?; conn.register(&mut poller, TOKEN)?; conn.on_ready(..)?
// std.pipe: std.pipe.tls.Layer sits between the transport and a pipe.Stack (TLS records reframe bytes).
// Turning verification off is spelled out: ClientConfig.builder(alloc).insecure().skip_verify().build()?

```
import std.crypto.aes
import std.crypto.ct

var g = aes.Aes256Gcm.init(&key)?          // key: [32]u8
errdefer g.deinit()
var nonce: [12]u8 = [0u8] ** 12
env.random().fill(&mut nonce)?             // never reuse a nonce with one key
g.seal(&nonce, header, msg, &mut sealed, &mut tag)?   // sealed.len == msg.len
match g.open(&nonce, header, &sealed, &tag, &mut plain) {
    Ok(_) => {},
    Err(aes.CryptoError.AuthFailed) => {},  // tampered: `plain` is all zeros
    Err(e) => return Err(e),
}
g.deinit()
```

* **Randomness** is a capability: only `env.random()` lends a `Random`.
  `fill(buf)` reads the kernel's getrandom (there is no fallback: a kernel
  without it is an `IoError`), `next_u64()`, `below(n)` (unbiased; `n == 0`
  is `Os(EINVAL)`) and `siphash_key()` for `hash.SipHash24.init_key`.
* **`ct.eq(a, b)`** compares in time that depends only on the length --
  use it for tags, MACs and tokens, never `==` or `mem.eql` (`@audited`).
  `ct.zero(buf)` wipes secrets in a way the optimizer keeps;
  `ct.select_u8(c, a, b)` picks without a branch.
* **`Aes256Gcm`** (`init`, `with_secret`, `seal`, `open`, `deinit`) is the authenticated
  cipher to use for anything new.  `open` (`@audited`) releases nothing unless the tag
  matches, and wipes `out` on every error.  Choose a fresh 12-byte nonce
  for each message (a counter, or `Random.fill`).
* **`Aes128Cfb8`** (`encryptor` / `decryptor` / `encryptor_for` / `decryptor_for`,
  `update`, `update_in_place`, `deinit`) is a stream cipher **without integrity** (`@audited`),
  kept for protocols that mandate it (Minecraft).  Not for new protocols:
  use GCM.
* **RSA** (`RsaPrivateKey.generate(rng, bits)` with `bits` a
  `Range(u32, 1024, 4097)`, `public_key_der`, `decrypt_pkcs1v15`;
  `RsaPublicKey.from_der`, `encrypt_pkcs1v15`) is PKCS#1 v1.5 encryption,
  also legacy only.  With OpenSSL >= 3.2 (required) a ciphertext with bad
  padding decrypts to a random-looking message rather than an error, so a
  wrong key is noticed by the protocol later.  No OAEP, signatures or PEM
  in v1.
* **`Secret(N)`** (`std.crypto.secret`, D-1890) holds key material:
  linear (no implicit copy; `duplicate()` is the explicit one), wiped by
  `deinit` (`ct.zero`), compared only in constant time (`eq`, `eq_bytes`),
  and never printed: `fmt("{}", &key)` or `{:?}` is a compile error
  ("`Secret(16)` cannot be formatted: key material is never printed"), and
  inside another value's debug text it shows as `Secret(16) { .. }`.  Make
  one with `Secret(16).take(&mut buf)` (copies, then wipes `buf`),
  `from(&bytes)` (a copy; the caller keeps the original), `take_slice(s)`
  or `random(&rng)`; read it with `expose()` (a name a review can grep).
  `Aes256Gcm.with_secret(&key)`, `ChaCha20Poly1305.with_secret(&key)` and
  `Aes128Cfb8.encryptor_for(&key, &iv)` / `decryptor_for` take one.  A
  move is a bitwise copy, so the storage a `Secret` moved out of keeps its
  bytes until reused.
* **`SecretBytes`** (`std.crypto.secret`, `crypto.SecretBytes`) is the variable-length,
  heap-owned form for passwords, key text and tokens: `SecretBytes.copy_of(alloc, bytes)?`
  or `take(list)`, `expose()`, `len()`, constant-time `eq_bytes`, wiped and freed by
  `deinit`, never printed.  `PrivateKey.to_pkcs8_pem` returns one.
* **Keys, PEM and X.509** (`std.crypto.keys`, `pem`, `x509`; awslc-safe slice P) read and
  verify what a config file holds, over aws-lc.  `PrivateKey` / `PublicKey` are linear
  refcounted handles of any kind (RSA, P-256, P-384, Ed25519, X25519: `kind()`), loaded
  with `from_pem` (PKCS#8, `RSA` / `EC PRIVATE KEY`), `from_pem_encrypted(text, password)`,
  `from_der` or `PublicKey.from_spki_pem`; `clone()` is a cheap `up_ref`, and a private key
  is never printed (`fmt` is a compile error) and is wiped when its last handle is released.
  `sign(msg, &mut out)` / `verify(msg, sig)` use the key's default scheme (Ed25519, ECDSA
  over SHA-256/384, RSA-PSS-SHA256); a bad signature is `Err(BadSignature)`, never a `bool`.
  `as_rsa()`, `as_ecdsa_p256/p384()`, `as_ecdh_p256/p384()` (private), `as_ed25519()` and
  `as_x25519()` give the family type (`None` for another kind), e.g. a PEM-loaded Ed25519
  key as an `Ed25519` key pair, or an X25519 key as a `StaticSecret`.
  `x509.Cert` reads subject, issuer, validity, SANs, `spiffe_id`, `matches_host` and the
  SHA-256 fingerprint; `Roots` (`system`, `from_pem`, `from_pem_file`, `add`) verify a
  `Chain` for a `Purpose` at a given POSIX time and return the verified path, or
  `VerifyError.Cert(Expired | NotYetValid | UntrustedRoot | ..)`.  No native parser.

```
let key = crypto.keys.PrivateKey.from_pem(text)?
defer key.deinit()
var sig = List(u8).init(alloc)
defer sig.deinit()
key.sign(msg, &mut sig)?                       // default scheme for the key's kind
let roots = crypto.x509.Roots.system()?        // or Roots.from_pem(ca_text)
defer roots.deinit()
let chain = crypto.x509.Chain.from_pem(alloc, leaf_pem)?   // leaf first
defer chain.deinit()
let path = roots.verify(alloc, &chain, .TlsServer, now)?    // VerifyError on failure
path.deinit()
```
* **`ChaCha20Poly1305`** has `Aes256Gcm`'s interface (RFC 8439; fast
  without AES instructions); both also have `seal_in_place` /
  `open_in_place`.
* Every cipher and key is linear: release it with `deinit()`; an
  `errdefer x.deinit()` covers `?`.  Failures are `CryptoError` values.
  The ciphers return only `InvalidLength` (an output of the wrong size:
  nothing is written; their constructors cannot fail with a key of the
  right size) and `AuthFailed`; RSA also `OutOfMemory`, `InvalidKey`,
  `DecryptFailed`, `BadSignature` and `Backend(code)` (an OpenSSL error).

```
var e = aes.Aes128Cfb8.encryptor(&key, &iv)?   // key, iv: [16]u8
errdefer e.deinit()
e.update(plain, &mut out)?                     // out.len == plain.len
e.update_in_place(&mut more)?                  // a stream: any split gives the same bytes
e.deinit()
```

