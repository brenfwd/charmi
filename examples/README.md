# Charmi examples

Small, complete programs that compile with today's `charmi0` (Checkpoint 1 + Phase 2 slices 2a–2f + Phases 2.1, 2.2 and 2.3 + Phase 3a range analysis + Phase 3b indexing and `Range` types + Phase 3c inferred error sets + Phase 3d recursion and stack bounds + Phase 4a the comptime interpreter + Phase 4b generics + Phase 4c reflection, `comptime if` / `comptime for`, `@compile_error` and `@This` + Phase 4d `@embed_file` + Phase 4e `Tokens`, `Ast(K)` and `quote` + Phase 4f macro calls, splicing and hygiene + Phase 4g interfaces with static dispatch + Phase 4h `dyn I` views + Phase 4i's revisions: `@embed_file` confined to the package, untaken `comptime if` branches name-resolved, P006 / P007 over what runs at run time + Phase 5a `test` blocks, `std.testing` and `charmi0 test` + Phase 5b `[]mut T`, `std.mem`, `std.heap` and `Box(T)` + Phase 5c `linear dyn I` and `std.io`'s interfaces + Phase 5d `std.collections`, `std.hash.fxhash` and `for` over iterators and drains). Each file ends with its exact output in an `// expect-output:` block; a file with `test` blocks also has the exact `charmi0 test` report in an `// expect-test-output:` block.

```
uv run python -m charmi0 run examples/03_linear_handle.charmi   # build + run one
uv run python examples/check.py                                 # check them all (also part of ./ci.sh)
uv run python -m charmi0 build examples/13_views.charmi -O2 -g  # optimized, with DWARF debug info
```

`check.py` builds every example at `-O0`, `-O2` and `-Os` and with `-g`; each build must print the same output. An example with `test` blocks is also run with `uv run charmi0 test FILE` at each of those builds, which must pass every test and print its `// expect-test-output:` block.

