# Design draft: sema/ctx and sema/body (for confirmation)

Two module doc comments follow (they become `charmc2/src/sema/ctx/cx.charmi` and
`charmc2/src/sema/body/job.charmi` headers once confirmed), then the questions, then the lane split.

---------------------------------------------------------------------------------------------------
## A. sema.ctx: the checker's context

```
// sema.ctx.cx: the state of one body check, and the door through which the checker's siblings
// call back into it.
//
// Exports: `Cx`, `Expect`, `Why`, `Site`, `Access`, `Mode`, `Binding`, `BodyFrame`, `LoopFrame`,
// `Checker`, `Evaluator`, `Evaluated`, `CHECK_STACK`.
//
// LAYER.  Below `body/`, `pattern/`, `errset/` and `closure/`, above `tt`, `queries`, `query`,
// `index`, `syntax`, `types`, `diag`, `builtin`.  It checks nothing itself: it holds the job's
// state and the primitives every checking directory shares, and dispatches "check this syntax"
// to the checker that `body/` plugs in.  It imports no other `sema/` stage.
//
// WHAT A Cx IS.  One `Cx` per check of one item (`checked(item)`): linear, made by `body/`'s
// job, ended by `finish` (tree, diagnostics, `Check`) or `abandon`.  It owns
//   - the `tt.build.Builder` (a stack of them: the item's tree, and the tree of a compile-time
//     region being checked inside it, see REGIONS);
//   - the job's `diag.Buf` (`Buf.for_decl` of the item's stable key: positions are relative to
//     the item, so kept diagnostics survive edits above it);
//   - the source stack: the item's syntax (`ItemSyntax`, its `index.scope.ItemScopes`) and,
//     above it, each macro expansion being checked (its parsed fragment, scopes, hygiene mark,
//     its `tt` `SourceId`);
//   - the bindings: per source, a dense array from `index` local to `Binding`
//     (`Local(tt.LocalId)`, `Const(ValueId)` for a compile-time parameter of an instance or the
//     variable of an unrolled `inline for`, `Capture(u32)` inside a closure body, `Failed`);
//   - the body frames (the item's own body and each closure literal inside it): result
//     `Expect`, result form (plain, inferred set, `impl`), unsafe depth, defer depth (T0803),
//     comptime-block depth, the closure's capture list;
//   - the loop frames: label, kind (`loop`, `while`, `for`: T0812), the break `Expect` and the
//     type the first `break v` fixed, "inside the condition" (T0805);
//   - the error accounting `checked` returns: raised members and callees whose sets flow in
//     (filled by `errset/` through `raise` and `flows_from`);
//   - job-local memos of `lookup` and `member` answers (an engine `get` records a read on the
//     frame; asking once per key keeps the read list and the time small);
//   - the two plugged views: `dyn &Checker` (from `body/`) and `dyn &Evaluator` (from the
//     session wiring in `sema/`).
// It borrows: `&Db(Host)` (every fact about another declaration is a query), the `Job` (stack
// growth), and the check's own arena (`alloc()`): everything transient (frames, bindings, memos,
// temporary lists) lives there and goes when the check ends.  The finished tree lives in the
// pending table's memory, not in the arena.
//
// MODE (data, never a second checker).  `Mode.Code` (a run-time body: function, instance, test,
// derived member), `Mode.Const` (a constant's initializer or a default: runs only in the
// interpreter, `@in_comptime()` is `true`), `Mode.Template(Bounds)` (the definition-time check
// of a generic, 6.2: compile-time type parameters are opaque types, members of a bounded one are
// `Bound` callees, of an unconstrained one `Duck` callees; see body DIAGNOSTICS for what is
// reported).  `in_region()` is orthogonal: inside a compile-time region of any mode.
//
// EXPECT.  What the context asks of an expression: `Expect { ty: ?TypeId, why: Why }`.  `ty`
// absent: infer.  `Why` is the coercion SITE (`Site`: `Let`, `Assign`, `Arg`, `Return`, `Tail`,
// `BreakValue`, `Arm`, `Field`, `Elem`, `Payload`, `Operand`, `Cond`, `Index`, `Default`,
// `ComptimeArg`) and where the type came from (`Origin` in this item, or a declaration's key and
// offset: a parameter, a field, a result type), which the T0001 message's label or note names.
// The site decides which coercion rows apply (body: COERCIONS).
//
// ACCESS.  How a place is used: `Read`, `Move`, `Write`, `Borrow(Shared|Exclusive|Reserved)`,
// `Address`.  `place()` checks mutability for it (T0601, T0602) and gives a place node; a value
// asked as a place is given storage (`Temp`).
//
// THE CHECKER INTERFACE (implemented by `body/`):
//     value(cx, at: syntax Node, want: Expect) Stop!NodeId    an expression, converted to `want`
//     place(cx, at, access: Access) Stop!NodeId               an expression as a place
//     block(cx, at, want: Expect) Stop!NodeId                 a `{ }` with its scope
//     convert(cx, node: NodeId, want: Expect) Stop!NodeId     a checked node to `want`
// Siblings call these through `Cx` (`cx.value(at, want)` etc.), never the view directly.  Every
// recursion of the checker passes through `Cx.value`/`place`/`block`, whose one guard,
// `descend`, is compiled `@recursive` with a bound: when the bound is reached the check goes on
// on a fresh stack segment of the job (`Job.grow_stack`), as the query engine does, so depth is
// bounded by memory, never by a limit a program sees.  A check starts on a segment of
// `CHECK_STACK` bytes (measured like the parser's `PARSE_STACK`).
//
// THE EVALUATOR INTERFACE (implemented by the session wiring, which may import `lower/`,
// `interp` and `comptime/`):
//     eval(cx, tree: Tree, ty: TypeId) Stop!Evaluated    `Value(ValueId)` frozen, or `Failed`
// It lowers a region's tree, runs it in the interpreter with `comptime/`'s host through the
// job's `Db` (so what it reads is recorded on `checked(item)`), freezes the result and reports
// failures (C0001-C0005, with the compile-time call stack) into the job's buffer.
//
// REGIONS.  A compile-time region inside a body (`comptime expr`, `comptime { }`, the condition
// of `comptime if`, the iterable of `inline for`, a compile-time argument, an array length or any
// type written in the body that is not a type by syntax) is checked into a tree of its own:
// `enter_region()` pushes a fresh builder, the region is checked as a nullary body in `Mode`'s
// rules with `in_region()` true, `leave_region(root)` finishes that tree and hands it to the
// evaluator, and the outer tree gets one `Const`.  A region can only name outer bindings that are
// compile-time known (`Const` bindings, constants, types); a run-time local named in it is C0003.
// Results are memoized in the job by (region syntax, the `Const` bindings it read).
//
// DIAGNOSTICS.  `report`, `mismatch(at, have, want)` (T0001 with both types and `want.why`),
// `error_node(at)` (an `Error` node of type `ERROR` after a report), `unimplemented(what)`
// (`Stop.Unimplemented` through `base.ctx`).  A position in an expansion is reported at the
// expansion's call site in this item, with a note naming the macro (6.4).  Every report also
// marks the check failed.
//
// TYPES.  Thin helpers over `types` (`pool()`, `display(ty)`, `copyable(ty)`, `linear(ty)`,
// `is_error(ty)`), so siblings do not each rebuild them.
//
// FACTS.  `refer(origin, target)` when the session records facts; a no-op otherwise.
```

