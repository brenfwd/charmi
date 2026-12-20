# lint/: lints and their fixes

Layer 10.  Depends on: `syntax`, `diag`, `api` (for typed rules), `fmt` (for the `unformatted` rule).
Milestone 7 (the syntactic rules that the formatter corpus exercises are needed with `fmt/` in milestone 0).
Behaviour: the lint tables of `docs/style.md` and `docs/tooling.md`, the built-in lint suite's fixtures
(`tests/fmt_builtin`), and the `[lints]` settings.

## Design

- A **rule** is a value: its name, group, default level, documentation, and one of two shapes:
  - *syntactic*: a function of one file's tokens and tree; runs with nothing but `syntax/`;
  - *typed*: a function called once per checked body with the typed facts of that body (through the body hook
    of `sema/`) or once per declaration with `api/` queries.
- Rules report `diag.Diagnostic`s with **fixes** as edits.  `charmi code fix` and the language server apply
  them; a fix must leave the file parsing and must be idempotent.
- Rules run as jobs beside checking, cached per file or per body by fingerprint, and never slow the path from
  source to executable: `build` and `run` do not wait for lints unless a rule is set to `forbid`.
- Levels come from `charmi.toml` (`[lints]`), with `// fmt-allow: rule reason` comments as local exceptions,
  exactly as documented.
- User-defined rules (the plug-in mechanism the documentation describes) are loaded by the driver and receive
  the same two shapes.

## Rules

Every built-in rule in the documentation's tables, in its group.  The list and each rule's examples are in
`docs/`; a rule that the fixtures show firing where the documentation's wording says it should not (or the
reverse) is a question for the design owner, not a judgement call.
`unused-import` suppresses itself for an import that already has a resolution error.

Two rules beyond the documentation's tables, decided 2026-12-13, default level `warn`, on everywhere (std and
compiler included; each lands only with every existing finding in the repository fixed, no baseline):
- `magic-number` (syntactic): a numeric literal other than 0, 1, -1 and 2 in code, outside a named `const`'s
  whole initializer, an enum discriminant, an array length in a type, an attribute argument and test code.
  Help: name it with a `const`.  The exempt places are syntactic, stated in the rule's doc, never a file list.
- `duplicate-code` (syntactic, across the files of a package): runs of about 60 or more equal tokens, the same
  with identifiers and literals renamed, and blocks of 10 or more lines whose fingerprints overlap 80% or more;
  repetitive structure (single-expression match arms, literal table rows) is excluded by a syntactic rule.
  Help: extract the shared part.  `tools/` has the first version (`./x next lint`); this one replaces it.
- `silent-fallback` (syntactic, decided 2026-12-13, `warn`): outside test code, `??` whose fallback invents a
  typed id (`?? Id.MIN`, `?? &BlockId.MIN`) or gives a value for a lookup by an id's number
  (`xs.get(id.raw() as usize) ?? &0`, `?? &None`).  Such a lookup cannot miss; when it does the compiler is
  broken.  Help: `?? fatal_bug("...")`, `?? return Err(ctx.bug("..."))`, or a structure that cannot miss.
  `charmc2/tests/fallbacks.py` has the first version (`./x next lint`); this one replaces it.

Two more, decided 2026-12-13, `warn`, on everywhere, each with an automatic fix where one exists and no baseline
(`charmc2/tests/tables.py` is the first version, run by `./x next lint`; these rules replace it):
- `hand-written-variant-names` (syntactic): a tuple array or slice whose rows pair an enum variant with a string
  literal, in either order (two or more rows within three lines of each other; a call such as `f(.V, "x")` is not
  a row).  Help: derive the text with `std.meta.variant` (`text_of`, `from_text`; `@variant.rename("word")` on a
  variant that an outside format spells differently).  Fix: none (the enum gains the annotation by hand).
- `linear-table-search` (syntactic): a module-level or local fixed array of (key, value) pairs that a `for` loop
  walks to compare and return.  Help: use `static_map` (`std.collections.map.StaticMap`), which is sorted and
  binary-searched at compile time and refuses a repeated key.  A loop that only runs each row (test cases) is
  not a search.

Two more of the same terms, from a review of the back ends (2026-12-13); `charmc2/tests/patterns.py` has the
first version (`./x next lint`), which this replaces:
- `vacuous-test` (syntactic): a `return Ok()` of a `test` block itself (not of a function literal inside it),
  which ends the test as passed before it checked anything.  Help: `return testing.skip(why)` for a test that cannot run here, `Err(testing.fail(why))`
  for a value the test needs and did not get.
