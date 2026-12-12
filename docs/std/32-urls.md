## URLs: `std.url`

`import std.url.Url`: `Url.parse(alloc, text)` parses a URL of any scheme (`https`, `ipps`, `ws`, `mailto`, `file`, ...)
as the WHATWG URL Standard does, which is what browsers, curl and Rust's `url` crate agree on; `u.join(alloc, "../b")`
resolves a reference against it as a browser resolves a link.  Both return a `UrlError!Url`; a `Url` owns its text and
is released with `deinit`.

```charmi
let u = Url.parse(alloc, "https://user@Example.com:8443/a/./b/../c?q=1#top")?
defer u.deinit()
u.as_str()            // "https://user@example.com:8443/a/c?q=1#top"
u.scheme()            // "https"
u.host()              // Some(Host.Domain("example.com"))
u.authority()         // "example.com:8443"     (the HTTP Host field: no userinfo)
u.port()              // Some(8443)             (None when absent or the scheme's default)
u.request_target()    // "/a/c?q=1"             (path and query: an HTTP request line's target)
u.query()             // Some("q=1")            u.fragment(): Some("top")
u.has_credentials()   // true

let next = u.join(alloc, "../jobs?id=7")?     // https://user@example.com:8443/jobs?id=7
defer next.deinit()
```

The other parts are `username()`, `password()`, `host_str()` (the host as text), `path()`, `is_special()` and
`has_opaque_path()` (`mailto:`-style URLs).  `url.is_safe_image_url(alloc, text)` is the check for a picture URL that
came from outside: `https`, or `http` only to a loopback host, with no control byte (`javascript:` and `data:` are not).

**Hosts.**  `host()` is a `Host`: `Domain` (lower-cased for special schemes; ASCII domain hosts are also parsed as
`Domain` for non-special schemes such as `ipp://`), `Ipv4(Ipv4Addr)`, `Ipv6(Ipv6Addr)`, or `Opaque` for a non-special
scheme host that is not an IP address or ASCII domain (such as one containing percent-escapes or non-ASCII bytes). 
Every IPv4 spelling a browser accepts is parsed to its address, so `http://0x7f.1/`, `http://2130706433/` and
`http://0177.0.0.1/` are all `Ipv4(127.0.0.1)`: decide on the `Host` value (`ip.is_loopback()`), never on the text.
`port_or_known_default()` adds the well-known ports of `http`/`ws` (80), `https`/`wss` (443), `ftp` (21) and
`ipp`/`ipps` (631).

**Building.**  `Url.build(alloc, scheme)` takes unencoded parts and encodes them (`credentials`, `host`, `port`, `path`,
`segment`, `query_pair`, `fragment`); `finish()` parses the result, so a bad host fails there as it would in
`Url.parse`:

```charmi
let u = Url.build(alloc, "ipp").host("printer.local").path("/ipp/print").segment("queue 1")
    .query_pair("user", "a b&c").finish()?
// ipp://printer.local/ipp/print/queue%201?user=a+b%26c
```

`percent_encode(&mut out, bytes, EncodeSet.Component)` and `percent_decode(&mut out, text)` are the encoding itself;
`EncodeSet` names the standard's sets (`Fragment`, `Query`, `Path`, `Userinfo`, `Component`, `Form`, ...).

**Not supported:** internationalized domain names.  A domain with a non-ASCII byte, even percent-encoded, is
`UrlError.NonAsciiDomain`; write its `xn--` form, which is kept as written.  The parser is checked against the
web-platform-tests' `urltestdata.json`, every case but the IDNA ones (`tools/url_wpt_subset.py`,
`tests/run/url_wpt.charmi`).

### Address classes

