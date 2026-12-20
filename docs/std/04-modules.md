## Modules

Every module of `std/`.  A name is imported as `import std.NAME` (`import std.fs.path`); the prelude (`List`, `Map`,
`Set`, `String`, `Str`, `Allocator`, `AllocError`, `IoError`) and `Env` need no import.

**Core**

| Module | What it is |
| --- | --- |
| `std.mem` | memory helpers, the `Allocator` interfaces, the owning pointer `Box(T)`, slice helpers |
| `std.heap` | the allocators: `Gpa` (correctness allocator), `Arena`, `FixedBuffer`, `page()` (`std.heap.gpa`, `std.heap.cmalloc`, `std.heap.cexport`: the C `malloc` family served by Charmi's allocator) |
| `std.collections` | `List`, `Deque`, `Slab`, `PriorityQueue`, `Map`, `Set`, `Interner`, `SmallList`, `TypedArena`, `StaticMap`; sub-modules `arena`, `base`, `interner`, `map`, `seq`, `small`, `sort` |
| `std.str` | UTF-8 text: `Str`, `String`, `StrBuf`, `fmt`; sub-modules `format`, `num` (numbers to text), `parse` (text to numbers), `utf8` |
| `std.ascii` | ASCII classification and case mapping on bytes |
| `std.bytes` | a cursor over a byte slice and a growing buffer, for hand-framed formats |
| `std.math` | integer helpers, bit operations, byte order; `std.math.float` (floating point), `std.math.libm` (the C math functions behind it) |
| `std.hash` | non-cryptographic hashes: `crc32`, `fxhash`, `siphash`, and the `Hasher` interface (`std.hash.hasher`) |
| `std.rand` | seeded pseudo-random numbers (`Rng`), reproducible on every target |
| `std.simd` | slice loops written with `Vector(N, T)` |
| `std.arch` | run-time CPU feature detection; `std.arch.x86`, `std.arch.aarch64`: intrinsics |
| `std.hint` | optimizer hints: `likely`, `prefetch`, `assume` |
| `std.target` | the build target (`arch`, `os`, `cpu`, `has_feature`), known at compile time |
| `std.build` | what this build of the package is (`feature`, `option`, `profile`, `package_version`), known at compile time; `std.build.gen`: what a build-time generator is written against |
| `std.table` | comptime data tables that live in `.rodata` |
| `std.units` | SI units of measure (`Meters`, `Seconds`, ...) as distinct `f64` types |
| `std.uuid` | RFC 9562 UUIDs |
| `std.base64` | RFC 4648 base64 |
| `std.diff` | line differences between two texts, written as a unified diff |
| `std.toml` | TOML text: `toml.get` on a flat config, and a parser |
| `std.ct` | constant-time helpers for `distinct(.secret)` types |
| `std.meta` | code values and reflection helpers for macros; `ast`, `text`, `annotation`, `build`, `keypath`, `list` |
| `std.syntax` | the rules of `charmi fmt` plugins; `std.syntax.language`: the API of a DSL's editor support |
| `std.testing`, `std.bench`, `std.sim` | `test` expectations and fixtures (`fixtures`, `snapshot`, `service`, `fuzz_gen`, `fuzz_runner`, `self_tests`: its own tests), `bench` blocks, deterministic simulation (`charmi test --sim`) |
| `std.valgrind` | Valgrind client requests |

**I/O, processes, time**

| Module | What it is |
| --- | --- |
| `std.env` | the `Env` capability bundle |
| `std.io` | `Reader`, `Writer`, `Stream`, `Closer`, `BufReader`, `BufWriter`, `IoError` |
| `std.fs` | files and directories; `std.fs.path` (path helpers), `std.fs.watch` (file watching) |
| `std.process` | the process, its arguments, environment and child processes; `std.process.pump` reads both pipes of a child with a time limit and an output cap |
| `std.os` | the `IoError`-reporting layer over `std.sys` (package-private); `std.os.signal`, `std.os.sigcap` (the `Signals` capability) |
| `std.sys` | the operating-system interface (package-private): `linux`, `macos`, `wasi`, `seccomp` (`env.seal()`), `errno_slot` |
| `std.time` | durations, instants, the wall clock; `core`, `civil`, `error`, `tz` (IANA time zones), `tzif`, `tzdata` (the embedded database) |
| `std.event` | a readiness-based event loop: `Poller`, `Source`, `Waker` |
| `std.thread` | OS threads, scopes and `Pool`; `std.thread.parked` (the pool's parked workers) |
| `std.sync` | `Atomic`, `Mutex`, `RwLock`, `Channel`, `Shared`, `Watch`, `Cancel`, `Actor`; `actor`, `cancel`, `channels`, `fallible`, `owned`, `wait`, `watch` |
| `std.fiber` | stackful fibers and their scheduler; `group`, `queues`, `stacks`, `waits`, `wake` |
| `std.embed` | the value of `@embed_dir("path")`, a read-only file tree compiled into the program |
| `std.log` | structured key/value logging where secrets cannot leak |
| `std.metrics` | counters, gauges, histograms, Prometheus text |
| `std.service` | a program as a service: `sd_notify`, watchdog, `NAME service install` (`lifecycle`, `manage`, `plan`) |
| `std.cli` | command lines derived from a struct (`app`, `completions`, `defaults`, `help`, `man`, `parse`, `watch`) |

**Network, data formats, protocols**

| Module | What it is |
| --- | --- |
| `std.net` | TCP, UDP, DNS; `std.net.policy` (which addresses a connection may reach), `std.net.rfcomm` (Bluetooth serial); `std.netcap` (the `Net` capability) |
| `std.http` | HTTP/1.1 servers and clients; `client`, `server`, `cookie`, `guard`, `options`, `param`, `parse`, `path_check`, `route_match`, `status`, `task`, `websocket`, `wire` |
| `std.url` | WHATWG URLs; `host`, `parser` |
| `std.json` | RFC 8259 JSON; `ct` (at compile time), `derive`, `write` |
| `std.wire` | declarative binary protocols; `derive`, `linked`, `read`, `schema`, `write`, `typescript`, `ts_runtime` |
| `std.compat` | compatibility locks for `std.wire` messages |
| `std.rpc` | typed services over `std.wire`; `client`, `server`, `transport`, `scope`, `observe`, `dev_ca` |
| `std.pipe` | typed stream pipelines; `auth`, `checks`, `cipher`, `framers`, `layers`, `tls` |
| `std.web` | the protocol layer of the web: `std.web.push` (Web Push: RFC 8030, 8291, 8292), `push_reason`, `std.web.ts` (TypeScript declarations) |
| `std.compress` | DEFLATE with zlib and gzip containers, LZ4, zip; `adler32`, `deflate`, `gzip`, `inflate`, `lz4`, `zlib`, `zip` (`std.compress.zip.write`) |

**Cryptography and databases**

| Module | What it is |
| --- | --- |
| `std.crypto` | the safe API over aws-lc: `aead`, `algo`, `box`, `ct`, `error`, `fips`, `hash`, `kdf`, `keys`, `legacy`, `mac`, `password`, `pem`, `pke`, `random`, `secret`, `unauthenticated`, `x509`; `kx` (`kx.x25519`, `kx.ecdh`); `sign` (`sign.ed25519`, `sign.ecdsa`, `sign.rsa`); `tls` (`tls.config`, `tls.session`, `tls.stream`, `tls.conn`, `tls.cache`, `tls.pin`, `tls.types`, `tls.error`); `ec_core` and `testdata` are internal |
| `std.db` | the generic database interface; `std.db.sqlite` (the SQLite driver: `handles`, `row`, `udf`), `std.db.migrate` (migrations: `backup`, `fingerprint`, `sql_text`) |
| `std.db.orm` | typed SQL checked at compile time; `core`, `args`, `ddl`, `fields`, `json_check`, `json_param`, `list`, `parse`, `rows`, `run_call` |
| `std.db.sql` | SQL as a compiled language: `ast`, `dialect`, `grammar`, `lex`, `pragmas`, `render`, `resolve`, `scope`, `signature`; `parse` (`dml`, `expr`, `from`, `primary`, `select`, `window`, `with`); `typing` (`call`, `expr`, `narrow`, `rules`, `select`, `window`, `write`); `sqlite`, the SQLite dialect (`grammar`, `operators`, `functions` with `fts5`, `json`, `math`) |
| `std.llvm` | the LLVM-C API for the self-hosted compiler: `ir`, `passes`, `target`, `heavy`, `c` |

**Raw bindings** (generated or hand-declared `unsafe` declarations of a vendored C library, used by the safe modules
above; import one only to write a binding of your own): `std.awslc` and `std.awslc.ssl` (aws-lc, behind `std.crypto`),
`std.sqlite3` (SQLite, behind `std.db.sqlite`), `std.blake2_raw` (BLAKE2, behind `std.crypto.hash`), `std.lz4_raw`
(LZ4, behind `std.compress.lz4`), `std.turbojpeg_raw` (libjpeg-turbo), `std.wamr_raw` (WebAssembly Micro Runtime).

### Selected modules in detail

* `std.io`: `Reader`, `Writer`, `Stream`, `Closer`, `ReadCloser`,
  `WriteCloser`; `IoError` and `ErrorKind` (`e.is(.NotFound)` works on every
  OS); an error from `std.fs`, `std.net` or `std.process` on a named path, address or program is
  `IoError.Op(OpError)` and `{}` prints `open "config.toml": no such file or directory (ENOENT)` (`e.target()`,
  `e.errno()`; `e.at(op, path)` attaches the same context in a library of your own); `Short` is a broken
  `read`/`write` count, `WriteZero` a writer that took nothing, `InvalidData` bytes that are not UTF-8 written to a
  text sink and `OutOfMemory` an in-memory sink that could not grow; `BufWriter(W, N)` (linear: `close` flushes),
  `BufReader(R, N)` with `read_until` and `read_line` (blocking, so it
also reads a pipe or file stdin that epoll rejects; `\n` / `\r\n` dropped;
false at the end with nothing appended: one `var line` before the loop,
`line.clear()` in it, `if not r.read_line(&mut line)? { break }`), and `read_line_string(&mut s)` into a
`String` (a line that is not UTF-8 is read past and is `Err(.InvalidUtf8)`, `s` unchanged); `io.copy`, `io.read_to_end`.
* `std.fs`: `File` (linear; `close(self) IoError!void`; advisory whole-file
  locks `lock`, `lock_shared`, `try_lock`, `try_lock_shared`, `unlock`, which
  `close` also releases), `OpenOptions` (`nonblocking`: a read with nothing to
  read yet is `IoError.WouldBlock`),
  `SeekFrom`, `Dir` / `DirEntry`, `Metadata`, `FileKind`; `Fs` methods
  `stat`, `create_dir`, `make_fifo(path, mode)` (a named pipe; `Unsupported` on WASI), `remove_dir`, `remove_file`, `remove_all(alloc, path)` (`rm -rf`: never follows a symbolic link, a missing path is no error), `rename`, `read_file`,
  `read_into`, `read_to_string` (these three return an inferred `!T`: `IoError` plus `AllocError`, and
  `Utf8Error` for `read_to_string`; call them from a `!T` function: an inferred set is not an `@from` source; in a named
  error enum use `File.open`
  and `File.read_to_end`),
  `write_file`.  `std.fs.path`: `basename`,
  `dirname`, `extension`, `join`.
* `std.process`: `exit`, `abort` (unsafe), `id`, `Args`, `Vars`, `Command`
  (`argv`, `env`, `cwd`, `Stdio` per stream), `Child` (linear: `wait`,
  `try_wait`, `kill`, piped ends `take_stdin` / `take_stdout` /
  `take_stderr`), `ExitStatus`.
* `std.os.signal`: `Signal` (`Interrupt`, `Terminate`, `Hangup`; `number`,
  `exit_code`, `name`), `listen(env.signals(), ...)`, `Listener`
  (linear: `stop`), `ListenError` ([Signals](12-signals.md)).
* `std.time`: `Duration` (checked or saturating arithmetic; `Duration.parse("1h30m")`, and `{}` writes
  `1h30m0s`, `1.5s`, `250ms`), `Instant`, `SystemTime`, `UNIX_EPOCH`, `Clock` (`now`, `wall`, `now_in(tz)`,
  `set_wall`); IANA time zones (`std.time.tz`): `TimeZone` (`UTC`, `load("America/Los_Angeles")`, `from_tzif`,
  `fixed`, `offset_at`, `at`, `resolve`, `resolve_ambiguous`, `parse_local`, `parse_rfc3339`), `ZonedDateTime`
  (RFC 9557 `{}` and `parse`, `rfc3339()`, `date()`, `in_zone`), `ZoneOffset`, `Date` (`parse`, `add_days`,
  `days_since`, `at`, `midnight`, `{}` as `YYYY-MM-DD`), `DateTime` (`date()`, `add_days`, `with_time`),
  `TimeOfDay` (`parse`, strict `parse_hm` for `"HH:MM"`, `hm()` adapter), `Weekday`, `Disambiguate`
  (`Compatible`, `Earlier`, `Later`, `Reject`), `Ambiguous` (`Unique`, `Fold`, `Gap`); `Backoff` (retry delays:
  exponential with full jitter, capped, `next()` None after the last attempt) and `TokenBucket` (a rate limit,
  `try_take(clock)`), both repeatable under `manual_clock()` / `manual_clock_at(wall)`.
* `std.meta`: `lit`, `ident`, `gensym` (code values for macros), `assert`;
  `std.meta.ast` builds `Ast(.Expr)` nodes.  A macro documents what it emits
  with the attribute `///` is sugar for: `let d = meta.lit(text)`, then
  `quote { @doc($d) pub const $n = .. }`; a field's doc reads back
  as `f.doc` on a `T.fields` row (in a `comptime for`).  `std.meta.text`: `concat(a, b)`, `fmt("{} at {}", (F, path))`
  and
  `name(T)` build `[]u8`s at compile time (no `@comptime_alloc`, no
  `unsafe`); a call runs at compile time wherever it is written.  `fmt`
  shows `[]u8`, integers, `bool` and types (by name), takes a tuple or one
  value, and `{{` / `}}` are braces; anything else is C0101 at the call.
  `name(T)` is `T.name` that a member of `T` named `name` cannot hide.
  `std.meta.annotation`: `of_type(T, A) ?A` and
  `of_field(T, "field", A) ?A` read the user annotations written on a
  struct, enum or union type and on struct fields (`@json(name = "x")`, a
  value of the library's struct type `json`), at compile time; on a
  `T.fields` row, `f.annotation(A)` is the same read.  `std.meta.build`
 : `build(P, fn (comptime f) { r.read(f.ty)? })` is the struct
  literal of `P` with the closure's body checked per field (C0102 when
  misused); generic decoders and defaults need no `quote` macro.
* `std.wire`: binary protocols derived
  from structs: `Protocol`, `VarKind`, the `@wire.field(..)` annotation,
  `decode` / `read` / `encode`, `In` / `Out`, `Error` with the field path;
  see [Binary protocols](18-binary-protocols.md).
* `std.compat`: `@compat.locked(@embed_file("compat.lock"))` keeps a std.wire message
  compatible with the shape its committed lock records; see [Compatibility locks](19-compatibility-locks.md).
* `std.pipe`: stream pipelines: a declared stack
  of byte layers, one framer and frame layers, read and written in both
  directions, with layers switched on mid-stream; see
  [Stream pipelines](21-stream-pipelines.md).
* `std.cli`: command-line options derived from an
  annotated struct (`@cli.arg(..)`), subcommands, library option groups, help
  and errors; see [Command lines](22-command-lines.md).
* `std.toml`: `toml.get(text, "table.key")`, the scalar values of a TOML text as views; used
  by `std.cli`'s config files.
* `std.collections`: `List`, `Deque`, `Slab`, `TypedArena`, `PriorityQueue`,
  `Map`, `Set` (each linear, holding the allocator it was made with).

### Collections: `Arena(T, Id)` for tables that only grow

An arena is a `List(T)` whose positions are typed ids.  Declare one id type
per arena, with a niche so that "no id" is `None` at no cost:

```charmi
import std.collections.TypedArena

const NodeId = distinct(.niche = u32.MAX) u32
const Node = struct { name: []u8, parent: ?NodeId }   // `?NodeId` is 4 bytes

const Tree = linear struct {
    nodes: TypedArena(Node, NodeId),

    fn deinit(self: Self) void {
        let Tree { nodes } = self   // move the arena out of the owner, then free it
        nodes.deinit()
    }

    fn add(self: &mut Self, name: []u8, parent: ?NodeId) AllocError!NodeId {
        self.nodes.push(Node { name: name, parent: parent })
    }

    fn parent_name(self: &Self, id: NodeId) ?[]u8 {
        let p = self.nodes.get(id)?.parent?
        Some(self.nodes.get(p)?.name)
    }
}
```

`push(x) AllocError!Id` returns the new value's id (`OutOfMemory` also when
`Id` has no values left: `next_id()` is `None`); `get(id) ?&T` and
`get_mut(id) ?&mut T` are `None` only for an id the arena never handed out;
`len`, `is_empty`, `as_slice`, `ids()` (every id in order), `iter()` (`(Id,
&T)` pairs), `init_capacity`, `deinit`.  An id of another arena is a type
error.  Nothing is removed: use `Slab(T)`, whose keys carry a generation,
when values come and go.

### Options and results

Besides `??`, `?`, `is` and `match`, `?T` has `map(f)`, `ok_or(e)`,
`ok_or_else(f)`, `as_ref()` and `as_mut()`, and `E!T` has `map(f)`, `map_err(f)`, `ok()` and `err()`:

```charmi
fn hp_of(ps: []Player, id: u32) LookupError!i32 {
    let p = find(ps, id).ok_or(.NotFound)?   // `.NotFound`: this function's error enum
    Ok(p.hp)
}
let digit = parse_digit(c).ok() ?? 0         // drops the error
let key = self.key.as_ref() ?? return        // ?&Key: borrows the field, works for a linear Key
```

`ok_or`'s error is evaluated first and must be free (T0001 for a linear one:
use `match`); `ok_or_else(fn () { .. })` builds it only for `None`; `ok()` /
`err()` drop the other side, which must be free (L0004).  The `.Name` / closure
hint comes from the enclosing function's declared `E!T`; in a `!T` function
(or a `let`) name the type: `ok_or(RegError.BadName)`,
`ok_or_else(fn () RegError { .BadName })`.

