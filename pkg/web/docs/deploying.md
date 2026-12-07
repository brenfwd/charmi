# Deploying

A web app ships as a package: `charmi package` builds a `.deb` (or `.rpm`) with a systemd service.  Say where it
listens and that it reports readiness:

```toml
[package.service]
kind = "notify"
listen = "127.0.0.1:8080"   # put the reverse proxy in front of this
```

That is all: redeploys are zero-downtime with no app code.

- The package has `APP.socket` beside `APP.service`.  systemd owns the listening socket and passes it to the app;
  `http.serve` serves on it instead of binding.
- `http.serve` tells systemd `READY=1` when the routes are up.  Startup work (migrations) goes before `serve`, so
  systemd counts the new version started only once it can answer.
- On SIGTERM the server says `STOPPING=1`, stops accepting, lets requests in flight and the background task finish,
  closes `web` sockets with 1001 Going Away (browsers reconnect to the new version), and exits 0.
- `dpkg -i` of a new version restarts only `APP.service`; connections that arrive meanwhile wait in the socket's
  backlog instead of getting 502 from the proxy.  Upgrading an install from before the socket existed migrates it
  (one short gap, that once).

DynamicUser and credentials (`ImportCredential=`, `LoadCredentialEncrypted=`) work unchanged: the socket belongs to
systemd, not the dynamic user.  Outside systemd (a terminal, `charmi run`) nothing changes: the app binds its address.
