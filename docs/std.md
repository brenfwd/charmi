# The Charmi standard library: a user's guide (phase 5f)

The language is specified in docs/spec.md; this guide shows how the
standard library's I/O modules fit together.  Decisions D-255..D-264 in
docs/decisions.md give the details.

## The `Env` capability

A program that does I/O starts at

```
pub fn main(env: Env) !void
```

`Env` is a linear bundle of capabilities (spec 7.3), made once per process
by the start-up.  It is a built-in name: no import is needed.  Its
accessors all take `&Self`, so their results live side by side:

| Accessor | Gives |
| --- | --- |
| `env.stdin()` / `stdout()` / `stderr()` | `io.Stdin` / `io.Stdout` / `io.Stderr`, unbuffered views (`print`, `write_all`, `read`) |
| `env.fs()` | `&fs.Fs`: open files (`File.open(env.fs(), path)`), directories, `stat`, `read_to_string`, ... |
| `env.clock()` | `&time.Clock`: `now()`, `wall()`, `sleep(d)`, `sleep_until(t)` |
| `env.random()` | `&crypto.Random`: `fill(buf)`, `next_u64()`, `below(n)`, `siphash_key()` (the kernel's getrandom; phase 6f) |
| `env.spawner()` | `&process.Spawner`: `spawn(alloc, &cmd)`, `status(alloc, &cmd)`, `output(alloc, &cmd)` |
| `env.signals()` | `&signal.Signals`: `signal.listen(env.signals(), &inbox, &[Signal.Interrupt, ...])`, SIGINT / SIGTERM / SIGHUP as `Inbox` messages (std.os.signal) |
| `env.args()` / `env.vars()` | `process.Args` / `process.Vars`, views of argv / the start-up environment |
| `env.allocator()` | the process allocator, a `mem.Allocator`: the platform's `malloc`, or std's correctness allocator (the process `Gpa`) under `--leak-check` |
| `env.alloc_stats()` | its statistics (`live_allocations` is 0 once everything is released; `bad_frees` only under `--leak-check`) |
| `env.c_alloc_stats()` | the same for the allocator `--c-malloc=charmi` gives C code (`malloc` from LLVM-libc and the C libraries of a static build); all zero in any other build |
| `env.caps()` | a `Caps` struct holding every capability, for one helper argument |
| `env.seal()` / `env.seal_audit()` | seals the process (Linux seccomp): from here on only the system calls the compiler found reachable; see **Sealing** below |
| `env.println(..)` / `print` / `eprintln` / `eprint` | a best-effort status line: formats as `out.println` does, `void`, a failed write dropped (no `let _ =`) |
| `env.finish()` | consumes the `Env`; no I/O |

Each view borrows `env`, so `env.finish()` while one is still used is
L008 -- also a container that stores `env.allocator()`.  `main` returning
`Err(e)` prints `error: ` and the error (as `{}` shows it, or the variant's `///` doc, else its name) on standard error and exits 1;
`std.process.exit(code)` ends the process at once with another status.
`charmc build --leak-check` (or `[build] leak_check = true` in
charmi.toml) makes the program fail at exit when allocations are still
live.

**Which allocator** (phase 7h, decisions D-519..D-523).  By default
`env.allocator()` is the platform's C allocator -- Scudo in a static build,
glibc's or macOS's `malloc` in a dynamic one -- the fast choice for
programs.  `--leak-check` swaps in std's *correctness allocator* (the same
`heap.Gpa` you can make yourself), which is slower but checks: exact leak
counts, a double or foreign free counted in `alloc_stats().bad_frees` (and
ignored), freed blocks overwritten with `0xdd`.  Use it in tests and CI:

```
$ charmc run app.charmi                 # platform malloc
$ charmc run --leak-check app.charmi    # correctness allocator
error: 1 allocations (40 bytes) still live at exit
```

`env.alloc_stats()` works in both modes: `live_allocations` and
`live_bytes` are exact whenever no other thread is allocating;
`peak_bytes` is exact with any number of threads -- the largest live total
the calls reached, kept by per-thread credit rather than a counter every
call writes (D-2904).  `charmc test`'s per-test leak check uses the same
counts.  `Allocator.realloc` moves a block of the platform allocator with
C's `realloc` (the allocator's `remap_bytes`, D-2903), so a growing `List`
needs no copy of its own.

**Sealing** (decision sealed-binaries).  `env.seal()` installs a seccomp
allowlist on every thread: the system calls of the C functions the program's
call graph reaches (std's `read`, `accept4`, `epoll_wait`, ...), plus what
the run time needs (exit, the allocator's pages, futexes, signal return).
Any other system call kills the process with SIGSYS, so a compromised parser
cannot `execve`, `connect` or open files the program never opens.  Seal after
the start-up work that needs more (binding a port, opening files) when that
is all the program does with it; rung 1 allows the whole program's reachable
set, so code before the seal still counts: calling it first or last gives
the same allowlist, and a file the program opens anywhere can still be
opened after the seal (the report warns about such calls).
`env.seal_audit()` logs instead of killing (`dmesg` / `journalctl -k`, or
auditd, as type SECCOMP), for trying a seal first.  The policy is
fixed at build time; `charmc build --seal-report` prints it:

```
$ charmc build --seal-report server.charmi
seal: x86_64-linux, env.seal() is reached
  allowed (31): accept4 brk clock_gettime close epoll_ctl ... write
  denied, among others: clone connect execve fork kill open openat socket ...
  paths: not restricted (Landlock rules are a later rung)
```

Check the report in as a golden to see a change that newly reaches `execve`
in review.  A sealing program that reaches a C function charmc has no system
call entry for (a hand-written `extern "c"`) is D032: add the function to
`charmc/src/seal.charmi`.  The seal never fails silently: when the kernel
refuses the filter the program prints why and exits 70.  A child spawned
after the seal inherits it (the kernel keeps a seccomp filter across
`exec`): spawn helpers before sealing, or expect them to be confined too.  macOS and WASI:
`env.seal()` does nothing and the report says so.

## Owning values and `?`: `errdefer`

Leaving a function early while it owns a live `File` or `List` would leak
it (L001, D-071).  Phase 5.1's `errdefer <call>` (spec 4.6, decisions
D-290) releases a value on the *error exits* of its scope only -- a `?`
that propagates, `return Err(..)` -- so an owner may use `?`; the normal
path still releases the value explicitly, which disarms its errdefer:

```
pub fn main(env: Env) !void {
    errdefer env.finish()          // runs only if `run(&env)?` fails
    run(&env)?
    env.finish()
    Ok({})
}

fn run(env: &Env) !void {
    var lines = List(String).init(env.allocator())
    errdefer lines.deinit()
    read_lines(env, &mut lines)?   // an error frees the list
    lines.deinit()
    Ok({})
}

fn write_notes(fs: &fs.Fs, path: []u8) IoError!void {
    var f = File.create(fs, path)?
    errdefer f.close()
    f.write_all("notes\n")?        // an error closes the file
    f.close()                      // consumes `f`: its errdefer is disarmed
}
```

Errdefers run innermost scope first and in reverse order of declaration,
together with the `defer`s.  An errdefer whose values were all consumed
before an exit (`f.close()?`, or `xs.try_push(v)?`, which hands `v` back
inside the error) is skipped there; one naming a consumed and a live value
at the same exit is L012.  Before Phase 5.1 such code was split into an
*owner*, which created and released the values, and a *worker*, which
borrowed them and used `?`; that still works.

## Strings and printing (phase 11w, D-1820..D-1825)

`[]u8` is bytes, `Str` a free view of valid UTF-8, `String` the linear owner.  A string literal (or `@embed_file`)
is a `Str` where one is expected, checked at compile time (T063); run-time bytes go through `Str.from_utf8(b)?`.
`==` compares a `Str` or `String` by its bytes, also inside tuples, arrays and options (`pair == ("x", 1)`,
`maybe == Some("yes")`); string patterns match a `Str` and a `String` (`match owned { "GET" => .. }`; a binding arm
binds the `Str` view; inside another value, a `String` is compared with `==`).

| Operation | `[]u8` | `Str` | `String` |
|---|---|---|---|
| length | `.len` | `.len` (or `len()`) | `.len` (or `len()`) |
| bytes | itself | `as_bytes()` | `as_bytes()` |
| view | `Str.from_utf8(b)` | `as_str()` | `as_str()` |
| equality | `==` | `==` | `==` |
| trim | `str.trim(b)` (ASCII) | `trim()`, `trim_start()`, `trim_end()` | same |
| prefix / suffix | `mem.starts_with` | `starts_with`, `ends_with`, `strip_prefix`, `strip_suffix` | same |
| find | `mem.index_of` (one element), `mem.index_of_slice` (a run) | `find`, `rfind`, `contains` | same |
| split | — | `split_once("=")`, `split(u32)`, `lines()` | `split_once`, `lines()` |
| parse | `str.parse_int(b, radix)` | `parse_int(radix)` | `parse_int(radix)` |

Printing: `env.stdout().println("{} = {}", k, v)?` and `print(..)` format like `fmt` (checked at
compile time) and write to any writer reference (`&mut out`, `&mut strbuf`).  `env.stdout().println(x)?` (also
`Stderr`) writes bytes (`"done"`), a number or `bool` (`n`), or a formattable value (`fmt("n = {}", n)`, a `Str`) and a newline;
`fmt(..).write_to(&mut out)?` takes a writer reference or a `dyn io.Writer` (D-1824, D-1829).

A program's own status lines, where a failed write leaves nothing to do, use `env.println("listening on {}", a)`
(also `print`, and `eprintln` / `eprint` for standard error): the same formatting, but `void`, so no `let _ =`.
Output another program reads keeps `out.println(..)?` (decision ergo-audit-m).

`{}` of an enum whose variants all have a `///` doc prints the variant's doc (its lines joined by a space): an
error enum's messages are written once, next to the variants (Rust's thiserror `#[error("..")]`).
`meta.tag_name(E, &e)` is the variant's name, `meta.tag_doc(E, &e)` its doc (`import std.meta`).  An
undocumented variant is named by C011: ``variant `B` has no `///` doc``.

```charmi
/// What ended the net thread badly.
pub const NetError = enum {
    /// accepting connections failed
    @from Accept(IoError),
    /// out of memory
    @from(mem.AllocError) OutOfMemory,
}

env.eprintln("error: {}", err)  // error: accepting connections failed
```

## Modules

* `std.io`: `Reader`, `Writer`, `Stream`, `Closer`, `ReadCloser`,
  `WriteCloser`; `IoError` and `ErrorKind` (`e.is(.NotFound)` works on every
  OS); an error from `std.fs`, `std.net` or `std.process` on a named path, address or program is
  `IoError.Op(OpError)` and `{}` prints `open "config.toml": no such file or directory (ENOENT)` (`e.target()`,
  `e.errno()`; `e.at(op, path)` attaches the same context in a library of your own); `Short` is a broken
  `read`/`write` count, `WriteZero` a writer that took nothing; `BufWriter(W, N)` (linear: `close` flushes),
  `BufReader(R, N)` with `read_until` and `read_line` (blocking, so it
also reads a pipe or file stdin that epoll rejects; `\n` / `\r\n` dropped;
false at the end with nothing appended: one `var line` before the loop,
`line.clear()` in it, `if not r.read_line(&mut line)? { break }`), and `read_line_string(&mut s)` into a
`String` (a line that is not UTF-8 is read past and is `Err(.NotUtf8)`, `s` unchanged); `io.copy`, `io.read_to_end`.
* `std.fs`: `File` (linear; `close(self) IoError!void`; advisory whole-file
  locks `lock`, `lock_shared`, `try_lock`, `try_lock_shared`, `unlock`, which
  `close` also releases), `OpenOptions`,
  `SeekFrom`, `Dir` / `DirEntry`, `Metadata`, `FileKind`; `Fs` methods
  `stat`, `create_dir`, `remove_dir`, `remove_file`, `rename`, `read_file`,
  `read_into`, `read_to_string` (these three return an inferred `!T`: `IoError` plus `AllocError`, and
  `Utf8Error` for `read_to_string`; call them from a `!T` function: an inferred set is not an `@from` source; in a named error enum use `File.open`
  and `File.read_to_end`),
  `write_file`.  `std.fs.path`: `basename`,
  `dirname`, `extension`, `join`.
* `std.process`: `exit`, `abort` (unsafe), `id`, `Args`, `Vars`, `Command`
  (`argv`, `env`, `cwd`, `Stdio` per stream), `Child` (linear: `wait`,
  `try_wait`, `kill`, piped ends `take_stdin` / `take_stdout` /
  `take_stderr`), `ExitStatus`.
* `std.os.signal`: `Signal` (`Interrupt`, `Terminate`, `Hangup`; `number`,
  `exit_code`, `name`), `listen(env.signals(), ...)`, `Listener`
  (linear: `stop`), `ListenError` -- see "Signals" below.
* `std.time`: `Duration` (checked or saturating arithmetic; `Duration.parse("1h30m")`, and `{}` writes
  `1h30m0s`, `1.5s`, `250ms`), `Instant`, `SystemTime`, `UNIX_EPOCH`, `Clock`;
  `Backoff` (retry delays: exponential with full jitter, capped, `next()` None after the last attempt) and
  `TokenBucket` (a rate limit, `try_take(clock)`), both repeatable under `manual_clock()`.
* `std.meta`: `lit`, `ident`, `gensym` (code values for macros), `assert`;
  `std.meta.ast` builds `Ast(.Expr)` nodes.  A macro documents what it emits
  with the attribute `///` is sugar for: `let d = meta.lit(text)`, then
  `quote { @doc($d) pub const $n = .. }` (D-2610); a field's doc reads back
  as `f.doc` on a `T.fields` row (in a `comptime for`).  `std.meta.text` (phase 11p,
  D-1751, D-1752): `concat(a, b)`, `fmt("{} at {}", (F, path))` and
  `name(T)` build `[]u8`s at compile time (no `@comptime_alloc`, no
  `unsafe`); a call runs at compile time wherever it is written.  `fmt`
  shows `[]u8`, integers, `bool` and types (by name), takes a tuple or one
  value, and `{{` / `}}` are braces; anything else is C012 at the call.
  `name(T)` is `T.name` that a member of `T` named `name` cannot hide.
  `std.meta.annotation` (phase 11q, D-1760): `of_type(T, A) ?A` and
  `of_field(T, "field", A) ?A` read the user annotations written on a
  struct, enum or union type and on struct fields (`@json(name = "x")`, a
  value of the library's struct type `json`), at compile time; on a
  `T.fields` row, `f.annotation(A)` is the same read.  `std.meta.build`
  (D-1760): `build(P, fn (comptime f) { r.read(f.ty)? })` is the struct
  literal of `P` with the closure's body checked per field (C013 when
  misused); generic decoders and defaults need no `quote` macro.
* `std.wire` (phase 11q, D-1761, D-1762, D-1766): binary protocols derived
  from structs: `Protocol`, `VarKind`, the `@wire.field(..)` annotation,
  `decode` / `read` / `encode`, `In` / `Out`, `Error` with the field path;
  see "Binary protocols" below.
* `std.compat` (decision compat-locks): `@compat.locked(@embed_file("compat.lock"))` keeps a std.wire message
  compatible with the shape its committed lock records; see "Compatibility locks" below.
* `std.pipe` (phase 11y, D-1840..D-1845): stream pipelines: a declared stack
  of byte layers, one framer and frame layers, read and written in both
  directions, with layers switched on mid-stream; see "Stream pipelines"
  below.
* `std.cli` (phase 11u, D-1800): command-line options derived from an
  annotated struct (`@cli.arg(..)`), subcommands, library option groups, help
  and errors; see "Command lines" below.
* `std.toml` (phase 11u, D-1811): `toml.get(text, "table.key")`, the scalar values of a TOML text as views; used
  by `std.cli`'s config files.
* `std.collections`: `List`, `Deque`, `Slab`, `Arena`, `PriorityQueue`,
  `Map`, `Set` (each linear, holding the allocator it was made with).

### Collections: `Arena(T, Id)` for tables that only grow (phase 11l, D-1713)

An arena is a `List(T)` whose positions are typed ids.  Declare one id type
per arena, with a niche so that "no id" is `None` at no cost:

```charmi
import std.collections.Arena

const NodeId = distinct(.niche = u32.MAX) u32
const Node = struct { name: []u8, parent: ?NodeId }   // `?NodeId` is 4 bytes

const Tree = linear struct {
    nodes: Arena(Node, NodeId),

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
&T)` pairs), `with_capacity`, `deinit`.  An id of another arena is a type
error.  Nothing is removed: use `Slab(T)`, whose keys carry a generation,
when values come and go.

### Options and results (phase 11r, D-1771)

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

`ok_or`'s error is evaluated first and must be free (T001 for a linear one:
use `match`); `ok_or_else(fn () { .. })` builds it only for `None`; `ok()` /
`err()` drop the other side, which must be free (L006).  The `.Name` / closure
hint comes from the enclosing function's declared `E!T`; in a `!T` function
(or a `let`) name the type: `ok_or(RegError.BadName)`,
`ok_or_else(fn () RegError { .BadName })`.

A `try_` method (`try_push`, `try_send`, `try_insert`) hands its argument back
with the error, as `(E, T)!R` (spec 4.7).  The plain form (`push`, `insert`,
`push_back`, `Map.entry`) takes the element on every path and disposes of it
when it cannot store it, so `xs.push(b)?` neither leaks nor needs a `defer`
for `b` (a `defer b.deinit()` before it never runs: `W011`).  A plain form
over a linear `T` that is not disposable is a compile error naming the `try_`
form.  When the caller only wants the value
released, `or_dispose()` calls its `deinit()` and keeps the error
(`E!R`); `or_else_back(fn (back) { .. })` releases it any other way.  `consume(f)`
on a `?T` passes the payload to `f` by value (D-1776):

```charmi
if net.try_send(ToNet.Kick(id, why)).or_dispose() is Err(SendError.Full) {
    let _ = retry.push(id)                    // the message was released
}
fresh.try_push(Fresh { slot: 0, data: pa }).or_dispose()?   // AllocError lifts as usual
let _ = keep.try_push(h).or_else_back(fn (back) { back.join() })
self.key.consume(fn (k) { k.deinit() })       // `fn (k)`: the type comes from `?Key`
```

`or_dispose` needs `deinit(self: Self) void` on a linear `T` (N004 otherwise:
use `or_else_back`); a free `T` is dropped.  The closures of `consume` and
`or_else_back` return `void`, are called at most once (L009 for a linear one)
and take the value by value, so their body consumes it (L001 otherwise).

### Collections (phase 11r, D-1773)

`List(T)` adds `find(pred) ?&T` and `position(pred) ?usize`, whose predicate
may capture, and `push_n(n, v)` / `resize(n, v)` for copyable `T`:

```charmi
let id: u32 = 7                              // `|id|` captures this local
let p = players.find(fn |id| (p: &Player) bool { p.id == id }) ?? return Err(.NotFound)
buf.push_n(8192, 0u8)?                       // was extend_from_slice(&[0u8] ** 8192)
out.push_be(u32, payload.len.truncate(u32))? // 4 bytes, most significant first (List(u8))
let _ = math.store_be(u32, out.as_mut_slice(), at, n)  // store_be(T, b: []mut u8, at, x) bool: false if out of range
```

Byte order is one name family (D-1777): `math.to_be_bytes` / `from_be_bytes`
for values, `math.load_be` / `store_be` (and `_le`) at an offset in a slice,
and `List(u8).push_be` / `push_le` to append.

Every container over an allocator is made with `X.init(alloc)`, `String`
too (`String.init(alloc)`; `String.new` is the old name, D-1774).

### Conventions: collections and streams (lane ergo-std-b)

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
* **Verbs:** `push` adds at an end (`List`, `PriorityQueue`, `Arena`, `Deque.push_back`/`push_front`), `insert`
  places by index or key (`List.insert(i, x)`, `Map.insert(k, v)` returns the displaced value, `Slab.insert(x)` the
  new key).  The verbs follow what happens, so they stay (decision: keep; D-3352 item 6, D-3361): a rename would
  break every caller for little gain.
* **Sorted lists:** `dedup` (also `dedup_by`, `dedup_by_key`) drops each element equal to its predecessor, disposing
  it; `binary_search` (also `_by`, `_by_key`) answers `Found(i)` or `Insert(i)`, the index that keeps the list
  sorted, so a sorted insert is one `match` (D-3361).  `collections.search_sorted(T, slice, &x)` is the same on any
  sorted slice.

```charmi
xs.dedup()                                                // [1, 1, 2, 1] -> [1, 2, 1]
match xs.binary_search(&x) { .Found(_) => {}, .Insert(i) => xs.insert(i, x)? }   // a sorted set
xs.swap(i, j) ?? return Err(.Range)                       // ?void
xs.retain(fn (x: &u32) bool { *x > 2 })                   // keep what holds, dispose the rest
all.append(&mut batch)?                                    // moves every element, `batch` stays usable
let n = m.take(&id) ?? 0                                  // remove and keep only the value
let list = groups.entry_with(id, fn () List(u32) { List(u32).init(a) })?   // built only when absent
let both = a.common(b)?                                   // Set: `a.merged(b)` is the union, `common` the intersection, `without` the difference
```

### Collections: `StaticMap(K, V)`, a table built at compile time (lane comptime-meta, D-3010)

A read-only map whose entries are a literal: `init` runs at compile time,
sorts the entries and emits them as static data, so there is no allocator,
nothing to release, and it works in a module-level `const`, freestanding and
on wasm.  A key given twice is a compile error (C011 at the `init` call,
naming the key and both entries).

```charmi
const MIME = StaticMap([]u8, []u8).init(&[("html", "text/html"), ("css", "text/css"), ("png", "image/png")])

fn content_type(file: []u8) []u8 {
    MIME.get(path.extension(file) ?? "") ?? "application/octet-stream"
}
```

was

```charmi
const TYPES: [3]([]u8, []u8) = [(".html", "text/html"), (".css", "text/css"), (".png", "image/png")]

fn content_type(path: []u8) []u8 {
    for (ext, mime) in TYPES {
        if mem.ends_with(u8, path, ext) { return mime }
    }
    "application/octet-stream"
}
```

