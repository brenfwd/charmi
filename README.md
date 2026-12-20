# Charmi

**A systems language that won't crash and won't leak, and you don't write lifetimes to get that.**

Charmi compiles ahead of time through LLVM to fully static binaries. It reads like Zig and has Rust's ownership
model, and it goes further in three ways:

- **No panics.** There is no `unwrap`, no `panic` and no hidden bounds check. Indexing, division and recursion are
  proven safe at compile time, or you say what should happen instead. Integer overflow never wraps silently: where
  the compiler cannot rule it out, the program stops at that line, and `+%` wraps when wrapping is what you mean.
- **Linear types.** A file, socket or lock must be consumed exactly once on every path. Forgetting to close one is
  a _compile error_, not a bug you find in production.
- **No lifetimes.** A returned reference comes from a parameter. That's the whole rule.

The compiler (`charmc`) is written in Charmi and compiles itself.

> Charmi is pre-1.0: the language and the standard library still change, and nothing is kept for backward
> compatibility yet. It builds from source on x86-64 Linux and arm64 macOS; there are no binary releases and no
> package registry yet.

---

## Show me

### Units the compiler checks

```rs
const Meters  = distinct(.additive) f64
const Seconds = distinct(.additive) f64

fn speed(d: Meters, t: Seconds) Meters / Seconds { d / t }

speed(Meters.from(150.0), Seconds.from(60.0))   // 2.5, a Meters/Seconds
speed(Seconds.from(60.0), Meters.from(150.0))   // compile error: expected `Meters`, found `Seconds`
```

### Leaks are compile errors

```rs
const Conn = linear struct {
    id: u32,

    pub fn open(id: u32) Conn { Conn { id } }
    pub fn close(self: Self) void { let Conn { id: _ } = self }   // takes `self` by value: consumes the Conn
}

fn talk(ok: bool) Fail!void {
    let a = Conn.open(1)
    defer a.close()           // runs on every exit: the end, `return`, and each `?`
    let b = Conn.open(2)
    if not ok {
        b.close()
        return Err(.Refused)
    }
    b.close()                 // delete this line and `talk` does not compile: `b` would leak (L0001)
}
```

### Safety proved at compile time, with no runtime checks

```rs
const Digit = Range(u8, 0, 10)               // a u8 known to be in [0, 10)

fn to_digit(c: u8) ?Digit {
    if c >= b'0' and c <= b'9' { Some(c - b'0') } else { None }   // the `if` proves the range
}

fn last(xs: []u8) ?u8 {
    if xs.len == 0 { return None }
    Some(xs[xs.len - 1])                     // proven in bounds, so no check is emitted
}

@recursive(max_depth = 32)                   // recursion has a bound: going deeper is an error value, not a crash
fn depth(n: u32) !u32 { if n == 0 { Ok(0) } else { Ok(depth(n - 1)? + 1) } }
```

### Errors are values, and `?` knows how to convert them

```rs
const LoadError = enum {
    @from Io(IoError),               // `?` on an IoError wraps it here
    @from(AllocError) OutOfMemory,
    @from(None) Missing,             // `?` on a `None` becomes `Missing`
}

fn port(fs: &Fs, alloc: Allocator) LoadError!u16 {
    defer let bytes = fs.read_file(alloc, "port.txt")?   // freed on every path; an IoError becomes `Io`
    let text = Str.from_utf8(&bytes).ok()?               // not UTF-8: `Missing`
    let n = text.trim().parse_int(10)?                   // not a number: `Missing`
    Ok(u16.try_from(n)?)                                 // out of range: `Missing`
}
```

### All I/O goes through one value

```rs
pub fn main(env: &Env) !void {      // `Env` is the only door to the outside world
    env.stdout().println("Hello, {}!", "world")?
}
```

More: [Charmi by Example](docs/by-example/README.md) (one short, runnable program per feature, from hello world to
fibers, macros and reflection) and [examples/](examples/README.md) (JSON, crypto, SIMD, DNS over UDP, threads, an
HTTP server, a Raft key-value store, and a **Minecraft server** in [examples/minecraft](examples/minecraft)).

---

## Quick start

```sh
./x doctor       # check the prerequisites below, optional accelerators, and disk space
make install     # build the vendored libraries and the compiler; install `charmi` and `charmc` in ~/.local/bin
charmi new hello && cd hello && charmi run
```

This is the one install path; [docs/getting-started.md](docs/getting-started.md) walks through the same steps and
on to tests, dependencies and release builds.

### Prerequisites

