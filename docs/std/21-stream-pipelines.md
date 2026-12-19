## Stream pipelines: `std.pipe`

A connection is a stack of layers, lowest first: **byte layers** (a stream cipher) transform the byte stream,
**one framer** cuts it into frames, **frame layers** (compression, a checksum, an AEAD record) transform whole
frames.  Declare the stack once, as a struct whose `pub` fields are the layers; reading and writing both come from
it:

```charmi
import std.collections.List
import std.io
import std.pipe
import std.wire
import std.wire.*

const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767 }
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

const Io = pipe.Stack(struct {
    pub cipher: pipe.Switch(Xor),           // byte level, off until enabled
    pub framing: pipe.Framed(MC, FRAME),    // the framer: std.wire's Framing
})

var link = Io.init(alloc)                     // each layer's `init()`; `Io.with(alloc, ..)` for layers with arguments
defer link.deinit()
link.write_frame("hello")?                    // encoded by every layer into `link.output()`
link.flush_to(dyn io.Writer(&mut conn))?      // or take `link.output()` and `link.consume_output(n)`
loop {
    match link.read_frame(dyn io.Reader(&mut conn))? {   // fills from the reader until a frame is whole
        Some(frame) => handle(frame),
        None => break,                                   // the end of the stream between frames
    }
}
```

Every `pipe` example below elides the imports, the declarations above and the `main`.  A whole program is this
(an `&Env` and a `dyn io.Writer` over its stdout; text is written with `fmt(..).write_to(w)?`):

```charmi
import std.heap
import std.io
import std.pipe
import std.str.fmt
import std.wire.Framing
import std.wire.Protocol
import std.wire.VarKind

const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767 }
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

const Io = pipe.Stack(struct {
    pub framing: pipe.Framed(MC, FRAME),  // the framer: std.wire's Framing
})

pub fn main(env: &Env) !void {
    var stdout = env.stdout()
    run(dyn io.Writer(&mut stdout))  // `run` holds the stacks; an error inside it comes back here
}

fn run(w: dyn io.Writer) !void {
    var link = Io.init(heap.page())
    defer link.deinit()
    link.write_frame("hi")?
    fmt("{} bytes out\n", link.output().len).write_to(w)?  // 3 bytes out: a one-byte length and "hi"
}
```

`link.feed(bytes)?` and `link.next()?` are the same without a reader (tests, datagrams, your own event loop): `next`
returns the next whole frame, decoded by every layer, or None when more input is needed.  At the end of such input,
`link.finish()?` reports a frame cut short ("framing: the stream ends inside frame 1"); `a.drain_to(&mut b)?`
moves `a`'s output into `b`'s read-ahead (two stacks in one process; `b` may be a different stack type: a Client and a
Server with different layers link up).  A frame is a view that lives until the next call on the stack, so an echo or relay
copies it before writing (`write_frame(f)` straight from `next` is B0001: the frame borrows the stack that `write_frame`
needs mutably):

```charmi
var copy = List(u8).init(heap.page())
defer copy.deinit()
while true {
    let f = link.next()? ?? break
    copy.clear()
    copy.extend_from_slice(f)?       // the copy is the caller's, the frame is the stack's
    link.write_frame(copy.as_slice())?
}
```

(a complete program: tests/run/pipe_link_roles.charmi).

**Messages.**  Put `pub codec: pipe.Codec(MC)` last and read and write std.wire packets instead of frames:
`link.write(Login, &Login { name: "steve" })?` encodes one packet (or a dispatch enum value) as one frame, and
`link.read(In)?` decodes the next frame into your dispatch enum (`Some(In.Login(l))`; None while no whole frame has
arrived; strings are views of the frame, valid until the next call).  The protocol version is `link.cx`
(`wire.Ctx.LATEST` until you set it).  A bad packet names the codec, the frame and the field: "codec: frame 2:
`Chat.text`: length 40 bytes exceeds max 32 bytes (at byte 1)".

