# 47. Line and datagram framing

A framer cuts a byte stream into frames. [Stream pipelines](34-stream-pipelines.md) used a length prefix;
`std.pipe` also has `Lines` (text lines), `Delimited` (any terminator) and `Datagrams` (one frame per packet).
A stack does no I/O of its own: you `feed` it bytes and take frames out, so the same code serves a socket, a
file or a test.

```charmi
import std.io
import std.pipe

// A text protocol: one command per line, `\n` or `\r\n` ends it, at most 32 bytes.
const Text = pipe.Stack(struct { pub lines: pipe.Lines(32) })

// Records ended by a NUL byte (`Delimited` takes any delimiter).
const Records = pipe.Stack(struct { pub rec: pipe.Delimited("\0", 16) })

// One frame per datagram: the boundaries come from the transport, not from the bytes.
const Packets = pipe.Stack(struct { pub dg: pipe.Datagrams(64) })

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let alloc = env.allocator()

    // Bytes arrive in any chunking; `next` returns a line once it is whole.
    var rx = Text.init(alloc)
    defer rx.deinit()
    rx.feed("PING\r\nSET a")?
    rx.feed(" 1\nQUIT")?
    while rx.next()? is Some(line) { io.println(&mut out, "line: {}", line)? }
    rx.feed("\r\n")?
    while rx.next()? is Some(line) { io.println(&mut out, "line: {}", line)? }

    // Writing ends every frame with `\r\n`; a body holding the terminator is refused.
    var tx = Text.init(alloc)
    defer tx.deinit()
    tx.write_frame("+OK")?
    io.println(&mut out, "wrote {} bytes", tx.output().len)?
    if tx.write_frame("two\nlines") is Err(e) { io.println(&mut out, "error: {}", e)? }

    // A line over the limit is an error, not an unbounded buffer.
    var long = Text.init(alloc)
    defer long.deinit()
    long.feed("this line is much longer than thirty-two bytes\n")?
    if long.next() is Err(e) { io.println(&mut out, "error: {}", e)? }

    var rec = Records.init(alloc)
    defer rec.deinit()
    rec.feed("one\0two\0\0")?
    while rec.next()? is Some(r) { io.println(&mut out, "record of {} bytes: {}", r.len, r)? }

    // Datagrams: each `feed_datagram` is one frame and each written frame is one datagram out.
    var peer = Packets.init(alloc)
    defer peer.deinit()
    peer.feed_datagram("hello")?
    peer.feed_datagram("")?
    while peer.next()? is Some(p) { io.println(&mut out, "datagram of {} bytes", p.len)? }
    peer.write_frame("reply")?
    while peer.next_datagram() is Some(d) { io.println(&mut out, "send {}", d)? }
    Ok()
}
```

```console
$ charmi run 47-line-framing.charmi
line: PING
line: SET a 1
line: QUIT
wrote 5 bytes
error: lines: frame 1: the frame body contains the terminator at byte 3: it would be cut in two
error: lines: frame 0: size 46 exceeds max 32
record of 3 bytes: one
record of 3 bytes: two
record of 0 bytes: 
datagram of 5 bytes
datagram of 0 bytes
send reply
```

- `pipe.Lines(max)` ends a frame at `\n` and drops a `\r` before it, so both line endings work. It writes `\r\n`.
- `pipe.Delimited(delim, max)` is the same for any terminator, such as `"\0"` or a blank line `"\n\n"`.
- `next()?` is `None` until a whole frame is buffered, so chunks can end anywhere.
- A line over `max` is an error (`next` returns `Err`, and the number is the frame's index), never buffered without bound. Writing a body that holds the terminator is an
  error, so a frame never splits in two on the wire.
- `pipe.Datagrams(max)` takes `feed_datagram` and gives `next_datagram` for UDP-like transports. A stream
  stack's `feed` is a compile error there, because it would lose the boundaries.
- With a socket use `link.fill(dyn io.Reader(&mut conn))?` and `link.flush_to(..)` as in page 34.

Previous: [WebAssembly](46-webassembly.md) | [Index](README.md) | Next: [Switching protocols](48-protocol-upgrade.md)
