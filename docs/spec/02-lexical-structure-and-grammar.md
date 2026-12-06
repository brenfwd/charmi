## 2. Lexical structure and grammar

Source files are UTF-8 with extension `.charmi`. One file is one module. The grammar uses braces and is newline-insensitive; there are no semicolons.

### Tokens

- **Comments:** `//` to end of line; `///` doc comments attach to the next item (Markdown; a ```` ``` ```` or ```` ```charmi ```` block in one is an example that `charmi test` runs as a test of the module; `charmi doc` renders them). No block comments. Inside a macro brace group (6.4), a `//` right after a non-space byte is text, not a comment: `https://x.org`.
- **`@doc("text")`**: `///` lines are sugar for this attribute. It documents the declaration after it (an item, a field, an enum variant or an interface member) exactly as a `///` comment does; a declaration's doc is all its `///` runs and `@doc` arguments joined with a newline in source order, and hover, `charmi doc`, doc tests and `f.doc` read that one text. The argument is one string literal (`S0001` otherwise; a `@doc` with no declaration after it is `S0001`, one before a type expression `T0701`). A macro emits docs with it, splicing a computed text as a literal: `let d = meta.lit(text)` then `quote { @doc($d) pub const $n = struct { .. } }`. The formatter keeps whichever form was written.

  ```
  /// The address book.
  pub const Book = struct {
      @doc("Unique ID number for this person.") pub id: i32,
      /// The owner's name,
      @doc("as written.")  // the doc is "The owner's name,\nas written."
      pub owner: []u8,
  }
  ```
- **Identifiers:** `[A-Za-z_][A-Za-z0-9_]*`. Types and enum variants are `PascalCase` by convention only.
- **Integer literals:** `123`, `0x7f`, `0b1010`, `0o17`, `1_000_000`, optional suffix `u8 i32 usize` etc. Unsuffixed literals have type `comptime_int` until coerced.
- **Float literals:** `1.5`, `2e10`, suffix `f32`/`f64`.
- **String literals:** `"..."` with escapes `\n \t \\ \" \0 \x7f \u{1F600}`; type `&[u8]` (static, UTF-8). Multiline raw: lines prefixed by `\\`.
- **Hex byte strings:** `x"de ad be ef"`: the bytes as pairs of hex digits (either case), with spaces, tabs or newlines between bytes but not inside one; the same type as `"..."` (it compares, matches and coerces like one, to `Str` only when its bytes are UTF-8). A group with a non-hex character or an odd number of digits is S0007. For test fixtures and binary constants (decision hex-bytes-literal).
- **Char literals:** `'a'`, type `u32` (Unicode scalar) unless the context expects another integer type: `b == '\n'` with `b: u8`, `let c: u8 = 'z'` take that type when the code point fits it (T0401 at the literal when it does not). Byte: `b'a'`, type `u8`.
- **Keywords:** `fn struct enum union type const let var mut if else while for in loop break continue return match comptime pub import package extern unsafe linear and or not true false null defer errdefer try as`.

### Grammar (EBNF, abridged)

