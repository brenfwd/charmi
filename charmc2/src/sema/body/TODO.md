# sema/body/: checking a function body

Layer 5.  Depends on: layers 0-4, `sema/ctx`, `sema/tt`, `sema/query`, `sema/queries`, `sema/builtin`, `sema/resolve`,
`sema/tyexpr`, `sema/decl`, and the siblings it calls at the syntax kinds they own: `sema/pattern`, `sema/errset`,
`sema/closure`, `sema/generic`, `sema/iface`, `sema/consteval`, `sema/macro`.  Milestone 1 (parts 1-5), extended
through 3 (part 6).  Specification: chapters 2-3 (expressions, statements, types, coercions), 5.1-5.2
(arithmetic), 7 (unsafe); inventory sections 3, 5 and 6.

Owns the `checked` query: the one check of an item's code (a function, an instance, a constant's initializer or a
default, a test block, a derived member) into a typed tree, which it parks in `Pending` for `body`.  The `body`
query itself (take the tree, lower it) is `sema/wire`'s, which may import `lower/`.  The job's state and the door
the siblings call back through are `sema/ctx`'s.

The directory is several parts (below).  Each part deletes its own section when its acceptance passes; the last
one deletes this file.  The design is the module comment of `sema.body.job` (part 1 writes it from the text below
and keeps it true); every part implements its part of it and changes nothing else's.

## Design (the module comment of `sema.body.job`)

**The job.**  `checked(item)`: take the item's syntax (`ItemSource`) and scopes, its signature (`signature`, or
`instance` for an instance), make a `Cx` (`Mode.Const` for a constant or a default, `Mode.Template` when the item
is a generic declaration, otherwise `Mode.Code`), bind the parameters (a compile-time parameter of an instance
binds `Const` of its argument; of a template, its `TypeKey.Param`), check the body block against the result
`Expect` (site `Tail`), `finish`: park the tree in `Pending` unless the check failed, hand the
buffer to `db.report`, return the `Check`.  An instance of a template whose definition check failed reports
nothing of its own: it reads `checked(template)` and returns failed.  The check runs on a job stack segment of
`CHECK_STACK` (`Job.grow_stack_sized`).

**Inference: bidirectional and local.**  `value(at, want)` dispatches on the syntax kind: one function per kind,
exhaustive over `syntax.tree.NodeKind`, the same in every mode.  Kinds that use the expected type: integer, float
and char literals; `&[]`, `&[..]`, array and tuple literals; struct literals' fields; `.V` and `.V(..)`;
`Ok`/`Err`/`Some`/`None`/`Ok()`; closures; `if`, `match`, blocks and `loop` (into their arms, tails and `break`
values); `null`; a variant named as a function value.  Every other kind is inferred, then `convert(node, want)`.
There are no inference variables.  An unsuffixed literal infers as `comptime_int` / `comptime_float` (a folded
`Const`); it gets a run-time type at a conversion (the expected type), at an operator from the other operand, or at
a binding without a type (`i32` / `f64`).  Arithmetic on two compile-time numbers folds, then converts (T0401 when
the folded value does not fit, at the expression).

Where the specification lets something later decide a type, the decision is local to one construct and taken by
a fixed second pass over its parts.  Checking order is free: evaluation order is a node's child order, never the
order nodes were made.

| construct | rule | spec |
|---|---|---|
| `for i in a..b`, literal bounds | `usize` if the body indexes with `i`, else `i32`; read off the syntax before checking | 05:36 |
| closure without a result type | its tail or first `return`; `!T` when the body uses `?` | 03:188 |
| `match` arms that are only `Ok`/`Err`/`None`, no expected type | the first arm's type from the first later arm that has one; all constructors: `E!T` from the `Ok` and `Err` arms | 03:198 |
| `if`/`else` or `match` arms, no expected type | `&[N]T` and `&[M]T` join to `[]T` (the only join) | 03:198 |
| array literal, no expected type | elements join as above; `.V` takes its enum from the siblings | 03:198 |
| `&[]` with no expected type | T0002 | 03:198 |
| `impl fn` result | the first `return` or the tail's closure type | 03:190 |

**Coercions.**  One function, `convert(node, want)`: equal types give the node; `ERROR` on either side gives the
node and reports nothing; otherwise the first row of this table whose sites hold `want.why.site` makes one
`Convert` node (`implicit`), or the owner named does; no row: `cx.mismatch` (T0001).