| File | Shows |
| --- | --- |
| `01_hello.charmi` | hello world; C calls live in `unsafe` blocks |
| `02_structs_methods.charmi` | structs, associated functions, `self` / `&self` / `&mut self`, auto-borrow |
| `03_linear_handle.charmi` | a linear resource the compiler forces every path to close |
| `04_tickets.charmi` | spec 9.2: linear tokens consumed exactly once, in branches and loops |
| `05_shapes.charmi` | algebraic data types: enums with payloads, exhaustive `match`, `enumerate()` |
| `06_no_panic_math.charmi` | spec 9.3 verbatim `average` (a division the range analysis proves nonzero) and `third` (an index proven by testing `xs.len`), `xs[i]` under `if i < xs.len`, a `Range(u8, 0, 10)` digit type, `checked_*`, `saturating_*`, `try_from`, `?` on `Option`, plain `+`/`*` proven by range tests |
| `07_arrays_slices.charmi` | arrays, slices, `[x] ** N`, `for` over ranges, slices, and `&mut` arrays |
| `08_defer.charmi` | `defer` on normal exit, loop iterations and early `return` |
| `09_calculator.charmi` | byte literals, a checked-arithmetic evaluator, `?` chains |
| `10_errors_linear.charmi` | spec 4.7: error paths hand linear values back inside the error |
| `11_raw_pointers.charmi` | `malloc`/`free` via FFI, `?*mut u8` unwrapped with `?? { ... return 1 }`, pointer writes in `unsafe` |
| `12_closures.charmi` | spec 3.3: `fn` values, closures with `x` / `&x` / `&mut x` captures, a linear closure called once, `map` / `map_err` |
| `13_views.charmi` | spec 4.4: view types -- a word iterator over a text, a struct of two slices returned from one parameter; spec 5.1's `opt ?? alt` (`?? ""`, `?? return None`, `?? break`) |
| `14_error_sets.charmi` | spec 5.1's inferred error sets: `!T` collects every error of three layers into `parse_setting.Error` (an explicit enum widened by `?`, `error.Name` members), matched exhaustively by name |
| `15_recursion.charmi` | spec 5.5: a recursive-descent parser marked `@recursive(max_depth = 16)`; input nested deeper returns `error.StackExhausted` instead of overflowing the stack, and the stack bound of `main` is checked after code generation |
| `16_pipelines.charmi` | spec 2's pipelines `lhs \|> rhs`: multi-stage chains with `_` as the piped value (no currying), `?` in a stage, range facts flowing through the stages (`_.min(100) \|> Ok(_ * 2)` needs no wrapping), a linear report threaded through `\|> _.add(v)` stages and closed by the last one; `06` and `14` use pipelines too |
| `17_comptime.charmi` | spec 6.1's comptime: a CRC-32 table computed by an ordinary function into a `const` (one static global), an array length from a comptime call, a comptime-only `tri(n) comptime_int` that recurses, and `ring(comptime n: usize) [n]u32` with one instance per distinct `n` |
| `18_generics.charmi` | spec 6.1-6.3 and 9.4's generics: `max(comptime T: type, a: T, b: T)` with explicit type arguments (one instance per type) and spec 9.4's "numbers only" guard, the type constructor `Pair(A, B)` (memoized, linear with a `Ticket` component, destructured through an alias), a `pub` generic that passes the linear pre-check, and a fixed-capacity `Stack(comptime T: type, comptime N: usize)` of free elements (`comptime assert_free(T)`) |
| `19_reflection.charmi` | spec 3.2's reflection: a layout dump of a struct -- field names, types, sizes and offsets -- unrolled with `comptime for f in T.fields`, `T.variants` with payload types, `T.kind_of` in a `match` (with a `comptime if T.linear` inside), `T.has(name)`, `const Self = @This()`, and spec 9.4's `max` guarded by `comptime if ... { @compile_error(..) }` |
| `20_tokens_quote.charmi` | spec 6.4's code as comptime values: `quote { ... }` with `$x` splices and a `$( pub $names: $types, )*` repetition building a record type from two slices, an `Ast(.Expr)` splice that stays one operand (`$e * 2` with `e` = `x + 1`), `parse(.Expr)` and the accessors (`as_binary()`, `children`, `kind_of`), `std.meta.lit` and the `std.meta.ast` constructors; macro functions run at compile time, so the generated code is printed through `[]u8` constants (`21` splices it into the program) |
| `21_macros.charmi` | spec 6.4's macros: `ensure({ len <= 4096 }, { error.TooLong })` spliced as statements into a `!T` function (both `{ ... }` arguments parsed as `Ast(.Expr)`), a `Tokens` DSL taking a trailing brace argument `csv() { name \| { nested \| pair } \| \{ brace \} }` with a nested group and escaped braces (`tok.escaped`), and a `swap` whose temporary is a `std.meta.gensym("tmp")` next to the caller's own `tmp` |
| `22_interfaces.charmi` | spec 3.5's interfaces with static dispatch: a `Shape` interface with an associated constant and a default `describe` built from the required `area` / `name` (a `Circle` with its own `describe`, which wins), a `Writer` whose default `write_all` loops over `write` -- satisfied by a writer into a fixed `[64]u8` buffer (4 bytes per call) and by a counting writer --, `greet(comptime W: Writer, ..)` instantiated for both, `Writer.write_all(&mut bw, "!")` called explicitly, and `comptime if T.satisfies(Writer)` choosing a branch per instance |
| `23_dyn_views.charmi` | spec 3.5's `dyn I` views: a heterogeneous `[3]dyn &Shape` (a square, a rectangle and a zero-sized dot) summed in a `for` loop, spec 3.5's `log_all(w: dyn Writer, ..)` over a fixed-buffer writer -- its own `write` and the default `write_all` reached through the function table, its `BUFFERED` constant read through the view --, and `dyn Reader(s)` upcasting a `dyn Stream`; a view is two pointers and borrows what it was made from while it lives, so nothing touches the heap |
| `24_testing.charmi` | spec 7.5's `test "name" { ... }` blocks and `std.testing`: a parser returning `!u32` tested with `expect_eq` / `expect_ok` / `expect_err`, `expect_eq` on `[]u8`, a payload-free enum, an array and a struct with its own `eq` method, `expect_some`, `?? return Err(testing.fail(".."))` for a missing value, and a linear `Ticket` consumed before the `?` that could leave the test; `charmi0 test` runs each test in its own process, while `run` / `build` ignore the tests |
| `25_heap.charmi` | spec 5.4's allocators: a `Gpa` over `std.heap.page()`, `Box(u32).new(a, 7)?` in a worker that uses `?`, a `Box(Box(u32))` freed with one `deinit()`, a linear `Ticket` boxed with `Box(Ticket).try_new` (unboxed, then redeemed), an `Arena` reused for per-iteration scratch with `reset`, a `FixedBuffer` over a stack array filled until `try_new` fails and hands the ticket back, `std.mem.copy` into a `[]mut u8`, and `gpa.deinit()` reporting no live allocations; allocation failure is always `AllocError.OutOfMemory`, a value |
| `26_linear_dyn.charmi` | spec 3.5's `linear dyn I`: boxes of three job types -- one holding a linear `Ticket` (boxed with `try_new`), a zero-sized one and one with its own `run_twice` beside the interface's default consuming method -- erased to `[3]linear dyn Job` and each consumed exactly once by a `for` loop; a boxed in-memory writer erased to `linear dyn io.WriteCloser`, written with `write_all`, lent to spec 3.5's `log_all` as `dyn io.Writer(&mut out)`, then closed on every path; each box is freed by its consuming call, through its own allocator, and the Gpa reports no live allocations |
| `27_collections.charmi` | spec 7.5's `std.collections` in Phase 9's style: a `Slab` of linear `Conn` tokens, a `Map(u32, Slab(Conn).Key)` of ids, a `Deque` of events, a `PriorityQueue` of timer ticks and a `List(u8)` log, each storing the allocator it was made with (`init(alloc)` / `with_capacity(alloc, n)`); the owner `main` creates and releases them, the worker `serve` borrows them and uses `?`; event kinds counted with `Map.entry`, ids sorted with `sort_unstable`, events with the stable `sort_by`, a list seeded with `List(u32).from_slice`; a `try_push` of a `Conn` into a tiny `FixedBuffer` hands it back, a worker's `push(x)?` of a `u32` there propagates `OutOfMemory`; containers of disposable elements are released with one `deinit()`, the connections by a drain `for` (each closed once) and a `drain_each`, then `free_empty()`; the Gpa reports no live allocations |
| `28_strings_fmt.charmi` | spec 7.5's `std.str` (phase 5e): a linear `String` built with `String.from(alloc, ..)`, `push_char` and `push_str`; `char_indices()` over `"héllo, 世界 😀"` printing byte offsets and code points; `slice` / `char_at` giving `None` off a char boundary; `parse_int` / `parse_f64` with `??`; a table printed with `fmt` widths, alignment, hex and `{:.3}`, `{:?}` of a struct, an enum and an option, all through a `dyn io.Writer`; formatting into a `StrBuf(64)` without allocating; words pushed with `words.push(String.from(words.alloc, w)?)?` and counted with `Map(String, u32).entry_str`; one deep `deinit()` per container and no live Gpa allocations |

