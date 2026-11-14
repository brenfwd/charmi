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

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let h = Handshake { version: 765, host: "localhost", port: 25565, secure: true }

    var buf = Out.init(env.allocator())
    defer buf.deinit()
    encode(MC, &h, &mut buf)?
    let bytes = buf.as_slice()
    io.print(&mut out, "{} bytes:", bytes.len)?
    for b in bytes { io.print(&mut out, " {:02x}", b)? }
    io.println(&mut out, "")?

    let back = decode(MC, Handshake, bytes)?  // checks every length and the bytes left over
    io.println(
        &mut out,
        "decoded: {} {}:{} secure={}",
        back.version,
        back.host,
        back.port,
        back.secure,
    )?

    match decode(MC, Handshake, bytes.slice(0, 5) ?? "") {  // a truncated message is an error value
        Ok(_) => io.println(&mut out, "unexpected")?,
        Err(e) => io.println(&mut out, "error: {}", e)?,
    }

    let f = decode(MC, Flags, &[0x81u8, 0x83])?
    io.println(&mut out, "flags: qr={} opcode={} rcode={}", f.qr, f.opcode, f.rcode)?
    Ok()
}
```

```console
$ charmi run 33-binary-protocols.charmi
15 bytes: fd 05 09 6c 6f 63 61 6c 68 6f 73 74 63 dd 01
decoded: 765 localhost:25565 secure=true
error: `Handshake.host`: the input ends at byte 5 (7 more bytes needed)
flags: qr=true opcode=0 rcode=3
```

- Decoding never allocates and never panics: strings are views of the input and every length is checked.
- Errors name the field path and the byte offset.
- `@packet(id)` on structs and an enum of them give `dispatch` by packet id. Also `@wire.field(.Varint)`,
  `.Bytes`, `.Rest`, `.List`, `.Sub`, `?T` with `@since(v)` or `@wire.present_if("flag")`, and custom codecs
  (docs/std.md).

Previous: [JSON](32-json.md) | [Index](README.md) | Next: [Stream pipelines](34-stream-pipelines.md)
