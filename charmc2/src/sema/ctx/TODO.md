# sema/ctx/: the checker's context

Layer 5, below `body/`, `pattern/`, `errset/`, `closure/`.  Depends on: `base`, `cir`, `diag`, `index`, `jobs`,
`project`, `source`, `syntax`, `targets`, `types`, `sema/builtin`, `sema/tt`, `sema/query`, `sema/queries`.  It
imports no other `sema/` stage.  Milestone 1.

Holds the state of one body check and the door through which the checker's siblings call back into the checker.
It checks nothing itself.  The checker's design is `sema/body/TODO.md` ("Design"); this file is the context's
surface, its module comment's content, and the acceptance.

## Design (the module comment of `sema.ctx.cx`)

One `Cx` per check of one item: linear, made by `body/`'s job, ended by `finish` or `abandon`.  It owns the
`tt.build.Builder`s (the item's tree, and while one is checked the tree of a compile-time region), the
job's `diag.Buf` (`Buf.for_decl` of the item's stable key: positions relative to the item), the source stack (the
item's syntax and scopes, and above them each macro expansion being checked: its fragment, scopes, hygiene mark
and `tt` `SourceId`), the bindings (per source, a dense array from `index` local to `Binding`), the body frames
(the item's own body and each closure literal in it: result `Expect`, result form, unsafe, defer and comptime
depths, captures), the loop frames (label, kind, the break `Expect` and the type the first `break v` fixed,
whether in the condition), the error accounting `checked` returns (filled by `errset/`), job-local memos of
`lookup` and `member`, and the two plugged views.  It borrows `&Db(Host)` (every fact about another declaration
is a query) and the `Job` (`Db.job()`).