**Order is checked.**  `Bytes* Framer Frames* Codec`: a byte layer above the framer, a frame layer below it, two framers,
no framer, or a field that is not a layer is a compile error naming the layer by its field ("layer `rot` (`Rot`) is
a byte layer; it must come before the framer `framing`").  The fields must be `pub` (std.pipe reads them).

**Switching mid-stream.**  `pipe.Switch(L)` is off (the identity) until `link.enable(L { .. })?`, and
`link.disable(L)?` turns it off again.  Enable a cipher right after `next` returns the frame that tells you to
(a legacy protocol's EncryptionResponse): the stack keeps its read-ahead raw and runs byte layers only up to the end of the
frame being cut, so every byte after that frame is deciphered with the new cipher, however much was already read
from the socket.  Enabling a byte layer while a frame is partly read is `Error.NotAtBoundary` (`link.at_boundary()`
tells).  On the write side every `write_frame` is encoded completely before it returns, so a switch applies from
the next frame written.

**Other framers.**  `pipe.Framed(proto, framing)` cuts by a length prefix; three more cut by looking at the
bytes, and each is the stack's first layer (finding a boundary needs the bytes as the transport sent them, so a byte
layer below one is a compile error):

```charmi
const Http = pipe.Stack(struct { pub lines: pipe.Lines(8192) })               // LF or CRLF in, CRLF out
const Rec  = pipe.Stack(struct { pub rec: pipe.Delimited("\0", 4096) })       // frames end with these bytes
const Udp  = pipe.Stack(struct { pub dg: pipe.Datagrams(1200), pub codec: pipe.Codec(P) })
```

`Http(max)` cuts HTTP/1.1 messages, request or response (RFC 9112): the header block through the blank line, then a
`Content-Length` body or a `Transfer-Encoding: chunked` one through the last chunk and trailers; chunk sizes and the
declared length are checked against `max` as they arrive, a lone LF or CR in the head, a bad length, `Transfer-Encoding`
next to `Content-Length` or a coding other than `chunked` is `Malformed`, and each line of a chunked body is parsed once
however the bytes arrive.  `WebSocket(max)` also refuses a header RFC 6455 forbids (a length not in its shortest form, a
fragmented or long control frame) before the payload.  Parsing the cut message stays with the caller.
`Lines(max)` and `Delimited(delim, max)` end a frame at the terminator (a `\r` before a `\n` is not part of a
line), refuse a frame over `max` before it is buffered whole (`Error.Layer`, `TooLarge`), and refuse to write a body that
contains the terminator (`Reject.Delimiter`: the reader would cut it in two).  `Datagrams(max)` is for a transport that
keeps message boundaries (UDP, a queue): `link.feed_datagram(bytes)?` takes one datagram as one frame,
`link.next_datagram()` hands the next encoded one out (a view until the next call); `drain_to` moves them one by one.
The layers above (frame layers, `Codec`) are the same over every framer, so one message layer serves a datagram
transport and a 2-byte length prefix (tests/run/pipe_datagram.charmi).  `pipe.Mqtt(max)` cuts MQTT packets (a type byte, a remaining length of 1..4 bytes, then the rest; the frame is the whole packet), and `pipe.WebSocket(max)` and `pipe.Http(max)` are scanning framers too.  A framer of your own declares `SCAN = true`; this is `pipe.Mqtt`'s `scan` written out:

```charmi
pub const Mqtt = struct {                              // MQTT: a type byte, a varint length, then that many bytes
    pub const LEVEL: pipe.Level = .Framer
    pub const NAME: []u8 = "mqtt"                      // names the stack's errors ("mqtt: frame 0: ..")
    pub const SCAN: bool = true
    pub const DGRAM: bool = false                      // true: one frame per datagram (see Datagrams)
    pub const TERMINATOR: []u8 = ""                    // bytes written after a body (Lines: "\r\n")
    pub const PROTO: Protocol = P                      // read only for the codec; `Framed` also uses it for the prefix
    pub const FRAMING: Framing = Framing { prefix: .Varint, max_bytes: Some(5), min: 0, max: 4096 }  // only `max` is read
    pub const PREFIX_MAX: usize = 5                    // the most bytes of framing around a body (the read-ahead's headroom)
    pub fn init() Self { Self {} }

    // `data` is everything not yet cut; `limit` the frame size cap (FRAMING.max, or what limit_reads lowered it to);
    // `skip` how many bytes of `data` an earlier call already scanned without finding a frame (resume there: a slow
    // trickle must not rescan the front each time); `work` is a counter for tests (add the bytes you looked at); `resume` is two words
    // the framer keeps for the frame it has not finished (`pipe.Http` remembers how far into a chunked body it parsed;
    // zeroed when a frame is cut; ignore it when `skip` is enough).
    pub fn scan(data: []u8, limit: usize, skip: usize, work: &mut u64, resume: &mut pipe.Resume) pipe.Reject!?pipe.Found {
        var len: u32 = 0
        var mul: u32 = 1
        var i: usize = 1
        while i < 5 {
            if i >= data.len { return Ok(None) }           // None: not enough bytes yet
            let b = data[i] as u32
            len = len +% ((b & 127) *% mul)
            mul = mul *% 128
            i += 1
            if b & 128 == 0 {
                let total = i +% (len as usize)            // header bytes + body
                if total > limit {                         // refuse from the header, before the bytes arrive
                    return Err(pipe.Reject.TooLarge(pipe.Limit { value: total as u64, max: limit as u64 }))
                }
                if data.len < total { return Ok(None) }
                return Ok(Some(pipe.Found { head: 0, body: total, tail: 0 }))
            }
        }
        Err(pipe.Reject.malformed(-2))                     // a length of more than 4 bytes
    }
    // Checks a body about to be written (a frame you cannot frame: it holds the terminator, it is over `limit`).
    pub fn check(body: []u8, limit: usize) pipe.Reject!void {
        if body.len > limit { return Err(pipe.Reject.malformed(body.len.truncate(i64))) }
    }
}
```

`Found { head, body, tail }` says where the frame is in `data`: `head` bytes of framing to skip, then `body` bytes of
frame (what `next` returns after the frame layers), then `tail` bytes of framing to skip.  For `Lines` that is `head: 0`,
`body: the line`, `tail: 1` or `2`.  MQTT's packet is the whole frame, type byte included (`head: 0`, `body: total`,
`tail: 0`), so the application reads the type from `f[0]` and the length is already checked; a protocol whose type
byte should not be in the body would use `head: 1`.  `Err(pipe.Reject.TooLarge(pipe.Limit { value, max }))` is the
usual refusal (printed "mqtt: frame 0: size 5003 exceeds max 4096") and ends the stream (only a framer error is final);
`Reject.malformed(n)` (`Invalid` with no expected value) is for a malformed header.  On the write side the stack calls `check(body, limit)`, writes the body,
then `TERMINATOR`: a framer whose frames carry their own header (MQTT) writes the whole packet as the body, as the
example does.  Full program: tests/run/pipe_scan_mqtt.charmi (byte-by-byte delivery, an oversize packet).

