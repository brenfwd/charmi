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
  sema.check(module: ast.Module, scope, diags) -> hir.HProgram   # uses patterns.py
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
no-panic obligations P001-P004 (decisions D-044); P005 (indexing, D-057)
stops the pipeline like a type error until phase 3. No code is generated
for a program with errors.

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
| N0xx, T0xx, U001 | sema | the offending expression/name (T021: the type annotation, parameter/result type, struct name or literal where a too-large type is first used, D-066) |
| T022 | sema | the `match` keyword (the message names a missing pattern, D-068) |
| T023 | sema | the unreachable alternative's pattern; an arm with no reachable alternative: the arm's whole pattern, once (D-074) |
| T016 (refutable `let`) | sema | the `let` pattern |
| P001–P004 (ckpt 1) | sema | the operator token (binary) / the expression |
| P005 (phase 2a) | sema | the index expression; for slicing the out-of-range bound, or the whole `xs[a..b]` |
| L007, L011 | sema | the pattern / the moving expression |
| L001 | linearity | the `StorageDead` span: the closing `}` of the scope the local was declared in (normal scope end), or the `return`/`break`/`continue` expression that exits the scope early; for `?` / `try` the `?` / `try` token (D-071); for a match-arm binding the end of the arm |
| L002 | linearity | the use after the move (a consumed `match` scrutinee: the scrutinee, D-068) |
| L003 | linearity | the `merge_span` of the join block = the `if`/`match` keyword, or the `and`/`or` operator, or the loop keyword for disagreeing `break`s |
| L004 | linearity | the `loop_span` of the loop header = the `while`/`loop`/`for` keyword |
| L005 | linearity | the assignment statement |
| L006 | linearity | the expression statement / the `_` pattern (for a linear part of a tuple or struct pattern: that part's `_`, from `Destructure.wild_spans`) |
| L008 | borrow | the consuming use |
| D003 | linearity | moving a part out of a value tracked only as a whole (D-064): the moving use |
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
expression.  A `.name` at the start of a line still continues the previous
expression; `ast.Field.line_start` records it so sema's errors can explain
that a `.Variant` shorthand cannot start a line there (D-075).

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
  comptime interpreter): primitive names (all integer widths, `f32`/`f64`),
  `const X = struct {...}` bindings, `Self`, `&T`, `&mut T`, `*T`,
  `*mut T`, `?*T` / `?*mut T` (D-060), `[N]T` with a constant `usize` `N`
  (folded by a const-mode `BodyChecker`, D-057), `[]T` (D-058), tuples
  `(A, B)` (D-059), `const E = enum {...}` bindings, `?T` and `E!T`
  (memoized built-in Option/Result instances, D-067); later phases add the
  rest.
* Phase-2a HIR (see `hir.py`): `HFloatLit`, `HNullLit`, `HTupleLit`,
  `HArrayLit`, `HArrayRepeat`, `HIndex` (constant index only), `HMakeSlice`
  (`&[N]T -> []T` and `xs[a..b]`), `HRawAddr` (`.ptr` of an array),
  `HBitCast`, `HPatTuple`, `HCoerce(kind="ptr")` for raw-pointer weakening,
  binops `fadd fsub fmul fdiv ptr_add ptr_sub`, unop `fneg`. String
  literals are `&[N]u8` (D-055). Tuple fields and slice halves are
  `HField`. `HIntLit.is_char` marks char/byte literals: typed `u32`/`u8`
  constants with no implicit conversion, which `as` converts when the value
  fits (D-062). `.ptr` is safe (D-060); a `never` base, index, bound or
  operand makes its expression `never` (D-063), possibly as an `HBlock`
  that first evaluates the operands before it. `ast.FloatLit.text` keeps a
  float literal's digits so `f32` literals round once (D-056).
