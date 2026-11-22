# 16. Generics and comptime

Generics are functions with `comptime` parameters. A type is a value at compile time, so a generic type is a
function that returns a `struct`. Ordinary functions can run at compile time too.

```charmi
import std.io

fn max(comptime T: type, a: T, b: T) T {  // a type is an ordinary comptime parameter
    comptime if not T.kind_of.is_numeric() { @compile_error("max needs a number") }
    if a > b { a } else { b }
}

fn kind_name(comptime T: type) []u8 {  // pick by type: only the matching arm is checked
    comptime match T {
        f32 | f64 => "float",
        bool => "flag",
        _ => "integer",
    }
}

fn largest(xs: []u32) u32 {
    var m: u32 = 0
    for x in xs { m = max(m, x) }  // `T` is inferred from `x: u32`
    m
}

fn Stack(comptime T: type, comptime N: usize) type {  // a generic type is a function returning a type
    struct {
        items: [N]T,
        len: Range(usize, 0, N + 1),
        pub fn init(zero: T) Self { Self { items: [zero] ** N, len: 0 } }
        pub fn push(self: &mut Self, x: T) bool {
            if self.len == N { return false }
            self.items[self.len] = x
            self.len = self.len + 1
            true
        }
        pub fn pop(self: &mut Self) ?T {
            if self.len == 0 { return None }
            self.len = self.len - 1
            Some(self.items[self.len])
        }
    }
}

fn fib(n: u64) u64 {  // an ordinary function ...
    var a: u64 = 0
    var b: u64 = 1
    for _ in 0..n {
        let next = a +% b
        a = b
        b = next
    }
    a
}
const FIB_30: u64 = fib(30)  // ... run by the compiler: a module `const` is computed at compile time

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    out.println("{} {} {}", max(u8, 3, 9), max(f64, 2.5, -1.0), largest(&[4u32, 11, 7]))?
    var s = Stack(u32, 2).init(0)
    let pushed = [s.push(1), s.push(2), s.push(3)]
    out.println("pushed {} {} {}, popped {}", pushed[0], pushed[1], pushed[2], s.pop() ?? 0)?
    out.println("fib(30) = {}", FIB_30)?
    out.println("{} {} {}", kind_name(f64), kind_name(bool), kind_name(u8))?
    out.println("{} is {} bytes", comptime { @type_of(s).name }, comptime { @type_of(s).size })?
    Ok()
}
```

```console
$ charmi run 16-generics-and-comptime.charmi
9 2.5 11
pushed true true false, popped 2
fib(30) = 832040
float flag integer
Stack(u32, 2) is 16 bytes
```

- `max(u8, 3, 9)` passes the type explicitly; `max(m, x)` infers it from a typed argument.  A leading `comptime T:
  type` is left out whenever a later argument of type `T`, `&T` or `[]T` has a type of its own: `mem.eql(a, b)` and
  `mem.index_of(xs, x)` need no `u8`; only literals (`max(3, 9)`) give no `T`, and the error says to pass it.
- `comptime if` checks only the branch taken; `@compile_error` reports misuse at the caller.
- `comptime match T { .. }` is the same choice written by type: arms name types (`f32 | f64`), `_` takes the rest.
- A generator that walks nested types keeps the types it has visited in a `std.meta.TypeSet`, a comptime parameter
  starting at `TypeSet.EMPTY`: `comptime if seen.has(T) { .. } else { walk(T.child, seen.with(T)) }` stops at a type
  that contains itself (spec 6.1).
- Each distinct argument list (`Stack(u32, 2)`) is one instance, compiled and checked separately.
- Comptime code may call a generic with a type it computes, `for f in T.fields { s = text.concat(s, shape(f.ty)) }`
  inside a `comptime { .. }` block: the instance is made when the call runs, as long as the callee's signature names
  none of its parameters (`fn shape(comptime T: type) []u8`; spec 6.1).
- A module-level `const` is computed by the compiler. `fib(30)` costs nothing at run time.
- The compiler cannot call C, so a function that wants a C routine in the program keeps a Charmi path for constants:
  `if @in_comptime() { loop_eq(a, b) } else { unsafe { memcmp(a.ptr, b.ptr, a.len) == 0 } }`.  Constants take the
  first branch (`const N = same("ab", "ab")` runs the loop); the program contains only the second, with no
  branch (spec 6.1).
- Types answer questions: `T.size`, `T.name`, `T.kind_of`, `T.MAX` (see
  [Reflection](23-reflection-and-annotations.md)).

Previous: [Distinct types and units](15-distinct-types-and-units.md) | [Index](README.md) | Next: [Closures](17-closures.md)
