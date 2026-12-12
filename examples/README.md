# Charmi examples

Small, complete programs that compile with `charmi`, in the order a newcomer meets the language: the numbered
single-file programs `01` to `52` first, then rejected programs, packages and applications.  Each numbered file starts
with a comment saying what it shows and how to run it, and ends with its exact output in an `// expect-output:` block;
a file with `test` blocks also has the exact `charmi test` report in an `// expect-test-output:` block.  Programs
from `24` on and most others start at `pub fn main(env: &Env) !void` and print through `env.stdout()`.

A project of your own starts with `charmi new`:

```
charmi new hello && cd hello && charmi run          # Hello, world!
```

```
charmi run examples/04_tickets.charmi               # build and run one
charmi build examples/13_views.charmi -O2 -g        # optimized, with DWARF debug information
charmi fmt --check examples                         # the canonical layout (docs/style.md)
uv run python examples/check.py                     # check them all
```

`charmi` is the compiler `charmc` under the language's name; `docs/bootstrap.md` says how to build it from a checkout
(`examples/check.py` finds the binary by itself, or set `$CHARMC`).

`check.py` builds every example at `-O0`, `-O2` and `-Os` and with `-g`; each build must print the same output.  With
`zig` on `PATH` it also cross-builds every example and package for `aarch64-unknown-linux-gnu` and
`aarch64-apple-darwin` (IR and link only, against stub C libraries).  An example with `test` blocks is also run with
`charmi test FILE` at each of those builds, which must pass every test and print its `// expect-test-output:` block.

## Single-file programs

Numbers 32, 34, 40 and 53 and up are not used.

