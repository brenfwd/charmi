## CIR checkers

Four analyses run over the checked CIR of every lowered function (charmc/src/checkers/): linearity, borrow, ranges and
the call graph with the stack bounds.  The first three are forward dataflow over the reachable blocks, one
`check_program` each, over functions that may run on worker threads (`checkthreads.charmi`); `dataflow.charmi` holds
the worklist and block orders they share.  `charmc debug cir` prints the checked CIR, `cir-lowered` the CIR before
them.

| Analysis | Files | Reports |
| --- | --- | --- |
| linearity | `linearity.charmi`, `linearity/` | L0001-L0004, L0101-L0106, L0202, L0006 |
| borrow | `borrow.charmi`, `borrow_fn.charmi`, `borrow_fn/` | B0001, B0002, B0101, B0102, L0104 |
| ranges | `ranges.charmi`, `ranges_fn.charmi`, `ranges_fn/` | P0001, P0002, P0101-P0104 |
| call graph, stack | `callgraph.charmi`, `stack.charmi`, `stack_help.charmi` | P0201, P0202 |
| other | `seal.charmi`, `csyms.charmi` | the `env.seal()` syscall policy, symbols an `@export` must not define |

### Linearity

Linearity runs first and owns the `errdefer` markers.  At `ErrDeferBegin` (`errdefer_begin`) it reads the states of the
copy's `places`: every obligation `Live` (or no place) means the copy runs; none means it is disarmed (the
instructions up to its `ErrDeferEnd` are skipped); a mix or a partly moved place is L0202 at the exit's span, the
named locals are put in conflict and the copy is skipped.  `finish_errdefers` then deletes the disarmed copies and
removes every marker, so the borrow and range checkers, the call graph and codegen see plain code.  A diagnostic in a
copy's blocks gets the secondary label "the `errdefer` runs at this error exit".  `Local.held` marks the named holder a
user local is moved into while the call or literal it is an operand of is still built (`take(a, step()?)`): L0001 at
an error exit for such a holder explains that an `errdefer` naming the local does not cover it.

State per *tracked* local (linear or affine type), per field path of a struct or tuple, and per element of an array of
non-copyable values up to `types.MAX_TRACKED_ARRAY_LEN` (256): uninitialized, live, moved, or partly moved (with the moved paths).
Larger arrays and nesting beyond `MAX_NODE_DEPTH` (64) are opaque nodes without children: assigning a strict part
needs the node `Live` (L0101) and changes no status (L0003 for a linear part).

- A join of differing states is L0102 at a loop header (the back edge disagrees with the entry) and L0002 elsewhere
  (at `merge_span`); the joined state is then an error-suppressing conflict.  `Moved` and `Uninit` join silently.
- Move of a non-`Live` place: L0101.  Assign to a `Live` linear place: L0003 (an assignment right after `StorageLive`
  is initialization).  `StorageDead` of a (partly) `Live` linear local: L0001.  `Discard` or `Destructure` of live
  linear parts: L0004, grouped by the `_` that left them (`wild_spans`), else at its own span.
- Affine locals (`&mut T`) get L0101 on use after move and none of L0001, L0002, L0102, L0003.
- Enums are leaf nodes: a payload place `e.<k>` is part of `e`; moving a non-copyable payload out consumes `e`;
  `Destructure(e, variant=k)` consumes an enum whose variant `k` has a copyable or no payload, anything else is an
  internal error (I0001); `Discriminant(e)` is a read.  `TakeElem(a, i)` needs the holder `a` live and changes no
  state; `IterEnd(a)` marks it consumed with no L0004.
