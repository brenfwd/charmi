# w23: the error-code table

Status: **proposal for the user's review** (sprint w23, lane `w0-codes-table`; plan `docs/proposals/w23-sprint.md`
section 2, question 3).  Nothing is renumbered yet: lane `r-codes` applies this table with a codemod.

The machine-readable form is `tools/codes/mapping.tsv` (one row per old code, plus one row per planned split code) and
`tools/codes/blocks.tsv` (the blocks); `tests/unit/test_codes.py` (`CodeMappingTests`) checks that every code in
`charmc/src/codes.charmi` is renamed exactly once, that new codes and names are one-to-one, and that every new code
lies in a declared block.  This document's table is rendered from the TSV; on a disagreement the TSV wins.

## 1. Findings that correct the plan

- The registry has **189** codes, not 195: S 12, N 16, T 70, U 1, P 8, L 13, B 5, C 14, M 7, D 29, W 12, I 2.
- The real numbering gaps are `T061`, `T068`, `T069`, `L013`, `D006`, `D025`, `W012`, `W013`.  The plan's list
  (`D003`, `D013`, `D015`, `D018`..`D024`, `C004`, `M005`, `W005`, `W010` missing) is wrong: those codes exist.
- The header comment of `codes.charmi` ("a new code is added at the end of its letter's group") is how the groups
  became history-ordered; the new registry is ordered by code, and a new code takes the next free number of its
  block.
- `T015` "not supported yet in this compiler phase" (83 sites) is mostly **not** "not implemented": about 15 sites
  are real gaps (`|` patterns in `for`/`let`, associated functions of some types, methods on primitives, an unknown
  attribute, function values in static data, compound assignment on a computed place, ranges outside `for`).  The
  rest are permanent rules (std-only annotations, units of measure, which functions can be `fn` values, where an
  error set can be named, unsupported operators).  So `T015` maps to `I0002 not-implemented` and a split lane moves
  the permanent rules to the codes in section 4.
- `I002` "not ported to charmc yet" has 1 real site (`driver.charmi:98`); `driver.charmi:1673` ("CompileError
  without a diagnostic") is an internal error and becomes `I0001`.

## 2. Format

`L` + 4 digits: letter = the checker or tool that reports it; the first two digits = the block (documented below);
the last two = the code's number in its block, from `01`, assigned once and never reused (a deleted code leaves a
hole).  `T0201` reads "types, block 02 (patterns and `match`), code 01".  A block holds 99 codes; a full block gets
a second block number, never a third digit.

Severity is a field of the registry record, not a letter: the `W` letter and `WARNING_CODES` go.  Each of the 12
`W` codes moves to the letter of the checker that reports it, as do the 4 warnings with other letters (`D026`,
`D027`, `M005`, `N013`).  `U` (one code) joins `F`.  `D` is split into `F` (unsafe, C, linking, targets), `K`
(packages, build, files and host tools), `X` (tools) and `I` (`D031` out of memory, `D003` implementation limits).

## 3. Blocks

| Letter | Category | Blocks |
|---|---|---|
| S | syntax | 00 tokens and delimiters, 01 items and statements, 02 expressions, 03 types and patterns |
| N | names and modules | 00 lookup, 01 visibility, 02 imports and packages |
| T | types | 00 mismatch and inference, 01 calls and closures, 02 patterns and `match`, 03 generics, interfaces and `dyn`, 04 literals and casts, 05 declarations, 06 places and mutability, 07 annotations, 08 control flow, 09 errors and options, 10 vectors and target features, 11 `distinct` types and units |
| L | linearity | 00 unreleased, 01 moved, 02 `defer` |
| B | borrowing | 00 conflicts, 01 escapes, 02 threads (reserved) |
| P | proofs (no panics) | 00 bounds, 01 arithmetic, 02 stack |
| C | comptime | 00 evaluation, 01 reflection, 02 embedding |
| M | macros | 00 expansion, 01 hygiene (reserved) |
| F | unsafe and FFI | 00 unsafe, 01 C interop, 02 linking and targets |
| K | packages and build | 00 manifest, 01 dependencies, 02 lockfile, cache and generators, 03 files and host tools |
| X | tools | 00 test and fuzz, 01 fmt plugins, 02 doc |
| I | internal | 00 compiler bugs and gaps, 01 resource limits |

Changes from the plan's sketch: `T` gains blocks 06..11 (70 codes did not fit six blocks by topic); the interface
codes `C005`, `C006`, `C007`, `C010` move to `T03`, the generic linearity pre-check `C003` to `L0006`, the test-signature codes `T036`/`T037` to `X00`, `T026` (conflicting `extern` declarations) to `F01` as the plan's "generics and
interfaces" block implies; `S03` and `C02` are new; `K03` holds driver I/O (`D001`, and `D002`'s write failures).

## 4. Catch-alls and mixed codes, and how they split

Site counts are `"CODE"` literals in `charmc/src` (2026-11-22, `origin/master` a2a1d4369).  The renumbering maps
each old code to one new code (its `move` or `merge` row); a `split` row is a code a later lane (plan step 5)
creates and moves the listed sites to.  Sites not listed stay on the primary code.

**`T001` type mismatch, 133 sites** -> `T0001 type-mismatch` keeps the coercion path (`coerce.charmi` `mismatch`,
`coerce`; array elements; payloads), about 20 sites.  The rest:

