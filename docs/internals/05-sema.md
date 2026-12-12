## Sema (resolve + sema)

Sema is the largest stage.  It takes the AST of every module of the program and produces a typed, desugared HIR
(`sema/hir.charmi`), the types (`sema/types.charmi`) and the lists tools read.  It also evaluates all comptime code,
expands macros (see "Macros") and reports every error that does not need a control-flow analysis.  This chapter is the
map; each module's header comment says what its functions do.

### Shape of the code

- `frontend/resolve.charmi` (with `frontend/resolve/`) builds the module graph and binds names; it runs before sema.
- `sema/run.charmi` is the phase driver.  `check_program(ds, ast, tk, resolve, entry, search_path, mode, out)` moves the
  compile's `Diagnostics`, `Ast`, `Resolve` and `TokenArena` into a `Checker`, runs `run_phases`, builds the
  `HProgram` (`build_hprogram`) and hands everything back in a `Program`: the `Types`, the `Hir`, the `HProgram`, the
  comptime `Values` and `ConstValue`s, and `Tools` (the lists the language server reads).  `SemaMode` carries what
  differs per command: the test roots and whether to generate the test runner, `check_all`, `bench`, `fuzz`, the leak
  check level, the optimization level and the target (`TargetInfo`, read by `std.target`, `@target_features`,
  `cpu_has`).
- `sema/state.charmi` is `Checker`, the state of the whole check, grouped in sub-structs (`ck.v` flags, `ck.syms`,
  `ck.insts`, `ck.mac`, `ck.ct`, `ck.scopes`, ...).  `sema/body.charmi` is `BodyChecker`, the state of one function
  body: its scopes, loop and topic contexts, captures, comptime floor.  Every method is a free function
  `fn f(ck: &mut Checker, ..)` or `fn f(ck: &mut Checker, bc: &mut BodyChecker, ..)` in a topic module (`calls`,
  `methods`, `coerce`, `control`, `stmts`, `matching`, `closures`, `error_sets`, `templates`, `interfaces`, ...), so
  no function holds a reference into the arenas across a call.
- Everything is addressed by `u32` ids: `NodeId` (AST), `hir.ExprId` / `hir.FnId`, `SymId`, `ModId`, `TypeId`,
  `ScopeId`.  `ids.NONE` is "no id".

### Phases

`run_phases` checks every module of the graph in this order.

0. Module-level macro calls, per module, imports first (`expand_module_macros`); then pending imports are bound and
   the public names of nominal types collected.
1. Items (`phase1_module`): attributes and item kinds.
2. Constants: `eval_const` per module in source order creates struct, enum and interface types and folds constants;
   then associated constants, field defaults, module-level `comptime { }` items, and the layout checks (recursive
   structs, T0504 sizes).
3. Signatures: `collect_module_fns`, then `declare_fn` / `declare_extern` for every function, the tests of the test
   roots (`collect_tests`), declared satisfaction (`drain_satisfies`), the `main` checks, extern-name agreement
   (`check_extern_names`: F0105).
4. The generic pre-check of `pub` generics (`run_prechecks`).
5. Bodies (`check_bodies`), then `drain_worklist`: members of constructed types and standard-library or dependency
   functions that were reached.  Then the inferred error sets are resolved, `@recursive` results checked, test sets
   checked (X0003), the test runner built, and the `Env` start-up function built.
6. `check_unread_groups`: raw brace arguments no phase read (see "Macros").
7. `emit_untaken_errors`: the name errors found in untaken branches.

Functions of the standard library and of dependencies are checked on demand (`sema/lazy.charmi`): a body is checked
when something reaches it.

### Resolve

`resolve(env, r, ds, ast, tk, search, module, path, extra, implicit)` returns the entry's `ModId`.  It builds one
`ModuleScope` per module in `Resolve`: `setup_entry` gives the entry its module path (`locate`; else, in a package
directory, that package plus its stem; else its stem); then breadth first, per module, `check_package_decl` (N0202) and
`plan_import` per `import` (an `ImportPlan`: module, item, star-module, star-package, or failed after N0201), loading
the modules each names (`find_module` -> `load_module`, keyed by module path and real path; a loaded file's module
path is always the path `locate` gives it; N0205 when a file shadows another, K0301 for an unreadable one).  Once every
module is loaded, `assign_display_names` chooses the names that qualify symbols, `define_module_names` defines each
module's declarations (N0002 for a duplicate), and the imports are bound: `bind_module_import`, `bind_item_import`
(N0001, N0101, N0203), `bind_star_import`, and failed imports last (`bind_failed_import` binds the name to nothing, so
its uses do not cascade).  Each offending import is reported once.