```
module      = [ "package" IDENT { "." IDENT } ] { item } ;           (* 7.6 *)
item        = [ "pub" [ "(" "package" ")" ] ] ( fn_decl | const_decl | import_decl | extern_block ) ;
import_decl = "import" IDENT { "." IDENT } ( "." "*" | [ "as" IDENT ] ) ;
const_decl  = "const" IDENT [ ":" expr ] "=" expr ;
fn_decl     = [ "unsafe" ] "fn" IDENT "(" [ params ] ")" [ expr ] block ;
params      = param { "," param } [ "," ] ;
param       = { attribute } [ "comptime" ] IDENT ":" [ ".." ] expr [ "=" expr ] ;  (* ".." : a macro's variadic parameter, 6.4;
                                                              attribute: `@noescape` / `@escapes`, 4.4 *)
extern_block= "extern" STRING "{" { extern_fn } "}" ;
extern_fn   = "fn" IDENT "(" [ params ] ")" [ expr ] ;

block       = "{" { stmt } [ expr ] "}" ;
stmt        = let_stmt | var_stmt | assign | expr_stmt | defer_stmt | errdefer_stmt
            | while_stmt | for_stmt | loop_stmt | "break" [ expr ] | "continue"
            | "return" [ expr ] ;
let_stmt    = "let" pattern [ ":" expr ] "=" expr [ "else" [ "|" IDENT "|" ] block ] ;
var_stmt    = "var" IDENT [ ":" expr ] "=" expr ;
assign      = place ( "=" | "+=" | "-=" | "*=" | "&=" | "|=" | "^=" | "/=" | "%=" | "<<=" | ">>=" | "+%=" | "-%=" | "*%=" ) expr ;
defer_stmt  = "defer" ( block | postfix ) ;  (* a call, run at every exit; a block: free values only; see 4.6 *)
errdefer_stmt = "errdefer" postfix ;     (* one call, run on error exits only; see 4.6 *)

expr        = if_expr | match_expr | block | binary ;
if_expr     = "if" cond block [ "else" ( if_expr | block ) ] ;
cond        = expr ;                      (* `and`-joined conjuncts may be pattern tests; see Pattern tests *)
match_expr  = "match" expr "{" { pattern "=>" expr "," } "}" ;
binary      = unary { BINOP unary } | binary "is" pattern ;   (* precedence table below; `is`: Pattern tests *)
unary       = ( "-" | "not" | "~" | "&" | "&mut" | "*" | "try" ) unary | postfix ;
postfix     = primary { call | "." IDENT | "[" expr "]" | "?" } ;
primary     = literal | IDENT | "(" expr ")" | struct_lit | type_expr | "comptime" block ;
struct_lit  = expr "{" [ IDENT ":" expr { "," IDENT ":" expr } ] "}" ;
type_expr   = struct_type | enum_type | union_type | fn_type | ptr_type | slice_type | array_type ;
fn_type     = [ "extern" STRING ] "fn" "(" [ fn_type_param { "," fn_type_param } [ "," ] ] ")" [ expr ] ;
fn_type_param = [ "@noescape" | "@escapes" ] expr ;                 (* 4.4 *)
struct_type = [ "linear" ] "struct" "{" { field "," } { fn_decl } "}" ;
field       = [ "pub" [ "(" "package" ")" ] [ "mut" ] ] IDENT ":" expr ;   (* `mut`: writable outside, 7.3 *)
enum_type   = [ "linear" ] "enum" [ "(" expr ")" ] "{" { variant "," } { fn_decl } "}" ;
variant     = [ "@from" [ "(" expr { "," expr } ")" ] ] IDENT [ "(" expr ")" ] [ "=" expr ] ;   (* error lifting, 5.1; discriminant, 3.x *)
pattern     = "_" | IDENT | literal | literal ( ".." | "..=" ) literal | path "(" pattern ")" | path "{" field_pats "}" | "(" pattern { "," pattern } ")" ;
```

### Operator precedence (high to low)

| Level | Operators | Associativity |
| --- | --- | --- |
| 1 | postfix: call, `.field`, `[i]`, `?` | left |
| 2 | prefix: `-` `not` `~` `&` `&mut` `*` `try` | right |
| 3 | `*` `/` `%` `*%` (wrapping) | left |
| 4 | `+` `-` `+%` `-%` (wrapping) | left |
| 5 | `<<` `>>` | left |
| 6 | `&` | left |
| 7 | `^` | left |
| 8 | `\|` | left |
| 9 | `==` `!=` `<` `<=` `>` `>=`, `is` (pattern test, below) | none (no chaining) |
| 10 | `and` | left |
| 11 | `or` | left |
| 12 | `??` (option default, 5.1) | right |
| 13 | `\|>` (pipeline, see Pipelines below) | left |

The struct-literal ambiguity (`if x { ... }`) is resolved like Rust: struct literals are not allowed directly in `if`/`while`/`match`/`for` heads unless parenthesized.

### Pipelines