- A call to a `callable_once` function (a linear closure's call) whose receiver is no longer live is L0105 instead of
  L0101.  Names in diagnostics: `place_name` renders `(*self).x` in a closure's call function as the capture `x`; the
  hidden captures of a closure value are shown as the closure, so L0001, L0002, L0102 and L0004 name `c`, never `c.t`.
  L0001 for a holder with a `Local.note` reports that note, and for a pipeline's topic (`Local.topic`) at its `|>`
  says the right-hand side must consume `_`.
- Views: a mutable view is affine, so a moved one used again is L0101; `MakeView` and `Upcast` use their operand,
  `ViewConst` reads its place, a view call's view is its first argument.
- In an `Assign` marked `raw` (`p.read()`, `p.write(x)`), a place whose last dereference is of a raw pointer
  (`in_raw_memory`) is memory the pointer owns: moving a linear value out of it is no L0106, assigning one into it no
  L0003.

`check_program` first checks `cir.Program.prechecks` in pre-check mode (`Diagnostics.precheck_depth`: every L-code
becomes one L0006, everything else is dropped), then the functions, adding an instance's `instance_notes` to the
errors found in it.  `cir.Forget(place)` (pre-check functions only) puts the local into the conflict state.  An error
reported in a block with `iterations` (an unrolled `comptime for`) is reported once per (code, span, message), with a
note per label naming the iteration.  The linearity and borrow checkers also run from sema on comptime code lowered by
`lower_for_checks`; such a function is never compiled.  For a top-level evaluation (`Function.frozen_result`) the
borrow checker reports no B0102 and no B0101 at the `StorageDead` of a `frozen_locals` local.

### Borrow

Loans are created by `Ref` rvalues.  A forward may-hold analysis tracks which loans each local may hold (a copy or
move of a reference propagates; a call returning a reference holds the loans of the argument references its result
can be derived from; assignment kills), a backward liveness analysis gives the live locals, and a loan is live where a
live local may hold it.  Each instruction is checked against the live loans on overlapping places of the same base
local:

- read or copy of the place, or a shared `Ref`, while a **mut** loan is live: B0001;
- `Ref(mut)` while a mut loan is live: B0001, while a shared loan is live: B0002; assignment likewise;
- move of a **linear** place while any loan is live: L0104; of a non-linear place: B0002;
- `StorageDead` of a local with a live loan: B0101.

Accesses through a reference (`ProjDeref` on a reference local) are not accesses of the borrowed local.  `MakeSlice`
holds the loans of its pointer, `MakeEnum` those of its payload, `IndexRef` those of its pointer, `TakeElem` is a read
(a move for non-copyable elements) whose result holds the holder's loans; `RawAddr` and casts to raw pointers create
no loan and are checked as reads; a payload place `e.<k>` overlaps `e`.  A two-phase receiver loan conflicts only with
moves until the call that consumes its temporary, where it is checked like a fresh `&mut`.  One conflict is reported
per place and source position; a `Ref(mut)` that conflicts with the loan it created in an earlier loop iteration is
reported as "borrowed again", naming the holder and the assignment that stored the loan.

**References that leave the function.**  Each reference-carrying parameter holds a pseudo-loan EXTERNAL
(`Loan.param`); storing through a reference that holds one puts the stored loans into always-live outside memory
(`SINK`).  A call may store argument loans through any `&mut` reachable from an argument, at any depth (`call_stores`,
`borrow_fn/holds.charmi`): every loan the argument holds whose place could hold a reference to a stored loan's place
receives it, and outside memory too if a pointee type reachable in the argument could hold one.  Raw pointers count as
references to memory of their pointee type, even behind a shared reference.  At a `Return` whose value holds
references (`check_returned_borrows`, B0102), every loan it holds must be EXTERNAL or a reborrow; for a result type
containing a view type the EXTERNAL loans of all `return`s together must be one parameter's.  A loan on a temporary
still held by outside memory at a `Return` is B0101.  `collect_returned` gathers the frame loans any return may hold,
so their local's `StorageDead` does not report them again.

**Overlap and ownership rules** (`borrow.charmi`): the pointee tests (`compatible`, `can_point_into`, `types_overlap`)
match a pointee that is part of the memory or one that encloses it.  A std owner (`OWNS_POINTEE`, `Box(T)`) counts a
raw pointer field as its pointee stored inline (`owned_field`); a struct declaring `SEALED_FIELDS` (`Allocator`) has
no components but itself; one declaring `INTERIOR_MUT` is writable behind a shared reference.  A B0001, B0101 or B0102
inside a std function instance gets the note naming a user type and field that keep the reference.

**Views and `dyn`.**  `MakeView` and `Upcast` hold their operand's loans; the reborrow `Ref(*w)` is an ordinary loan on
`*w` of an erased type that stands for each concrete type of the interface's tables, so it freezes `w` while it lives;
the result of a view call holds every loan of its view.  A store through a `dyn I` argument reaches a target only if
`view_may_store` (the target can hold a reference to a type reachable in a parameter of one of `I`'s view-callable
methods, `ViewLayout.ref_params`), and a loan is stored behind the view only if `view_may_receive` (one of
`ref_params` can point into its place, the place owns raw memory, or it is the view's own referent).  So
`worker(&gpa, w)` with `w = dyn io.Writer(&mut stdout)` leaves `gpa` unborrowed.  A *sealed* view (`sealed_view`: the
interface has no view-callable method taking or returning reference-holding memory, `dyn &RawAllocator`) is not
looked behind.  The pointer of a `linear dyn I` counts as the erased value of `I` stored inline.

**Raw memory.**  `call_stores` stores a loan of a place that owns raw memory into a reference-holding target only when
an argument carrying the loan reaches raw memory itself or the target can point into a type reachable through such an
argument (`carriers_may_point`).  `writable_pointees` leaves out memory behind only shared references or views.

**FFI.**  A place through a union member conflicts with the whole union (`union_alias`); `check_packed_ref` reports
T0603 where a reference or raw address of a packed field is made.

### Ranges

An intraprocedural interval analysis per function (`ranges_fn.charmi` and its parts) and the no-panic arithmetic
obligations.  State per program point: an interval per tracked place (integers, `bool`s, enum discriminants; a place
without an entry has its type's bounds, a slice's `len` is `[0, isize.MAX]`; projections are fields, constant indices,
variant payloads and dereferences of references, never of raw pointers), the facts a `bool` place implies when true or
false, and which integer places hold copies of one value.  A `Branch` assumes its edge's facts (a contradiction makes
the edge dead); a comparison narrows every member of its operands' copy classes.  Assignment kills a place's facts and
its parts'; a `&mut` borrow kills the borrowed place; raw memory turns tracking off for the places it can reach; no
facts are kept for a key through a union.

Iteration is a priority worklist in reverse postorder: a header's entry state accumulates (`WIDEN_DELAY` = 2 plain
joins, then widening to the type bounds), and a loop is narrowed (`narrow_loop`, descending sweeps over its natural
loop) before its exits flow on.  States are pruned to the successor's live locals on every edge and are copy-on-write.
There is no separate check pass: every transfer records the `Assign.proven` values and reports it would make, and
after the worklist the blocks are walked in reverse postorder and each recorded list is applied (`apply_checks`).  A
block whose final entry state differs from the one it was last transferred from is transferred again.  Blocks no
feasible edge reaches are not checked.