- Lookup of an unqualified name (`lookup_unqualified`) is: declarations and module imports, then single-item imports,
  then on-demand candidates, which never supply a built-in type or variant name (`is_builtin_name`).  An ambiguous
  on-demand name is N0204, once per use, and becomes an error symbol every site treats as already reported.  The
  prelude (`resolve/prelude.charmi`) supplies `List`, `Map`, `Set`, `String`, `Str`, `Allocator`, `AllocError`,
  `IoError`, `fmt` and (in a file with a `test` block) `testing` when nothing else binds the name; the parser records
  which of them a file spells so only those modules are loaded.
- Visibility is `visible_from(sym, module)`: `pub`, or `pub(package)` in the same package directory (`same_package`;
  every standard-library module is one package, `is_std_module`).  Fields are checked by `field_visible` (N0102); a
  `.Variant` shorthand of an enum the current module cannot name is N0101 (`check_variant_visible`).  A struct or enum
  is `exported` when a `pub` constant of its module names it, `package_exported` for `pub(package)`; L0103 asks whether
  the current module `owns` a type (it defines it, or the type is `pub destructure`).
- Link names are `charmi.` plus the module's link prefix and the qualified name (`resolve.link_name`).
- Source roots, dependencies, the lock file and the package cache are the project layer (`build/project/`,
  `build/deps/`): they decide which file a module path names, per package (`SearchPath.view_for`), and are described in
  "The package graph".

### Types

`Types` is one arena per compile.  A `TypeId` indexes `Types.kinds`, a `Ty`: `Int`, `Float`, `Bool`, `Void`, `Never`,
`ComptimeInt`, `ComptimeFloat`, `TypeT`, `Meta` and `Ast` (the macro value types), `Range`, `Ref`, `RawPtr`, `Tuple`,
`Array`, `Vector`, `Slice`, `Fn`, `Dyn`, `LinearDyn`, `Erased`, `Param`, `Interface`, `Struct` and `Enum`.  Structural
types are hash-consed, so `==` on ids is structural equality; nominal types (`Struct`, `Enum`, `Interface`, `Param`)
are made fresh and compare by id, their records living in `structs`, `enums`, `ifaces` and `params`.  `?T` and `E!T` are
memoized built-in enum instances (`layout_checks.charmi`); `?*T` is a raw pointer with a null niche that the
`variant_*` helpers treat as `Option(*T)`.

The type evaluator (`type_eval*.charmi`, `type_path.charmi`, `eval_type`) turns a type expression into a `TypeId`:
primitives, `Self`, `&T`, `&mut T`, `*T`, `[N]T` with a compile-time `usize` length, `[]T`, `[]mut T`, tuples, `fn(..)
R`,
`?T`, `E!T`, `Range(T, lo, hi)`, `Vector(N, T)`, `dyn I`, `linear dyn I`, `Ast(K)`, and constructor calls of comptime
type functions.  A `!T` result with no written error type is `Result(T, f.Error)`, resolved later (see "Error sets").

Notes on particular types.

- A reference field is allowed in a struct or enum payload; a type holding a `&mut` is affine (`is_view`,
  `contains_view`).  `[]mut T` is affine and coerces to `[]T`; `&mut [N]T` coerces to `[]mut T`.
- `Range(T, lo, hi)` is a type whose values stay inside the bounds.  Coercion into one is `HCoerce(kind="range")`,
  marked
  `checked` when the value may leave the bounds (P0002 on the CIR); `decay` turns a `Range` value into its integer at
  every operator, method argument, index, `as` and `for` bound.  A counter of constant bounds has the type
  `Range(T, lo, hi)`.  `X.Index` (`index_type`) names the range of valid indexes of an array.
- `linear dyn I` carries `{ data, alloc, vtable }`; its allocator is std.mem's `Allocator`, so every type walk treats it
  as a view that holds the box's allocator loans.
- Structs have `repr(c)` and `packed` layouts and unions: `struct_layout_info` records field offsets.  C-ABI function
  types (`extern "c" fn(..) R`) are `FnTy` with `c_abi`; `?extern "c" fn` has the null niche.  `check_ffi_type` decides
  which types an extern or `@export` signature may use (F-codes), memoized once layouts are final.