`lhs |> rhs` evaluates `lhs` once into a hidden local, then evaluates `rhs` with every `_` in it referring to that value (Hack-style topic references). The result is the value of `rhs`.

```
let n = input |> trim(_) |> parse_int(_, 10)? |> clamp(_, 0, 100)
//      = clamp(parse_int(trim(input), 10)?, 0, 100)

let area = rect |> _.w *% _.h                     // any expression, several uses of a free value
conn |> send_all(_, packet)?                      // a linear value is moved where `_` appears
let line = xs
    |> sum(_)
    |> fmt_u64(&mut buf, _)                      // multi-line: a leading `|>` continues the expression
```

- **Placeholder.** `rhs` must contain at least one `_`; a pipeline whose right-hand side has none is an error (the value would be silently dropped). `_` refers to the nearest enclosing pipeline. Outside the right-hand side of a pipeline, `_` is only the discard target `_ = e` and the wildcard pattern.
- **Linearity and borrowing.** The hidden local follows the ordinary rules: a linear `lhs` must be consumed exactly once by `rhs` (`L0001`/`L0101` otherwise), an affine `&mut` may be used once, and copyable values may be used any number of times. `&x |> f(_)` pipes a borrow.
- **Closures.** `_` may not appear inside a closure body in `rhs`; captures stay explicit (3.3), so bind the value with `let` first.
- **Precedence.** `|>` binds looser than every other binary operator except `..`, and associates left: `a |> f(_) |> g(_)` is `(a |> f(_)) |> g(_)`, and `x |> _ * 2 +% 1` takes the whole arithmetic expression as `rhs`. Postfix operators belong to `rhs`, so `x |> parse(_)?` applies `?` to the call. `|>` is a single token.

### Pattern tests

`e is PAT` is a boolean expression: `true` when the value of `e` matches the pattern.  `is` is a contextual keyword, an
operator only after a complete operand on the same line when a pattern follows (it stays usable as a function, local or
field name: `fn is(..)`, `let is = 3`, `x.is(..)`).  It has the precedence of the comparisons (level 9, no chaining), so
`x is .A or x is .B` and `n > 0 and o is Some(_)` read as written, and the negation is `not (e is PAT)`.

```
fn is_big(s: &Shape) bool { s is .Circle(_) or s is .Rect(_, _) }

if self.state is .Idle { self.start() }
if tok.kind is .Kw | .Ident { .. }
```

- **Boolean form** (anywhere an expression may stand): the pattern binds nothing (T0204: `_` or a condition, below), and
  the scrutinee is only *borrowed*: `e is PAT` is `match &e { PAT => true, _ => false }` for a place `e` (a name,
  field, index or dereference), so a linear value tested by name is still there afterwards.  A linear temporary
  (`make() is .A`) would never be consumed and is L0001.
- **In an `if` or `while` condition** the conjuncts of an `and` chain may be pattern tests, and the names a test binds are
  in scope in the later conjuncts and in the body, nowhere else (not the `else` branch):
  `if e is Some(x) { .. } else { .. }`, `while it.next() is Some(x) { .. }`,
  `if a is Some(x) and x > 3 and b is Ok(y) { .. }`.  The test is a two-arm `match` whose other arm is the `else` branch, so
  a binding moves out of a by-value place scrutinee exactly as `match` does (`if opt is Some(c) { c.close() }` consumes
  `opt`); with no binding (`if opt is Some(_)`) it only tests, and a borrowed scrutinee (`&opt`, `&mut opt`, a field
  through `&self`) binds references as `match` does.  `or` and `not` cannot bind (T0204).  `while c and e is P { B }` is
  `loop { if c and e is P { B } else { break } }`; `break` and `continue` in `B` act on that loop.
- **Linear payloads.**  When the scrutinee is a linear enum consumed by a test that binds, a variant the pattern does not
  name that carries a linear payload would be dropped on the `else` path (L0005): handle it with `match`, or test a
  reference (`if &r is Ok(c)`).  Variants without a linear payload are fine, and `None` of a linear `?T` needs no arm.
