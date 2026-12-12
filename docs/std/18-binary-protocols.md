## Binary protocols: `std.wire`

`std.wire` derives the wire form of a message from its struct: the field types,
one `Protocol` value that states every default, and `@wire.field(..)` annotations where a field differs.  Decoding never
panics and never allocates unless the message asks: `[]u8` strings and byte strings are views of the input, a `String`
field is a copy (`decode_owned` / `decode_packet_owned` take the allocator; the plain decodes of such a message are a
compile error naming the owned one), every length is checked against its
limit and the remaining input before anything is sliced, and every failure is an `Error` value naming the field
path and the byte offset.  Nothing in std.wire names a socket: it reads a `[]u8` (a datagram, a frame, a file) and
appends to an `Out` buffer.

```charmi
import std.heap
import std.str.fmt
import std.wire
import std.wire.*

pub const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767, unit: .Utf16 }

pub const Handshake = struct {
    @wire.field(.Varint) pub version: i32,
    @wire.field(.Str, max = 255) pub host: []u8,   // a view into the payload
    pub port: u16,                                          // big-endian: the protocol says so
    @wire.field(.Varint) pub next: i32,
}

let h = decode(MC, Handshake, payload)?        // Error!Handshake; bytes left over are TrailingBytes
var out = Out.init(env.allocator())            // any allocator; `Out.init_capacity(alloc, n)?` and `out.reserve(n)?` pre-allocate
defer out.deinit()
encode(MC, &h, &mut out)?                      // `encode(MC, Handshake, &h, &mut out)` also works
let bytes = out.as_slice()                     // the message

match decode(MC, Handshake, bytes.slice(0, 5) ?? "") {
    Ok(_) => {},
    Err(e) => fmt("bad handshake: {}\n", e).write_to(w)?,   // `Handshake.port`: the input ends at byte 5 (1 more byte needed)
}
```

Test inputs are byte arrays or strings: `&[0x02u8, 0xc3, 0xa9]` (the `u8` on the first element types the array) or
`"\x03abc"`; a truncated input is `bytes.slice(0, n) ?? ""` (indexing a range is not bounds-checked away).

`import std.wire.*` brings `Protocol`, `decode` and the rest into scope; `import std.wire` binds the module, so the
annotations are written through it (`@wire.field`, `@wire.packet`, `@wire.since`, `@wire.until`).

**The protocol** (the first five fields have no default; each is stated):

| field | values | meaning |
| --- | --- | --- |
| `endian` | `.Big`, `.Little` | byte order of fixed-width integers and floats |
| `varint` | `VarKind.LEB`, `VarKind.LEB_LENIENT`, or `VarKind { enc, overlong }` | the kind `@wire.field(.Varint)` fields and `.Varint` length prefixes use |
| `bools` | `.Strict` (0 / 1, else `BadBool`), `.Nonzero` | how a `bool` byte decodes (encode writes 0 / 1) |
| `prefix` | `.Varint`, `.U8`, `.U16`, `.U32` | the length prefix of `.Str` / `.Bytes` / `.List` / `.Sub` fields without their own |
| `max_len` | a `usize` | the limit of every length without its own `max` |
| `unit` | `.Bytes` (default), `.Scalars`, `.Utf16` | what the `max` of a `.Str` field without its own `unit` counts |
| `id` | an integer type (default `i32`) | the type a `@wire.packet` id is written as, a varint of this type; an id that does not fit is a compile error |
| `enum_var` | `Some(T)`, or `None` (default) | the integer type a varint enum value is written as; `None` picks `i32` for enums up to 2 bytes and `i64` for wider ones |

**Representations** (each has a test in tests/run/wire_*.charmi):