`get(k) ?V`, `contains(k)`, `get_key_value(k) ?(K, V)` (the stored key),
`iter()` (entries as `(K, V)`, in key order), `len()`, `is_empty()`.  Unlike
`Map`, keys and values pass by value: they are static data, so `CODES.get("S001")`
needs no `&`.  Keys are those of `Map`; ordered ones (integers, `[]u8`,
payload-free enums, tuples of them) are binary-searched above
`STATIC_MAP_LINEAR_MAX` (16) entries and scanned below it; a `Hashable`
struct key is always scanned.  Compared: Zig's `std.StaticStringMap` (string
keys only, sorted by length), Rust's `phf::phf_map!` (a proc-macro crate, a
perfect hash); Charmi's is ordinary comptime code in std, any `Map` key type.

### Strings and ASCII (phase 11r, D-1773)

`std.ascii` classifies bytes: `is_digit`, `is_hex_digit`, `is_alpha`,
`is_alnum`, `is_upper`, `is_lower`, `is_space`, `is_print`, maps case with `to_upper` / `to_lower`, compares
header names and keywords with `eq_ignore_case(a, b)`, and reads a digit with
`to_digit(c) ?u8`; bytes of 0x80 and above are in no class, so
UTF-8 passes through.  It is the only ASCII family (no `u32` forms in `std.str.parse`); trimming is
`Str.trim` in `std.str`.

