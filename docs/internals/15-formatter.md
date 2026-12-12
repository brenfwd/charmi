## Formatter (docs/style.md)

```
charmc/src/fmt.charmi          format_source, FormatResult, Status, normalize, has_ignore_directive, the safety net
charmc/src/fmt/trivia.charmi   the token cursor (Cursor): comment attachment, tok / skip / verbatim, printer bugs
charmc/src/fmt/doc.charmi      the document IR and its iterative printer (render), the merge guard (would_merge)
charmc/src/fmt/printer*.charmi ast.Module -> Doc through the token cursor (printer, printer_expr, printer_module,
                               printer_types)
charmc/src/fmt/equiv.charmi    equivalent(a, b): the structural AST comparison
charmc/src/fmt/margin.charmi   re-indenting a macro brace group the formatter does not understand
charmc/src/fmt/cli.charmi      charmi fmt: arguments, file walk, --check diffs (diff.charmi), atomic writes
```

`fmt.builtin`, `fmt.plugins*`, `fmt.lint`, `fmt.runner`, `fmt.pattern` and `fmt.fixpoint` are the lint rules, plugins
and `charmi code fix` engine that run beside the formatter; docs/tooling.md describes them for users.

`format_source(alloc, text, path)` is pure and is the whole formatter; the CLI, the language server and the tests call
it.  It never runs resolve, sema or the CIR.

1. **Ignore directive and normalization.**  `has_ignore_directive` scans the
   text (line 1, a line of the leading comment block after a blank line, or
   the last non-empty line): status `Skipped`.  `normalize` drops a
   BOM and turns `\r\n` into `\n`; a remaining lone `\r` is `LoneCr`.
   Every offset below is in the normalized text.
2. **Trivia lexing and parsing.**  `lexer.lex_trivia` (keeping a `TriviaSink`)
   then the parser; any error diagnostic is
   `Syntax` (the diagnostics in `FormatResult.ds`).  `relex_group`,
   `nest_groups` and macro lexing never fill a
   sink: only the file's own text has trivia, and a comment inside a raw
   group or `quote` body is part of that verbatim region.
3. **The token cursor** (`trivia.Cursor`) holds the tokens of
   `parser.flatten_groups` (raw groups opened into their braces and inner
   tokens, as the parser reads them; no `eof`) and the comments.
   `tok(text)` emits the pending trailing comment, the own-line comments
   before the next token (each `NL` + text, then a hardline), checks the
   token's text (a mismatch is a printer bug, so I0001) and returns its `TEXT`
   doc (`src` = its offset); the comment after it on its line becomes
   pending, and the printer places it at the next separator (`trailing()`,
   called after openers, operators, commas and at statement ends) as a
   `SUFFIX`.  `leading(allow_blank)` emits own-line comments at a statement /
   item / member boundary (with kept blank lines), `leading(.., dangling=True)`
   those before a closer at the inner indentation.  `synth` texts, `tok_if_break`
   and `skip` are the only divergences.  `verbatim(start, end)` emits
   a raw group or `quote` body as one `TEXT` (`verbatim`, its inner token and
   comment offsets in `inner`), `raw_string()` a `\\` string re-indented
   line by line with a `FORCE_NL` after it.  Sorted imports are emitted out
   of order by moving the cursor (`pos`, `cpos` and the limits
   `tok_limit` / `com_limit`) to each import's token and comment range and
   checking it was consumed exactly (`printer_module.import_run`); at the end
   `check_all_used` asserts that every token and comment was emitted
   exactly once.
4. **The printer** (fmt/printer*.charmi) walks the AST (recursively, bounded by
   `@recursive(max_depth = DEPTH)` on `expr`; the parser stops at 256 levels, I0102) and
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
6. **The safety net**: the output is lexed and parsed again; it
   must parse, be `equiv.equivalent` (every span is ignored, and the hygiene
   and expansion fields in `IGNORED_FIELDS`; tokens compare by
   `(kind, text, nl_before)`, a `StructLit.raw` by its `(kind, text)`
   sequence; import runs as multisets)
   and hold the same comments.  Otherwise I0001 and the input is returned.

The CLI (fmt/cli.charmi) parses its own arguments, walks directories (sorted, no dot-directories, `node_modules` or
symlinked directories, deduplicated by real path) or the package of the working directory (`[source] roots` and
`tests/`), and writes a changed file atomically (`write_atomic`: a temporary file in the target's directory, write,
`fsync`, the mode copied, `replace_file` -- a separate function so a test can fail it).  An unchanged file is never
written.  `--check` prints a unified diff per file (fmt/diff.charmi) and `N of M files would be reformatted`.
The output goes to the caller's stdout and stderr lists, which cli.run writes at the end.

