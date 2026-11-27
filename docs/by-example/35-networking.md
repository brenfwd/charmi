# 35. Networking

`std.net` has TCP and UDP sockets and addresses. The capability is `env.net()`. Sockets are linear, and
`TcpStream` is an `io.Reader` and an `io.Writer`.

```charmi
import std.io
import std.net.TcpListener
import std.net.TcpStream

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let net = env.net()  // the network capability comes from `Env` too

    var listener = TcpListener.bind(net, "127.0.0.1:0")?  // port 0: the system picks a free one
    defer listener.close()
    let addr = listener.local_addr()?
    out.println("listening on a loopback port: {}", addr.is_loopback())?

    var client = TcpStream.connect(net, addr)?  // sockets are linear: close them
    defer client.close()
    var server = listener.accept()?
    defer server.close()

    client.write_all("ping 1")?  // a `TcpStream` is a writer (one write: a read may return part of several) ...
    var buf: [64]u8 = [0u8] ** 64
    let n = server.read(&mut buf)?  // ... and a reader
    out.println("server got: {}", buf.slice(0, n) ?? "")?
    server.write_all("pong")?
    let m = client.read(&mut buf)?
    out.println("client got: {}", buf.slice(0, m) ?? "")?
    Ok()
}
```

```console
$ charmi run 35-networking.charmi
listening on a loopback port: true
server got: ping 1
client got: pong
```

- `TcpListener.bind(net, "0.0.0.0:8080")` listens; `accept()` returns a `TcpStream`.
- `TcpStream.connect(net, addr)` connects; `read` returns 0 at the end of the stream.
- `set_timeout(Some(d))` bounds reads and writes; `UdpSocket` has `send_to` and `recv_from`.
- For many connections, use [fibers](28-fibers.md) or `std.event`.
- `RfcommStream.connect(net, BtAddr.parse("3A:9F:3B:3D:C4:E5")?, 1)` opens a Bluetooth serial link (Linux), shaped
  like `TcpStream`: [Bluetooth serial links](../std/33-bluetooth-serial.md).

Previous: [Stream pipelines](34-stream-pipelines.md) | [Index](README.md) | Next: [Calling C](36-c-interop.md)
