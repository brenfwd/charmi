## 10. Checkpoint 1: a linear-checked native binary

Checkpoint 1 is done when `charmc run tests/run/*.charmi` compiles each program to a native executable through LLVM with correct output, and every program in `tests/reject/` fails with its expected error code. No comptime, no std, no generics yet.

**Scope:** integers (`i32 i64 u8 u32 u64 usize bool`), `void`, structs (free and `linear`), functions, `let`/`var`, `if`/`else` as expressions, `while`, `loop`/`break`, `return`, arithmetic with **wrapping ops only** plus comparisons, `extern "c"` functions, string literals as `*u8`, and the linearity checker.

### Setup

- [x] Create the repository layout from 8.4; `pyproject.toml` with `llvmlite` pinned; `charmi0` runnable as `python -m charmi0`.
- [x] `tests/run_tests.py`: discovers `run/` and `reject/` tests, parses `// expect-output:` and `// expect-error: CODE at line N` comments, reports pass/fail.
- [x] `docs/decisions.md` created.

### Front end

- [x] Lexer: all tokens in section 2 needed for scope, spans (file, line, col), comments, integer literals in all bases.
- [x] Parser: items (`fn`, `const` with struct types, `extern` blocks), statements, Pratt expression parser with the precedence table, struct literals with the `if`-head restriction.
- [x] Diagnostics module: coded errors, rustc-style rendering with source excerpt.
- [x] Name resolution within a single file.
- [x] Type checker for the scope: no implicit conversions except `comptime_int` literal to integer types; struct field access; method calls with `self: Self` / `&Self` / `&mut Self`; `&` and `&mut` creation and auto-borrow.

### CIR and checks

- [x] Lower typed AST to CIR (8.2) with explicit `move`/`copy`/`borrow` operands.
- [x] CIR printer (`charmc check --dump-cir`) for debugging and tests.
- [x] Kind computation: struct is linear if declared or has a linear field.
- [x] Linearity checker (4.3) emitting `L0001`–`L0104` (closures and `defer` come later).
- [x] Minimal borrow checker: `B0001`, `B0002` for locals within one function.
- [x] Destructuring restriction `L0103` (single-file: only within the struct's own methods).

### Back end

- [x] Codegen from CIR to LLVM IR via `llvmlite`: functions, locals as `alloca` + `mem2reg`, structs, branches, loops, calls, extern calls.
- [x] All functions `nounwind`; no `mustprogress`; plain (non-`nsw`) arithmetic.
- [x] Object emission and link with system `cc` into an executable; `charmc run` builds and executes.
- [x] `--emit-llvm` flag writing the `.ll` file.

### Tests (minimum)

- [x] `run/hello.charmi` (via `puts`), `run/fib_iter.charmi`, `run/structs.charmi`, `run/methods.charmi`, `run/linear_ok.charmi` (9.2 accepted part), `run/wrapping.charmi`.
- [x] `reject/` cases for each of `L0001` (early return, missing else branch, end of scope), `L0101`, `L0002`, `L0102`, `L0003`, `L0004`, `L0103`, `L0104`, `B0001`, `B0002`, plus parse errors and type mismatches.
- [x] CI script runs the full suite; all green.

