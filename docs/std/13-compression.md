## Compression

`std.compress` reads and writes DEFLATE data in the zlib and gzip formats.  The DEFLATE, zlib, gzip and zip code is
written in safe Charmi -- no C library --
so decoding hostile input cannot crash, and the bytes are the same on every
platform (LZ4 is the vendored reference C, below).

```charmi
import std.compress.zlib

fn round_trip(alloc: Allocator, data: []u8) !void {
    var z = List(u8).init(alloc)
    defer z.deinit()
    zlib.compress(alloc, data, 6, &mut z)?               // level 0..9: a Range(u8, 0, 10)
    var back = List(u8).init(alloc)
    defer back.deinit()
    zlib.decompress(z.as_slice(), &mut back, data.len)?  // at most data.len bytes out
}
```

* `zlib`, `gzip` and the raw `deflate` / `inflate` modules each have a
  one-shot `compress(alloc, data, level, out)` / `decompress(data, out,
  limit)` that appends to a `List(u8)`.  On an error `out` is left as it
  was.  `gzip.decompress` decodes every member of a file.
* `limit` is the most output the data may produce; more is
  `InflateError.LimitExceeded`.  Pass a message's declared length, so a
  "zip bomb" cannot make you allocate more than that.
* Every failure is an `InflateError` value: `Truncated`, `BadBlockType`,
  `BadStoredLength`, `BadCodeLengths`, `BadSymbol`, `BadDistance`,
  `BadHeader`, `ChecksumMismatch`, `LimitExceeded`, `OutOfMemory`.
* For data that arrives in pieces, `inflate.Inflater.init_format(alloc,
  inflate.Format.Zlib)?` and `d.feed(piece, &mut out, limit)?` give a `Progress` (bytes
  consumed, `Done` or `NeedInput`); `deflate.Deflater.init(alloc, level)?`
  has `write`, `flush` (everything so far becomes decodable) and `finish`,
  which hands the encoder back if `out` cannot grow.  Both are linear:
  release them with `deinit()` (an `errdefer d.deinit()` covers `?`).
* Many messages, one decoder: keep `var d = zlib.decoder(alloc)?` and call
  `zlib.decompress_with(&mut d, msg, &mut out, limit)?` per message (raw:
  `d.decompress(msg, &mut out, limit)?`, which returns the bytes used); each
  call resets the decoder and keeps its 44 KiB of state (`d.reset()` by hand
  for `feed`).  std.pipe's `Zlib` / `Deflate` layers keep one per direction.
* `zlib.ZlibReader.init(dyn io.Reader(&mut file), zlib.decoder(alloc)?)`
  is an `io.Reader` of the decompressed data and `zlib.ZlibWriter.init(dyn
  io.Writer(&mut file), deflate.Deflater.init(alloc, 6)?)` an `io.Writer`
  that compresses (`close()` ends the stream).  Their errors are
  `IoError`s: a cut-off stream is `EndOfStream`, corrupt data `Os(EINVAL)`,
  and an error is final.  The reader reads `inner` to its end: a zlib
  stream must end there (more bytes are `Os(EINVAL)`), a gzip decoder
  (`inflate.Inflater.init_format(alloc, inflate.Format.Gzip)?`) reads every
  member, and a raw decoder stops at the stream's end.
  Read a `ZlibReader` with `io.read_to_end(zlib.ZlibReader, &mut r, &mut
  out)` rather than through a `dyn io.Reader`, which the recursion check
  refuses (P0201).
* Many small messages, one encoder: keep `var e = zlib.encoder(alloc, 6)?` and call `zlib.compress_with(&mut e,
  msg, &mut out)?` per message (raw: `deflate.compress_with`).  The encoder's 340 KiB state is allocated once and
  is fresh again after every call (a hash-head clear, no allocation); the output is the bytes `compress` gives.
* `zip.Archive` reads zip archives (safe by default, `zip.Limits`); `zip.Writer` builds them: `var w =
  zip.Writer.init(alloc, zip.WriteOptions { level: 6, mtime: t })`, `w.put(name, data)?` (deflated when that is
  smaller, else stored), `w.put_dir(name)?`, `w.put_with(name, data, kind, mode)?`, `w.finish()?`, then
  `w.as_slice()`.  Names must pass `zip.is_safe_name` and not repeat (ASCII case folded), so what a `Writer` makes
  `Archive.open` accepts; the same input gives the same bytes.  No ZIP64: 4 GiB or 65535 entries are refused.
* `std.compress.lz4` is LZ4 over the vendored reference C (BSD-2-Clause, static): `compress_block` /
  `compress_block_hc(data, level, out)` and `decompress_block(block, size, out)` (a block does not carry its size;
  `compress_prefixed` / `decompress_prefixed(data, limit, out)` do), and the `.lz4` frame format with
  `compress_frame(data, level, out)` and `decompress_frame(src, limit, out)` (concatenated frames, total output
  capped by `limit`).  Errors are `Lz4Error`: `Corrupt`, `EndOfInput`, `TooLarge`, `OutOfMemory`.
* `adler32.adler32(data)` (and the streaming `Adler32`) is zlib's
  checksum; gzip's CRC-32 is `std.hash.crc32`.  Both run at compile time
  too.

See examples/39_compress.charmi.

