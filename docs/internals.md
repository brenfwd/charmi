# charmi0 internals: stage contracts

This document is the contract between the stages of the bootstrap compiler.
The language itself is defined by the spec (`docs/spec.md`); deviations and
gap-filling rules live in `docs/decisions.md`. When this file and the code
disagree, fix one of them in the same change.

Python 3.12, standard library + `llvmlite` only. Dependencies are managed with
**uv** (`uv sync`, `uv run ...`). No parser generators, no `eval`, no dynamic
attribute tricks: the structure must port line by line to Charmi later.

## Pipeline and module APIs

```
source text
  lexer.lex(src: SourceFile, diags) -> list[Token]
  parser.parse(src: SourceFile, diags) -> ast.Module          # calls lex()
  resolve.resolve(module: ast.Module, diags) -> resolve.ModuleScope
  sema.check(module: ast.Module, scope, diags) -> hir.HProgram
  lower.lower_program(prog: hir.HProgram, diags) -> cir.Program
  linearity.check_program(prog: cir.Program, diags) -> None
  borrow.check_program(prog: cir.Program, diags) -> None
  codegen.generate(prog: cir.Program, opts: codegen.Options) -> str   # LLVM IR text
  codegen.emit_object(ir_text: str, opts) -> bytes
  driver.compile_file(path, opts, diags) -> driver.Result             # orchestrates all
```

Each stage reports errors through the shared `diagnostics.Diagnostics` sink and
keeps going where it can (parser recovers at item/statement boundaries, sema
continues after a bad expression by typing it as an error type that never
cascades). The driver stops after a stage that reported errors, except that the
two CIR checkers (linearity, borrow) always both run once lowering succeeded.
Lowering only runs if sema reported no errors other than the checkpoint-1
no-panic obligations P001-P004 (decisions D-044); no code is generated for a
program with errors.

`diagnostics.TooManyErrors` (50 errors) aborts the compile; the driver catches it.
Internal failures (Python exceptions inside a stage) are reported as `I001`
with the traceback in a note, never as a crash. Nesting deeper than the driver's
recursion budget (a `RecursionError`) is `D003`, an implementation limit
(decisions D-045).

## Error codes and where they are reported

The registry is `diagnostics.ERROR_CODES`. Only codes listed there may be
emitted. The **line** of the primary span is part of the test contract
(`// expect-error: CODE at line N`), so every stage must use these spans:

| Code | Emitted by | Primary span |
| --- | --- | --- |
| S0xx | lexer/parser | the offending token |
| N0xx, T0xx, U001 | sema | the offending expression/name |
| P001–P004 (ckpt 1) | sema | the operator token (binary) / the expression |
| L007, L011 | sema | the pattern / the moving expression |
| L001 | linearity | the `StorageDead` span: the closing `}` of the scope the local was declared in (normal scope end), or the `return`/`break`/`continue` expression that exits the scope early |
| L002 | linearity | the use after the move |
| L003 | linearity | the `merge_span` of the join block = the `if`/`match` keyword, or the `and`/`or` operator, or the loop keyword for disagreeing `break`s |
| L004 | linearity | the `loop_span` of the loop header = the `while`/`loop`/`for` keyword |
| L005 | linearity | the assignment statement |
| L006 | linearity | the expression statement / the `_` pattern |
| L008 | borrow | the consuming use |
| B001, B002 | borrow | the conflicting use / move / assignment / borrow |
| B003 | borrow | the `StorageDead` of the borrowed local; for a temporary, the `return` (or closing `}`) its reference leaves through (decisions D-047) |

Each linearity error names the value (``linear value `t` ...``) and carries a
secondary label at the local's declaration (``created here``); L002 and L003
also label a use that consumed it (``consumed here``, decisions D-053).
Report each (code, local, span) at most once.

## Lexer

`Token(kind, text, span, value, nl_before)`:
* `kind`: `"ident"`, `"int"`, `"float"`, `"str"`, `"char"`, `"kw"`,
  `"punct"`, `"builtin"` (`@name`), `"eof"`; later `"group"` (raw brace group).
* `nl_before`: True if at least one newline separates this token from the
  previous one. The parser uses it for the newline rules below.
* `value`: decoded int / float / bytes / code point; for `builtin` the name
  without `@`.
* Doc comments (`///`) are attached to the next token as `doc`.
* Extra fields: `suffix` (`"u8"`, `"f32"` on int/float literals, else None),
  `is_byte` (`b'a'`), `is_raw` (`\\` raw string), `escaped` (`\{` / `\}`
  punctuation; its `text` is the two source characters). `text` is always
  the exact source slice. Lexer details: decisions D-037.

## Parser

Recursive descent for items/statements, Pratt for expressions, precedence per
spec §2 plus: `as` binds just below prefix operators (level 2.5), `..` is the
lowest (below `or`), non-associative. `!` (error union) binds like a postfix
type operator: after parsing a postfix expression, `E!T` is `ErrorUnionType`.

