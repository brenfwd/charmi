# sema/ctx/: the checker's context

Layer 5, below `body/`, `pattern/`, `errset/`, `closure/`.  Depends on: `base`, `cir`, `diag`, `index`, `jobs`,
`project`, `source`, `syntax`, `targets`, `types`, `sema/builtin`, `sema/tt`, `sema/query`, `sema/queries`.  It
imports no other `sema/` stage.  Milestone 1.

Holds the state of one body check and the door through which the checker's siblings call back into the checker.
It checks nothing itself.  The checker's design is `sema/body/TODO.md` ("Design"); this file is the context's
surface, its module comment's content, and the acceptance.

## Design (the module comment of `sema.ctx.cx`)

One `Cx` per check of one item: linear, made by `body/`'s job, ended by `finish` or `abandon`.  It owns the
`tt.build.Builder` (a stack: the item's tree, and above it the tree of a compile-time region being checked), the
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
  item and its stable key, its syntax and scopes, `Mode`, the `dyn &Checker`, the `dyn &Evaluator`, the scratch
  and tree allocators, whether facts are recorded.  `finish(self, main: tt.Body) Stop!Finished`
  (`Finished { tree: ?Tree, buf: Buf, check: Check }`: `tree` is `None` when the check failed) and `abandon`.
- `Expect { ty: ?TypeId, why: Why }`, `Expect.infer()`, `Expect.init(ty, why)`; `Why { site: Site, from: From }`;
  `From = Here(Origin) | Decl(Fingerprint, u32) | Nowhere`; `Site` (`Let`, `Assign`, `Arg`, `Return`, `Tail`,
  `BreakValue`, `Arm`, `Field`, `Elem`, `Payload`, `Operand`, `Cond`, `Index`, `Default`, `ComptimeArg`).
- `Access` (`Read`, `Move`, `Write`, `Borrow(BorrowKind)`, `Address(bool)`), `Mode` (`Code`, `Const`,
  `Template(TemplateKind)`), `Binding` (`Local(LocalId)`, `Const(ValueId)`, `Capture(u32)`, `Failed`).
- Dispatch (through the `Checker`, behind the recursion guard): `value(at, want)`, `infer(at)`, `place(at,
  access)`, `block(at, want)`, `convert(node, want)`.
- Tree: `node(ty, at, Node)`, `made(ty, Node)` (no syntax), `error_node(at)`, `pat`, `decision`, `local(..)`,
  `label()`, `tree()`, `origin(at)`, `closure_body(Body)`.
- Names: `binding(at) ?Binding` (index use of a `Name` node, through the source's scopes and hygiene), `bind(index
  local, Binding)`, `lookup(at, name) &Meaning` and `member(ty, name) &Resolved` (memoized `get`s), `refer`.
- Frames: `enter_body(BodyFrame)` / `leave_body()` / `body_frame()`; `enter_loop(LoopFrame) LabelId` /
  `leave_loop()` / `loop_of(at) ?&mut LoopFrame`; `enter_unsafe()`/`leave_unsafe()`/`in_unsafe()`;
  `enter_defer()`/`leave_defer()`/`in_defer()`; `enter_expansion(..)`/`leave_expansion()`.
- Regions: `enter_region()`, `leave_region(root, ty) Stop!Evaluated` (finishes the region's tree and calls the
  evaluator), `in_region()`; memo by (region syntax, `Const` bindings read).
- Errors: `raise(ErrorMember)`, `flows_from(Item)` (what `checked` returns).
- Diagnostics: `report(Diagnostic)`, `diag(code, at, message) diag.Builder`, `pos(at) Pos` (an expansion's
  position maps to its call site), `mismatch(at, have, want) NodeId`, `unimplemented(what) Stop`, `failed()`.
- Types: `pool()`, `display(ty)` (text in the scratch), `copyable(ty)`, `linear(ty)`, `is_error(ty)`.
- `Checker` (interface: `value`, `place`, `block`, `convert`, each taking `&mut Cx`), `Evaluator` (interface:
  `eval(cx, tree, ty) Stop!Evaluated`), `Evaluated` (`Value(ValueId) | Failed`), `CHECK_STACK`.

## Invariants

- Every recursion of checking passes through `Cx.value`, `place` or `block`; their guard (`descend`) is the one
  `@recursive` function of the checker and continues on a fresh job stack segment when its bound is reached.
- Nothing transient outlives the check: frames, bindings and memos are in the scratch; the tree in the tree's
  allocator; the `Check`'s slices in `db.keep()`.
- `ERROR` is silent: `convert` with `ERROR` on either side reports nothing; `mismatch` is the only T0001.
- A label is placed only in this item (relative `Pos`); a type that came from another declaration is named in a
  note with `LineAt.Decl`.

## Acceptance

- Unit tests with a fake `Checker` (a few syntax kinds) and a fake `Evaluator` over `sema.queries.kit.Session`:
  bindings through nested scopes and hygiene marks; loop and body frames; region memo; the recursion guard
  continues on a fresh segment at a depth of 10,000 nested parentheses; `finish` parks nothing on failure.
- A diagnostic in an expansion is placed at the call site with the macro's note.
- `./x next check`, `./x next test sema/ctx`, `./x next lint` pass.