| Need | Notes |
| --- | --- |
| x86-64 Linux, or arm64 macOS | |
| [uv](https://docs.astral.sh/uv/) | it provides Python 3.12 and the pinned cmake and ninja |
| LLVM 22 with clang and lld | found as `llvm-config-22` on `PATH`, in `~/.local/opt/llvm-22`, as Homebrew's `llvm@22`, or through `CHARMI_LLVM_CONFIG` |
| A C compiler | `clang`, else `cc` |
| [zig](https://ziglang.org) 0.14 (Linux only) | LLVM-libc is built with its Linux kernel headers and linker |
| git, and the network once | the pinned sources and the seed are downloaded, checked against their sha256 and cached |
| About 8 GB of free memory, 10 GB of disk | each build step peaks near 3 GB; the caches take about 7.5 GB |
| Optional: [wasmtime](https://wasmtime.dev) | runs the seed in about a minute; the bundled C interpreter needs about ten |
| Optional: [Bun](https://bun.sh) and `code` on `PATH` | only for the VS Code extension |

### What `make install` builds

Charmi links nothing from the host: every program it builds, the compiler included, is fully static.

1. **The vendored libraries** (`make vendored`): the pinned sources of `third_party/deps.toml` are fetched and
   built for this host: LLVM-libc, libc++, aws-lc, SQLite, zlib, zstd and others, and LLVM, clang and lld as static
   libraries for `charmc` itself. This is the long step, about 25 minutes on a 16-core machine, and it runs once:
   the results are cached under `~/.cache/charmc` and `~/.cache/charmi`.
2. **The compiler** (`make compiler`, the same as `./x bootstrap`): the build starts from a seed, a WebAssembly
   build of an earlier `charmc` that is pinned by sha256 in `third_party/deps.toml` and downloaded from this
   repository's releases. The seed compiles a native stage 1, and stage 1 compiles the current tree. About 6
   minutes the first time with wasmtime (16 without), 2 to 3 for a changed tree, nothing for an unchanged one
   (`~/.cache/charmi-chain`).
3. **The install**: a copy of the compiler and a snapshot of `std/` in `~/.local/share/charmi/<build>/` (the three
   latest builds are kept), with `charmi` and `charmc` (one program under two names) linked from `~/.local/bin`.
   `make install PREFIX=/usr/local` installs elsewhere. `charmi` finds the standard library beside itself;
   `CHARMI_STDLIB=/path/to/std` names another.

`./x bootstrap --verify` also builds stages 2 and 3 and checks that they are byte-identical: the compiler
reproduces itself. [docs/bootstrap.md](docs/bootstrap.md) explains the seed and the stages.

Cross-compiling (`charmi build --target aarch64-linux`, `--target wasm32-wasi`) needs that target's libraries:
`make vendored TARGETS="aarch64-linux wasm32-wasi"`, or `make vendored-all` for every target this host can build.

### Everyday commands

```sh
charmi new hello && cd hello
charmi run              # build and run
charmi test             # run the `test` blocks, each in its own process, with a leak check
charmi check            # errors only, no code generation: the fastest feedback
charmi build --release  # optimized, into target/release/
charmi fmt              # the one style
charmi explain L0001    # what a diagnostic means, with an example and the fix
```

### Editors

```sh
make install-vscode     # builds and installs the VS Code extension (needs Bun and `code`)
```

The extension gives you highlighting, diagnostics as you type, hover with types, go to definition, rename,
completion, format on save and quick fixes. Any other LSP editor can run `charmi lsp` over stdio
([docs/lsp.md](docs/lsp.md)).

---

## Documentation

| | |
| --- | --- |
| [Getting started](docs/getting-started.md) | install, a first project, tests, dependencies, profiles, workspaces, a Rust mapping |
| [Charmi by Example](docs/by-example/README.md) | one runnable program per feature |
| [Effective Charmi](docs/idioms.md) · [Style](docs/style.md) | what idiomatic code looks like, and the lints that check it |
| [Language specification](docs/spec/index.md) | the source of truth for the language |
| [Standard library guide](docs/std/index.md) | `std`, module by module; the first-party packages are in [pkg/](pkg/) |
| [Tooling](docs/tooling.md) · [Debugging](docs/debugging.md) · [Language server](docs/lsp.md) | lints and fixes, `charmi code`, packaging, lldb and gdb |
| [For coding agents](skills/charmi/SKILL.md) | the `charmi` skill: a compact, compiled reference for writing and debugging Charmi (also in [.agents/skills](.agents/skills/README.md)) |
| [Design notes](docs/design/README.md) · [Compiler internals](docs/internals/index.md) · [Bootstrap](docs/bootstrap.md) | why things are the way they are, and how the compiler works |

The full map is [docs/README.md](docs/README.md).

---

## Hacking on Charmi

`./x` is the developer command line (`./x help`); on Linux it runs every build inside a memory-capped systemd
scope.

```sh
./x check                        # type-check the compiler (~10 s, no link)
./x dev                          # an -O0 build of the compiler into build/dev/charmc (~90 s)
./x test tests.unit.test_std     # targeted tests: unit modules, std modules, corpus names (-k SUBSTR)
./x fmt --check                  # formatting
./x preflight                    # the fast checks to run before every push
./ci.sh --quick                  # the quick test tier, before pushing a compiler change
make test                        # the full tier
```

[CONTRIBUTING.md](CONTRIBUTING.md) has the workflow and the project's rules; [AGENTS.md](AGENTS.md) is the same
ground for coding agents, with task-specific skills in [.agents/skills](.agents/skills/README.md).

## License

Apache-2.0 with LLVM exceptions ([LICENSE](LICENSE), [NOTICE](NOTICE)). The vendored dependencies keep their own
permissive licenses ([third_party/licenses](third_party/licenses)).