| New | Name | Sites |
|---|---|---|
| T0008 | `branch-types-differ` | 2: `if`/`else`, `match` arms |
| T0009 | `missing-value` | 5: block ends, `return`, `break` without a value |
| T0010 | `integer-type-expected` | 10: enum tag, `Range`, `truncate`, `try_from`, reflection |
| T0011 | `constant-integer-expected` | 12: array length, `Range` bounds, `@stack_hint`, `@recursive`, `@set_eval_quota` |
| T0012 | `index-not-usize` | 1 |
| T0109 | `callback-type-mismatch` | 16: closures passed to `map`, `ok_or_else`, `impl fn`, bounds, closure-to-`fn` |
| T0111 | `invalid-variadic-argument` | 1 |
| T0206 | `pattern-type-mismatch` | 9 |
| T0305 | `dyn-from-wrong-value` | 7 |
| T0306 | `invalid-comptime-parameter-type` | 1 |
| T0406 | `unknown-literal-suffix` | 2 |
| T0709 | `intrinsic-signature-mismatch` | 3 |
| T0811 | `not-iterable` | 9: `for` protocol, `try` on an infallible iterator, `comptime for` |
| T0812 | `break-value-in-while-or-for` | 1 |
| T0906 | `error-type-mismatch` | 16: `?` into another error type, `None` out of a non-option function, `error.Name` vs enums, `try_` hand-back |
| T1008 | `vector-type-mismatch` | 3 |
| C0008 | `comptime-block-has-value` | 1 |
| C0104 | `reflection-argument-mismatch` | 3 |
| F0106 | `not-ffi-safe` | 2 |
| L0107 | `repeat-not-copyable` | 1 |
| (existing) | `T0701 malformed-annotation` | 13 attribute-argument sites (`items.charmi`, `signatures.charmi`, `send.charmi`) |
| (existing) | `N0005 expected-type` | 5 "expected a type, found a value" sites |
| (existing) | `T1101 distinct-type-mixed` | 3 unit sites in `distinct.charmi` |

**`T015` not supported yet, 83 sites** -> `I0002 not-implemented` (merged with `I002`; the message names the
feature) for about 15 real gaps.  Permanent rules move: `T0110 not-a-function-value` (6), `T0708
std-only-annotation` (5), `T0907 error-set-misplaced` (7), `T1105 invalid-unit` (13), and to existing codes:
misplaced annotations -> `T0701` (13), unsupported operators -> `T0006` (5), `|` alternatives limit -> `T0201`.

**`S001` unexpected token, 62 sites** -> `S0001 unexpected-token` keeps `expect`/`fail_expected` and the plain
"expected X, found Y" sites (about 30).  Split: `S0104 misplaced-annotation` (4), `S0105 misplaced-modifier` (6),
`S0202 foreign-syntax` (4: `;`, `()` value, `.{..}`, non-Charmi operator), `S0301 invalid-distinct-option` (4),
`S0302 fn-type-parameter-names` (3), `S0303 invalid-unit-syntax` (4).

**`C008` not evaluable at compile time, 40 sites** -> two meanings: comptime code reaching a run-time operation
(`C0003 not-comptime-evaluable`, about 20) and a comptime-only value in run-time code (`C0007
comptime-only-at-runtime`, about 18: a type as a value, `quote` at run time, a comptime-only field type).

**`T002` wrong number of arguments, 47 sites**: one meaning; 2 `@embed_dir` option sites (unknown option, a
pattern given twice) move to `C0201 embed-failed`.

**`T007` invalid operand types, 38 sites**: `T0013 operand-types-differ` (9: the two sides' types differ) is split
from "this operator does not apply to this type" (`T0006`).

**`D002` linker or LLVM failure, 14 sites**: `F0201 link-failed` keeps the linker/LLVM sites; `K0302
cannot-write-output` (4) and `K0303 missing-host-tool` (4: qemu-user, WASI SDK, host C headers) split off.

**`D003` implementation limit, 11 sites** -> `I0102 implementation-limit` (merged with `S009`, the parser's nesting
limit, the same meaning); the 5 `@embed_file`/`@embed_dir` size limits split to `C0202 embed-too-large`; the
`comptime for` unroll limit moves to `C0002 comptime-quota-exceeded`.

**Merges**: `S009` + `D003` -> `I0102`; `T015` + `I002` -> `I0002`.  Codes checked and kept whole: `S008` (19,
"not allowed here" for items/statements), `D004` (15, manifest), `D008` (19, dependency graph), `D009` (18,
lockfile and cache), `N004`, `N005`, `T016`, `T018`.

## 5. The registry record (lane `r-explain`, not implemented here)

`codes.charmi` becomes one table of records, ordered by code:

```charmi
pub const Severity = enum { Error, Warning }

pub const Code = struct {
    code: []u8,          // "T0001"
    name: []u8,          // "type-mismatch": stable, kebab-case, never reused
    block: []u8,         // "T00"; its title comes from BLOCKS
    severity: Severity,  // the default; a later `@allow(name)` / `--deny name` changes it per use
    summary: []u8,       // one line, the diagnostic's default headline
    explain: []u8,       // @embed_file("explain/T0001.md")
}

pub const CODES = [_]Code{
    .{ code = "T0001", name = "type-mismatch", block = "T00", severity = .Error,
       summary = "type mismatch", explain = @embed_file("explain/T0001.md") },
    ...
}
pub const BLOCKS = [_]([]u8, []u8){ ("T00", "mismatch and inference"), ... }
```

Two comptime-built `StaticMap`s index it, by code and by name; a duplicate code or name is a compile error, as the
current `StaticMap` refuses a duplicate code.  `Diagnostics.error`/`warning` take the code and look up the severity,
so a warning cannot be reported as an error by mistake.  `RENAMED` (old code -> new code, from `mapping.tsv`) is kept
for one release so `charmi explain T001` answers "renamed to T0001 (type-mismatch)".

**Explanations** live in `charmc/src/explain/<code>.md`, embedded into charmc: a one-paragraph meaning, a minimal
failing example in a ```` ```charmi ```` block whose offending line carries `// <- T0001`, the fix (the corrected
example in a second block, which must compile), and the spec section.  A unit test compiles every example and checks
it reports exactly its code at the marked line, and that the fixed example compiles, so the explanations cannot rot.