A `try_` method (`try_push`, `try_send`, `try_insert`) hands its argument back
with the error, as `(E, T)!R` (spec 4.7).  The plain form (`push`, `insert`,
`push_back`, `Map.entry`) takes the element on every path and disposes of it
when it cannot store it, so `xs.push(b)?` neither leaks nor needs a `defer`
for `b` (a `defer b.deinit()` before it never runs: `L0204`).  A plain form
over a linear `T` that is not disposable is a compile error naming the `try_`
form.  When the caller only wants the value
released, `or_dispose()` calls its `deinit()` and keeps the error
(`E!R`); `or_else_back(fn (back) { .. })` releases it any other way.  `consume(f)`
on a `?T` passes the payload to `f` by value:

```charmi
if net.try_send(ToNet.Kick(id, why)).or_dispose() is Err(SendError.Full) {
    let _ = retry.push(id)                    // the message was released
}
fresh.try_push(Fresh { slot: 0, data: pa }).or_dispose()?   // AllocError lifts as usual
let _ = keep.try_push(h).or_else_back(fn (back) { back.join() })
self.key.consume(fn (k) { k.deinit() })       // `fn (k)`: the type comes from `?Key`
```

`or_dispose` needs `deinit(self: Self) void` on a linear `T` (N0004 otherwise:
use `or_else_back`); a free `T` is dropped.  The closures of `consume` and
`or_else_back` return `void`, are called at most once (L0105 for a linear one)
and take the value by value, so their body consumes it (L0001 otherwise).