- A `Vector(N, T)` is structural; every vector operation is one `HVectorOp` (operators, lane reads and writes, methods,
  casts).  Vector conditions, `for` and `match` over vectors, and `&v[i]` have their own T-codes (T1002-T1004, T1009).

### The HIR

`HProgram` is what lowering reads.  Its lists are the functions to lower, the comptime-only functions and templates'
instances (for tools), the pre-check functions (`prechecks`, checked but never compiled), structs, enums, vtables
(`vtables`, one per (type, interface)), externs, tests and the test runner `charmi:test_main`.  `HProgram.lowerable` is
false when sema left an error to one of the no-panic obligations that lowering cannot go past.  A few contracts that
lowering relies on:

- A string literal is `&[N]u8`.  `HIntLit.is_char` marks char and byte literals: typed `u32` and `u8` constants with no
  implicit conversion, which `as` converts when the value fits.  A `never`-typed operand makes its expression `never`,
  possibly as an `HBlock` that first evaluates the operands before it.
- `e?`, `try e`, `is_some()` and `opt ?? alt` are desugared into `HMatch`, whose `match_span` is the `?` or `??` token
  so lowering's join and L0002 point there.  Desugaring locals have names starting with `$` (`hir.is_internal_local`)
  and no message may show them.
- `for` is `HFor` of a `kind` (`hir.ForKind`: `range`, `array`, `view`, `mut`, the iterator forms below, `tokens`)
  that binds by `mode` (`hir.BindMode`); a `comptime for` is unrolled into `HUnrolled`.  `defer` is `HDefer`.  A `for`
  whose iterable always diverges becomes an `HBlock` that only evaluates the head.
- A closure is converted at its literal: its captures become the fields of a fresh `StructType` with `closure:
  ClosureInfo` (signature, `self_kind`, capture modes, the call function), and its body is a separate `HFunction`
  checked by a nested `BodyChecker`.  `closure_to_fn` is the spec 3.3 coercion to a `fn` value (L0105 for a linear
  capture).
- `HBinary.op` is a `hir.BinOp` and `HUnary.op` a `hir.UnOp`: the source operator resolved to the operation on its
  operand type (`+` on floats is `FAdd`, `p.add(n)` is `PtrAdd`, `and` is `LAnd`); CIR's `BinOp`, `UnOp` and
  `OverflowOp` hold the same enums, and the dumps print `spelling()` (`add`, `fadd`, `land`).  Arithmetic `HBinary`
  keeps its `op_span`, and the written operator and a help line when it came from a compound assignment.
  `saturating_*`, `shl_wrapping` and `min` / `max` / `clamp` are `HIntOp`.  Sema folds constants and
  reports the obligations no range can discharge (P0102 for a constant zero divisor, P0103 for `MIN / -1`, P0104 for a
  constant shift amount outside `[0, bits)`); the range analysis on the CIR handles every other P0101-P0104.
- `HCoerce` has a `kind` per coercion (`hir.CoerceKind`: `ptr`, `range`, `slice_shared`, `view_shared`, `never`,
  ...); `HMakeView`, `HUpcast`, `HCallView` and `HViewConst` are the `dyn` forms; `HReflect`, `HTypeValue`, `HQuote`,
  `HMeta`, `HComptimeBuiltin`, `HIntrinsicCall` and `HOpaque` appear only in comptime code and generic pre-checks.

### Checking bodies

- **Names and calls.**  Every unqualified module-level name goes through `lookup_name(name, span, hygiene)`. 
  `import_of`
  recognizes a module path (`util`, `m.sub` through a `pub import`, a module an `import pkg.*` supplies) and every name
  position handles `util.x`: values and calls, types, constant patterns.  A callee that is a function without a call is
  `HFnRef` (not for externs, `unsafe fn`s or `main`); calling a non-function value is `call_value`: an `HCallIndirect`
  for
  a `fn` value, `call_closure`, or an ordinary method call when the value has a `call` method.  Calls that fail still
  check their arguments, so an error never cascades.
- **Mutability and uniqueness.**  `place_mutability` decides T0601 and T0602 (including `&mut`s held behind a `&`);
  fields of a linear struct of another module are read-only.  A call argument going to a `&mut T` parameter stays a
  place and lowering reborrows it (`arg_to`); `shared_reborrow` is the `&mut T -> &T` coercion that leaves its source
  usable.
