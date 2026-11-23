# Formatter

Spec: 11 (Phase 5.2, formatter; fmt plugins).  Code: `charmc/src/fmt.charmi` (`format_source`) and `charmc/src/fmt/`
(`doc`, `trivia`, `printer`, `equiv`, `cli`, `diff`, `plugins`, `pattern`, `runner`, `lint`, `builtin`, `fixpoint`).
Guides: `docs/style.md`, `docs/tooling.md` "fmt plugins".

## The rule

`charmc fmt` (`./x fmt`) has **one canonical style and no configuration**, in the manner of `rustfmt` and `gofmt`.
Lines are 100 columns wide.  The formatter guarantees four things:

- **Every comment and doc comment is kept**, once and in order.  Raw brace-group macro arguments and `quote` bodies
  are copied byte for byte.
- **The parse tree is unchanged.**  The output is parsed again and compared structurally with the input.
- **Output is idempotent**: formatting the output gives the output.
- **A file the formatter cannot handle is left untouched.**  A file that does not parse (or holds a lone `\r`) gets
  its parse diagnostics; one the formatter cannot reproduce faithfully is a formatter bug, reported as I0001.
  There is no partial write.

`format_source(alloc, text, path)` is pure; the CLI, the language server (document and range formatting) and the tests
all call it.  `--check` lists the files that would change and exits non-zero (`./ci.sh`'s `fmt_check` stage runs it over
`std`, `examples`, `charmc`, `docs/by-example` and the test trees).
`// fmt: ignore-file` opts a file out.

**Style is enforced by lints, never by prose alone.**  Naming and structure rules are rules of the same engine:

- *Built-in rules* (`fmt/builtin.charmi`) are grouped as clippy's are: `correctness`, `style` and `complexity` are on
  as warnings in every package, `pedantic` and `restriction` are opt-in (`[fmt] groups`).
- *Plugin rules* are `std.syntax.Rule` values in a Charmi module named by `[fmt] plugins` in `charmi.toml`, or by
  `--rule FILE`.  An action is `.Lint`, `.Forbid` (an error; `fmt --check` exits 1) or `.Rewrite` (a template).
  A dependency publishes rules with `[fmt] export`.  `// fmt-allow: NAME` silences one finding.
- *The std/charmc style rules* are such plugin rules where a function's own declaration decides
  (`tools/lint-plugin`), plus `tools/style_lint.py` for the rest, and `tools/ratchet.py` counters that may only fall.