### Collections

`List(T)` adds `find(pred) ?&T` and `position(pred) ?usize`, whose predicate
may capture, and `push_n(n, v)` / `resize(n, v)` for copyable `T`:

```charmi
let id: u32 = 7                              // `|id|` captures this local
let p = players.find(fn |id| (p: &Player) bool { p.id == id }) ?? return Err(.NotFound)
buf.push_n(8192, 0u8)?                       // 8192 zero bytes
out.push_be(u32, payload.len.truncate(u32))? // 4 bytes, most significant first (List(u8))
let _ = math.store_be(u32, out.as_mut_slice(), at, n)  // store_be(T, b: []mut u8, at, x) bool: false if out of range
```

Byte order is one name family: `math.to_be_bytes` / `from_be_bytes`
for values, `math.load_be` / `store_be` (and `_le`) at an offset in a slice,
and `List(u8).push_be` / `push_le` to append.

Every container over an allocator is made with `X.init(alloc)`, `String`
too (`String.init(alloc)`).

### Conventions: collections and streams

* **An index out of range** is `None`, never a `bool`: `get`, `remove`, `swap_remove` answer `?T`; `swap` and
  `String.truncate` answer `?void`; `List.insert`, which can also run out of memory, answers
  `CollectionError!void` (`OutOfRange`).  An operation for which a large bound is no mistake clamps
  (`truncate(n)` with `n >= len` does nothing).