* Phase-2b HIR (decisions D-067..D-072): `HMakeEnum` (variants, also
  spec 3.4's `T` to `?T`), `HMatch` / `HMatchArm` (or-free alternatives,
  `ref_mode` "" / "ref" / "mut"), patterns `HPatLit` / `HPatVariant`,
  `HIndexGet` (`xs.get(i)`), `HSliceGet` (`xs.slice(a, b)`),
  `HIntConvert` (`try_from` / `truncate`), `HCheckedArith`.  `e?` / `try e`
  and `is_some()` & co. are desugared into `HMatch`.  Enum types are
  `types.EnumType` (built-in Option/Result: `builtin`, `args`, `niche`);
  `?*T` stays `RawPtrType(nullable=True)` and the `types.variant_*` /
  `is_enum_like` helpers treat it as `Option(*T)`.  Exhaustiveness and
  reachability (T022, T023, refutable `let`) come from `patterns.py`, a
  usefulness check over a pattern matrix that returns a witness pattern
  (`missing_pattern`, inhabited values only, D-073) and decides the
  reachability of all alternatives in one batched pass
  (`unreachable_alternatives` / `seq_useful`, D-074); `check_exhaustive`
  groups the result per arm.  A pattern sema reported an error in (an
  `ERR`-typed part, also a binding named like a variant) skips both checks.
  Calls that fail (unknown callee, erroneous receiver, missing method)
  still check their arguments, except ones naming a type
  (`infer_unused_args`): an error never cascades.
* Output is `hir.HProgram` (see `hir.py`, which documents the invariants).
  Sema is responsible for: types of every expression, literal ranges (T004),
  type sizes (T021, D-066), mutability (T005/T006, including `&mut`s held
  behind a `&`, D-014), method resolution and receiver adjustment, auto-deref
  for field access, unsafe checking (U001), checkpoint-1 arithmetic
  restrictions (P001–P004, decisions D-004), constant-index proofs (P005,
  D-057), L007 and L011.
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
* `HLet(HPatTuple)` lowers like a struct pattern (`lower_destructure`:
  bind/recurse per element, then `Destructure`).
* Phase 2a: `HTupleLit`/`HArrayLit` -> `MakeAggregate` (operands evaluated
  like struct-literal fields), `HArrayRepeat` -> `RepeatArray`, `HIndex`
  -> a `ProjIndex(i)` place (or a temporary + projection for a value
  base), `HMakeSlice` -> `MakeSlice(ptr, start, len)` over the reference
  operand, `HRawAddr` -> `RawAddr(place)`, `HBitCast` -> `BitCast`,
  `HCoerce("ptr")` -> `Cast`. Tuple `==`/`!=` is expanded into per-element
  `BinOp`s joined by `and`/`or` (D-059); CIR `BinOp` never sees a tuple.
* Phase 2b (D-068, D-070): `HMakeEnum` -> `MakeEnum`.  `HMatch` lowers the
  scrutinee once (a place by value or by reference, or a temporary), then
  per or-free alternative a chain of tests (`Discriminant` + `eq`, `eq` for
  literals, branching to the next alternative) and the binding code
  (`bind_pattern`), then a jump to the arm body; all alternatives of an arm
  initialize the same pre-declared binding locals; the last alternative of
  the last arm is not tested (exhaustive).  By value, a non-copyable
  payload is moved out whole (`Move(e.<k>)`, consuming `e`), an enum
  variant with a copyable or no payload is consumed by `Destructure(e,
  variant=k)`, a linear value under `_` is `Discard`ed (L006); by
  reference, bindings are `Ref`s.  Test and binding reads of the
  scrutinee carry its span.  `HIndexGet` / `HSliceGet` / `HIntConvert` /
  `HCheckedArith` become explicit range tests around `IndexRef` /
  `MakeSlice` / `Cast` / `OverflowOp`, joined into an option temporary.
  `let` patterns go through the same `bind_pattern` (no tests).
