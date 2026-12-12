# 46. WebAssembly

`--target wasm32-wasi` builds a WASI preview 1 module that any WASI runtime runs. `charmi run --target
wasm32-wasi` builds it and runs it under `wasmtime` (or the command in `$CHARMI_WASM_RUNNER`). The link needs
an LLVM-libc build for wasm32 (`charmi target add wasm32-wasi` installs it, and the first `--target wasm32-wasi`
build does so itself unless `CHARMI_NO_AUTO_TARGET=1` is set), and running needs `wasmtime` installed.
`main` gets its arguments as on any target: argument 0 is the program, so `one two` gives 3.

```charmi
import std.io
import std.str.String
import std.target

// `comptime if` picks the branch while compiling, so only the matching code is built.
fn platform() []u8 {
    comptime if target.is_wasi() {
        "WebAssembly (WASI)"
    } else if target.is_linux() {
        "Linux"
    } else {
        "another OS"
    }
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    out.println("hello from {}", platform())?
    let args = env.args()
    out.println("arguments: {}", args.len())?  // argument 0 is the program, as on any target

    // Files work under a directory the runtime preopens (`--dir .`, which `charmi run` passes).
    let fs = env.fs()
    fs.write_file("note.txt", "kept in the current directory\n")?
    defer var text = String.init(env.allocator())
    let n = fs.read_to_string("note.txt", &mut text)?
    out.println("read back {} bytes", n)?
    fs.remove_file("note.txt")?
}
```

```console
$ charmi run 46-webassembly.charmi --target wasm32-wasi -- one two
hello from WebAssembly (WASI)
arguments: 3
read back 30 bytes
```

To keep the module, `charmi build 46-webassembly.charmi --target wasm32-wasi -o hello.wasm` writes it, and
`wasmtime run --dir . hello.wasm` runs it (`--dir .` preopens the current directory, which the program's file
calls need; `charmi run` passes it for you, and `$CHARMI_WASM_RUNNER` replaces the whole command, flags included).
`charmi test --target wasm32-wasi` runs the tests the same way, each in its own process.

- `comptime if target.is_wasi() { .. }` selects code while compiling, so the other branch is never built. The
  same program runs natively and as wasm; the output above says which it was.
- Pointers are 4 bytes, but `usize` stays 64 bits.
- A file path works only under a directory you grant the runtime (`wasmtime run --dir . hello.wasm`, called
  preopening, as the program above needs); without one every open fails. Test `e.kind().is(ErrorKind.NotFound)` as in
  [Files](29-files.md), not an error number: WASI's differ
  from Linux's.
- Threads (`std.thread`), sockets (`std.net`), `std.event` and [fibers](28-fibers.md) are not available: calling
  one is compile error F0204 (`charmi explain F0204`); importing one that is never called builds. `std.crypto`
  works, RSA included. Spawning a process fails at run time with `ENOSYS`.
- WASI preview 1 only: no components and no browser target.
- Next steps: [examples/](../../examples/README.md) for longer programs, [spec.md](../spec/index.md) for the target
  list.

Previous: [Embedding files](45-embedding.md) | [Index](README.md) | Next: [Line and datagram framing](47-line-framing.md)