**Text protocols and messages.**  `pipe.Codec` decodes std.wire packets, which are binary, so a text protocol has no
codec: a `Lines` or `Delimited` stack gives the application each line's bytes from `link.next()` and it parses them by hand
(split on spaces, `std.str.parse`; RESP's `*2`, `$3`, `GET` are lines), and writes with `link.write_frame(text)` (the
terminator is added; a body that holds it is `Reject.Delimiter`).  Message layers (`Translate`, `Tap`, your own) need a codec
and are a compile error without one ("the stack has no `pipe.Codec`").  `Lines + Codec` is the other case: a line is one frame
whose bytes the codec decodes as a packet, for a protocol whose packets are text-safe (a hex or base64 body, say); it does not
parse "GET key" into a struct.  A binary protocol in a stack with `Framed` or a scanning framer plus `Codec` gets messages.

**Upgrading.**  A protocol that changes framing mid-stream (HTTP to WebSocket, a text handshake to binary
frames) ends one stack and starts another: after the last frame of the old protocol, `old.upgrade_to(New, &mut new)?`
moves the bytes the transport already delivered but `old` has not cut (the first frames of the new protocol often come
in the same read as the request that asked for it) and the output not yet sent (the `101` response) into `new`, in
order, and empties `old`.  `NotAtBoundary` while a byte layer has already decoded part of the next frame.

