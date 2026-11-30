# web.Socket with a std.wire `In` holding `[]u8` (backlog "web.Socket: std.wire `In` with `[]u8` views")

Add to pkg/web/src/sockets_e2e.charmi and run `./x q test pkg/web/src/sockets_e2e.charmi`:

```charmi
@wire.packet(3)
pub const Shout = struct { @wire.field(.Str, max = 64) pub text: []u8 }

@wire.packet(4)
pub const Echo = struct { @wire.field(.Str, max = 64) pub text: []u8 }

fn echo(app: &App, req: &http.Request, sock: &mut Socket(Shout, Echo)) !void {
    let shout = sock.recv()? ?? return Ok()
    sock.send(&Echo { text: shout.text })?   // B0001: `*sock` is still borrowed by `shout`
    Ok()
}
// and `sockets.socket("/echo", echo)` in ROUTES
```

Errors: B0001 in sockets.charmi `recv_bytes` (`self.next(None, Some(&mut *out))` in its loop) and `next`
(`self.take_message(&mut sink)`), and C0005 from std.json (`cannot decode []u8 at Shout.text`).
