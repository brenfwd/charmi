# Charmi

**A systems language that won't crash and won't leak, and you don't write lifetimes to get that.**

Charmi compiles ahead of time through LLVM. It reads like Zig and has Rust's semantics, and it goes further in three ways:

- **No panics, ever.** There is no `unwrap`, no `panic` and no hidden bounds check. The compiler proves that
  arithmetic, indexing and recursion are safe, or you say what should happen instead.
- **Linear types.** A file, socket or lock must be consumed exactly once on every path. Forgetting to close one
  is a _compile error_, not a bug you find in production.
- **No lifetimes.** A returned reference comes from a parameter. That's the whole rule.

The compiler (`charmc`) is written in Charmi and compiles itself.

---

## Show me

### Units the compiler checks

```rs
const Meters  = distinct(.additive) f64
const Seconds = distinct(.additive) f64

fn speed(d: Meters, t: Seconds) f64 { d.raw() / t.raw() }

speed(Meters.from(150.0), Seconds.from(60.0))   // ok
speed(Seconds.from(60.0), Meters.from(150.0))   // compile error: the units are swapped
```

### Leaks are compile errors

```rs
const Conn = linear struct {
    id: u32,
    pub fn close(self: Self) void { ... }   // takes `self` by value, so it consumes the Conn
}

fn talk(ok: bool) !void {
    let a = Conn.open(1)
    defer a.close()           // runs on every exit: the end, `return`, and each `?`
    let b = Conn.open(2)
    errdefer b.close()        // runs only when an error leaves the function
    if not ok { return Err(Fail.Refused) }
    b.close()                 // delete this line and `talk` doesn't compile
    Ok()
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
fn depth(n: u32) !u32 { if n == 0 { return Ok(0) }  Ok(depth(n - 1)? +% 1) }
```

### All I/O goes through one value

```rs
import std.io

pub fn main(env: Env) !void {      // `Env` is linear: the only door to the outside world
    defer env.finish()
    var out = env.stdout()
    io.println(&mut out, "Hello, {}!", "world")?
    Ok()
}
```

More: [Charmi by Example](docs/by-example/README.md) (from hello world to fibers, macros and reflection),
[examples/](examples/) (JSON, crypto, SIMD, DNS over UDP, threads, and a **Minecraft server** in
[examples/minecraft](examples/minecraft)).

---

## Quick start

```sh
./x doctor       # check LLVM 22, lld/wasmtime accelerators, optional tools, and disk space
make             # bootstrap the compiler from the WebAssembly seed (downloaded once; cached)
make install     # build the vendored libraries, put `charmi` and `charmc` on your PATH (~/.local/bin)
make hello       # create and run a hello-world project
```

`make help` lists every Make target (`make vscode` and `make install-vscode` package and install the VS Code extension),
and `./x help` lists the developer workflow commands.

### Prerequisites