**`charmi explain ARG`** looks `ARG` up by code (case-insensitive), then by name, then in `RENAMED`; with no match it
prints the closest names (edit distance) and exits 2.  It prints the summary, block, severity and the explanation;
`--list [LETTER|BLOCK]` prints the table.  Every diagnostic's footer gets `for more: charmi explain T0001`, the
language server sets `Diagnostic.codeDescription` to `docs/errors.md#t0001`, and `docs/errors.md` is generated from
the registry by `./x regen`.

## 6. What the codemod (`r-codes`) takes from `mapping.tsv`

Columns: `old new name block severity kind summary`.  It applies `move` and `merge` rows (189) and ignores `split`
rows (35, for plan step 5).  It rewrites quoted codes in `charmc/src`, markers (`// expect-error:`,
`// expect-warning:`, `// <-`), tests/unit, docs and editors, and `git mv`s test files named by code (`t007_x` ->
`t0402_x`, lower-case), refusing when two files would collide.  `WARNING_CODES` is replaced by the `severity`
column.

## 7. Decisions for the user

1. `T03` takes the interface codes from `C` (`C005`..`C007`, `C010`), as the plan's block names imply;
   the alternative keeps them in `C01`.  Default: move to `T03`.
2. `T015` maps to `I0002 not-implemented` for now, though most of its sites are permanent rules (section 4) until
   the split lane moves them.  Default: yes.
3. Old codes are accepted by `charmi explain` for one release (`RENAMED`), not in `// expect-error:` markers.
4. Warnings keep a fixed default severity; per-use `@allow`/`--deny` is a later slice.

Review notes kept for the split lanes (step 5): `T0013 operand-types-differ` narrows `T0006` to "operator not
defined for the type"; "must be known at compile time" is `T0011` for integers and `C0003` otherwise; `F0102`
(vector in a C signature) is a case of `F0106 not-ffi-safe` and may fold into it; `L0104 consumed-while-borrowed`
is the linear-move case of `B0002`; `K0004 invalid-build-section` may split off the pkg-config case.  Names in `L`
say "released" where the summaries say "consumed": the explanation lane picks one verb for both.

## 8. The table

`kind`: `move` renames one code; `merge` renames several old codes to one; `split` is a new code a later lane carves
out of `old`.  `sev`: E error, W warning.

