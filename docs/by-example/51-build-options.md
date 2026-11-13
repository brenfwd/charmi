# 51. Build options

A feature (`--features tls`) switches something on. An option carries a value: how many players a server allows,
what its greeting says, whether it logs. `[options]` in `charmi.toml` declares each one with its default, and
`--option NAME=VALUE` changes it for one build. The type is the default's: a boolean, a whole number or a one-line
string.

`charmi.toml`
```toml
[package]
name = "server"

[options]
max_players = 20
verbose = false
motd = "hello"
```

`src/main.charmi`
```charmi
import std.build
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    const MAX: u32 = build.option(u32, "max_players")
    let motd = build.option([]u8, "motd")
    io.println(&mut out, "server starting (max {}, motd: {})", MAX, motd)?
    comptime if build.option(bool, "verbose") {
        io.println(&mut out, "verbose logging on")?
    }
    comptime if build.profile() == build.Profile.Debug {
        io.println(&mut out, "profile: debug")?
    } else {
        io.println(&mut out, "profile: release/size")?
    }
    Ok()
}
```

```console
$ charmi run
server starting (max 20, motd: hello)
profile: debug
```

```console
$ charmi run --option max_players=50 --option verbose=true --option motd=welcome
server starting (max 50, motd: welcome)
verbose logging on
profile: debug
```

- `--option` is repeatable and works on every command that compiles (`build`, `run`, `check`, `test`). The last
  value of a name wins. In a workspace, `--option app/max_players=50` sets the option of the member `app`.
- Code reads an option at compile time with `std.build.option(T, "name")`, so `comptime if` drops what is off from
  the program:

```charmi
import std.build

const MAX: u32 = build.option(u32, "max_players")      // an integer type that holds the value
comptime if build.option(bool, "verbose") { log_all() }  // a bool
let greeting: []u8 = build.option([]u8, "motd")         // a string
```

- `std.build.profile()` answers `Profile.Debug` (`-O0`), `Profile.Release` (`-O1` to `-O3`) or `Profile.Size` (`-Os`).
- Mistakes are errors that say what to do. A name the manifest lacks is `D023`, with the nearest name:

```text
error[D023]: package `server` has no option `max_playes`
  = help: did you mean `max_players`?  options are: max_players, verbose, motd
```

  A value of the wrong type is `D023` too: ``error[D023]: `--option verbose=maybe`: `verbose` is a boolean, not `maybe` ``.
- The build cache includes the `--option` values, so changing one rebuilds, and an unchanged build is still a hit.
- Options are not features: features only add up across packages, an option has one value per package per build.

Previous: [Property tests and test order](50-fuzz-and-shuffle.md) | [Index](README.md) | Next: [Workspaces](52-workspaces.md)