| field type | `@wire.field` | wire form |
| --- | --- | --- |
| integer up to 64 bits | none or `.Fixed` / `.Be` / `.Le` | `T.size` bytes in the protocol's / the given byte order |
| integer up to 64 bits | `.Varint` / `.Leb` / `.Sleb` / `.Zigzag` | a varint (below) |
| `f32`, `f64` | none or `.Fixed` / `.Be` / `.Le` | the IEEE 754 bit pattern in that order (NaN payloads kept) |
| `bool` | none | one byte, decoded per `bools` |
| `[]u8` | `.Str, max = N, unit = .Bytes / .Scalars / .Utf16, prefix = ..` | a length prefix, then valid UTF-8 of at most `N` units |
| `String` | none (`.Str`), or `.Str, max = N, unit = .., prefix = ..` | as `[]u8` `.Str`; decoded as an owned copy (`decode_owned`, `decode_packet_owned`), so the message outlives its bytes |
| `[]u8` | `.Bytes, max = N, prefix = ..` | a length prefix, then at most `N` bytes |
| `[]u8` | `.Rest` (last field only), `max = N` optional | every remaining byte of the message (at most `N`: `TooLong`) |
| `[]u8` | `.CStr, max = N` | at most `N` bytes, then a NUL (C strings: Postgres, SOCKS); a NUL inside is `Invalid` on encode |
| an enum with payloads, `@wire.tagged_by("kind")` or `"header.kind"` | variants: `@wire.when(n)`, `@wire.otherwise` | the variant whose tag the earlier field (or bit field / nested header field) holds (below) |
| any of the above with `@wire.sized_by("len", plus = N)` | as the type takes | exactly the earlier fixed-width `len` minus `N` bytes (a `[]u8`: all of them) |
| `wire.Seq` (decode) / `[]T` (encode) with `@wire.counted_by("n")` | `.List, item = ..` optional | the earlier integer `n` items, no prefix |
| a struct | none | its fields in order (paths `Outer.inner.x`) |
| a struct | `.Sub, max = N, prefix = ..` | a length prefix (bytes), then the struct, which must fill exactly that length |
| an enum without payloads | none, `.Fixed` / `.Be` / `.Le`, a varint kind | its discriminant (`e as i64`, `= N` values kept): fixed at the enum's size (1 byte for `enum` / `enum(u8)`, 2 for `enum(u16)`), or a varint (`i32`; `i64` for `enum(u32)` and wider); an unknown value is `BadEnum` |
| `?T` | `T`'s annotation | a presence `bool` (per `bools`), then `T` when present |
| `?T` with `@wire.since(v)` / `@wire.until(v)` | `T`'s annotation | no presence byte: `T` exactly when the version is in range |
| `?T` with `@wire.present_if("flag")` | `T`'s annotation | no presence byte: `T` exactly when the earlier field `flag` (a `bool`, integer or plain enum) is nonzero |
| integer, `bool`, plain enum with `@wire.bits(n)` | none | `n` bits of a run of consecutive bit fields (below) |
| `[N]u8` | none | `N` raw bytes |
| `[N]T` (`N` > 0) | the elements' annotation | `N` elements, one after the other (no count) |
| `[]T` (encode) | `.List, max = N, prefix = .., item = <kind>` | a count prefix (items, at most `N`), then each item (`item`: the items' kind, e.g. `.Varint`) |
| a type with `wire_decode` / `wire_encode` | none | whatever its codec reads and writes (custom codecs, below) |

`@wire.field` on an enum *type* (`@wire.field(.Varint) pub const GameMode = enum { .. }`) is the default of every field of that
type; a field's own `@wire.field` wins.  `max_bytes = K` on a varint field caps it below its type's `ceil(bits / 7)` bytes
(a legacy protocol's 3-byte frame length); on `.Str`, `.Bytes`, `.List` and `.Sub` it caps a varint length prefix (MQTT's
4-byte "remaining length": `@wire.field(.Sub, max = 268435455, max_bytes = 4)`).  A longer varint is `VarIntTooLong` on decode, and encoding a value
that needs more is `VarIntTooLong` too (nothing is written).  Decoding a `[]T` list (`T` not `u8`)
is a compile error: it would need storage, and std.wire decodes without allocating; declare the field as
`wire.Seq(PROTO, T, MAX)` instead (a plain field, no `@wire.field`): decoding validates the items once and keeps a
borrowed view, `len()` counts them and `iter()` decodes them again one by one (nothing allocates, nothing fails while
iterating); or decode a fixed count as `[N]T`, or take `.Rest` and `read` the items in a loop.

`wire.Uuid { hi, lo }` is a ready-made 16-byte field (most significant byte first whatever the protocol's `endian`), `wire.zigzag(i64) u64` / `wire.unzigzag(u64) i64` are the zigzag mapping for a codec of your own, and `wire.packet_id(P)` / `wire.is_message(T)` ask a type for its packet id and whether it is a message.  `wire.compat_shape(T)` is the text a compatibility lock records (chapter 19).

A `[]u8` field must say which (`.Str`, `.Bytes` or `.Rest`); a `max` it leaves out is the protocol's `max_len`.  Any
other field type (an enum with payloads, a pointer), a parameter a kind does not take (`max` on an integer, `unit` on
`.Bytes`, `item` outside `.List`, `max_bytes` on a fixed-width field), `@wire.since` on a field that is not `?T`, `.Rest`
before the last field (also a struct ending in `.Rest`) and a linear field are compile errors naming the field path
(one C0005 each).

**Bit fields**.  `@wire.bits(n)` on consecutive integer, `bool` (`n` = 1) or plain-enum fields packs them
into a run of whole bytes, from the most significant bit of the run's first byte (network bit order: DNS, WebSocket,
IP, MQTT).  Decode reads each field's bits unsigned (a signed field is sign-extended; an enum value no variant has is
`BadEnum`); encode writes them and rejects a value that does not fit with `OutOfRange` ("`Flags.opcode`: value 16
is outside 0..15 (4 bits, at byte 2)").  A run that does not fill whole bytes is a compile error naming its last field and the
reserved field to add.  A reserved gap is a field of its own (encode writes what it holds):

```charmi
pub const Flags = struct {                  // DNS: QR opcode(4) AA TC RD RA Z(3) RCODE(4)
    @wire.bits(1) pub qr: bool,   @wire.bits(4) pub opcode: u8,
    @wire.bits(1) pub aa: bool,   @wire.bits(1) pub tc: bool,
    @wire.bits(1) pub rd: bool,   @wire.bits(1) pub ra: bool,
    @wire.bits(3) pub z: u8,      @wire.bits(4) pub rcode: u8,
}
```

**Conditional fields.**  `@wire.present_if("mask")` on a `?T` field: no presence byte; the field is there when the
earlier field `mask` is nonzero (`true`, a nonzero integer or discriminant).  Encode writes the value when the flag
is set (`None` there is `Missing`, "`WsHead.key`: no value, but `mask` is set, so the field is present") and nothing
when it is not: a `Some` there is `Unexpected` ("has a value, but `mask` is clear, so the field is absent"; a
`@wire.since` / `@wire.until` field outside its versions is still dropped silently, since one struct serves every
version).  The flag must be an earlier field of the same struct, or `"outer.flag"`: the field `flag` of an earlier
struct field `outer` (a compile error says so; MQTT PUBLISH's `qos` lives in a fixed-header struct and the packet id
is `@wire.present_if("header.qos") pub id: ?u16`, see tests/run/wire_bits.charmi `MqttPublish`):

```charmi
pub const WsHead = struct {                 // WebSocket: FIN RSV(3) opcode(4) MASK len(7), then the masking key
    @wire.bits(1) pub fin: bool,  @wire.bits(3) pub rsv: u8,  @wire.bits(4) pub op: Opcode,
    @wire.bits(1) pub mask: bool, @wire.bits(7) pub len: u8,
    @wire.present_if("mask") pub key: ?[4]u8,
}
```

**Linked fields: tags, sizes and counts that live elsewhere.**  Real headers keep a body's type, size
or count away from it: Postgres's type byte and self-counting length, DNS's `rtype` and `rdlength` around `class` and
`ttl`, its four section counts in the header.  The dependent field names its source, an earlier integer field of the
same struct; decode reads the source first and uses it, encode **derives** it (a tag from the variant, a count from the
list, a size patched in once the field is written), so the struct's value never disagrees with its body.  Give the
source a default (`= 0`) and a struct literal leaves it out:

```charmi
pub const Backend = enum {                  // Postgres: the type byte picks the body
    @wire.when(b'Z' as i64) Ready(u8),
    @wire.when(b'C' as i64) @wire.field(.CStr, max = 64) Complete([]u8),
    @wire.when(b'1' as i64) ParseComplete,   // no payload, no bytes
    @wire.otherwise Unknown([]u8),              // every other tag, its bytes kept
}
pub const Message = struct {
    pub kind: u8 = 0,
    pub len: u32 = 0,                       // counts itself: plus = 4
    @wire.tagged_by("kind") @wire.sized_by("len", plus = 4) pub body: Backend,
}
pub const Dns = struct {
    pub id: u16, pub flags: Flags,
    pub qd: u16 = 0, pub an: u16 = 0,
    @wire.counted_by("qd") pub questions: wire.Seq(DNS, Question, 64),
    @wire.counted_by("an") pub answers: wire.Seq(DNS, Record, 512),
}
```

A variant's tag is `@wire.when(n)` or its payload struct's `@wire.packet(id)`; a payload takes its `@wire.field` from
the variant, and a plain `[]u8` payload takes the rest of the field's bytes.  An unknown tag is `UnknownId` ("`Startup.req`:
unknown tag 122 (at byte 8)") unless one `[]u8` variant is `@wire.otherwise`, which keeps it (encode writes the struct's
tag for it).  A sized field must fill its size exactly (`TrailingBytes`); a size under `plus` is `TooShort`; a derived
size or count that does not fit its source is `OutOfRange`.  `@wire.tagged_by` also accepts a `@wire.bits` field (`@wire.tagged_by("kind")`), a `bool` or plain-enum tag, or a
dotted `"header.kind"` field inside an earlier free struct (matching `@wire.present_if`): encode derives the tag into
its bit slot (or a copy of the nested header) and checks every `@wire.when(n)` fits the bit width at compile time
(e.g. a Minecraft command node packing its 2-bit kind alongside flags in one byte, tests/run/wire_tagged_bits.charmi):

