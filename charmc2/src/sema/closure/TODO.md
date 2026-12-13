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
