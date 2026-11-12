# 51. Build options

A feature (`--features tls`) switches something on. An option carries a value: how many players a server allows,
what its greeting says, whether it logs. `[options]` in `charmi.toml` declares each one with its default, and
`--option NAME=VALUE` changes it for one build. The type is the default's: a boolean, a whole number or a one-line
string.

Note: the program below does not read an option yet, so its output is the same with or without `--option`; the command shows that the manifest and the flags are accepted and checked.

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
import std.io

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "server starting")?
    Ok()
}
```

```console
$ charmi run --option max_players=50 --option verbose=true --option motd=welcome
server starting
```

- `--option` is repeatable and works on every command that compiles (`build`, `run`, `check`, `test`). The last
  value of a name wins. In a workspace, `--option app/max_players=50` sets the option of the member `app`.
- Code reads an option at compile time, so `comptime if` drops what is off from the program:

```text
import std.build

const MAX: u32 = build.option(u32, "max_players")      // an integer type that holds the value
comptime if build.option(bool, "verbose") { log_all() }  // a bool
let greeting: []u8 = build.option([]u8, "motd")         // a string
```

  `std.build.option(T, "name")` and `std.build.profile()` (`Debug` for `-O0`, `Release` for `-O1` to `-O3`, `Size`
  for `-Os`) are not declared in `std/build.charmi` yet: they arrive with the next compiler seed refresh. Until then
  the command line and the manifest are checked, but a program cannot read the value, so this page's program
  does not.
- Mistakes are errors that say what to do. A name the manifest lacks is `D023`, with the nearest name:

```text
error[D023]: package `server` has no option `max_playes`
  = help: did you mean `max_players`?  options are: max_players, verbose, motd
```

  A value of the wrong type is `D023` too: ``error[D023]: `--option verbose=maybe`: `verbose` is a boolean, not `maybe` ``.
- The build cache includes the `--option` values, so changing one rebuilds, and an unchanged build is still a hit.
- Options are not features: features only add up across packages, an option has one value per package per build.

Previous: [Property tests and test order](50-fuzz-and-shuffle.md) | [Index](README.md) | Next: [Workspaces](52-workspaces.md)