* **`deinit` frees memory** and cannot fail.  **`close` ends an OS resource or a flushing stream**: `IoError!void`
  where the OS can report something the caller may act on (`File`, `Dir`, `BufWriter`, child pipes), `void` where
  it cannot (`Receiver`, sockets, `Scheduler`).  So `Receiver.close` is `void` on purpose.
* **Disposing an optional linear handle:** a `?Poller` cannot be dropped outside std.event (its field is private), so
  `Poller.close_opt(p: ?Poller)` closes the `Some` and accepts `None`, on every target.
* **`write_all(&mut self, bytes)`** on every writer, as `write`; `io.Stdout` / `io.Stderr` take `&self` so that
  `let out = env.stdout()` works.
* **`Map.get(&k) ?&V` lends; `StaticMap.get(k) ?V` copies**: a `StaticMap` holds comptime data, nothing to borrow.
* **Verbs:** `push` adds at an end (`List`, `PriorityQueue`, `TypedArena`, `Deque.push_back`/`push_front`), `insert`
  places by index or key (`List.insert(i, x)`, `Map.insert(k, v)` returns the displaced value, `Slab.insert(x)` the
  new key).  The verbs follow what happens.
* **Sorted lists:** `dedup` (also `dedup_by`, `dedup_by_key`) drops each element equal to its predecessor, disposing
  it; `binary_search` (also `_by`, `_by_key`) answers `Found(i)` or `Insert(i)`, the index that keeps the list
  sorted, so a sorted insert is one `match`.  `collections.search_sorted(T, slice, &x)` is the same on any
  sorted slice.

