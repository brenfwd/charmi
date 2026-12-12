## Pipeline and module APIs

`build/driver.charmi` runs one compile as a fixed sequence of stages (`compile_file_stages`; each is `run_stage(name)`,
dispatched by `do_stage`).  `charmc check` stops after the CIR checkers, `charmc build` and `charmc test` go on to the
back end.  The language server runs the early stages one at a time and keeps their data.

```
source text
  project    build/driver/settle.charmi stage_project: the charmi.toml above the entry file, its dependencies
             (charmi.lock and the package cache), the source roots, -I roots, the standard library; a
             SearchPath (build/project/search.charmi)
  parse      frontend/lexer.charmi lex -> TokList; frontend/parser.charmi parse -> ast.Module   (driver.parse_into)
  resolve    frontend/resolve.charmi resolve: loads (reads and parses) every imported module, one scope each,
             binds imports; `extra` files are loaded too (`charmc test`), `implicit` modules when they exist
             (std.testing for the test runner, std.bench, ...)
  steps      build steps ([[build.step]], @embed_dir builds) that make files sema embeds
  sema       sema/run.charmi check_program -> Program { ts: Types, hir: Hir, hprog: HProgram, vals, consts, tools }
  lower      middle/lower.charmi lower_program(hir, hprog, ts, cir, ds) -> cir.Program   (the CIR, middle/cir.charmi)
  linearity  checkers/linearity.charmi check_program     } the three per-function checkers read the CIR
  borrow     checkers/borrow_fn.charmi check_program     } (results may come from the `check` cache, build/checkcache)
  ranges     checkers/ranges_fn.charmi check_program     }
  callgraph  checkers/callgraph.charmi check_program: reachability, recursion (P0201); marks reachable code
  codegen    build/driver/codegen.charmi stage_codegen: backend/codegen.charmi writes LLVM IR text of the reachable
             functions and tables (backend/llvmir.charmi); backend/shards.charmi splits it into one LLVM module
             per Charmi module
  stack      checkers/stack.charmi: the stack bound of `main` and of every thread and fiber entry (P0202) from
             the frame sizes LLVM reported while emitting the object
  object     backend/llvm.charmi (the one module that calls LLVM): optimizes and emits object bytes
  link       build/driver/link.charmi: backend/lld.charmi (lld in the compiler's own process) and
             backend/staticlink.charmi (LLVM-libc, the static-link checks)
```

The chapters that follow describe the stages in order: lexer, parser, sema, macros, lowering, the CIR checkers, codegen.

### The data

A compile owns one `Diagnostics` (the sink and the text pool), one `TokenArena`, one `Ast` and one `Resolve`, all
arenas addressed by `u32` ids (`NodeId`, `ModId`, `SymId`, `TypeId`, `hir.FnId`, `cir.FnId`).  A program is the entry
file plus every module its imports reach (spec 7.6); from sema on it is one unit: one `HProgram`, one `cir.Program`,
one object file.  Every `Span` carries the id of the file it points into, so a diagnostic about a module that is not
the entry carries the right path.  `driver.Result` holds the arenas and each stage's output; the driver frees what a
later stage does not read (`release_syntax` before `lower`, `release_front_end` before the checkers and codegen)
unless the compile is check-only and keeps them for tools.

### Errors and stopping

Each stage reports through the shared `Diagnostics` and keeps going where it can: the parser recovers at item and
statement boundaries, and sema types a failed expression as an error type that never cascades.  A stage ends in one of
`diagnostics.Abort`'s outcomes: `CompileError` (it reported its errors and stopped), `TooManyErrors` (the 50th error,
`MAX_ERRORS`), `StackExhausted` (nesting beyond the recursion limit of a stage: I0102), `OutOfMemory` (I0101) or
`Internal` (a failed internal check: I0001).  `run_stage` turns the last three into those diagnostics, so charmc never
exits with a bare failure.  A warning (`codes.WARNING_CODES`, e.g. N0205, T0905) goes through `Diagnostics.warning`,
never counts as an error and never stops a stage; neither does a code-less note.

The driver stops after a stage that reported errors, with two exceptions.

- Sema errors that are only the no-panic obligations it finds while folding constants (`OBLIGATION_CODES`: P0101-P0104,
  P0001, and L0006 for a generic's pre-check) leave the HIR complete, so lowering and the checkers still run; nothing
  is generated.  `HProgram.lowerable` is cleared when sema left an error to one of those codes' checks (a linear
  element moved out of, or overwritten at, a constant index past the end of an array).
- Other sema errors skip lowering unless the program is `lowerable` and the errors are in function bodies only
  (`errors_in_bodies_only`): then the bodies that were checked clean are lowered and linearity, borrow and ranges run on
  them, and only their B- and P-codes are kept (`range_checks_after_errors`).  The call graph does not run.

Once lowering succeeded without errors, the four checkers all run, so one compile reports every finding.  After codegen
the `stack` stage checks the stack bound (P0202) at every optimization level; `charmc check` and the language server
stop before codegen and never report it.

### Looking at a stage

`charmi debug WHAT FILE` prints a stage's output on stdout: `tokens`, `ast`, `modules` (the module graph, through
resolve), `test-modules` (the graph of the test build), `hir`, `cir` (the checked CIR), `cir-lowered` (before the
checkers) and `llvm-raw PATH` (the IR text codegen wrote, unverified).  `charmi help debug` lists the options, which are
`check`'s (`test`'s for `test-modules`, `build`'s for `llvm-raw`).
