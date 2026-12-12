# 18. Linear types and defer

A `linear struct` must be consumed exactly once on every path. Forgetting to close a connection, a file or a
transaction is a compile error, not a leak. `defer` and `errdefer` make closing easy.

```charmi
import std.io

// A linear value must be consumed exactly once on every path: forgetting to close is a compile error.
const Conn = linear struct {
    id: u32,
    fn open(id: u32) Conn { Conn { id } }
    fn send(self: &Self, out: &mut io.Stdout, msg: []u8) io.IoError!void {
        out.println("conn {}: send {}", self.id, msg)
    }
    fn close(self: Self, out: &mut io.Stdout) void {  // takes `self` by value: consumes it
        let Conn { id } = self
        _ = out.println("conn {}: closed", id)
    }
}

const Fail = enum { Refused }

// Hands the connection to the caller on success; closes it on every other exit.
fn dial(out: &mut io.Stdout, id: u32, ok: bool) !Conn {
    let c = Conn.open(id)
    defer c.close(out)  // skipped at `Ok(c)`: `c` is handed on there
    c.send(out, "hello")?
    if not ok { return Err(Fail.Refused) }
    Ok(c)
}

fn talk(out: &mut io.Stdout, ok: bool) !void {
    let a = dial(out, 1, true)?
    defer a.close(out)  // runs at every exit below: the end, `return`, and each `?`
    let b = dial(out, 2, ok)?
    defer b.close(out)
    b.send(out, "bye")?
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    talk(&mut out, true)?
    out.println("---")?
    let r = talk(&mut out, false)
    out.println("second call failed: {}", r.is_err())?
}
```

```console
$ charmi run 18-linear-types-and-defer.charmi
conn 1: send hello
conn 2: send hello
conn 2: send bye
conn 2: closed
conn 1: closed
---
conn 1: send hello
conn 2: send hello
conn 2: closed
conn 1: closed
second call failed: true
```

- A method with `self: Self` consumes the value. Inside it, `let Conn { id } = self` takes the value apart, which
  consumes it. `_ = e` discards a result on purpose.
- Defers run in reverse order: `b` is closed before `a`.
- `defer x.close()` right after creating `x` runs at every exit of the block where `x` is still live. Where `x` was
  handed on (`Ok(c)` in `dial`) or consumed by hand, it does not run, so one `defer` is right on every path: no
  release on the success path, no double close. A leftover `x.close()` written by hand right before the exit is legal
  but dead (it only disarms the `defer`): warning `L0203` says to delete it.  A `defer` whose value is handed off
  before every exit never runs: warning `L0204` labels each hand-off.  That includes `defer b.deinit()` before
  `xs.push(b)?`: `push` takes `b` on every path (it disposes of `b` when it cannot store it; `try_push` hands it back
  instead).  `push` needs a disposable `T`: `deinit(self: Self) void` and `pub const DISPOSABLE: bool = true`, which a
  derived `deinit` (below) has; any other linear `T` uses `try_push`.
- `defer let x = e` binds an owned linear value `x` and defers its release in one line (a plain value has nothing to
  release: `L0205`): `defer let buf = List(u8).init(a)` is
  `let buf = ..` followed by `defer buf.deinit()`. The release is the type's `@release` method, else `deinit`; a
  type whose release is named otherwise marks it, `@release pub fn close(self: Self) void { .. }`. Every rule above
  holds: it is skipped where `buf` was handed on or released by hand. `errdefer let x = e` releases only at error
  exits.
- An optional linear value, `key: ?Key`, has `Key`'s release methods: `key.deinit()` releases it when it is `Some`
  and does nothing for `None`.  So `errdefer key.deinit()` (or `defer key.deinit()`, `defer let key = load()`)
  needs no helper function, and is disarmed where `key` was unwrapped (`if key is Some(k) { k.keep() }`) or
  handed on.  `errdefer if key is Some(k) { k.deinit() }` is an error whose fix is that one call.
- A literal built from fallible calls needs no `defer` per field: in `Ok(Pair { a: open(1)?, b: open(2)? })`, a
  failing `open(2)?` releases `a` (its `deinit`) before returning.  Tuples `(open(1)?, open(2)?)` and arrays work the
  same way, and so do call arguments: in `send(open(1)?, open(2)?)` or `conn.pair(open(1)?, open(2)?)` a failing
  `open(2)?` releases the first connection.  A field or argument whose type has no release method is an error there.
- In a loop body, the `defer` runs at the end of each iteration and also at `continue`, `break`, `return` and each
  `?` inside the body: `for p in paths { let f = File.open(fs, p)?  defer f.close()  if skip(p) { continue } .. }`.
- Assigning a new value to a `var` that a `defer` names, while the old one is live, is an error (`L0003`): release the
  old value first, `buf.deinit()` then `buf = List(u8).init(a)`; the `defer` then releases the new value. Consuming
  a value on one branch only is an error too (`L0002`): the `defer` adds no hidden flag, so hand it off on every
  branch or on none (when the one branch only releases it by hand, delete that release: the `defer` does it).
- A linear iterator that has `close(self: Self)` (or else `deinit(self: Self)`), such as a channel's `Receiver`, is
  consumed by `for v in rx { total += v }`: the loop closes it at every exit (its end, `break`, `return`, `?`), so
  there is nothing to release after it.  Using `rx` after the loop is `L0101`; to keep it, iterate `&mut rx` and close
  it yourself.
- `errdefer` runs only when the function returns an error. Use it for work that must be undone only on failure
  (rolling back a partial write), and for a release that can fail (`File.close`): a `defer` must not drop an `E!T`
  (`L0206`), so close by hand with `f.close()?` on the success path and `errdefer f.close()` covers the `?`s.
- `defer { .. }` with a block may mention only plain (non-linear) values, for logging and the like.
- A struct that only owns other releasable values needs no destructor: with no `deinit` of its own and every
  linear field's type having `deinit(self: Self) void`, it gets `deinit` (and `DISPOSABLE = true`) derived, which
  releases the fields in reverse declaration order: `const Message = struct { sender: String, text: String }`, then
  `defer m.deinit()`.  It stays linear (forgetting `m` is still `L0001`); only the body is written for you.  A
  field whose release can fail (a `File`) means writing `deinit` by hand, and `@linear(manual)` opts out (spec 4.9).
- Collections, `String`, `File`, sockets and `Env` itself are linear. Plain values (numbers, slices, references)
  are free and need nothing.
- **Unforgeable tokens and typestates (`@sealed`):** mark a `struct` or `enum` `@sealed` (or `@sealed(package)`) so
  only its defining module (or package) can construct it (`N0102` outside), while keeping `pub` fields directly
  readable (`w.epoch`) and `@sealed` enums exhaustively matchable, with zero dummy seal bytes:
  `pub const Written = @sealed linear struct { pub epoch: u64, pub fn ack(self: Self) void { let Written { .. } = self }
  }`.
  Dropping a linear value automatically names its visible consuming methods (including multi-parameter transitions like
  `t.land(j)`) or same-module consumers (`Ledger.init(boot)`) in `L0001`/`L0002`.
- **Draining linear containers:** `c.drain_into(fn (x) { x.burn(led) })` consumes every element and frees the
  container; `c.try_free_empty()` frees an empty container or hands it back untouched in `Err(c)` if elements remain.

Previous: [Closures](17-closures.md) | [Index](README.md) | Next: [Borrows and views](19-borrows-and-views.md)
