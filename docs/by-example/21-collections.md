# 21. Collections

`std.collections` has `List`, `Map`, `Set`, `Deque`, `PriorityQueue`, `Slab` and `Arena`. Each is linear,
takes its allocator in `init`, and is freed with `deinit`.

```charmi
import std.collections.Deque
import std.collections.List
import std.collections.Map
import std.collections.Set
import std.collections.StaticMap
import std.collections.static_map
import std.io
import std.str.Str

// Built at compile time into static data: no allocator, no `deinit`.
const PORTS = StaticMap([]u8, u16).init(&[("http", 80), ("https", 443), ("ssh", 22)])
// `K` and `V` from the entries: a `StaticMap([]u8, []u8)`.
const MIME = static_map(&[("html", "text/html"), ("css", "text/css")])
// Once one entry names the enum, the others write `.Green`.
const Light = enum { Red, Amber, Green }
const Person = struct { pub name: []u8, pub age: u32 }
const WAIT_SECONDS = static_map(&[(Light.Red, 30), (.Amber, 3), (.Green, 0)])

// Takes any run of `u32`s: an array, a slice of one, or a `List(u32)`.
fn total(xs: []u32) u32 {
    var t: u32 = 0
    for x in xs { t +%= x }
    t
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let alloc = env.allocator()

    defer var xs = List(u32).init(alloc)  // every collection stores the allocator it was given
    xs.extend_from_slice(&[30u32, 10, 20])?
    xs.sort()?
    out.println(
        "list: {} items, first {}, has 20 at {}",
        xs.len(),
        *(xs.first() ?? &0),
        xs.position(fn (x: &u32) bool { *x == 20 }) ?? 99,
    )?
    let n = xs.pop() ?? 0
    out.println("popped {}, now {}", n, xs.len())?
    out.println("total {}", total(&xs))?  // `&xs` is the list's slice where a `[]u32` is expected

    defer var counts = Map(Str, u32).init(alloc)
    let text: Str = "a b a c b a"
    for w in text.split(' ') {
        let c = counts.entry(w, 0)?  // insert 0 if missing, then a `&mut` to the value
        *c +%= 1
    }
    let key: Str = "a"
    out.println("map: {} keys, a = {}", counts.len(), *(counts.get(&key) ?? &0))?
    _ = counts.remove(&key)
    out.println("after remove: has a = {}", counts.get(&key).is_some())?

    defer var seen = Set(u32).init(alloc)
    for x in [3u32, 1, 3, 2, 1] { _ = seen.insert(x)? }
    out.println("set: {} distinct, has 2 = {}", seen.len(), seen.contains(&2))?

    defer var q = Deque(u32).init(alloc)
    q.push_back(1)?
    q.push_front(0)?
    out.println("deque front {}", q.pop_front() ?? 99)?

    // A field name (`.age`) instead of a closure; a typo is an error at the `.age` token.
    defer var people = List(Person).init(alloc)
    people.push(Person { name: "bob", age: 30 })?
    people.push(Person { name: "amy", age: 25 })?
    people.sort_by(.age)?
    if people.max_by(.age) is Some(old) and people.first() is Some(young) {
        out.println("oldest {}, first {}", old.name, young.name)?
    }

    out.println(
        "static: https = {}, has ftp = {}, css is {}",
        PORTS.get("https") ?? 0,
        PORTS.contains("ftp"),
        MIME.get("css") ?? "?",
    )?
    out.println("wait at amber: {} s", WAIT_SECONDS.get(.Amber) ?? 0)?
    Ok()
}
```

```console
$ charmi run 21-collections.charmi
list: 3 items, first 10, has 20 at 1
popped 30, now 2
total 30
map: 3 keys, a = 3
after remove: has a = false
set: 3 distinct, has 2 = true
deque front 0
oldest bob, first amy
static: https = 443, has ftp = false, css is text/css
wait at amber: 3 s
```

- `push`, `insert` and `entry` can fail with `AllocError`, so they take `?`.
- Pass a list where a slice is expected with `&xs` (`&mut xs` for a `[]mut T`): it is `xs.as_slice()`, and the
  list stays borrowed while the slice is used.  A `String` passes as a `[]u8` the same way.
- `get` returns an option; `xs[i]` works on a `List` after a check like `i < xs.len()`.
- `entry(k, default)` returns a `&mut` to the value, inserting the default first when the key is missing.
- `Map` and `Set` keys can be integers, `[]u8`, `Str`, payload-free enums, tuples and structs of keys. Floats are
  not keys.
- Iterate with `for x in xs` (a `Map`, `Set` or `Deque` calls its `iter()` for you; `for x in &mut xs` calls
  `iter_mut()`), or call `xs.iter()`, `xs.iter_mut()` or `xs.as_slice()` yourself.
- A collection of non-disposable linear elements (`deinit()` is `C0005`) drains in one call with
  `xs.drain_into(fn (x) { ... })` (`m.drain_into(fn (k, v) { ... })` for `Map`), or with
  `for x in xs.drain() { ... } |> _.free_empty()`.
- `sort_by(.age)`, `min_by(.age)`, `max_by(.age)`, `index_by(.id)` and `group_by(.city)` take a field name where
  you would write a closure `fn (p) { p.age }`; the field must be `pub`, and an unknown or unorderable one is an
  error at the `.age` token.
- `StaticMap(K, V).init(&[..])` builds a read-only table at compile time; a key given twice is a compile error at
  the second entry.
  `static_map(&[..])` takes `K` and `V` from the entries: a string literal is `[]u8`, an integer literal `i32` unless
  suffixed (`80u16`); `static_map([]u8, u16, &[("http", 80)])` names them. Once one entry names an enum key
  (`Light.Red`), the others write `.Amber`.
  It takes keys by value (`PORTS.get("https")`), since its entries are static data.
- `Interner(T)` stores each distinct value once and returns a Copy, Send `Key`: `let k = names.intern(s)?`, then
  `names.get(k)`. A `Key` fits in a Copy struct or a scoped-thread capture; `retain(keep)` drops the values whose
  key `keep` rejects, and their keys go stale (`get` gives `None`). Interning a linear value that is already stored
  releases it with its `deinit()` (the Interner says so, `T` must be disposable); `intern_ref(&x)` borrows and
  copies only when new.

Previous: [Allocators, Box and Shared](20-allocators.md) | [Index](README.md) | Next: [Interfaces and dyn](22-interfaces-and-dyn.md)
