# sema/closure/: closures and function values

Layer 5.  Depends on: layers 0-4, `sema/ctx`, `sema/tt`, `sema/queries`.  Milestone 3.  It is below `body/`: it
checks a closure's body back through `cx.block` inside a body frame of its own (`cx.enter_body` / `leave_body`)
and records captures in that frame.

## Surface for `body/`

`closure(cx, at, want) NodeId` (a literal: the `Aggregate(Closure)` with its body made by `cx.closure_body`),
`call_value(cx, at, callee, want) NodeId`, `coerce_fn(cx, node, want) ?NodeId` (the function rows of `body/`'s
coercion table), `pipeline(cx, at, want) NodeId` (`|>`), each taking `cx: &mut sema.ctx.cx.Cx`.
Specification: section 3.10 and the closure rules of chapter 4; inventory sections 3.10 and 5.7.

## Owns

- Checking a closure literal: its parameters (from the expected function type where there is one), its body as
  a nested body with its own scope, and its **captures**: which outer locals it uses and how each is captured
  (by copy, by reference, by move), as the specification decides it.  The capture list is explicit in the typed
  tree.
- The closure's type: a nominal type per closure literal (keyed by the literal's position inside its
  declaration and the enclosing instance), its linearity (a closure that captures a linear value is linear and
  may be called once), whether it may cross a thread boundary.
- Coercions: a closure without captures to a function pointer; a closure to a `dyn` view of a function
  interface; a closure passed to a compile-time function-typed parameter (the callee is instantiated for the
  closure's type).
- Calling a closure or a function value, including the `@noescape` promises of function types (section 4.4).
- Pipelines (`|>`) and the other function-composition forms of the language, as desugarings recorded in the
  typed tree.

## Lowering contract (for `lower/`)

A closure is an aggregate of its captures plus a function that takes the aggregate as its first parameter; the
function is an ordinary CIR function named by the closure's stable identity.

## Acceptance

- Fixtures: capture modes, nested closures, closures in loops, linear captures and the call-once rule, each
  coercion, the diagnostics for a capture that outlives its referent (these come from `analysis/borrow` once
  lowered; here only the typing diagnostics).
- The reject and run cases of the closure family.

## State (what passes, what is named left)

Done (modules `identity`, `written`, `uses`, `literal`, `coerce`; `body/closure_args`, `body/callee`, `body/access`):

- A closure without captures as a `fn` value (`coerce_fn`): a `Const` of its **thunk**, a function of the
  closure's `fn(P..) R` type, added to the tree beside the closure bodies (`Cx.thunk_body`, a `Body` whose
  `closure` is `None`) once per closure: it calls the closure's function on an empty closure value.  The
  closure function keeps one calling convention (the closure first), as rustc's closure shims do for a closure
  reified to a function pointer.  Lowering needs nothing new: it lowers every body of the tree, and a body
  with no closure takes no closure parameter.  Fixture `closure_fn_values`.
- The closure shapes are `checked`'s result: `Check.closures` and `Check.captures` (flat rows keyed by the
  closure's type, so that the result stays a `ValueCodec` value that is saved and fingerprinted), collected by
  `Cx.define_nominal`.  `type_of_decl` of a closure type reads the check of its owner (the nearest declaration
  that is no closure, an instance when the type has arguments) and serves the shape, as rustc's `closure_sig`
  reads what typeck of the owner stored.  The type is keyed by declaration and instance arguments, not by
  node alone: two instances of a generic function make two closure types from one node.  Inside the owner's
  own check the shape is still defined into the job's table first, so no query is asked for it (the owner
  would be a cycle).  Work test `closure_test`.

- Literals: captures `x`, `var x`, `&x`, `&mut x`; params and result from the written or expected `fn` type;
  inferred result; nested closures and closures in loops; T0104 (not listed), T0003 (untyped parameter without
  an expected `fn` type, arity), T0601 (assign to a by-value capture), T0001 closure versus `fn`.
- Calls of closure values (`value_call`): receiver by value, `&` or `&mut` from the capture modes, T0602 on a
  call through a non-`var` local, T0101 arity.
- Built-in rows with a function argument: `map`, `ok_or_else`, `consume`, `map_err`, `or_else_back` (result
  types of `OptionOfClosure`, `ResultOfClosure`, `ResultErrOfClosure`, `ResultOk` with a function).
- Fixtures `closures`, `closure_calls`, `closure_rejects`, `closure_builtins`, `closure_builtin_rejects`
  (`sema/body/fixtures`); the work test `sema/body/closure_test.charmi`.

Left, each a named stop or missing form:

- A closure without captures as a `fn` value stops as not implemented only when its literal is in another
  tree (a closure returned from another function) or its operand is computed (a call): the thunk needs the
  literal's body in this tree and an operand with no effect to drop.
- `@thread_spawn` closure arguments (C0005, B0101 notes naming the called function), T0109: need `comptime` and
  `generic` calls of `comptime F: fn(..)` parameters; nothing reads the attribute.
- Closures passed to a `comptime F` parameter, `impl fn(..) R` results, `return` and `?` with an inferred
  closure result, closure to `dyn` function interface, pipelines (`|>`, `pipeline`), linear closure call-once
  rules, L0105 (analysis).
- The note on a tail mismatch ("the closure's result type `T` comes from the expected type"), and the words of
  `or_else_back` with a wrong function (not probed).

## Deliberate stubs (`unimplemented(..)`)

Each is a named gap a program can reach today; the row names its message, files and owning directory.
`charmc2/tests/patterns.py` (`unimplemented-stub`) checks that every stub message has a row here or in an ancestor.

- "a closure made in another function as a `fn` value": not handled yet (coerce); owner: `sema/closure`.
- "a computed closure without captures as a `fn` value": not handled yet (coerce); owner: `sema/closure`.
- "a type with more than 64 compile-time expressions": not handled yet (written); owner: `sema/closure`.
- "types that name a compile-time parameter": not handled yet (written); owner: `sema/closure`.
