# charmc conventions

charmc is the compiler (spec 8, 8.4, 8.6), written in Charmi.  These rules keep charmc inside the language's
guarantees: no panics, every resource linear, out of memory a value.  `./x style-lint` and `./x ratchet` check
part of them mechanically.

## Layout

- `charmc/charmi.toml`, `charmc/src/`: one directory per stage, imported by path (`import sema.types`):
  `frontend/` (lexer, parser, ast, resolve), `sema/` (the checker, hir, types, macros, `ct/` the comptime
  interpreter), `middle/` (lower, cir), `checkers/` (linearity, borrow, ranges, ...), `backend/` (codegen, LLVM IR),
  `build/` (driver, packages, build cache), `tools/` (audit, bindgen, doc, fix, ...), `fmt/`, `lsp/`, `support/`.
  `main` starts the pipeline thread; `cli` is the command line; `diagnostics` and `codes` stay at the root.
- I0002 reports a feature the compiler does not implement yet (`Gen.not_ported` counts them in code generation).

## Memory: arenas and ids

- `cli.main` runs on the process allocator, not an arena: an arena frees only its last block, so every growing list
  would stay allocated until exit.  Each stage frees what it makes.
- Data that outlives a statement lives in pools addressed by `u32` ids, never by references: `NodeId(u32)`,
  `TypeId(u32)`, `Text { start, len }` of the text `Pool` (diagnostics.charmi); support/ids.charmi names the ids
  that cross stages.  One `List(T)` per arena (`nodes: List(Node)`).  Short-lived helpers may hold slices (a struct
  that a `&mut` method receives no longer ties every argument to it: calls are summarised); the long-lived records
  keep ids or own their data (`audit.AuditArgs` holds `[]u8` slices of argv directly); a diagnostic's code is
  `[4]u8`, its stage an index.
- No reference into a `List` is held across a push to it (the borrow checker rejects it; reread by id after the
  push).
- `.get(i)` returns `?&T`; there is no unproven index.  Index only under a bound the range analysis proves
  (`if i < xs.len { xs[i] }`), or through `.get(i) ?? <the not-found path>`.
- Linear values are released with `defer x.deinit()` right after making `x`: it runs at every exit where `x` is still
  live and is skipped where `x` is returned or moved on, so early `return`s and `continue`s need no release of their
  own and no owner/worker split.  `errdefer` is for cleanup that must not run on success.

## Errors and limits

- `Abort` (diagnostics.charmi) is the error of every stage function: `Abort!T`.
  - `TooManyErrors`: the 50th error (`MAX_ERRORS`; `Diagnostics.error` returns it); the driver stops the stage and
    renders.
  - `CompileError`: errors were reported; the caller stops.
  - `StackExhausted`: a `@recursive(max_depth = N)` function ran out (spec 5.5); reported as I0102 ("the program
    nests too deeply for charmc (stage `S`)").
  - `OutOfMemory`: an `AllocError` (`@from(mem.AllocError)`, so `?` converts it); I0101, not a bug in charmc.
  - `Internal`: a bug or a failure of charmc: I0001 "internal compiler error in stage `S` while compiling `PATH`".
    The reports are in build/driver/report.charmi.
- Out of memory is never a crash: an `AllocError` reaches the driver as `Abort.OutOfMemory`.
- Recursion: `@recursive(max_depth = N)` returning `!T`, or an explicit work stack (with a visited set or memo
  where the walk can meet a node twice).  The pipeline runs on a thread with a large stack (`PIPELINE_STACK` in
  `main.charmi`, a scoped `thread.Scope.spawn` because it borrows the `Env`).

## Structure

- A big checker is a state struct plus free functions over it in several modules (sema's `Checker` and
  `sema/*.charmi`, each fn taking `ck: &mut Checker`).
- Dictionaries that are iterated are ordered maps (support/omap.charmi) and every printed or emitted sequence is
  sorted or in insertion order: no output depends on hashing or addresses.
- Output is deterministic (spec 8.6) and is checked against the goldens (tests/charmc/golden.py) and the bootstrap
  (stage 2 and stage 3 are identical, docs/internals/19-bootstrap.md).

## Code generation

- Build a hand-written LLVM function (an entry point, a start-up helper) with `FnBuilder`
  (backend/codegen/startup.charmi): `var fb = FnBuilder.new(g, f)?`, then one method per instruction, named after it
  (`fb.store(v, p)?`, `fb.load_i64(p, "")?`, `fb.branch_if(c, then, other)?`, `fb.at(blk)?`), constants with
  `fb.const_i64(n)?`.  No hidden IR: every instruction is still one call, in the order it is emitted (the IR's
  numbering follows it), and errors still propagate with `?`.
- Name slots, indices and status values: an enum (`Slot`, the start context's words, `slot as i64` its index) or
  constants (`STATUS_NOT_RUN`), the layout taken from it in one place (`SLOTS`).  Never `sg_slot(.., 3)`.
- Never copy a function to make a variant (a target, an OS, a mode): extract the shared part and call it from both
  (`start_ctx` is every entry's start context; `ret_result`, `startup_fn`).  "Get the global or declare it" is
  `global_or_declare`; a message with a number in it is `message_with`.
- A refactor of codegen must leave the IR byte-identical: compare `--emit-llvm` of the corpus (every target the
  change touches) before and after.