| Need                                           | Notes                                                                                                 |
| ---------------------------------------------- | ----------------------------------------------------------------------------------------------------- |
| Linux x86-64 or arm64 macOS                    |                                                                                                       |
| Python 3.12 + [uv](https://docs.astral.sh/uv/) | `uv sync` is run for you                                                                              |
| LLVM 22.1 with its static libraries            | found through `CHARMI_LLVM_CONFIG`, `llvm-config-22`, `~/.local/opt/llvm-22`, or Homebrew's `llvm@22` |
| A C compiler                                   | `$CC`, `clang` or `cc`                                                                                |
| [zig](https://ziglang.org) 0.14 (Linux)        | LLVM-libc's kernel headers and linker (`make vendored`); cmake and ninja come from `uv`              |
| [Bun](https://bun.sh) + `code` on PATH         | only for the VS Code extension                                                                        |
| ~8 GB of free memory                           | each build step peaks near 3 GB                                                                       |

---

## Playbook

### 1. Bootstrap the compiler (wasm route)

```sh
make compiler
# same as: uv sync && ./x bootstrap   (./x bootstrap --verify: stages 2 and 3 and their comparison)
```

The build starts from a WebAssembly build of an earlier charmc (the seed). It is not in git: each seed is a
GitHub release asset pinned by url and sha256 in `third_party/deps.toml` (`[seed]`), downloaded and checked once
into `~/.cache/charmi/deps/` (`./x deps fetch seed`; `make vendored` fetches it too; `$CHARMI_SEED_GZ` names an
offline copy). The build runs the seed to compile a native stage 1, then uses stage 1 to compile the current tree, and links the
result to `build/bin/charmi` and `build/bin/charmc`.

| Run                                   | Time                                         |
| ------------------------------------- | -------------------------------------------- |
| First build (with `wasmtime` + `lld`) | ~3-4 min (~12 min with C Wasm interpreter)   |
| Changed tree                          | ~2 min                                       |
| Unchanged tree                        | instant (cached in `~/.cache/charmi-chain/`) |

To use the slower chain route that audits the build from the original Python compiler, run
`make compiler ROUTE=chain`. See [docs/bootstrap.md](docs/bootstrap.md).

### 2. Install

```sh
make install-compiler        # links ~/.local/bin/charmi and charmc into this checkout
make install PREFIX=/usr/local   # or anywhere else
```

`make install` first runs `make vendored`: it fetches the pinned sources of `third_party/deps.toml` (sha256-checked)
and builds the C libraries charmc links for this host: LLVM-libc (static Linux executables), aws-lc (`std.awslc`)
and SQLite (`std.sqlite3`).  They are cached under `~/.cache/charmi/deps` and `~/.cache/charmc`, so a second run is a
no-op; the first takes a few minutes and needs the network once.  `make vendored-all` builds them for every target
this host can build (on Linux: x86_64-linux, aarch64-linux and wasm32-wasi; on a Mac: aarch64-macos and
wasm32-wasi), and `make vendored TARGETS="aarch64-linux wasm32-wasi"` for the ones named.  `./x doctor` lists what
is missing.

Release builds for every target are made by the manual GitHub Actions workflow `release` (`.github/workflows/release.yml`).
A release charmc is self-contained, like Go's toolchain: it embeds the vendored libraries of every target (LLVM-libc
with compiler-rt's builtins, aws-lc, SQLite, libc++, zlib/zstd) and extracts the ones a build needs into
`~/.cache/charmc` on first use, so building static programs or cross-compiling (`--target aarch64-linux`) needs no
`make vendored`, no clang and no network.  `wasm32-wasi` still links through the wasi-sdk.  Dev builds embed nothing.

The links point into the checkout, so `charmi` finds `std/` next to itself. If you copy the binary somewhere
else, set `CHARMI_STDLIB=/path/to/charmi/std`.

### 3. VS Code

```sh
make install-vscode
# same as: cd editors/vscode && bun install && bun run package && code --install-extension charmi-0.1.0.vsix
```

The extension gives you highlighting, diagnostics as you type, hover with types, go to definition, rename,
completion, format on save, and quick fixes. It uses `charmi lsp` from your PATH. Any other LSP editor can run
`charmi lsp` over stdio ([docs/lsp.md](docs/lsp.md)).

### 4. Go

```sh
charmi new hello && cd hello
charmi run            # build and run
charmi test           # run the `test` blocks
charmi build -O2      # optimized build
charmi fmt            # format
```

Next steps: [Getting started](docs/getting-started.md) · [By example](docs/by-example/README.md) ·
[Spec](docs/spec/index.md) · [Standard library](docs/std/index.md) · [Idioms](docs/idioms.md)

---

## Hacking on Charmi

Use `./x` for day-to-day compiler and stdlib development (automatically configures `PATH` and enters the `charmi.slice`
8 GB memory cap on Linux):

```sh
./x check                        # ~8s type-check of charmc/src/main.charmi
./x dev                          # ~90s -O0 build into build/dev/charmc (lld + charmc-slot)
./x test tests.unit.test_std     # run targeted unit or corpus tests (-k SUBSTR)
./x fmt --check                  # check canonical Charmi formatting
./x preflight                    # ~10s check: tracked scratch/*, fmt --check, $STAGE1 compatibility
./x gate smoke                   # pre-merge smoke + self-hosting bootstrap gate
make check                       # quick tier, about a minute
make test                        # full tier, about 14 min
```

Read [CLAUDE.md](CLAUDE.md) for the gate, the test tiers and the lane workflow, and
[docs/bootstrap.md](docs/bootstrap.md) for how self-hosting and seeds work.
