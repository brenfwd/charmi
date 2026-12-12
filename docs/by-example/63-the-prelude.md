# 63. The prelude

Eleven names need no `import` in any file: `List`, `Map` and `Set`, `String`, `Str` and `fmt`, `Allocator` and
`AllocError`, `IoError`, `Env`, and, in a file with a `test` block, `testing`. Each is imported by hundreds of files;
the prelude is the few lines every file would otherwise open with. Everything else in std is imported as usual.

```charmi
import std.str.fmt

// A file's own `Config` would shadow a prelude name the same way.
const Config = struct { pub name: []u8 }

fn names(alloc: Allocator, all: [][]u8) !List(String) {
    var out = List(String).init(alloc)
    errdefer out.deinit()
    for t in all { out.push(String.from(alloc, Str.from_utf8(t)?)?)? }
    Ok(out)
}

pub fn main(env: &Env) !void {
    let alloc = env.allocator()
    defer var ns = names(alloc, &["ada", "grace", "ada"])?
    defer var seen = Set([]u8).init(alloc)
    for n in ns.iter() { seen.insert(n.as_bytes())? }
    var out = env.stdout()
    fmt("{} names, {} distinct\n", ns.len(), seen.len()).write_to(&mut out)?
    let c = Config { name: "demo" }
    fmt("{}\n", c.name).write_to(&mut out)?
}

test "testing needs no import in a file with tests" (alloc: Allocator) {
    var xs = List(u32).init(alloc)
    defer xs.deinit()
    xs.push(1)?
    testing.expect_eq(1, xs.len())?
}
```

```console
$ charmi run 63-the-prelude.charmi
3 names, 2 distinct
demo
```

- The prelude comes last: a declaration of the file (`const List = ...`), an `import` or an `import a.b.*` of the
  same name shadows it, with no warning, so existing code keeps its meaning.
- A file that never spells a prelude name loads nothing for it, and the program pays nothing for one it names.
- Any other std name still needs its import; the error says which, and `charmi code fix --imports` adds every import
  that has one answer:

```text
error[N0001]: cannot find value `io` in this scope
  = help: `io` is a standard-library module: add `import std.io` (spec 7.6)
```

- std's own modules have no prelude: they import what they use.

Previous: [Following a source with a live channel](62-live-follow.md) | [Index](README.md) | Next: [Comptime tables](64-comptime-tables.md)