Newline rules (the grammar is newline-insensitive, but a few tokens are
ambiguous at the start of a line, see decisions D-002): a `(` or `[` with
`nl_before` does not continue the previous expression as a call/index, a
`{` with `nl_before` does not start a struct literal, and a `-`, `*`, `&`
with `nl_before` starts a new statement rather than continuing a binary
expression.

Struct literals are not allowed in `if`/`while`/`match`/`for` heads or in a
function's return-type position unless parenthesized.

The last expression statement of a block (if not followed by `}`-less
statements) becomes the block's `tail`.

Refinements (decisions D-038..D-042): the newline rules apply only outside
`(...)`/`[...]`; `return`/`break` operands must start on the same line;
struct-literal vs block and array-literal vs array-type disambiguation;
`comptime expr` is a comptime `Block`; attributes with no following item go
to `Module.attrs`; S005 points at the innermost unclosed delimiter. The AST
never contains error nodes: a failed construct is dropped at the recovery
point. Debug dump: `uv run python -m charmi0.parser FILE [--spans] [--tokens]`.

## Sema (resolve + sema)

* `resolve` builds the module scope: every top-level `const`/`fn`/`extern`
  name, duplicate detection (N002). Local scopes are handled in sema while
  walking bodies (shadowing allowed for `let`).
* Type expressions are evaluated by a small type evaluator (checkpoint 1: no
  comptime interpreter): primitive names, `const X = struct {...}` bindings,
  `Self`, `&T`, `&mut T`, `*T`, `*mut T`; later phases add the rest.
* Output is `hir.HProgram` (see `hir.py`, which documents the invariants).
  Sema is responsible for: types of every expression, literal ranges (T004),
  mutability (T005/T006), method resolution and receiver adjustment, auto-deref
  for field access, unsafe checking (U001), checkpoint-1 arithmetic
  restrictions (P001–P004, decisions D-004), L007 and L011.
* Functions are checked lazily from `main` and `pub` items (spec 8.1); in
  checkpoint 1 simply check every function in the file.

## Lowering (HIR -> CIR)

* One `cir.Function` per `hir.HFunction`, same `symbol`.
* Locals: params (`kind="param"`), user bindings (`"user"`), temps (`"temp"`).
* Expression lowering yields an `Operand` (or a `Place` for place expressions).
  By-value use of a place: `Copy` if `types.is_copyable(ty)` else `Move`.
* `&mut T` used as a call argument where the parameter is `&mut T`, and the
  argument is a place holding a `&mut`: lowered as a reborrow
  `tmp = Ref(place.deref(), mut=True)` and `Move(tmp)` (decisions D-006).
* Method-call receivers: sema gives `HAddrOf(receiver)` (or the `&mut`
  place itself, reborrowed per D-006). Lowering evaluates and borrows the
  receiver first, left to right, as a two-phase `Ref` (`two_phase=True`
  when mutable) that the borrow checker activates at the call (decisions
  D-007, D-048).
* `if`/`match`/`and`/`or` join blocks get `merge_span`; loop headers get
  `loop_span`; the exit block of a `loop` with breaks gets `merge_span = loop
  keyword`.
* Scope exit protocol: see `cir.py` module docstring (StorageLive/Dead,
  Discard, Destructure). Early exits emit StorageDead for all locals of all
  scopes being exited, innermost first, with the exiting expression's span,
  *after* the return/break value has been evaluated into a temporary.
* `HLet(HPatStruct)`: evaluate init into a place (a temp if not a place);
  for each field pattern: `HPatBind` -> `Assign(local, Use(Move/Copy(place.field(i))))`;
  nested struct pattern -> recurse; `HPatWild` -> nothing; then
  `Destructure(place)`.
* `HExprStmt(e)`: lower `e`; if it produced a value operand, `Discard(op)`.
* Unreachable code after a diverging expression is lowered into a fresh block
  with no predecessors (dropped from `reachable_blocks`).
* Evaluation order, temporaries and the remaining details (receiver
  detection, scoped holders for pending linear temporaries, `and`/`or`
  merge span from `HBinary.op_span`): decisions D-043.
  `tests/unit/test_lower.py` has an invariant checker (`Verifier`) for the
  protocol that every lowered function is run through.

## CIR checkers

**linearity.py** (spec 4.3): forward dataflow per function over reachable
blocks. State per *tracked* local (linear or affine type) and, for struct
locals, per field path: `Uninit`, `Live`, `Moved`, `Partial(moved paths)`.
Join of differing states: L004 at loop headers (back edge disagrees with
entry), L003 elsewhere (at `merge_span`); after reporting, the joined state is
an error-suppressing `Conflict`. `Moved` and `Uninit` join silently. A Move of
a non-Live place: L002. Assign to a Live linear place: L005 (an Assign
directly after `StorageLive` is initialization). StorageDead of a (partly)
Live linear local: L001. `Discard`/`Destructure` of linear Live parts: L006.
Affine locals (`&mut T`) get L002 on use-after-move but no L001/L003/L004/L005.