| File | Shows |
| --- | --- |
| `01_hello.charmi` | hello world: `main` takes the `Env` capability and prints a checked format string |
| `02_structs_methods.charmi` | structs, associated functions, `Self` / `&Self` / `&mut Self`, auto-borrow |
| `03_linear_handle.charmi` | a linear resource the compiler forces every path to close; one `defer` closes it on every exit |
| `04_tickets.charmi` | linear tokens consumed exactly once, in branches and loops |
| `05_shapes.charmi` | enums with payloads, exhaustive `match`, nested struct patterns, `enumerate()` |
| `06_no_panic_math.charmi` | range-proven divisions and indexes, `Range` types, `checked_*`, `+%`, `saturating_*` |
| `07_arrays_slices.charmi` | arrays, slices, `[x] ** N`, `for` over ranges, slices and `&mut` arrays |
| `08_defer.charmi` | `defer` on normal exit, loop iterations and early `return` |
| `09_calculator.charmi` | byte-range `match` patterns, a checked-arithmetic evaluator, `?` on options |
| `10_errors_linear.charmi` | error paths hand linear values back inside the error |
| `11_raw_pointers.charmi` | `malloc` / `free` through FFI, `?*mut u8` unwrapped with `??`, pointer writes in `unsafe` |
| `12_closures.charmi` | `fn` values, closures with explicit captures, a linear closure called once, `map` / `map_err` |
| `13_views.charmi` | view types: a word iterator used by `for`, a struct of two slices, `opt ?? alt` |
| `14_error_sets.charmi` | inferred error sets (`!T`) over three layers, matched exhaustively by name |
| `15_recursion.charmi` | `@recursive(max_depth = N)`: deeper input returns `error.StackExhausted` |
| `16_pipelines.charmi` | `lhs \|> rhs` with `_`, `?` in a stage, `std.str.trim`, a linear report threaded through the stages |
| `17_comptime.charmi` | a CRC-32 table computed at compile time, comptime-only functions, `comptime` parameters |
| `18_generics.charmi` | `comptime T: type` generics, a type constructor `Pair(A, B)`, a fixed-capacity `Stack(T, N)` |
| `19_reflection.charmi` | `T.fields`, `T.variants`, `T.kind_of`, `T.has`, `comptime for` / `if`, `@compile_error` |
| `20_tokens_quote.charmi` | code as values: `quote`, `$x` splices, repetitions, `Ast(.Expr)`, `std.meta.ast` |
| `21_macros.charmi` | macros: statements spliced into a `!T` function, a brace-argument DSL, a hygienic `gensym` swap |
| `22_interfaces.charmi` | interfaces with static dispatch: default methods, constants, `@satisfies`, `T.satisfies` |
| `23_dyn_views.charmi` | `dyn I` views: heterogeneous arrays, default methods through the table, upcasts, no heap |
| `24_testing.charmi` | `test` blocks and `std.testing`: `expect_eq`, `expect_err`, a linear value in a test |
| `25_heap.charmi` | `Gpa`, `Box` freed by `defer`, a reset `Arena`, `FixedBuffer`, `try_init` handing a value back |
| `26_linear_dyn.charmi` | `linear dyn I`: boxed jobs consumed exactly once, a boxed writer closed on every path |
| `27_collections.charmi` | `Slab`, `Map`, `Deque`, `PriorityQueue`, `List` under `defer var`, sorting, a linear drain |
| `28_strings_fmt.charmi` | `Str`, `String`, `fmt` widths and alignment, `char_indices`, parsing, `StrBuf`, word counts |
| `29_env_io.charmi` | the `Env` capability: files, directories, a child process, `Duration`, `defer` / `errdefer` |
| `30_math_hash.charmi` | `std.math` and `std.math.float` helpers that return options, SHA-256, SHA-1, MD5, CRC-32, SipHash, a compile-time CRC-32, a signed SHA-1 hex digest |
| `31_errdefer.charmi` | `errdefer` for a file and a list owned together; a refused `try_push` handing a box back |
| `33_ffi.charmi` | `@repr(c)` structs by value, `qsort` with a Charmi comparator, field offsets, a `union` |
| `35_event_echo.charmi` | an epoll echo server on `std.event` and `std.net`: one thread, one `Poller` |
| `36_udp_dns.charmi` | `net.resolve`, UDP request and reply, a receive timeout as `WouldBlock` |
| `37_threads.charmi` | scoped threads borrowing the stack, `Atomic`, `thread.spawn`, `join` |
| `38_sync_channel.charmi` | `RwLock`, `Mutex`, a bounded channel, sealing it by dropping the last sender |
| `39_compress.charmi` | zlib and gzip with `std.compress`, a compile-time Adler-32, a streaming `Inflater` |
| `41_json.charmi` | `std.json`: read a document through views, encode and decode a struct by reflection, errors as values |
| `42_targets.charmi` | `target.os` / `target.arch` at compile time; one program for Linux and macOS |
| `43_simd.charmi` | `Vector(N, T)`, masks, `shuffle`, `std.simd`, AVX2 dispatch |
| `44_fibers.charmi` | an echo server and its clients as fibers on one thread |
| `45_static_site.charmi` | `@embed_dir`: a static file server with `ETag`s over `std.fiber` (assets in `site/`) |
| `46_echo_shutdown.charmi` | a fiber echo server that stops gracefully with `fiber.select` |
| `47_line_protocol.charmi` | a TCP line protocol: `pipe.Lines` framing, a parser, a `TokenBucket` limiter |
| `48_tree_hash.charmi` | hash every `.txt` file under a tree on scoped threads, with a `@recursive` walk |
| `49_service_config.charmi` | `std.cli`: flags, environment and config file layered over one struct; a JSON report |
| `50_postgres_wire.charmi` | `std.wire`: the PostgreSQL v3 protocol declared once, decoded and re-encoded byte-exact |
| `51_http_server.charmi` | `std.http`: routes, JSON bodies, shared state, Server-Sent Events (run with an argument) |
| `52_live_counter.charmi` | SQLite commits waking Server-Sent Event streams (run with an argument) |

`compress_data/notes.zz` is the zlib file `39_compress.charmi` embeds with `@embed_file`.

## Rejected programs

`rejected/` holds programs the compiler must refuse, each with the expected errors in its header:

