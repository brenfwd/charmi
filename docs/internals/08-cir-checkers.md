## CIR checkers

Phase 5.1 (D-290): linearity.py runs first and owns the `errdefer`
markers.  At `ErrDeferBegin` (`errdefer_begin`) it reads the states of the
copy's `places`: every obligation node `LIVE` (or no place) -- the copy
runs; none -- it is disarmed (`FnState.skipping` = its id, part of the
lattice: the instructions and terminators up to its `ErrDeferEnd` are
skipped; a join of differing `skipping` values drops it, transiently);
a mix or a partly moved place -- L0202 at `exit_span`, the named locals put
in conflict, the copy skipped.  The reporting pass records each copy's
decision (`errdefer_runs`); `finish_errdefers` then deletes the disarmed
copies (begin block `Goto(after)`, region blocks emptied to
`Unreachable`) and removes every marker.  borrow.py, ranges.py, the call
graph and codegen therefore see plain code; they treat the markers as
no-ops anyway, and `cir.fmt_inst` prints them (`errdefer_begin #k (..)`,
`errdefer_end #k`) for `--dump-cir`, which prints the program after the
checkers.  A `Discard` with `errdefer` set (an errdefer call's result) is
never L0004 here: sema reported a linear one.  A diagnostic reported in a
copy's blocks (`copy_exit`: block id -> `exit_span`) gets a secondary
label "the `errdefer` runs at this error exit".  `cir.Local.held` marks
the named holder `lower.hold_in_scope` moves a user local into while a
call or literal it is an operand of is still built (`take(a, step()?)`);
L0001 at an error exit for such a holder explains that an `errdefer`
naming the local does not cover it.

Phase 4h (D-202, D-203): views need almost nothing new.  linearity.py:
a mutable view is affine (`contains_mut_ref`), so a moved one used again
is L0101; `MakeView` / `Upcast` use their operand, `ViewConst` reads its
place; a view call's view is its first argument.  borrow.py: `MakeView`
and `Upcast` hold their operand's loans, `ViewConst` none; the reborrow
`Ref(*w)` is an ordinary loan on the place `*w` (type
`types.ErasedType(I)`), so it freezes `w` while it lives; the erased type
stands for each of the concrete types of the interface's tables
(`InterfaceType.view_types`): `ref_pointees` of a view is it (and what
those types point to), `has_component` / `_reaches` ask each of them,
`reaches_mut_ref` is true for a mutable view, and the result of a view
call holds every loan of its view (`call_result_loans`).  ranges.py:
the new rvalues carry no integer facts; the view call's two-phase reborrow
kills `*w` like any `&mut` receiver.  callgraph.py: a view call is an edge
to the function in its slot of every table of its interface
(`Program.vtables`), a function stored as a table constant is
address-taken.

**linearity.py** (spec 4.3): forward dataflow per function over reachable
blocks. State per *tracked* local (linear or affine type) and, for struct
and tuple locals, per field path, and for arrays of non-copyable values
(up to `types.MAX_TRACKED_ARRAY_LEN` elements) per element (`ProjIndex` is a
path element like `ProjField`, D-057): `Uninit`, `Live`, `Moved`,
`Partial(moved paths)`.
Opaque nodes (arrays of more than `MAX_TRACKED_ARRAY_LEN` non-copyable
elements, nesting deeper than `linearity.MAX_NODE_DEPTH`) have no child
nodes: assigning a strict part needs the node `Live` (L0101) and changes no
status (L0003 for a linear part); moving a strict part of one holding
linear values is I0102 (D-064).
`Destructure` reports the live linear parts it would drop grouped by the
`_` that left them (`wild_spans`), else at its own span; with
`drain_item` (a drain `for`'s hidden `Item(x, rest)`, from
`HPatTuple.drain_item`) a `_` loop variable is reported as the drained
element (D-246).
Join of differing states: L0102 at loop headers (back edge disagrees with
entry), L0002 elsewhere (at `merge_span`); after reporting, the joined state is
an error-suppressing `Conflict`. `Moved` and `Uninit` join silently. A Move of
a non-Live place: L0101. Assign to a Live linear place: L0003 (an Assign
directly after `StorageLive` is initialization). StorageDead of a (partly)
Live linear local: L0001. `Discard`/`Destructure` of linear Live parts: L0004.
Affine locals (`&mut T`) get L0101 on use-after-move but no L0001/L0002/L0102/L0003.
Enums are leaf nodes (D-070): a payload place `e.<k>` is part of `e`'s node
(reads need it live; moving a non-copyable payload out consumes `e`);
`Destructure(e, variant=k)` consumes an enum whose variant `k` has a
copyable or no payload, anything else is a contract violation (I0001);
`Discriminant(e)` is a read.
`TakeElem(a, i)` (a by-value `for` loop, D-080) needs the holder `a` live
and changes no state; `IterEnd(a)` marks it consumed with no L0004.
A `Call` reads its `callee` operand (an indirect call, D-090); the first
argument of a call to a `callable_once` function (a linear closure's call)
that is no longer live is L0105 instead of L0101 (D-092).  `place_name`
renders `(*self).x` / `*(*self).x` in a closure's call function as the
capture `x` (`closure_capture`).  The nodes inside a closure value (its
hidden captures) are shown as the closure (`Node.display` / `shown_ty` of
the closure, `Node.in_closure`): L0001 / L0002 / L0102 / L0004 name `c`, never
`c.t`, and their help says to call it (D-096).  L0001
for a holder with a `Local.note` reports that note instead of the
still-holding list (which elements remain is only known at run time); L0001
for a pipeline's topic (`Local.topic`) at its `|>` says that the right-hand
side must consume `_` (D-133), and to pipe a borrow `&t |> ...` when the
left operand was the place `t`; an L0101 whose "consumed here" is a topic's
left operand (`_FnChecker.topic_spans`) says the value was moved into the
pipeline (D-134).

Phase 4b (D-148, D-150, D-153): `check_program` first checks
`cir.Program.prechecks` in pre-check mode (`Diagnostics.precheck_depth`):
every L-code is one L0006 (`precheck_errors`), everything else is dropped;
then the functions, adding an instance's `instance_notes` to the errors
found in it (`note_instance_errors`, also in ranges.py).
`cir.Forget(place)` (pre-check functions only) puts the local into the
error-suppressing conflict state; the borrow checker ignores it.  Phase 4c
(D-156, D-161): an error linearity.py, borrow.py or ranges.py reports in a
block with `iterations` (an unrolled `comptime for`) is reported once per
(code, span, message) of the function, with one note per label, "in the
`comptime for` iteration `f = x`" (`diagnostics.iteration_notes`, the
checker's `cur_block` and `unrolled_seen`; an L0101 there is never L0102).  In an
`Assign` marked `raw` (`p.read()` / `p.write(x)`), a place whose last
dereference is of a raw pointer (`linearity.in_raw_memory`) is memory the
pointer owns: moving a linear value out of it is no L0106 and assigning one
into it no L0003 (D-150, D-153); `*p` and `*p = x` keep both.

Both checkers also run, from sema, on comptime code lowered by
`lower.lower_for_checks` (`check_function(fn, diags)` per function, D-144);
such a function is never codegen'd.  For a top-level evaluation
(`Function.frozen_result`) the borrow checker reports no B0102 (its result
is frozen, so it may borrow the frame) and no B0101 at the `StorageDead` of
a `Function.frozen_locals` local (the outermost block's locals live until
the result is frozen).

**borrow.py** (spec 4.4, simplified NLL): loans are created by `Ref`
rvalues; a forward may-hold analysis tracks which loans each local may hold
(copy/move of a reference propagates; a call returning a reference holds the
union of its reference arguments' loans; assignment kills); a backward
liveness analysis gives live locals; a loan is live at a point if a live local
may hold it. Access checks at each instruction against live loans on
overlapping places of the same base local:
* read/copy of the place, or shared `Ref`, while a **mut** loan is live: B0001
* `Ref(mut)` while a **mut** loan is live: B0001; while a **shared** loan is live: B0002
* assignment while a mut loan is live: B0001; while a shared loan is live: B0002
* move of a **linear** place while any loan is live: L0104; of a non-linear
  (affine) place: B0002
* StorageDead of a local with a live loan: B0101
Accesses *through* a reference (places with `ProjDeref` based on the
reference local) are not accesses of the borrowed local.
`MakeSlice` holds the loans of its pointer operand (a slice borrows like
the reference it was made from, D-058); `RawAddr` (`.ptr` of an array) and
casts to raw pointers create or keep no loan and are checked as reads.
`MakeEnum` holds its payload's loans, `IndexRef` (`xs.get(i)`, `for`
loops) those of its pointer, `Discriminant` is a read; `TakeElem` is a
read (a move for non-copyable elements) of the holder and its result holds
the holder's loans; `IterEnd` is no access; a payload place `e.<k>` overlaps `e`
(prefix rule) and the binding `Ref`s of a by-reference `match` are ordinary
loans (D-069).
References that may leave the function (decisions D-047, D-097): each
reference-carrying parameter holds its own pseudo-loan EXTERNAL
(`Loan.param`); storing through a reference that holds one puts the
stored loans into always-live outside memory (SINK); a call
may store argument loans through any `&mut` reachable from an argument, at
any depth (`call_stores`, refined by D-093): every loan the argument holds
whose place could hold a reference to a stored loan's place receives it,
outside memory too if a pointee type reachable in the argument could hold
one (raw pointers count as references to memory of their pointee type
here, even behind a shared reference, so `slot.put(&x)` for `Slot { p:
*mut &i32 }` makes `slot` borrow `x`; a value owning such memory carries
its loans, `carries_loans`, D-099) -- except the argument's own pointee when it always points into the
frame (`local_ref`: a reference local, not a parameter, whose every
definition is `&mut x` of a place not behind a deref, a borrow through one
deref of another such local, or a copy of one, and which is never mutably
borrowed itself: a closure receiver, `let r = &mut add`, its reborrows,
`map`'s `$map_fn`); a loan on
a temporary still held by the outside memory at a `Return` is B0101
there.  A call's result holds only the argument loans its type allows
(`call_result_loans`, D-097, D-099): arguments a reference in the result
could be derived from (compatible pointee types, or the argument reaches a
raw pointer: it may own memory of any type), and of their loans those
`value_loans` keeps: the EXTERNAL ones, those on a place the result could
point into, and those on a place reaching a `&mut` (a reborrow through it)
or a raw pointer (memory it owns, `cell.get()`).  The same filter applies
to a reference copied out of memory behind a reference (`copy (*hr).r`,
`operand_loans`): it holds the loans stored there, not the container's.
A sealed view's pointees stop at its erased pointee; a kept loan on a place
that may hold an allocator object also keeps that place's local's loans
(transitively, D-246).  The overlap tests (`compatible`, `can_point_into`,
`types_overlap`) match a pointee that is part of the memory, or one that
encloses it (`encloses`) -- except an allocator object, the erased pointee
of a sealed view, which encloses nothing: a view of one is made only from a
reference to the whole object, so a `[]u8` is never an `Allocator`'s
source and a `List(u8)` copied from it borrows only the allocator (D-419).
Final owner rules (D-233, D-279): a std owner's raw
pointer field counts as its pointee stored inline (`owned_field`), the
pointer of a `linear dyn I` as the erased value of `I` stored inline
(`_reaches`, `ref_pointees` and `has_component` agree, D-281: a reference into
the box -- the erased value or any part of it, `&u32` into a `Step` -- keeps a
loan on the `linear dyn` place or on any holder of it, while the box is no
pointee of its own, so a drained element keeps nothing), and a std struct declaring `SEALED_FIELDS` (`Allocator`) has no
components but itself in `has_component` -- which is why `Allocator.depth` can
be a `u8` -- and a raw pointer to one owns no memory a stored reference could
point into (`reaches_open_raw`, D-400); one declaring `INTERIOR_MUT` is
writable behind a shared reference (`interior_mut`, D-400).  A B0001 / B0101 / B0102 inside a std function instance gets the
`note_stored_reference` note naming a user type and field that keep a
reference (its walk keeps a visited set keyed by type uid).
The type walks (`ref_pointees`, `has_component`, `reaches_mut_ref`,
`reaches_raw_ptr`) never empty their `visiting` set, so they are linear on
type DAGs, and the filter's queries are memoized per function.  At a
`Return` whose value holds references (`check_returned_borrows`, B0102):
every loan it holds must be EXTERNAL or a reborrow (a place behind a
deref, judged by the loans it inherits); for a result type containing a
view type the EXTERNAL loans of all `return`s together must be one
parameter's (B0102 at the first `return` in source order that adds a
second one).  `collect_returned` gathers, before the check pass, the frame
loans any return may hold, so their local's StorageDead does not report
them again as B0101, and that first `return` (D-099).  One conflict
(B0001 / B0002 / L0104) is reported per place and source position.  An indirect
call's `callee` is a read.  A two-phase receiver loan
(decisions D-048) conflicts only with moves until the call that consumes its
temporary, where it is checked like a fresh `&mut`.
The instruction that creates a loan and the instruction that last uses it do
not conflict with themselves.  A `Ref(mut)` that conflicts with the loan it
created itself in an earlier loop iteration is reported as "borrowed again"
with the live named local holding that loan and the assignment that stored
it there (found by replaying the may-hold transfer from the fixpoint, D-083).
A block's entry state keeps only the holders live at its entry (and SINK;
the borrow checker's `liveness` runs before the may-hold fixpoint): a dead local's loans
are never read again before it is redefined, so the states stay as small
as the live references (phase 3b: every runtime index borrows its array,
D-119).
Places are named by `linearity.place_name`; `*tmp` of a temporary with a
`Local.referent` renders as the referent, and a field or element through
references is written with auto-deref (`r.x`, not `(*r).x`, D-097;
`rr.a[1]` through two, D-099).  A closure's receiver parameter is named
by its captures in B0102 (`param_text`).

**ranges.py** (spec 5.2, 8.1 step 6; decisions D-113, D-114, D-118, phase 3a):
an intraprocedural interval analysis per function and the no-panic
arithmetic obligations.  State per program point: an interval per tracked
place (`State.vals`: local -> projection key -> `(lo, hi)`; integers,
`bool`s, enum discriminants; projections are fields, constant indices,
variant payloads and dereferences of references, never of raw pointers; a
place without an entry has its type's bounds, a slice's `len` `[0,
isize.MAX]`), the facts a `bool` place implies when true / false
(`State.preds`, from comparisons, `not`, `and` / `or` and the joins of
their short-circuit CFGs; at most 64 facts per side), and which integer
places hold copies of one value (`State.same`: each place -> the root of
its class; tuple and struct fields built from places are members too; a
class whose root is reassigned or dies takes a new root).  A `Branch`
assumes its edge's facts (a contradiction makes the edge dead; an empty
meet on a variant payload is no contradiction, it means "the enum holds
another variant", D-118), and a comparison narrows every member of its
operands' classes.  Assignment kills a place's facts and its parts'; a `&mut`
borrow (`Ref` mut, a mutable `IndexRef`) kills the borrowed place, a call
kills the places of the two-phase `&mut` temporaries it receives; raw
memory turns tracking off (`scan_memory`: a `RawAddr` local, every borrowed
local of a function converting a reference into a raw pointer, every place
behind a reference in a function touching raw memory).  Iteration: a
priority worklist in reverse postorder; non-header entry states are the
join of their incoming edges, a header's accumulate (2 plain joins of
back-edge changes, then widening to the type bounds); a loop is narrowed
(`narrow_loop`: 2 descending sweeps over its natural loop, `find_loops`)
as soon as none of its blocks is queued, before its exits flow on; a final
pass transfers every block once and reports.  States are pruned to the
successor's live locals on every edge (`liveness`, `dying`); the per-local
maps are copy-on-write (`State.owned`).  Cost (D-118): states with the
same `State.anchor` descend from one state and record what changed since
in `vdirty` / `pdirty` / `sdirty`, so their join (`join_near`), widening,
narrowing and comparison visit only that; `FunctionRanges.mentions` /
`same_index` map a local to the pred keys / copy links that may mention it,
so a kill or a prune visits those, not every live pred; a state takes a new
anchor once 32 entries are dirty.  A loop is narrowed only when a widening
jumped one of its header's bounds (or an inner loop's narrowing fed it).
The work is the number of blocks times about (loop nesting depth + 2),
each visit costing what it changes (`PerformanceTests`).  Each `cir.OpSite` operation is
checked there: P0101 when the exact result's interval leaves the type, P0102
when the divisor's contains 0, P0103 for signed MIN / -1, P0104 when the
amount is outside `[0, bits)`, each at `OpSite.span` with a note giving the
intervals and a help (`OpSite.help` for a compound assignment), once per
(code, span) (a `defer` body is lowered at each exit).  A proven integer
`add` / `sub` / `mul` / negation or in-range shift gets `Assign.proven`
(codegen: `nsw` / `nuw`, no mask; D-117), also for operations without a
site.  Blocks no feasible edge reaches are not checked.
Phase 3b (D-119..D-121): a `Range(T, lo, hi)` place has the bounds `[lo,
hi - 1]` (`type_bounds`).  **Relational facts**: the key `p.key +
(REL_MARK, t.local) + t.key` under `p`'s local holds the interval of `t -
p` (`rel_key`, `rel_target`; `bounds` of such a key is the difference of
the two places' bounds), so joins, widening, narrowing, preds and pruning
treat it as an ordinary fact; comparisons of two tracked places create
them (`eval_compare`), `dest = src +/- c` shifts them (`shift_rel_facts`),
a copy link dropped by a join becomes a difference `[0, 0]` joined with the
other side's (`join_same`), `a - b` meets its interval with one
(`difference`).  Killing or pruning either place forgets the fact
(`kill_rel_targets`, through `rel_owners`), after moving it to another
member of the place's copy class if one stays (`rehome_rels`); locals that
never took part in one skip the bookkeeping (`rel_holders`).  Obligations:
an `IndexRef` with a site needs `0 <= index` and `index + 1 <= len`, a
`MakeSlice` with a site `0 <= start <= end <= len` (P0001; its `len` operand
was computed by a wrapping `end -% start`, so no fact of that subtraction
can prove `start <= end`), a `Cast` with a
site into a `Range` the operand inside its bounds (P0002); `proves_le` tries
the intervals, a difference between copies of both sides (`class_of`,
`rel_between`), then one difference through a third place bounded by its
interval (`rel_facts_of`).  Every proven `IndexRef`, `TakeElem` and
`MakeSlice` (also without a site) gets `Assign.proven` (codegen:
`inbounds`, D-123).

**callgraph.py** (spec 5.5, 7.1, 8.1 steps 6 and 8; decisions D-127,
D-130, phase 3d; run-time roots and reachability, phase 4i, D-207):
`run_time_roots(prog)` lists the functions run time starts from, in
program order: `main` and every `@export` function (`Function.is_export`),
and -- only in a program without `main` (`charmc check` of a library, the
language server on a library module) -- every `Function.is_pub` (a `pub`
function or method the program declares: lowering sets it for no generic
instance, member of a constructed type or closure, which are reached
through their callers) and every function a `pub` constant's value holds
(`Program.pub_const_fns`, lowered from `HProgram.pub_const_fns`, which
sema collects from the frozen values, `sema.const_fns`; D-209); phase
5a's test entries -- every checked test (`Function.test_name`) and the
runner `Program.test_main` -- are roots too (D-211, D-212, D-215), and
phase 6's thread entries will join it.  `mark_reachable(prog, roots)` sets `Function.reachable` /
`VTable.reachable` to the closure of the roots: a reachable function
reaches every `Call.func`, every function a `Const` in it holds (an
address taken counts as reachable without a visible call; frozen static
data holds no function values, D-140), and the tables of its `MakeView`s
with their `embeds` (`reach_table`: their methods and the functions their
constants hold).  `build(prog)` marks reachability, then makes a
`CallGraph` of the reachable functions only: `functions` in program
order, `edges[i]` one `Edge` per callee of `functions[i]` (its first call
and first call outside `unsafe` blocks as `CallSite`s, `has_unsafe`), in
the order of first calls in block-id order; a `Call` with `func` set (or a
constant `callee`) is a direct edge, an indirect one an edge to every
`AddressTaken` function (a `Const` of a `Function` in a reachable
function or a reachable table: an operand of an instruction or
terminator; taken at the `Const`'s span, else the instruction's) whose
`fn` type equals the callee's, a call through a view an edge to its slot
in every reachable table of the interface.  So P0201 and P0202 see what
runs at run time: a function only comptime code calls (`const F =
fib(10)`) is outside the graph (the interpreter's 1,000-frame depth, C0002,
bounds it), and indirect calls have fewer candidates.  linearity.py,
borrow.py and ranges.py still check every lowered function.
`sccs(n, succ)` is Tarjan's algorithm, iterative, components in reverse
topological order.  `check_recursion` (P0201) runs it on the graph without
breakers (`is_breaker`: an `unsafe fn` or an `@recursive` function) and
without calls in `unsafe` blocks; per cyclic component (in order of its
first function), `find_cycle` gives the shortest cycle through the first
function by a breadth-first search, reported at its closing call.
`compute_bounds(g, frames)` gives each function's `Bound` over the
condensation: a non-recursive function's frame (`frame_table`: LLVM's
size, a derived symbol `f.x` counting for `f`, plus `FRAME_OVERHEAD`) plus
its deepest callee (an extern: `@stack_hint` or `DEFAULT_EXTERN_STACK`); a
recursive component's (`recursion_bounds`): `rest_depths` gives `deep[v]`
for each function that is not `@recursive`, the deepest stack through
calls among those only (over the condensation of that subgraph; a cyclic
part of it -- recursion through an `unsafe fn` or an `unsafe` block alone --
by `unchecked_depths`: pieces from its breakers through its other
functions, each counted once); each `@recursive` function heads
`max_depth` pieces of its frame plus the deepest `deep` of its callees;
a function's bound is its own `deep` (0 for an `@recursive` one) + the sum
of the pieces + the larger of the rejected frames and the deepest call
leaving the component.  `check_stack_bounds` adds `LEAF_RESERVE` and
reports P0202 with the path the `Bound`s record (`exit`, `recursion`),
showing at most `MAX_PATH_STEPS` steps (`shown_steps`: the first ones, a
count of those left out, the last `PATH_TAIL_STEPS`); P0201 caps its cycle
the same way.

### FFI in the checkers (phase 6a, D-331..D-336)

* borrow: a place through a union member conflicts with the whole union (`union_alias`); `packed_field_on` finds
  a packed field on a projection chain and `check_packed_ref` reports T0603 where a `Ref` / raw address of it is
  made.
* ranges: no facts are kept for a key through a union (`through_union`); a union `MakeStruct` records nothing.
* callgraph: a call through a C fn pointer is an edge to the synthetic `C_POINTER` extern (stack as an extern
  without `@stack_hint`); C-ABI functions are roots; `c_entry_extra` adds the deepest C entry's bound (plus
  `C_ENTRY_FRAME`) to every extern call outside the C entries, and the driver's stack stage checks each reachable
  `c_abi` function against `FOREIGN_STACK` (P0202).

### Vectors in the checkers (phase 5.3, D-319, D-326)

linearity, borrow and callgraph treat `cir.VectorOp` as `cir.Intrinsic`
(operands are reads).  ranges.py gives vector values no interval and checks
two obligations in `check_vector_op`: P0001 for a lane index (`BoundsSite`)
and P0104 for a scalar shift amount (`OpSite`).  linearity's terminator check
accepts an `Unreachable` with `hint` (the `unsafe` `hint.unreachable`).

### Phase 5f in the borrow checker (D-264)

`BorrowChecker.call_stores` stores a loan of a place that owns raw memory
into a reference-holding target only when an argument carrying the loan
reaches raw memory itself or the target can point into a type reachable
through such an argument (`carriers_may_point`).

D-265: a target held through a `dyn I` argument receives a store only if
`borrow.view_may_store` -- the target's type can hold a reference to a type
reachable in a parameter of one of I's view-callable methods
(`types.ViewLayout.ref_params`, recorded by `sema.view_layout` with
`ref_returns` for a method returning reference-holding memory).  So
`worker(&gpa, w)` with `w = dyn io.Writer(&mut stdout)` leaves `gpa`
unborrowed.  The "target can point into the stored place" test of a
mutable target uses `any_can_point` (D-245's place-inside-a-local rule).

D-266: for a `dyn I` argument the same filter applies to outside memory
(EXTERNAL targets: the holder types are narrowed by `view_may_store`), and
the stored loans are narrowed by `borrow.view_may_receive` -- a loan is
stored behind the view only if one of `ref_params` can point into its place
(or the place owns raw memory, or the loan is the view's own referent).  So
`work(&mut f, w)` with `w: dyn io.Writer` leaves `f: File` unborrowed even
when some Writer implementer holds a `&mut File`.

### Phase 5b in the checkers (D-220, D-222, D-229)

* `cir.projected_type` of `ProjDeref` on a slice is its element type, so a
  loan `Ref(*s)` on a slice place conflicts with any later use of `s`
  (linearity, borrow and ranges see it as a borrow of `s`); the range
  analysis copies `s`'s facts (its `len`) into the reborrow.
* `cir.Intrinsic`: linearity uses its operands (moves consume, so
  `mem.leak` consumes its operand); the borrow checker checks them as
  reads / moves and gives the result no loans; the range analysis treats it
  as an opaque value.
* Borrow `call_stores` uses `writable_pointees` (D-229): memory behind only
  shared references / views is no store target.
* Sealed views (D-232): `types.ViewLayout.accepts_refs` (set by
  `sema.view_layout`) is False when no view-callable method takes a
  reference-holding parameter or returns a reference / a pointer to
  reference-holding memory (`types.exposes_ref_memory`).  For such a `dyn`
  (`dyn &RawAllocator`) `borrow.sealed_view` holds: `writable_pointees`,
  `ref_pointees(store=True)` / `can_point_into(store=True)` (store targets)
  and `_reaches` (raw / `&mut` reach) do not look behind it.
* Std owners (D-233): `types.StructType.owner` is set by sema for a
  `linear struct` in a std module declaring `OWNS_POINTEE` (`Box(T)`);
  `borrow.owned_field` makes each raw pointer field count as its pointee
  stored inline in `ref_pointees`, `writable_pointees`, `has_component`
  and `_reaches`.
* The single-parameter view rule (D-231) ignored linear by-value
  parameters (`collect_returned`); the rule is gone (decisions
  view-many-params).
* Ranges (review fix): `FunctionRanges.reborrowed` maps a temporary
  assigned `&mut *s` of a slice to `s`, and `length_of` reads `s.len` for
  it, so `s[a..s.len]` of a `[]mut` is proven like a `[]T`'s.
* `types.MAX_OBJECT_SIZE` is 2^61 - 1 (D-234): LLVM counts type sizes in
  bits in 64 bits.

### Phase 5i: worklists, one copy per visit, kind caches (D-283, D-284)

The dataflow fixpoints run over a worklist, `linearity.RoundQueue`: a heap
of (round, position) pairs over the blocks' positions in the visiting
order (reverse postorder forward, its reverse backward), each position
queued at most once.  It starts with every block in round 0; when a
block's out-state (`linearity`, borrow's may-hold) or live-in set (both
`liveness` functions) changes, its successors (forward) or predecessors
(backward) are queued -- in the current round if the visit has not
reached them yet, else in the next.  So the queue makes exactly the visits
of the old round-robin sweep that can change a state, in the sweep's order:
the states, and the join errors linearity reports while iterating (L0002 /
L0102, `always=True`), are the sweep's by construction.  The guard is
`MAX_ROUNDS * blocks` visits.  `CHARMI_DATAFLOW_CHECK=1` also runs the old
sweeps (`_FnChecker.sweep` on a checker with scratch diagnostics,
`borrow.may_hold_sweep` / `liveness_sweep`, `ranges.liveness_sweep`) and
raises if any result differs (moved-at spans included).  The reporting
passes of linearity and borrow are unchanged (one transfer per block in
RPO); ranges.py's own priority worklist (`WIDEN_DELAY`, narrowing) is
untouched (its check pass is folded into it, below).  Visits per
block on the profile sample: linearity 2.18 -> 1.15, borrow may-hold
2.08 -> 1.05, borrow liveness 2.37 -> 1.15, range liveness 2.15 -> 1.10.
Loops still cost a second visit of what their back edges change (eight
nested loops: about one more visit per enclosing loop whose state
changes, D-283).

`linearity._FnChecker.transfer_block` transfers the state it is given in
place: every caller passes a fresh one from `block_in` (`join` copies
for one edge, builds a new state for several, `init.copy()` for none), so
one `FnState.copy` is made per visit.  The copy is copy-on-write (D-288):
it shares the per-local rows (`status[ti]`, `moved_at[ti]`), `owned[ti]`
says whether a row is the state's own, and `own(ti)` copies a shared row
before the first write -- the only writers are `set_conflict`, `reset`,
`set_nodes` and `mark_moved`, which also skip writes that change nothing.
`join` keeps a row shared when every incoming state brings that very row
and none is in conflict.  `Tracked`'s path queries are memoized per path
(their lists are shared and read only).

Borrow (D-288): liveness uses each block's composed `(gen, kill)`
(`block_gen_kill`) and the instructions' memoized uses / defs
(`block_ud`, also read by the check pass).  The type queries (`pointees`,
`compatible`, `reaches_raw`, `may_own`, `holds_raw_ref_memory`,
`writable_of`, `raw_pointees_of`, `point_into`, `has_part`, `view_stores`,
`view_receives`) are memoized in one `TypeMemos` shared by every function
of a `check_program`: they depend on types only, and types are final after
sema.

Ranges (D-288): `FunctionRanges.run` has no separate check pass any more.
Every transfer of the worklist runs with `checking` on and records, in the
block's `pending` list, the `Assign.proven` values (`set_proven`) and the
`report` / `report_at` calls it would make, replacing what the block's
previous transfer recorded, with the entry state it started from
(`checked_from`).  After the worklist the blocks are walked in reverse
postorder and each list is applied in order (`apply_checks`: the
`reported` dedup and D-161's iteration notes run there, as before).  A
block's last transfer starts from its final entry state, so this is what a
check pass would do; a block whose final state is another object is
transferred again (`ranges_rechecks`, 0 on the corpus).  The worklist itself
(`WIDEN_DELAY`, narrowing) is unchanged.

`types.is_linear` / `contains_ref` / `contains_mut_ref` answer leaves
(primitives, references, slices, views, pointers) without a walk and cache
a struct's or enum's answer in its `kind_cache` ("linear", "ref",
"mut_ref") when the query saw only final things.  `kind_complete` marks a
nominal whose fields are final: sema sets it when `create_struct` /
`create_enum` finish (the type left `defining`; never on a
`precheck_only` type), `make_option` / `make_result` at once; error sets,
closure structs and types made by reflection or macros stay unmarked.  A
walk that reaches an unmarked nominal, a `ParamType` (its `linear` is per
pre-check) or an `ErasedType` (its view types grow) is *tainted* and
stores nothing; a marked nominal reached inside a walk returns its cached
answer.  Only top-level answers are stored: an inner False may be partial
(cut off by `visiting`).