**borrow.py** (spec 4.4, simplified NLL): loans are created by `Ref`
rvalues; a forward may-hold analysis tracks which loans each local may hold
(copy/move of a reference propagates; a call returning a reference holds the
union of its reference arguments' loans; assignment kills); a backward
liveness analysis gives live locals; a loan is live at a point if a live local
may hold it. Access checks at each instruction against live loans on
overlapping places of the same base local:
* read/copy of the place, or shared `Ref`, while a **mut** loan is live: B001
* `Ref(mut)` while a **mut** loan is live: B001; while a **shared** loan is live: B002
* assignment while a mut loan is live: B001; while a shared loan is live: B002
* move of a **linear** place while any loan is live: L008; of a non-linear
  (affine) place: B002
* StorageDead of a local with a live loan: B003
Accesses *through* a reference (places with `ProjDeref` based on the
reference local) are not accesses of the borrowed local.
References that may leave the function (decisions D-047): reference
parameters hold a pseudo-loan EXTERNAL; storing through a reference that
holds it puts the stored loans into always-live outside memory; a call
may store argument loans through `&mut U` arguments whose `U` holds
references; a loan on a temporary still held by the returned value or the
outside memory at a `Return` is B003 there.  A two-phase receiver loan
(decisions D-048) conflicts only with moves until the call that consumes its
temporary, where it is checked like a fresh `&mut`.
The instruction that creates a loan and the instruction that last uses it do
not conflict with themselves.

## Codegen (CIR -> LLVM IR via llvmlite)

* Every local is an `alloca` in the entry block; run `mem2reg`/`sroa` (new
  pass manager) at all levels; `-O2` runs the full O2 pipeline.
* All functions `nounwind`; never `mustprogress`; no landing pads.
* Plain `add`/`sub`/`mul` (no `nsw`/`nuw`) in checkpoint 1.
* Integers: `iN`; `bool`: `i1`; `void`: `{}` in memory, no value in
  signatures (void functions return `void`); `never` returns are followed by
  `unreachable`.
* References and raw pointers: opaque `ptr`. String literals: private
  constant NUL-terminated arrays, operand value is a pointer to the first byte.
* Structs: LLVM identified struct types named `struct.<Name>.<N>` (`N`: position in `Program.structs`, so the IR does not depend on what else the process compiled), fields
  reordered by descending alignment (stable) unless `repr_c` (decisions D-010);
  `ProjField(i)` maps through the reordering.
* Symbols: `main` and `is_export` functions have external linkage; all other
  Charmi functions are `internal` with the `symbol` given by lowering
  (`charmi.<qualified name>`). Externs are declared with their C name.
* Variadic extern calls: integer arguments narrower than 32 bits are
  sign/zero-extended to `i32`, `f32` to `double` (C default promotions).
* `codegen.Options`: `opt_level` (0 or 2, also "s"), `target_triple`
  (default host; only targets with 64-bit pointers, else D002, decisions
  D-052), `emit_llvm_path`.

## Driver and CLI

```
python -m charmi0 build FILE... [-o OUT] [-O0|-O2|-Os] [--emit-llvm[=PATH]] [--target TRIPLE] [--error-format=human|short]
python -m charmi0 run FILE... [build flags] [-- program args]   # build to a temp dir, exec, forward exit status
python -m charmi0 check FILE... [--dump-cir] [--error-format=...]  # front end + CIR checks, no codegen
python -m charmi0 test ...                                   # phase 5 (std.testing); until then prints a notice
```

Several FILEs (`run tests/run/*.charmi`, spec 10) are processed one after
another, each under a `==> FILE <==` line on stdout (decisions D-046).

Exit status: 0 success; 1 compile errors (diagnostics on stderr); 2 usage /
internal errors. Linking: `cc` (clang preferred: use `$CC`, else `clang` if on
PATH, else `cc`) with `-no-pie` not required; pass collected `@link` libs.

## Tests

`tests/run_tests.py` discovers:

* `tests/run/**/*.charmi` -- must compile and run. Header comments:
  ```
  // expect-output:
  // Hello, Charmi!
  // 42
  // expect-exit: 0        (optional, default 0)
  ```
  The expected stdout is the `//` lines following `// expect-output:` up to
  the first line that is not a `//` comment or is another directive (such as
  the `// expect-exit:` above; decisions D-032), each with the leading `// `
  (or `//` for empty lines) removed, joined with `\n`, plus a final newline.
  A file with no `expect-output` block expects empty stdout.
* `tests/reject/**/*.charmi` -- must fail to compile with exactly the listed
  errors (set equality on (code, line)):
  ```
  // expect-error: L001 at line 12
  ```
  Offending lines should also carry a trailing marker comment `// <- L001` so
  humans can see them; the harness cross-checks that every marker line is in
  the expected set (and vice versa) and flags mismatches as test bugs.
* `tests/unit/test_*.py` -- `unittest` modules for individual stages.

`run_tests.py` uses `python -m charmi0 check --error-format=short` for reject
tests and `build` + executing the binary for run tests, runs tests in
parallel, prints a summary, and exits non-zero on any failure. Options:
`-k SUBSTR` to filter, `-v` for details, `--unit` to also run unit tests.
`./ci.sh` runs everything (`uv run python tests/run_tests.py --unit`).