---------------------------------------------------------------------------------------------------
## B. sema.body: the check of a body

```
// sema.body.job: the `checked` query, and the check of one item's code into a typed tree.
//
// THE JOB.  `checked(item)` (registered here): take the item's syntax (`ItemSource`) and scopes,
// its signature (`signature` or `instance`), make a `Cx` (mode from the item: `Const` for a
// constant or default, `Template` for a generic declaration asked for its definition check,
// otherwise `Code`), bind the parameters (a compile-time parameter of an instance binds `Const`
// of its argument), check the body block against the result `Expect` (site `Tail`), finish:
// park the tree in `Pending` (unless the check failed: then nothing is lowered), report the buffer
// through `db.report`, return the `Check` (raised, callees, failed).  The `body` query itself is
// registered by the session wiring, which lowers the parked tree.
//
// INFERENCE: BIDIRECTIONAL, LOCAL.  `value(at, want)` dispatches on the syntax kind (one function
// per kind, exhaustive, every mode).  Kinds that USE the expected type: integer, float, char
// literals; `&[]`, `&[..]`, array and tuple literals; struct literals' fields; `.V`, `.V(..)`
// shorthands; `Ok`/`Err`/`Some`/`None`/`Ok()`; closures; `if`, `match`, blocks, `loop` (passed to
// their arms, tails and `break` values); `null`; a variant named as a function value.  Every
// other kind is inferred, then `convert(node, want)`.  There are no inference variables.  An
// unsuffixed literal infers as `comptime_int` / `comptime_float` (a folded `Const`); it gets a
// run-time type at a conversion (the expected type), at an operator from the other operand, or
// at a binding without type (`i32` / `f64`).  Arithmetic on two compile-time numbers folds, then
// converts (T0401 when the folded value does not fit, at the expression).
//
// Where the specification lets something later decide a type, the decision is local to one
// construct and taken by a fixed second pass over its parts (checking order is free: evaluation
// order is the child order of the node, never the order nodes were made):
//
//   construct                         rule                                              spec
//   for i in a..b, literal bounds     usize if the body indexes with i, else i32;       05:36
//                                     read off the syntax before checking
//   closure without result type       tail / first `return`; `!T` when the body uses ?  03:188
//   match arms that are only Ok/Err/  first arm's type from the first later arm with    03:198
//   None, no expected type            one; all constructors: E!T from Ok and Err arms
//   if/else, match arms, no expected  &[N]T and &[M]T join to []T (the only join)       03:198
//   array literal, no expected        elements join as above; `.V` takes its enum from  03:198
//                                     the siblings
//   &[] with no expected type         T0002                                             03:198
//   impl fn result                    the first `return` / tail closure type            03:190
//
// COERCIONS.  One function, `convert(node, want)`: equal types: the node; `ERROR` on either side:
// the node, silently; otherwise the first row of this table whose site set holds `want.why.site`
// makes one `Convert` node (`implicit`); no row: T0001.
//
//   from                        to                      sites           Conv / owner
//   comptime_int, char lit      integer holding value   all             folded Const (T0401)
//   comptime_float              f32, f64                all             folded Const
//   literal                     distinct, secret type   all             Const (T1103)
//   never                       any                     all             Never
//   &[N]T                       []T                     all             Cast(slice)
//   string literal / embed      Str                     all             Const (T0403)
//   &mut T                      &T                      all             Cast(reborrow)
//   dyn I                       dyn &I                  all             ViewUpcast
//   Range(T,a,b)                T, wider Range          all             Cast
//   T                           ?T                      all             ToOption
//   &List / &mut List / &String []T / []mut T / []u8    all             Call of as_slice.. (std)
//   &"lit"                      &[]u8, &Str             all             Static
//   err enum / set / E!T        own inferred set        in !T fn        ErrWiden/ResultWiden errset
//   E2!T, Err(e2)               E!T lifting E2          Tail Return Arm Arg   errset
//   ?T via ?                    in E!U with @from(None) (at the ?)       errset
//   E!void body end             Ok()                    Tail of E!void  errset
//   closure, named fn           fn type (promise)       all             closure
//   fn with promise             fn without              all             DropPromise
//   &x / &mut x                 dyn I / dyn &I / ?dyn   Arg only        MakeView / iface
//   EnumLiteral                 enum                    all, comptime   Const
//   variant / Some/Ok/Err name  fn type                 all             Const fn (derived)
//
// `as` is not a coercion: `cast(node, to)` is the table of 03:194 (lossless only), T0402 else.
//
// PLACES.  `place(at, access)`: a local, field, index, deref, a payload where tested, a static;
// mutability from the binding and the path (`let`, a field of another module's linear struct,
// through `&T`); a value asked as a place becomes `Temp`.  A place used as a value is a `Load`
// whose `Use` is `Copy` for a copyable type and `Move` otherwise; moving out where the language
// forbids it (L0106, linear `a[i]` I0002) is reported here; whether a move is used twice is
// `analysis/linearity`'s.
//
// CALLS.  The callee first: a name or path resolving to a function (`signature`), a generic
// (`generic/` infers the compile-time arguments from the run-time arguments' inferred types and
// `want`, the call becomes an `instance`), a function value or closure (`closure/`), a builtin
// (`sema/builtin` rows), a macro (`macro/` expansion checked in place).  Arguments are checked in
// source order against the parameters (site `Arg`); evaluation order is the receiver, then the
// arguments left to right (callee value or view first for indirect calls); a `&mut` argument is a
// `Borrow(Reserved)` (two-phase, 4.4); a linear operand evaluated before one that may leave early
// gets a hidden `Let` and a release `Defer` (4.6).
//
// METHOD RESOLUTION.  `x.name(args)`: if `x` names a type, `member(T, name)` gives an associated
// item (plain call, `T.m(x, ..)`).  Otherwise `x` is checked as a place (a value is given a
// `Temp`), and `member(type of x, name)` answers in the language's order (resolve's contract:
// field, own method or associated item, family, interface member through a view or a bound,
// built-in method, method macro; associated item over reflection) with its steps.  The checker
// applies the steps as nodes: `Deref(implicit)` per `Deref`, then the receiver form of the
// method's signature: `&Self` an implicit `Borrow(Shared)`, `&mut Self` `Borrow(Reserved)`
// (T0602 on an immutable place), `Self` a `Load`; a linear receiver is moved only when it is a
// whole local (3.1), else L0106-style "cannot move" diagnostic.  `x.len` without a call on a
// method with no field of that name is the call (09:17).  A `Slot` is a `View` callee, a
// `Builtin` is checked against its row and becomes the row's `Op`, `Inline`, `Convert` or
// `Binary`, a `Macro` is expanded with the receiver as code, `None(..)` is N0004 with the data
// `member` returned for the help.
//
// STATEMENTS AND CONTROL FLOW.  Blocks are scopes; a statement's value must be discardable
// (T0905, T0908 warnings; linear L0004; variant alone T0108); `let`/`var` with a type check the
// initializer against it, without one infer it (and default its literal); `let` patterns,
// `let .. else`, `is`, `match` go to `pattern/`; `defer`/`errdefer` forms and their rules
// (T0803, T0806, L0201, L0205 detection) are here, their run-time effect is lowering's from the
// scopes.  `if` without `else` is `void` (T0801); a diverging expression has type `never`;
// statements after it are still checked (diagnostics), not reported as unreachable unless the
// spec says so.  `while` is `Loop` of `If`, `for` is `ForRange` or `Loop` over the iteration
// protocol's calls (T0811), `break v` only in `loop` (T0812).
//
// TEMPLATES (6.2).  The definition-time check is the same walk in `Mode.Template`: each
// `comptime T: type` is an opaque linear type (a `types` kind `generic/` supplies), a bounded
// parameter's members are found through the bound (`Bound` callee, `BoundConst`; T0302 for any
// other member), an unconstrained one's members are `Duck`/`DuckMember` with an opaque linear
// result type.  Reported in this mode: T0302 and every rule whose answer does not involve a
// duck-typed value; a construct whose operand is duck-typed is checked only for what linearity
// needs.  `comptime if T.linear { @compile_error(..) }` is `Unavailable` and ends the walk of the
// rest of the body for the linear case.  The tree goes to `analysis/linearity` only (L0006).
//
// HOW THE SIBLINGS PLUG IN.  `body/` calls `pattern/`, `errset/`, `closure/` at the syntax kinds
// they own, passing `&mut Cx`; they build their nodes, patterns and decisions with `cx`, bind
// locals with `cx.bind`, and check sub-expressions with `cx.value`/`cx.block`/`cx.place`
// (which come back here).  `generic/`, `iface/`, `macro/`, `comptime/`, `resolve/`, `tyexpr/` and
// `decl/` are reached through their queries and plain functions; none of them needs `Cx`.
//
//   syntax kind                    owner        entry
//   Is, Match arms, Let pattern    pattern/     check_pattern, exhaustive, compile
//   Propagate, Try, ?? , Ok/Err    errset/      propagate, or_else, construct, coerce_error
//   closure literal, call of a     closure/     closure, call_value, coerce_fn
//   fn value, |> pipeline
//   comptime region                ctx + Evaluator
//   macro call                     macro/ (expansion query) then the checker on the fragment
//   type in a body                 tyexpr/ (by syntax) or a region
//
// DIAGNOSTICS AND RECOVERY.  A failed sub-expression is an `Error` node of type `ERROR`; every
// rule that meets `ERROR` reports nothing and gives `ERROR`; a local whose initializer failed has
// type `ERROR`; a failed query result (`FnSig.failed`, `InstanceSig.failed`, `Absent.Unknown`,
// `Meaning.None` already reported by its owner) is used silently.  Statements recover one by one.
// Each diagnostic is reported where the walk finds it; the session orders them by position.  The
// type family always carries both types and `want.why`.  Not-yet-implemented constructs are
// `cx.unimplemented(what)`.
//
// MEMORY.  The check's arena (frames, bindings, memos, lists) is freed when the check returns;
// the tree is built in the pending table's memory; the `Check`'s slices in `db.keep()`.
//
// WHAT AN EDIT INVALIDATES.  An edit inside a body changes `item_body(f)` only: `checked(f)` runs
// again (one check), `error_set(f)` again when `f` infers its set (its users stay green when the
// set is equal), `body(f)` lowers the new parked tree; callers stay green (they read
// `signature`/`error_set`, never `checked`/`body`).  An edit to a head changes `item_head(f)`:
// `signature(f)` and then each caller's `checked` whose reads included it.  Relative positions
// keep every other diagnostic valid.
//
// SPEED.  300,000 lines a second per core: 10,000 lines in 33 ms, about 120,000 nodes (2.4 MB of
// records).  Rough split: syntax walk and records 12 ms, queries (memo hits, warm engine) 10 ms,
// conversions and type helpers 6 ms, scopes and bindings 5 ms.  No allocation outside the arena
// and the tree; no text formatted unless a diagnostic is reported.  Measured on the compiler's own
// sources at M1 and M3 (`body.bench`).
```