- `typed-variant-names` (syntactic): a `match` of two or more arms whose every arm maps a variant to a string of
  its own name (`.Abs64 => "Abs64"`).  Help: read the name from `E.variants` (`v.name` of the row whose `v.tag`
  is the value's `@tag_of`).  Fix: that loop.
- `size-truncate` (typed): `.truncate(u8|u16|u32)` of a size or an alignment (a value of a layout, an
  aggregate, a slot), which cuts a large one silently (an alignment of 4096 as a `u8` is 0).  The typed rule
  knows the receiver is a size or alignment from its source (a `Layout`, `SizeAlign`, `Aggregate` field, a
  parameter so named) and that it is not a constant.  Help: `u32.try_from(x) ?? return Err(ctx.bug(...))`, or
  a field wide enough.
- `eager-ok-or` (syntactic): `.ok_or(ctx.bug(..))` / `.ok_or(ctx.unimplemented(..))`: the argument runs even when the
  value is present, recording a reason that ends the job as failed.  Help: `value ?? return Err(ctx.bug(..))`.
  The first version is in `charmc2/tests/patterns.py`.
- `unimplemented-stub` (syntactic, with the `TODO.md` files of the directory and its ancestors): a
  `ctx.unimplemented("what")` outside a test whose `what` text is in none of them.  A deliberate stub is legal when
  its contract row names it.  Help: add the row (what is missing, owning slice), or implement the case.  The first
  version is in `charmc2/tests/patterns.py`.
- `test-only-module` (syntactic, across the files of a package; decided 2026-12-13): a module not named
  `*_test.charmi` (spec 7.6: a test module) that exports test machinery (a `pub fn` that uses `std.testing`
  or `std.bench` outside a test context) or that nothing imports, exports nothing and holds `test`,
  `bench` or `fuzz` blocks.  Help: rename it `NAME_test.charmi`, or make the machinery `pub(test)`.  The first
  version is `charmc2/tests/testonly.py` (`./x next lint`); this one replaces it.
- `forwarding-wrapper` (syntactic; slop review 2026-12-14): a private top-level function whose whole body calls one
  other free function with its own parameters in order (`fn text(a, b) []u8 { message_of(a, b) }`).  Help: call the
  target, or give it the wrapper's name.  Not flagged: public functions (an API name may differ), methods, a
  `comptime` parameter, a call through a path.  The first version is in `charmc2/tests/patterns.py`.
- `message-of-fmt` (syntactic; slop review 2026-12-14): `message_of(ALLOC, fmt(..).to_string(ALLOC))`, the allocator named
  twice around every diagnostic text.  Help: `formatted_message(ALLOC, fmt(..))`.  Fix: that rewrite.  The first
  version is in `charmc2/tests/patterns.py`.
- `restating-doc` (syntactic; slop review 2026-12-14): a one-line `///` above a `fn` whose words, minus `the`, `a`,
  `of`, ..., are all words of the function's name (`/// The body.` on `body`).  Help: say what the name does not
  (the form returned, when `None`, what a caller may rely on).  A doc starting with a backtick is a syntax form
  and is not flagged.  The first version is in `charmc2/tests/patterns.py`.
- `duplicate-import` (syntactic; slop review 2026-12-15): an `import` line repeated verbatim in the same file.
  Help: remove the duplicate import.  Fix: delete the repeated line.  The first version is in `charmc2/tests/patterns.py`.
- `api-test-name` (syntactic; test-move 2026-12-19): a `test` block of `driver/build/build_test.charmi` or
  `compile_test.charmi` whose name does not begin `FN: `, `FN` a top-level function of `build.charmi` (`compile.charmi`).
  Those files test their module's API; end-to-end tests of a feature go to a per-feature test file or `tests/run`.
  Help: move the test to the `driver/build/*_test.charmi` file of its feature.  The first version is in
  `charmc2/tests/patterns.py`.
- `bool-parameters` (syntactic, `lint/shape.charmi`; smell review of the previous compiler 2026-12-20, which had 22
  functions taking three or more): a function with three or more `bool` parameters.  Help: an enum per choice, or one
  struct of named options.  Precedent: clippy's `fn_params_excessive_bools` (same limit).
- `tuple-slot` (syntactic, `lint/shape.charmi`; same review): `t.2` or a later tuple part read by position.  Help: a
  struct with named fields, or `let (a, b, c) = t`.  A tuple spread in order into a call or a tuple literal
  (`f(x, t.0, t.1, t.2)`: a generic payload, whose parts have no names) is not a finding.
- `history-comment` (compiler convention, `charmc2/tests/patterns.py`; same review): a comment of charmc2/src that
  tells where the code came from ("the old compiler", "ported from", "formerly", "used to be", "the Python
  version").  Help: say what the code is and why; history is in version control.
- `no-verbatim-port` (across trees, `charmc2/tests/ports.py`; same review): a function of 100 or more tokens whose
  shingles (12 tokens, literals normalized, names kept) are 40% or more shared, both ways, with one function of
  the previous compiler.  Its fingerprints (sampled hashes, no source) are `charmc2/tests/ports.fingerprints.gz`,
  regenerated by `python3 charmc2/tests/ports.py --write`; the check uses them once charmc/ is gone.  Help: keep
  the behaviour, write it in charmc2's idiom.
- `file-too-long` (syntactic): warns above 1,000 lines and errors above 1,500 lines on hand-written `.charmi` files,
  suggesting splitting into modules or helpers and searching broadly for existing helpers before adding new ones.
  The first version is in `charmc2/tests/sizes.py`.
Add them to the documentation's rule tables with this lane.

`./x next lint` runs `charmc lint` (build/next/charmc) over charmc2/src and std/ and fails on any finding: until `charmi
lint` reads `[lints]`, the compiler's sources and std are held to zero by that command, not by a level.

### Smells of the previous compiler not yet a rule (review 2026-12-20)

Measured on charmc2/src; each needs fixes in directories other lanes own, or a level setting `charmi lint` does not
read yet, before it can land at zero:
- `string-dispatch`: an `if`/`else if` chain comparing one name with 3 or more string literals (`if name == "a" ..
  else if name == "b"`), where a `match` on the text or an enum parsed once belongs: 37 chains, 26 of them in
  `sema/body`, `sema/consteval`, `sema/tyexpr` (`sema/body/reflect.charmi`: 19 arms on `member`).
- `too-many-parameters` (more than 10): 9 functions, 6 in `driver/build`, 2 in `sema/body`.
- provenance comments ("as the installed compiler words them"): 116 comments; after the cut-over the installed
  compiler is charmc2 itself, so each says nothing.  To reword with the diagnostics owners.
- `too-long-fn`, `cognitive-complexity` (documented, docs/tooling.md): need `[fmt.limits]`, which `charmi lint` does
  not read; at the documented 60 lines about 70 functions of charmc2/src are longer.

## Acceptance

- The built-in lint suite (`tests/fmt_builtin` and the lint cases the test inventory lists) passes: findings and
  fixed outputs.
- Each rule has a fixture with a finding, a non-finding and its fix; applying all fixes to the repository's
  tree changes nothing (the tree is clean today).
- Lint time for the compiler's own sources on 16 cores under 1 s, and zero added time to `build`.

## Source checks of `charmc2/tests/` (decided 2026-12-19; the first versions, which these rules replace)

Each runs in `./x next lint`, reads the tree through tokens and bracket matching (`charmc2/tests/srckit.py`, `tools/charmi_tokens.py`)
and has in-memory detection tests (also `tests/unit/test_next_source_checks.py`).  A check whose "Waiting for the sema owner" list
below is not empty holds `sema/` to nothing yet: its real-tree test covers the rest of the tree, and `SEMA_CLEAN = True` in the check
(the one line to change once the list is empty) puts `sema/` under it.

- `exports-header` (`exports_header.py`, syntactic): a module's `// Exports` header lists exactly its `pub` items (no `pub(test)`),
  `Exports: nothing` when there are none; a module with `pub` items has a header.  `--fix` rewrites the list.
- `pub-doc` (`pub_doc.py`, syntactic): every `pub fn`, `pub const` and `pub var`, top level or member, has a `///` line directly above
  it (attribute and `// fmt-allow` lines may sit between).  Fields are described by their type's doc.
- `stub-rows-both-ways` (`stub_rows.py`): with `unimplemented-stub` (call needs a row), every row of a `## Deliberate stubs` section
  has a non-test `unimplemented("..")` call in its directory or below.
- `no-module-mutable-state` (`module_state.py`): no top-level `var` outside `base/` and `jobs/`.
- `no-catch-all` (`no_catch_all.py`): no `_ =>` or `else =>` arm in a `match` whose arms name variants of one `enum` or `union` declared in
  charmc2/src (a match over `Some`/`None`/`Ok`/`Err`, integers or text keeps it).  `--fix` spells the variants out where one enum is certain.
- `cli-flags-documented` (`cli_flags.py`): the flags `cli/args.charmi` accepts, the `HELP` text and the `## Flags` rows of `cli/TODO.md`
  are one set; every cache `Kind` is reached by `Reuse.entry(.Kind, ..)` or `say(.Kind, ..)` (so `--explain-cache` and `--verify-cache`
  cover it) or has a "no producer" row in `driver/cache/TODO.md`.
- `diag-codes-total` (`diag_codes.py`): `codes.tsv`, the `Code` enum, the `Row`s, `diag/explain.charmi` and `explain/*.md` agree.
  The coverage half (every code has a test that expects it and an emit site) is `COVERAGE_CLEAN = False`: the codes below wait for their checkers.

## Waiting for the sema owner

Findings the source checks of `charmc2/tests/` report in `sema/` (the selfhost lane owns it), `file: lines`.  Each check scans
all of charmc2/src; its real-tree test holds the rest of the tree to zero and covers `sema/` once its `SEMA_CLEAN` is set True.

### exports-header (`exports_header.py`; `--fix` rewrites a header): 342 in 123 files

- `sema/body/access.charmi`: 4
- `sema/body/assign.charmi`: 4
- `sema/body/block.charmi`: 3
- `sema/body/build_variant.charmi`: 3
- `sema/body/builtin_calls.charmi`: 3
- `sema/body/builtin_node.charmi`: 3
- `sema/body/call.charmi`: 3
- `sema/body/callee.charmi`: 3
- `sema/body/cast.charmi`: 3
- `sema/body/code_ops.charmi`: 3
- `sema/body/convert.charmi`: 3
- `sema/body/derived.charmi`: 3
- `sema/body/embedded.charmi`: 3
- `sema/body/expect.charmi`: 1
- `sema/body/family_call.charmi`: 3
- `sema/body/fixtures_test.charmi`: 1
- `sema/body/flow.charmi`: 3
- `sema/body/fold.charmi`: 3
- `sema/body/foreach.charmi`: 3
- `sema/body/fuzz.charmi`: 3
- `sema/body/generic_call.charmi`: 3
- `sema/body/generic_test.charmi`: 3
- `sema/body/host_call.charmi`: 3
- `sema/body/job.charmi`: 3
- `sema/body/literal.charmi`: 4
- `sema/body/literal_diag.charmi`: 3
- `sema/body/macro_body.charmi`: 3
- `sema/body/macro_call.charmi`: 3
- `sema/body/method.charmi`: 3
- `sema/body/modpath.charmi`: 3
- `sema/body/names.charmi`: 3
- `sema/body/place.charmi`: 4
- `sema/body/reflect.charmi`: 3
- `sema/body/reflect_rows.charmi`: 3
- `sema/body/region.charmi`: 3
- `sema/body/scalars.charmi`: 3
- `sema/body/str_literal.charmi`: 1
- `sema/body/template.charmi`: 4
- `sema/body/tuple_payload.charmi`: 3
- `sema/body/typevalue.charmi`: 3
- `sema/body/view.charmi`: 3
- `sema/body/words.charmi`: 4
- `sema/builtin/builtins.charmi`: 3
- `sema/builtin/items.charmi`: 3
- `sema/builtin/meta_types.charmi`: 4
- `sema/closure/identity.charmi`: 3
- `sema/closure/literal.charmi`: 3
- `sema/closure/uses.charmi`: 3
- `sema/closure/written.charmi`: 3
- `sema/consteval/annotations.charmi`: 3
- `sema/consteval/builtin_ops.charmi`: 3
- `sema/consteval/eval.charmi`: 3
- `sema/consteval/host.charmi`: 3
- `sema/consteval/reflect.charmi`: 3
- `sema/consteval/target_facts.charmi`: 4
- `sema/ctx/cx.charmi`: 4
- `sema/ctx/diag.charmi`: 3
- `sema/ctx/errors.charmi`: 3
- `sema/ctx/frames.charmi`: 3
- `sema/ctx/sources.charmi`: 3
- `sema/ctx/type_facts.charmi`: 3
- `sema/decl/attrs.charmi`: 3
- `sema/decl/fixtures_test.charmi`: 12
- `sema/decl/items.charmi`: 3
- `sema/decl/lifts.charmi`: 3
- `sema/decl/members.charmi`: 3
- `sema/decl/parts.charmi`: 3
- `sema/decl/provide.charmi`: 3
- `sema/decl/sig.charmi`: 3
- `sema/entry/main.charmi`: 3
- `sema/entry/start.charmi`: 4
- `sema/entry/tests.charmi`: 3
- `sema/errset/coerce.charmi`: 3
- `sema/errset/construct.charmi`: 4
- `sema/errset/shape.charmi`: 4
- `sema/generic/instance.charmi`: 4
- `sema/iface/satisfy.charmi`: 3
- `sema/lower/bench_test.charmi`: 3
- `sema/lower/equality.charmi`: 1
- `sema/lower/expr.charmi`: 3
- `sema/lower/inline.charmi`: 3
- `sema/lower/inline_kit.charmi`: 3
- `sema/lower/inline_num.charmi`: 3
- `sema/lower/order.charmi`: 3
- `sema/lower/pattern.charmi`: 3
- `sema/lower/read_tt_node_test.charmi`: 1
- `sema/lower/walk.charmi`: 3
- `sema/macro/expand.charmi`: 3
- `sema/macro/fragment.charmi`: 3
- `sema/macro/meta.charmi`: 3
- `sema/macro/node_ops.charmi`: 4
- `sema/macro/nodes.charmi`: 4
- `sema/macro/provide.charmi`: 3
- `sema/pattern/awaiting.charmi`: 3
- `sema/pattern/check.charmi`: 3
- `sema/pattern/deconstruct.charmi`: 3
- `sema/pattern/errset.charmi`: 3
- `sema/pattern/site.charmi`: 3
- `sema/pattern/usefulness.charmi`: 3
- `sema/queries/checked.charmi`: 3
- `sema/queries/cycles.charmi`: 3
- `sema/queries/error_set.charmi`: 3
- `sema/queries/facts.charmi`: 3
- `sema/queries/host.charmi`: 3
- `sema/queries/items.charmi`: 3
- `sema/queries/kit_test.charmi`: 3
- `sema/queries/member.charmi`: 3
- `sema/queries/module_items.charmi`: 3
- `sema/queries/signature.charmi`: 3
- `sema/query/bench.charmi`: 1
- `sema/query/stress_test.charmi`: 1
- `sema/query/toy.charmi`: 1
- `sema/resolve/lookup.charmi`: 3
- `sema/resolve/near.charmi`: 3
- `sema/tt/node.charmi`: 3
- `sema/tyexpr/calls.charmi`: 3
- `sema/tyexpr/declared.charmi`: 3
- `sema/tyexpr/names.charmi`: 3
- `sema/tyexpr/site.charmi`: 3
- `sema/tyexpr/walk.charmi`: 3
- `sema/wire/body.charmi`: 3
- `sema/wire/fixtures_test.charmi`: 3
- `sema/wire/meta_eval.charmi`: 3

### pub-doc: 282 in 72 files

- `sema/body/block.charmi`: 188
- `sema/body/call.charmi`: 332
- `sema/body/callee.charmi`: 829, 944
- `sema/body/cast.charmi`: 262
- `sema/body/code_ops.charmi`: 419
- `sema/body/embedded.charmi`: 126, 194
- `sema/body/expect.charmi`: 13
- `sema/body/flow.charmi`: 384, 419, 424, 446, 571, 585
- `sema/body/foreach.charmi`: 107, 476, 489
- `sema/body/generic_call.charmi`: 739, 758
- `sema/body/literal.charmi`: 427
- `sema/body/method.charmi`: 344
- `sema/body/names.charmi`: 189, 274
- `sema/body/opsets.charmi`: 49
- `sema/body/place.charmi`: 300, 397, 886, 1041
- `sema/body/reflect.charmi`: 368
- `sema/body/scalars.charmi`: 89
- `sema/builtin/attributes.charmi`: 150
- `sema/builtin/builtins.charmi`: 204
- `sema/builtin/index.charmi`: 85, 87
- `sema/builtin/items.charmi`: 219
- `sema/builtin/method_rows.charmi`: 37
- `sema/closure/written.charmi`: 49
- `sema/consteval/annotations.charmi`: 79
- `sema/consteval/meta_text.charmi`: 189
- `sema/ctx/diag.charmi`: 26
- `sema/ctx/errors.charmi`: 43, 54, 71, 90, 106, 117, 135, 163, 210, 217, 223, 231
- `sema/ctx/frames.charmi`: 175, 181
- `sema/ctx/regions.charmi`: 27, 32, 50, 96, 112, 132, 137, 148, 155
- `sema/ctx/type_facts.charmi`: 45
- `sema/decl/attrs.charmi`: 236
- `sema/decl/fixtures_test.charmi`: 231
- `sema/entry/start.charmi`: 81
- `sema/iface/satisfy.charmi`: 273
- `sema/lower/exit.charmi`: 96
- `sema/lower/expr.charmi`: 575
- `sema/lower/inline.charmi`: 190, 198
- `sema/macro/expand.charmi`: 211
- `sema/macro/fragment.charmi`: 261
- `sema/macro/meta.charmi`: 241, 370
- `sema/macro/meta_test.charmi`: 60, 76, 93, 103, 107, 111
- `sema/macro/nodes.charmi`: 93, 326
- `sema/pattern/compile.charmi`: 126, 133
- `sema/pattern/usefulness_test.charmi`: 48
- `sema/queries/body.charmi`: 61, 62, 63, 64, 70, 81
- `sema/queries/checked.charmi`: 192, 193, 194, 195, 201, 205, 209, 213
- `sema/queries/const_value.charmi`: 53, 88, 93, 139, 140, 141, 142, 148, 155, 159, 165
- `sema/queries/embed_files.charmi`: 18, 19, 20, 21, 27
- `sema/queries/entry.charmi`: 54, 55, 56, 57, 63
- `sema/queries/error_set.charmi`: 127, 128, 129, 130, 136, 140, 155, 159
- `sema/queries/expansion.charmi`: 43, 45, 75, 76, 77, 78, 84, 94, 104, 119
- `sema/queries/instance.charmi`: 44, 45, 46, 47, 53, 61, 69, 76
- `sema/queries/item_body.charmi`: 30, 31, 32, 33, 35
- `sema/queries/item_head.charmi`: 31, 32, 33, 34, 40
- `sema/queries/key.charmi`: 44, 51, 71, 73, 95, 100
- `sema/queries/key_codec.charmi`: 30, 37
- `sema/queries/layout_of.charmi`: 30, 31, 32, 33, 39, 56
- `sema/queries/lookup.charmi`: 33, 35, 78, 79, 80, 81, 87, 91
- `sema/queries/member.charmi`: 43, 48, 118, 119, 120, 121, 127, 143
- `sema/queries/module_items.charmi`: 66, 67, 68, 69, 75, 79, 83, 87
- `sema/queries/satisfies.charmi`: 35, 37, 87, 88, 89, 90, 96, 100
- `sema/queries/settings.charmi`: 19, 20, 21, 22, 28
- `sema/queries/signature.charmi`: 208, 209, 210, 211, 217, 223, 227, 231
- `sema/queries/type_of_decl.charmi`: 122, 123, 124, 125, 131, 165, 194
- `sema/query/bench.charmi`: 48, 49, 50, 51, 57
- `sema/query/saved.charmi`: 170, 171
- `sema/query/stress_test.charmi`: 33, 40
- `sema/query/toy.charmi`: 44, 46, 91, 108, 170, 171, 218, 225, 242, 243, 244, 245, 247, 264, 272, 273, 274, 275, 281, 285, 311, 317, 324, 362, 363, 364, 365, 371, 377, 411, 421, 422, 423, 424, 430, 439, 476, 484, 495, 516, 638, 810
- `sema/resolve/kit_test.charmi`: 300, 340
- `sema/tyexpr/site.charmi`: 121, 135
- `sema/tyexpr/walk.charmi`: 566
- `sema/wire/body.charmi`: 255

### stub-rows-both-ways: 16 in 4 files

- `sema/body/TODO.md`: 345, 349, 370, 388, 389, 401, 407, 408, 409, 421, 423, 424, 425
- `sema/decl/TODO.md`: 56
- `sema/macro/TODO.md`: 99
- `sema/pattern/TODO.md`: 67

### no-catch-all (`no_catch_all.py`; whole tree, not held: spelling every variant out grows files past the size limit and repeats long patterns, which the clone lint refuses, so each site needs its own helper or split): 669 in 227 files

- `analysis/borrow/check.charmi`: 377, 499, 817
- `analysis/borrow/holds.charmi`: 414, 513, 806, 955
- `analysis/borrow/loans.charmi`: 391
- `analysis/callgraph/stack.charmi`: 620
- `analysis/linearity/tracked.charmi`: 307, 472
- `analysis/ranges/eval.charmi`: 27
- `analysis/ranges/fact.charmi`: 201, 211
- `analysis/ranges/generated_test.charmi`: 236, 258, 291, 305
- `analysis/ranges/prove.charmi`: 154, 134
- `analysis/ranges/refine.charmi`: 119, 139
- `analysis/ranges/summary.charmi`: 338, 350
- `analysis/ranges/terms.charmi`: 576, 868, 929, 1144, 1208, 1248, 1275
- `analysis/ranges/transfer.charmi`: 353, 654
- `backend/crossrun/runs_test.charmi`: 479, 547, 615, 625, 953
- `backend/dwarf/read_test.charmi`: 101
- `backend/lir/lower_const.charmi`: 145, 204
- `backend/lir/lower_intrinsic.charmi`: 323, 357, 384, 412, 445, 459, 535, 554, 648
- `backend/lir/lower_mem.charmi`: 196, 211, 267, 480
- `backend/lir/lower_ops.charmi`: 146, 285, 304, 512, 510, 605, 641, 663, 690, 722
- `backend/lir/lower_system.charmi`: 88
- `backend/lir/lower_vec.charmi`: 335
- `backend/lir/lower_wide.charmi`: 137, 154, 356, 470, 733
- `backend/llvm/bc/consts.charmi`: 83
- `backend/llvm/bc/function.charmi`: 59, 249, 292, 325, 370, 404, 419, 450
- `backend/llvm/ir/builder.charmi`: 170, 343, 378, 398, 427, 432, 578, 592
- `backend/llvm/ir/module.charmi`: 340, 412
- `backend/llvm/lower/arith.charmi`: 53, 89, 131, 149, 293, 305, 476
- `backend/llvm/lower/calls.charmi`: 51, 93, 110, 137, 174
- `backend/llvm/lower/consts.charmi`: 101
- `backend/llvm/lower/func.charmi`: 276
- `backend/llvm/lower/inst.charmi`: 141, 246, 330
- `backend/llvm/lower/intrinsics.charmi`: 207, 383, 402, 433, 458, 657
- `backend/llvm/lower/place.charmi`: 123, 213, 244
- `backend/llvm/lower/sig.charmi`: 159
- `backend/llvm/lower/startup.charmi`: 92
- `backend/llvm/lower/state.charmi`: 361
- `backend/llvm/lower/system.charmi`: 101
- `backend/llvm/lower/vector.charmi`: 96
- `backend/llvm/lower/views.charmi`: 242
- `backend/native/alloc.charmi`: 458
- `backend/native/expand.charmi`: 103, 250, 396, 477
- `backend/native/toy.charmi`: 233, 618, 630
- `backend/native/toyrun_test.charmi`: 464, 535
- `backend/x86_64/constrain.charmi`: 94
- `backend/x86_64/lower.charmi`: 84
- `backend/x86_64/run_test.charmi`: 69
- `cir/builtin.charmi`: 150, 163
- `cir/check.charmi`: 324, 348, 344, 413, 583, 781
- `cir/func.charmi`: 831, 861, 1480
- `cir/oblige.charmi`: 68, 84, 98
- `cir/parse.charmi`: 143, 951, 1003, 1107
- `cir/program.charmi`: 267
- `cir/types.charmi`: 355
- `cir/typing.charmi`: 34, 46, 82
- `cir/verify.charmi`: 724
- `cli/args.charmi`: 435, 443
- `diag/explain.charmi`: 27
- `driver/build/callgraph.charmi`: 337
- `driver/build/memo.charmi`: 282
- `driver/build/object.charmi`: 303, 791
- `driver/build/operators.charmi`: 54
- `driver/session/attribute.charmi`: 539
- `driver/session/embedscan.charmi`: 65
- `fmt/build.charmi`: 921, 945
- `fmt/decls.charmi`: 122, 155
- `fmt/exprs.charmi`: 67, 90, 248, 407
- `fmt/imports.charmi`: 85, 133
- `fmt/kinds.charmi`: 120, 130
- `fmt/layout.charmi`: 266, 285
- `fmt/lists.charmi`: 229, 251
- `index/items.charmi`: 71, 106, 243, 274, 330
- `index/walk.charmi`: 561, 556, 707, 974
- `interp/arith.charmi`: 96, 103, 111, 168, 179, 193, 206, 221, 233, 242
- `interp/calls.charmi`: 151
- `interp/decode.charmi`: 117, 257, 354, 400, 429, 573, 704, 801
- `interp/freeze.charmi`: 470
- `interp/intrinsic.charmi`: 213, 431
- `interp/number.charmi`: 67, 94, 173, 216, 231
- `interp/repr.charmi`: 425, 447, 455, 462
- `interp/trap.charmi`: 296
- `project/lockcheck.charmi`: 71, 164
- `project/read_build.charmi`: 85, 369
- `project/read_deps.charmi`: 502
- `project/read_package.charmi`: 173
- `project/resolve.charmi`: 570
- `sema/body/access.charmi`: 220, 235, 281, 357, 495, 624
- `sema/body/annotations.charmi`: 419
- `sema/body/assign.charmi`: 162, 177
- `sema/body/block.charmi`: 181, 198, 212, 502
- `sema/body/builtin_calls.charmi`: 129
- `sema/body/builtin_enums.charmi`: 63, 106, 113
- `sema/body/builtin_memory.charmi`: 164, 172, 180, 187, 195
- `sema/body/builtin_words.charmi`: 193
- `sema/body/builtins.charmi`: 211, 540, 645, 653, 661, 670, 788, 825
- `sema/body/call.charmi`: 102, 130
- `sema/body/callee.charmi`: 365, 804, 814
- `sema/body/cast.charmi`: 329
- `sema/body/closure_args.charmi`: 102, 153
- `sema/body/code_ops.charmi`: 54, 284, 279
- `sema/body/convert.charmi`: 434, 564, 826
- `sema/body/defers.charmi`: 96, 119, 187, 475, 534
- `sema/body/dispatch.charmi`: 169, 182, 280, 313
- `sema/body/early.charmi`: 60, 70
- `sema/body/embedded_dir.charmi`: 194, 259, 300
- `sema/body/empty_value.charmi`: 50, 75, 134
- `sema/body/equality.charmi`: 34, 72
- `sema/body/family_call.charmi`: 139, 148
- `sema/body/fixtures_test.charmi`: 144
- `sema/body/flow.charmi`: 117, 172, 243, 565, 596
- `sema/body/fold.charmi`: 125, 170
- `sema/body/foreach.charmi`: 198, 680
- `sema/body/generic_args.charmi`: 108, 140, 170, 211
- `sema/body/generic_call.charmi`: 382, 459, 715, 1300
- `sema/body/host_call.charmi`: 199, 223
- `sema/body/literal.charmi`: 246, 493, 596, 667, 799, 912
- `sema/body/macro_call.charmi`: 268
- `sema/body/method.charmi`: 374, 371, 627, 644, 738
- `sema/body/operand.charmi`: 58, 99
- `sema/body/ops.charmi`: 150, 195, 237, 242, 253, 380, 391, 528, 539, 545, 881
- `sema/body/opsets.charmi`: 116, 186
- `sema/body/place.charmi`: 265, 362, 418, 469, 537, 581, 623, 826, 950, 1028, 1089, 1103
- `sema/body/quoted.charmi`: 206, 229, 356, 377
- `sema/body/reflect.charmi`: 184, 384, 401, 620, 655, 805
- `sema/body/reflect_rows.charmi`: 126, 177, 276, 270
- `sema/body/region.charmi`: 85, 189, 348, 501, 513, 764, 915, 943, 1042
- `sema/body/scalars.charmi`: 110, 122, 217
- `sema/body/spawn.charmi`: 63, 365, 403, 427, 451, 467
- `sema/body/str_literal.charmi`: 60
- `sema/body/template.charmi`: 240
- `sema/body/typevalue.charmi`: 116, 260, 363
- `sema/body/vector_args.charmi`: 185
- `sema/body/view.charmi`: 85, 160
- `sema/body/words.charmi`: 60
- `sema/closure/identity.charmi`: 238
- `sema/closure/written.charmi`: 268
- `sema/consteval/annotations.charmi`: 234, 272
- `sema/consteval/build_facts.charmi`: 49
- `sema/consteval/frozen.charmi`: 47, 44
- `sema/consteval/host.charmi`: 606
- `sema/consteval/meta_text.charmi`: 77, 133, 121, 246, 314, 325
- `sema/consteval/reach.charmi`: 297
- `sema/consteval/reflect.charmi`: 151, 202, 269, 258, 266, 284, 342, 417, 455, 447
- `sema/consteval/target_facts.charmi`: 91
- `sema/ctx/cx.charmi`: 527
- `sema/ctx/cx_test.charmi`: 69
- `sema/ctx/diag.charmi`: 71
- `sema/decl/attr_texts.charmi`: 89, 100
- `sema/decl/attrs.charmi`: 609, 727, 843
- `sema/decl/bench_test.charmi`: 131
- `sema/decl/distinct.charmi`: 306, 340
- `sema/decl/fixtures_test.charmi`: 180
- `sema/decl/members.charmi`: 136, 178, 347, 359, 403
- `sema/decl/sig.charmi`: 496, 649, 757
- `sema/decl/test_fixture.charmi`: 43
- `sema/decl/typedecl.charmi`: 637
- `sema/entry/check.charmi`: 129, 138, 149, 203
- `sema/entry/main.charmi`: 169, 189, 276
- `sema/entry/start.charmi`: 425
- `sema/errset/construct.charmi`: 142
- `sema/errset/or_else.charmi`: 271, 323, 363, 433, 457, 532, 560, 568, 574, 579, 583, 689
- `sema/errset/propagate.charmi`: 67
- `sema/generic/infer.charmi`: 130, 208
- `sema/iface/satisfy.charmi`: 97, 168, 336, 350
- `sema/iface/slots.charmi`: 136
- `sema/lower/call.charmi`: 118, 233
- `sema/lower/control.charmi`: 153
- `sema/lower/equality.charmi`: 49, 223, 221
- `sema/lower/exit.charmi`: 119
- `sema/lower/expr.charmi`: 121, 137, 248, 397, 420
- `sema/lower/inline.charmi`: 115, 203
- `sema/lower/inline_seq.charmi`: 58
- `sema/lower/order.charmi`: 273
- `sema/lower/pattern.charmi`: 371
- `sema/lower/walk.charmi`: 139, 168, 182, 206, 259, 280, 299, 324, 356
- `sema/macro/args.charmi`: 142
- `sema/macro/items.charmi`: 311, 338, 503, 557, 644
- `sema/macro/meta.charmi`: 160, 312, 411
- `sema/macro/node_ops.charmi`: 193, 394, 541
- `sema/macro/nodes.charmi`: 138, 180, 247, 270, 298
- `sema/macro/shape.charmi`: 132
- `sema/macro/splice.charmi`: 91, 139, 137, 225, 251
- `sema/macro/values.charmi`: 60
- `sema/pattern/check.charmi`: 196, 230, 308, 359, 594, 685, 736, 844, 841, 863, 1040
- `sema/pattern/compile.charmi`: 81, 78, 325, 317, 503
- `sema/pattern/deconstruct.charmi`: 63, 96, 147, 157, 167, 240, 252, 327, 335
- `sema/pattern/errset.charmi`: 58, 196, 218, 271, 298
- `sema/pattern/known.charmi`: 285
- `sema/pattern/site.charmi`: 121, 231, 770, 898
- `sema/pattern/usefulness.charmi`: 314, 554
- `sema/queries/cycles.charmi`: 113
- `sema/queries/facts.charmi`: 297, 306
- `sema/queries/infinite.charmi`: 114, 124
- `sema/queries/signature.charmi`: 164, 202, 200
- `sema/resolve/member.charmi`: 103, 131, 168, 175, 244, 313, 346, 466, 479, 513, 521
- `sema/resolve/path.charmi`: 132, 194
- `sema/tt/build.charmi`: 390, 419, 492, 521
- `sema/tt/dump.charmi`: 418, 444, 593, 645
- `sema/tt/facts.charmi`: 367, 389, 412
- `sema/tt/tree.charmi`: 781, 814, 865, 889, 968, 1008, 1052, 1074
- `sema/tyexpr/calls.charmi`: 199, 296, 316, 379, 465
- `sema/tyexpr/captures.charmi`: 207
- `sema/tyexpr/declared.charmi`: 84
- `sema/tyexpr/names.charmi`: 381, 403, 419, 499, 615
- `sema/tyexpr/stand_in_test.charmi`: 515
- `sema/tyexpr/walk.charmi`: 269, 488, 523
- `sema/wire/body.charmi`: 108
- `sema/wire/fixtures_test.charmi`: 121
- `source/anchor.charmi`: 59, 63, 67
- `source/embedwalk.charmi`: 545
- `syntax/braces.charmi`: 100, 158, 247
- `syntax/control.charmi`: 148
- `syntax/decl.charmi`: 117, 304, 616
- `syntax/expr.charmi`: 82, 127, 145, 323, 375, 553, 727
- `syntax/hash.charmi`: 89, 105, 117, 162, 171
- `syntax/list.charmi`: 70
- `syntax/parser.charmi`: 181, 197
- `syntax/pattern.charmi`: 63, 80, 120
- `syntax/stmt.charmi`: 87, 196
- `syntax/token.charmi`: 299
- `syntax/types.charmi`: 33
- `syntax/view.charmi`: 522, 647, 677, 812
- `types/classify.charmi`: 624
- `types/display.charmi`: 450
- `types/layout.charmi`: 672
- `types/parts.charmi`: 86
- `types/pool.charmi`: 280, 466, 541, 552, 560
- `types/text.charmi`: 707, 815

### diag-codes-total coverage (`diag_codes.py`; whole tree, `COVERAGE_CLEAN`): codes with no test that expects them or no emit site

- S0102 bench-needs-one-measure: no test expects it
- S0102 bench-needs-one-measure: no emit site
- S0104 misplaced-annotation: no test expects it
- S0104 misplaced-annotation: no emit site
- S0105 misplaced-modifier: no test expects it
- S0105 misplaced-modifier: no emit site
- S0202 foreign-syntax: no test expects it
- S0202 foreign-syntax: no emit site
- S0301 invalid-distinct-option: no test expects it
- S0302 fn-type-parameter-names: no test expects it
- S0302 fn-type-parameter-names: no emit site
- S0303 invalid-unit-syntax: no test expects it
- S0303 invalid-unit-syntax: no emit site
- N0006 expected-value: no emit site
- N0007 module-not-a-value: no test expects it
- N0009 shadowed-import-alias: no emit site
- N0202 package-path-mismatch: no test expects it
- N0203 conflicting-import: no test expects it
- N0204 ambiguous-import: no test expects it
- N0205 shadowed-module: no test expects it
- N0206 case-only-name-difference: no test expects it
- T0008 branch-types-differ: no test expects it
- T0008 branch-types-differ: no emit site
- T0009 missing-value: no test expects it
- T0010 integer-type-expected: no test expects it
- T0011 constant-integer-expected: no test expects it
- T0012 index-not-usize: no test expects it
- T0012 index-not-usize: no emit site
- T0013 operand-types-differ: no test expects it
- T0013 operand-types-differ: no emit site
- T0108 variant-not-called: no test expects it
- T0108 variant-not-called: no emit site
- T0109 callback-type-mismatch: no test expects it
- T0109 callback-type-mismatch: no emit site
- T0110 not-a-function-value: no test expects it
- T0110 not-a-function-value: no emit site
- T0111 invalid-variadic-argument: no test expects it
- T0111 invalid-variadic-argument: no emit site
- T0206 pattern-type-mismatch: no test expects it
- T0206 pattern-type-mismatch: no emit site
- T0302 member-not-in-interface: no emit site
- T0304 type-argument-not-free: no emit site
- T0305 dyn-from-wrong-value: no test expects it
- T0305 dyn-from-wrong-value: no emit site
- T0306 invalid-comptime-parameter-type: no test expects it
- T0306 invalid-comptime-parameter-type: no emit site
- T0406 unknown-literal-suffix: no test expects it
- T0406 unknown-literal-suffix: no emit site
- T0503 invalid-field-type: no emit site
- T0507 const-of-shared-mutable: no emit site
- T0603 packed-field-reference: no emit site
- T0708 std-only-annotation: no test expects it
- T0709 intrinsic-signature-mismatch: no test expects it
- T0709 intrinsic-signature-mismatch: no emit site
- T0810 select-closed-arm-spins: no test expects it
- T0811 not-iterable: no test expects it
- T0811 not-iterable: no emit site
- T0812 break-value-in-while-or-for: no test expects it
- T0906 error-type-mismatch: no test expects it
- T0906 error-type-mismatch: no emit site
- T0907 error-set-misplaced: no test expects it
- T0908 must-use-value-dropped: no emit site
- T0909 option-chain-will-short-circuit: no test expects it
- T0909 option-chain-will-short-circuit: no emit site
- T1002 vector-mask-as-condition: no emit site
- T1003 logic-on-vector-mask: no emit site
- T1004 for-or-match-over-vector: no emit site
- T1006 missing-target-feature: no emit site
- T1008 vector-type-mismatch: no test expects it
- T1008 vector-type-mismatch: no emit site
- T1009 vector-lane-address: no emit site
- T1105 invalid-unit: no test expects it
- L0005 test-drops-linear-payload: no emit site
- L0103 foreign-destructure: no emit site
- L0107 repeat-not-copyable: no test expects it
- L0107 repeat-not-copyable: no emit site
- L0203 redundant-release: no test expects it
- L0204 defer-never-runs: no test expects it
- C0006 user-compile-warning: no test expects it
- C0007 comptime-only-at-runtime: no test expects it
- C0008 comptime-block-has-value: no test expects it
- C0008 comptime-block-has-value: no emit site
- C0009 in-comptime-always-true: no emit site
- C0104 reflection-argument-mismatch: no test expects it
- C0104 reflection-argument-mismatch: no emit site
- C0202 embed-too-large: no test expects it
- C0202 embed-too-large: no emit site
- M0005 brace-macro-in-comptime: no test expects it
- M0005 brace-macro-in-comptime: no emit site
- F0002 unsafe-not-allowed-here: no test expects it
- F0002 unsafe-not-allowed-here: no emit site
- F0003 missing-safety-comment: no test expects it
- F0003 missing-safety-comment: no emit site
- F0004 audited-not-allowed: no test expects it
- F0004 audited-not-allowed: no emit site
- F0101 c-header-parse-failed: no test expects it
- F0101 c-header-parse-failed: no emit site
- F0102 vector-in-c-signature: no emit site
- F0103 c-header-fact-unknown: no test expects it
- F0103 c-header-fact-unknown: no emit site
- F0104 c-malloc-unavailable: no test expects it
- F0104 c-malloc-unavailable: no emit site
- F0105 conflicting-extern-declarations: no emit site
- F0106 not-ffi-safe: no test expects it
- F0106 not-ffi-safe: no emit site
- F0203 unknown-target: no test expects it
- F0204 std-unsupported-target: no test expects it
- F0205 seal-policy-underivable: no test expects it
- F0205 seal-policy-underivable: no emit site
- K0001 invalid-manifest: no emit site
- K0002 invalid-feature: no test expects it
- K0002 invalid-feature: no emit site
- K0003 invalid-build-option: no test expects it
- K0003 invalid-build-option: no emit site
- K0004 invalid-build-section: no test expects it
- K0004 invalid-build-section: no emit site
- K0005 package-id-mismatch: no test expects it
- K0005 package-id-mismatch: no emit site
- K0006 several-programs: no test expects it
- K0006 several-programs: no emit site
- K0007 unknown-program: no test expects it
- K0007 unknown-program: no emit site
- K0101 dependency-resolution-failed: no test expects it
- K0101 dependency-resolution-failed: no emit site
- K0102 two-major-versions: no test expects it
- K0102 two-major-versions: no emit site
- K0103 no-matching-tag: no test expects it
- K0103 no-matching-tag: no emit site
- K0104 prerelease-conflict: no test expects it
- K0104 prerelease-conflict: no emit site
- K0105 private-host-dependency: no test expects it
- K0105 private-host-dependency: no emit site
- K0106 branch-dependency: no test expects it
- K0106 branch-dependency: no emit site
- K0107 unused-optional-dependency: no test expects it
- K0107 unused-optional-dependency: no emit site
- K0201 lockfile-or-cache-invalid: no test expects it
- K0201 lockfile-or-cache-invalid: no emit site
- K0202 lockfile-out-of-date: no test expects it
- K0202 lockfile-out-of-date: no emit site
- K0203 generator-failed: no test expects it
- K0203 generator-failed: no emit site
- K0204 moved-tag: no test expects it
- K0204 moved-tag: no emit site
- K0205 invalid-build-artifact: no emit site
- K0206 build-step-failed: no test expects it
- K0206 build-step-failed: no emit site
- K0207 fetch-failed: no test expects it
- K0207 fetch-failed: no emit site
- K0301 cannot-read-input: no emit site
- K0302 cannot-write-output: no test expects it
- K0302 cannot-write-output: no emit site
- K0303 missing-host-tool: no test expects it
- K0303 missing-host-tool: no emit site
- X0001 fuzz-type-not-generable: no emit site
- X0002 invalid-test-signature: no emit site
- X0003 linear-test-error: no emit site
- X0101 fmt-plugin-forbid: no test expects it
- X0101 fmt-plugin-forbid: no emit site
- X0102 fmt-plugin-lint: no emit site
- X0103 file-too-long: no test expects it
- X0103 file-too-long: no emit site
- X0104 lint-config: no emit site
- X0201 doc-link-unresolved: no test expects it
- X0201 doc-link-unresolved: no emit site
- X0202 doc-code-block-unclosed: no test expects it
- X0202 doc-code-block-unclosed: no emit site
- I0001 internal-error: no emit site
