# 40. Cryptography

`std.crypto` has secure random numbers (a capability: `env.random()`), `Secret(N)` for key material, constant-time
comparison, and authenticated encryption with AES-256-GCM (and ChaCha20-Poly1305, with the same interface). AES
calls OpenSSL 3, so the program links `libcrypto`. The output below is the part that does not depend on the
random key. It does not run on WebAssembly ([46](46-webassembly.md)).

```charmi
import std.crypto.aes
import std.crypto.ct
import std.crypto.secret
import std.hash
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()

    // Randomness is a capability. Its values vary, so the program prints only what is predictable.
    let rng = env.random()
    var nonce: [12]u8 = [0u8] ** 12
    rng.fill(&mut nonce)?  // a fresh nonce for every message under one key
    let roll = rng.below(6)?
    io.println(&mut out, "a die roll is below 6: {}", roll < 6)?

    // `Secret(32)` is key material: linear, wiped when released, and never printed.
    var key = secret.Secret(32).random(rng)?
    defer key.deinit()
    let backup = key.duplicate()  // copying a key is explicit
    defer backup.deinit()
    io.println(&mut out, "copies are equal: {}", key.eq(&backup))?  // compared in constant time

    // AES-256-GCM seals a message and a tag; `open` checks the tag before it releases anything.
    var gcm = aes.Aes256Gcm.with_secret(&key)?
    defer gcm.deinit()
    let header = "v1"  // authenticated, but not encrypted
    let message = "attack at dawn"
    var sealed: [14]u8 = [0u8] ** 14
    var tag: [16]u8 = [0u8] ** 16
    gcm.seal(&nonce, header, message, &mut sealed, &mut tag)?
    io.println(&mut out, "ciphertext differs: {}", not ct.eq(&sealed, message))?

    var plain: [14]u8 = [0u8] ** 14
    gcm.open(&nonce, header, &sealed, &tag, &mut plain)?
    io.println(&mut out, "opened: {}", plain.slice(0, 14) ?? "")?

    sealed[0] = sealed[0] ^ 1  // a flipped bit
    match gcm.open(&nonce, header, &sealed, &tag, &mut plain) {
        Ok(_) => io.println(&mut out, "tampering went unnoticed")?,
        Err(aes.CryptoError.AuthFailed) => io.println(&mut out, "tampering detected")?,
        Err(e) => return Err(e),
    }
    Ok()
}
```

```console
$ charmi run 40-crypto.charmi
a die roll is below 6: true
copies are equal: true
ciphertext differs: true
opened: attack at dawn
tampering detected
```

- A nonce is a number used once per message; the tag is the check value `seal` produces and `open` verifies; the
  header is data that is authenticated but sent in the clear.
- A `Secret` is linear, wiped when released, and cannot be printed: `io.println` of one is a compile error.
  `expose()` reads the bytes, so a review can grep for every use.
- Never reuse a nonce with one key. Fill a fresh one from `env.random()` for each message.
- `open` checks the tag before it releases anything, and wipes the output on failure: `CryptoError.AuthFailed`
  means the message or header was changed.
- Compare tags and tokens with `ct.eq`, never `==`: it takes the same time wherever the bytes differ.
- Every cipher is linear: `deinit()` it, or write `defer x.deinit()`.

Previous: [Hashing](39-hashing.md) | [Index](README.md) | Next: [Compression](41-compression.md)