- **Error sets.**  A `!T` return type is `Result(T, f.Error)` with an `EnumType` whose `error_set: ErrorSetInfo` lists
  the
  `sources` the body adds (`error_sets.charmi`): `try` widens the operand's error, `coerce` widens an error enum or set
  into the function's own, and `error.Name` and `.Name` build `HErrorName`.  Bodies are checked in order, but every use
  of a set resolves it first (`ensure_error_sets`): the bodies of the set's sources are checked on demand and flattened
  (`flatten_error_set`, T0902), a cycle by fixpoint; inside a group of bodies being checked only the call operand of a
  `?` may use the unresolved set, anything else is T0903.  `resolve_all_error_sets` resolves what is left and checks the
  sizes.  A set whose body had errors reports no further N0004, T0202, T0203 or T0201.
- **`opt ?? alt`** (`check_coalesce`): neither operand sees the other's expected type, so an annotation never changes
  what it computes.  The left must be `?T` (T0901 otherwise; an untyped `None` there is T0002).  The right goes through
  `check_alt` with payload `T`: through blocks, `if` and `match`, each tail is checked against `T`, and a tail of
  exactly
  type `?T` is kept, making the whole expression `?T`.  `never` makes the result `T`; anything coercing to `T` is
  coerced; otherwise T0001 (with a precedence help for a comparison, `and` or `or` on the right).
- **`lhs |> rhs`** (`check_pipeline`): `lhs` is checked with no expected type and bound like a call argument to a fresh
  local named `_` (`topic` set), then `rhs` is checked with a `TopicCtx` on the stack; the result is `HBlock { let _ =
  lhs; rhs }`.  A literal `lhs` makes no local: every `_` is a copy and the pipeline folds (recorded in
  `Tools.literal_topics`).  Each `_` is resolved by `topic_ref` to the innermost topic: T0106 outside a pipeline's
  right-hand side, T0107 inside a closure written there, T0105 for a right-hand side that never uses `_`.  Parameters
  named `_` and `var _` are not defined in the scope; `_ = e` is the discard; an item named `_` is N0008.
- **Patterns.**  `patterns.charmi` is the usefulness check over a pattern matrix: `missing_pattern` returns a witness
  of inhabited values (T0202 names it) and one batched pass decides which alternatives are unreachable (T0203); a `let`
  pattern must be irrefutable.  A pattern sema already reported on skips both.  Integer patterns accept `Range` types.
- **Iteration.**  A `for` over a type with `next(self: &mut Self) ?X` is `HFor` kind `iter`; over a by-value type
  whose `next(self: Self)` returns `Item(X, Self)` or `Done(D)` it is kind `drain`.  The iterable goes into a hidden
  variable and `HFor.step` is the `match` on its `next()`; `break` without a value out of a drain `for` is L0001.  The
  comptime interpreter refuses both kinds (C0001).
- **Linearity and borrows at the source.**  Sema reports what it can see without a CFG: L0201 for linear values in a
  `defer` body, T0803 and T0804 for control flow out of one, T0805 for a `break` in a `while` condition, L0103 and L0106
  for moves out of places.  The CIR checkers do the rest.
- **Attributes.**  `check_attrs(attrs, allowed)` leaves each item the attributes it may carry.  `@recursive(max_depth =
  N)`
  needs a function with a body, no linear parameter and a result that is an error union (an inferred `!T` set gets the
  payload-less source `StackExhausted`); it sets `HFunction.max_depth`.  `@stack_hint(N)` on an extern sets
  `HExtern.stack_hint`.  `@target_features` is validated once per function (T1007, T0703) and a body is checked with the
  feature set it is compiled with (`callee_features_ok`: F0001 or T1006); a generic instance inherits the set.
- **Intrinsics.**  A body-less std declaration is an intrinsic: those callable at run time are checked against a fixed
  signature (`RUNTIME_INTRINSICS`; F0001 for the unsafe ones) and become `HIntrinsicCall`; those that exist only for
  comptime code (`INTRINSICS`) become `HMeta`.  `declare_typed_intrinsic` covers `std.target`, `std.arch` and
  `std.hint`,
  whose target facts fold to literals.
- **Builtins.**  `check_builtin_call` dispatches `KNOWN_BUILTINS`: `@This()`, `@compile_error` (C0005; the rest of that
  body is not checked), `@type_of(e)` (checks `e` with the comptime floor cleared and keeps only its type), `@field`,
  `@tag_of`, `@payload_of` (built as ordinary by-reference matches), `@embed_file`, `@embed_dir`, `@bit_cast` and the
  numeric conversions.

