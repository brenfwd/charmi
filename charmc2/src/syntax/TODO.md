# syntax/: tokens, the tree, the parser

Layer 2.  Depends on: `base`, `source`, `diag`.  Milestone 0.  The language it accepts is chapter 2 of the
specification (and section 6.4 for macro arguments); this contract fixes the representation and the interface.

## Representation

- **Tokens**, one pair of flat arrays per file: `kinds` (one byte: the token kind, with one bit saying whether a
  line break precedes the token) and `starts` (`u32` byte offset).  5 bytes per token.  A token's end is found by
  scanning that one token again; its text is the bytes between.  Comments and spacing are not tokens: they are the
  bytes between one token's end and the next token's start, and `trivia(tok)` iterates the comments in that gap.
- **Tree**, flat arrays per file: `tags` (one byte: the node kind), `main_tok` (`u32`: the token that best names
  the node), `data` (two `u32` slots: children, or an index into `extra`), `extra` (`u32` runs for nodes with more
  than two children).  About 17 bytes per node.  Children are created before their parent, so a subtree is a
  contiguous range of node indices ending at its root.
- **Items.**  The tree lists the file's items (functions, types, constants, imports, tests, ...) with, for each,
  its node range and token range.  A node inside an item is named by its offset from the item's first node: that
  offset is the node's identity everywhere above this layer.
- **Item hash.**  `item_hash(item) Fingerprint` covers the item's token kinds and token texts in order, and
  nothing else: not offsets, not comments, not spacing.  Two items that differ only in layout or comments hash
  equal.  A separate `doc_hash` covers its doc comments.

## Parsing

- The parser drives the lexer.  Tokens are produced as the parser asks for them, in one of two modes: ordinary
  code, and the raw brace group of a macro argument (6.4), which is one token whose content is lexed later, by
  the macro expander, with that section's rules.
- Recursive descent with precedence climbing for expressions.  The statement-termination and line-continuation
  rules of chapter 2 use the line-break bit of the next token.
- The parser never fails and never loops: for any byte sequence it returns a tree whose leaves cover every
  token, with `Error` nodes where it could not make sense of the input, and diagnostics of the syntax family.  It
  recovers at statement and item boundaries.  Nesting depth is bounded by a limit that reports a diagnostic.
- No name is resolved, no type is known, no macro is expanded here.

## Surface

- `parse(ctx, file) Stop!Parsed` where `Parsed` owns the token arrays, the tree, and a `diag.Buf`.
- Reading the tree: `kind(node)`, typed views per node kind (for example a function view with `name`, `params`,
  `result`, `body`), child iteration, `span(node)`, `tokens(node)`, `token_text(tok)`, `items()`.
  Views are the only way other directories read nodes; nobody else indexes `data` or `extra`.
- `SyntaxDump`: the text form of a tree (indented, one node per line: kind, main token text, children), and its
  reader for tests of later stages that start from a tree.
- Token-level helpers for tools: the token at an offset, the enclosing item of an offset, the enclosing node
  chain, bracket matching.
- `print_source(tree) []u8` is NOT provided: the formatter owns printing.

## Budgets

On one core, measured over `std/`: lexing at least 150 MB/s, parsing at least 2 million lines per second, and
memory for tokens plus tree under 12 bytes per source byte.  Record the measured numbers in the commit that
removes this file.

## Acceptance

- Every `.charmi` file under `std/`, `pkg/`, `examples/`, `charmc/` and `tests/run` parses with no diagnostic.
- Every case under `tests/reject` whose expected code is in the syntax family reports that code at that line.
- Round trip: for every file above, the token texts joined with the gaps between them reproduce the file byte
  for byte; `SyntaxDump` read back gives an equal tree.
- A fuzz target: arbitrary bytes never make `parse` fail, loop or exceed its depth limit, and the leaves of the
  returned tree cover every token exactly once.
- `item_hash` is unchanged by reformatting and by comment edits (tested by running it before and after the
  formatter on `std/`).
- Size tests for the token and node records.
