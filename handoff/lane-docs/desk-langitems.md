## 10.x Compiler-known library items

A *compiler-known item* is a declaration of the standard library that the compiler calls, constructs or gives
meaning to.  This section lists every one with the contract between the two: which std declarations a program's
generated code calls, in what order, with which arguments, and what std must provide for that to work.  Items whose
whole contract is already stated elsewhere are listed by reference only:

| Item | Where |
|---|---|
| prelude names (`List`, `Map`, `Set`, `String`, `Str`, `Allocator`, `AllocError`, `IoError`, `Env`, `testing`) | 7.5 |
| `main`'s forms and its error message | 7.3 |
| iteration (`next`, `iter`, `iter_mut`, drains, `for try`), `List` indexing and accessors | 5.1, 5.3 |
| `?T`/`E!T` built-in methods (`ok_or`, `consume`, `or_dispose`, ...) | 5.1 |
| `Box`, allocation, `AllocError` propagation | 3 (Compound types), 5.4 |
| ordering, `a.cmp(b)` and `mem.Order` | 3 (Ordering) |
| release methods, `@release`, derived `deinit`, `mem.leak`, `mem.dispose`, `mem.disposable`, `meta.release_fields` | 4.6, 4.8, 4.9, 6.3 |
| format strings of `print`, `println`, `std.str.fmt`; `Format` for `main`'s and a test's error | 7.3, 7.5 |
| `std.thread`, `std.fiber`, `select` semantics, `Send`/`Sync` | 7.4 |
| `process.exit`, `process.fatal`, `process.abort`, the overflow trap | 5.2, 5.6 |
| comptime heap `std.heap.page()`, float and inflate at comptime | 6.1 |
| `std.units`, `std.hint`, `std.ct`, `std.target`, `std.arch.cpu_has` | 3 |

Each rule below ends with how it is known: `[probe NAME]` (observed on a program `NAME.charmi` built by the current
compiler), `[std doc FILE:LINE]` (stated by std), or `[impl]` (only the current implementation defines it).  A
sentence marked *(implementation-defined until now)* is one this specification adopts from the implementation.
Names `charmi:...` below are symbol names inside the executable; only those this section calls *contract* symbols
are observable by a program or tool (all others may change; see Judgements).

### 10.x.1 Program entry and start-up

1. A program with a `pub fn main` gets a C-ABI entry `main(argc: c_int, argv, envp) c_int`, the executable's only
   global Charmi-made symbol besides `@export`s; the C library's `_start` calls it and passes its result to `exit`.
   [probe lang_err_doc: `nm` shows global `T main`] *(implementation-defined until now)*
2. Before running any Charmi code the entry, in this order: (a) in a static executable, makes the `PT_GNU_RELRO`
   segment read-only (8.3); (b) when the program reads CPU features (`std.arch.cpu_has`), detects them once;
   (c) when `main` takes an `Env` (and in every test executable), sets `SIGPIPE` to ignored, so a write to a closed
   pipe is an `IoError` and never a signal; (d) maps the main stack (rule 3) and starts the main thread on it; (e)
   waits for it and returns its status.  [probe lang_err_doc: `signal(13, SIG_IGN)`, `mmap`, `mprotect`,
   `pthread_create`, `pthread_join` in `main`] *(implementation-defined until now)*
3. **Main stack.**  The main thread runs on a stack the start-up maps itself on every target but wasm32 (8.3):
   `S` = the main-stack size (`--main-stack`, else `[package] main-stack`, else 8 MiB; 64 MiB for a test
   executable) plus 128 KiB, rounded up to 64 KiB, preceded by a 64 KiB `PROT_NONE` guard; the thread is started with
   `pthread_attr_setstack` on it.  At least the main-stack size plus 64 KiB is usable below the thread's first frame;
   if the C library left less, the start-up maps a larger stack and tries again (three attempts in all).  The
   `@recursive` limit of the main thread is its entry stack pointer minus the main-stack size.  [probe lang_err_doc:
   `mmap(size + 0x10000)`, constant 0x820000 for the 8 MiB default; `charmi:start` compares against 0x810000] [impl
   for the retry and the test default] *(implementation-defined until now)*
4. A start-up failure writes one line to file descriptor 2 and exits with status 71 (`EX_OSERR`), running no Charmi
   code: `charmi: cannot start: cannot make the RELRO segment read-only`, `charmi: cannot start the main thread: no
   thread with a stack of N bytes`; on wasm32, `charmi: cannot start: main needs a stack of N bytes; the module was
   linked with a smaller one`.  [probe lang_err_doc: strings and `return 71` in `main`] [impl for the wasm32 text]
   *(implementation-defined until now)*
