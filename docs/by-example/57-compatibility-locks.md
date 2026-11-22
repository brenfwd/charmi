# 57. Compatibility locks

A wire message other programs already speak must not change under them. `@compat.locked` compares the type, at
compile time, with the shape recorded in a committed `compat.lock`; a change old peers would misread is a compile
error at the field, and its `help` says how to keep compatibility or how to accept the break. Renaming a field and
appending a `@wire.since(v)` `?T` field are compatible; removing, moving or retyping a field is not. The files of
this package are shown below.

`charmi.toml`
```toml
[package]
name = "locked"
```

`src/compat.lock`
```toml
# The shapes peers depend on (std.compat).  Edit a line only to accept a deliberate break.

[wire.Hello]
version = "i32 Varint"
name = "[]u8 Str max=64"
```

`src/main.charmi`
```charmi
import std.compat
import std.env.Env
import std.heap
import std.io
import std.wire.*

const P = Protocol { endian: .Big, varint: VarKind.LEB, bools: .Strict, prefix: .U8, max_len: 255 }

// Old clients send `version` and `name`; `@wire.since(2)` adds a field they do not send.
@compat.locked(@embed_file("compat.lock"))
pub const Hello = struct {
    @field(.Varint) pub version: i32,
    @field(.Str, max = 64) pub name: []u8,
    @since(2) pub color: ?u8,
}

pub fn main(env: Env) !void {
    defer env.finish()
    var stdout = env.stdout()
    let w = dyn io.Writer(&mut stdout)
    var out = Out.init(heap.page())
    defer out.deinit()
    encode(P, &Hello { version: 2, name: "ada", color: Some(3) }, &mut out)?
    let back = decode(P, Hello, out.as_slice())?
    io.println(w, "{} (version {}, color {})", back.name, back.version, back.color ?? 0)
}
```

```console
$ charmi run
ada (version 2, color 3)
```

Widening `name` to `max = 255` is caught where it is written:

    error[C011]: `Hello.name` changed from `[]u8 Str max=64` to `[]u8 Str max=255`: peers built against compat.lock send `[]u8 Str max=64` here
      --> src/main.charmi:13:30
       = help: keep `name` as `[]u8 Str max=64` and add the new form as a last field, `@wire.since(N) pub name_v2: ?[]u8`; or accept the break: set `name = "[]u8 Str max=255"` under `[wire.Hello]` in compat.lock

A locked type the lock does not know yet is an error whose `help` is the table to add, so the first lock is written
by pasting it.