- **Struct patterns** in an `if` / `while` head need parentheses, as struct literals do: `if p is (Point { x: 0, y: _ }) { .. }` (S0001).
- No exhaustiveness is required (the false branch covers the rest), and an always-true test is not diagnosed.

### `let .. else`

`let PAT = e else { .. }` binds the names of a refutable pattern for the rest of the block, and runs the `else` block
when the value does not match.  The `else` block must leave the scope (`return`, `break`, `continue`, a call returning
`never`, or an `if` / `match` all of whose paths do; T0205 otherwise) and cannot see the pattern's names.

```
let Some(conn) = pool.take() else { return Err(.Busy) }
let LoginIn.Start(start) = login_in(pid, buf)? else { return Err(.Proto(.OutOfRange)) }
for o in xs { let (Some(a), Some(b)) = o else { continue } .. }
let Opened.Ok(c) = open(path) else |other| { other.close()  return }
var f = File.open(fs, p) else |e| { if e.is(.NotFound) { return Ok(None) }  return Err(e) }
```

- **A result or an option, one name.**  When `P` is one name (`x`, or `_`) and `e` is an `E!T` or a `?T` value,
  the `let` unwraps it: `let x = e else |err| { .. }` is `let Ok(x) = e else |other| { let .Err(err) = other  .. }`,
  so `x` is the `T` and `err` the `E` (Zig's `catch |err|`); for an option it is `let Some(x) = e else { .. }`, and
  `|err|` there is T0203 (`None` carries no error).  `return Err(err)` in the block lifts as `?` does (5.1).
  `var x = e else ..` declares a mutable `x`; it is the `let` of the pattern `var x`.  Without `|err|` the error is
  dropped, so a linear one is L0005.  The built-in lint `manual-let-else` (pedantic) rewrites the `match` this
  replaces.  Through a reference (`let x = &opt else`) the one name still matches every value (T0203).

- **Meaning.**  `let P = e else { X }` is `let (a, b) = match e { P => (a, b), _ => X }` for the names `a, b` that `P`
  binds (one name: no tuple; none: just the test), so patterns, ownership and borrows are the `match`'s: a pattern that
  binds moves out of a by-value place scrutinee, one that binds nothing only tests (the place is borrowed), and `&e`
  / `&mut e` bind references.  It is `if not (e is P) { X }` plus the bindings.  `|` alternatives that bind the same
  names are allowed (a plain `let` rejects them); constants and unit variants in `P` are values, not bindings.  An
  annotation types the value, as for a plain `let`: `let Some(n): ?u32 = parse(s) else { return }`.
- **Linear payloads** (L0005, as for `is`): when the pattern binds, a linear enum scrutinee is consumed, and a variant
  the pattern does not name that carries a linear payload would be dropped by the `else`.  Name it: `else |other| { ..
  }` binds the value that did not match in the block, where it must be consumed like any binding (L0001); or use
  `match`.  `other` has the scrutinee's type, narrowed: it is never a value the pattern matched, so a `match
  other` lists only the other variants (an arm for a matched one is T0203), and `let .V(x) = other` needs no `else` when
  `.V` is the one variant left (not when `other` is a `&mut`, which a write can change): `let .Ok(c) = open(p) else |other| { let .Err(e) = other  return Err(e.reason()) }`.
- For options, `opt ?? return ..` stays the shorter spelling; `let .. else` is for any other pattern.
- The value of a `let .. else` may itself be an `if` with an `else`: `let Some(x) = if c { a } else { b } else {
  return }` (the first `else` belongs to the `if`).

### String patterns

A string literal is a pattern for a scrutinee of type `[]u8`, `[]mut u8`, `[N]u8` or `&[N]u8`, at any depth and with
`|` alternatives:

```
fn command(arg: []u8) Cmd {
    match arg {
        "help" | "-h" | "--help" => Cmd.Help,
        "run" => Cmd.Run,
        _ => Cmd.Unknown,
    }
}

if flag is "-v" | "--verbose" { verbose = true }
```

- It matches by byte equality: the lengths, then the bytes (no Unicode normalisation or case folding); `""` matches
  the empty slice.  Arms are tried in order, as for integer literals.
- Strings cannot all be listed, so a `match` on a byte sequence needs a final `_` arm (T0202, "add `_ => ..`"); a
  literal that an earlier arm already matches is T0203.
- A `std.str.Str` and a `String` (or a reference to one) match by their bytes too, as the scrutinee and inside
  another value: `match cmd { "GET" => .. }`, `match &opt { Some("x") => .., Some(s) => .., None =>
  .. }` with `opt: ?String`, `pair is ("a", 1)` with `pair: (String, u32)`, `Cmd { name: "go", .. }`.  Inside another
  value a literal tests `s.as_bytes()` (a *view pattern*: it borrows the `String` only while the test runs), so the
  value is not moved and a later arm may still bind it, also `&mut`.  `==` on a tuple or option holding a `String`
  against a literal one is T0006; write the test as a pattern, `pair is ("a", 1)`.
- Any other scrutinee type is T0201.
- Patterns work in comptime code like any other (`const P: u32 = prec("*")` with `prec` a `match` on its argument).

### Range patterns

An integer or character range is a pattern: `lo..hi` matches `lo <= x < hi`, as the range expression does, and
`lo..=hi` matches `lo <= x <= hi`.  The ends are integer literals (a negative one too) or character literals:

```
fn utf8_len(lead: u8) u32 {
    match lead {
        0x00..0x80 => 1,
        0xC2..=0xDF => 2,
        0xE0..=0xEF => 3,
        0xF0..=0xF4 => 4,
        _ => 0,  // a continuation byte or an invalid lead
    }
}

if c is 'a'..='z' | 'A'..='Z' { letters +%= 1 }
```

- The scrutinee is an integer type, a `Range(T, lo, hi)` or (in comptime code) a `comptime_int`; each end is checked
  as a literal pattern of that type (T0401 if it does not fit), except that an exclusive end may be one past the
  largest value: `192..256` on a `u8`.
- A range that matches nothing is T0201: empty (`5..5`; help: write `5..=5`) or reversed (`9..3`).  Anything other
  than a literal at either end is S0001, as is an open range (`5..`, `..5`): write both bounds.
- Exhaustiveness splits the type's values at every bound of the column, so ranges that together cover a type need no
  `_` (`0..64`, `64..128`, `128..192`, `192..256` on a `u8`; `-2147483648..0`, `0`, `1..=2147483647` on an `i32`), a
  missing part is named as a range (T0202, "pattern `10..=19` is not covered"), and an arm whose values earlier arms
  already match is T0203.  Ranges may overlap: the first matching arm wins.  A `u128`, `i128` or `comptime_int` column
  gets no overlap or exhaustiveness splitting: its ranges are tested in order and a `_` arm is required.
- Ranges combine with `|`, nest in tuples, structs and payloads, and work in `is` tests and comptime code.  Named
  constants as bounds are not supported yet (decision "Integer and character range patterns in match").

### Binding modes and `var` bindings

Matching through a reference binds references: `match r { S { a, b } => .. }` with `r: &mut S` binds `a: &mut A`,
`b: &mut B` (`&` through a `&S`).  A field this module may not change (a plain `pub` field of another module's
linear struct) is bound `&` even then, so an arm can read it while it changes the `pub mut` ones; writing
through that binding is `T0601`, whose help offers `pub mut`.  An irrefutable `let` takes a struct apart
through a reference the same way, and the struct stays borrowed while a binding is used:

```
fn serve(s: &mut Server) void {
    let Server { stats, name, .. } = s     // stats: &mut Stats (pub mut), name: &u32 (pub)
    stats.hits = stats.hits +% *name
}
```

`var name` in a pattern binds a mutable local, as `var` declares one; a plain name binds like `let`:
`let (n, var acc) = pair`, `Some(var x) => ..`, `Point { var x, y }`, `Err((_, var f)) => f()` (a closure that
changes its captures).  It binds a value, so `var` in a pattern matched through a reference is `T0201`.