| from | to | sites | node, owner |
|---|---|---|---|
| `comptime_int`, char literal | integer type holding the value | all | folded `Const` (T0401) |
| `comptime_float` | `f32`, `f64` | all | folded `Const` |
| literal | `distinct` / secret type | all | `Const` (T1103) |
| `never` | any | all | `Never` |
| `&[N]T` | `[]T` | all | `Cast` |
| string literal, `@embed_file` | `Str` | all | `Const` (T0403) |
| `&mut T` | `&T` | all | `Cast` |
| `dyn I` | `dyn &I` | all | `ViewUpcast` |
| `Range(T, a, b)` | `T`, a wider range | all | `Cast` |
| `T` | `?T` | all | `ToOption` |
| `&List(T)`, `&mut List(T)`, `&String` | `[]T`, `[]mut T`, `[]u8` | all | a `Call` of `as_slice`, `as_mut_slice`, `as_bytes` |
| `&"lit"` | `&[]u8`, `&Str` | all | `Static` |
| error enum, inferred set, `E!T` | the function's own inferred set | in a `!T` function | `ErrWiden`, `ResultWiden`: errset |
| `E2!T`, `Err(e2)` | `E!T` lifting `E2` | `Tail`, `Return`, `Arm`, `Arg` | errset |
| `?T` under `?` | in `E!U` with `@from(None)` | at the `?` | errset |
| end of an `E!void` body | `Ok()` | `Tail` of an `E!void` body | errset |
| closure, named function | `fn` type (with promise) | all | closure |
| `fn` type with a promise | the same without | all | `DropPromise` |
| `&x`, `&mut x` | `dyn I`, `dyn &I`, `?dyn I` | `Arg` only | `MakeView`: iface |
| `EnumLiteral` | enum | all, compile-time code only | `Const` |
| variant, `Some`, `Ok`, `Err` named | `fn` type | all | `Const` of the derived function |

`as` is not a coercion: `cast(node, to)` is the table of 03:194 (lossless only), T0402 otherwise.

