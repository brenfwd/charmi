# 40. Cryptography

`std.crypto` has secure random numbers (a capability: `env.random()`), `Secret(N)` for key material, constant-time
comparison, authenticated encryption with AES-256-GCM (and ChaCha20-Poly1305, with the same interface), and RSA
signatures and encryption. RSA calls OpenSSL 3, so it is the package `crypto`, not std: add it to `[dependencies]`
(`crypto = { path = ".." }`) and import `crypto.rsa`; only a program that does links `libcrypto`. The output below is the part
that does not depend on the random key. It does not run on WebAssembly ([46](46-webassembly.md)).

`charmi.toml`
```toml
# The RSA and TLS part of the crypto library is the package `crypto` (packages/crypto in the
# Charmi repository): add it as a dependency, by path or git URL, and import `crypto.rsa` / `crypto.tls`.
[package]
name = "crypto_page"
version = "0.1.0"

[dependencies]
crypto = { path = "../../../packages/crypto" }
```

`src/main.charmi`
```charmi
import std.collections.List
import std.crypto.aes
import std.crypto.ct
import crypto.rsa
import std.crypto.secret
import std.hash
import std.io

const PUBLIC_PEM =
    \\-----BEGIN PUBLIC KEY-----
    \\MIGfMA0GCSqGSIb3DQEBAQUAA4GNADCBiQKBgQCwGyoJKNcAmMQ3fVfE0IM4i8fZ
    \\ECDyNdSv6EAcC3xvdAX41KS7a4auH0FgUjozTKQiqtrN4ku7Bwc67wAeXFjUUgAz
    \\1dMAxiF0rC577QNGhfAixc8RcnbjzYY6lSi929AT5j8PW8EgUvIZhSmSRrjsyI5X
    \\BR3PwPVNaxb/DYFO+QIDAQAB
    \\-----END PUBLIC KEY-----

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()

    // Randomness is a capability. Its values vary, so the program prints only what is predictable.
    let rng = env.random()
    var nonce: [12]u8 = [0u8] ** 12
    rng.fill(&mut nonce)?  // a fresh nonce for every message under one key
    let roll = rng.below(6)?
    out.println("a die roll is below 6: {}", roll < 6)?

    // `Secret(32)` is key material: linear, wiped when released, and never printed.
    var key = secret.Secret(32).random(rng)?
    defer key.deinit()
    let backup = key.duplicate()  // copying a key is explicit
    defer backup.deinit()
    out.println("copies are equal: {}", key.eq(&backup))?  // compared in constant time

    // AES-256-GCM seals a message and a tag; `open` checks the tag before it releases anything.
    var gcm = aes.Aes256Gcm.with_secret(&key)?
    defer gcm.deinit()
    let header = "v1"  // authenticated, but not encrypted
    let message = "attack at dawn"
    var sealed: [14]u8 = [0u8] ** 14
    var tag: [16]u8 = [0u8] ** 16
    gcm.seal(&nonce, header, message, &mut sealed, &mut tag)?
    out.println("ciphertext differs: {}", not ct.eq(&sealed, message))?

    var plain: [14]u8 = [0u8] ** 14
    gcm.open(&nonce, header, &sealed, &tag, &mut plain)?
    out.println("opened: {}", plain.slice(0, 14) ?? "")?

    sealed[0] = sealed[0] ^ 1  // a flipped bit
    match gcm.open(&nonce, header, &sealed, &tag, &mut plain) {
        Ok(_) => out.println("tampering went unnoticed")?,
        Err(aes.CryptoError.AuthFailed) => out.println("tampering detected")?,
        Err(e) => return Err(e),
    }

    // RSA signs with the private key and verifies with the public one (OpenSSL does the arithmetic).
    let signer = rsa.RsaPrivateKey.generate(rng, 2048)?  // or `RsaPrivateKey.from_pem(text)`
    defer signer.deinit()
    let verifier = signer.public_key()?  // or `RsaPublicKey.from_pem(text)` for a key you were given
    defer verifier.deinit()
    var sig = List(u8).init(env.allocator())
    defer sig.deinit()
    signer.sign_pss_sha256(rng, "release 1.2", &mut sig)?
    verifier.verify_pss_sha256("release 1.2", sig.as_slice())?
    out.println("signature verifies")?
    match verifier.verify_pss_sha256("release 1.3", sig.as_slice()) {
        Ok(_) => out.println("forgery accepted")?,
        Err(aes.CryptoError.BadSignature) => out.println("forgery rejected")?,
        Err(e) => return Err(e),
    }

    // Encrypt with the public key, decrypt with the private one. OAEP fits at most (key bytes - 66) bytes, so
    // encrypt a symmetric key, not a document.
    var boxed = List(u8).init(env.allocator())
    defer boxed.deinit()
    verifier.encrypt_oaep_sha256(rng, "sixteen byte key", &mut boxed)?
    var opened = List(u8).init(env.allocator())
    defer opened.deinit()
    signer.decrypt_oaep_sha256(boxed.as_slice(), &mut opened)?
    out.println("decrypted: {}", opened.as_slice())?

    // A key you were given arrives as PEM text, here a `\\` multiline string.
    let given = rsa.RsaPublicKey.from_pem(PUBLIC_PEM)?
    defer given.deinit()
    out.println("given key bits: {}", given.bits())?
    Ok()
}
```

```console
$ charmi run
a die roll is below 6: true
copies are equal: true
ciphertext differs: true
opened: attack at dawn
tampering detected
signature verifies
forgery rejected
decrypted: sixteen byte key
given key bits: 1024
```

- A nonce is a number used once per message; the tag is the check value `seal` produces and `open` verifies; the
  header is data that is authenticated but sent in the clear.
- A `Secret` is linear, wiped when released, and cannot be printed: printing one is a compile error.
  `expose()` reads the bytes, so a review can grep for every use.
- Never reuse a nonce with one key. Fill a fresh one from `env.random()` for each message.
- `open` checks the tag before it releases anything, and wipes the output on failure: `CryptoError.AuthFailed`
  means the message or header was changed.
- Compare tags and tokens with `ct.eq`, never `==`: it takes the same time wherever the bytes differ.
- Every cipher and key is linear: `deinit()` it, or write `defer x.deinit()`.
- RSA: sign with `sign_pss_sha256` (or `sign_pkcs1v15_sha256` where a format says RS256), verify with the matching
  `verify_*`, which returns `Err(CryptoError.BadSignature)` rather than a `bool` that is easy to ignore.  Encrypt
  with `encrypt_oaep_sha256`; the PKCS#1 v1.5 encryption methods are for legacy protocols only.  Keys come from
  `generate`, `from_pem` (`-----BEGIN PRIVATE KEY-----`, `RSA PRIVATE KEY`, `PUBLIC KEY`) or `from_der`.
- `rsa.CryptoError` and `aes.CryptoError` are one type, so a function mixing AES and RSA returns a single error set
  (the `match` arms above spell it `aes.CryptoError.BadSignature`).
- PEM text goes in a `\\` multiline string, as `PUBLIC_PEM` above. Such a string ends at its last line, so the
  constant has no trailing `;` (Charmi has no semicolons: `let x = 1;` is error S001).

Previous: [Hashing](39-hashing.md) | [Index](README.md) | Next: [Compression](41-compression.md)