```charmi
xs.dedup()                                                // [1, 1, 2, 1] -> [1, 2, 1]
match xs.binary_search(&x) { .Found(_) => {}, .Insert(i) => xs.insert(i, x)? }   // a sorted set
xs.swap(i, j) ?? return Err(.Range)                       // ?void
xs.retain(fn (x: &u32) bool { *x > 2 })                   // keep what holds, dispose the rest
all.append(&mut batch)?                                    // moves every element, `batch` stays usable
let n = m.take(&id) ?? 0                                  // remove and keep only the value
let list = groups.entry_with(id, fn |a| () List(u32) { List(u32).init(a) })?   // built only when absent
let both = a.common(b)?                                   // Set: `a.merged(b)` is the union, `common` the intersection, `without` the difference
```

### Collections: `StaticMap(K, V)`, a table built at compile time

A read-only map whose entries are a literal: `init` runs at compile time,
sorts the entries and emits them as static data, so there is no allocator,
nothing to release, and it works in a module-level `const`, freestanding and
on wasm.  A key given twice is a compile error (C0005 at the `init` call,
naming the key and both entries).

```charmi
import std.collections.StaticMap
import std.fs.path

const MIME = StaticMap([]u8, []u8).init(&[("html", "text/html"), ("css", "text/css"), ("png", "image/png")])

fn content_type(file: []u8) []u8 {
    MIME.get(path.extension(file) ?? "") ?? "application/octet-stream"
}
```