**Places.**  `place(at, access)`: a local, field, index, dereference, a payload where tested, a static; mutability
from the binding and the path (`let`, a field of another module's linear struct, through `&T`); a value asked as a
place becomes `Temp`.  A place used as a value is a `Load` whose `Use` is `Copy` for a copyable type and `Move`
otherwise; a move the language forbids (L0106; a linear `a[i]`, I0002) is reported here; whether a value is used
after a move is `analysis/linearity`'s.

**Calls.**  The callee first: a function (`signature`), a generic (`generic/` infers the compile-time arguments
from the run-time arguments' inferred types and `want`; the call names an instance), a function value or closure
(`closure/`), a builtin (`sema/builtin` rows), a macro (`macro/`'s expansion, checked in place).  Arguments are
checked in source order against the parameters (site `Arg`).  Evaluation order: the receiver, then the arguments
left to right; for an indirect call the callee value or view first.  A `&mut` argument is `Borrow(Reserved)`
(two-phase, 4.4).  A linear operand evaluated before one that may leave early gets a hidden `Let` and a release
`Defer` (4.6).

**Method resolution.**  `x.name(args)`: when `x` names a type, `member(T, name)` gives an associated item (a plain
call, also `T.m(x, ..)`).  Otherwise `x` is checked as a place (a value gets a `Temp`) and `member(type of x, name)`
answers in the language's order (`resolve/`'s contract) with its steps.  The checker applies them as nodes: an
implicit `Deref` per `Deref` step, then the method's receiver form: `&Self` an implicit `Borrow(Shared)`, `&mut
Self` `Borrow(Reserved)` (T0602 on an immutable place), `Self` a `Load`; a linear receiver moves only when it is a
whole local (3.1).  `x.len` without a call, on a type whose `len` is a method and no field, is the call (09:17).  A
`Slot` on a `Dyn` receiver is a `View` callee; on a `Param` receiver a `Bound` callee (`BoundConst` for a
constant); `None(Unknown)` on an unbounded `Param` is `Duck` / `DuckMember`.  A `Builtin` is checked against its
row and becomes the row's `Op`, `Inline`, `Convert` or `Binary`; a `Macro` is expanded with the receiver as code;
`None(..)` is N0004 with the data `member` returned for the help.

**Statements and control flow.**  A block is a scope; a statement's value must be discardable (T0905, T0908
warnings; linear L0004; a variant alone T0108).  `let`/`var` with a type check the initializer against it,
without one infer it and default its literal.  Patterns (`let` patterns, `let .. else`, `is`, `match`) go to
`pattern/`.  `defer`/`errdefer` forms and their rules (T0803, T0806, L0201, L0205) are checked here; what runs
at each exit is lowering's, from the scopes.  `if` without `else` is `void` (T0801); a diverging expression has
type `never`; the statements after it are still checked.  `while` is `Loop` of `If`; `for` is `ForRange`, or
`Loop` over the iteration protocol's calls (T0811); `break v` only in `loop` (T0812).

**Templates (6.2).**  The definition check is the same walk in `Mode.Template`: each `comptime T: I` or `comptime
T: type` is its `TypeKey.Param` (bounded or not).  Reported in this mode: T0302, and every rule whose answer does
not involve a duck-typed value; a construct whose operand is duck-typed is checked only for what linearity needs.
`comptime if T.linear { @compile_error(..) }` is `Unavailable` and ends the walk for the linear case.  The tree
goes to `analysis/linearity` only (L0006), through `sema/wire`.

**How the siblings plug in.**  This directory calls `pattern/`, `errset/` and `closure/` at the syntax kinds
they own, passing `&mut Cx`.  They build their nodes with `cx`, bind locals with `cx.bind`, and check
sub-expressions with `cx.value`, `cx.block` and `cx.place`, which come back here.  `generic/`, `iface/`,
`macro/`, `comptime/`, `resolve/`, `tyexpr/` and `decl/` are reached through their queries and plain functions:
none of them needs `Cx`.

| syntax | owner | entry |
|---|---|---|
| `Is`, `match` arms, `let` patterns | `pattern/` | `check_pattern`, `exhaustive`, `compile` |
| `Propagate`, `Try`, `??`, `Ok`/`Err`/`Some`/`None` | `errset/` | `propagate`, `or_else`, `construct`, `coerce_error` |
| closure literal, call of a function value, `\|>` | `closure/` | `closure`, `call_value`, `coerce_fn`, `pipeline` |
| compile-time region | `sema/ctx` regions and the `Evaluator` | `enter_region`, `leave_region` |
| macro call | `macro/` (`expansion`), then this checker on the fragment | |
| type written in a body | `tyexpr/` when a type by syntax, else a region | |

**Diagnostics and recovery.**  A failed sub-expression is an `Error` node of type `ERROR`.  A rule that meets
`ERROR` reports nothing and gives `ERROR`.  A local whose initializer failed has the type `ERROR`.  A failed query
result (`FnSig.failed`, `InstanceSig.failed`, `Absent.Unknown`, a `Meaning.None` its owner reported) is used
silently.  Statements recover one by one.  Each diagnostic is reported where the walk finds it; the session
orders them by position.  The type family always carries both types and `want.why`.  A construct not implemented
yet is `cx.unimplemented(what)`.

**Memory.**  Frames, bindings, memos and temporary lists are in the check's `Scratch`, freed when the check
returns.  The tree is built over `Host.backing` and owns its lists; `park` keeps it.  Part 1 adds `Host.backing` (the
session's thread-safe general allocator) to `sema/queries`' `Host` and its test kit.  The
`Check`'s slices are in `db.keep()`.

**Type facts.**  The check owns a job-local `types.facts.Table` (`Cx.nominal`), filled lazily: `cx.ensure_facts(ty)`
asks `type_of_decl` for every nominal type in `ty` not yet in the table, closed over the types of its fields and
payloads, recording a type before visiting its fields (so a type that contains itself is visited once).  The
readers (`is_copyable`, `is_linear`, `write_type`) ensure first; a read of a type never ensured is a `Bug`.  The
precedent is rustc's `tcx.adt_def` / `type_of` and rust-analyzer's salsa queries, which a type question asks
directly; a generic facts source that asks the queries itself is a contract item in `sema/TODO.md`.

**What an edit invalidates.**  An edit inside a body changes only `item_body(f)`: `checked(f)` runs again (one
check), `error_set(f)` too when `f` infers its set (its users stay green when the set is equal), and `body(f)`
lowers the new tree.  Callers stay green: they read `signature` and `error_set`, never `checked` or `body`.  An
edit to a head changes `item_head(f)`: `signature(f)`, then the `checked` of each caller that read it.  Positions
are relative to the item, so every other diagnostic stays valid.

**Speed.**  300,000 lines a second per core: 10,000 lines in 33 ms, about 120,000 nodes (2.4 MB of records).  The
rough split: syntax walk and records 12 ms; queries (memo hits, warm engine) 10 ms; conversions and type helpers
6 ms; scopes and bindings 5 ms.  Nothing is allocated outside the scratch arena and the tree; no text is formatted
unless a diagnostic is reported.  `body.bench` measures it on the compiler's own sources at M1 and M3.

## Invariants (every part)

- One function checks a given node kind, in every mode.
- Evaluation order is fixed here, once, as the specification states it, and recorded in the tree's child order.
- Every diagnostic of the type family carries the two types and where the expected type came from.
- A part adds its kinds to the dispatch and its rows to the coercion table; it changes no other part's function.

## Fixtures (every part)

`fixtures/NAME.src` with the expected typed-tree dumps (`sema.tt.dump`) and diagnostics in `fixtures/NAME.expect`,
checked in-process by `fixtures_test` (part 1), one per expression or statement form, per row of the coercion
table and per literal-typing rule.  A fixture may declare the items it uses in the same file (no standard library
at M1).

The job function is `check(db, item, evaluator: dyn &Evaluator) Stop!Check`; `sema/wire` registers its own compute
of `checked` that calls it.  `provide(engine)` registers a compute whose evaluator stops as not implemented
("compile-time regions"), for the tests of this directory and its siblings; wire never calls it.

## Part 1, body-core (M1).  Needs: `sema/ctx`, `resolve` (`lookup`), `tyexpr`, `decl` (`signature`)

- [x] `job.charmi`: the design comment, `checked`'s job function `check` and the tests' registration
  (`provide(engine)`).  `sema/decl/sites.charmi`: `DeclSites` (`Sites`) over the queries.
- [x] `dispatch.charmi`: the `Checker` implementation; `value`/`place`/`block` exhaustive over `NodeKind`, every
  kind of a later part routed to `cx.unimplemented("KIND")`.
- [x] Blocks and scopes, `let`/`var` without patterns, names (locals through `cx.binding`; items through `lookup`:
  constants, functions as values), literals (integer, float, char, byte, bool, string, `null`) with their
  defaults, `return`, expression statements and what may be discarded, `unsafe` blocks, `convert` with the rows
  for literals, `never`, `&[N]T`, `&mut T`, `T` to `?T` and `Range` (`block`, `names`, `scalars`, `numbers`,
  `convert`).  A negative literal is `-` applied to one: part 2 (its T0401 for an unsigned type with it).
- [x] `fixtures_test.charmi` (fixtures `blocks`, `convert`, `literals`, `literal_rejects`, `names`,
  `statements`, each diagnostic worded as the installed compiler words it), `bench.charmi`.
- [x] Acceptance: fixtures for each form above; the run and reject cases of the type family that need only these
  forms; `body.bench` measured: 2,000 functions, 40,000 lines a pass in 35.4 ms (min 33.5 ms; 16,028 allocations,
  no leak), about 1.1 million lines a second on one thread (installed charmc, 2026-12-13, host load 15 on 16 cores).

## Part 2, body-ops (M1).  Needs: part 1

- [x] `ops.charmi`: unary and binary operators by operand class (integers, floats, bool, raw pointers, `distinct`
  operator sets and `.secret`, units), comparisons (T0006), `and`/`or`/`not`, wrapping operators (saturation is
  the `saturating_*` methods, part 5), `**` repetition (`a ** N` of any array; `Repeat` holds the array, lowered
  by `sema.lower.expr.repeat`), compile-time folding and literal adoption (`ops`, `opsets`, `opdiag`, `fold`,
  `operand`, `units`; the literal-to-`distinct` row with T1103 in `convert`; unit naming in `answers`).
- [x] `cast.charmi`: `as` (03:194, T0402) and the conversions of 3.6 for `distinct` types and units.
- [x] Acceptance: fixtures `ops_ints`, `ops_other` (per operator class), `distinct` (operator sets, units,
  secrets), `cast` (per `as` row), `repeat`; rejects `ops_rejects` (T0006, T0401, T0001), `distinct_rejects`
  (T1101-T1104), `cast_rejects` (T0402, T1104, T0401): every diagnostic's code, place, label, message and help
  equal to the installed compiler's on the same source (2026-12-13).  Not covered, owned elsewhere: a unit with
  `.scale` (`sema/decl` stops at "the scale of a unit"), products named by an alias or SI symbols
  (`sema/tyexpr` has no units in types yet), `[x] ** N` (array literals, part 3), the derived `==`'s
  field-privacy rule (needs `member`, part 5).  The derived `==` blockers (own `eql`, a field or payload that has no
  equality, unions, fns) are covered by `ops_rejects`.

## Part 3, body-place (M1).  Needs: part 1

- [x] `place.charmi` (with `access.charmi`, `words.charmi`): places and `Access` (T0601, T0602, L0106, I0002 for a
  linear `a[i]`), field and tuple access, index and slice (a non-`usize` index is T0001 in the words of 05:36, as
  the installed compiler reports it; T0012 is unused), deref, `&`/`&mut`, raw addresses (`raw_address`, for the
  cast `&x as *T`), `Len` and `xs.ptr`.  Fixtures `places`, `place_rejects`.
- [x] `literal.charmi`: struct literals (T0404, T0405, N0102, defaults as `Const` parts), tuple and array literals
  with their joins, `&[]` (a frozen `Static` when shared and constant), enum cases `E.V`, `E.V(..)`, `.V`, `.V(..)`
  (N0004, T0101, T0102, T0002).  `[x] ** N` is the operators' (an array value repeated).  Fixtures `aggregates`,
  `aggregate_rejects`.
- [x] `assign.charmi`: assignment, compound assignment (one evaluation of the place; T0006), `_ = e`, `_` as a value
  (T0106).  The `Assign` node carries the statement's syntax: fixture `assign_span` (origins).  Fixtures
  `assignments`, `assign_rejects`.  Compound assignment on a `distinct` type waits on the operator sets (part 2).
- [x] Acceptance: fixtures `places`, `place_rejects`, `aggregates`, `aggregate_rejects`, `assignments`,
  `assign_rejects`, `assign_span`, `other_module` (N0102, `pub mut` fields of another module's linear struct),
  each diagnostic worded as the installed compiler words it (probed).  The fixtures read imports through the
  resolve kit's `module_items` (the queries kit builds no import graph).

## Part 4, body-flow (M1).  Needs: part 1

- [x] `flow.charmi`: `if`/`else` (T0801, arm types, the joins), `loop`, `while` (T0805), `for` over ranges with
  the counter rule (05:36), `break`/`continue` with values (T0802, T0812), `never` typing.  Fixtures `flow_if`,
  `flow_loops`, `flow_rejects` (wording as the installed compiler's; its T0001 for `break v` in `while`/`for`
  is T0812 here).  The `usize` branch of the counter rule was checked with indexing stubbed (`xs[i]`,
  `xs[i + 1]`, `xs[2..i]` give `Range(usize, 0, 5)`; a body that binds `i` again, `i32`).
- [x] `defers.charmi` (`defer` is a keyword): the forms, `defer let`, T0803 (through `sema/ctx`'s defer
  frames: `Cx.enter_defer`, `innermost_defer`, `defer_left_by_jump`, which errset's `?` reads too), T0804,
  T0806, L0201, L0205, L0206; `defer let` of `?T` (the `consume` row with `T`'s release) and with a
  release method taking `&self` / `&mut self` (T0602 on a `let`).  Fixtures `defers`, `defer_rejects`.
- [x] `convert`'s mismatch helps the installed compiler gives for a one-byte string literal where an
  integer is expected and for a `for` counter over untyped bounds (shown as its integer type).
  Fixture `flow_rejects`.  A `var` local is mutable in the tree (the index marks it by its kind).
- [x] Fixtures that waited on parts 3 and 5: `flow_counter` (the `usize` counter and its help); `defers` (`defer f(x)`,
  `defer _ = f(x)`, `errdefer x.close()`), `defer_rejects` (T0803 out of a deferred call with its second label, L0004
  with the `defer` label, L0206 of a deferred call's result).  `?` inside a deferred call waits for errset.
- Acceptance: fixtures per form and per defer rule; the reject cases of those codes.

## Part 5, body-call (M1).  Needs: parts 1 and 3, `sema/builtin`

- [x] `call.charmi`, `callee.charmi`: direct calls, value calls, associated and module-path calls, argument
  checking (T0101, T0102), defaults, evaluation order, `Reserved` borrows, `unsafe` and `extern` functions
  (F0001).  Fixtures `calls`, `call_rejects` (wording probed against the installed compiler).
  The release of operands evaluated before an early exit (4.6: `early.charmi`, a hidden `Let` and release `Defer`
  of a linear operand before a later one that may leave: `?`, `return`, `break`, `continue`; L0001 without a
  release method; fixtures `calls`, `call_rejects`).  Calls through closure values and closure literals as arguments
  are done (`sema/closure`; fixtures `closure_calls`, `closure_rejects`).  Left: T0109 (its wording is not probed; a
  closure whose types do not fit gives T0001); the same release for the operands of struct, tuple and array
  literals (`literal.charmi`); calls of generic functions, macros, `!T` and `impl` results (part 6).
- [x] `method.charmi`: method calls through `member` and its steps (receiver forms, T0103, T0602 naming the
  method, N0004, I0002 on scalars), `x.len` as a call.  Left: `Slot` (`View` callee), `Bound` and `Duck`
  (templates), method macros.
- [x] `numeric_rows.charmi`: the `distinct`, secret and number rows `raw` (T1104 on a secret), `declassify` (its
  reason, T1104), `from` (the base value; T1103 for a run-time value on a niche type), `try_from` on integer, float,
  enum and distinct types (T0001 words), primitive heads (`u8.try_from(x)`, I0002 for a missing name), T1102/T1104/I0002
  for a method a `distinct` type lacks, `D.from(..)` and `D.try_from(..)` through a `distinct` constant, T1103
  for the niche and a run-time value.  Fixtures `builtins`, `builtin_rejects`.  `declassify` also takes
  receivers `DistinctInt` in `sema/builtin`'s row.
- [ ] `builtins.charmi`: rows of `sema/builtin`'s method table for numbers, options, results, hand-backs
  (`or_dispose` with its release callee), arrays and slices, raw pointers; fixtures `builtins`,
  `builtin_rejects`; the rows with a closure argument (`map`, `ok_or_else`, `consume`, `map_err`,
  `or_else_back`: `closure_args.charmi`, fixtures `closure_builtins`, `closure_builtin_rejects`; `or_else_back`
  has no fixture and its words are not probed).  Left: vector and mask rows, `BaseValue`, `Lane` and the vector ones; the `Const` intrinsic rows and the `Host` ones (`Callee.Fn` of the host's
  function reference); `Callee.Intrinsic` for the std declarations that name an intrinsic.
- [x] `builtin_calls.charmi` (+ `builtin_words`, `builtin_enums`, `builtin_memory`, `builtin_node`): `.BuiltinCall`
  of `sema/builtin`'s rows: N0001 (unknown, removed), T0101 per row (wording probed), F0001, C0003 in run-time code,
  `@in_comptime` (`Const true` in a region or constant, else a `Builtin` call), `@compile_error` (C0005) and
  `@compile_warning` (C0006) reported where checked, `@field` (a place; N0003, T0007, C0003), `@tag_of`,
  `@payload_of`, `@bit_cast` (T0402), `@comptime_alloc` / `_free` / `_slice`.  Fixtures `builtin_calls`,
  `builtin_call_rejects` (body), `builtins` (wire).  Left, each a named stop: `@This`, `@type_of`, `@call`,
  `@caller_span`, `@compile_error_at`, `@embed_file`, `@embed_dir`, `assert_free` (types and spans as values, named
  arguments, files); a computed message, field name or variant number (needs compile-time values here); `@bit_cast` of
  an untyped constant (T0002 rule); the C0005/B0101/T0109 `@thread_spawn` notes (generic calls); `sema/lower` has no
  case for `Callee.Builtin`, and the interpreter's host does not answer it yet.
- Waiting fixtures of parts 3 and 4: `defer f(x)`, `defer _ = f(x)`, `errdefer x.close()`, T0803 out of a
  deferred call, L0004 and L0206 of a deferred call's result (`defers`, `defer_rejects`); `flow_counter`.  A compile-time builtin the interpreter's `Host` recognizes
  (`@comptime_alloc`, `@comptime_free`, `@comptime_slice`, `@compile_error`, ..) and a `Host` intrinsic row are
  written as `Callee.Fn` of the function reference the host names (10.2, 10.3.4 rule 5), never
  `Callee.Builtin`; a `Const` intrinsic row folds to a `Const` node here.
- `or_dispose` on `(E, B)!T` with a linear `B`: the `Inline(OrDispose)` call gets a second argument, the function
  value the checker resolves for an explicit `b.deinit()` on `B` (a derived `deinit` included: the callee a
  written `.deinit()` call would get).  With a free `B` there is no second argument.  Lowering emits the call and
  looks nothing up.
- Acceptance: fixtures per call form, receiver form and builtin row; the reject cases of those codes.

## Part 6, body-std (M3).  Needs: parts 1-5, `generic`, `iface`, `closure`, `comptime`, `macro`

- Generic calls (instances), template mode, compile-time regions through the `Evaluator`, `comptime if/for/match`
  (the taken branch checked, names resolved in the others), `for` over iterators and the other protocols (T0811),
  the `List`/`String`/`Str` coercions, `expect`, `select` and `measure` as calls of their library items, macro
  call sites.
- NOT DONE (needs `comptime` for the stack size and `generic` calls of a `comptime F` parameter; `sema/closure`
  checks the literal but nothing reads the attribute yet): a closure passed to a function whose parameter carries `@thread_spawn(kind, ..)`: C0005 and the B0101 note
  name the function the user called (`std.thread.run_owned`, `Job.spawn_future`, `Scope.spawn`), not
  "thread.spawn" or "a thread of the enclosing scope" (the installed compiler gets this wrong); fixtures
  `c0005_run_owned_loan` and `b0101_loans_hold_local`.
- Acceptance: all run and reject cases of the type family; the standard library checks.

## Order

Part 1 first (it lands the dispatch every other part fills in).  Then parts 2, 3 and 4 in parallel, beside
`pattern/` and `errset/` (M1 part); part 5 after part 3.  Part 6 at M3, after `generic`, `iface`, `closure`,
`comptime` and `macro`.

## Acceptance for the directory

- Every part's acceptance; the run and reject cases of the type family that need no standard library (M1), then
  all of them (M3).
- Speed: at least 300,000 lines of bodies a second per core on the compiler's own sources.

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`charmc2/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a bare variant argument before a closure bound beside explicit type arguments": not handled yet (generic_call); owner: `sema/body`.
- "`comptime for` over `.enumerate()` with a pattern that is no pair": not handled yet (region); owner: `sema/body`.
- "`comptime for` over a value that is not a constant array": not handled yet (region); owner: `sema/body`.
- "`comptime for` with a one-name pair": not handled yet (region); owner: `sema/body`.
- "`comptime for` with a pattern that is no name": not handled yet (region); owner: `sema/body`.
- "`comptime for` with an empty pair": not handled yet (region); owner: `sema/body`.
- "`comptime for` with more than a pair": not handled yet (region); owner: `sema/body`.
- "the operations of code in a build without `std.meta`": the served `std.meta` types are absent (code_ops); owner: `sema/body`.
- "`defer let` of a generic method": not handled yet (defers); owner: `sema/body`.
- "`defer let` of a type whose release fails": not handled yet (defers); owner: `sema/body`.
- "`impl fn` results": not handled yet (job); owner: `sema/body`.
- "a `$` at the end of a quote": not handled yet (quoted); owner: `sema/body`.
- "a `$` before this in a quote": not handled yet (quoted); owner: `sema/body`.
- "a closure bound for a later run-time argument beside explicit type arguments": not handled yet (generic_call); owner: `sema/body`.
- "a compile-time intrinsic with this result": not handled yet (host_call); owner: `sema/body`.
- "a compile-time value that is no type, written as a type": not handled yet (block); owner: `sema/body`.
- "a computed `@compile_warning` message": not handled yet (builtin_calls); owner: `sema/body`.  (A computed `@compile_error` message is deferred to the run.)
- "a computed field name that is not a string": not handled yet (builtin_calls); owner: `sema/body`.
- "a computed variant number": not handled yet (builtin_enums); owner: `sema/body`.
- "a declaration where a value is expected": not handled yet (dispatch, typevalue); owner: `sema/body`.
- "a default method called with no argument to take `Self` from": not handled yet (generic_call); owner: `sema/body`.
- "a macro argument that is a list of code": not handled yet (macro_call); owner: `sema/body`.
- "a macro argument that is not a string literal": not handled yet (macro_call); owner: `sema/body`.
- "a macro that no file writes": not handled yet (macro_call); owner: `sema/body`.
- "a method named without a call": not handled yet (method, place); owner: `sema/body`.
- "a module called": not handled yet (call); owner: `sema/body`.
- "a module named as a value": not handled yet (names); owner: `sema/body`.
- "a module or a built-in name called": not handled yet (call); owner: `sema/body`.
- "a module or a type member named as a value": not handled yet (modpath); owner: `sema/body`.
- "a part of a declaration where a value is expected": not handled yet (dispatch); owner: `sema/body`.
- "a pattern where a value is expected": not handled yet (dispatch); owner: `sema/body`.
- "a release method whose receiver is no `Self` or reference to it": not handled yet (defers); owner: `sema/body`.
- "a repetition count known only while compile-time code runs": not handled yet (ops); owner: `sema/body`.
- "a repetition over no slice of code": not handled yet (quoted); owner: `sema/body`.
- "a repetition that does not close in a quote": not handled yet (quoted); owner: `sema/body`.
- "a repetition that does not end in `*`": not handled yet (quoted); owner: `sema/body`.
- "a splice of a capture": not handled yet (quoted); owner: `sema/body`.
- "a splice of a compile-time value": not handled yet (quoted); owner: `sema/body`.
- "a statement where a value is expected": not handled yet (dispatch); owner: `sema/body`.
- "a tuple pattern of another length": not handled yet (foreach); owner: `sema/body`.
- "a tuple pattern over an item that is no tuple": not handled yet (foreach); owner: `sema/body`.
- "a variant number written in another base": not handled yet (builtin_enums); owner: `sema/body`.
- "a view made from another view": not handled yet (view); owner: `sema/body`.
- "an array longer than 2^64 elements": not handled yet (ops); owner: `sema/body`.
- "an associated item named as a value": not handled yet (literal); owner: `sema/body`.
- "an associated item named without a call": not handled yet (place); owner: `sema/body`.
- "an enumerated `for` whose pattern is no pair": not handled yet (foreach); owner: `sema/body`.
- "an intrinsic call with this parameter": not handled yet (host_call); owner: `sema/body`.
- "an intrinsic call with this result": not handled yet (host_call); owner: `sema/body`.
- "an item no file declares, as a value": not handled yet (names); owner: `sema/body`.
- "an item no file declares, called": not handled yet (call); owner: `sema/body`.
- "associated items and macros called": not handled yet (call); owner: `sema/body`.
- "associated items, variants and macros of a type value": not handled yet (method); owner: `sema/body`.
- "calling an associated constant": not handled yet (view); owner: `sema/body`.
- "calls of `impl fn` results": not handled yet (callee); owner: `sema/body`.
- "calls of this kind of item": not handled yet (call); owner: `sema/body`.
- "checking this kind of item": not handled yet (job); owner: `sema/body`.
- "compile-time functions called with a macro's values": not handled yet (generic_call); owner: `sema/body`.
- "compile-time integers wider than 128 bits": not handled yet (cast, ops); owner: `sema/body`.
- "compile-time parameters of a default method": not handled yet (generic_call); owner: `sema/body`.
- "deferred calls with a computed result": not handled yet (generic_call); owner: `sema/body`.
- "deferred calls with computed parameters": not handled yet (generic_call); owner: `sema/body`.
- "deferred calls with parameters left to defaults": not handled yet (generic_call); owner: `sema/body`.
- "`@embed_file(fetch = ..)`": a fetched file is not handled yet (embedded); owner: `sema/body`.
- "`@embed_dir` in a macro expansion": the scan reads the macro body but the table is keyed by the call site (embedded_dir); owner: `sema/body`.
- "the build step of `@embed_dir`": `build`, `inputs` and `env` options are not run (embedded_dir); owner: `sema/body`.
- "`@embed_dir` in a program that does not import `std.embed`": the `Dir` type is looked up in the loaded `std.embed` (autoloaded; reached only if it is missing); owner: `sema/body`.
- "an `@embed_dir` the load stage did not find": the call came from a spliced path the scan did not see (embedded_dir); owner: `sema/body`.
- "an `@embed_file` the load stage did not find": the load-stage scan sees literal paths only (embedscan); owner: `sema/body`.
- "for try": not handled yet (flow); owner: `sema/body`.
- "generic functions as values": not handled yet (names); owner: `sema/body`.
- "inline for": not handled yet (flow); owner: `sema/body`.
- "items without syntax": not handled yet (job); owner: `sema/body`.
- "library forms": not handled yet (dispatch); owner: `sema/body`.
- "members of a type function called by name": not handled yet (generic_call); owner: `sema/body`.
- "nested repetitions in a quote": not handled yet (quoted); owner: `sema/body`.
- "or_dispose of a generic type": not handled yet (builtins); owner: `sema/body`.
- "or_dispose of a linear part that is no named type": not handled yet (builtins); owner: `sema/body`.
- "or_dispose of a linear part without a release method": not handled yet (builtins); owner: `sema/body`.
- "test blocks with parameters": not handled yet (job); owner: `sema/body`.
- "the file of a `Span`": not handled yet (place); owner: `sema/body`.  The line and column of a `Span` read 0 (it is not placed in its file), so `expect` failures name no line.
- "this built-in method's arguments": not handled yet (builtins); owner: `sema/body`.
- "this built-in method's result": not handled yet (builtins); owner: `sema/body`.
- "this kind of item as a value": not handled yet (names); owner: `sema/body`.
- "this pattern in a `for` over a range": not handled yet (flow); owner: `sema/body`.
- "this pattern in a `for` over a sequence or an iterator": not handled yet (foreach); owner: `sema/body`.
- "units of measure": not handled yet (dispatch); owner: `sema/body`.
- "variants and associated items on a value": not handled yet (method); owner: `sema/body`.
- "a test with a parameter of no known type": not handled yet (job); owner: `sema/body`.
- "`expect` without std.testing in the program": not handled yet (expect: N0001 at the keyword, specification 7.5); owner: `sema/body`.
- "an annotation type that is not a struct": not handled yet (annotations); owner: `sema/body`.
- "an annotation argument that fills no field": not handled yet (annotations); owner: `sema/body`.
- "an annotation argument beyond its fields": not handled yet (annotations); owner: `sema/body`.
- "an annotation field with a default": not handled yet (annotations); owner: `sema/body`.
- "an annotation without a field that has no default": not handled yet (annotations); owner: `sema/body`.
- "an annotation text that is not plain": not handled yet (annotations); owner: `sema/body`.
- "a large annotation number": not handled yet (annotations); owner: `sema/body`.
- "an annotation argument that is not a literal": not handled yet (annotations); owner: `sema/body`.
