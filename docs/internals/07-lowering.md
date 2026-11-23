## Lowering (HIR -> CIR)

* One `cir.Function` per `hir.HFunction`, same `symbol`.
* Locals: params (`kind="param"`), user bindings (`"user"`), temps (`"temp"`).
  Diagnostic-only fields: `Local.note` (an extra L0001 note) and
  `Local.referent` (what a hidden reference temporary points to).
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
  keyword`.  `??` needs nothing of its own: its `HMatch` (D-111) lowers to
  the discriminant test, the `Some` binding (a move of a non-copyable
  payload), the right-hand side on the `None` edge only, and the join with
  `merge_span` = the `??` token.  A pipeline (D-133) needs nothing either:
  its `HBlock` declares the hidden `_` like any `let` in a block (the CIR
  local is a user local named `_` with `Local.topic`), and ends it at the
  `|>` (`end_span`), where L0001 / B0101 for the topic are reported.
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
  variant=k)`, a linear value under `_` is `Discard`ed (L0004); by
  reference, bindings are `Ref`s.  Test and binding reads of the
  scrutinee carry its span.  `HIndexGet` / `HSliceGet` / `HIntConvert` /
  `HCheckedArith` become explicit range tests around `IndexRef` /
  `MakeSlice` / `Cast` / `OverflowOp`, joined into an option temporary.
  Phase 3a (D-114, D-116): an integer `+ - * / % << >>` or negation from
  the source carries a `cir.OpSite` (`lower.op_site`: the operator token,
  the operator as written -- `+=` for a compound assignment -- and sema's
  help), its no-panic obligation for the range analysis; operations
  lowering creates itself carry none (safe by construction).  `HIntOp`
  becomes control flow the analysis sees through: `saturating_*` an
  `OverflowOp` whose overflow edge stores the bound passed, a wrapping
  shift an `and` with `bits - 1` then the shift, `min` / `max` / `clamp`
  comparisons selecting into a temporary (`select_by`).
  `let` patterns go through the same `bind_pattern` (no tests).
* Phase 3b (D-119, D-120, D-122): `lower_place(e, mut)` -- an element that
  is not a static constant one (`_static_index`) is `element_place`: the
  index first, then the slice (`ptr`) or a borrow of the array
  (`array_ref`: `&mut` when `mut`, or the element reference of an outer
  index itself), an `IndexRef` with a `cir.BoundsSite` (none when sema
  reported P0001), and the place `*r`.  `mut` is set for assignment targets,
  `&mut` borrows, reborrowed `&mut` arguments, `*mut` raw addresses and
  `mut` matches, and passes through a `&mut` dereference.  Values read
  through an element reference are copied into a temporary at once
  (`read_dyn`); a by-value `match` / `let` destructuring of such a place
  matches that copy.  `HSubslice` is `lower_subslice` (`len = end -%
  start`, wrapping because it precedes the obligation that makes it exact,
  then a `MakeSlice` with `end` and a site).  `HCoerce("range")` is a `Cast`
  (with a site when `checked`); a `Range` loop variable is bound by a
  `Cast` of the counter; literal patterns on a `Range` place compare its
  base integer.
* Phase 3c (D-124): `hir.HErrWiden` is `lower_match(widen_match(e))`: a
  by-value `HMatch` built on the fly (fresh `$payload` / `$ok` / `$err`
  HIR locals) with one arm per variant of the source error type, each
  rebuilding the set's variant of the same name (`set_variant`) with the
  payload moved; `Result(T, E)` into `Result(T, S)` matches `Ok` / `Err`
  and widens the error; a source without variants has no arm (the empty
  match: an infinite loop, D-051).  `hir.HErrorName` is a `MakeEnum` of the
  variant `set_variant(ty, name)`.
* Phase 4a (D-140): `hir.HStatic` (read-only static data computed at
  compile time, ``ty`` `&T` or `[]T`) lowers to `cir.Const(obj, ty)` whose
  value is the frozen `comptime.MemObject`; an aggregate constant used at
  run time is the place `HDeref(HStatic(&T))`, lowered through a
  temporary holding the pointer like any dereference; a frozen `[]T` is
  `HMakeSlice(HStatic(&[N]T), start, len)` (constant bounds, D-144).  A
  run-time `@set_eval_quota` (`hir.HComptimeBuiltin`) lowers to nothing;
  the allocator builtins never reach `lower_program` (C0003 outside comptime
  code).
