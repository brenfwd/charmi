## Formatter (phase 5.2, `charmi0/fmt/`; D-296..D-317, docs/style.md)

```
charmi0/fmt/
  __init__.py   format_source, FormatResult, normalize, has_ignore_directive, the safety net
  trivia.py     the token cursor (Cursor): comment attachment, tok / skip / verbatim, FmtError
  doc.py        the document IR and its iterative printer (render), the merge guard (would_merge)
  printer.py    ast.Module -> Doc through the token cursor (Fmt)
  equiv.py      equivalent(a, b): the structural AST comparison
  cli.py        charmi0 fmt: arguments, file walk, --check diffs, atomic writes
```

`format_source(text, path)` is pure and is the whole formatter; the CLI,
the language server (`lsp.features.format_document` / `format_range`) and
the tests call it.  It never runs resolve, sema or the CIR.

1. **Ignore directive and normalization.**  `has_ignore_directive` scans the
   text (line 1, a line of the leading comment block after a blank line, or
   the last non-empty line, D-308): status `SKIPPED`.  `normalize` drops a
   BOM and turns `\r\n` into `\n`; a remaining lone `\r` is `LONE_CR` (D-307).
   Every offset below is in the normalized text.
2. **Trivia lexing and parsing.**  `lexer.lex(src, diags, TriviaSink())`
   then `parser.Parser(...).parse_module()`; any error diagnostic is
   `SYNTAX` (the diagnostics in `FormatResult.diags`).  `relex_group`,
   `nest_groups` and macro lexing build their own `Lexer` and never fill a
   sink: only the file's own text has trivia, and a comment inside a raw
   group or `quote` body is part of that verbatim region.
3. **The token cursor** (`trivia.Cursor`) holds the tokens of
   `parser.flatten_groups` (raw groups opened into their braces and inner
   tokens, as the parser reads them; no `eof`) and the comments.
   `tok(text)` emits the pending trailing comment, the own-line comments
   before the next token (each `NL` + text, then a hardline), checks the
   token's text (a mismatch is `FmtError`, so I0001) and returns its `TEXT`
   doc (`src` = its offset); the comment after it on its line becomes
   pending, and the printer places it at the next separator (`trailing()`,
   called after openers, operators, commas and at statement ends) as a
   `SUFFIX`.  `leading(allow_blank)` emits own-line comments at a statement /
   item / member boundary (with kept blank lines), `leading(.., dangling=True)`
   those before a closer at the inner indentation.  `synth` texts, `tok_if_break`
   and `skip` are the only divergences (D-296).  `verbatim(start, end)` emits
   a raw group or `quote` body as one `TEXT` (`verbatim`, its inner token and
   comment offsets in `inner`), `raw_string()` a `\\` string re-indented
   line by line with a `FORCE_NL` after it.  Sorted imports are emitted out
   of order by moving the cursor (`pos`, `cpos` and the limits
   `tok_limit` / `com_limit`) to each import's token and comment range and
   checking it was consumed exactly (`Fmt.import_run`); at the end
   `check_all_used` asserts that every token and comment was emitted
   exactly once.
4. **The printer** (`printer.Fmt`) walks the AST (recursively, under the
   raised recursion limit `format_source` sets, as the parser does) and
   builds the document: blocks (`block`, the one-line rule `one_line_ok`,
   `if` chains as one group), comma lists (`bracket_list`, `brace_list`, the
   trailing-comma rules), the last-argument hug (`call_args`, a conditional
   group), binary chains (`binary`, break after the operator, before for
   `|>` / `??`), postfix chains (`postfix_chain`), type bodies
   (`member_body`), patterns, items.
5. **The document** (`doc.Doc`; kinds `TEXT`, `LINE`, `SOFT`, `HARD`, `NL`,
   `BLANK`, `GROUP` (with `states`: a conditional group), `INDENT`,
   `IFBREAK`, `SUFFIX`, `FORCE_NL`, `BREAK_PARENT`, `CONCAT`) is printed by
   `doc.render`: `propagate_breaks` marks groups holding a hard break
   (iteratively; a conditional group stops the propagation and a subdocument
   its states share is walked once), then the Prettier-style command-stack
   printer decides each group flat or broken with `fits` (which measures up
   to the first possible newline, the rest commands included, never counting
   a `SUFFIX`).  Newlines are lazy (`nl_pending`), so no line ends in blanks
   (a raw string line's own trailing blanks are protected) and kept blank
   lines never pile up.  The merge guard prints a space between two tokens
   whose concatenation lexes differently (`would_merge`, cached).  The printer
   also fills `offset_map` (each `TEXT` / `SUFFIX` with a `src`, and every
   inner offset of a verbatim region).
6. **The safety net** (D-297): the output is lexed and parsed again; it
   must parse, be `equiv.equivalent` (fields ignored by annotated type --
   `Span`, `Span | None`, `list[Span]` -- plus `IGNORED_FIELDS`; tokens by
   `(kind, text, nl_before)`, a `StructLit.raw` by its `(kind, text)`
   sequence (D-318); import runs as multisets; an iterative walk)
   and hold the same comments.  Otherwise I0001 and the input is returned.
   The cycle collector is off while a file is formatted (D-312).

The CLI (`fmt/cli.py`, D-309, D-310) parses its own arguments, walks
directories (sorted, no dot-directories, `node_modules` or symlinked
directories, deduplicated by real path) or the package of the working
directory (`project.find_manifest`: `[source] roots` and `tests/`), and
writes a changed file atomically (`write_atomic`: real path, `os.access`,
`mkstemp` in the target's directory, write, `fsync`, `copymode`,
`replace_file` -- a separate function so a test can fail it).

The relocation script (`tests/fmt_relocate.py`, D-316) formats the
repository's trees and keeps the test expectations true: it runs each
test that names lines with run_tests.py's own command on the unformatted
tree, maps every diagnostic's start through its file's `offset_map` (the
nearest mapped offset at or before it, plus the source newlines between),
rewrites the `expect-error` / `expect-warning` headers (also `in <std>/..`
ones) and moves each `// <- CODE` marker that did not land on its
diagnostic's line; the result must be a fixed point, and a position that
maps nowhere or two expectations meeting on one line stop it before it
writes anything.  ci.sh then checks every tree with `fmt --check`.