```charmi
let head = lines.next()? ?? return Ok()            // "UPGRADE binary"
lines.write_frame("OK")?                           // goes out first, from `bin.output()`
lines.upgrade_to(Binary, &mut bin)?                // `bin` reads the rest, whole or half a frame in
```

**Bounds.**  The framer's `max` bounds a frame and is checked as soon as the prefix is complete; the read-ahead
never holds more than one maximal frame, its prefix and one read (`Io.BUFFER_MAX`): `feed` past it is
`Error.Buffered`.  No layer allocates per frame in steady state: the stack reuses one read-ahead, one frame buffer
and one output buffer.  A protocol that accepts only small frames until a login lowers the cap while it runs:
`link.limit_bodies(max)` refuses, from the head, a body the header declares over `max` (`Http`: its `Content-Length`; `Resume.body_max`).
`link.limit_reads(2048)` (a value over the framer's `max` is clamped to it, so `FRAME.max` lifts the cap again); a longer frame
is refused from its prefix with the framer's usual error, as a game server does for its handshake, status and
login states.

**Errors** end the stream: after a framer error `next` returns the same error again; close the connection.
They name the layer and the frame: "framing: frame 0: `frame`: length 0 is under min 1 (at byte 0)", "sum:
frame 1: invalid value 209", "framing: the stream ends inside frame 1 (4 bytes of it read)", "xor: cannot switch
inside frame 0: switch between frames, after `next` returns one".  `e.fault()` gives the `Fault` (`layer()`,
`frame`, `why`: a `Reject`).

**Writing a layer.**  A layer is a type with `pub const LEVEL: pipe.Level` and `pub const NAME: []u8`, and the
methods of its level; std's layers are written the same way.  Give it `pub fn init() Self` if `Stack.init` should
build it.

```charmi
// A byte layer: a stream transform, in place (both directions).
pub const Xor = struct {
    pub const LEVEL: pipe.Level = .Bytes
    pub const NAME: []u8 = "xor"
    pub key: u8,

    pub fn decode_in_place(self: &mut Self, buf: []mut u8) pipe.Reject!void {
        for k in 0..buf.len {
            buf[k] ^= self.key
            self.key +%= 1
        }
    }

    pub fn encode_in_place(self: &mut Self, buf: []mut u8) pipe.Reject!void { self.decode_in_place(buf) }
}

// A frame layer: rewrites the frame (a List(u8) the stack reuses); a `pipe.Reject` names what is wrong.
pub const Sum = struct {
    pub const LEVEL: pipe.Level = .Frames
    pub const NAME: []u8 = "sum"

    pub fn init() Sum { Sum {} }

    pub fn encode(self: &mut Self, frame: &mut List(u8)) pipe.Reject!void {
        let s = sum(frame.as_slice())
        frame.push(s)?
    }

    pub fn decode(self: &mut Self, frame: &mut List(u8)) pipe.Reject!void {
        let got = frame.pop() ?? return Err(pipe.Reject.malformed(-1))
        if got != sum(frame.as_slice()) { return Err(pipe.Reject.invalid(got as u64, sum(frame.as_slice()) as u64)) }
        Ok()
    }
}
```

`pipe.Pass(.Bytes)` / `pipe.Pass(.Frames)` is the identity layer (a placeholder).  The framer is `pipe.Framed(proto, framing)` (a length prefix), or one of the framers that look at the bytes (below); a type of
your own declaring `.Framer` is a compile error unless it is a scanning framer (`SCAN = true`, below).  `link.flush_to(w)` that fails part-way keeps exactly the unsent bytes in `link.output()`.