* Phase 4a (D-144): `lower_for_checks(hf, frozen_result)` lowers comptime
  code for the linearity and borrow checkers only (`ProgramContext.
  check_only`): a callee outside the program is a signature-only stub
  (`new_function_builder`), an allocator builtin uses its arguments and
  yields an opaque `Const`, a `comptime_int` / `comptime_float` coercion is
  a `Cast`, an error-set variant that is not resolved yet is 0, and no
  `@recursive` prologue is emitted.  With `frozen_result` (a top-level
  evaluation) the function's `frozen_result` is set and the locals of its
  outermost block are recorded in `frozen_locals` (their `StorageDead`s are
  still emitted, for L0001).  It builds the `match` of only the body's own
  `HErrWiden`s (`widen_body`: those under the body, then those the built
  matches contain), not the program's (`widen_all`, which `lower_program`
  keeps): one comptime body per `comptime` expression and comptime-only
  function made that quadratic (examples/minecraft on std.wire: 3.7 GB).
* Phase 4b (D-145, D-147, D-148): `hir.HTypeValue` / `HTypeExpr` lower to
  an opaque `Const` of type `type` (comptime code, `check_only`, only);
  `hir.HOpaque` (pre-check functions only) to a `Call` of a fresh stub whose
  arguments are a shared `Ref` of each read place and each moved value,
  then a `cir.Forget` of the receiver place (`lower_opaque`).
  `lower_program` lowers `HProgram.prechecks` with `lower_for_checks` into
  `cir.Program.prechecks` and checks that every link name is unique
  (`check_link_names`, I0001); `cir.Function.instance_notes` /
  `debug_name` come from the `HFunction`.  D-153: `hir.HTypeOp` /
  `HDynCall` (comptime code only) use their operands and are an opaque
  `type` `Const`; `p.read()` (`HDeref.raw_owned`, no place) is one `Assign`
  marked `raw` moving the pointee into a temporary (`lower_raw_read`), and
  `p.write(x)` (`HAssign.raw_owned`) one `Assign` marked `raw` into `*p`.
* Phase 4c (D-156, D-157, D-159): `hir.HUnrolled` is `lower_unrolled`: its
  blocks one after the other, no back edge and no loop header; block `k`'s
  `continue` target is the start of block `k + 1` (past the last: the exit),
  `break` goes to the exit (`merge_span` = the `comptime for` keywords);
  each iteration starts in a block of its own and every block lowered for
  it gets its label in `cir.BasicBlock.iterations` (after the labels of
  loops nested in it; D-161).  `hir.HReflect` (comptime code, `check_only`)
  uses its operands and is an opaque value; `HComptimeBuiltin`
  "compile_error" (only in check-only CIR: a pre-check function, its
  closures, comptime code) and "compile_error_at" (comptime code, after
  using its operands; phase 4f, D-188) end their path with
  `cir.Unreachable(span, compile_error=True)`, which
  `linearity.check_terminators` accepts like one after a never-returning
  call (D-161).
* Phase 4e (D-172..D-174): `hir.HQuote` / `HMeta` / `HMetaValue` (comptime
  code, `check_only`, only) are uses of their operands and an opaque value
  (`lower_quote`, `lower_quote_parts`: a repetition uses its drivers, binds
  its element locals to opaque values in a scope of its own around its
  parts); a `push` receiver is a `&mut` borrow, so the borrow checker sees
  it.  `HFor` kind "tokens" uses its iterable and loops over an opaque
  length, binding each element to an opaque `TokenTree`.
* Phase 3d (D-127, D-129): `FunctionLowerer.unsafe_depth` counts the
  `unsafe { }` blocks around the code being lowered (a deferred block is
  lowered with the depth where it was written, `ScopeEntry.unsafe_depth`;
  the call function of a closure written in `unsafe` code,
  `HFunction.unsafe_context`, starts at 1); every `Call` lowered inside one
  has `in_unsafe`.  An `@recursive` function
  (`Function.max_depth` from `HFunction.max_depth`) starts with
  `lower_recursion_prologue`: `%ok = EnterRecursion(N)`, a branch to the body
  or to a block that makes `Err(error.StackExhausted)` (the error type's
  variant by name, `set_variant`), ends the parameters' storage and returns
  it.  `ExternFn.stack_hint` / `span` come from the `HExtern`.  A function's
  address (`HFnRef`) is a `Const` whose `span` is the reference's (where
  P0201 says the address is taken).