| old | new | name | block | sev | kind | summary |
|---|---|---|---|---|---|---|
| S001 | S0001 | `unexpected-token` | S00 tokens and delimiters | E | move | unexpected token |
| S005 | S0002 | `unclosed-delimiter` | S00 tokens and delimiters | E | move | unclosed delimiter / unexpected end of file |
| S002 | S0003 | `unterminated-literal` | S00 tokens and delimiters | E | move | unterminated string or char literal |
| S003 | S0004 | `invalid-escape` | S00 tokens and delimiters | E | move | invalid escape sequence |
| S004 | S0005 | `invalid-number-literal` | S00 tokens and delimiters | E | move | invalid number literal |
| S006 | S0006 | `invalid-character` | S00 tokens and delimiters | E | move | invalid character |
| S011 | S0007 | `invalid-hex-bytes` | S00 tokens and delimiters | E | move | invalid hex byte string |
| S008 | S0101 | `invalid-item-or-statement` | S01 items and statements | E | move | invalid item or statement |
| S010 | S0102 | `bench-needs-one-measure` | S01 items and statements | E | move | a `bench` block needs exactly one `measure` block |
| S012 | S0103 | `invalid-select-arm` | S01 items and statements | E | move | a `select` arm is not a channel operation, a timer or `else` |
| S001 | S0104 | `misplaced-annotation` | S01 items and statements | E | split | annotations or `@doc` where they are not allowed (parser:2318-2354, 6668) |
| S001 | S0105 | `misplaced-modifier` | S01 items and statements | E | split | `pub`, `mut`, `var` in the wrong place or order (parser:1303, 6683, 6888, 6902, 6966, 3879) |
| S007 | S0201 | `chained-comparison` | S02 expressions | E | move | comparison operators cannot be chained |
| S001 | S0202 | `foreign-syntax` | S02 expressions | E | split | syntax from another language or removed from Charmi: `;`, `()` as a value, `.{..}`, a non-Charmi operator (parser:2703, 3991, 5372, 5406) |
| S001 | S0301 | `invalid-distinct-option` | S03 types and patterns | E | split | a repeated or unknown `distinct` option (parser:4341-4388) |
| S001 | S0302 | `fn-type-parameter-names` | S03 types and patterns | E | split | a `fn` type that names some parameters but not all, or one twice (parser:6134-6167) |
| S001 | S0303 | `invalid-unit-syntax` | S03 types and patterns | E | split | a unit after `in` that does not parse (parser:4549-4629) |
| N001 | N0001 | `unknown-name` | N00 lookup | E | move | unknown name |
| N002 | N0002 | `duplicate-definition` | N00 lookup | E | move | duplicate definition |
| N003 | N0003 | `unknown-field` | N00 lookup | E | move | unknown field |
| N004 | N0004 | `unknown-member` | N00 lookup | E | move | unknown method or associated item |
| N005 | N0005 | `expected-type` | N00 lookup | E | move | expected a type |
| N006 | N0006 | `expected-value` | N00 lookup | E | move | expected a value, found a type |
| N014 | N0007 | `module-not-a-value` | N00 lookup | E | move | a module is not a value or a type |
| N015 | N0008 | `underscore-item-name` | N00 lookup | E | move | `_` cannot name an item |
| W002 | N0009 | `shadowed-import-alias` | N00 lookup | W | move | a local binding shadows an import alias used in the same function |
| N007 | N0101 | `private-item` | N01 visibility | E | move | item is private to its module |
| N008 | N0102 | `private-field` | N01 visibility | E | move | field is private to its module |
| N009 | N0201 | `module-not-found` | N02 imports and packages | E | move | cannot find module |
| N010 | N0202 | `package-path-mismatch` | N02 imports and packages | E | move | package declaration does not match the file's directory |
| N011 | N0203 | `conflicting-import` | N02 imports and packages | E | move | conflicting import |
| N012 | N0204 | `ambiguous-import` | N02 imports and packages | E | move | ambiguous name from on-demand imports |
| N013 | N0205 | `shadowed-module` | N02 imports and packages | W | move | module shadowed by an earlier source root |
| N016 | N0206 | `case-only-name-difference` | N02 imports and packages | E | move | module or package names that differ only in case |
| T001 | T0001 | `type-mismatch` | T00 mismatch and inference | E | move | type mismatch |
| T018 | T0002 | `type-not-inferred` | T00 mismatch and inference | E | move | type cannot be inferred |
| T064 | T0003 | `closure-param-type-not-inferred` | T00 mismatch and inference | E | move | a closure parameter's type is left out where no `fn` type gives it |
| T065 | T0004 | `comptime-argument-not-inferred` | T00 mismatch and inference | E | move | a left-out comptime type parameter cannot be inferred from the arguments |
| T066 | T0005 | `array-length-not-inferred` | T00 mismatch and inference | E | move | an array length `[_]` cannot be inferred here |
| T007 | T0006 | `invalid-operand-types` | T00 mismatch and inference | E | move | invalid operand types for operator |
| T014 | T0007 | `field-of-fieldless-type` | T00 mismatch and inference | E | move | field access on a value that has no fields |
| T001 | T0008 | `branch-types-differ` | T00 mismatch and inference | E | split | `if`/`else` or `match` arms have incompatible types (control:319, matching:1115) |
| T001 | T0009 | `missing-value` | T00 mismatch and inference | E | split | a block, `return` or `break` gives no value where one of a type is expected (closures:867, control:2055/2235, closure_try:343/379) |
| T001 | T0010 | `integer-type-expected` | T00 mismatch and inference | E | split | an integer type expected (enum tag, `Range`, `truncate`, `try_from`, reflection) (nominal:781, type_eval:1617, methods:1715-2011/3424, reflect_body:793) |
| T001 | T0011 | `constant-integer-expected` | T00 mismatch and inference | E | split | an integer known at compile time expected (array length, `Range` bound, `@stack_hint`, `@recursive`, `@set_eval_quota`) (aggregates:477, type_eval:1705/1717/1966, items:672-747, ct_for:1748) |
| T001 | T0012 | `index-not-usize` | T00 mismatch and inference | E | split | an index that is not a `usize` (coerce:1798) |
| T007 | T0013 | `operand-types-differ` | T00 mismatch and inference | E | split | the two operands of a binary operator have different types (ops unify_operands x5, unify_null, methods:2198, vectors:534) |
| T002 | T0101 | `wrong-argument-count` | T01 calls and closures | E | move | wrong number of arguments |
| T003 | T0102 | `not-callable` | T01 calls and closures | E | move | value is not callable |
| T017 | T0103 | `invalid-receiver` | T01 calls and closures | E | move | invalid receiver for method call |
| T027 | T0104 | `invalid-closure-capture` | T01 calls and closures | E | move | invalid closure capture |
| T033 | T0105 | `pipeline-without-placeholder` | T01 calls and closures | E | move | the right-hand side of a pipeline `\|>` does not use `_` |
| T034 | T0106 | `placeholder-outside-pipeline` | T01 calls and closures | E | move | `_` used as a value outside the right-hand side of a pipeline |
| T035 | T0107 | `placeholder-in-pipeline-closure` | T01 calls and closures | E | move | `_` inside a closure in the right-hand side of a pipeline |
| W008 | T0108 | `variant-not-called` | T01 calls and closures | W | move | a variant constructor named alone as a statement is never called |
| T001 | T0109 | `callback-type-mismatch` | T01 calls and closures | E | split | a closure or function argument whose parameter or result types do not fit (variants map/ok_or_else/payload fns x6, coerce closure_to_fn x3, impl_result x2, template_call x2, closures:1325, build:407) |
| T015 | T0110 | `not-a-function-value` | T01 calls and closures | E | split | a function that cannot be a `fn` value: comptime parameters, `unsafe fn`, `main`, an intrinsic, a closure with comptime parameters (calls:1295-1333, closures:961, variants:1564) |
| T001 | T0111 | `invalid-variadic-argument` | T01 calls and closures | E | split | a value that cannot be passed in `...` (calls:2167) |
| T016 | T0201 | `invalid-pattern` | T02 patterns and match | E | move | invalid pattern |
| T022 | T0202 | `non-exhaustive-match` | T02 patterns and match | E | move | `match` is not exhaustive |
| T023 | T0203 | `unreachable-arm` | T02 patterns and match | E | move | unreachable `match` arm |
| T052 | T0204 | `is-binding-outside-condition` | T02 patterns and match | E | move | `is` binds a name outside an `if` or `while` condition |
| T053 | T0205 | `let-else-can-finish` | T02 patterns and match | E | move | the `else` block of a `let .. else` can finish |
| T001 | T0206 | `pattern-type-mismatch` | T02 patterns and match | E | split | a pattern of another type than the value it matches (pattern x8, variants:1122) |
| C005 | T0301 | `interface-not-satisfied` | T03 generics, interfaces and dyn | E | move | type does not satisfy an interface, or an interface declares conflicting members |
| C006 | T0302 | `member-not-in-interface` | T03 generics, interfaces and dyn | E | move | constrained generic body uses a member its interface does not declare |
| C007 | T0303 | `not-dyn-compatible` | T03 generics, interfaces and dyn | E | move | member cannot be used through a `dyn` view or `linear dyn` |
| C010 | T0304 | `type-argument-not-free` | T03 generics, interfaces and dyn | E | move | type argument must be free |
| T001 | T0305 | `dyn-from-wrong-value` | T03 generics, interfaces and dyn | E | split | a `dyn`/`linear dyn` view made of the wrong kind of value (linear_dyn x4, views x3) |
| T001 | T0306 | `invalid-comptime-parameter-type` | T03 generics, interfaces and dyn | E | split | a `comptime` parameter of a type that cannot be comptime (templates:1610) |
| T004 | T0401 | `int-literal-out-of-range` | T04 literals and casts | E | move | integer literal out of range for its type |
| T012 | T0402 | `invalid-cast` | T04 literals and casts | E | move | invalid cast |
| T063 | T0403 | `invalid-utf8-literal` | T04 literals and casts | E | move | a string literal that is not valid UTF-8 where a `Str` is expected |
| T008 | T0404 | `struct-literal-fields` | T04 literals and casts | E | move | struct literal fields missing, duplicated, or unknown |
| T009 | T0405 | `not-a-struct` | T04 literals and casts | E | move | not a struct type |
| T001 | T0406 | `unknown-literal-suffix` | T04 literals and casts | E | split | an unknown integer literal suffix (literals:112/155) |
| T013 | T0501 | `invalid-main` | T05 declarations | E | move | invalid `main` signature |
| T019 | T0502 | `infinite-size-type` | T05 declarations | E | move | recursive struct type has infinite size |
| T020 | T0503 | `invalid-field-type` | T05 declarations | E | move | invalid struct field type |
| T021 | T0504 | `type-too-large` | T05 declarations | E | move | type is too large: its size exceeds `isize.MAX` bytes |
| T056 | T0505 | `invalid-enum-discriminant` | T05 declarations | E | move | an enum discriminant that is missing a tag type, does not fit it, is not constant or is used twice |
| T067 | T0506 | `default-not-allowed` | T05 declarations | E | move | a default (`name: T = value`) where none is allowed: a union member, a field of a linear type, a parameter before one without a default, or a parameter of an interface method, `extern` function, closure, test or `comptime`/variadic parameter |
| T005 | T0601 | `assign-to-immutable` | T06 places and mutability | E | move | cannot assign to immutable binding or place |
| T006 | T0602 | `mut-borrow-of-immutable` | T06 places and mutability | E | move | cannot mutably borrow immutable binding or place |
| T051 | T0603 | `packed-field-reference` | T06 places and mutability | E | move | a reference to a field of a `@repr(c, packed)` struct |
| T062 | T0701 | `malformed-annotation` | T07 annotations | E | move | a misplaced or malformed annotation (`@name(..)` on a field or a type) |
| T050 | T0702 | `malformed-repr-or-export` | T07 annotations | E | move | misplaced or malformed `@repr` / `@export` |
| T047 | T0703 | `malformed-target-features` | T07 annotations | E | move | misplaced or malformed `@target_features` |
| T039 | T0704 | `malformed-satisfies` | T07 annotations | E | move | misplaced or malformed `@satisfies` |
| T055 | T0705 | `malformed-from` | T07 annotations | E | move | misplaced or malformed `@from` |
| T060 | T0706 | `malformed-noescape` | T07 annotations | E | move | misplaced or malformed `@noescape` / `@escapes` |
| T032 | T0707 | `invalid-recursive` | T07 annotations | E | move | invalid `@recursive` function |
| T015 | T0708 | `std-only-annotation` | T07 annotations | E | split | an annotation reserved for the standard library (`@intrinsic`, `@thread_spawn`, `@result_below`, `@send`..) (items:267/425, signatures:478/564/759) |
| T001 | T0709 | `intrinsic-signature-mismatch` | T07 annotations | E | split | an `@intrinsic` declaration whose signature is not the operation's (declare_fns:1335/1424/1487) |
| T010 | T0801 | `if-without-else-has-value` | T08 control flow | E | move | `if` without `else` must have type void |
| T011 | T0802 | `break-outside-loop` | T08 control flow | E | move | `break`/`continue` outside a loop |
| T024 | T0803 | `jump-out-of-defer` | T08 control flow | E | move | control flow cannot leave a `defer` (block or call) or `comptime` block |
| T025 | T0804 | `jump-runs-nested-defer` | T08 control flow | E | move | a jump inside a `defer` block cannot run a nested `defer` |
| T029 | T0805 | `break-in-while-condition` | T08 control flow | E | move | `break`/`continue` in the condition of a `while` loop |
| T038 | T0806 | `malformed-defer-call` | T08 control flow | E | move | misplaced or malformed `errdefer` or `defer` call |
| T071 | T0807 | `select-closed-arm-pairing` | T08 control flow | E | move | a `select` channel needs its `closed()` arm, and a `closed()` arm needs an operation on its channel |
| T072 | T0808 | `select-send-of-variable` | T08 control flow | E | move | a `select` send arm sends a variable, so the value can come back when another arm is chosen |
| T073 | T0809 | `select-arm-count` | T08 control flow | E | move | a `select` has at most one timer and one `else`, not both, and at least one channel arm |
| W014 | T0810 | `select-closed-arm-spins` | T08 control flow | W | move | a `select` `closed()` arm with an empty body in a loop is chosen again at once on every round |
| T001 | T0811 | `not-iterable` | T08 control flow | E | split | a `for` over a value that fits no iteration protocol (`for try` on an infallible iterator gets its own code if the split lane finds more than one site) (control x8, ct_for:1272) |
| T001 | T0812 | `break-value-in-while-or-for` | T08 control flow | E | split | `break` with a value in a `while` or `for` (control:2020) |
| T028 | T0901 | `coalesce-needs-option` | T09 errors and options | E | move | `??` needs an option `?T` on its left |
| T030 | T0902 | `error-set-conflict` | T09 errors and options | E | move | conflicting variants in an inferred error set |
| T031 | T0903 | `error-set-not-known-yet` | T09 errors and options | E | move | inferred error set needed before it is known |
| T054 | T0904 | `duplicate-from-lift` | T09 errors and options | E | move | two variants lift the same error type (`@from`) |
| W001 | T0905 | `unused-error-result` | T09 errors and options | W | move | an `E!T` value in statement position is never used |
| T001 | T0906 | `error-type-mismatch` | T09 errors and options | E | split | an error or `None` that cannot leave here: `?` into another error type, `error.Name` against an enum, a `try_` hand-back (trycoalesce x6, variants x7, closures:1991, stmts:369) |
| T015 | T0907 | `error-set-misplaced` | T09 errors and options | E | split | an inferred error set or `T.Error` where it cannot be named, or `never` in an error union (type_eval:820-1419 x6, error_sets:1065) |
| T040 | T1001 | `invalid-vector-shape` | T10 vectors and target features | E | move | invalid vector shape or lane type |
| T041 | T1002 | `vector-mask-as-condition` | T10 vectors and target features | E | move | a vector mask used as a condition |
| T042 | T1003 | `logic-on-vector-mask` | T10 vectors and target features | E | move | `not` / `and` / `or` applied to a vector mask |
| T043 | T1004 | `for-or-match-over-vector` | T10 vectors and target features | E | move | `for` or `match` over a vector |
| T044 | T1005 | `invalid-shuffle-index` | T10 vectors and target features | E | move | vector shuffle index out of range or not known at compile time |
| T045 | T1006 | `missing-target-feature` | T10 vectors and target features | E | move | call needs a target feature the caller is not compiled with |
| T046 | T1007 | `unknown-target-feature` | T10 vectors and target features | E | move | unknown target feature name |
| T001 | T1008 | `vector-type-mismatch` | T10 vectors and target features | E | split | a vector operation given a value of another shape or lane type (vecops:571/675, vectors:475) |
| T048 | T1009 | `vector-lane-address` | T10 vectors and target features | E | move | a vector lane has no address |
| T057 | T1101 | `distinct-type-mixed` | T11 distinct types and units | E | move | a `distinct` type mixed with its base or another type |
| T058 | T1102 | `outside-operator-set` | T11 distinct types and units | E | move | an operator or member outside a `distinct` type's operator set |
| T059 | T1103 | `invalid-niche` | T11 distinct types and units | E | move | a `distinct` type's niche: out of range, on a float, or a value entering the type that could be it |
| T070 | T1104 | `secret-value-revealed` | T11 distinct types and units | E | move | a `distinct(.secret)` value used where its time or memory access would reveal it: a comparison, branch, index, division, a way out other than `declassify` |
| T015 | T1105 | `invalid-unit` | T11 distinct types and units | E | split | a malformed unit of measure: scale, symbol, power, or a unit that cancels (consts:457-743 x7, distinct:321/1612, type_eval:447, unit_symbols x3) |
| L001 | L0001 | `value-not-released` | L00 unreleased | E | move | linear value not consumed on some path |
| L003 | L0002 | `branches-disagree-on-release` | L00 unreleased | E | move | branches disagree about consuming a linear value |
| L005 | L0003 | `overwrites-unreleased-value` | L00 unreleased | E | move | assignment overwrites an unconsumed linear value |
| L006 | L0004 | `linear-value-discarded` | L00 unreleased | E | move | linear value discarded |
| L014 | L0005 | `test-drops-linear-payload` | L00 unreleased | E | move | an `is` test or `let .. else` would drop a linear payload when it does not match |
| C003 | L0006 | `generic-linear-precheck-failed` | L00 unreleased | E | move | generic linear pre-check failed |
| L002 | L0101 | `use-after-move` | L01 moved | E | move | value used after being consumed |
| L004 | L0102 | `loop-consumes-outer-value` | L01 moved | E | move | loop consumes a value defined outside the loop |
| L007 | L0103 | `foreign-destructure` | L01 moved | E | move | destructuring a linear type outside its defining module |
| L008 | L0104 | `consumed-while-borrowed` | L01 moved | E | move | linear value consumed while borrowed |
| L009 | L0105 | `linear-closure-misuse` | L01 moved | E | move | linear capture by non-linear closure / linear closure called twice |
| L011 | L0106 | `cannot-move-out` | L01 moved | E | move | cannot move a linear value out of this place |
| T001 | L0107 | `repeat-not-copyable` | L01 moved | E | split | `[x] ** N` of an element that cannot be copied (aggregates:534) |
| L010 | L0201 | `defer-mentions-linear` | L02 defer | E | move | `defer` block mentions a linear value |
| L012 | L0202 | `defer-call-partial-release` | L02 defer | E | move | a `defer` / `errdefer` call names values consumed on only some paths to this exit |
| W010 | L0203 | `redundant-release` | L02 defer | W | move | a hand-written release of a value whose pending `defer` releases it at the next exit anyway |
| W011 | L0204 | `defer-never-runs` | L02 defer | W | move | a `defer` that never runs: its value is handed off before every exit |
| B001 | B0001 | `use-while-mut-borrowed` | B00 conflicts | E | move | use while mutably borrowed |
| B002 | B0002 | `conflict-while-borrowed` | B00 conflicts | E | move | move, assignment, or mutable borrow while borrowed |
| B003 | B0101 | `borrow-outlives-value` | B01 escapes | E | move | borrow outlives the borrowed value |
| B004 | B0102 | `returned-reference-not-from-parameter` | B01 escapes | E | move | returned reference not derived from a parameter |
| B005 | B0103 | `noescape-broken` | B01 escapes | E | move | a body breaks a parameter's `@noescape` promise |
| P005 | P0001 | `index-not-proven` | P00 bounds | E | move | index not proven in range |
| P008 | P0002 | `range-type-bound-not-proven` | P00 bounds | E | move | value not proven in the bounds of its `Range` type |
| P001 | P0101 | `overflow-not-proven` | P01 arithmetic | E | move | arithmetic not proven free of overflow |
| P002 | P0102 | `divisor-not-proven` | P01 arithmetic | E | move | divisor not proven nonzero |
| P003 | P0103 | `division-overflow-not-proven` | P01 arithmetic | E | move | signed division not proven free of MIN / -1 overflow |
| P004 | P0104 | `shift-not-proven` | P01 arithmetic | E | move | shift amount not proven less than the bit width |
| P006 | P0201 | `recursion-in-safe-code` | P02 stack | E | move | recursion in safe code |
| P007 | P0202 | `stack-bound-exceeded` | P02 stack | E | move | thread stack bound exceeded |
| C001 | C0001 | `comptime-side-effect` | C00 evaluation | E | move | comptime code performs I/O, calls extern, or creates linear values or unions |
| C002 | C0002 | `comptime-quota-exceeded` | C00 evaluation | E | move | comptime evaluation quota exceeded |
| C008 | C0003 | `not-comptime-evaluable` | C00 evaluation | E | move | not evaluable at compile time |
| C009 | C0004 | `comptime-evaluation-failed` | C00 evaluation | E | move | comptime evaluation failed |
| C011 | C0005 | `user-compile-error` | C00 evaluation | E | move | `@compile_error` evaluated |
| W003 | C0006 | `user-compile-warning` | C00 evaluation | W | move | `@compile_warning` evaluated |
| C008 | C0007 | `comptime-only-at-runtime` | C00 evaluation | E | split | a type, `quote` or comptime-only value used in run-time code (builtins:182, literals:224/254, macro_body:399, nominal:407/1096, expr:380, untaken:1888, member_sigs:462 ...) |
| T001 | C0008 | `comptime-block-has-value` | C00 evaluation | E | split | a module-level `comptime` block whose type is not `void` (fnbody:1335) |
| C012 | C0101 | `invalid-meta-string` | C01 reflection | E | move | a `std.meta` comptime string cannot be built |
| C013 | C0102 | `misused-reflective-build` | C01 reflection | E | move | a misused reflective constructor `build(P, fn (comptime f) { .. })` |
| C014 | C0103 | `no-comptime-match-arm` | C01 reflection | E | move | no arm of a `comptime match` matches the type |
| T001 | C0104 | `reflection-argument-mismatch` | C01 reflection | E | split | a reflection builtin given the wrong kind of value (`@tag_of`, `@payload_of`, `@call`) (builtins:358/407/567) |
| C004 | C0201 | `embed-failed` | C02 embedding | E | move | `@embed_file` / `@embed_dir` path is not a literal, leaves its package, or cannot be read |
| D003 | C0202 | `embed-too-large` | C02 embedding | E | split | a file or directory too large for `@embed_file`/`@embed_dir` (embed_check:118/421, embed_dir_check:760/817/842) |
| M001 | M0001 | `macro-argument-parse` | M00 expansion | E | move | macro argument parse error |
| M002 | M0002 | `unterminated-brace-group` | M00 expansion | E | move | unterminated brace group |
| M003 | M0003 | `macro-depth-exceeded` | M00 expansion | E | move | macro expansion depth limit exceeded |
| M004 | M0004 | `invalid-quote-splice` | M00 expansion | E | move | invalid `quote` splice |
| M005 | M0005 | `brace-macro-in-comptime` | M00 expansion | W | move | a macro call with a brace argument used as a value in comptime code (it is not expanded there) |
| M006 | M0006 | `invalid-variadic-macro` | M00 expansion | E | move | invalid variadic macro parameter or call |
| M007 | M0007 | `brace-after-non-macro` | M00 expansion | E | move | a same-line `{ .. }` after `x.m` where `m` is no method macro |
| U001 | F0001 | `unsafe-required` | F00 unsafe | E | move | operation requires an `unsafe` block or function |
| D010 | F0002 | `unsafe-not-allowed-here` | F00 unsafe | E | move | `unsafe` outside the allowed packages and modules |
| D011 | F0003 | `missing-safety-comment` | F00 unsafe | E | move | `unsafe` without a `// SAFETY:` comment |
| D021 | F0004 | `audited-not-allowed` | F00 unsafe | E | move | an `@audited` function outside `[audit] allow_unsafe` under `charmc audit --deny-audited` |
| D007 | F0101 | `c-header-parse-failed` | F01 C interop | E | move | the C header does not parse |
| T049 | F0102 | `vector-in-c-signature` | F01 C interop | E | move | a vector in an `extern "c"` signature or a `@repr(c)` struct |
| D013 | F0103 | `c-header-fact-unknown` | F01 C interop | E | move | a fact of the target's C headers (`errno`, the `addchdir` file action, `struct stat`) cannot be determined |
| D014 | F0104 | `c-malloc-unavailable` | F01 C interop | E | move | the Charmi allocator for C code (`--c-malloc=charmi`) is not available |
| T026 | F0105 | `conflicting-extern-declarations` | F01 C interop | E | move | conflicting declarations of an extern function |
| T001 | F0106 | `not-ffi-safe` | F01 C interop | E | split | a type that cannot cross the C boundary (ffi:53/90) |
| D002 | F0201 | `link-failed` | F02 linking and targets | E | move | linker or LLVM failure |
| D012 | F0202 | `static-unavailable` | F02 linking and targets | E | move | static executables are not available |
| D028 | F0203 | `unknown-target` | F02 linking and targets | E | move | unknown target triple or missing sysroot / cross-linker |
| D005 | F0204 | `std-unsupported-target` | F02 linking and targets | E | move | the standard library does not support this target |
| D004 | K0001 | `invalid-manifest` | K00 manifest | E | move | invalid `charmi.toml` |
| D015 | K0002 | `invalid-feature` | K00 manifest | E | move | a feature problem: an unknown feature, a cycle of features, or `dep:` of a dependency that is not optional |
| D023 | K0003 | `invalid-build-option` | K00 manifest | E | move | an option problem: `std.build.option` of an undeclared name or of the wrong type, or a bad `--option` |
| D019 | K0004 | `invalid-build-section` | K00 manifest | E | move | a `[build]` problem: a C source that does not compile or matches no file, or a system library pkg-config cannot find |
| D027 | K0005 | `package-id-mismatch` | K00 manifest | W | move | a package's `[package] id` differs from its repository URL's reverse-DNS id |
| D008 | K0101 | `dependency-resolution-failed` | K01 dependencies | E | move | dependency resolution failed |
| D016 | K0102 | `two-major-versions` | K01 dependencies | E | move | two major versions of one repository in a build (one major per build) |
| D017 | K0103 | `no-matching-tag` | K01 dependencies | E | move | a repository has no tag that satisfies a requirement (or no version tags at all) |
| D020 | K0104 | `prerelease-conflict` | K01 dependencies | E | move | one repository is required as a pre-release and as another version (a pre-release names exactly one tag) |
| D022 | K0105 | `private-host-dependency` | K01 dependencies | E | move | a dependency's manifest names a repository on this machine or a private network that the user did not allow (`--allow-host`) |
| D026 | K0106 | `branch-dependency` | K01 dependencies | W | move | a library dependency uses a moving `branch` reference instead of a release tag or pinned `rev` |
| W004 | K0107 | `unused-optional-dependency` | K01 dependencies | W | move | an optional dependency that no feature turns on |
| D009 | K0201 | `lockfile-or-cache-invalid` | K02 lockfile, cache and generators | E | move | lockfile or package cache problem |
| D018 | K0202 | `lockfile-out-of-date` | K02 lockfile, cache and generators | E | move | `charmi.lock` does not satisfy the manifests' requirements (or would change under `--locked`) |
| D024 | K0203 | `generator-failed` | K02 lockfile, cache and generators | E | move | a generator problem (`[[build.generate]]`): it reads a file outside its inputs, fails, writes a bad output name, runs too long or gives different outputs on two runs |
| W005 | K0204 | `moved-tag` | K02 lockfile, cache and generators | W | move | a tag now points at another commit than `charmi.lock` records (a moved tag; the lock wins) |
| D001 | K0301 | `cannot-read-input` | K03 files and host tools | E | move | cannot read input file |
| D002 | K0302 | `cannot-write-output` | K03 files and host tools | E | split | cannot write an output, depfile, object or temporary directory (driver:443/4726/5051/5087) |
| D002 | K0303 | `missing-host-tool` | K03 files and host tools | E | split | a host tool the command needs is missing: qemu-user, the WASI SDK, host C headers (cli:3368/3819, driver:4837/5590) |
| D029 | X0001 | `fuzz-type-not-generable` | X00 test and fuzz | E | move | a `fuzz` parameter's type cannot be generated by reflection |
| T037 | X0002 | `invalid-test-signature` | X00 test and fuzz | E | move | a test takes no parameter, `env: Env`, `alloc: Allocator` or both |
| T036 | X0003 | `linear-test-error` | X00 test and fuzz | E | move | a test's error carries a linear value |
| D030 | X0101 | `fmt-plugin-forbid` | X01 fmt plugins | E | move | a `.Forbid` rule of the project's fmt plugins matched (`charmc check`) |
| W009 | X0102 | `fmt-plugin-lint` | X01 fmt plugins | W | move | a `.Lint` rule of the project's fmt plugins matched (`charmc check`) |
| W006 | X0201 | `doc-link-unresolved` | X02 doc | W | move | `charmi doc`: an intra-doc link names no item |
| W007 | X0202 | `doc-code-block-unclosed` | X02 doc | W | move | `charmi doc`: a fenced code block in a doc comment is never closed |
| I001 | I0001 | `internal-error` | I00 compiler bugs and gaps | E | move | internal compiler error |
| I002 | I0002 | `not-implemented` | I00 compiler bugs and gaps | E | merge | not ported to charmc yet |
| T015 | I0002 | `not-implemented` | I00 compiler bugs and gaps | E | merge | feature not supported yet in this compiler phase |
| D031 | I0101 | `out-of-memory` | I01 resource limits | E | move | charmc ran out of memory (not a bug in charmc) |
| D003 | I0102 | `implementation-limit` | I01 resource limits | E | merge | program exceeds a compiler implementation limit (nesting too deep, value too large to track) |
| S009 | I0102 | `implementation-limit` | I01 resource limits | E | merge | the code nests too deeply |