`rejected/` holds programs the compiler must refuse, each with the expected error in its header:

| File | Error |
| --- | --- |
| `rejected/leaked_handle.charmi` | `L001`: a linear handle not closed on the error path |
| `rejected/used_twice.charmi` | `L002`: a linear ticket redeemed twice |
| `rejected/fmt_mismatch.charmi` | `C011`: `fmt("price: {:x}", .{2.5})` -- the format string is checked at compile time, and `{:x}` applies only to integers |
| `rejected/dangling_view.charmi` | `B004`: a view of a local buffer returned from the function |
| `rejected/unproven_math.charmi` | `P001` / `P002` / `P003` / `P004`: overflow, division, `MIN / -1` and shifts the range analysis cannot prove safe |
| `rejected/unproven_index.charmi` | `P005`: an index not proven in range (test it first, or use `xs.get(i)`, which is always allowed) |
| `rejected/borrow_conflict.charmi` | `B001`: reading a value while it is mutably borrowed |
| `rejected/closure_called_twice.charmi` | `L009`: a linear closure (it owns a ticket) called twice |
| `rejected/pipeline_without_placeholder.charmi` | `T033`: `x \|> double` -- a pipeline stage that never uses `_` (no currying: write `x \|> double(_)`) |
| `rejected/unbounded_recursion.charmi` | `P006`: recursion with nothing bounding its depth (mark it `@recursive(max_depth = N)` or write a loop) |
| `rejected/comptime_extern.charmi` | `C001`: a constant's evaluation reaches a call of the C function `puts` (comptime code performs no I/O; an untaken branch may hold such a call) |
| `rejected/comptime_quota.charmi` | `C002`: a comptime loop that never ends runs out of the eval quota (1,000,000 backward branches and calls) at its keyword |
| `rejected/generic_leak.charmi` | `C003`: the linear pre-check of a `pub` generic -- `keep_first(comptime T: type, a: T, b: T)` drops `b`, which would leak a linear `T` (consume it, or require a free `T` with `comptime assert_free(T)`) |
| `rejected/compile_error.charmi` | `C011`: spec 9.4's `max(Point, p, p)` stops at its `@compile_error("max needs a number")` guard -- the only error, with a note naming the instance |
| `rejected/embed_escape.charmi` | `C004`: `@embed_file("../01_hello.charmi")` leaves the file's boundary -- no `charmi.toml` lies above it, so it is in no package and the boundary is its own directory; inside a package, paths must stay inside the package directory |
| `rejected/macro_capture.charmi` | `N001`: macro hygiene -- the caller reads `sq`, a binding the macro's `quote` made, so it lives in the expansion's own context (export a name with `std.meta.ident`, or take it as an argument) |
| `rejected/unsatisfied_interface.charmi` | `C005`: `log_to(Console, ..)` requires `Console` to satisfy `Writer`, but its `write` takes `&Console` instead of `&mut Self` and it has no `flush` -- one error at the type argument, one note per member (the defaulted `write_all` may be left out) |
| `rejected/dyn_mut_through_shared.charmi` | `C007`: `bump` takes `self: &mut Self`, but `dyn Counter(&c)` is a view made from `&c` (a `dyn &Counter`), which calls only `&Self` methods -- make the view from `&mut c` |
| `rejected/box_used_after_unbox.charmi` | `L002`: a box used after `unbox()` moved its value out and freed the block |
| `rejected/arena_reset_while_borrowed.charmi` | `B002`: `arena.reset()` while an `Allocator` of the arena is still used (it would hand out memory the reset reclaims) |
| `rejected/box_new_linear.charmi` | `C011`: `Box(Ticket).new` -- `new` destroys a value it fails to store, so it exists only for disposable types; the message names `try_new`, which hands the ticket back |
| `rejected/ignored_expectation.charmi` | `L006`: `testing.expect(n > 0)` as a statement without `?` -- an expectation's error carries a linear `Failure`, so it can never be dropped silently |
| `rejected/linear_dyn_not_consumed.charmi` | `L001`: a `linear dyn Job` only borrowed (`peek`) and never consumed by one of `Job`'s `self: Self` methods -- the box would leak |
| `rejected/linear_dyn_no_consumer.charmi` | `C007`: a `linear dyn Show` of an interface with no `self: Self` method could never be consumed |
| `rejected/linear_list_clear.charmi` | `C011`: `clear()` on a `List(Ticket)` -- it would discard linear elements, so it exists only for disposable ones; `pop()` them, or `drain()` the list and `free_empty()` the marker |

