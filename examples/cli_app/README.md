# doorbell: settings with `@cli.app`

One struct gives the program its flags, its environment variables and its config file
(docs/std/22-command-lines.md "Settings: `@cli.app`").

```
charmi build -o doorbell
./doorbell --print-config                       # every setting, its value and where it came from
DOORBELL_KEEP=3d ./doorbell --listen 127.0.0.1:9000
./doorbell --config doorbell.toml --check
```

The config file is the first of `--config FILE`, `$DOORBELL_CONFIG`, `$XDG_CONFIG_HOME/doorbell/doorbell.toml`,
`<exe>/../etc/doorbell/doorbell.toml` and `/etc/doorbell/doorbell.toml` that exists; `doorbell.toml` here is an
example.  The token is a secret: only a systemd credential (`doorbell.token`), the environment (`DOORBELL_TOKEN`) or
the file sets it, and it is printed as `[REDACTED]`.

`charmi package --format deb` makes it a systemd service (`[package.service]` in charmi.toml): the .deb installs
`/usr/lib/systemd/system/doorbell.service` and starts it; the token goes into systemd's credential store:

```
echo -n 'the token' | sudo systemd-creds encrypt --name=doorbell.token - /etc/credstore.encrypted/doorbell.token
sudo systemctl restart doorbell
```
