# 39. Hashing

`std.hash` (CRC-32, SipHash, FxHash) and `std.crypto` (SHA-256, and SHA-1 and MD5 in `std.crypto.legacy`) share one
shape: `init`, `update` any number of times, `finish`, plus a one-shot function in each module. Hashers are plain data: no allocator, nothing to close.

```charmi
import std.crypto
import std.crypto.legacy
import std.hash
import std.io

pub fn main(env: &Env) !void {
    var out = env.stdout()

    // One-shot: SHA-2 lives in std.crypto (aws-lc, statically linked); `hex` prints the digest.
    let digest = crypto.hash.sha256("hello")
    out.println("sha256: {}", digest.hex())?

    // Streaming: update as often as you like. `finish` consumes the hasher.
    var h = crypto.Sha256.init()
    h.update("hel")
    h.update("lo")
    out.println("streamed equals one-shot: {}", h.finish().eq(&digest))?

    // Every hasher is an `io.Writer`: formatted output can go straight into it.
    var w = crypto.Sha256.init()
    w.print("hel{}", "lo")?
    out.println("as a writer: {}", w.finish().eq(&digest))?

    out.println("crc32: {:x}", hash.crc32.crc32("hello"))?
    let old = legacy.md5("hello")  // MD5 and SHA-1 are for old protocols only
    out.println("md5: {}", old.hex())?

    // Fast non-cryptographic hashes for tables. SipHash takes a key, so attackers cannot predict it.
    let key: [16]u8 = [7u8] ** 16
    out.println("siphash24: {:x}", hash.siphash.siphash24(&key, "hello"))?
    out.println("fxhash: {:x}", hash.fxhash.fxhash("hello"))?

    // The non-cryptographic hashes are plain data, so they also run at compile time.
    const EMPTY = hash.crc32.crc32("hello")
    out.println("crc32 at compile time: {:x}", EMPTY)?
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
crc32 at compile time: 3610a686
```

- `finish` consumes a SHA hasher (copy it first to keep hashing); the `std.hash` hashers borrow it.
- A hasher is an `io.Writer`, so it can be the target of `io.print` or a copy loop.
- Use SHA-256 for integrity, [`std.crypto`](40-crypto.md) for secrets. SHA-1 and MD5 (`std.crypto.legacy`) are broken
  and exist for old protocols only; `std.hash` has no cryptographic hashes. For hash tables, SipHash with a random key
  (`env.random().siphash_key()`) resists attackers and
  FxHash is the fast choice when the keys are trusted.
- `digest.hex()` prints any digest. The `std.hash` functions run at compile time, as `const EMPTY` shows; aws-lc's do
  not.

Previous: [Time and clocks](38-time-and-clocks.md) | [Index](README.md) | Next: [Cryptography](40-crypto.md)