`get(k) ?V`, `contains(k)`, `get_key_value(k) ?(K, V)` (the stored key),
`iter()` (entries as `(K, V)`, in key order), `len()`, `is_empty()`.  Unlike
`Map`, keys and values pass by value: they are static data, so `CODES.get("S0001")`
needs no `&`.  Keys are those of `Map`; ordered ones (integers, `[]u8`,
payload-free enums, tuples of them) are binary-searched above
`STATIC_MAP_LINEAR_MAX` (16) entries and scanned below it; a `Hashable`
struct key is always scanned.  It is ordinary comptime code in std, for any `Map` key type.

### Strings and ASCII

`std.ascii` classifies bytes: `is_digit`, `is_hex_digit`, `is_alpha`,
`is_alnum`, `is_upper`, `is_lower`, `is_space`, `is_print`, maps case with `to_upper` / `to_lower`, compares
header names and keywords with `eq_ignore_case(a, b)`, and reads a digit with
`to_digit(c) ?u8`; bytes of 0x80 and above are in no class, so
UTF-8 passes through.  It is the only ASCII family (no `u32` forms in `std.str.parse`); trimming is
`Str.trim` in `std.str`.

Bytes that need not be UTF-8 (command output, preprocessor output, binary records) have the `Str` family as free
functions of `std.str` on `[]u8` `str.lines(b)` (split at `\n`, one trailing `\r` dropped, no
piece after a final `\n`), `str.split(b, b',')` (`n` separators give `n + 1` pieces) and `str.split_terminator(b, 0)`
(no piece after a final separator; `Str.split_terminator` too) are iterators of `[]u8` views of `b`, used with
`for piece in ...`; a piece borrows `b`, not the iterator, so it may be kept past the loop.  `str.trim`,
`trim_start` and `trim_end` drop ASCII whitespace.  `std.mem` adds, for any slice, `last_index_of(s, x)`,
`last_index_of_slice(s, part)` (beside `index_of` / `index_of_slice`) and `skip_while(s, pred)`, the rest of `s` after
the leading elements `pred` holds for (`mem.skip_while(line, ascii.is_space)`; `pred` may be a capturing closure).