**Obligations.**  Each `cir.OpSite` operation is checked: P0101 when the exact result's interval leaves the type
(reported only in an `@no_trap` function; elsewhere an unproven operation traps at run time, see
[Codegen](09-codegen.md)), P0102 when the divisor's interval contains 0, P0103 for signed MIN / -1, P0104 when the
shift amount is outside `[0, bits)`, each at `OpSite.span` with a note giving the intervals, once per (code, span).  An
`IndexRef` with a site needs `0 <= index` and `index + 1 <= len`, a `MakeSlice` with a site
`0 <= start <= end <= len` (P0001), a `Cast` with a site into a `Range` the operand inside its bounds (P0002); a
vector lane index (P0001) and scalar shift amount (P0104) are checked in `check_vector_op`, other vector values carry
no interval.  A proven integer `add`, `sub`, `mul`, negation or in-range shift gets `Assign.proven`, and so does a
proven `IndexRef`, `TakeElem` or `MakeSlice`: codegen emits `nsw` / `nuw` and `inbounds` for them.

**Relational facts.**  A key under place `p` records the interval of `t - p` for another tracked place `t`
(`rel_key`); joins, widening, narrowing and pruning treat it as an ordinary fact.  Comparisons of two tracked places
create them, `dest = src +/- c` shifts them, `a - b` meets its interval with one; killing either place forgets the
fact.  `proves_le` tries the intervals, then a difference between copies of both sides, then one difference through a
third place.  A reborrow `&mut *s` of a slice maps to `s`, so `s[a..s.len]` of a `[]mut` is proven like a `[]T`'s.