```charmi
pub const NodeFlags = struct {
    @wire.bits(4) pub extra: u8 = 0,
    @wire.bits(1) pub has_redirect: bool = false,
    @wire.bits(1) pub executable: bool = false,
    @wire.bits(2) pub kind: u8 = 0,
}
pub const CommandNode = struct {
    pub flags: NodeFlags,
    @wire.present_if("flags.has_redirect") pub redirect: ?u16,
    @wire.tagged_by("flags.kind") pub body: Body,
}
```

Compile errors at the field, each with its fix: a source
that is missing, later, the wrong type, a `@wire.bits` field under `sized_by` / `counted_by`, or (for `sized_by`,
patched in place) a varint; a `@wire.when(n)` outside its source's type or bit width; a variant without a tag; an
`@wire.otherwise` that is not `[]u8`.  A `counted_by` count is still capped by the `Seq`'s `max` (`TooLong`).
tests/run/wire_tagged.charmi decodes captured Postgres and DNS EDNS(0) bytes and re-encodes them byte-exact.

**Varints**.  `VarKind { enc, overlong }`: `enc` is `.Leb` (the value's two's-complement bit pattern in
7-bit groups, least significant first: unsigned LEB128, and a legacy protocol's VarInt / VarLong, where a negative number
takes the maximum length), `.Sleb` (signed LEB128) or `.Zigzag` (protobuf `sint32` / `sint64`).  A field of `N` bits
takes at most `ceil(N / 7)` bytes (5 for `i32`, 10 for `i64`); one more is `VarIntTooLong`, a cut-off one
`Truncated`.  `overlong` says what decode does with an encoding longer than its value needs (`0x80 0x00` for 0) or
with bits beyond the field's width in the last byte: `.Accept` ignores them (`VarKind.LEB_LENIENT`, what a legacy protocol's
VarInt does), `.Reject` is `VarIntTooLong` (`VarKind.LEB`).  Encode always writes the shortest form.  `.Leb`,
`.Sleb` and `.Zigzag` on a field use the protocol's `overlong`; they always reject a value outside the field's range
(they are not wrap encodings).  Write `.Varint` for "the protocol's varint" (what most fields want); `.Leb`, `.Sleb`
and `.Zigzag` name an encoding the protocol's default is not (protobuf: `.Varint` for `int32`, `.Zigzag` for
`sint32`).  `VarIntTooLong`'s offset is the varint's first byte.  A `.Varint` length prefix is read as an `i32`: a
negative length is `Negative`, never a huge `usize`.

