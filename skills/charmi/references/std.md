# The standard library by task

Std is imported by module (`import std.fs`, then `fs.X`) or by item (`import std.fs.File`).  Without an import you
have the prelude: `List`, `Map`, `Set`, `String`, `Str`, `fmt`, `Allocator`, `AllocError`, `IoError`, `Env`, and in a
file with `test` blocks the name `testing`.  Every I/O capability comes from the `env: &Env` that `main` receives;
keep `env` in `main` and pass the pieces down (an `Allocator`, `&mut out`, `env.fs()`).

| Task | Import | One call |
|---|---|---|
| Print | prelude | `var out = env.stdout()`, `out.println("{} {:?}", a, b)?`; `env.eprintln(..)` (best effort, no `?`) |
| Format to a string | prelude | `fmt("{}-{:>5}", a, b).to_string(alloc)?`; specs `{}` `{:?}` `{:x}` `{:>6}` `{:<6}` `{:08.3}` |
| Print your type with `{}` | `import std.io` | `pub fn format(self: &Self, w: dyn io.Writer) io.IoError!void { w.print(..) }` |
| Read standard input by line | prelude | `var input = env.stdin()`, `while input.read_line(&mut line)? { .. line.clear() }` |
| Arguments by hand | prelude | `env.args().len()`, `env.args().get(1)` (a `?[]u8`) |
| Command-line flags | `import std.cli` | `let cfg = cli.parse(Config, env).into_plain()` over a struct with `@cli.arg(..)` fields |
| Growable array | prelude | `List(u32).init(alloc)`, `push(x)?`, `extend_from_slice(s)?`, `sort()?`, `get(i)`, `as_slice()` |
| Hash map, set | prelude | `Map(K, V).init(alloc)`, `insert(k, v)?`, `get(&k)`, `entry(k, 0)?`; `Set(T)`, `contains(&x)` |
| Many allocations, one release | `import std.heap` | `heap.Arena.init(heap.page())?`, `arena.allocator()`, `arena.deinit()` |
| Text views | `import std.str.Str` | `s.trim()`, `split(',')`, `split_once("=")`, `lines()`, `starts_with(..)`, `contains(..)`, `parse_int(10)` |
| Owned text | prelude | `String.init(alloc)`, `String.from(alloc, "..")?`, `push_str(..)?`, `push_char(' ')?`, `as_bytes()` |
| Bytes | `import std.str` | `str.split(bytes, b';')`, `str.trim(bytes)` |
| Whole files | prelude (`env.fs()`) | `fs.write_file(path, bytes)?`, `fs.read_to_string(path, &mut s)?`, `fs.remove_file(path)?` |
| A file handle | `import std.fs.File` | `File.open(fs, path)?`, `f.read(&mut buf)?`, `f.close()?`; errors test `e.is(.NotFound)` |
| Durations, clocks | `import std.time.Duration` | `Duration.from_millis(1500)`, `env.clock().now()`, `later.since(start)` (a `?Duration`) |
| A clock for tests | `import std.time` | `time.manual_clock()`, `clock.advance(d)`, `time.retire_manual_clock(clock)` |
| JSON to a struct | `import std.json` | `json.decode_text(T, alloc, text)?`; `@json.field("name")` renames a field |
| JSON document | `import std.json` | `json.parse(alloc, bytes)?`, `doc.root().path("a.b[1]")`, `.as_u64()` |
| JSON out | `import std.json.write.ListWriter` | `var w = json.Writer.init(&mut buf, json.Pretty.compact())`, `json.encode(&value, &mut w)?`, `w.finish()?` |
| HTTP server | `import std.http` | `http.serve(env, "127.0.0.1:8080", (http.get("/", handler),))` |
| Threads | `import std.thread` | `thread.scope(alloc, fn \|&data\| (g) { g.spawn(fn () { .. }) })` |
| Atomics, locks | `import std.sync.Atomic`, `std.sync.Mutex` | `Atomic(u64).init(0)`, `fetch_add(n, .Relaxed)`; `Mutex(T).init(v)`, `m.with(fn (v) { .. })` |
| Channels | `import std.sync` | `let (tx, var rx) = sync.channel(u32, alloc, 4)?`, `tx.send(v)`, `for v in &mut rx` |
| Fibers | `import std.fiber.Scheduler` | `Scheduler.init(alloc, env.clock())?`, `sched.spawn(64 * 1024, fn () { .. })`, `h.join()` |
| Exit with a status | `import std.process` | `process.exit(2)` (returns `never`) |
| Tests, fuzzing | `import std.testing` | `testing.expect_eq(want, got)?`, `fuzz "name" (x: u8) { .. }`; no benchmark runner yet |

