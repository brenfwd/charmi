charmc2 review of my scope, read-only. I read sema/query, sema/queries, sema/ctx and sema/body myself. Four sub-reviewers covered base/diag/source/project, syntax/fmt/index, types/builtin/tt and resolve/tyexpr/decl. I re-read the code behind findings 1-5, 7, 8 and 10. The others are the sub-reviewers' reading of the code, and some areas were only skimmed. I compiled and ran nothing, so no finding has a probe behind it.

GRADES (correctness / design / readability / tests / perf)
- base: B+ / B / B / A- / B. The concurrent slots, table and store are careful. `Pile.lend_from` re-entry is unsafe.
- diag: C / B- / B / B / C+. The renderer has an unchecked u32 subtraction. Dedup makes the order of diagnostics without a position depend on timing. `Buf.lost_count` is never read.
- source: B- / B / B+ / B / B. Lexical `..` is applied before symlinks. `Overlay.canonical` ignores unsaved buffers.
- project: C+ / B- / B- / C+ / B-. Version selection is broken (finding 2), the host filter can be bypassed, and the lock check is lax. Tests cover the happy path only.
- syntax: B- / B / B / B / B-. Grammar and precedence match spec 02. Speculative parsing leaks parser state. Every token end is re-lexed.
- fmt: B / B / B- / B+ / B. Fuzz plus a verify oracle. CRLF breaks inside raw groups. Width counts code points.
- index: C+ / B / B- / C+ / B-. There is a real binder bug (finding 1). Allocates a List per node. Linear scope scans.
- types: B / A- / B / B+ / C+. Interning is sound (Zig InternPool precedent). Layout and ABI results are not memoized, so nested types cost O(n²). Value checks are incomplete.
- sema/builtin: B+ / B / B / B- / C. Rows are linear string scans. Duplicate rows are dropped silently.
- sema/tt: B / B+ / B / B- / B. The encoding is tight. The builder enforces less than tree.charmi documents.
- sema/query: A- / A / B+ / B+ / A-. Salsa-style red/green with early cut-off, a lock-free read path, cycle recovery like salsa's `recover`, and a validated persistent table like rustc incremental. The best code in scope.
- sema/queries: B / B+ / B / B / B. `Signature.recover` loses the arity and has no failed marker (finding 11).
- sema/resolve: B- / B / B / B- / C+. Spec 7.3 order is right. A path through a value stops the compile.
- sema/tyexpr: C+ / B- / B- / C / B. Several paths return ERROR with no diagnostic.
- sema/decl: C / B- / C+ / C+ / C. Interface diagnostics are dropped. Attribute validation has holes.
- sema/ctx: B / B+ / B+ / B / B-. `StackExhausted` is an internal error rather than a retry. `raise` and `flows_from` dedup quadratically.
- sema/body (design only): B+. Bidirectional local checking with no inference variables (the Zig model) and one coercion function. Closure and generic inference will strain it, where Swift and Rust solve constraints.

FINDINGS (most severe first)
1. index/walk.charmi:519-523,590,867-877 -- `PatternTask.first` is read when the task is pushed. The value is pushed after the pattern, so it runs first, and its inner locals sit at or after `first`. `pattern_name` then takes a same-name inner local for an `|` alternative. -- `let n = { let n = 1  n }` and `let v = match o { Some(v) => v, None => 0 }` leave the outer name bound to the dead inner local. -- Read `locals.len()` when the Pattern task runs, and add a fixture.
2. project/resolve.charmi:58-65,170-177 -- `Selection.set` appends a Pick but `tag_of` returns the first match. -- When a transitive dependency raises v1.0 to v1.3, the new pick is never read. `set` reports a change every round, the loop runs all 64 rounds, and it returns `Ok(true)` with the stale tag. -- Update the pick in place, report non-convergence, and add a multi-round test.
3. sema/decl/typedecl.charmi:318-338 -- `interface_shape` fills a local `sink` and then only deinits it. -- An unknown type in an interface member or embed becomes ERROR with no diagnostic. -- Report the sink.
4. rw-body1 sema/body/convert.charmi:153-162 -- `within(high, low)` compares backwards whenever both bounds have the same sign. -- `Range(i32,0,100)` → `Range(i32,0,10)` is silently accepted (a narrowing), and the legal widening is refused. -- Swap the comparisons, and add ToRange fixtures (there are none).
5. rw-body1 sema/body/convert.charmi:341 -- `magnitude > F32_MAX` rejects values that round to f32 max. -- `let x: f32 = 3.4028235e38` (what Rust prints for f32::MAX) gets T0401. -- Compare against F32_MAX plus half an ulp (2^103).
6. syntax/parser.charmi:543-555 + expr.charmi:491-510 -- `rewind_to` does not restore `aborted`, `eof_reported` or `resync`. -- A struct literal nested more than 256 deep inside a speculation leaves `aborted` set. Every later problem in the file is dropped and the parse looks clean. -- Checkpoint those fields.
7. diag/human.charmi:275,319,324 -- `m.indent - column` is an unchecked u32 subtraction. -- Two marks on one line that overlap or share a start trap the compiler (exit 101) while it prints a diagnostic. -- Use `saturating_sub` or split overlapping marks onto rows, and add a test.
8. sema/resolve/report.charmi:544 -- `.NotANamespace | .NoMember` return `unimplemented`. -- `x: Point.nope` stops the compile instead of reporting N0004 or N0005. -- Call `report_no_member`.
9. sema/resolve/member.charmi:243-277 + decl/sig.charmi:68-70 -- `x.eql(y)` reaches a derived member row, and `signature` of it is `unimplemented`. -- Any call of a derived `eql` or `deinit` stops the compile. -- Synthesize the signature.
10. types/abi.charmi:164-172 -- `is_float` covers only scalar floats, so a Vector leaf is classed INTEGER. -- `extern "c"` with `struct { v: Vector(4,f32) }` goes in two GPRs, while clang uses SSE+SSEUP. This is an ABI mismatch. -- Class it SSE or refuse it, and add a test.
11. sema/queries/signature.charmi:105-108 -- On a cycle, `recover` returns `FnSig.failed(&[])`: zero params, `has_body: true`, and no failed flag (`InstanceSig` has one). -- A call to a function on a cycle will report a spurious arity error. -- Add `failed: bool`, or keep the arity from `item_head`.
12. rw-body1 sema/body/job.charmi:282 -- `Target.init(Platform.X86_64Linux)` is hard-coded. -- Layouts and the display of types for aarch64 or wasm builds come out wrong. -- Take the target from the Host settings.
13. sema/ctx/cx.charmi:449-454 -- `descend`'s `StackExhausted` becomes an internal error. The query engine (db.charmi:356) retries on a fresh segment instead. -- A heavy step goes past about 21 KiB of stack per step (1 MiB / 48 steps) and fails with an internal error. -- Retry through `run_on_fresh_stack`.
14. project/hosts.charmi:14-57 -- The host is taken after the first `@`, compared case-sensitively, and only `fc` is treated as private IPv6. -- `https://a@b@10.0.0.1/`, `LOCALHOST`, `::ffff:127.0.0.1`, `fd00::` and `127.1` all pass the K0105 private-host check. -- Use the last `@`, lowercase, parse IPv6, and cover fc00::/7.
15. sema/decl/attrs.charmi:429-483,688-747 -- There is no duplicate-attribute check (last one wins). A dotted `@satisfies(io.Reader)` is skipped. A 9th argument is dropped. `@send(T.send)` is `unimplemented`. -- Spec 3.5's own example passes unchecked. -- Use a per-place seen set, `Lookup`/`path` for the name, and report rather than stop.

