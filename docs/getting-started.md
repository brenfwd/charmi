# Getting started with Charmi

This guide takes you from a checkout of this repository to a project with tests, a dependency and an optimized
build. It assumes you already know a systems language (Rust, Zig, C++, Go). For the language itself, read
[Charmi by Example](by-example/README.md) next.

Charmi has one program, `charmi`, for everything: it compiles, runs, tests, formats, documents and manages
dependencies. `charmc` is the same program under the compiler's name.

## 1. Build the toolchain

There are no binary releases yet: you build `charmi` from this repository. You need:

- x86-64 Linux, or arm64 macOS;
- [uv](https://docs.astral.sh/uv/), which provides Python 3.12 and the pinned cmake and ninja;
- LLVM 22 with clang and lld, found as `llvm-config-22` on `PATH`, in `~/.local/opt/llvm-22`, as Homebrew's
  `llvm@22`, or through `CHARMI_LLVM_CONFIG=/path/to/llvm-config`;
- a C compiler (`clang`, else `cc`), and on Linux [zig](https://ziglang.org) 0.14 (LLVM-libc is built with its
  kernel headers and linker);
- git, and network access for the first build: the pinned sources and the seed are downloaded once, checked against
  their sha256 and cached under `~/.cache/charmi/`;
- about 8 GB of free memory (each build step peaks near 3 GB) and 10 GB of disk (the caches take about 7.5 GB).

Then, in the checkout:

```sh
./x doctor        # checks the prerequisites above and says what is missing
make install      # builds the vendored libraries and the compiler; installs `charmi` and `charmc` in ~/.local/bin
charmi --version
```

`make install` has two parts. `make vendored` builds the libraries that Charmi links statically, from pinned
sources: LLVM-libc, libc++, aws-lc, SQLite and others, and LLVM itself for the compiler. That is the long step,
about 25 minutes on a 16-core machine, and it runs once. `make compiler` then builds `charmc`: the compiler is
written in Charmi, so the build starts from a seed (a WebAssembly build of an earlier compiler, pinned by sha256
in `third_party/deps.toml`), which compiles a native stage 1, which compiles the current tree. That takes about 6
minutes the first time with [wasmtime](https://wasmtime.dev) installed (about 16 without it), 2 to 3 minutes
for a changed tree, and nothing for an unchanged one: results are cached in `~/.cache/charmi-chain/`.
[bootstrap.md](bootstrap.md) explains the seed and how to check that the compiler reproduces itself.

The last command prints something like:

```text
charmi 0.1.0 (edition 2026; charmc 22a6ddcb68a0)
```

Make sure `~/.local/bin` is on your `PATH` (`make install PREFIX=/usr/local` installs elsewhere). The install is
a copy, not a link into the checkout: the compiler and a snapshot of `std/` go to `~/.local/share/charmi/<build>/`
(the three latest builds are kept), and `charmi` and `charmc` in `~/.local/bin` link to it. `charmi` finds the
standard library beside itself; `CHARMI_STDLIB=/path/to/std` or `--stdlib DIR` names another.

## 2. Set up your editor

The VS Code extension is in `editors/vscode`. There is no Marketplace release; `make install-vscode` builds the
`.vsix` with [Bun](https://bun.sh) and installs it with the `code` command:

```sh
make install-vscode     # builds the WebAssembly server the extension bundles, the .vsix, and installs it
```

It gives highlighting, snippets, and the language server `charmi lsp`: errors as you type, hover with types,
go to definition, references, rename, completion, formatting on save, and quick fixes (for example "Add
`defer x.deinit()`" when a value that must be freed is not; see
[Linear types](by-example/18-linear-types-and-defer.md)).

The extension looks for the server in this order: the `charmi.server.command` setting, `charmi` on `PATH` or in
`~/.local/bin`, a build inside the Charmi checkout you have open, and last the server bundled in the `.vsix`.
The bundled server is a WebAssembly build of the compiler. It only checks code: diagnostics, hover and
navigation. It cannot build or run programs. Install a native `charmi` for everything else. See
[editors/vscode/README.md](../editors/vscode/README.md) for the settings.

Any other editor with LSP support can run `charmi lsp` over stdio ([lsp.md](lsp.md)).

## 3. Create a project

```sh
charmi new hello
cd hello
charmi run
```

```text
     Created program package `hello` in hello/
        Next: cd hello && charmi run (and `charmi test`)
Hello, world!
```

`charmi new` makes this layout and runs `git init`:

```text
hello/
├── .gitignore          # /target/
├── charmi.toml
└── src/
    └── main.charmi
```

`charmi.toml` is the package manifest. A new one names the package and turns on two checks that every compile
makes: a limit on file length, and a refusal of `unsafe` code that is not explicitly allowed:

```toml
[package]
name = "hello"
version = "0.1.0"

[lints]
max_file_lines = 1000

[audit]
deny_unsafe = true
```

`src/main.charmi` is the program, with a test beside it:

```charmi
// `charmi run` builds and runs this program; `charmi test` runs its tests.

import std.testing

pub fn main(env: &Env) !void {
    env.stdout().print(greeting())
}

fn greeting() []u8 { "Hello, world!\n" }

test "greeting" {
    testing.expect_eq([]u8, "Hello, world!\n", greeting())?
}
```

`main` takes `env: &Env`, the handle for all I/O. `!void` means it returns nothing or an error; the last
expression is the result, so `main` returns what `print` returns (an `IoError!void`, which fits `!void`). In the
middle of a body, `?` passes an error up, and a `!void` body that ends in a statement returns `Ok()`. The runtime
owns the `Env` and finishes it after `main` returns (see [Hello world](by-example/01-hello-world.md)).

Every file under `src/` is a module named by its path: `src/geo/point.charmi` is imported as
`import geo.point`, and can start with `package geo` (its directory). Items are private to their module unless
marked `pub`; `pub(package)` makes them visible in the same directory. `import geo.point.Point` imports one item,
`import geo.util as u` renames. `charmi new NAME --lib` makes a library instead (`src/NAME.charmi`, imported as
`import NAME`), `charmi new NAME --template web` a small web application, and `charmi init` makes a package in an
existing directory.

A single file needs no package: `charmi run file.charmi` builds and runs it.

## 4. The everyday commands

Run these inside the package (any directory below its `charmi.toml`).

| Command | What it does |
| --- | --- |
| `charmi check` | Reports errors and lints without generating code. The fastest feedback. |
| `charmi run [-- ARGS]` | Builds and runs the program with ARGS. |
| `charmi build` | Builds `target/dev/hello` (no optimization). |
| `charmi build --release` | Builds `target/release/hello` with `-O2`. |
| `charmi test` | Runs every `test` block, each in its own process, with a leak check. |
| `charmi bench` | Times every `bench` block in an optimized build. |
| `charmi fmt` | Formats the package. There is one style and no options. `--check` only reports. |
| `charmi doc` | Writes HTML docs for the package and std into `target/doc/` (`--open` opens them). |
| `charmi watch [CMD]` | Runs `check` (or CMD: `test`, `run`, `build`, ...) again on every save. |
| `charmi explain CODE` | Says what a diagnostic code means, with an example and the fix. |
| `charmi lldb target/dev/hello` | Debugs it with Charmi's printers loaded (`charmi gdb` too; [Debugging](debugging.md)). |
| `charmi clean` | Removes `target/`. |
| `charmi help CMD` | Shows one command's options. |

Status lines (`Compiling`, `Finished`) go to stderr on a terminal; add `-v` to see them elsewhere and `-q` to hide
them. `charmi test` prints:

```text
test main: "greeting" ... ok

test result: ok. 1 passed; 0 failed; 0 filtered out
```

`charmi test --filter NAME` runs the tests whose name contains NAME, and `--list` lists them. A failing test
prints what was expected and what it got, and the command exits with status 1. Tests run in the package root
(`fixtures/x.txt` opens as written), and `testing.skip("reason")?` marks a test `SKIPPED` without failing the run.
`charmi test --sim` runs each test as a deterministic simulation: fiber schedulers pick the next fiber from a
seeded generator, the seed is printed, and a failure prints the `charmi test --sim --seed 0xN ...` command that
replays it exactly ([by example 59](by-example/59-deterministic-simulation.md)).

Builds are cached (in `~/.cache/charmi`): rebuilding an unchanged package replays the result at once.

## 5. Add a dependency

A dependency is another package, given by a path or a git URL. Make a library next to `hello` and add it:

```sh
cd ..
charmi new textutil --lib
cd hello
charmi add ../textutil
charmi tree
```

```text
      Adding textutil (path ../textutil) to [dependencies]
hello v0.1.0
└── textutil v0.1.0 (path ../textutil)
```

`charmi add` writes the entry into `charmi.toml` and records it in `charmi.lock` (commit both):

```toml
[dependencies]
textutil = { path = "../textutil" }
```

The new library has one function, `pub fn add(a: u32, b: u32) ?u32`. Use it from `src/main.charmi`:

```charmi
import std.testing
import textutil

pub fn main(env: &Env) !void {
    let sum = textutil.add(2, 3) ?? 0
    env.stdout().println("Hello, world! 2 + 3 = {}", sum)?
}

test "add" {
    expect textutil.add(2, 3) == Some(5)
}
```

`charmi run` now prints `Hello, world! 2 + 3 = 5`.

A dependency's modules are named by the dependency, then their path under its `src/`: `src/http/parse.charmi` of
dependency `http` is `import http.http.parse`. A library that wants shorter names re-exports them from its root
file.

A git dependency works the same way: `charmi add github.com/foo/http` picks the highest version tag, and
`charmi add github.com/foo/http@v1.4.1` (or `--tag`, `--branch`, `--rev`) a given one. `charmi update` moves
tag and branch dependencies to their current commits; `charmi remove NAME` removes one. Only `charmi add`,
`fetch` and `update` use the network. There is no package registry yet.

## 6. Benchmarks

A `bench` block sits beside the tests. The code before `measure { .. }` is setup; the `measure` block is what is
timed. `bench.keep(x)` stops the optimizer from removing work whose result is unused. Add this to the
`src/main.charmi` above:

```charmi
import std.bench

bench "add small numbers" {
    let a: u32 = 2  // setup: runs once, not timed
    measure { _ = bench.keep(textutil.add(bench.keep(a), 3)) }
}
```

```text
$ charmi bench
bench main: "add small numbers" ... 1.69 ns/iter (+- 1.5%, min 1.52 ns, wall 1.69 ns, 0 allocs, 199 samples)
```

`charmi bench --save base` stores the results, and a later `charmi bench --compare base` says what got faster or
slower. A test and a bench cannot share a name.

## 7. Profiles

A profile is a named set of build settings. There are three: `dev` (the default, `-O0`), `release`
(`--release`, `-O2`) and `small` (`--profile small`, `-Os`). Each builds into `target/<profile>/`. Change one,
or add your own, in `charmi.toml`:

```toml
[profile.release]
debug = true            # -g in release builds too

[profile.fast]
inherits = "release"
opt-level = 3           # 0, 1, 2, 3 or "s"; also debug, static, leak-check
```

```text
$ charmi build --profile fast -v
   Compiling hello v0.1.0
    Finished fast [-O3 -g] target/fast/hello in 3.57s
```

A command-line flag wins over the profile: `charmi build --release -O3`.

## 8. Workspaces

A workspace holds several packages with one `charmi.lock`, one `target/` and one set of profiles. The root
`charmi.toml` needs only a `[workspace]` table; `charmi new` inside it adds members:

```sh
mkdir mono && cd mono
printf '[workspace]\nmembers = ["crates/*"]\n' > charmi.toml
charmi new crates/app
charmi new crates/util --lib
cd crates/app && charmi add ../util && cd ../..
charmi build                # every program member: target/dev/app
charmi run -p app           # one member
charmi test                 # every member's tests, then a summary
```

```text
test summary (2 packages):
  ok      app (crates/app)
  ok      util (crates/util)
```

`-j N` runs `N` members at a time; [Workspaces](by-example/52-workspaces.md) is a complete example, and
[Build options](by-example/51-build-options.md) shows `[options]` and `--option`.

Inside `crates/app`, plain `charmi run` works on `app` alone and still uses the root's lock, `target/` and
profiles. Put `/target/` in the root's `.gitignore`.

## 9. Checks for CI

```sh
charmi fmt --check          # exit 1 and a diff if a file is not formatted
charmi check
charmi test
charmi audit --deny-unsafe --require-safety   # every `unsafe` must be allowed and explained
```

[Unsafe code and audit](by-example/37-unsafe.md) shows what `charmi audit` reports, and
[Audited functions](by-example/49-audited.md) adds `@audited("reason")`.

`--json` on `build`, `check`, `run` and `test` prints one JSON object per line for tools (`diagnostic`,
`artifact`, `test`, `finished`). `charmi toolchain pin` records in `charmi.toml` which compiler build a workspace
expects, and every command then warns when another one runs (`charmi help toolchain`).

## 10. Charmi for Rust developers

Charmi has Rust-like ownership (no GC, explicit errors, exhaustive `match`) with Zig-like explicit allocation and
compile-time safety proofs instead of panics or lifetime parameters.

| Rust | Charmi | Notes |
|---|---|---|
| `if let Some(x) = e` / `while let` | `if e is Some(x)` / `while it.next() is Some(x)` | `is` binds in `if` / `while` and `and` chains (`if a is Some(x) and x > 0`); `e is P` is also a boolean test |
| `let P(x) = e else { return .. }` | `let P(x) = e else { return .. }` | Linear non-matching value: `else \|other\| { other.deinit()  return .. }` |
| `?` with `impl From<E1> for E2` | `@from` on enum variant, or `.map_err(E.V)?` | `@from(AllocError, None) Internal` also lifts `?T` (`None` -> `Internal`); `opt.ok_or(e)?` for explicit errors |
| `Drop` (implicit) | `defer var x = T.init(a)` (explicit, linear-checked; `errdefer var` for rollbacks) | Linear values are never released implicitly: an unreleased one is `L0001`.  The deferred release runs on every exit unless `x` was consumed or returned; `defer x.deinit()` after a plain binding is the same |
| `==` / `matches!(e, P)` | `==` / `e is P` | `==` works on payload-free enums, `?T`, slices, `Str`, `String`, and arrays |
| `struct Id(u32);` (newtype) | `const Id = distinct u32` | `distinct(.niche = u32.MAX) u32` packs `?Id` into 4 bytes; `.additive` / `.all` opt into arithmetic |
| `IndexVec<Id, T>` | `std.collections.TypedArena(T, Id)` | `arena.push(x)?` mints `Id`; `arena.get(id)?` borrows `&T` |
| `&str` / `String` / `&[u8]` | `Str` / `String` / `[]u8` | String literals coerce to `Str` (UTF-8 checked at compile time) or `[]u8` |
| `println!("x = {}", x)` | `env.stdout().println("x = {}", x)?` | `out.println(..)` on any writer; also `fmt(..).write_to(&mut out)?` |
| `Vec<T>`, `HashMap<K, V>`, `Arc<T>` | `List(T)`, `Map(K, V)`, `Shared(T)` | Constructed with an explicit `Allocator` (`List(T).init(alloc)` or `xs.init_like()`); `&xs` passes a `List(T)` as `[]T` (and a `String` as `[]u8`), as `&v` derefs to `&[T]` |
| `#[derive(..)]` / traits | `std.meta` + interfaces (`dyn I`, `@satisfies(I)`) | Comptime reflection and inferred escape analysis; no lifetime annotations |
| `f(&mut w)` for `w: &mut dyn Write` | `f(&mut w)` for `w: dyn io.Writer` | A call makes the view `dyn io.Writer(&mut w)`; elsewhere write it out |
| `panic!` / bounds panic | No panics; compile-time proofs | Bounds, division and shifts are proved via `for i in 0..xs.len`, `if i < xs.len`, `Range`, `xs.get(i)`; an overflowing `+` stops the program instead of wrapping, and `+%` wraps on purpose |
| `io::Error` + anyhow `.context(path)` / Go `*PathError` | `std.io.IoError`, context built in | `fs.File.open(fs, "app.toml")?` fails as `open "app.toml": no such file or directory (ENOENT)`, through `?` and `main`; test it with `e.is(.NotFound)` |
| `#[must_use]` / `let _ =` | `T0905` on an unused `E!T` result | Plain integer returns (e.g. `atomic.fetch_add`) are not `T0905`, so `let _ =` is not needed |

Std already provides `std.str.trim` / `Str.trim()`, `std.mem.eql` (prefer `==` on `[]u8`, `Str`, `String`),
`std.math.to_be_bytes`, byte literals (`b'x'`, `u8`) and Unicode scalar literals (`'x'`, `u32`).

```charmi
import std.collections.TypedArena
import std.io
import std.sync.Atomic
import std.testing

const ItemId = distinct(.niche = u32.MAX) u32

const ParseError = enum {
    @from(AllocError, None) Internal,
    @from Io(IoError),
    Empty,
}

const Entry = struct {
    name: Str,
    count: u32,
}

fn parse_line(line: Str) ParseError!(Str, u32) {
    let Some((k, v)) = line.split_once("=") else { return Err(ParseError.Empty) }
    let n = v.trim().parse_int(10).ok_or(ParseError.Empty)?
    let count = u32.try_from(n)?
    Ok((k.trim(), count))
}

fn run_demo(alloc: Allocator, out: &mut io.Stdout) ParseError!void {
    defer var items = TypedArena(Entry, ItemId).init(alloc)

    let (name, count) = parse_line("apples = 3")?
    let id = items.push(Entry { name, count })?
    let entry = items.get(id)?
    if entry.name == "apples" and entry.count is 3 {
        out.println("item: {} ({})", entry.name, entry.count)?
    }

    defer var hits = Atomic(u32).init(0)
    hits.fetch_add(1, .Relaxed)  // a plain u32 result: no T0905, no `let _ =`
    Ok()
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    run_demo(env.allocator(), &mut out)
}

test "rust mapping demo" (alloc: Allocator) {
    defer var items = TypedArena(Entry, ItemId).init(alloc)
    let (name, count) = parse_line("widgets = 7")?
    let id = items.push(Entry { name, count })?
    let got = testing.expect_some(&Entry, items.get(id))?
    expect got.name == "widgets"
    testing.expect_eq(u32, 7, got.count)?
}
```

## 11. Where to go next

- [Charmi by Example](by-example/README.md): one short, runnable program per feature, from values to
  networking, and on to time, hashing, crypto, compression, SIMD, line and datagram framing, protocol upgrades,
  `@audited`, property tests, build options, workspaces, embedded files and WebAssembly.
- [debugging.md](debugging.md): lldb and gdb on a Charmi program: printers, what to type.
- [idioms.md](idioms.md): "Effective Charmi", rules for idiomatic code, each with a before and after.
- [spec/index.md](spec/index.md): the language specification, the source of truth.
- [std/index.md](std/index.md): the standard library, module by module.
- [The `charmi` skill](../skills/charmi/SKILL.md): a compact reference to hand to a coding agent that writes Charmi.
- [examples/](../examples/README.md): longer programs (an HTTP static site, a fiber echo server, compression,
  crypto, a Minecraft server in `examples/minecraft`). Cryptography, RSA and TLS are `std.crypto` (aws-lc, built
  in): `import std.crypto.sign.rsa`, `import std.crypto.tls`; nothing to install.
