## Lexer

`frontend.lexer.lex(ds, tk, file)` turns the text of one source file into a token list that always ends in an
`eof` token.  Tokens live in the compile's `TokenArena` (`frontend/lexer/token_list.charmi`): `toks` holds the
`Token`s, `lists` the `u32` ids that make up each `TokList` (a start and a length), `errors` the lexical errors kept on
tokens (below).  Token texts are slices of the diagnostics text pool and every `Span` carries its file id, so a
diagnostic about a token needs nothing else.  Every loop is iterative and groups nest through an explicit stack, so no
input deepens the call stack.  The lexer reports S0003 (unterminated literal), S0004 (invalid escape), S0005 (invalid
number), S0006 (invalid character), S0007 (invalid hex byte string) and M0002 (unterminated brace group), and goes on
lexing.

`lex_trivia(ds, tk, file, sink)` makes the same tokens and also fills a `TriviaSink` for the formatter: every comment
in source order (`Trivia`: `is_doc`, `text`, `span`, `own_line`, `blank_lines_before`) and, per byte offset, the number
of newlines before the token that starts there.

### Tokens

`Token` has `kind`, `sym`, `text` (the exact source slice), `span`, `value` and `nl_before` (a newline separates it
from the previous token; the parser's newline rules read it).

- `Kind` is `Ident`, `Kw`, `Int`, `Float`, `Str`, `Char`, `Punct`, `Builtin` (`@name`), `Group` (a raw brace group,
  below) or `Eof`.  For a `Kw` or `Punct`, `sym` is its index plus one in `KEYWORDS` or `PUNCTS` (0 for none), so the
  parser compares small integers.  `PUNCTS` is ordered longest first, so the first match is the longest.  `??` and
  `|>` are single tokens (`x??` is never two `?`), and `interface` and `dyn` are keywords.
- `Value` is `Int` (decimal digits, any size), `Float`, `Bytes` (a string's decoded UTF-8), `Char` (a code point or a
  byte), `Name` (a builtin's name without `@`) or `Group` (the inner token list).
- `suffix` is the type suffix of a number (`u8`, `f32`); `is_byte` marks `b'a'`; `is_raw` a `\\` raw string.
- A doc comment (`///`) attaches to the next token as `doc`.
- A hex byte string `x"de ad"` is a `Str` token whose value is the decoded bytes.  A non-hex character or an odd digit
  count is S0007 with a help; a missing closing `"` is S0003.
- `invisible` marks a parenthesis a fragment parse made up for an `Ast(K)` splice; the lexer never sets it and the
  parser copies it into `ast.Paren`.

`charmi debug tokens FILE` prints the stream, with `nl`, `doc=`, `suffix=`, `byte`, group sizes and kept errors.

### Raw brace groups

A `{ ... }` in a macro-call argument position is lexed as one `Group` token whose `value` is the inner token list, so
a macro receives its argument as code, not as a block.  `GroupMarker` (`lexer/groups.charmi`) decides, from the tokens
fed so far, whether a plain `{` opens a group.  It does when the `{` is

- the first token after the `(` of a call, or after a `,` directly inside it; or
- on the same line as the `)` that closes a call (where newlines matter: at the top level or directly inside braces).

A `(` opens a call after an identifier (unless that follows `fn`), a builtin, `)`, `]` or `?`.  A `{` after a name or
a path (`Foo { a: 1 }`), in the head of an `if`, `while`, `match` or `for`, or in a function signature is ordinary
code.

Inside a group, braces are counted with a stack and an escaped `\{` or `\}` never counts (a `Punct` with `escaped`
set and no `sym`).  A character that cannot be code (a stray `\`, `@`, `#`, a backquote, a non-ASCII character) is a
one-character `Punct` with `invalid` set, and S0004, S0005 and S0006 are kept on the token (`has_deferred`,
`deferred`, `LexError`) for the parser to report when the group is read as code; S0003 is reported at once.  A group
the file ends inside is M0002 at its `{`.  `open_tok` and `close_tok` hold the brace tokens and the group's span runs
from `{` to `}`.

A mid-line `\\` inside a group is one escaped `Punct`; a `\\` that starts its line is a raw string.  A group with a
mid-line `\\` has `relex` set: when the parser reads it as code (a block, a struct-literal body) it calls
`relex_group`, which lexes the group's text again as ordinary Charmi so a raw string can start there; it returns
`None` when that reading does not end at the group's `}`.  `nest_groups(ds, tk, flat)` makes the same groups from a
flat token list, as a macro expansion's.
