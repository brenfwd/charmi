# Packages, builds and fast programs

## Layout

A package is a directory with `charmi.toml`.  Every `.charmi` file under `src/` is a module named by its path
from `src/`: `src/report/table.charmi` is `import report.table`, used as `table.X`.  `src/main.charmi` is the
program; a library has no `main`.  `charmi test` runs the `test` and `fuzz` blocks of `src/` and `tests/`; put a module's unit tests beside its code, and tests that use several modules in `tests/NAME.charmi`.

A dependency's module `src/M.charmi` is `import DEP.M`, or `import DEP` when `M` is the dependency's own name.
Only `pub` items cross a module boundary; `pub(package)` stays inside the package.

## A library and a program that uses it

The library `geo`:

```toml file=geo/charmi.toml
[package]
name = "geo"
version = "0.1.0"
```

```charmi file=geo/src/geo.charmi
/// A point on the integer grid.
pub const Point = struct {
    pub x: i64,
    pub y: i64,

    /// The Manhattan distance to `other`.
    pub fn distance(self: &Self, other: &Point) i64 {
        gap(self.x, other.x) + gap(self.y, other.y)
    }
}

fn gap(a: i64, b: i64) i64 { if a > b { a - b } else { b - a } }

test "distance is symmetric" {
    let a = Point { x: 1, y: 2 }
    let b = Point { x: -3, y: 5 }
    expect a.distance(&b) == 7 and b.distance(&a) == 7
}
```

The program `route`, with three modules:

```toml file=route/charmi.toml
[package]
name = "route"
version = "0.1.0"
```

```charmi file=route/src/parse.charmi
import geo
import std.str.Str

pub const ParseError = enum {
    /// a line is not `X,Y`
    BadLine,
    @from(AllocError) OutOfMemory,
}

/// Reads one point per line, written `X,Y`.
pub fn points(alloc: Allocator, text: Str) ParseError!List(geo.Point) {
    var out = List(geo.Point).init(alloc)
    errdefer out.deinit()
    for line in text.lines() {
        let (x, y) = line.split_once(",") ?? return Err(.BadLine)
        let px = x.trim().parse_int(10) ?? return Err(.BadLine)
        let py = y.trim().parse_int(10) ?? return Err(.BadLine)
        out.push(geo.Point { x: px, y: py })?
    }
    Ok(out)
}

test "a bad line is an error" (alloc: Allocator) {
    match points(alloc, "1,2\nnope") {
        Ok(ps) => {
            ps.deinit()
            return Err(testing.fail("accepted a bad line"))
        },
        Err(e) => { expect e == ParseError.BadLine },
    }
}
```

```charmi file=route/src/report/table.charmi
import geo
import std.io

/// Prints each leg of the route and the total.
pub fn print_legs(out: &mut io.Stdout, points: []geo.Point) IoError!i64 {
    var total: i64 = 0
    for i in 1..points.len {
        let leg = points[i - 1].distance(&points[i])
        total += leg
        out.println("{:>3} -> {:>3}: {}", i - 1, i, leg)?
    }
    Ok(total)
}
```

```charmi file=route/src/main.charmi
import parse
import report.table

pub fn main(env: &Env) !void {
    let alloc = env.allocator()
    defer let route = parse.points(alloc, "0,0\n3,4\n-1,4")?
    var out = env.stdout()
    let total = table.print_legs(&mut out, route.as_slice())?
    out.println("total {}", total)?
}
```

```console cwd=route
$ charmi pkg add ../geo
wrote charmi.lock (1 packages)
$ charmi run
  0 ->   1: 7
  1 ->   2: 4
total 11
$ charmi test
test parse: "a bad line is an error" ... ok

test result: ok. 1 passed; 0 failed; 0 filtered out
$ charmi pkg tree
geo v0.1.0 (path ../geo)
$ charmi build --release && ls target/release
route
```

## Dependencies

