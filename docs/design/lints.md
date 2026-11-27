# Lints and fmt plugins

Code: `charmc/src/fmt/builtin.charmi` (built-in rules), `std.syntax` (plugin API),
`tools/lint-plugin/rules.charmi`, `tools/style_lint.py`.

## The rule

- **Style is enforced by lints, never by documents alone.**  Rules are reported by `charmc fmt`, `charmc check`
  (`X0102`, `X0101` for a forbid) and the language server, with the same findings.
- **Built-in rules** are grouped as in clippy: `correctness`, `style` and `complexity` are on by default in every package
  (a directory with a `charmi.toml`), each a warning; `pedantic` and `restriction` are opt-in (`[fmt] groups = [..]`).
  A group name works where a rule name does in `[fmt.rules]`; a rule's own setting wins.  Code outside a package is not
  linted, so a probe is never noisy.
- **Every rule ships a fix** (`charmc fmt --fix`, the editor's quick fix) unless the fix needs a person's decision (a
  name, a doc comment, a split, an owner); then `help` says what to write.  `too-long-fn` and `cognitive-complexity`
  have none: a split is the author's design, and any mechanical one (an extracted block with its captures as
  parameters) would be the unreadable helper the rule is against.  A rule matches only shapes whose fix keeps
  the meaning and is idempotent.  A fix whose replaced span holds a comment the replacement does not repeat is
  reported without the fix.
- **Built-in rules read the syntax tree only**, so `fmt` and `check` agree and the rules run without sema.
  `charmc check` runs them also on a program with errors, with the config of the entry file's own package.
- **fmt plugins** are Charmi modules holding `pub const rules = [Rule { ... }]` of `std.syntax.Rule`: a matcher
  (`.Call("std.heap.page")`, `.Method("unwrap")`, `.Literal(.Null)`, `.Import(..)`, `.Fn(NAME)`), narrowing fields and
  an action: `.Lint` (a warning), `.Forbid` (an error: `fmt` and `fmt --check` exit 1) or `.Rewrite` (a template: `$0`
  the match, `$1`..`$9` arguments, `$args`, `$recv`).  charmc reads `rules` as constant data; a field that is computed is
  an error naming it.  A rule may add `where: fn(...)`; only plugins using it are built (cached by the build cache) and
  run as a child process over a versioned `std.syntax` tree.
- Plugin matching is one syntactic, import-aware walk: `heap.page()` under `import std.heap` matches `std.heap.page`.
  In `charmc check` and the editor, sema's facts (each expression's type, each call's callee) decide `.Call`,
  `.MethodOn` and `.MatchOn` where they speak; `charmc fmt` stays syntactic, since it must work on code that does
  not compile.
- **Configuration** is `[fmt] plugins = [..]` and `[fmt.rules] NAME = "allow" | "lint" | "forbid"`, overriding the
  rule's own action; `[fmt.limits] fn-lines = N, cognitive-complexity = N` set the ceilings of the two size rules
  (60 and 25 by default).  A size rule's `// fmt-allow: RULE REASON` needs the reason: without one it
  silences nothing.  **Suppression** is `// fmt-allow: NAME` at the end of the line or alone above it (above an item,
  for all of it); an unknown name is a warning.
- Rewrites apply outermost first on the original text, then the formatter runs; a rewrite that does not parse is an
  error naming the rule.  `charmc fmt --rule FILE` and `./x fmt-try` run one file's rules one-shot.
- **The std and charmc style rules** split by what a rule can see: rules a function's own declaration decides are
  plugin rules (`tools/lint-plugin/rules.charmi`); the rest are `tools/style_lint.py` on the formatted source.
  `./x style-lint` reports both.  Existing offenders are a temporary baseline; a fixed row fails until deleted, and
  permanent exceptions are allow rows with reasons.  The two size rules (built-in, run by `./x style-lint` over std
  and charmc/src) are a ratchet on the measure: a baseline row holds the function's lines or score, a function
  that grows past its row is a new finding, and one that shrank must lower its row (`./x style-lint --update`).

## Why

- **Constant data, not a comptime evaluator or a compiled plugin.**  Constant data is sandboxed (no I/O, no loops),
  deterministic, cached by content and has no wasm stack risk, without the cost per node of a comptime evaluator over a
  reflected AST, and needs no AST serialization format.  Arbitrary predicates are the compiled child-process path's
  strength, so only plugins that use one pay for it.
- **`std.syntax` is stable; charmc's `ast` is never exposed.**  clippy and dylint compile lints against rustc's unstable
  internal AST, a build per toolchain.
- **Per-rule fixes**: clippy's model (groups, `--fix`), with every finding fixable from the editor.
- **Plugin rules and the script split** because matchers see one match at a time and no matcher sees an enum variant,
  a binding, a name prefix, a type's other methods or another function's body.  New matchers were not added, since a
  plugin naming a matcher an older charmc does not know fails to load under every cached compiler until the next one
  is built.
- **Compared**: clang-tidy matchers are composable C++ combinators compiled into the tool; ours are the same shape as
  data.  ESLint rules are visitors with `fix` callbacks and `eslint-disable` comments; the `rewrite` template covers the
  common fix without code.  semgrep's `fix:` template is the same idea.  Go's `go vet` has a fixed set and no groups;
  Zig has no lints beyond `zig fmt`.
- **A fix never drops a comment**, and `undocumented-unsafe-deref` (restriction) inserts a `// SAFETY: TODO(owner)`
  comment rather than making the function `unsafe fn`, which changes every caller and is the author's call.  It is
  opt-in because std's FFI wrappers predate the convention.

## Alternatives rejected

- **A plugin as a comptime evaluator over a reflected AST**, or a plugin compiled to an executable for every rule:
  see constant data above.
- **Matching HIR instead of syntax**: it loses positions, `fmt-allow` lines and the rewrite templates' arguments;
  sema contributes facts to the syntactic walk instead.

## What would change the answer

- Speculative: a built-in rule that needs types (a receiver's type, a resolved callee) would need sema and move out
  of the syntax-only tier.

See also: `formatter.md`, `language-server.md`, `build-cache.md`.