* Struct and tuple patterns record each `_` part in `Destructure.wild_spans`
  (field index -> the `_`'s span), so a linear part left to `_` is L0004 at
  that `_`, once per arm, while the other reads and moves of a match
  scrutinee keep the scrutinee's span.
* Phase 2c (D-079, D-080): `HFor` evaluates the iterable (or both
  bounds, left to right) once, inside a hidden scope pushed around the
  loop; a `usize` counter temporary (the range type for ranges) is tested
  in the header (`loop_span` = `for` keyword) against the length (`N`, the
  slice's `len` copied once, or the upper bound) and incremented in a latch
  block, which is the `continue` target (`LoopContext.continue_depth`
  keeps the hidden scope alive across `continue`; `break` leaves it).  The
  per-iteration bindings live in a scope between the hidden scope and the
  body block.  Elements: ranges bind the counter; by-value arrays take
  `TakeElem(holder, counter)` -- a copyable array is copied into a
  temporary holder, a non-copyable one is moved into a scoped `kind="user"`
  holder named after the source (with a `Local.note` for L0001) that the
  normal exit (the header test failing) ends with `IterEnd` before its
  StorageDead; views bind through `IndexRef(&T, src, counter)`, `&mut`
  loops through `IndexRef(&mut T, <fresh reborrow of the hidden &mut>,
  counter)`, using `bind_pattern` in the HIR `mode`.  The exit block has
  `merge_span` = `for` keyword.  The hidden reference of a view or `&mut`
  loop gets `Local.referent` (the source-like name of its referent, `xs` /
  `*r`) from the `Ref` that made it, for diagnostics (D-083).
* Phase 2c (D-081): lowering scopes are lists of `ScopeEntry` (a local or
  an `HDefer`) in declaration order; `HDefer` only appends its entry.
  `exit_scopes` walks each exited scope backwards emitting `StorageDead`
  for locals and lowering a fresh copy of each deferred block
  (`lower_deferred`), so every exit -- block end (after the tail value is
  stabilized), `return` (after its value), `break`, `continue`, `?` -- has
  the defers' code inline, innermost scope first, reverse declaration
  order.  Sema's T0803 guarantees a deferred block ends where it began, and
  T0804 that a nested defer inside a deferred block is only lowered at the
  normal end of its block, so the copies cost at most (exits x pending
  defers) source-sized blocks, never exponential in the nesting (D-082).
* Phase 5.1 (D-290): an `HErrDefer` appends a `ScopeEntry` with
  `errdefer` set.  `exit_scopes(depth, span, error_exit)` lowers it only
  at an error exit (`lower_return` passes `HReturn.error_exit`, which sema
  sets on D-071's `?` / `try` returns, `return Err(..)` and `return None`
  of a `?T` function), in the same backwards walk as the defers
  (`lower_errdeferred`): `ErrDeferBegin(id, places)` (the `named` places
  lowered) ends the current block with a `Goto` to a fresh block, the
  call is lowered there (its value discarded with `Discard(errdefer=True)`),
  and `ErrDeferEnd(id)` jumps to a fresh block where the exit goes on;
  `begin.region` / `begin.after` delimit the copy's blocks.  Every copy of
  one errdefer reuses the temporaries and scoped holders the first copy
  made (`errdefer_pools`, `pooled_local`): the copies are on disjoint
  paths and ask for the same locals in the same order, so the locals grow
  with the errdefers, not with the copies.  The `StorageDead`s of an error
  exit carry `error_exit` (the L0001 help suggests `errdefer`).
* Phase 2e (D-090, D-092): `HFnRef` is `Const(<cir.Function>, FnType)`;
  `HCallIndirect` evaluates the callee then the arguments (`lower_args`,
  so a callee place is copied into a temporary first) into a `Call` with
  `func` None and `callee` set.  Closures need nothing special: the literal
  is a `MakeStruct` (borrow captures are `Ref`s), the call function is an
  ordinary function.  The call function of a linear closure is marked
  `Function.callable_once`; a call of it whose receiver is a place passes
  `Move(place)` directly in the `Call` (after the other arguments), so a
  second call is L0105 at that call.  A desugaring local
  (`hir.is_internal_local`) becomes a `"user"` local without a name (the
  checkers call it a temporary), or, when a `let` moves a user local (or a
  field of one) into it, takes that local's name and declaration span
  (`name_internal_local`, as `hold_in_scope` does for call arguments,
  D-049, D-095).
* Phase 4h (D-202): `ProgramContext.vtable` makes one `cir.VTable` per
  `hir.HVTable` (in `HProgram.vtables` order, before the functions are
  lowered; `table_const` turns each constant into a `cir.Const`).
  `HMakeView` is `lower_make_view` (the reference through `lower_args`, so
  a `&mut` place is reborrowed, then `MakeView(ref, table, ty)`; the table
  is None for an incomplete `HVTable` only when `ProgramContext.
  errors_reported`, the program then being checked but never compiled,
  D-205, else LowerError);
  `HCallView` is `lower_call_view`: `view_value` reborrows a mutable view
  place as `Ref(*w, mut)` into a view-typed temporary (a two-phase receiver
  for a `&mut Self` method; `ref_into_temp` accepts a view type), copies a
  shared one, then the arguments, then `Call(dest, None, [view] + args,
  slot=ViewSlot(..))`; `HViewConst` is `ViewConst(place, index, ty)` (a
  value is materialized first); `HUpcast` is `Upcast(view_value(..),
  path, ty)`; `HCoerce` "view_shared" is `Ref(*w, False)` for a place, else
  a `Cast`.  `is_reborrow_arg` covers a mutable view place passed for a
  mutable view parameter.
* Unreachable code after a diverging expression is lowered into a fresh block
  with no predecessors (dropped from `reachable_blocks`).
* Evaluation order, temporaries and the remaining details (receiver
  detection, scoped holders for pending linear temporaries, `and`/`or`
  merge span from `HBinary.op_span`): decisions D-043.
  `tests/unit/test_lower.py` has an invariant checker (`Verifier`) for the
  protocol that every lowered function is run through.

### FFI (phase 6a, D-332, D-333)

`HFunction.c_abi` / `c_symbol` are copied to `cir.Function`.  `HExternRef` lowers to `Const(ExternFn)`.  A union
literal is `cir.MakeStruct` with one operand and `union_member` (the member's index; -1 for a struct); a union
member place is an ordinary `Field` projection (codegen bitcasts the base pointer).

### Vectors (phase 5.3, D-319)

`lower_vector` turns an `HVectorOp` into `cir.VectorOp(op, ty, args, extra,
site)` (an `Rvalue` beside `Intrinsic`; the checkers treat both alike).  The
ops in `VECTOR_CHECKED_OPS` are lowered as control flow by
`vector_checked`: `load` / `store` test `at + N <= len` without overflow,
`checked_*` branch on `overflows_<op>` / `div_ok` / `convert_ok` and build
the `?V` (`option_result`), `get` tests the index.  A lane write is
`place = insert(place, i, x)`.  An `HIf` with `dead_then` lowers only its
`else`; `hint.unreachable` is `cir.Unreachable(span, False, hint=True)`.
`Function.target_features` / `foreign_target` are copied from the
`HFunction`.

### Run-time intrinsics and slice reborrows (phase 5b, D-220, D-222)

* `HIntrinsicCall` lowers its arguments like call arguments (`lower_args`)
  and emits one `cir.Intrinsic(name, ty, args, type_arg)` into a temporary;
  `mem.from_raw_parts[_mut]` emit a `cir.MakeSlice` instead.
* A `[]mut T` place used as a reborrow (an argument for a slice parameter,
  the base of an element access, a subslice, `get` / `slice` / `get_mut` /
  `slice_mut`: `is_reborrow_arg`, `slice_operand`, `slice_base_tys`) is
  `Ref(*s)` typed as a slice -- mutable when the use is.  `slice_shared`
  is `Ref(*s)` typed `[]T`.

### Numeric conversions (phase 5g, D-269)

* `HNumConvert` "round_from" is one `cir.Cast` (`sitofp` / `uitofp` /
  `fptrunc` / `fpext`).  "try_from" is explicit control flow
  (`lower_num_convert`): float to integer tests `x >= MIN` and `x < 2^bits`
  (exclusive upper bound, a power of two, exact in the float; `inf` for an
  `f32` that cannot hold it), converts with a `Cast` (codegen `fptosi` /
  `fptoui`, only in the in-range branch) and compares `sitofp` of the result
  with `x`; an integer into a float skips the tests when the integer has at
  most 24 / 53 bits, otherwise converts, tests the rounded value against the
  bound and converts back; `f64` to `f32` compares `fpext(fptrunc x)` with
  `x` (NaN passes).  The range analysis has no fact for a float-to-integer
  `Cast`, so the result has its type's bounds.
* `x.bit_cast(U)` lowers as `@bit_cast` (`cir.BitCast`).

### `linear dyn` (phase 5c, D-237)

* `HMakeLinearDyn` -> `cir.MakeLinearDyn(box, table, ty)`;
  `HLinearDynView` -> `cir.LinearDynView(&ld, None, ty)` (both subclasses
  of `cir.MakeView`, so the checkers need no new case).  A consuming
  `HCallView` moves its receiver (`lower_args`) and emits a view `Call`
  whose `ViewSlot.consumes` is set.  `lower.Context.vtable` copies
  `HVTable.consumers` into `cir.VTable.consumers`.  The call graph adds an
  edge from a consuming call to every reachable table's entry in that
  slot, and a reachable table reaches its entries.

### `for` protocols (phase 5d, D-244)

* `lower_for_protocol`: a hidden scope holds `HFor.hidden` (bound from the
  iterable; its CIR local is named "the iterator" / "the drain", the drain
  with a `note` naming `pop` / `remove` and `drain_each`); the header block
  (`loop_span`, the `continue` target) lowers `HFor.step`, then jumps back.
  `break` / `return` / `?` exit the hidden scope (L0001 for a live drain);
  the drain's `Done` arm breaks with the loop's value into the result
  temporary.

