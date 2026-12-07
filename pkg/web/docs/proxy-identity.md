# Who is asking: Tailscale

Behind `tailscale serve`, `web.tailscale_user(req)` returns
`?web.TailscaleUser { login, name, pic }` from `Tailscale-User-Login`, `Tailscale-User-Name`, and
`Tailscale-User-Profile-Pic` (`web.tailscale_login(req)` returns just the login).  Headers are trusted only when
the connection comes from a loopback address (where `tailscale serve` connects from), so a client that reaches the
port over the network and sends the headers itself gets `None`.  Trusting loopback trusts every process on the
machine as much as `tailscale serve`: listen on 127.0.0.1, so the only way in from the network is through it.
`req.peer()` is the connection's address.  `tailscale serve` passes the browser's Host on, so list the public
names in `http.Options.hosts` (std docs, "Host names and cross-origin writes").

```charmi
fn who(req: &http.Request) ?[]u8 { web.tailscale_login(req) }   // None: 401 in web.Push(A).routes
```
