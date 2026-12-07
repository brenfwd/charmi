# 63. Multi-instance services

`@cli.app(instances)` turns one daemon binary into many independent instances, each selected with `--instance NAME`
(or `$NAME_INSTANCE`). Every instance reads `NAME.toml` beside its own `I.toml` for shared defaults, keeps
`@cli.arg(per_instance)` settings in its own file, and gets isolated state, log, and cache directories via
`app.dirs(&env)`. Adding `service` (and optionally `label = "com.example"` for macOS) exposes the generated
`NAME service install|uninstall|list [INSTANCE]` subcommand for systemd, launchd, and Windows SCM.

```charmi
import std.cli
import std.env.Env
import std.io
import std.service

@cli.app("Ring a doorbell", instances, service, label = "com.example")
const Doorbell = struct {
    @cli.arg("Port", per_instance, default = "8080") pub port: u16,
    @cli.arg("Greeting", default = "hello") pub greeting: []u8,
}

pub fn main(env: Env) !void {
    defer env.finish()
    let app = cli.parse(Doorbell, &env)
    defer app.deinit()
    let cfg = app.get()
    let dirs = app.dirs(&env)
    var out = env.stdout()
    io.println(
        &mut out,
        "instance={} port={} greeting={} state={}",
        app.instance_name() ?? "plain",
        cfg.port,
        cfg.greeting,
        dirs.state ?? ".",
    )?
    Ok()
}
```

```console
$ charmi run 63-multi-instance.charmi
instance=plain port=8080 greeting=hello state=.
```

- Run `doorbell service install eu` (or `--instance eu`) to install and start instance `eu`: on Linux it enables
  `doorbell@eu.service` and writes `doorbell@eu.socket.d/listen.conf` from `eu.toml`'s `port`; on macOS it writes
  `com.example.doorbell.eu.plist` and runs `launchctl bootstrap`; on Windows it registers `doorbell-eu` via `sc.exe`.
- Use `--dry-run` with `service install` or `service uninstall` to inspect the unit files, plists, and commands without
  touching the host.

Previous: [Comptime tables](62-comptime-tables.md) | [Index](README.md)
