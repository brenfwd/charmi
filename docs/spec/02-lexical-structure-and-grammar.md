## 2. Lexical structure and grammar

Source files are UTF-8 with extension `.charmi`; a byte order mark (U+FEFF) at the very start of a file is skipped and means nothing. One file is one module. The grammar uses braces and has no semicolons
(a `;` is S0202, whose help says to delete it).  Inside a block a statement ends where the next one starts, so line breaks matter in two places only:
a line that starts with `(` or `[` begins a new statement rather than calling or indexing the expression before it, and a
line that starts with `-`, `*`, `**` or `&` begins a new statement (a negation, a dereference, a reference; a prefix
`**` is two dereferences, `**pp = 7`) rather than
continuing a binary expression.  Every other binary operator at the start of a line continues the expression (`+`,
`and`, `|>`, `??`, ...), as does an operator at the end of a line.  A line that starts with `.` continues the
expression before it as a member access or method call (`s` then `    .trim()` on the next line), so a statement cannot
begin with an enum shorthand: write `E.B` or `(.B)` there.  Inside `( )`, `[ ]` and argument lists line breaks are
insignificant.

```
let total = base
    + extra          // one expression: `base + extra`
let n = 10
-1                   // two statements: `let n = 10`, then `-1`
```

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
- **Integer literals:** `123`, `0x7f`, `0b1010`, `0o17`, `1_000_000`, optional suffix `u8 u16 u32 u64 u128 usize i8 i16 i32 i64 i128 isize` (`3u8`, or after a `_`: `0xff_u8`). Unsuffixed literals have type `comptime_int` until coerced; a `let` with no type makes one an `i32`. A `_` may stand anywhere after the first digit or the base prefix (`1__0`, `10_`, `0x_ff`) and means nothing.
- **Float literals:** `1.5`, `2e10`, suffix `f32`/`f64` (also after a `_`: `2.5_f32`). Unsuffixed ones have type `comptime_float` until coerced; a `let` with no type makes one an `f64`. A `.` makes a float only with a digit on each side (`1.` is the integer `1` followed by a `.`, and `.5` is S0001); the exponent is `e` or `E` with an optional sign (`1.5e-3`, `1E+3`); a float suffix makes a float of digits without a `.` (`3f32`); there are no hexadecimal floats (`0x1p3` is S0005). After a `.`, digits are a tuple index, never a float: `t.1.0` is field `0` of field `1`.
- **String literals:** `"..."` with escapes `\n \t \r \\ \" \' \0 \{ \} \x7f \u{1F600}`, UTF-8 encoded; `\x` takes two hex digits up to `7f` (above it, S0004: write `\u{..}`), and any other escape is S0004. A literal of N bytes has type `&[N]u8`, a reference to static bytes followed by a NUL byte that N does not count (so `"lit".ptr` is a C string); it coerces to `[]u8` and, its bytes checked as UTF-8 at compile time (T0403 otherwise), to `Str` (3.4). Multiline raw: consecutive lines that start with `\\` after their indentation; the text after each `\\` is one line of the string, the lines are joined with `\n`, and there are no escapes.
- **Hex byte strings:** `x"de ad be ef"`: the bytes as pairs of hex digits (either case), with spaces, tabs or newlines between bytes but not inside one; the same type as `"..."` (it compares, matches and coerces like one, to `Str` only when its bytes are UTF-8: T0403). A group with a non-hex character or an odd number of digits is S0007. For test fixtures and binary constants.
- **Char literals:** `'a'`, type `u32` (Unicode scalar) unless the context expects another integer type: `b == '\n'` with `b: u8`, `let c: u8 = 'z'` take that type when the code point fits it (T0401 at the literal when it does not). Byte: `b'a'`, type `u8`. Both take the escapes of string literals; only a byte literal takes `\x80` to `\xff`.
- **Keywords:** `fn struct enum union interface type const let var mut if else while for in loop break continue return match comptime pub import package extern unsafe linear dyn and or not true false null defer errdefer try as quote`. `null` is the value of the nullable raw pointer types `?*T` and `?*mut T` and of nothing else: it has no type of its own (`let p = null` is T0002) and is not an option value (`let x: ?i32 = null` is T0001: write `None`). `self` and `Self` are ordinary names (`const Self = @This()`), not keywords, and so is `error`: `error.Name` (an error of an inferred set, 5.1) is a built-in name that a declaration named `error` hides.
- **Contextual keywords** are identifiers except in one position, so they stay usable as names: `is` (a pattern test after an operand on the same line, Pattern tests below), `impl` (in a result type, before a type: `impl fn(..) R`, 3.3; before anything but a `fn` type it is I0002, and as a parameter's type S0001), `distinct` (before a type or an option list, 3), `select` and `biased` (before `{`, 7.4; in the head of an `if`, `while`, `match` or `for`, where a `{` opens the body, `select` is a name: `if select { .. }`), `inline` (before `for`, 6.1), `test`, `bench` and `fuzz` (before a string at module level, 7.5), `measure` (before `{` in a `bench`), `expect` (at the start of a statement, with an expression after it on its line; `expect(x)` and `expect.x` written without a space are a call and a path; 7.5), `destructure` (after a visibility, before a type expression, 7.3).
- **Names after `.`:** after a `.` a reserved word is a member name, so reflection and fields may use one: `T.linear` (observed: also with spacing between the `.` and the word).
- **Builtins and attributes:** `@` followed by an identifier is one token: a builtin call (`@type_of(x)`, `@field(s, "a")`, 6) or an attribute before a declaration, a field, a variant, a parameter or a type expression (`@repr(c)`, `@from`, `@noescape`, `@doc("..")`, user annotations, 3.2).

### Grammar (EBNF, abridged)

```
module      = [ "package" IDENT { "." IDENT } ] { item } ;           (* 7.6 *)
item        = { attribute } [ vis ] ( fn_decl | const_decl | import_decl | extern_block | c_fn_decl )
            | test_decl | "comptime" block | call ;                 (* call: a module-level macro call, 6.4 *)
vis         = "pub" [ "(" ( "package" | "test" ) ")" ] ;              (* 7.6 *)
attribute   = "@" IDENT { "." IDENT } [ "(" [ attr_arg { "," attr_arg } ] ")" ] ;   (* a dotted name has no spaces, 3.2 *)
attr_arg    = expr [ "=" expr ] | "package" ;                       (* `k = v`; `@sealed(package)`; see Attributes *)
import_decl = "import" ( path | rel_path ) ( "." "*" | [ "as" IDENT ] ) ;
path        = IDENT { "." IDENT } ;
rel_path    = ( "./" | "../" { "../" } ) IDENT { "/" IDENT } ;      (* parsed only to report N0201, 7.3 *)
const_decl  = "const" IDENT [ ":" expr ] "=" expr ;
fn_decl     = [ "unsafe" ] "fn" IDENT "(" [ params ] ")" [ result ] [ block ] ;
                (* without a block only right after an attribute: an intrinsic; see Bindings, functions and loops *)
c_fn_decl   = "extern" STRING fn_decl ;                             (* a Charmi body with the C ABI, 7.2 *)
result      = [ expr ] [ "!" [ "impl" ] ] expr ;                     (* `T`, `E!T`, `!T`, `impl fn(..) R`, 3.3 *)
                (* an expression that starts on the line of the ")": also `Meters / Seconds` (3),
                   `comptime if c { T } else { U }` (6.1); a "{" after it opens the body, never a struct literal *)
params      = param { "," param } [ "," ] ;
param       = { attribute } [ "comptime" ] IDENT ":" [ ".." ] expr [ "=" expr ] ;
                (* "..": a macro's variadic parameter (6.4) or a method family's argument tuple (3.2);
                   attribute: `@noescape` / `@escapes`, 4.4; "= expr": a default, 3 *)
extern_block= "extern" STRING "{" { extern_fn } "}" ;
extern_fn   = { attribute } [ vis ] "fn" IDENT "(" [ params ] [ "," "..." ] ")" [ expr ] ;
test_decl   = ( "test" | "bench" | "fuzz" ) STRING [ "(" params ")" ] block ;   (* 7.5 *)

block       = [ "unsafe" | "comptime" ] "{" { stmt } [ expr ] "}" ;
stmt        = let_stmt | var_stmt | const_decl | assign | defer_stmt | errdefer_stmt | "expect" expr
            | "measure" block | expr ;                              (* measure: the timed block of a `bench`, 7.5 *)
let_stmt    = "let" pattern [ ":" expr ] "=" expr [ "else" [ "|" IDENT "|" ] block ] ;
var_stmt    = "var" IDENT [ ":" expr ] "=" expr [ "else" [ "|" IDENT "|" ] block ] ;
assign      = place ( "=" | "+=" | "-=" | "*=" | "&=" | "|=" | "^=" | "/=" | "%=" | "<<=" | ">>="
                    | "+%=" | "-%=" | "*%=" ) expr ;
defer_stmt  = "defer" ( block | expr | "_" "=" expr | let_stmt | var_stmt ) ;   (* run at every exit; 4.6 *)
errdefer_stmt = "errdefer" ( expr | "_" "=" expr | let_stmt | var_stmt ) ;   (* one call, run on error exits; 4.6 *)
                (* `_ = e` discards the call's result on purpose; any other assignment there is S0001 *)

expr        = unary { BINOP unary } | expr "is" pattern | expr "as" unary ;   (* precedence table below *)
unary       = ( "-" | "not" | "~" | "&" [ "mut" ] | "*" | "try" ) unary | postfix [ "!" unary ] ;
postfix     = primary { "(" [ expr { "," expr } [ "," ] ] ")" | "." ( IDENT | INT | KEYWORD ) | "[" expr "]" | "?"
                      | "{" [ field_init { "," field_init } [ "," ] ] "}" } ;
                (* `xs[a..b]` slices; `T { .. }` is a struct literal *)
field_init  = IDENT [ ":" expr ] ;
primary     = literal | IDENT | "." IDENT | BUILTIN "(" [ expr { "," expr } ] ")"
            | "(" [ expr { "," expr } [ "," ] ] ")" | array_lit | block | if_expr | match_expr | loop_expr
            | select_expr | closure | "break" [ expr ] | "continue" | "return" [ expr ] | "comptime" expr
            | "quote" block | type_expr ;                           (* quote: 6.4 *)
literal     = INT | FLOAT | STRING | HEX_STRING | CHAR | "true" | "false" | "null" | ( INT | FLOAT ) "in" unit ;
array_lit   = [ "&" ] "[" [ expr { "," expr } [ "," ] ] "]" ;          (* `[x] ** N` repeats, 3 *)
if_expr     = [ "comptime" ] "if" cond block [ "else" ( if_expr | block ) ] ;
cond        = expr ;                      (* `and`-joined conjuncts may be pattern tests; see Pattern tests *)
match_expr  = [ "comptime" ] "match" expr "{" { pattern "=>" ( expr "," | block [ "," ] ) } [ pattern "=>" expr ] "}" ;
                                          (* the last arm's `,` is optional; no guards: compare in an `if` in the arm *)
loop_expr   = "while" cond block | "loop" block
            | [ "comptime" | "inline" ] "for" [ "try" ] pattern "in" expr block ;   (* `for try`: 5.1 *)
                                          (* no loop labels: `break` and `continue` act on the innermost loop *)
select_expr = "select" [ "biased" ] "{" { ( [ "let" pattern "=" ] expr | "else" ) "=>" expr "," } "}" ;   (* 7.4 *)
closure     = "fn" [ "|" [ capture { "," capture } ] "|" ] "(" [ cparam { "," cparam } ] ")" [ expr ] block ;
capture     = [ "var" | "&" [ "mut" ] ] IDENT ;                     (* 3.3 *)
cparam      = [ "comptime" ] IDENT [ ":" expr ] ;

type_expr   = { attribute } ( struct_type | enum_type | union_type | interface_type )
            | fn_type | dyn_type | distinct_type | expr "in" unit    (* units, 3 *)
            | "?" unary | "*" [ "mut" ] unary | "&" [ "mut" ] unary | "[" [ expr ] "]" [ "mut" ] unary ;
                (* `[]T`, `[]mut T`, `[N]T`, `[_]T` *)
fn_type     = [ "extern" STRING ] "fn" "(" [ fn_type_param { "," fn_type_param } [ "," ] ] ")" [ expr ] ;
fn_type_param = [ "@noescape" | "@escapes" ] [ IDENT ":" ] expr ;  (* 4.4; names: all or none, 3 *)
dyn_type    = [ "linear" ] "dyn" [ "&" ] ( path | "(" expr ")" ) [ "(" expr ")" ] ;
                (* 3.5; `dyn I`, `dyn &I`, `dyn (Iter(u8))`; `dyn I(&x)` makes a view; see `dyn` forms below *)
distinct_type = "distinct" [ "(" option { "," option } ")" ] expr ;
option      = "." IDENT [ "=" expr ] ;                              (* .additive .all .secret .niche .scale, 3 *)
struct_type = [ vis "destructure" ] [ "linear" ] "struct" "{" { member } "}" ;   (* destructure: 7.3 *)
member      = { attribute } [ vis [ "mut" ] ] ( IDENT ":" expr [ "=" expr ] "," | fn_decl | const_decl | family ) ;
family      = "fn" "[" IDENT "in" expr "]" "(" params ")" [ result ] block ;   (* method family, 3.2 *)
enum_type   = [ vis "destructure" ] [ "linear" ] "enum" [ "(" expr ")" ] "{" { variant "," } { member } "}" ;
variant     = { attribute } IDENT [ "(" expr { "," expr } ")" ] [ "=" expr ] ;
                (* `@from`: error lifting, 5.1; `= N`: discriminant, 3 *)
union_type  = "union" "{" { IDENT ":" expr "," } "}" ;
interface_type = "interface" "{" { path [ "," ] | "const" IDENT ":" expr [ "=" expr ]
                                 | "fn" IDENT "(" [ params ] ")" [ result ] [ block ] } "}" ;   (* 3.5 *)
                (* members are separated by a new line or `,` (S0001 otherwise) *)

pattern     = alt { "|" alt } ;
alt         = single [ ( ".." | "..=" ) single ] ;                  (* literal ends; see Range patterns *)
single      = "_" | IDENT | "var" IDENT | literal | "-" ( INT | FLOAT )
            | ( path | "." IDENT ) [ "(" pattern { "," pattern } ")" | "{" field_pats "}" ]
            | "(" pattern { "," pattern } [ "," ] ")" ;
field_pats  = [ field_pat { "," field_pat } ] [ [ "," ] ".." ] ;
field_pat   = [ "var" ] IDENT [ ":" pattern ] ;
```

### Operator precedence (high to low)

| Level | Operators | Associativity |
| --- | --- | --- |
| 1 | postfix: call, `.field`, `[i]`, `?` | left |
| 2 | prefix: `-` `not` `~` `&` `&mut` `*` `try` | right |
| 2a | `as` (conversion, 3.4) | left |
| 3 | `*` `/` `%` `*%` (wrapping), `**` (array repetition, 3) | left |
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
| 14 | `..` `..=` (range, below) | none (no chaining) |

Chaining a comparison (`a < b < c`) is S0201, chaining a range (`0..2..3`) S0001.  As binary operators `&&` and `||` are S0202 (syntax from another language) with
the fix (`and`, `or`).  In prefix position the tokens `&&`, `**` and `??` are each two prefix operators: `&&T` is a
reference to a reference (`&&mut c`), `**p` two dereferences, `??T` an option of an option.  There is no prefix `!`: `!b` reads as the error-union type `!T` (3), so in a value position it
is N0006, whose help names `not`.  A unit value `LIT in U` (3) is one operand, as a literal is, so a prefix operator
applies to all of it: `-3.0 in m` is `-(3.0 in m)`.  The pattern after `is` takes the `|` alternatives that follow it
(`x is .A | .B` is one test, not a bitwise or).

The struct-literal ambiguity (`if x { ... }`) is resolved like Rust: struct literals are not allowed directly in `if`/`while`/`match`/`for` heads unless parenthesized.

**Braces after an operand.**  A `{` on the line of a name, a path, a call or a builtin call is read as follows.  In the
head of an `if`, `while`, `match` or `for` it opens the body; the one exception is a method path `x.m { .. }` whose
braces close, after which the head goes on on that line (`?`, `.`, a binary operator, `is`, `as`, `{`) and its body opens
on that line: those braces are a brace argument (6.4).  Outside a head the braces are read as a struct literal with
ordinary lexing; when that reading is malformed they are a brace group instead (6.4), and the problems of the
struct-literal reading are reported only if the operand turns out to be no macro, so a mistake in a struct literal is
an error at the mistake.  A call argument that starts with `{` and the body of `quote` are always brace groups.  In a
head, `break` and `return` take no `{ .. }` as their value: in `for x in a ?? break { .. }` the block is the body.

**`dyn` forms.**  After `dyn` (or `linear dyn`) comes the interface: a path, or any type expression in parentheses
(`dyn (Iter(u8))`), with `&` before it for the shared view type (`dyn &I`).  One argument in parentheses after the
interface makes it a conversion (`dyn I(&x)`, `linear dyn I(b)`, 3.5), and what follows belongs to the whole
expression: `dyn Shape(&t).area()` calls `area` on the view.  S0001: `dyn` without an interface, `dyn &mut I` (a
`dyn I` is the mutable view), `dyn &I(x)` (the `&` goes on the argument), a conversion with no argument or with
several, and `linear dyn &I` (an owning value has no shared form).

### Bindings, functions and loops

- `let` binds a name once; assigning to it is T0601, whose help offers `var`.  `var` declares a mutable local.  `let
  mut x` is S0001 (write `var x`), as is `->` before a result type.
- A named function is declared at module level or in a type's body.  A `fn` declaration inside a block is S0101: use
  a closure (3.3) or a module-level function.
- A function has a body.  Three kinds of function have none: a method of an interface without a default (3.5), a
  function of an `extern` block (7.2), and a function that stands right after an attribute, which is how the standard
  library declares its intrinsics (`@intrinsic("math.sqrt") pub fn sqrt(x: f64) f64`; observed).  Any other function
  without a body is S0001.
- `expect COND` is a statement of the body of a `test`, `bench` or `fuzz`, and of a closure written there; in any other
  function it is S0101 (7.5).
- The value of a `break` or a `return` starts on the keyword's line; an expression on the next line is the next
  statement (observed).
- `loop { .. }` is the one loop with a value: `break v` ends it with `v` (`let first = loop { if i * i > 50 { break i }
  i += 1 }`).  `break v` in a `while` or a `for` is an error whose help names `loop`; a plain `break` leaves any loop.

### Attributes

- An attribute stands before what it applies to: a declaration, a field, a variant, a parameter or a type expression.
  Several may stand in a row, before the visibility: `@inline @export("f") pub fn f() void { .. }`.
- Its name is one name or a dotted path written without spaces (3.2).  Its arguments are expressions, `name = value`
  pairs, and the word `package` (`@sealed(package)`).
- At module level an attribute with no declaration after it belongs to the module: `@link("m")`, also as the last line
  of a file (observed).  `@doc` is the exception: it documents the declaration after it and needs one (Tokens above).
- Where no attribute may stand (observed): before a `test`, `bench` or `fuzz` (S0101, as a visibility there; `@doc`
  may), before a member of an interface (S0001; `@doc` may), and after a variant (`Io(IoError) @from` is S0001:
  attributes go before the variant).  `@doc` and `pub` before a module-level macro call are S0101: the items a macro
  makes carry their own docs and visibility.

### Limits and recovery

- **Nesting.**  The parser nests at most 256 levels of blocks, expressions, types and patterns.  The token that would
  start level 257 is I0102, and nothing after it in the file is parsed or reported (observed; the limit is this
  compiler's, not the language's).
- **A block that is never closed** (observed).  The file ending inside braces is S0002, once, at the innermost `{`
  left open.  Inside braces, a line that starts an item in column 1 (`fn`, `pub`, `const`, `import`, `extern`,
  `unsafe`, `package` or an attribute; observed for `pub fn`) ends every open block when the braces of the rest of the file cannot close them
  all; the item is then parsed as usual.  The one S0002 is at the block whose `}` stands at another indentation than
  the first line of its statement, or, when there is none, at the innermost `{` left open.  A file that ends inside a
  raw brace group is M0002 at the group's `{` (6.4), with no S0002 for the delimiters around it.

### Ranges

`a..b` is the integers from `a` up to but not including `b`, and `a..=b` includes `b`.  A range is written in three
places: as the iterable of a `for` (`for i in 0..n`), as a slice index (`xs[a..b]`, `xs[a..]`, `xs[..b]`,
`xs[a..=b]`, `xs[..=b]`; the bounds are proven in range, P0001, 5.3), and as a pattern (Range patterns below).  A range as a
value anywhere else (`let r = 0..3`) is I0002.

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

- **Placeholder.** `rhs` must contain at least one `_`; a pipeline whose right-hand side has none is T0105 (the value would be silently dropped). `_` refers to the nearest enclosing pipeline. Outside the right-hand side of a pipeline, `_` is only the discard target `_ = e`, the wildcard pattern and a parameter name that binds nothing (several parameters of one function or closure may be `_`: `fn (_, v) { .. }`); used as a value there it is T0106.
- **Linearity and borrowing.** The hidden local follows the ordinary rules: a linear `lhs` must be consumed exactly once by `rhs` (`L0001`/`L0101` otherwise), an affine `&mut` may be used once, and copyable values may be used any number of times. `&x |> f(_)` pipes a borrow.
- **Closures.** `_` may not appear inside a closure body in `rhs` (T0107); captures stay explicit (3.3), so bind the value with `let` first.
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
  already match is T0203.  Ranges may overlap: the first matching arm wins.  This holds for every integer type,
  `u128` and `i128` included.  A `comptime_int` column has no finite set of values: its ranges are tested in order
  and a `_` arm is required.
- Ranges combine with `|`, nest in tuples, structs and payloads, and work in `is` tests and comptime code.  A named
  constant is not a bound (S0001): compare in an `if` inside the arm.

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
changes its captures).  It binds a value, so `var` in a pattern matched through a reference is `T0201`.  `var` declares one name: `var (a, b) = e` is `S0001`, whose message writes `let (var a, var b) = e`.