Bytes that need not be UTF-8 (command output, preprocessor output, binary records) have the `Str` family as free
functions of `std.str` on `[]u8` (lane std-bytes-scan): `str.lines(b)` (split at `\n`, one trailing `\r` dropped, no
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
from that argument (phase 11x, decisions D-1833): `mem.swap(&mut a, &mut b)`, `mem.replace(&mut self.buf, fresh)`,
`mem.eql(a, b)` on two slices, `json.encode(&p, &mut w)`, `math.checked_pow(x, 3)`; writing `T` stays accepted
(`mem.swap(u32, &mut a, &mut b)`).  A type constructor applied to `T` is a source too (`xs: &mut List(T)`): `sort.sort_ctx(&mut idx, ix, less)`.
`mem.take(TcpStream, &mut self.conn)` moves the value out of an optional and leaves `None` (Rust's `Option::take`): how a
linear value such as a cached `?TcpStream` leaves a field.

Which interfaces a std type satisfies is declared on the type with
`@satisfies(..)` (spec 3.5; phase 5.1c, decisions D-294) and checked when
std is compiled: `io.Stdin` / `BufReader(R, N)` are `io.Reader`s,
`io.Stdout` / `io.Stderr` `io.Writer`s, `BufWriter(W, N)` an `io.Writer`,
`io.Closer` and `io.WriteCloser`; `fs.File` all six io interfaces;
`process.ChildStdin` a `Writer` / `Closer` / `WriteCloser`, `ChildStdout`
and `ChildStderr` a `Reader` / `Closer` / `ReadCloser`; every hasher an
`io.Writer` (`FxHasher` and `SipHash(C, D)` also a `hash.Hasher`); the
allocators `mem.RawAllocator`s; `str.Str` / `String` a `Format`,
`Hashable` and `Ordered` (`String` also `mem.Deinit`), `StrBuf(N)` a
`Format` and an `io.Writer`.  Formatting is the variadic macro
`fmt("{} ({} bytes)", name, n)` (D-293).

The byte buffers these interfaces lend are borrowed for the call only: `io.Writer.write` / `write_all`,
`io.Reader.read` / `read_exact` and `hash.Hasher.update` promise `@noescape` on their buffer (spec 4.4, D-1721,
D-1722), so `w.write_all(stage.as_slice())?; stage.clear()` through a `dyn io.Writer` compiles, and an
implementation that keeps the buffer is B005 (copy what you need to keep, e.g. `List(u8).from_slice`).  The
`std.sys` byte pointers handed to `read` / `write` / `pread` / `pwrite` / `send` / `recv` carry the same promise.

## Tests

A `test` may take the process's capabilities:

```
test "reads a file" (env: Env) { ... env.finish() ... }
test "allocates" (alloc: mem.Allocator) { ... }
test "both" (env: Env, alloc: mem.Allocator) { ... }
```

Each test runs in its own process with a fresh `Env`; a test that returns
`Ok` with allocations still live fails with `leaked N allocations (B
bytes)`.

## From Rust

With `a` = `env.allocator()` or `other.alloc` (a container's stored
allocator):

| Rust | Charmi |
| --- | --- |
| `Vec::new()` | `List(T).init(a)` |
| `vec![1, 2, 3]` | `List(u32).from_slice(a, &[1, 2, 3])?` |
| `v.push(x)` | `v.push(x)?` |
| `String::from(s)` | `String.from(a, s)?` |
| `drop(v)` | `v.deinit()` |
| `*m.entry(w).or_insert(0) += 1` | `let n = m.entry_str(w, 0)?` then `*n = (*n).saturating_add(1)` |
| `v.sort_unstable()` | `v.sort_unstable()` |
| `v.sort_by_key(\|r\| r.id)` | `v.sort_by_key(fn (r) { r.id })?` |
| `ids.sort_by(\|a, b\| s[*a].cmp(&s[*b]))` (captures `s`) | `ids.sort_by_ctx(&s, fn (s, a, b) { .. })?` (the state is the context) |
| `HashMap<(u32, u32), V>` / `#[derive(Hash, Eq)] struct K` | `Map((u32, u32), V)` / `struct { pub a: u32, pub b: u32 }`, no derive |
| `write!(buf, "{}:{}", h, p)?` (`buf: Vec<u8>`) | `fmt("{}:{}", h, p).append_to_bytes(&mut buf)?` |
| `format!("{:>w$}", x)` | `fmt("{:>w$}", x)` (`w: usize` in scope) |
| `strum`'s `e.as_ref()` / Zig `@tagName(e)` | `meta.tag_name(E, &e)` |
| `Box::new(x)` | `Box(T).new(a, x)?` |
| `fs::read_to_string(p)?` | `env.fs().read_to_string(p, &mut s)?` |
| `f.lock()?` ... `drop(f)` (Rust 1.89 `File::lock`) | `f.lock()?` ... `f.close()?` (the lock goes with the file) |
| `println!("{}", x)` | `fmt("{}\n", x).write_to(dyn io.Writer(&mut out))?` with `var out = env.stdout()` |
| `std::process::exit(3)` | `process.exit(3)` |
| `std::env::args()` | `env.args()` |
| `Command::new("sh").arg("-c").output()` | `env.spawner().output(a, &Command.new(&argv))?` (`.status`, `.stdout`, `.stderr`; `deinit()`) |
| `Command::new("sh").status()` | `env.spawner().status(a, &Command.new(&argv))?` |

## Embedded directories: `std.embed` (phase 9a)

`@embed_dir("site")` (spec 6.1) is a constant `std.embed.Dir`: every file below the directory, read by the compiler,
sorted bytewise by its `/`-separated path.  `Dir` is plain data (`Copy`, no allocator, nothing to `deinit`); every
lookup is safe at run time and in comptime code.  The call needs no `import`; write `import std.embed` to name the types.

| Item | Meaning |
| --- | --- |
| `Entry { path, bytes, size, hash }` | one file; `hash` is the sha256 of `bytes` (`[32]u8`); `hash_hex()` returns its 64 lowercase hex digits as a `[64]u8` by value (an ETag): bind it and slice, `let hx = e.hash_hex(); let tag: []u8 = hx[0..16]` |
| `d.get(path) ?[]u8` | the bytes of the file at `path` (relative to `d`, `/` separators) |
| `d.entry(path) ?Entry` | the same with size and hash |
| `d.contains(path)` | is there a file at `path` |
| `d.entries()` | an iterator over `Entry` in path order: `for e in site.entries() { .. }` |
| `d.at(i) ?Entry` | entry `i` in path order |
| `d.dir("css") Dir` | the files below `css` as a `Dir` of their own (paths relative to `css`; a trailing `/` is ignored; empty when none, and for `""`) |
| `d.len()` / `d.is_empty()` | the number of files |
| `embed.file(d, "a/b.css") []u8` | the bytes of a literal path, checked at compile time (C011 names the closest path); comptime parameters, so for the few paths a program names; both arguments must be literals or constants (for a run-time path use `get`) |

The `Content-Type` of an entry is the program's business: `fs.path.extension(e.path)` gives the extension (`?[]u8`, no dot) to look up in a table of its own.  A path with a leading `/`, a `\` or a `..` segment is `None` (there is no traversal and no panic).  The options of the
builtin (`include`, `exclude`, `hidden`) and the limits are in spec 6.1 and decisions D-1900..D-1908.

## Math and hashing (phase 5g)

`import std.math` gives total integer helpers (`math.checked_pow(u8, 2, 8)` is
`None`, `math.isqrt(u64, x)`, `math.gcd`, `math.div_floor`, `math.rotl`,
`math.to_be_bytes`, `math.load_le`, ...); every generic takes its type
explicitly, and a wrong type is a compile-time error that names the right
function.  `math.clamp(T, x, lo, hi)` returns a `Range`, so the result can
index a table of `hi + 1` entries without a test.  The float functions are in
`std.math.float` (`float.sqrt`, `float.floor`, ... are IEEE-exact and also
work in a `const`; `float.sin` and the other transcendentals call libm and
do not).  `x.bit_cast(u64)`, `i32.try_from(float.floor(x))` and
`f32.round_from(n)` convert between numbers without `unsafe`.

`import std.hash` gives CRC-32, SipHash and FxHash with one shape:
`var h = hash.Crc32.init()`, `h.update(bytes)` any number of times,
`h.finish()` (which does not consume `h`), or the one-shot
`hash.crc32.crc32(bytes)`.  Every hasher is also an `io.Writer`, so it can
be the target of a copy loop, and `hash.to_hex(N, &digest)` prints a digest.
They are plain data (no allocator, nothing to close) and evaluate at compile
time.  SHA-2, SHA-1 and MD5 live only in `std.crypto` (`std.crypto.hash`,
`std.crypto.legacy`: aws-lc, statically linked); `std.hash` has no
cryptographic hashes, and aws-lc's do not run at compile time.

`import std.rand` gives seeded pseudo-random numbers (lane ergo-scan-3c):
`var rng = rand.Rng.seeded(42)` (a `var`: drawing advances it), then
`rng.below(6) +% 1` for a die (`below(n)` is unbiased, in `[0, n)`),
`rng.between(lo, hi)` (half-open, `[lo, hi)`: a jittered timeout is
`rng.between(150, 300)`), `rng.chance(1, 20)` (true one time in 20),
`rng.next_f64()` (in `[0, 1)`), `rng.next_u64()`, and `rng.fork()` for an
independent stream per actor.  It is a value, not a capability: a seed replays
the same stream on every target and version, and a copy of an `Rng` replays
its stream from there, which is what simulations, fuzzers (std.testing's fuzz
cases use it) and randomized tests need to reproduce a failure.  Secrets come from `env.random()`
(std.crypto.random), never from a seed.

## Vectors and SIMD (phase 5.3)

`Vector(N, T)` is built in (no import): `const V = Vector(8, u16)`,
`V.splat(x)`, `V.from_array([..])`, `v[i]`, lane-wise operators, comparisons
that give masks (`(a == b).all()`, `m.count()`, `m.select(a, b)`), `shuffle`
/ `swizzle` with constant indices, reductions and the lifted math as methods
(`v.sqrt()`, `v.min(w)`, `v.reduce_add()`).  Integer lanes use the wrapping
operators `+% -% *%`, `saturating_*` or `checked_*` (`?V`): plain `+` on
integer lanes is `P001`.  A loop over a slice reads one vector at a time with
`V.load(xs, at) ?? break` (`None` past the end) and finishes the tail with
scalars; `v.store(out, at)` returns `false` rather than writing past the end.

`import std.simd` has the common loops already written: `simd.sum_wrapping(u8,
bytes)`, `simd.sum(f32, xs)` (deterministic: the same result on every CPU
and optimization level), `simd.min` / `simd.max` (`?T`), `simd.find(u8, text,
b'\n')`, `simd.count`, `simd.eql`.

`import std.target` describes the build: `target.arch` (`TargetArch.X86_64`
or `.Aarch64`), `target.os`, `target.cpu` and `target.has_feature("avx2")`,
all constants, so `comptime if target.has_feature("avx2") { .. }` picks code
for the CPU named by `--cpu` / `--target-features` (the default, `generic`,
runs on every machine of the architecture; `--cpu native` targets the build
machine).  To pick at run time instead, compile a function with more
features and call it after asking the CPU:

```
import std.arch

@target_features("avx2")
fn sum_avx2(xs: []i32) i32 { sum_lanes(8, xs) }   // its generic instances get AVX2 too

pub fn sum(xs: []i32) i32 {
    if arch.cpu_has("avx2") {
        // SAFETY: the CPU reported AVX2
        return unsafe { sum_avx2(xs) }
    }
    sum_lanes(4, xs)
}
```

The call needs `unsafe` because running AVX2 code on a CPU without it is
undefined.  Code for another architecture still type-checks but is never
compiled for this one: `arch.cpu_has("crc")` is a constant `false` on
x86-64, so its branch may call AArch64 functions.  `std.arch.x86` (`pshufb`,
`crc32c_u8` ... `crc32c_u64`, CRC-32C) and `std.arch.aarch64` (`tbl1`,
`crc32b` ... `crc32x`, CRC-32) are the few intrinsics that the lane-wise
operations cannot express; each needs its feature, from `@target_features`
or the build.

`import std.hint` gives `hint.likely(c)` / `hint.unlikely(c)` and
`hint.prefetch(T, xs, at, write, locality)`, which are safe, and the `unsafe`
`hint.assume(c)` and `hint.unreachable()`, which are undefined behavior when
wrong; std itself uses neither.

## Threads and synchronization (phase 6d)

`import std.thread` starts threads; decisions D-350..D-360 give the details.

* `thread.spawn(alloc, stack_size, fn |x| () R { .. })` runs the closure on
  a new thread with its own stack and gives `(SpawnError, F)!JoinHandle(R)`:
  a failed spawn hands the closure back unrun, so it can run inline.  The
  closure must be `Send` (C011): it owns what it captures, and it may hold
  no loan -- no `&` / `&mut` borrow of the caller's stack, nor a container
  made from `env.allocator()` or an `Arena` (one made from `heap.page()`
  borrows nothing and may move in).  Its result holds no reference.  `stack_size` is a
  constant, and the closure's deepest call must fit it (P007, as for
  `main`).  `JoinHandle(R)` is linear: `h.join()` waits and gives the `R`.
* `spawn_or_defer` (on `thread`, `Scope`, `fiber` and `Scheduler`, the same
  arguments as `spawn`) never fails: it gives a linear `thread.Task(H, F)`
  whose `join()` waits for the thread, or, when none could start, runs the
  kept closure on the joining thread.  `let t = sc.spawn_or_defer(STACK,
  fn |&cfg| () R { .. })` ... `let r = t.join()` replaces `match h { Ok(h)
  => h.join(), Err((_, var f)) => f() }`.  `join()` is the whole API of a
  `Task` (not a future).  Use `spawn` where a failed spawn must be seen, or
  where the closure must not wait for `join()`: tasks that wait on each
  other, or on a later spawn, would run one after the other, or block.
* `thread.Scope.init(alloc)` makes a linear scope; `s.spawn(stack_size,
  closure)` starts a scoped thread whose closure may borrow from the
  enclosing stack (`&x` needs `x` `Sync`, `&mut x` needs it `Send`), and its
  `ScopedHandle(R)` keeps those borrows alive until `join`.  Join every
  handle, then `s.close()`.
* `thread.available_parallelism()` and `thread.yield_now()`.

`Send` and `Sync` are not written on a type: the compiler computes them
from its fields (raw pointers and `dyn` views are neither, a linear type is
not `Sync`), and `T.send` / `T.sync` read them at compile time.  A type that
must stay on one thread is marked `@not_send`.  std types document theirs:
`String`, `List(T)` (if `T` is), `Box(T)`, the sockets and files are
`Send`; `Env` and `mem.Allocator` are `Sync`, so threads can share
`env.allocator()`; a `heap.FixedBuffer` is neither.

`import std.sync` has the primitives:

* `Atomic(T)` for integers up to 64 bits and `bool`: `load`, `store`,
  `swap`, `compare_exchange` (`T!T`), `fetch_add` / `sub` / `and` / `or` /
  `xor` / `max` / `min`, each with a constant `Ordering` (`.Relaxed`,
  `.Acquire`, `.Release`, `.AcqRel`, `.SeqCst`); `sync.fence(order)`.
* `Mutex(T)`: `lock()` gives a linear `MutexGuard(T)` (`get`, `get_mut`,
  `unlock`); `try_lock()` an `?MutexGuard(T)`; `m.with(f)` runs the closure
  `f` on `&mut T` under the lock and returns its result (`f` may capture;
  D-1772).  For a longer critical section write `var g = m.lock()` then
  `defer g.unlock()` (11c).  On a fiber, `fiber.with_lock(T, &m, f)` waits
  as `fiber.lock` does, letting other fibers run:

  ```charmi
  let stats = Mutex(Stats).init(Stats { total: 0 })
  defer stats.deinit()
  let n: u64 = 5                             // `|n|` captures this local
  let total = stats.with(fn |n| (s) {
      s.total = s.total +% n
      s.total
  })
  ```
* `RwLock(T)`: `read()` / `write()` (and `try_` forms) give linear read and
  write guards; waiting writers go before new readers.
* `Channel(T)`: a bounded queue made with `Channel(T).init(alloc, cap)?`.
  `sender()` gives copyable `Sender(T)`s (`send` blocks while full,
  `try_send`, `send_timeout`; a refused value comes back with its error),
  `receiver()` the one linear `Receiver(T)` (`recv`, `try_recv`,
  `recv_timeout`, `close`); `let (tx, var rx) = ch.split()` takes both at
  once (a second `split` gets a receiver closed from the start, never a
  panic).  The usual start:

  ```charmi
  var ch = Channel(Job).init(alloc, 64)?
  defer ch.deinit()
  let (tx, var rx) = ch.split()
  defer rx.close()
  ```  `seal()` ends sending: the receiver gets the
  values left, then `Closed`.  Senders and the receiver borrow the
  channel, so in v1 the threads that share one run in a `thread.Scope` (or
  the channel lives in a `Box` that outlives them).
* `Shared(T)`: an immutable `T` shared by counted handles, on one thread
  or many (Rust's `Arc`; D-1791).  `Shared(T).new(alloc, x)?` makes the
  first handle (`try_new` hands `x` back on failure), `h.get()` gives `&T`,
  `h.clone()` one more handle to the same value (no copy, cannot fail),
  `h.count()` the number of handles.  Each handle is linear and released
  by `h.deinit()`; the last one destroys the value (`mem.dispose`) and frees
  the block, or `h.into_inner()` gives it back (`None` while other handles
  live).  There is no mutable access: share a `Shared(Mutex(T))` to write.
  No `Shared`, `Tx` or `Rx` may hold a `thread.ScopedHandle` (C011, D-3475):
  a cycle through a `Mutex` would leak it; join the thread and share its result.
  `Send` and `Sync` iff `T` is both, so a `Shared(List(u8))` made from
  `heap.page()` moves into `thread.spawn` closures: encode a message once,
  `clone()` it per receiver, and each receiver releases its handle.
  Threads of a `thread.Scope` and fibers can borrow `&x` instead; a
  `Shared` is for detached threads and values that outlive their maker.
  A failed spawn hands the closure (and the handle in it) back:
  `Err((_, f)) => { let _ = f() }` runs the work inline, releasing it.

  ```charmi
  let msg = Shared(List(u8)).new(heap.page(), encoded)?
  errdefer msg.deinit()
  let mine = msg.clone()
  match thread.spawn(heap.page(), 64 * 1024, fn |mine| () usize {
      let n = mine.get().len()
      mine.deinit()
      n
  }) {
      Ok(j) => { let _ = j.join() },
      Err((_, f)) => { let _ = f() },
  }
  msg.deinit()
  ```

The locks sleep through std.sys's `futex_wait` / `futex_wake`: on Linux a
parking lot of POSIX mutexes and condition variables (no raw system call,
decisions D-458), on macOS its address waits;
the process allocator behind `env.allocator()` is thread-safe (the
platform's `malloc`, or under `--leak-check` a Gpa with one heap and lock
per thread, up to 16), so every thread may allocate from it.  See examples/37_threads.charmi and
examples/38_sync_channel.charmi.

## Fibers (phase 6i)

`import std.fiber` runs many blocking-style tasks on one OS thread, with no
async and no coloured functions; decisions D-391..D-400 give the details.

* `fiber.Scheduler.init(alloc, env.clock())?` makes a linear scheduler (one
  per thread at a time: a second is `InitError.Nested`).
  `s.spawn(stack_size, fn |..| () R { .. })` starts a fiber on its own
  stack and gives `(SpawnError, F)!JoinHandle(R)` -- a failed spawn hands
  the closure back unrun.  Unlike a thread's, the closure may borrow
  anything (`&x`, `&mut x`, a `dyn` view), needs no `Send`, and the handle
  keeps those borrows alive until `join`; its result holds no reference.
  `stack_size` is a constant from 32 KiB to 1 GiB, and the closure's
  deepest call must fit it less a 16 KiB reserve (P007).  `h.join()`
  gives the `R`: on a fiber it parks, off the fibers it runs the scheduler
  until that fiber ends.  `s.run()` runs every fiber to the end;
  `s.live()` (or `fiber.live()` on the thread itself, 0 without a
  scheduler) counts the fibers started and not finished;
  `s.close()` runs the rest and frees the scheduler (every handle must be
  joined first: L008).  `fiber.spawn(stack_size, f)` starts one from a
  fiber, on its scheduler.
* A fiber switches only where it parks: `fiber.yield_now()`,
  `fiber.sleep(d)` (on the scheduler's clock), `h.join()`, an I/O wait, an
  inbox receive.  Nothing preempts it, and nothing cancels it: stop fibers
  with a message or an `Atomic(bool)` flag, and bound I/O with timeouts.
* `fiber.Conn.from(stream)` makes a non-blocking `net.TcpStream` that parks
  instead of blocking: `read`, `write`, `write_all`, `flush` (an
  `io.Reader` / `io.Writer`), `set_timeout(Some(d))` (`WouldBlock` once it
  passes), `shutdown`, `close`.  `fiber.Listener.bind(env.net(), "127.0.0.1:8080")?`
  (or `fiber.Listener.from(listener)`) and `l.accept()?` give `Conn`s;
  `fiber.connect(env.net(), addr)?` connects, and `fiber.connect_timeout(net, addr, d)?`
  gives up after `d` (`WouldBlock`) instead of the kernel's minutes of SYN retries.
  `fiber.wait_readable(S, &src)` / `wait_writable` wait on any
  `event.Source` -- one waiting fiber per descriptor at a time.  With no
  scheduler on the thread a `Conn`'s timeout limits each `poll(2)` (no
  clock to read).
* Handles may be kept in a `List`, `Deque` or `Inbox`; the container then
  keeps everything the fibers borrow borrowed (returning it from the
  function that owns a borrowed local is B004).  A handle taken out of a
  container keeps the container borrowed until it is joined.  A fiber may
  not store a borrow of its closure's own by-value captures outside it
  (B003): they live on its stack.
* `fiber.Inbox(T).init(alloc, cap)?` is a queue other threads send to:
  `inbox.sender()` gives copyable senders (`send`, `try_send`, `seal`)
  that borrow the inbox: to keep one in a table that outlives the
  receiving fiber, share the inbox instead (`sync.Shared(Inbox(T))`,
  store a `clone()`; examples/minecraft's doorbell),
  `inbox.receiver()` the one linear receiver whose `recv()` parks the
  fiber until a value arrives (`let (tx, var rx) = inbox.split()` takes both).  `fiber.select(S, &src, T, &mut rx)?` waits
  on a socket and an inbox at once: `.Message(x)` (a waiting value wins),
  `.Readable` (read the source now) or `.Closed` (sealed and empty) -- no
  timeout to poll (decisions D-2950).  From a fiber to a thread, send on a
  `sync.Channel` with `fiber.send(T, &sender, x)`, which parks while it is
  full.  `fiber.lock(T, &mutex)` takes a `Mutex` by yielding until it is
  free.

Fibers vs threads: a thread runs in parallel and needs `Send` / `Sync`
data; a fiber runs on its scheduler's thread only, interleaved at parks,
and may share anything by plain borrows.  A blocking call in a fiber --
`Mutex.lock`, `Channel.recv`, a thread `join`, `Clock.sleep` -- blocks its
whole thread, every fiber included.  Use one thread per CPU-heavy job and
fibers for many connections; the two mix through `Inbox` and `Channel`
(Phase 6.1's server: a tick thread and a scheduler thread under a
`thread.Scope`).  See examples/44_fibers.charmi.

## Signals: `std.os.signal` (decisions D-2640..D-2644)

By default Ctrl-C (SIGINT), `kill PID` (SIGTERM) and a closed terminal
(SIGHUP) end the process at once: no `defer` runs, nothing is saved.  A
program that must stop cleanly asks for them as messages in an `Inbox`:

```
import std.fiber.Inbox
import std.os.signal.Signal

var signals = Inbox(Signal).init(env.allocator(), 4)?
defer signals.deinit()
let listening = signal.listen(env.signals(), &signals, &[.Interrupt, .Terminate])?
defer listening.stop()
var rx = signals.receiver() ?? return Err(error.NoReceiver)
defer rx.close()
// ... a loop that polls `rx.try_recv()`, or a thread / fiber parked in `rx.recv()`:
if rx.try_recv() is Ok(sig) {
    save_everything()?
    return Err(error.Stopped)  // or process.exit(sig.exit_code())
}
```

* **Delivery.**  The signal handler only writes one byte to a self-pipe
  (async-signal-safe: no allocation, no lock, errno kept); a forwarding
  thread reads it and `try_send`s the `Signal` into the inbox, so a fiber
  parked in `recv` wakes as for any other message and a thread blocks
  until one comes.  A signal that finds the inbox full is dropped, as the
  OS merges a signal that is already pending.
* **`Listener` is linear**: `stop()` restores the default actions, stops
  the forwarding thread and closes the pipe; it borrows the inbox, so the
  inbox is freed after it.  One listener per process
  (`ListenError.AlreadyListening` for a second); `Unsupported` on WASI.
* **Exit status.**  `sig.exit_code()` is the shell's status for a process
  that signal ended (128 + its number: 130 for SIGINT, 143 for SIGTERM), for
  a program that wants its caller to still see why it stopped.
* **Children** start with the default actions (a caught signal is reset by
  `exec`), and the pipe is close-on-exec.

Compared with other languages: Rust's `ctrlc` / `signal-hook` crates and
Go's `signal.Notify(ch, os.Interrupt)` deliver to a channel the same way;
Go's channel is the closest (here the `Inbox` is fiber-aware, and the
capability comes from `Env`, so a library cannot take over signals
behind `main`'s back).  Examples: examples/minecraft saves its world on
Ctrl-C; `charmi watch` stops its run's program on SIGTERM / SIGHUP.

## Compression (phase 6e)

`std.compress` reads and writes DEFLATE data in the zlib and gzip formats
(decisions D-361..D-367).  It is written in safe Charmi -- no C library --
so decoding hostile input cannot crash, and the bytes are the same on every
platform.

```
import std.compress.zlib
import std.compress.inflate

var z = List(u8).init(alloc)
errdefer z.deinit()
zlib.compress(alloc, data, 6, &mut z)?            // level 0..9: a Range(u8, 0, 10)
var back = List(u8).init(alloc)
errdefer back.deinit()
zlib.decompress(z.as_slice(), &mut back, data.len)?  // at most data.len bytes out
```

* `zlib`, `gzip` and the raw `deflate` / `inflate` modules each have a
  one-shot `compress(alloc, data, level, out)` / `decompress(data, out,
  limit)` that appends to a `List(u8)`.  On an error `out` is left as it
  was.  `gzip.decompress` decodes every member of a file.
* `limit` is the most output the data may produce; more is
  `InflateError.LimitExceeded`.  Pass a message's declared length, so a
  "zip bomb" cannot make you allocate more than that.
* Every failure is an `InflateError` value: `Truncated`, `BadBlockType`,
  `BadStoredLength`, `BadCodeLengths`, `BadSymbol`, `BadDistance`,
  `BadHeader`, `ChecksumMismatch`, `LimitExceeded`, `OutOfMemory`.
* For data that arrives in pieces, `inflate.Inflater.init_format(alloc,
  inflate.Format.Zlib)?` and `d.feed(piece, &mut out, limit)?` give a `Progress` (bytes
  consumed, `Done` or `NeedInput`); `deflate.Deflater.init(alloc, level)?`
  has `write`, `flush` (everything so far becomes decodable) and `finish`,
  which hands the encoder back if `out` cannot grow.  Both are linear:
  release them with `deinit()` (an `errdefer d.deinit()` covers `?`).
* Many messages, one decoder: keep `var d = zlib.decoder(alloc)?` and call
  `zlib.decompress_with(&mut d, msg, &mut out, limit)?` per message (raw:
  `d.decompress(msg, &mut out, limit)?`, which returns the bytes used); each
  call resets the decoder and keeps its 44 KiB of state (`d.reset()` by hand
  for `feed`).  std.pipe's `Zlib` / `Deflate` layers keep one per direction.
* `zlib.ZlibReader.init(dyn io.Reader(&mut file), zlib.decoder(alloc)?)`
  is an `io.Reader` of the decompressed data and `zlib.ZlibWriter.init(dyn
  io.Writer(&mut file), deflate.Deflater.init(alloc, 6)?)` an `io.Writer`
  that compresses (`close()` ends the stream).  Their errors are
  `IoError`s: a cut-off stream is `EndOfStream`, corrupt data `Os(EINVAL)`,
  and an error is final.  The reader reads `inner` to its end: a zlib
  stream must end there (more bytes are `Os(EINVAL)`), a gzip decoder
  (`inflate.Inflater.init_format(alloc, inflate.Format.Gzip)?`) reads every
  member, and a raw decoder stops at the stream's end (D-367).
  Read a `ZlibReader` with `io.read_to_end(zlib.ZlibReader, &mut r, &mut
  out)` rather than through a `dyn io.Reader`, which the recursion check
  refuses (P006).
* `adler32.adler32(data)` (and the streaming `Adler32`) is zlib's
  checksum; gzip's CRC-32 is `std.hash.crc32`.  Both run at compile time
  too.

See examples/39_compress.charmi.

## Cryptography (phase 6f)

`std.crypto` (decisions D-368..D-374) has secure random numbers,
constant-time helpers, `Secret(N)` key material, AES-256-GCM and
ChaCha20-Poly1305 for new protocols, and AES-128-CFB8 and RSA PKCS#1 v1.5
for old protocols that require them (std.pipe's layers over them:
"Encryption" in the std.pipe section).  Everything is aws-lc, the only crypto library: `std.awslc` is its raw binding,
`std.crypto.*` the safe API, and charmc links the vendored `libcrypto.a` (`tools/awslc_build.py`) into any program that
imports it, statically, on every target.  RSA is `std.crypto.sign.rsa` and `std.crypto.pke`, TLS is `std.crypto.tls`;
there is no OpenSSL, no package `crypto` and no `--openssl` flag.

Planned reorganization (docs/decisions/unassigned/awslc-safe.md): one crypto over aws-lc.  Each family slice
replaces its own placeholder line below with its paragraph.

**Hashes** (`std.crypto.hash`, `std.crypto.legacy`; aws-lc's own SHA-2, SHA-3, SHAKE, BLAKE2b-256, SHA-1, MD5):
`crypto.sha256(data)` is a `Digest(32)` in one line (`sha224/384/512/512_256`, `sha3_256/384/512`, `blake2b256`, and
`crypto.digest(HashAlgo.Sha256, data)` for generic code).  Streaming: `var h = crypto.Sha256.init(); h.update(a);
let d = h.finish()`; `finish` consumes the hasher (`copy()` first to keep a prefix) and a hasher is an `io.Writer`.
BLAKE2 of any length, keyed, salted and personalized, comes from the BLAKE2 reference C (std.blake2_raw, a vendored
static library): `crypto.blake2b(data)` (BLAKE2b-512), `crypto.blake2s(data)` (BLAKE2s-256),
`crypto.blake2b_keyed(key, data)?` (a MAC), `crypto.blake2s_personal("MyApp", data)?`, and
`crypto.Blake2b(20).init_with(key, salt, personal)?` for every parameter; a key, salt or personalization that is too
long is `InvalidLength`, a digest length outside 1..64 (`Blake2s`: 1..32) a compile error.
SHA-3 and SHAKE hold an `EVP_MD_CTX` and are linear (`finish` / `finish_into(out)` / `deinit` consume them):
`var x = crypto.Shake128.init(); x.update(m); x.finish_into(&mut out)`.  A `Digest` is public data: `eq` is constant
time, `hex()` and `{}` give lowercase hex.  `crypto.legacy.Sha1` / `Md5` are for protocols that fix them (Minecraft's
server hash, offline UUIDs); `Md5` and `Blake2b256` are refused in a FIPS build.


`std.crypto.mac` (aws-lc HMAC): `crypto.hmac(.Sha256, key, msg)?` is a `Tag(32)`; check a received tag with
`tag.verify(received)?` (constant time, `BadTag`; a `Tag` has no `==` and cannot be formatted, `declassify()` gives the
bytes for the wire).  `mac.Hmac(.Sha256).init(key)?` streams with `update` and `finish`.  Tests: RFC 4231.

`std.crypto.kdf`: `crypto.hkdf(.Sha256, 32, &ikm, salt, "app v1")?` is a `Secret(32)` (the output length is a
comptime argument, so an RFC 5869 limit breach is a compile error); `kdf.hkdf_extract` / `Prk.expand` split extract
from expand.  `crypto.pbkdf2(.Sha256, pw, salt, 600000, 32)?` and `crypto.scrypt(pw, salt, 32)?` (ln=15, r=8, p=1, memory
capped by `ScryptParams.max_mem`) derive keys.  Tests: RFC 5869 A.1-A.3, RFC 6070, RFC 7914 sections 11-12.

`std.crypto.password`: `password.hash(&rng, pw)?` is a PHC string (`$scrypt$ln=15,r=8,p=1$salt$hash`, `rec.as_str()` to
store); `password.verify(stored, attempt)?` is `BadTag` for a wrong password and `BadEncoding` for a record it does not
read; `password.needs_rehash(stored)` finds records that are not what `hash` writes now.  In a FIPS build (`fips.ENABLED`)
`hash` writes PBKDF2-HMAC-SHA-256 at `PBKDF2_ITERATIONS` (600,000) instead, and scrypt records are due for a rehash;
`hash_pbkdf2` writes that form at any cost.  Passwords are borrowed `[]u8`; one kept in a `SecretBytes` is passed as
`pw.expose()`.

**AEAD and boxes** (`std.crypto.aead`, `std.crypto.box`; over aws-lc).  `aead.Key(algo).generate(rng)` /
`.from(&secret)` (algo: `Aes128Gcm`, `Aes256Gcm`, `ChaCha20Poly1305`, `XChaCha20Poly1305`, `Aes256GcmSiv`) owns the cipher
context (linear, `deinit` wipes; `Sync`).  `key.seal(nonce, aad, &mut list)` encrypts in place and appends the 16-byte
tag; `key.open(nonce_bytes, aad, &mut list)` is `BadTag` for any wrong key, nonce, aad or altered byte (and empties the
list).  A `Nonce(algo)` is linear and consumed by `seal`, so reusing one is a use-after-move error; they come from
`var s = key.sealer(prefix)` (counter nonces; `s.seal(&key, aad, &mut buf)`, `NonceExhausted` at 2^64-1; the receiver's
`key.opener(prefix)` follows the same sequence), from `Nonce(.XChaCha20Poly1305).random(rng)` (the only algorithm whose nonce is long enough
for random choice; for the others it is a compile error), or from `Nonce.from_wire_unchecked`.  Use `.Aes256GcmSiv` when
a nonce might repeat.  `seal_into` / `open_into` write to caller slices.  `crypto.box.seal(rng, &secret, msg, alloc)` /
`crypto.box.open(&secret, blob, alloc)` is the one-call form: `version || nonce || ciphertext || tag` (XChaCha20-Poly1305, random
nonce, version byte authenticated).  The tests run against the static aws-lc (`tests/unit/test_std_crypto_aead.py`).

// family: unauthenticated (slice U)

// family: kx (slices X, E)

// family: sign (slices X, E, R)

// family: keys (slice P)
pub import std.crypto.keys
pub import std.crypto.pem

// family: x509 (slice P)
pub import std.crypto.x509

// family: tls (slices T1, T2)
pub import std.crypto.tls

// TLS 1.3 by default (1.2 is `min_version(Version.Tls12)`), no 0-RTT, host name always checked.
// The sans-io core: a Session over memory BIOs; configs are immutable and cheap to clone.
let ccfg = tls.ClientConfig.default(alloc)?                       // system roots, SNI, host check
let scfg = tls.ServerConfig.from_pem(alloc, cert_pem, key_pem)?   // a server in one line
let scfg = tls.ServerConfig.from_pem_files(env, "cert.pem", "key.pem")?   // from disk; a bad file is
// TlsError.File(f): f.file is PemFile.Certificate or .Key, f.cause Read(IoError) or Parse(CryptoError)
let mut client = ccfg.session("example.com")?                     // feed / take_output / read / write
// Enterprise options are builder calls: .roots(r) .identity(id) .alpn(&["h2"]) .min_version(..)
// .client_auth(ClientAuth.Require(roots)) .identity_for("host", id) .peer_verifier(hook)
// Resumption: ClientConfig.builder(alloc).session_cache(64) keeps sessions by server name (off by default:
// it lets a server link a client's connections); session.resumed() / stream.resumed() say a handshake resumed.
// One line to a server: let mut s = tls.connect(env, "example.com:443")?   // blocking, io.Reader/io.Writer
// Poller loops: tls.Conn.new(alloc, session, tcp)?; conn.register(&mut poller, TOKEN)?; conn.on_ready(..)?
// std.pipe: std.pipe.tls.Layer sits between the transport and a pipe.Stack (TLS records reframe bytes).
// Turning verification off is spelled out: ClientConfig.builder(alloc).insecure().skip_verify().build()?

```
import std.crypto.aes
import std.crypto.ct

var g = aes.Aes256Gcm.init(&key)?          // key: [32]u8
errdefer g.deinit()
var nonce: [12]u8 = [0u8] ** 12
env.random().fill(&mut nonce)?             // never reuse a nonce with one key
g.seal(&nonce, header, msg, &mut sealed, &mut tag)?   // sealed.len == msg.len
match g.open(&nonce, header, &sealed, &tag, &mut plain) {
    Ok(_) => {},
    Err(aes.CryptoError.AuthFailed) => {},  // tampered: `plain` is all zeros
    Err(e) => return Err(e),
}
g.deinit()
```

* **Randomness** is a capability: only `env.random()` lends a `Random`.
  `fill(buf)` reads the kernel's getrandom (there is no fallback: a kernel
  without it is an `IoError`), `next_u64()`, `below(n)` (unbiased; `n == 0`
  is `Os(EINVAL)`) and `siphash_key()` for `hash.SipHash24.init_key`.
* **`ct.eq(a, b)`** compares in time that depends only on the length --
  use it for tags, MACs and tokens, never `==` or `mem.eql` (`@audited`).
  `ct.zero(buf)` wipes secrets in a way the optimizer keeps;
  `ct.select_u8(c, a, b)` picks without a branch.
* **`Aes256Gcm`** (`init`, `with_secret`, `seal`, `open`, `deinit`) is the authenticated
  cipher to use for anything new.  `open` (`@audited`) releases nothing unless the tag
  matches, and wipes `out` on every error.  Choose a fresh 12-byte nonce
  for each message (a counter, or `Random.fill`).
* **`Aes128Cfb8`** (`encryptor` / `decryptor` / `encryptor_for` / `decryptor_for`,
  `update`, `update_in_place`, `deinit`) is a stream cipher **without integrity** (`@audited`),
  kept for protocols that mandate it (Minecraft).  Not for new protocols:
  use GCM.
* **RSA** (`RsaPrivateKey.generate(rng, bits)` with `bits` a
  `Range(u32, 1024, 4097)`, `public_key_der`, `decrypt_pkcs1v15`;
  `RsaPublicKey.from_der`, `encrypt_pkcs1v15`) is PKCS#1 v1.5 encryption,
  also legacy only.  With OpenSSL >= 3.2 (required) a ciphertext with bad
  padding decrypts to a random-looking message rather than an error, so a
  wrong key is noticed by the protocol later.  No OAEP, signatures or PEM
  in v1.
* **`Secret(N)`** (`std.crypto.secret`, D-1890) holds key material:
  linear (no implicit copy; `duplicate()` is the explicit one), wiped by
  `deinit` (`ct.zero`), compared only in constant time (`eq`, `eq_bytes`),
  and never printed: `fmt("{}", &key)` or `{:?}` is a compile error
  ("`Secret(16)` cannot be formatted: key material is never printed"), and
  inside another value's debug text it shows as `Secret(16) { .. }`.  Make
  one with `Secret(16).take(&mut buf)` (copies, then wipes `buf`),
  `from(&bytes)` (a copy; the caller keeps the original), `take_slice(s)`
  or `random(&rng)`; read it with `expose()` (a name a review can grep).
  `Aes256Gcm.with_secret(&key)`, `ChaCha20Poly1305.with_secret(&key)` and
  `Aes128Cfb8.encryptor_for(&key, &iv)` / `decryptor_for` take one.  A
  move is a bitwise copy, so the storage a `Secret` moved out of keeps its
  bytes until reused.
* **`SecretBytes`** (`std.crypto.secret`, `crypto.SecretBytes`) is the variable-length,
  heap-owned form for passwords, key text and tokens: `SecretBytes.copy_of(alloc, bytes)?`
  or `take(list)`, `expose()`, `len()`, constant-time `eq_bytes`, wiped and freed by
  `deinit`, never printed.  `PrivateKey.to_pkcs8_pem` returns one.
* **Keys, PEM and X.509** (`std.crypto.keys`, `pem`, `x509`; awslc-safe slice P) read and
  verify what a config file holds, over aws-lc.  `PrivateKey` / `PublicKey` are linear
  refcounted handles of any kind (RSA, P-256, P-384, Ed25519, X25519: `kind()`), loaded
  with `from_pem` (PKCS#8, `RSA` / `EC PRIVATE KEY`), `from_pem_encrypted(text, password)`,
  `from_der` or `PublicKey.from_spki_pem`; `clone()` is a cheap `up_ref`, and a private key
  is never printed (`fmt` is a compile error) and is wiped when its last handle is released.
  `sign(msg, &mut out)` / `verify(msg, sig)` use the key's default scheme (Ed25519, ECDSA
  over SHA-256/384, RSA-PSS-SHA256); a bad signature is `Err(BadSignature)`, never a `bool`.
  `as_rsa()`, `as_ecdsa_p256/p384()`, `as_ecdh_p256/p384()` (private), `as_ed25519()` and
  `as_x25519()` give the family type (`None` for another kind), e.g. a PEM-loaded Ed25519
  key as an `Ed25519` key pair, or an X25519 key as a `StaticSecret`.
  `x509.Cert` reads subject, issuer, validity, SANs, `spiffe_id`, `matches_host` and the
  SHA-256 fingerprint; `Roots` (`system`, `from_pem`, `from_pem_file`, `add`) verify a
  `Chain` for a `Purpose` at a given POSIX time and return the verified path, or
  `VerifyError.Cert(Expired | NotYetValid | UntrustedRoot | ..)`.  No native parser.

```
let key = crypto.keys.PrivateKey.from_pem(text)?
defer key.deinit()
var sig = List(u8).init(alloc)
defer sig.deinit()
key.sign(msg, &mut sig)?                       // default scheme for the key's kind
let roots = crypto.x509.Roots.system()?        // or Roots.from_pem(ca_text)
defer roots.deinit()
let chain = crypto.x509.Chain.from_pem(alloc, leaf_pem)?   // leaf first
defer chain.deinit()
let path = roots.verify(alloc, &chain, .TlsServer, now)?    // VerifyError on failure
path.deinit()
```
* **`ChaCha20Poly1305`** has `Aes256Gcm`'s interface (RFC 8439; fast
  without AES instructions); both also have `seal_in_place` /
  `open_in_place`.
* Every cipher and key is linear: release it with `deinit()`; an
  `errdefer x.deinit()` covers `?`.  Failures are `CryptoError` values.
  The ciphers return only `InvalidLength` (an output of the wrong size:
  nothing is written; their constructors cannot fail with a key of the
  right size) and `AuthFailed`; RSA also `OutOfMemory`, `InvalidKey`,
  `DecryptFailed`, `BadSignature` and `Backend(code)` (an OpenSSL error).

```
var e = aes.Aes128Cfb8.encryptor(&key, &iv)?   // key, iv: [16]u8
errdefer e.deinit()
e.update(plain, &mut out)?                     // out.len == plain.len
e.update_in_place(&mut more)?                  // a stream: any split gives the same bytes
e.deinit()
```

## Databases: `std.db` and `std.sqlite3` (lane std-sqlite)

SQLite is part of Charmi, the way aws-lc is: a pinned, sha256-checked amalgamation (`third_party/deps.toml`),
built by `tools/cdep_build.py` into a static `libsqlite3.a` per target, which charmc links with no flag
(docs/internals.md "Vendored dependencies"; there is never a dynamic libsqlite3).  Three layers:

* `std.sqlite3`: the raw, `unsafe` bindings of every `sqlite3.h` declaration (generated by `charmc bindgen`).
  Import it only to write a binding.
* `std.db`: the generic database interface.  A *driver* is a type `D` with `D.Conn`, `D.Stmt`, `D.Tx` and
  `D.dialect`; `comptime db.check_driver(D)` checks it.  `db.Error` (Busy, Constraint, Mismatch, Interrupted,
  Sql(code, message), OutOfMemory) and `db.Value` are shared by every driver.  Pooling, read replicas, deadlines and
  tracing are wrappers that satisfy the same interface, not a second API
  (`docs/decisions/unassigned/std-sqlite.md`).
* `std.db.sqlite`: the first driver (`sqlite.Driver`), the safe API:

```charmi
import std.db
import std.db.sqlite

var conn = sqlite.Conn.open(env.allocator(), ":memory:")?     // or open_with(.., OpenFlags.URI) for "file:..?mode=ro"
defer conn.close()
conn.exec("CREATE TABLE t (id INTEGER PRIMARY KEY, name TEXT)")?
var ins = conn.prepare("INSERT INTO t (name) VALUES (?)")?   // an owned, linear statement: close it
defer ins.close()
ins.bind_text(1, "Ada")?
let _ = ins.step()?
var q = conn.prepare("SELECT id, name FROM t")?
defer q.close()
for try row in q.rows() { out.println("{} {}", row.column_int(0), row.column_text(1)?)? }
```

`Conn.statement(sql)` is the cached form (one prepared statement per SQL text, finalized by `close`), `begin()` a
linear `Tx` (`commit` / `rollback`, `savepoint(name)`), `set_busy_timeout(ms)`, `backup_to(&mut dest)`,
`open_blob(table, column, rowid, writable)` for incremental blob I/O.  A SQL failure is `db.Error.Sql(e)`: `{}`
shows SQLite's message (`sql error code 1: no such table: x`).  The ORM of `examples/orm` runs on any driver:
`sql.Database(Schema, sqlite.Driver)`.

## Base64: `std.base64`

`import std.base64`: `encode(data, &mut out)` appends the RFC 4648 text (padded, `+/`); `decode(text, &mut out)` appends the
bytes and is strict (a length that is not a multiple of 4, `=` anywhere but the end, a byte outside the alphabet, or non-zero
unused bits in the last symbol is a `Base64Error`, and `out` is left as it was), so one byte string has one text.
a last argument `.Url` (`encode(data, &mut out, .Url)`, `decode(text, &mut out, .Url)`) uses `-_` (RFC 4648 section 5); `encoded_len(n)` sizes a buffer.

## JSON (phase 6g)

`std.json` (decisions D-376..D-381) is RFC 8259: a flat `Document` you read by reference, a streaming `Writer`, and
encoding and decoding derived from types by reflection.  Everything allocating takes its allocator once and keeps it
in a read-only `pub alloc` field; every failure is a value.

```
import std.json

let doc = json.parse(alloc, text)?   // ParseError!Document
errdefer doc.deinit()
let name = doc.root().get("name") ?? return Err(error.NoName)      // ?JsonRef, borrows doc
let n = (doc.root().get("count") ?? return Err(error.NoCount)).as_u64() ?? 0
doc.deinit()                                                       // after the last JsonRef
```

* **Reading.** `JsonRef`: `kind`, `as_bool`, `as_i64` / `as_u64` / `as_int(T)` (an integer literal only: `1.0` is
  `None`; a number keeps its text, so `u64.MAX` and 128-bit integers survive), `as_f64`, `as_number_text`, `as_str`,
  `len`, `at(i)`, `get(key)` (first match; duplicates are kept), `path(p)` (dot-separated keys and `[N]` indices:
  `root.path("a.b[0].c")`; `None` on a miss or a malformed path; keys are raw bytes, no escape for `.` or `[`),
  `items()`, `entries()`.  A `JsonRef` borrows its
  `Document`: `doc.deinit()` while one is used later is `L008`.
* **Strict.** No comments, trailing commas, `NaN`, leading `+` or zeros, single quotes; valid UTF-8 only; lone
  surrogate escapes and a BOM are errors.  `ParseError` variants carry the byte offset (`offset()`,
  `line_col(text)`); `{}` prints `unexpected byte at byte 13`.  A `DecodeError` prints with `{}` too, and
  `e.explain(&doc, w)` names where it is: `.members[1].age: a value is of the wrong JSON kind for the field's type
  (found a string)` (`doc.write_path(id, w)` writes a node's path).  `ParseOptions { max_depth: 128, max_nodes: 1 << 24 }`.  The parser is a loop (nesting costs
  heap, not stack): 10,000 nested brackets with a larger `max_depth` is fine.
* **Writing.** `json.Writer.init(dyn io.Writer(&mut out), json.Pretty { indent: 2 })` onto stdout, a `File`, a hasher,
  `StrBuf(N)` or `json.write.ListWriter`; `begin_object`, `key`, `end_object`, `begin_array`, `end_array`,
  `null_value`, `bool_value`, `int(T, x)`, `float(x)`, `string(s)`, `raw_number(s)`, `finish()`.  Calling them in an
  order that is not one JSON value is `WriteError.Misuse`, never a panic.  `json.write.stringify(&doc, &mut w)` writes
  a parsed document.
* **Derived.** `json.encode(&x, &mut w)` (structs as objects of their public fields, `?T`, enums, `List`, `Map(String,
  V)`, strings, numbers; a `to_json` method overrides; pointers and recursive types are `C011`, naming the field
  path) and `json.decode(T, alloc, v)` (a macro: unknown keys ignored, missing / duplicate / out-of-range / wrong
  kind are `DecodeError` values, a failure half way frees what was built; linear component types must be disposable).
  Types of unbounded depth are modelled with `Document` itself.
* **Renaming and skipping fields** (D-1760).  The annotation `json.field` (`name: ?[]u8`, `skip: bool`) on a struct
  field: `@json.field(name = "enforcesSecureChat") pub enforces_secure_chat: bool` writes and reads the key
  `enforcesSecureChat` (the field's own name is then an unknown key); `@json.field(skip = true)` leaves the field out
  of the JSON, and decoding gives it `None` (a `?T` field) or `false` (a `bool`); a skipped field of any other type is
  `C011` at the `decode`, naming the field and the fix (only when the type is decoded).  The shortest rename is
  positional (`@json.field("enforcesSecureChat")`: the first field is `name`), and the path follows the import
  (`import std.json as js` gives `@js.field(..)`).  Encoding and decoding such a struct:

  ```
  import std.json
  import std.json.write.ListWriter

  pub const Status = struct {
      @json.field("enforcesSecureChat") pub enforces_secure_chat: bool,
      @json.field(skip = true) pub cached: ?u64,
  }

  var lw = ListWriter.init(alloc)
  var w = json.Writer.init(dyn io.Writer(&mut lw), json.Pretty.compact())
  json.encode(&s, &mut w)?            // {"enforcesSecureChat":false}
  w.finish()?
  let doc = json.parse(alloc, lw.bytes())?
  let back = json.decode(Status, alloc, doc.root())   // a DecodeError!Status
  doc.deinit()
  lw.into_list().deinit()
  ```

## Binary protocols: `std.wire` (phase 11q)

`std.wire` (decisions D-1761, D-1762, D-1766) derives the wire form of a message from its struct: the field types,
one `Protocol` value that states every default, and `@wire.field(..)` annotations where a field differs.  Decoding never
panics and never allocates: strings and byte strings are views of the input, every length is checked against its
limit and the remaining input before anything is sliced, and every failure is an `Error` value naming the field
path and the byte offset.  Nothing in std.wire names a socket: it reads a `[]u8` (a datagram, a frame, a file) and
appends to an `Out` buffer.

```
import std.wire
import std.wire.*

pub const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767, unit: .Utf16 }

pub const Handshake = struct {
    @wire.field(.Varint) pub version: i32,
    @wire.field(.Str, max = 255) pub host: []u8,   // a view into the payload
    pub port: u16,                                          // big-endian: the protocol says so
    @wire.field(.Varint) pub next: i32,
}

let h = decode(MC, Handshake, payload)?        // Error!Handshake; bytes left over are TrailingBytes
var out = Out.init(env.allocator())            // any allocator; only encode allocates
defer out.deinit()
encode(MC, &h, &mut out)?                      // `encode(MC, Handshake, &h, &mut out)` also works
let bytes = out.as_slice()                     // the message

match decode(MC, Handshake, bytes.slice(0, 5) ?? "") {
    Ok(_) => {},
    Err(e) => fmt("bad handshake: {}\n", e).write_to(w)?,   // `Handshake.host`: the input ends at byte 5 (7 more bytes needed)
}
```

Test inputs are byte arrays or strings: `&[0x02u8, 0xc3, 0xa9]` (the `u8` on the first element types the array) or
`"\x03abc"`; a truncated input is `bytes.slice(0, n) ?? ""` (indexing a range is not bounds-checked away).

`import std.wire.*` brings `Protocol`, `decode` and the rest into scope; `import std.wire` binds the module, so the
annotations are written through it (`@wire.field`, `@wire.packet`, `@wire.since`, `@wire.until`; D-1760, D-1766).

**The protocol** (no field has a default; each is stated):

| field | values | meaning |
| --- | --- | --- |
| `endian` | `.Big`, `.Little` | byte order of fixed-width integers and floats |
| `varint` | `VarKind.LEB`, `VarKind.LEB_LENIENT`, or `VarKind { enc, overlong }` | the kind `@wire.field(.Varint)` fields and `.Varint` length prefixes use |
| `bools` | `.Strict` (0 / 1, else `BadBool`), `.Nonzero` | how a `bool` byte decodes (encode writes 0 / 1) |
| `prefix` | `.Varint`, `.U8`, `.U16`, `.U32` | the length prefix of `.Str` / `.Bytes` / `.List` / `.Sub` fields without their own |
| `max_len` | a `usize` | the limit of every length without its own `max` |
| `unit` | `.Bytes` (default), `.Scalars`, `.Utf16` | what the `max` of a `.Str` field without its own `unit` counts |

**Representations** (each has a test in tests/run/wire_*.charmi):

| field type | `@wire.field` | wire form |
| --- | --- | --- |
| integer up to 64 bits | none or `.Fixed` / `.Be` / `.Le` | `T.size` bytes in the protocol's / the given byte order |
| integer up to 64 bits | `.Varint` / `.Leb` / `.Sleb` / `.Zigzag` | a varint (below) |
| `f32`, `f64` | none or `.Fixed` / `.Be` / `.Le` | the IEEE 754 bit pattern in that order (NaN payloads kept) |
| `bool` | none | one byte, decoded per `bools` |
| `[]u8` | `.Str, max = N, unit = .Bytes / .Scalars / .Utf16, prefix = ..` | a length prefix, then valid UTF-8 of at most `N` units |
| `[]u8` | `.Bytes, max = N, prefix = ..` | a length prefix, then at most `N` bytes |
| `[]u8` | `.Rest` (last field only), `max = N` optional | every remaining byte of the message (at most `N`: `TooLong`) |
| `[]u8` | `.CStr, max = N` | at most `N` bytes, then a NUL (C strings: Postgres, SOCKS); a NUL inside is `Invalid` on encode |
| an enum with payloads, `@wire.tagged_by("kind")` | variants: `@wire.when(n)`, `@wire.otherwise` | the variant whose tag the earlier integer `kind` holds (below) |
| any of the above with `@wire.sized_by("len", plus = N)` | as the type takes | exactly the earlier fixed-width `len` minus `N` bytes (a `[]u8`: all of them) |
| `wire.Seq` (decode) / `[]T` (encode) with `@wire.counted_by("n")` | `.List, item = ..` optional | the earlier integer `n` items, no prefix |
| a struct | none | its fields in order (paths `Outer.inner.x`) |
| a struct | `.Sub, max = N, prefix = ..` | a length prefix (bytes), then the struct, which must fill exactly that length |
| an enum without payloads | none, `.Fixed` / `.Be` / `.Le`, a varint kind | its discriminant (`e as i64`, `= N` values kept): fixed at the enum's size (1 byte for `enum` / `enum(u8)`, 2 for `enum(u16)`), or a varint (`i32`; `i64` for `enum(u32)` and wider); an unknown value is `BadEnum` |
| `?T` | `T`'s annotation | a presence `bool` (per `bools`), then `T` when present |
| `?T` with `@wire.since(v)` / `@wire.until(v)` | `T`'s annotation | no presence byte: `T` exactly when the version is in range |
| `?T` with `@wire.present_if("flag")` | `T`'s annotation | no presence byte: `T` exactly when the earlier field `flag` (a `bool`, integer or plain enum) is nonzero |
| integer, `bool`, plain enum with `@wire.bits(n)` | none | `n` bits of a run of consecutive bit fields (below) |
| `[N]u8` | none | `N` raw bytes |
| `[N]T` (`N` > 0) | the elements' annotation | `N` elements, one after the other (no count) |
| `[]T` (encode) | `.List, max = N, prefix = .., item = <kind>` | a count prefix (items, at most `N`), then each item (`item`: the items' kind, e.g. `.Varint`) |
| a type with `wire_decode` / `wire_encode` | none | whatever its codec reads and writes (custom codecs, below) |

`@wire.field` on an enum *type* (`@wire.field(.Varint) pub const GameMode = enum { .. }`) is the default of every field of that
type; a field's own `@wire.field` wins.  `max_bytes = K` on a varint field caps it below its type's `ceil(bits / 7)` bytes
(Minecraft's 3-byte frame length); on `.Str`, `.Bytes`, `.List` and `.Sub` it caps a varint length prefix (MQTT's
4-byte "remaining length": `@wire.field(.Sub, max = 268435455, max_bytes = 4)`).  A longer varint is `VarIntTooLong` on decode, and encoding a value
that needs more is `VarIntTooLong` too (nothing is written).  Decoding a `[]T` list (`T` not `u8`)
is a compile error: it would need storage, and std.wire decodes without allocating; declare the field as
`wire.Seq(PROTO, T, MAX)` instead (a plain field, no `@wire.field`): decoding validates the items once and keeps a
borrowed view, `len()` counts them and `iter()` decodes them again one by one (nothing allocates, nothing fails while
iterating); or decode a fixed count as `[N]T`, or take `.Rest` and `read` the items in a loop.

A `[]u8` field must say which (`.Str`, `.Bytes` or `.Rest`); a `max` it leaves out is the protocol's `max_len`.  Any
other field type (an enum with payloads, a pointer), a parameter a kind does not take (`max` on an integer, `unit` on
`.Bytes`, `item` outside `.List`, `max_bytes` on a fixed-width field), `@wire.since` on a field that is not `?T`, `.Rest`
before the last field (also a struct ending in `.Rest`) and a linear field are compile errors naming the field path
(one C011 each; `@wire.since` / `@wire.until` on a non-`?T`, `.Rest` not last, and `dispatch` errors point at the user's field or packet, while field-kind errors still point inside `std/wire.charmi` with the instance note at the user's call: docs/backlog.md
"std.wire follow-ups").

**Bit fields** (D-2780).  `@wire.bits(n)` on consecutive integer, `bool` (`n` = 1) or plain-enum fields packs them
into a run of whole bytes, from the most significant bit of the run's first byte (network bit order: DNS, WebSocket,
IP, MQTT).  Decode reads each field's bits unsigned (a signed field is sign-extended; an enum value no variant has is
`BadEnum`); encode writes them and rejects a value that does not fit with `OutOfRange` ("`Flags.opcode`: value 16
is outside 0..15 (4 bits, at byte 2)").  A run that does not fill whole bytes is a compile error naming its last field and the
reserved field to add.  A reserved gap is a field of its own (encode writes what it holds):

```
pub const Flags = struct {                  // DNS: QR opcode(4) AA TC RD RA Z(3) RCODE(4)
    @wire.bits(1) pub qr: bool,   @wire.bits(4) pub opcode: u8,
    @wire.bits(1) pub aa: bool,   @wire.bits(1) pub tc: bool,
    @wire.bits(1) pub rd: bool,   @wire.bits(1) pub ra: bool,
    @wire.bits(3) pub z: u8,      @wire.bits(4) pub rcode: u8,
}
```

**Conditional fields.**  `@wire.present_if("mask")` on a `?T` field: no presence byte; the field is there when the
earlier field `mask` is nonzero (`true`, a nonzero integer or discriminant).  Encode writes the value when the flag
is set (`None` there is `Missing`, "`WsHead.key`: no value, but `mask` is set, so the field is present") and nothing
when it is not: a `Some` there is `Unexpected` ("has a value, but `mask` is clear, so the field is absent"; a
`@wire.since` / `@wire.until` field outside its versions is still dropped silently, since one struct serves every
version).  The flag must be an earlier field of the same struct, or `"outer.flag"`: the field `flag` of an earlier
struct field `outer` (a compile error says so; MQTT PUBLISH's `qos` lives in a fixed-header struct and the packet id
is `@wire.present_if("header.qos") pub id: ?u16`, see tests/run/wire_bits.charmi `MqttPublish`):

```
pub const WsHead = struct {                 // WebSocket: FIN RSV(3) opcode(4) MASK len(7), then the masking key
    @wire.bits(1) pub fin: bool,  @wire.bits(3) pub rsv: u8,  @wire.bits(4) pub op: Opcode,
    @wire.bits(1) pub mask: bool, @wire.bits(7) pub len: u8,
    @wire.present_if("mask") pub key: ?[4]u8,
}
```

**Linked fields: tags, sizes and counts that live elsewhere** (lane wire-next).  Real headers keep a body's type, size
or count away from it: Postgres's type byte and self-counting length, DNS's `rtype` and `rdlength` around `class` and
`ttl`, its four section counts in the header.  The dependent field names its source, an earlier integer field of the
same struct; decode reads the source first and uses it, encode **derives** it (a tag from the variant, a count from the
list, a size patched in once the field is written), so the struct's value never disagrees with its body.  Give the
source a default (`= 0`) and a struct literal leaves it out:

```
pub const Backend = enum {                  // Postgres: the type byte picks the body
    @wire.when(b'Z' as i64) Ready(u8),
    @wire.when(b'C' as i64) @wire.field(.CStr, max = 64) Complete([]u8),
    @wire.when(b'1' as i64) ParseComplete,   // no payload, no bytes
    @wire.otherwise Unknown([]u8),              // every other tag, its bytes kept
}
pub const Message = struct {
    pub kind: u8 = 0,
    pub len: u32 = 0,                       // counts itself: plus = 4
    @wire.tagged_by("kind") @wire.sized_by("len", plus = 4) pub body: Backend,
}
pub const Dns = struct {
    pub id: u16, pub flags: Flags,
    pub qd: u16 = 0, pub an: u16 = 0,
    @wire.counted_by("qd") pub questions: wire.Seq(DNS, Question, 64),
    @wire.counted_by("an") pub answers: wire.Seq(DNS, Record, 512),
}
```

A variant's tag is `@wire.when(n)` or its payload struct's `@wire.packet(id)`; a payload takes its `@wire.field` from
the variant, and a plain `[]u8` payload takes the rest of the field's bytes.  An unknown tag is `UnknownId` ("`Startup.req`:
unknown tag 122 (at byte 8)") unless one `[]u8` variant is `@wire.otherwise`, which keeps it (encode writes the struct's
tag for it).  A sized field must fill its size exactly (`TrailingBytes`); a size under `plus` is `TooShort`; a derived
size or count that does not fit its source is `OutOfRange`.  Compile errors at the field, each with its fix: a source
that is missing, later, not an integer, a bit field, or (for `sized_by`, patched in place) a varint; a variant without a
tag; an `@wire.otherwise` that is not `[]u8`.  A `counted_by` count is still capped by the `Seq`'s `max` (`TooLong`).
tests/run/wire_tagged.charmi decodes captured Postgres and DNS EDNS(0) bytes and re-encodes them byte-exact.

**Varints** (D-1762).  `VarKind { enc, overlong }`: `enc` is `.Leb` (the value's two's-complement bit pattern in
7-bit groups, least significant first: unsigned LEB128, and Minecraft's VarInt / VarLong, where a negative number
takes the maximum length), `.Sleb` (signed LEB128) or `.Zigzag` (protobuf `sint32` / `sint64`).  A field of `N` bits
takes at most `ceil(N / 7)` bytes (5 for `i32`, 10 for `i64`); one more is `VarIntTooLong`, a cut-off one
`Truncated`.  `overlong` says what decode does with an encoding longer than its value needs (`0x80 0x00` for 0) or
with bits beyond the field's width in the last byte: `.Accept` ignores them (`VarKind.LEB_LENIENT`, what vanilla
Minecraft does), `.Reject` is `VarIntTooLong` (`VarKind.LEB`).  Encode always writes the shortest form.  `.Leb`,
`.Sleb` and `.Zigzag` on a field use the protocol's `overlong`; they always reject a value outside the field's range
(they are not wrap encodings).  Write `.Varint` for "the protocol's varint" (what most fields want); `.Leb`, `.Sleb`
and `.Zigzag` name an encoding the protocol's default is not (protobuf: `.Varint` for `int32`, `.Zigzag` for
`sint32`).  `VarIntTooLong`'s offset is the varint's first byte.  A `.Varint` length prefix is read as an `i32`: a
negative length is `Negative`, never a huge `usize`.