### Comptime

The interpreter is in `sema/ct/`.  `Evaluator` walks sema's typed HIR with an explicit frame stack; control flow and
failures are `Evaluator.flow` values.  Values (`ct/value.charmi`) are integers (exact big integers), floats, bools,
aggregates, enums, `fn` values, and handles (`VRef`, `VSlice`, `VPtr`) into memory objects of three kinds: frame (dead
at the end of its block or call), static (read-only: string bytes, frozen data) and heap; the mutable parts of
aggregates live in the `Values` arena of one top-level evaluation.  Every obligation the CIR checkers prove at run time
is checked on the values (C0004); an extern call, a linear value or a union is C0001; the step quota (`NO_STEP_LIMIT`
outside a generator), the call depth, the nesting depth (`MAX_EVAL_DEPTH`) and the memory bound (`MAX_CELLS`, 128 Mi
cells) are C0002.  Comptime evaluation has no wall-clock limit: a long one prints a progress note with the comptime call
stack on stderr (`eval_watch`) and Ctrl-C prints the stack and stops.  A `@recursive(max_depth = N)` function's
(N+1)-th live activation returns `Err(error.StackExhausted)`.  Registered pure std functions called on static bytes
run natively instead of interpreted (`ct/native.charmi`).

- **Entry points.**  `comptime_eval(expr, expected, owner, scope, site, label)` checks an expression with a fresh
  `BodyChecker` whose `ct_floor` is its root scope, then `finish_comptime` evaluates it (a literal needs no interpreter;
  errors, or only obligation errors, skip evaluation) and freezes the value (`ct/freeze.charmi`: shared references and
  slices point to read-only static objects) into a `CtResult`.  A body's comptime regions (`comptime { }`, local
  constants, repeat counts, comptime arguments, run-time calls of comptime-only functions) call `finish_comptime`
  directly.  A constant's value is a `ConstValue`; `value_hir` turns a value back into run-time HIR (I0002 for a
  reference to static data holding a `fn` value; C0003 for a comptime-only type at run time).
- **Comptime-only functions** (the result type holds a comptime-only type) are checked in comptime mode and never
  lowered.  **Templates** (functions with `comptime` parameters) are instantiated per call (`check_template_call`,
  `instantiate`): the key is the template's link name plus the canonical text of the frozen arguments
  (`ct/canon.charmi`), the instance's `comptime` binds are constants of its signature and body, and nesting beyond
  `MAX_INSTANCE_DEPTH` is an error.  `comptime T: type` is an ordinary comptime parameter; link names spell it
  (`max(i32)`, error set `max(i32).Error`).  Control characters in an instance's arguments are written `\xNN` so every
  LLVM symbol is one line of the frame-size report.
- **Type constructors.**  A function whose result holds `type` is comptime-only and memoized (`memoized`, `memo_entry`);
  `make_nominal` evaluates its `struct` / `enum` result expression (`create_struct`, `create_enum`) and names the type
  after the call.  The functions of a constructed type are declared on first lookup and checked after the bodies
  (`use_fn`).
- **Linearity and borrows of comptime code.**  `check_comptime_code` lowers a comptime-only function or a top-level
  evaluation with `lower_for_checks` and runs the linearity and borrow checkers on it before evaluating it; code that
  cannot break either rule (`borrow_free_comptime`: no address taken, every type copyable) is not lowered.
- **Pre-checks.**  A `pub` generic is checked once at its definition with each type parameter bound to a `ParamType`
  (`precheck_body`): members, methods, operators and generic calls on `T` values are `HOpaque`, and the diagnostics the
  pre-check reports are mapped to the generic's declaration or dropped (`begin_precheck` / `end_precheck`; real work
  caused from inside runs between `begin_real` and `end_real`).  A pre-check function is in `HProgram.prechecks`, never
  compiled.  What the pre-check uses is not real use: it queues no lazy member and a real instance made then is
  signature-only until a real call needs it.
- **Result cache.**  A top-level constant's frozen value and diagnostics are stored in the build cache's `ct` namespace
  (`ct_cache.charmi`), keyed by the initializer and the inputs the evaluation read (function and constant sources,
  import lines, embedded files); a later compile reaching the same initializer with the same inputs replays them with
  no visible difference.
