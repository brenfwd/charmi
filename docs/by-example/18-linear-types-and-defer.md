# 18. Linear types and defer

A `linear struct` must be consumed exactly once on every path. Forgetting to close a connection, a file or a
transaction is a compile error, not a leak. `defer` and `errdefer` make closing easy.

```charmi
import std.io

// A linear value must be consumed exactly once on every path: forgetting to close is a compile error.
const Conn = linear struct {
    id: u32,
    pub fn open(id: u32) Conn { Conn { id } }
    pub fn send(self: &Self, out: &mut io.Stdout, msg: []u8) io.IoError!void {
        io.println(out, "conn {}: send {}", self.id, msg)
    }
    pub fn close(self: Self, out: &mut io.Stdout) void {  // takes `self` by value: consumes it
        let Conn { id } = self
        _ = io.println(out, "conn {}: closed", id)
    }
}

const Fail = enum { Refused }

fn talk(out: &mut io.Stdout, ok: bool) !void {
    let a = Conn.open(1)
    defer a.close(out)  // runs at every exit below: the end, `return`, and each `?`
    let b = Conn.open(2)
    errdefer b.close(out)  // runs only when an error leaves the function
    a.send(out, "hello")?
    if not ok { return Err(Fail.Refused) }
    b.send(out, "bye")?
    b.close(out)  // consumed by hand on the success path
    Ok()
}

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    talk(&mut out, true)?
    io.println(&mut out, "---")?
    let r = talk(&mut out, false)
    io.println(&mut out, "second call failed: {}", r.is_err())?
    Ok()
}
```

```console
$ charmi run 18-linear-types-and-defer.charmi
conn 1: send hello
conn 2: send bye
conn 2: closed
conn 1: closed
---
conn 1: send hello
conn 2: closed
conn 1: closed
second call failed: true
```

- A method with `self: Self` consumes the value. Inside it, `let Conn { id } = self` takes the value apart, which
  consumes it. `_ = e` discards a result on purpose.
- Defers run in reverse order: `b` is closed before `a`.
- `defer x.close()` right after creating `x` runs at every exit of the block. When `x` is consumed before an exit
  (here `b.close(out)` on the success path), that `defer` does not run there.
- `errdefer` runs only when the function returns an error.
- `defer { .. }` with a block may mention only plain (non-linear) values, for logging and the like.
- Collections, `String`, `File`, sockets and `Env` itself are linear. Plain values (numbers, slices, references)
  are free and need nothing.

Previous: [Closures](17-closures.md) | [Index](README.md) | Next: [Borrows and views](19-borrows-and-views.md)
