# 55. Method families

A method family gives a type one method per field of a struct, written once: `fn [name in S](self, args: ..P) R`.
It is how a client generated from a service declaration gets named, typed methods (`client.hello("world")`)
instead of a stringly `client.call("hello", ("world",))`.

```charmi
import std.io

/// A service: one `fn` field per method.
const Greeter = struct {
    pub hello: fn([]u8) []u8,
    pub count: fn() u32,
}

/// The server's side: a plain struct with the same methods.
const Server = struct {
    calls: u32,
    fn hello(self: &mut Self, who: []u8) []u8 {
        self.calls += 1
        if who == "world" { "hello, world" } else { "hello, stranger" }
    }
    fn count(self: &mut Self) u32 { self.calls }
}

// The `fn` type of `S`'s field `name`, found at compile time.
fn sig(comptime S: type, comptime name: []u8) type { field_from(S, name, 0) }

fn field_from(comptime S: type, comptime name: []u8, comptime i: usize) type {
    comptime if i >= S.fields.len {
        @compile_error("no such method")
    } else if S.fields[i].name == name {
        S.fields[i].ty
    } else {
        field_from(S, name, i + 1)
    }
}

/// A client of any service `S`: `fn [name in S]` gives it one method per field of `S`.
fn Client(comptime S: type) type {
    struct {
        server: &mut Server,
        log: dyn io.Writer,

        fn [name in S](self: &mut Self, args: ..sig(S, name).params) sig(S, name).result {
            let _ = self.log.print("-> {}\n", name)
            @call(self.server, name, args)
        }
    }
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    var server = Server { calls: 0 }
    var client = Client(Greeter) { server: &mut server, log: dyn io.Writer(&mut out) }
    let a = client.hello("world")  // typed: `hello` takes a `[]u8`
    let b = client.hello("bob")
    let n = client.count()
    out.print("{}; {}; {} calls\n", a, b, n)?
}
```

```console
$ charmi run 55-method-families.charmi
-> hello
-> hello
-> count
hello, world; hello, stranger; 2 calls
```

- `fn [name in S]` declares, for each field `f` of the struct type `S`, a method `f`.  `client.hello("world")` is
  checked as the family's body with the comptime string `name = "hello"` and `args = ("world",)`.
- `args: ..P` collects the call's arguments into a tuple of type `P`; `P` usually depends on `name` (here the
  field's `fn` type's `params`), so each argument is checked as in a hand-written call: `client.hello(3)` is
  `T0001` at the `3`, `client.hello()` is `T0101` at `hello` ("`hello` takes 1 argument but 0 were given").
- `@call(x, name, args)` calls `x`'s method `name` with the tuple's elements: forwarding needs no per-method code.
- A name that is no field of `S` is `N0004`, and its "did you mean" knows the family's names.
- The type's own methods win over the family's; a type has at most one family.
- `S` is evaluated where the type is made, so a generic type's comptime parameters (`Client(Greeter)`) work.
  The editor completes and hovers the family's methods when `S` is a named struct.

Like Ruby's `method_missing`, but checked: every method exists at compile time, with its own signature.  Rust
needs a macro (or a build script) for this and Swift a `@dynamicMemberLookup` that loses the argument types.

Previous: [Select](54-select.md) | [Index](README.md) | Next: [Valgrind client requests](56-valgrind.md)