| File | Error |
| --- | --- |
| `rejected/leaked_handle.charmi` | `L0001`: a linear handle not closed on the error path |
| `rejected/used_twice.charmi` | `L0101`: a linear ticket redeemed twice |
| `rejected/fmt_mismatch.charmi` | `C0005`: `fmt("price: {:x}", 2.5)`; `{:x}` applies only to integers |
| `rejected/dangling_view.charmi` | `B0102`: a view of a local buffer returned from the function |
| `rejected/unproven_math.charmi` | `P0101` for `+ - *` in `@no_trap` code only (elsewhere unproven ones trap); `P0102`-`P0104`: division, shifts |
| `rejected/unproven_index.charmi` | `P0001`: an index not proven in range (test it, or use `xs.get(i)`) |
| `rejected/borrow_conflict.charmi` | `B0001`: reading a value while it is mutably borrowed |
| `rejected/closure_called_twice.charmi` | `L0105`: a linear closure called twice |
| `rejected/pipeline_without_placeholder.charmi` | `T0105`: `x \|> double`; write `x \|> double(_)` |
| `rejected/unbounded_recursion.charmi` | `P0201`: recursion with nothing bounding its depth |
| `rejected/comptime_extern.charmi` | `C0001`: a constant's evaluation reaches a C call (comptime code does no I/O) |
| `rejected/errdefer_partial_move.charmi` | `L0202`: `errdefer close_both(a, b)` with `a` closed before the `?` |
| `rejected/errdefer_block.charmi` | `T0806`: `errdefer { .. }`; an `errdefer` takes one call, not a block |
| `rejected/generic_leak.charmi` | `L0006`: a `pub` generic that would drop a linear `T` |
| `rejected/compile_error.charmi` | `C0005`: `max(Point, p, p)` stops at its `@compile_error` guard |
| `rejected/embed_escape.charmi` | `C0201`: `@embed_file` leaving its package directory |
| `rejected/macro_capture.charmi` | `N0001`: macro hygiene: the caller cannot read a binding the macro's `quote` made |
| `rejected/satisfies_missing.charmi` | `T0301`: `@satisfies(Writer)` on a type without `flush` |
| `rejected/unsatisfied_interface.charmi` | `T0301`: a type argument that does not satisfy the interface |
| `rejected/dyn_mut_through_shared.charmi` | `T0303`: a `&mut Self` method through a `dyn` view made from `&c` |
| `rejected/box_used_after_unbox.charmi` | `L0101`: a box used after `unbox()` |
| `rejected/arena_reset_while_borrowed.charmi` | `B0002`: `arena.reset()` while an allocator of the arena is in use |
| `rejected/box_new_linear.charmi` | `C0005`: `Box(Ticket).new`; a linear value needs `try_new`, which hands it back |
| `rejected/ignored_expectation.charmi` | `L0004`: an expectation as a statement without `?` |
| `rejected/linear_dyn_not_consumed.charmi` | `L0001`: a `linear dyn` only borrowed, never consumed |
| `rejected/linear_dyn_no_consumer.charmi` | `T0303`: a `linear dyn` of an interface with no consuming method |
| `rejected/unclosed_file.charmi` | `L0001`: a `File` still open on the path of a `?` |
| `rejected/target_branch_leak.charmi` | `L0001`: a leak only in the `comptime if` branch the target takes |
| `rejected/linear_list_clear.charmi` | `C0005`: `clear()` on a `List` of linear elements |
| `rejected/packed_field_borrow.charmi` | `T0603`: a reference to a field of a `@repr(c, packed)` struct |
| `rejected/bindgen_layout.charmi` | `C0005`: a generated binding's layout assertion fails |
| `rejected/vector_checked_add.charmi` | `P0101`: `a + b` on integer vectors; write `+%` or `saturating_add` |
| `rejected/leaked_inflater.charmi` | `L0001`: an `Inflater` not released on an early return |
| `rejected/unfreed_cipher.charmi` | `L0001`: an `Aes256Gcm` not released on an early return |
| `rejected/mc_dropped_connection.charmi` | `L0001`: a linear `Connection` dropped on an error exit |
| `rejected/mc_dropped_botconn.charmi` | `L0001`: a linear `BotConn` left live on an error exit |
| `rejected/mc_send_after_disconnect.charmi` | `L0101`: a `Connection` moved into a fiber, then used again |
| `rejected/mc_view_escape.charmi` | `B0101`: a decoded view of a payload buffer sent to another thread |
| `rejected/json_recursive_type.charmi` | `C0005`: `json.encode` of a type that reaches itself; use `json.Document` |
| `rejected/json_decode_bytes_field.charmi` | `C0005`: `json.decode` into a `[]u8` or `Str` field; use a `String` |
| `rejected/json_encode_no_pub_fields.charmi` | `C0005`: `json.encode` of a struct with no `pub` fields |

