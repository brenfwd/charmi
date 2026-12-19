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
- `file-too-long` (syntactic): warns above 1,000 lines and errors above 1,500 lines on hand-written `.charmi` files,
  suggesting splitting into modules or helpers and searching broadly for existing helpers before adding new ones.
  The first version is in `charmc2/tests/sizes.py`.
Add them to the documentation's rule tables with this lane.

## Acceptance

- The built-in lint suite (`tests/fmt_builtin` and the lint cases the test inventory lists) passes: findings and
  fixed outputs.
- Each rule has a fixture with a finding, a non-finding and its fix; applying all fixes to the repository's
  tree changes nothing (the tree is clean today).
- Lint time for the compiler's own sources on 16 cores under 1 s, and zero added time to `build`.
