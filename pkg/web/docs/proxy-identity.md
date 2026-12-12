# Who is asking: Tailscale

Behind `tailscale serve`, `web.Auth`'s `.Tailscale` provider makes the principal from `Tailscale-User-Login`,
`Tailscale-User-Name`, `Tailscale-User-Profile-Pic` and (for the capabilities `Auth.caps` names)
`Tailscale-App-Capabilities` (auth.md, "Devices and capability grants").  Headers are trusted only when the
connection comes from a loopback address (where `tailscale serve` connects from) to a `*.ts.net` Host, so a client
that reaches the port over the network and sends the headers itself is nobody.  Trusting loopback trusts every process
on the
machine as much as `tailscale serve`: listen on 127.0.0.1, so the only way in from the network is through it.
`req.peer()` is the connection's address.  `tailscale serve` passes the browser's Host on, so list the public
names in `http.Options.hosts` (std docs, "Host names and cross-origin writes").

```charmi
let app = App { auth: web.Auth.chain(&[.Tailscale]) }   // a route taking `who: &web.Principal` gets the login
```
