# 31. Command-line arguments

`std.cli` reads options into a struct. Field names become `--long-names`, types decide how values parse, and
`@cli.arg(..)` adds help text, short names, defaults and environment variables.

```charmi
import std.cli
import std.io

pub const Level = enum { Debug, Info, Warn }

@cli.arg("A small file server.")
const Config = struct {
    @cli.arg("Port to listen on", short = 'p', default = "8080", env = "PORT") pub port: u16,
    @cli.arg("Directory to serve", positional) pub root: []u8,
    @cli.arg("Log level", default = "info") pub level: Level,
    /// Print every request
    pub verbose: bool,
    @cli.arg("Seconds before an idle connection closes", value_name = "SECS")
    pub idle_timeout: ?u32,
}

pub fn main(env: Env) !void {
    defer env.finish()
    let cfg = cli.parse(Config, &env).into_plain()  // `--help` prints help and exits 0; a bad option exits 2
    // A check the type cannot make: rejected as `parse` rejects a bad option.
    if cfg.root.len == 0 { cli.fail(Config, &env, "the directory is empty") }
    var out = env.stdout()
    out.println("serving {} on port {}", cfg.root, cfg.port)?
    out.println("level is warn: {}, verbose: {}", cfg.level == Level.Warn, cfg.verbose)?
    out.println("idle timeout: {}", cfg.idle_timeout ?? 0)?
    Ok()
}
```

```console
$ charmi run 31-command-line.charmi -- --level warn --verbose public
serving public on port 8080
level is warn: true, verbose: true
idle timeout: 0
```

- `bool` fields are switches (`--verbose`, `--no-verbose`); `?T` fields are optional; enums take their variant
  names in kebab case.
- `--help` prints generated help and exits 0. A bad value prints an error and the usage line and exits 2:
  `error: `--port x`: must be an integer in 0..65535`.
- The help for this program:

```text
A small file server.

usage: 31-command-line [OPTIONS] <root>

Arguments:
  <root>                      Directory to serve

Options:
  -p, --port <N>              Port to listen on [default: 8080] [env: PORT]
      --level <LEVEL>         Log level [possible values: debug, info, warn] [default: info]
      --verbose               Print every request
      --idle-timeout <SECS>   Seconds before an idle connection closes
  -h, --help                  Print help
```

- Subcommands are an enum of structs: `match cli.parse(Command, &env).into_plain() { .Serve(s) => .., .Status => .. }`.
- `parse` returns a `cli.Parsed(T)`: options that hold a list or read `--config` keep memory, so write `let opts = cli.parse(T, &env)`, `defer opts.deinit()` and read `opts.get()`; `into_plain()` is for options that own none.
- In tests, `cli.try_parse(T, &cli.Argv { words: &["prog", "--port", "1"], env: &[] }, alloc)` returns an error value
  instead of exiting.

Previous: [Arguments, environment and processes](30-processes.md) | [Index](README.md) | Next: [JSON](32-json.md)
