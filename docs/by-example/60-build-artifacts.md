# 60. Build artifacts

A release ships more than the executable: a man page, shell completions, a default config file. They describe the
program's own types, so the compiler computes them: `std.build.emit(path, bytes)` records a file at compile time,
and `charmi build --emit-artifacts` writes it. The program never runs, so a cross build (`--target`) gets its
artifacts too. A path is where the file goes below the install prefix (`share/man/man1/NAME.1`,
`share/bash-completion/completions/NAME`, `etc/NAME/NAME.toml`): `charmi package` copies
`target/release/artifacts/` into the archive as it is.

```charmi
import std.build
import std.io
import std.meta.text

/// Greets someone.
const Args = struct {
    name: []u8,
    loud: bool,
}

// A man page computed from the type at compile time (std.cli will generate the real one).
fn man_page(comptime T: type) []u8 {
    text.fmt(".TH GREET 1\n.SH NAME\ngreet \\- reads {}\n", (T.name,))
}

pub fn main(env: Env) !void {
    defer env.finish()
    build.emit("share/man/man1/greet.1", man_page(Args))
    comptime {
        for path in ["share/bash-completion/completions/greet", "share/zsh/site-functions/_greet"] {
            build.emit(path, "# completions\n")
        }
    }
    var out = env.stdout()
    out.println("hello")?
    Ok()
}
```

```console
$ charmi run 60-build-artifacts.charmi
hello
```

```text
$ charmi build --emit-artifacts            # in a package: target/dev/artifacts/
$ charmi build greet.charmi --emit-artifacts=dist
$ find dist -type f
dist/.manifest
dist/share/man/man1/greet.1
dist/share/bash-completion/completions/greet
dist/share/zsh/site-functions/_greet
```

- Both arguments are known at compile time: literals, or any comptime computation of a `[]u8` (a function like
  `man_page` built from `std.meta.text`'s `concat` and `fmt`, a loop that grows a string in a `comptime` block).
- In run-time code the call records its file when it is checked: once per instance of a generic, so
  `cli.parse(Args)` can emit `Args`'s page. In a `comptime { }` block it records once per round of a loop. Every
  function is checked, so one nobody calls still emits; a generic never instantiated, or an untaken `comptime if`
  branch, emits nothing.
- Without `--emit-artifacts` nothing is written. The build cache keeps the artifacts with the compile, so asking
  for them later is a cache hit, not a rebuild.
- `.manifest` lists what the build wrote; the next write removes a file the program no longer emits.
- Mistakes are compile errors at the call. A path must be relative, of `/`-separated names:

```text
error[K0205]: `../etc/passwd` is not an artifact path: it has a `.` or `..` name (an artifact stays inside the artifacts directory)
  = help: write a relative path of `/`-separated names, e.g. `build.emit("share/man/man1/app.1", page)`; ...
```

  Two different files at one path, or a path that is also a directory of another artifact (`doc/a` and `doc/a/b`),
  are `K0205` too, with a label at the first `emit`. The same bytes twice are one artifact.

Previous: [Deterministic simulation](59-deterministic-simulation.md) | [Index](README.md) | Next: [Fallible scopes](61-fallible-scopes.md)