- **Reflection** (`reflect.charmi`: pure functions over types).  `Checker.reflect` answers a member of a type value
  (`T.fields`, `T.variants`, `T.decls`, `T.name`, `T.lanes`, `MIN` / `MAX` / `BITS`, float members, `T.copyable`,
  `T.child`, `T.satisfies(I)`), reporting N0004 or T0002 when it does not apply; lists are frozen once per type and
  visibility class.  In a pre-check an unknown answer is "unknown".  `static_path` evaluates a path over data known at
  check time (`f.name`, `T.fields[1].offset`).
- **`comptime if`** evaluates its condition as a comptime region and checks only the taken branch; an unknown
  condition in a pre-check checks both branches into an `HIf` on an `HOpaque`.  **`comptime for`** evaluates its
  iterable
  once and checks the body once per element into `HUnrolled` (one error per code and span, with the note naming the
  iteration; `MAX_UNROLLED` bounds it, I0102).
- **Untaken branches.**  A branch `comptime if` does not take, and a `comptime for` body no iteration checks, is walked
  by `UntakenResolver` over the AST in the body's scopes: it resolves names in value and type positions, module paths,
  builtins and macro callees, never members, struct-literal field names or `.Variant`s, and declares, instantiates,
  evaluates and expands nothing.  Its errors are kept once per (code, place) and emitted at the end of `run_phases`
  unless a checked branch reported an error at the same place.
- **`@embed_file`** (`embed_check.charmi`, `build/embed.charmi`): the literal is resolved against the real directory of
  the module whose source holds it, inside that module's boundary (the package directory or its source root; nothing
  outside is read), read once per compile by `EmbedSession`, and becomes an `HStrLit` carrying the printed path.
  The embedded files are listed in `HProgram.embedded_files` for the dependency file.

### Interfaces and `dyn`

- `create_interface` makes the nominal interface type, binds the constant's value first (member signatures may name the
  interface's own view), evaluates its embeddings (N0005 for a non-interface, T0002 for a cycle) and builds the
  member table (`iface_build.charmi`; T0301 for conflicts).  `member_sig` evaluates a member with `Self` bound to a
  type, memoized.
- `satisfies(t, I, module)` returns the mismatches of a type against an interface, memoized; `require_satisfies` reports
  T0301.  Declared satisfaction (`@satisfies(I1, I2)`) is queued when a type is created and drained after signatures,
  after each outermost comptime run and after the bodies (`drain_satisfies`); a second listing is T0704.
- **Constrained generics.**  `comptime W: I` gives the parameter its interface; the definition check
  (`definition_check_fn`, `constrained.charmi`) checks the body once with `W` a closed `ParamType`: only the interface's
  members exist (and those of `J` in the branch of `comptime if W.satisfies(J)`), everything else is T0302.  Each
  constrained use is recorded as a `MemberBinding`; each instance resolves the use to the bound type's own member, else
  the interface's default method.  `default_instance` makes one instance per (default declaration, interface, type).
- **`dyn I` views.**  `dyn I` (mutable, affine) coerces to `dyn &I`.  `check_dyn_convert` makes a view from `&T` or
  `&mut T` (`HMakeView` with the table `vtable_for(T, I)`), or an upcast (`HUpcast`); calls and constants through a view
  are `HCallView` and `HViewConst`.  One function table per (type, interface) is built once every slot is filled and
  listed in `HProgram.vtables`.  A `linear dyn I` is made by `HMakeLinearDyn` from a moved `Box(T)`; consuming members
  get
  a generated entry in the table that unboxes and calls (`ldyn_table`).

### Tests

With `SemaMode.tests`, `collect_tests` makes one function symbol per `test` block of the test roots (link name
`charmi:test:<module>:<k>`, a synthesized `FnDecl` named `test "name"` returning `!void`), so tests are checked like any
function with their own inferred error set.  Without it no test body is even name-resolved.  A test's tail goes through
`test_tail`: no tail or `void` gets `Ok` after it, a value coercing to the result is returned, anything else is T0001.
After the bodies `check_test_sets` reports X0003 for a set with a linear payload other than `std.testing`'s
`TestFailed`, and `build_test_runner` (runner mode only) lists `HProgram.tests` and builds `charmi:test_main(index)` as
HIR: a `match index` with one arm per test.

### For tools

`Program.tools` (`run.Tools`) keeps the lists the language server reads: instance and type calls, `@This()` uses,
`@compile_error` sites, reflection uses, view and `linear dyn` uses, macro expansions, type uses (`@type_of`), raw token
arguments and the constant pipeline topics.  `HUnrolled.bindings` carries a `comptime for` pattern's names and types.