| Need | Command |
|---|---|
| A local package | `charmi pkg add ../geo`: `geo = { path = "../geo" }` in `[dependencies]` |
| A git package at a tag | `charmi pkg add https://github.com/OWNER/REPO@v1.2.0`, or `REPO --tag T`, `--rev C`, `--branch B` |
| Lock and fetch | `charmi pkg fetch`: resolves every dependency to a commit and a hash in `charmi.lock`; commit both files |
| Move tags and branches | `charmi pkg update` |
| See, check, copy | `charmi pkg tree`, `charmi pkg verify` (offline, hashes every file), `charmi pkg vendor DIR` |
| Remove | `charmi pkg remove geo` |

There is no registry.  The dependency's name is the last part of its path or URL; that is the first part of its
imports.  `--locked` fails when `charmi.lock` would change, `--offline` uses only the package cache.

## Builds

| Want | Command | What it does |
|---|---|---|
| Fast edit loop | `charmi check` | Type, linear, borrow and proof checks; no code |
| Debug build | `charmi build` | Profile `dev`: `-O0` with the native back end (fast to compile), into `target/dev/NAME` |
| Release build | `charmi build --release` | Profile `release`: `-O2` through LLVM, into `target/release/NAME` |
| Smallest binary | `charmi build --profile small` | `-Os` through LLVM, into `target/small/NAME` |
| Debug information | `charmi build -g` | Line tables and functions, for a debugger |
| Leak report at exit | `charmi build --leak-check` | Reports memory the program did not free |
| The LLVM back end at `-O0` | `charmi build --backend llvm` | The native back end builds only at `-O0` |
| One file, a chosen name | `charmi build -o NAME FILE.charmi` | The same flags, no package |

Every binary is linked statically against LLVM's C library, with no shared libraries:

```console cwd=route
$ charmi build --profile small && ls target/small
route
$ charmi build --no-static
error[F0204]: `--no-static` asks for a dynamic Linux executable: Charmi links statically against LLVM-libc
 --> charmi.toml:1:1
  |
1 | [package]
  | ^
  = help: drop it: Linux builds are always static

error: aborting due to 1 previous error
[exit 1]
$ charmi build --backend native -O2
error: the native back end builds at -O0 only; use `--backend llvm` to optimize, or -O0
[exit 2]
```

A profile of your own goes in `charmi.toml`, and a command-line flag wins over it:

```toml
[profile.fast]
inherits = "release"
opt-level = 3
```

Cross targets are not available from this compiler's command line yet.

## Fast programs

- Time `--release` builds; the `dev` profile is unoptimized.
- Reserve when the size is known: `List(T).init_capacity(alloc, n)?`, or `xs.reserve(n)?` before a loop of pushes.
- Reuse scratch: one `List` or `String` made outside the loop, `clear()` per iteration, passed down as `&mut`.
- An arena (`heap.Arena`) for work whose allocations all die together; the process allocator for long runs that
  free as they go.
- Borrow records (`let p = xs.get(i) ?? ..`, an `&T`) instead of copying them out, while the collection is not
  changed.
- Prove an index once: loop `for i in 0..xs.len`, or test `i < xs.len` once and index freely after it; `xs.get(i)`
  tests on every call.
- Bound recursion by the data, or use a work list: a large `max_depth` makes a large stack.
- Threads for CPU work (`thread.scope`), fibers for many waiting connections.
- `--profile small` for size; `-g` and `--leak-check` make binaries larger.

```charmi
import std.str

/// Squares of 0..n, allocated once.
fn squares(alloc: Allocator, n: u32) AllocError!List(u64) {
    var out = List(u64).init_capacity(alloc, n as usize)?
    errdefer out.deinit()
    for i in 0..n { out.push(i as u64 * i as u64)? }
    Ok(out)
}

/// Counts the words of each line, reusing one scratch list.
fn longest_line(alloc: Allocator, lines: [][]u8) AllocError!usize {
    defer var words = List([]u8).init(alloc)
    var best: usize = 0
    for line in lines {
        words.clear()
        words.reserve(8)?
        for w in str.split(line, b' ') { words.push(w)? }
        best = best.max(words.len())
    }
    Ok(best)
}

test "squares" (alloc: Allocator) {
    defer let xs = squares(alloc, 4)?
    expect xs.len() == 4
    expect longest_line(alloc, &["a b", "c d e"])? == 3
}

```