**Compression.**  `pipe.Zlib(F) { threshold, inflate_max }` (`level` defaults to `COMPRESS_LEVEL`, zlib's 6; `.at(level)` or `level:` picks it) is a per-frame format as a frame layer.  `F` is the length framing, a type with
`put(out, n)` and `get(body)` that writes and reads the data length: std ships `pipe.U32Be`, `pipe.U32Le` and `pipe.Leb128`; a protocol with its own prefix writes `F` itself.  A frame
of at least `threshold` bytes is written as `[data length: F][zlib stream]`, a smaller one as `[0: F][bytes]`.
Reading refuses a declared size under `threshold` ("zlib: frame 1: size 5 is below the minimum 16") or over
`inflate_max` ("size 9000 exceeds max 4096", before inflating), inflates at most the declared size, and rejects a
stream that inflates to more ("the data inflates past its limit") or to less ("size 50, expected 100"): a zlib bomb
costs at most `inflate_max` bytes.  There is no default `inflate_max`; `Stack.init` cannot make a bare `pipe.Zlib(F)`
(a compile error saying so): build the stack with `Io.with(alloc, layers)`, or put `pub z: pipe.Switch(pipe.Zlib(pipe.Leb128))` in
it and `link.enable(pipe.Zlib(pipe.Leb128) { threshold: 256, inflate_max: 8 * MiB })?` when the protocol says so.
`pipe.Deflate { inflate_max }` is raw DEFLATE per frame (permessage-deflate): the same bound, a bomb stops at
`inflate_max` + 1.  Both compress at zlib's default level 6 and allocate a decoder per compressed frame (a kept decoder needs a linear layer).

**Checksums.**  `pipe.Crc32` is a frame layer (`LEVEL = .Frames`, `init()`) that appends a 4-byte big-endian
CRC-32/ISO-HDLC trailer (`std.hash.crc32`) on write and verifies and strips it on read (under 4 bytes is `TooSmall`;
a bad checksum is `Invalid`).

**Message layers.**  After the codec, any number of message layers see each message as the type the application
reads or writes (`link.read(In)` / `link.write(P, &p)`; a write sees a copy): `pipe.Translate(E).init(on_read,
on_write)` rewrites the messages of type `E` (two `fn(&mut E) pipe.Reject!void`; other types pass), `pipe.Tap(S)` shows each message as debug
text to a sink `S` (`pub fn line(self: &mut S, dir: []u8, n: u64, text: []u8) void`; `Tap(S).to(sink)`, or `init()`
with `S.init()`), and a layer of your own declares `LEVEL = .Messages`, a `NAME` and
`decode` / `encode(self: &mut Self, comptime M: type, m: &mut M) pipe.Reject!void`.  A refusal is `Error.Layer`
naming the layer and the frame ("quota: frame 4: size 3 exceeds max 2") and the stream reads on.  A layer sees the type the
application asks for: with `link.read(In)` (the dispatch enum) a `Translate(Chat)` or an `if M == Chat` never fires,
use `Translate(In)` and `match` inside.  `decode` is generic, so test the type with `comptime if M == In { .. }` (a plain
`if` is checked for every `M`: T0007).  Strings are views of the frame: rewrite by assigning a new slice
(`c.text = "[redacted]"`), not by writing into it.  Tap sinks and counters are plain copyable values (no `List`, no
`dyn`, no stdout): read them from `link.reading.tap.sink` (messages read) and `link.writing.tap.sink` (written).
Print a `TapStderr` sink (`pub tap: pipe.Tap(pipe.TapStderr)`) to see every message on standard error.
`Reject` is `TooLarge(Limit { value, max })`, `TooSmall(Floor { value, min })`, `Mismatch(Expect { value, expected })`,
`Invalid(Expect { value, expected })` (`Reject.invalid(got, want)`, `Reject.malformed(n)`), `Inflate(e)`, `Wire(e)`, `OutOfMemory`.  Only a framer error is final; a refusal by a frame or
message layer consumes its frame and the stream reads on.  Enabling a `Switch` applies to both directions.  Print an
`Error` with `fmt("{}", e)`: a `main` that returns it prints only the variant; `e.kind()` is a short name for logs and close
codes (`Reject.name()` for a layer's refusal: "too-large", "invalid", "auth-failed"; "stream-end", "buffered", "io", ..).
The stream ending inside a frame is `Error.StreamEnd`.  Transports: `link.send_to(w)` writes the output and keeps the offset
across a failing `w` (`link.unsent()` bytes remain; call it again: the encoded frames, and a cipher that has advanced past
them, stay consistent), `flush_to(w)` is `send_to` then `w.flush()`; `link.spare()` hands out the read-ahead's free tail to read
into directly and `link.commit(n)` keeps the `n` bytes that arrived (no copy, for a transport that parks between reads).  With no frame layer
a written packet is encoded straight into the output; with some, into the frame buffer they transform.  Offsets in
framer errors count stream bytes, not the buffer's.  `Secret.expose`, `ct.eq`, `Aes128Cfb8` constructors, `Aead.init`, and `Aead.open` / `open_in_place` carry `@audited` so `charmi audit std` lists them.

**Encryption** (`import std.pipe.cipher`; a module of its own; its ciphers come from `std.crypto`).  Its layers hold an expanded key per direction, so they are linear: put them in a
`pipe.Switch` and switch them on with `link.enable_key(T, key)?`, which takes a `crypto.Secret` (consumed: the stack
wipes it once both directions are made, so one key is not enabled twice by accident).

```charmi
const Io = pipe.Stack(struct {
    pub crypt: pipe.Switch(cipher.Aes128Cfb8),                     // a legacy protocol: key = IV = the shared secret
    pub framing: pipe.Framed(MC, FRAME),
    pub zip: pipe.Switch(pipe.Zlib(pipe.Leb128)),
})
link.enable_key(cipher.Aes128Cfb8, crypto.Secret(16).take(&mut shared))?   // right after the frame that says so

const Server = pipe.Stack(struct {
    pub framing: pipe.Framed(P, F),
    pub seal: pipe.Switch(cipher.ChaCha20Poly1305(.Server)),       // AEAD records; the peer declares `.Client`
    pub zip: pipe.Switch(pipe.Zlib(pipe.Leb128)),                  // above the seal: compress, then encrypt
})
link.enable_key(cipher.ChaCha20Poly1305(.Server), key)?            // key: crypto.Secret(32)
```

`cipher.Aes128Cfb8` is a byte layer (unauthenticated: for protocols that mandate it).  `cipher.ChaCha20Poly1305(role)`
and `cipher.Aes256Gcm(role)` are frame layers: each frame is `[ciphertext][16-byte tag]` (`cipher.TAG_LEN`), sealed
under the next nonce of its direction, a 4-byte direction prefix (client to server, server to client: the `role`) and a
64-bit counter.  Nonces are owned by the layer: never passed in, never reused, never wrapped (frame 2^64 - 1 is
`Reject.NonceExhausted`).  A frame that was altered, replayed, reordered, dropped, or sealed by a side with the wrong
role or key is `Reject.AuthFailed` ("chacha20-poly1305: frame 3: authentication failed: the frame was altered,
replayed or reordered, or not sealed with this key (or both ends declare the same role)"), its bytes wiped; unlike other frame layers, every later frame is
refused too, so a frame cannot be deleted by corrupting it.  A frame under 16 bytes is `TooSmall`.  `link.enable(T, x)`
with a linear `T` is a compile error pointing at `enable_key`; a linear layer outside a `Switch` is one too.
`enable_key` of a layer that is already on is `Error.AlreadyOn` (a new key would restart the nonces): `disable` it
first, on purpose.  The end of the stream is not authenticated (a peer or attacker can cut it at a frame boundary):
a protocol that needs it sends its own close message.  Key sizes: `cipher.Aes128Cfb8.KEY` is `Secret(16)`, the AEADs' `Secret(32)`; from network input,
`crypto.Secret(16).take_slice(bytes) ?? return Err(..)`.  A key both sides of one process use is `defer key.deinit()`
plus `key.duplicate()` per use.

A byte layer's `decode_in_place` / `encode_in_place` return `pipe.Reject!void` (a cipher backend can fail); a linear
byte layer also gives `peek_in_place(buf)` (decode without advancing: the framer reads a prefix through it), and every
keyed layer gives `KEY` (its key type), `reading(&key)` / `writing(&key)` and `deinit`.

**Key exchange and rekeying** (`std.pipe.cipher`, over std.crypto's X25519 and HKDF).  `cipher.Handshake(T)` keys
the AEAD layer `T`: each side sends its `hello()` (32 bytes) as a frame, and `finish(peer_hello)` gives the key,
HKDF-SHA-256 of the X25519 shared secret over both hellos (client first, by `T`'s role).  `finish` consumes the
handshake (its secret is wiped; a second use is a use-after-move error); a hello that is not 32 bytes is `Mismatch`, a
small-order point `AuthFailed`.  The exchange is not authenticated by itself: sign the hellos (`auth.Signed`) or check
the peer's key out of band.

```charmi
let hs = cipher.Handshake(Seal).start(env)?
let sent = link.write_frame(&hs.hello())           // `hs` is linear: `finish` consumes it on every path
// .. `peer`: the peer's hello, the next frame read ..
let on = link.enable_key(Seal, hs.finish(peer)?)
sent?
on?
```

`cipher.Rekeyed(algo, role, cipher.Rekey { frames: N, bytes: M })` is AEAD records that retire their key after `N`
frames or `M` body bytes, or on demand with `link.rekey(Seal)?` (from the next frame written).  The last frame under a
key says so in a flag byte inside the sealed record (the rekey message, authenticated); both ends then ratchet that
direction's key (`HKDF-SHA-256(key, "charmi pipe rekey " || direction)`), wipe the old one and restart the counter.
Nonce reuse is impossible by construction: a key seals at most `N` frames (`N` below 2^64 - 1, so the counter never
wraps), the ratchet is one-way, and a reader refuses a frame past a bound that does not end its key (`invalid value 0,
expected 1`).  Both bounds are required: a zero bound is a compile error.  `link.rekey(T)` of a layer without `rekey`
is a compile error too.

```charmi
const Seal = cipher.Rekeyed(.ChaCha20Poly1305, .Client, cipher.Rekey { frames: 1 << 20, bytes: 1 << 30 })
pub seal: pipe.Switch(Seal),
link.enable_key(Seal, key)?
link.rekey(Seal)?                       // now: the next frame is the last under this key
```

**Integrity** (`import std.pipe.auth`, over std.crypto).  `auth.Hash(algo)` is a byte layer that hashes what passes
it, one hasher per direction: `link.reading.sum.digest()` is the digest of every byte read so far (below the framer:
the transport's bytes, so both ends agree on the transcript).  `auth.Mac(algo, role)` puts an HMAC tag after each
frame (`TAG_LEN` bytes); `auth.Signed(S, role)` puts a signature (`SIG_LEN` bytes; `S` is `sign.Ed25519`,
`sign.ecdsa.EcdsaP256` or `EcdsaP384`).  Both cover the frame's direction and counter, as the AEADs' nonces do, so a
frame altered, replayed, reordered, dropped or reflected back to its sender is `Reject.AuthFailed`, never reaches the
layer above, and every later frame is refused too; a verified frame `n` proves frames `0..n` arrived whole and in
order.  Tags are compared in constant time.  `Mac` is keyed like the AEADs (`enable_key`, a `Secret(32)`); `Signed`
signs with your key pair and verifies with the peer's public key, so it goes on with `enable_each`.  Outside a
`pipe.Switch` either is a compile error naming the fix.

```charmi
const Sig = auth.Signed(sign.Ed25519, .Client)
const Io = pipe.Stack(struct {
    pub sum: auth.Hash(.Sha256),
    pub framing: pipe.Framed(P, F),
    pub mac: pipe.Switch(auth.Mac(.Sha256, .Client)),
    pub sig: pipe.Switch(Sig),
})
link.enable_key(auth.Mac(.Sha256, .Client), key)?                  // key: crypto.Secret(32)
link.enable_each(Sig, Sig.verifying(server_public), Sig.signing(my_pair))?
let transcript = link.reading.sum.digest()
```

