## charmc2 review (read-only). cir/interp, analysis and lower: four parallel reviewers, with their top findings re-read by me. jobs: reviewed by me, with 2 probes.
The probes ran in a scratch copy of the code at /tmp/claude-1000/-home-bforward-source-charmi/560c0311-8cb5-4b4f-9139-b50fbf21af67/scratchpad/c2 (both probe tests are at the end of src/jobs/job.charmi). No repository file was edited.

**Grades** (Correctness / Design / Readability / Tests / Perf)
- cir+interp: B- / B+ (MIR-like places, Miri-style provenance; no worklist dataflow, overlapping moves allowed) / B+ / B (the parse/print round-trip is fuzzed for crashes only) / C+ (a List allocated per instruction in check/verify; flow_storage repeats round-robin passes)
- flow: B+ / B (RPO sweep, no WTO/priority worklist) / A- / B / B- (a Fact cloned per edge)
- callgraph: C / B+ (iterative Tarjan, RTA-like dispatch chains) / B+ / B- / B
- ranges: B+ (128-bit saturating Num, thresholds then the type bound; no unsound verdict found) / B+ (zone-like) / B / A- (differential test over u8/i8) / C+
- linearity: C+ / A- (rustc MaybeInit move paths) / A- / B- / B+
- borrow: C+ / B (NLL-like, one origin per local, not Polonius) / A- / B / B- (`Alive` quadratic on a hot local)
- sema/lower (+inline_*): C / B- (destination-passing like rustc `expr_into_dest`, but no temporaries for operands; defers re-lowered at every exit, O(exits×defers), unlike rustc drop trees or SIL cleanups) / B / C (self-blessed goldens; every fixture argument is a plain local) / B-
- jobs: B- / B+ (work-stealing, leapfrog helping restricted to the subtree, TLA-modelled) / B+ / B+ (has borrow fixtures that must fail) / B
  - Memory ordering is sound: SeqCst Dekker on state and sleepers in finish/sleep_on, AcqRel on release.
  - Fiber stacks are always joined before return.
  - The `@noescape` memcpy argument in grow_stack_sized (job.charmi:224-255) holds, because the join happens on every path and the caller's frame is suspended. Two gaps: it relies on the per-thread scheduler never running an unrelated fiber during `join` (unstated), and on its two out-of-memory paths `f` is leaked even when it owns linear captures.

**Findings** (most severe first)
1. jobs/job.charmi:111-127 + 89-106 -- when the scope end's wait reports `.Cycle`, `end_scope` drops the Loans and returns Err(Bug) while the child still runs and still borrows data that dies once the caller returns -- PROBED: the child waits on the parent's `future_for` cell; the scope returned with the child not yet finished (`expected 3, actual 100`); use-after-free once the frame returns -- on a cycle, cancel and still wait every child, or `fatal_bug`.
2. jobs/record.charmi:228-231 -- `Boxed.drop` always leaks the closure ("one that never ran holds only borrows"). That is false: `spawn_future` *requires* owned captures. A cancelled or refused job leaks its owned `Future` clone and with it the parent record chain -- PROBED: `leaked 2 allocations (336 bytes)` -- give `Boxed` a type-erased `drop_unrun`; at minimum fix the comment. `?T` results are also always leaked (record.charmi:229), and no API moves a result out.
3. sema/lower/control.charmi:135-146 + expr.charmi:213 -- an assignment passes the target place as the destination, and `and_or` writes the left side there first -- `ok = true and ok` with `ok=false` gives true -- lower into a temporary when the right side reads the target.
4. cir/check.charmi:244-258 -- `writable` uses only the last deref ("last deref wins") -- for `r: &&mut P`, `%r.*.*.x = 1` verifies as a write through a shared ref. The same flaw is at :349 (slice) -- AND over every deref step.
5. analysis/borrow/holds.charmi:604-606 -- a "kept" param is not transitive through callees whose summary keeps it, or through extern/fn-value calls -- `g(p){f(p)}` where `f` stores `p` raw: the loan of `x` ends at `g(&x)` -- add the args to `holders.kept()`.
6. analysis/linearity/check.charmi:296,191,199 -- a join with a `None` edge stays Mixed, and every later check is silent on Mixed -- a double consume after `matched` is accepted -- make the slot Dead when its Live side came only from a None edge.
7. analysis/callgraph/stack.charmi:342 -- a back edge is skipped together with everything below its target -- a→b, b→a (unsafe-allowed), a→big 1 MiB frame, main→b: P0202 misses the 1 MiB -- count the target's acyclic depth once.
8. analysis/callgraph/reach.charmi:233,274 -- no call edges through `ViewUpcast` to an embedded interface -- recursion via `dyn Reader` from `dyn Stream` escapes P0201 and the stack bound -- link (I,T) tables into the chains of the interfaces I embeds.
9. sema/lower/expr.charmi:152-154 -- Binary/assign_op operands bypass `order.operands`; a lazy `Copy` is read after the right side -- `x + bump(&mut x)` adds the new x, with no B0003 -- copy into a temporary.
10. cir/check.charmi:400-413 -- casts compare only lane class, never the lane count or vector-versus-scalar; truncate never requires narrowing -- `%u8 = int_truncate copy %v` with `%v: @Vector(4,u32)` verifies.
11. analysis/linearity/tracked.charmi:531-551 -- `ref_places` maps a reassigned ref local to its first borrow -- `var r=&mut a; r=q; mem.take(r)` misses `a`'s L0001.
12. interp/exec.charmi:851-858 -- `ToRange` compares as i128 even when the source is u128 -- `Range(u128,0,2^127+1)` traps RangeFit for every value.
13. cir/text.charmi:317-332 vs parse.charmi:407 -- the header drops `@noescape`; a reparse changes the FnValue type and the fingerprint.
14. rw-lower2 inline_vector.charmi:312-338 -- store/load evaluate `at` before `xs`; inline_num.charmi:329 `try_from` reduces the source type to its base without casting the operand (FromRange missing).
15. jobs/slots.charmi grant + core.charmi enqueue -- `free_hint` is stored after `has_work` is read, so an enqueue can see the stale 0 → a job is queued, a slot is free and a thread idles (parallelism lost; helping keeps progress) -- after storing `free_hint`, re-read `queued` in `grant`.

