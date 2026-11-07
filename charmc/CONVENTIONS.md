# charmc conventions (binding on every Phase 8 slice)

charmc is charmi0 ported line by line to Charmi (spec 8, 8.4, 8.6). These
rules keep the port reviewable against charmi0 and keep charmc inside the
language's guarantees: no panics, every resource linear, out of memory a
value. Decisions D-490 (and D-482..D-489 for the harness around it).

## Layout

- `charmc/charmi.toml`, `charmc/src/`: one module per charmi0 module
  (`lexer.charmi` for lexer.py), sema split over `src/sema/*.charmi`. `main`
  starts the pipeline thread; `cli` is `__main__`; `driver`, `diag`
  (diagnostics) grow into their charmi0 counterparts.
- Every ported function carries `// port: QUALNAME` (its row of
  tests/charmc/port_map.txt) on the line before it; a partial port says
  `// port-partial: QUALNAME (what is missing, which slice)`, a constant
  `// from: QUALNAME`. tests/charmc/check_port.py checks them.
- What is not ported yet stops with I002 through `driver.not_ported(ds,
  "QUALNAME")`, naming the charmi0 function that would run next; never a
  row of a done slice.

## Memory: arenas and ids

- One `heap.Arena` per compile (`cli.main`); every container of the compile
  allocates from it, and it is freed once at the end.
- Data that outlives a statement lives in arenas addressed by `u32` ids,
  never by references: `NodeId(u32)`, `TypeId(u32)`, `Text { start, len }`
  of the text `Pool` (diag.charmi). One `List(T)` per arena (`nodes:
  List(Node)`). A struct that a `&mut` method receives holds no slice or
  reference (the borrow checker would tie every argument to it): the
  command line is `Arg { i, from, to }` ids into argv, a diagnostic's code is
  `[4]u8`, its stage an index.
- No reference into a `List` is held across a push to it (the borrow
  checker rejects it; reread by id after the push).
- `.get(i)` returns `?&T`; there is no unproven index. Index only under a
  bound the range analysis proves (`if i < xs.len { xs[i] }`), or through
  `.get(i) ?? <the not-found path>`.
- Linear values are released explicitly: `errdefer x.deinit()` right after
  making `x`, and `x.deinit()` on the normal path (a `defer` block may not
  mention a linear value, L010). A helper that returns early splits into an
  outer function that owns the value and an inner one that uses it.

## Errors and limits

- `Abort = enum { TooManyErrors, CompileError, StackExhausted, Internal }`
  (diag.charmi) is the error of every stage function: `Abort!T`.
  - `TooManyErrors`: the 50th error (`Diagnostics.error` returns it; charmi0's
    `TooManyErrors`, spec 8.5); the driver stops the stage and renders.
  - `CompileError`: errors were reported; the caller stops.
  - `StackExhausted`: a `@recursive(max_depth = N)` function ran out
    (spec 5.5); reported as D003 with driver.py's text ("the program nests
    too deeply for charmc (stage `S`)").
  - `Internal`: a bug or a failure of charmc (out of memory included):
    I001 "internal compiler error in stage `S` while compiling `PATH`" with
    the qualname of the function (8m's `LowerError` is one).
- Out of memory is never a crash: an `AllocError` becomes `Abort.Internal`
  at the call (`match ... { Err(_) => return Err(Abort.Internal) }`).
- Recursion: `@recursive(max_depth = N)` returning `!T`, or an explicit work
  stack; charmi0's recursive walks become one of the two (each with a
  visited set or memo where the walk can meet a node twice). The pipeline
  runs on a thread with a 256 MiB stack (`main.charmi`, a scoped
  `thread.Scope.spawn` because it borrows the `Env`).

## Structure

- A big Python class becomes a state struct plus free functions over it in
  several modules (sema's `Checker` -> `sema/state.charmi` and
  `sema/*.charmi`, each fn taking `st: &mut State`).
- Dictionaries become ordered maps (8c) and every printed or emitted
  sequence is sorted or in insertion order: no output depends on hashing or
  addresses (charmi0's `id()`-keyed dicts are reproduced by insertion order;
  tests/charmc/hashseed.py keeps charmi0 honest).
- Output is byte-identical to charmi0's (tests/charmc/harness.py); a
  difference that cannot be avoided is a row of tests/charmc/divergences.txt
  with its decision.
