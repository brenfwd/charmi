# charmc conventions (binding on every Phase 8 slice)

charmc is the compiler (spec 8, 8.4, 8.6); it began as charmi0 (Python, deleted
from HEAD, tag `charmi0-seed-1`) ported line by line to Charmi, and the layout
below still follows that port. These rules keep charmc inside the language's
guarantees: no panics, every resource linear, out of memory a value.
Decisions D-490 (and D-482..D-489 for the harness that compared the port with
charmi0, since deleted).

## Layout

- `charmc/charmi.toml`, `charmc/src/`: one directory per stage, imported by path (`import sema.types`):
  `frontend/` (lexer, parser, ast, resolve), `sema/` (the checker, hir, types, macros, `ct/` the comptime
  interpreter), `middle/` (lower, cir), `checkers/` (linearity, borrow, ranges, ...), `backend/` (codegen, LLVM IR),
  `build/` (driver, packages, build cache), `tools/` (audit, bindgen, doc, fix, ...), `fmt/`, `lsp/`, `support/`.
  `main` starts the pipeline thread; `cli` is `__main__`; `diagnostics` and `codes` stay at the root.  The old flat
  paths map to these in `tools/codemods/layout_moves.tsv`.
- The `// port: QUALNAME`, `// port-partial:` and `// from:` markers, and
  tests/charmc/port_map.txt and check_port.py that checked them, went with
  charmi0; new code carries none. `driver.not_ported` (I0002) remains for
  a construct that charmc does not handle yet.

## Memory: arenas and ids

- One `heap.Arena` per compile (`cli.main`); every container of the compile
  allocates from it, and it is freed once at the end.
- Data that outlives a statement lives in arenas addressed by `u32` ids,
  never by references: `NodeId(u32)`, `TypeId(u32)`, `Text { start, len }`
  of the text `Pool` (diag.charmi). One `List(T)` per arena (`nodes:
  List(Node)`). Short-lived helpers may hold slices (a struct that a `&mut`
  method receives no longer ties every argument to it: calls are summarised,
  D-1720); the long-lived records keep ids: `cli.Arg { i, from, to }` ids
  into argv (`audit.AuditArgs` holds `[]u8` slices directly, D-2370), a
  diagnostic's code is `[4]u8`, its stage an index.
- No reference into a `List` is held across a push to it (the borrow
  checker rejects it; reread by id after the push).
- `.get(i)` returns `?&T`; there is no unproven index. Index only under a
  bound the range analysis proves (`if i < xs.len { xs[i] }`), or through
  `.get(i) ?? <the not-found path>`.
- Linear values are released with `defer x.deinit()` right after making `x`
  (D-1620): it runs at every exit where `x` is still live and is skipped where
  `x` is returned or moved on, so early `return`s and `continue`s need no
  release of their own and no owner/worker split. `errdefer` is for cleanup
  that must not run on success.

## Errors and limits

- `Abort = enum { TooManyErrors, CompileError, StackExhausted, Internal }`
  (diag.charmi) is the error of every stage function: `Abort!T`.
  - `TooManyErrors`: the 50th error (`Diagnostics.error` returns it; charmi0's
    `TooManyErrors`, spec 8.5); the driver stops the stage and renders.
  - `CompileError`: errors were reported; the caller stops.
  - `StackExhausted`: a `@recursive(max_depth = N)` function ran out
    (spec 5.5); reported as I0102 with driver.py's text ("the program nests
    too deeply for charmc (stage `S`)").
  - `Internal`: a bug or a failure of charmc (out of memory included):
    I0001 "internal compiler error in stage `S` while compiling `PATH`" with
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
  addresses (charmi0's `id()`-keyed dicts were reproduced by insertion order).
- Output is deterministic (spec 8.6) and is checked against the goldens
  (tests/charmc/golden.py) and the bootstrap (stage 2 == stage 3).

## Code generation

- Build a hand-written LLVM function (an entry point, a start-up helper)
  with `FnBuilder` (codegen.charmi, D-1880): `var fb = FnBuilder.new(g, f)?`,
  then one method per instruction, named after it (`fb.store(v, p)?`,
  `fb.load_i64(p, "")?`, `fb.branch_if(c, then, other)?`, `fb.at(blk)?`),
  constants with `fb.const_i64(n)?`.  No hidden IR: every instruction is
  still one call, in the order it is emitted (the IR's numbering follows
  it), and errors still propagate with `?`.
- Name slots, indices and status values: an enum (`Slot`, the start
  context's words, `slot as i64` its index) or constants
  (`STATUS_NOT_RUN`), the layout taken from it in one place (`SLOTS`).
  Never `sg_slot(.., 3)`.
- Never copy a function to make a variant (a target, an OS, a mode):
  extract the shared part and call it from both (`start_ctx` is every
  entry's start context; `ret_result`, `startup_fn`).  "Get the global or
  declare it" is `global_or_declare`; a message with a number in it is
  `message_with`.
- A refactor of codegen must leave the IR byte-identical: compare
  `--emit-llvm` of the corpus (every target the change touches) before and
  after (slice 11ab's scratch `ircmp.sh`, tools/irhash.py).
