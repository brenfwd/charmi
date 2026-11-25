# 12. Error sets and lifting

Two features keep error handling short. `@from` marks a variant as the target of a conversion, so `?` converts the other error into it.
`!T` without a name infers the error set from what the function can return.

```charmi
import std.collections.List
import std.io
import std.mem.AllocError

const IoError = enum { Closed }
const ProtoError = enum { BadId(u8) }

const ConnError = enum {
    @from Io(IoError),  // `?` on an IoError wraps it in `Io`
    @from(AllocError) OutOfMemory,  // `?` on an AllocError gives `OutOfMemory`
    @from(None) Missing,  // `?` on a `None` gives `Missing`
    Proto(ProtoError),  // not marked: convert by hand
}

fn read(n: u8) IoError!u8 { if n == 0 { Err(.Closed) } else { Ok(n) } }
fn decode(b: u8) ProtoError!u8 { if b > 9 { Err(.BadId(b)) } else { Ok(b) } }

fn step(n: u8, out: &mut List(u8)) ConnError!u8 {
    let b = read(n)?  // IoError -> ConnError.Io
    out.push(b)?  // AllocError -> ConnError.OutOfMemory
    let first = out.first()?  // a `&u8`; None -> ConnError.Missing
    let v = decode(b).map_err(ConnError.Proto)?  // a payload variant is a function
    Ok(v +% *first)
}

fn port(s: []u8) !u16 {  // `!T`: the error set is inferred (`port.Error`)
    if s.len == 0 { return Err(error.Empty) }  // `error.Name` adds a variant
    var v: u32 = 0
    for c in s {
        if c < b'0' or c > b'9' { return Err(error.NotANumber) }
        v = v.checked_mul(10) ?? return Err(error.TooBig)
        v = v.checked_add((c - b'0') as u32) ?? return Err(error.TooBig)
    }
    let p = u16.try_from(v) ?? return Err(error.TooBig)
    Ok(p)
}

pub fn main(env: Env) !void {
    defer env.finish()
    defer var xs = List(u8).init(env.allocator())
    var out = env.stdout()
    let results = [step(3, &mut xs), step(0, &mut xs), step(12, &mut xs)]
    for r in results {
        match r {
            Ok(v) => out.println("ok {}", v)?,
            Err(.Io(_)) => out.println("io error")?,
            Err(.Proto(.BadId(b))) => out.println("bad id {}", b)?,
            Err(_) => out.println("other")?,
        }
    }
    xs.try_push(1)?  // hand-back `(AllocError, u8)`: `?` drops the free `u8`, as in `tx.send(v)?`
    let ports: [_][]u8 = ["8080", "http", "70000"]
    for p in ports {
        match port(p) {
            Ok(n) => out.println("port {}", n)?,
            Err(.Empty) => out.println("empty")?,
            Err(.NotANumber) => out.println("{}: not a number", p)?,
            Err(.TooBig) => out.println("{}: too big", p)?,
        }
    }
    Ok()
}
```

```console
$ charmi run 12-error-sets-and-lifting.charmi
ok 6
io error
bad id 12
port 8080
http: not a number
70000: too big
```

- `@from Io(IoError)`: `?` on an `IoError` returns `ConnError.Io(e)`.
- `@from(AllocError) OutOfMemory`: a payload-free variant; the original error is dropped.
- `@from(None) Missing`: in a function returning this error type, `?` on a `None` returns `Missing`. One per enum.
- A whole result lifts too: in a function returning `ConnError!u32`, the tail `read(n)` (an `IoError!u32`) is
  returned as is; no `Ok(read(n)?)` (D-2770).
- `@from(ProtoError, AllocError) Proto(ProtoError)`, where `ProtoError` has `@from(AllocError) OutOfMemory`,
  turns an `AllocError` into `Proto(ProtoError.OutOfMemory)` (D-2773).
- A hand-back error `(E, T)` gives an argument back with the error (`try_push`, `tx.send`).  When `T` is
  free, `?` drops it and propagates `E` by the rules above: `tx.send(v)?` in a `!T` function or one whose enum
  marks `@from(SendError)`.  A linear `T` must be taken back (`L0004`): `.or_dispose()?` calls its `deinit`,
  `.or_else_back(f)?` hands it to `f`, or `match r { .., Err((e, back)) => .. }`.
- Unmarked variants are converted by hand. `.map_err(ConnError.Proto)` works because a payload variant is a
  function from its payload to the enum.
- In `!T`, each `error.Name` adds a variant. The set is named `port.Error`, and `match` on it is checked for
  every variant.
- A `!T` set that gets both `ProtoError` (with `@from Wire(WireError)`) and `WireError` takes `WireError` through
  `Wire`: `match e { .Wire(w) => .., .Truncated => .. }`, no clash between two `Truncated`s (decisions D-3312).
- Two enums' variants with one name stay apart in a `!T` set: `Utf8Error.TooLarge(usize)` (from `path.join`) and
  `FetchError.TooLarge` (from `http.Client.init`) are two members.  Match them by enum, `Err(FetchError.TooLarge)`,
  or by `.TooLarge` / `.TooLarge(n)` while the name and shape fit one member; an ambiguous `.Name` is `T0902`,
  whose help lists the qualified patterns (decision errset-keyed-members).
- A closure's `!T` set takes the errors of its body, so `match e` on a set that took `io.IoError` must list all of
  its variants. Name the ones you handle and end with `_ =>` for everything else: `Err(.Closed) => retry(),
  Err(_) => give_up()`.

Previous: [Errors](11-errors.md) | [Index](README.md) | Next: [Guards and let-else](13-guards-and-let-else.md)
