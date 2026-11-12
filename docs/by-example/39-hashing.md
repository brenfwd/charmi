# 39. Hashing

`std.hash` has SHA-256, SHA-1, MD5, CRC-32, SipHash and FxHash with one shape: `init`, `update` any number of
times, `finish`, plus a one-shot function in each module. Hashers are plain data: no allocator, nothing to close.

```charmi
import std.hash
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()

    // One-shot: every hash module has a function that takes the bytes.
    let digest = hash.sha256.digest("hello")
    io.println(&mut out, "sha256: {}", hash.to_hex(32, &digest))?  // a digest is a `[32]u8`

    // Streaming: update as often as you like. `finish` borrows, so you can keep hashing.
    var h = hash.Sha256.init()
    h.update("hel")
    h.update("lo")
    io.println(&mut out, "streamed equals one-shot: {}", h.finish() == digest)?

    // Every hasher is an `io.Writer`: formatted output can go straight into it.
    var w = hash.Sha256.init()
    io.print(&mut w, "hel{}", "lo")?
    io.println(&mut out, "as a writer: {}", w.finish() == digest)?

    io.println(&mut out, "crc32: {:x}", hash.crc32.crc32("hello"))?
    let md5 = hash.md5.digest("hello")  // MD5 and SHA-1 are for old protocols only
    io.println(&mut out, "md5: {}", hash.to_hex(16, &md5))?

    // Fast non-cryptographic hashes for tables. SipHash takes a key, so attackers cannot predict it.
    let key: [16]u8 = [7u8] ** 16
    io.println(&mut out, "siphash24: {:x}", hash.siphash.siphash24(&key, "hello"))?
    io.println(&mut out, "fxhash: {:x}", hash.fxhash.fxhash("hello"))?

    // Hashes are plain data, so they also run at compile time.
    const EMPTY = hash.sha256.digest("")
    io.println(&mut out, "sha256 of nothing starts with {:x}", EMPTY[0])?
    Ok()
}
```

```console
$ charmi run 39-hashing.charmi
sha256: 2cf24dba5fb0a30e26e83b2ac5b9e29e1b161e5c1fa7425e73043362938b9824
streamed equals one-shot: true
as a writer: true
crc32: 3610a686
md5: 5d41402abc4b2a76b9719d911017c592
siphash24: 14573cb368637a4e
fxhash: fb2dd66d230931c9
sha256 of nothing starts with e3
```

- `finish` does not consume the hasher, so a prefix's digest costs nothing and hashing can continue.
- A hasher is an `io.Writer`, so it can be the target of `io.print` or a copy loop.
- Use SHA-256 for integrity, [`std.crypto`](40-crypto.md) for secrets. SHA-1 and MD5 are broken and exist for old
  protocols only. For hash tables, SipHash with a random key (`env.random().siphash_key()`) resists attackers and
  FxHash is the fast choice when the keys are trusted.
- `hash.to_hex(N, &digest)` prints any digest. The same functions run at compile time, as `const EMPTY` shows.

Previous: [Time and clocks](38-time-and-clocks.md) | [Index](README.md) | Next: [Cryptography](40-crypto.md)