`packages/` holds multi-module packages (spec 7.6), each a directory with `charmi.toml` and `src/`; `check.py` runs each one from its own directory without FILE, which builds its entry module `src/main.charmi`:

| Package | Shows |
| --- | --- |
| `packages/hello_pkg/` | module paths from directories (`greet.english`), the import forms (a module, `as`, a single item, a package's modules on demand with `.*`), `package greet` lines, `pub(package)` shared inside a package |
| `packages/embed_table/` | spec 6.1's `@embed_file`: `data/blocks.txt` beside `src/` (a table of blocks with `#` comment lines; `@embed_file("../data/blocks.txt")` is confined to the package directory, the one holding `charmi.toml`) embedded as a constant `&[N]u8`, its rows counted and parsed at compile time by a hand-written digit loop into a constant `[ROWS]Block` (names are slices of the embedded bytes), checked by a `comptime` block (a malformed row or a repeated id would be `C011`), and printed and searched at run time; `--emit-deps` lists `blocks.txt` as a build input |

```
cd examples/packages/hello_pkg && uv run --project ../../.. python -m charmi0 run
```

Printing goes through C `printf`/`puts` until `Env` and `std.io` arrive (phase 5f). Multi-file programs and imports: Phase 2d, Java-style packages and absolute imports: Phase 2.1 (see `tests/run/modules_*` and `tests/run/pkg_*`).