---------------------------------------------------------------------------------------------------
## C. Questions (decisions this design needs from the design owner)

Q1 layers.tsv: add `sema/ctx` (imports: base cir diag index jobs project sema/builtin sema/queries
   sema/query sema/tt source syntax targets types); add `sema/ctx` to body, pattern, errset,
   closure; `sema` (root) already may import everything.  OK?
Q2 Db has no `job()`: the checker needs the `Job` for `grow_stack`/`grow_stack_sized`
   (`CHECK_STACK`, deep nesting).  Add `pub fn job(self: &Self) &Job` to `sema/query`'s Db?
Q3 Memory: a compute function has `db.keep()` (results) and `ctx.alloc()` (the engine job's
   scratch, which is shared by every computation that job runs).  The check wants an arena of
   its own freed at the end, and the tree must go in `Pending`'s memory (its `alloc` is private).
   Proposal: `Pending.memory() Allocator` (pub) and `base.ctx.Scratch.init(that or a backing
   allocator Host exposes)` per check.  Which?
Q4 Compile-time regions inside a body: comptime/ imports neither tt nor lower, so it cannot
   evaluate a checked region.  Proposal above: an `Evaluator` interface in sema/ctx, implemented
   by the session wiring module in `sema/` (root) with lower + interp + comptime's Host;
   `lower/` gains "lower a nullary region tree" (same walk).  Alternative: a query keyed by
   (item, region syntax, bound compile-time values) owned by comptime/ that re-checks the region
   from syntax: needs comptime/ to import body (cycle).  I pick the Evaluator.
