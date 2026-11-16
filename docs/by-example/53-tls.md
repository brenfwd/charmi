# 53. TLS

`crypto.tls` is a TLS client over a `TcpStream` (OpenSSL's libssl).  It is in the package `crypto`, not in std:
add `crypto = { path = ".." }` (or a git dependency) to `[dependencies]`, and only a program that does links OpenSSL.  `tls.connect(tcp, name)` sends the name (SNI),
makes the handshake and verifies the certificate against the system's trusted roots and the name; there is no switch
to turn verification off.  The result is a `TlsStream`, a reader and writer like the socket it wraps.

`charmi.toml`
```toml
# The RSA and TLS part of the crypto library is the package `crypto` (packages/crypto in the
# Charmi repository): add it as a dependency, by path or git URL, and import `crypto.rsa` / `crypto.tls`.
[package]
name = "tls_page"
version = "0.1.0"

[dependencies]
crypto = { path = "../../../packages/crypto" }
```

`src/main.charmi`
```charmi
import crypto.tls
import std.io
import std.mem
import std.net.TcpListener
import std.net.TcpStream

// An HTTPS request: `charmi run -- example.com`.
fn fetch(env: &Env, host: []u8) !void {
    var conn = tls.dial(env.net(), host, 443)?  // resolve, connect, handshake, verify
    defer conn.close()
    conn.print("HEAD / HTTP/1.1\r\nHost: {}\r\nConnection: close\r\n\r\n", host)?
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
    if env.args().get(1) is Some(host) { return fetch(&env, host) }

    // Without the network: a local server that does not speak TLS.
    var listener = TcpListener.bind(net, "127.0.0.1:0")?
    defer listener.close()
    let tcp = TcpStream.connect(net, listener.local_addr()?)?
    defer tcp.close()  // runs only if a `?` leaves before `tls.connect` takes it
    var server = listener.accept()?
    defer server.close()
    server.write_all("HTTP/1.0 400 Bad Request\r\n\r\n")?

    match tls.connect(tcp, "localhost") {  // the stream is consumed; closed on failure
        Ok(conn) => conn.close(),
        Err(.CertificateInvalid(code)) => out.println("untrusted certificate ({})", code)?,
        Err(.HostnameMismatch) => out.println("certificate for another host")?,
        Err(.HandshakeFailed(_)) => out.println("handshake failed: not a TLS server")?,
        Err(e) => return Err(e),
    }
    Ok()
}
```

```console
$ charmi run
handshake failed: not a TLS server
```

- `tls.dial(net, host, port)` resolves, connects and makes the handshake; `tls.dial_addr(net, addr, name)` connects
  to an address and verifies `name`; `tls.connect(tcp, name)` wraps a stream you connected.  Each consumes the
  `TcpStream` (closed on failure); `close()` sends the TLS close_notify.
- Failures are `TlsError` values: `CertificateInvalid(code)` (an untrusted, expired or malformed chain, by the
  `openssl verify` number; `tls.verify_reason(code)` names it), `HostnameMismatch`, `HandshakeFailed(code)`,
  `Io(e)`, `Resolve(e)`, `InvalidServerName`, `InvalidCertificate`, `OutOfMemory`.  `?` lifts an `IoError` or a
  `ResolveError`; `{}` prints one line (`certificate not trusted: self-signed (X.509 code 18)`).  Match the ones
  you handle and end with `Err(e) => return Err(e)`, as above.
- Many connections, or a private CA: make one `Config` and reuse it (each `tls.connect` loads the system roots
  anew).  `Config.with_roots_pem(pem)?` trusts only those roots, `cfg.add_roots_pem(pem)?` adds to the system's
  (`Config.new()`); `cfg.connect`, `cfg.dial` and `cfg.dial_addr` use it.  A `Config` is linear (`deinit`).
- `read` returns 0 only at the peer's close_notify; a connection cut without one is `Err(IoError.EndOfStream)`.
  A single `read` may return part of a record: for lines, wrap the stream in `io.BufReader`; `read_exact` is
  `io.Reader.read_exact(&mut conn, &mut buf)`.  `tcp.set_timeout(..)` before `connect` bounds the handshake too.
- Not supported yet: a server side, client certificates, ALPN, half-close, the peer's certificate.

Previous: [Workspaces](52-workspaces.md) | [Index](README.md) | Next: [Select](54-select.md)
