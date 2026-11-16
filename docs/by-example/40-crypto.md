# 40. Cryptography

`std.crypto` has secure random numbers (a capability: `env.random()`), `Secret(N)` for key material, constant-time
comparison, authenticated encryption with AES-256-GCM (and ChaCha20-Poly1305, with the same interface), and RSA
signatures and encryption. All of it is aws-lc, linked into every program that imports `std.crypto` (no package to
add). The output below is the part that does not depend on the random key.

`charmi.toml`
```toml
[package]
name = "crypto_page"
version = "0.1.0"
```

`src/main.charmi`
```charmi
import std.collections.List
import std.crypto.aead
import std.crypto.algo.HashAlgo
import std.crypto.ct
import std.crypto.error.CryptoError
import std.crypto.keys.PublicKey
import std.crypto.pke
import std.crypto.secret
import std.crypto.sign.rsa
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
    let roll = rng.below(6)?
    out.println("a die roll is below 6: {}", roll < 6)?

    // `Secret(32)` is key material: linear, wiped when released, and never printed.
    var key = secret.Secret(32).random(rng)?
    defer key.deinit()
    let backup = key.duplicate()  // copying a key is explicit
    defer backup.deinit()
    out.println("copies are equal: {}", key.eq(&backup))?  // compared in constant time

    // AES-256-GCM seals a message and appends a tag; `open` checks the tag before it releases anything.
    // A sealer numbers the messages, so a nonce is never reused.
    let gcm = aead.Key(aead.Algo.Aes256Gcm).from(&key)?
    defer gcm.deinit()
    var sealer = gcm.sealer([0u8] ** 4)
    var opener = gcm.opener([0u8] ** 4)
    let header = "v1"  // authenticated, but not encrypted
    let message = "attack at dawn"
    var sealed = List(u8).from_slice(env.allocator(), message)?
    defer sealed.deinit()
    sealer.seal(&gcm, header, &mut sealed)?
    out.println("ciphertext differs: {}", not ct.eq(sealed.as_slice(), message))?

    var flipped = List(u8).from_slice(env.allocator(), sealed.as_slice())?
    defer flipped.deinit()
    if flipped.as_mut_slice().get_mut(0) is Some(first) { *first = *first ^ 1 }  // a flipped bit
    match opener.open(&gcm, header, &mut flipped) {
        Ok(_) => out.println("tampering went unnoticed")?,
        Err(CryptoError.BadTag) => out.println("tampering detected")?,
        Err(e) => return Err(e),
    }

    opener.open(&gcm, header, &mut sealed)?
    out.println("opened: {}", sealed.as_slice())?

    // RSA signs with the private key and verifies with the public one (aws-lc does the arithmetic).
    let signer = rsa.RsaPrivateKey.generate(rsa.RsaBits.B2048)?  // or `PrivateKey.from_pem(text)`
    defer signer.deinit()
    let verifier = signer.public()  // or `PublicKey.from_spki_pem(text)` for a key you were given
    defer verifier.deinit()
    var sig = List(u8).init(env.allocator())
    defer sig.deinit()
    signer.sign(rsa.RsaSig.PssSha256, "release 1.2", &mut sig)?
    verifier.verify(rsa.RsaSig.PssSha256, "release 1.2", sig.as_slice())?
    out.println("signature verifies")?
    match verifier.verify(rsa.RsaSig.PssSha256, "release 1.3", sig.as_slice()) {
        Ok(_) => out.println("forgery accepted")?,
        Err(CryptoError.BadSignature) => out.println("forgery rejected")?,
        Err(e) => return Err(e),
    }

    // Encrypt with the public key, decrypt with the private one. OAEP fits at most (key bytes - 66) bytes, so
    // encrypt a symmetric key, not a document.
    var boxed = List(u8).init(env.allocator())
    defer boxed.deinit()
    pke.encrypt_oaep(&verifier, HashAlgo.Sha256, "sixteen byte key", "", &mut boxed)?
    var opened = List(u8).init(env.allocator())
    defer opened.deinit()
    pke.decrypt_oaep(&signer, HashAlgo.Sha256, boxed.as_slice(), "", &mut opened)?
    out.println("decrypted: {}", opened.as_slice())?

    // A key you were given arrives as PEM text, here a `\\` multiline string.
    let given = PublicKey.from_spki_pem(PUBLIC_PEM)?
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
tampering detected
opened: attack at dawn
signature verifies
forgery rejected
decrypted: sixteen byte key
given key bits: 1024
```

- A nonce is a number used once per message; the tag is the check value `seal` produces and `open` verifies; the
  header is data that is authenticated but sent in the clear.
- A `Secret` is linear, wiped when released, and cannot be printed: printing one is a compile error.
  `expose()` reads the bytes, so a review can grep for every use.
- Never reuse a nonce with one key: a `Sealer` numbers the messages for you (`Key.seal` takes a one-shot `Nonce`).
- `open` checks the tag before it releases anything, and wipes the output on failure: `CryptoError.BadTag`
  means the message or header was changed.
- Compare tags and tokens with `ct.eq`, never `==`: it takes the same time wherever the bytes differ.
- Every cipher and key is linear: `deinit()` it, or write `defer x.deinit()`.
- RSA: sign with `RsaSig.PssSha256` (or `Pkcs1Sha256` where a format says RS256), verify with the same scheme, which
  returns `Err(CryptoError.BadSignature)` rather than a `bool` that is easy to ignore.  Encrypt with `pke.encrypt_oaep`;
  `pke.legacy_pkcs1_encrypt` is for legacy protocols only.  A key you were given comes from `PublicKey.from_spki_pem`
  or `PrivateKey.from_pem` (`std.crypto.keys`).
- Every operation fails with the one `std.crypto.error.CryptoError`, so a function mixing AEAD and RSA returns a
  single error set.
- PEM text goes in a `\\` multiline string, as `PUBLIC_PEM` above. Such a string ends at its last line, so the
  constant has no trailing `;` (Charmi has no semicolons: `let x = 1;` is error S001).

Previous: [Hashing](39-hashing.md) | [Index](README.md) | Next: [Compression](41-compression.md)
