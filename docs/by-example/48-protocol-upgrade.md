# 48. Switching protocols

Some connections change protocol half way: an HTTP request that asks for a WebSocket, a text handshake that is
followed by binary frames. The first frames of the new protocol often arrive in the same read as the request that
asked for it, so the old stack has already buffered them. `upgrade_to` moves that read-ahead, and any output
not yet sent, to a new stack.

```charmi
import std.io
import std.pipe
import std.wire

// Phase one: a text handshake, one command per line.
const Handshake = pipe.Stack(struct { pub lines: pipe.Lines(64) })

// Phase two: binary frames with a one-byte length.
const FRAME = wire.Framing { prefix: .U8, max_bytes: None, min: 1, max: 100 }
const PROTO = wire.Protocol {
    endian: .Big,
    varint: wire.VarKind.LEB,
    bools: .Strict,
    prefix: .Varint,
    max_len: 100,
}
const Binary = pipe.Stack(struct { pub framing: pipe.Framed(PROTO, FRAME) })

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let alloc = env.allocator()

    // One read brought the request and the first two binary frames (3 bytes `abc`, 2 bytes `de`).
    var text = Handshake.init(alloc)
    defer text.deinit()
    text.feed("UPGRADE binary\r\n\x03abc\x02de")?
    let request = text.next()? ?? ""  // `??` gives "" when no whole line has arrived yet
    io.println(&mut out, "request: {}", request)?

    // The reply is written by the old stack, and may still be unsent when we switch.
    text.write_frame("OK")?

    // `upgrade_to` hands the unread bytes and the unsent output to the new stack; the old one is left empty.
    var bin = Binary.init(alloc)
    defer bin.deinit()
    text.upgrade_to(Binary, &mut bin)?
    io.println(&mut out, "old stack holds {} bytes to send", text.output().len)?

    while bin.next()? is Some(f) { io.println(&mut out, "binary frame: {}", f)? }
    bin.write_frame("xy")?
    io.println(&mut out, "to send: {} bytes", bin.output().len)?  // `OK\r\n`, then the frame `\x02xy`
    Ok()
}
```

```console
$ charmi run 48-protocol-upgrade.charmi
request: UPGRADE binary
old stack holds 0 bytes to send
binary frame: abc
binary frame: de
to send: 7 bytes
```

- The binary frames have a one-byte length prefix, which the stack strips: `abc` and `de` are the bodies. The 7 bytes to send are `OK\r\n` (4) and the frame `\x02xy` (3).
- Call `old.upgrade_to(New, &mut new)?` right after the last frame of the old protocol is read. The new stack is
  made with `New.init(alloc)` first. `FRAME` and `PROTO` describe the binary framing as on [page 34](34-stream-pipelines.md).
- The reply (`OK\r\n` here) was written by the old stack and is still in its output; it goes out first, then the new
  protocol's frames, in order.
- A first binary frame that is only partly buffered is fine: feed the rest to the new stack when it arrives.
- If a byte layer (a cipher) has already decoded part of the next frame, the result is `NotAtBoundary`. Upgrade
  between frames.
- If the new stack cannot hold the bytes, the call fails and neither stack loses anything.
- Datagram stacks cannot be upgraded (there is no byte stream to hand on); that is a compile error.
- Stacks are sans-I/O, so a real server does the same with `fill` and `flush_to` on its socket.

Previous: [Line and datagram framing](47-line-framing.md) | [Index](README.md) | Next: [Audited functions](49-audited.md)