5. **wasm32-wasi.**  The entry is the WASI command's `__main_argc_argv`; `main` runs on the module's one stack,
   whose size the link sets from `--main-stack`; there is no thread, no guard and no `SIGPIPE`.  [impl]
6. **`main() void` and `main() i32`** are called directly with no std call before or after: no `Env` is made, no
   leak check runs (even with `--leak-check`), and the status is `main`'s `i32` truncated to the C `int` (a `void`
   `main` exits 0).  [probe lang_main_i32: exit 7; `nm` shows no `std.env` symbols beyond the module's own] [impl]
   *(implementation-defined until now)*
7. **`main` with an `Env`.**  The generated code calls, in this order (all `std.env` functions are private: user code
   cannot name them):
   1. `env = std.env.from_os(argc, argv, envp)` (`argc: i32`, `argv` and `envp` as `usize` addresses);
   2. `main(env)` (by value) or `main(&env)`;
   3. with `&env`: `env.finish()`, whether `main` returned `Ok` or `Err`, before anything is reported;
   4. the result: `Ok` or a `void` result calls `start_ok(check)` (`check` is `true` under `--leak-check`) or, under
      `--leak-check=all`, `start_ok_all()`, and the status is its `i32`; an `Err(e)` calls either
      `start_err(text)` or the sequence `out = start_err_out()`, `r = e.format(&mut out)`, `start_err_done(r)`
      (rule 8), which exit the process with status 1 and do not return.
   [probe lang_err_doc: calls `from_os`, `charmi.main`, `Env.finish`, `start_ok`, `start_err` in that order]
   [std doc std/env.charmi:225-312]
8. The error text: `e.format` is used when `e`'s type, or for a variant of an inferred set its origin enum, or the
   variant's payload, has the `{}` method `fn format(self: &Self, w: dyn io.Writer) io.IoError!void`; else `text` is
   the variant's `///` doc (its first line, as `{}` prints it) when every variant of the type has a non-empty doc;
   else the variant's name.  `start_err` writes `error: `, `text`, `\n`; `start_err_out` writes `error: ` and returns
   an unbuffered writer on descriptor 2; `start_err_done` writes `\n`; write failures are ignored; the exit is
   `_exit(1)` (no atexit handler, no flush).  [probe lang_err_doc, lang_err_name, lang_err_fmt, lang_oom] [std doc
   std/env.charmi:287-312] [impl for "payload's `format`"]
9. `start_ok(false)` returns 0.  `start_ok(true)` returns 0 when the process allocator has no live block, else
   writes `error: N allocations (B bytes) still live at exit` and returns 1; `start_ok_all()` does the same and also
   writes `error: N C allocations (B bytes) still live at exit` (status 1) for live blocks of the C allocator
   (`--c-malloc=charmi`).  This runs for `main(env: &Env)` too (the help text says `main(env: Env)` only).  [probe
   lang_leak: `error: 1 allocations (16 bytes) still live at exit`, exit 1; without the flag exit 0] [std doc
   std/env.charmi:254-285]
10. A `main` whose error type is not an enum, or an error with a linear payload, is `T0501` (7.3 lists the valid
    forms); no start-up is generated for it.  [impl]

### 10.x.2 Test, bench and fuzz runners

1. `charmi test` builds one executable holding every selected `test` (and `fuzz`) block and runs it once per test,
   each in its own process.  [std doc std/testing.charmi:1174-1181; `charmi help test`]
2. **The table.**  The tests are numbered from 0: modules in order of their label (the module path, or the file stem
   of an input file outside every source root), then by path; within a module in source order.  `--list` prints
   them as `module: "name"` in that order, then `N tests`.  [probe lang_tests: `--list`] [impl for the
   numbering] *(implementation-defined until now)*
3. **Selection.**  The test executable takes exactly one argument, the decimal index of the test to run, below the
   test count; anything else writes `usage: a test executable takes one argument, the index of the test to run (0 to
   N-1); run it with `charmi test`` (or, with no tests, `usage: this test executable has no tests; run it with
   `charmi test``) to descriptor 2 and exits 2.  Start-up is rule 10.x.1.2-4 with `SIGPIPE` ignored.  [impl]
   *(implementation-defined until now)*
4. **Parameters.**  `env: Env` is `std.env.from_os(argc, argv, envp)` given by value; `env: &Env` is the same, lent,
   and `env.finish()` is called after the body, before the result is reported; `alloc: Allocator` is
   `std.heap.process()`; any other parameter is a fixture, desugared exactly as std/testing/fixtures.charmi:8-19
   states (`testing.Context.init(name)`, `testing.fixture(T, &mut ctx)?`, `defer testing.teardown(T, x)`, in
   parameter order, after the `Env`).  [std doc std/testing/fixtures.charmi:8-19] [impl for `heap.process()` and
   the order]
5. **Verdicts.**  After the body, exactly one of these private `std.testing` functions is called with the test's
   result (`name` is the test's name without quotes):

   | Result | Call(s) | Record written | Exit status |
   |---|---|---|---|
   | `Ok` | `runner_pass()` | `ok`, or `leak N B` when the process allocator has live blocks | 0 |
   | `Err(TestFailed(f))` (`std.testing.TestError`) | `runner_fail(name, f)` | `skip MSG` for a skip, else `fail TEXT` | 1 |
   | another `Err(e)` whose type has `format` (8 above) | `out = runner_error_out()`, `r = e.format(&mut out)`, `runner_error_done(r)` | `error ` + the formatted text | 1 |
   | another `Err(e)` | `runner_error(name, "Variant")` | `error Variant` | 1 |

   Each record is one line written to file descriptor 3 (the driver's pipe); a failed write is ignored, so a test
   with no `ok` record is reported failed.  On wasm32-wasi the records are appended to the file named by the
   environment variable `CHARMI_VERDICT_FILE`.  The driver renders them (`leaked N allocations (B bytes)`,
   `SKIPPED (MSG)`, `error Boom`).  [probe lang_tests] [std doc std/testing.charmi:1174-1269] [impl for the exit
   statuses]
6. `opt?` on `None` in a test whose error set can hold `TestError` returns `testing.none_failed(msg)` with `msg` =
   `` `SRC` is None at FILE:LINE:COL `` (`SRC` the operand's source text; FILE the file name as the test report shows
   it), rendered `` `?` failed: `SRC` is None at FILE:LINE:COL ``.  [probe lang_tests: `` `?` failed: `find(0)` is None
   at lang_tests.charmi:9:20 ``] [std doc std/testing.charmi:562-567]
7. `expect COND` is `testing.expect_that(COND)` (7.5).  [std doc std/testing.charmi:220]
8. **Fuzz.**  `fuzz "n" (x: T, ..) { body }` is a test whose body is `testing.fuzz_run("n", fn (st) { let x =
   st.arg("x", T); ..; body })?` (the closure also marks the case passed at its end).  Under `charmi fuzz` only fuzz
   blocks are in the table and its options reach the process as `CHARMI_FUZZ_CASES`, `CHARMI_FUZZ_TIME_MS`,
   `CHARMI_FUZZ_SEED`, `CHARMI_FUZZ_CORPUS`, `CHARMI_FUZZ_STATS`.  [std doc std/testing.charmi:1298-1306] [impl for
   the variables]
9. **Bench.**  `measure { body }` is `while std.bench.measure_next() { body }`; `keep(x)` is the plain function
   `std.bench.keep` (no compiler support beyond the intrinsic `bench.keep_addr`).  `charmi test` leaves bench blocks
   out and reports them skipped; `charmi bench` builds a table of bench blocks only, selected by the same index
   argument, with the budget in `CHARMI_BENCH`; each batch writes `sample ITERS CPU_NS WALL_NS ALLOCS` to descriptor
   3.  [std doc std/bench.charmi:1-11] [impl for selection]
10. Snapshot texts (`expect_snapshot`) travel on the same descriptor.  [std doc std/testing/snapshot.charmi:8-10]

### 10.x.3 Traps and fatal paths

1. An overflowing `+`, `-`, `*` or negation (5.2) calls a routine the compiler generates into the program (no std
   function is called), which makes one `write(2, msg, len)` of the whole line `PATH:LINE:COL: arithmetic overflow in
   `OP`\n` and then `_exit(101)`.  `PATH` is the source path as given to the compiler (absolute when it was given
   absolute); `LINE:COL` is the operator's position; `OP` is the operator (`+`, `-`, `*`).  No
   destructor, `defer` or atexit handler runs; nothing is flushed.  [probe lang_overflow, lang_neg: stdout empty,
   stderr has the line, exit 101; `objdump`: `write(2, ..)`, `_exit(0x65)`] *(implementation-defined until now: the
   single write, `_exit`, the path form)*
2. There is no run-time trap for division, remainder, shifts, indexing or slicing: their obligations are proven at
   compile time (5.2, 5.3) or the operation is a checked one returning `?T`.  [impl] [spec 5.2]
3. `std.process.fatal(fmt, args..)` is a std macro: it writes `PATH:LINE:COL: fatal: `, the formatted message and
   `\n` to descriptor 2 and calls `_exit(101)` (5.6).  [probe lang_fatal: exit 101, nothing on stdout but what came
   before] [std doc std/process.charmi:40-70]
4. `build.gen_read` / `build.gen_fetched` reached at run time (outside a generator) end the process through the
   same routine as rule 1 with the line ``GenInput.read` / `fetched` run only inside a generator at compile time``,
   status 101.  [impl]
5. F0204 (an unavailable std module on wasm32, `@recursive(grow)`) is a compile-time error only; no run-time stub
   exists.  [impl] [spec 5.5, 8.3]
6. Status values a program can show: 0 (success), 1 (`main`'s `Err`, a leak, a failed test), 2 (test-executable
   usage), 71 (start-up), 101 (trap, `fatal`), 134 (`abort`'s `SIGABRT`, 5.6), `main() i32`'s own value.
   [probe lang_*] [impl for 2 and 71]

### 10.x.4 Leak checking and the allocator protocol

1. `std.heap.leak_checked()` (intrinsic) is the compile-time `bool` "this build uses `--leak-check`" (also `[build]
   leak_check`, a profile's `leak-check`).  std uses it to make the process allocator its Gpa (exact counts) instead
   of the platform allocator.  [std doc std/heap/gpa.charmi:989-991] [`charmi help build`]
2. The counts start-up (10.x.1.9) and the test runner (10.x.2.5) read are `std.heap.process_stats()`'s
   `live_allocations` and `live_bytes`; the C allocator's are `cmalloc.c_stats()`'s.  The per-test check runs in
   every test build, with or without the flag.  [std doc std/env.charmi:256-285, std/testing.charmi:1183-1199]
3. The compiler itself allocates nothing on the heap: closures are plain values whose captures are fields, array
   and tuple literals are values, `List` has no literal form; a `List` or `Box` exists only through std calls the
   program writes.  [impl] *(implementation-defined until now)*
4. `linear dyn I(b)` takes a `Box(T)` the program made (3.5).  Each method call through it, and its release, uses
   `std.mem.Box`'s `from_raw(p, alloc)` and `unbox()` (both required, N0201 when missing) to get the value back from
   the view's data pointer and allocator; the view is `{data, Allocator, table}`.  [impl] *(implementation-defined
   until now: the names `from_raw` / `unbox`)*
5. The comptime evaluator recognises `std.heap.page()`'s allocator (`std.heap.PageAllocator`) and serves its
   `RawAllocator` methods (`alloc_bytes`, `free_bytes`, `resize_bytes`, `remap_bytes`) from the comptime heap (6.1);
   every other allocator is interpreted from its std source.  [impl] [spec 6.1]
6. `Allocator` must be a free view of `RawAllocator` (5.4); the compiler names `Allocator` to recognise a test's
   `alloc` parameter and to treat a capture of it as not `Sync`-safe for scoped threads (7.4).  [impl] [spec 7.4]
7. `--c-malloc=charmi` adds module `std.heap.cexport` (the C `malloc` family as `@export`s) to the program.  [std
   doc std/heap/cexport.charmi:1-11] [spec 8.3]

### 10.x.5 Protocols

1. Iteration, drains, `for try`, `List` indexing and accessor facts: 5.1, 5.3; nothing else is compiler-known.
2. Formatting: `print` / `println` are method macros of the `io.Writer` interface (and of `Env`), `std.str.fmt` a
   std macro; the compiler only expands macros (6.4): the format-string check is std code run at compile time, whose
   `@compile_error` gives `C0005` (`fmt:` message).  [std doc std/io.charmi:494-535, std/str.charmi:58-76]
3. `Format`: the compiler looks for a method `format(self: &Self, w: dyn io.Writer) io.IoError!void` by name and
   signature (10.x.1.8, 10.x.2.5), not for an interface declaration.  [impl] [spec 7.3]
4. Release: 4.6-4.9.  Derived `deinit` calls `std.meta.release_value(T, x)` per linear field (4.9).
5. Ordering: `Str`/`String` ordering operators and `a.cmp(b)` return `std.mem.Order` (3).
6. `fmt` is in scope in every module (as the prelude's `print`/`println` are through `Env` and `io.Writer`):
   7.5's prelude list omits it.  [std doc docs/std/03-strings-and-printing.md:27] (disagreement to settle in 7.5)

### 10.x.6 `select`

A `select` statement (7.4) is rewritten, before checking, into ordinary calls of `std.sync`'s package-private
`Select` and `SelectArm(T)`.  Let the *channels* of the `select` be the distinct channel expressions of its arms,
compared by their source text with white space removed, numbered from 0 in the order each is first written; an
operation arm (`recv`/`send`) and the `closed()` arm on one channel share its number.  `n` is the number of channels.

1. Each channel expression is evaluated once: `a_k = c_k.select_arm()` for k = 0 .. n-1.  `select_arm()` is a method
   of `Sender`, `Receiver`, `Consumer`, `Tx`, `Rx`, `Cancel` and `Watcher` (the last returns a `WatchArm` with the
   same methods).  [std doc std/sync/channels.charmi:847-850] [impl for the numbering]
2. `var s = a_0.select(n, biased)`, `biased` the literal `true` for `select biased`; it is `Select.init(n, biased,
   seed)` with `seed` the first channel's traffic count.  Then `a_k.mix_into(&mut s)` for k = 1 .. n-1.  [std doc
   std/sync/channels.charmi:890-900] [probe lang_select: call order]
3. A timer arm: `s.timer_after(d)` for `after(d)`, `s.timer_at(t)` for `at(t)`; its argument is evaluated once,
   here.  [probe lang_select] [std doc std/sync/channels.charmi:696-703]
4. Then a loop.  Each round: `let k = s.turn()`.
   - `k < n`, receive arm on channel k: `match a_k.recv(&mut s) { Ok(PAT) => <recv body>, Err(.Closed) => <closed()
     body>, Err(_) => {} }`.
   - `k < n`, send arm `c.send(v)`: `match a_k.send(v, &mut s) { Ok(_) => <send body>, Err((.Closed, back)) => { v =
     back; <closed() body> }, Err((_, back)) => v = back }` (the variable `v` owns the value again in every arm but the
     send arm, 7.4).
   - `k < n`, a lone `closed()` arm: `if a_k.closed(&mut s) { <body> }`.
   - `k == n`: the `else` body if there is one; else, with a timer, `if s.timed_out() { <timer body> }`; else
     nothing.
   - otherwise the loop runs another round.
   Running a body ends the loop; the `select`'s value is the body's.  `break`, `continue`, `return` and `?` in a body
   act on what surrounds the `select` (7.4).  [probe lang_select: `turn`, `recv`, `send`, `timed_out` per round]
   [std doc std/sync/channels.charmi:654-661, 902-939] [impl for the exact match shapes]
5. `turn()`'s contract, which makes 7.4's semantics: the first pass returns every arm once, in a random order
   (written order when `biased`), while the arms only try (`try_take`, a non-waiting send); after it, `n` (so an
   `else` arm runs only when no arm could go at once); a second pass returns every arm again while the arms list a
   waiter on their channels instead; then it parks the fiber or blocks the thread until a waker chooses an arm or
   the deadline passes, takes every waiter out, and returns the chosen arm (whose attempt then succeeds, or a new
   round starts) or `n` (timer due).  So no waiter is listed while a body runs and no cleanup call follows.
   [std doc std/sync/channels.charmi:654-661, 714-745]
6. The arms and `s` are hidden locals of the enclosing function's frame (no heap); they hold one another's
   addresses, so they stay in place for the whole `select`.  [impl] [std doc std/sync/channels.charmi:947]
   *(implementation-defined until now)*

**Example.**  `select { let x = rx.recv() => f(x), rx.closed() => g(), tx.send(v) => h(), tx.closed() => i(),
after(d) => j() }` (from `lang_select`) makes these calls:

1. `a0 = rx.select_arm()`; 2. `a1 = tx.select_arm()`; 3. `s = a0.select(2, false)`; 4. `a1.mix_into(&mut s)`;
5. `s.timer_after(d)`; 6. `k = s.turn()`; 7. if `k == 0`: `a0.recv(&mut s)`: `Ok(x)` runs `f(x)` and ends,
`Err(Closed)` runs `g()` and ends, else go to 6; 8. if `k == 1`: `a1.send(v, &mut s)`: `Ok` runs `h()`,
`Err((Closed, v'))` sets `v = v'` and runs `i()`, else `v = v'` and go to 6; 9. if `k == 2`: `s.timed_out()`: true
runs `j()`, else go to 6.

### 10.x.7 Thread and fiber spawning

1. `@thread_spawn(KIND, STACK, F)` is a std-only attribute (I0002 elsewhere) on a function: `KIND` is `thread`,
   `scoped` or `fiber`, `STACK` names a `comptime` parameter, `F` the (run-time) closure parameter; a malformed one is
   T0001.  [std doc std/thread.charmi:10-30] [impl for the diagnostics]
2. At each call the closure argument is checked (C0005 with the reason): it is a closure; for `thread` and `scoped`
   it takes no parameters, every capture is `Send`, its result is `Send`, holds no reference and is not `never`;
   `thread` holds no loan at all; `scoped` holds loans only of `Sync` owners (shared) or `Send` owners (`&mut`),
   kept by the returned handle or the scope; a `scoped` function whose closure type parameter is `comptime F:
   fn(..)` (the `Pool` calls, run by many threads) needs `Sync` captures and no `&mut` capture; `fiber` has no
   `Send` check, needs the stack in 32 KiB .. 1 GiB, and a result that holds no reference and is not `never`.
   [probe lang_spawn, lang_loan, lang_fiberstack] [std doc std/thread.charmi:10-30]
3. When `STACK`'s argument is an integer, the closure's call is a run-time root (5.5) and P0202 checks it: for a
   thread, the closure's deepest path + 1,024 bytes for the entry (trampoline and the frame holding the closure)
   + 4,096 bytes of reserve must fit `STACK`; for a fiber, its deepest path + 256 + 4,096 must fit `STACK` − 16 KiB
   (the fiber's record).  `STACK` must be known at compile time (C0003 at the argument otherwise).  A function that
   forwards to a sized spawn names its closure's type as `STACK` and is checked at the forwarded call.  [probe
   lang_deep: "1184 bytes ... for the thread's entry and 4096 bytes ... red zone"; lang_spawn: C0003]
   [impl for the fiber numbers] *(implementation-defined until now: the reserve sizes)*
4. The compiler generates no thread code: std starts each thread in the one function marked `@thread_start`
   (an `extern "c"` function, std-only), which is exempt from the 64 KiB C-caller stack rule and counted as the
   trampoline frame of rule 3; it sets the thread's `@recursive` limit by calling `thread.set_stack_low(lo)`, which
   stores `lo` + 64 KiB.  [std doc std/thread.charmi:114-137] [impl for the 64 KiB]
5. A C-ABI `@export` function entered on a thread whose `@recursive` limit is 0 (a thread std did not start) sets
   it to its stack pointer − 64 KiB first.  [impl] *(implementation-defined until now)*

### 10.x.8 The fiber context

1. `std.fiber`'s `Context` is `@repr(c) { sp: usize, fresh: usize, run: fn(*mut u8) never, arg: *mut u8, limit:
   usize }`, read by byte offset: `sp` 0, `fresh` 8, `run` 16, `arg` 24, `limit` 32 (64-bit targets only; there are
   no fibers on wasm32).  [std doc std/fiber.charmi:244-256]
2. `fiber.switch(from, to)` (its own contract: intrinsics section) saves the running stack into `from` and resumes
   `to`, or starts it when `to.fresh != 0`.  What a saved context holds:

   | Target | Saved on the stack, `sp` stored at `from.sp` |
   |---|---|
   | x86-64 | `rbp`, `rbx`, `r12`–`r15`, MXCSR, the x87 control word, the return address |
   | aarch64 | `x19`–`x28`, `x29` (frame pointer), `x30` (link register), `d8`–`d15` |

   Exactly the callee-saved state of the platform ABI, so a switch is a call that returns later; caller-saved
   registers, the flags and (aarch64) FPCR are not kept, and neither is the thread pointer: a fiber never changes
   thread.  [std doc std/fiber.charmi:228-237] [impl for the register lists] *(implementation-defined until now)*
3. A fresh context starts with the stack pointer at `sp` (16-byte aligned), a zero return address and frame
   pointer, and `charmi:fiber_entry(ctx)`, which stores 0 to `fresh`, sets the thread's `@recursive` limit to
   `limit` and every `@recursive` activation count to 0, and calls `run(arg)` (which never returns).  [std doc
   std/fiber.charmi:228-233] [impl]
4. Around a switch the running stack's `@recursive` limit and activation counts are saved and restored, so each
   stack keeps its own.  [std doc std/fiber.charmi:232-233]
5. std's fiber stacks: a guard page, then `stack_size − 16 KiB` of stack (whose bottom is `limit`), then the 16 KiB
   fiber record at the top, where a fresh `sp` points.  [std doc std/fiber.charmi:265-271] [impl]

### 10.x.9 Thread-local storage the compiler uses

1. Per thread, zero at thread start, local-exec in static builds (8.3), invisible to Charmi code except through the
   two intrinsics named:

   | Word | What | Set by |
   |---|---|---|
   | stack limit | the lowest stack pointer `@recursive` code may run at | start-up (10.x.1.3), `thread.set_stack_low`, a fiber's start, a switch, a foreign C entry |
   | one activation count per `@recursive` function | its live activations on this stack | its prologue / returns; 0 at a fiber's start |
   | the fiber slot | `fiber.tls_slot()` returns its address (`*mut usize`): the thread's scheduler | `std.fiber` |
   | the heap stripe | `heap.tls_stripe()` returns its address: the thread's Gpa stripe + 1 | `std.heap` |

   The first two exist only in a program with an `@recursive` function.  [std doc std/fiber.charmi:239-242,
   std/heap/gpa.charmi:299] [impl]
2. A `@recursive(max_depth = N)` call is refused (`error.StackExhausted`) when the count is already `N` or the
   stack pointer is below the limit.  [probe lang_rec: depth 10 over N = 3 gives `Err`] [spec 5.5, 8.3]

### 10.x.10 Comptime-native functions

1. The comptime evaluator may run these std functions as host code instead of interpreting their bodies:
   `std.math.float`'s transcendental and libm functions (`exp`, `exp2`, `expm1`, `ln`, `ln1p`, `log2`, `log10`,
   `cbrt`, `sin`, `cos`, `tan`, `asin`, `acos`, `atan`, `sinh`, `cosh`, `tanh`, `pow`, `hypot`, `atan2`, `fmod`,
   `remainder`, `ldexp`, their `_f32` twins and `asinh_f32`/`acosh_f32`/`atanh_f32`); `std.compress.inflate`
   (`decompress`, `decompress_format`), `std.compress.gzip.decompress`, `std.compress.zlib.decompress`;
   `std.hash.crc32.crc32` / `crc32_update`; `std.mem.find_bytes`; `std.json.parse_into` (behind `parse_const`);
   helpers of `std.compress.zip` (`u16_at`, `u32_at`, `u64_at`, `name_less`, `same_folded`, `is_under`, `body_of`,
   `is_safe_name`).  [std doc std/compress/inflate.charmi:1060-1061, std/math/float.charmi:15-17,
   std/json/ct.charmi:14] [impl for the list]
2. This is unobservable: a native run gives the same value, the same error value, and the same failures (an
   argument the native path cannot take, an output above 256 MiB or an allocation failure falls back to the
   interpreted body, which then decides).  Float results are bit-identical to run time because both use the same
   LLVM-libc code (6.1).  Comptime has no step quota (6.1), so speed is the only difference.  [std doc
   std/math/float.charmi:15-17] [spec 6.1] [impl for the fallback]
3. The set may grow or shrink freely; the interpreted std body stays the reference.  [impl]

### Judgements

- 10.x.1.1 global `main` symbol: KEEP: C tools, `nm`, debuggers and the C runtime need a C `main`.
- 10.x.1.2 `SIGPIPE` ignored for `Env` programs: KEEP: makes broken pipes an `IoError`, observable by every CLI.
- 10.x.1.2 RELRO before code, CPU detect once: KEEP as stated in 8.3; order FREE.
- 10.x.1.3 main stack +128 KiB, 64 KiB guard, retries: KEEP the guarantee "main-stack size usable, guard below"; the
  exact slack, rounding and retry count FREE.
- 10.x.1.3 test executable default 64 MiB: FREE: a driver choice.
- 10.x.1.4 status 71 and the message texts: KEEP status 71 (scripts see it); texts FREE.
- 10.x.1.5 wasm32 entry `__main_argc_argv`: KEEP (WASI command ABI).
- 10.x.1.6 `main() void|i32` calls no std, no leak check: KEEP: the std-free program form (9) must not need std.
- 10.x.1.7 std.env start-up call order (finish before reporting): KEEP: std and compiler must agree; names FREE as a
  pair with std.
- 10.x.1.8 payload's `format` used for the message: KEEP: matches 7.5's test rule; spec 7.3 should say it.
- 10.x.1.9 leak check also for `main(env: &Env)`: KEEP; fix `charmi help build`'s wording.
- 10.x.1.10 T0501 for non-enum / linear-payload error: KEEP (7.3 already implies it).
- 10.x.2.2 test numbering order: KEEP: `--list`, `--filter` and reports depend on it.
- 10.x.2.3 index argument, usage text, status 2: index protocol FREE (driver and runner are one program); status 2
  KEEP.
- 10.x.2.4 `alloc` is `std.heap.process()`, fixtures after `Env`: KEEP: leak counts of tests rely on it.
- 10.x.2.5 exit statuses 0/1 per verdict: FREE: the record on fd 3 is the verdict.
- 10.x.2.8 `CHARMI_FUZZ_*` variables: FREE: driver-to-runner plumbing.
- 10.x.2.9 bench selection, `CHARMI_BENCH`: KEEP `CHARMI_BENCH` (documented in std); selection FREE.
- 10.x.3.1 trap is generated code, one `write`, `_exit(101)`, path as given: KEEP status, text and stream; the
  routine's location and single-write FREE (single write is worth keeping for atomic lines).
- 10.x.3.2 no division/shift/index trap: KEEP: follows from 5.2, 5.3.
- 10.x.3.4 `gen_read` at run time traps with 101: FREE: better made a compile-time error.
- 10.x.3.5 F0204 compile-time only: KEEP.
- 10.x.3.6 status table: KEEP 0/1/101/134; 2 and 71 as above.
- 10.x.4.3 compiler never heap-allocates: KEEP: core to "all allocation is explicit" (5.4).
- 10.x.4.4 `Box.from_raw` / `unbox` for `linear dyn`: FREE: any std hook pair works; the view layout is internal.
- 10.x.4.5 comptime `page()` recognised by type name: FREE: mechanism; 6.1 states the guarantee.
- 10.x.4.6 `Allocator` recognised by name: KEEP (test parameter rule in 7.5).
- 10.x.5.3 `format` found by name and signature, not an interface: KEEP: 7.3 states it that way.
- 10.x.5.6 `fmt` in the prelude: KEEP (std docs and programs use it); add it to 7.5.
- 10.x.6.1 channels identified by source text, one arm per channel: KEEP: T0807 is stated that way in 7.4.
- 10.x.6.2-4 exact call names and shapes: FREE as a pair with std (both sides change together); the semantics in
  7.4 and turn()'s two-pass rule (6.5) KEEP.
- 10.x.6.6 arms on the stack, no cleanup: KEEP: a `select` must not allocate (it runs in fibers and OOM paths).
- 10.x.7.1 `@thread_spawn` form: KEEP: std's spawn functions are written against it.
- 10.x.7.3 P0202 reserves 1,024 / 256 / 4,096 bytes and fiber −16 KiB: FREE numbers; KEEP that P0202 counts the
  entry and the fiber record.
- 10.x.7.4 `@thread_start` and `set_stack_low` + 64 KiB: KEEP the attribute; the 64 KiB FREE.
- 10.x.7.5 foreign-thread limit at `@export` entry: KEEP: `@recursive` must be safe in C callbacks.
- 10.x.8.1 `Context` offsets: KEEP: std and the switch must agree; written once in std.
- 10.x.8.2 saved registers (incl. MXCSR / x87 CW, not FPCR): KEEP "callee-saved per ABI"; MXCSR/CW FREE.
- 10.x.8.3 fresh start (zero return address, `fiber_entry` clears `fresh`, sets limit, zeroes counts): KEEP the
  effects; the `charmi:fiber_entry` name FREE.
- 10.x.8.5 fiber stack layout: FREE: std's choice, only the record size enters P0202.
- 10.x.9.1 the four TLS words and their absence without `@recursive`: KEEP the two intrinsics' contract; names FREE.
- 10.x.10.1 native list: FREE: an optimisation; 10.x.10.2's invisibility KEEP.
- Symbol names `charmi:main`, `charmi:start`, `charmi:test_main`, `charmi:test_case.K`, `charmi:test:<module>:<k>`,
  `charmi:stack_limit`, `charmi:depth:<fn>`, `charmi:fiber_*`, `charmi:foreign_limit`, `charmi:c:<sym>`,
  `charmi:ldyn.*`, `charmi.overflow_trap`, `__charmi_rstart`: FREE: internal (local) symbols; only `main`, `@export`
  names and (static) the entry before `_start` are visible.