**Strings and limits.**  `max` counts `unit`s: bytes (the default), Unicode scalars or UTF-16 code units (Java's and
Minecraft's `String.length()`: a character outside the BMP is two).  Decode checks the prefix against a byte cap
first (`max`, `4 * max` scalars, `3 * max` UTF-16 units) and against the remaining input, then validates UTF-8
(`BadUtf8`, never a lossy replace) and checks the unit count exactly; a `TooLong` names what it counts ("length 7
bytes exceeds max 6 bytes" for the byte cap, "length 3 UTF-16 units exceeds max 2 UTF-16 units" for the count).  Encode checks the same limit and the prefix's
own range (a 300-byte string under `prefix = .U8` is `TooLong`): an over-long string is an error, never truncated.

**Text length prefix.**  `Protocol.prefix = .Decimal` (or `@wire.field(.Bytes, prefix = .Decimal)`) writes a length as
ASCII digits and CRLF ("11\r\nhello world"): RESP's bulk strings, SMTP/HTTP-style counts.  `In.decimal` / `Out.decimal`
read and write one number for a codec of your own; a non-digit is `Invalid`, a negative length `Negative`, a number that
does not fit `OutOfRange`.

**Errors.**  `Error` is an enum whose variants carry a `Fault` (`field()` the path such as `Login.name`, `offset`,
`value`, `max`): `Truncated` (`value` the bytes still needed), `TooLong` (`value` the length, `max` the limit),
`TooShort` (a frame under its `min`), `Negative`, `VarIntTooLong` (`max` the byte cap that was passed, 0 for not canonical or out of range: "varint is longer than its cap of 3 bytes"), `BadUtf8`, `BadBool` (`value` the byte),
`BadEnum` (`value` the discriminant), `UnknownId` (`value` the packet id), `Invalid` (a custom codec's rejection,
`value` what it says), `OutOfRange` (a `@wire.bits` value on encode, or a `.Decimal` number on decode, that does not fit: `max` the bits, printed as the range -8..7 or 0..15), `TooDeep` (a
recursive custom codec past its depth limit `max`), `Missing` (encode: a versioned or `present_if` field is `None`
where the message has it), `Unexpected` (encode: a `present_if` field has a value but its flag is clear),
`TrailingBytes` (`value` the count), and `OutOfMemory` (encode only).  `e.name()` is the
variant's name (`"TooLong"`) for logs and metrics.  `format` prints "`Login.name`: length 70000 bytes exceeds max
1024 bytes (at byte 3)".  An `Error` holds no reference (the path is copied, at most `PATH_MAX` = 64 bytes), so `?` can carry it
out of the function that owns the input or the `Out`.

**Primitives** (signatures: an `In` read takes `field, data` first, an `Out` write takes the value last; `field` is
a comptime string naming the part in errors):

| `In` (decode) | `Out` (encode) |
| --- | --- |
| `r.byte(field, data) Error!u8` | `out.byte(b)`, `out.raw(bytes)` |
| `r.take(field, data, n) Error![]u8` (a view), `r.rest(data) []u8` (consumed), `r.peek(data) []u8` (left unread), `r.remaining(data) usize` | |
| `r.line(field, data, max, term) Error![]u8` (the bytes before `term`, at most `max`), `r.decimal(field, data, T, term) Error!T` (`-12\r\n`) | |
| `r.fixed(field, data, T, endian) Error!T` | `out.fixed(field, T, endian, v)` |
| `r.boolean(field, data, bools) Error!bool` | `out.boolean(field, v)` |
| `r.varint(field, data, T, kind) Error!T`; `r.varint_capped(field, data, T, kind, max_bytes)` | `out.varint(field, T, kind, v)`; `out.varint_capped(field, T, kind, max_bytes, v)` |
| `r.length(field, data, proto, prefix, max) Error!usize`; `r.length_capped(.., prefix, max_bytes, max)` | `out.length(field, proto, prefix, n, max)` |
| `r.bytes(field, data, proto, prefix, max) Error![]u8` | `out.bytes(field, proto, prefix, max, b)` |
| `r.str(field, data, proto, prefix, max, unit) Error![]u8` | `out.str(field, proto, prefix, max, unit, s)` |
| | `out.mark() usize`, `out.prefix_from(field, proto, prefix, max_bytes: ?usize, start, max)` |
| | `out.as_slice()`, `out.len()`, `out.as_mut_slice()` (in-place transforms: a cipher), `out.truncate(start)`, `out.clear()`, `out.into_list() List(u8)` |
| `wire.packet_id(P) i32` (a `@wire.packet` struct's id) | |

(`max_bytes` of the `_capped` forms is a `usize`, 0 for none; `prefix_from` takes `?usize` like `Framing`.)

In prose: `In { pos: 0 }` is a read position; every read takes the
message (`r.fixed("Hdr.len", data, u16, .Big)`, `r.varint(field, data, T, kind)`, `r.boolean`, `r.byte`, `r.length`,
`r.bytes`, `r.str`, `r.take`, `r.rest`, `r.remaining(data)`), so a slice it returns borrows `data` alone and the
reader can go on.  `Out` has the mirror methods (`fixed`, `varint`, `boolean`, `length`, `bytes`, `str`, `raw`,
`byte`), plus `mark()` and `prefix_from(field, proto, prefix, max_bytes, start, max)`, which puts the length of
everything written since a mark in front of it.  `read(proto, P, data, &mut r)` decodes one message and leaves the
rest of the input.

**Custom codecs** (D-1763).  A struct or enum that defines its own wire form has two methods, found by reflection
(no interface to implement; a type may have only one, e.g. a decode-only inbound type):

```
pub const Position = struct {          // Minecraft: x 26 bits, z 26, y 12 in one big-endian u64
    pub x: i32, pub y: i32, pub z: i32,

    pub fn wire_decode(comptime proto: Protocol, r: &mut In, data: []u8, cx: Ctx) Error!Position {
        let v = r.fixed("", data, u64, .Big)?
        Ok(Position { x: signed(v >> 38, 26), y: signed(v & 0xfff, 12), z: signed((v >> 12) & 0x3ffffff, 26) })
    }   // signed(v, bits): the low `bits` bits sign-extended (tests/run/wire_custom.charmi)

    pub fn wire_encode(self: &Self, comptime proto: Protocol, out: &mut Out, cx: Ctx) Error!void {
        let x = self.x.bit_cast(u32) as u64 & 0x3ffffff
        let z = self.z.bit_cast(u32) as u64 & 0x3ffffff
        let y = self.y.bit_cast(u32) as u64 & 0xfff
        out.fixed("", u64, .Big, (x << 38) | (z << 12) | y)
    }
}
```

A custom type is then used like a built-in: as a field, as `?Position`, `[4]Position`, or `.List` items.  The codec
uses the primitives with a field name of `""` (or its own part name, `"count"`): std.wire puts the user's field path
in front, so an error reads "`Spawn.at`: the input ends at byte 3 (8 more bytes needed)" or "`Inv.held.count`: ...".
A value the codec rejects is `Err(invalid(offset, value))` ("`Spawn.dim`: invalid value 66 (at byte 17)"), or
`Err(invalid_because(offset, value, "not a-z 0-9 _ . - : /"))` with a reason (a literal, copied into the error, the first 32
bytes of it: "`Spawn.dim`: invalid value 66: not a-z 0-9 _ . - : / (at byte 17)"); the other
faults a codec reports have their own constructors: `too_long(offset, value, max)`, `negative(offset, value)`,
`truncated(offset, needed)` and `too_deep(offset, max)` (a recursive codec passes its depth down and stops at a limit).
`proto` is the protocol (comptime, so `proto.varint` works as a kind) and `cx` the run-time context: `cx.version`
lets a codec change form by protocol version.  A codec that does not use `cx` names its methods `wire_read(comptime
proto: Protocol, r: &mut In, data: []u8)` and `wire_write(self: &Self, comptime proto: Protocol, out: &mut Out)`
instead (the same as `wire_decode` / `wire_encode` without the `cx` parameter; if a type has both forms, `wire_decode` / `wire_encode` win).  A view (`[]u8` of the input) can be kept in the result.
tests/run/wire_custom.charmi has Position, Identifier (a validated charset), Slot (the id only when the count is
positive), BitSet (a view of its words), a chat component that is a string before version 765 and NBT bytes after.

**Packets, dispatch and versions** (D-1764).  `@wire.packet(id)` on a message struct gives its id; a *dispatch enum* is an
ordinary enum whose every variant carries one packet struct.  `dispatch(proto, E, data, cx)` reads the id (a varint
of the protocol's kind), decodes the packet with that id from the rest of `data` (all of it: left-over bytes are
`TrailingBytes`) and returns `E`'s variant; `encode_packet(proto, P, &p, &mut out, cx)` writes the id and the fields,
for a packet struct or a dispatch enum value.  Two packets of one enum with the same id are a compile error naming
both.  `dispatch` decodes every packet of its enum, so an enum holding an encode-only packet (one with a `.List`
field) is for `encode_packet` alone: keep the outbound and inbound enums apart, as protocols do anyway.

An id the enum has no packet for is `UnknownId`.  A protocol that knows and ignores some packets lists them on the
enum with `@wire.skip([0x01, 0x04])` (an array literal is the list, D-3310).  `dispatch_skipping(proto, E, data, cx)
Error!?E` gives `None` for those ids (their fields unread); `wire.skipped(E)` is the list and `wire.is_skipped(E, id)`
asks one.  In the example, `MC` is the `Protocol` defined at the top of this section, `payload` is the packet's `[]u8`
(a slice of the received bytes), and `Ctx.at(conn.version)` picks the version (`Ctx.LATEST` when the protocol has none):

```
import std.wire
import std.wire.*

@wire.packet(0x00)
pub const Hello = struct {
    @wire.field(.Str, max = 16) pub name: []u8,
    @wire.since(5) @wire.field(.Varint) pub level: ?i32,     // only from version 5 on; no presence byte
    @wire.until(3) pub legacy: ?u8,                     // only below version 3
}

@wire.packet(0x03)
@wire.since(4)                                          // the packet exists from version 4 on
pub const Cookie = struct { @wire.field(.Bytes, max = 8) pub data: []u8 }

@wire.skip([0x01, 0x04])                                // known, ignored
pub const ServerIn = enum { Hello(Hello), Cookie(Cookie) }

match dispatch_skipping(MC, ServerIn, payload, Ctx.at(conn.version))? {
    Some(ServerIn.Hello(h)) => greet(h.name, h.level ?? 0),
    Some(ServerIn.Cookie(c)) => store(c.data),
    None => {},                                         // a skipped id; any other unknown id is `UnknownId`
}
```

`Ctx { version }` is the run-time context (`Ctx.at(765)`; `Ctx.LATEST`, every `@wire.since` field present and every
`@wire.until` one absent, is the default of the trailing `cx` parameter of `decode`, `read` and `encode`:
`decode(MC, Say, bytes, Ctx.at(764))`).  A versioned field must be `?T`: outside its range it decodes as `None` and is not written; inside it, encoding
`None` is `Missing`.  `@wire.since(a)` is "version >= a", `@wire.until(b)` "version < b".  A packet's own `@wire.since` / `@wire.until`
makes its id unknown outside the range.  An id that changes between versions is not expressible yet (one id per
packet; a version table is slice 11y's translation layer).

**State a codec keeps while encoding** (D-3301): `Ctx` carries the version only; the state of a codec that points back at
what it already wrote lives in the `Out`.  `out.remember(key, at)` notes that the bytes `key` were written at offset
`at`, `out.recall(key)` gives the earliest such offset or `None`; `clear` and `truncate` drop what they cut off.  DNS
name compression (RFC 1035 4.1.4) is then the custom `Name.wire_encode`: it recalls the lower-cased label suffixes of
the name, writes a pointer to the longest one found, and remembers the suffixes it wrote (examples/dns `name.charmi`;
tests/run/wire_backref.charmi), so `encode(DNS, Record, ..)` compresses without a compressor value passed around.

**Framing.**  `Framing { prefix, max_bytes, min, max }` says how a stream is cut into messages: a length prefix
(`max_bytes`: a cap on a varint prefix, `Some(3)` for Minecraft, else `None`; `Some(0)` is no cap), then that many bytes, at least `min`
and at most `max`.  `next_frame(proto, f, data, &mut r)` returns the next frame's body as a view, or `None` while
`data` holds only part of one (the position stays: read more bytes, append, call again); a prefix over its cap,
negative, over `max` or under `min` is an error as soon as the prefix is complete, before the body arrives.  To send,
`let at = out.mark()`, write the message, then `end_frame(proto, f, &mut out, at)` puts the length in front:

```
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

var r = In { pos: 0 }
while next_frame(MC, FRAME, buffered, &mut r)? is Some(body) { handle(dispatch(MC, PlayIn, body, cx)?) }

let at = out.mark()
encode_packet(MC, Chat, &msg, &mut out, cx)?
end_frame(MC, FRAME, &mut out, at)?
```

A failed `encode` leaves what it wrote before the failure in `out`: take `let at = out.mark()` first and
`out.truncate(at)` on an error when the buffer is reused.  `encode_packet` of a packet outside its own `@wire.since` /
`@wire.until` is `UnknownId`.  Under `VarKind.LEB_LENIENT` a packet id, like any varint, accepts overlong forms and drops
bits beyond 32 (`87 80 80 80 10` is id 7): vanilla Minecraft does the same.

`next_frame` never copies or compacts: the caller owns the buffer.  After a read, drop what was consumed (copy
`buf[r.pos..]` to the front and set `r.pos = 0`) before appending more, so a long connection's buffer stays as small
as its largest frame.  (`std.pipe` owns the buffer for you: "Stream pipelines" below.)

The same `mark` / `prefix_from` pair, or a `.Sub` field, covers a length-delimited part inside a message (MQTT's
remaining length, protobuf's embedded messages).  A field present only when an earlier field of the same struct is
nonzero is `@wire.present_if` (above), and `"header.qos"` reaches into an earlier struct field (MQTT's `qos` in the
fixed header, the packet id in the body).

**Worked examples** (phase 11z; each has a README and runs a loopback session in `./ci.sh`'s examples stage): `examples/dns`
(UDP and TCP, bit-field flags, name compression pointers, bounded decode of hostile names), `examples/http` (a bounded
head parser and chunked-body decoder over messages cut by `pipe.Http`, keep-alive), `examples/websocket` (`pipe.Http`
cuts the Upgrade request, `upgrade_to` hands the stream to a `pipe.WebSocket` stack, the frame header's bit fields and
three length forms are one custom codec, masking),
`examples/protobuf` (wire format runtime, code generator, and demo on std.wire: varint kinds, ZigZag, little-endian fixed widths, length-delimited fields, unknown-field preservation), and
`examples/minecraft`.  Their findings against std.wire are in docs/backlog.md "std.wire follow-ups".

**Worked example:** `examples/dns` serves DNS over TCP on `pipe.Framed(DNS, Framing { prefix: .U16, .. })` (`src/dns/tcp.charmi`: queries cut across reads, several per read); `examples/websocket` and `examples/http` use the scanning framers `pipe.WebSocket` (a length inside the header) and `pipe.Http` (a header block, then a `Content-Length` or chunked body).

## Compatibility locks: `std.compat` (decision compat-locks)

A message other programs already speak is marked `@compat.locked`; its shape is compared at compile time with the
table recorded for it in a committed `compat.lock` (TOML, one table per type, one line per field in wire order):

```charmi
@compat.locked(@embed_file("compat.lock"))
pub const Handshake = struct {
    @wire.field(.Varint) pub version: i32,
    @wire.field(.Str, max = 255) pub host: []u8,
    pub port: u16,
}
```

```toml
[wire.Handshake]
version = "i32 Varint"
host = "[]u8 Str max=255"
port = "u16"
```

- **When it is checked.**  Wherever std.wire derives the type's codec (`encode`, `decode`, `read`, dispatch).
- **Compatible:** renaming a field in place (std.wire carries no names); appending a `@wire.since(v)` `?T` field.
- **A compile error at the field** (C011 with the fix as `help`): retyping a field or changing any of its wire
  annotations (`@wire.field` kind and parameters, `since`, `until`, `present_if`, `bits`, `sized_by`, `counted_by`,
  `tagged_by`), changing a nested struct or enum it holds (their fields, variants, discriminants and `@wire.when`
  tags are part of the shape), moving it, appending a field every message must carry (also a `present_if` one:
  strict on purpose); removing one is reported at the type.  Each `help` gives the compatible alternative and the
  lock line that accepts the break.
- **The first lock.**  Create an empty `compat.lock` beside the source; a locked type with no table is an error
  whose `help` is the table to paste.  A table no type uses is not reported yet (rung 2).
- **`name =`** names the table (`@compat.locked(@embed_file("compat.lock"), name = "mc-handshake")`) when the type's
  own name should stay free to change.  `wire.compat_shape(T)` is the shape the lock records.

Later rungs (decision compat-locks): rpc and db surfaces, `[compat]` in `charmi.toml` locking every wire type of a
package, `charmc compat update`, semver from the public API, and locks of deployed revisions.

## Remote calls: `std.rpc` (D-3397, slices R1, P1, A1)

A service is declared once, as a struct of function types; the server's dispatcher, the typed client call, the wire envelope and the access policy are derived from it by comptime reflection (as `std.wire` derives codecs).  R1 ships the in-process transport (every call is still encoded to bytes and decoded: the codec, limits and policy are exercised exactly as a network would); P1 adds the byte-stream transports (TCP, unix sockets) under a pipe stack and the `Security` seam; A1 adds mTLS with a generated per-user dev CA (the default); R2 adds deadlines and cancellation; streams are a later slice of D-3397.

```
import std.rpc

pub const KvError = enum { NotFound }
pub const KvRole = enum { Reader, Writer }

pub const Kv = rpc.Service(struct {
    @rpc.requires(.Reader) @rpc.idempotent pub get: fn(key: []u8) KvError![]u8,
    @rpc.requires(.Writer) pub put: fn(key: []u8, n: u64) KvError!u64,
    @rpc.public pub ping: fn() u64,
}, KvRole)

const Store = struct {
    pub total: u64,
    pub fn get(self: &Store, auth: rpc.Auth(KvRole, .Reader), key: []u8) KvError![]u8 { .. }
    pub fn put(self: &mut Store, auth: rpc.Auth(KvRole, .Writer), key: []u8, n: u64) KvError!u64 { .. }
    pub fn ping(self: &Store) u64 { 7 }
}

var server = rpc.serve(&env, Kv.bind(&mut store))?          // `bind` checks `Store` against `Kv` at compile time
var kv = rpc.local(&mut server)                             // in-process; or rpc.local(&mut server, opts): who the peer is
defer kv.deinit()                                           // `kv` is an `rpc.Client(Kv)`, as `rpc.dial` returns
let total = kv.put("a", 5)?                                 // one method per service method
match kv.get("zz") { Err(KvCallError.App(KvError.NotFound)) => .., .. }
```

- **Declaring.**  Methods are `pub` fields (a field that is not `pub` is invisible to reflection; a service with none is a compile error saying so).  Name the parameters (`get: fn(key: []u8) ..`): the names appear in the bind-check messages, never on the wire.  `rpc.Service(S)` has no roles (an authenticated peer calls anything; `rpc.PeerRole` is the implicit role); `rpc.Service(S, KvRole)` takes the role enum.  Any number of parameters.  Byte strings are `[]u8` on the wire (bounded by `MAX_FRAME`); other parameters and results use their `std.wire` form.
- **List results.**  A method may return a list: `list: fn(tag: []u8) NoteError![]Note`.  The handler returns a plain `[]Note`, or, when its items view memory it cannot keep (a database row), pushes each into an `rpc.SeqBuilder(Note)` it owns and returns `found.seq()`.  The caller gets `rpc.Seq(Note)`, a validated view of the reply (no allocation; `for n in notes.list("home")?.iter()`, `.len()`), valid until the next call.  A list parameter is a compile error at the method (a request decodes in place).
- **Policy, secure by default.**  With roles, every method needs `@rpc.requires(.Writer)` (an unknown variant is an error at the `.Writer` token, listing the roles) or `@rpc.public`; a method with neither is a compile error naming it, with both spellings in the help.  `@rpc.requires` on a service without roles is an error too.  The interceptor runs, in this order, identity (an anonymous peer reaches only public methods: `Unauthenticated`), role (`PermissionDenied(role)`), then decodes the body, then calls the handler.
- **Roles on the network.**  A certificate says who a peer is (`Peer.name`, its SPIFFE id); the server says what it may do: `server.run(&mut lis, grants)` / `accept_one(&mut lis, grants)` take `[]rpc.Grant(Role)` (`rpc.Grant(KvRole) { peer: "spiffe://corp/ci", roles: &[KvRole.Reader] }`; `rpc.ANY_PEER` matches every authenticated peer, after the named grants).  With none, a network peer holds no role (only `@rpc.public` methods answer it, and a service without roles needs none).  `examples/notes` serves a read-only peer this way.
- **`rpc.Auth(Role, level)` is the proof of the check.**  A handler of a `@rpc.requires` method takes it as its first parameter after `self` (the bind check says so when it is missing); the role is part of the type, and only the interceptor can make one, so a helper demanding `rpc.Auth(KvRole, .Writer)` cannot be called from a `.Reader` handler (`T001` naming both) and a handler cannot be reached on an unchecked path.  `auth.peer()` is the `rpc.Peer` (no public constructor: only a transport makes one).
- **Errors.**  `kv.get(..)` returns `rpc.CallError(Role, E)!T`: `App(E)` is the service's own error enum (it crosses the wire as itself), `Transport(rpc.Error)` (too large, malformed, a wire error), `Unauthenticated`, `PermissionDenied(Role)`, `NoSuchMethod`.  Every variant lifts with `?` through `@from`; a method that returns no error enum has a `CallError` without `App`, so one function can `?` calls of different methods.
- **Test identities.**  `rpc.local`'s in-process peer is `rpc.ClientOptions(KvRole) { identity: rpc.TestIdentity(KvRole) { name, roles }, anonymous: false }`; the default is an authenticated peer `local` with no role, which is enough for a service without roles.  `ServerOptions { listen, security, max_frame, limits }`.
- **Network transports (P1).**  A connection is a byte stream (`net.TcpStream`, `net.UnixStream`) under a pipe stack: today the framing layer (4-byte big-endian length, `max_frame` enforced from the prefix before the body is read), with a sealing `Security`'s layers below it from A1 (mTLS) and N1 (Noise).  `listen:` is a string: `"local"` (default, in-process), `"127.0.0.1:7000"` / `"[::1]:0"` (an IP literal) or `"unix:/run/kv.sock"`; anything else is `Error.BadAddress`.
  ```
  var lis = rpc.listen(env, rpc.ServerOptions { listen: "unix:/run/kv.sock", security: Some(rpc.insecure_plaintext()) })?
  defer lis.close()                                   // a unix socket's file is removed
  var server = rpc.serve(env, Kv.bind(&mut store), opts)?
  server.run(&mut lis)?                               // or `accept_one(&mut lis)`: one connection to its end
  var kv = rpc.dial(env, Kv, "unix:/run/kv.sock", rpc.ClientOptions(KvRole) { security: Some(rpc.insecure_plaintext()) })?
  defer kv.deinit()                                   // the same `rpc.Client(Kv)` as `rpc.local` gives
  ```
  **One client type.**  `rpc.Client(Svc)` is keyed by the service; the transport is chosen where it is made (`rpc.local(&mut server)` in-process, `rpc.dial(env, Kv, address)?` over a connection), so a function taking `kv: &mut rpc.Client(Kv)` runs unchanged against both, and a test against `rpc.local` covers what the network client sends.  It is linear: `deinit` closes the connection, if any.
  `lis.local_addr()` gives the TCP address (the port of `"127.0.0.1:0"`).  A bad connection (an oversized frame, a reset) ends that connection only: `accept_one` returns its error, `run` drops it and accepts the next.  Connections are served one at a time (the handlers borrow the store mutably); concurrency comes with the stream slices.
- **The hobby rung: mTLS with a generated dev CA (A1).**  On a network address the default `security:` is `rpc.mtls()`: TLS 1.3 only (aws-lc), no 0-RTT, ALPN `charmi-rpc/1` both ways, a client certificate required and verified.  With no files it uses the **per-user dev CA**: on first use std makes a P-256 CA at `$XDG_CONFIG_HOME/charmi/rpc/dev-ca.{key,pem}` (else `$HOME/.config/...`; directory 0700, key 0600, written to an `O_EXCL` temporary, fsync'ed and published with `link(2)`, so two processes agree on one key) and reuses it; each `listen`/`dial` issues a 24 h leaf from it (server: `localhost`, `127.0.0.1`, `::1`; client: `spiffe://dev.local/user/<uid>`), and each side trusts only that CA, so only the same user's programs connect.  Zero configuration:
  ```
  var lis = rpc.listen(env, rpc.ServerOptions { listen: "127.0.0.1:7000" })?   // mTLS, dev CA
  defer lis.close()
  var server = rpc.serve(env, Kv.bind(&mut store), opts)?
  server.run(&mut lis)?
  // another process of the same user:
  var kv = rpc.dial(env, Kv, "127.0.0.1:7000")?
  let v = kv.get("k1")?
  ```
  The server's `Peer` is `how() == PeerHow.MutualTls(spki_digest)` (the SHA-256 of the client key's SubjectPublicKeyInfo, stable across reissued leaves), `name()` its SPIFFE id when the leaf has exactly one (`spki:<hex>` otherwise; a leaf with two SPIFFE URI SANs is refused, invariant 13).  A client the CA did not sign, or whose certificate expired, is refused during the handshake: `accept_one` returns `Error.Unauthenticated` and the client's call `CallError.Unauthenticated`.  The dev CA is development only: `listen`/`dial` with it **in a release build** is `Error.DevCa(DevCaInRelease)` unless `rpc.Mtls { allow_dev_ca_in_release: true }`, and on an address other machines reach it is `Error.NeedPeers`.  Your own PKI: `security: Some(rpc.mtls(rpc.Mtls { cert_file: Some("/etc/kv/node.pem"), key_file: Some("/etc/kv/node.key"), roots_file: Some("/etc/kv/ca.pem") }))` (all three; PEM).  `rpc.Mtls { dev_ca_dir }` moves the dev CA (tools, tests); `std.rpc.dev_ca.DevCa` opens it directly (`open(env)`, `server_identity`, `client_identity`, `roots`, `export(fs, alloc, path)`: the certificate only, never the key, for a second machine of the same user).
- **Security (invariants 1 and 9).**  Nothing is sent unsealed by default: no `security:` means `rpc.mtls()`.  `rpc.insecure_plaintext()` is for loopback and unix sockets only (`Error.PlaintextNotLoopback` on any other address, from `listen`, `serve` and `dial`, before a socket exists); its peer is `Anonymous`, so only `@rpc.public` methods answer it.  `limits: rpc.Limits { pre_auth: rpc.PreAuth { frame, handshake } }` bounds frames read while a handshake runs (`rpc.read_limit`) and the bytes a peer may send before its handshake finishes (64 KiB; more is `TooLarge`).  `max_frame` (default 1 MiB) bounds every frame in both directions; a client whose peer refuses its frame sees `Error.Closed`.
- **Deadlines and cancellation (R2).**  `rpc.Scope` is a move-safe, atomically refcounted linear scope (`defer scope.deinit()`) carrying a deadline (read on a `Clock`: `env.clock()`, or `time.manual_clock()` in a test), a cancel flag, and a `TraceContext`, nested: `Scope.timeout(clock, d)`, `Scope.new(clock)` (cancel only), `scope.with_trace(tc)`, `scope.child(Some(d))` (never later than its parent; cancelled with it; inherits trace), `scope.cancel()` (any thread), `remaining()`, `is_cancelled()`, `is_expired()`, `is_done()`, `check()` (`Err(Cancelled | DeadlineExceeded)`), `sleep(d)` (until `d` or the deadline, then `check`).  Moving or `deinit`ing a `Scope` after `set_scope(scope.ctx())` or `child(...)` never dangles.  A client call runs in `kv.set_scope(scope.ctx())` (`clear_scope()` to go back); with none it inherits the active ambient handler scope (if any), else `ClientOptions.timeout` (default 30 s, `None` for no deadline), which bounds the wait for the reply as a scope's deadline does.  `serve`/`serve_in`/`dial`/`dial_with`/`local` all accept an injected `clock` (`local` inherits `server.clock` by default).  The call carries what its scope has left (`Call.deadline_ns`, relative: no clock agreement between machines); a scope already done fails the call before anything is sent.  Over a network transport (plaintext or mTLS), cancelling or expiring a client `Scope` mid-call sends `Cancel { id }` on the wire; the server's connection watcher cancels the running handler's child scope on receipt, and subsequent calls on the connection skip any stale cancelled reply.  **In a handler**, `auth.ctx()` borrows `&rpc.CallCtx` (`remaining`, `is_cancelled`, `is_done`, `check`, `sleep`, `cancel`, `trace`, `clone()`): long handlers poll `is_done()` between steps; a call that finishes past its deadline, or cancelled meanwhile, answers `DeadlineExceeded` / `Cancelled` instead of its result.  Errors: `CallError.DeadlineExceeded`, `CallError.Cancelled`.
- **Observability (O1).**  Every `Call` envelope carries a W3C `rpc.TraceContext` (`trace_id`, `span_id`, `parent_span_id`, `flags`, `to_traceparent`/`parse_traceparent`, `from_seed`, `new_root`, `child`).  Server handlers automatically install their call scope as the thread's ambient context, so outbound `rpc.Client` calls inherit `TraceContext` (deriving a child span) and deadline/cancel with **zero handler code** (even handlers without `auth`); `rpc.current_trace()` reads it anywhere in the handler.  `rpc.Observer` (`on_start(&CallStart)` / `on_end(&CallEnd)`) is the pluggable seam on both `ServerOptions.observer` and `ClientOptions.observer` (`rpc.observer(&mut my_obs)`); `rpc.MetricsObserver` bridges any `std.metrics.Registry`.  Hobby defaults (zero config): every `Server` records inline per-method call counts, in-flight gauges, byte counters, and log-linear latency histograms (measured on its injected clock) exported via `server.prometheus_text(alloc)?` / `server.write_prometheus(w)?`, and emits one rate-limited structured error line per failed call (`ServerOptions.log_errors`, `error_log`, `error_rate_per_sec`, `error_rate_burst`).
- **Metrics and structured logging (`std.metrics`, `std.log`).**  `std.metrics` provides thread-safe `Counter`, `Gauge`, `Histogram` (`DEFAULT_LATENCY_BUCKETS` or custom bounds), and `Registry` with Prometheus 0.0.4 text exposition (`write_prometheus`/`to_prometheus`); a label set matches in any order, and reusing a name as another kind is `MetricError.KindMismatch`.  `std.log` provides structured key/value `Logger` (`Logfmt` and `Json`), typed `log.kv("method", "get")` / struct `emit`/`info`/`warn`/`err`, and injected-clock `RateLimiter`.  Passing any `NO_FORMAT` secret type (`crypto.Secret(N)`, `PrivateKey`, `SecretBytes`, `rpc.Bearer`, or a struct carrying one) to `std.log` is a compile error (`C011`) with `help` pointing to `log.redact(&val)` / `log.redacted()` (`[REDACTED]`); values under a key containing a credential word (`authorization`, `password`, `secret`, `token`, `api_key`, `cookie`, etc., case-insensitive: `user_password`, `X-Auth-Token`) are also redacted by default, and a logfmt key cannot forge a field (`=`, spaces and quotes become `_`).
- **Health.**  `rpc.Health` (`check() HealthStatus`, open to any caller) served from an `rpc.HealthState`; serve it beside your service.
- **Envelope.**  `Call { id, method, deadline_ns, trace, body }`, `Reply { id, status: Ok | Err | Fault, body }`, `Fault { code, role }`, `Cancel { id }` are ordinary `std.wire` structs (`rpc.Call` etc.).
- **Lifetimes.**  The in-process server borrows the store mutably, so one client talks to it at a time and the store is not readable while the server lives; a byte string in a call's result is a view of the client's reply frame, valid until the next call on that client (copy it to keep it).  `kv.name(..)` is a method family generated from the service (a typo, count or type is an error at the call).

## Stream pipelines: `std.pipe` (phase 11y)

A connection is a stack of layers, lowest first: **byte layers** (a stream cipher) transform the byte stream,
**one framer** cuts it into frames, **frame layers** (compression, a checksum, an AEAD record) transform whole
frames.  Declare the stack once, as a struct whose `pub` fields are the layers; reading and writing both come from
it (decisions D-1840..D-1845):

```
import std.collections.List
import std.io
import std.pipe
import std.wire
import std.wire.*

const MC = Protocol { endian: .Big, varint: VarKind.LEB_LENIENT, bools: .Strict, prefix: .Varint, max_len: 32767 }
const FRAME = Framing { prefix: .Varint, max_bytes: Some(3), min: 1, max: 2097151 }

const Io = pipe.Stack(struct {
    pub cipher: pipe.Switch(Xor),           // byte level, off until enabled
    pub framing: pipe.Framed(MC, FRAME),    // the framer: std.wire's Framing
})

var link = Io.init(alloc)                     // each layer's `init()`; `Io.with(alloc, ..)` for layers with arguments
defer link.deinit()
link.write_frame("hello")?                    // encoded by every layer into `link.output()`
link.flush_to(dyn io.Writer(&mut conn))?      // or take `link.output()` and `link.consume_output(n)`
loop {
    match link.read_frame(dyn io.Reader(&mut conn))? {   // fills from the reader until a frame is whole
        Some(frame) => handle(frame),
        None => break,                                   // the end of the stream between frames
    }
}
```

Every `pipe` example below elides the `main`; in a program it is this once (an `Env`, a `dyn io.Writer` over its stdout,
and `env.finish()` after the work so the output is flushed), and text is written with `fmt(..).write_to(w)?`:

```
pub fn main(env: Env) !void {
    var stdout = env.stdout()
    let r = run(dyn io.Writer(&mut stdout))      // run(w) holds the stacks; `?` inside it, the error comes back here
    env.finish()
    r
}
fn run(w: dyn io.Writer) !void {
    var link = Io.init(heap.page())
    defer link.deinit()
    link.write_frame("hi")?
    fmt("{} bytes out\n", link.output().len).write_to(w)?
    Ok()
}
```

`link.feed(bytes)?` and `link.next()?` are the same without a reader (tests, datagrams, your own event loop): `next`
returns the next whole frame, decoded by every layer, or None when more input is needed.  At the end of such input,
`link.finish()?` reports a frame cut short ("framing: the stream ends inside frame 1"); `a.drain_to(&mut b)?`
moves `a`'s output into `b`'s read-ahead (two stacks in one process; `b` may be a different stack type: a Client and a
Server with different layers link up).  A frame is a view that lives until the next call on the stack, so an echo or relay
copies it before writing (`write_frame(f)` straight from `next` is B001: the frame borrows the stack that `write_frame`
needs mutably):

```
var copy = List(u8).init(heap.page())
defer copy.deinit()
while true {
    let f = link.next()? ?? break
    copy.clear()
    copy.extend_from_slice(f)?       // the copy is the caller's, the frame is the stack's
    link.write_frame(copy.as_slice())?
}
```

(tests/run/pipe_link_roles).

**Messages.**  Put `pub codec: pipe.Codec(MC)` last and read and write std.wire packets instead of frames:
`link.write(Login, &Login { name: "steve" })?` encodes one packet (or a dispatch enum value) as one frame, and
`link.read(In)?` decodes the next frame into your dispatch enum (`Some(In.Login(l))`; None while no whole frame has
arrived; strings are views of the frame, valid until the next call).  The protocol version is `link.cx`
(`wire.Ctx.LATEST` until you set it).  A bad packet names the codec, the frame and the field: "codec: frame 2:
`Chat.text`: length 40 bytes exceeds max 32 bytes (at byte 1)".

**Order is checked.**  `Bytes* Framer Frames* Codec`: a byte layer above the framer, a frame layer below it, two framers,
no framer, or a field that is not a layer is a compile error naming the layer by its field ("layer `rot` (`Rot`) is
a byte layer; it must come before the framer `framing`").  The fields must be `pub` (std.pipe reads them).

**Switching mid-stream.**  `pipe.Switch(L)` is off (the identity) until `link.enable(L { .. })?`, and
`link.disable(L)?` turns it off again.  Enable a cipher right after `next` returns the frame that tells you to
(Minecraft's EncryptionResponse): the stack keeps its read-ahead raw and runs byte layers only up to the end of the
frame being cut, so every byte after that frame is deciphered with the new cipher, however much was already read
from the socket.  Enabling a byte layer while a frame is partly read is `Error.NotAtBoundary` (`io.at_boundary()`
tells).  On the write side every `write_frame` is encoded completely before it returns, so a switch applies from
the next frame written.

**Other framers (D-2192).**  `pipe.Framed(proto, framing)` cuts by a length prefix; three more cut by looking at the
bytes, and each is the stack's first layer (finding a boundary needs the bytes as the transport sent them, so a byte
layer below one is a compile error):

```
const Http = pipe.Stack(struct { pub lines: pipe.Lines(8192) })               // LF or CRLF in, CRLF out
const Rec  = pipe.Stack(struct { pub rec: pipe.Delimited("\0", 4096) })       // frames end with these bytes
const Udp  = pipe.Stack(struct { pub dg: pipe.Datagrams(1200), pub codec: pipe.Codec(P) })
```

`Http(max)` cuts HTTP/1.1 messages, request or response (RFC 9112): the header block through the blank line, then a
`Content-Length` body or a `Transfer-Encoding: chunked` one through the last chunk and trailers; chunk sizes and the
declared length are checked against `max` as they arrive, a lone LF or CR in the head, a bad length, `Transfer-Encoding`
next to `Content-Length` or a coding other than `chunked` is `Malformed`, and each line of a chunked body is parsed once
however the bytes arrive.  `WebSocket(max)` also refuses a header RFC 6455 forbids (a length not in its shortest form, a
fragmented or long control frame) before the payload.  Parsing the cut message stays with the caller.
`Lines(max)` and `Delimited(delim, max)` end a frame at the terminator (a `\r` before a `\n` is not part of a
line), refuse a frame over `max` before it is buffered whole (`Error.Layer`, `TooLarge`), and refuse to write a body that
contains the terminator (`Reject.Delimiter`: the reader would cut it in two).  `Datagrams(max)` is for a transport that
keeps message boundaries (UDP, a queue): `link.feed_datagram(bytes)?` takes one datagram as one frame,
`link.next_datagram()` hands the next encoded one out (a view until the next call); `drain_to` moves them one by one.
The layers above (frame layers, `Codec`) are the same over every framer, so one message layer serves a datagram
transport and a 2-byte length prefix (tests/run/pipe_datagram).  A framer of your own declares `SCAN = true` (std/pipe.charmi "scanning framers"):

```
pub const Mqtt = struct {                              // MQTT: a type byte, a varint length, then that many bytes
    pub const LEVEL: pipe.Level = .Framer
    pub const NAME: []u8 = "mqtt"                      // names the stack's errors ("mqtt: frame 0: ..")
    pub const SCAN: bool = true
    pub const DGRAM: bool = false                      // true: one frame per datagram (see Datagrams)
    pub const TERMINATOR: []u8 = ""                    // bytes written after a body (Lines: "\r\n")
    pub const PROTO: Protocol = P                      // read only for the codec; `Framed` also uses it for the prefix
    pub const FRAMING: Framing = Framing { prefix: .Varint, max_bytes: Some(5), min: 0, max: 4096 }  // only `max` is read
    pub const PREFIX_MAX: usize = 5                    // the most bytes of framing around a body (the read-ahead's headroom)
    pub fn init() Self { Self {} }

    // `data` is everything not yet cut; `limit` the frame size cap (FRAMING.max, or what limit_reads lowered it to);
    // `skip` how many bytes of `data` an earlier call already scanned without finding a frame (resume there: a slow
    // trickle must not rescan the front each time); `work` is a counter for tests (add the bytes you looked at); `resume` is two words
    // the framer keeps for the frame it has not finished (`pipe.Http` remembers how far into a chunked body it parsed;
    // zeroed when a frame is cut; ignore it when `skip` is enough).
    pub fn scan(data: []u8, limit: usize, skip: usize, work: &mut u64, resume: &mut pipe.Resume) pipe.Reject!?pipe.Found {
        if data.len < 2 { return Ok(None) }                // None: not enough bytes yet
        var len: usize = 0
        // ... decode the varint at data[1..] into `len`, return Ok(None) if it is cut ...
        let total = used +% len                            // header bytes + body
        if total > limit {                                 // refuse from the header, before the bytes arrive
            return Err(pipe.Reject.TooLarge(pipe.Limit { value: total as u64, max: limit as u64 }))
        }
        if data.len < total { return Ok(None) }
        Ok(Some(pipe.Found { head: 0, body: total, tail: 0 }))
    }
    // Checks a body about to be written (a frame you cannot frame: it holds the terminator, it is over `limit`).
    pub fn check(body: []u8, limit: usize) pipe.Reject!void { Ok() }
}
```

`Found { head, body, tail }` says where the frame is in `data`: `head` bytes of framing to skip, then `body` bytes of
frame (what `next` returns after the frame layers), then `tail` bytes of framing to skip.  For `Lines` that is `head: 0`,
`body: the line`, `tail: 1` or `2`.  MQTT's packet is the whole frame, type byte included (`head: 0`, `body: total`,
`tail: 0`), so the application reads the type from `f[0]` and the length is already checked; a protocol whose type
byte should not be in the body would use `head: 1`.  `Err(pipe.Reject.TooLarge(pipe.Limit { value, max }))` is the
usual refusal (printed "mqtt: frame 0: size 5003 exceeds max 4096") and ends the stream (only a framer error is final);
`Reject.malformed(n)` (`Invalid` with no expected value) is for a malformed header.  On the write side the stack calls `check(body, limit)`, writes the body,
then `TERMINATOR`: a framer whose frames carry their own header (MQTT) writes the whole packet as the body, as the
example does.  Full program: tests/run/pipe_scan_mqtt (byte-by-byte delivery, an oversize packet).

**Text protocols and messages.**  `pipe.Codec` decodes std.wire packets, which are binary, so a text protocol has no
codec: a `Lines` or `Delimited` stack gives the application each line's bytes from `link.next()` and it parses them by hand
(split on spaces, `std.str.parse`; RESP's `*2`, `$3`, `GET` are lines), and writes with `link.write_frame(text)` (the
terminator is added; a body that holds it is `Reject.Delimiter`).  Message layers (`Translate`, `Tap`, your own) need a codec
and are a compile error without one ("the stack has no `pipe.Codec`").  `Lines + Codec` is the other case: a line is one frame
whose bytes the codec decodes as a packet, for a protocol whose packets are text-safe (a hex or base64 body, say); it does not
parse "GET key" into a struct.  A binary protocol in a stack with `Framed` or a scanning framer plus `Codec` gets messages.

**Upgrading (D-2192).**  A protocol that changes framing mid-stream (HTTP to WebSocket, a text handshake to binary
frames) ends one stack and starts another: after the last frame of the old protocol, `old.upgrade_to(New, &mut new)?`
moves the bytes the transport already delivered but `old` has not cut (the first frames of the new protocol often come
in the same read as the request that asked for it) and the output not yet sent (the `101` response) into `new`, in
order, and empties `old`.  `NotAtBoundary` while a byte layer has already decoded part of the next frame.

```
let head = lines.next()? ?? return Ok()            // "UPGRADE binary"
lines.write_frame("OK")?                           // goes out first, from `bin.output()`
lines.upgrade_to(Binary, &mut bin)?                // `bin` reads the rest, whole or half a frame in
```

**Bounds.**  The framer's `max` bounds a frame and is checked as soon as the prefix is complete; the read-ahead
never holds more than one maximal frame, its prefix and one read (`Io.BUFFER_MAX`): `feed` past it is
`Error.Buffered`.  No layer allocates per frame in steady state: the stack reuses one read-ahead, one frame buffer
and one output buffer.  A protocol that accepts only small frames until a login lowers the cap while it runs:
`io.limit_bodies(max)` refuses, from the head, a body the header declares over `max` (`Http`: its `Content-Length`; `Resume.body_max`).
`io.limit_reads(2048)` (a value over the framer's `max` is clamped to it, so `FRAME.max` lifts the cap again); a longer frame
is refused from its prefix with the framer's usual error, as examples/minecraft does for its handshake, status and
login states.

**Errors** end the stream: after a framer error `next` returns the same error again; close the connection.
They name the layer and the frame: "framing: frame 0: `frame`: length 0 is under min 1 (at byte 0)", "sum:
frame 1: invalid value 209", "framing: the stream ends inside frame 1 (4 bytes of it read)", "xor: cannot switch
inside frame 0: switch between frames, after `next` returns one".  `e.fault()` gives the `Fault` (`layer()`,
`frame`, `why`: a `Reject`).

**Writing a layer.**  A layer is a type with `pub const LEVEL: pipe.Level` and `pub const NAME: []u8`, and the
methods of its level; std's layers are written the same way.  Give it `pub fn init() Self` if `Stack.init` should
build it.

```
// A byte layer: a stream transform, in place (both directions).
pub const Xor = struct {
    pub const LEVEL: pipe.Level = .Bytes
    pub const NAME: []u8 = "xor"
    pub key: u8,

    pub fn decode_in_place(self: &mut Self, buf: []mut u8) pipe.Reject!void {
        for k in 0..buf.len {
            buf[k] = buf[k] ^ self.key
            self.key = self.key +% 1
        }
        Ok()
    }

    pub fn encode_in_place(self: &mut Self, buf: []mut u8) pipe.Reject!void { self.decode_in_place(buf) }
}

// A frame layer: rewrites the frame (a List(u8) the stack reuses); a `pipe.Reject` names what is wrong.
pub const Sum = struct {
    pub const LEVEL: pipe.Level = .Frames
    pub const NAME: []u8 = "sum"

    pub fn init() Sum { Sum {} }

    pub fn encode(self: &mut Self, frame: &mut List(u8)) pipe.Reject!void {
        let s = sum(frame.as_slice())
        frame.push(s)?
        Ok()
    }

    pub fn decode(self: &mut Self, frame: &mut List(u8)) pipe.Reject!void {
        let got = frame.pop() ?? return Err(pipe.Reject.malformed(-1))
        if got != sum(frame.as_slice()) { return Err(pipe.Reject.invalid(got as u64, sum(frame.as_slice()) as u64)) }
        Ok()
    }
}
```

`pipe.Pass(.Bytes)` / `pipe.Pass(.Frames)` is the identity layer (a placeholder).  The framer is `pipe.Framed(proto, framing)` (a length prefix), or one of the framers that look at the bytes (below); a type of
your own declaring `.Framer` is a compile error unless it is a scanning framer (`SCAN = true`, below).  `link.flush_to(w)` that fails part-way keeps exactly the unsent bytes in `link.output()`.

**Compression.**  `pipe.Zlib { threshold, inflate_max }` (`level` defaults to `COMPRESS_LEVEL`; `.at(level)` or `level:` picks it) is Minecraft's per-frame format as a frame layer: a frame
of at least `threshold` bytes is written as `[data length: VarInt][zlib stream]`, a smaller one as `[0][bytes]`.
Reading refuses a declared size under `threshold` ("zlib: frame 1: size 5 is below the minimum 16") or over
`inflate_max` ("size 9000 exceeds max 4096", before inflating), inflates at most the declared size, and rejects a
stream that inflates to more ("the data inflates past its limit") or to less ("size 50, expected 100"): a zlib bomb
costs at most `inflate_max` bytes.  There is no default `inflate_max`; `Stack.init` cannot make a bare `pipe.Zlib`
(a compile error saying so): build the stack with `Io.with(alloc, layers)`, or put `pub z: pipe.Switch(pipe.Zlib)` in
it and `link.enable(pipe.Zlib { threshold: 256, inflate_max: 8 * MiB })?` when the protocol says so.
`pipe.Deflate { inflate_max }` is raw DEFLATE per frame (permessage-deflate): the same bound, a bomb stops at
`inflate_max` + 1.  Both compress at zlib's fast level 1 and allocate a decoder per compressed frame (a kept decoder
needs linear layers: unit 4).

**Checksums.**  `pipe.Crc32` is a frame layer (`LEVEL = .Frames`, `init()`) that appends a 4-byte big-endian
CRC-32/ISO-HDLC trailer (`std.hash.crc32`) on write and verifies and strips it on read (under 4 bytes is `TooSmall`;
a bad checksum is `Invalid`).

**Message layers.**  After the codec, any number of message layers see each message as the type the application
reads or writes (`link.read(In)` / `link.write(P, &p)`; a write sees a copy): `pipe.Translate(E).new(on_read,
on_write)` rewrites the messages of type `E` (two `fn(&mut E) pipe.Reject!void`; other types pass), `pipe.Tap(S)` shows each message as debug
text to a sink `S` (`pub fn line(self: &mut S, dir: []u8, n: u64, text: []u8) void`; `Tap(S).to(sink)`, or `init()`
with `S.init()`), and a layer of your own declares `LEVEL = .Messages`, a `NAME` and
`decode` / `encode(self: &mut Self, comptime M: type, m: &mut M) pipe.Reject!void`.  A refusal is `Error.Layer`
naming the layer and the frame ("quota: frame 4: size 3 exceeds max 2") and the stream reads on.  A layer sees the type the
application asks for: with `link.read(In)` (the dispatch enum) a `Translate(Chat)` or an `if M == Chat` never fires,
use `Translate(In)` and `match` inside.  `decode` is generic, so test the type with `comptime if M == In { .. }` (a plain
`if` is checked for every `M`: T014).  Strings are views of the frame: rewrite by assigning a new slice
(`c.text = "[redacted]"`), not by writing into it.  Tap sinks and counters are plain copyable values (no `List`, no
`dyn`, no stdout): read them from `link.reading.tap.sink` (messages read) and `link.writing.tap.sink` (written).
Print a `TapStderr` sink (`pub tap: pipe.Tap(pipe.TapStderr)`) to see every message on standard error.
`Reject` is `TooLarge(Limit { value, max })`, `TooSmall(Floor { value, min })`, `Mismatch(Expect { value, expected })`,
`Invalid(Expect { value, expected })` (`Reject.invalid(got, want)`, `Reject.malformed(n)`), `Inflate(e)`, `Wire(e)`, `OutOfMemory`.  Only a framer error is final; a refusal by a frame or
message layer consumes its frame and the stream reads on.  Enabling a `Switch` applies to both directions.  Print an
`Error` with `fmt("{}", e)`: a `main` that returns it prints only the variant; `e.kind()` is a short name for logs and close
codes (`Reject.name()` for a layer's refusal: "too-large", "invalid", "auth-failed"; "stream-end", "buffered", "io", ..).
The stream ending inside a frame is `Error.StreamEnd`.  Transports: `link.send_to(w)` writes the output and keeps the offset
across a failing `w` (`link.unsent()` bytes remain; call it again: the encoded frames, and a cipher that has advanced past
them, stay consistent), `flush_to(w)` is `send_to` then `w.flush()`; `link.spare()` hands out the read-ahead's free tail to read
into directly and `link.commit(n)` keeps the `n` bytes that arrived (no copy, for a transport that parks between reads).  With no frame layer
a written packet is encoded straight into the output; with some, into the frame buffer they transform.  Offsets in
framer errors count stream bytes, not the buffer's.  `Secret.expose`, `ct.eq`, `Aes128Cfb8` constructors, `Aead.init`, and `Aead.open` / `open_in_place` carry `@audited` so `charmc audit std` lists them.

**Encryption** (`import std.pipe.cipher`, D-1891; a module of its own; its ciphers are std's own, D-3044, so it builds
for WASI too).  Its layers hold an expanded key per direction, so they are linear: put them in a
`pipe.Switch` and switch them on with `link.enable_key(T, key)?`, which takes a `crypto.Secret` (consumed: the stack
wipes it once both directions are made, so one key is not enabled twice by accident).

```
const Io = pipe.Stack(struct {
    pub crypt: pipe.Switch(cipher.Aes128Cfb8),                     // Minecraft: key = IV = the shared secret
    pub framing: pipe.Framed(MC, FRAME),
    pub zip: pipe.Switch(pipe.Zlib),
})
link.enable_key(cipher.Aes128Cfb8, crypto.Secret(16).take(&mut shared))?   // right after the frame that says so

const Server = pipe.Stack(struct {
    pub framing: pipe.Framed(P, F),
    pub seal: pipe.Switch(cipher.ChaCha20Poly1305(.Server)),       // AEAD records; the peer declares `.Client`
    pub zip: pipe.Switch(pipe.Zlib),                               // above the seal: compress, then encrypt
})
link.enable_key(cipher.ChaCha20Poly1305(.Server), key)?            // key: crypto.Secret(32)
```

`cipher.Aes128Cfb8` is a byte layer (unauthenticated: for protocols that mandate it).  `cipher.ChaCha20Poly1305(role)`
and `cipher.Aes256Gcm(role)` are frame layers: each frame is `[ciphertext][16-byte tag]` (`cipher.TAG_LEN`), sealed
under the next nonce of its direction, a 4-byte direction prefix (client to server, server to client: the `role`) and a
64-bit counter.  Nonces are owned by the layer: never passed in, never reused, never wrapped (frame 2^64 - 1 is
`Reject.NonceExhausted`).  A frame that was altered, replayed, reordered, dropped, or sealed by a side with the wrong
role or key is `Reject.AuthFailed` ("chacha20-poly1305: frame 3: authentication failed: the frame was altered,
replayed or reordered, or not sealed with this key (or both ends declare the same role)"), its bytes wiped; unlike other frame layers, every later frame is
refused too, so a frame cannot be deleted by corrupting it.  A frame under 16 bytes is `TooSmall`.  `link.enable(T, x)`
with a linear `T` is a compile error pointing at `enable_key`; a linear layer outside a `Switch` is one too.
`enable_key` of a layer that is already on is `Error.AlreadyOn` (a new key would restart the nonces): `disable` it
first, on purpose.  The end of the stream is not authenticated (a peer or attacker can cut it at a frame boundary):
a protocol that needs it sends its own close message.  Key sizes: `cipher.Aes128Cfb8.KEY` is `Secret(16)`, the AEADs' `Secret(32)`; from network input,
`crypto.Secret(16).take_slice(bytes) ?? return Err(..)`.  A key both sides of one process use is `defer key.deinit()`
plus `key.duplicate()` per use.

A byte layer's `decode_in_place` / `encode_in_place` return `pipe.Reject!void` (a cipher backend can fail); a linear
byte layer also gives `peek_in_place(buf)` (decode without advancing: the framer reads a prefix through it), and every
keyed layer gives `KEY` (its key type), `reading(&key)` / `writing(&key)` and `deinit`.

**Key exchange and rekeying** (`std.pipe.cipher`, over std.crypto's X25519 and HKDF).  `cipher.Handshake(T)` keys
the AEAD layer `T`: each side sends its `hello()` (32 bytes) as a frame, and `finish(peer_hello)` gives the key,
HKDF-SHA-256 of the X25519 shared secret over both hellos (client first, by `T`'s role).  `finish` consumes the
handshake (its secret is wiped; a second use is a use-after-move error); a hello that is not 32 bytes is `Mismatch`, a
small-order point `AuthFailed`.  The exchange is not authenticated by itself: sign the hellos (`auth.Signed`) or check
the peer's key out of band.

```
var hs = cipher.Handshake(Seal).start(&env)?
link.write_frame(&hs.hello())?
// .. `peer`: the peer's hello, the next frame read ..
link.enable_key(Seal, hs.finish(peer)?)?
```

`cipher.Rekeyed(algo, role, cipher.Rekey { frames: N, bytes: M })` is AEAD records that retire their key after `N`
frames or `M` body bytes, or on demand with `link.rekey(Seal)?` (from the next frame written).  The last frame under a
key says so in a flag byte inside the sealed record (the rekey message, authenticated); both ends then ratchet that
direction's key (`HKDF-SHA-256(key, "charmi pipe rekey " || direction)`), wipe the old one and restart the counter.
Nonce reuse is impossible by construction: a key seals at most `N` frames (`N` below 2^64 - 1, so the counter never
wraps), the ratchet is one-way, and a reader refuses a frame past a bound that does not end its key (`invalid value 0,
expected 1`).  Both bounds are required: a zero bound is a compile error.  `link.rekey(T)` of a layer without `rekey`
is a compile error too.

```
const Seal = cipher.Rekeyed(.ChaCha20Poly1305, .Client, cipher.Rekey { frames: 1 << 20, bytes: 1 << 30 })
pub seal: pipe.Switch(Seal),
link.enable_key(Seal, key)?
link.rekey(Seal)?                       // now: the next frame is the last under this key
```

**Integrity** (`import std.pipe.auth`, over std.crypto).  `auth.Hash(algo)` is a byte layer that hashes what passes
it, one hasher per direction: `link.reading.sum.digest()` is the digest of every byte read so far (below the framer:
the transport's bytes, so both ends agree on the transcript).  `auth.Mac(algo, role)` puts an HMAC tag after each
frame (`TAG_LEN` bytes); `auth.Signed(S, role)` puts a signature (`SIG_LEN` bytes; `S` is `sign.Ed25519`,
`sign.ecdsa.EcdsaP256` or `EcdsaP384`).  Both cover the frame's direction and counter, as the AEADs' nonces do, so a
frame altered, replayed, reordered, dropped or reflected back to its sender is `Reject.AuthFailed`, never reaches the
layer above, and every later frame is refused too; a verified frame `n` proves frames `0..n` arrived whole and in
order.  Tags are compared in constant time.  `Mac` is keyed like the AEADs (`enable_key`, a `Secret(32)`); `Signed`
signs with your key pair and verifies with the peer's public key, so it goes on with `enable_each`.  Outside a
`pipe.Switch` either is a compile error naming the fix.

```
const Sig = auth.Signed(sign.Ed25519, .Client)
const Io = pipe.Stack(struct {
    pub sum: auth.Hash(.Sha256),
    pub framing: pipe.Framed(P, F),
    pub mac: pipe.Switch(auth.Mac(.Sha256, .Client)),
    pub sig: pipe.Switch(Sig),
})
link.enable_key(auth.Mac(.Sha256, .Client), key)?                  // key: crypto.Secret(32)
link.enable_each(Sig, Sig.verifying(server_public), Sig.signing(my_pair))?
let transcript = link.reading.sum.digest()
```

## Command lines: `std.cli` (phase 11u, D-1800..D-1812)

A program's options are a plain struct; `cli.parse` reads them from the command line, prints `--help`, and reports
errors in the user's terms.  It returns a `cli.Parsed(T)`: linear, `deinit` frees what the options hold (a list's slice, the `--config` text), read it with `.get()`, a borrow of the `Parsed` (a view read from it cannot outlive `deinit`); options that hold none are `cli.parse(T, &env).into_plain()` (a compile error otherwise).  `@cli.arg(..)` (the struct `std.cli.arg`, an annotation, D-1760) adds what the field's name
and type cannot say:

```charmi
import std.cli

pub const Level = enum { Debug, Info, Warn }

@cli.arg("A small web server.")
const Config = struct {
    @cli.arg("Port to listen on", short = 'p', default = "8080", env = "PORT") pub port: Range(u16, 1, 65536),
    @cli.arg("Directory to serve", positional) pub root: []u8,
    @cli.arg("Log level", default = "info") pub level: Level,
    @cli.arg("Print every request", short = 'v') pub verbose: bool,
    @cli.arg("Seconds before an idle connection closes", value_name = "SECS") pub idle_timeout: ?u32,
}

pub fn main(env: Env) !void {
    defer env.finish()
    let cfg = cli.parse(Config, &env).into_plain()   // `--help` prints the help and exits 0; an error exits 2
    if cfg.root.len == 0 { cli.fail(Config, &env, "`--root` is empty") }
    ..
}
```

A value whose type cannot say what is valid is checked after `parse`; `cli.fail(T, &env, why)` rejects it the
way `parse` rejects its own (`error: WHY`, the usage line and the `--help` hint on stderr, exit 2).

* **Options.**  Each field is `--field-name` (`_` in the field is `-` on the command line; both are accepted).
  `bool` is a switch: `--verbose`, `--no-verbose`, `--verbose=false`.  Integers, `Range`s, `f32` / `f64`, `[]u8`,
  `time.Duration` (`90s`, `5m`, `1h30m`, `250ms`: numbers with units d, h, m, s, ms, us or µs, ns, summed) and
  payload-free enums take a value: `--port 80`, `--port=80`, `-p 80`, `-p80`; an enum by its variant name in kebab
  case, any case (`--level warn`, `DryRun` is `dry-run`).  `--` ends the options.  The last occurrence wins, except
  for lists and counts (below).  Short switches bundle: `-vx` is `-v -x`, and the last letter may take a value
  (`-vp 80`, `-vp80`); an unknown letter says which (`error: unknown option `-q` in `-vq``).
* **Lists** (backlog 39, 41): a field `[]T` of any value type above (`[]u8` itself is text, one value) collects every
  value, in order, and is empty when none is given.  As an option it may be repeated (`--tag a --tag b`, `-t a -t
  b`); with `env` or `default` and no flag it holds that one value.  As a positional it takes the rest of the
  positional words (operands), and must be the last positional:

  ```charmi
  @cli.arg("Run client operations in order")
  const Client = struct {
      @cli.arg("Cluster ports", positional) pub ports: []u8,
      @cli.arg("Operations: `put K V`, `get K`", positional) pub ops: [][]u8,   // client 7001,7002 put a 1 get a
      @cli.arg("Extra header", short = 'H') pub header: [][]u8,               // -H a -H b
      @cli.arg("Retry delays") pub retry: []time.Duration,                     // --retry 1s --retry 5s
  }
  ```
  The help shows `[ops]...` in the usage, `<ops>...` under Arguments and `--header <HEADER>...  [repeatable]`;
  zsh completion marks a list option repeatable (`'*--header'`) and completes operands as files.  Options may come
  between operands (`client 7001 put a -v 1`); after `--` every word is an operand (`client 7001 -- get -1`).  A second
  positional list, a positional after one, or a positional list beside a subcommand is C011 at the field, saying
  which.  The slice is allocated on the process allocator and lives as long as the program (its words are views
  of argv, as above).
* **Counts**: `@cli.arg(count)` on an integer field counts a repeated switch: `-vvv`, `-v -v -v` and `--verbose
  --verbose --verbose` are all 3; 0 when not given.  `count` on a field that is not an integer is C011, pointing at a
  list `[]T` to collect values instead.

  ```charmi
  @cli.arg("More output (repeat for more)", count, short = 'v') pub verbose: u8,   // -vv: 2
  ```
* **Help text**: a field's `///` doc comment, or `@cli.arg("..")`'s text, which wins over it.  An enum option whose variants have `///` docs lists them under the text, one `- debug: Verbose output`
  row per variant (D-3073); without variant docs the help ends `[possible values: debug, info]`.
* **`@cli.arg` parts** (all optional; one unnamed argument is the help text): `short = 'p'`, `long = "name"`,
  `env = "VAR"`, `default = "8080"` (written as on the command line, parsed like it; a default that does not read is C011 at the field, D-3071), `missing = "default"` (the value of an option given
  bare, as the last word or before another option: argparse's `nargs="?"`; `--next` is `--next default`, `--next cur` and `--next=cur` give a value; the help
  shows `--next [<NEXT>]`; a single-valued option only, else C011; std-gaps-2), `value_name = "N"` (the help's
  `<N>`), `positional` (positional, in field order; a bare name among the arguments is a `bool` part set to true, so `positional` means the same, D-3074), `flatten = true` with an optional `prefix = "log"` (a
  library's option group, below), `subcommand = true` (below), `count` (above).  `@cli.arg("..")` on the struct type is the program's (or
  subcommand's) description in `--help`.
* **Where a value comes from**: the command line, then `env`, then `default`, then `None` for a `?T` and `false` for
  a `bool`; a field with none of these is required (`error: `<root>` is required`).
* **Subcommands** are an enum whose variants carry each command's struct; the caller matches it exhaustively.  For
  global options beside them, a struct with `@cli.arg(subcommand = true) pub cmd: Command`:

  ```charmi
  @cli.arg("Serve a directory") const Serve = struct { @cli.arg("Port", short = 'p', default = "8080") pub port: u16 }
  @cli.arg("Convert a file") const Convert = struct { @cli.arg("Input", positional) pub input: []u8 }
  const Command = enum { Serve(Serve), Convert(Convert), Status }

  match cli.parse(Command, &env).into_plain() {
      .Serve(s) => serve(s.port),
      .Convert(c) => convert(c.input),
      .Status => status(),
  }
  ```
  `tool serve --help` prints `Serve`'s help; an error prints the usage line of the command it is in.  Global
  options go before the command word (`tool -v serve`); after it they are an error that says so.  A command is
  required unless the field is optional: `@cli.arg(subcommand) pub cmd: ?Command` is `None` when no command word is
  given (backlog 40), and the usage shows `[COMMAND]`:

  ```charmi
  const Opts = struct {
      @cli.arg(subcommand) pub cmd: ?Command,
  }

  let parsed = cli.parse(Opts, &env)   // `Client` has a list: `parsed` owns it
  defer parsed.deinit()
  match parsed.get().cmd {
      None => simulate(),          // `raft_kv` alone
      Some(.Serve(s)) => serve(s),
      Some(.Client(c)) => client(c),
  }
  ```
* **Library option groups, without globals.**  A library exports a struct of its options (`pub const LogFlags =
  struct { .. }`); a program composes it with `@cli.arg(flatten = true, prefix = "log") pub log: log.LogFlags` and passes
  `cfg.log` to the library.  Its options are `--log-level`, .. (without `prefix`, `--level`), listed under the group's
  own heading in `--help` (the group type's `@cli.arg("..")` text, else its name).  Groups nest.
* **Qualified names** (D-1808): every option also answers to `--<struct>.<option>`, the declaring struct's name as
  reflection gives it (`--LogFlags.level`, `--mylib.log.Flags.level` for a library's) plus its long name, whatever
  `prefix` its group has, `_` or `-` alike (`--LogFlags.log_file`); a switch's negation is `--LogFlags.no-verbose`.
  `--help` heads each group's options with it, except for a struct flattened twice under two prefixes, whose qualified
  names are one spelling for two options: its headings name the prefix (`Log (as `--a-<option>`)`), and an
  ambiguous `--Log.verbose` suggests `--a-verbose` or `--b-verbose`.  A `long` name or `prefix` holds only letters,
  digits, `-` and `_` (C011 otherwise: `.` belongs to qualified names, and `:` or spaces break completion scripts).
* **Names are never picked silently**: when two option groups declare one name, the bare name is ambiguous: a W003
  warning at the `cli.parse` call names both qualified spellings, and on the command line `--verbose` is "error:
  `--verbose` is ambiguous: did you mean `--Config.verbose` or `--LogFlags.verbose`?" while each qualified spelling
  works.  Two options no spelling tells apart (two fields of one struct with one name, a switch `x` and a field
  `no_x`, whose `--no-x` is the switch's, one group flattened twice without a `prefix`) and one short form twice are
  C011 at compile time, naming the option.  `--help` and `-h` are
  the built-in help: a field named `help` or with `short = 'h'` is C011 too.  A field type `cli.parse` cannot read
  (a struct that is not flattened, `?[]T`, ..) is C011 naming `Struct.field: Type` and the supported types.
* **Errors** are values: `cli.try_parse(T, &argv, alloc)` with `argv: cli.Argv` (`words: [][]u8`, `words[0]` the program's
  name; `env: [][]u8` of `NAME=value` entries) returns `cli.Error!cli.Parsed(T)`.  `e.kind` is a `cli.Kind` (`Help`, `Unknown`, `MissingValue`,
  `Required`, `BadValue`, `UnknownCommand`, `MissingCommand`, `Unexpected`, `PrintConfig`, `Ambiguous`, `OutOfMemory`), `e.write_to(w)` prints one line in the
  user's terms, `e.exit_code()` is 0 for `Help`, else 2:

  ```charmi
  import std.cli.Argv

  let argv = Argv { words: &["srv", "--port", "70000", "site"], env: &[] }
  match cli.try_parse(Config, &argv, env.allocator()) {
      Ok(cfg) => { defer cfg.deinit(); run(cfg.get()) },
      Err(e) => e.write_to(dyn io.Writer(&mut out))?,   // `Kind.Help`: call `cli.write_help` instead
  }
  ```
  ```
  error: unknown option `--prot` (did you mean `--port`?)
  error: `--port 70000`: must be 1..65535
  error: `--level loud`: must be one of: debug, info, warn
  error: unknown command `serv` (did you mean `serve`?); commands: serve, convert, status
  ```
* `cli.write_help(T, prog, w)` and `cli.write_usage(T, prog, w)` write the help and the usage line;
  `cli.write_completions(T, prog, cli.Shell.Fish, w)` (also `.Bash`, `.Zsh`) a completion script: options with their
  help, short forms and enum values, subcommands (nested ones too) and their options, and `--no-x` for a switch that is on by default (D-3075); a program name that needs it is quoted (D-3072).  A program offers it as it likes, e.g. a
  `Completions(CompletionsArgs)` command whose struct has `@cli.arg(positional) pub shell: cli.Shell`.
  `cli.write_man(T, prog, w)` writes a troff man page (section 1: NAME, SYNOPSIS, OPTIONS by group, COMMANDS).
* A duration that is well formed but longer than `time.Duration` holds (`99999999999999999999d`) says so (D-3070).
* Small print: a `Range(T, lo, hi)` excludes `hi` (`Range(u16, 1, 65536)` is `1..65535` in messages); a word
  starting with `-` is an option (a negative positional number needs `--` first; an option's value may be `-5`);
  `bool` values are `true`/`false`/`1`/`0`/`yes`/`no`; an empty value is an error except for text.
* Values borrow the argument words: a `[]u8` field is a view of argv (alive for the whole program) or of the
  `Argv` given to `try_parse`.  Only a list's slice is allocated (above).
* **Sizes, paths and your own value types** (D-1811): `cli.ByteSize` reads `512`, `64k`, `2MiB`, `10MB` (a letter or
  `KiB` spelling is a power of 1024, `kB` / `MB` with a `B` and no `i` a power of 1000, case is ignored; `.bytes` is a
  `u64`), `cli.Path` any non-empty text (`.text`).  A struct or enum with `pub fn cli_parse(text: []u8) ?Self` is a
  value type too; `pub const CLI_EXPECTED: []u8` is what an error says ("must be a colour: red, green, blue or
  #rrggbb"; default "is not a valid `Color`") and `pub const CLI_VALUE_NAME: []u8` the help's `<COLOR>`.
* **Config files and `--print-config`** (D-1811): `@cli.arg(config = true)` on the program's struct adds `--config FILE`
  (TOML, read by `cli.parse`) and `--print-config`.  Layering is flag > env > config file > default.  Keys are the
  option as written without its dashes (`port`, `log-file` for `--log-file`); `[table]` headers and dotted keys work
  through `std.toml` (`toml.get(text, "log.level")`), which reads scalars only (bare words, numbers, quoted strings
  without escape translation; no arrays or inline tables).  `--print-config` prints `port = 9000  (env PORT)`,
  `level = debug  (config)`, `name = unset  (not set)` and exits 0.  Without `parse`: `cli.try_with_config(T, &argv, alloc)`
  with `argv: cli.ConfigArgv` (`words`, `env`, `config` text) and `cli.write_config(T, &argv, w)`.  `--config` and `--print-config` belong to the program's struct and go before a subcommand's word (after it: an
  error saying so); `--print-config` lists the program's options, not the chosen subcommand's, marks a value that does
  not read with `[invalid: ..]`, and a subcommand's option reads the same flat key as a
  top-level one (`[table]` keys for groups and commands are not read).  An unreadable
  file is "error: cannot read the config file `x`", status 2.
* **`parse_all`** (D-1812): `@cli.arg("..", all = true)` on a struct makes each field of a group type an option group
  without `@cli.arg(flatten = true)`; `cli.parse_all(App, &env)` is `parse` for it.  The groups are listed as fields: Charmi
  has no whole-program reflection to find every library's `Flags`, and a list in `App` is explicit.
* A list option in `--print-config` is `tag = [a, b]  (flag)`, a count `verbose = 2  (flag)`.

## Portability (phase 6h)

std is one API on its three targets: x86-64 Linux, aarch64 Linux and aarch64
macOS (11 or later).  `std.fs`, `std.io`, `std.process`, `std.time`, `std.net`,
`std.event`, `std.thread`, `std.sync` and `std.crypto.random` keep every path and
signature; what differs per OS lives in std's private OS layer (std.sys and its
`linux` / `macos` modules) and is chosen at compile time from `--target` (else
the host).  The differences a program can notice:

* Errno numbers differ (`IoError.Os(n)` holds the OS's own number); match on
  `e.kind()` (`ErrorKind`), which is the same everywhere.
* `File.sync` on macOS is `F_FULLFSYNC` (data on the medium, not in the drive's
  cache): slower and stronger than Linux's `fsync`.
* `File.lock` and its relatives are `flock(2)` on Linux and macOS (advisory,
  per open file: two opens of one file in one process are two owners); a
  target whose C library has no `flock` (WASI) gives `Os(ENOSYS)`.
* `std.event` on macOS (kqueue) reports a handle that is both readable and
  writable as two events, updates a handle registered twice instead of failing
  with `EEXIST`, and reports a `Waker`'s wake-up once (`reset` has nothing to do).
* Page sizes differ (4 KiB, up to 64 KiB, 16 KiB): thread stacks are rounded up
  to them.
* aws-lc (`std.crypto`) is vendored and linked statically on every target; no system libcrypto or `--link-arg` is needed.

Per-OS code of your own is `match target.os` or `comptime if target.is_macos()`
(std.target, `is_linux` / `is_macos` / `is_windows`, `is_static`, `macos_min`): only the
branch the target takes is compiled and checked, so a resource leaked on one
OS's path is an error when building for that OS.  To build for a Mac from
Linux, link through `zig cc`; a Linux target is always static (LLVM-libc), so it needs no sysroot:

```
CC="zig cc -target aarch64-macos" charmc build app.charmi --target aarch64-apple-darwin
charmc build app.charmi --target aarch64-linux   # static (LLVM-libc), below
charmc test std --target aarch64-apple-darwin --no-run   # build std's tests for macOS, run nothing
```

macOS builds are checked here at the IR, object and link level and against the
SDK's headers, but have not yet run on a Mac: `tools/target_smoke.sh` runs the
test corpus, the examples and std's tests natively (decisions D-386).

## Static builds (phase 7d)

`charmc build --static` (or `[build] static = true`, or `--target
x86_64-unknown-linux-llvm`) makes a static executable linked against
LLVM-libc built in full-build mode -- the only static libc charmc supports: there is no
musl target and `--static` never means static glibc.  It is for x86-64 and
AArch64 Linux; macOS has no static executables (D012).  `tools/llvm_libc_build.py`
builds LLVM-libc once into the cache (`$XDG_CACHE_HOME/charmc/llvm-libc`; about
two minutes, `uv run`, no sudo); `--llvm-libc DIR`, `[build] llvm-libc` or
`$CHARMI_LLVM_LIBC` name another install.  `tools/awslc_build.py` builds the aws-lc
`libcrypto.a` that `std.crypto` links (below).  A release charmc embeds all of these for every target and extracts the
ones a build needs into that cache on first use (decision embed-vendored), so it needs no
builder, clang or network.  `std.target.is_static()` is a compile-time
`bool` (`comptime if target.is_static()` folds).

A static executable is a static-PIE (phase 7f, decisions D-501..D-506): position
independent, with no program interpreter and no shared library, so the kernel loads
it at a random address (ASLR) and an entry charmc adds applies its relocations before
LLVM-libc's start-up; its RELRO segment is made read-only before `main`.  `--no-pie`
(or `[build] pie = false`) makes the non-PIE executable at a fixed address instead.  A
`--link-arg` object that is not position-independent fails the link (rebuild it with
`-fPIE`, or use `--no-pie`), and so does one that needs an `ifunc` (D012).  The
AArch64 tests run under qemu-user, which chooses the load address itself: ASLR is
checked on x86-64 natively; std has no `is_pie()` (nothing depends on it).

Static builds call the C library as dynamic builds do: std has no static-only
code paths.  std calls the C and POSIX interfaces first -- POSIX `stat` / `fstat`,
`posix_spawnp`, `pthread_cond_*`, `clock_gettime` -- and a Linux extension only where it
makes a descriptor close-on-exec atomically (`pipe2`, `accept4`, `SOCK_CLOEXEC`) or is
the event loop's backend (epoll, `eventfd`); it makes no raw system call (decisions
D-458).  The LLVM-libc that `tools/llvm_libc_build.py` builds is a pinned commit of LLVM's
main branch (decisions D-500) with the patch series `third_party/patches/llvm-libc/` (D-456, D-458;
its README gives each patch's standard and upstream readiness), which adds what main still
lacks: `stat` on x86-64 (a configuration fix), `clock_nanosleep`, `posix_spawnp` with
`posix_spawnattr_*` and POSIX.1-2024's `posix_spawn_file_actions_addchdir` (a failed
`execve`, `chdir` or file action is an `Err` of the spawn), and `getaddrinfo` /
`freeaddrinfo`.  What differs between C libraries is
read from the target's C headers by the compiler, never written in std (D-457, D-458):
`errno` is the function `<errno.h>` expands it to (`__llvm_libc_errno` here,
`__errno_location` with glibc, `__error` on macOS); the `addchdir` file action is the
standard one where `<spawn.h>` declares it, else `_np` (glibc, macOS); `struct stat`'s
offsets come from compiling a probe against the headers.  The start-up maps the main
thread's stack itself on every target (a guard page below it), so the `@recursive`
limit is exact everywhere.  So files, pipes, sockets,
`std.event` (epoll, `eventfd`), threads and fibers, `std.process`, `std.time`,
`std.math`, `net.resolve`, the hashes and all of `std.crypto` (`aes`, `random`,
`ct`) have the same API and results as in the dynamic build.  What differs:

* **Name resolution has no NSS.** LLVM-libc's `getaddrinfo` (patch 0013, musl's
  model) handles numeric addresses (the `inet_aton` forms and IPv6 with a numeric
  scope), `/etc/hosts`, `localhost` names without a hosts file, then DNS over UDP to
  the `nameserver`s of `/etc/resolv.conf` (none: 127.0.0.1) with its `search` /
  `domain` list and `options ndots: timeout: attempts:`; no `nsswitch.conf`, mDNS or
  LDAP, no TCP fallback (a truncated answer keeps the addresses that fit), no RFC 6724
  sorting (the results come in the order found) and `AI_ADDRCONFIG` is ignored.
* **aws-lc is built from source for LLVM-libc.**  A distribution's `libcrypto.a` is built for glibc, so
  `tools/awslc_build.py` compiles aws-lc (pinned, sha256-checked) against the LLVM-libc entry's headers into
  `awslc-<version>-<arch>-<recipe>` in the cache; charmc links it into a program that imports `std.awslc` or
  `std.crypto` or has an `@link("crypto")`.  Only `libcrypto` is built.  A missing entry is D012 with the build command
  (it needs cmake, ninja and, once, the network).
* C code linked in (`--link-arg`) sees LLVM-libc, not glibc: its headers are `<install>/include`, and
  `fflush(NULL)` crashes there (flush the stream itself).
* A C function the program declares that LLVM-libc lacks (`dlopen`, `gethostbyname`) is
  D012 at compile time, naming the declaration, not a linker error.  `@link("dl")` and
  `@link("ssl")` are refused the same way; a user's own `extern` against `@link("crypto")` is
  checked against the aws-lc entry's `libcrypto.a`; objects given with `--link-arg` are
  linked as they are and their undefined symbols are checked too.  An aws-lc directory of another architecture,
  or a damaged `libcrypto.a`, is a D012 naming it (D-460).

### C's `malloc` in static builds (phase 7g, decisions D-507..D-513)

Since phase 7h `env.allocator()` itself is the C library's `malloc` (unless
`--leak-check`), so it is served by whatever `--c-malloc` chooses; `heap.page()`,
`Arena`, `FixedBuffer` and explicit `Gpa`s map pages themselves.  C code calls it too:
LLVM-libc's own internals (stdio's buffers, `opendir`, `strdup`, `getaddrinfo`,
`posix_spawn` file actions, `atexit`, the scanf and asprintf families) and every C
library linked in (`libcrypto` for `std.crypto`, `@link`, `--link-arg` objects,
bindgen'd libraries).  `--c-malloc` chooses what serves them:

* `scudo` (the default; also `[build] c-malloc = "scudo"`): LLVM-libc's Scudo, which
  `libc.a` contains (its malloc family is one member, `wrappers_c.cpp.o`, all weak).  A
  build with this value is byte-for-byte the build without the option.
* `charmi`: std.heap.cexport, which the compiler adds to the program, defines the whole
  family in the program's object -- `malloc free calloc realloc reallocarray
  aligned_alloc posix_memalign memalign valloc pvalloc malloc_usable_size free_sized
  free_aligned_sized`, and `mallopt` (0), `mallinfo` / `mallinfo2` (zero), `malloc_info` /
  `malloc_iterate` (-1), `malloc_disable` / `malloc_enable` (hold / release the lock) and
  Scudo's `malloc_set_*` (no-ops) -- so the linker never takes Scudo (a static hello is
  75 KB instead of 785 KB).  The blocks come from std.heap.cmalloc: std's correctness
  allocator, the Gpa (16 B..256 KiB classes in slabs, an empty slab given back unless it is
  its heap's one kept empty slab of the class; larger or over-aligned blocks mapped alone
  with a cache of 32 freed mappings, a 64-byte header with a magic, freed blocks
  poisoned) over its own zero-initialised state, so C blocks are counted apart
  (`env.c_alloc_stats()`) and a bad C pointer cannot reach Charmi's heap.  It is a
  debugging mode (D-523): Scudo stays the default.  Without `--leak-check`, Charmi's own
  `env.allocator()` blocks go through `malloc` too and so land here as well (counted
  in `c_alloc_stats()`).  Static builds only: a dynamic build keeps the platform's
  `malloc`, and `charmi` there is D014.

What the functions do (as Scudo, except where marked):

| Call | Result |
| --- | --- |
| `malloc(n)` | a 16-aligned block (64-aligned in fact); `malloc(0)` a distinct non-NULL block |
| `malloc(SIZE_MAX)`, no memory | NULL, `errno = ENOMEM` (never a trap, abort or message) |
| `calloc(n, m)` | `n * m` zero bytes; NULL / `ENOMEM` when the product overflows |
| `realloc(NULL, n)` / `realloc(p, 0)` | `malloc(n)` / frees `p`, NULL |
| `realloc(p, n)` | in place while the size class has room, else moves (copies the smaller size); NULL / `ENOMEM` leaves `p` intact |
| `reallocarray(p, n, m)` | `realloc(p, n * m)`, `ENOMEM` on overflow |
| `aligned_alloc(a, n)`, `memalign` | `a` a power of two, else NULL / `EINVAL`; **any size** (Scudo wants a multiple of `a`; glibc does not) |
| `posix_memalign(&r, a, n)` | 0; `EINVAL` (not a power of two or of `sizeof(void *)`) or `ENOMEM` returned, `r` untouched, `errno` unchanged |
| `valloc(n)` / `pvalloc(n)` | page-aligned (`pvalloc` rounds up to whole pages) |
| `malloc_usable_size(p)` | the size asked (0 for NULL) |
| `free(NULL)` | nothing |
| `free(p)` twice, or a pointer this heap does not own | counted in `c_alloc_stats().bad_frees`, ignored (best effort: the header's magic is read; a block whose slab was given back to the OS faults, D-2901) |

**Threads.** Every call takes the lock of one of 16 heaps (a thread's own, chosen round
robin at its first call; a block is freed into the heap it came from; a waiter parks
through std.sys's parking lot, `pthread_mutex` / `pthread_cond`, which allocate
nothing), so calls from any thread -- C's own, OpenSSL's, LLVM-libc's TSS destructors
at thread exit -- are safe, and the first call from any thread at any time works (no
set-up).  An exported entry needs at most 7.7 KB of stack (the compiler's bound).
On the 8-thread mixed stress test it is about Scudo's speed since wave 21 (D-2900: the
classes up to 256 KiB cut its system calls from 12,832 to 225 at 20,000 rounds; it
was 0.8 s against 0.07 s, 2.8 s with 7g's single lock).  **Not async-signal-safe**: a
signal handler that calls `malloc` while the interrupted code holds the lock deadlocks
(true of `malloc` in every C library).  **fork**: atfork handlers (registered at the
first allocation) take every lock before a `fork` and release them in both processes,
so a child of a multi-threaded process can call `malloc` before `exec` (D-2905).

**Leaks.** `--leak-check` checks the process allocator (then the correctness allocator) only; `--leak-check=all` (`[build]
leak_check = "all"`, needs `charmi`) also fails with `error: N C allocations (B bytes)
still live at exit` when C blocks are live once `main` returned.  C libraries keep
process-lifetime state on purpose: OpenSSL's tables are live at that point (7,353
blocks, 485 KB in a crypto program), so `=all` is for programs whose C code frees
everything.

A C input that defines `malloc` itself collides with the export: the link fails (D002,
help: drop the C definition or use `--c-malloc=scudo`).  With `scudo` such a definition
wins over Scudo's weak one, as before.

## Collections and formatting conveniences (phase 11s)

Keys hash part by part with no code of yours: tuples (`Map((u32, u32), V)`), payload-free enums, arrays, and structs
whose fields are all `pub` keys and fill the struct (no private field, no padding: order fields widest first, or
use a tuple).  Floats are not keys; the C011 names the part that is not (`element 1 of (u32, f64)`), and its help
says how to fix that part.  Enums with payloads and structs with private fields implement
`collections.Hashable` (D-1781).

`List` sorts: `sort()` (integers, `bool`, `Range`, `[]u8` bytewise, tuples part by part, `Ordered`), `sort_by(fn (a,
b) { .. })`, `sort_by_key(fn (x) { key })` (stable), and `sort_by_ctx(&ctx, fn (c, a, b) { .. })` when the
comparison reads other state; the `unstable` forms allocate nothing.  `sort_by` and `sort_by_key` take closures that may
capture (D-3031); `sort_by_ctx` passes shared state as the context.

```charmi
recs.sort_by_key(fn (r) { r.id })?
ids.sort_by_ctx(&scores, fn (s, a, b) { s.of(*a) > s.of(*b) })?
var out = List(u8).init(a)
fmt("{:<col$}|{:>8}\n", name, total).append_to_bytes(&mut out)?   // `col: usize` in scope
let shown = meta.tag_name(Shape, &shape)                           // "Circle"
```

`fmt(..).append_to_bytes(&mut list)` appends to a `List(u8)` (one growth; unchanged on `Err`); a width `name$` is a
run-time `usize` variable of the caller (`{:0w$x}`, `{:^w$}`), a non-`usize` one is C011 with the fix (D-1784,
D-1785).

## Everyday helpers (lane ergo-scan-2)

Small conveniences for the cases every program meets (decision ergo-scan-2):

| Module | Helper | Replaces |
|---|---|---|
| `collections` | `xs.contains(&x)`, `xs.first_mut()`, `xs.last_mut()`, `xs.reverse()` on `List` | a `find` closure; `get_mut(len - 1)`; a swap loop |
| `collections` | `m.get_or(&k, default)` on `Map` (a copyable `V`) | `*(m.get(&k) ?? &0)` |
| `str` | `s.rsplit_once(sep)`, `s.parse_f64()` on `Str` and `String`; `split`, `split_at`, `slice`, `char_indices`, `nth_char`, `is_ascii` on `String` | `str.parse_f64(s.as_bytes())`; `t.as_str().split(..)` |
| `str` | `b.len()`, `b.is_empty()` on `StrBuf(N)` | `b.as_str().len()` |
| `sync` | `ch.is_empty()` on `Channel(T)` | `ch.len() == 0` |
| `fs` | `fs.exists(path)` | `fs.stat(path).is_ok()` |
| `time` | `d.as_secs()`, `d.as_millis()`, `d.as_micros()` (`u64`, saturating), `d.as_secs_f64()` on `Duration` | `d.secs()`; `d.as_millis().truncate(u64)`; splitting `secs` by hand |
| `str` | `s.split_str(", ")`, `s.replace(alloc, a, b)`, `s.to_ascii_lower(alloc)`, `s.to_ascii_upper(alloc)` on `Str` (`String` forwarders take no allocator) | a `find` loop; a byte loop with `ascii.to_lower` |
| `str` | `String.push_char` returns `CharError!void`; `push_bytes` and `from_utf8` return `TextError!..` | an inferred `!void` |
| `fs` | `fs.read_file(alloc, path)` (allocator first), `fs.read_dir(path)` | `read_file(path, alloc)`; `Dir.open(fs, path)` |
| `process` | `env.spawner().status(alloc, &cmd)`; `env.spawner().output(alloc, &cmd)` (an `Output`: `status`, `stdout`, `stderr` lists, both pipes read together; decision for-try) | `spawn` then `wait`; piping, reading and closing each stream by hand |
| `fs` | `for try e in &mut dir` over `fs.read_dir(path)` (any `next` returning `E!?X`; decision for-try) | `loop { match d.next()? { Some(e) => .., None => break } }` |
| `math` | `sqrt`, `floor`, `ceil`, `round`, `trunc` (from `math.float`); `wrapping_abs(T, x)`, `saturating_abs(T, x)`; `clamp_to(T, x, lo, hi)` with run-time bounds | `math.float.sqrt`; `math.abs(T, x) ?? ..` |
| `json` | `json.parse(alloc, text)` (options: `json.parse_with(alloc, text, opts)`) | `json.parse(alloc, text, json.ParseOptions.default())` |

```charmi
let seen = counts.get_or(&word, 0)
if names.contains(&name) { return }
let secs = elapsed.as_secs_f64()
let (dir, file) = path.rsplit_once("/") ?? (".", path)
let level = math.clamp_to(i32, wanted, min_level, max_level)
```
