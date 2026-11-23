## Lexer

`lex(src, diags, trivia=None)`; with a `lexer.TriviaSink` (the formatter,
phase 5.2, D-296) the comments (`lexer.Trivia`: kind, exact text, span,
`own_line`, `blank_lines_before`) and the newline count before each token
are kept too, the tokens unchanged.

`Token(kind, text, span, value, nl_before)`:
* `kind`: `"ident"`, `"int"`, `"float"`, `"str"`, `"char"`, `"kw"`,
  `"punct"`, `"builtin"` (`@name`), `"group"` (a raw brace group, phase
  4f), `"eof"`.
* A hex byte string `x"de ad"` (`Lexer.lex_hex_string`, decision
  hex-bytes-literal) is a `"str"` token whose value is the decoded bytes; its
  text (which may span lines) starts with `x"`.  A group with a non-hex
  character (`bad_hex_digit`) or an odd digit count (`odd_hex_group`) is
  S0007 with a help; with no closing `"` (or a later line holding other
  than hex digits and whitespace) it is S0003 and ends at its first line.  The formatter prints a multi-line one with `Trivia.hex_string`.
* Raw brace groups (phase 4f, decisions D-180, D-190): `lexer.GroupMarker`
  decides from the tokens so far whether a plain `{` is in a candidate
  argument position -- the first token after a call's `(` or after a `,`
  in it, or on the same line after a call's `)` (a trailing group); never
  after a name or a path (a struct literal and the paren-less `name { .. }`
  are ordinary code), nor the `{` ending an `if` / `while` / `match` /
  `for` head or opening a `fn` / closure body.  The group is one `group` token: `value` its inner tokens
  (nested groups are `group` tokens), `open_tok` / `close_tok` its braces,
  its span `{`..`}`, the `{`'s `nl_before` / `doc`; braces are counted
  iteratively (escaped `\{` `\}` never count).  Inside, a mid-line `\\`
  is one escaped `punct`, a `\\` starting its line still a raw string;
  any other `\`, a stray `@`, `#`, a backquote or a non-ASCII character a
  one-character `punct` with `invalid` set; S0004 / S0005 / S0006 are kept on
  the token (`deferred`, `lexer.LexError`) for the parser, S0003 is
  reported.  An unterminated group is M0002 at its `{`.  A group with a
  mid-line `\\` directly inside has `relex` set: read as code (a block, a
  struct-literal body) the parser takes `lexer.relex_group(src, g)`, its
  text lexed again as ordinary Charmi (errors kept on the tokens; None
  when that reading does not end at the group's `}`), so a raw string may
  start there (D-190).
  `lexer.nest_groups(src, flat)` makes the same groups of a flat token
  list (a macro expansion's).
* `nl_before`: True if at least one newline separates this token from the
  previous one. The parser uses it for the newline rules below.
* `value`: decoded int / float / bytes / code point; for `builtin` the name
  without `@`.
* Doc comments (`///`) are attached to the next token as `doc`.
* Extra fields: `suffix` (`"u8"`, `"f32"` on int/float literals, else None),
  `is_byte` (`b'a'`), `is_raw` (`\\` raw string), `escaped` (`\{` / `\}`
  punctuation; its `text` is the two source characters). `text` is always
  the exact source slice.  `invisible` (phase 4e, D-174) marks a
  parenthesis made up by a fragment parse for an invisible group; `lex`
  never sets it, and the parser copies it into `ast.Paren.invisible`.
  Lexer details: decisions D-037; `??` is one
  token (longest match, so `x??` is never two `?`; decisions D-111), and
  so is `|>` (phase 2.3, D-133; closure capture bars are unaffected).
  `interface` (4g, D-191) and `dyn` (4h, D-200) are reserved keywords.

Phase 5i (D-285): `lex_token` tries identifiers first (`IDENT_START_CHARS`,
the rest matched by the compiled `IDENT_REST_RE` at a position), then the
punctuation that can start with the character (`PUNCT_BY_FIRST`, longest
first, the order PUNCT3 / PUNCT2 / PUNCT1 gave), then numbers, strings,
chars, `@` and `\\`; blanks are skipped with `BLANKS_RE`.  `Token` is a
slotted dataclass (no attribute outside its fields can be set).
`SourceFile` finds its line starts with `str.find`.  GroupMarker, D-037's
raw-string lines and `nl_before` are unchanged; tests/unit/test_compiler_perf.py
compared every token stream of the repository with the old lexer's while
the slice was open; the old lexer was then deleted and its streams for the
edge texts kept as digests (`LexerTests`).

