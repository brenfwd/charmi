# 53. TLS

`std.crypto.tls` is TLS over aws-lc, built into the compiler's standard library: no package to add and no library to install.
`tls.connect(env, "host:port")` resolves the name, connects, sends it as the SNI, makes the handshake and verifies the
certificate against the system's trusted roots and the name; there is no switch to turn verification off on this path.
The result is a `tls.Stream`, a reader and writer like the socket it wraps.

`charmi.toml`
```toml
[package]
name = "tls_page"
version = "0.1.0"
```

`src/main.charmi`
```charmi
import std.crypto.tls
import std.io
import std.mem
import std.net.TcpListener
import std.net.TcpStream

// An HTTPS request: `charmi run -- example.com:443`.
fn fetch(env: &Env, target: []u8) !void {
    var conn = tls.connect(env, target)?  // resolve, connect, handshake, verify the name
    defer conn.close()
    conn.print("HEAD / HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n\r\n", target)?
    var buf: [256]u8 = [0u8] ** 256
    let n = conn.read(&mut buf)?
    var line = buf.slice(0, n) ?? ""
    if mem.index_of(line, b'\r') is Some(end) { line = line.slice(0, end) ?? line }
    var out = env.stdout()
    out.println("{}", line)?
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let net = env.net()
    if env.args().get(1) is Some(target) { return fetch(&env, target) }

    // Without the network: a local server that does not speak TLS.
    var listener = TcpListener.bind(net, "127.0.0.1:0")?
    defer listener.close()
    let tcp = TcpStream.connect(net, listener.local_addr()?)?
    defer tcp.close()  // runs only if a `?` leaves before `cfg.connect` takes it
    var server = listener.accept()?
    defer server.close()
    server.write_all("HTTP/1.0 400 Bad Request\r\n\r\n")?

    let cfg = tls.ClientConfig.default(env.allocator())?  // system roots, TLS 1.3, no way to skip checks
    defer cfg.deinit()
    match cfg.connect(TcpStream, tcp, "localhost") {  // the stream is consumed
        Ok(conn) => conn.close(),
        Err(e) => out.println("{}", e)?,  // names the host and what to do about it
    }
    Ok()
}
```

```console
$ charmi run
`localhost` is not speaking TLS (it answered with plain text or another protocol); check the port, or use a plain connection if the service is not encrypted
```

- `tls.connect(env, "host:port")` is the one-call client.  For a stream you connected yourself, make a
  `tls.ClientConfig` (`default(alloc)` trusts the system roots; `ClientConfig.builder(alloc)` adds `roots`, `identity`,
  `alpn`, `min_version`/`max_version`) and call `cfg.connect(TcpStream, tcp, name)`: it consumes the stream, and `close()`
  sends the TLS close_notify.  A config is linear (`deinit`) and cheap to `clone()`, so make one and reuse it.
- Failures are `TlsError` values: `CertVerify(reason)` (an untrusted, expired or wrong-host chain), `Handshake(failure)` (not TLS, no shared version, cipher or ALPN, an alert), and `{}` prints each with the host and advice;
  `Rejected` (a `PeerVerifier` hook said no), `Io(e)`, `Crypto(e)` and `Closed`.  Match the ones you handle.
- A server is `tls.ServerConfig` (`from_pem` or a builder with SNI identities and `client_auth`) and `cfg.accept(..)`;
  `tls.Session` is the same engine without I/O, and `tls.Conn` drives it from a `std.event.Poller`.
- `read` returns 0 only at the peer's close_notify.  A single `read` may return part of a record: for lines, wrap the
  stream in `io.BufReader`.

Previous: [Workspaces](52-workspaces.md) | [Index](README.md) | Next: [Select](54-select.md)
