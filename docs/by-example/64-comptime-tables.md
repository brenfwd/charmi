# 64. Comptime tables

`std.table` builds data tables while the compiler checks the program, so they are read-only data (`.rodata`) with
nothing to run at start-up. `table.columns(Row, rows)` turns a list of rows into a struct of arrays: `t.id()` is
the `[]u16` of every row's `id`, one method per field. `table.index(K, V, keys, vals)` sorts the keys at compile
time and finds a key with a binary search (`get(k)` is a `?V`, and an ordinary function, so it also runs at
compile time). `table.ranges(K, keys)` groups equal neighbouring keys into `key, start, end` runs.

```charmi
import std.io
import std.table

/// One row of the data: a game block.
const Block = struct { pub id: u16, pub name: []u8, pub hardness: u8, pub owner: u8 }

const ROWS: []Block = &[
    Block { id: 20, name: "stone", hardness: 3, owner: 1 },
    Block { id: 7, name: "dirt", hardness: 1, owner: 1 },
    Block { id: 44, name: "glass", hardness: 2, owner: 2 },
    Block { id: 3, name: "sand", hardness: 1, owner: 2 },
    Block { id: 31, name: "obsidian", hardness: 50, owner: 2 },
]

// Computed while the compiler checks these constants: the arrays are read-only data, nothing runs at start-up.
const blocks = table.columns(Block, ROWS)
const by_id = table.index(u16, usize, blocks.id(), &[0, 1, 2, 3, 4])
const by_owner = table.ranges(u8, blocks.owner())

pub fn main(env: &Env) !void {
    var out = env.stdout()
    io.println(&mut out, "{} rows", blocks.len())?
    // `get` is an ordinary function: a binary search over the sorted ids.
    let slot = by_id.get(44) ?? 0
    let names = blocks.name()
    io.println(&mut out, "id 44 is {}", if slot < names.len { names[slot] } else { "?" })?
    io.println(&mut out, "id 99 is {}", if by_id.get(99) is Some(_) { "known" } else { "unknown" })?
    for r in by_owner {
        io.println(&mut out, "owner {}: rows {}..{}", r.key, r.start, r.end)?
    }
}
```

```console
$ charmi run 64-comptime-tables.charmi
5 rows
id 44 is glass
id 99 is unknown
owner 1: rows 0..2
owner 2: rows 2..5
```

- The rows can come from code instead of a literal: a `comptime` block that pushes onto a `std.meta.list.List(Row)`
  (parsed JSON, a CSV, `@embed_file` data). A table of 27,000 rows checks in about two minutes and 1.5 GB today
  (the sort of an `Index` dominates); the arrays are the same read-only data either way.
- `charmi build --emit-llvm=out.ll` shows each array as a `private constant`, and there is no `llvm.global_ctors`.
- A column is a method (`blocks.name()`), because a type with one field per column needs `std.meta.Struct`, which
  is planned. A duplicate key in `index` is a compile error; an `Index` takes integer, `bool` and `[]u8` keys.
- Raising the comptime quota for a big table is done for you (`@set_eval_quota`, spec 6.1).

Previous: [The prelude](63-the-prelude.md) | [Index](README.md) | Next: [Multi-instance services](65-multi-instance.md)