Q5 Where the `body` query's compute lives: body/ cannot import lower/.  Proposal: a wiring module
   in `sema/` root (`sema.wire`: registers every provider; computes `body` = take pending tree or
   re-check, lower, hash; implements Evaluator).  Its contract is new: one small lane.
Q6 (decided here, answering the coordinator's question) The type of a compile-time type
   parameter inside a template is a dedicated key, `TypeKey.Param(ParamKey { template: DeclId,
   index: u32, bound: ?TypeId })`: linear (the pre-check's opaque linear type), no layout, no
   values outside a template's tree, never in CIR for code (the verifier already refuses opaque
   types).  NOT a `Dyn` stand-in: a view is a free, sized value with view rules (T0303: no
   consuming `self` methods, `&Self`-only through `dyn &I`, `ViewConst`, `MakeView`), while a
   bounded `T` may be linear, is called with `self: Self`, and its calls must be `Bound` callees,
   not `View` ones; a stand-in would make every rule that tests "is this a view" wrong for
   parameters.  Not tt `Bound` nodes alone: those are the checker's output, the question is what
   `member` is asked with.  `member(Param{bound: Some(I)}, name)`: I's members (and embedded
   ones) as `Found.Slot(n)` with I's member signatures (`Self` = the Param type), plus reflection
   members; anything else `None(Missing)` and the checker reports T0302.  The checker makes
   `Callee.Bound(Method)` / `BoundConst` when the receiver is a `Param`, `View` / `ViewConst`
   when it is a `Dyn`.  `member(Param{bound: None}, name)`: `None(Unknown)`, and the checker
   makes `Duck`/`DuckMember` (result type: a fresh opaque `Param`-like duck type, generic/'s).
   Needs a `types` change (the pool's new key, text form `$T#index@template`, classify: linear,
   copyable false, layout refused) and resolve's `member` arm for it.  Owner: generic/'s lane
   asks main to grow `types`; resolve implements the member arm now against that key.
Q7 Diagnostics in Template mode: report everything not involving a duck-typed value (my reading
   of 6.2: errors independent of T are still reported once at definition; dependent ones at each
   instance).  Alternative: report only T0302/L0006 at definition.  I pick the first.  Note: an
   error independent of T is then reported by the template check and again by every instance;
   so instances of a template whose definition check failed report nothing of their own (they
   read `checked(template)`'s flag).  Confirm.

---------------------------------------------------------------------------------------------------
## D. Lanes (after confirmation these go into the contracts)

Order and dependencies (-> = needs):

 1. ctx        sema/ctx: Cx, Expect/Why/Site/Access/Mode/Binding/frames, Checker+Evaluator
               interfaces, descend guard + stack growth, diagnostics helpers, fake-checker tests.
               -> tt, queries, index (done).                                      [this lane, M1]
 2. body-core  job + `checked` provider, fixture harness (source in, tt dump + diagnostics out),
               the dispatch with every syntax kind present (unimplemented stubs), blocks, let/var,
               names and bindings, literals + defaults, `convert` with the M1 rows (literals,
               never, &[N]T, &mut->&, T->?T, Range), return, expression statements.
               -> ctx, resolve (lookup), tyexpr, decl (signature).                        [M1]
 3. body-ops   unary/binary/compare/logic/wrapping/saturating, comptime folding, literal
               adoption, `as` casts (T0402), distinct/secret operator sets.  -> 2         [M1]
 4. body-place places and access (T0601/T0602, L0106), field/index/deref/borrow/slice/len,
               struct/tuple/array literals (T0404, defaults as parts), enum cases and `.V`,
               assignment and compound assignment.  -> 2                                  [M1]
 5. body-flow  if/else, loop/while/for-range (counter rule), break/continue/values, never typing,
               labels, defer/errdefer statement forms and rules.  -> 2                    [M1]
 6. body-call  direct calls, arguments, evaluation order, Reserved borrows, release-on-early-exit
               hidden lets, method calls with member steps, builtin rows (methods, intrinsics,
               @builtins).  -> 2, 4, builtin                                              [M1]
 7. pattern    (contract exists; adjusted to take `&mut Cx`).  -> ctx, resolve           [M1]
 8. errset-1   ?, try, ??, Ok/Err/Some/None, declared sets, E!void tail, raised/callees.
               -> ctx, 2                                                                   [M1]
 9. lower      (contract exists; + region trees).  -> tt only (fixtures from tt.kit or body)
 10. wire      sema/ root: providers, `body` query, Evaluator.  -> 2, lower, interp       [M1]
 M3: closure (-> ctx, 2, 6), errset-2 (inferred sets, query, @from lifts), generic (instance,
     argument inference, template mode, Q6), iface (views, Arg coercion), comptime (regions via
     wire, reflection), macro (expansion sites), body-std (for over iterators, List/String/Str
     coercions, pipelines, select/expect/measure desugarings).
Parallel once 1 and 2 land: 3, 4, 5, 7, 8 together; 6 after 4; 10 after 2 and lower.