Threads, channels and fibers are in [language.md](language.md); tests in its last section.

## Text, formatting and collections

```charmi
import std.heap
import std.str
import std.str.Str

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let alloc = env.allocator()

    // Str: a UTF-8 view; literals convert to it. Scanning returns views, no allocation.
    let line: Str = "  name = Ada Lovelace  "
    if line.trim().split_once("=") is Some((key, value)) {
        out.println("[{}] [{}]", key.trim(), value.trim())?
    }
    let row: Str = "a,b,,c"
    for word in row.split(',') { out.print("<{}>", word)? }
    out.println("")?
    let digits: Str = "42"
    let n = digits.parse_int(10) ?? 0
    out.println("{} {} {}", n + 1, line.contains("Ada"), line.trim().starts_with("name"))?

    // Raw bytes: std.str's functions over []u8.
    let csv: []u8 = "x;y;z"
    var fields: u32 = 0
    for _ in str.split(csv, b';') { fields += 1 }
    out.println("{} fields, [{}]", fields, str.trim("  padded "))?

    // String: owned, growable, linear. fmt(..).to_string builds one.
    defer var s = String.init(alloc)
    s.push_str("hello")?
    s.push_char(' ')?
    s.push_str("world")?
    defer let msg = fmt("{}! {:>5}|{:<4}|{:08.3}|{:x}", &s, 42, "ab", 3.14159, 255).to_string(alloc)?
    out.println("{}", &msg)?

    // Collections take an allocator and are linear.
    defer var xs = List(u32).init(alloc)
    xs.extend_from_slice(&[5, 3, 9, 1])?
    xs.sort()?
    out.println("{:?} len {} has 9: {}", xs.as_slice(), xs.len(), xs.contains(&9))?

    defer var ages = Map(Str, u32).init(alloc)
    _ = ages.insert("ada", 36)?
    let hits = ages.entry("bob", 0)?  // a `&mut V`, inserted when missing
    *hits += 1
    out.println("{:?} {:?} {}", ages.get(&"ada"), ages.get(&"eve"), ages.len())?

    defer var seen = Set(u32).init(alloc)
    _ = seen.insert(7)?
    out.println("{}", seen.contains(&7))?

    // An arena: many allocations, one release.
    var arena = heap.Arena.init(heap.page())?
    defer arena.deinit()
    defer var tmp = List(u64).init(arena.allocator())
    tmp.push(1)?
    out.println("{}", tmp.len())?
}
```

```console
$ charmi run
[name] [Ada Lovelace]
<a><b><><c>
43 true true
3 fields, [padded]
hello world!    42|ab  |0003.142|ff
[1, 3, 5, 9] len 4 has 9: true
Some(36) None 2
true
1
```

## Files, errors and time

```charmi
import std.fs.File
import std.time
import std.time.Duration

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let fs = env.fs()

    fs.write_file("notes.txt", "alpha\nbeta\n")?  // whole-file helpers
    defer var text = String.init(env.allocator())
    let size = fs.read_to_string("notes.txt", &mut text)?
    for line in text.lines() { out.println("> {}", line)? }

    var f = File.open(fs, "notes.txt")?  // a `File` is linear
    errdefer f.close()  // covers the `?` below; `defer f.close()` would drop close's error (L0206)
    var buf = [0u8] ** 5
    let got = f.read(&mut buf)?
    f.close()?  // the success path closes it and sees the error

    match File.open(fs, "missing.txt") {
        Ok(g) => g.close()?,
        Err(e) => out.println("{}; not found: {}", e, e.is(.NotFound))?,
    }
    fs.remove_file("notes.txt")?
    out.println("{} bytes, read {}", size, got)?

    // Time: `Duration` values; the clock is a capability from `env`.
    let d = Duration.from_millis(1500)
    out.println("{} s {} ms", d.as_secs(), d.as_millis())?
    let clock = env.clock()
    let start = clock.now()
    let took = clock.now().since(start) ?? Duration.ZERO  // `None` if time ran backwards
    out.println("elapsed < 1 min: {}", took.as_secs() < 60)?

    // In tests, a manual clock advances only when told to.
    let fake = time.manual_clock()
    defer time.retire_manual_clock(fake)
    let t0 = fake.now()
    fake.advance(Duration.from_secs(2))
    out.println("manual: {} ms", (fake.now().since(t0) ?? Duration.ZERO).as_millis())?
    out.println("{} argument(s), first: {:?}", env.args().len(), env.args().get(1))?
    env.eprintln("stderr, best effort: returns void, no `?`")
}
```