## Packages

Each is a directory with `charmi.toml` and `src/` (spec 7.6); `check.py` runs it from its own directory without FILE,
which builds its entry module `src/main.charmi`.

| Package | Shows |
| --- | --- |
| `packages/hello_pkg/` | module paths from directories, the import forms, `pub(package)`, printing through a passed `Stdout` |
| `packages/embed_table/` | `@embed_file` of `data/blocks.txt`, parsed with `std.str` into a constant table at compile time |
| `packages/deps_app/` | a path dependency with its own `charmi.toml`, imported as `util.stats` |
| `packages/audit_demo/` | `charmi audit`: every `unsafe` and extern of a package against an `[audit]` policy |
| `packages/incremental/` | small modules for the build cache (generics, a macro, embedded data, a linear handle, a `test`) |

```
cd examples/packages/hello_pkg && charmi run
```

## Applications and larger programs

Each has its own README unless noted; `check.py` builds and runs them as its header describes.

| Directory | Shows |
| --- | --- |
| `cli_app/` | `doorbell`: a daemon's settings from flags, `DOORBELL_*` variables and `doorbell.toml` (`@cli.app`) |
| `dns/` | a DNS server for a static zone on `std.wire` and `std.pipe`: compressed names, UDP and TCP, a fuzz loop |
| `http/` | an HTTP/1.1 server core: a session over `std.http.parse` with hard limits, chunked bodies, keep-alive, a fuzz loop |
| `websocket/` | a WebSocket chat room on pkg/web (`web.socket`, `web.Rooms`): std.wire frames beside JSON, the close handshake |
| `protobuf/` | Protocol Buffers: a wire library and a comptime `.proto` schema macro, with a demo package |
| `orm/` | `std.db.orm`: SQL written inline and checked against plain structs at compile time, on SQLite |
| `notes/` | `notesd`, a notes service over mTLS on `std.rpc` and SQLite, its command-line client `notes`, a shared contract |
| `raft_kv/` | a replicated key-value store on Raft: a deterministic simulation, or a real cluster over TCP |
| `minecraft/` | a Minecraft Java Edition 1.21.1 server (fibers, a tick thread, Anvil world files, linear connections) and its load bots in `bot/`; [PROTOCOL.md](minecraft/PROTOCOL.md) describes the protocol it speaks |
| `web_spa/` | an installable single-page app with a live channel and generated TypeScript types, from one static binary |
| `scmjit/` | a tiny Scheme with an interpreter and an LLVM ORC JIT, and a `dlopen` written in Charmi; `build.sh` builds it |
| `site/` | the static files `45_static_site.charmi` embeds |

## Static executables

On Linux every build is a static-PIE executable (position-independent, loaded at a random address) linked against
LLVM-libc: no musl, never glibc.  `charmi build examples/01_hello.charmi -o hello` makes one; `readelf -l hello` shows
no `INTERP`.  `--no-pie` links a fixed-address executable instead.  It works on x86-64 and AArch64 Linux; macOS links
only libSystem.  LLVM-libc comes from a cache that `uv run python tools/llvm_libc_build.py` fills once (about ten
minutes, no sudo; `--llvm-libc DIR` or `[build] llvm-libc` name another install).  `std.crypto` links aws-lc's
`libcrypto.a`, built from source for that LLVM-libc by `uv run python tools/awslc_build.py` (needs `cmake` and
`ninja`).  A program that needs `getaddrinfo` or `dlopen` gets error F0202 at compile time instead of a linker error;
`docs/std/24-static-builds.md` has the details.