SLOP SMELLS
- Test, bench or tool code in production src without the `_test` suffix: sema/query/{toy,stress,reuse,bench}, sema/queries/kit, tyexpr/stand_in, resolve/kit, decl/{bench,dump}, types/grow, syntax/{bench,corpus,fuzz,testkit}, fmt/{bench,corpus,fuzz,goldens,testkit}. project/{lock,settings,roots} import project.kit.Kit.
- Silent fallbacks on indices that should never miss: hygiene.charmi:32-35 (`mark_of` → USER), tree.charmi:544/554/709, graph.charmi:751,1456,1478, layout.charmi:316-318, facts.charmi:123-126 (no syntax → offset 0), body convert.charmi:120 (`float_of` → 0.0), query/cycle.charmi:59. Policy is inconsistent: scope.charmi:150 uses `fatal_bug`.
- Four divergent integer-literal parsers: calls.int_literal, enums.parse_int, attrs.parse_digits, distinct.parse_u128. `0x` alone parses as 0.
- Dead parameters: member.charmi:260 (`ty`), calls.charmi:76,87,163 (`out`), graph.charmi:652 (`count`), attrs.charmi:664 (`view`). Unreachable code: lexer.charmi:785, layout.charmi:332,358.
- Copy-paste: `fn_type` twice (member.charmi:276 and typedecl.charmi:382), `tok_of` four times, `Anchor` defined in both source/anchor and diag/place, lock.charmi:189-201 repeats a message.
- Stale or measured prose: parser.charmi:64-84 (frame sizes 3024/1592 bytes, "CALL_LIMIT never fires"), prelude.charmi:11-14 ("observed with --emit-deps"), intrinsics.charmi:20-23 (history), sema/decl/TODO.md describes APIs the code does not have, fmt/build.charmi:623-640 has a doc comment spliced into another.
- Magic numbers: `ROW_COUNT = 97` (intrinsics.charmi:341), env.charmi:266-283 `Some(1)`/`Some(2)` indices, abi LINEAR_VIEW_PARTS 3 coupled to layout's 5, layout.charmi:39 `SPACES` (64 blanks), `KINDS = 256`.
- Linear-scan dedup, O(n²): cx.charmi:699-711 (`raise`, `flows_from`), enums.charmi:127, classify.charmi:147-155 (`has`), fmt/verify.charmi:55-67.
- query/engine.charmi:347: the MAX_KEYS check runs after `intern`. A retry finds the key and masks it to key 0 of the same query.
- db.charmi:591: `recompute` of a Green node keeps its diagnostics in session memory, where nothing reads them.
- items.charmi:142-160: `evict` rebuilds slot indices from a counter, but `deinit_each` (slots.charmi:91) skips segments that were never mapped. The fix is to pass the index.
- Weak test oracles: fixtures_test.charmi:126 and repo_test.charmi:143 treat a missing `.expect` as empty (`?? ""`). select.charmi:86-98 falls back to v0 on a typo. The fmt verify oracle compares comments as a multiset.