* Struct and tuple patterns record each `_` part in `Destructure.wild_spans`
  (field index -> the `_`'s span), so a linear part left to `_` is L006 at
  that `_`, once per arm, while the other reads and moves of a match
  scrutinee keep the scrutinee's span.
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
and tuple locals, per field path, and for arrays of non-copyable values
(up to `types.MAX_TRACKED_ARRAY_LEN` elements) per element (`ProjIndex` is a
path element like `ProjField`, D-057): `Uninit`, `Live`, `Moved`,
`Partial(moved paths)`.
Opaque nodes (arrays of more than `MAX_TRACKED_ARRAY_LEN` non-copyable
elements, nesting deeper than `linearity.MAX_NODE_DEPTH`) have no child
nodes: assigning a strict part needs the node `Live` (L002) and changes no
status (L005 for a linear part); moving a strict part of one holding
linear values is D003 (D-064).
`Destructure` reports the live linear parts it would drop grouped by the
`_` that left them (`wild_spans`), else at its own span.
Join of differing states: L004 at loop headers (back edge disagrees with
entry), L003 elsewhere (at `merge_span`); after reporting, the joined state is
an error-suppressing `Conflict`. `Moved` and `Uninit` join silently. A Move of
a non-Live place: L002. Assign to a Live linear place: L005 (an Assign
directly after `StorageLive` is initialization). StorageDead of a (partly)
Live linear local: L001. `Discard`/`Destructure` of linear Live parts: L006.
Affine locals (`&mut T`) get L002 on use-after-move but no L001/L003/L004/L005.
Enums are leaf nodes (D-070): a payload place `e.<k>` is part of `e`'s node
(reads need it live; moving a non-copyable payload out consumes `e`);
`Destructure(e, variant=k)` consumes an enum whose variant `k` has a
copyable or no payload, anything else is a contract violation (I001);
`Discriminant(e)` is a read.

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
`MakeSlice` holds the loans of its pointer operand (a slice borrows like
the reference it was made from, D-058); `RawAddr` (`.ptr` of an array) and
casts to raw pointers create or keep no loan and are checked as reads.
`MakeEnum` holds its payload's loans, `IndexRef` (`xs.get(i)`) those of its
pointer, `Discriminant` is a read; a payload place `e.<k>` overlaps `e`
(prefix rule) and the binding `Ref`s of a by-reference `match` are ordinary
loans (D-069).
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
* Integers: `iN`; `bool`: `i1`; `f32`/`f64`: `float`/`double` (plain IEEE
  ops, ordered compares except `!=` = `une`, no fast-math flags, D-056);
  `void`: `{}` in memory, no value in signatures (void functions return
  `void`); `never` returns are followed by `unreachable`.
* References and raw pointers (also `?*T`, null = `ptr null`): opaque `ptr`.
  String literals (`&[N]u8`, D-055): private constant arrays of N bytes plus
  a NUL; the operand value is a pointer to the first byte.
* Tuples: literal structs in declaration order; arrays: `[N x T]`;
  `ProjIndex(i)` is a GEP `[0, i]`; slices: `{ptr, i64}` (`ProjField` 0/1).
  `MakeAggregate` is an `insertvalue` chain; `RepeatArray` a store loop into
  the destination (no code for a zero-sized element); `MakeSlice` a GEP by
  `start` elements plus two `insertvalue`s; `BitCast` stores the source
  bits into the destination's memory at the destination's alignment
  (D-061); `ptr_add`/`ptr_sub` are GEPs by elements. No GEP is
  `inbounds` (spec 8.3: flags only for proven facts). Layout
  (`types.align_of` / `size_of` / `struct_field_order`) is shared with sema.
* Aggregates (arrays, structs, tuples, enums) larger than `codegen.INDIRECT_BYTES` (64) are never
  first-class values (D-065): copies are `llvm.memmove`, literals are
  stored per element, parameters are passed as a `ptr` the callee copies
  from on entry, results go through a leading `sret` pointer argument.
* Enums (D-067): the literal struct `{ iTAG, [n x iUNIT] }` of
  `types.enum_layout` (`{ iTAG }` without payload bytes); niche enums
  (`?&T`, `?&mut T`) and `?*T` are one `ptr`, null = `None`.  `MakeEnum`
  stores the tag and the payload into the destination (a scratch slot if
  the destination is behind a reference), `Discriminant` loads the tag (for
  a niche: `zext (icmp eq p, null)`), `ProjVariant` is a GEP to the payload
  area (the pointer itself for a niche).  `IndexRef` is a GEP into the
  array / slice data; `OverflowOp` calls `llvm.{s,u}{add,sub,mul}.with.
  overflow.iN`, whose `{iN, i1}` result is the `(T, bool)` tuple.
  A payload that is itself a pointer (`E!&T`, `??&T`, `P(*u8)`) is stored
  through the payload area addressed as `i8**` (`FunctionGen.typed_ptr`):
  llvmlite cannot spell a typed pointer to the opaque `ptr`.
* Structs: LLVM identified struct types named `struct.<Name>.<N>` (`N`: position in `Program.structs`, so the IR does not depend on what else the process compiled), fields
  reordered by descending alignment (stable) unless `repr_c` (decisions D-010);
  `ProjField(i)` maps through the reordering.
* Layout (`types.layout_of`: size and alignment in one pass) is cached on
  each struct (`StructType.layout_info`: field order, size, alignment) and
  enum (`EnumType.layout_cache`) the first time it is asked for, which sema
  does only once every type is complete (`layout_ready`, after T019), so
  layouts cost linear time even for `?`^80 `T` or struct chains whose
  fields share a type at every level.  The kind queries (`is_linear`,
  `contains_ref`, `contains_mut_ref`) visit each nominal type once per
  query for the same reason.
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
