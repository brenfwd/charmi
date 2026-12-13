# Review 1 (independent, 2026-12-13): findings to fix — all paths under charmc2/src/

Grades: sema/query A-, analysis/borrow B+, backend/native B-, sema/tt B, base+jobs A-.

## Findings (most severe first)
1. sema/tt/tree.charmi:455,595,597,639,643 -- an id the tree never issued returns MISSING (kind 0 = Kind.Local), NO_LOCAL or NO_BODY (root 0): a bad NodeId reads as a real node -> silent miscompile; violates the fatal_bug rule. Fix: fatal_bug.
2. sema/tt/tree.charmi:1047,1051 -- unknown op decodes to .RtStackLeave and unknown callee code to .Fn (lines 1048-1049 do fatal_bug). Fix: fatal_bug everywhere.
3. backend/native/alloc.charmi:548,610,686,724,868-878 -- 12 places `?? &NONE` / `?? &VReg.MIN`: an indexing bug reads as "value dies here"/"vreg 0" -> frees a live register. Fix: checked accessor calling ctx.bug.
4. backend/native/alloc.charmi:402-735 -- names `ub ue db de w r s k j d v`; each step re-threads (comptime M, m, ctx, e, f, at, ...) through 9-10 params. Fix: a BlockWalk struct + InstRange{uses, defs}; real names.
5. backend/native/alloc.charmi:62,92,116,418,440,445,451 -- 11 `[64]` arrays with `& 63` masks alias reg 64 onto reg 0. Fix: MAX_REGS tied to RegSet's u64, comptime assert, checked indexing.
6. backend/native: no allocator unit tests (13 tests all whole programs). Fix: small fixtures with golden move/spill/reload counts.
7. sema/tt/tree.charmi:396-427, 727-1087 -- CONV_/CALLEE_/AGG_ u8 codes hand-numbered parallel to node.charmi enums (3 places per new variant); the only round-trip test (build.charmi:714) folds ~10 checks into one bool. Fix: codes from enum ordinals; comptime loop round-tripping every variant with named failures.
8. Name collisions: `Store` = base.store (session memory, query/db.charmi:44) and reuse policy (query/decl.charmi:51, engine.charmi:80); `Local` x3 (jobs.locals, query/state.charmi:186 job state, tt.tree); `Slots` x2 (base.slots, jobs.slots); Record, Body, Frame x2 each. Fix: rename (e.g. Reuse, JobState, RunSlots ...) and update all callers.
9. sema/query/state.charmi:37-54,103-108 -- colours/flags are bare u8/u32 consts; Body.colour is a plain non-atomic u8. Fix: Colour enum + typed flag sets; raw words only inside atomics. (Check the non-atomic colour for a data race.)
10. Fixture runner copy-pasted (begins, EXPECT, expectations, run_fixture, compare) in analysis/borrow/suite.charmi:52-450, linearity/suite.charmi:120-230, ranges/suite.charmi:42-221; interp/kit.charmi:48 copies `begins`. Fix: one shared fixture kit; `begins` -> std mem.starts_with. [dedup lane]
11. project/refs.charmi:11,54 own 39-keyword list + is_keyword duplicating base/sym.charmi:20-40. Fix: base.sym.is_keyword. [dedup lane]
12. sema/query/saved.charmi:217-220 -- header offsets 24/28/32/36 bare; content unchecked, so a bit-flipped fingerprint on disk is trusted; only header refusal tested (saved.charmi:612). Fix: named offsets, a body hash, a corruption test.
13. analysis/borrow: check.charmi:413 reporter.conflict with 8 positional args (two bools); report.charmi:442 returns unnamed (Code, []u8, []u8, []u8); borrow.charmi:453 walk_block 9 params. Fix: Pass struct, ConflictText struct.
14. analysis/borrow/check.charmi:402-403 -- report_conflict returns Ok without reporting when the loan has no place/inst. Fix: ctx.bug.
15. analysis/borrow/borrow.charmi:496-533 -- Lives clones a liveness BitSet per instruction (O(insts x locals) allocations). Fix: step the cursor with the walk; update the Cost section.

## Slop smells
- Checks that cannot fire: query/state.charmi:339,352,355; sema/tt/tree.charmi:442 (`?? Id.MIN`).
- query/state.charmi:165-170 Tally.clear loops over two split lists for no reason.
- Dead parameter: analysis/borrow/suite.charmi:275-282 add_member(.., method) then `_ = method`.
- Boilerplate: query/engine.charmi:248-267 shared_core == shared_gen; query/db.charmi:190-255 node lookup x4; analysis/borrow/borrow.charmi:475,482,490 same bug string x3; backend/native/alloc.charmi:231,550,710 banks[0].join(banks[1]) x3.
- Limits duplicated in text: query/db.charmi:378 "1 MiB", query/engine.charmi:357 "2^26"; query/gen.charmi:177 silently clamps Limits.depth (make it an error or document+test).
- Tests that pin little: backend/native/speed.charmi:125; backend/native/legalize.charmi:145-147 anonymous (12,1,0) tuples; sema/tt/build.charmi:736 one bool for ~10 checks.
- Stale-prone docs: analysis/borrow/borrow.charmi:203-246 "the installed compiler"/"observed" (rephrase as the rule, keep the spec citation); 14 dated "Measured" paragraphs (keep numbers in bench output/test names, not prose that rots — or keep one line with the bench command that reproduces them).
- Test code in production modules: jobs/core.charmi:32-35, jobs/locals.charmi:24-25 import jobs.testkit.

## Duplicated windows (176)
- Mostly import blocks (one-item-per-import rule) — noise.
- Parallel tables, legitimate but unguarded: cir/inst.charmi:577 IntrinsicOp vs sema/builtin/intrinsics.charmi:240 Intrinsic; interp/intrinsic.charmi:99,252 vs cir/builtin.charmi:294. Add a test pinning the correspondence (or derive one from the other).
- Real copy-paste: keyword list (11); NO_OVERRIDES field by field in project/settings.charmi:704 and sema/queries/kit.charmi:59 -> Overrides.none(); fixture runners (10); types/display.charmi:393 vs types/text.charmi:639 primitive spellings -> primitive_word helper. [dedup lane]
