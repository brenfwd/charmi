# 24. Macros

A macro is a comptime function that takes or returns code. `Tokens` is raw code, `Ast(.Expr)` (or `.Stmt`,
`.Type`, ..) is parsed code, and `quote { .. }` builds new code, with `$x` splicing values in.

```charmi
import std.io
import std.meta

// A macro is a comptime function that takes or returns code (`Tokens`, `Ast(K)`).
fn square(comptime e: Ast(.Expr)) Tokens { quote { ($e) *% ($e) } }

// A macro can write items: this one defines a function, with a doc (`@doc` is
// what `///` is sugar for; `meta.lit` makes the text a string literal).
fn constant(comptime name: Tokens, comptime value: Ast(.Expr)) Tokens {
    let d = meta.lit("A constant made by `constant`.")
    quote { @doc($d) fn $name() i32 { $value } }
}
constant({ answer }, { 42 })

// Inspect the tokens and compute something at compile time.
fn count_words(comptime body: Tokens) Tokens {
    var n: i32 = 0
    for t in body {
        match t {
            .Token(tok) => if tok.kind is .Ident { n += 1 },
            .Group(_) => {},
        }
    }
    let l = meta.lit(n)  // integers, bools and strings are spliced through `meta.lit`
    quote { $l }
}

// Repetition: `$( ... )*` repeats for each element.
fn sum_all(comptime args: ..Ast(.Expr)) Tokens { quote { 0 $( +% $args )* } }

pub fn main(env: Env) !void {
    defer env.finish()
    var out = env.stdout()
    let x: i32 = 7
    io.println(&mut out, "square(x + 1) = {}", square({ x + 1 }))?
    io.println(&mut out, "answer() = {}", answer())?
    io.println(&mut out, "words: {}", count_words() { alpha beta gamma })?
    io.println(&mut out, "sum: {}", sum_all(1, 2, x))?
    Ok()
}
```

```console
$ charmi run 24-macros.charmi
square(x + 1) = 64
answer() = 42
words: 3
sum: 10
```

- A call expands where it is written: as an expression, statements, items (`constant(..)` above defines a
  function) or a type.
- A `{..}` argument is passed as code, unevaluated. `count_words() { .. }` passes a trailing block.
- Integers, booleans and strings are spliced through `meta.lit(v)`.
- Emitted items get docs with `@doc($d)`, the attribute `///` is sugar for; a computed text goes through
  `let d = meta.lit(text)` first (decisions D-2610).
- Names in `quote` are hygienic. `meta.ident("n")` names something on purpose.
- Prefer a generic function when one works. Macros are for new syntax and generated items.

Previous: [Reflection and annotations](23-reflection-and-annotations.md) | [Index](README.md) | Next: [Testing](25-testing.md)
