# Critical path to self-hosting

## The self-survey (one command)

```
./x next build && (cd charmc2 && CHARMI_STDLIB=$PWD/../std CHARMC_SURVEY=1 ../x run -- ../build/next/charmc check src/main.charmi)
```

Takes about 10 minutes.  The last lines of standard error are `survey: ROOTS roots, CLEAN clean, N reasons`, then one
line per reason: `COUNT x <stop kind> <reason>: first <root>` (or `x error CODE` for a root that finished with an
error diagnostic).  Always build first (a stale `build/next/charmc` measures an older tip) and always set
`CHARMI_STDLIB` (without it every `import std..` is N0201 and about 4,800 roots vanish).  The two earlier
disagreeing measurements (13,322 of 13,495 clean, against 11,839 of 13,510 with a 1,526-root "layout: the error type
has no layout" group) were of different trees: the 11,839 run was taken before the `import m.Item as Alias` fix of
`sema/decl/items.add_import` and the reflection fixes named below; on this tip the layout group does not reproduce
(it is not among the 34 reasons).  The survey is deterministic for a given binary and std.

True numbers (tip 5b298192a0, built here, `CHARMI_STDLIB` set): 13,523 roots, 13,367 clean, 34 reasons.  After
`sema/body/template.has_value_template` (a member of a type function with a value parameter, `SourcePrint.fingerprint`,
is not walked: each instance is checked when made; fixture `template_value_param`): 13,524 roots, 13,390 clean, 34
reasons; that stop fell from 26 to 4 roots (first `std.crypto::digest`, a different shape).  The layout/`WIRING`
group is not real on this tip.  FIXED since: 15 `for` over a drain (`sema/body/foreach`: a `loop` whose `break` carries the `Done` value over a
`match` of the step enum, `sema/pattern/drain`; fixtures `drain`, `drain_rejects`; L0001 on early exit comes from the
linearity analysis for a linear drain, a non-linear drain is not diagnosed) and 3 "views at compile time"
(`sema/consteval/views.table_of` answers `Host.vtable` and `Reach.close`; fixture `wire/views`).  Still open: 10
embedded files / `assert_free` (`@embed_file` needs the source directory read through the session).  A re-run on a
small root with `List.drain()` shows neither reason; the full survey was not repeated.

Measured with `CHARMC_SURVEY=1 charmc check src/main.charmi` in `charmc2/` (tip 3ded4da53f plus the fix below):
13,335 roots (the compiler's 10,7xx functions plus the std it loads), 7,641 clean, 34 reasons.  A root counts
once, under the first stop it meets; one cause often stops many roots, so the counts are weights, not distinct bugs.

NOTE: `charmc check` finds `std` only through `CHARMI_STDLIB` (an unset one gives N0201 for every `import std..` and
about 4,800 fewer roots, and the "layout: the error type" stops follow those failed imports).  Survey with
`CHARMI_STDLIB=$PWD/std` for the real picture (13,357 roots, 8,276 clean, 33 reasons at the time of the fixes below).

Re-survey (rw-self3, `CHARMI_STDLIB=$PWD/std`): 13,510 roots, 11,839 clean, 34 reasons (from 13,505 / 11,843 / 32).
Largest: 1,526 `layout: the error type has no layout` (first `driver.build.build::in_session`); the real stop is a
module-level `const WIRING` of a struct holding `register`: checking `register`'s body (through `provide`) reaches
`Engine.next` -> `Past(H).Generation(..)` (a type function call as a base: "associated items, variants and macros
of a type value", sema/consteval) and the const evaluator turns the failed check into an ICE instead of a stop.
Fixed here: an item import with an alias (`import a.B as C`) bound the item's own name (`sema/decl/items`), which
made `Past`'s field type `SavedTable` unresolvable (T0002 "depends on itself"); `==`/`!=` of arrays and slices of
numbers was read as a 128-bit compare of the slice words (`lir.lower: a memory operand of a type held otherwise`),
now a loop in `sema/lower/equality`.  Sequences of non-numbers (6 roots, `Function.is_prefix`) are the next stop.

## Groups, largest first

| Roots | Reason | Owner | Root cause found |
|---|---|---|---|
| 1,972 | compile-time integers wider than 128 bits | sema/body (callee) | FIXED: no number was wide.  `key_kind(K) != KEY_NONE` (std.collections.base) is a call returning `comptime_int`, left a `Call` node, and `constants` read it as a wide number.  `finish_call` now runs such a call as a region (a template check leaves it unknown).  Those roots now stop on the module-level `comptime` group. |
| 1,718 | internal: a declaration where a value is expected | sema/body | FIXED earlier (no longer reproduces on `rewrite`).  The 1,5xx roots that then stopped on "layout: the error type has no layout" had three causes, all fixed: `import m.Item as Alias` bound the item's own name (`sema/decl/items.add_import`), so `Counted(SavedTable)` in `sema.query.gen.Past` failed (T0002) and every `Engine(Host)` user stopped; `T.BITS`/`T.signed`/`T.niche` of a distinct integer type; `T.view`/`T.copyable`/`T.send`/`T.sync` (`sema/body/reflect`).  Survey: 13,495 roots, 13,322 clean, 34 reasons (was 13,485 / 11,823). |
| 1,650 | items made by a module-level `comptime` block or macro call | sema/decl (`items.module_items`) | Two blocks only: `sema/tt/tree.charmi:436` and `backend/native/machine.charmi:96` (assertions making no items).  Every module that imports them stops; also hides methods, so callers then report N0102 "field is private" for `function.blocks()`. |
| 124 | an associated item named as a value | sema/body (`literal.type_member`) | Fixed for scalar consts (see below).  A struct-valued const (`Interval.EMPTY`) gives T0002 "depends on itself" (`const NONE: Span = Span { lo: 0 }` read from a fn): sema/wire/const_value + consteval. |
| 34 | const_value: a default the declaration does not have | sema/wire/const_value | `default_of` for a default of a fn parameter or field in `backend.obj.builder::build_small`. |
| 29 | a computed compile-time message | sema/body (`@compile_error` args) | `analysis.linearity.naming::Namer.consumer`. |
| 25 | string patterns | sema/pattern | `cli.args::parse`. |
| 22 | calls through the bound of a type parameter | sema/generic + body | `Namer.call`. |
| 21 | layout: the error type has no layout | sema/consteval | follows a failed type. |
| 16 | compile-time-only built-in types | sema/consteval (`Range(..)`) | `std.collections::List.sort_by`. |
| 12 | ctx: a region left open | sema/body region | `std.crypto::digest`. |
| 9+9 | `for` over a drain (FIXED); embedded files and assert_free | sema/body foreach; sema/builtin | drain: see above |
| 6 | views built from a value | sema/body view | rw-inst (body/view). |
| 17 | error codes T0203, T0001, T0002, T0007, T0401 | see below | |
| <=5 each | module called, pattern type on `let`, tt place, facts.Table undefined, interface without body, closure parameter, `Reader.say_list` module as value, SourcePrint.fingerprint comptime param, generic functions, inferred error sets of instances (2 here, 329+16 in std) | various | |

Real errors the survey raised on the compiler's own code (each is a checker gap, not a source bug):

- T0001 `?` of `AllocError` into `Stop` (`@from(AllocError) OutOfMemory`): done for `?` (`sema/errset/lift`); the
  rest of the lifts is listed in `sema/errset/TODO.md`.
- T0007 "type `type` has no fields" on `Id.signed`, `Id.niche`, `K.send`, `K.sync` in `base/id.charmi:18` and
  `base/table.charmi:72`: type reflection members.  Owner body/reflect* (rw-fmt2).  Every module using `Id`/`Table`
  re-reports it.
- T0401 `u32.MAX` as `i32` in the same line: follows the failed `Id.niche`.
- T0007/T0203 in `analysis.flow.dom`/`access`, N0004 "no associated item MIN in PathId": follow the reflection
  failure of `Id` (PathId is made from `Id`).

## Overlaps with other lanes

- rw-fmt2: T0007 reflection (`Id`, `Table`), the `fmt` macro stops, `std/str` inferred error sets.
- rw-inst: `@from` lifts (T0001), views from values, `types KeyPath`.

## Ordered plan

1. Module-level `comptime` blocks (sema/decl + body region): run the block as a region, accept when it makes no items.
   Size S-M.  Unblocks about 1,650 roots and the method-hiding N0102s.
2. Locate and fix the 128-bit stop (bisect `Paths.build`); likely one constant.  Size S once found; 1,972 roots.
3. Name the node kind in the "declaration where a value is expected" message, find the missing expression form.  Size S; 1,718.
4. After rw-fmt2 and rw-inst land (reflection, `@from`): re-survey; expect the T0007/T0001 families to vanish.
5. Struct-valued associated and module consts (consteval cycle).  Size M.
6. `default_of` in const_value, computed `@compile_error` messages, string patterns, calls through type-parameter
   bounds, drains.  Size S each, 10-35 roots each.
7. Re-survey, then the lowering/emit stops (driver/build TODO), then build charmc2 with charmc2.

## Fixed in this lane

- `sema/body/literal.type_member`: `T.NAME` and `T.f` where the member is an associated constant or function now
  read as the declaration's value (were "an associated item named as a value"); fixture `sema/body/fixtures/assoc_consts`.

## The `test` command (rw-ctest)

`charmc test FILE|DIR` builds one test executable (`OUT.tests` table) and runs each test in its own process
(`exe N`, verdict on fd 3, 120 s timeout).  Test parameters `Env`, `&Env` and `Allocator` work; `TempDir`
fixtures do not (`sema/entry/TODO.md`).  Modules passing in full: 0 of the 17 files of `src/base`; only probes
(an empty test, an `&Env` test, an `Allocator` test, `match target.os` folding) pass.  Blocking groups, in order:

1. FIXED: linear `?` in a test body (`testing.expect(..)?`, `expect_eq`): the widening of a linear error
   (`sema/lower/convert.charmi` `widen`, `result_widen`) now consumes its source shell and the test entry consumes
   its outcome (`sema/entry/tests.charmi`).  `testing.expect(true)?` and `expect_eq(i32, 3, 3)?` tests pass.
2. FIXED (rw-macroq): `expect_that`'s macro API: `Ast.to_tokens()`, `kind_of`, `as_binary()`, `as_call()`, `children`, `for tt in
   tokens` (`TokenTree`/`Group`/`Delim`), `Token.text`, `$op` of a `Token`, `text.concat` in a macro body (`sema/macro/nodes`,
   `node_ops`; the types are served in `std.meta` by `sema/builtin/meta_code.txt`), `comptime {}` inside a macro body, `@type_of(*x)`
   of a run-time reference, `&(3)` / `&Some(3)` / `&None` taking the wanted pointee type, function and `Type.member` names of an
   argument resolved at the call.  Base sweep after that (17 files; 0 files with M0004 or N0004; 0 pass, 4 have no tests):
   what stops them now, by count: `cannot find type X` for a type named in an `expect` argument (id, slots, stop, sym: type
   paths in an expansion are still looked up in the macro's module), `T0001` `?` into `Stop!`/`AllocError` (bytes, ctx, stop),
   `T0003` closures (counted, pile), `T0401` `4294967295` (id, ctx), internal "sig: a declaration that is no function"
   (once, store, symbols, typed), `facts.Table` (bitset), "lower: `==` of sequences of elements that are not numbers" (decl),
   "a computed compile-time message" (hash), "closure: a literal the file's index does not declare" (table), `T0007` (slots),
   `T1103` (sym), `&List(u8)` for `[]u8` (text).  A cache keyed by file name replays an old ICE for a file after the std changes:
   probe under a new file name.  Earlier list: 11 stop on `expect_that`'s macro API (`Ast.to_tokens()`,
   `Ast.as_binary()`, token splices `$op`; N0004 / M0004) (bitset, bytes, once, stop, store, symbols, sym, text,
   typed and the two that print N0004 first); `T0003` closure without an expected `fn` type (counted, pile);
   `T0001` `?` over `AllocError` into `Stop!` (ctx); `T0002` `.Bug` enum inference (decl); `T0401` `4294967295`
   as `i32` (id); `T0007` `type` has no fields (slots); "a computed compile-time message" in `expect_eq` (hash);
   an internal "a place or statement where a value must stand" (table).  Those are checker gaps (rw-survey).
   Fixed in rw-ckgaps: `T0003` (a closure for `comptime F: fn(A) _`, also a bound that names the enclosing type's
   `T`: `comptime_param_type`; `B.result` of a function or closure type; closure shapes are noted in
   `Pending` while their owner is checked, so an instance signature reads them without the owner's `checked`:
   no T0002 cycle); `T0401` (`let x = u32.MAX`, `Some(u32.MAX)`, a tuple element: the limit keeps its type
   where nothing else decides one, `errset.shape.limit_type`); the computed `@compile_error` message (deferred to
   the run).  Not reproduced as checker errors any more or still behind other stops: `T0001` `?` over `AllocError`
   into `Stop!` (`@from` lifts are not implemented: `sema/errset/TODO.md` "Left"; needs `Case.from` in the type
   facts, a lift node and its lowering), `T0002` `.Bug` (decl), `T0007` `T.ZERO_IS_EMPTY` (slots), the `tt` place
   ICE (table): each is hidden behind the stops below until they are cleared.
   Base sweep per file after that (21 files): 0 pass; 11 stop on the macro API (bitset, bytes, once, stop, store,
   sym, text, typed, and counted, pile, symbols print it first); 6 stop on `interp: a vector operation on a value of
   no vector type` (ctx, decl, hash, id, symbols, table): `==` of two `?u32` at compile time reaches the
   interpreter as a `Binary` on a non-scalar (`T.niche == Some(u32.MAX)` in `is_id`); 2 on `facts.Table: a type that
   was not defined` (counted, pile: any closure value reaches lowering without its shape in the table, also
   `let f = fn |&k| (v: u32) u32 { v + k }` in a plain program); slots on `sema.decl.sig: the signature of a
   declaration that is no function`; 3 files (kept, pin, racekit, testctx) hold no test.  Also seen:
   `expect_eq([]u8, ..)` links with an undefined `fits`.
   then rw-macroq2 fixed: names of an argument's types in expansions (`Site.module` per token), `T.MAX`/`T.MIN` bind as `T` in an
   untyped `let`, `Run(P).size` (members of a type function's result), a variant operand takes the other side's type
   (`x == Some(5)`), `&List(T)`/`&String` to a slice, integer casts of constants fold (`i.truncate(u32)`), a `comptime for` that
   returns ends its block (dead code after it is not checked), `D.from(..)` in unrolled compile-time code.  Base sweep now: 0 of
   17 pass (4 have no tests); what stops them, by count: `==` of options/tuples/structs is miscompiled (lowering emits a raw
   `Binary Eq`: native false, interp ICE "a vector operation on a value of no vector type"; the derived `eql` has a signature
   but no body; id, ctx, decl, hash, symbols, table); `?` of `AllocError` into `Stop!`/`EscapeError!` (`@from` lift: bytes,
   pile, slots, stop, text); `T0003` closures (counted, pile); "sig: a declaration that is no function" (once, store, typed);
   `facts.Table` (bitset); "lir.lower: a frozen object the names table does not have" (sym); `T0007` `type` has no fields
   (slots); "a computed compile-time message" (hash).  Probe with `CHARMI_NO_CACHE=1`: a cache keyed by
   file name replays an old ICE.
3. `TempDir` fixtures (rw-ckgaps2): a parameter whose type declares `test_fixture(t: &mut testing.Context) !Self`
   is built after the `Env` parameters (`testing.fixture`), released by its `deinit` in reverse order, and a
   failing fixture ends the test with its error (`sema/entry/tests.charmi`, `sema/decl/test_fixture.charmi`).
   `test "dir" (dir: TempDir) { .. }` runs and removes its `/tmp/charmi-test-*` directory.  Fixed on the way
   (each in `sema/body/fixtures/fixture_gaps` or the two programs in `driver/build/build_test.charmi`): a
   `void` payload place (`Ok(v)` of `E!void` in a generic `match`), the length of a `const X: []u8` (`X[i & 15]`
   proven), a slice's `.ptr` read no longer un-tracks the slice beside `get_mut` (`ranges.terms.mark_untracked`),
   `slice_mut` (row), a widened linear result consumed on its error path, a type function's static member that names
   its parameter (`Self.fits(n)`, now a generic call), `Some({})` (an empty raw group is the void value), an
   integer into a `Range` of it (`ToRange`, proven by the range analysis, P0002), `Err(.Name)` in an inferred set
   (the one variant of that name the body took in), `==` of options, error unions, tuples, structs and enums with
   payloads (lowered part by part: the `vector operation` ICE and a wrong runtime answer), a method named like a
   private field (`dir.path()`), `Err` arms on an inferred set.  Base sweep after that: still 0 of 21 files pass
   (11 on the macro API; id: `NodeId.MAX` is no associated item; ctx `facts.Table: a type that was not defined`;
   hash `items without syntax` in `expect_eq`; slots `sema.decl.sig: ... no function`; decl T0203 on the
   `let (a, b) = x? ?? return Err(.Bug)` tuple patterns).  `driver/cache/store_test` stops first on `T.size` of an
   `extern` struct (`b2.blake2b_state.size`), `0 -% 1` as an argument of a `comptime T: type` call and `for e in
   found.entries.as_slice()` over linear elements (L0106).  Open: a program of 14 `if`s over `==` of options with a
   `const` computed by one of the calls ends with "a query's result changed although nothing it read did"
   (`sema/query/db.recompute`; remove any one line and it passes).

rw-sweep1: a call given for a `comptime` parameter (`widen(code(order))`, `sys.atomic_add(.., code(order))`) is run as a region
(`sema/body/generic_call.compile_time_argument`; regression `compile_test` "a call given for a comptime parameter is evaluated
at compile time"); that cleared the `code(order)` stops of `std.sync.Atomic`.  Base sweep after it, 17 files with tests: `stop`
(2) and `text` (4) pass; kept, pin, racekit, testctx hold no test.  Stops now: counted "moved out of a borrowed place"; once
"the native back end for a generic instance"; pile `not known at compile time`; bitset operand types differ; bytes `T0001`;
ctx, hash, store, symbols `facts.Table: a type that was not defined` (`Symbols.deinit`, `racekit::run_workers`); decl `==`
of sequences of non-numbers; id "associated items of a type value" (`Run.get`); sym "a frozen object the names table does not
have"; table "closure: a literal the file's index does not declare"; typed "has private fields".  slots: `expect_eq` on a slice
type beside a second `expect_eq` instance stops with "items without syntax" (the signature of the call `builtin::CompileError`,
asked for by `driver/build/compile.enqueue_callees`): the deferred computed `@compile_error` of `expect_eq` is lowered, so its
`comptime if` condition (`eq_kind(T) == 0`: recursive, nested `comptime if` returns) was evaluated as true.  Smallest program:
`fn kind(comptime T: type) comptime_int { comptime if T.kind_of == .Slice { comptime if kind(T.child) > 0 { return 3 } return 0 } 1 }`,
`fn g(comptime T: type) u32 { comptime if kind(T) == 0 { @compile_error("zero") } 5 }`, `test "u" { let v = g([]u32)` then
`expect v == 5 }` reports "zero"; without the `expect` line it passes (query-order dependence, rw-qstable's area).  Run the sweep
with `CHARMI_STDLIB=$PWD/std`: without it the installed std answers and every `expect_eq` stops with "items without syntax".

A file with no `test` block reports "a file outside every source root" instead of "no tests" (`report_stop` when
`build()` stops without a reason): fix with the reason of a zero-test table.

Lowering and build groups fixed (rw-lowerq), each with a regression test:

- "interp: a vector operation on a value of no vector type" on `?u32 ==`: lowering emitted one `Binary` over the
  option's bytes (a `None`'s payload is undefined).  `sema/lower/equality.option_equal` compares by case, payloads
  recursively (scalars, tuples, options); fixture `sema/wire/fixtures/option_equality`.  Other aggregates (structs,
  enums with payloads) still lower to one `Binary`.
- `facts.Table: a type that was not defined` for any closure literal in a build: `driver/build/compile.reachable`
  built the facts once before checking bodies, and a closure type is made while its owner is checked; the table now
  grows with the pool (`facts.grow_pool_facts`).  Test `compile_test` "a program with a closure literal compiles and runs".
- `sema.decl.sig: the signature of a declaration that is no function`: `enqueue_callees` asked the signature of a
  closure's function; a closure is lowered with its owner and is no item.
- Link error `undefined symbol: fits` (`expect_eq([]u8, ..)` reaches `Buf.fits`): a call by name of a member of a type
  function whose signature names no parameter (`Self.fits(n)`, `Blk(u8).fits(5)`) was a `Decl` callee, not the
  instance of the type's arguments, so no code was emitted and the native back end named it as a C function.
  `sema/body/callee.direct_call` takes the generic path for such members.  Test `compile_test` "a member of a type
  function called by name runs".

## Stage 1 (rw-stage1): building charmc2 with charmc2

Commands (the stage-0 binary is `./x next build`'s `build/next/charmc`; `charmc2 build` takes only `-o`, no link words):

```
export CHARMC=~/source/cp-next/build/bin/charmc
./x next build                                              # stage 0: build/next/charmc, by the installed compiler
cd charmc2 && CHARMI_STDLIB=$PWD/../std ../x q -t 1500 -- ../build/next/charmc build src/main.charmi -o /tmp/stage1
```

Fixed on the way (each has a regression test in `driver/build/build_test.charmi`):

- A name inside a macro's argument (`env.println("{}", CONST)`) resolved in the macro's module, not the call's: `sema/body/names.item_value` now asks `Cx.module_of(token)` (the hygiene mark).
- `cli.run` and `main` use `process.exit` after `import std.process` (the checker refuses the `std.process.exit` spelling).
- Views at compile time (`sema/consteval/tables`, `Reach.add_table`, `QueryHost.vtable`): the table of a view a compile-time function makes comes from the `satisfies` query; the methods join the reached set.  This is what evaluating `WIRING` needs.
- A closure literal for a parameter typed by a closure bound (`comptime Op: fn(u64, u64) u64, op: Op`) takes the bound's parameter types (`generic_call.omitted_argument`, `template.closure_bound_of`).
- A `_` closure parameter declares no name (`closure/literal.bind_params`).
- A type written on a `let` pattern (`let (a, b): (u8, u8) = ..`) is the type of its value (`sema/pattern/site.typed_subject`).
- A whole-pool cover (`facts.cover_pool`) leaves out a type whose shape is not answered before it asks the check of an inferred error set: `fn f(x: Map(u8, u8)) !Map(u8, u8)` closed a cycle through `Buf`.
- An interface a type function returns (`fn Lat() type { return interface { .. } }`) is read through its written body (`decl/typedecl.interface_shape`): it was an ICE "an interface without a body".

Stage-1 state (tip of `rw-stage1`): `charmc2 build src/main.charmi` no longer stops on `WIRING`, closures, the pool cover or generated interfaces; the
first stop is now **"not implemented: for over a drain"** (`sema/body/foreach.next_item`, the survey lane's group): `for x in xs.drain() { .. } |> _.free_empty()`
(the loop's value is the `Done` marker; the cursor is a linear `next(self)` iterator).  No stage-1 binary yet.  Probe a module's own stops with a one-line
file `import a.b.Item` + `pub fn main() void {}` in `charmc2/src/` and `charmc2 check` (about 1.5 s); an unused import reports through an unimplemented span rendering
(`the file, line and column of a Span`), which hides nothing else.

Blocking groups found, with minimal repros:

- "for over a drain" (above): `fn f(l: List(u8)) void { for x in l.drain() { _ = x } |> _.free_empty() }`.
- L0106 in a template bounded by a type-function interface: `fn Lat() type { return interface { fn bottom(self: &mut Self) u8 } }` with
  `fn gen(comptime P: Lat(), p: &mut P) u8 { p.bottom() }` reports "cannot move linear value `p` out from behind a reference"; the same with `const Lat = interface {..}` is clean.
  `analysis/flow/solve` (`Problem(Fact)`) needs it.
- `backend.lir.lower.push_decimal`, `toolchain.find_libc` and the rest of the survey list were clean on the way here; a further survey after "for over a drain" will name the next.

### rw-stage1c (after "for over a drain" landed)

Probe tooling (not checked in): a directory of symlinks to `charmc2/src/*` with a one-line `zprobe.charmi` (`import a.b.Item`), `charmc2 check zprobe.charmi` there (no
`unused-import` lint, so no span-rendering stop hides the real one), walking each module's imports to the leaf that stops.

First stop now: `driver.build.compile` -> `analysis.linearity.report` (leaf; also `defers`, `object` through it): **"not implemented: a declaration where a value is expected"**,
whose node is a `Param` (found with a temporary per-kind message in `sema/body/dispatch.rare_value`).  It does not depend on the file's size or any one method; removing any
one method of `Reporter` makes the import check clean (the check is lazy), so the trigger is something an import forces, not a single body.

Minimal repro of a neighbouring ICE (a method with a receiver and an interface-bounded comptime parameter): `const Env = interface { fn name(self: &Self) u8 }`,
`const S = struct { a: u8, pub fn warn(self: &S, comptime E: Env) u8 { 1 } }`, `pub fn main() void {}` gives "internal error: sema.queries.stable: a saved text form that does not read"
(without `self`, or with `comptime E: type`, it is clean).  `Reporter.consumers/leak/join_help/disagree` have exactly this shape, so this is the likely cause of the stop above.

rw-sweep2 (base sweep, `charmc test --no-cache` per file; a stale compile cache replays old ICEs after a rebuild): now pass `stop`, `text`,
`bitset`, `bytes`.  Fixed, each with a regression test: raw-pointer `read`/`write` of a linear value (`analysis/flow/paths.behind_raw`,
fixture `through_raw` in linearity `rules.cir`; counted's L0106/L0003), a conditional operand beside an integer or float takes its
type (`n + (if c { 0 } else { 1 })`, `body/ops.operands_of`, fixture `conditional_operands`), a string literal or tuple under `&` takes
the wanted pointee (`&Some("abc")` as `&?[]u8`, fixture `borrow_context`), visibility judged at the token's module in a struct
literal and a field read (an `expect` argument building a private struct; `macro_site_test`), a member of a type function with no
comptime head parameter is checked as the template instance so `Self` resolves (`body/job.is_member_of_type_function`), and
`Boxed(T).VALUE_AT` (a member of a type a call made; `place.type_value_member`).  Per file now: counted, once, pile? (see below),

rw-sweep3: the "stale ICE" after a rebuild was a missing or wrong `CHARMI_STDLIB` (`./x run` and `./x q` differ in what they pass;
a file importing `std` then stopped in lowering with "items without syntax", the import's N0201 never shown): a stop after a rejected
input now shows that input's diagnostics (`compile.compile`, with `Pool.ending`/`restore` keeping the stop's reason across the
report run, so a real ICE keeps its text).  Also fixed, each with a test: a `_` result in an expected closure bound
(`comptime B: fn() _`) is inferred from the closure body (`closure.literal.result_expect`; an inline closure argument of
`thread.scope` lowered nothing), `Step(u32).Item(n)` (a variant through a type function's call, `body.literal.case_call_on`), a
closure type has no cases in patterns (`let (a, g) = (1, f)` was T0203, `pattern.deconstruct.nominal`).  Now the thread tests
stop in lowering with `facts.Table: a type that was not defined` (counted/once/pile via `Group.spawn_sized`); the same ICE stops
ctx/symbols at `AppendTable([]u8, Sym).init()` + `.deinit()` (a type-function struct with `Atomic(u32)`/`Mutex(u32)` fields and
`Stop!Self`; the bare type, `Store`, and a hand-made struct of `Mutex`/`Atomic` are clean; bisected with a copy of `base/table.charmi`
down to the type's `init`/`deinit` as called functions with all bodies trimmed: next, find which type `lir`/analysis asks the table
for that `sema.wire.body.fill_facts` did not list, e.g. an instance's parameter or field type).  An unknown type name in that file
also gave this ICE instead of N0001.  Other base files: pile `expect rewritten == REWRITTEN` (`@type_of(*expect_l)` as a region:
C0003); decl `==` of sequences of non-numbers (`lower.equality.sequence_equal`); id/typed/hash/store errors in check (reflection
`decls`, `Run.get` of a type value, constants as types); sym "a frozen object the names table does not have"; table "closure: a
literal the file's index does not declare"; slots "items without syntax" in `std.testing.expect_eq`.

### rw-stage1e

`charmc2 build src/main.charmi` now checks the whole program (no check errors) and stops in lowering
`main.driver.build.build::report_stop` with "not implemented: a computed compile-time message".  Cause:
`fmt` of an enum argument (`{}` of `Stop`) asks `format.check` for each variant's `///` doc, and the
checker's `Variant.doc` / `Field.doc` rows are empty (`sema/body/reflect_rows.charmi`), so `check` is false and
the `@compile_error(why(F, A))` branch is entered.

### rw-vdocs

Fixed: `FieldInfo.doc` (`sema/queries/type_of_decl`) holds the `///` text of every field, union member and enum variant
(an enum's variants have `FieldInfo` entries too); `typedecl.documented` fills it after `build` (off the deepest stack
path: P0202 bounds the query engine's and the checker's chains to a few hundred bytes, so a new field of `TypeDecl`, or
work inside `build`, overruns them); it is fingerprinted, saved and loaded; the index's head hash covers doc comments
(`syntax.hash.node_doc_hash`), so an edit of a doc invalidates the type's facts.  `Cx` nests 60 activations per segment
(was 64) and `check_in` takes its `Start` by reference, to stay inside the 2 MiB check stack.  Tests: `build_test`
(a documented enum printed with `{}`, doc lengths through reflection), `caching_test` (a doc edit through a warm table),
`stable_test` (round trip with a doc).

Fixed (rw-meta): the three `meta.*` string intrinsics have evaluators (`sema/consteval/meta_text`, `meta_format`; `host.answer`): `name` is the
diagnostic spelling of `T.name` seen from the evaluated declaration's module, `fmt` takes the `{:[[fill]<|>|^][+][0][width][x|X|b|o]}` forms with the
installed compiler's C0101 words (label at the call: the literal's own span is not placed), `concat` joins.  `DeclSites` moved to `sema/decl/sites` (the
evaluator needs it; `sema/body` imports it from there).  `T.private_fields` is answered (`sema/body/reflect`; `std.collections.base` reads it).  Tests:
wire fixture `meta_text`, body fixture `reflect_members`, `build_test` "std.meta.text builds names ..".

Stage-1 state after that: `charmc2 build src/main.charmi` stops at **"facts.Table: a type that was not defined"** compiling `base.symbols::Symbols.deinit`
(`let Symbols { table, store } = self; table.deinit()`; repro: `match Symbols.init() { Ok(s) => s.deinit(), Err(_) => {} }` in `main`).  `Store`,
`Atomic`, `Mutex`, `heap.page().free` alone are clean.  The type is `AppendTable([]u8, Sym)`, a `linear struct` a type function returns: `mem.disposable(T)`
runs in the interpreter and reads its facts (`T.linear`, `T.satisfies`) from `Reach.facts`, but `cover_pool(.Answered)` leaves out a type whose shape is
not answered yet.  Computing it there (`.Computing`) may close the cycle `facts.cover` documents, so the fix needs a design choice (compute the shapes of the
type arguments a run passes to an instance, in `QueryHost.instance`/`Reach.close`, with a cycle guard) and is left for `sema/consteval`'s owner.

Checked (rw-warm): `--verify-cache` after an edit of a `const N: usize = comptime { E.variants.len }` input does not die in
this tree (the dying repro is the installed compiler's, not charmc2's): `caching_test` covers `variants.len`, `fields.len`,
a nested type, a function signature and body run at compile time, a field's doc read through reflection, and an `@from`
lift target, each cold, edit, warm with `--verify-cache` (reflection reads go through `db.get` of `TypeOfDecl` and
`LayoutOf`, so the head hash and facts of the type are recorded reads).  Next stop of the stage-1 build: "compile-time builtins and reflection"
compiling `std.collections::List.deinit`: `mem.disposable` calls `text.name(T)`, and the three `@intrinsic("meta.*")`
functions of `std.meta.text` (`concat`, `fmt`, `name`) have no evaluator (`sema/consteval/host.charmi` `answer`);
owner: `sema/consteval` (`name` is the type printer's text; `fmt` needs the `{:spec}` forms of its doc comment).

### rw-facts

Fixed, each with a regression test:

- `facts.Table: a type that was not defined` (`AppendTable(K, Id).deinit`, `Symbols.deinit`): `facts_of` now defines the types a nominal type was made for (`push_argument_types`), not only its fields.  Test `compile_test` "a type function given a type that none of its fields names compiles and runs".
- An unknown type in a field gave T0002 "depends on itself" instead of N0001: the help of N0001 asked the members of the type being computed (`resolve/report.enclosing_help`).  Fixture `sema/decl/fixtures/types` (`Holds`).
- `thread.spawn(alloc, 64 * 1024, fn ..)`: a type parameter left out beside written value parameters (`generic_call.omitted`, `written_kind`); fixture `generics` (`sized`).  `comptime S: fn(..) bool, s: &S` is a closure bound too (`template.is_bound_name`); fixture `generics` (`through_closure`).
- `NodeId.MIN` / `NodeId.MAX` of a `distinct(.niche)` type (`reflect.distinct_limit`); fixture `reflect_members`.
- `Box(T).show` as a function value linked to an undefined symbol: it is the member of the instance (`names.member_value`); test `compile_test` "a member of a type function named as a value runs".
- std `hash/siphash`: `i as u32` of a `usize` loop variable (spec 5.3 makes `i` a `usize`) is `i.truncate(u32)`.

Base sweep (`charmc test charmc2/src/base/F.charmi`, `CHARMI_STDLIB=$PWD/std`) after that, still stopping: ctx, symbols "associated items, variants and macros of a type value" in
`AppendTable.probe`; store `cannot find type X` in `expect` arguments; counted, once, pile link `undefined symbol: run` (fixed above, to re-run) / `facts.Table` in `Group.spawn_sized`;
table "closure: a literal the file's index does not declare"; typed `T.decls` (not answered: `reflect`); decl `==` of sequences of non-numbers; id `expect_l` C0003; sym
"a frozen object the names table does not have"; hash `T.size` of `extern` structs; slots "items without syntax".  Stage 1 (`charmc2 build src/main.charmi`) no longer
stops on the ICE: it reports about 50 checker errors (`Once` Send/Sync C0005, `[]mut u8` for `[]u8` T0001, private `Db.job` N0102, `T.linear` of a key type N0004, L0205 `defer var` of a `Table`).

### rw-sweep4

Base sweep (`charmc test --no-cache charmc2/src/base/F.charmi`, `CHARMI_STDLIB=$PWD/std`; a compile cache replays old stops, so always `--no-cache`)
now passes `stop`, `text`, `bitset`, `bytes`, `counted`, `once`, `pile`, `id`, `sym` (counted/once/pile run their threads).  Fixed, each with a test:

- `Id.try_from(raw)` on a type parameter: a built-in associated function of a type value (`method.type_member_call`, `Builtin`).  Test `compile_test` "an associated function of a type parameter and a call through a closure reference run".
- A call through a reference to a closure (`same: &S`, `same(x)`): `callee.value_call` dereferences it.  Same test.
- A frozen object inside an aggregate or case constant (a table of structs holding text) had no name: `cir/program.constants` walks the parts with a work list.  Test `compile_test` "a constant table of structs that hold text compiles and runs" (and `base/sym`).
- `facts.Table: a type that was not defined` (`Group.spawn_sized`): `facts_of` covers a closure type's capture and call types.
- `T.size`/reflection of a module-qualified type (`c.SHA_CTX.size`, `time.Duration.size`): `modpath.module_value` (`reflect.reflect_member`).
- A name a macro was handed is looked up in its own token's module (`call.names_type`, `method.function_named`): `expect Id.MAX.raw() == 1u32` was C0003 + N0004 (`base/id` has the test).
- `==` of sequences of non-numbers (structs, options, nested slices): `lower/equality.sequence_equal` compares the elements as parts.
- `T.child` written as a type, `[]T.child` (`tyexpr/names.child_chain`).  Test `compile_test` "a reflection member written as a type runs".
- A signature whose type calls a function with a `comptime` parameter (`fn f() [dl(2)]u8`) was T0002 "depends on itself": the region of a signature is not the function's body (`macro_body.in_macro_body` asked the item's own signature).
- `span.file` reads empty text (`place.span_file`), as `line` and `col` read 0.

Still stopping: `table` (and every `expect` whose argument holds a closure literal: `expect t.find(h, fn |&k| (v) { .. })`; also `store` "cannot find type X" in `expect` arguments): the macro expansion of `expect` re-parses the argument into its own syntax tree, whose closure literals the file's index does not declare (`closure.identity.closure_decl` "a literal the file's index does not declare"); a closure made by an expansion needs a decl and a site that no file's index holds (`decl_map`, `closure_site`, `check_here` "items without syntax" are all keyed on the file).  Repro: `test "t" { let w = 3u32  expect probe(fn |&w| (h) { *h == w }) == true }` with `fn probe(comptime S: fn(&u32) bool, same: S) bool`.  `typed`: `T.decls` (std `mem.has_close`) is not answered by reflection.  `hash`: `expect a.as_bytes() == b.as_bytes()` where `as_bytes` returns `&[N]u8` is C0003 (`@type_of(*expect_l)` region; repro in this note's `Dig(N)` shape: a type function whose method returns `&[N]u8`).  `ctx`: L0002 "the temporary" at the end of a test that calls `stop_recorded(alloc, Stop.X, "..")?` twice (a function with `comptime` parameters returning `!void`).  `slots`: "items without syntax" in `std.testing.expect_eq` (a test fixture with a type function).  `decl`: compiles, then link fails (`finish` of an instance not collected; aws-lc symbols `blake2b_*` not linked in `charmc test`).  `symbols`: P0001 "index into `digits` is not proven in range" in `std.testing` `push_hex` (range analysis of `while n < 32` with `n -= 1`). 

### rw-sweep5

Base sweep (`charmc test --no-cache charmc2/src/base/F.charmi`, `CHARMI_STDLIB=$PWD/std`) now also passes `table`, `store` and `typed` (12 files).  Fixed, each with a test:

- Closures made by a macro expansion (`expect t.find(h, fn |&k| (v) { .. })`).  Decision: a literal the file's index does not declare is named by where its expansion is, as rustc hangs the `DefId`s of a macro's output from the call's `ExpnId`: a child `expansion#N` of the holder per call on the way in (N the call node's offset in its item, `Cx.expansion_call_offset`), then `closure#M` (M the literal's node offset in the expansion's tree).  The path does not depend on the order of checks, needs no mutable index, and `Host.is_closure` recognises it (an unnamed declaration in no index).  `closure_site` climbs to the first declaration a file has and places the closure at the outermost call.  Code: `closure.identity.expansion_closure`, `decl.sites.written_closure`.  A capture inside an expansion (`fn |&w| ..`, `w` the caller's local) is a use in the caller's code: `Sources.caller_binding`.  Test `compile_test` "a closure literal in a macro expansion compiles and runs".
- A type name the caller of a macro binds (`expect is_plain(Point)`, `Point` a block `const`) is no local of the expansion's scopes: `Site.outer` (`OuterType`) carries those names, found by `closure.written.outer_types`.
- A block `const` type that names an earlier one (`const Shape = enum { Box(Point) }`): `uses` of the type's site cover `LocalConst`, `tyexpr.names.local_const_type`, and `may_be_constant` accepts `LocalConst`.  Test "a type declared in a block names one declared before it".
- `a and b and c` as a value lost what `a` showed for `c` (a join of the results): a left side that is `And`/`Or` branches straight (`control.chain_value`); `==` of slices copies a slice or reference operand once (`equality.sequence_place`), so `xs.len == 1 and xs[0] == "ab"` proves the index.  Test "an and chain as a value keeps what its tests show".
- `Range(T, lo, hi)`: `BITS`, `signed` of `T`, `MIN` = `lo`, `MAX` = `hi - 1` (`reflect.range_member`).  Test "the reflection members of a range type run".
- `T.decls`: `Decl` rows (`name`, `is_fn`, `is_method`, `ty`, `param_names`) served in `std.meta` and in the prelude (`reflect_rows.decls_of`); the member's `fn` type is `FnSig.fn_type` (`void` for a constant or a generic function).
- A compile-time-only intrinsic (`text.name(T)`) written in run-time code was lowered as a call with a `type` argument (ICE "a compile-time-only type has no layout"): `host_call.folded` runs it as a region.
- `@embed_file` is not part of a constant's fingerprint for the installed compiler's build cache: after editing an embedded file, rename it (the file is `meta_rows.txt`) or the binary keeps the old text.

Still stopping, repros:

- `hash`: `expect a.as_bytes() == b.as_bytes()` is C0003 for a type function `Dig(N)` whose method returns `&[N]u8`.  Smaller: `fn Dig(comptime N: usize) type { struct { bytes: [N]u8, pub fn get(self: &Self) &[N]u8 { &self.bytes } } }`, `let a = Dig(4) { bytes: [1, 2, 3, 4] }  a.get()` in a `test` is N0004 "no method named `get` on type `Dig(4)`" (with `[1u8, 2, 3, 4]` it is accepted): the literal with untyped elements is typed as another `Dig(4)` (a different argument value) that has no members.
- `ctx`: L0002 "the temporary" for two calls of a function with `comptime` parameters and a `defer var kit = TestCtx.init(alloc)?` (`stop_recorded`; repro: `fn rec(alloc: Allocator, comptime what: []u8) !void { defer var kit = TestCtx.init(alloc)?  let ctx = kit.ctx()  let stop = ctx.exhausted(what)  let reason = ctx.finish() ?? return Err(testing.fail("x"))  .. }` called twice with `?`).  Beyond it: compiling `Symbols.intern` stops with "items without syntax" (checked at the start of the lane too: `defer let s = Symbols.init()?  s.intern("x")?` in a test), probably a member made without syntax; `symbols` and `decl` reach it as well.
- `slots`: "items without syntax" in `std.testing.expect_eq` (same message).
- `decl`: link fails (`finish` of an instance not collected; aws-lc `blake2b_*` not linked in `charmc test`).
- `symbols`: P0001 in `std.testing` `push_hex`.  Repro: the loop `while n < 32 and (x != 0 or n < width) { let d = (x % 16).truncate(u8)  if d < 16 { digits[n] = 1 }  n += 1  x = x / 16 }` followed by `while n > 0 { n -= 1  last = digits[n] }`; without the `if` in the first body the index is proven (`analysis/ranges` loses `n <= 32` at the exit when the body has a diamond).
- Programs that use std print `cannot start: no thread with the main stack`: not reached this lane.


### rw-sweep6

Base sweep (`charmc test --no-cache charmc2/src/base/F.charmi`, `CHARMI_STDLIB=$PWD/std`), whole directory: pass `bitset bytes counted id kept once pile pin racekit stop store sym table text typed` (15; `kept`, `pin`, `racekit` have no test blocks).  Fail: `ctx`, `testctx` (L0002), `decl` (link: `blake2b_*`), `hash` and `slots` (link: `CompileError`), `symbols` (P0001).  Fixed, each with a test:

- A compile-time expression of a type function's member read the type's arguments as unbound (`pub fn get(self: &Self) &[N]u8`: the instance's signature was silently `ERROR`, so `a.get()` typed as an error and `@type_of(*g)` then reported C0003): `body/job.bind_item_params` binds the enclosing type function's arguments for an instance (test `compile_test` "a method of a type function reads the type's arguments in an array length").  The `Dig(N)` repro of the last notes was this, plus a stale incremental `queries` cache of a same-named module (a file edited under one module name replays old query results: probe with a fresh file name or `--no-cache`).
- A `match` statement in a `void` position takes `void` for its arms as an `if` does (`block.statement`): `match a { A => { c.f() }, _ => {} }` as the tail of a `void` function.
- The "items without syntax" stop was the wrong `comptime if` decision of the `comptime_int` handle bug (fixed in `rw-region`); no skip of host builtins in `compile.enqueue_callees` is needed (a test without the fix passed).
- Linking: `link_program` links `libcrypto.a` of the newest `awslc-*-x86_64-*` entry beside the C library in the cache (`toolchain.find_crypto_archive`), always (the linker takes only the members used).  `blake2b_*` (std.blake2_raw, `libblake2.a`) is not wired: `decl` stops there; `@link` names are not read yet (the driver passes `links: ["crypto"]` by itself).
- A query that recomputes to another result now names the query in the ICE (`db.recompute`).

Still stopping:

- `CompileError` undefined (`hash`, `slots`; repro two `std.testing.expect_eq` instances, `u8` then `[]u8`): the first instance's `comptime if not T.linear and eq_kind(T) == 0 { @compile_error(..) }` guard decides wrongly for the second.  Standalone: `fn base(comptime T: type) comptime_int { comptime if T.kind_of == .Int { return 1 }  0 }`, `fn kind(comptime T: type) comptime_int { comptime if T.kind_of == .Slice { comptime if base(T.child) > 0 { return 3 }  return 7 }  base(T) }`, `fn guard(comptime T: type, x: T) u32 { comptime if kind(T) == 7 { @compile_error("seven") }  1 }`, `main` = `guard([]u8, "a")`: C0005 "seven" (`> 0` fails, `== 1` or `>= 1` passes: the result depends on the build, so look for an uninitialised read in region evaluation; the ICE "a query's result changed although nothing it read did" shows the same impurity).  Making `region_name` carry the item's instance did not change it.
- `ctx`, `testctx`: L0002 (fixed in rw-sweep7).
- `symbols`: P0001 in `push_hex` (fixed in rw-sweep7).
- "cannot start: no thread with the main stack" not reproduced: programs using `std` print and run (`std.testing` tests pass).

### rw-region

The `CompileError` blocker (`hash`, `slots`: two `std.testing.expect_eq` instances) was not region memoisation: a `comptime_int` register holds the `ValueId` of its interned value, and the interpreter ran every operator on it as on a plain scalar, so `a > 0` compared two handles, whose order is the order the numbers were first interned in (hence the dependence on earlier instances and on the build; `==` was right because equal numbers are one handle, `-`/`*` stopped as an ICE).  Minimal repro: `fn one() comptime_int { 1 }`, `main` = `comptime if one() == 99 {}` then `comptime if one() > 0 { @compile_error("x") }` (no error).  Fixed in `interp.number` (called from `exec` for a `Handle` scalar): exact comparisons (also of values past `i128`), `+ - * / % & | ^ << >>` and `-`/`~` in `i128` with `Failed.Overflow` beyond (arithmetic on a number past `i128` is refused the same way, a next stop), `==`/`!=` of the other handles (types, floats) by identity.  `-f()` of a number only a region computes was "compile-time integers wider than 128 bits" (`body/ops.negate_constant`): it is a run-time negation now.  Tests: `compile_test` "a recursive comptime function with several type arguments decides alike in any order" (three orders) and "ordered comparisons and arithmetic of comptime_int run in a region".  A region's name already differs per instance only by template and offset (two instances share a name; not the cause, unchanged).

Base sweep: `slots` now passes (`charmc test --no-cache`, `CHARMI_STDLIB=$PWD/std`); `hash` compiles and stops at the link (`blake2b_*` undefined, the archives lane's).

### rw-s1err

Stage 1 now passes the whole checker (no errors) and stops in lowering.  Fixed, each with a regression test (fixtures `sema/body` or `driver/build/build_test`):

- A field of type `&T` no longer shadows a same-named method in `x.f()` (`member.plain_type`); `[]mut T` converts to `[]T`; a struct literal is a compile-time argument; a shorthand `.Deref` argument and an `else None` arm are typed from the other arm / the instance signature; `grow_stack_sized(bytes, T, closure)` leaves the closure-bound type parameter out beside explicit arguments (`generic_call.bound_closure`).
- A type function's struct reads its own attributes (`@send(T.send)`, `@sync`, `T.linear`, `derive`): `typedecl.expression` / `under_attributes`, `attrs.condition_holds`.  `T.linear`, `T.send` and `T.sync` of a type constant (`Q.Key.linear`) and `satisfies` on a `type` receiver (`reflect.reflect_member`, `reflect_call_on`); a method of a type function's instance in `satisfies` (`satisfy.instance_type`).
- Derived release (spec 4.9) is now a real function: `sema/body/derived.charmi` writes the text of `deinit` (destructure, `release_value` last to first), reads it as an item (`Opened.open_as`) and keeps it in `ItemSource` (`provide_derived`, `Derived`) under the member's declaration, so `Host.item`, the check, the lowering and `generic_call` find a syntax for it.  Its names are looked up in `std.meta` (the frame's module); a derived release also declares `DISPOSABLE` (`members.is_derived_disposable`).  `eql` still has no function (`==` is checked in place).  Tests "a derived release destructures ..." and "... of a type function's struct ...".
- `F.params` (a tuple type) and `F.result` of a `fn` type: `reflect.fn_member`.  `T.decls` is the `rw-sweep5` one (`reflect_rows.decls_of`, `Decl` in `meta_rows.txt`); this lane's duplicate was dropped.

Stops now: `charmc: while compiling main.driver.build.build::run_command` / `internal error: facts.Table: a type that was not defined` (type 1096 of the pool, found by printing the id in `Table.marks`; it is reached by `classify.nominal` as a part held by value of a nominal type, so a type `facts_of` did not close over; not reproduced on a small program yet: `run_command` is generic over `C`, takes `&Runtime(Served(FsLoader))`, `?&Store`, `?TableKey`, `&mut Pool`).  Next: print the type's text in `classify.nominal` on that error, find the holder, make `facts_of` / `fill_facts` define it, then continue to link.  No stage-1 binary yet.

### rw-sweep8

Base sweep (`charmc test --no-cache charmc2/src/base/F.charmi`, `CHARMI_STDLIB=$PWD/std`), whole directory: all 21 files pass (`kept`, `pin`, `racekit`, `testctx` hold no test).  `decl` and `hash` link now (`libblake2` through `@link`).

Fixed, each with a test (`driver/build/compile_test` "forms the sweep of charmc2's own sources needs compile and run", "a `&mut` field passed for a `&mut` parameter is reborrowed", "a loop over linear elements lends them"):

- A `&mut` field given for a `&mut` parameter is reborrowed, not moved out from behind its owner (`place.field_value`, `reborrows`): `push(self.s, buf)` in `std.str.format`.
- `for r in &xs` / `for r in xs` over a sequence of elements that are not copyable lends each element (`foreach.element_item`): L0106 for `&self.roots` of linear `Root`.
- A tuple holding a bare variant beside a typed one in an array literal (`[(K.A, 1u32), (.B(2), 2)]`), and tuples of string literals of different lengths join part by part (`literal.joined_tuple`, `needs_recheck`).
- An `if` whose arm is a bare variant (`else { .Eof }`), an `if` as an index (`xs[if c { 1 } else { 0 }]`, `index_operand`).
- A bare variant with a payload as an argument of a method of a type function (`list.push(.Token(spec))`) and a type parameter left out beside a bare variant argument (`run(1, .B(2), fn (..) ..)`, `generic_call.is_untyped`, `independent_type`).
- A name given to a macro inside a closure (`fn |env, path| (..) { env.eprintln("{}", path) }`): `closure.uses.is_foreign_capture` took the expansion's name for another closure's capture.
- `&&List(T)` where `[]T` is wanted (`convert.slice_of_owner`: `std.collections.List.binary_search`), `x ?? None` (`errset.or_else.check_alt`), a `List` indexed (`xs[i]` is `xs.as_slice()[i]`, `as_mut_slice()` where written: `place.list_sequence`; 5.3).

Other directories (`charmc test --no-cache charmc2/src/DIR`, one at a time), what stops each now, smallest and most pervasive first:

1. `Err(.Name)` with no variant of that name raised yet: a fresh member of an inferred error set (`error.Name`, `sema/errset/TODO.md` "Left": a shared sentinel source type in `types/`).  `source` (span), every `fn f() !T { .. return Err(.Failed) }`.  T0002 "cannot infer the enum type".
2. `@embed_file` is DONE (`source/embeds`, `driver/session/embedscan`, `sema/body/embedded`; the file is read at load, its bytes hash into the Build key: an edit is a miss, `caching_test`).  Still named stops: `@embed_dir` ("not implemented: embedded directories": `project`), `@embed_file` from a macro expansion, `fetch =`.  `diag` and `types` now stop elsewhere: `diag/suite` T0001 "expected `std.str.Str`, found a string literal" (`line.starts_with("#")`, `columns[3] == "error"`), `types/text` T0002 `.Text(..)` / `.Type(..)` bare variants inside `&[..]` as an `extend_from_slice` argument (50 errors).
3. Callee range summaries are DONE (`driver/build/summaries`: callee-first order, cycles unknown, the summary rides in the function cache entry whose key holds a digest of the callees' summaries; `build_test` "a callee's summary proves a loop over 0..xs.len() in range").  Left: `targets/cpu.charmi:30` `for (i, c) in text.enumerate() { bytes[i] = c }` still P0001 (the index of `enumerate` is bounded by `text.len`, not `bytes.len`: a relation between two sequences, not a callee summary).
4. "not implemented: a closure bound for a later run-time argument beside explicit type arguments" (`generic_call.bound_closure`, `jobs`): the closure must be the first run-time argument.
5. `@recursive(max_depth = CONST)` (`syntax/parser`): the attribute check reads an integer literal only (`sema/decl/attrs.check_recursive`).
6. `cir`: a closure literal with a written inferred set `fn (..) !void { .. }` is T0907 ("written only as the result of a function"); `expect` in such a closure body is then C0003.
7. DONE: `charmc test PATH` names a missing path (K0301, status 1) and a directory with no `.charmi` file of its own (status 2); a directory tests its own files only (`build_test`).  `analysis/ranges` now stops in `cir/func.charmi:560` T0101 (`row(&self.obligations, id, "..")` takes 5 arguments: comptime `T` not inferred), `std/meta/variant.charmi:40` N0004 (`v.annotation(rename)` on `meta.Variant`): 16 errors.
8. A file with no `test` block prints nothing (`charmc test base/testctx.charmi`): exit 0, no "0 passed" line.

### rw-sw9a

Fixed, each with a test: `Err(.Name)` / `Err(error.Name)` with no variant of that name raised yet is a fresh member of the inferred set (`types.key.NAMED_ERROR_SOURCE` is its source; `Conv.ErrName(name)`; fixture `body/named_errors`, `compile_test`); a closure bound for a later run-time argument beside explicit type arguments (`generic_call.bound_closure` checks the earlier run-time arguments first; `compile_test`); `@recursive(max_depth = CONST)` reads the named constant (`attrs.depth_of`, fixture `decl/recursive_depth`; an operator expression is "not implemented: an `@recursive` depth that is computed", because it is checked in the function's own context and cycles through its signature; a non-integer constant also cycles, a next stop).

Not done: item 6 (a closure literal with a written `!void`): needs an inferred set per closure (a nominal set keyed by the closure's declaration, its members from the closure body's `raised`/`flows_from` kept in `Check`, `error_set` for a closure item, lowering input), and `error.Name` as a free expression (only inside `Err(..)` now).

Stops now (`charmc test --no-cache charmc2/src/DIR`):
- `source`: 8 errors: P0001 range proofs (rw-sw9b's summaries), L0101/L0004 at `fsloader:102` (`read_link` result consumed in a `match` on a temporary).
- `jobs`: 6 errors: `job.charmi:392` `AllocError` where `Stop` is wanted (`?` conversion), `queues.charmi:102` private `len` of a `List` through a `Mutex` guard, `slots.charmi:254` `u32` vs `i32` literal, C0005 `push` in `std/collections.charmi:283`, `InitError.Io` payload (`std/fiber.charmi:811`), `-1` as `usize` (`std/time.charmi:214`).
- `cir`: 28 errors: T0907 for `fn (..) !void` closures, `error.Name` outside `Err(..)`, C0003 `expect` in those closures.

### rw-sw10

Fixed, each with a test (`compile_test`, fixture `body/closure_sets`):

- A closure literal written `!T` has an inferred error set of its own: a nominal `ErrorSet` keyed by the closure's declaration (`identity.closure_result`), its members and callees kept per closure in `Check.closure_raised` / `closure_callees` (`Cx.raise` / `flows_from` route by the running body's `BodyFrame.set_of`), served by the `error_set` query for a closure item (`error_set.check_item` maps it to the holding function's check, `own_sources`), and defined into the check's facts when the body ends (`Cx.settle_closure_set`).  `error.Name` and `Err(.Name)` in the closure body fill it; `?` of a callee's set flows in.  `error.Name` as a free expression (outside `Err(..)`) is still open.
- `@recursive(max_depth = DEPTH * 2 + 1)`: an attribute argument is checked without binding the function's parameters (`body/job.expression_in`), so no cycle through the signature; a non-integer constant is the T0001 of the form.  The `decl` fixture harness stands in for `const_value`, so both forms are tested through `compile_test`.
- `std.meta.build.build_variant(v)` / `(v, payload)` (`body/build_variant`), a wrapping operator of untyped numbers wraps at the expected width (`0 -% 1` as `usize`), an untyped `if` argument takes the type of a member of a type function's argument (`a.store(if c { 1 } else { 0 }, ..)`, `generic_call.enclosing_type`), `Err(e)` lifts `e` through the `@from` variant of the expected `E` (`construct.lifted`), a linear field releasing through an `@release close` counts for the derived release (spec 4.9 rule 3; `Scheduler`), and `jobs/queues.charmi` read the private `List.len`.
- (c) A bare variant before a closure bound: not done (still the named stub in `generic_call.check_before_closure`).

Stops now (`charmc test --no-cache charmc2/src/DIR`):

| dir | stop |
|---|---|
| `cir` | not implemented: embedded files (`@embed_dir`, rw-sw9b); the `build_variant` errors are gone |
| `jobs` | one error: `map_err(InitError.Io)` (`std/fiber.charmi:811`): a variant with a payload named without a call is a function (spec 5.1); needs a derived function per variant |
| `source` | P0001 range proofs (rw-sw9b); L0101 and L0004 at `fsloader:102`: `let x = r else \|_\| {..}` on a linear `E!T` temporary, `lower/pattern` destructures the subject on the failing path before the `else` block binds it (`write_decision` `.Fail`, `otherwise_block`), and the hidden `held` local of `site.else_part` is never consumed |

### rw-sw11b

Done, each with a test:

- `@embed_dir` per spec 6.1/10.2 (`source/glob`, `embedpath`, `embedwalk`, `embedtree`, `sema/body/embedded_dir`): include/exclude globs, `hidden`, symlinks followed inside the package (C0201 out or looping), sorted table with sha256, listing and contents in the Build cache key (`caching_test`: an edit of the directory is a miss).  `@embed_file` in a macro `quote` resolves against the macro's file; the scan (`driver/session/embedscan`) reads macro bodies.
- Ranges: `ROW_MAX` 8 to 16 keeps the length chain of `for (i, c) in text.enumerate() { bytes[i] = c }` after `text.len` checks (P0001 at `targets/cpu.charmi:30`; `analysis/TODO.md`).
- A `None` arm after a `Some` arm takes the first arm's type; `P { a, b: 2 }` shorthand inside macro args; `x ?? None` on `??T` with `?T` wanted; `std.embed` autoloads.

Stops now (`charmc test --no-cache charmc2/src/DIR`, `CHARMI_STDLIB=$PWD/std`):

| dir | stop |
|---|---|
| `targets` | 24 passed |
| `project`, `diag` | 2 errors each; Str literal and `identity` (rw-sw11a), `manifest:651` `rows_of(&self.deps, ..)` "comptime T not inferred" (open) |
| `source` | ICE `lower: a deferred call that branches` (open) |
| `jobs` | `map_err(InitError.Io)` (rw-sw11a) |
| `cir` | `row` arity (rw-sw11a) |
| `syntax`, `index` | 1 and 7 errors: or-pattern `.Module(m) \| .ModuleGlob(m)` binding, `pub(test)` field, empty `[]`, AllocError vs Stop (open) |
| `base` | 71 passed, 5 failed (open) |
| `types` | 33 errors (open) |

### rw-sw12

Fixed, each with a corpus program in `tests/run` (the installed compiler and `charmc` agree on each):

- A `comptime T: type` left out of a call is read through a type function applied to it (`&List(T)`, `&Pair(K, V)`; `sema/generic/infer.push_applied`): `project` `manifest:651` is gone (`infer_through_type_function`).
- A deferred call whose operands branch (`defer for .. {}.free_empty()`, `defer f(if c { 1 } else { 2 })`) is written out at each exit like the block form instead of captured as a group (`lower/exit.run`, `walk.branches`): the `source` ICE (`defer_call_branching_argument`).
- `let x = r else |e| { .. }` on a linear `E!T`: `else |e|` binds the error straight from the subject (no hidden whole-value local), the failure path leaves the subject for it and then consumes the rest (`pattern/site.else_part`, `lower/pattern.bind_other`): L0101/L0004 at `fsloader:102` (`let_else_linear_result`).
- A `&mut` element chosen at run time, given for a `&mut` parameter, is reborrowed (`place.place_value`; `mut_ref_element_reborrow`).
- Warnings from the analyses no longer drop the object (they were findings, so the program had no entry and `charmc test` ran nothing and exited 101 without a word): `Findings.rejects()` is true for errors only (`warning_keeps_object`).
- The vtable of a type a type function made names the instance's methods (`iface/satisfy.method_item`; `dyn_of_type_function_instance`): the `Logged(MemLoader)` link error in `source`.
- `import std.heap` lets the module be written by its full path, `std.heap.page()`, as the installed compiler does (`resolve/path.imported_by_path`; `import_full_path`).
- A `pub(test)` item used in a test file's expansion (`env.eprintln("{}", loaded.lines)`) is a test use: the site's test context follows the token's module, not the macro's (`body/access.in_test_context`).
- The `sema.decl.sig` bug names the declaration.

Stops now (`charmc test --no-cache charmc2/src/DIR`, `CHARMI_STDLIB=$PWD/std`):

| dir | stop |
|---|---|
| `source` | 42 passed |
| `project`, `diag` | Str literal and `identity` (rw-sw11a) |
| `jobs` | `map_err(InitError.Io)` (rw-sw11a) |
| `syntax` | the test build reaches 8 GB and is killed (137) at `lexer`, `token`, `fuzz_test`, `corpus_test`: memory of the compiler or of the test, not yet found |
| `index` | or-pattern `.Module(m) \| .ModuleGlob(m)` binding, `Stop!void = AllocError!void` assignment, `??EntryId` for `?EntryId`, `const WEB_ROOTS` C0004, `inputs.slice(1, 2) ?? &[]` under an `if` expectation (open) |
| `driver`, `session` tests | ICE `sema.decl.sig: ... no function: sema.query.gen::KeyTable.Self` (a call or a function value reaches `const Self = @This()` of a type function's struct; open) |
| `sema/lower`, `sema/body` fixtures | do not build under the bootstrap (`Refusal` `pub(test)`, `&[16]u8` vs `&[16]i32`, empty `None`; open) |
| `types` | 33 errors: B0003 "copies a value that argument N then mutates" (16), `pub(test)` construction, `u32.MAX` as `i32`, `Visit` map key (open) |
| `base` | 71 passed, 5 failed (open) |

## rw-sw11a: next stops after the sweep

Fixed: `&.A(n)` in `&[..]` (variant payload no longer blocks the wanted `&K`); a string literal is a `Str` where one is wanted
(`body/str_literal`, T0403 for invalid UTF-8); type constructors as inference sources (`&Box(T)`); an arm that awaits its
type (`None`, `.V`) after a typed arm (`pattern/awaiting`); let-else on a linear `E!T` temporary (`else |e|` binds the kept
subject); a comptime call nested in a region argument; interp host-call arguments freeze local objects (`Keep.Locals`);
whole-result and nested `@from` lifts.  `diag`, `source` (but P0001) and `jobs` (but one) build and test.

| dir | stop |
|---|---|
| `jobs` | front end clean (the variant function, `body/names.variant_function` + derived `variant` member, and B0003 through a pointer, `lower/walk.Rewrites`, are fixed); `charmc test` stops at "the native back end for a generic instance" |
| `source` | P0001 range proofs (`anchor.charmi:155`, `memloader.charmi:130`; rw-sw11b) |
| `cir` | `func.charmi:775` `(if a {1} else {0}) + (if b {1} else {0})` expects u32 found i32; `annotation` N0004 on `meta.Variant` (`inst.charmi:668`, `std/meta/variant.charmi:40`: meta annotation sugar, intrinsics not host-answered); C0005 `cir.types.classify.Visit` as a map key |
| `types` | T0401 `0xFFFF_FFFF` as `?u128` args (`abi.charmi:502`, `layout.charmi:1062`); T0002 `&[None, None]` (`abi.charmi:503`); N0103 test-only `Want`/`Definer` built inside `pub(test)` fns; L0205 `defer var` of `Work`; B0003 argument copy then mutate (16); C0005 `Visit`; N0001 `ty` (`pool.charmi:1169`); C0003 `expect_r` |
| free `error.Name` | not reproduced inside charmc2 (every use is `Err(error.X)`); the oracle gives T0002 without a context |
| bare variant before a closure | the `generic_call.check_before_closure` stub is not hit by any charmc2 source so far |
| `Str == "lit"` | fixed: `Str` is exempt from the own-`eql` rule (the oracle accepts it) and a literal beside a `Str` converts (`ops.str_peers`) |

### rw-sw13

Fixed, each with a corpus program in `tests/run` (the installed compiler and `charmc` agree on each):

- The `syntax` memory blowup was the range analysis: `ranges/terms` listed the keys of a copied aggregate again for each copy, so a function with a dozen `x == "lit"` tests (or a string `match`) doubled its key list per test and ran out of memory.  The keys are sorted and deduplicated after each copy (`Keys.dedup`; `many_string_arms`).
- The native back end has 128-bit `checked_add`, `checked_sub`, `checked_mul`, `saturating_*` (`lower_wide.checked`, `saturating`) and a 128-bit shift amount (`int128_checked_arith`, `int128_saturating_arith`): `syntax.literal.int_value` and `std.event.timeout_ms` hit "a register operand of a type held in memory".
- A slice of enum cases with payloads, or of structs, is a frozen object like a slice of numbers (`literal.constant_element`): `const WAVES: [N]Wave = [Wave { edits: &[.Input(0, 13)], .. }]` is no C0004 any more (`const_array_of_payload_cases`).  Not yet: a reference nested in the element of a `&[..]` constant (`&[Wave { edits: &[], .. }]`).
- A name written again in a later `|` alternative binds the first alternative's local (`pattern/check.rebind`; `or_pattern_binding_repeated`).
- `T.decls` of a type function's instance no longer asks for the signature of a constant (`reflect_rows.decl_row`): `std.mem.release`, `has_close` on any instance with `const Self = @This()` was the `KeyTable.Self` ICE (`decls_of_type_function_instance`).
- `a ?? None` on a `??T` is the inner `?T` without an expected type (`or_else.check_alt`; `coalesce_none_of_nested_option`).
- An implicit reborrow of a reference (`f(r)`, `r.method()` for `r: &mut T`) is no change of the local for B0003 (`lower/walk.changed`; `copy_beside_reborrow_through_field`): 16 of the 20 `types` errors.
- A struct that owns memory derives `deinit` whether or not it is written `linear` (spec 4.9; `members.derives_release`; `derived_release_plain_struct`).
- `&.Name(Struct { .. })` takes its enum from the expected reference type (`place.takes_context_type`; `ref_to_shorthand_variant_struct_payload`).
- `Q.Codec.method(..)` where `Q.Codec` is a type at compile time (`method.type_receiver`; `type_const_path_method_call`).
- Code of a `pub(test)` item is test code for `pub(test)` fields (`access.in_test_item`).

Stops now (`charmc test --no-cache charmc2/src/DIR`, `CHARMI_STDLIB=$PWD/std`; `syntax` from inside `charmc2/`, where its corpus test reads `../charmc`, `../std`):

| dir | stop |
|---|---|
| `syntax` | 43 passed (from `charmc2/`; from the repository root the corpus tests fail on the relative path, as designed) |
| `driver` | 3 passed |
| `index` | `Stop!void = AllocError!void` (a whole `E2!T` result with a `@from` lift into a named `E!T` at a `let` or an assignment: `coerce_error` handles inferred sets only; needs a lift node and its lowering), `const WEB_ROOTS` C0004 (a `&[..]` constant whose elements hold references), `inputs.slice(1, 2) ?? &[]` under an `if` expectation (T0002), `InitError.Io` as a function (rw-sw11a) |
| `types` | 3 errors: `u128.MAX.shl_wrapping(k)` (the receiver `u32.MAX` has no integer type for T0006), the `AllocError!void` assignment above, `Visit` as a map key (C0005) |
| `sema/query`, `driver/session` | ICE `facts.Table: a type that was not defined` (a closure type reaches lowering without its facts; open) |
| `base` | 71 passed, 5 failed (the worker-race tests: `typed`, `table`, `symbols`, `store`, `decl`; open) |
| `source` | 42 passed |
| `project`, `diag` | Str literal and `identity` (rw-sw11a) |
| `jobs` | `map_err(InitError.Io)` (rw-sw11a) |
| `sema/lower`, `sema/body` fixtures | not re-run (open) |

## rw-sw14: jobs and cir to the back end

Fixed, each with a test (`driver/build/compile_test` / `build_test`, `analysis/ranges/terms`):
- The "native back end for a generic instance" stop was a missing instance: `T.variants[0].payload` as a type argument
  failed silently (`block.is_value_path` walks field and index chains; `place.element_place` folds a constant slice read
  in a region).  The object phase now says `an instance the program calls has no code` (a bug), not a stub.
- `(if a {1} else {0}) + (if b {1} else {0})` takes the wanted number type (`ops.shared_result`).
- `T.has("eql")` is false for the derived `eql` and true for a field (`reflect.declares`).
- `row.annotation(A)` on `std.meta` field and variant rows (`body/annotations.charmi`), literal arguments only.
- A pattern `S.Item(x)` names a variant of a local `const S = F(..)`; a name an `|` alternative binds again is the same
  local (types must agree), and alternatives must bind the same names (`pattern/check`).
- A struct holding a linear field derives its release without being declared `linear` (4.9), so `defer var` of it works.
- A copy beside a mutable borrow of another field of the same object is not B0003 (`lower/walk.apart`).
- `u64.MAX.shl_wrapping(n)`: an integer limit is its own type as a method receiver (`Expect.stored`).
- 128-bit `checked_*`, `saturating_*`, `min`, `max` and the unchecked sums (`lir/lower_wide.int_op`); the checked division
  and remainder of 128-bit values still stop as not implemented.
- The range analysis' copy-mirroring of keys grew exponentially (`Keys.mirror`): bounded by `PATH_STEPS`, no duplicates.

Stops now:

| dir | stop |
|---|---|
| `jobs` | P0001 range proofs (`jobserver.charmi:85`, `std/mem.charmi:183`; rw-sw11b) and L0204 at `jobserver_test.charmi:181` (`errdefer foreign.close()`: examine) |
| `cir` | front end clean; `charmc test` of `inst.charmi` and `parse.charmi` still grows to 8 GiB in `analysis.flow.solve` / `Fact.join_diffs` (the range solver; rw-sw11b) |
| `annotation` | literal arguments only: a non-literal argument, a field with a default, `of_type` / `of_field` rows (no host answer) and enum-literal arguments (`std.wire`) are not implemented |