```charmi
for line in str.lines(output) {                  // `git status --porcelain` bytes
    let path = str.trim(mem.skip_while(line, fn (c: u8) bool { c != b' ' }))
    let base = path.slice((mem.last_index_of(path, b'/') ?? usize.MAX) +% 1, path.len) ?? path
}
```

```charmi
import std.ascii
import std.str.String                        // `String.init(alloc)`; `Str` is `std.str.Str`
fn valid_name(s: []u8) bool {
    for c in s { if not (ascii.is_alnum(c) or c == b'_') { return false } }
    s.len >= 3 and s.len <= 16
}
```

Generic std functions whose `comptime T: type` a later parameter names as `T`, `&T`, `&mut T`, `[]T` or `*T` take it
from that argument: `mem.swap(&mut a, &mut b)`, `mem.replace(&mut self.buf, fresh)`,
`mem.eql(a, b)` on two slices, `json.encode(&p, &mut w)`, `math.checked_pow(x, 3)`; writing `T` stays accepted
(`mem.swap(u32, &mut a, &mut b)`).  A type constructor applied to `T` is a source too (`xs: &mut List(T)`):
`sort.sort_ctx(&mut idx, ix, less)`.
`mem.take(TcpStream, &mut self.conn)` moves the value out of an optional and leaves `None` (Rust's `Option::take`): how
a
linear value such as a cached `?TcpStream` leaves a field.

Which interfaces a std type satisfies is declared on the type with
`@satisfies(..)` (spec 3.5) and checked when
std is compiled: `io.Stdin` / `BufReader(R, N)` are `io.Reader`s,
`io.Stdout` / `io.Stderr` `io.Writer`s, `BufWriter(W, N)` an `io.Writer`,
`io.Closer` and `io.WriteCloser`; `fs.File` all six io interfaces;
`process.ChildStdin` a `Writer` / `Closer` / `WriteCloser`, `ChildStdout`
and `ChildStderr` a `Reader` / `Closer` / `ReadCloser`; every hasher an
`io.Writer` (`FxHasher` and `SipHash(C, D)` also a `hash.Hasher`); the
allocators `mem.RawAllocator`s; `str.Str` / `String` a `Format`,
`Hashable` and `Ordered` (`String` also `mem.Deinit`), `StrBuf(N)` a
`Format` and an `io.Writer`.  Formatting is the variadic macro
`fmt("{} ({} bytes)", name, n)`.

The byte buffers these interfaces lend are borrowed for the call only: `io.Writer.write` / `write_all`,
`io.Reader.read` / `read_exact` and `hash.Hasher.update` promise `@noescape` on their buffer (spec 4.4), so
`w.write_all(stage.as_slice())?; stage.clear()` through a `dyn io.Writer` compiles, and an
implementation that keeps the buffer is B0103 (copy what you need to keep, e.g. `List(u8).from_slice`).  The
`std.sys` byte pointers handed to `read` / `write` / `pread` / `pwrite` / `send` / `recv` carry the same promise.

