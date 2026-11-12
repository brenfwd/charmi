# 41. Compression

`std.compress` reads and writes DEFLATE data in the zlib and gzip formats, written in safe Charmi: no C library,
and decoding hostile input cannot crash. Each module has a one-shot `compress` and `decompress` that append to
a `List(u8)`.

```charmi
import std.collections.List
import std.compress.gzip
import std.compress.inflate
import std.compress.zlib
import std.io
import std.mem

const LINE = "No panics in safe code: every failure is a value, never a crash. "

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let alloc = env.allocator()

    var data = List(u8).init(alloc)  // 15 repetitions of a line: very compressible
    defer data.deinit()
    for _ in 0u32..15u32 { data.extend_from_slice(LINE)? }
    let text = data.as_slice()

    // `compress` appends to a `List(u8)`; the level is 0 to 9.
    var z = List(u8).init(alloc)
    defer z.deinit()
    zlib.compress(alloc, text, 6, &mut z)?
    io.println(&mut out, "zlib: {} -> {} bytes", text.len, z.len())?

    // `decompress` takes a limit: the most output the data may produce.
    var back = List(u8).init(alloc)
    defer back.deinit()
    zlib.decompress(z.as_slice(), &mut back, text.len)?
    io.println(&mut out, "round trip equal: {}", mem.eql(u8, back.as_slice(), text))?

    // gzip has the same two functions (and decodes every member of a file).
    var gz = List(u8).init(alloc)
    defer gz.deinit()
    gzip.compress(alloc, text, 9, &mut gz)?
    back.clear()
    gzip.decompress(gz.as_slice(), &mut back, text.len)?
    io.println(&mut out, "gzip: {} -> {} bytes, back to {}", text.len, gz.len(), back.len())?

    // Hostile input is a value, not a crash: a stream that would expand past the limit is refused.
    back.clear()
    match zlib.decompress(z.as_slice(), &mut back, 100) {
        Ok(_) => io.println(&mut out, "no error?")?,
        Err(inflate.InflateError.LimitExceeded) => io.println(
            &mut out,
            "limit of 100 bytes: LimitExceeded",
        )?,
        Err(e) => return Err(e),
    }

    // Corrupt data too: flip a byte in the middle.
    var bad = List(u8).init(alloc)
    defer bad.deinit()
    bad.extend_from_slice(z.as_slice())?
    let Some(b) = bad.get_mut(10) else { return Ok() }
    *b = 255
    back.clear()
    match zlib.decompress(bad.as_slice(), &mut back, text.len) {
        Ok(_) => io.println(&mut out, "corruption went unnoticed")?,
        Err(_) => io.println(&mut out, "corrupt data: an error, not a crash")?,
    }
    Ok()
}
```

```console
$ charmi run 41-compression.charmi
zlib: 975 -> 80 bytes
round trip equal: true
gzip: 975 -> 92 bytes, back to 975
limit of 100 bytes: LimitExceeded
corrupt data: an error, not a crash
```

- The level runs from 0 (stored) to 9 (smallest). The result is the same bytes on every platform.
- `decompress` takes a `limit`, the most output the data may produce. Pass the declared size of the message, so
  a "zip bomb" cannot make you allocate more than that.
- Every failure is an `InflateError` value (`Truncated`, `ChecksumMismatch`, `LimitExceeded`, ...). On an error
  `out` is left as it was.
- `inflate.Inflater` and `deflate.Deflater` handle data that arrives in pieces, and `ZlibReader` / `ZlibWriter`
  wrap an `io.Reader` / `io.Writer` ([`std.md`](../std.md#compression-phase-6e)).

Previous: [Cryptography](40-crypto.md) | [Index](README.md) | Next: [Vectors and SIMD](42-simd.md)