`Ipv4Addr` and `Ipv6Addr` answer `is_loopback`, `is_private` (RFC 1918; `fc00::/7`), `is_link_local` (`169.254/16`,
which holds the cloud metadata address `169.254.169.254`; `fe80::/10`), `is_multicast`, `is_unspecified` and
`is_global` (routed on the public internet: none of IANA's special-purpose ranges).  `Ipv4Addr.is_shared` is the
carrier-grade NAT range `100.64/10`, neither private nor global.  The IPv6 predicates look through an IPv4-mapped
(`::ffff:127.0.0.1`) address, and all but `is_loopback` also through a NAT64 (`64:ff9b::/96`) one: a connection to it
reaches the IPv4 address, so it is classified as that address.  `Policy` (below) looks through 6to4 (`2002::/16`) too,
via `Ipv6Addr.to_ipv4_embedded()`.

### Fetching a URL someone else gave you

A server that fetches a URL from a request (a webhook, a link preview, a print forwarder) must not be steered to its
own loopback services, the metadata endpoint or the rest of the network (server-side request forgery).  Checking the
host name before the fetch does not work: the name can resolve to anything, and to something else a moment later (DNS
rebinding).  `http.Fetch.allow` takes a `Policy` (`std.net.policy`, also `http.Policy`): the host is resolved once,
each address is checked, and the connection goes to an address that passed.  Each redirect (`Fetch.redirects`, 0 by
default) is resolved and checked the same way, and a hop to another origin drops `Authorization`, `Cookie` and
`Proxy-Authorization`.  An address no policy allows is `FetchError.Blocked(addr)`.

A fetch is safe without any option: `allow` defaults to `Policy.public_only()` (a loopback or LAN target is `Blocked`:
say `allow: http.Policy.loopback_only()`, `http.Policy.lan_only()` or `http.Policy.any()`), `body_limit` to 16 MiB (a
larger body is `FetchError.TooLarge`: raise `body_limit`) and `deadline` to 60 s for the whole fetch (`None`: no limit).

| Policy | Allows |
|---|---|
| `Policy.public_only()` | global unicast addresses: for user-supplied URLs |
| `Policy.lan_only()` | private and link-local addresses: for devices on the LAN |
| `Policy.loopback_only()` | `127/8`, `::1` |
| `Policy.lan_or_loopback()` | private, link-local and loopback: for LAN devices and local services (CUPS, printers) |
| `Policy.any()` | everything, unchecked |

`Url.parse` also parses IPv4, IPv6 and ASCII domain hosts for non-special schemes such as `ipp://`, and
`Url.is_loopback()` / `Host.is_loopback()` treat `localhost` and `*.localhost` (RFC 6761) as loopback alongside
`127/8` and `::1`.  Compile-time validated address literals (`SocketAddr.lit("224.0.0.251:5353")`,
`Ipv4Addr.lit("127.0.0.1")`, `Ipv6Addr.lit("::1")`) return non-optional addresses and fail at compile time on
invalid input; `UdpSocket.recv_from_timeout(&mut buf, timeout)` waits up to `timeout` (parking the fiber when called
on a fiber).

`.allow_loopback()`, `.allow_lan()` and `.allow_public()` widen a policy; `.ports(&[631])` narrows it to some ports,
`.allow_addrs(&[..])` adds exact addresses, and `policy.allows(&addr)` asks about a `SocketAddr` (`allows_v4`,
`allows_v6` and `allows_port` the parts). Every policy but `any` refuses `0.0.0.0` / `::`, multicast and the metadata
addresses (`169.254.169.254`, `fd00:ec2::254`), even inside an allowed range.

### Self-signed devices: pinning

A printer's `ipps://` certificate is self-signed, so no root verifies it.  Do not turn verification off: pin the
certificate's SHA-256 (`openssl x509 -noout -fingerprint -sha256`) or its public key's.  `Fetch.pin` (or
`ClientBuilder.trust_pinned` for a `tls.ClientConfig`) trusts exactly that certificate, under any name, and nothing
else; the handshake still proves the server holds its key.  Another certificate fails with `TlsError.PinMismatch`, and
a pin on a URL without TLS is `FetchError.InvalidRequest`.

### Before and after: a print forwarder

A print forwarder sends jobs to the printer a user configured.  Before, the URL was a string glued from settings and
fetched as is: a setting of `http://169.254.169.254/latest/meta-data/`, `http://localhost:6379/` or a name that
resolves to either reached it, and the printer's self-signed certificate left only `insecure().skip_verify()`
(`Settings` is a struct of the program's configuration):

```charmi
fn forward_before(env: &Env, alloc: Allocator, settings: &Settings, job: []u8) !void {
    defer let target = fmt("https://{}:{}/ipp/print", settings.printer_host, settings.printer_port).to_string(alloc)?
    let tls = ClientConfig.builder(alloc).insecure().skip_verify().build()?   // anyone on the path is the printer
    let client = http.Client.init_tls(env, tls)
    defer client.deinit()
    let r = client.fetch(target.as_bytes(), http.Fetch { method: "POST", body: job })?
    defer r.deinit()
}
```

After, the fetch may reach only LAN addresses on the IPP port, and the printer is trusted by its
fingerprint:

```charmi
fn forward_after(env: &Env, settings: &Settings, job: []u8) !void {
    let r = http.fetch(env, settings.printer_url, http.Fetch {    // "ipps://printer.local/ipp/print"
        method: "POST",
        body: job,
        allow: http.Policy.lan_only().ports(&[631]),             // never loopback, metadata or another port
        pin: Some(http.Pin.cert_sha256(settings.printer_sha256)?),
    })?
    defer r.deinit()
}
```

Go needs a custom `net.Dialer.Control` hook and Rust's reqwest a custom DNS resolver for the same check, and both
leave redirects and the metadata address to the caller; here it is one field.
