# Inventory 1: the language from docs/spec (cp-next main 1c487a2ed)

Sources: `NN:L` = `docs/spec/NN-*.md` line L (lines are whole paragraphs); `codes:` = charmc/src/codes.charmi.
"(inferred)" = not stated, deduced. "(observed)" = black-box run of build/bin/charmc (charmc 80cacb2d75f8),
probe files in scratchpad/probe/. "CONFLICT" = two sources disagree. UNKNOWN = spec silent, not observable cheaply.
## 1. Lexical
### 1.1 Files, statements, lines
- Source UTF-8, extension `.charmi`; one file = one module (02:3, 07:35).
- No semicolons; `;` is S0001 (02:4). CONFLICT: codes S0202 summary lists `;` and "a non-Charmi operator".
- A statement ends where the next begins; newlines matter in exactly two places (02:4-9):
  - a line starting with `(` or `[` begins a new statement (not a call/index of the previous expression);
  - a line starting with `-`, `*`, `**` or `&` begins a new statement (negation, deref, reference).
  - any other binary operator at line start continues the expression (`+`, `and`, `|>`, ...); an operator at line end continues.
  - inside `( )`, `[ ]` and argument lists newlines are insignificant.
- Leading `|>` on the next line continues a pipeline (02:168).
- `is` is an operator only after a complete operand ON THE SAME LINE (02:39, 02:178).
- `expect` statement: keyword at statement start followed on the same line by an expression; `expect(x)` (no space) is a call (07:72).
- Method-macro brace argument without parens must be on the call's line (06:183).
### 1.2 Comments and doc
- `//` to end of line. No block comments (02:20).
- `///` doc comments attach to the next item/field/variant/interface member; Markdown; a ```` ``` ```` or ```` ```charmi ```` fence in one is a doc test run by `charmi test`; rendered by `charmi doc` (02:20).
- `@doc("text")` = `///` sugar on any declaration (item, field, variant, interface member); the doc = all `///` runs and `@doc` args joined by `\n` in source order; argument one string literal (S0001 otherwise); `@doc` with no following declaration S0001; before a type expression T0701 (02:21). Each inferred-error-set variant keeps the source variant's `///` (05:8).
- Inside a macro brace group, `//` right after a non-space byte is text, not a comment (`https://x.org`) (02:20, 06:188).
- Comment conventions read by tools: `// SAFETY:` (audit, 07:5, 07:9); `// fmt-allow: too-long-file REASON` (07:204); tests: `// expect-output:`, `// expect-error: L0001 at line N` (08:71-72).
### 1.3 Identifiers
- `[A-Za-z_][A-Za-z0-9_]*`; PascalCase for types/variants is convention only (02:32).
- Exception: micro sign `µ`/`μ` starts a unit-symbol name only after `in`, `*`, `/` or `(` in a unit (03:69).
### 1.4 Literals
| Form | Rule | Src |
|---|---|---|
| Integer | `123`, `0x7f`, `0b1010`, `0o17`, `_` separators (`1_000_000`); optional suffix `u8 u16 u32 u64 u128 usize i8 i16 i32 i64 i128 isize` (`3u8`). Unsuffixed: `comptime_int` until coerced; untyped `let` makes it `i32` | 02:33 |
| Integer (observed) | `0b1_0`, `0xff_ff`, `1_000u16` accepted; comptime_int arithmetic folded then range-checked (`0x7fffffff + 1` into i32 is T0401) | probe c |
| Float | `1.5`, `2e10`; suffix `f32`/`f64`; unsuffixed `comptime_float`; untyped `let` makes `f64` | 02:34 |
| Float (observed) | `1.5e-3`, `1e3` accepted; `.5` is S0001 ("expected a name after `.`") | probe a,b |
| String | `"..."`, escapes `\n \t \\ \" \0 \x7f \u{1F600}`, UTF-8 encoded; type `&[N]u8` (reference to static bytes, N bytes); coerces to `[]u8`, and to `Str` with compile-time UTF-8 check (T0403) | 02:35 |
| String escapes (observed) | the compiler accepts also `\r`, `\'`, `\{`, `\}` (help text: "`\n`, `\t`, `\r`, `\0`, `\\`, `\"`, `\'`, `\{`, `\}`, `\xNN` and `\u{XXXX}`"); unknown escape is S0004. CONFLICT with 02:35 list | probe b |
| Multiline raw string | consecutive lines starting (after indentation) with `\\`; text after `\\` is one line; joined with `\n`; no escapes | 02:35 |
| Hex byte string | `x"de ad be ef"`: hex-digit pairs (either case), spaces/tabs/newlines between bytes not inside one; same type as `"..."`; coerces to `Str` only if UTF-8 (T0403); bad char or odd digits S0007 | 02:36 |
| Char | `'a'`: type `u32` (Unicode scalar) unless context expects another integer type (`b == '\n'` with `b: u8`; `let c: u8 = 'z'`), T0401 at the literal if the code point does not fit | 02:37 |
| Char (observed) | `'ab'` is S0003 "character literal must contain exactly one character"; `'\''` accepted | probe b |
| Byte char | `b'a'`: type `u8` | 02:37 |
| Bool/null | `true`, `false`, `null` (keywords) | 02:38, 02:84 |
| Unit value | `(INT\|FLOAT) "in" unit`: `3.0 in m/s` = `(f64 in m/s).from(3.0)`; float literal over f64; integer literal over i64 when every symbol is whole-number, else over f64 (`3 in m` asks for `3.0`); a suffix names the number type (`3.0f32 in m` T1101); only a literal takes `in`; `-3.0 in m` = `-(3.0 in m)` | 02:84, 03:69 |
| Array | `[a, b]`, `&[a, b]`, `[x] ** N`, `&[]` | 02:85, 03:32, 03:194 |
- No string interpolation; formatting is through `fmt`-family macros with `{}` placeholders (6.1 text.fmt 06:56; println 09:13) (inferred: no interpolation syntax exists in the grammar).
- No byte-string `b"..."` form in spec (only `b'a'` and `x"..."`) (inferred from 02:35-37).
### 1.5 Keywords (39, 02:38)
`fn struct enum union interface type const let var mut if else while for in loop break continue return match comptime pub import package extern unsafe linear dyn and or not true false null defer errdefer try as quote`
### 1.6 Contextual keywords (identifiers except in one position, 02:39)
| Word | Keyword position | Src |
|---|---|---|
| `is` | pattern test after a complete operand on the same line when a pattern follows (`fn is(..)`, `let is`, `x.is(..)` stay names) | 02:39, 02:178 |
| `impl` | before the `fn` of a result type (`impl fn(..) R`, `!impl fn`, `E!impl fn`) | 02:39, 03:186 |
| `distinct` | before a type or an option list | 02:39 |
| `select`, `biased` | before `{` | 02:39, 07:58 |
| `inline` | before `for` | 02:39 |
| `test`, `bench`, `fuzz` | before a string at module level | 02:39, 07:74-76 |
| `measure` | before `{` in a `bench` | 02:39, 07:76 |
| `expect` | at the start of a statement | 02:39, 07:72 |
- Words used with keyword-like meaning but in NO list: `destructure` (02:105 `vis "destructure"`), `error` (`error.Name`, 05:8, 05:11), `Self` (03:245), `self` (3.1), `_` (02:171), `inch` (unit symbol since `in` is a keyword, 03:69). See 14.
### 1.7 Builtins and attributes token
- `@` + identifier is one token: builtin call (`@type_of(x)`) or attribute before a declaration, field, variant, parameter or type expression (02:40).
- Annotation names may be dotted paths written without spaces: `@json.field`; `@json .field` is S0001 (03:99).
### 1.8 Punctuation / operator tokens named by the spec
`( ) [ ] { } , . : = => ->`(CIR only) `| ! ? ?? |> .. ..= ... & &mut * ** + - +% -% *% / % << >> ^ ~ == != < <= > >=`
assign: `= += -= *= &= |= ^= /= %= <<= >>= +%= -%= *%=` (02:69-70); `$`, `$$`, `$( .. )*` inside `quote` (06:169).
- `|>` single token (02:174); `??` single token, so `?` twice is `(x?)?` (05:14).
- `&&`, `||` are S0001 with fix `and`/`or` (02:144). (codes S0202: "a non-Charmi operator".)
- No `**=`, no `!` boolean operator (`not`), no unary `-%` (`V.splat(0) -% v`, 03:286) (inferred from grammar).
### 1.9 Operator precedence (02:126-142; high to low)
| Lvl | Operators | Assoc |
|---|---|---|
| 1 | postfix: call, `.field`, `[i]`, `?` (also struct literal `T{..}`, 02:77) | left |
| 2 | prefix: `-` `not` `~` `&` `&mut` `*` `try` | right |
| 2a | `as` | left |
| 3 | `*` `/` `%` `*%`, `**` (array repetition) | left |
| 4 | `+` `-` `+%` `-%` | left |
| 5 | `<<` `>>` | left |
| 6 | `&` | left |
| 7 | `^` | left |
| 8 | `\|` | left |
| 9 | `==` `!=` `<` `<=` `>` `>=`, `is` | none: chaining comparison S0201 |
| 10 | `and` | left |
| 11 | `or` | left |
| 12 | `??` | right |
| 13 | `\|>` | left |
| 14 | `..` `..=` | none: chaining S0001 |
- Units: `in` binds tighter than `[]`, `?`, `&` in types (`[]f64 in m` = slice of `f64 in m`) (03:67).
- `postfix [ "!" unary ]` in `unary`: `E!T` as an expression-level type operator (02:75).
### 1.10 Macro brace-group lexing (06:185-192, 06:236)
1. Raw `Group` tokens only for brace groups in argument position: after `(` or `,` in a call, or directly after a call's `)`; elsewhere braces parse normally.
2. Depth counter from 1 after `{`; unescaped `{` +1, `}` -1; ends at 0.
3. Braces in strings, chars, comments not counted (group is lexed as real tokens).
4. `\{`, `\}`: ordinary brace punctuation tokens marked `escaped: true`, do not change depth.
5. `\\` in a raw group is a literal backslash token; backslash before anything else is an ordinary token.
6. Unterminated group: M0002 at the opening brace + note at EOF.
7. Invalid tokens (`@#`) lex as `Token.Punct` single characters.
8. Unterminated string/char (`Don't`, lone `"`) is one `Punct` of one byte (two for `b'`) plus an S0003 kept and reported only if the group is read as code.
9. Parser stores such arguments as `RawGroup(tokens, span)`; checker converts them per callee parameter type.
## 2. Grammar (EBNF of 02:44-122 plus prose forms)
### 2.1 EBNF productions (names as in the spec)
| Production | Form (abridged) | Notes |
|---|---|---|
| `module` | `["package" IDENT {"." IDENT}] {item}` | package line must name the file's dir (N0202, 07:86) |
| `item` | `{attribute} [vis] (fn_decl\|const_decl\|import_decl\|extern_block\|c_fn_decl) \| test_decl \| "comptime" block \| call` | `call`: module-level macro call (6.4) |
| `vis` | `"pub" ["(" ("package"\|"test") ")"]` | |
| `attribute` | `"@" IDENT ["(" [expr {"," expr}] ")"]` | `k = v` args too (3.2) |
| `import_decl` | `"import" (path\|rel_path) ("." "*" \| ["as" IDENT])` | |
| `path` | `IDENT {"." IDENT}` | |
| `rel_path` | `("./"\|"../" {"../"}) IDENT {"/" IDENT}` | CONFLICT: 07:35 relative import is N0201 |
| `const_decl` | `"const" IDENT [":" expr] "=" expr` | |
| `fn_decl` | `["unsafe"] "fn" IDENT "(" [params] ")" [result] block` | |
| `c_fn_decl` | `"extern" STRING fn_decl` | Charmi body with C ABI (7.2) |
| `result` | `[expr] ["!" ["impl"]] expr` | `T`, `E!T`, `!T`, `impl fn(..) R` |
| `params` | `param {"," param} [","]` | |
| `param` | `{attribute} ["comptime"] IDENT ":" [".."] expr ["=" expr]` | `..`: variadic macro param or method-family tuple; attrs `@noescape`/`@escapes`; `= expr` default |
| `extern_block` | `"extern" STRING "{" {extern_fn} "}"` | |
| `extern_fn` | `{attribute} [vis] "fn" IDENT "(" [params] ["," "..."] ")" [expr]` | C variadic |
| `test_decl` | `("test"\|"bench"\|"fuzz") STRING ["(" params ")"] block` | |
| `block` | `["unsafe"\|"comptime"] "{" {stmt} [expr] "}"` | tail expr = value |
| `stmt` | `let_stmt\|var_stmt\|const_decl\|assign\|defer_stmt\|errdefer_stmt\|"expect" expr\|expr` | |
| `let_stmt` | `"let" pattern [":" expr] "=" expr ["else" ["\|" IDENT "\|"] block]` | let-else |
| `var_stmt` | `"var" IDENT [":" expr] "=" expr ["else" ["\|" IDENT "\|"] block]` | |
| `assign` | `place (= += -= *= &= \|= ^= /= %= <<= >>= +%= -%= *%=) expr` | `_ = e` discard (prose) |
| `defer_stmt` | `"defer" (block\|expr\|let_stmt\|var_stmt)` | |
| `errdefer_stmt` | `"errdefer" (expr\|let_stmt\|var_stmt)` | one call, no block |
| `expr` | `unary {BINOP unary} \| expr "is" pattern \| expr "as" unary` | |
| `unary` | `("-"\|"not"\|"~"\|"&" ["mut"]\|"*"\|"try") unary \| postfix ["!" unary]` | |
| `postfix` | `primary { "(" args ")" \| "." (IDENT\|INT) \| "[" expr "]" \| "?" \| "{" field_inits "}" }` | `xs[a..b]` slices; `T{..}` struct literal |
| `field_init` | `IDENT [":" expr]` | shorthand `{x}` |
| `primary` | literal, IDENT, `"." IDENT`, `BUILTIN "(" args ")"`, paren/tuple, array_lit, block, if/match/loop/select, closure, `break [expr]`, `continue`, `return [expr]`, `"comptime" expr`, `"quote" block`, type_expr | |
| `literal` | INT, FLOAT, STRING, HEX_STRING, CHAR, true, false, null, `(INT\|FLOAT) "in" unit` | |
| `array_lit` | `["&"] "[" [expr {"," expr} [","]] "]"` | `[x] ** N` |
| `if_expr` | `["comptime"] "if" cond block ["else" (if_expr\|block)]` | |
| `cond` | `expr` | `and`-joined conjuncts may be binding `is` tests |
| `match_expr` | `["comptime"] "match" expr "{" {pattern "=>" expr "," \| pattern "=>" block} "}"` | `comptime match T` arms are types (06:11) |
| `loop_expr` | `"while" cond block \| "loop" block \| ["comptime"\|"inline"] "for" ["try"] pattern "in" expr block` | |
| `select_expr` | `"select" ["biased"] "{" { (["let" pattern "="] expr \| "else") "=>" expr "," } "}"` | |
| `closure` | `"fn" ["\|" [capture {"," capture}] "\|"] "(" [cparam {"," cparam}] ")" [expr] block` | |
| `capture` | `["var"\|"&" ["mut"]] IDENT` | |
| `cparam` | `["comptime"] IDENT [":" expr]` | |
| `type_expr` | `{attribute} (struct_type\|enum_type\|union_type\|interface_type) \| fn_type \| dyn_type \| distinct_type \| expr "in" unit \| "?" unary \| "*" ["mut"] unary \| "&" ["mut"] unary \| "[" [expr] "]" ["mut"] unary` | `[]T`, `[]mut T`, `[N]T`, `[_]T` |
| `fn_type` | `["extern" STRING] "fn" "(" [fn_type_param {","} [","]] ")" [expr]` | |
| `fn_type_param` | `["@noescape"\|"@escapes"] [IDENT ":"] expr` | names all or none (S0001; codes S0302) |
| `dyn_type` | `["linear"] "dyn" ["&"] expr` | `dyn I(&x)` makes a view |
| `distinct_type` | `"distinct" ["(" option {"," option} ")"] expr` | |
| `option` | `"." IDENT ["=" expr]` | `.additive .all .secret .niche .scale` |
| `struct_type` | `[vis "destructure"] ["linear"] "struct" "{" {member} "}"` | |
| `member` | `{attribute} [vis ["mut"]] (IDENT ":" expr ["=" expr] "," \| fn_decl \| const_decl \| family)` | field default `= expr` |
| `family` | `"fn" "[" IDENT "in" expr "]" "(" params ")" [result] block` | method family |
| `enum_type` | `[vis "destructure"] ["linear"] "enum" ["(" expr ")"] "{" {variant ","} {member} "}"` | |
| `variant` | `{attribute} IDENT ["(" expr {"," expr} ")"] ["=" expr]` | `@from`; `= N` discriminant |
| `union_type` | `"union" "{" {IDENT ":" expr ","} "}"` | |
| `interface_type` | `"interface" "{" { path [","] \| "const" IDENT ":" expr ["=" expr] \| "fn" IDENT "(" [params] ")" [result] [block] } "}"` | embedding, assoc consts, defaults |
| `pattern` | `alt {"\|" alt}` | |
| `alt` | `single [(".."\|"..=") single]` | range patterns: literal ends only |
| `single` | `"_" \| IDENT \| "var" IDENT \| literal \| "-" (INT\|FLOAT) \| (path\|"." IDENT) ["(" pattern {","} ")" \| "{" field_pats "}"] \| "(" pattern {"," pattern} [","] ")"` | |
| `field_pats` | `[field_pat {"," field_pat}] [[","] ".."]` | |
| `field_pat` | `["var"] IDENT [":" pattern]` | |
### 2.2 Forms in prose but not in the EBNF
| Form | Src |
|---|---|
| `defer let/var x [: T] = e [else {..}]`, `errdefer let/var ...` | 04:124 |
| `else \|err\|` / `else \|other\|` on let-else (in EBNF) with one-name result/option unwrap semantics | 02:222 |
| `comptime match T { A \| B => .., _ => .. }` (types as arms; `,` between types S0001) | 06:11 |
| `for try x in it` (in EBNF), `comptime for`, `inline for` | 05:10, 06:10 |
| `quote { .. $x .. $( .. )* .. $$ .. }`, `$self.f` path splice | 06:169, 06:183 |
| trailing brace argument `f(a) { .. }`; `x.m { .. }` without parens (same line) | 06:179, 06:183 |
| variadic macro parameter `comptime args: ..Ast(.Expr)` / `..Tokens` | 06:181 |
| bench `measure { }` block | 07:76 |
| `pub mut`, `pub(package) mut`, `pub(test) mut` fields; `mut` without `pub` S0001 | 07:36, 07:113 |
| `pub(package) destructure`, `pub(test) destructure`, `pub destructure` | 07:113 |
| enum shorthand `.V`, `.V(x)`; `error.Name` | 05:8 |
| `Ok()` zero-arg; `.Done()` | 03:194 |
| `x ?? return ..`, `?? break`, `?? continue` | 05:14 |
| unit types: `N in U`, U = symbols, `1`, `*`, `/` (left to right), `^n`/`^-n` (1..64), parens; in types `A * B`, `A / B`, `1 / B` of units | 03:63, 03:67 |
| `[_]` array length in `let`/`var`/`const` type with array-literal initializer | 03:32 |
| attribute on a type expression: `@repr(c)`, `@satisfies(..)`, `@annotation`, `@sealed`, `@linear(manual)`, `@not_sync` | 03:253, 07:45, 04:226 |
| `@release` before a method; `@from` / `@from(T, ..)` before a variant | 04:124, 05:11 |
| `@export("sym" [, replace_libc])` before `pub fn` | 07:26-27 |
### 2.3 Lookahead, special cases, context dependence
1. Newline-sensitive statement starts (1.1).
2. Struct literals not allowed directly in `if`/`while`/`match`/`for` heads unless parenthesized (Rust rule) (02:147); same for struct patterns in `if`/`while` heads: `if p is (Point {..})` (02:205).
3. `fn (`: closure if a `{` follows on the same line after params and optional result type, else a fn type; in a `no_struct` context (a declaration's result type, an `if` head) always a type (03:182).
4. `is` operator only after a complete operand on the same line and when a pattern follows (02:178).
5. Contextual keywords (1.6), each needing one-token lookahead.
6. `expect` vs `expect(x)`: space-sensitive (07:72).
7. Macro brace arguments: lexer decides by position (1.10); parse deferred until callee known (06:236); in an `if`/`while`/`match`/`for` head a group is the head's block unless the head continues after its `}` on that line (`?`, `.`, binary op, `is`, `as`, `{`) and its block opens on that line (06:183).
8. `x.f { .. }` without parens: method macro call if `m` is one, else M0007 (06:183).
9. `@call` second argument: tuple or `{}` → function form, anything else → method-name form (03:150).
10. `|>` RHS: `_` is the topic; `_` elsewhere only discard target `_ = e` and wildcard pattern (T0106 table); `3 |> [_]u32` `_` is topic not inferred length (03:32).
11. `..` only in `for` iterable, slice index, pattern; elsewhere I0002 (02:154). Open slice bounds `xs[a..]`, `xs[..b]` allowed; in patterns open ranges S0001 (02:299); `xs[a..=]` S0001 (05:52).
12. Range pattern ends must be literals (incl. negative) or chars; named constant S0001 (02:296, 02:307).
13. `let P = if c {a} else {b} else { return }`: first `else` belongs to the `if` (02:243).
14. `.0`/`.1` tuple fields via `"." INT` (02:76); `t.1.0` (observed accepted). Lexer must not read `1.0` there as float (inferred).
15. `-` before INT/FLOAT in patterns (02:117); `-2147483648` literal fits i32 (observed).
16. Unit context: symbols exist only after `in`; `in` also in `for .. in`, family `[name in S]` (03:67, 02:107).
17. `comptime match` arm types separated by `|`, `,` S0001 (06:11).
18. Variant/field annotation bare-name argument naming a `bool` field sets it true (`@arg("Root", positional)`) (03:99).
19. `select` arms: channels matched by expression text (07:58).
20. `match` arm separator: `expr ","` or block without comma (02:88). Last-arm comma optionality UNKNOWN (EBNF requires `,`).
## 3. Types
### 3.1 Kinds and classification (03:3, 04:3, 04:93, 03:97)
- Every type is `free` (copied/discarded implicitly, bitwise copy) or `linear` (consumed exactly once). Linear iff declared `linear` or contains a linear component (computed).
- `T.copyable`: a by-value use copies: free and holding no `&mut` (03:97).
- `&mut T`: free but not copyable: affine, moved, released at end of scope (03:34).
- A struct with only free fields is free unless declared `linear` (04:95).
### 3.2 Primitive types (03:7-17)
| Type | Rules |
|---|---|
| `bool` | `true`/`false`; lowered as `i1` (03:278); size 1 (observed) |
| `i8..i128`, `u8..u128` | two's complement |
| `isize`, `usize` | 64 bits on every target incl. wasm32 (cross C as size_t/ssize_t on wasm: argument saturates, result extended, 08:54) |
| `f32`, `f64` | strict IEEE 754, round-to-nearest-even, same bits on every target; never fused/reassociated/widened; no fast-math, no `fmuladd`/`contract`; x86-64 SSE2 never x87; only `std.math.float.fma`/`fma_f32`/`v.fma` fuse (03:19) |
| `void` | zero-sized unit, value `{}` |
| `never` | type of `return`, `break`, `abort()`; coerces to anything |
| `type` | comptime-only; values are types |
| `comptime_int`, `comptime_float` | arbitrary precision, comptime-only |
| `Range(T, lo, hi)` | integer `T` statically in `[lo, hi)`; built-in comptime constructor; coerces to `T` and wider ranges |
| `Vector(N, T)` | built-in comptime constructor (3.6) |
| `EnumLiteral` | built in, comptime only, `name: []u8`, `at: Span`; coerces to any enum in comptime code (C0003 run time) (03:99) |
| `Tokens`, `Ast(K)`, `AstKind` | comptime-only, free; built-in value kinds of the interpreter (06:165-168, 06:236) |
### 3.3 Compound types (03:21-45)
| Type | Rules |
|---|---|
| struct | `struct { x: i32 }`; nominal (each `struct` expression a distinct type); named by `const` binding; fields reordered by alignment unless `@repr(c)` (08:45); observed `{u8,u64,u8}` size 16 |
| field defaults | `name: T = value`: comptime constant of `T`, evaluated once at declaration (per generic instance), may name module-private items; errors C0001/C0003, wrong type T0001, needs own struct's default T0002; omitted field gets default; `S {}` all defaults; no default on union member or linear-typed field (T0506); missing field without default T0404; invisible field still makes literal N0102 (03:24) |
| linear struct | `linear struct {..}`, or any struct with a linear field (03:26) |
| enum | `enum { Ok(T), Err(E) }`; `enum(u8) {..}` explicit tag type; linear if declared or any payload linear (03:27). Default tag type UNKNOWN (observed: 2-variant enum size 1) |
| enum discriminants | payload-free enum with tag type: `= N`; omitted = previous + 1, first 0; constant, fits tag type, distinct (T0505); `e as u8` = discriminant; `E.try_from(n) ?E`; `@tag_of(&e)` = variant index; stored tag = index (so `@bit_cast` shows index); `@repr(c)` enum stores discriminant (03:28, 07:25) |
| union | `union { a: u32, b: f32 }`; reading a field `unsafe`; fields must be free (03:31) |
| array `[N]T` | N comptime usize; kind follows T; `[x] ** N` repeats copyable element or expression with no linear value / `&mut` at run time (`[None] ** N`); repeating linear/`&mut` T0001 (codes L0107); `[_]T` length inference only in let/var/const type with array-literal init (nested ok; T0005 elsewhere) (03:32) |
| slice `[]T`, `[]mut T` | fat pointer (ptr,len) to borrowed data; always free; LLVM `{ptr, i64}` (03:33, 08:46) |
| `&T`, `&mut T` | shared free copyable; exclusive affine; plain pointers in LLVM (03:34, 08:46) |
| raw `*T`, `*mut T`, `?*T` | free; deref only in `unsafe`; hold no loan (03:36, 07:7) |
| `?T` | sugar for std `Option(T) = enum { Some(T), None }` (03:37) |
| `E!T` | sugar for `Result(T, E) = enum { Ok(T), Err(E) }`; `!T` inferred set (03:38) |
| fn type | `fn(i32, i32) i32` or all params named (`fn(key: []u8) u64`); names not part of type; S0001 for mixing or duplicate names; `@noescape`/`@escapes` before name; function values free (03:39); `extern "c" fn(..)` C fn pointer (07:24) |
| closure | anonymous struct type with call method; linear if captures linear by move (3.3 below) |
| tuple | `(A, B, C)` anonymous structs, fields `.0 .1 .2`; structural (03:40) |
| `Vector(N, T)` | see 3.9 |
| `Box(T)` | std, linear; keeps its allocator; `init(alloc, x) AllocError!Box(T)` (disposable T), `try_init(alloc, x) (AllocError, T)!Box(T)`; `deinit()`, `unbox()` (03:35) |
| `dyn I`, `dyn &I`, `linear dyn I` | see 3.8 |
| distinct | see 3.6 |
### 3.4 Layout facts stated
- `isize/usize` 8 bytes everywhere; wasm32 pointers 4 bytes (08:54).
- Structs: LLVM named struct types, reordered by alignment unless `@repr(c)` (08:45). `@repr(c, packed)` exists (codes T0603 only).
- Enums: `{ tag, [payload bytes] }`; niche: `?&T`, `?*T` null = None (08:45); `?Distinct(.niche)` stores None as niche value, same size (03:45). Observed: `?u32` 8, `?&u8` 8, `enum{A(u64),B}` 16/8.
- Vector numeric size = align = `N * T.size`; mask `<N x i1>` bit-packed, size = align = `ceil(N/8)`; max 512 bits, align ≤ 64 (03:278).
- Slice `{ptr, i64}` (08:46); observed `[]u8` size 16; `fn(u8) u8` size 8; `void` size 0.
- Type too large: size > `isize.MAX` is T0504 (codes only).
- `T.size`, `T.align`, `f.offset` reflect layout (03:97).
### 3.5 Integer/float defaults and inference
| Case | Type | Src |
|---|---|---|
| unsuffixed int literal in untyped `let` | `i32` | 02:33 |
| unsuffixed float literal in untyped `let` | `f64` | 02:34 |
| char literal | `u32` unless an integer type is expected | 02:37 |
| `for i in a..b` with two untyped literal bounds | `usize` if body indexes with `i` (`xs[i]`, `xs[i+1]`, `xs[i..]`), else `i32` (also when body rebinds `i`); chosen syntactically before checking | 05:36 |
| `for i in lo..=hi` constant bounds | `Range(T, lo, hi + 1)` | 05:52 |
| CONFLICT: 9.6 comment `for i in 0..5 { // i: Range(u32, 0, 5)` | vs 05:36 i32/usize rule | 09:162 |
| closure result untyped int literal (tail / first return) | `i32` | 03:184 |
| unit literal `N in U` | i64 or f64 (1.4) | 03:69 |
| `match` arms all built-in constructors | `E!T` from Ok/Err arms (literal alone i32/f64) | 03:194 |
| `if`/`match` arms `&[N]T` and `&[M]T`, no expected type | `[]T` (only join) | 03:194 |
| array literal elements with no expected type | joined the same way, also in tuples; `.Green` takes enum from siblings | 03:194 |
| `&[]` with expected `[]T` | empty slice; none expected T0002 | 03:194 |
| left-out comptime type param | from later param of shape `T`, `&T`, `&mut T`, `[]T`, `[]mut T`, `*T`, `*mut T`, tuple elements, constructor args (`&mut List(T)`), through forwarder constructors; all or none; literals follow typed source; T0004 | 06:63 |
### 3.6 Distinct types, secret, niche, units (03:42-87)
- `distinct B` for integer or float base; nominal, prints by name; literal coerces; `T.from(x)` in, `n.raw()` out; mixing with base/other distinct in operator T1101; `as` into T0402; `n as u64` out widens like base; operator sets: default comparison + hashing (`==`, `<`, Map keys); `.additive` adds `+`, `-` of two values, unary `-`, scaling by base (`d * 2.0`, `d / k`); `.all` every operator and method of base; others T1102; integer rules apply; `fmt` prints base value; usable in `extern "c"` signature with base ABI; `T.try_from(x)` any integer into integer distinct (`None` out of range).
- `.secret` (integer base only; float base T1104): only arithmetic, wrapping, bitwise ops, `as` between secret widths; comparison, branch, secret index or shift amount, `/`,`%` by non-constant, `as`/`try_from` out: T1104; `x.declassify("why")` only way out; literal coerces; `T.from(x)` in.
- `.niche [= N]` (bare = base MAX): integer base, comparison-only, constant in range (T1103 otherwise; never with `.scale`); niche literal/constant or `from(x)` of non-constant x is T1103; `try_from` gives None; `T.MIN/MAX` skip niche; `T.niche: ?B`; `?T` same size.
- Units: every `.additive` type is a base unit; `*`/`/` over one base give product units; cancelling gives base; `1.0 / t` inverse; type-level `A*B`, `A/B`, `1/B`; one product one type, canonical factor order; `1` no scale; printing by const alias (same module, else beside base units, else factors `Meters/Seconds^2`), module path dropped unless ambiguous; different bases T1101; `*`//`/` of non-unit in type I0002; number in unit T1101 (help `.scale`); mixing scales T1101/T0001.
- SI symbols after `in`: `s m kg A K mol cd`, `N J W Pa Hz C V`, scaled `ns us ms min h d mm cm km ft mi g mg L`, `inch`; over i64 `ns us ms` = Nanos/Micros/Millis; SI prefixes `k M G m u n` (`µ`/`μ`) on `s m g A K mol cd N J W Pa Hz C V L` over f64; table symbol wins; no prefix on prefixed/non-SI (N0001); prefixed over i64 T1101; unknown symbol N0001 + nearest; other base T1101; cancel/power 0/number I0002; else S0001 (codes S0303/T1105 cover malformed units); `@unit_symbol("nmi")` user symbols (visible where module or unit imported; no prefix; collision with SI I0002; on non-unit T0701).
- `.scale = U * k | k * U | U / k | U * k / j` (positive integer constants; else I0002; without `.additive` T1103). `x.to(U)`; float target always; integer target only exact up-scale over a wide-enough base (overflow proven, 5.2); otherwise T1102; non-unit target T0001.
- Rounding: `to_round` (ties away), `to_floor`, `to_ceil` → `U` or `?U`; `checked_to(U) ?U` integer units only.
- Printing: `{}` number only; `{:?}` appends unit; `{:u}` unit alone; `{:.2?}`; `{:u}` on non-unit or with `+`/`0`/precision C0005; reads `T.unit`.
- `std.units` contents (03:87); compiler loads std.units implicitly for symbols.
### 3.7 Coercions (complete list across the spec)
| From | To | When | Src |
|---|---|---|---|
| `comptime_int` / char literal | any integer type containing the value | always | 03:190 |
| `comptime_float` | f32/f64 | expected type (inferred from 02:34) | 02:34 |
| `never` | any type | always | 03:190 |
| `&[N]T` | `[]T` | always | 03:190 |
| string literal `&[N]u8` | `[]u8`; `Str` (UTF-8 checked, T0403) | expected | 02:35 |
| known string (literal, `@embed_file`) | `std.str.Str` | expected | 03:190 |
| `&xs` (List(T), or `&List`/`&mut List` value) | `[]T` (= `as_slice()`) | expected | 03:190 |
| `&mut xs` (List) | `[]mut T` | expected | 03:190 |
| `&s` (String) | `[]u8` (= `as_bytes()`) | expected | 03:190 |
| `&"lit"` | `&[]u8` (address of its slice); `&Str` (09:16) | expected | 03:190 |
| `&mut T` | `&T` | always | 03:190 |
| `dyn I` (mutable view) | `dyn &I` | always | 03:190 |
| `T` | `?T` | expected | 03:190 |
| `Range(T,a,b)` | `T`, wider ranges | always | 03:190 |
| error enum / inferred set / `E!T` | function's own inferred set | inside a `!T` function | 03:190 |
| whole `E2!T` result | expected `E!T` (same T) when a variant of E lifts E2 (`@from`) | tail, return, arm, argument | 05:11 |
| `Err(e2)` | `Err(E.V(e2))` | expected `E!T` | 05:11 |
| literal | distinct type / secret type | expected | 03:42-43 |
| `EnumLiteral` | any enum | comptime code only | 03:99 |
| non-capturing closure | `fn` type | expected | 03:184 |
| named fn / non-capturing closure | `fn` type with `@noescape` (checked B0103) | expected | 04:72 |
| `fn` type with promise | same type without promise (not the reverse: T0001) | expected | 04:76 |
| reference arg `&x`/`&mut x`/`&T` var | `dyn I` / `dyn &I` / `?dyn I` view | call argument only | 03:270 |
| `.V`, `Some`, `Ok`, `Err` named as values | `fn(P) R`; `E.V` `fn(P) E`; where `fn(P) ?E` expected returns `Some(E.V(p))`; multi-payload `fn(A,B) E` or `fn((A,B)) E` | expected fn type | 05:13 |
| `Ok()` | `Ok({})` for void payload; `.Done()` likewise | | 03:194 |
| `&[]` | empty `[]T` | expected | 03:194 |
| `&[a, b]` | `[]T` elements checked vs T | expected (also rhs of `==` vs slice) | 03:194 |
| `E!void` function body ending in statement / void tail | `Ok()` | E!void fns and tests | 03:192 |
| closure inferred `!T` | `fn(..) E!T` when every error is a variant of E or liftable by one `@from` | expected | 05:8 |
| `?T` → `T` via `?` | in `E!U` fn when E has `@from(None)` variant | | 05:12 |
- 3.4 calls its list "limited to"; items marked 05/04/02 above are coercions stated elsewhere (see 14).
- "All other conversions use `as` (only numeric widening, which cannot fail) or explicit functions" (03:190).
### 3.8 Casts `as` and conversion methods
| Form | Rule | Src |
|---|---|---|
| `x as U` integer | lossless widening only; signed→unsigned at least as wide only when `x >= 0` proven (P0002) | 05:29, 05:35 |
| `i64` to `f64` | allowed by `as` ("`i64` to `f64` as `as` does") | 03:75 |
| `e as u8` | enum discriminant | 03:28 |
| `n as u64` from distinct | widens like base; into distinct T0402 | 03:42 |
| secret | `as` between secret widths only | 03:43 |
| `v as Vector(N, U)` | lane-wise lossless widening | 03:299 |
| `&x as *T`, `&mut x as *mut T` | safe, ends the borrow | 07:7 |
| `U.try_from(x)` | `?U` narrowing; enums `E.try_from(n)`; vectors; distinct | 05:29, 03:28 |
| `x.truncate(U)` | explicit wrap; vectors lane-wise | 05:29, 03:299 |
| `v.bit_cast(W)` (vector, safe), `value.bit_cast(i32)` (integer, 09:165), `@bit_cast` (unsafe) | | 03:299, 07:5 |
| `T.from(x)`, `n.raw()`, `x.to(U)`, rounding forms, `declassify` | distinct/unit | 3.6 |
| invalid cast | T0402 | codes |
### 3.9 Vectors (03:276-303)
- Lane T: integer 8..64 bits (incl. usize/isize), f32, f64, bool; N power of two 2..64; ≤512 bits. Other shapes: type error naming the rule (Range lane, i128, struct, linear) (codes T1001). Free, never views, structural.
- No C ABI (refused in extern "c" signatures/fn types/`@export`/`@repr(c)`; codes F0102); no vector atomics.
- `V.splat`, `V.from_array`, `v.to_array`, `v[i]` (index proven `[0,N)`, P0001; `V.Index`), `v.get(i) ?T`, `v[i] = x` on mutable places; `&v[i]` error (T1009).
- Operators table: ints `+% -% *% & | ^ ~`, comparisons, `<<`/`>>` by scalar proven `[0,BITS)` (P0104), `/ %` by comptime-constant divisor vector with no zero (and no -1 for signed); `+ - *` and unary `-` P0101; other `/ %` P0102. Floats `+ - * /`, unary `-`, comparisons; `%` not allowed. Masks `& | ^ ~ == !=`; ordering not; `not/and/or` type errors (T1003). Comparisons return masks; mask as condition error (T1002); `for x in v`/`match v` error (T1004).
- Methods: `checked_add/sub/mul ?V`, `saturating_add/sub/mul`, `checked_div/rem`, `shl_wrapping/shr_wrapping`; int `min max clamp count_ones leading_zeros trailing_zeros byte_swap reverse_bits`; float `sqrt floor ceil trunc round round_even abs copysign minimum maximum fma`; masks `select all any count (Range(u32,0,N+1)) to_bits`; `shuffle(b, comptime idx: [M]u32)`, `swizzle` (bad index T1005); reductions `reduce_add_wrapping reduce_mul_wrapping reduce_min reduce_max` (int), `reduce_add reduce_mul` (float, lane order), `reduce_minimum reduce_maximum`, `reduce_and/or/xor`; `truncate(U)`, `bit_cast(W)`, `Vector(N,U).try_from(v)`; `V.load(xs, at) ?V`, `v.store(xs, at) bool`, unsafe `load_unchecked`/`store_unchecked`.
- All vector ops run at compile time bit-identically except NaN payload/sign.
### 3.10 Function, closure, interface and `dyn` types
- Closures (03:182-186): `fn |captures| (params) Ret { body }`; captures `x` (move), `var x` (mutable own copy, call takes `&mut self`, T0602 on a `let`-bound closure), `&x`, `&mut x`; by-value capture read-only (T0601); linear if captures linear by move (or linear `var`); linear closure callable once (`self`); borrow-capturing closures cannot outlive borrows; non-capturing coerce to fn types; parameter types from expected `fn(P..) R` or a `comptime F: fn(..) R` bound (exact types required, T0001); bound result may be `_` (result from body, `F.result`); `_` result elsewhere I0002; untyped param without expected type T0003; left-out result = tail / first return / `void` / `!T` when body uses `?` (error set `@type_of(f).Error`); typeless tail (`None`) T0002; params keep `Pi` exactly (no auto-deref).
- `impl fn(P..) R` result (03:186): body's returned closure type, checked against the fn type; all returns same type (T0001); body checked before signature's first use (self-call before return sets result T0002); `impl` before non-fn or bodyless fn I0002; `!impl fn` / `E!impl fn`; `impl` as parameter type S0001.
- Interfaces (03:202-274): structural method sets, associated constants (with defaults), default methods (checked once at definition, may use only own members), method macros (not members), embedding (union; conflicting T0301). Interface methods no comptime params; no defaults on their params (T0506).
- Satisfaction: every member with equal signature after `Self`→T, receiver kind included except `&Self` satisfies `&mut Self`; defaulted members may be absent; own method wins over default; T0301 at requiring site with one note per member; `T.satisfies(I)`.
- `@satisfies(I, ..)` declared satisfaction (03:253): on struct/enum/union type expr or the binding `const`; ahead of `pub destructure`/`linear`; args comptime, evaluated in type's scope after declarations known (may name itself); each an interface (N0005); `Self`/`@This()` do not name the type there; checked once per type (per instance) after assoc signatures, before bodies; T0301 at the argument; visibility constraint (private method does not satisfy pub interface on pub type); only one error, later uses silent; misplaced / no arg / duplicate T0704.
- Constraints `comptime T: I`: body sees exactly I's members (+ reflection), checked at definition (T0302 otherwise); defaults called on constrained T, through dyn, or `I.method(x)`; plain call on concrete type sees only own methods.
- `dyn I(&x)` / `dyn I(&mut x)`: free view (erased ref + pointer to static fn table; assoc consts in table); `&x` view calls only `&Self`; `&mut x` view `&Self` and `&mut Self`; consuming methods not callable (T0303); view borrows x (view rule 4.4); upcast `dyn Reader(s)` from `dyn Stream`; implicit views only at call arguments (3.7); `&&x` T0001.
- `linear dyn I(b)`: takes a `Box(T)`; linear; must be consumed by one `self: Self` method; interface needs at least one (T0303); table entry unboxes.
### 3.11 Equality and ordering (03:29-30)
- `==`/`!=`: integers, floats (IEEE), bool, raw pointers (address), `?T`, `[]T`, `[N]T`, `&[N]T` (cross-comparable, lengths then elements), tuples/structs/enums whose parts are comparable (derived, declaration order); reads operands (linear enum not consumed).
- No derived `==` (T0006 naming the part): struct/enum declaring own `eql`, linear, closure, union, self-containing, another module's with private field (`pub(package)` counts visible); also results `E!T`, inferred error sets, `dyn` views.
- `==` on tuple/option holding `String` vs literal T0006 (use pattern) (02:271). `Str`/`String` compare by bytes, also inside tuples, arrays, options (09:16).
- Ordering `< <= > >=`: integers, floats, `[]T`/`[N]T`/`&[N]T` of integer T (lexicographic, prefix shorter); `Str`/`String` by bytes; `a.cmp(b)` → `mem.Order`. Not: structs, tuples, enums, `?T`, float sequences (T0006).
- Unsigned `a*b` or `a+b` operand of `==`/`!=` is exact (no trap; false on overflow) (05:24).
- Types compare with `==`/`!=` in comptime code (03:137).
- Vectors: comparisons give masks.
- CONFLICT: 03:305 "like every enum they have no `==` and are tested with `match`" vs 03:29 derived enum `==` (observed: `E.A == E.B` compiles).
### 3.12 Formatting (what the spec says is formattable)
- `{}` of a type with `fn format(self: &Self, w: dyn io.Writer) io.IoError!void` (07:47); error enums at `main` (variant doc or name) (07:47); `Format` interface mentioned (07:70); units `{}`, `{:?}`, `{:u}`, `{:.2?}` (03:83); inferred error set gets `{}` of covering source enum (05:8).
- Comptime `text.fmt` specs: `{}` byte string, integer decimal, bool, type name, unit variant `.Red`; `{{ }}`; `{:spec}` = `[[fill]<|>|^][+][0][width]` and `x X o b`; others C0101 (06:56).
- Run-time `fmt` spec grammar: only fragments (`{:?}`, `{:.2?}`, `name$` mentioned). UNKNOWN: full run-time format spec and which types are formattable.
## 4. Names and modules
### 4.1 Files, modules, packages (07:33-46, 07:80-117)
- One file = one module; module path = file path under source root, `/`→`.`, `.charmi` dropped; directory = package, never a module; optional `package a.b` line must name the dir (N0202); root files have no package line.
- Source root `src/` (configurable `[source] roots`); without charmi.toml, input file's dir; std is root of package `std`; deps under their package name (`-`→`_` for path deps); dep module path = name + file path under its `src/` (`http.http.parse`); git deps also under reverse-DNS id (`com.github.foo.http`); a dep whose root has module of its own name is importable by name alone.
- Search order: own roots, `[source] path`, `-I`/`--path`, direct deps' roots, `std`; first wins; later shadowed → warning N0205 (not compiled); dep-name collisions K0101. Dev-deps visible only to `tests/` root.
- Import cycles allowed (lazy resolution); cycles in constant evaluation T0002 (07:115).
### 4.2 Import forms (07:103-109)
| Form | Brings |
|---|---|
| `import a.b.c` | module as `c` |
| `import a.b.c as x` | module as `x` |
| `import a.b.c.Item` | single pub item |
| `import a.b.c.*` | every pub item (on demand) |
| `import a.b.*` | every module of package `a.b` by short name (on demand) |
- Relative import `import ./util` N0201 (07:35) (grammar has `rel_path`: CONFLICT).
- Conflicts (Java): two single-item imports same name N0203; import vs same-module declaration N0203; single-item shadows on-demand; name from two on-demand imports N0204 at use.
- Undeclared dependency import N0201 with `charmi add` help (07:119).
- Unit symbols of user modules visible where module or unit imported (03:71).
### 4.3 Visibility (07:36, 07:113, 07:45)
| Level | Scope |
|---|---|
| (none) | module-private |
| `pub(package)` | every module in the same package directory |
| `pub` | everywhere |
| `pub(test)` | test contexts only: test/bench/fuzz blocks (incl. nested closures/fns), `*_test.charmi`, modules under `tests/`, inside `pub(test)` decls; N0103 outside (items/variants even in defining module; fields: defining module keeps access); patterns and `T.variants` on `pub(test)` variants allowed; exported items of test modules act as `pub(test)` |
| `pub mut` / `pub(package) mut` / `pub(test) mut` field | writable / `&mut`-borrowable from outside; plain `pub` field of another module's linear struct: assign T0601, `&mut` T0602; through pattern bound `&` (02:313) |
| `mut` without `pub` | S0001 |
| destructure | linear type: defining module; `pub(package) destructure`, `pub(test) destructure`, `pub destructure` (L0103 otherwise) |
| `@sealed` / `@sealed(package)` | construction (literals, variants, constructor values, `@from` lifts, `build`/`build_variant`) only in defining module/package (N0102); fields still readable; exhaustive match allowed; `pub(test)` variant constructible in tests (N0103 outside); misuse I0002 |
- Linear type fields private by default (07:36). (Non-linear struct fields default: private (inferred, N0102).)
- `T.fields` lists fields visible where written; from another package only `pub` (03:127).
### 4.4 Prelude (07:65-68)
`List`, `Map`, `Set`, `String`, `Str`, `Allocator`, `AllocError`, `IoError`, `Env` in every module; `testing` in a file with a `test` block (`expect`, `fuzz` still need `import std.testing`). A local declaration of the same name hides a prelude name. Also implicitly available: `Option`/`Result` sugar, `Box`? (UNKNOWN whether in prelude), `Range`, `Vector` built-in constructors; `std.units` loaded implicitly for `in` symbols (03:67).
### 4.5 Name lookup and shadowing
- Module search path order above; import conflict rules above; prelude below local declarations.
- Associated function / interface method may be named after a built-in type (`fn i64(..)`), reached only after `.`; module-level items, locals, associated constants may not (N0002) (03:93).
- An associated item named like a reflection member wins over it (`T.name`, `Channel(T).send`); use `std.meta.text.name(T)`, `std.meta.send/sync/size/align` (03:137).
- Rebinding a local name is allowed (`let i = ..` inside a for body, 05:36). Warning N0009 when a local shadows an import alias used in the same function (codes only).
- `_` cannot name an item (codes N0008).
- UNKNOWN: precise lookup order among locals, module items, imports, prelude, and built-in type names beyond the above.
### 4.6 Methods and associated items (03:91, 03:166, 03:248, 3.5)
- Functions in a struct/enum body are associated functions; first param `self: Self | &Self | &mut Self` → method syntax `x.f()`.
- Auto-borrow of receiver (`x.len()` takes `&x`); never auto-moves a linear value except a whole local receiver of a `self: Self` method (visible move).
- Method lookup through references ("through references, as for any method", 06:183).
- `x.len` on a struct with no visible `len` field but a `len(self)` method is `x.len()` (09:17).
- Order: type's own members > method family names (03:166); type's own method > interface default (03:251); own `m` > interface method macro (03:248); associated item > reflection member (03:137); release methods of linear `T` lifted onto `?T` (04:135).
- Method families `fn [name in S](self.., args: ..P) R`: one per struct; each field of S gives a method; N0004 for unknown name; T0101 arity; exactly `self` + one `..` param (S0001).
- Method macros: first param `comptime self: Ast(.Expr)`/`Tokens`, return code; `T.m(x, ..)` plain-call form.
- Interface defaults callable as `I.method(x)`.
- No overloading (03:270). Function names unique per scope (N0002 duplicate, inferred).
- Built-in methods named by the spec: see 13.3.
## 5. Expressions and statements
### 5.1 Evaluation order (stated)
- Call operands left to right: method receiver first, then args; indirect/closure/dyn call: callee or view first (04:161).
- `@call(f, t1, t2..)`: each tuple evaluated once, in order, before the callee (03:150).
- Pipeline `lhs` evaluated once into a hidden local (02:158).
- `opt ?? alt`: `alt` only on None (05:14). `o.ok_or(e)`: `e` after `o` always (05:15).
- `select`: each channel expression once before any arm is tried (07:58).
- `xs[e] = v` on a List: index with effects evaluated before the list is borrowed (05:39).
- `std.meta.build` fields in declaration order (03:129). Hand-written struct literal field order: UNKNOWN (source vs declaration).
- Two-phase borrows of `&mut` call arguments (7, rule B-5).
- Defers: innermost scope first, reverse declaration order (04:150).
### 5.2 Places, values, moves, copies
- Places: variable, field path, index, dereference (`p.hits`, `(*s).x`, `xs[i]`) (04:89).
- Free values copy bitwise; linear values move; `&mut` moved (affine) (04:93, 03:34).
- `let`/`var`: `let` immutable binding, `var` mutable; every binding initialized (05:80). Assign to immutable T0601; `&mut` of immutable T0602.
- `_ = e` / `let _ = e` discards (free values; linear L0004).
- Linear values never move out on run-time indexing (`a[i]` I0002), from behind a reference, or out of a constant (L0106).
- Statement-position values: free `E!T` warning T0905; `MUST_USE` type T0908; linear L0004; variant constructor alone warning T0108.
### 5.3 Blocks, control flow
- Block value = tail expression; `if` without `else` must be void (T0801); `break`/`continue` outside loop T0802; `break value` only in `loop` (T0812 in while/for); `break`/`continue` in `while` condition T0805.
- Labels: none in the spec (no labelled loops) (inferred; UNKNOWN whether labels exist).
- `loop`, `while cond`, `while e is P`, `for pat in expr`, `for try`, `comptime for`, `inline for`.
- `while c and e is P { B }` = `loop { if c and e is P { B } else { break } }` (02:201).
- Infinite loops well-defined (no `mustprogress`) (05:82).
- Iteration protocols (05:37-38, 05:10, 07:57): ranges `a..b`, `a..=b`; arrays, slices, named Lists (as slice); `.enumerate()` (index usize); iterators with `next(&mut self) ?X`; fallible `E!?X` with `for try`; `iter()`/`iter_mut()` on named values (borrowed; temporaries live for the loop); `for x in &mut xs` per-element borrows; `for v in &mut rx` channels; linear iterator iterated as `&mut it`; drains. No protocol: T0811. Value of a `for` (`let empty = for h in handles.drain() {..}` yields drain's Empty marker, 09:106) — UNKNOWN general rule.
### 5.4 Pattern matching (02:176-326)
- `match`: arms in order; exhaustiveness required (T0202); unreachable arm T0203; no guards (inferred: none in grammar; "compare in an `if` inside the arm" 02:307).
- Literal patterns, `_`, names, `var x`, enum paths/shorthand with tuple/struct payload patterns, tuple patterns, `|` alternatives, ranges, strings, negative literals, struct field patterns with `..`.
- String patterns on `[]u8`, `[]mut u8`, `[N]u8`, `&[N]u8`, `Str`, `String` (view pattern: borrows only during test); byte equality; needs `_` arm (T0202); other scrutinee T0201.
- Range patterns: integer/char literal ends; exclusive end may be one past MAX; empty/reversed T0201; non-literal or open S0001; exhaustiveness splits at bounds (u128/i128 too); comptime_int column needs `_`.
- Binding modes: matching through `&`/`&mut` binds `&`/`&mut`; field module may not change bound `&` (write T0601); irrefutable `let` destructures through reference; `var name` binds mutable copy (through a reference T0201).
- `|` alternatives that bind the same names allowed in let-else, rejected in plain `let` (02:234).
- Constants and unit variants in patterns are values not bindings (02:234).
- `is` tests (bool form binds nothing, T0204; condition form binds in later conjuncts and body; `or`/`not` cannot bind T0204; borrows a place scrutinee; linear temporary L0001; linear payload drop L0005).
- `let .. else` (02:208-244): else must diverge (T0205), cannot see names; one-name over `E!T`/`?T` unwraps; `|err|` on option T0203; `|other|` binds narrowed non-matching value; annotation types the value.
- `comptime match T` by type equality, first match, C0103 none.
- Pattern of another type T0206 (codes only).
### 5.5 Operators semantics
- `?` postfix: propagate Err (widening/`@from`), or None in `?T` fn, or `@from(None)` (5.1 of spec); `try e` alias; `(x?)?`; `x?.f` warning T0909 (codes only).
- `??` (05:14): see 6.
- `|>` pipelines (02:156-174): placeholder required (T0105), nearest pipeline, `_` in closure T0107, linear lhs consumed exactly once, `&x |> f(_)`.
- Ranges only in for/slice/pattern (I0002 elsewhere).
- `**` array repetition only.
- `&&`, `||` S0001.
### 5.6 Indexing and slicing (05:33-55)
- `xs[i]` proof `[0, len)` (P0001); `xs.get(i) ?&T`; `xs[a..b]` needs `a <= b <= len`; `xs.slice(a,b) ?[]T`; slice len = `b - a` fact; `xs[a..=b]` needs `b < len`; slicing an array place → shared `[]T`; `(&mut b)[a..]` → `[]mut T`; writing through shared slice T0601.
- Index type must be `usize` (T0001 help; codes T0012); vector lanes.
- List indexing = slice indexing; written element uses `as_mut_slice`; method borrow not two-phase.
- `copy_from`, `take(i)`, `swap(i, j)`.
- Temporary list as index base T0006.
### 5.7 Closures: capture rules (3.10); `_` captures none implicitly; per-capture loans in thread checks (04:89).
### 5.8 Strings and formatting built-ins
- Literal → `Str` where expected; `&"lit"` → `&Str`; `Str`/`String` share method names; `==`/ordering/patterns by bytes (09:15-17).
- `io.println(out, fmt, args..)`, `io.print`, `w.println(..)`, `w.print(..)` method macros on `io.Writer` (compile-time-checked format) (03:248, 09:13); `fmt(..).write_to(w)`; `std.str.fmt`.
### 5.9 `comptime` blocks, `unsafe` blocks
- `comptime { }` at module level evaluated at compile time; module-level comptime block must be void (codes C0008); control flow cannot leave a comptime block (codes T0803).
- `comptime expr` primary; `unsafe { }` and `comptime { }` block prefixes (02:65).
- `unsafe` blocks: 10.1.
### 5.10 Statement-level built-ins
- `expect COND` (07:72): = `testing.expect_that(COND)` macro spanned at keyword; needs `import std.testing` (N0001); comparison sides evaluated once, borrowed; messages `expect failed: SRC (left L, right R), line N` / `expect failed: SRC, line N`; literal-only side takes other side's type; outside test S0101.
## 6. Errors
- Error types are ordinary enums; `E!T` = `Result(T, E)` (05:7).
- `!T` (return types only; elsewhere I0002; closures may infer): inferred set = union of error enums the body can propagate; flattened compiler-generated tagged enum `fnname.Error` (closure: `@type_of(f).Error`, printed `{closure@file:line:col}.Error`); member keyed by (source enum, variant name); same variant via two paths is one; `@from(Q) V` with `Q.V` is one (05:8).
- Patterns on sets: `Enum.Name(..)`, `.Name` if unique by name/shape (else T0902), `error.Name` (05:8).
- Copyable set covered by one source enum E gets E's `self`/`&Self` methods and `{}`; mixed sets have none (N0004); `&mut self` methods never (05:8).
- Inference rule for lifting into sets: an enum `Q` that exactly one other source lifts with a one-step `@from(Q)` is not added; its errors enter through that variant (05:11).
- Inferred set needed before known T0903; not nameable / `never` in error union T0907 (codes only).
- `?` / `try`: propagates `Err` with inferred-set widening or `@from` lift (05:9); on `?T` in `?U` fn returns None; on `?T` in `E!U` fn requires `@from(None)` (else T0001); in inferred-set fn on option T0001 (05:12); `?` on hand-back `(E2, T)!R` with all-free handed-back parts drops them; linear part L0004 (05:11).
- `@from` (05:11): `@from Io(IoError)` (bare: payload type is source), `@from(AllocError) OutOfMemory` (payload-free: source dropped; linear source T0705), `@from(A, B) V` several sources, `@from(T)` with payload must equal T (T0705); one variant per source type per enum (T0904); lifting one step only, except nested `V(P.W(q))` when payload enum P lifts Q; `Err(e)` with expected `E!T` builds `Err(E.V(e))`; whole `E2!T` coerces to `E!T`; an `E2` value is not an `E` (T0001); unrelated `?` T0001 with `@from` help; generated code is the hand-written `match` (defer/errdefer see ordinary error return); linear source moves into variant.
- `@from(None)`: payload-free only (T0705), at most one (T0904).
- Variant constructors as functions (05:13); `E.V` alone where a value expected T0101, as statement T0108.
- `??` (05:14): options and references to options only; `E!T` T0901; lazy alt; `alt` T, `?T` (chain), or diverging; through `&?T` gives `&T`; `*r ?? alt` copies.
- Built-in methods `?T`/`E!T` (05:15): `ok_or(e)` (e free), `ok_or_else(f)`, `ok()`, `err()` (dropped side free, L0004), `as_ref()` (temporary B0101), `as_mut()` (T0602), `consume(f)`, `or_dispose()` (N0004 if linear B without deinit), `or_else_back(f)`, `map`, `map_err`; `.Name` args checked against fn's E.
- `for try` (05:10).
- Unused results T0905 (warning) rules (05:17); `MUST_USE` T0908 (05:18).
- Errors may carry linear payloads; hand-back idiom `(E, T)!R` (04:165-173, 05:16).
- `main` (07:47): `pub fn main(env: &Env) !void` or `env: Env` (owns; `env.finish()`); start-up calls `finish` after main for `&Env`; on `Err(e)`: writes `error: ` + `e` via `format` method (payload included), else variant `///` doc when every variant has one, else variant name; exit status 1. No-std form `pub fn main() i32` (09:20). `AllocError` reaching main: `error: Out of memory: an allocation failed.`, exit 1 (05:59). Invalid main signature T0501 (codes). Test error printing uses `Format` (07:70).
- `E!void` body may end without tail → `Ok()` (03:192).
- Every allocating function returns `AllocError`, a hand-back, or an enum with `@from(AllocError)` (05:59).
## 7. Linearity and borrowing (chapter 4) as numbered rules
L-1 The compiler never inserts destruction; a linear value is consumed exactly once on every control-flow path (04:3, 01:7).
L-2 Consuming = (a) by-value argument; (b) return / block value / `break` value; (c) move into struct, enum, array, tuple or closure capture (container carries obligation); (d) destructuring by `let`/`match`/binding `is`/let-else that binds or consumes every linear field (only in defining module or where `pub destructure`); (e) assignment into a `var` place whose old value is consumed, or into a `?T` place proven `None` (04:7-11).
L-3 Proven-None `?T` places: freshly `None` / `[None] ** N`; None branch of `is None`, `is_none()`, `is Some`, `is_some()`, `match`; right after `mem.take`/`mem.replace(.., None)`; killed by mutations, index changes, escaping `&mut`; never through raw pointers; intersected at joins (04:11, 04:39).
L-4 Overwriting possibly-Some `?T` L0003; dynamic: `std.mem.fill(T, &mut slot, v) T!void` (04:11).
L-5 No implicit move out of `a[i]` at run-time index (I0002) — use `take`, `swap`, `mem.replace`, `mem.take`; not from behind a reference or out of a constant (L0106) (04:11).
L-6 A failing-test consumption: a refutable test consumes only where it matches; other variants with linear payloads → L0005 (04:10).
L-7 Checking: on CIR after monomorphization; per linear local state `Live`/`Moved`/`PartiallyMoved(fields)`/`Uninit`; forward dataflow; differing join → L0002 unless a side is `never`; at every `return` and function end all linear locals Moved/Uninit except the returned one; partially moved struct may only be destructured or field re-assigned (04:39).
L-8 Errors: L0001 not consumed on a path; L0101 use after consume; L0002 branch disagreement; L0102 loop consumes outer value without re-init; L0003 overwrite; L0004 discard with `_` or statement; L0005; L0106; L0103 destructure outside module; L0104 consumed while borrowed; L0105 linear capture by non-linear closure / linear closure called twice; L0201-L0206 defer rules; L0006 generic pre-check (04:15-35).
L-9 Free types: copy, ignore, overwrite; bitwise copy; `linear struct` of free fields is a token (04:93-95, 04:187).
L-10 `?` checked like a `return`: linear values held must be consumed, returned in the error, or released by defer/errdefer (04:165).
L-11 Leaks only via `unsafe { std.mem.leak(T, x) }`; `Shared(T)` counted linear handles; counted handles (`Shared`, `Tx`, `Rx`) cannot hold a scoped thread's handle (C0005, also erasing into `linear dyn`); values stored through counted handles may not borrow short-lived storage of the storing frame (B0101; store through parameter checked at caller); std owners may destroy disposable values (free, or linear with `deinit(self: Self) void` and `pub const DISPOSABLE = true`); process end is the only exception; `--leak-check` reports cycles (04:178).
L-12 Derived `deinit` (04:182-227): struct with no own release (`deinit`, `DISPOSABLE`, other `fn name(self: Self)` returning void or `E!T`, `@release`), ≥1 linear field, every linear field's type has `deinit(self) void` or is `?P`/`[N]P` of such or a generic param (rechecked per instance), not `@linear(manual)` → gets `pub const DISPOSABLE = true` and `pub fn deinit(self: Self) void` releasing linear fields in reverse declaration order (arrays last to first, `?P` only when Some) via `std.meta.release_value`; visible to `T.has`, `T.satisfies(std.mem.Deinit)`, `std.mem.disposable`, LSP; hand-written wins; when none derived `x.deinit()` N0004 with reason; `@linear(manual)` takes exactly `manual`, before struct type expr or binding const (I0002 otherwise).
L-13 Method receivers: auto-borrow; never auto-move linear except whole-local receiver (03:91).
L-14 Closures: linear if captures linear by move; called once; non-linear closure capturing linear L0105; `ok_or_else`/`consume`/`or_else_back` functions may not be linear (L0105) (03:184, 05:15).
L-15 Comptime may create and consume linear values; result may not be linear (C0001) (06:34).
B-1 `&x` shared, `&mut x` exclusive; borrowing never consumes (04:43).
B-2 Liveness (simplified NLL): live from creation to last use; while shared live: no move, no `&mut`; while `&mut` live: no use at all (04:44).
B-3 Borrows are of place paths; conflict iff one path is a prefix of the other (`&mut p.hits` and `&mut p.misses` coexist, also through reference params and across threads of one scope) (04:89).
B-4 `for x in &mut xs` over an array borrows only that iteration's element; re-running loop or using `xs` while a thread holds an element B0001; reborrow of `xs: &mut [N]T` implicit (04:89).
B-5 Two-phase call borrows: `&mut` argument (receiver, explicit `&mut x`, passed-on `&mut` place) reserved until the call; later args may read/change the place; activation at call as fresh `&mut`s: conflict with any live borrow incl. other args (`f(&mut s, &mut s)` B0001, `f(&mut s, &s.n)` B0002); moving reserved place L0104/B0002; earlier borrow not used after call no conflict; later arg may change reserved place via its own ended `&mut` (`f2(&mut s, g(&mut s))` ok); not for fn-value calls, intrinsics, literal operands, dyn views (04:45).
B-6 Reserved through call result passed to outer call: later args may only read (write/`&mut` B0001); at outer call live borrows B0002 (04:46).
B-7 B0003: an operand copies a place a later operand of the same call/literal mutates (`f(x, &mut x)`) (04:91).
B-8 No lifetime parameters; a struct holding `&T` (or slice) is a view type (`T.view`); it may be returned only if every reference field derives from a parameter; result borrows from several params keep all borrowed (one shared lifetime) (04:47).
B-9 No self-references: storing a borrow of memory behind `*p` into the value behind `*p` B0101; method results read out of `*self` borrow what `*self` views, not `self` (04:48).
B-10 Call summaries (04:49): per parameter: may be part of result; may be kept beyond call (stored through param, static, untracked pointer, extern fn, thread). Neither → borrowed for the call only; else type-based rule (a `&mut` argument may receive any argument whose type fits; result may borrow from any argument whose type it can point to). Calls through dyn/fn values/extern: type-based except `@noescape`-promised args. Recursive SCCs summarized together (smallest cover). Notes name the callee's storing line. Containers/unsafe not looked into: raw-pointer writes count as kept and returned. Results made from integers/raw pointers borrow every reference argument (`st.column_text(0)` borrows `st`; B0102 if returned while local). Loans stored into a value whose type does not name them (JoinHandle) recorded per receiving parameter.
B-11 `@noescape`/`@escapes` (04:50-88): interface member promise (`@noescape` only) checked against every implementation that declares `@satisfies` or is made a dyn view (B0103); function param `@noescape` checked promise (B0103), `@escapes` forces type-based rule; extern pointer param `@noescape` trusted; fn-type param promise part of the type (coercions 3.7); T0706 misplacements (unknown/both/repeated, comptime param, extern `@escapes`, non-pointer extern param, closure/test param, param holding no reference with listed exemptions, C fn pointer type).
B-12 Constant borrows are static: `&` of literal/constant/aggregate of those is one read-only static (may be returned/stored); `&mut 5`, computed values, linear types, interior-mutable types stay temporaries (B0102 if returned); constants of interior-mutable types T0507 (04:90).
B-13 Raw pointers carry no lifetime; borrow ends at the cast; only `unsafe` uses are trusted (07:7).
B-14 Option `as_ref()` on a temporary B0101 (05:15).
B-15 Scoped threads: group spawn keeps closure loans until scope ends (B0002 on change in body); loan of a body local B0101; per-capture loans (04:89, 07:54).
B-16 Library instance errors reported at user code that made the instance (06:204).
D-1 `defer <call>` (04:99-122): runs at every later exit of its block (end, return, break, continue, propagating `?`/`try`, `?? return`); in loops per iteration and at each continue; named values = linear values the call moves; all live → call consumes; all consumed → disarmed; mix/partial → L0202; no run-time flag (joins still L0002); reassigning a named live `var` L0003; hand-written copy disarms (dead copy warning L0203); never-running defer warning L0204; outer value named in loop defer L0102; cannot leave scope (`?`, return, break, continue inside: T0803); result discarded: linear L0004, `E!T` L0206; `defer _ = f.close()` the only assignment form; free values' deferred calls run at every exit.
D-2 `defer { block }`: only free values (L0201); unused `E!T` statement/tail inside L0206; jump inside defer block cannot run nested defer (codes T0804).
D-3 `errdefer <call>` (04:148): one call; runs only on error exits (propagating `?`/`try`, `return Err(..)`, `?? return Err(e)`, `return None` in `?T` fn); allowed only in `E!T`/`!T`/`?T` functions (T0806 elsewhere and for non-call operand); its `E!T` dropped quietly; named/disarmed like defer.
D-4 `defer let x = e` / `defer var x [: T] = e [else {..}]`, `errdefer let/var`: binding + `defer x.m()` with `m` = `@release` method else `deinit`; else-path not armed; compound pattern, `_`, no release method, two `@release` → L0205 (04:124).
D-5 Release methods lifted onto `?T` for linear T (`opt.m()` = match); `errdefer if key is Some(k) {..}` T0806 (fmt rule `option-release`) (04:135).
D-6 Literals and call arguments release already-evaluated linear operands on early exit (`?`, return, break/continue) in reverse order with release method (`@release`, else `deinit` written/derived, else a `fn name(self: Self) void`); none → L0001 at operand ("linear argument of type `T` leaks if a later one leaves early") (04:152-161).
D-7 Order: defers and errdefers together, innermost scope first, reverse declaration (04:150).
D-8 `process.exit`/`fatal` run no defer; trap in unsafe runs none (04:122, 05:75).
T-1 `Send` (`T.send`): unless contains raw pointers or `@not_send`; `&T` Send iff T Sync (07:51).
T-2 `Sync` (`T.sync`): every part Sync and no interior mutability, or a std sync type; linear std type Sync only by declaration; user linear type when its fields are; `@not_sync` keeps Send never Sync; sockets, `fs.File`, `process.Child` Sync; std overrides `@send`/`@sync` (07:9, 07:51).
T-3 `JoinHandle` linear, must join; no detached threads in safe code; failed spawn hands closure back; scopes linear and closed; `thread.scope`, `try_scope`, `Pool`; thread closure checked per capture (C0005 for non-Sync owner reach); `Shared(T)` Send+Sync iff T both (07:52-57).
T-4 Fibers need no Send/Sync; do not exist at compile time (C0003) (07:60).
## 8. No panics (chapter 5)
### 8.1 Obligations
| Operation | Obligation / behaviour | Code | Src |
|---|---|---|---|
| `a + b`, `a - b`, `a * b`, `-a` | proven → `nsw`/`nuw`; unproven → run-time trap `path:line:col: arithmetic overflow in `+`` (operator named) on stderr, exit 101, every build mode; one `with.overflow` + cold call | P0101 only under `@no_trap` | 05:24 |
| `+=`, `-=`, `*=` | as the operator (inferred from assign = `x = x op y` pattern 05:25-28) | | 02:69 |
| unsigned `a*b`/`a+b` as `==`/`!=` operand | exact comparison, no trap | | 05:24 |
| `+% -% *%` and `+%= -%= *%=` | wrapping, always allowed | | 05:25 |
| `/`, `%` (and `/=`, `%=`) | divisor range excludes 0 | P0102 | 05:27 |
| signed `/`, `%` | `a` excludes MIN or `b` excludes -1 | P0103 | 05:27 |
| `<<`, `>>` (and `<<=`, `>>=`) | amount in `Range(u32, 0, bits)` | P0104 | 05:28 |
| `x as U` signed→unsigned | `x >= 0` proven | P0002 | 05:29 |
| value into `Range(T, lo, hi)` | in bounds | P0002 (codes: "value not proven in the bounds of its `Range` type") | codes |
| `xs[i]`, `v[i]` | `i` in `[0, len)` | P0001 | 05:35 |
| `xs[a..b]`, `xs[a..=b]` | `a <= b <= len` / `b < len` | P0001 | 05:52 |
| `dst.copy_from(src)` | `dst.len == src.len` proven | P0001 | 05:53 |
| vector `+ - *`, `-v` | never provable | P0101 | 03:286 |
| vector `/ %` | constant nonzero (non -1) divisor vector | P0102 | 03:286 |
| recursion | call-graph cycle not through `unsafe`/`@recursive` | P0201 | 05:63 |
| stack depth | computed bound ≤ limit per entry | P0202 | 05:70 |
| `distinct` unit `.to` integer up-scale | the `*` proven like any other (5.2) | P0101 (inferred) | 03:75 |
| null deref / uninit / data race | ruled out by references, init rule (`std.mem.uninit` unsafe), Send/Sync | | 05:79-81 |
| comptime evaluation | overflow/div0/index out of range fails evaluation C0004 with values | C0004 | 06:53 |
| `@no_trap` function | unproven `+ - * neg` → P0101 (help `checked_*`, `+%`, `saturating_*`) | P0101 | 05:24 |
### 8.2 Proof facts (range analysis, 05:31, 05:35, 05:39, 05:52)
- Intraprocedural; one interval per integer value.
- Sources: literals; `Range` types; comparisons in `if`/`while` conditions narrowing the taken branch (`!=` narrows only at an interval end: `b != 0` makes unsigned b nonzero, not signed); `len()` of arrays (comptime) and slices (`[0, isize.MAX]`); loop counters `for i in 0..n`, `0..=n`; results of `min`, `max`, `clamp`, `%` by positive constant, `&` with a mask; `mem.index_of` (`@result_below`); `xs.Index` / `V.Index` typed indices; `for i in 0..xs.len` / `xs.len()` for List; `for x in xs`, `enumerate()`.
- Widening to type bounds at loop heads after 2 iterations.
- Parameters and returns use declared types (`Range` carries facts across calls).
- Accessor calls (method returning a field path of receiver, through by-value receiver or bounded wrapper-accessor chains, or a slice of that length: `List.len`, `as_slice`, `Deque.len`, `Str.len`, `Str.as_bytes`, `String.len`, `as_bytes`) are copies of the field; fact lives until the container may change (`&mut` borrow); calls given `&mut s` keep facts of fields the callee cannot write; `i < a.len.min(b.len)` (or the `if` form) bounds both; P0001 points at the call that killed a fact; container must be named (temporary T0006).
- Slice result `len` = `b - a`.
- Inclusive `for` stops after `hi` without computing `hi + 1`.
- Proven ops lower with `nsw`/`nuw`, `inbounds`, `exact`, `!range`, `llvm.assume` (08:47).
### 8.3 Recursion and stack (05:61-71)
- Call graph after monomorphization over run-time roots (`main`, `@export`, test entries, thread entries; library without main: every `pub` fn); comptime-only functions excluded (C0002 depth 1000).
- Calls through fn pointers = every address-taken function of that signature reachable at run time.
- `@recursive(max_depth = N)`: depth + stack-limit prologue returning `error.StackExhausted`; function must return `!T` or `E!T` with payload-less `StackExhausted`; no linear params (T0707); P0202 counts N activations + one rejected call. `@recursive(grow)` accepted, unimplemented: F0204.
- Frame sizes from LLVM stack-size section; bound per entry (`main`, `@export`, thread spawn, fiber spawn) vs stack size (main default 8 MiB; `--main-stack`, `main-stack`); C functions assumed `stack_hint` (default 64 KiB).
- Library recursion closed by user's `dyn I(&mut x)` reported once at the conversion (06:204).
### 8.4 Run-time terminations
| Event | Output | Exit |
|---|---|---|
| overflow trap | `path:line:col: arithmetic overflow in `OP`` | 101 |
| `std.process.fatal(fmt, args..)` | `path:line:col: fatal: <message>` | 101 |
| `std.process.exit(code)` | nothing (`_exit`/exit_group; no atexit, no flush, no defer) | code |
| `std.process.abort()` (unsafe only) | — | UNKNOWN |
| `main` returns `Err(e)` | `error: <e>` | 1 |
| `AllocError` at main | `error: Out of memory: an allocation failed.` | 1 |
| leak check | `error: N allocations (B bytes) still live at exit`; `=all`: `error: N C allocations (B bytes) still live at exit` | 1 |
| test `opt?` on None | fails test: ``?` failed: `EXPR` is None at FILE:LINE:COL`` | test fail |
| ASan report | ASan's report | 1 |
- Allocation failure never ends the process (`AllocError.OutOfMemory`) (05:59). No `unwrap`/`assert`/`panic` in safe code (05:3). Hardware faults, OOM kill, signals outside guarantees (05:75).
## 9. Comptime (chapter 6)
### 9.1 What runs
- Interpreter over the typed IR before codegen (06:3). Comptime params known at every call site; one instance per distinct tuple of comptime args, memoized by value equality, types by identity (06:7); type constructors memoized (`List(u8)` twice same type) (06:33).
- Must be comptime: positions requiring a type or array length; module-level `comptime {}` and `const` initializers; may fold any all-comptime expression (06:8-9).
- No I/O, no `extern` calls (C0001); `std.math.float` (all transcendental/IEEE incl. listed funcs and `_f32`) evaluate bit-identically; may create/consume linear values, result not linear (C0001); allocation via `std.heap.page()` = comptime heap, freed blocks reused, released at end, result's referents become static data; `std.compress.{inflate,gzip,zlib}` native; a `dyn` view (incl. Allocator) cannot be a result (06:34).
- `@in_comptime()` (06:35): true in interpreter; plain `if @in_comptime() {a} else {b}` drops branch (interpreter only reaches a; program only b); both checked; other uses fold as constant false at run time; `comptime if @in_comptime()` C0009.
- Comptime-only structs (holding `type`/`[]type`): run-time `let` C0003; functions taking/returning one are comptime-only; methods take `comptime self: Self` and evaluate at compile time even in run-time code (06:23).
- No step quota; memory cap ~4 GiB evaluator heap per top-level evaluation → C0002 with comptime call stack; >10 s note on stderr every 30 s, Ctrl-C prints stack; call depth 1000 (C0002); `@set_eval_quota` removed (N0001 with help); run-time failures → C0004 with values (06:53). Generators' `limit_steps` only step limit (07:212).
- Comptime arguments computed by comptime code: deferred call rule for fixed-signature free functions (06:64-83); else C0003 "`t` is not known when this call is checked".
- `@compile_error(msg)`: type `never`; fires only when a taken branch is evaluated/checked; C0005; std call-site attribution with note (06:54). `@compile_warning(msg)`: C0006 warning, type void (06:55).
- `@embed_file`, `@embed_dir`, JSON at compile time (6.1; see 10.6).
### 9.2 Comptime control
- `comptime if`, `comptime for` (= `inline for`), unrolled; only taken branch type-checked; untaken branch name-resolved (unknown/inaccessible name error), member access and names a preceding macro might declare not checked; macro calls not expanded there (06:10).
- `comptime if` cannot bind (`comptime if .. is Some(j)`), use `comptime { match .. }` (03:127).
- `comptime match T` (06:11).
- Untaken branches: no T0905 report, no artifact emission, no `@compile_warning`; optional dependency use allowed (07:167).
### 9.3 Generics (6.2)
- Bodies fully checked after instantiation on concrete types.
- `pub` generic functions: linear pre-check with each `comptime T: type` as opaque linear type unless body begins `comptime assert_free(T)`; failure L0006 at definition; `comptime if T.linear { @compile_error(..) }` marks unavailable for linear T and skips rest; interface-constrained params pre-checked always, fully type-checked at definition (T0302); unconstrained T: duck typing, pre-check checks only linearity of member access/method calls.
- Parameter defaults for comptime params (same instance as written) (03:25).
- Closure bounds `comptime F: fn(..) R` (3.10).
- Type argument must be free (codes T0304); comptime param of a type that cannot be comptime (T0306).
### 9.4 Reflection (3.2, 6.x) — every member/builtin named
| Member | Meaning |
|---|---|
| `T.linear`, `T.size`, `T.align`, `T.name`, `T.kind_of: TypeKind` | basics (TypeKind: Bool, Int, Float, Void, Never, Type, ComptimeInt, ComptimeFloat, Range, Pointer, Ref, Slice, Array, Tuple, Struct, Enum, Union, Fn, Code, Interface, Dyn, LinearDyn, Vector; `?T` is Enum Some/None; `kind_of.is_numeric()` 09:81, 03:278) |
| `T.fields: []Field` | rows `name ty offset owner doc is_pub param_names annotation(A)`; visible fields only; N0003 on non-struct/tuple |
| `T.private_fields: usize` | count left out (N0004 on non-struct) |
| `T.variants: []Variant` | rows `name payload has_payload tag owner doc annotation(A)` |
| `T.decls` | rows `name is_fn is_method ty param_names` |
| `T.has(name)`, `T.satisfies(I)` (N0005 non-interface), `T.view`, `T.copyable`, `T.send`, `T.sync`, `T.child`, `T.lanes`, `T.unit` | |
| `F.params` (tuple type), `F.result`, `F.param_names` (N0004) | fn/closure types |
| int: `T.MIN T.MAX T.BITS T.signed T.niche` | |
| float: `T.INF T.NAN T.EPSILON T.MAX T.MIN_POSITIVE` | |
| `V.Index`, `xs.Index` | proven index types |
| `@type_of(f).Error` / `F.Error` | inferred set |
| `T.from`, `T.try_from`, `T.MIN`/`MAX` on distinct | |
- Builtins: `@type_of`, `@This()`, `@field(s, "a")` (02:40 only), `@call(f, args..)` / `@call(x, name, args..)` (T0001/T0101), `@tag_of(&e)`, `@bit_cast`, `@in_comptime()`, `@compile_error`, `@compile_error_at(at, msg)` (at: token/node span, `T.fields` row, type, `T.variants` row, `&xs[i]` element of comptime slice), `@caller_span()` (comptime only, C0003 elsewhere), `@compile_warning`, `@embed_file`, `@embed_dir`.
- std.meta named: `meta.annotation.of_type(T, A)`, `.of_field(T, "f", A)` (T0701 if A not annotation type); `meta.build.build(P, fn (comptime f) { e })` (C0102; partial-failure release via deinit, else L0001); `meta.build.build_variant(v, a..)` (C0102); `meta.text.concat/fmt/name` (C0101); `meta.send/sync/size/align`; `meta.release_value`, `meta.release_fields(self)`; `meta.TypeSet` (`EMPTY has with len is_empty types`); `meta.ast` constructors; `meta.lit(x)`; `meta.ident("name")`; `meta.gensym("tmp")`; `meta.assert` (09:90); `assert_free(T)` (06:87; module UNKNOWN); `std.mem.disposable(T)`, `mem.dispose(T, x)`, `std.mem.Deinit`.
- Annotations (03:99-127): user `@name`/`@name(arg, k = v)` on fields, variants, struct/enum/union type exprs (or binding const); name = annotation type marked `@annotation`; N0001 unknown, T0701 not an annotation type / duplicate / on fn, plain const, module; compiler attribute on field/variant (other than `@from`, `@doc`) T0701; `@annotation` with args or misplaced I0002; literal semantics (defaults, `?T` None, bool false, first positional, bare bool name = true, array literals as static slices, `EnumLiteral` fields `.Name` with N0004); evaluated once when type created.
### 9.5 Macros (6.4)
- Macro = comptime function with `Tokens`/`Ast(K)` params or result; `AstKind { Expr, Stmt, Block, Item, Type, Pattern }`.
- `Tokens` (elements `Token` {kind, text, span, hygiene context, `escaped`} or `Group` {delimiter, Tokens}); methods `len`, iteration, `get(i)`, `slice`, `concat`, `push`, `parse(K) !Ast(K)`, `span`; `Token.Punct`.
- `Ast(K)`: `node.kind_of`, `node.children`, typed accessors (`node.as_call() ?CallNode`), `to_tokens()`.
- `quote { }`: `$x` splice (Tokens, Ast, identifier, literal via `meta.lit`), `$( .. )*` repeat over comptime slice, `$$` literal `$`, `@doc($d)`; invalid splice M0004 (codes).
- Brace args: param `comptime Tokens` → raw; `comptime Ast(K)` → parsed as K (M0001 at arg span); else ordinary block expression. Trailing brace arg sugar.
- Variadic `comptime args: ..Ast(.Expr)` / `..Tokens`: last, comptime, in a function returning code, no trailing brace arg (M0006); trailing `,` accepted.
- Method macros (first param `comptime self: Ast(.Expr)`/`Tokens`): receiver passed as code; `$self.f` path splice; chosen after receiver typed; no-paren brace form (M0007); interface method macros apply to all satisfying types with `self` borrowed.
- Splicing: expression position → Expr; statement → Stmt(s); module level → Item(s); type position → Type; expanded code fully checked; `unsafe` attributed to macro definition; recursion depth 128 (M0003).
- Hygiene: quote identifiers carry the definition's context; argument identifiers keep caller's; `meta.ident` unhygienic; `meta.gensym` fresh.
- Macros not expanded in a `const` initializer (06:44) nor in untaken branches; brace-arg macro call used as a value in comptime code warns M0005 (08:88).
- Error attribution: `@compile_error_at`, `@caller_span()`; library instance errors at user code.
### 9.6 Static tables / data
- `const` aggregates: Copy aggregate is one shared read-only object; non-Copy default/const built afresh at each use (03:25); constant borrows static (04:90).
- `@embed_file` → `&[N]u8` constant; `json.parse_const`, `json.decode_const` (.rodata, `@json.field`, `@json.untagged`, C0005 errors) (06:44).
- `@embed_dir` → `std.embed.Dir` (06:51-52).
- `std.build.feature`, `option(T, name)`, `profile()`, `package_name()`, `package_version()`, `emit(path, bytes)` comptime (07:167-171).
- `std.target` comptime queries (03:305).
## 10. Unsafe, FFI and the rest (chapter 7)
### 10.1 `unsafe` (07:5)
Allowed only in `unsafe { }` / `unsafe fn`: raw pointer deref and arithmetic; calling `extern` and `unsafe` functions; reading untagged unions; `std.mem.leak`; `std.mem.uninit`; `std.process.abort`; `@bit_cast`; unchecked ops (`a.add_unchecked(b)`, `xs.get_unchecked(i)`, `V.load_unchecked`, `v.store_unchecked`); `std.hint.assume`, `std.hint.unreachable`; calling a `@target_features` function from code without those features; turning one into a fn value or making a `dyn` of a type with such a method; recursion without `@recursive`; variadic C calls (07:28); `std.valgrind.request` (07:218). Missing `unsafe` F0001 (codes). Linearity and borrows still apply. `// SAFETY:` convention. Unsafe function cannot be a fn value (codes T0110).
### 10.2 Audit (07:9, 07:202)
`charmc audit [FILE|DIR|std]`; JSON `{"version": 1, "ok", "groups", "sites", "ffi", "violations"}`; `--deny-unsafe` F0002, `--require-safety` F0003, `--deny-audited` F0004, `--include-std`, `--no-tests`, `--format=json`; exit 0/1/2; `@audited("reason")` (one non-empty literal, T0001; duplicate/misplaced I0002); `[audit] allow_unsafe` (default `["std"]`), `deny_unsafe = true` on every command.
### 10.3 FFI (07:11-31)
- `extern "c" { fn .. }` blocks; `extern "c" fn name(..) {body}` (C ABI definitions); calling convention C only.
- FFI-safe types: integers, floats, bool, raw pointers, `@repr(c)` enums, `@repr(c)` structs/unions of those, `extern "c" fn(..)` pointers; distinct types with base ABI (03:42); no vectors (F0102); non-crossing type F0106 (codes).
- `@repr(c)` struct layout; `@repr(c) enum(i32) {..}` stores discriminant (payload-free with tag type only, else I0002; other `@repr` argument T0702); C-called functions may not take such enums as params (T0001).
- `@export("sym") pub fn`; cannot redefine C library/platform/`@link` symbols or reserved names (`__x`, `_X`) N0002; `@export("name", replace_libc)` (signature checked against every extern decl F0105; unknown libc name N0002; compiler-reserved symbols N0002; static archive-member conflicts F0201; macOS limited).
- Variadic `...` callable only in unsafe; value not passable in `...` T0111 (codes).
- Linker: `$CC`, else `zig cc` (cross), else `clang`, else `cc`; `@link(lib)` libc parts (`c m pthread rt util`) link nothing; vendored (`crypto ssl sqlite3`) static archive; others static archives only (`--link-arg -LDIR`), missing F0201; `dl` F0202.
- `charmi bindgen header.h` via libclang (F0101 header parse).
- `@noescape` on extern pointer params (trusted).
- C header facts: errno function, `posix_spawn_file_actions_addchdir[_np]`, `struct stat` offsets, via preprocessor/probe asm (F0103) (08:56).
### 10.4 Concurrency (07:49-60)
- Send/Sync (7 T-1..T-4); `std.thread.spawn(alloc, stack, f) (SpawnError, F)!JoinHandle(R)`, `spawn_or_defer`, `Scope`, `thread.scope`/`try_scope`, `Group` (`spawn`, `spawn_sized`, `cancel`, `cancel_signal`), `TryGroup(E)`, `Pool` (`parallel_for for_each for_each_mut chunks map`), `par_*`, `Mutex RwLock Atomic Channel Sender Receiver Consumer Tx Rx oneshot Shared`, `std.event`, `std.fiber` (Scheduler, spawn, scope, try_scope), Cancel.
- `select` (07:58): arms `let PAT = rx.recv() => body`, `rx.recv() =>`, `rx.closed()`, `tx.send(v)`, `tx.closed()`, `after(d)`, `at(t)`, `else`; rules T0807 (one op + one closed arm per channel; lone closed arm allowed), T0808 (send a local variable), T0809 (≤1 timer, ≤1 else, not both, ≥1 channel arm), T0810 (warning: empty closed arm in loop); non-channel arm S0103 (codes); break/continue/return/`?` act outside; random among ready, `biased` first in order; no lost wake-ups; timers on scheduler clock or monotonic. Works on Receiver, Consumer, Rx, Sender, Tx, fiber Channel views.
- No async/await. Thread-related attributes `@thread_spawn`, `@thread_start` (std only: T0708).
### 10.5 Tests, benches, fuzz, doc tests (07:70-76, 02:20)
- `test "name" { }`, `test "t" (env: Env | env: &Env | alloc: Allocator | fixtures)`; fixtures via `pub fn test_fixture(t: &mut testing.Context) !Self`, released after; tests are `!void`; per-test leak check; error printing via `Format`; `opt?` on None message; run in package root (single file: scratch dir). X0002 (test params), X0003 (linear error) codes only.
- `expect` statement (5.10).
- `fuzz "name" (params) { }` generated from types (ints with boundaries, floats, bool, enums, tuples, `[N]T`, `?T`, `[]T`, `String`, pub-field structs, `arbitrary(f: &mut testing.Fuzz) Self`); X0001; no params or nested S0101; corpus `fuzz/corpus/<name>/<hash>.bin` (`CHRMFUZ1`).
- `bench "name" { setup; measure { body } }` exactly one measure (S0102); `keep(x)` (empty asm memory clobber); runner stats.
- Doc tests: fenced blocks in `///` run by `charmi test`.
- Test contexts for `pub(test)`.
### 10.6 Embed (06:43-52)
- `@embed_file("path" [, missing = "help"])`, `@embed_file(fetch = "name")`; literal path relative to calling file's dir, confined to package; C0201; no size cap, I0102 past 4 GiB text pool; build inputs.
- `@embed_dir("path", include = [..], exclude = [..], hidden = true, build = "cmd", inputs = [..], env = [..])` → `std.embed.Dir` (`get entry contains entries at dir len`; `Entry { path, bytes, size, hash }` sha256), `embed.file(DIR, "x")` compile-time-checked; globs `* ** **/ ? {a,b}`; hidden-file rules; symlinks inside package only; C0201; build steps K0206.
### 10.7 Packages/manifest/build (07:78-220) — relevant to the compiler driver
Tables: `[package] [source] [dependencies] [dev-dependencies] [patch] [features] [options] [build] [[build.generate]] [[build.fetch]] [[build.step]] [[bin]] [profile.NAME] [targets."TRIPLE"] [workspace] [audit] [lints] [cache] [fmt]`; K-codes per rule (12); features (`std.build.feature`), options, artifacts, generators (comptime evaluator child compile; `limit_steps` default 100000000), build steps, C sources, profiles (`dev -O0`, `release -O2`, `small -Os`), workspaces, toolchain pin, lock/cache/vendor, packaging (tar.gz/deb/rpm/oci/brew/zip, minisign), leak check, Valgrind, ASan, static executables, process allocator, `--c-malloc`. Entry point module `main` or `[package] main`.
### 10.8 `Env` and start-up (07:47, 08:57)
- `Env` linear capability bundle: allocator, stdin/stdout/stderr (free views via `&Self`), args, environment, clock, fs root, network, spawning, signals (`std.os.signal.listen`); `env.allocator()` borrows env (`env.finish()` while alive L0104); `env.alloc_stats()`, `env.c_alloc_stats()`; `env.seal()` (codes F0205 only).
- Start-up maps the main stack itself (`mmap` + PROT_NONE guard, `pthread_attr_setstack`), sized by `--main-stack`.
## 11. Compiler architecture and lowering (chapter 8)
### 11.1 Pipeline (08:7-15)
1 Lex (raw brace groups) → 2 Parse (recursive descent + Pratt, untyped AST, recovery at item/statement, ≤50 errors) → 3 Resolve (module graph, scopes, binding, hygiene) → 4 Sema + comptime (lazy from `main` and `pub` exports; interpreter; macro expansion; monomorphization; typed HIR per instance) → 5 Lower to CIR → 6 Checkers on CIR (linearity 4.3, borrows 4.4, range/no-panic 5.2-5.3, recursion/call graph 5.5) → 7 LLVM IR → 8 optimize + object, stack-bound check from stack-size section → 9 link with in-process lld (`CHARMI_LINKER=cc` → C driver).
- 4.3 says linearity runs "after monomorphization" on CIR; 6.2 needs a pre-check on generic bodies (L0006) before instantiation.
### 11.2 CIR as specified (08:19-39)
- Per function CFG of basic blocks; locals are explicit slots; every move, borrow, copy, field projection is an explicit instruction; `defer` and `?` desugared to explicit edges.
- Every operand tagged `move` / `copy` / `borrow`; range facts attached to integer values (`: usize [0, isize.MAX]`).
- Instructions in the sketch: `load_field %p.f`, `cmp eq`, `br cond, bbT, bbF`, `call @f(args)`, `switch_tag %v { Variant => bb, Variant(%x) => bb }`, `make_enum Enum.Variant(move %x)`, `return move %v`; function header `fn @name(%p: T) -> R`.
- `check` cache entry mentions checker "changes to the CIR (the `errdefer` rewrite, the operations proven free of overflow or out-of-bounds)" (08:114).
### 11.3 Required lowering properties (08:43-58, 03:19)
- All functions `nounwind`; never `mustprogress`, landing pads, personality functions.
- Linearity erased; no drop flags.
- Struct named types reordered by alignment unless `@repr(c)`; enum `{tag, payload bytes}`; niche `?&T`/`?*T`; slices `{ptr, i64}`; refs plain pointers.
- `add nsw/nuw`, `inbounds` GEP, `exact` div only when proven; `!range` on `Range` loads; `llvm.assume` for proven facts.
- Overflow check: `*.with.overflow` intrinsic + branch to cold trap call.
- Signed div/rem only after MIN/-1 discharged; shifts masked unless proven.
- `@recursive` prologue (activation count + stack pointer vs thread-local limits).
- `@cold` → LLVM `cold` + `noinline`, unlikely branches.
- Floats: no fast-math flags, no `fmuladd`/`contract`, SSE2 on x86-64.
- Vectors `<N x T>`, masks `<N x i1>`; methods → `llvm.*` vector intrinsics (`*.with.overflow` + `llvm.vector.reduce.or`; `llvm.[su]{add,sub}.sat`; `llvm.vector.reduce.*`).
- `std.hint.likely/unlikely` → `llvm.expect`; `assume` → `llvm.assume`; `unreachable` → `unreachable`; `prefetch`.
- `@target_features` → `"target-features"` attribute (build's + own), also per generic instance.
- `keep(x)`: empty asm with memory clobber (07:76).
- Trap audit: at `-O0` every `unreachable` other than hint follows a noreturn call (08:58).
- Comptime `if @in_comptime()` emits only the else side.
- Deterministic output: sorted symbol emission, no timestamps, stable hashing; charmc2 == charmc3 (08:98-103).
### 11.4 Debug info, targets, ABI
- DWARF with `-g` (off by default; `-g0`): `DICompileUnit`, line tables, local variables; `--debug-prefix-map` (08:52, 08:121).
- Targets: `x86_64-unknown-linux-llvm`, `aarch64-unknown-linux-llvm`, `aarch64-apple-darwin`, `wasm32-wasi` (aliases `x86_64-linux`, `aarch64-linux`, `aarch64-macos`, `wasm32-wasi`, `wasm32-wasip1`, `wasm32-unknown-wasi`); default host; `--cpu` (generic default, native, LLVM names), `--target-features +a,-b`; resolved once before checking; `-musl`/`-gnu` F0204; unknown target F0203; `-O0 -O1 -O2 -O3 -Os`.
- wasm32: pointers 4 bytes, usize 64-bit (size_t conversion rules), one stack, no SIMD, no threads/sockets/processes (F0204 at reachable call).
- Static-PIE Linux with self-relocation entry generated by charmc (RELA/RELR only; other relocations F0202), `--no-pie` ET_EXEC, RELRO made read-only at start-up; LLVM-libc full build; macOS links libSystem only.
- `--c-malloc=scudo|charmi` (charmi: program defines the malloc family over `std.heap.cmalloc`).
- ABI: C convention for extern; `usize` across C on wasm; `@repr(c)`; vectors none; Charmi-internal ABI UNKNOWN.
### 11.5 Diagnostics format (08:84-88)
- Code, primary span, secondary spans with labels, help line; rustc-like `file:line:col` + excerpt + carets; linearity errors name value, creation, escaping path; harness matches code + line.
- Warnings `warning[CODE]`, never fail the build, not counted toward error limit.
- Package-relative file naming in diagnostics (`web@toolchain/src/live.charmi:12`) (07:117).
- NDJSON events with `--json` (07:123).
- `= for more: charmi explain CODE` for EXPLAINED codes (codes:635: T0001 T0202 N0001 L0001 B0001; explain files exist for exactly these).
### 11.6 Bootstrap and cache (08:90-129)
- Wasm seed run by a C interpreter; stages 1-3, charmc2 == charmc3 bit-identical. Build cache namespaces `ast check obj build gen step ct fmt`: same diagnostics/output with or without cache, relocatable entries, key contents 08:121, `check` per-checker per-function fingerprints, `ct` per top-level constant initializer; not cached: resolve, sema, comptime blocks/args, macro expansion, monomorphization, lowering; remote cache 08:129.
## 12. Diagnostic codes
### 12.1 Families (codes: header comment; letter = checker)
| Letter | Family | Table count | Spec-mentioned |
|---|---|---|---|
| S | syntax | 17 | 6 |
| N | names/visibility/modules | 18 | 12 |
| T | types | 96 | 48 |
| L | linearity | 19 | 18 |
| B | borrows | 6 | 6 |
| P | no-panic proofs | 8 | 8 |
| C | comptime | 15 | 11 |
| M | macros | 7 | 6 |
| F | FFI/unsafe/link/target | 15 | 10 |
| K | packages/manifest/build | 24 | 22 |
| X | tests/lints/doc | 9 | 7 |
| I | internal/limits | 4 | 3 |
| total | | 238 | 157 |
- Warning codes (codes:612): N0009 N0205 T0108 T0810 T0905 T0909 L0203 L0204 C0006 M0005 K0005 K0106 K0107 K0204 X0102 X0201 X0202 (17). Spec 08:88 lists N0205 K0106 K0005 M0005 T0905 X0201 X0202 as warnings; spec also calls T0108, T0810 (inferred), L0203, L0204, C0006, K0107, K0204 warnings in text; X0102 "warnings are X0102" (07:204).
- No spec code is missing from the table (checked by script).
### 12.2 Every code the spec names (summary = codes table; refs = spec lines)
- **S0001** unexpected token (02:4 02:21 02:144 ..); **S0003** unterminated string or char literal (06:192); **S0007** invalid hex byte string (02:36); **S0101** invalid item or statement (07:72 07:74); **S0102** a `bench` block needs exactly one `measure` block (07:76); **S0201** comparison operators cannot be chained (02:144)
- **N0001** unknown name (03:25 03:67 03:69 ..); **N0002** duplicate definition (03:93 07:26 07:27 ..); **N0003** unknown field (03:127); **N0004** unknown method or associated item (03:99 03:127 03:150 ..); **N0005** expected a type (03:253); **N0102** field is private to its module (03:24 03:127 03:129 ..)
- **N0103** item, field or variant is visible only to tests (07:45 07:113); **N0201** cannot find module (07:35 07:119 07:162); **N0202** package declaration does not match the file's directory (07:86); **N0203** conflicting import (07:111); **N0204** ambiguous name from on-demand imports (07:111); **N0205** module shadowed by an earlier source root (07:84 07:117 07:162 ..)
- **T0001** type mismatch (03:24 03:25 03:32 ..); **T0002** type cannot be inferred (03:24 03:184 03:186 ..); **T0003** a closure parameter's type is left out where no `fn` type gives it (03:184); **T0004** a left-out comptime type parameter cannot be inferred from the arguments (06:63); **T0005** an array length `[_]` cannot be inferred here (03:32); **T0006** invalid operand types for operator (02:272 03:29 03:30 ..)
- **T0101** wrong number of arguments (03:25 03:150 03:166 ..); **T0105** the right-hand side of a pipeline `|>` does not use `_` (02:171); **T0107** `_` inside a closure in the right-hand side of a pipeline (02:173); **T0108** a variant constructor named alone as a statement is never called (05:13); **T0201** invalid pattern (02:273 02:298 02:326); **T0202** `match` is not exhaustive (02:265 02:302)
- **T0203** unreachable `match` arm (02:225 02:228 02:240 ..); **T0204** `is` binds a name outside an `if` or `while` condition (02:190 02:200); **T0205** the `else` block of a `let .. else` can finish (02:212); **T0301** type does not satisfy an interface, or an interface declares conflicting members (03:249 03:251 03:253 ..); **T0302** constrained generic body uses a member its interface does not declare (03:274 06:91); **T0303** member cannot be used through a `dyn` view or `linear dyn` (03:267 03:272 03:274)
- **T0401** integer literal out of range for its type (02:37 02:296); **T0402** invalid cast (03:42); **T0403** a string literal that is not valid UTF-8 where a `Str` is expected (02:35 02:36 03:190); **T0404** struct literal fields missing, duplicated, or unknown (03:24 03:99); **T0505** an enum discriminant that is missing a tag type, does not fit it, is not constant or is used twice (03:28); **T0506** a default (`name: T = value`) where none is allowed: a union member, a field of a linear type, a parameter before one without a default, or a parameter of an interface method, `extern` function, closure, test or `comptime`/variadic parameter (03:24 03:25)
- **T0507** a constant of a type that is updated through shared references (an atomic, a lock, a metrics counter) (04:90); **T0601** cannot assign to immutable binding or place (02:314 03:184 05:52 ..); **T0602** cannot mutably borrow immutable binding or place (03:184 05:15 07:36); **T0701** a misplaced or malformed annotation (`@name(..)` on a field or a type) (02:21 03:69 03:99); **T0702** misplaced or malformed `@repr` / `@export` (07:25); **T0704** misplaced or malformed `@satisfies` (03:253 03:274)
- **T0705** misplaced or malformed `@from` (05:11 05:12); **T0706** misplaced or malformed `@noescape` / `@escapes` (04:62 04:91); **T0707** invalid `@recursive` function (05:66); **T0803** control flow cannot leave a `defer` (block or call) or `comptime` block (04:122); **T0806** misplaced or malformed `errdefer` or `defer` call (04:135 04:148); **T0807** a `select` channel needs its `closed()` arm, and a `closed()` arm needs an operation on its channel (07:58)
- **T0808** a `select` send arm sends a variable, so the value can come back when another arm is chosen (07:58); **T0809** a `select` has at most one timer and one `else`, not both, and at least one channel arm (07:58); **T0810** a `select` `closed()` arm with an empty body in a loop is chosen again at once on every round (07:58); **T0901** `??` needs an option `?T` on its left (05:14); **T0902** ambiguous variant pattern in an inferred error set (05:8 05:11); **T0904** two variants lift the same error type (`@from`) (05:11 05:12)
- **T0905** an `E!T` value in statement position is never used (05:17 08:88); **T0908** a value of a `MUST_USE` type (`push.Outcome`) dropped as a statement (05:18); **T1101** a `distinct` type mixed with its base or another type (03:42 03:63 03:67 ..); **T1102** an operator or member outside a `distinct` type's operator set (03:42 03:75 03:79); **T1103** a `distinct` type's niche: out of range, on a float, or a value entering the type that could be it (03:45 03:75); **T1104** a `distinct(.secret)` value used where its time or memory access would reveal it: a comparison, branch, index, division, a way out other than `declassify` (03:43)
- **L0001** linear value not consumed on some path (02:172 02:193 02:238 ..); **L0002** branches disagree about consuming a linear value (04:19 04:39 04:122 ..); **L0003** assignment overwrites an unconsumed linear value (04:11 04:21 04:122 ..); **L0004** linear value discarded (04:22 04:122 05:11 ..); **L0005** an `is` test or `let .. else` would drop a linear payload when it does not match (02:203 02:227 02:236 ..); **L0006** generic linear pre-check failed (04:35 06:87 08:114)
- **L0101** value used after being consumed (02:172 04:18 04:122 ..); **L0102** loop consumes a value defined outside the loop (04:20 04:122 04:124); **L0103** destructuring a linear type outside its defining module (04:25); **L0104** linear value consumed while borrowed (04:26 04:45 07:47); **L0105** linear capture by non-linear closure / linear closure called twice (04:27 05:15); **L0106** cannot move a linear value out of this place (04:11 04:24 06:44)
- **L0201** `defer` block mentions a linear value (04:28 04:146); **L0202** a `defer` / `errdefer` call names values consumed on only some paths to this exit (04:29 04:99); **L0203** a hand-written release of a value whose pending `defer` releases it at the next exit anyway (04:30 04:122); **L0204** a `defer` that never runs: its value is handed off before every exit (04:31 04:122 04:124); **L0205** `defer let` / `errdefer let` binds one name whose type has a release method (`@release`, else `deinit`); `@release` marks one `fn name(self: Self)` method (04:32 04:124); **L0206** a `defer` would drop the `E!T` result of its call or of a statement in its block (04:33 04:107 04:122)
- **B0001** use while mutably borrowed (04:45 04:46 04:89 ..); **B0002** move, assignment, or mutable borrow while borrowed (04:45 04:46 04:91 ..); **B0003** operand copies a place a later operand mutates (04:91); **B0101** borrow outlives the borrowed value (04:48 04:91 04:178 ..); **B0102** returned reference not derived from a parameter (04:49 04:90 04:91); **B0103** a body breaks a parameter's `@noescape` promise (04:57 04:59 04:75 ..)
- **P0001** index not proven in range (02:153 03:280 05:35 ..); **P0002** value not proven in the bounds of its `Range` type (05:29 05:35); **P0101** arithmetic not proven free of overflow (03:286 05:24); **P0102** divisor not proven nonzero (03:286 05:27); **P0103** signed division not proven free of MIN / -1 overflow (05:27); **P0104** shift amount not proven less than the bit width (03:286 05:28)
- **P0201** recursion in safe code (05:63 06:204); **P0202** thread stack bound exceeded (05:66 05:70 07:60 ..)
- **C0001** comptime code performs I/O, calls extern, or creates linear values or unions (03:24 06:34 06:35 ..); **C0002** comptime evaluation quota exceeded (05:63 06:53); **C0003** not evaluable at compile time (03:24 03:99 03:303 ..); **C0004** comptime evaluation failed (03:361 06:53); **C0005** `@compile_error` evaluated (03:83 04:178 06:44 ..); **C0006** `@compile_warning` evaluated (06:55)
- **C0009** `comptime if @in_comptime()` is always true (06:35); **C0101** a `std.meta` comptime string cannot be built (06:56); **C0102** a misused reflective constructor `build(P, fn (comptime f) { .. })` (03:129 03:138); **C0103** no arm of a `comptime match` matches the type (06:11); **C0201** `@embed_file` / `@embed_dir` path is not a literal, leaves its package, or cannot be read (06:43 06:51 06:52)
- **M0001** macro argument parse error (06:176); **M0002** unterminated brace group (06:191); **M0003** macro expansion depth limit exceeded (06:198); **M0005** a macro call with a brace argument used as a value in comptime code (it is not expanded there) (08:88); **M0006** invalid variadic macro parameter or call (06:181); **M0007** a same-line `{ .. }` after `x.m` where `m` is no method macro (06:183)
- **F0002** `unsafe` outside the allowed packages and modules (07:9 07:202); **F0003** `unsafe` without a `// SAFETY:` comment (07:9); **F0004** an `@audited` function outside `[audit] allow_unsafe` under `charmi audit --deny-audited` (07:9); **F0103** a fact of the target's C headers (`errno`, the `addchdir` file action, `struct stat`) cannot be determined (08:56); **F0104** the Charmi allocator for C code (`--c-malloc=charmi`) is not available (07:216 07:218 07:220 ..); **F0105** conflicting declarations of an extern function (07:27)
- **F0201** linker or LLVM failure (07:27 07:30 08:55 ..); **F0202** static executables are not available (07:30 07:218 08:55); **F0203** unknown target triple or missing sysroot / cross-linker (03:305); **F0204** the standard library does not support this target (05:68 07:220 08:50 ..)
- **K0001** invalid `charmi.toml` (07:119 07:121 07:130 ..); **K0002** a feature problem: an unknown feature, a cycle of features, or `dep:` of a dependency that is not optional (07:167); **K0003** an option problem: `std.build.option` of an undeclared name or of the wrong type, or a bad `--option` (07:169); **K0004** a `[build]` problem: a C source that does not compile or matches no file, or a system library pkg-config cannot find (07:210); **K0005** a package's `[package] id` differs from its repository URL's reverse-DNS id (07:117 08:88); **K0006** a package has several programs and the command does not say which (`--bin NAME`) (07:142)
- **K0007** `--bin NAME` names no program of the package (07:142); **K0101** dependency resolution failed (07:84 07:117 07:119 ..); **K0102** two major versions of one repository in a build (one major per build) (07:162); **K0103** a repository has no tag that satisfies a requirement (or no version tags at all) (07:162); **K0104** one repository is required as a pre-release and as another version (a pre-release names exactly one tag) (07:162); **K0105** a dependency's manifest names a repository on this machine or a private network that the user did not allow (`--allow-host`) (07:162)
- **K0106** a library dependency uses a moving `branch` reference instead of a release tag or pinned `rev` (07:162 08:88); **K0107** an optional dependency that no feature turns on (07:167); **K0201** lockfile or package cache problem (07:200); **K0202** `charmi.lock` does not satisfy the manifests' requirements (or would change under `--locked`) (07:162 07:200); **K0203** a generator problem (`[[build.generate]]`): it reads a file outside its inputs, fails, writes a bad output name, runs too long or gives different outputs on two runs (07:212 08:121); **K0204** a tag now points at another commit than `charmi.lock` records (a moved tag; the lock wins) (07:162)
- **K0205** a build artifact problem (`std.build.emit`): a path that is not relative, or two different artifacts at one path (07:171); **K0206** a build step problem (`@embed_dir(.., build = ..)`, `[[build.step]]`): its program is missing, its command fails or does not make its output (06:52 07:214 08:121); **K0207** a remote fetch input (`[[build.fetch]]`): missing in `--offline` mode, download failed, or sha256 mismatch (07:212); **K0301** cannot read input file (08:121)
- **X0001** a `fuzz` parameter's type cannot be generated by reflection (07:74); **X0101** a `.Forbid` rule of the project's fmt plugins matched (`charmi check`) (07:204); **X0102** a `.Lint` rule of the project's fmt plugins matched (`charmi check`) (07:204); **X0103** a source file longer than `[lints] max_file_lines` of charmi.toml (07:204); **X0104** a mistake in `[lints]` or `[fmt]` of charmi.toml, or a fmt plugin that does not load (07:204); **X0201** `charmi doc`: an intra-doc link names no item (08:88)
- **X0202** `charmi doc`: a fenced code block in a doc comment is never closed (08:88)
- **I0001** internal compiler error (08:121 08:127); **I0002** a feature the compiler does not implement yet (02:154 03:63 03:67 ..); **I0102** the program exceeds a compiler implementation limit (06:43 06:51 08:121)
### 12.3 Where the spec uses a code beyond (or against) the table summary
- S0001: spec uses it for `;` (02:4), `&&`/`||` (02:144), fn-type param naming (03:39), unit syntax (03:67), `mut` without `pub` (07:36), misplaced `@doc` (02:21); the table has S0202, S0302, S0303, S0105, S0104 for these. CONFLICT.
- C0001 table "creates linear values or unions" vs 06:34 "It may create and consume linear values, but the result of an evaluation may not be linear (`C0001`)". CONFLICT.
- C0002 table "comptime evaluation quota exceeded" vs 06:53 "Comptime evaluation has no step quota" (C0002 = memory cap / 1,000-frame depth).
- C0005 also: invalid JSON in `parse_const`/`decode_const` (06:44), `{:u}` misuse (03:83), scoped-thread handle in a counted handle (04:178), thread closure captures (07:54).
- I0002 ("not implemented yet") used as a misuse error: range as a value (02:154), `!T` outside results (05:8), `impl` misuse (03:186), `_` result outside bounds (03:184), units (03:63-75), `@annotation`/`@sealed`/`@linear`/`@audited`/`@repr(c)` misuse, linear `a[i]` move (04:11).
- T0001 for `[x] ** N` of a linear element (03:32) vs table L0107.
- T1101/I0002 for malformed units vs table T1105; T0011 summary names `@set_eval_quota`, which 06:53 says no longer exists.
- K0004 table includes "a system library pkg-config cannot find"; 07:210 makes `system_libs` K0001.
- F0204 also: `@recursive(grow)` (05:68), `--no-static`, `-gnu`/`-musl`, wasm-unreachable std modules (08:54-55). F0202 also: `dl`, missing LLVM-libc function, no aws-lc entry, missing asan-rt, non-RELATIVE relocation, macOS static. F0104 also: Valgrind/ASan off Linux, `--leak-check=all` without `--c-malloc=charmi`.
- N0002 also: `@export` of a libc/platform/reserved symbol (07:26-27).

### 12.4 Table codes the spec never mentions (81, by family)
- S (11): S0002 unclosed delimiter / unexpected end of file; S0004 invalid escape sequence; S0005 invalid number literal; S0006 invalid character; S0103 a `select` arm is not a channel operation, a timer or `else`; S0104 annotations or `@doc` where they are not allowed; S0105 `pub`, `mut`, `var` in the wrong place or order; S0202 syntax from another language or removed from Charmi: `;`, `()` as a value, `.{..}`, a non-Charmi operator; S0301 a repeated or unknown `distinct` option; S0302 a `fn` type that names some parameters but not all, or one twice; S0303 a unit after `in` that does not parse
- N (6): N0006 expected a value, found a type; N0007 a module is not a value or a type; N0008 `_` cannot name an item; N0009 a local binding shadows an import alias used in the same function; N0101 item is private to its module; N0206 module or package names that differ only in case
- T (48): T0007 field access on a value that has no fields; T0008 `if`/`else` or `match` arms have incompatible types; T0009 a block, `return` or `break` gives no value where one of a type is expected; T0010 an integer type expected (enum tag, `Range`, `truncate`, `try_from`, reflection); T0011 an integer known at compile time expected (array length, `Range` bound, `@stack_hint`, `@recursive`, `@set_eval_quota`); T0012 an index that is not a `usize`; T0013 the two operands of a binary operator have different types; T0102 value is not callable; T0103 invalid receiver for method call; T0104 invalid closure capture; T0106 `_` used as a value outside the right-hand side of a pipeline; T0109 a closure or function argument whose parameter or result types do not fit; T0110 a function that cannot be a `fn` value: comptime parameters, `unsafe fn`, `main`, an intrinsic, a closure with comptime parameters; T0111 a value that cannot be passed in `...`; T0206 a pattern of another type than the value it matches; T0304 type argument must be free; T0305 a `dyn`/`linear dyn` view made of the wrong kind of value; T0306 a `comptime` parameter of a type that cannot be comptime; T0405 not a struct type; T0406 an unknown integer literal suffix; T0501 invalid `main` signature; T0502 recursive struct type has infinite size; T0503 invalid struct field type; T0504 type is too large: its size exceeds `isize.MAX` bytes; T0603 a reference to a field of a `@repr(c, packed)` struct; T0703 misplaced or malformed `@target_features`; T0708 an annotation reserved for the standard library (`@intrinsic`, `@thread_spawn`, `@result_below`, `@send`..); T0709 an `@intrinsic` declaration whose signature is not the operation's; T0801 `if` without `else` must have type void; T0802 `break`/`continue` outside a loop; T0804 a jump inside a `defer` block cannot run a nested `defer`; T0805 `break`/`continue` in the condition of a `while` loop; T0811 a `for` over a value that fits no iteration protocol (`for try` on an infallible iterator gets its own code if the split lane finds more than one site); T0812 `break` with a value in a `while` or `for`; T0903 inferred error set needed before it is known; T0906 an error or `None` that cannot leave here: `?` into another error type, `error.Name` against an enum, a `try_` hand-back; T0907 an inferred error set or `T.Error` where it cannot be named, or `never` in an error union; T0909 `x?.f` on an option: `?` followed by `.` or `[` will short-circuit the chain (warning; fix: `(x?).f`); T1001 invalid vector shape or lane type; T1002 a vector mask used as a condition; T1003 `not` / `and` / `or` applied to a vector mask; T1004 `for` or `match` over a vector; T1005 vector shuffle index out of range or not known at compile time; T1006 call needs a target feature the caller is not compiled with; T1007 unknown target feature name; T1008 a vector operation given a value of another shape or lane type; T1009 a vector lane has no address; T1105 a malformed unit of measure: scale, symbol, power, or a unit that cancels
- L (1): L0107 `[x] ** N` of an element that cannot be copied
- C (4): C0007 a type, `quote` or comptime-only value used in run-time code; C0008 a module-level `comptime` block whose type is not `void`; C0104 a reflection builtin given the wrong kind of value (`@tag_of`, `@payload_of`, `@call`); C0202 a file or directory too large for `@embed_file`/`@embed_dir`
- M (1): M0004 invalid `quote` splice
- F (5): F0001 operation requires an `unsafe` block or function; F0101 the C header does not parse; F0102 a vector in an `extern \"c\"` signature or a `@repr(c)` struct; F0106 a type that cannot cross the C boundary; F0205 `env.seal()` cannot derive a system call policy: a reachable C function has no system call entry
- K (2): K0302 cannot write an output, depfile, object or temporary directory; K0303 a host tool the command needs is missing: qemu-user, the WASI SDK, host C headers
- X (2): X0002 a test takes at most one `env: Env` (or `env: &Env`), one `alloc: Allocator`, and fixtures; X0003 a test's error carries a linear value
- I (1): I0101 charmc ran out of memory (not a bug in charmc)

## 13. Builtins, attributes, built-in members (alphabetical)
### 13.1 `@builtin` expressions
| Builtin | Meaning | Src |
|---|---|---|
| `@bit_cast` | reinterpret bits; `unsafe` only | 07:5, 03:28 |
| `@call(f, t..)` / `@call(x, name, t..)` | call with tuple elements as arguments / method call by comptime name; tuples evaluated in order before callee; T0001/T0101 | 03:150 |
| `@caller_span()` | `Span` of the call that reached the checked function (user's innermost call into std); comptime only (C0003) | 06:202 |
| `@compile_error(msg)` | fail compilation when evaluated (C0005); type `never` | 06:54 |
| `@compile_error_at(at, msg)` | same, reported at a token/node span, field row, variant row, type, or comptime-slice element | 06:202 |
| `@compile_warning(msg)` | warning C0006; type `void` | 06:55 |
| `@comptime_alloc` | named only as unnecessary for `text.concat` (06:56); never defined | 06:56 |
| `@embed_dir(path, ..)` | comptime `std.embed.Dir` of a directory tree | 06:51-52 |
| `@embed_file(path \| fetch = name, missing = ..)` | comptime `&[N]u8` file bytes | 06:43 |
| `@field(s, "a")` | example of a builtin call only; never defined | 02:40 |
| `@in_comptime()` | `true` in the interpreter, `false` in the program; branch dropping | 06:35 |
| `@payload_of` | codes C0104 only; not in spec | codes |
| `@set_eval_quota` | removed: N0001 with "delete the line" | 06:53 |
| `@tag_of(&e)` | variant index of an enum value | 03:28 |
| `@target_arch()`, `@target_os()` | explicitly do not exist (use std.target) | 03:305 |
| `@This()` | the enclosing type (not usable in `@satisfies` args) | 03:253, 06:105 |
| `@type_of(x)` | the type of an expression; `@type_of(f).Error` | 02:40, 03:184 |
### 13.2 Attributes
| Attribute | On | Meaning | Src |
|---|---|---|---|
| `@annotation` | struct type expr / its `const` | marks an annotation type (no args, I0002) | 03:99 |
| `@audited("reason")` | fn with body | recorded audit promise; listed by audit; `--deny-audited` F0004 | 07:9 |
| `@cold` | fn with body | LLVM `cold` + `noinline`, unlikely branches | 08:51 |
| `@doc("text")` | any declaration | doc text (= `///`) | 02:21 |
| `@escapes` | fn param | callers use type-based borrow rule | 04:60 |
| `@export("sym" [, replace_libc])` | `pub fn` with C signature | export symbol / replace a libc function | 07:26-27 |
| `@from`, `@from(T, .., None)` | error-enum variant | error lifting source(s) | 05:11-12 |
| `@intrinsic` | declaration (std only, T0708/T0709) | compiler-implemented operation | 03:99, 03:307 |
| `@json.field(..)`, `@json.untagged`, `@cli.arg`, `@wire.packet` | fields/variants/types | std user annotations (not compiler) | 03:115, 06:44 |
| `@link("lib")` | module level (placement UNKNOWN) | link a libc part or vendored static library | 07:19-30 |
| `@linear(manual)` | struct type expr / its `const` | opt out of derived `deinit` | 04:226 |
| `@no_trap` | fn | unproven `+ - * neg` become P0101 instead of traps | 05:3, 05:24 |
| `@noescape` | fn / interface-member / extern pointer / fn-type param | borrow-for-call-only promise (B0103) | 04:50-78 |
| `@not_send` | type | never `Send` | 07:51 |
| `@not_sync` | struct/enum/union type | `Send` but never `Sync` | 07:51 |
| `@recursive(max_depth = N)` / `@recursive(grow)` | fn | allowed recursion with depth prologue / growth (F0204) | 05:64-68 |
| `@release` | one `fn name(self: Self)` method | the release method for `defer let`, literal cleanup | 04:124 |
| `@repr(c)` / `@repr(c, packed)` | struct, union, payload-free tagged enum / its `const` | C layout (packed: codes T0603 only) | 07:23-25 |
| `@result_below` | std fn (T0708) | result is below a length (proves indices, `mem.index_of`) | 05:35 |
| `@satisfies(I, ..)` | struct/enum/union type expr / its `const` | declared, checked interface satisfaction (T0704) | 03:253 |
| `@sealed` / `@sealed(package)` | struct/enum type expr / its `const` | construction only in module / package | 07:45 |
| `@send`, `@sync` | std types (T0708) | override `Send`/`Sync` | 03:99, 07:9 |
| `@stack_hint` | extern fns (inferred) | declared C stack use (default 64 KiB; codes T0011) | 03:99, 05:71 |
| `@target_features("f")` | fn with body; std intrinsics | compile with extra features; callers need features or `unsafe` (T0703) | 03:307 |
| `@thread_spawn`, `@thread_start` | std fns (T0708) | thread spawn / entry roots; spawn keeps closure loans | 03:99, 07:54 |
| `@unit_symbol("sym")` | `.additive` unit `const` | custom symbol after `in` | 03:69 |
| user `@Name(args, k = v)` | field, variant, struct/enum/union type expr / its `const` | annotation instance read by `std.meta.annotation` | 03:99 |
- 03:99's "compiler's attributes" list: `@link @recursive @intrinsic @target_features @export @audited @thread_spawn @thread_start @stack_hint @satisfies @send @sync @not_send @not_sync @repr @from @doc @annotation`; it omits `@cold @no_trap @noescape @escapes @release @sealed @linear @unit_symbol @result_below` (see 14).
### 13.3 Built-in members and methods the spec names
- Integers: `checked_add checked_sub checked_mul checked_div` (+ `checked_*`), `saturating_*`, `shl_wrapping`, `shr_wrapping` (03:294), `truncate(U)`, `U.try_from(x)`, `add_unchecked` (unsafe), `bit_cast(T)` (09:165), `min max clamp` (05:31, 05:39 `a.len.min(b.len)`); `T.MIN MAX BITS signed niche` (05:24-29, 03:97).
- Floats: `T.INF NAN EPSILON MAX MIN_POSITIVE`; math is `std.math.float` free functions (03:295).
- Enums: `e as Tag`, `E.try_from(n)`; variants as fn values.
- Distinct/units: `T.from`, `raw()`, `T.try_from`, `declassify(why)`, `to(U)`, `to_round`, `to_floor`, `to_ceil`, `checked_to`, `T.MIN/MAX/niche`.
- Arrays/slices: `.len`, `.ptr`, `get(i) ?&T`, `get_unchecked(i)`, `slice(a, b) ?[]T`, `copy_from(src)`, `take(i)`, `swap(i, j) ?void`, `enumerate()`, `xs.Index`.
- Options: `ok_or ok_or_else as_ref as_mut consume map is_none is_some`, lifted release methods; Results: `ok err map map_err or_dispose or_else_back is_err` (09:145).
- Inferred error sets: the covering source enum's methods (`e.kind()`, `e.is(.X)`) and `{}`.
- Vectors: 3.9. Str/String (std): `len`, `as_bytes`, `cmp`; List: `len`, `as_slice`, `as_mut_slice`.
- `x.len` auto-calls `len()` (09:17).

## 14. Open points (silent, ambiguous, contradictory)
1. Escapes: 02:35 lists `\n \t \\ \" \0 \x7f \u{..}`; the compiler also accepts `\r \' \{ \}` (observed). Char-literal escapes unspecified.
2. `;`, `&&`, `||` are "S0001" (02:4, 02:144); codes S0202 claims them. Several other S0001 uses have their own table codes (12.3).
3. Grammar has `rel_path` imports (02:50-52) but 07:35: "A relative import (`import ./util`) is `N0201`."
4. 03:305: TargetArch/TargetOs "like every enum they have no `==` and are tested with `match`" vs 03:29 derived `==` on enums (observed: `E.A == E.B` compiles).
5. `for i in 0..5` with untyped bounds: 05:36 gives `i32`/`usize`; 09:162 comments "i: Range(u32, 0, 5)" and 09:164 relies on it for the shift proof.
6. `@set_eval_quota`: 06:53 "no longer exists (`N0001`...)"; 07:212 "`@set_eval_quota` cannot raise it"; codes T0011 still names it. C0002's table summary says "quota".
7. 3.4: "Implicit coercions are limited to:" — but 02, 04, 05 add more (literal→distinct, EnumLiteral→enum, closure→fn, `@noescape` drop, call-argument `dyn` views, `E2!T`→`E!T`, `Err(e2)` lift, `?`-free coercions, Ok()/`&[]` contexts; table 3.7).
8. 03:190 `as` is "only numeric widening, which cannot fail"; 03:75 "`i64` to `f64` as `as` does" (lossy). Which int→float pairs `as` allows: UNKNOWN.
9. 01:15 "operator overloading beyond a fixed trait-free set" — the set is never listed (distinct operator sets? derived `==`?).
10. Default enum tag type (no `enum(T)`) unspecified (observed: 2-variant enum is 1 byte). Charmi-internal calling convention unspecified.
11. Evaluation order of a hand-written struct literal (source order vs declaration order) unspecified (only `meta.build` says declaration order, 03:129).
12. Keyword lists omit `destructure` (02:105), `error` (`error.Name`), `Self`/`self`; 03:69 "Inches are `inch` (`in` is a keyword)".
13. `null` is a keyword and literal (02:38, 02:84) with no stated type or meaning (6.3 uses `null_ptr(T)`; 06:63 calls `null` an untyped literal).
14. `@field` (02:40), `@comptime_alloc` (06:56) are named but undefined; `@payload_of` exists only in codes C0104.
15. 03:99's compiler-attribute list omits `@cold`, `@no_trap`, `@noescape`, `@escapes`, `@release`, `@sealed`, `@linear`, `@unit_symbol`, `@result_below`: whether a user annotation type may be named `cold`, `sealed`, ... is unclear.
16. `@link("sqlite3")` appears as a standalone line (07:19-20); the grammar's `attribute` only precedes an item. Placement and `@stack_hint` syntax ("declared `stack_hint`", 05:71) unspecified.
17. No labelled loops and no match guards are described; neither is stated as absent (02:307 says "compare in an `if` inside the arm").
18. `match_expr` EBNF requires `,` after every expression arm including the last (02:88): last-arm trailing comma optionality unclear.
19. Lexing of `t.1.0` (tuple path vs float `1.0`), `1..2` (range vs float), `.5`, `1.`, exponent signs, hex floats, separator positions, float suffix on integer literals (`3f32`): silent (observed: `t.1.0`, `1.5e-3`, `1e3` accepted; `.5` S0001).
20. 02:5: a line starting with `**` begins a new statement, but `**` is the binary repetition operator token (03:32); tokenizing `**x` as two derefs vs one token is unspecified.
21. `x is .A | .B` (02:187): `|` after `is` belongs to the pattern although `|` is also binary bitwise-or (level 8 > `is` level 9); the boundary of a pattern inside an expression is unspecified.
22. 4.3 runs linearity "after monomorphization" on CIR, while 6.2 requires a linear pre-check of uninstantiated generic bodies (L0006) and 6.2 type-checks constrained bodies at definition.
23. 8.3 niches list only `?&T`/`?*T`; 03:45 adds `distinct(.niche)`; whether `?Box`, `?[]T`, nested options, `bool` niches exist: UNKNOWN (observed `?&u8` 8 bytes, `?u32` 8 bytes).
24. 08:54 "`usize` and `isize` stay 64 bits (3.1)" — 3.1 is Methods; the rule is in chapter 3's primitive table.
25. `Box` constructor: 03:35 `Box(T).init` / `try_init`; 05:59 names "`Box.new`" as the plain form.
26. Prelude (07:66) omits `Some`, `None`, `Ok`, `Err`, `Option`, `Result`, `Box`, used unqualified throughout; their scope rule is unstated.
27. `main` signatures other than `(env: &Env) !void`, `(env: Env) !void` and no-std `() i32` (09:20): unspecified (codes T0501 exists).
28. `std.process.abort()` (unsafe) exit status and output unspecified; 03:14 lists `abort()` among `never` producers without the unsafe qualification.
29. Shift amount type: obligation is `Range(u32, 0, bits)` (05:28); whether other integer types are accepted as amounts is unstated.
30. Precedence of `in` (unit literal) vs prefix `-`: stated only by example (`-3.0 in m` = `-(3.0 in m)`, 03:69); `in` absent from the precedence table.
31. Run-time format-spec grammar (`{:?}`, `{:.2?}`, `name$`, fill/align) and the set of formattable types: only fragments in the spec (03:83, 06:56).
32. Name lookup order among locals, module items, imports, prelude and built-in type names: only partial rules (4.5).
33. `inline for` vs `comptime for`: 06:10 "`comptime for` (`inline for` over a comptime slice...)" — whether they differ is unclear.
34. The value of a `for` expression (`let empty = for h in handles.drain() { h.join() }`, 09:106) is used but no rule gives a `for` a value (T0812 forbids `break` values in `for`).
35. 05:24 "In a function marked `@no_trap`" — whether it applies to `+=`-style compound assignment and to callees is unstated.
36. Inferred set rule in 05:11 ("an enum `Q` that exactly one other of its sources lifts ... is not added") interacts with `T0902`; tie-breaking when two sources lift `Q` is unstated.
37. 07:47 `main` `Err` printing vs 05:59 OOM message: which applies for an `AllocError` inside a mixed inferred set is unstated (inferred: the variant's own doc/format).