**Every rule ships an autofix** (`charmc fmt --fix`, the editor's quick fix), unless the fix needs a person's
decision (a name, a doc comment, a split); then `help` says what to write.  This is a policy, not a mechanical
guarantee: the engine accepts a lint-only rule.  A rule matches only shapes whose fix
keeps the meaning and is idempotent.  Rules read the syntax tree only, so `fmt` and `check` agree and no sema is
needed.  `charmi fix` runs the same `.Rewrite` rules with type facts and verifies them: a fix that makes the
program fail to type-check is rolled back per site.

## Why

- **One layout, no arguments.**  A project has no style knobs to disagree about, and an agent or a language-server
  save produces the same bytes as the command line.
- **A document IR plus a token cursor.**  The layout is a Wadler/Prettier-style document (text, line, softline,
  hardline, indent, group, conditional group, if-break, line suffix) printed by a fits-or-break printer.  The
  printer emits *every source token through a cursor*: it takes the next token, checks its text and emits the
  comments before it.  Only a few texts diverge from the source (an added trailing comma, a trailing comma kept
  only when broken, a removed interface-member comma).  So a comment cannot be lost or printed twice: each token
  and comment must be consumed exactly once, and a printer bug is a cursor mismatch, not a wrong write.  Breaks
  and comments follow one uniform rule, which makes idempotence nearly structural.
- **Comments are trivia on the lexer's token list**, not part of the AST.  The lexer's trivia mode returns the same
  tokens as the compiler's, plus each comment (doc flag, text, own-line flag, blank lines before) and the newline
  count before each token, so no compiler path pays for it.  An own-line comment leads the next token; a comment
  after code trails the previous token (a line suffix, so `a, // c` keeps its comma first); an own-line comment
  before a closer is dangling and printed at the inner indentation.
- **A safety net instead of trust.**  The output is re-lexed and re-parsed; it must parse, compare equal
  (`fmt/equiv.charmi`, written out per node kind so a new field is a compile-time chore, not a silent gap) and hold
  the same comments.  Imports are compared as multisets because they are sorted.  A merge guard prints a space
  where two adjacent tokens would lex differently if joined.
- **Lints on the formatter's engine.**  Matching findings and rewrites in the tool that already parses, positions
  and writes files gives the editor, `check`, `fmt` and `fix` one rule set.  Plugin rules are constant data read by
  charmc itself (sandboxed, deterministic, cached by content, no build step), except `where` and `fix` code;
  rewrites are applied first and the formatter runs on the result, so a template needs no layout care.
- **Tests are the specification.**  Golden pairs for every syntactic form (`tests/fmt`); recorded cases from the
  former round-trip and whitespace-fuzz suites (`tests/charmc/goldens/fmt/cases.jsonl`); plugin tests; and
  `fmt --check` over the source trees in `./ci.sh`, which makes every checked-in file a fixed point.

## Alternatives rejected

- **rustfmt's design** (rewrite each node to a width-budgeted string, recover comments from gaps between spans).
  It silently keeps the original text when a node does not fit or a comment cannot be placed, so some code stays
  unformatted.
- **gofmt's comment map.**  It has no line-width rule.
- **A full concrete syntax tree** (`rowan` style).  Every AST node keeps its span, and the cursor reads the source
  where the AST cannot tell two forms apart (`x` vs `x: x`, `comptime e` vs `comptime { e }`), so a CST is not needed.
- **A configurable style.**  The spec asks for one opinionated style.
- **Plugins as comptime code over a reflected AST, or as a compiled executable reading a serialized AST.**  Constant
  data has the sandbox and determinism of the first and none of the per-node cost or serialization format of the
  second.  Arbitrary predicates and fixes (`where` and `fix` code) are the exception: only plugins that use them
  are built and run as a child process (`fmt/runner`).
- **Style rules as prose in `docs/style.md`.**  A rule nobody checks drifts; each rule is a lint with a fix.
- **A separate style-checking tool per rule.**  New matchers were avoided where a plugin naming a matcher an older
  charmc does not know fails to load, so the rules that need more than the existing matchers stay in
  `tools/style_lint.py` for now, with a temporary baseline of known offenders.

## Consequences

- A formatter bug can refuse to format a file (I0001) but cannot corrupt one; the cost is a second parse of every
  formatted file.
- The printer recurses; deep nesting is cut off by recursion bounds (`@recursive(max_depth = ...)`, 1024 for most
  printer functions), and by default the parser's 256-level nesting limit (I0102, `CHARMI_MAX_NESTING`) is hit first.
- Moving or reflowing code moves diagnostics; `offset_map` maps every source token and comment offset to its output
  offset, so tools that hold positions (the test relocation script, the language server) can follow.
- A plugin that names a matcher an older charmc does not know fails to load under every cached compiler until the
  next one is built; new matchers are therefore added deliberately.
- Every new language construct needs a printer case, an equivalence case, a golden pair and a round-trip pass.
- Code outside a package (a lone file, the compiler corpus) is not linted, so probes are never noisy.

## What would change the answer

- A measured case where re-parsing the output dominates format-on-save latency: the net could be limited to the
  command line and CI.
- Rules that need type information as their default (not an opt-in fix pass): the syntax-only rule would give way
  to running sema in `fmt`.
- A need for comments attached to nodes (a doc-comment-aware refactoring tool): the trivia lists would be replaced
  by a CST.
- Real pressure for a width or indent setting from a large downstream user: only then would a knob be considered,
  and it would be a per-package setting, not per file.
