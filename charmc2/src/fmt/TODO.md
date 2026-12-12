# fmt/: the formatter

Layer 10.  Depends on: `base`, `source`, `diag`, `syntax`.  Milestone 0: it is the parser's first client and its
corpus is the first end-to-end oracle.  It needs nothing above `syntax/`.

## What it does

`charmi fmt` rewrites a file into the one layout `docs/style.md` describes.  It reads tokens, the tree and the
source bytes; comments are the bytes between tokens and are attached to the token they precede or follow by a
fixed rule.  It never changes a token.

## Design

- Two steps: the tree is turned into a **document** (text pieces, groups that are printed flat when they fit,
  indentation, optional and forced line breaks: the Wadler/Leijen algebra that prettier and rustfmt-style
  printers use); the document is laid out against the line width.  Layout is linear in the document's size.
- One function per node kind builds that node's document; it is exhaustive over the node kinds.
- Comment attachment is decided in one place, before printing, from the gaps.
- A file with syntax errors is not rewritten: the formatter reports that and leaves it alone.

## Surface

- `format(ctx, parsed, options) Stop!Formatted` (`Formatted` holds the new text, or says "unchanged").
- `format_range(...)` for the language server: the smallest enclosing item or statement list is formatted.
- `check(...)`: whether a file would change, and the first difference, for `charmi fmt --check` and for the
  `unformatted` lint.
- `Options`: line width and what the `[fmt]` table of `charmi.toml` allows; nothing else is configurable.

## Invariants

- Idempotent: formatting the output again changes nothing.
- Token-preserving: the token sequence of the output equals the input's (checked in debug builds on every call).
- Deterministic and independent of anything but the file's bytes and the options.

## Acceptance

- The formatter corpus (`tests/fmt` and the formatting cases of the other suites that the test inventory lists)
  passes.
- Every `.charmi` file in the repository that the CI's format check covers is left unchanged: the tree was
  formatted by the previous formatter, so this is the strongest oracle for layout rules that `docs/style.md`
  leaves implicit.  Where the two formatters must differ because the documented rule says so, list each such
  file in the commit and ask before accepting the difference.
- Idempotence and token preservation on the whole repository and under the parser's fuzz target.
- Speed: at least 1 million lines per second on one core over `std/`.