**Strings and limits.**  `max` counts `unit`s: bytes (the default), Unicode scalars or UTF-16 code units (Java's and
a legacy protocol's `String.length()`: a character outside the BMP is two).  Decode checks the prefix against a byte cap
first (`max`, `4 * max` scalars, `3 * max` UTF-16 units) and against the remaining input, then validates UTF-8
(`BadUtf8`, never a lossy replace) and checks the unit count exactly; a `TooLong` names what it counts ("length 7
bytes exceeds max 6 bytes" for the byte cap, "length 3 UTF-16 units exceeds max 2 UTF-16 units" for the count).  Encode checks the same limit and the prefix's
own range (a 300-byte string under `prefix = .U8` is `TooLong`): an over-long string is an error, never truncated.

**Text length prefix.**  `Protocol.prefix = .Decimal` (or `@wire.field(.Bytes, prefix = .Decimal)`) writes a length as
ASCII digits and CRLF ("11\r\nhello world"): RESP's bulk strings, SMTP/HTTP-style counts.  `In.decimal` / `Out.decimal`
read and write one number for a codec of your own; a non-digit is `Invalid`, a negative length `Negative`, a number that
does not fit `OutOfRange`.

**Errors.**  `Error` is an enum whose variants carry a `Fault` (`field()` the path such as `Login.name`, `offset`,
`value`, `max`): `Truncated` (`value` the bytes still needed), `TooLong` (`value` the length, `max` the limit),
`TooShort` (a frame under its `min`), `Negative`, `VarIntTooLong` (`max` the byte cap that was passed, 0 for not canonical or out of range: "varint is longer than its cap of 3 bytes"), `BadUtf8`, `BadBool` (`value` the byte),
`BadEnum` (`value` the discriminant), `UnknownId` (`value` the packet id), `Invalid` (a custom codec's rejection,
`value` what it says), `OutOfRange` (a `@wire.bits` value on encode, or a `.Decimal` number on decode, that does not fit: `max` the bits, printed as the range -8..7 or 0..15), `TooDeep` (a
recursive custom codec past its depth limit `max`), `Missing` (encode: a versioned or `present_if` field is `None`
where the message has it), `Unexpected` (encode: a `present_if` field has a value but its flag is clear),
`TrailingBytes` (`value` the count), and `OutOfMemory` (encode only).  `e.name()` is the
variant's name (`"TooLong"`) for logs and metrics.  `format` prints "`Login.name`: length 70000 bytes exceeds max
1024 bytes (at byte 3)".  An `Error` holds no reference (the path is copied, at most `PATH_MAX` = 64 bytes), so `?` can carry it
out of the function that owns the input or the `Out`.

**Primitives** (signatures: an `In` read takes `field, data` first, an `Out` write takes the value last; `field` is
a comptime string naming the part in errors):

| `In` (decode) | `Out` (encode) |
| --- | --- |
| `r.byte(field, data) Error!u8` | `out.byte(b)`, `out.raw(bytes)` |
| `r.take(field, data, n) Error![]u8` (a view), `r.rest(data) []u8` (consumed), `r.peek(data) []u8` (left unread), `r.remaining(data) usize` | |
| `r.line(field, data, max, term) Error![]u8` (the bytes before `term`, at most `max`), `r.decimal(field, data, T, term) Error!T` (`-12\r\n`) | |
| `r.prefix_value(field, data, proto, prefix, cap) Error!i64` (a prefix's value, unchecked against any limit) | |
| `r.fixed(field, data, T, endian) Error!T` | `out.fixed(field, T, endian, v)` |
| `r.boolean(field, data, bools) Error!bool` | `out.boolean(field, v)` |
| `r.varint(field, data, T, kind) Error!T`; `r.varint_capped(field, data, T, kind, max_bytes)` | `out.varint(field, T, kind, v)`; `out.varint_capped(field, T, kind, max_bytes, v)` |
| `r.length(field, data, proto, prefix, max) Error!usize`; `r.length_capped(.., prefix, max_bytes, max)` | `out.length(field, proto, prefix, n, max)` |
| `r.bytes(field, data, proto, prefix, max) Error![]u8` | `out.bytes(field, proto, prefix, max, b)` |
| `r.str(field, data, proto, prefix, max, unit) Error![]u8` | `out.str(field, proto, prefix, max, unit, s)` |
| | `out.mark() usize`, `out.prefix_from(field, proto, prefix, max_bytes: ?usize, start, max)` |
| | `out.as_slice()`, `out.len()`, `out.as_mut_slice()` (in-place transforms: a cipher), `out.truncate(start)`, `out.written_mut(start)` (the bytes since a mark, for an in-place transform), `out.capacity()`, `out.clear()`, `out.into_list() List(u8)` |
| `wire.packet_id(P) i64` (a `@wire.packet` struct's id) | |

(`max_bytes` of the `_capped` forms is a `usize`, 0 for none; `prefix_from` takes `?usize` like `Framing`.)

In prose: `In { pos: 0 }` is a read position; every read takes the
message (`r.fixed("Hdr.len", data, u16, .Big)`, `r.varint(field, data, T, kind)`, `r.boolean`, `r.byte`, `r.length`,
`r.bytes`, `r.str`, `r.take`, `r.rest`, `r.remaining(data)`), so a slice it returns borrows `data` alone and the
reader can go on.  `Out` has the mirror methods (`fixed`, `varint`, `boolean`, `length`, `bytes`, `str`, `raw`,
`byte`), plus `mark()` and `prefix_from(field, proto, prefix, max_bytes, start, max)`, which puts the length of
everything written since a mark in front of it.  `read(proto, P, data, &mut r)` decodes one message and leaves the
rest of the input.

**Custom codecs**.  A struct or enum that defines its own wire form has two methods, found by reflection
(no interface to implement; a type may have only one, e.g. a decode-only inbound type):

```charmi
pub const Position = struct {          // a game protocol: x 26 bits, z 26, y 12 in one big-endian u64
    pub x: i32, pub y: i32, pub z: i32,

    pub fn wire_decode(comptime proto: Protocol, r: &mut In, data: []u8, cx: Ctx) Error!Position {
        let v = r.fixed("", data, u64, .Big)?
        Ok(Position { x: signed(v >> 38, 26), y: signed(v & 0xfff, 12), z: signed((v >> 12) & 0x3ffffff, 26) })
    }   // signed(v, bits): the low `bits` bits sign-extended (tests/run/wire_custom.charmi)

    pub fn wire_encode(self: &Self, comptime proto: Protocol, out: &mut Out, cx: Ctx) Error!void {
        let x = self.x.bit_cast(u32) as u64 & 0x3ffffff
        let z = self.z.bit_cast(u32) as u64 & 0x3ffffff
        let y = self.y.bit_cast(u32) as u64 & 0xfff
        out.fixed("", u64, .Big, (x << 38) | (z << 12) | y)
    }
}
```

A custom type is then used like a built-in: as a field, as `?Position`, `[4]Position`, or `.List` items.  The codec
uses the primitives with a field name of `""` (or its own part name, `"count"`): std.wire puts the user's field path
in front, so an error reads "`Spawn.at`: the input ends at byte 3 (8 more bytes needed)" or "`Inv.held.count`: ...".
A value the codec rejects is `Err(invalid(offset, value))` ("`Spawn.dim`: invalid value 66 (at byte 17)"), or
`Err(invalid_because(offset, value, "not a-z 0-9 _ . - : /"))` with a reason (a literal, copied into the error, the first 32
bytes of it: "`Spawn.dim`: invalid value 66: not a-z 0-9 _ . - : / (at byte 17)"); the other
faults a codec reports have their own constructors: `too_long(offset, value, max)`, `negative(offset, value)`,
`truncated(offset, needed)` and `too_deep(offset, max)` (a recursive codec passes its depth down and stops at a limit).
`proto` is the protocol (comptime, so `proto.varint` works as a kind) and `cx` the run-time context: `cx.version`
lets a codec change form by protocol version.  A codec that does not use `cx` names its methods `wire_read(comptime
proto: Protocol, r: &mut In, data: []u8)` and `wire_write(self: &Self, comptime proto: Protocol, out: &mut Out)`
instead (the same as `wire_decode` / `wire_encode` without the `cx` parameter; if a type has both forms, `wire_decode` / `wire_encode` win).  A view (`[]u8` of the input) can be kept in the result.
tests/run/wire_custom.charmi has Position, Identifier (a validated charset), Slot (the id only when the count is
positive), BitSet (a view of its words), a chat component that is a string before version 765 and NBT bytes after.

**Packets, dispatch and versions**.  `@wire.packet(id)` on a message struct gives its id; a *dispatch enum* is an
ordinary enum whose every variant carries one packet struct.  `dispatch(proto, E, data, cx)` reads the id (a varint
of the protocol's kind), decodes the packet with that id from the rest of `data` (all of it: left-over bytes are
`TrailingBytes`) and returns `E`'s variant; `encode_packet(proto, P, &p, &mut out, cx)` writes the id and the fields,
for a packet struct or a dispatch enum value.  Two packets of one enum with the same id are a compile error naming
both.  `dispatch` decodes every packet of its enum, so an enum holding an encode-only packet (one with a `.List`
field) is for `encode_packet` alone: keep the outbound and inbound enums apart, as protocols do anyway.

An id the enum has no packet for is `UnknownId`.  A protocol that knows and ignores some packets lists them on the
enum with `@wire.skip([0x01, 0x04])` (an array literal is the list).  `dispatch_skipping(proto, E, data, cx)
Error!?E` gives `None` for those ids (their fields unread); `wire.skipped(E)` is the list and `wire.is_skipped(E, id)`
asks one.  In the example, `MC` is the `Protocol` defined at the top of this section, `payload` is the packet's `[]u8`
(a slice of the received bytes), and `Ctx.at(conn.version)` picks the version (`Ctx.LATEST` when the protocol has none):

```charmi
import std.wire
import std.wire.*

@wire.packet(0x00)
pub const Hello = struct {
    @wire.field(.Str, max = 16) pub name: []u8,
    @wire.since(5) @wire.field(.Varint) pub level: ?i32,     // only from version 5 on; no presence byte
    @wire.until(3) pub legacy: ?u8,                     // only below version 3
}

@wire.packet(0x03)
@wire.since(4)                                          // the packet exists from version 4 on
pub const Cookie = struct { @wire.field(.Bytes, max = 8) pub data: []u8 }

@wire.skip([0x01, 0x04])                                // known, ignored
pub const ServerIn = enum { Hello(Hello), Cookie(Cookie) }

match dispatch_skipping(MC, ServerIn, payload, Ctx.at(conn.version))? {
    Some(ServerIn.Hello(h)) => greet(h.name, h.level ?? 0),
    Some(ServerIn.Cookie(c)) => store(c.data),
    None => {},                                         // a skipped id; any other unknown id is `UnknownId`
}
```

`Ctx { version }` is the run-time context (`Ctx.at(765)`; `Ctx.LATEST`, every `@wire.since` field present and every
`@wire.until` one absent, is the default of the trailing `cx` parameter of `decode`, `read` and `encode`:
`decode(MC, Say, bytes, Ctx.at(764))`).  A versioned field must be `?T`: outside its range it decodes as `None` and is not written; inside it, encoding
`None` is `Missing`.  `@wire.since(a)` is "version >= a", `@wire.until(b)` "version < b".  A packet's own `@wire.since` / `@wire.until`
makes its id unknown outside the range.  An id that changes between versions is not expressible (one id per packet).

**State a codec keeps while encoding**: `Ctx` carries the version only; the state of a codec that points back at
what it already wrote lives in the `Out`.  `out.remember(key, at)` notes that the bytes `key` were written at offset
`at`, `out.recall(key)` gives the earliest such offset or `None`; `clear` and `truncate` drop what they cut off.  DNS
name compression (RFC 1035 4.1.4) is then the custom `Name.wire_encode`: it recalls the lower-cased label suffixes of
the name, writes a pointer to the longest one found, and remembers the suffixes it wrote (examples/dns `name.charmi`;
tests/run/wire_backref.charmi), so `encode(DNS, Record, ..)` compresses without a compressor value passed around.

**Framing.**  `Framing { prefix, max_bytes, min, max }` says how a stream is cut into messages: a length prefix
(`max_bytes`: a cap on a varint prefix, `Some(3)` for a legacy protocol, else `None`; `Some(0)` is no cap), then that many bytes, at least `min`
and at most `max`.  `next_frame(proto, f, data, &mut r)` returns the next frame's body as a view, or `None` while
`data` holds only part of one (the position stays: read more bytes, append, call again); a prefix over its cap,
negative, over `max` or under `min` is an error as soon as the prefix is complete, before the body arrives.  To send,
`let at = out.mark()`, write the message, then `end_frame(proto, f, &mut out, at)` puts the length in front:

```charmi
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

var r = In { pos: 0 }
while next_frame(MC, FRAME, buffered, &mut r)? is Some(body) { handle(dispatch(MC, PlayIn, body, cx)?) }

let at = out.mark()
encode_packet(MC, Chat, &msg, &mut out, cx)?
end_frame(MC, FRAME, &mut out, at)?
```

A failed `encode` leaves what it wrote before the failure in `out`: take `let at = out.mark()` first and
`out.truncate(at)` on an error when the buffer is reused.  `encode_packet` of a packet outside its own `@wire.since` /
`@wire.until` is `UnknownId`.  Under `VarKind.LEB_LENIENT` a packet id, like any varint, accepts overlong forms and drops
bits beyond 32 (`87 80 80 80 10` is id 7): some legacy protocols do the same.

`next_frame_capped(proto, f, max, data, &mut r)` is the same with the longest frame given at run time (at most `f.max`), for a connection that accepts only small frames before its login.  `next_frame` never copies or compacts: the caller owns the buffer.  After a read, drop what was consumed (copy
`buf[r.pos..]` to the front and set `r.pos = 0`) before appending more, so a long connection's buffer stays as small
as its largest frame.  (`std.pipe` owns the buffer for you: "Stream pipelines" below.)

The same `mark` / `prefix_from` pair, or a `.Sub` field, covers a length-delimited part inside a message (MQTT's
remaining length, protobuf's embedded messages).  A field present only when an earlier field of the same struct is
nonzero is `@wire.present_if` (above), and `"header.qos"` reaches into an earlier struct field (MQTT's `qos` in the
fixed header, the packet id in the body).

**TypeScript.**  `wire.typescript(PROTO, &[Login, Reply])` is, at compile time, the text of a TypeScript module that
reads and writes exactly the bytes std.wire does, generated from the same types and annotations (std/wire/typescript.charmi;
a browser page, Bun, Node or Deno program speaks the protocol with no codec written by hand).  Write it to a file
from the program (`ts.write_typescript(env, "web/src/codec.ts", CODEC_TS)`, std.web.ts) or embed it.  For every
struct and enum the listed types reach it declares the TypeScript type and, for each struct, a value of the same
name:

```ts
import { Login, Reply, WireError } from "./codec";

const bytes = Login.encodePacket({ name: "ann", version: 763n });   // wire.encode_packet: the id, then the fields
const r = Reply.decodePacket(bytes2);                              // wire.decode_packet; `encode` / `decode` without the id
try { Login.decode(junk); } catch (e) { if (e instanceof WireError) log(e.kind, e.field, e.offset); }
```

| Charmi | TypeScript |
|---|---|
| integers up to 32 bits, `usize`, `isize`, floats | `number` |
| `i64`, `u64` | `bigint` (exact) |
| `bool` | `boolean` |
| `[]u8` `.Str`, `String` | `string` (`max` in the field's `unit`: bytes, scalars or UTF-16 units) |
| `[]u8` `.Bytes`, `.CStr`, `.Rest`; `[N]u8` | `Uint8Array` |
| `[]T` `.List`, `wire.Seq(P, T, max)`, `[N]T` | `T[]` (`.List` decodes in TypeScript too) |
| `?T` | `T \| null` |
| a struct; a plain enum; a dispatch enum | `interface`; `"A" \| "B"`; `{ Hello: Hello } \| { Bye: Bye }` |

Every kind, prefix (`.Varint`, `.U8`, `.U16`, `.U32`, `.Decimal`), byte order, varint kind (`.Leb`, `.Sleb`,
`.Zigzag`, overlong `Accept` / `Reject`), `max_bytes`, `.Sub`, `bools` policy and enum discriminant is followed; a
refused value throws `WireError` whose `kind` is the `wire.Error` variant std.wire gives for the same bytes
(`TooLong`, `BadUtf8`, `VarIntTooLong`, `UnknownId`, `TrailingBytes`, ..) and whose `field` is its path.
`wire.typescript_framing("Frames", PROTO, FRAMING)`, appended to the module, is a `WireFraming` with `frame(body)`
(`end_frame`) and `next(data, pos)` (`next_frame`: the body and the next offset, or `null` while a frame is still
arriving).  The bit-level and cross-field annotations (`@wire.bits`, `@wire.present_if`, `@wire.tagged_by`,
`@wire.sized_by`, `@wire.counted_by`, `@wire.since` / `@wire.until`) and custom codecs are a compile error at the
field: they describe someone else's protocol, which a script does not speak.  tests/unit/test_wire_typescript.py
holds the two codecs to each other on every field kind, both directions, and on broken input.  web.socket uses it
for the page's `connect` (pkg/web/docs/sockets.md).

**Worked examples** (each has a README and runs a loopback session): `examples/dns`
(UDP and TCP, bit-field flags, name compression pointers, bounded decode of hostile names), `examples/http` (a bounded
head parser and chunked-body decoder over messages cut by `pipe.Http`, keep-alive), `examples/websocket` (`pipe.Http`
cuts the Upgrade request, `upgrade_to` hands the stream to a `pipe.WebSocket` stack, the frame header's bit fields and
three length forms are one custom codec, masking),
`examples/protobuf` (wire format runtime, code generator, and demo on std.wire: varint kinds, ZigZag, little-endian fixed widths, length-delimited fields, unknown-field preservation), and
`examples/minecraft` (a Minecraft Java Edition server: packets, versions and framing on std.wire).

**Worked example:** `examples/dns` serves DNS over TCP on `pipe.Framed(DNS, Framing { prefix: .U16, .. })` (`src/dns/tcp.charmi`: queries cut across reads, several per read); `examples/websocket` and `examples/http` use the scanning framers `pipe.WebSocket` (a length inside the header) and `pipe.Http` (a header block, then a `Content-Length` or chunked body).

### Plain byte cursors: `std.bytes`

For a hand-framed format that has no schema, `std.bytes.Reader.init(data)` reads big- and little-endian ints
(`u16_be`, `u32_le`, `u64_be`, ...), `byte`, LEB128 `uvarint`, `take(n)` (a slice of `data`), `skip`, `rest` and
`peek`; a read past the end is `BytesError.EndOfInput(offset)` and moves nothing, an over-long or padded varint is
`Overlong(offset)`.  `std.bytes.Writer.init(alloc)` is the mirror (`byte`, `bytes`, `u16_be` ... `uvarint`,
`as_slice`, `into_list`).  Typed messages with versions, tags and limits are what `std.wire` is for; use it first.