### Call graph and stack bounds

`run_time_roots` lists the functions run time starts from: `main` and every `@export` function; in a program without
`main` (`charmc check` of a library, the language server) every `pub` function the program declares and every function
a `pub` constant holds; every checked test and the test runner; thread entries.  `mark_reachable` sets
`Function.reachable` and `VTable.reachable` to the closure of the roots: a reachable function reaches every `Call.func`,
every function a `Const` in it holds (an address taken counts as reachable without a visible call), and the tables of
its `MakeView`s with their embedded tables.  `build` makes a `CallGraph` of the reachable functions only: a direct call
is an edge, an indirect one an edge to every address-taken function of the callee's `fn` type, a call through a view an
edge to its slot in every reachable table of the interface.  P0201 and P0202 therefore see what runs at run time: a
function only comptime code calls is outside the graph (the interpreter's frame limit, C0002, bounds it).  Linearity,
borrow and ranges still check every lowered function.

`check_recursion` (P0201) finds strongly connected components (`sccs`, Tarjan, iterative) of the graph without breakers
(an `unsafe fn` or an `@recursive` function) and without calls in `unsafe` blocks; per cyclic component `find_cycle`
gives the shortest cycle through its first function, reported at its closing call.  `compute_bounds` (`stack.charmi`)
gives each function's bound over the condensation: a non-recursive function's frame (LLVM's reported size, plus
`FRAME_OVERHEAD`) plus its deepest callee (an extern: its `@stack_hint` or `DEFAULT_EXTERN_STACK`); for a recursive
component each `@recursive` function contributes `max_depth` pieces of its frame plus the deepest of its other callees.
`check_stack_bounds` adds `LEAF_RESERVE` and reports P0202 with the path the bounds record, showing at most
`MAX_PATH_STEPS` steps (the first ones, a count of those left out, the last `PATH_TAIL_STEPS`); P0201 caps its cycle the
same way.

**FFI.**  A call through a C function pointer is an edge to the synthetic `C_POINTER` extern (stack as an extern without
`@stack_hint`); C-ABI functions are roots; `c_entry_extra` adds the deepest C entry's bound to every extern call
outside the C entries, and the driver's stack stage checks each reachable C-ABI function against `FOREIGN_STACK`.

### Shared machinery

- **Worklists.**  The dataflow fixpoints use `dataflow.RoundQueue`, a heap of (round, position) pairs over the blocks'
  positions in the visiting order (reverse postorder forward, reversed backward), each position queued at most once;
  a block whose out-state or live-in set changes queues its successors (forward) or predecessors (backward), in the
  current round if the visit has not reached them yet, else in the next.  It makes exactly the visits a round-robin
  sweep would that can change a state, in the sweep's order, so the states and the join errors linearity reports while
  iterating are the sweep's.  The guard is `MAX_ROUNDS * blocks` visits.
- **One copy per visit.**  The linearity transfer works on the state it is given in place, so one state copy is made
  per visit.  The copy is copy-on-write: it shares the per-local rows and copies a row before its first write.
- **Type memos.**  The borrow checker's type queries (pointees, overlap, raw reach, view stores) are memoized in one
  `TypeMemos` shared by every function of a `check_program`, since types are final after sema.  `types.is_linear`,
  `contains_ref` and `contains_mut_ref` cache a nominal type's answer only when the walk saw nothing unfinished
  (`kind_complete` marks a nominal whose fields are final).
- `types.MAX_OBJECT_SIZE` is 2^61 - 1: LLVM counts type sizes in bits in 64 bits.
