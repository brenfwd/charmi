## 9. Example programs

These are normative: each must compile (or be rejected, where marked) once its features exist, and belongs in `tests/`.

### 9.1 Hello world

```
import std.env.Env
import std.io

pub fn main(env: Env) !void {
    defer env.finish()                                // consumes the linear Env at every exit
    env.stdout().println("Hello, {}!", "Charmi")
}
```

`io.println(out, "format", args..)` / `io.print` format like `fmt` (checked at compile time) and write to a writer
reference (Phase 11w, D-1824); `Stdout.println(x)` writes bytes or a formattable value (`fmt(..)`, a `Str`) and a
newline, and `fmt(..).write_to(w)` takes a writer reference or a `dyn io.Writer` (D-1829).  Strings: a literal is a
`Str` where one is expected, and `&"lit"` a `&Str` (`m.get(&"key")`, D-2748); `==`, `<` and the other orderings (D-2747) and string patterns compare a `Str` and a `String` by their bytes, `==` also inside
tuples, arrays and options (D-1822, D-1823, D-1829); `Str` and `String` share one method name per operation (D-1825).  `x.len` on a struct with no visible `len` field and a `len(self)` method is `x.len()`, so `xs.len` is the length of
slices, arrays and std's containers alike (D-1828).

Checkpoint 1 uses a reduced form with no std: `extern "c" { fn puts(s: *u8) i32 }` and `pub fn main() i32`.

### 9.2 Linearity: accepted and rejected

```
const Ticket = linear struct {
    id: u32,

    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self       // destructure: allowed in defining module
        id
    }
}

fn ok() u32 {
    let t = Ticket.new(7)
    t.redeem()
}

fn leaks(flag: bool) u32 {
    let t = Ticket.new(7)
    if flag { return 0 }               // error L0001: `t` not consumed on this path
    t.redeem()
}

fn twice() u32 {
    let t = Ticket.new(7)
    let a = t.redeem()
    a + t.redeem()                     // error L0101: `t` used after move
}
```

### 9.3 No-panic arithmetic and indexing

```
fn average(xs: []u32) ?u32 {
    if xs.len == 0 { return None }
    var sum: u64 = 0
    for x in xs {
        sum = sum.checked_add(x as u64)?       // ? on Option returns None
    }
    let n = xs.len as u64                       // range [1, isize.MAX] from the check above
    Some(u32.try_from(sum / n)?)               // division proven nonzero
}

fn third(xs: []u8) ?u8 {
    if xs.len > 2 { Some(xs[2]) } else { None }   // index proven in range
}

fn bad(xs: []u8, i: usize) u8 {
    xs[i]                               // error P0001: index not proven in range
}
```

### 9.4 Comptime generics

```
fn max(comptime T: type, a: T, b: T) T {
    comptime if not T.kind_of.is_numeric() { @compile_error("max needs a number") }
    if a > b { a } else { b }
}

fn Pair(comptime A: type, comptime B: type) type {
    return struct { first: A, second: B }    // linear iff A or B is linear
}

const P = Pair(i32, Ticket)
comptime { std.meta.assert(P.linear) }
```

### 9.5 TCP echo server (threads)

`main` owns the `Env` and `serve` the listener and the handles. Each value gets a `defer` right after it is made, which releases it at every exit of its function (`?`, `return Err(..)`, the end; 4.6, 4.7). A `JoinHandle` is not disposable, so it is stored with `try_push`, whose failure hands it back, and released by draining (decisions D-241).

```
import std.net
import std.thread
import std.collections.List

pub fn main(env: Env) !void {
    defer env.finish()
    serve(&env)?
    Ok({})
}

fn join_all(handles: List(thread.JoinHandle(void))) void {
    let empty = for h in handles.drain() { h.join() }
    empty.free_empty()
}

fn serve(env: &Env) !void {
    var listener = net.TcpListener.bind(env.net(), "0.0.0.0:7777")?
    defer listener.close()
    var handles = List(thread.JoinHandle(void)).init(env.allocator())
    defer join_all(handles)
    loop {
        match listener.accept() {
            Ok(stream) => {
                let h = match thread.spawn(handles.alloc, 256 * 1024, fn |stream| () void { echo(stream) }) {
                    Ok(h) => h,
                    Err((e, f)) => {               // the closure comes back (4.7)
                        f()                        // serve this one on this thread
                        return Err(e)              // the defers run
                    },
                }
                match handles.try_push(h) {
                    Ok(_) => {},
                    Err((e, h)) => {               // the handle comes back
                        h.join()
                        return Err(e)
                    },
                }
            },
            Err(_) => break,
        }
    }
    Ok({})                                     // the defers join the handles, close the listener
}

fn echo(stream: net.TcpStream) void {
    var buf: [4096]u8 = [0] ** 4096
    var s = stream
    loop {
        match s.read(&mut buf) {
            Ok(0) | Err(_) => break,
            Ok(n) => {                         // n: Range(usize, 1, 4097)
                if s.write_all(buf[0..n]).is_err() { break }
            },
        }
    }
    s.close()                                  // TcpStream is linear: must close
}
```

### 9.6 Binary protocol fragment

```
// VarInt decoding without panics: bounded loop, checked shifts
pub fn read_varint(r: &mut Reader) ProtoError!i32 {
    var value: u32 = 0
    for i in 0..5 {                            // i: Range(u32, 0, 5)
        let byte = r.read_u8()?
        value |= ((byte & 0x7f) as u32) << (i * 7)   // shift amount proven < 32
        if byte & 0x80 == 0 { return Ok(value.bit_cast(i32)) }
    }
    Err(ProtoError.VarIntTooLong)
}

const Connection = linear struct {
    stream: net.TcpStream,
    state: enum { Handshake, Status, Login, Play },
    cipher: ?crypto.Aes128Cfb8,
    compression: ?u32,

    pub fn disconnect(self: Connection, reason: []u8) void {
        let Connection { stream, state: _, cipher, compression: _ } = self
        match cipher {                         // the cipher is linear too: free it
            Some(c) => c.deinit(),
            None => {},
        }
        var s = stream
        _ = send_disconnect(&mut s, reason)     // Result is free; ignoring it is allowed
        s.close()
    }
}
```

