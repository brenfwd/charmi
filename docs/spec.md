# Charmi Language Specification

Brenden Forward · started Oct 27, 2026

> This file is the source of truth for the Charmi language. Edit it directly; implementation choices that fill gaps live in `docs/decisions.md`.

## 1. Overview

Charmi is a compiled systems language with **linear types**, **types as comptime values**, and **no panics in safe code**, compiled through LLVM. The compiler, `charmc`, is written in Charmi and links LLVM through FFI; it also provides the tools (formatter, audit, binding generator, language server). The first compiler, `charmi0`, written in Python, is kept only as its frozen bootstrap seed (8.6).

### Goals

- **Linearity:** a linear value must be explicitly consumed exactly once. The compiler never inserts implicit destruction.
- **Comptime generics:** types are values of type `type`. Generic code is ordinary functions with `comptime` parameters, evaluated and monomorphized at compile time.
- **No panics in safe code:** every runtime failure is a value (`Result`, `Option`) or is statically ruled out. There is no unwinding, ever.
- **Native performance:** LLVM backend, no garbage collector, no runtime beyond a thin libc layer.
- **Real-world capability:** sockets, threads, files, compression, and C interop sufficient to write, for example, a networked server with persistent storage.

### Non-goals (v1)

- Garbage collection, exceptions, inheritance (3.5 interfaces are structural method sets with no subtyping), implicit conversions, operator overloading beyond a fixed trait-free set, macros beyond comptime.
- Full theorem proving. Safety proofs use range types and simple flow facts, not an SMT solver.
- Currying and implicit partial application: write a closure with explicit captures (3.3) or a pipeline (section 2, Pipelines).

### Instructions for the implementing agent

1. Implement in the order given by the **Checkpoint 1** and **Roadmap** checklists. Do not start a phase until the previous phase's tests pass.
2. Every language feature lands with tests: at least one program that must compile and run with expected output, and at least one program that must be **rejected** with a specific error code.
3. Keep the compiler simple and boring (the seed `charmi0` was plain Python 3.12, standard library plus `llvmlite`; `charmc` is plain Charmi on std). No parser generators. Clarity over speed.
4. When this spec is ambiguous, choose the simplest rule that preserves the three core guarantees (linearity, no implicit drops, no panics), write it down in `docs/decisions.md`, and continue.
5. Never weaken a safety guarantee to make a test pass. If something cannot be expressed safely, it goes behind `unsafe`.
6. (History: `charmi0` was written so it could be ported line by line to Charmi, which it was; `charmc` is the compiler that changes now.)

## 2. Lexical structure and grammar

Source files are UTF-8 with extension `.charmi`. One file is one module. The grammar uses braces and is newline-insensitive; there are no semicolons.

### Tokens

- **Comments:** `//` to end of line; `///` doc comments attach to the next item (Markdown; a ```` ``` ```` or ```` ```charmi ```` block in one is an example that `charmi test` runs as a test of the module, D-2083; `charmi doc` renders them, D-2082). No block comments.
- **`@doc("text")`** (decisions D-2610): `///` lines are sugar for this attribute. It documents the declaration after it (an item, a field, an enum variant or an interface member) exactly as a `///` comment does; a declaration's doc is all its `///` runs and `@doc` arguments joined with a newline in source order, and hover, `charmi doc`, doc tests and `f.doc` read that one text. The argument is one string literal (`S001` otherwise; a `@doc` with no declaration after it is `S001`, one before a type expression `T062`). A macro emits docs with it, splicing a computed text as a literal: `let d = meta.lit(text)` then `quote { @doc($d) pub const $n = struct { .. } }`. The formatter keeps whichever form was written.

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
- **Hex byte strings:** `x"de ad be ef"`: the bytes as pairs of hex digits (either case), with spaces, tabs or newlines between bytes but not inside one; the same type as `"..."` (it compares, matches and coerces like one, to `Str` only when its bytes are UTF-8). A group with a non-hex character or an odd number of digits is S011. For test fixtures and binary constants (decision hex-bytes-literal).
- **Char literals:** `'a'`, type `u32` (Unicode scalar). Byte: `b'a'`, type `u8`.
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
assign      = place ( "=" | "+=" | "-=" | "*=" | "&=" | "|=" | "^=" | "+%=" | "-%=" | "*%=" ) expr ;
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
pattern     = "_" | IDENT | literal | path "(" pattern ")" | path "{" field_pats "}" | "(" pattern { "," pattern } ")" ;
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
- **Linearity and borrowing.** The hidden local follows the ordinary rules: a linear `lhs` must be consumed exactly once by `rhs` (`L001`/`L002` otherwise), an affine `&mut` may be used once, and copyable values may be used any number of times. `&x |> f(_)` pipes a borrow.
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

- **Boolean form** (anywhere an expression may stand): the pattern binds nothing (T052: `_` or a condition, below), and
  the scrutinee is only *borrowed*: `e is PAT` is `match &e { PAT => true, _ => false }` for a place `e` (a name,
  field, index or dereference), so a linear value tested by name is still there afterwards.  A linear temporary
  (`make() is .A`) would never be consumed and is L001.
- **In an `if` or `while` condition** the conjuncts of an `and` chain may be pattern tests, and the names a test binds are
  in scope in the later conjuncts and in the body, nowhere else (not the `else` branch):
  `if e is Some(x) { .. } else { .. }`, `while it.next() is Some(x) { .. }`,
  `if a is Some(x) and x > 3 and b is Ok(y) { .. }`.  The test is a two-arm `match` whose other arm is the `else` branch, so
  a binding moves out of a by-value place scrutinee exactly as `match` does (`if opt is Some(c) { c.close() }` consumes
  `opt`); with no binding (`if opt is Some(_)`) it only tests, and a borrowed scrutinee (`&opt`, `&mut opt`, a field
  through `&self`) binds references as `match` does.  `or` and `not` cannot bind (T052).  `while c and e is P { B }` is
  `loop { if c and e is P { B } else { break } }`; `break` and `continue` in `B` act on that loop.
- **Linear payloads.**  When the scrutinee is a linear enum consumed by a test that binds, a variant the pattern does not
  name that carries a linear payload would be dropped on the `else` path (L014): handle it with `match`, or test a
  reference (`if &r is Ok(c)`).  Variants without a linear payload are fine, and `None` of a linear `?T` needs no arm.
- **Struct patterns** in an `if` / `while` head need parentheses, as struct literals do: `if p is (Point { x: 0, y: _ }) { .. }` (S001).
- No exhaustiveness is required (the false branch covers the rest), and an always-true test is not diagnosed.

### `let .. else`

`let PAT = e else { .. }` binds the names of a refutable pattern for the rest of the block, and runs the `else` block
when the value does not match.  The `else` block must leave the scope (`return`, `break`, `continue`, a call returning
`never`, or an `if` / `match` all of whose paths do; T053 otherwise) and cannot see the pattern's names.

```
let Some(conn) = pool.take() else { return Err(.Busy) }
let LoginIn.Start(start) = login_in(pid, buf)? else { return Err(.Proto(.OutOfRange)) }
for o in xs { let (Some(a), Some(b)) = o else { continue } .. }
let Opened.Ok(c) = open(path) else |other| { other.close()  return }
```

- **Meaning.**  `let P = e else { X }` is `let (a, b) = match e { P => (a, b), _ => X }` for the names `a, b` that `P`
  binds (one name: no tuple; none: just the test), so patterns, ownership and borrows are the `match`'s: a pattern that
  binds moves out of a by-value place scrutinee, one that binds nothing only tests (the place is borrowed), and `&e`
  / `&mut e` bind references.  It is `if not (e is P) { X }` plus the bindings.  `|` alternatives that bind the same
  names are allowed (a plain `let` rejects them); constants and unit variants in `P` are values, not bindings.  An
  annotation types the value, as for a plain `let`: `let Some(n): ?u32 = parse(s) else { return }`.
- **Linear payloads** (L014, as for `is`): when the pattern binds, a linear enum scrutinee is consumed, and a variant
  the pattern does not name that carries a linear payload would be dropped by the `else`.  Name it: `else |other| { ..
  }` binds the value that did not match in the block, where it must be consumed like any binding (L001); or use
  `match`.  `other` has the scrutinee's type, narrowed (D-2745): it is never a value the pattern matched, so a `match
  other` lists only the other variants (an arm for a matched one is T023), and `let .V(x) = other` needs no `else` when
  `.V` is the one variant left (not when `other` is a `&mut`, which a write can change): `let .Ok(c) = open(p) else |other| { let .Err(e) = other  return Err(e.reason()) }`.
- For options, `opt ?? return ..` stays the shorter spelling; `let .. else` is for any other pattern.
- The value of a `let .. else` may itself be an `if` with an `else`: `let Some(x) = if c { a } else { b } else {
  return }` (the first `else` belongs to the `if`).

### String patterns

A string literal is a pattern for a scrutinee of type `[]u8`, `[]mut u8`, `[N]u8` or `&[N]u8`, at any depth and with
`|` alternatives (decisions D-1680, D-1681):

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
- Strings cannot all be listed, so a `match` on a byte sequence needs a final `_` arm (T022, "add `_ => ..`"); a
  literal that an earlier arm already matches is T023.
- A `std.str.Str` and a `String` (or a reference to one) match by their bytes too, as the scrutinee and inside
  another value (D-1823, D-3288): `match cmd { "GET" => .. }`, `match &opt { Some("x") => .., Some(s) => .., None =>
  .. }` with `opt: ?String`, `pair is ("a", 1)` with `pair: (String, u32)`, `Cmd { name: "go", .. }`.  Inside another
  value a literal tests `s.as_bytes()` (a *view pattern*: it borrows the `String` only while the test runs), so the
  value is not moved and a later arm may still bind it, also `&mut`.  `==` on a tuple or option holding a `String`
  against a literal one is T007; write the test as a pattern, `pair is ("a", 1)`.
- Any other scrutinee type is T016.
- Patterns work in comptime code like any other (`const P: u32 = prec("*")` with `prec` a `match` on its argument).

### Binding modes and `var` bindings

Matching through a reference binds references: `match r { S { a, b } => .. }` with `r: &mut S` binds `a: &mut A`,
`b: &mut B` (`&` through a `&S`, D-069).  A field this module may not change (a plain `pub` field of another module's
linear struct, D-086) is bound `&` even then, so an arm can read it while it changes the `pub mut` ones; writing
through that binding is `T005`, whose help offers `pub mut` (D-2740).  An irrefutable `let` takes a struct apart
through a reference the same way (D-2741), and the struct stays borrowed while a binding is used:

```
fn serve(s: &mut Server) void {
    let Server { stats, name, .. } = s     // stats: &mut Stats (pub mut), name: &u32 (pub)
    stats.hits = stats.hits +% *name
}
```

`var name` in a pattern binds a mutable local, as `var` declares one; a plain name binds like `let` (D-2743):
`let (n, var acc) = pair`, `Some(var x) => ..`, `Point { var x, y }`, `Err((_, var f)) => f()` (a closure that
changes its captures).  It binds a value, so `var` in a pattern matched through a reference is `T016`.

## 3. Type system

Every type has a **kind**: `free` (may be copied and discarded implicitly) or `linear` (must be consumed exactly once). Kind is computed, never guessed: a type is linear if it is declared `linear` or contains any linear component.

### Primitive types (all free)

| Type | Notes |
| --- | --- |
| `bool` | `true`, `false` |
| `i8 i16 i32 i64 i128`, `u8 ... u128` | two's complement |
| `isize`, `usize` | 64 bits on every target, wasm32 included (at least the pointer width; D-1941) |
| `f32`, `f64` | IEEE 754 |
| `void` | zero-sized unit, value `{}` |
| `never` | type of `return`, `break`, `abort()`; coerces to anything |
| `type` | comptime-only; values are types |
| `comptime_int`, `comptime_float` | arbitrary precision, comptime-only |
| `Range(T, lo, hi)` | integer `T` statically known to lie in `[lo, hi)`; see section 5 |

### Compound types

- **Structs:** `struct { x: i32, y: i32 }`. Nominal: each `struct` expression creates a distinct type. Named by binding: `const Point = struct { ... }`.
- **Field defaults** (decisions D-3265): a field may be declared `name: T = value`; a struct literal that leaves the field out gets `value`, so `const Zlib = struct { pub window: u8, pub level: u8 = 6 }` is built as `Zlib { window: 15 }` or `Zlib { window: 15, level: 9 }`, and `S {}` sets every field to its default.  `value` is a compile-time constant of type `T`, checked and evaluated once, where the struct is declared (it may name that module's private items; in a generic struct, once per instance), also when no literal uses it: a value comptime code cannot compute is `C001` / `C008`, one of another type `T001`, one that needs the struct's own default `T018`.  A default does not change who may build the struct: a field another module cannot see still makes its literal `N008`, defaulted or not.  A union member, and a field of a linear type, cannot have a default (`T067`: a constant is copied into every literal; a linear value is made by code).  A literal that leaves out a field without a default is `T008`, whose help offers both fixes.  Patterns are unchanged: `..` names the fields left out.
- **Parameter defaults** (decisions D-3061): a function's trailing parameters may be declared `name: T = value`, and a call may leave out any suffix of them: `fn join(xs: []Str, sep: []u8 = ", ") String` is called `join(xs)` or `join(xs, " | ")`; a method too (`p.scaled()` for `fn scaled(self: &P, by: i32 = 2)`), and a generic function (`first(i32, x)` for `fn first(comptime T: type, x: T, n: usize = 3)`).  `value` follows field defaults: a compile-time constant of type `T` (a literal, a `const`, constant arithmetic, a struct literal, an enum shorthand, a call comptime code can evaluate), checked and evaluated once where the function is declared (it may name that module's private items, never another parameter), also when no call uses it; the call site passes it, so the function itself, its `fn(..)` type and a `dyn` view keep every parameter: `let f: fn([]Str, []u8) String = join` is called with both arguments.  There are no named arguments, so only trailing parameters may have defaults; a parameter without a default after one with a default, and a default on a closure's, an `extern` function's, an interface method's, a test's or a variadic parameter, or on a parameter of a linear type, is `T067`.  A call that leaves out a parameter without a default is `T002` (`` `d` takes 2 to 4 arguments but 1 was given ``), whose help names the missing parameter and shows the defaults as `name = value`.  A `comptime` parameter may have a default too (lane rpc-lang): `fn Service(comptime S: type, comptime Role: type = PeerRole) type` is called `Service(Kv)` or `Service(Kv, KvRole)`, and `Service(Kv)` is the same instance as `Service(Kv, PeerRole)`.  Its default is evaluated like a written comptime argument where a call leaves it out, in the function's own scope, so it may name the earlier comptime parameters (`fn Pair(comptime A: type, comptime B: type = A) type`); a default of the wrong type is `T001` at the default.  Like a run-time default, a comptime default that names no parameter (nor does its parameter's type) is checked once at the declaration, even when no call uses it (`comptime T: type = Nope` is `N001`, `comptime R: type = 3` is `T001`, whose help shows `comptime R: type = u32`), and a call that leaves it out then reports nothing more; one that names an earlier parameter is checked where a call uses it, the first place its value is known.  More than about three options belong in an options struct with field defaults (`connect(addr, Opts { retries: 5 })`).
- **Linear structs:** `linear struct { fd: i32 }`. Also linear: any struct with a linear field.
- **Enums (tagged unions):** `enum { Ok(T), Err(E) }`, `enum(u8) { Red, Green }` for explicit tag type. Linear if declared `linear` or any payload is linear.
  An enum without payloads and with a tag type may number its variants: `enum(u8) { Add = 1, Sub = 2, Mul }`; a variant without `= N` is the previous one plus 1, the first is 0; the values are constant integers that fit the tag type and are distinct (T056).  `e as u8` gives the discriminant, `E.try_from(n)` (an `?E`, `None` for a value no variant has, also one that does not fit the tag type; without `= N` the number is the variant's index) is its inverse, `match` and `==` see the variants; `@tag_of(&e)` stays the variant's index (the stored tag is the index, so `@bit_cast` of such an enum shows the index, not the discriminant; a `@repr(c)` enum stores the discriminant: 7.2, D-3093).
- **Equality.**  `==` and `!=` are defined on integers, floats, `bool`, raw pointers, enums without payloads, `?T`, `[]T`, `[N]T` and `&[N]T` (and tuples of these), where `T` is again comparable: variants are equal when they are the same variant; `None == None`, `Some(a) == Some(b)` iff `a == b`; slices and arrays are equal when their lengths and then their elements are (`s == "fn"` compares contents, never pointers; a `[]T`, an `&[N]T` and a `[N]T` compare with each other).  A comparison reads its operands (a linear enum is not consumed).  Floats compare as `==` on floats does, so a slice holding a NaN is not equal to itself.  Not defined (T007): enums with payloads (test a variant with `e is .V(_)`), structs (compare fields, or write an `eql` method), results `E!T`, inferred error sets, views (`dyn`), and the ordering operators on any of these.
- **Ordering.**  `<`, `<=`, `>` and `>=` are defined on integers and floats, and on `[]T`, `[N]T` and `&[N]T` of an integer `T`, lexicographically: the first element where the operands differ decides, and when one is a prefix of the other the shorter is less (`"app" < "apple"`).  `Str` and `String` order by their bytes (code point order), as `==` compares them: `name < "m"`, `a >= b`; `a.cmp(b)` returns the `mem.Order` (D-2747).  Structs, tuples, enums, `?T`, and sequences of floats or of anything else have no ordering operators (T007; give a struct a `less` method).
- **Untagged unions:** `union { a: u32, b: f32 }`. Reading a field is `unsafe`. Fields must be free.
- **Arrays:** `[N]T`, length a comptime `usize`. Kind follows `T`.  In the type of a `let`, `var` or `const` whose initializer is an array literal, the length may be written `_` and is the literal's element count: `const CODES: [_][]u8 = ["E001", "E002"]` is a `[2][]u8`, so adding an entry never means recounting (nested too: `[_][_]u8 = [[1, 2], [3, 4]]` and `[2][_]u8` count the first element).  The elements are still checked against `T`.  Anywhere else (a field, a parameter, a return type) with a non-literal initializer (a call, `[x] ** N`) and for a nested `[_]` of an empty literal `[_]` is T066 (a field or parameter of any length is a slice `[]T`); inside a pipeline's right-hand side `_` stays the pipeline's value (`3 |> [_]u32` is `[3]u32`, D-134) (D-2650).
- **Slices:** `[]T` is a fat pointer (ptr, len) to borrowed data; always free (it is a borrow).
- **References:** `&T` (shared, free, copyable) and `&mut T` (exclusive, free but not copyable: moved like an affine value, released at end of its scope). See section 4.
- **Owning pointer:** `Box(T)` from std, linear; it keeps the allocator it was made with. `Box(T).new(alloc, x)` returns `AllocError!Box(T)` for a disposable T (a value it cannot store is destroyed through its own deinit); `Box(T).try_new(alloc, x)` returns `(AllocError, T)!Box(T)` for every T. Freed by `box.deinit()` or consumed by `box.unbox()`; neither takes an allocator.
- **Raw pointers:** `*T`, `*mut T`, `?*T` (nullable). Free. Dereference only in `unsafe`; they hold no loan, so the `unsafe` code vouches that the pointee is alive (7.1).
- **Optionals:** `?T` is sugar for std `Option(T)` = `enum { Some(T), None }`.
- **Results:** `E!T` is sugar for `Result(T, E)` = `enum { Ok(T), Err(E) }`. `!T` infers the error set (section 5.1).
- **Function types:** `fn(i32, i32) i32`, or with parameter names, `fn(key: []u8, n: u64) u64` (lane rpc-lang): every parameter named or none (`S001` at the first that breaks the rule, or at a name used twice), `@noescape` / `@escapes` before the name.  The names document the parameters and are not part of the type: `fn(key: []u8) u64` and `fn([]u8) u64` are the same type, and the formatter keeps them.  Function values are free. Closures: see 3.3.
- **Tuples:** `(A, B, C)` anonymous structs with fields `.0 .1 .2`.
- **Vectors:** `Vector(N, T)`, N lanes of an integer, float or `bool` type for SIMD (3.6). Free.
- **Distinct types:** `const NodeId = distinct u32` makes a new nominal type with the representation of an integer or float base (Phase 11k, D-1700..D-1704); two `distinct u32` are different types and the type prints by its name.  A literal coerces to it where it is expected (`let n: NodeId = 3`); `NodeId.from(x)` converts a base value in and `n.raw()` takes it out; mixing with the base or another distinct type in an operator is T057, `as` into it is T012 (`n as u64` out of it widens like the base).  Operators come in opt-in sets: the default is comparison and hashing (`==`, `<`, `Map(NodeId, V)` keys); `distinct(.additive) f64` adds `+` and `-` of two values, unary `-` and scaling by the base (`d * 2.0`, `d / k`); `distinct(.all) i64` has every operator and method of the base.  Others are T058.  Integer rules (5.2) apply unchanged, `fmt` prints the base value, and an `extern "c"` signature may use it with the base's ABI.  `T.try_from(x)` converts any integer into an integer distinct type (`None` out of range).
- **Units of measure:** every `distinct(.additive)` type is a base unit; see "Units of measure" below for products, scales, conversions, printing and `std.units`.
- **Niches:** `const NodeId = distinct(.niche = u32.MAX) u32` (Phase 11l, D-1710..D-1712) names one base value that is never a `NodeId`; a bare `.niche` means the base's `MAX`, the usual choice for an id, so `distinct(.niche) u32` is the same type (D-3090); `?NodeId` stores `None` as that value and has the size of `NodeId`.  The niche must be an integer constant in the base's range, the base an integer, and the type comparison-only (T059 otherwise; so a niche never combines with `.scale`, which needs `.additive`).  The niche value where a `NodeId` is expected (a literal or constant), and `NodeId.from(x)` of an `x` not known at compile time, are T059; `NodeId.try_from(x)` gives `None` for it.  `NodeId.MIN` and `NodeId.MAX` are the smallest and largest `NodeId`s, typed `NodeId` (the base's bounds stepped past the niche: `u32.MAX - 1` here), and `NodeId.niche` is `Some(u32.MAX)`, a `?u32` (decisions D-2840, D-2842).  `std.collections.Arena(T, Id)` is the append-only table these ids index (`push(x) AllocError!Id`, `get(id) ?&T`).

  ```
  const NodeId = distinct u32
  const Meters = distinct(.additive) f64
  fn walk(legs: []Meters, k: f64) Meters {
      var s: Meters = 0.0
      for x in legs { s += x }
      s * k
  }
  const Seconds = distinct(.additive) f64
  fn speed(d: Meters, t: Seconds) Meters / Seconds { d / t }
  ```

#### Units of measure

##### Unit types

Every `distinct(.additive)` type is a base unit (lane units, D-3020..D-3022).  `*` and `/` of two units over one base give the product unit (`d / t : Meters/Seconds`, `v * t : Meters`), units that cancel give the base (`a / b : f64` for two `Meters`), and a base value or literal divided by a unit gives its inverse (`1.0 / t : 1/Seconds`).  In a type, `A * B`, `A / B` and `1 / B` of units name the product (`const Accel = Meters / (Seconds * Seconds)`, `fn f(..) Meters / Seconds`); one product is one type however it is written (factors print in one canonical order: `K * M / S` and `M * K / S` are `M*K/S`), and the number `1` is no scale (`1 * S`, `S * 1`, `S / 1` are `S`; lane units-6).  It prints by a `const` alias that names it (`const Force = Kilograms * Meters / (Seconds * Seconds)`: diagnostics, hover and `T.name` say `Force`; lane units-4): one declared in the module the diagnostic is about, else one declared beside its base units (`std.units.Newtons`), else by its factors (`Meters/Seconds^2`); a unit's name drops its module path unless another type has the same last name (`expected Seconds, found std.units.Seconds`; D-3111, lane units-5).  Units over different bases do not combine (T057); `*` or `/` of a non-unit in a type is T015; a number in a unit (`const A = 2 / S`, `S * 60`) is T057 naming the unit, whose help declares the multiple with a `.scale`.  The operation is the base's, so integer units keep the integer rules.  Mixing two scales of one quantity in an operator is T057 / T001 with the `.to` to write.

##### SI symbols

`N in U` is a unit of `std.units` spelled with SI symbols (lane units-7, decision si-unit-symbols): `f64 in m/s`, `f64 in kg*m/s^2`, `f64 in 1/s`, `i64 in ms`.  `N` is a built-in number type; `U` is symbols, `1` (as `1/s`), `*` and `/` (left to right), `^n` / `^-n` (1 to 64) and parentheses.  `in` binds tighter than `[]`, `?` and `&` (`[]f64 in m` is a slice of `f64 in m`).  The symbols exist only after `in`, need no import (the compiler loads `std.units`) and are: `s m kg A K mol cd`, `N J W Pa Hz C V`, and the scaled units `ns us ms min h d mm cm km ft mi g mg L`; over `i64`, `ns us ms` are `Nanos`, `Micros`, `Millis`.  The type is the product of those units: `f64 in m/s` is `std.units.Meters / std.units.Seconds`, `f64 in N` is `f64 in kg*m/s^2`, `f64 in Hz` is `f64 in s^-1`.  In the module that writes it, diagnostics, hover and `T.name` print it as written (`f64 in m/s`) unless a `const` alias there names the unit, and `T.unit` (`{:?}`, `{:u}`) prints the symbols (`m/s`).  An unknown symbol is N001 with the nearest one; a symbol whose unit is over another base (`f32 in m`, `i64 in s`) T057; a unit that cancels, a power 0 or a number (`2*m`) T015; anything else after `in` S001.

Prefixes, values and symbols of your own (lane units-8, decision si-unit-prefixes): an SI prefix `k M G m u n` (`µ` or `μ` for `u`) goes on `s m g A K mol cd N J W Pa Hz C V L` and names the unit with that `.scale` over `f64`, as std.units declares `Kilometers` (`.scale = Meters * 1000`): `f64 in kN` has `.scale = Newtons * 1000`, `f64 in µA` `.scale = Amperes / 1000000`, one type in every module, converted with `.to` like any scaled unit.  A symbol of the table wins (`ms`, `km`, `kg`, `cd`, `min`, `mi` keep their meaning; `µs` is `us`), a prefix goes on no prefixed or non-SI symbol (`kkm`, `kft`: N001), and a prefixed unit over `i64` is T057.  The micro sign starts a name only after `in`, `*`, `/` or `(`.  Inches are `inch` (`in` is a keyword).  A number literal before `in` is a value: `3.0 in m/s` is `(f64 in m/s).from(3.0)`, a float literal over `f64`, an integer literal over `i64` when every symbol has a whole-number unit (`250 in ms`) and otherwise over `f64` (so `3 in m` asks for `3.0`); a suffix names the number type (`3.0f32 in m`: T057).  Only a literal takes `in`: a variable converts with `.to(f64 in km)` or becomes a unit with `(f64 in m).from(x)`.  `-3.0 in m` is `-(3.0 in m)`.  `@unit_symbol("nmi")` before a unit's `const` (`.additive`) gives it the symbol `nmi` after `in` in that module and the modules that `import` it; the symbol is a name that is no SI symbol and no prefixed one (T015), and on anything but a unit the attribute is T062.  Hover on a symbol shows its unit and `.scale` (or the declaration of a symbol of yours).

A symbol of yours is visible where its module is imported (`import geo`, `import geo.*`) or the unit itself is (`import geo.NauticalMiles`), and takes no SI prefix (`knmi` is N001: declare the scaled unit with a symbol of its own); lane units-10, decision D-3344.  In a module that writes no symbols, `T.unit` (`{:?}`, `{:u}`) prints a unit with symbols when each of its factors has one, from a spelling elsewhere in the program or `@unit_symbol` (`m/s`, `kN`, `nmi`), unless that module declares an alias of it; a unit no module spelled prints by name (`Volts`).  After `in`, completion offers the symbols, and the prefixed ones of the prefix typed (`kN` after `k`).

##### Scales and conversion

`const Millis = distinct(.additive, .scale = Seconds / 1000) i64` declares a unit as `num / den` of another (lane units-2, D-3110; `.scale = U * k`, `k * U`, `U / k`, `U * k / j`; `k`, `j` positive integer constants, a non-unit or a non-integer factor is T015, `.scale` without `.additive` T059).  `x.to(U)` converts a unit value to `U` when both reduce to the same unscaled units (derived units convert factor by factor: `(Kilometers / Hours).to(Meters / Seconds)`), over any bases: the base value is converted to `U`'s base and multiplied by the ratio (`Millis.from(1500).to(Seconds)` is `1.5`).  Into a float unit `.to` always applies (`i64` to `f64` as `as` does); into an integer unit only an exact up-scale over a base that holds every source value, whose `*` is proven like any other (5.2); a float unit into an integer one, a remainder (`Micros` to `Millis`) or a narrower base is T058, two different quantities T058, a non-unit target T001.

##### Rounding conversions

`x.to_round(U)` (nearest, ties away from zero), `x.to_floor(U)` (toward negative infinity), `x.to_ceil(U)` (toward positive infinity) and `x.checked_to(U)` (`None` unless exact and in range) say what `.to` may not lose (lane units-3, decision unit-rounding-conversions; `to_ceil` lane units-4).  Into an integer unit `to_round` / `to_floor` / `to_ceil` give `U` when every result fits its base (`Micros.from(1500).to_floor(Millis)` is `Millis` 1) and `?U` when one may not (a float source: NaN or out of range; a narrower base); `checked_to` is always `?U` and takes integer units only (T058 names `.to` or `to_round` otherwise).  Into a float unit they give a whole number of `U`.  T058's help writes the one that applies (`x.to_floor(Millis)`, `x.to_round(Millis)?`, `x.checked_to(Small)?`).  For negative values: `Micros.from(-1500)` is `-2` by `to_floor` and `to_round`, `-1` by `to_ceil`.

##### Printing

`{}` prints a unit value as its number (`{}` of `Meters.from(3.0)` is `3.0`), so logs, CSV and JSON stay unchanged (D-3111).  `{:?}` appends the unit (`93.5 Seconds`, `3.0 Meters/Seconds`, also inside a struct or array) and `{:u}` prints the unit alone (`Seconds`); `{:.2?}` rounds a float unit's number (`3.00 Meters/Seconds`, lane units-5); `{:u}` of a type that is no unit, or with `+`, `0` or a precision, is C011 (D-3111 amended, lane units-4).  Both read `T.unit` (3.2): the unit as diagnostics spell it, without module paths.

##### std.units

`std.units` declares the SI base units over `f64` (`Seconds`, `Meters`, `Kilograms`, `Amperes`, `Kelvins`, `Moles`, `Candelas`), their common scales (`Milliseconds`, `Hours`, `Kilometers`, `Inches`, `Grams`, `Liters`, ...), whole-number time over `i64` (`Nanos`, `Micros`, `Millis`) and derived units as products (`Newtons = Kilograms * Meters / (Seconds * Seconds)`, `Joules`, `Watts`, `Volts`, `Hertz`, `MetersPerSecond`); `f64 in m/s` names them by their SI symbols.

### 3.1 Methods

Functions declared inside a struct/enum body are associated functions. If the first parameter is named `self` with type `Self`, `&Self` or `&mut Self`, it is callable with method syntax `x.f()`. Method-call auto-borrows: `x.len()` where `len(self: &Self)` takes `&x` automatically. It never auto-moves a linear value; consuming calls must name the value (`tx.commit()` where `commit(self: Self)` is allowed because the receiver expression is a whole local and the move is visible).

An associated function (also an interface method) may be named after a built-in type, since it is only reached after a `.`: `fn i64(self: &mut Self, v: i64) Value` is called `fb.i64(0)` and `Wire.u8(7)`, and inside the body `i64` still names the type.  Module-level items, locals and associated constants still may not (N002, D-023, D-2652).

### 3.2 Type reflection (comptime only)

For `T: type`: `T.linear: bool`, `T.size: usize`, `T.align: usize`, `T.name: []u8`, `T.kind_of: TypeKind` (enum: Bool, Int, Float, Void, Never, Type, ComptimeInt, ComptimeFloat, Range, Pointer, Ref, Slice, Array, Tuple, Struct, Enum, Union, Fn, Code, Interface, Dyn, LinearDyn, Vector; an option `?T` is an Enum whose variants are `Some` with payload `T`, then `None`), `T.fields: []Field` for structs, `T.variants: []Variant` for enums, `T.decls` for associated functions and constants, `T.has(name): bool`; `T.lanes: usize` for vectors (3.6); `T.unit: []u8`, the unit of measure as diagnostics spell it without module paths (`Meters/Seconds`, an alias's name such as `Force`), "" for a type that is no unit (what `{:?}` and `{:u}` print; D-3111 amended).  For an integer type, `T.MIN` / `T.MAX` (untyped integers; for a distinct type, values of `T` that skip its niche), `T.BITS`, `T.signed` and `T.niche: ?B`, the base value `?T` stores as `None` (`Some(N)` of the base `B` for `distinct(.niche = N) B`, `None` for any other integer type; generic code asks `T.niche == Some(0)` to know whether all-zero bits are a valid `T`; decisions D-2840).

**Annotations** (decisions D-1760). A struct field, an enum variant (decisions D-3311) and a `struct`, `enum` or `union` type expression (or the `const` that binds one, as for `@repr`) may carry user annotations: `@name`, `@name(arg)` or `@name(arg, k = v, ..)`, where `name` is not one of the compiler's attributes (`@link`, `@recursive`, `@intrinsic`, `@target_features`, `@export`, `@audited`, `@thread_spawn`, `@thread_start`, `@stack_hint`, `@satisfies`, `@send`, `@sync`, `@not_send`, `@not_sync`, `@repr`, `@from`, `@doc`, `@annotation`). `name` is a type path, one name or a dotted path written without spaces (`@json.field`: the struct type `field` of the imported module `json`; `@json .field` is `S001`); it resolves like a type name in the declaring scope and must be an *annotation type*: a struct type `A` whose declaration is marked `@annotation` (`@annotation pub const A = struct { .. }`, or `const A = @annotation struct { .. }`; decisions D-3016). An unknown name is `N001`; any other type, an unmarked struct included, is `T062` (its help names the marker); `@annotation` with arguments, or before anything but a `struct` type expression or the `const` that binds one, is `T015`; the annotation is the struct literal `A { k: v, .. }`, in which a field left out is its default when it has one (`max: u32 = 5`, D-3265), else `None` when its type is `?T` and `false` when it is `bool` (any other field must be given: `T008`), and at most one positional argument fills `A`'s first field; a bare name that spells a `bool` field of `A` is that field set to true (`@arg("Root", positional)` is `positional = true`, it is not the positional argument, and never refers to a constant of that name; decisions D-3074). An array literal given for a `[]T` or `?[]T` field is a static slice (`@skip([3, 4])` is `skip { ids: &[3, 4] }`; decisions D-3310). A field of type `EnumLiteral` (built in, comptime only: `name: []u8` and `at: Span`) takes `.Name` before any enum is known: `@requires(.Writer)` is `requires { role: EnumLiteral { name: "Writer", at: <the token> } }`; comptime code that knows the enum converts it, `const r: Role = req.role` (an `EnumLiteral` coerces to any enum in comptime code, `C008` in run-time code), and a name that is no payload-less variant of `Role` is `N004` at the `.Writer` token, with the nearest variant (decision annotation-enum-literal). It is type-checked and evaluated at compile time once, when the annotated type is created, so its errors are reported at the annotation. The same annotation type twice on one place, a compiler attribute on a field or variant (other than a variant's `@from` and `@doc`), and an annotation on a function, a plain `const` or a module are `T062`. Annotations change nothing in the program; comptime code reads them with `std.meta.annotation.of_type(T, A)` and `.of_field(T, "f", A)` (for an enum, `"f"` names a variant), each `?A`; an `A` that is not an annotation type is `T062` there too, so a misspelled annotation type cannot read `None` silently.

```
@annotation
pub const json = struct { name: ?[]u8, skip: bool }

pub const Status = struct {
    @json(name = "enforcesSecureChat") pub enforces_secure_chat: bool,
    @json(skip = true) pub cached: u64,
}
// annotation.of_field(Status, "enforces_secure_chat", json) == Some(json { name: Some("enforcesSecureChat"), skip: false })

pub const Mode = enum { @json(name = "fast") Fast, Slow }
// annotation.of_field(Mode, "Fast", json) == Some(json { name: Some("fast"), skip: false }); in `comptime for v in Mode.variants`, `v.annotation(json)`
```

A library's annotation type is usually named through its module, so that importing the module is enough and the
name says whose annotation it is (std.json's `field`, std.cli's `arg`, std.wire's `packet`):

```
import std.json

pub const Status = struct {
    @json.field(name = "enforcesSecureChat") pub enforces_secure_chat: bool,
    @json.field(skip = true) pub cached: ?u64,
}
```

A `T.fields` row `f` also has `f.owner: type` (the type it was read from) `f.doc: []u8` (the `///` doc text written before the field, "" without one; decisions D-1807) and `f.is_pub: bool` (true for a `pub` field and a tuple element, false for a field only its own module or package can read; seen from inside the declaring module, a private field is listed with `is_pub == false`; generic code uses it to reject a non-`pub` field at check time instead of N008 at the use), and `f.annotation(A)` is `of_field(f.owner, f.name, A)`; a `T.variants` row `v` has `v.annotation(A)` the same way (decisions D-3311) and `v.doc: []u8`, the `///` text written before the variant (decisions D-3073). Both are evaluated at compile time wherever they are written; to branch on the result, match it inside a `comptime { }` block (`comptime { match f.annotation(json) { Some(j) => j.name ?? f.name, None => f.name } }`), since `comptime if .. is Some(j)` cannot bind. A name that `T` does not have, or a type with no fields other than a tuple, is `N003`. `T.fields` lists the fields visible where it is written: read from another package, only `pub` ones.  `T.private_fields: usize` counts the fields it leaves out there (a closure's captures included; 0 for a tuple; on any other type it is `N004`, so code over every `T` asks it under `comptime if T.kind_of == .Struct`), so generic code that must see the whole value (a structural hash, a generator) asks `T.private_fields == 0` instead of comparing field sizes with `T.size` (decisions D-2841).  When that leaves out every field of a user's struct and the generic code doing it reports an error, the error carries a note naming the type and the fix (decisions D-1846).

**Reflective construction** (decisions D-1760). `std.meta.build.build(P, fn (comptime f) { e })` is the struct literal of `P` whose value for each field is `e` with `f` bound to that field's `P.fields` row (for a tuple type `P`, the tuple of one `e` per element, `f.name` being `"0"`, `"1"`, ..: a decoder reads a parameter tuple `F.params` of any length; lane rpc-lang-2); the closure must be written in place, with one parameter (left untyped or typed `Field`; it is a comptime value whether or not it is written `comptime f`) and an optional result type that must be the field's (`f.ty`). `e` is checked once per field against the field's type, and an error in it carries a note naming the field. Like a `comptime for` body, `e` is expanded where the call is written: `?` and `return` in it leave the enclosing function, and the enclosing function's names are in scope without a capture list. Fields are evaluated in declaration order, and linearity, `errdefer` and visibility apply as to a literal written by hand (a field not visible at the call is `N008`), with one addition: when every linear field of `P` has a `deinit` method, the linear fields already built are released with it (in reverse order) when a later field fails with an error, so `r.read(f.ty)?` needs no `errdefer` (decisions D-2775); a linear field without `deinit` followed by a fallible one is `L001`. A `P` that is neither a struct nor a tuple type, a second argument that is not such a closure, or a parameter of another type is `C013`:

```
fn decode(comptime P: type, r: &mut Reader) Error!P {
    Ok(build(P, fn (comptime f) { r.read(f.ty)? }))
}
```

An associated item of `T` named like a reflection member wins over it (`T.name` is a user's `fn name` when `T` has one, `Channel(T).send` the channel's method), so generic code that must name any type uses `std.meta.text.name(T)`, and code that asks about any type uses `std.meta.send(T)`, `sync(T)`, `size(T)` and `align(T)`, which no member hides (decisions D-1752, D-3260). When such an item is used where the member was meant, the error there (`T001`, `T007`) names the member it hides and the reader to use. Types compare with `==` / `!=` in comptime code: `comptime if F == u8 { .. } else if F.kind_of == .Struct { .. }`.
**Reflective variant construction** (decisions D-2778). `std.meta.build.build_variant(v, a, ..)` is `E.V(a, ..)` and `build_variant(v)` is the payload-free `E.V`, where `v` is the row of `V` in `E.variants`, known at compile time (usually the variable of `comptime for v in E.variants`); the enum is the row's `owner`. The payload is checked against the variant's payload type as in a call written by hand (`build_variant(v, a, b)` for a variant of two values, D-2771; `Err` lifting through `@from` as in `E.V(x)`). A first argument that is not a variant row, a missing payload, or a payload for a variant without one is `C013`; a run-time `if` around the call is checked for every variant, so code over variants of both kinds tests `comptime if v.has_payload`:

```
fn named(comptime E: type, word: []u8) ?E {
    comptime for v in E.variants {
        comptime if not v.has_payload { if word == v.name { return Some(build_variant(v)) } }
    }
    None
}
```


**Function types and calls from a tuple** (decision fn-type-reflection). For a closure or `fn` type `F`, `F.params: type` is its parameter types as a tuple type (`fn(u32, []u8) bool` gives `(u32, []u8)`, `fn() R` gives `()`), beside `F.result`; on any other type it is `N004`. A `T.decls` row `d` has `d.name`, `d.is_fn`, `d.is_method` and `d.ty: type`, a function's `fn` type (a method's first parameter is its `self`: `fn(&Kv, u32) []u8`), `void` for a constant and for a function with no run-time type (generic, comptime-only, an intrinsic). **Parameter names** belong to the declaration, not the type (decisions fn-param-names; as in Swift, SE-0111): `fn(key: []u8) u64` and `fn([]u8) u64` are one type, so `F.params` is an unnamed tuple and `F.param_names` is `N004` (its help names the rows below). A `T.fields` row `f` of a field declared with a named `fn` type has `f.param_names: [][]u8` (`get: fn(key: []u8) V` gives `["key"]`; empty when the type is written without names or is not a `fn` type), and a `T.decls` row `d` has `d.param_names`, aligned with `d.ty.params` (`self` first for a method; empty for a constant or a function with no run-time type), so a service declaration's names reach generated code and its messages. `@call(f, args)` calls `f` with the elements of the tuple `args` as its arguments, and `@call(x, name, args)` is the method call `x.name(..)` with them, `name` a comptime `[]u8` (usually `f.name` or `d.name` of a `comptime for`); `{}` passes no argument.  Several tuples pass their elements in order (lane rpc-lang-2): `@call(f, (auth,), args)` is `f(auth, args.0, args.1, ..)` for an `args` of any length, so generic code prepends a value without a case per arity; a second argument that is a tuple or `{}` makes the function form, anything else is the method name. each tuple is evaluated once, in order, before the callee; its elements are moved into the call (a linear element is consumed by it) and each is checked against its parameter as in a call written by hand, so a count or type mismatch is the same `T002` / `T001`. An argument tuple that is not a tuple is `T001` at it, and a wrong number of `@call` arguments `T002`, each with a help that shows both forms. Together they let comptime code walk a struct of `fn` fields (a service declaration) and call an implementation's methods with decoded arguments:

```
const KvService = struct { get: fn(u32) []u8, put: fn(u32, u32) u32 }

fn dispatch(comptime S: type, impl: &mut Kv, r: &mut Reader) Error!void {
    comptime for f in S.fields {
        if r.method() == f.name {
            let args = r.read(f.ty.params)?     // `(u32,)` for `get`
            return r.reply(@call(impl, f.name, args))
        }
    }
    Err(Error.NoSuchMethod)
}
```

**Method families** (decision method-family). A struct may declare one method family, `fn [name in S](self: &Self, args: ..P) R { .. }` (with any `self` form and visibility): for each field `f` of the struct type `S`, `x.f(a, b)` is a method of the struct. `S` is evaluated where the struct is created, so a generic struct's comptime parameters are in scope. The call is checked as the family's method called with the comptime string `name = "f"` and `args` the tuple `(a, b)` of type `P`, which usually depends on `name`; so each argument is checked against its element of `P` as in a call written by hand (`T001` at the argument), and the body is instantiated once per name. The struct's own members win over the family's; a name that is no field of `S` is `N004` at the method name, whose "did you mean" counts the family's names; a call with the wrong number of arguments is `T002` at the method name ("`put` takes 2 arguments but 1 was given") when `P` is a tuple type. The language server completes the family's names after `x.` and hovers one as the field of `S` that gives it, when `S` is a named struct (not a comptime parameter). A family takes exactly `self` and one `..` parameter (`S001` otherwise). This is how a client type generated from a service declaration (a struct of `fn` fields) has named, typed methods:

```
fn Client(comptime S: type) type {
    return struct {
        impl: &mut Kv,
        pub fn [name in S](self: &mut Self, args: ..Params(S, name)) Result(S, name) {
            @call(self.impl, name, args)
        }
    }
}
// Client(KvService) { impl: &mut kv }.get(3) is `@call(kv, "get", (3,))`, typed as KvService's `get: fn(u32) []u8`
```

### 3.3 Closures