`Mode` is data, never a second checker: `Code` (a run-time body), `Const` (a constant's initializer or a default:
runs only in the interpreter, `@in_comptime()` is `true`), `Template` (a generic's definition check, 6.2).
`in_region()` is orthogonal.

`Expect { ty: ?TypeId, why: Why }`: `ty` absent means infer; `Why` is the coercion `Site` and where the type came
from (an `Origin` in this item, or a declaration's key and offset), which the T0001 label or note names.  The site
decides which coercion rows apply.

Every recursion of the checker passes through `Cx.value`, `place` or `block`, whose one guard, `descend`, is
compiled `@recursive` with a bound; at the bound the check continues on a fresh stack segment of the job
(`Job.grow_stack`), as the query engine does, so depth is bounded by memory, never by a limit a program sees.

Regions: a compile-time region inside a body (`comptime expr`, `comptime { }`, a `comptime if` condition, an
`inline for` iterable, a compile-time argument, an array length, a type in a body that is not one by syntax) is
checked into a tree of its own (`enter_region` pushes a builder; the region is a nullary body), handed by
`leave_region` to the `Evaluator`, and the outer tree gets one `Const`.  A region names only compile-time known
bindings (a run-time local named there is C0003).  Results are memoized in the job by the region's syntax and
the `Const` bindings it read.

Views: the `Checker` and `Evaluator` views live in the `Cx` and are passed down, never stored in `Host` or in
anything shared (a `dyn` is neither `Send` nor `Sync`).

## Memory (decided)

- `Cx` takes two allocators and owns neither: `scratch` (a `base.ctx.Scratch` the job makes per check and frees
  when the check returns: frames, bindings, memos, temporary lists) and `tree` (where the tree is built).  Both
  come from `Host.backing`, the session's thread-safe general allocator (`Send` and `Sync`), which `body/`'s first
  part adds to `Host` (it needs the test kit, which builds the `Host`).
- The tree is linear and owns its lists: `park(item, tree)` keeps it, `take` or the end of the generation frees
  it.  `Pending`'s surface does not change and no arena travels with a tree (an arena and the values built in it
  cannot move together without `unsafe`).
- The `Job` comes from `Db.job()` (`sema/query`).

## Surface (module `sema.ctx.cx` unless named)

- `Cx`: linear; one per check of one item.  `Cx.init(parts: Parts) Stop!Cx` with `Parts` = the `&Db(Host)`, the
  item and its stable key, its `ItemSyntax` and `ItemScopes`, its module, `Mode`, the `dyn &Checker`, the
  `dyn &Evaluator`, the scratch and tree allocators, whether facts are recorded, `Types` and `Display` (the
  caller builds them: ctx cannot fill a facts `Table` or make `Sites`).  `finish(self, main: tt.Body) Stop!Finished`
  (`Finished { tree: ?Tree, buf: Buf, check: Check }`, `pub destructure`: `tree` is `None` when the check failed)
  and `abandon`.
- `sema.ctx.expect`: `Expect { ty: ?TypeId, why: Why }`, `Expect.infer()`, `Expect.init(ty, why)`,
  `accepts_any()`; `Why { site: Site, from: From }`, `Why.rule(site)`; `From = Here(Origin) | Decl(Fingerprint,
  u32) | Nowhere`; `Site` (`Let`, `Assign`, `Arg`, `Return`, `Tail`, `BreakValue`, `Arm`, `Field`, `Elem`,
  `Payload`, `Operand`, `Cond`, `Index`, `Default`, `ComptimeArg`); `Access` (`Read`, `Move`, `Write`,
  `Borrow(BorrowKind)`, `Address(bool)`, `needs_mut()`); `Mode` (`Code`, `Const`, `Template(TemplateKind)`).
- `sema.ctx.frames`: `Binding` (`Local(LocalId)`, `Const(ValueId)`, `Capture(u32)`, `Failed`), `BodyFrame`
  (result `Expect`, `ResultForm`, closure type, `unsafe_depth`, `defer_depth`), `LoopKind`, `LoopFrame` (label,
  kind, syntax, `want`, `break_ty`, `in_condition`).  `sema.ctx.sources`: `SourceFrame`, `Sources`.
- Dispatch (through the `Checker`, behind the recursion guard; each promises `@noescape` on the `Cx`):
  `value(at, want)`, `infer(at)`, `place(at, access)`, `block(at, want)`, `convert(node, want)`.
- Tree: `node(ty, at, Node)`, `made(ty, Node)` (no syntax), `error_node(at)`, `pat`, `decision`, `local(..)`,
  `tree()`, `origin(at)`, `closure_body(Body)`, `refer(at, Target)`.
- Names: `binding(at) ?Binding` (the index's use of a name of the current source), `local_of(at)`,
  `declared(at)` (the index local a binding node declares), `bind(local, Binding)`, `lookup(scope, name)
  Stop!Meaning` and `member(MemberKey) Stop!Resolved` (memoized `get`s), `source()`, `module()`.
- Frames: `enter_body(BodyFrame)` / `leave_body()` / `body_frame() &mut BodyFrame` (its `unsafe_depth` and
  `defer_depth` are the checker's to count); `enter_loop(kind, at, want) LabelId` / `leave_loop()` /
  `innermost_loop() ?&mut LoopFrame` (`None` outside every loop of the innermost body);
  `enter_expansion(Expansion) SourceId` / `leave_expansion()`.
- Regions (they do not nest): `enter_region()`, `leave_region(at, main: Body) Stop!Evaluated` (finishes the
  region's tree with `Builder.finish_next` and calls the evaluator; a failed region is `Failed`, unevaluated),
  `evaluated(at) ?Evaluated` (memo by the region's syntax and the generation of `Const` bindings), `in_region()`.
- Errors: `raise(ErrorMember)`, `flows_from(Item)` (what `checked` returns; each kept once).
- Diagnostics: `diag(code, at, label, message) Stop!diagnostic.Builder` (notes the macro in an expansion),
  `report(Diagnostic)`, `pos(at) Pos` (an expansion's position is its call's), `mismatch(at, have, want)
  Stop!NodeId`, `unimplemented(what) Stop`, `fail()`, `failed()`.
- Types: `pool()`, `types()`, `display(ty) Stop![]u8` (text in the scratch), `is_copyable(ty)`, `is_linear(ty)`,
  `is_error(ty)`.
- `Checker` (interface: `value`, `place`, `block`, `convert`, each taking `@noescape cx: &mut Cx`), `Evaluator`
  (interface: `eval(@noescape cx, tree) Stop!Evaluated`), `Evaluated` (`Value(ValueId) | Failed`), `Expansion`,
  `CHECK_STACK`, `STEPS_PER_SEGMENT`.

## Invariants

- Every recursion of checking passes through `Cx.value`, `place`, `block` or `convert`; their guard (`descend`)
  is the one `@recursive` function of the checker and continues on a fresh job stack segment every
  `STEPS_PER_SEGMENT` steps (`Job.grow_stack` keeps nothing of its closure, so the continuation may hold the
  check's `&mut Cx`).
- Nothing transient outlives the check: frames, bindings and memos are in the scratch; the tree in the tree's
  allocator; the `Check`'s slices in `db.keep()`.
- `ERROR` is silent: `convert` with `ERROR` on either side reports nothing; `mismatch` is the only T0001.
- A label is placed only in this item (relative `Pos`); a type that came from another declaration is named in a
  note with `LineAt.Decl`.

## Acceptance

- Unit tests with a fake `Checker` (a few syntax kinds) and a fake `Evaluator` over `sema.queries.kit_test.Session`:
  bindings through nested scopes and hygiene marks; loop and body frames; region memo; the recursion guard
  continues on a fresh segment at a depth of 10,000 nested parentheses; `finish` parks nothing on failure.
- A diagnostic in an expansion is placed at the call site with the macro's note.
- `./x next check`, `./x next test sema/ctx`, `./x next lint` pass.

Status: everything above passes (`sema.ctx.cx_test`: bindings, frames, the region memo, 10,000 nested steps
across stack segments, a failed check leaves no tree, T0001 at an expansion's call with the macro's note) except
bindings through nested scopes and hygiene marks, which waits for a stand-in checker that knows blocks and
`let` (or for `body/`'s first part, whose fixtures cover it).