**Slop smells**
- Copy-paste:
  - jobs/job.charmi:288-331 (`owned`/`held_by`)
  - four option_payload copies (rw-lower2 inline_option:55, inline_seq:107, inline_vector:233, inline:240)
  - callgraph/stack.charmi:239,248 (the same comment twice)
  - jobs/queues.charmi `take_descendant` scans its own queue twice
- Stringly dispatch with a silent else: rw-lower2 inline.charmi:67-99 (`row.name == "..."`, literals 0/1 used instead of SOME_CASE/OK_CASE).
- Dead or never-firing code:
  - record.charmi:230 `_ = ran` (dead field)
  - callgraph/recursion.charmi:168 (`or to == start` cannot fire)
  - lower/pattern.charmi:125 (`site.no = first` cannot fire)
  - ranges/eval.charmi:125 (reduces to `b.lo`)
- Silent fallbacks (`?? 0`, `?? continue`):
  - interp/decode.charmi:250,322,342,807,908; exec.charmi:853
  - memory.charmi:282-311 (an out-of-range load returns 0)
  - borrow/loans.charmi:100; holds.charmi:613
  - lower/call.charmi:120; read_tt_node.charmi:210 (u8 counter overflows)
  - callgraph scc/loops
- Stale prose:
  - jobs/pool.charmi "the compiler cannot check this ... only Send" (Loans now checks it)
  - pool.charmi "0.07 scheduler-lock ... per job" and "no thread parks while a slot is free" (the slots test admits it can)
  - borrow.charmi:265 "the times are those of the suite"
  - ranges/generated.charmi:7 "interpreter is not written yet"
  - "Observed" prose in callgraph/stack.charmi:36,434
- Magic numbers:
  - std/thread/loans.charmi:10 `RUN_NOW_STACK` 1 GiB (in effect disables the stack check)
  - stack.charmi:72,78 (512, 1184)
  - jobs/slots.charmi THREAD_STACK "about 38 KiB per level"
  - usize=8 hard-coded at interp calls.charmi:47, exec.charmi:65, intrinsic.charmi:181
- Test code in production modules:
  - lower/read_tt*.charmi (1,834 lines, imported only by the suite); bench.generated
  - jobs/testkit imported by slots, queues and job
- Hash tag collision: cir/hash.charmi:47-52 (TAG_SELF == TAG_NONE, TAG_COPY == TAG_SOME).
- Busy-wait in tests: jobs/job.charmi:717 (`yield_now` until sleepers > 0).
- Unchecked id packing: jobs/locals.charmi:enter_frame does not mask the thread into 12 bits, so for thread ≥ 4096 ids alias thread 0's.
