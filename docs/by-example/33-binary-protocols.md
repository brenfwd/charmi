# 33. Binary protocols

`std.wire` derives the binary form of a message from its struct. One `Protocol` value states the byte order,
varint kind and length prefixes; `@wire.field(..)` marks fields that differ.

```charmi
import std.io
import std.wire
import std.wire.*

// One value states the protocol's defaults; `@wire.field(..)` marks fields that differ.
pub const MC = Protocol {
    endian: .Big,
    varint: VarKind.LEB_LENIENT,
    bools: .Strict,
    prefix: .Varint,
    max_len: 32767
}

pub const Handshake = struct {
    @wire.field(.Varint) pub version: i32,
    @wire.field(.Str, max = 255) pub host: []u8,  // decoding gives a view into the input: no allocation
    pub port: u16,  // big-endian, as the protocol says
    pub secure: bool,
}

// A DNS header's flag word: consecutive `@wire.bits(n)` fields share bytes, most significant bit first.
pub const Flags = struct {
    @wire.bits(1) pub qr: bool,
    @wire.bits(4) pub opcode: u8,
    @wire.bits(4) pub other: u8,  // AA TC RD RA, kept together here
    @wire.bits(3) pub z: u8,
    @wire.bits(4) pub rcode: u8,
}

// A type byte and a length elsewhere in the header pick and bound the body; encode fills both in.
pub const Body = enum {
    @wire.when(1) Ping(u32),
    @wire.when(2) @wire.field(.CStr, max = 32) Text([]u8),  // NUL-terminated
    @wire.otherwise Unknown([]u8),  // any other type: its bytes, kept
}

pub const Packet = struct {
    pub kind: u8 = 0,
    pub len: u16 = 0,
    @wire.tagged_by("kind") @wire.sized_by("len") pub body: Body,
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let h = Handshake { version: 765, host: "localhost", port: 25565, secure: true }

    var buf = Out.init(env.allocator())
    defer buf.deinit()
    encode(MC, &h, &mut buf)?
    let bytes = buf.as_slice()
    out.print("{} bytes:", bytes.len)?
    for b in bytes { out.print(" {:02x}", b)? }
    out.println("")?

    let back = decode(MC, Handshake, bytes)?  // checks every length and the bytes left over
    out.println("decoded: {} {}:{} secure={}", back.version, back.host, back.port, back.secure)?

    match decode(MC, Handshake, bytes.slice(0, 5) ?? "") {  // a truncated message is an error value
        Ok(_) => out.println("unexpected")?,
        Err(e) => out.println("error: {}", e)?,
    }

    let f = decode(MC, Flags, &[0x81u8, 0x83])?
    out.println("flags: qr={} opcode={} rcode={}", f.qr, f.opcode, f.rcode)?

    buf.clear()
    encode(MC, &Packet { body: Body.Text("hi") }, &mut buf)?  // `kind` and `len` are derived
    out.print("packet:")?
    for b in buf.as_slice() { out.print(" {:02x}", b)? }
    out.println("")?
    match decode(MC, Packet, buf.as_slice())?.body {
        Body.Text(t) => out.println("text: {}", t)?,
        _ => out.println("other")?,
    }
    Ok()
}
```

```console
$ charmi run 33-binary-protocols.charmi
15 bytes: fd 05 09 6c 6f 63 61 6c 68 6f 73 74 63 dd 01
decoded: 765 localhost:25565 secure=true
error: `Handshake.host`: the input ends at byte 5 (7 more bytes needed)
flags: qr=true opcode=0 rcode=3
packet: 02 00 03 68 69 00
text: hi
```

- Decoding never allocates and never panics: strings are views of the input and every length is checked.
- Errors name the field path and the byte offset.
- `@packet(id)` on structs and an enum of them give `dispatch` by packet id. Also `@wire.field(.Varint)`,
  `.Bytes`, `.Rest`, `.List`, `.Sub`, `?T` with `@since(v)` or `@wire.present_if("flag")`, and custom codecs
  (docs/std.md).
- A body picked and bounded by header fields elsewhere: `@wire.tagged_by("kind")` over an enum whose variants say
  `@wire.when(n)` (one `@wire.otherwise` keeps unknown types), `@wire.sized_by("len", plus = N)`, and
  `@wire.counted_by("n")` for a `Seq`; encode derives `kind`, `len` and `n`, so they cannot disagree with the body.

Previous: [JSON](32-json.md) | [Index](README.md) | Next: [Stream pipelines](34-stream-pipelines.md)