```console
$ charmi run
> alpha
> beta
open "missing.txt": no such file or directory (ENOENT); not found: true
11 bytes, read 5
1 s 1500 ms
elapsed < 1 min: true
manual: 2000 ms
1 argument(s), first: None
stderr, best effort: returns void, no `?`
```

## Command line and JSON

```charmi
import std.cli
import std.json
import std.json.write.ListWriter
import std.process

/// Options: each `pub` field is a flag; `--help` is generated.
const Config = struct {
    @cli.arg("Port to listen on", short = 'p', default = "8080") pub port: u16,
    @cli.arg("Input file", positional) pub input: []u8,
    pub verbose: bool,
}

const Point = struct {
    pub x: i32,
    pub y: i32,
    @json.field("label") pub name: ?u32,
}

pub fn main(env: &Env) !void {
    var out = env.stdout()
    let alloc = env.allocator()
    let cfg = cli.parse(Config, env).into_plain()  // `--help` exits 0, a bad flag exits 2
    if cfg.port == 0 {
        env.eprintln("the port must not be 0")
        process.exit(2)  // returns `never`
    }
    out.println("{} {} {}", cfg.input, cfg.port, cfg.verbose)?

    let p = json.decode_text(Point, alloc, "{\"x\": 1, \"y\": -2, \"label\": 7}")?
    out.println("{} {} {:?}", p.x, p.y, p.name)?

    defer let doc = json.parse(alloc, "{\"a\": {\"b\": [10, 20]}}")?
    let b1 = doc.root().path("a.b[1]") ?? return Err(error.Missing)
    out.println("{}", b1.as_u64() ?? 0)?

    var buf = ListWriter.init(alloc)
    defer buf.into_list().deinit()
    var w = json.Writer.init(&mut buf, json.Pretty.compact())
    json.encode(&p, &mut w)?
    w.finish()?
    out.println("{}", buf.bytes())?
}
```

```console
$ charmi run -- in.txt -p 9 --verbose
in.txt 9 true
1 -2 Some(7)
20
{"x":1,"y":-2,"label":7}
$ charmi run -- --help
usage: demo [OPTIONS] <input>

Arguments:
  <input>                     Input file

Options:
  -p, --port <N>              Port to listen on [default: 8080]
      --verbose
  -h, --help                  Print help
```

## HTTP

A server runs until it is stopped, so this one is only checked.

```charmi check
import std.http

fn hello(req: &http.Request, res: &mut http.Response) !void {
    res.text("hello\n")
}

pub fn main(env: &Env) !void {
    http.serve(env, "127.0.0.1:8080", (http.get("/", hello),))
}
```

## Finding more

- `charmi doc . --text` in a package prints every public item of it with its doc; `--private` adds the rest.
- `charmi doc std --text` prints std module by module: what each holds, with signatures and docs.  It reads std
  from `CHARMI_STDLIB` or `--stdlib DIR` (the `std/` directory of Charmi's source tree).  Methods of a generic
  type (`List(T).push`) are in its source: `std/collections.charmi`.
- `charmi code outline FILE` lists the declarations of a file with their line ranges; `charmi code symbols NAME
  PATH` finds declarations by name in the text.  The other `charmi code` verbs (`find`, `hover`, `members`, `fix`,
  `rename`) are not available yet in this compiler.

```console cwd=wc
$ charmi doc . --text | head -4
module wc.counts
pub const Counts = struct
  Line, word and byte counts of a text.
  pub lines: u64
$ charmi doc std --text | grep -A1 '^module std.time$'
module std.time
  std.time: durations, instants and the wall clock (spec 7.3, 7.5)
$ charmi code outline src/counts.charmi
src/counts.charmi
  4-25 struct Counts
  10-19 fn Counts.add_line
  22-24 fn Counts.format
  27-32 test words are runs of non-blank bytes
```