`fn |captures| (params) Ret { body }`. Captures are listed explicitly: `x` (move), `var x` (move into a copy the closure may change), `&x` (borrow), `&mut x`. A closure without captures may leave out the empty list: `fn (params) Ret { body }` (a `{` on the same line after the parameter list and the optional result type makes `fn (` a closure, not a function type; in a `no_struct` context, such as a declaration's result type or an `if` head, `fn (` is always a type; D-1831).

Where a closure is checked against an expected `fn(P1, .., Pn) R` (or `?fn(..)`) type of its arity (an argument, an annotated `let` or `var`, an assignment, a struct field, a `return` or block tail), a parameter written without `: Type` has type `Pi` and a left-out result type is `R`; typed and untyped parameters may be mixed (`fn (a: i32, b) { .. }`). A closure passed for a parameter `f: F` whose type parameter is declared with a bound, `comptime F: fn(P1, .., Pn) R` (a `fn` type as the declared type of a comptime parameter that a later parameter's type is exactly), is checked against that bound in the same way, so a capturing closure leaves its types out too: `fn sort_by(comptime F: fn(&T, &T) bool, less: F)` takes `xs.sort_by(fn |w| (a, b) { w[*a] < w[*b] })`. `F` is then the closure's type (or a function's, `apply(4, double)`, or given explicitly, `apply(@type_of(c), 4, c)`) and must have exactly the bound's parameter and result types (T001 otherwise); the bound may name earlier type parameters. A `comptime f: fn(..) R` that no later parameter has as its type stays a comptime function value (D-2690). The bound's result may be `_`, `comptime F: fn(&mut T) _`: the result is then the closure's own, taken from its body (its tail, or its first `return` value, an untyped integer literal being `i32` as in a `let`) unless it writes one, any result meets the bound, and the callee names it `F.result` (`fn with_lock(m: &Mutex(T), comptime F: fn(&mut T) _, f: F) F.result`; `fn sort_by_key(comptime F: fn(&T) _, key: F)` orders by `F.result`). When such a closure's body uses `?`, its result is an error union `!T` whose error set (`@type_of(f).Error`, 5.1) is the union of the errors `?`, `Err(..)` and whole-result returns in its body propagate (respecting `@from` lifts within the set and when the closure is coerced to `fn(..) E!T`) and whose success type `T` comes from its first non-`Err` `return` or its tail (`Ok(v)`, a whole `E!T` result, or a bare `v` wrapped in `Ok(v)`), `void` when the body ends without a value or diverges without `Err` returns (`?` on `?T` without a fixed result, or a body whose paths all return `Err(..)`, is T018 with a help naming the signature to write; decision closure-try-infer). A body whose tail or first `return` has no type of its own (`None`, `Ok(x)` without `?`) is T018: such a closure writes its result. `_` is a result only in a closure bound's own `fn` type (T015 elsewhere: a run-time parameter, a `let`, a nested `fn` type) (D-3031). Without such an expected type an untyped parameter is T064, and a left-out result is the body's, as under a `_` bound: the tail's type or the first `return` value's (an untyped integer literal is `i32`), `void` when the body ends without a value or never ends, and an error union `!T` when the body uses `?`; so a closure passed for `comptime F: type, f: F` (`sc.spawn(STACK, fn |&env, cfg| () { run(&env, cfg)? })`, the callee naming the result `F.result`) or bound by `let` leaves its result out, and a tail with no type of its own (`None`) is T018 with a note to write the result (decisions ergo-infer, closure-try-infer). Parameters keep `Pi` exactly (no auto-dereference). A closure's type is an anonymous struct type with a call method. A closure is linear if it captures any linear value by move; a linear closure may be called once (its call takes `self`). A by-value capture is read-only in the body (T005), unless it is written `var x`: the closure's field is then its own mutable copy, initialized from `x` (which need not be a `var` and is not changed), and changes to it last from one call to the next; such a closure's call takes `&mut self`, so it is called through a `var` binding or a `&mut` (T006 on a `let`: a returned closure is bound with `var`, and a callee that takes one as `comptime F: fn() u32, f: F` writes `var f = f` or takes `f: &mut F`), and `fn |var c| () { c +%= 1 }` in a function whose result is `impl fn() void` returns a stateful closure. A linear `var x` capture makes the closure linear like `x` does (decision closure-var-capture). Closures that capture borrows cannot outlive those borrows. Non-capturing closures coerce to `fn` types.

A function returns a capturing closure with the result type `impl fn(P1, .., Pn) R` (`impl` is a keyword only before a result type's `fn`): its result type is the type of what its body returns (the tail, or the first `return` value), which is checked against `fn(P1, .., Pn) R` as against an expected `fn` type (so a closure literal leaves its types out) and must be callable as exactly that type (T001 otherwise): `fn make_adder(n: i32) impl fn(i32) i32 { fn |n| (x) { x +% n } }`. The caller gets the closure's own type: linear if it captured a linear value, and usable for a closure bound. Every `return` gives the same type (two closure literals are two types, T001). The body is checked before the signature's first use, so the function's own body may call it only after a `return` has set the result (T018). `impl` before a type other than `fn(..) R`, or on a function without a body, is T015 (D-3030).  A fallible function writes `!impl fn(P1, .., Pn) R` or `E!impl fn(P1, .., Pn) R` (`impl` right after the `!` of the whole result type): the error half is as for any `!T` / `E!T`, and the success type is the closure's own, taken from the body's first `Ok(x)` (the tail or a `return`; `Err(..)`, `error.Name` and `?` may come before it), so `let f = make_adder(5)?` gives the closure.  `impl` written as a parameter's type is S001 with a help naming closure bounds (`comptime F: fn(A) R, f: F`).

### 3.4 Type equality and coercion

Structural for tuples, arrays, slices, pointers, function types; nominal for structs, enums, unions. Implicit coercions are limited to: `comptime_int` to any integer type whose range contains the value; `never` to any type; `&[N]T` to `[]T`; `&xs` with `xs` a `std.collections.List(T)` (or an `xs` that is already a `&List(T)` / `&mut List(T)`, passed as `xs` or `&xs`) to `[]T`, and `&mut xs` to `[]mut T`, as `xs.as_slice()` / `xs.as_mut_slice()`, and `&s` with `s` a `std.str.String` to `[]u8`, as `s.as_bytes()` (the slice borrows `xs` as that call's result does, 4.4; only these two containers; decisions coerce-container-slice); the address of a string the compiler knows, `&"lit"`, to `&[]u8` (the address of its slice, so `names.get(k) ?? &""` on a `[_][]u8` reads as it does in Rust); `&mut T` to `&T`, and likewise a mutable view `dyn I` to `dyn &I` (3.5); `T` to `?T`; `Range(T, a, b)` to `T` and to wider ranges; inside a function returning `!T`, an error enum or inferred error set (and an `E!T`) to that function's own inferred error set (5.1); a string the compiler knows (a literal, `@embed_file`) to std's `Str`, its bytes checked as UTF-8 at compile time (T063 otherwise; Phase 11w, D-1821). All other conversions use `as` (only numeric widening, which cannot fail) or explicit functions (`i32.try_from(x)` returns `?i32`).

Four conveniences take their type from context (Phase 11b, D-1610).  `Ok()` is `Ok({})` when the payload type is `void` (the expected type decides; so is `.Done()` for a user variant `Done(void)`; with any other payload `Ok()` stays T002).  An empty array `&[]` where a `[]T` is expected (a parameter, a struct field, an annotated `let`, a return, a `Some(..)` or variant payload) is the empty slice of `T`, with no storage; with no expected type, `[]` is T018.  A non-empty `&[a, b]` where a `[]T` is expected checks its elements against `T`, as `[a, b]` does where a `[2]T` is expected (`let ys: []?u32 = &[Some(1), None]`; also the right operand of `==` against a slice, D-1674).  When an `if`/`else` or the arms of a `match` have no expected type and their values are `&[N]T` and `&[M]T` of one element type `T`, the result is `[]T` (so `if n == 1 { "" } else { "s" }` is a `[]u8`); an array literal with no expected type joins its elements the same way, also inside tuples (`[("a", 1), ("bc", 2)]` is a `[2]([]u8, i32)`, D-3342), and an element of another type is T001 against the type the others share, string literals shown as `[]u8`.  These are the only joins, not a general least upper bound.  In such an array literal an element that names a variant as `.Green` (alone or in a tuple) takes its enum from the other elements: `[(Color.Red, "red"), (.Green, "green")]` (ergo-staticmap).  And a built-in constructor (`Ok(..)`, `Err(..)`, `None`; `Some(x)` already infers `?T` from `x`) that is the first arm of a `match` with no expected type takes its type from the first later arm that has one (an arm's payload is checked on its own, then converted); when every arm is such a constructor, the arms' payloads give the type `E!T`: `T` from an `Ok` arm (one whose payload has a type before a literal, which alone is `i32` / `f64` as in `let`) and `E` from an `Err` arm whose payload is an enum, so `let r = match x { 1 => Ok(2), _ => Err(CE.Z) }` is a `CE!i32` (decisions D-2777); with no `Ok` or no `Err` arm it is T018.

```
fn plural(n: u32) []u8 { if n == 1 { "" } else { "s" } }
fn lines(f: &File) Io!void { f.flush()?; Ok() }
fn none_yet() []u32 { &[] }
```

### 3.5 Interfaces

An interface is a named set of method signatures, associated constants and default methods. Satisfaction is structural: a type satisfies an interface by having the members, with no `impl` declaration and no subtyping between concrete types. Interfaces serve two purposes: constraints on comptime type parameters (static dispatch, monomorphized) and `dyn` views (dynamic dispatch through a function table).

```
const Reader = interface {
    fn read(self: &mut Self, buf: []u8) IoError!usize
}

const Writer = interface {
    const BUFFERED: bool = false                    // associated constant with a default
    fn write(self: &mut Self, buf: []u8) IoError!usize
    fn flush(self: &mut Self) IoError!void

    fn write_all(self: &mut Self, buf: []u8) IoError!void {   // default method
        var rest = buf
        while rest.len > 0 {
            let n = self.write(rest)?
            rest = rest.slice(n, rest.len) ?? return Err(IoError.Short)
        }
        Ok({})
    }
}

const Stream = interface { Reader, Writer }         // embedding: the union of both

fn greet(comptime W: Writer, w: &mut W) IoError!void {   // static: W is any type satisfying Writer
    w.write_all("hi\n")?
    w.flush()
}

fn log_all(w: dyn Writer, lines: [][]u8) IoError!void {  // dynamic: an erased view
    for l in lines { w.write_all(l)? }
    w.flush()
}

var f = File.open(...)?
greet(File, &mut f)?
log_all(&mut f, &lines)?                           // the view `dyn Writer(&mut f)`, made implicitly; borrows f for the call
```

**Members.**

- **Method signatures** name a receiver (`self: Self`, `&Self` or `&mut Self`), parameters and a return type, with `Self` standing for the satisfying type. Interface methods may not take `comptime` parameters.
- **Associated constants** `const NAME: T` require the type to declare a constant of that type; `= value` gives a default.
- **Default methods** have bodies that may use only the interface's own members. They are checked once, at the interface's definition, like a constrained generic body (6.2).
- **Method macros** (D-3060's shape: returns code, first parameter `comptime self: Ast(.Expr)`) are not members: no type declares them and no `dyn` table holds them. `x.m(..)` expands one on every receiver whose type satisfies the interface -- a concrete type without its own `m`, a `&mut T`, a `dyn I`, a constrained `T` -- with `self` the receiver borrowed as `(&mut x)` unless it already is a reference or a `dyn`, so the macro writes `dyn I($self)`. A type's own `m` wins. In phase B `io.Writer` declares `println` / `print` this way, so `w.println("x = {}", x)` works on every writer (decisions D-3062).
- **Embedding** a listed interface adds all of its members. A name declared twice with different signatures is an error at the interface (`C005`).

**Satisfaction.** `T` satisfies `I` when, for every member of `I` (embedded ones included), `T` declares an associated function or constant with that name whose signature is equal after replacing `Self` by `T`, receiver kind included, except that a `&Self` method also satisfies a `&mut Self` member (decisions D-257); members with defaults may be absent. A type's own method always wins over a default. Missing or mismatched members are `C005`, reported where satisfaction is required (the constraint's call site or the `dyn` conversion) with one note per member. Reflection adds `T.satisfies(I): bool` for `comptime if`.

**Declared satisfaction.** `@satisfies(I1, I2, ..)` at the start of a `struct` or `enum` type expression, like `@repr` (ahead of any `pub destructure` and `linear`: `const File = @satisfies(io.Reader, io.Closer) linear struct { .. }`, or in a type function `return @satisfies(Format) struct { .. }`; also, as with `@repr`, before a `const` whose value is directly such a type expression: `@satisfies(I) const S = struct { .. }`) declares that the type satisfies each listed interface and checks it at compile time. It never changes satisfaction, which stays structural: a type without the attribute satisfies the same interfaces, and `T.satisfies(I)`, constraints and `dyn` behave the same. The arguments are comptime expressions evaluated in the type expression's scope once the module's declarations are known, so a type may name itself, a later interface or one in a module that imports its own (so in a type function they may use its comptime parameters: `@satisfies(Sink(T))`), each an interface (`N005` otherwise, as for `T.satisfies`); `Self` and `@This()` do not name the type there. The check runs once per type, after the signatures of its associated functions and constants are known and before any function body is checked; for a type returned by a type function it runs once per instance, when the instance is made. Missing or mismatched members are `C005` at the attribute's argument, with the same notes per member as at a use site, and a declared member must be visible wherever both the type and the interface are (a private method does not satisfy a `pub` interface on a `pub` type). An interface whose members all have defaults is satisfied unless the type declares one of them differently. That one error is the only one: later uses of the type where that interface is required report nothing more, though they still fail and `T.satisfies(I)` stays `false`. Any order of attributes is equivalent (`@repr(c) @satisfies(I) struct`). Elsewhere (on an `fn`, an `interface`, or a `const` whose value is not a `struct` or `enum` type expression), with no argument, or listing an interface twice, the attribute is `T039`. On a `union` type expression it works as on a `struct` (decisions D-339).

```
const Console = @satisfies(Writer) struct {      // C005 here if a member were missing
    fd: i32,
    fn write(self: &mut Self, buf: []u8) IoError!usize { .. }
    fn flush(self: &mut Self) IoError!void { Ok({}) }
}                                                  // write_all comes from the default
```

**Constraints.** `comptime T: I` accepts any type satisfying `I`. Inside the body, `T` has exactly the members of `I` (plus type reflection, 3.2), so the body is type-checked at the definition (6.2). To require several interfaces, declare one that embeds them. Default methods are called like methods on a constrained `T`, through `dyn`, or explicitly as `I.method(x)`; a plain call on a concrete type only sees that type's own methods.

**`dyn I`.** `dyn I(&x)` and `dyn I(&mut x)` convert a reference to a type satisfying `I` into a `dyn I`: a free view type holding the erased reference and a pointer to a static function table. Associated constants are stored in the table and can be read through the view.

- **What it can call.** A view made from `&x` can call only `&Self` methods; one made from `&mut x` can call `&Self` and `&mut Self` methods. Consuming (`self: Self`) methods cannot be called through `dyn` (`C007`).
- **Borrowing.** It is a view (4.4): it borrows `x` for as long as it lives, and it may be returned only under the view rule.
- **Upcasts.** `dyn Reader(s)` with `s: dyn Stream` produces a view of an embedded interface.
- **Implicit views.** A call argument of reference type (`&x`, `&mut x`, or a variable holding a `&T`) passed for a parameter declared `dyn I`, `dyn &I` or `?dyn I` is made into the view `dyn I(&x)` / `dyn I(&mut x)` (`Some(..)` of it for `?dyn I`; decision dyn-arg-views): `log_all(&mut f, &lines)`. `&mut x` fits both; `&x` fits only `dyn &I` (T001 otherwise, with the fix). `T` must satisfy `I` (`C005` at the argument). Nowhere else is a `dyn` created implicitly: a `let`, a `return`, a struct field, `Some(..)` or an array element writes `dyn I(&x)`, a reference to a view is upcast explicitly, and `&&x` is T001 with a help to pass `&x`. There is no overloading, so the rule never competes with another reading of the call: a `comptime T: I` parameter with `x: &T` still takes `&x` as `&T`.

**`linear dyn I`.** `linear dyn I(b)` takes ownership of a `Box(T)` (Phase 5) and erases it. The result is linear: it must be consumed exactly once by calling one of `I`'s `self: Self` methods through it, so an interface used this way must declare at least one (`C007` otherwise). The table's entry for that method unboxes the value, and the compiler never drops it implicitly.

**Errors.** `C005`: a type does not satisfy an interface (at the requiring site, or at its own `@satisfies`), or an interface declares conflicting members. `T039`: a misplaced or malformed `@satisfies`. `C006`: a constrained generic body uses a member its interface does not declare. `C007`: a method that cannot be called through a `dyn`/`linear dyn` (a consuming method on a plain `dyn`, a `&mut` method through a view made from `&x`), or a `linear dyn` of an interface with no consuming method.

### 3.6 Vectors (SIMD)

`Vector(N, T)` is a built-in comptime type constructor, like `Range`: N lanes of `T` operated on together, lowered to LLVM's `<N x T>` and kept in SIMD registers where the target has them (8.3). `T` is an integer type of 8 to 64 bits (`usize` and `isize` included), `f32`, `f64` or `bool`; `N` is a comptime `usize`, a power of two from 2 to 64, and the vector holds at most 512 bits, so no vector is aligned to more than 64 bytes. Any other shape is a type error that names the rule: a `Range` lane type (use its base type), `i128`, a struct or a linear type. Vectors are free, are never views, and are equal by structure (`Vector(4, f32)` is one type everywhere). A `Vector(N, bool)` is a **mask**. The layout is the same on every target: a numeric vector's size and alignment are both `N * T.size`, and a mask is stored bit-packed as `<N x i1>` (as a scalar `bool` is `i1`), with size and alignment `ceil(N / 8)` bytes. Reflection (3.2) reports `T.kind_of` as `TypeKind.Vector`, `T.child` (the lane type) and `T.lanes`; `kind_of.is_numeric()` is false, so a numeric generic such as `math.max` rejects a vector with its usual error. Vectors have no C ABI: they are refused in `extern "c"` signatures, `extern "c" fn` types, `@export` functions and in `@repr(c)` structs and unions (pass `v.to_array()` through a pointer; decisions D-339). There are no vector atomics.

**Making and reading vectors.** `V.splat(x)` repeats one value, `V.from_array(a: [N]T)` and `v.to_array()` convert from and to arrays, and `v[i]` reads a lane. The lane index must be proven to lie in `[0, N)` (`P005`, as for arrays; an index of type `V.Index` is proven, as `xs.Index` is in 5.3), and `v.get(i)` returns `?T` instead. `v[i] = x` replaces one lane of any mutable place: a `var`, a field (`s.v[i] = x`) or a target reached through `&mut` (`(*r)[i] = x`). A lane has no address, so `&v[i]` is an error.

**Operators.** They work lane by lane, and both operands have the same vector type. A scalar operand is written `V.splat(x)` (the exception is the shift amount, below).

| Lanes | Allowed | Not allowed |
| --- | --- | --- |
| integers | `+%` `-%` `*%`, `&` `\|` `^` `~`, comparisons; `<<` / `>>` by a scalar amount proven to lie in `[0, T.BITS)` (`P004`, as in 5.2); `/` and `%` by a comptime-constant divisor vector with no zero lane and, for signed lanes, no `-1` lane | `+ - *` and unary `-` are `P001`: no range analysis runs on lanes, so they cannot be proven safe (5.2). The help names `+%`, `saturating_add` and `checked_add` (for `-v`: `V.splat(0) -% v`). Any other `/ %` is `P002`, whose help names `checked_div` / `checked_rem` |
| floats | `+ - * /`, unary `-`, comparisons (IEEE 754, as for scalars) | `%`, as for scalar floats |
| masks | `&` `\|` `^` `~`, `==` `!=` | ordering comparisons; `not`, `and` and `or` are type errors whose help names `~`, `&` and `\|` |

Comparisons return a mask, so `a == b` has type `Vector(N, bool)`. A mask used as a condition (`if a == b`, `while m`) is a type error whose help names `.all()` and `.any()`. `for x in v` and `match v` are type errors whose help names `v.to_array()` and `comptime for`.

**Methods** (all of them also run at compile time):

- **Checked and saturating arithmetic.** `checked_add`, `checked_sub` and `checked_mul` return `?V`: `None` when any lane overflows. They lower to the vector forms of LLVM's `*.with.overflow` intrinsics, with the per-lane flags combined by `llvm.vector.reduce.or`. `saturating_add` and `saturating_sub` lower to `llvm.[su]{add,sub}.sat`, and `saturating_mul` widens the lanes, multiplies and clamps. `checked_div` and `checked_rem` return `None` when a lane divides by zero or computes `MIN / -1`. `shl_wrapping` and `shr_wrapping` take a vector of shift amounts and mask each one, as the scalar versions do.
- **Lifted from std.math.** These apply lane by lane. Integer lanes have `min`, `max`, `clamp`, `count_ones`, `leading_zeros`, `trailing_zeros`, `byte_swap` and `reverse_bits`; the three counts return `Vector(N, T)`, because a lane cannot be a `Range`. Float lanes have the exact float operations of `std.math.float`: `sqrt`, `floor`, `ceil`, `trunc`, `round`, `round_even`, `abs`, `copysign`, `minimum`, `maximum` and `fma`. The libm functions (`sin`, `exp`, and the rest) are not lifted. These are methods (`v.sqrt()`), unlike std.math's free functions (`float.sqrt(x)`, decisions D-271), so they need no import.
- **Masks.** `m.select(a, b)` takes each lane from `a` where the mask is set and from `b` elsewhere. `m.all()` and `m.any()` test the lanes, `m.count()` counts the set lanes and returns `Range(u32, 0, N + 1)`, like `math.count_ones`, and `m.to_bits()` returns the mask as the smallest unsigned integer of at least N bits.
- **Rearranging lanes.** `a.shuffle(b, comptime idx: [M]u32)` returns a `Vector(M, T)`, where M follows the same shape rule. An index below N picks a lane of `a`, and an index from N to 2N - 1 picks a lane of `b`. An index out of range, or one not known at compile time, is a compile error, and no lane is ever left undefined. `a.swizzle(comptime idx)` is the one-operand form.
- **Reductions.** For integers: `reduce_add_wrapping`, `reduce_mul_wrapping`, `reduce_min` and `reduce_max`. For floats: `reduce_add` and `reduce_mul`, which add or multiply in lane order with no reassociation, so the result is deterministic, and `reduce_minimum` and `reduce_maximum`, which follow IEEE 754-2019 as `float.minimum` does. For integers and masks: `reduce_and`, `reduce_or` and `reduce_xor`. They lower to `llvm.vector.reduce.*`.
- **Conversions.** `v as Vector(N, U)` widens each lane under the scalar `as` rules (lossless only). `v.truncate(U)` wraps each lane. `v.bit_cast(W)` reinterprets the bits as a type `W` of the same size that is an integer, a float or a numeric vector with no `Range` lanes, so every bit pattern is valid (unlike the unsafe `@bit_cast`, 7.1). `Vector(N, U).try_from(v)` returns `?Vector(N, U)` and is `None` when any lane does not convert as the scalar `U.try_from` would (out of range, or not exactly representable; a NaN lane converts only to a float lane).

**Memory.** `V.load(xs: []T, at: usize)` returns `?V`: `None` unless `at + N <= xs.len`, a test that cannot overflow. `v.store(xs: []mut T, at: usize)` returns `bool`; `false` means it wrote nothing. Both use the element alignment, so no alignment is ever assumed. Inside `unsafe`, `V.load_unchecked` and `v.store_unchecked` skip the test (7.1).

**Comptime.** Every vector operation evaluates at compile time, lane by lane, using the scalar rules: an `f32` lane is rounded as an `f32`, and the float functions are exact (decisions D-270). A `const` vector is therefore identical to the same computation at run time, at every optimization level and on every target, except for the payload and sign of a NaN, which D-270 leaves unspecified. The only run-time-only operation is CPU feature detection, `std.arch.cpu_has` (`C008` at compile time). Calling a `@target_features` function at compile time needs no `unsafe`; turning one into a fn value does, because the value can reach run-time code.

**Target-specific code.** `std.target` describes the build target at compile time. `target.arch` and `target.os` are the soft built-in enums `TargetArch { X86_64, Aarch64, Wasm32 }` and `TargetOs { Linux, Macos, Windows, Wasi }` (there are no `@target_arch()` / `@target_os()` builtins: std.target is the one query, with `is_linux()`, `is_macos()`, `is_windows()`, `is_wasi()`, `is_wasm32()`, `is_static()` and `macos_min`, decisions D-385, D-447, D-1940); like every enum they have no `==` (decisions D-078) and are tested with `match`, which folds at compile time. `target.cpu` is the CPU name, and `target.has_feature(comptime name)` tests a feature, counting implied ones (`avx2` implies `avx`, `sse4.2`, `ssse3`, ...). A feature name that no supported architecture knows is a compile error. A name that only another architecture knows is not: `has_feature` is `false` for it and `std.arch.cpu_has(comptime name)` is the constant `false`. The target CPU and its features come from `--target`, `--cpu NAME` and `--target-features +a,-b` (8.3). They are resolved once, before checking starts, so the type checker, the comptime interpreter and LLVM always agree. `--target` also accepts the aliases `aarch64-linux`, `x86_64-linux` (the static `-llvm` Linux triples), `aarch64-macos` and `wasm32-wasi`, expanded before anything else sees the name (D-2271). Cross-compilation targets and runtimes are managed with `charmi target list [--json]`, `charmi target add TARGET` and `charmi target remove TARGET`; building with `--target` automatically installs missing LLVM-libc or WASI SDK runtimes unless `CHARMI_NO_AUTO_TARGET=1` is set (which fails with `D028` naming `charmi target add`). A cross link with no `$CC` uses `zig cc -target ...` when zig is on PATH, and `run` / `test` / `fuzz` / `bench` with `--target` run another architecture's Linux program under `[targets."TRIPLE"].runner` if set or `qemu-<arch>` (D-2272). An unknown `--target` is `D028` (exit 2) with the nearest spelling and the known aliases in its help; `fuzz` or `bench` for a target the host cannot run (no `qemu-<arch>` and no manifest `runner`) is `D028` too; `--no-static` on a cross Linux build is allowed with a note that dynamic linking needs a host sysroot (D-2430).

`std.arch.x86` and `std.arch.aarch64` declare target intrinsics such as `pshufb` and `crc32c` for x86-64, and `tbl1` and `crc32` for AArch64. Each declaration names the features it needs with `@target_features`, and calling it from code compiled without those features is a compile error. On a function with a body, generic or not, `@target_features("avx2")` compiles that function with extra features (LLVM's `"target-features"` attribute); it is not allowed on `extern` functions, other `@intrinsic` declarations, closures (a closure written in such a function is compiled without its features) or `main` (the start-up calls it without a check). A generic function instantiated from such a body gets its own instance with the same features, so the AVX2 `sum_lanes(8, ..)` below uses AVX2 even at `-O0`. Running an instruction the CPU lacks faults, so calling a `@target_features` function from code without the features requires `unsafe`, after a run-time check with `cpu_has`. Turning one into a fn value requires `unsafe` too, even in a function with the same features, and a call through that value is then an ordinary call; so does making a `dyn` view of a type with such a method, which puts the method in the view's function table. Code under `comptime if target.has_feature(..)` needs no check, because the whole build already assumes the feature. A `@target_features` function that names another architecture's feature is type-checked but not emitted. An `if` whose condition is such a constant-`false` `cpu_has` emits only its `else` side, and a call to that function anywhere else is the missing-feature error, so the example below builds, and gives the same answer, for both architectures. Referring to an intrinsic of another architecture is an error only in a `comptime if` branch that is taken.

```
import std.target
import std.arch

/// The wrapping sum of `xs`, N lanes at a time.
fn sum_lanes(comptime N: usize, xs: []i32) i32 {
    const V = Vector(N, i32)
    var acc = V.splat(0)
    var at: usize = 0
    loop {
        let v = V.load(xs, at) ?? break
        acc = acc +% v
        at = at +% N
    }
    var total = acc.reduce_add_wrapping()
    while at < xs.len {
        total = total +% xs[at]          // `at < xs.len` proves the index (5.3)
        at = at +% 1
    }
    total
}

@target_features("avx2")
fn sum_avx2(xs: []i32) i32 { sum_lanes(8, xs) }

pub fn sum(xs: []i32) i32 {
    comptime if target.has_feature("avx2") { return sum_lanes(8, xs) }
    if arch.cpu_has("avx2") {
        // SAFETY: the CPU reported AVX2, so every instruction of sum_avx2 exists
        return unsafe { sum_avx2(xs) }
    }
    sum_lanes(4, xs)
}

fn count_byte(xs: []u8, b: u8) usize {
    const V = Vector(16, u8)
    let needle = V.splat(b)
    var n: usize = 0
    var at: usize = 0
    loop {
        let v = V.load(xs, at) ?? break
        n = n +% ((v == needle).count() as usize)   // a mask, counted
        at = at +% 16
    }
    while at < xs.len {
        if xs[at] == b { n = n +% 1 }
        at = at +% 1
    }
    n
}
```

**Optimizer hints** (`std.hint`). `hint.likely(c)` and `hint.unlikely(c)` return `c` and mark how the branch usually goes (`llvm.expect`). `hint.prefetch(comptime T: type, xs: []T, at: usize, comptime write: bool, comptime locality: Range(u32, 0, 4))` says that element `at` of `xs` will be used soon; it is safe, and `at` may lie past the end, because a prefetch never faults. Two hints are `unsafe`, because a wrong one is undefined behavior: `hint.assume(c)` (`llvm.assume`) and `hint.unreachable()`, which returns `never` and lowers to LLVM's `unreachable`. When either is evaluated at compile time, a false assumption or a reached `unreachable` is `C009`.

## 4. Linearity and borrowing

The compiler never inserts destruction. A linear value must, on every control-flow path, be **consumed** exactly once. Free values behave like Rust `Copy` types.

### 4.1 What counts as consuming a linear value

1. Passing it by value to a function or method parameter.
2. Returning it, or yielding it as a block's or `break`'s value.
3. Moving it into a struct, enum, array, tuple, or closure capture (the containing value then carries the obligation).
4. Destructuring it with a `let` or `match` pattern (or an `if e is PAT` / `while e is PAT` test or a `let PAT = e else` that binds) that binds or consumes every linear field. Destructuring a linear type is only allowed **inside the module that defines it** (or where it is `pub destructure`). This is how destructors are written.
5. Assigning it to a `var` place whose previous value has been consumed (moved-out).

### 4.2 Errors

| Code | Rule |
| --- | --- |
| `L001` | Linear value not consumed on some path (report the path: the line where it goes out of scope). |
| `L002` | Linear value used after being consumed. |
| `L003` | Branches disagree: consumed in one arm of `if`/`match`, not in another. |
| `L004` | Loop consumes a value defined outside the loop without re-initializing it before the next iteration. |
| `L005` | Assignment would overwrite an unconsumed linear value. |
| `L006` | Linear value discarded with `_` or as an expression statement result. |
| `L007` | Destructuring a linear type outside its defining module. |
| `L008` | Consumed while borrowed. |
| `L009` | Linear value captured by a non-linear closure, or a linear closure called twice. |
| `L010` | `defer` block mentions a linear value (name it in a call instead: `defer x.deinit()`, 4.6). |
| `L012` | `defer <call>` or `errdefer` names values of which some are consumed before an exit and some are not, or one in part (4.6). |

### 4.3 Checking algorithm

Run on the mid-level IR (section 8), after monomorphization. For each function, each linear local has an abstract state per program point: `Live`, `Moved`, `PartiallyMoved(fields)`, or `Uninit`. Forward dataflow over the CFG; join of differing states at a merge point is an error (`L003`) unless one side is `never` (unreachable). At every `return` and at function end, all linear locals must be `Moved`/`Uninit` except the returned one. Fields: moving out of `s.f` leaves `s` `PartiallyMoved`; a partially moved struct may only be destructured or have the field re-assigned.

### 4.4 Borrows

- `&x` creates a shared borrow; `&mut x` an exclusive borrow. Borrowing never consumes.
- Lexical-plus-liveness rule (simplified NLL): a borrow is live from creation until its last use. While a shared borrow is live, `x` cannot be moved or mutably borrowed. While a mutable borrow is live, `x` cannot be used at all.
- **Two-phase call borrows** (decisions D-048, D-2630): a `&mut` argument of a call (the receiver `v.push(..)`, an explicit `&mut x`, or a `&mut` place passed on, `f(p.s, ..)`) is evaluated in its left-to-right position but is only *reserved* until the call: nothing goes through it yet, so the later arguments may read and change the place (`v.push(v.len())`, `f(x.s, x.s.n)`, `f(ck, g(ck).x)`).  The call activates all its argument borrows at once, as fresh `&mut`s: one still conflicts with any other borrow of the place that is live at the call, including another argument (`f(&mut s, &mut s)` and `f(x.s, &mut x.s.n)` are `B001`, `f(&mut s, &s.n)` is `B002`), and moving the place while it is reserved is `L008`/`B002`.  A borrow from before the call that is no longer used after it does not conflict (`let p = &s; f(&mut s, p.k)`, D-2633).  A later argument may even change the reserved place through its own `&mut`, which ends before the call: `f2(&mut s, g(&mut s))` compiles and `f2` sees `g`'s change (Rust rejects this; a `g` whose result still borrows `s` is `B001`).  Calls of `fn` values, intrinsics and the operands of literals and `dyn` views keep the plain rule (their borrows are taken when evaluated).
- References cannot be stored in structs that outlive the function, **except** through explicit lifetime parameters, which v1 does not have. Instead, v1 allows references inside structs only as comptime-marked view types: `struct` with a `&T` field is a **view type** that cannot be returned from a function unless every reference field was derived from a parameter. Its borrows may come from several reference parameters, as a tuple's may: the call then keeps every such argument borrowed while the result lives (`Phase.init(&mut diags, &mut names)`; one lifetime shared by all of them, as Rust's `fn init<'a>(d: &'a mut D, n: &'a mut N) -> Phase<'a>`; decisions view-many-params, lifting D-099's single-parameter rule). This covers iterators, slices-of-buffers and a phase's view of arenas its caller owns.
- A value never holds a reference into itself: storing a borrow of memory behind `*p` into the value behind the same `*p` (`self.data = self.path[0..2]`) is `B003`, since the value's owner may move it (decisions D-1960).  Conversely, a method's result that is only read out of `*self` (a slice of the view an iterator holds: `fn next(self: &mut Self) ?[]u8 { .. self.s.slice(a, b) .. }`) borrows what `*self` views, not `self`: the summary below records, per reference parameter, whether the result may point into the referent's own memory (a reborrow `&self.buf`, a slice of an array or a `List` the value owns, a made-up reference) or only at what the referent holds, so pieces an iterator yields outlive the loop and the iterator (decisions iter-next-view-loans).
- **Calls borrow their arguments for the call only, unless the callee keeps them** (decisions D-1720).  The compiler summarises every function body: for each parameter, whether a reference passed through it may be part of the result, or may be kept beyond the call (stored in memory reached through a parameter, a static or an untracked pointer, or handed to an extern function or a thread).  At a call, an argument whose parameter is in neither set stays borrowed only while the call runs, whatever the parameter and receiver types are; otherwise the call keeps the type-based rule (a `&mut` argument may receive any argument whose type fits in it; the result may borrow from any argument whose type it can point to).  Calls through `dyn` values, `fn` values and extern functions use the type-based rule, except for the arguments an interface member or a `fn` type promises `@noescape` (below) (so a function that passes its parameter to one keeps it).  Recursive functions, directly or mutually, are summarised together: their summaries are the smallest that cover every body of the cycle.  When a call that keeps an argument causes a borrow error, a note names the callee and the line of its body that stores the argument or passes it on.  The summary does not look inside containers or unsafe code: a parameter whose value is written through a raw pointer (as `List.push` does, even into a local list) or turned into one counts as kept and returned.  A result the body makes up from an integer or a raw pointer (`mem.from_raw_parts` of a handle the receiver keeps as an address, as `sqlite.Stmt.column_text` does) borrows every reference argument, also one whose type cannot point to it, as Rust's elision ties `fn f(&self) -> &[u8]` to `self`: `st.column_text(0)` borrows `st`, so returning it while `st` is a local is `B004`. When the body stores a parameter's loans behind another parameter inside a value whose type does not name them (a `JoinHandle` holds every loan of its fiber), the summary records which parameter receives them, and at a call that argument's value holds the first argument's loans whatever their types (decisions D-2853): `spawn_into(&s, &mut q, &mut x)` that queues a handle of a fiber writing `*x` into `q` keeps `x` borrowed as long as `q` holds it. Example: with `fn skip(self: &mut Self, chars: []u8) void` on a struct holding `src: []u8`, where `skip` only reads `chars`, `lx.skip(seps.as_slice()); seps.push(b';')?` is fine: the loan on `seps` ends with the call.
- **Boundary annotations: `@noescape` / `@escapes`** (decisions D-1721).  Inference is the common case and needs no
  syntax; an annotation goes where no body is visible, or pins a function's summary for its callers.  Written before
  the parameter's name: `fn put(self: &mut Self, @noescape bytes: []u8) void`.
  - On an **interface member** (`@noescape` only): a promise that no implementation keeps the argument beyond the call
    or returns it.  A call through a `dyn` view then borrows that argument for the call only (without it, a `dyn` call
    keeps every fitting argument, and a borrow error it causes carries a note suggesting the promise).  Every
    implementation, default methods included, is checked against it: every type that declares `@satisfies(Sink)` and
    every type made into a `dyn` view of it somewhere in the program: `B005` "`Keeper.put` implements `Sink.put`, which
    promises `@noescape bytes`, but keeps it beyond the call", at the line that stores the argument.
  - On a **function's** parameter: `@noescape` is a checked promise (`B005` if the body may keep or return the
    argument), so a later edit of the body cannot silently tie callers' arguments; `@escapes` reserves the right to
    keep it: callers use the type-based rule for that argument whatever the body does now.
  - `T060`: an unknown parameter attribute, both or a repeated one on one parameter, one on a `comptime` parameter, on
    an extern function (`@escapes`, and `@noescape` on a parameter that is not a pointer), on a closure's or a test's parameter (closures are always
    inferred), or on a function parameter whose type holds no reference ("`@noescape` applies to parameters that can
    hold a reference; `n: u32` holds none"; a generic parameter `x: T` is exempt in instances where `T` holds none, as is a method's parameter in a struct a type constructor made (`Counter(u32)`),
    and an interface member's parameter whose type depends on `Self`), and on a C function pointer type.
  - On an **extern function's** pointer parameter (decisions D-1722): `fn write(fd: i32, @noescape buf: *u8, n: usize)
    isize` is a trusted promise that the C function does not keep the pointer after it returns.  Nothing checks it (the
    body is C), like `unsafe`; without it a call keeps every pointer argument (do not write it on a function that stores the pointer, like `putenv`).  A safe function that reads `buf.ptr`
    and passes it only to such a parameter, or copies bytes through it (`mem.copy` and `mem.set` of a type with no
    reference), keeps nothing, so `@noescape` on its own parameter holds.
  - On a **`fn` type's** parameter, before its type: `fn(&mut Tally, @noescape []u8) void`.  A call through a value of
    that type borrows the promised argument for the call only.  The promise is part of the type: a function named
    directly (`count`) or a closure without captures coerces to it and its body is checked against the promise
    (`B005` "`keep` is used as `fn(&mut Tally, @noescape []u8) void`, which promises `@noescape bytes`, but keeps it
    beyond the call"); a promised value coerces to the same type without the promise, but a `fn` value without it does
    not gain one (`T001`: nothing shows that its function keeps the argument for the call only).  `@escapes` there is
    accepted and changes nothing (it is what a call through a `fn` value assumes).

  ```
  const Sink = interface {
      fn put(self: &mut Self, @noescape bytes: []u8) void
  }
  fn drain(out: dyn Sink, stage: &mut List(u8)) void {
      out.put(stage.as_slice())
      stage.clear()          // fine: `put` promises not to keep `bytes`
  }
  ```
- **Constant borrows are static** (decision const-ref-promotion): a shared borrow of a constant expression -- a literal, a constant, or a tuple, array, struct literal or enum case of those -- is the address of one read-only static that lives as long as the program, so it may be returned or stored: `fn name(k: usize) &[]u8 { TAB.get(k) ?? &"" }`, `fn five() &i64 { &5 }`.  `&mut 5`, a computed value (`&(n + 1)`, `&f()`), a linear type and a type with interior mutability stay temporaries (`B004` when returned).  A constant of a type updated through shared references (`metrics.Counter`, a struct, array or option holding one) is `T074` (decision const-interior-mut): every use borrows its one read-only static, so make the value at run time and pass `&g`.
- Error codes `B001` (use while mutably borrowed), `B002` (move while borrowed), `B003` (borrow outlives value), `B004` (returned reference not derived from parameter), `B005` (a body breaks a `@noescape` promise), `T060` (a misplaced `@noescape` / `@escapes`).

### 4.5 Free type rules

Free values may be copied, ignored, and overwritten. Copying is bitwise. A struct with only free fields is free unless declared `linear`, which lets library authors force handling of plain-data tokens (for example `linear struct { id: u32 }` for an unanswered request ID).

### 4.6 defer

`defer <call>` (one call or method call) runs its call at **every exit** of its scope that comes after it: the normal end of the enclosing block, `return`, `break`, `continue`, a `?` or `try` that propagates, and `x ?? return ..`. The scope is the enclosing block, so a `defer` in a loop body runs at the end of each iteration and at each `continue`. The linear values the call moves (a `self: Self` receiver, a by-value argument) are its *named* values. At each exit, if they are all still live, the call consumes them; if they were all consumed already (returned, moved into a struct or a hand-back error, consumed by an explicit call), the call is skipped there (*disarmed*). A mix, or a named value consumed in part, is `L012`. So one `defer` right after creating a value releases it on every path where it is not handed on:

```
import std.collections.List
import std.mem.Allocator

fn read_config(fs: &Fs, path: []u8, alloc: Allocator) !List(u8) {
    var f = File.open(fs, path)?
    errdefer f.close()             // runs at the `?` below (`close()` can fail: T076 for `defer`)
    var out = List(u8).init(alloc)
    defer out.deinit()             // runs at the `?`s; skipped at `Ok(out)`: `out` is returned
    _ = f.read_to_end(&mut out)?
    f.close()?                     // the success path sees `close()`'s error
    Ok(out)
}

fn locked_sum(m: &Mutex(List(u32))) u32 {
    let g = m.lock()
    defer g.unlock()               // the result is computed first, then the lock is released
    sum(g.get().as_slice())
}
```

A value that is consumed on some paths into a join point and not on others is still `L003` there: a `defer` adds no run-time flag. Assigning a new value to a `var` a `defer` names while the old one is live is `L005`, whose help names the deferred call to write first; once the old value is consumed, the new one is live and the `defer` releases it. A hand-written copy of the deferred call (`out.deinit()` next to `defer out.deinit()`) is legal and only disarms the `defer`; the `L003` and `L002` it can cause say to delete it, and when nothing but other such releases and a plain tail (`Ok()`, `Ok(x)`, `x`, or a `return` of one) comes between it and the exit, it is dead and warns `W010` (a release followed by other code, such as a reassignment or a long-running section, is kept quietly). A `defer` whose value is handed off before every exit (returned, wrapped, moved) never runs and warns `W011`, with a label at each hand-off: delete it. Safe code cannot panic (5), so there is no unwinding exit to miss; a process that ends early (a trap in `unsafe` code, `process.exit`) runs no deferred call, like any other code after it. A value declared outside a loop and named by a `defer` inside it would be consumed by the first iteration (`L004`). The call is checked where it is written; it cannot leave its scope itself (`?`, `return`, `break` or `continue` in it is `T024`), and its result is discarded: a linear result is `L006`, and an `E!T` is `T076` (also an unused `E!T` statement or tail of a `defer { .. }` block), since the error would vanish while the scope is left.  A cleanup that can fail (`File.close`, a buffered writer's `flush`) is written `errdefer f.close()` for the error exits plus `f.close()?` on the success path (which disarms it for a linear `f`); `defer _ = f.close()` drops the error on purpose (the only assignment `defer` takes; inside a `defer { .. }` block, `_ = g()`).  An `errdefer`'s `E!T` is dropped quietly: it runs while an error is already leaving, and a second error has nowhere to go (Zig forbids an error union in `defer` the same way; Rust's `Drop` cannot report one at all). Only linear values are named: a deferred call on a free value runs at every exit, also where the value was returned.

`defer let x = e` and `defer var x = e` (optionally typed, `defer let x: T = e`) bind one name as `let` / `var` do and then defer `x.m()`, where `m` is the release method of `x`'s type: the method marked `@release`, else `deinit`. The statement is exactly the binding followed by `defer x.m()`, so every rule above applies (disarmed where `x` was handed on or released by hand, `L003`, `L004`, `L005`, `W011`); `errdefer let x = e` is the binding followed by `errdefer x.m()`. `@release` goes on one `fn name(self: Self)` method of a struct or enum. A pattern, a `let .. else`, `_`, or a type with neither method is `T075` (decisions D-defer-let):

```
fn load(a: Allocator, fs: &Fs, path: []u8) !usize {
    defer let text = fs.read_to_string(a, path)?   // released at every exit below
    defer var words = List([]u8).init(a)
    for w in text.split(" ") { words.push(w)? }
    Ok(words.len())
}
```

`defer { ... }` runs its block at every exit the same way. A block may only mention free values (`L010`): a block can do anything with a linear value, so no per-exit rule fits it. Use it for code on free values, such as logging or unlocking through a raw handle.

`errdefer <call>` (one call, not a block) runs its call only at the **error exits** of its scope that come after it: a `?` or `try` that propagates, a `return Err(..)` (also `x ?? return Err(e)`), and `return None` in a `?T` function. The normal end of the scope, `break`, `continue`, and a `return` of any other value skip it; it is allowed only in a function returning `E!T`, `!T` or `?T`. It names values and is disarmed exactly as a `defer <call>` is. Since a `defer <call>` is disarmed where its value is handed on, `errdefer` is needed only for cleanup that must not run on success (rolling back a partial write, say).

Defers (both forms) and errdefers run together, innermost scope first and in reverse order of declaration.

### 4.7 Linearity and errors

A function that returns early with an error while holding linear values must consume them first, return them inside the error type, or release them with a `defer` (or an `errdefer`, 4.6). The `?` operator is checked like a `return`. Idiom:

```
fn send_all(sock: Socket, data: []u8) (IoError, Socket)!Socket {
    match sock.write(data) {
        Ok(s) => Ok(s),
        Err((e, s)) => Err((e, s)),   // hand the socket back to the caller
    }
}
```

### 4.8 Leaks

Leaking is permitted only through `unsafe { std.mem.leak(T, x) }`. Shared ownership of an immutable value is `std.sync.Shared(T)` (counted handles, each linear and released by its own `deinit()`; the last one destroys the value, D-1791); otherwise it uses arenas or indices. So in safe code, every linear value is destroyed by an explicit call. A cycle of counted handles through interior mutability (a `Shared(Mutex(T))` whose value holds a handle to itself, an `Rx` sent into its own channel) is the one way safe code loses a value, which `--leak-check` reports; so a counted handle (`Shared`, `Tx`, `Rx`) cannot hold a value whose loss is unsound, a scoped thread's handle (C011 at the type, and erasing one into a `linear dyn` is C011 too; D-3475). A std owner may destroy a disposable value it was given (a free value, or a linear type that declares `deinit(self: Self) void` and `pub const DISPOSABLE = true`, std.mem.Deinit) by calling that deinit. This is consumption by the callee (4.1 rule 1), never compiler-inserted destruction. Ending the process (5.6) is the only exception.

## 5. No panics in safe code

Safe code cannot panic, trap, or invoke undefined behavior. Every operation that could fail at runtime either returns a value describing the failure or requires a static proof. There is no unwinding; there is no `unwrap`, `assert`, or `panic` callable from safe code.

### 5.1 Errors

- Error types are ordinary enums. `E!T` is `Result(T, E)`.
- `!T` in a return type asks the compiler to infer `E` as the union of all error enums the body can propagate (Zig-style error sets). Inferred error sets are flattened tagged enums generated by the compiler, named `fnname.Error`; each variant keeps the `///` doc of the source variant it came from. A copyable set that one of its source enums `E` covers (every variant of the set is a variant of `E` with the same payload: the set was inferred from `E` alone, or from `E` and parts of it) has `E`'s methods taking `self` or `&Self`, called on the set's value converted to `E` by variant name, and `E`'s `{}` form: `fn load(env: &Env) !usize { File.open(..)? .. }` gives a `load.Error` with `e.kind()`, `e.is(.NotFound)` and `{}` of `IoError`. A set mixing enums has none of them (`N004`, whose help names the enum and suggests declaring `E!T`); a `&mut self` method of `E` never applies (decision inferred-set-source-methods). A closure's result may be `!T` too (D-1832): its set is inferred from the closure's body, named `@type_of(f).Error` (in messages `{closure@file:line:col}.Error`). Where the closure is checked against an expected `fn(..) E!T`, every error it infers must be a variant of `E` with the same payload, or a variant of exactly one enum `Q` that a variant of `E` lifts with `@from` (it becomes `E.V(Q.name(..))`, as `?` would make it); T001 names the others, and the closure is then a `fn(..) E!T` value. `!T` anywhere else (a `let` annotation, a `fn(..)` type, a field) is T015.
- `expr?` propagates `Err` to the caller, converting via an inferred-set widening or a `@from` lift (below). `try expr` is an alias.
- **`for try x in it`** iterates an iterator whose `next(self: &mut Self)` returns `E!?X` (`std.fs.Dir`): each step is `try it.next()`, so an `Err` leaves the function exactly as `?` does (inferred-set widening or `@from` lift; `defer` and `errdefer` run), `Ok(None)` ends the loop, and `x` binds the `X`. `try` is required: a plain `for` over such an iterator is `T001` (help: `for try`, or a `while it.next()? is Some(x)` loop to handle the error inside the loop), and `for try` over what cannot fail (a range, array, slice, `List`, a `?X` iterator, a drain) is `T001` (help: remove `try`). A linear iterator is iterated as `&mut it`, which leaves it usable after the loop (D-244); `comptime for` takes no `try` (decision for-try).
- **Error lifting (`@from`).** A variant of an error enum marked `@from` is made from another error type: `@from Io(IoError)` lifts an `IoError` into `Io(e)`; `@from(AllocError) OutOfMemory` lifts an `AllocError` into the payload-free `OutOfMemory` (the source value is dropped, so it must be a free type: a linear source on a payload-free variant is `T055`); `@from(AllocError, ParseError) Internal` lists several sources. The attribute goes before the variant; bare `@from` takes the payload type as the source, and `@from(T)` on a variant with a payload requires that payload to be `T` (`T055` otherwise). In a function (or closure) returning `E!U` for a named enum `E`, `e?` on an `E2!T` whose `E2` a variant of `E` lifts returns `Err(E.V(x))`, and an `Err(e)` whose expected type is `E!T` (`return Err(e)`, a tail or arm value, an annotated `let`) builds `Err(E.V(e))`. Nowhere else: an `E2` value is not an `E` (`let c: E = e2` and an `E2` argument for an `E` parameter stay `T001`), but a whole `E2!T` result coerces to an expected `E!T` with the same `T` (a tail `read(n)`, `return r`, an arm, an argument: decisions D-2770). Exactly one variant of an enum may lift a given source type (`T054`, at the second marker). Lifting is one step (`A` into `B` and `B` into `C` do not lift `A` into `C`) unless the outer enum names it: a source `Q` on a variant whose payload enum `P` has its own `@from(Q)` variant `W` builds `V(P.W(q))` (`@from(ProtoError, AllocError) Proto(ProtoError)`, decisions D-2773); an inferred error set (`!T`) widens every error enum by variant name, except that an enum `Q` that exactly one other of its sources lifts with a one-step `@from(Q)` variant is not added: a `Q` error enters the set through that variant (`ProtoError` with `@from Wire(wire.Error)` and `wire.Error` in one `!T` give `ProtoError`'s variants, `Wire(wire.Error)` among them, and no `T030` between the two `Truncated`s; a `Q` variant with the same name and payload as one of the set's is still that member; decisions D-3312). A hand-back error `(E2, T)!R` is not `E2` and is never itself a `@from` source; but where the function's error type is not the tuple, `?` on one whose handed-back parts are all free drops them and propagates `E2` by the rules above (same type, inferred-set widening, `@from` lift): `tx.send(v)?` with a free `v` (decisions question-lift).  When a handed-back part is linear, `?` is `L006` in a named or an inferred error type alike (the handed-back value would be dropped); take it back with `match`, `or_dispose()` or `or_else_back(f)`. Without a marker, `?` with an unrelated error is `T001`, whose help names the `@from` to add. The generated code is the `match` the user would write, so `errdefer`, `defer` and the linearity rules see an ordinary error return; a linear source moves into the variant.
- **`?` on an option (`@from(None)`).** `None` may be listed as a source: `@from(None) Missing` or `@from(AllocError, None) Internal`. Then `x?` on a `?T` in a function (or closure) returning `E!U` gives the `T` of `Some`, and on `None` returns `Err(E.V)`: `xs.get(i)?`, `u32.try_from(n)?` and `ast.node(id)?` need no `?? return Err(..)`. The variant must be payload-free (`None` carries no value: `T055` otherwise), and at most one variant of an enum lifts `None` (`T054`). In a function returning `?U`, `?` on a `?T` returns `None` as before. Without a marker (or in a function with an inferred set `!U`, which has no variant to mark) `?` on an option is `T001`, whose help names the marker or `?? return Err(..)`. Mark `None` where an absent value is always the same failure (an id lookup whose absence is a bug); where absence means different things at different call sites, keep `?? return Err(.Specific)`.
- **Variant constructors as functions.** A variant with a payload named without arguments, where it is not called, is a non-capturing function from its payload to the enum: `r.map_err(ConnError.Proto)?`, `let wrap: fn(u32) E = E.Wrapped`. `E.V` needs no expected type; `.V`, `Some`, `Ok` and `Err` need an expected function type `fn(P) R` to name their enum (`let f: fn(u32) ?u32 = Some`; without one, `T018`); where a `fn(P) ?E` is expected, `.V` and `E.V` return `Some(E.V(p))`. A variant with several payload values `Rect(u32, u32)` is `fn(u32, u32) E`, or `fn((u32, u32)) E` where that is expected (decisions D-2771). Where a non-function value is expected, `E.V` alone is still `T002` (payload missing); as a statement it is the warning `W008` (decisions D-2774). A payload-free variant is always a value.
- `opt ?? alt` unwraps an `Option`. With `opt: ?T` it is the payload when `opt` is `Some`; only otherwise is `alt` evaluated, and `alt` must be a `T`, a `?T` (the result is then a `?T`, so `a ?? b ?? c` chains), or diverge (`?? return Err(e)`, `?? break`, `?? continue`). Because `alt` is evaluated lazily it never creates a linear value that would have to be dropped, which is why there is no eager `unwrap_or(v)`; `opt` is moved if `T` is linear. With `opt: &?T` (`&mut ?T`; nested references are followed) `??` matches through the reference as `match opt` does (D-069): the result is a `&T` (`&mut T` when every level is `&mut`) borrowing the payload, nothing is moved (a linear payload too), and `alt` must be a `&T`, a `?&T` (chains) or diverge: `let name = &user.name ?? return`; `*r ?? alt` copies a copyable option out instead (an `alt` of the value type `T` is `T001` with that help). `??` applies to options and references to them only: on `E!T` it is a type error, since it would discard the error (errors may carry linear payloads, 4.7). `??` is a single token, so applying `?` twice is written `(x?)?`.
- **Conversions between `?T` and `E!T`** (D-1771). `o.ok_or(e)` on `?T` is `Ok(x)` for `Some(x)` and `Err(e)` for `None`; `e` is evaluated after `o` whatever `o` holds, so it must be free (`T001` for a linear or `never` error). `o.ok_or_else(f)` calls `f()` only for `None`; `f` takes no arguments, may not be linear (`L009`), and its result is the error. `r.ok()` on `E!T` is `?T` and `r.err()` is `?E`; the side dropped must be free (`L006`). Inside a function returning `E!T` with a named error enum `E`, a `.Name` argument of `ok_or` and the closure of `ok_or_else` are checked against `E`: `find(id).ok_or(.NotFound)?`. `o.as_ref()` is `match &o { Some(x) => Some(x), None => None }` (a `?&T` borrowing the place `o`; on a temporary it is `B003`) and `o.as_mut()` the same through `&mut o` (`T006` unless `o` is a mutable place). `o.consume(f)` is `match o { Some(x) => f(x), None => {} }`; on a hand-back `(E, B)!T` (4.7), `r.or_dispose()` is `match r { Ok(x) => Ok(x), Err((e, b)) => { b.deinit(); Err(e) } }` (an `E!T`; a free `B` is dropped, a linear one without `deinit` is `N004`) and `r.or_else_back(f)` calls `f(b)` instead (D-1776). The functions of `consume` and `or_else_back` take the value by value, return `void` and may not be linear (`L009`); without a parameter type (`fn (x) { .. }`) theirs is the payload's. With `map` / `map_err` these are the built-in methods of `?T` and `E!T`.
- Errors are values, so they may carry linear payloads (section 4.7).
- **Unused results (`W001`).** A free `E!T` value in statement position is warning `W001` ("this `E!T` is never used"; help: handle it with `?` or `match`, or discard it with `_ = e`), so a bare `xs.push(1)` cannot lose its `AllocError` silently. It is reported at the value: for a statement-position `if`, `match` or block whose branches end in `E!T` values, at each such tail, not at the whole statement. Written `_ = e` or `let _ = e`, handled with `?` or `match`, it is silent; so is a `?T` (no error is lost), a linear `E!T` (that is `L006`, 4.2, and never also `W001`), and the call of an `errdefer` (its result is discarded by design, 4.6). The code a macro made is reported where it expands (6.4). Each span is reported once, however many instances of a generic function, unrollings of a comptime `for` or exits of a `defer` body check it; an untaken `comptime if` branch reports nothing. A warning never fails a build.

### 5.2 Integer arithmetic

| Operation | Rule |
| --- | --- |
| `a + b`, `a - b`, `a * b` | Allowed only when the range analysis proves no overflow. Otherwise compile error `P001` suggesting `checked_*`, `wrapping` (`+%`), or `saturating_*`. |
| `a +% b`, `-%`, `*%` | Wrapping; always allowed.  `x +%= y`, `-%=`, `*%=` are `x = x +% y` (`hits +%= 1` for a counter that may wrap, D-2651). |
| `a.checked_add(b)` | Returns `?T`. |
| `a / b`, `a % b` | `b` must have a range excluding 0 (`P002`); for signed `a`, additionally `a` excludes `MIN` or `b` excludes `-1` (`P003`). `checked_div` returns `?T`. |
| `a << b`, `a >> b` | `b` must be in `Range(u32, 0, bits)` (`P004`); or use `a.shl_wrapping(b)` which masks. |
| `x as U` | Only lossless widening, and a signed `x` into an unsigned `U` at least as wide when range analysis proves `x >= 0` (`if i >= 0 { xs[i as usize] }`; P008 otherwise, D-1733). Narrowing uses `U.try_from(x)` (`?U`) or `x.truncate(U)` (explicit wrap). |

**Range analysis** (simple, intraprocedural): each integer value has an interval. Sources: literals, `Range` types, comparisons in `if`/`while` conditions (narrowing in the taken branch), `len()` of arrays (comptime) and slices (`[0, isize.MAX]`), loop counters from `for i in 0..n`, and results of `min`, `max`, `clamp`, `%` by a positive constant, `&` with a mask. Intervals widen to the type bounds at loop heads after 2 iterations (standard widening). Function parameters and returns use their declared types; `Range` types let users carry facts across calls.

### 5.3 Indexing

- `xs[i]` requires `i` proven in `[0, xs.len)` (`P005`). Proof sources: range analysis, `for i in 0..xs.len()`, `mem.index_of` (`@result_below`, so `if mem.index_of(T, s, x) is Some(k)` proves `s[k]`, `s[0..k]`, and `s[k + 1..s.len]`, D-1734/D-2220), or `i` having type `xs.Index`. `xs.get(i)` returns `?&T` and is always allowed.  Widening signed-to-unsigned `x as U` casts pass range analysis (`P008`) when `x >= 0` is proven (D-1733).
- `for i in a..b` over two untyped integer literals: `i` is a `usize` when the loop body indexes with it (`xs[i]`, or an index or slice bound that is arithmetic on `i`: `xs[i + 1]`, `xs[i..]`), else an `i32` (D-003), also when the body binds the name again (`let i = ..`, a pattern or closure parameter); the choice is read off the body's syntax before it is checked, so `for i in 0..5 { total +%= xs[i] }` needs no conversion.  A use of `i` as another integer type is T001 with a help saying why `i` has its type (convert with `i.truncate(T)`, or type a bound: `for i in 0u8..5`) (decision ergo-infer).  An index of another integer type is T001 whose help says why it has that type and names the fix: a loop over the indexed value's length (`for i in 0..xs.len`) or a typed bound for a `for` variable, a `usize` declaration for another local, else `e as usize` (decision range-index-help).
- `for x in xs`, `for (i, x) in xs.enumerate()` (on arrays, slices, and named `std.collections.List`s, which iterate `xs.as_slice()`, D-1732, D-2761): `i` is in range by construction.
- `for x in v` over a named value whose type has no `next` but an `iter(self)` method iterates `v.iter()`, and `for x in &mut v` iterates `v.iter_mut()` (Rust's `IntoIterator`): `for n in seq` over an `rpc.Seq(T)`, `for (k, v) in map`, `for x in set`.  `v` is borrowed, not consumed (consuming is `drain()`); a temporary lives for the loop, as in `for n in notes.list("home")? { .. }` (decision for-into-iter).
- A `std.collections.List(T)` is indexed like its slice: `xs[i]` is `xs.as_slice()[i]`, and `xs.as_mut_slice()[i]` where it is written (`xs[i] = v`, `xs[i] += 1`) or borrowed `&mut` (D-1731), or is the receiver of a `&mut self` method (`rows[i].push(x)`, D-2632).  A written element's index with an effect is evaluated before the list is borrowed, as if bound with `let` first: `xs[xs.len() - 1] = v`, `xs[f(&xs)] = v` and `xs[xs.len() - 1].bump()` (D-2631, D-2632).  The method's borrow of the list is not two-phase, so its arguments may not read the list (`rows[i].add(rows[i].n)` is `B001`; read it into a `let` first).  `i < xs.len()` proves it: a call of an *accessor* (a method that only returns a field path of its receiver — including through a by-value receiver or a bounded chain of wrapper accessors — or a slice of that length, such as `List.len`, `List.as_slice`, `Deque.len`, `Str.len`, `Str.as_bytes`, `String.len`, and `String.as_bytes`) is a copy of that underlying field, and the fact lasts until the container may change (a `&mut` borrow of it, D-048, D-1730).  A call given `&mut s` of a struct keeps the facts of the fields its callee cannot write (`fn bump(b: &mut Bag) { b.count += 1 }` keeps `i < b.items.len()`, D-2762).  The shorter of two lengths bounds both: under `i < a.len.min(b.len)` (or `if a.len < b.len { a.len } else { b.len }`) `a[i]` and `b[i]` are proven (D-2760).  When a fact died, P005 points at the call or borrow that may have changed the container (D-2763).  The container must be named (a local, field or dereference); a temporary list is T007.

```charmi
fn total(xs: &List(u32)) u32 {
    var sum: u32 = 0
    var i: usize = 0
    while i < xs.len() {
        sum = sum +% xs[i]  // proven: `i < xs.len()`, and nothing changed `xs`
        i += 1
    }
    sum
}
```
- `xs[a..b]` slicing requires `a <= b <= xs.len`; `xs.slice(a, b)` returns `?[]T`.  Slicing an array place (`b[a..]`, also through a reference) is a shared `[]T`; slicing a mutable borrow, `(&mut b)[a..]`, is a `[]mut T` (as is a subslice of a `[]mut T`), and writing an element of a shared `[]T` is `T005` whose help and quick fix make it a `[]mut T` (decision slice-mut-borrow).

### 5.4 Allocation

All allocation goes through an explicit `Allocator` value (a free view of a `RawAllocator`: function pointers plus a context pointer). There is no global allocator; `std.heap.page()`, `std.heap.Arena`, `std.heap.Gpa` (general purpose) and `std.heap.FixedBuffer` are provided. Std types that allocate take their `Allocator` when created, keep it in a read-only `pub alloc` field, and allocate, grow and free only through it. A method that takes ownership of a value comes in two forms: the plain one (`push`, `insert`, `Box.new`), which returns `AllocError`, exists only for disposable values (4.8) and destroys a value it cannot store, and the `try_` one, which hands the value back as `(AllocError, T)!R` (4.7) and works for every T. Allocation failure never ends the process: it is `AllocError.OutOfMemory`, which `?` propagates, and when it reaches `main`'s `Err` the start-up prints `error: OutOfMemory` and exits 1. Every allocating function returns `AllocError`, a hand-back error, or an error enum with a variant marked `@from(AllocError)` (5.1), conventionally `@from(AllocError) OutOfMemory`, so `xs.push(x)?` needs no conversion.

### 5.5 Stack depth

- Safe code may not be recursive. The compiler builds the call graph after monomorphization and rejects cycles that do not pass through an `unsafe` function or block (7.1) or an explicitly annotated `@recursive(max_depth = N)` function (`P006`). The call graph holds the functions reachable from the run-time roots (`main`, `@export` functions, test entry points and thread entries; for a library without `main`, every `pub` function); a function only called at compile time is outside it, is not emitted, and its recursion is bounded by the comptime call depth (`C002`, 6.1). `@recursive` functions are compiled with a stack-check prologue that returns `error.StackExhausted` instead of overflowing, so they must return `!T`.
- Calls through function pointers are treated as calling every function whose address is taken with that signature in code reachable at run time.
- After LLVM codegen, the compiler reads each function's frame size (LLVM's stack-size section) and computes the max stack depth of each thread entry point. Thread and fiber spawn take a stack size; if the computed bound exceeds it, compile error `P007`. Main thread default: 8 MiB.
- External (C) functions are assumed to use at most a declared `stack_hint` (default 64 KiB).

### 5.6 Unrecoverable conditions

In safe code the only process-ending operation is `std.process.exit(code)` (returns `never`). `std.process.exit` runs no atexit handlers and flushes nothing (it is `_exit` / exit_group), so it is safe from any thread (decisions D-259). Inside `unsafe`, `std.process.abort()` exists. Hardware faults, OOM-kill, and signals are outside the language's guarantees.

### 5.7 Other UB sources ruled out

- Null dereference: references are never null; nullable raw pointers are `unsafe`.
- Uninitialized memory: every `let`/`var` must be initialized; `std.mem.uninit(T)` is `unsafe`.
- Data races: only `Send`-kinded values may cross threads (section 7.4); shared mutable state requires `Mutex(T)`/atomics.
- Infinite loops are well-defined (LLVM `mustprogress` is never emitted).

## 6. Comptime

Types are values of type `type`, and generics are functions with `comptime` parameters. The compiler contains an interpreter that evaluates comptime code over the typed IR before codegen.

### 6.1 Rules

- A `comptime` parameter must be known at compile time at every call site. Each distinct tuple of comptime arguments produces one monomorphized instance (memoized by value equality; types compare by identity).
- `comptime { ... }` blocks and `const` initializers at module level are evaluated at compile time.
- Any expression whose operands are all comptime-known **may** be folded; an expression in a position requiring a type or array length **must** be comptime.
- `comptime if`, `comptime for` (`inline for` over a comptime slice, e.g. `T.fields`) unroll at compile time; only the taken branch is type-checked; an untaken branch is still name-resolved, so an unknown or inaccessible name in it is an error, while member access, which depends on types, and a name that a macro call earlier in its block may declare (macro calls are not expanded there) are not checked there.
- `comptime match T { A => .., B | C => .., _ => .. }` picks an arm by type (decisions D-3011): `T` is a type, each arm names one or more types joined by `|` (any type expression: `[]u8`, `?u16`, `List(u8)`) or is `_`. The arms are tried in order, each meaning `comptime if T == A or T == B`, and only the first that holds (or `_`) is checked, exactly as a `comptime if` chain; an arm that needs a test other than equality goes under `_` (`_ => comptime if T.kind_of == .Struct { .. } else { .. }`). When no arm holds and there is no `_`, the match is `C014` at `T`, naming the type. A `,` between an arm's types is `S001` with the fix `|` (decisions D-3016).

  ```charmi
  fn wire_size(comptime T: type) usize {
      comptime match T {
          bool | u8 | i8 => 1,
          u16 | i16 => 2,
          []u8 => @compile_error("a byte string has no fixed size"),
          _ => T.size,
      }
  }
  ```
- **Comptime-only values and their methods.** A struct holding a comptime-only field (a `type`, `[]type`) is itself comptime-only (C008 for a run-time parameter of it, decisions D-137); its methods take `comptime self: Self` and are called with method syntax wherever the receiver is comptime-known (`seen.has(T)`, also in run-time code: the call is evaluated at compile time; decisions D-3014). `std.meta.TypeSet` is the set of visited types of a generator walking nested types: `TypeSet.EMPTY`, `has(T)`, `with(T)` (a new set; the receiver is unchanged), `len()`, `is_empty()`, and `types: []type` to iterate:

  ```charmi
  import std.meta.TypeSet

  fn shape(comptime T: type, comptime seen: TypeSet) []u8 {
      comptime if seen.has(T) { "..." } else { fields(T, seen.with(T), 0) }
  }
  const SHAPE = shape(Tree, TypeSet.EMPTY)
  ```
- Functions that return `type` are type constructors. Calling `List(u8)` twice yields the same type (memoization).
- Comptime code may not perform I/O, call `extern` functions, or create linear values (`C001`). It may allocate using a comptime-only allocator; memory is discarded after compilation.
- `@in_comptime()` is a `bool`: `true` while the compiler evaluates the code at compile time, `false` in the program. A function whose program path calls an `extern` takes a pure path in comptime code: in `if @in_comptime() { a } else { b }` the interpreter reaches only `a`, so a call of an `extern` in `b` is no `C001` (only a reached call is), and the program contains only `b` (no branch, no code for `a`, at every optimization level). Both branches are checked as ordinary code and must agree. It is `true` wherever the interpreter runs the code (a `const` initializer, a `comptime` block, a comptime argument, a function or generic instance called from those) and `false` in every function the program runs; only the plain condition `if @in_comptime()` drops a branch, while `not @in_comptime()` or `@in_comptime() and x` is the constant `false` that the optimizer folds. `comptime if @in_comptime()` is `C015` (always true); write a plain `if` (decisions in-comptime):

  ```charmi
  pub fn eq(a: []u8, b: []u8) bool {
      if a.len != b.len { return false }
      if @in_comptime() { loop_eq(a, b) } else { unsafe { CRYPTO_memcmp(a.ptr, b.ptr, a.len) == 0 } }
  }
  ```
- `@embed_file("path")` is the only way to bring file contents into a build. The compiler, not comptime code, reads the file, so C001 still holds; the call is a comptime-known constant of type `&[N]u8` (N = file size, raw bytes, no NUL) usable at runtime and in comptime code, e.g. to parse a data table. The path must be a string literal, resolved relative to the calling file's directory and confined to its package (7.6: the directory holding `charmi.toml`, so a `data/` directory beside `src/` works; for a dependency's file the dependency's own directory, the checkout for a git one; the input file's directory outside a package); a missing, unreadable or escaping path is `C004`. Embedded files are build inputs: the compiler records them for dependency tracking and the build cache (8.7), and only their bytes affect the output, so builds stay deterministic (8.6).
- `@embed_dir("path", include = [..], exclude = [..], hidden = true)` embeds a directory tree the same way: the compiler lists and reads it while it checks the call, and the value is a comptime-known `std.embed.Dir` (a read-only file tree, usable at runtime and in comptime code, no allocator): its files sorted bytewise by their `/`-separated path, each an `Entry { path, bytes, size, hash }` whose `hash` is the sha256 of the bytes, computed by the compiler (an ETag for free; there are no modification times, so builds stay deterministic, 8.6). `get(path) ?[]u8`, `entry(path) ?Entry`, `contains(path)`, `entries()` (a run-time iterator), `at(i)`, `dir("sub")` (the files below `sub` as a `Dir` of their own) and `len()` are lookups in that constant, and `embed.file(SITE, "index.html")` is `get` for a literal path with a compile-time error (naming the closest path) when there is no such file; a path with `..`, a leading `/` or a `\` is `None`, never a panic. The path is a string literal, resolved and confined exactly as `@embed_file`'s (`C004`, symbolic links followed only inside the package, and a link that leaves it or loops is `C004`). Dot-files and dot-directories, `*~` and `#*#` backups and `Thumbs.db` are left out unless `hidden = true`; `include` and `exclude` take string-literal glob lists (`*`, `**`, `**/`, `?`, `{a,b}`, matched against the path below the directory, so `*.html` is the top level and `**/*.html` every level; an `include` pattern that matches no file is `C004`). Over 64 MiB in all (or 16 MiB for one file) is `D003` naming the largest files. The tree's files and directories are build inputs like `@embed_file`'s (decisions D-1900..D-1908). Nothing in it is specific to a kind of program: MIME types, compression and live reload from disk are the program's business or future work.
- Comptime evaluation has a branch quota (default 1,000,000 backward branches per top-level evaluation) to guarantee termination; exceeding it is `C002`, raisable with `@set_eval_quota(n)`. Comptime calls nest at most 1,000 frames deep (`C002`), which bounds the recursion of a function only called at compile time (5.5).
- `@compile_error(msg)` fails compilation when evaluated: in comptime code (a `comptime` block, a constant's initializer, a comptime-only function) one in an untaken `??` fallback, `if` branch or `match` arm never fires, and a taken one reports `C011` at its token. It has type `never`: the branch it ends needs no value and no use of a linear value (decisions D-1753). When it is in the standard library and user code reached it, the error is reported at the user's call that did (the innermost call outside std in the chain of instances, or the use of the member), with a note naming the library function and its line; `@compile_error_at(f, msg)` with a `T.fields` row or a type reports at that declaration instead (rule below).
- `@compile_warning(msg)` is warning `W003` with `msg` when evaluated (a taken `comptime if` branch of a checked function or instance); it has type `void` and changes nothing in the program. When it is in the standard library, the warning is reported at the user's call that reached it (the innermost call outside std in the chain of instances), with a label where it was evaluated (decisions D-1807).
- **Comptime strings.** `std.meta.text.concat(a, b)` and `std.meta.text.fmt(f, args)` build a `[]u8` at compile time, for generated messages and names, without `@comptime_alloc` or `unsafe`; `std.meta.text.name(T)` is `T`'s reflected name. A call is evaluated at compile time wherever it is written (its arguments must be comptime values, C008 otherwise), and the result reaches run time as a constant string. `fmt`'s `args` is a tuple or one value; each `{}` shows the next value: a byte string as its bytes, an integer in decimal, a `bool`, a `type` by its name, a unit enum variant as `.Red`; `{{` / `}}` are braces. `{:spec}` shapes the value with run-time `fmt`'s integer and text specs, `[[fill]<|>|^][+][0][width]` and `x` `X` `o` `b` (`text.fmt("reg_{:02x}", n)`; decisions D-3012). Another value, a count that does not match, a lone brace or another spec (a precision, `name$`) is `C012` (decisions D-1751), at the value it cannot show (the tuple element) or at the placeholder or brace it cannot read when the format is a plain string literal, else at the call (decisions D-3015). A builder may recurse through its own comptime loop (`shape(f.ty)` for each `f` in `T.fields`; next rule):

  ```charmi
  fn no_wire(comptime F: type, comptime path: []u8) []u8 {
      text.fmt("the field `{}` has type `{}`, which has no wire form", (path, F))
  }
  ```
- **Comptime type arguments from arguments (D-351, D-1833).** A `comptime T: type` parameter may be left out of a call when a later run-time parameter's type is `T`, `&T`, `&mut T`, `[]T` / `[]mut T` or `*T` / `*mut T`: `T` is the type of that argument, read through the same shape (`&[N]T` gives `T` for `[]T`). A call leaves out all such parameters or none (`mem.swap(&mut a, &mut b)` or `mem.swap(i32, &mut a, &mut b)`). Several sources must agree, and an untyped literal (`1`, `2.0`, `null`) gives no type but follows a typed source (`larger(n, 3)`); otherwise T065. An element of a tuple type in one of those shapes is a source too, and so is a comptime parameter's type (`fn first_key(comptime K: type, comptime V: type, entries: [](K, V))` called as `first_key(&[("a", 1)])`; a string literal's `&[N]u8` there gives `[]u8`, staticmap-infer).  A type constructor applied to `T` is a source too (`xs: &mut List(T)`, `p: &Pair(u8, T)`): `T` is that argument of the constructor call that made the argument's type. An interface-constrained `comptime S: Iface` is left out the same way when a later run-time parameter's type is `S` in one of those shapes without a constructor (`fn wait_readable(comptime S: Source, src: &S)` called as `wait_readable(&sock)`): such a parameter is a type, the inferred type must satisfy `Iface` (C005 at the argument), and it counts toward the all-or-none rule with the `comptime T: type` parameters (decision "An interface-constrained comptime type parameter is inferred from an argument", 2026-11-14).
- **Comptime arguments that comptime code computes.** A comptime argument is normally evaluated when its call is checked, so it cannot be a value the enclosing comptime code computes (C008 "`t` is not known when this call is checked"). The exception: in comptime code, a call of a free function whose signature is fixed (no parameter type and not the result type names a parameter, and the result is not an inferred error set `!T`), with every argument written, is made when the call runs. The checker types it from the signature; when it runs, its comptime arguments are frozen and pick the instance, made and checked then if new (one instance per argument tuple, as for a written call), and its run-time arguments (values of the comptime code too, such as its locals) are passed to it. So a builder recurses through a comptime loop, and a run-time parameter may sit beside the computed one (decision "Comptime code calls a generic with computed comptime arguments", 2026-11-15):

  ```charmi
  fn shape(comptime T: type) []u8 {
      comptime if T.kind_of == .Struct {
          comptime {
              var s: []u8 = text.concat(text.name(T), "{")
              for (i, f) in T.fields.enumerate() {
                  let sep = if i == 0 { "" } else { " " }
                  s = text.concat(s, text.concat(sep, shape(f.ty)))  // `f` is computed: made when it runs
              }
              text.concat(s, "}")
          }
      } else {
          text.name(T)
      }
  }
  ```

  A callee whose signature names a parameter (`fn same(comptime T: type, x: T) T`) stays eager; there the builder recurses over the index (`fn each(comptime T: type, comptime i: usize) []u8 { comptime if i == T.fields.len { "" } else { text.concat(one(T.fields[i].ty), each(T, i + 1)) } }`).

### 6.2 Generic checking model

Generic function bodies are fully checked **after instantiation**, on concrete types. For `pub` generic functions, the compiler additionally performs a **linear pre-check**: the body is checked once with each `comptime T: type` parameter treated as an opaque linear type, unless the function begins with `comptime assert_free(T)`. Failure produces `C003` at the definition, so library authors find linearity bugs before users do.

During the pre-check, a `comptime if T.linear { @compile_error(...) }` branch is not an error: it marks that function as unavailable for linear `T`, and the pre-check skips the rest of its body for the linear case.

A parameter constrained by an interface (`comptime W: Writer`, 3.5) is checked in full at the definition: the body may use exactly the interface's members, so method calls on `W` are type-checked once, before any instantiation (`C006` for anything else). An unconstrained `comptime T: type` keeps duck typing: during the pre-check, member access and method calls on `T` are only checked for linearity and are fully type-checked at each instantiation.

### 6.3 Example

Every container stores the allocator it was made with (user decision 2026-10-30): `init(alloc)` keeps it in the read-only `pub alloc` field, and no other method takes one. `xs.new_like()` is an empty container of `xs`'s type on `xs.alloc` (D-1790). The plain `push` exists only for disposable elements (`std.mem.disposable`, 4.8) and destroys an element it cannot store; `try_push` hands it back for every `T`. A list of linear elements that are not disposable is released through `drain()`, whose last step yields an `Empty` marker that `free_empty()` frees (decisions D-241).

```
pub fn List(comptime T: type) type {
    return linear struct {          // owns heap memory, so always linear
        items: *mut T,
        len: usize,
        cap: usize,
        pub alloc: Allocator,       // stored at init; read-only outside std

        const Self = @This()
        pub const DISPOSABLE = mem.disposable(T)   // a list of disposable elements is disposable

        pub fn init(alloc: Allocator) Self { Self { items: null_ptr(T), len: 0, cap: 0, alloc: alloc } }

        pub fn try_push(self: &mut Self, x: T) (AllocError, T)!void {
            if self.len == self.cap {
                match self.grow() {                 // grows through self.alloc
                    Ok(_) => {},
                    Err(e) => return Err((e, x)),   // give x back: it may be linear
                }
            }
            unsafe { self.items.add(self.len).write(x) }
            self.len += 1                         // proven: len < cap <= isize.MAX
            Ok({})
        }

        pub fn push(self: &mut Self, x: T) AllocError!void {
            comptime if not mem.disposable(T) {
                @compile_error("push() cannot destroy a T it fails to store; use try_push(), which hands it back")
            }
            match self.try_push(x) {
                Ok(_) => Ok({}),
                Err((e, back)) => {
                    mem.dispose(T, back)          // destroyed by the callee, never dropped (4.8)
                    Err(e)
                },
            }
        }

        pub fn clear(self: &mut Self) void {
            comptime if not mem.disposable(T) {
                @compile_error("clear() would discard linear elements; pop() them or drain() the list")
            }
            while self.len > 0 {
                self.len -= 1
                mem.dispose(T, unsafe { self.items.add(self.len).read() })
            }
        }

        pub fn deinit(self: Self) void {
            comptime if not mem.disposable(T) {
                @compile_error("deinit() would discard linear elements; give the element type deinit(self: Self) void and DISPOSABLE = true, or drain() the list, then free_empty() the marker it ends with")
            }
            var i: usize = 0
            while i < self.len {
                mem.dispose(T, unsafe { self.items.add(i).read() })   // front to back
                i += 1
            }
            let Self { items, len: _, cap, alloc } = self
            alloc.free(items, cap)
        }
    }
}
```

### 6.4 Macros: tokens and AST as comptime values

Comptime functions can take and return code. There is no separate macro language: a macro is a comptime function whose parameters or return type are `Tokens` or `Ast(K)`.

**Types (comptime-only, free):**

- `Tokens`: a token tree. Each element is a `Token` (kind, text, span, hygiene context) or a `Group` (delimiter `{}`/`()`/`[]` + nested `Tokens`). Methods: `len`, iteration, `get(i)`, `slice`, `concat`, `push`, `parse(K) !Ast(K)`, `span`.
- `Ast(K)` where `K` is one of the comptime enum `AstKind { Expr, Stmt, Block, Item, Type, Pattern }`. Read via `node.kind_of`, `node.children`, typed accessors (`node.as_call() ?CallNode`, etc.). Build with constructors in `std.meta.ast` or by `quote`. `node.to_tokens() Tokens`.
- `quote { ... }`: a comptime expression producing `Tokens` from literal source. Inside, `$x` splices a comptime value (a `Tokens`, an `Ast`, an identifier, or a literal converted with `std.meta.lit`), and `$( ... )*` repeats over a comptime slice. `$$` is a literal `$`. A doc for emitted code is the attribute `@doc($d)` with `let d = meta.lit(text)` (decisions D-2610).

**Passing code in: brace arguments.** At a call site, an argument written as a bare `{ ... }` group is lexed as a **raw token tree**, not parsed. During semantic analysis the parameter type decides what it becomes:

| Parameter type | The `{ ... }` argument becomes |
| --- | --- |
| `comptime Tokens` | the token tree between the braces, unparsed |
| `comptime Ast(K)` | the tokens parsed as `K` (parse error reported at the argument's span, code `M001`) |
| anything else | the tokens parsed as an ordinary block expression, exactly as if no macro feature existed |

So `f({ a + b })` with a normal parameter is still an ordinary block argument; only comptime `Tokens`/`Ast` parameters capture it raw. A trailing brace argument may also follow the closing paren: `html() { <div>...</div> }` is sugar for `html({ <div>...</div> })`.

**Variadic parameters.** A macro's last parameter may be written `comptime args: ..Ast(.Expr)` or `comptime args: ..Tokens`. It takes all of the remaining call arguments, zero or more, and in the body `args` is a comptime slice (`[]Ast(.Expr)` or `[]Tokens`) with one element per argument, in order. Each argument is passed as code, never evaluated by the call: an ordinary argument as the expression it is written as (so a run-time value is fine), and a bare `{ ... }` argument as that block expression. A tuple `(a, b)` is one argument. The macro repeats over them with `$( ... )*` and can forward them to another variadic macro: `let s = meta.lit(f)` then `quote { fmt($s, $( $args, )*) }` (a `[]u8` is a value, not code, so it is spliced as a literal). A trailing `,` in a call, as that repetition leaves, is accepted, also after the last fixed argument (`fmt("x",)`). The parameter must be the last one, comptime, of one of those two types, in a function returning `Tokens` or `Ast(K)`, and the call may not have a trailing brace argument (`M006` otherwise).

**Method macros** (decisions D-3060). An associated function of a struct or enum whose first parameter is `comptime self: Ast(.Expr)` (or `comptime self: Tokens`) and which returns code is called as a method: `x.m(a, b)`, where the type of `x` (through references, as for any method) has `m`, expands `m` with the receiver `x` as `self` -- the code it is written as, so a local, a field path or a call -- then `a`, `b` by the rules above (a variadic tail takes plain expressions; a fixed `Ast` parameter a `{ .. }` argument). `T.m(x, a, b)` is the same macro called as a plain one. In a `quote`, `$self.f` is a path splice: call a method on the receiver as `($self).f(..)`, and when the macro uses it more than once and it may have effects, bind a reference to it once (`let w = &mut $self`; `let w = $self` would copy or move it). A method macro is how a type offers a call with a compile-time-checked format, `out.println("x = {}", x)` (Rust writes `writeln!(out, "x = {}", x)`; Zig `out.print("x = {}\n", .{x})`). A method macro declared in an interface applies to every type that satisfies it, with `self` borrowed (3.5 "Members", decisions D-3062).

**Brace matching and escaping (lexer rules):**

1. The lexer tracks a depth counter starting at 1 after the opening `{`. Each unescaped `{` increments, each unescaped `}` decrements; the group ends when depth returns to 0. Nested balanced pairs `{ { } }` therefore need no escaping.
2. Braces inside string literals, char literals, and comments are not counted, because the lexer tokenizes them normally first (a raw group is still a sequence of real tokens; it is just not parsed).
3. An unbalanced literal brace is written `\{` or `\}`. These lex as ordinary `{`/`}` punctuation tokens marked `escaped: true`, and do not change the depth. The macro sees them as plain brace tokens (it can check `tok.escaped`).
4. `\\` inside a raw group is a literal backslash token. A backslash before anything else is an ordinary token.
5. Unterminated group: error `M002` pointing at the opening brace, with a note at end of file.
6. Tokens that are not valid Charmi tokens (e.g. `<div>` is fine, but a stray `@#` is not) are lexed as `Token.Punct` single characters so DSLs can use them. Only unterminated strings/chars are lexer errors inside raw groups.

**Getting code out: splicing.** A call to a comptime function returning `Tokens` or `Ast(K)` in a position that expects code is expanded in place:

- In expression position, the result is parsed as `Expr`; in statement position as `Stmt`(s); at module level as `Item`(s); in type position as `Type`.
- Expanded code is then name-resolved, type-checked, linearity-checked, and no-panic-checked like handwritten code. Macros cannot bypass any safety rule; `unsafe` in expanded code is attributed to the macro definition for audit (`charmc audit` lists it at the call and counts it for the package that defines the macro; 7.1).
- Expansion is recursive with a depth limit of 128 (`M003`) and shares the comptime eval quota.

**Hygiene:** identifiers created by `quote` carry the macro definition's hygiene context, so they cannot capture or be captured by caller variables. Identifiers that came in through the argument keep the caller's context. `std.meta.ident("name")` creates an unhygienic identifier when capture is intended; `std.meta.gensym("tmp")` makes a fresh one.

**Errors from macros:** `@compile_error_at(at, msg)` reports at a token's or node's span so users see errors in their own code. `at` may also be a `T.fields` row (the field's declaration) or a type (its declaration), so comptime library code that rejects a user's field reports at that field: `for f in T.fields { if bad(f.ty) { @compile_error_at(f, "`" ++ T.name ++ "." ++ f.name ++ "` cannot be encoded") } }` (decisions D-1897); a `T.variants` row reports at the variant (D-2620); a reference to an element of a comptime slice built from an array literal reports at the element that wrote it, so a check over a comptime table points at the bad entry: `comptime { if xs[i] == xs[j] { @compile_error_at(&xs[i], "given twice") } }` (where no literal wrote the element, at the place `@caller_span()` names; ergo-staticmap). `@caller_span()` (comptime code only; C008 elsewhere) is the `Span` of the call that reached the function being checked -- in the standard library, the user's innermost call into it -- so a plain function or type constructor whose comptime arguments are wrong reports at its caller: `comptime if i >= 4 { comptime @compile_error_at(@caller_span(), "only 4 slots") }` (D-2620). The error carries a label at the `@compile_error_at` call.

**Errors in library instances (D-2621, D-2622):** a borrow or linearity error found in an instance of standard-library code is reported at the user's code that made the instance (the call, or the `Map(K, V)`-like type it constructed), with the library's line as a secondary label; a recursion (P006) inside the standard library that a user's `dyn I(&mut x)` closes is reported once at that conversion, with a note naming the method the view may reach. Instance notes show a long struct or tuple comptime argument as `Dir { .. }` / `(..)` (D-2623).

```
import std.meta

// Tokens in, tokens out: a tiny assertion-free check that returns an error
pub fn ensure(comptime cond: Ast(.Expr), comptime err: Ast(.Expr)) Tokens {
    return quote { if not ($cond) { return Err($err) } }
}

// Usage (statement position, inside a fn returning !T):
ensure({ len <= 4096 }, { error.TooLong })

// Raw tokens for a DSL; nested braces and an escaped brace
pub fn packet(comptime body: Tokens) Tokens {
    var fields = std.meta.parse_fields(body)    // comptime helper written in Charmi
    return quote {
        struct {
            $( $fields.name : $fields.ty, )*
            pub fn label() []u8 { "$$\{packet\}" }
        }
    }
}

const Handshake = packet {
    protocol: VarInt,
    address: String { max: 255 },     // nested pair: no escaping needed
    port: u16,
    note: Doc { \} is a lone brace },   // escaped, does not end the group
}
```

**Implementation notes (from `charmi0`, kept by `charmc`):** the lexer emits `Group` tokens only for brace groups in argument position (after `(` or `,` in a call, or directly after a call's `)`); everywhere else braces are parsed normally. The parser stores such arguments as `RawGroup(tokens, span)`; the checker converts them per the table above once the callee's signature is known. The comptime interpreter needs `Tokens`, `Ast`, and `quote` as built-in value kinds. Macros are Roadmap phase 4.

## 7. Unsafe, FFI, modules, standard library

### 7.1 unsafe

`unsafe { ... }` blocks and `unsafe fn` permit: raw pointer dereference and arithmetic, calling `extern` and `unsafe` functions, reading untagged unions, `std.mem.leak`, `std.mem.uninit`, `std.process.abort`, `@bit_cast`, unchecked arithmetic/indexing (`a.add_unchecked(b)`, `xs.get_unchecked(i)`, `V.load_unchecked` / `v.store_unchecked`), `std.hint.assume` and `std.hint.unreachable`, calling a `@target_features` function from code compiled without those features, turning one into a fn value or making a `dyn` view of a type with such a method (3.6), and recursion without `@recursive`. Linearity and borrow rules still apply inside `unsafe`; only the listed operations are unlocked. A safe function containing `unsafe` blocks is responsible for upholding the no-panic and no-UB guarantees; std code doing so carries a `// SAFETY:` comment explaining why.

**Raw pointers carry no lifetime** (decisions D-060, D-3496).  Making one is safe (`&x as *T`, `&mut x as *mut T`, `.ptr`), and the borrow checker does not follow it: the borrow ends where the cast is, so the pointer may outlive `x`, whether it is stored in a longer-lived struct (`o.p = &mut z as *mut u32`), returned, or stored by a callee into a value whose type holds no reference (the call summaries of 4.4 follow only what a type can hold).  Only using it is checked: the `unsafe` block that dereferences a raw pointer, or rebuilds a reference from one (`&*p`), is the author's promise that the pointee is alive, as in Rust.  So a safe function whose `unsafe` block trusts a raw pointer that safe code can set is unsound, and the fault is that function's: `fn peek(o: &Other) &Ctx { unsafe { &*o.q } }` reads a dead frame once any caller stores `&local as *Ctx` in `o.q`.  Keep such a field private (no `pub`) to the module that upholds its invariant, or make the reader an `unsafe fn` whose `// SAFETY:` contract says how long the pointee must live; a reference field (a view type, 4.4) is the checked alternative.

**Audit.** `charmc audit [FILE|DIR|std]` lists every `unsafe` block and `unsafe fn` of FILE's program, of the package in DIR (default: the package around the current directory: its source roots and `tests/`, with their imports), or of the standard library (`std`, every module), and the FFI surface: `extern` functions, `@link` libraries, `@export` symbols, linker arguments (`[build] link_args` of every package, `--link-arg`) and std's `@send` / `@sync` overrides. It runs the front end only, so it needs no `main`. A site has its file, line, column, the enclosing function (a generic's declared name, once, with the number of `instances` that were made; a macro that repeats an `unsafe` block lists it once with its number of `copies`), its module and package, and whether a `// SAFETY:` comment sits on its line, in the three lines before it, in the comment block directly above it or directly above the statement that holds it (so breaking a long line over several lines keeps it). An `unsafe` the compiler never checked (an uninstantiated generic, an untaken `comptime if`) is listed as `checked: false`; `test` blocks are listed and marked (`--no-tests` leaves them out). `unsafe` written in a macro's `quote` is listed at the macro call, attributed to the macro's definition and to the package that defines it (so are `extern`, `@link` and `@export` declarations a macro made), and its SAFETY comment is the one at the `unsafe` in the `quote` (6.4): an `unsafe` the caller wrote in a macro argument stays the caller's, and when one macro passes its own `unsafe` through another the outer macro owns it. Sites are counted per package: the root package (its source roots and `tests/`), each dependency, `[source] path` and `-I` roots, and `std`; the standard library is only counted unless `--include-std` (or the subject is `std`). `--format=json` writes one JSON document (`{"version": 1, "ok", "groups", "sites", "ffi", "violations"}`) to stdout; on compile errors the diagnostics go to stderr, the exit status is 1 and the document has `"ok": false` and empty lists. `--deny-unsafe` makes an `unsafe` in a module outside `[audit] allow_unsafe` (7.6) the error `D010`, judged by the package that defines a macro for macro-made code; `--require-safety` (the default for `std`) makes a site without a SAFETY comment the error `D011`. `@audited("reason")` before a function with a body (D-2190) is the author's recorded promise about what its signature cannot say (a constant-time comparison, a function that is the only reader of a secret): the reason is one non-empty string literal (`T001` otherwise), a second `@audited` on one function and `@audited` on anything but a function with a body are `T015`; it changes nothing in the program. `charmc audit` lists each one with its reason in the FFI surface (kind `audited`, counted per package in the `audited` column / key), and `--deny-audited` makes an `@audited` function in a module outside `[audit] allow_unsafe` (the same allow-list as `--deny-unsafe`, default `["std"]`) the error `D021`. Exit status: 0 clean, 1 compile errors or violations, 2 usage or internal errors.

### 7.2 FFI and linking

```
extern "c" {
    fn write(fd: i32, buf: *u8, n: usize) isize
    fn malloc(n: usize) ?*mut u8
}

@link("sqlite3")      // a vendored static library (third_party/deps.toml)
@link("m")            // part of the C library: links nothing more
```

- Calling convention is C. Charmi structs are passed to C only if marked `@repr(c)` (C layout; otherwise layout is unspecified and may be reordered).
- `extern` functions may return/accept only FFI-safe types: integers, floats, `bool`, raw pointers, `@repr(c)` enums, `@repr(c)` structs/unions of those, function pointers marked `extern "c" fn(...)`.
- **C enums** (decisions D-3093): `const Shade = @repr(c) enum(i32) { Red = 3, Green = -2 }` -- an enum without payloads whose tag type is written -- stores each variant's discriminant, so its layout is C's `enum` of that integer type: it crosses the C ABI as the tag integer (also as a field of a `@repr(c)` struct or behind a pointer).  `match`, `==`, `as` and `try_from` are unchanged.  A value C stores that no variant has breaks the `unsafe` call's contract and reads as the first variant; a function C calls (`@export`, an `extern "c" fn` definition) therefore may not take one in its parameters (T001: take the tag type and use `Shade.try_from(n)`).  Without a tag type, or with a payload, `@repr(c)` is T015; another argument is T050.
- Charmi functions may be exported: `@export("charmi_entry") pub fn f(...)` with `extern "c"` signature.
- Variadic C functions: `fn printf(fmt: *u8, ...) i32` callable only in `unsafe`.
- The linker is invoked by the driver: system `cc` (clang preferred) with collected `@link` libraries and `--link-arg` flags.
- **Static only** (docs/decisions/unassigned/dlopen.md): Charmi never links a shared library besides the platform's C library (glibc in a dynamic Linux build until static becomes the only Linux build; macOS: libSystem only).  `@link(lib)` names a part of the C library (`c`, `m`, `pthread`, `rt`, `util`: nothing more is linked) or a vendored dependency (`crypto`, `ssl`, `sqlite3`: its static archive); any other library in a dynamic build is `D012` ("would link the system's shared library"), help: build with `--static` and give its static archive (`--link-arg -LDIR`), or vendor it.  A static build takes `-lNAME` from archives only; `dl` (`dlopen`, `dlsym`) is `D012` everywhere: plugins are linked at build time or run as processes (std.rpc).
- A `charmi bindgen header.h` tool (Roadmap phase 6) generates `extern` blocks from C headers via libclang, which charmc links statically (D-3396).

### 7.3 Modules and packages

- One file = one module. `import std.net` resolves to `<stdlib>/net.charmi` or `<stdlib>/net/mod.charmi`. `import ./util` resolves relative to the current file.
- Only `pub` items are visible outside a module. A linear type's fields are private by default; `pub` fields can be read by borrow from outside, but destructuring still requires the defining module (or `pub destructure` on the type). A `pub mut` field (`pub(package) mut` within the package) can also be changed from outside: assigned, borrowed `&mut`, and given to its `&mut self` methods; changing a plain `pub` field of another module's linear struct is `T005` (assignment) or `T006` (`&mut` borrow). `mut` without `pub` is `S001` (decisions D-086, D-1690):

  ```charmi
  pub const Checker = linear struct {
      pub mut ds: Diagnostics,     // other modules: ck.ds.add(..), &mut ck.ds
      pub ts: Types,               // other modules read it: ck.ts.name(t)
      depth: u32,                  // private
  }
  ```
- A package is a directory with `charmi.toml` (name, version, dependencies by path or git URL with a rev, tag or branch, resolved to a commit and a content hash in `charmi.lock`; 7.6).
- `main` is `pub fn main(env: Env) !void` where `Env` is a **linear** capability bundle (allocator, stdin/stdout/stderr handles, args, environment, clock, filesystem root, network, spawning, signals: `signal.listen(env.signals(), &inbox, &[.Interrupt, .Terminate])` delivers SIGINT / SIGTERM / SIGHUP as `Inbox(Signal)` messages through a self-pipe, D-2640). Programs get I/O authority only by threading pieces of `Env`; `env.finish()` consumes it. This makes resource handling explicit and testable. The stdio accessors `stdin()` / `stdout()` / `stderr()` take `&Self` and return free views, so they never conflict with each other or with the other accessors; `env.allocator()` still borrows `env`, so `env.finish()` while anything made from it is alive is `L008` (decisions D-255). When `main` returns `Err(e)`, the program writes `error: ` and `e` to stderr and exits with status 1: `e` as `{}` shows it when its type has the `{}` method `fn format(self: &Self, w: dyn io.Writer) io.IoError!void` (payload included: `error: invalid value 209, expected 210`), else the variant's `///` doc when every variant has one, as `{}` prints it (`error: the config file is missing`), else its variant's name (`error: BadDigit`; an inferred error set has no methods) (decisions D-3270, ergo-sweep).

### 7.4 Concurrency

- A type is `Send` (comptime property `T.send`) unless it contains raw pointers or is declared `@not_send`. References `&T` are `Send` if `T` is `Sync` (`T.sync`: every part is `Sync` and there is no interior mutability, or a std sync type; a linear std type is `Sync` only by its declaration, a user's linear type when its fields are). `@not_sync` before a `struct`, `enum` or `union` type keeps it `Send` (as its fields say) but never `Sync`, so values move between threads but `&T` is never shared: for an unsafe wrapper whose `&self` methods are not thread-safe, as Rust's `impl !Sync` (decisions sync-opt-out). Sockets (`TcpStream`, `TcpListener`, `UdpSocket`), `fs.File` and `process.Child` with its pipes are `Sync`: their `&self` methods are thread-safe system calls on the descriptor. A method named `send` or `sync` hides the property (3.2); `std.meta.send(T)` and `std.meta.sync(T)` read it for any `T`.
- `std.thread.spawn(alloc, stack_size, f: linear closure) (SpawnError, F)!JoinHandle(R)`: a failed spawn hands the linear closure back (4.7); `JoinHandle` is linear and must be `join()`ed (which returns `R`) — no detached threads in safe code.  `spawn_or_defer` (same arguments, also on `Scope`, `fiber` and `Scheduler`) cannot fail: its linear `thread.Task` runs the kept closure at `join()` when no thread could start.
- `var s = std.thread.Scope.init(alloc)`, then `s.spawn(stack_size, f)` and `s.close()`: scoped threads may borrow from the enclosing stack; sound because the scope handle is linear and must be closed, and each `ScopedHandle` (joined like a `JoinHandle`) keeps the closure's borrows alive until it is joined (decisions D-353).
- `Mutex(T)`, `RwLock(T)`, `Atomic(T)`, `Channel(T)` (one channel for threads and fibers: a waiting fiber parks, a waiting thread blocks; bounded `init(alloc, cap)`, `rendezvous(alloc)`, `unbounded(alloc)` (`SendError.OutOfMemory`); `Sender` free-cloneable, `Receiver` linear, or copyable mpmc `consumer()` views; the owned pair `sync.channel(T, alloc, cap)` gives linear `Tx` / `Rx` handles and the last `Tx` given up seals it; `sync.oneshot(T, alloc)` has a linear sender, so a forgotten reply is L001; `recv_until` / `send_until(Instant)` deadlines; `for v in &mut rx` takes values until the channel is sealed and empty; decisions channels-select), `Shared(T)` (an immutable `T` behind counted linear handles: `clone()`, `get() &T`, `deinit()` per handle, the last destroys it; `Send` and `Sync` iff `T` is both; D-1791), `std.event` (epoll/kqueue/IOCP wrapper) for non-blocking I/O.
- `select { arms }` (an expression, like `match`; `select` and `biased` are contextual keywords before `{`) waits until one arm's operation can go and runs that arm: `let PAT = rx.recv() => body` (`PAT` irrefutable for the element type; `rx.recv() => body` discards the value), `rx.closed() => body` (sealed and empty), `tx.send(v) => body` (`v` delivered), `tx.closed() => body` (the receiver closed), `after(d)` (a `Duration`) or `at(t)` (an `Instant`), and `else` (nothing is ready now).  Rules: each channel a `select` receives from or sends on has exactly one operation arm and one `closed()` arm (T071; channels are matched by their expression's text); a send arm sends a local variable (T072): in every other arm the value was not sent and is still owned by that variable, so a linear value must be sent again, returned or disposed there (L001); at most one timer and one `else`, not both, and at least one channel arm (T073); a `closed()` arm in a loop whose body is empty is chosen again at once on every round (W014).  `break`, `continue`, `return` and `?` in an arm body act on the loop and function around the `select`.  Each channel expression is evaluated once, before any arm is tried.  Among ready arms the choice is random (each ready arm as likely); `select biased` takes the first ready arm in written order.  When no arm can go (and there is no `else`), the `select` lists a waiter on every arm's channel and parks its fiber or blocks its thread; the first arm a sender, receiver, seal or close fires is chosen and the others are taken out before its body runs, so no wake-up is lost and no value is taken by an arm that is not run.  Timers run on the clock the code waits by: a fiber's scheduler clock (a test's manual clock included), else the monotonic clock.  A `select` works on `Receiver`, `Consumer`, `Rx`, `Sender`, `Tx` and the fiber `Inbox` views (`std.sync.Select`, decisions select-syntax-a, select-runtime).
- No async/await in v1. Servers use an event loop or thread-per-connection.
- `std.fiber` adds stackful fibers on `std.event` instead, with no new syntax and no coloured functions. A `fiber.Scheduler` (made from an allocator and a `&time.Clock`) runs its fibers on one OS thread. A handler is plain blocking code (`conn.read(&mut buf)?`, `errdefer conn.close()`); when a `fiber.Conn` operation would block, the fiber parks on the scheduler's poller. `sched.spawn(F, stack_size, f) (SpawnError, F)!JoinHandle(R)` works like `std.thread`'s: a failed spawn hands the closure back (4.7), the stack size is checked by `P007` (5.5), and the linear `JoinHandle` must be joined. The closure may borrow, as in a scope: the handle is a view of its loans and of the scheduler, and needs no `Send` or `Sync`, because fibers switch only at I/O waits, `yield_now`, `sleep` and `join`. Cancellation is never implicit. A blocking `std.sync` or `std.thread` call in a fiber blocks its whole thread. Fibers do not exist at compile time (`C008`).

### 7.5 Standard library (v1 scope)

| Module | Contents |
| --- | --- |
| `std.mem` | `Allocator`, `copy`, `set`, `eql`, `Box(T)`, `leak` (unsafe), `swap`, `replace` (returns old value), `Deinit`, `disposable`, `dispose` |
| `std.heap` | page allocator, `Arena`, `Gpa`, `FixedBuffer`; `std.heap.cmalloc` / `std.heap.cexport`: the C `malloc` family of `--c-malloc=charmi` (8.3; calling a `cexport` function from Charmi is `unsafe`, D-3496) |
| `std.collections` | `List(T)`, `Map(K, V)` (Swiss table), `Set(T)`, `Deque(T)`, `PriorityQueue(T)`, `Slab(T)` (stable indices; replaces `Rc` graphs), `StaticMap(K, V)` (read-only, built at compile time from a literal into static data: `const M = StaticMap([]u8, u32).init(&[("a", 1)])`, `M.get("a") ?? 0`; `static_map(&[("a", 1)])` takes `K` and `V` from the entries; a repeated key is C011 at the user's call, D-3010); plain / `try_` ownership pairs (`push` / `try_push`), `deinit` of disposable elements, `drain` for the rest, `sort` / `sort_unstable` / `sort_by` / `sort_by_key` / `sort_by_ctx` (a context the comparison reads), `from_slice`, `Map.entry`; keys hash structurally: integers, `bool`, `Range`, `[]u8`, arrays and tuples of keys, payload-free enums, and structs whose fields are all `pub` keys (padding allowed, D-2841), else `Hashable` (decisions D-1781, D-1782) |
| `std.str` | UTF-8 `String` (linear, owns buffer; stores its allocator at creation: `String.from(alloc, s)?`, `String.lit(alloc, "..")?`, released by `deinit()`), `Str` (a validated UTF-8 view), `StrBuf`, formatting (`fmt("{} ({} bytes)", name, n)`, a macro with a variadic parameter (6.4), via comptime parsing of the format string; a width may be `name$`, a run-time `usize` variable: `{:>w$}`; `.append_to(&mut String)` / `.append_to_bytes(&mut List(u8))`, D-1784, D-1785), parse ints/floats returning `?T`; `Map(String, V)` looks up borrowed keys with `get_str` / `get_str_mut` / `entry_str` (decisions D-247) |
| `std.io` | `Reader`/`Writer` interfaces (comptime duck-typed structs with `read`/`write`), buffered I/O; `IoError`, whose `Op(OpError)` is every failed operation on a named path, address or program (`fs`, `net`, `process`): the operation, the target and the errno, printed by `{}` and by `main`'s report as `open "config.toml": no such file or directory (ENOENT)` with nothing at the call site; `e.is(.NotFound)` tests the portable `ErrorKind`, `e.errno()` / `e.target()` read the detail (decisions error-context) |
| `std.fs` | `File` (linear; `close(self) !void`; advisory whole-file locks `lock` / `try_lock` / `unlock`, released by `close`), directories, paths, `Fs.read_to_string(path, &mut s)` / `read_into(path, &mut list)` appending to a container through its stored allocator |
| `std.net` | `TcpListener`, `TcpStream`, `UdpSocket` (all linear), DNS lookup, non-blocking mode |
| `std.event` | readiness-based event loop (`epoll`, `kqueue`) |
| `std.thread`, `std.sync` | as in 7.4 |
| `std.fiber` | stackful fibers on `std.event` (7.4): `Scheduler` (one thread), `spawn` with stack size, linear `JoinHandle`, `yield_now`, `sleep`, blocking-style `Conn` / `Listener` over `std.net`, `Inbox(T)` (now `sync.Channel(T)`), `select` (a socket and an `Inbox` at once, D-2950); `Scheduler.init_seeded` runs the runnable fibers in an order drawn from a seed |
| `std.sim` | deterministic simulation (decision deterministic-sim): under `charmi test --sim [--seed N]` each test's process gets the run's seed (`sim.seed()`), every `fiber.Scheduler` draws its run order from it, and a failed test prints the command that replays it; time is virtual with `time.manual_clock()` |
| `std.time` | monotonic and wall clock, sleep |
| `std.math` | checked/wrapping/saturating ops, `min`/`max`/`clamp` with range-preserving signatures, floats |
| `std.hash` | SipHash, FxHash, CRC32 (no cryptographic hashes: SHA-2, SHA-1 and MD5 live only in `std.crypto`, aws-lc, statically linked) |
| `std.simd` | helpers over `Vector(N, T)` (3.6), each written with vectors and a scalar tail: `sum_wrapping` (integers) and `sum` (floats, in order), `min` / `max` (`?T`, `None` for an empty slice), `find`, `count`, and `eql` over slices |
| `std.arch` | `cpu_has(comptime feature)` run-time CPU detection, read once at start-up (`cpuid` on x86-64, `getauxval` on Linux AArch64, `sysctlbyname("hw.optional.*")` on macOS AArch64); `std.arch.x86` and `std.arch.aarch64` target intrinsics (`pshufb`, `crc32c`, `tbl1`, `crc32`, ...), each requiring its target feature (3.6) |
| `std.target` | the build target at compile time: `arch` (`TargetArch`), `os` (`TargetOs`), `cpu`, `has_feature(name)` (3.6), `is_x86_64()` / `is_aarch64()` / `is_wasm32()`, `is_linux()` / `is_macos()` / `is_windows()` / `is_wasi()`, `is_static()` (8.3), `macos_min` |
| `std.hint` | `likely`, `unlikely`, `prefetch`; `assume` and `unreachable` (unsafe) (3.6) |
| `std.valgrind` | Valgrind client requests for memory Charmi code manages itself (`malloclike(block, redzone, zeroed)`, `freelike`, `make_noaccess(bytes)`, `running`, ...; `request` is the raw, unsafe one): instructions only under `--valgrind`, else the constant 0 (7.6) |
| `std.crypto` | cryptography over aws-lc, the only crypto library, built into the compiler's linked archives (`std.awslc` is its raw `unsafe` binding, imported only by `std/crypto/**`): hashes (`hash`, `legacy`), `mac` (HMAC), `kdf`, `password`, AEAD (`aead.Key`/`Sealer`/`Opener`, `box`), `unauthenticated` ciphers (AES-CFB8, CTR), `kx` (X25519, ECDH), `sign` (Ed25519, ECDSA, `sign.rsa`), `pke` (RSA-OAEP and legacy PKCS#1 v1.5), `keys`/`pem`/`x509`, `tls`, secure random, constant-time comparison and `Secret(N)`; the old OpenSSL package `crypto` is gone (`import std.crypto.rsa` and `import std.tls` are N001 / N009 with the help "rsa, openssl and tls are now built on aws-lc: use `std.crypto.sign.rsa`...") |
| `std.compress` | zlib inflate/deflate (pure Charmi or FFI to zlib) |
| `std.json` | parse/serialize via comptime reflection |
| `std.process` | `exit`, `abort` (unsafe), spawn child processes, env |
| `std.testing` | `test "name" { ... }` blocks (top-level item), `test "t" (env: Env)` / `test "t" (alloc: Allocator)`, `expect_eq` returning errors (tests are `!void`), an automatic per-test leak check |
| `std.testing` fuzz | `fuzz "name" (xs: []u8, n: u32) { body }` blocks (a `test` whose parameters are generated from their types: integers with boundary values, floats, `bool`, payload-free enums, tuples, `[N]T`, `?T`, `[]T`, `String`, structs with `pub` fields, or types defining `pub fn arbitrary(f: &mut testing.Fuzz) Self`). `charmi test --fuzz-cases N --fuzz-time S --seed S` runs inline fuzz blocks; `charmi fuzz [NAME] [FILE\|DIR] [--cases N] [--time SECS] [--seed S] [-j N] [--json]` runs parallel worker processes until failing, hitting cases/time, or receiving Ctrl-C, saving shrunk failures under `fuzz/corpus/<name>/<hash>.bin` (`CHRMFUZ1`) and replaying corpus files first. No parameters or inside a body is S008; an ungeneratable parameter type is D029 with an `arbitrary` help (`fuzz` is a contextual word; D-2074..D-2076, D-2430). |
| `std.bench` | `bench "name" { setup; measure { body } }` blocks (top-level item, the parameters of a `test`; exactly one `measure`, S010; `bench` and `measure` are contextual words): `charmi bench` runs them, `charmi test` skips them; `keep(x)` returns `x` hidden from the optimizer (an empty `asm` with a memory clobber); the runner sizes batches (about 10 ms) and reports per iteration the median CPU time, its median absolute deviation, the minimum, the wall clock and the allocations (D-2069..D-2071) |
| `std.llvm` | the LLVM-C API for the self-hosted compiler (phase 8): `init` (once per process); `std.llvm.ir` (linear `Context`, `MemoryBuffer`, `Module`, `Builder`; `parse_ir`), `std.llvm.target` (linear `TargetMachine`, `emit` with frame sizes, host CPU), `std.llvm.passes` (charmi0's pipelines); no `@link`: linked with `tools/llvm_config.py`'s words (decisions D-470..D-479) |

### 7.6 Packages, directories and imports

Module paths mirror the directory tree under a source root, and every import is absolute, as in Java. One file is still one module. This section supersedes the import rules of 7.3 (relative `./` imports and `mod.charmi` are removed).

**Source roots.** A package is a directory with `charmi.toml`; its source root is `src/` (configurable with `[source] roots = ["src"]`). Without a `charmi.toml` above the input file, the input file's directory is the source root. The standard library is the source root of package `std`; dependencies add their roots under their package name (see Dependencies below).

**Search path (classpath).** Besides its own roots, a package may list extra source roots in `charmi.toml` with `[source] path = ["../vendor/http/src", "../shared/src"]` (relative to `charmi.toml`), and the command line may add more with the repeatable `-I DIR` (alias `--path DIR`). Imports search, in order: the package's own roots, the `charmi.toml` path entries, the `-I` entries, the roots of the package's direct dependencies, then `std`. The first root containing the module wins; if a later root also has a module with that path, the compiler reports warning `N013` naming both files and the shadowed one is not compiled (a dependency's name never collides this way: it is `D008`, below). There is no environment-variable search path, so a build depends only on its files and flags (8.6); the exceptions are the package cache of git dependencies (below), whose location `XDG_CACHE_HOME` can choose and whose content is hash-checked, and the build cache (8.7), which lives in the same place, can be turned off with `--no-cache` and never changes a build's result.

**Module paths.** A module's path is its file path under the source root with `/` replaced by `.` and `.charmi` dropped: `src/net/http/client.charmi` is module `net.http.client`, in package `net.http`. A directory is a package, never a module. A file may begin with `package net.http`; if present it must name the file's directory (error `N010`). Files directly under the root have no package line.

```
hello/
  charmi.toml
  src/
    main.charmi          // module main: pub fn main
    net/
      http/
        client.charmi    // package net.http  ->  module net.http.client
        server.charmi
  tests/
    http_test.charmi
```

**Imports.** Every path is resolved against the search path above, in order, ending with `std`.

| Form | Brings into scope |
| --- | --- |
| `import net.http.client` | the module, as `client` |
| `import net.http.client as hc` | the module, as `hc` |
| `import net.http.client.Request` | the single `pub` item `Request` |
| `import net.http.client.*` | every `pub` item of the module (on demand) |
| `import net.http.*` | every module of package `net.http`, by its short name (on demand) |

**Conflicts (Java rules).** Two single-item imports of the same name are an error (`N011`), as is an import that clashes with a declaration in the same module. A single-item import shadows a name from an on-demand (`*`) import. A name supplied by two on-demand imports is an error only where it is used (`N012`, listing both sources).

**Visibility.** Items are private to their module by default; `pub(package)` makes an item visible to every module in the same package directory (Java's default access); `pub` makes it visible everywhere. Destructuring a linear type (4.1) is allowed in its defining module, across its package with `pub(package) destructure`, and everywhere with `pub destructure`.

**Cycles.** Import cycles between modules are allowed: names resolve lazily. Only cycles in constant evaluation are errors (`T018`).

**Dependencies.** `charmi.toml` lists them by path or git URL; the key is the package's `[package] name` with `-` written `_` for path dependencies, and it is the first segment of the module paths of its modules (`import http.client`); a module's path is that name followed by its file path under the dependency's `src/` (`src/http/parse.charmi` of dependency `http` is `http.http.parse`, which is how `charmi test` and the language server name it; a dependency that wants shorter names re-exports them from its root module, D-2790). A git dependency is also mounted under its reverse-DNS repository identifier derived from its canonical repository URL (`github.com/foo/http` -> `com.github.foo.http`, stripping `.git`, reversing host components, and sanitizing segments into valid Charmi identifiers: `import com.github.foo.http.client`), sharing the same module identity and build unit. Two dependency keys naming the same canonical repository URL unify under one MVS-resolved version, and transitive semver requirements behind pinned (`rev`, `tag`, `branch`) git dependencies participate in MVS resolution. If a local module clashes with a dependency's reverse-DNS identifier or its first segment (`src/com.charmi` vs `com.github.foo.http`), the local module wins per the search path above and emits `warning[N013]` naming both the local module and package identifier. An optional `[package] id = "com.github.foo.http"` in `charmi.toml` is checked against the dependency's repository URL; if they differ (forks or mirrors), the build still proceeds and emits `warning[D027]`. A dependency whose root holds a module of the package's own name (`src/http.charmi`, what `charmi new http --lib` makes) is imported by the name or repository identifier alone: `import http` and `import com.github.foo.http` resolve to module `http.http`, as `import http` is in the package itself (D-2022). A dependency must have `name` (a missing `version` is `0.0.0`, D-2020); `version = "1.2"` on the entry is a caret requirement on it. `[dev-dependencies]` have the same form and are visible only to modules of the package's own `tests/` root (also when such a file is built, checked or tested on its own); a name cannot be in both tables.

**The `charmi` command.** A package is made, built, tested and given dependencies with `charmi` (the compiler under the language's name, D-2018): `charmi new NAME`, `run`, `test`, `build` (into `target/<profile>/NAME`), `check`, `add`, `remove`, `tree`, `update`, `clean`; `charmi help CMD` lists a command's options. Diagnostics and results are also available as NDJSON events with `--json` (D-2023).

**Targets** (D-2431). A root `charmi.toml` may configure per-target overrides in `[targets."TRIPLE"]` (matching canonical triples or aliases such as `"aarch64-linux"`): `c_flags`, `link_args`, `static` (`true` / `false`) and `runner` (the command prefix used by `charmi run`, `charmi test`, `charmi fuzz` and `charmi bench` when executing `--target TRIPLE`). CLI flags (`--static` / `--no-static`, `--link-arg`) take precedence over target overrides, which in turn override `[build]`. Unknown keys or invalid field shapes in `[targets."TRIPLE"]` are `D004`; dependency manifests' `[targets.*]` tables are ignored.

**Profiles** (D-2027). A build uses a profile: `dev` (the default, `-O0`), `release` (`--release`, `-O2`), `small` (`--profile small`, `-Os`) or one the root's `charmi.toml` defines. A `[profile.NAME]` table holds `opt-level` (0, 1, 2, 3 or `"s"`), `debug`, `static` and `leak-check` (`true`, `false` or `"all"`), which mean what the flags `-O`, `-g`, `--static` and `--leak-check` mean; in a built-in profile's table they change it, a custom profile starts from the profile its `inherits` names (`dev` without one), and a built-in profile may not have `inherits`. A flag wins over its profile's setting and a profile's setting over the `[build]` table's; without `--profile` or `--release`, `-O2` selects `release` and `-Os` `small`. The executable goes to `target/<profile>/[<triple>/]`. A bad value, an `inherits` on a built-in, an `inherits` that names no profile or makes a cycle, and a name other than letters, digits, `-` and `_` are `D004`; an unknown key is a note. A dependency's profiles are ignored. The build cache (8.7) is keyed by the resolved settings, not the name.

```toml
[package]
name = "app"
version = "0.1.0"

[dependencies]
util = { path = "../util" }
http = { git = "https://example.org/http.git", tag = "v1.2.0", version = "1.2" }
fast = { git = "file:///srv/fast.git", rev = "9fceb02", version = "0.3" }   # or: branch = "main"

[dev-dependencies]
checks = { path = "../checks" }
```

A package sees its own source roots unprefixed, its direct dependencies by name, then `std`; imports resolve in the importing module's package, so a dependency's modules write `import client` for their own and cannot see the root package's modules or its other dependencies (`N009`, help "add `x` to `[dependencies]`"). A package name that equals a top-level module or directory of another source root seen unprefixed in the same view (the root package's roots, `[source] path` and `-I`; a dependency's own roots when it depends on that package), or a `[source] path`, `-I` or `tests/` root that overlaps a dependency's root, is `D008`, not `N013`. **Version requirements** (D-2050..D-2054, D-2420..D-2424). A dependency may be written as a string, `http = "github.com/foo/http@v1.4"`: the repository (`host/user/repo` is `https://host/user/repo`; a URL with a scheme or `host:path` is kept; `CHARMI_GIT_PROTOCOL=ssh|git|http` rewrites `https://` for the git transport while keeping the canonical URL as identity) and the lowest tag that works, `vX`, `vX.Y` or `vX.Y.Z` (at least that, of that major; `v1.4.2-rc1` names exactly that pre-release). Only tags `vX.Y.Z` and `vX.Y.Z-pre` count (ignored non-semver tags are shown by `charmi tree --verbose`). `charmi fetch` / `update` choose, per repository, the lowest tag that satisfies the highest requirement that the root and the chosen dependencies' own manifests make (minimal version selection: the result does not depend on the order of the manifests, and nothing newer is taken by itself; the manifest of each chosen tag is read too, until no new requirement appears); `charmi.lock` records the tag, commit and content hash, and a later fetch keeps the locked tag until a higher requirement or `charmi update` moves it. `charmi add` prints one `audit:` summary line when the newly added package uses `unsafe` or `extern`. `charmi tree --why NAME` prints every dependency chain (including `[dev-dependencies]`) from root to `NAME` with each edge's requirement; `charmi tree --outdated` reports newer tags from cached mirrors (`--check` refreshes mirrors online). `fetch --locked` fails (D018) instead of changing the lock; `--locked` on `build`, `check`, `test`, `run` and `tree` fails (D018) when `charmi.lock` is missing or out of date; builds read the lock, never run `git` and refuse a lock that does not cover the manifests (D018). Two majors of one repository are `D016`, a repository required as a pre-release and as anything else `D020`, a requirement no tag satisfies (or a repository with no version tags) `D017`, a tag that moved since it was locked the warning `W005` (the locked commit stays), and a moving `branch` in a library dependency's manifest emits warning `D026` (silent for the root's own `branch` entries). A requirement read from a dependency's manifest (not the user's own) that names a repository on this machine or a private network (`file:`, a path, `localhost`, loopback, private and link-local addresses, a name without a dot, `.local` / `.internal` and similar) is `D022` unless the user allowed the host (`charmi fetch --allow-host HOST`, `CHARMI_ALLOW_HOSTS`; `file` allows `file:` URLs). The members of a workspace add their requirements to the selection, so the one `charmi.lock` does not depend on which member is fetched. Git calls end after `CHARMI_GIT_TIMEOUT` seconds (default 900; 0: none) and a URL's password is never printed. The table form keeps `rev` / `tag` / `branch`. A build has one source per package name, breadth first from the root, a direct entry of the root overriding transitive ones; any other conflict, a cycle, a dependency with the root package's name, or a dependency with a missing or mismatched name or version is `D008`. A dependency's `pub(package)` items stay package-private, its `@embed_file` paths stay inside its own directory, its errors carry a note naming the package and its warnings are not printed; its `main`, `main-stack` and out-of-package `[source] path` are ignored, and its `[build] link_args` follow the root's.

**Workspaces** (D-2034..D-2037). Several packages share one `charmi.lock`, one `target/` and one set of profiles when a root `charmi.toml` has a `[workspace]` table: `members = ["crates/*", "tools/lint"]` lists them by path or glob relative to the root (`*` matches within one path segment; a glob keeps the directories that hold a `charmi.toml`), `exclude = [...]` leaves some out. The root may also be a package (`[package]` beside `[workspace]`); it is then a member too. A package finds its workspace by walking up to the first `charmi.toml` with `[workspace]`; it is a member when that table lists it, else it is on its own. The lock and `target/<profile>/[<triple>/]<member>` are beside the root manifest, path sources in the lock are relative to it, and only the root's `[profile.*]` tables count (a member's are ignored with a note). `build`, `run`, `check` and `test` take `-p NAME` / `--package NAME` (repeatable), `--workspace` and `--exclude NAME`; `tree` takes `-p` and `--workspace`, `clean` takes `-p`. Without them a command works on the package around the working directory, and at a root that is not a package on every member (`build` and `check` skip library members that are not named; `test` ends with a summary naming the failing member; `run` needs exactly one). `charmi new PATH` inside a workspace adds the path to `members` unless a glob already covers it. A member that does not exist or has no `[package] name` is `D008`, except under an active `git sparse-checkout` cone where a missing member directory excluded by the sparse cone is skipped with a `note:`; a member listed twice, two members with one name, and a member that is itself a workspace root are `D004`; a `-p` name that is not a member is an error listing the members. A path dependency of a member that lies outside the workspace is allowed, with a `note:` saying it is not a member (D-2038). `build`, `check` and `test` accept `-j N|auto` / `--jobs N|auto` and `CHARMI_JOBS` (D-2180, D-2450): a dynamic worker pool participates in a GNU make `fifo:` jobserver when present, stops scheduling new members after a failure unless `--keep-going` is passed (D-2181), and prints each member's output in member order. Member manifests are read once per pass and memoized in the build cache (`wsmeta`, D-2451), `-p NAME` loads only the manifests needed, and a clean workspace `charmi check` skips unchanged members via stat-validated input-log memos (`fastcheck`, D-2452) composing with `-j` and `--affected`. A dependency's `[workspace]` is ignored. `[workspace] fetch-limit = N` (non-negative integer in MiB; 0 disables) sets the per-repository fetch size cap alongside `CHARMI_FETCH_MAX` (default 500 MiB). `build`, `check` and `test` also take `--affected[=REV]` (D-2094): only the members that a change since REV (the merge base with it; default `origin/HEAD`, `main` or `master`; uncommitted and untracked files count; a shallow clone missing the base errors with a `= help:`) can reach, and the members that depend on them (`path` dependencies; dev-dependencies for `test`); a change to the root `charmi.toml`, `charmi.lock` or the standard library reaches every member, and `Affected: 3 of 41 packages (util, http, app)` is printed first. `charmi query members|deps|rdeps|why|affected` prints the same graph for scripts, one package name per line (`--json`: one object per line).
**Toolchain pinning** (D-2098). `toolchain = "3f9a1c07b2e4"` in the workspace root's `[workspace]` table (or `[package]` of a package on its own) names the compiler a tree is built with, by the first 8 to 64 lowercase hex digits of the identity `charmi --version` prints (`charmc HASH`); another form is `D004`, and the key is optional (without it nothing is checked or printed). `build`, `run`, `check` and `test` print `warning: this workspace pins toolchain A but charmi is B` (with a `= help:`) once and go on when the running compiler's identity does not start with the pin; `--locked-toolchain` or `CHARMI_LOCKED_TOOLCHAIN=1` (`true` and `yes` too) makes it an error, exit status 2, before anything is compiled; with `--json` it is a `diagnostic` event. `charmi toolchain show` prints `compiler HASH` and `pin HASH|none`; `charmi toolchain pin` writes the running compiler's identity into the root manifest, leaving every other byte. Installing a toolchain is future work (`docs/future.md`).

**Features** (D-2042..D-2046). `[features]` declares boolean features: `fast = []`, `tls = ["dep:rustls", "fast"]` (turns on the optional dependency `rustls` and the feature `fast`), `default = ["fast"]` (on unless `--no-default-features`; without a `default` entry nothing is on). A `[dependencies]` entry takes `optional = true` (its features are resolved only when a feature names `dep:NAME`), `features = [..]` (the dependency's features to turn on) and `default-features = false`. Features are additive: each package gets one set per command, the union of what the command line (`--features a,b`, repeatable; `--no-default-features`; `--all-features`, on `build`, `run`, `check` and `test`, for the root package) and every requirer asks for, its `default` included unless every requirer says `default-features = false`. Code reads them with `std.build.feature("tls")`, a compile-time `bool` (use it with `comptime if`): the answer is the calling package's, so a dependency sees its own features; `std.build.package_name()` and `package_version()` are its `[package]` values. A feature name a package does not declare is `D015` with the declared names, in code and on the command line; so are a list item that is no declared feature, `dep:NAME` of a dependency that is not optional or does not exist, and a feature that turns itself on through others; an optional dependency no feature names is warning `W004`. The build cache (8.7) keys the selection (sorted, so the order of `--features` does not matter). An optional dependency that is off (D-2047) can still be imported, but a use of it outside an untaken `comptime if build.feature(..)` branch is `D015` naming the feature that turns it on. `--features app/tls` selects a feature of a named package of the build; `-v` prints the selected sets; `charmi tree [--features]` marks gated edges and shows the sets; `charmi add NAME --optional --features a,b` writes the entry.

**Options** (D-2151..D-2155). `[options]` declares typed per-build values with their defaults, `max_players = 20`, `verbose = false`, `motd = "hello"`: the type is the default's (a boolean, a whole number or a one-line string; anything else is `D004`). `--option NAME=VALUE` (repeatable, on every command that compiles; `--option PKG/NAME=VALUE` for another package of the build; the last value of a name wins) sets one; it is checked against the declared type. Code reads it with `std.build.option(T, "name")`, a compile-time constant of type `T` (`bool`, an integer type that holds the value, or `[]u8`) that answers for the calling package. `D023` covers an undeclared name (`option `max_playes` is not declared in charmi.toml`, help "did you mean `max_players`?  options are: ..."), a `T` that is not the option's type, a number that does not fit `T`, and a bad `--option` (unknown name or package, a value of the wrong type, no value). `std.build.profile()` answers `Profile.Debug` (`-O0`), `Profile.Release` (`-O1` to `-O3`) or `Profile.Size` (`-Os`). The build cache keys the `--option` values (sorted, last value of a name) and the profile through the optimisation level; the manifest's defaults are inputs of the compile. Options are not features: a feature is a name that unifies by union across requirers, an option has a type and one value per package per build.

**Build artifacts** (decision comptime-artifacts). `std.build.emit(comptime path: []u8, comptime bytes: []u8) void` records a file computed at compile time (a man page, completions, a default config file, usually from the program's own types); `charmi build --emit-artifacts` writes the compile's artifacts below `artifacts/` beside the executable (`target/<profile>/[<triple>/]artifacts/`), or below `DIR` with `--emit-artifacts=DIR`, plus `.manifest` listing them one per line (a path is where the file goes below the install prefix, `share/man/man1/NAME.1`, `etc/NAME/NAME.toml`: `charmi package` copies `target/release/artifacts/` into the archive as it is); the next write removes a file the old manifest lists and the build no longer emits. Without the flag nothing is written. The program never runs, so a cross build gets its artifacts. In run-time code the arguments must be compile-time values (`C008` otherwise) and the call records when it is checked, once per instance of a generic; in a `comptime` block it records when evaluated, once per loop round. Every function is checked, so one no one calls still records; a generic never instantiated (or its pre-check) and an untaken `comptime if` branch record nothing. `path` is relative, of `/`-separated names of letters, digits, `_`, `-`, `.`, `+` and `@`, none empty or starting with `.`, at most 200 bytes; another `path`, or other bytes at a path the compile already emitted, is `D033` (the same bytes again are one artifact). The build cache (8.7) stores the artifacts with the `build` entry whether or not they were asked for, so `--emit-artifacts` is not part of the key and a hit writes them.

**Lock and cache.** `charmi fetch` resolves every git dependency to a commit, fills the package cache (`--package-cache DIR`, default `$XDG_CACHE_HOME/charmi/pkg`; it is not the compiler cache, is never evicted and `CHARMI_NO_CACHE` does not disable it) with a read-only copy of the commit's files (symbolic links, submodules, unsafe or over-long file names and a top-level `.charmi-pkg`, the cache's marker, are refused), and writes `charmi.lock` (`version = 2`, reserving optional `id` and `key_fingerprint` fields; `charmi fetch` upgrades `version = 1` locks with a note on stderr) beside the root manifest: every package, the commit and a `sha256:` hash of the files for git ones, sorted. `fetch` keeps the locked commit of an entry whose URL and ref are unchanged; `charmi update [NAME...]` re-resolves `tag` and `branch` entries first (and `update NAME@TAG` moves to an explicit tag); a `rev` names a commit by its hash prefix, never a branch or tag spelled like it; `--offline` uses only mirrors already cached and `--verify` rehashes the cache. `charmi vendor [DIR]` copies resolved git dependencies into `DIR` (default `vendor/` beside the workspace root's `charmi.lock`, omitting `.charmi-pkg`) plus `vendor/charmi-vendor.txt`; re-running is idempotent and removes the directories of packages the previous `charmi-vendor.txt` listed and the lock no longer has, never another entry, and a non-empty `DIR` without `charmi-vendor.txt` is refused (D-2530).  A lock `name` that is not a package name (one plain file name, D-107) is `D009`. `build`, `run`, `check`, `test` and the language server never use the network and never write the lock: when `vendor/charmi-vendor.txt` matches the locked package's URL, commit and hash, builds read `vendor/<name>` without touching the package cache (re-hashing its files against `D009`); otherwise a git dependency that is not in the lock, whose lock entry is stale, or that is not cached is `D009` ("run `charmi fetch`"); `--locked` on `build`, `run`, `check`, `test` and `tree` fails with `D018` if `charmi.lock` is missing or out of date; path dependencies are read live. `charmi test` runs the root package's tests only.

**Audit policy.** `[audit] allow_unsafe = ["http", "com.github.foo.http", "main", "net.http.*"]` in the root's `charmi.toml` lists the dependencies (by short name, reverse-DNS `id`, declared `[package] id`, or `std`) and the modules (own modules by their path, a dependency's as `name.module` or `id.module`; `prefix.*` takes the module `prefix` and everything below it) in which `charmc audit --deny-unsafe` accepts `unsafe`; the default is `["std"]`. Only the root package's table counts: a dependency's `[audit]` is ignored whole, even a malformed one or one with keys this compiler does not know. In the root's, a malformed table, a value that is not a list of names, or an unknown key is `D004`. The command is described in 7.1.

**Entry point.** `charmc build` inside a package builds module `main` (`src/main.charmi`) unless `charmi.toml` sets `main = "app.cli"`. `charmc build FILE` still works and uses the source roots of the package enclosing `FILE`.

**The process allocator.** `env.allocator()` is the platform's C allocator by default: `malloc` (`posix_memalign` above `max_align_t`) and `free_sized` where the target's `<stdlib.h>` declares it, else `free` -- LLVM-libc's (Scudo, or std's correctness allocator with `--c-malloc=charmi`) in a static build, glibc's or macOS's otherwise; failure is `AllocError.OutOfMemory`, never an abort. `env.alloc_stats()` counts its blocks (striped counters; exact while no allocation is in flight). With `--leak-check` (or `=all`, or `[build] leak_check`) it is instead std's **correctness allocator**, the process `heap.Gpa`: every live block on a list, double and foreign frees counted in `bad_frees`, freed blocks poisoned (`0xdd`) (decisions D-519..D-523).

**C sources** (D-2058..D-2064). `[build] c_sources = ["src/*.c", "vendor/**/*.c"]` (paths and `*` / `**` globs relative to `charmi.toml`, matched in name order) names C files that the link's C compiler (`$CC`, else `zig cc` on cross targets when on PATH, else clang, else cc) compiles with `-fPIC`, `-O2` (`-g` with `-g`), the package's `c_include = ["include"]` as `-I` and `c_flags = ["-DX=1", "-std=c11"]` (`-D`, `-U`, `-std=`, `-O`, `-g`, `-W`, and a short list of `-f` flags; anything else is `D004` with a help) and links into the program; `--static` (including `--target aarch64-linux`) compiles against `-isystem <llvm-libc>/include`, while `wasm32-wasi` is refused (`D019`); the Charmi side declares them with `extern "c"`. `[build] system_libs` (and `[build.system_libs.NAME]`, `[targets."T"] system_libs`) was removed because Charmi links statically: it is `D004`, with the help to vendor the library (`third_party/deps.toml`) or link its static archive with `link_args`. Every path stays inside the package (not absolute, no `..`: `D019`), a dependency's C sources and libraries are built the same way, and a package without these keys builds exactly as before. `charmi audit` lists each package's `c_sources` and `[[build.generate]]`. `D019`: a pattern that matches no file, a C file that does not compile (the compiler's output is a note). Each C file's object is a build-cache entry (8.7, namespace `obj`) keyed by the file, its flags, the target, the optimization level and the C compiler, and holding the headers the compiler read with their hashes, so an edit of the file, of a header, of a flag rebuilds that file and nothing else; the link is redone every time.

**Generators** (D-2266..D-2269, D-2310, D-2311). `[[build.generate]]` entries (`name`, `module`, `inputs`, optional `limit_steps`) declare Charmi functions that run before the compile, in dependency order and then manifest order. `module` is a module of the package whose `pub fn generate(comptime input: std.build.gen.GenInput) void` reads the declared files (`input.read("data/x.csv")`; globs in `inputs` are relative to `charmi.toml`, matched in name order, `D024` when one matches nothing or leaves the package) and writes output files with `std.build.gen.write(name, data)`; the outputs are the modules of `target/gen/NAME/` (`target/gen/.deps/<pkg>/NAME/` for dependencies), a source root of the package that the generators after it and the package itself import by file name (`std.build.gen` also provides `HEADER`, `line_count`, `line`, `part_count`, `part`). The function runs in the compiler's comptime evaluator, in a child compile with an empty environment: no clock, environment, network or process, no `@embed_dir` (`D024`), no `@embed_file` outside `inputs` (`D024` "generator read `PATH`, which is not in its inputs"), and a shared step quota `limit_steps` across the compile (default 100000000; `@set_eval_quota` cannot raise it). A failure is `D024` with the generator's name and primary error (`gen.fail(msg)`, a compile error, a quota, no output, a bad or clashing output name), and removes stale outputs from `target/gen/NAME/`. Each run is a build-cache entry (8.7, namespace `gen`) keyed by the generator, its quota, the input files' hashes, directory listings of input globs, and the compiler, and validated against the hashes of the sources the run read, so an unchanged generator costs no compile; a replayed `build` entry notices an edit of an input or a source. Dependency generators run in the same sandbox (no access to the root's files), and this is why Charmi has no `build.rs`.

**Leak check.** `charmc build|run --leak-check`, or `[build] leak_check = true` in `charmi.toml` (the flag wins): the process allocator is the correctness allocator, and after `main` returns `Ok` the start-up checks that it has zero live allocations, otherwise it prints `error: N allocations (B bytes) still live at exit` and exits 1; `process.exit` skips the check (decisions D-255). `--leak-check=all` (or `[build] leak_check = "all"`) also requires the allocator `--c-malloc=charmi` gives C code to have zero live blocks, else `error: N C allocations (B bytes) still live at exit` and exit 1; it needs `--c-malloc=charmi` (`D014` otherwise). Plain `--leak-check` never counts C allocations: C libraries keep process-lifetime state on purpose (decisions D-512).

**Heap checking with Valgrind; AddressSanitizer** (decision sanitizers). `charmc build|run|test --valgrind` makes memcheck understand a static executable's heap: memcheck finds a heap by replacing `malloc` in a shared C library, which a static executable has none of, so a static `--valgrind` build gives C code std's allocator (`--c-malloc=charmi` is the default; `--c-malloc=scudo` is D014, as Scudo reserves more address space than Valgrind gives a program), and std's Gpa tells memcheck about every block it hands out or frees through Valgrind's client requests (the instruction sequence of `<valgrind/valgrind.h>`; no Valgrind header or library), its block tags no-access. std's process allocator (the C allocator, or the process Gpa under `--leak-check`), aws-lc and every other C library allocate from it, so `valgrind ./prog` reports their use-after-free, overflows and leaks; outside Valgrind the requests are no-ops and the program behaves the same. The executable stays static (no `LD_PRELOAD`, nothing loaded at run time). Linux x86_64 and aarch64 only (D014 for another target); a dynamic build uses the platform's `malloc`, which Valgrind replaces itself. Charmi code tells Valgrind about memory it manages itself through `std.valgrind` (decision valgrind-requests): `request(code, a1, a2, a3, a4, a5) usize` (`unsafe`) is valgrind.h's client request, issued only under `--valgrind` (0 outside Valgrind) and the constant 0 with no instruction otherwise and at compile time; the safe `running()` (a `bool`), `layers()`, `malloclike`, `freelike`, `resize_in_place`, `make_noaccess`, `make_undefined`, `make_defined` and `leak_check` name the common requests and take the bytes as a shared `[]u8` borrowed only for the call (never an address and a length; a request never writes them, so an allocator keeps writing through its buffer while a block is alive); the enum `Code` names the codes (`Code.DoLeakCheck as usize` for `request`). `--sanitize=address` runs AddressSanitizer's instrumentation over the program (`--emit-obj FILE` writes the instrumented object) and links compiler-rt's ASan runtime built statically against LLVM-libc (`tools/asan_rt_build.py`, `./x deps build asan-rt`; a missing entry is D012 naming it): a heap-buffer-overflow, heap-use-after-free or double free stops the program with ASan's report (exit status 1). The executable stays static (no `libasan.so`, no `LD_PRELOAD`, no `dlopen`): every intercepted C function is wrapped at link time (`-Wl,--wrap=NAME`), so the C library's own calls of `malloc` and `free` reach ASan's allocator too. The string, memory, allocation and thread functions and the POSIX I/O functions that take a caller's buffer (`read`, `pread`, `readv`, `preadv`, `write`, `pwrite`, `writev`, `pwritev`, `recv`, `recvfrom`, `send`, `sendto`) are intercepted. Each frame of a report names the function and its offset from the executable's own symbol table (`in f+0x1c (prog+0x34382)`), and with `-g` the file, line and column from its DWARF line table, in process (an `llvm-symbolizer` on `PATH` is asked for what that cannot answer). LeakSanitizer is on (`ASAN_OPTIONS=detect_leaks=0` turns it off): a block nothing points to at exit is reported with its allocation stack and exit status 1; it needs `ptrace` (not under `qemu-user`, `gdb` or `strace`). With `--leak-check`, std's leaks are reported by std's own check, once. Linux x86_64 and aarch64 only (D014 for another target). Any other `--sanitize=` value is a usage error.

**Static executables.** Every Linux executable is static: `charmc build|run|test` links the program statically against LLVM-libc built in full-build mode (8.3), with or without `--static` / `[build] static = true` (both accepted, nothing changes).  There is no dynamic Linux link: `--no-static`, `[build] static = false` and a `-gnu` target (glibc) are `D005` with a help ("drop `-gnu`"); macOS links only libSystem, dynamically, as every macOS program must (docs/decisions/unassigned/dlopen.md). `--llvm-libc DIR` or `[build] llvm-libc = "DIR"` (relative to `charmi.toml`) names the LLVM-libc install, else `$CHARMI_LLVM_LIBC`, else the cache `tools/llvm_libc_build.py` fills.  The aws-lc entry `std.crypto` links is found in the same cache (`tools/awslc_build.py` fills it; 8.3). `--no-pie` or `[build] pie = false` (the flag wins; `--pie` turns it back on) makes a static build a non-PIE executable instead of a static-PIE (8.3); on a dynamic Linux build it links with `-no-pie`; macOS executables are always position-independent, so `--no-pie` with a macOS target is a usage error; `--c-malloc=scudo|charmi` (also `--c-malloc V`) or `[build] c-malloc = "scudo"|"charmi"` (the flag wins; default `scudo`) chooses the allocator behind C's `malloc` family in a static build (8.3), `charmi` in a dynamic build is `D014` (on purpose: interposing the platform's `malloc` from the executable would also serve `ld.so`, every shared library and preloaded tool, decisions D-3130); a build setting is not an environment-variable search path in the sense above: it never changes what a compile reports, only whether the link finds its libc.

## 8. Compiler architecture and LLVM lowering

The self-hosted compiler `charmc` (Charmi, LLVM-C via FFI) was ported mechanically from the bootstrap compiler `charmi0` (Python 3.12 + `llvmlite`, deleted from HEAD, kept at the tag `charmi0-seed-1`); they shared one architecture.

### 8.1 Pipeline

1. **Lex** (`lexer`): source to tokens with spans; raw brace groups in argument position (6.4).
2. **Parse** (`parser`): recursive descent + Pratt parsing for expressions, to an untyped AST. Error recovery at item and statement boundaries; report up to 50 errors.
3. **Resolve** (`resolve`): build module graph from imports, scopes, name binding, hygiene contexts.
4. **Sema + comptime** (`sema`, `comptime`): type-check lazily starting from `main` and `pub` exports, evaluating comptime code with the interpreter, expanding macros, and creating monomorphized instances. Output: typed HIR per instance.
5. **Lower to CIR** (`cir`): Charmi IR, a control-flow graph of basic blocks per function. Locals are explicit slots; every move, borrow, copy, and field projection is an explicit instruction; `defer` and `?` are desugared into explicit edges.
6. **Check on CIR:** linearity (4.3), borrows (4.4), range analysis and no-panic obligations (5.2–5.3), recursion/call graph (5.5).
7. **Lower to LLVM IR** (`codegen`).
8. **LLVM optimize + emit object**, then **stack-bound check** (5.5) from the stack-size section.
9. **Link** via system `cc`.

A build cache (8.7) lets a compile skip the stages whose inputs have not changed; it never changes what a compile reports or builds.

### 8.2 CIR sketch

```
fn @push(%self: &mut List_u8, %x: u8) -> Result_void_AllocError {
bb0:
    %1 = load_field %self.len         : usize [0, isize.MAX]
    %2 = load_field %self.cap         : usize
    %3 = cmp eq %1, %2
    br %3, bb1, bb3
bb1:
    %4 = call @grow(%self)            // the allocator is read from %self
    switch_tag %4 { Ok => bb3, Err(%e) => bb2 }
bb2:
    %5 = make_enum Result.Err(move %e)  // a free u8 needs no disposal
    return move %5
bb3:
    ...
}
```

Every operand is tagged `move`, `copy`, or `borrow`, which makes linearity checking a plain dataflow over slots. Range facts are attached to integer values.

### 8.3 LLVM lowering rules

- All functions `nounwind`; never emit `mustprogress`, landing pads, or personality functions.
- Linear and free types lower identically; linearity is erased. No drop flags exist.
- Structs: LLVM named struct types (reordered by alignment unless `@repr(c)`). Enums: `{ tag, [payload bytes] }` with niche optimization for `?&T` and `?*T` (null = None).
- Slices: `{ ptr, i64 }`. References: plain pointers.
- Emit `add nsw/nuw` only when range analysis proved it; otherwise plain `add`. Same for `inbounds` GEPs and `exact` divisions. Attach `!range` metadata to loads of `Range` types and `llvm.assume` for proven facts.
- Signed division/remainder emitted only after the `MIN / -1` obligation is discharged (5.2).
- Shifts emitted with the amount masked unless proven in range.
- `@recursive` functions get a prologue comparing the stack pointer to a thread-local limit, returning `error.StackExhausted`.
- Debug info (DWARF) from checkpoint 2 onward: `DICompileUnit`, line tables, local variables.
- Target triple from host by default; `--target` flag (accepting LLVM triples or short aliases `aarch64-linux`, `x86_64-linux`, `aarch64-macos`, `wasm32-wasi`, placing outputs in `target/<profile>/<triple>/`; D-2271). Dynamic cross builds fall back to `zig cc` when `$CC` is unset; missing cross sysroots/caches (`aarch64-unknown-linux-llvm`, `wasm32-wasi`) can be inspected and pre-installed via `charmi target list|add|remove` and auto-install on `build --target` unless `CHARMI_NO_AUTO_TARGET=1` (D-2431). The target CPU is generic by default, so a binary runs on every machine of its architecture. `--cpu NAME` (`generic`, `native`, or an LLVM CPU name such as `x86-64-v3`) and `--target-features +a,-b` change it, and the result is visible to `std.target` (3.6). `native` is resolved to a concrete CPU and feature list when the build starts, so its output depends on the build host, unlike the default. Optimization levels `-O0` (default during development), `-O2`, `-Os`.
- **WebAssembly** (`--target wasm32-wasi`; also spelled `wasm32-wasip1`, `wasm32-unknown-wasi`): a WASI preview-1 module that a WASI runtime runs (`wasmtime run --dir . prog.wasm`), linked by the WASI SDK's clang against wasi-libc (`tools/wasi_sdk.py` installs the pinned SDK; without it the link is `D002` naming that command). Pointers are 4 bytes; `usize` and `isize` stay 64 bits (3.1) and cross the C boundary as `size_t` / `ssize_t` (an argument saturates, a result is extended). `main` runs on the module's one stack, sized from `--main-stack` at the link. The CPU is `generic` (no SIMD). WASI preview 1 has no threads, processes, signals or sockets: a call reached at run time (the call graph) from another module into `std.thread`, `std.net`, `std.event`, `std.fiber` or `std.crypto` (aws-lc) is `D005` at the call ("`std.thread` is not available on `wasm32-wasi`"), while importing one whose functions are not reached builds, and std.process's `spawn` and `kill` fail with `ENOSYS` at run time. Files go through the runtime's preopened directories (decisions D-1940..D-1947).
- **Static executables** (`--static`, `[build] static`, or a `--target` whose environment is `llvm`, e.g. `x86_64-unknown-linux-llvm`): a static position-independent executable (static-PIE: `ET_DYN` with no program interpreter and no shared library, loaded at a random address by the kernel, i.e. ASLR) for x86-64 or AArch64 Linux, linked with `-static-pie -nostdlib -nostartfiles` against LLVM-libc; the program's object is position-independent with local-exec thread-locals, and the executable starts at an entry the compiler adds before LLVM-libc's `_start`, which applies its `RELATIVE` relocations (RELA or RELR) and nothing else. A link that would need another relocation (an `ifunc`'s `IRELATIVE`, an absolute one) is `D012` with the help "build with `--no-pie`", and an input that is not position-independent fails the link (`D002`, help: rebuild it with `-fPIE` or build with `--no-pie`). `--no-pie` (or `[build] pie = false`) links the same object as a non-PIE `ET_EXEC` at a fixed address. Either kind makes its `PT_GNU_RELRO` segment read-only at start-up (there is no loader to do it). LLVM-libc is used in full-build mode (`crt1.o`, `libc.a`, the compiler-rt builtins; no `-pthread`, no `-z now`: there is no dynamic loader). LLVM-libc is the only static libc: there is no musl or glibc target (a `-musl` or `-gnu` Linux target is `D005`, help "use `--target x86_64-linux`") and `--static` never links glibc statically; macOS and Windows have no static executables (`D012`). `std.target.is_static()` is a compile-time `bool`. The LLVM-libc is built with a patch series of standard C and POSIX functions std needs (sockets, `stat` on x86-64, `clock_nanosleep`, `pthread_cond_*`, `posix_spawnp` and its attributes, POSIX.1-2024's `posix_spawn_file_actions_addchdir`, `getaddrinfo`, `sinh`/`cosh`/`tanh`; the one Linux extension is `eventfd`), so std calls the C library as in a dynamic build, and std itself calls C and POSIX first, makes no raw system call, and uses a Linux extension only for atomic close-on-exec descriptors and the event loop; what differs: `getaddrinfo` handles numeric addresses, `/etc/hosts` and DNS over UDP, with no name-service switch. A C function the program uses that LLVM-libc lacks is `D012` at compile time, naming its declaration. C code's `malloc` family (LLVM-libc's own users -- stdio, `opendir`, `strdup`, `getaddrinfo`, `posix_spawn` file actions, `atexit` -- and every linked C library: `libcrypto`, `@link`, `--link-arg` objects) is served by LLVM-libc's Scudo by default (`--c-malloc=scudo`); `--c-malloc=charmi` makes the program's object define the whole family (`malloc free calloc realloc reallocarray aligned_alloc posix_memalign memalign valloc pvalloc malloc_usable_size free_sized free_aligned_sized`, `mallopt`/`mallinfo`/`mallinfo2` and Scudo's extensions as stubs) over `std.heap.cmalloc`, a Gpa with its own state and lock, so the linker never takes Scudo (`env.c_alloc_stats()` counts it); the libc entry is the same either way. A C input that defines `malloc` itself then collides (`D002`). Charmi code's own allocations are the same with either value; dynamic builds keep the platform's `malloc` (decisions D-507..D-513). The libc comes from a pinned LLVM release (22.1.x, sha256-checked source), so a static executable's bytes depend on that cache entry's `VERSION` as well as on the flags (8.6). `std.crypto` works in static builds: a program that uses `std.awslc`, `std.crypto` or an `@link("crypto")` is linked with `libcrypto.a`, which `tools/awslc_build.py` builds from the pinned aws-lc source (sha256-checked) against the LLVM-libc entry in use (compiled with its headers only, no aws-lc source patched; what LLVM-libc lacked is in the patch series; only `libcrypto`, no `libssl`); a program without them links no aws-lc. No aws-lc entry for the libc in use is `D012` (`no aws-lc for <triple>`, naming the build command); `@link("ssl")` and `@link("dl")` are `D012`.
- The target's C headers: std reads and sets the C library's `errno` through a call of the function the target's `<errno.h>` expands `errno` to (`(*NAME())`: `__errno_location` with glibc, `__llvm_libc_errno` with LLVM-libc, `__error` on macOS); a spawn's working directory is set with `posix_spawn_file_actions_addchdir` where `<spawn.h>` declares it, else its `_np` form; and `struct stat`'s field offsets are those of the target's `<sys/stat.h>`. The compiler determines each from the headers -- running the target's C preprocessor, or compiling a probe to assembly, never linking or running it -- with the C compiler of the link, `zig cc` for a cross target it has no headers for, or the LLVM-libc install's headers for a static build, and caches the answers; `D013` when it cannot.
- The start-up maps the main thread's stack itself on every target (`mmap` with a `PROT_NONE` guard below it, `pthread_attr_setstack`), sized from `--main-stack`, so the `@recursive` limit is exact with every C library.
- `Vector(N, T)` is `<N x T>` (masks `<N x i1>`). Lane operations are LLVM vector instructions, and the vector methods (3.6) are the matching `llvm.*` vector intrinsics; no fast-math flags are ever set. A `@target_features` function, and every generic instance made from it, carries a `"target-features"` attribute holding the build's features plus its own. `std.hint.unreachable` lowers to a plain `unreachable`. std does not use `assume` or `unreachable`, the trap audit of optimized code skips programs that do, and at `-O0` the audit checks that every other `unreachable` follows a call that never returns.

### 8.4 Repository layout

```
charmi/
  std/                # standard library in Charmi
  tools/              # llvm_libc_build.py (the LLVM-libc cache for --static), awslc_build.py (libcrypto.a for it), llvm_libc_probe.py, ci_static.sh, target_smoke.sh,
                      # staticlink.py / cheaders.py (their ELF / archive / C header readers), bootstrap_diff.py (where two bootstrap stages differ)
  scripts/bootstrap.sh  # stages 1-3 of the bootstrap (8.6)
  rt/                 # tiny C shim only if needed (entry point, syscalls), later replaced
  tests/
    run/              # *.charmi with // expect-output: blocks
    reject/           # *.charmi with // expect-error: L001 at line N
    run_tests.py
    charmc/           # charmc's own tests: the dump goldens, the tools' goldens, the bootstrap corpus
  charmc/             # the compiler and its tools, self-hosted (Charmi; phase 8): `charmc build|run|check|test|fmt|audit|bindgen|fetch|update|cache|lsp`
    charmi.toml
    src/              # main.charmi, cli.charmi, lexer.charmi ... codegen.charmi, sema/
      fmt.charmi  fmt/            # charmc fmt: the formatter (syntax only: lexer in trivia mode + parser)
      audit.charmi                # charmc audit (7.1)
      bindgen.charmi  bindgen/    # charmc bindgen: C headers to Charmi bindings through libclang, loaded at run time
      lsp/                        # charmc lsp: the language server (docs/lsp.md)
  bootstrap/charmc.wasm.gz  bootstrap/wasm.c       # the wasm seed (the only seed) and its C interpreter (8.6)
  docs/decisions.md  docs/bootstrap.md
```

### 8.5 Diagnostics

Errors have a code, a primary span, optional secondary spans with labels, and a help line. Format like `rustc`: file:line:col, source excerpt with carets. Linearity errors name the value, where it was created, and the path on which it escapes. The test harness matches on error code and line.

Warnings have a code too and render as `warning[CODE]`; they never fail a build and do not count towards the error limit. The warning codes include `N013` (a module or reverse-DNS package prefix shadowed by an earlier source root, 7.6), `D026` (a branch dependency on a non-root package edge, 7.6), `D027` (`[package] id` differs from its repository URL's reverse-DNS id, 7.6), `M005` (a macro call with a brace argument used as a value in comptime code, 6.4), `W001` (an unused `E!T` in statement position, 5.1), and `charmi doc`'s `W006` (an intra-doc link that names no item) and `W007` (a doc comment's fenced code block that is never closed).

### 8.6 Bootstrapping plan

1. `charmi0` (Python 3.12 + `llvmlite`) compiled the full language and std; it was deleted from HEAD once `charmc` was self-hosting and its tools were ported (it stays at the tag `charmi0-seed-1`).
2. Port the compiler to Charmi as `charmc`, using `std.llvm` (LLVM-C bindings via `extern`).
3. **Stage 1:** `charmi0` builds `charmc` → `charmc1`.
4. **Stage 2:** `charmc1` builds `charmc` → `charmc2`.
5. **Stage 3:** `charmc2` builds `charmc` → `charmc3`. Require `charmc2` and `charmc3` to be bit-identical (deterministic output: sorted symbol emission, no timestamps, stable hashing).
6. Once stable, `charmi0` was frozen and later deleted; new language features land in `charmc` only, and the seed tag stays able to build the latest release of `charmc` used as a bootstrap seed (or a checked-in older `charmc` LLVM IR / C-free bootstrap tarball replaces it). The freeze is the tag `charmi0-seed-1`, kept as history; docs/bootstrap.md describes the bootstrap path.
7. HEAD's `charmc` is always reachable from the one seed, the checked-in wasm seed (`bootstrap/charmc.wasm.gz`, D-3353): its commit (`bootstrap/charmc.wasm.txt`), run as a native stage 1, builds HEAD's `charmc`; before `charmc`'s source first needs something that commit cannot compile, the wasm seed is refreshed (`tools/wasm_seed.py`, D-1953).  The Python-rooted chain of `charmc-seed-N` tags that preceded it is retired; its tags stay in git as history.

Deterministic output means a build's bytes depend only on its sources, embedded files and flags. A static executable (8.3) also contains the LLVM-libc it links, so its bytes depend on that libc's cache entry as well: its `VERSION` names the pinned LLVM release and the build recipe, and the same entry gives the same executable. The same holds for the aws-lc entry a program that uses `std.crypto` links: its `VERSION` names the aws-lc release, the LLVM-libc recipe it was built against and its own recipe, and `libcrypto.a` is byte-identical across builds (`SOURCE_DATE_EPOCH` is set). `--c-malloc` is a build input like `--static`: `scudo` (the default) gives the bytes a build without the option gave, `charmi` other ones. The self-relocation entry of a static-PIE (8.3) is part of the compiler: it is generated by `charmi0` itself for the target, not taken from the libc's cache entry, so the same compiler gives the same bytes.

### 8.7 Build cache

`charmc` keeps five namespaces below `$XDG_CACHE_HOME/charmi/` (default `~/.cache/charmi/`; D-2023): `ast`, `check`, `obj`, `build`, and `gen` (phase 12h, generator outputs and source dependency logs; phase 12a introduced `obj` and `build`, decisions D-2000). Where an identity of the compiler is part of a key, it is the sha256 of the `charmc` executable, which links its LLVM statically (memoized per executable path, device, inode, size and times, so a compile does not read the executable whole); there is no build cache on a host where `charmc` knows no `struct stat` layout (Linux x86-64 and AArch64 and macOS AArch64 have one).

The cache is there so that a build whose inputs have not changed is not compiled again, and a rebuild does not repeat work whose inputs are the same. It is an optimisation only: **a compile with the cache reports the same diagnostics, exits with the same status, writes the same files (executable, `--emit-llvm`, `--emit-obj`, `--emit-deps`) and prints the same output as the same compile without it** (the `charmi` command's status lines, `Compiling NAME` on a miss, are written only to a terminal or with `--verbose`, D-2023), and the output stays deterministic (8.6). The cache holds the results of five kinds of work, in five namespaces below `$XDG_CACHE_HOME/charmi/`:

- `ast`: the parser's output for a source file that parsed without a diagnostic, for every root (the program's own modules, dependencies and `std`), keyed by the file's path as given and its text.
- `obj`: the object file LLVM makes from one LLVM IR text, with the frame sizes it reported (the stack check, 5.5, is judged from them), keyed by the IR text and everything LLVM's output depends on (the optimisation level, `-g`, the target triple, CPU and features, the LLVM version).
- `build`: a whole compile: the diagnostics it reported, the facts the back end needs to finish (the `obj` entry of its object, the `@link` libraries, the stack bound, the names of the `test` blocks, the list `--emit-deps` writes) and the *input log*. A hit replays the log first; any difference is a miss. The link, and the files the command line asks for, are done again from the cached object.
- `check`: what the three CIR checkers (linearity 4.3, borrows 4.4, the no-panic obligations 5.2) did to each function: the diagnostics they reported and their changes to the CIR (the `errdefer` rewrite, the operations proven free of overflow or out-of-bounds). Each checker's entry for a function is keyed by a *fingerprint* of everything that checker can read when it checks the function: the function's whole CIR, every type it reaches (structure, linearity, layout attributes, the interfaces' members and view types), the signature of every function it calls or names, and every source span as its file, offsets and text. A function whose fingerprint is unchanged is not checked again, so editing one function's body checks that function again and leaves the rest of the program's entries in use; a function that reaches something the fingerprint does not cover is checked on every compile. A hit makes the same diagnostic reports as checking, so the error limit, the generic pre-check's `C003` and instance notes come out the same. One file per compile holds the entries it used. `CHARMI_DATAFLOW_CHECK=1` does not use it.
- `gen`: a `[[build.generate]]` run's output file names and bytes (phase 12h, D-2268) together with the compiler files and directory listings it depended on, keyed by the generator's name, module, `limit_steps`, compiler id, and input paths and sha256 hashes.

Name resolution, sema and comptime evaluation (and with them macro expansion and monomorphization) and lowering are not cached: their results depend on the whole program, and they are rerun whenever a compile misses `build`.

**What a `build` entry depends on.** Its key is everything the command line and the environment say: the compiler's identity, the optimisation level, `-g`, `--debug-prefix-map`s, the target (`--target`, `--cpu`, `--target-features`), `--main-stack`, `--leak-check`, `--pie` and `--c-malloc`, the `-I` roots in order, `--stdlib` and the standard library's directory, the package cache directory, whether the compile makes an executable, whether it is `check`, `build` or `test` (a test build is its own entry, with `charmi:test_main`, and so are its test files), the entry file as given and the working directory, the C compiler (`$CC`, else `clang` or `cc` on `PATH`: the program `PATH` finds, by its real path and size, not `PATH` itself), and the environment variables `CHARMI_MAX_NESTING`, `CHARMI_STDLIB`, `PKG_CONFIG_PATH` and the C compiler's header search variables (`CPATH` and kin). A static build (`--static`) has no `build` entry yet (its link checks read the program's CIR), nor does `build --variants` (its sets share one front end; each set's object still comes from `obj`). The output path, `--emit-llvm`, `--emit-obj`, `--emit-deps` and `--link-arg` are not in it: they name files written after the compile or arguments of the link. Its input log records every question the front end asked the file system, each with its answer: the sha256 of every file read (every module, every `charmi.toml`, `charmi.lock`, the embedded files of `@embed_file`, a git dependency's `.charmi-pkg` marker), whether each candidate path of an import exists and the names in each directory it listed (so a module added in an earlier root, or an `@embed_file` target created later, is seen), every `realpath`, whether a package-cache checkout still hashes to its locked hash, the symbols of each `@link` library the C compiler finds (the `N002` check, 7.2), and the facts the target's C headers give (the `errno` function, `struct stat`'s layout, D-457; through the C compiler, cached below `cheaders/` and checked against the headers' sizes and times). A compile that ran `git` is not stored. A compile that ended in an internal error (`I001`), an unreadable input (`D001`), an LLVM failure (`D002`), the recursion limit (`D003`), or a generator failure (`D024`) is not stored either.

**Entries are relocatable** (phase 12a2, D-2006): the same package in another directory, under another user's home or on another machine finds the same entries, so one account's cache can be copied, or kept by a CI job across checkouts in fresh directories, with nothing to configure.  The key, the input log and the `--emit-deps` list hold no absolute path: each path under one of the compile's *anchors* -- the package root (the directory of the nearest `charmi.toml` at or above the entry file, else the entry file's directory), the repository around it (the nearest directory with a `.git`), the standard library's directory, the package cache, the cache of the LLVM-libc and vendored libraries (`$CHARMI_LLVM_LIBC_CACHE`) and `$HOME`, each as found and as its real path -- is stored relative to that anchor, and a hit asks the log's questions again under this compile's anchors; paths given relative to the working directory (`../mylib`) stay relative, so the working directory's place in the package is part of the key.  A compile is reused only where the anchors it names are the same directories (its entry is *pinned* to them; a path below the package root pins the package root, not the `$HOME` around it, D-2803) when its output names an anchor's directory (as written, or in LLVM's escaped spelling `\C3\A9`) (a diagnostic with an absolute path, the source directories `-g` writes unless `--debug-prefix-map` maps them away, a path in a constant), when comptime code can see one (`span.file` of a file named by an absolute path: an absolute entry file, `-I` or `[source] path` root), or when a file it read names one (an absolute path in `charmi.toml`).  Every entry is kept twice, shared and for its own checkout, so checkouts whose files differ (two branches) each keep their last compile.  A directory listing is part of the log, so a stray file in a source directory (an editor's swap file) is another input.  A cache directory is used only by the user who owns it (below): "shared" means copied or reused by one account, not one directory for several users; a pinned entry's diagnostics and object hold the paths the compile wrote.

**Where it lives and how far it is trusted.** The directory is created with mode 0700 and is used only when the user owns it (a cache directory owned by anyone else is neither read nor written). Entries are written to a temporary file and renamed, so concurrent compiles each leave a whole entry; an entry that is truncated, corrupt, of another format or filed under the wrong key is ignored and written again, silently. The cache is as trusted as the compiler itself: an `obj` entry is machine code that is linked. It holds at most 1 GiB (`CHARMI_CACHE_MAX=SIZE`: a whole number, optionally with `K`, `M` or `G` (any case), or with one of them a decimal such as `1.5G`, rounded down; `0` for no limit; anything else means the default, which `charmc cache stats` points out): a process that stored something removes the least recently used entries, by modification time (a hit refreshes it once an hour), down to 75% of the limit, at most every thirty seconds and not while another process is doing so. The package cache of git dependencies (7.6, `pkg/` in the same directory) is never touched by it.

`--no-cache` (or `CHARMI_NO_CACHE` set to anything but empty, `0`, `false`, `no` or `off`, any case; D-2801) reads and writes nothing. `CHARMI_CACHE_ONLY=obj,build` (a test switch) uses only the namespaces it names. A hit prints nothing of its own (the output is the compile's); `--explain-cache` (`build`, `run`, `check`, `test`; D-2802) adds lines to stderr and changes nothing else: per compile `cache: FILE: hit`, `cache: FILE: miss: WHY` (the first input of the entry's log that changed, as ``the file `src/a.charmi` changed`` or ``the modules in the directory `src` changed``, `no entry (...)`, or what the entry is pinned to), then `stored`, `stored, pinned to the package root (what it wrote or read names them)` or `not stored: WHY` (it ran git, it reported `I001`, ...), or `cache: FILE: not used: WHY` (`--no-cache`, `CHARMI_NO_CACHE is set`, a `--static` build, the directory's owner ...), and a `CHARMI_CACHE_MAX` that is not a size; `CHARMI_PHASE_TIMES=FILE` counts `build_hits`, `build_misses`, `obj_hits` and `obj_misses`. `charmc cache dir` prints the directory, `charmc cache stats` the limit, the files and bytes per namespace and the total the limit counts (and why, if the directory is not used), `charmc cache clean [--dry-run]` reports the files and bytes it removes (would remove) and removes everything but the package cache (with the C header facts in `cheaders/` and the compiler's memoized hash in `compiler/`). The language server (docs/lsp.md) reads and writes no entry (12a; the `ast` and `check` entries it will use are 12b's).

**Remote cache** (phase 12l, D-2090..D-2093). A team or CI can share entries through a server or a shared directory: `[cache] remote = "URL"` in the workspace root's `charmi.toml`, or `CHARMI_REMOTE_CACHE=URL`, which wins (`https://HOST/PATH`; `http://` only to this machine (`localhost`, `127.x.x.x`, `[::1]`); `file:///DIR`) makes a local miss ask `URL/<ns>/<key>` (`obj`, `build`, `check`), whose body is the local entry byte for byte; any server that returns what was `PUT` works. An entry from the remote is used only when its header names the namespace, format and key asked for and its payload matches its sha256; one that does not is a warning and a miss. Reads need no flag; uploads only with `--remote-cache-write` or `CHARMI_REMOTE_CACHE_WRITE=1` (what CI on the protected branch sets): the entries a command stored, a `build` entry only for a compile that succeeded. A remote that fails (unreachable, a timeout, an HTTP error, an entry over 256 MiB) prints one `warning:` per command, is off after two failures, and never fails the build; `--no-remote-cache` or `CHARMI_NO_REMOTE_CACHE=1` bypasses it, `--no-cache` bypasses it with the local cache. A bearer token comes from `CHARMI_REMOTE_CACHE_TOKEN`, other headers from the file `CHARMI_REMOTE_CACHE_HEADERS` names, never from `charmi.toml` (a credential key in `[cache]` is D004); a URL with a user name, password or query is refused, and messages name the remote without them. Bad settings are refused (exit 2, `error:` with a `= help:`) before a compile. Trust rests on the writers: a remote hit is what a trusted writer produced for exactly these inputs and this compiler, so only CI holds the write credential. `charmi cache verify [--sample N|--all]` rebuilds a random sample (default 20) of the `build` and `check` commands whose remote hits this machine recorded, with an empty cache and no remote, and compares every entry they took from the remote with the rebuilt one byte for byte (a `build` entry from the part after its input log); a difference is printed with the entry's name and both sha256 sums and exits 1: CI runs it on a schedule. `-v` adds `Downloaded N cache entries (SIZE)` before `Finished`. Without either setting nothing of this runs; the language server never uses the remote.

## 9. Example programs

These are normative: each must compile (or be rejected, where marked) once its features exist, and belongs in `tests/`.

### 9.1 Hello world

```
import std.env.Env
import std.io

pub fn main(env: Env) !void {
    defer env.finish()                                // consumes the linear Env at every exit
    env.stdout().println("Hello, {}!", "Charmi")
}
```

`io.println(out, "format", args..)` / `io.print` format like `fmt` (checked at compile time) and write to a writer
reference (Phase 11w, D-1824); `Stdout.println(x)` writes bytes or a formattable value (`fmt(..)`, a `Str`) and a
newline, and `fmt(..).write_to(w)` takes a writer reference or a `dyn io.Writer` (D-1829).  Strings: a literal is a
`Str` where one is expected, and `&"lit"` a `&Str` (`m.get(&"key")`, D-2748); `==`, `<` and the other orderings (D-2747) and string patterns compare a `Str` and a `String` by their bytes, `==` also inside
tuples, arrays and options (D-1822, D-1823, D-1829); `Str` and `String` share one method name per operation (D-1825).  `x.len` on a struct with no visible `len` field and a `len(self)` method is `x.len()`, so `xs.len` is the length of
slices, arrays and std's containers alike (D-1828).

Checkpoint 1 uses a reduced form with no std: `extern "c" { fn puts(s: *u8) i32 }` and `pub fn main() i32`.

### 9.2 Linearity: accepted and rejected

```
const Ticket = linear struct {
    id: u32,

    pub fn new(id: u32) Ticket { Ticket { id: id } }
    pub fn redeem(self: Ticket) u32 {
        let Ticket { id } = self       // destructure: allowed in defining module
        id
    }
}

fn ok() u32 {
    let t = Ticket.new(7)
    t.redeem()
}

fn leaks(flag: bool) u32 {
    let t = Ticket.new(7)
    if flag { return 0 }               // error L001: `t` not consumed on this path
    t.redeem()
}

fn twice() u32 {
    let t = Ticket.new(7)
    let a = t.redeem()
    a + t.redeem()                     // error L002: `t` used after move
}
```

### 9.3 No-panic arithmetic and indexing

```
fn average(xs: []u32) ?u32 {
    if xs.len == 0 { return None }
    var sum: u64 = 0
    for x in xs {
        sum = sum.checked_add(x as u64)?       // ? on Option returns None
    }
    let n = xs.len as u64                       // range [1, isize.MAX] from the check above
    Some(u32.try_from(sum / n)?)               // division proven nonzero
}

fn third(xs: []u8) ?u8 {
    if xs.len > 2 { Some(xs[2]) } else { None }   // index proven in range
}

fn bad(xs: []u8, i: usize) u8 {
    xs[i]                               // error P005: index not proven in range
}
```

### 9.4 Comptime generics

```
fn max(comptime T: type, a: T, b: T) T {
    comptime if not T.kind_of.is_numeric() { @compile_error("max needs a number") }
    if a > b { a } else { b }
}

fn Pair(comptime A: type, comptime B: type) type {
    return struct { first: A, second: B }    // linear iff A or B is linear
}

const P = Pair(i32, Ticket)
comptime { std.meta.assert(P.linear) }
```

### 9.5 TCP echo server (threads)

`main` owns the `Env` and `serve` the listener and the handles. Each value gets a `defer` right after it is made, which releases it at every exit of its function (`?`, `return Err(..)`, the end; 4.6, 4.7). A `JoinHandle` is not disposable, so it is stored with `try_push`, whose failure hands it back, and released by draining (decisions D-241).

```
import std.net
import std.thread
import std.collections.List

pub fn main(env: Env) !void {
    defer env.finish()
    serve(&env)?
    Ok({})
}

fn join_all(handles: List(thread.JoinHandle(void))) void {
    let empty = for h in handles.drain() { h.join() }
    empty.free_empty()
}

fn serve(env: &Env) !void {
    var listener = net.TcpListener.bind(env.net(), "0.0.0.0:7777")?
    defer listener.close()
    var handles = List(thread.JoinHandle(void)).init(env.allocator())
    defer join_all(handles)
    loop {
        match listener.accept() {
            Ok(stream) => {
                let h = match thread.spawn(handles.alloc, 256 * 1024, fn |stream| () void { echo(stream) }) {
                    Ok(h) => h,
                    Err((e, f)) => {               // the closure comes back (4.7)
                        f()                        // serve this one on this thread
                        return Err(e)              // the defers run
                    },
                }
                match handles.try_push(h) {
                    Ok(_) => {},
                    Err((e, h)) => {               // the handle comes back
                        h.join()
                        return Err(e)
                    },
                }
            },
            Err(_) => break,
        }
    }
    Ok({})                                     // the defers join the handles, close the listener
}

fn echo(stream: net.TcpStream) void {
    var buf: [4096]u8 = [0] ** 4096
    var s = stream
    loop {
        match s.read(&mut buf) {
            Ok(0) | Err(_) => break,
            Ok(n) => {                         // n: Range(usize, 1, 4097)
                if s.write_all(buf[0..n]).is_err() { break }
            },
        }
    }
    s.close()                                  // TcpStream is linear: must close
}
```

### 9.6 Binary protocol fragment

```
// VarInt decoding without panics: bounded loop, checked shifts
pub fn read_varint(r: &mut Reader) ProtoError!i32 {
    var value: u32 = 0
    for i in 0..5 {                            // i: Range(u32, 0, 5)
        let byte = r.read_u8()?
        value |= ((byte & 0x7f) as u32) << (i * 7)   // shift amount proven < 32
        if byte & 0x80 == 0 { return Ok(value.bit_cast(i32)) }
    }
    Err(ProtoError.VarIntTooLong)
}

const Connection = linear struct {
    stream: net.TcpStream,
    state: enum { Handshake, Status, Login, Play },
    cipher: ?crypto.Aes128Cfb8,
    compression: ?u32,

    pub fn disconnect(self: Connection, reason: []u8) void {
        let Connection { stream, state: _, cipher, compression: _ } = self
        match cipher {                         // the cipher is linear too: free it
            Some(c) => c.deinit(),
            None => {},
        }
        var s = stream
        _ = send_disconnect(&mut s, reason)     // Result is free; ignoring it is allowed
        s.close()
    }
}
```

## 10. Checkpoint 1: a linear-checked native binary

Checkpoint 1 is done when `charmc run tests/run/*.charmi` compiles each program to a native executable through LLVM with correct output, and every program in `tests/reject/` fails with its expected error code. No comptime, no std, no generics yet.

**Scope:** integers (`i32 i64 u8 u32 u64 usize bool`), `void`, structs (free and `linear`), functions, `let`/`var`, `if`/`else` as expressions, `while`, `loop`/`break`, `return`, arithmetic with **wrapping ops only** plus comparisons, `extern "c"` functions, string literals as `*u8`, and the linearity checker.

### Setup

- [x] Create the repository layout from 8.4; `pyproject.toml` with `llvmlite` pinned; `charmi0` runnable as `python -m charmi0`.
- [x] `tests/run_tests.py`: discovers `run/` and `reject/` tests, parses `// expect-output:` and `// expect-error: CODE at line N` comments, reports pass/fail.
- [x] `docs/decisions.md` created.

### Front end

- [x] Lexer: all tokens in section 2 needed for scope, spans (file, line, col), comments, integer literals in all bases.
- [x] Parser: items (`fn`, `const` with struct types, `extern` blocks), statements, Pratt expression parser with the precedence table, struct literals with the `if`-head restriction.
- [x] Diagnostics module: coded errors, rustc-style rendering with source excerpt.
- [x] Name resolution within a single file.
- [x] Type checker for the scope: no implicit conversions except `comptime_int` literal to integer types; struct field access; method calls with `self: Self` / `&Self` / `&mut Self`; `&` and `&mut` creation and auto-borrow.

### CIR and checks

- [x] Lower typed AST to CIR (8.2) with explicit `move`/`copy`/`borrow` operands.
- [x] CIR printer (`charmc check --dump-cir`) for debugging and tests.
- [x] Kind computation: struct is linear if declared or has a linear field.
- [x] Linearity checker (4.3) emitting `L001`–`L008` (closures and `defer` come later).
- [x] Minimal borrow checker: `B001`, `B002` for locals within one function.
- [x] Destructuring restriction `L007` (single-file: only within the struct's own methods).

### Back end

- [x] Codegen from CIR to LLVM IR via `llvmlite`: functions, locals as `alloca` + `mem2reg`, structs, branches, loops, calls, extern calls.
- [x] All functions `nounwind`; no `mustprogress`; plain (non-`nsw`) arithmetic.
- [x] Object emission and link with system `cc` into an executable; `charmc run` builds and executes.
- [x] `--emit-llvm` flag writing the `.ll` file.

### Tests (minimum)

- [x] `run/hello.charmi` (via `puts`), `run/fib_iter.charmi`, `run/structs.charmi`, `run/methods.charmi`, `run/linear_ok.charmi` (9.2 accepted part), `run/wrapping.charmi`.
- [x] `reject/` cases for each of `L001` (early return, missing else branch, end of scope), `L002`, `L003`, `L004`, `L005`, `L006`, `L007`, `L008`, `B001`, `B002`, plus parse errors and type mismatches.
- [x] CI script runs the full suite; all green.

## 11. Roadmap after Checkpoint 1

Phases run in order; each ends with its tests green. Phase 6 is the "real-world capability" bar (sockets, threads, files, compression, crypto, C interop), and Phase 6.1 tests it with an example application; phase 8 is self-hosting.

### Phase 2: Full core language

- [x] All integer widths, `f32`/`f64`, `bool` ops, `char`/byte literals, `never` type.
- [x] Enums with payloads, `match` with exhaustiveness checking, nested patterns, `let` destructuring of tuples/structs/enums.
- [x] Tuples, fixed arrays `[N]T`, slices `[]T`, raw pointers and `unsafe` blocks/functions (7.1).
- [x] `?T` and `E!T` sugar over built-in `Option`/`Result`; `?` operator; explicit error enums (inferred sets come in phase 3).
- [x] `for x in` over arrays, slices, and integer ranges `a..b`.
- [x] `defer` (free-only, `L010`).
- [x] Multiple files and `import`; `pub` visibility; `L007` across modules; `pub destructure`.
- [x] Closures with explicit captures, linear closures, `L009` (3.3).
- [x] Full borrow checker with liveness (4.4), view types, `B003`, `B004`.
- [x] DWARF debug info; `-O2`.

### Phase 2.1: Java-style packages and imports

Runs after Phase 2 and replaces its file-relative imports with the package system of 7.6.

- [x] Source roots: find `charmi.toml` by walking up from the input file, honor `[source] roots`, fall back to the input file's directory; `std.*` resolves in the stdlib root.
- [x] Module paths from directories; optional `package a.b` line checked against the directory (`N010`); `package` becomes a keyword.
- [x] Absolute imports: module, `as` alias, single item, `.*` on a module, `.*` on a package; relative `./`/`../` imports and `mod.charmi` removed, with an error that suggests the absolute path.
- [x] Java conflict rules: duplicate single-item imports and import-vs-declaration clashes (`N011`), single-item imports shadow on-demand ones, ambiguous on-demand names reported where used (`N012`).
- [x] `pub(package)` visibility and `pub(package) destructure` (L007 across the package).
- [x] Import cycles accepted; constant-evaluation cycles still `T018`.
- [x] `charmc build|run|check` with no file builds the package's `main` module; `main = "..."` override in `charmi.toml`.
- [x] Multi-module test packages under `tests/run/` and `tests/reject/` for every import form and error; Phase 2 relative-import tests migrated.
- [x] Language server: definition, hover and references across modules; completion of module paths after `import`.
- [x] VS Code grammar: `package` keyword, import paths, `.*`.
- [x] Search path: `[source] path` entries and repeatable `-I DIR` / `--path DIR` roots, searched after the package's own roots and before dependencies and `std`; first root wins, warning `N013` for a shadowed module.

### Phase 2.2: The `??` operator

Runs after Phase 2.1 and adds the option-default operator of 5.1.

- [x] Lexer: `??` as one token; parser: precedence level 12 (below `or`), right-associative; double propagation written `(x?)?`.
- [x] Sema: `?T ?? T`, `?T ?? ?T` and `?T ?? never`, with the usual coercions on the right-hand side; a type error for `E!T` and non-option left operands (code recorded in `docs/decisions.md`).
- [x] Lowering: lazy right-hand side as a branch plus join, `merge_span` at the `??` token; linearity: the left operand is moved when `T` is linear, and disagreeing consumption in the right-hand side is `L003` at `??`.
- [x] Run and reject tests; `examples/` updated where `??` simplifies code; language-server and VS Code grammar support for the token.

### Phase 2.3: The pipeline operator

Runs after Phase 3 and adds the Hack-style pipeline of section 2 (Pipelines).

- [x] Lexer: `|>` as one token; parser: precedence level 13 (looser than `??`, tighter than `..`), left-associative; a leading `|>` on a new line continues the expression.
- [x] `_` topic references in the right-hand side (nearest enclosing pipeline); errors for a right-hand side without `_`, for `_` outside a pipeline (except `_ = e` and patterns), and for `_` inside a closure body.
- [x] Lowering through a hidden local, so linearity, borrows, range analysis and `?` apply unchanged.
- [x] Run and reject tests; `examples/` updated where pipelines read better; language-server and VS Code grammar support for `|>` and the placeholder.

### Phase 3: No-panic guarantees

- [x] Range analysis on CIR (5.2): intervals, branch narrowing, loop widening, `Range(T, lo, hi)` types.
- [x] Overflow obligations `P001`; wrapping/checked/saturating ops; `nsw`/`nuw` emission when proven.
- [x] Division `P002`/`P003`, shifts `P004`, indexing `P005`, slicing rules (5.3).
- [x] `as` restricted to lossless; `try_from`, `truncate`.
- [x] Call graph, recursion rejection `P006`, `@recursive(max_depth)` with stack-limit prologue.
- [x] Stack-size section parsing and per-entry stack bounds `P007`.
- [x] Inferred error sets `!T`.
- [x] Remove any remaining runtime traps from codegen; add a test that greps emitted IR for `llvm.trap`/`unreachable` reachable from safe code.

### Phase 4: Comptime and macros

- [x] Comptime interpreter over typed IR: integers, structs, slices, control flow, comptime allocator, eval quota `C002`.
- [x] `type` as a value; type constructors; memoized monomorphization.
- [x] Reflection (3.2), `comptime if`, `comptime for`, `@compile_error`, `@This`.
- [x] Generic linear pre-check `C003` (6.2).
- [x] `Tokens`, `Ast(K)`, `quote` with `$` splices and repetition (6.4).
- [x] Raw brace-group arguments: lexing, depth counting, `\{` `\}` `\\` escapes, strings/comments not counted, trailing brace argument; `M001`, `M002`.
- [x] Splicing in expression, statement, item, and type positions; hygiene; recursion limit `M003`; `@compile_error_at`.
- [x] `@embed_file("path")` (6.1): compiler-side read into a `&[N]u8` constant usable in comptime code; string-literal path relative to the calling file and confined to the package; `C004` for missing, unreadable or escaping paths; embedded files recorded as build inputs (`charmc build --emit-deps PATH`); tests include a comptime parser over an embedded table.
- [x] Interfaces (3.5): `interface { ... }` declarations with method signatures, embedding, default methods and associated constants; structural satisfaction with `C005` at the constraint site; `comptime T: I` constraints with bodies checked at the definition (`C006`); `T.satisfies(I)` in reflection.
- [x] `dyn I` (3.5): view types made by `dyn I(&x)` / `dyn I(&mut x)` with static function tables, upcasts to embedded interfaces, `C007` for methods not callable through the receiver, borrow-checked as views (4.4).
- [x] Tests: the 6.4 examples, nested-brace and escaped-brace cases, unterminated group, hygiene capture cases.

### Phase 5: Standard library, part 1

- [x] `std.mem`, `std.heap` (page, Arena, Gpa, FixedBuffer), `Box(T)`, `std.mem.Deinit` / `disposable` / `dispose`.
- [x] `std.collections`: `List`, `Map`, `Set`, `Deque`, `Slab`, `PriorityQueue`, with linear-aware APIs (`drain`, `remove` returning values), plain / `try_` ownership pairs, `deinit` of disposable elements, sort, `Map.entry`.
- [x] `std.str`: `String`, UTF-8 validation, comptime-checked `fmt`.
- [x] `Env` capability (7.3), `std.io`, `std.fs`, `std.process`, `std.time`.
- [x] `std.testing` with `test` blocks and `charmc test`; tests check for leaks automatically.
- [x] `std.math`, `std.hash` (SipHash, FxHash, CRC32; the SHA/MD5 hashes moved to `std.crypto`).
- [x] `linear dyn I` (3.5) owning a `Box(T)`, consumed exactly once through one of the interface's `self: Self` methods; `std.io` `Reader`/`Writer` and `Allocator` expressed as interfaces.

### Phase 5.1: Linear-aware `errdefer`

Runs after Phase 5. Removes the owner/worker split that `?` forces today in any function owning a live linear value (4.7).

- [x] `errdefer <call>`: an explicit call that runs only on the error exits of its scope (`?`, `return Err(..)`), counted by the linearity checker as the consumption of the values it names on those paths; normal exits still consume them explicitly. Rules for moves out of the named values, loops, nesting with `defer` (`L010`), hand-back errors (`try_push`) and inferred error sets, with codes recorded in `docs/decisions.md`.
- [x] An unused free `E!T` in statement position is warning `W001` unless written `_ = e`, so a bare `xs.push(1)` cannot ignore `AllocError` silently.
- [x] Standard library and `examples/` simplified where the split existed only for `?`; run and reject tests; language-server and VS Code grammar support.

### Phase 5.1c: `@satisfies` and variadic `fmt`

Runs after Phase 5.1 and 5.1b (`W001`) and before Phase 5.2, whose formatter lays out the new attribute and the variadic calls, and 5.3 (user decisions 2026-11-01).

- [x] `@satisfies(I1, I2, ..)` on a `struct` or `enum` type expression (3.5): checked once at the definition, or once per instance of a type function with interface arguments that may use its comptime parameters; `C005` at the attribute with one note per member, reported once; satisfaction stays structural. Codes recorded in `docs/decisions.md`.
- [x] Every std type documented as satisfying an interface declares it with `@satisfies`; an example and reject tests; language-server hover and diagnostics and VS Code grammar support.
- [x] Variadic macro parameters `comptime args: ..Ast(.Expr)` / `..Tokens` (6.4), and `fmt` written with one: `fmt("the child said: {} ({} bytes)", Str.from_utf8(said)?, said.len)`, with its expansion, checks and output unchanged.
- [x] The anonymous tuple syntax `.{...}` is removed: a parse error with a help naming `(a, b)` and the variadic call, and every use in `std/`, `examples/`, `tests/`, `editors/` and the docs rewritten.

### Phase 5.2: Formatter

Runs after Phase 5.1 and 5.1c, the last 5.x step before 5.3 (moved here from Phase 7, user decision 2026-10-31), so the standard library and `examples/` are formatted once their Phase 5 shape has settled.

- [x] `charmc fmt [FILE|DIR...]` (`--check`, stdin to stdout): one canonical, opinionated style with no configuration, in the manner of `rustfmt` and `gofmt`; the rules (indentation, line width, breaking and alignment, blank lines, trailing commas, imports) are recorded in `docs/decisions.md`.
- [x] Every comment and doc comment is kept, raw brace-group macro arguments (6.4) are left byte for byte, output is idempotent, and the parse tree is unchanged (checked by a round-trip test over every `.charmi` file in the repository); a file that does not parse is reported and left untouched.
- [x] Language server `textDocument/formatting` and range formatting, so the VS Code extension formats on demand and on save with no extra setup.
- [x] `std/`, `examples/` and `tests/` formatted; `./ci.sh` runs `charmc fmt --check`.
- [x] fmt plugins (decision fmt-plugins; `docs/tooling.md` "fmt plugins"): `std.syntax.Rule` lists in a Charmi module, named by `[fmt] plugins` in charmi.toml or `charmc fmt --rule FILE`, lint, forbid or rewrite matched calls, method calls (by name, or `.MethodOn("Option", "unwrap")` by the receiver's declared type), literals, imports, struct literals, field reads, `match`es over a type, `for` loop shapes, attributed declarations and functions, combined with `.All`, `.Any`, `.Not`, `.Inside` and `.InTest`; a dependency publishes rules with `[fmt] export` and a dependent names them `"dep:NAME"`; `// fmt-allow: NAME` silences one.

### Phase 5.3: Vectors and SIMD

Runs after Phase 5.2 and closes Phase 5, so the vector code in std is written once std's Phase 5 shape is settled and is formatted from the start. It comes before Phase 6, so 6e / 6f (zlib, crypto) can use vectors and `crc32c`. It adds no syntax.

- [x] `Vector(N, T)` (3.6): a built-in type constructor with the lane and shape rules, a target-independent layout (bit-packed masks), reflection (`TypeKind.Vector`, `T.child`, `T.lanes`), lane reads `v[i]` under `P005`, `get`, lane writes, and no lane addresses; codes recorded in `docs/decisions.md`.
- [x] Lane-wise operators: wrapping, bitwise, shift and comparison operators on integer lanes, IEEE arithmetic on floats, masks as `Vector(N, bool)`. Plain `+ - *` and unary `-` on integer lanes are `P001`, whose help names `+%`, `saturating_*` or `checked_*`; `/ %` only by a comptime divisor vector.
- [x] Methods: `splat`, `from_array` / `to_array`, `select`, `all` / `any` / `count` / `to_bits`, `shuffle` / `swizzle` with comptime-checked indices, `checked_*` (overflow flags OR-reduced into `?V`), `saturating_*`, the `std.math` and `std.math.float` operations lifted per lane, the `llvm.vector.reduce.*` reductions, and conversions; bounds-checked `load` / `store` on slices, with `unsafe` unchecked forms.
- [x] Comptime: the interpreter evaluates every vector operation lane by lane, identically to run time except for NaN payload and sign (D-270); tests run the same code at comptime and at run time and compare the results.
- [x] `std.target` (`TargetArch` / `TargetOs`, later extended by 6h), `--cpu` and `--target-features`, resolved once for checking, comptime and LLVM; `@target_features` functions and their generic instances; `std.arch.cpu_has`; `std.arch.x86` / `std.arch.aarch64` intrinsics that require their feature; `unsafe` calls into code with more features than the caller.
- [x] `std.hint`: `likely` / `unlikely`, `prefetch`, and the `unsafe` `assume` and `unreachable`; std uses neither `assume` nor `unreachable`, and the trap audit skips optimized programs that do.
- [x] `std.simd` slice helpers, tests at every optimization level, aarch64 runs under `qemu-aarch64`, checks that `-O2` IR contains vector instructions, an example, and language-server support.

### Phase 6: Systems capability

- [x] `@repr(c)`, `@export`, variadic externs, function pointers, `@link` (7.2).
- [x] `charmi bindgen` via libclang (can be written in Python first).
- [x] `std.net`: TCP/UDP, DNS, non-blocking sockets.
- [x] `std.event`: epoll (Linux) and kqueue (macOS). The epoll backend landed with `std.net` in 6c, kqueue with 6h (built and link-checked for macOS; not yet run on a Mac, decisions D-386).
- [x] `std.thread` (spawn with stack size, spawn hands the closure back on failure, scoped threads, linear `JoinHandle`), `std.sync` (`Mutex`, `RwLock`, `Atomic`, `Channel`), `Send`/`Sync` checks.
- [x] `std.compress` (zlib), `std.crypto` (AES-128-CFB8, AES-256-GCM, RSA via aws-lc FFI, secure random, constant-time comparison), `std.json`.
- [x] Cross-platform: Linux x86-64 and aarch64, macOS aarch64. Windows is optional (not in v1). Ticked on the IR, object, link and header-probe checks of every target and aarch64 Linux runs under qemu; macOS behaviour is unverified until `tools/target_smoke.sh` runs on a Mac (decisions D-383..D-386).
- [x] `std.fiber` (7.4): stackful fibers on `std.event` with a context-switch intrinsic for x86-64 and aarch64 (Linux, macOS), `spawn` with a P007-checked stack size and guard page, spawn hands the closure back on failure, closures may borrow through a linear `JoinHandle`, blocking-style `Conn` / `Listener`, cross-thread `Inbox(T)`; no async/await. Checklist: docs/checklists/phase6i-fiber.md.

### Phase 6.1: Example application — Minecraft server

Runs after Phase 6 and before Phase 7 (user decision 2026-11-01; earlier that day the same server was dropped from Phase 9 as a benchmark). It tests the language rather than the compiler: a long-running, networked, threaded and stateful program shows whether linear types, no panics and error values are pleasant to write at application scale before self-hosting freezes the design, and its write-up feeds design changes back. It is an example application, not a benchmark. A vanilla Java Edition client of one pinned release (1.21.1, protocol 767) can join and play on a flat world, but features stop once the language is exercised. The code lives in `examples/minecraft/`, a `charmi.toml` package (7.6) using only std, with no `extern` of its own; until std has TLS, online mode runs `curl` from `PATH` for the session-server check. Three slices: 6.1a covers the protocol, status and login (items 1–3); 6.1b covers configuration, play, the world, multiplayer and the tick thread (items 4–6); 6.1c covers persistence, bots, the load and soak tests and the write-up (items 7–9).

- [x] Protocol layer: VarInt / VarLong (9.6), strings, UUIDs, block positions, NBT (network and file forms) encode and decode, packet framing, the compression threshold (`std.compress` zlib) and AES-128-CFB8 encryption (`std.crypto`). Packet encode, and decode where a generated struct literal is feasible (else hand-written per packet), are generated at compile time from plain struct definitions (`T.fields`, 6.3, 6.4), with `Range` types for bounded fields. Packet IDs sit in one table module and every other version-specific number (data version, block-state, item and entity-type IDs, registry names) in one version module, both mirrored in `docs/minecraft-protocol.md`, so a version bump touches those two files.
- [x] Handshake, status (server list ping with MOTD and player count, via `std.json`) and login: offline mode first (UUID v3 from `md5("OfflinePlayer:" + name)` from `std.crypto.legacy`), then online mode behind a flag (RSA-1024 key exchange, the server hash from `std.crypto.legacy` SHA-1, session-server check over HTTPS).
- [x] An independent protocol test client (Python standard library only, under `tests/minecraft/`, checked against a vendored extract of minecraft-data) drives status, login, compression, encryption and malformed input in CI; a malformed packet disconnects only its own connection. Items 1-3 are slice 6.1a: docs/checklists/phase6_1a-mc-protocol.md, docs/minecraft-protocol.md.
- [x] Configuration and play states: registry data through the Known Packs mechanism, join game, chunk data for a flat world (paletted containers, heightmaps), keep-alive, player position and rotation, and chat.
- [x] Several concurrent players, block break and place broadcast, and entity tracking for players.
- [x] Tick loop at 20 TPS on its own thread, network I/O on a thread running a `std.fiber` scheduler with one fiber per connection (plain blocking-style code with `errdefer`; user decision 2026-11-01), and `std.sync.Channel` / `fiber.Inbox` between them; a console `stop` command (or end of input) kicks every player, joins every fiber and exits cleanly. Items 4-6 are slice 6.1b: docs/checklists/phase6_1b-mc-play.md, docs/minecraft-protocol.md (checked against the independent client; the user's check with a real 1.21.1 client is still to come, examples/minecraft/README.md).
- [x] World persistence in the Anvil region format, using `std.fs` and `std.compress`; `stop` saves the world first, and a restarted server serves the saved blocks.
- [x] Charmi bots for load: in CI, 10 bots for 20 s at `-O2` with `--leak-check`; by a manual script, 50 bots for one hour. Neither may crash or leak, and every `Connection` is disconnected explicitly.
- [x] Write-up `docs/minecraft-writeup.md`: where linearity and the no-panic rules helped or hurt, with code excerpts and line counts. Each pain point becomes a `docs/backlog.md` entry or a proposed spec change, which the write-up proposes but does not apply. Items 7-9 are slice 6.1c: docs/checklists/phase6_1c-mc-persist-bots.md (decisions D-420..D-423).

### Phase 7: Tooling

- [x] `charmi.toml` packages, path and git dependencies with lockfile.
- Formatter (`charmi fmt`): moved to Phase 5.2.
- [x] `charmc audit`: lists every `unsafe` block and macro-generated `unsafe`, and the FFI surface, by package, as text or JSON, with an `[audit]` allow list for `--deny-unsafe` and `--require-safety` (slice 7b: docs/checklists/phase7b-audit.md, decisions D-430..).
- [x] Language server (diagnostics, go-to-definition, hover types) — may wait until after self-hosting.
- [x] Incremental compilation cache keyed on module hashes.
- [x] Static executables via LLVM-libc: `--static` / `[build] static`, the only static libc (no musl target, never static glibc); std replaces the C functions LLVM-libc lacks (slice 7d: docs/checklists/phase7d-static-llvm-libc.md, decisions D-447..D-455).
- [x] Static-PIE (ASLR) by default for static executables: `--pie` / `--no-pie`, `[build] pie`; a self-relocation entry before LLVM-libc's `_start`, RELRO made read-only at start-up (slice 7f: docs/checklists/phase7f-static-pie.md, decisions D-501..D-506).
- [x] Charmi allocator for C libraries (`--c-malloc`): `--c-malloc=scudo|charmi`, `[build] c-malloc`, default Scudo; `--leak-check=all`, `env.c_alloc_stats()` (slice 7g: docs/checklists/phase7g-c-allocator.md, decisions D-507..D-513).
- [x] aws-lc on LLVM-libc: `std.crypto` (AES, RSA, random, constant-time comparison) works in `--static` builds; `tools/awslc_build.py` builds aws-lc's `libcrypto.a` and `libssl.a` from source against the LLVM-libc entry; aws-lc is the only crypto and TLS library (slice 7e: docs/checklists/phase7e-openssl-llvm-libc.md, decision D-459).

### Phase 8: Self-hosting

- [x] `std.llvm`: bindings to the LLVM-C API (`LLVMModuleCreateWithName`, builder, target machine, object emission), generated by bindgen then hand-wrapped in linear types (`Module`, `Builder`, `Context` must be disposed).
- [x] Port each `charmi0` module to Charmi in pipeline order, keeping the same CIR and error codes; run the shared test suite against both compilers. Evidence: every charmi0 module has its charmc counterpart (tests/charmc/check_port.py: 4,001 rows, 0 problems); the differential harness runs check, run and cir on every corpus case against both compilers (D-1372), and charmc passes the whole corpus (tests/known_failures.txt empty, 2026-11-09).
- [x] Recursive-descent parser and checkers use `@recursive(max_depth = ...)` or explicit work stacks. Evidence: charmc's self-build (bootstrap stages 2 and 3) runs the call-graph check on all of charmc and reports no P006: every recursive cycle is `@recursive(max_depth = ...)` or a work stack.
- [x] Deterministic output (sorted emission, stable hashing). Evidence: stage 2 and stage 3 of the bootstrap are byte-identical at -O0, -O2 and -O0 -g, and from a moved checkout (D-1363, D-1364); `./ci.sh --bootstrap` checks it on every gate.
- [x] Stage 1/2/3 bootstrap; `charmc2` and `charmc3` bit-identical (8.6).
- [x] Freeze `charmi0`; document the bootstrap path in `docs/bootstrap.md`.
- [ ] Post-bootstrap cleanup (user 2026-11-07): the parallel port left integration debt (TEMP shims and adapters with guessed interfaces, `sema/pending`, `stub*` and `temp8*` files, private copies of other slices' functions, `port-partial` markers, workarounds for linearity such as swapping arenas in and out). Once stage 2 and stage 3 match, remove it all and rewrite the worst of it as idiomatic Charmi rather than transliterated Python, with the bootstrap identity check and the parity suite as the regression net. charmc is the largest Charmi program, so friction found here feeds the ergonomics backlog. Checklist: docs/checklists/phase8zb-cleanup.md (written when bootstrap is reached).

### Phase 9: (removed)

Moved on 2026-11-01: the Minecraft server that was planned here as a benchmark was first cancelled, then brought back the same day as an example application in Phase 6.1. The number is kept so references to Phase 10 stay valid.

### Phase 10: Polish (ongoing)

- [ ] Better range analysis (interprocedural summaries for small functions).
- [ ] Async/await designed around linear futures, if event loops prove too painful.
- [ ] Windows target, WebAssembly target.
- [x] Getting-started documentation (`docs/getting-started.md`) and removal of stale `docs/llm.md` (user decision `cce61cd3`): concise "Charmi for Rust developers" mapping moved into `docs/getting-started.md` (11v, D-1813), with runnable examples checked by CI.
- [ ] Language reference and tutorial.
- [x] Port the language server and formatter to `charmc` (tooling lane 2026-11-09: `charmc fmt` D-1410..D-1418, `charmc lsp` D-1450..; docs/lsp.md, editors/vscode starts `charmc lsp`).

### Phase 11: Ergonomics

Starts when the feature freeze ends, after the post-bootstrap cleanup (Phase 8). It fixes the language and std friction measured on two real programs, the Minecraft server (`docs/ergonomics-minecraft.md`) and charmc itself (`docs/ergonomics-charmc.md`), in the order of the combined ranking in `docs/backlog.md` "Language ergonomics". Each slice passes CLAUDE.md's ergonomics gate: a design note with the comparison to other languages, readable diagnostics, before/after counts on charmc, std and `examples/minecraft`, formatter and language-server support, and an ergonomics review. A slice that charmc's own source uses cuts a `charmc-seed-N` first (`docs/bootstrap.md`). Index, dependencies, sizes and reserved numbers: `docs/checklists/phase11-ergonomics.md`; one checklist per slice beside it. Replanned on 2026-11-10 after an outside review (`docs/review-2026-11-10.md`, D-1602): escape analysis is inferred and moves up, annotations are designed with `std.wire`, four slices were added (11w, 11x, 11y, 11z) and partial borrows shrink to a measurement. Order after the running wave (11h, 11e, 11f, 11c, 11j): 11i and 11k, 11g, 11m, 11x, 11w, 11p, 11q, 11y, 11z, 11u, 11l, 11n, 11o, 11r, 11s, 11t, 11v.

- [x] 11a. Infrastructure: the error-code table owned by charmc, message-text checks in the test corpus, `tools/ergo_counts.py` and its baseline.
- [x] 11b. Small sugar: `Ok()` for `E!void`, `&[]` typed from the expected type, string-literal branches joined to `[]u8`, constructor arms typed from sibling arms, linear closure calls, warning W002 for a local shadowing an import alias.
- [x] 11c. `defer x.deinit()` for linear values, with `errdefer`'s named-value disarm rule on every exit.
- [x] 11d. Pattern tests: `e is PAT` as a boolean, and binding in `if` / `while` conditions with `and` chains.
- [x] 11e. `let PAT = e else { .. }`.
- [x] 11f. Error lifting on `?` and `return Err(e)` through `@from` on enum variants; variant constructors as function values.
- [x] 11g. `?` on an option in an `E!T` function through `@from(None)`.
- [x] 11h. `==` on payload-free enums, `?T`, slices and arrays; explicit enum discriminants.
- [x] 11i. String-literal patterns (phase A: the feature, D-1680, D-1681; phase B: migration).
- [x] 11j. `pub mut` fields: write access to a linear struct's fields from other modules, granted per field.
- [x] 11k. `distinct` numeric types with opt-in operator sets.
- [x] 11l. Typed ids: distinct ids with a niche (`?Id` in 4 bytes), `Arena(T, Id)`.
- [x] 11m. Inferred escape analysis: per-function loan summaries used at every call site, so a slice argument that a function only reads is borrowed for the call only; `@noescape` only where no body is visible (`extern`, `dyn`, `fn` values).
- [x] 11n. Flow facts through `List.len()`, signed-to-unsigned casts and `try_from`; `List` indexing; proven-index iteration.
- [x] 11o. Disjoint-field receivers (`self: &mut Self.{a, b}`): the go/no-go measurement after 11j and 11m; the feature only if it says go.
- [x] 11p. Comptime toolkit: `std.meta` string and type helpers, type match, `@compile_error` as `never`, an unshadowable reflection spelling.
- [x] 11q. Field and type annotations readable by reflection; a reflective struct constructor; `std.wire`, declarative binary protocols (packets as annotated structs, explicit varint kinds, byte order and limits, custom wire types, framing); `std.json` field renaming.
- [x] 11r. std: linear-aware option and result helpers, scoped locking with closures, `List.find` / `position` / `resize`, `std.ascii`, one constructor name.
- [x] 11s. std: composite map keys, `sort_by_key` / `sort_by_ctx` (capturing closures: `sort_by` takes a closure bound, D-2720; was deferred, D-1782), `meta.tag_name`, `fmt` into `List(u8)` and run-time widths.
- [x] 11t. std: allocating like an existing value, and `Shared(T)` for shared immutable data.
- [x] 11u. std: `std.cli`, an argument parser derived from structs: subcommands as enums of structs, library flag groups composed without globals, fully qualified flag names with compile-time collision warnings, typed values, flag > env > config file > default layering, generated help, man page and shell completions.
- [x] 11v. Docs and the re-study: the Rust mapping in `docs/getting-started.md`, `docs/idioms.md` without resolved "Awkward today" notes, counts after Phase 11.
- [x] 11w. Strings and printing: string literals coerce to `Str`, one method naming table across `[]u8` / `Str` / `String`, `==` and string patterns on every string type, one-line printing (`io.println`, a static `write_to`), `.len` on every container.
- [x] 11x. Closures and inference: closure parameter and result types from the expected `fn` type, an optional empty capture list, inferred error sets for closures, and a comptime type parameter inferred from a `T` / `&T` argument.
- [x] 11y. Stream pipelines (`std.pipe`): byte, frame and message layers composed in typed order (ciphers, framing, compression, translation), switched on mid-stream at a packet boundary, bounded and secure by default.
- [x] 11z. Network demos on `std.wire` and `std.pipe`: minimal HTTP/1.1, WebSocket and DNS servers and a port of the protobuf example, proving the two modules fit protocols other than Minecraft's.
- [x] 11aa. Language-server quick fixes and code generation (`docs/checklists/phase11aa-lsp-fixes-codegen.md`, D-1860..D-1867, D-2275..D-2279, D-2286, D-2360..D-2364, D-2500..D-2503): structured diagnostic fixes (`--error-format=json`), `charmc fix` / `charmi fix` (`--dry-run`) across files, packages and workspaces, linearity and borrow quick fixes (`defer`, `errdefer`, release before exit, `?T`, tuple patterns, duplicate/borrowed release removal, borrow/clone), recursive and fallible `Generate deinit` (`std.meta.release_fields`, containers, enums with tuple payloads), interface/match/struct/import/wire/format/hash generators, Phase 11 idiom refactors (`if .. is`, `let .. else`, `?` with `@from`, `==`), and changed-range formatting.
- [x] 11ab. charmc code generation that reads like what it generates: a function builder, named slots, shared entry code (`D-1880..D-1889`).

### Phase 12: The build tool

A first-party build tool as pleasant as Cargo (user request 2026-11-10; an independent review folded in, decisions D-2001). It turns the compiler-shaped command line into a package workflow without giving up what builds guarantee today: offline and reproducible from `charmi.lock` (8.6), caches that never change what a command reports (8.7), and no code from a dependency running at build time. The first measure of success is latency: an unchanged `check` or `build` reuses the whole compile, and an edited one re-checks only what changed. It absorbs `docs/future.md` "A better package management system" and "An HTML documentation generator". Index, dependencies, sizes, reserved numbers and the defaults chosen for the user's questions (the tool's name; v0 is Go-style git dependencies with no registry, D-2004): `docs/checklists/phase12-build-tool.md`; one checklist per slice beside it.

- [x] 12a. Build cache I: the `obj` and `build` namespaces of 8.7 in `charmc` (whole compiles and objects reused while every input is unchanged), `charmc cache dir|stats|clean`, `--no-cache`, the size limit, and CI judging every test case twice.
- [x] 12a2. Relocatable cache entries: no absolute path, user name or `$HOME` in keys and input logs; two checkouts of a package, or a copied cache, share entries (a compile whose output names its directory stays its own) (8.7, D-2006).
- [x] 12b. Build cache II: parsed files, a checked-std cache and the per-function checker entries, for a sub-second `check` after an edit.
- [x] 12c. The `charmi` command (charmc's binary under the language's name, D-2018): `--version`, `new`, `init`, `help`, `target/<profile>/`, `[package] edition` (part 1, D-2019); `clean`, `add`, `remove`, `tree`, editing `charmi.toml` with its formatting kept, Cargo-like status lines, `--json` (docs/checklists/phase12c-charmi-command.md); part 2 `add` / `remove` / `tree` / `update` / `clean` (D-2020..D-2022); part 3 status lines, `--json` (build, check, run, `--version`), `build/bin/charmi` on PATH, `~/.cache/charmi`, per-command usage (D-2023, `tree --json` D-2026; the gate open).
- [x] 12d. Profiles (`[profile.dev]`, `[profile.release]`, custom ones with `inherits`, `--release`, `--profile`, `-O1`, `-O3`) instead of flags (D-2027; docs/checklists/phase12d-profiles.md).
- [x] 12e. Workspaces: several packages with one lock, one cache and one build directory.
- [x] 12f. Features, optional dependencies and `std.build` (the manifest's features, profile, target and options at comptime: comptime is the build script).
- [x] 12g. Git dependencies by semver tag with minimal version selection (including transitive requirements behind pinned `rev`/`tag`/`branch` dependencies and canonical URL deduplication across local dependency keys), one major version per build (`D016`), reverse-DNS package identifiers (`com.github.foo.http` alongside local key, `N013` prefix shadowing, `[package] id` with `D027` mismatch warning, `[audit] allow_unsafe` by name or `id`), `vendor`, `--locked`, `tree --why|--outdated --check|--verbose`, `charmi.lock` v2 (`aliases`), `D026` library branch warning, `CHARMI_GIT_PROTOCOL`, `[workspace] fetch-limit`, `add` audit line, and LSP locked/vendored dependency navigation.
- [x] 12h. Declarative generators written in Charmi, C sources in the manifest (`system_libs` was later removed); no build scripts (`c_sources`, `c_include`, `c_flags`, `--static` / `aarch64-linux` C sources, `[[build.generate]]` sandboxed & cached in namespace `gen` for root and dependencies, `charmi audit` listing, LSP generator hover attribution; D-2058..D-2065, D-2266..D-2269, D-2310..D-2314, `D019`, `D024`).
- [x] 12i. Runners: `watch`, `bench` blocks, more of `test` (docs/checklists/phase12i-watch-bench.md, D-2066).  Unit 1: `charmi watch [CMD ARGS...]` repeats `check` (the default), `build`, `run`, `test` or `fmt` when a file under the package's directory changes (not `target/`, `.git/`, hidden or editors' temporary files); a run starts after 100 ms without changes; a change cancels a `run` / `test` in progress (the program too) and restarts it; polling, at most 1% of a core (D-2067, D-2068).
- [x] 12j. Fuzz blocks with reflection-derived inputs, `charmi fuzz` parallel runner & corpus replay, `charmi target list|add|remove`, auto-installed Linux/WASI cross runtimes, `[targets."TRIPLE"]` manifest overrides and static-by-default Linux cross builds.
- [x] 12k. `charmi doc`: local HTML documentation from doc comments, examples run as tests (unit 1: the package's and std's site, Markdown, cross-links, search, `--open`, doc examples in `charmi test`; D-2082, D-2083; docs/checklists/phase12k-doc.md).
- [x] 12l. Remote build cache (opt-in): `[cache] remote = "URL"` in the workspace root or `CHARMI_REMOTE_CACHE=URL`; plain HTTP `GET` / `PUT` (`<URL>/<ns>/<key>`) or `file:///DIR`; read-only by default (`--remote-cache-write` / `CHARMI_REMOTE_CACHE_WRITE=1` on CI); `charmi cache verify`, `--no-remote-cache`, `-v` download summary, parallel prefetch and background upload during link; a failing remote warns once and continues locally (8.7, D-2090..D-2093, D-2130..D-2132, D-2255..D-2257, D-2440).
- [x] 12m. Scale and affected-only work (docs/checklists/phase12m-scale-affected.md, D-2094..D-2097, D-2180..D-2183, D-2450..D-2454): `build|check|test --affected[=REV]` and `charmi query members|deps|rdeps|why|affected` over the package graph (`affected.charmi`); single-read lazy manifest loading and `wsmeta` memoization (`workspace.charmi`); dynamic FIFO pool + GNU make `fifo:` jobserver (`testjobs.charmi`); stat-validated workspace `check` fast path (`fastcheck.charmi`); `git sparse-checkout` cone skipping and shallow-clone diagnostics.
- [x] 12n. Toolchain pinning: `toolchain = "HASH"` in the workspace root (or a lone package) names the compiler by the identity `charmi --version` prints; a different compiler warns once (an error with `--locked-toolchain` / `CHARMI_LOCKED_TOOLCHAIN=1`), `charmi toolchain show|pin` (7.6, D-2098).

A registry, publishing, signing and side-by-side major versions come after Phase 12 (`docs/future.md` "Registry, publishing and signing"; D-2004).
