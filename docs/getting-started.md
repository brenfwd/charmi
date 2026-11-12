# Getting started with Charmi

This guide takes you from a checkout of this repository to a project with tests, a dependency and an optimized
build. It assumes you already know a systems language (Rust, Zig, C++, Go). For the language itself, read
[Charmi by Example](by-example/README.md) next.

Charmi has one program, `charmi`, for everything: it compiles, runs, tests, formats, documents and manages
dependencies. `charmc` is the same program under the compiler's name.

## 1. Build the toolchain

There are no binary releases yet. You build `charmi` from this repository. The compiler is written in Charmi, so
the build starts from a checked-in seed (a WebAssembly build of an earlier compiler) and uses it to build the
current one.

You need:

- a git checkout of this repository (it contains the seed; the build needs no download beyond `uv sync`),
- Linux x86-64, or arm64 macOS (see below),
- Python 3.12 and [uv](https://docs.astral.sh/uv/),
- LLVM 22.1 with its static libraries. `tools/llvm_config.py` finds it through `CHARMI_LLVM_CONFIG`,
  `llvm-config-22` on `PATH`, or `~/.local/opt/llvm-22`,
- a C compiler for linking (`$CC`, else `clang`, else `cc`),
- about 8 GB of free memory (each build step peaks near 3 GB; the first link of the macOS route near 6 GB).

Then, in the checkout:

```sh
uv sync
uv run python tests/charmc/wasm_build.py
export PATH=$PWD/build/bin:$PATH
charmi --version
```

The second command builds the compiler and links `build/bin/charmi` (and `build/bin/charmc`) to it. The first
build takes about 12 minutes; later builds of a changed tree take 2-3 minutes, and an unchanged tree costs
nothing, because results are cached in `~/.cache/charmi-chain/`. The last command prints something like:

```text
charmi 0.1.0 (edition 2026; charmc 38f065994710)
```

On macOS, run `uv run python tests/charmc/build.py` instead of `wasm_build.py`. It has the same prerequisites,
takes longer the first time, and links the same `build/bin/charmi`. [bootstrap.md](bootstrap.md) explains both routes and how to check that the compiler
reproduces itself.

`charmi` finds the standard library through its own location (`std/` in the checkout). If you copy the binary
somewhere else, point it at the library with `CHARMI_STDLIB=/path/to/charmi/std` or `--stdlib DIR`.

## 2. Set up your editor

The VS Code extension is in `editors/vscode`. There is no Marketplace release; build a `.vsix` with
[Bun](https://bun.sh) (and the `code` command on `PATH`):

```sh
cd editors/vscode
bun install
bun run package
code --install-extension charmi-0.1.0.vsix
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
        Next: cd hello && charmi run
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

`charmi.toml` is the package manifest. A new one holds only the name:

```toml
[package]
name = "hello"
```

`src/main.charmi` is the program, with a test beside it:

```charmi
// `charmi run` builds and runs this program; `charmi test` runs its tests.

import std.testing

pub fn main(env: Env) !void {
    errdefer env.finish()
    var out = env.stdout()
    out.print(greeting())?
    env.finish()
    Ok()
}

fn greeting() []u8 { "Hello, world!\n" }

test "greeting" {
    testing.expect_eq([]u8, "Hello, world!\n", greeting())?
}
```

`main` takes `env: Env`, the handle for all I/O. `!void` means it returns nothing or an error, and `?` passes an
error up. `Env` must be finished on every path: here `errdefer` finishes it if `print` fails and the last lines
finish it on success. The shorter `defer env.finish()`, used below and in
[Charmi by Example](by-example/01-hello-world.md), does both.

Every file under `src/` is a module named by its path: `src/geo/point.charmi` is imported as
`import geo.point`, and can start with `package geo` (its directory). Items are private to their module unless
marked `pub`; `pub(package)` makes them visible in the same directory. `import geo.point.Point` imports one item,
`import geo.util as u` renames. `charmi new NAME --lib` makes a library instead (`src/NAME.charmi`, imported as
`import NAME`), and `charmi init` makes a package in an existing directory.

A single file needs no package: `charmi run file.charmi` builds and runs it.

## 4. The everyday commands

Run these inside the package (any directory below its `charmi.toml`).

| Command | What it does |
| --- | --- |
| `charmi check` | Reports errors without generating code. The fastest feedback. |
| `charmi run [-- ARGS]` | Builds and runs the program with ARGS. |
| `charmi build` | Builds `target/dev/hello` (no optimization). |
| `charmi build --release` | Builds `target/release/hello` with `-O2`. |
| `charmi test` | Runs every `test` block, each in its own process, with a leak check. |
| `charmi bench` | Times every `bench` block in an optimized build. |
| `charmi fmt` | Formats the package. There is one style and no options. `--check` only reports. |
| `charmi doc` | Writes HTML docs for the package and std into `target/doc/` (`--open` opens them). |
| `charmi watch [CMD]` | Runs `check` (or CMD: `test`, `run`, `build`, ...) again on every save. |
| `charmi clean` | Removes `target/`. |
| `charmi help CMD` | Shows one command's options. |

Status lines (`Compiling`, `Finished`) go to stderr on a terminal; add `-v` to see them elsewhere and `-q` to hide
them. `charmi test` prints:

```text
test main: "greeting" ... ok

test result: ok. 1 passed; 0 failed; 0 filtered out
```

`charmi test --filter NAME` runs the tests whose name contains NAME, and `--list` lists them. A failing test
prints what was expected and what it got, and the command exits with status 1.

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
hello
└── textutil v0.0.0 (path ../textutil)
```

`charmi add` writes the entry into `charmi.toml` and records it in `charmi.lock` (commit both):

```toml
[dependencies]
textutil = { path = "../textutil" }
```

The new library has one function, `pub fn add(a: u32, b: u32) ?u32`. Use it from `src/main.charmi`:

```charmi
import std.io
import std.testing
import textutil

pub fn main(env: Env) !void {
    defer env.finish()
    let sum = textutil.add(2, 3) ?? 0
    io.println(&mut env.stdout(), "Hello, world! 2 + 3 = {}", sum)
}

test "add" {
    testing.expect(textutil.add(2, 3) == Some(5))?
}
```

`charmi run` now prints `Hello, world! 2 + 3 = 5`.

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
bench main: "add small numbers" ... 3.84 ns/iter (+- 2.6%, min 3.61 ns, wall 3.85 ns, 0 allocs, 21 samples)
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
   Compiling hello
    Finished fast [-O3 -g] target/fast/hello in 0.58s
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

`--json` on `build`, `check`, `run` and `test` prints one JSON object per line for tools. `charmi toolchain pin`
records which compiler build a workspace expects ([llm.md](llm.md) section 13).

## 10. Where to go next

- [Charmi by Example](by-example/README.md): one short, runnable program per feature, from values to
  networking, and on to time, hashing, crypto, compression, SIMD, line and datagram framing, protocol upgrades,
  `@audited`, property tests, build options, workspaces, embedded files and WebAssembly.
- [docs/llm.md](llm.md): a dense reference of the whole language, its rules and its error codes, with
  Rust and Zig equivalents.
- [docs/idioms.md](idioms.md): "Effective Charmi", rules for idiomatic code, each with a before and after.
- [docs/spec.md](spec.md): the language specification, the source of truth.
- [docs/std.md](std.md): the standard library, module by module.
- [examples/](../examples/README.md): longer programs (an HTTP static site, a fiber echo server, compression,
  crypto, a Minecraft server in `examples/minecraft`).
